"""FastAPI 依赖注入：配置、引擎、会话、主体解析与写操作护栏。

契约口径（contracts/openapi/v1.json 的 parameters 与 info.description）：

- 会话 cookie（``session``，HttpOnly/Secure/SameSite=Lax）→ 服务端哈希比对；
- 写操作要求同源 ``Origin`` + ``X-CSRF-Token``（绑定当前会话的 HMAC token）；
- 所有创建/提交/重试/确认/删除携带 ``Idempotency-Key``；
  认证与权限检查后按「方法 + 规范路径」比对请求摘要，
  24h 内同键同内容返回原回执，同键不同内容 `409 IDEMPOTENCY_CONFLICT`；
- 对已有训练资源的写请求携带基于会话 `revision` 的 `If-Match`；
  同键重放优先于旧版本检查，新请求版本不符 `412 STALE_REVISION`，缺头 `428`。
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from fastapi import Depends, Request
from sqlalchemy import select, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from career_sim.api.idempotency import IDEMPOTENCY_TTL, claim_receipt
from career_sim.api.security import (
    CSRF_HEADER,
    is_same_origin,
    read_session_token,
    verify_csrf_token,
)
from career_sim.clock import utcnow
from career_sim.config import Settings
from career_sim.db import make_engine, make_session_factory
from career_sim.domain.models import (
    IdempotencyRecord,
    LoginSession,
    Principal,
    TrainingSession,
)
from career_sim.errors import ApiError, not_found
from career_sim.errors import ErrorCode as E
from career_sim.jobs.queue import JobQueue
from career_sim.security.sessions import hash_token, idle_expiry

# ---------------------------------------------------------------------------
# 基础设施依赖
# ---------------------------------------------------------------------------


def get_settings(request: Request) -> Settings:
    settings = getattr(request.app.state, "settings", None)
    if settings is None:
        settings = Settings.from_env()
        request.app.state.settings = settings
    return settings


def get_engine(request: Request) -> Engine:
    engine = getattr(request.app.state, "engine", None)
    if engine is None:
        engine = make_engine(get_settings(request).database_url)
        request.app.state.engine = engine
    return engine


def get_session_factory(request: Request) -> sessionmaker[Session]:
    factory = getattr(request.app.state, "session_factory", None)
    if factory is None:
        factory = make_session_factory(get_engine(request))
        request.app.state.session_factory = factory
    return factory


def get_session(
    factory: sessionmaker[Session] = Depends(get_session_factory),
) -> Iterator[Session]:
    session = factory()
    try:
        yield session
    finally:
        session.close()


def get_queue(factory: sessionmaker[Session] = Depends(get_session_factory)) -> JobQueue:
    return JobQueue(factory)


def get_credential_store(request: Request):
    from career_sim.providers.credentials import WindowsCredentialStore

    store = getattr(request.app.state, "credential_store", None)
    if store is None:
        store = WindowsCredentialStore()
        request.app.state.credential_store = store
    return store


def get_provider_resolver(request: Request):
    from career_sim.providers.resolver import ProviderResolver

    resolver = getattr(request.app.state, "provider_resolver", None)
    if resolver is None:
        resolver = ProviderResolver(
            get_settings(request),
            credential_store=get_credential_store(request),
        )
        request.app.state.provider_resolver = resolver
    return resolver


def database_ok(engine: Engine) -> bool:
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        return True
    except Exception:  # noqa: BLE001 - 就绪探测不泄露内部错误
        return False


# ---------------------------------------------------------------------------
# 主体解析
# ---------------------------------------------------------------------------


@dataclass
class PrincipalContext:
    """已认证主体：主体 + 会话 + 明文令牌（仅在本请求内存中使用）。"""

    principal: Principal
    login_session: LoginSession
    token: str

    @property
    def principal_id(self):
        return self.principal.id

    @property
    def kind(self) -> str:
        return self.principal.kind


def _unauthenticated() -> ApiError:
    return ApiError(E.UNAUTHENTICATED, "请先登录或使用访客会话。")


def lock_principal(
    session: Session, token: str, *, touch: bool = False
) -> PrincipalContext:
    """先锁主体再刷新认证状态，与 mutation/worker 的锁序保持一致。

    不能先 UPDATE 登录会话再等 Principal，否则会与删除的
    Principal → LoginSession 顺序成环。等待主体锁后再检查过期/撤销。
    """
    token_hash = hash_token(token)
    principal_id = session.execute(
        select(LoginSession.principal_id).where(LoginSession.token_hash == token_hash)
    ).scalar_one_or_none()
    if principal_id is None:
        raise _unauthenticated()
    principal = session.get(
        Principal, principal_id, with_for_update=True, populate_existing=True
    )
    if principal is None or principal.disabled_at is not None:
        raise _unauthenticated()
    now = utcnow()
    login_session = session.execute(
        select(LoginSession)
        .where(
            LoginSession.token_hash == token_hash,
            LoginSession.principal_id == principal.id,
            LoginSession.revoked_at.is_(None),
            LoginSession.absolute_expires_at > now,
            LoginSession.idle_expires_at > now,
        )
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if login_session is None:
        raise _unauthenticated()
    if touch:
        login_session.last_seen_at = now
        login_session.idle_expires_at = idle_expiry(now)
        principal.last_seen_at = now
    return PrincipalContext(principal=principal, login_session=login_session, token=token)


def current_principal(
    request: Request,
    factory: sessionmaker[Session] = Depends(get_session_factory),
) -> PrincipalContext:
    """从会话 cookie 解析主体；缺失/过期/撤销一律 401。"""
    token = read_session_token(request)
    if not token:
        raise _unauthenticated()
    with factory() as session:
        context = lock_principal(session, token, touch=True)
        # 同源窗口共享登录 cookie。旧页面不得读取另一账号的草稿或替它确认用量。
        expected = request.headers.get("X-Expected-Principal")
        if expected is not None and expected != str(context.principal_id):
            raise _unauthenticated()
        session.commit()
        return context


# ---------------------------------------------------------------------------
# 写操作护栏：CSRF + 幂等 + If-Match
# ---------------------------------------------------------------------------


def canonical_path(request: Request) -> str:
    """完整资源路径；UUID 别名映射到同一作用域，不依赖路由模板的前缀。"""
    # include_router 在部分 FastAPI 版本中保留相对 path_format；用实际路径
    # 保留 /api/v1 等前缀，只替换已匹配的 UUID 路径段，不改写相似子串。
    aliases: dict[str, str] = {}
    for name in ("sessionId", "turnId"):
        if name in request.path_params:
            value = str(request.path_params[name])
            try:
                aliases[value] = str(uuid.UUID(value))
            except (ValueError, TypeError, AttributeError):
                raise not_found() from None
    return "/".join(aliases.get(segment, segment) for segment in request.url.path.split("/"))


def request_digest(request: Request) -> str:
    """请求摘要：对原始请求体取 sha256（不重新序列化，避免键序差异）。"""
    body = getattr(request.state, "raw_body", b"") or b""
    return hashlib.sha256(body).hexdigest()


def require_csrf(request: Request, context: PrincipalContext) -> None:
    """写操作要求同源 Origin + 绑定当前会话的 CSRF token。"""
    if not is_same_origin(request):
        raise ApiError(E.CSRF_TOKEN_INVALID, "请求来源不受信任。")
    supplied = request.headers.get(CSRF_HEADER)
    if not supplied:
        raise ApiError(E.CSRF_TOKEN_INVALID, "缺少 CSRF token，请先获取 /auth/csrf。")
    if not verify_csrf_token(supplied, context.token):
        raise ApiError(E.CSRF_TOKEN_INVALID, "CSRF token 无效或已过期，请重新获取。")


def require_if_match(request: Request, expected_revision: int) -> int:
    """If-Match 乐观锁：缺头 428，版本不符 412。"""
    header = request.headers.get("If-Match")
    if not header:
        raise ApiError(E.IF_MATCH_REQUIRED, "缺少 If-Match；请带当前会话 revision 重试。")
    supplied = header.strip().strip('"').strip("'")
    try:
        revision = int(supplied)
    except ValueError:
        raise ApiError(E.STALE_REVISION, "If-Match 格式不正确，应为会话 revision。") from None
    if revision != int(expected_revision):
        raise ApiError(E.STALE_REVISION, "会话已被其他操作更新，请重新获取最新状态。")
    return revision


@dataclass
class WriteContext:
    """一次写请求的全部护栏状态。

    用法::

        ctx = Depends(write_context)
        if ctx.replay is not None:
            return ctx.replay
        ... 干活 ...
        response = JSONResponse(status_code=201, content=payload)
        ctx.remember(response)
        return response
    """

    request: Request
    principal: PrincipalContext
    session: Session
    queue: JobQueue
    idempotency_key: str
    digest: str
    record: IdempotencyRecord
    replay: Any = None
    _stored: bool = field(default=False, repr=False)

    @property
    def mutation_key(self) -> str:
        """本次有效期内的稳定操作 ID；TTL 换代后不复用业务 creation_key。"""
        return str(self.record.id)

    def owned_session(self, session_id: str) -> TrainingSession:
        """主体锁之后锁会话并刷新，再由路由检查 If-Match。

        锁保持到 remember() 提交；不同幂等键也不能越过过期 revision。
        worker/删除遵循同一个 Principal → TrainingSession → Job 顺序。
        """
        try:
            parsed = uuid.UUID(str(session_id))
        except (ValueError, TypeError, AttributeError):
            raise not_found() from None
        training = self.session.execute(
            select(TrainingSession)
            .where(
                TrainingSession.id == parsed,
                TrainingSession.principal_id == self.principal.principal_id,
                TrainingSession.deleted_at.is_(None),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        ).scalar_one_or_none()
        if training is None:
            raise not_found()
        return training

    def remember(self, response: Any) -> None:
        """同步提交业务和回执；失败会在依赖关闭 session 时一起回滚。

        路由/usecase 必须复用 ctx.session，不能自行 commit 或另开 session。
        不把 commit 放到 yield 依赖的 teardown，以免响应发出后才提交失败。
        """
        if self._stored:
            return
        body = getattr(response, "body", b"") or b""
        payload = json.loads(body.decode("utf-8")) if body else {}
        if not isinstance(payload, dict):
            raise TypeError("Idempotent mutation receipts must be JSON objects")
        self.record.response_status = int(getattr(response, "status_code", 200))
        self.record.response_body = payload
        self.record.expires_at = utcnow() + IDEMPOTENCY_TTL
        self.session.commit()
        self._stored = True


def _build_write_context(
    request: Request,
    principal: PrincipalContext,
    session: Session,
    queue: JobQueue,
    *,
    with_csrf: bool,
) -> WriteContext:
    """写操作护栏：CSRF（可选）→ 幂等键 → 幂等重放判定。

    顺序很重要：先认证、再 CSRF、最后才比对幂等
    （契约：「在主体认证和权限检查后，按方法/规范路径比对请求摘要」）。

    ``with_csrf`` 的区别来自契约本身：``/sessions/*`` 的写操作声明了
    ``CsrfHeader``，而 ``/auth/logout``、``/me``、``/me/consents/{purpose}``
    只声明 ``Idempotency-Key``——它们或凭凭证、或只动本人数据，
    契约不为它们要求 CSRF。照契约来，不自行加码。
    """
    if with_csrf:
        require_csrf(request, principal)

    key = request.headers.get("Idempotency-Key")
    if not key or len(key) < 8 or len(key) > 128:
        raise ApiError(
            E.IDEMPOTENCY_KEY_REQUIRED,
            "缺少有效的 Idempotency-Key（8–128 字符）。",
        )
    digest = request_digest(request)
    method = request.method.upper()
    path = canonical_path(request)
    if len(path) > 256:
        raise ApiError(E.VALIDATION_FAILED, "请求资源路径过长。")

    # 认证依赖已关闭自己的 session；不能拿 detached principal 的状态充当
    # mutation 事务护栏。重新锁定/刷新，并检查等待期间的禁用与令牌撤销。
    locked_principal = lock_principal(session, principal.token)
    if locked_principal.principal_id != principal.principal_id:
        raise _unauthenticated()
    if getattr(request.scope.get("route"), "operation_id", None) == "postAuthLogout":
        # logout 的目标是当前登录会话；同一主体再次登录后不能重放旧令牌的注销。
        # 按路由身份判定，避免反代/挂载前缀改变完整路径后漏掉登录会话作用域。
        path = f"{path}/sessions/{locked_principal.login_session.id}"
    record, replay = claim_receipt(
        session,
        principal_id=locked_principal.principal_id,
        method=method,
        path=path,
        key=key,
        digest=digest,
    )
    return WriteContext(
        request=request,
        principal=locked_principal,
        session=session,
        queue=queue,
        idempotency_key=key,
        digest=digest,
        record=record,
        replay=replay,
    )


def write_context(
    request: Request,
    principal: PrincipalContext = Depends(current_principal),
    factory: sessionmaker[Session] = Depends(get_session_factory),
    queue: JobQueue = Depends(get_queue),
) -> Iterator[WriteContext]:
    """训练写事务：CSRF + 幂等；异常/未记回执时关闭 session 自动回滚。"""
    with factory() as session:
        yield _build_write_context(request, principal, session, queue, with_csrf=True)


def session_write_context(
    request: Request,
    principal: PrincipalContext = Depends(current_principal),
    factory: sessionmaker[Session] = Depends(get_session_factory),
    queue: JobQueue = Depends(get_queue),
) -> Iterator[WriteContext]:
    """本人数据写事务：仅幂等；锁和回执与业务共享同一个 session。"""
    with factory() as session:
        yield _build_write_context(request, principal, session, queue, with_csrf=False)


__all__ = [
    "IDEMPOTENCY_TTL",
    "PrincipalContext",
    "WriteContext",
    "canonical_path",
    "current_principal",
    "database_ok",
    "get_credential_store",
    "get_engine",
    "get_provider_resolver",
    "get_queue",
    "get_session",
    "get_session_factory",
    "get_settings",
    "lock_principal",
    "request_digest",
    "require_csrf",
    "require_if_match",
    "session_write_context",
    "write_context",
]
