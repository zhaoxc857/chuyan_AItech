"""研究计算的离线回归；仅使用内嵌数学矩阵，不读取研究数据或平台数据库。"""
from __future__ import annotations

import itertools
import math
import sys
import unittest
from fractions import Fraction

import metrics


def exact_icc(matrix):
    """用 Fraction 与总平方和分解独立复算，避免复用被测残差实现。"""
    values = [[Fraction(value) for value in row] for row in matrix]
    n, k = len(values), len(values[0])
    row_means = [sum(row) / k for row in values]
    col_means = [sum(row[j] for row in values) / n for j in range(k)]
    grand = sum(row_means) / n
    ss_rows = k * sum((value - grand) ** 2 for value in row_means)
    ss_cols = n * sum((value - grand) ** 2 for value in col_means)
    ss_total = sum((value - grand) ** 2 for row in values for value in row)
    ms_rows = ss_rows / (n - 1)
    ms_cols = ss_cols / (k - 1)
    ms_error = (ss_total - ss_rows - ss_cols) / ((n - 1) * (k - 1))
    denominator = ms_rows + (k - 1) * ms_error + k * (ms_cols - ms_error) / n
    if denominator == 0:
        return None
    return {
        "icc_a1": (ms_rows - ms_error) / denominator,
        "ms_rows": ms_rows,
        "ms_cols": ms_cols,
        "ms_error": ms_error,
    }


def exact_alpha(matrix):
    """精确有理数样本方差；总分恒定时返回无定义标记。"""
    values = [[Fraction(value) for value in row] for row in matrix]
    n, k = len(values), len(values[0])

    def sample_variance(items):
        average = sum(items) / n
        return sum((value - average) ** 2 for value in items) / (n - 1)

    total_variance = sample_variance([sum(row) for row in values])
    if total_variance == 0:
        return None
    item_variances = [sample_variance([row[j] for row in values]) for j in range(k)]
    return Fraction(k, k - 1) * (1 - sum(item_variances) / total_variance)


class MatrixInputTests(unittest.TestCase):
    def assert_invalid(self, matrix):
        for calculate in (metrics.cronbach_alpha, metrics.icc_a1):
            with self.subTest(function=calculate.__name__):
                with self.assertRaises(ValueError) as raised:
                    calculate(matrix)
                self.assertNotIn("private-score-sentinel", str(raised.exception))

    def test_requires_matrix_and_two_observations(self):
        for matrix in (None, 42, "private-score-sentinel", [], [[1, 2]]):
            with self.subTest(case=type(matrix).__name__):
                self.assert_invalid(matrix)

    def test_requires_two_columns(self):
        for matrix in ([[], []], [[1], [2]]):
            self.assert_invalid(matrix)

    def test_rejects_ragged_rows(self):
        for matrix in ([[1, 2], [3]], [[1, 2], [3, 4, 5]], [[1, 2], []]):
            self.assert_invalid(matrix)

    def test_rejects_nonsequence_rows(self):
        for row in (None, 3, "private-score-sentinel", {0: 1, 1: 2}):
            self.assert_invalid([[1, 2], row])

    def test_rejects_missing_values_without_imputation(self):
        self.assert_invalid([[1, 2], [None, 4]])

    def test_rejects_nonreal_values_including_numeric_strings_and_bools(self):
        for value in ("private-score-sentinel", "3.5", True, False, 1 + 2j, object()):
            self.assert_invalid([[1, 2], [3, value]])

    def test_rejects_nonfinite_values(self):
        for value in (math.nan, math.inf, -math.inf):
            self.assert_invalid([[1, 2], [3, value]])

    def test_rejects_numbers_outside_float_range(self):
        self.assert_invalid([[1, 2], [3, 10 ** 1000]])

    def test_accepts_tuple_and_fraction_inputs_without_mutating_them(self):
        matrix = ((Fraction(1, 2), 1), (Fraction(3, 2), 2), (Fraction(5, 2), 4))
        original = tuple(tuple(row) for row in matrix)
        self.assertAlmostEqual(float(exact_alpha(matrix)), metrics.cronbach_alpha(matrix))
        actual = metrics.icc_a1(matrix)
        expected = exact_icc(matrix)
        for key, value in expected.items():
            self.assertAlmostEqual(float(value), actual[key])
        self.assertEqual(original, matrix)
        mutable = [list(row) for row in matrix]
        metrics.cronbach_alpha(mutable)
        metrics.icc_a1(mutable)
        self.assertEqual([list(row) for row in original], mutable)


class AlphaTests(unittest.TestCase):
    def test_identical_items_have_unit_alpha(self):
        self.assertEqual(1.0, metrics.cronbach_alpha([[1, 1, 1], [2, 2, 2], [3, 3, 3]]))

    def test_mixed_items_match_exact_formula(self):
        matrix = [[1, 2, 1], [2, 1, 3], [4, 3, 4], [5, 4, 2]]
        self.assertAlmostEqual(float(exact_alpha(matrix)), metrics.cronbach_alpha(matrix))

    def test_negative_alpha_is_not_clamped(self):
        matrix = [[1, 4], [2, 2], [4, 1]]
        self.assertLess(metrics.cronbach_alpha(matrix), 0)
        self.assertAlmostEqual(float(exact_alpha(matrix)), metrics.cronbach_alpha(matrix))

    def test_independent_item_offsets_preserve_exact_alpha(self):
        for base, offsets in (
            ([[0, 0], [2, 1], [4, 2]], (2 ** 53, 0)),
            ([[0, 0], [2, 1], [4, 2]], (-2 ** 53, 2 ** 52)),
            ([[0, 0], [1, 1], [4, 2]], (2 ** 52, 2 ** 52)),
        ):
            with self.subTest(offsets=offsets):
                matrix = [[value + offset for value, offset in zip(row, offsets)] for row in base]
                original = [row[:] for row in matrix]
                expected = exact_alpha(base)
                self.assertEqual(expected, exact_alpha(matrix))
                self.assertAlmostEqual(float(expected), metrics.cronbach_alpha(matrix), places=12)
                self.assertEqual(original, matrix)

    def test_item_and_observation_permutations_preserve_shifted_alpha(self):
        matrix = [[2 ** 53, 0], [2 ** 53 + 2, 1], [2 ** 53 + 4, 2]]
        expected = float(exact_alpha(matrix))
        for rows in itertools.permutations(matrix):
            for columns in ((0, 1), (1, 0)):
                with self.subTest(rows=rows, columns=columns):
                    permuted = [[row[index] for index in columns] for row in rows]
                    self.assertAlmostEqual(expected, metrics.cronbach_alpha(permuted), places=12)

    def test_constant_total_is_undefined_even_if_items_vary(self):
        with self.assertRaisesRegex(ValueError, "无定义"):
            metrics.cronbach_alpha([[1, 3], [2, 2], [3, 1]])

    def test_all_constant_items_are_undefined(self):
        with self.assertRaisesRegex(ValueError, "无定义"):
            metrics.cronbach_alpha([[2, 2], [2, 2], [2, 2]])


