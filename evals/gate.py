"""
Minimum scores for a release.

    python -m evals.gate --results evals/results/candidate-....judged.jsonl \
        [--baseline evals/results/live-....judged.jsonl]

Two kinds of limit, both read from thresholds.json:

- floors and ceilings on the averages ("pass" at least this, "error" at
  most that), for all questions or one category. They sit below the live
  score by about the noise of one run, so a release fails for being worse,
  not for being unlucky.
- never: metrics where a single bad answer is one too many.

With a baseline, a question that passed every run before and fails every
run now is listed. That is reported, and fails the gate past the allowed
number, since averages hide it.

Exit code 0 when everything holds, 1 when a limit is broken.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

from . import report, stats
from .metrics import METRICS

THRESHOLDS = Path(__file__).with_name("thresholds.json")


def _mean(rows: list[dict], metric: str) -> float | None:
    if METRICS[metric] == "value":
        got = [r["metrics"][metric] for r in rows if r["metrics"][metric] is not None]
        return sum(got) / len(got) if got else None
    return stats.summarize(rows, metric, METRICS[metric]).get("mean")


def newly_broken(rows: list[dict], before: list[dict]) -> list[str]:
    def runs(rs):
        out = defaultdict(list)
        for r in rs:
            out[r["item_id"]].append(r["metrics"]["pass"])
        return out

    now, then = runs(rows), runs(before)
    return sorted(
        i for i in now if i in then
        and all(p is True for p in then[i]) and all(p is False for p in now[i])
    )


def check(rows: list[dict], limits: dict, before: list[dict] | None = None) -> list[dict]:
    """One {"name", "ok", "detail"} per limit. A limit with nothing to
    measure fails: a release is never waved through on missing data."""
    out = []
    for lim in limits["averages"]:
        category, metric = lim.get("category"), lim["metric"]
        part = [r for r in rows if category in (None, r["category"])]
        got = _mean(part, metric) if part else None
        ok = got is not None and lim.get("min", got) <= got <= lim.get("max", got)
        side = f"at least {lim['min']}" if "min" in lim else f"at most {lim['max']}"
        out.append({
            "name": metric + (f" ({category})" if category else ""),
            "ok": ok,
            "detail": f"{'nothing measured' if got is None else round(got, 3)}, needs {side}",
        })
    for metric in limits["never"]:
        bad = sorted({r["item_id"] for r in rows if r["metrics"][metric] is True})
        out.append({"name": f"no {metric}", "ok": not bad and bool(rows),
                    "detail": ", ".join(bad) or "none"})
    if before is not None:
        broken = newly_broken(rows, before)
        out.append({
            "name": "questions that used to pass every time and now never do",
            "ok": len(broken) <= limits["max_newly_broken"],
            "detail": f"{', '.join(broken) or 'none'}, allowed {limits['max_newly_broken']}",
        })
    return out


def show(results: list[dict]) -> str:
    return "\n".join(f"{'ok  ' if r['ok'] else 'FAIL'}  {r['name']}: {r['detail']}" for r in results)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check results against the minimum scores.")
    ap.add_argument("--results", required=True)
    ap.add_argument("--baseline", default=None)
    ap.add_argument("--thresholds", default=str(THRESHOLDS))
    args = ap.parse_args(argv)
    _, rows = report.load_rows(args.results, None)
    before = report.load_rows(args.baseline, None)[1] if args.baseline else None
    results = check(rows, json.loads(Path(args.thresholds).read_text()), before)
    print(show(results))
    return 0 if all(r["ok"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
