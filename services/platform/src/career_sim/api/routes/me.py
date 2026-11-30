"""本人信息与隐私路由：GET /me、PUT /me/consents/{purpose}、DELETE /me。

对应 contracts/openapi/v1.json 的 me(4) 操作。
回执都在会话关闭前构造完，避免 ORM detach 后懒加载失败。

注意：契约里这两个写操作只声明 ``Idempotency-Key``、**不要求 CSRF**
（它们只动本人数据，不凭 cookie 授权第三方动作），所以用
``session_write_context`` 而不是 ``write_context``。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from career_sim.api.deps import (
    PrincipalContext,
    current_principal,
    get_session_factory,
    require_csrf,
    session_write_context,
)
from career_sim.api.routes.byok import get_store, local_account
from career_sim.api.schemas import ConsentUpdateRequest
from career_sim.api.security import clear_auth_cookies
from career_sim.clock import utcnow
from career_sim.domain.models import Principal
from career_sim.enums import ConsentPurpose
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.usecases import identity
from career_sim.usecases.byok import connections_for, delete_connection

router = APIRouter(prefix="/me", tags=["me"])


def _load(session, principal: PrincipalContext) -> Principal:
    row = session.get(Principal, principal.principal_id)
    if row is None or row.disabled_at is not None:
        raise ApiError(E.UNAUTHENTICATED, "请先登录或使用访客会话。")
    return row


@router.get("", operation_id="getMe")
def get_me(
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """本人信息：身份、四项同意、留存默认值与删除状态。"""
    with factory() as session:
        payload = identity.me_payload(session, _load(session, principal))
    return JSONResponse(status_code=200, content=payload)


@router.put("/consents/{purpose}", operation_id="putMeConsent")
def put_consent(
    purpose: str,
    body: ConsentUpdateRequest,
    ctx=Depends(session_write_context),
) -> JSONResponse:
    """登记一条同意事件（授予或撤回），带告知版本。"""
    if ctx.replay is not None:
        return ctx.replay
    if purpose not in {item.value for item in ConsentPurpose}:
        raise ApiError(E.VALIDATION_FAILED, f"不支持的同意事项: {purpose}")
    now = utcnow()
    session = ctx.session
    payload = identity.update_consent(
        session,
        _load(session, ctx.principal),
        purpose=purpose,
        granted=body.granted,
        notice_version=body.noticeVersion,
        now=now,
    )

    response = JSONResponse(status_code=200, content=payload)
    ctx.remember(response)
    return response


@router.delete("", operation_id="deleteMe", status_code=202)
def delete_me(
    request: Request,
    ctx=Depends(session_write_context),
) -> JSONResponse:
    """账号级异步删除：立即隐藏、撤销令牌、取消未发布作业。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    if any(connections_for(session, ctx.principal.principal_id).values()):
        local_account(request, ctx.principal)
        require_csrf(request, ctx.principal)
        delete_connection(session, ctx.principal.principal_id, get_store(request))
    payload = identity.request_account_deletion(
        session, _load(session, ctx.principal), now=now
    )

    response = JSONResponse(status_code=202, content=payload)
    clear_auth_cookies(response)
    ctx.remember(response)
    return response


__all__ = ["router"]
