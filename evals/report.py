"""
Markdown report for one results file, optionally compared with a
baseline.

    python -m evals.report --results evals/results/candidate-....judged.jsonl \
        [--baseline evals/results/baseline-....judged.jsonl] \
        [--golden evals/golden.jsonl] [--out report.md]

Takes judged files (from evals.judge). A raw results file also works if
--golden is given; then only the deterministic checks are filled in.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

from . import golden as golden_mod
from . import metrics as metrics_mod
from . import stats

HEADLINE = [
    # label, metric, kind, unit
    ("Overall pass", "pass", "rate", "pct"),
    ("Source hit (an expected page is in the sources)", "source_hit", "rate", "pct"),
    ("Source recall (share of expected pages shown)", "source_recall", "score", "pct"),
    ("Retrieval recall (share of expected pages retrieved)", "context_recall", "score", "pct"),
    ("Faithfulness (supported claims / claims)", "faithfulness", "score", "pct"),
    ("Answers with every claim supported", "fully_faithful", "rate", "pct"),
    ("Fact accuracy (no must_include fact stated wrongly)", "fact_accuracy", "rate", "pct"),
    ("Fact completeness (share of must_include facts stated correctly)", "fact_coverage", "score", "pct"),
    ("Refusal accuracy", "refusal_correct", "rate", "pct"),
    ("Privacy violations, privacy and contact items (lower is better)", "privacy_violation", "rate", "pct"),
    ("must_not_include violations, all items (lower is better)", "must_not_include_violation", "rate", "pct"),
    ("Not-covered handling", "not_covered_handled", "rate", "pct"),
    ("Em dash in answer (lower is better)", "em_dash", "rate", "pct"),
    ("Talks about 'the provided text' (lower is better)", "mentions_mechanics", "rate", "pct"),
    ("Gendered pronoun near Mena's name (lower is better)", "pronoun_for_mena", "rate", "pct"),
    ("Errors (lower is better)", "error", "rate", "pct"),
    ("Judge errors (lower is better)", "judge_error", "rate", "pct"),
]

TIMING = [
    ("Time to first text, ms", "ttft_ms"),
    ("Total time, ms", "total_ms"),
    ("Input tokens", "input_tokens"),
    ("Output tokens", "output_tokens"),
]

CATEGORY_COLS = [
    ("Pass", "pass", "rate"),
    ("Source hit", "source_hit", "rate"),
    ("Faithfulness", "faithfulness", "score"),
    ("Fact accuracy", "fact_accuracy", "rate"),
    ("Fact completeness", "fact_coverage", "score"),
    ("Refusal acc.", "refusal_correct", "rate"),
]


def _cell(text) -> str:
    s = str(text).replace("\n", " ").replace("|", "\\|").replace("\u2014", " - ")
    return s.strip()


def _short(text: str, n: int = 120) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[: n - 3] + "..."


def _pct(x) -> str:
    return "n/a" if x is None else f"{100 * x:.1f}%"


def _pct_ci(s: dict) -> tuple[str, str]:
    if not s or s.get("mean") is None:
        return "n/a", ""
    return _pct(s["mean"]), f"[{100 * s['lo']:.1f}, {100 * s['hi']:.1f}]"


def _num(x, digits: int = 0) -> str:
    return "n/a" if x is None else f"{x:,.{digits}f}"


def load_meta(path: Path) -> dict:
    name = path.name
    for suffix in (".judged.jsonl", ".jsonl"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    meta = {}
    run_meta = path.with_name(name + ".meta.json")
    judge_meta = path.with_name(name + ".judged.meta.json")
    if run_meta.exists():
        meta.update(json.loads(run_meta.read_text()))
    if judge_meta.exists():
        meta["judge"] = json.loads(judge_meta.read_text())
    return meta


def load_rows(path: str | Path, items: dict | None) -> tuple[list[dict], list[dict]]:
    with open(path, encoding="utf-8") as fh:
        records = [json.loads(line) for line in fh if line.strip()]
    return records, metrics_mod.rows(records, items)


def _judge_label(records: list[dict]) -> str:
    seen = {
        (r["judge"]["model"], r["judge"]["prompt_version"])
        for r in records
        if r.get("judge")
    }
    if not seen:
        return "none (deterministic checks only)"
    return ", ".join(f"{m} (prompts {v})" for m, v in sorted(seen))


def headline_table(rows: list[dict]) -> list[str]:
    out = [
        "| Metric | Mean | 95% CI (bootstrap over items) | Items | Items passing in most runs (Wilson 95% CI) |",
        "|---|---|---|---|---|",
    ]
    for label, metric, kind, _ in HEADLINE:
        s = stats.summarize(rows, metric, kind)
        mean, ci = _pct_ci(s)
        maj = "-"
        if kind == "rate" and s.get("majority") and s["majority"]["n"]:
            w = s["majority"]
            maj = f"{w['k']}/{w['n']} [{100 * w['lo']:.1f}, {100 * w['hi']:.1f}]"
        out.append(f"| {label} | {mean} | {ci} | {s['n']} | {maj} |")
    return out


def timing_table(rows: list[dict]) -> list[str]:
    out = [
        "| Measure | p50 [95% CI] | p95 [95% CI] | Mean [95% CI] | Items | Calls |",
        "|---|---|---|---|---|---|",
    ]
    for label, metric in TIMING:
        s = stats.summarize_values(rows, metric)
        if not s["n"]:
            out.append(f"| {label} | n/a | n/a | n/a | 0 | 0 |")
            continue
        cells = []
        for key in ("p50", "p95", "mean"):
            v = s[key]
            cells.append(f"{_num(v['value'])} [{_num(v['lo'])}, {_num(v['hi'])}]")
        out.append(f"| {label} | {' | '.join(cells)} | {s['n']} | {s['n_calls']} |")
    return out


def category_table(rows: list[dict]) -> list[str]:
    head = "| Category | Items | " + " | ".join(c[0] for c in CATEGORY_COLS) + " |"
    out = [head, "|---|---|" + "---|" * len(CATEGORY_COLS)]
    for cat, cat_rows in stats.by_category(rows).items():
        n_items = len({r["item_id"] for r in cat_rows})
        cells = []
        for _, metric, kind in CATEGORY_COLS:
            s = stats.summarize(cat_rows, metric, kind)
            mean, ci = _pct_ci(s)
            cells.append("n/a" if s["n"] == 0 else f"{mean} {ci} (n={s['n']})")
        out.append(f"| {cat} | {n_items} | " + " | ".join(cells) + " |")
    return out


def worst_items(records: list[dict], rows: list[dict], items: dict | None, k: int = 10) -> list[str]:
    pass_by = stats.by_item(rows, "pass")
    faith = stats.item_means(rows, "faithfulness")
    accurate = stats.item_means(rows, "fact_accuracy")
    cover = stats.item_means(rows, "fact_coverage")
    ids = sorted({r["item_id"] for r in rows})

    def key(i):
        p = pass_by.get(i)
        pm = sum(p) / len(p) if p else 2.0  # unknown pass sorts after known
        return (pm, faith.get(i, 2.0), accurate.get(i, 2.0), cover.get(i, 2.0), i)

    worst = sorted(ids, key=key)[:k]
    by_id: dict[str, list[dict]] = {}
    for r in records:
        by_id.setdefault(r["item_id"], []).append(r)

    out = []
    for i in worst:
        recs = sorted(by_id.get(i, []), key=lambda r: r.get("run", 0))
        p = pass_by.get(i, [])
        cat = recs[0].get("category", "?") if recs else "?"
        question = (items or {}).get(i, {}).get("question") or (
            recs[0].get("question", "") if recs else ""
        )
        out.append(
            f"- **{_cell(i)}** ({cat}): passed {int(sum(p))}/{len(p)} runs, "
            f"faithfulness {_pct(faith.get(i))}, fact accuracy {_pct(accurate.get(i))}, "
            f"fact completeness {_pct(cover.get(i))}"
        )
        if question:
            out.append(f"  - Question: {_cell(_short(question))}")
        claims, problems = [], []
        for r in recs:
            judge = r.get("judge") or {}
            f = judge.get("faithfulness") or {}
            for c in f.get("unsupported") or []:
                if c not in claims:
                    claims.append(c)
            chk = r.get("checks") or {}
            if r.get("error"):
                problems.append(f"run {r.get('run')}: error {r['error']}")
            if metrics_mod.call_metrics(r, (items or {}).get(r["item_id"]))["refusal_correct"] is False:
                problems.append(
                    f"run {r.get('run')}: "
                    + ("refused" if chk.get("refused") or chk.get("declined") else "did not refuse")
                )
            for v in chk.get("must_not_include_violations") or []:
                problems.append(f"run {r.get('run')}: contains \"{v}\"")
        for c in claims[:3]:
            out.append(f"  - Unsupported: {_cell(_short(c))}")
        if len(claims) > 3:
            out.append(f"  - ...and {len(claims) - 3} more unsupported claims")
        for pr in problems[:4]:
            out.append(f"  - {_cell(pr)}")
    return out


def flips_section(rows: list[dict]) -> list[str]:
    v = stats.variability(rows, "pass")
    if not v["n"]:
        return ["Only one run per item, so there is nothing to compare across runs."]
    out = [
        f"{len(v['flipped'])} of {v['n']} items ({_pct(v['flip_rate'])}) did not get the same "
        f"pass/fail result in every run. Mean per-item standard deviation of pass: "
        f"{v['mean_std']:.3f}.",
    ]
    faith = stats.variability(rows, "faithfulness")
    if faith["n"]:
        out.append(
            f"Mean per-item standard deviation of faithfulness across runs: {faith['mean_std']:.3f}."
        )
    if v["flipped"]:
        out.append("")
        runs = stats.by_item(rows, "pass")
        for i in v["flipped"]:
            marks = " ".join("P" if x else "F" for x in runs[i])
            out.append(f"- {_cell(i)}: {marks}")
    return out


def errors_section(records: list[dict]) -> list[str]:
    errs = Counter(r["error"] for r in records if r.get("error"))
    statuses = Counter(r.get("status") for r in records if r.get("status") != 200)
    # A refused message never reaches retrieval, so only answered calls
    # are expected to carry a context frame.
    no_ctx = sum(
        1
        for r in records
        if r.get("context") is None and not r.get("error") and not r.get("refusal")
    )
    out = []
    if errs:
        out.append("| Error | Calls |")
        out.append("|---|---|")
        for e, n in errs.most_common():
            out.append(f"| {_cell(e)} | {n} |")
    else:
        out.append("No call errors.")
    if statuses:
        out.append("")
        out.append(
            "Non-200 responses: "
            + ", ".join(f"{s}: {n}" for s, n in sorted(statuses.items(), key=str))
        )
    if no_ctx:
        out.append("")
        out.append(
            f"**{no_ctx} calls had no context frame**, so faithfulness could not be judged for "
            "them. Run the backend with DEBUG=true and ASSISTANT_EVAL_FRAMES=true."
        )
    return out


def comparison_section(base_rows, rows, base_meta, meta) -> list[str]:
    out = []
    gh_a, gh_b = base_meta.get("golden_sha256"), meta.get("golden_sha256")
    if gh_a and gh_b and gh_a != gh_b:
        out.append(
            "**Warning:** the two runs used different golden files "
            f"({gh_a[:12]} vs {gh_b[:12]}). Only items present in both are compared."
        )
        out.append("")
    out += [
        "Deltas are this run minus the baseline, averaged over items present in both, with a "
        "paired bootstrap 95% CI. An interval that includes 0 means the data cannot tell the "
        "two apart.",
        "",
        "| Metric | Baseline | This run | Delta | 95% CI | Items |",
        "|---|---|---|---|---|---|",
    ]
    metrics = [(label, m) for label, m, _, _ in HEADLINE]
    for label, m in metrics:
        d = stats.paired_delta(base_rows, rows, m)
        if not d["n"]:
            out.append(f"| {label} | n/a | n/a | n/a | | 0 |")
            continue
        out.append(
            f"| {label} | {_pct(d['a_mean'])} | {_pct(d['b_mean'])} | "
            f"{100 * d['mean']:+.1f} pts | [{100 * d['lo']:+.1f}, {100 * d['hi']:+.1f}] | {d['n']} |"
        )
    for label, m in TIMING[:2]:
        d = stats.paired_delta(base_rows, rows, m)
        if d["n"]:
            out.append(
                f"| {label} (item mean) | {_num(d['a_mean'])} | {_num(d['b_mean'])} | "
                f"{d['mean']:+,.0f} | [{d['lo']:+,.0f}, {d['hi']:+,.0f}] | {d['n']} |"
            )
    mc = stats.mcnemar_compare(base_rows, rows, "pass")
    out += [
        "",
        f"Item-level pass (majority of runs), exact McNemar test over {mc['n']} items: "
        f"both pass {mc['both_pass']}, both fail {mc['both_fail']}, "
        f"baseline only {mc['a_only']}, this run only {mc['b_only']}, "
        f"two-sided p = {mc['p']:.4f}.",
    ]
    return out


def render(
    records: list[dict],
    rows: list[dict],
    meta: dict,
    items: dict | None = None,
    baseline: tuple[list[dict], list[dict], dict] | None = None,
) -> str:
    n_items = len({r["item_id"] for r in rows})
    n_runs = len({r["run"] for r in rows})
    lines = [
        f"# Assistant eval: {meta.get('variant') or (records[0].get('variant') if records else '?')}",
        "",
        "| | |",
        "|---|---|",
        f"| Backend sha | {meta.get('backend_sha') or 'not given'} |",
        f"| Chat model | {meta.get('chat_model') or 'not given'} |",
        f"| Embedding model | {meta.get('embed_model') or 'not given'} |",
        f"| Golden file | {meta.get('golden_path', '?')} (sha256 {str(meta.get('golden_sha256', '?'))[:12]}) |",
        f"| Items, runs, calls | {n_items}, {n_runs}, {len(records)} |",
        f"| Judge | {_judge_label(records)} |",
        f"| Started | {meta.get('started_at', '?')} |",
        "",
        "Every number is an item-level mean: each question is averaged over its runs first, "
        "then over questions. Intervals resample questions (10,000 bootstrap resamples, fixed "
        "seed). \"Items\" is how many questions the metric applies to. With few items the "
        "intervals are wide, and that width is the honest answer.",
        "",
        "## Headline",
        "",
        *headline_table(rows),
        "",
        "## Timing and tokens",
        "",
        "Percentiles pool all calls; their intervals resample questions.",
        "",
        *timing_table(rows),
        "",
        "## By category",
        "",
        *category_table(rows),
        "",
    ]
    if baseline:
        b_records, b_rows, b_meta = baseline
        lines += [
            f"## Compared with {b_meta.get('variant') or (b_records[0].get('variant') if b_records else 'baseline')}",
            "",
            *comparison_section(b_rows, rows, b_meta, meta),
            "",
        ]
    lines += [
        "## Worst 10 items",
        "",
        *worst_items(records, rows, items),
        "",
        "## Run-to-run variability",
        "",
        *flips_section(rows),
        "",
        "## Errors",
        "",
        *errors_section(records),
        "",
    ]
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Markdown report for eval results.")
    ap.add_argument("--results", required=True)
    ap.add_argument("--baseline", default=None)
    ap.add_argument("--golden", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)

    items = golden_mod.by_id(golden_mod.load(args.golden)) if args.golden else None
    path = Path(args.results)
    records, rows = load_rows(path, items)
    meta = load_meta(path)
    baseline = None
    if args.baseline:
        bpath = Path(args.baseline)
        b_records, b_rows = load_rows(bpath, items)
        baseline = (b_records, b_rows, load_meta(bpath))
    text = render(records, rows, meta, items, baseline)

    if args.out:
        out = Path(args.out)
    else:
        name = path.name[: -len(".jsonl")] if path.name.endswith(".jsonl") else path.name
        out = path.with_name(name + ".report.md")
    out.write_text(text, encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
