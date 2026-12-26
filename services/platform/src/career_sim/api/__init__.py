"""API 层：FastAPI 应用工厂、依赖与进程入口。

依赖方向：``HTTP / Worker → 用例与事务边界 → 领域规则``。本包可以 import
``career_sim.usecases`` 与 ``career_sim.domain``，但领域规则不得反向依赖本包。
"""

from __future__ import annotations

from career_sim.api.app import API_PREFIX, create_app

__all__ = ["API_PREFIX", "create_app", "main"]


def main(argv: list[str] | None = None) -> int:
    """API 进程入口：uvicorn 单 worker（试点单节点，ADR-07）。"""
    import uvicorn

    from career_sim.config import Settings
    from career_sim.logging_setup import configure_logging

    settings = Settings.from_env()
    configure_logging(settings.log_level, json_logs=settings.log_json)
    uvicorn.run(
        "career_sim.api.app:create_app",
        factory=True,
        host=settings.api_host,
        port=settings.api_port,
        log_level=settings.log_level.lower(),
        proxy_headers=True,
        access_log=False,
    )
    return 0
