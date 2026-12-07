"""Tier 1 Feature Coverage: F08 (18-Scenario Library & Form A/B) & F09 (Weak-Point -> Targeted Practice)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from collections import deque
from pathlib import Path
from typing import Any

import psycopg
import pytest

from fixtures.app_harness import ApiClient
from fixtures.pg_harness import IsolatedPostgres
from stubs.openai_stub import OpenAIStubServer
from tier1_feature_coverage import (
    ALL_18_INDICATORS,
    SAMPLE_TEXT_ANSWERS,
    cleanup_byok_slots,
    configure_byok_slot,
    create_session,
    get_scenario_detail,
    play_text_turn,
    register_and_consent,
    run_browser_cdp,
    run_cdp_login,
    submit_and_wait_report,
)


def _load_catalog_packs(repo_root: Path) -> dict[str, dict[str, Any]]:
    catalog = json.loads((repo_root / "content" / "catalog.json").read_text(encoding="utf-8"))
    packs_by_key: dict[str, dict[str, Any]] = {}
    for entry in catalog.get("packs") or []:
        rel = str(entry["path"])
        manifest_path = repo_root / "content" / rel
        if not manifest_path.is_file():
            manifest_path = repo_root / rel
        raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        if "parts" in raw:
            content = {
                kind: json.loads((manifest_path.parent / p_rel).read_text(encoding="utf-8"))
                for kind, p_rel in raw["parts"].items()
            }
            raw["content"] = content
        packs_by_key[str(raw["scenarioStableKey"])] = raw
    return packs_by_key


def _reachable_bound_indicators(pack: dict[str, Any]) -> set[str]:
    content = pack["content"]
    scenario = content["scenario"]
    rubric = content["rubric"]

    bound_codes = {
        str(b["code"])
        for dim in rubric.get("dimensions", [])
        for b in dim.get("behaviors", [])
        if b.get("bound") is True
    }

    phases = {str(p["code"]): p for p in scenario.get("phases", [])}
    opening_phase = str((scenario.get("opening") or {}).get("phaseCode") or "")
    visited: set[str] = set()
    queue: deque[str] = deque([opening_phase] if opening_phase in phases else [])
    reachable_expects: set[str] = set()

    while queue:
        code = queue.popleft()
        if code in visited:
            continue
        visited.add(code)
        phase = phases[code]
        for probe in phase.get("probes") or []:
            for crit in probe.get("expects") or []:
                reachable_expects.add(str(crit))
        advance = phase.get("advance") or {}
        nxt = advance.get("to")
        if nxt and str(nxt) in phases and str(nxt) not in visited:
            queue.append(str(nxt))

    return bound_codes & reachable_expects


# ---------------------------------------------------------------------------
# F08: 4 + 14 18-Scenario Content Library
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F08")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_18_scenarios")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f08_01_catalog_publishes_all_18_scenarios(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F08-01: Catalog publishes all 18 scenarios (3 roles x 6 = 18) in content/catalog.json and GET /api/v1/scenarios."""
    catalog = json.loads((repo_root / "content" / "catalog.json").read_text(encoding="utf-8"))
    assert catalog["expectedTotalTasks"] == 18
    assert catalog["expectedRoleCounts"] == {"interviewer": 6, "customer-liaison": 6, "project-manager": 6}
    packs = catalog["packs"]
    assert len(packs) == 18
    assert all(p.get("status", "published") == "published" for p in packs)

    db_url = pg_instance.create_database(f"f08_01_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f08_01")

    st, _h, body = client.request("GET", "/api/v1/scenarios?limit=50")
    assert st == 200 and isinstance(body, dict)
    assert body.get("nextCursor") is None
    items = body["items"]
    assert len(items) == 18

    expected_keys = (
        {f"i0{n}" for n in range(1, 7)}
        | {f"c0{n}" for n in range(1, 7)}
        | {f"p0{n}" for n in range(1, 7)}
    )
    assert {item["scenarioStableKey"] for item in items} == expected_keys


