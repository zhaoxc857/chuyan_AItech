"""本机、正式账号限定的 BYOK 配置与主动连接验证。"""

from __future__ import annotations

import ipaddress
import re
import uuid
from contextlib import suppress
from datetime import UTC
from typing import Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy.exc import SQLAlchemyError

from career_sim.api.deps import (
    PrincipalContext,
    current_principal,
    get_credential_store,
    get_provider_resolver,
    get_session_factory,
    lock_principal,
    require_if_match,
    write_context,
)
from career_sim.clock import utcnow
from career_sim.domain.models import IdempotencyRecord, ModelConnection
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.providers.credentials import CredentialError
from career_sim.providers.openai_compatible import (
    OpenAIConnectionTester,
    ProviderTestError,
    normalize_base_url,
)
from career_sim.usecases import career_followup
from career_sim.usecases.byok import (
    DEFAULT_PROTOCOL_BY_SLOT,
    INTERRUPTED_TEST_MESSAGE,
    TEST_RETRY_SECONDS,
    VALID_SLOTS,
    clean_retired,
    connection_for,
    connection_payload,
    connection_test_status,
    delete_connection,
    settings_payload,
    storage_error,
)

router = APIRouter(prefix="/me", tags=["byok"])


class ConnectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    protocol: Literal["chat_completions", "audio_transcriptions"] | None = None
    baseUrl: str = Field(min_length=1, max_length=512)
    modelId: str = Field(min_length=1, max_length=128)
    apiKey: SecretStr | None = Field(default=None, repr=False)
    copyKeyFromSlot: Literal["actor", "judge", "asr"] | None = None
    revision: int = Field(ge=0)


