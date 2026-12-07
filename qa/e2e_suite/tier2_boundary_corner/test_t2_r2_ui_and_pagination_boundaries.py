"""Tier 2 R2 Regression & UI Boundaries: text FAILED routing, /history pagination, /report recommendations, TTS/mic mutex."""

from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest

from fixtures.app_harness import ApiClient
from fixtures.pg_harness import IsolatedPostgres
from stubs.openai_stub import OpenAIStubServer
from tier2_boundary_corner import (
    SAMPLE_TEXT_ANSWERS,
    cleanup_byok_slots,
    create_session,
    get_scenario_detail,
    play_text_turn,
    put_byok_slot,
    register_with_consents,
    submit_and_poll_report,
)

SUITE_DIR = Path(__file__).resolve().parents[1]
CDP_JOURNEY_SCRIPT = SUITE_DIR / "tier4_real_world" / "cdp_accessibility_journey.mjs"


def _require_ui_out(repo_root: Path) -> Path:
    ui_dir = repo_root / "apps" / "desktop" / "out"
    if not (ui_dir / "index.html").is_file():
        pytest.skip("[capability:has_desktop_out] apps/desktop/out/index.html missing")
    return ui_dir


def _run_cdp_scenario(
    repo_root: Path,
    tmp_path: Path,
    *,
    scenario: str,
    url: str,
    handle: str,
    password: str,
    session_id: str | None = None,
    session_id_2: str | None = None,
    mic_mode: str = "deny",
    timeout: float = 120.0,
) -> dict[str, Any]:
    chrome_dir = tmp_path / f"chrome_{scenario}_{uuid.uuid4().hex[:6]}"
    chrome_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        "node",
        str(CDP_JOURNEY_SCRIPT),
        "--scenario",
        scenario,
        "--url",
        url,
        "--handle",
        handle,
        "--password",
        password,
        "--user-data-dir",
        str(chrome_dir),
        "--mic-mode",
        mic_mode,
    ]
    if session_id:
        cmd.extend(["--session-id", session_id])
    if session_id_2:
        cmd.extend(["--session-id-2", session_id_2])

    proc = subprocess.run(
        cmd,
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    assert proc.returncode == 0, f"CDP {scenario} failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert lines, f"Missing JSON output from CDP {scenario}: stderr={proc.stderr}"
    result = json.loads(lines[-1])
    assert result.get("ok") is True, f"CDP {scenario} checks failed: {result}"
    return result


@pytest.mark.tier2
@pytest.mark.feature("F03")
@pytest.mark.feature("F14")
@pytest.mark.postgres
@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_chrome_cdp")
def test_t2_r2_01_text_failed_turn_not_routed_to_voice_ui(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-R2-01: A text-modality FAILED turn does not render VoiceTurnPanel and recovers via discard."""
    ui_dir = _require_ui_out(repo_root)
    db_url = pg_instance.create_database(f"t2_r2_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        ui_dir=ui_dir,
        extra_env={
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "1",
            "PLATFORM_JOB_BACKOFF_BASE_SECONDS": "0.1",
        },
    )
    client: ApiClient = api_client_factory(srv.base_url)
    handle, password = register_with_consents(client, "t2r201", "training_notice", "text_egress")

    openai_stub.set_actor_mode("http_500", model="actor-r201")
    openai_stub.set_judge_mode("healthy", model="judge-r201")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="actor-r201",
            api_key="sk-r201-secret",
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="judge-r201",
            copy_key_from_slot="actor",
        )

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="text")
        sid = str(sess["sessionId"])
        td_fail, _ = play_text_turn(
            client,
            sid,
            int(sess["revision"]),
            SAMPLE_TEXT_ANSWERS[0],
            allow_failed=True,
        )
        assert td_fail["state"] == "FAILED" and td_fail["modality"] == "text"

        # Wait for all retryable attempts of training.actor_turn to exhaust to 'dead'
        # before restoring the stub, so the turn remains FAILED when CDP loads /practice.
        conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")

        def _actor_job_dead() -> bool:
            with psycopg.connect(conn_url) as conn:
                rows = conn.execute(
                    "SELECT state FROM jobs WHERE target_id = %s AND job_type = 'training.actor_turn'",
                    (sid,),
                ).fetchall()
            return bool(rows) and all(r[0] == "dead" for r in rows)

        assert ApiClient.poll_until(_actor_job_dead, timeout=20.0, interval=0.2)

        # Restore healthy actor for CDP recovery turn after discard
        openai_stub.set_actor_mode("healthy", model="actor-r201")
        _run_cdp_scenario(
            repo_root,
            tmp_path,
            scenario="t2_text_failed_recovery",
            url=srv.base_url,
            handle=handle,
            password=password,
            session_id=sid,
        )
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F09")
@pytest.mark.postgres
@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_chrome_cdp")
def test_t2_r2_02_history_pagination_over_20_sessions(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-R2-02: GET /sessions cursor pagination and /history UI load-more render >20 sessions without duplicates."""
    ui_dir = _require_ui_out(repo_root)
    db_url = pg_instance.create_database(f"t2_r2_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="mock",
        ui_dir=ui_dir,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    handle, password = register_with_consents(client, "t2r202", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    created_ids: list[str] = []
    for _ in range(23):
        sess = create_session(client, "c01", detail["releaseId"], modality="text")
        created_ids.append(str(sess["sessionId"]))

    st1, _, page1 = client.request("GET", "/api/v1/sessions?limit=20")
    assert st1 == 200 and isinstance(page1, dict)
    assert len(page1["items"]) == 20
    cursor = page1.get("nextCursor")
    assert isinstance(cursor, str) and cursor

    st2, _, page2 = client.request("GET", f"/api/v1/sessions?limit=20&cursor={cursor}")
    assert st2 == 200 and isinstance(page2, dict)
    assert len(page2["items"]) == 3
    all_ids = [item["sessionId"] for item in page1["items"]] + [item["sessionId"] for item in page2["items"]]
    assert len(set(all_ids)) == 23 and set(all_ids) == set(created_ids)

    _run_cdp_scenario(
        repo_root,
        tmp_path,
        scenario="t2_history_pagination",
        url=srv.base_url,
        handle=handle,
        password=password,
    )


@pytest.mark.tier2
@pytest.mark.feature("F09")
@pytest.mark.postgres
@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_chrome_cdp")
def test_t2_r2_03_report_own_recommendations_no_cross_session_leak(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-R2-03: /report recommendations reflect the viewed session's weak dimensions without cross-session fallback leak."""
    ui_dir = _require_ui_out(repo_root)
    db_url = pg_instance.create_database(f"t2_r2_03_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        ui_dir=ui_dir,
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    handle, password = register_with_consents(client, "t2r203", "training_notice", "text_egress")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="actor-r203",
            api_key="sk-r203-secret",
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="judge-r203",
            copy_key_from_slot="actor",
        )
        openai_stub.set_actor_mode("healthy", model="actor-r203")

        # Session A (c01): D1 weak (level 2), others level 4
        openai_stub.set_judge_mode(
            "healthy",
            model="judge-r203",
            default_level=4,
            level_overrides={"D1.1": 2, "D1.2": 2},
        )
        c01 = get_scenario_detail(client, "c01")
        sess_a = create_session(client, "c01", c01["releaseId"], modality="text")
        rev_a = int(sess_a["revision"])
        for ans in SAMPLE_TEXT_ANSWERS[:4]:
            _, rev_a = play_text_turn(client, str(sess_a["sessionId"]), rev_a, ans)
        _, rep_a = submit_and_poll_report(client, str(sess_a["sessionId"]), rev_a)
        assert rep_a is not None and rep_a["state"] == "REPORT_READY"

        # Session B (i01): D4 weak (level 2), D1 strong (level 5)
        openai_stub.set_judge_mode(
            "healthy",
            model="judge-r203",
            default_level=4,
            level_overrides={"D1.1": 5, "D1.2": 5, "D4.1": 2, "D4.2": 2, "D4.3": 2},
        )
        i01 = get_scenario_detail(client, "i01")
        sess_b = create_session(client, "i01", i01["releaseId"], modality="text")
        rev_b = int(sess_b["revision"])
        for ans in SAMPLE_TEXT_ANSWERS[:4]:
            _, rev_b = play_text_turn(client, str(sess_b["sessionId"]), rev_b, ans)
        _, rep_b = submit_and_poll_report(client, str(sess_b["sessionId"]), rev_b)
        assert rep_b is not None and rep_b["state"] == "REPORT_READY"

        _run_cdp_scenario(
            repo_root,
            tmp_path,
            scenario="t2_report_own_recommendations",
            url=srv.base_url,
            handle=handle,
            password=password,
            session_id=str(sess_b["sessionId"]),
        )
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F15")
@pytest.mark.postgres
@pytest.mark.browser
@pytest.mark.slow
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_chrome_cdp")
def test_t2_r2_04_tts_mic_mutex_rapid_double_click_and_session_switch_cdp(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-R2-04: Mic double-click lock, TTS-vs-mic mutex, session-switch cancellation, and 503 TTS text fallback in CDP."""
    ui_dir = _require_ui_out(repo_root)
    db_url = pg_instance.create_database(f"t2_r2_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
        ui_dir=ui_dir,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    handle, password = register_with_consents(client, "t2r204", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess_1 = create_session(client, "c01", detail["releaseId"], modality="voice")
    sess_2 = create_session(client, "c01", detail["releaseId"], modality="voice")

    _run_cdp_scenario(
        repo_root,
        tmp_path,
        scenario="t2_tts_mic_mutex_and_fallback",
        url=srv.base_url,
        handle=handle,
        password=password,
        session_id=str(sess_1["sessionId"]),
        session_id_2=str(sess_2["sessionId"]),
        mic_mode="fake",
    )
