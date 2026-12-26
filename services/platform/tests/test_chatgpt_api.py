"""本机 ChatGPT 管理接口。身份提供方、安全存储和系统浏览器均用替身。"""

import json
import uuid
import webbrowser
from pathlib import Path
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from sqlalchemy import select

from career_sim.api.app import create_app
from career_sim.config import Settings
from career_sim.domain.models import Account, IdempotencyRecord, Principal
from career_sim.providers import chatgpt_login
from career_sim.usecases import privacy
from test_byok_api import ClientAddress, MemoryCredentials, headers, register

PATH = "/api/v1/me/chatgpt"
API = Path(__file__).resolve().parents[3] / "contracts/openapi/v1.json"
PRIVATE = "synthetic-private-field"
PROBE = {"registrationId": "saved", "connectionId": "slot", "modelId": "model-1", "confirmCost": True}


@pytest.fixture()
def local(sqlite_session_factory, monkeypatch):
    actions = Mock()
    for name in ("status", "login", "cancel", "logout", "configure", "refresh_models", "purge", "probe"):
        monkeypatch.setattr(chatgpt_login, name, getattr(actions, name))
    monkeypatch.setattr(webbrowser, "open_new_tab", actions.open_usage)
    actions.open_usage.return_value = True
    actions.status.return_value = {
        "available": True, "connected": True, "enabled": True, "sharing": True, "pending": False,
        "email": "user@example.org", "modelId": "model-1", "connectionId": "slot", "error": None,
        "models": [{"id": "model-1", "name": "Test", "private": PRIVATE}],
        "registrations": [{"id": "saved", "email": "user@example.org", "private": PRIVATE}],
        "activeRegistrationId": "saved", "private": PRIVATE,
    }
    app = create_app(Settings(provider_mode="auto"), session_factory=sqlite_session_factory, credential_store=MemoryCredentials())
    client = TestClient(ClientAddress(app), base_url="http://127.0.0.1")
    register(client, "chatgpt-account")
    with sqlite_session_factory() as session:
        pid = session.scalars(select(Account.principal_id)).one()
    return client, actions, pid


def test_chatgpt_route_inventory_and_account_isolation(local, sqlite_session_factory):
    client, actions, pid = local
    contract = json.loads(API.read_text(encoding="utf-8"))["paths"]
    expected = {
        (method, "/api/v1" + path): spec["operationId"]
        for path, methods in contract.items() if path.startswith("/me/chatgpt")
        for method, spec in methods.items()
    }
    registered = {
        (method, path): spec["operationId"]
        for path, methods in client.app.app.openapi()["paths"].items() if path.startswith(PATH)
        for method, spec in methods.items()
    }
    assert registered == expected and len(registered) == 8
    other = TestClient(client.app, base_url="http://127.0.0.1")
    register(other, "second-chatgpt-account")
    with sqlite_session_factory() as session:
        second_pid = session.scalars(select(Account.principal_id).where(Account.principal_id != pid)).one()
    key = uuid.uuid4().hex
    for browser, owner in ((client, pid), (other, second_pid)):
        assert browser.post(PATH + "/cancel", json={}, headers=headers(browser, key)).status_code == 200
        actions.cancel.assert_called_with(owner)
        actions.status.assert_called_with(owner)
    assert actions.cancel.call_count == 2


def test_contract_and_idempotent_management(local, sqlite_session_factory):
    client, actions, pid = local
    contract = json.loads(API.read_text(encoding="utf-8"))
    schema = Draft202012Validator(contract["components"]["schemas"]["ChatGPTConnection"])
    read = client.get(PATH)
    assert read.status_code == 200
    assert read.headers["Cache-Control"] == "no-store" and PRIVATE not in read.text
    schema.validate(read.json())
    actions.status.assert_called_once_with(pid)
    cases = [
        ("login", {"registrationId": "saved"}, actions.login),
        ("configure", {"modelId": "model-1", "enabled": True}, actions.configure),
        ("refresh", {}, actions.refresh_models),
        ("cancel", {}, actions.cancel),
        ("usage", {}, actions.open_usage),
        ("logout", {}, actions.logout),
    ]
    for action, body, operation in cases:
        path = f"{PATH}/{action}"
        auth = headers(client)
        for _ in range(2):
            result = client.post(path, json=body, headers=auth)
            assert result.status_code == 200, result.text
            assert result.headers["Cache-Control"] == "no-store" and PRIVATE not in result.text
            schema.validate(result.json())
        if action == "login":
            operation.assert_called_once_with(pid, registration_id="saved", new_account=False)
        elif action == "configure":
            operation.assert_called_once_with(pid, "model-1", True)
        elif action == "usage":
            operation.assert_called_once_with("https://chatgpt.com/settings/usage")
        else:
            operation.assert_called_once_with(pid)
    with sqlite_session_factory() as session:
        assert PRIVATE not in json.dumps(session.scalars(select(IdempotencyRecord.response_body)).all())
    configured = headers(client)
    assert client.post(PATH + "/login", headers=configured).status_code == 200
    actions.login.assert_called_with(pid, registration_id=None, new_account=False)
    assert client.post(PATH + "/login", json={"newAccount": True}, headers=configured).status_code == 409
    assert client.post(PATH + "/login", json={"newAccount": True}, headers=headers(client)).status_code == 200
    actions.login.assert_called_with(pid, registration_id=None, new_account=True)


