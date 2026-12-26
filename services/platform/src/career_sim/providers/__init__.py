"""供应商适配器：协议、mock 实现与故障注入。

依赖方向：本包只依赖 ``career_sim.enums`` / ``career_sim.textutil``；
**不**依赖 ORM、FastAPI 或任何供应商 SDK。
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from career_sim.providers import local_asr, tts
    from career_sim.providers.base import TtsProvider
    from career_sim.providers.local_asr import LocalAsrProvider
    from career_sim.providers.resolver import ProviderResolver
    from career_sim.providers.tts import (
        MockTtsProvider,
        UnavailableTtsProvider,
        WindowsLocalTtsProvider,
    )

_LAZY_ATTRS: dict[str, tuple[str, str]] = {
    "ProviderResolver": ("career_sim.providers.resolver", "ProviderResolver"),
    "LocalAsrProvider": ("career_sim.providers.local_asr", "LocalAsrProvider"),
    "TtsProvider": ("career_sim.providers.base", "TtsProvider"),
    "WindowsLocalTtsProvider": ("career_sim.providers.tts", "WindowsLocalTtsProvider"),
    "MockTtsProvider": ("career_sim.providers.tts", "MockTtsProvider"),
    "UnavailableTtsProvider": ("career_sim.providers.tts", "UnavailableTtsProvider"),
}
_LAZY_SUBMODULES: frozenset[str] = frozenset({"local_asr", "tts"})


def __getattr__(name: str) -> Any:
    target = _LAZY_ATTRS.get(name)
    if target is not None:
        mod_path, attr_name = target
        module = importlib.import_module(mod_path)
        return getattr(module, attr_name)
    if name in _LAZY_SUBMODULES:
        return importlib.import_module(f"career_sim.providers.{name}")
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "LocalAsrProvider",
    "MockTtsProvider",
    "ProviderResolver",
    "TtsProvider",
    "UnavailableTtsProvider",
    "WindowsLocalTtsProvider",
    "base",
    "faults",
    "local_asr",
    "mock",
    "openai_compatible",
    "registry",
    "resolver",
    "tts",
]
