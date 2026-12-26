"""正式账号的本机 ChatGPT 登录与套餐管理。"""

from __future__ import annotations

import webbrowser
from collections.abc import Callable
from datetime import timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from career_sim.api.deps import (
    PrincipalContext,
    WriteContext,
    get_session_factory,
    lock_principal,
    write_context,
)
from career_sim.api.routes.byok import local_account
from career_sim.api.security import is_same_origin
from career_sim.clock import utcnow
from career_sim.domain.models import IdempotencyRecord
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.providers import chatgpt_login
from career_sim.providers.openai_compatible import ProviderTestError

USAGE_URL = "https://chatgpt.com/settings/usage"


def _owner(request: Request, principal: PrincipalContext = Depends(local_account)) -> PrincipalContext:
    if request.query_params:
        raise ApiError(E.VALIDATION_FAILED, "ChatGPT 管理接口不接受查询参数。")
    if request.method == "GET" and not is_same_origin(request):
        raise ApiError(E.FORBIDDEN, "请通过本机应用读取 ChatGPT 连接。")
    return principal


router = APIRouter(prefix="/me/chatgpt", dependencies=[Depends(_owner)])


class _EmptyOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class _LoginOptions(_EmptyOptions):
    registrationId: str | None = Field(default=None, min_length=1)
    newAccount: bool = False


class _Configuration(_EmptyOptions):
    modelId: str = Field(min_length=1, max_length=128)
    enabled: bool


