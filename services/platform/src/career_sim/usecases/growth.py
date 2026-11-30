"""成长用例：个人进度、可比序列与专项推荐。

口径（docs/ai-and-scoring.md §4 与 contracts/openapi/v1.json 的 ProgressResponse）：

- 只画**同口径**趋势，最少两点才画线；
- 未验证等值的新任务、评分模型变更、语言/输入约定变化、
  触发影响测量的脚本降级 → 单独分组/标明不可比，不绘制统一趋势；
- 未观察到时推荐「补做测量」，而不是给短板标签；
- 不以付费、标签或推断人口特征排序。

不可比主要来自：任务/量规/评分策略/供应商配置/输入约定差异、
维度未观察到、报告质量不足、脚本降级。
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from career_sim.content.pack import ReleasePack
from career_sim.domain.models import (
    CriterionResult,
    Release,
    ReleaseStatus,
    Report,
    RubricVersion,
    ScenarioVersion,
    TrainingSession,
    Turn,
)
from career_sim.domain.scoring import weighted_dimension_score
from career_sim.enums import CriterionStatus, Quality
from career_sim.usecases.release_content import release_pack_from_db

#: 可比序列最少点数（少于这个不画线）。
MIN_SERIES_POINTS = 2

#: 推荐时考虑的维度缺口下限（分越低越优先，但只推荐 observed 的维度）。
RECOMMENDATION_LIMIT = 5

_NOTICE = (
    "趋势只对同口径（同任务版本、同量规、同评分策略与模型、同输入约定）的练习绘制；"
    f"最少 {MIN_SERIES_POINTS} 个点才画线。未观察到的维度不会计为低分。"
)


def _iso(value: datetime | None) -> str:
    """RFC 3339 UTC；报告未发布时为 None，返回空串。"""
    if value is None:
        return ""
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _published_reports(session: Session, principal_id) -> list[Report]:
    return list(
        session.execute(
            select(Report)
            .join(TrainingSession, TrainingSession.id == Report.session_id)
            .where(
                Report.principal_id == principal_id,
                Report.status == "published",
                TrainingSession.deleted_at.is_(None),
            )
            .order_by(Report.published_at.asc(), Report.id.asc())
        )
        .scalars()
        .all()
    )


def _dimension_scores_for_rubric(
    rubric: dict, rows: list[CriterionResult]
) -> dict[str, float | None]:
    """用评分时冻结的量规，复用领域加权公式计算 0–100 维度分。"""
    by_code = {row.criterion_code: row for row in rows}
    scores: dict[str, float | None] = {}
    for dimension in rubric.get("dimensions", []):
        code = str(dimension.get("code", ""))
        bound = [
            item
            for item in dimension.get("behaviors", [])
            if item.get("bound") is True
        ]
        required = [
            str(item["code"])
            for item in bound
            if item.get("required") is True
        ] or [str(item) for item in dimension.get("requiredMetrics", [])]
        observed = {
            str(item["code"]): by_code[str(item["code"])]
            for item in bound
            if str(item.get("code", "")) in by_code
            and by_code[str(item["code"])].status == CriterionStatus.OBSERVED.value
            and by_code[str(item["code"])].level is not None
        }
        if not bound or not observed or any(item not in observed for item in required):
            scores[code] = None
            continue
        scores[code] = weighted_dimension_score(
            dimension,
            {item: int(row.level) for item, row in observed.items() if row.level is not None},
        )
    return scores


def _dimension_scores(session: Session, report: Report) -> dict[str, float | None]:
    """该报告的维度分（维度未观察到时为 None，不渲染为 0）。"""
    rows = list(
        session.execute(
            select(CriterionResult).where(CriterionResult.report_id == report.id)
        )
        .scalars()
        .all()
    )
    pack: ReleasePack = release_pack_from_db(session, report.release_id)
    return _dimension_scores_for_rubric(pack.rubric, rows)


def _series_key(report: Report, session: TrainingSession) -> str:
    """完整冻结配置参与分组；摘要避免长前缀截断后的游标碰撞。"""
    identity = f"{session.release_id}|{session.modality}|{report.comparison_key or ''}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _session_release(session: Session, report: Report) -> TrainingSession | None:
    return session.get(TrainingSession, report.session_id)


def progress(session: Session, principal_id, *, cursor: str | None, limit: int) -> dict:
    """GET /me/progress 的载荷。"""
    reports = _published_reports(session, principal_id)
    fallback_sessions = set(
        session.execute(
            select(Turn.session_id).where(
                Turn.session_id.in_([report.session_id for report in reports]),
                Turn.role_mode == "script_fallback",
            )
        ).scalars()
    )
    comparable_reports = [
        report for report in reports
        if report.quality == Quality.COMPLETE.value
        and report.session_id not in fallback_sessions
    ]
    baseline_report = next(iter(comparable_reports), None)

    # 按可比键分组
    groups: dict[str, list[tuple[Report, TrainingSession | None]]] = {}
    incomparable: list[dict] = []
    for report in reports:
        training = _session_release(session, report)
        if training is None:
            continue
        key = _series_key(report, training)
        if report in comparable_reports:
            groups.setdefault(key, []).append((report, training))
        elif report.session_id in fallback_sessions:
            incomparable.append(
                {
                    "sessionId": str(report.session_id),
                    "scenarioStableKey": _scenario_key(session, training),
                    "reason": "script_fallback_affected",
                    "detail": "该练习使用了脚本降级，暂不与模型对话绘制同口径趋势。",
                }
            )

        if report.quality != Quality.COMPLETE.value:
            incomparable.append(
                {
                    "sessionId": str(report.session_id),
                    "scenarioStableKey": _scenario_key(session, training),
                    "reason": "quality_not_complete",
                    "detail": _quality_reason(report.quality),
                }
            )

    series: list[dict] = []
    for key, items in groups.items():
        complete = [
            (r, t) for r, t in items if r.quality == Quality.COMPLETE.value and t is not None
        ]
        if len(complete) < MIN_SERIES_POINTS:
            if complete:
                for report, training in complete:
                    incomparable.append(
                        {
                            "sessionId": str(report.session_id),
                            "scenarioStableKey": _scenario_key(session, training),
                            "reason": "insufficient_points",
                            "detail": f"同口径记录不足 {MIN_SERIES_POINTS} 个，暂不画趋势。",
                        }
                    )
            continue
        complete.sort(key=lambda pair: pair[0].published_at or datetime.min)
        points = []
        for report, _training in complete:
            points.append(
                {
                    "sessionId": str(report.session_id),
                    "measuredAt": _iso(report.published_at),
                    "quality": report.quality,
                    "overallScore": float(report.overall_score)
                    if report.overall_score is not None
                    else None,
                    "dimensionScores": _dimension_scores(session, report),
                    "releaseId": str(report.release_id),
                }
            )
        first_report, first_training = complete[0]
        series.append(
            {
                "seriesId": key,
                "scenarioStableKey": _scenario_key(session, first_training),
                "comparisonGroup": _comparison_group(first_report),
                "points": points,
            }
        )

    # 游标分页：按 seriesId 稳定排序
    series.sort(key=lambda item: item["seriesId"])
    start = 0
    if cursor:
        for index, item in enumerate(series):
            if item["seriesId"] == cursor:
                start = index + 1
                break
    page = series[start : start + max(1, limit)]
    next_cursor = (
        page[-1]["seriesId"] if page and start + len(page) < len(series) else None
    )

    baseline = None
    if baseline_report is not None:
        training = _session_release(session, baseline_report)
        baseline = {
            "sessionId": str(baseline_report.session_id),
            "reportId": str(baseline_report.id),
            "measuredAt": _iso(baseline_report.published_at),
            "quality": baseline_report.quality,
        }

    return {
        "schemaVersion": "1.0.0",
        "baseline": baseline,
        "series": page,
        "incomparable": _dedupe(incomparable),
        "recommendations": _recommendations(session, comparable_reports),
        "notice": _NOTICE,
        "nextCursor": next_cursor,
    }


def _quality_reason(quality: str | None) -> str:
    if quality == Quality.PARTIAL.value:
        return "该报告仅部分维度有效，不进入同口径趋势。"
    if quality == Quality.INSUFFICIENT.value:
        return "该报告没有可报告维度，不进入同口径趋势。"
    return "该报告不可比，未进入趋势。"


def _scenario_key(session: Session, training: TrainingSession | None) -> str:
    if training is None:
        return ""
    from career_sim.domain.models import Release, ScenarioVersion

    release = session.get(Release, training.release_id)
    if release is None:
        return ""
    scenario = session.get(ScenarioVersion, release.scenario_version_id)
    return scenario.stable_key if scenario else release.stable_key


def _comparison_group(report: Report) -> str:
    comparison = report.comparison_key or ""
    return comparison.split("|")[0] if comparison else "ungrouped"


def _dedupe(items: list[dict]) -> list[dict]:
    seen: set[tuple[str, str]] = set()
    result: list[dict] = []
    for item in items:
        key = (item.get("sessionId", ""), item.get("reason", ""))
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _recommendations(session: Session, reports: list[Report]) -> list[dict]:
    """专项推荐：按 observed 的最低分维度筛；未观察到时推荐「补做测量」。"""
    scores: dict[str, list[float]] = {}
    for report in reports:
        if report.quality != Quality.COMPLETE.value:
            continue
        for code, score in _dimension_scores(session, report).items():
            if score is not None:
                scores.setdefault(code, []).append(score)

    recommendations: list[dict] = []
    for code, values in sorted(scores.items()):
        average = sum(values) / len(values)
        if average >= 75:
            continue
        recommendations.append(
            {
                "dimensionCode": code,
                "criterionCode": _weakest_criterion(session, reports, code),
                "reason": f"该维度平均得分 {average:.1f}/100，可针对练习提升。",
                "scenarioStableKeys": _scenarios_with_dimension(session, code),
                "status": "available",
            }
        )
        if len(recommendations) >= RECOMMENDATION_LIMIT:
            break

    if not recommendations:
        recommendations.append(
            {
                "dimensionCode": "D1",
                "criterionCode": "D1.1",
                "reason": "暂无可推荐的薄弱维度；可先完成一次完整练习建立基线。",
                "scenarioStableKeys": [],
                "status": "need_measurement",
            }
        )
    return recommendations


def _weakest_criterion(session: Session, reports: list[Report], dimension: str) -> str | None:
    rows = (
        session.execute(
            select(CriterionResult)
            .where(
                CriterionResult.report_id.in_([r.id for r in reports]),
                CriterionResult.dimension_code == dimension,
                CriterionResult.status == CriterionStatus.OBSERVED.value,
            )
            .order_by(CriterionResult.level.asc())
            .limit(1)
        )
        .scalars()
        .first()
    )
    return rows.criterion_code if rows else None


def _rubric_binds_dimension(dimensions: list[dict] | None, dimension_code: str) -> bool:
    for item in dimensions or []:
        if str(item.get("code", "")) != dimension_code:
            continue
        for behavior in item.get("behaviors") or []:
            if behavior.get("bound") is True:
                return True
    return False


def _scenarios_with_dimension(session: Session, dimension: str) -> list[str]:
    rows = session.execute(
        select(Release, ScenarioVersion, RubricVersion)
        .join(ScenarioVersion, ScenarioVersion.id == Release.scenario_version_id)
        .join(RubricVersion, RubricVersion.id == Release.rubric_version_id)
        .where(Release.release_status == ReleaseStatus.PUBLISHED.value)
        .order_by(Release.stable_key.asc(), Release.version.desc())
    ).all()
    latest: dict[str, tuple[Release, ScenarioVersion, RubricVersion]] = {}
    for release, scenario, rubric in rows:
        if (
            release.stable_key not in latest
            or release.version > latest[release.stable_key][0].version
        ):
            latest[release.stable_key] = (release, scenario, rubric)

    keys: list[str] = []
    for stable_key in sorted(latest):
        _release, scenario, rubric = latest[stable_key]
        if _rubric_binds_dimension(rubric.dimensions, dimension):
            s_key = str(scenario.stable_key)
            if s_key and s_key not in keys:
                keys.append(s_key)
    return sorted(keys)


__all__ = ["MIN_SERIES_POINTS", "progress"]
