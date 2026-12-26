"""运维 CLI：从空库到可服务状态的一条命令。

``python -m career_sim.cli bootstrap``（桌面端由 ``desktop.supervisor`` 在进程内调用）:

1. ``alembic upgrade head`` —— 初始迁移，**可重复执行**（已在 head 时为 no-op）；
2. 从 ``content/catalog.json`` 载入全部已发布任务包（未发现 ``content/`` 时回退到 contracts fixtures 的 C01 发布包，幂等）。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

from career_sim.content.seed import main as seed_main


def _resolve_layout_path(env_var: str, filename: str) -> Path:
    """按优先级定位 alembic.ini / migrations：

    1. 环境变量显式覆盖（运维逃生门，如 PLATFORM_ALEMBIC_INI）；
       **桌面冻结布局必须走这条**——``desktop/supervisor.py`` 的 ``child_env()``
       会显式设好，因为冻结后 ``__file__`` 落在 PyInstaller 的 datas 目录里，
       源码树推断不成立；
    2. 源码树布局 ``services/platform/``（本地开发与 scripts/smoke.py）；
    3. 当前工作目录（pip 安装布局 / 桌面 exe 的 cwd）。

    历史上这里只按源码树布局硬算路径，安装布局（site-packages）下解析到
    包目录的上两级而找不到文件，bootstrap 直接失败。
    """

    override = os.environ.get(env_var)
    if override:
        return Path(override)
    source_tree = Path(__file__).resolve().parents[2] / filename
    if source_tree.exists():
        return source_tree
    return Path.cwd() / filename


_ALEMBIC_INI = _resolve_layout_path("PLATFORM_ALEMBIC_INI", "alembic.ini")
_MIGRATIONS_DIR = _resolve_layout_path("PLATFORM_MIGRATIONS_DIR", "migrations")


def run_migrations(database_url: str | None = None, *, revision: str = "head") -> int:
    """执行 Alembic 迁移。"""
    from alembic import command
    from alembic.config import Config

    from career_sim.config import resolve_database_url

    url = resolve_database_url(database_url)
    if not _ALEMBIC_INI.is_file():
        print(f"[migrate] 找不到 {_ALEMBIC_INI}", file=sys.stderr)
        return 2
    config = Config(str(_ALEMBIC_INI))
    config.set_main_option("script_location", str(_MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", url)
    print(f"[migrate] alembic upgrade {revision} ({url.split('@')[-1]})")
    command.upgrade(config, revision)
    return 0


def current_revision(database_url: str | None = None) -> str:
    from alembic import command
    from alembic.config import Config

    from career_sim.config import Settings

    settings = Settings.from_env()
    config = Config(str(_ALEMBIC_INI))
    config.set_main_option("script_location", str(_MIGRATIONS_DIR))
    config.set_main_option("sqlalchemy.url", database_url or settings.database_url)
    command.current(config)
    return ""


def _extract_database_url(args: list[str]) -> tuple[str | None, list[str]]:
    """从 argv 里取出 ``--database-url``，返回 (URL, 其余参数)。

    支持 ``--database-url <url>`` 与 ``--database-url=<url>`` 两种写法。

    历史上 ``migrate_main`` 把显式传入的 URL 静默丢掉，``--database-url``
    传了 SQLite 却连上了默认的 localhost:5432（没有 PostgreSQL 的测试 run 里
    必然红，``test_cli.py::test_cli_migrate_runs_on_fresh_sqlite`` 守着这条）。
    所有入口统一走 ``config.resolve_database_url`` 的
    「显式传入 > PLATFORM_DATABASE_URL > 默认值」优先级。
    """
    database_url: str | None = None
    rest: list[str] = []
    index = 0
    while index < len(args):
        item = args[index]
        if item == "--database-url":
            if index + 1 >= len(args):
                print("[cli] --database-url 需要一个值", file=sys.stderr)
                raise SystemExit(2)
            database_url = args[index + 1]
            index += 2
            continue
        if item.startswith("--database-url="):
            database_url = item.split("=", 1)[1]
            index += 1
            continue
        rest.append(item)
        index += 1
    return database_url, rest


def bootstrap(argv: list[str] | None = None) -> int:
    """迁移 + seed。"""
    database_url, rest = _extract_database_url(list(argv or []))

    code = run_migrations(database_url)
    if code != 0:
        return code

    seed_args = rest or ["--default"]
    if database_url:
        seed_args = ["--database-url", database_url, *seed_args]
    return seed_main(seed_args)


def bootstrap_main(argv: list[str] | None = None) -> int:
    return bootstrap(argv)


def migrate_main(argv: list[str] | None = None) -> int:
    database_url, _rest = _extract_database_url(list(argv or []))
    return run_migrations(database_url)


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    parser_argv = list(argv)
    if parser_argv and parser_argv[0] in {"bootstrap", "migrate"}:
        command_name = parser_argv.pop(0)
        if command_name == "bootstrap":
            return bootstrap(parser_argv)
        return migrate_main(parser_argv)
    print(__doc__ or "", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