class ConnectionTest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int = Field(ge=1)
    confirmCost: Literal[True]

    @field_validator("confirmCost", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("必须明确确认测试费用。")
        return value


def local_principal(
    request: Request, principal: PrincipalContext = Depends(current_principal)
) -> PrincipalContext:
    try:
        client_local = request.client is not None and ipaddress.ip_address(request.client.host).is_loopback
    except ValueError:
        client_local = False
    hostname = request.url.hostname or ""
    forwarded = any(name in request.headers for name in ("forwarded", "x-forwarded-for", "x-forwarded-host", "x-real-ip"))
    if forwarded or not client_local or hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ApiError(E.FORBIDDEN, "BYOK 只允许通过本机同源服务管理，不接受远程后端或代理请求。")
    return principal


def local_account(
    request: Request, principal: PrincipalContext = Depends(current_principal)
) -> PrincipalContext:
    local_principal(request, principal)
    if principal.kind != "account":
        raise ApiError(E.FORBIDDEN, "请使用正式账号管理自己的模型 Key；访客不保存凭据。")
    return principal


def _allow_local(request: Request) -> bool:
    settings = getattr(request.app.state, "settings", None)
    return bool(settings is not None and settings.is_local and settings.allow_local_provider_urls)


def get_store(request: Request):
    return get_credential_store(request)


def get_tester(request: Request):
    tester = getattr(request.app.state, "connection_tester", None)
    if tester is None:
        tester = OpenAIConnectionTester(allow_local=_allow_local(request))
        request.app.state.connection_tester = tester
    return tester


def _require_storage(store) -> None:
    if not store.available:
        raise storage_error()


def _validate_slot(slot: str) -> str:
    if slot not in VALID_SLOTS:
        raise ApiError(E.VALIDATION_FAILED, f"不支持的模型槽位: {slot}")
    return slot


def _resolve_protocol(slot: str, protocol: str | None) -> str:
    expected = DEFAULT_PROTOCOL_BY_SLOT[slot]
    if protocol is None:
        return expected
    if protocol != expected:
        raise ApiError(E.VALIDATION_FAILED, f"槽位 {slot} 只支持 {expected} 协议。")
    return protocol


def _get_settings_response(factory, principal_id, store) -> JSONResponse:
    with factory() as session:
        payload = settings_payload(session, principal_id, store)
    return JSONResponse(content=payload)


def _put_slot_connection(
    *,
    slot: str,
    body: ConnectionUpdate,
    request: Request,
    ctx,
    store,
) -> JSONResponse:
    if ctx.replay is not None:
        return ctx.replay
    _require_storage(store)
    slot = _validate_slot(slot)
    protocol = _resolve_protocol(slot, body.protocol)
    row = connection_for(ctx.session, ctx.principal.principal_id, slot=slot)
    if body.revision != (row.revision if row else 0):
        raise ApiError(E.STALE_REVISION, "模型配置已变化，请重新读取后保存。")
    allow_local = _allow_local(request)
    try:
        base_url = normalize_base_url(body.baseUrl, allow_local=allow_local)
    except (ValueError, ProviderTestError):
        raise ApiError(E.VALIDATION_FAILED, "请填写公网 HTTPS API 基址，不含凭据、查询串或 /chat/completions。") from None
    model_id = body.modelId.strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,127}", model_id):
        raise ApiError(E.VALIDATION_FAILED, "模型标识只能包含字母、数字及 . _ : / @ + -。")
    secret = body.apiKey.get_secret_value() if body.apiKey is not None else None
    if secret is not None and body.copyKeyFromSlot is not None:
        raise ApiError(E.VALIDATION_FAILED, "不能同时指定 apiKey 与 copyKeyFromSlot。")
    if secret is not None and (not 8 <= len(secret) <= 2048 or any(ord(c) < 33 or ord(c) > 126 for c in secret)):
        raise ApiError(E.VALIDATION_FAILED, "Key 长度应为 8–2048，且不得含空白或控制字符。")
    if body.copyKeyFromSlot is not None:
        source_slot = _validate_slot(body.copyKeyFromSlot)
        if source_slot == slot:
            raise ApiError(E.VALIDATION_FAILED, "copyKeyFromSlot 不能指向当前槽位。")
        source_row = connection_for(ctx.session, ctx.principal.principal_id, slot=source_slot)
        if source_row is None:
            raise ApiError(E.VALIDATION_FAILED, f"源槽位 {source_slot} 尚未保存配置，无法复制 Key。")
        if source_row.base_url != base_url:
            raise ApiError(E.VALIDATION_FAILED, "仅同服务地址的槽位之间允许复用 Key；更换服务地址必须重新输入 Key。")
        try:
            copied = store.read(source_row.credential_ref)
        except CredentialError:
            raise storage_error() from None
        if copied is None:
            raise ApiError(E.VALIDATION_FAILED, "源槽位系统凭据已不存在，请重新输入 Key。")
        secret = copied
    elif row is not None and row.base_url != base_url and secret is None:
        raise ApiError(E.VALIDATION_FAILED, "更换服务地址必须重新输入 Key，不会把旧凭据发送到新地址。")
    elif row is None and secret is None:
        raise ApiError(E.VALIDATION_FAILED, "首次保存需要输入你自己的 API Key。")

    staged_ref = None
    try:
        if secret is not None:
            staged_ref = str(uuid.uuid4())
            store.write(staged_ref, secret)
        elif row is not None and store.read(row.credential_ref) is None:
            raise ApiError(E.VALIDATION_FAILED, "系统凭据已不存在，请重新输入 Key。")
        if row is None:
            row = ModelConnection(
                principal_id=ctx.principal.principal_id,
                slot=slot,
                protocol=protocol,
                base_url=base_url,
                model_id=model_id,
                credential_ref=staged_ref,
                retired_refs=[],
                revision=1,
                test_status="untested",
            )
            ctx.session.add(row)
        else:
            if staged_ref:
                row.retired_refs = [*row.retired_refs, row.credential_ref]
                row.credential_ref = staged_ref
            row.protocol = protocol
            row.base_url = base_url
            row.model_id = model_id
            row.revision += 1
            row.test_status = "untested"
            row.test_attempt = None
            row.tested_at = None
        ctx.session.flush()
        response = JSONResponse(content=connection_payload(row, store))
        ctx.remember(response)
    except CredentialError:
        raise storage_error() from None
    except Exception:
        if staged_ref:
            with suppress(CredentialError):
                store.delete(staged_ref)
        raise
    # DB 已提交后才清理旧 Key；先重获主体锁、刷新，避免覆盖并发保存的清理水位。
    try:
        lock_principal(ctx.session, ctx.principal.token)
        current = ctx.session.get(ModelConnection, row.id, populate_existing=True)
        if current is not None:
            clean_retired(ctx.session, current, store)
    except (ApiError, SQLAlchemyError):
        # 新配置与幂等回执已提交；仅回滚清理事务，保留旧引用供后续操作重试。
        ctx.session.rollback()
    return response


