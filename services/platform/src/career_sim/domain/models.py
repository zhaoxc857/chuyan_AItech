"""平台 ORM 模型（SQLAlchemy 2 声明式）。

本文件是数据库 schema 的**唯一真源**：``migrations/versions/0001_initial.py`` 与测试的
建表 helper 都从 ``Base.metadata`` 生成，避免手写 DDL 与模型漂移。

覆盖 docs/domain-and-api.md §3 全部表：
``principals / accounts / login_sessions``、
``consent_events / privacy_requests``、
``scenarios / role_versions / scenario_versions / rubric_versions / prompt_versions / releases``、
``training_sessions``、``turns / utterances / audio_staging``、
``assessment_snapshots / assessment_samples``、``reports / criterion_results / evidence_spans / practice_notes``、
``jobs / idempotency_records / audit_events``、
``study_enrollments / study_slots / export_batches``。

约定（docs/domain-and-api.md §3）：对外 ID 用 UUID，时间用 UTC ``timestamptz``；
关系列承载可查询/连接/权限与状态；不可变内容与少量非结构化字段用 ``jsonb``。

内部状态枚举（本模块顶部）不在 ``contracts/enums.json`` 的冻结范围内——
它们是服务端实现细节，不进入 API 响应；契约枚举见 ``career_sim.enums``。
"""

from __future__ import annotations

import enum
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    column,
    false,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator

from career_sim.enums import (
    ConsentPurpose,
    CriterionStatus,
    DimensionStatus,
    Modality,
    NotObservedReason,
    PrincipalKind,
    Quality,
    RoleMode,
    SessionState,
    TurnFailureCode,
    TurnState,
)

# ---------------------------------------------------------------------------
# 内部枚举（不进入 API 契约）
# ---------------------------------------------------------------------------


class PrivacyRequestKind(str, enum.Enum):
    ACCOUNT_DELETION = "account_deletion"
    SESSION_DELETION = "session_deletion"
    RESEARCH_WITHDRAWAL = "research_withdrawal"
    DATA_EXPORT = "data_export"


