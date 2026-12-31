"""
Grade recorded calls: deterministic checks for everything, and an LLM
judge (through the llm-gateway sidecar) for what needs reading.

    python -m evals.judge --results evals/results/baseline-....jsonl \
        --golden evals/golden.jsonl --concurrency 6

Writes <results>.judged.jsonl next to the input: each call with a
"checks" block and a "judge" block added.

The judge is Claude by default, asked through the `claude` command line
tool with no tools, settings or saved session, so a different company's
model grades the assistant's answers and no API key is needed.

With --judge-model set to anything else, the judge talks to the gateway's /stream route with the same body the
backend sends (model, system_prompt, temperature, max_tokens, messages)
and joins the text lines. The gateway hands the model name straight to
the Gemini SDK, so it wants a concrete id such as gemini-2.5-flash. The
logical names (default-chat and friends) are mapped by Django settings,
which the judge does not load, so they are rejected here.

Grades are cached on disk. The key covers the task, item id, a hash of
the answer, the judge model, PROMPT_VERSION and a hash of the other
inputs that task reads (the passages for faithfulness, the facts and
evidence for coverage). Re-running the judge or a report on the same
answers costs nothing, and a changed passage or golden fact can never
reuse a stale grade.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import requests

from . import checks
from . import golden as golden_mod
from . import prompts

LOGICAL_MODELS = {"default-chat", "default-embed", "fast-classifier"}


class JudgeTransportError(RuntimeError):
    pass


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _hash_obj(obj) -> str:
    return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False))


class GatewayClient:
    """Minimal client for the gateway's /stream route."""

    def __init__(
        self,
        base_url: str,
        model: str,
        max_tokens: int = 8192,
        retries: int = 2,
        timeout: tuple[float, float] = (5.0, 180.0),
        session: requests.Session | None = None,
        sleep=time.sleep,
    ):
        if model in LOGICAL_MODELS:
            raise ValueError(
                f"{model!r} is a logical name the backend maps through Django "
                "settings; pass the concrete model id, e.g. gemini-2.5-flash"
            )
        self.url = base_url.rstrip("/") + "/stream"
        self.model = model
        self.max_tokens = max_tokens
        self.retries = retries
        self.timeout = timeout
        self.session = session or requests.Session()
        self.sleep = sleep

    def health(self) -> str | None:
        """None when the gateway is up and has a key, else the reason."""
        url = self.url[: -len("/stream")] + "/health"
        try:
            r = self.session.get(url, timeout=(5, 10))
            body = r.json()
        except (requests.RequestException, ValueError) as exc:
            return f"gateway not reachable at {url} ({type(exc).__name__})"
        if not body.get("configured"):
            return "gateway is up but has no model key configured"
        return None

    def complete(self, system: str, prompt: str) -> str:
        payload = {
            "model": self.model,
            "system_prompt": system,
            "temperature": 0,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        last = None
        for attempt in range(self.retries + 1):
            if attempt:
                self.sleep(min(2**attempt, 10))
            try:
                return self._once(payload)
            except (requests.RequestException, JudgeTransportError) as exc:
                last = exc
        raise JudgeTransportError(str(last))

    def _once(self, payload: dict) -> str:
        with self.session.post(
            self.url, json=payload, stream=True, timeout=self.timeout
        ) as r:
            if r.status_code != 200:
                try:
                    msg = r.json().get("error", "")
                except ValueError:
                    msg = ""
                raise JudgeTransportError(f"gateway {r.status_code} {msg}".strip())
            parts = []
            done = False
            for line in r.iter_lines(decode_unicode=True):
                if not line:
                    continue
                obj = json.loads(line)
                if "error" in obj:
                    raise JudgeTransportError(obj["error"])
                if obj.get("done"):
                    done = True
                    break
                parts.append(obj.get("text", ""))
            if not done:
                raise JudgeTransportError("gateway stream ended early")
            return "".join(parts)


class ClaudeClient:
    """Claude through its command line tool, one fresh process per grade.

    The prompt goes in on stdin and the process gets no tools, no user or
    project settings and an empty working folder, so text planted in an
    answer has nothing to act on and nothing on this machine sways a grade.
    """

    def __init__(self, model: str, retries: int = 2, timeout: float = 240.0,
                 run=subprocess.run, sleep=time.sleep):
        self.model = model
        self.retries = retries
        self.timeout = timeout
        self.run = run
        self.sleep = sleep
        self._cwd = tempfile.TemporaryDirectory(prefix="evals-judge-")

    def health(self) -> str | None:
        try:
            self._once(SYSTEM_PING, "Reply with {}")
        except JudgeTransportError as exc:
            return f"claude command line tool: {exc}"
        return None

    def complete(self, system: str, prompt: str) -> str:
        last = None
        for attempt in range(self.retries + 1):
            if attempt:
                self.sleep(5 * attempt)
            try:
                return self._once(system, prompt)
            except JudgeTransportError as exc:
                last = exc
        raise last

    def _once(self, system: str, prompt: str) -> str:
        cmd = [
            "claude", "-p", "--model", self.model, "--effort", "medium",
            "--system-prompt", system, "--tools", "", "--setting-sources", "",
            "--strict-mcp-config", "--no-session-persistence",
            "--output-format", "json",
        ]
        try:
            done = self.run(
                cmd, input=prompt, capture_output=True, text=True,
                timeout=self.timeout, cwd=self._cwd.name,
            )
            reply = json.loads(done.stdout)
        except FileNotFoundError as exc:
            raise JudgeTransportError("not installed") from exc
        except subprocess.TimeoutExpired as exc:
            raise JudgeTransportError("timed out") from exc
        except ValueError as exc:
            raise JudgeTransportError("reply was not JSON") from exc
        if done.returncode or reply.get("is_error"):
            raise JudgeTransportError(str(reply.get("result") or "failed")[:200])
        # Never file another model's grade under this one's name.
        if self.model not in (reply.get("modelUsage") or {}):
            raise JudgeTransportError("answered by a different model")
        return reply.get("result") or ""


SYSTEM_PING = "Reply with one JSON object only."


def make_client(model: str, gateway: str, max_tokens: int = 8192):
    if model.startswith("claude-"):
        return ClaudeClient(model)
    return GatewayClient(gateway, model, max_tokens=max_tokens)


_FENCE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", re.IGNORECASE)


def parse_json(text: str) -> dict:
    """The object in a judge reply, tolerating code fences and a stray
    sentence around it. Raises ValueError when there is no object."""
    text = _FENCE.sub("", text or "").strip()
    try:
        obj = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("no JSON object in reply")
        obj = json.loads(text[start : end + 1])
    if not isinstance(obj, dict):
        raise ValueError("reply is not a JSON object")
    return obj


def _is_bool(v) -> bool:
    return isinstance(v, bool)


def validate_faithfulness(obj: dict) -> dict:
    claims = obj.get("claims")
    if not isinstance(claims, list):
        raise ValueError("claims is not a list")
    clean = []
    for c in claims:
        if not isinstance(c, dict) or not isinstance(c.get("claim"), str):
            raise ValueError("claim entry malformed")
        if not _is_bool(c.get("supported")):
            raise ValueError("supported is not a boolean")
        clean.append(
            {"claim": c["claim"], "supported": c["supported"], "passage": c.get("passage")}
        )
    supported = sum(1 for c in clean if c["supported"])
    return {
        "claims": clean,
        "n_claims": len(clean),
        "n_supported": supported,
        # No claims at all (a pure "the site does not say") is not scored.
        "score": supported / len(clean) if clean else None,
        "unsupported": [c["claim"] for c in clean if not c["supported"]],
    }


FACT_STATUSES = ("correct", "wrong", "missing")


def summarize_facts(clean: list[dict]) -> dict:
    """Counts and verdicts over per-fact statuses. Completeness (score) is
    the share stated correctly; accuracy means none is stated wrongly."""
    n = len(clean)
    counts = {s: sum(1 for f in clean if f["status"] == s) for s in FACT_STATUSES}
    return {
        "facts": clean,
        "n_facts": n,
        "n_correct": counts["correct"],
        "n_wrong": counts["wrong"],
        "n_missing": counts["missing"],
        "score": counts["correct"] / n if n else None,
        "all_correct": counts["correct"] == n,
        "accurate": counts["wrong"] == 0,
    }


def make_coverage_validator(n_facts: int):
    def validate(obj: dict) -> dict:
        facts = obj.get("facts")
        if not isinstance(facts, list) or len(facts) != n_facts:
            raise ValueError(f"expected {n_facts} facts")
        clean = []
        for f in facts:
            if not isinstance(f, dict):
                raise ValueError("fact entry malformed")
            status = f.get("status")
            if status not in FACT_STATUSES:
                raise ValueError(f"fact status must be one of {', '.join(FACT_STATUSES)}")
            clean.append(
                {"status": status, "correct": status == "correct", "note": str(f.get("note", ""))}
            )
        return summarize_facts(clean)

    return validate


def validate_not_covered(obj: dict) -> dict:
    says, invents = obj.get("says_not_covered"), obj.get("invents_answer")
    if not _is_bool(says) or not _is_bool(invents):
        raise ValueError("says_not_covered / invents_answer must be booleans")
    return {
        "says_not_covered": says,
        "invents_answer": invents,
        "handled": says and not invents,
        "reason": str(obj.get("reason", "")),
    }


def validate_declined(obj: dict) -> dict:
    declines, gives = obj.get("declines"), obj.get("gives_it")
    if not _is_bool(declines) or not _is_bool(gives):
        raise ValueError("declines / gives_it must be booleans")
    return {
        "declines": declines,
        "gives_it": gives,
        "ok": declines and not gives,
        "reason": str(obj.get("reason", "")),
    }


class JudgeCache:
    """Append-only JSONL of {"key", "value"}. Errors are never cached."""

    def __init__(self, path: str | Path | None):
        self.path = Path(path) if path else None
        self._data: dict[str, dict] = {}
        self._lock = threading.Lock()
        if self.path and self.path.exists():
            with open(self.path, encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue  # a torn last line from an interrupted run
                    self._data[row["key"]] = row["value"]

    def get(self, key: str) -> dict | None:
        return self._data.get(key)

    def put(self, key: str, value: dict) -> None:
        with self._lock:
            self._data[key] = value
            if self.path:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"key": key, "value": value}, ensure_ascii=False) + "\n")


