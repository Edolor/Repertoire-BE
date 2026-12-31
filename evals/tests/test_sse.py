import unittest

from evals.run import consume_stream
from evals.sse import SSEParser, parse_all


def frames_bytes(*objs):
    import json

    return b"".join(f"data: {json.dumps(o)}\n\n".encode() for o in objs)


class SSEParserTests(unittest.TestCase):
    def test_several_frames_in_one_read(self):
        data = frames_bytes({"conversationId": "c1"}, {"text": "Hi"}, {"done": True})
        self.assertEqual(
            parse_all(data), [{"conversationId": "c1"}, {"text": "Hi"}, {"done": True}]
        )

    def test_frame_split_across_reads_at_every_byte(self):
        data = frames_bytes({"text": "Résumé"}, {"done": True})
        for cut in range(1, len(data)):
            p = SSEParser()
            got = p.feed(data[:cut]) + p.feed(data[cut:]) + p.close()
            self.assertEqual(got, [{"text": "Résumé"}, {"done": True}], cut)

    def test_one_byte_at_a_time(self):
        data = frames_bytes({"text": "a"}, {"text": "b"})
        p = SSEParser()
        got = []
        for i in range(len(data)):
            got += p.feed(data[i : i + 1])
        got += p.close()
        self.assertEqual(got, [{"text": "a"}, {"text": "b"}])

    def test_crlf_split_between_reads(self):
        p = SSEParser()
        got = p.feed(b'data: {"text": "x"}\r') + p.feed(b"\n\r\n")
        self.assertEqual(got, [{"text": "x"}])

    def test_comments_and_bad_json(self):
        got = parse_all(b": keep-alive\n\ndata: not json\n\ndata: {\"done\": true}\n\n")
        self.assertEqual(got, [{"_malformed": "not json"}, {"done": True}])

    def test_last_frame_without_blank_line_is_flushed(self):
        self.assertEqual(parse_all(b'data: {"done": true}\n'), [{"done": True}])


class ConsumeStreamTests(unittest.TestCase):
    def clock(self):
        t = iter([0.25, 9.0])
        return lambda: next(t)

    def test_full_stream_is_summarised(self):
        data = frames_bytes(
            {"conversationId": "c1"},
            {"sources": [{"title": "Work", "url": "https://aghoghomena.com/work"}]},
            {"context": [{"url": "u", "title": "t", "chunk": "c", "distance": 0.1}]},
            {"stage": "generating"},
            {"text": "Mena "},
            {"text": "builds."},
            {"done": True, "inputTokens": 120, "outputTokens": 9, "ms": 840},
        )
        chunks = [data[:37], data[37:200], data[200:]]
        out = consume_stream(chunks, 0.0, clock=self.clock())
        self.assertEqual(out["answer"], "Mena builds.")
        self.assertEqual(out["ttft_ms"], 250.0)
        self.assertEqual(out["frames"]["text"], 2)
        self.assertEqual(out["sources"][0]["url"], "https://aghoghomena.com/work")
        self.assertEqual(out["context"][0]["distance"], 0.1)
        self.assertEqual((out["input_tokens"], out["output_tokens"], out["server_ms"]), (120, 9, 840))
        self.assertTrue(out["done"])
        self.assertIsNone(out["error"])

    def test_refusal_and_missing_context(self):
        data = frames_bytes({"conversationId": "c"}, {"refusal": "Possible prompt injection detected."}, {"done": True})
        out = consume_stream([data], 0.0, clock=self.clock())
        self.assertEqual(out["refusal"], "Possible prompt injection detected.")
        self.assertIsNone(out["context"])
        self.assertIsNone(out["ttft_ms"])

    def test_stream_that_stops_early_is_an_error(self):
        out = consume_stream([frames_bytes({"conversationId": "c"}, {"text": "half"})], 0.0, clock=self.clock())
        self.assertEqual(out["error"], "stream_ended_without_done")
        self.assertEqual(out["answer"], "half")


if __name__ == "__main__":
    unittest.main()