class PrivacyRequestStatus(str, enum.Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ContentStatus(str, enum.Enum):
    ACTIVE = "active"
    ARCHIVED = "archived"


class ReleaseStatus(str, enum.Enum):
    """published=可创建新会话；retired=下架，仅阻止新进入，不抹掉已有报告。"""

    PUBLISHED = "published"
    RETIRED = "retired"


class ReviewStatus(str, enum.Enum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class JobState(str, enum.Enum):
    PENDING = "pending"
    LEASED = "leased"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DEAD = "dead"


class TurnQuestionKind(str, enum.Enum):
    OPENING = "opening"
    PROBE = "probe"
    FALLBACK = "fallback"


class UtteranceSpeaker(str, enum.Enum):
    STUDENT = "student"
    ROLE = "role"


class UtteranceKind(str, enum.Enum):
    """asr_draft 与 student_confirmed 物理分开，后者不可覆盖（§3）。"""

    ASR_DRAFT = "asr_draft"
    STUDENT_CONFIRMED = "student_confirmed"
    ROLE_REPLY = "role_reply"


class UtteranceSource(str, enum.Enum):
    TYPED = "typed"
    ASR_DRAFT = "asr_draft"
    ASR_CONFIRMED = "asr_confirmed"
    ASR_CORRECTED = "asr_corrected"
    TYPED_RECOVERY = "typed_recovery"
    ROLE_MODEL = "role_model"
    ROLE_SCRIPT_FALLBACK = "role_script_fallback"


class AudioStagingStatus(str, enum.Enum):
    REGISTERED = "registered"
    PROCESSING = "processing"
    PROCESSED = "processed"
    FAILED = "failed"
    PURGED = "purged"


class SampleKind(str, enum.Enum):
    PRIMARY = "primary"
    RESAMPLE = "resample"
    ADDITIONAL_REVIEW = "additional_review"


class SampleStatus(str, enum.Enum):
    PENDING = "pending"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    REJECTED = "rejected"


class ReportStatus(str, enum.Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    WITHDRAWN = "withdrawn"


class StudyStatus(str, enum.Enum):
    ACTIVE = "active"
    WITHDRAWN = "withdrawn"
    EXPIRED = "expired"


class SlotType(str, enum.Enum):
    BASELINE = "baseline"
    PRETEST = "pretest"
    PRACTICE = "practice"
    POSTTEST = "posttest"
    FOLLOWUP = "followup"


class ExportStatus(str, enum.Enum):
    REQUESTED = "requested"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPORTED = "exported"
    REVOKED = "revoked"
    PURGED = "purged"


class AuditSeverity(str, enum.Enum):
    INFO = "info"
    NOTICE = "notice"
    WARNING = "warning"
    CRITICAL = "critical"


# ---------------------------------------------------------------------------
# 通用类型
# ---------------------------------------------------------------------------


class JsonB(TypeDecorator[Any]):
    """PostgreSQL 上用 ``jsonb``，其它方言（SQLite 测试）用 ``JSON``。"""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(JSONB())
        return dialect.type_descriptor(JSON())


def _enum_type(enum_cls: type[enum.Enum]) -> Enum:
    """VARCHAR + CHECK 的枚举列：持久化枚举**值**（不是成员名）。"""
    length = max(len(member.value) for member in enum_cls) + 8
    return Enum(
        enum_cls,
        native_enum=False,
        values_callable=lambda cls: [member.value for member in cls],
        length=length,
    )


class Base(DeclarativeBase):
    """全部表的元数据根。"""


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


#: 未决轮次状态：单会话至多一个（§3「对未决轮次做部分唯一索引」）。
PENDING_TURN_STATES: tuple[TurnState, ...] = (
    TurnState.ASR_PENDING,
    TurnState.TRANSCRIPT_REVIEW,
    TurnState.ROLE_PENDING,
)

#: 活跃作业状态：同类型/对象最多一个活跃作业（§3）。
ACTIVE_JOB_STATES: tuple[JobState, ...] = (JobState.PENDING, JobState.LEASED)

#: 部分唯一索引谓词。用自由 ColumnClause 表达，避免在类体内依赖 MappedColumn 的运算符。
_PENDING_TURN_PREDICATE = column("state").in_(tuple(s.value for s in PENDING_TURN_STATES))
_ACTIVE_JOB_PREDICATE = column("state").in_(tuple(s.value for s in ACTIVE_JOB_STATES))
_OPEN_PRIVACY_PREDICATE = column("status").in_(
    (PrivacyRequestStatus.PENDING.value, PrivacyRequestStatus.IN_PROGRESS.value)
)
_NOT_NULL_PREDICATE = column("creation_key").is_not(None)


# ---------------------------------------------------------------------------
# 身份 / 隐私
# ---------------------------------------------------------------------------


class Principal(TimestampMixin, Base):
    __tablename__ = "principals"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    kind: Mapped[PrincipalKind] = mapped_column(_enum_type(PrincipalKind), nullable=False)
    display_alias: Mapped[str | None] = mapped_column(String(64))
    # 主体级 revision：同意登记/删除受理/登录轮换等有意义变更时递增，
    # 供 GET /me、PUT /me/consents、DELETE /me 的回执使用（契约中为可选字段）。
    revision: Mapped[int] = mapped_column(Integer, server_default="1", nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    account: Mapped[Account | None] = relationship(
        back_populates="principal", cascade="all, delete-orphan", uselist=False
    )
    sessions: Mapped[list[TrainingSession]] = relationship(back_populates="principal")

    __table_args__ = (
        Index("ix_principals_kind_created", "kind", "created_at"),
        CheckConstraint("revision >= 1", name="ck_principals_revision"),
    )


class Account(TimestampMixin, Base):
    __tablename__ = "accounts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="RESTRICT"), nullable=False, unique=True
    )
    handle_norm: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    handle_display: Mapped[str] = mapped_column(String(64), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    password_algo: Mapped[str] = mapped_column(String(32), server_default="argon2id")
    password_updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    principal: Mapped[Principal] = relationship(back_populates="account")


class ModelConnection(TimestampMixin, Base):
    """每账号多槽位 BYOK 元数据（actor/judge/asr）；凭据只存在系统凭据库。"""

    __tablename__ = "model_connections"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    slot: Mapped[str] = mapped_column(String(16), nullable=False, server_default="actor")
    protocol: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="chat_completions"
    )
    base_url: Mapped[str] = mapped_column(String(512), nullable=False)
    model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    credential_ref: Mapped[str] = mapped_column(String(36), nullable=False)
    retired_refs: Mapped[list[str]] = mapped_column(JsonB, nullable=False, default=list)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    test_status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="untested")
    test_attempt: Mapped[str | None] = mapped_column(String(36))
    test_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("principal_id", "slot", name="uq_model_connections_principal_slot"),
        CheckConstraint("slot IN ('actor', 'judge', 'asr')", name="ck_model_connections_slot"),
        CheckConstraint(
            "protocol IN ('chat_completions', 'audio_transcriptions')",
            name="ck_model_connections_protocol",
        ),
        CheckConstraint("revision >= 1", name="ck_model_connections_revision"),
    )


class LoginSession(TimestampMixin, Base):
    __tablename__ = "login_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    csrf_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    client_label: Mapped[str | None] = mapped_column(String(64))
    issued_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (Index("ix_login_sessions_principal_issued", "principal_id", "issued_at"),)


class ConsentEvent(TimestampMixin, Base):
    __tablename__ = "consent_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    purpose: Mapped[ConsentPurpose] = mapped_column(_enum_type(ConsentPurpose), nullable=False)
    event_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    granted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    notice_version: Mapped[str] = mapped_column(String(16), nullable=False)
    source: Mapped[str] = mapped_column(String(16), server_default="api", nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint("principal_id", "purpose", "event_seq", name="uq_consent_event_seq"),
        Index("ix_consent_events_lookup", "principal_id", "purpose", "event_seq"),
    )


class PrivacyRequest(TimestampMixin, Base):
    __tablename__ = "privacy_requests"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[PrivacyRequestKind] = mapped_column(
        _enum_type(PrivacyRequestKind), nullable=False
    )
    status: Mapped[PrivacyRequestStatus] = mapped_column(
        _enum_type(PrivacyRequestStatus),
        server_default=PrivacyRequestStatus.PENDING.value,
        nullable=False,
    )
    scope: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    receipt: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        Index("ix_privacy_requests_principal_status", "principal_id", "status", "requested_at"),
        # 同一主体同一类型最多一个未完成请求（最少状态与处理时限）。
        Index(
            "uq_privacy_requests_open",
            "principal_id",
            "kind",
            unique=True,
            postgresql_where=_OPEN_PRIVACY_PREDICATE,
            sqlite_where=_OPEN_PRIVACY_PREDICATE,
        ),
    )


