"""删除请求入队与活跃数据库清除，保留无对话内容的完成水位。

这里只承诺本数据库中的活跃副本；用户导出的文件、备份和外部供应商副本
不在本机清除器的可控范围内。包含 audio_staging 暂存音频文件的物理删除。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session, sessionmaker

from career_sim.audio import delete_audio
from career_sim.clock import FixedClock
from career_sim.config import Settings
from career_sim.domain.models import (
    Account,
    AssessmentSample,
    AssessmentSnapshot,
    AudioStaging,
    AuditEvent,
    ConsentEvent,
    CriterionResult,
    EvidenceSpan,
    ExportBatch,
    IdempotencyRecord,
    Job,
    LoginSession,
    PracticeNote,
    Principal,
    PrivacyRequest,
    PrivacyRequestStatus,
    Report,
    StudyEnrollment,
    StudySlot,
    TrainingSession,
    Turn,
    Utterance,
)
from career_sim.jobs.queue import EnqueueRequest, JobQueue

if TYPE_CHECKING:
    from career_sim.providers.credentials import CredentialStore

PURGE_JOB_TYPE = "maintenance.purge_privacy"


def enqueue_privacy_request(
    session: Session, *, principal_id, kind: str, now: datetime, scope: dict
) -> PrivacyRequest:
    from datetime import timedelta

    request = session.execute(
        select(PrivacyRequest).where(
            PrivacyRequest.principal_id == principal_id,
            PrivacyRequest.kind == kind,
            PrivacyRequest.status.in_(("pending", "in_progress")),
        ).with_for_update()
    ).scalar_one_or_none()
    if request is not None:
        merged = dict(request.scope or {})
        if "sessionIds" in scope:
            merged["sessionIds"] = sorted(set(merged.get("sessionIds", [])) | set(scope["sessionIds"]))
        request.scope = {**scope, **merged}
        return request
    request = PrivacyRequest(
        principal_id=principal_id,
        kind=kind,
        status="in_progress",
        scope=scope,
        requested_at=now,
        due_at=now + timedelta(hours=24),
    )
    session.add(request)
    session.flush()
    queue = JobQueue(sessionmaker(bind=session.get_bind()), clock=FixedClock(now))
    queue.enqueue(
        session,
        EnqueueRequest(
            PURGE_JOB_TYPE,
            f"privacy:{request.id}",
            payload={"requestId": str(request.id), "principalId": str(principal_id)},
            target_kind="privacy_request",
            target_id=request.id,
            max_attempts=20,
        ),
    )
    return request


def purge_expired_practice_notes(session: Session, *, now: datetime) -> None:
    """清除到期的目标和草稿，不落含个人信息的定时作业。"""
    session.execute(
        delete(PracticeNote).where(PracticeNote.expires_at <= now)
        .execution_options(synchronize_session=False)
    )


def purge_training_data(
    session: Session,
    session_ids: list,
    *,
    settings: Settings | Path | None = None,
) -> int:
    """显式按外键顺序清理，SQLite 与 PostgreSQL 得到相同结果。"""
    if not session_ids:
        return 0
    storage_keys = list(
        session.execute(
            select(AudioStaging.storage_key).where(AudioStaging.session_id.in_(session_ids))
        )
        .scalars()
        .all()
    )
    snapshots = select(AssessmentSnapshot.id).where(AssessmentSnapshot.session_id.in_(session_ids))
    reports = select(Report.id).where(Report.session_id.in_(session_ids))
    utterances = select(Utterance.id).where(Utterance.session_id.in_(session_ids))
    for model, predicate in (
        (PracticeNote, PracticeNote.utterance_id.in_(utterances)),
        (EvidenceSpan, EvidenceSpan.session_id.in_(session_ids)),
        (CriterionResult, CriterionResult.report_id.in_(reports)),
        (Report, Report.session_id.in_(session_ids)),
        (AssessmentSample, AssessmentSample.snapshot_id.in_(snapshots)),
        (AssessmentSnapshot, AssessmentSnapshot.session_id.in_(session_ids)),
        (AudioStaging, AudioStaging.session_id.in_(session_ids)),
        (Utterance, Utterance.session_id.in_(session_ids)),
        (Turn, Turn.session_id.in_(session_ids)),
        (Job, (Job.target_kind == "training_session") & Job.target_id.in_(session_ids)),
    ):
        session.execute(delete(model).where(predicate).execution_options(synchronize_session=False))
    session.execute(
        update(StudySlot).where(StudySlot.session_id.in_(session_ids)).values(session_id=None)
    )
    result = session.execute(
        delete(TrainingSession).where(TrainingSession.id.in_(session_ids))
        .execution_options(synchronize_session=False)
    )
    for key in storage_keys:
        delete_audio(settings, key)
    return int(result.rowcount or 0)


def purge_account_data(
    session: Session,
    principal: Principal,
    *,
    settings: Settings | Path | None = None,
    credential_store: CredentialStore | None = None,
) -> int:
    from career_sim.providers import chatgpt_login
    from career_sim.providers.credentials import WindowsCredentialStore
    from career_sim.usecases.byok import delete_connection

    store = credential_store if credential_store is not None else WindowsCredentialStore()
    delete_connection(session, principal.id, store)
    chatgpt_login.purge(principal.id)
    ids = list(session.execute(
        select(TrainingSession.id).where(TrainingSession.principal_id == principal.id)
        .order_by(TrainingSession.id).with_for_update()
    ).scalars())
    enrollments = select(StudyEnrollment.id).where(StudyEnrollment.principal_id == principal.id)
    session.execute(delete(StudySlot).where(StudySlot.enrollment_id.in_(enrollments)))
    session.execute(delete(StudyEnrollment).where(StudyEnrollment.principal_id == principal.id))
    count = purge_training_data(session, ids, settings=settings)
    for model, column in (
        (Account, Account.principal_id),
        (LoginSession, LoginSession.principal_id),
        (ConsentEvent, ConsentEvent.principal_id),
        (IdempotencyRecord, IdempotencyRecord.principal_id),
        (ExportBatch, ExportBatch.requested_by_principal_id),
    ):
        session.execute(delete(model).where(column == principal.id).execution_options(synchronize_session=False))
    session.execute(
        update(ExportBatch).where(ExportBatch.approved_by_principal_id == principal.id)
        .values(approved_by_principal_id=None)
    )
    principal.display_alias = None
    return count


def record_completion(session: Session, request: PrivacyRequest, *, now: datetime, count: int) -> None:
    request.status = PrivacyRequestStatus.COMPLETED
    request.completed_at = now
    request.receipt = {
        "activeDatabasePurged": True,
        "sessionsPurged": count,
        "retained": ["disabled_principal_tombstone", "privacy_receipt", "audit_metadata"],
        "excludes": ["user_exports", "backups", "external_provider_copies"],
    }
    session.add(AuditEvent(
        actor_principal_id=request.principal_id,
        action="privacy.purge_completed",
        resource_kind="privacy_request",
        resource_id=request.id,
        occurred_at=now,
        event_metadata={"kind": request.kind, "sessionsPurged": count},
    ))
