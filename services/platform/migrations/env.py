"""Alembic 环境。

``target_metadata`` 指向 ORM 元数据（schema 唯一真源）；
数据库 URL 从 ``PLATFORM_DATABASE_URL`` 读取，不把口令写进仓库。
"""

from __future__ import annotations

import contextlib
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from career_sim.domain.models import Base  # noqa: E402

config = context.config

# 日志配置失败不阻断迁移（例如在没有写权限的环境里跑迁移）。
if config.config_file_name is not None:
    with contextlib.suppress(Exception):
        fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _database_url() -> str:
    """连接串优先级：Alembic 配置/CLI 显式传入 > PLATFORM_DATABASE_URL > 默认值。

    以前只读环境变量，导致 ``--database-url`` / ``smoke.py`` 传入的 URL 被静默
    忽略（实测踩到：传了 SQLite 却连上了 localhost:5432）。
    """
    from career_sim.config import resolve_database_url

    return resolve_database_url(config.get_main_option("sqlalchemy.url"))


def run_migrations_offline() -> None:
    context.configure(
        url=_database_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = _database_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
