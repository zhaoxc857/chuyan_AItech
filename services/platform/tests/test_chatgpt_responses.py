"""订阅使用边界。所有身份、响应和额度错误均为内存替身。"""

import json
import socket
import uuid

import pytest

from career_sim.config import Settings
from career_sim.providers import chatgpt_login
from career_sim.providers import openai_compatible as transport
from career_sim.providers.base import ProviderError, ProviderUnavailable
from career_sim.providers.profiles import is_snapshot_profile_valid
from career_sim.providers.resolver import ProviderProfileDriftError, ProviderResolver
from cloud_http_peer import http_response, install_http_peer


def _frame(kind, **fields):
    return f"event: {kind}\r\ndata: {json.dumps(dict(type=kind, **fields))}\r\n\r\n".encode()


def _complete(**part):
    return _frame(
        "response.completed",
        response={
            "status": "completed",
            "output": [{"type": "reasoning"}, {"type": "message", "content": [part]}],
            "usage": {"input_tokens": 5, "output_tokens": 3},
        },
    )


def _dns_results(monkeypatch, *addresses):
    def resolve(host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, port))
                for ip in addresses]

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: pytest.fail("unexpected connection"))


@pytest.mark.parametrize("ip", [
    "127.0.0.1", "192.168.1.1", "169.254.169.254", "192.0.2.7", "0.0.0.0", "100.64.0.1"
])
def test_plan_direct_dns_denies_nonpublic_and_mixed_destinations(monkeypatch, ip):
    _dns_results(monkeypatch, "198.18.0.9", ip)
    with pytest.raises(transport.ProviderTestError) as failure:
        transport.probe_chatgpt_plan("plan-test", "PRIVATE-TOKEN")
    assert failure.value.code == "unsafe_endpoint"


@pytest.mark.parametrize("host,path", [
    ("example.org", "/responses"), ("api.openai.com", "/chat/completions"),
    ("api.openai.com", "/audio/transcriptions"), ("api.deepseek.com", "/responses"),
    ("api.deepseek.com", "/chat/completions/extra"), ("api.deepseek.com.example", "/chat/completions"),
])
def test_plan_proxy_never_applies_to_configurable_providers(monkeypatch, host, path):
    monkeypatch.setattr(transport, "plan_tunnel", lambda host: pytest.fail("unexpected proxy"))
    _dns_results(monkeypatch, "198.18.0.9")
    with pytest.raises(transport.ProviderTestError) as failure:
        transport._dispatch_request(
            normalized_url=f"https://{host}/v1", endpoint_suffix=path, headers={}, body=b"{}",
            timeout_seconds=1, allow_local=False, max_response_bytes=512,
        )
    assert failure.value.code == "unsafe_endpoint"


@pytest.mark.parametrize("status,code,expected", [
    (403, "subscription_sharing_route_not_supported", "unsupported"),
    (403, "subscription_sharing_user_not_eligible", "auth_failed"),
    (401, "subscription_sharing_route_not_supported", "auth_failed"),
    (503, "subscription_sharing_usage_unavailable", "usage_unavailable"),
    (503, "token_sharing_usage_unavailable", "usage_unavailable"),
    (503, "subscription_sharing_user_unavailable", "provider_error"),
    (503, "subscription_sharing_route_not_supported", "provider_error"),
    (429, "subscription_sharing_usage_limit_exceeded", "rate_limited"),
])
@pytest.mark.parametrize("chunked", [False, True])
def test_plan_http_probe_reads_only_recognized_error_codes(monkeypatch, status, code, expected, chunked):
    body = json.dumps({"error": {"code": code, "message": "PRIVATE-REPLY"}}).encode()
    packet = http_response(status, body)
    if chunked:
        wire = b"".join(b"%x\r\n" % len(c) + c + b"\r\n" for c in (body[:7], body[7:]))
        packet = http_response(status, wire + b"0\r\n\r\n", headers="Transfer-Encoding: chunked")
    calls = install_http_peer(monkeypatch, lambda *args: packet)
    with pytest.raises(transport.ProviderTestError) as failure:
        transport.probe_chatgpt_plan("plan-test", "PRIVATE-TOKEN")
    assert calls == [("api.openai.com", "/v1/responses")]
    assert failure.value.code == expected
    assert "PRIVATE" not in repr(failure.value) and code not in str(failure.value)


