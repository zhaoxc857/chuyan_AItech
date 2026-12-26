"""PostgreSQL 租约式作业队列（ADR-03）。

要点（docs/domain-and-api.md §3「队列与并发约定」）：

- **事务入队**：``enqueue`` 在调用方事务内执行，与业务数据写入同事务；
- **小事务认领**：``claim`` 用 ``FOR UPDATE SKIP LOCKED`` 选取到期作业并
  ``UPDATE`` 置为 ``leased``，**提交后才执行 I/O**；
- **租约**：随机 ``lease_token`` + ``lease_until`` + ``attempts`` + ``run_after``；
- **续租**：``heartbeat`` 只续租约有效期，不改状态；
- **退避**：``fail`` 按指数 + 抖动重排 ``run_after``，达到 ``max_attempts`` 进 ``dead``；
- **写回校验**：``complete`` / ``fail`` 先在短事务内核验租约令牌、状态与代次，
  过期租约或旧代次一律 ``LeaseLostError``，不写回；
- **至少一次**：唯一键 + 状态检查使内部业务效果幂等。

队列保证至少一次执行；外部供应商可能已计费但未返回（§3）。
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.attributes import flag_modified

from career_sim.clock import Clock, new_lease_token
from career_sim.domain.models import (
    AudioStaging,
    AudioStagingStatus,
    Job,
    JobState,
    Principal,
    TrainingSession,
    Turn,
)
from career_sim.enums import SessionState, TurnState
from career_sim.jobs.backoff import compute_backoff_seconds, is_exhausted
from career_sim.jobs.lease import (
    LeaseLostError,
    WritebackRejection,
    evaluate_heartbeat,
    evaluate_writeback,
)


class QueueError(RuntimeError):
    """队列用法错误（例如上一代作业仍活跃时就要求新建下一代）。"""


@dataclass(frozen=True)
class EnqueueRequest:
    """入队请求。``generation`` 缺省时按 (job_type, logical_key) 自动递增。"""

    job_type: str
    logical_key: str
    payload: dict[str, Any] = field(default_factory=dict)
    generation: int | None = None
    run_after: datetime | None = None
    max_attempts: int | None = None
    target_kind: str | None = None
    target_id: uuid.UUID | None = None


@dataclass(frozen=True)
class LeasedJob:
    job: Job
    lease_token: str


def mark_score_failed(training: TrainingSession, now: datetime) -> None:
    training.state = SessionState.SCORE_FAILED
    training.revision = int(training.revision) + 1
    training.updated_at = now
    # 同一时刻提交又失败时也应显式写入业务时钟，避免 ORM 改用数据库的 onupdate。
    flag_modified(training, "updated_at")


class JobQueue:
    """租约队列。构造时注入 session 工厂与时钟，便于测试。"""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        clock: Clock | None = None,
        backoff_base_seconds: float = 2.0,
        backoff_cap_seconds: float = 300.0,
        backoff_jitter_ratio: float = 0.25,
        jitter=None,
        default_max_attempts: int = 5,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock or Clock()
        self._backoff_base = backoff_base_seconds
        self._backoff_cap = backoff_cap_seconds
        self._backoff_jitter = backoff_jitter_ratio
        self._jitter = jitter
        self._default_max_attempts = default_max_attempts

    # ---- 入队 ---------------------------------------------------------
    def enqueue(
        self, session: Session, request: EnqueueRequest
    ) -> tuple[Job, bool]:
        """在调用方事务内入队；返回 (job, created)。

        同一 ``(job_type, logical_key)`` **已有活跃作业时直接复用**（幂等）——
        这是 docs/domain-and-api.md §3「同类型/对象最多一个活跃作业」的要求。
        早期版本每次都按 ``max(generation)+1`` 新建，第二次入队就撞上部分唯一索引
        ``uq_jobs_active_logical_key``（真实踩到过）。

        需要新建一代（用户重试 SCORE_FAILED）时用 ``enqueue_next_generation``。
        """
        active = self._find_active(session, request.job_type, request.logical_key)
        if active is not None:
            return active, False

        now = self._clock.now()
        generation = (
            request.generation
            if request.generation is not None
            else self._next_generation(session, request.job_type, request.logical_key)
        )
        values = {
            "job_type": request.job_type,
            "logical_key": request.logical_key,
            "generation": generation,
            "state": JobState.PENDING.value,
            "payload": dict(request.payload),
            "target_kind": request.target_kind,
            "target_id": request.target_id,
            "attempts": 0,
            "max_attempts": request.max_attempts or self._default_max_attempts,
            "run_after": request.run_after or now,
            "lease_token": None,
            "lease_until": None,
        }
        result = self._insert_ignore(session, values)
        job = session.execute(
            select(Job).where(
                Job.job_type == request.job_type,
                Job.logical_key == request.logical_key,
                Job.generation == generation,
            )
        ).scalar_one()
        created = bool(getattr(result, "rowcount", 1))
        return job, created

    def _find_active(self, session: Session, job_type: str, logical_key: str) -> Job | None:
        return session.execute(
            select(Job)
            .where(
                Job.job_type == job_type,
                Job.logical_key == logical_key,
                Job.state.in_((JobState.PENDING.value, JobState.LEASED.value)),
            )
            .order_by(Job.generation.desc())
            .limit(1)
        ).scalar_one_or_none()

    def enqueue_next_generation(
        self, session: Session, request: EnqueueRequest
    ) -> tuple[Job, bool]:
        """为同一 (job_type, logical_key) 新建一代作业（用户重试 SCORE_FAILED 用）。

        前置条件：上一代已终态。若仍有活跃作业，说明状态机走错了，
        直接报错，而不是靠数据库唯一索引抛出一句难懂的 IntegrityError。
        """
        active = self._find_active(session, request.job_type, request.logical_key)
        if active is not None:
            raise QueueError(
                f"作业 {request.job_type}/{request.logical_key} 第 {active.generation} 代"
                f"仍处于 {active.state}，不能新建下一代"
            )
        generation = self._next_generation(session, request.job_type, request.logical_key)
        return self.enqueue(
            session, EnqueueRequest(**{**request.__dict__, "generation": generation})
        )

    def _next_generation(self, session: Session, job_type: str, logical_key: str) -> int:
        current = session.execute(
            select(func.max(Job.generation)).where(
                Job.job_type == job_type, Job.logical_key == logical_key
            )
        ).scalar()
        return (int(current) if current is not None else 0) + 1

    def _insert_ignore(self, session: Session, values: dict[str, Any]):
        from sqlalchemy.dialects.postgresql import insert as pg_insert
        from sqlalchemy.dialects.sqlite import insert as sqlite_insert

        dialect = session.bind.dialect.name if session.bind is not None else "default"
        stmt: Any = None
        if dialect == "postgresql":
            stmt = pg_insert(Job).values(**values)
        elif dialect == "sqlite":
            stmt = sqlite_insert(Job).values(**values)
        else:  # pragma: no cover - 其他方言退化为先查后插
            existing = session.execute(
                select(Job.id).where(
                    Job.job_type == values["job_type"],
                    Job.logical_key == values["logical_key"],
                    Job.generation == values["generation"],
                )
            ).scalar_one_or_none()
            if existing is not None:
                return None
            job = Job(**values)
            session.add(job)
            session.flush()
            return job
        return session.execute(
            stmt.on_conflict_do_nothing(
                index_elements=["job_type", "logical_key", "generation"]
            )
        )

    # ---- 认领 ---------------------------------------------------------
    def claim(
        self,
        job_types: Sequence[str],
        worker_id: str,
        *,
        lease_seconds: int = 30,
        batch: int = 1,
        pair_judges: bool = False,
    ) -> list[LeasedJob]:
        """``FOR UPDATE SKIP LOCKED`` 小事务认领；提交后才执行 I/O。"""
        if batch < 1 or pair_judges:
            batch = 1
        now = self._clock.now()
        lease_until = now + timedelta(seconds=max(1, lease_seconds))
        leased: list[LeasedJob] = []
        with self._session_factory() as session:
            stmt = (
                select(Job)
                .where(
                    Job.job_type.in_(tuple(job_types)),
                    Job.state == JobState.PENDING.value,
                    Job.run_after <= now,
                )
                .order_by(Job.run_after, Job.id)
                .limit(batch)
                .with_for_update(skip_locked=True, of=Job)
            )
            jobs = list(session.execute(stmt).scalars().all())
            if pair_judges and jobs:
                # 只配对同一快照的首次独立采样。复评、过期租约回收、退避或手动
                # 重试均单独执行。复用 stmt 的到期条件和 SKIP LOCKED，不提前占用租约。
                first = jobs[0]
                snapshot_id = first.payload.get("snapshotId")
                slot = str(first.payload.get("slot") or "")
                other = {"primary": "resample", "resample": "primary"}.get(slot)
                if (
                    first.job_type == "assessment.judge_score"
                    and first.attempts == 0 and first.generation == 1
                    and snapshot_id and other
                    and first.logical_key == f"snapshot:{snapshot_id}:{slot}"
                ):
                    peer = session.scalar(stmt.where(
                        Job.job_type == first.job_type,
                        Job.logical_key == f"snapshot:{snapshot_id}:{other}",
                        Job.target_id == first.target_id,
                        Job.attempts == 0, Job.generation == 1,
                    ))
                    if (
                        peer is not None and peer.payload.get("slot") == other
                        and peer.payload.get("snapshotId") == snapshot_id
                    ):
                        jobs.append(peer)
            for job in jobs:
                token = new_lease_token()
                result = session.execute(
                    update(Job)
                    .where(Job.id == job.id, Job.state == JobState.PENDING.value)
                    .values(
                        state=JobState.LEASED.value,
                        lease_token=token,
                        lease_until=lease_until,
                        worker_id=worker_id,
                        attempts=Job.attempts + 1,
                        started_at=now,
                        updated_at=now,
                    )
                )
                if result.rowcount == 1:
                    leased.append(LeasedJob(job=job, lease_token=token))
            session.commit()
        return leased

    # ---- 续租 ---------------------------------------------------------
    def heartbeat(self, job_id: uuid.UUID, lease_token: str, *, extend_seconds: int = 30) -> bool:
        now = self._clock.now()
        with self._session_factory() as session:
            job = session.get(Job, job_id, with_for_update=True)
            decision = evaluate_heartbeat(
                job_exists=job is not None,
                state=job.state if job is not None else "",
                lease_token=job.lease_token if job is not None else None,
                expected_lease_token=lease_token,
            )
            if not decision.ok:
                session.rollback()
                return False
            session.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(
                    lease_until=now + timedelta(seconds=max(1, extend_seconds)),
                    updated_at=now,
                )
            )
            session.commit()
        return True

    def guard_in_transaction(
        self,
        session: Session,
        job_id: uuid.UUID,
        lease_token: str,
        *,
        generation: int | None = None,
    ) -> Job:
        """在业务副作用事务内锁租约，校验后保持锁直到调用方提交。"""
        job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
        self._guard_writeback(
            job, lease_token, self._clock.now(), generation=generation, job_id=job_id
        )
        assert job is not None
        return job

    # ---- 完成 / 失败 --------------------------------------------------
    def complete(
        self,
        job_id: uuid.UUID,
        lease_token: str,
        *,
        result: dict[str, Any] | None = None,
        generation: int | None = None,
    ) -> None:
        now = self._clock.now()
        with self._session_factory() as session:
            job = session.get(Job, job_id, with_for_update=True)
            self._guard_writeback(
                job, lease_token, now, generation=generation, job_id=job_id
            )
            session.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(
                    state=JobState.SUCCEEDED.value,
                    result=dict(result or {}),
                    lease_token=None,
                    lease_until=None,
                    finished_at=now,
                    updated_at=now,
                )
            )
            session.commit()

    def fail(
        self,
        job_id: uuid.UUID,
        lease_token: str,
        *,
        error_code: str,
        error_detail: str = "",
        retryable: bool = True,
        generation: int | None = None,
    ) -> None:
        """失败与业务终态同事务，包含评分耗尽及 Actor/ASR 授权拒绝。"""
        with self._session_factory() as session:
            observed = session.get(Job, job_id)
            stopped_turn = (
                observed is not None
                and observed.job_type in ("training.asr_transcribe", "training.actor_turn")
                and observed.target_kind == "training_session"
                and (
                    error_code == "consent_required"
                    or (observed.job_type == "training.actor_turn" and error_code == "provider_profile_mismatch")
                )
                and not retryable
            )
            principal = None
            training = None
            if (
                observed is not None
                and observed.target_id
                and (observed.job_type.startswith("assessment.") or stopped_turn)
            ):
                training = session.get(TrainingSession, observed.target_id)
                if training is not None:
                    principal = session.get(Principal, training.principal_id, with_for_update=True, populate_existing=True)
                    training = session.get(TrainingSession, training.id, with_for_update=True, populate_existing=True)
            job = session.get(Job, job_id, with_for_update=True, populate_existing=True)
            # 等待业务锁也可能耗尽租约；必须在取锁后读取当前时间。
            now = self._clock.now()
            self._guard_writeback(
                job, lease_token, now, generation=generation, job_id=job_id
            )
            # _guard_writeback 已保证 job 存在且租约有效
            assert job is not None
            attempts = int(job.attempts)
            exhausted = (not retryable) or is_exhausted(attempts, int(job.max_attempts))
            if exhausted:
                new_state = JobState.DEAD.value
                run_after = now
                finished_at = now
                if (
                    job.job_type.startswith("assessment.")
                    and training is not None
                    and training.deleted_at is None
                    and training.state in (SessionState.SUBMITTED, SessionState.SCORE_FAILED)
                ):
                    if training.state == SessionState.SUBMITTED:
                        mark_score_failed(training, now)
                    session.execute(
                        update(Job)
                        .where(
                            Job.id != job_id,
                            Job.target_kind == "training_session",
                            Job.target_id == training.id,
                            Job.job_type.in_(("assessment.judge_score", "assessment.report_build")),
                            Job.state.in_((JobState.PENDING.value, JobState.LEASED.value)),
                        )
                        .values(
                            state=JobState.CANCELLED.value,
                            lease_token=None,
                            lease_until=None,
                            last_error_code="score_failed",
                            finished_at=now,
                            updated_at=now,
                        )
                    )
                if (
                    stopped_turn
                    and principal is not None
                    and principal.disabled_at is None
                    and training is not None
                    and training.deleted_at is None
                    and training.state == SessionState.OPEN
                ):
                    # Principal → TrainingSession → Job → Turn；不恢复旧授权或接收旧响应。
                    try:
                        turn_id: uuid.UUID | None = uuid.UUID(str(job.payload.get("turnId", "")))
                    except ValueError:
                        turn_id = None
                    turn = (
                        session.get(Turn, turn_id, with_for_update=True, populate_existing=True)
                        if turn_id is not None else None
                    )
                    pending_state = (
                        TurnState.ASR_PENDING
                        if job.job_type == "training.asr_transcribe"
                        else TurnState.ROLE_PENDING
                    )
                    if (
                        turn is not None
                        and turn.session_id == training.id
                        and turn.state in (pending_state, TurnState.FAILED)
                    ):
                        turn.state = TurnState.FAILED
                        # 现有契约无授权类轮次错误码，不能冒充供应商/音频故障。
                        turn.failure_code = None
                        turn.failure_detail = (
                            "转写授权无效或已变更；本次转写已停止，可改用文字作答或丢弃本轮。"
                            if job.job_type == "training.asr_transcribe"
                            else "文本外发授权无效或已变更；扮演已停止，原作答已保留，请重新授权后用原作答显式重试。"
                        )
                        if error_code == "provider_profile_mismatch":
                            turn.failure_detail = "模型连接已变更或不可用，本次派发已停止。请确认模型后用原作答重试。"
                        turn.updated_at = now
                        training.revision = int(training.revision) + 1
                        training.updated_at = now
                        if job.job_type == "training.asr_transcribe":
                            staged_result = session.execute(
                                update(AudioStaging)
                                .where(
                                    AudioStaging.turn_id == turn.id,
                                    AudioStaging.status != AudioStagingStatus.PURGED.value,
                                )
                                .values(ttl_expires_at=now, updated_at=now)
                            )
                            if staged_result.rowcount and int(staged_result.rowcount) > 0:
                                self.enqueue(
                                    session,
                                    EnqueueRequest(
                                        job_type="maintenance.purge_audio",
                                        logical_key=f"turn:{turn.id}",
                                        payload={"turnId": str(turn.id)},
                                        target_kind="training_session",
                                        target_id=training.id,
                                    ),
                                )
            else:
                new_state = JobState.PENDING.value
                delay = compute_backoff_seconds(
                    attempts,
                    base_seconds=self._backoff_base,
                    cap_seconds=self._backoff_cap,
                    jitter_ratio=self._backoff_jitter,
                    jitter=self._jitter,
                )
                run_after = now + timedelta(seconds=delay)
                finished_at = None
            session.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(
                    state=new_state,
                    run_after=run_after,
                    lease_token=None,
                    lease_until=None,
                    last_error_code=error_code,
                    last_error_detail=error_detail[:300],
                    finished_at=finished_at,
                    updated_at=now,
                )
            )
            session.commit()

    def release(self, job_id: uuid.UUID, lease_token: str, *, reason: str = "released") -> bool:
        """主动交还租约（删除/吊销时用），不增加 attempts 之外的计数。"""
        now = self._clock.now()
        with self._session_factory() as session:
            job = session.get(Job, job_id, with_for_update=True)
            decision = evaluate_heartbeat(
                job_exists=job is not None,
                state=job.state if job is not None else "",
                lease_token=job.lease_token if job is not None else None,
                expected_lease_token=lease_token,
            )
            if not decision.ok:
                session.rollback()
                return False
            session.execute(
                update(Job)
                .where(Job.id == job_id)
                .values(
                    state=JobState.PENDING.value,
                    lease_token=None,
                    lease_until=None,
                    run_after=now,
                    last_error_code=reason,
                    updated_at=now,
                )
            )
            session.commit()
        return True

    # ---- 取消 / 回收 --------------------------------------------------
    def cancel(
        self,
        job_type: str,
        *,
        logical_key: str | None = None,
        generation: int | None = None,
        reason: str = "cancelled",
    ) -> int:
        """取消活跃作业并吊销租约（删除/撤回时阻止晚到结果发布）。"""
        now = self._clock.now()
        with self._session_factory() as session:
            stmt = (
                update(Job)
                .where(
                    Job.job_type == job_type,
                    Job.state.in_(
                        (JobState.PENDING.value, JobState.LEASED.value)
                    ),
                )
                .values(
                    state=JobState.CANCELLED.value,
                    lease_token=None,
                    lease_until=None,
                    last_error_code=reason,
                    finished_at=now,
                    updated_at=now,
                )
            )
            if logical_key is not None:
                stmt = stmt.where(Job.logical_key == logical_key)
            if generation is not None:
                stmt = stmt.where(Job.generation == generation)
            result = session.execute(stmt)
            session.commit()
            return int(result.rowcount or 0)

    def reap_expired_leases(self, job_types: Iterable[str] | None = None) -> int:
        """把过期租约的作业放回 pending（不立即判失败，允许再次认领）。"""
        now = self._clock.now()
        types = tuple(job_types) if job_types else None
        with self._session_factory() as session:
            stmt = update(Job).where(
                Job.state == JobState.LEASED.value,
                Job.lease_until.is_not(None),
                Job.lease_until < now,
            )
            if types:
                stmt = stmt.where(Job.job_type.in_(types))
            result = session.execute(
                stmt.values(
                    state=JobState.PENDING.value,
                    lease_token=None,
                    lease_until=None,
                    run_after=now,
                    updated_at=now,
                )
            )
            session.commit()
            return int(result.rowcount or 0)

    # ---- 查询 ---------------------------------------------------------
    def get(self, job_id: uuid.UUID) -> Job | None:
        with self._session_factory() as session:
            return session.get(Job, job_id)

    def stats(self, job_types: Iterable[str] | None = None) -> dict[str, int]:
        types = tuple(job_types) if job_types else None
        out: dict[str, int] = {}
        with self._session_factory() as session:
            for state in JobState:
                stmt = select(func.count()).select_from(Job).where(Job.state == state.value)
                if types:
                    stmt = stmt.where(Job.job_type.in_(types))
                out[state.value] = int(session.execute(stmt).scalar() or 0)
        return out

    # ---- 内部 ---------------------------------------------------------
    def _guard_writeback(
        self,
        job: Job | None,
        lease_token: str,
        now: datetime,
        *,
        generation: int | None,
        job_id: uuid.UUID,
    ) -> None:
        decision = evaluate_writeback(
            job_exists=job is not None,
            state=job.state if job is not None else "",
            lease_token=job.lease_token if job is not None else None,
            expected_lease_token=lease_token,
            lease_until=job.lease_until if job is not None else None,
            now=now,
            generation=job.generation if job is not None else None,
            expected_generation=generation,
        )
        if not decision.ok:
            raise LeaseLostError(decision.reason or WritebackRejection.WRONG_STATE, job_id=job_id)


__all__ = ["EnqueueRequest", "JobQueue", "LeasedJob", "QueueError"]