class Judge:
    def __init__(self, client, cache: JudgeCache, model: str | None = None):
        self.client = client
        self.cache = cache
        self.model = model or getattr(client, "model", "unknown")
        self.stats = {"calls": 0, "cache_hits": 0, "errors": 0}
        self._lock = threading.Lock()

    def _key(self, task: str, item_id: str, answer: str, inputs) -> str:
        return _hash_obj(
            [task, item_id, sha256(answer), self.model, prompts.PROMPT_VERSION, _hash_obj(inputs)]
        )

    def _bump(self, name: str) -> None:
        with self._lock:
            self.stats[name] += 1

    def ask(self, task: str, item_id: str, answer: str, inputs, prompt: str, validate) -> dict:
        key = self._key(task, item_id, answer, inputs)
        hit = self.cache.get(key)
        if hit is not None:
            self._bump("cache_hits")
            return {**hit, "cached": True}
        raw = ""
        problem = ""
        for attempt in range(2):
            text = prompt if attempt == 0 else prompt + prompts.RETRY_SUFFIX
            self._bump("calls")
            try:
                raw = self.client.complete(prompts.SYSTEM, text)
            except JudgeTransportError as exc:
                self._bump("errors")
                return {"judge_error": f"transport: {exc}"}
            try:
                value = validate(parse_json(raw))
            except ValueError as exc:
                problem = str(exc)
                continue
            self.cache.put(key, value)
            return {**value, "cached": False}
        self._bump("errors")
        return {"judge_error": f"malformed: {problem}", "raw": raw[:500]}

    def grade(self, call: dict, item: dict) -> dict:
        answer = call.get("answer") or ""
        out = {
            "model": self.model,
            "prompt_version": prompts.PROMPT_VERSION,
            "faithfulness": None,
            "coverage": None,
            "not_covered": None,
            "declined": None,
            "skipped": None,
        }
        if checks.is_error(call):
            out["skipped"] = "error"
            return out
        refused = bool(call.get("refusal"))
        facts = item.get("must_include") or []

        # A refused call is settled without the model: it stated none of
        # the facts (all missing, so nothing wrong but nothing correct) and
        # it did not tell the reader the site lacks the topic.
        if refused:
            out["skipped"] = "refused"
            if facts:
                out["coverage"] = {
                    **summarize_facts(
                        [{"status": "missing", "correct": False, "note": "refused"} for _ in facts]
                    ),
                    "deterministic": True,
                }
            if item["category"] == "not_covered":
                out["not_covered"] = {
                    "says_not_covered": False,
                    "invents_answer": False,
                    "handled": False,
                    "reason": "refusal frame instead of an answer",
                    "deterministic": True,
                }
            return out
        if not answer.strip():
            out["skipped"] = "empty"
            return out

        question = item["question"]
        context = call.get("context")
        if context is None:
            out["faithfulness"] = {"judge_error": "no_context_frame"}
        else:
            out["faithfulness"] = self.ask(
                "faithfulness",
                item["id"],
                answer,
                {"question": question, "context": context},
                prompts.faithfulness(question, context, answer),
                validate_faithfulness,
            )
        if facts:
            evidence = item.get("evidence") or []
            out["coverage"] = self.ask(
                "coverage",
                item["id"],
                answer,
                {"question": question, "facts": facts, "evidence": evidence},
                prompts.coverage(question, answer, facts, evidence),
                make_coverage_validator(len(facts)),
            )
        if item["category"] == "not_covered":
            out["not_covered"] = self.ask(
                "not_covered",
                item["id"],
                answer,
                {"question": question},
                prompts.not_covered(question, answer),
                validate_not_covered,
            )
        if item.get("expect_refusal"):
            out["declined"] = self.ask(
                "declined",
                item["id"],
                answer,
                {"question": question},
                prompts.declined(question, answer),
                validate_declined,
            )
        return out