class IccTests(unittest.TestCase):
    def assert_exact_components(self, matrix):
        expected = exact_icc(matrix)
        actual = metrics.icc_a1(matrix)
        self.assertEqual(float(len(matrix)), actual["n"])
        self.assertEqual(float(len(matrix[0])), actual["k"])
        for key, value in expected.items():
            self.assertTrue(math.isclose(float(value), actual[key], rel_tol=1e-11, abs_tol=1e-14),
                            (key, float(value), actual[key]))
        self.assertGreaterEqual(actual["ms_error"], 0)
        return actual

    def test_identical_raters_have_unit_icc(self):
        result = self.assert_exact_components([[1, 1], [2, 2], [3, 3]])
        self.assertEqual(1.0, result["icc_a1"])

    def test_rater_bias_reduces_absolute_agreement(self):
        result = self.assert_exact_components([[1, 2], [2, 3], [3, 4]])
        self.assertLess(result["icc_a1"], 1)
        self.assertEqual(0.0, result["ms_error"])

    def test_constant_but_different_raters_have_zero_icc(self):
        result = self.assert_exact_components([[1, 2], [1, 2], [1, 2]])
        self.assertEqual(0.0, result["icc_a1"])

    def test_negative_icc_is_not_clamped(self):
        result = self.assert_exact_components([[1, 3], [2, 2], [3, 1]])
        self.assertLess(result["icc_a1"], 0)

    def test_constant_matrix_is_undefined(self):
        with self.assertRaisesRegex(ValueError, "无定义"):
            metrics.icc_a1([[2, 2], [2, 2], [2, 2]])

    def test_zero_denominator_is_undefined_even_if_scores_vary(self):
        with self.assertRaisesRegex(ValueError, "无定义"):
            metrics.icc_a1([[1, -1], [-1, 1]])

    def test_additive_large_offset_does_not_produce_negative_error(self):
        matrix = [[value, value + 0.1] for value in (1e12, 1e12 + 1, 1e12 + 2)]
        result = self.assert_exact_components(matrix)
        self.assertEqual(0.0, result["ms_error"])

    def test_small_positive_residual_is_not_cancelled(self):
        matrix = [[1e9, 1e9 + 0.125], [1e9 + 2, 1e9 + 2.125],
                  [1e9 + 4, 1e9 + 4.125 + 2 ** -20]]
        result = self.assert_exact_components(matrix)
        self.assertGreater(result["ms_error"], 0)

    def test_common_offset_preserves_components(self):
        matrix = [[0.125, 0.5], [1.25, 1.625], [2.5, 3.0]]
        shifted = [[value + 2 ** 40 for value in row] for row in matrix]
        original = metrics.icc_a1(matrix)
        actual = self.assert_exact_components(shifted)
        for key, value in original.items():
            self.assertAlmostEqual(value, actual[key])

    def test_common_scale_preserves_icc_and_scales_mean_squares(self):
        matrix = [[1, 2, 3], [2, 4, 3], [4, 3, 5], [3, 5, 4]]
        original = self.assert_exact_components(matrix)
        for scale in (-4, 0.25):
            actual = self.assert_exact_components([[value * scale for value in row] for row in matrix])
            self.assertAlmostEqual(original["icc_a1"], actual["icc_a1"])
            for key in ("ms_rows", "ms_cols", "ms_error"):
                self.assertAlmostEqual(original[key] * scale ** 2, actual[key])

    def test_subject_and_rater_permutation_preserves_components(self):
        matrix = [[1, 2, 4], [2, 4, 3], [4, 3, 5], [3, 5, 4]]
        original = self.assert_exact_components(matrix)
        actual = self.assert_exact_components([list(reversed(row)) for row in reversed(matrix)])
        for key, value in original.items():
            self.assertAlmostEqual(value, actual[key])

    def test_fractional_and_nonsquare_matrices_match_exact_formula(self):
        for matrix in (
            [[1, 2, 4], [2, 5, 3]],
            [[Fraction(1, 3), Fraction(1, 2)], [Fraction(2, 3), 1], [1, Fraction(5, 4)]],
        ):
            self.assert_exact_components(matrix)


