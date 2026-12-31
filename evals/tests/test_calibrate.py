import csv
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from evals import calibrate

from .helpers import GOLDEN, judged_records


class KappaTests(unittest.TestCase):
    def test_known_table(self):
        # Judge yes/human yes 20, yes/no 5, no/yes 10, no/no 15:
        # po = 35/50 = 0.7, pe = 0.5*0.6 + 0.5*0.4 = 0.5, kappa = 0.4.
        pairs = [(True, True)] * 20 + [(True, False)] * 5 + [(False, True)] * 10 + [(False, False)] * 15
        self.assertAlmostEqual(calibrate.cohen_kappa(pairs), 0.4)
        s = calibrate.agreement_stats(pairs, resamples=2000)
        self.assertAlmostEqual(s["agreement"], 0.7)
        self.assertLess(s["kappa_lo"], 0.4)
        self.assertGreater(s["kappa_hi"], 0.4)

    def test_perfect_and_undefined(self):
        self.assertEqual(calibrate.cohen_kappa([(True, True), (False, False)]), 1.0)
        self.assertIsNone(calibrate.cohen_kappa([(True, True)] * 4))

    def test_parse_yes_no(self):
        self.assertTrue(calibrate.parse_yn(" Yes "))
        self.assertFalse(calibrate.parse_yn("n"))
        self.assertIsNone(calibrate.parse_yn(""))


class SampleTests(unittest.TestCase):
    def test_every_category_gets_a_row_and_questions_are_spread(self):
        recs = [{"item_id": f"{c}{i}", "category": c, "run": r}
                for c, k in (("a", 6), ("b", 3), ("c", 1)) for i in range(k) for r in range(3)]
        # 30 calls (a 18, b 9, c 3), n = 5: one each, then the last two by
        # largest remainder of 18/30*2 = 1.2, 9/30*2 = 0.6, 3/30*2 = 0.2.
        picked = calibrate.stratified_sample(recs, 5)
        cats = sorted(r["category"] for r in picked)
        self.assertEqual(cats, ["a", "a", "b", "b", "c"])
        self.assertEqual(len({r["item_id"] for r in picked}), 5)
        self.assertEqual(calibrate.stratified_sample(recs, 5), picked)  # seeded

    def test_judge_negatives_are_oversampled(self):
        recs = [{"item_id": f"{c}{i}", "category": c, "run": 0, "neg": i < 2}
                for c in ("a", "b") for i in range(30)]
        neg = lambda r: r["neg"]  # noqa: E731
        # 4 negatives in 60 calls. Without enrichment a sample of 12 would
        # hold about one; with a third it holds 4 (every negative there is).
        picked = calibrate.stratified_sample(recs, 12, is_negative=neg, negative_share=1 / 3)
        self.assertEqual(len(picked), 12)
        self.assertEqual(sum(r["neg"] for r in picked), 4)
        self.assertEqual(len({id(r) for r in picked}), 12)
        self.assertEqual({r["category"] for r in picked}, {"a", "b"})
        # With more negatives than the quota, the quota is the floor.
        many = [dict(r, neg=int(r["item_id"][1:]) < 20) for r in recs]
        picked = calibrate.stratified_sample(many, 9, is_negative=neg, negative_share=1 / 3)
        self.assertGreaterEqual(sum(r["neg"] for r in picked), 3)
        # A share of 0 is the plain stratified sample.
        self.assertEqual(
            calibrate.stratified_sample(recs, 12, is_negative=neg, negative_share=0),
            calibrate.stratified_sample(recs, 12),
        )

    def test_judge_negative_means_unfaithful_or_inaccurate(self):
        self.assertTrue(calibrate.is_judge_negative({"faithful": "no", "facts_accurate": ""}))
        self.assertTrue(calibrate.is_judge_negative({"faithful": "yes", "facts_accurate": "no"}))
        self.assertFalse(calibrate.is_judge_negative({"faithful": "yes", "facts_accurate": "", "overall_pass": "no"}))

    def test_never_asks_for_more_than_exists(self):
        recs = [{"item_id": "x", "category": "a", "run": 0}]
        self.assertEqual(len(calibrate.stratified_sample(recs, 30)), 1)


class RoundTripTests(unittest.TestCase):
    def test_export_then_score(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        judged = tmp / "baseline.judged.jsonl"
        with open(judged, "w", encoding="utf-8") as fh:
            for r in judged_records():
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
        out = tmp / "calib.csv"
        csv_path, key_path = calibrate.export(str(judged), str(GOLDEN), 30, str(out))
        with open(csv_path, newline="", encoding="utf-8") as fh:
            rows = list(csv.DictReader(fh))
        # 15 calls less the one error: asking for 30 gives what exists. The
        # judge's labels stay out of the CSV.
        self.assertEqual(len(rows), 14)
        self.assertFalse([c for c in rows[0] if c.startswith("judge")])
        self.assertIn("human_facts_accurate", rows[0])
        self.assertNotIn("human_facts_correct", rows[0])
        keyfile = json.loads(key_path.read_text())
        key = keyfile["labels"]
        self.assertEqual(keyfile["sample"]["rows"], 14)
        self.assertGreaterEqual(keyfile["sample"]["judge_negative_rows"], 1)

        # The human agrees with the judge everywhere except one pass label.
        flipped = False
        for row in rows:
            k = key[row["sample_id"]]
            row["human_faithful"] = k["faithful"]
            row["human_facts_accurate"] = k["facts_accurate"]
            p = k["overall_pass"]
            if not flipped and p == "yes":
                p, flipped = "no", True
            row["human_overall_pass"] = p
        with open(csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)

        res = calibrate.score(str(csv_path))
        self.assertEqual(res["faithful"]["agreement"], 1.0)
        # Facts are labelled only where the item has facts to check.
        self.assertGreater(res["facts_accurate"]["n"], 0)
        self.assertLess(res["facts_accurate"]["n"], 14)
        self.assertEqual(res["facts_accurate"]["agreement"], 1.0)
        n = res["overall_pass"]["n"]
        self.assertAlmostEqual(res["overall_pass"]["agreement"], (n - 1) / n)
        text = calibrate.render_scores(res)
        self.assertIn("| overall_pass |", text)
        self.assertIn("| facts_accurate |", text)
        self.assertNotIn("\u2014", text)


if __name__ == "__main__":
    unittest.main()