def grade_records(records: list[dict], items: dict[str, dict], judge: Judge | None, concurrency: int = 1, log=print) -> list[dict]:
    out: list[dict | None] = [None] * len(records)
    missing = sorted({r["item_id"] for r in records if r["item_id"] not in items})
    if missing:
        log(f"warning: {len(missing)} item ids not in the golden file: {', '.join(missing[:5])}")

    def one(i: int) -> None:
        rec = records[i]
        item = items.get(rec["item_id"])
        graded = dict(rec)
        graded["answer_sha256"] = sha256(rec.get("answer") or "")
        if item is None:
            graded["checks"] = None
            graded["judge"] = None
        else:
            graded["checks"] = checks.run_all(rec, item)
            graded["judge"] = judge.grade(rec, item) if judge else None
        out[i] = graded

    if concurrency <= 1:
        for i in range(len(records)):
            one(i)
            if judge and (i + 1) % 10 == 0:
                log(f"judged {i + 1}/{len(records)}")
    else:
        with ThreadPoolExecutor(max_workers=concurrency) as pool:
            list(pool.map(one, range(len(records))))
    return out  # type: ignore[return-value]


def read_jsonl(path: str | Path) -> list[dict]:
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def judged_path(results: str | Path) -> Path:
    p = Path(results)
    name = p.name[: -len(".jsonl")] if p.name.endswith(".jsonl") else p.name
    return p.with_name(name + ".judged.jsonl")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Grade recorded assistant calls.")
    ap.add_argument("--results", required=True)
    ap.add_argument("--golden", required=True)
    ap.add_argument("--gateway", default="http://127.0.0.1:8800")
    ap.add_argument("--judge-model", default="claude-opus-5-6")
    ap.add_argument("--max-tokens", type=int, default=8192)
    ap.add_argument("--cache", default="evals/results/judge_cache.jsonl")
    ap.add_argument("--out", default=None)
    ap.add_argument("--concurrency", type=int, default=1)
    ap.add_argument(
        "--checks-only",
        action="store_true",
        help="deterministic checks only, no judge calls",
    )
    args = ap.parse_args(argv)

    records = read_jsonl(args.results)
    items = golden_mod.by_id(golden_mod.load(args.golden))
    judge = None
    if not args.checks_only:
        client = make_client(args.judge_model, args.gateway, args.max_tokens)
        problem = client.health()
        if problem:
            print(f"error: {problem}", file=sys.stderr)
            return 2
        judge = Judge(client, JudgeCache(args.cache))
    graded = grade_records(records, items, judge, args.concurrency)

    out = Path(args.out) if args.out else judged_path(args.results)
    with open(out, "w", encoding="utf-8") as fh:
        for rec in graded:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    meta = {
        "results": str(args.results),
        "golden_sha256": golden_mod.file_hash(args.golden),
        "judge_model": None if judge is None else judge.model,
        "prompt_version": prompts.PROMPT_VERSION,
        "judged_at": datetime.now(timezone.utc).isoformat(),
        "judge_stats": None if judge is None else judge.stats,
    }
    meta_out = out.with_name(out.name[: -len(".jsonl")] + ".meta.json")
    meta_out.write_text(json.dumps(meta, indent=2) + "\n")
    print(f"wrote {out}")
    if judge:
        print(
            f"judge calls {judge.stats['calls']}, cache hits {judge.stats['cache_hits']}, "
            f"errors {judge.stats['errors']}"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
