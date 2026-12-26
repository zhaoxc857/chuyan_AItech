"""只根据本机当前已发布的题目和指标挑选复练题，不向评审泄露个人笔记。"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from career_sim.usecases.growth import _RESERVED_FORMS, _published_scenarios, _rubric_binds_dimension


def attach_targets(session: Session, items: list[dict[str, Any]]) -> None:
    if not any(note["planned"] for note in items):
        return
    catalog = _published_scenarios(session)
    for note in items:
        if not note["planned"]:
            continue
        code = note["criterionCode"]
        origin = note["scenarioStableKey"].lower()
        choices = [
            key for key, dimensions in catalog
            if key.lower() != origin and key.lower() not in _RESERVED_FORMS
            and _rubric_binds_dimension(dimensions, code.partition(".")[0], code)
        ]
        if choices:
            # P04 的量规明确要求验证标准、同步时间和升级条件。
            note["nextScenarioKey"] = min(choices, key=lambda k: (
                not (code == "D6.3" and k.lower() == "p04"),
                not k.lower().startswith(origin[:1]), k,
            ))
