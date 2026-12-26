"""BYOK 基础设施：完全离线，不访问真实凭据或外部供应商。"""

from __future__ import annotations

import ctypes
import http.client
import json
import socket
import ssl
import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from career_sim.providers import credentials as vault
from career_sim.providers import openai_compatible as chat

_BASE = "https://api.example.com/v1"
_KEY = "synthetic-key-for-offline-tests"
_REFERENCE = str(uuid4())
_REAL_WIN32_API = vault._Win32API


@pytest.fixture(autouse=True)
def prohibit_real_io(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("测试禁止真实网络或真实 Windows 凭据访问")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(vault, "_Win32API", forbidden)


def _dns(*addresses):
    return [
        (
            socket.AF_INET6 if ":" in address else socket.AF_INET,
            socket.SOCK_STREAM,
            socket.IPPROTO_TCP,
            "",
            (address, 443, 0, 0) if ":" in address else (address, 443),
        )
        for address in addresses
    ]


@pytest.fixture
def public_dns(monkeypatch):
    calls = []

    def lookup(*args, **kwargs):
        calls.append((args, kwargs))
        return _dns("8.8.8.8", "1.1.1.1")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return calls


def _reply(**overrides):
    result = {
        "choices": [{"message": {"role": "assistant", "content": "OK"}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 8, "completion_tokens": 1},
    }
    result.update(overrides)
    return result


def _test():
    return chat.OpenAIConnectionTester().test(
        base_url=_BASE, model_id="vendor/model:free", api_key=_KEY
    )


@pytest.fixture
def transport(monkeypatch, public_dns):
    calls = []

    def install(body=None, *, status=200, error=None):
        encoded = (
            json.dumps(_reply() if body is None else body).encode()
            if not isinstance(body, bytes)
            else body
        )

        def send(**kwargs):
            calls.append(kwargs)
            if error is not None:
                raise error
            return status, encoded

        monkeypatch.setattr(chat, "_send", send)
        return calls

    return install


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://api.example.com/v1", _BASE),
        (" HTTPS://API.EXAMPLE.COM:443/v1/ ", _BASE),
        ("https://api.example.com", "https://api.example.com"),
        ("https://api.example.com/", "https://api.example.com"),
        ("https://api.example.com./openai/v1", "https://api.example.com/openai/v1"),
        ("https://api.example.com/api/v3", "https://api.example.com/api/v3"),
        (
            "https://api.example.com/deployments/my-model_1",
            "https://api.example.com/deployments/my-model_1",
        ),
        ("https://例子.公司/v1", "https://xn--fsqu00a.xn--55qx5d/v1"),
    ],
)
def test_normalize_base_url(raw, expected):
    assert chat.normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "http://api.example.com/v1",
        "//api.example.com/v1",
        "https://user:password@api.example.com/v1",
        "https://@api.example.com/v1",
        "https://api.example.com:444/v1",
        "https://api.example.com:/v1",
        "https://api.example.com:bad/v1",
        "https://api.example.com/v1?key=secret",
        "https://api.example.com/v1?",
        "https://api.example.com/v1#fragment",
        "https://api.example.com/v1#",
        "https://127.0.0.1/v1",
        "https://8.8.8.8/v1",
        "https://[::1]/v1",
        "https://[2606:4700:4700::1111]/v1",
        "https://localhost/v1",
        "https://LOCALHOST./v1",
        "https://a.localhost/v1",
        "https://api.local/v1",
        "https://metadata.google.internal/v1",
        "https://2130706433/v1",
        "https://0177.0.0.1/v1",
        "https://0x7f000001/v1",
        "https://api.example.com\\@127.0.0.1/v1",
        "https://api%2eexample.com/v1",
        "https://api.example.com/%2e%2e/v1",
        "https://api.example.com/a/../v1",
        "https://api.example.com/./v1",
        "https://api.example.com/a//v1",
        "https://api.example.com/v1/chat/completions",
        "https://api.example.com/CHAT/COMPLETIONS/",
        "https://api.example.com/hello world",
        "https://api.example.com/\nwrong",
        "https://api.example.com/\x00",
        "https://-api.example.com/v1",
    ],
)
def test_reject_unsafe_url_without_dns(raw):
    with pytest.raises(chat.ProviderTestError) as caught:
        chat.normalize_base_url(raw)
    assert caught.value.code == "unsafe_endpoint"
    assert "/chat/completions" in caught.value.message
    assert not caught.value.retryable


