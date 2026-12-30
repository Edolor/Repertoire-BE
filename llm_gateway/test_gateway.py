"""
Gateway tests, with the model SDK replaced by a stub. They need the
gateway's own packages, so run them in its image:

  docker compose run --rm --no-deps -v ./llm_gateway:/app llm-gateway \
      python -m unittest test_gateway
"""

import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from types import SimpleNamespace as NS
from unittest import mock

import app
from providers import GeminiProvider, OpenAIProvider, Usage


def _chunk(text=None, usage=None, finish=None):
    choices = [] if usage else [NS(delta=NS(content=text), finish_reason=finish)]
    return NS(choices=choices, usage=usage)


class OpenAIProviderTests(unittest.TestCase):
    def setUp(self):
        self.provider = OpenAIProvider(api_key="test")
        self.sdk = self.provider._client = mock.Mock()

    def test_stream_sends_the_chat_in_openai_form(self):
        self.sdk.chat.completions.create.return_value = [
            _chunk(""),
            _chunk("Hel"),
            _chunk("lo"),
            _chunk(usage=NS(prompt_tokens=12, completion_tokens=2)),
        ]
        out = list(
            self.provider.stream(
                {
                    "model": "gpt-6-luna",
                    "system_prompt": "Rules",
                    "temperature": 0.0,
                    "max_tokens": 8,
                    "messages": [
                        {"role": "user", "content": "a"},
                        {"role": "model", "content": "b"},
                        {"role": "user", "content": "c"},
                    ],
                }
            )
        )
        self.assertEqual(out, ["Hel", "lo", Usage(12, 2)])
        sent = self.sdk.chat.completions.create.call_args.kwargs
        self.assertEqual(
            [(m["role"], m["content"]) for m in sent["messages"]],
            [("system", "Rules"), ("user", "a"), ("assistant", "b"), ("user", "c")],
        )
        self.assertEqual(sent["max_completion_tokens"], 8)
        # Thinking would use up the classifier's 8 tokens.
        self.assertEqual(sent["reasoning_effort"], "none")

    def test_an_answer_cut_short_is_logged(self):
        self.sdk.chat.completions.create.return_value = [
            _chunk("Half an ans"),
            _chunk(finish="length"),
            _chunk(usage=NS(prompt_tokens=12, completion_tokens=8)),
        ]
        with self.assertLogs("llm-gateway", level="WARNING") as logs:
            out = list(self.provider.stream({"model": "gpt-6-luna"}))
        self.assertEqual(out, ["Half an ans", Usage(12, 8)])
        self.assertIn("ended early: length", logs.output[0])

    def test_embed_asks_for_the_column_width(self):
        self.sdk.embeddings.create.return_value = NS(data=[NS(embedding=[0.1, 0.2])])
        vec = self.provider.embed(
            {"model": "m", "text": "t", "output_dim": 768, "task_type": "RETRIEVAL_QUERY"}
        )
        self.assertEqual(vec, [0.1, 0.2])
        self.sdk.embeddings.create.assert_called_once_with(
            model="m", input="t", dimensions=768
        )


class GeminiProviderTests(unittest.TestCase):
    def setUp(self):
        self.provider = GeminiProvider(api_key="test")
        self.sdk = self.provider._client = mock.Mock()

    def test_stream_sends_the_chat_in_gemini_form(self):
        self.sdk.models.generate_content_stream.return_value = [
            NS(text="Hel", usage_metadata=None),
            NS(text=None, usage_metadata=None),
            NS(text="lo", usage_metadata=NS(prompt_token_count=12, candidates_token_count=2)),
        ]
        body = {
            "model": "gemini-2.5-flash-lite",
            "system_prompt": "Rules",
            "temperature": 0.0,
            "max_tokens": 8,
            "messages": [{"role": "model", "content": "b"}, {"role": "user", "content": "c"}],
        }
        self.assertEqual(list(self.provider.stream(body)), ["Hel", "lo", Usage(12, 2)])
        sent = self.sdk.models.generate_content_stream.call_args.kwargs
        self.assertEqual(
            sent["contents"],
            [{"role": "model", "parts": [{"text": "b"}]}, {"role": "user", "parts": [{"text": "c"}]}],
        )
        self.assertEqual(sent["config"].system_instruction, "Rules")
        self.assertEqual(sent["config"].max_output_tokens, 8)
        self.assertEqual(sent["config"].temperature, 0.0)

    def test_empty_stream_still_ends_with_usage(self):
        self.sdk.models.generate_content_stream.return_value = []
        self.assertEqual(list(self.provider.stream({"model": "m"})), [Usage(None, None)])

    def test_embed_tells_documents_from_queries(self):
        self.sdk.models.embed_content.return_value = NS(embeddings=[NS(values=[0.1])])
        body = {"model": "m", "text": "t", "title": "Page", "output_dim": 768}
        self.assertEqual(self.provider.embed({**body, "task_type": "RETRIEVAL_DOCUMENT"}), [0.1])
        doc = self.sdk.models.embed_content.call_args.kwargs["config"]
        self.assertEqual((doc.output_dimensionality, doc.title), (768, "Page"))
        self.provider.embed({**body, "task_type": "RETRIEVAL_QUERY"})
        query = self.sdk.models.embed_content.call_args.kwargs["config"]
        self.assertEqual((query.task_type, query.title), ("RETRIEVAL_QUERY", None))


