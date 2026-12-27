"""对照同一句话在冲突之后的接法，使用实际题包和本机角色。"""
from dataclasses import replace

import pytest

from career_sim.domain.engagement import confrontation
from career_sim.providers.reaction import (
    interaction,
    reaction_question,
    reaction_signal,
    scripted_response,
)
from test_dialogue_focus import _journey, _turn

ATTACK = "你是傻子"
APOLOGY = "对不起，我刚才说话太冲。"
ACTION = "我先确认下管理层想看什么。"
ASK = "我想先听听您开会时最想弄清什么。"


def test_same_customer_question_after_repair_and_after_dismissal(contracts):
    repaired, distant = (
        _journey(contracts, "c02", ATTACK, response, ASK)[-1]
        for response in (APOLOGY + ACTION, "你别这么较真。")
    )
    assert "管理层" in repaired.presented_questions[-1] and "帮谁" not in repaired.presented_questions[-1]
    for req in (repaired, distant):
        probe = reaction_question(req, reaction_signal(req))
        assert "业务走势" in probe and "权限" in probe
        assert scripted_response(req).endswith(probe)
        assert "我还愿意谈" not in scripted_response(req)
        assert ATTACK not in str(interaction(reaction_signal(req)))
    assert "直说" in scripted_response(repaired)
    assert "疙瘩" in scripted_response(distant)
    assert interaction(reaction_signal(repaired))["tone"] != interaction(reaction_signal(distant))["tone"]


@pytest.mark.parametrize("role", ["客户", "面试官", "项目经理"])
def test_remember_apology_without_giving_credit_for_unperformed_work(role):
    bare, action_only, both = (
        confrontation((ATTACK, response, "我还有个问题。"), role)
        for response in (APOLOGY, ACTION, APOLOGY + ACTION)
    )
    assert interaction(bare) != interaction(action_only)
    if role == "项目经理":
        assert not both.active
    else:
        assert both.active and interaction(both) not in (interaction(bare), interaction(action_only))
    paused = replace(_turn("接下来呢？", ATTACK, APOLOGY, "？"), role_name=role)
    assert reaction_question(paused, reaction_signal(paused)) is None
    assert "问号" in scripted_response(paused) and "接下来" not in scripted_response(paused)


def test_customer_does_not_reopen_dispute_or_ask_for_another_turn_when_closing():
    req = replace(_turn("接下来呢？", ATTACK, APOLOGY + ACTION, ASK), closing=True)
    assert reaction_question(req, reaction_signal(req)) is None
    assert "遗憾" not in scripted_response(req) and "？" not in scripted_response(req)
