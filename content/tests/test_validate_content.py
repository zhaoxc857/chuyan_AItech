"""内容校验回归：证据拒收一致、推进条件引用合法、多包目标唯一且不可回退。"""

from __future__ import annotations

import copy
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import validate_content as validator  # noqa: E402


class ContentValidatorTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        catalog = validator._load_json_strict(validator.CATALOG_PATH)
        entry = next(item for item in catalog["packs"] if item["stableKey"] == "c01")
        cls.bundle = validator.load_bundle(entry)
        cls.bound = {
            behavior["code"]
            for dimension in cls.bundle["parts"]["rubric"]["dimensions"]
            for behavior in dimension["behaviors"]
            if behavior.get("bound")
        }

    def tearDown(self):
        validator.ERRORS.clear()
        validator.NOTES.clear()

    def sample_errors(self, sample_name, sample):
        validator.ERRORS.clear()
        validator.NOTES.clear()
        validator.check_sample(sample_name, sample, self.bundle, self.bound)
        return list(validator.ERRORS)


class RoleDisclosureTests(ContentValidatorTestCase):
    def test_reject_undeclared_fact_before_packaging(self):
        bundle = copy.deepcopy(self.bundle)
        fact_id = bundle["parts"]["role"]["disclosableFactIds"].pop()
        validator.check_pack(bundle)
        self.assertTrue(any(fact_id in e and "角色卡未声明" in e for e in validator.ERRORS))


