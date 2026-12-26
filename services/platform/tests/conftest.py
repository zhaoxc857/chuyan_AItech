"""测试公共装置。

- ``contracts`` / ``pack``：契约目录与 C01 发布包（golden fixture）；
- ``sqlite_engine`` / ``sqlite_session_factory``：内存库，跑不需要 PG 的用例；
- ``pg_engine`` / ``pg_session_factory``：真实 PostgreSQL 集成测试
  （ADR：使用真实 PostgreSQL 集成测试而非仅内存 mock）。
  库不可用时自动 skip 并打印原因。

注意：``src`` 与本地依赖目录用 **append** 加入 ``sys.path``（不是 insert），
避免名为 ``platform`` 的本包遮蔽标准库 ``platform``（SQLAlchemy 会 import 它）。
正常安装（pip install）走 site-packages，不存在这个问题。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

_PLATFORM_ROOT = Path(__file__).resolve().parents[1]
for _extra in (_PLATFORM_ROOT / "src", _PLATFORM_ROOT / ".deps"):
    _path = str(_extra)
    if _extra.is_dir() and _path not in sys.path:
        sys.path.append(_path)

from career_sim.config import test_database_url  # noqa: E402
from career_sim.content.loader import Contracts, load_contracts  # noqa: E402
from career_sim.content.pack import ReleasePack, load_pack  # noqa: E402
from career_sim.db import ensure_database  # noqa: E402
from career_sim.domain.models import Base  # noqa: E402


@pytest.fixture(autouse=True)
def _no_real_plan_proxy(monkeypatch):
    # 单元测试不得读开发机的系统代理，避免绕过测试的模拟网络。
    monkeypatch.setattr("career_sim.providers.chatgpt_network._windows_proxy", lambda host: "")


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "postgres: 需要真实 PostgreSQL 实例的集成测试"
    )


# ---------------------------------------------------------------------------
# 契约与发布包
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def contracts_dir() -> Path | None:
    from career_sim.contracts_path import default_contracts_dir

    return default_contracts_dir()


@pytest.fixture(scope="session")
def contracts(contracts_dir: Path | None) -> Contracts:
    if contracts_dir is None:
        pytest.skip("找不到 contracts/ 目录；设置 PLATFORM_CONTRACTS_DIR 后可运行")
    return load_contracts(contracts_dir)


@pytest.fixture(scope="session")
def pack(contracts: Contracts) -> ReleasePack:
    path = contracts.fixtures_dir / "c01-release-pack.json"
    return load_pack(str(path), from_path=True)


# ---------------------------------------------------------------------------
# SQLite（单元/规则测试）
# ---------------------------------------------------------------------------


def make_sqlite_engine() -> Engine:
    engine = create_engine(
        "sqlite+pysqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        future=True,
    )
    Base.metadata.create_all(engine)
    return engine


@pytest.fixture()
def sqlite_engine() -> Engine:
    engine = make_sqlite_engine()
    yield engine
    engine.dispose()


@pytest.fixture()
def sqlite_session_factory(sqlite_engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=sqlite_engine, autoflush=False, expire_on_commit=False)


@pytest.fixture()
def sqlite_session(sqlite_session_factory: sessionmaker[Session]) -> Session:
    session = sqlite_session_factory()
    try:
        yield session
    finally:
        session.close()


# ---------------------------------------------------------------------------
# PostgreSQL（集成测试）
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def pg_url() -> str:
    url = test_database_url()
    ensure_database(url)
    return url


@pytest.fixture(scope="session")
def pg_engine(pg_url: str) -> Engine:
    engine = create_engine(pg_url, pool_pre_ping=True, future=True)
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 - 不可用时跳过而非失败
        engine.dispose()
        detail = f"PostgreSQL 不可用（{pg_url}）: {type(exc).__name__}: {exc}"
        if os.environ.get("PLATFORM_REQUIRE_POSTGRES") == "1":
            pytest.fail(detail)
        pytest.skip(detail)
    yield engine
    engine.dispose()


@pytest.fixture(scope="session")
def pg_session_factory(pg_engine: Engine) -> sessionmaker[Session]:
    Base.metadata.create_all(pg_engine)
    return sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False)


@pytest.fixture()
def pg_clean(pg_engine: Engine) -> None:
    """每个用例**前后**都清空业务表，保证用例互不依赖。

    关键点：**进场时也要清**。只在退场时清的话，第一个用例会继承上一次
    （或别人，如部署演练）遗留的数据——`uq_jobs_active_logical_key` 冲突、
    `attempts` 计数偏高、`reap_expired_leases` 数量不对，都是这么来的。
    """
    _truncate_all(pg_engine)
    yield
    _truncate_all(pg_engine)


def _ensure_tables(engine: Engine) -> None:
    """表缺失才建表。

    用一次 ``information_schema`` 查询代替 27 次 checkfirst 往返
    （``Base.metadata.create_all`` 默认对每张表各查一次）。测试库里表通常
    都在，只有 ``test_migrations.py`` downgrade 之后才需要补。
    """
    expected = len(Base.metadata.sorted_tables)
    with engine.connect() as conn:
        present = conn.execute(
            text(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = current_schema()"
            )
        ).scalar()
    if int(present) < expected:
        Base.metadata.create_all(engine)


def _truncate_all(engine: Engine) -> None:
    """清空全部表（含内容表），供自己重新 seed 的测试用。"""
    _truncate_tables(engine, tuple(table.name for table in Base.metadata.sorted_tables))


@pytest.fixture()
def pg_session(pg_session_factory: sessionmaker[Session], pg_clean: None) -> Session:
    session = pg_session_factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def pg_queue(pg_session_factory: sessionmaker[Session], pg_clean: None):
    """必须依赖 pg_clean：否则会继承上一次（或部署演练）遗留的作业，
    ``uq_jobs_active_logical_key`` 冲突、attempts 计数偏高都会冒出来。"""
    from career_sim.jobs.queue import JobQueue

    return JobQueue(pg_session_factory)


@pytest.fixture()
def sqlite_queue(sqlite_engine: Engine, sqlite_session_factory: sessionmaker[Session]):
    from career_sim.jobs.queue import JobQueue

    return JobQueue(sqlite_session_factory)


# ---------------------------------------------------------------------------
# HTTP 契约测试共用装置
#
# 背景（t12）：契约测试原先「每例新建 app + 每例新建引擎 + 每例 26 次 checkfirst
# 建表 + 18 条分开 TRUNCATE」，单用例 30–45 秒。这里做的三件事：
#
# 1. ``http_seeded``（session 级）：schema + 发布包只准备一次。
#    用 ``create_all`` 而不是 ``alembic upgrade head``——实测 drop_all 冷启动
#    21.2s + upgrade 21.1s，create_all 只要 0.65s，建的是同一套 26 张表。
#    迁移路径由 test_migrations / test_migration_fresh / test_cli 覆盖，
#    HTTP 契约测试不在乎表是谁建的。（不放水：仍是真实 PostgreSQL。）
# 2. ``http_clean``：复用 session 级 ``pg_engine``，不再每例建/销毁一个池；
#    17 张业务表合成**一条** TRUNCATE（分开执行实测 ~2.2s，合并后几十毫秒）。
# 3. ``http_client``：仍**每例新建** TestClient——cookie jar 必须隔离，
#    否则上一个用例的会话令牌会漏到下一个用例。
#
# 仍然保持真实 PostgreSQL + TestClient，没有退化成 SQLite 或内存 mock。
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def http_seeded(pg_engine: Engine):
    """session 级：确保 schema 存在（内容由 ``http_clean`` 每例幂等灌）。

    为什么用 ``create_all`` 而不是 ``alembic upgrade head``：实测（t12）
    ``drop_all`` 冷启动 21.2s + ``upgrade`` 21.1s，而 ``create_all`` 只要 0.65s，
    建的是同一套 26 张表。原先两个 HTTP 测试模块各自做一遍 drop+upgrade，
    白烧 ~149s。

    这不放水：迁移路径由 ``test_migrations.py``（迁移 ↔ ORM 零差异）、
    ``test_migration_fresh.py``（空库 upgrade）、``test_cli.py``（bootstrap）
    覆盖；HTTP 契约测试关心的是「schema 能支撑 API」，不在乎表是谁建的。
    """
    _ensure_tables(pg_engine)
    return True


def _truncate_tables(engine: Engine, names: tuple[str, ...]) -> None:
    """一条 TRUNCATE 清完所有表。

    故意**合成一条语句**而不是每表一条：每条带 CASCADE 的 TRUNCATE 都要独立做
    一次依赖图解析，18 条分开执行实测 ~2.2s，合成一条后降到几十毫秒量级。
    """
    _ensure_tables(engine)
    joined = ", ".join(f'"{name}"' for name in names)
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {joined} RESTART IDENTITY CASCADE"))


#: HTTP 契约测试要清的业务表。
#: **故意不含内容表**（scenarios / releases / *_versions）：发布包由 session 级
#: ``http_seeded`` 灌一次，每例重灌太慢。
_HTTP_BUSINESS_TABLES = (
    "model_connections",
    "evidence_spans",
    "criterion_results",
    "reports",
    "assessment_samples",
    "assessment_snapshots",
    "utterances",
    "audio_staging",
    "turns",
    "training_sessions",
    "idempotency_records",
    "audit_events",
    "privacy_requests",
    "consent_events",
    "login_sessions",
    "accounts",
    "principals",
    "jobs",
)


@pytest.fixture()
def http_clean(
    http_seeded, pg_engine: Engine, contracts: Contracts, pack: ReleasePack
):
    """每个用例前后清业务表 + 幂等灌发布包。

    ``seed_release_pack`` 是幂等的（按稳定键 ``get_or_create``），每例都调一次：
    ``test_migrations.py`` 会 downgrade/upgrade 把内容表清空，而
    ``http_seeded`` 是 session 级、不会重跑；在这里兜一次，
    后面的 HTTP 模块才不会莫名其妙地 RELEASE_CHANGED。
    """
    from career_sim.content.seed import seed_release_pack

    def _reset() -> None:
        _truncate_tables(pg_engine, _HTTP_BUSINESS_TABLES)
        factory = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False)
        with factory() as session:
            seed_release_pack(session, pack, contracts)
            session.commit()

    _reset()
    yield
    _reset()


@pytest.fixture(scope="module")
def http_app(pg_url: str):
    """模块级共享的 app。

    ``create_app`` 是纯函数（只吃 Settings 与 overrides），DB URL 不变就能在
    模块内安全共享。**不要改成 function 级**：每个 app 会惰性建自己的
    ``app.state.engine``，改成 function 级等于每例一个新连接池，实测单用例
    从 <1s 涨到 ~21s（t12 踩过）。
    """
    from career_sim.api.app import create_app
    from career_sim.config import Settings

    return create_app(Settings.from_env({"PLATFORM_DATABASE_URL": pg_url}))


@pytest.fixture()
def http_client(http_app):
    from fastapi.testclient import TestClient

    return TestClient(http_app)
