"""健康探测端点。

**故意不挂在 /api/v1 前缀下**：它们不是契约端点（contracts/openapi/v1.json
的 24 个操作之外），放根路径既方便部署探针与桌面 supervisor 的就绪判断，
也不会污染冻结契约。
"""

from __future__ import annotations

import os

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy.engine import Engine

from career_sim import __version__
from career_sim.api.deps import database_ok, get_engine, get_provider_resolver, get_settings
from career_sim.config import Settings

router = APIRouter(tags=["ops"])


@router.get("/healthz")
def healthz(
    settings: Settings = Depends(get_settings),
    resolver=Depends(get_provider_resolver),
) -> dict[str, object]:
    """存活探测：不触库，供部署 liveness / supervisor 就绪判断使用。"""
    return {
        "status": "ok",
        "service": "platform-api",
        "version": __version__,
        "environment": settings.environment,
        "voice_capabilities": resolver.voice_capabilities(None, principal_id=None),
    }


@router.get("/readyz")
def readyz(engine: Engine = Depends(get_engine)) -> JSONResponse:
    """就绪探测：迁移与 seed 完成后才返回 200。"""
    instance = os.environ.get("CAREER_SIM_INSTANCE")
    headers = {"X-Career-Instance": instance} if instance else {}
    if not database_ok(engine):
        return JSONResponse(
            status_code=503,
            headers=headers,
            content={"status": "not_ready", "reason": "database_unavailable"},
        )
    return JSONResponse(status_code=200, content={"status": "ready"}, headers=headers)


@router.get("/version")
def version(settings: Settings = Depends(get_settings)) -> dict[str, object]:
    """版本摘要；不含对话、录音、凭证与内部评分字段。"""
    return {
        "service": "platform-api",
        "version": __version__,
        "environment": settings.environment,
        "providerMode": settings.provider_mode,
        "contracts": str(settings.resolved_contracts_dir() or ""),
    }


__all__ = ["router"]
