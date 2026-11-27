"""作业退避与抖动（纯函数，可单测）。

docs/domain-and-api.md §3：异常回收带**退避、抖动和最大次数**。
``exponential_jitter``：``base * 2^(attempt-1)`` 封顶后乘以 ``1 + jitter_ratio * jitter``，
``jitter`` 取值 ``[-1, 1)``；结果不小于 0。抖动函数可注入，测试用确定性实现。
"""

from __future__ import annotations

from collections.abc import Callable

JitterFn = Callable[[], float]


def compute_backoff_seconds(
    attempts: int,
    *,
    base_seconds: float = 2.0,
    cap_seconds: float = 300.0,
    jitter_ratio: float = 0.25,
    jitter: JitterFn | None = None,
) -> float:
    """第 ``attempts`` 次失败后的等待秒数。"""
    if attempts < 1:
        attempts = 1
    raw = base_seconds * (2 ** (attempts - 1))
    capped = min(raw, max(base_seconds, cap_seconds))
    factor = 1.0 + jitter_ratio * (jitter() if jitter is not None else 0.0)
    return max(0.0, capped * factor)


def compute_backoff_schedule(
    max_attempts: int,
    *,
    base_seconds: float = 2.0,
    cap_seconds: float = 300.0,
    jitter_ratio: float = 0.25,
    jitter: JitterFn | None = None,
) -> list[float]:
    """完整退避计划（第 1..max_attempts 次失败后各等多久）。"""
    return [
        compute_backoff_seconds(
            attempt,
            base_seconds=base_seconds,
            cap_seconds=cap_seconds,
            jitter_ratio=jitter_ratio,
            jitter=jitter,
        )
        for attempt in range(1, max_1(max_attempts) + 1)
    ]


def max_1(value: int) -> int:
    return value if value >= 1 else 1


def is_exhausted(attempts: int, max_attempts: int) -> bool:
    """技术重试是否已耗尽（达到最大次数）。"""
    return attempts >= max(1, max_attempts)


def backoff_is_capped(
    attempts: int, *, base_seconds: float = 2.0, cap_seconds: float = 300.0
) -> bool:
    raw = base_seconds * (2 ** (max(1, attempts) - 1))
    return raw >= cap_seconds


__all__ = [
    "backoff_is_capped",
    "compute_backoff_schedule",
    "compute_backoff_seconds",
    "is_exhausted",
]
