"""受控施测模式字段（controlled_mode、study_arm、timepoint、form_id）。

Revision ID: 0007
Revises: 0006
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("training_sessions") as batch_op:
        batch_op.add_column(
            sa.Column("controlled_mode", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(sa.Column("study_arm", sa.String(24), nullable=True))
        batch_op.add_column(sa.Column("timepoint", sa.String(16), nullable=True))
        batch_op.add_column(sa.Column("form_id", sa.String(16), nullable=True))
        batch_op.create_check_constraint(
            "ck_training_sessions_study_arm",
            "study_arm IS NULL OR study_arm IN ('intervention', 'control', 'unspecified')",
        )
        batch_op.create_check_constraint(
            "ck_training_sessions_timepoint",
            "timepoint IS NULL OR timepoint IN ('T0', 'T4', 'practice')",
        )
        batch_op.create_check_constraint(
            "ck_training_sessions_form_id",
            "form_id IS NULL OR form_id IN ('form_a', 'form_b')",
        )


def downgrade() -> None:
    with op.batch_alter_table("training_sessions") as batch_op:
        batch_op.drop_constraint("ck_training_sessions_form_id", type_="check")
        batch_op.drop_constraint("ck_training_sessions_timepoint", type_="check")
        batch_op.drop_constraint("ck_training_sessions_study_arm", type_="check")
        batch_op.drop_column("form_id")
        batch_op.drop_column("timepoint")
        batch_op.drop_column("study_arm")
        batch_op.drop_column("controlled_mode")
