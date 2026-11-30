"""纯标准库回归测试：分布函数、α/ICC 置信区间、完整 ANCOVA 推断与 Holm-Bonferroni 校正。"""
from __future__ import annotations

from fractions import Fraction
import io
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import contextlib

import metrics


def _fraction_ols_solve(x_rows: list[list[Fraction]], y_vals: list[Fraction]) -> tuple[list[Fraction], Fraction]:
    """独立有理数正规方程求解 (X^T X) beta = X^T y 与 SSE，用于无舍入对照。"""
    n = len(x_rows)
    k = len(x_rows[0])
    xtx = [
        [sum(x_rows[r][i] * x_rows[r][j] for r in range(n)) for j in range(k)]
        for i in range(k)
    ]
    xty = [sum(x_rows[r][i] * y_vals[r] for r in range(n)) for i in range(k)]

    # 增广 [X^T X | I | X^T y] 做精确高斯-约旦消元
    aug = [
        xtx[i] + [Fraction(1 if i == j else 0) for j in range(k)] + [xty[i]]
        for i in range(k)
    ]
    for col in range(k):
        pivot = next(r for r in range(col, k) if aug[r][col] != 0)
        aug[col], aug[pivot] = aug[pivot], aug[col]
        div = aug[col][col]
        aug[col] = [val / div for val in aug[col]]
        for r in range(k):
            if r != col and aug[r][col] != 0:
                factor = aug[r][col]
                aug[r] = [aug[r][c] - factor * aug[col][c] for c in range(2 * k + 1)]

    beta = [aug[i][2 * k] for i in range(k)]
    inv_22 = aug[2][k + 2]
    sse = sum((y_vals[r] - sum(x_rows[r][j] * beta[j] for j in range(k))) ** 2 for r in range(n))
    return beta, sse, inv_22  # type: ignore[return-value]


