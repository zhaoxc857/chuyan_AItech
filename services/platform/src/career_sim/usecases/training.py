"""训练用例：会话创建/查询、文字轮次、确认、放弃、提交、重试、放弃会话、删除会话。

对应 contracts/openapi/v1.json 的 sessions(9) 与 turns(4) 操作。
不变量（docs/domain-and-api.md §1）：

1. 先发布、后进入、入场锁版本——创建会话时锁定 ``releaseId`` 整包；
2. 所有数据对象以服务端主体归属——客户端不传 ``ownerId``/角色；
3. 单轮串行、每会话至多一个未决轮次；慢调用不跨数据库事务；
4. 提交后评审唯一——快照与评分入队同事务；
5. 缺失不是 0 或低分——拿不到有效证据时不由这里兜底打分。
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, case, func, select, tuple_, update
from sqlalchemy.orm import Session

from career_sim.audio import (
    compute_acoustic_metrics,
    delete_audio,
    save_audio,
    validate_and_inspect_audio,
)
from career_sim.clock import iso_utc
from career_sim.config import Settings
from career_sim.content.pack import ReleasePack, digest_of
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    AudioStaging,
    AudioStagingStatus,
    Job,
    JobState,
    Release,
    ReleaseStatus,
    Report,
    SampleStatus,
    ScenarioVersion,
    SessionState,
    TrainingSession,
    Turn,
    TurnFailureCode,
    TurnQuestionKind,
    TurnState,
    Utterance,
    UtteranceKind,
    UtteranceSource,
    UtteranceSpeaker,
)
from career_sim.domain.session_rules import (
    Question,
    allowed_actions,
    can_submit,
    phase_progress,
    plan_question,
)
from career_sim.enums import (
    Modality,
    Quality,
)
from career_sim.enums import (
    RoleMode as RoleModeEnum,
)
from career_sim.errors import ApiError, FieldIssue
from career_sim.errors import ErrorCode as E
from career_sim.jobs.queue import EnqueueRequest, JobQueue
from career_sim.providers.base import text_model_issue
from career_sim.providers.profiles import REVIEW_PROTOCOL_CHANGED, review_protocol_supported
from career_sim.textutil import (
    count_code_points,
    normalize_text,
    segment_text,
    text_digest,
)
from career_sim.usecases.actor_provenance import actor_reply_info
from career_sim.usecases.catalog import REQUIRED_CONSENT_PURPOSES, current_release_id
from career_sim.usecases.identity import (
    TARGET_KIND,
    cancel_session_jobs,
    consent_states,
    granted_purposes,
)
from career_sim.usecases.release_content import release_pack_from_db

#: 会话开放时长：建议单会话开放最长 60 分钟（docs/domain-and-api.md §2）。
SESSION_OPEN_MINUTES = 60

#: 评分重试最小间隔（scorerPolicy.retry.retryMinIntervalSeconds，P0 默认 60 秒）。
RETRY_MIN_INTERVAL_SECONDS = 60

MAX_RECENT_TURNS = 8
_RECONFIRM_ACTOR = {"consent_required", "provider_profile_mismatch"}


class TrainingError(ApiError):
    """训练用例错误；直接带契约错误码。"""


@dataclass(frozen=True)
class SubmissionResult:
    session_id: uuid.UUID
    snapshot_id: uuid.UUID
    state: str
    revision: int


def _pack(session: Session, training: TrainingSession) -> ReleasePack:
    return release_pack_from_db(session, training.release_id)


def _session_title(session: Session, training: TrainingSession) -> str:
    release = session.get(Release, training.release_id)
    if release is None:
        return training.phase_code
    scenario = session.get(ScenarioVersion, release.scenario_version_id)
    return scenario.title if scenario else release.stable_key


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------


def _pending_turn(
    session: Session,
    training_session_id,
    *,
    exclude_turn_id: uuid.UUID | None = None,
) -> Turn | None:
    stmt = select(Turn).where(
        Turn.session_id == training_session_id,
        Turn.state.in_(
            (
                TurnState.ASR_PENDING.value,
                TurnState.TRANSCRIPT_REVIEW.value,
                TurnState.ROLE_PENDING.value,
                TurnState.FAILED.value,
            )
        ),
    )
    if exclude_turn_id is not None:
        stmt = stmt.where(Turn.id != exclude_turn_id)
    return session.execute(stmt.order_by(Turn.ordinal.desc()).limit(1)).scalar_one_or_none()


def _completed_turn_count(session: Session, training_session_id) -> int:
    return int(
        session.execute(
            select(func.count())
            .select_from(Turn)
            .where(
                Turn.session_id == training_session_id,
                Turn.state == TurnState.COMPLETE.value,
            )
        ).scalar()
        or 0
    )


def _turn_summary(session: Session, turn: Turn) -> dict:
    answer = session.execute(
        select(Utterance).where(
            Utterance.turn_id == turn.id,
            Utterance.kind == UtteranceKind.STUDENT_CONFIRMED.value,
        )
    ).scalar_one_or_none()
    answer_payload = None
    if answer is not None:
        answer_payload = {
            "utteranceId": answer.utterance_key,
            "text": answer.text,
            "source": _answer_source(answer.source),
            "confirmedAt": iso_utc(answer.confirmed_at or answer.created_at),
            "segments": [
                {"segmentId": str(item["segmentId"]), "text": str(item["text"])}
                for item in (answer.segments or [])
            ],
        }
    role_reply_payload = None
    actor_info: dict[str, str] = {}
    if turn.state == TurnState.COMPLETE.value:
        role_reply = session.execute(
            select(Utterance).where(
                Utterance.session_id == turn.session_id,
                Utterance.turn_id == turn.id,
                Utterance.speaker == UtteranceSpeaker.ROLE.value,
                Utterance.kind == UtteranceKind.ROLE_REPLY.value,
                Utterance.source.in_(
                    (
                        UtteranceSource.ROLE_MODEL.value,
                        UtteranceSource.ROLE_SCRIPT_FALLBACK.value,
                    )
                ),
            )
        ).scalar_one_or_none()
        if role_reply is not None and role_reply.text.strip():
            actor_info = actor_reply_info(turn, role_reply)
            role_reply_payload = {
                "utteranceId": role_reply.utterance_key,
                "text": role_reply.text,
                "source": role_reply.source,
            }
    return {
        "turnId": str(turn.id),
        "ordinal": int(turn.ordinal),
        "state": turn.state,
        "modality": turn.modality,
        "roleMode": turn.role_mode or RoleModeEnum.MODEL.value,
        "phaseCode": turn.phase_code,
        "question": _question_payload(turn),
        "roleReply": role_reply_payload,
        **actor_info,
        "studentAnswer": answer_payload,
        "createdAt": iso_utc(turn.created_at),
    }


def _question_payload(turn: Turn) -> dict:
    payload: dict = {"text": turn.question_text}
    if turn.probe_key:
        payload["probeKey"] = turn.probe_key
    return payload


def _answer_source(source: str) -> str:
    if source in {UtteranceSource.ASR_CORRECTED.value}:
        return "corrected_asr"
    if source in {UtteranceSource.TYPED_RECOVERY.value}:
        return "typed_recovery"
    return "typed"


def _scoring_progress(session: Session, training: TrainingSession, now: datetime) -> dict:
    """Count the current submission's persisted samples, never prior job generations.

    Manual retries reset updated_at and retain successful slots on the frozen snapshot.
    A pending report awaiting a third judgment is not itself evidence of a model timeout.
    """
    running = session.execute(
        select(Job.logical_key, Job.state, Job.attempts).where(
            Job.target_kind == TARGET_KIND,
            Job.target_id == training.id,
            Job.job_type == "assessment.judge_score",
            Job.state.in_((JobState.PENDING, JobState.LEASED)),
        )
    ).all()
    slots = set(session.scalars(
        select(AssessmentSample.slot)
        .join(AssessmentSnapshot, AssessmentSnapshot.id == AssessmentSample.snapshot_id)
        .where(
            AssessmentSnapshot.session_id == training.id,
            AssessmentSample.status == SampleStatus.SUCCEEDED,
            AssessmentSample.slot.in_(("primary", "resample", "adjudicate")),
        )
    ))
    pending = [(key.rsplit(":", 1)[-1], state, attempts) for key, state, attempts in running
               if key.rsplit(":", 1)[-1] not in slots]
    third = "adjudicate" in slots or any(slot == "adjudicate" for slot, _, _ in pending)
    planned = 3 if third else 2
    if len(slots) == planned:
        stage = "finalizing"
    elif any(n > (1 if state == JobState.LEASED else 0) for _, state, n in pending):
        stage = "retrying"
    elif third:
        stage = "adjudicating"
    elif slots or any(state == JobState.LEASED for _, state, _ in pending):
        stage = "reviewing"
    else:
        stage = "queued"
    started = training.updated_at
    if started.tzinfo is None:
        started = started.replace(tzinfo=UTC)
    return {
        "stage": stage,
        "completedSamples": len(slots),
        "plannedSamples": planned,
        "elapsedSeconds": max(0, int((now - started).total_seconds())),
    }


def review_protocol_changed(session: Session, training: TrainingSession) -> bool:
    """失败会话和报告接口共用同一重试判断，不按当前账号或连接推断。"""
    if training.state != SessionState.SCORE_FAILED:
        return False
    profile = session.scalar(select(AssessmentSnapshot.provider_profile).where(
        AssessmentSnapshot.session_id == training.id,
    ))
    if not profile:
        return False
    return not review_protocol_supported(profile)


def _score_issue(session: Session, training: TrainingSession) -> str | None:
    """只读与本次失败同时提交的记录。手动重试后不得回显之前的失败原因。"""
    sample = session.execute(
        select(AssessmentSample.judge_provider, AssessmentSample.error_code, AssessmentSample.error_detail)
        .join(AssessmentSnapshot, AssessmentSnapshot.id == AssessmentSample.snapshot_id)
        .where(
            AssessmentSnapshot.session_id == training.id,
            AssessmentSnapshot.principal_id == training.principal_id,
            AssessmentSample.status == SampleStatus.FAILED,
            AssessmentSample.completed_at == training.updated_at,
        )
        .order_by(AssessmentSample.slot)
        .limit(1)
    ).first()
    if sample is not None:
        return text_model_issue(sample.judge_provider, sample.error_code, sample.error_detail)
    # 派发前发现冻结配置不匹配，尚未生成评审样本。
    changed = session.scalar(select(Job.id).where(
        Job.target_kind == TARGET_KIND,
        Job.target_id == training.id,
        Job.job_type == "assessment.judge_score",
        Job.state == JobState.DEAD,
        Job.finished_at == training.updated_at,
        Job.last_error_code == "provider_profile_mismatch",
    ).limit(1))
    return "connection_changed" if changed is not None else None


def session_detail(session: Session, training: TrainingSession, principal_kind: str) -> dict:
    pack = _pack(session, training)
    pending = _pending_turn(session, training.id)
    turns = list(
        session.execute(
            select(Turn)
            .where(
                Turn.session_id == training.id,
                Turn.state != TurnState.DISCARDED.value,
            )
            .order_by(Turn.ordinal.desc())
            .limit(MAX_RECENT_TURNS)
        )
        .scalars()
        .all()
    )
    turns.reverse()

    answered = [turn for turn in turns if turn.state == TurnState.COMPLETE.value]
    completed = len(answered)
    planned = None
    if training.state == SessionState.OPEN.value and pending is None:
        planned = _presented_question(session, pack, answered)
    phase_code = planned[0] if planned else training.phase_code
    states = {item["purpose"]: item for item in consent_states(session, training.principal_id)}
    granted = {purpose for purpose, item in states.items() if item["granted"]}
    missing = [p for p in REQUIRED_CONSENT_PURPOSES if p not in granted]

    can_confirm_pending = True
    if pending is not None and pending.state == TurnState.FAILED.value:
        pending_utterances = list(
            session.execute(select(Utterance).where(Utterance.turn_id == pending.id))
            .scalars()
            .all()
        )
        can_confirm_pending = _can_confirm_failed_turn(
            session,
            training_id=training.id,
            turn=pending,
            utterances=pending_utterances,
        )

    detail: dict = {
        "schemaVersion": "1.0.0",
        "sessionId": str(training.id),
        "principalKind": principal_kind,
        "scenarioStableKey": pack.scenario_stable_key,
        "scenarioTitle": _session_title(session, training),
        "releaseId": str(training.release_id),
        "state": training.state,
        "revision": int(training.revision),
        "modality": training.modality,
        "phaseCode": phase_code,
        "opening": _opening_payload(pack, controlled_mode=bool(training.controlled_mode)),
        "controlledMode": bool(training.controlled_mode),
        "studyArm": training.study_arm,
        "timepoint": training.timepoint,
        "formId": training.form_id,
        "allowedActions": allowed_actions(
            state=training.state,
            completed_turns=completed,
            min_completed_turns=pack.min_completed_turns,
            max_completed_turns=pack.max_completed_turns,
            pending_turn=pending,
            can_confirm_pending=can_confirm_pending,
        ),
        "progress": {
            "completedTurns": completed,
            "maxCompletedTurns": pack.max_completed_turns,
            "minCompletedTurns": pack.min_completed_turns,
            "currentPhaseCode": phase_code,
            "phases": phase_progress(
                pack, phase_code,
                finished=completed >= pack.max_completed_turns or training.state != SessionState.OPEN.value,
            ),
            "canSubmit": can_submit(
                session_state=training.state,
                completed_turns=completed,
                min_completed_turns=pack.min_completed_turns,
                has_pending_turn=pending is not None,
            ),
            "pendingTurn": (
                {"turnId": str(pending.id), "state": pending.state}
                if pending is not None
                else None
            ),
        },
        "recentTurns": [_turn_summary(session, turn) for turn in turns],
        "latestRoleMode": training.latest_role_mode or RoleModeEnum.MODEL.value,
        "consent": {
            "requiredPurposes": list(REQUIRED_CONSENT_PURPOSES),
            "grantedPurposes": sorted(granted),
            "missingPurposes": missing,
            "noticeVersion": "1.0.0",
        },
        "createdAt": iso_utc(training.created_at),
        "updatedAt": iso_utc(training.updated_at),
        "expiresAt": iso_utc(training.expires_at or training.created_at + timedelta(minutes=SESSION_OPEN_MINUTES)),
        "links": {"statusUrl": f"/api/v1/sessions/{training.id}"},
    }
    if training.state == SessionState.SUBMITTED:
        detail["scoringProgress"] = _scoring_progress(session, training, datetime.now(UTC))
    elif training.state == SessionState.SCORE_FAILED:
        if review_protocol_changed(session, training):
            detail["scoreIssue"] = "unsupported"
            detail["allowedActions"].remove("retry_score")
        elif issue := _score_issue(session, training):
            detail["scoreIssue"] = issue
    if planned:
        question = planned[1]
        detail["nextQuestion"] = {"text": question.text}
        if question.probe_key:
            detail["nextQuestion"]["probeKey"] = question.probe_key
    if training.state == SessionState.REPORT_READY.value:
        fallback_quality = (
            training.quality.value
            if isinstance(training.quality, Quality)
            else (training.quality or Quality.COMPLETE.value)
        )
        detail["quality"] = fallback_quality
        detail["links"]["reportUrl"] = f"/api/v1/sessions/{training.id}/report"
        report = session.execute(
            select(Report).where(Report.session_id == training.id)
        ).scalar_one_or_none()
        if report is not None:
            report_quality = (
                report.quality.value
                if isinstance(report.quality, Quality)
                else (report.quality or fallback_quality)
            )
            detail["report"] = {
                "available": True,
                "quality": report_quality,
                "reportId": str(report.id),
            }
    return detail


def _opening_payload(pack: ReleasePack, *, controlled_mode: bool = False) -> dict:
    opening = pack.opening
    return {
        "roleText": str(opening.get("roleText") or ""),
        "phaseCode": str(opening.get("phaseCode") or pack.opening_phase_code),
        "studentHint": "" if controlled_mode else str(opening.get("studentHint") or ""),
    }


def _visible_sessions(principal_id):
    return and_(TrainingSession.principal_id == principal_id, TrainingSession.deleted_at.is_(None))


def _session_list_query(principal_id):
    """会话锁定的题目和分数。通过唯一的会话快照及其唯一报告避免重复行。"""
    return (
        select(
            TrainingSession.id, TrainingSession.state, TrainingSession.revision,
            TrainingSession.created_at, TrainingSession.updated_at, TrainingSession.quality,
            Release.scenario_stable_key, ScenarioVersion.title, Report.overall_score,
        )
        .select_from(TrainingSession)
        .join(Release, Release.id == TrainingSession.release_id)
        .join(ScenarioVersion, ScenarioVersion.id == Release.scenario_version_id)
        .outerjoin(AssessmentSnapshot, and_(
            AssessmentSnapshot.session_id == TrainingSession.id,
            AssessmentSnapshot.principal_id == principal_id,
            TrainingSession.state == SessionState.REPORT_READY.value,
        ))
        .outerjoin(Report, and_(
            Report.snapshot_id == AssessmentSnapshot.id,
            Report.session_id == TrainingSession.id,
            Report.principal_id == principal_id,
        ))
        .where(_visible_sessions(principal_id))
    )


def _session_list_item(row) -> dict:
    item = {
        "sessionId": str(row.id),
        "scenarioStableKey": row.scenario_stable_key,
        "scenarioTitle": row.title,
        "state": row.state,
        "revision": int(row.revision),
        "createdAt": iso_utc(row.created_at),
        "updatedAt": iso_utc(row.updated_at),
        "hasReport": row.state == SessionState.REPORT_READY.value,
    }
    if row.quality:
        item["quality"] = row.quality
    if row.overall_score is not None:
        item["overallScore"] = float(row.overall_score)
    return item


def list_sessions(
    session: Session, principal_id, *, cursor: str | None, limit: int
) -> dict:
    """个人会话史：按 (created_at, id) 升序定位。无效、失效或他人游标回到首页。"""
    query = _session_list_query(principal_id)
    if cursor:
        try:
            anchor = uuid.UUID(cursor)
        except ValueError:
            anchor = None
        if anchor is not None and str(anchor) == cursor:
            created = session.scalar(
                select(TrainingSession.created_at).where(
                    _visible_sessions(principal_id), TrainingSession.id == anchor,
                )
            )
            if created is not None:
                query = query.where(
                    tuple_(TrainingSession.created_at, TrainingSession.id) > (created, anchor)
                )
    size = max(1, limit)
    rows = session.execute(
        query.order_by(TrainingSession.created_at, TrainingSession.id).limit(size + 1)
    ).all()
    return {
        "items": [_session_list_item(row) for row in rows[:size]],
        "nextCursor": str(rows[size - 1].id) if len(rows) > size else None,
    }


def latest_sessions(session: Session, principal_id) -> dict:
    """训练中心依次展示最近更新的练习、待处理评分和报告，每组至多一条。"""
    bucket = case(
        (TrainingSession.state == SessionState.OPEN.value, 1),
        (TrainingSession.state.in_((SessionState.SUBMITTED.value, SessionState.SCORE_FAILED.value)), 2),
        (TrainingSession.state == SessionState.REPORT_READY.value, 3),
    )
    rank = func.row_number().over(
        partition_by=bucket, order_by=(TrainingSession.updated_at.desc(), TrainingSession.id.desc())
    )
    ranked = (
        select(TrainingSession.id, bucket.label("bucket"), rank.label("position"))
        .where(_visible_sessions(principal_id), bucket.is_not(None))
        .subquery()
    )
    query = (
        _session_list_query(principal_id)
        .join(ranked, ranked.c.id == TrainingSession.id)
        .where(ranked.c.position == 1)
        .order_by(ranked.c.bucket)
    )
    return {"items": [_session_list_item(row) for row in session.execute(query)], "nextCursor": None}


def get_owned_session(session: Session, principal_id, session_id) -> TrainingSession | None:
    """按所有者取会话；非所有者/已删除一律 None（→ 404，不暴露对象存在）。"""
    try:
        parsed = uuid.UUID(str(session_id))
    except (ValueError, AttributeError, TypeError):
        return None
    training = session.get(TrainingSession, parsed)
    if training is None or training.principal_id != principal_id:
        return None
    if training.deleted_at is not None:
        return None
    return training


# ---------------------------------------------------------------------------
# 创建会话
# ---------------------------------------------------------------------------


def create_session(
    session: Session,
    *,
    principal_id,
    scenario_id: str,
    release_id: str,
    modality: str,
    now: datetime,
    creation_key: str | None = None,
    controlled_mode: bool = False,
    study_arm: str | None = None,
    timepoint: str | None = None,
    form_id: str | None = None,
) -> TrainingSession:
    """创建会话：锁 releaseId、校验同意、校验发布状态与当前版本。"""
    try:
        release_uuid = uuid.UUID(str(release_id))
    except (ValueError, AttributeError, TypeError):
        raise TrainingError(E.VALIDATION_FAILED, "releaseId 不是合法 UUID") from None

    release = session.get(Release, release_uuid)
    if release is None or release.stable_key != scenario_id:
        raise TrainingError(E.RELEASE_CHANGED, "任务版本已变更，请刷新目录后重试")
    if release.release_status != ReleaseStatus.PUBLISHED.value:
        raise TrainingError(E.RELEASE_CHANGED, "任务已下架，不能创建新会话")

    # 「版本已换」防御校验（docs/domain-and-api.md §4）。
    # 上面只保证「这个 release 存在且仍 published」；同一 stable_key 的旧版本
    # 同样满足，于是过期/恶意客户端可以指定旧 releaseId 绕过「当前版本」语义。
    # 目录用 ``_latest_per_key`` 选当前版本，这里必须认同一个——否则会出现
    # 「目录说 v4 最新、建会话却还收 v3」的漂移。
    # 只影响新建：已锁定旧 releaseId 的会话继续可用（下架不抹旧会话）。
    current_id = current_release_id(session, release.stable_key)
    if current_id is None:
        raise TrainingError(E.RELEASE_CHANGED, "任务已下架，不能创建新会话")
    if current_id != release.id:
        raise TrainingError(
            E.RELEASE_CHANGED,
            "该任务已有更新版本，请刷新目录后用当前版本创建会话",
        )

    scenario = session.get(ScenarioVersion, release.scenario_version_id)
    if scenario is None:
        raise TrainingError(E.SCENARIO_UNAVAILABLE, "任务内容缺失，暂不可练习")
    support = scenario.modality_support or {}
    if modality == Modality.VOICE.value and not bool(support.get("voice")):
        raise TrainingError(E.VALIDATION_FAILED, "该任务暂不支持语音通道")
    if modality not in {Modality.TEXT.value, Modality.VOICE.value}:
        raise TrainingError(E.VALIDATION_FAILED, "不支持的输入模态")

    granted = granted_purposes(session, principal_id)
    missing = [p for p in REQUIRED_CONSENT_PURPOSES if p not in granted]
    if missing:
        raise TrainingError(
            E.CONSENT_REQUIRED,
            "正式评分练习需要训练告知与文本外发同意；你也可以使用固定脚本演示。",
        )

    pack = release_pack_from_db(session, release.id)
    existing = None
    if creation_key:
        existing = session.execute(
            select(TrainingSession).where(
                TrainingSession.principal_id == principal_id,
                TrainingSession.creation_key == creation_key,
            )
        ).scalar_one_or_none()
    if existing is not None:
        return existing

    training = TrainingSession(
        principal_id=principal_id,
        release_id=release.id,
        state=SessionState.OPEN.value,
        revision=1,
        modality=modality,
        phase_code=pack.opening_phase_code,
        latest_role_mode=RoleModeEnum.MODEL.value,
        creation_key=creation_key,
        comparison_key=_comparison_key(pack),
        expires_at=now + timedelta(minutes=SESSION_OPEN_MINUTES),
        controlled_mode=bool(controlled_mode),
        study_arm=study_arm,
        timepoint=timepoint,
        form_id=form_id,
    )
    session.add(training)
    session.flush()
    return training


def _comparison_key(pack: ReleasePack) -> str:
    return "|".join(
        [
            pack.comparison_group or "ungrouped",
            f"rubric:{pack.rubric_version}",
            f"policy:{pack.scorer_policy_version}",
            f"prompt:{pack.prompt_version}",
            f"actor:{pack.actor_config.get('modelId', '')}",
            f"judge:{pack.judge_config.get('modelId', '')}",
            pack.actor_prompt.get("language", "zh-CN"),
            pack.rubric.get("inputContract", "text_only"),
        ]
    )[:128]


# ---------------------------------------------------------------------------
# 轮次
# ---------------------------------------------------------------------------


def _presented_question(
    session: Session, pack: ReleasePack, answered: list[Turn],
) -> tuple[str, Question] | None:
    """展示和提交读取同一份已固化追问，旧会话按锁定的发布包补算。"""
    if len(answered) >= pack.max_completed_turns:
        return None
    if answered:
        reply = session.execute(
            select(Utterance).where(
                Utterance.turn_id == answered[-1].id,
                Utterance.kind == UtteranceKind.ROLE_REPLY.value,
                Utterance.speaker == UtteranceSpeaker.ROLE.value,
            )
        ).scalar_one_or_none()
        if reply is not None:
            frozen = (reply.quality or {}).get("nextQuestion")
            if frozen:
                return frozen["phaseCode"], Question(
                    kind=frozen["kind"], probe_key=frozen.get("probeKey"), text=reply.text,
                )
    return plan_question(pack, answered)


def _require_question(
    session: Session, training: TrainingSession, pack: ReleasePack,
) -> tuple[str, Question]:
    answered = list(session.scalars(
        select(Turn)
        .where(Turn.session_id == training.id, Turn.state == TurnState.COMPLETE.value)
        .order_by(Turn.ordinal)
    ))
    planned = _presented_question(session, pack, answered)
    if planned is None:
        raise TrainingError(
            E.SUBMIT_NOT_ALLOWED,
            f"本任务最多 {pack.max_completed_turns} 个已完成轮次，请提交或放弃会话",
        )
    return planned


def _check_text_plan(expected: str | None, actual: str | None) -> None:
    if expected is not None and expected != actual:
        raise TrainingError(
            E.STALE_REVISION, "对话或评审模型已变化。本次未发送，请核对后重新操作。",
            details=[FieldIssue("textPlan", "changed")],
        )
    if not actual:
        raise TrainingError(
            E.PROVIDER_UNAVAILABLE, "模型连接不可用。请检查账号与授权，再重新确认。",
            retryable=False, details=[FieldIssue("textPlan", "unavailable")],
        )


def actor_plan_id(session: Session, training: TrainingSession, resolver, expected: str | None) -> str | None:
    """接受作答时记录预期选择，后台执行前必须再次匹配。旧客户端也保护排队期间的切换。"""
    if expected is None and resolver.settings.provider_mode == "mock":
        return None
    plan_id = resolver.text_plan(session, principal_id=training.principal_id).get("planId")
    _check_text_plan(expected, plan_id)
    return plan_id


def create_text_turn(
    session: Session,
    *,
    training: TrainingSession,
    text: str,
    now: datetime,
    queue: JobQueue,
    text_plan_id: str | None = None,
) -> Turn:
    """文字轮次：写入学生作答并入队扮演调用（同一事务）。"""
    if training.state != SessionState.OPEN.value:
        raise TrainingError(E.SESSION_NOT_OPEN, "会话已不在开放状态，不能创建新轮次")
    pending = _pending_turn(session, training.id)
    if pending is not None:
        raise TrainingError(E.TURN_PENDING, "当前轮次尚未结束")

    code_points = count_code_points(text)
    if code_points > 1500:
        raise TrainingError(
            E.TEXT_TOO_LONG, f"文字作答上限 1,500 Unicode 码点，当前 {code_points}"
        )
    if not text.strip():
        raise TrainingError(E.VALIDATION_FAILED, "文字作答不能为空")

    pack = _pack(session, training)
    phase_code, question = _require_question(session, training, pack)
    ordinal = _next_ordinal(session, training.id)

    turn = Turn(
        session_id=training.id,
        ordinal=ordinal,
        state=TurnState.ROLE_PENDING.value,
        modality=Modality.TEXT.value,
        phase_code=phase_code,
        question_kind=TurnQuestionKind(question.kind),
        probe_key=question.probe_key,
        question_text=question.text,
    )
    session.add(turn)
    session.flush()

    normalized = normalize_text(text)
    session.add(
        Utterance(
            session_id=training.id,
            turn_id=turn.id,
            speaker=UtteranceSpeaker.STUDENT,
            utterance_key=f"answer-{ordinal:02d}",
            ordinal=ordinal,
            kind=UtteranceKind.STUDENT_CONFIRMED,
            source=UtteranceSource.TYPED,
            text=normalized,
            text_digest=text_digest(normalized),
            segments=[segment.as_dict() for segment in segment_text(normalized)],
            confirmed_at=now,
        )
    )
    _enqueue_actor(session, queue, training, turn, text_plan_id=text_plan_id)
    training.phase_code = phase_code
    training.revision = int(training.revision) + 1
    training.updated_at = now
    return turn


def create_voice_turn(
    session: Session,
    *,
    training: TrainingSession,
    now: datetime,
    resolver=None,
) -> Turn:
    """语音轮次初始化：创建 ASR_PENDING 轮次，等待后续 /audio 上传。"""
    if training.state != SessionState.OPEN.value:
        raise TrainingError(E.SESSION_NOT_OPEN, "会话已不在开放状态，不能创建新轮次")
    pending = _pending_turn(session, training.id)
    if pending is not None:
        raise TrainingError(E.TURN_PENDING, "当前轮次尚未结束")

    release = session.get(Release, training.release_id)
    scenario = session.get(ScenarioVersion, release.scenario_version_id) if release else None
    support = (scenario.modality_support or {}) if scenario else {}
    if not bool(support.get("voice")):
        raise TrainingError(E.VALIDATION_FAILED, "该任务暂不支持语音通道")

    requires_asr_egress = (
        resolver.asr_requires_egress_consent(session, principal_id=training.principal_id)
        if resolver is not None
        else True
    )
    required_purposes = (
        ("training_notice", "voice_asr_egress")
        if requires_asr_egress
        else ("training_notice",)
    )
    granted = granted_purposes(session, training.principal_id)
    missing = [p for p in required_purposes if p not in granted]
    if missing:
        msg = (
            "语音作答需要训练告知与语音转写外发同意；你也可以改用文字作答。"
            if requires_asr_egress
            else "语音作答需要同意训练告知；你也可以改用文字作答。"
        )
        raise TrainingError(E.CONSENT_REQUIRED, msg)

    pack = _pack(session, training)
    phase_code, question = _require_question(session, training, pack)
    ordinal = _next_ordinal(session, training.id)

    turn = Turn(
        session_id=training.id,
        ordinal=ordinal,
        state=TurnState.ASR_PENDING.value,
        modality=Modality.VOICE.value,
        phase_code=phase_code,
        question_kind=TurnQuestionKind(question.kind),
        probe_key=question.probe_key,
        question_text=question.text,
    )
    session.add(turn)
    session.flush()
    training.phase_code = phase_code
    training.revision = int(training.revision) + 1
    training.updated_at = now
    return turn


def attach_turn_audio(
    session: Session,
    *,
    training: TrainingSession,
    turn: Turn,
    file_bytes: bytes,
    declared_mime: str | None,
    duration_ms: int | None,
    now: datetime,
    queue: JobQueue,
    settings: Settings | None = None,
    resolver=None,
) -> Turn:
    """校验并暂存语音文件，登记 AudioStaging 并入队 ASR 转写。"""
    if training.state != SessionState.OPEN.value or training.deleted_at is not None:
        raise TrainingError(E.SESSION_NOT_OPEN, "会话已不在开放状态，不能上传录音")
    if turn.session_id != training.id:
        raise TrainingError(E.TURN_PENDING, "该轮次不属于当前会话")
    if turn.modality != Modality.VOICE.value:
        raise TrainingError(E.VALIDATION_FAILED, "仅语音轮次支持上传录音")
    if turn.state != TurnState.ASR_PENDING.value:
        raise TrainingError(E.TURN_PENDING, "当前轮次状态不允许上传录音")

    existing_audio = session.execute(
        select(AudioStaging).where(AudioStaging.turn_id == turn.id)
    ).scalar_one_or_none()
    if existing_audio is not None:
        raise TrainingError(E.TURN_PENDING, "该轮次已上传录音，请勿重复上传")

    requires_asr_egress = (
        resolver.asr_requires_egress_consent(session, principal_id=training.principal_id)
        if resolver is not None
        else True
    )
    required_purposes = (
        ("training_notice", "voice_asr_egress")
        if requires_asr_egress
        else ("training_notice",)
    )
    granted = granted_purposes(session, training.principal_id)
    missing = [p for p in required_purposes if p not in granted]
    if missing:
        msg = (
            "语音作答需要训练告知与语音转写外发同意；你也可以改用文字作答。"
            if requires_asr_egress
            else "语音作答需要同意训练告知；你也可以改用文字作答。"
        )
        raise TrainingError(E.CONSENT_REQUIRED, msg)

    inspected = validate_and_inspect_audio(
        file_bytes,
        declared_mime=declared_mime,
        duration_ms=duration_ms,
    )
    checksum = hashlib.sha256(file_bytes).hexdigest()
    storage_key = save_audio(settings, file_bytes, ext=inspected.ext)
    ttl_hours = min(24, max(1, int(getattr(settings, "audio_ttl_hours", 24) if settings else 24)))
    try:
        session.add(
            AudioStaging(
                session_id=training.id,
                turn_id=turn.id,
                storage_key=storage_key,
                detected_mime=inspected.mime,
                detected_format=inspected.fmt,
                size_bytes=inspected.size_bytes,
                duration_ms=inspected.duration_ms,
                checksum_sha256=checksum,
                status=AudioStagingStatus.REGISTERED.value,
                ttl_expires_at=now + timedelta(hours=ttl_hours),
            )
        )
        session.flush()
        queue.enqueue(
            session,
            EnqueueRequest(
                job_type="training.asr_transcribe",
                logical_key=f"turn:{turn.id}",
                payload={
                    "turnId": str(turn.id),
                    "sessionId": str(training.id),
                    "audioFeatures": inspected.audio_features.as_dict(),
                },
                target_kind=TARGET_KIND,
                target_id=training.id,
            ),
        )
        training.revision = int(training.revision) + 1
        training.updated_at = now
    except Exception:
        delete_audio(settings, storage_key)
        raise
    return turn


def _next_ordinal(session: Session, training_session_id) -> int:
    current = session.execute(
        select(Turn.ordinal)
        .where(Turn.session_id == training_session_id)
        .order_by(Turn.ordinal.desc())
        .limit(1)
    ).scalar_one_or_none()
    return int(current or 0) + 1


def _enqueue_actor(
    session: Session, queue: JobQueue, training: TrainingSession, turn: Turn,
    *, text_plan_id: str | None = None, next_generation: bool = False,
) -> None:
    """扮演入队：与轮次/作答写入同一事务（docs/domain-and-api.md §3）。"""
    enqueue = queue.enqueue_next_generation if next_generation else queue.enqueue
    enqueue(
        session,
        EnqueueRequest(
            job_type="training.actor_turn",
            logical_key=f"turn:{turn.id}",
            payload={
                "turnId": str(turn.id), "sessionId": str(training.id),
                **({"textPlanId": text_plan_id} if text_plan_id else {}),
            },
            target_kind=TARGET_KIND,
            target_id=training.id,
        ),
    )


def confirm_turn(
    session: Session,
    *,
    training: TrainingSession,
    turn: Turn,
    text: str,
    source: str,
    now: datetime,
    queue: JobQueue,
    resolver=None,
    text_plan_id: str | None = None,
) -> Turn:
    """确认转写或文字恢复。派发前被拦下的扮演任务只允许用原作答显式重试。"""
    if training.state != SessionState.OPEN or training.deleted_at is not None:
        raise TrainingError(E.SESSION_NOT_OPEN, "会话已不在开放状态，不能确认或恢复轮次")
    if turn.session_id != training.id:
        raise TrainingError(E.TURN_NOT_CONFIRMABLE, "该轮次不属于当前会话")
    if source == "corrected_asr" and turn.state != TurnState.TRANSCRIPT_REVIEW.value:
        raise TrainingError(
            E.TURN_NOT_CONFIRMABLE, "只有待确认的转写草稿可以修订确认"
        )
    if source == "typed_recovery" and turn.state != TurnState.FAILED.value:
        raise TrainingError(
            E.TURN_NOT_CONFIRMABLE, "只有失败的轮次可以用文字恢复"
        )
    if _pending_turn(session, training.id, exclude_turn_id=turn.id) is not None:
        raise TrainingError(E.TURN_PENDING, "其他轮次尚未结束，不能确认本轮")
    code_points = count_code_points(text)
    if code_points > 1500:
        raise TrainingError(
            E.TEXT_TOO_LONG, f"文字作答上限 1,500 Unicode 码点，当前 {code_points}"
        )
    if not text.strip():
        raise TrainingError(E.VALIDATION_FAILED, "文字作答不能为空")

    existing = session.execute(
        select(Utterance).where(
            Utterance.turn_id == turn.id,
            Utterance.kind == UtteranceKind.STUDENT_CONFIRMED.value,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return _retry_stopped_actor(
            session, training=training, turn=turn, answer=existing,
            text=text, source=source, now=now, queue=queue, resolver=resolver, text_plan_id=text_plan_id,
        )

    if source == "typed_recovery":
        cancelled_asr = session.execute(
            update(Job)
            .where(
                Job.job_type == "training.asr_transcribe",
                Job.logical_key == f"turn:{turn.id}",
                Job.target_kind == TARGET_KIND,
                Job.target_id == training.id,
                Job.state.in_((JobState.PENDING.value, JobState.LEASED.value)),
            )
            .values(
                state=JobState.CANCELLED.value,
                lease_token=None,
                lease_until=None,
                last_error_code="typed_recovery",
                finished_at=now,
                updated_at=now,
            )
        )
        if cancelled_asr.rowcount and int(cancelled_asr.rowcount) > 0:
            staged_result = session.execute(
                update(AudioStaging)
                .where(
                    AudioStaging.turn_id == turn.id,
                    AudioStaging.status != AudioStagingStatus.PURGED.value,
                )
                .values(ttl_expires_at=now, updated_at=now)
            )
            if staged_result.rowcount and int(staged_result.rowcount) > 0:
                queue.enqueue(
                    session,
                    EnqueueRequest(
                        job_type="maintenance.purge_audio",
                        logical_key=f"turn:{turn.id}",
                        payload={"turnId": str(turn.id)},
                        target_kind=TARGET_KIND,
                        target_id=training.id,
                    ),
                )

    utterance_source = (
        UtteranceSource.ASR_CORRECTED
        if source == "corrected_asr"
        else UtteranceSource.TYPED_RECOVERY
    )
    normalized = normalize_text(text)
    confirmed_quality: dict[str, Any] | None = None
    if source == "corrected_asr":
        draft = session.execute(
            select(Utterance).where(
                Utterance.turn_id == turn.id,
                Utterance.kind == UtteranceKind.ASR_DRAFT.value,
            )
        ).scalar_one_or_none()
        if draft is not None and isinstance(draft.quality, dict):
            raw_acoustic = draft.quality.get("acoustic")
            if isinstance(raw_acoustic, dict):
                confirmed_quality = {
                    "acoustic": compute_acoustic_metrics(raw_acoustic, normalized)
                }
    session.add(
        Utterance(
            session_id=training.id,
            turn_id=turn.id,
            speaker=UtteranceSpeaker.STUDENT,
            utterance_key=f"answer-{turn.ordinal:02d}",
            ordinal=turn.ordinal,
            kind=UtteranceKind.STUDENT_CONFIRMED,
            source=utterance_source,
            text=normalized,
            text_digest=text_digest(normalized),
            segments=[segment.as_dict() for segment in segment_text(normalized)],
            quality=confirmed_quality,
            confirmed_at=now,
        )
    )
    turn.state = TurnState.ROLE_PENDING
    turn.confirmed_at = now
    turn.failure_code = None
    turn.failure_detail = None
    _enqueue_actor(session, queue, training, turn, text_plan_id=text_plan_id)
    training.revision = int(training.revision) + 1
    training.updated_at = now
    return turn


def _retry_stopped_actor(
    session: Session,
    *,
    training: TrainingSession,
    turn: Turn,
    answer: Utterance,
    text: str,
    source: str,
    now: datetime,
    queue: JobQueue,
    resolver=None,
    text_plan_id: str | None = None,
) -> Turn:
    """调用方持主体与会话锁。只恢复未派发的终止作业，不改写已确认作答。"""
    from career_sim.jobs.lease import LeaseLostError
    from career_sim.providers.base import ProviderError
    from career_sim.usecases.async_guard import require_dispatch_consent

    if (
        source != "typed_recovery"
        or turn.state != TurnState.FAILED
        or normalize_text(text) != answer.text
    ):
        raise TrainingError(E.TURN_NOT_CONFIRMABLE, "已确认作答不可覆盖；授权恢复须使用原作答")
    last = session.execute(
        select(Job)
        .where(
            Job.job_type == "training.actor_turn",
            Job.logical_key == f"turn:{turn.id}",
            Job.target_kind == TARGET_KIND,
            Job.target_id == training.id,
        )
        .order_by(Job.generation.desc())
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if last is None or last.state != "dead" or last.last_error_code not in _RECONFIRM_ACTOR:
        raise TrainingError(E.TURN_NOT_CONFIRMABLE, "只有授权或模型变更导致派发中止时才能用原作答重试")
    if _pending_turn(session, training.id, exclude_turn_id=turn.id) is not None:
        raise TrainingError(E.TURN_PENDING, "其他轮次尚未结束，不能恢复本轮")
    pack = _pack(session, training)
    actor_provider_name = str(pack.actor_config.get("provider", "mock"))
    if resolver is not None:
        try:
            if text_plan_id:
                selected = resolver.text_plan(session, principal_id=training.principal_id)
                _check_text_plan(text_plan_id, selected.get("planId"))
                actor_provider_name = selected["actor"]["provider"]
            else:
                actor_provider_name, _, _ = resolver.resolve_actor(
                    session, principal_id=training.principal_id, pack=pack
                )
        except ProviderError as exc:
            raise TrainingError(E.PROVIDER_UNAVAILABLE, str(exc)) from None
    try:
        require_dispatch_consent(session, training, actor_provider_name)
    except LeaseLostError:
        raise TrainingError(E.CONSENT_REQUIRED, "恢复扮演前请重新确认当前训练告知和文本外发同意") from None

    _enqueue_actor(session, queue, training, turn, text_plan_id=text_plan_id, next_generation=True)
    turn.state = TurnState.ROLE_PENDING
    turn.failure_code = None
    turn.failure_detail = None
    turn.updated_at = now
    training.revision = int(training.revision) + 1
    training.updated_at = now
    return turn


def discard_turn(
    session: Session,
    *,
    training: TrainingSession,
    turn: Turn,
    now: datetime,
    queue: JobQueue,
) -> None:
    """放弃确认前/转写中的轮次：释放轮次约束并在有暂存录音时触发清除。"""
    if training.state != SessionState.OPEN.value or training.deleted_at is not None:
        raise TrainingError(E.SESSION_NOT_OPEN, "会话已不在开放状态，不能放弃轮次")
    if turn.session_id != training.id:
        raise TrainingError(E.TURN_NOT_DISCARDABLE, "该轮次不属于当前会话")
    if turn.state not in {
        TurnState.ASR_PENDING.value,
        TurnState.TRANSCRIPT_REVIEW.value,
        TurnState.FAILED.value,
    }:
        raise TrainingError(E.TURN_NOT_DISCARDABLE, "该轮次当前不能放弃")
    turn.state = TurnState.DISCARDED
    turn.discarded_at = now
    turn.failure_code = None
    turn.failure_detail = None
    session.execute(
        update(Job)
        .where(
            Job.job_type.in_(("training.asr_transcribe", "training.actor_turn")),
            Job.logical_key == f"turn:{turn.id}",
            Job.target_kind == TARGET_KIND,
            Job.target_id == training.id,
            Job.state.in_((JobState.PENDING.value, JobState.LEASED.value)),
        )
        .values(
            state=JobState.CANCELLED.value,
            lease_token=None,
            lease_until=None,
            last_error_code="turn_discarded",
            finished_at=now,
            updated_at=now,
        )
    )
    staged_result = session.execute(
        update(AudioStaging)
        .where(
            AudioStaging.turn_id == turn.id,
            AudioStaging.status != AudioStagingStatus.PURGED.value,
        )
        .values(ttl_expires_at=now, updated_at=now)
    )
    if staged_result.rowcount and int(staged_result.rowcount) > 0:
        queue.enqueue(
            session,
            EnqueueRequest(
                job_type="maintenance.purge_audio",
                logical_key=f"turn:{turn.id}",
                payload={"turnId": str(turn.id)},
                target_kind=TARGET_KIND,
                target_id=training.id,
            ),
        )
    training.revision = int(training.revision) + 1
    training.updated_at = now


def submit_session(
    session: Session,
    *,
    training: TrainingSession,
    now: datetime,
    queue: JobQueue,
    resolver=None,
    expected_plan: str | None = None,
) -> SubmissionResult:
    """提交封存并排队评分：快照与评分入队同事务。"""
    from career_sim.providers.base import ProviderError

    if training.state != SessionState.OPEN.value:
        raise TrainingError(E.SUBMIT_NOT_ALLOWED, "只有开放中的会话可以提交")
    pending = _pending_turn(session, training.id)
    if pending is not None:
        raise TrainingError(E.TURN_PENDING, "当前轮次尚未结束，请等待或处理后提交")
    completed = _completed_turn_count(session, training.id)
    pack = _pack(session, training)
    if completed < pack.min_completed_turns:
        raise TrainingError(
            E.SUBMIT_NOT_ALLOWED,
            f"至少需要 {pack.min_completed_turns} 个已完成作答才能提交",
        )

    if resolver is not None:
        try:
            frozen_profile = resolver.resolve_runtime_profile(
                session,
                principal_id=training.principal_id,
                pack=pack,
                require_asr=False,
            )
        except ProviderError as exc:
            if expected_plan is not None:
                _check_text_plan(expected_plan, None)
            raise TrainingError(E.PROVIDER_UNAVAILABLE, str(exc)) from None
    else:
        frozen_profile = dict(pack.provider_profile)
    if expected_plan is not None:
        _check_text_plan(expected_plan, resolver.text_plan_id(training.principal_id, frozen_profile))

    answers = list(
        session.execute(
            select(Utterance)
            .join(Turn, Utterance.turn_id == Turn.id)
            .where(
                Utterance.session_id == training.id,
                Utterance.kind == UtteranceKind.STUDENT_CONFIRMED.value,
                Turn.state == TurnState.COMPLETE.value,
            )
            .order_by(Utterance.ordinal.asc())
        )
        .scalars()
        .all()
    )
    snapshot = AssessmentSnapshot(
        session_id=training.id,
        principal_id=training.principal_id,
        release_id=training.release_id,
        rubric_version_id=_rubric_version_id(session, training),
        prompt_version_id=_prompt_version_id(session, training),
        scorer_policy_version=pack.scorer_policy_version,
        provider_profile=frozen_profile,
        answer_utterance_ids=[row.utterance_key for row in answers],
        content_digest=_snapshot_digest(answers),
        release_content_digest=digest_of(pack),
        comparison_key=training.comparison_key,
        frozen_at=now,
    )
    session.add(snapshot)
    session.flush()

    _enqueue_assessment_pipeline(session, queue, snapshot=snapshot, training=training)

    training.state = SessionState.SUBMITTED
    training.submitted_at = now
    training.revision = int(training.revision) + 1
    training.updated_at = now
    return SubmissionResult(
        session_id=training.id,
        snapshot_id=snapshot.id,
        state=training.state,
        revision=int(training.revision),
    )


def _rubric_version_id(session: Session, training: TrainingSession):
    release = session.get(Release, training.release_id)
    return release.rubric_version_id if release else None


def _prompt_version_id(session: Session, training: TrainingSession):
    release = session.get(Release, training.release_id)
    return release.prompt_version_id if release else None


def _snapshot_digest(answers: list[Utterance]) -> str:
    import hashlib
    import json

    payload = json.dumps(
        [{"utteranceId": row.utterance_key, "text": row.text} for row in answers],
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "sha256:" + hashlib.sha256(payload.encode("utf-8")).hexdigest()


def retry_score(
    session: Session,
    *,
    training: TrainingSession,
    now: datetime,
    queue: JobQueue,
) -> SubmissionResult:
    """重试评分：仅 SCORE_FAILED；沿用原快照，限制频率。"""
    if training.state != SessionState.SCORE_FAILED.value:
        raise TrainingError(E.SESSION_NOT_OPEN, "只有评分失败的会话可以重试")
    snapshot = session.execute(
        select(AssessmentSnapshot).where(AssessmentSnapshot.session_id == training.id)
    ).scalar_one_or_none()
    if snapshot is None:
        raise TrainingError(E.SESSION_NOT_OPEN, "找不到评分快照，请重新提交")
    if not review_protocol_supported(snapshot.provider_profile):
        raise TrainingError(E.SESSION_NOT_OPEN, REVIEW_PROTOCOL_CHANGED, retryable=False)

    from career_sim.domain.models import Job

    last = session.execute(
        select(Job)
        .where(
            Job.job_type.in_(
                ("assessment.judge_score", "assessment.report_build")
            ),
            Job.target_kind == TARGET_KIND,
            Job.target_id == training.id,
        )
        .order_by(Job.updated_at.desc())
        .limit(1)
    ).scalar_one_or_none()
    if last is not None and last.updated_at is not None:
        updated_at = last.updated_at
        if updated_at.tzinfo is None:
            updated_at = updated_at.replace(tzinfo=UTC)
        elapsed = (now - updated_at).total_seconds()
        if elapsed < RETRY_MIN_INTERVAL_SECONDS:
            raise TrainingError(
                E.SCORE_RETRY_TOO_SOON,
                f"评分重试间隔不足 {RETRY_MIN_INTERVAL_SECONDS} 秒，请稍后再试",
            )

    missing = set(REQUIRED_CONSENT_PURPOSES) - granted_purposes(session, training.principal_id)
    if missing:
        raise TrainingError(E.CONSENT_REQUIRED, "重试评分前请重新确认训练告知和文本外发同意")

    # 已完成的采样属于同一冻结快照。断网后只补缺少的槽位，避免重复外发。
    from sqlalchemy import delete

    from career_sim.usecases.evaluation import maybe_enqueue_report

    cancel_session_jobs(session, training.id, now=now)
    session.execute(delete(AssessmentSample).where(
        AssessmentSample.snapshot_id == snapshot.id,
        AssessmentSample.status != SampleStatus.SUCCEEDED,
    ))
    training.state = SessionState.SUBMITTED
    training.revision = int(training.revision) + 1
    training.updated_at = now
    if not maybe_enqueue_report(session, queue, snapshot=snapshot, training=training):
        _enqueue_assessment_pipeline(session, queue, snapshot=snapshot, training=training)
    return SubmissionResult(
        session_id=training.id,
        snapshot_id=snapshot.id,
        state=training.state,
        revision=int(training.revision),
    )


def _enqueue_assessment_pipeline(
    session: Session,
    queue: JobQueue,
    *,
    snapshot: AssessmentSnapshot,
    training: TrainingSession,
) -> None:
    """入队两个独立低温复采样（同一事务）。

    ``UNIQUE(snapshot.session_id)`` 保证一份会话只有一份快照；刷新或重试都复用
    同一快照，``JobQueue.enqueue`` 对同 ``(job_type, logical_key)`` 的活跃作业
    直接复用，因此不会产生第二份报告。

    评审处理器在所需槽位全部成功后入队报告；若手动恢复时全部就绪，则直接构建
    （``usecases.evaluation.maybe_enqueue_report``）。否则报告作业会在供应商
    还在技术重试时反复空转，白白消耗 attempts。
    """
    from career_sim.usecases.evaluation import SLOT_PRIMARY, SLOT_RESAMPLE

    snapshot_id = snapshot.id
    completed = set(session.scalars(select(AssessmentSample.slot).where(
        AssessmentSample.snapshot_id == snapshot_id,
        AssessmentSample.status == SampleStatus.SUCCEEDED,
    )))
    for slot in (SLOT_PRIMARY, SLOT_RESAMPLE):
        if slot in completed:
            continue
        queue.enqueue(
            session,
            EnqueueRequest(
                job_type="assessment.judge_score",
                logical_key=f"snapshot:{snapshot_id}:{slot}",
                payload={
                    "snapshotId": str(snapshot_id),
                    "sessionId": str(training.id),
                    "slot": slot,
                },
                target_kind=TARGET_KIND,
                target_id=training.id,
            ),
        )


def abandon_session(
    session: Session,
    *,
    training: TrainingSession,
    now: datetime,
    queue: JobQueue | None = None,
) -> None:
    if training.state != SessionState.OPEN.value:
        raise TrainingError(E.SESSION_NOT_OPEN, "只有开放中的会话可以放弃")
    training.state = SessionState.ABANDONED
    cancel_session_jobs(session, training.id, now=now)
    staged_result = session.execute(
        update(AudioStaging)
        .where(
            AudioStaging.session_id == training.id,
            AudioStaging.status != AudioStagingStatus.PURGED.value,
        )
        .values(ttl_expires_at=now, updated_at=now)
    )
    if staged_result.rowcount and int(staged_result.rowcount) > 0:
        effective_queue = queue
        if effective_queue is None:
            from sqlalchemy.orm import sessionmaker

            from career_sim.clock import FixedClock

            effective_queue = JobQueue(
                sessionmaker(bind=session.get_bind()), clock=FixedClock(now)
            )
        effective_queue.enqueue(
            session,
            EnqueueRequest(
                job_type="maintenance.purge_audio",
                logical_key=f"session:{training.id}",
                payload={"sessionId": str(training.id)},
                target_kind=TARGET_KIND,
                target_id=training.id,
                run_after=now,
            ),
        )
    training.revision = int(training.revision) + 1
    training.updated_at = now


def delete_session(session: Session, *, training: TrainingSession, now: datetime) -> dict:
    """删除单个会话：立即隐藏并取消未发布作业。"""
    training.state = SessionState.DELETING
    training.deleted_at = now
    training.deletion_reason = "user_requested"
    cancel_session_jobs(session, training.id, now=now)
    from career_sim.usecases.privacy import enqueue_privacy_request

    enqueue_privacy_request(
        session, principal_id=training.principal_id, kind="session_deletion", now=now,
        scope={"sessionIds": [str(training.id)]},
    )
    training.revision = int(training.revision) + 1
    training.updated_at = now
    return {
        "id": str(training.id),
        "state": SessionState.DELETING.value,
        "revision": int(training.revision),
        "statusUrl": f"/api/v1/sessions/{training.id}",
    }


def turn_detail(session: Session, *, training: TrainingSession, turn: Turn) -> dict:
    utterances = list(
        session.execute(
            select(Utterance)
            .where(Utterance.turn_id == turn.id)
            .order_by(Utterance.ordinal.asc())
        )
        .scalars()
        .all()
    )
    payload = []
    for row in utterances:
        if row.kind == UtteranceKind.ASR_DRAFT.value:
            continue
        item = {
            "utteranceId": row.utterance_key,
            "role": row.speaker,
            "text": row.text,
            "source": _utterance_source(row.source),
            "confirmed": row.kind == UtteranceKind.STUDENT_CONFIRMED.value,
            "createdAt": iso_utc(row.created_at),
        }
        if row.confirmed_at:
            item["confirmedAt"] = iso_utc(row.confirmed_at)
        if row.segments:
            item["segments"] = [
                {
                    "segmentId": str(segment["segmentId"]),
                    "text": str(segment["text"]),
                    **(
                        {"startCp": int(segment["startCp"])}
                        if segment.get("startCp") is not None
                        else {}
                    ),
                    **(
                        {"endCp": int(segment["endCp"])}
                        if segment.get("endCp") is not None
                        else {}
                    ),
                }
                for segment in row.segments
            ]
        payload.append(item)

    question = _question_payload(turn)
    if turn.question_kind == TurnQuestionKind.FALLBACK.value:
        question["source"] = RoleModeEnum.SCRIPT_FALLBACK.value
    else:
        question["source"] = RoleModeEnum.MODEL.value

    can_confirm = True
    if turn.state == TurnState.FAILED.value:
        can_confirm = _can_confirm_failed_turn(
            session,
            training_id=training.id,
            turn=turn,
            utterances=utterances,
        )
    actions = _turn_actions(turn, can_confirm=can_confirm)

    detail = {
        "schemaVersion": "1.0.0",
        "turnId": str(turn.id),
        "sessionId": str(training.id),
        "ordinal": int(turn.ordinal),
        "state": turn.state,
        "modality": turn.modality,
        "roleMode": turn.role_mode or RoleModeEnum.MODEL.value,
        "phaseCode": turn.phase_code,
        "question": question,
        "utterances": payload or [_placeholder_utterance(turn)],
        "allowedActions": actions,
        "revision": int(training.revision),
        "statusUrl": f"/api/v1/sessions/{training.id}/turns/{turn.id}",
        "createdAt": iso_utc(turn.created_at),
        "updatedAt": iso_utc(turn.updated_at),
    }
    draft = next((row for row in utterances if row.kind == UtteranceKind.ASR_DRAFT.value), None)
    if turn.state == TurnState.TRANSCRIPT_REVIEW.value and draft is not None:
        asr_draft: dict[str, Any] = {
            "text": draft.text,
            "editable": True,
            "expiresAt": iso_utc(draft.created_at + timedelta(hours=24)),
        }
        if isinstance(draft.quality, dict) and isinstance(draft.quality.get("acoustic"), dict):
            asr_draft["acoustic"] = dict(draft.quality["acoustic"])
        detail["asrDraft"] = asr_draft
    if turn.failure_code:
        detail["failure"] = {
            "code": turn.failure_code,
            "message": turn.failure_detail or "该轮次处理失败，可以改用文字作答。",
            "retryable": (
                session.scalar(
                    select(Job.id).where(
                        Job.job_type == "training.actor_turn",
                        Job.logical_key == f"turn:{turn.id}",
                        Job.target_kind == TARGET_KIND,
                        Job.target_id == training.id,
                        Job.state.in_((JobState.PENDING.value, JobState.LEASED.value)),
                    ).limit(1)
                ) is not None
                if any(row.kind == UtteranceKind.STUDENT_CONFIRMED.value for row in utterances)
                else turn.failure_code == TurnFailureCode.ASR_TIMEOUT.value
            ),
            "recoverableActions": actions,
        }
    return detail


def _placeholder_utterance(turn: Turn) -> dict:
    """轮次刚创建、还没有任何话轮时，用角色提问占位保证 utterances 非空。"""
    return {
        "utteranceId": f"role-{turn.ordinal:02d}",
        "role": "role",
        "text": turn.question_text,
        "source": "role_model",
        "confirmed": False,
        "createdAt": iso_utc(turn.created_at),
    }


def _utterance_source(source: str) -> str:
    mapping = {
        UtteranceSource.ROLE_MODEL.value: "role_model",
        UtteranceSource.ROLE_SCRIPT_FALLBACK.value: "role_script_fallback",
        UtteranceSource.ASR_CORRECTED.value: "corrected_asr",
        UtteranceSource.TYPED_RECOVERY.value: "typed_recovery",
        UtteranceSource.ASR_DRAFT.value: "corrected_asr",
        UtteranceSource.ASR_CONFIRMED.value: "corrected_asr",
    }
    return mapping.get(source, "typed")


def _can_confirm_failed_turn(
    session: Session,
    *,
    training_id: uuid.UUID,
    turn: Turn,
    utterances: list[Utterance],
) -> bool:
    has_confirmed = any(
        row.kind == UtteranceKind.STUDENT_CONFIRMED.value for row in utterances
    )
    if not has_confirmed:
        return True
    last = session.execute(
        select(Job)
        .where(
            Job.job_type == "training.actor_turn",
            Job.logical_key == f"turn:{turn.id}",
            Job.target_kind == TARGET_KIND,
            Job.target_id == training_id,
        )
        .order_by(Job.generation.desc())
        .limit(1)
    ).scalar_one_or_none()
    return (
        last is not None
        and last.state == JobState.DEAD.value
        and last.last_error_code in _RECONFIRM_ACTOR
    )


def _turn_actions(turn: Turn, *, can_confirm: bool = True) -> list[str]:
    from career_sim.enums import AllowedAction

    if turn.state == TurnState.ASR_PENDING.value:
        return [
            AllowedAction.DISCARD_TURN.value,
            AllowedAction.VIEW_STATUS.value,
        ]
    if turn.state == TurnState.TRANSCRIPT_REVIEW.value:
        return [
            AllowedAction.CONFIRM_TURN.value,
            AllowedAction.DISCARD_TURN.value,
            AllowedAction.VIEW_STATUS.value,
        ]
    if turn.state == TurnState.FAILED.value:
        actions = []
        if can_confirm:
            actions.append(AllowedAction.CONFIRM_TURN.value)
        actions.extend(
            [
                AllowedAction.DISCARD_TURN.value,
                AllowedAction.VIEW_STATUS.value,
            ]
        )
        return actions
    return [AllowedAction.VIEW_STATUS.value]


def get_owned_turn(session: Session, training: TrainingSession, turn_id) -> Turn | None:
    try:
        parsed = uuid.UUID(str(turn_id))
    except (ValueError, AttributeError, TypeError):
        return None
    turn = session.get(Turn, parsed)
    if turn is None or turn.session_id != training.id:
        return None
    return turn


def resolve_tts_target(
    session: Session,
    *,
    training: TrainingSession,
    source: str,
    turn_id: uuid.UUID | None = None,
) -> tuple[str, str, str]:
    """仅解析经过审定的可见角色台词（docs/ai-and-scoring.md:99）。"""
    pack = _pack(session, training)
    language = str(pack.actor_prompt.get("language") or "zh-CN")
    if source == "opening":
        text = str(pack.opening.get("roleText") or "").strip()
        if not text:
            raise TrainingError(E.TTS_TEXT_UNAVAILABLE, "当前会话开场台词暂无可朗读文本。")
        return text, language, f"tts:{training.id}:opening"
    if source == "turn":
        if turn_id is None:
            raise TrainingError(E.VALIDATION_FAILED, "source 为 turn 时必须提供 turn_id。")
        turn = get_owned_turn(session, training, turn_id)
        if turn is None:
            raise TrainingError(E.RESOURCE_NOT_FOUND, "资源不存在或无权访问")
        if turn.state != TurnState.COMPLETE.value:
            raise TrainingError(
                E.TTS_TEXT_UNAVAILABLE,
                "当前轮次尚未生成可朗读的角色回复。",
            )
        role_utterance = session.execute(
            select(Utterance).where(
                Utterance.session_id == training.id,
                Utterance.turn_id == turn.id,
                Utterance.speaker == UtteranceSpeaker.ROLE.value,
                Utterance.kind == UtteranceKind.ROLE_REPLY.value,
                Utterance.source.in_(
                    (
                        UtteranceSource.ROLE_MODEL.value,
                        UtteranceSource.ROLE_SCRIPT_FALLBACK.value,
                    )
                ),
            )
        ).scalar_one_or_none()
        text = (role_utterance.text if role_utterance is not None else "").strip()
        if not text:
            raise TrainingError(
                E.TTS_TEXT_UNAVAILABLE,
                "当前轮次暂无可朗读的角色回复。",
            )
        return text, language, f"tts:{training.id}:turn:{turn.id}"
    raise TrainingError(E.VALIDATION_FAILED, f"不支持的朗读来源: {source}")


__all__ = [
    "RETRY_MIN_INTERVAL_SECONDS",
    "SESSION_OPEN_MINUTES",
    "SubmissionResult",
    "TrainingError",
    "abandon_session",
    "attach_turn_audio",
    "confirm_turn",
    "create_session",
    "create_text_turn",
    "create_voice_turn",
    "delete_session",
    "discard_turn",
    "get_owned_session",
    "get_owned_turn",
    "latest_sessions",
    "list_sessions",
    "resolve_tts_target",
    "retry_score",
    "session_detail",
    "submit_session",
    "turn_detail",
]
