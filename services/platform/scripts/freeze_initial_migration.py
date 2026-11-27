#!/usr/bin/env python3
"""把 Alembic 0001 初始迁移**冻结**成不依赖应用的显式 DDL。

## 为什么需要它

t3 的 ``0001_initial.py`` 用**实时** ``Base.metadata.sorted_tables`` 建表。
这看起来 DRY，实际不可复现：

- 任何后续模型改动都会 retroactive 改变 0001 的 DDL；
- 「全新库 upgrade head」与「升级库 upgrade head」会走向不同 schema；
- 后续迁移在全新库上必然重复加列（0001/0002 双重加 ``principals.revision``
  就是这么暴露的），而且没有 PostgreSQL 的测试 run 完全看不到。

Alembic 的 ``versions/*.py`` 是**历史快照**：写下的那一刻就冻结，
之后只增不改。本脚本在生成期跑一次，产出的文件即冻结产物；
模型后续演进必须新写迁移（0003、0004…），并由
``tests/test_migrations.py::test_fresh_upgrade_matches_metadata`` 断言
「升级后的库」与「当前模型」没有差异。

## 用法

    python scripts/freeze_initial_migration.py                  # 打印到 stdout
    python scripts/freeze_initial_migration.py --write          # 覆盖 0001_initial.py
    python scripts/freeze_initial_migration.py --write --exclude principals.revision

``--exclude`` 用于「该列由后续迁移添加」：0001 建表时不带它，
0002 再 ``add_column``，两条路径最终 schema 一致。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for _extra in (ROOT / "src", ROOT / ".deps"):
    if _extra.is_dir():
        sys.path.append(str(_extra))

from sqlalchemy import (  # noqa: E402
    CheckConstraint,
    ForeignKeyConstraint,
    PrimaryKeyConstraint,
    UniqueConstraint,
)
from sqlalchemy.dialects import postgresql  # noqa: E402

from career_sim.domain.models import Base  # noqa: E402

TARGET = ROOT / "migrations" / "versions" / "0001_initial.py"

HEADER = '''"""初始 schema：docs/domain-and-api.md §3 全部表（**冻结快照**）。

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

principals/accounts/login_sessions、consent_events/privacy_requests、
scenarios/role_versions/scenario_versions/rubric_versions/prompt_versions/releases、
training_sessions、turns/utterances/audio_staging、
assessment_snapshots/assessment_samples、reports/criterion_results/evidence_spans、
jobs/idempotency_records/audit_events、study_enrollments/study_slots/export_batches。

