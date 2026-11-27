"""下载专用 DTO 必须带声明、拒绝内部 ID，组件引用示例也必须合规。"""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path

import pytest

from career_sim.content.minischema import SchemaRegistry, SchemaValidator

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
OPENAPI = json.loads((CONTRACTS / "openapi/v1.json").read_text(encoding="utf-8"))


def _errors(payload: dict, schema_name: str) -> list[str]:
    return SchemaValidator(
        {"$ref": f"#/components/schemas/{schema_name}", "components": OPENAPI["components"]},
        schema_dir=CONTRACTS / "openapi",
        registry=SchemaRegistry(CONTRACTS / "openapi"),
    ).validate(payload)


def test_export_response_uses_dedicated_schema_and_valid_component_example():
    response = OPENAPI["paths"]["/sessions/{sessionId}/report/export"]["get"]["responses"]["200"]
    media = response["content"]["application/json"]
    assert media["schema"] == {"$ref": "#/components/schemas/ReportExport"}
    payload = OPENAPI["components"]["examples"]["ReportExport"]["value"]
    assert _errors(payload, "ReportExport") == []


@pytest.mark.parametrize("field", ["snapshotId", "releaseId"])
def test_export_schema_rejects_internal_ids(field):
    payload = deepcopy(OPENAPI["components"]["examples"]["ReportExport"]["value"])
    payload[field] = "11111111-1111-4111-8111-111111111111"
    assert _errors(payload, "ReportExport")


def test_export_schema_requires_export_notice():
    payload = deepcopy(OPENAPI["components"]["examples"]["ReportExport"]["value"])
    del payload["export"]
    assert _errors(payload, "ReportExport")


@pytest.mark.parametrize("field", ["snapshotId", "releaseId"])
def test_normal_report_schema_still_requires_internal_ids(field):
    payload = json.loads((CONTRACTS / "fixtures/report-receipt-sample.json").read_text(encoding="utf-8"))
    assert _errors(payload, "Report") == []
    del payload[field]
    assert _errors(payload, "Report")
