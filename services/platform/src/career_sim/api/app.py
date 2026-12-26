"""FastAPI 应用工厂。

部署形态有两种，行为差异只在**是否挂载静态 UI**：

- **同源部署**（Web/反代）：``PLATFORM_UI_DIR`` 不设置，本进程只提供
  ``/api/v1/**`` 与 ``/healthz`` 等探测端点；UI 由外部服务器/反向代理提供。
- **桌面同源模式**（Tauri 打包）：``PLATFORM_UI_DIR`` 指向 Next.js 静态导出
  目录，本进程在** routers 之后**把 ``StaticFiles(directory, html=True)`` 挂到
  ``"/"``。Starlette 按注册顺序匹配，``/api/v1``、``/healthz``、``/docs`` 等
  路由优先命中，挂载只在未命中路由时生效——因此契约端点与探测端点不受影响，
  未知路径由静态层返回 404。契约见 contracts/openapi/v1.json（docs/domain-and-api.md §4）。

``RawBodyMiddleware``：把原始请求体缓存到 ``request.state.raw_body``。
幂等键的请求摘要必须基于**原始字节**计算——如果按解析后的 dict 重新序列化，
客户端键序不同就会算出不同摘要，同键同内容被误判为 409。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import Response
from starlette.types import Scope

from career_sim import __version__
from career_sim.api.errors import install_error_handlers, request_id_of
from career_sim.api.routes import API_PREFIX, register_routers
from career_sim.api.routes.desktop_preferences import desktop_preferences_router
from career_sim.audio import MAX_AUDIO_BODY_BYTES, MAX_PREVIEW_BYTES
from career_sim.config import Settings
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.logging_setup import get_logger

#: 桌面同源模式下静态 UI 的环境变量名（见模块 docstring）。
UI_DIR_ENV_VAR = "PLATFORM_UI_DIR"


class RawBodyMiddleware(BaseHTTPMiddleware):
    """缓存原始请求体，供幂等摘要使用（不改变请求语义）。"""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            path = request.url.path.rstrip("/")
            if request.method == "POST" and path.endswith(("/audio", "/voice-preview")):
                preview = path.endswith("/voice-preview")
                limit = MAX_PREVIEW_BYTES if preview else MAX_AUDIO_BODY_BYTES
                too_large = "字幕片段不能超过 6 秒。" if preview else "请求体超过 8 MiB 录音上限。"
                raw_len = request.headers.get("content-length")
                if raw_len is not None:
                    try:
                        if int(raw_len) > limit:
                            error = ApiError(
                                E.AUDIO_TOO_LARGE,
                                too_large,
                                retryable=False,
                            )
                            return JSONResponse(
                                status_code=error.status,
                                content=error.envelope(request_id_of(request)),
                            )
                    except ValueError:
                        pass
                buf = bytearray()
                async for chunk in request.stream():
                    if len(buf) + len(chunk) > limit:
                        error = ApiError(
                            E.AUDIO_TOO_LARGE,
                            too_large,
                            retryable=False,
                        )
                        return JSONResponse(
                            status_code=error.status,
                            content=error.envelope(request_id_of(request)),
                        )
                    buf.extend(chunk)
                body = bytes(buf)
                request._body = body
                request.state.raw_body = body
            else:
                body = await request.body()
                request.state.raw_body = body
        return await call_next(request)


class RequestContextMiddleware(BaseHTTPMiddleware):
    """为每个请求生成 requestId 并记录访问日志（不含请求体）。"""

    async def dispatch(
        self, request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        request_id = request.headers.get("X-Request-Id") or uuid.uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - started) * 1000
        response.headers["X-Request-Id"] = request_id
        response.headers.setdefault("Cache-Control", "no-store")
        logger = get_logger("career_sim.api")
        logger.info(
            "%s %s -> %s (%.1fms)",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
            extra={"requestId": request_id},
        )
        return response


class NextExportStaticFiles(StaticFiles):
    """兼容 Windows 导出的目录式 __PAGE__ 分段，不改写普通资源路径。"""

    async def get_response(self, path: str, scope: Scope) -> Response:
        # StaticFiles.get_path 在 Windows 已用 os.path.normpath 转成反斜杠。
        parent, _, name = path.replace("\\", "/").rpartition("/")
        if not (name.startswith("__next.") and name.endswith(".__PAGE__.txt")):
            return await super().get_response(path, scope)
        try:
            response = await super().get_response(path, scope)
        except HTTPException as error:
            if error.status_code != 404:
                raise
        else:
            if response.status_code != 404:
                return response
        # Next 在 Windows 可能写成 __next.catalog/__PAGE__.txt，而客户端请求
        # __next.catalog.__PAGE__.txt。仅在原文件缺失时尝试同一静态根内的别名；
        # 仍由 StaticFiles 做根目录与遍历保护，也兼容已有 404.html 的导出。
        alternate = f"{name.removesuffix('.__PAGE__.txt')}/__PAGE__.txt"
        if parent:
            alternate = f"{parent}/{alternate}"
        return await super().get_response(alternate, scope)


def _mount_static_ui(app: FastAPI, ui_dir: str | None) -> bool:
    """把静态 UI 目录挂到 ``"/"``；未配置时**什么都不做**。

    必须在 ``register_routers`` **之后**调用：Starlette 按注册顺序匹配，
    API 路由先命中，挂载只接管未命中路由的请求。

    ``html=True`` 让 ``/catalog`` 这类深链回落到 ``catalog/index.html``
    （Next.js 静态导出的目录索引），而不是 404。

    目录不存在时**直接报错**而不是静默跳过：桌面端表现为「白屏且无任何
    提示」，比启动失败更难排查。
    """
    if not ui_dir or not str(ui_dir).strip():
        return False
    directory = Path(str(ui_dir).strip()).expanduser()
    if not directory.is_dir():
        raise RuntimeError(
            f"{UI_DIR_ENV_VAR}={ui_dir!r} 不是一个目录；"
            "桌面同源模式需要指向 Next.js 静态导出目录（含 index.html）"
        )
    app.mount("/", NextExportStaticFiles(directory=str(directory), html=True), name="ui")
    return True


def create_app(settings: Settings | None = None, **overrides: Any) -> FastAPI:
    """构建应用。``overrides`` 供测试注入 session_factory / queue 等。"""
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        engine = getattr(_app.state, "engine", None)
        if engine is not None:
            engine.dispose()

    app = FastAPI(
        title="AI 职业情境模拟与能力诊断平台 API",
        version=__version__,
        summary="P0 文字 v1 纵切",
        description=(
            "模块化单体（API / Worker 同包）。契约来源 contracts/openapi/v1.json；"
            "错误统一为 {code,message,requestId,retryable}；"
            "写操作要求 Idempotency-Key、X-CSRF-Token 与（既有资源）If-Match。"
        ),
        docs_url="/docs",
        redoc_url="/redoc",
        openapi_url="/openapi.json",
        lifespan=lifespan,
    )
    app.state.settings = settings
    for key, value in overrides.items():
        setattr(app.state, key, value)

    # 同源部署：不开放任意 CORS；开发期如需跨域请在反向代理层处理。
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    # 注意顺序：RequestContext 必须在 RawBody 外层（洋葱模型后 add 先执行），
    # 这样 RawBody 对 /audio 返回 413 时也已具备 request_id 与响应头。
    app.add_middleware(RawBodyMiddleware)
    app.add_middleware(RequestContextMiddleware)

    install_error_handlers(app)
    register_routers(app)
    app.include_router(desktop_preferences_router(settings))
    # 桌面同源模式：静态 UI 挂在 routers 之后，未命中路由才回落（见 _mount_static_ui）。
    app.state.ui_mounted = _mount_static_ui(app, settings.ui_dir)

    return app


__all__ = [
    "API_PREFIX",
    "UI_DIR_ENV_VAR",
    "RawBodyMiddleware",
    "RequestContextMiddleware",
    "create_app",
]
