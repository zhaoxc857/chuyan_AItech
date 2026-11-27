"""供应商适配器：协议、mock 实现与故障注入。

依赖方向：本包只依赖 ``career_sim.enums`` / ``career_sim.textutil``；
**不**依赖 ORM、FastAPI 或任何供应商 SDK。
"""

from __future__ import annotations

__all__ = ["base", "faults", "mock", "registry"]
