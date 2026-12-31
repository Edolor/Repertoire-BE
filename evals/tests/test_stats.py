import math
import unittest

from evals import stats


def row(item, run, category="factual", **metrics):
    return {"item_id": item, "run": run, "category": category, "metrics": metrics}


class WilsonTests(unittest.TestCase):
    def test_seven_of_ten(self):
        # By hand: centre (0.7 + z^2/20) / (1 + z^2/10) = 0.644495,
        # half width z * sqrt(0.021 + z^2/400) / (1 + z^2/10) = 0.247718.
        w = stats.wilson(7, 10)
        self.assertAlmostEqual(w["p"], 0.7)
        self.assertAlmostEqual(w["lo"], 0.396774, places=5)
        self.assertAlmostEqual(w["hi"], 0.892209, places=5)

    def test_edges(self):
        self.assertEqual(stats.wilson(0, 0)["p"], None)
        self.assertEqual(stats.wilson(0, 5)["lo"], 0.0)
        self.assertEqual(stats.wilson(5, 5)["hi"], 1.0)
        self.assertGreater(stats.wilson(5, 5)["lo"], 0.5)


class McNemarTests(unittest.TestCase):
    def test_known_table(self):
        # 1 vs 9 discordant: 2 * (C(10,0) + C(10,1)) / 2^10 = 22/1024.
        self.assertAlmostEqual(stats.mcnemar_exact(1, 9), 22 / 1024)
        self.assertAlmostEqual(stats.mcnemar_exact(9, 1), 22 / 1024)

    def test_more_cases(self):
        self.assertAlmostEqual(stats.mcnemar_exact(0, 5), 2 / 32)
        self.assertEqual(stats.mcnemar_exact(2, 2), 1.0)  # capped at 1
        self.assertEqual(stats.mcnemar_exact(0, 0), 1.0)

    def test_binomial_cdf_is_exact(self):
        self.assertEqual(stats.binom_cdf_half(3, 6), (1 + 6 + 15 + 20) / 64)


class BootstrapTests(unittest.TestCase):
    def test_same_seed_same_interval(self):
        vals = [0.1, 0.4, 0.4, 0.9, 1.0, 0.0, 0.7]
        self.assertEqual(stats.bootstrap_ci(vals), stats.bootstrap_ci(vals))
        self.assertNotEqual(stats.bootstrap_ci(vals, seed=1), stats.bootstrap_ci(vals, seed=2))

    def test_constant_data_has_no_width(self):
        self.assertEqual(stats.bootstrap_ci([0.5] * 8), (0.5, 0.5))

    def test_interval_matches_normal_theory_roughly(self):
        # 50 of 100 at 1: standard error 0.05, so about 0.40 to 0.60.
        lo, hi = stats.bootstrap_ci([1.0] * 50 + [0.0] * 50)
        self.assertTrue(0.38 < lo < 0.42, lo)
        self.assertTrue(0.58 < hi < 0.62, hi)

    def test_quantile_interpolates(self):
        self.assertEqual(stats.quantile([1, 2, 3, 4], 0.5), 2.5)
        self.assertAlmostEqual(stats.quantile([1, 2, 3, 4], 0.95), 3.85)
        self.assertEqual(stats.quantile([7], 0.3), 7)

    def test_mean_ci_skips_none(self):
        s = stats.mean_ci([1.0, None, 0.0])
        self.assertEqual((s["n"], s["mean"]), (2, 0.5))


class ItemAggregationTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            row("a", 0, ok=True), row("a", 1, ok=False), row("a", 2, ok=True),
            row("b", 0, ok=False), row("b", 1, ok=False), row("b", 2, ok=True),
            row("c", 0, ok=True), row("c", 1, ok=True), row("c", 2, ok=True),
            row("d", 0, ok=None), row("d", 1, ok=None), row("d", 2, ok=None),
        ]

    def test_runs_are_averaged_within_items_first(self):
        means = stats.item_means(self.rows, "ok")
        self.assertEqual(set(means), {"a", "b", "c"})  # d never applied
        self.assertAlmostEqual(means["a"], 2 / 3)
        s = stats.summarize(self.rows, "ok", "rate")
        self.assertAlmostEqual(s["mean"], (2 / 3 + 1 / 3 + 1) / 3)
        self.assertEqual(s["n"], 3)
        # Majority: a passes, b fails, c passes.
        self.assertEqual((s["majority"]["k"], s["majority"]["n"]), (2, 3))

    def test_variability(self):
        v = stats.variability(self.rows, "ok")
        self.assertEqual(v["flipped"], ["a", "b"])
        self.assertAlmostEqual(v["flip_rate"], 2 / 3)
        sd = math.sqrt(1 / 3)  # sample std of (1, 0, 1)
        self.assertAlmostEqual(v["mean_std"], (sd + sd + 0) / 3)

    def test_even_runs_tie_is_a_fail(self):
        self.assertFalse(stats.majority([1.0, 0.0]))
        self.assertTrue(stats.majority([1.0, 1.0, 0.0]))

    def test_latency_percentiles_pool_calls(self):
        rows = [row("a", r, ms=v) for r, v in enumerate([100, 200, 300])] + [
            row("b", r, ms=v) for r, v in enumerate([400, 500, 600])
        ]
        s = stats.summarize_values(rows, "ms")
        self.assertEqual((s["n"], s["n_calls"]), (2, 6))
        self.assertEqual(s["p50"]["value"], 350)
        self.assertEqual(s["mean"]["value"], 350)
        self.assertLessEqual(s["p95"]["lo"], s["p95"]["value"])


class CompareTests(unittest.TestCase):
    def test_paired_delta_by_hand(self):
        a = [row("x", 0, s=0.0), row("y", 0, s=0.5), row("z", 0, s=1.0), row("w", 0, s=1.0)]
        b = [row("x", 0, s=1.0), row("y", 0, s=0.5), row("z", 0, s=1.0), row("v", 0, s=0.0)]
        d = stats.paired_delta(a, b, "s")
        self.assertEqual(d["n"], 3)  # only x, y, z are in both
        self.assertAlmostEqual(d["mean"], 1 / 3)
        self.assertAlmostEqual(d["a_mean"], 0.5)
        self.assertAlmostEqual(d["b_mean"], 2.5 / 3)
        self.assertEqual((d["only_a"], d["only_b"]), (1, 1))
        self.assertLessEqual(d["lo"], d["mean"])
        self.assertGreaterEqual(d["hi"], d["mean"])

    def test_identical_shift_has_a_point_interval(self):
        a = [row(str(i), 0, s=0.2) for i in range(6)]
        b = [row(str(i), 0, s=0.5) for i in range(6)]
        d = stats.paired_delta(a, b, "s")
        self.assertAlmostEqual(d["lo"], 0.3)
        self.assertAlmostEqual(d["hi"], 0.3)

    def test_mcnemar_on_item_majority(self):
        # Item outcomes (A, B): p1 (P, P), p2 (P, F), p3..p11 (F, P), p12 (F, F).
        a, b = [], []
        outcomes = [(1, 1), (1, 0)] + [(0, 1)] * 9 + [(0, 0)]
        for i, (pa, pb) in enumerate(outcomes):
            for r in range(3):
                a.append(row(f"p{i}", r, **{"pass": bool(pa)}))
                b.append(row(f"p{i}", r, **{"pass": bool(pb)}))
        mc = stats.mcnemar_compare(a, b)
        self.assertEqual((mc["a_only"], mc["b_only"], mc["both_pass"], mc["both_fail"]), (1, 9, 1, 1))
        self.assertAlmostEqual(mc["p"], 22 / 1024)
        both = stats.compare(a, b, ["pass"])
        self.assertAlmostEqual(both["deltas"]["pass"]["mean"], 8 / 12)


if __name__ == "__main__":
    unittest.main()
