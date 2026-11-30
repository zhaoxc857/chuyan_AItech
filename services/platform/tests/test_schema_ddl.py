"""Schema DDL 编译测试（不需要数据库服务器）。

把 ORM 元数据编译成 PostgreSQL / SQLite DDL，确认：

- docs/domain-and-api.md §3 全部表都能生成 DDL（类型、约束、索引无语法问题）；
- 关键唯一约束与**部分唯一索引**真的落到了 DDL 里；
- ID 用 UUID、时间用 ``timestamptz``、内容字段用 ``jsonb``。

这样即使在没有 PostgreSQL 的环境里，也能验证迁移会生成正确的 schema；
真实执行（建表、约束冲突、SKIP LOCKED）由 ``test_job_queue.py`` /
``test_migrations.py`` 在真实 PostgreSQL 上覆盖。
"""

from __future__ import annotations

import pytest
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateIndex, CreateTable

from career_sim.domain.models import EXPECTED_TABLES, Base


def _compile(dialect) -> str:
    statements: list[str] = []
    for table in Base.metadata.sorted_tables:
        statements.append(str(CreateTable(table).compile(dialect=dialect)).strip())
        for index in table.indexes:
            statements.append(str(CreateIndex(index).compile(dialect=dialect)).strip())
    return "\n".join(statements)


@pytest.fixture(scope="module")
def pg_ddl() -> str:
    return _compile(postgresql.dialect())


@pytest.fixture(scope="module")
def sqlite_ddl() -> str:
    return _compile(sqlite.dialect())


def test_all_expected_tables_are_declared():
    declared = {table.name for table in Base.metadata.sorted_tables}
    assert declared == set(EXPECTED_TABLES)
    assert len(EXPECTED_TABLES) == 27


def test_postgres_ddl_uses_uuid_timestamptz_and_jsonb(pg_ddl):
    assert "UUID NOT NULL" in pg_ddl
    assert "TIMESTAMP WITH TIME ZONE" in pg_ddl
    assert "JSONB" in pg_ddl


def test_postgres_ddl_has_required_unique_constraints(pg_ddl):
    for fragment in (
        "CONSTRAINT uq_turns_session_ordinal UNIQUE (session_id, ordinal)",
        "UNIQUE (session_id)",
        "UNIQUE (snapshot_id)",
        "CONSTRAINT uq_jobs_key_generation UNIQUE (job_type, logical_key, generation)",
        "CONSTRAINT uq_assessment_samples_slot UNIQUE (snapshot_id, slot)",
        "CONSTRAINT uq_criterion_results_code UNIQUE (report_id, criterion_code)",
        "CONSTRAINT uq_consent_event_seq UNIQUE (principal_id, purpose, event_seq)",
        "UNIQUE (handle_norm)",
        "CONSTRAINT uq_role_versions_key_version UNIQUE (stable_key, version)",
        "CONSTRAINT uq_scenario_versions_key_version UNIQUE (stable_key, version)",
        "CONSTRAINT uq_rubric_versions_key_version UNIQUE (stable_key, version)",
        "CONSTRAINT uq_prompt_versions_key_version UNIQUE (stable_key, version)",
        "CONSTRAINT uq_releases_key_version UNIQUE (stable_key, version)",
        "CONSTRAINT uq_study_slots UNIQUE (enrollment_id, timepoint_code, slot_type)",
        "CONSTRAINT uq_utterances_session_key UNIQUE (session_id, utterance_key)",
        "CONSTRAINT uq_model_connections_principal_slot UNIQUE (principal_id, slot)",
    ):
        assert fragment in pg_ddl, f"缺少约束: {fragment}"


def test_postgres_ddl_has_partial_unique_indexes(pg_ddl):
    assert (
        "CREATE UNIQUE INDEX uq_turns_single_pending_per_session ON turns (session_id) "
        "WHERE state IN ('ASR_PENDING', 'TRANSCRIPT_REVIEW', 'ROLE_PENDING')"
    ) in pg_ddl
    assert (
        "CREATE UNIQUE INDEX uq_jobs_active_logical_key ON jobs (job_type, logical_key) "
        "WHERE state IN ('pending', 'leased')"
    ) in pg_ddl
    assert (
        "CREATE UNIQUE INDEX uq_training_sessions_creation_key "
        "ON training_sessions (principal_id, creation_key) WHERE creation_key IS NOT NULL"
    ) in pg_ddl
    assert (
        "CREATE UNIQUE INDEX uq_privacy_requests_open ON privacy_requests (principal_id, kind) "
        "WHERE status IN ('pending', 'in_progress')"
    ) in pg_ddl


def test_postgres_ddl_has_claim_index(pg_ddl):
    assert "CREATE INDEX ix_jobs_claim ON jobs (state, run_after)" in pg_ddl
    assert (
        "CREATE INDEX ix_training_sessions_history "
        "ON training_sessions (principal_id, created_at, id)"
    ) in pg_ddl


def test_postgres_ddl_has_check_constraints(pg_ddl):
    for fragment in (
        "CONSTRAINT ck_turns_ordinal CHECK (ordinal >= 1)",
        "CONSTRAINT ck_criterion_level CHECK (level IS NULL OR (level >= 1 AND level <= 5))",
        "CONSTRAINT ck_evidence_spans_range CHECK (end_cp > start_cp)",
        "CONSTRAINT ck_scenario_versions_main_turns CHECK (expected_main_turns >= 1 "
        "AND expected_main_turns <= 8)",
        "CONSTRAINT ck_reports_overall_score CHECK (overall_score IS NULL "
        "OR (overall_score >= 0 AND overall_score <= 100))",
        "CONSTRAINT ck_training_sessions_study_arm CHECK (study_arm IS NULL "
        "OR study_arm IN ('intervention', 'control', 'unspecified'))",
        "CONSTRAINT ck_training_sessions_timepoint CHECK (timepoint IS NULL "
        "OR timepoint IN ('T0', 'T4', 'practice'))",
        "CONSTRAINT ck_training_sessions_form_id CHECK (form_id IS NULL "
        "OR form_id IN ('form_a', 'form_b'))",
    ):
        assert fragment in pg_ddl, f"缺少 CHECK: {fragment}"


def test_sqlite_ddl_also_compiles(sqlite_ddl):
    """测试库用 SQLite：部分索引谓词必须能在 SQLite 方言下编译。"""
    assert "CREATE TABLE turns" in sqlite_ddl
    assert "WHERE state IN" in sqlite_ddl
    assert "CREATE TABLE jobs" in sqlite_ddl


def test_no_table_is_orphaned_by_foreign_keys():
    """每张表的外键都指向已声明的表（防迁移顺序错误）。"""
    declared = {table.name for table in Base.metadata.sorted_tables}
    for table in Base.metadata.sorted_tables:
        for foreign_key in table.foreign_keys:
            target = foreign_key.column.table.name
            assert target in declared, f"{table.name} 的外键指向未声明表 {target}"
    # sorted_tables 已按外键依赖拓扑排序：被依赖的表排在前面
    order = {table.name: index for index, table in enumerate(Base.metadata.sorted_tables)}
    for table in Base.metadata.sorted_tables:
        for foreign_key in table.foreign_keys:
            target = foreign_key.column.table.name
            if target != table.name:
                assert order[target] < order[table.name], (
                    f"{table.name} 排在依赖 {target} 之前"
                )
