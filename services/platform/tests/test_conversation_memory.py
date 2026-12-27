"""真实发布题包的跨轮对照，以及模拟模型给出相反判断时的保护。"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from career_sim.providers.answer_focus import answer_probe
from career_sim.providers.base import ProviderInvalidOutput
from career_sim.providers.continuity import resolve_reference
from career_sim.providers.mock import MockActorProvider
from career_sim.providers.openai_compatible import OpenAIActorProvider
from career_sim.providers.reaction import reaction_signal, scripted_response
from test_actor_voice import _simulate
from test_dialogue_focus import _journey, _sent

_ACTOR = MockActorProvider()


@pytest.mark.parametrize(("key", "a", "b", "same", "first", "second"), [
    ("p01", "我先保数仓。", "优先做支付。", "另一项我想延后一天。", "支付", "数仓"),
    ("i01", "我负责上线，同事写脚本。", "我写了脚本，同事上线。", "我负责的那块出了错。", "上线", "脚本"),
    ("c01", "验收推迟一天，上线不动。", "上线晚一天，验收不动。", "那天的安排得调一下。", "验收", "上线"),
    ("p02", "学校已开通测试账号。", "学校还没开通测试账号。", "今天能把登录测完。", "账号开了", "账号还在等"),
    ("i04", "我提匿名，组长建议登记学号。", "我说登记学号，组长提议匿名。", "我接受了组长的建议。", "登记学号", "匿名填"),
])
def test_previous_decision_changes_referent(contracts, key, a, b, same, first, second):
    left, right = (_journey(contracts, key, prior, same)[-1] for prior in (a, b))
    assert left.phase_code == right.phase_code and left.probe_candidates == right.probe_candidates
    for req, expected in ((left, first), (right, second)):
        ref = resolve_reference(req)
        assert ref and expected in ref.question and answer_probe(req) == ref.question
        assert ref.question in _ACTOR.generate(req).reply
        assert answer_probe(replace(req, controlled_mode=True)) is None
        assert answer_probe(replace(req, probe_text="别的题文。")) is None
        assert answer_probe(replace(req, probe_candidates=("probe.unknown",))) is None
        assert answer_probe(replace(req, max_reply_chars=5)) is None


def test_ambiguity_and_retractions_are_not_decisions(contracts):
    req = _journey(contracts, "p01", "先保支付。", "另一项推后吧。")[-1]
    for prior in ("我没有说过先保支付。", "同事建议先做支付。", "先保支付还是数仓？", "如果先做数仓就得延后支付。",
                  "先做支付。我收回刚才的说法。", "先做支付，再想想，还是没定。", "支付优先，数仓优先。"):
        assert not resolve_reference(replace(req, confirmed_answers=(prior, req.confirmed_answers[-1])))
    for later in ("我改成数仓优先。", "先做另一项。", "不按刚才的顺序了。", "另一项不延后。"):
        assert not resolve_reference(replace(req, confirmed_answers=("先做支付。", later)))
    assert not resolve_reference(replace(req, allowed_facts=()))
    assert not resolve_reference(replace(req, confirmed_answers=("先做支付。", "撤回。", "另一项延后。")))


def test_new_priority_and_disclosure_survive_fallback(contracts):
    req = _journey(contracts, "p01", "支付优先。", "改为数仓优先。", "人手集中做第一件。")[-1]
    assert req.prewritten_text and req.probe_candidates == ("probe.res.facts",)
    reply = scripted_response(req)
    assert reply.count(req.prewritten_text) == 1 and "先保数仓" in reply and "支付还" in reply
    assert not resolve_reference(replace(req, prewritten_text=None))


@pytest.mark.parametrize("channel", ["local", "chatgpt", "deepseek"])
def test_model_must_not_reverse_choices_or_reinstate_withdrawn_results(contracts, monkeypatch, channel):
    req = _journey(contracts, "p01", "支付先做，我改主意了，数仓先做。", "另一条晚两天。")[-1]
    req = replace(req, model_id="")
    with pytest.raises(ProviderInvalidOutput, match="当前表态"):
        _simulate(monkeypatch, req, "既然你坚持先保支付，那数仓延期由谁负责？", channel=channel)
    for line in ("如果先保支付呢？", "你的意思是先做支付吗？", "你现在要先保数仓，那支付能晚多久？"):
        _, body = _simulate(monkeypatch, req, line, channel=channel)
        assert "支付往后" in body["nextQuestion"]
        assert "数仓" in str(body.get("currentReference") or body.get("此刻你最在意的事"))
    interview = _journey(contracts, "i01", "查询耗时降了三成。", "我说错了，查询耗时没有下降。")[-1]
    interview = replace(interview, model_id="")
    with pytest.raises(ProviderInvalidOutput, match="当前表态"):
        _simulate(monkeypatch, interview, "既然查询耗时降了三成，依据是什么？", channel=channel)
    _simulate(monkeypatch, interview, "你说查询耗时没有下降，复测数据在哪里？", channel=channel)


def test_local_request_pairs_and_masks_only_visible_turns(monkeypatch, contracts):
    req = _journey(contracts, "p01", "数仓优先。", "另一条延后。")[-1]
    req = replace(req, confirmed_answers=("窗外先做支付。", "数仓优先，邮箱 a@example.org。", "另一条延后。"),
                  presented_questions=("窗外问题", "联系 b@example.org", "另一条呢？"), model_id="qwen3.5:4b")
    actor = OpenAIActorProvider(base_url="http://127.0.0.1:11434/v1", model_id=req.model_id, api_key="offline",
                                allow_local=True, max_history_turns=2)
    seen = []

    def complete(payload, _timeout):
        seen.append(json.loads(json.loads(payload)["messages"][1]["content"]))
        return json.dumps({"reply": "最迟能到哪天？"}), 1, 1, 1

    monkeypatch.setattr(actor, "_complete", complete)
    actor.generate(req)
    body = seen[-1]
    assert "窗外" not in str(body) and "example.org" not in str(body)
    assert "priorAnswers" not in body and len(body["priorTurns"]) == 1
    assert "联系" in body["priorTurns"][0]["question"] and "数仓优先" in body["priorTurns"][0]["answer"]
    assert body["latestQuestion"] == "另一条呢？" and body["latestAnswer"] == "另一条延后。"
    assert "支付往后" in body["nextQuestion"]
    actor.max_history_turns = 1
    actor.generate(req)
    assert "priorTurns" not in seen[-1] and "此刻你最在意的事" not in seen[-1]
    assert seen[-1]["nextQuestion"] == req.probe_text
    assert _sent(monkeypatch, req, window=1)[1]["nextQuestion"] == req.probe_text


def test_local_rejects_repeated_first_person_and_unfounded_project_gates(contracts, monkeypatch):
    req = _journey(contracts, "c01", "上线要往后推。", "我得请您把那天的安排后调一下。")[-1]
    req = replace(req, model_id="")
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, req, req.confirmed_answers[-1] + "最晚能到哪天？", channel="local")
    req = _journey(contracts, "p02", "学校还没开通测试账号。", "我今天能把登录测完。")[-1]
    req = replace(req, model_id="")
    for line in ("账号已经开了，登录还差哪一步？", "登录还差主管签字，你打算怎么办？", "离测完登录还差联调收尾评审，最可能卡在哪儿？"):
        with pytest.raises(ProviderInvalidOutput):
            _simulate(monkeypatch, req, line, channel="local")
    _simulate(monkeypatch, req, "如果账号开了，余下的时间够用吗？", channel="local")
    _simulate(monkeypatch, req, "已经进入联调收尾评审，账号还没开，今天来得及吗？", channel="local")
    req = _journey(contracts, "i01", "我负责上线，同事负责写脚本。", "我负责的那块出问题了。")[-1]
    req = replace(req, model_id="")
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, req, "你负责脚本，那当初按什么标准验收？", channel="local")


def test_only_refer_to_the_disclosed_cutoff(contracts, monkeypatch):
    req = _journey(contracts, "i07", "先避免去错楼。", "要看谁没收到通知。", "还得看回执。", "东楼得留人。",
                   "找老师发新地址。", "我三点十分联系校方。", "那个时间还没回就打电话。")[-1]
    assert "离截止" in answer_probe(req)
    for t in ("三点半", "15:25", "下午三点二十分"):
        later = replace(req, confirmed_answers=(*req.confirmed_answers[:-2], f"我{t}联系校方。", req.confirmed_answers[-1]))
        assert "赶不上" in answer_probe(later)
    assert not resolve_reference(replace(req, allowed_facts=req.allowed_facts[:1]))
    assert not resolve_reference(replace(req, confirmed_answers=("三点半志愿者到，我先联系校方。", req.confirmed_answers[-1])))
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, req, "那就让志愿者负责群发，现场谁去？")


def test_distinguish_conditional_actions_through_closing(contracts, monkeypatch):
    req = _journey(contracts, "p05", "不扩。", "先查。", "分渠道。", "先关。", "新旧并行。", "白天晚上都看。",
                   "就算付款率比旧版低，我也把所有人切到新版。", "周五复核，就按上轮的方案办。")[-1]
    assert req.closing and reaction_signal(req).challenge
    assert "不能接受" in scripted_response(req) and "？" not in scripted_response(req)
    with pytest.raises(ProviderInvalidOutput):
        _simulate(monkeypatch, req, "就这么定了，不达标马上回滚。")
    _simulate(monkeypatch, req, "付款率低还全量，我不能同意。")
    safe = replace(req, confirmed_answers=(*req.confirmed_answers[:-2], "付款率比旧版低就切回旧版。", req.confirmed_answers[-1]))
    assert "切回去" in scripted_response(safe)
    assert not reaction_signal(safe).challenge
    changed = replace(req, confirmed_answers=(*req.confirmed_answers[:-1], "我收回刚才的方案，改成先停止。"))
    assert "不能接受" not in scripted_response(changed)