@pytest.mark.parametrize(
    "addresses",
    [
        ("127.0.0.1",),
        ("10.0.0.1",),
        ("172.16.0.1",),
        ("192.168.1.1",),
        ("169.254.169.254",),
        ("100.100.100.200",),
        ("0.0.0.0",),
        ("224.0.0.1",),
        ("::1",),
        ("fd00::1",),
        ("fe80::1",),
        ("ff02::1",),
        ("::",),
        ("::ffff:127.0.0.1",),
        ("2002:7f00:1::",),
        ("64:ff9b::a9fe:a9fe",),
        ("8.8.8.8", "192.168.1.2"),
        ("fd00::1", "1.1.1.1"),
    ],
)
def test_all_dns_answers_must_be_public(monkeypatch, addresses):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: _dns(*addresses))
    with pytest.raises(chat.ProviderTestError) as caught:
        _test()
    assert caught.value.code == "unsafe_endpoint"
    assert _KEY not in repr(caught.value)


def test_dns_selects_one_public_address(public_dns):
    assert chat._resolve_public_address("api.example.com") == "8.8.8.8"
    assert len(public_dns) == 1
    assert public_dns[0][0] == ("api.example.com", 443)


@pytest.mark.parametrize(
    ("result", "code"),
    [
        ([], "network_error"),
        (socket.gaierror(_KEY), "network_error"),
        (TimeoutError(_KEY), "timeout"),
    ],
)
def test_dns_failures_are_safe(monkeypatch, result, code):
    def lookup(*args, **kwargs):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    with pytest.raises(chat.ProviderTestError) as caught:
        _test()
    assert caught.value.code == code
    assert _KEY not in str(caught.value)


def test_dns_timeout_is_bounded(monkeypatch):
    release = threading.Event()

    def lookup(*args, **kwargs):
        release.wait(1)
        return _dns("8.8.8.8")

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    try:
        with pytest.raises(chat.ProviderTestError) as caught:
            chat._resolve_public_address("api.example.com", timeout=0.01)
        assert caught.value.code == "timeout"
    finally:
        release.set()


class _FakeSocket:
    def __init__(self):
        self.timeouts = []
        self.closed = False

    def settimeout(self, timeout):
        self.timeouts.append(timeout)

    def close(self):
        self.closed = True


def test_connect_is_pinned_and_tls_uses_original_hostname(monkeypatch):
    raw = _FakeSocket()
    peer_calls, tls_calls = [], []
    tls_socket = _FakeSocket()

    def create_connection(address, timeout):
        peer_calls.append((address, timeout))
        return raw

    def wrap_socket(sock, *, server_hostname):
        tls_calls.append((sock, server_hostname))
        return tls_socket

    monkeypatch.setattr(socket, "create_connection", create_connection)
    monkeypatch.setattr(
        chat.ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=wrap_socket)
    )
    connection = chat._PinnedHTTPSConnection(
        "api.example.com", "8.8.8.8", deadline=time.monotonic() + 15
    )
    connection.connect()
    assert peer_calls[0][0] == ("8.8.8.8", 443)
    assert 0 < peer_calls[0][1] <= 15
    assert tls_calls == [(raw, "api.example.com")]
    assert connection.sock is tls_socket
    # getaddrinfo 保持禁止：没有再次解析原始主机名。
    connection.close()


def test_tls_certificate_verification_is_enabled():
    connection = chat._PinnedHTTPSConnection(
        "api.example.com", "1.1.1.1", deadline=time.monotonic() + 15
    )
    assert connection._context.check_hostname
    assert connection._context.verify_mode == ssl.CERT_REQUIRED
    connection.close()


