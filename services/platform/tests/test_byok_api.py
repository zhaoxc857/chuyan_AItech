"""BYOK API 的离线回归；所有凭据与供应商调用均使用合成替身。"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from career_sim.api.app import create_app
from career_sim.config import Settings
from career_sim.domain.models import IdempotencyRecord, ModelConnection
from career_sim.providers.credentials import CredentialError
from career_sim.providers.openai_compatible import ProviderTestError

PATH = "/api/v1/me/model-connection"
SECRET = "synthetic-byok-test-key-not-real"


class ClientAddress:
    def __init__(self, app, address="127.0.0.1"):
        self.app = app
        self.address = address

    async def __call__(self, scope, receive, send):
        scope["client"] = (self.address, 12345)
        await self.app(scope, receive, send)


class MemoryCredentials:
    available = True

    def __init__(self):
        self.values = {}
        self.fail_delete = False
        self.fail_write = False

    def write(self, reference, secret):
        if self.fail_write:
            raise CredentialError()
        self.values[reference] = secret

    def read(self, reference):
        return self.values.get(reference)

    def delete(self, reference):
        if self.fail_delete:
            raise CredentialError()
        self.values.pop(reference, None)


class FakeTester:
    def __init__(self):
        self.calls = []
        self.callback = None
        self.error = None

    def test(self, **kwargs):
        self.calls.append(kwargs)
        if self.callback:
            self.callback()
        if self.error:
            raise self.error
        return {
            "status": "connected", "message": "合成测试通过", "modelId": kwargs["model_id"],
            "latencyMs": 4, "inputTokens": 6, "outputTokens": 2,
        }


@pytest.fixture()
def setup(sqlite_session_factory):
    store, tester = MemoryCredentials(), FakeTester()
    app = create_app(
        Settings(), session_factory=sqlite_session_factory,
        credential_store=store, connection_tester=tester,
    )
    client = TestClient(ClientAddress(app), base_url="http://127.0.0.1")
    register(client, "byok-user")
    return client, store, tester, sqlite_session_factory


def register(client, handle):
    result = client.post("/api/v1/auth/register", json={"handle": handle, "password": "byok-test-passphrase-42"}, headers={"Idempotency-Key": uuid.uuid4().hex})
    assert result.status_code == 201, result.text


def headers(client, key=None):
    csrf = client.get("/api/v1/auth/csrf").json()["csrfToken"]
    return {"X-CSRF-Token": csrf, "Idempotency-Key": key or uuid.uuid4().hex, "Origin": "http://127.0.0.1"}


def save(client, *, revision=0, secret=SECRET, base_url="https://api.openai.com/v1", model="test-model", key=None):
    body = {"baseUrl": base_url, "modelId": model, "revision": revision}
    if secret is not None:
        body["apiKey"] = secret
    return client.put(PATH, json=body, headers=headers(client, key))


def test_save_does_not_call_provider_or_expose_secret(setup):
    client, store, tester, factory = setup
    result = save(client)
    assert result.status_code == 200, result.text
    assert result.json()["hasKey"] is True
    assert tester.calls == []
    read = client.get(PATH)
    assert read.json()["connection"]["revision"] == 1
    assert SECRET not in result.text + read.text
    assert "credential" not in result.text.lower()
    assert list(store.values.values()) == [SECRET]
    with factory() as session:
        config = session.execute(select(ModelConnection)).scalar_one()
        assert config.credential_ref in store.values
        receipts = session.execute(select(IdempotencyRecord)).scalars().all()
        assert SECRET not in json.dumps([r.response_body for r in receipts])
        assert SECRET not in json.dumps(config.retired_refs)


def test_idempotent_save_and_stale_revision(setup):
    client, store, _, _ = setup
    key = uuid.uuid4().hex
    first = save(client, key=key)
    replay = save(client, key=key)
    assert replay.json() == first.json()
    assert len(store.values) == 1
    assert save(client).status_code == 412
    assert save(client, revision=1, secret=None, model="other-model").status_code == 200
    assert len(store.values) == 1


def test_endpoint_change_cannot_reuse_key(setup):
    client, store, _, _ = setup
    save(client)
    result = save(client, revision=1, secret=None, base_url="https://api.deepseek.com")
    assert result.status_code == 422
    assert client.get(PATH).json()["connection"]["baseUrl"] == "https://api.openai.com/v1"
    assert len(store.values) == 1
    assert save(client, revision=1, base_url="https://api.deepseek.com").status_code == 200
    assert len(store.values) == 1


def test_account_isolation_and_guest_denial(setup):
    client, store, _, _ = setup
    save(client)
    other = TestClient(ClientAddress(client.app.app), base_url="http://127.0.0.1")
    register(other, "other-byok-user")
    assert other.get(PATH).json()["connection"] is None
    assert other.delete(PATH, headers={**headers(other), "If-Match": '"1"'}).status_code == 412
    assert len(store.values) == 1
    other.post("/api/v1/auth/guest", json={}, headers={"Idempotency-Key": uuid.uuid4().hex})
    assert other.get(PATH).status_code == 403
    assert client.get(PATH).json()["connection"]["hasKey"] is True


def test_local_only_csrf_and_idempotency_required(setup):
    client, _, _, _ = setup
    assert save(client, base_url="http://127.0.0.1:8000").status_code == 422
    body = {"baseUrl": "https://api.openai.com/v1", "modelId": "m", "apiKey": SECRET, "revision": 0}
    assert client.put(PATH, json=body, headers={"Idempotency-Key": uuid.uuid4().hex}).status_code == 403
    assert client.put(PATH, json=body, headers={**headers(client), "Origin": "https://evil.example"}).status_code == 403
    assert client.get(PATH, headers={"Host": "evil.example"}).status_code == 403
    assert client.get(PATH, headers={"Forwarded": "for=127.0.0.1"}).status_code == 403
    remote = TestClient(ClientAddress(client.app.app, "192.168.1.22"), base_url="http://127.0.0.1")
    remote.cookies.update(dict(client.cookies))
    assert remote.get(PATH).status_code == 403


def test_safe_validation_and_storage_failure(setup):
    client, store, _, _ = setup
    assert save(client, secret="contains whitespace secret").status_code == 422
    assert save(client, model="line\ninvalid").status_code == 422
    invalid = client.put(PATH, json={"apiKey": {"secret": SECRET}}, headers=headers(client))
    assert invalid.status_code == 422
    assert SECRET not in invalid.text
    store.available = False
    result = save(client)
    assert result.status_code == 503
    assert SECRET not in result.text
    store.available = True
    store.fail_write = True
    assert save(client).status_code == 503
    assert client.get(PATH).json()["connection"] is None


def test_replace_and_delete_clears_only_own_credentials(setup):
    client, store, _, factory = setup
    save(client)
    assert save(client, revision=1, secret="different-synthetic-test-key").status_code == 200
    assert list(store.values.values()) == ["different-synthetic-test-key"]
    response = client.delete(PATH, headers={**headers(client), "If-Match": '"2"'})
    assert response.status_code == 204, response.text
    assert not response.content
    assert store.values == {}
    with factory() as session:
        assert session.execute(select(ModelConnection)).scalar_one_or_none() is None


def test_failed_cleanup_retains_reference_for_retry(setup):
    client, store, _, factory = setup
    save(client)
    store.fail_delete = True
    assert save(client, revision=1, secret="new-synthetic-test-key").status_code == 200
    assert len(store.values) == 2
    with factory() as session:
        assert len(session.execute(select(ModelConnection)).scalar_one().retired_refs) == 1
    failed = client.delete(PATH, headers={**headers(client), "If-Match": '"2"'})
    assert failed.status_code == 503
    assert client.get(PATH).json()["connection"] is not None
    store.fail_delete = False
    assert client.delete(PATH, headers={**headers(client), "If-Match": '"2"'}).status_code == 204
    assert not store.values


@pytest.mark.parametrize("phase", ["lock", "cleanup_commit"])
def test_saved_configuration_survives_post_commit_database_failure(setup, monkeypatch, phase):
    from career_sim.api.routes import byok

    client, store, tester, factory = setup
    assert save(client).status_code == 200
    old_reference = next(iter(store.values))
    key = uuid.uuid4().hex
    replacement = "replacement-synthetic-test-key"
    original_clean = byok.clean_retired

    def fail_database_operation(*args, **kwargs):
        raise OperationalError("synthetic post-commit failure", {}, RuntimeError("synthetic"))

    def fail_cleanup_commit(session, row, credential_store):
        def flush_then_fail():
            session.flush()
            fail_database_operation()

        with monkeypatch.context() as fault:
            fault.setattr(session, "commit", flush_then_fail)
            original_clean(session, row, credential_store)

    with monkeypatch.context() as fault:
        if phase == "lock":
            fault.setattr(byok, "lock_principal", fail_database_operation)
        else:
            fault.setattr(byok, "clean_retired", fail_cleanup_commit)
        result = save(client, revision=1, secret=replacement, key=key)

    assert result.status_code == 200, result.text
    assert result.json()["revision"] == 2
    assert result.json()["hasKey"] is True
    assert result.json()["cleanupPending"] is True
    assert SECRET not in result.text and replacement not in result.text
    with factory() as session:
        row = session.execute(select(ModelConnection)).scalar_one()
        assert row.revision == 2
        assert row.retired_refs == [old_reference]
        assert store.values[row.credential_ref] == replacement
        assert row.credential_ref != old_reference
    # 清理事务回滚不撤销已提交的新配置；旧凭据可能已删除，引用仍须保留以幂等重试。
    assert (old_reference in store.values) is (phase == "lock")
    assert client.get(PATH).json()["connection"]["cleanupPending"] is True
    references = set(store.values)
    replay = save(client, revision=1, secret=replacement, key=key)
    assert replay.json() == result.json()
    assert set(store.values) == references
    assert save(client, revision=2, secret=None).status_code == 200
    assert client.get(PATH).json()["connection"]["cleanupPending"] is False
    assert list(store.values.values()) == [replacement]
    with factory() as session:
        row = session.execute(select(ModelConnection)).scalar_one()
        assert row.revision == 3
        assert row.retired_refs == []
    assert tester.calls == []


@pytest.mark.parametrize("existing", [False, True])
def test_failed_configuration_commit_removes_staged_key_and_allows_retry(setup, monkeypatch, existing):
    from career_sim.api.deps import WriteContext

    client, store, tester, factory = setup
    if existing:
        assert save(client).status_code == 200
    references = dict(store.values)
    with factory() as session:
        receipt_ids = set(session.execute(select(IdempotencyRecord.id)).scalars())
    revision = int(existing)
    key = uuid.uuid4().hex
    original_remember = WriteContext.remember

    def fail_configuration_commit(ctx, response):
        def flush_then_fail():
            ctx.session.flush()
            raise OperationalError("synthetic configuration commit failure", {}, RuntimeError("synthetic"))

        with monkeypatch.context() as fault:
            fault.setattr(ctx.session, "commit", flush_then_fail)
            original_remember(ctx, response)

    with monkeypatch.context() as fault:
        fault.setattr(WriteContext, "remember", fail_configuration_commit)
        with pytest.raises(OperationalError, match="synthetic configuration commit failure"):
            save(client, revision=revision, key=key)
    assert store.values == references
    with factory() as session:
        row = session.execute(select(ModelConnection)).scalar_one_or_none()
        if existing:
            assert row is not None
            assert row.revision == revision
            assert row.credential_ref in references
            assert row.retired_refs == []
        else:
            assert row is None
        assert set(session.execute(select(IdempotencyRecord.id)).scalars()) == receipt_ids
    result = save(client, revision=revision, key=key)
    assert result.status_code == 200, result.text
    assert result.json()["revision"] == revision + 1
    assert save(client, revision=revision, key=key).json() == result.json()
    assert len(store.values) == 1
    assert tester.calls == []


def test_test_is_explicit_rate_limited_and_idempotent(setup):
    client, _, tester, _ = setup
    save(client)
    assert tester.calls == []
    request = {"revision": 1, "confirmCost": True}
    key = uuid.uuid4().hex
    result = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "connected"
    replay = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert replay.json() == result.json()
    assert len(tester.calls) == 1
    assert tester.calls[0]["api_key"] == SECRET
    assert SECRET not in result.text
    assert client.post(PATH + "/test", json=request, headers=headers(client)).status_code == 429
    assert client.post(PATH + "/test", json={"revision": 1}, headers=headers(client)).status_code == 422
    assert client.post(PATH + "/test", json={"revision": 1, "confirmCost": False}, headers=headers(client)).status_code == 422
    assert client.post(PATH + "/test", json={"revision": 1, "confirmCost": 1}, headers=headers(client)).status_code == 422


def test_failed_provider_does_not_retry_or_fake_success(setup):
    client, _, tester, _ = setup
    save(client)
    tester.error = ProviderTestError("auth_failed")
    result = client.post(PATH + "/test", json={"revision": 1, "confirmCost": True}, headers=headers(client))
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "auth_failed"
    assert len(tester.calls) == 1
    assert client.get(PATH).json()["connection"]["testStatus"] == "auth_failed"


@pytest.mark.parametrize("content,expected", [
    ('  { "reply": "OK" } ', "connected"),
    ("OK", "invalid_response"),
    ('{"reply":"private-synthetic-fragment"}', "invalid_response"),
    ('{"reply":"bad","reply":"OK"}', "invalid_response"),
    ('{"reply":"OK","extra":42}', "invalid_response"),
    ('{"reply":"OK"} trailing', "invalid_response"),
])
def test_deepseek_test_checks_actual_json_mode_once(setup, monkeypatch, content, expected):
    from career_sim.providers import openai_compatible as chat

    client, *_ = setup
    assert save(client, base_url="https://api.deepseek.com/v1", model="deepseek-flash").status_code == 200
    calls = []

    def send(**kw):
        calls.append(json.loads(kw["body"]))
        choice = {"finish_reason": "stop", "message": {"role": "assistant", "content": content}}
        return 200, json.dumps({"choices": [choice]}).encode(), 5

    monkeypatch.setattr(chat, "_dispatch_request", send)
    monkeypatch.setattr(client.app.app.state, "connection_tester", chat.OpenAIConnectionTester())
    auth = headers(client, uuid.uuid4().hex)
    for _ in range(2):
        result = client.post(PATH + "/test", json={"revision": 1, "confirmCost": True}, headers=auth)
        assert result.status_code == 200
        assert result.json()["status"] == expected
        assert "private-synthetic-fragment" not in result.text and SECRET not in result.text
    assert client.get(PATH).json()["connection"]["testStatus"] == expected
    assert len(calls) == 1
    assert calls[0]["response_format"] == {"type": "json_object"}
    assert calls[0]["thinking"] == {"type": "disabled"}
    assert all(x not in str(calls) for x in ("api.deepseek.com", SECRET))


def test_duplicate_provider_fields_persist_safe_failure_and_replay(setup, monkeypatch):
    from career_sim.providers import openai_compatible as chat

    client, store, tester, factory = setup
    started = datetime(2026, 11, 27, 12, tzinfo=UTC)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: started)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started)
    assert save(client).status_code == 200
    credentials = dict(store.values)
    calls = []
    untrusted = SECRET + ":provider-body-not-for-clients"
    body = (
        '{"choices":[{"message":{"role":"assistant","content":'
        + json.dumps(untrusted)
        + ',"content":"OK"},"finish_reason":"stop"}]}'
    ).encode()

    def forbidden(*args, **kwargs):
        raise AssertionError("测试禁止真实网络访问")

    def send(**kwargs):
        calls.append(kwargs)
        assert kwargs["headers"]["Authorization"] == "Bearer " + SECRET
        return 200, body

    monkeypatch.setattr(chat.socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(chat.socket, "create_connection", forbidden)
    monkeypatch.setattr(chat, "_resolve_public_address", lambda *args, **kwargs: "8.8.8.8")
    monkeypatch.setattr(chat, "_send", send)
    monkeypatch.setattr(client.app.app.state, "connection_tester", chat.OpenAIConnectionTester())
    key = uuid.uuid4().hex
    request = {"revision": 1, "confirmCost": True}
    result = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert result.status_code == 200, result.text
    assert result.json() == {
        "status": "invalid_response",
        "message": chat.ProviderTestError("invalid_response").message,
        "modelId": "test-model",
    }
    connection = client.get(PATH)
    assert connection.json()["connection"]["testStatus"] == "invalid_response"
    assert connection.json()["connection"]["testedAt"] is not None
    with factory() as session:
        row = session.execute(select(ModelConnection)).scalar_one()
        assert row.test_status == "invalid_response"
        assert row.revision == 1
        assert row.tested_at is not None
        receipt = session.execute(select(IdempotencyRecord).where(
            IdempotencyRecord.idempotency_key == key,
        )).scalar_one()
        assert receipt.response_status == 200
        assert receipt.response_body == result.json()
        receipts = session.execute(select(IdempotencyRecord)).scalars().all()
        assert SECRET not in json.dumps([record.response_body for record in receipts])
        assert "provider-body-not-for-clients" not in json.dumps([record.response_body for record in receipts])
    replay = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert replay.content == result.content
    assert client.post(PATH + "/test", json=request, headers=headers(client)).status_code == 429
    assert len(calls) == 1
    assert tester.calls == []
    assert store.values == credentials
    assert SECRET not in result.text + connection.text + replay.text
    assert "provider-body-not-for-clients" not in result.text + connection.text + replay.text


def test_deleted_configuration_fences_late_result(setup):
    client, store, tester, _ = setup
    save(client)
    def delete_during_test():
        result = client.delete(PATH, headers={**headers(client), "If-Match": '"1"'})
        assert result.status_code == 204
    tester.callback = delete_during_test
    result = client.post(PATH + "/test", json={"revision": 1, "confirmCost": True}, headers=headers(client))
    assert result.json()["status"] == "superseded", result.text
    assert client.get(PATH).json()["connection"] is None
    assert store.values == {}


def test_test_does_not_hold_transaction_and_inflight_replay(setup):
    client, _, tester, _ = setup
    save(client)
    key = uuid.uuid4().hex
    def retry_during_test():
        result = client.post(PATH + "/test", json={"revision": 1, "confirmCost": True}, headers=headers(client, key))
        assert result.status_code == 202
        assert result.json()["status"] == "testing"
    tester.callback = retry_during_test
    result = client.post(PATH + "/test", json={"revision": 1, "confirmCost": True}, headers=headers(client, key))
    assert result.json()["status"] == "connected", result.text
    assert len(tester.calls) == 1


def test_account_deletion_removes_credentials(setup):
    client, store, _, factory = setup
    save(client)
    result = client.delete("/api/v1/me", headers=headers(client))
    assert result.status_code == 202, result.text
    assert store.values == {}
    with factory() as session:
        assert session.execute(select(ModelConnection)).scalar_one_or_none() is None


def interrupt_test(setup, monkeypatch):
    client, _, tester, _ = setup
    started = datetime(2026, 11, 25, 12, tzinfo=UTC)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: started)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started)
    save(client)
    key = uuid.uuid4().hex

    def crash_after_acceptance():
        raise RuntimeError("synthetic service interruption")

    tester.callback = crash_after_acceptance
    with pytest.raises(RuntimeError, match="synthetic service interruption"):
        client.post(PATH + "/test", json={"revision": 1, "confirmCost": True}, headers=headers(client, key))
    tester.callback = None
    return started, key


@pytest.mark.parametrize("outcome", ["connected", "auth_failed"])
@pytest.mark.parametrize("phase", ["lock", "commit"])
def test_result_writeback_failure_preserves_pending_receipt(setup, monkeypatch, outcome, phase):
    from career_sim.api.routes import byok

    client, _, tester, factory = setup
    started = datetime(2026, 11, 26, 12, tzinfo=UTC)
    monkeypatch.setattr(byok, "utcnow", lambda: started)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started)
    assert save(client).status_code == 200
    key = uuid.uuid4().hex
    request = {"revision": 1, "confirmCost": True}
    original_lock = byok.lock_principal
    failure = "synthetic result writeback failure"
    observed_phases = []

    def fail_finalization(session, token):
        if phase == "lock":
            observed_phases.append("lock")
            raise OperationalError(failure, {}, RuntimeError("synthetic"))
        principal = original_lock(session, token)

        def flush_then_fail():
            session.flush()
            receipt = session.execute(select(IdempotencyRecord).where(
                IdempotencyRecord.idempotency_key == key,
            )).scalar_one()
            row = session.execute(select(ModelConnection)).scalar_one()
            assert receipt.response_status == 200
            assert receipt.response_body["status"] == outcome
            assert row.test_status == outcome
            assert row.tested_at is not None
            observed_phases.append("commit")
            raise OperationalError(failure, {}, RuntimeError("synthetic"))

        monkeypatch.setattr(session, "commit", flush_then_fail)
        return principal

    if outcome != "connected":
        tester.error = ProviderTestError(outcome)
    failing_client = TestClient(client.app, base_url="http://127.0.0.1", raise_server_exceptions=False)
    failing_client.cookies.update(dict(client.cookies))
    with monkeypatch.context() as fault:
        fault.setattr(byok, "lock_principal", fail_finalization)
        result = failing_client.post(PATH + "/test", json=request, headers=headers(failing_client, key))
    assert result.status_code == 500, result.text
    assert result.json()["code"] == "INTERNAL_ERROR"
    assert SECRET not in result.text and failure not in result.text
    assert observed_phases == [phase]
    assert len(tester.calls) == 1
    with factory() as session:
        receipt = session.execute(select(IdempotencyRecord).where(
            IdempotencyRecord.idempotency_key == key,
        )).scalar_one()
        accepted_body = receipt.response_body
        assert receipt.response_status == 202
        assert accepted_body["status"] == "testing"
        row = session.execute(select(ModelConnection)).scalar_one()
        assert row.test_status == "testing"
        assert row.test_attempt == str(receipt.id)
        assert row.tested_at is None
    replay = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert replay.status_code == 202
    assert replay.json() == accepted_body
    assert len(tester.calls) == 1
    later = started + timedelta(seconds=30)
    monkeypatch.setattr(byok, "utcnow", lambda: later)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: later)
    recovered = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "interrupted"
    assert "费用" in recovered.json()["message"]
    assert len(tester.calls) == 1
    with factory() as session:
        receipt = session.execute(select(IdempotencyRecord).where(
            IdempotencyRecord.idempotency_key == key,
        )).scalar_one()
        assert receipt.response_status == 200
        assert receipt.response_body == recovered.json()
        assert session.execute(select(ModelConnection)).scalar_one().tested_at is None
    unconfirmed = client.post(PATH + "/test", json={"revision": 1, "confirmCost": False}, headers=headers(client))
    assert unconfirmed.status_code == 422
    assert len(tester.calls) == 1
    tester.error = None
    restarted = client.post(PATH + "/test", json=request, headers=headers(client))
    assert restarted.status_code == 200
    assert restarted.json()["status"] == "connected"
    assert len(tester.calls) == 2
    assert client.post(PATH + "/test", json=request, headers=headers(client, key)).content == recovered.content
    assert client.get(PATH).json()["connection"]["testStatus"] == "connected"
    assert len(tester.calls) == 2


def test_interrupted_test_read_recovers_without_calling_provider(setup, monkeypatch):
    client, _, tester, factory = setup
    started, _ = interrupt_test(setup, monkeypatch)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started + timedelta(seconds=29))
    assert client.get(PATH).json()["connection"]["testStatus"] == "testing"
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started + timedelta(seconds=30))
    recovered = client.get(PATH).json()["connection"]
    assert recovered["testStatus"] == "interrupted"
    assert recovered["testedAt"] is None
    assert len(tester.calls) == 1
    with factory() as session:
        # GET 仅派生显示状态，不伪造完成时间，也不写入新的测试。
        assert session.execute(select(ModelConnection)).scalar_one().test_status == "testing"


def test_interrupted_receipt_replay_never_repeats_paid_call(setup, monkeypatch):
    client, _, tester, _ = setup
    started, key = interrupt_test(setup, monkeypatch)
    request = {"revision": 1, "confirmCost": True}
    assert client.post(PATH + "/test", json=request, headers=headers(client, key)).status_code == 202
    later = started + timedelta(seconds=30)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: later)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: later)
    recovered = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert recovered.status_code == 200
    assert recovered.json()["status"] == "interrupted"
    assert "费用" in recovered.json()["message"]
    assert len(tester.calls) == 1
    assert client.post(PATH + "/test", json=request, headers=headers(client, key)).json() == recovered.json()
    assert client.post(PATH + "/test", json=request, headers=headers(client)).json()["status"] == "connected"
    assert len(tester.calls) == 2
    assert client.post(PATH + "/test", json=request, headers=headers(client, key)).json() == recovered.json()
    assert len(tester.calls) == 2


@pytest.mark.parametrize("change", ["save", "delete", "new_test"])
def test_pending_receipt_cannot_adopt_another_attempt(setup, monkeypatch, change):
    client, _, tester, _ = setup
    started, key = interrupt_test(setup, monkeypatch)
    request = {"revision": 1, "confirmCost": True}
    later = started + timedelta(seconds=30)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: later)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: later)
    if change == "save":
        assert save(client, revision=1, secret=None, model="changed-model").status_code == 200
    elif change == "delete":
        assert client.delete(PATH, headers={**headers(client), "If-Match": '"1"'}).status_code == 204
    else:
        assert client.post(PATH + "/test", json=request, headers=headers(client)).json()["status"] == "connected"
    calls = len(tester.calls)
    replay = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert replay.status_code == 200
    assert replay.json()["status"] == "superseded"
    assert len(tester.calls) == calls


@pytest.mark.parametrize("status", ["connected", "auth_failed", "timeout", "untested"])
def test_completed_status_does_not_expire(setup, monkeypatch, status):
    client, _, tester, factory = setup
    started, _ = interrupt_test(setup, monkeypatch)
    with factory() as session:
        row = session.execute(select(ModelConnection)).scalar_one()
        row.test_status = status
        session.commit()
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started + timedelta(days=1))
    assert client.get(PATH).json()["connection"]["testStatus"] == status
    assert len(tester.calls) == 1


def test_testing_without_start_time_is_recoverable(setup):
    client, _, tester, factory = setup
    save(client)
    with factory() as session:
        session.execute(select(ModelConnection)).scalar_one().test_status = "testing"
        session.commit()
    assert client.get(PATH).json()["connection"]["testStatus"] == "interrupted"
    assert tester.calls == []


def test_recovered_attempt_cannot_overwrite_a_new_test(setup, monkeypatch):
    client, _, tester, _ = setup
    started = datetime(2026, 11, 25, 12, tzinfo=UTC)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: started)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started)
    save(client)
    key = uuid.uuid4().hex
    request = {"revision": 1, "confirmCost": True}

    def restart_while_original_call_is_late():
        tester.callback = None
        later = started + timedelta(seconds=30)
        monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: later)
        monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: later)
        recovered = client.post(PATH + "/test", json=request, headers=headers(client, key))
        assert recovered.json()["status"] == "interrupted"
        assert client.post(PATH + "/test", json=request, headers=headers(client)).json()["status"] == "connected"
        tester.error = ProviderTestError("auth_failed")

    tester.callback = restart_while_original_call_is_late
    original = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert original.json()["status"] == "interrupted"
    assert client.post(PATH + "/test", json=request, headers=headers(client, key)).content == original.content
    assert client.get(PATH).json()["connection"]["testStatus"] == "connected"
    assert len(tester.calls) == 2


@pytest.mark.parametrize("outcome", ["connected", "auth_failed"])
@pytest.mark.parametrize("change", ["none", "save", "delete", "new_test"])
def test_late_result_cannot_replace_recovered_receipt(setup, monkeypatch, outcome, change):
    client, _, tester, factory = setup
    started = datetime(2026, 11, 25, 12, tzinfo=UTC)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: started)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started)
    assert save(client).status_code == 200
    request = {"revision": 1, "confirmCost": True}
    key = uuid.uuid4().hex
    recovered_body = None
    expected_connection = None

    def recover_before_original_returns():
        nonlocal recovered_body, expected_connection
        tester.callback = None
        later = started + timedelta(seconds=30)
        monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: later)
        monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: later)
        recovered = client.post(PATH + "/test", json=request, headers=headers(client, key))
        assert recovered.status_code == 200
        assert recovered.json()["status"] == "interrupted"
        recovered_body = recovered.content
        if change == "save":
            assert save(client, revision=1, secret=None, model="changed-model").status_code == 200
        elif change == "delete":
            assert client.delete(PATH, headers={**headers(client), "If-Match": '"1"'}).status_code == 204
        elif change == "new_test":
            assert client.post(PATH + "/test", json=request, headers=headers(client)).json()["status"] == "connected"
        expected_connection = client.get(PATH).json()["connection"]
        if outcome != "connected":
            tester.error = ProviderTestError(outcome)

    tester.callback = recover_before_original_returns
    original = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert original.status_code == 200
    assert original.content == recovered_body
    assert client.get(PATH).json()["connection"] == expected_connection
    replay = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert replay.content == recovered_body
    assert len(tester.calls) == (2 if change == "new_test" else 1)
    with factory() as session:
        receipt = session.execute(select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == key)).scalar_one()
        assert receipt.response_status == 200
        assert receipt.response_body == original.json()
        row = session.execute(select(ModelConnection)).scalar_one_or_none()
        if change == "none":
            assert row.test_status == "testing"
            assert row.tested_at is None


@pytest.mark.parametrize("outcome", ["connected", "auth_failed"])
@pytest.mark.parametrize("change", ["save", "delete", "new_test"])
def test_late_result_preserves_superseded_receipt(setup, monkeypatch, outcome, change):
    client, _, tester, factory = setup
    started = datetime(2026, 11, 25, 12, tzinfo=UTC)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: started)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started)
    assert save(client).status_code == 200
    request = {"revision": 1, "confirmCost": True}
    key = uuid.uuid4().hex
    superseded_body = None
    expected_connection = None

    def supersede_before_original_returns():
        nonlocal superseded_body, expected_connection
        tester.callback = None
        if change == "save":
            assert save(client, revision=1, secret=None, model="changed-model").status_code == 200
        elif change == "delete":
            assert client.delete(PATH, headers={**headers(client), "If-Match": '"1"'}).status_code == 204
        else:
            later = started + timedelta(seconds=30)
            monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: later)
            monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: later)
            assert client.post(PATH + "/test", json=request, headers=headers(client)).json()["status"] == "connected"
        superseded = client.post(PATH + "/test", json=request, headers=headers(client, key))
        assert superseded.status_code == 200
        assert superseded.json()["status"] == "superseded"
        superseded_body = superseded.content
        expected_connection = client.get(PATH).json()["connection"]
        if outcome != "connected":
            tester.error = ProviderTestError(outcome)

    tester.callback = supersede_before_original_returns
    original = client.post(PATH + "/test", json=request, headers=headers(client, key))
    assert original.status_code == 200
    assert original.content == superseded_body
    assert client.post(PATH + "/test", json=request, headers=headers(client, key)).content == superseded_body
    assert client.get(PATH).json()["connection"] == expected_connection
    assert len(tester.calls) == (2 if change == "new_test" else 1)
    with factory() as session:
        receipt = session.execute(select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == key)).scalar_one()
        assert receipt.response_status == 200
        assert receipt.response_body == original.json()


@pytest.mark.parametrize("outcome", ["connected", "auth_failed"])
def test_late_result_without_receipt_does_not_complete_configuration(setup, outcome):
    client, _, tester, factory = setup
    assert save(client).status_code == 200
    key = uuid.uuid4().hex

    def remove_receipt_before_original_returns():
        with factory() as session:
            receipt = session.execute(select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == key)).scalar_one()
            session.delete(receipt)
            session.commit()
        if outcome != "connected":
            tester.error = ProviderTestError(outcome)

    tester.callback = remove_receipt_before_original_returns
    original = client.post(PATH + "/test", json={"revision": 1, "confirmCost": True}, headers=headers(client, key))
    assert original.json()["status"] == "superseded"
    assert len(tester.calls) == 1
    with factory() as session:
        row = session.execute(select(ModelConnection)).scalar_one()
        assert row.test_status == "testing"
        assert row.tested_at is None
        assert session.execute(select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == key)).scalar_one_or_none() is None


def test_new_attempt_clears_previous_completion_time(setup, monkeypatch):
    client, _, tester, _ = setup
    started = datetime(2026, 11, 25, 12, tzinfo=UTC)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: started)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: started)
    save(client)
    request = {"revision": 1, "confirmCost": True}
    assert client.post(PATH + "/test", json=request, headers=headers(client)).json()["status"] == "connected"
    assert client.get(PATH).json()["connection"]["testedAt"] is not None
    later = started + timedelta(seconds=30)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: later)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: later)

    def check_pending_time():
        pending = client.get(PATH).json()["connection"]
        assert pending["testStatus"] == "testing"
        assert pending["testedAt"] is None

    tester.callback = check_pending_time
    assert client.post(PATH + "/test", json=request, headers=headers(client)).json()["status"] == "connected"


def test_interrupted_responses_match_contract(setup, monkeypatch):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(__file__).resolve().parents[3] / "contracts/schemas/byok.schema.json").read_text(encoding="utf-8"))
    client, _, _, _ = setup
    started, key = interrupt_test(setup, monkeypatch)
    later = started + timedelta(seconds=30)
    monkeypatch.setattr("career_sim.api.routes.byok.utcnow", lambda: later)
    monkeypatch.setattr("career_sim.usecases.byok.utcnow", lambda: later)
    for reference, value in (
        ("Settings", client.get(PATH).json()),
        ("TestResult", client.post(PATH + "/test", json={"revision": 1, "confirmCost": True}, headers=headers(client, key)).json()),
    ):
        jsonschema.Draft202012Validator({**schema, "$ref": f"#/$defs/{reference}"}).validate(value)


def test_response_matches_contract(setup):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(__file__).resolve().parents[3] / "contracts/schemas/byok.schema.json").read_text(encoding="utf-8"))
    client, _, _, _ = setup
    for reference, value in (
        ("Settings", client.get(PATH).json()),
        ("Connection", save(client).json()),
        ("Settings", client.get(PATH).json()),
        ("TestResult", client.post(PATH + "/test", json={"revision": 1, "confirmCost": True}, headers=headers(client)).json()),
    ):
        jsonschema.Draft202012Validator({**schema, "$ref": f"#/$defs/{reference}"}).validate(value)


def test_multislot_copy_key_isolation_and_protocol_validation(setup):
    jsonschema = pytest.importorskip("jsonschema")
    schema = json.loads((Path(__file__).resolve().parents[3] / "contracts/schemas/byok.schema.json").read_text(encoding="utf-8"))
    client, store, tester, factory = setup

    actor_res = client.put(
        "/api/v1/me/model-connections/actor",
        json={"baseUrl": "https://api.openai.com/v1", "modelId": "gpt-4o-mini", "apiKey": SECRET, "revision": 0},
        headers=headers(client),
    )
    assert actor_res.status_code == 200, actor_res.text
    assert actor_res.json()["slot"] == "actor"
    assert actor_res.json()["protocol"] == "chat_completions"

    # 协议与槽位不匹配被拒绝；同时指定 apiKey 与 copyKeyFromSlot 也被拒绝
    bad_proto = client.put(
        "/api/v1/me/model-connections/judge",
        json={"protocol": "audio_transcriptions", "baseUrl": "https://api.openai.com/v1", "modelId": "gpt-4o", "copyKeyFromSlot": "actor", "revision": 0},
        headers=headers(client),
    )
    assert bad_proto.status_code == 422

    both_keys = client.put(
        "/api/v1/me/model-connections/judge",
        json={"baseUrl": "https://api.openai.com/v1", "modelId": "gpt-4o", "apiKey": SECRET, "copyKeyFromSlot": "actor", "revision": 0},
        headers=headers(client),
    )
    assert both_keys.status_code == 422

    # 地址不匹配不能 copyKeyFromSlot
    bad_url = client.put(
        "/api/v1/me/model-connections/judge",
        json={"baseUrl": "https://api.deepseek.com/v1", "modelId": "deepseek-chat", "copyKeyFromSlot": "actor", "revision": 0},
        headers=headers(client),
    )
    assert bad_url.status_code == 422

    # 同地址复制 Key 到 judge 与 asr：生成各自独立的凭据引用 UUID
    judge_res = client.put(
        "/api/v1/me/model-connections/judge",
        json={"protocol": "chat_completions", "baseUrl": "https://api.openai.com/v1", "modelId": "gpt-4o", "copyKeyFromSlot": "actor", "revision": 0},
        headers=headers(client),
    )
    assert judge_res.status_code == 200, judge_res.text
    assert judge_res.json()["slot"] == "judge"

    asr_res = client.put(
        "/api/v1/me/model-connections/asr",
        json={"protocol": "audio_transcriptions", "baseUrl": "https://api.openai.com/v1", "modelId": "whisper-1", "copyKeyFromSlot": "actor", "revision": 0},
        headers=headers(client),
    )
    assert asr_res.status_code == 200, asr_res.text
    assert asr_res.json()["slot"] == "asr"
    assert asr_res.json()["protocol"] == "audio_transcriptions"

    settings_res = client.get("/api/v1/me/model-connections")
    assert settings_res.status_code == 200
    body = settings_res.json()
    assert set(body["slots"]) == {"actor", "judge", "asr"}
    jsonschema.Draft202012Validator({**schema, "$ref": "#/$defs/Settings"}).validate(body)
    assert len(store.values) == 3

    with factory() as session:
        rows = {row.slot: row for row in session.execute(select(ModelConnection)).scalars().all()}
        refs = {rows["actor"].credential_ref, rows["judge"].credential_ref, rows["asr"].credential_ref}
        assert len(refs) == 3

    # 删除 actor 不影响 judge/asr 凭据；更换 judge URL 但未传新 Key 被拒绝
    del_actor = client.delete("/api/v1/me/model-connections/actor", headers={**headers(client), "If-Match": '"1"'})
    assert del_actor.status_code == 204
    assert len(store.values) == 2

    url_change_no_key = client.put(
        "/api/v1/me/model-connections/judge",
        json={"baseUrl": "https://api.deepseek.com/v1", "modelId": "deepseek-reasoner", "revision": 1},
        headers=headers(client),
    )
    assert url_change_no_key.status_code == 422

    # 测试 asr 槽位触发 protocol="audio_transcriptions"
    asr_test = client.post(
        "/api/v1/me/model-connections/asr/test",
        json={"revision": 1, "confirmCost": True},
        headers=headers(client),
    )
    assert asr_test.status_code == 200
    assert asr_test.json()["status"] == "connected"
    assert tester.calls[-1]["protocol"] == "audio_transcriptions"

    # 注销删除账号时清除全部剩余槽位（即使 actor 已被删除）
    del_me = client.delete("/api/v1/me", headers=headers(client))
    assert del_me.status_code == 202
    assert store.values == {}
    with factory() as session:
        assert session.execute(select(ModelConnection)).scalars().all() == []