ID 用 UUID，时间用 UTC ``timestamptz``，内容字段用 ``jsonb``；
``principals.revision`` 由 0002 添加（见该迁移说明）。
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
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
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None
'''

_TYPE_MAP = {
    "Uuid": "sa.Uuid()",
    "String": "sa.String(length={length})",
    "Text": "sa.Text()",
    "Integer": "sa.Integer()",
    "BigInteger": "sa.BigInteger()",
    "Boolean": "sa.Boolean()",
    "Numeric": "sa.Numeric(precision={precision}, scale={scale})",
    "DateTime": "sa.DateTime(timezone={timezone})",
    "JsonB": "JsonB()",
}


def _literal(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _type_expr(column) -> str:
    type_ = column.type
    name = type(type_).__name__
    if name == "Enum":
        values = [member.value for member in type_.enum_class]
        parts = ", ".join(_literal(item) for item in values)
        return (
            f"sa.Enum({parts}, name={_literal(type_.name)}, "
            f"native_enum=False, length={type_.length})"
        )
    template = _TYPE_MAP.get(name)
    if template is None:
        raise SystemExit(f"未支持的类型: {name}")
    if name == "String":
        return template.format(length=type_.length)
    if name == "Numeric":
        return template.format(precision=type_.precision, scale=type_.scale)
    if name == "DateTime":
        return template.format(timezone="True" if type_.timezone else "False")
    return template


def _default_expr(column) -> str | None:
    default = column.server_default
    if default is None:
        return None
    arg = getattr(default, "arg", default)
    if isinstance(arg, str):
        return f"server_default={_literal(arg)}"
    # 用 sa.func.now() 而不是 sa.text('now()')：SQLite 方言会把它编译成
    # CURRENT_TIMESTAMP，否则 SQLite 直接语法错误（near "("）。
    return "server_default=sa.func.now()"


def _column_lines(table, exclude: set[str]) -> list[str]:
    lines: list[str] = []
    for column in table.columns:
        if f"{table.name}.{column.name}" in exclude:
            continue
        parts = [_literal(column.name), _type_expr(column)]
        if not column.nullable:
            parts.append("nullable=False")
        default = _default_expr(column)
        if default:
            parts.append(default)
        lines.append("            sa.Column(" + ", ".join(parts) + "),")
    return lines


def _constraint_lines(table, exclude: set[str]) -> list[str]:
    excluded_columns = {
        name.split(".", 1)[1] for name in exclude if name.startswith(f"{table.name}.")
    }

    def uses_excluded(constraint) -> bool:
        return bool(excluded_columns & {c.name for c in constraint.columns})

    def check_mentions_excluded(constraint) -> bool:
        """文本型 CHECK 的 ``columns`` 可能尚未解析，改用 sqltext 词匹配。"""
        sql = str(constraint.sqltext)
        return any(
            re.search(rf"\b{re.escape(name)}\b", sql) for name in sorted(excluded_columns)
        )

    lines: list[str] = []
    primary = next(
        (c for c in table.constraints if isinstance(c, PrimaryKeyConstraint)), None
    )
    if primary is not None:
        cols = ", ".join(_literal(c.name) for c in primary.columns)
        lines.append(f"            sa.PrimaryKeyConstraint({cols}),")

    for constraint in table.constraints:
        if isinstance(constraint, UniqueConstraint) and not uses_excluded(constraint):
            cols = ", ".join(_literal(c.name) for c in constraint.columns)
            # 必须带 name：否则 Alembic 让数据库自动命名（PG 上形如
            # turns_session_id_ordinal_key），与模型里的 uq_* 不一致，
            # compare_metadata 会稳定产出 remove/add 成对差异。
            name = constraint.name or f"uq_{table.name}_" + "_".join(
                c.name for c in constraint.columns
            )
            lines.append(
                f"            sa.UniqueConstraint({cols}, name={_literal(name)}),"
            )

    for constraint in table.constraints:
        if (
            isinstance(constraint, CheckConstraint)
            and not uses_excluded(constraint)
            and not check_mentions_excluded(constraint)
        ):
            sql = str(constraint.sqltext)
            lines.append(
                f"            sa.CheckConstraint({_literal(sql)}, "
                f"name={_literal(constraint.name)}),"
            )

    for constraint in table.constraints:
        if not isinstance(constraint, ForeignKeyConstraint) or uses_excluded(constraint):
            continue
        local = ", ".join(_literal(c.name) for c in constraint.columns)
        targets = ", ".join(
            _literal(f"{element.column.table.name}.{element.column.name}")
            for element in constraint.elements
        )
        suffix = ""
        for ondelete in sorted(
            {element.ondelete for element in constraint.elements if element.ondelete}
        ):
            suffix += f", ondelete={_literal(ondelete)}"
        lines.append(f"            sa.ForeignKeyConstraint([{local}], [{targets}]{suffix}),")
    return lines


def _index_lines(table) -> list[str]:
    dialect = postgresql.dialect()
    lines: list[str] = []
    for index in table.indexes:
        cols = ", ".join(_literal(c.name) for c in index.columns)
        parts = [_literal(index.name), _literal(table.name), f"[{cols}]"]
        if index.unique:
            parts.append("unique=True")
        for key in ("postgresql", "sqlite"):
            clause = index.dialect_options.get(key, {}).get("where")
            if clause is None:
                continue
            # literal_binds：否则布尔/枚举字面量会渲染成 __[POSTCOMPILE_xxx] 占位符
            sql = str(
                clause.compile(dialect=dialect, compile_kwargs={"literal_binds": True})
            )
            parts.append(f"{key}_where=sa.text({_literal(sql)})")
        lines.append("op.create_index(" + ", ".join(parts) + ")")
    return lines


def build(exclude: set[str]) -> str:
    tables = list(Base.metadata.sorted_tables)
    out: list[str] = []
    out.append("")
    out.append("#: upgrade 建表顺序（外键依赖拓扑序）；downgrade 逆序删表。")
    out.append("_TABLES = [")
    for table in tables:
        out.append(f"    {_literal(table.name)},")
    out.append("]")
    out.append("")
    out.append("")
    out.append("def upgrade() -> None:")
    out.append('    """按外键依赖顺序建表，再统一建索引。"""')
    out.append("    for name in _TABLES:")
    out.append("        _create(name)")
    out.append("    _create_indexes()")
    out.append("")
    out.append("")
    out.append("def _create(name: str) -> None:")
    out.append('    """单张表的显式 DDL；不 import 应用模型（冻结快照）。"""')
    for position, table in enumerate(tables):
        keyword = "if" if position == 0 else "elif"
        out.append(f"    {keyword} name == {_literal(table.name)}:")
        out.append("        op.create_table(")
        out.append(f"            {_literal(table.name)},")
        out.extend(_column_lines(table, exclude))
        out.extend(_constraint_lines(table, exclude))
        out.append("        )")
    out.append("    else:")
    out.append('        raise ValueError(f"未知表: {name}")')
    out.append("")
    out.append("")
    out.append("def _create_indexes() -> None:")
    out.append('    """索引（含部分唯一索引）在表建完后统一创建。"""')
    emitted = False
    for table in tables:
        for line in _index_lines(table):
            out.append("    " + line)
            emitted = True
    if not emitted:
        out.append("    return")
    out.append("")
    out.append("")
    out.append("def downgrade() -> None:")
    out.append('    """逆序删表；与 upgrade 的顺序严格相反。"""')
    out.append("    for name in reversed(_TABLES):")
    out.append("        op.drop_table(name)")
    return HEADER + "\n".join(out) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="冻结 0001 初始迁移为显式 DDL")
    parser.add_argument("--write", action="store_true", help="写入 migrations/versions/0001_initial.py")
    parser.add_argument(
        "--exclude",
        action="append",
        default=[],
        help="建表时排除的 表.列（由后续迁移添加），可重复",
    )
    args = parser.parse_args()
    exclude = {item.strip() for item in args.exclude if item.strip()}
    text = build(exclude)
    if args.write:
        TARGET.write_text(text, encoding="utf-8")
        print(f"已写入 {TARGET}（{len(text.splitlines())} 行）")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
