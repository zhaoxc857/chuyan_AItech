"""供应商适配器：协议、mock 实现与故障注入。

依赖方向：本包只依赖 ``career_sim.enums`` / ``career_sim.textutil``；
**不**依赖 ORM、FastAPI 或任何供应商 SDK。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from career_sim.providers.resolver import ProviderResolver


def __getattr__(name: str) -> Any:
    if name == "ProviderResolver":
        from career_sim.providers.resolver import ProviderResolver

        return ProviderResolver
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = ["ProviderResolver", "base", "faults", "mock", "openai_compatible", "registry", "resolver"]
