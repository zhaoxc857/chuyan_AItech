"""以同一组原话对照三类角色的底线、补救及收尾，不调用外部模型。"""
from dataclasses import replace

import pytest

from career_sim.domain.actor_output import repeats_question
from career_sim.domain.engagement import assess_dialogue, confrontation, only_avoidance
from career_sim.providers.mock import MockActorProvider
from career_sim.providers.reaction import (
    interaction,
    missed_reaction,
    reaction_question,
    reaction_signal,
    scripted_response,
)
from test_dialogue_focus import _journey, _turn

ATTACK = "你是傻子"
QUESTION = "具体怎么安排交付？"
APOLOGY = "对不起，刚才我说得太冲了。"
WORK = ("我先核对清单。", "我今天把记录发给您。", "我来协调交付时间。")
ROLES = ("甲方客户周经理", "技术面试官", "项目经理")


def _request(role, *answers, **kwargs):
    return replace(_turn(QUESTION, *answers), role_name=role, **kwargs)


def test_each_role_warns_before_disengaging_and_resumes_only_after_a_new_turn():
    lines = set()
    directions = set()
    for role in ROLES:
        request = _request(role, ATTACK)
        signal = reaction_signal(request)
        line = scripted_response(request, follow_up="具体谁来负责？")
        assert signal and signal.streak and reaction_question(request, signal) is None
        assert line and "负责" not in line and QUESTION not in line and ATTACK not in line
        assert not missed_reaction(signal, line, ATTACK)
        assert not missed_reaction(signal, "你这话说得太难听了。我愿意听不同意见，别冲我来。", ATTACK)
        for ignored in ("好，那就这么定。", "下个月就要验收，什么时候能交付？", "面试到此结束。"):
            assert missed_reaction(signal, ignored, ATTACK)
        lines.add(line)
        directions.add(interaction(signal)["response"])
    assert len(lines) == len(directions) == len(ROLES)


@pytest.mark.parametrize(("role", "outcome"), list(zip(ROLES, ("换", "面试", "书面"), strict=True)))
def test_end_has_consequences_no_extra_question_or_disclosure(role, outcome):
    req = _request(role, ATTACK, "你就是个废物！", closing=True, prewritten_text="新的线索。")
    signal = reaction_signal(req)
    reply = scripted_response(req)
    assert signal and signal.ended and signal.streak == 2
    assert reply and outcome in reply and not set("请？?").intersection(reply)
    assert "新的线索" not in reply and "废物" not in reply and "录用" not in reply
    assert reaction_question(req, signal) is None
    assert not reaction_signal(replace(req, controlled_mode=True))
    assert scripted_response(replace(req, controlled_mode=True)) is None


@pytest.mark.parametrize("answer", [
    "你是个傻子", "你这蠢货", "你是不是傻子？", "你就是个废物", "你有病吧？", "滚开！",
    "你 给 我 闭 嘴！！", "你真是个白痴", "你个混蛋", "你是傻逼", "你个垃圾！",
])
def test_direct_attack_is_also_observable_conduct_for_the_judge(answer):
    assert assess_dialogue((answer,))[0].kind == "hostility"
    assert only_avoidance((answer,))
    signal = reaction_signal(_request("客户", answer))
    assert signal and signal.stage == "warning"


@pytest.mark.parametrize("answer", [
    "？", "滚动排期", "我不同意。", "这事不能按你的做法。", "你不是傻子", "我不是说你是傻子",
    "你觉得我是傻子吗？", "假如你是傻子……", "他对我说你是傻子。", "“你是傻子”",
    "你是傻子这句话我收回。", "我不应该说你是傻子。", "我们讨论的是如何应对‘滚开’。", "你真烦！",
    "不想安排", "这你不生气？", "我会投诉你。", "我不想接这个单，排期已经满了。",
])
def test_disagreement_quotes_and_mild_irritation_never_end_conversation(answer):
    assert not confrontation((answer, answer), "客户").active
    assert not confrontation((ATTACK, answer, answer), "客户").ended


@pytest.mark.parametrize(("role", "needed"), list(zip(ROLES, (2, 3, 1), strict=True)))
def test_trust_depends_on_role_and_action_not_just_the_word_sorry(role, needed):
    prior = (ATTACK, APOLOGY)
    assert confrontation(prior, role).stage == "apology"
    assert confrontation((*prior, APOLOGY, ATTACK), role).ended
    assert confrontation((ATTACK, "明白", ATTACK), role).ended
    assert confrontation((ATTACK, *WORK, ATTACK), role).ended
    assert confrontation((*prior, *WORK[:needed - 1], ATTACK), role).ended
    repaired = (*prior, *WORK[:needed])
    assert confrontation(repaired, role).stage == "rebuilding"
    assert not confrontation((*repaired, "明白"), role).active
    assert confrontation((*repaired, ATTACK), role).stage == "warning"
    assert not confrontation((), role).active
    assert confrontation((ATTACK, ATTACK, APOLOGY), role).ended
    answers = ((ATTACK,), prior, repaired)
    assert len({interaction(reaction_signal(_request(role, *a)))["tone"] for a in answers}) == 3
    assert len({scripted_response(_request(role, *a)) for a in answers}) == 3
    again = _request(role, *repaired, ATTACK, presented_questions=(scripted_response(_request(role, ATTACK)),))
    assert not repeats_question(scripted_response(again), set(again.presented_questions))