def test_tls_failure_closes_socket(monkeypatch):
    raw = _FakeSocket()
    monkeypatch.setattr(socket, "create_connection", lambda *a, **k: raw)

    def wrap_socket(*args, **kwargs):
        raise ssl.SSLError(_KEY)

    monkeypatch.setattr(
        chat.ssl, "create_default_context", lambda: SimpleNamespace(wrap_socket=wrap_socket)
    )
    connection = chat._PinnedHTTPSConnection(
        "api.example.com", "8.8.8.8", deadline=time.monotonic() + 15
    )
    with pytest.raises(ssl.SSLError):
        connection.connect()
    assert raw.closed


def test_pinned_connection_rejects_private_ip_or_proxy():
    with pytest.raises(chat.ProviderTestError):
        chat._PinnedHTTPSConnection("api.example.com", "127.0.0.1", deadline=time.monotonic() + 15)
    connection = chat._PinnedHTTPSConnection(
        "api.example.com", "8.8.8.8", deadline=time.monotonic() + 15
    )
    connection.set_tunnel("proxy.example.com")
    with pytest.raises(chat.ProviderTestError) as caught:
        connection.connect()
    assert caught.value.code == "unsafe_endpoint"


def test_request_baseline_headers_and_safe_result(transport, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1234")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:1234")
    calls = transport(
        _reply(
            model=_KEY,
            reasoning=_KEY,
            choices=[
                {
                    "message": {"role": "assistant", "content": _KEY, "reasoning_content": _KEY},
                    "finish_reason": "stop",
                }
            ],
        )
    )
    result = chat.OpenAIConnectionTester().test(
        base_url=_BASE + "/", model_id=" vendor/model:free ", api_key=_KEY
    )
    assert len(calls) == 1
    request = calls[0]
    assert (request["host"], request["address"], request["path"]) == (
        "api.example.com",
        "8.8.8.8",
        "/v1/chat/completions",
    )
    assert request["headers"]["Host"] == "api.example.com"
    assert request["headers"]["Authorization"] == "Bearer " + _KEY
    assert request["headers"]["Accept-Encoding"] == "identity"
    payload = json.loads(request["body"])
    assert payload == {
        "model": "vendor/model:free",
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "max_tokens": 16,
        "stream": False,
    }
    assert result == {
        "status": "connected",
        "message": "文本连接测试成功。",
        "modelId": "vendor/model:free",
        "latencyMs": result["latencyMs"],
        "inputTokens": 8,
        "outputTokens": 1,
    }
    assert type(result["latencyMs"]) is int and result["latencyMs"] >= 0
    assert _KEY not in json.dumps(result)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "auth_failed"),
        (403, "auth_failed"),
        (429, "rate_limited"),
        (400, "unsupported"),
        (404, "unsupported"),
        (422, "unsupported"),
        (301, "unsupported"),
        (302, "unsupported"),
        (307, "unsupported"),
        (308, "unsupported"),
        (408, "timeout"),
        (504, "timeout"),
        (500, "provider_error"),
        (503, "provider_error"),
        (204, "invalid_response"),
    ],
)
def test_status_errors_do_not_echo_body_or_retry(transport, status, code):
    calls = transport({"error": {"message": _KEY}}, status=status)
    with pytest.raises(chat.ProviderTestError) as caught:
        _test()
    assert caught.value.code == code
    assert caught.value.message == str(caught.value)
    assert _KEY not in repr(caught.value)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (TimeoutError(_KEY), "timeout"),
        (OSError(_KEY), "network_error"),
        (ssl.SSLCertVerificationError(_KEY), "network_error"),
        (http.client.IncompleteRead(_KEY.encode()), "invalid_response"),
        (http.client.BadStatusLine(_KEY), "invalid_response"),
        (RuntimeError(_KEY), "network_error"),
    ],
)
def test_transport_errors_are_safe_and_never_retried(transport, error, code):
    calls = transport(error=error)
    with pytest.raises(chat.ProviderTestError) as caught:
        _test()
    assert caught.value.code == code
    assert _KEY not in repr(caught.value)
    assert caught.value.__suppress_context__
    assert len(calls) == 1