class EvidenceSourceIdentityTests(ContentValidatorTestCase):
    def duplicate_utterance_sample(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
        followup = sample["snapshot"]["turns"][1]["studentAnswer"]
        followup["utteranceId"] = "answer-01"
        for item in sample["expected"]["criteria"]:
            for evidence in item.get("evidence") or []:
                if evidence["utteranceId"] == "answer-02":
                    evidence["utteranceId"] = "answer-01"
        segment = followup["segments"][1]
        sample["expected"]["criteria"][0]["evidence"][0].update(
            segmentId=segment["segmentId"], quote=segment["text"],
        )
        return sample

    def duplicate_segment_sample(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
        answer = sample["snapshot"]["turns"][0]["studentAnswer"]
        answer["segments"][2]["segmentId"] = "s2"
        sample["expected"]["criteria"][0]["evidence"][0]["quote"] = answer["segments"][2]["text"]
        return sample

    def assert_identity_rejected(self, sample, message):
        with patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score:
            errors = self.sample_errors("ambiguous-source.json", sample)
        score.assert_not_called()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(message, errors[0])
        self.assertIn("无法唯一定位证据来源", errors[0])
        self.assertEqual(validator.NOTES, [])

    def test_followup_cannot_overwrite_first_answer_identity(self):
        self.assert_identity_rejected(
            self.duplicate_utterance_sample(), "第 2 轮的 utteranceId answer-01 重复",
        )

    def test_duplicate_utterance_with_disjoint_segments_is_rejected(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
        followup = sample["snapshot"]["turns"][1]["studentAnswer"]
        followup["utteranceId"] = "answer-01"
        renamed = {segment["segmentId"]: f"s{index + 4}" for index, segment in enumerate(followup["segments"])}
        for segment in followup["segments"]:
            segment["segmentId"] = renamed[segment["segmentId"]]
        for item in sample["expected"]["criteria"]:
            for evidence in item.get("evidence") or []:
                if evidence["utteranceId"] == "answer-02":
                    evidence.update(utteranceId="answer-01", segmentId=renamed[evidence["segmentId"]])
        self.assert_identity_rejected(sample, "第 2 轮的 utteranceId answer-01 重复")

    def test_later_segment_cannot_overwrite_earlier_segment_identity(self):
        self.assert_identity_rejected(
            self.duplicate_segment_sample(), "第 1 轮的 segmentId s2 在同一作答内重复",
        )

    def test_ambiguous_candidate_source_stops_before_evidence_checks(self):
        for make_sample, message in (
            (self.duplicate_utterance_sample, "utteranceId answer-01 重复"),
            (self.duplicate_segment_sample, "segmentId s2 在同一作答内重复"),
        ):
            with self.subTest(message=message):
                sample = make_sample()
                candidate = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"]["judgeCandidate"])
                candidate["snapshotId"] = sample["snapshot"]["snapshotId"]
                candidate["issuedCriteria"] = ["D1.1"]
                criterion = candidate["criteria"][0]
                criterion["evidence"] = copy.deepcopy(sample["expected"]["criteria"][0]["evidence"])
                candidate["criteria"] = [criterion]
                sample["judgeCandidate"] = candidate
                self.assertEqual(validator.validate_against_schema(
                    candidate, "judge-output.schema.json", "ambiguous-source.json",
                ), [])
                with patch.object(
                    validator, "validate_against_schema", wraps=validator.validate_against_schema,
                ) as check_schema:
                    self.assert_identity_rejected(sample, message)
                check_schema.assert_not_called()

    def test_declared_candidate_rejection_cannot_hide_ambiguous_source(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"])
        sample["snapshot"]["turns"][2]["studentAnswer"]["segments"][1]["segmentId"] = "s3"
        self.assert_identity_rejected(sample, "第 3 轮的 segmentId s3 在同一作答内重复")

    def test_frozen_samples_allow_segment_ids_reused_in_distinct_answers(self):
        for name, sample in self.bundle["samples"].items():
            with self.subTest(sample=name):
                self.assertEqual(self.sample_errors(name, sample), [])
        sample = self.bundle["samples"]["c01-good.json"]
        segments = validator.sample_segments(sample)
        for turn in sample["snapshot"]["turns"]:
            answer = turn["studentAnswer"]
            for segment in answer["segments"]:
                self.assertEqual(segments[(answer["utteranceId"], segment["segmentId"])], segment["text"])


class ExpectedCriterionContainerTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    FALSEY_VALUES = (None, False, 0, "", {})
    OTHER_NON_ARRAYS = (
        True, 7, 1.5, "D1.1",
        {"code": "D1.1", "status": "observed"},
        {"D1.1": {"status": "observed"}},
    )

    def assert_container_rejected(self, sample):
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-criterion-container.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            "content: 样例 invalid-criterion-container.json expected.criteria 必须为数组，无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])

    def test_falsey_non_arrays_are_not_treated_as_empty_criteria(self):
        for name in self.SAMPLE_NAMES:
            for value in self.FALSEY_VALUES:
                with self.subTest(sample=name, criteria=value):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"] = copy.deepcopy(value)
                    self.assert_container_rejected(sample)

    def test_scalars_strings_and_objects_are_not_iterated_or_wrapped(self):
        for name in self.SAMPLE_NAMES:
            for value in self.OTHER_NON_ARRAYS:
                with self.subTest(sample=name, criteria=value):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"] = copy.deepcopy(value)
                    self.assert_container_rejected(sample)

    def test_invalid_container_stops_before_rejection_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for value in (None, True, {"code": "D1.1"}):
                for rejection_mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason"):
                    with self.subTest(sample=name, criteria=value, rejections=rejection_mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["criteria"] = copy.deepcopy(value)
                        if rejection_mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif rejection_mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif rejection_mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        else:
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        self.assert_container_rejected(sample)

    def test_invalid_container_stops_before_ambiguous_evidence_source(self):
        for name in self.SAMPLE_NAMES:
            for value in (None, True, {"code": "D1.1"}):
                with self.subTest(sample=name, criteria=value):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"] = copy.deepcopy(value)
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    answers[1]["utteranceId"] = answers[0]["utteranceId"]
                    self.assert_container_rejected(sample)

    def test_missing_or_empty_arrays_still_fail_bound_criteria_check(self):
        for name, original in self.bundle["samples"].items():
            for criterion_mode in ("missing", "empty"):
                with self.subTest(sample=name, criteria=criterion_mode):
                    sample = copy.deepcopy(original)
                    if criterion_mode == "missing":
                        sample["expected"].pop("criteria")
                    else:
                        sample["expected"]["criteria"] = []
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("empty-criterion-container.json", sample)
                    segments.assert_called_once_with(sample)
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertTrue(any(
                        "expected.criteria 与绑定行为不一致" in error for error in errors
                    ), errors)
                    self.assertFalse(any("expected.criteria 必须为数组" in error for error in errors), errors)
                    self.assertEqual(sample["expected"].get("criteria", []), [])

    def test_frozen_arrays_keep_schema_evidence_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                if sample.get("judgeCandidate") is not None:
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + 1)
                    self.assertEqual(schema.call_args.args[1], "judge-output.schema.json")
                else:
                    schema.assert_not_called()
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedCriterionObjectTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    NON_OBJECTS = (None, [], "D1.1", False, 7)

    def assert_non_object_rejected(self, sample, index=0):
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-criterion-object.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-criterion-object.json expected.criteria[{index}] 必须为对象，无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])

    def test_null_and_scalar_expected_criteria_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            for item in (None, "", "D1.1", False, True, 0, 7, 1.5):
                with self.subTest(sample=name, criterion=item):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0] = item
                    self.assert_non_object_rejected(sample)

    def test_array_expected_criteria_are_rejected(self):
        values = ([], ["D1.1"], [{"code": "D1.1", "status": "observed"}])
        for name in self.SAMPLE_NAMES:
            for item in values:
                with self.subTest(sample=name, criterion=item):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0] = copy.deepcopy(item)
                    self.assert_non_object_rejected(sample)

    def test_non_object_criterion_is_rejected_at_start_middle_and_end(self):
        for name in self.SAMPLE_NAMES:
            for item in self.NON_OBJECTS:
                for index in (0, 5, 11):
                    with self.subTest(sample=name, criterion=item, index=index):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["criteria"].insert(index, copy.deepcopy(item))
                        self.assert_non_object_rejected(sample, index)

    def test_invalid_criterion_stops_before_rejection_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for item in self.NON_OBJECTS:
                for rejection_mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason"):
                    with self.subTest(sample=name, criterion=item, rejections=rejection_mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["criteria"][0] = copy.deepcopy(item)
                        if rejection_mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif rejection_mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif rejection_mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        else:
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        self.assert_non_object_rejected(sample)

    def test_invalid_criterion_stops_before_ambiguous_evidence_source(self):
        for name in self.SAMPLE_NAMES:
            for item in self.NON_OBJECTS:
                with self.subTest(sample=name, criterion=item):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0] = copy.deepcopy(item)
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    answers[1]["utteranceId"] = answers[0]["utteranceId"]
                    self.assert_non_object_rejected(sample)

    def test_frozen_objects_keep_schema_evidence_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                self.assertTrue(all(isinstance(item, dict) for item in sample["expected"]["criteria"]))
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                if sample.get("judgeCandidate") is not None:
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + 1)
                    self.assertEqual(schema.call_args.args[1], "judge-output.schema.json")
                else:
                    schema.assert_not_called()
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedCriterionCodeTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    INVALID_CODES = (None, "", [], {}, False, 7)

    def assert_code_rejected(self, sample, index=0):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-criterion-code.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-criterion-code.json expected.criteria[{index}].code 必须为非空字符串，无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_missing_code_is_rejected(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                sample["expected"]["criteria"][0].pop("code")
                self.assert_code_rejected(sample)

    def test_empty_code_is_rejected(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                sample["expected"]["criteria"][0]["code"] = ""
                self.assert_code_rejected(sample)

    def test_null_and_non_string_scalar_codes_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            for code in (None, False, True, 0, 7, 1.5):
                with self.subTest(sample=name, code=code):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0]["code"] = code
                    self.assert_code_rejected(sample)

    def test_array_and_object_codes_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            for code in ([], ["D1.1"], {}, {"code": "D1.1"}):
                with self.subTest(sample=name, code=code):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0]["code"] = copy.deepcopy(code)
                    self.assert_code_rejected(sample)

    def test_invalid_code_is_rejected_at_start_middle_and_end(self):
        for name in self.SAMPLE_NAMES:
            for code in self.INVALID_CODES:
                for index in (0, 5, 11):
                    with self.subTest(sample=name, code=code, index=index):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        criterion = copy.deepcopy(sample["expected"]["criteria"][0])
                        criterion["code"] = copy.deepcopy(code)
                        sample["expected"]["criteria"].insert(index, criterion)
                        self.assert_code_rejected(sample, index)

    def test_invalid_code_stops_before_rejection_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for code in self.INVALID_CODES:
                for rejection_mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason"):
                    with self.subTest(sample=name, code=code, rejections=rejection_mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["criteria"][0]["code"] = copy.deepcopy(code)
                        if rejection_mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif rejection_mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif rejection_mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        else:
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        self.assert_code_rejected(sample)

    def test_invalid_code_stops_before_ambiguous_evidence_source(self):
        for name in self.SAMPLE_NAMES:
            for code in self.INVALID_CODES:
                with self.subTest(sample=name, code=code):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0]["code"] = copy.deepcopy(code)
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    answers[1]["utteranceId"] = answers[0]["utteranceId"]
                    self.assert_code_rejected(sample)

    def test_nonempty_strings_pass_only_the_shape_gate(self):
        stop = "工程对照：code 形状门已通过，尚未检查指标引用或评分语义"
        for name in self.SAMPLE_NAMES:
            for code in ("D1.1", "D7.1", "unknown-code", " ", "D1.1 ", "X" * 17):
                with self.subTest(sample=name, code=code):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0]["code"] = code
                    original = copy.deepcopy(sample)
                    # 主动停止，不将非空字符串形状合格当作未知指标可引用。
                    with (
                        patch.object(validator, "sample_segments", side_effect=ValueError(stop)) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("criterion-code-shape.json", sample)
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]))
                    for call, rejection in zip(schema.call_args_list, sample["expected"]["rejections"]):
                        self.assertEqual(call.args, (
                            rejection["reason"], "../enums.json#/$defs/JudgeRejectionReason",
                            f"content: 样例 criterion-code-shape.json:expected.rejections[{rejection['code']}].reason",
                        ))
                    segments.assert_called_once_with(sample)
                    score.assert_not_called()
                    self.assertEqual(errors, [f"content: 样例 criterion-code-shape.json {stop}"])
                    self.assertEqual(validator.NOTES, [])
                    self.assertEqual(sample, original)

    def test_frozen_codes_keep_schema_evidence_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                self.assertTrue(all(
                    isinstance(item.get("code"), str) and item["code"]
                    for item in sample["expected"]["criteria"]
                ))
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                if sample.get("judgeCandidate") is not None:
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + 1)
                    self.assertEqual(schema.call_args.args[1], "judge-output.schema.json")
                else:
                    schema.assert_not_called()
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedCriterionStatusTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    INVALID_STATUSES = (None, False, 7, [], {}, "unknown")

    def assert_status_rejected(self, sample, index=0):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-criterion-status.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-criterion-status.json expected.criteria[{index}].status 必须为 observed、not_observed 或 not_applicable，无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_missing_status_is_rejected_without_a_default(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                sample["expected"]["criteria"][0].pop("status")
                self.assert_status_rejected(sample)

    def test_null_and_non_string_statuses_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            for status in (None, False, True, 0, 7, 1.5, [], ["observed"], {}, {"status": "observed"}):
                with self.subTest(sample=name, status=status):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0]["status"] = copy.deepcopy(status)
                    self.assert_status_rejected(sample)

    def test_status_strings_must_match_the_existing_enum_exactly(self):
        for name in self.SAMPLE_NAMES:
            for status in ("", "unknown", "Observed", "not-observed", "not_applicable ", " observed", "observed\n"):
                with self.subTest(sample=name, status=status):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0]["status"] = status
                    self.assert_status_rejected(sample)

    def test_invalid_status_is_rejected_at_start_middle_and_end(self):
        for name in self.SAMPLE_NAMES:
            for status in self.INVALID_STATUSES:
                for index in (0, 5, 10):
                    with self.subTest(sample=name, status=status, index=index):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["criteria"][index]["status"] = copy.deepcopy(status)
                        self.assert_status_rejected(sample, index)

    def test_invalid_status_stops_before_rejection_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for status in (None, [], "unknown"):
                for rejection_mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason"):
                    with self.subTest(sample=name, status=status, rejections=rejection_mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["criteria"][0]["status"] = copy.deepcopy(status)
                        if rejection_mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif rejection_mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif rejection_mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        else:
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        self.assert_status_rejected(sample)

    def test_invalid_status_stops_before_ambiguous_evidence_source(self):
        for name in self.SAMPLE_NAMES:
            for status in (None, [], "unknown"):
                with self.subTest(sample=name, status=status):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0]["status"] = copy.deepcopy(status)
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    answers[1]["utteranceId"] = answers[0]["utteranceId"]
                    self.assert_status_rejected(sample)

    def test_contract_status_values_pass_only_the_enum_gate(self):
        stop = "工程对照：status 枚举门已通过，尚未检查状态适用性或评分语义"
        enum = validator._load_json_strict(validator.REPO / "contracts" / "enums.json")["$defs"]["CriterionStatus"]
        for name in self.SAMPLE_NAMES:
            for status in enum["enum"]:
                with self.subTest(sample=name, status=status):
                    self.assertEqual(validator.validate_against_schema(
                        status, "../enums.json#/$defs/CriterionStatus", "criterion-status-enum",
                    ), [])
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["criteria"][0]["status"] = status
                    if status == "observed":
                        sample["expected"]["criteria"][0]["level"] = 3
                        sample["expected"]["criteria"][0]["evidence"] = copy.deepcopy(
                            self.bundle["samples"]["c01-good.json"]["expected"]["criteria"][0]["evidence"]
                        )
                    original = copy.deepcopy(sample)
                    # 在证据索引处主动停止，不把枚举合法当作状态及其配套字段均适用。
                    with (
                        patch.object(validator, "sample_segments", side_effect=ValueError(stop)) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("criterion-status-enum.json", sample)
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]))
                    for call, rejection in zip(schema.call_args_list, sample["expected"]["rejections"]):
                        self.assertEqual(call.args, (
                            rejection["reason"], "../enums.json#/$defs/JudgeRejectionReason",
                            f"content: 样例 criterion-status-enum.json:expected.rejections[{rejection['code']}].reason",
                        ))
                    segments.assert_called_once_with(sample)
                    score.assert_not_called()
                    self.assertEqual(errors, [f"content: 样例 criterion-status-enum.json {stop}"])
                    self.assertEqual(validator.NOTES, [])
                    self.assertEqual(sample, original)

    def test_frozen_statuses_keep_schema_evidence_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                if sample.get("judgeCandidate") is not None:
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + 1)
                    self.assertEqual(schema.call_args.args[1], "judge-output.schema.json")
                else:
                    schema.assert_not_called()
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedCriterionLevelTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")

    def observed_index(self, sample):
        return next(
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        )

    def assert_level_rejected(self, sample, index):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-criterion-level.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-criterion-level.json expected.criteria[{index}].level 在 observed 状态下必须为 1–5 整数（不含布尔值），无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_missing_observed_level_is_rejected_without_a_default(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                index = self.observed_index(sample)
                sample["expected"]["criteria"][index].pop("level")
                self.assert_level_rejected(sample, index)

    def test_non_integer_json_levels_are_rejected_without_coercion(self):
        for name in self.SAMPLE_NAMES:
            for level in (None, False, True, 1.0, 1.5, 5.0, "", "1", " 1 ", "bad", [], [1], {}, {"level": 1}):
                with self.subTest(sample=name, level=level):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    sample["expected"]["criteria"][index]["level"] = copy.deepcopy(level)
                    self.assert_level_rejected(sample, index)

    def test_out_of_range_and_huge_integer_levels_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            for level in (-1, 0, 6, 10**400):
                with self.subTest(sample=name, level=level):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    sample["expected"]["criteria"][index]["level"] = level
                    self.assert_level_rejected(sample, index)

    def test_invalid_level_is_rejected_at_first_middle_and_last_observed_item(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            observed = [
                index for index, item in enumerate(original["expected"]["criteria"])
                if item["status"] == "observed"
            ]
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                for level in (True, 1.0, [], 10**400):
                    with self.subTest(sample=name, index=index, level=level):
                        sample = copy.deepcopy(original)
                        sample["expected"]["criteria"][index]["level"] = copy.deepcopy(level)
                        self.assert_level_rejected(sample, index)

    def test_invalid_level_stops_before_rejection_and_candidate_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for level in (None, True, {}):
                for mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason", "invalid-candidate"):
                    with self.subTest(sample=name, level=level, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["level"] = copy.deepcopy(level)
                        if mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        elif mode == "invalid-reason":
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        else:
                            sample["judgeCandidate"] = {}
                        self.assert_level_rejected(sample, index)

    def test_invalid_level_stops_before_ambiguous_evidence_source(self):
        for name in self.SAMPLE_NAMES:
            for level in (None, True, []):
                with self.subTest(sample=name, level=level):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    sample["expected"]["criteria"][index]["level"] = copy.deepcopy(level)
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    answers[1]["utteranceId"] = answers[0]["utteranceId"]
                    self.assert_level_rejected(sample, index)

    def test_true_cannot_impersonate_a_frozen_level_one(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-bad.json"])
        self.assertEqual(sample["expected"]["criteria"][1]["status"], "observed")
        self.assertEqual(sample["expected"]["criteria"][1]["level"], 1)
        self.assertTrue(validator.validate_against_schema(
            True, "judge-output.schema.json#/$defs/JudgeCriterion/properties/level", "criterion-level",
        ))
        sample["expected"]["criteria"][1]["level"] = True
        self.assert_level_rejected(sample, 1)

    def test_all_five_integer_levels_pass_only_the_level_gate(self):
        stop = "工程对照：level 类型与边界门已通过，尚未核验证据或评分语义"
        for name in self.SAMPLE_NAMES:
            for level in range(1, 6):
                with self.subTest(sample=name, level=level):
                    self.assertEqual(validator.validate_against_schema(
                        level, "judge-output.schema.json#/$defs/JudgeCriterion/properties/level", "criterion-level",
                    ), [])
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    sample["expected"]["criteria"][index]["level"] = level
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", side_effect=ValueError(stop)) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("criterion-level-gate.json", sample)
                    segments.assert_called_once_with(sample)
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]))
                    score.assert_not_called()
                    self.assertEqual(errors, [f"content: 样例 criterion-level-gate.json {stop}"])
                    self.assertEqual(validator.NOTES, [])
                    self.assertEqual(sample, original)

    def test_valid_levels_keep_real_score_recalculation_including_both_boundaries(self):
        for level in range(1, 6):
            with self.subTest(level=level):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                for item in sample["expected"]["criteria"]:
                    if item["status"] == "observed":
                        item["level"] = level
                # 仅作等等级算术对照，不宣称这些等级与夹具原话语义相符。
                points = 25 * (level - 1)
                sample["expected"]["dimensionScores"] = {
                    dimension["code"]: points for dimension in self.bundle["parts"]["rubric"]["dimensions"]
                }
                sample["expected"]["overallScore"] = points
                sample["expected"]["overallScoreDisplay"] = f"{points:.1f}"
                original = copy.deepcopy(sample)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors("criterion-level-arithmetic.json", sample), [])
                segments.assert_called_once_with(sample)
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)

    def test_non_observed_statuses_do_not_acquire_a_required_level(self):
        stop = "工程对照：非 observed 不要求 level，不裁定状态适用性"
        for status in ("not_observed", "not_applicable"):
            with self.subTest(status=status):
                sample = copy.deepcopy(self.bundle["samples"]["c01-empty.json"])
                sample["expected"]["criteria"][0]["status"] = status
                self.assertNotIn("level", sample["expected"]["criteria"][0])
                original = copy.deepcopy(sample)
                with (
                    patch.object(validator, "sample_segments", side_effect=ValueError(stop)) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    errors = self.sample_errors("non-observed-level-gate.json", sample)
                segments.assert_called_once_with(sample)
                schema.assert_not_called()
                score.assert_not_called()
                self.assertEqual(errors, [f"content: 样例 non-observed-level-gate.json {stop}"])
                self.assertEqual(validator.NOTES, [])
                self.assertEqual(sample, original)

    def test_frozen_levels_keep_schema_evidence_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                if sample.get("judgeCandidate") is not None:
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + 1)
                    self.assertEqual(schema.call_args.args[1], "judge-output.schema.json")
                else:
                    schema.assert_not_called()
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedCriterionEvidenceContainerTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    EVIDENCE_SCHEMA = "judge-output.schema.json#/$defs/JudgeCriterion/properties/evidence"

    def observed_index(self, sample):
        return next(
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        )

    def assert_evidence_container_rejected(self, sample, index):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-criterion-evidence.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-criterion-evidence.json expected.criteria[{index}].evidence 在 observed 状态下必须为非空数组，无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_missing_observed_evidence_is_rejected_without_a_default(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                index = self.observed_index(sample)
                sample["expected"]["criteria"][index].pop("evidence")
                self.assert_evidence_container_rejected(sample, index)

    def test_non_array_evidence_is_rejected_without_coercion(self):
        for name in self.SAMPLE_NAMES:
            for evidence in (None, False, True, 0, 7, 1.5, "", "evidence", {}, {"utteranceId": "answer-01"}):
                with self.subTest(sample=name, evidence=evidence):
                    self.assertTrue(validator.validate_against_schema(
                        evidence, self.EVIDENCE_SCHEMA, "criterion-evidence-container",
                    ))
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    sample["expected"]["criteria"][index]["evidence"] = copy.deepcopy(evidence)
                    self.assert_evidence_container_rejected(sample, index)

    def test_empty_observed_evidence_array_is_rejected(self):
        self.assertTrue(validator.validate_against_schema(
            [], self.EVIDENCE_SCHEMA, "criterion-evidence-container",
        ))
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                index = self.observed_index(sample)
                sample["expected"]["criteria"][index]["evidence"] = []
                self.assert_evidence_container_rejected(sample, index)

    def test_invalid_container_is_rejected_at_first_middle_and_last_observed_item(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            observed = [
                index for index, item in enumerate(original["expected"]["criteria"])
                if item["status"] == "observed"
            ]
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                for evidence in (None, "evidence", [], {}):
                    with self.subTest(sample=name, index=index, evidence=evidence):
                        sample = copy.deepcopy(original)
                        sample["expected"]["criteria"][index]["evidence"] = copy.deepcopy(evidence)
                        self.assert_evidence_container_rejected(sample, index)

    def test_invalid_container_stops_before_rejection_and_candidate_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for evidence in (None, [], {"utteranceId": "answer-01"}):
                for mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason", "invalid-candidate"):
                    with self.subTest(sample=name, evidence=evidence, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["evidence"] = copy.deepcopy(evidence)
                        if mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        elif mode == "invalid-reason":
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        else:
                            sample["judgeCandidate"] = {}
                        self.assert_evidence_container_rejected(sample, index)

    def test_invalid_container_stops_before_ambiguous_evidence_source(self):
        for name in self.SAMPLE_NAMES:
            for evidence in (None, [], "evidence"):
                with self.subTest(sample=name, evidence=evidence):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    sample["expected"]["criteria"][index]["evidence"] = copy.deepcopy(evidence)
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    answers[1]["utteranceId"] = answers[0]["utteranceId"]
                    self.assert_evidence_container_rejected(sample, index)

    def test_one_to_three_valid_references_keep_real_evidence_and_scoring_checks(self):
        for name in self.SAMPLE_NAMES:
            for length in (1, 2, 3):
                with self.subTest(sample=name, length=length):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    evidence = sample["expected"]["criteria"][index]["evidence"]
                    # 仅作多来源结构对照；沿用夹具等级不代表新增短引经专家语义评分。
                    for turn in sample["snapshot"]["turns"]:
                        answer = turn["studentAnswer"]
                        for segment in answer["segments"]:
                            reference = {
                                "utteranceId": answer["utteranceId"],
                                "segmentId": segment["segmentId"], "quote": segment["text"],
                            }
                            if len(evidence) < length and reference not in evidence:
                                evidence.append(reference)
                    self.assertEqual(len(evidence), length)
                    self.assertEqual(validator.validate_against_schema(
                        evidence, self.EVIDENCE_SCHEMA, "criterion-evidence-container",
                    ), [])
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        self.assertEqual(self.sample_errors("criterion-evidence-array.json", sample), [])
                    segments.assert_called_once_with(sample)
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertEqual(len(validator.NOTES), 1)
                    self.assertEqual(sample, original)

    def test_non_observed_statuses_do_not_acquire_required_evidence(self):
        stop = "工程对照：非 observed 不要求 evidence，不裁定状态适用性"
        for status in ("not_observed", "not_applicable"):
            with self.subTest(status=status):
                sample = copy.deepcopy(self.bundle["samples"]["c01-empty.json"])
                sample["expected"]["criteria"][0]["status"] = status
                self.assertNotIn("evidence", sample["expected"]["criteria"][0])
                original = copy.deepcopy(sample)
                with (
                    patch.object(validator, "sample_segments", side_effect=ValueError(stop)) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    errors = self.sample_errors("non-observed-evidence-gate.json", sample)
                segments.assert_called_once_with(sample)
                schema.assert_not_called()
                score.assert_not_called()
                self.assertEqual(errors, [f"content: 样例 non-observed-evidence-gate.json {stop}"])
                self.assertEqual(validator.NOTES, [])
                self.assertEqual(sample, original)

    def test_frozen_arrays_keep_schema_evidence_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                if sample.get("judgeCandidate") is not None:
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + 1)
                    self.assertEqual(schema.call_args.args[1], "judge-output.schema.json")
                else:
                    schema.assert_not_called()
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedCriterionEvidenceObjectTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    ITEM_SCHEMAS = (
        "judge-output.schema.json#/$defs/JudgeCriterion/properties/evidence/items",
        "evidence-receipt.schema.json#/$defs/EvidenceRef",
    )

    def observed_index(self, sample):
        return next(
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        )

    def valid_references(self, sample, length):
        references = []
        for turn in sample["snapshot"]["turns"]:
            answer = turn["studentAnswer"]
            for segment in answer["segments"]:
                if validator._count_quote_occurrences(segment["text"], segment["text"]) == 1:
                    references.append({
                        "utteranceId": answer["utteranceId"],
                        "segmentId": segment["segmentId"], "quote": segment["text"],
                    })
                    if len(references) == length:
                        return references
        self.fail(f"样例缺少 {length} 条可唯一定位的结构对照引用")

    def assert_evidence_item_rejected(self, sample, index, evidence_index):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-evidence-item.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-evidence-item.json expected.criteria[{index}].evidence[{evidence_index}] 在 observed 状态下必须为对象，无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_non_object_items_are_rejected_without_coercion(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            index = self.observed_index(original)
            reference = original["expected"]["criteria"][index]["evidence"][0]
            for value in (None, False, True, 0, 7, 1.5, "", "evidence", [], ["evidence"], [reference]):
                with self.subTest(sample=name, value=value):
                    for schema_ref in self.ITEM_SCHEMAS:
                        self.assertTrue(validator.validate_against_schema(value, schema_ref, "evidence-item"))
                    sample = copy.deepcopy(original)
                    sample["expected"]["criteria"][index]["evidence"][0] = copy.deepcopy(value)
                    self.assert_evidence_item_rejected(sample, index, 0)

    def test_invalid_item_is_rejected_before_between_and_after_valid_objects(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            index = self.observed_index(original)
            references = self.valid_references(original, 2)
            for evidence_index in (0, 1, 2):
                for value in (None, False, 7, "evidence", [references[0]]):
                    with self.subTest(sample=name, evidence_index=evidence_index, value=value):
                        sample = copy.deepcopy(original)
                        evidence = copy.deepcopy(references)
                        evidence.insert(evidence_index, copy.deepcopy(value))
                        sample["expected"]["criteria"][index]["evidence"] = evidence
                        self.assert_evidence_item_rejected(sample, index, evidence_index)

    def test_invalid_item_is_rejected_at_first_middle_and_last_observed_criterion(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            observed = [
                index for index, item in enumerate(original["expected"]["criteria"])
                if item["status"] == "observed"
            ]
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                with self.subTest(sample=name, index=index):
                    sample = copy.deepcopy(original)
                    evidence = sample["expected"]["criteria"][index]["evidence"]
                    evidence.append(None)
                    self.assert_evidence_item_rejected(sample, index, len(evidence) - 1)

    def test_invalid_item_stops_before_rejection_and_candidate_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for value in (None, "evidence", []):
                for mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason", "invalid-candidate"):
                    with self.subTest(sample=name, value=value, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["evidence"][0] = copy.deepcopy(value)
                        if mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        elif mode == "invalid-reason":
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        else:
                            sample["judgeCandidate"] = {}
                        self.assert_evidence_item_rejected(sample, index, 0)

    def test_invalid_item_stops_before_ambiguous_evidence_sources(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            index = self.observed_index(original)
            reference = original["expected"]["criteria"][index]["evidence"][0]
            for value in (None, [reference]):
                for mode in ("utterance", "segment"):
                    with self.subTest(sample=name, value=value, mode=mode):
                        sample = copy.deepcopy(original)
                        sample["expected"]["criteria"][index]["evidence"][0] = copy.deepcopy(value)
                        answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                        if mode == "utterance":
                            answers[1]["utteranceId"] = answers[0]["utteranceId"]
                        else:
                            answers[0]["segments"][1]["segmentId"] = answers[0]["segments"][0]["segmentId"]
                        self.assert_evidence_item_rejected(sample, index, 0)

    def test_one_to_three_valid_objects_keep_real_source_and_scoring_checks(self):
        for name in self.SAMPLE_NAMES:
            for length in (1, 2, 3):
                with self.subTest(sample=name, length=length):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    # 沿用夹具等级，仅对照对象形状及来源定位，不充当追加引用的语义评分真值。
                    evidence = self.valid_references(sample, length)
                    for reference in evidence:
                        for schema_ref in self.ITEM_SCHEMAS:
                            self.assertEqual(validator.validate_against_schema(reference, schema_ref, "evidence-item"), [])
                    sample["expected"]["criteria"][index]["evidence"] = evidence
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        self.assertEqual(self.sample_errors("valid-evidence-objects.json", sample), [])
                    segments.assert_called_once_with(sample)
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertEqual(len(validator.NOTES), 1)
                    self.assertEqual(sample, original)

    def test_objects_with_unknown_sources_still_fail_existing_source_checks(self):
        for name in self.SAMPLE_NAMES:
            for field, value in (("utteranceId", "answer-99"), ("segmentId", "s99")):
                with self.subTest(sample=name, field=field):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    item = sample["expected"]["criteria"][index]
                    item["evidence"][0][field] = value
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("unknown-evidence-source.json", sample)
                    segments.assert_called_once_with(sample)
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertEqual(len(errors), 1, errors)
                    self.assertIn(f"指标 {item['code']} 的证据", errors[0])
                    self.assertIn("不在样例快照中", errors[0])
                    self.assertEqual(sample, original)

    def test_frozen_objects_keep_schema_source_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                if sample.get("judgeCandidate") is not None:
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + 1)
                    self.assertEqual(schema.call_args.args[1], "judge-output.schema.json")
                else:
                    schema.assert_not_called()
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedEvidenceUtteranceIdTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    ITEM_SCHEMAS = (
        "judge-output.schema.json#/$defs/JudgeCriterion/properties/evidence/items",
        "evidence-receipt.schema.json#/$defs/EvidenceRef",
    )

    def observed_index(self, sample):
        return next(
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        )

    def valid_references(self, sample, length):
        references = []
        for turn in sample["snapshot"]["turns"]:
            answer = turn["studentAnswer"]
            for segment in answer["segments"]:
                if validator._count_quote_occurrences(segment["text"], segment["text"]) == 1:
                    references.append({
                        "utteranceId": answer["utteranceId"],
                        "segmentId": segment["segmentId"], "quote": segment["text"],
                    })
                    if len(references) == length:
                        return references
        self.fail(f"样例缺少 {length} 条可唯一定位的结构对照引用")

    def assert_utterance_id_rejected(self, sample, index, evidence_index):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-evidence-utterance-id.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-evidence-utterance-id.json expected.criteria[{index}].evidence[{evidence_index}].utteranceId 在 observed 状态下必须为非空字符串，无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_missing_empty_and_non_string_ids_are_rejected_without_coercion(self):
        values = (
            ("missing", None), ("null", None), ("false", False), ("true", True),
            ("zero", 0), ("integer", 7), ("fraction", 1.5), ("empty-string", ""),
            ("empty-array", []), ("array", ["answer-01"]),
            ("empty-object", {}), ("object", {"id": "answer-01"}),
        )
        for name in self.SAMPLE_NAMES:
            for label, value in values:
                with self.subTest(sample=name, value=label):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    reference = sample["expected"]["criteria"][index]["evidence"][0]
                    if label == "missing":
                        reference.pop("utteranceId")
                    else:
                        reference["utteranceId"] = copy.deepcopy(value)
                    for schema_ref in self.ITEM_SCHEMAS:
                        self.assertTrue(validator.validate_against_schema(reference, schema_ref, "evidence-id"))
                    self.assert_utterance_id_rejected(sample, index, 0)

    def test_invalid_id_before_between_and_after_valid_references(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            index = self.observed_index(original)
            references = self.valid_references(original, 2)
            for evidence_index in (0, 1, 2):
                for value in (None, "", []):
                    with self.subTest(sample=name, evidence_index=evidence_index, value=value):
                        sample = copy.deepcopy(original)
                        evidence = copy.deepcopy(references)
                        invalid = copy.deepcopy(references[0])
                        invalid["utteranceId"] = copy.deepcopy(value)
                        evidence.insert(evidence_index, invalid)
                        sample["expected"]["criteria"][index]["evidence"] = evidence
                        self.assert_utterance_id_rejected(sample, index, evidence_index)

    def test_invalid_id_at_first_middle_and_last_observed_criterion(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            observed = [
                index for index, item in enumerate(original["expected"]["criteria"])
                if item["status"] == "observed"
            ]
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                with self.subTest(sample=name, index=index):
                    sample = copy.deepcopy(original)
                    sample["expected"]["criteria"][index]["evidence"][0].pop("utteranceId")
                    self.assert_utterance_id_rejected(sample, index, 0)

    def test_invalid_id_stops_before_rejection_and_candidate_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for value in (None, []):
                for mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason", "invalid-candidate"):
                    with self.subTest(sample=name, value=value, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["evidence"][0]["utteranceId"] = copy.deepcopy(value)
                        if mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        elif mode == "invalid-reason":
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        else:
                            sample["judgeCandidate"] = {}
                        self.assert_utterance_id_rejected(sample, index, 0)

    def test_invalid_id_stops_before_ambiguous_sources(self):
        for name in self.SAMPLE_NAMES:
            for value in (None, []):
                for mode in ("utterance", "segment"):
                    with self.subTest(sample=name, value=value, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["evidence"][0]["utteranceId"] = copy.deepcopy(value)
                        answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                        if mode == "utterance":
                            answers[1]["utteranceId"] = answers[0]["utteranceId"]
                        else:
                            answers[0]["segments"][1]["segmentId"] = answers[0]["segments"][0]["segmentId"]
                        self.assert_utterance_id_rejected(sample, index, 0)

    def test_valid_ids_keep_real_source_and_scoring_checks(self):
        for name in self.SAMPLE_NAMES:
            for length in (1, 2, 3):
                with self.subTest(sample=name, length=length):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    # 沿用夹具等级，仅对照来源身份，不充当追加引用的语义评分真值。
                    evidence = self.valid_references(sample, length)
                    for reference in evidence:
                        for schema_ref in self.ITEM_SCHEMAS:
                            self.assertEqual(validator.validate_against_schema(reference, schema_ref, "evidence-id"), [])
                    sample["expected"]["criteria"][index]["evidence"] = evidence
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        self.assertEqual(self.sample_errors("valid-evidence-ids.json", sample), [])
                    segments.assert_called_once_with(sample)
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertEqual(len(validator.NOTES), 1)
                    self.assertEqual(sample, original)

    def test_unknown_role_and_malformed_strings_still_fail_source_checks(self):
        for name in self.SAMPLE_NAMES:
            for value in ("answer-99", "role-01", " answer-01 ", "ANSWER-01", "answer-1", " "):
                with self.subTest(sample=name, value=value):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    item = sample["expected"]["criteria"][index]
                    item["evidence"][0]["utteranceId"] = value
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("unknown-evidence-utterance.json", sample)
                    segments.assert_called_once_with(sample)
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertEqual(len(errors), 1, errors)
                    self.assertIn(f"指标 {item['code']} 的证据", errors[0])
                    self.assertIn("不在样例快照中", errors[0])
                    self.assertEqual(sample, original)

    def test_frozen_samples_keep_schema_source_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                if sample.get("judgeCandidate") is not None:
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + 1)
                    self.assertEqual(schema.call_args.args[1], "judge-output.schema.json")
                else:
                    schema.assert_not_called()
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedEvidenceSegmentIdTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    ITEM_SCHEMAS = (
        "judge-output.schema.json#/$defs/JudgeCriterion/properties/evidence/items",
        "evidence-receipt.schema.json#/$defs/EvidenceRef",
    )

    def observed_index(self, sample):
        return next(
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        )

    def valid_references(self, sample, length):
        references = []
        for turn in sample["snapshot"]["turns"]:
            answer = turn["studentAnswer"]
            for segment in answer["segments"]:
                if validator._count_quote_occurrences(segment["text"], segment["text"]) == 1:
                    references.append({
                        "utteranceId": answer["utteranceId"],
                        "segmentId": segment["segmentId"], "quote": segment["text"],
                    })
                    if len(references) == length:
                        return references
        self.fail(f"样例缺少 {length} 条可唯一定位的结构对照引用")

    def assert_id_rejected(self, sample, index, evidence_index, field="segmentId"):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-evidence-segment-id.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-evidence-segment-id.json expected.criteria[{index}].evidence[{evidence_index}].{field} 在 observed 状态下必须为非空字符串，无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_missing_empty_and_non_string_ids_are_rejected_without_coercion(self):
        values = (
            ("missing", None), ("null", None), ("false", False), ("true", True),
            ("zero", 0), ("integer", 7), ("fraction", 1.5), ("empty-string", ""),
            ("empty-array", []), ("array", ["s1"]),
            ("empty-object", {}), ("object", {"id": "s1"}),
        )
        for name in self.SAMPLE_NAMES:
            for label, value in values:
                with self.subTest(sample=name, value=label):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    reference = sample["expected"]["criteria"][index]["evidence"][0]
                    if label == "missing":
                        reference.pop("segmentId")
                    else:
                        reference["segmentId"] = copy.deepcopy(value)
                    for schema_ref in self.ITEM_SCHEMAS:
                        self.assertTrue(validator.validate_against_schema(reference, schema_ref, "evidence-segment-id"))
                    self.assert_id_rejected(sample, index, 0)

    def test_invalid_id_before_between_and_after_valid_references(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            index = self.observed_index(original)
            references = self.valid_references(original, 2)
            for evidence_index in (0, 1, 2):
                for value in (None, "", []):
                    with self.subTest(sample=name, evidence_index=evidence_index, value=value):
                        sample = copy.deepcopy(original)
                        evidence = copy.deepcopy(references)
                        invalid = copy.deepcopy(references[0])
                        invalid["segmentId"] = copy.deepcopy(value)
                        evidence.insert(evidence_index, invalid)
                        sample["expected"]["criteria"][index]["evidence"] = evidence
                        self.assert_id_rejected(sample, index, evidence_index)

    def test_invalid_id_at_first_middle_and_last_observed_criterion(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            observed = [
                index for index, item in enumerate(original["expected"]["criteria"])
                if item["status"] == "observed"
            ]
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                with self.subTest(sample=name, index=index):
                    sample = copy.deepcopy(original)
                    sample["expected"]["criteria"][index]["evidence"][0].pop("segmentId")
                    self.assert_id_rejected(sample, index, 0)

    def test_invalid_id_stops_before_rejection_and_candidate_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for value in (None, []):
                for mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason", "invalid-candidate"):
                    with self.subTest(sample=name, value=value, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["evidence"][0]["segmentId"] = copy.deepcopy(value)
                        if mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        elif mode == "invalid-reason":
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        else:
                            sample["judgeCandidate"] = {}
                        self.assert_id_rejected(sample, index, 0)

    def test_invalid_id_stops_before_ambiguous_sources(self):
        for name in self.SAMPLE_NAMES:
            for value in (None, []):
                for mode in ("utterance", "segment"):
                    with self.subTest(sample=name, value=value, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["evidence"][0]["segmentId"] = copy.deepcopy(value)
                        answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                        if mode == "utterance":
                            answers[1]["utteranceId"] = answers[0]["utteranceId"]
                        else:
                            answers[0]["segments"][1]["segmentId"] = answers[0]["segments"][0]["segmentId"]
                        self.assert_id_rejected(sample, index, 0)

    def test_invalid_utterance_id_keeps_precedence(self):
        for name in self.SAMPLE_NAMES:
            for utterance_id in (None, []):
                for segment_id in (None, []):
                    with self.subTest(sample=name, utterance_id=utterance_id, segment_id=segment_id):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["evidence"][0].update(
                            utteranceId=copy.deepcopy(utterance_id), segmentId=copy.deepcopy(segment_id),
                        )
                        self.assert_id_rejected(sample, index, 0, field="utteranceId")

    def test_valid_ids_keep_real_source_and_scoring_checks(self):
        for name in self.SAMPLE_NAMES:
            for length in (1, 2, 3):
                with self.subTest(sample=name, length=length):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    # 沿用夹具等级，仅对照句段来源，不充当追加引用的语义评分真值。
                    evidence = self.valid_references(sample, length)
                    for reference in evidence:
                        for schema_ref in self.ITEM_SCHEMAS:
                            self.assertEqual(validator.validate_against_schema(reference, schema_ref, "evidence-segment-id"), [])
                    sample["expected"]["criteria"][index]["evidence"] = evidence
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        self.assertEqual(self.sample_errors("valid-evidence-segment-ids.json", sample), [])
                    segments.assert_called_once_with(sample)
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertEqual(len(validator.NOTES), 1)
                    self.assertEqual(sample, original)

    def test_unknown_and_malformed_strings_still_fail_source_checks(self):
        for name in self.SAMPLE_NAMES:
            for value in ("s999", " s1 ", "S1", "s0001", "s-1", " "):
                with self.subTest(sample=name, value=value):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    item = sample["expected"]["criteria"][index]
                    item["evidence"][0]["segmentId"] = value
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("unknown-evidence-segment.json", sample)
                    segments.assert_called_once_with(sample)
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertEqual(len(errors), 1, errors)
                    self.assertIn(f"指标 {item['code']} 的证据", errors[0])
                    self.assertIn("不在样例快照中", errors[0])
                    self.assertEqual(sample, original)

    def test_frozen_samples_keep_schema_source_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                if sample.get("judgeCandidate") is not None:
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + 1)
                    self.assertEqual(schema.call_args.args[1], "judge-output.schema.json")
                else:
                    schema.assert_not_called()
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedEvidenceQuoteTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    ITEM_SCHEMAS = (
        "judge-output.schema.json#/$defs/JudgeCriterion/properties/evidence/items",
        "evidence-receipt.schema.json#/$defs/EvidenceRef",
    )

    def observed_index(self, sample):
        return next(
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        )

    def valid_references(self, sample, length):
        references = []
        for turn in sample["snapshot"]["turns"]:
            answer = turn["studentAnswer"]
            for segment in answer["segments"]:
                references.append({
                    "utteranceId": answer["utteranceId"],
                    "segmentId": segment["segmentId"], "quote": segment["text"],
                })
                if len(references) == length:
                    return references
        self.fail(f"样例缺少 {length} 条结构对照引用")

    def assert_quote_rejected(self, sample, index, evidence_index, field="quote"):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-evidence-quote.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        constraint = " 1–120 码点字符串" if field == "quote" else "非空字符串"
        self.assertEqual(errors, [
            f"content: 样例 invalid-evidence-quote.json expected.criteria[{index}].evidence[{evidence_index}].{field} 在 observed 状态下必须为{constraint}，无法核验预期评分结论",
        ])
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_missing_empty_non_string_and_overlong_quotes_are_rejected(self):
        values = (
            ("missing", None), ("null", None), ("false", False), ("true", True),
            ("zero", 0), ("integer", 7), ("fraction", 1.5), ("empty-string", ""),
            ("empty-array", []), ("array", ["quote"]),
            ("empty-object", {}), ("object", {"quote": "text"}),
            ("overlong-ascii", "x" * 121), ("overlong-emoji", "😀" * 121),
        )
        for name in self.SAMPLE_NAMES:
            for label, value in values:
                with self.subTest(sample=name, value=label):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    reference = sample["expected"]["criteria"][index]["evidence"][0]
                    if label == "missing":
                        reference.pop("quote")
                    else:
                        reference["quote"] = copy.deepcopy(value)
                    for schema_ref in self.ITEM_SCHEMAS:
                        self.assertTrue(validator.validate_against_schema(reference, schema_ref, "evidence-quote"))
                    self.assert_quote_rejected(sample, index, 0)

    def test_invalid_quote_before_between_and_after_valid_references(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            index = self.observed_index(original)
            references = self.valid_references(original, 2)
            for evidence_index in (0, 1, 2):
                for value in (None, [], "x" * 121):
                    with self.subTest(sample=name, evidence_index=evidence_index, value=value):
                        sample = copy.deepcopy(original)
                        evidence = copy.deepcopy(references)
                        invalid = copy.deepcopy(references[0])
                        invalid["quote"] = copy.deepcopy(value)
                        evidence.insert(evidence_index, invalid)
                        sample["expected"]["criteria"][index]["evidence"] = evidence
                        self.assert_quote_rejected(sample, index, evidence_index)

    def test_invalid_quote_at_first_middle_and_last_observed_criterion(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]
            observed = [
                index for index, item in enumerate(original["expected"]["criteria"])
                if item["status"] == "observed"
            ]
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                with self.subTest(sample=name, index=index):
                    sample = copy.deepcopy(original)
                    sample["expected"]["criteria"][index]["evidence"][0].pop("quote")
                    self.assert_quote_rejected(sample, index, 0)

    def test_invalid_quote_stops_before_rejection_and_candidate_checks(self):
        for name in self.SAMPLE_NAMES[1:]:
            for value in (None, []):
                for mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason", "invalid-candidate"):
                    with self.subTest(sample=name, value=value, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["evidence"][0]["quote"] = copy.deepcopy(value)
                        if mode == "invalid-container":
                            sample["expected"]["rejections"] = None
                        elif mode == "missing-candidate":
                            sample.pop("judgeCandidate")
                        elif mode == "null-candidate":
                            sample["judgeCandidate"] = None
                        elif mode == "invalid-reason":
                            sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                        else:
                            sample["judgeCandidate"] = {}
                        self.assert_quote_rejected(sample, index, 0)

    def test_invalid_quote_stops_before_ambiguous_sources(self):
        for name in self.SAMPLE_NAMES:
            for value in (None, []):
                for mode in ("utterance", "segment"):
                    with self.subTest(sample=name, value=value, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_index(sample)
                        sample["expected"]["criteria"][index]["evidence"][0]["quote"] = copy.deepcopy(value)
                        answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                        if mode == "utterance":
                            answers[1]["utteranceId"] = answers[0]["utteranceId"]
                        else:
                            answers[0]["segments"][1]["segmentId"] = answers[0]["segments"][0]["segmentId"]
                        self.assert_quote_rejected(sample, index, 0)

    def test_invalid_source_field_keeps_precedence(self):
        for name in self.SAMPLE_NAMES:
            for field in ("utteranceId", "segmentId"):
                for source_value in (None, []):
                    for quote in (None, []):
                        with self.subTest(sample=name, field=field, source=source_value, quote=quote):
                            sample = copy.deepcopy(self.bundle["samples"][name])
                            index = self.observed_index(sample)
                            reference = sample["expected"]["criteria"][index]["evidence"][0]
                            reference[field] = copy.deepcopy(source_value)
                            reference["quote"] = copy.deepcopy(quote)
                            self.assert_quote_rejected(sample, index, 0, field=field)

    def long_segment_sample(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
        reference = sample["expected"]["criteria"][self.observed_index(sample)]["evidence"][0]
        answer = next(
            turn["studentAnswer"] for turn in sample["snapshot"]["turns"]
            if turn["studentAnswer"]["utteranceId"] == reference["utteranceId"]
        )
        cursor = 0
        for segment in answer["segments"]:
            if segment["segmentId"] == reference["segmentId"]:
                segment["text"] += "始" + "😀" * 120 + "终é"
            segment["startCp"] = cursor
            cursor += len(segment["text"])
            segment["endCp"] = cursor
        answer["text"] = "".join(segment["text"] for segment in answer["segments"])
        return sample

    def test_exact_matching_quotes_obey_code_point_length_boundaries(self):
        baseline = self.long_segment_sample()
        self.assertEqual(self.sample_errors("long-source-control.json", baseline), [])
        for length in (1, 120, 121):
            with self.subTest(length=length):
                sample = copy.deepcopy(baseline)
                index = self.observed_index(sample)
                reference = sample["expected"]["criteria"][index]["evidence"][0]
                reference["quote"] = "😀" * (length - 1) + "终"
                self.assertEqual(len(reference["quote"]), length)
                text = validator.sample_segments(sample)[(reference["utteranceId"], reference["segmentId"])]
                self.assertEqual(validator._count_quote_occurrences(text, reference["quote"]), 1)
                for schema_ref in self.ITEM_SCHEMAS:
                    self.assertEqual(bool(validator.validate_against_schema(reference, schema_ref, "quote-boundary")), length > 120)
                if length > 120:
                    self.assert_quote_rejected(sample, index, 0)
                    continue
                original = copy.deepcopy(sample)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors("quote-boundary.json", sample), [])
                segments.assert_called_once_with(sample)
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)

    def test_valid_quotes_keep_real_source_schema_and_scoring_checks(self):
        for name in self.SAMPLE_NAMES:
            for length in (1, 2, 3):
                with self.subTest(sample=name, length=length):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_index(sample)
                    # 沿用夹具等级，只验证短引结构与来源，不充当追加引用的语义评分真值。
                    references = self.valid_references(sample, length)
                    for reference in references:
                        for schema_ref in self.ITEM_SCHEMAS:
                            self.assertEqual(validator.validate_against_schema(reference, schema_ref, "valid-quote"), [])
                    sample["expected"]["criteria"][index]["evidence"] = references
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        self.assertEqual(self.sample_errors("valid-evidence-quotes.json", sample), [])
                    segments.assert_called_once_with(sample)
                    self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertEqual(len(validator.NOTES), 1)
                    self.assertEqual(sample, original)

    def test_shape_valid_quotes_are_not_trimmed_normalized_or_fuzzy_matched(self):
        baseline = self.long_segment_sample()
        for quote in (" 终", "终 ", "é"):
            with self.subTest(quote=quote):
                sample = copy.deepcopy(baseline)
                index = self.observed_index(sample)
                sample["expected"]["criteria"][index]["evidence"][0]["quote"] = quote
                original = copy.deepcopy(sample)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    errors = self.sample_errors("nonmatching-quote.json", sample)
                segments.assert_called_once_with(sample)
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("短引不在句段", errors[0])
                self.assertEqual(sample, original)

    def test_frozen_samples_keep_schema_source_and_scoring_checks(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                sample = copy.deepcopy(original)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    self.assertEqual(self.sample_errors(name, sample), [])
                segments.assert_called_once_with(sample)
                self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)


class ExpectedCriterionIdentityTests(ContentValidatorTestCase):
    def assert_duplicate_rejected(self, sample, code):
        with patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score:
            errors = self.sample_errors("duplicate-expected.json", sample)
        score.assert_not_called()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"expected.criteria 指标 {code} 重复，无法唯一确定预期评分结论", errors[0])
        self.assertEqual(validator.NOTES, [])

    def test_identical_duplicates_are_rejected_for_each_bound_criterion(self):
        for criterion in self.bundle["samples"]["c01-good.json"]["expected"]["criteria"]:
            with self.subTest(code=criterion["code"]):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                sample["expected"]["criteria"].append(copy.deepcopy(criterion))
                self.assert_duplicate_rejected(sample, criterion["code"])

    def test_conflicting_levels_are_rejected_in_either_order(self):
        for duplicate_first in (True, False):
            with self.subTest(duplicate_first=duplicate_first):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                criteria = sample["expected"]["criteria"]
                duplicate = copy.deepcopy(criteria[0])
                duplicate["level"] = 1
                criteria.insert(0 if duplicate_first else len(criteria), duplicate)
                self.assert_duplicate_rejected(sample, "D1.1")

    def test_conflicting_statuses_are_rejected_in_either_order(self):
        for duplicate_first in (True, False):
            with self.subTest(duplicate_first=duplicate_first):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                criteria = sample["expected"]["criteria"]
                duplicate = {
                    "code": "D1.1", "status": "not_observed", "notObservedReason": "no_valid_evidence",
                }
                criteria.insert(0 if duplicate_first else len(criteria), duplicate)
                self.assert_duplicate_rejected(sample, "D1.1")

    def test_declared_candidate_rejection_cannot_hide_duplicate_expectations(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"])
        sample["expected"]["criteria"].append(copy.deepcopy(sample["expected"]["criteria"][0]))
        self.assertEqual(validator.validate_against_schema(
            sample["judgeCandidate"], "judge-output.schema.json", "duplicate-expected.json",
        ), [])
        with patch.object(
            validator, "validate_against_schema", wraps=validator.validate_against_schema,
        ) as check_schema:
            self.assert_duplicate_rejected(sample, "D1.1")
        check_schema.assert_not_called()

    def test_unique_criterion_allows_evidence_from_distinct_answers(self):
        for with_candidate in (False, True):
            with self.subTest(with_candidate=with_candidate):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                criterion = sample["expected"]["criteria"][0]
                answer = sample["snapshot"]["turns"][1]["studentAnswer"]
                segment = answer["segments"][1]
                criterion["evidence"].append({
                    "utteranceId": answer["utteranceId"],
                    "segmentId": segment["segmentId"], "quote": segment["text"],
                })
                if with_candidate:
                    candidate = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"]["judgeCandidate"])
                    candidate["snapshotId"] = sample["snapshot"]["snapshotId"]
                    candidate["issuedCriteria"] = ["D1.1"]
                    # 只检查多来源证据结构；等级沿用夹具，不是专家语义评分真值。
                    candidate["criteria"] = [{
                        **copy.deepcopy(criterion),
                        "finding": "工程结构对照：首轮与追问各保留一条原话。",
                        "action": "分别核对每轮作答的证据来源。",
                        "example": "不把追问原话追溯为首轮表现。",
                    }]
                    sample["judgeCandidate"] = candidate
                    self.assertEqual(validator.validate_against_schema(
                        candidate, "judge-output.schema.json", "multi-answer-evidence.json",
                    ), [])
                self.assertEqual(self.sample_errors("multi-answer-evidence.json", sample), [])
                self.assertEqual(len(criterion["evidence"]), 2)
                self.assertEqual(
                    {evidence["utteranceId"] for evidence in criterion["evidence"]},
                    {"answer-01", "answer-02"},
                )
                self.assertEqual(len(validator.NOTES), 1)


class ExpectedRejectionContainerTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    FALSEY_VALUES = (None, False, 0, "", {})
    NONITERABLE_VALUES = (True, 7, 1.5)
    ITERABLE_VALUES = (
        "D1.1",
        {"code": "D1.1", "reason": "quote_not_in_segment"},
        {"D1.1": {"reason": "quote_not_in_segment"}},
    )
    NON_ARRAYS = FALSEY_VALUES + NONITERABLE_VALUES + ITERABLE_VALUES

    def assert_container_rejected(self, sample):
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-rejection-container.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            "content: 样例 invalid-rejection-container.json expected.rejections 必须为数组，无法核验拒收声明",
        ])
        self.assertEqual(validator.NOTES, [])

    def test_falsey_non_arrays_are_not_treated_as_empty_declarations(self):
        for name in self.SAMPLE_NAMES:
            for value in self.FALSEY_VALUES:
                with self.subTest(sample=name, rejections=value):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"] = copy.deepcopy(value)
                    self.assert_container_rejected(sample)

    def test_noniterable_scalars_are_rejected_without_type_errors(self):
        for name in self.SAMPLE_NAMES:
            for value in self.NONITERABLE_VALUES:
                with self.subTest(sample=name, rejections=value):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"] = value
                    self.assert_container_rejected(sample)

    def test_strings_and_objects_are_not_iterated_or_wrapped(self):
        for name in self.SAMPLE_NAMES:
            for value in self.ITERABLE_VALUES:
                with self.subTest(sample=name, rejections=value):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"] = copy.deepcopy(value)
                    self.assert_container_rejected(sample)

    def test_invalid_container_is_rejected_without_candidate(self):
        for name in self.SAMPLE_NAMES[1:]:
            for value in self.NON_ARRAYS:
                for candidate_mode in ("missing", "null"):
                    with self.subTest(sample=name, rejections=value, candidate=candidate_mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["rejections"] = copy.deepcopy(value)
                        if candidate_mode == "missing":
                            sample.pop("judgeCandidate")
                        else:
                            sample["judgeCandidate"] = None
                        self.assert_container_rejected(sample)

    def test_invalid_container_stops_before_ambiguous_evidence_source(self):
        for name in self.SAMPLE_NAMES[1:]:
            for value in self.NON_ARRAYS:
                with self.subTest(sample=name, rejections=value):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"] = copy.deepcopy(value)
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    answers[1]["utteranceId"] = answers[0]["utteranceId"]
                    self.assert_container_rejected(sample)

    def test_missing_or_empty_arrays_keep_optional_candidate_and_full_checks(self):
        for name, original in self.bundle["samples"].items():
            if original.get("judgeCandidate") is not None:
                continue
            for rejection_mode in ("missing", "empty"):
                for candidate_mode in ("missing", "null"):
                    with self.subTest(sample=name, rejections=rejection_mode, candidate=candidate_mode):
                        sample = copy.deepcopy(original)
                        if rejection_mode == "missing":
                            sample["expected"].pop("rejections")
                        else:
                            sample["expected"]["rejections"] = []
                        if candidate_mode == "missing":
                            sample.pop("judgeCandidate", None)
                        else:
                            sample["judgeCandidate"] = None
                        with (
                            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                        ):
                            self.assertEqual(self.sample_errors("optional-rejection-container.json", sample), [])
                        segments.assert_called_once_with(sample)
                        schema.assert_not_called()
                        self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                        self.assertEqual(len(validator.NOTES), 1)


class ExpectedRejectionObjectTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-misquote.json", "c01-duplicate-quote.json")
    NON_OBJECTS = (None, [], "D1.1", False, 7)

    def assert_non_object_rejected(self, sample, index=0):
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-rejection-object.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-rejection-object.json expected.rejections[{index}] 必须为对象，无法核验拒收声明",
        ])
        self.assertEqual(validator.NOTES, [])

    def test_null_rejection_is_rejected(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                sample["expected"]["rejections"] = [None]
                self.assert_non_object_rejected(sample)

    def test_array_rejections_are_rejected(self):
        values = ([], ["D1.1"], [{"code": "D1.1", "reason": "quote_not_in_segment"}])
        for name in self.SAMPLE_NAMES:
            for item in values:
                with self.subTest(sample=name, declaration=item):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"] = [copy.deepcopy(item)]
                    self.assert_non_object_rejected(sample)

    def test_scalar_rejections_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            for item in ("", "D1.1", False, True, 0, 7, 1.5):
                with self.subTest(sample=name, declaration=item):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"] = [item]
                    self.assert_non_object_rejected(sample)

    def test_non_object_rejection_is_rejected_in_either_position(self):
        for name in self.SAMPLE_NAMES:
            for item in self.NON_OBJECTS:
                for index in (0, 1):
                    with self.subTest(sample=name, declaration=item, index=index):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["rejections"].insert(index, copy.deepcopy(item))
                        self.assert_non_object_rejected(sample, index)

    def test_non_object_rejection_is_rejected_without_candidate(self):
        for name in self.SAMPLE_NAMES:
            for item in self.NON_OBJECTS:
                for candidate_mode in ("missing", "null"):
                    with self.subTest(sample=name, declaration=item, candidate=candidate_mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["rejections"] = [copy.deepcopy(item)]
                        if candidate_mode == "missing":
                            sample.pop("judgeCandidate")
                        else:
                            sample["judgeCandidate"] = None
                        self.assert_non_object_rejected(sample)


class ExpectedRejectionCodeTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-misquote.json", "c01-duplicate-quote.json")
    INVALID_CODES = (None, "", [], {}, False, 7)

    def assert_code_rejected(self, sample, index=0):
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-rejection-code.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(errors, [
            f"content: 样例 invalid-rejection-code.json expected.rejections[{index}].code 必须为非空字符串，无法核验拒收声明",
        ])
        self.assertEqual(validator.NOTES, [])

    def test_missing_code_is_rejected(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                sample["expected"]["rejections"][0].pop("code")
                self.assert_code_rejected(sample)

    def test_empty_code_is_rejected(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                sample["expected"]["rejections"][0]["code"] = ""
                self.assert_code_rejected(sample)

    def test_null_and_non_string_scalar_codes_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            for code in (None, False, True, 0, 7, 1.5):
                with self.subTest(sample=name, code=code):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"][0]["code"] = code
                    self.assert_code_rejected(sample)

    def test_array_and_object_codes_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            for code in ([], ["D1.1"], {}, {"code": "D1.1"}):
                with self.subTest(sample=name, code=code):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"][0]["code"] = copy.deepcopy(code)
                    self.assert_code_rejected(sample)

    def test_invalid_code_is_rejected_in_either_position(self):
        for name in self.SAMPLE_NAMES:
            for code in self.INVALID_CODES:
                for index in (0, 1):
                    with self.subTest(sample=name, code=code, index=index):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        declaration = copy.deepcopy(sample["expected"]["rejections"][0])
                        declaration["code"] = copy.deepcopy(code)
                        sample["expected"]["rejections"].insert(index, declaration)
                        self.assert_code_rejected(sample, index)

    def test_invalid_code_is_rejected_without_candidate(self):
        for name in self.SAMPLE_NAMES:
            for code in self.INVALID_CODES:
                for candidate_mode in ("missing", "null"):
                    with self.subTest(sample=name, code=code, candidate=candidate_mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        sample["expected"]["rejections"][0]["code"] = copy.deepcopy(code)
                        if candidate_mode == "missing":
                            sample.pop("judgeCandidate")
                        else:
                            sample["judgeCandidate"] = None
                        self.assert_code_rejected(sample)

    def test_invalid_code_stops_before_reason_validation(self):
        for name in self.SAMPLE_NAMES:
            for code in self.INVALID_CODES:
                with self.subTest(sample=name, code=code):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"][0].update(
                        code=copy.deepcopy(code), reason="unknown_reason",
                    )
                    self.assert_code_rejected(sample)

    def test_nonempty_strings_pass_only_the_shape_gate(self):
        stop = "工程对照：code 形状门已通过，尚未检查指标引用或拒收语义"
        for name in self.SAMPLE_NAMES:
            for code in ("D1.1", "D2.2", "unknown-code", " ", "D1.1 ", "X" * 17):
                with self.subTest(sample=name, code=code):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    rejection = sample["expected"]["rejections"][0]
                    rejection["code"] = code
                    # 主动停止，不将非空字符串形状合格当作未知指标可引用。
                    with (
                        patch.object(validator, "sample_segments", side_effect=ValueError(stop)) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("rejection-code-shape.json", sample)
                    schema.assert_called_once_with(
                        rejection["reason"], "../enums.json#/$defs/JudgeRejectionReason",
                        f"content: 样例 rejection-code-shape.json:expected.rejections[{code}].reason",
                    )
                    segments.assert_called_once_with(sample)
                    score.assert_not_called()
                    self.assertEqual(errors, [f"content: 样例 rejection-code-shape.json {stop}"])
                    self.assertEqual(validator.NOTES, [])


class ExpectedRejectionIdentityTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-misquote.json", "c01-duplicate-quote.json")

    def assert_duplicate_rejected(self, sample, code):
        candidate = sample.get("judgeCandidate")
        if candidate is not None:
            self.assertEqual(validator.validate_against_schema(
                candidate, "judge-output.schema.json", "duplicate-rejections.json",
            ), [])
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("duplicate-rejections.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"expected.rejections 指标 {code} 重复，无法唯一确定预期拒收声明", errors[0])
        self.assertEqual(validator.NOTES, [])

    def test_identical_rejection_duplicates_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                rejection = sample["expected"]["rejections"][0]
                sample["expected"]["rejections"].append(copy.deepcopy(rejection))
                self.assert_duplicate_rejected(sample, rejection["code"])

    def test_conflicting_rejection_reasons_are_rejected_in_either_order(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]["expected"]["rejections"][0]
            for reason in EvidenceRejectionReasonTests.REASONS:
                if reason == original["reason"]:
                    continue
                for duplicate_first in (True, False):
                    with self.subTest(sample=name, reason=reason, duplicate_first=duplicate_first):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        duplicate = {**copy.deepcopy(original), "reason": reason}
                        sample["expected"]["rejections"].insert(0 if duplicate_first else 1, duplicate)
                        self.assert_duplicate_rejected(sample, original["code"])

    def test_duplicate_rejections_without_candidate_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            original = self.bundle["samples"][name]["expected"]["rejections"][0]
            conflict = {**copy.deepcopy(original), "reason": "evidence_not_in_snapshot"}
            for declarations in (
                [original, original], [original, conflict], [conflict, original],
            ):
                with self.subTest(sample=name, reasons=[item["reason"] for item in declarations]):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample.pop("judgeCandidate")
                    sample["expected"]["rejections"] = copy.deepcopy(declarations)
                    self.assert_duplicate_rejected(sample, original["code"])

    def distinct_rejections_sample(self, reason):
        sample = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"])
        candidate = sample["judgeCandidate"]
        second = copy.deepcopy(candidate["criteria"][0])
        second["code"] = "D1.2"
        if reason == "evidence_not_in_snapshot":
            second["evidence"][0]["utteranceId"] = "answer-99"
        candidate["criteria"][1] = second
        sample["expected"]["rejections"].append({
            "code": "D1.2", "reason": reason,
            "detail": "工程结构对照：第二个指标按自己的证据缺陷声明拒收，不改冻结分数。",
        })
        return sample

    def test_distinct_codes_allow_same_or_different_rejection_reasons(self):
        for reason in ("quote_not_in_segment", "evidence_not_in_snapshot"):
            for reverse in (True, False):
                with self.subTest(reason=reason, reverse=reverse):
                    sample = self.distinct_rejections_sample(reason)
                    if reverse:
                        sample["expected"]["rejections"].reverse()
                    self.assertEqual(validator.validate_against_schema(
                        sample["judgeCandidate"], "judge-output.schema.json", "distinct-rejections.json",
                    ), [])
                    self.assertEqual(self.sample_errors("distinct-rejections.json", sample), [])
                    self.assertEqual(len(validator.NOTES), 1)

    def test_distinct_rejection_does_not_waive_another_candidates_evidence(self):
        sample = self.distinct_rejections_sample("evidence_not_in_snapshot")
        sample["expected"]["rejections"].pop(0)
        self.assertEqual(validator.validate_against_schema(
            sample["judgeCandidate"], "judge-output.schema.json", "unlisted-rejection.json",
        ), [])
        errors = self.sample_errors("unlisted-rejection.json", sample)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("judgeCandidate 中 D1.1 的短引在句段内不唯一", errors[0])


class ExpectedRejectionCandidateTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-misquote.json", "c01-duplicate-quote.json")

    def assert_missing_candidate_rejected(self, sample):
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("missing-rejection-candidate.json", sample)
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("expected.rejections 声明拒收但缺少 judgeCandidate，无法核验拒收原因", errors[0])
        self.assertEqual(validator.NOTES, [])

    def test_rejections_require_candidate_field(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                sample.pop("judgeCandidate")
                self.assert_missing_candidate_rejected(sample)

    def test_rejections_reject_null_candidate(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                sample["judgeCandidate"] = None
                self.assert_missing_candidate_rejected(sample)

    def test_missing_snapshot_rejection_also_requires_candidate(self):
        for candidate_mode in ("missing", "null"):
            with self.subTest(candidate=candidate_mode):
                sample = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"])
                candidate = sample["judgeCandidate"]
                candidate["criteria"][0]["evidence"][0]["utteranceId"] = "answer-99"
                sample["expected"]["rejections"][0]["reason"] = "evidence_not_in_snapshot"
                self.assertEqual(validator.validate_against_schema(
                    candidate, "judge-output.schema.json", "missing-rejection-candidate.json",
                ), [])
                self.assertEqual(self.sample_errors("missing-rejection-candidate.json", sample), [])
                if candidate_mode == "missing":
                    sample.pop("judgeCandidate")
                else:
                    sample["judgeCandidate"] = None
                self.assert_missing_candidate_rejected(sample)

    def test_samples_without_rejections_keep_optional_candidate(self):
        for name, original in self.bundle["samples"].items():
            if original.get("judgeCandidate") is not None:
                continue
            for candidate_mode in ("missing", "null"):
                for rejection_mode in ("missing", "empty"):
                    with self.subTest(sample=name, candidate=candidate_mode, rejections=rejection_mode):
                        sample = copy.deepcopy(original)
                        if candidate_mode == "missing":
                            sample.pop("judgeCandidate", None)
                        else:
                            sample["judgeCandidate"] = None
                        if rejection_mode == "missing":
                            sample["expected"].pop("rejections", None)
                        else:
                            sample["expected"]["rejections"] = []
                        self.assertEqual(self.sample_errors("optional-candidate.json", sample), [])
                        self.assertEqual(len(validator.NOTES), 1)

    def test_frozen_candidates_still_validate_rejections(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                with patch.object(
                    validator, "validate_against_schema", wraps=validator.validate_against_schema,
                ) as schema:
                    self.assertEqual(self.sample_errors(name, sample), [])
                rejection = sample["expected"]["rejections"][0]
                self.assertEqual(schema.call_count, 2)
                self.assertEqual(schema.call_args_list[0].args, (
                    rejection["reason"], "../enums.json#/$defs/JudgeRejectionReason",
                    f"content: 样例 {name}:expected.rejections[{rejection['code']}].reason",
                ))
                self.assertEqual(schema.call_args_list[1].args, (
                    sample["judgeCandidate"], "judge-output.schema.json", f"content: 样例 {name}:judgeCandidate",
                ))
                self.assertEqual(len(validator.NOTES), 1)


class ExpectedRejectionReasonValueTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-misquote.json", "c01-duplicate-quote.json")
    REASON_SCHEMA = "../enums.json#/$defs/JudgeRejectionReason"

    def assert_reason_rejected(self, sample):
        code = sample["expected"]["rejections"][0]["code"]
        reason = sample["expected"]["rejections"][0].get("reason")
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-rejection-reason.json", sample)
        segments.assert_not_called()
        score.assert_not_called()
        schema.assert_called_once_with(
            reason, self.REASON_SCHEMA,
            f"content: 样例 invalid-rejection-reason.json:expected.rejections[{code}].reason",
        )
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(
            f"expected.rejections 指标 {code} 的 reason 必须为 JudgeRejectionReason 枚举字符串",
            errors[0],
        )
        self.assertEqual(validator.NOTES, [])

    def test_missing_reason_is_rejected(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                sample["expected"]["rejections"][0].pop("reason")
                self.assert_reason_rejected(sample)

    def test_null_and_non_string_reasons_are_rejected(self):
        values = (None, False, True, 0, 7, 1.5, [], ["quote_not_unique"], {}, {"reason": "quote_not_unique"})
        for name in self.SAMPLE_NAMES:
            for reason in values:
                with self.subTest(sample=name, reason=reason):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"][0]["reason"] = reason
                    self.assert_reason_rejected(sample)

    def test_empty_unknown_and_non_exact_reason_strings_are_rejected(self):
        reasons = ("", "unknown_reason", "quote_not_in_segement", "QUOTE_NOT_UNIQUE", "quote_not_unique ")
        for name in self.SAMPLE_NAMES:
            for reason in reasons:
                with self.subTest(sample=name, reason=reason):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    sample["expected"]["rejections"][0]["reason"] = reason
                    self.assert_reason_rejected(sample)

    def test_all_contract_reasons_pass_only_the_value_gate(self):
        reasons = validator._load_json_strict(
            validator.REPO / "contracts" / "enums.json",
        )["$defs"]["JudgeRejectionReason"]["enum"]
        stop = "工程对照：枚举门已通过，尚未检查拒收语义"
        for reason in reasons:
            with self.subTest(reason=reason):
                sample = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"])
                sample["expected"]["rejections"][0]["reason"] = reason
                # 在证据索引处主动停止，不将枚举合法当作拒收语义成立。
                with (
                    patch.object(validator, "sample_segments", side_effect=ValueError(stop)) as segments,
                    patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    errors = self.sample_errors("contract-rejection-reason.json", sample)
                schema.assert_called_once_with(
                    reason, self.REASON_SCHEMA,
                    "content: 样例 contract-rejection-reason.json:expected.rejections[D1.1].reason",
                )
                segments.assert_called_once_with(sample)
                score.assert_not_called()
                self.assertEqual(errors, [f"content: 样例 contract-rejection-reason.json {stop}"])
                self.assertEqual(validator.NOTES, [])

    def test_duplicate_declarations_still_precede_reason_validation(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                rejection = sample["expected"]["rejections"][0]
                rejection["reason"] = "unknown_reason"
                sample["expected"]["rejections"].append(copy.deepcopy(rejection))
                with patch.object(
                    validator, "validate_against_schema", wraps=validator.validate_against_schema,
                ) as schema:
                    errors = self.sample_errors("duplicate-invalid-reasons.json", sample)
                schema.assert_not_called()
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("重复，无法唯一确定预期拒收声明", errors[0])
                self.assertEqual(validator.NOTES, [])

    def test_missing_candidate_still_precedes_reason_validation(self):
        for candidate_mode in ("missing", "null"):
            with self.subTest(candidate=candidate_mode):
                sample = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"])
                sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                if candidate_mode == "missing":
                    sample.pop("judgeCandidate")
                else:
                    sample["judgeCandidate"] = None
                with patch.object(
                    validator, "validate_against_schema", wraps=validator.validate_against_schema,
                ) as schema:
                    errors = self.sample_errors("missing-candidate-invalid-reason.json", sample)
                schema.assert_not_called()
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("声明拒收但缺少 judgeCandidate", errors[0])
                self.assertEqual(validator.NOTES, [])


class EvidenceRejectionReasonTests(ContentValidatorTestCase):
    REASONS = (
        "evidence_not_in_snapshot",
        "quote_not_in_segment",
        "quote_not_unique",
    )

    def check_reasons(self, sample_name, evidence_patch, valid_reason):
        for reason in self.REASONS:
            with self.subTest(reason=reason):
                sample = copy.deepcopy(self.bundle["samples"][sample_name])
                rejection = sample["expected"]["rejections"][0]
                rejection["reason"] = reason
                code = rejection["code"]
                criterion = next(
                    item for item in sample["judgeCandidate"]["criteria"]
                    if item["code"] == code
                )
                criterion["evidence"][0].update(evidence_patch)
                schema_errors = validator.validate_against_schema(
                    sample["judgeCandidate"], "judge-output.schema.json", sample_name
                )
                self.assertEqual(schema_errors, [])

                errors = self.sample_errors(sample_name, sample)
                if reason == valid_reason:
                    self.assertEqual(errors, [])
                else:
                    self.assertEqual(len(errors), 1, errors)
                    self.assertIn(f"声明 {code} 因 {reason} 拒收", errors[0])

    def test_missing_utterance(self):
        self.check_reasons(
            "c01-misquote.json",
            {"utteranceId": "answer-99"},
            "evidence_not_in_snapshot",
        )

    def test_missing_segment(self):
        self.check_reasons(
            "c01-misquote.json",
            {"segmentId": "s999"},
            "evidence_not_in_snapshot",
        )

    def test_quote_absent_from_existing_segment(self):
        self.check_reasons("c01-misquote.json", {}, "quote_not_in_segment")

    def test_quote_repeated_in_existing_segment(self):
        self.check_reasons("c01-duplicate-quote.json", {}, "quote_not_unique")

    def test_unique_valid_quote_cannot_be_rejected_for_location(self):
        self.check_reasons(
            "c01-misquote.json",
            {"quote": "我先跟您说清楚影响"},
            None,
        )


class QuoteOccurrenceTests(unittest.TestCase):
    def test_counts_include_overlaps_and_unicode_code_points(self):
        for text, quote, expected in (
            ("", "", 0),
            ("事实", "", 0),
            ("", "事实", 0),
            ("事实", "缺失", 0),
            ("事实", "事实", 1),
            ("事实事实", "事实", 2),
            ("哈哈哈", "哈哈", 2),
            ("😀😀😀", "😀😀", 2),
            ("abababa", "ababa", 2),
            ("aaaaa", "aaa", 3),
            ("哈哈哈", "哈哈哈", 1),
        ):
            with self.subTest(text=text, quote=quote):
                self.assertEqual(validator._count_quote_occurrences(text, quote), expected)


class OverlappingQuoteTests(ContentValidatorTestCase):
    @staticmethod
    def replace_segment(answer, segment_id, text):
        cursor = 0
        for segment in answer["segments"]:
            if segment["segmentId"] == segment_id:
                segment["text"] = text
            segment["startCp"] = cursor
            cursor += len(segment["text"])
            segment["endCp"] = cursor
        answer["text"] = "".join(segment["text"] for segment in answer["segments"])

    def overlapping_candidate(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-duplicate-quote.json"])
        answer = sample["snapshot"]["turns"][0]["studentAnswer"]
        self.replace_segment(answer, "s2", "反复核对，反复核对，反复核对。")
        criterion = next(
            item for item in sample["judgeCandidate"]["criteria"]
            if item["code"] == "D2.2"
        )
        criterion["evidence"][0]["quote"] = "反复核对，反复核对"
        return sample, criterion

    def test_overlapping_expected_evidence_is_not_unique(self):
        for text, quote in (
            ("哈哈哈。", "哈哈"),
            ("😀😀😀。", "😀😀"),
            ("abababa。", "ababa"),
            ("aaaaa。", "aaa"),
        ):
            with self.subTest(text=text, quote=quote):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                answer = sample["snapshot"]["turns"][0]["studentAnswer"]
                self.replace_segment(answer, "s1", text)
                evidence = sample["expected"]["criteria"][0]["evidence"][0]
                evidence.update({"segmentId": "s1", "quote": quote})
                errors = self.sample_errors("overlapping-expected.json", sample)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("指标 D1.1 的短引在句段 s1 中出现", errors[0])
                self.assertIn("不唯一", errors[0])

    def test_overlapping_candidate_without_rejection_is_not_unique(self):
        sample, _ = self.overlapping_candidate()
        sample["expected"]["rejections"] = []
        errors = self.sample_errors("overlapping-candidate.json", sample)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("judgeCandidate 中 D2.2 的短引在句段内不唯一", errors[0])

    def test_overlapping_candidate_allows_not_unique_rejection(self):
        sample, _ = self.overlapping_candidate()
        self.assertEqual(self.sample_errors("overlapping-rejected.json", sample), [])

    def test_overlapping_candidate_rejects_other_location_reasons(self):
        for reason in ("evidence_not_in_snapshot", "quote_not_in_segment"):
            with self.subTest(reason=reason):
                sample, _ = self.overlapping_candidate()
                sample["expected"]["rejections"][0]["reason"] = reason
                errors = self.sample_errors("overlapping-wrong-reason.json", sample)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"声明 D2.2 因 {reason} 拒收", errors[0])

    def test_repeated_components_can_still_form_a_unique_quote(self):
        sample, criterion = self.overlapping_candidate()
        criterion["evidence"][0]["quote"] = "反复核对，反复核对，反复核对"
        sample["expected"]["rejections"] = []
        self.assertEqual(self.sample_errors("unique-candidate.json", sample), [])


class AdvanceConditionReferenceTests(ContentValidatorTestCase):
    def pack_errors(self, bundle):
        validator.ERRORS.clear()
        validator.NOTES.clear()
        validator.check_schemas(bundle)
        self.assertEqual(validator.ERRORS, [], "变异应保持 Schema 合法")
        validator.check_pack(bundle)
        return list(validator.ERRORS)

    def test_unknown_probe_is_rejected(self):
        bundle = copy.deepcopy(self.bundle)
        condition = bundle["parts"]["scenario"]["phases"][0]["advance"]["conditions"][1]
        condition["value"] = "probe.ghost"
        errors = self.pack_errors(bundle)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("probe_answered 引用了不存在的追问键 probe.ghost", errors[0])

    def test_probe_in_another_phase_is_rejected(self):
        for key in ("probe.impact.scope", "probe.options.compare", "fallback.options.compare"):
            with self.subTest(probe_key=key):
                bundle = copy.deepcopy(self.bundle)
                condition = bundle["parts"]["scenario"]["phases"][1]["advance"]["conditions"][1]
                condition.update(kind="probe_answered", value=key)
                errors = self.pack_errors(bundle)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(f"追问键 {key} 不属于当前阶段 deadline_probe", errors[0])

    def test_current_phase_main_and_fallback_probes_are_allowed(self):
        for key in ("probe.options.compare", "fallback.options.compare"):
            with self.subTest(probe_key=key):
                bundle = copy.deepcopy(self.bundle)
                condition = bundle["parts"]["scenario"]["phases"][2]["advance"]["conditions"][1]
                condition["value"] = key
                self.assertEqual(self.pack_errors(bundle), [])

    def test_unknown_fact_is_rejected(self):
        bundle = copy.deepcopy(self.bundle)
        condition = bundle["parts"]["scenario"]["phases"][1]["advance"]["conditions"][1]
        condition["value"] = "fact.ghost"
        errors = self.pack_errors(bundle)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("fact_disclosed 引用了未登记的事实 fact.ghost", errors[0])

    def test_fact_before_visible_phase_is_rejected(self):
        bundle = copy.deepcopy(self.bundle)
        condition = bundle["parts"]["scenario"]["phases"][0]["advance"]["conditions"][1]
        condition.update(kind="fact_disclosed", value="fact.core-trial-friday")
        errors = self.pack_errors(bundle)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("事实 fact.core-trial-friday 在当前阶段 impact_ack 尚不可披露", errors[0])

    def test_current_and_previously_visible_facts_are_allowed(self):
        for fact_id in ("fact.core-trial-friday", "fact.delay-two-days"):
            with self.subTest(fact_id=fact_id):
                bundle = copy.deepcopy(self.bundle)
                condition = bundle["parts"]["scenario"]["phases"][1]["advance"]["conditions"][1]
                condition["value"] = fact_id
                self.assertEqual(self.pack_errors(bundle), [])


class ContentTargetSelectionTests(ContentValidatorTestCase):
    SECOND_RELEASE_ID = "0f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f1"
    GOLDEN_TARGET_ERROR = "content: 必须有且仅有一个发布包与 contracts golden 的 releaseId 对应"
    NEGATIVE_TARGET_ERROR = "content: 负例 packStableKey 必须唯一对应一个可用发布包"

    def setUp(self):
        workspace = tempfile.TemporaryDirectory(prefix=".test-targets-", dir=validator.ROOT)
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.cases = validator._load_json_strict(validator.NEGATIVE_PATH)

    def write_bundle(self, directory, *, stable_key=None, release_id=None):
        """只在 content/ 内的临时目录复制测试包，不登记为正式内容。"""
        bundle = copy.deepcopy(self.bundle)
        manifest = bundle["manifest"]
        if stable_key is not None:
            manifest.update(stableKey=stable_key, scenarioStableKey=stable_key)
            bundle["parts"]["scenario"]["stableKey"] = stable_key
            bundle["parts"]["rubric"].update(
                stableKey=f"{stable_key}-rubric", appliesToScenarioStableKeys=[stable_key],
            )
            bundle["parts"]["prompt"]["promptId"] = f"{stable_key}-prompts"
            keys = {
                "scenario": stable_key, "rubric": f"{stable_key}-rubric",
                "prompt": f"{stable_key}-prompts", "scorerPolicy": f"{stable_key}-scorer-policy",
            }
            for reference in manifest["contentRefs"]:
                if reference["kind"] in keys:
                    reference["stableKey"] = keys[reference["kind"]]
        if release_id is not None:
            manifest["releaseId"] = release_id
        for sample in bundle["samples"].values():
            sample.update(
                scenarioStableKey=manifest["stableKey"], releaseId=manifest["releaseId"],
            )
            if sample.get("judgeCandidate"):
                sample["judgeCandidate"]["scenarioStableKey"] = manifest["stableKey"]
        manifest["parts"] = {kind: f"{kind}.json" for kind in bundle["parts"]}
        manifest["digest"] = validator.pd.digest_of(validator.assemble(bundle))
        documents = {"release.json": manifest}
        documents.update({manifest["parts"][kind]: doc for kind, doc in bundle["parts"].items()})
        documents.update({f"samples/{name}": doc for name, doc in bundle["samples"].items()})
        for filename, document in documents.items():
            path = self.root / directory / filename
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")
        return {"stableKey": manifest["stableKey"], "path": f"{directory}/release.json"}

    def run_cli(self, entries, *flags, cases=None):
        validator.ERRORS.clear()
        validator.NOTES.clear()
        catalog = {
            "packs": entries,
            "expectedRoleCounts": {"customer-liaison": len({entry["stableKey"] for entry in entries})},
            "expectedTotalTasks": len(entries),
        }
        catalog_path = self.root / "catalog.json"
        negative_path = self.root / "cases.json"
        catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        negative_path.write_text(json.dumps(self.cases if cases is None else cases), encoding="utf-8")
        output = io.StringIO()
        with patch.multiple(
            validator, ROOT=self.root, CATALOG_PATH=catalog_path, NEGATIVE_PATH=negative_path,
        ), redirect_stdout(output):
            result = validator.main(["validate_content.py", *flags])
        return result

    def test_golden_requires_unique_release_id(self):
        for matches in (0, 2):
            with self.subTest(matches=matches):
                first = self.write_bundle(
                    f"golden-{matches}-first",
                    release_id=self.SECOND_RELEASE_ID if matches == 0 else None,
                )
                second = self.write_bundle(
                    f"golden-{matches}-second", stable_key="synthetic-target",
                    release_id=self.SECOND_RELEASE_ID if matches == 0 else None,
                )
                with patch.object(validator, "check_against_golden", wraps=validator.check_against_golden) as check:
                    result = self.run_cli([first, second], "--check-fixture")
                self.assertEqual(result, 1)
                self.assertEqual(validator.ERRORS, [self.GOLDEN_TARGET_ERROR])
                check.assert_not_called()

    def test_golden_checks_selected_content_not_only_release_id(self):
        entry = self.write_bundle("golden-content")
        golden = validator.assemble(self.bundle)
        golden["notice"] += "（仅用于本地漂移回归）"
        golden_path = self.root / "golden.json"
        golden_path.write_text(json.dumps(golden), encoding="utf-8")
        with patch.object(validator, "GOLDEN_PACK", golden_path):
            result = self.run_cli([entry], "--check-fixture")
        self.assertEqual(result, 1)
        self.assertEqual(
            validator.ERRORS,
            ["content: 组装发布包与 contracts golden 不一致，差异字段 ['notice']"],
        )

    def test_negative_requires_nonempty_known_stable_key(self):
        entry = self.write_bundle("negative-selector")
        for selector in ("missing", None, "", "unknown-target"):
            with self.subTest(selector=selector):
                cases = copy.deepcopy(self.cases)
                if selector == "missing":
                    cases.pop("packStableKey")
                else:
                    cases["packStableKey"] = selector
                with patch.object(validator, "run_negative_tests", wraps=validator.run_negative_tests) as run:
                    result = self.run_cli([entry], "--negative", cases=cases)
                self.assertEqual(result, 1)
                self.assertEqual(validator.ERRORS, [self.NEGATIVE_TARGET_ERROR])
                run.assert_not_called()

    def test_negative_rejects_ambiguous_stable_key(self):
        entries = [
            self.write_bundle("duplicate-first"),
            self.write_bundle("duplicate-second", release_id=self.SECOND_RELEASE_ID),
        ]
        with patch.object(validator, "run_negative_tests", wraps=validator.run_negative_tests) as run:
            result = self.run_cli(entries, "--negative")
        self.assertEqual(result, 1)
        self.assertEqual(validator.ERRORS, [self.NEGATIVE_TARGET_ERROR])
        run.assert_not_called()

    def test_failed_negative_target_load_does_not_fall_back(self):
        entries = [
            self.write_bundle("available"),
            {"stableKey": "synthetic-target", "path": "unavailable/release.json"},
        ]
        cases = copy.deepcopy(self.cases)
        cases["packStableKey"] = "synthetic-target"
        with patch.object(validator, "run_negative_tests", wraps=validator.run_negative_tests) as run:
            result = self.run_cli(entries, "--negative", cases=cases)
        self.assertEqual(result, 1)
        self.assertEqual(len(validator.ERRORS), 2, validator.ERRORS)
        self.assertIn("无法载入发布包 unavailable/release.json", validator.ERRORS[0])
        self.assertEqual(validator.ERRORS[1], self.NEGATIVE_TARGET_ERROR)
        run.assert_not_called()

    def test_negative_selects_second_pack_with_renamed_parts(self):
        first = self.write_bundle("reference")
        second = self.write_bundle(
            "target", stable_key="synthetic-target", release_id=self.SECOND_RELEASE_ID,
        )
        cases = copy.deepcopy(self.cases)
        cases["packStableKey"] = "synthetic-target"
        renames = {filename: f"{kind}.json" for kind, filename in self.bundle["manifest"]["parts"].items()}
        for case in cases["cases"]:
            for mutation in case["mutations"]:
                mutation["target"] = renames.get(mutation["target"], mutation["target"])
        with patch.object(validator, "run_negative_tests", wraps=validator.run_negative_tests) as run:
            result = self.run_cli([first, second], "--self-test", "--check-fixture", cases=cases)
        self.assertEqual(result, 0, validator.ERRORS)
        self.assertEqual(validator.ERRORS, [])
        run.assert_called_once()
        selected, selected_cases = run.call_args.args
        self.assertEqual(selected["manifest"]["stableKey"], "synthetic-target")
        self.assertEqual(selected["entry"]["path"], "target/release.json")
        self.assertEqual(selected_cases, cases)
        self.assertEqual(sum("负例" in note for note in validator.NOTES), len(cases["cases"]))
        self.assertTrue(any("无漂移" in note for note in validator.NOTES))


if __name__ == "__main__":
    unittest.main()
