"""「全新库 upgrade head」回归（SQLite 可跑，不需要 PostgreSQL）。

## 为什么单独一个文件

t4 修掉的问题：``0001_initial.py`` 曾用**实时** ``Base.metadata`` 建表。
模型后来加了 ``principals.revision``，0001 就 retroactive 带上该列，
``0002`` 再 ``add_column`` 同一列 → ``duplicate column name: revision``。
**这个问题在没有 PostgreSQL 的测试 run 里完全不可见**（所有集成用例都 skip），
所以必须有一条 SQLite 就能跑的回归。

修复方式：把 0001 冻结成不 import 应用的显式 DDL（建表时不带 ``revision``），
0002 再用 ``batch_alter_table`` 补列与 CHECK；两条路径最终 schema 一致。

t14 删表后同样走这条路：0001 保持冻结（照旧建该表），新增的迁移只做整表删除，
``downgrade`` 原样重建。下面 ``test_fresh_upgrade_head_downgrade_round_trip``
在 SQLite 上守住这条升级/降级/再升级的回路。
"""

from __future__ import annotations

import os
import tempfile
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import MetaData, Table, create_engine, inspect, text
from sqlalchemy.orm import Session

from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    EXPECTED_TABLES,
    Modality,
    Principal,
    PrincipalKind,
    Release,
)

ROOT = Path(__file__).resolve().parents[1]

#: 全新库 upgrade head 后必须存在的（表 → 列集合）唯一约束。
#: SQLite 反射出的唯一约束 name 为 None，所以按列集合比对。
EXPECTED_UNIQUE_CONSTRAINTS: dict[str, set[frozenset[str]]] = {
    "accounts": {frozenset({"principal_id"}), frozenset({"handle_norm"})},
    "assessment_samples": {frozenset({"snapshot_id", "slot"})},
    "assessment_snapshots": {frozenset({"session_id"})},
    "consent_events": {frozenset({"principal_id", "purpose", "event_seq"})},
    "criterion_results": {frozenset({"report_id", "criterion_code"})},
    "idempotency_records": {frozenset({"principal_id", "method", "path", "idempotency_key"})},
    "jobs": {frozenset({"job_type", "logical_key", "generation"})},
    "login_sessions": {frozenset({"token_hash"})},
    "model_connections": {frozenset({"principal_id", "slot"})},
    "prompt_versions": {frozenset({"stable_key", "version"})},
    "releases": {frozenset({"stable_key", "version"})},
    "reports": {frozenset({"snapshot_id"})},
    "role_versions": {frozenset({"stable_key", "version"})},
    "rubric_versions": {frozenset({"stable_key", "version"})},
    "scenario_versions": {frozenset({"stable_key", "version"})},
    "scenarios": {frozenset({"stable_key"})},
    "study_enrollments": {frozenset({"research_pseudonym_id"})},
    "study_slots": {frozenset({"enrollment_id", "timepoint_code", "slot_type"})},
    "turns": {frozenset({"session_id", "ordinal"})},
    "utterances": {frozenset({"session_id", "utterance_key"})},
    "audio_staging": {frozenset({"turn_id"}), frozenset({"storage_key"})},
}

#: 部分唯一索引：名字 → (表, 列, WHERE 片段)。
EXPECTED_PARTIAL_INDEXES: dict[str, tuple[str, list[str], str]] = {
    "uq_turns_single_pending_per_session": (
        "turns",
        ["session_id"],
        "state IN ('ASR_PENDING', 'TRANSCRIPT_REVIEW', 'ROLE_PENDING')",
    ),
    "uq_jobs_active_logical_key": (
        "jobs",
        ["job_type", "logical_key"],
        "state IN ('pending', 'leased')",
    ),
    "uq_training_sessions_creation_key": (
        "training_sessions",
        ["principal_id", "creation_key"],
        "creation_key IS NOT NULL",
    ),
    "uq_privacy_requests_open": (
        "privacy_requests",
        ["principal_id", "kind"],
        "status IN ('pending', 'in_progress')",
    ),
}


