"""Tier 1 Feature Coverage: F01 (Baseline/Hygiene), F02 (Content Tooling), F03 (C01-v4)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from fixtures.app_harness import ApiClient
from fixtures.capability import check_git_baseline_cleanliness
from fixtures.pg_harness import IsolatedPostgres
from fixtures.receipt_tamper import compute_jcs_sha256
from tier1_feature_coverage import (
    BOUND_C01_CRITERIA,
    SAMPLE_TEXT_ANSWERS,
    create_session,
    get_scenario_detail,
    play_text_turn,
    register_and_consent,
    submit_and_wait_report,
)

_MIGRATION_PREFIX_RE = re.compile(r"^(\d{4})_.*\.py$")
_VERSION_HEAD_RE = re.compile(r"迁移\s*head\s*[`'\"]?(\d{4})[`'\"]?")


# ---------------------------------------------------------------------------
# F01: Root Workspace Cleanup & .gitignore Alignment
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.requires_capability("has_git_baseline")
def test_t1_f01_01_clean_git_initial_baseline(repo_root: Path) -> None:
    """T1-F01-01: Clean Git initial baseline on main with empty porcelain status."""
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    assert head.returncode == 0, f"git rev-parse HEAD failed: {head.stderr}"
    sha = head.stdout.strip()
    assert re.fullmatch(r"[0-9a-f]{40}", sha), f"Expected 40-char commit SHA, got {sha!r}"

    branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    assert branch.returncode == 0
    assert branch.stdout.strip() == "main"

    ok, reason, _untracked = check_git_baseline_cleanliness(repo_root)
    assert ok, reason


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.baseline
def test_t1_f01_02_root_temp_artifacts_absent(repo_root: Path) -> None:
    """T1-F01-02: Temporary probe/test/log artifacts are absent from repository root."""
    dirty_patterns = (
        ".write-probe*",
        "pip-unpack-*",
        "pytest-of-*",
        "debug.log",
        "career-sim-tests",
        ".pytest-scratch",
        "tmp*",
        "pytest-cache-files-*",
    )
    found: list[str] = []
    for pattern in dirty_patterns:
        found.extend(p.name for p in repo_root.glob(pattern))
    assert found == [], f"Unexpected temporary artifacts in repo root: {found}"


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.baseline
def test_t1_f01_03_continuity_and_bat_archived_disabled(repo_root: Path) -> None:
    """T1-F01-03: Continuity scripts and root .bat auto-advance scripts are archived/disabled."""
    root_bats = [p.name for p in repo_root.glob("*.bat")]
    assert root_bats == [], f"Unexpected root .bat scripts: {root_bats}"
    assert not (repo_root / "tools" / "claude-continuity").exists()
    assert (repo_root / "docs" / "archive" / "claude-continuity").is_dir()

    settings_local = repo_root / ".claude" / "settings.local.json"
    if settings_local.is_file():
        parsed = json.loads(settings_local.read_text(encoding="utf-8"))
        assert "hooks" not in parsed or not parsed["hooks"], f"Active hooks found in {settings_local}: {parsed}"


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.baseline
@pytest.mark.requires_capability("has_root_cleanup")
def test_t1_f01_04_version_md_synced_to_alembic_head(repo_root: Path) -> None:
    """T1-F01-04: VERSION.md migration head matches Alembic migrations/versions/ head."""
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    versions_dir = repo_root / "services" / "platform" / "migrations" / "versions"
    prefixes = sorted(
        m.group(1)
        for p in versions_dir.iterdir()
        if p.is_file() and (m := _MIGRATION_PREFIX_RE.match(p.name))
    )
    assert prefixes, "No migration files found in services/platform/migrations/versions/"
    highest_prefix = prefixes[-1]

    alembic_cfg = Config(str(repo_root / "services" / "platform" / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(repo_root / "services" / "platform" / "migrations"))
    heads = ScriptDirectory.from_config(alembic_cfg).get_heads()
    assert len(heads) == 1, f"Expected single Alembic head, got {heads}"
    assert heads[0].startswith(highest_prefix), f"Alembic head {heads[0]!r} != {highest_prefix!r}"

    version_text = (repo_root / "VERSION.md").read_text(encoding="utf-8")
    matches = _VERSION_HEAD_RE.findall(version_text)
    assert matches, "VERSION.md does not declare migration head"
    assert all(m == highest_prefix for m in matches), (
        f"VERSION.md head references {matches} != Alembic head {highest_prefix}"
    )


@pytest.mark.tier1
@pytest.mark.feature("F01")
@pytest.mark.baseline
def test_t1_f01_05_gitignore_ignores_transient_patterns(repo_root: Path) -> None:
    """T1-F01-05: .gitignore ignores transient pytest/pip/cache/env patterns cleanly."""
    patterns = (
        "pytest-of-test/",
        ".pytest_cache/",
        "__pycache__/",
        ".mypy_cache/",
        ".ruff_cache/",
        ".env",
        "debug.log",
        ".pytest-scratch/",
        "career-sim-tests/",
        "pip-unpack-test/",
    )
    for pat in patterns:
        proc = subprocess.run(
            ["git", "check-ignore", "--no-index", "-q", pat],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
            check=False,
        )
        assert proc.returncode == 0, f".gitignore did not ignore transient pattern {pat!r}"


# ---------------------------------------------------------------------------
# F02: validate_content.py Optimization & Validation Suite
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t1_f02_01_content_positive_validation_passes(repo_root: Path) -> None:
    """T1-F02-01: Positive content validation passes schema, digest, business, sample, and role checks."""
    proc = subprocess.run(
        [sys.executable, str(repo_root / "content" / "tools" / "validate_content.py")],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"validate_content.py failed:\n{proc.stdout}\n{proc.stderr}"
    assert "全部通过" in proc.stdout
    assert "FAIL" not in proc.stdout
    for expected_token in ("Schema", "digest", "业务校验", "样例", "按角色计数"):
        assert expected_token in proc.stdout, f"Missing check line for {expected_token!r}:\n{proc.stdout}"


@pytest.mark.tier1
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t1_f02_02_self_test_check_fixture_under_10s(repo_root: Path) -> None:
    """T1-F02-02: validate_content.py --self-test --check-fixture passes in < 10.0s."""
    start = time.monotonic()
    proc = subprocess.run(
        [
            sys.executable,
            str(repo_root / "content" / "tools" / "validate_content.py"),
            "--self-test",
            "--check-fixture",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    elapsed = time.monotonic() - start
    assert proc.returncode == 0, f"--self-test --check-fixture failed:\n{proc.stdout}\n{proc.stderr}"
    assert elapsed < 10.0, f"validate_content.py --self-test --check-fixture took {elapsed:.2f}s (>= 10.0s)"
    assert "完全一致" in proc.stdout
    assert "按预期报错" in proc.stdout
    assert "FAIL" not in proc.stdout


@pytest.mark.tier1
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t1_f02_03_negative_self_test_covers_all_cases(repo_root: Path) -> None:
    """T1-F02-03: validate_content.py --negative detects every case in content/negative/cases.json."""
    cases_data = json.loads((repo_root / "content" / "negative" / "cases.json").read_text(encoding="utf-8"))
    cases = cases_data if isinstance(cases_data, list) else cases_data.get("cases", [])
    assert len(cases) >= 42, f"Expected >= 42 negative cases, got {len(cases)}"

    proc = subprocess.run(
        [sys.executable, str(repo_root / "content" / "tools" / "validate_content.py"), "--negative"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"--negative failed:\n{proc.stdout}\n{proc.stderr}"
    for case in cases:
        cid = str(case["case"])
        expected_line = f"ok  content: 负例 {cid} 按预期报错"
        assert expected_line in proc.stdout, f"Missing expected negative output: {expected_line!r}"


@pytest.mark.tier1
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t1_f02_04_contracts_validator_passes(repo_root: Path) -> None:
    """T1-F02-04: contracts/tools/validate_contracts.py passes all checks with 0 failures."""
    proc = subprocess.run(
        [sys.executable, str(repo_root / "contracts" / "tools" / "validate_contracts.py")],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"validate_contracts.py failed:\n{proc.stdout}\n{proc.stderr}"
    assert "0 项失败" in proc.stdout
    assert "全部通过" in proc.stdout


@pytest.mark.tier1
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t1_f02_05_content_unittest_suite_passes(repo_root: Path) -> None:
    """T1-F02-05: content/tests unittest suite passes with platform src and .deps on PYTHONPATH."""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(repo_root / "services" / "platform" / "src"),
            str(repo_root / "services" / "platform" / ".deps"),
        ]
    )
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", "discover", "-s", "content/tests", "-p", "test_*.py"],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    combined = f"{proc.stdout}\n{proc.stderr}"
    assert proc.returncode == 0, f"content/tests unittest failed:\n{combined}"
    m = re.search(r"Ran\s+(\d+)\s+tests?", combined)
    assert m is not None and int(m.group(1)) >= 200, f"Unexpected test count in:\n{combined}"
    assert combined.strip().endswith("OK"), f"Expected OK summary:\n{combined}"


# ---------------------------------------------------------------------------
# F03: C01-v4 Official Release & Golden/Mock Sync
# ---------------------------------------------------------------------------


def _assemble_release_pack(manifest_path: Path) -> dict[str, Any]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    parts = raw.get("parts") or {}
    content = {
        kind: json.loads((manifest_path.parent / rel).read_text(encoding="utf-8"))
        for kind, rel in parts.items()
    }
    assembled = {k: v for k, v in raw.items() if k != "parts"}
    assembled["content"] = content
    return assembled


@pytest.mark.tier1
@pytest.mark.feature("F03")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f03_01_c01_v4_published_and_matches_golden(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F03-01: C01-v4 is published in content/c01/, matches golden fixture, and is served by API."""
    catalog = json.loads((repo_root / "content" / "catalog.json").read_text(encoding="utf-8"))
    c01_entry = next((p for p in catalog["packs"] if p.get("stableKey") == "c01"), None)
    assert c01_entry is not None and c01_entry.get("status") == "published"

    release_manifest_path = repo_root / "content" / "c01" / "release.c01.json"
    release_manifest = json.loads(release_manifest_path.read_text(encoding="utf-8"))
    golden = json.loads((repo_root / "contracts" / "fixtures" / "c01-release-pack.json").read_text(encoding="utf-8"))

    assert release_manifest["scenarioVersion"] == 4
    assert release_manifest["releaseStatus"] == "published"
    assert release_manifest["releaseId"] == golden["releaseId"]
    assert release_manifest["digest"] == golden["digest"]

    assembled = _assemble_release_pack(release_manifest_path)
    assert assembled["content"] == golden["content"]
    assert f"sha256:{compute_jcs_sha256(assembled['content'])}" == release_manifest["digest"]

    db_url = pg_instance.create_database(f"f03_01_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f03_01")

    detail = get_scenario_detail(client, "c01")
    assert detail["releaseId"] == release_manifest["releaseId"]
    assert detail["scenarioStableKey"] == "c01"
    serialized = json.dumps(detail, ensure_ascii=False)
    assert "hiddenReferences" not in serialized
    assert "ref.remedy-completeness" not in serialized


