"""Worker 进程入口（与 API 同包、不同启动命令）。

用法::

    python -m career_sim.worker          # 或 make worker

API 与 Worker 是同一个包的两种启动方式：复用代码与数据库 schema，只是消费的
东西不同（HTTP 请求 vs 租约队列）。桌面端由 ``desktop.supervisor`` 分别以子进程
拉起（见 docs/delivery-and-study.md §2）。
"""

from __future__ import annotations

import contextlib
import os
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

from career_sim.audio import load_audio
from career_sim.clock import Clock
from career_sim.config import Settings
from career_sim.db import make_engine, make_session_factory
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import JobContext, JobResult, Worker
from career_sim.logging_setup import configure_logging, get_logger
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderResolver
from career_sim.usecases.privacy import purge_expired_practice_notes
from career_sim.worker.handlers import build_default_handlers


class _MaintenanceWorker(Worker):
    """主循环启动及之后每小时清一次，未登录的账号也有到期清理。"""

    def __init__(self, *args, session_factory, **kwargs):
        super().__init__(*args, **kwargs)
        self._session_factory = session_factory
        self._next_cleanup: datetime | None = None

    def reap(self) -> int:
        count = super().reap()
        now = self.clock.now()
        if self._next_cleanup is None or now >= self._next_cleanup:
            with self._session_factory.begin() as session:
                purge_expired_practice_notes(session, now=now)
            self._next_cleanup = now + timedelta(hours=1)
        return count


def build_worker(settings: Settings, *, clock: Clock | None = None) -> Worker:
    """装配一个可运行的 Worker（测试可直接复用）。"""
    clock = clock or Clock()
    engine = make_engine(settings.database_url)
    factory = make_session_factory(engine)
    queue = JobQueue(
        factory,
        clock=clock,
        backoff_base_seconds=settings.job_backoff_base_seconds,
        backoff_cap_seconds=settings.job_backoff_cap_seconds,
        backoff_jitter_ratio=settings.job_backoff_jitter_ratio,
        default_max_attempts=settings.job_default_max_attempts,
    )
    providers = build_providers(settings)
    resolver = ProviderResolver(
        settings,
        audio_loader=lambda key: load_audio(settings, key),
    )
    handlers = build_default_handlers(
        factory,
        providers,
        resolver=resolver,
        clock=clock,
        include_demo=settings.allow_demo_jobs,
        settings=settings,
    )
    return _MaintenanceWorker(
        settings, queue=queue, handlers=handlers, clock=clock, session_factory=factory,
    )


def split_voice_worker(worker: Worker) -> Worker:
    """独立认领转写，模型准备和推理不会挡住其他队列。"""
    kind = "training.asr_transcribe"
    handler = worker.handlers.pop(kind)
    return Worker(
        worker.settings, queue=worker.queue, handlers={kind: handler},
        clock=worker.clock, stop_event=worker.stop_event, worker_id=f"{worker.worker_id}-asr",
    )


class _DesktopAssessmentWorker(Worker):
    """只并发同一快照的两个首次采样。每个作业独立续租、写回和退避。"""

    _rate_limited = False

    def run_once(self, *, batch: int | None = None) -> int:
        if not self.settings.allow_parallel_judges or self._rate_limited:
            # 串行时只认领一个，防止慢评审耗尽排在后面的作业租约。
            return super().run_once(batch=1)
        jobs = self.queue.claim(
            self.job_types, self.worker_id,
            lease_seconds=self.settings.worker_lease_seconds, pair_judges=True,
        )
        if len(jobs) == 2:
            with ThreadPoolExecutor(max_workers=2, thread_name_prefix="judge") as pool:
                list(pool.map(self._execute, jobs))
        elif jobs:
            self._execute(jobs[0])
        return len(jobs)

    def _safe_fail(self, ctx: JobContext, result: JobResult) -> None:
        if result.error_detail == "rate_limited" or result.error_code == "quota_exceeded":
            # 本次进程剩余评审均串行。重启后，数据库中的 attempts 仍阻止并发重试。
            self._rate_limited = True
        super()._safe_fail(ctx, result)


def split_assessment_worker(worker: Worker) -> Worker:
    """把评审与报告从桌面对话循环移出，共用队列但互不认领对方的作业。"""
    kinds = ("assessment.judge_score", "assessment.report_build")
    return _DesktopAssessmentWorker(
        worker.settings, queue=worker.queue,
        handlers={kind: worker.handlers.pop(kind) for kind in kinds},
        clock=worker.clock, stop_event=worker.stop_event, worker_id=f"{worker.worker_id}-judge",
    )


def main(argv: list[str] | None = None) -> int:
    settings = Settings.from_env()
    configure_logging(settings.log_level, json_logs=settings.log_json)
    logger = get_logger("career_sim.worker")

    stop = threading.Event()

    def _handle(signum, _frame):  # noqa: ANN001 - 信号处理器签名固定
        logger.info("收到信号 %s，准备停止", signum)
        stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        # 非主线程里注册信号处理器会抛 ValueError；忽略即可。
        with contextlib.suppress(ValueError, OSError):
            signal.signal(sig, _handle)

    worker = build_worker(settings)
    worker.stop_event = stop
    if os.environ.get("CAREER_SIM_INSTANCE"):
        voice = split_voice_worker(worker)
        assessment = split_assessment_worker(worker)
        threading.Thread(target=voice.run_forever, name="desktop-asr", daemon=True).start()
        threading.Thread(target=assessment.run_forever, name="desktop-judge", daemon=True).start()
    try:
        worker.run_forever()
    except KeyboardInterrupt:  # pragma: no cover
        stop.set()
    logger.info(
        "worker 退出：processed=%s succeeded=%s failed=%s skipped=%s",
        worker.processed,
        worker.succeeded,
        worker.failed,
        worker.skipped,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
