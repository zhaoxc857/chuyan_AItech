"""Tier 2 Boundary & Corner Cases: F01 (Baseline Hygiene), F02 (Content Validator), F03 (C01-v4 Boundaries)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

from fixtures.app_harness import ApiClient
from fixtures.pg_harness import IsolatedPostgres
from fixtures.receipt_tamper import compute_jcs_sha256
from stubs.openai_stub import OpenAIStubServer
from tier2_boundary_corner import (
    SAMPLE_TEXT_ANSWERS,
    assemble_pack_content,
    cleanup_byok_slots,
    create_session,
    get_scenario_detail,
    play_text_turn,
    put_byok_slot,
    register_with_consents,
    submit_and_poll_report,
)

_MIGRATION_PREFIX_RE = re.compile(r"^(\d{4})_.*\.py$")
_VERSION_HEAD_RE = re.compile(r"迁移\s*head\s*[`'\"]?(\d{4})[`'\"]?")


def _copy_content_and_contracts(repo_root: Path, dest: Path) -> None:
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache")
    shutil.copytree(repo_root / "content", dest / "content", ignore=ignore)
    shutil.copytree(repo_root / "contracts", dest / "contracts", ignore=ignore)


def _run_temp_validate_content(tmp_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(tmp_root / "content" / "tools" / "validate_content.py"), *args],
        cwd=tmp_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def _assert_version_head_synced(version_text: str, latest_migration_rev: str) -> None:
    matches = _VERSION_HEAD_RE.findall(version_text)
    if not latest_migration_rev or not matches or any(m != latest_migration_rev for m in matches):
        raise AssertionError(f"VERSION.md head {matches!r} != migration head {latest_migration_rev!r}")


# ---------------------------------------------------------------------------
# F01: Root Workspace Cleanup & .gitignore Alignment (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F01")
@pytest.mark.baseline
def test_t2_f01_01_no_tracked_secrets(repo_root: Path) -> None:
    """T2-F01-01: Git index contains zero tracked .env, key, certificate, or credential files."""
    head = subprocess.run(
        ["git", "rev-parse", "--verify", "HEAD"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert head.returncode == 0, f"HEAD unresolved: {head.stderr}"

    tracked = subprocess.run(
        [
            "git",
            "ls-files",
            "--",
            ".env",
            ".env.*",
            "*.pem",
            "*.key",
            "*credentials*",
            "*secret*",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    assert tracked.returncode == 0, tracked.stderr
    leaked = [
        line.strip()
        for line in tracked.stdout.splitlines()
        if line.strip()
        and not line.strip().endswith((".env.example", ".py", ".md"))
    ]
    assert leaked == [], f"Unexpected tracked secret/env files: {leaked}"


@pytest.mark.tier2
@pytest.mark.feature("F01")
@pytest.mark.baseline
def test_t2_f01_02_version_md_matches_alembic_head(repo_root: Path) -> None:
    """T2-F01-02: VERSION.md migration head matches highest migration prefix and rejects drift."""
    versions_dir = repo_root / "services" / "platform" / "migrations" / "versions"
    prefixes = sorted(
        m.group(1)
        for p in versions_dir.iterdir()
        if p.is_file() and (m := _MIGRATION_PREFIX_RE.match(p.name))
    )
    assert prefixes, "No Alembic migration files found"
    latest_rev = prefixes[-1]

    version_text = (repo_root / "VERSION.md").read_text(encoding="utf-8")
    head_matches = _VERSION_HEAD_RE.findall(version_text)
    assert len(head_matches) >= 1, "VERSION.md lacks migration head declaration"
    _assert_version_head_synced(version_text, latest_rev)

    # Boundary check: synthetic drift (e.g., stale 0004) must fail detection
    stale_rev = "0004" if latest_rev != "0004" else "0003"
    with pytest.raises(AssertionError):
        _assert_version_head_synced(f"迁移 head `{stale_rev}`", latest_rev)


@pytest.mark.tier2
@pytest.mark.feature("F01")
@pytest.mark.baseline
def test_t2_f01_03_no_temp_artifacts_and_gitignore_rules(repo_root: Path) -> None:
    """T2-F01-03: Repo root is free of temp artifacts and .gitignore ignores all transient scratch patterns."""
    dirty_globs = (
        ".write-probe*",
        "pip-unpack-*",
        "pytest-of-*",
        "debug.log",
        "career-sim-tests",
        ".pytest-scratch",
    )
    found: list[str] = []
    for pat in dirty_globs:
        found.extend(p.name for p in repo_root.glob(pat))
    assert found == [], f"Unexpected temporary artifacts in repo root: {found}"

    probe_paths = [
        "pytest-of-test/x",
        "pip-unpack-test/x",
        ".write-probe-backend",
        "debug.log",
        ".pytest_cache/v",
        "__pycache__/x.pyc",
        "services/platform/.deps/x",
        ".env",
    ]
    proc = subprocess.run(
        ["git", "check-ignore", "--no-index", "--stdin"],
        cwd=repo_root,
        input=("\n".join(probe_paths) + "\n").encode("utf-8"),
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, f"git check-ignore failed: {proc.stderr.decode('utf-8', errors='replace')}"
    ignored = {
        line.strip().strip('"').rstrip("/")
        for line in proc.stdout.decode("utf-8", errors="replace").splitlines()
        if line.strip()
    }
    for p in probe_paths:
        assert p in ignored, f".gitignore failed to match transient path {p!r}; got {sorted(ignored)}"


@pytest.mark.tier2
@pytest.mark.feature("F01")
@pytest.mark.baseline
def test_t2_f01_04_continuity_and_bat_automation_disabled(repo_root: Path) -> None:
    """T2-F01-04: Root .bat runners and active tools/claude-continuity automation are absent/disabled."""
    root_bats = [p.name for p in repo_root.glob("*.bat")]
    assert root_bats == [], f"Unexpected root .bat files: {root_bats}"

    continuity_dir = repo_root / "tools" / "claude-continuity"
    if continuity_dir.exists():
        active_runners = [p.name for p in continuity_dir.glob("*.py")] + [p.name for p in continuity_dir.glob("*.bat")]
        assert active_runners == [], f"Active continuity runners left in {continuity_dir}: {active_runners}"

    settings_local = repo_root / ".claude" / "settings.local.json"
    if settings_local.is_file():
        parsed = json.loads(settings_local.read_text(encoding="utf-8"))
        assert not parsed.get("hooks"), f"Active hooks remain in {settings_local}"
        ig = subprocess.run(
            ["git", "check-ignore", "--no-index", "-q", ".claude/settings.local.json"],
            cwd=repo_root,
            capture_output=True,
            timeout=5,
            check=False,
        )
        assert ig.returncode == 0, ".claude/settings.local.json is not ignored by Git"


@pytest.mark.tier2
@pytest.mark.feature("F01")
@pytest.mark.baseline
def test_t2_f01_05_large_binaries_and_pg_cache_excluded(repo_root: Path) -> None:
    """T2-F01-05: Large PG archives, PyInstaller dists, and Windows installers are excluded from Git tracking."""
    proc = subprocess.run(
        [
            "git",
            "ls-files",
            "--",
            "services/platform/packaging/cache",
            "services/platform/packaging/dist",
            "*.zip",
            "*.exe",
            "*.msi",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "", f"Large binary/cache files tracked in Git:\n{proc.stdout}"


# ---------------------------------------------------------------------------
# F02: validate_content.py Optimization & Negative Coverage (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t2_f02_01_negative_cases_count_and_full_detection(repo_root: Path) -> None:
    """T2-F02-01: validate_content.py --negative detects 100% of >=42 declared negative cases without regressions."""
    raw = json.loads((repo_root / "content" / "negative" / "cases.json").read_text(encoding="utf-8"))
    cases = raw if isinstance(raw, list) else raw.get("cases", [])
    assert len(cases) >= 42, f"Expected >= 42 negative cases, found {len(cases)}"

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
    assert proc.returncode == 0, f"--negative exited {proc.returncode}:\n{proc.stdout}\n{proc.stderr}"
    assert "FAIL " not in proc.stdout
    ok_lines = [line for line in proc.stdout.splitlines() if "按预期报错" in line]
    assert len(ok_lines) == len(cases), f"Expected {len(cases)} ok lines, got {len(ok_lines)}"
    for case in cases:
        cid = str(case["case"])
        assert f"负例 {cid} 按预期报错" in proc.stdout, f"Missing negative case {cid!r}"


@pytest.mark.tier2
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t2_f02_02_tampered_pack_digest_rejected(repo_root: Path, tmp_path: Path) -> None:
    """T2-F02-02: Mutating 1 field in temp copy scenario without updating JCS digest fails validation."""
    _copy_content_and_contracts(repo_root, tmp_path)
    scen_path = tmp_path / "content" / "c01" / "scenario.c01.v4.json"
    scen = json.loads(scen_path.read_text(encoding="utf-8"))
    scen["title"] = str(scen["title"]) + "（篡改）"
    scen_path.write_text(json.dumps(scen, ensure_ascii=False, indent=2), encoding="utf-8")

    proc = _run_temp_validate_content(tmp_path)
    assert proc.returncode == 1, f"Expected exit 1 on digest tamper, got {proc.returncode}:\n{proc.stdout}"
    assert "digest 不一致" in proc.stdout
    assert "FAIL" in proc.stdout


@pytest.mark.tier2
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t2_f02_03_hidden_reference_leak_rejected(repo_root: Path, tmp_path: Path) -> None:
    """T2-F02-03: Leaking hiddenReferences summary into scenario publicConstraints fails hidden-ref isolation."""
    _copy_content_and_contracts(repo_root, tmp_path)
    manifest_path = tmp_path / "content" / "c01" / "release.c01.json"
    scen_path = tmp_path / "content" / "c01" / "scenario.c01.v4.json"

    scen = json.loads(scen_path.read_text(encoding="utf-8"))
    hidden_summary = str(scen["hiddenReferences"][0]["summary"])
    scen["publicConstraints"].append(hidden_summary)
    scen_path.write_text(json.dumps(scen, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["digest"] = "sha256:" + compute_jcs_sha256(assemble_pack_content(manifest_path))
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    proc = _run_temp_validate_content(tmp_path)
    assert proc.returncode == 1, f"Expected exit 1 on hidden reference leak:\n{proc.stdout}"
    assert "隐藏判据" in proc.stdout and "出现在公开字段中" in proc.stdout


@pytest.mark.tier2
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t2_f02_04_dead_phase_and_invalid_bounds_rejected(repo_root: Path, tmp_path: Path) -> None:
    """T2-F02-04: Removing fallbackAfterTurns and skipping phases produces dead-branch & unreachable-phase errors."""
    _copy_content_and_contracts(repo_root, tmp_path)
    manifest_path = tmp_path / "content" / "c01" / "release.c01.json"
    scen_path = tmp_path / "content" / "c01" / "scenario.c01.v4.json"

    scen = json.loads(scen_path.read_text(encoding="utf-8"))
    scen["phases"][1]["advance"].pop("fallbackAfterTurns", None)
    scen["phases"][0]["advance"]["to"] = "next_update"
    scen_path.write_text(json.dumps(scen, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["digest"] = "sha256:" + compute_jcs_sha256(assemble_pack_content(manifest_path))
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    proc = _run_temp_validate_content(tmp_path)
    assert proc.returncode == 1, f"Expected exit 1 on dead phase / invalid bounds:\n{proc.stdout}"
    assert "fallbackAfterTurns 小于 minTurns" in proc.stdout
    assert "存在从开场不可达的阶段" in proc.stdout


@pytest.mark.tier2
@pytest.mark.feature("F02")
@pytest.mark.baseline
def test_t2_f02_05_content_unit_tests_and_duplicate_id_negatives(repo_root: Path) -> None:
    """T2-F02-05: content/tests unittest suite passes and boundary duplicate-ID negative cases fail cleanly."""
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(repo_root / "services" / "platform" / "src"),
            str(repo_root / "services" / "platform" / ".deps"),
        ]
    )
    ut = subprocess.run(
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
    combined = f"{ut.stdout}\n{ut.stderr}"
    assert ut.returncode == 0, f"content/tests failed:\n{combined}"
    assert combined.strip().endswith("OK"), combined

    neg = subprocess.run(
        [sys.executable, str(repo_root / "content" / "tools" / "validate_content.py"), "--negative"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert neg.returncode == 0, neg.stderr
    for case_id in (
        "sample_duplicate_utterance_identity",
        "sample_duplicate_segment_identity",
        "sample_criteria_container_null",
        "sample_criteria_container_single_object",
    ):
        assert f"负例 {case_id} 按预期报错" in neg.stdout, f"Missing boundary case {case_id!r}"


# ---------------------------------------------------------------------------
# F03: C01-v4 Official Release & Golden/Mock Sync (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F03")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f03_01_turn_9_rejected_after_max_completed_turns(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F03-01: Posting a 9th turn on C01-v4 (maxCompletedTurns=8) is rejected 409 while submit stays allowed."""
    db_url = pg_instance.create_database(f"t2_f03_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0301", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"])
    rev = int(sess["revision"])
    for idx in range(8):
        _, rev = play_text_turn(client, sess["sessionId"], rev, SAMPLE_TEXT_ANSWERS[idx])

    gs, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
    assert gs == 200
    assert sd["progress"]["completedTurns"] == 8
    assert sd["progress"]["maxCompletedTurns"] == 8
    assert "submit" in (sd.get("allowedActions") or [])

    st9, _, err9 = client.write(
        "POST",
        f"/api/v1/sessions/{sess['sessionId']}/turns",
        {"modality": "text", "text": "第九轮尝试补充作答，应当被上限拦截。"},
        if_match=rev,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st9 == 409 and isinstance(err9, dict)
    assert err9["code"] in {"SUBMIT_NOT_ALLOWED", "SESSION_NOT_OPEN"}

    sub_st, _, _ = client.write(
        "POST",
        f"/api/v1/sessions/{sess['sessionId']}/submit",
        {},
        if_match=rev,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert sub_st == 202


@pytest.mark.tier2
@pytest.mark.feature("F03")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
def test_t2_f03_02_early_submit_turn_1_insufficient_coverage(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F03-02: Early submit at 1 turn with rejected required criterion sets insufficientCoverage=True."""
    db_url = pg_instance.create_database(f"t2_f03_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0302", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f03")
    openai_stub.set_judge_mode("quote_not_in_segment", model="judge-f03")

    try:
        st_a, _, _ = put_byok_slot(
            client, "actor", base_url=openai_stub.base_url, model_id="actor-f03", api_key="sk-f03-111"
        )
        st_j, _, _ = put_byok_slot(
            client, "judge", base_url=openai_stub.base_url, model_id="judge-f03", copy_key_from_slot="actor"
        )
        assert st_a == 200 and st_j == 200

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        _, report = submit_and_poll_report(client, sess["sessionId"], rev)
        assert report is not None
        cov = report["coverage"]
        assert cov["completedTurns"] == 1
        assert cov["requiredObservedCriteria"] < cov["requiredCriteria"]
        assert cov["insufficientCoverage"] is True
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F03")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
def test_t2_f03_03_early_submit_turn_4_boundary_not_insufficient(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F03-03: Submit at exact 4-turn boundary (4*2 == 8) with missing required criterion sets insufficientCoverage=False."""
    db_url = pg_instance.create_database(f"t2_f03_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0303", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f03")
    openai_stub.set_judge_mode("quote_not_in_segment", model="judge-f03")

    try:
        st_a, _, _ = put_byok_slot(
            client, "actor", base_url=openai_stub.base_url, model_id="actor-f03", api_key="sk-f03-222"
        )
        st_j, _, _ = put_byok_slot(
            client, "judge", base_url=openai_stub.base_url, model_id="judge-f03", copy_key_from_slot="actor"
        )
        assert st_a == 200 and st_j == 200

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        rev = int(sess["revision"])
        for idx in range(4):
            _, rev = play_text_turn(client, sess["sessionId"], rev, SAMPLE_TEXT_ANSWERS[idx])

        _, report = submit_and_poll_report(client, sess["sessionId"], rev)
        assert report is not None
        cov = report["coverage"]
        assert cov["completedTurns"] == 4
        assert cov["requiredObservedCriteria"] < cov["requiredCriteria"]
        assert cov["insufficientCoverage"] is False
        assert report["quality"] in {"partial", "insufficient"}
        assert report["overallScore"] is None
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F03")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
def test_t2_f03_04_actor_fault_injection_script_fallback_client_voice(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F03-04: Actor invalid_json and hidden-ref leak degrade to script_fallback in client Manager Wang voice."""
    scen = json.loads((repo_root / "content" / "c01" / "scenario.c01.v4.json").read_text(encoding="utf-8"))
    hidden_summary = str(scen["hiddenReferences"][0]["summary"])
    fallback_impact = str(
        next(p["text"] for p in scen["fallbackProbes"] if p["phaseCode"] == "impact_ack")
    )

    db_url = pg_instance.create_database(f"t2_f03_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0304", "training_notice", "text_egress")

    openai_stub.set_actor_mode(
        "healthy",
        model="actor-f03",
        queue=["invalid_json", "leak_hidden_ref"],
        hidden_leak_text=hidden_summary,
    )
    openai_stub.set_judge_mode("healthy", model="judge-f03")

    try:
        st_a, _, _ = put_byok_slot(
            client, "actor", base_url=openai_stub.base_url, model_id="actor-f03", api_key="sk-f03-333"
        )
        st_j, _, _ = put_byok_slot(
            client, "judge", base_url=openai_stub.base_url, model_id="judge-f03", copy_key_from_slot="actor"
        )
        assert st_a == 200 and st_j == 200

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        rev = int(sess["revision"])
        for idx in range(2):
            turn_detail, rev = play_text_turn(client, sess["sessionId"], rev, SAMPLE_TEXT_ANSWERS[idx])
            assert turn_detail["state"] == "COMPLETE"
            assert turn_detail["roleMode"] == "script_fallback"
            role_utt = next(u for u in turn_detail["utterances"] if u["role"] == "role")
            # 首次使用固定话术。若下一轮再次降级，必须切回同阶段未问过的发布题文。
            first_probe = next(p for p in scen["phases"] if p["code"] == "impact_ack")["probes"][0]
            assert role_utt["text"] == (fallback_impact if idx == 0 else first_probe["text"])
            if idx == 1:
                assert turn_detail["question"]["text"] == fallback_impact
                assert role_utt["text"] != fallback_impact
            assert hidden_summary not in json.dumps(turn_detail, ensure_ascii=False)

        _, _, sess_after = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
        assert hidden_summary not in json.dumps(sess_after, ensure_ascii=False)
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F03")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f03_05_retired_c01_v3_rejects_new_session_keeps_old_report(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-F03-05: Superseded C01-v3 releaseId rejects new session creation (409 RELEASE_CHANGED) while preserving old v3 report."""
    db_url = pg_instance.create_database(f"t2_f03_05_{uuid.uuid4().hex[:8]}", migrate=True, seed_mode=None)

    c01_dir = repo_root / "content" / "c01"
    v4_manifest = json.loads((c01_dir / "release.c01.json").read_text(encoding="utf-8"))
    v3_release_id = "33333333-3333-4333-8333-333333333333"
    v3_content = {
        "role": json.loads((c01_dir / v4_manifest["parts"]["role"]).read_text(encoding="utf-8")),
        "scenario": json.loads((c01_dir / "scenario.c01.v3.json").read_text(encoding="utf-8")),
        "rubric": json.loads((c01_dir / "rubric.c01-rubric.v3.json").read_text(encoding="utf-8")),
        "prompt": json.loads((c01_dir / v4_manifest["parts"]["prompt"]).read_text(encoding="utf-8")),
        "scorerPolicy": json.loads((c01_dir / v4_manifest["parts"]["scorerPolicy"]).read_text(encoding="utf-8")),
    }
    v3_pack = {k: v for k, v in v4_manifest.items() if k != "parts"}
    v3_pack["releaseId"] = v3_release_id
    v3_pack["scenarioVersion"] = 3
    v3_pack["rubricVersion"] = 3
    v3_pack["publishedAt"] = "2026-11-21T00:00:00Z"
    v3_pack["contentRefs"] = [
        {**ref, "version": 3} if ref.get("kind") in ("scenario", "rubric") else ref
        for ref in v4_manifest["contentRefs"]
    ]
    v3_pack["content"] = v3_content
    v3_pack["digest"] = "sha256:" + compute_jcs_sha256(v3_content)

    v3_pack_path = tmp_path / "c01_v3_pack.json"
    v3_pack_path.write_text(json.dumps(v3_pack, ensure_ascii=False, indent=2), encoding="utf-8")
    pg_instance.seed(pack_path=v3_pack_path, database_url=db_url)

    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0305", "training_notice", "text_egress")

    v3_detail = get_scenario_detail(client, "c01")
    assert v3_detail["releaseId"] == v3_release_id
    sess = create_session(client, "c01", v3_release_id)
    _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
    _, v3_report = submit_and_poll_report(client, sess["sessionId"], rev)
    assert v3_report is not None

    # Publish C01-v4 onto the same DB
    pg_instance.seed(pack_path=c01_dir / "release.c01.json", database_url=db_url)

    v4_detail = get_scenario_detail(client, "c01")
    assert v4_detail["releaseId"] == v4_manifest["releaseId"]

    st_old, _, err_old = client.write(
        "POST",
        "/api/v1/sessions",
        {"scenarioId": "c01", "releaseId": v3_release_id, "modality": "text"},
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_old == 409 and isinstance(err_old, dict)
    assert err_old["code"] == "RELEASE_CHANGED"

    rst, _, old_report = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")
    assert rst == 200 and isinstance(old_report, dict)
    assert old_report["reportId"] == v3_report["reportId"]
