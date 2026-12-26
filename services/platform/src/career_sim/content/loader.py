"""契约目录载入与校验入口。

按 contracts/README.md 的规则：
- ``schemas/*.schema.json`` 是内容入库校验源；
- ``enums.json`` 是枚举唯一来源；
- ``fixtures/*.json`` 是 golden 样例。

本模块提供：契约目录载入、发布包 schema + 业务不变量校验、digest 复算，
以及（可选）第三方 ``jsonschema`` 的权威交叉校验。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from career_sim.content.checks import check_pack_invariants
from career_sim.content.minischema import (
    SchemaRegistry,
    SchemaValidator,
    jsonschema_validate,
)
from career_sim.content.pack import PackError, ReleasePack, digest_of, load_pack
from career_sim.content_path import default_content_dir
from career_sim.contracts_path import default_contracts_dir

SCHEMA_DIR_NAME = "schemas"
FIXTURES_DIR_NAME = "fixtures"
RELEASE_PACK_SCHEMA = "release-pack.schema.json"
ENUMS_FILE = "enums.json"
DEFAULT_FIXTURE = "c01-release-pack.json"

#: 联调基线允许的文档化占位 digest 前缀（contracts/README.md 冻结规则第 4 条）。
PLACEHOLDER_DIGEST_PREFIX = "sha256:deadbeef"


@dataclass
class Contracts:
    """已载入的契约目录内容。"""

    root: Path
    schemas_dir: Path
    fixtures_dir: Path
    enums: dict[str, Any] = field(default_factory=dict)
    _registry: SchemaRegistry | None = None

    @property
    def registry(self) -> SchemaRegistry:
        if self._registry is None:
            self._registry = SchemaRegistry(self.schemas_dir)
        return self._registry

    def schema(self, name: str) -> dict[str, Any]:
        document, _dir = self.registry.load(name)
        return document

    def fixture(self, name: str) -> dict[str, Any]:
        path = self.fixtures_dir / name
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise PackError(f"无法读取 fixture: {path}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise PackError(f"fixture 不是合法 JSON: {path}: {exc}") from exc

    def list_schemas(self) -> tuple[str, ...]:
        return tuple(sorted(path.name for path in self.schemas_dir.glob("*.schema.json")))

    def list_fixtures(self) -> tuple[str, ...]:
        return tuple(sorted(path.name for path in self.fixtures_dir.glob("*.json")))


def load_contracts(root: Path | None = None) -> Contracts:
    root = Path(root) if root is not None else default_contracts_dir()
    if root is None:
        raise PackError(
            "找不到 contracts/ 目录；请设置 PLATFORM_CONTRACTS_DIR 或在仓库根运行"
        )
    root = root.resolve()
    schemas_dir = root / SCHEMA_DIR_NAME
    fixtures_dir = root / FIXTURES_DIR_NAME
    if not schemas_dir.is_dir():
        raise PackError(f"缺少 {schemas_dir}")
    enums_path = root / ENUMS_FILE
    enums: dict[str, Any] = {}
    if enums_path.is_file():
        enums = json.loads(enums_path.read_text(encoding="utf-8"))
    contracts = Contracts(root=root, schemas_dir=schemas_dir, fixtures_dir=fixtures_dir, enums=enums)
    # 触发一次 schema 载入，早失败早暴露
    contracts.schema(RELEASE_PACK_SCHEMA)
    return contracts


@dataclass
class ValidationReport:
    """校验结果：errors 阻断入库，warnings 仅提示。"""

    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    used_jsonschema: bool = False

    @property
    def ok(self) -> bool:
        return not self.errors

    def raise_if_invalid(self, label: str) -> None:
        if self.errors:
            joined = "\n  - ".join(self.errors)
            raise PackError(f"{label} 校验未通过:\n  - {joined}")


def validate_release_pack(
    pack: ReleasePack,
    contracts: Contracts,
    *,
    use_jsonschema: bool = True,
) -> ValidationReport:
    """Schema 校验 + 业务不变量 + digest 复算。"""
    report = ValidationReport()

    document = contracts.schema(RELEASE_PACK_SCHEMA)
    registry = contracts.registry
    validator = SchemaValidator(document, schema_dir=contracts.schemas_dir, registry=registry)
    schema_errors = validator.validate(pack.raw)
    report.errors.extend(f"schema: {item}" for item in schema_errors)

    if use_jsonschema:
        ran, js_errors = jsonschema_validate(
            pack.raw, document, schemas_dir=contracts.schemas_dir
        )
        if ran:
            report.used_jsonschema = True
            report.errors.extend(f"jsonschema: {item}" for item in js_errors)
        else:
            report.warnings.append("未安装 jsonschema，仅使用内置紧凑校验器")

    # 结构不合法时不再跑跨字段不变量与 digest 复算：那只会产出成串的 KeyError，
    # 掩盖真正的第一性原因（先修 schema，再看业务规则）。
    if not schema_errors:
        report.errors.extend(f"invariant: {item}" for item in check_pack_invariants(pack))

        computed = digest_of(pack)
        if computed != pack.digest:
            if pack.digest.startswith(PLACEHOLDER_DIGEST_PREFIX):
                report.warnings.append(
                    f"digest 为联调占位值（{pack.digest}），复算值 {computed}；"
                    "真实发布前必须用 contracts/tools/pack_digest.py 重算"
                )
            else:
                report.errors.append(f"digest 不匹配：声明 {pack.digest}，复算 {computed}")
    return report


def load_and_validate_pack(
    path: str | Path,
    contracts: Contracts,
    *,
    use_jsonschema: bool = True,
) -> tuple[ReleasePack, ValidationReport]:
    pack = load_pack(str(path), from_path=True)
    return pack, validate_release_pack(pack, contracts, use_jsonschema=use_jsonschema)


def validate_fixture(contracts: Contracts, name: str, schema_name: str) -> list[str]:
    """用指定 schema 校验一个 fixture，返回错误列表。"""
    instance = contracts.fixture(name)
    document = contracts.schema(schema_name)
    validator = SchemaValidator(document, schema_dir=contracts.schemas_dir, registry=contracts.registry)
    return validator.validate(instance)


def default_fixture_path(contracts: Contracts) -> Path:
    return contracts.fixtures_dir / DEFAULT_FIXTURE


def load_catalog_pack_paths(catalog_path: Path) -> list[Path]:
    """解析 content/catalog.json 并返回所有 status=='published' 的发布包路径。"""
    resolved = Path(catalog_path).expanduser().resolve()
    try:
        raw = json.loads(resolved.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PackError(f"无法读取 catalog.json: {resolved}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise PackError(f"catalog.json 不是合法 JSON: {resolved}: {exc}") from exc
    if not isinstance(raw, dict) or not isinstance(raw.get("packs"), list):
        raise PackError(f"catalog.json 必须包含 packs 数组: {resolved}")

    paths: list[Path] = []
    for index, entry in enumerate(raw["packs"]):
        if not isinstance(entry, dict):
            raise PackError(f"catalog.json packs[{index}] 必须是对象: {resolved}")
        status = str(entry.get("status", "published"))
        if status != "published":
            continue
        rel = entry.get("path")
        if not isinstance(rel, str) or not rel.strip():
            raise PackError(f"catalog.json packs[{index}].path 必须是非空字符串: {resolved}")
        candidate = (resolved.parent / rel).resolve()
        if not candidate.is_file():
            fallback = (resolved.parent.parent / rel).resolve()
            if fallback.is_file():
                candidate = fallback
            else:
                raise PackError(f"catalog 引用的发布包不存在: {candidate}")
        paths.append(candidate)

    if not paths:
        raise PackError(f"catalog 中没有已发布(status=published)的发布包: {resolved}")
    return paths


__all__ = [
    "Contracts",
    "DEFAULT_FIXTURE",
    "PLACEHOLDER_DIGEST_PREFIX",
    "RELEASE_PACK_SCHEMA",
    "ValidationReport",
    "default_content_dir",
    "default_fixture_path",
    "load_catalog_pack_paths",
    "load_contracts",
    "load_and_validate_pack",
    "validate_fixture",
    "validate_release_pack",
]
