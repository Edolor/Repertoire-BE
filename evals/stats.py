"""
Statistics for eval results, standard library only.

The unit of analysis is the golden item, not the call. Repeated runs of
one question are not independent samples of the question set, so each
metric is first averaged over runs within an item, and every confidence
interval then resamples items. Pooling calls would count one question
three times and give intervals that look tighter than the data supports.

- mean_ci: item-level mean with a 95% percentile bootstrap CI (10,000
  resamples, fixed seed, so the same data always gives the same interval)
- wilson: 95% Wilson score interval for a count of passes
- majority pass: an item passes when more than half of its runs pass
  (use an odd number of runs; with an even number a tie counts as a fail)
- compare: per-item paired deltas between two variants with a paired
  bootstrap CI, and an exact McNemar test on item-level pass/fail
"""

from __future__ import annotations

import math
import random
import statistics
from collections import defaultdict

SEED = 20261205
RESAMPLES = 10_000
Z95 = 1.959963984540054


def _num(v) -> float | None:
    if v is None:
        return None
    if isinstance(v, bool):
        return 1.0 if v else 0.0
    return float(v)


def quantile(sorted_vals: list[float], q: float) -> float:
    """Linear interpolation between closest ranks (numpy's default)."""
    if not sorted_vals:
        raise ValueError("no values")
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = math.ceil(pos)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def bootstrap_ci(
    values: list[float],
    stat=None,
    resamples: int = RESAMPLES,
    seed: int = SEED,
    alpha: float = 0.05,
) -> tuple[float, float]:
    """Percentile bootstrap CI for stat(values) (the mean by default)."""
    if not values:
        raise ValueError("no values")
    stat = stat or (lambda xs: sum(xs) / len(xs))
    rng = random.Random(seed)
    n = len(values)
    draws = sorted(stat(rng.choices(values, k=n)) for _ in range(resamples))
    return quantile(draws, alpha / 2), quantile(draws, 1 - alpha / 2)


def mean_ci(values: list[float], **kw) -> dict:
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0, "mean": None, "lo": None, "hi": None}
    lo, hi = bootstrap_ci(values, **kw)
    return {"n": len(values), "mean": sum(values) / len(values), "lo": lo, "hi": hi}


def wilson(k: int, n: int, z: float = Z95) -> dict:
    if n == 0:
        return {"k": 0, "n": 0, "p": None, "lo": None, "hi": None}
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return {"k": k, "n": n, "p": p, "lo": max(0.0, centre - half), "hi": min(1.0, centre + half)}


def binom_cdf_half(k: int, n: int) -> float:
    """P(X <= k) for X ~ Binomial(n, 0.5), exact with integers."""
    return sum(math.comb(n, i) for i in range(k + 1)) / 2**n


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value from the discordant counts.

    b: items that pass under A and fail under B; c: the reverse. Under the
    null each discordant item is a fair coin, so the test is a binomial
    test of min(b, c) out of b + c at p = 0.5, doubled and capped at 1.
    """
    n = b + c
    if n == 0:
        return 1.0
    return min(1.0, 2 * binom_cdf_half(min(b, c), n))


# ---- grouping by item ----------------------------------------------------


def by_item(rows: list[dict], metric: str) -> dict[str, list[float]]:
    """item_id -> the metric's non-None values across runs, in run order."""
    out: dict[str, list[float]] = defaultdict(list)
    for row in sorted(rows, key=lambda r: (r["item_id"], r["run"])):
        v = _num(row["metrics"].get(metric))
        if v is not None:
            out[row["item_id"]].append(v)
    return dict(out)


def item_means(rows: list[dict], metric: str) -> dict[str, float]:
    return {k: sum(v) / len(v) for k, v in by_item(rows, metric).items() if v}


def majority(values: list[float]) -> bool | None:
    if not values:
        return None
    return sum(values) > len(values) / 2


def item_majority(rows: list[dict], metric: str) -> dict[str, bool]:
    return {k: majority(v) for k, v in by_item(rows, metric).items() if v}


