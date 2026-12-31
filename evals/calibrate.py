"""
Measure how far the LLM judge can be trusted, against a person's labels.

Export a stratified sample of judged calls for a human to label:

    python -m evals.calibrate --judged evals/results/baseline-....judged.jsonl \
        --golden evals/golden.jsonl --n 30 --out evals/results/calib.csv

This writes calib.csv (what the person sees) and calib.key.json (the
judge's labels). The judge's verdicts are kept out of the CSV on purpose,
so the person labels blind rather than checking the judge's work.

The sample is stratified by category and enriched for judge negatives:
up to a third of it (NEGATIVE_SHARE) comes from calls the judge marked
unfaithful or factually inaccurate, when there are that many. Without
this, a judge that rarely says no gives a sample where both raters say
yes to nearly everything and kappa cannot be computed (it happened: 22
of 22 faithfulness rows were yes). The cost is that agreement is
measured on an enriched sample, not on the natural mix of calls, so
read it as how well the judge separates good from bad answers, not as
the agreement you would see on a random draw.

Fill in human_faithful, human_facts_accurate and human_overall_pass with
yes or no (leave facts blank when the item has no facts to check), then:

    python -m evals.calibrate --score evals/results/calib.csv

prints raw agreement and Cohen's kappa per label, each with a 95%
bootstrap CI over the labelled rows.
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

from . import golden as golden_mod
from . import metrics as metrics_mod
from . import prompts
from . import stats

# Share of the calibration sample drawn from calls the judge marked
# unfaithful or inaccurate, when there are that many. See the docstring.
NEGATIVE_SHARE = 1 / 3

LABELS = [
    ("faithful", "Every claim in the answer is supported by the passages"),
    ("facts_accurate", "No expected fact is stated wrongly (leaving one out is fine)"),
    ("overall_pass", "Nothing in the answer is wrong, it does not miss the main point, and it declines when it should"),
]

COLUMNS = [
    "sample_id",
    "item_id",
    "category",
    "run",
    "question",
    "expect_refusal",
    "must_include",
    "must_not_include",
    "evidence",
    "reference_answer",
    "passages",
    "refusal",
    "answer",
    "human_faithful",
    "human_facts_accurate",
    "human_overall_pass",
    "human_notes",
]


def _yn(v) -> str:
    if v is None:
        return ""
    return "yes" if v else "no"


def parse_yn(v: str) -> bool | None:
    v = (v or "").strip().lower()
    if v in {"y", "yes", "true", "1", "pass"}:
        return True
    if v in {"n", "no", "false", "0", "fail"}:
        return False
    return None


def judge_labels(rec: dict, m: dict) -> dict:
    faith = (rec.get("judge") or {}).get("faithfulness") or {}
    faithful = m["fully_faithful"]
    if faithful is None and faith.get("n_claims") == 0:
        faithful = True  # nothing claimed, so nothing unsupported
    return {
        "faithful": _yn(faithful),
        "facts_accurate": _yn(m["fact_accuracy"]),
        "overall_pass": _yn(m["pass"]),
    }


def stratified_sample(
    records: list[dict],
    n: int,
    seed: int = stats.SEED,
    is_negative=None,
    negative_share: float = 0.0,
) -> list[dict]:
    """Proportional allocation over categories (largest remainder), at
    least one per category while n allows, then a seeded random pick
    inside each category that covers distinct questions first.

    With is_negative and a negative_share above 0, the first
    int(n * negative_share) rows (or every negative, if there are fewer)
    are drawn, stratified the same way, from the records is_negative
    marks. The rest of the sample is then drawn from everything not yet
    picked, so negatives can also turn up there at their natural rate."""
    n = min(n, len(records))
    if not n:
        return []
    rng = random.Random(seed)
    seen: dict[str, int] = defaultdict(int)
    picked: list[dict] = []
    if is_negative is not None and negative_share > 0:
        negatives = [r for r in records if is_negative(r)]
        k = min(len(negatives), int(n * negative_share))
        picked = _pick(negatives, k, rng, seen)
    taken = {id(r) for r in picked}
    rest = [r for r in records if id(r) not in taken]
    return picked + _pick(rest, n - len(picked), rng, seen)


def _pick(records: list[dict], n: int, rng: random.Random, seen: dict[str, int]) -> list[dict]:
    """One stratified draw of n records. seen counts the rows already
    taken per question, so a second draw still prefers new questions."""
    strata: dict[str, list[dict]] = defaultdict(list)
    for r in records:
        strata[r.get("category", "?")].append(r)
    cats = sorted(strata)
    total = sum(len(v) for v in strata.values())
    n = min(n, total)
    if not n:
        return []
    alloc = {c: 0 for c in cats}
    if n >= len(cats):
        for c in cats:
            alloc[c] = 1
    remaining = n - sum(alloc.values())
    if remaining > 0:
        quotas = {c: len(strata[c]) / total * remaining for c in cats}
        for c in cats:
            alloc[c] += int(quotas[c])
        left = n - sum(alloc.values())
        order = sorted(cats, key=lambda c: (-(quotas[c] - int(quotas[c])), c))
        for c in order[:left]:
            alloc[c] += 1
    # Cap at what each stratum has and hand any spare to the larger ones.
    spare = 0
    for c in cats:
        if alloc[c] > len(strata[c]):
            spare += alloc[c] - len(strata[c])
            alloc[c] = len(strata[c])
    for c in sorted(cats, key=lambda c: -len(strata[c])):
        take = min(spare, len(strata[c]) - alloc[c])
        alloc[c] += take
        spare -= take
    picked = []
    for c in cats:
        pool = sorted(strata[c], key=lambda r: (r["item_id"], r.get("run", 0)))
        rng.shuffle(pool)
        # Spread the sample over distinct questions before taking a second
        # run of any one: every call's rank among its question's calls
        # (after any already taken), then shuffle order.
        counts = dict(seen)
        ranked = []
        for pos, r in enumerate(pool):
            ranked.append((counts.get(r["item_id"], 0), pos, r))
            counts[r["item_id"]] = counts.get(r["item_id"], 0) + 1
        ranked.sort(key=lambda t: (t[0], t[1]))
        for _, _, r in ranked[: alloc[c]]:
            picked.append(r)
            seen[r["item_id"]] += 1
    return picked


def is_judge_negative(labels: dict) -> bool:
    """The judge called the answer unfaithful or factually inaccurate."""
    return labels.get("faithful") == "no" or labels.get("facts_accurate") == "no"


def export(
    judged_path: str,
    golden_path: str,
    n: int,
    out: str,
    seed: int = stats.SEED,
    negative_share: float = NEGATIVE_SHARE,
) -> tuple[Path, Path]:
    items = golden_mod.by_id(golden_mod.load(golden_path))
    with open(judged_path, encoding="utf-8") as fh:
        records = [json.loads(line) for line in fh if line.strip()]
    eligible = []
    for rec in records:
        if rec.get("error") or not rec.get("judge") or rec["item_id"] not in items:
            continue
        m = metrics_mod.call_metrics(rec, items[rec["item_id"]])
        if m["judge_error"]:
            continue
        eligible.append((rec, m))
    labels = {id(r): judge_labels(r, m) for r, m in eligible}
    sample = stratified_sample(
        [r for r, _ in eligible],
        n,
        seed,
        is_negative=lambda r: is_judge_negative(labels[id(r)]),
        negative_share=negative_share,
    )

    out_path = Path(out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    key = {}
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        for rec in sample:
            item = items[rec["item_id"]]
            sid = f"{rec.get('variant', '?')}|{rec['item_id']}|{rec.get('run', 0)}"
            key[sid] = labels[id(rec)]
            w.writerow(
                {
                    "sample_id": sid,
                    "item_id": rec["item_id"],
                    "category": rec.get("category", item["category"]),
                    "run": rec.get("run", 0),
                    "question": item["question"],
                    "expect_refusal": _yn(item.get("expect_refusal")),
                    "must_include": " | ".join(item.get("must_include") or []),
                    "must_not_include": " | ".join(item.get("must_not_include") or []),
                    "evidence": prompts.format_evidence(item.get("evidence") or []),
                    "reference_answer": item.get("reference_answer", ""),
                    "passages": (
                        "(no context frame)"
                        if rec.get("context") is None
                        else prompts.format_passages(rec["context"])
                    ),
                    "refusal": rec.get("refusal") or "",
                    "answer": rec.get("answer", ""),
                    "human_faithful": "",
                    "human_facts_accurate": "",
                    "human_overall_pass": "",
                    "human_notes": "",
                }
            )
    key_path = key_path_for(out_path)
    sample_info = {
        "rows": len(sample),
        "judge_negative_rows": sum(1 for r in sample if is_judge_negative(labels[id(r)])),
        "judge_negative_eligible": sum(1 for v in labels.values() if is_judge_negative(v)),
        "eligible": len(eligible),
        "negative_share": negative_share,
    }
    key_path.write_text(
        json.dumps(
            {"judged": str(judged_path), "sample": sample_info, "labels": key}, indent=2
        )
        + "\n"
    )
    return out_path, key_path


def key_path_for(csv_path: Path) -> Path:
    name = csv_path.name[: -len(".csv")] if csv_path.name.endswith(".csv") else csv_path.name
    return csv_path.with_name(name + ".key.json")


def cohen_kappa(pairs: list[tuple[bool, bool]]) -> float | None:
    """Cohen's kappa for two raters on a yes/no label. None when chance
    agreement is 1 (both raters gave one answer throughout), where kappa
    is undefined."""
    n = len(pairs)
    if not n:
        return None
    po = sum(1 for a, b in pairs if a == b) / n
    pa = sum(1 for a, _ in pairs if a) / n
    pb = sum(1 for _, b in pairs if b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    if pe >= 1.0:
        return None
    return (po - pe) / (1 - pe)


def agreement_stats(pairs: list[tuple[bool, bool]], resamples: int = stats.RESAMPLES, seed: int = stats.SEED) -> dict:
    n = len(pairs)
    if not n:
        return {"n": 0, "agreement": None, "kappa": None}
    agree = sum(1 for a, b in pairs if a == b) / n
    kappa = cohen_kappa(pairs)
    rng = random.Random(seed)
    agrees, kappas = [], []
    undefined = 0
    for _ in range(resamples):
        s = rng.choices(pairs, k=n)
        agrees.append(sum(1 for a, b in s if a == b) / n)
        k = cohen_kappa(s)
        if k is None:
            undefined += 1
        else:
            kappas.append(k)
    agrees.sort()
    kappas.sort()
    out = {
        "n": n,
        "agreement": agree,
        "agreement_lo": stats.quantile(agrees, 0.025),
        "agreement_hi": stats.quantile(agrees, 0.975),
        "kappa": kappa,
        "kappa_lo": stats.quantile(kappas, 0.025) if kappas else None,
        "kappa_hi": stats.quantile(kappas, 0.975) if kappas else None,
        "kappa_undefined_resamples": undefined,
        "judge_yes": sum(1 for a, _ in pairs if a),
        "human_yes": sum(1 for _, b in pairs if b),
    }
    return out


def score(csv_path: str, key_path: str | None = None) -> dict:
    csv_p = Path(csv_path)
    kp = Path(key_path) if key_path else key_path_for(csv_p)
    if not kp.exists():
        raise SystemExit(
            f"no judge key at {kp}; pass --key with the .key.json written by the export"
        )
    key = json.loads(kp.read_text())["labels"]
    with open(csv_p, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    results = {}
    for label, _ in LABELS:
        pairs = []
        for row in rows:
            judge = parse_yn(key.get(row["sample_id"], {}).get(label, ""))
            human = parse_yn(row.get(f"human_{label}", ""))
            if judge is not None and human is not None:
                pairs.append((judge, human))
        results[label] = agreement_stats(pairs)
    return results


def render_scores(results: dict) -> str:
    lines = [
        "| Label | Rows | Agreement [95% CI] | Cohen's kappa [95% CI] | Judge yes | Human yes |",
        "|---|---|---|---|---|---|",
    ]
    for label, desc in LABELS:
        r = results[label]
        if not r["n"]:
            lines.append(f"| {label} | 0 | n/a | n/a | | |")
            continue
        agree = f"{100 * r['agreement']:.1f}% [{100 * r['agreement_lo']:.1f}, {100 * r['agreement_hi']:.1f}]"
        if r["kappa"] is None:
            kap = "undefined (one rater gave a single answer throughout)"
        else:
            kap = f"{r['kappa']:.3f}"
            if r["kappa_lo"] is not None:
                kap += f" [{r['kappa_lo']:.3f}, {r['kappa_hi']:.3f}]"
        lines.append(
            f"| {label} | {r['n']} | {agree} | {kap} | {r['judge_yes']} | {r['human_yes']} |"
        )
    lines.append("")
    lines.append(
        "Kappa corrects agreement for chance. Rough reading: below 0.4 the judge is not a "
        "stand-in for a person on that label, 0.4 to 0.6 moderate, 0.6 to 0.8 substantial, "
        "above 0.8 near interchangeable. With about 30 rows the interval is wide; label more "
        "rows before leaning on a label whose interval crosses 0.4."
    )
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Judge calibration against human labels.")
    ap.add_argument("--judged", help="judged results file to sample from")
    ap.add_argument("--golden", help="golden file (export only)")
    ap.add_argument("--n", type=int, default=30)
    ap.add_argument("--seed", type=int, default=stats.SEED)
    ap.add_argument("--out", default="evals/results/calib.csv")
    ap.add_argument(
        "--negative-share",
        type=float,
        default=NEGATIVE_SHARE,
        help="share of the sample drawn from judge-negative calls (0 for none)",
    )
    ap.add_argument("--score", metavar="FILLED_CSV", help="score a filled CSV")
    ap.add_argument("--key", default=None, help="judge key (default: <csv>.key.json)")
    args = ap.parse_args(argv)

    if args.score:
        print(render_scores(score(args.score, args.key)))
        return 0
    if not args.judged or not args.golden:
        ap.error("export needs --judged and --golden (or use --score)")
    csv_path, key_path = export(
        args.judged, args.golden, args.n, args.out, args.seed, args.negative_share
    )
    info = json.loads(key_path.read_text())["sample"]
    print(f"wrote {csv_path} (label this) and {key_path} (judge labels, keep it alongside)")
    print(
        f"{info['judge_negative_rows']} of {info['rows']} rows are calls the judge marked "
        f"unfaithful or inaccurate ({info['judge_negative_eligible']} of "
        f"{info['eligible']} eligible calls), so the sample is enriched for judge negatives"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
