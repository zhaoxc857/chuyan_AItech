"""career-sim-platform — FastAPI 模块化单体（API / Worker 同包两个入口）。

依赖方向（docs/architecture.md §4）：``HTTP / Worker → 用例与事务边界 → 领域规则``。

- ``career_sim.domain``   SQLAlchemy 2 ORM 模型（唯一 schema 真源）。
- ``career_sim.jobs``     PostgreSQL 租约式队列（ADR-03）与 Worker 主循环。
- ``career_sim.providers`` 供应商适配器接口与离线 mock 实现（actor / judge / asr）。
- ``career_sim.content``  发布包载入、契约校验与 seed。
- ``career_sim.api``      FastAPI 应用工厂与进程入口。
- ``career_sim.worker``   Worker 进程入口。

领域层不 import FastAPI 或任何供应商 SDK；供应商适配器只负责协议、预算与错误翻译。
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.1"