class SpecialFunctionsTests(unittest.TestCase):
    def test_betainc_symmetry_and_analytical_identities(self):
        for a, b, x in ((0.5, 0.5, 0.25), (2.5, 7.0, 0.4), (15.0, 3.5, 0.85), (100.0, 2.0, 0.99)):
            left = metrics.betainc(a, b, x)
            right = 1.0 - metrics.betainc(b, a, 1.0 - x)
            self.assertAlmostEqual(left, right, places=12)

        # I_x(0.5, 0.5) = (2 / pi) * arcsin(sqrt(x))
        for x in (0.01, 0.25, 0.5, 0.75, 0.99):
            expected = (2.0 / math.pi) * math.asin(math.sqrt(x))
            self.assertAlmostEqual(metrics.betainc(0.5, 0.5, x), expected, places=12)

        # I_x(a, 1) = x^a, I_x(1, b) = 1 - (1 - x)^b
        self.assertAlmostEqual(metrics.betainc(3.5, 1.0, 0.6), 0.6 ** 3.5, places=13)
        self.assertAlmostEqual(metrics.betainc(1.0, 4.0, 0.3), 1.0 - 0.7 ** 4, places=13)
        self.assertEqual(0.0, metrics.betainc(2.0, 3.0, 0.0))
        self.assertEqual(1.0, metrics.betainc(2.0, 3.0, 1.0))

    def test_t_distribution_closed_form_and_round_trip(self):
        # df = 1 (Cauchy): CDF(t) = 0.5 + arctan(t) / pi
        for t_val in (-10.0, -1.0, 0.0, 1.0, 12.7062047364):
            expected = 0.5 + math.atan(t_val) / math.pi
            self.assertAlmostEqual(metrics.t_cdf(t_val, 1.0), expected, places=12)

        # df = 2: CDF(t) = 0.5 + t / (2 * sqrt(2 + t^2))
        for t_val in (-5.0, -1.5, 0.0, 2.0, 4.30265272991):
            expected = 0.5 + t_val / (2.0 * math.sqrt(2.0 + t_val * t_val))
            self.assertAlmostEqual(metrics.t_cdf(t_val, 2.0), expected, places=12)

        # Quantile round-trip across dfs
        for df in (1.0, 2.0, 5.0, 25.0, 120.0):
            for p in (0.001, 0.025, 0.5, 0.975, 0.9995):
                q = metrics.t_ppf(p, df)
                self.assertAlmostEqual(metrics.t_cdf(q, df), p, places=11)

        # Known published two-sided 5% critical value t_{0.975, 10}
        self.assertAlmostEqual(metrics.t_ppf(0.975, 10.0), 2.2281388519649385, places=10)
        self.assertAlmostEqual(metrics.t_two_sided_p(1e200, 10.0), 0.0, places=15)

    def test_f_distribution_closed_form_and_round_trip(self):
        # F(2, 2): CDF(f) = f / (f + 1), SF(f) = 1 / (f + 1)
        for f_val in (0.1, 1.0, 3.5, 19.0, 1000.0):
            self.assertAlmostEqual(metrics.f_cdf(f_val, 2.0, 2.0), f_val / (f_val + 1.0), places=12)
            self.assertAlmostEqual(metrics.f_sf(f_val, 2.0, 2.0), 1.0 / (f_val + 1.0), places=12)

        # F(2, d2): SF(f) = (d2 / (2*f + d2))^(d2 / 2)
        for d2 in (3.0, 10.0, 25.0):
            for f_val in (0.5, 2.5, 12.0):
                expected_sf = (d2 / (2.0 * f_val + d2)) ** (d2 / 2.0)
                self.assertAlmostEqual(metrics.f_sf(f_val, 2.0, d2), expected_sf, places=12)

        for d1, d2 in ((1.0, 8.0), (5.0, 20.0), (24.0, 48.0)):
            for p in (0.025, 0.5, 0.95, 0.975, 0.999):
                q = metrics.f_ppf(p, d1, d2)
                self.assertAlmostEqual(metrics.f_cdf(q, d1, d2), p, places=10)

        # F(1, df) == t(df)^2
        for df in (3.0, 15.0, 58.0):
            t_crit = metrics.t_ppf(0.975, df)
            f_crit = metrics.f_ppf(0.95, 1.0, df)
            self.assertAlmostEqual(t_crit * t_crit, f_crit, places=10)

        # Tiny f_val with d1 <= 1 avoids 1 - one_minus_x catastrophic cancellation
        for f_tiny, d1, d2 in ((1e-15, 1.0, 100.0), (1e-14, 1.0, 100.0), (1e-15, 0.5, 50.0)):
            sf_val = metrics.f_sf(f_tiny, d1, d2)
            cdf_comp = 1.0 - metrics.f_cdf(f_tiny, d1, d2)
            self.assertLess(abs(sf_val - cdf_comp), 1e-15)
            self.assertLess(sf_val, 1.0)


