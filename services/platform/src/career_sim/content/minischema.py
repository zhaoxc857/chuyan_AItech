"""紧凑 JSON Schema（2020-12 子集）校验器。

用途：内容入库校验。仓库的 ``contracts/schemas/*.schema.json`` 只用到下列关键字，
因此这里提供一个**零第三方依赖**的实现，使 seed / 校验在离线环境也能跑；
环境中若装有 ``jsonschema``，``career_sim.content.loader`` 会额外跑一遍权威校验，
两者结论必须一致（tests/test_minischema.py）。

支持：``$ref``（本地 ``#/...`` 指针与外部 ``file.schema.json#/$defs/X``）、``type``、
``enum``、``const``、``required``、``properties``、``additionalProperties``、
``minLength``、``maxLength``、``pattern``、``minimum``、``maximum``、
``exclusiveMinimum``、``exclusiveMaximum``、``multipleOf``、``items``、``prefixItems``、
``minItems``、``maxItems``、``uniqueItems``、``allOf``、``anyOf``、``oneOf``、
``not``、``if``/``then``/``else``、``format: date-time``、``minProperties``、
``maxProperties``、``dependentRequired``。

未支持的关键字会原样忽略（并可通过 ``strict_unknown=True`` 报错）。
"""

from __future__ import annotations

import json
import re
from fractions import Fraction
from pathlib import Path
from typing import Any

_JSON_TYPES: dict[str, Any] = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}

_KNOWN_KEYWORDS = frozenset(
    {
        "$schema",
        "$id",
        "$ref",
        "$defs",
        "definitions",
        "$comment",
        "title",
        "description",
        "default",
        "examples",
        "deprecated",
        "readOnly",
        "writeOnly",
        "type",
        "enum",
        "const",
        "required",
        "properties",
        "patternProperties",
        "additionalProperties",
        "unevaluatedProperties",
        "minProperties",
        "maxProperties",
        "dependentRequired",
        "minLength",
        "maxLength",
        "pattern",
        "format",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "items",
        "prefixItems",
        "minItems",
        "maxItems",
        "uniqueItems",
        "contains",
        "minContains",
        "maxContains",
        "allOf",
        "anyOf",
        "oneOf",
        "not",
        "if",
        "then",
        "else",
    }
)

_DATE_TIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}:\d{2}(\.\d+)?([Zz]|[+-]\d{2}:\d{2})$"
)


class SchemaResolutionError(RuntimeError):
    """$ref 无法解析。"""


class SchemaRegistry:
    """按需载入 schema 文件并解析 ``$ref``。"""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = Path(root_dir)
        self._cache: dict[Path, dict[str, Any]] = {}

    def load(self, relative: str) -> tuple[dict[str, Any], Path]:
        path = (self.root_dir / relative).resolve()
        if path not in self._cache:
            try:
                text = path.read_text(encoding="utf-8")
            except OSError as exc:
                raise SchemaResolutionError(f"无法读取 schema 文件: {path}") from exc
            try:
                self._cache[path] = json.loads(text)
            except json.JSONDecodeError as exc:
                raise SchemaResolutionError(f"schema 文件不是合法 JSON: {path}: {exc}") from exc
        return self._cache[path], path.parent

    def resolve(
        self, ref: str, node_dir: Path, current_document: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], Path, dict[str, Any]]:
        """解析 ``$ref``，返回 (schema, 所在目录, 所在文档)。"""
        if ref.startswith("#"):
            if current_document is None:
                raise SchemaResolutionError(f"本地 $ref 需要当前 schema 文档: {ref!r}")
            return self._pointer(ref[1:], current_document), node_dir, current_document
        file_part, _, pointer = ref.partition("#")
        if file_part:
            document, new_dir = self.load(file_part)
            if pointer:
                return self._pointer(pointer, document), new_dir, document
            return document, new_dir, document
        raise SchemaResolutionError(f"不支持的 $ref 形式: {ref!r}")

    def _pointer(self, pointer: str, document: dict[str, Any]) -> dict[str, Any]:
        node: Any = document
        if not pointer:
            return node
        for token in pointer.lstrip("/").split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if isinstance(node, dict):
                if token not in node:
                    raise SchemaResolutionError(f"$ref 指针不存在: #/{pointer}")
                node = node[token]
            elif isinstance(node, list):
                try:
                    node = node[int(token)]
                except (ValueError, IndexError) as exc:
                    raise SchemaResolutionError(f"$ref 指针不存在: #/{pointer}") from exc
            else:
                raise SchemaResolutionError(f"$ref 指针无法穿越: #/{pointer}")
        if not isinstance(node, dict):
            raise SchemaResolutionError(f"$ref 指针未指向 schema 对象: #/{pointer}")
        return node