def test_guest_remote_and_untrusted_requests_cannot_open_browser(local):
    client, actions, _ = local
    path = PATH + "/usage"
    assert client.post(path, headers={"Idempotency-Key": uuid.uuid4().hex}).status_code == 403
    assert client.post(path, headers={**headers(client), "Origin": "https://other.invalid"}).status_code == 403
    assert client.post(path, headers={**headers(client), "Idempotency-Key": ""}).status_code == 422
    assert client.get(PATH, headers={"Host": "other.invalid"}).status_code == 403
    assert client.get(PATH, headers={"Origin": "https://other.invalid"}).status_code == 403
    assert client.get(PATH, headers={"Forwarded": "for=127.0.0.1"}).status_code == 403
    remote = TestClient(ClientAddress(client.app.app, "192.168.1.50"), base_url="http://127.0.0.1")
    remote.cookies.update(dict(client.cookies))
    assert remote.post(path, headers=headers(client)).status_code == 403
    other = TestClient(client.app, base_url="http://127.0.0.1")
    assert other.get(PATH).status_code == 401
    other.post("/api/v1/auth/guest", json={}, headers={"Idempotency-Key": uuid.uuid4().hex})
    assert other.get(PATH).status_code == 403
    assert other.post(path, headers=headers(other)).status_code == 403
    assert actions.mock_calls == []


def test_probe_requires_explicit_confirmation_and_matching_enabled_connection(local):
    client, actions, _ = local
    path = PATH + "/test"
    assert client.post(path, json=PROBE).status_code == 403
    for body in (
        {}, {**PROBE, "confirmCost": 1}, {**PROBE, "confirmCost": False},
        {**PROBE, "confirmCost": "true"}, {**PROBE, "prompt": PRIVATE},
        {**PROBE, "url": PRIVATE}, {**PROBE, "principalId": PRIVATE},
    ):
        rejected = client.post(path, json=body, headers=headers(client))
        assert rejected.status_code == 422 and PRIVATE not in rejected.text
    original = actions.status.return_value
    for key, wrong in (
        ("enabled", False), ("connected", False), ("sharing", False), ("available", False),
        ("models", []), ("pending", True), ("activeRegistrationId", "other"),
        ("connectionId", "replaced"), ("modelId", "model-2"),
    ):
        actions.status.return_value = {**original, key: wrong}
        assert client.post(path, json=PROBE, headers=headers(client)).status_code == 412
    actions.probe.assert_not_called()


@pytest.mark.parametrize(("environment", "mode"), [("production", "auto"), ("local", "mock")])
def test_probe_blocked_outside_personal_plan_modes(local, environment, mode):
    client, actions, _ = local
    client.app.app.state.settings = Settings(environment=environment, provider_mode=mode)
    assert client.post(PATH + "/test", json=PROBE, headers=headers(client)).status_code == 403
    actions.probe.assert_not_called()


