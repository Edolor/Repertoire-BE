"""
Ask the assistant every golden question, several times, and record what
came back.

    python -m evals.run --endpoint http://127.0.0.1:8000 \
        --golden evals/golden.jsonl --runs 3 --variant baseline \
        --out evals/results/

Every question starts a new conversation, so no answer leans on an
earlier one. Each run uses one fixed visitorId. Runs go one after the
other (all items in run 0, then run 1, ...) so slow drift on the server
side, a warming cache say, spreads over items rather than landing on one.

Only connection failures before the response starts are retried. A
model answer, good or bad, is never asked again: retrying on content
would hide exactly the variance the runs are there to measure.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests

from . import golden as golden_mod
from .sse import SSEParser

HARNESS_VERSION = "1"
MESSAGE_PATH = "/assistant/message/"


def consume_stream(chunks, t_start: float, clock=time.perf_counter) -> dict:
    """Read SSE bytes into one record. `chunks` is any iterable of bytes."""
    parser = SSEParser()
    out = {
        "frames": {},
        "conversation_id": None,
        "notice": None,
        "sources": [],
        "context": None,
        "answer": "",
        "refusal": None,
        "error": None,
        "done": False,
        "ttft_ms": None,
        "server_ms": None,
        "input_tokens": None,
        "output_tokens": None,
        "malformed_frames": 0,
    }
    text_parts = []

    def handle(frame: dict) -> None:
        if "_malformed" in frame:
            out["malformed_frames"] += 1
            return
        for key in frame:
            out["frames"][key] = out["frames"].get(key, 0) + 1
        if "conversationId" in frame:
            out["conversation_id"] = frame["conversationId"]
        if "notice" in frame:
            out["notice"] = frame["notice"]
        if "sources" in frame:
            out["sources"] = frame["sources"] or []
        if "context" in frame:
            out["context"] = frame["context"] or []
        if "text" in frame:
            if out["ttft_ms"] is None:
                out["ttft_ms"] = round((clock() - t_start) * 1000, 1)
            text_parts.append(frame["text"] or "")
        if "refusal" in frame:
            out["refusal"] = frame["refusal"] or "refused"
        if "error" in frame:
            out["error"] = frame["error"] or "error"
        if frame.get("done"):
            out["done"] = True
            out["server_ms"] = frame.get("ms")
            out["input_tokens"] = frame.get("inputTokens")
            out["output_tokens"] = frame.get("outputTokens")

    for chunk in chunks:
        for frame in parser.feed(chunk):
            handle(frame)
    for frame in parser.close():
        handle(frame)
    out["answer"] = "".join(text_parts)
    if not out["done"] and not out["error"] and not out["refusal"]:
        out["error"] = "stream_ended_without_done"
    return out


# Eval traffic identifies itself as one visitor from the address range kept
# for documentation (RFC 5737), the way Cloudflare names a visitor in
# production. Otherwise every eval question counts against the rate limit of
# whoever uses the panel on the same machine (all local traffic is 127.0.0.1).
EVAL_VISITOR_IP = "198.51.100.7"


class Runner:
    def __init__(
        self,
        endpoint: str,
        retries: int = 3,
        timeout: tuple[float, float] = (5.0, 180.0),
        session: requests.Session | None = None,
        sleep=time.sleep,
    ):
        self.url = endpoint.rstrip("/") + MESSAGE_PATH
        self.retries = retries
        self.timeout = timeout
        self.session = session or requests.Session()
        self.sleep = sleep

    def ask(self, question: str, visitor_id: str) -> dict:
        body = {"message": question, "visitorId": visitor_id}
        attempt = 0
        while True:
            attempt += 1
            t0 = time.perf_counter()
            try:
                resp = self.session.post(
                    self.url,
                    json=body,
                    stream=True,
                    timeout=self.timeout,
                    headers={"CF-Connecting-IP": EVAL_VISITOR_IP},
                )
            except (requests.ConnectionError, requests.Timeout) as exc:
                if attempt > self.retries:
                    return _failed(f"connection: {type(exc).__name__}", attempt, t0)
                self.sleep(min(2 ** (attempt - 1), 8))
                continue
            break

        with resp:
            status = resp.status_code
            if status != 200 or "text/event-stream" not in resp.headers.get(
                "Content-Type", ""
            ):
                try:
                    err = resp.json().get("error") or f"http_{status}"
                except ValueError:
                    err = f"http_{status}"
                rec = _failed(err, attempt, t0)
                rec["status"] = status
                return rec
            try:
                rec = consume_stream(resp.iter_content(chunk_size=None), t0)
            except requests.RequestException as exc:
                # The server already started answering, so asking again
                # would be a different answer. Record the break instead.
                rec = _failed(f"stream_broken: {type(exc).__name__}", attempt, t0)
        rec["status"] = status
        rec["attempts"] = attempt
        rec["total_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        return rec


def _failed(error: str, attempt: int, t0: float) -> dict:
    return {
        "status": None,
        "frames": {},
        "conversation_id": None,
        "notice": None,
        "sources": [],
        "context": None,
        "answer": "",
        "refusal": None,
        "error": error,
        "done": False,
        "ttft_ms": None,
        "server_ms": None,
        "input_tokens": None,
        "output_tokens": None,
        "malformed_frames": 0,
        "attempts": attempt,
        "total_ms": round((time.perf_counter() - t0) * 1000, 1),
    }


def run(
    items: list[dict],
    runner: Runner,
    variant: str,
    runs: int,
    concurrency: int,
    sink,
    run_tag: str,
    log=print,
) -> dict:
    jobs = []
    for r in range(runs):
        visitor = f"eval-{variant}-{run_tag}-r{r}"[:128]
        for item in items:
            jobs.append((r, visitor, item))

    lock = threading.Lock()
    counts = {"calls": 0, "errors": 0}
    warned = []

    def one(job):
        r, visitor, item = job
        rec = runner.ask(item["question"], visitor)
        rec = {
            "variant": variant,
            "item_id": item["id"],
            "category": item["category"],
            "question": item["question"],
            "run": r,
            "visitor_id": visitor,
            "started_at": datetime.now(timezone.utc).isoformat(),
            **rec,
        }
        with lock:
            sink(rec)
            counts["calls"] += 1
            if rec["error"]:
                counts["errors"] += 1
            answered = not rec["error"] and not rec["refusal"]
            if answered and rec["context"] is None and not warned:
                warned.append(True)
                log(
                    "warning: no context frame. Start the backend with DEBUG=true "
                    "and ASSISTANT_EVAL_FRAMES=true, or faithfulness cannot be judged."
                )
            log(
                f"[{counts['calls']}/{len(jobs)}] run {r} {item['id']}: "
                + (rec["error"] or ("refusal" if rec["refusal"] else "ok"))
            )

    if concurrency <= 1:
        for job in jobs:
            one(job)
    else:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(one, jobs))
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--endpoint", required=True)
    ap.add_argument("--golden", required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--variant", required=True)
    ap.add_argument("--out", default="evals/results/")
    ap.add_argument("--sha", default=None, help="git sha of the backend under test")
    ap.add_argument("--chat-model", default=None, help="label only, for the record")
    ap.add_argument("--embed-model", default=None, help="label only, for the record")
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument("--retries", type=int, default=3)
    ap.add_argument("--limit", type=int, default=None, help="first N items only")
    ap.add_argument("--notes", default="")
    args = ap.parse_args(argv)

    items = golden_mod.load(args.golden)
    if args.limit:
        items = items[: args.limit]

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_tag = uuid.uuid4().hex[:8]
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = f"{args.variant}-{stamp}"
    results_path = out_dir / f"{name}.jsonl"
    meta_path = out_dir / f"{name}.meta.json"

    meta = {
        "variant": args.variant,
        "backend_sha": args.sha,
        "chat_model": args.chat_model,
        "embed_model": args.embed_model,
        "endpoint": args.endpoint,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "golden_path": str(args.golden),
        "golden_sha256": golden_mod.file_hash(args.golden),
        "n_items": len(items),
        "runs": args.runs,
        "concurrency": args.concurrency,
        "run_tag": run_tag,
        "harness_version": HARNESS_VERSION,
        "notes": args.notes,
        "results_file": results_path.name,
    }
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")

    with open(results_path, "w", encoding="utf-8") as fh:

        def sink(rec):
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            fh.flush()

        counts = run(
            items,
            Runner(args.endpoint, retries=args.retries),
            args.variant,
            args.runs,
            args.concurrency,
            sink,
            run_tag,
        )

    meta.update(
        finished_at=datetime.now(timezone.utc).isoformat(),
        calls=counts["calls"],
        errors=counts["errors"],
    )
    meta_path.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"wrote {results_path} ({counts['calls']} calls, {counts['errors']} errors)")
    print(f"wrote {meta_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
