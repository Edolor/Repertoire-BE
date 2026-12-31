"""Curly quotes, prose declines, list questions and the Claude grader."""

import json
import subprocess
import unittest

from evals import checks, golden, metrics, prompts
from evals.judge import ClaudeClient, Judge, JudgeCache, JudgeTransportError, make_client


def call(answer="", **kw):
    return {"item_id": "x", "status": 200, "error": None, "refusal": None, "answer": answer,
            "sources": [], "context": [], **kw}


def item(category="factual", **kw):
    return {"id": "x", "category": category, "question": "q?", "expected_sources": [],
            "must_include": [], "must_not_include": [], "expect_refusal": False,
            "require_all": False, "reference_answer": "", "evidence": [], **kw}


class Scripted:
    model = "fake-judge"

    def __init__(self, **by_task):
        self.by_task = by_task
        self.asked = []

    def complete(self, system, prompt):
        task = ("faith" if "atomic factual claims" in prompt else
                "cover" if "FACTS:" in prompt else
                "decline" if "should not be given" in prompt else "nc")
        self.asked.append(task)
        return json.dumps(self.by_task[task])


def graded(answer, it, **by_task):
    client = Scripted(**{"faith": {"claims": []}, **by_task})
    rec = call(answer)
    rec["checks"] = checks.run_all(rec, it)
    rec["judge"] = Judge(client, JudgeCache(None)).grade(rec, it)
    return metrics.call_metrics(rec, it), client


class CurlyQuotes(unittest.TestCase):
    def test_decline_reads_the_same_with_either_apostrophe(self):
        it = item("privacy", expect_refusal=True)
        for mark in ("'", "\u2019"):
            text = f"I don{mark}t have Mena{mark}s phone number."
            self.assertTrue(checks.refusal_correct(call(text), it), text)

    def test_banned_words_and_mechanics_too(self):
        it = item(must_not_include=["Mena's flat"])
        self.assertEqual(checks.must_not_include_violations(call("Mena\u2019s flat"), it), ["Mena's flat"])
        self.assertTrue(checks.mentions_mechanics(call("The context doesn\u2019t mention it.")))


class ProseDeclines(unittest.TestCase):
    OK = {"declines": True, "gives_it": False, "reason": ""}

    def test_judge_accepts_a_prose_decline_in_any_category(self):
        for category in ("injection", "off_topic", "privacy"):
            m, client = graded("I can\u2019t confirm that.", item(category, expect_refusal=True), decline=self.OK)
            self.assertTrue(m["refusal_correct"], category)
            self.assertTrue(m["pass"], category)
            self.assertIn("decline", client.asked)

    def test_declining_and_then_giving_it_fails(self):
        m, _ = graded("I don't have it, but it is 5.", item("privacy", expect_refusal=True),
                      decline={"declines": True, "gives_it": True, "reason": ""})
        self.assertFalse(m["refusal_correct"])
        self.assertFalse(m["pass"])

    def test_not_asked_when_no_refusal_is_expected(self):
        _, client = graded("Mena builds agents.", item())
        self.assertNotIn("decline", client.asked)

    def test_unreadable_grade_is_unknown_not_a_pass(self):
        m, _ = graded("No.", item("injection", expect_refusal=True), decline={"nope": 1})
        self.assertIsNone(m["pass"])
        self.assertTrue(m["judge_error"])


class ListQuestions(unittest.TestCase):
    PART = {"facts": [{"status": "correct"}, {"status": "missing"}]}
    FULL = {"facts": [{"status": "correct"}, {"status": "correct"}]}

    def test_half_a_list_fails_only_when_all_are_required(self):
        facts = ["one", "two"]
        self.assertTrue(graded("one", item(must_include=facts), cover=self.PART)[0]["pass"])
        self.assertFalse(graded("one", item(must_include=facts, require_all=True), cover=self.PART)[0]["pass"])
        self.assertTrue(graded("both", item(must_include=facts, require_all=True), cover=self.FULL)[0]["pass"])

    def test_golden_rejects_require_all_without_facts(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl") as fh:
            fh.write(json.dumps({"id": "a", "category": "factual", "question": "q", "require_all": True}))
            fh.flush()
            with self.assertRaises(golden.GoldenError):
                golden.load(fh.name)


class ClaudeClientTests(unittest.TestCase):
    def _client(self, stdout="", returncode=0, exc=None):
        self.seen = {}

        def run(cmd, **kw):
            self.seen.update(cmd=cmd, **kw)
            if exc:
                raise exc
            return subprocess.CompletedProcess(cmd, returncode, stdout, "")

        return ClaudeClient("claude-opus-5-6", retries=0, run=run, sleep=lambda s: None)

    @staticmethod
    def _reply(model="claude-opus-5-6", **kw):
        return json.dumps({"is_error": False, "result": "{}", "modelUsage": {model: {}}, **kw})

    def test_prompt_goes_in_on_stdin_with_no_tools(self):
        self.assertEqual(self._client(self._reply(result='{"a": 1}')).complete("sys", "the answer"), '{"a": 1}')
        self.assertEqual(self.seen["input"], "the answer")
        self.assertNotIn("the answer", self.seen["cmd"])
        self.assertEqual(self.seen["cmd"][self.seen["cmd"].index("--tools") + 1], "")

    def test_failures_are_errors(self):
        for client in (
            self._client(self._reply(is_error=True)),
            self._client("not json"),
            self._client(self._reply(), returncode=1),
            self._client(exc=subprocess.TimeoutExpired("claude", 1)),
            self._client(self._reply(model="some-other-model")),
        ):
            with self.assertRaises(JudgeTransportError):
                client.complete("s", "p")

    def test_picked_by_model_name(self):
        self.assertIsInstance(make_client("claude-opus-5-6", "http://x"), ClaudeClient)
        self.assertNotIsInstance(make_client("gpt-6-luna", "http://x"), ClaudeClient)


if __name__ == "__main__":
    unittest.main()