def test_probe_claims_receipt_before_dispatch_and_never_repeats(local, sqlite_session_factory):
    client, actions, pid = local
    auth = headers(client)
    another_key = headers(client)
    contract = json.loads(API.read_text(encoding="utf-8"))
    schema = Draft202012Validator(contract["components"]["schemas"]["ChatGPTConnectionTestRequest"])
    schema.validate(PROBE)
    assert not schema.is_valid({**PROBE, "confirmCost": 1})
    assert not schema.is_valid({**PROBE, "prompt": PRIVATE})

    def run(*args, **kwargs):
        with sqlite_session_factory() as session:
            receipt = session.scalars(select(IdempotencyRecord).where(
                IdempotencyRecord.path == PATH + "/test"
            )).one()
            assert receipt.response_status == 202 and receipt.response_body["status"] == "testing"
        repeated = client.post(PATH + "/test", json=PROBE, headers=auth)
        assert repeated.status_code == 202 and repeated.json()["status"] == "testing"
        assert repeated.headers["Cache-Control"] == "no-store"
        parallel = client.post(PATH + "/test", json=PROBE, headers=another_key)
        assert parallel.status_code == 429 and "进行" in parallel.text
        return 126

    actions.probe.side_effect = run
    for _ in range(2):
        result = client.post(PATH + "/test", headers=auth, json=PROBE)
        assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store"
        assert result.json()["status"] == "connected" and result.json()["latencyMs"] == 126
        assert result.json()["modelId"] == "model-1"
        assert set(result.json()) == {"status", "modelId", "latencyMs", "message"}
        assert PRIVATE not in result.text
    actions.probe.assert_called_once_with(
        pid, registration_id="saved", connection_id="slot", model_id="model-1"
    )
    assert client.post(PATH + "/test", headers=auth, json={**PROBE, "modelId": "other"}).status_code == 409


def test_probe_discards_result_after_account_switch(local):
    client, actions, _ = local

    def switch(*args, **kwargs):
        actions.status.return_value = {**actions.status.return_value, "activeRegistrationId": "other"}
        return 150

    actions.probe.side_effect = switch
    result = client.post(PATH + "/test", json=PROBE, headers=headers(client))
    assert result.json()["status"] == "superseded" and "latencyMs" not in result.json()


def test_probe_reports_quota_once_without_exposing_credentials(local):
    from career_sim.providers.openai_compatible import ProviderTestError

    client, actions, _ = local
    actions.probe.side_effect = ProviderTestError("rate_limited")
    auth = headers(client)
    for _ in range(2):
        result = client.post(PATH + "/test", json=PROBE, headers=auth)
        assert result.json()["status"] == "rate_limited"
        assert "管理用量" in result.json()["message"] and PRIVATE not in result.text
    assert actions.probe.call_count == 1


@pytest.mark.parametrize("code,notice", [
    ("incomplete", "未完成"), ("refused", "拒绝"), ("usage_unavailable", "暂时无法查询"),
    ("unsupported", "接口"), ("unsafe_endpoint", "网络解析"),
])
def test_probe_reports_terminal_model_outcome(local, code, notice):
    from career_sim.providers.openai_compatible import ProviderTestError

    client, actions, _ = local
    actions.probe.side_effect = ProviderTestError(code)
    response = client.post(PATH + "/test", json=PROBE, headers=headers(client))
    assert response.json()["status"] == code and notice in response.json()["message"]


def test_reject_unexpected_fields_or_destinations_and_handle_provider_errors(local):
    client, actions, _ = local
    assert client.post(PATH + "/usage?url=other", headers=headers(client)).status_code == 422
    for action, body in (
        ("usage", {"url": "https://other.invalid"}), ("cancel", {"principalId": "other"}),
        ("login", {"apiKey": PRIVATE}), ("login", {"registrationId": "saved", "newAccount": True}),
        ("configure", {"modelId": "", "enabled": True}),
        ("configure", {"modelId": "model-1", "enabled": "yes"}),
    ):
        result = client.post(f"{PATH}/{action}", json=body, headers=headers(client))
        assert result.status_code == 422 and PRIVATE not in result.text
    assert actions.mock_calls == []
    actions.login.side_effect = chatgpt_login.ChatGPTError("请先完成或取消当前登录。")
    error = client.post(PATH + "/login", json={}, headers=headers(client))
    assert error.status_code == 422 and "请先完成或取消" in error.text
    actions.open_usage.return_value = False
    assert client.post(PATH + "/usage", headers=headers(client)).status_code == 422


def test_account_purge_cleans_only_its_registrations_and_propagates_cleanup_errors(local, sqlite_session_factory):
    client, actions, pid = local
    second = TestClient(client.app, base_url="http://127.0.0.1")
    register(second, "different-account")
    with sqlite_session_factory() as session:
        actions.purge.side_effect = chatgpt_login.ChatGPTError("本机存储不可用")
        with pytest.raises(chatgpt_login.ChatGPTError):
            privacy.purge_account_data(session, session.get(Principal, pid), credential_store=MemoryCredentials())
        session.rollback()
        actions.purge.assert_called_once_with(pid)
        actions.purge.reset_mock(side_effect=True)
        privacy.purge_account_data(session, session.get(Principal, pid), credential_store=MemoryCredentials())
        session.commit()
        actions.purge.assert_called_once_with(pid)
        assert session.scalars(select(Account.principal_id)).one() != pid
