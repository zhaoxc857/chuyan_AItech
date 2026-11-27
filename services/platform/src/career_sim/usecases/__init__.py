"""用例层：事务边界与供应商请求组装。

依赖方向：``HTTP / Worker → 用例与事务边界 → 领域规则``。
本包不 import FastAPI；HTTP 层与 Worker 层都通过这些用例访问持久层与供应商。
"""

from __future__ import annotations

__all__ = ["release_content"]
