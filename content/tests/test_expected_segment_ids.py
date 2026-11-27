"""可解析的 expected 句段标识须符合共用格式，不改变未知来源或候选拒收规则。"""

from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

from test_validate_content import ContentValidatorTestCase, validator


class ExpectedSegmentIdTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-medium.json", "c01-synonymous-correct.json")
    SEGMENT_SCHEMA = "common.schema.json#/$defs/SegmentId"
    INVALID_IDS = ("s1234", "S1", "s-1", "s１", " s1", "s1 ")

    def observed_indices(self, sample):
        return [
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        ]

    def rename_source(self, sample, key, segment_id):
        renamed = 0
        for turn in sample["snapshot"]["turns"]:
            answer = turn["studentAnswer"]
            for segment in answer["segments"]:
                if (answer["utteranceId"], segment["segmentId"]) == key:
                    segment["segmentId"] = segment_id
                    renamed += 1
        self.assertEqual(renamed, 1)
        for item in sample["expected"]["criteria"]:
            for reference in item.get("evidence", []):
                if (reference["utteranceId"], reference["segmentId"]) == key:
                    reference["segmentId"] = segment_id

    def assert_valid(self, sample):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as sources,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            self.assertEqual(self.sample_errors("valid-segment-id.json", sample), [])
        sources.assert_called_once_with(sample)
        self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
        self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
        self.assertEqual(len(validator.NOTES), 1)
        self.assertEqual(sample, original)

    def assert_invalid_id(self, sample, index, evidence_index):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as sources,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-segment-id.json", sample)
        self.assertEqual(errors, [
            f"content: 样例 invalid-segment-id.json expected.criteria[{index}].evidence[{evidence_index}].segmentId "
            "不符合共用 SegmentId 格式，无法核验预期评分结论"
        ])
        sources.assert_called_once_with(sample)
        self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
        score.assert_not_called()
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_schema_invalid_but_resolvable_ids_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            self.assert_valid(baseline)
            self.assertIsNone(baseline.get("judgeCandidate"))
            index = self.observed_indices(baseline)[0]
            reference = baseline["expected"]["criteria"][index]["evidence"][0]
            key = (reference["utteranceId"], reference["segmentId"])
            for segment_id in self.INVALID_IDS:
                with self.subTest(sample=name, segment_id=segment_id):
                    self.assertTrue(validator.validate_against_schema(segment_id, self.SEGMENT_SCHEMA, "format-control"))
                    sample = copy.deepcopy(baseline)
                    self.rename_source(sample, key, segment_id)
                    self.assert_invalid_id(sample, index, 0)

    def test_error_reports_first_middle_last_criterion_and_evidence(self):
        baseline = self.bundle["samples"]["c01-good.json"]
        used = {
            (reference["utteranceId"], reference["segmentId"])
            for item in baseline["expected"]["criteria"]
            for reference in item.get("evidence", [])
        }
        key, text = next(
            (key, text) for key, text in validator.sample_segments(baseline).items()
            if key not in used and 1 <= len(text) <= 120
        )
        observed = self.observed_indices(baseline)
        for index in (observed[0], observed[len(observed) // 2], observed[-1]):
            for evidence_index in (0, 1, 2):
                with self.subTest(index=index, evidence_index=evidence_index):
                    sample = copy.deepcopy(baseline)
                    reference = sample["expected"]["criteria"][index]["evidence"][0]
                    evidence = [copy.deepcopy(reference) for _ in range(3)]
                    evidence[evidence_index] = dict(utteranceId=key[0], segmentId=key[1], quote=text)
                    sample["expected"]["criteria"][index]["evidence"] = evidence
                    # 先证明三条引用可消费；不引入证据去重或句段编号连续规则。
                    self.assert_valid(sample)
                    self.rename_source(sample, key, "s1234")
                    self.assert_invalid_id(sample, index, evidence_index)

    def test_schema_valid_boundaries_and_search_semantics_remain_compatible(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            reference = baseline["expected"]["criteria"][self.observed_indices(baseline)[0]]["evidence"][0]
            key = (reference["utteranceId"], reference["segmentId"])
            # 与现有契约引擎的 re.search 一致；不自行强化 $ 对尾随换行的语义。
            for segment_id in ("s0", "s00", "s000", "s9", "s99", "s999", "s1\n"):
                with self.subTest(sample=name, segment_id=segment_id):
                    self.assertEqual(validator.validate_against_schema(segment_id, self.SEGMENT_SCHEMA, "format-control"), [])
                    sample = copy.deepcopy(baseline)
                    self.rename_source(sample, key, segment_id)
                    self.assert_valid(sample)

    def test_all_frozen_references_keep_optional_coordinate_compatibility(self):
        for name, baseline in self.bundle["samples"].items():
            for fields in ((), ("startCp",), ("endCp",), ("startCp", "endCp")):
                with self.subTest(sample=name, fields=fields):
                    sample = copy.deepcopy(baseline)
                    segments = validator.sample_segments(sample)
                    for index in self.observed_indices(sample):
                        for reference in sample["expected"]["criteria"][index]["evidence"]:
                            text = segments[(reference["utteranceId"], reference["segmentId"])]
                            start = text.index(reference["quote"])
                            located = dict(startCp=start, endCp=start + len(reference["quote"]))
                            reference.update({field: located[field] for field in fields})
                    self.assert_valid(sample)

    def test_unknown_source_keeps_existing_diagnostic_and_scoring_behavior(self):
        for field, value in (("segmentId", "s1234"), ("segmentId", "s999"), ("utteranceId", "answer-unknown")):
            with self.subTest(field=field, value=value):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                reference = sample["expected"]["criteria"][0]["evidence"][0]
                reference[field] = value
                original = copy.deepcopy(sample)
                key = (reference["utteranceId"], reference["segmentId"])
                with patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score:
                    errors = self.sample_errors("unknown-source.json", sample)
                self.assertEqual(errors, [f"content: 样例 unknown-source.json 指标 D1.1 的证据 {key} 不在样例快照中"])
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(len(validator.NOTES), 1)
                self.assertEqual(sample, original)

    def test_rejection_and_ambiguous_source_checks_keep_precedence(self):
        for mode in ("missing-candidate", "invalid-reason", "ambiguous-source"):
            with self.subTest(mode=mode):
                sample = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"])
                invalid = copy.deepcopy(sample)
                reference = invalid["expected"]["criteria"][self.observed_indices(invalid)[0]]["evidence"][0]
                self.rename_source(invalid, (reference["utteranceId"], reference["segmentId"]), "s1234")
                for target in (sample, invalid):
                    if mode == "missing-candidate":
                        target.pop("judgeCandidate")
                    elif mode == "invalid-reason":
                        target["expected"]["rejections"][0]["reason"] = "unknown_reason"
                    else:
                        answers = [turn["studentAnswer"] for turn in target["snapshot"]["turns"]]
                        answers[1]["utteranceId"] = answers[0]["utteranceId"]
                expected_errors = self.sample_errors("prerequisite-id.json", sample)
                self.assertEqual(len(expected_errors), 1, expected_errors)
                original = copy.deepcopy(invalid)
                with patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score:
                    self.assertEqual(self.sample_errors("prerequisite-id.json", invalid), expected_errors)
                score.assert_not_called()
                self.assertEqual(validator.NOTES, [])
                self.assertEqual(invalid, original)

    def test_shape_errors_still_stop_before_source_resolution(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
        sample["expected"]["criteria"][-1]["level"] = False
        expected_errors = self.sample_errors("shape-id.json", sample)
        self.assertEqual(len(expected_errors), 1, expected_errors)
        reference = sample["expected"]["criteria"][0]["evidence"][0]
        self.rename_source(sample, (reference["utteranceId"], reference["segmentId"]), "s1234")
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as sources,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            self.assertEqual(self.sample_errors("shape-id.json", sample), expected_errors)
        sources.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def test_unreferenced_snapshot_segment_is_not_newly_rejected(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
        used = {
            (reference["utteranceId"], reference["segmentId"])
            for item in sample["expected"]["criteria"]
            for reference in item.get("evidence", [])
        }
        key = next(key for key in validator.sample_segments(sample) if key not in used)
        self.rename_source(sample, key, "s1234")
        self.assert_valid(sample)

    def test_known_invalid_id_stops_before_quote_and_location_checks(self):
        for mode in ("missing-quote", "wrong-location"):
            with self.subTest(mode=mode):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                reference = sample["expected"]["criteria"][0]["evidence"][0]
                self.rename_source(sample, (reference["utteranceId"], reference["segmentId"]), "s1234")
                if mode == "missing-quote":
                    reference["quote"] = "来源中没有的短引"
                else:
                    reference.update(startCp=10**40, endCp=10**40)
                self.assert_invalid_id(sample, 0, 0)


if __name__ == "__main__":
    unittest.main()
