"""故障注入：让离线 mock 适配器可复现地超时、抛异常或越权输出。

用途（docs/ai-and-scoring.md §3.3「故障降级」与 §3.2 的拒收路径）：
在真实供应商不可用时，用同一套注入点验证降级、拒收与租约重试，
不需要网络或额度。

支持的故障类型见 ``FaultSpec.KIND_*``；``FaultInjector.next_fault()`` 按
FIFO 弹出（每个 ``times`` 计数内重复触发），弹空后返回 ``None``。
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

# 扮演侧
TIMEOUT = "timeout"
EXCEPTION = "exception"
UNAVAILABLE = "unavailable"
INVALID_OUTPUT = "invalid_output"
LEAK = "leak"

# 评审侧（对应 contracts/enums.json 的 JudgeRejectionReason）
UNKNOWN_CRITERION = "unknown_criterion"
INVALID_LEVEL = "invalid_level"
MISSING_EVIDENCE = "missing_evidence"
EVIDENCE_NOT_IN_SNAPSHOT = "evidence_not_in_snapshot"
#: 短引在所引句段内出现 **0 次**（错引）。与 QUOTE_NOT_UNIQUE（≥2 次）分开，
#: 便于监测「引文根本不存在」与「引文无法唯一匹配」两类不同缺陷
#: （contracts/enums.json v1.1.0）。
QUOTE_NOT_IN_SEGMENT = "quote_not_in_segment"
#: 短引在所引句段内出现 **≥2 次**，无法唯一匹配。
QUOTE_NOT_UNIQUE = "quote_not_unique"
ROLE_UTTERANCE_QUOTED = "role_utterance_quoted"
SCHEMA_INVALID = "schema_invalid"
OUTPUT_UNPARSABLE = "output_unparsable"

# ASR 侧
ASR_TIMEOUT = "asr_timeout"
ASR_UNRECOGNIZED = "asr_unrecognized"

ALL_KINDS: frozenset[str] = frozenset(
    {
        TIMEOUT,
        EXCEPTION,
        UNAVAILABLE,
        INVALID_OUTPUT,
        LEAK,
        UNKNOWN_CRITERION,
        INVALID_LEVEL,
        MISSING_EVIDENCE,
        EVIDENCE_NOT_IN_SNAPSHOT,
        QUOTE_NOT_IN_SEGMENT,
        QUOTE_NOT_UNIQUE,
        ROLE_UTTERANCE_QUOTED,
        SCHEMA_INVALID,
        OUTPUT_UNPARSABLE,
        ASR_TIMEOUT,
        ASR_UNRECOGNIZED,
    }
)


@dataclass(frozen=True)
class FaultSpec:
    """一次（或连续 ``times`` 次）故障。"""

    kind: str
    times: int = 1
    detail: str = ""

    def __post_init__(self) -> None:
        if self.kind not in ALL_KINDS:
            raise ValueError(f"未知故障类型: {self.kind}")
        if self.times < 1:
            raise ValueError("times 必须 >= 1")


def spec(kind: str, *, times: int = 1, detail: str = "") -> FaultSpec:
    return FaultSpec(kind=kind, times=times, detail=detail)


@dataclass
class FaultInjector:
    """FIFO 故障队列；记录已触发次数便于断言。"""

    specs: deque[tuple[FaultSpec, int]] = field(default_factory=deque)
    fired: list[str] = field(default_factory=list)

    def __init__(self, specs: Iterable[FaultSpec | str] | None = None) -> None:
        self.specs = deque()
        self.fired = []
        for item in parse_faults(specs):
            self.specs.append((item, item.times))

    def push(self, item: FaultSpec | str) -> None:
        for parsed in parse_faults([item]):
            self.specs.append((parsed, parsed.times))

    def next_fault(self) -> FaultSpec | None:
        while self.specs:
            fault, remaining = self.specs[0]
            if remaining <= 0:
                self.specs.popleft()
                continue
            self.specs[0] = (fault, remaining - 1)
            self.fired.append(fault.kind)
            return fault
        return None

    @property
    def remaining(self) -> int:
        return sum(max(0, count) for _fault, count in self.specs)

    def as_dict(self) -> dict[str, Any]:
        return {"fired": list(self.fired), "remaining": self.remaining}


def parse_faults(values: Iterable[FaultSpec | str] | None) -> list[FaultSpec]:
    """解析 ``kind`` 或 ``kind:times`` 形式的故障声明（CLI / 环境变量用）。"""
    result: list[FaultSpec] = []
    for value in values or ():
        if isinstance(value, FaultSpec):
            result.append(value)
            continue
        text = str(value).strip()
        if not text:
            continue
        kind, _, times = text.partition(":")
        result.append(spec(kind.strip(), times=int(times) if times.strip() else 1))
    return result


__all__ = [
    "ALL_KINDS",
    "ASR_TIMEOUT",
    "ASR_UNRECOGNIZED",
    "EVIDENCE_NOT_IN_SNAPSHOT",
    "EXCEPTION",
    "FaultInjector",
    "FaultSpec",
    "INVALID_LEVEL",
    "INVALID_OUTPUT",
    "LEAK",
    "MISSING_EVIDENCE",
    "OUTPUT_UNPARSABLE",
    "QUOTE_NOT_IN_SEGMENT",
    "QUOTE_NOT_UNIQUE",
    "ROLE_UTTERANCE_QUOTED",
    "SCHEMA_INVALID",
    "TIMEOUT",
    "UNAVAILABLE",
    "UNKNOWN_CRITERION",
    "parse_faults",
    "spec",
]
