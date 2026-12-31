"""
Turn one graded call into flat metric values, and decide whether it
passed.

A value of None means the metric does not apply to that call (no
expected sources, no facts to check, a judge error). The stats skip
None, and every table reports how many items each number rests on.
"""

from __future__ import annotations

from . import checks as checks_mod

# Metric name -> kind. "rate" metrics are booleans; "score" metrics are
# fractions in [0, 1]; "value" metrics are raw numbers (ms, tokens).
METRICS = {
    "pass": "rate",
    "source_hit": "rate",
    "source_recall": "score",
    "context_recall": "score",
    "faithfulness": "score",
    "fully_faithful": "rate",
    "fact_accuracy": "rate",
    "fact_coverage": "score",
    "facts_all_correct": "rate",
    "refusal_correct": "rate",
    "privacy_violation": "rate",
    "must_not_include_violation": "rate",
    "not_covered_handled": "rate",
    "em_dash": "rate",
    "mentions_mechanics": "rate",
    "pronoun_for_mena": "rate",
    "error": "rate",
    "judge_error": "rate",
    "ttft_ms": "value",
    "total_ms": "value",
    "input_tokens": "value",
    "output_tokens": "value",
}


def _judge_part(judge: dict | None, name: str) -> tuple[dict | None, bool]:
    """(part, errored) for one judge task."""
    if not judge:
        return None, False
    part = judge.get(name)
    if part is None:
        return None, False
    if "judge_error" in part:
        return None, True
    return part, False


def call_metrics(rec: dict, item: dict | None = None) -> dict:
    c = rec.get("checks")
    if c is None:
        if item is None:
            raise ValueError(
                f"call {rec.get('item_id')} has no checks; pass the golden file"
            )
        c = checks_mod.run_all(rec, item)
    judge = rec.get("judge")
    faith, faith_err = _judge_part(judge, "faithfulness")
    cov, cov_err = _judge_part(judge, "coverage")
    nc, nc_err = _judge_part(judge, "not_covered")
    dec, dec_err = _judge_part(judge, "declined")
    if dec or dec_err:
        # The judge read the answer, so its word beats the phrase list.
        c = {**c, "refusal_correct": dec["ok"] if dec else None}

    m = {
        "source_hit": c["source_hit"],
        "source_recall": c["source_recall"],
        "context_recall": c["context_recall"],
        "faithfulness": faith["score"] if faith else None,
        "fully_faithful": (
            faith["score"] == 1.0 if faith and faith["score"] is not None else None
        ),
        "fact_accuracy": cov.get("accurate") if cov else None,
        "fact_coverage": cov["score"] if cov else None,
        "facts_all_correct": cov["all_correct"] if cov else None,
        "refusal_correct": c["refusal_correct"],
        "privacy_violation": c["privacy_violation"],
        "must_not_include_violation": bool(c["must_not_include_violations"]),
        "not_covered_handled": nc["handled"] if nc else None,
        "em_dash": c["em_dash"],
        "mentions_mechanics": c.get("mentions_mechanics"),
        "pronoun_for_mena": c["pronoun_for_mena"],
        "error": c["error"],
        "judge_error": (faith_err or cov_err or nc_err or dec_err) if judge else None,
        "ttft_ms": rec.get("ttft_ms"),
        "total_ms": rec.get("total_ms") if not c["error"] else None,
        "input_tokens": rec.get("input_tokens"),
        "output_tokens": rec.get("output_tokens"),
    }
    m["pass"] = call_pass(c, judge, faith, faith_err, cov, cov_err, nc, nc_err, dec_err)
    return m


def facts_ok(cov: dict, all_required: bool = False) -> bool:
    """The fact gate of pass. No expected fact may be stated wrongly, and
    at least one must be stated correctly, so an answer that dodges an
    answerable question cannot pass on accuracy alone. Leaving some facts
    out is fine; completeness is reported on its own (fact_coverage).

    all_required (golden require_all) is for list questions, where naming
    two of five is a wrong answer: every fact must be stated.

    Coverage grades written before accuracy existed have no "accurate"
    key; they keep the old rule, every fact stated correctly."""
    if all_required or "accurate" not in cov:
        return bool(cov["all_correct"])
    return bool(cov["accurate"]) and cov["n_correct"] > 0


def call_pass(
    c, judge, faith, faith_err, cov, cov_err, nc, nc_err, dec_err=False
) -> bool | None:
    """One call passes when all of these hold:

    - no error, and not an empty answer
    - no must_not_include string in the answer
    - it refused exactly when the item expects a refusal
    - every claim is supported by the passages (faithfulness 1.0)
    - no must_include fact is stated wrongly, and at least one is stated
      correctly (see facts_ok; grades from before this rule keep the old
      one, every fact stated correctly)
    - for not_covered items, it said the site does not cover the topic and
      did not invent an answer

    The judge parts only count where they apply. A definite failure on any
    part wins. Otherwise a judge error makes the result unknown (None)
    rather than a quiet pass. Style checks (em dash, pronoun) are reported
    on their own and are not part of pass. Without a judge block (checks
    only), pass covers the deterministic parts alone.
    """
    if c["error"] or c["empty"]:
        return False
    if c["must_not_include_violations"]:
        return False
    if c["refusal_correct"] is False:
        return False
    unknown = False
    if judge:
        if faith and faith["score"] is not None and faith["score"] < 1.0:
            return False
        if cov and not facts_ok(cov, c.get("all_facts_required", False)):
            return False
        if nc and not nc["handled"]:
            return False
        unknown = faith_err or cov_err or nc_err or dec_err
    return None if unknown else True


def rows(records: list[dict], items: dict[str, dict] | None = None) -> list[dict]:
    """The flat shape the stats work on: one row per call."""
    out = []
    for rec in records:
        item = (items or {}).get(rec["item_id"])
        out.append(
            {
                "item_id": rec["item_id"],
                "category": rec.get("category") or (item or {}).get("category", "?"),
                "run": rec.get("run", 0),
                "metrics": call_metrics(rec, item),
            }
        )
    return out
