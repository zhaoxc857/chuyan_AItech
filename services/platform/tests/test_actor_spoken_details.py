"""角色复述口语数值、陈述进度与追加任务的边界。"""

from dataclasses import replace

import pytest

from career_sim.domain.actor_output import has_unprovided_detail
from career_sim.worker.handlers import _asks_after_limit
from test_dialogue_focus import _turn


@pytest.mark.parametrize("material,reply", [
    ("相对下降达到百分之二就停。", "相对降幅到 2% 就停。"),
    ("相对旧版至少提升百分之一。", "相对提升是否至少 1%？"),
    ("降了百分之三，停损线百分之二。", "首周降3%，相对降幅到2%就停。"),
    ("抽样 １２ ％。", "就按百分之十二抽样。"),
    ("相对提升百分之二十一点五。", "21.5% 是怎么算的？"),
    ("百分之零点五。", "0.5% 这个数从哪来的？"),
    ("目标是100%。", "能达到百分之百吗？"),
])
def test_same_percent_in_speech_and_writing(material, reply):
    assert not has_unprovided_detail(reply, (material,))


@pytest.mark.parametrize("material,reply", [
    ("首周表现不及预期。", "转化降了 3%。"),
    ("首周表现不及预期。", "转化降了百分之三。"),
    ("降了三个百分点。", "下降3%。"),
    ("提升百分之十一。", "提升1%。"),
    ("百分之一百三十。", "百分之三十。"),
    ("百分之二点五。", "相对降幅2%。"),
    ("百分之二点五。", "2点同步。"),
    ("首周降3%。", "降幅达到百分之二就停。"),
    ("相对下降达到百分之二。", "达到2%，现在是3%。"),
])
def test_rate_still_needs_exact_evidence(material, reply):
    assert has_unprovided_detail(reply, (material,))


@pytest.mark.parametrize("reply,blocked", [
    ("回执没回来前，我只记“已申请、待校方回复”，不算办妥。", False),
    ("志愿者已经申请了。", False),
    ("还没申请，先按现有安排。", False),
    ("已申请。请你再发一遍。", True),
    ("已申请，什么时候批？", True),
    ("请确认一下申请进度。", True),
    ("你先申请支援。", True),
])
def test_closing_distinguishes_application_from_request(reply, blocked):
    req = replace(_turn(None, "我会跟进。"), closing=True)
    assert _asks_after_limit(req, reply) is blocked


def test_controlled_and_early_end_rules_remain_strict():
    req = replace(_turn(None, "我会跟进。"), closing=True)
    assert _asks_after_limit(replace(req, controlled_mode=True), "已申请，待校方回复。")
    ended = replace(req, end_reason="repeated_hostility")
    assert not _asks_after_limit(ended, "沟通到此为止，后续请换个人对接。")
    assert _asks_after_limit(ended, "沟通到此为止，能换个人对接吗？")
