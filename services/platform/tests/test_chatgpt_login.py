"""使用临时目录、一次性测试密钥和本地回调，不打开浏览器或连接真实账号。"""
from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from http.client import HTTPConnection
from urllib.parse import parse_qsl, urlencode, urlsplit

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from career_sim.providers import chatgpt_login as auth
from career_sim.providers import openai_compatible as protocol


@pytest.fixture
def flow(tmp_path, monkeypatch):
    # 仅替换传输与系统浏览器，Windows 走真实当前用户 DPAPI，不访问已保存账户。
    if not auth._available():
        pytest.skip("需要 Windows DPAPI")
    monkeypatch.setenv("CAREER_SIM_DATA_DIR", str(tmp_path))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    state = {"requests": [], "url": {}, "subject": "tester", "client": "oaiapp_first",
             "scope": "resource.invoke offline_access chatgpt.tokens.use.direct", "models": ["model-a"]}

    def call(endpoint, *, form=None, bearer=None):
        state["requests"].append((endpoint, form, bearer))
        if endpoint == auth._JWKS:
            return {"keys": [{**jwk, "kid": "key1", "alg": "RS256"}]}
        if endpoint == auth._MODELS:
            assert bearer in ("access-one", "access-two")
            return {"models": [
                {"slug": "hidden", "visibility": "hide", "display_name": "Hidden"},
                *[{"slug": model, "display_name": model.upper(), "visibility": "list"}
                  for model in state["models"]],
            ]}
        if endpoint == auth._REVOKE:
            if state.get("revoke_error"):
                raise auth._RequestError(state["revoke_error"])
            return {}
        assert endpoint == auth._TOKEN
        assert form["client_id"] == state["client"] and form["resource"] == auth._RESOURCE
        if form["grant_type"] == "refresh_token":
            assert form["refresh_token"] == "refresh-one" and "scope" not in form
            if state.get("refresh_error"):
                raise auth._RequestError(state["refresh_error"])
            return {"token_type": "Bearer", "access_token": "access-two",
                    "refresh_token": "refresh-two", "expires_in": 3600}
        if state.get("exchange_error"):
            raise auth._RequestError(state["exchange_error"])
        assert form["redirect_uri"] == state["url"]["redirect_uri"]
        assert auth._challenge(form["code_verifier"]) == state["url"]["code_challenge"]
        claims = {"iss": auth._ISSUER, "aud": state["client"], "sub": state["subject"],
                  "exp": int(time.time()) + 3600, "nonce": state["url"]["nonce"],
                  "email": "user@example.test", **state.get("overrides", {})}
        token = jwt.encode(claims, state.get("signing_key", key), algorithm="RS256", headers={"kid": "key1"})
        return {"token_type": "Bearer", "access_token": "access-one",
                "refresh_token": "refresh-one", "expires_in": state.get("ttl", 3600),
                "scope": state["scope"], "id_token": token}

    def browser(url):
        parsed = urlsplit(url)
        assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == auth._AUTHORIZE
        state["url"] = dict(parse_qsl(parsed.query))

    monkeypatch.setattr(auth, "_request", call)
    monkeypatch.setattr(auth, "_launch_browser", browser)
    return state


def _return(flow, principal, **changes):
    params = flow["url"]
    callback = urlsplit(params["redirect_uri"])
    assert callback.hostname == "127.0.0.1" and callback.path == "/auth/callback"
    result = {"state": params["state"], "code": "temporary-code", **changes}
    if params["client_id"] == "dynamic_agent_client":
        result["client_id"] = flow["client"]
    conn = HTTPConnection(callback.hostname, callback.port, timeout=3)
    try:
        conn.request("GET", f"{callback.path}?{urlencode(result)}")
        response = conn.getresponse()
        assert b"temporary-code" not in response.read()
        if response.status != 200:
            return response.status
    finally:
        conn.close()
    until = time.monotonic() + 4
    while auth.status(principal)["pending"] and time.monotonic() < until:
        threading.Event().wait(0.02)
    assert not auth.status(principal)["pending"]
    return response.status


