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
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, load_only, selectinload

from career_sim.clock import iso_utc
from career_sim.content.practice import RESERVED_FORM_KEYS, bound_criterion_codes
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    CriterionResult,
    PromptVersion,
    Release,
    ReleaseStatus,
    Report,
    RubricVersion,
    TrainingSession,
    Turn,
)
from career_sim.domain.scoring import weighted_dimension_score
from career_sim.enums import CriterionStatus, Quality, SessionState, TurnState
from career_sim.providers.profiles import has_frozen_review_protocol, provider_profile_digest
from career_sim.usecases.evaluation import SLOT_PRIMARY

#: 可比序列最少点数（少于这个不画线）。
MIN_SERIES_POINTS = 2

#: 推荐时考虑的维度缺口下限（分越低越优先，但只推荐 observed 的维度）。
RECOMMENDATION_LIMIT = 5

_EXTERNAL_JUDGES = ("openai-compatible", "chatgpt-plan")

_NOTICE = (
    "趋势只对同口径（同任务版本、同量规、同评分策略与模型、同输入约定）的练习绘制；"
    f"同组 1 次只标点，达到 {MIN_SERIES_POINTS} 次才连线。未观察到的维度不计为低分。"
    "无法确认评审规则版本的旧报告单独显示，不与其他报告合并计算。"
    "模拟评分仅作演示，不进入正式基线。历史推荐优先采用最近一次合格外部评审的口径，"
    "没有合格外部评审时才用模拟评审。不同题目分别计算，建议中标注依据的题号。"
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


def _series_key(report: Report, session: TrainingSession, mode: str, *, isolated: bool) -> str:
    """完整冻结配置参与分组；摘要避免长前缀截断后的游标碰撞。"""
    identity = f"{mode}|{session.release_id}|{session.modality}|{report.comparison_key or ''}"
    # 受控施测不启用练习中的回应评审。只拆分成长分组，保留已发布报告的比较键。
    if session.controlled_mode:
        identity += "|controlled"
    if isolated:
        identity += f"|report:{report.id}"
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _assessment_mode(profile: dict, actual_provider: str | None) -> str:
    """优先核对主评审来源，样本已清理时仍可读取快照冻结的评审槽位。"""
    judge = profile.get("judge")
    configured = judge.get("provider") if isinstance(judge, dict) else None
    if "mock" in (actual_provider, configured) or profile.get("status") == "simulated":
        return "simulated"
    if (
        configured in _EXTERNAL_JUDGES
        and actual_provider in (None, configured)
        and profile.get("status") == "approved"
    ):
        return "external"
    return "unknown"


@dataclass(frozen=True)
class _Measurement:
    scenario: str
    series: str
    protocol: str
    report: Report
    scores: dict[str, float | None]


def _recommendation_protocol(
    profile: dict, provider: str | None, model: str | None, *, policy: str,
    prompt: str, language: str, input_contract: str, modality: str, series: str, controlled_mode: bool,
) -> str:
    """比较键的摘要包含题目专属量规，跨题筛选只能用冻结的公共评审字段。"""
    judge = profile.get("judge")
    if not isinstance(judge, dict):
        judge = {}
    # 旧记录缺少身份字段时，仅在原可比序列内使用，不从当前账号设置补全。
    fields = {
        "profileId": profile.get("profileId"), "provider": provider or judge.get("provider"),
        "modelId": model or judge.get("modelId"), "policy": policy, "prompt": prompt,
        "language": language, "inputContract": input_contract, "modality": modality,
    }
    if any(
        not isinstance(v, str) or v.strip().lower() in ("", "unknown", "[redacted]")
        for v in fields.values()
    ):
        fields["legacySeries"] = series
    if controlled_mode:
        fields["controlledMode"] = True
    # 旧版可能使用相同 profileId。保留实际服务和评审格式，不按登录或连接编号拆组。
    return provider_profile_digest({
        **fields, "localReviewFormat": judge.get("localReviewFormat"),
        "reviewProtocol": judge.get("reviewProtocol"), "claimCheck": judge.get("claimCheck"),
        "baseUrl": judge.get("baseUrl"), "temperature": judge.get("temperature"),
    })


def _latest_compatible(history: list[_Measurement]) -> list[_Measurement]:
    """按发布时间和报告 ID 升序，每题只保留最新合格口径下最近使用的版本。"""
    if not history:
        return []
    current = [item for item in history if item.protocol == history[-1].protocol]
    latest = {item.scenario: item.series for item in current}
    return [item for item in current if item.series == latest[item.scenario]]


def progress(
    session: Session, principal_id, *, cursor: str | None, limit: int,
    session_id: str | None = None, report_only: bool = False,
) -> dict:
    """默认 session_id 仅限定推荐，报告页显式请求单次数据时保留全局基线和轮换口径。"""
    if report_only and not session_id:
        raise ValueError("查看单份报告必须提供 sessionId")
    visible = (
        select(Report)
        .join(TrainingSession, TrainingSession.id == Report.session_id)
        .join(Release, Release.id == Report.release_id)
        .join(AssessmentSnapshot, AssessmentSnapshot.id == Report.snapshot_id)
        .where(
            Report.principal_id == principal_id,
            Report.status == "published",
            TrainingSession.principal_id == principal_id,
            AssessmentSnapshot.principal_id == principal_id,
            TrainingSession.deleted_at.is_(None),
        )
    )
    with_judge = visible.outerjoin(
        AssessmentSample,
        (AssessmentSample.snapshot_id == AssessmentSnapshot.id)
        & (AssessmentSample.slot == SLOT_PRIMARY),
    )
    target = with_judge
    if report_only and session_id:
        target = target.where(Report.session_id == UUID(session_id))
    fallback = (
        select(Turn.session_id)
        .where(
            Turn.session_id == TrainingSession.id,
            Turn.state == TurnState.COMPLETE.value,
            Turn.role_mode == "script_fallback",
        )
        .exists()
    )
    # 量表是冻结的，单个系列可能有数千份报告。每个可见版本只传输一份量表正文。
    # 按本次查询确定首行，即使首行不能计分，也不能丢掉该版本后续报告的量表。
    order = (Report.published_at.asc().nulls_first(), Report.id.asc())
    first_for_rubric = func.row_number().over(partition_by=RubricVersion.id, order_by=order) == 1
    records = session.execute(
        target.add_columns(
            TrainingSession, Release.scenario_stable_key, RubricVersion.id,
            case((first_for_rubric, RubricVersion.dimensions)),
            AssessmentSnapshot.provider_profile, AssessmentSample.judge_provider,
            AssessmentSample.judge_model_id, AssessmentSnapshot.scorer_policy_version,
            PromptVersion.version, RubricVersion.language, RubricVersion.input_contract, fallback,
        )
        .join(RubricVersion, RubricVersion.id == AssessmentSnapshot.rubric_version_id)
        .outerjoin(PromptVersion, PromptVersion.id == AssessmentSnapshot.prompt_version_id)
        .options(
            load_only(Report.session_id, Report.release_id, Report.quality, Report.comparison_key,
                      Report.published_at, Report.overall_score),
            load_only(TrainingSession.release_id, TrainingSession.modality, TrainingSession.controlled_mode,
                      TrainingSession.state, TrainingSession.report_ready_at),
        )
        .options(selectinload(Report.criterion_results).load_only(
            CriterionResult.dimension_code, CriterionResult.criterion_code,
            CriterionResult.level, CriterionResult.status,
        ))
        .order_by(*order)
    ).all()

    groups: dict[str, dict] = {}
    incomparable: list[dict] = []
    candidates: dict[str, list[_Measurement]] = {
        "simulated": [], "external": [],
    }
    baseline = None
    last_practice: dict[str, datetime] = {}
    frozen_dimensions: dict[UUID, list[dict]] = {}
    for (
        report, training, scenario, rubric_id, dimensions, profile, judge, model, policy, prompt,
        language, input_contract, used_fallback,
    ) in records:
        if dimensions is not None:
            frozen_dimensions[rubric_id] = dimensions
        # 只用可见的完成时间决定复练顺序。不可比记录的分数仍不参与下方弱项计算。
        completed = report.published_at or training.report_ready_at
        if training.state == SessionState.REPORT_READY.value and completed is not None:
            last_practice[scenario] = max(completed, last_practice.get(scenario, completed))
        mode = _assessment_mode(profile, judge)
        identity = {
            "sessionId": str(report.session_id),
            "scenarioStableKey": scenario,
            "measuredAt": iso_utc(report.published_at),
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
            {"dimensions": frozen_dimensions[rubric_id]}, report.criterion_results
        )
        if mode == "external" and baseline is None:
            baseline = {
                "sessionId": str(report.session_id),
                "reportId": str(report.id),
                "measuredAt": iso_utc(report.published_at),
                "quality": report.quality,
            }
        # 同一旧比较键可能来自不同云评审规则。保留各自的点和单次建议，禁止跨场次求均值。
        isolated = mode == "external" and not has_frozen_review_protocol(profile)
        key = _series_key(report, training, mode, isolated=isolated)
        protocol = key if isolated else _recommendation_protocol(
            profile, judge, model, policy=policy, prompt=prompt, language=language,
            input_contract=input_contract, modality=training.modality, series=key,
            controlled_mode=training.controlled_mode,
        )
        candidates[mode].append(_Measurement(scenario, key, protocol, report, scores))
        group = groups.setdefault(key, {
            "seriesId": key,
            "scenarioStableKey": scenario,
            "assessmentMode": mode,
            "comparisonGroup": _comparison_group(report),
            "points": [],
        })
        group["points"].append({
            "sessionId": str(report.session_id),
            "measuredAt": iso_utc(report.published_at),
            "quality": report.quality,
            "overallScore": float(report.overall_score)
            if report.overall_score is not None else None,
            "dimensionScores": scores,
            "releaseId": str(report.release_id),
        })

    # 单次有效测量也返回点。前端只为同组的两次及以上测量连线。
    keys = sorted(key for key in groups if report_only or not cursor or key > cursor)
    page = [groups[key] for key in keys[:max(1, limit)]]
    next_cursor = page[-1]["seriesId"] if page and len(page) < len(keys) else None
    if session_id:
        selected = [
            item for bucket in candidates.values() for item in bucket
            if str(item.report.session_id) == session_id
        ]
    else:
        selected = _latest_compatible(candidates["external"] or candidates["simulated"])

    if report_only and baseline:
        # 与 _assessment_mode 的 external 条件保持一致。已清理的样本仍可依冻结配置判定。
        profile = AssessmentSnapshot.provider_profile
        configured = profile["judge"]["provider"].as_string()
        actual = AssessmentSample.judge_provider
        first_external = session.scalar(
            with_judge.with_only_columns(Report.id)
            .where(
                Report.quality == Quality.COMPLETE.value, Report.comparison_key != "",
                ~fallback, profile["status"].as_string() == "approved",
                configured.in_(_EXTERNAL_JUDGES), actual.is_(None) | (actual == configured),
            )
            .order_by(*order).limit(1)
        )
        if str(first_external) != baseline["reportId"]:
            baseline = None

    if report_only and selected:
        # 轮换还需知道各题最近完成时间，包括不可比的练习。数据库只返回每题一行。
        latest = func.max(func.coalesce(Report.published_at, TrainingSession.report_ready_at))
        rows = session.execute(
            visible.with_only_columns(Release.scenario_stable_key, latest)
            .where(TrainingSession.state == SessionState.REPORT_READY.value)
            .group_by(Release.scenario_stable_key)
        )
        last_practice = {key: value for key, value in rows if value is not None}

    return {
        "schemaVersion": "1.0.0",
        "baseline": baseline,
        "series": page,
        "incomparable": incomparable,
        "recommendations": _recommendations(
            session, [(item.report, item.scores) for item in selected],
            single=bool(session_id), last_practice=last_practice,
            source_by_release={item.report.release_id: item.scenario for item in selected},
        ),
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
    last_practice: dict[str, datetime] | None = None,
    source_by_release: dict[UUID, str] | None = None,
) -> list[dict]:
    if not reports:
        return [] if single else [{
            "reason": "完成一次有充分证据的练习后可查看专项建议。",
            "scenarioStableKeys": [],
            "status": "need_measurement",
        }]
    # 不同任务可能用同一个维度代码绑定不同指标或权重，只在同一发布与比较键内求均值。
    scores: dict[tuple[UUID, str | None, str], list[float]] = {}
    levels: dict[tuple[UUID, str | None, str], dict[str, list[int]]] = {}
    for report, dimension_scores in reports:
        series = (report.release_id, report.comparison_key)
        for code, score in dimension_scores.items():
            if score is not None:
                scores.setdefault((*series, code), []).append(score)
        for row in report.criterion_results:
            if dimension_scores.get(row.dimension_code) is None:
                continue
            if row.status == CriterionStatus.OBSERVED.value and row.level is not None:
                observed = levels.setdefault((*series, row.dimension_code), {})
                observed.setdefault(row.criterion_code, []).append(row.level)
    ranked = []
    for scope, values in scores.items():
        average = sum(values) / len(values)
        observed = levels.get(scope, {})
        if not observed:
            continue
        level, criterion = min((sum(v) / len(v), c) for c, v in observed.items())
        if average < 75 or level <= 3:
            release, _, code = scope
            source = (source_by_release or {}).get(release, "").upper()
            ranked.append((average, level, -len(values), code, criterion, source))
    if not ranked:
        return []
    scenarios = _published_scenarios(session)
    practiced = last_practice or {}
    first_choices: dict[str, int] = {}
    results: list[dict] = []
    seen: set[str] = set()
    for average, level, neg_count, code, criterion, source in sorted(ranked):
        if len(results) >= RECOMMENDATION_LIMIT:
            break
        if code in seen:
            continue
        seen.add(code)
        basis = "本次" if neg_count == -1 else f"同组 {-neg_count} 次平均"
        origin = f"{source} {basis}" if source and not single else basis
        reason = f"{origin}维度分 {average:.1f}/100，指标 {criterion} 为 {level:.1f} 级。"
        matches = {
            key for key, dimensions in scenarios
            if _rubric_binds_dimension(dimensions, code, criterion)
        }
        # 先日常后保留，优先尚未练过的题。在同档中分散首选，再优先最久未练。
        # 同等条件按指标与题号的固定摘要打破编号偏置，不使用用户标识或随机数。
        ordered = sorted(matches, key=lambda key: (
            key in RESERVED_FORM_KEYS,
            key in practiced,
            first_choices.get(key, 0),
            practiced.get(key),
            hashlib.sha256(f"{criterion}|{key}".encode()).digest(),
            key,
        ))
        if ordered:
            first_choices[ordered[0]] = first_choices.get(ordered[0], 0) + 1
        else:
            reason += "当前没有可练习该指标的已发布任务，可先回看报告并改写作答。"
        results.append({
            "dimensionCode": code,
            "criterionCode": criterion,
            "reason": reason,
            "scenarioStableKeys": ordered,
            "status": "available",
        })
    return results


def _rubric_binds_dimension(
    dimensions: list[dict] | None, dimension_code: str, criterion_code: str | None = None,
) -> bool:
    """指定指标时，只有该指标在对应维度可评分才算匹配。"""
    codes = bound_criterion_codes(dimensions)
    if criterion_code is not None:
        return criterion_code.partition(".")[0] == dimension_code and criterion_code in codes
    return any(code.partition(".")[0] == dimension_code for code in codes)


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
