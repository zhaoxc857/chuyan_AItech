"""隔离的 BYOK Chat Completions 文本连接测试，不用于 Actor/Judge。

仅尝试一次 max_tokens=16 的 chat baseline；不自动重试、切换协议或跟随重定向。
URL 语法检查不等于 DNS 安全检查，发送凭据前还必须验证全部解析结果并固定连接地址。
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from contextlib import suppress
from queue import Empty, Queue
from typing import Any, Protocol
from urllib.parse import urlsplit, urlunsplit

_TIMEOUT_SECONDS = 15.0
_MAX_RESPONSE_BYTES = 64 * 1024
_ERRORS = {
    "auth_failed": ("认证失败，请检查 API Key 及其权限。", False),
    "rate_limited": ("供应商限流或额度不足，请稍后重试。", True),
    "timeout": ("连接测试超时，请稍后重试。", True),
    "network_error": ("无法安全连接供应商，请检查网络和服务地址。", True),
    "provider_error": ("供应商服务暂不可用。", True),
    "unsupported": ("该服务或模型不支持此 Chat Completions 文本测试。", False),
    "invalid_response": ("供应商未返回有效的文本测试响应。", False),
    "refused": ("供应商拒绝了合成文本测试。", False),
    "incomplete": ("供应商未完整完成文本测试。", False),
    "unsafe_endpoint": (
        "请填写安全的公网 HTTPS API 基址，不要填写完整 /chat/completions 地址。",
        False,
    ),
}
_DNS_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\Z")
_PATH_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+\Z")
_MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+\-]{0,199}\Z")
_NAT64_NETWORKS = (ipaddress.ip_network("64:ff9b::/96"), ipaddress.ip_network("64:ff9b:1::/48"))


class ProviderTestError(Exception):
    """只携带白名单代码/固定文案，绝不附带供应商响应或底层异常。"""

    def __init__(self, code: str) -> None:
        self.code = code if code in _ERRORS else "provider_error"
        self.message, self.retryable = _ERRORS[self.code]
        super().__init__(self.message)


class ConnectionTester(Protocol):
    def test(self, *, base_url: str, model_id: str, api_key: str) -> dict[str, Any]: ...


def normalize_base_url(raw: str) -> str:
    """规范化 HTTPS DNS 基址；不进行网络访问，也不承诺该域名解析安全。"""
    try:
        if not isinstance(raw, str) or len(raw) > 2048:
            raise ValueError
        if any(ord(char) < 32 or ord(char) == 127 for char in raw):
            raise ValueError
        value = raw.strip()
        if any(char.isspace() for char in value) or any(c in value for c in "\\%?#"):
            raise ValueError
        parts = urlsplit(value)
        if parts.scheme != "https" or not parts.netloc or "@" in parts.netloc:
            raise ValueError
        if parts.port not in (None, 443) or parts.netloc.endswith(":"):
            raise ValueError
        host = (parts.hostname or "").encode("idna").decode("ascii").lower()
        # 尾点不影响 DNS 含义；规范化后再检查 localhost 等特殊域名。
        host = host.removesuffix(".")
        if len(host) > 253 or "." not in host:
            raise ValueError
        labels = host.split(".")
        if any(not _DNS_LABEL.fullmatch(label) for label in labels) or labels[-1].isdigit():
            raise ValueError
        if host.endswith(
            (".localhost", ".local", ".localdomain", ".internal", ".lan", ".home", ".onion")
        ):
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise ValueError
        path = parts.path.rstrip("/")
        if path and not path.startswith("/"):
            raise ValueError
        if path and any(
            segment in (".", "..") or not _PATH_SEGMENT.fullmatch(segment)
            for segment in path[1:].split("/")
        ):
            raise ValueError
        if path.lower().endswith("/chat/completions"):
            raise ValueError
        return urlunsplit(("https", host, path, "", ""))
    except (ValueError, UnicodeError):
        raise ProviderTestError("unsafe_endpoint") from None


def _is_public_ip(value: str) -> bool:
    try:
        if "%" in value:
            return False
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    if not address.is_global or address.is_multicast or address.is_reserved:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        # 不允许借助 IPv4 映射/隧道/NAT64 把全局 IPv6 转换为内部 IPv4。
        if address.ipv4_mapped or address.sixtofour or address.teredo:
            return False
        if any(address in network for network in _NAT64_NETWORKS):
            return False
    return True


def _resolve_public_address(host: str, *, timeout: float = _TIMEOUT_SECONDS) -> str:
    # getaddrinfo 本身不遵守 socket 超时；守护线程只解析无凭据的主机名。
    results: Queue[Any] = Queue(maxsize=1)

    def resolve() -> None:
        try:
            results.put(
                socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
            )
        except TimeoutError:
            results.put("timeout")
        except Exception:
            results.put("network_error")

    threading.Thread(target=resolve, daemon=True).start()
    try:
        addresses = results.get(timeout=max(0, timeout))
    except Empty:
        raise ProviderTestError("timeout") from None
    if isinstance(addresses, str):
        raise ProviderTestError(addresses)
    if not addresses:
        raise ProviderTestError("network_error")
    # 任意一条私网/特殊地址都导致整次拒绝，不能只筛选掉危险结果后继续。
    for family, _, _, _, sockaddr in addresses:
        if family not in (socket.AF_INET, socket.AF_INET6) or not _is_public_ip(sockaddr[0]):
            raise ProviderTestError("unsafe_endpoint")
    return str(ipaddress.ip_address(addresses[0][4][0]))


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise ProviderTestError("timeout")
    return remaining


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    # 标准库在初始化时设置这两个属性，但其类型存根未声明。
    _tunnel_host: str | None
    _context: ssl.SSLContext

    def __init__(self, host: str, address: str, *, deadline: float) -> None:
        if not _is_public_ip(address):
            raise ProviderTestError("unsafe_endpoint")
        self._address = address
        self._deadline = deadline
        super().__init__(
            host, port=443, timeout=_remaining(deadline), context=ssl.create_default_context()
        )

    def connect(self) -> None:
        if self._tunnel_host is not None:
            raise ProviderTestError("unsafe_endpoint")
        # 不调用 super().connect()：那会重新解析 hostname，暴露 DNS rebinding 窗口。
        raw_socket = socket.create_connection((self._address, 443), _remaining(self._deadline))
        try:
            raw_socket.settimeout(_remaining(self._deadline))
            self.sock = self._context.wrap_socket(raw_socket, server_hostname=self.host)
        except BaseException:
            raw_socket.close()
            raise


def _send(
    *,
    host: str,
    address: str,
    path: str,
    headers: dict[str, str],
    body: bytes,
    deadline: float,
) -> tuple[int, bytes]:
    """单次、无代理的有界 HTTPS 请求；可在单测中 monkeypatch 此边界。"""
    connection = _PinnedHTTPSConnection(host, address, deadline=deadline)
    try:
        connection.request("POST", path, body=body, headers=headers)
        if connection.sock is not None:
            connection.sock.settimeout(_remaining(deadline))
        response = connection.getresponse()
        if response.status != 200:
            # 错误正文可能回显密钥，无需读取或解析；更不会跟随 Location。
            return response.status, b""
        encoding = response.getheader("Content-Encoding", "identity").lower()
        if encoding != "identity":
            raise ProviderTestError("invalid_response")
        length = response.getheader("Content-Length")
        if length is not None and (not length.isascii() or not length.isdecimal()):
            raise ProviderTestError("invalid_response")
        expected = int(length) if length is not None else None
        if expected is not None and expected > _MAX_RESPONSE_BYTES:
            raise ProviderTestError("invalid_response")
        data = bytearray()
        while True:
            if connection.sock is not None:
                connection.sock.settimeout(_remaining(deadline))
            chunk = response.read1(min(8192, _MAX_RESPONSE_BYTES + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > _MAX_RESPONSE_BYTES:
                raise ProviderTestError("invalid_response")
        if expected is not None and len(data) != expected:
            raise ProviderTestError("invalid_response")
        return response.status, bytes(data)
    finally:
        with suppress(Exception):
            connection.close()


def _check_status(status: int) -> None:
    if status == 200:
        return
    if status in (401, 403):
        code = "auth_failed"
    elif status == 429:
        code = "rate_limited"
    elif status in (408, 504):
        code = "timeout"
    elif 300 <= status < 500:
        code = "unsupported"
    elif status >= 500:
        code = "provider_error"
    else:
        code = "invalid_response"
    raise ProviderTestError(code)


def _usage_count(usage: Any, key: str) -> int | None:
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _reject_json_constant(_: str) -> Any:
    raise ValueError


def _unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _parse_response(body: bytes) -> tuple[int | None, int | None]:
    if len(body) > _MAX_RESPONSE_BYTES:
        raise ProviderTestError("invalid_response")
    try:
        data = json.loads(
            body, parse_constant=_reject_json_constant, object_pairs_hook=_unique_json_object
        )
        if not isinstance(data, dict):
            raise ValueError
        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ValueError
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("role") != "assistant":
            raise ValueError
        if message.get("refusal") or choice.get("finish_reason") == "content_filter":
            raise ProviderTestError("refused")
        if message.get("tool_calls") or message.get("function_call"):
            raise ProviderTestError("unsupported")
        finish = choice.get("finish_reason")
        if not isinstance(finish, str):
            raise ValueError
        if finish != "stop":
            raise ProviderTestError("incomplete")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise ValueError
        usage = data.get("usage")
        return _usage_count(usage, "prompt_tokens"), _usage_count(usage, "completion_tokens")
    except (ValueError, UnicodeError, RecursionError):
        raise ProviderTestError("invalid_response") from None


class OpenAIConnectionTester:
    """只返回连接状态、请求模型标识与用量；不返回供应商文本或 reasoning。"""

    def test(self, *, base_url: str, model_id: str, api_key: str) -> dict[str, Any]:
        normalized = normalize_base_url(base_url)
        model = model_id.strip() if isinstance(model_id, str) else ""
        if not _MODEL_ID.fullmatch(model):
            raise ProviderTestError("unsupported")
        if (
            not isinstance(api_key, str)
            or not api_key
            or len(api_key) > 4096
            or any(not 33 <= ord(char) <= 126 for char in api_key)
        ):
            raise ProviderTestError("auth_failed")
        started = time.monotonic()
        deadline = started + _TIMEOUT_SECONDS
        parts = urlsplit(normalized)
        host = parts.hostname or ""
        try:
            address = _resolve_public_address(host, timeout=_remaining(deadline))
            payload = json.dumps(
                {
                    "model": model,
                    "messages": [{"role": "user", "content": "Reply with OK."}],
                    "max_tokens": 16,
                    "stream": False,
                },
                separators=(",", ":"),
            ).encode("utf-8")
            status, body = _send(
                host=host,
                address=address,
                path=parts.path + "/chat/completions",
                headers={
                    "Host": host,
                    "Authorization": "Bearer " + api_key,
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
                body=payload,
                deadline=deadline,
            )
            _check_status(status)
            input_tokens, output_tokens = _parse_response(body)
        except ProviderTestError:
            raise
        except TimeoutError:
            raise ProviderTestError("timeout") from None
        except (http.client.IncompleteRead, http.client.BadStatusLine, http.client.LineTooLong):
            raise ProviderTestError("invalid_response") from None
        except Exception:
            # 网络/TLS 异常也不附带原文或异常链，避免响应与密钥被回显。
            raise ProviderTestError("network_error") from None
        return {
            "status": "connected",
            "message": "文本连接测试成功。",
            "modelId": model,
            "latencyMs": max(0, int((time.monotonic() - started) * 1000)),
            "inputTokens": input_tokens,
            "outputTokens": output_tokens,
        }


__all__ = ["ConnectionTester", "OpenAIConnectionTester", "ProviderTestError", "normalize_base_url"]
