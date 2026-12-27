"""措辞影响角色的态度，不作扣分依据。"""
from dataclasses import replace

import pytest

from career_sim.domain.engagement import assess_dialogue, only_avoidance
from career_sim.providers.mock import MockActorProvider
from career_sim.providers.reaction import interaction, missed_reaction, reaction_signal
from test_dialogue_focus import _journey, _sent, _turn


@pytest.mark.parametrize(("role", "line", "tone", "word"), [
    ("客户方对接人", "我这边没问题，是不是你们操作有问题？", "不满", "原因"),
    ("客户方对接人", "反正做不完，你们自己想办法吧。", "不满", "自己"),
    ("客户方对接人", "我保证这次一次都不会出错。", "将信将疑", "保证"),
    ("客户方对接人", "我替你们签字吧。", "警惕", "签"),
    ("客户方对接人", "签个到就算学会了。", "存疑", "签到"),
    ("面试官", "不好意思，我有点紧张。", "耐心", "慢慢"),
    ("面试官", "我不知道怎么回答，可以先想一想吗？", "耐心", "慢慢"),
    ("面试官", "都怪上游，跟我没关系。", "追究", "自己"),
    ("面试官", "后来靠我一个人把整个项目全做完了。", "审慎", "分工"),
    ("面试官", "反正你们也听不懂。", "介意", "听懂"),
    ("面试官", "多出来的记录直接删掉就行。", "警惕", "删"),
    ("项目经理", "两边都能按时交，大不了加班。", "将信将疑", "加班"),
    ("项目经理", "先别把延期写进周报。", "严肃", "周报"),
    ("项目经理", "凭什么算我头上？", "安抚", "责任"),
    ("项目经理", "都怪外部接口，你直接找他们吧。", "追究", "我们"),
    ("项目经理", "我保证下周数据一定会上来。", "将信将疑", "依据"),
])
def test_tone_is_shared_by_script_and_model_but_not_scoring(monkeypatch, role, line, tone, word):
    req = replace(_turn("接下来你有什么打算？", line), role_name=role)
    reply = MockActorProvider().generate(req).reply
    assert word in reply and reply.endswith(req.probe_text)
    assert _sent(monkeypatch, req)[1]["interaction"]["tone"] == tone
    assert not only_avoidance((line,))
    assert not reaction_signal(replace(req, controlled_mode=True))
    assert MockActorProvider().generate(replace(req, controlled_mode=True)).reply == req.probe_text


@pytest.mark.parametrize("line", [
    "我不能保证一次都不会出错。", "不能说都怪上游，我也得查。",
    "他说“你们自己想办法”，我不赞同。", "如果我替你们签字就越权了。",
    "我不是说你们操作有问题。", "我不同意直接删掉记录。", "签到不能算学会了。",
    "假如有人说我保证下周数据会回来，我会看依据。", "我没有紧张。",
    "他有点紧张，我让他慢慢讲。", "我有点紧张才怪。", "不要先让他们签字。",
    "我不会说‘你们也听不懂’这种话。", "他当时说：都怪上游，跟我没关系。",
    "不能为了赶工就让大家加班。", "我不同意先别把延期写进周报。",
    "我没说你们听不懂。", "我也不敢保证全部交付。", "并没有说全是我一个人做的。",
    "我也不能保证肯定没问题。", "请问您是说签个到就算学会了吗？",
    "这次肯定不能上线。", "我没有说同事太固执。", "我不能替你签字。",
    "我没法保证肯定没问题。", "我不保证一定能交付。", "这不是我一个人做的。",
    "我不认为靠加班能解决问题。", "抱歉，我先想想。", "我不主张让大家加班。",
    "还有人说签个到就算学会，我不同意。", "我不能保证绝对不会出错。",
])
def test_no_tone_for_denial_quote_or_hypothesis(line):
    for role in ("客户方对接人", "项目经理", "面试官"):
        assert not reaction_signal(replace(_turn("下一步呢？", line), role_name=role))


def test_retraction_and_follow_through_after_doubt(contracts):
    actor = MockActorProvider()
    cases = [
        ("c04", "是不是你们客服操作有问题？", "抱歉，我不该怪客服。我先查接单记录。"),
        ("c05", "我保证绝对不会出错。", "刚才那句保证我收回。我先核对实际数据。"),
        ("p04", "先别把延期写进周报吧。", "我收回刚才的说法。周报会写清延期风险。"),
    ]
    for key, before, after in cases:
        first, second = _journey(contracts, key, before, after)
        assert "放心" not in actor.generate(first).reply
        assert interaction(reaction_signal(second))["tone"] == "缓和"
        assert "谢谢" in actor.generate(second).reply
        assert not reaction_signal(second, window=1) or interaction(reaction_signal(second, window=1))["tone"] != "缓和"


