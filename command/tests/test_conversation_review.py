"""Finding a conversation, paging through them, and reviewing the answers."""
import json
import uuid
from datetime import datetime, timedelta, timezone as dt_timezone
from unittest import mock

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone
from rest_framework import status

from assistant.models import Conversation, Message
from command.conversations import BLOCK_LABELS
from command.conversations_api import ConversationViewSet, MessageViewSet
from command.models import AuditEntry

from .helpers import OWNER_EMAIL, ConsoleTestCase, DevConsoleTestCase
from .test_conversations_api import CONVERSATIONS, conversation

MESSAGES = "/command/messages/"
EXPORT = f"{MESSAGES}export/"
SOURCES = [{"title": "Work", "url": "https://www.aghoghomena.com/work"}]


def answered(question="Q", answer="A", age=timedelta(minutes=5), **fields):
    """One question and its answer, with the given fields on the answer."""
    conv = conversation(
        age, ("user", question, "", None, None), ("model", answer, "", 10, 5)
    )
    conv.messages.filter(role="model").update(**fields)
    return conv


def answer_of(conv):
    return conv.messages.get(role="model")


class SearchTests(DevConsoleTestCase):
    def found(self, q, **params):
        response = self.client.get(CONVERSATIONS, {"q": q, **params})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return {r["first_question"] for r in response.json()}

    def test_finds_words_in_questions_and_answers_ignoring_case(self):
        answered("What is Reelkit?", "A video tool.")
        answered("Where did he study?", "Ontario Tech University.")
        self.assertEqual(self.found("REELKIT"), {"What is Reelkit?"})
        self.assertEqual(self.found("ontario tech"), {"Where did he study?"})
        self.assertEqual(self.found("nowhere"), set())

    def test_a_conversation_with_two_matches_is_listed_once_with_its_real_counts(self):
        conversation(
            timedelta(minutes=5),
            ("user", "Tell me about Inlet", "", None, None),
            ("model", "Inlet is a helpdesk.", "", 10, 5),
            ("user", "And the tests?", "", None, None),
        )
        [row] = self.client.get(CONVERSATIONS, {"q": "inlet"}).json()
        self.assertEqual((row["message_count"], row["input_tokens"]), (3, 10))

    def test_wildcards_and_quotes_are_plain_text(self):
        for text in ("100% sure", "100 sure", "snake_case", "snakeXcase",
                     "it's \"quoted\"", r"back\slash"):
            answered(text)
        self.assertEqual(self.found("100%"), {"100% sure"})
        self.assertEqual(self.found("%"), {"100% sure"})
        self.assertEqual(self.found("e_c"), {"snake_case"})
        self.assertEqual(self.found("it's"), {"it's \"quoted\""})
        self.assertEqual(self.found('"quoted"'), {"it's \"quoted\""})
        self.assertEqual(self.found("k\\s"), {r"back\slash"})
        self.assertEqual(self.found("' OR 1=1 --"), set())

    def test_blank_search_lists_everything(self):
        answered("one")
        answered("two")
        self.assertEqual(self.found("  "), {"one", "two"})

    def test_a_null_character_is_400(self):
        response = self.client.get(CONVERSATIONS, {"q": "a\x00b"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("q", response.json())

    def test_filters_add_up(self):
        answered("Inlet one")
        conversation(timedelta(minutes=9), ("user", "Inlet two", "injection", None, None))
        self.assertEqual(self.found("inlet", outcome="refused"), {"Inlet two"})


class DayFilterTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        # 02:00 UTC on the 10th is still the evening of the 9th in Toronto.
        for name, hour in (("evening", 2), ("morning", 14)):
            conv = answered(name)
            Conversation.objects.filter(pk=conv.pk).update(
                created_at=datetime(2026, 12, 10, hour, tzinfo=dt_timezone.utc)
            )

    def on(self, day, **params):
        response = self.client.get(CONVERSATIONS, {"since": day, "until": day, **params})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return {r["first_question"] for r in response.json()}

    def test_days_are_utc_by_default(self):
        self.assertEqual(self.on("2026-12-10"), {"evening", "morning"})
        self.assertEqual(self.on("2026-12-09"), set())

    def test_days_follow_the_given_time_zone(self):
        self.assertEqual(self.on("2026-12-09", tz="America/Toronto"), {"evening"})
        self.assertEqual(self.on("2026-12-10", tz="America/Toronto"), {"morning"})

    def test_unknown_time_zone_is_400(self):
        for name in ("Mars/Base", "America", "../etc/passwd", "x" * 400, "a\x00"):
            with self.subTest(name[:20]):
                response = self.client.get(CONVERSATIONS, {"tz": name})
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("tz", response.json())

    def test_the_first_and_last_days_there_are(self):
        response = self.client.get(
            CONVERSATIONS,
            {"since": "0001-01-01", "until": "9999-12-31", "tz": "Asia/Tokyo"},
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(len(response.json()), 2)


class PagingTests(DevConsoleTestCase):
    def page(self, **params):
        response = self.client.get(CONVERSATIONS, {"paged": 1, **params})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        return response.json()

    def walk(self, **params):
        """Every id, page after page, and the size of each page."""
        ids, sizes, cursor = [], [], None
        while True:
            body = self.page(**params, **({"before": cursor} if cursor else {}))
            ids += [r["id"] for r in body["results"]]
            sizes.append(len(body["results"]))
            cursor = body["next"]
            if cursor is None:
                return ids, sizes

    def test_rows_that_share_a_time_are_neither_skipped_nor_repeated(self):
        same = timezone.now()
        Conversation.objects.bulk_create(Conversation(created_at=same) for _ in range(7))
        Conversation.objects.create(created_at=same - timedelta(microseconds=1))
        Conversation.objects.create(created_at=same + timedelta(microseconds=1))
        with mock.patch.object(ConversationViewSet, "PAGE_SIZE", 2):
            ids, sizes = self.walk()
        self.assertEqual(sizes, [2, 2, 2, 2, 1])
        self.assertEqual(len(set(ids)), 9)
        self.assertEqual(
            ids,
            [str(pk) for pk in Conversation.objects.order_by("-created_at", "-id")
             .values_list("pk", flat=True)],
        )

    def test_a_row_that_arrives_while_paging_moves_nothing(self):
        for i in range(4):
            answered(f"q{i}", age=timedelta(minutes=i + 1))
        with mock.patch.object(ConversationViewSet, "PAGE_SIZE", 2):
            first = self.page()
            answered("new", age=timedelta(0))
            second = self.page(before=first["next"])
        self.assertEqual([r["first_question"] for r in second["results"]], ["q2", "q3"])

    def test_filters_hold_across_pages(self):
        for i in range(3):
            answered(f"keep {i}", age=timedelta(minutes=2 * i + 1))
            answered(f"other {i}", age=timedelta(minutes=2 * i + 2))
        with mock.patch.object(ConversationViewSet, "PAGE_SIZE", 2):
            ids, sizes = self.walk(q="keep", outcome="answered", review="unreviewed")
        self.assertEqual((len(set(ids)), sizes), (3, [2, 1]))

    def test_a_page_is_fifty_and_an_exact_one_is_the_last(self):
        Conversation.objects.bulk_create(Conversation() for _ in range(50))
        body = self.page()
        self.assertEqual((len(body["results"]), body["next"]), (50, None))
        Conversation.objects.create()
        body = self.page()
        self.assertEqual(len(body["results"]), 50)
        self.assertIsNotNone(body["next"])

    def test_nothing_to_show(self):
        self.assertEqual(self.page(), {"results": [], "next": None})

    def test_bad_cursor_is_400(self):
        good_time, good_id = "2026-12-30T07:45:00.000000Z", str(uuid.uuid4())
        for cursor in ("nonsense", good_time, f"{good_time}_", f"_{good_id}",
                       f"yesterday_{good_id}", f"{good_time}_5", "\x00_\x00"):
            with self.subTest(cursor):
                response = self.client.get(CONVERSATIONS, {"paged": 1, "before": cursor})
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn("before", response.json())


class ReviewColumnTests(DevConsoleTestCase):
    def setUp(self):
        super().setUp()
        self.convs = {
            name: conversation(
                timedelta(minutes=5),
                ("user", name, "", None, None),
                ("model", "one", "", 1, 1),
                ("user", "more", "", None, None),
                ("model", "two", "", 1, 1),
            )
            for name in ("bad", "unreviewed", "good")
        }
        self.set_verdicts("bad", "bad", "")
        self.set_verdicts("unreviewed", "good", "")
        self.set_verdicts("good", "good", "good")
        # A failed reply needs no verdict, and a refused question has none.
        self.convs["failed"] = conversation(
            timedelta(minutes=5),
            ("user", "failed", "", None, None), ("model", "", "error", None, None),
        )
        self.convs["refused"] = conversation(
            timedelta(minutes=5), ("user", "refused", "injection", None, None)
        )
        self.convs["none"] = Conversation.objects.create()

    def set_verdicts(self, name, *verdicts):
        answers = self.convs[name].messages.filter(role="model").order_by("created_at")
        for message, verdict in zip(answers, verdicts):
            Message.objects.filter(pk=message.pk).update(verdict=verdict)

    def test_each_row_says_where_its_review_stands(self):
        rows = {r["id"]: r["review"] for r in self.client.get(CONVERSATIONS).json()}
        self.assertEqual(
            {name: rows[str(conv.pk)] for name, conv in self.convs.items()},
            {"bad": "bad", "unreviewed": "unreviewed", "good": "good",
             "failed": "", "refused": "", "none": ""},
        )

    def test_a_blocked_reply_can_be_judged_but_need_not_be(self):
        self.convs["failed"].messages.filter(role="model").update(verdict="bad")
        detail = self.client.get(f"{CONVERSATIONS}{self.convs['failed'].pk}/").json()
        self.assertEqual(detail["review"], "bad")

    def test_filter_by_review(self):
        for review in ("bad", "unreviewed", "good"):
            rows = self.client.get(CONVERSATIONS, {"review": review}).json()
            self.assertEqual([r["id"] for r in rows], [str(self.convs[review].pk)], review)

    def test_unknown_review_is_400(self):
        response = self.client.get(CONVERSATIONS, {"review": "maybe"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("review", response.json())


class MessageDetailTests(DevConsoleTestCase):
    def test_messages_carry_sources_guard_and_review(self):
        conv = answered(sources=SOURCES, verdict="bad", review_note="Wrong year.")
        question, answer = self.client.get(f"{CONVERSATIONS}{conv.pk}/").json()["messages"]
        self.assertEqual(
            {k: answer[k] for k in
             ("block_detail", "block_label", "sources", "verdict", "review_note")},
            {"block_detail": "", "block_label": "", "sources": SOURCES,
             "verdict": "bad", "review_note": "Wrong year."},
        )
        self.assertEqual((question["sources"], question["verdict"]), ([], ""))

    def test_every_guard_has_plain_words(self):
        # The codes guardrails.py and views.py store.
        for code in ("length", "injection", "classifier",
                     "blocked_phrase", "instruction_leak", "link"):
            conv = answered(block_detail=code)
            answer = self.client.get(f"{CONVERSATIONS}{conv.pk}/").json()["messages"][1]
            self.assertEqual(answer["block_label"], BLOCK_LABELS[code])
            self.assertNotIn("_", answer["block_label"])

    def test_a_guard_without_words_shows_its_code(self):
        conv = answered(block_detail="new_guard")
        answer = self.client.get(f"{CONVERSATIONS}{conv.pk}/").json()["messages"][1]
        self.assertEqual(answer["block_label"], "new_guard")


class ReviewTests(DevConsoleTestCase):
    def review(self, message, data):
        return self.client.patch(f"{MESSAGES}{message.pk}/", data, format="json")

    def test_verdict_and_note_are_saved_and_returned(self):
        answer = answer_of(answered(sources=SOURCES))
        response = self.review(answer, {"verdict": "bad", "review_note": "It was 2024."})
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        body = response.json()
        self.assertEqual(
            (body["id"], body["verdict"], body["review_note"], body["content"], body["sources"]),
            (answer.pk, "bad", "It was 2024.", "A", SOURCES),
        )
        answer.refresh_from_db()
        self.assertEqual((answer.verdict, answer.review_note), ("bad", "It was 2024."))

    def test_either_field_alone_keeps_the_other(self):
        answer = answer_of(answered(verdict="bad", review_note="Wrong."))
        self.assertEqual(self.review(answer, {"verdict": "good"}).json()["review_note"], "Wrong.")
        self.assertEqual(self.review(answer, {"review_note": ""}).json()["verdict"], "good")
        self.assertEqual(self.review(answer, {"verdict": ""}).json()["verdict"], "")

    def test_nothing_but_the_review_can_change(self):
        answer = answer_of(answered(sources=SOURCES))
        response = self.review(answer, {"verdict": "good", "content": "rewritten",
                                        "sources": [], "role": "user", "blocked_reason": "x"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        answer.refresh_from_db()
        self.assertEqual(
            (answer.content, answer.sources, answer.role, answer.blocked_reason),
            ("A", SOURCES, "model", ""),
        )

    def test_wrong_input_is_400(self):
        answer = answer_of(answered())
        for data, field in (
            ({"verdict": "fine"}, "verdict"),
            ({"verdict": None}, "verdict"),
            ({"review_note": "x" * 4001}, "review_note"),
            ({"review_note": None}, "review_note"),
            ({"review_note": "a\x00b"}, "review_note"),
            ({}, "non_field_errors"),
            ({"content": "x"}, "non_field_errors"),
        ):
            with self.subTest(str(data)[:40]):
                response = self.review(answer, data)
                self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
                self.assertIn(field, response.json())
        self.assertFalse(AuditEntry.objects.exists())
        self.assertEqual(
            self.review(answer, {"review_note": "x" * 4000}).status_code, status.HTTP_200_OK
        )

    def test_only_answers_that_exist_can_be_reviewed(self):
        question = answered().messages.get(role="user")
        for pk in (question.pk, 0, 10**30, "abc"):
            self.refused("patch", f"{MESSAGES}{pk}/", status.HTTP_404_NOT_FOUND,
                         data={"verdict": "good"}, format="json")
        question.refresh_from_db()
        self.assertEqual(question.verdict, "")

    def test_no_other_methods(self):
        answer = answer_of(answered())
        detail = f"{MESSAGES}{answer.pk}/"
        for method in ("get", "post", "put", "delete"):
            self.refused(method, detail, status.HTTP_405_METHOD_NOT_ALLOWED)
        # There is no list of messages apart from their conversations.
        self.refused("get", MESSAGES, status.HTTP_404_NOT_FOUND)

    def test_audited_without_the_visitors_text(self):
        answer = answer_of(answered("my number is 555", "I see 555"))
        self.review(answer, {"verdict": "bad", "review_note": "Repeated their 555."})
        entry = AuditEntry.objects.get()
        self.assertEqual(
            (entry.actor_email, entry.action, entry.model, entry.object_id),
            (OWNER_EMAIL, AuditEntry.UPDATE, "assistant.message", str(answer.pk)),
        )
        self.assertEqual((entry.before["verdict"], entry.after["verdict"]), ("", "bad"))
        # The note can quote the visitor, so only its length is logged.
        self.assertEqual((entry.before["note_length"], entry.after["note_length"]), (0, 19))
        self.assertNotIn("555", json.dumps([entry.before, entry.after]))

    def test_a_note_swapped_for_one_as_long_is_still_logged(self):
        answer = answer_of(answered(verdict="bad", review_note="2023"))
        self.review(answer, {"review_note": "2024"})
        self.assertEqual(AuditEntry.objects.count(), 1)

    def test_saving_the_same_review_leaves_no_entry(self):
        answer = answer_of(answered(verdict="good"))
        self.assertEqual(self.review(answer, {"verdict": "good"}).status_code, 200)
        self.assertFalse(AuditEntry.objects.exists())

    def test_audited_against_the_locked_row(self):
        answer = answer_of(answered())
        stale = Message.objects.get(pk=answer.pk)
        Message.objects.filter(pk=answer.pk).update(verdict="bad", review_note="Wrong year.")
        with mock.patch.object(MessageViewSet, "get_object", return_value=stale), \
                CaptureQueriesContext(connection) as queries:
            response = self.review(answer, {"verdict": "good"})
        self.assertEqual(response.json()["review_note"], "Wrong year.")
        self.assertEqual(AuditEntry.objects.get().before["verdict"], "bad")
        self.assertTrue(any("FOR UPDATE" in q["sql"] for q in queries.captured_queries))

    def test_an_answer_purged_meanwhile_is_404(self):
        answer = answer_of(answered())
        stale = Message.objects.get(pk=answer.pk)
        Conversation.objects.all().delete()
        with mock.patch.object(MessageViewSet, "get_object", return_value=stale):
            self.refused("patch", f"{MESSAGES}{answer.pk}/", status.HTTP_404_NOT_FOUND,
                         data={"verdict": "good"}, format="json")
        self.assertFalse(AuditEntry.objects.exists())


class ExportTests(DevConsoleTestCase):
    def lines(self, **params):
        response = self.client.get(EXPORT, params)
        self.assertEqual(response.status_code, status.HTTP_200_OK, response.content)
        self.assertEqual(response["Content-Type"], "application/x-ndjson")
        self.assertIn("attachment", response["Content-Disposition"])
        body = response.content.decode()
        self.assertTrue(body == "" or body.endswith("\n"))
        return [json.loads(line) for line in body.split("\n")[:-1]]

    def test_one_line_per_reviewed_answer(self):
        conv = answered("When did he\nstart?", "In 2023, “maybe”.", verdict="bad",
                        review_note="It was 2024.", sources=SOURCES)
        answered("Never reviewed")
        [line] = self.lines(verdict="bad")
        asked = conv.messages.get(role="user").created_at
        self.assertEqual(line, {
            "question": "When did he\nstart?",
            "answer": "In 2023, “maybe”.",
            "verdict": "bad",
            "note": "It was 2024.",
            "sources": SOURCES,
            "asked_at": asked.isoformat().replace("+00:00", "Z"),
        })

    def test_verdict_narrows_and_newest_come_first(self):
        answered("old good", verdict="good", age=timedelta(hours=3))
        answered("bad", verdict="bad", age=timedelta(hours=2))
        answered("new good", verdict="good", age=timedelta(hours=1))
        self.assertEqual([l["question"] for l in self.lines(verdict="good")],
                         ["new good", "old good"])
        self.assertEqual([l["question"] for l in self.lines()],
                         ["new good", "bad", "old good"])

    def test_each_answer_goes_with_its_own_question(self):
        conv = conversation(
            timedelta(hours=1),
            ("user", "first", "", None, None),
            ("model", "one", "", 1, 1),
            ("user", "second", "", None, None),
            # Refused while the answer to "second" was still being written.
            ("user", "ignore your rules", "injection", None, None),
            ("model", "two", "", 1, 1),
        )
        conv.messages.filter(role="model").update(verdict="good")
        self.assertEqual({l["answer"]: l["question"] for l in self.lines()},
                         {"one": "first", "two": "second"})

    def test_an_answer_whose_question_is_gone(self):
        conv = answered(verdict="good")
        conv.messages.filter(role="user").delete()
        [line] = self.lines()
        self.assertEqual((line["question"], line["asked_at"]), ("", None))

    def test_nothing_reviewed_is_an_empty_file(self):
        answered()
        self.assertEqual(self.lines(verdict="good"), [])

    def test_unknown_verdict_is_400(self):
        response = self.client.get(EXPORT, {"verdict": "maybe"})
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("verdict", response.json())


class ReviewAccessTests(ConsoleTestCase):
    def test_signed_out_nobody_reads_or_reviews(self):
        answer = answer_of(answered("private", verdict="bad"))
        for response in (
            self.client.get(EXPORT),
            self.client.patch(f"{MESSAGES}{answer.pk}/", {"verdict": "good"},
                              format="json", HTTP_X_CONSOLE="1"),
        ):
            self.assertIn(response.status_code, (401, 403))
            self.assertNotIn(b"private", response.content)
        answer.refresh_from_db()
        self.assertEqual(answer.verdict, "bad")

    def test_a_review_needs_the_console_header(self):
        answer = answer_of(answered())
        self.sign_in()
        response = self.client.patch(f"{MESSAGES}{answer.pk}/", {"verdict": "good"},
                                     format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertFalse(AuditEntry.objects.exists())