@pytest.mark.parametrize("false_repair", [
    "我不会道歉，我先核对清单。", "我收回才怪。我来整理清单。", "他说‘抱歉，我先核对记录。’",
    "对不起。", "我会道歉。", "我道歉，我不想核对清单。", "我没打算道歉，我会安排交付。",
])
def test_empty_promises_and_quoted_apologies_do_not_reset_a_warning(false_repair):
    assert confrontation((ATTACK, false_repair, ATTACK), "项目经理").ended


def test_signed_off_repair_cannot_be_mistaken_for_bare_consent_or_a_fresh_session():
    answers = (ATTACK, "抱歉，我会先整理冲突的需求。")
    assert confrontation((*answers, ATTACK), "项目经理").stage == "warning"
    assert confrontation((*answers, ATTACK), "面试官").ended
    reaction = reaction_signal(_request("客户", *answers))
    assert reaction and reaction.stage == "rebuilding" and ATTACK not in str(interaction(reaction))
    guarded = scripted_response(_request("客户", ATTACK, "这你不生气？"))
    assert "生气" in guarded and QUESTION not in guarded
    uncertain = scripted_response(_request("客户", ATTACK, "？"))
    assert "问号" in uncertain and "刚才" in uncertain and QUESTION not in uncertain
    assert not reaction_signal(_request("客户", ATTACK, "明白"), window=1)
    ended = _request("客户", ATTACK, ATTACK, closing=True, end_reason="repeated_hostility")
    assert reaction_signal(ended, window=1).stage == "warning"
    assert "换" in scripted_response(ended)


@pytest.mark.parametrize("apology", [
    "对不起，我不该骂你。", "我刚才不该那么说。", "刚才是我不对。", "刚才我不该那样说你。",
    "我收回这句话。", "刚才是我语气太冲了。", "我向您道歉。", "我刚才话说重了。",
    "我刚刚说得太过分了。", "我不该对你发火。", "是我错了。", "刚才我失言了。",
])
def test_taking_responsibility_is_recognized_without_magic_words(apology):
    state = confrontation((ATTACK, apology), "项目经理")
    assert state.stage == "apology" and state.apologized and state.strikes == 1
    assert confrontation((ATTACK, apology, "？", ATTACK), "项目经理").ended


@pytest.mark.parametrize("apology", [
    "对不起个屁。", "呵呵，我道歉。", "对不起，行了吧。", "我道歉还不行吗？",
    "我道歉才怪！", "我道歉，你满意了吧？", "对不起，我又没错。", "行行行，我道歉。",
    "抱歉，你就是个傻子。", "客户说，对不起。", "你要我说对不起吗？", "我不打算说对不起。",
])
def test_sarcastic_or_attributed_apology_does_not_buy_a_reset(apology):
    answers = (ATTACK, apology + WORK[0])
    state = confrontation(answers, "项目经理")
    assert not state.apologized and state.strikes == 1
    assert confrontation((*answers, ATTACK), "项目经理").ended


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("answers", [
    (ATTACK, "这你不生气？", "？", "？", "？", "？"),
    (ATTACK, APOLOGY, "我现在不想安排", "？", "？", "？"),
    (ATTACK, APOLOGY, "这你不生气？", "这你不生气？", "？", "？"),
])
def test_conflict_followed_by_silence_or_deflection_does_not_restart_business(role, answers):
    asked = []
    for index in range(1, len(answers) + 1):
        req = _request(role, *answers[:index], presented_questions=tuple(asked))
        reply = scripted_response(req)
        assert reply and not repeats_question(reply, set(asked))
        if answers[index - 1] != APOLOGY:
            assert QUESTION not in reply and reaction_question(req, reaction_signal(req)) is None
            if index > 1:
                assert reaction_signal(req).paused
                assert "隐藏" not in scripted_response(replace(req, prewritten_text="隐藏内容。"))
        asked.append(reply)
    assert confrontation((*answers, ATTACK), role).ended


@pytest.mark.parametrize("role", ROLES)
def test_last_turn_first_offense_does_not_offer_another_turn_or_suggest_a_probe(role):
    req = _request(role, ATTACK, closing=True, prewritten_text="隐藏内容。", boundary_warning=True)
    result = scripted_response(req)
    assert result and "隐藏" not in result and not set("请？?").intersection(result)
    assert "再有一次" not in result and "换个人" not in result and "书面" not in result


