#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""career-sim-v1 契约校验器（contracts/ 自检工具，仅依赖标准库）。

检查内容：
  A. 所有 JSON 文件可解析（语法）。
  B. contracts/enums.json 自身可通过其 Schema 校验。
  C. contracts/fixtures/*.json 通过 contracts/schemas/*.schema.json 校验
     （release pack 会递归校验内嵌的 scenario / rubric / prompt / scorerPolicy）。
  D. contracts/openapi/v1.json：
     - OpenAPI 3.1、servers 前缀 /api/v1；
     - 覆盖 tools/expected-endpoints.json（docs/domain-and-api.md §4）的全部端点，且无清单外端点；
     - 每个操作有 operationId、至少一个 2xx；4xx/5xx 一律引用统一错误体；
     - 文档内全部 $ref 可解析；组件枚举与 enums.json 完全一致。
  E. 跨 fixture 业务校验：发布包版本自洽、阶段图无死分支、≤8 轮上限、
     隐藏判据未进入公开字段与 actor 提示、量规权重/必需指标/可达提问、
     报告维度分与综合分可复算、证据短引在句段内唯一匹配、段边界连续。

用法：
    python contracts/tools/validate_contracts.py
退出码：0 全部通过；1 存在失败项。
"""

from __future__ import annotations

import json
import re
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # contracts/
SCHEMAS_DIR = ROOT / "schemas"
FIXTURES_DIR = ROOT / "fixtures"
TOOLS_DIR = ROOT / "tools"
OPENAPI_PATH = ROOT / "openapi" / "v1.json"
ENUMS_PATH = ROOT / "enums.json"

HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}

FIXTURE_SCHEMAS = {
    "c01-release-pack.json": "release-pack.schema.json",
    "judge-output-sample.json": "judge-output.schema.json",
    "report-receipt-sample.json": "report.schema.json",
    "error-receipt-sample.json": "error-receipt.schema.json",
    "session-detail-sample.json": "api-session.schema.json",
    "turn-detail-sample.json": "api-turn.schema.json",
}

# OpenAPI 组件枚举名 -> enums.json 的 $defs 名
ENUM_COMPONENTS = {
    "SessionState": "SessionState",
    "TurnState": "TurnState",
    "RoleMode": "RoleMode",
    "Quality": "Quality",
    "CriterionStatus": "CriterionStatus",
    "DimensionStatus": "DimensionStatus",
    "Modality": "Modality",
    "ConfirmSource": "ConfirmSource",
    "ConsentPurpose": "ConsentPurpose",
    "PrincipalKind": "PrincipalKind",
    "AllowedAction": "AllowedAction",
    "NotObservedReason": "NotObservedReason",
    "TurnFailureCode": "TurnFailureCode",
    "ErrorCode": "ErrorCode",
}

UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
DATETIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$")

ERRORS: list[str] = []
NOTES: list[str] = []
CHECK_COUNT = 0


def fail(message: str) -> None:
    ERRORS.append(message)


def note(message: str) -> None:
    NOTES.append(message)


# --------------------------------------------------------------------------- #
# JSON 载入
# --------------------------------------------------------------------------- #
def load_json(path: Path):
    global CHECK_COUNT
    CHECK_COUNT += 1
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        fail(f"[A] 无法读取 {path}: {exc}")
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        fail(f"[A] JSON 语法错误 {path}: 第 {exc.lineno} 行第 {exc.colno} 列: {exc.msg}")
        return None


# --------------------------------------------------------------------------- #
# JSON Schema 2020-12 子集校验器
# --------------------------------------------------------------------------- #
class Registry:
    """按文件缓存文档并解析 $ref（支持 #/指针 与 相对文件引用）。

    `_current` 始终指向「正在校验的 schema 所属文档」；$ref 分支会保存并在返回前恢复，
    因此兄弟关键字仍按本文档解析。
    """

    def __init__(self) -> None:
        self._docs: dict[Path, dict] = {}
        self._current: dict = {}

    def load(self, path: Path) -> dict:
        key = path.resolve()
        if key not in self._docs:
            doc = load_json(key)
            if doc is None:
                raise KeyError(f"无法载入 {key}")
            self._docs[key] = doc
        return self._docs[key]

    def resolve(self, ref: str, base_dir: Path):
        """返回 (schema, base_dir_of_target)。"""
        if ref.startswith("#"):
            return _pointer(self._current, ref[1:]), base_dir
        file_part, _, fragment = ref.partition("#")
        target_path = (base_dir / file_part).resolve()
        doc = self.load(target_path)
        self._current = doc
        return _pointer(doc, fragment), target_path.parent


def _pointer(doc, fragment: str):
    if not fragment or fragment == "/":
        return doc
    node = doc
    for raw in fragment.lstrip("/").split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, list):
            try:
                node = node[int(token)]
            except (ValueError, IndexError):
                raise KeyError(f"指针 /{fragment} 无法解析")
        elif isinstance(node, dict):
            if token not in node:
                raise KeyError(f"指针 /{fragment} 无法解析（缺少 {token}）")
            node = node[token]
        else:
            raise KeyError(f"指针 /{fragment} 无法解析")
    return node


def _type_ok(value, type_name: str) -> bool:
    if type_name == "object":
        return isinstance(value, dict)
    if type_name == "array":
        return isinstance(value, list)
    if type_name == "string":
        return isinstance(value, str)
    if type_name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if type_name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if type_name == "boolean":
        return isinstance(value, bool)
    if type_name == "null":
        return value is None
    return True


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def validate(instance, schema, base_dir: Path, registry: Registry, path: str, errors: list) -> None:
    """把 instance 当作文档校验；错误写入 errors（不抛出）。"""
    if schema is True or schema is None:
        return
    if schema is False:
        errors.append(f"{path}: 布尔 schema false 拒绝任何值")
        return
    if not isinstance(schema, dict):
        errors.append(f"{path}: schema 必须是对象或布尔值，得到 {type(schema).__name__}")
        return
    if not schema:
        return

    if "$ref" in schema:
        ref = schema["$ref"]
        saved_current = registry._current
        try:
            target, target_dir = registry.resolve(ref, base_dir)
        except KeyError as exc:
            errors.append(f"{path}: $ref 无法解析 {ref}: {exc}")
            return
        validate(instance, target, target_dir, registry, path, errors)
        registry._current = saved_current
        siblings = {k: v for k, v in schema.items() if k != "$ref"}
        if siblings:
            validate(instance, siblings, base_dir, registry, path, errors)
        return

    if "type" in schema:
        expected = schema["type"]
        names = [expected] if isinstance(expected, str) else list(expected)
        if not any(_type_ok(instance, name) for name in names):
            errors.append(f"{path}: 类型应为 {'/'.join(names)}，得到 {_kind(instance)}")
            return

    if "const" in schema and instance != schema["const"]:
        errors.append(f"{path}: 应等于 {schema['const']!r}，得到 {instance!r}")

    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: {instance!r} 不在枚举 {schema['enum']} 中")

    if _is_number(instance):
        for key in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum"):
            if key in schema and not _compare(instance, key, schema[key]):
                errors.append(f"{path}: {instance!r} 不满足 {key}={schema[key]!r}")
        if "multipleOf" in schema:
            divisor = schema["multipleOf"]
            if _is_number(divisor) and divisor > 0:
                quotient = instance / divisor
                if abs(quotient - round(quotient)) > 1e-9:
                    errors.append(f"{path}: {instance!r} 不是 {divisor} 的整数倍")

    if isinstance(instance, str):
        if "minLength" in schema and len(instance) < schema["minLength"]:
            errors.append(f"{path}: 长度 {len(instance)} 小于 minLength={schema['minLength']}")
        if "maxLength" in schema and len(instance) > schema["maxLength"]:
            errors.append(f"{path}: 长度 {len(instance)} 大于 maxLength={schema['maxLength']}")
        if "pattern" in schema:
            try:
                matched = re.search(schema["pattern"], instance)
            except re.error as exc:
                errors.append(f"{path}: pattern 无效 {schema['pattern']!r}: {exc}")
                matched = None
            if matched is None:
                errors.append(f"{path}: {instance!r} 不匹配 pattern {schema['pattern']!r}")
        if "format" in schema:
            fmt = schema["format"]
            if fmt == "uuid" and not UUID_RE.match(instance):
                errors.append(f"{path}: {instance!r} 不是 UUID")
            elif fmt == "date-time" and not DATETIME_RE.match(instance):
                errors.append(f"{path}: {instance!r} 不是 RFC 3339 date-time")

    if isinstance(instance, list):
        if "minItems" in schema and len(instance) < schema["minItems"]:
            errors.append(f"{path}: 元素 {len(instance)} 个，少于 minItems={schema['minItems']}")
        if "maxItems" in schema and len(instance) > schema["maxItems"]:
            errors.append(f"{path}: 元素 {len(instance)} 个，多于 maxItems={schema['maxItems']}")
        if schema.get("uniqueItems"):
            seen = []
            for item in instance:
                if item in seen:
                    errors.append(f"{path}: 数组元素必须唯一，{item!r} 重复")
                    break
                seen.append(item)
        if "prefixItems" in schema:
            for index, sub in enumerate(schema["prefixItems"]):
                if index < len(instance):
                    validate(instance[index], sub, base_dir, registry, f"{path}/{index}", errors)
        if "items" in schema:
            start = len(schema.get("prefixItems", []))
            for index in range(start, len(instance)):
                validate(instance[index], schema["items"], base_dir, registry, f"{path}/{index}", errors)
        if "contains" in schema:
            probe: list = []
            for index, item in enumerate(instance):
                validate(item, schema["contains"], base_dir, registry, f"{path}/{index}", probe)
            if len(probe) == len(instance) and instance:
                errors.append(f"{path}: 没有元素满足 contains")

    if isinstance(instance, dict):
        for key in schema.get("required", []):
            if key not in instance:
                errors.append(f"{path}: 缺少必需属性 {key!r}")
        properties = schema.get("properties", {})
        pattern_properties = schema.get("patternProperties", {})
        additional = schema.get("additionalProperties", True)
        for key, value in instance.items():
            handled = False
            if key in properties:
                validate(value, properties[key], base_dir, registry, f"{path}/{key}", errors)
                handled = True
            for pattern, sub in pattern_properties.items():
                if re.search(pattern, key):
                    validate(value, sub, base_dir, registry, f"{path}/{key}", errors)
                    handled = True
            if not handled:
                if additional is False:
                    errors.append(f"{path}: 不允许的属性 {key!r}")
                elif additional is not True:
                    validate(value, additional, base_dir, registry, f"{path}/{key}", errors)
        if "minProperties" in schema and len(instance) < schema["minProperties"]:
            errors.append(f"{path}: 属性 {len(instance)} 个，少于 minProperties={schema['minProperties']}")
        if "maxProperties" in schema and len(instance) > schema["maxProperties"]:
            errors.append(f"{path}: 属性 {len(instance)} 个，多于 maxProperties={schema['maxProperties']}")
        if "propertyNames" in schema:
            for key in instance:
                probe_err: list = []
                validate(key, schema["propertyNames"], base_dir, registry, f"{path}/{key}", probe_err)
                if probe_err:
                    errors.append(f"{path}: 属性名 {key!r} 不满足 propertyNames")
        for key, sub in schema.get("dependentRequired", {}).items():
            if key in instance:
                for need in sub:
                    if need not in instance:
                        errors.append(f"{path}: 属性 {key!r} 存在时必须同时提供 {need!r}")
        for key, sub in schema.get("dependentSchemas", {}).items():
            if key in instance:
                validate(instance, sub, base_dir, registry, path, errors)

    for index, sub in enumerate(schema.get("allOf", [])):
        validate(instance, sub, base_dir, registry, f"{path}(allOf/{index})", errors)

    if "anyOf" in schema:
        probes = []
        for index, sub in enumerate(schema["anyOf"]):
            probe: list = []
            validate(instance, sub, base_dir, registry, f"{path}(anyOf/{index})", probe)
            probes.append(probe)
        if all(probes):
            errors.append(f"{path}: 不满足 anyOf 中任一分支")

    if "oneOf" in schema:
        matched = 0
        for index, sub in enumerate(schema["oneOf"]):
            probe: list = []
            validate(instance, sub, base_dir, registry, f"{path}(oneOf/{index})", probe)
            if not probe:
                matched += 1
        if matched != 1:
            errors.append(f"{path}: oneOf 匹配了 {matched} 个分支（应为 1）")

    if "not" in schema:
        probe: list = []
        validate(instance, schema["not"], base_dir, registry, f"{path}(not)", probe)
        if not probe:
            errors.append(f"{path}: 命用了 not 分支")

    if "if" in schema:
        probe: list = []
        validate(instance, schema["if"], base_dir, registry, f"{path}(if)", probe)
        branch = "then" if not probe else "else"
        if branch in schema:
            validate(instance, schema[branch], base_dir, registry, path, errors)


def _kind(value) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


def _compare(value, keyword: str, bound) -> bool:
    if keyword == "minimum":
        return value >= bound
    if keyword == "maximum":
        return value <= bound
    if keyword == "exclusiveMinimum":
        return value > bound
    if keyword == "exclusiveMaximum":
        return value < bound
    return True


# --------------------------------------------------------------------------- #
# 辅助
# --------------------------------------------------------------------------- #
def round1(value: float) -> float:
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def normalize_path(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "{}", path)


def collect_refs(node, found: set) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref" and isinstance(value, str):
                found.add(value)
            else:
                collect_refs(value, found)
    elif isinstance(node, list):
        for item in node:
            collect_refs(item, found)


# --------------------------------------------------------------------------- #
# B/C：Schema 与 fixtures
# --------------------------------------------------------------------------- #
VERSION_MARKERS = ("schemaVersion",)
# 枚举基线版本。追加枚举值必须升 minor（冻结规则第 1 条），并同步 OpenAPI info.version。
ENUMS_BASELINE_VERSION = "1.1.0"


def check_enums_document(enums_doc: dict) -> None:
    """结构性校验：required/properties/$defs 三者对齐，且每组枚举非空且唯一。

    规则取舍（详见 contracts/tools/README.md「冻结规则」第 6 条）：
    enums.json 的根对象是一份 JSON Schema，`required` 里除枚举组外还登记了
    `schemaVersion` 这一版本标记——它以 properties.<name>.const 的形式内联定义，
    不指向 $defs，也不是枚举组。因此校验器对版本标记只校验其 const 值，
    对其余条目才要求「required → properties → $defs → 非空且去重」的链路。
    """
    required = enums_doc.get("required") or []
    properties = enums_doc.get("properties") or {}
    defs = enums_doc.get("$defs") or {}
    for name in required:
        if name not in properties:
            fail(f"[B] enums.json: required 中的 {name} 没有对应 properties 条目")
            continue
        entry = properties[name] or {}
        if name in VERSION_MARKERS:
            if entry.get("const") != ENUMS_BASELINE_VERSION:
                fail(
                    f"[B] enums.json: {name} 的 const 应为 {ENUMS_BASELINE_VERSION}，"
                    f"得到 {entry.get('const')!r}（追加枚举值需升 minor，并同步本常量与 OpenAPI info.version）"
                )
            continue
        ref = entry.get("$ref", "")
        def_name = ref.rsplit("/", 1)[-1] if ref.startswith("#/$defs/") else None
        if def_name is None or def_name not in defs:
            fail(f"[B] enums.json: {name} 未通过 $ref 指向 $defs")
            continue
        values = (defs[def_name] or {}).get("enum")
        if not isinstance(values, list) or not values:
            fail(f"[B] enums.json: $defs/{def_name} 缺少非空 enum")
            continue
        if len(set(values)) != len(values):
            fail(f"[B] enums.json: $defs/{def_name} 的枚举值有重复")
    if enums_doc.get("additionalProperties") is not False:
        fail("[B] enums.json: 根对象应禁止额外属性，保证枚举基线不被静默扩充")
    enum_groups = [name for name in required if name not in VERSION_MARKERS]
    note(f"[B] enums.json 结构校验通过（{len(enum_groups)} 组枚举 + {len(VERSION_MARKERS)} 个版本标记）")


def check_fixtures() -> dict:
    """返回 {fixture 名: 文档}。"""
    documents = {}
    for name, schema_name in FIXTURE_SCHEMAS.items():
        path = FIXTURES_DIR / name
        doc = load_json(path)
        if doc is None:
            continue
        documents[name] = doc
        schema_path = SCHEMAS_DIR / schema_name
        registry = Registry()
        registry._current = registry.load(schema_path)
        errors: list = []
        validate(doc, registry._current, SCHEMAS_DIR, registry, f"fixtures/{name}", errors)
        if errors:
            for item in errors:
                fail(f"[C] fixtures/{name} 未通过 {schema_name}: {item}")
        else:
            note(f"[C] fixtures/{name} 通过 {schema_name}")
    return documents


# --------------------------------------------------------------------------- #
# D：OpenAPI
# --------------------------------------------------------------------------- #
def check_openapi() -> None:
    doc = load_json(OPENAPI_PATH)
    if doc is None:
        return
    if not str(doc.get("openapi", "")).startswith("3.1"):
        fail(f"[D] openapi 版本应为 3.1.x，得到 {doc.get('openapi')!r}")
    servers = doc.get("servers") or []
    if not servers or servers[0].get("url") != "/api/v1":
        fail(f"[D] servers[0].url 应为 '/api/v1'，得到 {servers[:1]}")
    else:
        note("[D] OpenAPI 3.1，servers 前缀 /api/v1")

    expected_doc = load_json(TOOLS_DIR / "expected-endpoints.json")
    if expected_doc is None:
        return
    expected = expected_doc["endpoints"]
    paths = doc.get("paths") or {}

    actual = {}
    for path_key, item in paths.items():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if method.lower() in HTTP_METHODS and isinstance(operation, dict):
                actual[(method.upper(), normalize_path(path_key))] = (path_key, operation)

    expected_keys = {(ep["method"].upper(), normalize_path(ep["path"])) for ep in expected}

    for ep in expected:
        key = (ep["method"].upper(), normalize_path(ep["path"]))
        if key not in actual:
            fail(f"[D] 缺少端点 {ep['method']} {ep['path']}（{ep['purpose']}）")
            continue
        path_key, operation = actual[key]
        status = str(ep["successStatus"])
        responses = operation.get("responses") or {}
        if status not in responses:
            fail(f"[D] {ep['method']} {path_key} 缺少成功状态 {status}")
        if not operation.get("operationId"):
            fail(f"[D] {ep['method']} {path_key} 缺少 operationId")
        if not operation.get("tags"):
            fail(f"[D] {ep['method']} {path_key} 缺少 tags")

    for key in sorted(actual):
        if key not in expected_keys:
            fail(f"[D] 端点清单外多出 {key[0]} {key[1]}")

    def error_body_ref(response) -> str | None:
        """沿 $ref 链找到响应体，返回其 application/json schema 的 $ref。"""
        seen = 0
        while isinstance(response, dict) and "$ref" in response and seen < 8:
            try:
                response = _pointer(doc, response["$ref"][1:])
            except KeyError:
                return None
            seen += 1
        if not isinstance(response, dict):
            return None
        content = response.get("content") or {}
        media = content.get("application/json") or {}
        schema = media.get("schema") or {}
        return schema.get("$ref")

    for (method, _), (path_key, operation) in sorted(actual.items()):
        responses = operation.get("responses") or {}
        if not any(code.startswith("2") for code in responses):
            fail(f"[D] {method} {path_key} 没有 2xx 响应")
        for code, response in responses.items():
            if not code.startswith(("4", "5")):
                continue
            if not isinstance(response, dict):
                continue
            target = error_body_ref(response)
            if target is None:
                fail(f"[D] {method} {path_key} 的 {code} 响应未声明 application/json 错误体")
            elif target != "#/components/schemas/ErrorEnvelope":
                fail(f"[D] {method} {path_key} 的 {code} 响应应引用 ErrorEnvelope，得到 {target}")

    refs: set = set()
    collect_refs(doc, refs)
    registry = Registry()
    registry._current = doc
    for ref in sorted(refs):
        if ref.startswith("#"):
            try:
                _pointer(doc, ref[1:])
            except KeyError as exc:
                fail(f"[D] OpenAPI $ref 无法解析 {ref}: {exc}")
        else:
            try:
                registry.resolve(ref, OPENAPI_PATH.parent)
            except KeyError as exc:
                fail(f"[D] OpenAPI 外部 $ref 无法解析 {ref}: {exc}")
    note(f"[D] OpenAPI $ref 全部可解析（{len(refs)} 个）")

    enums_doc = registry.load(ENUMS_PATH)
    schemas = (doc.get("components") or {}).get("schemas") or {}
    enums_version = ((enums_doc.get("properties") or {}).get("schemaVersion") or {}).get("const")
    if (doc.get("info") or {}).get("version") != enums_version:
        fail(
            f"[D] OpenAPI info.version 应与 enums.json 的 schemaVersion 一致"
            f"（{enums_version}），得到 {(doc.get('info') or {}).get('version')!r}"
        )
    for component, def_name in ENUM_COMPONENTS.items():
        if component not in schemas:
            fail(f"[D] components.schemas 缺少枚举组件 {component}")
            continue
        values = schemas[component].get("enum")
        expected_values = (enums_doc.get("$defs") or {}).get(def_name, {}).get("enum")
        if values != expected_values:
            fail(f"[D] 枚举不一致 {component} != enums.json#{def_name}")
    note("[D] OpenAPI 组件枚举与 enums.json 一致")


# --------------------------------------------------------------------------- #
# F：OpenAPI 组件与 schemas/ 的口径对齐（防漂移）
# --------------------------------------------------------------------------- #
# 同一份回执在 HTTP 层（OpenAPI components）与内容层（schemas/*.schema.json）各有一份定义。
# 这里逐组件做「$ref 内联后」的语义比对：只认约束，不认 $ref 间接层、标题、示例等注解，
# 因此「OpenAPI 内联、Schema 走 $ref」不误报；真正收紧/放宽口径才会报错。
DRIFT_PAIRS = [
    ("CriterionReceipt", "evidence-receipt.schema.json", None),
    ("EvidenceRef", "evidence-receipt.schema.json", "/$defs/EvidenceRef"),
    ("DimensionResult", "report.schema.json", "/$defs/DimensionResult"),
    ("Coverage", "report.schema.json", "/$defs/Coverage"),
    ("ComparisonKey", "report.schema.json", "/$defs/ComparisonKey"),
    ("GeneratedBy", "report.schema.json", "/$defs/GeneratedBy"),
    ("ErrorEnvelope", "common.schema.json", "/$defs/ErrorEnvelope"),
    ("SessionDetail", "api-session.schema.json", None),
    ("TurnDetail", "api-turn.schema.json", None),
    ("TurnSummary", "api-turn.schema.json", "/$defs/TurnSummary"),
    ("Utterance", "api-turn.schema.json", "/$defs/Utterance"),
    ("Report", "report.schema.json", None),
    ("ResearchReceipt", "research-receipt.schema.json", None),
]

_ANNOTATION_KEYS = {
    "title",
    "description",
    "example",
    "examples",
    "$id",
    "$schema",
    "$comment",
    "default",
    "deprecated",
}
_UUID_PATTERN = "^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"


def _inline_refs(schema, current_file, base_dir: Path, openapi_doc: dict, registry: "Registry", stack=()):
    """把 $ref 替换为被引用本体（带环保护），便于比较约束本身。

    current_file：当前 schema 所在文件（相对 SCHEMAS_DIR）；OpenAPI 组件传 None。
    """
    if not isinstance(schema, dict):
        return schema
    ref = schema.get("$ref")
    if isinstance(ref, str):
        if ref in stack:
            return {"$recursive": ref}
        try:
            if ref.startswith("#/components/schemas/"):
                target = _pointer(openapi_doc, ref[1:])
                resolved = _inline_refs(target, None, base_dir, openapi_doc, registry, stack + (ref,))
            elif ref.startswith("#/"):
                if current_file is None:
                    return {"$unresolved": ref}
                doc = registry.load((base_dir / current_file).resolve())
                target = _pointer(doc, ref[1:])
                resolved = _inline_refs(target, current_file, base_dir, openapi_doc, registry, stack + (ref,))
            else:
                file_part, _, fragment = ref.partition("#")
                doc = registry.load((base_dir / file_part).resolve())
                target = _pointer(doc, fragment) if fragment else doc
                resolved = _inline_refs(
                    target, file_part, base_dir, openapi_doc, registry, stack + (ref,)
                )
        except (KeyError, OSError):
            return {"$unresolved": ref}
        siblings = {k: v for k, v in schema.items() if k != "$ref"}
        if not siblings:
            return resolved
        merged = dict(resolved) if isinstance(resolved, dict) else {}
        for key, value in siblings.items():
            merged[key] = _inline_refs(value, current_file, base_dir, openapi_doc, registry, stack)
        return merged
    return {
        key: _inline_refs(value, current_file, base_dir, openapi_doc, registry, stack)
        for key, value in schema.items()
    }


def _canonical_schema(schema):
    """去掉注解与 $defs 容器；把 format:uuid 归一成 UUID pattern。"""
    if not isinstance(schema, dict):
        return schema
    out = {}
    for key, value in schema.items():
        if key in _ANNOTATION_KEYS or key == "$defs":
            continue
        if key == "format" and value == "uuid":
            out["pattern"] = _UUID_PATTERN
            continue
        out[key] = _canonical_schema(value)
    return out


def _compare_drift(name: str, openapi_schema, schema_schema) -> list:
    problems = []
    left = _canonical_schema(openapi_schema)
    right = _canonical_schema(schema_schema)
    if not isinstance(left, dict) or not isinstance(right, dict):
        return [f"{name}: 两侧不是对象 Schema"]
    required_left = set(left.get("required") or [])
    required_right = set(right.get("required") or [])
    if required_left != required_right:
        problems.append(
            f"{name}: required 不一致（OpenAPI 多 {sorted(required_left - required_right)}，"
            f"少 {sorted(required_right - required_left)}）"
        )
    props_left = left.get("properties") or {}
    props_right = right.get("properties") or {}
    if set(props_left) - set(props_right):
        problems.append(f"{name}: properties 仅 OpenAPI 有 {sorted(set(props_left) - set(props_right))}")
    if set(props_right) - set(props_left):
        problems.append(f"{name}: properties 仅 Schema 有 {sorted(set(props_right) - set(props_left))}")
    for key in sorted(set(props_left) & set(props_right)):
        if _canonical_schema(props_left[key]) != _canonical_schema(props_right[key]):
            problems.append(
                f"{name}.{key}: 定义不同\n"
                f"      OpenAPI: {json.dumps(_canonical_schema(props_left[key]), ensure_ascii=False, sort_keys=True)}\n"
                f"      Schema : {json.dumps(_canonical_schema(props_right[key]), ensure_ascii=False, sort_keys=True)}"
            )
    if left.get("additionalProperties") != right.get("additionalProperties"):
        problems.append(
            f"{name}: additionalProperties 不同（OpenAPI={left.get('additionalProperties')!r}，"
            f"Schema={right.get('additionalProperties')!r}）"
        )
    for key in ("type", "const", "enum", "pattern", "minLength", "maxLength", "minimum", "maximum", "minItems", "maxItems"):
        if left.get(key) != right.get(key):
            problems.append(f"{name}: {key} 不同（OpenAPI={left.get(key)!r}，Schema={right.get(key)!r}）")
    if (left.get("allOf") or []) != (right.get("allOf") or []):
        problems.append(f"{name}: allOf 条件约束不同（OpenAPI 与 Schema 的条件 required/not 不一致）")
    return problems


def check_openapi_schema_drift() -> None:
    """[F] OpenAPI 组件与 schemas/ 的口径对齐 + OpenAPI 示例回执自校验。"""
    doc = load_json(OPENAPI_PATH)
    if doc is None:
        return
    registry = Registry()
    registry._current = doc
    schemas = (doc.get("components") or {}).get("schemas") or {}
    drift_count = 0

    for component, schema_file, pointer in DRIFT_PAIRS:
        if component not in schemas:
            fail(f"[F] components.schemas 缺少 {component}（DRIFT_PAIRS 要求对齐）")
            drift_count += 1
            continue
        try:
            schema_doc = registry.load((SCHEMAS_DIR / schema_file).resolve())
            target = _pointer(schema_doc, pointer) if pointer else schema_doc
        except (KeyError, OSError) as exc:
            fail(f"[F] 无法载入 {schema_file}{pointer or ''}: {exc}")
            drift_count += 1
            continue
        left = _inline_refs(schemas[component], None, SCHEMAS_DIR, doc, registry)
        right = _inline_refs(target, schema_file, SCHEMAS_DIR, doc, registry)
        problems = _compare_drift(f"{component} <-> {schema_file}{pointer or ''}", left, right)
        if problems:
            drift_count += 1
            for item in problems:
                fail(f"[F] 口径漂移 {item}")
    if not drift_count:
        note(f"[F] OpenAPI 组件与 schemas/ 口径一致（{len(DRIFT_PAIRS)} 组，$ref 内联后逐字段比对）")

    # OpenAPI 示例回执自校验：examples.*.value 必须过其所声明的 Schema
    example_count = 0
    example_failures = 0
    for path_key, item in (doc.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        for method, operation in item.items():
            if method.lower() not in HTTP_METHODS or not isinstance(operation, dict):
                continue
            for code, response in (operation.get("responses") or {}).items():
                if not isinstance(response, dict):
                    continue
                seen = 0
                while "$ref" in response and seen < 5:
                    try:
                        response = _pointer(doc, response["$ref"][1:])
                    except KeyError:
                        break
                    seen += 1
                content = (response or {}).get("content") or {}
                for media_type, media in content.items():
                    if not isinstance(media, dict):
                        continue
                    schema = media.get("schema")
                    examples = media.get("examples") or {}
                    for example_name, example in examples.items():
                        if isinstance(example, dict) and "$ref" in example:
                            try:
                                example = _pointer(doc, example["$ref"][1:])
                            except KeyError as exc:
                                example_failures += 1
                                fail(f"[F] OpenAPI 示例引用不可解析 {example_name}: {exc}")
                                continue
                        if not isinstance(example, dict) or "value" not in example:
                            continue
                        example_count += 1
                        errors: list = []
                        try:
                            validate(example["value"], schema, OPENAPI_PATH.parent, registry, f"{path_key}/{method}/{code}/{example_name}", errors)
                        except Exception as exc:  # 示例不得让校验器崩溃
                            errors.append(f"校验异常 {type(exc).__name__}: {exc}")
                        if errors:
                            example_failures += 1
                            for item in errors[:3]:
                                fail(f"[F] OpenAPI 示例不合规 {method} {path_key} {code}/{example_name}: {item}")
    if example_count and not example_failures:
        note(f"[F] OpenAPI 示例回执全部合规（{example_count} 个示例通过其 Schema）")


# --------------------------------------------------------------------------- #
# E：跨 fixture 业务校验
# --------------------------------------------------------------------------- #
def check_release_pack(pack: dict, errors: list) -> set:
    content = pack.get("content") or {}
    role = content.get("role") or {}
    scenario = content.get("scenario") or {}
    rubric = content.get("rubric") or {}
    prompt = content.get("prompt") or {}
    policy = content.get("scorerPolicy") or {}

    if pack.get("stableKey") != pack.get("scenarioStableKey"):
        errors.append("release pack: stableKey 与 scenarioStableKey 不一致")
    if scenario.get("stableKey") != pack.get("scenarioStableKey"):
        errors.append("release pack: content.scenario.stableKey 与包 stableKey 不一致")
    if scenario.get("roleStableKey") != role.get("stableKey") or scenario.get("roleVersion") != role.get("version"):
        errors.append("release pack: scenario 与 role 卡的 (stableKey, version) 不一致")
    for field, value in (
        ("roleVersion", role.get("version")),
        ("scenarioVersion", scenario.get("version")),
        ("rubricVersion", rubric.get("version")),
        ("promptVersion", prompt.get("version")),
        ("scorerPolicyVersion", policy.get("policyVersion")),
    ):
        if pack.get(field) != value:
            errors.append(f"release pack: {field}={pack.get(field)!r} 与 content 中 {value!r} 不一致")
    if pack.get("scenarioStableKey") not in (rubric.get("appliesToScenarioStableKeys") or []):
        errors.append("release pack: 量规未声明适用于该任务")

    profile = pack.get("providerProfile") or {}
    if profile.get("actor", {}).get("modelId") == profile.get("judge", {}).get("modelId"):
        errors.append("release pack: ADR-05 要求 actor 与 judge 使用不同模型标识")
    if profile.get("status") == "simulated":
        note("[E] providerProfile.status=simulated：PoC 基线，不得用于结题研究主分数")

    refs = {
        (item.get("kind"), item.get("stableKey"), str(item.get("version")))
        for item in pack.get("contentRefs") or []
    }
    want = {
        ("role", role.get("stableKey"), str(role.get("version"))),
        ("scenario", scenario.get("stableKey"), str(scenario.get("version"))),
        ("rubric", rubric.get("stableKey"), str(rubric.get("version"))),
        ("prompt", prompt.get("promptId"), str(prompt.get("version"))),
        ("scorerPolicy", "c01-scorer-policy", str(policy.get("policyVersion"))),
    }
    if refs != want:
        errors.append(f"release pack: contentRefs 与 content 不一致（缺 {sorted(want - refs)}，多 {sorted(refs - want)}）")

    phases = scenario.get("phases") or []
    codes = [phase.get("code") for phase in phases]
    if len(set(codes)) != len(codes):
        errors.append("scenario: 阶段 code 重复")
    if [phase.get("order") for phase in phases] != list(range(1, len(phases) + 1)):
        errors.append("scenario: 阶段 order 必须从 1 连续递增")
    by_code = {phase.get("code"): phase for phase in phases}

    for phase in phases:
        advance = phase.get("advance") or {}
        is_terminal = bool(phase.get("terminal"))
        if is_terminal != (advance.get("type") == "end"):
            errors.append(f"scenario: 阶段 {phase.get('code')} 的 terminal 与 advance.type 不一致")
        if is_terminal:
            if "to" in advance:
                errors.append(f"scenario: 终态阶段 {phase.get('code')} 不应有 advance.to")
        else:
            target = advance.get("to")
            if target not in by_code:
                errors.append(f"scenario: 阶段 {phase.get('code')} 的 advance.to 指向不存在的阶段")
            elif by_code[target].get("order", 0) <= phase.get("order", 0):
                errors.append(f"scenario: 阶段 {phase.get('code')} 不能回退到 {target}")
            if advance.get("fallbackAfterTurns", 0) < phase.get("minTurns", 0):
                errors.append(f"scenario: 阶段 {phase.get('code')} 的 fallbackAfterTurns 小于 minTurns，可能死分支")
        if phase.get("maxTurns", 0) < phase.get("minTurns", 0):
            errors.append(f"scenario: 阶段 {phase.get('code')} 的 maxTurns 小于 minTurns")
        for probe in phase.get("probes") or []:
            for code in probe.get("expects") or []:
                if code not in (scenario.get("criterionCandidates") or []):
                    errors.append(
                        f"scenario: 追问 {probe.get('probeKey')} 的 expects {code} 不在 criterionCandidates 中"
                    )

    fallback_phases = {item.get("phaseCode") for item in scenario.get("fallbackProbes") or []}
    if fallback_phases != set(codes):
        missing = sorted(str(code) for code in set(codes) - fallback_phases)
        errors.append(f"scenario: 故障固定追问未覆盖全部阶段（缺 {missing}）")

    end_rules = scenario.get("endRules") or {}
    if end_rules.get("maxCompletedTurns", 0) > 8:
        errors.append("scenario: maxCompletedTurns 超过 8 轮上限")
    terminal = by_code.get(end_rules.get("terminalPhase"))
    if terminal is None or not terminal.get("terminal"):
        errors.append("scenario: endRules.terminalPhase 不是终态阶段")
    if sum(phase.get("minTurns", 0) for phase in phases) > end_rules.get("maxCompletedTurns", 0):
        errors.append("scenario: 各阶段 minTurns 之和超过 maxCompletedTurns")
    if end_rules.get("autoSubmitOnTimeout") is not False:
        errors.append("scenario: 计时到期不得自动提交")
    early = end_rules.get("earlySubmitFromPhase")
    if early is not None and early not in by_code:
        errors.append("scenario: endRules.earlySubmitFromPhase 不是已知阶段")

    facts = {item.get("factId") for item in scenario.get("disclosureRules") or []}
    missing_facts = set(role.get("disclosableFactIds") or []) - facts
    if missing_facts:
        errors.append(f"scenario: 角色卡声明了未登记披露规则的事实 {sorted(missing_facts)}")
    for rule in scenario.get("disclosureRules") or []:
        if rule.get("channel") == "prewritten" and not rule.get("prewrittenText"):
            errors.append(f"scenario: 事实 {rule.get('factId')} 使用 prewritten 渠道但缺少预审表达")
        if rule.get("visibleFromPhase") not in by_code:
            errors.append(f"scenario: 披露规则 {rule.get('factId')} 的 visibleFromPhase 不是已知阶段")

    probe_keys = [probe.get("probeKey") for phase in phases for probe in phase.get("probes") or []]
    probe_keys += [item.get("probeKey") for item in scenario.get("fallbackProbes") or []]
    if len(set(probe_keys)) != len(probe_keys):
        errors.append("scenario: probeKey 在阶段追问与故障固定追问中重复")

    public_blob = json.dumps(
        {key: value for key, value in scenario.items() if key != "hiddenReferences"},
        ensure_ascii=False,
    )
    actor_blob = json.dumps((prompt.get("actor") or {}), ensure_ascii=False)
    for hidden in scenario.get("hiddenReferences") or []:
        summary = hidden.get("summary") or ""
        if summary and summary in public_blob:
            errors.append(f"scenario: 隐藏判据 {hidden.get('refId')} 出现在公开字段中")
        if summary and summary in actor_blob:
            errors.append(f"scenario: 隐藏判据 {hidden.get('refId')} 出现在 actor 提示中")
        if hidden.get("usedBy") != ["judge"] or hidden.get("neverDisclose") is not True:
            errors.append(f"scenario: 隐藏判据 {hidden.get('refId')} 的 usedBy/neverDisclose 不符合约束")
    note("[E] 发布包自洽：版本引用、阶段图、≤8 轮、披露规则、隐藏判据隔离均通过")

    return check_rubric(rubric, scenario, probe_keys, errors)


def check_rubric(rubric: dict, scenario: dict, probe_keys: list, errors: list) -> set:
    dimensions = rubric.get("dimensions") or []
    codes = [dim.get("code") for dim in dimensions]
    if len(set(codes)) != len(codes):
        errors.append("rubric: 维度 code 重复")
    total_weight = sum(dim.get("weight", 0) for dim in dimensions)
    if abs(total_weight - 1.0) > 1e-6:
        errors.append(f"rubric: 维度权重之和为 {total_weight}，应为 1.0")

    known_probes = set(probe_keys)
    candidates = set(scenario.get("criterionCandidates") or [])
    bound: set = set()

    for dim in dimensions:
        behaviors = dim.get("behaviors") or []
        behavior_codes = [behavior.get("code") for behavior in behaviors]
        if len(set(behavior_codes)) != len(behavior_codes):
            errors.append(f"rubric: 维度 {dim.get('code')} 内行为 code 重复")
        for behavior in behaviors:
            code = behavior.get("code") or ""
            if not code.startswith(f"{dim.get('code')}."):
                errors.append(f"rubric: 行为 {code} 不属于维度 {dim.get('code')}")
            if behavior.get("bound"):
                bound.add(code)
            for key in behavior.get("probeKeys") or []:
                if key not in known_probes:
                    errors.append(f"rubric: 行为 {code} 引用了不存在的追问键 {key}")
            if behavior.get("required") and not behavior.get("bound"):
                errors.append(f"rubric: 必需指标 {code} 未绑定本任务")
            if behavior.get("required") and not (behavior.get("probeKeys") or []):
                errors.append(f"rubric: 必需指标 {code} 没有可达提问机会")
        required = dim.get("requiredMetrics") or []
        if set(required) - set(behavior_codes):
            errors.append(f"rubric: 维度 {dim.get('code')} 的必需指标不在 behaviors 中")
        for code in required:
            behavior = next((b for b in behaviors if b.get("code") == code), None)
            if behavior is not None and (not behavior.get("bound") or not behavior.get("required")):
                errors.append(f"rubric: 必需指标 {code} 必须同时 bound=true 且 required=true")
        coverage = dim.get("minCoverage") or {}
        if coverage.get("minObservedBehaviors", 0) > len(behaviors):
            errors.append(f"rubric: 维度 {dim.get('code')} 的最低覆盖大于行为数")

    unknown_candidates = candidates - bound
    if unknown_candidates:
        errors.append(f"rubric: 任务候选指标未绑定到量规行为: {sorted(unknown_candidates)}")
    note(f"[E] 量规自洽：{len(dimensions)} 维 / {len(bound)} 条绑定行为，权重和 1.0，必需指标均可达")
    return bound


def check_scoring(
    report: dict, judge: dict, session: dict, pack: dict, bound: set, errors: list
) -> None:
    content = pack.get("content") or {}
    rubric = content.get("rubric") or {}
    scenario = content.get("scenario") or {}
    profile = pack.get("providerProfile") or {}

    if report.get("releaseId") != pack.get("releaseId"):
        errors.append("report: releaseId 与发布包不一致")
    if report.get("sessionId") != session.get("sessionId"):
        errors.append("report: sessionId 与会话 fixture 不一致")
    if report.get("scenarioStableKey") != pack.get("stableKey"):
        errors.append("report: scenarioStableKey 与发布包不一致")

    comparison = report.get("comparisonKey") or {}
    for field, expected in (
        ("rubricVersion", pack.get("rubricVersion")),
        ("promptVersion", pack.get("promptVersion")),
        ("scorerPolicyVersion", pack.get("scorerPolicyVersion")),
        ("providerProfileId", profile.get("profileId")),
        ("judgeModelId", profile.get("judge", {}).get("modelId")),
    ):
        if comparison.get(field) != expected:
            errors.append(f"report: comparisonKey.{field}={comparison.get(field)!r} 应为 {expected!r}")
    generated = report.get("generatedBy") or {}
    if generated.get("actorModelId") != profile.get("actor", {}).get("modelId"):
        errors.append("report: generatedBy.actorModelId 与发布包 actor 不一致")
    if generated.get("judgeModelId") != profile.get("judge", {}).get("modelId"):
        errors.append("report: generatedBy.judgeModelId 与发布包 judge 不一致")

    criteria = {item.get("code"): item for item in report.get("criteria") or []}
    if set(criteria) != bound:
        errors.append(f"report: criteria 与量规绑定行为不一致（缺 {sorted(bound - set(criteria))}）")

    judge_criteria = {item.get("code"): item for item in judge.get("criteria") or []}
    if set(judge_criteria) != bound:
        errors.append("judge: criteria 与量规绑定行为不一致")
    if set(judge.get("issuedCriteria") or []) != bound:
        errors.append("judge: issuedCriteria 与量规绑定行为不一致")
    if judge.get("scenarioStableKey") != pack.get("stableKey"):
        errors.append("judge: scenarioStableKey 与发布包不一致")
    if (judge.get("judge") or {}).get("modelId") != profile.get("judge", {}).get("modelId"):
        errors.append("judge: judge.modelId 与发布包 judge 不一致")
    if judge.get("snapshotId") != report.get("snapshotId"):
        errors.append("judge: snapshotId 与报告不一致")

    for code, item in criteria.items():
        candidate = judge_criteria.get(code)
        if candidate is None:
            continue
        if item.get("status") != candidate.get("status"):
            errors.append(f"judge/report: 指标 {code} 的 status 不一致")
        if item.get("status") == "observed":
            if item.get("level") != candidate.get("level"):
                errors.append(f"judge/report: 指标 {code} 的等级不一致")
            stability = item.get("stability") or {}
            if stability.get("primaryLevel") != candidate.get("level"):
                errors.append(f"judge/report: 指标 {code} 的 stability.primaryLevel 与主采样不一致")
            judge_quotes = [
                (ev.get("utteranceId"), ev.get("segmentId"), ev.get("quote"))
                for ev in candidate.get("evidence") or []
            ]
            report_quotes = [
                (ev.get("utteranceId"), ev.get("segmentId"), ev.get("quote"))
                for ev in item.get("evidence") or []
            ]
            if judge_quotes != report_quotes:
                errors.append(f"judge/report: 指标 {code} 的证据引用不一致")
            if stability.get("delta") != abs(
                (stability.get("primaryLevel") or 0) - (stability.get("resampleLevel") or 0)
            ):
                errors.append(f"judge/report: 指标 {code} 的 stability.delta 与等级差不一致")

    check_rejected(judge, session, errors)

    dimension_results = {item.get("code"): item for item in report.get("dimensions") or []}
    overall_terms = []
    for dim in rubric.get("dimensions") or []:
        result = dimension_results.get(dim.get("code"))
        if result is None:
            errors.append(f"report: 缺少维度 {dim.get('code')} 的结果")
            continue
        if abs((result.get("weight") or 0) - dim.get("weight", 0)) > 1e-9:
            errors.append(f"report: 维度 {dim.get('code')} 的权重与量规不一致")
        bound_codes = [b.get("code") for b in dim.get("behaviors") or [] if b.get("bound")]
        if result.get("criteria") != bound_codes:
            errors.append(f"report: 维度 {dim.get('code')} 的 criteria 与量规绑定行为不一致")
        levels = [
            criteria[code].get("level")
            for code in bound_codes
            if criteria.get(code, {}).get("status") == "observed"
        ]
        if not levels:
            if result.get("status") != "not_observed" or result.get("score") is not None:
                errors.append(f"report: 维度 {dim.get('code')} 无有效证据时应为 not_observed 且 score=null")
            continue
        if result.get("status") != "observed":
            errors.append(f"report: 维度 {dim.get('code')} 有有效证据但状态不是 observed")
        mean_level = sum(levels) / len(levels)
        expected_score = round1(25 * (mean_level - 1))
        if abs((result.get("score") or 0) - expected_score) > 0.05:
            errors.append(
                f"report: 维度 {dim.get('code')} 分数 {result.get('score')} 应为 {expected_score}"
                f"（等级 {levels} 按 25×(均值−1)）"
            )
        if result.get("observedCriteria") != len(levels):
            errors.append(f"report: 维度 {dim.get('code')} 的 observedCriteria 与实测不符")
        overall_terms.append(dim.get("weight", 0) * expected_score)

    coverage = report.get("coverage") or {}
    observed = sum(1 for item in criteria.values() if item.get("status") == "observed")
    not_observed = sum(1 for item in criteria.values() if item.get("status") == "not_observed")
    not_applicable = sum(1 for item in criteria.values() if item.get("status") == "not_applicable")
    required_total = sum(len(dim.get("requiredMetrics") or []) for dim in rubric.get("dimensions") or [])
    required_observed = sum(
        1
        for dim in rubric.get("dimensions") or []
        for code in dim.get("requiredMetrics") or []
        if criteria.get(code, {}).get("status") == "observed"
    )
    completed_turns = sum(1 for turn in session.get("recentTurns") or [] if turn.get("state") == "COMPLETE")
    expectations = {
        "completedTurns": completed_turns,
        "maxCompletedTurns": (scenario.get("endRules") or {}).get("maxCompletedTurns"),
        "boundCriteria": len(bound),
        "observedCriteria": observed,
        "notObservedCriteria": not_observed,
        "notApplicableCriteria": not_applicable,
        "requiredCriteria": required_total,
        "requiredObservedCriteria": required_observed,
    }
    for field, expected in expectations.items():
        if coverage.get(field) != expected:
            errors.append(f"report: coverage.{field}={coverage.get(field)!r} 应为 {expected!r}")
    if bound and abs((coverage.get("coverageRatio") or 0) - observed / len(bound)) > 0.005:
        errors.append("report: coverage.coverageRatio 与实测不符")
    if required_total and abs((coverage.get("requiredCoverageRatio") or 0) - required_observed / required_total) > 0.005:
        errors.append("report: coverage.requiredCoverageRatio 与实测不符")

    quality = report.get("quality")
    all_required = required_observed == required_total and required_total > 0
    if quality == "complete" and not all_required:
        errors.append("report: quality=complete 但并非全部必需指标都被观察到")
    if quality != "complete" and report.get("overallScore") is not None:
        errors.append("report: 仅 quality=complete 才允许给出任务综合分")
    if quality == "complete":
        overall = sum(overall_terms)
        if abs((report.get("overallScore") or 0) - overall) > 0.05:
            errors.append(f"report: overallScore={report.get('overallScore')} 应为 {round1(overall)}")
        if report.get("overallScoreDisplay") != f"{round1(overall):.1f}":
            errors.append(f"report: overallScoreDisplay 应为 {round1(overall):.1f}")
    note("[E] 报告分值可复算：维度分、综合分、覆盖率与复采样一致性均通过")

    check_evidence_anchoring(report, judge, session, errors)


def check_evidence_anchoring(report: dict, judge: dict, session: dict, errors: list) -> None:
    segments = {}
    for turn in session.get("recentTurns") or []:
        answer = turn.get("studentAnswer") or {}
        for segment in answer.get("segments") or []:
            segments[(answer.get("utteranceId"), segment.get("segmentId"))] = segment.get("text") or ""

    for item in report.get("criteria") or []:
        if item.get("status") != "observed":
            continue
        for evidence in item.get("evidence") or []:
            key = (evidence.get("utteranceId"), evidence.get("segmentId"))
            text = segments.get(key)
            if text is None:
                errors.append(f"evidence: {item.get('code')} 的 {key} 不在会话快照中")
                continue
            quote = evidence.get("quote") or ""
            if quote not in text:
                errors.append(f"evidence: {item.get('code')} 的短引不在句段 {key[1]} 中")
                continue
            if text.count(quote) != 1:
                errors.append(f"evidence: {item.get('code')} 的短引在句段 {key[1]} 中出现 {text.count(quote)} 次，不唯一")
            start = evidence.get("startCp")
            end = evidence.get("endCp")
            if isinstance(start, int) and isinstance(end, int):
                if end - start != len(quote):
                    errors.append(f"evidence: {item.get('code')} 的码点区间长度与短引长度不符")
                elif text[start:end] != quote:
                    errors.append(f"evidence: {item.get('code')} 的码点区间与短引内容不符")

    for item in judge.get("criteria") or []:
        if item.get("status") != "observed":
            continue
        for evidence in item.get("evidence") or []:
            key = (evidence.get("utteranceId"), evidence.get("segmentId"))
            text = segments.get(key)
            if text is None:
                errors.append(f"judge: 指标 {item.get('code')} 的 {key} 不在会话快照中")
                continue
            quote = evidence.get("quote") or ""
            if text.count(quote) != 1:
                errors.append(f"judge: 指标 {item.get('code')} 的短引在句段内不唯一")
    note("[E] 证据锚定通过：全部短引在句段内唯一匹配，码点区间与短引一致")


def check_rejected(judge: dict, session: dict, errors: list) -> None:
    segments = {}
    for turn in session.get("recentTurns") or []:
        answer = turn.get("studentAnswer") or {}
        for segment in answer.get("segments") or []:
            segments[(answer.get("utteranceId"), segment.get("segmentId"))] = segment.get("text") or ""
    issued = set(judge.get("issuedCriteria") or [])

    for item in judge.get("rejected") or []:
        code = item.get("code")
        reason = (item.get("rejection") or {}).get("reason")
        evidence = item.get("evidence") or []
        if reason == "unknown_criterion" and code in issued:
            errors.append(f"judge.rejected: {code} 已在应用清单中，不应按 unknown_criterion 拒收")
        if reason == "invalid_level":
            level = item.get("level")
            if isinstance(level, int) and 1 <= level <= 5:
                errors.append(f"judge.rejected: {code} 的等级 {level} 合法，不应按 invalid_level 拒收")
        if reason == "missing_evidence" and evidence:
            errors.append(f"judge.rejected: {code} 带有证据，不应按 missing_evidence 拒收")
        if reason == "evidence_not_in_snapshot":
            for ev in evidence:
                if (ev.get("utteranceId"), ev.get("segmentId")) in segments:
                    errors.append(f"judge.rejected: {code} 的证据在快照内，不应按 evidence_not_in_snapshot 拒收")
        if reason == "role_utterance_quoted":
            for ev in evidence:
                if not str(ev.get("utteranceId", "")).startswith("role-"):
                    errors.append(f"judge.rejected: {code} 的证据不是角色话轮，拒收原因存疑")
        if reason == "quote_not_unique":
            for ev in evidence:
                text = segments.get((ev.get("utteranceId"), ev.get("segmentId")))
                if text is not None and text.count(ev.get("quote") or "") <= 1:
                    errors.append(f"judge.rejected: {code} 的短引其实唯一，拒收原因存疑")
        if reason == "quote_not_in_segment":
            for ev in evidence:
                key = (ev.get("utteranceId"), ev.get("segmentId"))
                text = segments.get(key)
                if text is None:
                    errors.append(
                        f"judge.rejected: {code} 的句段 {key} 解析不到，应归 evidence_not_in_snapshot"
                    )
                elif ev.get("quote") in text:
                    errors.append(
                        f"judge.rejected: {code} 的短引其实在句段内，不应按 quote_not_in_segment 拒收"
                    )
    note(f"[E] 评审拒收样例自洽（{len(judge.get('rejected') or [])} 条，原因与缺陷一致）")


def check_session_and_turn(session: dict, turn: dict, errors: list) -> None:
    if turn.get("sessionId") != session.get("sessionId"):
        errors.append("turn: sessionId 与会话 fixture 不一致")
    summary = next(
        (item for item in session.get("recentTurns") or [] if item.get("ordinal") == turn.get("ordinal")),
        None,
    )
    if summary is None:
        errors.append(f"turn: 会话 fixture 中没有 ordinal={turn.get('ordinal')} 的轮次")
        return
    if turn.get("turnId") != summary.get("turnId"):
        errors.append("turn: turnId 与会话摘要不一致")
    if turn.get("state") != summary.get("state"):
        errors.append("turn: state 与会话摘要不一致")
    if turn.get("phaseCode") != summary.get("phaseCode"):
        errors.append("turn: phaseCode 与会话摘要不一致")
    if turn.get("revision") != session.get("revision"):
        errors.append("turn: revision 与会话 revision 不一致")

    student = next((u for u in turn.get("utterances") or [] if u.get("role") == "student"), None)
    if student is None:
        errors.append("turn: 没有学生话轮")
        return
    answer = summary.get("studentAnswer") or {}
    if student.get("utteranceId") != answer.get("utteranceId"):
        errors.append("turn: 学生 utteranceId 与会话摘要不一致")
    if student.get("text") != answer.get("text"):
        errors.append("turn: 学生作答文本与会话摘要不一致")

    segments = student.get("segments") or []
    summary_segments = {item.get("segmentId"): item.get("text") for item in answer.get("segments") or []}
    cursor = 0
    for segment in segments:
        text = segment.get("text") or ""
        if summary_segments.get(segment.get("segmentId")) != text:
            errors.append(f"turn: 句段 {segment.get('segmentId')} 文本与会话摘要不一致")
        if segment.get("startCp") != cursor:
            errors.append(f"turn: 句段 {segment.get('segmentId')} 的 startCp 不连续")
        if (segment.get("endCp") or 0) - (segment.get("startCp") or 0) != len(text):
            errors.append(f"turn: 句段 {segment.get('segmentId')} 的码点区间长度与文本不符")
        cursor = segment.get("endCp") or 0
    if cursor != len(student.get("text") or ""):
        errors.append("turn: 句段边界之和与学生作答长度不符")
    if "".join(segment.get("text") or "" for segment in segments) != student.get("text"):
        errors.append("turn: 句段文本拼接后与学生作答不一致")

    completed = sum(1 for item in session.get("recentTurns") or [] if item.get("state") == "COMPLETE")
    progress = session.get("progress") or {}
    if progress.get("completedTurns") != completed:
        errors.append("session: progress.completedTurns 与最近轮次实测不符")
    if progress.get("currentPhaseCode") != session.get("phaseCode"):
        errors.append("session: progress.currentPhaseCode 与 phaseCode 不一致")
    note("[E] 会话/轮次 fixture 一致：ID、状态、作答、句段边界与码点连续")


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main() -> int:
    print("=" * 72)
    print("career-sim-v1 契约校验（contracts/）")
    print("=" * 72)

    enums_doc = load_json(ENUMS_PATH)
    if enums_doc is not None:
        check_enums_document(enums_doc)

    documents = check_fixtures()
    check_openapi()
    check_openapi_schema_drift()

    business_errors: list = []
    pack = documents.get("c01-release-pack.json")
    report = documents.get("report-receipt-sample.json")
    judge = documents.get("judge-output-sample.json")
    session = documents.get("session-detail-sample.json")
    turn = documents.get("turn-detail-sample.json")

    if pack is not None:
        bound = check_release_pack(pack, business_errors)
        if report is not None:
            check_scoring(report, judge or {}, session or {}, pack, bound, business_errors)
        else:
            business_errors.append("缺少 report-receipt-sample.json，无法复算分值")
    else:
        business_errors.append("缺少 c01-release-pack.json，跳过业务校验")

    if session is not None and turn is not None:
        check_session_and_turn(session, turn, business_errors)

    if business_errors:
        for item in business_errors:
            fail(f"[E] {item}")

    if not ERRORS:
        for item in NOTES:
            print(f"  ok  {item}")
    else:
        for item in NOTES:
            print(f"  ..  {item}")

    print("-" * 72)
    if ERRORS:
        print(f"失败 {len(ERRORS)} 项（共执行 {CHECK_COUNT} 项文件级检查）：")
        for item in ERRORS:
            print(f"  FAIL {item}")
        print("-" * 72)
        print("结论：契约校验未通过，请先修正上述问题再进入联调。")
        return 1
    print(f"全部通过（共执行 {CHECK_COUNT} 项文件级检查，0 项失败）。")
    print("结论：Schema、OpenAPI 端点覆盖、枚举一致性与跨 fixture 业务约束均满足初版联调基线。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
