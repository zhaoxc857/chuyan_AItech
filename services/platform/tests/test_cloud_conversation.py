"""普通云练习的说话人、公开事实与固定披露。所有返回均为本地合成数据。"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from career_sim.providers.base import ProviderInvalidOutput
from career_sim.providers.openai_compatible import OpenAIActorProvider
from test_dialogue_focus import _journey, _turn


def call(monkeypatch, request, output):
    sent = []
    actor = OpenAIActorProvider(
        base_url="https://api.deepseek.com", model_id="deepseek-flash", api_key="offline-only",
    )

    def reply(payload, _timeout):
        sent.extend(json.loads(payload)["messages"])
        return json.dumps(output), 1, 1, 1

    monkeypatch.setattr(actor, "_complete", reply)
    value = actor.generate(replace(request, model_id=actor.model_id))
    return value, sent[0]["content"], json.loads(sent[1]["content"])


def test_history_does_not_mix_up_the_speakers(monkeypatch):
    request = replace(
        _turn(None, "我现在不想安排", "这你不生气？", "？"),
        presented_questions=("那你是有什么顾虑？", "我有点着急。"),
        boundary_pause=True,
    )
    _, system, context = call(monkeypatch, request, {"reply": "光发个问号，我没明白你的意思。"})
    assert "latestAnswer" in system and request.role_stance not in system
    assert context["priorTurns"] == [
        {"question": "", "answer": "我现在不想安排"},
        {"question": "那你是有什么顾虑？", "answer": "这你不生气？"},
    ]
    assert context["latestQuestion"] == "我有点着急。"
    assert context["latestAnswer"] == "？" and context["nextQuestion"] is None


def test_future_statistics_are_absent_from_the_whole_first_request(monkeypatch, contracts):
    request = _journey(contracts, "p05", "我不同意全量上线。")[0]
    assert "3%" in request.role_knowledge_boundary and request.prewritten_text is None
    _, system, context = call(monkeypatch, request, {"reply": "你对这批样本有什么顾虑？"})
    assert "3%" not in system + json.dumps(context, ensure_ascii=False)
    assert "项目经理" in system


def test_cloud_disclosure_preserves_approved_text_and_responds_to_answer(monkeypatch):
    disclosure = "我们希望周五先试用核心流程。"
    request = replace(_turn("能先交哪些？", "您最晚哪天必须试用？"), prewritten_text=disclosure)
    extra = "我还想知道这次联调会卡住哪一步。"
    result, system, context = call(monkeypatch, request, {"afterDisclosure": extra})
    assert result.reply == disclosure + extra == result.raw["reply"]
    assert "afterDisclosure" in system and "afterDisclosure" in context["outputContract"]
    assert context["maxReplyChars"] + len(disclosure) == request.max_reply_chars
    for bad in [
        {"afterDisclosure": disclosure + extra}, {"afterDisclosure": "  "},
        {"afterDisclosure": extra, "reply": "重复"}, {"afterDisclosure": "超" * request.max_reply_chars},
        {"afterDisclosure": "联系 test@example.org。"},
    ]:
        with pytest.raises(ProviderInvalidOutput):
            call(monkeypatch, request, bad)
    with pytest.raises(ProviderInvalidOutput):
        call(monkeypatch, replace(request, controlled_mode=True), {"afterDisclosure": extra})


def test_mark_streak_and_tension_are_distinct(monkeypatch):
    answers = ["我现在不想安排", "这你不生气？"]
    lines = ["哪一句没听懂？", "你又只发个问号，这样很难沟通。", "行，我不再追问了。等你愿意说再聊。"]
    reactions = []
    for line in lines:
        answers.append("？")
        req = replace(_turn(None, *answers), boundary_pause=True)
        result, _, context = call(monkeypatch, req, {"reply": line})
        assert result.reply == line and context["nextQuestion"] is None
        reactions.append(context["interaction"]["response"])
    assert len(set(reactions)) == 3
    for line in ("行，那我先不追了。你什么时候想开口，我这边随时听着。", "好，我等你想好了再说。",
                 "行，我先不催了。你什么时候方便开口，我这边等着。"):
        assert call(monkeypatch, req, {"reply": line})[0].reply == line
    for line in ("行，那就这么定，等你回复。", "行，我不追问了，就照这个办。", "好，我同意。等你开口。"):
        with pytest.raises(ProviderInvalidOutput):
            call(monkeypatch, req, {"reply": line})


def test_customer_never_uses_own_name_for_counterpart(monkeypatch, contracts):
    req, = _journey(contracts, "c04", "是不是你们客服操作有问题？")
    _, system, _ = call(monkeypatch, req, {"reply": "还没查过就赖到我们头上，这话谁听了能舒服？"})
    assert "吴经理是你自己" in system
    with pytest.raises(ProviderInvalidOutput):
        call(monkeypatch, req, {"reply": "吴经理，还没查过就赖到我们头上，这话谁听了能舒服？"})


def test_question_options_do_not_establish_dashboard_frequency(monkeypatch, contracts):
    req, = _journey(contracts, "c02", "哪些负责人会看，周会看还是每天看？地区经理能看到其他地区的明细吗？")
    _, _, context = call(monkeypatch, req, {"reply": "管理层会看，具体多久看一次我还没定。"})
    assert "多久看一次还没定" in context["nextQuestion"]
    with pytest.raises(ProviderInvalidOutput):
        call(monkeypatch, req, {"reply": "看的人主要是管理层，周会看，不用天天看。地区经理能不能看别区明细，我还没定。"})


@pytest.mark.parametrize(("answer", "line"), [
    ("我现在不想安排", "你这话让我有点摸不着头脑，是哪里卡住了，还是觉得这需求本身有问题？"),
    ("？", "我这话说得急，可能没讲清楚。你那边现在是什么情况，方便跟我说说吗？"),
])
def test_clarification_can_sound_natural_without_naming_an_emotion(monkeypatch, answer, line):
    req = replace(_turn(None, answer), boundary_pause=True, probe_candidates=())
    assert call(monkeypatch, req, {"reply": line})[0].reply == line


def test_interviewer_does_not_take_over_a_simulated_handoff(monkeypatch):
    req = replace(_turn("假设我现在是校方联络员，你会怎么请我协助？", "我会安排志愿者。"), role_name="面试官")
    _, prompt, _ = call(monkeypatch, req, {"reply": "现在我就是校方老师，你怎么跟我说？"})
    assert "现场演示" in prompt
    req = replace(req, confirmed_answers=("老师，麻烦您帮忙群发。",), probe_text="志愿者几点到？")
    with pytest.raises(ProviderInvalidOutput):
        call(monkeypatch, req, {"reply": "志愿者到场后，我打算先让他守旧门口指路。"})
    end = replace(req, closing=True, probe_candidates=(), probe_text=None)
    with pytest.raises(ProviderInvalidOutput):
        call(monkeypatch, end, {"reply": "交接时，我会写清志愿者到场时间。"})
    line = "我会记下你对现场安排的考虑。面试就到这里。"
    assert call(monkeypatch, end, {"reply": line})[0].reply == line


def test_repeated_filler_does_not_replace_a_real_response(monkeypatch):
    req = replace(_turn("能查清吗？", "先看记录。", "再去复现。"), presented_questions=("怎么查？", "行，我等着。"))
    line = "行，那要是现场复现不出来呢？"
    assert call(monkeypatch, req, {"reply": line})[0].reply == line[2:]
    req = replace(req, presented_questions=("怎么查？", "还要多久？"))
    assert call(monkeypatch, req, {"reply": line})[0].reply == line


@pytest.mark.parametrize("last", ["退回旧版我认。怎么验证？", "这个提议我支持。不过风险谁担？"])
def test_after_agreement_get_to_the_open_question(monkeypatch, last):
    req = replace(_turn("什么时候复核？", "建议先回滚。", "我来跟进。"),
                  role_name="项目经理", presented_questions=("你的决定呢？", last))
    line = "你准备什么时候复核？"
    result, prompt, _ = call(monkeypatch, req, {"reply": line})
    assert "直接用一个短问句" in prompt and result.reply == line
    end = replace(req, closing=True, probe_candidates=(), probe_text=None)
    _, prompt, _ = call(monkeypatch, end, {"reply": "我还得等你的复核结果。"})
    assert "直接用一个短问句" not in prompt