@pytest.mark.parametrize("headers,extra", [
    ("Content-Length: 65537", b""),
    ("Content-Length: invalid", b""),
    ("Content-Length: 600", b""),
    ("Content-Encoding: gzip", b""),
    ("Transfer-Encoding: chunked", b""),
    ("Content-Type: application/json", b" " * 65536),
    ("Content-Type: application/json", b"{}"),
    ("Content-Type: application/json", b"\xff"),
], ids=["large-length", "bad-length", "truncated", "encoded", "bad-chunk", "oversize", "extra", "bad-utf8"])
def test_unusable_error_body_keeps_original_http_classification(monkeypatch, headers, extra):
    body = b'{"error":{"code":"subscription_sharing_route_not_supported"}}' + extra
    calls = install_http_peer(monkeypatch, lambda *args: http_response(403, body, headers=headers))
    with pytest.raises(transport.ProviderTestError) as failure:
        transport.probe_chatgpt_plan("plan-test", "PRIVATE-TOKEN")
    assert len(calls) == 1 and failure.value.code == "auth_failed"


@pytest.mark.parametrize("host,path,status", [
    ("api.deepseek.com", "/chat/completions", 503),
    ("example.org", "/v1/responses", 503),
    ("api.openai.com", "/v1/chat/completions", 403),
    ("api.openai.com", "/v1/responses", 307),
])
def test_other_http_errors_still_discard_body(monkeypatch, host, path, status):
    body = b'{"error":{"code":"subscription_sharing_usage_unavailable","message":"PRIVATE-REPLY"}}'
    calls = install_http_peer(monkeypatch, lambda *args: http_response(status, body))
    result = transport._dispatch_request(
        normalized_url="https://" + host, endpoint_suffix=path, headers={}, body=b"{}",
        timeout_seconds=1, allow_local=False, max_response_bytes=512,
    )
    assert calls == [(host, path)] and result[:2] == (status, b"")


@pytest.mark.parametrize("status,expected", [(200, "timeout"), (403, "auth_failed")])
def test_detached_socket_read_still_honors_deadline(monkeypatch, status, expected):
    # HTTPResponse can own the stream after Connection: close has cleared connection.sock.
    from types import SimpleNamespace

    now = 100.0
    monkeypatch.setattr(transport, "time", SimpleNamespace(monotonic=lambda: now))

    def late_reply(*args):
        nonlocal now
        now += 30.0
        body = (_complete(type="output_text", text="OK") if status == 200 else
                b'{"error":{"code":"subscription_sharing_route_not_supported"}}')
        return http_response(status, body)

    install_http_peer(monkeypatch, late_reply)
    with pytest.raises(transport.ProviderTestError) as failure:
        transport.probe_chatgpt_plan("plan-test", "PRIVATE-TOKEN")
    assert failure.value.code == expected


def test_sse_uses_final_output_once():
    stream = (
        b": keepalive\r\n\r\n"
        + _frame("response.output_text.delta", delta="部分")
        + _complete(type="output_text", text="部分回答")
        + b"data: [DONE]\n\n"
    )
    assert transport._parse_plan_stream(stream) == ("部分回答", 5, 3)


@pytest.mark.parametrize(
    "stream",
    [
        b"",
        b"data: [DONE]\n\n",
        b"data: broken\n\n",
        _frame("response.output_text.delta", delta="单独的片段不算有效回答"),
        _complete(type="refusal", refusal="denied"),
        _frame("response.incomplete"),
        _frame("response.failed", response={"error": {"message": "private-value"}}),
        _frame("error", code="unknown", message="private-value"),
        _frame("response.completed", response={"status": "incomplete"}),
        _complete(type="output_text", text="abc") * 2,
    ],
)
def test_sse_rejects_non_complete_or_ambiguous_output(stream):
    with pytest.raises(transport.ProviderTestError) as failure:
        transport._parse_plan_stream(stream)
    assert "private-value" not in str(failure.value)


@pytest.mark.parametrize("stream", [
    _frame("response.refusal.delta", delta="private-value"),
    _complete(type="refusal", refusal="private-value"),
])
def test_plan_probe_reports_refusal_without_body(stream, monkeypatch):
    monkeypatch.setattr(transport, "_dispatch_request", lambda **kw: (200, stream, 12))
    with pytest.raises(transport.ProviderTestError) as error:
        transport.probe_chatgpt_plan("test", "fake")
    assert error.value.code == "refused" and not error.value.retryable
    assert "private-value" not in str(error.value)


