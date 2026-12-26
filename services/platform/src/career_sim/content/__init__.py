"""内容契约包：发布包载入、校验与 seed。

依赖方向：本包只依赖 ``career_sim.domain``（ORM 模型）、``career_sim.textutil``
与 ``career_sim.contracts_path``；不依赖 FastAPI 或供应商 SDK。
"""

from __future__ import annotations

__all__ = ["checks", "loader", "minischema", "pack", "seed"]
