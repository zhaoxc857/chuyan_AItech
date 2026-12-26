"""普通训练的本地练习目标和改写草稿。

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "practice_notes",
        sa.Column("utterance_id", sa.Uuid(), sa.ForeignKey("utterances.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("criterion_result_id", sa.Uuid(), sa.ForeignKey("criterion_results.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("draft", sa.String(1500), nullable=True),
        sa.Column("planned", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("planned OR draft IS NOT NULL", name="ck_practice_notes_nonempty"),
        sa.CheckConstraint("length(draft) BETWEEN 1 AND 1500", name="ck_practice_notes_length"),
    )
    op.create_index("ix_practice_notes_expires", "practice_notes", ["expires_at"])


def downgrade() -> None:
    op.drop_table("practice_notes")
