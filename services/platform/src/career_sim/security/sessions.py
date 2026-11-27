"""会话令牌与 CSRF 原语（不依赖 FastAPI / Starlette）。

独立成模块的原因：``career_sim.usecases.identity`` 需要签发与哈希会话令牌，
而 ``career_sim.api.security`` 需要把它们写进 HTTP cookie。若用例层反向 import
``api.security``，会形成 ``api → routes → deps → usecases → api`` 的循环
（``career_sim.usecases.training`` 被先 import 时立刻炸）。依赖方向必须是
``HTTP → 用例 → 领域/安全原语``。

cookie 名与属性属于**冻结契约**，与 contracts/openapi/v1.json 的
info.description 一致，改动需同步契约。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

#: 主会话 cookie 名（契约冻结）。
SESSION_COOKIE = "session"

#: 兼容旧浏览器/代理的备用会话 cookie 名（同一令牌）。
SESSION_COOKIE_ALT = "career_sim_session"

#: CSRF cookie 名（可被前端读取，用于双提交）。
CSRF_COOKIE = "csrf_token"

#: CSRF 请求头名。
CSRF_HEADER = "X-CSRF-Token"

#: 账号会话绝对上限（登录轮换在此之后仍要求重新登录）。
ABSOLUTE_SESSION_HOURS = 24 * 30

#: 访客会话上限（契约：24 小时短期主体）。
GUEST_SESSION_HOURS = 24

#: 空闲超时。
IDLE_SESSION_HOURS = 12


def new_session_token() -> str:
    """生成高熵会话令牌（URL/header 安全）。"""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """服务端哈希：不明文存令牌。"""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def issue_csrf_token(session_token: str) -> str:
    """签发绑定当前会话的 CSRF token：``<seed>.<hmac(sessionTokenHash, seed)>``。

    **必须是确定性的**：``verify_csrf_token`` 只能看到客户端回带的 token 与
    当前会话令牌，因此签名必须能从 token 里自带的 seed 复算出来。
    曾把 seed 写成每次随机，结果验签永远不相等——所有写操作都被 403 挡下。
    """
    seed = secrets.token_hex(8)
    digest = _csrf_signature(session_token, seed)
    return f"{seed}.{digest}"


def verify_csrf_token(supplied: str, session_token: str) -> bool:
    """校验 CSRF token 是否绑定当前会话。"""
    if not supplied or "." not in supplied:
        return False
    seed, _, signature = supplied.partition(".")
    if not seed or not signature:
        return False
    return hmac.compare_digest(_csrf_signature(session_token, seed), signature)


def _csrf_signature(session_token: str, seed: str) -> str:
    return hmac.new(
        hash_token(session_token).encode("utf-8"),
        seed.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def absolute_expiry(principal_kind, now: datetime) -> datetime:
    """会话绝对上限：账号 30 天，访客 24 小时（契约：访客为短期主体）。"""
    hours = GUEST_SESSION_HOURS if principal_kind == "guest" else ABSOLUTE_SESSION_HOURS
    return now + timedelta(hours=hours)


def idle_expiry(now: datetime) -> datetime:
    return now + timedelta(hours=IDLE_SESSION_HOURS)


def guest_expiry(now: datetime) -> datetime:
    return now + timedelta(hours=GUEST_SESSION_HOURS)


def guest_alias() -> str:
    """访客化名：不含个人信息的可显示标识。"""
    stamp = datetime.now(UTC).strftime("%m%d")
    return f"访客-{stamp}-{secrets.token_hex(2)}"


@dataclass(frozen=True)
class CookieBundle:
    """一次签发产生的 cookie 内容与过期时间。"""

    session_token: str
    csrf_token: str
    expires_at: datetime


__all__ = [
    "ABSOLUTE_SESSION_HOURS",
    "CSRF_COOKIE",
    "CSRF_HEADER",
    "GUEST_SESSION_HOURS",
    "IDLE_SESSION_HOURS",
    "SESSION_COOKIE",
    "SESSION_COOKIE_ALT",
    "CookieBundle",
    "absolute_expiry",
    "guest_alias",
    "guest_expiry",
    "hash_token",
    "idle_expiry",
    "issue_csrf_token",
    "new_session_token",
    "verify_csrf_token",
]
