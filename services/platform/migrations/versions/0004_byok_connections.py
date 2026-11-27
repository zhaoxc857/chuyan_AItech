"""用户自备模型凭据的元数据（不存明文或加密 Key）。

Revision ID: 0004
Revises: 0003
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_connections",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("principal_id", sa.Uuid(), nullable=False),
        sa.Column("base_url", sa.String(512), nullable=False),
        sa.Column("model_id", sa.String(128), nullable=False),
        sa.Column("credential_ref", sa.String(36), nullable=False),
        sa.Column("retired_refs", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("test_status", sa.String(32), nullable=False, server_default="untested"),
        sa.Column("test_attempt", sa.String(36)),
        sa.Column("test_started_at", sa.DateTime(timezone=True)),
        sa.Column("tested_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(["principal_id"], ["principals.id"], ondelete="CASCADE"),
        sa.UniqueConstraint("principal_id"),
        sa.CheckConstraint("revision >= 1", name="ck_model_connections_revision"),
    )


def downgrade() -> None:
    # 凭据库不属于 DB 事务；降级前须先在账号页删除模型配置。
    op.drop_table("model_connections")