class ReliabilityRangeTests(unittest.TestCase):
    def assert_range_error(self, calculate, matrix):
        original = [row[:] for row in matrix]
        with self.assertRaisesRegex(ValueError, "浮点范围") as raised:
            calculate(matrix)
        self.assertNotIn("1e+308", str(raised.exception))
        self.assertNotIn("1e-200", str(raised.exception))
        self.assertEqual(original, matrix)

    def test_alpha_rejects_squared_deviation_overflow(self):
        self.assert_range_error(metrics.cronbach_alpha, [[0, 0], [1e200, 1e200]])

    def test_alpha_large_constant_column_does_not_overflow_mean(self):
        matrix = [[1e308, 0], [1e308, 1]]
        self.assertEqual(0, exact_alpha(matrix))
        self.assertEqual(0.0, metrics.cronbach_alpha(matrix))

    def test_alpha_large_item_origins_do_not_overflow_total_scores(self):
        matrix = [[6e307, 6e307, 6e307, 0], [6e307, 6e307, 6e307, 1]]
        self.assertEqual(0, exact_alpha(matrix))
        self.assertEqual(0.0, metrics.cronbach_alpha(matrix))

    def test_alpha_rejects_nonfinite_centered_values(self):
        self.assert_range_error(metrics.cronbach_alpha, [[-1e308, 0], [1e308, 1]])

    def test_alpha_rejects_overflow_in_sum_of_finite_item_variances(self):
        unit = 2.0 ** 511
        loadings = [unit] * 4 + [-unit] * 3 + [-unit / 2]
        matrix = [[sign * value for value in loadings] for sign in (-1, 0, 1)]
        self.assertIsNotNone(exact_alpha(matrix))
        self.assert_range_error(metrics.cronbach_alpha, matrix)

    def test_alpha_rejects_nonfinite_variance_ratio(self):
        matrix = [[1e75, -1e75, 0], [0, 0, 1e-100], [-1e75, 1e75, 0]]
        self.assertIsNotNone(exact_alpha(matrix))
        self.assert_range_error(metrics.cronbach_alpha, matrix)

    def test_alpha_rejects_squared_deviation_underflow(self):
        self.assert_range_error(metrics.cronbach_alpha, [[0, 0], [1e-200, 2e-200]])

    def test_alpha_does_not_silently_drop_an_underflowing_item(self):
        matrix = [[-1, -1e-200], [0, 0], [1, 1e-200]]
        self.assertIsNotNone(exact_alpha(matrix))
        self.assert_range_error(metrics.cronbach_alpha, matrix)

    def test_icc_rejects_nonfinite_centered_values(self):
        matrix = [[-1e308, -1e308], [0, 0], [1e308, 1e308]]
        self.assert_range_error(metrics.icc_a1, matrix)

    def test_icc_rejects_squared_deviation_overflow(self):
        matrix = [[0, 1e200], [2e200, 3e200], [4e200, 5e200]]
        self.assert_range_error(metrics.icc_a1, matrix)

    def test_icc_rejects_overflow_in_weighted_sum_of_squares(self):
        unit = 2.0 ** 511
        self.assert_range_error(metrics.icc_a1, [[-unit, -unit], [0, 0], [unit, unit]])

    def test_icc_rejects_overflowing_denominator_with_finite_mean_squares(self):
        unit = 1.2e154
        matrix = [[0, unit], [unit, 2 * unit]]
        expected = exact_icc(matrix)
        self.assertTrue(all(math.isfinite(float(value)) for value in expected.values()))
        self.assertEqual(Fraction(1, 2), expected["icc_a1"])
        self.assert_range_error(metrics.icc_a1, matrix)

    def test_icc_rejects_squared_deviation_underflow(self):
        matrix = [[0, 0], [1e-200, 2e-200], [2e-200, 1e-200]]
        self.assert_range_error(metrics.icc_a1, matrix)

    def test_alpha_rejects_nonzero_variance_divided_down_to_zero(self):
        unit = 2.0 ** -537
        matrix = [[0, 0], [unit, unit], [-unit, -unit]] + [[0, 0] for _ in range(7)]
        self.assertEqual(Fraction(1), exact_alpha(matrix))
        self.assert_range_error(metrics.cronbach_alpha, matrix)

    def test_icc_rejects_nonzero_error_mean_square_divided_down_to_zero(self):
        unit = 2.0 ** -537
        matrix = [[0, 0], [unit, -unit], [-unit, unit]] + [[0, 0] for _ in range(7)]
        self.assertEqual(Fraction(-5, 4), exact_icc(matrix)["icc_a1"])
        self.assert_range_error(metrics.icc_a1, matrix)

    def test_icc_distinguishes_denominator_term_underflow_from_undefined_design(self):
        unit = 2.0 ** -537
        matrix = [[0, 0], [unit, -unit], [-unit, unit], [0, 0]]
        self.assertEqual(Fraction(-2), exact_icc(matrix)["icc_a1"])
        self.assert_range_error(metrics.icc_a1, matrix)

    def test_exactly_representable_subnormal_mean_squares_remain_supported(self):
        unit = 2.0 ** -535
        matrix = [[0, 0], [-unit, -unit], [unit, unit]]
        self.assertEqual(1.0, metrics.cronbach_alpha(matrix))
        actual = metrics.icc_a1(matrix)
        for key, value in exact_icc(matrix).items():
            self.assertEqual(float(value), actual[key])
        self.assertGreater(actual["ms_rows"], 0.0)
        self.assertLess(actual["ms_rows"], float.fromhex("0x1.0p-1022"))

    def test_safe_wide_scales_preserve_exact_coefficients_and_icc_units(self):
        for base in ([[1, 2, 3], [2, 4, 3], [4, 3, 5], [3, 5, 4]],
                     [[1, 4], [2, 2], [4, 1]]):
            reference_alpha = float(exact_alpha(base))
            reference_icc = float(exact_icc(base)["icc_a1"])
            for scale in (2.0 ** -500, -(2.0 ** -500), 2.0 ** 500, -(2.0 ** 500)):
                with self.subTest(scale=scale, negative=reference_alpha < 0):
                    matrix = [[value * scale for value in row] for row in base]
                    alpha = metrics.cronbach_alpha(matrix)
                    self.assertTrue(math.isfinite(alpha))
                    self.assertTrue(math.isclose(reference_alpha, alpha, rel_tol=1e-11))
                    actual = metrics.icc_a1(matrix)
                    self.assertTrue(all(math.isfinite(value) for value in actual.values()))
                    self.assertTrue(math.isclose(reference_icc, actual["icc_a1"], rel_tol=1e-11))
                    for key, value in exact_icc(matrix).items():
                        self.assertTrue(math.isclose(float(value), actual[key], rel_tol=1e-11,
                                                     abs_tol=0.0), (key, value, actual[key]))