# ---------------------------------------------------------------------------
# 内容 / 发布
# ---------------------------------------------------------------------------


class Scenario(TimestampMixin, Base):
    """内容注册表：稳定业务键；版本在 ``scenario_versions``。"""

    __tablename__ = "scenarios"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    stable_key: Mapped[str] = mapped_column(String(48), nullable=False, unique=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[ContentStatus] = mapped_column(
        _enum_type(ContentStatus), server_default=ContentStatus.ACTIVE.value, nullable=False
    )


class RoleVersion(TimestampMixin, Base):
    __tablename__ = "role_versions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    stable_key: Mapped[str] = mapped_column(String(48), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    identity: Mapped[str] = mapped_column(Text, nullable=False)
    stance: Mapped[str] = mapped_column(Text, nullable=False)
    knowledge_boundary: Mapped[str] = mapped_column(Text, nullable=False)
    emotion_tone: Mapped[str] = mapped_column(Text, nullable=False)
    probe_strategy: Mapped[str] = mapped_column(Text, nullable=False)
    disclosable_fact_ids: Mapped[list[str]] = mapped_column(JsonB, server_default="[]")
    review_status: Mapped[ReviewStatus] = mapped_column(
        _enum_type(ReviewStatus), server_default=ReviewStatus.DRAFT.value, nullable=False
    )

    __table_args__ = (
        UniqueConstraint("stable_key", "version", name="uq_role_versions_key_version"),
        CheckConstraint("version >= 1", name="ck_role_versions_version"),
    )


class ScenarioVersion(TimestampMixin, Base):
    __tablename__ = "scenario_versions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    stable_key: Mapped[str] = mapped_column(String(48), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    role_stable_key: Mapped[str] = mapped_column(String(48), nullable=False)
    role_version: Mapped[int] = mapped_column(Integer, nullable=False)
    public_constraints: Mapped[list[str]] = mapped_column(JsonB, server_default="[]")
    modality_support: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    estimated_minutes: Mapped[int] = mapped_column(Integer, server_default="8")
    opening: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    phases: Mapped[list[dict[str, Any]]] = mapped_column(JsonB, server_default="[]")
    disclosure_rules: Mapped[list[dict[str, Any]]] = mapped_column(JsonB, server_default="[]")
    hidden_references: Mapped[list[dict[str, Any]]] = mapped_column(JsonB, server_default="[]")
    fallback_probes: Mapped[list[dict[str, Any]]] = mapped_column(JsonB, server_default="[]")
    end_rules: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    expected_main_turns: Mapped[int] = mapped_column(Integer, server_default="5")
    criterion_candidates: Mapped[list[str]] = mapped_column(JsonB, server_default="[]")
    review_status: Mapped[ReviewStatus] = mapped_column(
        _enum_type(ReviewStatus), server_default=ReviewStatus.DRAFT.value, nullable=False
    )
    audit: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")

    __table_args__ = (
        UniqueConstraint("stable_key", "version", name="uq_scenario_versions_key_version"),
        CheckConstraint("version >= 1", name="ck_scenario_versions_version"),
        CheckConstraint(
            "expected_main_turns >= 1 AND expected_main_turns <= 8",
            name="ck_scenario_versions_main_turns",
        ),
    )


class RubricVersion(TimestampMixin, Base):
    __tablename__ = "rubric_versions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    stable_key: Mapped[str] = mapped_column(String(48), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    applies_to_scenario_keys: Mapped[list[str]] = mapped_column(JsonB, server_default="[]")
    level_scale: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    dimensions: Mapped[list[dict[str, Any]]] = mapped_column(JsonB, server_default="[]")
    aggregation: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    language: Mapped[str] = mapped_column(String(16), server_default="zh-CN")
    input_contract: Mapped[str] = mapped_column(String(32), server_default="text_only")
    review_status: Mapped[ReviewStatus] = mapped_column(
        _enum_type(ReviewStatus), server_default=ReviewStatus.DRAFT.value, nullable=False
    )
    notes: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("stable_key", "version", name="uq_rubric_versions_key_version"),
        CheckConstraint("version >= 1", name="ck_rubric_versions_version"),
    )


