"""Tier 2 Boundary & Corner Cases: F08 (22-Scenario Library) & F09 (Weak-Point -> Targeted Practice)."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest

from fixtures.app_harness import ApiClient
from fixtures.audio_fixtures import make_speech_wav
from fixtures.capability import has_capability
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
    poll_turn_state,
    put_byok_slot,
    register_with_consents,
    submit_and_poll_report,
)


def _copy_content_tree(repo_root: Path, dest_content: Path) -> None:
    shutil.copytree(
        repo_root / "content",
        dest_content,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache"),
    )


def _run_validate_on_temp_content(repo_root: Path, tmp_content: Path) -> subprocess.CompletedProcess[str]:
    tools_dir = str(repo_root / "content" / "tools")
    golden_pack = str(repo_root / "contracts" / "fixtures" / "c01-release-pack.json")
    code = (
        "import pathlib, sys\n"
        f"sys.path.insert(0, {tools_dir!r})\n"
        "import validate_content as vc\n"
        f"vc.ROOT = pathlib.Path({str(tmp_content)!r})\n"
        "vc.CATALOG_PATH = vc.ROOT / 'catalog.json'\n"
        "vc.NEGATIVE_PATH = vc.ROOT / 'negative' / 'cases.json'\n"
        f"vc.GOLDEN_PACK = pathlib.Path({golden_pack!r})\n"
        "raise SystemExit(vc.main([]))\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )


def _unbind_criterion_in_pack(pack_dir: Path, criterion_code: str) -> None:
    """Unbind a criterion inside a copied scenario directory and recompute its manifest JCS digest."""
    manifest_path = next(pack_dir.glob("release.*.json"))
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    parts = manifest["parts"]

    scen_path = pack_dir / parts["scenario"]
    scen = json.loads(scen_path.read_text(encoding="utf-8"))
    scen["criterionCandidates"] = [c for c in scen.get("criterionCandidates", []) if c != criterion_code]
    for phase in scen.get("phases", []):
        for probe in phase.get("probes", []):
            probe["expects"] = [c for c in probe.get("expects", []) if c != criterion_code]
    scen_path.write_text(json.dumps(scen, ensure_ascii=False, indent=2), encoding="utf-8")

    rubric_path = pack_dir / parts["rubric"]
    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    for dim in rubric.get("dimensions", []):
        dim["requiredMetrics"] = [c for c in dim.get("requiredMetrics", []) if c != criterion_code]
        for beh in dim.get("behaviors", []):
            if beh.get("code") == criterion_code:
                beh["bound"] = False
                beh["required"] = False
    rubric_path.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")

    manifest["digest"] = "sha256:" + compute_jcs_sha256(assemble_pack_content(manifest_path))
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")


# ---------------------------------------------------------------------------
# F08: 22-Scenario Content Library (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F08")
@pytest.mark.requires_capability("has_22_scenarios")
def test_t2_f08_01_form_a_missing_indicator_fails(repo_root: Path, tmp_path: Path) -> None:
    """T2-F08-01: Removing D3.2 binding across Form A (I01 + C01-v4) fails content validation."""
    tmp_content = tmp_path / "content"
    _copy_content_tree(repo_root, tmp_content)
    catalog = json.loads((tmp_content / "catalog.json").read_text(encoding="utf-8"))

    for key in ("i01", "c01"):
        entry = next(p for p in catalog["packs"] if p["stableKey"] == key)
        pack_dir = (tmp_content / entry["path"]).parent
        _unbind_criterion_in_pack(pack_dir, "D3.2")

    proc = _run_validate_on_temp_content(repo_root, tmp_content)
    assert proc.returncode == 1, f"Expected exit 1 when Form A misses D3.2:\n{proc.stdout}"
    assert "D3.2" in proc.stdout or "Form A" in proc.stdout or "FAIL" in proc.stdout


@pytest.mark.tier2
@pytest.mark.feature("F08")
@pytest.mark.requires_capability("has_22_scenarios")
def test_t2_f08_02_form_b_missing_indicator_fails(repo_root: Path, tmp_path: Path) -> None:
    """T2-F08-02: Removing D5.3 binding across Form B (I02 + P01) fails content validation."""
    tmp_content = tmp_path / "content"
    _copy_content_tree(repo_root, tmp_content)
    catalog = json.loads((tmp_content / "catalog.json").read_text(encoding="utf-8"))

    for key in ("i02", "p01"):
        entry = next(p for p in catalog["packs"] if p["stableKey"] == key)
        pack_dir = (tmp_content / entry["path"]).parent
        _unbind_criterion_in_pack(pack_dir, "D5.3")

    proc = _run_validate_on_temp_content(repo_root, tmp_content)
    assert proc.returncode == 1, f"Expected exit 1 when Form B misses D5.3:\n{proc.stdout}"
    assert "D5.3" in proc.stdout or "Form B" in proc.stdout or "FAIL" in proc.stdout


@pytest.mark.tier2
@pytest.mark.feature("F08")
@pytest.mark.requires_capability("has_22_scenarios")
def test_t2_f08_03_catalog_role_count_imbalance_rejected(repo_root: Path, tmp_path: Path) -> None:
    """T2-F08-03: Role count mismatch and 23rd extra pack in catalog.json are both rejected by validate_content.py."""
    # Case A: expectedRoleCounts["interviewer"] = 8 vs 9 actual
    tmp_a = tmp_path / "case_a" / "content"
    _copy_content_tree(repo_root, tmp_a)
    cat_a = json.loads((tmp_a / "catalog.json").read_text(encoding="utf-8"))
    cat_a["expectedRoleCounts"]["interviewer"] = 8
    (tmp_a / "catalog.json").write_text(json.dumps(cat_a, ensure_ascii=False, indent=2), encoding="utf-8")

    proc_a = _run_validate_on_temp_content(repo_root, tmp_a)
    assert proc_a.returncode == 1, proc_a.stdout
    assert "角色 interviewer 的任务数为 9，预期 8" in proc_a.stdout

    # Case B: 23 packs vs expectedTotalTasks=22
    tmp_b = tmp_path / "case_b" / "content"
    _copy_content_tree(repo_root, tmp_b)
    cat_b = json.loads((tmp_b / "catalog.json").read_text(encoding="utf-8"))
    extra_entry = dict(cat_b["packs"][0])
    extra_entry["stableKey"] = "extra-dup"
    cat_b["packs"].append(extra_entry)
    (tmp_b / "catalog.json").write_text(json.dumps(cat_b, ensure_ascii=False, indent=2), encoding="utf-8")

    proc_b = _run_validate_on_temp_content(repo_root, tmp_b)
    assert proc_b.returncode == 1, proc_b.stdout
    assert "任务总数为 23，预期 22" in proc_b.stdout


@pytest.mark.tier2
@pytest.mark.feature("F08")
@pytest.mark.baseline
def test_t2_f08_04_cross_task_indicator_bleed_rejected(repo_root: Path, tmp_path: Path) -> None:
    """T2-F08-04: Unbound criterion referenced in Pack B sample fails Pack B without bleeding from Pack A."""
    tmp_content = tmp_path / "content"
    _copy_content_tree(repo_root, tmp_content)

    pack_b_dir = tmp_content / "c01_b"
    shutil.copytree(tmp_content / "c01", pack_b_dir)

    manifest_path = pack_b_dir / "release.c01.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["stableKey"] = "c01-b"
    manifest["scenarioStableKey"] = "c01-b"
    manifest["releaseId"] = str(uuid.uuid4())
    for ref in manifest.get("contentRefs", []):
        if ref.get("kind") == "scenario":
            ref["stableKey"] = "c01-b"
        elif ref.get("kind") == "scorerPolicy":
            ref["stableKey"] = "c01-b-scorer-policy"

    scen_path = pack_b_dir / manifest["parts"]["scenario"]
    scen = json.loads(scen_path.read_text(encoding="utf-8"))
    scen["stableKey"] = "c01-b"
    scen_path.write_text(json.dumps(scen, ensure_ascii=False, indent=2), encoding="utf-8")

    rubric_path = pack_b_dir / manifest["parts"]["rubric"]
    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    rubric["appliesToScenarioStableKeys"] = list(dict.fromkeys([*rubric.get("appliesToScenarioStableKeys", []), "c01-b"]))
    rubric_path.write_text(json.dumps(rubric, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    # Unbind D1.1 in Pack B while keeping D1.1 inside Pack B's sample expected/judgeCandidate
    _unbind_criterion_in_pack(pack_b_dir, "D1.1")

    catalog_path = tmp_content / "catalog.json"
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["packs"].append(
        {
            "stableKey": "c01-b",
            "roleStableKey": "customer-liaison",
            "path": "c01_b/release.c01.json",
            "status": "published",
        }
    )
    catalog["expectedTotalTasks"] = len(catalog["packs"])
    role_counts = dict(catalog.get("expectedRoleCounts") or {})
    role_counts["customer-liaison"] = int(role_counts.get("customer-liaison", 0)) + 1
    catalog["expectedRoleCounts"] = role_counts
    catalog_path.write_text(json.dumps(catalog, ensure_ascii=False, indent=2), encoding="utf-8")

    proc = _run_validate_on_temp_content(repo_root, tmp_content)
    assert proc.returncode == 1, f"Expected exit 1 for Pack B unbound D1.1:\n{proc.stdout}"
    assert "c01_b/release.c01.json" in proc.stdout
    assert "D1.1" in proc.stdout


@pytest.mark.tier2
@pytest.mark.feature("F08")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f08_05_retired_scenario_rejects_new_session_preserves_old_report(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F08-05: Retiring a release blocks new session creation (409) and hides it from catalog while preserving old reports."""
    db_url = pg_instance.create_database(f"t2_f08_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0805", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    rel_id = str(detail["releaseId"])
    sess = create_session(client, "c01", rel_id)
    _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
    _, report = submit_and_poll_report(client, sess["sessionId"], rev)
    assert report is not None

    conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(conn_url) as conn:
        conn.execute("UPDATE releases SET release_status = 'retired' WHERE id = %s", (rel_id,))
        conn.commit()

    st_cat, _, cat = client.request("GET", "/api/v1/scenarios?limit=50")
    assert st_cat == 200
    assert all(item["releaseId"] != rel_id for item in cat.get("items", []))

    st_new, _, err_new = client.write(
        "POST",
        "/api/v1/sessions",
        {"scenarioId": "c01", "releaseId": rel_id, "modality": "text"},
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_new == 409 and err_new["code"] in {"RELEASE_CHANGED", "SCENARIO_UNAVAILABLE"}

    st_old, _, old_rep = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")
    assert st_old == 200 and old_rep["reportId"] == report["reportId"]


# ---------------------------------------------------------------------------
# F09: Diagnostic Report Weak-Point -> Targeted Practice Linkage (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F09")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f09_01_unobserved_dimension_not_recommended_as_weak_point(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F09-01: Unobserved (not_observed) dimensions are never recommended as available weak points in /me/progress."""
    db_url = pg_instance.create_database(f"t2_f09_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    use_stub = (
        has_capability("has_multislot_byok")
        and has_capability("has_provider_resolver")
        and has_capability("has_openai_providers")
    )
    if use_stub:
        srv = app_server_factory().start_api_worker(
            database_url=db_url,
            stub_base_url=openai_stub.base_url,
            provider_mode="byok",
            extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
        )
    else:
        srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")

    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0901", "training_notice", "text_egress")

    try:
        if use_stub:
            openai_stub.set_actor_mode("healthy", model="actor-f0901")
            openai_stub.set_judge_mode("quote_not_in_segment", model="judge-f0901", default_level=4)
            put_byok_slot(client, "actor", base_url=openai_stub.base_url, model_id="actor-f0901", api_key="sk-f09-111")
            put_byok_slot(client, "judge", base_url=openai_stub.base_url, model_id="judge-f0901", copy_key_from_slot="actor")

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        _, report = submit_and_poll_report(client, sess["sessionId"], rev)
        assert report is not None

        if not use_stub:
            # MockJudgeProvider marks all criteria observed; mark D1 unobserved in isolated DB for baseline check
            conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")
            with psycopg.connect(conn_url) as conn:
                conn.execute(
                    "UPDATE criterion_results SET status='not_observed', level=NULL WHERE report_id=%s AND dimension_code='D1'",
                    (report["reportId"],),
                )
                conn.execute(
                    "UPDATE reports SET quality='partial', overall_score=NULL WHERE id=%s",
                    (report["reportId"],),
                )
                conn.commit()
            _, _, report = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")

        dims = {d["code"]: d for d in report["dimensions"]}
        assert dims["D1"]["status"] == "not_observed"
        assert dims["D1"]["score"] is None

        pst, _, prog = client.request("GET", "/api/v1/me/progress")
        assert pst == 200 and isinstance(prog, dict)
        for rec in prog.get("recommendations", []):
            if rec.get("dimensionCode") == "D1":
                assert rec.get("status") == "need_measurement"
    finally:
        if use_stub:
            cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F09")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f09_02_partial_and_script_fallback_excluded_from_series(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F09-02: Partial reports and script_fallback sessions appear in incomparable and are excluded from trend series."""
    db_url = pg_instance.create_database(f"t2_f09_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    use_stub = (
        has_capability("has_multislot_byok")
        and has_capability("has_provider_resolver")
        and has_capability("has_openai_providers")
    )
    if use_stub:
        srv = app_server_factory().start_api_worker(
            database_url=db_url,
            stub_base_url=openai_stub.base_url,
            provider_mode="byok",
            extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
        )
    else:
        srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")

    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0902", "training_notice", "text_egress")
    conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")

    try:
        if use_stub:
            put_byok_slot(client, "actor", base_url=openai_stub.base_url, model_id="actor-f0902", api_key="sk-f09-222")
            put_byok_slot(client, "judge", base_url=openai_stub.base_url, model_id="judge-f0902", copy_key_from_slot="actor")
            openai_stub.set_actor_mode("healthy", model="actor-f0902")
            openai_stub.set_judge_mode("quote_not_in_segment", model="judge-f0902")

        detail = get_scenario_detail(client, "c01")

        # Session 1 -> partial quality
        s1 = create_session(client, "c01", detail["releaseId"])
        _, r1 = play_text_turn(client, s1["sessionId"], int(s1["revision"]), SAMPLE_TEXT_ANSWERS[0])
        _, rep1 = submit_and_poll_report(client, s1["sessionId"], r1)
        if not use_stub:
            with psycopg.connect(conn_url) as conn:
                conn.execute(
                    "UPDATE reports SET quality='partial', overall_score=NULL WHERE id=%s",
                    (rep1["reportId"],),
                )
                conn.commit()

        # Session 2 -> script_fallback turn
        if use_stub:
            openai_stub.set_actor_mode("invalid_json", model="actor-f0902")
            openai_stub.set_judge_mode("healthy", model="judge-f0902", default_level=4)
        s2 = create_session(client, "c01", detail["releaseId"])
        td2, r2 = play_text_turn(client, s2["sessionId"], int(s2["revision"]), SAMPLE_TEXT_ANSWERS[1])
        submit_and_poll_report(client, s2["sessionId"], r2)
        if not use_stub:
            with psycopg.connect(conn_url) as conn:
                conn.execute("UPDATE turns SET role_mode='script_fallback' WHERE id=%s", (td2["turnId"],))
                conn.commit()

        pst, _, prog = client.request("GET", "/api/v1/me/progress")
        assert pst == 200
        assert prog["series"] == []
        assert prog["baseline"] is None
        reasons = {(item["sessionId"], item["reason"]) for item in prog["incomparable"]}
        assert (s1["sessionId"], "quality_not_complete") in reasons
        assert (s2["sessionId"], "script_fallback_affected") in reasons
    finally:
        if use_stub:
            cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F09")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f09_03_different_modality_or_judge_model_splits_series(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F09-03: Text and voice sessions on the same release are split into separate incomparable series."""
    db_url = pg_instance.create_database(f"t2_f09_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0903", "training_notice", "text_egress", "voice_asr_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f0903")
    openai_stub.set_judge_mode("healthy", model="judge-f0903")
    openai_stub.set_asr_mode("healthy", model="asr-f0903", text=SAMPLE_TEXT_ANSWERS[1])

    try:
        put_byok_slot(client, "actor", base_url=openai_stub.base_url, model_id="actor-f0903", api_key="sk-f09-333")
        put_byok_slot(client, "judge", base_url=openai_stub.base_url, model_id="judge-f0903", copy_key_from_slot="actor")
        put_byok_slot(client, "asr", protocol="audio_transcriptions", base_url=openai_stub.base_url, model_id="asr-f0903", copy_key_from_slot="actor")

        detail = get_scenario_detail(client, "c01")

        s_text = create_session(client, "c01", detail["releaseId"], modality="text")
        _, r_t = play_text_turn(client, s_text["sessionId"], int(s_text["revision"]), SAMPLE_TEXT_ANSWERS[0])
        submit_and_poll_report(client, s_text["sessionId"], r_t)

        s_voice = create_session(client, "c01", detail["releaseId"], modality="voice")
        st_vt, _, t_v = client.write(
            "POST",
            f"/api/v1/sessions/{s_voice['sessionId']}/turns",
            {"modality": "voice"},
            if_match=int(s_voice["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_vt == 202
        _, _, sd_v = client.request("GET", f"/api/v1/sessions/{s_voice['sessionId']}")
        st_up, _, _ = client.upload_multipart(
            f"/api/v1/sessions/{s_voice['sessionId']}/turns/{t_v['turnId']}/audio",
            field_name="file",
            filename="v.wav",
            content_type="audio/wav",
            data=make_speech_wav(speech_sec=2.0),
            if_match=int(sd_v["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_up == 202
        poll_turn_state(client, s_voice["sessionId"], t_v["turnId"], ("TRANSCRIPT_REVIEW",), timeout=30.0)
        _, _, sd_rev = client.request("GET", f"/api/v1/sessions/{s_voice['sessionId']}")
        st_conf, _, _ = client.write(
            "PUT",
            f"/api/v1/sessions/{s_voice['sessionId']}/turns/{t_v['turnId']}/confirm",
            {"text": SAMPLE_TEXT_ANSWERS[1], "source": "corrected_asr"},
            if_match=int(sd_rev["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_conf == 202
        poll_turn_state(client, s_voice["sessionId"], t_v["turnId"], ("COMPLETE",), timeout=30.0)
        _, _, sd_done = client.request("GET", f"/api/v1/sessions/{s_voice['sessionId']}")
        submit_and_poll_report(client, s_voice["sessionId"], int(sd_done["revision"]))

        pst, _, prog = client.request("GET", "/api/v1/me/progress")
        assert pst == 200
        assert len(prog["series"]) == 2 and not prog["incomparable"]
        assert all(len(group["points"]) == 1 for group in prog["series"])
        assert {group["points"][0]["sessionId"] for group in prog["series"]} == {
            s_text["sessionId"], s_voice["sessionId"],
        }
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F09")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_weak_point_linkage")
@pytest.mark.requires_capability("has_22_scenarios")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f09_04_retired_scenario_excluded_from_recommendations(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F09-04: Retiring a recommended scenario immediately excludes it from /me/progress weak-point recommendations."""
    db_url = pg_instance.create_database(f"t2_f09_04_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0904", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f0904")
    openai_stub.set_judge_mode(
        "healthy",
        model="judge-f0904",
        default_level=4,
        level_overrides={"D4.2": 1, "D4.3": 2},
    )

    try:
        put_byok_slot(client, "actor", base_url=openai_stub.base_url, model_id="actor-f0904", api_key="sk-f09-444")
        put_byok_slot(client, "judge", base_url=openai_stub.base_url, model_id="judge-f0904", copy_key_from_slot="actor")

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        submit_and_poll_report(client, sess["sessionId"], rev)

        _, _, prog_before = client.request("GET", "/api/v1/me/progress")
        d4_rec = next(
            (r for r in prog_before.get("recommendations", []) if r.get("dimensionCode") == "D4"),
            None,
        )
        assert d4_rec is not None and d4_rec["scenarioStableKeys"]
        retired_key = str(d4_rec["scenarioStableKeys"][0])

        conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(conn_url) as conn:
            conn.execute("UPDATE releases SET release_status = 'retired' WHERE stable_key = %s", (retired_key,))
            conn.commit()

        _, _, prog_after = client.request("GET", "/api/v1/me/progress")
        for rec in prog_after.get("recommendations", []):
            assert retired_key not in (rec.get("scenarioStableKeys") or [])
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F09")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f09_05_deleted_session_excluded_from_progress(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F09-05: Deleting a completed session removes it from baseline, series, incomparable, and recommendations."""
    db_url = pg_instance.create_database(f"t2_f09_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0905", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"])
    _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
    submit_and_poll_report(client, sess["sessionId"], rev)

    _, _, prog_before = client.request("GET", "/api/v1/me/progress")
    assert prog_before["baseline"] is None
    assert prog_before["series"][0]["assessmentMode"] == "simulated"
    assert prog_before["series"][0]["points"][0]["sessionId"] == sess["sessionId"]

    _, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
    dst, _, _ = client.write(
        "DELETE",
        f"/api/v1/sessions/{sess['sessionId']}",
        if_match=int(sd["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert dst == 202

    _, _, prog_after = client.request("GET", "/api/v1/me/progress")
    assert prog_after["baseline"] is None
    assert prog_after["series"] == []
    assert prog_after["incomparable"] == []
    assert prog_after["recommendations"][0]["status"] == "need_measurement"