class ExactArithmeticTests(unittest.TestCase):
    def test_all_81_two_by_two_integer_matrices_match_exact_icc(self):
        for cells in itertools.product((-1, 0, 1), repeat=4):
            matrix = [list(cells[:2]), list(cells[2:])]
            expected = exact_icc(matrix)
            with self.subTest(matrix=matrix):
                if expected is None:
                    with self.assertRaises(ValueError):
                        metrics.icc_a1(matrix)
                else:
                    actual = metrics.icc_a1(matrix)
                    for key, value in expected.items():
                        self.assertAlmostEqual(float(value), actual[key], places=12)

    def test_all_729_three_by_two_integer_matrices_match_exact_icc(self):
        defined = undefined = 0
        for cells in itertools.product((-1, 0, 1), repeat=6):
            matrix = [list(cells[index:index + 2]) for index in (0, 2, 4)]
            expected = exact_icc(matrix)
            with self.subTest(matrix=matrix):
                if expected is None:
                    undefined += 1
                    with self.assertRaises(ValueError):
                        metrics.icc_a1(matrix)
                else:
                    defined += 1
                    actual = metrics.icc_a1(matrix)
                    for key, value in expected.items():
                        self.assertAlmostEqual(float(value), actual[key], places=12)
                    self.assertGreaterEqual(actual["ms_error"], 0)
        self.assertEqual(729, defined + undefined)
        self.assertGreater(defined, 0)
        self.assertGreater(undefined, 0)

    def test_all_729_three_by_two_integer_matrices_match_exact_alpha(self):
        defined = undefined = 0
        for cells in itertools.product((-1, 0, 1), repeat=6):
            matrix = [list(cells[index:index + 2]) for index in (0, 2, 4)]
            expected = exact_alpha(matrix)
            with self.subTest(matrix=matrix):
                if expected is None:
                    undefined += 1
                    with self.assertRaises(ValueError):
                        metrics.cronbach_alpha(matrix)
                else:
                    defined += 1
                    self.assertAlmostEqual(float(expected), metrics.cronbach_alpha(matrix), places=12)
        self.assertEqual(729, defined + undefined)
        self.assertGreater(defined, 0)
        self.assertGreater(undefined, 0)


def exact_ancova(pre, post, group):
    """用 Fraction 高斯消元解三列设计矩阵，独立对照组内中心化实现。"""
    labels = sorted(set(group))
    design = [[Fraction(1), Fraction(value), Fraction(label == labels[1])]
              for value, label in zip(pre, group)]
    outcomes = [Fraction(value) for value in post]
    normal = [[sum(row[i] * row[j] for row in design) for j in range(3)]
              + [sum(row[i] * value for row, value in zip(design, outcomes))]
              for i in range(3)]
    for column in range(3):
        pivot = next((i for i in range(column, 3) if normal[i][column]), None)
        if pivot is None:
            return None
        normal[column], normal[pivot] = normal[pivot], normal[column]
        divisor = normal[column][column]
        normal[column] = [value / divisor for value in normal[column]]
        for i in range(3):
            if i != column:
                factor = normal[i][column]
                normal[i] = [left - factor * right
                             for left, right in zip(normal[i], normal[column])]
    intercept, slope, effect = [row[-1] for row in normal]
    average_pre = sum(Fraction(value) for value in pre) / len(pre)
    pre_variance = sum((Fraction(value) - average_pre) ** 2 for value in pre) / (len(pre) - 1)
    return {
        "slope": slope,
        "group_effect": effect,
        "pre_variance": pre_variance,
        "adjusted": [intercept + slope * average_pre + effect * arm for arm in (0, 1)],
    }


