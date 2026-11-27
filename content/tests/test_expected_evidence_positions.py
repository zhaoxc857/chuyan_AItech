"""预期证据可选回执坐标的类型／下界，不制定坐标配对或位置规则。"""

from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

from test_validate_content import ContentValidatorTestCase, validator


class ExpectedEvidencePositionsTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    RECEIPT_ITEM = "evidence-receipt.schema.json#/$defs/EvidenceRef"
    INVALID_VALUES = (None, False, True, -1, 1.5, 1.0, "", "1", [], [1], {}, {"value": 1})

    def observed_indices(self, sample):
        return [
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        ]

    def assert_stops_with(self, sample, message):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-evidence-positions.json", sample)
        self.assertEqual(errors, [f"content: 样例 invalid-evidence-positions.json {message}"])
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def assert_rejected(self, sample, index, evidence_index, field):
        minimum = 0 if field == "startCp" else 1
        self.assert_stops_with(sample, (
            f"expected.criteria[{index}].evidence[{evidence_index}].{field} 在 observed 状态下若提供必须为"
            f"不小于 {minimum} 的整数（不含布尔值），无法核验预期评分结论"
        ))

    def assert_valid(self, sample):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            self.assertEqual(self.sample_errors("valid-evidence-positions.json", sample), [])
        segments.assert_called_once_with(sample)
        self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
        self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
        self.assertEqual(len(validator.NOTES), 1)
        self.assertEqual(sample, original)

    def receipt_reference(self, sample, index):
        reference = sample["expected"]["criteria"][index]["evidence"][0]
        text = validator.sample_segments(sample)[(reference["utteranceId"], reference["segmentId"])]
        self.assertEqual(validator._count_quote_occurrences(text, reference["quote"]), 1)
        start = text.index(reference["quote"])
        return dict(reference, startCp=start, endCp=start + len(reference["quote"]))

    def test_invalid_optional_position_values_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            self.assertEqual(self.sample_errors(name, baseline), [])
            index = self.observed_indices(baseline)[0]
            for field in ("startCp", "endCp"):
                values = self.INVALID_VALUES + ((0,) if field == "endCp" else ())
                for value in values:
                    with self.subTest(sample=name, field=field, value=value):
                        sample = copy.deepcopy(baseline)
                        reference = sample["expected"]["criteria"][index]["evidence"][0]
                        reference[field] = copy.deepcopy(value)
                        self.assertTrue(validator.validate_against_schema(reference, self.RECEIPT_ITEM, "invalid-position"))
                        self.assert_rejected(sample, index, 0, field)

    def test_invalid_position_at_each_evidence_and_observed_criterion_position(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            observed = self.observed_indices(baseline)
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                for evidence_index in (0, 1, 2):
                    for field in ("startCp", "endCp"):
                        with self.subTest(sample=name, index=index, evidence_index=evidence_index, field=field):
                            sample = copy.deepcopy(baseline)
                            reference = sample["expected"]["criteria"][index]["evidence"][0]
                            # 重复合法短引仅用于结构门，不代表新增语义证据或专家评分真值。
                            evidence = [copy.deepcopy(reference) for _ in range(3)]
                            sample["expected"]["criteria"][index]["evidence"] = evidence
                            self.assertEqual(self.sample_errors("three-reference-control.json", sample), [])
                            evidence[evidence_index][field] = -1 if field == "startCp" else 0
                            self.assert_rejected(sample, index, evidence_index, field)

    def test_invalid_position_stops_before_rejection_and_candidate_defects(self):
        for name in self.SAMPLE_NAMES[1:]:
            for field in ("startCp", "endCp"):
                for mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason", "invalid-candidate"):
                    with self.subTest(sample=name, field=field, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_indices(sample)[0]
                        sample["expected"]["criteria"][index]["evidence"][0][field] = None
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
                        self.assert_rejected(sample, index, 0, field)

    def test_invalid_position_stops_before_ambiguous_sources(self):
        for name in self.SAMPLE_NAMES:
            for field in ("startCp", "endCp"):
                for mode in ("utterance", "segment"):
                    with self.subTest(sample=name, field=field, mode=mode):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_indices(sample)[0]
                        sample["expected"]["criteria"][index]["evidence"][0][field] = False
                        answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                        if mode == "utterance":
                            answers[1]["utteranceId"] = answers[0]["utteranceId"]
                        else:
                            answers[0]["segments"][1]["segmentId"] = answers[0]["segments"][0]["segmentId"]
                        self.assert_rejected(sample, index, 0, field)

    def test_existing_reference_field_errors_keep_precedence(self):
        for name in self.SAMPLE_NAMES:
            for position in ("startCp", "endCp"):
                for field in ("utteranceId", "segmentId", "quote", "unexpected"):
                    with self.subTest(sample=name, position=position, field=field):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_indices(sample)[0]
                        reference = sample["expected"]["criteria"][index]["evidence"][0]
                        reference[position] = None
                        path = f"expected.criteria[{index}].evidence[0]"
                        if field == "unexpected":
                            reference[field] = None
                            message = f"{path} 在 observed 状态下包含未知字段 ['unexpected']，无法核验预期评分结论"
                        else:
                            reference.pop(field)
                            constraint = " 1–120 码点字符串" if field == "quote" else "非空字符串"
                            message = f"{path}.{field} 在 observed 状态下必须为{constraint}，无法核验预期评分结论"
                        self.assert_stops_with(sample, message)

    def test_start_position_error_precedes_end_position_error(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                index = self.observed_indices(sample)[0]
                sample["expected"]["criteria"][index]["evidence"][0].update(startCp=False, endCp=None)
                self.assert_rejected(sample, index, 0, "startCp")

    def test_optional_positions_may_be_omitted_or_provided_independently(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            index = self.observed_indices(baseline)[0]
            receipt = self.receipt_reference(baseline, index)
            for fields in ((), ("startCp",), ("endCp",), ("startCp", "endCp")):
                with self.subTest(sample=name, fields=fields):
                    sample = copy.deepcopy(baseline)
                    reference = sample["expected"]["criteria"][index]["evidence"][0]
                    reference.update({field: receipt[field] for field in fields})
                    self.assertEqual(validator.validate_against_schema(reference, self.RECEIPT_ITEM, "valid-position"), [])
                    self.assert_valid(sample)

    def test_integer_bounds_are_shape_checks_not_quote_location_acceptance(self):
        class StopBeforeSources(Exception):
            pass

        for name in self.SAMPLE_NAMES:
            for field, minimum in (("startCp", 0), ("endCp", 1)):
                for value in (minimum, minimum + 1, 10**40):
                    with self.subTest(sample=name, field=field, value=value):
                        sample = copy.deepcopy(self.bundle["samples"][name])
                        index = self.observed_indices(sample)[0]
                        reference = sample["expected"]["criteria"][index]["evidence"][0]
                        reference[field] = value
                        self.assertEqual(validator.validate_against_schema(reference, self.RECEIPT_ITEM, "position-shape"), [])
                        original = copy.deepcopy(sample)
                        # 在来源门主动停止，只证明类型／下界通过，不把越界位置固定为可接受的完整样例。
                        with (
                            patch.object(validator, "sample_segments", side_effect=StopBeforeSources) as segments,
                            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                        ):
                            with self.assertRaises(StopBeforeSources):
                                self.sample_errors("position-shape-only.json", sample)
                        segments.assert_called_once_with(sample)
                        self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]))
                        score.assert_not_called()
                        self.assertEqual(validator.ERRORS, [])
                        self.assertEqual(validator.NOTES, [])
                        self.assertEqual(sample, original)

    def test_valid_positions_use_segment_local_unicode_code_points(self):
        baseline = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
        answer = baseline["snapshot"]["turns"][0]["studentAnswer"]
        segment = answer["segments"][-1]
        segment["text"] += "🧭合成前缀🧪目标🚀"
        cursor = 0
        for item in answer["segments"]:
            item["startCp"] = cursor
            cursor += len(item["text"])
            item["endCp"] = cursor
        answer["text"] = "".join(item["text"] for item in answer["segments"])
        index = self.observed_indices(baseline)[0]
        reference = dict(utteranceId=answer["utteranceId"], segmentId=segment["segmentId"], quote="🧪目标")
        baseline["expected"]["criteria"][index]["evidence"] = [reference]
        self.assertEqual(self.sample_errors("unicode-source-control.json", baseline), [])
        receipt = self.receipt_reference(baseline, index)
        self.assertGreater(segment["startCp"], 0)
        prefix = segment["text"][:receipt["startCp"]]
        self.assertNotEqual(receipt["startCp"], len(prefix.encode("utf-16-le")) // 2)
        self.assertEqual(segment["text"][receipt["startCp"]:receipt["endCp"]], reference["quote"])
        for fields in (("startCp",), ("endCp",), ("startCp", "endCp")):
            with self.subTest(fields=fields):
                sample = copy.deepcopy(baseline)
                sample["expected"]["criteria"][index]["evidence"][0].update({field: receipt[field] for field in fields})
                self.assertEqual(validator.validate_against_schema(sample["expected"]["criteria"][index]["evidence"][0], self.RECEIPT_ITEM, "unicode-position"), [])
                self.assert_valid(sample)

    def test_optional_positions_do_not_bypass_existing_source_and_quote_checks(self):
        for name in self.SAMPLE_NAMES:
            for mode in ("utterance", "quote"):
                with self.subTest(sample=name, mode=mode):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_indices(sample)[0]
                    reference = self.receipt_reference(sample, index)
                    if mode == "utterance":
                        reference["utteranceId"] = "answer-unknown"
                    else:
                        reference["quote"] = "来源中不存在的合成短引"
                    sample["expected"]["criteria"][index]["evidence"][0] = reference
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("invalid-source-control.json", sample)
                    segments.assert_called_once_with(sample)
                    self.assertEqual(len(errors), 1, errors)
                    self.assertIn("不在样例快照中" if mode == "utterance" else "短引不在句段", errors[0])
                    self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                    self.assertEqual(len(validator.NOTES), 1)
                    self.assertEqual(sample, original)

    def test_frozen_samples_keep_real_validation_path(self):
        for name, sample in self.bundle["samples"].items():
            with self.subTest(sample=name):
                self.assert_valid(copy.deepcopy(sample))


if __name__ == "__main__":
    unittest.main()