def _is_type(value: Any, expected: str) -> bool:
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, int | float) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    return isinstance(value, _JSON_TYPES[expected])


def _same_value(left: Any, right: Any) -> bool:
    """严格相等：区分 True 与 1、0 与 False（JSON Schema 语义）。"""
    if isinstance(left, bool) != isinstance(right, bool):
        return False
    return left == right


class SchemaValidator:
    """针对单个根 schema 的实例校验器。"""

    def __init__(
        self,
        schema: dict[str, Any],
        *,
        schema_dir: Path,
        registry: SchemaRegistry | None = None,
        strict_unknown: bool = False,
        max_depth: int = 64,
    ) -> None:
        self.schema = schema
        self.schema_dir = Path(schema_dir)
        self.registry = registry or SchemaRegistry(self.schema_dir)
        self.strict_unknown = strict_unknown
        self.max_depth = max_depth

    def validate(self, instance: Any) -> list[str]:
        return self._validate(instance, self.schema, self.schema_dir, self.schema, "$", 0)

    # ---- 内部 ---------------------------------------------------------
    def _validate(
        self,
        instance: Any,
        schema: Any,
        node_dir: Path,
        document: dict[str, Any],
        path: str,
        depth: int,
    ) -> list[str]:
        if depth > self.max_depth:
            return [f"{path}: 嵌套超过 max_depth={self.max_depth}"]
        if schema is True:
            return []
        if schema is False:
            return [f"{path}: schema 为 false，任何值都不合法"]
        if not isinstance(schema, dict):
            return [f"{path}: schema 不是对象: {type(schema).__name__}"]

        errors: list[str] = []

        if self.strict_unknown:
            for keyword in schema:
                if keyword not in _KNOWN_KEYWORDS:
                    errors.append(f"{path}: 不支持的关键字 {keyword!r}")

        ref = schema.get("$ref")
        if isinstance(ref, str):
            target, new_dir, new_document = self.registry.resolve(ref, node_dir, document)
            return self._validate(instance, target, new_dir, new_document, path, depth + 1)

        if "type" in schema:
            expected = schema["type"]
            expected_list = expected if isinstance(expected, list) else [expected]
            if not any(_is_type(instance, item) for item in expected_list):
                return [
                    f"{path}: 类型应为 {'/'.join(expected_list)}，实际为 {_type_name(instance)}"
                ]

        if "const" in schema and not _same_value(instance, schema["const"]):
            return [f"{path}: 应为常量 {schema['const']!r}，实际为 {instance!r}"]

        if "enum" in schema:
            options = schema["enum"]
            if not any(_same_value(instance, option) for option in options):
                return [f"{path}: 取值 {instance!r} 不在枚举 {options} 内"]

        if isinstance(instance, str):
            errors.extend(self._validate_string(instance, schema, path))
        elif isinstance(instance, bool):
            pass
        elif isinstance(instance, int | float):
            errors.extend(self._validate_number(instance, schema, path))
        elif isinstance(instance, dict):
            errors.extend(
                self._validate_object(instance, schema, node_dir, document, path, depth)
            )
        elif isinstance(instance, list):
            errors.extend(
                self._validate_array(instance, schema, node_dir, document, path, depth)
            )

        for keyword in ("allOf", "anyOf", "oneOf"):
            if keyword not in schema:
                continue
            branches = schema[keyword]
            if not isinstance(branches, list):
                errors.append(f"{path}: {keyword} 应为数组")
                continue
            if keyword == "allOf":
                for index, branch in enumerate(branches):
                    errors.extend(
                        self._validate(
                            instance, branch, node_dir, document, f"{path}/allOf[{index}]", depth + 1
                        )
                    )
            elif keyword == "anyOf":
                if not any(
                    not self._validate(instance, branch, node_dir, document, path, depth + 1)
                    for branch in branches
                ):
                    errors.append(f"{path}: 不满足 anyOf 任一分支")
            else:  # oneOf
                matched = sum(
                    1
                    for branch in branches
                    if not self._validate(instance, branch, node_dir, document, path, depth + 1)
                )
                if matched != 1:
                    errors.append(f"{path}: oneOf 应恰好匹配 1 个分支，实际 {matched}")

        if "not" in schema and not self._validate(
            instance, schema["not"], node_dir, document, path, depth + 1
        ):
            errors.append(f"{path}: 命中了 not 分支")

        if "if" in schema:
            if not self._validate(instance, schema["if"], node_dir, document, f"{path}/if", depth + 1):
                if "then" in schema:
                    errors.extend(
                        self._validate(
                            instance, schema["then"], node_dir, document, f"{path}/then", depth + 1
                        )
                    )
            elif "else" in schema:
                errors.extend(
                    self._validate(
                        instance, schema["else"], node_dir, document, f"{path}/else", depth + 1
                    )
                )

        return errors

    def _validate_string(self, value: str, schema: dict[str, Any], path: str) -> list[str]:
        errors: list[str] = []
        if "minLength" in schema and len(value) < schema["minLength"]:
            errors.append(f"{path}: 长度 {len(value)} 小于 minLength={schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: 长度 {len(value)} 大于 maxLength={schema['maxLength']}")
        pattern = schema.get("pattern")
        if isinstance(pattern, str) and re.search(pattern, value) is None:
            errors.append(f"{path}: 不匹配 pattern {pattern!r}")
        fmt = schema.get("format")
        if fmt == "date-time" and _DATE_TIME_RE.match(value) is None:
            errors.append(f"{path}: 不是 RFC 3339 date-time: {value!r}")
        return errors

    def _validate_number(self, value: Any, schema: dict[str, Any], path: str) -> list[str]:
        errors: list[str] = []
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} 小于 minimum={schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} 大于 maximum={schema['maximum']}")
        if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
            errors.append(f"{path}: {value} 不大于 exclusiveMinimum={schema['exclusiveMinimum']}")
        if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
            errors.append(f"{path}: {value} 不小于 exclusiveMaximum={schema['exclusiveMaximum']}")
        if "multipleOf" in schema and not _is_multiple_of(value, schema["multipleOf"]):
            errors.append(f"{path}: {value} 不是 multipleOf={schema['multipleOf']} 的整数倍")
        return errors

    def _validate_object(
        self,
        value: dict[str, Any],
        schema: dict[str, Any],
        node_dir: Path,
        document: dict[str, Any],
        path: str,
        depth: int,
    ) -> list[str]:
        errors: list[str] = []
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: 缺少必需字段 {key!r}")
        if "minProperties" in schema and len(value) < schema["minProperties"]:
            errors.append(f"{path}: 属性数 {len(value)} 小于 minProperties")
        if "maxProperties" in schema and len(value) > schema["maxProperties"]:
            errors.append(f"{path}: 属性数 {len(value)} 大于 maxProperties")

        properties = schema.get("properties", {})
        for key, subschema in properties.items():
            if key in value:
                errors.extend(
                    self._validate(
                        value[key], subschema, node_dir, document, f"{path}.{key}", depth + 1
                    )
                )

        additional = schema.get("additionalProperties", True)
        pattern_properties = schema.get("patternProperties", {})
        for key, item in value.items():
            if key in properties:
                continue
            matched_pattern = False
            for pattern, subschema in pattern_properties.items():
                if re.search(pattern, key):
                    matched_pattern = True
                    errors.extend(
                        self._validate(
                            item, subschema, node_dir, document, f"{path}.{key}", depth + 1
                        )
                    )
            if matched_pattern:
                continue
            if additional is False:
                errors.append(f"{path}: 不允许的额外字段 {key!r}")
            elif isinstance(additional, dict):
                errors.extend(
                    self._validate(
                        item, additional, node_dir, document, f"{path}.{key}", depth + 1
                    )
                )

        dependent = schema.get("dependentRequired", {})
        for key, required_keys in dependent.items():
            if key in value:
                for required_key in required_keys:
                    if required_key not in value:
                        errors.append(f"{path}: 字段 {key!r} 要求同时出现 {required_key!r}")
        return errors

    def _validate_array(
        self,
        value: list[Any],
        schema: dict[str, Any],
        node_dir: Path,
        document: dict[str, Any],
        path: str,
        depth: int,
    ) -> list[str]:
        errors: list[str] = []
        if "minItems" in schema and len(value) < schema["minItems"]:
            errors.append(f"{path}: 元素数 {len(value)} 小于 minItems={schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: 元素数 {len(value)} 大于 maxItems={schema['maxItems']}")
        if schema.get("uniqueItems"):
            seen: list[Any] = []
            for item in value:
                if any(_same_value(item, other) for other in seen):
                    errors.append(f"{path}: 数组元素不唯一")
                    break
                seen.append(item)

        prefix = schema.get("prefixItems")
        offset = 0
        if isinstance(prefix, list):
            for index, subschema in enumerate(prefix):
                if index < len(value):
                    errors.extend(
                        self._validate(
                            value[index], subschema, node_dir, document, f"{path}[{index}]", depth + 1
                        )
                    )
            offset = len(prefix)

        items = schema.get("items")
        if isinstance(items, dict):
            for index in range(offset, len(value)):
                errors.extend(
                    self._validate(
                        value[index], items, node_dir, document, f"{path}[{index}]", depth + 1
                    )
                )
        elif isinstance(items, list):  # draft-07 元组形式
            for index, subschema in enumerate(items):
                if index < len(value):
                    errors.extend(
                        self._validate(
                            value[index], subschema, node_dir, document, f"{path}[{index}]", depth + 1
                        )
                    )
        return errors