def _config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture()
def fresh_db(tmp_name: str = "fresh.db"):
    """一个全新的 SQLite 库文件；用完删除。

    不用 ``tmp_path``：本沙箱里 pytest 自建的临时目录不可枚举，收尾会崩。
    文件级 write/list/delete 是可行的。
    """
    base = Path(tempfile.gettempdir()) / "career-sim-tests"
    os.makedirs(base, exist_ok=True)
    path = base / tmp_name
    if path.exists():
        path.unlink()
    url = f"sqlite+pysqlite:///{path.as_posix()}"
    yield url, path
    engine = create_engine(url)
    engine.dispose()
    path.unlink(missing_ok=True)


def test_fresh_upgrade_head_creates_full_schema(fresh_db):
    url, _path = fresh_db
    command.upgrade(_config(url), "head")

    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert not set(EXPECTED_TABLES) - tables, (
            f"缺少表: {sorted(set(EXPECTED_TABLES) - tables)}"
        )
        assert len(EXPECTED_TABLES) == 27
        # 0002 必须真的把 principals.revision 加上（0001 冻结时不带它）
        columns = {c["name"] for c in inspector.get_columns("principals")}
        assert "revision" in columns, "0002 未生效：principals.revision 缺失"
    finally:
        engine.dispose()


def test_fresh_upgrade_head_is_repeatable(fresh_db):
    """连续三次 upgrade head：第二次起必须是无操作。"""
    url, _path = fresh_db
    config = _config(url)
    command.upgrade(config, "head")
    command.upgrade(config, "head")
    command.upgrade(config, "head")

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            rows = conn.execute(text("SELECT version_num FROM alembic_version")).fetchall()
        assert rows == [("0007",)]
    finally:
        engine.dispose()


def test_fresh_upgrade_head_has_unique_constraints(fresh_db):
    url, _path = fresh_db
    command.upgrade(_config(url), "head")

    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        for table, expected in EXPECTED_UNIQUE_CONSTRAINTS.items():
            actual = {
                frozenset(c["column_names"])
                for c in inspector.get_unique_constraints(table)
            }
            missing = expected - actual
            assert not missing, f"{table} 缺少唯一约束: {sorted(missing)}"
    finally:
        engine.dispose()


def test_fresh_upgrade_head_has_partial_unique_indexes(fresh_db):
    url, _path = fresh_db
    command.upgrade(_config(url), "head")

    engine = create_engine(url)
    try:
        with engine.connect() as conn:
            for name, (table, columns, where) in EXPECTED_PARTIAL_INDEXES.items():
                row = conn.execute(
                    text(
                        "SELECT sql FROM sqlite_master "
                        "WHERE type='index' AND name = :name"
                    ),
                    {"name": name},
                ).scalar_one_or_none()
                assert row is not None, f"缺少部分唯一索引 {name}"
                assert f"ON {table}" in row, f"{name} 未建在 {table} 上: {row}"
                assert "WHERE" in row.upper(), f"{name} 不是部分索引: {row}"
                assert where.split(" IN ")[0] in row, f"{name} 谓词不符: {row}"
                assert all(column in row for column in columns), f"{name} 列不符: {row}"
    finally:
        engine.dispose()


def test_fresh_upgrade_head_downgrade_round_trip(fresh_db):
    url, _path = fresh_db
    config = _config(url)
    command.upgrade(config, "head")
    command.downgrade(config, "base")

    engine = create_engine(url)
    try:
        inspector = inspect(engine)
        assert not set(EXPECTED_TABLES) & set(inspector.get_table_names())
        command.upgrade(config, "head")
        inspector = inspect(engine)
        assert not set(EXPECTED_TABLES) - set(inspector.get_table_names())
    finally:
        engine.dispose()


