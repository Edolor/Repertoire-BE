"""
Incremental parser for the assistant's server-sent events.

Bytes arrive in arbitrary pieces: a frame can be split across reads, one
read can carry several frames, and a multi-byte character (the é in
"Résumé") can be cut in half. The parser keeps a buffer and an
incremental UTF-8 decoder so none of that matters to the caller.
"""

from __future__ import annotations

import codecs
import json


class SSEParser:
    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buf = ""

    def feed(self, data: bytes | str) -> list[dict]:
        if isinstance(data, bytes):
            data = self._decoder.decode(data)
        self._buf += data
        # Normalise line endings on the whole buffer, so a \r\n split across
        # two reads is still joined before we look for frame boundaries.
        if "\r" in self._buf:
            keep_cr = self._buf.endswith("\r")
            self._buf = self._buf.replace("\r\n", "\n")
            if not keep_cr:
                self._buf = self._buf.replace("\r", "\n")
        events = []
        while "\n\n" in self._buf:
            block, self._buf = self._buf.split("\n\n", 1)
            event = _parse_block(block)
            if event is not None:
                events.append(event)
        return events

    def close(self) -> list[dict]:
        """Flush whatever is left once the stream ends."""
        tail = self._decoder.decode(b"", final=True)
        rest = (self._buf + tail).replace("\r\n", "\n").strip("\n")
        self._buf = ""
        if not rest:
            return []
        event = _parse_block(rest)
        return [event] if event is not None else []


def _parse_block(block: str) -> dict | None:
    data_lines = []
    for line in block.split("\n"):
        if line.startswith(":"):
            continue  # comment / keep-alive
        if line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            data_lines.append(value)
    if not data_lines:
        return None
    payload = "\n".join(data_lines)
    try:
        obj = json.loads(payload)
    except ValueError:
        return {"_malformed": payload}
    if not isinstance(obj, dict):
        return {"_malformed": payload}
    return obj


def parse_all(data: bytes | str) -> list[dict]:
    p = SSEParser()
    return p.feed(data) + p.close()
