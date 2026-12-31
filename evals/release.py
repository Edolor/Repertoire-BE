"""
The check to run before the assistant changes on the live site.

    python3 -m evals.release

One command: start this checkout's assistant on its own (evals/compose.yml),
load the published site into it, ask every question three times, have Claude
grade the answers, print the scores against the live ones and hold them to
the minimum scores in thresholds.json. A pass is filed under this exact
code, which is what the pre-push hook looks for. Everything it started is
removed at the end, whatever happened.

The questions are private and this repository is not, so they sit in their
own folder (ASSISTANT_EVAL_SET, by default ../assistant-eval-questions):

    main.jsonl      the questions
    holdout.jsonl   unseen ones, asked only with --holdout
    private.env     ASSISTANT_SCRUB_TERMS, and ASSISTANT_EVAL_KEY_FILE,
                    the env file that holds OPENAI_API_KEY
    results/        answers and grades; live.judged.jsonl is the baseline

--set-live files this run as the baseline, once it is what visitors get.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from . import gate, judge, report, run

ROOT = Path(__file__).resolve().parents[1]
HOOK = ROOT / "evals" / "hooks" / "pre-push"
WATCHED = ["assistant", "llm_gateway", "base/settings.py", "requirements.txt"]
KEY = re.compile(r"sk-[\w*-]+")


def sh(*cmd: str, **kw) -> str:
    return subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, text=True, **kw).stdout.strip()


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (line.split("=", 1) for line in path.read_text().splitlines() if "=" in line and line[0] != "#")
    return {k.strip(): v.strip() for k, v in pairs}


def throwaway_drive_key() -> str:
    """Service account details for nobody. The project models build a Google
    Drive client on import, so the app will not start without a key that
    parses, though nothing here ever talks to Drive."""
    key = sh("openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048")
    return json.dumps({
        "type": "service_account",
        "client_email": "nobody@evals.invalid",
        "token_uri": "https://evals.invalid/token",
        "private_key": key + "\n",
    })


class Stack:
    def __init__(self, key_file: str, env: dict[str, str], port: int):
        self.base = ["docker", "compose", "--env-file", key_file, "-f", str(ROOT / "evals" / "compose.yml")]
        self.env = {**os.environ, **env, "EVALS_PORT": str(port)}
        self.url = f"http://127.0.0.1:{port}"

    def __call__(self, *args: str) -> str:
        done = subprocess.run([*self.base, *args], env=self.env, capture_output=True, text=True)
        text = KEY.sub("[key hidden]", done.stdout + done.stderr)
        if done.returncode:
            raise RuntimeError(f"docker compose {args[0]} failed:\n{text[-2000:]}")
        return text

    def wait(self, seconds: int = 90) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            try:
                requests.get(self.url, timeout=3)
                return
            except requests.RequestException:
                time.sleep(1)
        raise RuntimeError("the assistant did not start:\n" + self("logs", "--tail", "30", "backend"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check the assistant before a release.")
    ap.add_argument("--set", default=os.getenv("ASSISTANT_EVAL_SET") or str(ROOT.parent / "assistant-eval-questions"))
    ap.add_argument("--variant", default="candidate")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--k", type=int, default=None, help="try another ASSISTANT_RETRIEVAL_K; never files a pass")
    ap.add_argument("--holdout", action="store_true", help="ask the unseen questions; never files a pass")
    ap.add_argument("--judge-model", default="claude-opus-5-6")
    ap.add_argument("--port", type=int, default=8118)
    ap.add_argument("--set-live", action="store_true")
    args = ap.parse_args(argv)

    folder = Path(args.set).resolve()
    questions = folder / ("holdout.jsonl" if args.holdout else "main.jsonl")
    results = folder / "results"
    results.mkdir(exist_ok=True)
    private = read_env(folder / "private.env")
    key_file = private.pop("ASSISTANT_EVAL_KEY_FILE", "")
    if not questions.exists() or not Path(key_file).is_file():
        print(f"error: need {questions} and ASSISTANT_EVAL_KEY_FILE in private.env", file=sys.stderr)
        return 2
    sha = sh("git", "rev-parse", "HEAD")
    dirty = sh("git", "status", "--porcelain", "--", *WATCHED)
    if dirty:
        print("note: uncommitted assistant changes, so a pass will not be filed\n" + dirty)
    if args.k is not None:
        private["ASSISTANT_RETRIEVAL_K"] = str(args.k)

    private["GOOGLE_DRIVE_STORAGE_JSON_KEY_FILE_CONTENTS"] = throwaway_drive_key()
    stack = Stack(key_file, private, args.port)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    before = set(results.glob("*.jsonl"))
    try:
        print("starting the assistant...")
        stack("up", "-d", "--build")
        stack.wait()
        print("loading the published site...")
        loaded = stack("exec", "-T", "backend", "python", "manage.py", "ingest_site")
        print(loaded.strip().splitlines()[-1])
        code = run.main([
            "--endpoint", stack.url, "--golden", str(questions), "--runs", str(args.runs),
            "--variant", args.variant, "--sha", sha[:7] + ("+edits" if dirty else ""), "--out", str(results),
            "--concurrency", "4", "--chat-model", "gpt-6-luna", "--embed-model", "text-embedding-3-large",
            "--notes", f"release check {stamp}",
        ])
    finally:
        stack("down", "-v", "--remove-orphans")
    if code:
        return code
    answers = next(p for p in results.glob(f"{args.variant}-*.jsonl") if p not in before)
    code = judge.main([
        "--results", str(answers), "--golden", str(questions), "--judge-model", args.judge_model,
        "--cache", str(results / "judge_cache.jsonl"), "--concurrency", "7",
    ])
    if code:
        return code
    judged = judge.judged_path(answers)
    live = results / "live.judged.jsonl"
    compare = ["--baseline", str(live)] if live.exists() and not args.holdout else []
    report.main(["--results", str(judged), "--golden", str(questions), *compare])
    if args.holdout:
        return 0

    print()
    code = gate.main(["--results", str(judged), *compare])
    if code:
        print("\nNot ready: see the lines marked FAIL, and the worst questions in the report.")
        return code
    if args.set_live:
        shutil.copy(judged, live)
        print(f"\nfiled as the live baseline: {live}")
    if dirty or args.k is not None:
        print("\nPassed, but not filed: this was not the committed code as it stands.")
        return 0
    passes = Path(sh("git", "rev-parse", "--path-format=absolute", "--git-common-dir")) / "assistant-evals"
    passes.mkdir(exist_ok=True)
    mark = sh("bash", str(HOOK), "--fingerprint", sha)
    (passes / mark).write_text(json.dumps({"sha": sha, "results": str(judged), "at": stamp}) + "\n")
    print("\nPassed. This code can be pushed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
