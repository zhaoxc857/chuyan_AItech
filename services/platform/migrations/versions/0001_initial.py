"""初始 schema：docs/domain-and-api.md §3 全部表（**冻结快照**）。

Revision ID: 0001
Revises: None
Create Date: 2026-11-21

## 这个文件是冻结产物，不要改成「从模型生成」

早期版本用 ``Base.metadata.sorted_tables`` 从**实时** ORM 元数据建表，
导致任何后续模型改动都会 retroactive 改变 0001 的 DDL：
「全新库 upgrade head」与「升级库 upgrade head」走向不同 schema，
并且后续迁移在全新库上必然重复加列（0001/0002 双重加
``principals.revision`` 就是这么暴露的；没有 PostgreSQL 的测试 run 完全看不到）。

Alembic 的 ``versions/*.py`` 是历史快照：写下即冻结，之后只增不改。
模型演进请新写迁移（0003、0004…），并用
``tests/test_migrations.py::test_fresh_upgrade_matches_metadata``
断言「升级后的库」与「当前模型」没有差异。

需要重新生成时（仅限从未发布过的初始迁移）：
    python scripts/freeze_initial_migration.py --write --exclude principals.revision

## 覆盖范围

principals/accounts/invite_codes/login_sessions、consent_events/privacy_requests、
scenarios/role_versions/scenario_versions/rubric_versions/prompt_versions/releases、
training_sessions、turns/utterances/audio_staging、
assessment_snapshots/assessment_samples、reports/criterion_results/evidence_spans、
jobs/idempotency_records/audit_events、study_enrollments/study_slots/export_batches。

ID 用 UUID，时间用 UTC ``timestamptz``，内容字段用 ``jsonb``；
``principals.revision`` 由 0002 添加（见该迁移说明）。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.types import JSON, TypeDecorator


class JsonB(TypeDecorator):
    """PostgreSQL 用 jsonb，其它方言（SQLite 测试）用 JSON。"""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            from sqlalchemy.dialects.postgresql import JSONB

            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: upgrade 建表顺序（外键依赖拓扑序）；downgrade 逆序删表。
_TABLES = [
    "jobs",
    "principals",
    "prompt_versions",
    "role_versions",
    "rubric_versions",
    "scenario_versions",
    "scenarios",
    "accounts",
    "audit_events",
    "consent_events",
    "export_batches",
    "idempotency_records",
    "invite_codes",
    "login_sessions",
    "privacy_requests",
    "releases",
    "study_enrollments",
    "training_sessions",
    "assessment_snapshots",
    "study_slots",
    "turns",
    "assessment_samples",
    "audio_staging",
    "reports",
    "utterances",
    "criterion_results",
    "evidence_spans",
]


def upgrade() -> None:
    """按外键依赖顺序建表，再统一建索引。"""
    for name in _TABLES:
        _create(name)
    _create_indexes()


def _create(name: str) -> None:
    """单张表的显式 DDL；不 import 应用模型（冻结快照）。"""
    if name == "jobs":
        op.create_table(
            "jobs",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("job_type", sa.String(length=64), nullable=False),
            sa.Column("logical_key", sa.String(length=200), nullable=False),
            sa.Column("generation", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("state", sa.Enum("pending", "leased", "succeeded", "failed", "cancelled", "dead", name="jobstate", native_enum=False, length=17), nullable=False, server_default="pending"),
            sa.Column("payload", JsonB(), nullable=False, server_default="{}"),
            sa.Column("target_kind", sa.String(length=64)),
            sa.Column("target_id", sa.Uuid()),
            sa.Column("lease_token", sa.String(length=64)),
            sa.Column("lease_until", sa.DateTime(timezone=True)),
            sa.Column("worker_id", sa.String(length=64)),
            sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("run_after", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("last_error_code", sa.String(length=64)),
            sa.Column("last_error_detail", sa.String(length=300)),
            sa.Column("result", JsonB()),
            sa.Column("started_at", sa.DateTime(timezone=True)),
            sa.Column("finished_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("job_type", "logical_key", "generation", name="uq_jobs_key_generation"),
            sa.CheckConstraint("attempts >= 0", name="ck_jobs_attempts"),
            sa.CheckConstraint("generation >= 1", name="ck_jobs_generation"),
            sa.CheckConstraint("max_attempts >= 1", name="ck_jobs_max_attempts"),
        )
    elif name == "principals":
        op.create_table(
            "principals",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("kind", sa.Enum("account", "guest", name="principalkind", native_enum=False, length=15), nullable=False),
            sa.Column("display_alias", sa.String(length=64)),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("disabled_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
        )
    elif name == "prompt_versions":
        op.create_table(
            "prompt_versions",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("stable_key", sa.String(length=48), nullable=False),
            sa.Column("version", sa.String(length=16), nullable=False),
            sa.Column("language", sa.String(length=16), nullable=False, server_default="zh-CN"),
            sa.Column("actor", JsonB(), nullable=False, server_default="{}"),
            sa.Column("judge", JsonB(), nullable=False, server_default="{}"),
            sa.Column("separation", JsonB(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("stable_key", "version", name="uq_prompt_versions_key_version"),
        )
    elif name == "role_versions":
        op.create_table(
            "role_versions",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("stable_key", sa.String(length=48), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=120), nullable=False),
            sa.Column("identity", sa.Text(), nullable=False),
            sa.Column("stance", sa.Text(), nullable=False),
            sa.Column("knowledge_boundary", sa.Text(), nullable=False),
            sa.Column("emotion_tone", sa.Text(), nullable=False),
            sa.Column("probe_strategy", sa.Text(), nullable=False),
            sa.Column("disclosable_fact_ids", JsonB(), nullable=False, server_default="[]"),
            sa.Column("review_status", sa.Enum("draft", "in_review", "approved", "rejected", name="reviewstatus", native_enum=False, length=17), nullable=False, server_default="draft"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("stable_key", "version", name="uq_role_versions_key_version"),
            sa.CheckConstraint("version >= 1", name="ck_role_versions_version"),
        )
    elif name == "rubric_versions":
        op.create_table(
            "rubric_versions",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("stable_key", sa.String(length=48), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("title", sa.String(length=200), nullable=False),
            sa.Column("applies_to_scenario_keys", JsonB(), nullable=False, server_default="[]"),
            sa.Column("level_scale", JsonB(), nullable=False, server_default="{}"),
            sa.Column("dimensions", JsonB(), nullable=False, server_default="[]"),
            sa.Column("aggregation", JsonB(), nullable=False, server_default="{}"),
            sa.Column("language", sa.String(length=16), nullable=False, server_default="zh-CN"),
            sa.Column("input_contract", sa.String(length=32), nullable=False, server_default="text_only"),
            sa.Column("review_status", sa.Enum("draft", "in_review", "approved", "rejected", name="reviewstatus", native_enum=False, length=17), nullable=False, server_default="draft"),
            sa.Column("notes", sa.Text()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("stable_key", "version", name="uq_rubric_versions_key_version"),
            sa.CheckConstraint("version >= 1", name="ck_rubric_versions_version"),
        )
    elif name == "scenario_versions":
        op.create_table(
            "scenario_versions",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("stable_key", sa.String(length=48), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("title", sa.String(length=200), nullable=False),
            sa.Column("summary", sa.Text(), nullable=False),
            sa.Column("goal", sa.Text(), nullable=False),
            sa.Column("role_stable_key", sa.String(length=48), nullable=False),
            sa.Column("role_version", sa.Integer(), nullable=False),
            sa.Column("public_constraints", JsonB(), nullable=False, server_default="[]"),
            sa.Column("modality_support", JsonB(), nullable=False, server_default="{}"),
            sa.Column("estimated_minutes", sa.Integer(), nullable=False, server_default="8"),
            sa.Column("opening", JsonB(), nullable=False, server_default="{}"),
            sa.Column("phases", JsonB(), nullable=False, server_default="[]"),
            sa.Column("disclosure_rules", JsonB(), nullable=False, server_default="[]"),
            sa.Column("hidden_references", JsonB(), nullable=False, server_default="[]"),
            sa.Column("fallback_probes", JsonB(), nullable=False, server_default="[]"),
            sa.Column("end_rules", JsonB(), nullable=False, server_default="{}"),
            sa.Column("expected_main_turns", sa.Integer(), nullable=False, server_default="5"),
            sa.Column("criterion_candidates", JsonB(), nullable=False, server_default="[]"),
            sa.Column("review_status", sa.Enum("draft", "in_review", "approved", "rejected", name="reviewstatus", native_enum=False, length=17), nullable=False, server_default="draft"),
            sa.Column("audit", JsonB(), nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("stable_key", "version", name="uq_scenario_versions_key_version"),
            sa.CheckConstraint("version >= 1", name="ck_scenario_versions_version"),
            sa.CheckConstraint("expected_main_turns >= 1 AND expected_main_turns <= 8", name="ck_scenario_versions_main_turns"),
        )
    elif name == "scenarios":
        op.create_table(
            "scenarios",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("stable_key", sa.String(length=48), nullable=False),
            sa.Column("title", sa.String(length=200), nullable=False),
            sa.Column("status", sa.Enum("active", "archived", name="contentstatus", native_enum=False, length=16), nullable=False, server_default="active"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("stable_key", name="uq_scenarios_stable_key"),
        )
    elif name == "accounts":
        op.create_table(
            "accounts",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("principal_id", sa.Uuid(), nullable=False),
            sa.Column("handle_norm", sa.String(length=64), nullable=False),
            sa.Column("handle_display", sa.String(length=64), nullable=False),
            sa.Column("password_hash", sa.Text(), nullable=False),
            sa.Column("password_algo", sa.String(length=32), nullable=False, server_default="argon2id"),
            sa.Column("password_updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("deleted_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("handle_norm", name="uq_accounts_handle_norm"),
            sa.UniqueConstraint("principal_id", name="uq_accounts_principal_id"),
            sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="RESTRICT"),
        )
    elif name == "audit_events":
        op.create_table(
            "audit_events",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("actor_principal_id", sa.Uuid()),
            sa.Column("action", sa.String(length=96), nullable=False),
            sa.Column("resource_kind", sa.String(length=64)),
            sa.Column("resource_id", sa.Uuid()),
            sa.Column("severity", sa.Enum("info", "notice", "warning", "critical", name="auditseverity", native_enum=False, length=16), nullable=False, server_default="info"),
            sa.Column("event_metadata", JsonB(), nullable=False, server_default="{}"),
            sa.Column("request_id", sa.String(length=64)),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["actor_principal_id"], ["principals.id"], ondelete="SET NULL"),
        )
    elif name == "consent_events":
        op.create_table(
            "consent_events",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("principal_id", sa.Uuid(), nullable=False),
            sa.Column("purpose", sa.Enum("training_notice", "text_egress", "voice_asr_egress", "research_participation", name="consentpurpose", native_enum=False, length=30), nullable=False),
            sa.Column("event_seq", sa.Integer(), nullable=False),
            sa.Column("granted", sa.Boolean(), nullable=False),
            sa.Column("notice_version", sa.String(length=16), nullable=False),
            sa.Column("source", sa.String(length=16), nullable=False, server_default="api"),
            sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("principal_id", "purpose", "event_seq", name="uq_consent_event_seq"),
            sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
        )
    elif name == "export_batches":
        op.create_table(
            "export_batches",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("requested_by_principal_id", sa.Uuid(), nullable=False),
            sa.Column("approved_by_principal_id", sa.Uuid()),
            sa.Column("status", sa.Enum("requested", "approved", "rejected", "exported", "revoked", "purged", name="exportstatus", native_enum=False, length=17), nullable=False, server_default="requested"),
            sa.Column("scope", JsonB(), nullable=False, server_default="{}"),
            sa.Column("dataset_digest", sa.String(length=80)),
            sa.Column("sample_count", sa.Integer()),
            sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("approved_at", sa.DateTime(timezone=True)),
            sa.Column("revoked_at", sa.DateTime(timezone=True)),
            sa.Column("expires_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("sample_count IS NULL OR sample_count >= 0", name="ck_export_batches_count"),
            sa.ForeignKeyConstraint(["requested_by_principal_id"], ["principals.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["approved_by_principal_id"], ["principals.id"], ondelete="SET NULL"),
        )
    elif name == "idempotency_records":
        op.create_table(
            "idempotency_records",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("principal_id", sa.Uuid()),
            sa.Column("method", sa.String(length=8), nullable=False),
            sa.Column("path", sa.String(length=256), nullable=False),
            sa.Column("idempotency_key", sa.String(length=128), nullable=False),
            sa.Column("request_digest", sa.String(length=64), nullable=False),
            sa.Column("response_status", sa.Integer(), nullable=False),
            sa.Column("response_body", JsonB(), nullable=False, server_default="{}"),
            sa.Column("expires_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("principal_id", "method", "path", "idempotency_key", name="uq_idempotency_scope"),
            sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
        )
    elif name == "invite_codes":
        op.create_table(
            "invite_codes",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("code_hash", sa.String(length=64), nullable=False),
            sa.Column("code_prefix", sa.String(length=8), nullable=False),
            sa.Column("status", sa.Enum("pending", "consumed", "revoked", "expired", name="invitestatus", native_enum=False, length=16), nullable=False, server_default="pending"),
            sa.Column("max_uses", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("use_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("expires_at", sa.DateTime(timezone=True)),
            sa.Column("consumed_by_principal_id", sa.Uuid()),
            sa.Column("consumed_at", sa.DateTime(timezone=True)),
            sa.Column("issued_by", sa.String(length=64)),
            sa.Column("note", sa.String(length=200)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("code_hash", name="uq_invite_codes_code_hash"),
            sa.CheckConstraint("use_count <= max_uses", name="ck_invite_codes_use_count"),
            sa.CheckConstraint("max_uses >= 1", name="ck_invite_codes_max_uses"),
            sa.ForeignKeyConstraint(["consumed_by_principal_id"], ["principals.id"], ondelete="SET NULL"),
        )
    elif name == "login_sessions":
        op.create_table(
            "login_sessions",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("principal_id", sa.Uuid(), nullable=False),
            sa.Column("token_hash", sa.String(length=64), nullable=False),
            sa.Column("csrf_token_hash", sa.String(length=64), nullable=False),
            sa.Column("client_label", sa.String(length=64)),
            sa.Column("issued_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("idle_expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("absolute_expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("revoked_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("token_hash", name="uq_login_sessions_token_hash"),
            sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
        )
    elif name == "privacy_requests":
        op.create_table(
            "privacy_requests",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("principal_id", sa.Uuid(), nullable=False),
            sa.Column("kind", sa.Enum("account_deletion", "session_deletion", "research_withdrawal", "data_export", name="privacyrequestkind", native_enum=False, length=27), nullable=False),
            sa.Column("status", sa.Enum("pending", "in_progress", "completed", "failed", "cancelled", name="privacyrequeststatus", native_enum=False, length=19), nullable=False, server_default="pending"),
            sa.Column("scope", JsonB()),
            sa.Column("receipt", JsonB()),
            sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("due_at", sa.DateTime(timezone=True)),
            sa.Column("completed_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
        )
    elif name == "releases":
        op.create_table(
            "releases",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("stable_key", sa.String(length=48), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("schema_version", sa.String(length=16), nullable=False),
            sa.Column("scenario_stable_key", sa.String(length=48), nullable=False),
            sa.Column("role_version_id", sa.Uuid(), nullable=False),
            sa.Column("scenario_version_id", sa.Uuid(), nullable=False),
            sa.Column("rubric_version_id", sa.Uuid(), nullable=False),
            sa.Column("prompt_version_id", sa.Uuid(), nullable=False),
            sa.Column("scorer_policy_version", sa.String(length=16), nullable=False),
            sa.Column("scorer_policy", JsonB(), nullable=False, server_default="{}"),
            sa.Column("provider_profile", JsonB(), nullable=False, server_default="{}"),
            sa.Column("digest", sa.String(length=80), nullable=False),
            sa.Column("release_status", sa.Enum("published", "retired", name="releasestatus", native_enum=False, length=17), nullable=False),
            sa.Column("published_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("review", JsonB(), nullable=False, server_default="{}"),
            sa.Column("notice", sa.Text()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("stable_key", "version", name="uq_releases_key_version"),
            sa.CheckConstraint("version >= 1", name="ck_releases_version"),
            sa.ForeignKeyConstraint(["role_version_id"], ["role_versions.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["prompt_version_id"], ["prompt_versions.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["rubric_version_id"], ["rubric_versions.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["scenario_version_id"], ["scenario_versions.id"], ondelete="RESTRICT"),
        )
    elif name == "study_enrollments":
        op.create_table(
            "study_enrollments",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("principal_id", sa.Uuid(), nullable=False),
            sa.Column("research_pseudonym_id", sa.String(length=64), nullable=False),
            sa.Column("protocol_version", sa.String(length=16), nullable=False),
            sa.Column("consent_event_id", sa.Uuid()),
            sa.Column("measurement_timepoints", JsonB(), nullable=False, server_default="[]"),
            sa.Column("authorized_snapshot_ids", JsonB(), nullable=False, server_default="[]"),
            sa.Column("status", sa.Enum("active", "withdrawn", "expired", name="studystatus", native_enum=False, length=17), nullable=False, server_default="active"),
            sa.Column("withdrawn_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("research_pseudonym_id", name="uq_study_enrollments_research_pseudonym_id"),
            sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["consent_event_id"], ["consent_events.id"], ondelete="SET NULL"),
        )
    elif name == "training_sessions":
        op.create_table(
            "training_sessions",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("principal_id", sa.Uuid(), nullable=False),
            sa.Column("release_id", sa.Uuid(), nullable=False),
            sa.Column("state", sa.Enum("OPEN", "SUBMITTED", "ABANDONED", "REPORT_READY", "SCORE_FAILED", "DELETING", name="sessionstate", native_enum=False, length=20), nullable=False, server_default="OPEN"),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("modality", sa.Enum("text", "voice", name="modality", native_enum=False, length=13), nullable=False),
            sa.Column("phase_code", sa.String(length=32), nullable=False),
            sa.Column("latest_role_mode", sa.Enum("model", "script_fallback", name="rolemode", native_enum=False, length=23)),
            sa.Column("quality", sa.Enum("complete", "partial", "insufficient", name="quality", native_enum=False, length=20)),
            sa.Column("creation_key", sa.String(length=128)),
            sa.Column("comparison_key", sa.String(length=128)),
            sa.Column("expires_at", sa.DateTime(timezone=True)),
            sa.Column("submitted_at", sa.DateTime(timezone=True)),
            sa.Column("report_ready_at", sa.DateTime(timezone=True)),
            sa.Column("deleted_at", sa.DateTime(timezone=True)),
            sa.Column("deletion_reason", sa.String(length=200)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("revision >= 1", name="ck_training_sessions_revision"),
            sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["release_id"], ["releases.id"], ondelete="RESTRICT"),
        )
    elif name == "assessment_snapshots":
        op.create_table(
            "assessment_snapshots",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("session_id", sa.Uuid(), nullable=False),
            sa.Column("principal_id", sa.Uuid(), nullable=False),
            sa.Column("release_id", sa.Uuid(), nullable=False),
            sa.Column("rubric_version_id", sa.Uuid(), nullable=False),
            sa.Column("prompt_version_id", sa.Uuid(), nullable=False),
            sa.Column("scorer_policy_version", sa.String(length=16), nullable=False),
            sa.Column("provider_profile", JsonB(), nullable=False, server_default="{}"),
            sa.Column("answer_utterance_ids", JsonB(), nullable=False, server_default="[]"),
            sa.Column("content_digest", sa.String(length=80), nullable=False),
            sa.Column("comparison_key", sa.String(length=128)),
            sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("session_id", name="uq_assessment_snapshots_session_id"),
            sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["prompt_version_id"], ["prompt_versions.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["rubric_version_id"], ["rubric_versions.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["session_id"], ["training_sessions.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["release_id"], ["releases.id"], ondelete="RESTRICT"),
        )
    elif name == "study_slots":
        op.create_table(
            "study_slots",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("enrollment_id", sa.Uuid(), nullable=False),
            sa.Column("timepoint_code", sa.String(length=64), nullable=False),
            sa.Column("slot_type", sa.Enum("baseline", "pretest", "practice", "posttest", "followup", name="slottype", native_enum=False, length=16), nullable=False),
            sa.Column("session_id", sa.Uuid()),
            sa.Column("comparison_key", sa.String(length=128)),
            sa.Column("scheduled_at", sa.DateTime(timezone=True)),
            sa.Column("completed_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("enrollment_id", "timepoint_code", "slot_type", name="uq_study_slots"),
            sa.ForeignKeyConstraint(["enrollment_id"], ["study_enrollments.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["session_id"], ["training_sessions.id"], ondelete="SET NULL"),
        )
    elif name == "turns":
        op.create_table(
            "turns",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("session_id", sa.Uuid(), nullable=False),
            sa.Column("ordinal", sa.Integer(), nullable=False),
            sa.Column("state", sa.Enum("ASR_PENDING", "TRANSCRIPT_REVIEW", "ROLE_PENDING", "FAILED", "COMPLETE", "DISCARDED", name="turnstate", native_enum=False, length=25), nullable=False),
            sa.Column("modality", sa.Enum("text", "voice", name="modality", native_enum=False, length=13), nullable=False),
            sa.Column("role_mode", sa.Enum("model", "script_fallback", name="rolemode", native_enum=False, length=23)),
            sa.Column("phase_code", sa.String(length=32), nullable=False),
            sa.Column("question_kind", sa.Enum("opening", "probe", "fallback", name="turnquestionkind", native_enum=False, length=16), nullable=False),
            sa.Column("probe_key", sa.String(length=64)),
            sa.Column("question_text", sa.Text(), nullable=False),
            sa.Column("failure_code", sa.Enum("ASR_TIMEOUT", "ASR_UNRECOGNIZED", "AUDIO_TOO_LARGE", "AUDIO_TOO_LONG", "AUDIO_FORMAT_UNSUPPORTED", "PROVIDER_TIMEOUT", "PROVIDER_INVALID_OUTPUT", "PROVIDER_SUSPECTED_LEAK", name="turnfailurecode", native_enum=False, length=32)),
            sa.Column("failure_detail", sa.String(length=300)),
            sa.Column("confirmed_at", sa.DateTime(timezone=True)),
            sa.Column("completed_at", sa.DateTime(timezone=True)),
            sa.Column("discarded_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("session_id", "ordinal", name="uq_turns_session_ordinal"),
            sa.CheckConstraint("ordinal >= 1", name="ck_turns_ordinal"),
            sa.ForeignKeyConstraint(["session_id"], ["training_sessions.id"], ondelete="CASCADE"),
        )
    elif name == "assessment_samples":
        op.create_table(
            "assessment_samples",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("snapshot_id", sa.Uuid(), nullable=False),
            sa.Column("slot", sa.String(length=32), nullable=False),
            sa.Column("kind", sa.Enum("primary", "resample", "additional_review", name="samplekind", native_enum=False, length=25), nullable=False),
            sa.Column("judge_provider", sa.String(length=32), nullable=False),
            sa.Column("judge_model_id", sa.String(length=64), nullable=False),
            sa.Column("judge_temperature", sa.Numeric(precision=3, scale=2), nullable=False),
            sa.Column("request_key", sa.String(length=128), nullable=False),
            sa.Column("raw_output", JsonB()),
            sa.Column("parsed", JsonB()),
            sa.Column("accepted_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("rejected_count", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("usage", JsonB()),
            sa.Column("latency_ms", sa.Integer()),
            sa.Column("status", sa.Enum("pending", "succeeded", "failed", "rejected", name="samplestatus", native_enum=False, length=17), nullable=False, server_default="pending"),
            sa.Column("error_code", sa.String(length=64)),
            sa.Column("error_detail", sa.String(length=300)),
            sa.Column("completed_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("snapshot_id", "slot", name="uq_assessment_samples_slot"),
            sa.ForeignKeyConstraint(["snapshot_id"], ["assessment_snapshots.id"], ondelete="CASCADE"),
        )
    elif name == "audio_staging":
        op.create_table(
            "audio_staging",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("session_id", sa.Uuid(), nullable=False),
            sa.Column("turn_id", sa.Uuid(), nullable=False),
            sa.Column("storage_key", sa.String(length=128), nullable=False),
            sa.Column("detected_mime", sa.String(length=128), nullable=False),
            sa.Column("detected_format", sa.String(length=32), nullable=False),
            sa.Column("size_bytes", sa.BigInteger(), nullable=False),
            sa.Column("duration_ms", sa.Integer(), nullable=False),
            sa.Column("checksum_sha256", sa.String(length=64), nullable=False),
            sa.Column("status", sa.Enum("registered", "processing", "processed", "failed", "purged", name="audiostagingstatus", native_enum=False, length=18), nullable=False, server_default="registered"),
            sa.Column("ttl_expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("purged_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("turn_id", name="uq_audio_staging_turn_id"),
            sa.UniqueConstraint("storage_key", name="uq_audio_staging_storage_key"),
            sa.CheckConstraint("duration_ms > 0", name="ck_audio_staging_duration"),
            sa.CheckConstraint("size_bytes > 0", name="ck_audio_staging_size"),
            sa.ForeignKeyConstraint(["session_id"], ["training_sessions.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["turn_id"], ["turns.id"], ondelete="CASCADE"),
        )
    elif name == "reports":
        op.create_table(
            "reports",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("snapshot_id", sa.Uuid(), nullable=False),
            sa.Column("session_id", sa.Uuid(), nullable=False),
            sa.Column("principal_id", sa.Uuid(), nullable=False),
            sa.Column("release_id", sa.Uuid(), nullable=False),
            sa.Column("status", sa.Enum("draft", "published", "withdrawn", name="reportstatus", native_enum=False, length=17), nullable=False, server_default="draft"),
            sa.Column("quality", sa.Enum("complete", "partial", "insufficient", name="quality", native_enum=False, length=20), nullable=False),
            sa.Column("overall_score", sa.Numeric(precision=5, scale=1)),
            sa.Column("comparison_key", sa.String(length=128)),
            sa.Column("coverage", JsonB(), nullable=False, server_default="{}"),
            sa.Column("published_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("snapshot_id", name="uq_reports_snapshot_id"),
            sa.CheckConstraint("overall_score IS NULL OR (overall_score >= 0 AND overall_score <= 100)", name="ck_reports_overall_score"),
            sa.ForeignKeyConstraint(["release_id"], ["releases.id"], ondelete="RESTRICT"),
            sa.ForeignKeyConstraint(["snapshot_id"], ["assessment_snapshots.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["session_id"], ["training_sessions.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
        )
    elif name == "utterances":
        op.create_table(
            "utterances",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("session_id", sa.Uuid(), nullable=False),
            sa.Column("turn_id", sa.Uuid(), nullable=False),
            sa.Column("speaker", sa.Enum("student", "role", name="utterancespeaker", native_enum=False, length=15), nullable=False),
            sa.Column("utterance_key", sa.String(length=32), nullable=False),
            sa.Column("ordinal", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("kind", sa.Enum("asr_draft", "student_confirmed", "role_reply", name="utterancekind", native_enum=False, length=25), nullable=False),
            sa.Column("source", sa.Enum("typed", "asr_draft", "asr_confirmed", "asr_corrected", "typed_recovery", "role_model", "role_script_fallback", name="utterancesource", native_enum=False, length=28), nullable=False),
            sa.Column("text", sa.Text(), nullable=False),
            sa.Column("text_digest", sa.String(length=32), nullable=False),
            sa.Column("segments", JsonB(), nullable=False, server_default="[]"),
            sa.Column("quality", JsonB()),
            sa.Column("superseded_by_id", sa.Uuid()),
            sa.Column("confirmed_at", sa.DateTime(timezone=True)),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("session_id", "utterance_key", name="uq_utterances_session_key"),
            sa.ForeignKeyConstraint(["session_id"], ["training_sessions.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["turn_id"], ["turns.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["superseded_by_id"], ["utterances.id"], ondelete="SET NULL"),
        )
    elif name == "criterion_results":
        op.create_table(
            "criterion_results",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("report_id", sa.Uuid(), nullable=False),
            sa.Column("dimension_code", sa.String(length=8), nullable=False),
            sa.Column("criterion_code", sa.String(length=16), nullable=False),
            sa.Column("status", sa.Enum("observed", "not_observed", "not_applicable", name="criterionstatus", native_enum=False, length=22), nullable=False),
            sa.Column("level", sa.Integer()),
            sa.Column("not_observed_reason", sa.Enum("no_opportunity", "no_valid_evidence", "rater_disagreement", "not_applicable", "modality_unavailable", name="notobservedreason", native_enum=False, length=28)),
            sa.Column("finding", sa.Text()),
            sa.Column("action", sa.Text()),
            sa.Column("example", sa.Text()),
            sa.Column("note", sa.Text()),
            sa.Column("dimension_status", sa.Enum("observed", "not_observed", "not_applicable", name="dimensionstatus", native_enum=False, length=22), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("report_id", "criterion_code", name="uq_criterion_results_code"),
            sa.CheckConstraint("level IS NULL OR (level >= 1 AND level <= 5)", name="ck_criterion_level"),
            sa.ForeignKeyConstraint(["report_id"], ["reports.id"], ondelete="CASCADE"),
        )
    elif name == "evidence_spans":
        op.create_table(
            "evidence_spans",
            sa.Column("id", sa.Uuid(), nullable=False),
            sa.Column("criterion_result_id", sa.Uuid(), nullable=False),
            sa.Column("report_id", sa.Uuid(), nullable=False),
            sa.Column("session_id", sa.Uuid(), nullable=False),
            sa.Column("turn_id", sa.Uuid(), nullable=False),
            sa.Column("utterance_id", sa.Uuid(), nullable=False),
            sa.Column("segment_id", sa.String(length=16), nullable=False),
            sa.Column("quote", sa.Text(), nullable=False),
            sa.Column("start_cp", sa.Integer(), nullable=False),
            sa.Column("end_cp", sa.Integer(), nullable=False),
            sa.Column("text_digest", sa.String(length=32), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.CheckConstraint("start_cp >= 0", name="ck_evidence_spans_start"),
            sa.CheckConstraint("end_cp > start_cp", name="ck_evidence_spans_range"),
            sa.ForeignKeyConstraint(["utterance_id"], ["utterances.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["turn_id"], ["turns.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["report_id"], ["reports.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["criterion_result_id"], ["criterion_results.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["session_id"], ["training_sessions.id"], ondelete="CASCADE"),
        )
    else:
        raise ValueError(f"未知表: {name}")


def _create_indexes() -> None:
    """索引（含部分唯一索引）在表建完后统一创建。"""
    op.create_index("uq_jobs_active_logical_key", "jobs", ["job_type", "logical_key"], unique=True, postgresql_where=sa.text("state IN ('pending', 'leased')"), sqlite_where=sa.text("state IN ('pending', 'leased')"))
    op.create_index("ix_jobs_target", "jobs", ["target_kind", "target_id"])
    op.create_index("ix_jobs_claim", "jobs", ["state", "run_after"])
    op.create_index("ix_jobs_type_state", "jobs", ["job_type", "state", "run_after"])
    op.create_index("ix_principals_kind_created", "principals", ["kind", "created_at"])
    op.create_index("ix_audit_events_action_time", "audit_events", ["action", "occurred_at"])
    op.create_index("ix_audit_events_resource", "audit_events", ["resource_kind", "resource_id"])
    op.create_index("ix_consent_events_lookup", "consent_events", ["principal_id", "purpose", "event_seq"])
    op.create_index("ix_export_batches_status", "export_batches", ["status", "requested_at"])
    op.create_index("ix_idempotency_expires", "idempotency_records", ["expires_at"])
    op.create_index("ix_invite_codes_status_expires", "invite_codes", ["status", "expires_at"])
    op.create_index("ix_login_sessions_principal_issued", "login_sessions", ["principal_id", "issued_at"])
    op.create_index("ix_privacy_requests_principal_status", "privacy_requests", ["principal_id", "status", "requested_at"])
    op.create_index("uq_privacy_requests_open", "privacy_requests", ["principal_id", "kind"], unique=True, postgresql_where=sa.text("status IN ('pending', 'in_progress')"), sqlite_where=sa.text("status IN ('pending', 'in_progress')"))
    op.create_index("ix_releases_scenario_status", "releases", ["scenario_stable_key", "release_status"])
    op.create_index("ix_study_enrollments_principal", "study_enrollments", ["principal_id", "status"])
    op.create_index("ix_training_sessions_history", "training_sessions", ["principal_id", "created_at", "id"])
    op.create_index("ix_training_sessions_state", "training_sessions", ["state", "created_at"])
    op.create_index("uq_training_sessions_creation_key", "training_sessions", ["principal_id", "creation_key"], unique=True, postgresql_where=sa.text("creation_key IS NOT NULL"), sqlite_where=sa.text("creation_key IS NOT NULL"))
    op.create_index("ix_assessment_snapshots_principal", "assessment_snapshots", ["principal_id", "frozen_at"])
    op.create_index("ix_turns_session_state", "turns", ["session_id", "state"])
    op.create_index("uq_turns_single_pending_per_session", "turns", ["session_id"], unique=True, postgresql_where=sa.text("state IN ('ASR_PENDING', 'TRANSCRIPT_REVIEW', 'ROLE_PENDING')"), sqlite_where=sa.text("state IN ('ASR_PENDING', 'TRANSCRIPT_REVIEW', 'ROLE_PENDING')"))
    op.create_index("ix_assessment_samples_snapshot_kind", "assessment_samples", ["snapshot_id", "kind"])
    op.create_index("ix_audio_staging_status_ttl", "audio_staging", ["status", "ttl_expires_at"])
    op.create_index("ix_reports_principal_published", "reports", ["principal_id", "published_at"])
    op.create_index("ix_utterances_turn", "utterances", ["turn_id", "ordinal"])
    op.create_index("ix_utterances_session_kind", "utterances", ["session_id", "kind"])


def downgrade() -> None:
    """逆序删表；与 upgrade 的顺序严格相反。"""
    for name in reversed(_TABLES):
        op.drop_table(name)