class AlphaAndIccConfidenceTests(unittest.TestCase):
    def test_cronbach_alpha_ci_pivot_exact_and_perfect_edge(self):
        perfect = [[1.0, 1.0, 1.0], [2.0, 2.0, 2.0], [4.0, 4.0, 4.0]]
        res_perf = metrics.cronbach_alpha_ci(perfect)
        self.assertEqual(1.0, res_perf["alpha"])
        self.assertEqual(1.0, res_perf["ci_low"])
        self.assertEqual(1.0, res_perf["ci_high"])

        mat = [
            [1.0, 2.0, 1.5, 2.0],
            [2.0, 2.5, 3.0, 2.0],
            [3.5, 3.0, 4.0, 3.5],
            [4.0, 4.5, 4.0, 5.0],
            [5.0, 4.5, 5.5, 5.0],
            [2.5, 3.0, 2.0, 3.5],
        ]
        res = metrics.cronbach_alpha_ci(mat, confidence=0.95)
        self.assertLess(res["ci_low"], res["alpha"])
        self.assertLess(res["alpha"], res["ci_high"])
        # Verify Feldt pivot: (1 - ci_low) / (1 - alpha) == F_{0.975}(df1, df2)
        f_hi = (1.0 - res["ci_low"]) / (1.0 - res["alpha"])
        f_lo = (1.0 - res["ci_high"]) / (1.0 - res["alpha"])
        self.assertAlmostEqual(metrics.f_cdf(f_hi, res["df1"], res["df2"]), 0.975, places=10)
        self.assertAlmostEqual(metrics.f_cdf(f_lo, res["df1"], res["df2"]), 0.025, places=10)

        with self.assertRaises(ValueError):
            metrics.cronbach_alpha_ci(mat, confidence=1.0)
        with self.assertRaises(ValueError):
            metrics.cronbach_alpha_ci(mat, confidence=0.0)

    def test_icc_a1_ci_perfect_degenerate_and_satterthwaite(self):
        identical = [[1.0, 1.0], [2.0, 2.0], [3.0, 3.0], [4.0, 4.0]]
        res_perf = metrics.icc_a1_ci(identical)
        self.assertEqual(1.0, res_perf["icc_a1"])
        self.assertEqual(1.0, res_perf["ci_low"])
        self.assertEqual(1.0, res_perf["ci_high"])

        # Zero row variance -> Satterthwaite v = 0 -> ValueError
        zero_row_var = [[1.0, 4.0], [4.0, 1.0]]
        with self.assertRaises(ValueError):
            metrics.icc_a1_ci(zero_row_var)

        # Multi-rater noisy targets
        targets = [
            [1.0, 1.5, 1.2],
            [2.0, 2.2, 2.5],
            [3.1, 2.9, 3.4],
            [4.0, 4.3, 3.8],
            [5.0, 4.7, 5.1],
            [2.6, 2.4, 2.8],
            [3.7, 3.9, 3.5],
        ]
        res = metrics.icc_a1_ci(targets, confidence=0.95)
        self.assertLess(res["ci_low"], res["icc_a1"])
        self.assertLess(res["icc_a1"], res["ci_high"])
        self.assertGreater(res["df_den"], 0.0)
        self.assertEqual(6.0, res["df_num"])

        # Near-perfect agreement where ms_error > 0 but rho rounds to 1.0 in float64
        near_perfect = [[1.0, 1.0], [2.0, 2.0], [3.0, 3.0 + 1e-15]]
        res_near = metrics.icc_a1_ci(near_perfect)
        self.assertGreater(res_near["ms_error"], 0.0)
        self.assertEqual(1.0, res_near["icc_a1"])
        self.assertEqual(1.0, res_near["ci_low"])
        self.assertEqual(1.0, res_near["ci_high"])
        self.assertEqual(2.0, res_near["df_num"])
        self.assertEqual(2.0, res_near["df_den"])

        # ms_rows <= 0 must still be rejected even when ms_error == 0 or small
        with self.assertRaises(ValueError):
            metrics.icc_a1_ci([[2.0, 2.0], [2.0, 2.0]])


