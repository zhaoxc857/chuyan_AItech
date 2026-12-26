"""枚举与契约一致：career_sim.enums 必须逐组等于 contracts/enums.json。

防止 Python 侧与冻结契约两处漂移（contracts/README.md 冻结规则第 1、2 条）。
"""

from __future__ import annotations

import re

import pytest

from career_sim.enums import ENUM_GROUPS, values


def test_every_contract_group_has_python_enum(contracts):
    defs = contracts.enums.get("$defs", {})
    assert set(ENUM_GROUPS) == set(defs), (
        f"枚举组不一致：契约独有 {sorted(set(defs) - set(ENUM_GROUPS))}，"
        f"Python 独有 {sorted(set(ENUM_GROUPS) - set(defs))}"
    )


@pytest.mark.parametrize("group", sorted(ENUM_GROUPS))
def test_group_values_match_contract(contracts, group):
    defs = contracts.enums.get("$defs", {})
    expected = defs[group]["enum"]
    actual = list(values(ENUM_GROUPS[group]))
    assert actual == expected, f"{group} 漂移：{actual} != {expected}"


def test_error_code_status_mapping_covers_all_codes():
    from career_sim.enums import ErrorCode
    from career_sim.errors import ERROR_STATUS

    assert set(ERROR_STATUS) == set(ErrorCode), "存在未映射 HTTP 状态的错误码"
    for code, status in ERROR_STATUS.items():
        assert 400 <= status <= 599, f"{code} 映射到非法状态 {status}"


def test_contracts_enums_self_consistent(contracts):
    """契约侧：每个 $defs 都有 enum，且 schemaVersion 是合法语义化版本。

    **不要写死具体版本号**：新增枚举值时要升 minor（contracts/README.md 冻结
    规则），写死 1.0.0 会让契约一升级测试就红（QA 联调实测踩过：
    enums.json 升到 1.1.0 新增 quote_not_in_segment，本断言仍写 1.0.0）。
    """
    version = contracts.enums["properties"]["schemaVersion"]["const"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", str(version)), f"非法 schemaVersion: {version}"
    assert tuple(int(part) for part in str(version).split(".")) >= (1, 0, 0)
    defs = contracts.enums.get("$defs", {})
    assert len(defs) == len(ENUM_GROUPS)
    for name, definition in defs.items():
        assert "enum" in definition, f"{name} 缺少 enum"
        assert len(definition["enum"]) >= 2
