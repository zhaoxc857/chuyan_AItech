"""领域层：ORM 模型与纯规则。

依赖方向（docs/architecture.md §4）：``HTTP / Worker → 用例与事务边界 → 领域规则``。
本包**不** import FastAPI、Alembic 或任何供应商 SDK。
"""

from __future__ import annotations

from career_sim.domain.models import Base

__all__ = ["Base"]
