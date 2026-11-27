"""HTTP 层安全辅助：会话 cookie 的读写与 CSRF 双提交校验。

契约口径（contracts/openapi/v1.json 的 ``securitySchemes`` 与
docs/domain-and-api.md §4 约定段）：

- 同源 HTTPS + ``HttpOnly / Secure / SameSite=Lax`` 不透明会话 cookie；
- 服务端只存令牌**哈希**，登录时轮换，注销/删除即撤销；
- 写操作要求同源 ``Origin`` 与绑定浏览器会话的 CSRF token
  （``GET /auth/csrf`` 获取，``X-CSRF-Token`` 头回带）。

CSRF 采用「绑定会话的 HMAC token + 双提交 cookie」：
token = ``<random>.<hmac(sessionTokenHash, random)>``。
服务端能用当前会话的令牌哈希独立验真，因此 token 与具体会话绑定，
不依赖任何额外表；会话轮换后旧 token 自动失效。

cookie 名沿用契约里的 ``session``；``csrf_token`` 供前端读取后回带头部
（因此**不能**设 HttpOnly）。为了兼容可能的命名调整，读取时同时接受
``career_sim_session``。

**令牌与哈希原语在 ``career_sim.security.sessions``**（不 import FastAPI）。
用例层也要签发令牌，若那些原语放在本模块，会形成
``api → routes → deps → usecases → api`` 的循环导入。
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal
from urllib.parse import urlparse

from fastapi import Request, Response

from career_sim.security.sessions import (
    CSRF_COOKIE,
    CSRF_HEADER,
    SESSION_COOKIE,
    SESSION_COOKIE_ALT,
    CookieBundle,
    absolute_expiry,
    guest_alias,
    guest_expiry,
    hash_token,
    idle_expiry,
    issue_csrf_token,
    new_session_token,
    verify_csrf_token,
)

#: 会话 cookie 属性（契约：HttpOnly + Secure + SameSite=Lax）。
#: 故意不用 dict + ``**kwargs`` 展开：``set_cookie`` 的关键字参数类型不同
#: （max_age 是 int、samesite 是字面量），mypy 会把 ``**dict[str, object]`` 判为不兼容。
COOKIE_PATH = "/"
COOKIE_SAMESITE: Literal["lax", "strict", "none"] = "lax"


def read_session_token(request: Request) -> str | None:
    """从 cookie 读会话令牌（主 cookie 优先，备用 cookie 兜底）。"""
    token = request.cookies.get(SESSION_COOKIE) or request.cookies.get(SESSION_COOKIE_ALT)
    return token or None


def is_same_origin(request: Request) -> bool:
    """同源校验：Origin/Referer 的 host 必须与当前 host 一致。

    没有 Origin 也没有 Referer 时视为同源（curl / 服务端调用）。
    """
    origin = request.headers.get("origin")
    if origin:
        return urlparse(origin).netloc == request.url.netloc
    referer = request.headers.get("referer")
    if referer:
        return urlparse(referer).netloc == request.url.netloc
    return True


def apply_auth_cookies(response: Response, bundle: CookieBundle, *, secure: bool) -> None:
    """写入会话 cookie（HttpOnly）与 CSRF cookie（可被前端读取）。

    不用 ``**kwargs`` 传 cookie 属性：``set_cookie`` 的关键字参数类型不同
    （max_age 是 int、samesite 是字面量），mypy 会判不兼容。
    """
    max_age = max(
        60,
        int((bundle.expires_at - datetime.now(tz=bundle.expires_at.tzinfo)).total_seconds()),
    )
    response.set_cookie(
        SESSION_COOKIE,
        bundle.session_token,
        max_age=max_age,
        path=COOKIE_PATH,
        secure=secure,
        httponly=True,
        samesite=COOKIE_SAMESITE,
    )
    response.set_cookie(
        SESSION_COOKIE_ALT,
        bundle.session_token,
        max_age=max_age,
        path=COOKIE_PATH,
        secure=secure,
        httponly=True,
        samesite=COOKIE_SAMESITE,
    )
    response.set_cookie(
        CSRF_COOKIE,
        bundle.csrf_token,
        max_age=max_age,
        path=COOKIE_PATH,
        secure=secure,
        httponly=False,
        samesite=COOKIE_SAMESITE,
    )


def clear_auth_cookies(response: Response) -> None:
    for name in (SESSION_COOKIE, SESSION_COOKIE_ALT, CSRF_COOKIE):
        response.delete_cookie(name, path="/")


__all__ = [
    "CSRF_COOKIE",
    "CSRF_HEADER",
    "SESSION_COOKIE",
    "SESSION_COOKIE_ALT",
    "CookieBundle",
    "absolute_expiry",
    "apply_auth_cookies",
    "clear_auth_cookies",
    "guest_alias",
    "guest_expiry",
    "hash_token",
    "idle_expiry",
    "issue_csrf_token",
    "is_same_origin",
    "new_session_token",
    "read_session_token",
    "verify_csrf_token",
]