def _delete_slot_connection(
    *,
    slot: str,
    request: Request,
    ctx,
    store,
) -> Response:
    if ctx.replay is not None:
        return ctx.replay
    slot = _validate_slot(slot)
    row = connection_for(ctx.session, ctx.principal.principal_id, slot=slot)
    require_if_match(request, row.revision if row else 0)
    delete_connection(ctx.session, ctx.principal.principal_id, store, slot=slot)
    response = Response(status_code=204)
    ctx.remember(response)
    return response


def _test_slot_connection(
    *,
    slot: str,
    body: ConnectionTest,
    ctx,
    store,
    tester,
    factory,
) -> JSONResponse:
    slot = _validate_slot(slot)
    if ctx.replay is not None:
        if ctx.record.response_status != 202 or ctx.record.response_body.get("status") != "testing":
            return ctx.replay
        current = connection_for(ctx.session, ctx.principal.principal_id, slot=slot)
        if current is None or current.revision != body.revision or current.test_attempt != str(ctx.record.id):
            result = {
                "status": "superseded", "message": "配置或测试批次已变化，旧请求不会重新调用模型。",
                "modelId": ctx.record.response_body["modelId"],
            }
        elif connection_test_status(current) == "testing":
            return ctx.replay
        else:
            result = {
                "status": "interrupted", "message": INTERRUPTED_TEST_MESSAGE,
                "modelId": ctx.record.response_body["modelId"],
            }
        response = JSONResponse(content=result)
        ctx.remember(response)
        return response
    _require_storage(store)
    row = connection_for(ctx.session, ctx.principal.principal_id, slot=slot)
    if row is None or row.revision != body.revision:
        raise ApiError(E.STALE_REVISION, "模型配置已变化，请保存并重新确认测试。")
    now = utcnow()
    previous = row.test_started_at
    if previous is not None:
        previous = previous.replace(tzinfo=UTC) if previous.tzinfo is None else previous
        if (now - previous).total_seconds() < TEST_RETRY_SECONDS:
            raise ApiError(E.RATE_LIMITED, "请等待 30 秒再主动测试；不会自动重试或重复扣费。")
    try:
        secret = store.read(row.credential_ref)
    except CredentialError:
        raise storage_error() from None
    if secret is None:
        raise ApiError(E.VALIDATION_FAILED, "Key 已从系统凭据库移除，请重新保存。")
    # 以幂等回执 ID 标识本次尝试；恢复旧回执时不能借用另一批次的结果。
    row.test_attempt = str(ctx.record.id)
    row.test_started_at = now
    row.test_status = "testing"
    row.tested_at = None
    config_id, attempt = row.id, row.test_attempt
    base_url, model_id, protocol = row.base_url, row.model_id, row.protocol
    receipt_id = ctx.record.id
    principal_id, token = ctx.principal.principal_id, ctx.principal.token
    ctx.remember(JSONResponse(status_code=202, content={
        "status": "testing", "message": "测试已发起，不会自动重试；如中断请稍后主动重新测试。",
        "modelId": model_id,
    }))
    # 提交已受理回执并释放数据库锁，再进行有界外部 I/O。
    try:
        if protocol == "audio_transcriptions":
            result = tester.test(
                base_url=base_url, model_id=model_id, api_key=secret, protocol=protocol
            )
        else:
            result = tester.test(base_url=base_url, model_id=model_id, api_key=secret)
    except ProviderTestError as error:
        result = {"status": error.code, "message": error.message, "modelId": model_id}
    finally:
        secret = None
    with factory() as session:
        try:
            lock_principal(session, token)
        except ApiError:
            return JSONResponse(content={"status": "superseded", "message": "登录或配置已失效，未保存测试结果。", "modelId": model_id})
        receipt = session.get(IdempotencyRecord, receipt_id, with_for_update=True)
        if receipt is None or receipt.principal_id != principal_id:
            return JSONResponse(content={"status": "superseded", "message": "测试回执已失效，旧测试结果未写回。", "modelId": model_id})
        # 恢复请求可能已把受理回执固化为 interrupted/superseded；迟到结果不能
        # 再改写该终态，也不能越过它更新配置。只有原始受理回执仍有效时才写回。
        if receipt.response_status != 202 or receipt.response_body.get("status") != "testing":
            return JSONResponse(status_code=receipt.response_status, content=receipt.response_body)
        current = session.get(ModelConnection, config_id, with_for_update=True, populate_existing=True)
        if current is None or current.revision != body.revision or current.test_attempt != attempt:
            result = {"status": "superseded", "message": "配置已更改或删除，旧测试结果未写回。", "modelId": model_id}
        else:
            current.test_status = result["status"]
            current.tested_at = utcnow()
        receipt.response_status = 200
        receipt.response_body = result
        session.commit()
    return JSONResponse(content=result)