class _Probe(_EmptyOptions):
    registrationId: str = Field(min_length=1, max_length=128)
    connectionId: str = Field(min_length=1, max_length=128)
    modelId: str = Field(min_length=1, max_length=128)
    confirmCost: Literal[True]

    @field_validator("confirmCost", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("请先确认测试会使用 ChatGPT 套餐额度。")
        return value


class _Model(BaseModel):
    id: str
    name: str


class _Registration(BaseModel):
    id: str
    email: str | None


class _Connection(BaseModel):
    # 仅此白名单内的公开数据可进入 HTTP 响应与幂等回执，嵌套列表也逐项投影。
    available: bool
    connected: bool
    sharing: bool
    enabled: bool
    pending: bool
    email: str | None
    modelId: str | None
    connectionId: str | None
    error: str | None
    models: list[_Model]
    registrations: list[_Registration] = Field(default_factory=list)
    activeRegistrationId: str | None = None


def _status(principal_id: UUID) -> JSONResponse:
    status = _Connection.model_validate(chatgpt_login.status(principal_id))
    return JSONResponse(status.model_dump(), headers={"Cache-Control": "no-store"})


def _change(ctx: WriteContext, operation: Callable[[UUID], None]) -> Response:
    if ctx.replay is not None:
        ctx.replay.headers["Cache-Control"] = "no-store"
        return ctx.replay
    owner = ctx.principal.principal_id
    try:
        operation(owner)
    except chatgpt_login.ChatGPTError as exc:
        raise ApiError(E.VALIDATION_FAILED, str(exc)) from None
    response = _status(owner)
    ctx.remember(response)
    return response


@router.get("", operation_id="getChatGPTConnection")
def connection(owner: PrincipalContext = Depends(_owner)) -> JSONResponse:
    return _status(owner.principal_id)


@router.post("/login", operation_id="loginChatGPT")
def login(body: _LoginOptions | None = None, ctx: WriteContext = Depends(write_context)) -> Response:
    options = body or _LoginOptions()
    if options.newAccount and options.registrationId:
        raise ApiError(E.VALIDATION_FAILED, "请选择已保存的账号，或添加新账号。")
    return _change(ctx, lambda owner: chatgpt_login.login(
        owner, registration_id=options.registrationId, new_account=options.newAccount
    ))


@router.post("/cancel", operation_id="cancelChatGPT")
def cancel(body: _EmptyOptions | None = None, ctx: WriteContext = Depends(write_context)) -> Response:
    return _change(ctx, chatgpt_login.cancel)


@router.post("/refresh", operation_id="refreshChatGPT")
def refresh(body: _EmptyOptions | None = None, ctx: WriteContext = Depends(write_context)) -> Response:
    return _change(ctx, chatgpt_login.refresh_models)


@router.post("/configure", operation_id="configureChatGPT")
def configure(body: _Configuration, ctx: WriteContext = Depends(write_context)) -> Response:
    return _change(ctx, lambda owner: chatgpt_login.configure(owner, body.modelId, body.enabled))


def _current(owner: UUID, body: _Probe) -> bool:
    saved = chatgpt_login.status(owner)
    return (
        all(saved.get(key) for key in ("available", "connected", "sharing", "enabled"))
        and not saved.get("pending")
        and saved.get("activeRegistrationId") == body.registrationId
        and saved.get("connectionId") == body.connectionId
        and saved.get("modelId") == body.modelId
        and any(item["id"] == body.modelId for item in saved["models"])
    )


_PROBE_MESSAGES = {
    "auth_failed": "请核对 ChatGPT 账号、工作区和套餐授权。授权已失效时再重新登录。",
    "rate_limited": "本次请求受到用量限制。请点“管理用量”核对限额，稍后再测试。",
    "usage_unavailable": "暂时无法查询 ChatGPT 套餐用量。已保留授权，请稍后再测试。",
    "unsupported": "当前模型或接口不支持此请求。请核对可用模型和应用版本。",
    "timeout": "等待模型回复超时。请检查网络后再试，本次请求可能已经使用额度。",
    "network_error": "无法连接 OpenAI，请检查网络后再试。",
    "unsafe_endpoint": "OpenAI 的网络解析结果不符合连接要求，尚未发送测试。请检查本机网络或 DNS 设置。",
    "invalid_response": "未收到完整、符合预期的回复。请刷新模型列表，检查所选模型后再试。",
    "incomplete": "ChatGPT 未完成本次回复。请核对用量和所选模型，应用不会自动重发。",
    "refused": "ChatGPT 拒绝了本次测试。请核对当前账号和模型，应用不会自动重发。",
}


@router.post("/test", operation_id="testChatGPTConnection")
def test_connection(
    body: _Probe, ctx: WriteContext = Depends(write_context), factory=Depends(get_session_factory),
) -> Response:
    headers = {"Cache-Control": "no-store"}
    settings = ctx.request.app.state.settings
    if not settings.is_local or settings.provider_mode.lower() not in {"auto", "byok"}:
        raise ApiError(E.FORBIDDEN, "请使用支持个人套餐的本机服务，当前模式不允许测试 ChatGPT。")
    if ctx.replay is not None:
        ctx.replay.headers.update(headers)
        return ctx.replay
    owner, token = ctx.principal.principal_id, ctx.principal.token
    if not _current(owner, body):
        raise ApiError(E.STALE_REVISION, "账号、授权或模型已变更，请重新读取状态并确认测试。")
    receipt_id = ctx.record.id
    # 不同窗口同时确认也只发出一次。旧进程中断时，过期的受理记录不会阻止用户重新确认。
    pending = ctx.session.scalar(select(IdempotencyRecord.id).where(
        IdempotencyRecord.principal_id == owner,
        IdempotencyRecord.path == ctx.record.path,
        IdempotencyRecord.id != receipt_id,
        IdempotencyRecord.response_status == 202,
        IdempotencyRecord.created_at > utcnow() - timedelta(minutes=1),
    ).limit(1))
    if pending:
        raise ApiError(E.RATE_LIMITED, "已有连接测试在进行，请等待测试完成。")
    ctx.remember(JSONResponse({
        "status": "testing", "modelId": body.modelId,
        "message": "测试已受理，不会重复发送。如测试中断，请稍后重新确认。",
    }, status_code=202, headers=headers))
    # 先持久化受理回执并释放数据库锁，再执行一次合成请求。
    try:
        latency = chatgpt_login.probe(
            owner, registration_id=body.registrationId, connection_id=body.connectionId, model_id=body.modelId,
        )
        result = {"status": "connected", "modelId": body.modelId, "latencyMs": latency,
                  "message": "模型已按要求回复 OK。此次只验证连接，不代表剩余额度或评审质量。"}
    except ProviderTestError as exc:
        result = {"status": exc.code, "modelId": body.modelId,
                  "message": _PROBE_MESSAGES.get(exc.code, "ChatGPT 服务暂不可用，请稍后再试。")}
    except chatgpt_login.ChatGPTError as exc:
        result = {"status": "auth_failed", "modelId": body.modelId, "message": str(exc)}
    changed: dict[str, object] = {
        "status": "superseded", "modelId": body.modelId,
        "message": "账号、授权或模型已变更，本次结果已作废。请重新读取连接状态。",
    }
    with factory() as session:
        try:
            lock_principal(session, token)
        except ApiError:
            return JSONResponse(changed, headers=headers)
        receipt = session.get(IdempotencyRecord, receipt_id, with_for_update=True)
        if receipt is None or receipt.principal_id != owner or receipt.response_status != 202:
            return JSONResponse(changed, headers=headers)
        if not _current(owner, body):
            result = changed
        receipt.response_body = result
        receipt.response_status = 200
        session.commit()
    return JSONResponse(result, headers=headers)


@router.post("/logout", operation_id="logoutChatGPT")
def logout(body: _EmptyOptions | None = None, ctx: WriteContext = Depends(write_context)) -> Response:
    return _change(ctx, chatgpt_login.logout)


def _open_usage(_owner_id: UUID) -> None:
    try:
        if webbrowser.open_new_tab(USAGE_URL):
            return
    except (webbrowser.Error, OSError):
        pass
    raise ApiError(E.VALIDATION_FAILED, "无法打开系统浏览器，请检查默认浏览器设置。")


@router.post("/usage", operation_id="usageChatGPT")
def usage(body: _EmptyOptions | None = None, ctx: WriteContext = Depends(write_context)) -> Response:
    return _change(ctx, _open_usage)