@pytest.mark.tier1
@pytest.mark.feature("F08")
@pytest.mark.requires_capability("has_18_scenarios")
def test_t1_f08_02_form_a_covers_all_18_indicators(repo_root: Path) -> None:
    """T1-F08-02: Form A (I01 + C01-v4) union of bound and main-path-reachable indicators covers all 18 D1.1..D6.3."""
    packs = _load_catalog_packs(repo_root)
    assert "i01" in packs and "c01" in packs
    assert int(packs["c01"]["scenarioVersion"]) >= 4
    covered = _reachable_bound_indicators(packs["i01"]) | _reachable_bound_indicators(packs["c01"])
    assert covered == ALL_18_INDICATORS, f"Form A missing indicators: {sorted(ALL_18_INDICATORS - covered)}"


@pytest.mark.tier1
@pytest.mark.feature("F08")
@pytest.mark.requires_capability("has_18_scenarios")
def test_t1_f08_03_form_b_covers_all_18_indicators(repo_root: Path) -> None:
    """T1-F08-03: Form B (I02 + P01) union of bound and main-path-reachable indicators covers all 18 D1.1..D6.3."""
    packs = _load_catalog_packs(repo_root)
    assert "i02" in packs and "p01" in packs
    covered = _reachable_bound_indicators(packs["i02"]) | _reachable_bound_indicators(packs["p01"])
    assert covered == ALL_18_INDICATORS, f"Form B missing indicators: {sorted(ALL_18_INDICATORS - covered)}"