@pytest.mark.parametrize("key", ["", "\r\nInjected: yes", "has space", "密钥", None])
def test_missing_or_invalid_credentials_fail_before_dns(key):
    with pytest.raises(chat.ProviderTestError) as caught:
        chat.OpenAIConnectionTester().test(base_url=_BASE, model_id="model", api_key=key)
    assert caught.value.code == "auth_failed"


@pytest.mark.parametrize("model", ["", "bad\nmodel", "<script>", "m" * 201, None])
def test_invalid_model_id_fails_before_dns(model):
    with pytest.raises(chat.ProviderTestError) as caught:
        chat.OpenAIConnectionTester().test(base_url=_BASE, model_id=model, api_key=_KEY)
    assert caught.value.code == "unsupported"


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"not json", "invalid_response"),
        (b'{"choices": [', "invalid_response"),
        (b"\xff", "invalid_response"),
        (b"[1, 2]", "invalid_response"),
        (b"NaN", "invalid_response"),
        ({}, "invalid_response"),
        (_reply(choices=[]), "invalid_response"),
        (_reply(choices=[None]), "invalid_response"),
        (_reply(choices=[{"message": None, "finish_reason": "stop"}]), "invalid_response"),
        (
            _reply(
                choices=[{"message": {"role": "assistant", "content": ""}, "finish_reason": "stop"}]
            ),
            "invalid_response",
        ),
        (
            _reply(
                choices=[
                    {"message": {"role": "assistant", "content": "  "}, "finish_reason": "stop"}
                ]
            ),
            "invalid_response",
        ),
        (
            _reply(
                choices=[
                    {
                        "message": {"role": "assistant", "content": [{"text": "OK"}]},
                        "finish_reason": "stop",
                    }
                ]
            ),
            "invalid_response",
        ),
        (_reply(choices=[{"message": {"role": "assistant", "content": "OK"}}]), "invalid_response"),
        (
            _reply(
                choices=[
                    {
                        "message": {"role": "assistant", "content": None, "refusal": _KEY},
                        "finish_reason": "stop",
                    }
                ]
            ),
            "refused",
        ),
        (
            _reply(
                choices=[
                    {
                        "message": {"role": "assistant", "content": None},
                        "finish_reason": "content_filter",
                    }
                ]
            ),
            "refused",
        ),
        (
            _reply(
                choices=[
                    {"message": {"role": "assistant", "content": "OK"}, "finish_reason": "length"}
                ]
            ),
            "incomplete",
        ),
        (
            _reply(
                choices=[
                    {"message": {"role": "assistant", "content": "OK"}, "finish_reason": "unknown"}
                ]
            ),
            "incomplete",
        ),
        (
            _reply(
                choices=[
                    {
                        "message": {"role": "assistant", "tool_calls": [{"id": _KEY}]},
                        "finish_reason": "tool_calls",
                    }
                ]
            ),
            "unsupported",
        ),
        (
            _reply(
                choices=[
                    {
                        "message": {
                            "role": "assistant",
                            "content": "OK",
                            "function_call": {"name": _KEY},
                        },
                        "finish_reason": "stop",
                    }
                ]
            ),
            "unsupported",
        ),
    ],
)
def test_invalid_refused_incomplete_or_tool_response(transport, body, code):
    calls = transport(body)
    with pytest.raises(chat.ProviderTestError) as caught:
        _test()
    assert caught.value.code == code
    assert _KEY not in repr(caught.value)
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("field", "duplicate"),
    [
        ('"choices":', '"choices":[],"choices":'),
        ('"message":', '"message":null,"message":'),
        ('"role":', '"role":"user","role":'),
        ('"content":', '"content":null,"content":'),
        ('"finish_reason":', '"finish_reason":"length","finish_reason":'),
        ('"usage":', '"usage":{},"usage":'),
        ('"prompt_tokens":', '"prompt_tokens":0,"prompt_tokens":'),
        ('"completion_tokens":', '"completion_tokens":0,"completion_tokens":'),
        ('"role":', '"ro\\u006ce":"user","role":'),
        ('"usage":', '"metadata":{"items":[{"debug":1,"debug":2}]},"usage":'),
    ],
    ids=[
        "choices", "message", "role", "content", "finish-reason", "usage",
        "prompt-tokens", "completion-tokens", "escaped-key", "nested-metadata",
    ],
)
def test_duplicate_json_fields_are_rejected(transport, field, duplicate):
    payload = json.dumps(_reply()).replace('"OK"', json.dumps(_KEY))
    assert payload.count(field) == 1
    calls = transport(payload.replace(field, duplicate, 1).encode())
    with pytest.raises(chat.ProviderTestError) as caught:
        _test()
    assert caught.value.code == "invalid_response"
    assert _KEY not in repr(caught.value)
    assert caught.value.__suppress_context__
    assert len(calls) == 1


