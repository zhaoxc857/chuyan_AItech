"""评分稳定性、规则聚合与报告组装（领域规则）。

口径来源：docs/ai-and-scoring.md §3.3–§3.5、contracts/schemas/report.schema.json、
contracts/fixtures/report-receipt-sample.json，以及 9 组合成样例
（content/c01/samples/*.json）的 expected 字段。

三条容易搞错、这里显式固定的规则：

1. **维度分** ``25 × (固定权重加权等级均值 − 1)``，只在**已观察到**的绑定行为上求均值；
   未观察到的不参与、不记 0。
2. **维度状态**：该维任一**必需**绑定指标未观察到 → ``not_observed``（score=null）；
   一个绑定的都没有 → ``not_applicable``；否则 ``observed``。
3. **综合分**：仅当全部维度都 observed（``quality=complete``）才按冻结权重聚合；
   否则 null，不得以默认分冒充诊断。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from career_sim.clock import iso_utc
from career_sim.domain.evidence import (
    AcceptedCriterion,
    EvidenceVerification,
    VerifiedEvidence,
)
from career_sim.enums import CriterionStatus, DimensionStatus, NotObservedReason, Quality

#: 展示小数位（rubric.aggregation.displayDecimals）。
DISPLAY_DECIMALS = 1

#: 覆盖率小数位（golden 样例用 2 位）。
COVERAGE_DECIMALS = 2

#: 未观察到时的兜底原因：评审没给原因时，不能猜「没机会」，只能记为无有效证据。
DEFAULT_NOT_OBSERVED_REASON = NotObservedReason.NO_VALID_EVIDENCE.value

NOTICE = "本报告仅描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。"
EXPORT_NOTICE = "本导出为个人脱敏副本，仅用于培训用途自查。"
EXPORT_EXCLUDES = (
    "internal_job_ids",
    "provider_raw_outputs",
    "assessment_samples",
    "other_party_authorized_data",
)


def _round(value: float, digits: int) -> float:
    """十进制四舍五入（避免 Python round 的银行家舍入把 83.35 变成 83.3）。"""
    quantum = Decimal(1).scaleb(-digits)
    return float(Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP))


# ---------------------------------------------------------------------------
# 采样策略
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SamplingPolicy:
    """scorerPolicy.sampling 的结构化视图。"""

    primary_samples: int = 1
    resamples: int = 1
    temperature: float = 0.2
    agreement_tolerance: int = 1
    tie_break: str = "first_valid_primary"
    max_additional_reviews: int = 1
    on_disagreement: str = "abstain_with_disagreement"
    # Ref-v5 resolves opposite endpoints before applying the ordinary pair rule.
    abstain_on_extremes: bool = False
    # 新版普通练习允许后两次评审共同确认首轮未找到的正向或负向证据。
    bidirectional_evidence: bool = False

    @property
    def explain_disagreements(self) -> bool:
        return self.abstain_on_extremes or self.bidirectional_evidence

    @classmethod
    def from_pack(cls, raw: dict[str, Any]) -> SamplingPolicy:
        return cls(
            primary_samples=max(1, int(raw.get("primarySamples", 1))),
            resamples=max(0, int(raw.get("resamples", 1))),
            temperature=float(raw.get("temperature", 0.2)),
            agreement_tolerance=max(0, int(raw.get("agreementTolerance", 1))),
            tie_break=str(raw.get("tieBreak", "first_valid_primary")),
            max_additional_reviews=max(0, int(raw.get("maxAdditionalReviews", 1))),
            on_disagreement=str(raw.get("onDisagreement", "abstain_with_disagreement")),
        )


# ---------------------------------------------------------------------------
# 稳定性裁决
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedCriterion:
    """一条指标的最终采信结论（含复采样稳定性）。"""

    code: str
    status: str
    level: int | None = None
    not_observed_reason: str | None = None
    evidence: tuple[VerifiedEvidence, ...] = ()
    finding: str | None = None
    action: str | None = None
    example: str | None = None
    note: str | None = None
    stability: dict[str, Any] | None = None
    # A third sample cannot undo a conflict between the two endpoints.
    terminal_conflict: bool = False


def _accepted_by_code(
    verification: EvidenceVerification | None,
) -> dict[str, AcceptedCriterion]:
    if verification is None:
        return {}
    return {item.code: item for item in verification.accepted}


def _stability_block(
    primary_level: int | None,
    resample_level: int | None,
    delta: int,
    agreement: str,
) -> dict[str, Any]:
    return {
        "samples": 2,
        "primaryLevel": primary_level,
        "resampleLevel": resample_level,
        "delta": delta,
        "agreement": agreement,
    }


def _confirm_single_grade(
    grade: AcceptedCriterion,
    third: AcceptedCriterion | None,
    *,
    from_primary: bool,
    tolerance: int,
) -> ResolvedCriterion:
    """前两次只有一条可采信评分，须由独立复评确认，保留原采样槽位。"""
    if (
        grade.level is not None and third is not None
        and third.status == CriterionStatus.OBSERVED.value and third.level is not None
    ):
        gap = abs(grade.level - third.level)
        if gap <= tolerance:
            stability = _stability_block(
                grade.level if from_primary else None,
                None if from_primary else grade.level,
                gap, "exact" if gap == 0 else "within_tolerance",
            )
            stability.update(samples=3, adjudicationLevel=third.level)
            return _observed(grade, stability=stability)
    return ResolvedCriterion(
        code=grade.code,
        status=CriterionStatus.NOT_OBSERVED.value,
        not_observed_reason=NotObservedReason.RATER_DISAGREEMENT.value,
        note=(
            "复采样缺少可核对的证据，未取得两次一致的有效评分。" if from_primary
            else "首次评审未找到证据，后续评审未取得两次一致的有效评分。"
        ),
    )


def resolve_criteria(
    *,
    bound_criteria: tuple[str, ...],
    primary: EvidenceVerification | None,
    resample: EvidenceVerification | None = None,
    adjudicate: EvidenceVerification | None = None,
    policy: SamplingPolicy | None = None,
) -> list[ResolvedCriterion]:
    """把多个采样槽位的评审结果合并成每条指标的最终结论。

    两次一致时取主采样。复评时取容差内最接近的一对中较早的有效样本，
    状态、等级、证据、诊断文案始终来自同一条采样。
    主采样拒收（错引、跨快照、引用角色话轮）→ 该指标 ``not_observed``，
    绝不采信模型自报的等级（content/c01/samples/c01-misquote.json 的口径）。

    仍不一致 → 按 ``onDisagreement=abstain_with_disagreement`` 弃权并标
    ``rater_disagreement``，**不是** 0 分。
    """
    policy = policy or SamplingPolicy()
    primary_map = _accepted_by_code(primary)
    resample_map = _accepted_by_code(resample)
    adjudicate_map = _accepted_by_code(adjudicate)
    tolerance = policy.agreement_tolerance

    resolved: list[ResolvedCriterion] = []
    for code in bound_criteria:
        main = primary_map.get(code)
        other = resample_map.get(code)
        third = adjudicate_map.get(code)

        if main is None:
            # 主采样没有这条（评审漏输出，或候选被服务端拒收）→ 无有效证据。
            resolved.append(
                ResolvedCriterion(
                    code=code,
                    status=CriterionStatus.NOT_OBSERVED.value,
                    not_observed_reason=DEFAULT_NOT_OBSERVED_REASON,
                    note="本次评审未给出可采信的结论，按无有效证据处理，不计低分。",
                )
            )
            continue

        # An additional review can have been requested for a different item.
        # Check *all* accepted observations before selecting an agreeing pair.
        if policy.abstain_on_extremes and {1, 5}.issubset(
            item.level for item in (main, other, third)
            if item is not None and item.status == CriterionStatus.OBSERVED.value
        ):
            resolved.append(ResolvedCriterion(
                code=code,
                status=CriterionStatus.NOT_OBSERVED.value,
                not_observed_reason=NotObservedReason.RATER_DISAGREEMENT.value,
                terminal_conflict=True,
                note="同一份作答的评审结果中同时出现 1 级和 5 级。分歧过大，本项暂不评分，不计为零分。",
            ))
            continue

        if main.status != CriterionStatus.OBSERVED.value or main.level is None:
            # 只复核评审自身的缺证判断。拒收/漏项已在上面退出，原话冲突、
            # 越界引文等服务端拦截会附带说明，不得把这些结果改判为有分。
            if (
                policy.bidirectional_evidence and policy.resamples > 0
                and main.status == CriterionStatus.NOT_OBSERVED.value
                and main.not_observed_reason == DEFAULT_NOT_OBSERVED_REASON and not main.note
                and other is not None and other.status == CriterionStatus.OBSERVED.value
                and other.level is not None
            ):
                resolved.append(_confirm_single_grade(other, third, from_primary=False, tolerance=tolerance))
                continue
            resolved.append(
                ResolvedCriterion(
                    code=code,
                    status=main.status,
                    not_observed_reason=main.not_observed_reason
                    or DEFAULT_NOT_OBSERVED_REASON,
                    note=main.note,
                )
            )
            continue

        # ---- observed：算稳定度 ----
        if other is None or other.status != CriterionStatus.OBSERVED.value or other.level is None:
            if policy.resamples == 0:
                resolved.append(_observed(main, stability=None))
                continue
            resolved.append(_confirm_single_grade(main, third, from_primary=True, tolerance=tolerance))
            continue

        delta = abs(int(main.level) - int(other.level))
        if delta <= tolerance:
            agreement = "exact" if delta == 0 else "within_tolerance"
            stability = _stability_block(main.level, other.level, delta, agreement)
            # Another criterion may have required an extra sample. Retain that
            # observation without changing the agreeing pair or its original score.
            if third is not None and third.status == CriterionStatus.OBSERVED.value and third.level is not None:
                stability.update(samples=3, adjudicationLevel=third.level)
            resolved.append(_observed(main, stability=stability))
            continue

        # ---- 超过容忍度：最多追加一次复评 ----
        if third is not None and third.status == CriterionStatus.OBSERVED.value and third.level is not None:
            main_gap = abs(main.level - third.level)
            other_gap = abs(other.level - third.level)
            gap = min(main_gap, other_gap)
            if gap <= tolerance:
                chosen = main if main_gap <= other_gap else other
                stability = _stability_block(
                    main.level, other.level, gap, "exact" if gap == 0 else "within_tolerance"
                )
                stability.update(samples=3, adjudicationLevel=third.level)
                resolved.append(_observed(chosen, stability=stability))
                continue

        resolved.append(
            ResolvedCriterion(
                code=code,
                status=CriterionStatus.NOT_OBSERVED.value,
                not_observed_reason=NotObservedReason.RATER_DISAGREEMENT.value,
                note=(
                    f"两次独立复采样分别给出 {main.level} 与 {other.level} 级"
                    f"（差 {delta} > 容忍度 {tolerance}），追加复评后仍不一致，"
                    "按策略弃权；不计低分，也不渲染为 0。"
                ),
            )
        )

    return resolved


def _observed(main: AcceptedCriterion, *, stability: dict[str, Any] | None) -> ResolvedCriterion:
    return ResolvedCriterion(
        code=main.code,
        status=CriterionStatus.OBSERVED.value,
        level=int(main.level) if main.level is not None else None,
        evidence=tuple(main.evidence),
        finding=main.finding,
        action=main.action,
        example=main.example,
        note=main.note,
        stability=stability,
    )


# ---------------------------------------------------------------------------
# 规则聚合
# ---------------------------------------------------------------------------


@dataclass
class DimensionResult:
    code: str
    name: str
    status: str
    score: float | None
    weight: float
    criteria: list[str] = field(default_factory=list)
    observed_criteria: int = 0
    not_observed_reason: str | None = None


@dataclass
class Coverage:
    completed_turns: int
    max_completed_turns: int
    bound_criteria: int
    observed_criteria: int
    not_observed_criteria: int
    not_applicable_criteria: int
    required_criteria: int
    required_observed_criteria: int
    coverage_ratio: float
    required_coverage_ratio: float
    insufficient_coverage: bool


@dataclass
class Aggregation:
    dimensions: list[DimensionResult]
    coverage: Coverage
    quality: str
    overall_score: float | None
    overall_score_display: str | None
    disagreements: int = 0


def _dimension_weight(dimension: dict[str, Any]) -> float:
    try:
        return float(dimension.get("weight", 0))
    except (TypeError, ValueError):
        return 0.0


def weighted_dimension_score(
    dimension: dict[str, Any], levels: dict[str, int]
) -> float | None:
    """按量规中已观察绑定行为的权重计算 0–100 维度分。"""
    bound = [
        behavior
        for behavior in dimension.get("behaviors", [])
        if behavior.get("bound") is True and str(behavior.get("code", "")) in levels
    ]
    if not bound:
        return None

    numerator = 0.0
    denominator = 0.0
    for behavior in bound:
        code = str(behavior["code"])
        weight = _dimension_weight(behavior) or 1.0
        numerator += weight * float(levels[code])
        denominator += weight
    if denominator == 0:
        return None
    return _round(25.0 * (numerator / denominator - 1.0), DISPLAY_DECIMALS)


def aggregate(
    rubric: dict[str, Any],
    resolved: list[ResolvedCriterion],
    *,
    completed_turns: int,
    max_completed_turns: int,
) -> Aggregation:
    """按冻结权重聚合维度分、覆盖与综合分。"""
    by_code = {item.code: item for item in resolved}

    bound_codes: list[str] = []
    required_codes: list[str] = []
    dimension_results: list[DimensionResult] = []
    observed_dimension_weight = 0.0
    total_weight = 0.0
    weighted_sum = 0.0

    for dimension in rubric.get("dimensions", []):
        code = str(dimension.get("code", ""))
        behaviors = list(dimension.get("behaviors", []))
        bound = [b for b in behaviors if b.get("bound") is True]
        dim_bound_codes = [str(b["code"]) for b in bound]
        dim_required = [
            str(b["code"])
            for b in bound
            if b.get("required") is True
        ] or [str(m) for m in dimension.get("requiredMetrics", [])]

        bound_codes.extend(dim_bound_codes)
        required_codes.extend(dim_required)

        weight = _dimension_weight(dimension)
        total_weight += weight

        observed = [
            by_code[c]
            for c in dim_bound_codes
            if c in by_code and by_code[c].status == CriterionStatus.OBSERVED.value
        ]
        observed_count = len(observed)

        if not dim_bound_codes:
            # 未配置维度 → not_applicable（rubric.aggregation.unconfiguredDimension）
            status = DimensionStatus.NOT_APPLICABLE.value
            score: float | None = None
            reason: str | None = None
        elif not observed or any(
            c not in by_code or by_code[c].status != CriterionStatus.OBSERVED.value
            for c in dim_required
        ):
            # 一个绑定的都没观察到，或必需指标缺失 → 整维 not_observed
            status = DimensionStatus.NOT_OBSERVED.value
            score = None
            missing_required = [
                c
                for c in dim_required
                if c not in by_code or by_code[c].status != CriterionStatus.OBSERVED.value
            ]
            if missing_required:
                reason = next(
                    (
                        by_code[c].not_observed_reason
                        for c in missing_required
                        if c in by_code and by_code[c].not_observed_reason
                    ),
                    DEFAULT_NOT_OBSERVED_REASON,
                )
            else:
                reason = next(
                    (by_code[c].not_observed_reason for c in dim_bound_codes if c in by_code and by_code[c].not_observed_reason),
                    DEFAULT_NOT_OBSERVED_REASON,
                )
        else:
            status = DimensionStatus.OBSERVED.value
            reason = None
            score = weighted_dimension_score(
                dimension,
                {
                    item.code: int(item.level)
                    for item in observed
                    if item.level is not None
                },
            ) or 0.0
            observed_dimension_weight += weight
            weighted_sum += weight * score

        dimension_results.append(
            DimensionResult(
                code=code,
                name=str(dimension.get("name", code)),
                status=status,
                score=_round(score, DISPLAY_DECIMALS) if score is not None else None,
                weight=weight,
                criteria=dim_bound_codes,
                observed_criteria=observed_count,
                not_observed_reason=reason,
            )
        )

    # ---- 覆盖 ----
    observed_criteria = sum(
        1
        for code in bound_codes
        if code in by_code and by_code[code].status == CriterionStatus.OBSERVED.value
    )
    not_observed_criteria = sum(
        1
        for code in bound_codes
        if code in by_code and by_code[code].status == CriterionStatus.NOT_OBSERVED.value
    )
    not_applicable_criteria = sum(
        1
        for code in bound_codes
        if code in by_code and by_code[code].status == CriterionStatus.NOT_APPLICABLE.value
    )
    required_observed = sum(
        1
        for code in required_codes
        if code in by_code and by_code[code].status == CriterionStatus.OBSERVED.value
    )
    bound_total = len(bound_codes)
    required_total = len(required_codes)
    coverage_ratio = observed_criteria / bound_total if bound_total else 0.0
    required_coverage_ratio = (
        required_observed / required_total if required_total else 0.0
    )
    # 「提前提交导致覆盖不足」：必需指标没全覆盖，且已完成轮次不到任务允许上限的一半。
    # （golden 样例 9 组全部符合：unobserved/empty 为 true，其余为 false。）
    insufficient = (required_observed < required_total) and (
        completed_turns * 2 < max_completed_turns
    )
    coverage = Coverage(
        completed_turns=completed_turns,
        max_completed_turns=max_completed_turns,
        bound_criteria=bound_total,
        observed_criteria=observed_criteria,
        not_observed_criteria=not_observed_criteria,
        not_applicable_criteria=not_applicable_criteria,
        required_criteria=required_total,
        required_observed_criteria=required_observed,
        coverage_ratio=_round(coverage_ratio, COVERAGE_DECIMALS),
        required_coverage_ratio=_round(required_coverage_ratio, COVERAGE_DECIMALS),
        insufficient_coverage=insufficient,
    )

    # ---- 质量与综合分 ----
    scored_dimensions = [d for d in dimension_results if d.score is not None]
    if not scored_dimensions:
        quality = Quality.INSUFFICIENT.value
    elif len(scored_dimensions) == len(dimension_results):
        quality = Quality.COMPLETE.value
    else:
        quality = Quality.PARTIAL.value

    if quality == Quality.COMPLETE.value and observed_dimension_weight > 0:
        overall = weighted_sum / observed_dimension_weight
        overall_score: float | None = _round(overall, DISPLAY_DECIMALS)
        overall_display = f"{overall_score:.1f}"
    else:
        overall_score = None
        overall_display = None

    return Aggregation(
        dimensions=dimension_results,
        coverage=coverage,
        quality=quality,
        overall_score=overall_score,
        overall_score_display=overall_display,
        disagreements=sum(
            by_code[c].not_observed_reason == NotObservedReason.RATER_DISAGREEMENT.value
            for c in bound_codes if c in by_code
        ),
    )


# ---------------------------------------------------------------------------
# 报告组装
# ---------------------------------------------------------------------------


def build_report_payload(
    *,
    report_id: uuid.UUID,
    session_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    scenario_stable_key: str,
    scenario_title: str,
    release_id: uuid.UUID,
    resolved: list[ResolvedCriterion],
    aggregation: Aggregation,
    comparison_key: dict[str, Any],
    generated_by: dict[str, Any],
    generated_at,
    summary: str,
    samples_used: int,
    notice: str = NOTICE,
    auxiliary_metrics: dict[str, Any] | None = None,
    low_grade_guidance: bool = False,
) -> dict[str, Any]:
    """按 contracts/schemas/report.schema.json 组装报告（固定模板，不再调模型）。"""
    criteria_payload: list[dict[str, Any]] = []
    for item in sorted(resolved, key=lambda entry: entry.code):
        entry: dict[str, Any] = {
            "schemaVersion": "1.0.0",
            "code": item.code,
            "status": item.status,
        }
        if item.status == CriterionStatus.OBSERVED.value:
            entry["level"] = item.level
            entry["evidence"] = [
                {
                    "utteranceId": span.utterance_id,
                    "segmentId": span.segment_id,
                    "quote": span.quote,
                    "startCp": span.start_cp,
                    "endCp": span.end_cp,
                }
                for span in item.evidence
            ]
            if low_grade_guidance and item.level in (1, 2):
                entry["finding"] = item.finding or "评审给出了较低等级，但没有说明具体理由。"
                entry["action"] = item.action or "对照当时的问题，找出原话中需要改动的一句，试着重新回答。"
                entry["example"] = item.example or "通用示例「我重新说一下。【直接回应问题】，依据是【已核实的信息】。」"
            else:
                entry["finding"] = item.finding or "本次观察到相应行为。"
                entry["action"] = item.action or "下一次可保持当前做法。"
                entry["example"] = item.example or "示范：请按本次报告的行动建议继续练习。"
            if item.stability is not None:
                entry["stability"] = dict(item.stability)
        else:
            entry["notObservedReason"] = item.not_observed_reason
            if item.note:
                entry["note"] = item.note
        criteria_payload.append(entry)

    dimensions_payload = [
        {
            "code": dimension.code,
            "name": dimension.name,
            "status": dimension.status,
            "score": dimension.score,
            "weight": dimension.weight,
            "criteria": dimension.criteria,
            "observedCriteria": dimension.observed_criteria,
            **(
                {"notObservedReason": dimension.not_observed_reason}
                if dimension.not_observed_reason
                else {}
            ),
        }
        for dimension in aggregation.dimensions
    ]

    coverage = aggregation.coverage
    payload: dict[str, Any] = {
        "schemaVersion": "1.0.0",
        "reportId": str(report_id),
        "sessionId": str(session_id),
        "snapshotId": str(snapshot_id),
        "scenarioStableKey": scenario_stable_key,
        "scenarioTitle": scenario_title,
        "releaseId": str(release_id),
        "state": "REPORT_READY",
        "quality": aggregation.quality,
        "overallScore": aggregation.overall_score,
        "overallScoreDisplay": aggregation.overall_score_display,
        "summary": summary,
        "dimensions": dimensions_payload,
        "criteria": criteria_payload,
        "coverage": {
            "completedTurns": coverage.completed_turns,
            "maxCompletedTurns": coverage.max_completed_turns,
            "boundCriteria": coverage.bound_criteria,
            "observedCriteria": coverage.observed_criteria,
            "notObservedCriteria": coverage.not_observed_criteria,
            "notApplicableCriteria": coverage.not_applicable_criteria,
            "requiredCriteria": coverage.required_criteria,
            "requiredObservedCriteria": coverage.required_observed_criteria,
            "coverageRatio": coverage.coverage_ratio,
            "requiredCoverageRatio": coverage.required_coverage_ratio,
            "insufficientCoverage": coverage.insufficient_coverage,
        },
        "comparisonKey": comparison_key,
        "generatedBy": {**generated_by, "samples": samples_used},
        "generatedAt": iso_utc(generated_at),
        "notice": notice,
    }
    if auxiliary_metrics is not None:
        payload["auxiliaryMetrics"] = auxiliary_metrics
    return payload


def build_summary(aggregation: Aggregation, scenario_title: str, *, explain_disagreements: bool = True) -> str:
    """模板生成的整体结论；证据不足时明确说明，不给分。"""
    coverage = aggregation.coverage
    conflicts = aggregation.disagreements if explain_disagreements else 0
    caution = f"有 {conflicts} 项评审存在分歧，暂不评分，不计为零分。" if conflicts else ""
    if aggregation.quality == Quality.INSUFFICIENT.value:
        if conflicts:
            return (
                f"本次「{scenario_title}」练习中，{coverage.observed_criteria}/{coverage.bound_criteria} "
                f"项指标已采纳。{caution}各维度的必需指标尚未全部确认，暂不计算维度分和综合分。"
            )
        if coverage.observed_criteria:
            return (
                f"本次「{scenario_title}」练习中，{coverage.observed_criteria}/{coverage.bound_criteria} "
                "项指标有作答依据。你可以先看这些指标的评语和原话。"
                "各维度的必需指标还没有覆盖完整，暂不计算维度分和综合分。"
            )
        return (
            f"本次「{scenario_title}」练习中，暂未找到足以评分的作答依据。"
            "下次可以结合具体例子回答追问。未观察到的指标不计为零分。"
        )
    # 只按展示精度比较有分的维度。相同分数不按量规顺序挑出一个代表。
    by_score: dict[float, list[str]] = {}
    for dimension in aggregation.dimensions:
        if dimension.score is not None:
            shown = _round(dimension.score, DISPLAY_DECIMALS)
            by_score.setdefault(shown, []).append(dimension.name)
    parts: list[str] = []
    if len(by_score) == 1:
        score, names = next(iter(by_score.items()))
        if len(names) == 1:
            parts.append(f"仅「{names[0]}」有维度分，暂时无法比较各维度表现")
        else:
            parts.append(f"已计分的 {len(names)} 个维度均为 {score:.{DISPLAY_DECIMALS}f} 分")
    elif by_score:
        high, low = by_score[max(by_score)], by_score[min(by_score)]
        parts.append(f"「{high[0]}」表现最好" if len(high) == 1 else f"{len(high)} 个维度并列最高")
        parts.append(f"「{low[0]}」还有提升空间" if len(low) == 1 else f"{len(low)} 个维度并列最低")
    if coverage.insufficient_coverage:
        parts.append(
            f"本次有 {coverage.required_criteria - coverage.required_observed_criteria} "
            + ("项必需指标未确认，相关维度不计分" if conflicts else "项必需指标未观察到，相关维度不计分")
        )
    body = "，".join(parts) if parts else "各维度表现接近"
    if aggregation.quality == Quality.PARTIAL.value:
        if conflicts:
            return (
                f"本次「{scenario_title}」练习中，{body}。"
                f"已采纳 {coverage.observed_criteria}/{coverage.bound_criteria} 项指标。"
                f"{caution}部分维度暂未计分，因此不给出任务综合分。"
            )
        return (
            f"本次「{scenario_title}」练习中，{body}。"
            f"已观察 {coverage.observed_criteria}/{coverage.bound_criteria} 项绑定指标，"
            "部分维度因缺少可采信证据未计分，因此不给出任务综合分。"
        )
    return (
        f"本次「{scenario_title}」练习中，{body}。"
        f"已观察 {coverage.observed_criteria}/{coverage.bound_criteria} 项绑定指标，"
        f"任务综合分 {aggregation.overall_score_display}。{caution}"
    )


__all__ = [
    "DISPLAY_DECIMALS",
    "EXPORT_EXCLUDES",
    "EXPORT_NOTICE",
    "NOTICE",
    "Aggregation",
    "Coverage",
    "DimensionResult",
    "ResolvedCriterion",
    "SamplingPolicy",
    "aggregate",
    "build_report_payload",
    "build_summary",
    "resolve_criteria",
    "weighted_dimension_score",
]
