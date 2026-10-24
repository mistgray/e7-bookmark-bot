"""运势回归：独立枚举核对百分位、方案示例、门槛与大样本稳定性。"""
import math
import unittest

from bot.luck import TIERS, fmt_pct, luck, luck_single


def exact_mid_percentile(n, bk, md):
    """小样本直接枚举所有二项结果，使用方案原始的标准化指标。"""
    scale_b = math.sqrt(n * .04 * .96 + 1)
    scale_m = math.sqrt(n * .01 * .99 + 1)
    target = (bk - n * .04) / scale_b + (md - n * .01) / scale_m
    probabilities = []
    for b in range(n + 1):
        pb = math.comb(n, b) * .04 ** b * .96 ** (n - b)
        for m in range(n + 1):
            pm = math.comb(n, m) * .01 ** m * .99 ** (n - m)
            value = (b - n * .04) / scale_b + (m - n * .01) / scale_m
            if math.isclose(value, target, rel_tol=0, abs_tol=1e-12):
                probabilities.append(pb * pm * .5)
            elif value < target:
                probabilities.append(pb * pm)
    return math.fsum(probabilities) * 100


class LuckTests(unittest.TestCase):
    def test_joint_percentile_matches_exhaustive_distribution(self):
        for n in (0, 1, 4, 8):
            for bk in range(n + 1):
                for md in range(n + 1):
                    with self.subTest(n=n, bk=bk, md=md):
                        self.assertAlmostEqual(luck(n, bk, md)["pct"],
                                               exact_mid_percentile(n, bk, md), places=10)

    def test_single_percentile_matches_exact_binomial(self):
        for n in (1, 25, 100):
            for p in (.04, .01):
                for hits in (0, 1, n // 2, n):
                    probabilities = [math.comb(n, k) * p ** k * (1 - p) ** (n - k)
                                     for k in range(hits + 1)]
                    expected = (math.fsum(probabilities[:-1]) + probabilities[-1] / 2) * 100
                    self.assertAlmostEqual(luck_single(n, hits, p)["pct"], expected, places=10)

    def test_approved_examples(self):
        for n, bk, md, pct, tier in (
            (50, 2, 0, 36.55, "小非"),
            (50, 2, 1, 69.52, "小欧"),
            (100, 8, 0, 82.81, "欧"),
            (100, 0, 2, 19.10, "非"),
            (500, 20, 5, 51.40, "平"),
            (500, 30, 10, 99.83, "超级大欧皇"),
            (2000, 60, 10, .03, "超级大非酋"),
        ):
            with self.subTest(n=n, bk=bk, md=md):
                result = luck(n, bk, md)
                self.assertAlmostEqual(result["pct"], pct, delta=.006)
                self.assertEqual(result["tier"], tier)

    def test_no_output_uses_half_of_tie_mass(self):
        for n in (1, 25, 50, 100):
            self.assertAlmostEqual(luck(n, 0, 0)["pct"],
                                   50 * (.96 * .99) ** n, places=10)

    def test_more_output_never_reduces_percentile(self):
        for n in (25, 100, 500):
            for bk in (0, round(n * .04), round(n * .08)):
                for md in (0, round(n * .01), round(n * .02)):
                    pct = luck(n, bk, md)["pct"]
                    self.assertGreaterEqual(luck(n, bk + 1, md)["pct"], pct)
                    self.assertGreaterEqual(luck(n, bk, md + 1)["pct"], pct)

    def test_large_samples_near_expectation_are_not_bottom_tier(self):
        for n in (19000, 20000, 500000):
            with self.subTest(n=n):
                result = luck(n, round(n * .04), round(n * .01))
                self.assertTrue(math.isfinite(result["pct"]))
                self.assertGreater(result["pct"], 49)
                self.assertLess(result["pct"], 52)
                self.assertEqual(result["tier"], "平")
                for p in (.04, .01):
                    pct = luck_single(n, round(n * p), p)["pct"]
                    self.assertGreater(pct, 49)
                    self.assertLess(pct, 52)

    def test_large_extreme_results_remain_bounded(self):
        for bk, md in ((0, 0), (15000, 2500), (25000, 7500), (500000, 500000)):
            result = luck(500000, bk, md)
            self.assertTrue(math.isfinite(result["pct"]))
            self.assertGreaterEqual(result["pct"], 0)
            self.assertLessEqual(result["pct"], 100)

    def test_sample_gates_and_titles_are_preserved(self):
        for n in (0, 24, 25, 49, 50):
            result = luck(n, n, n)
            self.assertEqual(result["rated"], n >= 25)
            self.assertEqual(result["gate"], "25刷启用评价" if n < 25 else
                             "样本较少" if n < 50 else "")
        self.assertEqual([tier[0] for tier in TIERS], [98, 85, 72, 60, 40, 28, 15, 2, 0])
        self.assertEqual(fmt_pct(0), "1%")
        self.assertEqual(fmt_pct(100), "99%")


if __name__ == "__main__":
    unittest.main()
