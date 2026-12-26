"""租约与写回判定（纯函数）。

docs/domain-and-api.md §3：Worker 完成时在短事务核验**租约令牌、目标状态与快照**；
租约过期、对象已删除或**旧代次**的结果不得写回。
本模块把这些判定抽成纯函数，便于无数据库单测；``career_sim.jobs.queue`` 在
短事务内调用它们后再落库。
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from career_sim.domain.models import JobState


class WritebackRejection(str, enum.Enum):
    LEASE_EXPIRED = "lease_expired"
    LEASE_MISMATCH = "lease_mismatch"
    WRONG_STATE = "wrong_state"
    CONSENT_REJECTED = "consent_rejected"
    STALE_GENERATION = "stale_generation"
    JOB_MISSING = "job_missing"


@dataclass(frozen=True)
class WritebackDecision:
    ok: bool
    reason: WritebackRejection | None = None

    @property
    def detail(self) -> str:
        return self.reason.value if self.reason else ""


def _as_utc(value: datetime | None) -> datetime | None:
    """统一为 aware UTC；SQLite 测试库会返回 naive 时间。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def evaluate_writeback(
    *,
    job_exists: bool,
    state: str,
    lease_token: str | None,
    expected_lease_token: str | None,
    lease_until: datetime | None,
    now: datetime,
    generation: int | None = None,
    expected_generation: int | None = None,
    lease_grace_seconds: float = 0.0,
) -> WritebackDecision:
    """判断一次结果写回是否被允许。"""
    if not job_exists:
        return WritebackDecision(False, WritebackRejection.JOB_MISSING)
    if state != JobState.LEASED.value:
        return WritebackDecision(False, WritebackRejection.WRONG_STATE)
    if lease_token is None or expected_lease_token is None or lease_token != expected_lease_token:
        return WritebackDecision(False, WritebackRejection.LEASE_MISMATCH)
    if expected_generation is not None and generation is not None and generation != expected_generation:
        return WritebackDecision(False, WritebackRejection.STALE_GENERATION)
    deadline = _as_utc(lease_until)
    if deadline is None:
        return WritebackDecision(False, WritebackRejection.LEASE_EXPIRED)
    current = _as_utc(now)
    if current is None:
        return WritebackDecision(True)
    if current > deadline + timedelta(seconds=lease_grace_seconds):
        return WritebackDecision(False, WritebackRejection.LEASE_EXPIRED)
    return WritebackDecision(True)


def evaluate_heartbeat(
    *,
    job_exists: bool,
    state: str,
    lease_token: str | None,
    expected_lease_token: str | None,
) -> WritebackDecision:
    """续租判定：必须仍是本令牌持有的 leased 作业。"""
    if not job_exists:
        return WritebackDecision(False, WritebackRejection.JOB_MISSING)
    if state != JobState.LEASED.value:
        return WritebackDecision(False, WritebackRejection.WRONG_STATE)
    if lease_token is None or expected_lease_token is None or lease_token != expected_lease_token:
        return WritebackDecision(False, WritebackRejection.LEASE_MISMATCH)
    return WritebackDecision(True)


class LeaseLostError(RuntimeError):
    """租约失效：结果不得写回（过期租约或旧代次）。"""

    def __init__(self, reason: WritebackRejection, job_id=None) -> None:
        super().__init__(f"租约失效({reason.value})，结果不得写回")
        self.reason = reason
        self.job_id = job_id


__all__ = [
    "LeaseLostError",
    "WritebackDecision",
    "WritebackRejection",
    "evaluate_heartbeat",
    "evaluate_writeback",
]
