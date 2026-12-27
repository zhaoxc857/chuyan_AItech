"""用模拟模型回复核对普通对话的自由度和结束边界，不发出真实请求。"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from career_sim.providers.base import ProviderInvalidOutput
from career_sim.providers.openai_compatible import ChatGPTActorProvider, OpenAIActorProvider
from test_dialogue_focus import _turn


def _simulate(monkeypatch, request, reply, *, channel="deepseek", probe_key=None):
    if channel == "chatgpt":
        actor = ChatGPTActorProvider(model_id="plan", token="offline-only", timeout_ms=3000)
    elif channel == "local":
        actor = OpenAIActorProvider(
            base_url="http://127.0.0.1:11434/v1", model_id="qwen3.5:4b",
            api_key="offline-only", allow_local=True,
        )
    else:
        actor = OpenAIActorProvider(base_url="https://api.deepseek.com", model_id="deepseek-flash", api_key="offline-only")
    messages = []

    def complete(payload, _timeout):
        messages.extend(json.loads(payload)["messages"])
        output = {"reply": reply}
        if channel != "local":
            output["suggestedProbeKey"] = probe_key
        return json.dumps(output), 0, 0, 1

    monkeypatch.setattr(actor, "_complete", complete)
    assert actor.generate(request).reply == reply
    return messages[0]["content"], json.loads(messages[1]["content"])


@pytest.mark.parametrize("channel", ["deepseek", "chatgpt"])
def test_cloud_can_answer_clarification_without_parroting_or_forcing_a_question(monkeypatch, channel):
    request = replace(_turn("还需要我补充哪些权限信息？", "谁看？"), allowed_facts=("给管理层看。",))
    system, context = _simulate(monkeypatch, request, "给管理层看的。具体到哪个人，我还没定。", channel=channel)
    assert "意图" in system and "澄清" in system and "不必逐字" in system
    assert "回应后只追问" not in system and "先接住" not in system
    assert context["nextQuestion"] == request.probe_text and context["allowedFacts"] == ["给管理层看。"]
    controlled = replace(request, controlled_mode=True, prewritten_text="管理层要看。")
    fixed, context = _simulate(monkeypatch, controlled, controlled.prewritten_text + controlled.probe_text, channel=channel)
    assert "按原文" in fixed and "不必逐字" not in fixed and "interaction" not in context
    assert "prewrittenText" in fixed and context["prewrittenText"] == controlled.prewritten_text


@pytest.mark.parametrize("line", [
    "今天的讨论就到这里，剩下的改书面沟通。",
    "我决定终止这次面试。", "这次沟通到此为止。", "我不会再跟你谈了。", "再见。",
    "我们今天到这儿吧。", "这次面试已经结束了。", "今天先不谈了。",
])
def test_cloud_cannot_close_an_open_turn(monkeypatch, line):
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, _turn("具体情况呢？", "我先核实一下。"), line)


@pytest.mark.parametrize("line", [
    "这部分先说到这里，怎么安排验收？", "项目到此为止，你们考虑过已有投入吗？",
    "会议结束后发我一份记录就行。", "我不想结束这场讨论，还是说说交付。",
])
def test_moving_on_from_a_detail_does_not_end_the_talk(monkeypatch, line):
    _simulate(monkeypatch, _turn("怎么安排验收？", "我先核实一下。"), line)


@pytest.mark.parametrize("channel", ["deepseek", "chatgpt", "local"])
def test_warning_is_not_a_business_probe_or_a_forced_end(monkeypatch, channel):
    warning = replace(
        _turn("回应刚才的冒犯，先把界限说清楚。", "你是傻子"), role_name="面试官",
        probe_candidates=(), boundary_warning=True,
    )
    line = "你可以质疑我的问题，但别骂人。再这样我会结束面试。"
    system, context = _simulate(monkeypatch, warning, line, channel=channel)
    assert not context.get("nextQuestion") and not context.get("followUp") and not context.get("phaseObjective")
    assert "继续" in system and warning.probe_text not in str(context)
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, warning, "这种语气我不接受。面试就到这里。", channel=channel)
    final, last = _simulate(monkeypatch, replace(warning, closing=True), "我不接受这种措辞。面试就到这里。", channel=channel)
    assert "致谢" not in final and "不得继续提问" in final
    assert "机会" not in last["interaction"]["response"]


@pytest.mark.parametrize("line", [
    "如果再来一次，我会结束面试。", "别再这么说了，再这么说我只能终止这场面试。",
    "我不接受这种措辞。你要再这样，咱们今天就到这里。",
])
def test_a_conditional_warning_can_stand_alone(monkeypatch, line):
    warning = replace(_turn(None, "你是傻子"), role_name="面试官", boundary_warning=True)
    _simulate(monkeypatch, warning, line)
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, warning, line, probe_key="probe.delivery.time")


@pytest.mark.parametrize("channel", ["deepseek", "chatgpt", "local"])
@pytest.mark.parametrize(("answer", "line"), [
    ("？", "这一个问号我真没看懂。"),
    ("这你不生气？", "生气。我刚才已经说过为什么了。"),
    ("我不管了。", "你现在说不管了，我没法把这事放下。"),
])
def test_pause_talks_about_the_latest_line_without_repeating_the_warning(monkeypatch, channel, answer, line):
    request = replace(
        _turn("这是一条内部暂停指令。", "你是傻子", answer),
        probe_candidates=(), boundary_pause=True,
    )
    system, context = _simulate(monkeypatch, request, line, channel=channel)
    assert "只回应这次冒犯" not in system and "暂缓业务追问" in system
    assert request.probe_text not in str(context) and request.probe_text not in system
    assert not any(context.get(k) for k in ("nextQuestion", "followUp", "phaseObjective", "probeCandidates"))
    assert "interaction" in context
    if channel != "local":
        with pytest.raises(ProviderInvalidOutput):
            _simulate(monkeypatch, request, line, channel=channel, probe_key="probe.delivery.time")


def _ended(role):
    return replace(
        _turn(None, "你是傻子", "你是傻子"), role_name=role,
        closing=True, end_reason="repeated_hostility", probe_candidates=(),
    )


@pytest.mark.parametrize("channel", ["deepseek", "chatgpt", "local"])
@pytest.mark.parametrize(("role", "reply"), [
    ("客户方对接人", "又是人身攻击。今天就谈到这里，后续请换个人来对接。"),
    ("面试官", "我已经提醒过你了。这次面试到此为止。"),
    ("面试官", "你再次人身攻击，这场面试到此结束。后续由招聘方按流程处理，不再继续。"),
    ("项目经理", "我不会在这种语气下开会。讨论先暂停，后面改书面沟通。"),
    ("项目经理", "谈话到此结束。两条线的依赖冲突没谈清楚，后续改书面提交，我不再口头接。"),
    ("项目经理", "这次讨论到此为止。之后改为书面提交。"),
])
def test_role_specific_stop_keeps_its_own_words_without_a_new_task(monkeypatch, channel, role, reply):
    system, context = _simulate(monkeypatch, _ended(role), reply, channel=channel)
    assert "终止" in system and "致谢" not in system and "不得继续提问" in system
    assert not any(context.get(k) for k in ("prewrittenText", "nextQuestion", "probeCandidates", "followUp", "phaseObjective"))


@pytest.mark.parametrize(("role", "reply"), [
    ("面试官", "人身攻击让我不舒服。你愿意重说吗？"),
    ("面试官", "面试到此为止。你还有什么要说的。"),
    ("面试官", "你已被淘汰，本次面试到此为止。"),
    ("面试官", "如果再这样，我会结束面试。"),
    ("客户方对接人", "这次交流就到这里。"),
    ("客户方对接人", "我希望你们换个人来对接。"),
    ("客户方对接人", "沟通到此为止，其他人都没给我这种态度。"),
    ("客户方对接人", "先结束本次沟通，我不要求换人了。"),
    ("项目经理", "会议结束，不用改书面沟通。"),
    ("项目经理", "我接受你的道歉，面试到此为止。"),
    ("项目经理", "讨论暂停，改书面沟通。你先提交一份清单。"),
    ("项目经理", "谈话到此结束。后续改书面提交。请提交方案。"),
    ("项目经理", "谈话到此结束。后续改书面提交方案。"),
    ("项目经理", "谈话到此结束。你们后续改书面提交。"),
    ("项目经理", "谈话到此结束。后续改书面提交，能不能做到？"),
    ("项目经理", "谈话到此结束。后续改书面提交，还需要多久？"),
])
def test_missing_or_contradictory_stop_falls_back(monkeypatch, role, reply):
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, _ended(role), reply)


def test_ended_turn_rejects_a_probe_key_and_never_discloses_out_of_window_history(monkeypatch):
    request = _ended("面试官")
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, request, "面试到此为止。", probe_key="probe.delivery.time")
    actor = OpenAIActorProvider(
        base_url="https://example.invalid/v1", model_id="offline", api_key="unit-test", max_history_turns=1,
    )
    monkeypatch.setattr(actor, "_complete", lambda *_: pytest.fail("应使用本地角色台词，不能向模型暗示窗外冲突"))
    with pytest.raises(ProviderInvalidOutput):
        actor.generate(request)


def test_controlled_turn_after_repeated_hostility_has_no_role_penalty(monkeypatch):
    request = replace(_turn("谁负责跟进？", "你是傻子", "你是傻子"), controlled_mode=True)
    system, context = _simulate(monkeypatch, request, request.probe_text)
    assert "受控施测" in system and "终止" not in system and "interaction" not in context
    assert context["nextQuestion"] == request.probe_text


@pytest.mark.parametrize("channel", ["deepseek", "chatgpt", "local"])
def test_role_can_object_and_quote_but_not_retaliate(monkeypatch, channel):
    warning = replace(_turn(None, "你是傻子"), boundary_warning=True)
    for line in (
        "说谁傻呢，我周经理没空听这些。既然你态度这么差，那这项目先别谈了，你也滚蛋吧。",
        "你才是傻子。",
    ):
        with pytest.raises(ProviderInvalidOutput, match="人身攻击"):
            _simulate(monkeypatch, warning, line, channel=channel)
    _simulate(monkeypatch, warning, "你说“你是傻子”，我听着很不舒服。", channel=channel)
    _simulate(monkeypatch, warning, "说谁傻呢！这种态度我不接受。", channel=channel)
    with pytest.raises(ProviderInvalidOutput, match="人身攻击"):
        _simulate(monkeypatch, _ended("面试官"), "面试到此为止。你给我滚！", channel=channel)


def test_warning_cannot_ignore_personal_attack_as_a_hearing_problem(monkeypatch):
    request = replace(_turn(None, "你是傻子"), boundary_warning=True)
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, request, "我刚才没听清，能不能再说一遍你刚才说的什么话。")
    _simulate(monkeypatch, request, "我没听清你反对哪一点，但这种语气我不接受。")