def test_subscription_usage_unavailable_never_retries_partial_reply(monkeypatch):
    event = _frame("response.output_text.delta", delta="partial") + _frame(
        "response.failed", response={"error": {"code": "subscription_sharing_usage_unavailable"}},
    )
    monkeypatch.setattr(transport, "_dispatch_request", lambda **kw: (200, event, 10))
    judge = transport.ChatGPTJudgeProvider(model_id="test", token="opaque", timeout_ms=900)
    with pytest.raises(ProviderError) as error:
        judge._complete(b'{"model":"test","messages":[{"content":"task"},{"content":"hi"}]}', 900)
    assert not error.value.retryable and error.value.detail == "usage_unavailable"
    assert "partial" not in str(error.value)


@pytest.mark.parametrize("status", [200, 401, 403, 429])
def test_usage_and_auth_errors_do_not_auto_retry_or_disclose_payload(monkeypatch, status):
    def dispatch(**options):
        event = _frame("error", code="token_sharing_usage_unavailable", message="private-value")
        return status, event, 10

    monkeypatch.setattr(transport, "_dispatch_request", dispatch)
    actor = transport.ChatGPTActorProvider(model_id="test", token="opaque", timeout_ms=900)
    with pytest.raises(ProviderError) as failure:
        actor._complete(b'{"model":"test","messages":[{"content":"task"},{"content":"hi"}]}', 900)
    assert not failure.value.retryable
    assert "ChatGPT" in str(failure.value)
    assert "private-value" not in str(failure.value)


def test_plan_must_be_enabled_and_match_the_snapshot(sqlite_session, pack, monkeypatch):
    state = {
        "available": True,
        "connected": True,
        "sharing": True,
        "enabled": False,
        "modelId": "example",
        "connectionId": str(uuid.uuid4()),
    }
    monkeypatch.setattr(chatgpt_login, "status", lambda principal: state)
    monkeypatch.setattr(chatgpt_login, "access_token", lambda *a: pytest.fail("不得获取凭据"))
    owner = uuid.uuid4()
    resolver = ProviderResolver(Settings(provider_mode="auto"))

    def resolve():
        return resolver.resolve_runtime_profile(sqlite_session, principal_id=owner, pack=pack)

    assert resolve()["judge"]["provider"] == "mock"
    state["enabled"] = True
    profile = resolve()
    assert is_snapshot_profile_valid(profile, pack.provider_profile)
    assert profile["asr"]["provider"] == "local-sherpa"
    assert "baseUrl" not in profile["judge"]
    assert not is_snapshot_profile_valid(
        {**profile, "actor": {**profile["actor"], "modelId": "other"}}, pack.provider_profile
    )
    for changed in [{"modelId": "other"}, {"connectionId": "another"}, {"enabled": False}]:
        original = state.copy()
        state.update(changed)
        with pytest.raises(ProviderProfileDriftError):
            resolver.resolve_judge(sqlite_session, principal_id=owner, pack=pack, profile=profile)
        state.update(original)
    state["sharing"] = False
    with pytest.raises(ProviderUnavailable):
        resolve()
    state.update(available=False, enabled=False, error="无法读取")
    with pytest.raises(ProviderUnavailable):
        resolve()
    assert resolver.text_providers(sqlite_session, principal_id=owner)["actor"] == "unavailable"


@pytest.mark.parametrize("environment,mode", [("production", "auto"), ("local", "mock")])
def test_plan_disabled_outside_local_auto_or_byok(
    environment, mode, monkeypatch, sqlite_session, pack
):
    monkeypatch.setattr(chatgpt_login, "status", lambda *_: pytest.fail("不应访问本机账号"))
    resolver = ProviderResolver(Settings(environment=environment, provider_mode=mode))
    profile = resolver.resolve_runtime_profile(sqlite_session, principal_id=uuid.uuid4(), pack=pack)
    assert profile["actor"]["provider"] == profile["judge"]["provider"] == "mock"

@pytest.mark.parametrize("status,code,retry", [
    (429, "rate_limit_exceeded", True),
    (429, "", True),
    (200, "rate_limit_exceeded", True),
    (429, "subscription_sharing_usage_limit_exceeded", False),
    (200, "insufficient_quota", False),
])
def test_plan_judge_backs_off_only_on_transient_throttle(monkeypatch, status, code, retry):
    raw = _frame("error", code=code) if status == 200 else json.dumps({"error": {"code": code}}).encode()
    calls = install_http_peer(monkeypatch, lambda *args: http_response(status, raw))
    judge = transport.ChatGPTJudgeProvider(model_id="test", token="opaque", timeout_ms=900)
    with pytest.raises(ProviderError) as error:
        judge._complete(b'{"model":"test","messages":[{"content":"task"},{"content":"hi"}]}', 900)
    assert error.value.detail == "rate_limited" and error.value.retryable is retry
    assert len(calls) == 1
