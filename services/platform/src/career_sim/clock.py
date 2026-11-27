"""时间与随机源的可注入抽象。

队列退避抖动、租约时长等需要可测试性：测试注入固定时钟与确定性抖动函数，
避免偶发失败（docs/domain-and-api.md §3「异常回收带退避、抖动和最大次数」）。
"""

from __future__ import annotations

import random
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime


def utcnow() -> datetime:
    """当前 UTC 时间（aware）。"""
    return datetime.now(UTC)


class Clock:
    """可注入时钟。"""

    def now(self) -> datetime:
        return utcnow()

    def sleep(self, seconds: float) -> None:  # pragma: no cover - 仅真实进程使用
        if seconds > 0:
            time.sleep(seconds)


class FixedClock(Clock):
    """测试用手动推进的时钟。"""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: float) -> datetime:
        from datetime import timedelta

        self._now = self._now + timedelta(seconds=seconds)
        return self._now


def default_jitter() -> float:
    """默认抖动：[-1, 1) 均匀分布。"""
    return random.uniform(-1.0, 1.0)


def deterministic_jitter(seed: int) -> Callable[[], float]:
    """返回以固定种子初始化的抖动函数（测试用）。"""
    rng = random.Random(seed)

    def _jitter() -> float:
        return rng.uniform(-1.0, 1.0)

    return _jitter


def new_request_id() -> str:
    """请求 ID：不含对话、录音或凭证（docs/delivery-and-study.md §2）。"""
    return uuid.uuid4().hex


def new_lease_token() -> str:
    """随机租约令牌；写回前必须核验（docs/domain-and-api.md §3）。"""
    return uuid.uuid4().hex


__all__ = [
    "Clock",
    "FixedClock",
    "default_jitter",
    "deterministic_jitter",
    "new_lease_token",
    "new_request_id",
    "utcnow",
]