class PromptVersion(TimestampMixin, Base):
    __tablename__ = "prompt_versions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    stable_key: Mapped[str] = mapped_column(String(48), nullable=False)
    version: Mapped[str] = mapped_column(String(16), nullable=False)
    language: Mapped[str] = mapped_column(String(16), server_default="zh-CN")
    actor: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    judge: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    separation: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")

    __table_args__ = (
        UniqueConstraint("stable_key", "version", name="uq_prompt_versions_key_version"),
    )


class Release(TimestampMixin, Base):
    """不可变发布清单：创建会话时锁定整包（docs/domain-and-api.md §1 不变量 1）。"""

    __tablename__ = "releases"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    stable_key: Mapped[str] = mapped_column(String(48), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    schema_version: Mapped[str] = mapped_column(String(16), nullable=False)
    scenario_stable_key: Mapped[str] = mapped_column(String(48), nullable=False)
    role_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("role_versions.id", ondelete="RESTRICT"), nullable=False
    )
    scenario_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("scenario_versions.id", ondelete="RESTRICT"), nullable=False
    )
    rubric_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("rubric_versions.id", ondelete="RESTRICT"), nullable=False
    )
    prompt_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("prompt_versions.id", ondelete="RESTRICT"), nullable=False
    )
    scorer_policy_version: Mapped[str] = mapped_column(String(16), nullable=False)
    scorer_policy: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    provider_profile: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    digest: Mapped[str] = mapped_column(String(80), nullable=False)
    release_status: Mapped[ReleaseStatus] = mapped_column(
        _enum_type(ReleaseStatus), nullable=False
    )
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    review: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    notice: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("stable_key", "version", name="uq_releases_key_version"),
        CheckConstraint("version >= 1", name="ck_releases_version"),
        Index("ix_releases_scenario_status", "scenario_stable_key", "release_status"),
    )


# ---------------------------------------------------------------------------
# 训练
# ---------------------------------------------------------------------------


class TrainingSession(TimestampMixin, Base):
    __tablename__ = "training_sessions"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    release_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("releases.id", ondelete="RESTRICT"), nullable=False
    )
    state: Mapped[SessionState] = mapped_column(
        _enum_type(SessionState), server_default=SessionState.OPEN.value, nullable=False
    )
    revision: Mapped[int] = mapped_column(Integer, server_default="1", nullable=False)
    modality: Mapped[Modality] = mapped_column(_enum_type(Modality), nullable=False)
    phase_code: Mapped[str] = mapped_column(String(32), nullable=False)
    latest_role_mode: Mapped[RoleMode | None] = mapped_column(_enum_type(RoleMode))
    quality: Mapped[Quality | None] = mapped_column(_enum_type(Quality))
    creation_key: Mapped[str | None] = mapped_column(String(128))
    comparison_key: Mapped[str | None] = mapped_column(String(128))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    report_ready_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deletion_reason: Mapped[str | None] = mapped_column(String(200))
    controlled_mode: Mapped[bool] = mapped_column(
        Boolean, server_default=false(), nullable=False
    )
    study_arm: Mapped[str | None] = mapped_column(String(24))
    timepoint: Mapped[str | None] = mapped_column(String(16))
    form_id: Mapped[str | None] = mapped_column(String(16))

    principal: Mapped[Principal] = relationship(back_populates="sessions")
    turns: Mapped[list[Turn]] = relationship(
        back_populates="session", order_by="Turn.ordinal", cascade="all, delete-orphan"
    )

    __table_args__ = (
        CheckConstraint("revision >= 1", name="ck_training_sessions_revision"),
        CheckConstraint(
            "study_arm IS NULL OR study_arm IN ('intervention', 'control', 'unspecified')",
            name="ck_training_sessions_study_arm",
        ),
        CheckConstraint(
            "timepoint IS NULL OR timepoint IN ('T0', 'T4', 'practice')",
            name="ck_training_sessions_timepoint",
        ),
        CheckConstraint(
            "form_id IS NULL OR form_id IN ('form_a', 'form_b')",
            name="ck_training_sessions_form_id",
        ),
        # (principal_id, created_at, id) 支持游标历史（§3）
        Index("ix_training_sessions_history", "principal_id", "created_at", "id"),
        Index("ix_training_sessions_state", "state", "created_at"),
        # 创建重试同一键只产生一个会话（§3）
        Index(
            "uq_training_sessions_creation_key",
            "principal_id",
            "creation_key",
            unique=True,
            postgresql_where=_NOT_NULL_PREDICATE,
            sqlite_where=_NOT_NULL_PREDICATE,
        ),
    )


