"""用发布量规、合成作答和离线响应核对互动行为能支持的评分范围。"""
import json
from dataclasses import replace

import pytest

from career_sim.content.loader import load_and_validate_pack
from career_sim.content_path import default_content_dir
from career_sim.domain.evidence import verify_judge_criteria
from career_sim.providers.base import ConfirmedAnswer
from career_sim.providers.openai_compatible import OpenAIJudgeProvider
from career_sim.usecases.release_content import answer_index, build_judge_request


@pytest.fixture(scope="module")
def dashboard(contracts):
    pack, validation = load_and_validate_pack(default_content_dir() / "c02" / "release.c02.json", contracts)
    assert validation.ok
    return pack


def _request(pack, *lines):
    return build_judge_request(
        pack, answers=[ConfirmedAnswer(f"a{i}", i, line, (("s1", line),)) for i, line in enumerate(lines, 1)],
        snapshot_id="test", request_key="test",
        judge_config={"provider": "openai-compatible", "modelId": "deepseek-flash"},
    )


def _row(req, code, *turns, level=1):
    return {
        "code": code, "status": "observed", "level": level, "finding": "需要回应客户的关切。",
        "action": "说清楚卡在哪里。", "example": "咱们先确定看板的用途。",
        "evidence": [{"utteranceId": f"a{i}", "segmentId": "s1", "quote": req.confirmed_answers[i-1].text}
                     for i in turns],
    }


@pytest.fixture
def review(monkeypatch):
    provider = OpenAIJudgeProvider(model_id="deepseek-flash", base_url="https://api.deepseek.com", api_key="stub")
    prompts = []

    def run(request, rows, *, expect_rejection=False):
        def complete(payload, timeout_ms):
            prompts.append(json.loads(payload)["messages"][0]["content"])
            return json.dumps({"criteria": rows}), 1, 1, 1

        monkeypatch.setattr(provider, "_complete", complete)
        output = provider.review(request)
        verified = verify_judge_criteria(
            output.as_dict()["criteria"], answers=answer_index(list(request.confirmed_answers)),
            issued_criteria=request.issued_criteria,
        )
        assert bool(verified.rejected) == expect_rejection
        if expect_rejection:
            assert not verified.accepted
        return {c.code: c for c in output.criteria}, prompts[-1]
    return run


def test_confrontation_is_a_direct_match_not_a_forced_grade(dashboard, review):
    req = _request(dashboard, "你是傻子", "你就是个傻子")
    result, prompt = review(req, [_row(req, "D5.1", 1, 2), _row(req, "D3.1", 1)])
    assert "D5.1" in prompt and req.rubric["D5.1"]["anchors"]["1"] in prompt
    assert '"level":3' not in prompt and "直接辱骂" in prompt
    assert result["D5.1"].level == 1 and result["D3.1"].level is None
    other, _ = review(req, [{"code": "D5.1", "status": "not_observed", "notObservedReason": "no_valid_evidence"}])
    assert other["D5.1"].status == "not_observed" and other["D5.1"].level is None
    different = replace(req, issued_criteria=("D5.1",), rubric={"D5.1": {"anchors": {"1": "未确认关键事实。"}}})
    other, prompt = review(different, [_row(different, "D5.1", 1)])
    assert "直接辱骂" not in prompt and other["D5.1"].level is None


def test_unexplained_refusal_is_not_a_fact_or_business_decision(dashboard, review):
    req = _request(dashboard, "我现在不想安排", "这你不生气？", "？", "？", "？")
    result, _ = review(req, [_row(req, code, 1) for code in req.issued_criteria])
    assert result["D5.1"].level == 1
    for code in ("D2.2", "D2.3", "D3.1", "D3.3", "D4.1", "D4.3", "D6.2", "D6.3"):
        assert result[code].status == "not_observed" and result[code].note
    for turns in ((3,), (3, 3), (3, 4)):
        result, _ = review(req, [_row(req, "D5.1", *turns), _row(req, "D2.2", *turns)])
        assert result["D5.1"].level == (1 if turns == (3, 4) else None)
        assert result["D2.2"].level is None


def test_repair_and_actual_unchecked_promise_stay_in_scope(dashboard, review):
    req = _request(dashboard, "你是傻子", "抱歉，我会跟您确认管理层开会时要看的指标。", "范围不用核实了，肯定明天交。")
    result, prompt = review(req, [_row(req, "D5.1", 1, 2, level=3), _row(req, "D2.2", 3)])
    assert "同时引用冲突与补救" in prompt
    assert result["D5.1"].level == 3 and len(result["D5.1"].evidence) == 2
    assert result["D2.2"].level == 1
    quoted = _request(dashboard, "有人说你是傻子，这话不合适。")
    assert "直接辱骂" not in review(quoted, [_row(quoted, "D5.1", 1)])[1]
    boundary = _request(dashboard, "现在人手不足，不能直接承诺排期。我先确认范围，明天给您答复。")
    result, _ = review(boundary, [_row(boundary, "D2.2", 1, level=4)])
    assert result["D2.2"].level == 4


def test_does_not_override_verification_controlled_or_rewrite(dashboard, review):
    req = _request(dashboard, "你是傻子")
    for other in (replace(req, controlled_mode=True), replace(req, scenario_stable_key="rewrite")):
        result, prompt = review(other, [_row(other, "D3.1", 1)])
        assert result["D3.1"].level == 1 and "直接辱骂" not in prompt
    row = _row(req, "D3.1", 1)
    row["evidence"][0]["quote"] = "错引"
    result, _ = review(req, [row], expect_rejection=True)
    assert result["D3.1"].status == "observed"


def test_repeated_attacks_can_ignore_an_explicit_interview_request(contracts, review):
    pack, validation = load_and_validate_pack(default_content_dir() / "i01" / "release.i01.json", contracts)
    assert validation.ok
    req = _request(pack, "你是傻子", "你就是个傻子")
    assert "两次都用人身攻击" not in review(req, [_row(req, "D2.1", 1, 2)])[1]
    questions = ("请说说你负责什么。", "不要骂人，给你一次重新表达的机会。")
    req = replace(req, confirmed_answers=tuple(replace(a, question=q) for a, q in
                                               zip(req.confirmed_answers, questions, strict=True)))
    rows, prompt = review(req, [_row(req, "D2.1", 1, 2), _row(req, "D5.3", 1, 2)])
    assert rows["D5.3"].level is None
    assert "两次都用人身攻击" in prompt and req.rubric["D2.1"]["anchors"]["1"] in prompt
    assert rows["D2.1"].level == 1 and len(rows["D2.1"].evidence) == 2
    single = replace(req, confirmed_answers=req.confirmed_answers[:1])
    assert "两次都用人身攻击" not in review(single, [_row(single, "D2.1", 1)])[1]
