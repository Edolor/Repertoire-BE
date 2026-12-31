import json
import unittest

import requests

from evals.run import EVAL_VISITOR_IP, Runner, run


class FakeResponse:
    def __init__(self, status=200, body=b"", content_type="text/event-stream", json_body=None):
        self.status_code = status
        self.headers = {"Content-Type": content_type}
        self._body = body
        self._json = json_body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, chunk_size=None):
        yield self._body

    def json(self):
        if self._json is None:
            raise ValueError
        return self._json


class FakeSession:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.bodies = []
        self.headers = []

    def post(self, url, json=None, stream=None, timeout=None, headers=None):
        self.bodies.append(json)
        self.headers.append(headers or {})
        out = self.outcomes.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


OK = b'data: {"conversationId": "c"}\n\ndata: {"text": "hi"}\n\ndata: {"done": true}\n\n'


class RunnerTests(unittest.TestCase):
    def test_connection_errors_are_retried(self):
        s = FakeSession([requests.ConnectionError(), requests.ConnectTimeout(), FakeResponse(body=OK)])
        rec = Runner("http://x", retries=3, session=s, sleep=lambda _: None).ask("q", "v")
        self.assertEqual(rec["answer"], "hi")
        self.assertEqual(rec["attempts"], 3)
        self.assertEqual(rec["status"], 200)

    def test_eval_traffic_is_its_own_visitor(self):
        # Without this, eval questions count against the rate limit of whoever
        # uses the panel on the same machine.
        s = FakeSession([FakeResponse(body=OK)])
        Runner("http://x", session=s, sleep=lambda _: None).ask("q", "v")
        self.assertEqual(s.headers[0].get("CF-Connecting-IP"), EVAL_VISITOR_IP)
        self.assertTrue(EVAL_VISITOR_IP.startswith("198.51.100."))

    def test_gives_up_after_the_retry_budget(self):
        s = FakeSession([requests.ConnectionError()] * 3)
        rec = Runner("http://x", retries=2, session=s, sleep=lambda _: None).ask("q", "v")
        self.assertTrue(rec["error"].startswith("connection"))
        self.assertEqual(rec["attempts"], 3)

    def test_http_errors_and_answers_are_not_retried(self):
        s = FakeSession([FakeResponse(429, content_type="application/json", json_body={"error": "rate_limited"})])
        rec = Runner("http://x", session=s, sleep=lambda _: None).ask("q", "v")
        self.assertEqual((rec["status"], rec["error"]), (429, "rate_limited"))
        self.assertEqual(len(s.bodies), 1)

    def test_every_question_is_a_new_conversation_with_a_fixed_visitor_per_run(self):
        s = FakeSession([FakeResponse(body=OK) for _ in range(4)])
        items = [
            {"id": "a", "category": "factual", "question": "qa"},
            {"id": "b", "category": "factual", "question": "qb"},
        ]
        recs = []
        run(items, Runner("http://x", session=s), "base", 2, 1, recs.append, "tag", log=lambda *_: None)
        self.assertTrue(all("conversationId" not in b for b in s.bodies))
        visitors = [b["visitorId"] for b in s.bodies]
        self.assertEqual(visitors, ["eval-base-tag-r0"] * 2 + ["eval-base-tag-r1"] * 2)
        self.assertEqual([(r["run"], r["item_id"]) for r in recs], [(0, "a"), (0, "b"), (1, "a"), (1, "b")])
        json.dumps(recs)  # records must be serialisable


if __name__ == "__main__":
    unittest.main()
