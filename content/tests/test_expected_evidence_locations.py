"""预期回执可选坐标须与唯一短引的句段局部码点一致，不信任模型位置。"""

from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

from test_validate_content import ContentValidatorTestCase, validator


class ExpectedEvidenceLocationTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    RECEIPT_ITEM = "evidence-receipt.schema.json#/$defs/EvidenceRef"

    def observed_indices(self, sample):
        return [
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        ]

    def located_reference(self, sample, index):
        reference = sample["expected"]["criteria"][index]["evidence"][0]
        text = validator.sample_segments(sample)[(reference["utteranceId"], reference["segmentId"])]
        self.assertEqual(validator._count_quote_occurrences(text, reference["quote"]), 1)
        start = text.index(reference["quote"])
        return dict(reference, startCp=start, endCp=start + len(reference["quote"]))

    def assert_valid(self, sample):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as sources,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            self.assertEqual(self.sample_errors("valid-locations.json", sample), [])
        sources.assert_called_once_with(sample)
        self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
        self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
        self.assertEqual(len(validator.NOTES), 1)
        self.assertEqual(sample, original)

    def assert_mismatch(self, sample, index, evidence_index, field, actual):
        original = copy.deepcopy(sample)
        declared = sample["expected"]["criteria"][index]["evidence"][evidence_index][field]
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as sources,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-locations.json", sample)
        self.assertEqual(errors, [
            f"content: 样例 invalid-locations.json expected.criteria[{index}].evidence[{evidence_index}].{field} "
            f"与句段内唯一短引的码点位置不一致（应为 {actual}，声明为 {declared}），无法核验预期评分结论"
        ])
        sources.assert_called_once_with(sample)
        # 位置门在既有来源、拒收声明及候选检查之后，不把错误坐标冒充模型拒收原因。
        self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
        score.assert_not_called()
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def unicode_sample(self):
        sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
        answer = sample["snapshot"]["turns"][0]["studentAnswer"]
        segment = answer["segments"][-1]
        segment["text"] += "🧭前缀🧪目标🚀尾"
        cursor = 0
        for item in answer["segments"]:
            item["startCp"] = cursor
            cursor += len(item["text"])
            item["endCp"] = cursor
        answer["text"] = "".join(item["text"] for item in answer["segments"])
        index = self.observed_indices(sample)[0]
        sample["expected"]["criteria"][index]["evidence"] = [dict(
            utteranceId=answer["utteranceId"], segmentId=segment["segmentId"], quote="🧪目标🚀",
        )]
        self.assert_valid(sample)
        return sample, index, segment

    def test_schema_valid_but_wrong_single_positions_are_rejected(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            self.assert_valid(baseline)
            index = self.observed_indices(baseline)[0]
            located = self.located_reference(baseline, index)
            text = validator.sample_segments(baseline)[(located["utteranceId"], located["segmentId"])]
            for field in ("startCp", "endCp"):
                for value in (located[field] + 1, len(text) + 1, 10**40):
                    with self.subTest(sample=name, field=field, value=value):
                        sample = copy.deepcopy(baseline)
                        reference = sample["expected"]["criteria"][index]["evidence"][0]
                        reference[field] = value
                        self.assertEqual(validator.validate_against_schema(reference, self.RECEIPT_ITEM, "shape-control"), [])
                        self.assert_mismatch(sample, index, 0, field, located[field])

    def test_wrong_position_reports_each_criterion_and_evidence_index(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            observed = self.observed_indices(baseline)
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                located = self.located_reference(baseline, index)
                for evidence_index in (0, 1, 2):
                    for field in ("startCp", "endCp"):
                        with self.subTest(sample=name, index=index, evidence_index=evidence_index, field=field):
                            sample = copy.deepcopy(baseline)
                            # 多条同源引用仅检验遍历与路径，不是新增语义证据或专家真值。
                            evidence = [copy.deepcopy(located) for _ in range(3)]
                            sample["expected"]["criteria"][index]["evidence"] = evidence
                            self.assert_valid(sample)
                            evidence[evidence_index][field] += 1
                            self.assert_mismatch(sample, index, evidence_index, field, located[field])

    def test_equal_length_shifted_span_is_not_accepted(self):
        sample, index, segment = self.unicode_sample()
        located = self.located_reference(sample, index)
        shifted = dict(located, startCp=located["startCp"] + 1, endCp=located["endCp"] + 1)
        self.assertLessEqual(shifted["endCp"], len(segment["text"]))
        self.assertEqual(shifted["endCp"] - shifted["startCp"], len(shifted["quote"]))
        sample["expected"]["criteria"][index]["evidence"] = [shifted]
        self.assert_mismatch(sample, index, 0, "startCp", located["startCp"])

    def test_inclusive_end_and_reversed_interval_are_not_accepted(self):
        baseline, index, _ = self.unicode_sample()
        located = self.located_reference(baseline, index)
        for value in (located["endCp"] - 1, located["startCp"]):
            with self.subTest(end=value):
                sample = copy.deepcopy(baseline)
                reference = dict(located, endCp=value)
                self.assertGreaterEqual(value, 1)
                sample["expected"]["criteria"][index]["evidence"] = [reference]
                self.assert_mismatch(sample, index, 0, "endCp", located["endCp"])
        sample = copy.deepcopy(baseline)
        sample["expected"]["criteria"][index]["evidence"] = [dict(
            located, startCp=located["endCp"], endCp=located["startCp"],
        )]
        self.assert_mismatch(sample, index, 0, "startCp", located["startCp"])

    def test_answer_offsets_and_utf16_units_are_not_segment_code_points(self):
        baseline, index, segment = self.unicode_sample()
        located = self.located_reference(baseline, index)
        self.assertGreater(segment["startCp"], 0)
        for field in ("startCp", "endCp"):
            actual = located[field]
            utf16 = len(segment["text"][:actual].encode("utf-16-le")) // 2
            self.assertNotEqual(utf16, actual)
            for kind, value in (("whole-answer", segment["startCp"] + actual), ("utf16", utf16)):
                with self.subTest(field=field, kind=kind):
                    sample = copy.deepcopy(baseline)
                    sample["expected"]["criteria"][index]["evidence"][0][field] = value
                    self.assert_mismatch(sample, index, 0, field, actual)
        for fields in (("startCp",), ("endCp",), ("startCp", "endCp")):
            with self.subTest(valid_fields=fields):
                sample = copy.deepcopy(baseline)
                sample["expected"]["criteria"][index]["evidence"][0].update({field: located[field] for field in fields})
                self.assert_valid(sample)

    def test_all_frozen_observed_references_accept_correct_optional_positions(self):
        for name, baseline in self.bundle["samples"].items():
            for fields in ((), ("startCp",), ("endCp",), ("startCp", "endCp")):
                with self.subTest(sample=name, fields=fields):
                    sample = copy.deepcopy(baseline)
                    for index in self.observed_indices(sample):
                        located = self.located_reference(sample, index)
                        sample["expected"]["criteria"][index]["evidence"][0].update({field: located[field] for field in fields})
                    self.assert_valid(sample)

    def test_invalid_position_type_still_stops_before_source_resolution(self):
        for field, invalid, minimum in (("startCp", False, 0), ("endCp", 0, 1)):
            with self.subTest(field=field):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                reference = sample["expected"]["criteria"][0]["evidence"][0]
                reference.update(startCp=1, endCp=10**40)
                reference[field] = invalid
                original = copy.deepcopy(sample)
                with (
                    patch.object(validator, "sample_segments", wraps=validator.sample_segments) as sources,
                    patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                ):
                    errors = self.sample_errors("type-precedence.json", sample)
                self.assertEqual(errors, [
                    f"content: 样例 type-precedence.json expected.criteria[0].evidence[0].{field} 在 observed 状态下若提供必须为"
                    f"不小于 {minimum} 的整数（不含布尔值），无法核验预期评分结论"
                ])
                sources.assert_not_called()
                score.assert_not_called()
                self.assertEqual(validator.NOTES, [])
                self.assertEqual(sample, original)

    def test_source_and_quote_errors_are_not_reclassified_as_location_errors(self):
        for mode in ("utterance", "segment", "missing-quote", "overlapping-quote"):
            with self.subTest(mode=mode):
                sample, index, _ = self.unicode_sample()
                reference = sample["expected"]["criteria"][index]["evidence"][0]
                if mode == "utterance":
                    reference["utteranceId"] = "answer-unknown"
                elif mode == "segment":
                    reference["segmentId"] = "s999"
                elif mode == "missing-quote":
                    reference["quote"] = "来源中没有的短引"
                else:
                    answer = sample["snapshot"]["turns"][0]["studentAnswer"]
                    segment = answer["segments"][-1]
                    segment["text"] += "哈哈哈"
                    segment["endCp"] += 3
                    answer["text"] += "哈哈哈"
                    reference["quote"] = "哈哈"
                    self.assertEqual(validator._count_quote_occurrences(segment["text"], reference["quote"]), 2)
                original = copy.deepcopy(sample)
                errors_without = self.sample_errors("source-precedence.json", sample)
                notes_without = list(validator.NOTES)
                self.assertEqual(len(errors_without), 1, errors_without)
                self.assertNotIn("码点位置不一致", errors_without[0])
                self.assertEqual(sample, original)
                reference.update(startCp=10**40, endCp=10**40)
                original = copy.deepcopy(sample)
                with patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score:
                    self.assertEqual(self.sample_errors("source-precedence.json", sample), errors_without)
                self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
                self.assertEqual(validator.NOTES, notes_without)
                self.assertEqual(sample, original)

    def test_rejection_and_ambiguous_source_errors_keep_precedence(self):
        for mode in ("missing-candidate", "invalid-reason", "ambiguous-source"):
            with self.subTest(mode=mode):
                sample = copy.deepcopy(self.bundle["samples"]["c01-misquote.json"])
                index = self.observed_indices(sample)[0]
                reference = sample["expected"]["criteria"][index]["evidence"][0]
                if mode == "missing-candidate":
                    sample.pop("judgeCandidate")
                elif mode == "invalid-reason":
                    sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                else:
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    answers[1]["utteranceId"] = answers[0]["utteranceId"]
                errors_without = self.sample_errors("prerequisite-precedence.json", sample)
                self.assertEqual(len(errors_without), 1, errors_without)
                reference["startCp"] = 10**40
                original = copy.deepcopy(sample)
                with patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score:
                    self.assertEqual(self.sample_errors("prerequisite-precedence.json", sample), errors_without)
                score.assert_not_called()
                self.assertEqual(validator.NOTES, [])
                self.assertEqual(sample, original)


if __name__ == "__main__":
    unittest.main()