class AncovaAnalysisTests(unittest.TestCase):
    def test_matches_fraction_ols_and_anova_effect_size(self):
        pre = [10, 14, 18, 22, 12, 16, 20, 24]
        post = [13, 16, 22, 25, 19, 25, 29, 34]
        group = [0, 0, 0, 0, 1, 1, 1, 1]

        legacy = metrics.anova_effect_size(pre, post, group)
        full = metrics.ancova_analysis(pre, post, group)

        self.assertAlmostEqual(full["d"], legacy["d"], places=12)  # type: ignore[arg-type]
        self.assertAlmostEqual(full["group_effect"], legacy["group_effect"], places=12)  # type: ignore[arg-type]
        self.assertAlmostEqual(full["slope"], legacy["slope"], places=12)  # type: ignore[arg-type]
        self.assertAlmostEqual(full["pooled_pre_sd"], legacy["pooled_pre_sd"], places=12)  # type: ignore[arg-type]
        self.assertEqual(legacy["adjusted_group_means"], full["adjusted_group_means"])
        self.assertEqual(5, full["df"])
        self.assertEqual(8, full["n"])
        self.assertEqual(3, full["k"])

        x_rows = [[Fraction(1), Fraction(p), Fraction(g)] for p, g in zip(pre, group)]
        y_vals = [Fraction(v) for v in post]
        beta, sse, inv_22 = _fraction_ols_solve(x_rows, y_vals)
        mse = sse / Fraction(5)
        se_exact = math.sqrt(float(mse * inv_22))
        t_exact = float(beta[2]) / se_exact
        self.assertAlmostEqual(full["group_effect"], float(beta[2]), places=12)  # type: ignore[arg-type]
        self.assertAlmostEqual(full["se_group_effect"], se_exact, places=12)  # type: ignore[arg-type]
        self.assertAlmostEqual(full["t_stat"], t_exact, places=12)  # type: ignore[arg-type]
        self.assertAlmostEqual(full["p_value"], metrics.t_two_sided_p(t_exact, 5.0), places=12)  # type: ignore[arg-type]

    def test_with_covariates_and_strata(self):
        pre = [50.0, 55.0, 62.0, 68.0, 48.0, 56.0, 61.0, 69.0, 52.0, 58.0, 64.0, 70.0]
        post = [53.0, 57.5, 65.0, 71.0, 58.0, 66.0, 72.0, 79.5, 55.0, 61.0, 74.0, 81.0]
        group = [0, 0, 0, 0, 1, 1, 1, 1, 0, 0, 1, 1]
        form_stratum = ["form_a", "form_b", "form_a", "form_b"] * 3
        age_cov = [20.0, 22.0, 21.0, 23.0, 19.0, 21.0, 22.0, 24.0, 20.5, 22.5, 21.5, 23.5]

        res = metrics.ancova_analysis(
            pre, post, group, covariates=[age_cov], strata=[form_stratum], confidence=0.95
        )
        self.assertEqual(12, res["n"])
        self.assertEqual(5, res["k"])
        self.assertEqual(7, res["df"])
        self.assertLess(res["p_value"], 0.01)  # type: ignore[operator]
        self.assertGreater(res["ci_low_d"], 0.0)  # type: ignore[operator]

        # Label recoding invariance (group=[-5, 10] matches [0, 1]) & extreme tail CDF/PPF
        recoded = metrics.ancova_analysis(
            pre, post, [-5 if g == 0 else 10 for g in group],
            covariates=[age_cov], strata=[form_stratum], confidence=0.95,
        )
        self.assertAlmostEqual(res["d"], recoded["d"], places=12)  # type: ignore[arg-type]
        self.assertAlmostEqual(res["p_value"], recoded["p_value"], places=12)  # type: ignore[arg-type]

        q_tail = metrics.t_ppf(1e-6, 500.0)
        self.assertAlmostEqual(metrics.t_cdf(q_tail, 500.0), 1e-6, places=10)
        f_tail = metrics.f_ppf(0.9999, 6.0, 58.0)
        self.assertAlmostEqual(metrics.f_cdf(f_tail, 6.0, 58.0), 0.9999, places=9)

    def test_rejects_noiseless_sse_zero_collinear_and_constant_stratum(self):
        # Noiseless linear data: legacy anova_effect_size allows it, ancova_analysis must reject SSE == 0
        pre = [1.0, 2.0, 3.0, 4.0]
        post = [1.0, 2.0, 5.0, 6.0]
        group = [0, 0, 1, 1]
        self.assertAlmostEqual(2.0, metrics.anova_effect_size(pre, post, group)["group_effect"])
        with self.assertRaises(ValueError):
            metrics.ancova_analysis(pre, post, group)

        # Constant stratum
        with self.assertRaises(ValueError):
            metrics.ancova_analysis(
                [1, 2, 3, 4, 5, 6],
                [2.1, 2.9, 4.2, 6.0, 7.1, 7.9],
                [0, 0, 0, 1, 1, 1],
                strata=[["form_a"] * 6],
            )

        # Collinear covariate
        with self.assertRaises(ValueError):
            metrics.ancova_analysis(
                [1, 2, 3, 4, 5, 6],
                [2.1, 2.9, 4.2, 6.0, 7.1, 7.9],
                [0, 0, 0, 1, 1, 1],
                covariates=[[2, 4, 6, 8, 10, 12]],
            )


