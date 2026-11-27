"""把契约/内容校验器与 golden fixtures 纳入 pytest 门（t8）。

这两个校验器此前只能手工在命令行跑（``python contracts/tools/validate_contracts.py``、
``python content/tools/validate_content.py --self-test --check-fixture``），
漏跑一次就可能让契约/内容漂移进主干。这里把它们包成 pytest 用例：

- 两个校验器都以**子进程**方式运行（与人工跑的是同一条代码路径，不放水）；
- 逐个 golden fixture 对照其 JSON Schema 校验；
- 负例自测必须真的报错（证明校验器非空转）。

子进程用 ``sys.executable`` + 仓库根 cwd，不依赖 PATH 上的 python。
"""

from __future__ import annotations

import importlib
import json
import os
import runpy
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

pytestmark = pytest.mark.contracts

#: 仓库根：tests/ → platform/ → services/ → 仓库根
ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = ROOT / "contracts"
CONTENT = ROOT / "content"

VALIDATORS = (
    ("contracts", CONTRACTS / "tools" / "validate_contracts.py"),
    ("content", CONTENT / "tools" / "validate_content.py"),
)


def _run_validator(script: Path, args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(script), *args],
        cwd=str(ROOT),
        env={**os.environ, "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=600,
    )


# ---------------------------------------------------------------------------
# 校验器门
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name,script", VALIDATORS, ids=[name for name, _ in VALIDATORS])
def test_validator_passes(name: str, script: Path):
    """两个校验器都必须退出码 0。"""
    args = ["--self-test", "--check-fixture"] if name == "content" else []
    result = _run_validator(script, args)
    assert result.returncode == 0, (
        f"{script.name} 退出码 {result.returncode}\n"
        f"stdout:\n{result.stdout[-4000:]}\nstderr:\n{result.stderr[-2000:]}"
    )


def test_negative_cases_are_caught():
    """负例自测：12+ 条最小变异必须按预期报错（证明校验器非空转）。"""
    result = _run_validator(
        CONTENT / "tools" / "validate_content.py", ["--self-test", "--check-fixture"]
    )
    assert "负例" in result.stdout, "内容校验器应运行负例自测"
    assert result.returncode == 0


