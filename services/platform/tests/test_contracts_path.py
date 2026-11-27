"""``contracts_path`` 的目录定位回归。

背景（QA 联调发现）：``default_contracts_dir`` 曾把仓库根写死成
``Path(__file__).resolve().parents[3]``，而本文件实际在
``services/platform/src/career_sim/``（仓库根 = parents[4]）。后果是
**只有 cwd 恰好是仓库根时才能找到契约**：``make test`` / ``make api`` /
``make worker`` / ``scripts/smoke.py``（都在 services/platform 下跑）全部
报「找不到 contracts/ 目录」。改成逐级向上搜索后两种 cwd 都应通过。

已知环境限制：下面 3 个用 ``tmp_path`` 的用例在受限沙箱里会
``PermissionError``（``%TEMP%\\dsh-*\\pytest-of-*`` 不可 scandir，
且 pytest 进程内无法在其下再建子目录）。这与本模块测的目录定位无关，
在正常环境（CI / 本机）下应全部通过；改动请以正常环境的运行为准。
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from career_sim.contracts_path import default_contracts_dir, is_contracts_dir


def test_repo_layout_is_found_from_repo_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PLATFORM_CONTRACTS_DIR", raising=False)
    monkeypatch.chdir(Path(__file__).resolve().parents[3])  # 仓库根
    found = default_contracts_dir()
    assert found is not None
    assert (found / "schemas" / "release-pack.schema.json").is_file()


def test_repo_layout_is_found_from_services_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    """关键回归：从 services/platform 运行（make test / api / worker）也必须找得到。"""
    monkeypatch.delenv("PLATFORM_CONTRACTS_DIR", raising=False)
    monkeypatch.chdir(Path(__file__).resolve().parents[1])  # services/platform
    found = default_contracts_dir()
    assert found is not None
    assert (found / "fixtures" / "c01-release-pack.json").is_file()


def test_env_var_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "schemas").mkdir()
    (tmp_path / "fixtures").mkdir()
    (tmp_path / "schemas" / "release-pack.schema.json").write_text("{}", encoding="utf-8")
    (tmp_path / "enums.json").write_text("{}", encoding="utf-8")
    (tmp_path / "fixtures" / "c01-release-pack.json").write_text("{}", encoding="utf-8")
    monkeypatch.setenv("PLATFORM_CONTRACTS_DIR", str(tmp_path))
    assert default_contracts_dir() == tmp_path.resolve()


def test_missing_markers_are_not_a_contracts_dir(tmp_path: Path) -> None:
    (tmp_path / "schemas").mkdir()
    assert is_contracts_dir(tmp_path) is False


def test_env_var_pointing_at_invalid_dir_is_skipped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PLATFORM_CONTRACTS_DIR", str(tmp_path / "nope"))
    monkeypatch.chdir(Path(__file__).resolve().parents[3])
    found = default_contracts_dir()
    assert found is not None
    assert os.path.isabs(str(found))