def test_registration_model_choice_isolation_and_logout(flow, tmp_path):
    p, other = uuid.uuid4(), uuid.uuid4()
    auth.login(p)
    query = flow["url"]
    assert query["client_id"] == "dynamic_agent_client" and query["agent_name_hint"]
    assert query["ext_agent_host_id"].startswith("urn:uuid:")
    assert query["code_challenge_method"] == "S256"
    assert _return(flow, p, state="unrelated") == 400
    assert auth.status(p)["pending"] and not flow["requests"]
    assert _return(flow, p) == 200
    status = auth.status(p)
    assert status["sharing"] and status["connected"] and not status["enabled"]
    assert status["models"] == [{"id": "model-a", "name": "MODEL-A"}]
    assert status["email"] == "user@example.test" and len(status["registrations"]) == 1
    assert "access-one" not in str(status) and "refresh-one" not in str(status)
    assert all(b"refresh-one" not in f.read_bytes() and b"user@example" not in f.read_bytes()
               for f in tmp_path.rglob("*") if f.is_file())
    with pytest.raises(auth.ChatGPTError):
        auth.access_token(p, status["connectionId"])
    with pytest.raises(auth.ChatGPTError):
        auth.configure(p, "hidden", True)
    auth.configure(p, "model-a", True)
    connection = auth.status(p)["connectionId"]
    assert auth.access_token(p, connection) == "access-one"
    assert not auth.status(other)["connected"]
    with pytest.raises(auth.ChatGPTError):
        auth.access_token(other, connection)
    with pytest.raises(auth.ChatGPTError):
        auth.access_token(p, str(uuid.uuid4()))
    auth.logout(p)
    assert flow["requests"][-1][1] == {
        "token": "refresh-one", "token_type_hint": "refresh_token", "client_id": flow["client"],
    }
    assert not auth.status(p)["connected"]
    auth.login(p)
    renewed = flow["url"]
    assert renewed["client_id"] == flow["client"] and "id_token_hint" not in renewed
    assert renewed["ext_agent_host_id"] == query["ext_agent_host_id"]
    assert all(renewed[key] != query[key] for key in ("state", "nonce", "code_challenge"))
    auth.cancel(p)
    assert not auth.status(p)["pending"]
    auth.purge(p)
    auth.purge(p)
    assert auth.status(p)["registrations"] == []


@pytest.mark.parametrize("overrides", [{"iss": "https://invalid.example"}, {"aud": "other"},
                                        {"nonce": "wrong"}, {"exp": 1}, {"sub": ""}])
def test_invalid_identity_never_connects_or_discovers_models(flow, overrides):
    principal = uuid.uuid4()
    flow["overrides"] = overrides
    auth.login(principal)
    _return(flow, principal)
    state = auth.status(principal)
    assert not state["connected"] and state["error"]
    assert all(endpoint != auth._MODELS for endpoint, _, _ in flow["requests"])


def test_declined_and_identity_only_grants(flow):
    principal = uuid.uuid4()
    auth.login(principal)
    _return(flow, principal, error="access_denied")
    assert not flow["requests"] and auth.status(principal)["error"]
    flow["scope"] = "openid profile email"
    auth.login(principal)
    _return(flow, principal, scope="chatgpt.tokens.use.direct resource.invoke")
    state = auth.status(principal)
    assert state["connected"] and not state["sharing"]
    with pytest.raises(auth.ChatGPTError):
        auth.refresh_models(principal)
    assert all(endpoint != auth._MODELS for endpoint, _, _ in flow["requests"])
    auth.login(principal)
    assert flow["url"]["prompt"] == "consent"
    auth.cancel(principal)


