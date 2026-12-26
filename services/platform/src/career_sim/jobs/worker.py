"""Worker 主循环。

职责（docs/architecture.md §4「Worker 与供应商适配器」）：执行扮演、语音转写、
评分和清除任务；控制延迟、重试、预算与输出校验。无通用工具权限，
通过供应商适配器使用限定出站目的地。

循环：认领 → 起续租看门狗 → 执行处理器 → 短事务核验租约后写回结果 → 回收过期租约。
长操作定期续租，执行时间有上限，不长期持锁（docs/domain-and-api.md §3）。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from career_sim.clock import Clock
from career_sim.config import Settings
from career_sim.domain.models import Job
from career_sim.jobs.lease import LeaseLostError, WritebackRejection
from career_sim.jobs.queue import JobQueue, LeasedJob
from career_sim.providers.base import ProviderError

JobHandler = Callable[["JobContext"], "JobResult"]


@dataclass
class JobResult:
    """处理器结果。``ok=False`` 时按 ``retryable`` 决定退避重试还是终态。"""

    ok: bool = True
    result: dict | None = None
    error_code: str = "internal_error"
    error_detail: str = ""
    retryable: bool = True

    @classmethod
    def success(cls, result: dict | None = None) -> JobResult:
        return cls(ok=True, result=result or {})

    @classmethod
    def failure(
        cls,
        error_code: str,
        error_detail: str = "",
        *,
        retryable: bool = True,
    ) -> JobResult:
        return cls(
            ok=False,
            error_code=error_code,
            error_detail=error_detail,
            retryable=retryable,
        )


@dataclass
class JobContext:
    """一次作业执行的上下文。"""

    job: Job
    lease_token: str
    queue: JobQueue
    logger: logging.Logger = field(default_factory=lambda: logging.getLogger("career_sim.worker"))
    heartbeat_count: int = 0

    @property
    def job_id(self):
        return self.job.id

    @property
    def job_type(self) -> str:
        return self.job.job_type

    def heartbeat(self, *, extend_seconds: int = 30) -> bool:
        ok = self.queue.heartbeat(self.job.id, self.lease_token, extend_seconds=extend_seconds)
        if ok:
            self.heartbeat_count += 1
        return ok

    def ensure_lease(self) -> None:
        """长操作中调用；租约已失效时立即中止，避免写回旧结果。"""
        job = self.queue.get(self.job.id)
        if job is None or job.state != "leased" or job.lease_token != self.lease_token:
            raise LeaseLostError(WritebackRejection.WRONG_STATE, job_id=self.job.id)


class _LeaseWatchdog:
    """长操作续租看门狗：按间隔续租，租约丢失则置位。"""

    def __init__(self, ctx: JobContext, *, interval_seconds: float, logger: logging.Logger) -> None:
        self._ctx = ctx
        self._interval = max(0.05, float(interval_seconds))
        self._logger = logger
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.lease_lost = False

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="lease-watchdog", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                if not self._ctx.heartbeat():
                    self.lease_lost = True
                    self._logger.warning(
                        "作业 %s 续租失败：租约已失效，结果将不被写回", self._ctx.job_id
                    )
                    return
            except Exception as exc:  # noqa: BLE001 - 看门狗不能拖死主流程
                self._logger.warning("作业 %s 续租异常: %s", self._ctx.job_id, exc)

    def stop(self) -> int:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(2.0, self._interval * 2))
        return self._ctx.heartbeat_count


class Worker:
    """出队执行器。桌面端由 supervisor 以子进程方式启动，与 API 同包不同命令。"""

    def __init__(
        self,
        settings: Settings,
        *,
        queue: JobQueue,
        handlers: Mapping[str, JobHandler] | None = None,
        clock: Clock | None = None,
        stop_event: threading.Event | None = None,
        sleeper: Callable[[float], None] | None = None,
        logger: logging.Logger | None = None,
        worker_id: str | None = None,
        job_types: tuple[str, ...] | None = None,
    ) -> None:
        self.settings = settings
        self.queue = queue
        self.clock = clock or Clock()
        self.stop_event = stop_event or threading.Event()
        self.sleeper = sleeper or self.clock.sleep
        self.logger = logger or logging.getLogger("career_sim.worker")
        self.worker_id = worker_id or f"worker-{id(self):x}"
        self.handlers: dict[str, JobHandler] = dict(handlers or {})
        self._job_types = tuple(job_types) if job_types else None
        self.processed = 0
        self.succeeded = 0
        self.failed = 0
        self.skipped = 0

    # ---- 注册 ---------------------------------------------------------
    def register(self, job_type: str, handler: JobHandler) -> None:
        self.handlers[job_type] = handler

    def register_all(self, handlers: Mapping[str, JobHandler]) -> None:
        self.handlers.update(handlers)

    @property
    def job_types(self) -> tuple[str, ...]:
        """认领的作业类型。

        显式 ``job_types`` > 已注册处理器 > ``settings.worker_types``。
        认领到没有处理器的类型会记为 ``handler_not_found`` 并终态失败（可见，不静默）。
        """
        if self._job_types:
            return self._job_types
        return tuple(self.handlers) or tuple(self.settings.worker_types)

    # ---- 主循环 -------------------------------------------------------
    def run_forever(self) -> None:
        self.logger.info(
            "worker %s 启动：types=%s lease=%ss heartbeat=%ss max_runtime=%ss",
            self.worker_id,
            ",".join(self.job_types),
            self.settings.worker_lease_seconds,
            self.settings.worker_heartbeat_seconds,
            self.settings.worker_max_runtime_seconds,
        )
        while not self.stop_event.is_set():
            try:
                handled = self.run_once()
                self.reap()
            except Exception as exc:  # noqa: BLE001 - 循环不能因单次异常退出
                self.logger.exception("worker 循环异常: %s", exc)
                handled = 0
            if handled == 0:
                self.sleeper(self.settings.worker_poll_interval_seconds)
        self.logger.info("worker %s 已停止", self.worker_id)

    def run_once(self, *, batch: int | None = None) -> int:
        leased = self.queue.claim(
            self.job_types,
            self.worker_id,
            lease_seconds=self.settings.worker_lease_seconds,
            batch=batch or self.settings.worker_batch,
        )
        for item in leased:
            self._execute(item)
        return len(leased)

    def reap(self) -> int:
        return self.queue.reap_expired_leases(self.job_types)

    # ---- 单作业 -------------------------------------------------------
    def _execute(self, item: LeasedJob) -> None:
        job = item.job
        ctx = JobContext(
            job=job, lease_token=item.lease_token, queue=self.queue, logger=self.logger
        )
        handler = self.handlers.get(job.job_type)
        if handler is None:
            self.logger.error("作业 %s 类型 %s 没有注册处理器", job.id, job.job_type)
            self._safe_fail(ctx, JobResult.failure("handler_not_found", retryable=False))
            self.skipped += 1
            return

        watchdog = _LeaseWatchdog(
            ctx,
            interval_seconds=self.settings.worker_heartbeat_seconds,
            logger=self.logger,
        )
        watchdog.start()
        try:
            result = handler(ctx)
        except ProviderError as exc:
            result = JobResult.failure(
                exc.kind.value,
                exc.detail or str(exc),
                retryable=exc.retryable,
            )
        except LeaseLostError as exc:
            if (
                exc.reason == WritebackRejection.CONSENT_REJECTED
                and job.job_type in (
                    "assessment.judge_score", "training.asr_transcribe", "training.actor_turn"
                )
            ):
                # 授权拒绝不是技术重试；租约有效时收口失败，等用户显式恢复。
                result = JobResult.failure("consent_required", retryable=False)
            else:
                self.logger.warning("作业 %s 执行中租约失效，放弃写回", job.id)
                self.skipped += 1
                return
        except Exception as exc:  # noqa: BLE001 - 未预期异常按技术失败重试
            self.logger.exception("作业 %s 处理器异常", job.id)
            result = JobResult.failure("internal_error", f"{type(exc).__name__}: {exc}")
        finally:
            watchdog.stop()

        self.processed += 1
        if result.ok:
            self._safe_complete(ctx, result)
            self.succeeded += 1
        else:
            self._safe_fail(ctx, result)
            self.failed += 1

    def _safe_complete(self, ctx: JobContext, result: JobResult) -> None:
        try:
            self.queue.complete(ctx.job.id, ctx.lease_token, result=result.result or {})
        except LeaseLostError as exc:
            self.logger.warning("作业 %s 完成写回被拒绝: %s", ctx.job.id, exc)
            self.skipped += 1

    def _safe_fail(self, ctx: JobContext, result: JobResult) -> None:
        try:
            self.queue.fail(
                ctx.job.id,
                ctx.lease_token,
                error_code=result.error_code,
                error_detail=result.error_detail,
                retryable=result.retryable,
            )
        except LeaseLostError as exc:
            self.logger.warning("作业 %s 失败写回被拒绝: %s", ctx.job.id, exc)
            self.skipped += 1


__all__ = ["JobContext", "JobHandler", "JobResult", "Worker"]