@pytest.mark.tier1
@pytest.mark.feature("F08")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_18_scenarios")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f08_04_idempotent_bootstrap_across_18_packs(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
) -> None:
    """T1-F08-04: Running python -m career_sim.cli bootstrap twice on a fresh DB seeds all 18 packs idempotently."""
    db_url = pg_instance.create_database(
        f"f08_04_{uuid.uuid4().hex[:8]}",
        migrate=False,
        seed_mode=None,
    )
    platform_root = repo_root / "services" / "platform"
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join([str(platform_root / "src"), str(platform_root / ".deps")])
    env["PLATFORM_DATABASE_URL"] = db_url
    env["PLATFORM_CONTRACTS_DIR"] = str(repo_root / "contracts")
    env["PLATFORM_ALEMBIC_INI"] = str(platform_root / "alembic.ini")
    env["PLATFORM_MIGRATIONS_DIR"] = str(platform_root / "migrations")

    conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")
    for attempt in range(2):
        proc = subprocess.run(
            [sys.executable, "-m", "career_sim.cli", "bootstrap", "--database-url", db_url],
            cwd=repo_root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
        assert proc.returncode == 0, f"bootstrap run {attempt + 1} failed:\n{proc.stdout}\n{proc.stderr}"
        with psycopg.connect(conn_url) as conn:
            total_pub = conn.execute(
                "SELECT count(*) FROM releases WHERE release_status = 'published'"
            ).fetchone()[0]
            distinct_pub = conn.execute(
                "SELECT count(DISTINCT stable_key) FROM releases WHERE release_status = 'published'"
            ).fetchone()[0]
        assert total_pub == 18 and distinct_pub == 18


@pytest.mark.tier1
@pytest.mark.feature("F08")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_18_scenarios")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f08_05_all_18_scenarios_playable_end_to_end(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F08-05: All 18 published scenarios execute end-to-end with Mock providers to REPORT_READY (quality=complete) without hidden-ref leaks."""
    db_url = pg_instance.create_database(f"f08_05_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f08_05", "training_notice", "text_egress")

    st, _, catalog_resp = client.request("GET", "/api/v1/scenarios?limit=50")
    assert st == 200 and len(catalog_resp["items"]) == 18

    for item in catalog_resp["items"]:
        key = item["scenarioStableKey"]
        detail = get_scenario_detail(client, key)
        raw_detail = json.dumps(detail, ensure_ascii=False)
        assert "hiddenReferences" not in raw_detail
        assert "neverDisclose" not in raw_detail

        sess = create_session(client, key, detail["releaseId"])
        rev = int(sess["revision"])
        turns_needed = max(1, int((sess.get("progress") or {}).get("minCompletedTurns", 1)))
        for idx in range(turns_needed):
            _, rev = play_text_turn(
                client,
                sess["sessionId"],
                rev,
                SAMPLE_TEXT_ANSWERS[idx % len(SAMPLE_TEXT_ANSWERS)],
            )
        report = submit_and_wait_report(client, sess["sessionId"], rev)
        assert report["quality"] == "complete", f"{key} quality={report['quality']}"
        assert isinstance(report["overallScore"], (int, float))


# ---------------------------------------------------------------------------
# F09: Diagnostic Report "Weak-Point -> Targeted Practice" Linkage
# ---------------------------------------------------------------------------


def _ensure_ui_out(repo_root: Path) -> Path:
    ui_dir = repo_root / "apps" / "desktop" / "out"
    if not (ui_dir / "index.html").is_file():
        pytest.skip("[capability:has_desktop_out] apps/desktop/out/index.html missing")
    return ui_dir


@pytest.mark.tier1
@pytest.mark.feature("F09")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_weak_point_linkage")
@pytest.mark.requires_capability("has_18_scenarios")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f09_01_weak_dimension_recommends_published_catalog_scenarios(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F09-01: Weak observed dimension recommends published catalog scenarios beyond previously played scenarios."""
    db_url = pg_instance.create_database(f"f09_01_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f09_01", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f09")
    openai_stub.set_judge_mode(
        "healthy",
        model="judge-f09",
        default_level=4,
        level_overrides={"D4.2": 2, "D4.3": 2},
    )

    try:
        configure_byok_slot(client, "actor", base_url=openai_stub.base_url, model_id="actor-f09", api_key="sk-f09-111")
        configure_byok_slot(client, "judge", base_url=openai_stub.base_url, model_id="judge-f09", copy_key_from_slot="actor")

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        submit_and_wait_report(client, sess["sessionId"], rev)

        ps, _h, prog = client.request("GET", "/api/v1/me/progress")
        assert ps == 200 and isinstance(prog, dict)
        d4_rec = next((r for r in prog["recommendations"] if r.get("dimensionCode") == "D4"), None)
        assert d4_rec is not None, f"Missing D4 recommendation in {prog['recommendations']}"
        assert d4_rec["status"] == "available"
        assert len(d4_rec["scenarioStableKeys"]) >= 2
        assert any(k != "c01" for k in d4_rec["scenarioStableKeys"])
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F09")
@pytest.mark.browser
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_weak_point_linkage")
@pytest.mark.requires_capability("has_chrome_cdp")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f09_02_report_ui_renders_clickable_weak_point_link(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F09-02: Report page renders active clickable weak-point targeted practice CTA (no disabled placeholder)."""
    ui_dir = _ensure_ui_out(repo_root)
    db_url = pg_instance.create_database(f"f09_02_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        ui_dir=ui_dir,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    handle, password = register_and_consent(client, "f09_02", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f09")
    openai_stub.set_judge_mode("healthy", model="judge-f09", default_level=4, level_overrides={"D4.2": 2, "D4.3": 2})

    try:
        configure_byok_slot(client, "actor", base_url=openai_stub.base_url, model_id="actor-f09", api_key="sk-f09-222")
        configure_byok_slot(client, "judge", base_url=openai_stub.base_url, model_id="judge-f09", copy_key_from_slot="actor")

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        submit_and_wait_report(client, sess["sessionId"], rev)

        user_data_dir = tmp_path / "chrome_f09_02"
        run_cdp_login(repo_root, srv.base_url, handle, password, user_data_dir)
        res = run_browser_cdp(
            repo_root,
            url=f"{srv.base_url}/report?session={sess['sessionId']}",
            scenario="weak_point_drilldown",
            user_data_dir=user_data_dir,
        )
        checks = {c["name"]: c for c in res["checks"]}
        assert checks["clicked_targeted_practice"]["ok"] is True
    finally:
        try:
            client.login(handle, password)
        except Exception:
            pass
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F09")
@pytest.mark.browser
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_weak_point_linkage")
@pytest.mark.requires_capability("has_chrome_cdp")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f09_03_clicking_weak_point_link_starts_targeted_session(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F09-03: Clicking weak-point targeted practice CTA from /report navigates to target scenario and starts an OPEN session."""
    ui_dir = _ensure_ui_out(repo_root)
    db_url = pg_instance.create_database(f"f09_03_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        ui_dir=ui_dir,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    handle, password = register_and_consent(client, "f09_03", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f09")
    openai_stub.set_judge_mode("healthy", model="judge-f09", default_level=4, level_overrides={"D4.2": 2, "D4.3": 2})

    try:
        configure_byok_slot(client, "actor", base_url=openai_stub.base_url, model_id="actor-f09", api_key="sk-f09-333")
        configure_byok_slot(client, "judge", base_url=openai_stub.base_url, model_id="judge-f09", copy_key_from_slot="actor")

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        submit_and_wait_report(client, sess["sessionId"], rev)

        user_data_dir = tmp_path / "chrome_f09_03"
        run_cdp_login(repo_root, srv.base_url, handle, password, user_data_dir)
        res = run_browser_cdp(
            repo_root,
            url=f"{srv.base_url}/report?session={sess['sessionId']}",
            scenario="weak_point_drilldown",
            user_data_dir=user_data_dir,
        )
        checks = {c["name"]: c for c in res["checks"]}
        assert checks["clicked_targeted_practice"]["ok"] is True
        assert checks["navigated_to_targeted_scenario"]["ok"] is True
        target_detail = str(
            checks["navigated_to_targeted_scenario"].get("evidence")
            or checks["navigated_to_targeted_scenario"].get("detail")
            or ""
        )
        assert target_detail.startswith("/scenario") or target_detail.startswith("/practice")
    finally:
        try:
            client.login(handle, password)
        except Exception:
            pass
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F09")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_weak_point_linkage")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f09_04_all_strong_report_no_false_weak_labels(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F09-04: All-strong report (>=75 across all dimensions) emits no false weak-dimension recommendations."""
    db_url = pg_instance.create_database(f"f09_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f09_04", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"])
    _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
    report = submit_and_wait_report(client, sess["sessionId"], rev)
    assert all(float(d["score"]) >= 75.0 for d in report["dimensions"])

    ps, _h, prog = client.request("GET", "/api/v1/me/progress")
    assert ps == 200
    for rec in prog["recommendations"]:
        assert rec["status"] != "available", f"Unexpected weak recommendation on strong report: {rec}"


@pytest.mark.tier1
@pytest.mark.feature("F09")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f09_05_multi_session_baseline_and_trend_series_grouping(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F09-05: Two complete sessions on same release and model group into 1 chronological series with baseline at first complete session."""
    db_url = pg_instance.create_database(f"f09_05_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f09_05", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess1 = create_session(client, "c01", detail["releaseId"])
    _, rev1 = play_text_turn(client, sess1["sessionId"], int(sess1["revision"]), SAMPLE_TEXT_ANSWERS[0])
    rep1 = submit_and_wait_report(client, sess1["sessionId"], rev1)
    assert rep1["quality"] == "complete"

    sess2 = create_session(client, "c01", detail["releaseId"])
    _, rev2 = play_text_turn(client, sess2["sessionId"], int(sess2["revision"]), SAMPLE_TEXT_ANSWERS[1])
    rep2 = submit_and_wait_report(client, sess2["sessionId"], rev2)
    assert rep2["quality"] == "complete"

    ps, _h, prog = client.request("GET", "/api/v1/me/progress")
    assert ps == 200 and isinstance(prog, dict)
    assert prog["baseline"]["sessionId"] == sess1["sessionId"]
    assert len(prog["series"]) == 1
    pts = prog["series"][0]["points"]
    assert [p["sessionId"] for p in pts] == [sess1["sessionId"], sess2["sessionId"]]
    assert pts[0]["measuredAt"] <= pts[1]["measuredAt"]
