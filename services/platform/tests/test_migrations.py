"""迁移集成测试（真实 PostgreSQL）。

验收：迁移可重复执行；初始迁移覆盖 docs/domain-and-api.md §3 全部表与关键约束；
迁移后 ORM 元数据与数据库没有待生成差异。
"""

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect, text

from career_sim.domain.models import EXPECTED_TABLES, Base

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[1]
ALEMBIC_INI = ROOT / "alembic.ini"


def _config(url: str) -> Config:
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture(scope="module")
def migrated(pg_url, pg_engine):
    """对测试库执行迁移。

    必须**从干净 slate 开始**：测试库可能已被别的流程建过表（部署演练、seed、
    前置测试文件的 ``create_all``），而 ``alembic_version`` 可能还留着上一次的
    版本号。只 ``drop_all`` 不清 ``alembic_version`` 会让 downgrade 去 ALTER
    一张已经不在的表，整条迁移链就此错乱。
    """
    config = _config(pg_url)
    with contextlib.suppress(Exception):
        Base.metadata.drop_all(pg_engine)
    with contextlib.suppress(Exception), pg_engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
    command.upgrade(config, "head")
    yield pg_engine


def test_initial_migration_is_repeatable(pg_url, migrated):
    """``alembic upgrade head`` 第二次执行为 no-op，不报错。"""
    command.upgrade(_config(pg_url), "head")
    with migrated.connect() as conn:
        rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
    assert rows == [("0008",)]


def test_all_expected_tables_exist(migrated):
    inspector = inspect(migrated)
    tables = set(inspector.get_table_names())
    missing = sorted(set(EXPECTED_TABLES) - tables)
    assert not missing, f"缺少表: {missing}"
    assert len(EXPECTED_TABLES) == 28


def test_no_pending_autogenerate_diff(migrated):
    with migrated.connect() as conn:
        context = MigrationContext.configure(conn)
        diffs = compare_metadata(context, Base.metadata)
    assert diffs == [], f"ORM 元数据与数据库存在差异: {diffs}"


def test_unique_constraints_present(migrated):
    inspector = inspect(migrated)

    def unique_of(table: str) -> set[frozenset[str]]:
        return {
            frozenset(constraint["column_names"])
            for constraint in inspector.get_unique_constraints(table)
        }

    assert frozenset({"session_id", "ordinal"}) in unique_of("turns")
    assert frozenset({"session_id"}) in unique_of("assessment_snapshots")
    assert frozenset({"snapshot_id"}) in unique_of("reports")
    assert frozenset({"job_type", "logical_key", "generation"}) in unique_of("jobs")
    assert frozenset({"stable_key", "version"}) in unique_of("scenario_versions")
    assert frozenset({"snapshot_id", "slot"}) in unique_of("assessment_samples")
    assert frozenset({"report_id", "criterion_code"}) in unique_of("criterion_results")
    assert frozenset({"principal_id", "purpose", "event_seq"}) in unique_of("consent_events")
    assert frozenset({"principal_id", "slot"}) in unique_of("model_connections")


def test_partial_unique_indexes_present(migrated):
    inspector = inspect(migrated)

    def index_names(table: str) -> set[str]:
        return {index["name"] for index in inspector.get_indexes(table)}

    assert "uq_turns_single_pending_per_session" in index_names("turns")
    assert "uq_jobs_active_logical_key" in index_names("jobs")
    assert "uq_training_sessions_creation_key" in index_names("training_sessions")
    assert "ix_jobs_claim" in index_names("jobs")
    assert "ix_training_sessions_history" in index_names("training_sessions")


def test_uuid_and_timestamptz_columns(migrated):
    inspector = inspect(migrated)
    jobs_columns = {column["name"]: column for column in inspector.get_columns("jobs")}
    # UUID 主键
    assert str(jobs_columns["id"]["type"]).upper().startswith("UUID")
    # 时间列必须带时区。注意：反射回来的 PG TIMESTAMP 的 str() 只是 "TIMESTAMP"，
    # 时区信息在类型的 timezone 属性上，不能靠字符串判断。
    for name in ("run_after", "created_at", "updated_at", "lease_until"):
        column_type = jobs_columns[name]["type"]
        assert getattr(column_type, "timezone", False) is True, (
            f"jobs.{name} 不是 timestamptz: {column_type!r}"
        )
    turns_columns = {column["name"]: column for column in inspector.get_columns("turns")}
    assert str(turns_columns["id"]["type"]).upper().startswith("UUID")
    assert getattr(turns_columns["created_at"]["type"], "timezone", False) is True


def test_downgrade_and_re_upgrade_round_trip(pg_url, migrated):
    """降级后再升级：证明迁移可重复执行且不留残留。"""
    command.downgrade(_config(pg_url), "base")
    inspector = inspect(migrated)
    assert not set(EXPECTED_TABLES) & set(inspector.get_table_names())
    command.upgrade(_config(pg_url), "head")
    inspector = inspect(migrated)
    assert not set(EXPECTED_TABLES) - set(inspector.get_table_names())


def test_migrations_are_checked_in_and_lint_clean():
    versions = sorted((ROOT / "migrations" / "versions").glob("*.py"))
    assert versions, "migrations/versions 不能为空"
    for path in versions:
        text_content = path.read_text(encoding="utf-8")
        assert "revision" in text_content
        assert "down_revision" in text_content
        assert "def upgrade" in text_content
        assert "def downgrade" in text_content


def test_cli_bootstrap_is_importable():
    from career_sim import cli

    assert callable(cli.bootstrap)
    assert callable(cli.run_migrations)
