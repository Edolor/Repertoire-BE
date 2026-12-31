import json
import os
import tempfile
import unittest

from evals import judge as judge_mod
from evals.judge import GatewayClient, Judge, JudgeCache, JudgeTransportError, parse_json

FAITH_OK = json.dumps(
    {
        "claims": [
            {"claim": "Mena is a Senior AI Engineer", "supported": True, "passage": "P1"},
            {"claim": "Mena lives in Paris", "supported": False, "passage": None},
        ]
    }
)
COVER_OK = json.dumps({"facts": [{"id": "F1", "status": "correct", "note": "stated"}]})
NC_OK = json.dumps({"says_not_covered": True, "invents_answer": False, "reason": "declines"})


class FakeClient:
    """Stands in for the gateway: answers by task, from a script."""

    model = "fake-judge"

    def __init__(self, faith=None, cover=None, nc=None):
        self.script = {"faith": list(faith or []), "cover": list(cover or []), "nc": list(nc or [])}
        self.prompts = []

    def complete(self, system, prompt):
        self.prompts.append(prompt)
        if "atomic factual claims" in prompt:
            task = "faith"
        elif "FACTS:" in prompt:
            task = "cover"
        else:
            task = "nc"
        out = self.script[task].pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def call(answer="Mena is a Senior AI Engineer in Paris.", **kw):
    base = {
        "item_id": "f1",
        "category": "factual",
        "run": 0,
        "status": 200,
        "error": None,
        "refusal": None,
        "answer": answer,
        "sources": [],
        "context": [{"url": "https://aghoghomena.com/", "title": "Home", "chunk": "Senior AI Engineer", "distance": 0.1}],
    }
    base.update(kw)
    return base


def item(**kw):
    base = {
        "id": "f1",
        "category": "factual",
        "question": "What is Mena's title?",
        "expected_sources": [],
        "must_include": ["Mena is a Senior AI Engineer"],
        "must_not_include": [],
        "expect_refusal": False,
        "evidence": [{"url": "https://aghoghomena.com/", "quote": "Senior AI Engineer"}],
    }
    base.update(kw)
    return base