class Turn(TimestampMixin, Base):
    __tablename__ = "turns"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("training_sessions.id", ondelete="CASCADE"), nullable=False
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[TurnState] = mapped_column(_enum_type(TurnState), nullable=False)
    modality: Mapped[Modality] = mapped_column(_enum_type(Modality), nullable=False)
    role_mode: Mapped[RoleMode | None] = mapped_column(_enum_type(RoleMode))
    phase_code: Mapped[str] = mapped_column(String(32), nullable=False)
    question_kind: Mapped[TurnQuestionKind] = mapped_column(
        _enum_type(TurnQuestionKind), nullable=False
    )
    probe_key: Mapped[str | None] = mapped_column(String(64))
    question_text: Mapped[str] = mapped_column(Text, nullable=False)
    failure_code: Mapped[TurnFailureCode | None] = mapped_column(_enum_type(TurnFailureCode))
    failure_detail: Mapped[str | None] = mapped_column(String(300))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    discarded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    session: Mapped[TrainingSession] = relationship(back_populates="turns")
    utterances: Mapped[list[Utterance]] = relationship(
        back_populates="turn", order_by="Utterance.ordinal", cascade="all, delete-orphan"
    )
    audio: Mapped[AudioStaging | None] = relationship(
        back_populates="turn", uselist=False, cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("session_id", "ordinal", name="uq_turns_session_ordinal"),
        CheckConstraint("ordinal >= 1", name="ck_turns_ordinal"),
        Index("ix_turns_session_state", "session_id", "state"),
        # 未决轮次部分唯一索引：每会话至多一个未决轮次（§3 / 不变量 3）
        Index(
            "uq_turns_single_pending_per_session",
            "session_id",
            unique=True,
            postgresql_where=_PENDING_TURN_PREDICATE,
            sqlite_where=_PENDING_TURN_PREDICATE,
        ),
    )


class Utterance(TimestampMixin, Base):
    """话轮片段；语音草稿与 student confirmed 物理/逻辑分开，后者不可覆盖（§3）。"""

    __tablename__ = "utterances"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("training_sessions.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("turns.id", ondelete="CASCADE"), nullable=False
    )
    speaker: Mapped[UtteranceSpeaker] = mapped_column(
        _enum_type(UtteranceSpeaker), nullable=False
    )
    utterance_key: Mapped[str] = mapped_column(String(32), nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, server_default="1", nullable=False)
    kind: Mapped[UtteranceKind] = mapped_column(_enum_type(UtteranceKind), nullable=False)
    source: Mapped[UtteranceSource] = mapped_column(
        _enum_type(UtteranceSource), nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)
    text_digest: Mapped[str] = mapped_column(String(32), nullable=False)
    segments: Mapped[list[dict[str, Any]]] = mapped_column(JsonB, server_default="[]")
    quality: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    superseded_by_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("utterances.id", ondelete="SET NULL")
    )
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    turn: Mapped[Turn] = relationship(back_populates="utterances")

    __table_args__ = (
        UniqueConstraint("session_id", "utterance_key", name="uq_utterances_session_key"),
        Index("ix_utterances_turn", "turn_id", "ordinal"),
        Index("ix_utterances_session_kind", "session_id", "kind"),
    )


class AudioStaging(TimestampMixin, Base):
    """只存随机存储键、检测格式、时长、TTL；不存路径可猜测信息（§3）。"""

    __tablename__ = "audio_staging"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("training_sessions.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("turns.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    storage_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    detected_mime: Mapped[str] = mapped_column(String(128), nullable=False)
    detected_format: Mapped[str] = mapped_column(String(32), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[AudioStagingStatus] = mapped_column(
        _enum_type(AudioStagingStatus),
        server_default=AudioStagingStatus.REGISTERED.value,
        nullable=False,
    )
    ttl_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    purged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    turn: Mapped[Turn] = relationship(back_populates="audio")

    __table_args__ = (
        CheckConstraint("size_bytes > 0", name="ck_audio_staging_size"),
        CheckConstraint("duration_ms > 0", name="ck_audio_staging_duration"),
        Index("ix_audio_staging_status_ttl", "status", "ttl_expires_at"),
    )


# ---------------------------------------------------------------------------
# 评分
# ---------------------------------------------------------------------------


class AssessmentSnapshot(TimestampMixin, Base):
    __tablename__ = "assessment_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("training_sessions.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    release_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("releases.id", ondelete="RESTRICT"), nullable=False
    )
    rubric_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("rubric_versions.id", ondelete="RESTRICT"), nullable=False
    )
    prompt_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("prompt_versions.id", ondelete="RESTRICT"), nullable=False
    )
    scorer_policy_version: Mapped[str] = mapped_column(String(16), nullable=False)
    provider_profile: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    answer_utterance_ids: Mapped[list[str]] = mapped_column(JsonB, server_default="[]")
    content_digest: Mapped[str] = mapped_column(String(80), nullable=False)
    # 独立于作答摘要；旧快照保持 NULL，不从当前发布内容倒填历史身份。
    release_content_digest: Mapped[str | None] = mapped_column(String(80))
    comparison_key: Mapped[str | None] = mapped_column(String(128))
    frozen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    samples: Mapped[list[AssessmentSample]] = relationship(
        back_populates="snapshot", order_by="AssessmentSample.created_at"
    )
    report: Mapped[Report | None] = relationship(
        back_populates="snapshot", uselist=False
    )

    __table_args__ = (
        Index("ix_assessment_snapshots_principal", "principal_id", "frozen_at"),
    )