def test_snapshot_content_identity_upgrade_preserves_legacy_data(fresh_db, pack, contracts):
    url, _path = fresh_db
    config = _config(url)
    command.upgrade(config, "0004")
    engine = create_engine(url)
    try:
        snapshot_id = uuid.uuid4()
        answer_digest = "sha256:" + "a" * 64
        with Session(engine) as session:
            seeded = seed_release_pack(session, pack, contracts)
            release = session.get(Release, seeded.release_id)
            principal = Principal(kind=PrincipalKind.ACCOUNT)
            session.add(principal)
            session.flush()
            training_id = uuid.uuid4()
            training_sessions = Table(
                "training_sessions", MetaData(), autoload_with=session.connection()
            )
            session.execute(
                training_sessions.insert().values(
                    id=training_id.hex,
                    principal_id=principal.id.hex,
                    release_id=release.id.hex,
                    state="OPEN",
                    revision=1,
                    modality=Modality.TEXT.value,
                    phase_code="impact_ack",
                )
            )
            # 反射真实 0004 表，不借用已含新列的当前快照 ORM。
            snapshots = Table("assessment_snapshots", MetaData(), autoload_with=session.connection())
            assert "release_content_digest" not in snapshots.c
            # SQLite 反射的 UUID 列是 CHAR(32)，按其实际存储格式绑定。
            session.execute(snapshots.insert().values(
                id=snapshot_id.hex, session_id=training_id.hex, principal_id=principal.id.hex,
                release_id=release.id.hex, rubric_version_id=release.rubric_version_id.hex,
                prompt_version_id=release.prompt_version_id.hex,
                scorer_policy_version=release.scorer_policy_version,
                content_digest=answer_digest, frozen_at=datetime(2026, 11, 26, tzinfo=UTC),
            ))
            session.commit()
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        columns = {column["name"]: column for column in inspect(engine).get_columns("assessment_snapshots")}
        assert columns["release_content_digest"]["nullable"] is True
        assert columns["release_content_digest"]["default"] is None
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT content_digest, release_content_digest FROM assessment_snapshots"
            )).one()
            assert tuple(row) == (answer_digest, None)
        command.downgrade(config, "0004")
        assert "release_content_digest" not in {
            column["name"] for column in inspect(engine).get_columns("assessment_snapshots")
        }
        command.upgrade(config, "head")
        with engine.connect() as conn:
            row = conn.execute(text(
                "SELECT content_digest, release_content_digest FROM assessment_snapshots"
            )).one()
            assert tuple(row) == (answer_digest, None)
    finally:
        engine.dispose()


def test_byok_multi_slot_upgrade_preserves_legacy_data(fresh_db):
    url, _path = fresh_db
    config = _config(url)
    command.upgrade(config, "0005")
    engine = create_engine(url)
    try:
        conn_id = uuid.uuid4()
        with Session(engine) as session:
            principal = Principal(kind=PrincipalKind.ACCOUNT)
            session.add(principal)
            session.flush()
            connections = Table("model_connections", MetaData(), autoload_with=session.connection())
            assert "slot" not in connections.c
            session.execute(
                connections.insert().values(
                    id=conn_id.hex,
                    principal_id=principal.id.hex,
                    base_url="https://api.example.com/v1",
                    model_id="gpt-4o-mini",
                    credential_ref=str(uuid.uuid4()),
                    retired_refs="[]",
                    revision=2,
                    test_status="connected",
                )
            )
            session.commit()
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        columns = {column["name"]: column for column in inspect(engine).get_columns("model_connections")}
        assert "slot" in columns
        assert "protocol" in columns
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT slot, protocol, base_url, model_id FROM model_connections")
            ).one()
            assert tuple(row) == (
                "actor",
                "chat_completions",
                "https://api.example.com/v1",
                "gpt-4o-mini",
            )
        command.downgrade(config, "0005")
        assert "slot" not in {
            column["name"] for column in inspect(engine).get_columns("model_connections")
        }
        command.upgrade(config, "head")
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT slot, protocol, base_url, model_id FROM model_connections")
            ).one()
            assert tuple(row) == (
                "actor",
                "chat_completions",
                "https://api.example.com/v1",
                "gpt-4o-mini",
            )
    finally:
        engine.dispose()