@router.get("/model-connection", operation_id="getModelConnection")
def get_connection(
    _principal=Depends(local_account),
    factory=Depends(get_session_factory),
    store=Depends(get_store),
) -> JSONResponse:
    return _get_settings_response(factory, _principal.principal_id, store)


@router.put("/model-connection", operation_id="putModelConnection")
def put_connection(
    body: ConnectionUpdate,
    request: Request,
    _principal=Depends(local_account),
    ctx=Depends(write_context),
    store=Depends(get_store),
) -> JSONResponse:
    return _put_slot_connection(slot="actor", body=body, request=request, ctx=ctx, store=store)


@router.delete("/model-connection", operation_id="deleteModelConnection", status_code=204)
def delete_model_connection(
    request: Request,
    _principal=Depends(local_account),
    ctx=Depends(write_context),
    store=Depends(get_store),
) -> Response:
    return _delete_slot_connection(slot="actor", request=request, ctx=ctx, store=store)


@router.post("/model-connection/test", operation_id="testModelConnection")
def test_connection(
    body: ConnectionTest,
    _principal=Depends(local_account),
    ctx=Depends(write_context),
    store=Depends(get_store),
    tester=Depends(get_tester),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    return _test_slot_connection(
        slot="actor", body=body, ctx=ctx, store=store, tester=tester, factory=factory
    )


@router.get("/model-connections", operation_id="getModelConnections")
def get_connections(
    _principal=Depends(local_account),
    factory=Depends(get_session_factory),
    store=Depends(get_store),
) -> JSONResponse:
    return _get_settings_response(factory, _principal.principal_id, store)


@router.put("/model-connections/{slot}", operation_id="putModelConnectionSlot")
def put_connection_slot(
    slot: str,
    body: ConnectionUpdate,
    request: Request,
    _principal=Depends(local_account),
    ctx=Depends(write_context),
    store=Depends(get_store),
) -> JSONResponse:
    return _put_slot_connection(slot=slot, body=body, request=request, ctx=ctx, store=store)


@router.delete("/model-connections/{slot}", operation_id="deleteModelConnectionSlot", status_code=204)
def delete_connection_slot(
    slot: str,
    request: Request,
    _principal=Depends(local_account),
    ctx=Depends(write_context),
    store=Depends(get_store),
) -> Response:
    return _delete_slot_connection(slot=slot, request=request, ctx=ctx, store=store)


@router.post("/model-connections/{slot}/test", operation_id="testModelConnectionSlot")
def test_connection_slot(
    slot: str,
    body: ConnectionTest,
    _principal=Depends(local_account),
    ctx=Depends(write_context),
    store=Depends(get_store),
    tester=Depends(get_tester),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    return _test_slot_connection(
        slot=slot, body=body, ctx=ctx, store=store, tester=tester, factory=factory
    )


@router.get("/model-connection/capabilities", operation_id="getModelConnectionCapabilities")
def get_model_connection_capabilities(
    principal: PrincipalContext = Depends(local_principal),
    factory=Depends(get_session_factory),
    store=Depends(get_store),
    resolver=Depends(get_provider_resolver),
) -> JSONResponse:
    with factory() as session:
        if principal.kind == "account":
            text_plan = career_followup.preview(
                session, principal.principal_id, principal.login_session.id, resolver,
            )
        else:
            text_plan = resolver.text_plan(session, principal_id=principal.principal_id)
        voice_caps = resolver.voice_capabilities(
            session, principal_id=principal.principal_id
        )
    return JSONResponse(
        status_code=200,
        content={
            "storageAvailable": bool(store.available),
            "voice_capabilities": voice_caps,
            "textProviders": {slot: text_plan[slot]["provider"] for slot in ("actor", "judge")},
            "textPlan": text_plan,
        },
    )
