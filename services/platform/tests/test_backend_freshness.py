"""在临时目录验证 Windows 安装包依赖，无需启动构建或读取真实安装目录。"""

from __future__ import annotations

import runpy
from pathlib import Path

import pytest

BUILD = Path(__file__).resolve().parents[1] / "packaging" / "build.py"


@pytest.mark.parametrize(
    ("folder", "name"),
    [("win32", "win32crypt"), ("cryptography/hazmat/bindings", "_rust")],
)
def test_bundled_login_extensions_are_required(tmp_path, folder, name):
    check = runpy.run_path(str(BUILD))["check_freshness"]
    target = tmp_path / "_internal" / folder
    target.mkdir(parents=True)
    (target / f"{name}_other.pyd").touch()

    def missing() -> bool:
        # 只搭建当前组件的夹具，其他未打包资源不在本测试的断言范围内。
        _, issues = check(tmp_path)
        return any(f"{name}*.pyd" in issue and "stale: missing bundled" in issue for issue in issues)

    assert missing()
    for suffix in (".pyd", ".abi3.pyd", ".cp312-win_amd64.pyd"):
        extension = target / f"{name}{suffix}"
        extension.touch()
        assert not missing()
        extension.unlink()
