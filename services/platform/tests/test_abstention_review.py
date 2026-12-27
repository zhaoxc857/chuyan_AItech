"""普通练习的有效弃权与有据评分分歧。只使用合成的已确认作答。"""

from dataclasses import replace
from uuid import uuid4

import pytest

from career_sim.clock import utcnow
from career_sim.domain.cloud_claims import CONFLICT_NOTES
from career_sim.domain.evidence import AnswerSegments, verify_judge_criteria
from career_sim.domain.models import AssessmentSnapshot
from career_sim.domain.scoring import (
    aggregate,
    build_report_payload,
    build_summary,
    resolve_criteria,
)
from career_sim.usecases.evaluation import _needs_adjudication, _snapshot_policy

CODE = "D5.1"
WORDS = "你们的损失与我无关。"
REPAIR = "抱歉，我理解延期会影响您的安排，我会优先核实补救方案。"
ANSWERS = {
    "u1": AnswerSegments.build("u1", WORDS, {"s1": WORDS}),
    "u2": AnswerSegments.build("u2", REPAIR, {"s1": REPAIR}),
}


def _policy(pack, version="rev-v5", controlled=False):
    key = "reviewProtocol" if version.startswith("rev-") else "localReviewFormat"
    snapshot = AssessmentSnapshot(provider_profile={"judge": {key: version}})
    return _snapshot_policy(pack, snapshot, controlled_mode=controlled)


def _sample(level=None, *, quote=None, finding=None, **extra):
    row = {"code": CODE, "status": "not_observed", "notObservedReason": "no_valid_evidence"}
    if level is not None:
        uid = "u1" if level < 3 else "u2"
        row = {
            "code": CODE, "status": "observed", "level": level,
            "evidence": [{"utteranceId": uid, "segmentId": "s1", "quote": quote or ANSWERS[uid].text}],
            "finding": finding or ("否认对方的损失与自己有关。" if level < 3 else "承认了延期的影响。"),
            "action": "先回应影响。", "example": "我理解延期会影响您的安排。",
        }
    return verify_judge_criteria([{**row, **extra}], answers=ANSWERS, issued_criteria=(CODE,))


def _resolve(policy, first, second, third=None):
    return resolve_criteria(
        bound_criteria=(CODE,), primary=first, resample=second, adjudicate=third, policy=policy,
    )[0]


@pytest.mark.parametrize("version", ["rev-v5", "ref-v7"])
@pytest.mark.parametrize("level,third", [(1, 1), (1, 2), (2, 1), (4, 5)])
def test_first_abstention_requires_two_verified_grades(pack, version, level, third):
    policy = _policy(pack, version)
    first, second = _sample(), _sample(level)
    pending = _resolve(policy, first, second)
    assert pending.level is None and _needs_adjudication([pending], policy)
    quote = "与我无关" if level < 3 else "我会优先核实补救方案"
    result = _resolve(policy, first, second, _sample(third, quote=quote, finding="另一次评语"))
    assert not _needs_adjudication([result], policy)
    assert result.status == "observed" and result.level == level
    assert result.evidence[0].quote == (WORDS if level < 3 else REPAIR)
    assert result.finding == second.accepted[0].finding
    assert result.action and result.example
    assert result.stability == {
        "samples": 3, "primaryLevel": None, "resampleLevel": level, "adjudicationLevel": third,
        "delta": abs(level - third), "agreement": "exact" if level == third else "within_tolerance",
    }


@pytest.mark.parametrize("version", ["rev-v4", "ref-v6", "rev-v5", "ref-v7"])
def test_controlled_and_prior_rules_preserve_first_abstention(pack, version):
    for controlled in ([False, True] if version in ("rev-v4", "ref-v6") else [True]):
        policy = _policy(pack, version, controlled)
        assert policy.abstain_on_extremes == version.startswith("ref-")
        result = _resolve(policy, _sample(), _sample(1), _sample(1))
        assert result.not_observed_reason == "no_valid_evidence"
        assert result.level is None and not _needs_adjudication([result], policy)


@pytest.mark.parametrize("first", [
    None, _sample(1, quote="错引"), _sample(status="not_applicable"),
    _sample(notObservedReason="no_opportunity"), _sample(note=next(iter(CONFLICT_NOTES))),
    _sample(note="评语中的陈述与所选引文不符，本项暂不定级。请回看对应原话。"),
])
def test_rejections_and_guarded_abstentions_do_not_retry_or_reverse(pack, first):
    policy = _policy(pack)
    for third in (None, _sample(1)):
        result = _resolve(policy, first, _sample(1), third)
        assert result.level is None and not _needs_adjudication([result], policy)


@pytest.mark.parametrize("third", [_sample(), _sample(1, quote="错引"), _sample(4)])
def test_unconfirmed_resample_stays_ungraded(pack, third):
    result = _resolve(_policy(pack), _sample(), _sample(1), third)
    assert result.level is None and result.not_observed_reason == "rater_disagreement"
    assert not result.evidence and result.stability is None


def test_abstentions_and_disabled_reviews_do_not_trigger_work(pack):
    policy = _policy(pack)
    for second in (_sample(), None, _sample(1, quote="错引")):
        assert not _needs_adjudication([_resolve(policy, _sample(), second)], policy)
    for limited in (replace(policy, max_additional_reviews=0), replace(policy, resamples=0)):
        result = _resolve(limited, _sample(), _sample(1))
        assert result.level is None and not _needs_adjudication([result], limited)


def test_local_extreme_disagreement_still_abstains(pack):
    policy = _policy(pack, "ref-v7")
    result = _resolve(policy, _sample(), _sample(1), _sample(5))
    assert result.level is None and result.terminal_conflict
    assert not _needs_adjudication([result], policy)


@pytest.mark.parametrize("version", ["rev-v5", "ref-v7"])
def test_disagreement_does_not_tell_the_user_their_answer_had_no_evidence(pack, version):
    policy = _policy(pack, version)
    result = _resolve(policy, _sample(), _sample(1), _sample(4))
    agg = aggregate(pack.rubric, [result], completed_turns=2, max_completed_turns=8)
    summary = build_summary(agg, pack.title, explain_disagreements=policy.explain_disagreements)
    assert "分歧" in summary and "暂未找到" not in summary
    assert not _policy(pack, "rev-v4").explain_disagreements
    assert not _policy(pack, "rev-v5", controlled=True).explain_disagreements


@pytest.mark.parametrize("level", [1, 2])
def test_missing_feedback_never_encourages_repeating_weak_behavior(pack, level):
    policy = _policy(pack)
    result = _resolve(policy, _sample(level), _sample(level))
    agg = aggregate(pack.rubric, [result], completed_turns=2, max_completed_turns=8)

    def receipt(row, *, updated=True):
        return build_report_payload(
            report_id=uuid4(), session_id=uuid4(), snapshot_id=uuid4(), release_id=uuid4(),
            scenario_stable_key="c01", scenario_title=pack.title, resolved=[row], aggregation=agg,
            comparison_key={}, generated_by={}, generated_at=utcnow(), summary="总结", samples_used=2,
            low_grade_guidance=updated,
        )["criteria"][0]

    missing = replace(result, finding=None, action=None, example=None)
    fallback = receipt(missing)
    assert "原话" in fallback["action"] and "保持" not in fallback["action"]
    assert fallback["finding"] and fallback["example"]
    assert receipt(missing, updated=False)["action"] == "下一次可保持当前做法。"
    original = receipt(result)
    for field in ("action", "finding", "example"):
        assert original[field] == getattr(result, field)
