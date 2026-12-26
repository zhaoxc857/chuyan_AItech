"""No live proxy, DNS, credentials or plan calls in these tests."""

import io
import socket
import ssl

import pytest

from career_sim.providers import chatgpt_login, chatgpt_network
from career_sim.providers import openai_compatible as transport

read_windows_proxy = chatgpt_network._windows_proxy


def test_windows_settings_respect_bypass_and_ignore_process_proxy(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1234")
    monkeypatch.setattr(chatgpt_network.sys, "platform", "win32")
    registry = chatgpt_network.urllib.request
    monkeypatch.setattr(registry, "proxy_bypass_registry", lambda host: host == "auth.openai.com", raising=False)
    monkeypatch.setattr(registry, "getproxies_registry", lambda: {"https": "http://127.0.0.1:4321"}, raising=False)
    assert read_windows_proxy("auth.openai.com") == ""
    assert read_windows_proxy("api.openai.com") == "http://127.0.0.1:4321"
    monkeypatch.delattr(registry, "proxy_bypass_registry")
    assert read_windows_proxy("api.openai.com") == ""


@pytest.mark.parametrize("setting", [
    "", "http://user:pass@127.0.0.1:3210", "https://127.0.0.1:3210", "http://127.0.0.1:65536",
    "http://127.0.0.1:0", "http://127.0.0.1:3210/", "http://localhost:3210", "http://10.0.0.1:3210",
    "http://external.example:3210", "socks://127.0.0.1:3210",
])
def test_reject_non_loopback_non_http_or_ambiguous_proxy(monkeypatch, setting):
    monkeypatch.setattr(chatgpt_network, "_windows_proxy", lambda host: setting)
    assert chatgpt_network.plan_tunnel("api.openai.com") is None


def test_ignore_environment_and_non_plan_hosts(monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:3210")
    assert chatgpt_network.plan_tunnel("api.openai.com") is None
    monkeypatch.setattr(chatgpt_network, "_windows_proxy", lambda host: "http://127.0.0.1:3210")
    assert chatgpt_network.plan_tunnel("api.openai.com.example") is None
    assert chatgpt_network.plan_tunnel("api.deepseek.com") is None
    with pytest.raises(ValueError):
        chatgpt_network.PlanTunnel(3210).connection("example.org", timeout=3)


@pytest.mark.parametrize("action,host", [
    ("login", "auth.openai.com"), ("models", "api.openai.com"), ("probe", "api.openai.com"),
])
def test_tunnel_only_sends_connect_before_verified_tls(monkeypatch, action, host):
    monkeypatch.setattr(chatgpt_network, "_windows_proxy", lambda host: "http://127.0.0.1:3210")
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **kw: pytest.fail("DNS"))
    writes, peers, servers = [], [], []

    class Socket:
        def sendall(self, packet):
            writes.append(packet)

        def makefile(self, *args):
            return io.BytesIO(b"HTTP/1.1 200 Connection established\r\n\r\n")

        def close(self):
            pass

        def setsockopt(self, *args):
            pass

    def connect(peer, *a, **kw):
        peers.append(peer)
        return Socket()

    def handshake(ctx, sock, *, server_hostname):
        servers.append(server_hostname)
        assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
        raise ssl.SSLError("no valid certificate")

    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", handshake)
    if action == "probe":
        with pytest.raises(transport.ProviderTestError, match="无法安全连接"):
            transport.probe_chatgpt_plan("plan-test", "PRIVATE-TOKEN")
    else:
        with pytest.raises(chatgpt_login.ChatGPTError):
            if action == "login":
                chatgpt_login._request(chatgpt_login._TOKEN, form={"code": "PRIVATE-CODE"})
            else:
                chatgpt_login._request(chatgpt_login._MODELS, bearer="PRIVATE-TOKEN")
    assert peers == [("127.0.0.1", 3210)] and servers == [host]
    wire = b"".join(writes)
    assert wire.startswith(f"CONNECT {host}:443 HTTP/".encode())
    assert b"PRIVATE" not in wire and b"Authorization" not in wire and b"POST" not in wire


def test_switch_between_direct_tun_and_proxy_without_stale_dns_or_replays(monkeypatch):
    proxy = ""
    monkeypatch.setattr(chatgpt_network, "_windows_proxy", lambda host: proxy)
    dns, peers, certificates = [], [], []

    def resolve(host, port, **kwargs):
        dns.append(host)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))]

    class Peer:
        def settimeout(self, seconds):
            assert 0 < seconds <= 15

        def close(self):
            pass

    def connect(peer, *args, **kwargs):
        peers.append(peer)
        if peer[0] == "127.0.0.1":
            raise ConnectionRefusedError
        return Peer()

    def handshake(ctx, sock, *, server_hostname):
        certificates.append((server_hostname, ctx.check_hostname, ctx.verify_mode))
        raise ssl.SSLError("invalid peer")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", handshake)
    for route in [
        ("8.8.8.8", ""), ("198.18.0.9", ""), ("198.18.0.9", "http://127.0.0.1:3210"),
        ("198.19.2.1", ""), ("8.8.4.4", ""),
    ]:
        ip, proxy = route
        with pytest.raises(transport.ProviderTestError) as error:
            transport.probe_chatgpt_plan("plan-test", "PRIVATE-TOKEN")
        assert error.value.code == "network_error"
    assert dns == ["api.openai.com"] * 4
    assert peers == [
        ("8.8.8.8", 443), ("198.18.0.9", 443), ("127.0.0.1", 3210),
        ("198.19.2.1", 443), ("8.8.4.4", 443),
    ]
    assert certificates == [("api.openai.com", True, ssl.CERT_REQUIRED)] * 4


@pytest.mark.parametrize("base,path,local", [
    ("https://api.openai.com/v1", "/responses", False),
    ("https://api.deepseek.com", "/chat/completions", False),
    ("https://api.deepseek.com/v1", "/chat/completions", True),
])
def test_official_text_tun_pins_ip_and_uses_original_host_through_response(monkeypatch, base, path, local):
    host = base.split("/")[2]
    events = []

    class Peer:
        def settimeout(self, seconds):
            assert 0 < seconds <= 5

        def sendall(self, data):
            assert events[0:2] == [("198.18.1.9", 443), host]
            events.append(bytes(data))

        def makefile(self, mode):
            return io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nOK")

        def close(self):
            pass

    def resolve(name, port, **kwargs):
        assert name == host and port == 443
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("198.18.1.9", port))]

    def connect(peer, timeout):
        events.append(peer)
        return Peer()

    def handshake(ctx, sock, *, server_hostname):
        assert ctx.check_hostname and ctx.verify_mode == ssl.CERT_REQUIRED
        events.append(server_hostname)
        return sock

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(ssl.SSLContext, "wrap_socket", handshake)
    if host == "api.deepseek.com":
        monkeypatch.setattr(transport, "plan_tunnel", lambda _: pytest.fail("unexpected proxy"))
    result = transport._dispatch_request(
        normalized_url=base, endpoint_suffix=path, headers={}, body=b"{}",
        timeout_seconds=5, allow_local=local, max_response_bytes=128,
    )
    assert result[:2] == (200, b"OK")
    assert f"Host: {host}\r\n".encode() in b"".join(events[2:])
