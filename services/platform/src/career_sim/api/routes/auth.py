"""认证路由：CSRF、注册、登录、访客、注销。

对应 contracts/openapi/v1.json 的 auth(5) 操作。
客户端不传 ``ownerId`` 或角色——主体由服务端签发（§1 不变量 2）。

注意：所有回执都在**会话关闭前**构造完——ORM 实例一旦 detach，
``principal.account`` 之类的懒加载关系就会抛 DetachedInstanceError。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from career_sim.api.deps import (
    WriteContext,
    get_session_factory,
    lock_principal,
    session_write_context,
)
from career_sim.api.schemas import GuestRequest, LoginRequest, RegisterRequest
from career_sim.api.security import (
    apply_auth_cookies,
    clear_auth_cookies,
    issue_csrf_token,
    read_session_token,
)
from career_sim.clock import utcnow
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.usecases import identity

router = APIRouter(prefix="/auth", tags=["auth"])

AUTH_SESSION_STATUS_URL = "/api/v1/me"


def _secure(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("X-Forwarded-Proto") == "https"


def _iso(value) -> str:
    return value.isoformat(timespec="seconds").replace("+00:00", "Z")


def _optional_session(session, token):
    if not token:
        return None
    try:
        return lock_principal(session, token, touch=True).login_session
    except ApiError as exc:
        if exc.code != E.UNAUTHENTICATED:
            raise
        return None


def _auth_payload(outcome: identity.AuthOutcome) -> dict:
    return {
        "id": str(outcome.principal.id),
        "kind": outcome.principal.kind,
        "handle": identity.handle_for(outcome.principal),
        "state": "active",
        "revision": int(outcome.principal.revision),
        "statusUrl": AUTH_SESSION_STATUS_URL,
        "expiresAt": _iso(outcome.expires_at),
    }


@router.get("/csrf", operation_id="getAuthCsrf")
def get_csrf(
    request: Request,
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """初始化 CSRF：确保浏览器有一个临时会话，并下发绑定该会话的 token。"""
    now = utcnow()
    token = read_session_token(request)
    with factory() as session:
        login_session = _optional_session(session, token)
        new_bundle = None
        if login_session is None or not token:
            # 没有有效会话：签发一个临时浏览器会话（guest 主体）。
            outcome = identity.guest(session, display_alias=None, now=now)
            login_session = outcome.login_session
            token = outcome.session_token
            new_bundle = outcome.cookie_bundle
            session.commit()

        csrf = issue_csrf_token(token)
        login_session.csrf_token_hash = identity.hash_token(csrf)
        session.commit()
        payload = {
            "csrfToken": csrf,
            "headerName": "X-CSRF-Token",
            "expiresAt": _iso(login_session.idle_expires_at),
        }

    response = JSONResponse(status_code=200, content=payload)
    if new_bundle is not None:
        apply_auth_cookies(response, new_bundle, secure=_secure(request))
    return response


@router.post("/register", operation_id="postAuthRegister", status_code=201)
def post_register(
    body: RegisterRequest,
    request: Request,
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """注册：自选账号名 + 口令即开账号；登录时轮换会话令牌。"""
    now = utcnow()
    with factory() as session:
        outcome = identity.register(
            session,
            handle=body.handle,
            password=body.password,
            now=now,
        )
        # 撤销该浏览器此前的临时会话（若有），避免残留。
        previous = read_session_token(request)
        if previous:
            previous_session = _optional_session(session, previous)
            if (
                previous_session is not None
                and previous_session.principal_id != outcome.principal.id
            ):
                identity.logout(session, previous_session, now=now)
        payload = _auth_payload(outcome)
        bundle = outcome.cookie_bundle
        try:
            session.commit()
        except IntegrityError as exc:
            session.rollback()
            msg = str(getattr(exc, "orig", exc)).lower()
            handle_norm = body.handle.strip().lower()
            from career_sim.domain.models import Account

            if (
                "handle" in msg
                or session.execute(
                    select(Account.id).where(Account.handle_norm == handle_norm)
                ).scalar_one_or_none()
                is not None
            ):
                raise identity.IdentityError(
                    E.HANDLE_TAKEN, "该账号名已被使用，请换一个"
                ) from None
            raise

    response = JSONResponse(status_code=201, content=payload)
    apply_auth_cookies(response, bundle, secure=_secure(request))
    return response


@router.post("/login", operation_id="postAuthLogin")
def post_login(
    body: LoginRequest,
    request: Request,
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """登录：账号名 + 口令；失败统一 401，不区分账号是否存在。"""
    now = utcnow()
    with factory() as session:
        outcome = identity.login(
            session, handle=body.handle, password=body.password, now=now
        )
        payload = _auth_payload(outcome)
        bundle = outcome.cookie_bundle
        session.commit()

    response = JSONResponse(status_code=200, content=payload)
    apply_auth_cookies(response, bundle, secure=_secure(request))
    return response


@router.post("/guest", operation_id="postAuthGuest", status_code=201)
def post_guest(
    body: GuestRequest,
    request: Request,
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """访客会话：24 小时短期主体，无跨设备历史。"""
    now = utcnow()
    with factory() as session:
        outcome = identity.guest(session, display_alias=body.displayAlias, now=now)
        payload = _auth_payload(outcome)
        bundle = outcome.cookie_bundle
        session.commit()

    response = JSONResponse(status_code=201, content=payload)
    apply_auth_cookies(response, bundle, secure=_secure(request))
    return response


@router.post("/logout", operation_id="postAuthLogout", status_code=204)
def post_logout(
    request: Request,
    ctx: WriteContext = Depends(session_write_context),
) -> Response:
    """注销：撤销当前会话令牌。

    契约只为注销声明 ``Idempotency-Key``（无 CsrfHeader）——它撤销的是
    **自己**的会话，不构成跨站动作，因此不走 CSRF 护栏。
    """
    if ctx.replay is not None:
        clear_auth_cookies(ctx.replay)
        return ctx.replay
    now = utcnow()
    identity.logout(ctx.session, ctx.principal.login_session, now=now)
    response = Response(status_code=204)
    clear_auth_cookies(response)
    ctx.remember(response)
    return response


__all__ = ["router"]