def _type_name(value: Any) -> str:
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


def validate_against_schema(
    instance: Any,
    schema_name: str,
    *,
    schemas_dir: Path,
) -> list[str]:
    """用 ``schemas/<schema_name>`` 校验实例，返回错误列表（空 = 通过）。"""
    registry = SchemaRegistry(schemas_dir)
    document, node_dir = registry.load(schema_name)
    validator = SchemaValidator(document, schema_dir=node_dir, registry=registry)
    return validator.validate(instance)


def _is_multiple_of(value: Any, divisor: Any) -> bool:
    # 按 JSON 十进制表示精确运算：0.15 是 0.05 的三倍，不用浮点容差放宽约束。
    return (Fraction(str(value)) / Fraction(str(divisor))).denominator == 1


def jsonschema_validate(
    instance: Any, schema: dict[str, Any], *, schemas_dir: Path
) -> tuple[bool, list[str]]:
    """可选的第三方权威校验。

    返回 ``(是否真的跑了, 错误列表)``。未安装 ``jsonschema`` 或注册表构建失败时
    返回 ``(False, [])``，由调用方降级为警告而不是失败。
    """
    try:
        from jsonschema import Draft202012Validator, ValidationError, validators
        from referencing import Registry, Resource
        from referencing.jsonschema import DRAFT202012
    except Exception:
        return False, []

    try:
        def registry_contents(document):
            # Registry 已显式指定本项目的 2020-12 方言；在副本中省略同义标记，
            # 防止 $ref 的 evolve 按 $schema 换回未扩展的默认类，丢失精确倍数校验。
            return {
                key: value for key, value in document.items()
                if key != "$schema" or value != Draft202012Validator.META_SCHEMA["$id"]
            }

        resources: list[tuple[str, Resource]] = []
        for path in sorted(Path(schemas_dir).glob("*.schema.json")):
            document = json.loads(path.read_text(encoding="utf-8"))
            resources.append(
                (
                    document.get("$id", path.name),
                    DRAFT202012.create_resource(registry_contents(document)),
                )
            )
        enums_path = Path(schemas_dir).parent / "enums.json"
        if enums_path.is_file():
            enums_document = json.loads(enums_path.read_text(encoding="utf-8"))
            # schema 内既可能写 "../enums.json" 也可能写 "enums.json"
            for key in ("../enums.json", "enums.json"):
                resources.append(
                    (key, DRAFT202012.create_resource(registry_contents(enums_document)))
                )
        registry = Registry().with_resources(resources)

        def exact_multiple_of(validator, divisor, value, _schema):
            if validator.is_type(value, "number") and not _is_multiple_of(value, divisor):
                yield ValidationError(f"{value} is not a multiple of {divisor}")

        validator_type = validators.extend(
            Draft202012Validator, {"multipleOf": exact_multiple_of}
        )
        validator = validator_type(registry_contents(schema), registry=registry)
        return True, [
            f"{list(error.absolute_path)}: {error.message}"
            for error in validator.iter_errors(instance)
        ]
    except Exception as exc:  # noqa: BLE001 - 交叉校验失败不阻断主校验
        return False, [f"jsonschema 交叉校验未能执行: {type(exc).__name__}: {exc}"]


__all__ = [
    "SchemaRegistry",
    "SchemaResolutionError",
    "SchemaValidator",
    "jsonschema_validate",
    "validate_against_schema",
]
