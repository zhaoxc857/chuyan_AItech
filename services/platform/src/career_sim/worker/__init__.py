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

from career_sim.audio import load_audio
from career_sim.clock import Clock
from career_sim.config import Settings
from career_sim.db import make_engine, make_session_factory
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import Worker
from career_sim.logging_setup import configure_logging, get_logger
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderResolver
from career_sim.worker.handlers import build_default_handlers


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
    return Worker(settings, queue=queue, handlers=handlers, clock=clock)


def split_voice_worker(worker: Worker) -> Worker:
    """独立认领转写，模型准备和推理不会挡住其他队列。"""
    kind = "training.asr_transcribe"
    handler = worker.handlers.pop(kind)
    return Worker(
        worker.settings, queue=worker.queue, handlers={kind: handler},
        clock=worker.clock, stop_event=worker.stop_event, worker_id=f"{worker.worker_id}-asr",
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
    if os.environ.get("CAREER_SIM_INSTANCE") and "training.asr_transcribe" in worker.handlers:
        voice = split_voice_worker(worker)
        threading.Thread(target=voice.run_forever, name="desktop-asr", daemon=True).start()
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
