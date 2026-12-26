"""目录用例：已发布任务列表与详情。

只返回**可见字段**（docs/domain-and-api.md §4 GET /scenarios）：
不暴露隐藏条件、参考答案、``hiddenReferences`` 与内部评分字段。
下架（``retired``）的任务不返回；发布/下架走受控命令，首期无公网写接口。
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from career_sim.content.pack import pack_public_summary
from career_sim.content.practice import RESERVED_FORM_KEYS, bound_criterion_codes
from career_sim.domain.models import (
    Release,
    ReleaseStatus,
    RoleVersion,
    RubricVersion,
    ScenarioVersion,
)
from career_sim.usecases.identity import NOTICE_VERSION

#: 目录默认每页数量。
DEFAULT_LIMIT = 20
MAX_LIMIT = 100

#: 正式评分练习需要的同意事项（docs/domain-and-api.md §4 POST /sessions）。
REQUIRED_CONSENT_PURPOSES: tuple[str, ...] = ("training_notice", "text_egress")


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _published_releases(session: Session) -> list[tuple[Release, ScenarioVersion, RoleVersion]]:
    rows = session.execute(
        select(Release, ScenarioVersion, RoleVersion)
        .join(ScenarioVersion, ScenarioVersion.id == Release.scenario_version_id)
        .join(RoleVersion, RoleVersion.id == Release.role_version_id)
        .where(Release.release_status == ReleaseStatus.PUBLISHED.value)
        .order_by(Release.stable_key.asc(), Release.version.desc())
    ).all()
    return [(release, scenario, role) for release, scenario, role in rows]


def _latest_per_key(rows):
    """同一 stable_key 只保留最高版本的发布（目录不重复列同一任务）。"""
    best: dict[str, tuple] = {}
    for row in rows:
        key = row[0].stable_key
        if key not in best or row[0].version > best[key][0].version:
            best[key] = row
    return [best[key] for key in sorted(best)]


def current_release_id(session: Session, stable_key: str):
    """该 stable_key **当前有效**的发布 id（published 中的最高版本）。

    目录（``list_scenarios`` / ``get_scenario``）返回哪个 releaseId，这里就必须认
    哪个——两边共用 ``_latest_per_key`` 同一套规则，避免出现「目录说 v4 是最新、
    建会话却还认 v3」的漂移。

    ``POST /sessions`` 用它做「版本已换」防御校验（docs/domain-and-api.md §4）。
    语义上只影响**新建**：已锁定旧 releaseId 的会话继续可用，快照与报告仍指向
    创建时的版本（「下架只禁新会话、不抹旧会话」）。
    """
    for release, _scenario, _role in _latest_per_key(_published_releases(session)):
        if release.stable_key == stable_key:
            return release.id
    return None


def _summary(release: Release, scenario: ScenarioVersion, role: RoleVersion) -> dict:
    return {
        "scenarioStableKey": scenario.stable_key,
        "scenarioTitle": scenario.title,
        "releaseId": str(release.id),
        "roleName": role.name,
        "summary": scenario.summary,
        "goal": scenario.goal,
        "estimatedMinutes": int(scenario.estimated_minutes),
        "modalitySupport": {
            "text": bool((scenario.modality_support or {}).get("text", True)),
            "voice": bool((scenario.modality_support or {}).get("voice", False)),
        },
        # dimensionCodes 由 list_scenarios 从量规补齐。
        "dimensionCodes": [],
        "publishedAt": _iso(release.published_at),
    }


def list_scenarios(session: Session, *, cursor: str | None, limit: int) -> dict:
    rows = _latest_per_key(_published_releases(session))
    start = 0
    if cursor:
        for index, row in enumerate(rows):
            if row[0].stable_key == cursor:
                start = index + 1
                break
        else:
            # 游标指向已下架/不存在的任务：从头开始，不报错。
            start = 0
    page = rows[start : start + max(1, limit)]
    # 按当前页批量读取量规，避免每道题再单独发起一次查询。
    rubric_ids = {release.rubric_version_id for release, _, _ in page}
    rubrics = {
        key: dimensions or []
        for key, dimensions in session.execute(
            select(RubricVersion.id, RubricVersion.dimensions).where(RubricVersion.id.in_(rubric_ids))
        )
    } if rubric_ids else {}
    items = []
    for release, scenario, role in page:
        item = _summary(release, scenario, role)
        dimensions = rubrics.get(release.rubric_version_id, [])
        item["dimensionCodes"] = sorted({str(d["code"]) for d in dimensions})
        if scenario.stable_key.lower() not in RESERVED_FORM_KEYS:
            item["boundCriterionCodes"] = bound_criterion_codes(dimensions)
        items.append(item)
    remaining = len(rows) - (start + len(page))
    next_cursor = page[-1][0].stable_key if page and remaining > 0 else None
    return {"items": items, "nextCursor": next_cursor}


def get_scenario(session: Session, stable_key: str) -> dict | None:
    rows = _latest_per_key(_published_releases(session))
    match = [row for row in rows if row[0].stable_key == stable_key]
    if not match:
        return None
    release, scenario, role = match[0]
    rubric = session.get(RubricVersion, release.rubric_version_id)
    end_rules = scenario.end_rules or {}
    opening = scenario.opening or {}
    phases = [
        {
            "code": str(item["code"]),
            "name": str(item["name"]),
            "objective": str(item["objective"]),
        }
        for item in (scenario.phases or [])
    ]
    dimensions = [
        {
            "code": str(item["code"]),
            "name": str(item["name"]),
            "requiredMetrics": [str(code) for code in (item.get("requiredMetrics") or [])],
        }
        for item in ((rubric.dimensions if rubric else None) or [])
    ]
    return {
        "scenarioStableKey": scenario.stable_key,
        "scenarioTitle": scenario.title,
        "releaseId": str(release.id),
        "summary": scenario.summary,
        "goal": scenario.goal,
        "publicConstraints": [str(item) for item in (scenario.public_constraints or [])],
        "role": {
            "name": role.name,
            "summary": role.stance,
        },
        "opening": {
            "roleText": str(opening.get("roleText") or ""),
            "phaseCode": str(opening.get("phaseCode") or ""),
            "studentHint": str(opening.get("studentHint") or ""),
        },
        "phases": phases,
        "modalitySupport": {
            "text": bool((scenario.modality_support or {}).get("text", True)),
            "voice": bool((scenario.modality_support or {}).get("voice", False)),
        },
        "estimatedMinutes": int(scenario.estimated_minutes),
        "maxCompletedTurns": int(end_rules.get("maxCompletedTurns", 8)),
        "minCompletedTurns": int(end_rules.get("minCompletedTurns", 1)),
        "rubricSummary": {"dimensions": dimensions},
        "consentRequirements": [
            {"purpose": purpose, "noticeVersion": NOTICE_VERSION}
            for purpose in REQUIRED_CONSENT_PURPOSES
        ],
        "publishedAt": _iso(release.published_at),
    }


def public_summary(session: Session, stable_key: str) -> dict | None:
    """轻量可见摘要（内部复用）。"""
    detail = get_scenario(session, stable_key)
    if detail is None:
        return None
    return pack_public_summary(_pack_for(session, stable_key))


def _pack_for(session: Session, stable_key: str):
    from career_sim.usecases.release_content import release_pack_from_db

    rows = _latest_per_key(_published_releases(session))
    match = [row for row in rows if row[0].stable_key == stable_key]
    if not match:
        return None
    return release_pack_from_db(session, match[0][0].id)


__all__ = [
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "REQUIRED_CONSENT_PURPOSES",
    "current_release_id",
    "get_scenario",
    "list_scenarios",
    "public_summary",
]