class TransientTests(unittest.TestCase):
    def _error(self, **attrs):
        exc = Exception("boom")
        for k, v in attrs.items():
            setattr(exc, k, v)
        return exc

    def test_both_sdks_error_shapes(self):
        self.assertTrue(app._is_transient(self._error(code=503)))
        self.assertTrue(
            app._is_transient(self._error(code="rate_limit_exceeded", status_code=429))
        )
        self.assertFalse(
            app._is_transient(self._error(code="invalid_api_key", status_code=401))
        )

    def test_no_credit_left_is_not_retried(self):
        for attrs in (
            {"type": "insufficient_quota"},
            {"code": "insufficient_quota"},
            {"code": "credit_balance_exhausted"},
            {"code": "project_spend_limit_exceeded"},
            {"code": "organization_usage_limit_exceeded"},
        ):
            self.assertFalse(app._is_transient(self._error(status_code=429, **attrs)), attrs)
        self.assertTrue(app._is_transient(self._error(code="slow_down", status_code=429)))


class LoadProviderTests(unittest.TestCase):
    def _load(self, name, **env):
        with mock.patch.object(app, "PROVIDER", name), mock.patch.dict(
            "os.environ", {"GOOGLE_API_KEY": "", "OPENAI_API_KEY": "", **env}
        ):
            return app._load_provider()

    def test_picks_the_provider_by_name_and_key(self):
        self.assertEqual(self._load("openai", OPENAI_API_KEY="k").name, "openai")
        self.assertEqual(self._load("gemini", GOOGLE_API_KEY="k").name, "google")

    def test_missing_key_or_unknown_name_is_none(self):
        self.assertIsNone(self._load("openai", GOOGLE_API_KEY="k"))
        self.assertIsNone(self._load("opanai", OPENAI_API_KEY="k"))

    def test_stray_whitespace_never_reaches_the_sdk(self):
        self.assertEqual(self._load("openai", OPENAI_API_KEY=" k\n")._client.api_key, "k")
        self.assertIsNone(self._load("openai", OPENAI_API_KEY=" "))


class WireFormatTests(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _post(self, path, provider, body):
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        req = urllib.request.Request(url, json.dumps(body).encode())
        with mock.patch.object(app, "_provider", provider):
            with urllib.request.urlopen(req, timeout=5) as r:
                return [json.loads(line) for line in r.read().splitlines()]

    def _provider(self, *pieces):
        return NS(name="stub", stream=lambda body: iter(pieces), embed=lambda body: [0.5])

    def test_stream_lines(self):
        lines = self._post("/stream", self._provider("a", "b", Usage(3, 2)), {"model": "m"})
        self.assertEqual(
            lines,
            [{"text": "a"}, {"text": "b"}, {"done": True, "input_tokens": 3, "output_tokens": 2}],
        )

    def test_a_stream_that_fails_on_its_first_piece_is_started_again(self):
        busy = Exception("busy")
        busy.status_code = 503
        starts = iter([busy, ["ok", Usage(1, 1)]])

        def stream(body):
            pieces = next(starts)
            if isinstance(pieces, Exception):
                raise pieces
            yield from pieces

        with mock.patch.object(app.time, "sleep"):
            lines = self._post("/stream", NS(name="stub", stream=stream), {"model": "m"})
        self.assertEqual(lines[0], {"text": "ok"})

    def test_empty_answer_still_ends(self):
        lines = self._post("/stream", self._provider(Usage(3, 0)), {"model": "m"})
        self.assertEqual(lines, [{"done": True, "input_tokens": 3, "output_tokens": 0}])

    def test_embed(self):
        self.assertEqual(self._post("/embed", self._provider(), {"model": "m"}), [{"vector": [0.5]}])

    def test_no_provider_is_503(self):
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._post("/embed", None, {"model": "m"})
        self.assertEqual(caught.exception.code, 503)
        caught.exception.close()


if __name__ == "__main__":
    unittest.main()
