"""纯标准库端到端回归测试：60 人（Form A/B + 18 指标）完整研究统计汇总与边界退化处理。"""
from __future__ import annotations

import csv
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest

import blind_packet
import receipt_importer
import study_summary


def _levels_to_scores(levels_by_code: dict[str, int]) -> tuple[float, dict[str, float]]:
    weights = blind_packet.DEFAULT_DIMENSION_WEIGHTS
    dims: dict[str, float] = {}
    for dim in receipt_importer.STANDARD_DIMENSIONS:
        vals = [levels_by_code[f"{dim}.{i}"] for i in range(1, 4)]
        dims[dim] = 25.0 * (sum(vals) / 3.0 - 1.0)
    overall = sum(weights[d] * dims[d] for d in receipt_importer.STANDARD_DIMENSIONS)
    return overall, dims


def _build_session(
    *,
    pkg_id: str,
    pseudo: str,
    task_code: str,
    scenario_key: str,
    role_key: str,
    codes: tuple[str, ...],
    levels_by_code: dict[str, int],
) -> dict:
    overall, dims = _levels_to_scores(levels_by_code)
    return {
        "sessionDigest": hashlib.sha256(f"{pkg_id}:{task_code}".encode("utf-8")).hexdigest(),
        "scenarioStableKey": scenario_key,
        "taskCode": task_code,
        "releaseVersion": 1,
        "roleStableKey": role_key,
        "completedAt": "2026-11-27T10:00:00Z",
        "providerProfileId": "mock-profile",
        "quality": "complete",
        "overallScore": overall,
        "dimensions": dims,
        "criteria": [
            {
                "code": code,
                "status": "observed",
                "level": levels_by_code[code],
                "weight": 1.0,
                "evidenceQuotes": [f"证据引用_{code}"],
            }
            for code in codes
        ],
        "auxiliaryAcoustic": {"speechRateCharsPerMin": 200.0, "pauseCount": 2},
        "transcriptTurns": [
            {"turnIndex": 1, "rolePrompt": "请说明处理方式。", "userConfirmedText": f"{pseudo} 作答内容。"}
        ],
    }


def _formal_session(key, pseudo, tp, form):
    from test_receipt_importer import _make_receipt

    record = _make_receipt(
        package_id=f"{pseudo}-{tp}-{key}", pseudonym=pseudo, timepoint=tp, form_id=form,
        task_code="C01-v4" if key == "c01" else key.upper(), scenario_key=key,
        controlled=pseudo != "unsupervised",
        quality="partial" if pseudo == "partial" and key == "p01" else "complete",
    )
    sess = record["payload"]["sessions"][0]
    sess["releaseVersion"] = 4 if key == "c01" else 1
    # 带不同时区的前后测，转成 UTC 后后测晚于前测。
    sess["completedAt"] = "2026-10-26T10:00:00+08:00" if tp == "T0" else "2026-11-23T03:00:00Z"
    if sess["quality"] == "complete":
        # 各发布量规 D1–D6 的必需指标序号。
        metrics = {
            "i01": (3, 1, 3, 1, 2, 1), "c01": (1, 2, 1, 2, 1, 2),
            "i02": (2, 1, 3, 1, 2, 3), "p01": (1, 2, 1, 2, 1, 2),
        }
        sess["criteria"] = [
            {"code": f"D{index}.{metric}", "status": "observed", "level": 4, "required": True,
             "weight": 1, "evidenceQuotes": ["对齐接口限制"]}
            for index, metric in enumerate(metrics[key], start=1)
        ]
        sess["criteria"].append({
            "code": "D4.3", "status": "not_observed", "level": None, "required": False,
            "weight": 1, "evidenceQuotes": [],
        })
        sess["dimensions"] = {f"D{index}": 75 for index in range(1, 7)}
    if pseudo != "legacy":
        sess.update(judgeProvider="openai-compatible", judgeModelId="v1",
                    scorerPolicyVersion="1.0.0", scriptFallbackUsed=False)
    return record


class StudySummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(
            prefix=".study-test-", dir=Path(__file__).resolve().parent,
        )
        self.addCleanup(self.tmpdir.cleanup)
        self.root = Path(self.tmpdir.name)

    def test_formal_admission_keeps_only_controlled_complete_real_judge_pairs(self):
        for pseudo in ("valid", "mixed", "legacy", "partial", "missing", "unsupervised",
                       "changed", "fallback", "version"):
            for tp, form, keys in (("T0", "form_a", ("i01", "c01")),
                                   ("T4", "form_b", ("i02", "p01"))):
                for key in keys:
                    if key == "p01" and pseudo == "missing":
                        continue
                    package = f"{pseudo}-{tp}-{key}"
                    record = _formal_session(key, pseudo, tp, form)
                    sess = record["payload"]["sessions"][0]
                    if pseudo != "legacy":
                        sess["judgeProvider"] = "mock" if pseudo == "mixed" and key == "p01" else "openai-compatible"
                        sess["judgeModelId"] = "v2" if pseudo == "changed" and key == "p01" else "v1"
                        sess["scriptFallbackUsed"] = pseudo == "fallback" and key == "p01"
                        if pseudo == "version" and key == "p01":
                            sess["taskCode"] = "P01-v5"
                    record["integrity"]["payloadDigest"] = receipt_importer.compute_jcs_sha256(record["payload"])
                    (self.root / f"{package}.json").write_text(json.dumps(record), encoding="utf-8")
        imported = receipt_importer.import_receipts(self.root)
        self.assertEqual(["valid"], [row["studyPseudonym"] for row in imported.paired_rows])
        summary = study_summary.summarize_study(self.root)
        self.assertEqual(1, summary["counts"]["pairedParticipants"])
        self.assertEqual("missing_human_ratings", summary["primaryOutcomeSource"])
        self.assertEqual("undefined", summary["ancovaPrimary"]["status"])
        admission = summary["admission"]
        self.assertEqual(4, admission["includedSessions"])
        self.assertEqual(31, admission["excludedSessions"])
        reasons = {code for row in admission["exclusions"] for code in row["reasons"]}
        self.assertTrue({"simulated_judge", "unknown_judge", "not_controlled", "incomplete_form",
                         "quality_not_complete", "inconsistent_judge", "script_fallback",
                         "task_version_mismatch"} <= reasons)
        self.assertNotIn("valid-", json.dumps(admission["exclusions"]))

        # 两批内部一致但模型不同的有效完整回执需分批分析，不默认选择某一组。
        for in_file in self.root.glob("valid-*.json"):
            record = json.loads(in_file.read_text(encoding="utf-8"))
            payload = record["payload"]
            payload["studyPseudonym"] = "second"
            payload["packageId"] = "second-" + payload["packageId"]
            sess = payload["sessions"][0]
            sess["sessionDigest"] = hashlib.sha256(payload["packageId"].encode()).hexdigest()
            sess["judgeModelId"] = "v2"
            record["integrity"]["payloadDigest"] = receipt_importer.compute_jcs_sha256(payload)
            (self.root / f"second-{in_file.name}").write_text(json.dumps(record), encoding="utf-8")
        mixed = receipt_importer.import_receipts(self.root)
        self.assertEqual(0, mixed.admission["includedSessions"])
        self.assertEqual(8, sum("mixed_protocol" in row["reasons"] for row in mixed.admission["exclusions"]))

    def _write_pair(self, pseudo, edit):
        for tp, form, keys in (("T0", "form_a", ("i01", "c01")), ("T4", "form_b", ("i02", "p01"))):
            for key in keys:
                record = _formal_session(key, pseudo, tp, form)
                payload = record["payload"]
                edit(payload["sessions"][0], tp, key)
                record["integrity"]["payloadDigest"] = receipt_importer.compute_jcs_sha256(payload)
                (self.root / f"{pseudo}-{key}.json").write_text(json.dumps(record), encoding="utf-8")

    def _four_task_ratings(self, missing):
        receipts_dir = self.root / "receipts"
        receipts_dir.mkdir()
        for pseudo in ("first", "second"):
            for tp, form, keys in (("T0", "form_a", ("i01", "c01")), ("T4", "form_b", ("i02", "p01"))):
                for key in keys:
                    record = _formal_session(key, pseudo, tp, form)
                    payload = record["payload"]
                    if pseudo == "second":
                        payload["studyArm"] = "control"
                    row = payload["sessions"][0]
                    row["criteria"].append({
                        "code": "D1.9", "status": "not_applicable", "level": None, "required": False
                    })
                    record["integrity"]["payloadDigest"] = receipt_importer.compute_jcs_sha256(payload)
                    (receipts_dir / f"{pseudo}-{key}.json").write_text(json.dumps(record), encoding="utf-8")
        key_map = self.root / "map.json"
        paths = blind_packet.generate_blind_packets(
            receipt_importer.import_receipts(receipts_dir), out_dir=self.root / "packet",
            key_map_path=key_map, seed=10,
        )
        mapping = json.loads(key_map.read_text(encoding="utf-8"))["mapping"]
        with paths["rater_sheet_template_csv"].open(encoding="utf-8", newline="") as f:
            template = list(csv.DictReader(f))
        ratings = []
        for name in ("R1", "R2"):
            file = self.root / f"{name}.csv"
            ratings.append(file)
            with file.open("w", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=list(template[0]))
                writer.writeheader()
                for row in template:
                    meta = mapping[row["blindId"]]
                    filled = dict(row, raterId=name)
                    for code in meta["aiCriteria"]:
                        filled[code] = "5" if meta["studyPseudonym"] == "first" else "1"
                    if meta["studyPseudonym"] == "first" and name == "R2" and row["taskCode"] == "P01":
                        filled[missing] = "not_observed"
                    writer.writerow(filled)
        return receipts_dir, key_map, ratings

    def test_blind_pair_needs_every_submitted_task_even_when_other_task_scored_100(self):
        receipts, key, ratings = self._four_task_ratings("D1.1")
        rec = blind_packet.collect_rater_sheets(ratings, key)
        self.assertEqual(["second"], [row["studyPseudonym"] for row in rec.paired_rows])
        self.assertEqual(0, rec.paired_rows[0]["post_overallScore"])
        summary = study_summary.summarize_study(receipts, key_map_path=key, rater_sheets=ratings)
        self.assertEqual(8, summary["admission"]["includedSessions"])
        self.assertEqual(1, summary["counts"]["pairedParticipants"])
        self.assertEqual(1, summary["counts"]["controlParticipants"])
        self.assertEqual(1, summary["ancovaPrimary"]["n"])
        self.assertEqual(2, summary["counts"]["receiptPairs"])
        human = summary["coverage"]["admitted"]["human"]
        self.assertEqual(7, human["scoredSessions"])
        self.assertEqual(1, human["missingOverallSessions"])
        self.assertEqual(1, human["pairsMissingOverall"])
        self.assertEqual({"T0": 0, "T4": 1}, human["missingOverallByTimepoint"])
        self.assertEqual(112, human["criterionRatings"])
        self.assertEqual(1, human["notObserved"])
        self.assertAlmostEqual(1 / 112, human["notObservedRatio"])
        self.assertEqual(7, summary["aiVsHumanIcc"]["overall"]["n"])
        self.assertEqual(8, summary["aiVsHumanIcc"]["dimensions"]["D2"]["n"])
        self.assertNotIn("first", json.dumps(human))

    def test_optional_human_abstention_keeps_zero_and_full_pair(self):
        receipts, key, ratings = self._four_task_ratings("D4.3")
        summary = study_summary.summarize_study(receipts, key_map_path=key, rater_sheets=ratings)
        self.assertEqual(2, summary["counts"]["pairedParticipants"])
        coverage = summary["coverage"]["admitted"]
        self.assertEqual(1, coverage["human"]["notObserved"])
        self.assertEqual(0, coverage["human"]["pairsMissingOverall"])
        self.assertEqual(56, coverage["ai"]["boundCriteria"])
        self.assertEqual(48, coverage["ai"]["observedCriteria"])
        self.assertEqual(8, coverage["ai"]["notObserved"])
        self.assertAlmostEqual(1 / 7, coverage["ai"]["notObservedRatio"])
        self.assertEqual(1, coverage["ai"]["requiredCoverageRatio"])

    def test_coverage_counts_before_exclusion_and_reports_undefined_denominators(self):
        self._write_pair("legacy", lambda s, tp, key: None)
        summary = study_summary.summarize_study(self.root)
        imported = summary["coverage"]["imported"]
        admitted = summary["coverage"]["admitted"]
        self.assertEqual(4, imported["sessions"])
        self.assertEqual(4, imported["ai"]["notObserved"])
        self.assertEqual(0, admitted["sessions"])
        self.assertIsNone(admitted["ai"]["notObservedRatio"])
        self.assertIsNone(admitted["ai"]["coverageRatio"])
        self.assertIsNone(admitted["human"])
        self.assertIsNone(summary["counts"]["humanPairs"])
        self.assertIn("未提供盲评", study_summary.format_study_summary_text(summary))

    def test_alpha_means_repeated_criteria_without_using_file_order_or_changing_items(self):
        rows = [
            {"timepoint": "T0", "studyPseudonym": str(i),
             "criteria": [{"code": f"D1.{j}", "status": "observed", "level": v}
                          for j, v in enumerate(levels, start=1)]}
            for i in range(4) for levels in ([i + 1, i + 1, i + 1], [5 - i])
        ]
        def alpha(data):
            return study_summary._compute_per_dimension_alpha(data, confidence=0.95)["D1"]
        a = alpha(rows)
        self.assertEqual(a, alpha(rows[::-1]))
        self.assertAlmostEqual(0.75, a["alpha"])
        self.assertEqual(4, a["n"])
        self.assertEqual(4, a["repeatedItemCells"])
        for row in rows:
            row["criteria"] = row["criteria"][:2]
        self.assertEqual("undefined", alpha(rows)["status"])
        self.assertEqual(3, alpha(rows)["k"])

    def test_holm_keeps_six_planned_dimensions_if_some_are_undefined(self):
        dims = {dim: {"status": "undefined"} for dim in receipt_importer.STANDARD_DIMENSIONS}
        dims["D2"] = {"status": "ok", "p_value": 0.01}
        dims["D5"] = {"status": "ok", "p_value": 0.03}
        result = study_summary._adjust_dimensions(dims, alpha=0.05)
        self.assertEqual(6, result["m"])
        self.assertEqual(["D2", "D5"], result["dimensions"])
        self.assertEqual(["D1", "D3", "D4", "D6"], result["undefinedDimensions"])
        self.assertEqual([0.01, 0.03], result["raw_p_values"])
        self.assertEqual([0.06, 0.15], result["adjusted_p_values"])
        self.assertFalse(dims["D2"]["rejected_holm"])
        self.assertNotIn("p_adjusted_holm", dims["D6"])

    def test_undefined_draws_at_exact_tail_probability(self):
        from metrics import participant_bootstrap

        # The default seed draws only constant groups exactly 24, 25 or 26 times.
        for missing, people, constant in (
            (24, 7, {1, 2, 4, 5}), (25, 6, {0, 1, 5}), (26, 7, {1, 3, 4, 5})
        ):
            groups = [
                [[0, 0], [0, 0]] if i in constant else [[0, 0], [1, 1]]
                for i in range(people)
            ]
            with self.subTest(missing=missing):
                result = participant_bootstrap(groups, confidence=0.95, is_icc=True)
                self.assertEqual(result["undefinedDraws"], missing)
                self.assertEqual(result["icc_a1"], 1.0)
                self.assertEqual(result["status"], "ok" if missing < 25 else "undefined")
                self.assertEqual("ci_low" in result, missing < 25)
                self.assertEqual("ci_high" in result, missing < 25)

    def test_intervals_resample_whole_people_and_do_not_depend_on_blind_order(self):
        from metrics import icc_a1

        people = ["A", "A", "A", "B", "B", "C", "C", "D"]
        rows = [[0, 0], [30, 25], [10, 5], [95, 80], [70, 70], [50, 10], [60, 60], [28, 83]]
        result = study_summary._safe_icc_ci(rows, people, confidence=0.9)
        reversed_result = study_summary._safe_icc_ci(rows[::-1], people[::-1], confidence=0.9)
        self.assertEqual(result, reversed_result)
        self.assertEqual(4, result["participants"])
        self.assertEqual(8, result["n"])
        self.assertEqual("participant_bootstrap", result["intervalMethod"])
        self.assertAlmostEqual(icc_a1(rows)["icc_a1"], result["icc_a1"])
        rng = random.Random(result["seed"])
        draws = []
        for _ in range(result["draws"]):
            cohort = rng.choices(sorted(set(people)), k=4)
            data = [row for target in cohort for row, person in zip(rows, people) if person == target]
            draws.append(icc_a1(data)["icc_a1"])
        import statistics
        quantiles = statistics.quantiles(draws, n=20, method="inclusive")
        self.assertAlmostEqual(quantiles[0], result["ci_low"])
        self.assertAlmostEqual(quantiles[-1], result["ci_high"])
        one_person = study_summary._safe_icc_ci(rows[:3], people[:3], confidence=0.95)
        self.assertEqual("undefined", one_person["status"])
        self.assertEqual(1, one_person["participants"])
        self.assertNotIn("ci_low", one_person)

    def test_resampling_validates_the_source_matrix_once_per_estimate(self):
        from unittest.mock import patch
        import metrics

        matrix = [[0, 0], [1, 0], [2, 2], [3, 3]]
        with patch.object(metrics, "_measurement_matrix", wraps=metrics._measurement_matrix) as validate:
            output = study_summary._safe_icc_ci(matrix, ["A", "A", "B", "B"], confidence=0.95)
        self.assertEqual(1, validate.call_count)
        self.assertEqual("ok", output["status"])
        self.assertAlmostEqual(metrics.icc_a1(matrix)["icc_a1"], output["icc_a1"])
        bad = study_summary._safe_icc_ci(
            matrix + [[False, 3]], ["A", "A", "B", "B", "C"], confidence=0.95,
        )
        self.assertEqual("undefined", bad["status"])
        self.assertNotIn("icc_a1", bad)

    def test_few_valid_resamples_never_fall_back_to_independent_sessions(self):
        result = study_summary._safe_icc_ci(
            [[0, 0], [0, 0], [100, 100], [100, 100]], ["A", "A", "B", "B"], confidence=0.95,
        )
        self.assertEqual("undefined", result["status"])
        self.assertEqual(1, result["icc_a1"])
        self.assertGreater(result["undefinedDraws"], 0)
        self.assertNotIn("ci_low", result)

    def test_formal_evidence_must_come_from_confirmed_answers_in_the_same_session(self):
        def change_evidence(sess, tp, key):
            if key != "c01":
                return
            item = sess["criteria"][0]
            if case == "missing":
                item.pop("evidenceQuotes")
            elif case == "null":
                item["evidenceQuotes"] = None
            elif case == "empty":
                item["evidenceQuotes"] = []
            elif case == "blank":
                item["evidenceQuotes"] = [" \t　"]
            elif case == "redacted":
                sess["transcriptTurns"][0]["userConfirmedText"] += "[REDACTED_PHONE]"
                item["evidenceQuotes"] = ["[REDACTED_PHONE]"]
            elif case == "prompt":
                item["evidenceQuotes"] = [sess["transcriptTurns"][0]["rolePrompt"]]
            elif case == "optional":
                sess["criteria"][-1].update(status="observed", level=3)
            elif case == "historical":
                sess.pop("transcriptTurns")
            else:
                sess["transcriptTurns"].append(
                    {"turnIndex": 2, "rolePrompt": "下一步呢？", "userConfirmedText": "我会核对范围。"}
                )
                item["evidenceQuotes"] = ["时间点。我会"] if case == "joined" else ["我会核对范围"]

        cases = ("valid", "missing", "null", "empty", "blank", "redacted", "prompt", "optional", "historical", "joined")
        for case in cases:
            self._write_pair(case, change_evidence)
        result = receipt_importer.import_receipts(self.root)
        self.assertEqual(len(cases) * 4, len(result.sessions))
        self.assertEqual(["valid"], [row["studyPseudonym"] for row in result.paired_rows])
        exclusions = result.admission["exclusions"]
        self.assertEqual((len(cases) - 1) * 4, len(exclusions))
        self.assertTrue(all("ineligible_pair" in row["reasons"] for row in exclusions))
        self.assertEqual(len(cases) - 1, sum("unverified_evidence" in row["reasons"] for row in exclusions))
        self.assertEqual(len(cases), len(receipt_importer.import_receipts(self.root, demo=True).paired_rows))

    def test_formal_admission_keeps_provider_profiles_separate_with_same_model_and_policy(self):
        old, new = "http-openai-compatible-ref-v2", "http-openai-compatible-ref-v3"
        self._write_pair("stable", lambda s, tp, key: s.update(providerProfileId=new))
        self._write_pair("switch", lambda s, tp, key: s.update(providerProfileId=old if tp == "T0" else new))
        result = receipt_importer.import_receipts(self.root)
        self.assertEqual(["stable"], [row["studyPseudonym"] for row in result.paired_rows])
        self.assertEqual(4, result.admission["excludedSessions"])
        self.assertTrue(all("inconsistent_judge" in row["reasons"] for row in result.admission["exclusions"]))
        self._write_pair("earlier", lambda s, tp, key: s.update(providerProfileId=old))
        mixed = receipt_importer.import_receipts(self.root)
        self.assertEqual(0, mixed.admission["includedSessions"])
        self.assertEqual(8, sum("mixed_protocol" in row["reasons"] for row in mixed.admission["exclusions"]))
        self.assertEqual(3, len(receipt_importer.import_receipts(self.root, demo=True).paired_rows))

    def test_formal_admission_requires_observed_dimensions_and_ordered_timestamps(self):
        cases = {
            "valid": {},
            "reverse": {"completedAt": "2026-10-26T01:59:59Z"},
            "equal": {"completedAt": "2026-10-26T02:00:00Z"},
            "naive": {"completedAt": "2026-11-23T03:00:00"},
            "invalid": {"completedAt": "2026-13-55T03:00:00Z"},
            "no_criteria": {"criteria": []},
            "missing_score": {"dimensions": {"D1": 75.0}},
            "null_score": {},
            "required_missing": {},
        }
        for pseudo, changes in cases.items():
            # 反序卷 B → A 同样有效，不能写死 T0 仅接收 A 卷。
            for tp, form, keys in (("T0", "form_b", ("p01", "i02")), ("T4", "form_a", ("c01", "i01"))):
                for key in keys:
                    record = _formal_session(key, pseudo, tp, form)
                    sess = record["payload"]["sessions"][0]
                    if key == "i01":
                        sess.update(changes)
                        if pseudo == "null_score":
                            sess["dimensions"]["D5"] = None
                        if pseudo == "required_missing":
                            sess["criteria"][-1]["required"] = True
                    record["integrity"]["payloadDigest"] = receipt_importer.compute_jcs_sha256(record["payload"])
                    (self.root / f"{pseudo}-{key}.json").write_text(json.dumps(record), encoding="utf-8")
        imported = receipt_importer.import_receipts(self.root)
        self.assertEqual(["valid"], [row["studyPseudonym"] for row in imported.paired_rows])
        self.assertEqual(32, imported.admission["excludedSessions"])
        reasons = {code for row in imported.admission["exclusions"] for code in row["reasons"]}
        self.assertTrue({"timepoint_order_mismatch", "invalid_completion_time", "incomplete_measurement"} <= reasons)
        demo = receipt_importer.import_receipts(self.root, demo=True)
        self.assertEqual(len(cases), len(demo.paired_rows))

    def test_end_to_end_60_participant_rct_with_blind_raters_and_all_metrics(self):
        rng = random.Random(20261127)
        receipts_dir = self.root / "receipts"
        receipts_dir.mkdir()

        form_a_tasks = (
            ("I01", "i01", "interviewer", ("D1.1", "D1.2", "D2.1", "D3.1", "D4.1", "D5.1", "D6.1", "D6.2", "D6.3")),
            ("C01-v4", "c01", "customer-liaison", ("D1.3", "D2.2", "D2.3", "D3.2", "D3.3", "D4.2", "D4.3", "D5.2", "D5.3")),
        )
        form_b_tasks = (
            ("I02", "i02", "interviewer", ("D1.1", "D1.2", "D2.1", "D2.2", "D3.1", "D4.1", "D5.1", "D5.2", "D6.1")),
            ("P01", "p01", "project-manager", ("D1.3", "D2.3", "D3.2", "D3.3", "D4.2", "D4.3", "D5.3", "D6.2", "D6.3")),
        )

        # 60 名受试者：30 对照组，30 实验组；各自平衡 T0/T4 题组顺序
        for idx in range(60):
            arm = "control" if idx < 30 else "intervention"
            pseudo = f"STU-{idx + 1:03d}"
            latent_base = 2 + (idx % 3)  # 2, 3, 4 的基线能力差异，保证内部一致性 α > 0.70
            order_ab = (idx % 2 == 0)

            for tp_idx, tp in enumerate(("T0", "T4")):
                use_form_a = order_ab if tp == "T0" else (not order_ab)
                form_id = "form_a" if use_form_a else "form_b"
                tasks = form_a_tasks if use_form_a else form_b_tasks
                pkg_id = f"PKG-{idx + 1:03d}-{tp}"

                # 生成该受试者在该时间点的 18 项指标真实水平：实验组后测整体提升 +1 档
                boost = 1 if (arm == "intervention" and tp == "T4") else 0
                levels: dict[str, int] = {}
                for dim_idx, dim in enumerate(receipt_importer.STANDARD_DIMENSIONS):
                    # 每个维度存在共同潜因子 + 微小条目扰动，产生约 0.75~0.90 的 Cronbach's α
                    dim_latent = min(5, max(1, latent_base + boost + ((idx + dim_idx) % 2 - 0)))
                    for item_idx in range(1, 4):
                        jitter = 0 if rng.random() < 0.75 else (-1 if dim_latent > 2 else 1)
                        levels[f"{dim}.{item_idx}"] = min(5, max(1, dim_latent + jitter))

                sessions = [
                    _build_session(
                        pkg_id=pkg_id,
                        pseudo=pseudo,
                        task_code=t_code,
                        scenario_key=s_key,
                        role_key=r_key,
                        codes=codes,
                        levels_by_code=levels,
                    )
                    for t_code, s_key, r_key, codes in tasks
                ]
                payload = {
                    "packageId": pkg_id,
                    "studyPseudonym": pseudo,
                    "studyArm": arm,
                    "timepoint": tp,
                    "formId": form_id,
                    "controlledMode": True,
                    "sessions": sessions,
                }
                envelope = {
                    "schemaVersion": "research-receipt.v1",
                    "exportedAt": "2026-11-27T12:00:00Z",
                    "integrity": {
                        "algorithm": "sha256-jcs",
                        "payloadDigest": receipt_importer.compute_jcs_sha256(payload),
                    },
                    "payload": payload,
                }
                (receipts_dir / f"{pkg_id}.career-sim-receipt.json").write_text(
                    json.dumps(envelope, ensure_ascii=False), encoding="utf-8"
                )

        # 生成双盲评分包并构造两位独立专家（在 AI 真实等级附近有微小独立扰动，保持高 ICC）
        imported = receipt_importer.import_receipts(receipts_dir)
        pkt_dir = self.root / "blind_pkt"
        key_map_path = self.root / "private_key_map.json"
        pkt_paths = blind_packet.generate_blind_packets(
            imported, out_dir=pkt_dir, key_map_path=key_map_path, seed=99
        )
        key_map = json.loads(key_map_path.read_text(encoding="utf-8"))["mapping"]

        with pkt_paths["rater_sheet_template_csv"].open(encoding="utf-8", newline="") as handle:
            template_rows = list(csv.DictReader(handle))
            fieldnames = list(template_rows[0].keys())

        rater1_csv = self.root / "rater_expert_1.csv"
        rater2_csv = self.root / "rater_expert_2.csv"
        for sheet_path, rater_id, rater_seed in ((rater1_csv, "EXP_1", 101), (rater2_csv, "EXP_2", 202)):
            r_rng = random.Random(rater_seed)
            with sheet_path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=fieldnames)
                writer.writeheader()
                for row in template_rows:
                    filled = dict(row)
                    filled["raterId"] = rater_id
                    meta = key_map[row["blindId"]]
                    for code in blind_packet.STANDARD_CRITERIA:
                        if filled[code] == "":
                            base_lvl = int(meta["aiCriteria"][code]["level"])
                            # 偶尔有 +/-1 档专家分歧，避免 ICC=1.0 退化
                            delta = 0 if r_rng.random() < 0.88 else (1 if base_lvl < 5 else -1)
                            filled[code] = str(base_lvl + delta)
                    writer.writerow(filled)

        formal = study_summary.summarize_study(
            receipts_dir, key_map_path=key_map_path, rater_sheets=[rater1_csv, rater2_csv],
        )
        self.assertEqual(0, formal["counts"]["pairedParticipants"])
        self.assertEqual("undefined", formal["interRaterIcc"]["overall"]["status"])
        self.assertEqual("undefined", formal["aiVsHumanIcc"]["overall"]["status"])
        summary = study_summary.summarize_study(
            receipts_dir,
            demo=True,
            key_map_path=key_map_path,
            rater_sheets=[rater1_csv, rater2_csv],
            include_form_covariate=True,
            alpha=0.05,
            confidence=0.95,
        )

        self.assertEqual("study-summary.v1", summary["schemaVersion"])
        self.assertEqual(60, summary["counts"]["pairedParticipants"])
        self.assertEqual(30, summary["counts"]["controlParticipants"])
        self.assertEqual(30, summary["counts"]["interventionParticipants"])
        self.assertEqual("human_blind_mean", summary["primaryOutcomeSource"])

        # 逐维 Cronbach's α 全部有定义且包含 95% CI
        for dim in receipt_importer.STANDARD_DIMENSIONS:
            a_entry = summary["perDimensionCronbachAlpha"][dim]
            self.assertEqual("ok", a_entry["status"], a_entry)
            self.assertEqual(3, int(a_entry["k"]))
            self.assertLess(a_entry["ci_low"], a_entry["alpha"])
            self.assertLess(a_entry["alpha"], a_entry["ci_high"])

        self.assertEqual(60, summary["perDimensionCronbachAlpha"]["D1"]["participants"])
        self.assertEqual(120, summary["perDimensionCronbachAlpha"]["D1"]["n"])
        for section in ("interRaterIcc", "aiVsHumanIcc"):
            for dim, item in {"overall": summary[section]["overall"], **summary[section]["dimensions"]}.items():
                self.assertEqual(60, item["participants"])
                # 本例 C01 夹具只含 D1–D5。D6 每人只有另三场可比较。
                self.assertEqual(180 if dim == "D6" else 240, item["n"])
                self.assertEqual("participant_bootstrap", item["intervalMethod"])
        # 评委间与 AI-vs-Human ICC(A,1) + 95% CI
        self.assertEqual("ok", summary["interRaterIcc"]["overall"]["status"])
        self.assertEqual("ok", summary["aiVsHumanIcc"]["overall"]["status"])
        self.assertGreater(summary["aiVsHumanIcc"]["overall"]["icc_a1"], 0.70)

        # 主结局 ANCOVA 显著且 d >= 0.5，含题组协变量
        prim = summary["ancovaPrimary"]
        self.assertEqual("ok", prim["status"])
        self.assertTrue(prim["form_covariate_used"])
        self.assertLess(prim["p_value"], 0.05)
        self.assertGreaterEqual(prim["d"], 0.5)
        self.assertGreater(prim["ci_low_d"], 0.0)

        # 次要 6 维 Holm 校正
        self.assertIsNotNone(summary["holmCorrection"])
        self.assertEqual(6, summary["holmCorrection"]["m"])
        for dim in receipt_importer.STANDARD_DIMENSIONS:
            d_entry = summary["ancovaDimensions"][dim]
            self.assertEqual("ok", d_entry["status"])
            self.assertIn("p_adjusted_holm", d_entry)
            self.assertIn("rejected_holm", d_entry)

        # 验证严格无 NaN/Inf JSON 序列化
        json.dumps(summary, ensure_ascii=False, allow_nan=False)

        # 验证独立进程 CLI 运行
        out_json = self.root / "summary_out.json"
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(
            [
                sys.executable, "-B", "-I", "-S", "-X", "utf8",
                str(Path(study_summary.__file__)),
                "--demo", "--confidence", "0.9", "--receipts", str(receipts_dir),
                "--key-map", str(key_map_path),
                "--raters", str(rater1_csv), str(rater2_csv),
                "--out", str(out_json),
            ],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=20, check=False,
        )
        self.assertEqual(0, proc.returncode, proc.stderr)
        self.assertIn("研究汇总报告", proc.stdout)
        self.assertEqual(8, proc.stdout.count("90% CI"))
        self.assertNotIn("95% CI", proc.stdout)
        self.assertEqual(0.9, json.loads(out_json.read_text(encoding="utf-8"))["confidence"])
        self.assertTrue(out_json.is_file())

    def test_graceful_undefined_alpha_when_k_less_than_2_and_cli_without_raters(self):
        # 仅含单题单条目的回执：D2/D5 只有 1 个指标 (k < 2) 时，逐维 α 应优雅标记为 undefined 而非崩溃
        r_dir = self.root / "small_receipts"
        r_dir.mkdir()
        for idx in range(6):
            arm = "control" if idx < 3 else "intervention"
            pseudo = f"MINI-{idx}"
            for tp in ("T0", "T4"):
                pkg_id = f"MINI-{idx}-{tp}"
                boost = 1 if (arm == "intervention" and tp == "T4") else 0
                lvl_a = min(5, 2 + (idx % 3) + boost)
                lvl_b = min(5, 3 + (idx % 2) + boost)
                sess = {
                    "sessionDigest": hashlib.sha256(pkg_id.encode("utf-8")).hexdigest(),
                    "scenarioStableKey": "c01",
                    "taskCode": "C01-v4",
                    "releaseVersion": 4,
                    "roleStableKey": "customer-liaison",
                    "completedAt": "2026-11-27T10:00:00Z",
                    "providerProfileId": "mock",
                    "quality": "complete",
                    "overallScore": 50.0 + 10.0 * boost + (idx % 3) * 5.0 + (1.5 if tp == "T4" and idx % 2 == 1 else 0.0),
                    "dimensions": {"D1": 50.0 + 10.0 * boost + (idx % 3) * 4.0, "D2": 50.0, "D3": 50.0, "D4": 50.0, "D5": 50.0, "D6": 50.0},
                    "criteria": [
                        {"code": "D1.1", "status": "observed", "level": lvl_a, "weight": 1.0, "evidenceQuotes": ["q"]},
                        {"code": "D1.2", "status": "observed", "level": lvl_b, "weight": 1.0, "evidenceQuotes": ["q"]},
                        {"code": "D2.2", "status": "observed", "level": lvl_a, "weight": 1.0, "evidenceQuotes": ["q"]},
                    ],
                    "transcriptTurns": [{"turnIndex": 1, "rolePrompt": "p", "userConfirmedText": "a"}],
                }
                payload = {
                    "packageId": pkg_id,
                    "studyPseudonym": pseudo,
                    "studyArm": arm,
                    "timepoint": tp,
                    "formId": "form_a",
                    "controlledMode": True,
                    "sessions": [sess],
                }
                env_obj = {
                    "schemaVersion": "research-receipt.v1",
                    "exportedAt": "2026-11-27T12:00:00Z",
                    "integrity": {"algorithm": "sha256-jcs", "payloadDigest": receipt_importer.compute_jcs_sha256(payload)},
                    "payload": payload,
                }
                (r_dir / f"{pkg_id}.json").write_text(json.dumps(env_obj, ensure_ascii=False), encoding="utf-8")

        self.assertEqual(0, study_summary.summarize_study(r_dir)["counts"]["pairedParticipants"])
        summary = study_summary.summarize_study(r_dir, demo=True)
        self.assertEqual("ai_score", summary["primaryOutcomeSource"])
        self.assertEqual("undefined", summary["perDimensionCronbachAlpha"]["D2"]["status"])
        self.assertEqual("undefined", summary["perDimensionCronbachAlpha"]["D5"]["status"])
        self.assertEqual("ok", summary["ancovaPrimary"]["status"])

    def test_rejects_mismatched_receipts_and_key_map_in_api_and_cli(self):
        def _write_study_set(subdir: Path, prefix: str, count: int) -> tuple[Path, Path, Path, Path]:
            subdir.mkdir()
            for idx in range(count):
                arm = "control" if idx < count // 2 else "intervention"
                pseudo = f"{prefix}-{idx + 1:02d}"
                for tp in ("T0", "T4"):
                    pkg_id = f"{prefix}-PKG-{idx + 1:02d}-{tp}"
                    sess = _build_session(
                        pkg_id=pkg_id,
                        pseudo=pseudo,
                        task_code="C01-v4",
                        scenario_key="c01",
                        role_key="customer-liaison",
                        codes=("D1.1", "D1.2", "D1.3", "D2.1", "D2.2", "D2.3",
                               "D3.1", "D3.2", "D3.3", "D4.1", "D4.2", "D4.3",
                               "D5.1", "D5.2", "D5.3", "D6.1", "D6.2", "D6.3"),
                        levels_by_code={f"D{d}.{i}": 3 + (1 if arm == "intervention" and tp == "T4" else 0)
                                        for d in range(1, 7) for i in range(1, 4)},
                    )
                    payload = {
                        "packageId": pkg_id,
                        "studyPseudonym": pseudo,
                        "studyArm": arm,
                        "timepoint": tp,
                        "formId": "form_a",
                        "controlledMode": True,
                        "sessions": [sess],
                    }
                    env_obj = {
                        "schemaVersion": "research-receipt.v1",
                        "exportedAt": "2026-11-27T12:00:00Z",
                        "integrity": {
                            "algorithm": "sha256-jcs",
                            "payloadDigest": receipt_importer.compute_jcs_sha256(payload),
                        },
                        "payload": payload,
                    }
                    (subdir / f"{pkg_id}.json").write_text(
                        json.dumps(env_obj, ensure_ascii=False), encoding="utf-8"
                    )

            imp = receipt_importer.import_receipts(subdir)
            pkt_dir = self.root / f"{prefix}_pkt"
            km_path = self.root / f"{prefix}_key_map.json"
            paths = blind_packet.generate_blind_packets(imp, out_dir=pkt_dir, key_map_path=km_path, seed=11)
            with paths["rater_sheet_template_csv"].open(encoding="utf-8", newline="") as handle:
                tmpl = list(csv.DictReader(handle))
                fnames = list(tmpl[0].keys())
            r1 = self.root / f"{prefix}_r1.csv"
            r2 = self.root / f"{prefix}_r2.csv"
            for sp, rid, lvl in ((r1, "R1", "3"), (r2, "R2", "4")):
                with sp.open("w", encoding="utf-8", newline="") as handle:
                    writer = csv.DictWriter(handle, fieldnames=fnames)
                    writer.writeheader()
                    for row in tmpl:
                        filled = dict(row)
                        filled["raterId"] = rid
                        for code in blind_packet.STANDARD_CRITERIA:
                            if filled[code] == "":
                                filled[code] = lvl
                        writer.writerow(filled)
            return subdir, km_path, r1, r2

        dir_a, km_a, r1_a, r2_a = _write_study_set(self.root / "set_a", "SETA", 4)
        dir_b, km_b, r1_b, r2_b = _write_study_set(self.root / "set_b", "SETB", 4)

        # 1. Completely mismatched receipts (dir_a) vs key_map (km_b) -> rejected in API and CLI
        with self.assertRaises(study_summary.StudySummaryError):
            study_summary.summarize_study(dir_a, key_map_path=km_b, rater_sheets=[r1_b, r2_b])

        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(
            [
                sys.executable, "-B", "-I", "-S", "-X", "utf8",
                str(Path(study_summary.__file__)),
                "--receipts", str(dir_a),
                "--key-map", str(km_b),
                "--raters", str(r1_b), str(r2_b),
            ],
            env=env, capture_output=True, text=True, encoding="utf-8", timeout=20, check=False,
        )
        self.assertEqual(2, proc.returncode)
        self.assertEqual("", proc.stdout)
        self.assertIn("错误", proc.stderr)
        self.assertNotIn("SETA", proc.stderr)
        self.assertNotIn("SETB", proc.stderr)
        self.assertNotIn(str(dir_a), proc.stderr)

        # 2. Same sessionDigest, tampered studyPseudonym / studyArm in blind_key_map.json -> rejected
        tampered_km = self.root / "tampered_km.json"
        km_obj = json.loads(km_a.read_text(encoding="utf-8"))
        first_bid = next(iter(km_obj["mapping"]))
        km_obj["mapping"][first_bid]["studyPseudonym"] = "OTHER-PSEUDO"
        tampered_km.write_text(json.dumps(km_obj, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(study_summary.StudySummaryError):
            study_summary.summarize_study(dir_a, key_map_path=tampered_km, rater_sheets=[r1_a, r2_a])

        # 同一批会话的旧映射也可能引用不同评分或权重，不能用它生成一致性和主结局。
        for change in ("aiOverallScore", "aiDimensions", "aiCriteria", "formId", "releaseVersion"):
            with self.subTest(change=change):
                old_map = json.loads(km_a.read_text(encoding="utf-8"))
                item = old_map["mapping"][first_bid]
                if change == "aiOverallScore":
                    item[change] = 0
                elif change == "aiDimensions":
                    item[change]["D1"] = 0
                elif change == "aiCriteria":
                    item[change]["D1.1"]["weight"] = 2
                elif change == "formId":
                    item[change] = "form_b" if item[change] != "form_b" else "form_a"
                else:
                    item[change] = 99
                tampered_km.write_text(json.dumps(old_map), encoding="utf-8")
                with self.assertRaises(study_summary.StudySummaryError):
                    study_summary.summarize_study(dir_a, key_map_path=tampered_km, rater_sheets=[r1_a, r2_a])

        # 3. Subset mismatch (receipts has all 4 participants, key_map only has 1) -> rejected
        subset_dir = self.root / "subset_receipts"
        subset_dir.mkdir()
        first_file = sorted(dir_a.glob("*.json"))[0]
        (subset_dir / first_file.name).write_text(first_file.read_text(encoding="utf-8"), encoding="utf-8")
        sub_imp = receipt_importer.import_receipts(subset_dir)
        sub_km = self.root / "sub_km.json"
        sub_paths = blind_packet.generate_blind_packets(sub_imp, out_dir=self.root / "sub_pkt", key_map_path=sub_km, seed=3)
        with sub_paths["rater_sheet_template_csv"].open(encoding="utf-8", newline="") as handle:
            sub_tmpl = list(csv.DictReader(handle))
            sub_fnames = list(sub_tmpl[0].keys())
        sr1 = self.root / "sr1.csv"
        sr2 = self.root / "sr2.csv"
        for sp, rid, lvl in ((sr1, "R1", "3"), (sr2, "R2", "4")):
            with sp.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.DictWriter(handle, fieldnames=sub_fnames)
                writer.writeheader()
                for row in sub_tmpl:
                    filled = dict(row)
                    filled["raterId"] = rid
                    for code in blind_packet.STANDARD_CRITERIA:
                        if filled[code] == "":
                            filled[code] = lvl
                    writer.writerow(filled)
        with self.assertRaises(study_summary.StudySummaryError):
            study_summary.summarize_study(dir_a, key_map_path=sub_km, rater_sheets=[sr1, sr2])


if __name__ == "__main__":
    unittest.main()
