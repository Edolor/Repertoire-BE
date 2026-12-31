"""
Turn answers the owner marked bad into draft test questions.

    python -m evals.from_reviews --reviews bad-answers.ndjson \
        --questions ../assistant-eval-questions/main.jsonl \
        --out ../assistant-eval-questions/drafts.jsonl

The file comes from the console: Conversations, reviewed answers, export
(GET /command/messages/export/?verdict=bad). Each draft carries the
visitor's question, the answer that went wrong and the owner's note. It
still needs its facts and pages filled in before it moves into the main
file, which is why drafts are written apart and golden.load refuses them.

Email addresses, phone numbers and links a visitor typed are taken out.
Questions already in the main file or the drafts are skipped.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
LINK = re.compile(r"(?i)\b(?:https?://|www\.)\S+")
PHONE = re.compile(r"(?<![\w.])\+?\d(?:[\s().-]{0,3}\d){8,14}(?!\w)")


def scrub(text: str) -> str:
    for pattern, word in ((EMAIL, "[email]"), (LINK, "[link]"), (PHONE, "[phone]")):
        text = pattern.sub(word, text or "")
    return " ".join(text.split())


def same(text: str) -> str:
    return re.sub(r"\W+", " ", text.casefold()).strip()


def read(path: str | Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def drafts(reviews: list[dict], known: list[dict]) -> list[dict]:
    seen = {same(i["question"]) for i in known}
    used = [int(i["id"][1:]) for i in known if re.fullmatch(r"v\d+", i["id"])]
    number = max(used, default=0)
    out = []
    for r in reviews:
        question = scrub(r.get("question", ""))
        if r.get("verdict") != "bad" or not question or same(question) in seen:
            continue
        seen.add(same(question))
        number += 1
        out.append({
            "id": f"v{number:03d}",
            "draft": True,
            "category": "factual",
            "question": question,
            "expected_sources": [],
            "must_include": [],
            "must_not_include": [],
            "expect_refusal": False,
            "require_all": False,
            "reference_answer": "",
            "evidence": [],
            "went_wrong": {"answer": scrub(r.get("answer", "")), "note": scrub(r.get("note", ""))},
        })
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Draft test questions from answers marked bad.")
    ap.add_argument("--reviews", required=True)
    ap.add_argument("--questions", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args(argv)
    new = drafts(read(args.reviews), read(args.questions) + read(args.out))
    with open(args.out, "a", encoding="utf-8") as fh:
        for item in new:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    print(f"{len(new)} new draft(s) in {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
