"""API 应用工厂与统一错误体。"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from career_sim.api.app import create_app
from career_sim.config import Settings
from career_sim.enums import ErrorCode


@pytest.fixture()
def client() -> TestClient:
    settings = Settings.from_env({"PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:"})
    app = create_app(settings)
    return TestClient(app)


def test_healthz_does_not_touch_database(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "platform-api"
    assert response.headers["X-Request-Id"]


def test_version_endpoint(client):
    response = client.get("/version")
    assert response.status_code == 200
    assert response.json()["providerMode"] == "mock"


def test_readyz_reports_database_state(client):
    response = client.get("/readyz")
    assert response.status_code in {200, 503}
    if response.status_code == 503:
        assert response.json()["reason"] == "database_unavailable"


@pytest.mark.parametrize("available", [True, False])
def test_desktop_readiness_identifies_instance_even_if_database_down(client, monkeypatch, available):
    monkeypatch.setenv("CAREER_SIM_INSTANCE", "test-start-1")
    monkeypatch.setattr("career_sim.api.routes.health.database_ok", lambda engine: available)
    response = client.get("/readyz")
    assert response.status_code == (200 if available else 503)
    assert response.headers.get("X-Career-Instance") == "test-start-1"
    assert response.headers.get("Cache-Control") == "no-store"


def test_unknown_path_returns_error_envelope(client):
    response = client.get("/api/v1/does-not-exist")
    assert response.status_code == 404
    body = response.json()
    assert body["code"] == ErrorCode.RESOURCE_NOT_FOUND.value
    assert set(body) >= {"code", "message", "requestId", "retryable"}


def test_openapi_document_is_served(client):
    response = client.get("/openapi.json")
    assert response.status_code == 200
    assert response.json()["openapi"].startswith("3.")


def test_request_id_header_is_echoed(client):
    response = client.get("/healthz", headers={"X-Request-Id": "req-test-1"})
    assert response.headers["X-Request-Id"] == "req-test-1"


def test_cache_control_is_no_store(client):
    response = client.get("/healthz")
    assert response.headers["Cache-Control"] == "no-store"


def test_validation_error_envelope(client):
    # /healthz 不接受查询参数之外的内容；这里用一个不存在的过滤器触发 404 已覆盖。
    # 这里直接验证 ApiError → envelope 的翻译逻辑。
    from career_sim.errors import ApiError, FieldIssue

    error = ApiError(
        ErrorCode.VALIDATION_FAILED,
        "请求内容不合法",
        details=[FieldIssue(field="text", issue="不能为空")],
    )
    envelope = error.envelope("req-1")
    assert envelope["code"] == "VALIDATION_FAILED"
    assert envelope["retryable"] is False
    assert envelope["details"] == [{"field": "text", "issue": "不能为空"}]


def test_error_status_mapping_is_total():
    from career_sim.enums import ErrorCode
    from career_sim.errors import ERROR_STATUS

    assert set(ERROR_STATUS) == set(ErrorCode)
    assert ERROR_STATUS[ErrorCode.PROVIDER_UNAVAILABLE] == 503
    assert ERROR_STATUS[ErrorCode.STALE_REVISION] == 412
    assert ERROR_STATUS[ErrorCode.IF_MATCH_REQUIRED] == 428


def test_app_state_uses_injected_overrides():
    settings = Settings.from_env({})
    app = create_app(settings)
    assert app.state.settings is settings


def test_worker_and_api_share_one_package():
    from career_sim import api, worker

    assert callable(api.main)
    assert callable(worker.main)


def test_platform_dispatch_module():
    from career_sim.__main__ import main as dispatch

    assert dispatch([]) == 2
    assert dispatch(["nope"]) == 2
