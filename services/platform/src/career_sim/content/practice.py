"""发布目录、复练计划和成长推荐共用的题目范围。"""

from __future__ import annotations

# A/B 两套保留卷。专项筛选和换题计划不列入这些任务。
RESERVED_FORM_KEYS = frozenset({"c01", "i01", "i02", "p01"})


def bound_criterion_codes(dimensions: list[dict] | None) -> list[str]:
    """只读取已实际绑定且属于该维度的行为编号，不公开隐藏的评分参考。"""
    return sorted({
        code
        for dimension in dimensions or []
        for behavior in dimension.get("behaviors") or []
        if behavior.get("bound") is True
        and isinstance((code := behavior.get("code")), str)
        and code.partition(".")[0] == dimension.get("code")
    })
