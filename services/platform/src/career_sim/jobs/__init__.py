"""PostgreSQL 租约式作业队列与 Worker 主循环。

依赖方向：``HTTP / Worker → 用例与事务边界 → 领域规则``。本包依赖
``career_sim.domain``（ORM）与 ``career_sim.clock``；供应商通过处理器注入，
不在本包 import 具体适配器实现。
"""

from __future__ import annotations

__all__ = ["backoff", "lease", "queue", "worker"]