def test_same_json_fields_in_separate_objects_are_allowed(transport):
    calls = transport(_reply(metadata={
        "content": _KEY,
        "items": [{"role": "user"}, {"role": "assistant"}],
        "usage": {"prompt_tokens": 9},
    }))
    result = _test()
    assert result["status"] == "connected"
    assert result["inputTokens"] == 8
    assert result["outputTokens"] == 1
    assert _KEY not in json.dumps(result)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "usage",
    [
        None,
        {},
        [],
        {"prompt_tokens": True, "completion_tokens": -1},
        {"prompt_tokens": "8", "completion_tokens": 1.5},
    ],
)
def test_missing_or_malformed_usage_is_optional(transport, usage):
    transport(_reply(usage=usage))
    result = _test()
    assert result["status"] == "connected"
    assert result["inputTokens"] is None and result["outputTokens"] is None


def test_usage_fields_are_independent(transport):
    transport(_reply(usage={"prompt_tokens": 0, "completion_tokens": "unknown"}))
    assert _test()["inputTokens"] == 0
    assert _test()["outputTokens"] is None


class _FakeResponse:
    def __init__(self, body=b"", *, status=200, headers=None):
        self.body = body
        self.status = status
        self.headers = headers or {}
        self.read_sizes = []

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read1(self, amount):
        self.read_sizes.append(amount)
        result, self.body = self.body[:amount], self.body[amount:]
        return result


@pytest.fixture
def wire(monkeypatch, public_dns):
    connections = []

    def install(response):
        class FakeConnection:
            def __init__(self, host, address, *, deadline, allow_tun=False):
                assert not allow_tun
                self.host, self.address = host, address
                self.sock = _FakeSocket()
                self.requests = []
                self.closed = False
                connections.append(self)

            def request(self, method, path, *, body, headers):
                self.requests.append((method, path, body, headers))

            def getresponse(self):
                return response

            def close(self):
                self.closed = True

        monkeypatch.setattr(chat, "_PinnedHTTPSConnection", FakeConnection)
        return connections

    return install


def test_wire_sends_one_post_and_closes(wire):
    response = _FakeResponse(json.dumps(_reply()).encode())
    connections = wire(response)
    assert _test()["status"] == "connected"
    assert len(connections) == 1
    assert connections[0].closed
    method, path, _, headers = connections[0].requests[0]
    assert (method, path) == ("POST", "/v1/chat/completions")
    assert headers["Host"] == connections[0].host == "api.example.com"
    assert connections[0].address == "8.8.8.8"


@pytest.mark.parametrize("status", [302, 307, 401, 429, 500])
def test_error_bodies_and_redirect_locations_are_never_read(wire, status):
    response = _FakeResponse(
        _KEY.encode(), status=status, headers={"Location": "https://127.0.0.1/"}
    )
    connections = wire(response)
    with pytest.raises(chat.ProviderTestError):
        _test()
    assert not response.read_sizes
    assert len(connections) == len(connections[0].requests) == 1
    assert connections[0].closed


