"""本机 ChatGPT 订阅授权。只使用本应用发起的公开客户端授权，不读取其他客户端。

https://developers.openai.com/siwc/token-sharing-open-source/sign-in
https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import HTTPException, HTTPSConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from filelock import FileLock

from career_sim.desktop import DEFAULT_APP_ID
from career_sim.providers.chatgpt_network import plan_tunnel

_ISSUER = "https://auth.openai.com"
_AUTHORIZE = _ISSUER + "/api/accounts/authorize"
_TOKEN = _ISSUER + "/api/accounts/oauth/token"
_REVOKE = _ISSUER + "/api/accounts/oauth/revoke"
_JWKS = _ISSUER + "/.well-known/jwks.json"
_RESOURCE = "https://api.openai.com/v1"
_MODELS = _RESOURCE + "/models"
_DYNAMIC = "dynamic_agent_client"
_PLAN = "chatgpt.tokens.use.direct"
_SCOPE = "openid profile email offline_access resource.invoke " + _PLAN
_CALLBACK = "/auth/callback"
_STORE_ERROR = "无法访问本机安全存储，请使用原 Windows 用户重新打开应用。"
_LOGIN_ERROR = "请重新登录 ChatGPT 并授权使用订阅。"
_GRANT_ERROR = "当前授权不含订阅使用权限，请在 ChatGPT 中确认授权。"
_IDENTITY_ERROR = "无法验证 ChatGPT 账号身份，请重新登录。"
_REVOKE_ERROR = "已在本机退出，未能确认远端撤销。请在 ChatGPT 设置中检查此应用的访问权限。"
_TERMINAL = {"invalid_grant", "invalid_refresh_token", "token_expired", "refresh_token_expired",
             "refresh_token_invalidated", "refresh_token_reused"}
_Record = dict[str, Any]


class ChatGPTError(Exception):
    """可由 UI 原样展示的错误，禁止拼接网络、文件、回调或供应商原文。"""


class _RequestError(ChatGPTError):
    def __init__(self, code: str = "temporary") -> None:
        self.code = code
        super().__init__("暂时无法连接 ChatGPT，请稍后重试。" if code == "temporary"
                         else "ChatGPT 未接受当前请求，请检查授权和订阅可用性。")


def _request(endpoint: str, *, form: dict[str, str] | None = None, bearer: str | None = None) -> _Record:
    """固定 HTTPS 端点，不跟随重定向、不记录授权信息。"""
    if (endpoint not in {_TOKEN, _REVOKE, _MODELS, _JWKS}
            or bool(bearer) != (endpoint == _MODELS)
            or bool(form) != (endpoint in {_TOKEN, _REVOKE})):
        raise ChatGPTError("无效的 ChatGPT 服务地址。")
    url = urlsplit(endpoint)
    tunnel = plan_tunnel(url.netloc)
    client = (tunnel.connection(url.netloc, timeout=10) if tunnel
              else HTTPSConnection(url.netloc, timeout=10))
    headers = {"Accept": "application/json"}
    if form:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    try:
        client.request("POST" if form else "GET", url.path, urlencode(form) if form else None, headers)
        response = client.getresponse()
        limit = 2 * 1024 * 1024
        data = response.read(limit + 1)
        if len(data) > limit or response.status >= 500:
            raise _RequestError()
        if endpoint == _REVOKE and response.status == 200:
            return {}
        payload = json.loads(data)
        if not isinstance(payload, dict):
            raise _RequestError()
        if response.status != 200:
            error = payload.get("error")
            code = error.get("code") if isinstance(error, dict) else error
            raise _RequestError(code if isinstance(code, str) and code in _TERMINAL else "rejected")
        return payload
    except (OSError, HTTPException, ValueError, RecursionError):
        raise _RequestError() from None
    finally:
        client.close()


def _available() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import win32crypt

        return bool(win32crypt.CryptProtectData and win32crypt.CryptUnprotectData)
    except (ImportError, OSError):
        return False


def _root() -> Path:
    override = os.environ.get("CAREER_SIM_DATA_DIR")
    if override:
        base = Path(override)
    elif os.environ.get("LOCALAPPDATA"):
        base = Path(os.environ["LOCALAPPDATA"]) / DEFAULT_APP_ID
    else:
        raise ChatGPTError(_STORE_ERROR)
    if not base.is_absolute():
        raise ChatGPTError(_STORE_ERROR)
    return base / "chatgpt"


def _atomic(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except OSError:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _host_id() -> str:
    root = _root()
    path = root / "host-id"
    with FileLock(str(root / "host.lock"), timeout=5):
        if not path.exists():
            _atomic(path, uuid.uuid4().urn.encode("ascii"))
        return uuid.UUID(path.read_text(encoding="ascii")).urn


def _save(principal: uuid.UUID, state: _Record) -> None:
    try:
        import win32crypt

        raw = json.dumps(state, separators=(",", ":"), allow_nan=False).encode()
        # 当前 Windows 用户 DPAPI + 本地账号熵；不设置 CRYPTPROTECT_LOCAL_MACHINE。
        sealed = win32crypt.CryptProtectData(raw, "career-sim", principal.bytes, None, None, 1)
        _atomic(_root() / f"{principal.hex}.bin", sealed)
    except Exception:
        raise ChatGPTError(_STORE_ERROR) from None


@contextmanager
def _locked(
    principal: uuid.UUID, *, deleting: bool = False, inspect_only: bool = False,
) -> Iterator[_Record]:
    """API 与 worker 共用同一锁，串行执行读取、令牌轮替和原子落盘。"""
    if not _available():
        raise ChatGPTError(_STORE_ERROR)
    try:
        import win32crypt

        root = _root()
        path = root / f"{principal.hex}.bin"
        state: _Record = {"accounts": {}, "active": None}
        if inspect_only:
            # 个人从未使用过套餐时，查询可用性不应创建目录或锁，也不能影响其他服务。
            # 只有明确缺失可以视为空账号。权限或 I/O 错误仍按存储故障处理。
            try:
                path.stat()
            except FileNotFoundError:
                yield state
                return
        else:
            root.mkdir(parents=True, exist_ok=True)
        with FileLock(str(root / f"{principal.hex}.lock"), timeout=25):
            if path.exists():
                try:
                    _, data = win32crypt.CryptUnprotectData(path.read_bytes(), principal.bytes, None, None, 1)
                    state = json.loads(data)
                except Exception:
                    # 删除账号时即便本机凭据已损坏，也必须移除本地密文。
                    if not deleting:
                        raise ChatGPTError(_STORE_ERROR) from None
            yield state
    except ChatGPTError:
        raise
    except Exception:
        raise ChatGPTError(_STORE_ERROR) from None


def _challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")


def _verify(token: str, client_id: str, nonce: str, *, renewal: bool = False) -> _Record:
    try:
        header = jwt.get_unverified_header(token)
        kid = header["kid"]
        if not isinstance(kid, str) or not kid or header["alg"] != "RS256":
            raise ChatGPTError(_IDENTITY_ERROR)
        keys = jwt.PyJWKSet.from_dict(_request(_JWKS))
        key = keys[kid]
        if key.key_type != "RSA" or key.public_key_use not in (None, "sig"):
            raise ChatGPTError(_IDENTITY_ERROR)
        claims = jwt.decode(
            token, key.key, algorithms=["RS256"], issuer=_ISSUER, audience=client_id,
            options={"require": ["exp", "aud", "iss", "sub"]},
        )
        if not claims.get("sub") or claims.get("azp", client_id) != client_id:
            raise ChatGPTError(_IDENTITY_ERROR)
        if (not renewal or "nonce" in claims) and claims.get("nonce") != nonce:
            raise ChatGPTError(_IDENTITY_ERROR)
        return claims
    except ChatGPTError:
        raise
    except (jwt.PyJWTError, ValueError, KeyError, TypeError, AttributeError, OverflowError):
        raise ChatGPTError(_IDENTITY_ERROR) from None


def _credentials(response: _Record, account: _Record, *, renewal: bool = False) -> _Record:
    token = response.get("access_token")
    ttl = response.get("expires_in")
    refresh = response.get("refresh_token")
    if (not isinstance(token, str) or not token or type(ttl) is not int or ttl <= 0
            or str(response.get("token_type", "")).lower() != "bearer"
            or (renewal and not refresh) or (refresh and not isinstance(refresh, str))):
        raise ChatGPTError(_LOGIN_ERROR)
    identity = response.get("id_token")
    updated = dict(account)
    if identity or not renewal:
        if not isinstance(identity, str):
            raise ChatGPTError(_IDENTITY_ERROR)
        claims = _verify(identity, account["client"], account["nonce"], renewal=renewal)
        if account.get("subject", claims["sub"]) != claims["sub"]:
            raise ChatGPTError("登录的 ChatGPT 账号与已保存的账号不同，请使用添加账号。")
        email = claims.get("email")
        updated.update(subject=claims["sub"], id_token=identity)
        if isinstance(email, str):
            updated["email"] = email
    scope = response.get("scope", account.get("scope", "") if renewal else "")
    updated.update(access=token, refresh=refresh, expires=time.time() + ttl,
                   scope=scope if isinstance(scope, str) else "")
    earliest = response.get("earliest_refresh_at")
    updated["earliest"] = earliest if isinstance(earliest, float | int) else 0
    if not _sharing(updated):
        updated.update(enabled=False, models=[], model=None)
    return updated


def _sharing(account: _Record) -> bool:
    return bool(account.get("access") and {_PLAN, "resource.invoke"} <= set(account.get("scope", "").split()))


def _clear(account: _Record) -> None:
    for key in list(account):
        if key not in {"email", "subject", "client"}:
            del account[key]


def _usable_token(principal: uuid.UUID, state: _Record, account: _Record) -> str:
    if not account.get("access"):
        raise ChatGPTError(_LOGIN_ERROR)
    if not _sharing(account):
        raise ChatGPTError(_GRANT_ERROR)
    now = time.time()
    if now + 90 >= account["expires"] and now >= account["earliest"] and account.get("refresh"):
        try:
            response = _request(_TOKEN, form={
                "grant_type": "refresh_token", "refresh_token": account["refresh"],
                "client_id": account["client"], "resource": _RESOURCE,
            })
        except _RequestError as exc:
            if exc.code not in _TERMINAL:
                raise
            _clear(account)
            _save(principal, state)
            raise ChatGPTError(_LOGIN_ERROR) from None
        account.update(_credentials(response, account, renewal=True))
        _save(principal, state)
        if not _sharing(account):
            raise ChatGPTError(_GRANT_ERROR)
    if now >= account["expires"]:
        raise ChatGPTError(_LOGIN_ERROR)
    return str(account["access"])


def _discover(token: str) -> list[dict[str, str]]:
    rows = _request(_MODELS, bearer=token).get("models")
    if not isinstance(rows, list):
        raise ChatGPTError("ChatGPT 未返回可用模型列表，请稍后刷新。")
    models: dict[str, str] = {}
    for item in rows:
        if not isinstance(item, dict) or item.get("visibility") != "list":
            continue
        slug, label = item.get("slug"), item.get("display_name")
        if isinstance(slug, str) and 0 < len(slug) <= 128 and slug.isprintable():
            models[slug] = label if isinstance(label, str) and label else slug
    return [{"id": key, "name": label} for key, label in models.items()]


def _set_models(account: _Record, models: list[dict[str, str]]) -> None:
    account["models"] = models
    if not any(item["id"] == account.get("model") for item in models):
        if account.get("model") is not None:
            # 旧任务不能在用户启用替代模型后沿用原来的冻结连接。
            account["connection"] = str(uuid.uuid4())
        account.update(model=models[0]["id"] if models else None, enabled=False)


_pending: dict[uuid.UUID, threading.Event] = {}
_errors: dict[uuid.UUID, str] = {}
_retry_client: dict[uuid.UUID, str] = {}
_guard = threading.RLock()


def status(principal_id: uuid.UUID) -> _Record:
    result: _Record = {
        "available": _available(), "connected": False, "enabled": False, "sharing": False,
        "email": None, "modelId": None, "models": [], "connectionId": None,
        "registrations": [], "activeRegistrationId": None, "pending": False, "error": None,
    }
    if not result["available"]:
        return result
    try:
        with _locked(principal_id, inspect_only=True) as state:
            accounts = state["accounts"]
            active = state["active"]
            account = accounts.get(active, {})
            connected = bool(account.get("access") and
                             (account.get("refresh") or account.get("expires", 0) > time.time()))
            sharing = connected and _sharing(account)
            result.update(
                connected=connected, sharing=sharing, enabled=sharing and bool(account.get("enabled")),
                email=account.get("email"), modelId=account.get("model"),
                connectionId=account.get("connection"), models=account.get("models", []),
                registrations=[{"id": key, "email": entry.get("email")} for key, entry in accounts.items()],
                activeRegistrationId=active,
            )
        with _guard:
            result.update(pending=principal_id in _pending, error=_errors.get(principal_id))
    except ChatGPTError as exc:
        result.update(available=False, error=str(exc))
    return result


def configure(principal_id: uuid.UUID, model_id: str, enabled: bool) -> None:
    with _locked(principal_id) as state:
        account = state["accounts"].get(state["active"], {})
        if enabled:
            if not _sharing(account):
                raise ChatGPTError(_GRANT_ERROR)
            if not any(model["id"] == model_id for model in account.get("models", [])):
                raise ChatGPTError("请选择当前订阅可用的模型，或刷新模型列表。")
            if model_id != account.get("model"):
                account.update(model=model_id, connection=str(uuid.uuid4()))
        account["enabled"] = enabled
        _save(principal_id, state)
        with _guard:
            _errors.pop(principal_id, None)


def refresh_models(principal_id: uuid.UUID) -> None:
    with _locked(principal_id) as state:
        account = state["accounts"].get(state["active"], {})
        token = _usable_token(principal_id, state, account)
        _set_models(account, _discover(token))
        _save(principal_id, state)
        with _guard:
            _errors.pop(principal_id, None)


def access_token(principal_id: uuid.UUID, connection_id: str) -> str:
    """仅供执行本次任务的服务端 worker 使用，不得返回给浏览器。"""
    with _locked(principal_id) as state:
        account = state["accounts"].get(state["active"], {})
        if not connection_id or connection_id != account.get("connection") or not account.get("enabled"):
            raise ChatGPTError("ChatGPT 连接已变更或停用，请检查账号设置。")
        return _usable_token(principal_id, state, account)


def probe(
    principal_id: uuid.UUID, *, registration_id: str, connection_id: str, model_id: str,
) -> int:
    """只测试用户确认时已启用的账号和模型，禁止代用其他账号、模型或 API Key。"""
    from career_sim.providers.openai_compatible import probe_chatgpt_plan

    with _locked(principal_id) as state:
        account = state["accounts"].get(state["active"], {})
        with _guard:
            pending = principal_id in _pending
        if (pending or not account.get("enabled") or state["active"] != registration_id
                or account.get("connection") != connection_id or account.get("model") != model_id
                or not any(item.get("id") == model_id for item in account.get("models", []))):
            raise ChatGPTError("账号或模型已更改，请刷新连接状态再确认测试。")
        token = _usable_token(principal_id, state, account)
    return probe_chatgpt_plan(model_id, token)


def _launch_browser(url: str) -> None:
    # 仅由用户显式点击登录触发。在 Windows 上调用默认浏览器，不经命令解释器。
    os.startfile(url)


class _Callback(HTTPServer):
    allow_reuse_address = False
    timeout = 0.25
    expected_state: str
    result: dict[str, str] | None = None

    def handle_error(self, request: Any, client_address: Any) -> None:
        # 禁止默认错误处理输出含授权参数的请求行。
        return


class _Handler(BaseHTTPRequestHandler):
    server: _Callback

    def setup(self) -> None:
        self.request.settimeout(2)
        super().setup()

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        try:
            url = urlsplit(self.path)
            params = parse_qs(url.query, keep_blank_values=True, max_num_fields=24)
            if (url.path != _CALLBACK or url.netloc or url.scheme
                    or self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}"
                    or any(len(values) != 1 for values in params.values())
                    or not secrets.compare_digest(params.get("state", [""])[0].encode(),
                                                  self.server.expected_state.encode())):
                raise ValueError
            self.server.result = {key: values[0] for key, values in params.items()}
        except ValueError:
            self.send_error(400)
            return
        body = "已收到授权结果。请关闭本页，回到职业情境模拟平台查看登录状态。".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _authorize(
    principal: uuid.UUID, listener: _Callback, stopped: threading.Event,
    registration: str, account: _Record, params: dict[str, str], verifier: str,
) -> None:
    failure: str | None = None
    client_id: str | None = None
    try:
        deadline = time.monotonic() + 300
        with listener:
            while not stopped.is_set() and not listener.result and time.monotonic() < deadline:
                listener.handle_request()
        if stopped.is_set():
            return
        callback = listener.result
        if not callback:
            raise ChatGPTError("登录等待已超时，请重新开始。")
        if "error" in callback:
            raise ChatGPTError("未完成 ChatGPT 授权，原有设置保持不变。")
        client_id = callback.get("client_id", account.get("client"))
        if (not client_id or client_id == _DYNAMIC or not callback.get("code")
                or callback.get("iss", _ISSUER) != _ISSUER
                or client_id != account.get("client", client_id)):
            raise ChatGPTError(_IDENTITY_ERROR)
        response = _request(_TOKEN, form={
            "grant_type": "authorization_code", "client_id": client_id, "code": callback["code"],
            "code_verifier": verifier, "redirect_uri": params["redirect_uri"], "resource": _RESOURCE,
        })
        if stopped.is_set():
            return
        account.update(client=client_id, nonce=params["nonce"], enabled=False,
                       connection=str(uuid.uuid4()))
        updated = _credentials(response, account)
        if _sharing(updated) and not stopped.is_set():
            try:
                _set_models(updated, _discover(updated["access"]))
            except ChatGPTError:
                updated.update(models=[], model=None)
                failure = "已登录 ChatGPT，暂时无法获取订阅模型，请刷新模型列表。"
        with _locked(principal) as state, _guard:
            if stopped.is_set() or _pending.get(principal) is not stopped:
                return
            if any(key != registration and row["client"] == client_id
                   for key, row in state["accounts"].items()):
                raise ChatGPTError("此 ChatGPT 注册已存在，请选择已保存的账号登录。")
            state["accounts"][registration] = updated
            state["active"] = registration
            _save(principal, state)
    except _RequestError as exc:
        if exc.code == "invalid_grant":
            # 不复用过期授权码。首次交换失败仅保留本次签发的客户端标识，
            # 直到用户重新发起注册。未经验证的身份不得成为已保存的账号。
            with _guard:
                if client_id and _pending.get(principal) is stopped and "subject" not in account:
                    _retry_client[principal] = client_id
            failure = "登录授权码已失效，请重新登录 ChatGPT。"
        else:
            failure = str(exc)
    except ChatGPTError as exc:
        failure = str(exc)
    except Exception:
        failure = "ChatGPT 登录未完成，请重新登录。"
    finally:
        with _guard:
            if _pending.get(principal) is stopped:
                del _pending[principal]
                if failure:
                    _errors[principal] = failure


def login(
    principal_id: uuid.UUID, *, registration_id: str | None = None, new_account: bool = False,
) -> None:
    """首次动态注册，之后复用用户选择的注册。新身份验证通过前不替换当前连接。"""
    with _locked(principal_id) as state:
        if new_account and registration_id:
            raise ChatGPTError("请选择已保存的账号，或添加新账号。")
        selected = None if new_account else registration_id or state["active"]
        if selected and selected not in state["accounts"]:
            raise ChatGPTError("未找到当前用户的 ChatGPT 注册，请重新选择。")
        account = state["accounts"].get(selected, {})
        registration = selected or str(uuid.uuid4())
        host_id = _host_id()
        verifier = secrets.token_urlsafe(48)
        with _guard:
            if principal_id in _pending:
                raise ChatGPTError("正在等待浏览器授权，请先完成或取消当前登录。")
            retry = _retry_client.pop(principal_id, None)
            if retry and not selected:
                account["client"] = retry
            stopped = threading.Event()
            _pending[principal_id] = stopped
            _errors.pop(principal_id, None)
    listener: _Callback | None = None
    try:
        listener = _Callback(("127.0.0.1", 0), _Handler)
        listener.expected_state = secrets.token_urlsafe(32)
        params = {
            "client_id": account.get("client", _DYNAMIC), "ext_agent_host_id": host_id,
            "response_type": "code", "scope": _SCOPE, "resource": _RESOURCE,
            "state": listener.expected_state, "nonce": secrets.token_urlsafe(32),
            "code_challenge_method": "S256", "code_challenge": _challenge(verifier),
            "redirect_uri": f"http://127.0.0.1:{listener.server_port}{_CALLBACK}",
        }
        if not account.get("client"):
            params["agent_name_hint"] = "AI 职业情境模拟与能力诊断平台"
        elif account.get("id_token"):
            params["id_token_hint"] = account["id_token"]
            if not _sharing(account):
                # 用户在已登录、未授权套餐时主动选择重新授权。
                params["prompt"] = "consent"
        _launch_browser(_AUTHORIZE + "?" + urlencode(params))
        threading.Thread(
            target=_authorize, daemon=True, name="chatgpt-login",
            args=(principal_id, listener, stopped, registration, account, params, verifier),
        ).start()
    except Exception:
        if listener is not None:
            listener.server_close()
        with _guard:
            if _pending.get(principal_id) is stopped:
                del _pending[principal_id]
        raise ChatGPTError("无法启动本机授权，请检查默认浏览器和本地回调设置。") from None


def cancel(principal_id: uuid.UUID) -> None:
    with _guard:
        stopped = _pending.pop(principal_id, None)
        if stopped:
            stopped.set()
        _errors.pop(principal_id, None)
        _retry_client.pop(principal_id, None)


def _revoke(account: _Record) -> bool:
    if not account.get("refresh"):
        return True
    for delay in (0, 0.4):
        if delay:
            time.sleep(delay)
        try:
            _request(_REVOKE, form={
                "token": account["refresh"], "token_type_hint": "refresh_token",
                "client_id": account["client"],
            })
            return True
        except _RequestError as exc:
            if exc.code != "temporary":
                break
    return False


def logout(principal_id: uuid.UUID) -> None:
    cancel(principal_id)
    with _locked(principal_id) as state:
        account = state["accounts"].get(state["active"])
        if account:
            confirmed = _revoke(account)
            _clear(account)
            _save(principal_id, state)
            if not confirmed:
                with _guard:
                    _errors[principal_id] = _REVOKE_ERROR


def purge(principal_id: uuid.UUID) -> None:
    """删除平台账号时移除其全部本地授权，保留其他平台账号及安装级主机 ID。"""
    cancel(principal_id)
    if not _available():
        return
    path = _root() / f"{principal_id.hex}.bin"
    if not path.exists():
        return
    with _locked(principal_id, deleting=True) as state:
        path.unlink(missing_ok=True)
    for account in state["accounts"].values():
        _revoke(account)
