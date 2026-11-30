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
from career_sim.providers.resolver import ProviderResolver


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

    if mode == "http" and not settings.provider_http_base_url:
        raise RuntimeError(
            "PLATFORM_PROVIDER_MODE=http 未配置 PLATFORM_PROVIDER_HTTP_BASE_URL / PLATFORM_OPENAI_BASE_URL。"
        )
    if mode not in {"mock", "http", "byok", "auto"}:
        raise RuntimeError(f"不支持的 PLATFORM_PROVIDER_MODE={mode}")

    from career_sim.providers.mock import MockActorProvider, MockAsrProvider, MockJudgeProvider
    from career_sim.providers.openai_compatible import (
        OpenAIActorProvider,
        OpenAIAsrProvider,
        OpenAIJudgeProvider,
    )

    fault_list = list(faults or [])
    if mode in {"http", "auto"} and settings.provider_http_base_url:
        allow_local = bool(settings.is_local and settings.allow_local_provider_urls)
        api_key = settings.provider_http_api_key or "sk-local-stub"
        timeout_ms = int(settings.provider_http_timeout_ms)
        actor: ActorProvider = overrides.get("actor") or OpenAIActorProvider(
            base_url=settings.provider_http_base_url,
            model_id=settings.provider_actor_model or "gpt-4o-mini",
            api_key=api_key,
            allow_local=allow_local,
            timeout_ms=timeout_ms,
        )
        judge: JudgeProvider = overrides.get("judge") or OpenAIJudgeProvider(
            base_url=settings.provider_http_base_url,
            model_id=settings.provider_judge_model or "gpt-4o",
            api_key=api_key,
            allow_local=allow_local,
            timeout_ms=timeout_ms,
        )
        asr: AsrProvider = overrides.get("asr") or OpenAIAsrProvider(
            base_url=settings.provider_http_base_url,
            model_id=settings.provider_asr_model or "whisper-1",
            api_key=api_key,
            allow_local=allow_local,
            timeout_ms=timeout_ms,
        )
        return ProviderBundle(actor=actor, judge=judge, asr=asr, mode=mode)

    actor = overrides.get("actor") or MockActorProvider(faults=fault_list)
    judge = overrides.get("judge") or MockJudgeProvider(faults=fault_list)
    asr = overrides.get("asr") or MockAsrProvider(faults=fault_list)
    return ProviderBundle(actor=actor, judge=judge, asr=asr, mode=mode)


__all__ = ["ProviderBundle", "ProviderResolver", "build_providers"]