def test_rotation_serialized_and_model_removal_disables_dispatch(flow):
    principal = uuid.uuid4()
    flow["ttl"] = 30
    auth.login(principal)
    _return(flow, principal)
    auth.configure(principal, "model-a", True)
    connection = auth.status(principal)["connectionId"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert list(pool.map(lambda _: auth.access_token(principal, connection), range(3))) == ["access-two"] * 3
    assert sum(bool(form and form.get("grant_type") == "refresh_token") for _, form, _ in flow["requests"]) == 1
    flow["models"] = ["model-b"]
    auth.refresh_models(principal)
    assert not auth.status(principal)["enabled"]
    auth.configure(principal, "model-b", True)
    with pytest.raises(auth.ChatGPTError):
        auth.access_token(principal, connection)
    auth.logout(principal)
    assert flow["requests"][-1][1]["token"] == "refresh-two"


def test_account_switch_validation_and_transient_refresh(flow):
    p = uuid.uuid4()
    flow["ttl"] = 30
    auth.login(p)
    _return(flow, p)
    auth.configure(p, "model-a", True)
    original = auth.status(p)
    auth.login(p)
    assert "agent_name_hint" not in flow["url"] and flow["url"]["id_token_hint"]
    flow["subject"] = "other"
    _return(flow, p)
    assert auth.status(p)["connectionId"] == original["connectionId"]
    assert auth.status(p)["error"]
    flow["refresh_error"] = "temporary"
    with pytest.raises(auth.ChatGPTError):
        auth.access_token(p, original["connectionId"])
    assert auth.status(p)["connected"]
    flow["refresh_error"] = "invalid_grant"
    with pytest.raises(auth.ChatGPTError):
        auth.access_token(p, original["connectionId"])
    assert not auth.status(p)["connected"]
    flow["client"] = "oaiapp_second"
    auth.login(p, new_account=True)
    _return(flow, p)
    assert len(auth.status(p)["registrations"]) == 2
    with pytest.raises(auth.ChatGPTError):
        auth.access_token(p, original["connectionId"])


def test_wrong_signature_is_rejected_before_discovery(flow):
    principal = uuid.uuid4()
    flow["signing_key"] = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    auth.login(principal)
    _return(flow, principal)
    status = auth.status(principal)
    assert not status["connected"] and status["error"] == auth._IDENTITY_ERROR
    assert all(endpoint != auth._MODELS for endpoint, _, _ in flow["requests"])


def test_invalid_code_retries_issued_client_without_saving_identity(flow):
    principal = uuid.uuid4()
    flow["exchange_error"] = "invalid_grant"
    auth.login(principal)
    initial = flow["url"]
    _return(flow, principal)
    status = auth.status(principal)
    assert not status["connected"] and not status["registrations"]
    assert "授权码已失效" in status["error"]
    del flow["exchange_error"]
    auth.login(principal)
    assert flow["url"]["client_id"] == flow["client"]
    assert all(initial[k] != flow["url"][k] for k in ("nonce", "state", "code_challenge"))
    assert "agent_name_hint" not in flow["url"]
    _return(flow, principal)
    assert auth.status(principal)["connected"]


def test_status_without_a_subscription_does_not_write_or_require_a_writable_profile(flow, tmp_path, monkeypatch):
    principal = uuid.uuid4()
    folder = tmp_path / "chatgpt"
    state = auth.status(principal)
    assert state["available"] and not state["enabled"] and not state["error"]
    assert not folder.exists()

    def deny_new_folder(*args, **kwargs):
        raise PermissionError("synthetic directory is read-only")

    with monkeypatch.context() as readonly:
        readonly.setattr(type(folder), "mkdir", deny_new_folder)
        state = auth.status(principal)
        assert state["available"] and not state["connected"] and not state["error"]
        with pytest.raises(auth.ChatGPTError, match="本机安全存储"):
            auth.login(principal)
    assert not flow["requests"] and not folder.exists()


def test_inspecting_a_new_principal_creates_no_lock_even_during_first_login(flow, tmp_path, monkeypatch):
    owner = uuid.uuid4()
    auth.login(owner)
    try:
        folder = tmp_path / "chatgpt"
        before = set(folder.iterdir())
        def deny_lock(*args, **kwargs):
            raise PermissionError("read-only lock directory")

        with monkeypatch.context() as readonly:
            readonly.setattr(auth, "FileLock", deny_lock)
            assert auth.status(owner)["pending"]
            another = auth.status(uuid.uuid4())
        assert not another["pending"] and not another["enabled"] and not another["error"]
        assert set(folder.iterdir()) == before
    finally:
        auth.cancel(owner)


def test_cannot_assume_no_subscription_when_profile_check_fails(flow, tmp_path, monkeypatch):
    principal = uuid.uuid4()
    path = tmp_path / "chatgpt" / f"{principal.hex}.bin"
    stat = type(path).stat

    def deny_profile(target, *args, **kwargs):
        if target == path:
            raise PermissionError("private-error")
        return stat(target, *args, **kwargs)

    with monkeypatch.context() as denied:
        denied.setattr(type(path), "stat", deny_profile)
        state = auth.status(principal)
    assert not state["available"] and state["error"] == auth._STORE_ERROR
    assert "private-error" not in str(state)


def test_unreadable_storage_fails_closed_but_can_be_purged(flow, tmp_path):
    principal = uuid.uuid4()
    auth.login(principal)
    _return(flow, principal)
    connection = auth.status(principal)["connectionId"]
    path = tmp_path / "chatgpt" / f"{principal.hex}.bin"
    path.write_bytes(b"damaged test fixture")
    status = auth.status(principal)
    assert status["error"] == auth._STORE_ERROR and not status["available"]
    assert not status["connected"] and not status["registrations"] and not status["email"]
    assert str(tmp_path) not in str(status)
    with pytest.raises(auth.ChatGPTError, match="本机安全存储"):
        auth.access_token(principal, connection)
    auth.purge(principal)
    assert not path.exists() and auth.status(principal)["available"]


def test_unconfirmed_remote_logout_warns_and_discards_tokens(flow):
    principal = uuid.uuid4()
    auth.login(principal)
    _return(flow, principal)
    flow["revoke_error"] = "temporary"
    auth.logout(principal)
    status = auth.status(principal)
    assert status["error"] == auth._REVOKE_ERROR and not status["connected"]
    assert sum(endpoint == auth._REVOKE for endpoint, _, _ in flow["requests"]) == 2
    auth.login(principal)
    assert "id_token_hint" not in flow["url"]
    auth.cancel(principal)


def test_transport_uses_fixed_destination_and_redacts_remote_error(monkeypatch):
    requests = []

    class Denied:
        status = 400

        def __init__(self, host, timeout):
            assert host == "auth.openai.com" and timeout

        def request(self, method, path, data, headers):
            requests.append((method, path, data, headers))

        def getresponse(self):
            return self

        def read(self, limit):
            return b'{"error":"invalid_grant","error_description":"private-content"}'

        def close(self):
            pass

    monkeypatch.setattr(auth, "HTTPSConnection", Denied)
    with pytest.raises(auth.ChatGPTError):
        auth._request("https://example.invalid/", bearer="private-content")
    with pytest.raises(auth.ChatGPTError):
        auth._request(auth._JWKS, bearer="private-content")
    with pytest.raises(auth._RequestError) as failed:
        auth._request(auth._TOKEN, form={"code": "private-content"})
    assert len(requests) == 1 and requests[0][:2] == ("POST", "/api/accounts/oauth/token")
    assert "Authorization" not in requests[0][3]
    assert failed.value.code == "invalid_grant"
    assert "private-content" not in str(failed.value)


def _worker_refresh(principal, connection, folder):
    """独立 worker，轮替凭据仅允许消费一次，禁用所有外部请求。"""
    def exchange(endpoint, *, form=None):
        assert endpoint == auth._TOKEN and form["refresh_token"] == "refresh-one"
        (folder / "consumed").touch(exist_ok=False)
        threading.Event().wait(0.15)
        return {"token_type": "Bearer", "access_token": "access-two",
                "refresh_token": "refresh-two", "expires_in": 3600}

    auth._request = exchange
    assert auth._root() == folder / "chatgpt"
    return auth.access_token(principal, connection) == "access-two"


def test_separate_processes_share_rotated_session(flow, tmp_path):
    principal = uuid.uuid4()
    flow["ttl"] = 30
    auth.login(principal)
    _return(flow, principal)
    auth.configure(principal, "model-a", True)
    connection = auth.status(principal)["connectionId"]
    with ProcessPoolExecutor(max_workers=2) as pool:
        calls = [pool.submit(_worker_refresh, principal, connection, tmp_path) for _ in range(2)]
        assert all(job.result(timeout=15) for job in calls)
    assert (tmp_path / "consumed").exists()
    auth.logout(principal)
    assert flow["requests"][-1][1]["token"] == "refresh-two"


def test_probe_uses_only_approved_account_and_fixed_synthetic_input(flow, monkeypatch):
    requests = []

    def send(**kwargs):
        requests.append(kwargs)
        return 200, (
            b'data: {"type":"response.completed","response":{"status":"completed",'
            b'"output":[{"type":"message","content":[{"type":"output_text","text":"OK"}]}]}}\n\n'
        ), 72

    monkeypatch.setattr(protocol, "_dispatch_request", send)
    principal = uuid.uuid4()
    auth.login(principal)
    _return(flow, principal)
    status = auth.status(principal)
    selected = {"registration_id": status["activeRegistrationId"], "connection_id": status["connectionId"],
                "model_id": "model-a"}
    with pytest.raises(auth.ChatGPTError):
        auth.probe(principal, **selected)
    auth.configure(principal, "model-a", True)
    for key in selected:
        with pytest.raises(auth.ChatGPTError):
            auth.probe(principal, **{**selected, key: "other"})
    with pytest.raises(auth.ChatGPTError):
        auth.probe(uuid.uuid4(), **selected)
    assert not requests
    assert auth.probe(principal, **selected) == 72
    assert len(requests) == 1
    request = requests[0]
    assert request["normalized_url"] == auth._RESOURCE and request["endpoint_suffix"] == "/responses"
    assert request["headers"]["Authorization"] == "Bearer access-one" and not request["allow_local"]
    assert json.loads(request["body"]) == {
        "model": "model-a", "store": False, "stream": True,
        "input": [{"role": "developer", "content": "仅回复 OK。"}, {"role": "user", "content": "连接测试"}],
    }


@pytest.mark.parametrize(("status", "body", "code"), [
    (429, b"secret", "rate_limited"),
    (403, b"secret", "auth_failed"),
    (403, b'{"error":{"code":"subscription_sharing_route_not_supported","message":"secret"}}', "unsupported"),
    (503, b'{"error":{"code":"subscription_sharing_usage_unavailable"}}', "usage_unavailable"),
    (503, b'{"error":{"code":"subscription_sharing_user_unavailable"}}', "provider_error"),
    (401, b'{"error":{"code":"subscription_sharing_route_not_supported"}}', "auth_failed"),
    (403, b'{"error":{"code":["subscription_sharing_route_not_supported"]}}', "auth_failed"),
    (403, b'{"error":{"code":"secret","code":"subscription_sharing_route_not_supported"}}', "auth_failed"),
    (200, b'data: {"type":"error","code":"subscription_sharing_usage_limit_exceeded"}\n\n', "rate_limited"),
    (200, b'data: {"type":"response.failed","response":{"error":{"code":"subscription_sharing_usage_unavailable"}}}\n\n', "usage_unavailable"),
    (200, b'data: {"type":"response.failed","response":{"error":{"code":"subscription_sharing_invalid_user"}}}\n\n', "auth_failed"),
    (200, b'data: {"type":"response.output_text.delta","delta":"OK"}\n\n', "invalid_response"),
    (200, b'data: {"type":"response.completed","response":{"status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"secret"}]}]}}\n\n', "invalid_response"),
])
def test_probe_rejects_failures_without_retries_or_raw_text(monkeypatch, status, body, code):
    requests = []

    def send(**kwargs):
        requests.append(kwargs)
        return status, body, 12

    monkeypatch.setattr(protocol, "_dispatch_request", send)
    with pytest.raises(protocol.ProviderTestError) as failed:
        protocol.probe_chatgpt_plan("model-b", "secret")
    assert failed.value.code == code and "secret" not in str(failed.value)
    assert len(requests) == 1
