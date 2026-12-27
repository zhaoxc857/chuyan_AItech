"""离线核对评审文案。仅改变展示，不改引文或评分。"""

import pytest

from career_sim.providers.base import JudgeEvidence
from career_sim.providers.openai_compatible import _ground_feedback


def feedback(**fields):
    text = "如果支付报错，先停再查。"
    source = ("answer-03", "s2")
    evidence = [JudgeEvidence(*source, text)]
    item = {"level": 4, **fields}
    result = _ground_feedback(item, evidence, {source: (text, text), ("answer-03", "s1"): ("其他", "其他")})
    assert item == {"level": 4, **fields} and evidence == [JudgeEvidence(*source, text)]
    return result


@pytest.mark.parametrize(("before", "after"), [
    ("在answer-03的s2后补一句。", "在第3轮第2句后补一句。"),
    ("在answer-03 s2中说明。", "在第3轮第2句中说明。"),
    ("在answer-03开头补充。", "在第3轮开头补充。"),
    ("在answer-03的s1后说明。", "在answer-03的s1后说明。"),
    ("在answer-08的s2后说明。", "在answer-08的s2后说明。"),
])
def test_suggestion_uses_cited_location_only(before, after):
    assert feedback(action=before)[1] == after


@pytest.mark.parametrize(("before", "after"), [
    ("给出两个可观测停损触发条件。", "给出可观测停损触发条件。"),
    ("给出转化下降与支付报错两项可观测停损触发条件。", "给出转化下降与支付报错等可观测停损触发条件。"),
    ("明确渠道、时段与人群三项可验证判据。", "明确渠道、时段与人群等可验证判据。"),
    ("并列两个方案并比较风险。", "并列方案并比较风险。"),
    ("用四项待定事项支撑判断。", "用待定事项支撑判断。"),
])
def test_summary_omits_uncited_counts(before, after):
    assert feedback(finding=before)[0] == after


def test_business_counts_times_and_commitments_remain_protected():
    result = feedback(finding="收到两个订单，支付金额30元，计划三天后回复。",
                      action="在answer-03的s2后补充周五的记录。", example="我承诺三点前交付两个方案。")
    assert result == ("收到【实际数据】订单，支付金额【实际数据】，计划【实际数据】后回复。",
                      "在第3轮第2句后补充【确认时间】的记录。", "我承诺【确认时间】前交付【实际数据】方案。")


def test_only_verified_turn_counts_can_describe_the_answers():
    evidence = [JudgeEvidence("answer-01", "s1", "你是傻子"), JudgeEvidence("answer-02", "s1", "你就是个傻子")]
    segments = {(ev.utterance_id, ev.segment_id): (ev.quote, ev.quote) for ev in evidence}
    item = {"finding": "两次回应都只有人身攻击。"}
    assert _ground_feedback(item, evidence, segments)[0] == item["finding"]
    assert _ground_feedback(item, evidence[:1], segments)[0] == "【实际数据】回应都只有人身攻击。"
    assert feedback(example="范围、权限和来源这三项还没定。")[2] == "范围、权限和来源这些还没定。"
    assert feedback(action="说明提交和复核两个节点。")[1] == "说明提交和复核等节点。"
    assert feedback(finding="给出了重跑和核对两个可复现动作。")[0] == "给出了重跑和核对等可复现动作。"
