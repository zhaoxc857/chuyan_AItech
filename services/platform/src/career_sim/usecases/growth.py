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
from sqlalchemy.orm import Session, selectinload

from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    CriterionResult,
    Release,
    ReleaseStatus,
    Report,
    RubricVersion,
    TrainingSession,
    Turn,
)
from career_sim.domain.scoring import weighted_dimension_score
from career_sim.enums import CriterionStatus, Quality, TurnState
from career_sim.usecases.evaluation import SLOT_PRIMARY

#: 可比序列最少点数（少于这个不画线）。
MIN_SERIES_POINTS = 2

#: 推荐时考虑的维度缺口下限（分越低越优先，但只推荐 observed 的维度）。
RECOMMENDATION_LIMIT = 5

_NOTICE = (
    "趋势只对同口径（同任务版本、同量规、同评分策略与模型、同输入约定）的练习绘制；"
    f"同组 1 次只标点，达到 {MIN_SERIES_POINTS} 次才连线。未观察到的维度不计为低分。"
    "模拟评分仅作演示，不进入正式基线。已有外部评审记录时，历史推荐只采用外部评审。"
)


def _iso(value: datetime | None) -> str:
    """RFC 3339 UTC；报告未发布时为 None，返回空串。"""
    if value is None:
        return ""
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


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


def _series_key(report: Report, session: TrainingSession, mode: str) -> str:
    """完整冻结配置参与分组；摘要避免长前缀截断后的游标碰撞。"""
    identity = f"{mode}|{session.release_id}|{session.modality}|{report.comparison_key or ''}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _assessment_mode(profile: dict, actual_provider: str | None) -> str:
    """优先核对主评审来源，样本已清理时仍可读取快照冻结的评审槽位。"""
    configured = (profile.get("judge") or {}).get("provider")
    if "mock" in (actual_provider, configured) or profile.get("status") == "simulated":
        return "simulated"
    if (
        (actual_provider or configured) == configured == "openai-compatible"
        and profile.get("status") == "approved"
    ):
        return "external"
    return "unknown"


def progress(
    session: Session, principal_id, *, cursor: str | None, limit: int,
    session_id: str | None = None,
) -> dict:
    """一次取回发布元数据，按报告批量取指标。session_id 仅限定当次推荐。"""
    fallback = (
        select(Turn.session_id)
        .where(
            Turn.session_id == TrainingSession.id,
            Turn.state == TurnState.COMPLETE.value,
            Turn.role_mode == "script_fallback",
        )
        .exists()
    )
    records = session.execute(
        select(
            Report, TrainingSession, Release.scenario_stable_key, RubricVersion.dimensions,
            AssessmentSnapshot.provider_profile, AssessmentSample.judge_provider, fallback,
        )
        .join(TrainingSession, TrainingSession.id == Report.session_id)
        .join(Release, Release.id == Report.release_id)
        .join(AssessmentSnapshot, AssessmentSnapshot.id == Report.snapshot_id)
        .outerjoin(
            AssessmentSample,
            (AssessmentSample.snapshot_id == AssessmentSnapshot.id)
            & (AssessmentSample.slot == SLOT_PRIMARY),
        )
        .join(RubricVersion, RubricVersion.id == AssessmentSnapshot.rubric_version_id)
        .options(selectinload(Report.criterion_results).load_only(
            CriterionResult.dimension_code, CriterionResult.criterion_code,
            CriterionResult.level, CriterionResult.status,
        ))
        .where(
            Report.principal_id == principal_id,
            Report.status == "published",
            TrainingSession.deleted_at.is_(None),
        )
        .order_by(Report.published_at.asc(), Report.id.asc())
    ).all()

    groups: dict[str, dict] = {}
    incomparable: list[dict] = []
    candidates: dict[str, list[tuple[Report, dict[str, float | None]]]] = {
        "simulated": [], "external": [],
    }
    baseline = None
    for report, training, scenario, dimensions, profile, judge, used_fallback in records:
        mode = _assessment_mode(profile, judge)
        identity = {
            "sessionId": str(report.session_id),
            "scenarioStableKey": scenario,
            "measuredAt": _iso(report.published_at),
        }
        reasons = []
        if used_fallback:
            reasons.append(("script_fallback_affected", "该练习使用了脚本降级，暂不与模型对话比较。"))
        if report.quality != Quality.COMPLETE.value:
            reasons.append(("quality_not_complete", _quality_reason(report.quality)))
        if mode == "unknown" or not report.comparison_key:
            reasons.append(("different_provider_profile", "缺少冻结的评审来源或比较口径。"))
        if reasons:
            incomparable.extend(
                {**identity, "reason": reason, "detail": detail}
                for reason, detail in reasons
            )
            continue

        scores = _dimension_scores_for_rubric(
            {"dimensions": dimensions}, report.criterion_results
        )
        candidates[mode].append((report, scores))
        if mode == "external" and baseline is None:
            baseline = {
                "sessionId": str(report.session_id),
                "reportId": str(report.id),
                "measuredAt": _iso(report.published_at),
                "quality": report.quality,
            }
        key = _series_key(report, training, mode)
        group = groups.setdefault(key, {
            "seriesId": key,
            "scenarioStableKey": scenario,
            "assessmentMode": mode,
            "comparisonGroup": _comparison_group(report),
            "points": [],
        })
        group["points"].append({
            "sessionId": str(report.session_id),
            "measuredAt": _iso(report.published_at),
            "quality": report.quality,
            "overallScore": float(report.overall_score)
            if report.overall_score is not None else None,
            "dimensionScores": scores,
            "releaseId": str(report.release_id),
        })

    # 单次有效测量也返回点。前端只为同组的两次及以上测量连线。
    keys = sorted(key for key in groups if not cursor or key > cursor)
    page = [groups[key] for key in keys[:max(1, limit)]]
    next_cursor = page[-1]["seriesId"] if page and len(page) < len(keys) else None
    source = "external" if candidates["external"] else "simulated"
    selected = candidates[source]
    if session_id:
        selected = [
            pair for bucket in candidates.values() for pair in bucket
            if str(pair[0].session_id) == session_id
        ]

    return {
        "schemaVersion": "1.0.0",
        "baseline": baseline,
        "series": page,
        "incomparable": incomparable,
        "recommendations": _recommendations(session, selected, single=bool(session_id)),
        "notice": _NOTICE,
        "nextCursor": next_cursor,
    }


