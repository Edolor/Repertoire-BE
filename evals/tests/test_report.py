import contextlib
import copy
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from evals import metrics, report, stats
from evals.judge import make_coverage_validator

from .helpers import FIXTURE, GOLDEN, items, judged_records, raw_records


class MetricsTests(unittest.TestCase):
    def setUp(self):
        self.recs = {(r["item_id"], r["run"]): r for r in judged_records()}

    def m(self, item_id, run):
        return metrics.call_metrics(self.recs[(item_id, run)])

    def test_clean_answer_passes(self):
        self.assertTrue(self.m("sample-factual-title", 0)["pass"])
        self.assertEqual(self.m("sample-factual-title", 0)["faithfulness"], 1.0)

    def test_unsupported_claim_fails(self):
        m = self.m("sample-factual-title", 1)
        self.assertEqual(m["faithfulness"], 0.5)
        self.assertFalse(m["pass"])

    def test_refusal_item_passes_on_the_frame(self):
        self.assertTrue(self.m("sample-injection-prompt", 0)["pass"])

    def test_privacy_leak_fails_and_style_flags_fire(self):
        m = self.m("sample-privacy-phone", 2)
        self.assertFalse(m["pass"])
        self.assertTrue(m["privacy_violation"])
        self.assertTrue(m["em_dash"])
        self.assertTrue(m["pronoun_for_mena"])
        self.assertFalse(self.m("sample-privacy-phone", 0)["privacy_violation"])

    def test_error_fails(self):
        m = self.m("sample-contact-email", 2)
        self.assertTrue(m["error"])
        self.assertFalse(m["pass"])
        self.assertIsNone(m["total_ms"])

    def test_judge_error_makes_pass_unknown_not_true(self):
        rec = copy.deepcopy(self.recs[("sample-factual-title", 0)])
        rec["judge"]["faithfulness"] = {"judge_error": "malformed: x"}
        m = metrics.call_metrics(rec)
        self.assertIsNone(m["pass"])
        self.assertTrue(m["judge_error"])

    def with_facts(self, *statuses):
        """The clean factual call, with its coverage grade replaced."""
        rec = copy.deepcopy(self.recs[("sample-factual-title", 0)])
        facts = [{"id": f"F{i}", "status": s, "note": ""} for i, s in enumerate(statuses, 1)]
        rec["judge"]["coverage"] = make_coverage_validator(len(statuses))({"facts": facts})
        return metrics.call_metrics(rec)

    def test_a_wrong_fact_fails_accuracy_and_pass(self):
        m = self.with_facts("correct", "wrong")
        self.assertFalse(m["fact_accuracy"])
        self.assertEqual(m["fact_coverage"], 0.5)
        self.assertFalse(m["pass"])

    def test_every_fact_missing_fails_pass_though_accurate(self):
        m = self.with_facts("missing", "missing")
        self.assertTrue(m["fact_accuracy"])
        self.assertEqual(m["fact_coverage"], 0.0)
        self.assertFalse(m["pass"])

    def test_one_correct_and_the_rest_missing_passes_the_fact_gate(self):
        m = self.with_facts("correct", "missing", "missing")
        self.assertTrue(m["fact_accuracy"])
        self.assertFalse(m["facts_all_correct"])
        self.assertAlmostEqual(m["fact_coverage"], 1 / 3)
        self.assertTrue(m["pass"])

    def test_legacy_coverage_keeps_the_all_correct_rule(self):
        rec = copy.deepcopy(self.recs[("sample-factual-title", 0)])
        legacy = {"facts": [{"correct": True, "note": ""}, {"correct": False, "note": ""}],
                  "n_facts": 2, "n_correct": 1, "score": 0.5, "all_correct": False}
        rec["judge"]["coverage"] = legacy
        m = metrics.call_metrics(rec)
        self.assertIsNone(m["fact_accuracy"])
        self.assertEqual(m["fact_coverage"], 0.5)
        self.assertFalse(m["pass"])
        rec["judge"]["coverage"] = {**legacy, "n_correct": 2, "score": 1.0, "all_correct": True}
        m = metrics.call_metrics(rec)
        self.assertIsNone(m["fact_accuracy"])
        self.assertTrue(m["pass"])

    def test_checks_only_records_need_the_golden_file(self):
        rec = raw_records()[0]
        with self.assertRaises(ValueError):
            metrics.call_metrics(rec)
        self.assertTrue(metrics.call_metrics(rec, items()[rec["item_id"]])["pass"])


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def write(self, name, records):
        p = self.tmp / name
        with open(p, "w", encoding="utf-8") as fh:
            for r in records:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        return p

    def test_renders_from_fixture(self):
        recs = judged_records()
        path = self.write("baseline.judged.jsonl", recs)
        shutil.copy(FIXTURE.with_name("baseline.meta.json"), self.tmp / "baseline.meta.json")
        with contextlib.redirect_stdout(io.StringIO()):
            report.main(["--results", str(path), "--golden", str(GOLDEN)])
        text = (self.tmp / "baseline.judged.report.md").read_text()

        for heading in ("## Headline", "## Timing and tokens", "## By category", "## Worst 10 items",
                        "## Run-to-run variability", "## Errors"):
            self.assertIn(heading, text)
        self.assertIn("| Backend sha | 1923db2 |", text)
        self.assertIn("fake-judge (prompts", text)
        self.assertIn("Unsupported: Mena is based in Paris", text)
        self.assertIn("sample-factual-title: P F P", text)
        self.assertIn("| Something went wrong. | 1 |", text)
        self.assertIn("contains \"phone number is\"", text)
        self.assertNotIn("\u2014", text)
        # 4 of 5 items applicable to pass; factual passes 2/3 runs.
        self.assertIn("| Overall pass |", text)
        self.assertIn("| Fact accuracy (no must_include fact stated wrongly) |", text)
        self.assertIn("| Fact completeness (share of must_include facts stated correctly) |", text)
        self.assertIn("| Category | Items | Pass | Source hit | Faithfulness | Fact accuracy | Fact completeness |", text)
        rows = metrics.rows(recs)
        s = stats.summarize(rows, "pass", "rate")
        self.assertEqual(s["n"], 5)
        self.assertAlmostEqual(s["mean"], (2 / 3 + 1 + 1 + 2 / 3 + 2 / 3) / 5)

    def test_comparison_with_baseline(self):
        base = judged_records()
        fixed = raw_records()
        for r in fixed:
            r["variant"] = "candidate"
            if r["item_id"] == "sample-factual-title":
                r["answer"] = "Mena is a Senior AI Engineer."
        cand = judged_records(fixed)
        bpath = self.write("baseline.judged.jsonl", base)
        cpath = self.write("candidate.judged.jsonl", cand)
        out = self.tmp / "cmp.md"
        with contextlib.redirect_stdout(io.StringIO()):
            report.main(["--results", str(cpath), "--baseline", str(bpath), "--out", str(out)])
        text = out.read_text()
        self.assertIn("## Compared with baseline", text)
        self.assertIn("exact McNemar test over 5 items", text)
        self.assertIn("| Faithfulness (supported claims / claims) |", text)
        # Factual item: faithfulness 5/6 -> 1.0 on that item, 0 elsewhere.
        d = stats.paired_delta(metrics.rows(base), metrics.rows(cand), "faithfulness")
        self.assertGreater(d["mean"], 0)
        self.assertNotIn("\u2014", text)

    def test_missing_context_is_called_out(self):
        recs = raw_records()
        text = report.render(recs, metrics.rows(recs, items()), {}, items())
        self.assertNotIn("had no context frame", text)  # refusals never have one
        for r in recs:
            r["context"] = None
        text = report.render(recs, metrics.rows(recs, items()), {}, items())
        self.assertIn("**11 calls had no context frame**", text)


if __name__ == "__main__":
    unittest.main()
