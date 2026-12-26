"""统一错误响应（ErrorEnvelope）。

所有 4xx/5xx 都返回 ``{code,message,requestId,retryable}``；
不透传供应商错误、内部堆栈、录音路径和内部评分字段
（docs/domain-and-api.md §4）。
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from career_sim.clock import new_request_id
from career_sim.errors import ApiError, ErrorCode, FieldIssue, internal_error

_HTTP_STATUS_TO_CODE: dict[int, ErrorCode] = {
    400: ErrorCode.VALIDATION_FAILED,
    401: ErrorCode.UNAUTHENTICATED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.RESOURCE_NOT_FOUND,
    405: ErrorCode.VALIDATION_FAILED,
    409: ErrorCode.VALIDATION_FAILED,
    413: ErrorCode.AUDIO_TOO_LARGE,
    415: ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    422: ErrorCode.VALIDATION_FAILED,
    429: ErrorCode.RATE_LIMITED,
    500: ErrorCode.INTERNAL_ERROR,
    503: ErrorCode.PROVIDER_UNAVAILABLE,
}


def request_id_of(request: Request) -> str:
    value = getattr(request.state, "request_id", None)
    return str(value) if value else new_request_id()


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error_handler(request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(status_code=exc.status, content=exc.envelope(request_id_of(request)))

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        details = [
            FieldIssue(field=".".join(str(part) for part in error.get("loc", [])), issue=error.get("msg", ""))
            for error in exc.errors()
        ]
        error = ApiError(
            ErrorCode.VALIDATION_FAILED,
            "请求内容不合法，请检查后重试",
            details=details,
        )
        return JSONResponse(status_code=422, content=error.envelope(request_id_of(request)))

    @app.exception_handler(StarletteHTTPException)
    async def _http_error_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = _HTTP_STATUS_TO_CODE.get(exc.status_code, ErrorCode.INTERNAL_ERROR)
        error = ApiError(code, str(exc.detail) or "请求未完成")
        return JSONResponse(
            status_code=exc.status_code, content=error.envelope(request_id_of(request))
        )

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, exc: Exception) -> JSONResponse:
        error = internal_error()
        payload: dict[str, Any] = error.envelope(request_id_of(request))
        return JSONResponse(status_code=500, content=payload)


__all__ = ["install_error_handlers", "request_id_of"]
