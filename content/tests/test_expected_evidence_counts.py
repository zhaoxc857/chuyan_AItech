"""预期 observed 证据数量遵循回执数组契约，不借用候选或新增去重政策。"""

from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

from test_validate_content import ContentValidatorTestCase, validator


class ExpectedEvidenceCountTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    RECEIPT_ARRAY = "evidence-receipt.schema.json#/properties/evidence"
    RECEIPT_ITEM = "evidence-receipt.schema.json#/$defs/EvidenceRef"

    def observed_indices(self, sample):
        return [
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        ]

    def distinct_references(self, sample, minimum=5):
        sources = validator.sample_segments(sample)
        references = [
            dict(utteranceId=utterance, segmentId=segment, quote=text)
            for (utterance, segment), text in sources.items()
            if 1 <= len(text) <= 120
        ][:5]
        self.assertGreaterEqual(len(references), minimum)
        self.assertEqual(len({(ref["utteranceId"], ref["segmentId"]) for ref in references}), len(references))
        for ref in references:
            text = sources[(ref["utteranceId"], ref["segmentId"])]
            self.assertEqual(validator._count_quote_occurrences(text, ref["quote"]), 1)
            self.assertEqual(validator.validate_against_schema(ref, self.RECEIPT_ITEM, "item-control"), [])
        return references

    def assert_valid(self, sample):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as sources,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            self.assertEqual(self.sample_errors("valid-count.json", sample), [])
        sources.assert_called_once_with(sample)
        self.assertEqual(schema.call_count, len(sample["expected"]["rejections"]) + (sample.get("judgeCandidate") is not None))
        self.assertEqual(score.call_count, len(self.bundle["parts"]["rubric"]["dimensions"]))
        self.assertEqual(len(validator.NOTES), 1)
        self.assertEqual(sample, original)

    def assert_stops(self, sample, message):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as sources,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-count.json", sample)
        self.assertEqual(errors, [f"content: 样例 invalid-count.json {message}，无法核验预期评分结论"])
        sources.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def assert_oversized(self, sample, index):
        count = len(sample["expected"]["criteria"][index]["evidence"])
        self.assert_stops(sample, f"expected.criteria[{index}].evidence 在 observed 状态下最多允许 3 条证据（当前 {count} 条）")

    def test_receipt_array_schema_defines_one_to_three_boundary(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            self.assert_valid(baseline)
            references = self.distinct_references(baseline)
            for count in range(6):
                with self.subTest(sample=name, count=count):
                    errors = validator.validate_against_schema(references[:count], self.RECEIPT_ARRAY, "array-control")
                    if 1 <= count <= 3:
                        self.assertEqual(errors, [])
                    else:
                        self.assertEqual(len(errors), 1, errors)
                        self.assertIn("minItems=1" if count == 0 else "maxItems=3", errors[0])

    def test_all_frozen_samples_accept_one_two_and_three_references(self):
        for name, baseline in self.bundle["samples"].items():
            self.assert_valid(baseline)
            for count in (1, 2, 3):
                with self.subTest(sample=name, count=count):
                    sample = copy.deepcopy(baseline)
                    # 复用原有引用只检验数量；无 observed 的空作答样例保持原状。
                    for index in self.observed_indices(sample):
                        reference = baseline["expected"]["criteria"][index]["evidence"][0]
                        sample["expected"]["criteria"][index]["evidence"] = [copy.deepcopy(reference) for _ in range(count)]
                    self.assert_valid(sample)

    def test_four_and_five_distinct_references_report_first_middle_and_last_index(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            references = self.distinct_references(baseline)
            observed = self.observed_indices(baseline)
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                for count in (4, 5):
                    with self.subTest(sample=name, index=index, count=count):
                        sample = copy.deepcopy(baseline)
                        sample["expected"]["criteria"][index]["evidence"] = copy.deepcopy(references[:count])
                        self.assert_oversized(sample, index)

    def test_count_is_not_a_new_evidence_deduplication_policy(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                index = self.observed_indices(sample)[0]
                reference = sample["expected"]["criteria"][index]["evidence"][0]
                sample["expected"]["criteria"][index]["evidence"] = [copy.deepcopy(reference) for _ in range(3)]
                self.assert_valid(sample)
                sample["expected"]["criteria"][index]["evidence"].append(copy.deepcopy(reference))
                self.assert_oversized(sample, index)

    def test_correct_optional_receipt_positions_do_not_change_count_boundary(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            references = self.distinct_references(baseline)
            for fields in ((), ("startCp",), ("endCp",), ("startCp", "endCp")):
                with self.subTest(sample=name, fields=fields):
                    sample = copy.deepcopy(baseline)
                    index = self.observed_indices(sample)[0]
                    located = [dict(ref, **{field: 0 if field == "startCp" else len(ref["quote"]) for field in fields}) for ref in references[:4]]
                    self.assertEqual(validator.validate_against_schema(located[:3], self.RECEIPT_ARRAY, "located-control"), [])
                    sample["expected"]["criteria"][index]["evidence"] = copy.deepcopy(located[:3])
                    self.assert_valid(sample)
                    sample["expected"]["criteria"][index]["evidence"] = located
                    self.assert_oversized(sample, index)

    def test_empty_or_non_array_evidence_keeps_existing_error(self):
        for value in (None, False, "evidence", {}, []):
            with self.subTest(value=value):
                sample = copy.deepcopy(self.bundle["samples"]["c01-good.json"])
                sample["expected"]["criteria"][0]["evidence"] = value
                self.assert_stops(sample, "expected.criteria[0].evidence 在 observed 状态下必须为非空数组")

    def test_count_gate_precedes_item_source_rejection_and_scoring_checks(self):
        baseline = self.bundle["samples"]["c01-misquote.json"]
        references = self.distinct_references(baseline)
        for mode in ("first-item", "last-item", "coordinate", "source", "rejection", "ambiguous-source"):
            with self.subTest(mode=mode):
                sample = copy.deepcopy(baseline)
                index = self.observed_indices(sample)[0]
                evidence = copy.deepcopy(references[:4])
                sample["expected"]["criteria"][index]["evidence"] = evidence
                if mode in ("first-item", "last-item"):
                    evidence[0 if mode == "first-item" else -1] = None
                elif mode == "coordinate":
                    evidence[0]["startCp"] = False
                elif mode == "source":
                    evidence[0]["utteranceId"] = "answer-unknown"
                elif mode == "rejection":
                    sample["expected"]["rejections"][0]["reason"] = "unknown_reason"
                else:
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    answers[1]["utteranceId"] = answers[0]["utteranceId"]
                self.assert_oversized(sample, index)

    def test_earlier_criterion_errors_keep_precedence_over_later_oversized_array(self):
        baseline = self.bundle["samples"]["c01-good.json"]
        references = self.distinct_references(baseline)
        for mode, message in (
            ("level", "expected.criteria[0].level 在 observed 状态下必须为 1–5 整数（不含布尔值）"),
            ("status", "expected.criteria[0].status 必须为 observed、not_observed 或 not_applicable"),
            ("empty", "expected.criteria[0].evidence 在 observed 状态下必须为非空数组"),
            ("item", "expected.criteria[0].evidence[0] 在 observed 状态下必须为对象"),
        ):
            with self.subTest(mode=mode):
                sample = copy.deepcopy(baseline)
                item = sample["expected"]["criteria"][0]
                sample["expected"]["criteria"][6]["evidence"] = copy.deepcopy(references[:4])
                if mode == "level":
                    item["level"] = False
                elif mode == "status":
                    item["status"] = "unknown"
                else:
                    item["evidence"] = [] if mode == "empty" else [None]
                self.assert_stops(sample, message)


if __name__ == "__main__":
    unittest.main()