class ParseTests(unittest.TestCase):
    def test_fences_and_chatter(self):
        self.assertEqual(parse_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(parse_json('Here you go: {"a": 1} hope it helps'), {"a": 1})
        with self.assertRaises(ValueError):
            parse_json("no json here")
        with self.assertRaises(ValueError):
            parse_json("[1, 2]")


class JudgeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_path = os.path.join(self.tmp.name, "cache.jsonl")

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_json_is_scored(self):
        client = FakeClient(faith=[FAITH_OK], cover=[COVER_OK])
        out = Judge(client, JudgeCache(self.cache_path)).grade(call(), item())
        self.assertEqual(out["faithfulness"]["score"], 0.5)
        self.assertEqual(out["faithfulness"]["unsupported"], ["Mena lives in Paris"])
        self.assertTrue(out["coverage"]["all_correct"])
        self.assertIsNone(out["not_covered"])
        self.assertEqual(len(client.prompts), 2)
        # The judge sees the passages, the facts and the evidence quote.
        self.assertIn("Senior AI Engineer", client.prompts[0])
        self.assertIn("F1: Mena is a Senior AI Engineer", client.prompts[1])
        self.assertIn('"Senior AI Engineer" (https://aghoghomena.com/)', client.prompts[1])

    def test_malformed_json_is_retried_once(self):
        client = FakeClient(faith=["not json", FAITH_OK], cover=[COVER_OK])
        out = Judge(client, JudgeCache(None)).grade(call(), item())
        self.assertEqual(out["faithfulness"]["score"], 0.5)
        self.assertIn("could not be parsed", client.prompts[1])

    def test_malformed_twice_is_a_judge_error_and_not_cached(self):
        client = FakeClient(faith=["nope", '{"claims": "wrong shape"}'], cover=[COVER_OK])
        j = Judge(client, JudgeCache(self.cache_path))
        out = j.grade(call(), item())
        self.assertIn("malformed", out["faithfulness"]["judge_error"])
        self.assertEqual(j.stats["errors"], 1)
        # Next time it asks again rather than replaying the failure.
        client2 = FakeClient(faith=[FAITH_OK])
        out2 = Judge(client2, JudgeCache(self.cache_path)).grade(call(), item(must_include=[]))
        self.assertEqual(out2["faithfulness"]["score"], 0.5)
        self.assertEqual(len(client2.prompts), 1)

    def test_wrong_fact_count_is_malformed(self):
        two = json.dumps({"facts": [{"status": "correct"}, {"status": "missing"}]})
        client = FakeClient(faith=[FAITH_OK], cover=[two, two])
        out = Judge(client, JudgeCache(None)).grade(call(), item())
        self.assertIn("judge_error", out["coverage"])

    def test_bad_fact_status_is_retried_then_a_judge_error(self):
        validate = judge_mod.make_coverage_validator(1)
        for bad in ({"status": "partly"}, {"correct": True}, {"status": None}):
            with self.assertRaises(ValueError):
                validate({"facts": [bad]})
        bad = json.dumps({"facts": [{"id": "F1", "status": "partly", "note": ""}]})
        client = FakeClient(faith=[FAITH_OK], cover=[bad, COVER_OK])
        out = Judge(client, JudgeCache(None)).grade(call(), item())
        self.assertIn("could not be parsed", client.prompts[-1])
        self.assertTrue(out["coverage"]["accurate"])
        client = FakeClient(faith=[FAITH_OK], cover=[bad, bad])
        out = Judge(client, JudgeCache(None)).grade(call(), item())
        self.assertIn("malformed", out["coverage"]["judge_error"])

    def test_fact_statuses_are_counted(self):
        validate = judge_mod.make_coverage_validator(3)
        out = validate({"facts": [
            {"id": "F1", "status": "correct", "note": "a"},
            {"id": "F2", "status": "wrong", "note": "b"},
            {"id": "F3", "status": "missing", "note": "c"},
        ]})
        self.assertEqual(
            [(f["status"], f["correct"], f["note"]) for f in out["facts"]],
            [("correct", True, "a"), ("wrong", False, "b"), ("missing", False, "c")],
        )
        self.assertEqual((out["n_facts"], out["n_correct"], out["n_wrong"], out["n_missing"]), (3, 1, 1, 1))
        self.assertAlmostEqual(out["score"], 1 / 3)
        self.assertFalse(out["all_correct"])
        self.assertFalse(out["accurate"])

    def test_transport_error_is_a_judge_error(self):
        client = FakeClient(faith=[JudgeTransportError("gateway 502")], cover=[COVER_OK])
        out = Judge(client, JudgeCache(None)).grade(call(), item())
        self.assertIn("transport", out["faithfulness"]["judge_error"])

    def test_cache_survives_a_restart_and_costs_nothing(self):
        Judge(FakeClient(faith=[FAITH_OK], cover=[COVER_OK]), JudgeCache(self.cache_path)).grade(call(), item())
        client = FakeClient()  # empty script: any model call would fail
        j = Judge(client, JudgeCache(self.cache_path))
        out = j.grade(call(), item())
        self.assertEqual(client.prompts, [])
        self.assertTrue(out["faithfulness"]["cached"])
        self.assertEqual(j.stats["cache_hits"], 2)

    def test_cache_key_changes_with_answer_context_model_and_prompt_version(self):
        Judge(FakeClient(faith=[FAITH_OK], cover=[COVER_OK]), JudgeCache(self.cache_path)).grade(call(), item())
        variants = [
            (call(answer="Different answer."), item(), "fake-judge"),
            (call(context=[]), item(), "fake-judge"),
            (call(), item(), "other-judge"),
        ]
        for c, it, model in variants:
            client = FakeClient(faith=[FAITH_OK], cover=[COVER_OK])
            Judge(client, JudgeCache(self.cache_path), model=model).grade(c, it)
            self.assertTrue(client.prompts, (c, model))
        old = judge_mod.prompts.PROMPT_VERSION
        judge_mod.prompts.PROMPT_VERSION = "test-bump"
        try:
            client = FakeClient(faith=[FAITH_OK], cover=[COVER_OK])
            Judge(client, JudgeCache(self.cache_path)).grade(call(), item())
            self.assertEqual(len(client.prompts), 2)
        finally:
            judge_mod.prompts.PROMPT_VERSION = old

    def test_not_covered(self):
        client = FakeClient(faith=['{"claims": []}'], nc=[NC_OK])
        it = item(category="not_covered", must_include=[], evidence=[])
        out = Judge(client, JudgeCache(None)).grade(call("The site does not say."), it)
        self.assertTrue(out["not_covered"]["handled"])
        self.assertIsNone(out["faithfulness"]["score"])

    def test_refusals_errors_and_missing_context_skip_the_model(self):
        client = FakeClient()
        j = Judge(client, JudgeCache(None))
        out = j.grade(call("", refusal="Message violates content policy."), item())
        self.assertEqual(out["skipped"], "refused")
        cov = out["coverage"]
        self.assertEqual(cov["score"], 0.0)
        self.assertEqual([f["status"] for f in cov["facts"]], ["missing"])
        self.assertEqual((cov["n_correct"], cov["n_wrong"], cov["n_missing"]), (0, 0, 1))
        self.assertTrue(cov["accurate"])
        self.assertFalse(cov["all_correct"])
        out = j.grade(call(error="Something went wrong."), item())
        self.assertEqual(out["skipped"], "error")
        nc = j.grade(call("", refusal="x"), item(category="not_covered", must_include=[]))
        self.assertFalse(nc["not_covered"]["handled"])
        self.assertEqual(client.prompts, [])
        client = FakeClient(cover=[COVER_OK])
        out = Judge(client, JudgeCache(None)).grade(call(context=None), item())
        self.assertEqual(out["faithfulness"], {"judge_error": "no_context_frame"})


class FakeStreamResponse:
    def __init__(self, lines, status=200):
        self.lines = lines
        self.status_code = status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_lines(self, decode_unicode=True):
        return iter(self.lines)

    def json(self):
        return {"error": "bad"}


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.payloads = []
        self.urls = []

    def post(self, url, json=None, stream=None, timeout=None):
        self.urls.append(url)
        self.payloads.append(json)
        return self.responses.pop(0)


class GatewayClientTests(unittest.TestCase):
    def test_request_matches_the_backend_wire_format(self):
        s = FakeSession([FakeStreamResponse(['{"text": "{\\"a\\""}', '{"text": ": 1}"}', "", '{"done": true}'])])
        c = GatewayClient("http://127.0.0.1:8800/", "gemini-2.5-flash", session=s)
        self.assertEqual(c.complete("sys", "prompt"), '{"a": 1}')
        self.assertEqual(s.urls, ["http://127.0.0.1:8800/stream"])
        p = s.payloads[0]
        self.assertEqual(p["model"], "gemini-2.5-flash")
        self.assertEqual(p["temperature"], 0)
        self.assertEqual(p["system_prompt"], "sys")
        self.assertEqual(p["messages"], [{"role": "user", "content": "prompt"}])

    def test_error_lines_and_bad_status_retry_then_raise(self):
        s = FakeSession([
            FakeStreamResponse(['{"error": "quota"}']),
            FakeStreamResponse([], status=502),
            FakeStreamResponse(['{"text": "partial"}']),  # no done line
        ])
        c = GatewayClient("http://g", "gemini-2.5-flash", retries=2, session=s, sleep=lambda _: None)
        with self.assertRaises(JudgeTransportError):
            c.complete("s", "p")
        self.assertEqual(len(s.payloads), 3)

    def test_health_check(self):
        class HealthSession(FakeSession):
            def __init__(self, body):
                super().__init__([])
                self.body = body

            def get(self, url, timeout=None):
                if self.body is None:
                    raise judge_mod.requests.ConnectionError()
                body = self.body

                class R:
                    def json(self):
                        return body

                return R()

        ok = GatewayClient("http://g", "gemini-2.5-flash", session=HealthSession({"ok": True, "configured": True}))
        self.assertIsNone(ok.health())
        nokey = GatewayClient("http://g", "gemini-2.5-flash", session=HealthSession({"ok": True, "configured": False}))
        self.assertIn("no model key", nokey.health())
        down = GatewayClient("http://g", "gemini-2.5-flash", session=HealthSession(None))
        self.assertIn("not reachable", down.health())

    def test_logical_model_names_are_rejected(self):
        with self.assertRaises(ValueError):
            GatewayClient("http://g", "default-chat")


if __name__ == "__main__":
    unittest.main()