def summarize(rows: list[dict], metric: str, kind: str) -> dict:
    """Headline numbers for one metric over a set of rows."""
    if kind == "value":
        return summarize_values(rows, metric)
    means = item_means(rows, metric)
    out = mean_ci(list(means.values()))
    if kind == "rate":
        maj = item_majority(rows, metric)
        out["majority"] = wilson(sum(1 for v in maj.values() if v), len(maj))
    return out


def summarize_values(rows: list[dict], metric: str) -> dict:
    """Mean, p50 and p95 for latency and token counts.

    The percentiles pool all calls, and their CIs resample items (all of
    an item's calls go in or out together), so a slow question counts
    once per run but cannot narrow the interval by being repeated.
    """
    groups = [g for g in by_item(rows, metric).values() if g]
    if not groups:
        return {"n": 0, "n_calls": 0, "mean": None, "p50": None, "p95": None}
    flat = sorted(v for g in groups for v in g)

    def pct(q):
        def stat(sample_groups):
            vals = sorted(v for g in sample_groups for v in g)
            return quantile(vals, q)

        return stat

    def mean_of(sample_groups):
        vals = [v for g in sample_groups for v in g]
        return sum(vals) / len(vals)

    out = {"n": len(groups), "n_calls": len(flat)}
    for name, q in (("p50", 0.5), ("p95", 0.95)):
        lo, hi = bootstrap_ci(groups, stat=pct(q))
        out[name] = {"value": quantile(flat, q), "lo": lo, "hi": hi}
    lo, hi = bootstrap_ci(groups, stat=mean_of)
    out["mean"] = {"value": sum(flat) / len(flat), "lo": lo, "hi": hi}
    return out


def variability(rows: list[dict], metric: str = "pass") -> dict:
    """Run-to-run spread: mean per-item standard deviation, and the share
    of items whose outcome is not the same in every run."""
    groups = {k: v for k, v in by_item(rows, metric).items() if len(v) >= 2}
    if not groups:
        return {"n": 0, "mean_std": None, "flip_rate": None, "flipped": []}
    stds = [statistics.stdev(v) for v in groups.values()]
    flipped = sorted(k for k, v in groups.items() if len(set(v)) > 1)
    return {
        "n": len(groups),
        "mean_std": sum(stds) / len(stds),
        "flip_rate": len(flipped) / len(groups),
        "flipped": flipped,
    }


def by_category(rows: list[dict]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        out[row["category"]].append(row)
    return dict(sorted(out.items()))


# ---- comparing two variants ----------------------------------------------


def paired_delta(a_rows: list[dict], b_rows: list[dict], metric: str, **kw) -> dict:
    """Mean of (B - A) over items present in both, with a paired bootstrap
    CI: items are resampled as pairs, which keeps the per-item
    correlation that makes a paired comparison sharper than two separate
    intervals."""
    a, b = item_means(a_rows, metric), item_means(b_rows, metric)
    common = sorted(set(a) & set(b))
    deltas = [b[k] - a[k] for k in common]
    out = mean_ci(deltas, **kw)
    out["a_mean"] = sum(a[k] for k in common) / len(common) if common else None
    out["b_mean"] = sum(b[k] for k in common) / len(common) if common else None
    out["only_a"] = len(set(a) - set(b))
    out["only_b"] = len(set(b) - set(a))
    return out


def mcnemar_compare(a_rows: list[dict], b_rows: list[dict], metric: str = "pass") -> dict:
    a, b = item_majority(a_rows, metric), item_majority(b_rows, metric)
    common = sorted(set(a) & set(b))
    b_count = sum(1 for k in common if a[k] and not b[k])  # A pass, B fail
    c_count = sum(1 for k in common if not a[k] and b[k])  # A fail, B pass
    return {
        "n": len(common),
        "both_pass": sum(1 for k in common if a[k] and b[k]),
        "both_fail": sum(1 for k in common if not a[k] and not b[k]),
        "a_only": b_count,
        "b_only": c_count,
        "p": mcnemar_exact(b_count, c_count),
    }


def compare(a_rows: list[dict], b_rows: list[dict], metrics: list[str]) -> dict:
    """Paired deltas for each metric, plus McNemar on item-level pass."""
    return {
        "deltas": {m: paired_delta(a_rows, b_rows, m) for m in metrics},
        "mcnemar_pass": mcnemar_compare(a_rows, b_rows, "pass"),
    }
