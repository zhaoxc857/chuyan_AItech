"""移除邀请码机制：注册开放

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-23

桌面单机场景不需要运维发放邀请码：自选账号名 + 口令即可注册，账号名唯一约束
（``UNIQUE(accounts.handle_norm)``）即全部准入控制。因此删除 ``invite_codes``
表与 ``InviteCode`` / ``InviteStatus`` 模型、``INVITE_CODE_INVALID`` 错误码，
``RegisterRequest`` 不再声明 ``inviteCode``。

``0001_initial.py`` 是**冻结快照**，写下即不改；所以本迁移显式 ``drop_table``，
``downgrade`` 原样重建（含唯一约束、CHECK 与索引），保证回滚能力：
``upgrade head -> downgrade base -> upgrade head`` 在 PostgreSQL 与 SQLite 上都可重复执行。

用 ``op.drop_table`` / ``op.create_table`` 而不是 ``batch_alter_table``：
本迁移只整表增删，没有需要 copy-and-move 的列级变更（SQLite 不支持 ALTER 约束），
两条方言走同一条路径。
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """删除邀请码表（其数据在开放注册下不再有意义）。"""
    op.drop_table("invite_codes")


def downgrade() -> None:
    """按 0001 的 DDL 原样重建 invite_codes，保回滚能力。"""
    op.create_table(
        "invite_codes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.String(length=64), nullable=False),
        sa.Column("code_prefix", sa.String(length=8), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "pending",
                "consumed",
                "revoked",
                "expired",
                name="invitestatus",
                native_enum=False,
                length=16,
            ),
            nullable=False,
            server_default="pending",
        ),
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
    op.create_index("ix_invite_codes_status_expires", "invite_codes", ["status", "expires_at"])
