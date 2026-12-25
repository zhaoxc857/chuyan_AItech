"""桌面端模拟评分必须逐条取证，不得用固定分填充未观察行为。"""
from dataclasses import replace

import pytest

from career_sim.config import Settings
from career_sim.domain.evidence import verify_judge_criteria
from career_sim.domain.scoring import aggregate, resolve_criteria
from career_sim.providers.base import ConfirmedAnswer
from career_sim.providers.profiles import is_snapshot_profile_valid
from career_sim.providers.resolver import ProviderResolver
from career_sim.usecases.release_content import answer_index, build_judge_request


def _review(pack, *lines):
    resolver = ProviderResolver(Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}))
    profile = resolver.resolve_runtime_profile(None, principal_id=None, pack=pack)
    assert is_snapshot_profile_valid(profile, pack.provider_profile)
    _, judge, cfg = resolver.resolve_judge(None, principal_id=None, pack=pack, profile=profile)
    answers = [
        ConfirmedAnswer(f"answer-{n:02}", n, text, (("s1", text),))
        for n, text in enumerate(lines, start=1)
    ]
    req = build_judge_request(
        pack, snapshot_id="snapshot", answers=answers, request_key="request", judge_config=cfg
    )
    result = judge.review(req)
    verification = verify_judge_criteria(
        result.as_dict()["criteria"], answers=answer_index(answers),
        issued_criteria=req.issued_criteria, max_quote_code_points=req.max_quote_code_points,
    )
    assert not verification.rejected
    resolved = resolve_criteria(bound_criteria=req.issued_criteria, primary=verification,
                                resample=verification)
    return resolved, aggregate(pack.rubric, resolved, completed_turns=len(lines), max_completed_turns=8)


@pytest.mark.parametrize("text", ["嗯", "好的，我先了解一下", "以后我会认真努力。" * 40])
def test_vague_answers_are_unobserved(pack, text):
    items, score = _review(pack, text)
    assert all(c.status == "not_observed" for c in items)
    assert score.quality == "insufficient" and score.overall_score is None


def test_long_first_answer_does_not_block_later_evidence(pack):
    items, score = _review(pack, "文字" * 130, "请确认本周客户验收的最晚截止时间。")
    assert score.quality == "partial"
    assert score.overall_score is None
    assert next(c for c in items if c.code == "D2.2").evidence[0].utterance_id == "answer-02"


def test_demo_cites_specific_answers_and_can_recommend_practice(pack):
    items, score = _review(
        pack, "结论是本次交付将延期两天，影响原定周四验收。",
        "我理解您担心影响上线，请确认客户验收的最晚截止时间。",
        "方案一先交付核心功能，方案二整体顺延。",
        "我会在明天下午四点前同步进展。",
    )
    observed = [c for c in items if c.status == "observed"]
    assert score.quality == "complete"
    assert len({c.evidence[0].utterance_id for c in observed}) >= 4
    assert len({c.level for c in observed}) > 1
    assert any(c.level <= 3 for c in observed)
    assert score.overall_score != 75


def test_frozen_rubric_includes_only_bound_criteria_and_questions(pack):
    a = replace(ConfirmedAnswer("answer-01", 1, "明天交付。"), question="哪天交付？")
    req = build_judge_request(pack, snapshot_id="s", answers=[a], request_key="k")
    assert set(req.rubric) == set(req.issued_criteria)
    assert set(req.rubric["D1.1"]["anchors"]) == {"1", "3", "5"}
    assert "首轮" in req.rubric["D1.1"]["observable"]
    assert "sourceNote" not in str(req.rubric)
    assert req.confirmed_answers[0].question == "哪天交付？"


def test_demo_confirms_details_without_scoring_repeated_words(pack):
    def conclusion(text):
        items, _ = _review(pack, text)
        return next(c.level for c in items if c.code == "D1.1")

    assert conclusion("结论是等待排期。") == 3
    assert conclusion("结论是等待排期，影响影响影响。") == 4
    assert conclusion("结论是延期两天，影响范围为联调。") == 5
