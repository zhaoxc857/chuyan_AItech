"""Offline pages for independent assessment of blind answers. Accept the public view only."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

if __package__:
    from . import expert_review
else:
    import expert_review


def _rubrics() -> dict[str, dict[str, Any]]:
    # Use the same verified release components as the content review. Never ship
    # the surrounding scenario, model prompt, hidden references, or examples.
    _, _, materials = expert_review._catalog()
    rubrics = {}
    for prefix, role, scenario, rubric in materials:
        version = scenario["version"]
        task = prefix[:-1] + (f"-v{version}" if version > 1 else "")
        criteria = {
            behavior["code"]: {
                "dimension": dimension["name"],
                "description": behavior["description"],
                "observable": behavior["observable"],
                "anchors": {number: behavior["anchors"][number] for number in ("1", "3", "5")},
            }
            for dimension in rubric["dimensions"]
            for behavior in dimension["behaviors"]
            if behavior["bound"]
        }
        rubrics[task] = {
            "scenario": scenario["stableKey"], "role": role["stableKey"],
            "title": scenario["title"], "criteria": criteria,
        }
    return rubrics


def _render(items, rubrics, batch, columns, *, demo):
    needed = {}
    for item in items:
        task = item["taskCode"]
        rubric = rubrics.get(task)
        turns = item["transcriptTurns"]
        indexes = [t["turnIndex"] for t in turns]
        if (
            not rubric or rubric["role"] != item["roleStableKey"]
            or rubric["scenario"] != item["scenarioStableKey"]
            or set(item["criteriaCodes"]) != set(rubric["criteria"])
            or not turns or indexes != sorted(set(indexes)) or min(indexes) < 1
            or any(not t["userConfirmedText"].strip() or not t["rolePrompt"].strip() for t in turns)
        ):
            raise ValueError("题号、角色、指标或逐轮文本与评分页要求不符")
        needed[task] = rubric
    data = {"batch": batch, "items": items, "rubrics": needed, "columns": columns, "demo": demo}
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    page = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    if page.count("__RATING_DATA__") != 1:
        raise ValueError("盲评页面模板不完整")
    return page.replace("__RATING_DATA__", raw.replace("<", "\\u003c"))


def rating_page(items, batch, columns):
    return _render(items, _rubrics(), batch, columns, demo=False)


def demonstration():
    """Ordinary practice tasks with synthetic answers. No identity or mapping."""
    if __package__:
        from .blind_packet import STANDARD_CRITERIA
    else:
        from blind_packet import STANDARD_CRITERIA

    samples = {
        "I03": [
            ("这个项目解决了什么问题？", "以前仓库每天要核对三张表。我把差异项集中到一张清单，仓管员只需要复核有差异的订单。"),
            ("你怎么确认这项改动有用？", "我和仓管员用同一批订单做了对照。原来核对用半小时，现在大约十分钟。只测过一个仓库，换仓后还要再核对。"),
            ("如果当天的订单没有同步成功呢？", "我会先看任务日志。如果源数据不全，先提醒仓管员继续按原流程核对，等补齐后再发清单。"),
        ],
        "P02": [
            ("本周里程碑是什么状态？", "目前是黄灯，登录页面已完成，支付联调还没有跑完。"),
            ("这会影响下周演示吗？", "我今天先问一下测试同学，再给您答复。"),
        ],
    }
    rubrics = _rubrics()
    items = [
        {
            "blindId": f"DEMO-{index:04d}", "taskCode": task,
            "scenarioStableKey": rubrics[task]["scenario"], "roleStableKey": rubrics[task]["role"],
            "criteriaCodes": list(rubrics[task]["criteria"]),
            "transcriptTurns": [
                {"turnIndex": n, "rolePrompt": question, "userConfirmedText": answer}
                for n, (question, answer) in enumerate(turns, 1)
            ],
        }
        for index, (task, turns) in enumerate(samples.items(), 1)
    ]
    return _render(items, rubrics, "DEMO", STANDARD_CRITERIA, demo=True)