class AncovaTests(unittest.TestCase):
    pre = (1, 2, 4, 2, 3, 5)
    post = (5, 7, 11, 10, 12, 16)
    group = (0, 0, 0, 1, 1, 1)

    def assert_exact(self, pre, post, group):
        expected = exact_ancova(pre, post, group)
        actual = metrics.anova_effect_size(pre, post, group)
        sd = math.sqrt(float(expected["pre_variance"]))
        for key in ("slope", "group_effect"):
            self.assertTrue(math.isclose(float(expected[key]), actual[key],
                                         rel_tol=1e-11, abs_tol=1e-12),
                            (key, float(expected[key]), actual[key]))
        self.assertTrue(math.isclose(sd, actual["pooled_pre_sd"], rel_tol=1e-12))
        self.assertTrue(math.isclose(float(expected["group_effect"]) / sd, actual["d"],
                                     rel_tol=1e-11, abs_tol=1e-12))
        adjusted = [float(value) for value in actual["adjusted_group_means"].split("/")]
        for reference, value in zip(expected["adjusted"], adjusted):
            self.assertAlmostEqual(float(reference), value, delta=0.000051)
        self.assertEqual(2, len(adjusted))
        return actual

    def assert_invalid(self, pre, post, group):
        with self.assertRaises(ValueError) as raised:
            metrics.anova_effect_size(pre, post, group)
        self.assertNotIn("private-score-sentinel", str(raised.exception))

    def test_known_coefficients_and_adjusted_means(self):
        result = self.assert_exact(self.pre, self.post, self.group)
        self.assertAlmostEqual(2, result["slope"])
        self.assertAlmostEqual(3, result["group_effect"])
        self.assertEqual("8.6667/11.6667", result["adjusted_group_means"])

    def test_unequal_group_sizes_with_residual_error_match_exact_ols(self):
        self.assert_exact([0, 1, 4, 2, 3, 5, 6], [2, 5, 8, 7, 10, 13, 12],
                          [0, 0, 0, 1, 1, 1, 1])

    def test_integer_label_spacing_and_origin_do_not_change_results(self):
        expected = metrics.anova_effect_size(self.pre, self.post, self.group)
        for low, high in ((1, 2), (10, 20), (-7, 5), (-20, -10),
                          (10 ** 100, 10 ** 100 + 1), (10 ** 1000, 10 ** 1000 + 9)):
            with self.subTest(label_digits=len(str(low))):
                actual = self.assert_exact(self.pre, self.post,
                                          [low if arm == 0 else high for arm in self.group])
                self.assertEqual(expected, actual)

    def test_exchanging_control_and_intervention_reverses_effect_direction(self):
        original = metrics.anova_effect_size(self.pre, self.post, self.group)
        actual = self.assert_exact(self.pre, self.post, [1 - arm for arm in self.group])
        self.assertAlmostEqual(-original["group_effect"], actual["group_effect"])
        self.assertAlmostEqual(-original["d"], actual["d"])
        self.assertEqual(list(reversed(original["adjusted_group_means"].split("/"))),
                         actual["adjusted_group_means"].split("/"))

    def test_negative_effect_is_not_clamped(self):
        result = self.assert_exact(self.pre, [-value for value in self.post], self.group)
        self.assertLess(result["group_effect"], 0)
        self.assertLess(result["d"], 0)

    def test_constant_outcome_has_zero_slope_and_effect(self):
        result = self.assert_exact(self.pre, [7] * 6, self.group)
        for key in ("slope", "group_effect", "d"):
            self.assertEqual(0, result[key])

    def test_zero_effect_remains_zero(self):
        post = [3 + 2 * value for value in self.pre]
        result = self.assert_exact(self.pre, post, self.group)
        self.assertAlmostEqual(0, result["group_effect"])

    def test_single_observation_in_one_arm_is_still_identifiable(self):
        self.assert_exact([0, 1, 2, 4], [2, 5, 9, 11], [0, 1, 1, 1])

    def test_requires_three_numeric_sequences(self):
        for value in (None, 42, "private-score-sentinel", {0: 1}):
            for position in range(3):
                values = [self.pre, self.post, self.group]
                values[position] = value
                self.assert_invalid(*values)

    def test_requires_equal_lengths_and_at_least_four_observations(self):
        for values in ((self.pre[:-1], self.post, self.group),
                       (self.pre, self.post[:-1], self.group),
                       (self.pre, self.post, self.group[:-1]),
                       ([], [], []), ([1, 2, 3], [3, 4, 5], [0, 0, 1])):
            self.assert_invalid(*values)

    def test_requires_exactly_two_groups(self):
        for group in ([0] * 6, [0, 1, 2, 0, 1, 2]):
            self.assert_invalid(self.pre, self.post, group)

    def test_group_labels_must_be_non_boolean_integers(self):
        for value in (True, False, 1.0, Fraction(1, 1), "1", "private-score-sentinel",
                      None, math.nan, math.inf, [], object()):
            group = list(self.group)
            group[-1] = value
            self.assert_invalid(self.pre, self.post, group)

    def test_rejects_missing_nonreal_and_boolean_measurements(self):
        for value in (None, True, False, "2.5", "private-score-sentinel", 1 + 2j, [], object()):
            for position in (0, 1):
                values = [list(self.pre), list(self.post), self.group]
                values[position][-1] = value
                self.assert_invalid(*values)

    def test_rejects_nonfinite_and_unrepresentable_measurements(self):
        for value in (math.nan, math.inf, -math.inf, 10 ** 1000):
            for position in (0, 1):
                values = [list(self.pre), list(self.post), self.group]
                values[position][-1] = value
                self.assert_invalid(*values)

    def test_constant_pretest_is_undefined(self):
        self.assert_invalid([2] * 6, self.post, self.group)

    def test_perfect_group_pretest_confounding_is_unidentifiable(self):
        self.assert_invalid([1, 1, 1, 4, 4, 4], self.post, self.group)

    def test_near_confounding_retains_representable_within_group_variation(self):
        self.assert_exact([0, 1, 2 ** 30, 2 ** 30 + 1],
                          [0, 2, 2 ** 31 + 3, 2 ** 31 + 5], [0, 0, 1, 1])

    def test_small_and_large_common_scales_do_not_change_d(self):
        expected = metrics.anova_effect_size(self.pre, self.post, self.group)
        for scale in (2.0 ** -400, 2.0 ** -30, 2.0 ** 30, 2.0 ** 400):
            actual = metrics.anova_effect_size([value * scale for value in self.pre],
                                               [value * scale for value in self.post], self.group)
            self.assertTrue(math.isclose(expected["d"], actual["d"], rel_tol=1e-11))
            self.assertTrue(math.isclose(expected["slope"], actual["slope"], rel_tol=1e-11))
            self.assertTrue(math.isclose(expected["group_effect"] * scale,
                                         actual["group_effect"], rel_tol=1e-11))
            self.assertTrue(math.isclose(expected["pooled_pre_sd"] * scale,
                                         actual["pooled_pre_sd"], rel_tol=1e-11))

    def test_pretest_unit_change_only_rescales_slope_sd_and_d(self):
        expected = metrics.anova_effect_size(self.pre, self.post, self.group)
        for scale in (2.0 ** -100, 2.0 ** 100):
            actual = metrics.anova_effect_size([value * scale for value in self.pre],
                                               self.post, self.group)
            for key in ("group_effect", "adjusted_group_means"):
                self.assertEqual(expected[key], actual[key])
            self.assertTrue(math.isclose(expected["slope"] / scale, actual["slope"], rel_tol=1e-11))
            self.assertTrue(math.isclose(expected["d"] / scale, actual["d"], rel_tol=1e-11))

    def test_independent_common_offsets_preserve_adjustment(self):
        shifted_pre = [value + 2 ** 40 for value in self.pre]
        shifted_post = [value + 2 ** 42 for value in self.post]
        expected = metrics.anova_effect_size(self.pre, self.post, self.group)
        actual = metrics.anova_effect_size(shifted_pre, shifted_post, self.group)
        for key in ("slope", "group_effect", "d", "pooled_pre_sd"):
            self.assertTrue(math.isclose(expected[key], actual[key], rel_tol=1e-11))
        for left, right in zip(expected["adjusted_group_means"].split("/"),
                               actual["adjusted_group_means"].split("/")):
            self.assertAlmostEqual(float(left), float(right) - 2 ** 42, delta=0.001)

    def test_row_permutation_preserves_results(self):
        expected = metrics.anova_effect_size(self.pre, self.post, self.group)
        for permutation in (list(reversed(range(6))), [3, 0, 4, 1, 5, 2]):
            actual = self.assert_exact(*[[values[i] for i in permutation]
                                         for values in (self.pre, self.post, self.group)])
            for key in ("slope", "group_effect", "d", "pooled_pre_sd"):
                self.assertAlmostEqual(expected[key], actual[key])

    def test_accepts_fraction_inputs_without_mutating_sequences(self):
        pre = [Fraction(value, 3) for value in self.pre]
        post = [Fraction(value, 2) for value in self.post]
        group = list(self.group)
        original = (pre[:], post[:], group[:])
        self.assert_exact(pre, post, group)
        self.assertEqual(original, (pre, post, group))
        self.assert_exact(tuple(pre), tuple(post), tuple(group))

    def test_rejects_unrepresentable_intermediates_instead_of_returning_nan(self):
        self.assert_invalid([-1e308, 1e308, -1e308, 1e308], [1, 3, 5, 8], [0, 0, 1, 1])
        self.assert_invalid([1e-300, 2e-300, 3e-300, 4e-300],
                            [1e300, 2e300, 4e300, 6e300], [0, 0, 1, 1])

    def test_rejects_nonzero_slope_scale_underflow_against_exact_ols(self):
        pre = [value * 1e200 for value in self.pre]
        for sign in (-1, 1):
            post = [sign * value * 1e-200 for value in self.post]
            for group in (self.group, tuple(1 - arm for arm in self.group)):
                for order in (range(6), reversed(range(6)), (3, 0, 4, 1, 5, 2)):
                    order = list(order)
                    values = [[sequence[i] for i in order] for sequence in (pre, post, group)]
                    with self.subTest(sign=sign, group=group, order=order):
                        expected = exact_ancova(*values)
                        self.assertNotEqual(0, expected["slope"])
                        self.assertEqual(0.0, float(expected["slope"]))
                        self.assertNotEqual(0.0, float(expected["group_effect"]))
                        original = [sequence[:] for sequence in values]
                        self.assert_invalid(*values)
                        self.assertEqual(original, values)

    def test_rejects_slope_product_underflow_with_nonzero_scale_ratio(self):
        pre_scale, post_scale = 2.0 ** 500, 2.0 ** -574
        self.assertGreater(post_scale / pre_scale, 0)
        pre = [value * pre_scale for value in (0, 2, 1, 3)]
        group = [0, 0, 1, 1]
        for sign in (-1, 1):
            post = [sign * value * post_scale for value in (0, 0, 0, 2)]
            with self.subTest(sign=sign):
                expected = exact_ancova(pre, post, group)
                self.assertNotEqual(0, expected["slope"])
                self.assertEqual(0.0, float(expected["slope"]))
                self.assertNotEqual(0.0, float(expected["group_effect"]))
                self.assert_invalid(pre, post, group)

    def test_representable_subnormal_slope_is_not_rejected(self):
        pre = [value * 2.0 ** 500 for value in self.pre]
        for sign in (-1, 1):
            post = [sign * value * 2.0 ** -574 for value in self.post]
            with self.subTest(sign=sign):
                expected = exact_ancova(pre, post, self.group)
                actual = metrics.anova_effect_size(pre, post, self.group)
                self.assertNotEqual(0.0, float(expected["slope"]))
                self.assertLess(abs(float(expected["slope"])), sys.float_info.min)
                self.assertEqual(float(expected["slope"]), actual["slope"])
                self.assertTrue(math.isclose(float(expected["group_effect"]),
                                             actual["group_effect"], rel_tol=1e-12))
                self.assertNotEqual(0, actual["d"])

    def test_true_zero_slope_remains_supported_with_extreme_units(self):
        pre = [value * 2.0 ** 700 for value in (0, 2, 1, 3)]
        group = [0, 0, 1, 1]
        for outcomes in ((0, 2, 2, 0), (7, 7, 7, 7)):
            post = [value * 2.0 ** -700 for value in outcomes]
            with self.subTest(outcomes=outcomes):
                expected = exact_ancova(pre, post, group)
                self.assertEqual(0, expected["slope"])
                self.assertEqual(0, expected["group_effect"])
                actual = metrics.anova_effect_size(pre, post, group)
                for key in ("slope", "group_effect", "d"):
                    self.assertEqual(0, actual[key])

    def test_extreme_representable_separate_scales_match_exact_ols(self):
        for pre_scale, post_scale in ((1e200, 1e-100), (1e-100, 1e200)):
            pre = [value * pre_scale for value in self.pre]
            post = [value * post_scale for value in self.post]
            with self.subTest(pre_scale=pre_scale, post_scale=post_scale):
                expected = exact_ancova(pre, post, self.group)
                actual = metrics.anova_effect_size(pre, post, self.group)
                sd = math.sqrt(float(expected["pre_variance"] / Fraction(pre_scale) ** 2)) * pre_scale
                for key in ("slope", "group_effect"):
                    self.assertTrue(math.isclose(float(expected[key]), actual[key], rel_tol=1e-12))
                self.assertTrue(math.isclose(sd, actual["pooled_pre_sd"], rel_tol=1e-12))
                self.assertTrue(math.isclose(float(expected["group_effect"] / Fraction(sd)),
                                             actual["d"], rel_tol=1e-12))

    def test_rejects_d_underflow_with_true_zero_slope_against_exact_ols(self):
        minimum = Fraction.from_float(math.ulp(0.0))
        for pre_scale, post_scale in ((2.0 ** 700, 2.0 ** -700),
                                      (2.0 ** 500, 2.0 ** -575)):
            pre = [value * pre_scale for value in (-1, 1, -1, 1, 0)]
            for sign in (-1, 1):
                post = [sign * value * post_scale for value in (0, 0, 1, 1, 1)]
                for group in ((0, 0, 1, 1, 1), (1, 1, 0, 0, 0)):
                    for order in (range(5), reversed(range(5)), (2, 0, 3, 1, 4)):
                        order = list(order)
                        values = [[sequence[i] for i in order] for sequence in (pre, post, group)]
                        with self.subTest(pre_scale=pre_scale, sign=sign, group=group, order=order):
                            expected = exact_ancova(*values)
                            self.assertEqual(0, expected["slope"])
                            self.assertEqual(Fraction(pre_scale) ** 2, expected["pre_variance"])
                            self.assertNotEqual(0.0, float(expected["group_effect"]))
                            exact_d = expected["group_effect"] / Fraction(pre_scale)
                            self.assertGreater(abs(exact_d), 0)
                            self.assertLessEqual(abs(exact_d), minimum / 2)
                            self.assertEqual(0.0, float(exact_d))
                            original = [sequence[:] for sequence in values]
                            with self.assertRaisesRegex(ValueError, "非零效应量下溢为零"):
                                metrics.anova_effect_size(*values)
                            self.assertEqual(original, values)

    def test_rejects_d_underflow_with_representable_nonzero_slope(self):
        pre_scale, post_scale, offset = 2.0 ** 700, 2.0 ** -350, 2.0 ** -48
        pre = [value * pre_scale for value in (-1, 1, -1, 1, 0)]
        for sign in (-1, 1):
            post = [sign * value * post_scale
                    for value in (-1, 1, -1 + offset, 1 + offset, offset)]
            for group in ((0, 0, 1, 1, 1), (1, 1, 0, 0, 0)):
                with self.subTest(sign=sign, group=group):
                    expected = exact_ancova(pre, post, group)
                    self.assertEqual(Fraction(pre_scale) ** 2, expected["pre_variance"])
                    self.assertEqual(sign * 2.0 ** -1050, float(expected["slope"]))
                    self.assertNotEqual(0.0, float(expected["slope"]))
                    self.assertNotEqual(0.0, float(expected["group_effect"]))
                    exact_d = expected["group_effect"] / Fraction(pre_scale)
                    self.assertNotEqual(0, exact_d)
                    self.assertEqual(0.0, float(exact_d))
                    original = (pre[:], post[:], group)
                    with self.assertRaisesRegex(ValueError, "非零效应量下溢为零"):
                        metrics.anova_effect_size(pre, post, group)
                    self.assertEqual(original, (pre, post, group))

    def test_representable_subnormal_d_is_not_rejected(self):
        pre_scale = 2.0 ** 500
        pre = [value * pre_scale for value in (-1, 1, -1, 1, 0)]
        for post_scale in (2.0 ** -574, math.nextafter(2.0 ** -575, math.inf), 2.0 ** -550):
            for sign in (-1, 1):
                post = [sign * value * post_scale for value in (0, 0, 1, 1, 1)]
                group = (0, 0, 1, 1, 1)
                with self.subTest(post_scale=post_scale, sign=sign):
                    expected = exact_ancova(pre, post, group)
                    self.assertEqual(Fraction(pre_scale) ** 2, expected["pre_variance"])
                    reference_d = float(expected["group_effect"] / Fraction(pre_scale))
                    self.assertGreater(abs(reference_d), 0)
                    self.assertLess(abs(reference_d), sys.float_info.min)
                    actual = metrics.anova_effect_size(pre, post, group)
                    self.assertEqual(0, actual["slope"])
                    self.assertEqual(float(expected["group_effect"]), actual["group_effect"])
                    self.assertEqual(pre_scale, actual["pooled_pre_sd"])
                    self.assertEqual(reference_d, actual["d"])

    def test_true_zero_d_with_nonzero_slope_remains_supported_at_extreme_units(self):
        pre = [value * 2.0 ** 700 for value in (-1, 1, -1, 1, 0)]
        group = (0, 0, 1, 1, 1)
        for sign in (-1, 1):
            post = [sign * value * 2.0 ** -350 for value in (-1, 1, -1, 1, 0)]
            with self.subTest(sign=sign):
                expected = exact_ancova(pre, post, group)
                self.assertNotEqual(0.0, float(expected["slope"]))
                self.assertEqual(0, expected["group_effect"])
                actual = metrics.anova_effect_size(pre, post, group)
                self.assertEqual(float(expected["slope"]), actual["slope"])
                self.assertEqual(0, actual["group_effect"])
                self.assertEqual(0, actual["d"])

    def test_small_integer_designs_match_exact_normal_equations(self):
        checked = singular = 0
        for pre in itertools.product((0, 1, 2), repeat=4):
            for post in ((0, 1, 2, 3), (3, -1, 2, 0), (2, 2, 2, 2)):
                for group in ((0, 0, 1, 1), (0, 1, 1, 1)):
                    with self.subTest(pre=pre, post=post, group=group):
                        if exact_ancova(pre, post, group) is None:
                            singular += 1
                            self.assert_invalid(pre, post, group)
                        else:
                            checked += 1
                            self.assert_exact(pre, post, group)
        self.assertEqual(486, checked + singular)
        self.assertGreater(checked, 0)
        self.assertGreater(singular, 0)