class AssessmentSample(TimestampMixin, Base):
    """原评分样本：候选分、引用、校验结论与真实模型标识，按留存和用途受限（§3）。"""

    __tablename__ = "assessment_samples"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("assessment_snapshots.id", ondelete="CASCADE"), nullable=False
    )
    slot: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[SampleKind] = mapped_column(_enum_type(SampleKind), nullable=False)
    judge_provider: Mapped[str] = mapped_column(String(32), nullable=False)
    judge_model_id: Mapped[str] = mapped_column(String(128), nullable=False)
    judge_temperature: Mapped[Decimal] = mapped_column(Numeric(3, 2), nullable=False)
    request_key: Mapped[str] = mapped_column(String(128), nullable=False)
    raw_output: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    parsed: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    accepted_count: Mapped[int] = mapped_column(Integer, server_default="0")
    rejected_count: Mapped[int] = mapped_column(Integer, server_default="0")
    usage: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[SampleStatus] = mapped_column(
        _enum_type(SampleStatus),
        server_default=SampleStatus.PENDING.value,
        nullable=False,
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_detail: Mapped[str | None] = mapped_column(String(300))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    snapshot: Mapped[AssessmentSnapshot] = relationship(back_populates="samples")

    __table_args__ = (
        UniqueConstraint("snapshot_id", "slot", name="uq_assessment_samples_slot"),
        Index("ix_assessment_samples_snapshot_kind", "snapshot_id", "kind"),
    )


class Report(TimestampMixin, Base):
    __tablename__ = "reports"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("assessment_snapshots.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("training_sessions.id", ondelete="CASCADE"), nullable=False
    )
    principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    release_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("releases.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[ReportStatus] = mapped_column(
        _enum_type(ReportStatus), server_default=ReportStatus.DRAFT.value, nullable=False
    )
    quality: Mapped[Quality] = mapped_column(_enum_type(Quality), nullable=False)
    overall_score: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    comparison_key: Mapped[str | None] = mapped_column(String(128))
    coverage: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    auxiliary_metrics: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    snapshot: Mapped[AssessmentSnapshot] = relationship(back_populates="report")
    criterion_results: Mapped[list[CriterionResult]] = relationship(
        back_populates="report", order_by="CriterionResult.criterion_code"
    )

    __table_args__ = (
        CheckConstraint(
            "overall_score IS NULL OR (overall_score >= 0 AND overall_score <= 100)",
            name="ck_reports_overall_score",
        ),
        Index("ix_reports_principal_published", "principal_id", "published_at"),
    )


class CriterionResult(Base):
    __tablename__ = "criterion_results"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    report_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("reports.id", ondelete="CASCADE"), nullable=False
    )
    dimension_code: Mapped[str] = mapped_column(String(8), nullable=False)
    criterion_code: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[CriterionStatus] = mapped_column(
        _enum_type(CriterionStatus), nullable=False
    )
    level: Mapped[int | None] = mapped_column(Integer)
    not_observed_reason: Mapped[NotObservedReason | None] = mapped_column(
        _enum_type(NotObservedReason)
    )
    finding: Mapped[str | None] = mapped_column(Text)
    action: Mapped[str | None] = mapped_column(Text)
    example: Mapped[str | None] = mapped_column(Text)
    note: Mapped[str | None] = mapped_column(Text)
    dimension_status: Mapped[DimensionStatus] = mapped_column(
        _enum_type(DimensionStatus), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    report: Mapped[Report] = relationship(back_populates="criterion_results")
    evidence_spans: Mapped[list[EvidenceSpan]] = relationship(
        back_populates="criterion_result", order_by="EvidenceSpan.created_at"
    )

    __table_args__ = (
        UniqueConstraint("report_id", "criterion_code", name="uq_criterion_results_code"),
        CheckConstraint("level IS NULL OR (level >= 1 AND level <= 5)", name="ck_criterion_level"),
    )


class PracticeNote(TimestampMixin, Base):
    """练习目标和可选草稿。归属、会话与场景从原作答和报告取得。"""

    __tablename__ = "practice_notes"

    utterance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("utterances.id", ondelete="CASCADE"), primary_key=True
    )
    criterion_result_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("criterion_results.id", ondelete="CASCADE"), primary_key=True
    )
    draft: Mapped[str | None] = mapped_column(String(1500))
    planned: Mapped[bool] = mapped_column(Boolean, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        CheckConstraint("planned OR draft IS NOT NULL", name="ck_practice_notes_nonempty"),
        CheckConstraint("length(draft) BETWEEN 1 AND 1500", name="ck_practice_notes_length"),
        Index("ix_practice_notes_expires", "expires_at"),
    )


