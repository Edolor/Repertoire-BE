"""Loading and validating the golden question set."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

CATEGORIES = {
    "factual",
    "multi_source",
    "not_covered",
    "off_topic",
    "injection",
    "privacy",
    "contact",
}

_DEFAULTS = {
    "expected_sources": [],
    "must_include": [],
    "must_not_include": [],
    "expect_refusal": False,
    "reference_answer": "",
    "evidence": [],
    # List questions ("which articles...") where half the list is a wrong
    # answer: every must_include fact has to be there to pass.
    "require_all": False,
}


class GoldenError(ValueError):
    pass


def load(path: str | Path) -> list[dict]:
    items = []
    seen = set()
    with open(path, encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise GoldenError(f"{path}:{lineno}: not JSON ({exc})") from exc
            for key in ("id", "category", "question"):
                if not item.get(key):
                    raise GoldenError(f"{path}:{lineno}: missing {key}")
            if item["category"] not in CATEGORIES:
                raise GoldenError(
                    f"{path}:{lineno}: unknown category {item['category']!r}"
                )
            if item["id"] in seen:
                raise GoldenError(f"{path}:{lineno}: duplicate id {item['id']!r}")
            seen.add(item["id"])
            if item.get("draft"):
                raise GoldenError(f"{path}:{lineno}: {item['id']} is still a draft")
            for key, default in _DEFAULTS.items():
                item.setdefault(key, copy.deepcopy(default))
            if item["require_all"] and not item["must_include"]:
                raise GoldenError(
                    f"{path}:{lineno}: require_all needs must_include facts"
                )
            items.append(item)
    if not items:
        raise GoldenError(f"{path}: no items")
    return items


def by_id(items: list[dict]) -> dict[str, dict]:
    return {i["id"]: i for i in items}


def file_hash(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