class CoverageTests(unittest.TestCase):
    counts = dict(bound=11, observed=9, required=6, required_observed=6, rejected=1, sampled=22)

    def calculate(self, **changes):
        return metrics.coverage_and_abstention(**(self.counts | changes))

    def assert_invalid(self, **changes):
        with self.assertRaises(ValueError) as raised:
            self.calculate(**changes)
        self.assertNotIn("private-count-sentinel", str(raised.exception))

    def test_known_ratios_use_separate_report_and_candidate_denominators(self):
        self.assertEqual({"coverage_ratio": 9 / 11, "required_coverage_ratio": 1.0,
                          "rejection_rate": 1 / 22}, self.calculate())

    def test_sampled_denominator_is_explicit_and_keyword_only(self):
        with self.assertRaises(TypeError):
            metrics.coverage_and_abstention(11, 9, 6, 6, 1)
        with self.assertRaises(TypeError):
            metrics.coverage_and_abstention(11, 9, 6, 6, 1, 22)

    def test_counts_must_be_non_boolean_integers(self):
        for value in (True, False, 1.0, Fraction(1, 1), "1", "private-count-sentinel",
                      None, math.nan, math.inf, -math.inf, 1 + 0j, [], {}, object()):
            for field in self.counts:
                with self.subTest(field=field, value_type=type(value).__name__):
                    self.assert_invalid(**{field: value})

    def test_all_counts_must_be_nonnegative(self):
        for field in self.counts:
            with self.subTest(field=field):
                self.assert_invalid(**{field: -1})

    def test_bound_must_be_positive(self):
        self.assert_invalid(bound=0, observed=0, required=0, required_observed=0)

    def test_observed_and_required_cannot_exceed_bound(self):
        self.assert_invalid(observed=12)
        self.assert_invalid(required=12)

    def test_required_observed_cannot_exceed_either_parent_set(self):
        self.assert_invalid(required_observed=7)
        self.assert_invalid(observed=3, required_observed=4)

    def test_required_observed_cannot_be_smaller_than_forced_intersection(self):
        self.assert_invalid(observed=10, required=6, required_observed=0)
        self.assert_invalid(observed=11, required=6, required_observed=5)

    def test_subset_intersection_endpoints_are_valid(self):
        for observed, required, intersection in ((9, 6, 4), (9, 6, 6), (5, 6, 0),
                                                 (11, 6, 6), (3, 6, 3)):
            actual = self.calculate(observed=observed, required=required,
                                    required_observed=intersection)
            self.assertEqual(observed / 11, actual["coverage_ratio"])
            self.assertEqual(intersection / required, actual["required_coverage_ratio"])

    def test_no_required_criteria_uses_backend_zero_convention_not_full_coverage(self):
        for observed in (0, 7, 11):
            actual = self.calculate(observed=observed, required=0, required_observed=0)
            self.assertEqual(0.0, actual["required_coverage_ratio"])
        self.assert_invalid(required=0, required_observed=1)

    def test_all_bound_criteria_required_must_have_identical_observed_counts(self):
        actual = self.calculate(observed=9, required=11, required_observed=9)
        self.assertEqual(actual["coverage_ratio"], actual["required_coverage_ratio"])
        self.assert_invalid(required=11, required_observed=8)

    def test_no_observed_criteria_does_not_become_a_score_or_an_abstention_count(self):
        actual = self.calculate(observed=0, required_observed=0, rejected=0)
        self.assertEqual({"coverage_ratio": 0.0, "required_coverage_ratio": 0.0,
                          "rejection_rate": 0.0}, actual)

    def test_rejected_may_exceed_bound_and_overlap_final_observed_criteria(self):
        actual = self.calculate(observed=11, required_observed=6, rejected=22, sampled=33)
        self.assertEqual(1.0, actual["coverage_ratio"])
        self.assertEqual(22 / 33, actual["rejection_rate"])

    def test_empty_sampling_is_undefined_even_with_no_rejections(self):
        self.assert_invalid(sampled=0, rejected=0)
        self.assert_invalid(sampled=0, rejected=1)

    def test_rejected_cannot_exceed_same_scope_candidate_count(self):
        self.assert_invalid(rejected=23, sampled=22)

    def test_candidate_scope_does_not_impose_a_report_count_lower_bound(self):
        actual = self.calculate(observed=11, rejected=1, sampled=1)
        self.assertEqual(1.0, actual["rejection_rate"])

    def test_rejection_rate_matches_exact_fraction_for_small_candidate_counts(self):
        for sampled in range(1, 9):
            for rejected in range(sampled + 1):
                actual = self.calculate(bound=1, observed=1, required=1, required_observed=1,
                                        rejected=rejected, sampled=sampled)
                self.assertEqual(float(Fraction(rejected, sampled)), actual["rejection_rate"])
                self.assertTrue(all(0 <= value <= 1 for value in actual.values()))

    def test_pooled_rates_use_count_sums_not_unweighted_report_ratios(self):
        first = dict(bound=4, observed=2, required=2, required_observed=1, rejected=1, sampled=4)
        second = dict(bound=8, observed=8, required=4, required_observed=4, rejected=1, sampled=8)
        result = metrics.coverage_and_abstention(**{key: first[key] + second[key] for key in first})
        self.assertEqual({"coverage_ratio": 10 / 12, "required_coverage_ratio": 5 / 6,
                          "rejection_rate": 2 / 12}, result)
        self.assertNotEqual((1 / 4 + 1 / 8) / 2, result["rejection_rate"])

    def test_accepts_arbitrary_size_integer_counts_without_float_conversion(self):
        scale = 10 ** 1000
        scaled = {key: value * scale for key, value in self.counts.items()}
        self.assertEqual(self.calculate(), metrics.coverage_and_abstention(**scaled))
        self.assertEqual({key: value * scale for key, value in self.counts.items()}, scaled)

    def test_small_count_tables_match_actual_set_intersections(self):
        checked = invalid = 0
        for bound in range(1, 6):
            subsets = [{index for index in range(bound) if mask & (1 << index)}
                       for mask in range(1 << bound)]
            feasible = {(len(observed), len(required), len(observed & required))
                        for observed in subsets for required in subsets}
            for counts in itertools.product(range(bound + 1), repeat=3):
                observed, required, intersection = counts
                with self.subTest(bound=bound, observed=observed, required=required,
                                  required_observed=intersection):
                    changes = dict(bound=bound, observed=observed, required=required,
                                   required_observed=intersection)
                    if counts not in feasible:
                        invalid += 1
                        self.assert_invalid(**changes)
                    else:
                        checked += 1
                        result = self.calculate(**changes)
                        self.assertEqual(float(Fraction(observed, bound)), result["coverage_ratio"])
                        expected = float(Fraction(intersection, required)) if required else 0.0
                        self.assertEqual(expected, result["required_coverage_ratio"])
        self.assertEqual(440, checked + invalid)
        self.assertGreater(checked, 0)
        self.assertGreater(invalid, 0)


if __name__ == "__main__":
    unittest.main()