def test_controlled_mode_upgrade_preserves_legacy_data(fresh_db, pack, contracts):
    url, _path = fresh_db
    config = _config(url)
    command.upgrade(config, "0006")
    engine = create_engine(url)
    try:
        session_id = uuid.uuid4()
        with Session(engine) as session:
            seeded = seed_release_pack(session, pack, contracts)
            release = session.get(Release, seeded.release_id)
            principal = Principal(kind=PrincipalKind.ACCOUNT)
            session.add(principal)
            session.flush()
            training_table = Table(
                "training_sessions", MetaData(), autoload_with=session.connection()
            )
            assert "controlled_mode" not in training_table.c
            session.execute(
                training_table.insert().values(
                    id=session_id.hex,
                    principal_id=principal.id.hex,
                    release_id=release.id.hex,
                    state="OPEN",
                    revision=1,
                    modality="text",
                    phase_code="impact_ack",
                    creation_key="legacy-key-0006",
                )
            )
            session.commit()
        command.upgrade(config, "head")
        command.upgrade(config, "head")
        columns = {
            column["name"]: column
            for column in inspect(engine).get_columns("training_sessions")
        }
        assert "controlled_mode" in columns
        assert "study_arm" in columns
        assert "timepoint" in columns
        assert "form_id" in columns
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT controlled_mode, study_arm, timepoint, form_id "
                    "FROM training_sessions WHERE creation_key = 'legacy-key-0006'"
                )
            ).one()
            assert bool(row[0]) is False
            assert tuple(row[1:]) == (None, None, None)
        command.downgrade(config, "0006")
        assert "controlled_mode" not in {
            column["name"]
            for column in inspect(engine).get_columns("training_sessions")
        }
        command.upgrade(config, "head")
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT controlled_mode, study_arm, timepoint, form_id "
                    "FROM training_sessions WHERE creation_key = 'legacy-key-0006'"
                )
            ).one()
            assert bool(row[0]) is False
            assert tuple(row[1:]) == (None, None, None)
    finally:
        engine.dispose()


def test_initial_migration_does_not_import_app_models():
    """0001 是冻结快照：不得 import 应用模型，否则元数据漂移会 retroactive 改 DDL。

    用 ``ast`` 而不是裸字符串匹配：docstring 里提到 ``Base.metadata`` 是在
    解释历史教训，不算依赖。做法是先剥掉所有 docstring 再 ``ast.unparse``，
    只对真实代码做断言。
    """
    import ast
    import re

    source = (ROOT / "migrations" / "versions" / "0001_initial.py").read_text("utf-8")
    tree = ast.parse(source)

    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    assert not any(name.startswith("career_sim") for name in imported), (
        f"0001_initial.py 不能 import 应用代码: {sorted(imported)}"
    )

    _SCOPE_TYPES = ast.Module | ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef
    for node in ast.walk(tree):
        if not isinstance(node, _SCOPE_TYPES):
            continue
        first = node.body[0] if node.body else None
        if (
            isinstance(first, ast.Expr)
            and isinstance(first.value, ast.Constant)
            and isinstance(first.value.value, str)
        ):
            node.body.pop(0)
    code = ast.unparse(tree)
    # 词边界匹配：audit_events.event_metadata 是合法列名，不算元数据依赖
    for banned in ("Base", "metadata", "sorted_tables"):
        assert re.search(rf"\b{banned}\b", code) is None, (
            f"0001_initial.py 代码里不应出现 {banned}"
        )


def test_migration_chain_is_linear():
    """迁移链必须线性：每个 down_revision 都指向前一个 revision。"""
    import ast

    versions = sorted((ROOT / "migrations" / "versions").glob("*.py"))
    assert versions, "migrations/versions 不能为空"
    revisions: list[str] = []
    downs: dict[str, str | None] = {}
    # 注解形态可能是 `Union[str, None]` 或 `str | None`（ruff UP007 会改写），
    # 所以用 ast 解析而不是正则抠类型注解。
    for path in versions:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        found_revision: str | None = None
        found_down: str | None = None
        for node in tree.body:
            if not isinstance(node, ast.AnnAssign) or not isinstance(node.target, ast.Name):
                continue
            if node.target.id == "revision" and isinstance(node.value, ast.Constant):
                found_revision = str(node.value.value)
            elif node.target.id == "down_revision":
                # 注意：不能直接 str(Constant.value)——str(None) 会得到字符串 "None"
                found_down = (
                    None
                    if node.value is None or node.value.value is None
                    else str(node.value.value)
                )
        assert found_revision, f"{path.name} 缺少 revision"
        revisions.append(found_revision)
        downs[found_revision] = found_down
    assert len(set(revisions)) == len(revisions), "revision 必须唯一"
    for index, revision in enumerate(revisions):
        expected_down = revisions[index - 1] if index else None
        assert downs[revision] == expected_down, (
            f"{revision} 的 down_revision 应为 {expected_down}，实际 {downs[revision]}"
        )
