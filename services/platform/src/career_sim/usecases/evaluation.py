"""用例层：评分快照消费、稳定性裁决、报告发布与读取。

事务边界：报告 + 指标结果 + 证据句段 + 会话状态**同一个事务**提交
（docs/ai-and-scoring.md §3.5「原子发布」）。任一步失败整体回滚，
不会留下「会话已 REPORT_READY 但没有报告」的半成品。
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from career_sim.audio import count_spoken_chars, merge_acoustic_notices
from career_sim.content.pack import ReleasePack, digest_of
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    CriterionResult,
    EvidenceSpan,
    Job,
    JobState,
    Quality,
    Report,
    ReportStatus,
    SampleKind,
    SampleStatus,
    SessionState,
    TrainingSession,
    Turn,
    TurnState,
    Utterance,
    UtteranceKind,
)
from career_sim.domain.scoring import (
    Coverage,
    ResolvedCriterion,
    SamplingPolicy,
    aggregate,
    build_report_payload,
    build_summary,
    resolve_criteria,
)
from career_sim.enums import CriterionStatus, DimensionStatus
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.jobs.queue import EnqueueRequest
from career_sim.providers.profiles import (
    REVIEW_PROTOCOL_CHANGED,
    is_snapshot_profile_valid,
    provider_profile_digest,
    review_protocol_supported,
)
from career_sim.usecases.actor_provenance import actor_summary, conversation_end
from career_sim.usecases.release_content import release_pack_from_db


class EvaluationError(Exception):
    """评分流水线的永久性输入错误（不应重试）。"""


#: 报告构建作业类型。
REPORT_JOB_TYPE = "assessment.report_build"

#: 三个采样槽位。
SLOT_PRIMARY = "primary"
SLOT_RESAMPLE = "resample"
SLOT_ADJUDICATE = "adjudicate"

_SLOT_KIND = {
    SLOT_PRIMARY: SampleKind.PRIMARY,
    SLOT_RESAMPLE: SampleKind.RESAMPLE,
    SLOT_ADJUDICATE: SampleKind.ADDITIONAL_REVIEW,
}


def load_samples(
    session: Session, snapshot_id: uuid.UUID
) -> dict[str, AssessmentSample]:
    rows = list(
        session.execute(
            select(AssessmentSample).where(AssessmentSample.snapshot_id == snapshot_id)
        )
        .scalars()
        .all()
    )
    return {row.slot: row for row in rows}


def _require_sample_profiles(
    samples: dict[str, AssessmentSample], profile: dict[str, Any]
) -> None:
    """报告消费前核验服务端采样指纹；不从当前配置倒填历史调用身份。"""
    expected = provider_profile_digest(profile)
    legacy_mock = profile.get("status") == "simulated" and all(
        isinstance(profile.get(role), dict) and profile[role].get("provider") == "mock"
        for role in ("actor", "judge", "asr")
    )
    for sample in samples.values():
        if sample.status not in (SampleStatus.SUCCEEDED.value, SampleStatus.FAILED.value):
            continue
        parsed = sample.parsed or {}
        # 仅兼容既有全 mock 样本，不能借缺失指纹接纳历史外部模型结果。
        if (
            "providerProfileDigest" not in parsed
            and legacy_mock
            and sample.judge_provider == "mock"
        ):
            continue
        if parsed.get("providerProfileDigest") != expected:
            raise EvaluationError(
                f"采样槽位 {sample.slot} 的供应商配置指纹缺失或不一致，"
                "已停止报告构建；不会混用旧样本或自动追加付费复评。"
            )


def require_evaluation_content(
    pack: ReleasePack,
    samples: dict[str, AssessmentSample],
    *,
    frozen_digest: str | None,
    dispatched_digest: str | None = None,
) -> str:
    """绑定提交及实际派发内容，不从当前发布行倒填历史内容身份。"""
    actual = digest_of(pack)
    if actual != pack.digest:
        raise EvaluationError("发布内容与发布摘要不一致，已停止评分和报告构建。")
    if actual != frozen_digest:
        raise EvaluationError(
            "提交快照的发布内容指纹缺失或不一致，已停止评分和报告构建；不会倒填历史身份。"
        )
    if dispatched_digest is not None and actual != dispatched_digest:
        raise EvaluationError("发布内容在评审期间发生变化，已丢弃晚到结果。")
    for sample in samples.values():
        if sample.status not in (SampleStatus.SUCCEEDED.value, SampleStatus.FAILED.value):
            continue
        if (sample.parsed or {}).get("releaseContentDigest") != actual:
            raise EvaluationError(
                f"采样槽位 {sample.slot} 的发布内容指纹缺失或不一致，"
                "已停止评分和报告构建；不会倒填历史身份或自动追加复评。"
            )
    return actual


def _value_of(value: Any) -> str:
    """枚举 → 字面量；已是字符串就原样返回。"""
    return value.value if hasattr(value, "value") else str(value)


def required_slots(session: Session, snapshot_id: uuid.UUID) -> tuple[str, ...]:
    """本次报告真正需要的采样槽位。

    基础是主采样 + 复采样；一旦出现过追加复评槽位，它也必须就位，
    否则报告会在「两次差超过容忍度」上反复打转。
    """
    slots = [SLOT_PRIMARY, SLOT_RESAMPLE]
    has_adjudicate = session.execute(
        select(AssessmentSample.id).where(
            AssessmentSample.snapshot_id == snapshot_id,
            AssessmentSample.slot == SLOT_ADJUDICATE,
        )
    ).scalar_one_or_none()
    if has_adjudicate is not None:
        slots.append(SLOT_ADJUDICATE)
    return tuple(slots)


def maybe_enqueue_report(
    session: Session,
    queue,
    *,
    snapshot: AssessmentSnapshot,
    training: TrainingSession,
) -> bool:
    """所需采样全部成功后入队报告构建；否则什么都不做。

    由评审处理器在写完自己那个槽位后调用。这样报告作业**不会**在供应商还在
    技术重试时空转消耗 attempts，也不会出现「采样没跑完就判质量」。
    """
    if training.deleted_at is not None or training.state != SessionState.SUBMITTED.value:
        return False
    session.flush()
    needed = required_slots(session, snapshot.id)
    rows = list(
        session.execute(
            select(AssessmentSample.slot, AssessmentSample.status).where(
                AssessmentSample.snapshot_id == snapshot.id,
                AssessmentSample.slot.in_(needed),
            )
        ).all()
    )
    by_slot = {str(slot): _value_of(status) for slot, status in rows}
    if any(by_slot.get(slot) != SampleStatus.SUCCEEDED.value for slot in needed):
        return False
    key = f"snapshot:{snapshot.id}:report"
    # 未执行的报告可以直接读取复评。若首次裁决仍持有租约，复评写回需独立入队。
    if SLOT_ADJUDICATE in needed and session.scalar(select(Job.id).where(
        Job.job_type == REPORT_JOB_TYPE, Job.logical_key == key, Job.state == JobState.LEASED,
    )) is not None:
        key += "_after_adjudication"
    queue.enqueue(
        session,
        EnqueueRequest(
            job_type=REPORT_JOB_TYPE,
            logical_key=key,
            payload={
                "snapshotId": str(snapshot.id),
                "sessionId": str(training.id),
            },
            target_kind="training_session",
            target_id=training.id,
        ),
    )
    return True


def _sample_verification(sample: AssessmentSample | None):
    """把库里存的 parsed 还原成 EvidenceVerification。

    ``AssessmentSample.parsed`` 由 JudgeScoreHandler 写入，形状为
    ``{"accepted": [...], "rejected": [...]}``；这里只取 accepted。
    """
    from career_sim.domain.evidence import (
        AcceptedCriterion,
        EvidenceVerification,
        VerifiedEvidence,
    )

    if sample is None or sample.status != SampleStatus.SUCCEEDED.value:
        return None
    parsed = sample.parsed or {}
    accepted_raw = parsed.get("accepted") or []
    verification = EvidenceVerification()
    for item in accepted_raw:
        evidence = tuple(
            VerifiedEvidence(
                utterance_id=str(span.get("utteranceId", "")),
                segment_id=str(span.get("segmentId", "")),
                quote=str(span.get("quote", "")),
                start_cp=int(span.get("startCp", 0)),
                end_cp=int(span.get("endCp", 0)),
                text_digest=str(span.get("textDigest", "")),
            )
            for span in item.get("evidence", [])
        )
        verification.accepted.append(
            AcceptedCriterion(
                code=str(item.get("code", "")),
                status=str(item.get("status", "")),
                level=item.get("level"),
                evidence=list(evidence),
                finding=item.get("finding"),
                action=item.get("action"),
                example=item.get("example"),
                not_observed_reason=item.get("notObservedReason"),
                note=item.get("note"),
            )
        )
    return verification


def _comparison_key(
    *,
    pack,
    judge_model_id: str,
    script_fallback_used: bool,
    modality: str,
    comparable: bool = True,
    profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    effective_profile = profile or pack.provider_profile
    return {
        "comparisonGroup": pack.comparison_group or "ungrouped",
        "equivalenceCalibrationVersion": "0.1.0",
        "scorerPolicyVersion": pack.scorer_policy_version,
        "rubricVersion": pack.rubric_version,
        "promptVersion": pack.prompt_version,
        "providerProfileId": str(effective_profile.get("profileId", "unknown")),
        "judgeModelId": judge_model_id,
        "language": "zh-CN",
        "inputContract": str(pack.rubric.get("inputContract") or "text_only"),
        "modality": modality,
        "scriptFallbackUsed": script_fallback_used,
        "comparable": comparable,
    }


def _script_fallback_used(session: Session, training: TrainingSession) -> bool:
    row = session.execute(
        select(Turn.id)
        .where(
            Turn.session_id == training.id,
            Turn.state == TurnState.COMPLETE.value,
            Turn.role_mode == "script_fallback",
        )
        .limit(1)
    ).scalar_one_or_none()
    return row is not None


def _completed_turn_count(session: Session, training: TrainingSession) -> int:
    from sqlalchemy import func

    return int(
        session.execute(
            select(func.count())
            .select_from(Turn)
            .where(
                Turn.session_id == training.id,
                Turn.state == TurnState.COMPLETE.value,
            )
        ).scalar()
        or 0
    )


def _utterance_ids_by_key(session: Session, training: TrainingSession) -> dict[str, uuid.UUID]:
    rows = list(
        session.execute(
            select(Utterance.utterance_key, Utterance.id).where(
                Utterance.session_id == training.id
            )
        ).all()
    )
    return {str(key): row_id for key, row_id in rows}


def _turn_id_by_utterance_key(
    session: Session, training: TrainingSession
) -> dict[str, uuid.UUID]:
    rows = list(
        session.execute(
            select(Utterance.utterance_key, Utterance.turn_id).where(
                Utterance.session_id == training.id
            )
        ).all()
    )
    return {str(key): turn_id for key, turn_id in rows}


def _generated_by(
    pack: ReleasePack,
    profile: dict[str, Any],
    judge_model_id: str,
    primary: AssessmentSample | None,
    actor: dict[str, str],
) -> dict[str, Any]:
    """角色取实际回复，评审取采样回执，提交配置仅用于标识评审方案。"""
    judge = profile.get("judge") or pack.judge_config
    provider = (primary.judge_provider if primary else None) or judge.get("provider", "unknown")
    return {
        "providerProfileId": "mock-poc-01" if provider == "mock" else str(profile.get("profileId", "unknown")),
        **actor,
        "judgeProvider": str(provider),
        "judgeModelId": judge_model_id,
        "scorerPolicyVersion": pack.scorer_policy_version,
        "promptVersion": pack.prompt_version,
        "pipeline": "actor_judge_separated",
    }


def _snapshot_policy(
    pack: ReleasePack, snapshot: AssessmentSnapshot, *, controlled_mode: bool,
) -> SamplingPolicy:
    """Use only the validated frozen profile here, never the current default."""
    policy = SamplingPolicy.from_pack(pack.sampling_policy)
    judge = snapshot.provider_profile["judge"]
    local_format = judge.get("localReviewFormat")
    return replace(
        policy,
        abstain_on_extremes=local_format in ("ref-v5", "ref-v6", "ref-v7"),
        bidirectional_evidence=not controlled_mode and (
            judge.get("reviewProtocol") == "rev-v5" or local_format == "ref-v7"
        ),
    )


def resolve_and_publish(
    session: Session,
    *,
    snapshot: AssessmentSnapshot,
    training: TrainingSession,
    now,
) -> dict[str, Any]:
    """读取采样槽位 → 稳定性裁决 → 聚合 → 原子发布报告。

    返回 ``{"status": "published"|"need_adjudication", ...}``。
    调用方负责 commit；本函数只写不提交。
    """
    pack = release_pack_from_db(session, snapshot.release_id)
    if not review_protocol_supported(snapshot.provider_profile):
        raise EvaluationError(REVIEW_PROTOCOL_CHANGED)
    if not is_snapshot_profile_valid(snapshot.provider_profile, pack.provider_profile):
        raise EvaluationError(
            "供应商配置与提交快照不一致，已停止报告构建；不会自动切换模型或追加复评。"
        )
    if snapshot.scorer_policy_version != pack.scorer_policy_version:
        raise EvaluationError(
            "评分策略版本与提交快照不一致，已停止报告构建；不会自动重评。"
        )
    samples = load_samples(session, snapshot.id)
    _require_sample_profiles(samples, snapshot.provider_profile)
    release_content_digest = require_evaluation_content(
        pack, samples, frozen_digest=snapshot.release_content_digest
    )
    # 先拒绝内容漂移，避免畸形策略的解析异常绕过永久失败门禁而触发技术重试。
    policy = _snapshot_policy(pack, snapshot, controlled_mode=bool(training.controlled_mode))

    primary = samples.get(SLOT_PRIMARY)
    resample = samples.get(SLOT_RESAMPLE)
    adjudicate = samples.get(SLOT_ADJUDICATE)

    # 主采样没跑完：等技术重试，不判质量。
    if primary is None or primary.status == SampleStatus.PENDING.value:
        return {"status": "waiting", "reason": "primary_sample_pending"}

    terminal = {
        SampleStatus.SUCCEEDED.value,
        SampleStatus.FAILED.value,
    }
    if primary.status not in terminal:
        return {"status": "waiting", "reason": "primary_sample_pending"}

    if primary.status == SampleStatus.FAILED.value:
        # 主采样彻底失败 → 始终无法解析输出 = SCORE_FAILED，不是 0 分。
        raise EvaluationError(
            f"主采样失败: {primary.error_code} {primary.error_detail or ''}".strip()
        )

    resample_verification = _sample_verification(resample)
    if resample is None or resample.status != SampleStatus.SUCCEEDED.value:
        return {"status": "waiting", "reason": "resample_sample_pending"}
    if adjudicate is not None and adjudicate.status != SampleStatus.SUCCEEDED.value:
        return {"status": "waiting", "reason": "adjudication_pending"}

    resolved = resolve_criteria(
        bound_criteria=pack.bound_criteria,
        primary=_sample_verification(primary),
        resample=resample_verification,
        adjudicate=_sample_verification(adjudicate),
        policy=policy,
    )

    # 需要追加复评：入队一个 adjudicate 采样，本次不发布。
    if _needs_adjudication(resolved, policy) and adjudicate is None:
        return {"status": "need_adjudication"}

    completed_turns = _completed_turn_count(session, training)
    aggregation = aggregate(
        pack.rubric,
        resolved,
        completed_turns=completed_turns,
        max_completed_turns=pack.max_completed_turns,
    )

    judge_model_id = primary.judge_model_id or "unknown"
    samples_used = len(samples) or 1
    script_fallback = _script_fallback_used(session, training)
    frozen_profile = snapshot.provider_profile or pack.provider_profile
    comparison = _comparison_key(
        pack=pack,
        judge_model_id=judge_model_id,
        script_fallback_used=script_fallback,
        modality=training.modality,
        comparable=aggregation.quality == Quality.COMPLETE.value,
        profile=frozen_profile,
    )
    generated_by = _generated_by(
        pack, frozen_profile, judge_model_id, primary, actor_summary(session, training.id, completed_turns)
    )

    report = session.execute(
        select(Report).where(Report.snapshot_id == snapshot.id)
    ).scalar_one_or_none()
    if report is None:
        # quality 是 NOT NULL，必须在构造时就给；放到 flush 之后赋值会得到
        # 一条 quality=NULL 的 INSERT（真实踩到过）。
        report = Report(
            snapshot_id=snapshot.id,
            session_id=training.id,
            principal_id=training.principal_id,
            release_id=snapshot.release_id,
            quality=Quality(aggregation.quality),
        )
        session.add(report)
        session.flush()

    # 质量与综合分以本次聚合为准；ORM 列是 Decimal(Numeric)。
    report.status = ReportStatus.PUBLISHED
    report.quality = Quality(aggregation.quality)
    training.quality = Quality(aggregation.quality)
    report.overall_score = (
        None
        if aggregation.overall_score is None
        else Decimal(str(aggregation.overall_score))
    )
    report.comparison_key = _comparison_key_string(
        comparison, release_content_digest=release_content_digest
    )
    report.coverage = _coverage_dict(aggregation.coverage)
    acoustic = _aggregate_session_acoustic(
        session,
        training.id,
        list(snapshot.answer_utterance_ids or []),
    )
    report.auxiliary_metrics = {"acoustic": acoustic} if acoustic is not None else None
    report.published_at = now

    _write_criterion_results(
        session,
        report=report,
        training=training,
        snapshot=snapshot,
        resolved=resolved,
    )

    training.state = SessionState.REPORT_READY
    training.report_ready_at = now
    training.revision = int(training.revision) + 1
    training.updated_at = now

    payload = build_report_payload(
        report_id=report.id,
        session_id=training.id,
        snapshot_id=snapshot.id,
        scenario_stable_key=pack.scenario_stable_key,
        scenario_title=pack.title,
        release_id=snapshot.release_id,
        resolved=resolved,
        aggregation=aggregation,
        comparison_key=comparison,
        generated_by=generated_by,
        generated_at=now,
        summary=build_summary(aggregation, pack.title, explain_disagreements=policy.explain_disagreements),
        low_grade_guidance=policy.bidirectional_evidence,
        samples_used=samples_used,
        auxiliary_metrics=report.auxiliary_metrics,
    )
    payload.update(conversation_end(session, training.id))
    return {"status": "published", "payload": payload, "quality": aggregation.quality}


def _aggregate_session_acoustic(
    session: Session,
    training_id: uuid.UUID,
    utterance_keys: list[str] | None = None,
) -> dict[str, Any] | None:
    stmt = (
        select(Utterance)
        .join(Turn, Utterance.turn_id == Turn.id)
        .where(
            Utterance.session_id == training_id,
            Utterance.kind == UtteranceKind.STUDENT_CONFIRMED.value,
            Turn.state == TurnState.COMPLETE.value,
        )
        .order_by(Utterance.ordinal.asc())
    )
    if utterance_keys:
        stmt = stmt.where(Utterance.utterance_key.in_(utterance_keys))
    rows = list(session.execute(stmt).scalars().all())

    voice_rows: list[tuple[dict[str, Any], Utterance]] = []
    for row in rows:
        if isinstance(row.quality, dict) and isinstance(row.quality.get("acoustic"), dict):
            voice_rows.append((row.quality["acoustic"], row))
    if not voice_rows:
        return None

    sample_count = len(voice_rows)
    total_effective_speech = sum(
        float(a.get("effectiveSpeechSec", 0.0) or 0.0) for a, _ in voice_rows
    )
    pause_count = sum(int(a.get("pauseCount", 0) or 0) for a, _ in voice_rows)
    total_pause_sec = sum(
        float(a.get("totalPauseSec", 0.0) or 0.0) for a, _ in voice_rows
    )
    mean_pause_sec = (total_pause_sec / pause_count) if pause_count > 0 else 0.0
    total_chars = sum(count_spoken_chars(row.text) for _, row in voice_rows)
    speech_rate = (
        round(total_chars / (total_effective_speech / 60.0), 1)
        if (total_chars > 0 and total_effective_speech > 0.0)
        else 0.0
    )
    filler_count = sum(int(a.get("fillerWordCount", 0) or 0) for a, _ in voice_rows)
    filler_rate = (
        round(min(1.0, max(0.0, filler_count / max(1, total_chars))), 4)
        if total_chars > 0
        else 0.0
    )
    notices = [a["notice"].strip() for a, _ in voice_rows if isinstance(a.get("notice"), str)]
    aggregated: dict[str, Any] = {
        "speechRateCharsPerMin": speech_rate,
        "pauseCount": int(pause_count),
        "totalPauseSec": round(total_pause_sec, 3),
        "meanPauseSec": round(mean_pause_sec, 3),
        "fillerWordCount": int(filler_count),
        "fillerRate": filler_rate,
        "effectiveSpeechSec": round(total_effective_speech, 3),
        "sampleCount": sample_count,
    }
    if notice := merge_acoustic_notices(*notices):
        aggregated["notice"] = notice
    return aggregated


def _needs_adjudication(resolved: list[ResolvedCriterion], policy: SamplingPolicy) -> bool:
    if policy.max_additional_reviews <= 0:
        return False
    return any(
        item.not_observed_reason == "rater_disagreement" and not item.terminal_conflict
        for item in resolved
    )


def _comparison_key_string(
    comparison: dict[str, Any], *, release_content_digest: str
) -> str:
    """版本身份与发布时的实际内容一并冻结，保留可读组名前缀及原字段长度。

    旧版仅含版本身份的摘要无法证明原内容一致，不从当前发布行自动倒填。
    """
    import hashlib
    import json

    identity = json.dumps(
        {"comparisonKey": comparison, "releaseContentDigest": release_content_digest},
        sort_keys=True, ensure_ascii=True, separators=(",", ":"),
    )
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return f"{comparison['comparisonGroup']}|{digest}"


def _coverage_dict(coverage: Coverage) -> dict[str, Any]:
    return {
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
    }


def _write_criterion_results(
    session: Session,
    *,
    report: Report,
    training: TrainingSession,
    snapshot: AssessmentSnapshot,
    resolved: list[ResolvedCriterion],
) -> None:
    """写指标结果与证据句段；utteranceId 用服务端主键，不用 answer-01 这种键名。"""
    utterance_ids = _utterance_ids_by_key(session, training)
    turn_ids = _turn_id_by_utterance_key(session, training)

    existing = {
        row.criterion_code: row
        for row in session.execute(
            select(CriterionResult).where(CriterionResult.report_id == report.id)
        )
        .scalars()
        .all()
    }

    for item in sorted(resolved, key=lambda entry: entry.code):
        dimension_code = item.code.split(".")[0]
        dimension_status = (
            DimensionStatus.OBSERVED.value
            if item.status == CriterionStatus.OBSERVED.value
            else item.status
        )
        row = existing.get(item.code)
        values = {
            "dimension_code": dimension_code,
            "status": item.status,
            "level": item.level,
            "not_observed_reason": item.not_observed_reason,
            "finding": item.finding,
            "action": item.action,
            "example": item.example,
            "note": item.note,
            "dimension_status": dimension_status,
        }
        if row is None:
            row = CriterionResult(report_id=report.id, criterion_code=item.code, **values)
            session.add(row)
            session.flush()
        else:
            for key, value in values.items():
                setattr(row, key, value)

        if item.status != CriterionStatus.OBSERVED.value:
            continue

        # 证据句段可重写：先删后插，保证与本次采信结论一致。
        session.execute(
            delete(EvidenceSpan).where(EvidenceSpan.criterion_result_id == row.id)
        )
        for span in item.evidence:
            utterance_key = span.utterance_id
            utterance_id = utterance_ids.get(utterance_key)
            turn_id = turn_ids.get(utterance_key)
            if utterance_id is None or turn_id is None:
                raise EvaluationError(
                    f"证据指向的 utterance 不在本次会话内: {utterance_key!r}"
                )
            session.add(
                EvidenceSpan(
                    criterion_result_id=row.id,
                    report_id=report.id,
                    session_id=training.id,
                    turn_id=turn_id,
                    utterance_id=utterance_id,
                    segment_id=span.segment_id,
                    quote=span.quote,
                    start_cp=span.start_cp,
                    end_cp=span.end_cp,
                    text_digest=span.text_digest,
                )
            )


# ---------------------------------------------------------------------------
# 读取（GET /sessions/{id}/report 与 /export）
# ---------------------------------------------------------------------------


def report_for_session(
    session: Session, training: TrainingSession
) -> Report | None:
    return session.execute(
        select(Report).where(Report.session_id == training.id)
    ).scalar_one_or_none()


def report_payload(session: Session, report: Report) -> dict[str, Any]:
    """按契约组装报告回执（结构字段来自模板，不再调模型）。"""
    training = session.get(TrainingSession, report.session_id)
    if training is None:
        raise ApiError(E.RESOURCE_NOT_FOUND, "会话不存在")
    snapshot = session.get(AssessmentSnapshot, report.snapshot_id)
    if snapshot is None:
        raise ApiError(E.RESOURCE_NOT_FOUND, "快照不存在")
    pack = release_pack_from_db(session, snapshot.release_id)
    samples = load_samples(session, snapshot.id)
    # 读取和导出也必须绑定原采样身份，不能用漂移后的配置重标已发布结果。
    # 复算发布内容摘要，避免原版本行被改写后混用新量规、提示或任务内容。
    # 校验失败只拒绝本次读取，不改报告状态、不入队重评或触发模型调用。
    try:
        if not is_snapshot_profile_valid(snapshot.provider_profile, pack.provider_profile):
            raise EvaluationError("供应商配置与提交快照不一致")
        if snapshot.scorer_policy_version != pack.scorer_policy_version:
            raise EvaluationError("评分策略版本与提交快照不一致")
        _require_sample_profiles(samples, snapshot.provider_profile)
        release_content_digest = require_evaluation_content(
            pack, samples, frozen_digest=snapshot.release_content_digest
        )
    except EvaluationError as exc:
        raise ApiError(
            E.REPORT_NOT_READY,
            "报告配置或发布内容与原评分记录不一致，已停止读取和导出；不会自动重评。",
            retryable=False,
        ) from exc

    # 仅从已校验的冻结采样恢复稳定性。保留原报告采信的等级、证据与文案；
    # 历史裁决与新规则冲突时不得将新裁决冒充为旧报告的依据。
    policy = _snapshot_policy(pack, snapshot, controlled_mode=bool(training.controlled_mode))
    sample_results = {
        item.code: item
        for item in resolve_criteria(
            bound_criteria=pack.bound_criteria,
            primary=_sample_verification(samples.get(SLOT_PRIMARY)),
            resample=_sample_verification(samples.get(SLOT_RESAMPLE)),
            adjudicate=_sample_verification(samples.get(SLOT_ADJUDICATE)),
            policy=policy,
        )
    }
    criteria_rows = list(
        session.execute(
            select(CriterionResult)
            .where(CriterionResult.report_id == report.id)
            .order_by(CriterionResult.criterion_code)
        )
        .scalars()
        .all()
    )
    resolved: list[ResolvedCriterion] = []
    for row in criteria_rows:
        spans = list(
            session.execute(
                select(EvidenceSpan)
                .where(EvidenceSpan.criterion_result_id == row.id)
                .order_by(EvidenceSpan.created_at)
            )
            .scalars()
            .all()
        )
        from career_sim.domain.evidence import VerifiedEvidence

        reason = row.not_observed_reason
        sample_result = sample_results.get(row.criterion_code)
        resolved.append(
            ResolvedCriterion(
                code=row.criterion_code,
                stability=(
                    sample_result.stability
                    if sample_result is not None and sample_result.level == row.level
                    else None
                ),
                status=_value_of(row.status),
                level=row.level,
                not_observed_reason=None if reason is None else _value_of(reason),
                evidence=tuple(
                    VerifiedEvidence(
                        utterance_id=_utterance_key(session, span.utterance_id),
                        segment_id=span.segment_id,
                        quote=span.quote,
                        start_cp=span.start_cp,
                        end_cp=span.end_cp,
                        text_digest=span.text_digest,
                    )
                    for span in spans
                ),
                finding=row.finding,
                action=row.action,
                example=row.example,
                note=row.note,
            )
        )

    aggregation = aggregate(
        pack.rubric,
        resolved,
        completed_turns=_completed_turn_count(session, training),
        max_completed_turns=pack.max_completed_turns,
    )
    # 已发布报告以库里固化的 quality/overall 为准（不因后续重算而漂移）。
    frozen_quality = _value_of(report.quality)
    frozen_overall = (
        float(report.overall_score) if report.overall_score is not None else None
    )
    aggregation.quality = frozen_quality
    aggregation.overall_score = frozen_overall
    aggregation.overall_score_display = (
        f"{frozen_overall:.1f}" if frozen_overall is not None else None
    )

    judge_model_id = next(
        (
            sample.judge_model_id
            for sample in samples.values()
            if sample.judge_model_id
        ),
        "unknown",
    )
    frozen_profile = snapshot.provider_profile or pack.provider_profile
    comparison = _comparison_key(
        pack=pack,
        judge_model_id=judge_model_id,
        script_fallback_used=_script_fallback_used(session, training),
        modality=training.modality,
        comparable=aggregation.quality == Quality.COMPLETE.value,
        profile=frozen_profile,
    )
    # 绑定发布时的实际内容，不能让同版本内容与发布摘要同步改写后重标历史报告。
    if report.comparison_key != _comparison_key_string(
        comparison, release_content_digest=release_content_digest
    ):
        raise ApiError(
            E.REPORT_NOT_READY,
            "报告配置或发布内容与原评分记录不一致，已停止读取和导出；不会自动重评。",
            retryable=False,
        )
    generated_by = _generated_by(
        pack, frozen_profile, judge_model_id, samples.get(SLOT_PRIMARY),
        actor_summary(session, training.id, aggregation.coverage.completed_turns),
    )
    payload = build_report_payload(
        report_id=report.id,
        session_id=training.id,
        snapshot_id=snapshot.id,
        scenario_stable_key=pack.scenario_stable_key,
        scenario_title=pack.title,
        release_id=snapshot.release_id,
        resolved=resolved,
        aggregation=aggregation,
        comparison_key=comparison,
        generated_by=generated_by,
        generated_at=report.published_at,
        summary=build_summary(aggregation, pack.title, explain_disagreements=policy.explain_disagreements),
        low_grade_guidance=policy.bidirectional_evidence,
        samples_used=len(samples) or 1,
        auxiliary_metrics=report.auxiliary_metrics,
    )
    payload.update(conversation_end(session, training.id))
    return payload


def _utterance_key(session: Session, utterance_id: uuid.UUID) -> str:
    row = session.execute(
        select(Utterance.utterance_key).where(Utterance.id == utterance_id)
    ).scalar_one_or_none()
    return str(row) if row else ""


def export_payload(session: Session, report: Report, *, now) -> dict[str, Any]:
    """个人脱敏副本：去掉系统内部标识，注明仅培训用途。"""
    payload = report_payload(session, report)
    from career_sim.domain.scoring import EXPORT_EXCLUDES, EXPORT_NOTICE

    payload.pop("releaseId", None)
    payload.pop("snapshotId", None)
    payload["export"] = {
        "deidentified": True,
        "notice": EXPORT_NOTICE,
        "exportedAt": _iso_z(now),
        "excludes": list(EXPORT_EXCLUDES),
    }
    return payload


def _iso_z(value) -> str:
    if value is None:
        return ""
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


__all__ = [
    "EvaluationError",
    "REPORT_JOB_TYPE",
    "SLOT_ADJUDICATE",
    "SLOT_PRIMARY",
    "SLOT_RESAMPLE",
    "export_payload",
    "load_samples",
    "maybe_enqueue_report",
    "report_for_session",
    "report_payload",
    "require_evaluation_content",
    "required_slots",
    "resolve_and_publish",
]