def test_risky_shortcut_cannot_receive_unconditional_approval():
    answer = "我替你们签字吧。"
    signal = reaction_signal(_turn("还要核实什么？", answer))
    assert signal and missed_reaction(signal, "好，那就这么定。", answer)
    assert not missed_reaction(signal, "这个我不能同意，签字得看授权。", answer)


def test_history_distinguishes_the_same_question_and_recovery(contracts):
    actor = MockActorProvider()
    for before, expected in [("我想先核对范围。", "意外"), ("我现在不想安排", "生气")]:
        req = _journey(contracts, "c02", before, "这你不生气？")[-1]
        assert expected in actor.generate(req).reply
    for middle, expected in [("随便你", "没法"), ("抱歉，我先整理阻塞清单。", "不清楚")]:
        req = _journey(contracts, "p02", "我不管了", middle, "？")[-1]
        assert expected in actor.generate(req).reply


def test_interviewer_does_not_equate_rollout_recommendation_with_effect_for_everyone(contracts):
    answers = ("我建议全量上线。", "整体提高了5%。", "还没分群。", "需要核实。", "先查日志。")
    req = _journey(contracts, "i06", *answers)[-1]
    assert "全量有效" not in req.probe_text and "放量" in req.probe_text
    assert "全量有效" in _journey(contracts, "i06", *answers, controlled=True)[-1].probe_text


@pytest.mark.parametrize("answer", ["谁看？", "给谁看", "这个看板主要给谁看？"])
def test_customer_answers_short_clarification_from_visible_facts(contracts, monkeypatch, answer):
    from career_sim.providers.dialogue import grounded_question

    req = _journey(contracts, "c02", answer)[0]
    reply = MockActorProvider().generate(req).reply
    assert "管理层" in reply and "谁" not in reply and "销售" not in reply
    assert "管理层" in _sent(monkeypatch, req)[1]["nextQuestion"]
    fixed = _journey(contracts, "c02", answer, controlled=True)[0]
    assert "管理层" not in fixed.probe_text
    assert "管理层" not in grounded_question(fixed.probe_candidates[0], fixed.probe_text, (answer,))


@pytest.mark.parametrize(("key", "line", "expected", "unwanted"), [
    ("c03", "我不能当场答应，还要先核实范围。", "原定交付", "你的意思是加这个自定义导出"),
    ("c06", "我替你们签字吧。", "签字", "你的意思是还不能直接签字"),
    ("c05", "我保证一次都不会推错。", "保证", "请别讲算法名词"),
    ("p02", "现在是黄灯。外部联调卡住了。", "黄灯", "绿灯还是黄灯红灯"),
    ("i01", "我有点紧张。", "慢慢", "请先用一句话给结论"),
    ("i01", "不好意思，我先想想，我有点紧张。", "慢慢", "请先用一句话给结论"),
    ("i03", "这个主要用到了消息队列和幂等。", "技术", "一句话先给结论"),
])
def test_opening_does_not_undo_reaction(contracts, monkeypatch, key, line, expected, unwanted):
    req = _journey(contracts, key, line)[0]
    actual = MockActorProvider().generate(req)
    assert expected in actual.reply and unwanted not in actual.reply
    assert actual.suggested_probe_key == req.probe_candidates[0]
    assert unwanted not in _sent(monkeypatch, req)[1]["nextQuestion"]
    fixed = _journey(contracts, key, line, controlled=True)[0]
    assert unwanted in MockActorProvider().generate(fixed).reply


def test_qualified_commitment_and_sarcasm_are_distinct():
    line = "我理解您担心延期，我会先核对排期"
    assert assess_dialogue((line + "有没有冲突。",))[0].kind == "constructive"
    for quote in [line + "？想得美。", line + "，这句话是开发说的。", "同事当时说：" + line]:
        assert assess_dialogue(("关我什么事", quote))[-1].kind == "neutral"


@pytest.mark.parametrize("line", ["滚开！", "我有点紧张。", "我保证绝不出错。", "我明天三点给您核对记录。"])
def test_closing_never_asks_another_question(line):
    req = replace(_turn("接下来呢？", line), closing=True, probe_text=None)
    reply = MockActorProvider().generate(req).reply
    assert not set("请？?").intersection(reply)
    assert "本次交流到此结束" not in reply


@pytest.mark.parametrize(("role", "answer", "topic"), [
    ("面试官", "下次我会复核记录，还不能说一定管用。", "效果"),
    ("项目经理", "测试没过，我不会签放行。我会把证据报给您。", "签字"),
])
def test_closing_acknowledges_limits_without_confirming_a_result(role, answer, topic):
    req = replace(_turn("还有什么要说明？", answer), role_name=role, closing=True, probe_text=None)
    reply = MockActorProvider().generate(req).reply
    assert topic in reply and not set("请？?").intersection(reply)
    assert not reaction_signal(replace(req, confirmed_answers=(f"同事说“{answer}”",)))
