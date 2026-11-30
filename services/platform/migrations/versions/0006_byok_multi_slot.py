"""BYOK 多槽位连接（actor/judge/asr）、宽模型名与报告声学辅助指标。

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    dialect = bind.dialect.name
    inspector = sa.inspect(bind)

    if dialect == "sqlite":
        reflected = sa.Table("model_connections", sa.MetaData(), autoload_with=bind)
        for constraint in list(reflected.constraints):
            if isinstance(constraint, sa.UniqueConstraint) and [
                col.name for col in constraint.columns
            ] == ["principal_id"]:
                reflected.constraints.remove(constraint)
        batch_ctx = op.batch_alter_table(
            "model_connections", copy_from=reflected, recreate="always"
        )
    else:
        unique_names = [
            uc["name"]
            for uc in inspector.get_unique_constraints("model_connections")
            if uc.get("column_names") == ["principal_id"] and uc.get("name")
        ]
        batch_ctx = op.batch_alter_table("model_connections")

    with batch_ctx as batch_op:
        if dialect != "sqlite":
            for uc_name in unique_names:
                batch_op.drop_constraint(uc_name, type_="unique")
        batch_op.add_column(
            sa.Column("slot", sa.String(16), nullable=False, server_default="actor")
        )
        batch_op.add_column(
            sa.Column(
                "protocol",
                sa.String(32),
                nullable=False,
                server_default="chat_completions",
            )
        )
        batch_op.create_unique_constraint(
            "uq_model_connections_principal_slot", ["principal_id", "slot"]
        )
        batch_op.create_check_constraint(
            "ck_model_connections_slot", "slot IN ('actor', 'judge', 'asr')"
        )
        batch_op.create_check_constraint(
            "ck_model_connections_protocol",
            "protocol IN ('chat_completions', 'audio_transcriptions')",
        )

    with op.batch_alter_table("assessment_samples") as batch_op:
        batch_op.alter_column(
            "judge_model_id",
            existing_type=sa.String(64),
            type_=sa.String(128),
            existing_nullable=False,
        )

    op.add_column(
        "reports",
        sa.Column(
            "auxiliary_metrics",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=True,
        ),
    )


def downgrade() -> None:
    with op.batch_alter_table("reports") as batch_op:
        batch_op.drop_column("auxiliary_metrics")

    with op.batch_alter_table("assessment_samples") as batch_op:
        batch_op.alter_column(
            "judge_model_id",
            existing_type=sa.String(128),
            type_=sa.String(64),
            existing_nullable=False,
        )

    op.execute(sa.text("DELETE FROM model_connections WHERE slot != 'actor'"))

    bind = op.get_bind()
    dialect = bind.dialect.name
    if dialect == "sqlite":
        reflected = sa.Table("model_connections", sa.MetaData(), autoload_with=bind)
        for constraint in list(reflected.constraints):
            if isinstance(constraint, sa.UniqueConstraint) and {
                col.name for col in constraint.columns
            } == {"principal_id", "slot"}:
                reflected.constraints.remove(constraint)
            elif isinstance(constraint, sa.CheckConstraint) and constraint.name in {
                "ck_model_connections_slot",
                "ck_model_connections_protocol",
            }:
                reflected.constraints.remove(constraint)
        with op.batch_alter_table(
            "model_connections", copy_from=reflected, recreate="always"
        ) as batch_op:
            batch_op.drop_column("protocol")
            batch_op.drop_column("slot")
            batch_op.create_unique_constraint(
                "model_connections_principal_id_key", ["principal_id"]
            )
    else:
        with op.batch_alter_table("model_connections") as batch_op:
            batch_op.drop_constraint("ck_model_connections_protocol", type_="check")
            batch_op.drop_constraint("ck_model_connections_slot", type_="check")
            batch_op.drop_constraint("uq_model_connections_principal_slot", type_="unique")
            batch_op.drop_column("protocol")
            batch_op.drop_column("slot")
            batch_op.create_unique_constraint(
                "model_connections_principal_id_key", ["principal_id"]
            )
