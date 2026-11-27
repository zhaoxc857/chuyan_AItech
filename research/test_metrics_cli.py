"""CSV/CLI 离线回归；临时数学表仅在本副本 research/ 内创建并自动清理。"""
from __future__ import annotations

import contextlib
import csv
import io
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import metrics


class MetricsCliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(
            prefix=".metrics-cli-", dir=Path(__file__).resolve().parent,
        )
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "private-path-sentinel.csv"
        self.pre = [1, 2, 4, 2, 3, 5]
        self.post = [5, 7, 11, 10, 12, 16]
        self.group = [0, 0, 0, 1, 1, 1]

    def write(self, text):
        self.path.write_bytes(text.encode("utf-8"))
        return str(self.path)

    def write_ancova(self, labels=None):
        labels = self.group if labels is None else labels
        with self.path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["pre", "post", "arm"])
            writer.writerows(zip(self.pre, self.post, labels))
        return str(self.path)

    def call(self, *arguments):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            try:
                code = metrics.main(list(arguments))
            except SystemExit as error:
                code = error.code
        return code, stdout.getvalue(), stderr.getvalue()

    def assert_failure(self, *arguments):
        code, stdout, stderr = self.call(*arguments)
        self.assertEqual(2, code)
        self.assertEqual("", stdout)
        self.assertIn("错误", stderr)
        for secret in ("private-path-sentinel", "private-cell-sentinel",
                       "private-column-sentinel", "private-argument-sentinel",
                       str(self.path), "Traceback"):
            self.assertNotIn(secret, stderr)
        return stderr

    def alpha(self):
        return ("alpha", "--csv", str(self.path), "--items", "a,b")

    def test_alpha_bom_crlf_and_spaced_finite_measurements(self):
        self.write("﻿a,b\r\n 1 , 1.0 \r\n2e0,2\r\n3,3\r\n")
        self.assertEqual((0, "alpha=1.0000 k=2 n=3\n", ""), self.call(*self.alpha()))

    def test_alpha_item_offsets_do_not_change_cli_coefficient(self):
        self.write("a,b\n9007199254740992,0\n9007199254740994,1\n9007199254740996,2\n")
        before = self.path.read_bytes()
        self.assertEqual((0, "alpha=0.8889 k=2 n=3\n", ""), self.call(*self.alpha()))
        self.assertEqual(before, self.path.read_bytes())

    def test_icc_keeps_legacy_target_compatibility_without_filtering_rows(self):
        self.write("a,b\n1,1\n2,2\n3,3\n")
        self.assertEqual((0, "icc_a1=1.0000 n=3 k=2\n", ""), self.call(
            "icc", "--csv", str(self.path), "--raters", " a , b ", "--target", "overall",
        ))

    def test_ancova_known_direction_and_sd_match_independent_formula(self):
        self.write_ancova()
        sd = math.sqrt(65 / 30)
        self.assertEqual((0, f"d={3 / sd:.4f} pooled_pre_sd={sd:.4f}\n", ""), self.call(
            "ancova", "--csv", str(self.path), "--pre", "pre", "--post", "post", "--group", "arm",
        ))

    def test_integer_labels_sort_numerically_without_float_rounding(self):
        expected = None
        for low, high in ((2, 10), (-20, -10), (-7, 5),
                          (2 ** 53, 2 ** 53 + 1), (10 ** 100, 10 ** 100 + 1)):
            self.write_ancova([low if arm == 0 else high for arm in self.group])
            result = self.call("ancova", "--csv", str(self.path), "--pre", "pre",
                               "--post", "post", "--group", "arm")
            self.assertEqual(0, result[0])
            self.assertEqual("", result[2])
            expected = result if expected is None else expected
            self.assertEqual(expected, result)
            self.assertGreater(float(result[1].split()[0].split("=")[1]), 0)

    def test_reversing_integer_labels_reverses_cli_effect(self):
        self.write_ancova([10 if arm == 0 else 2 for arm in self.group])
        code, stdout, stderr = self.call("ancova", "--csv", str(self.path), "--pre", "pre",
                                         "--post", "post", "--group", "arm")
        self.assertEqual(0, code)
        self.assertEqual("", stderr)
        self.assertLess(float(stdout.split()[0].split("=")[1]), 0)

    def test_signed_zero_padded_and_spaced_integer_labels_are_supported(self):
        self.write_ancova([" -002 " if arm == 0 else " +0010 " for arm in self.group])
        self.assertEqual(0, self.call("ancova", "--csv", str(self.path), "--pre", "pre",
                                      "--post", "post", "--group", "arm")[0])

    def test_unselected_text_columns_are_not_treated_as_measurements(self):
        self.write('a,b,note\n1,1,"private-cell-sentinel, note\n\ncontinued"\n2,2,text\n3,3,text')
        self.assertEqual((0, "alpha=1.0000 k=2 n=3\n", ""), self.call(*self.alpha()))

    def test_computation_does_not_modify_input_file(self):
        self.write("a,b\n1,1\n2,2\n3,3\n")
        before = self.path.read_bytes()
        self.assertEqual(0, self.call(*self.alpha())[0])
        self.assertEqual(before, self.path.read_bytes())

    def test_default_and_explicit_self_test_still_work(self):
        for arguments in ((), ("--self-test",)):
            code, stdout, stderr = self.call(*arguments)
            self.assertEqual(0, code)
            self.assertIn("自检通过", stdout)
            self.assertEqual("", stderr)

    def test_help_is_available_without_opening_csv(self):
        with mock.patch.object(Path, "open", side_effect=AssertionError("must not open")):
            code, stdout, stderr = self.call("--help")
        self.assertEqual(0, code)
        self.assertIn("--items", stdout)
        self.assertEqual("", stderr)

    def test_self_test_cannot_silently_ignore_analysis_options(self):
        for arguments in (("--csv", "private-path-sentinel"),
                          ("--items", "a,b"), ("--self-test", "alpha"),
                          ("--self-test", "--csv", "private-path-sentinel")):
            self.assert_failure(*arguments)

    def test_unknown_commands_and_parser_errors_do_not_echo_arguments(self):
        for arguments in (("private-argument-sentinel", "--csv", "private-path-sentinel"),
                          ("alpha", "--private-argument-sentinel"),
                          ("alpha", "--csv"),
                          ("alpha", "--cs", "private-path-sentinel"),
                          ("alpha", "private-argument-sentinel")):
            self.assert_failure(*arguments)

    def test_missing_and_blank_csv_option(self):
        for arguments in (("alpha", "--items", "a,b"),
                          ("alpha", "--csv", "", "--items", "a,b"),
                          ("alpha", "--csv", "   ", "--items", "a,b")):
            self.assert_failure(*arguments)

    def test_missing_column_options_for_every_command(self):
        self.write_ancova()
        for command, options in (("alpha", ()), ("icc", ()),
                                 ("ancova", ("--pre", "pre", "--post", "post")),
                                 ("ancova", ("--pre", "pre", "--group", "arm")),
                                 ("ancova", ("--post", "post", "--group", "arm"))):
            self.assert_failure(command, "--csv", str(self.path), *options)

    def test_empty_duplicate_and_single_measurement_column_selection(self):
        self.write("a,b\n1,1\n2,2\n3,3\n")
        for command, option in (("alpha", "--items"), ("icc", "--raters")):
            for columns in ("", " ", "a", "a,a", "a, a", ",a,b", "a,,b", "a,b,"):
                self.assert_failure(command, "--csv", str(self.path), option, columns)

    def test_ancova_requires_nonblank_distinct_column_roles(self):
        self.write_ancova()
        for pre, post, group in (("", "post", "arm"), ("pre", " ", "arm"),
                                 ("pre", "post", ""), ("pre", "pre", "arm"),
                                 ("pre", "post", "pre"), ("arm", "post", "arm")):
            self.assert_failure("ancova", "--csv", str(self.path), "--pre", pre,
                                "--post", post, "--group", group)

    def test_options_for_another_command_are_not_silently_ignored(self):
        self.write_ancova()
        for arguments in (("alpha", "--items", "pre,post", "--raters", "pre,post"),
                          ("alpha", "--items", "pre,post", "--target", "overall"),
                          ("icc", "--raters", "pre,post", "--pre", "pre"),
                          ("ancova", "--pre", "pre", "--post", "post", "--group", "arm",
                           "--items", "pre,post")):
            self.assert_failure(*arguments, "--csv", str(self.path))

    def test_missing_file_directory_and_nul_path_are_controlled_errors(self):
        for path in (str(self.path), self.directory.name, "private-path-sentinel\x00.csv"):
            self.assert_failure("alpha", "--csv", path, "--items", "a,b")

    def test_os_errors_are_sanitized_and_file_handles_close(self):
        with mock.patch.object(Path, "open", side_effect=PermissionError("private-path-sentinel")):
            self.assert_failure(*self.alpha())
        handle = io.StringIO("a,b\n1,private-cell-sentinel\n2,2\n")
        with mock.patch.object(Path, "open", return_value=handle):
            self.assert_failure(*self.alpha())
        self.assertTrue(handle.closed)

    def test_invalid_utf8_is_rejected_without_traceback(self):
        self.path.write_bytes(b"a,b\n1,1\n2,\xff\n")
        self.assert_failure(*self.alpha())

    def test_empty_file_header_only_and_blank_records_are_rejected(self):
        for text in ("", "﻿", "\n", "a,b\n", "a,b\n\n", "a,b\n1,1\n\n2,2\n"):
            self.write(text)
            self.assert_failure(*self.alpha())

    def test_blank_duplicate_and_padded_header_names_are_rejected(self):
        for header in ("a,", "a, ", "a,a", " a,b", "a,b ", "a,b,a", "a, a"):
            self.write(header + "\n1,1\n2,2\n3,3\n")
            self.assert_failure(*self.alpha())

    def test_missing_selected_columns_are_rejected_without_echo(self):
        self.write("a,b\n1,1\n2,2\n3,3\n")
        for command, option in (("alpha", "--items"), ("icc", "--raters")):
            self.assert_failure(command, "--csv", str(self.path), option,
                                "a,private-column-sentinel")
        self.assert_failure("ancova", "--csv", str(self.path), "--pre", "a", "--post", "b",
                            "--group", "private-column-sentinel")

    def test_short_and_long_rows_are_rejected_even_in_unused_columns(self):
        for text in ("a,b\n1\n2,2\n3,3\n", "a,b\n1,1,extra\n2,2\n3,3\n",
                     "a,b,note\n1,1\n2,2,text\n3,3,text\n"):
            self.write(text)
            self.assert_failure(*self.alpha())

    def test_malformed_quoting_is_rejected(self):
        for text in ('a,b\n1,"private-cell-sentinel\n2,2\n3,3\n',
                     'a,b\n1,"1"extra\n2,2\n3,3\n'):
            self.write(text)
            self.assert_failure(*self.alpha())

    def test_missing_invalid_and_nonfinite_numeric_cells_are_rejected(self):
        for value in ("", " ", "private-cell-sentinel", "True", "NaN", "nan", "inf",
                      "-Infinity", "1e9999", "1+2j"):
            self.write(f"a,b\n1,1\n2,{value}\n3,3\n")
            self.assert_failure(*self.alpha())
            self.assert_failure("icc", "--csv", str(self.path), "--raters", "a,b")
            for column in ("pre", "post"):
                self.write_ancova()
                text = self.path.read_text(encoding="utf-8").splitlines()
                row = text[-1].split(",")
                row[0 if column == "pre" else 1] = value
                text[-1] = ",".join(row)
                self.write("\n".join(text) + "\n")
                self.assert_failure("ancova", "--csv", str(self.path), "--pre", "pre",
                                    "--post", "post", "--group", "arm")

    def test_group_cells_require_signed_ascii_decimal_integer_syntax(self):
        for value in ("", " ", "1.0", "1e0", "True", "NaN", "inf", "1_0", "１", "0x10",
                      "private-cell-sentinel", "1" * 5000):
            self.write_ancova(self.group[:-1] + [value])
            self.assert_failure("ancova", "--csv", str(self.path), "--pre", "pre",
                                "--post", "post", "--group", "arm")

    def test_insufficient_or_undefined_matrices_fail_without_partial_results(self):
        for command, option, text in (("alpha", "--items", "a,b\n1,1\n"),
                                      ("alpha", "--items", "a,b\n1,3\n2,2\n3,1\n"),
                                      ("icc", "--raters", "a,b\n2,2\n2,2\n2,2\n")):
            self.write(text)
            self.assert_failure(command, "--csv", str(self.path), option, "a,b")

    def test_ancova_invalid_designs_are_sanitized(self):
        for text in ("pre,post,arm\n1,2,0\n2,3,0\n3,4,1\n",
                     "pre,post,arm\n1,2,0\n2,3,0\n3,4,0\n4,5,0\n",
                     "pre,post,arm\n1,2,0\n2,3,1\n3,4,2\n4,5,0\n",
                     "pre,post,arm\n1,2,0\n1,3,0\n2,4,1\n2,5,1\n"):
            self.write(text)
            self.assert_failure("ancova", "--csv", str(self.path), "--pre", "pre",
                                "--post", "post", "--group", "arm")

    def test_ancova_slope_underflow_is_sanitized_and_input_is_read_only(self):
        for sign in (-1, 1):
            self.pre = [value * 1e200 for value in (1, 2, 4, 2, 3, 5)]
            self.post = [sign * value * 1e-200 for value in (5, 7, 11, 10, 12, 16)]
            self.write_ancova()
            before = self.path.read_bytes()
            self.assert_failure("ancova", "--csv", str(self.path), "--pre", "pre",
                                "--post", "post", "--group", "arm")
            self.assertEqual(before, self.path.read_bytes())

    def test_ancova_slope_underflow_fails_in_isolated_process(self):
        self.pre = [value * 1e200 for value in self.pre]
        self.post = [value * 1e-200 for value in self.post]
        self.write_ancova()
        before = self.path.read_bytes()
        environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
                       "TMPDIR": self.directory.name, "TEMP": self.directory.name,
                       "TMP": self.directory.name}
        result = subprocess.run(
            [sys.executable, "-B", "-I", "-S", "-X", "utf8", str(Path(metrics.__file__)),
             "ancova", "--csv", str(self.path), "--pre", "pre", "--post", "post", "--group", "arm"],
            env=environment, capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(2, result.returncode)
        self.assertEqual("", result.stdout)
        self.assertIn("错误", result.stderr)
        for secret in (str(self.path), "sentinel", "Traceback", "1e+200", "5e-200"):
            self.assertNotIn(secret, result.stderr)
        self.assertEqual(before, self.path.read_bytes())

    def test_ancova_d_underflow_is_sanitized_and_input_is_read_only(self):
        self.pre = [value * 2.0 ** 700 for value in (-1, 1, -1, 1, 0)]
        self.group = [0, 0, 1, 1, 1]
        for sign in (-1, 1):
            for post in ([value * 2.0 ** -700 for value in (0, 0, 1, 1, 1)],
                         [value * 2.0 ** -350 for value in
                          (-1, 1, -1 + 2.0 ** -48, 1 + 2.0 ** -48, 2.0 ** -48)]):
                with self.subTest(sign=sign, zero_within_group=post[0] == 0):
                    self.post = [sign * value for value in post]
                    self.write_ancova()
                    before = self.path.read_bytes()
                    stderr = self.assert_failure("ancova", "--csv", str(self.path), "--pre", "pre",
                                                 "--post", "post", "--group", "arm")
                    for value in self.pre + self.post:
                        self.assertNotIn(repr(value), stderr)
                    self.assertEqual(before, self.path.read_bytes())

    def test_ancova_d_underflow_fails_in_isolated_process(self):
        self.pre = [value * 2.0 ** 700 for value in (-1, 1, -1, 1, 0)]
        self.post = [value * 2.0 ** -700 for value in (0, 0, 1, 1, 1)]
        self.group = [0, 0, 1, 1, 1]
        self.write_ancova()
        before = self.path.read_bytes()
        environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
                       "TMPDIR": self.directory.name, "TEMP": self.directory.name,
                       "TMP": self.directory.name}
        result = subprocess.run(
            [sys.executable, "-B", "-I", "-S", "-X", "utf8", str(Path(metrics.__file__)),
             "ancova", "--csv", str(self.path), "--pre", "pre", "--post", "post", "--group", "arm"],
            env=environment, capture_output=True, text=True, encoding="utf-8", timeout=10, check=False,
        )
        self.assertEqual(2, result.returncode)
        self.assertEqual("", result.stdout)
        self.assertIn("错误", result.stderr)
        for secret in (str(self.path), "sentinel", "Traceback", *(repr(value) for value in self.pre + self.post)):
            self.assertNotIn(secret, result.stderr)
        self.assertEqual(before, self.path.read_bytes())

    def test_ancova_representable_tiny_and_true_zero_effects_still_succeed(self):
        pre_scale = 2.0 ** 500
        self.pre = [value * pre_scale for value in (-1, 1, -1, 1, 0)]
        self.group = [0, 0, 1, 1, 1]
        for effect in (-2.0 ** -574, 0.0, 2.0 ** -574):
            with self.subTest(effect=effect):
                self.post = [value * effect for value in (0, 0, 1, 1, 1)]
                actual = metrics.anova_effect_size(self.pre, self.post, self.group)
                self.assertEqual(effect / pre_scale, actual["d"])
                if effect:
                    self.assertNotEqual(0, actual["d"])
                self.write_ancova()
                before = self.path.read_bytes()
                self.assertEqual((0, f"d={effect / pre_scale:.4f} pooled_pre_sd={pre_scale:.4f}\n", ""),
                                 self.call("ancova", "--csv", str(self.path), "--pre", "pre",
                                           "--post", "post", "--group", "arm"))
                self.assertEqual(before, self.path.read_bytes())

    def test_finite_inputs_with_overflow_do_not_print_nan_inf_or_traceback(self):
        for text in ("a,b\n1e308,1e308\n-1e308,-1e308\n2,2\n",
                     "a,b\n1e308,1e308\n1e308,1e308\n"):
            self.write(text)
            self.assert_failure(*self.alpha())
            self.assert_failure("icc", "--csv", str(self.path), "--raters", "a,b")

    def test_standalone_isolated_process_exit_codes_and_output(self):
        self.write("a,b\n1,1\n2,2\n3,3\n")
        environment = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1",
                       "TMPDIR": self.directory.name, "TEMP": self.directory.name,
                       "TMP": self.directory.name}
        cases = [(self.alpha(), 0),
                 (("icc", "--csv", str(self.path), "--raters", "a,b"), 0),
                 (("--help",), 0), (("--self-test",), 0),
                 (("private-argument-sentinel",), 2),
                 (("alpha", "--csv", str(self.path), "--items", "a,private-column-sentinel"), 2)]
        for arguments, expected in cases:
            result = subprocess.run(
                [sys.executable, "-B", "-I", "-S", "-X", "utf8", str(Path(metrics.__file__)),
                 *arguments], env=environment, capture_output=True, text=True, encoding="utf-8",
                timeout=10, check=False,
            )
            self.assertEqual(expected, result.returncode, result.stderr)
            if expected:
                self.assertEqual("", result.stdout)
                self.assertNotIn("sentinel", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn("错误", result.stderr)
            else:
                self.assertEqual("", result.stderr)


if __name__ == "__main__":
    unittest.main()
