"""Worker 主循环（不需要数据库的部分）。

覆盖：认领后执行、未注册类型跳过、异常按技术失败重试、续租看门狗、
优雅停止。队列逻辑本身用 SQLite 内存库验证（FOR UPDATE SKIP LOCKED 的
并发行为在 test_job_queue.py 用真实 PostgreSQL 覆盖）。
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import UTC, datetime

import pytest

from career_sim.clock import FixedClock
from career_sim.config import Settings
from career_sim.domain.models import Job, JobState
from career_sim.jobs.queue import EnqueueRequest, JobQueue
from career_sim.jobs.worker import JobContext, JobResult, Worker, _LeaseWatchdog

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


@pytest.fixture()
def settings() -> Settings:
    return Settings.from_env(
        {
            "PLATFORM_WORKER_POLL_INTERVAL_SECONDS": "0.01",
            "PLATFORM_WORKER_HEARTBEAT_SECONDS": "0.5",
            "PLATFORM_WORKER_LEASE_SECONDS": "30",
            "PLATFORM_ALLOW_DEMO_JOBS": "true",
        }
    )


def test_slow_asr_cannot_block_desktop_text_or_scoring(settings, sqlite_session_factory):
    from career_sim.worker import split_voice_worker

    handlers = {key: _RecordingHandler() for key in (
        "training.asr_transcribe", "training.actor_turn", "assessment.judge_score"
    )}
    worker = Worker(settings, queue=_queue(sqlite_session_factory), handlers=handlers)
    voice = split_voice_worker(worker)
    assert voice.job_types == ("training.asr_transcribe",)
    assert set(worker.job_types) == {"training.actor_turn", "assessment.judge_score"}
    assert voice.worker_id != worker.worker_id
    assert voice.stop_event is worker.stop_event


class _RecordingHandler:
    def __init__(self, result: JobResult | None = None, exc: Exception | None = None) -> None:
        self.result = result or JobResult.success({"ok": True})
        self.exc = exc
        self.calls: list[JobContext] = []

    def __call__(self, ctx: JobContext) -> JobResult:
        self.calls.append(ctx)
        if self.exc is not None:
            raise self.exc
        return self.result


def _queue(session_factory, *, now: datetime = NOW) -> JobQueue:
    return JobQueue(session_factory, clock=FixedClock(now))


def _enqueue(queue: JobQueue, job_type: str, logical_key: str, payload: dict | None = None) -> None:
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest(job_type, logical_key, payload=payload or {}))
        session.commit()


def test_worker_processes_leased_job(sqlite_session_factory, settings):
    queue = _queue(sqlite_session_factory)
    _enqueue(queue, "demo.echo", "k1", {"a": 1})
    handler = _RecordingHandler()
    worker = Worker(settings, queue=queue, handlers={"demo.echo": handler})

    assert worker.run_once() == 1
    assert len(handler.calls) == 1
    assert worker.succeeded == 1

    job = queue.get(handler.calls[0].job.id)
    assert job.state == JobState.SUCCEEDED.value
    assert job.result == {"ok": True}


def test_worker_skips_unregistered_job_type(sqlite_session_factory, settings):
    from sqlalchemy import select as sa_select

    from career_sim.domain.models import Job

    queue = _queue(sqlite_session_factory)
    _enqueue(queue, "unknown.type", "k1")
    worker = Worker(
        settings,
        queue=queue,
        handlers={"demo.echo": _RecordingHandler()},
        job_types=("unknown.type",),
    )
    assert worker.run_once() == 1
    assert worker.skipped == 1
    assert worker.succeeded == 0
    with queue._session_factory() as session:
        row = session.execute(sa_select(Job)).scalars().one()
    assert row.state == JobState.DEAD.value
    assert row.last_error_code == "handler_not_found"


def test_worker_retries_on_handler_exception(sqlite_session_factory, settings):
    queue = _queue(sqlite_session_factory)
    _enqueue(queue, "demo.echo", "k-boom")
    handler = _RecordingHandler(exc=RuntimeError("boom"))
    worker = Worker(settings, queue=queue, handlers={"demo.echo": handler})
    worker.run_once()
    job = queue.get(handler.calls[0].job.id)
    assert job.state == JobState.PENDING.value
    assert job.last_error_code == "internal_error"
    assert job.attempts == 1
    assert worker.failed == 1


def test_worker_marks_dead_on_non_retryable_result(sqlite_session_factory, settings):
    queue = _queue(sqlite_session_factory)
    _enqueue(queue, "demo.echo", "k-perm")
    handler = _RecordingHandler(JobResult.failure("invalid_output", retryable=False))
    worker = Worker(settings, queue=queue, handlers={"demo.echo": handler})
    worker.run_once()
    job = queue.get(handler.calls[0].job.id)
    assert job.state == JobState.DEAD.value


def test_worker_provider_error_maps_to_retryable_failure(sqlite_session_factory, settings):
    from career_sim.providers.base import ProviderTimeout

    queue = _queue(sqlite_session_factory)
    _enqueue(queue, "demo.echo", "k-timeout")
    handler = _RecordingHandler(exc=ProviderTimeout("mock 超时"))
    worker = Worker(settings, queue=queue, handlers={"demo.echo": handler})
    worker.run_once()
    job = queue.get(handler.calls[0].job.id)
    assert job.state == JobState.PENDING.value
    assert job.last_error_code == "timeout"


def test_worker_does_not_write_back_lost_lease(sqlite_session_factory, settings):
    clock = FixedClock(NOW)
    queue = JobQueue(sqlite_session_factory, clock=clock)
    _enqueue(queue, "demo.echo", "k-lost")
    leased = queue.claim(["demo.echo"], "other-worker", lease_seconds=30)

    clock.advance(31)  # 租约过期并被回收
    assert queue.reap_expired_leases(["demo.echo"]) == 1

    worker = Worker(settings, queue=queue, handlers={"demo.echo": _RecordingHandler()})
    ctx = JobContext(job=leased[0].job, lease_token=leased[0].lease_token, queue=queue)
    worker._safe_complete(ctx, JobResult.success({"late": True}))

    job = queue.get(leased[0].job.id)
    assert job.result is None  # 过期租约的结果不得写回
    assert job.state == JobState.PENDING.value
    assert worker.skipped == 1


def test_worker_stops_on_stop_event(sqlite_session_factory, settings):
    queue = _queue(sqlite_session_factory)
    stop = threading.Event()
    worker = Worker(settings, queue=queue, handlers={}, stop_event=stop)
    thread = threading.Thread(target=worker.run_forever, daemon=True)
    thread.start()
    time.sleep(0.05)
    stop.set()
    thread.join(timeout=2)
    assert not thread.is_alive()


def test_worker_registers_handlers(sqlite_session_factory, settings):
    queue = _queue(sqlite_session_factory)
    worker = Worker(settings, queue=queue)
    assert worker.job_types == tuple(settings.worker_types)
    worker.register("demo.echo", _RecordingHandler())
    assert "demo.echo" in worker.handlers


def test_lease_watchdog_renews_long_running_job(sqlite_session_factory, settings):
    renewals = {"count": 0}

    class _FakeQueue:
        def heartbeat(self, job_id, token, *, extend_seconds=30):  # noqa: ANN002
            renewals["count"] += 1
            return True

    job = Job(job_type="demo.echo", logical_key="k", generation=1)
    ctx = JobContext(job=job, lease_token="token", queue=_FakeQueue())  # type: ignore[arg-type]
    watchdog = _LeaseWatchdog(ctx, interval_seconds=0.1, logger=logging.getLogger("test"))
    watchdog.start()
    time.sleep(0.45)
    count = watchdog.stop()
    assert count >= 1
    assert renewals["count"] >= 1
    assert not watchdog.lease_lost


def test_lease_watchdog_detects_lost_lease(sqlite_session_factory, settings):
    class _FakeQueue:
        def heartbeat(self, job_id, token, *, extend_seconds=30):  # noqa: ANN002
            return False

    job = Job(job_type="demo.echo", logical_key="k", generation=1)
    ctx = JobContext(job=job, lease_token="token", queue=_FakeQueue())  # type: ignore[arg-type]
    watchdog = _LeaseWatchdog(ctx, interval_seconds=0.1, logger=logging.getLogger("test"))
    watchdog.start()
    time.sleep(0.3)
    watchdog.stop()
    assert watchdog.lease_lost is True


def test_job_result_factories():
    ok = JobResult.success({"a": 1})
    assert ok.ok and ok.result == {"a": 1}
    failed = JobResult.failure("timeout", "超时", retryable=False)
    assert not failed.ok
    assert failed.error_code == "timeout"
    assert failed.retryable is False


def test_job_context_heartbeat_counts(sqlite_session_factory, settings):
    clock = FixedClock(NOW)
    queue = JobQueue(sqlite_session_factory, clock=clock)
    _enqueue(queue, "demo.echo", "k-ctx")
    leased = queue.claim(["demo.echo"], "w", lease_seconds=30)
    ctx = JobContext(job=leased[0].job, lease_token=leased[0].lease_token, queue=queue)
    assert ctx.heartbeat() is True
    assert ctx.heartbeat_count == 1
    assert ctx.heartbeat(extend_seconds=60) is True
    assert ctx.heartbeat_count == 2

    other = JobContext(job=leased[0].job, lease_token="wrong-token", queue=queue)
    assert other.heartbeat() is False
    assert other.heartbeat_count == 0
