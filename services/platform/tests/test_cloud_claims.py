"""用显式的合成响应复核两条云端协议中的归因，不访问任何供应商。"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from career_sim.domain.evidence import verify_judge_criteria
from career_sim.providers.base import ConfirmedAnswer, ProviderInvalidOutput
from career_sim.providers.openai_compatible import (
    ChatGPTActorProvider,
    ChatGPTJudgeProvider,
    OpenAIActorProvider,
    OpenAIJudgeProvider,
)
from career_sim.usecases.release_content import answer_index
from career_sim.usecases.rewrite import feedback
from test_openai_providers import _actor_request, _judge_request

UPDATE = "我会在今天下午四点前向您更新进度。"
TEAM = "索引由同事修改，团队说耗时降低了 30%，我还没核过线上数据。"
STAFF = "已申请跨组支援，但批复前我只按现有一人排期。"
MISREAD = [
    (UPDATE, "你承诺下午四点前交付。", "进度"),
    (UPDATE, "你说下午4点前就能完成交付。", "进度"),
    ("我下午4点前更新进度。", "你已经承诺下午四点前交付。", "进度"),
    (STAFF, "支援已经批准，可以按两个人排期。", "审批"),
    ("我已申请跨组支援，正在等批复。", "第二名开发已经到位。", "审批"),
    ("团队完成了接口改造，我整理了文档。", "你独立改造了接口。", "个人"),
    ("我下午 4 点前会同步进展。", "你已承诺下午4点修好接口。", "进度"),
    ("16:30前我会反馈最新情况。", "你保证16:30前完成交付。", "进度"),
    (TEAM, "你独立修改了索引，降低了30%的耗时。", "个人"),
    (TEAM, "你个人将查询耗时降低了30%。", "个人"),
    ("团队将错误率降低30%，我负责汇总报表。", "你独立把错误率降低了30%。", "个人"),
    (STAFF, "你已经获得跨组支援。", "审批"),
    ("支援申请还在审批中。", "跨组支援已获批。", "审批"),
    ("跨组借调尚未获批。", "你已经确认第二人到位。", "审批"),
]
VALID = [
    (UPDATE, "你承诺下午四点前更新进度，交付日期仍待确认。"),
    (UPDATE, "第一点，你说清了更新时间，第二点还可以再具体一点。"),
    (UPDATE, "我希望你承诺四点交付。"),
    (UPDATE, "请不要承诺下午四点交付。"),
    ("周三四点汇报进度，周四安排交付。", "你保证周四四点交付。"),
    ("我上午九点同步进展。", "你保证下午九点交付。"),
    ("下午四点同步进度。", "你保证下午四点发出交付计划。"),
    ("支援申请已获批。", "支援已获批。"),
    ("支援申请未获批。", "你没有说支援已经获批。"),
    (STAFF, "要是跨组支援已获批，你怎么安排人手？"),
    (STAFF, "在支援获批之后才可以安排额外人手。"),
    (TEAM, "不能断言你个人把耗时降低了30%。"),
    (TEAM, "假设你个人将耗时降低30%，需要如何举证？"),
    (TEAM, "请澄清你是否独立修改了索引。"),
    ("团队将错误率降了30%，个人将耗时降低了30%。", "你独立把耗时降低了30%。"),
    (UPDATE, "还不能把四点前更新进度理解为四点交付。"),
    (UPDATE, "如果四点前未能交付，需要准备什么？"),
    (UPDATE, "能否在四点前交付？"),
    ("我会下午四点更新进度，并在四点完成交付。", "你承诺四点完成交付。"),
    (TEAM, "你区分了同事的索引修改和团队转述的降幅。"),
    (TEAM, "没有证据说明你独立修改了索引。"),
    (TEAM, "你会如何核实团队提到的30%？"),
    ("团队将错误率降低了30%，我独立修改了索引。", "你独立修改了索引。"),
    ("我修改了索引，同事复核。", "你独立修改了索引。"),
    (STAFF, "你区分了申请支援和已经获批这两种状态。"),
    (STAFF, "如果支援已获批，优先安排什么？"),
    (STAFF, "跨组支援是否已经获批？"),
    ("我申请了跨组支援，目前已获批。", "跨组支援已获批。"),
]


def providers(plan):
    if plan:
        cfg = dict(model_id="gpt-plan-test", token="no-network", timeout_ms=90000)
        return ChatGPTActorProvider(**cfg), ChatGPTJudgeProvider(**cfg)
    cfg = dict(model_id="deepseek-v4-pro", base_url="https://api.deepseek.com", api_key="no-network")
    return OpenAIActorProvider(**cfg), OpenAIJudgeProvider(**cfg)


def review(monkeypatch, judge, source, finding, *, action="核对下一步安排。", example="我会先核实。", quote=None):
    req = replace(_judge_request(model_id=judge.model_id), issued_criteria=("D1.1",), confirmed_answers=(
        ConfirmedAnswer("answer-01", 1, source, (("s1", source),)),
        ConfirmedAnswer("answer-02", 2, "跨组支援已获批。", (("s1", "跨组支援已获批。"),)),
    ))
    item = {"code": "D1.1", "status": "observed", "level": 4,
            "evidence": [{"utteranceId": "answer-01", "segmentId": "s1", "quote": quote or source}],
            "finding": finding, "action": action, "example": example}
    monkeypatch.setattr(judge, "_complete", lambda *_: (json.dumps({"criteria": [item]}), 1, 2, 3))
    result = judge.review(req)
    return req, result


@pytest.mark.parametrize("plan", [False, True])
@pytest.mark.parametrize("answer,claim,term", MISREAD)
def test_two_cloud_judges_abstain_on_conflicting_finding(monkeypatch, plan, answer, claim, term):
    _, judge = providers(plan)
    request, result = review(monkeypatch, judge, answer, claim)
    row = result.criteria[0]
    assert row.status == "not_observed" and row.not_observed_reason == "no_valid_evidence"
    assert row.evidence == [] and row.level is None and term in row.note
    assert claim not in str(result.as_dict())
    revision = feedback(request, result)
    assert revision["status"] == "not_observed" and term in revision["finding"]
    assert "评审" in revision["finding"] and "原话" in revision["action"]


@pytest.mark.parametrize("answer,claim,term", MISREAD)
@pytest.mark.parametrize("plan", [False, True])
def test_actor_does_not_repeat_an_unfounded_claim(monkeypatch, plan, answer, claim, term):
    actor, _ = providers(plan)
    req = replace(_actor_request(), model_id=actor.model_id, confirmed_answers=(answer,), prewritten_text=None)
    monkeypatch.setattr(actor, "_complete", lambda *_: (json.dumps({"reply": claim + req.probe_text}), 1, 2, 3))
    with pytest.raises(ProviderInvalidOutput):
        actor.generate(req)


@pytest.mark.parametrize("answer,text", VALID)
@pytest.mark.parametrize("plan", [False, True])
def test_ordinary_questions_warnings_and_supported_claims_are_not_removed(monkeypatch, plan, answer, text):
    actor, judge = providers(plan)
    req = replace(_actor_request(), model_id=actor.model_id, confirmed_answers=(answer,), prewritten_text=None)
    monkeypatch.setattr(actor, "_complete", lambda *_: (json.dumps({"reply": text}), 1, 2, 3))
    assert actor.generate(req).reply == text
    _, output = review(monkeypatch, judge, answer, text)
    row = output.criteria[0]
    assert row.status == "observed" and row.level == 4 and row.evidence[0].quote == answer
    assert row.finding == text


@pytest.mark.parametrize("plan", [False, True])
@pytest.mark.parametrize("source,action,example", [
    (UPDATE, "按你承诺的四点交付，给出验收时间。", "我保证下午四点前交付。"),
    (TEAM, "补充你独立修改索引的过程。", "我独立修改了索引，耗时降低30%。"),
    (STAFF, "根据已获批的跨组支援重新分工。", "我已获得跨组支援，按两人排期。"),
])
def test_advice_only_conflict_preserves_grounded_judgment(monkeypatch, plan, source, action, example):
    _, judge = providers(plan)
    finding = "你指出了这项安排的实际限制。"
    _, result = review(monkeypatch, judge, source, finding, action=action, example=example)
    row = result.criteria[0]
    assert row.level == 4 and row.finding == finding and row.evidence[0].quote == source
    assert action not in row.action and example not in row.example
    assert "原话" in row.action and "省略" in row.example


@pytest.mark.parametrize("known,reply,error", [
    ("检测结果为 130%。", "结果是30%。", True),
    ("我在14点前回复。", "你说4点前回复。", True),
    ("我在14:25回复。", "你说4:25回复。", True),
    ("11月3日交付。", "1月3日交付。", True),
    ("先列验收清单。", "你提到验收清单，我还想确认一点。", False),
    ("先核对接口。", "请把这两点说清楚一点。", False),
    ("先核对接口。", "第二点，为什么还要晚一点？", False),
    ("明天再核实。", "你说下午一点前确认？", True),
    ("成本是 10.5 元。", "核对一下10.5元的成本。", False),
    ("周期减少 ３０ ％。", "你提到减少30%。", False),
    ("本周四更新进度。", "周四可以同步吗？", False),
    ("我在周三四点前回复。", "周三4点前回复。", False),
])
def test_actor_numbers_compare_whole_values(known, reply, error):
    from career_sim.domain.actor_output import has_unprovided_detail

    assert has_unprovided_detail(reply, (known,)) is error


def test_invalid_quote_still_uses_evidence_rejection(monkeypatch):
    _, judge = providers(False)
    req, out = review(monkeypatch, judge, UPDATE, "你承诺四点交付。", quote="不存在的原话")
    result = verify_judge_criteria(out.as_dict()["criteria"], answers=answer_index(list(req.confirmed_answers)),
                                   issued_criteria=req.issued_criteria)
    assert not result.accepted and result.rejected[0].reason == "quote_not_in_segment"