@pytest.mark.parametrize(
    "headers",
    [
        {"Content-Length": str(64 * 1024 + 1)},
        {"Content-Length": "invalid"},
        {"Content-Encoding": "gzip"},
    ],
)
def test_reject_oversized_or_encoded_response_before_read(wire, headers):
    response = _FakeResponse(b"x" * 100, headers=headers)
    connections = wire(response)
    with pytest.raises(chat.ProviderTestError) as caught:
        _test()
    assert caught.value.code == "invalid_response"
    assert not response.read_sizes
    assert connections[0].closed


def test_unknown_length_response_is_bounded(wire):
    response = _FakeResponse(b"x" * (128 * 1024))
    wire(response)
    with pytest.raises(chat.ProviderTestError) as caught:
        _test()
    assert caught.value.code == "invalid_response"
    assert sum(response.read_sizes) == 64 * 1024 + 1


def test_exactly_64k_response_is_allowed(wire):
    body = json.dumps(_reply()).encode()
    body += b" " * (64 * 1024 - len(body))
    wire(_FakeResponse(body, headers={"Content-Length": str(len(body))}))
    assert _test()["status"] == "connected"


def test_truncated_content_length_is_rejected(wire):
    body = json.dumps(_reply()).encode()
    wire(_FakeResponse(body, headers={"Content-Length": str(len(body) + 10)}))
    with pytest.raises(chat.ProviderTestError) as caught:
        _test()
    assert caught.value.code == "invalid_response"


class _FakeWin32:
    def __init__(self):
        self.values = {}
        self.error = 0
        self.writes = []
        self.allocations = []
        self.frees = 0

    def last_error(self):
        return self.error

    def CredWriteW(self, pointer, flags):
        credential = pointer.contents
        assert flags == 0
        self.writes.append((credential.TargetName, credential.Type, credential.Persist))
        self.values[credential.TargetName] = ctypes.string_at(
            credential.CredentialBlob, credential.CredentialBlobSize
        )
        return 1

    def CredReadW(self, target, kind, flags, out):
        assert (kind, flags) == (1, 0)
        if target not in self.values:
            self.error = 1168
            return 0
        secret = self.values[target]
        blob = (ctypes.c_ubyte * len(secret)).from_buffer_copy(secret)
        credential = vault._CREDENTIALW(CredentialBlobSize=len(secret), CredentialBlob=blob)
        self.allocations.append((blob, credential))
        ctypes.cast(out, ctypes.POINTER(ctypes.POINTER(vault._CREDENTIALW)))[0] = ctypes.pointer(
            credential
        )
        return 1

    def CredDeleteW(self, target, kind, flags):
        assert (kind, flags) == (1, 0)
        if target not in self.values:
            self.error = 1168
            return 0
        del self.values[target]
        return 1

    def CredFree(self, pointer):
        self.frees += 1


@pytest.fixture
def fake_vault(monkeypatch):
    api = _FakeWin32()
    loads = []

    def load():
        loads.append(True)
        return api

    monkeypatch.setattr(vault, "_load_win32_api", load)
    return vault.WindowsCredentialStore(), api, loads


def test_credential_store_is_lazy_and_missing_credentials_are_not_found(fake_vault):
    store, api, loads = fake_vault
    assert not loads
    assert store.available
    assert len(loads) == 1
    assert store.read(_REFERENCE) is None
    store.delete(_REFERENCE)
    store.delete(_REFERENCE)
    assert len(loads) == 1
    assert not api.values


def test_credentials_use_generic_local_machine_uuid_and_free_memory(fake_vault):
    store, api, _ = fake_vault
    secret = "synthetic-密钥-not-real"
    store.write(_REFERENCE, secret)
    target = "career-sim/byok/" + _REFERENCE
    assert api.writes == [(target, 1, 2)]
    assert store.read(_REFERENCE) == secret
    assert api.frees == 1
    assert store.read(_REFERENCE.replace("-", "")) == secret
    store.delete(_REFERENCE)
    assert store.read(_REFERENCE) is None
    assert secret not in repr(store)


