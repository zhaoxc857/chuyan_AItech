"""同题同历史，核对追问的含义、边界与实际发送的模型请求。"""
from __future__ import annotations

import json
import re
from dataclasses import replace

import pytest

from career_sim.providers.answer_focus import answer_probe
from career_sim.providers.base import ProviderInvalidOutput
from career_sim.providers.mock import MockActorProvider
from career_sim.providers.openai_compatible import OpenAIActorProvider
from test_dialogue_focus import _journey, _sent


@pytest.mark.parametrize(("key", "a", "b", "focus_a", "focus_b"), [
    ("c02", "先画一张草图给您确认。", "我想先定一下统计口径。", "样稿", "指标"),
    ("i01", "同事负责上线，我写了脚本。", "上线是我负责的，同事写的脚本。", "脚本", "上线"),
    ("i03", "我用分类模型给工单自动分派。", "工单能分清的直接派发，拿不准的留给班长。", "少做哪一步", "拿不准"),
    ("p01", "支付先做，数仓缓一缓。", "我想先处理数仓的迁移。", "先做支付", "先保数仓"),
    ("p05", "我主张暂停，查清楚再说。", "建议马上全量上线。", "停下来", "全量一开"),
    ("p05", "别全量。", "我主张继续灰度。", "先不放大", "维持"),
    ("c06", "周五先不签。", "我看可以如期签字。", "签不了", "签整单"),
])
def test_same_history_different_decisions(contracts, monkeypatch, key, a, b, focus_a, focus_b):
    first = _journey(contracts, key, a)[0]
    for answer, expected in ((a, focus_a), (b, focus_b)):
        request = replace(first, confirmed_answers=(answer,))
        question = answer_probe(request)
        assert question and expected in question
        result = MockActorProvider().generate(request)
        assert result.reply.endswith(question)
        assert result.suggested_probe_key == request.probe_candidates[0]
        _, context = _sent(monkeypatch, request)
        assert context["nextQuestion"] == question
        assert context["confirmedAnswers"] == [answer]
        assert context["probeCandidates"] == list(request.probe_candidates)


def test_clarification_does_not_invent_an_answer_or_ask_a_different_question(contracts):
    req = _journey(contracts, "c02", "您好。")[0]
    for answer, response in (
        ("谁会看？", "管理层"), ("下个月什么时候用，几号？", "哪天还得问"),
        ("能不能给我几份数据样本？", "数据我还得核实"), ("有多少预算？", "没法给个准数"),
        ("看哪些指标？", "业务趋势"), ("您想让管理层用这个看板做什么决策？", "业务趋势"),
    ):
        line = answer_probe(replace(req, confirmed_answers=(answer,)))
        assert line and response in line and "销售部" not in line
    assert not answer_probe(replace(req, confirmed_answers=("是想看原型还是先确定指标？",)))


def test_preserve_disclosure_and_scope_even_when_user_changes_subject(contracts):
    req = _journey(contracts, "c02", "我先确认用途。", "谁会用？", "也包括分公司吗？")[-1]
    assert req.prewritten_text and "销售部" in req.prewritten_text
    for latest, expected in (("也包括分公司吗？", "分公司"), ("尚未结账时能看暂估数吗？", "财务")):
        request = replace(req, confirmed_answers=(*req.confirmed_answers[:-1], latest))
        line = MockActorProvider().generate(request).reply
        assert line.count(req.prewritten_text) == 1 and expected in line and "验收" in line
        assert not answer_probe(replace(request, max_reply_chars=len(line) - 1))
        assert not answer_probe(replace(request, presented_questions=(*req.presented_questions, line)))
    for overrides in (
        {"probe_candidates": ("fallback.req.acceptance",)}, {"probe_text": "你还有什么疑问？"},
        {"controlled_mode": True}, {"closing": True}, {"boundary_warning": True}, {"boundary_pause": True},
        {"confirmed_answers": ()}, {"probe_candidates": (*req.probe_candidates, "probe.other")},
    ):
        assert answer_probe(replace(req, **overrides)) is None


def test_do_not_claim_the_user_chose_a_hypothetical_or_someone_elses_plan(contracts):
    cases = {
        "p01": ("我建议把支付推后。", "若先做支付，客户会高兴。", "领导说先做支付。", "我先了解支付。",
                "我反对先做数仓。", "先做支付还是先做数仓？", "支付优先级最低。", "我打算先评估支付。"),
        "p05": ("全量风险太高。", "我不建议暂停。", "他提议过“直接全量”。", "如果先暂停呢？", "暂停还是全量？"),
        "c01": ("上线日期没有推迟。", "验收不延期。"),
        "c02": ("先别做原型。", "他说优先确定指标。", "我考虑过访谈。"),
    }
    for key, answers in cases.items():
        req = _journey(contracts, key, answers[0])[0]
        for text in answers:
            assert answer_probe(replace(req, confirmed_answers=(text,))) is None, text
    corrected = _journey(contracts, "p01", "我说反了，先做数仓。")[0]
    assert "先保数仓" in answer_probe(corrected)
    updated = _journey(contracts, "i01", "我接手了查询。", "我写索引。", "师兄做批处理。",
                       "更正一下，加索引的是师兄，我写的是批处理。")[-1]
    assert "批处理" in answer_probe(updated) and "索引" not in answer_probe(updated)


