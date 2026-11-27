"""桌面同源模式：``PLATFORM_UI_DIR`` 静态挂载（t13）。

覆盖 ``career_sim.api.app._mount_static_ui``：

- 设置时 ``/`` 返回 index、``/catalog`` 返回目录 index、静态资源可读；
- 未知路径 404（而不是 500 或落到某个 API 路由）；
- ``/api/v1``、``/healthz``、``/docs``、``/openapi.json`` 等路由**优先命中**，
  挂载只在未命中路由时生效；
- 未设置时行为零变化（``/`` 走 FastAPI 默认 404，且 ``app.state.ui_mounted`` 为 False）；
- 指向不存在的目录时启动即报错（桌面端白屏比启动失败更难排查）。

不用 ``tmp_path``：本沙箱里 pytest 自建的临时目录不可枚举，收尾会崩
（``test_migration_fresh.py`` 的同款注释）。文件级 write/list/delete 是可行的。
"""

from __future__ import annotations

import shutil
import tempfile
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from career_sim.api.app import UI_DIR_ENV_VAR, create_app
from career_sim.config import Settings


def _ui_root(name: str) -> Path:
    base = Path(tempfile.gettempdir()) / "career-sim-tests"
    base.mkdir(parents=True, exist_ok=True)
    root = base / f"ui-mount-{name}-{uuid.uuid4().hex[:6]}"
    (root / "catalog").mkdir(parents=True)
    (root / "index.html").write_text("<html><body>ui root</body></html>", encoding="utf-8")
    (root / "catalog" / "index.html").write_text(
        "<html><body>ui catalog</body></html>", encoding="utf-8"
    )
    (root / "assets").mkdir()
    (root / "assets" / "app.css").write_text("body{}", encoding="utf-8")
    segment = root / "catalog" / "__next.catalog"
    segment.mkdir()
    (segment / "__PAGE__.txt").write_text("next page segment", encoding="utf-8")
    return root


@pytest.fixture()
def ui_dir():
    root = _ui_root("case")
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _client(ui_dir: Path | None) -> TestClient:
    settings = Settings(ui_dir=str(ui_dir) if ui_dir is not None else None)
    return TestClient(create_app(settings))


# --------------------------------------------------------------------------- #
# 挂载开启
# --------------------------------------------------------------------------- #
class TestUiMounted:
    def test_root_serves_index(self, ui_dir):
        response = _client(ui_dir).get("/")
        assert response.status_code == 200, response.text
        assert "ui root" in response.text

    def test_directory_link_serves_its_index(self, ui_dir):
        response = _client(ui_dir).get("/catalog")
        assert response.status_code == 200, response.text
        assert "ui catalog" in response.text

    def test_static_asset_is_served(self, ui_dir):
        response = _client(ui_dir).get("/assets/app.css")
        assert response.status_code == 200, response.text
        assert response.text == "body{}"

    @pytest.mark.parametrize("method", ["GET", "HEAD"])
    @pytest.mark.parametrize("has_404_page", [False, True])
    def test_windows_next_page_segment_alias(self, ui_dir, method, has_404_page):
        if has_404_page:
            (ui_dir / "404.html").write_text("not found page", encoding="utf-8")
        response = _client(ui_dir).request(
            method, "/catalog/__next.catalog.__PAGE__.txt?_rsc=regression"
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/plain")
        assert response.text == ("next page segment" if method == "GET" else "")

    def test_existing_flat_segment_is_not_rewritten(self, ui_dir):
        (ui_dir / "catalog" / "__next.catalog.__PAGE__.txt").write_text(
            "flat page segment", encoding="utf-8"
        )
        response = _client(ui_dir).get("/catalog/__next.catalog.__PAGE__.txt")
        assert response.status_code == 200
        assert response.text == "flat page segment"

    @pytest.mark.parametrize("path", [
        "/catalog/__next.missing.__PAGE__.txt", "/catalog/unrelated.__PAGE__.txt",
    ])
    def test_missing_or_non_next_segments_stay_404(self, ui_dir, path):
        response = _client(ui_dir).get(path)
        assert response.status_code == 404

    def test_unknown_path_is_404(self, ui_dir):
        response = _client(ui_dir).get("/definitely-not-a-route")
        assert response.status_code == 404, response.text

    def test_api_routes_win_over_the_mount(self, ui_dir):
        client = _client(ui_dir)
        # 探测端点不在 /api/v1 前缀内，但同样是先注册的路由。
        assert client.get("/healthz").status_code == 200
        assert client.get("/openapi.json").status_code == 200
        assert client.get("/docs").status_code == 200
        assert client.get("/version").status_code == 200

    def test_api_v1_prefix_is_not_shadowed(self, ui_dir):
        """/api/v1/... 必须仍然由路由处理（未命中时落到 API 的 404，而非静态层）。"""
        client = _client(ui_dir)
        response = client.get("/api/v1/does-not-exist")
        assert response.status_code == 404
        # API 的 404 是统一错误体；静态层 404 是纯文本 "Not Found"。
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["code"] == "RESOURCE_NOT_FOUND"

    def test_ui_mounted_flag_is_true(self, ui_dir):
        app = create_app(Settings(ui_dir=str(ui_dir)))
        assert app.state.ui_mounted is True

    def test_env_var_is_honoured(self, ui_dir, monkeypatch):
        """PLATFORM_UI_DIR 经 Settings.from_env 进入挂载决策。"""
        monkeypatch.setenv(UI_DIR_ENV_VAR, str(ui_dir))
        app = create_app(Settings.from_env())
        assert app.state.ui_mounted is True
        assert TestClient(app).get("/").status_code == 200

    def test_missing_directory_fails_fast(self, tmp_name=None):
        """指向不存在的目录必须启动即报错，而不是静默不挂载。"""
        missing = (
            Path(tempfile.gettempdir())
            / "career-sim-tests"
            / f"ui-missing-{uuid.uuid4().hex[:6]}"
        )
        assert not missing.exists()
        with pytest.raises(RuntimeError, match=UI_DIR_ENV_VAR):
            create_app(Settings(ui_dir=str(missing)))


# --------------------------------------------------------------------------- #
# 未设置：行为零变化
# --------------------------------------------------------------------------- #
class TestUiNotMounted:
    def test_root_is_plain_404(self):
        client = _client(None)
        response = client.get("/")
        assert response.status_code == 404
        assert "ui root" not in response.text

    def test_ui_mounted_flag_is_false(self):
        app = create_app(Settings(ui_dir=None))
        assert app.state.ui_mounted is False

    def test_api_routes_still_work(self):
        client = _client(None)
        assert client.get("/healthz").status_code == 200
        assert client.get("/openapi.json").status_code == 200

    def test_env_var_unset_by_default(self, monkeypatch):
        monkeypatch.delenv(UI_DIR_ENV_VAR, raising=False)
        assert Settings.from_env({"PLATFORM_ENVIRONMENT": "test"}).ui_dir is None

    def test_blank_env_var_is_ignored(self, monkeypatch):
        """空串 / 纯空格都视为「未设置」，不触发挂载也不报错。"""
        monkeypatch.setenv(UI_DIR_ENV_VAR, "   ")
        assert create_app(Settings.from_env()).state.ui_mounted is False