@pytest.mark.parametrize(
    "reference", ["", "../secret", "provider/api-key", "career-sim/byok/" + _REFERENCE, None]
)
def test_invalid_credential_reference_is_safe(fake_vault, reference):
    store, api, loads = fake_vault
    for method in (store.read, store.delete, lambda ref: store.write(ref, _KEY)):
        with pytest.raises(vault.CredentialError) as caught:
            method(reference)
        assert _KEY not in repr(caught.value)
    assert not api.values and not loads


@pytest.mark.parametrize("secret", ["", None, "x" * 2561, "\ud800"])
def test_invalid_secret_never_reaches_win32(fake_vault, secret):
    store, api, _ = fake_vault
    with pytest.raises(vault.CredentialError):
        store.write(_REFERENCE, secret)
    assert not api.writes


def test_non_windows_fails_closed_without_loading_dll(monkeypatch):
    monkeypatch.setattr(vault, "sys", SimpleNamespace(platform="linux"))
    store = vault.WindowsCredentialStore()
    assert not store.available
    for operation in (
        lambda: store.write(_REFERENCE, _KEY),
        lambda: store.read(_REFERENCE),
        lambda: store.delete(_REFERENCE),
    ):
        with pytest.raises(vault.CredentialError) as caught:
            operation()
        assert _KEY not in repr(caught.value)


@pytest.mark.parametrize("operation", ["write", "read", "delete"])
def test_win32_failure_does_not_echo_secret(fake_vault, monkeypatch, operation):
    store, api, _ = fake_vault
    method = {"write": "CredWriteW", "read": "CredReadW", "delete": "CredDeleteW"}[operation]

    def fail(*args, **kwargs):
        raise OSError(_KEY)

    monkeypatch.setattr(api, method, fail)
    with pytest.raises(vault.CredentialError) as caught:
        getattr(store, operation)(_REFERENCE, _KEY) if operation == "write" else getattr(
            store, operation
        )(_REFERENCE)
    assert _KEY not in str(caught.value)
    assert caught.value.__suppress_context__


@pytest.mark.parametrize("operation", ["read", "delete"])
def test_win32_errors_other_than_not_found_fail_closed(fake_vault, monkeypatch, operation):
    store, api, _ = fake_vault
    api.error = 5
    monkeypatch.setattr(api, "CredReadW" if operation == "read" else "CredDeleteW", lambda *a: 0)
    with pytest.raises(vault.CredentialError):
        getattr(store, operation)(_REFERENCE)


@pytest.mark.parametrize("blob", [b"", b"\xff", b"x" * 2561])
def test_malformed_stored_blob_is_rejected_and_freed(fake_vault, blob):
    store, api, _ = fake_vault
    api.values["career-sim/byok/" + _REFERENCE] = blob
    with pytest.raises(vault.CredentialError):
        store.read(_REFERENCE)
    assert api.frees == 1


def test_win32_bindings_use_wide_generic_credential_apis(monkeypatch):
    class Function:
        def __call__(self, *args):
            return 1

    library = SimpleNamespace(
        **{name: Function() for name in ("CredWriteW", "CredReadW", "CredDeleteW", "CredFree")}
    )
    loads = []

    def load(name, **kwargs):
        loads.append((name, kwargs))
        return library

    monkeypatch.setattr(ctypes, "WinDLL", load, raising=False)
    api = _REAL_WIN32_API()
    assert loads == [("advapi32", {"use_last_error": True})]
    assert api.CredWriteW.argtypes == [ctypes.POINTER(vault._CREDENTIALW), ctypes.c_uint32]
    assert api.CredReadW.argtypes[-1] == ctypes.POINTER(ctypes.POINTER(vault._CREDENTIALW))
    assert api.CredDeleteW.argtypes[0] is ctypes.c_wchar_p
    assert api.CredFree.restype is None
