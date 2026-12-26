"""异步副作用在同一短事务内锁定主体、会话和租约。"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from career_sim.domain.models import ConsentEvent, Principal, TrainingSession, Turn
from career_sim.jobs.lease import LeaseLostError, WritebackRejection
from career_sim.jobs.worker import JobContext


def lock_job_training(
    session: Session,
    ctx: JobContext,
    training_id,
    *,
    states: tuple[str, ...],
) -> TrainingSession:
    """与删除、API mutation 使用 Principal → TrainingSession → Job 锁序。

    外部调用前只短暂核验，调用返回后再次核验，并持锁提交副作用；
    不在供应商网络 I/O 期间持有数据库行锁。
    """
    training = session.get(TrainingSession, training_id)
    if training is None:
        raise LeaseLostError(WritebackRejection.WRONG_STATE, ctx.job_id)
    principal = session.get(
        Principal, training.principal_id, with_for_update=True, populate_existing=True
    )
    training = session.get(
        TrainingSession, training_id, with_for_update=True, populate_existing=True
    )
    ctx.queue.guard_in_transaction(
        session, ctx.job_id, ctx.lease_token, generation=ctx.job.generation
    )
    if (
        principal is None
        or principal.disabled_at is not None
        or training is None
        or training.deleted_at is not None
        or training.state not in states
    ):
        raise LeaseLostError(WritebackRejection.WRONG_STATE, ctx.job_id)
    return training


def lock_job_turn(session: Session, ctx: JobContext, turn_id) -> tuple[Turn, TrainingSession]:
    turn = session.get(Turn, turn_id)
    if turn is None:
        raise LeaseLostError(WritebackRejection.WRONG_STATE, ctx.job_id)
    training = lock_job_training(session, ctx, turn.session_id, states=("OPEN",))
    turn = session.get(Turn, turn_id, with_for_update=True, populate_existing=True)
    if turn is None or turn.state == "DISCARDED":
        raise LeaseLostError(WritebackRejection.WRONG_STATE, ctx.job_id)
    return turn, training


@dataclass(frozen=True)
class DispatchConsent:
    """一次外发使用的授权事件；重新授予不延续旧请求的写回权限。"""

    principal_id: UUID
    provider: str
    egress_purpose: str
    notice_version: str
    events: tuple[tuple[str, UUID, int], ...]


def require_dispatch_consent(
    session: Session,
    training: TrainingSession,
    provider: str,
    *,
    egress_purpose: str = "text_egress",
) -> DispatchConsent | None:
    """持主体锁时逐次核验当前告知版本和相应用途；离线 mock / 本地 local-sherpa 无外发。"""
    if provider in {"mock", "local-sherpa"}:
        return None
    return account_dispatch_consent(
        session, training.principal_id, provider, egress_purpose=egress_purpose
    )


def account_dispatch_consent(
    session: Session, principal_id: UUID, provider: str, *, egress_purpose: str = "text_egress",
) -> DispatchConsent:
    """复用同一套外发授权事件检查，允许不创建训练会话的单次请求。"""
    from career_sim.usecases.identity import NOTICE_VERSION

    events = []
    for purpose in ("training_notice", egress_purpose):
        latest = session.execute(
            select(ConsentEvent)
            .where(
                ConsentEvent.principal_id == principal_id,
                ConsentEvent.purpose == purpose,
            )
            .order_by(ConsentEvent.event_seq.desc())
            .limit(1)
        ).scalar_one_or_none()
        if latest is None or not latest.granted or latest.notice_version != NOTICE_VERSION:
            raise LeaseLostError(WritebackRejection.CONSENT_REJECTED)
        events.append((purpose, latest.id, latest.event_seq))
    return DispatchConsent(
        principal_id=principal_id,
        provider=provider,
        egress_purpose=egress_purpose,
        notice_version=NOTICE_VERSION,
        events=tuple(events),
    )


def require_writeback_consent(
    session: Session,
    training: TrainingSession,
    consent: DispatchConsent | None,
) -> None:
    """在既有主体/会话/租约锁内复核，拒绝授权失效后的所有响应副作用。"""
    if consent is None:
        return
    if training.principal_id != consent.principal_id or require_dispatch_consent(
        session, training, consent.provider, egress_purpose=consent.egress_purpose
    ) != consent:
        raise LeaseLostError(WritebackRejection.CONSENT_REJECTED)
