"""CLI 回归：``python -m career_sim.cli`` 与 ``career_sim.content.seed``。

覆盖 captain 在部署演练中发现的两个真实缺陷：

1. ``cli.main()`` 原来不读 ``sys.argv``，``python -m career_sim.cli bootstrap``
   永远打印 docstring 并 exit 2（本地直调函数所以没暴露）。
2. ``cli`` 的 ``_ALEMBIC_INI/_MIGRATIONS_DIR`` 原来按源码树布局硬算，
   容器（pip 安装布局）解析到 site-packages 而找不到；
   现在按「环境变量 > 源码树 > CWD」解析。

两条都不需要数据库（bootstrap 走 SQLite 临时库）。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from career_sim import cli

ROOT = Path(__file__).resolve().parents[1]


def _sqlite_url(name: str) -> str:
    base = Path(tempfile.gettempdir()) / "career-sim-tests"
    os.makedirs(base, exist_ok=True)
    path = base / name
    if path.exists():
        path.unlink()
    return f"sqlite+pysqlite:///{path.as_posix()}"


def _cleanup(name: str) -> None:
    base = Path(tempfile.gettempdir()) / "career-sim-tests" / name
    base.unlink(missing_ok=True)


def test_cli_no_args_prints_help_and_exits_2():
    """无参调用必须打印用法并以 2 退出（不静默成功）。"""
    code = cli.main([])
    assert code == 2


def test_cli_unknown_command_exits_2():
    assert cli.main(["definitely-not-a-command"]) == 2


def test_cli_migrate_runs_on_fresh_sqlite():
    """``migrate`` 子命令必须真的执行迁移并返回 0。"""
    url = _sqlite_url("cli-migrate.db")
    try:
        assert cli.main(["migrate", "--database-url", url]) == 0
    finally:
        _cleanup("cli-migrate.db")


def test_cli_bootstrap_runs_migrate_and_seed():
    """``bootstrap`` 必须跑完迁移 + seed 并返回 0。"""
    url = _sqlite_url("cli-bootstrap.db")
    try:
        assert cli.main(["bootstrap", "--database-url", url]) == 0
    finally:
        _cleanup("cli-bootstrap.db")


def test_cli_bootstrap_is_idempotent():
    url = _sqlite_url("cli-bootstrap-2.db")
    try:
        assert cli.main(["bootstrap", "--database-url", url]) == 0
        assert cli.main(["bootstrap", "--database-url", url]) == 0
    finally:
        _cleanup("cli-bootstrap-2.db")


def test_cli_module_entrypoint_reads_argv():
    """``python -m career_sim.cli`` 必须把 sys.argv 传进去（captain 发现的 bug）。"""
    url = _sqlite_url("cli-module.db")
    env = dict(os.environ)
    env["PLATFORM_DATABASE_URL"] = url
    env["PYTHONIOENCODING"] = "utf-8"
    for extra in (ROOT / "src", ROOT / ".deps"):
        if extra.is_dir():
            env["PYTHONPATH"] = os.pathsep.join(
                [str(extra)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
            )
    try:
        result = subprocess.run(
            [sys.executable, "-m", "career_sim.cli", "migrate", "--database-url", url],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            cwd=str(ROOT),
            timeout=180,
        )
        assert result.returncode == 0, result.stderr
        assert "alembic upgrade" in (result.stdout or "") + (result.stderr or "")
    finally:
        _cleanup("cli-module.db")


def test_cli_layout_resolution_prefers_source_tree():
    """布局解析：环境变量未设置时用源码树布局。"""
    resolved = cli._resolve_layout_path("PLATFORM_MIGRATIONS_DIR", "migrations")
    assert resolved == ROOT / "migrations"
    assert cli._resolve_layout_path("PLATFORM_ALEMBIC_INI", "alembic.ini") == (
        ROOT / "alembic.ini"
    )


def test_cli_layout_resolution_honours_env(monkeypatch):
    """环境变量覆盖优先。不用 ``tmp_path``：本沙箱里 pytest 自建临时目录不可枚举。"""
    override = Path(tempfile.gettempdir()) / "career-sim-tests" / "custom-alembic.ini"
    os.makedirs(override.parent, exist_ok=True)
    override.write_text("[alembic]\n", encoding="utf-8")
    try:
        monkeypatch.setenv("PLATFORM_ALEMBIC_INI", str(override))
        resolved = cli._resolve_layout_path("PLATFORM_ALEMBIC_INI", "alembic.ini")
        assert resolved == override
    finally:
        override.unlink(missing_ok=True)


@pytest.mark.parametrize("argv", [["--check"], ["--check", "--default"]])
def test_seed_check_does_not_need_database(argv):
    from career_sim.content.seed import main as seed_main

    assert seed_main(argv) == 0