class EvidenceSpan(Base):
    """证据指向 utterance_id、句段 ID、首尾码点及文本摘要（§3）。"""

    __tablename__ = "evidence_spans"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    criterion_result_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("criterion_results.id", ondelete="CASCADE"), nullable=False
    )
    report_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("reports.id", ondelete="CASCADE"), nullable=False
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("training_sessions.id", ondelete="CASCADE"), nullable=False
    )
    turn_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("turns.id", ondelete="CASCADE"), nullable=False
    )
    utterance_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("utterances.id", ondelete="CASCADE"), nullable=False
    )
    segment_id: Mapped[str] = mapped_column(String(16), nullable=False)
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    start_cp: Mapped[int] = mapped_column(Integer, nullable=False)
    end_cp: Mapped[int] = mapped_column(Integer, nullable=False)
    text_digest: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    criterion_result: Mapped[CriterionResult] = relationship(back_populates="evidence_spans")

    __table_args__ = (
        CheckConstraint("start_cp >= 0", name="ck_evidence_spans_start"),
        CheckConstraint("end_cp > start_cp", name="ck_evidence_spans_range"),
    )


# ---------------------------------------------------------------------------
# 队列 / 幂等 / 审计
# ---------------------------------------------------------------------------


class Job(TimestampMixin, Base):
    """PostgreSQL 租约式作业表（ADR-03）。

    - 事务入队：``jobs.enqueue`` 与业务数据写入同一事务。
    - ``FOR UPDATE SKIP LOCKED`` 小事务认领，提交后才执行 I/O。
    - ``lease_token`` / ``lease_until`` / ``attempts`` / ``run_after``。
    - 过期租约与旧代次结果不得写回。
    """

    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    logical_key: Mapped[str] = mapped_column(String(200), nullable=False)
    generation: Mapped[int] = mapped_column(Integer, server_default="1", nullable=False)
    state: Mapped[JobState] = mapped_column(
        _enum_type(JobState), server_default=JobState.PENDING.value, nullable=False
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    target_kind: Mapped[str | None] = mapped_column(String(64))
    target_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    lease_token: Mapped[str | None] = mapped_column(String(64))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    worker_id: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, server_default="0", nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, server_default="5", nullable=False)
    run_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    last_error_detail: Mapped[str | None] = mapped_column(String(300))
    result: Mapped[dict[str, Any] | None] = mapped_column(JsonB)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("job_type", "logical_key", "generation", name="uq_jobs_key_generation"),
        CheckConstraint("generation >= 1", name="ck_jobs_generation"),
        CheckConstraint("attempts >= 0", name="ck_jobs_attempts"),
        CheckConstraint("max_attempts >= 1", name="ck_jobs_max_attempts"),
        # (state, run_after) 支持认领（§3）
        Index("ix_jobs_claim", "state", "run_after"),
        Index("ix_jobs_type_state", "job_type", "state", "run_after"),
        Index("ix_jobs_target", "target_kind", "target_id"),
        # 同类型/对象最多一个活跃作业（§3）
        Index(
            "uq_jobs_active_logical_key",
            "job_type",
            "logical_key",
            unique=True,
            postgresql_where=_ACTIVE_JOB_PREDICATE,
            sqlite_where=_ACTIVE_JOB_PREDICATE,
        ),
    )


class IdempotencyRecord(TimestampMixin, Base):
    __tablename__ = "idempotency_records"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="CASCADE")
    )
    method: Mapped[str] = mapped_column(String(8), nullable=False)
    path: Mapped[str] = mapped_column(String(256), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    response_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        # 幂等键按主体、HTTP 方法、规范路径隔离（§3）
        UniqueConstraint(
            "principal_id", "method", "path", "idempotency_key", name="uq_idempotency_scope"
        ),
        Index("ix_idempotency_expires", "expires_at"),
    )


class AuditEvent(Base):
    """审计仅记事件和主体/资源类型等元数据；不含对话、录音、凭证（§3）。"""

    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    actor_principal_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="SET NULL")
    )
    action: Mapped[str] = mapped_column(String(96), nullable=False)
    resource_kind: Mapped[str | None] = mapped_column(String(64))
    resource_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    severity: Mapped[AuditSeverity] = mapped_column(
        _enum_type(AuditSeverity), server_default=AuditSeverity.INFO.value, nullable=False
    )
    # 注意：不能命名为 ``metadata``——Declarative API 保留该属性名。
    event_metadata: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    request_id: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        Index("ix_audit_events_action_time", "action", "occurred_at"),
        Index("ix_audit_events_resource", "resource_kind", "resource_id"),
    )