class HolmBonferroniTests(unittest.TestCase):
    def test_holm_aliases_monotonicity_and_validation(self):
        self.assertIs(metrics.holm_adjust, metrics.holm_bonferroni)
        self.assertIs(metrics.holm_correct, metrics.holm_bonferroni)

        res = metrics.holm_bonferroni([0.04, 0.005, 0.50, 0.02], alpha=0.05)
        # Sorted: 0.005 (*4=0.02), 0.02 (*3=0.06), 0.04 (*2=0.08), 0.50 (*1=0.50)
        self.assertEqual([0.08, 0.02, 0.50, 0.06], res["adjusted_p_values"])
        self.assertEqual([False, True, False, False], res["rejected"])

        # Step-down monotone clamping: p=[0.01, 0.011, 0.009] -> sorted:
        # 0.009*3=0.027, 0.01*2=0.02 -> clamped to 0.027, 0.011*1=0.011 -> clamped to 0.027
        clamped = metrics.holm_bonferroni([0.01, 0.011, 0.009], alpha=0.05)
        self.assertEqual([0.027, 0.027, 0.027], [round(v, 12) for v in clamped["adjusted_p_values"]])
        self.assertEqual([True, True, True], clamped["rejected"])

        for bad in ([], [-0.1], [1.1], [float("nan")], [True], "0.05"):
            with self.assertRaises(ValueError):
                metrics.holm_bonferroni(bad)  # type: ignore[arg-type]


class MetricsInferenceCliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(
            prefix=".metrics-inf-", dir=Path(__file__).resolve().parent,
        )
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "data.csv"

    def test_new_cli_subcommands_isolated_subprocess(self):
        self.path.write_text(
            "pre,post,arm,form,d1,d2\n"
            "50,53,0,form_a,1,1.2\n"
            "55,58,0,form_b,2,2.1\n"
            "60,64,0,form_a,3,2.8\n"
            "65,68,0,form_b,4,4.2\n"
            "51,61,1,form_a,5,4.9\n"
            "56,67,1,form_b,2.5,2.7\n"
            "61,73,1,form_a,3.5,3.3\n"
            "66,77,1,form_b,4.5,4.7\n",
            encoding="utf-8",
        )
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        cases = [
            (["alpha-ci", "--csv", str(self.path), "--items", "d1,d2"], "ci_low="),
            (["icc-ci", "--csv", str(self.path), "--raters", "d1,d2"], "ci_high="),
            (["ancova-full", "--csv", str(self.path), "--pre", "pre", "--post", "post", "--group", "arm", "--strata", "form"], "p="),
            (["holm", "--p-values", "0.005,0.04,0.20"], "adjusted_p_values"),
        ]
        for args, token in cases:
            proc = subprocess.run(
                [sys.executable, "-B", "-I", "-S", "-X", "utf8", str(Path(metrics.__file__)), *args],
                env=env, capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
            )
            self.assertEqual(0, proc.returncode, proc.stderr)
            self.assertIn(token, proc.stdout)
            self.assertEqual("", proc.stderr)

        # Cross-command option rejection remains exit 2
        bad = subprocess.run(
            [sys.executable, "-B", "-I", "-S", "-X", "utf8", str(Path(metrics.__file__)),
             "alpha", "--csv", str(self.path), "--items", "d1,d2", "--confidence", "0.95"],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(2, bad.returncode)
        self.assertIn("错误", bad.stderr)


if __name__ == "__main__":
    unittest.main()
