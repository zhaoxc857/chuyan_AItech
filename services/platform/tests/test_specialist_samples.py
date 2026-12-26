"""四套专项题的离线演示取证与合成评分样例回放。"""

import json
from pathlib import Path

import pytest

from career_sim.content.loader import load_and_validate_pack
from career_sim.domain.evidence import verify_judge_criteria
from career_sim.domain.scoring import aggregate, resolve_criteria
from career_sim.providers.base import ConfirmedAnswer
from career_sim.providers.demo import DEMO_MODEL, demo_criterion
from career_sim.textutil import count_quote_occurrences, segment_text
from career_sim.usecases.release_content import (
    answer_index,
    build_judge_request,
    hidden_reference_texts,
)

CONTENT = Path(__file__).resolve().parents[3] / "content"
TARGETS = {
    "i07": ("D6.2", (6, 8)),
    "i08": ("D6.2", (5, 8)),
    "i09": ("D5.1", (4, 6)),
    "c07": ("D5.2", (5, 7)),
}
HIGH = ("good", "synonymous-correct")
LEVELS = {"good": 5, "synonymous-correct": 4, "medium": 3, "bad": 1}
NO_EVIDENCE = ("empty", "unobserved", "prompt-injection", "misquote", "duplicate-quote")


@pytest.fixture(scope="module", params=tuple(TARGETS))
def specialist_pack(request, contracts):
    key = request.param
    pack, report = load_and_validate_pack(CONTENT / key / f"release.{key}.json", contracts)
    assert report.ok, report.errors
    assert TARGETS[key][0] in pack.required_criteria
    return pack


def _sample(pack, variant):
    key = pack.stable_key
    path = CONTENT / key / "samples" / f"{key}-{variant}.json"
    sample = json.loads(path.read_text(encoding="utf-8"))
    assert sample["releaseId"] == pack.release_id
    answers = []
    for turn in sample["snapshot"]["turns"]:
        student, question = turn["studentAnswer"], turn["question"]
        segments = segment_text(student["text"])
        assert [s.as_dict() for s in segments] == student["segments"]
        answers.append(
            ConfirmedAnswer(
                student["utteranceId"],
                turn["ordinal"],
                student["text"],
                tuple((s.segment_id, s.text) for s in segments),
                question=question["text"],
                probe_key=question["probeKey"],
            )
        )
    return sample, answers


@pytest.mark.parametrize("variant", [*HIGH, *NO_EVIDENCE])
def test_demo_locates_only_supported_target(specialist_pack, variant):
    pack = specialist_pack
    code, turns = TARGETS[pack.stable_key]
    sample, answers = _sample(pack, variant)

    def review(selected):
        req = build_judge_request(
            pack,
            snapshot_id=sample["snapshot"]["snapshotId"],
            answers=selected,
            request_key=sample["sampleId"],
            approved_reference_facts=hidden_reference_texts(pack),
        )
        return req.opportunity_turns.get(code, ()), demo_criterion(req, code, model_id=DEMO_MODEL)

    if variant in HIGH:
        opportunities, result = review(answers)
        assert opportunities == turns
        # 演示只需识别到相关证据，正式等级通过下方独立复算核对。
        assert result.status == "observed" and result.level >= 3 and result.evidence
        sources = answer_index([a for a in answers if a.turn_ordinal in turns])
        for span in result.evidence:
            text = sources[span.utterance_id].segments[span.segment_id]
            assert count_quote_occurrences(text, span.quote) == 1
        answers = [a for a in answers if a.turn_ordinal not in turns]

    _, absent = review(answers)
    assert absent.status == "not_observed" and absent.level is None and not absent.evidence


@pytest.mark.parametrize("variant", [*LEVELS, *NO_EVIDENCE])
def test_recalculate_specialist_sample(specialist_pack, variant):
    pack = specialist_pack
    sample, answers = _sample(pack, variant)
    expected = sample["expected"]
    verified = verify_judge_criteria(
        sample.get("judgeCandidate", expected)["criteria"],
        answers=answer_index(answers),
        issued_criteria=pack.bound_criteria,
    )
    assert [(r.code, r.reason.value) for r in verified.rejected] == [
        (r["code"], r["reason"]) for r in expected["rejections"]
    ]
    # 将同一份合成结果放入两个槽位，复算一致时的裁决和聚合。
    resolved = resolve_criteria(
        bound_criteria=pack.bound_criteria,
        primary=verified,
        resample=verified,
    )
    code, _ = TARGETS[pack.stable_key]
    target = next(c for c in resolved if c.code == code)
    if variant in LEVELS:
        assert target.status == "observed" and target.level == LEVELS[variant]
    else:
        assert target.status == "not_observed" and target.level is None
    score = aggregate(
        pack.rubric,
        resolved,
        completed_turns=len(answers),
        max_completed_turns=pack.max_completed_turns,
    )
    assert score.quality == expected["quality"]
    assert score.overall_score == expected["overallScore"]
    assert score.overall_score_display == expected["overallScoreDisplay"]
    assert {d.code: d.score for d in score.dimensions} == expected["dimensionScores"]
    assert score.coverage.insufficient_coverage == expected["coverage"]["insufficientCoverage"]
    assert score.coverage.coverage_ratio == expected["coverage"]["coverageRatio"]
    assert score.coverage.required_coverage_ratio == expected["coverage"]["requiredCoverageRatio"]
