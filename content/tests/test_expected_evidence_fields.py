"""预期证据的允许字段集合，不混同模型候选与服务端回执。"""

from __future__ import annotations

import copy
import unittest
from unittest.mock import patch

from test_validate_content import ContentValidatorTestCase, validator


class ExpectedEvidenceFieldsTests(ContentValidatorTestCase):
    SAMPLE_NAMES = ("c01-good.json", "c01-misquote.json", "c01-duplicate-quote.json")
    CANDIDATE_ITEM = "judge-output.schema.json#/$defs/JudgeCriterion/properties/evidence/items"
    RECEIPT_ITEM = "evidence-receipt.schema.json#/$defs/EvidenceRef"

    def observed_indices(self, sample):
        return [
            index for index, item in enumerate(sample["expected"]["criteria"])
            if item["status"] == "observed"
        ]

    def assert_rejected(self, sample, index, evidence_index, fields):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            errors = self.sample_errors("invalid-evidence-fields.json", sample)
        self.assertEqual(errors, [
            f"content: 样例 invalid-evidence-fields.json expected.criteria[{index}].evidence[{evidence_index}] 在 observed 状态下包含未知字段 {sorted(fields)}，无法核验预期评分结论",
        ])
        segments.assert_not_called()
        schema.assert_not_called()
        score.assert_not_called()
        self.assertEqual(validator.NOTES, [])
        self.assertEqual(sample, original)

    def assert_valid(self, sample):
        original = copy.deepcopy(sample)
        with (
            patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
            patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
            patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
        ):
            self.assertEqual(self.sample_errors("valid-evidence-fields.json", sample), [])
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

    def test_unknown_fields_are_rejected_independently_of_their_values(self):
        values = (None, False, True, 0, 7, 1.5, "", "text", [], ["text"], {}, {"quote": "text"})
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            self.assertEqual(self.sample_errors(name, baseline), [])
            for value in values:
                with self.subTest(sample=name, value=value):
                    sample = copy.deepcopy(baseline)
                    index = self.observed_indices(sample)[0]
                    reference = sample["expected"]["criteria"][index]["evidence"][0]
                    reference["unexpected"] = copy.deepcopy(value)
                    for schema_ref in (self.CANDIDATE_ITEM, self.RECEIPT_ITEM):
                        self.assertTrue(validator.validate_against_schema(reference, schema_ref, "unknown-field"))
                    self.assert_rejected(sample, index, 0, ["unexpected"])

    def test_misspelled_derived_and_foreign_fields_are_not_silently_ignored(self):
        fields = ("", "Quote", "quote ", "start_cp", "end_cp", "textDigest", "finding", "__proto__", "未知字段")
        for name in self.SAMPLE_NAMES:
            for field in fields:
                with self.subTest(sample=name, field=field):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_indices(sample)[0]
                    sample["expected"]["criteria"][index]["evidence"][0][field] = None
                    self.assert_rejected(sample, index, 0, [field])

    def test_unknown_fields_report_a_stable_sorted_list(self):
        for name in self.SAMPLE_NAMES:
            for fields in (("zeta", "alpha"), ("alpha", "zeta")):
                with self.subTest(sample=name, fields=fields):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_indices(sample)[0]
                    reference = sample["expected"]["criteria"][index]["evidence"][0]
                    reference.update(dict.fromkeys(fields))
                    self.assert_rejected(sample, index, 0, fields)

    def test_unknown_fields_at_each_evidence_and_observed_criterion_position(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            observed = self.observed_indices(baseline)
            for index in (observed[0], observed[len(observed) // 2], observed[-1]):
                for evidence_index in (0, 1, 2):
                    with self.subTest(sample=name, index=index, evidence_index=evidence_index):
                        sample = copy.deepcopy(baseline)
                        reference = sample["expected"]["criteria"][index]["evidence"][0]
                        # 重复合法短引仅作字段门对照，不代表新证据或语义评分真值。
                        evidence = [copy.deepcopy(reference) for _ in range(3)]
                        sample["expected"]["criteria"][index]["evidence"] = evidence
                        self.assertEqual(self.sample_errors("three-reference-control.json", sample), [])
                        evidence[evidence_index]["unexpected"] = None
                        self.assert_rejected(sample, index, evidence_index, ["unexpected"])

    def test_unknown_fields_stop_before_rejection_and_candidate_defects(self):
        for name in self.SAMPLE_NAMES[1:]:
            for mode in ("invalid-container", "missing-candidate", "null-candidate", "invalid-reason", "invalid-candidate"):
                with self.subTest(sample=name, mode=mode):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_indices(sample)[0]
                    sample["expected"]["criteria"][index]["evidence"][0]["unexpected"] = None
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
                    self.assert_rejected(sample, index, 0, ["unexpected"])

    def test_unknown_fields_stop_before_ambiguous_sources(self):
        for name in self.SAMPLE_NAMES:
            for mode in ("utterance", "segment"):
                with self.subTest(sample=name, mode=mode):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_indices(sample)[0]
                    sample["expected"]["criteria"][index]["evidence"][0]["unexpected"] = None
                    answers = [turn["studentAnswer"] for turn in sample["snapshot"]["turns"]]
                    if mode == "utterance":
                        answers[1]["utteranceId"] = answers[0]["utteranceId"]
                    else:
                        answers[0]["segments"][1]["segmentId"] = answers[0]["segments"][0]["segmentId"]
                    self.assert_rejected(sample, index, 0, ["unexpected"])

    def test_required_reference_fields_keep_error_precedence(self):
        for name in self.SAMPLE_NAMES:
            for field in ("utteranceId", "segmentId", "quote"):
                with self.subTest(sample=name, field=field):
                    sample = copy.deepcopy(self.bundle["samples"][name])
                    index = self.observed_indices(sample)[0]
                    reference = sample["expected"]["criteria"][index]["evidence"][0]
                    reference.pop(field)
                    reference["unexpected"] = None
                    original = copy.deepcopy(sample)
                    with (
                        patch.object(validator, "sample_segments", wraps=validator.sample_segments) as segments,
                        patch.object(validator, "validate_against_schema", wraps=validator.validate_against_schema) as schema,
                        patch.object(validator, "_dimension_score", wraps=validator._dimension_score) as score,
                    ):
                        errors = self.sample_errors("required-field-first.json", sample)
                    constraint = " 1–120 码点字符串" if field == "quote" else "非空字符串"
                    self.assertEqual(errors, [
                        f"content: 样例 required-field-first.json expected.criteria[{index}].evidence[0].{field} 在 observed 状态下必须为{constraint}，无法核验预期评分结论",
                    ])
                    segments.assert_not_called()
                    schema.assert_not_called()
                    score.assert_not_called()
                    self.assertEqual(validator.NOTES, [])
                    self.assertEqual(sample, original)

    def test_optional_receipt_positions_are_not_model_candidate_fields(self):
        for name in self.SAMPLE_NAMES:
            baseline = self.bundle["samples"][name]
            index = self.observed_indices(baseline)[0]
            receipt = self.receipt_reference(baseline, index)
            for fields in ((), ("startCp",), ("endCp",), ("startCp", "endCp")):
                with self.subTest(sample=name, fields=fields):
                    sample = copy.deepcopy(baseline)
                    reference = sample["expected"]["criteria"][index]["evidence"][0]
                    reference.update({field: receipt[field] for field in fields})
                    self.assertEqual(validator.validate_against_schema(reference, self.RECEIPT_ITEM, "receipt-field-control"), [])
                    self.assertEqual(bool(validator.validate_against_schema(reference, self.CANDIDATE_ITEM, "candidate-field-control")), bool(fields))
                    self.assert_valid(sample)

    def test_unknown_fields_remain_invalid_alongside_optional_receipt_positions(self):
        for name in self.SAMPLE_NAMES:
            with self.subTest(sample=name):
                sample = copy.deepcopy(self.bundle["samples"][name])
                index = self.observed_indices(sample)[0]
                reference = self.receipt_reference(sample, index)
                reference["textDigest"] = "synthetic-not-a-receipt-field"
                sample["expected"]["criteria"][index]["evidence"][0] = reference
                self.assertTrue(validator.validate_against_schema(reference, self.RECEIPT_ITEM, "unknown-receipt-field"))
                self.assert_rejected(sample, index, 0, ["textDigest"])

    def test_optional_positions_do_not_bypass_real_source_and_quote_checks(self):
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

    def test_frozen_samples_keep_the_real_validation_path(self):
        for name, original in self.bundle["samples"].items():
            with self.subTest(sample=name):
                self.assert_valid(copy.deepcopy(original))


if __name__ == "__main__":
    unittest.main()
