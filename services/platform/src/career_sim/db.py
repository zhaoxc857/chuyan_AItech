"""数据库引擎与会话工厂。

PostgreSQL 是账号、内容、训练和作业的事实来源（ADR-06）。
测试可用 SQLite（模型不含 PG 专属语法；``FOR UPDATE SKIP LOCKED`` 相关测试仍需 PG）。
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker


def make_engine(database_url: str, *, echo: bool = False, pool_pre_ping: bool = True) -> Engine:
    """创建引擎。``sqlite://`` 用于单元测试；PostgreSQL 用 psycopg3。"""
    connect_args: dict[str, object] = {}
    if database_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    return create_engine(
        database_url,
        echo=echo,
        pool_pre_ping=pool_pre_ping,
        connect_args=connect_args,
        future=True,
    )


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


@contextmanager
def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """短事务上下文：正常路径提交，异常回滚。"""
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def create_schema(engine: Engine) -> None:
    """按 ORM 元数据建表（测试与本地复用；生产走 Alembic 迁移）。"""
    from career_sim.domain import models  # noqa: F401  （注册全部表）

    models.Base.metadata.create_all(engine)


def drop_schema(engine: Engine) -> None:
    from career_sim.domain import models  # noqa: F401

    models.Base.metadata.drop_all(engine)


def ensure_database(url: str) -> str:
    """若 URL 指向不存在的 PostgreSQL 库，尝试创建（集成测试便利）。"""
    if not url.startswith("postgresql"):
        return url
    from sqlalchemy import text

    admin_url = url.rsplit("/", 1)[0] + "/postgres"
    db_name = url.rsplit("/", 1)[1].split("?")[0]
    try:
        engine = create_engine(admin_url, isolation_level="AUTOCOMMIT", future=True)
    except Exception:  # pragma: no cover - 驱动不可用时放弃
        return url
    try:
        with engine.connect() as conn:
            safe_name = db_name.replace('"', '""')
            conn.execute(text(f'CREATE DATABASE "{safe_name}"'))
    except Exception:
        pass  # 已存在或无权限
    finally:
        engine.dispose()
    return url


def sqlite_url_for(path: str | Path = ":memory:") -> str:
    return f"sqlite+pysqlite:///{path}" if path != ":memory:" else "sqlite+pysqlite://"


__all__ = [
    "create_schema",
    "drop_schema",
    "ensure_database",
    "make_engine",
    "make_session_factory",
    "session_scope",
    "sqlite_url_for",
]