def test_pack_digest_matches_content_and_contracts():
    """contracts golden 与 content 组装结果必须一致（digest 相同）。"""
    result = _run_validator(
        CONTRACTS / "tools" / "pack_digest.py",
        [str(CONTRACTS / "fixtures" / "c01-release-pack.json")],
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "digest 已是最新" in result.stdout or "sha256:" in result.stdout


@pytest.fixture()
def content_validator(monkeypatch):
    """隔离 CLI 的全局收据、搜索路径及其对契约载入器的替换。"""
    monkeypatch.syspath_prepend(str(CONTRACTS / "tools"))
    contracts_validator = importlib.import_module("validate_contracts")
    monkeypatch.setattr(contracts_validator, "load_json", contracts_validator.load_json)
    namespace = runpy.run_path(str(CONTENT / "tools" / "validate_content.py"))
    return namespace["main"].__globals__


@pytest.fixture()
def content_bundle(content_validator):
    catalog = _load_json(CONTENT / "catalog.json")
    return content_validator["load_bundle"](catalog["packs"][0])


def _dimension():
    return {
        "code": "D1",
        "weight": 1,
        "requiredMetrics": ["D1.1"],
        "behaviors": [
            {"code": "D1.1", "bound": True, "required": True, "weight": 1},
            {"code": "D1.2", "bound": True, "required": False, "weight": 2},
        ],
    }


def _production_aggregation(rubric, criteria, *, completed_turns=5, max_completed_turns=8):
    from career_sim.domain.scoring import ResolvedCriterion, aggregate

    return aggregate(
        rubric,
        [
            ResolvedCriterion(code=code, status=item["status"], level=item.get("level"))
            for code, item in criteria.items()
        ],
        completed_turns=completed_turns,
        max_completed_turns=max_completed_turns,
    )


def test_content_validator_uses_frozen_behavior_weights(content_validator):
    """内容样例复算必须与生产评分一样使用行为权重。"""
    dimension = _dimension()
    criteria = {
        "D1.1": {"status": "observed", "level": 2},
        "D1.2": {"status": "observed", "level": 5},
    }
    production = _production_aggregation({"dimensions": [dimension]}, criteria)

    assert content_validator["_dimension_score"](dimension, criteria) == 75.0
    assert production.dimensions[0].score == 75.0


@pytest.mark.parametrize(
    "required_status,optional_status,expected_score",
    [
        ("missing", "observed", None),
        ("not_observed", "observed", None),
        ("not_applicable", "observed", None),
        ("observed", "missing", 25.0),
        ("observed", "not_observed", 25.0),
        ("observed", "not_applicable", 25.0),
        ("not_observed", "not_observed", None),
    ],
)
def test_content_validator_matches_production_missing_rules(
    content_validator, required_status, optional_status, expected_score,
):
    dimension = _dimension()
    criteria = {}
    for code, status, level in (
        ("D1.1", required_status, 2), ("D1.2", optional_status, 5),
    ):
        if status != "missing":
            criteria[code] = {"status": status}
            if status == "observed":
                criteria[code]["level"] = level
    production = _production_aggregation({"dimensions": [dimension]}, criteria)

    assert content_validator["_dimension_score"](dimension, criteria) == expected_score
    assert production.dimensions[0].score == expected_score


@pytest.mark.parametrize("level,expected_score", [(1, 0.0), (5, 100.0)])
def test_content_validator_preserves_scale_endpoints(content_validator, level, expected_score):
    criteria = {"D1.1": {"status": "observed", "level": level}}
    assert content_validator["_dimension_score"](_dimension(), criteria) == expected_score


def test_content_validator_ignores_unbound_behaviors(content_validator):
    dimension = _dimension()
    dimension["behaviors"][1]["bound"] = False
    criteria = {
        "D1.1": {"status": "observed", "level": 2},
        "D1.2": {"status": "observed", "level": 5},
    }
    assert content_validator["_dimension_score"](dimension, criteria) == 25.0
    for behavior in dimension["behaviors"]:
        behavior["bound"] = False
        behavior["required"] = False
    dimension["requiredMetrics"] = []
    assert content_validator["_dimension_score"](dimension, criteria) is None


@pytest.mark.parametrize("legacy_scores", [False, True])
def test_content_sample_accepts_weighted_scores_not_legacy_mean(
    content_validator, content_bundle, legacy_scores,
):
    sample = deepcopy(content_bundle["samples"]["c01-good.json"])
    dimension = content_bundle["parts"]["rubric"]["dimensions"][0]
    dimension["behaviors"][1]["weight"] = 2
    criteria = {item["code"]: item for item in sample["expected"]["criteria"]}
    criteria["D1.1"]["level"] = 2
    criteria["D1.2"]["level"] = 5
    sample["expected"]["dimensionScores"]["D1"] = 62.5 if legacy_scores else 75.0
    sample["expected"]["overallScore"] = 75.0 if legacy_scores else 77.5
    sample["expected"]["overallScoreDisplay"] = "75.0" if legacy_scores else "77.5"
    production = _production_aggregation(content_bundle["parts"]["rubric"], criteria)
    assert production.dimensions[0].score == 75.0
    assert production.overall_score == 77.5

    bound = content_validator["check_pack"](content_bundle)
    content_validator["check_sample"]("weighted.json", sample, content_bundle, bound)
    errors = content_validator["ERRORS"]
    if legacy_scores:
        assert any("维度 D1 分数应为 75.0" in error for error in errors), errors
        assert any("overallScore 应为 77.5" in error for error in errors), errors
    else:
        assert errors == []


def test_content_sample_required_missing_does_not_score_optional_only(
    content_validator, content_bundle,
):
    sample = deepcopy(content_bundle["samples"]["c01-good.json"])
    expected = sample["expected"]
    expected["criteria"][0] = {
        "code": "D1.1", "status": "not_observed", "notObservedReason": "no_valid_evidence",
    }
    expected.update(quality="partial", overallScore=None, overallScoreDisplay=None)
    expected["dimensionScores"]["D1"] = None
    expected["coverage"].update(
        observedCriteria=9, notObservedCriteria=2, requiredObservedCriteria=5,
        coverageRatio=0.82, requiredCoverageRatio=0.83,
    )
    bound = content_validator["check_pack"](content_bundle)
    content_validator["check_sample"]("required-missing.json", sample, content_bundle, bound)
    assert content_validator["ERRORS"] == []


@pytest.mark.parametrize("missing_dimension", [False, True])
def test_content_quality_depends_on_dimensions_not_required_count(
    content_validator, content_bundle, missing_dimension,
):
    sample = deepcopy(content_bundle["samples"]["c01-good.json"])
    rubric = content_bundle["parts"]["rubric"]
    for dimension in rubric["dimensions"]:
        dimension["requiredMetrics"] = []
        for behavior in dimension["behaviors"]:
            behavior["required"] = False
    if missing_dimension:
        dimension = rubric["dimensions"][1]
        next(behavior for behavior in dimension["behaviors"] if behavior["bound"])["bound"] = False
        sample["expected"]["criteria"] = [
            item for item in sample["expected"]["criteria"] if item["code"] != "D2.2"
        ]
        sample["expected"]["coverage"].update(
            boundCriteria=10, observedCriteria=9, coverageRatio=0.9,
        )
    criteria = {item["code"]: item for item in sample["expected"]["criteria"]}
    production = _production_aggregation(rubric, criteria)
    assert production.quality == ("partial" if missing_dimension else "complete")
    sample["expected"].update(
        quality=production.quality,
        dimensionScores={item.code: item.score for item in production.dimensions},
        overallScore=production.overall_score,
        overallScoreDisplay=production.overall_score_display,
    )
    sample["expected"]["coverage"].update(
        requiredCriteria=0, requiredObservedCriteria=0, requiredCoverageRatio=0,
    )
    bound = {
        behavior["code"] for dimension in rubric["dimensions"]
        for behavior in dimension["behaviors"] if behavior["bound"]
    }
    content_validator["check_sample"]("optional-only.json", sample, content_bundle, bound)
    assert content_validator["ERRORS"] == []


@pytest.mark.parametrize("name", ["c01-medium.json", "c01-empty.json"])
def test_content_sample_rejects_display_score_when_overall_is_null(
    content_validator, content_bundle, name,
):
    sample = deepcopy(content_bundle["samples"][name])
    sample["expected"]["overallScoreDisplay"] = "0.0"
    bound = content_validator["check_pack"](content_bundle)
    content_validator["check_sample"](name, sample, content_bundle, bound)
    assert any(
        "overallScoreDisplay 应为 null" in error for error in content_validator["ERRORS"]
    ), content_validator["ERRORS"]


def _synthetic_second_bundle(source, validator):
    """只供回归的第二包：文件名与绑定集合不同，不进入产品目录。"""
    bundle = deepcopy(source)
    manifest = bundle["manifest"]
    manifest.update(
        stableKey="synthetic-second", scenarioStableKey="synthetic-second",
        releaseId="0f1e2d3c-4b5a-4978-8796-a5b4c3d2e1f1",
    )
    manifest["parts"] = {kind: f"{kind}.json" for kind in bundle["parts"]}
    scenario = bundle["parts"]["scenario"]
    scenario["stableKey"] = manifest["stableKey"]
    scenario["criterionCandidates"].remove("D1.2")
    for phase in scenario["phases"]:
        for probe in phase["probes"]:
            probe["expects"] = [code for code in probe["expects"] if code != "D1.2"]
    rubric = bundle["parts"]["rubric"]
    rubric.update(stableKey="synthetic-rubric", appliesToScenarioStableKeys=[manifest["stableKey"]])
    rubric["dimensions"][0]["behaviors"][1].update(bound=False, probeKeys=[])
    bundle["parts"]["prompt"]["promptId"] = "synthetic-prompts"
    keys = {
        "scenario": manifest["stableKey"], "rubric": rubric["stableKey"],
        "prompt": "synthetic-prompts", "scorerPolicy": "synthetic-second-scorer-policy",
    }
    for reference in manifest["contentRefs"]:
        if reference["kind"] in keys:
            reference["stableKey"] = keys[reference["kind"]]
    for sample in bundle["samples"].values():
        sample.update(scenarioStableKey=manifest["stableKey"], releaseId=manifest["releaseId"])
        expected = sample["expected"]
        expected["criteria"] = [item for item in expected["criteria"] if item["code"] != "D1.2"]
        expected["rejections"] = [item for item in expected["rejections"] if item["code"] != "D1.2"]
        if sample.get("judgeCandidate"):
            candidate = sample["judgeCandidate"]
            candidate["scenarioStableKey"] = manifest["stableKey"]
            candidate["issuedCriteria"] = [code for code in candidate["issuedCriteria"] if code != "D1.2"]
            candidate["criteria"] = [item for item in candidate["criteria"] if item["code"] != "D1.2"]
        criteria = {item["code"]: item for item in expected["criteria"]}
        aggregation = _production_aggregation(
            rubric,
            criteria,
            completed_turns=len(sample["snapshot"]["turns"]),
            max_completed_turns=scenario["endRules"]["maxCompletedTurns"],
        )
        expected.update(
            quality=aggregation.quality, overallScore=aggregation.overall_score,
            overallScoreDisplay=aggregation.overall_score_display,
            dimensionScores={item.code: item.score for item in aggregation.dimensions},
        )
        expected["coverage"].update(
            boundCriteria=aggregation.coverage.bound_criteria,
            observedCriteria=aggregation.coverage.observed_criteria,
            notObservedCriteria=aggregation.coverage.not_observed_criteria,
            coverageRatio=aggregation.coverage.coverage_ratio,
        )
    manifest["digest"] = validator["pd"].digest_of(validator["assemble"](bundle))
    return bundle


def _write_bundle(root, bundle):
    manifest = bundle["manifest"]
    pack_dir = root / manifest["stableKey"]
    pack_dir.mkdir()
    docs = {"release.json": manifest}
    docs.update({manifest["parts"][kind]: doc for kind, doc in bundle["parts"].items()})
    docs.update({f"samples/{name}": doc for name, doc in bundle["samples"].items()})
    for filename, doc in docs.items():
        path = pack_dir / filename
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return {
        "stableKey": manifest["stableKey"],
        "path": f"{manifest['stableKey']}/release.json",
        "roleStableKey": bundle["parts"]["role"]["stableKey"],
    }


@pytest.mark.parametrize("second_first", [False, True])
@pytest.mark.parametrize("contaminate", [False, True])
def test_content_cli_isolates_packs_and_selects_reference_by_identity(
    content_validator, content_bundle, monkeypatch, tmp_path, second_first, contaminate,
):
    """两包真实落盘，走 Schema/digest/样例/负例/golden 同一 CLI 路径。"""
    second = _synthetic_second_bundle(content_bundle, content_validator)
    if contaminate:
        second["samples"]["c01-good.json"]["expected"]["criteria"].append(
            deepcopy(content_bundle["samples"]["c01-good.json"]["expected"]["criteria"][1])
        )
    entries = [_write_bundle(tmp_path, bundle) for bundle in (content_bundle, second)]
    if second_first:
        entries.reverse()
    catalog = {
        "packs": entries, "expectedRoleCounts": {"customer-liaison": 2},
        "expectedTotalTasks": 2,
    }
    catalog_path = tmp_path / "catalog.json"
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    monkeypatch.setitem(content_validator, "ROOT", tmp_path)
    monkeypatch.setitem(content_validator, "CATALOG_PATH", catalog_path)

    result = content_validator["main"](["validate_content.py", "--self-test", "--check-fixture"])
    errors = content_validator["ERRORS"]
    if contaminate:
        assert result == 1
        assert any("expected.criteria 与绑定行为不一致" in error for error in errors), errors
    else:
        assert result == 0, errors
        assert any("无漂移" in note for note in content_validator["NOTES"])
        cases = _load_json(content_validator["NEGATIVE_PATH"])
        assert sum("负例" in note for note in content_validator["NOTES"]) == len(cases["cases"])


def test_content_negative_mutations_follow_manifest_filenames(content_validator, content_bundle):
    cases = _load_json(CONTENT / "negative" / "cases.json")
    renames = {
        filename: f"{kind}.json" for kind, filename in content_bundle["manifest"]["parts"].items()
    }
    for old_name, new_name in renames.items():
        content_bundle["files"][new_name] = content_bundle["files"].pop(old_name)
    content_bundle["manifest"]["parts"] = {
        kind: renames[filename] for kind, filename in content_bundle["manifest"]["parts"].items()
    }
    for case in cases["cases"]:
        for mutation in case["mutations"]:
            mutation["target"] = renames.get(mutation["target"], mutation["target"])

    content_validator["run_negative_tests"](content_bundle, cases)
    assert content_validator["ERRORS"] == []
    assert len(content_validator["NOTES"]) == len(cases["cases"])


# ---------------------------------------------------------------------------
# golden fixtures 对照 Schema
# ---------------------------------------------------------------------------

#: fixture → 对应 Schema（contracts/schemas/ 下）
FIXTURE_SCHEMAS = {
    "c01-release-pack.json": "release-pack.schema.json",
    "judge-output-sample.json": "judge-output.schema.json",
    "report-receipt-sample.json": "report.schema.json",
    "error-receipt-sample.json": "error-receipt.schema.json",
    "session-detail-sample.json": "api-session.schema.json",
    "turn-detail-sample.json": "api-turn.schema.json",
}


def _load_json(path: Path):
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


@pytest.mark.parametrize("fixture,schema", sorted(FIXTURE_SCHEMAS.items()))
def test_fixture_matches_schema(fixture: str, schema: str):
    """每个 golden fixture 都必须通过其 JSON Schema。"""
    pytest.importorskip("jsonschema")
    from career_sim.content.minischema import jsonschema_validate

    schema_doc = _load_json(CONTRACTS / "schemas" / schema)
    data = _load_json(CONTRACTS / "fixtures" / fixture)
    # 走生产适配层的本地 Registry，不拼接 Windows file:// URI 或使用旧 RefResolver。
    ran, errors = jsonschema_validate(data, schema_doc, schemas_dir=CONTRACTS / "schemas")
    assert ran, f"jsonschema 未执行: {errors}"
    assert not errors, f"{fixture} 不符合 {schema}: {errors}"


def test_all_fixtures_are_covered():
    """fixtures 目录里不该有没人校验的孤儿文件。"""
    present = {path.name for path in (CONTRACTS / "fixtures").glob("*.json")}
    missing = present - set(FIXTURE_SCHEMAS)
    assert not missing, f"这些 fixture 没有对应 Schema 校验: {sorted(missing)}"