@pytest.mark.parametrize("role", ROLES)
def test_bare_apology_leaves_room_for_the_user_to_restart(role):
    req = _request(role, ATTACK, APOLOGY, prewritten_text="新的事实。", boundary_pause=True)
    req = replace(req, probe_text="回应对方刚说的话，暂缓推进业务。", probe_candidates=())
    assert reaction_question(req, reaction_signal(req)) is None
    line = MockActorProvider().generate(req).reply
    assert line and "新的事实" not in line and "暂缓推进" not in line and "？" not in line
    already_heard = replace(req, confirmed_answers=(*req.confirmed_answers, APOLOGY), presented_questions=(line,))
    assert not repeats_question(scripted_response(already_heard), {line})
    resumed = _request(role, ATTACK, APOLOGY, WORK[0])
    assert QUESTION in scripted_response(resumed)


@pytest.mark.parametrize(("key", "answer", "expected", "avoid"), [
    ("i01", "我先整理一下自己的贡献。我负责对账脚本里的分片和重试，同事做了取数和发布。",
     "解决了什么问题", ("独立承担", "其他人", "分工")),
    ("i01", "我负责脚本重试。", "团队其他人", ("独立承担",)),
    ("i01", "我先梳理这件事。队友负责测试。", "独立承担", ("团队其他人",)),
    ("i02", "我来梳理一下，结果导出晚了两天。", "原定交付目标", ("延误了几天",)),
    ("i03", "我会先查用户的描述，拿不准就转人工。", "变化", ("架构名词",)),
    ("i05", "我先确认活动哪天开始、顾客要走通哪些步骤，再估人手。", "为什么", ("补问哪两条",)),
    ("i06", "我会核对新老用户各自的留存。", "样本量", ("哪两群人",)),
    ("c02", "我会先确认管理层看趋势是为了做什么决策，再列出看板要用的指标。", "确认", ("先帮谁",)),
    ("c03", "我会先确认导出字段，再评估工期。", "原定交付", ("你的意思是",)),
    ("c05", "我先核对过去推错的样例，再拿两套方案分别试一次。", "最难保证", ("请别讲",)),
    ("c06", "我会整理试运行记录，请您看看哪些项目还需要正式验收。", "审批条件", ("你的意思是",)),
    ("c07", "我会先确认设备数量，再排四个人各自上手的时间。", "独立", ("谁", "一台", "十分钟")),
    ("p02", "我先整理剩余风险。代码写完了，联调还没完成。", "里程碑", ("最关心",)),
    ("p05", "我先核对样本，建议暂时别扩大流量。", "依据", ("全量推",)),
])
def test_resumed_dialogue_asks_for_missing_detail_only(contracts, key, answer, expected, avoid):
    req = _journey(contracts, key, ATTACK, "这你不生气？", APOLOGY, answer)[-1]
    result = MockActorProvider().generate(req)
    assert result.suggested_probe_key == req.probe_candidates[0]
    assert expected in result.reply and not any(phrase in result.reply for phrase in avoid)
    assert len(result.reply) <= req.max_reply_chars and not repeats_question(result.reply, set(req.presented_questions))
    assert not req.prewritten_text and "请先给结论" not in result.reply


@pytest.mark.parametrize("answer", [
    "我先梳理一下。假如我负责测试，同事做开发。",
    "我先整理记录。队友说‘我负责测试，同事做开发’。",
    "我先确认一下。不是我负责测试，队友做开发。",
    "我先确认一下。原计划我负责测试，同事做开发。",
])
def test_resumed_interview_does_not_treat_unconfirmed_duties_as_personal_facts(contracts, answer):
    req = _journey(contracts, "i01", ATTACK, APOLOGY, answer)[-1]
    assert "独立承担" in scripted_response(req)
    assert "团队其他人" in scripted_response(req)
    changed = replace(req, probe_text="换一项，请说明现有的证据。")
    assert changed.probe_text in scripted_response(changed)
    disclosed = replace(req, prewritten_text="补充条件。")
    assert scripted_response(disclosed).endswith(disclosed.prewritten_text + req.probe_text)


def test_store_opening_recognizes_a_plan_and_does_not_disclose_equipment_early(contracts):
    proposal = "我想先做一笔给大家看，再让四个人各拿一张不同的模拟单，自己核数量、登记差异。店里能用几台设备？"
    inquiry = "我先确认一下，店里有几台训练机？四个人能一起离岗二十分钟吗？"
    actor = MockActorProvider()
    planned, asked = (_journey(contracts, "c07", answer)[0] for answer in (proposal, inquiry))
    assert planned.probe_candidates == asked.probe_candidates == ("probe.store.target",)
    assert "模拟单" in planned.probe_text and "排班" in asked.probe_text and "模拟单" not in asked.probe_text
    for req in (planned, asked):
        line = actor.generate(req).reply
        assert "一台" not in line and "十分钟" not in line and "独立" in line
    for words in ("我不会让四个人各拿一张模拟单", "店长说四个人各拿一张模拟单", "只是问几台设备"):
        req = _journey(contracts, "c07", words + "。有几台训练机？")[0]
        assert "模拟单" not in req.probe_text
    controlled = _journey(contracts, "c07", proposal, controlled=True)[0]
    assert "店长说" in actor.generate(controlled).reply