def _quality_reason(quality: str | None) -> str:
    if quality == Quality.PARTIAL.value:
        return "该报告仅部分维度有效，不进入同口径趋势。"
    if quality == Quality.INSUFFICIENT.value:
        return "该报告没有可报告维度，不进入同口径趋势。"
    return "该报告不可比，未进入趋势。"


def _comparison_group(report: Report) -> str:
    comparison = report.comparison_key or ""
    return comparison.split("|")[0] if comparison else "ungrouped"


def _recommendations(
    session: Session,
    reports: list[tuple[Report, dict[str, float | None]]],
    *,
    single: bool,
) -> list[dict]:
    if not reports:
        return [] if single else [{
            "reason": "完成一次有充分证据的练习后可查看专项建议。",
            "scenarioStableKeys": [],
            "status": "need_measurement",
        }]
    scores: dict[str, list[float]] = {}
    levels: dict[str, dict[str, list[int]]] = {}
    for report, dimension_scores in reports:
        for code, score in dimension_scores.items():
            if score is not None:
                scores.setdefault(code, []).append(score)
        for row in report.criterion_results:
            if row.status == CriterionStatus.OBSERVED.value and row.level is not None:
                levels.setdefault(row.dimension_code, {}).setdefault(row.criterion_code, []).append(row.level)
    ranked = []
    for code, values in scores.items():
        average = sum(values) / len(values)
        observed = levels.get(code, {})
        if not observed:
            continue
        level, criterion = min((sum(v) / len(v), c) for c, v in observed.items())
        if average < 75 or level <= 3:
            ranked.append((average, level, -len(values), code, criterion))
    if not ranked:
        return []
    scenarios = _published_scenarios(session)
    results = []
    for average, level, _, code, criterion in sorted(ranked)[:RECOMMENDATION_LIMIT]:
        reason = f"{'本次' if single else '历次平均'}维度分 {average:.1f}/100，指标 {criterion} 为 {level:.1f} 级。"
        results.append({
            "dimensionCode": code,
            "criterionCode": criterion,
            "reason": reason,
            "scenarioStableKeys": sorted({
                key for key, dimensions in scenarios if _rubric_binds_dimension(dimensions, code)
            }),
            "status": "available",
        })
    return results


def _rubric_binds_dimension(dimensions: list[dict] | None, dimension_code: str) -> bool:
    for item in dimensions or []:
        if str(item.get("code", "")) != dimension_code:
            continue
        for behavior in item.get("behaviors") or []:
            if behavior.get("bound") is True:
                return True
    return False


def _published_scenarios(session: Session) -> list[tuple[str, list[dict]]]:
    """只取每个发布包最新的已发布量规，多条推荐共享这一次查询。"""
    rows = session.execute(
        select(Release.stable_key, Release.scenario_stable_key, RubricVersion.dimensions)
        .join(RubricVersion, RubricVersion.id == Release.rubric_version_id)
        .where(Release.release_status == ReleaseStatus.PUBLISHED.value)
        .order_by(Release.stable_key.asc(), Release.version.desc())
    ).all()
    latest: dict[str, tuple[str, list[dict]]] = {}
    for stable_key, scenario, dimensions in rows:
        latest.setdefault(stable_key, (scenario, dimensions))
    return list(latest.values())


__all__ = ["MIN_SERIES_POINTS", "progress"]
