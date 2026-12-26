"""统一错误体（contracts/schemas/common.schema.json 的 ErrorEnvelope）与 ApiError。

API 不透传供应商错误、内部堆栈、录音路径和内部评分字段（docs/domain-and-api.md §4）。
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field

from career_sim.enums import ErrorCode


class HttpStatus(enum.IntEnum):
    OK = 200
    CREATED = 201
    ACCEPTED = 202
    NO_CONTENT = 204
    BAD_REQUEST = 400
    UNAUTHORIZED = 401
    FORBIDDEN = 403
    NOT_FOUND = 404
    CONFLICT = 409
    PAYLOAD_TOO_LARGE = 413
    UNSUPPORTED_MEDIA_TYPE = 415
    PRECONDITION_FAILED = 412
    PRECONDITION_REQUIRED = 428
    UNPROCESSABLE_ENTITY = 422
    TOO_MANY_REQUESTS = 429
    INTERNAL_SERVER_ERROR = 500
    SERVICE_UNAVAILABLE = 503


#: ErrorCode → HTTP 状态。依据 docs/domain-and-api.md §4 约定段与
#: contracts/openapi/v1.json 各操作**实际声明**的响应码。
#: 注意：契约里没有任何操作声明 400——缺 Idempotency-Key 走 422（与 FastAPI 对
#: 缺失必需参数的行为一致），账号名冲突走 409（register 只声明 409/422/429）。
ERROR_STATUS: dict[ErrorCode, int] = {
    ErrorCode.UNAUTHENTICATED: 401,
    ErrorCode.CSRF_TOKEN_INVALID: 403,
    ErrorCode.FORBIDDEN: 403,
    ErrorCode.RESOURCE_NOT_FOUND: 404,
    ErrorCode.CONSENT_REQUIRED: 403,
    ErrorCode.VALIDATION_FAILED: 422,
    ErrorCode.TEXT_TOO_LONG: 422,
    ErrorCode.AUDIO_TOO_LARGE: 413,
    ErrorCode.AUDIO_TOO_LONG: 422,
    ErrorCode.AUDIO_FORMAT_UNSUPPORTED: 415,
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: 415,
    ErrorCode.IDEMPOTENCY_KEY_REQUIRED: 422,
    ErrorCode.IDEMPOTENCY_CONFLICT: 409,
    ErrorCode.IF_MATCH_REQUIRED: 428,
    ErrorCode.STALE_REVISION: 412,
    ErrorCode.RELEASE_CHANGED: 409,
    ErrorCode.SCENARIO_UNAVAILABLE: 409,
    ErrorCode.SESSION_NOT_OPEN: 409,
    ErrorCode.TURN_PENDING: 409,
    ErrorCode.TURN_NOT_CONFIRMABLE: 409,
    ErrorCode.TURN_NOT_DISCARDABLE: 409,
    ErrorCode.SUBMIT_NOT_ALLOWED: 409,
    ErrorCode.SCORE_RETRY_TOO_SOON: 429,
    ErrorCode.REPORT_NOT_READY: 409,
    ErrorCode.REPORT_NOT_EXPORTABLE: 409,
    ErrorCode.HANDLE_TAKEN: 409,
    ErrorCode.INVALID_CREDENTIALS: 401,
    ErrorCode.RATE_LIMITED: 429,
    ErrorCode.PROVIDER_UNAVAILABLE: 503,
    ErrorCode.TTS_TEXT_UNAVAILABLE: 422,
    ErrorCode.TTS_UNAVAILABLE: 503,
    ErrorCode.INTERNAL_ERROR: 500,
}

#: retryable=true 表示相同请求等待/退避后可能成功；false 需要状态变化或用户动作。
_RETRYABLE: frozenset[ErrorCode] = frozenset(
    {
        ErrorCode.PROVIDER_UNAVAILABLE,
        ErrorCode.TTS_UNAVAILABLE,
        ErrorCode.RATE_LIMITED,
        ErrorCode.SCORE_RETRY_TOO_SOON,
    }
)


@dataclass(frozen=True)
class FieldIssue:
    """ErrorEnvelope.details 的单项：{field, issue}。"""

    field: str
    issue: str

    def as_dict(self) -> dict[str, str]:
        return {"field": self.field, "issue": self.issue}


@dataclass
class ApiError(Exception):
    """可预期、面向用户的错误；由 API 层翻译为 ErrorEnvelope。"""

    code: ErrorCode
    message: str
    retryable: bool | None = None
    details: list[FieldIssue] = field(default_factory=list)

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        retryable: bool | None = None,
        details: list[FieldIssue] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.retryable = _RETRYABLE.__contains__(code) if retryable is None else retryable
        self.details = list(details or [])

    @property
    def status(self) -> int:
        return ERROR_STATUS[self.code]

    def envelope(self, request_id: str) -> dict[str, object]:
        body: dict[str, object] = {
            "code": self.code.value,
            "message": self.message,
            "requestId": request_id,
            "retryable": self.retryable,
        }
        if self.details:
            body["details"] = [item.as_dict() for item in self.details]
        return body


def not_found(message: str = "资源不存在或无权访问") -> ApiError:
    """不暴露对象是否存在（docs/domain-and-api.md §4）。"""
    return ApiError(ErrorCode.RESOURCE_NOT_FOUND, message)


def internal_error(message: str = "服务暂时不可用，请稍后重试") -> ApiError:
    return ApiError(ErrorCode.INTERNAL_ERROR, message)


__all__ = [
    "ERROR_STATUS",
    "ApiError",
    "FieldIssue",
    "HttpStatus",
    "internal_error",
    "not_found",
]
