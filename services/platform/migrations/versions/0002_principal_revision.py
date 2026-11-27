"""主体级 revision 列

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-21

``principals.revision``：同意登记、删除受理、登录轮换等主体级有意义变更时递增，
供 ``GET /me`` / ``PUT /me/consents/{purpose}`` / ``DELETE /me`` 的回执使用
（契约中该字段为可选，但示例值都有，补上更有利于前端）。

用 ``batch_alter_table`` 而不是裸 ``add_column`` + ``create_check_constraint``：
SQLite 不支持 ``ALTER`` 约束，需要 copy-and-move 的批处理模式；
PostgreSQL 下批处理退化成普通 ``ALTER TABLE``，两条路径行为一致。
（0001 已冻结为显式 DDL 且建表时不带该列，因此全新库与升级库最终 schema 一致。）
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("principals") as batch_op:
        batch_op.add_column(
            sa.Column("revision", sa.Integer(), nullable=False, server_default="1")
        )
        batch_op.create_check_constraint("ck_principals_revision", "revision >= 1")


def downgrade() -> None:
    with op.batch_alter_table("principals") as batch_op:
        batch_op.drop_constraint("ck_principals_revision", type_="check")
        batch_op.drop_column("revision")