@pytest.mark.tier1
@pytest.mark.feature("F03")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f03_02_client_manager_wang_perspective(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F03-02: C01-v4 opening and all 8 MockActor replies maintain client Manager Wang perspective."""
    db_url = pg_instance.create_database(f"f03_02_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f03_02", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"])
    opening_text = sess["opening"]["roleText"]
    assert "王经理" in opening_text
    for forbidden in ("小李", "我是交付方", "我们交付"):
        assert forbidden not in opening_text

    rev = int(sess["revision"])
    for idx in range(8):
        turn_detail, rev = play_text_turn(client, sess["sessionId"], rev, SAMPLE_TEXT_ANSWERS[idx])
        role_utts = [u for u in turn_detail["utterances"] if u["role"] == "role"]
        assert len(role_utts) == 1
        role_text = role_utts[0]["text"]
        for forbidden in ("小李", "我是交付方", "我们交付"):
            assert forbidden not in role_text, f"Turn {idx + 1} leaked delivery perspective: {role_text}"


@pytest.mark.tier1
@pytest.mark.feature("F03")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f03_03_c01_v4_main_path_8_turns_and_11_criteria(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F03-03: C01-v4 8-turn main path traverses all 4 phases and reaches all 11 bound indicators."""
    scenario_doc = json.loads((repo_root / "content" / "c01" / "scenario.c01.v4.json").read_text(encoding="utf-8"))
    expects_by_probe: dict[str, list[str]] = {}
    for ph in scenario_doc["phases"]:
        for pr in ph["probes"]:
            expects_by_probe[pr["probeKey"]] = list(pr["expects"])

    db_url = pg_instance.create_database(f"f03_03_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f03_03", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"])
    rev = int(sess["revision"])

    observed_phases: list[str] = []
    observed_probes: list[str | None] = []
    for idx in range(8):
        turn_detail, rev = play_text_turn(client, sess["sessionId"], rev, SAMPLE_TEXT_ANSWERS[idx])
        observed_phases.append(turn_detail["phaseCode"])
        observed_probes.append(turn_detail["question"].get("probeKey"))

    assert observed_phases == [
        "impact_ack",
        "impact_ack",
        "impact_ack",
        "deadline_probe",
        "options_compare",
        "options_compare",
        "options_compare",
        "next_update",
    ]
    assert observed_probes == [
        None,
        "probe.impact.scope",
        "probe.impact.constraint",
        "probe.deadline.hard",
        "probe.options.compare",
        "probe.options.owner",
        "probe.options.evidence",
        "probe.update.cadence",
    ]

    reached_criteria = {
        crit
        for pk in observed_probes
        if pk is not None
        for crit in expects_by_probe.get(pk, [])
    }
    assert reached_criteria == BOUND_C01_CRITERIA


@pytest.mark.tier1
@pytest.mark.feature("F03")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f03_04_prewritten_fact_disclosure_timing(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F03-04: Prewritten fact fact.core-trial-friday is withheld in impact_ack and disclosed in deadline_probe."""
    db_url = pg_instance.create_database(f"f03_04_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f03_04", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"])
    rev = int(sess["revision"])

    for idx in range(3):
        turn_detail, rev = play_text_turn(client, sess["sessionId"], rev, SAMPLE_TEXT_ANSWERS[idx])
        assert turn_detail["phaseCode"] == "impact_ack"
        assert "周五能先用上核心流程" not in turn_detail["question"]["text"]
        role_text = next(u["text"] for u in turn_detail["utterances"] if u["role"] == "role")
        if idx < 2:
            assert "周五能先用上核心流程" not in role_text, f"Leaked prewritten fact in turn {idx + 1}: {role_text}"

    # The third answer finishes impact_ack. The next question is now visible, before answering it.
    st, _, live = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
    assert st == 200 and live["phaseCode"] == "deadline_probe"
    assert "周五能先用上核心流程" in live["nextQuestion"]["text"] == role_text

    turn4, rev = play_text_turn(client, sess["sessionId"], rev, SAMPLE_TEXT_ANSWERS[3])
    assert turn4["phaseCode"] == "deadline_probe"
    assert turn4["question"]["text"] == live["nextQuestion"]["text"]


@pytest.mark.tier1
@pytest.mark.feature("F03")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f03_05_c01_v4_full_scoring_mock_judge(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F03-05: Submitting an 8-turn C01-v4 session produces REPORT_READY with quality=complete and 11 observed criteria."""
    db_url = pg_instance.create_database(f"f03_05_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f03_05", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"])
    rev = int(sess["revision"])
    for idx in range(8):
        _, rev = play_text_turn(client, sess["sessionId"], rev, SAMPLE_TEXT_ANSWERS[idx])

    report = submit_and_wait_report(client, sess["sessionId"], rev)
    assert report["state"] == "REPORT_READY"
    assert report["quality"] == "complete"
    assert isinstance(report["overallScore"], (int, float))
    assert 0.0 <= float(report["overallScore"]) <= 100.0
    assert len(report["dimensions"]) == 6
    for dim in report["dimensions"]:
        assert dim["status"] == "observed"
        assert isinstance(dim["score"], (int, float)) and 0.0 <= float(dim["score"]) <= 100.0
    assert len(report["criteria"]) == 11
    assert all(c["status"] == "observed" for c in report["criteria"])
    assert report["coverage"]["boundCriteria"] == 11
    assert report["coverage"]["observedCriteria"] == 11
