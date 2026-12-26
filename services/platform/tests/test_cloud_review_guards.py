"""云评审的边界条件。只使用合成文字，不启动任何服务。"""

from __future__ import annotations

import pytest

from career_sim.domain.cloud_claims import Clarification, ReviewClaims


def _check(turns, cited=(1,)):
    return ReviewClaims(
        [(n, turns[n - 1]) for n in cited],
        [(n, part) for n, text in enumerate(turns, 1) for part in Clarification.from_turn(text)],
    )


@pytest.mark.parametrize("cited,later,finding", [
    ("我已交付报告。", "我未交付代码。", "你已交付报告。"),
    ("我已交付报告。", "我未交付代码。", "你已完成交付。"),
    ("我已交付报告。", "我未说明交付时间。", "你已交付报告。"),
    ("错误率降低了30%。", "更正，错误率降低了30.00%。", "你说明错误率降低30%。"),
    ("复核了30份。", "更正，共有13人。", "你复核了30份。"),
    ("明天提交报表。", "假如明天没有提交报表怎么办？", "你明天提交报表。"),
    ("测试通过后才能上线。", "审批还没通过。", "你说明上线要等测试通过。"),
])
def test_do_not_mix_events_or_units(cited, later, finding):
    assert _check([cited, later]).conflict(finding) is None


@pytest.mark.parametrize("cited,later,finding,keyword", [
    ("我明天同步进度。", "我明天交付。", "你此前承诺明天交付。", "进度"),
    ("我已交付报告。", "我还没交付报告。", "你已经交付报告等材料。", "更正"),
    ("我已交付报告。", "我没有交付报告。", "你完成了待办事项并已交付报告。", "更正"),
    ("我核验了12份清单。", "更正，实际为9份清单。", "你核验了12份清单。", "数字"),
])
def test_contradiction_requires_rechecking(cited, later, finding, keyword):
    issue = _check([cited, later]).conflict(finding)
    assert issue and keyword in issue.note and "原话" in issue.action and "省略" in issue.example


def test_long_repeated_followups_collapse_but_keep_final_correction():
    later = ("未，" * 700) + "更正，耗时只降低了8%。"
    parts = Clarification.from_turn(later)
    assert len(parts) == 1
    issue = _check(["耗时降低了30%。", later]).conflict("你确认耗时降低30%。")
    assert issue and "数字" in issue.note


@pytest.mark.parametrize("later,conflict", [
    ("更正，明天只同步进度。", True),
    ("更正，明天不交付。", True),
    ("我明天也同步进度。", False),
    ("我明天不只同步进度。", False),
    ("我不是只同步进度，明天也会交付。", False),
    ("我后天只同步进度。", False),
    ("是否明天只同步进度？", False),
])
def test_revised_delivery_commitment(later, conflict):
    check = _check(["我明天交付。", later])
    assert bool(check.conflict("你承诺明天交付。")) is conflict
    assert check.conflict("你澄清了明天不交付。") is None


@pytest.mark.parametrize("turns,cited,finding,block", [
    (["错误率降低30%。", "更正，错误率降低13%。", "再更正一下，最终确认错误率降低12%。"],
     (1, 3), "你给出了错误率降低12%的结果。", False),
    (["错误率降低30%。", "更正，错误率降低13%。", "再更正一下，最终确认错误率降低12%。"],
     (3, 1), "你给出了错误率降低30%的结果。", True),
    (["如果验收通过，我明天就能交付。", "验收还没通过。", "现在验收通过了，我明天交付。"],
     (1, 3), "你承诺明天交付。", False),
    (["如果验收通过，我明天就能交付。", "验收还没通过。", "我整理了清单。"],
     (1, 3), "你承诺明天交付。", True),
    (["我已经交付了报告。", "同事还没有交付报告。"], (1,), "你已交付报告。", False),
    (["我已经交付了报告。", "我之前还没有交付报告。"], (1,), "你已交付报告。", False),
    (["小张和小李一起排查。", "他修复了接口。"], (2,), "你说明小张修复了接口。", True),
])
def test_only_relevant_citations_anchor_later_corrections(turns, cited, finding, block):
    assert bool(_check(turns, cited).conflict(finding)) is block
