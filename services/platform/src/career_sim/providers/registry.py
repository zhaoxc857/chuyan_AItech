"""供应商适配器注册表。

``PLATFORM_PROVIDER_MODE=mock`` 使用离线 mock（P0 默认）；
``http`` 保留给已批准供应商，**未授权前不得启用**（docs/delivery-and-study.md §2）。
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from career_sim.config import Settings
from career_sim.providers.base import (
    ActorProvider,
    AsrProvider,
    JudgeProvider,
)
from career_sim.providers.faults import FaultSpec


@dataclass
class ProviderBundle:
    """一组已构建的适配器；测试可直接替换成员。"""

    actor: ActorProvider
    judge: JudgeProvider
    asr: AsrProvider
    mode: str = "mock"


def build_providers(
    settings: Settings,
    *,
    faults: Iterable[FaultSpec | str] | None = None,
    overrides: dict[str, Any] | None = None,
) -> ProviderBundle:
    """按配置构建适配器。``overrides`` 供测试直接注入实例。"""
    overrides = dict(overrides or {})
    mode = (settings.provider_mode or "mock").lower()

    if mode != "mock":
        raise RuntimeError(
            f"PLATFORM_PROVIDER_MODE={mode} 尚未实现：接入已批准供应商前只能使用 mock，"
            "且不得传入真实数据（docs/delivery-and-study.md §2）。"
        )

    from career_sim.providers.mock import MockActorProvider, MockAsrProvider, MockJudgeProvider

    fault_list = list(faults or [])
    actor = overrides.get("actor") or MockActorProvider(faults=fault_list)
    judge = overrides.get("judge") or MockJudgeProvider(faults=fault_list)
    asr = overrides.get("asr") or MockAsrProvider(faults=fault_list)
    return ProviderBundle(actor=actor, judge=judge, asr=asr, mode="mock")


__all__ = ["ProviderBundle", "build_providers"]
