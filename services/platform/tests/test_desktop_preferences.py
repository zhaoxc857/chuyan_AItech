"""桌面设置只在当前档案和同源实例之间传递，无需登录或触库。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from career_sim.api.app import create_app
from career_sim.config import Settings

ENDPOINT = "/desktop/preferences"
SAMPLE = {
    "version": 2, "theme": "dark", "mode": "mock", "apiBaseUrl": "/api/v1",
    "ttsAutoPlay": True,
}


def desktop(monkeypatch, root: Path, port: int, instance: str) -> TestClient:
    ui = root.parent / "ui"
    ui.mkdir(exist_ok=True)
    root.mkdir(exist_ok=True)
    monkeypatch.setenv("CAREER_SIM_DATA_DIR", str(root))
    monkeypatch.setenv("CAREER_SIM_INSTANCE", instance)
    origin = f"http://127.0.0.1:{port}"
    app = create_app(Settings(api_host="127.0.0.1", api_port=port, ui_dir=str(ui)))
    return TestClient(app, base_url=origin, headers={
        "Sec-Fetch-Site": "same-origin", "Origin": origin, "X-Career-Instance": instance,
    })


def test_desktop_preferences_survive_port_changes_without_touching_history(tmp_path, monkeypatch):
    root = tmp_path / "profile-A"
    a = desktop(monkeypatch, root, 48080, "first")
    assert a.get(ENDPOINT).json() is None
    assert ENDPOINT not in a.app.openapi()["paths"]
    assert a.put(ENDPOINT, json=SAMPLE).status_code == 204
    b = desktop(monkeypatch, root, 57879, "second")
    response = b.get(ENDPOINT)
    assert response.json() == SAMPLE
    assert response.headers["X-Career-Instance"] == "second"
    assert response.headers["Cache-Control"] == "no-store"
    updated = {**SAMPLE, "theme": "light"}
    assert b.put(ENDPOINT, json=updated).status_code == 204
    other = desktop(monkeypatch, tmp_path / "profile-B", 48080, "third")
    assert other.get(ENDPOINT).json() is None
    assert other.put(ENDPOINT, json=SAMPLE).status_code == 204
    back = desktop(monkeypatch, root, 48080, "fourth")
    assert back.get(ENDPOINT).json() == updated
    assert other.get(ENDPOINT).json() == SAMPLE
    assert [p.name for p in root.iterdir()] == ["desktop-preferences.json"]
    assert not hasattr(back.app.state, "engine")


def test_desktop_preferences_reject_wrong_source_or_untrusted_fields(tmp_path, monkeypatch):
    client = desktop(monkeypatch, tmp_path / "desk", 48080, "current")
    for headers in (
        {"Sec-Fetch-Site": "same-site"}, {"Origin": "http://127.0.0.1:48081"},
        {"Host": "other.invalid"}, {"X-Career-Instance": "stale"},
    ):
        assert client.get(ENDPOINT, headers=headers).status_code == 403
        assert client.put(ENDPOINT, json=SAMPLE, headers=headers).status_code == 403
    for patch in (
        {"apiBaseUrl": "https://example.invalid/api/v1"}, {"apiBaseUrl": "/api/v1?secret=1"},
        {"apiBaseUrl": "http://127.0.0.1:48081/api/v1"}, {"session": "synthetic"},
        {"ttsAutoPlay": "false"}, {"mode": "cloud"}, {"version": 3}, {"theme": "unknown"},
    ):
        assert client.put(ENDPOINT, json={**SAMPLE, **patch}).status_code == 422
    assert client.get(ENDPOINT).json() is None
    assert TestClient(create_app(Settings())).get(ENDPOINT).status_code == 404


@pytest.mark.parametrize("data", [b"broken", b'{"token":"synthetic"}', b"x" * 1025])
def test_bad_file_never_returned_as_preferences(tmp_path, monkeypatch, data):
    root = tmp_path / "test"
    client = desktop(monkeypatch, root, 48080, "current")
    path = root / "desktop-preferences.json"
    path.write_bytes(data)
    response = client.get(ENDPOINT)
    assert response.status_code == 503
    assert "synthetic" not in response.text
    assert path.read_bytes() == data
