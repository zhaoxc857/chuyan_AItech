"""提交时冻结发布内容身份；旧快照不从当前发布行补写。

Revision ID: 0005
Revises: 0004
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # NULL 表示没有提交时的可信内容身份，业务门禁拒绝派发或重标历史报告。
    op.add_column(
        "assessment_snapshots", sa.Column("release_content_digest", sa.String(80), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("assessment_snapshots", "release_content_digest")
