"""Windows 桌面订阅连接。仅固定的官方地址可使用系统已启用的本机 HTTP 代理。"""

from __future__ import annotations

import http.client
import re
import ssl
import sys
import urllib.request
from dataclasses import dataclass

_HOSTS = {"api.openai.com", "auth.openai.com"}


def _windows_proxy(host: str) -> str:
    if sys.platform != "win32":
        return ""
    # 只查当前用户的 Windows 设置，忽略启动进程继承的代理环境变量和 PAC。
    bypass = getattr(urllib.request, "proxy_bypass_registry", None)
    settings = getattr(urllib.request, "getproxies_registry", None)
    if bypass is None or settings is None or bypass(host):
        return ""
    value = settings().get("https")
    return value if isinstance(value, str) else ""


@dataclass(frozen=True)
class PlanTunnel:
    port: int

    def connection(self, host: str, *, timeout: float) -> http.client.HTTPSConnection:
        if host not in _HOSTS or not 1 <= self.port <= 65535:
            raise ValueError("Invalid ChatGPT tunnel")
        client = http.client.HTTPSConnection(
            "127.0.0.1", port=self.port, timeout=timeout, context=ssl.create_default_context()
        )
        # CONNECT 不带请求头。标准库在隧道中用官方主机名验证 TLS，再发送请求。
        client.set_tunnel(host, port=443)
        return client


def plan_tunnel(host: str) -> PlanTunnel | None:
    if host not in _HOSTS:
        return None
    match = re.fullmatch(r"http://127\.0\.0\.1:([0-9]{1,5})", _windows_proxy(host))
    if match and 1 <= int(match[1]) <= 65535:
        return PlanTunnel(int(match[1]))
    return None
