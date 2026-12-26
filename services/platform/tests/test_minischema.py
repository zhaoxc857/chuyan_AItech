"""紧凑 JSON Schema 校验器。

目标：golden fixtures 全部通过对应 schema；明显的违约被逐条报出。
环境中若装有 ``jsonschema``，额外交叉校验一致性。
"""

from __future__ import annotations

import copy

import pytest

from career_sim.content.minischema import SchemaRegistry, SchemaResolutionError, SchemaValidator

FIXTURE_SCHEMA = {
    "c01-release-pack.json": "release-pack.schema.json",
    "judge-output-sample.json": "judge-output.schema.json",
    "report-receipt-sample.json": "report.schema.json",
    "error-receipt-sample.json": "error-receipt.schema.json",
    "session-detail-sample.json": "api-session.schema.json",
    "turn-detail-sample.json": "api-turn.schema.json",
}


@pytest.mark.parametrize("fixture,schema", sorted(FIXTURE_SCHEMA.items()))
def test_golden_fixture_passes_schema(contracts, fixture, schema):
    instance = contracts.fixture(fixture)
    validator = SchemaValidator(
        contracts.schema(schema),
        schema_dir=contracts.schemas_dir,
        registry=contracts.registry,
    )
    errors = validator.validate(instance)
    assert errors == [], f"{fixture} 未通过 {schema}: {errors}"


def test_minischema_agrees_with_jsonschema_when_available(contracts):
    jsonschema = pytest.importorskip("jsonschema")
    assert jsonschema is not None
    instance = contracts.fixture("c01-release-pack.json")
    document = contracts.schema("release-pack.schema.json")
    from career_sim.content.minischema import jsonschema_validate

    ours = SchemaValidator(
        document, schema_dir=contracts.schemas_dir, registry=contracts.registry
    ).validate(instance)
    ran, theirs = jsonschema_validate(instance, document, schemas_dir=contracts.schemas_dir)
    assert ran, f"jsonschema 未执行: {theirs}"
    assert ours == [], f"内置校验器误报: {ours}"
    assert theirs == [], f"jsonschema 报错: {theirs}"


def test_required_field_missing_is_reported(contracts):
    document = contracts.schema("release-pack.schema.json")
    instance = contracts.fixture("c01-release-pack.json")
    broken = copy.deepcopy(instance)
    del broken["digest"]
    validator = SchemaValidator(
        document, schema_dir=contracts.schemas_dir, registry=contracts.registry
    )
    errors = validator.validate(broken)
    assert any("digest" in item for item in errors), errors


def test_extra_field_is_rejected(contracts):
    document = contracts.schema("release-pack.schema.json")
    instance = contracts.fixture("c01-release-pack.json")
    broken = copy.deepcopy(instance)
    broken["unexpected"] = 1
    validator = SchemaValidator(
        document, schema_dir=contracts.schemas_dir, registry=contracts.registry
    )
    errors = validator.validate(broken)
    assert any("unexpected" in item for item in errors), errors


def test_enum_violation_is_reported(contracts):
    document = contracts.schema("release-pack.schema.json")
    instance = contracts.fixture("c01-release-pack.json")
    broken = copy.deepcopy(instance)
    broken["releaseStatus"] = "draft"  # 只允许 published / retired
    validator = SchemaValidator(
        document, schema_dir=contracts.schemas_dir, registry=contracts.registry
    )
    errors = validator.validate(broken)
    assert any("releaseStatus" in item for item in errors), errors


def test_nested_ref_into_enums_json(contracts):
    """judge-output.schema.json 通过 ../enums.json#/$defs/... 引用枚举。"""
    document = contracts.schema("judge-output.schema.json")
    instance = contracts.fixture("judge-output-sample.json")
    validator = SchemaValidator(
        document, schema_dir=contracts.schemas_dir, registry=contracts.registry
    )
    assert validator.validate(instance) == []

    broken = copy.deepcopy(instance)
    broken["criteria"][0]["level"] = 9  # 超出 1–5
    errors = validator.validate(broken)
    assert any("maximum" in item for item in errors), errors


def test_registry_resolves_external_root_ref(contracts):
    """release-pack.schema.json 用 ``scenario.schema.json``（根引用）内嵌 scenario。"""
    registry = SchemaRegistry(contracts.schemas_dir)
    document, _dir = registry.load("release-pack.schema.json")
    scenario_schema = document["properties"]["content"]["properties"]["scenario"]
    assert "$ref" in scenario_schema
    resolved, _, _ = registry.resolve(scenario_schema["$ref"], contracts.schemas_dir)
    assert resolved.get("title", "").startswith("任务脚本")


def test_unresolvable_ref_raises(contracts):
    registry = SchemaRegistry(contracts.schemas_dir)
    with pytest.raises(SchemaResolutionError):
        registry.resolve("does-not-exist.schema.json#/$defs/X", contracts.schemas_dir)


@pytest.mark.parametrize("engine", ["builtin", "jsonschema"])
@pytest.mark.parametrize("value,divisor,valid", [
    (0.15, 0.05, True),
    (0.3, 0.1, True),
    (4.02, 0.01, True),
    (4.021, 0.01, False),
    (0.16, 0.05, False),
    (0.30000000000000004, 0.1, False),
    (10, 5, True),
    (-0.15, 0.05, True),
    (True, 0.05, False),
    ("0.15", 0.05, False),
])
def test_multiple_of_uses_exact_decimal_values(contracts, engine, value, divisor, valid):
    schema = {"type": "number", "multipleOf": divisor}
    if engine == "jsonschema":
        pytest.importorskip("jsonschema")
        from career_sim.content.minischema import jsonschema_validate

        ran, errors = jsonschema_validate(value, schema, schemas_dir=contracts.schemas_dir)
        assert ran, errors
    else:
        errors = SchemaValidator(
            schema, schema_dir=contracts.schemas_dir, registry=contracts.registry
        ).validate(value)
    assert (not errors) is valid, errors


def test_referenced_multiple_of_rejects_invalid_weight_without_mutating_schema(contracts):
    pytest.importorskip("jsonschema")
    from career_sim.content.minischema import jsonschema_validate

    schema = contracts.schema("release-pack.schema.json")
    instance = contracts.fixture("c01-release-pack.json")
    instance["content"]["rubric"]["dimensions"][1]["weight"] = 0.16
    original_schema, original_instance = copy.deepcopy(schema), copy.deepcopy(instance)
    errors = SchemaValidator(
        schema, schema_dir=contracts.schemas_dir, registry=contracts.registry
    ).validate(instance)
    assert any("multipleOf" in error for error in errors), errors
    ran, errors = jsonschema_validate(instance, schema, schemas_dir=contracts.schemas_dir)
    assert ran, errors
    assert any("not a multiple" in error for error in errors), errors
    assert schema == original_schema
    assert instance == original_instance