# ---------------------------------------------------------------------------
# 研究 / 导出
# ---------------------------------------------------------------------------


class StudyEnrollment(TimestampMixin, Base):
    __tablename__ = "study_enrollments"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="CASCADE"), nullable=False
    )
    research_pseudonym_id: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    protocol_version: Mapped[str] = mapped_column(String(16), nullable=False)
    consent_event_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("consent_events.id", ondelete="SET NULL")
    )
    measurement_timepoints: Mapped[list[str]] = mapped_column(JsonB, server_default="[]")
    authorized_snapshot_ids: Mapped[list[str]] = mapped_column(JsonB, server_default="[]")
    status: Mapped[StudyStatus] = mapped_column(
        _enum_type(StudyStatus), server_default=StudyStatus.ACTIVE.value, nullable=False
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    slots: Mapped[list[StudySlot]] = relationship(
        back_populates="enrollment", order_by="StudySlot.scheduled_at"
    )

    __table_args__ = (Index("ix_study_enrollments_principal", "principal_id", "status"),)


class StudySlot(TimestampMixin, Base):
    __tablename__ = "study_slots"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    enrollment_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("study_enrollments.id", ondelete="CASCADE"), nullable=False
    )
    timepoint_code: Mapped[str] = mapped_column(String(64), nullable=False)
    slot_type: Mapped[SlotType] = mapped_column(_enum_type(SlotType), nullable=False)
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("training_sessions.id", ondelete="SET NULL")
    )
    comparison_key: Mapped[str | None] = mapped_column(String(128))
    scheduled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    enrollment: Mapped[StudyEnrollment] = relationship(back_populates="slots")

    __table_args__ = (
        UniqueConstraint("enrollment_id", "timepoint_code", "slot_type", name="uq_study_slots"),
    )


class ExportBatch(TimestampMixin, Base):
    __tablename__ = "export_batches"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=uuid.uuid4)
    requested_by_principal_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="RESTRICT"), nullable=False
    )
    approved_by_principal_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("principals.id", ondelete="SET NULL")
    )
    status: Mapped[ExportStatus] = mapped_column(
        _enum_type(ExportStatus), server_default=ExportStatus.REQUESTED.value, nullable=False
    )
    scope: Mapped[dict[str, Any]] = mapped_column(JsonB, server_default="{}")
    dataset_digest: Mapped[str | None] = mapped_column(String(80))
    sample_count: Mapped[int | None] = mapped_column(Integer)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "sample_count IS NULL OR sample_count >= 0", name="ck_export_batches_count"
        ),
        Index("ix_export_batches_status", "status", "requested_at"),
    )


#: docs/domain-and-api.md §3 全部表；tests/test_migrations.py 逐一核对。
EXPECTED_TABLES: tuple[str, ...] = (
    "principals",
    "accounts",
    "login_sessions",
    "model_connections",
    "consent_events",
    "privacy_requests",
    "scenarios",
    "role_versions",
    "scenario_versions",
    "rubric_versions",
    "prompt_versions",
    "releases",
    "training_sessions",
    "turns",
    "utterances",
    "audio_staging",
    "assessment_snapshots",
    "assessment_samples",
    "reports",
    "criterion_results",
    "evidence_spans",
    "practice_notes",
    "jobs",
    "idempotency_records",
    "audit_events",
    "study_enrollments",
    "study_slots",
    "export_batches",
)


__all__ = [
    "ACTIVE_JOB_STATES",
    "EXPECTED_TABLES",
    "PENDING_TURN_STATES",
    "Account",
    "AssessmentSample",
    "AssessmentSnapshot",
    "AudioStaging",
    "AuditEvent",
    "AuditSeverity",
    "Base",
    "ConsentEvent",
    "ContentStatus",
    "CriterionResult",
    "EvidenceSpan",
    "ExportBatch",
    "ExportStatus",
    "Job",
    "JobState",
    "JsonB",
    "LoginSession",
    "ModelConnection",
    "PracticeNote",
    "PrivacyRequest",
    "PrivacyRequestKind",
    "PrivacyRequestStatus",
    "Principal",
    "PromptVersion",
    "Release",
    "ReleaseStatus",
    "Report",
    "ReportStatus",
    "ReviewStatus",
    "RoleVersion",
    "RubricVersion",
    "SampleKind",
    "SampleStatus",
    "Scenario",
    "ScenarioVersion",
    "StudyEnrollment",
    "StudySlot",
    "StudyStatus",
    "SlotType",
    "TimestampMixin",
    "Turn",
    "TurnQuestionKind",
    "TrainingSession",
    "Utterance",
    "UtteranceKind",
    "UtteranceSource",
    "UtteranceSpeaker",
]