def test_local_ordinary_turn_is_one_utterance_without_appended_task(contracts, monkeypatch):
    model = "qwen3.5:4b"
    actor = OpenAIActorProvider(base_url="http://127.0.0.1:11434/v1", model_id=model,
                                api_key="offline", allow_local=True)
    req = replace(_journey(contracts, "c02", "我建议先做看板原型。")[0], model_id=model)
    outputs = []
    reply = {"reply": "我怕看着漂亮用不上。打算用什么业务问题试一试？"}

    def complete(payload, timeout):
        outputs.append(json.loads(payload))
        return json.dumps(reply), 1, 1, 1

    monkeypatch.setattr(actor, "_complete", complete)
    assert actor.generate(req).reply == reply["reply"]
    body, = outputs
    fields = body["response_format"]["json_schema"]["schema"]["properties"]
    assert set(fields) == {"reply"} and re.fullmatch(fields["reply"]["pattern"], reply["reply"])
    context = json.loads(body["messages"][1]["content"])
    assert context["nextQuestion"] == answer_probe(req)
    assert context["latestAnswer"] == req.confirmed_answers[-1]
    for bad in ("我建议先做看板原型？", "然后呢？", "真的吗？为什么？", "听到了。",
                "周经理，您看什么？", "既然已经决定做原型，什么时候给我看？",
                "结合 latestAnswer，你还有什么想说的？"):
        reply = {"reply": bad}
        with pytest.raises(ProviderInvalidOutput):
            actor.generate(req)
    reply = {"reply": "什么时间看？", "question": req.probe_text}
    with pytest.raises(ProviderInvalidOutput):
        actor.generate(req)


def test_model_must_not_convert_future_work_into_completed_work(contracts, monkeypatch):
    req = _journey(contracts, "c02", "下周给您看样稿。")[0]
    actor = OpenAIActorProvider(base_url="https://example.invalid/v1", model_id="mock", api_key="offline")
    line = "样稿我看了，你想怎么确认业务用途？"
    monkeypatch.setattr(actor, "_complete", lambda *_: (json.dumps({"reply": line}), 1, 1, 1))
    with pytest.raises(ProviderInvalidOutput):
        actor.generate(req)
    line = "样稿我可以看，你想怎么确认业务用途？"
    assert actor.generate(req).reply == line
    req = _journey(contracts, "c02", "我现在不想安排")[0]
    line = "直接说这句话让你介意的地方及其影响，拒绝无理由的推脱，不攻击对方。"
    with pytest.raises(ProviderInvalidOutput):
        actor.generate(req)


def test_ask_about_actual_actions_and_conditional_outcomes(contracts):
    lookup = _journey(contracts, "i07", "先弄清楚还有哪些同学会直奔东楼。")[0]
    assert "守在" not in MockActorProvider().generate(lookup).reply
    guard = replace(lookup, confirmed_answers=("我去东楼门口守着。",))
    assert "守在" in answer_probe(guard)
    decision = _journey(contracts, "p01", "我主要是想先做支付。")[0]
    assert "先做支付" in answer_probe(decision)
    assert not answer_probe(replace(decision, confirmed_answers=("要是先做支付呢？",)))
    reduced = replace(decision, probe_text="什么风险会影响里程碑？", probe_candidates=("probe.rep.risk",),
                      confirmed_answers=("不借人了，把导出挪到下周。",))
    assert "决定砍掉" not in answer_probe(reduced)
    for text, focus in (("不达标当场关掉新版入口。", "关"), ("没过线就维持现有流量再跑一周。", "风险")):
        closing = replace(decision, closing=True, confirmed_answers=(text,), probe_candidates=(), probe_text=None)
        line = MockActorProvider().generate(closing).reply
        assert focus in line and "？" not in line


def test_local_conversation_keeps_only_the_required_disclosure_fixed(contracts, monkeypatch):
    model = "qwen3.5:4b"
    actor = OpenAIActorProvider(base_url="http://127.0.0.1:11434/v1", model_id=model,
                                api_key="offline", allow_local=True)
    req = replace(_journey(contracts, "c02", "我先确认用途。", "谁会用？", "也包括分公司吗？")[-1], model_id=model)
    line = "分公司这边我还没问准。如果他们也用，怎么验收？"
    disclosure = req.prewritten_text
    assert disclosure
    outputs = []
    result = {"reply": line, "disclosure": disclosure}

    def complete(payload, timeout):
        outputs.append(json.loads(payload)["response_format"]["json_schema"]["schema"])
        return json.dumps(result), 1, 1, 1

    monkeypatch.setattr(actor, "_complete", complete)
    assert actor.generate(req).reply == disclosure + line
    assert set(outputs[0]["required"]) == {"reply", "disclosure"}
    for invalid in ({"reply": line}, {"reply": line, "disclosure": "销售部同意了。"},
                    {"reply": disclosure + line, "disclosure": disclosure},
                    {"reply": "分公司负责人也算，具体怎么验收？", "disclosure": disclosure}):
        result = invalid
        with pytest.raises(ProviderInvalidOutput):
            actor.generate(req)
    finance = replace(req, confirmed_answers=(*req.confirmed_answers[:-1], "月结前能不能看暂估数？"))
    result = {"reply": "财务那边说结账前只能看暂估数。验收版本再确认吗？", "disclosure": disclosure}
    with pytest.raises(ProviderInvalidOutput):
        actor.generate(finance)
    result = {"reply": "如果财务说可以看暂估数，验收还要看哪版？", "disclosure": disclosure}
    assert actor.generate(finance).reply == disclosure + result["reply"]
    result = {"reply": "我听到了。", "disclosure": disclosure, "question": req.probe_text}
    assert actor.generate(replace(req, controlled_mode=True)).reply == "我听到了。" + disclosure + req.probe_text
    assert set(outputs[-1]["required"]) == {"reply", "disclosure", "question"}
