"""Tier 4 real-world desktop non-ASCII/recovery, multi-user isolation, browser CDP, and baseline parity gates (T4-05..T4-08)."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from fixtures.app_harness import ApiClient, _candidate_runtime_paths, _sanitized_base_env
from fixtures.audio_fixtures import make_spoken_zh_wav
from fixtures.capability import has_capability
from fixtures.ports import pick_free_port
from fixtures.receipt_tamper import verify_receipt
from tier4_real_world import (
    C01_EIGHT_TURN_ANSWERS,
    CONTENT_DIR,
    DEFAULT_TEST_PASSWORD,
    RESEARCH_DIR,
    cleanup_byok_slots,
    cleanup_new_cmdkey_targets,
    complete_scenario_turns,
    create_session,
    discover_receipt_export_route,
    export_research_receipt,
    get_release_id,
    get_session,
    grant_consents,
    list_scenarios,
    put_byok_slot,
    register_account,
    run_cli,
    run_text_turn,
    snapshot_byok_cmdkey_targets,
    start_stubbed_stack,
    start_stubbed_stack_with_db,
    submit_and_wait_report,
)

_MIGRATION_FILE_RE = re.compile(r"^(\d{4})_.*\.py$")
_VERSION_HEAD_RE = re.compile(r"迁移\s*head\s*[`'\"]?(\d{4})[`'\"]?")


def _kill_pid_tree(pid: int) -> None:
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
    else:
        try:
            os.kill(pid, 9)
        except OSError:
            pass


def _send_wm_close(pid: int) -> int:
    """Post WM_CLOSE (0x0010) to the Tauri top-level window(s) owned by `pid`."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    WM_CLOSE = 0x0010
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    targets: list[int] = []
    fallback_targets: list[int] = []

    def _cb(hwnd: int, _lparam: int) -> bool:
        win_pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(win_pid))
        if int(win_pid.value) == pid and user32.IsWindowVisible(hwnd):
            cls_buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls_buf, 256)
            if cls_buf.value == "Tauri Window":
                targets.append(int(hwnd))
            else:
                fallback_targets.append(int(hwnd))
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    chosen = targets or fallback_targets
    assert chosen, f"No visible top-level window found for PID {pid}"
    for hwnd in chosen:
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
    return len(chosen)


def _is_port_closed(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) != 0


def _discover_runtime_json(
    env: dict[str, str],
    search_dirs: list[Path],
    *,
    after_mtime: float = 0.0,
    timeout: float = 120.0,
) -> tuple[dict[str, Any], Path]:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        candidates = _candidate_runtime_paths(env, search_dirs)
        best_mtime = -1.0
        best_info: dict[str, Any] | None = None
        best_dir: Path | None = None
        for cand in candidates:
            try:
                if not cand.is_file():
                    continue
                stat = cand.stat()
            except OSError:
                continue
            if stat.st_mtime <= after_mtime:
                continue
            try:
                parsed = json.loads(cand.read_text(encoding="utf-8"))
            except Exception:
                continue
            if isinstance(parsed, dict) and "port" in parsed and stat.st_mtime > best_mtime:
                best_mtime = stat.st_mtime
                best_info = parsed
                best_dir = cand.parent
        if best_info is not None and best_dir is not None:
            return best_info, best_dir
        time.sleep(0.3)
    raise TimeoutError(f"runtime.json not produced within {timeout}s")


@pytest.mark.tier4
@pytest.mark.feature("F12")
@pytest.mark.feature("F13")
@pytest.mark.feature("F14")
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_tauri_bundle")
@pytest.mark.requires_capability("has_18_scenarios")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_controlled_mode")
def test_t4_05_windows_desktop_non_ascii_cold_start_crash_recovery_native_save(
    repo_root: Path, tmp_path: Path
) -> None:
    """T4-05: Tauri bundle parity + non-ASCII `%LOCALAPPDATA%` cold-start + mid-scoring crash recovery + native save guards."""
    if sys.platform != "win32":
        pytest.skip("Windows desktop E2E requires win32")

    from sqlalchemy import create_engine, text

    dist_dir = repo_root / "services" / "platform" / "packaging" / "dist" / "career-sim"
    desktop_exe = repo_root / "apps" / "desktop" / "src-tauri" / "target" / "release" / "career-sim-desktop.exe"
    bundle_dir = repo_root / "apps" / "desktop" / "src-tauri" / "target" / "release" / "bundle"
    tauri_conf = json.loads((repo_root / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))

    # Opt in to the actual versioned MSI payload, without changing the user's installed product.
    from_msi = os.environ.get("CAREER_SIM_VERIFY_MSI") == "1"
    if from_msi:
        version = os.environ.get("CAREER_SIM_MSI_VERSION", tauri_conf["version"])
        assert re.fullmatch(r"\d+\.\d+\.\d+", version)
        package = bundle_dir / "msi" / f"{tauri_conf['productName']}_{version}_x64_zh-CN.msi"
        assert package.is_file(), package
        image = tmp_path / "安装镜像 with spaces"
        # MSI properties require quoting only the value. Python would quote the whole assignment.
        command = subprocess.list2cmdline([
            "msiexec.exe", "/a", str(package), "/qn", "/L*v", str(tmp_path / "image.log"),
            "REBOOT=ReallySuppress",
        ])
        extract = subprocess.run(
            command + f' TARGETDIR="{image}"', shell=False, timeout=180, check=False,
        )
        assert extract.returncode == 0, f"MSI administrative extraction failed ({extract.returncode})"
        (desktop_exe,) = image.rglob("career-sim-desktop.exe")
        dist_dir = desktop_exe.parent / "career-sim"
        assert (dist_dir / "ui" / "index.html").is_file()

    # 1. Parity & Cargo tests
    assert (dist_dir / "career-sim.exe").is_file()
    assert (dist_dir / "content" / "catalog.json").is_file()
    assert (dist_dir / "contracts" / "enums.json").is_file()
    assert (dist_dir / "alembic.ini").is_file()
    assert (dist_dir / "postgres" / "bin" / "initdb.exe").is_file()
    src_migs = sorted(p.name for p in (repo_root / "services" / "platform" / "migrations" / "versions").glob("*.py"))
    dist_migs = sorted(p.name for p in (dist_dir / "migrations" / "versions").glob("*.py"))
    assert src_migs and dist_migs == src_migs
    assert desktop_exe.is_file(), f"Missing desktop executable: {desktop_exe}"
    installers = list(bundle_dir.rglob("*.msi")) + list(bundle_dir.rglob("*.exe")) if bundle_dir.is_dir() else []
    assert installers, f"Missing Windows installer in {bundle_dir}"
    assert (tauri_conf.get("build") or {}).get("beforeBuildCommand") != "pnpm build"

    cargo_res = run_cli(
        [
            "cargo",
            "test",
            "--manifest-path",
            str(repo_root / "apps" / "desktop" / "src-tauri" / "Cargo.toml"),
            "--locked",
            "--offline",
        ],
        timeout=240.0,
    )
    assert cargo_res.returncode == 0, f"cargo test failed:\n{cargo_res.stdout}\n{cargo_res.stderr}"

    # 2. Isolated non-ASCII LOCALAPPDATA cold-start (CAREER_SIM_DATA_DIR unset)
    non_ascii_local = tmp_path / "中文测试用户" / "AppData" / "Local"
    non_ascii_local.mkdir(parents=True, exist_ok=True)
    ascii_public = tmp_path / "ascii_public"
    ascii_progdata = tmp_path / "ascii_progdata"
    ascii_user = tmp_path / "ascii_userprofile"
    for p in (ascii_public, ascii_progdata, ascii_user):
        p.mkdir(parents=True, exist_ok=True)

    cdp_port_1 = pick_free_port("127.0.0.1")
    env = _sanitized_base_env()
    env.pop("CAREER_SIM_DATA_DIR", None)
    env.update(
        {
            "LOCALAPPDATA": str(non_ascii_local),
            "PUBLIC": str(ascii_public),
            "ProgramData": str(ascii_progdata),
            "PROGRAMDATA": str(ascii_progdata),
            "USERPROFILE": str(ascii_user),
            "HOME": str(ascii_user),
            "PLATFORM_WORKER_LEASE_SECONDS": "3",
            "PLATFORM_WORKER_POLL_INTERVAL_SECONDS": "0.2",
            "PLATFORM_JOB_BACKOFF_BASE_SECONDS": "0.5",
            "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={cdp_port_1}",
        }
    )

    search_dirs = [ascii_public / "CareerSimDesktop", ascii_progdata / "CareerSimDesktop"]
    cdp_script = Path(__file__).resolve().parent / "cdp_accessibility_journey.mjs"

    proc1 = subprocess.Popen([str(desktop_exe)], cwd=desktop_exe.parent, env=env)
    proc2: subprocess.Popen[bytes] | None = None
    resolved_dir: Path | None = None
    try:
        rt1, resolved_dir = _discover_runtime_json(env, search_dirs, timeout=120.0)
        assert str(resolved_dir).isascii(), f"Resolved fallback data dir not ASCII: {resolved_dir}"
        assert bool(rt1.get("resolvedDataDir")) and str(rt1["resolvedDataDir"]).isascii(), (
            f"runtime.json resolvedDataDir not ASCII: {rt1}"
        )
        if from_msi:
            assert rt1["firstRun"] is True
            stage = (resolved_dir / "logs" / "startup-stage.txt").read_text(encoding="utf-8")
            assert stage.splitlines() == [rt1["instanceId"], "写入服务运行信息"]
        assert rt1.get("dataDirFallback") is True
        assert rt1.get("reason") == "non_ascii_localappdata"
        assert rt1.get("originalLocalAppData") == str(non_ascii_local)
        assert (resolved_dir / "pgdata" / "PG_VERSION").is_file()

        client1 = ApiClient(f"http://127.0.0.1:{int(rt1['port'])}")
        ApiClient.poll_until(lambda: client1.request("GET", "/healthz")[0] == 200, timeout=30.0, interval=0.25)
        root_status, _h, _b = client1.request("GET", "/")
        assert root_status == 200
        assert len(list_scenarios(client1, limit=50)) == 18

        handle, password = register_account(client1, prefix="t405")
        grant_consents(client1, "training_notice", "text_egress", "research_participation")

        wv_res = run_cli(
            [
                "node",
                str(cdp_script),
                "--scenario",
                "t4_05_webview2_cdp",
                "--cdp-port",
                str(cdp_port_1),
                "--handle",
                handle,
                "--password",
                password,
            ],
            timeout=60.0,
        )
        assert wv_res.returncode == 0, f"WebView2 CDP check failed:\n{wv_res.stdout}\n{wv_res.stderr}"

        # Re-authenticate Python client after WebView2 login rotated the active session
        l1_status, _h, _lb = client1.login(handle, password)
        assert l1_status == 200

        # 3. Create controlled session, run turn, submit, and hard-kill mid-scoring
        c01_rel = get_release_id(client1, "c01")
        sess = create_session(
            client1,
            "c01",
            c01_rel,
            modality="text",
            controlled_mode=True,
            study_arm="intervention",
            timepoint="T0",
            form_id="form_a",
        )
        sid = str(sess["sessionId"])
        rev = complete_scenario_turns(client1, sid, initial_revision=int(sess["revision"]), max_turns=2)
        sub_status, _h, sub_body = client1.write(
            "POST",
            f"/api/v1/sessions/{sid}/submit",
            None,
            if_match=rev,
            idempotency_key=client1.new_key(),
            csrf_token=client1.csrf(),
        )
        assert sub_status == 202, f"Submit failed: {sub_body}"
        assert isinstance(sub_body, dict) and sub_body.get("state") == "SUBMITTED", (
            f"Expected SUBMITTED state in submit response, got: {sub_body}"
        )
        sess_before_kill = get_session(client1, sid)
        assert sess_before_kill.get("state") in ("SUBMITTED", "REPORT_READY"), (
            f"Unexpected session state before crash kill: {sess_before_kill}"
        )

        mtime1 = (resolved_dir / "runtime.json").stat().st_mtime
        _kill_pid_tree(proc1.pid)
        proc1.wait(timeout=15)

        # 4. Relaunch desktop with same env and verify PG + worker lease recovery (`reports = 1`)
        cdp_port_2 = pick_free_port("127.0.0.1")
        env2 = dict(env)
        env2["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={cdp_port_2}"
        proc2 = subprocess.Popen([str(desktop_exe)], cwd=desktop_exe.parent, env=env2)
        rt2, resolved_dir_2 = _discover_runtime_json(env2, search_dirs, after_mtime=mtime1, timeout=120.0)
        assert resolved_dir_2 == resolved_dir
        assert rt2.get("firstRun") is False
        if from_msi:
            stage = (resolved_dir_2 / "logs" / "startup-stage.txt").read_text(encoding="utf-8")
            assert rt1["instanceId"] != rt2["instanceId"]
            assert stage.splitlines() == [rt2["instanceId"], "写入服务运行信息"]

        client2 = ApiClient(f"http://127.0.0.1:{int(rt2['port'])}")
        ApiClient.poll_until(lambda: client2.request("GET", "/healthz")[0] == 200, timeout=30.0, interval=0.25)
        l_status, _h, _lb = client2.login(handle, password)
        assert l_status == 200

        recovered_sess = ApiClient.poll_until(
            lambda: s if (s := get_session(client2, sid)).get("state") == "REPORT_READY" else None,
            timeout=90.0,
            interval=0.5,
        )
        assert recovered_sess["state"] == "REPORT_READY"

        db_url = f"postgresql+psycopg://postgres@127.0.0.1:{int(rt2['pgPort'])}/career_sim"
        engine = create_engine(db_url)
        try:
            with engine.connect() as conn:
                report_count = conn.execute(
                    text("SELECT count(*) FROM reports WHERE session_id = :sid"),
                    {"sid": sid},
                ).scalar_one()
                assert int(report_count) == 1
        finally:
            engine.dispose()

        # 5. Export verifiable UTF-8 (no BOM) research-receipt.v1 and verify via research/ CLI
        receipt = export_research_receipt(
            client2,
            session_ids=[sid],
            study_pseudonym="P-T405-01",
            study_arm="intervention",
            timepoint="T0",
            form_id="form_a",
        )
        ok, errs = verify_receipt(receipt, forbidden_values=(handle, password))
        assert ok, f"verify_receipt failed: {errs}"
        saved_path = tmp_path / "t405_export.career-sim-receipt.json"
        saved_path.write_bytes(json.dumps(receipt, ensure_ascii=False, indent=2).encode("utf-8"))
        assert not saved_path.read_bytes().startswith(b"\xef\xbb\xbf")
        cli_ver = run_cli([sys.executable, str(RESEARCH_DIR / "receipt_importer.py"), "verify", "--input", str(saved_path)])
        assert cli_ver.returncode == 0, f"receipt_importer verify failed: {cli_ver.stderr}"

        # 6. Graceful shutdown via WM_CLOSE to the Tauri Window and confirm ports closed
        _send_wm_close(proc2.pid)
        proc2.wait(timeout=45)
        ApiClient.poll_until(
            lambda: True if (_is_port_closed(int(rt2["port"])) and _is_port_closed(int(rt2["pgPort"]))) else None,
            timeout=20.0,
            interval=0.3,
        )
    finally:
        if proc1.poll() is None:
            _kill_pid_tree(proc1.pid)
        if proc2 is not None and proc2.poll() is None:
            _kill_pid_tree(proc2.pid)


@pytest.mark.tier4
@pytest.mark.feature("F04")
@pytest.mark.feature("F05")
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
def test_t4_06_multi_user_isolation_guest_ephemerality_and_privacy_deletion(
    pg_instance, app_server_factory, openai_stub
) -> None:
    """T4-06 (LIVE on M2): Guest mock ephemerality + A/B concurrent BYOK C01-v4 isolation + DELETE /me credential purge."""
    from sqlalchemy import create_engine, text

    before_targets = snapshot_byok_cmdkey_targets()

    # Use provider_mode="auto" + set_stub_base_url=False so Guest uses offline mock while Accounts A & B use BYOK stub
    harness, guest_client, db_url = start_stubbed_stack_with_db(
        pg_instance,
        app_server_factory,
        openai_stub,
        db_name="t4_06",
        seed_mode="default",
        provider_mode="auto",
        set_stub_base_url=False,
    )

    # 1. Guest session + report + export + BYOK 403 block
    g_status, _gh, g_body = guest_client.guest()
    assert g_status == 201 and isinstance(g_body, dict)
    assert g_body.get("kind") == "guest"
    grant_consents(guest_client, "training_notice", "text_egress")

    byok_get_status, _h, _b = guest_client.request("GET", "/api/v1/me/model-connections")
    assert byok_get_status == 403
    byok_put_status, _h, _b = guest_client.write(
        "PUT",
        "/api/v1/me/model-connections/actor",
        {
            "protocol": "chat_completions",
            "baseUrl": openai_stub.base_url,
            "modelId": "guest-forbidden",
            "apiKey": "sk-guest-forbidden",
            "revision": 0,
        },
        idempotency_key=guest_client.new_key(),
        csrf_token=guest_client.csrf(),
    )
    assert byok_put_status == 403

    c01_rel = get_release_id(guest_client, "c01")
    sess_g = create_session(guest_client, "c01", c01_rel, modality="text")
    sid_g = str(sess_g["sessionId"])
    rev_g = complete_scenario_turns(guest_client, sid_g, initial_revision=int(sess_g["revision"]), max_turns=2)
    report_g = submit_and_wait_report(guest_client, sid_g, revision=rev_g)
    assert report_g["state"] == "REPORT_READY"

    exp_status, _h, exp_body = guest_client.request("GET", f"/api/v1/sessions/{sid_g}/report/export")
    assert exp_status == 200 and isinstance(exp_body, dict)
    assert (exp_body.get("export") or {}).get("deidentified") is True
    assert "releaseId" not in exp_body and "snapshotId" not in exp_body

    # 2. Accounts A & B concurrent C01-v4 with distinct BYOK keys, model IDs & quote tokens
    client_a = ApiClient(harness.base_url)
    client_b = ApiClient(harness.base_url)
    handle_a, _pw_a = register_account(client_a, prefix="t406a")
    handle_b, _pw_b = register_account(client_b, prefix="t406b")
    grant_consents(client_a, "training_notice", "text_egress")
    grant_consents(client_b, "training_notice", "text_egress")

    key_a = "sk-t406-alpha-111111"
    key_b = "sk-t406-beta-222222"
    refs_a: list[str] = []
    refs_b: list[str] = []
    engine = create_engine(db_url)

    try:
        put_byok_slot(
            client_a,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="actor-alpha-t406",
            api_key=key_a,
        )
        put_byok_slot(
            client_a,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="judge-alpha-t406",
            copy_key_from_slot="actor",
        )
        put_byok_slot(
            client_b,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="actor-beta-t406",
            api_key=key_b,
        )
        put_byok_slot(
            client_b,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="judge-beta-t406",
            copy_key_from_slot="actor",
        )

        with engine.connect() as conn:
            refs_a = [
                str(r[0])
                for r in conn.execute(
                    text(
                        "SELECT mc.credential_ref FROM model_connections mc "
                        "JOIN accounts a ON a.principal_id = mc.principal_id "
                        "WHERE a.handle_norm = :h"
                    ),
                    {"h": handle_a.lower()},
                ).fetchall()
            ]
            refs_b = [
                str(r[0])
                for r in conn.execute(
                    text(
                        "SELECT mc.credential_ref FROM model_connections mc "
                        "JOIN accounts a ON a.principal_id = mc.principal_id "
                        "WHERE a.handle_norm = :h"
                    ),
                    {"h": handle_b.lower()},
                ).fetchall()
            ]
        assert len(refs_a) == 2 and len(refs_b) == 2

        # Keep stub model=None so concurrent threads route cleanly by prompt markers
        openai_stub.set_actor_mode("healthy", model=None)
        openai_stub.set_judge_mode("healthy", model=None, default_level=4)

        sess_a = create_session(client_a, "c01", c01_rel, modality="text")
        sess_b = create_session(client_b, "c01", c01_rel, modality="text")
        sid_a = str(sess_a["sessionId"])
        sid_b = str(sess_b["sessionId"])

        def _drive_user(client: ApiClient, sid: str, init_rev: int, token_prefix: str) -> dict[str, Any]:
            rev = init_rev
            for idx, base_ans in enumerate(C01_EIGHT_TURN_ANSWERS, start=1):
                answer = f"[{token_prefix}_{idx}] {base_ans}"
                turn, rev = run_text_turn(client, sid, answer, revision=rev)
                assert turn["state"] == "COMPLETE", f"{token_prefix} turn {idx} failed: {turn}"
            return submit_and_wait_report(client, sid, revision=rev)

        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_a = pool.submit(_drive_user, client_a, sid_a, int(sess_a["revision"]), "ALPHA_T406_QUOTE")
            fut_b = pool.submit(_drive_user, client_b, sid_b, int(sess_b["revision"]), "BETA_T406_QUOTE")
            report_a = fut_a.result(timeout=180.0)
            report_b = fut_b.result(timeout=180.0)

        assert report_a["quality"] == "complete"
        assert report_b["quality"] == "complete"
        assert report_a["generatedBy"]["actorModelId"] == "actor-alpha-t406"
        assert report_a["generatedBy"]["judgeModelId"] == "judge-alpha-t406"
        assert report_b["generatedBy"]["actorModelId"] == "actor-beta-t406"
        assert report_b["generatedBy"]["judgeModelId"] == "judge-beta-t406"

        rep_a_txt = json.dumps(report_a, ensure_ascii=False)
        rep_b_txt = json.dumps(report_b, ensure_ascii=False)
        assert "ALPHA_T406_QUOTE_" in rep_a_txt and "BETA_T406_QUOTE_" not in rep_a_txt
        assert "BETA_T406_QUOTE_" in rep_b_txt and "ALPHA_T406_QUOTE_" not in rep_b_txt

        # Verify stub request routing isolation
        alpha_reqs = [r for r in openai_stub.requests if r.model in ("actor-alpha-t406", "judge-alpha-t406")]
        beta_reqs = [r for r in openai_stub.requests if r.model in ("actor-beta-t406", "judge-beta-t406")]
        assert alpha_reqs and beta_reqs
        assert all(r.authorization == f"Bearer {key_a}" for r in alpha_reqs)
        assert all(r.authorization == f"Bearer {key_b}" for r in beta_reqs)

        # Cross-access isolation: A <-> B and Guest -> A/B all return 404
        for attacker, target_sid in (
            (client_a, sid_b),
            (client_b, sid_a),
            (guest_client, sid_a),
            (guest_client, sid_b),
        ):
            for suffix in ("", "/report", "/report/export"):
                s_cross, _h, _b = attacker.request("GET", f"/api/v1/sessions/{target_sid}{suffix}")
                assert s_cross == 404, f"Expected 404 cross-access on {target_sid}{suffix}, got {s_cross}"

        if has_capability("has_controlled_mode"):
            route_path, method, _op = discover_receipt_export_route(client_a)
            if "{sessionId}" in route_path:
                cross_path = route_path.replace("{sessionId}", sid_b)
                if method == "POST":
                    sc, _h, _b = client_a.write(
                        "POST",
                        cross_path,
                        {"studyPseudonym": "P-CROSS", "studyArm": "control", "timepoint": "T0"},
                        idempotency_key=client_a.new_key(),
                        csrf_token=client_a.csrf(),
                    )
                else:
                    sc, _h, _b = client_a.request("GET", cross_path)
            else:
                sc, _h, _b = client_a.write(
                    "POST",
                    route_path,
                    {"studyPseudonym": "P-CROSS", "studyArm": "control", "timepoint": "T0", "sessionIds": [sid_b]},
                    idempotency_key=client_a.new_key(),
                    csrf_token=client_a.csrf(),
                )
            assert sc in (403, 404), f"Expected 404/403 on cross-user research-receipt export, got {sc}"

        # 3. Account A DELETE /me -> 401 with saved cookie, 404 from B, and WindowsCredentialStore purge
        saved_cookie_a = "; ".join(f"{k}={v}" for k, v in client_a.cookies.items())
        assert saved_cookie_a
        del_status, _h, del_body = client_a.write(
            "DELETE",
            "/api/v1/me",
            None,
            idempotency_key=client_a.new_key(),
            csrf_token=client_a.csrf(),
        )
        assert del_status == 202, f"DELETE /me -> {del_status}: {del_body}"

        # Both cleared client_a and replayed pre-delete cookie must get 401
        assert client_a.request("GET", "/api/v1/me")[0] == 401
        assert (
            client_a.request(
                "GET",
                "/api/v1/me",
                omit_cookies=True,
                headers={"Cookie": saved_cookie_a},
            )[0]
            == 401
        )
        assert (
            client_a.request(
                "GET",
                f"/api/v1/sessions/{sid_a}",
                omit_cookies=True,
                headers={"Cookie": saved_cookie_a},
            )[0]
            == 401
        )
        assert client_b.request("GET", f"/api/v1/sessions/{sid_a}")[0] == 404

        if sys.platform == "win32":
            from career_sim.providers.credentials import WindowsCredentialStore

            store = WindowsCredentialStore()

            def _account_a_creds_purged() -> bool:
                if store.available:
                    for ref in refs_a:
                        if store.read(ref) is not None:
                            return False
                live_targets = snapshot_byok_cmdkey_targets()
                return all(ref not in live_targets for ref in refs_a)

            ApiClient.poll_until(_account_a_creds_purged, timeout=15.0, interval=0.2)

        # Account B's BYOK slots and credentials remain intact until finally cleans up B
        b_slots = client_b.request("GET", "/api/v1/me/model-connections")[2]["slots"]
        assert b_slots["actor"]["hasKey"] is True
        assert b_slots["judge"]["hasKey"] is True
    finally:
        cleanup_byok_slots(client_a)
        cleanup_byok_slots(client_b)
        cleanup_new_cmdkey_targets(before_targets)
        if sys.platform == "win32":
            from career_sim.providers.credentials import WindowsCredentialStore

            store = WindowsCredentialStore()
            for ref in refs_a + refs_b:
                try:
                    store.delete(ref)
                except Exception:
                    pass
        engine.dispose()
        after_targets = snapshot_byok_cmdkey_targets()
        for ref in refs_a + refs_b:
            assert ref not in after_targets, f"T4-06 credential ref {ref} leaked in cmdkey!"
        assert not (after_targets - before_targets), (
            f"Net leaked BYOK cmdkey targets: {after_targets - before_targets}"
        )


@pytest.mark.tier4
@pytest.mark.feature("F03")
@pytest.mark.feature("F06")
@pytest.mark.feature("F08")
@pytest.mark.feature("F09")
@pytest.mark.feature("F14")
@pytest.mark.browser
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_18_scenarios")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_chrome_cdp")
def test_t4_07_browser_full_accessibility_and_resilience_cdp(
    repo_root: Path, pg_instance, app_server_factory, openai_stub, tmp_path: Path
) -> None:
    """T4-07: Keyboard-only CDP journey (/register -> /account -> 18-catalog -> C01 8 turns + Escape + reload -> /report mark -> /progress)."""
    ui_dir = repo_root / "apps" / "desktop" / "out"
    if not (ui_dir / "index.html").is_file():
        pytest.skip("[capability:has_desktop_out] apps/desktop/out/index.html missing")

    before_targets = snapshot_byok_cmdkey_targets()
    harness, _base = start_stubbed_stack(
        pg_instance,
        app_server_factory,
        openai_stub,
        db_name="t4_07",
        seed_mode="all",
        provider_mode="byok",
        set_stub_base_url=True,
        ui_dir=ui_dir,
    )
    openai_stub.set_actor_mode("healthy")
    openai_stub.set_judge_mode("healthy", default_level=4)

    handle = f"t407_{uuid.uuid4().hex[:8]}"
    password = DEFAULT_TEST_PASSWORD
    cdp_script = Path(__file__).resolve().parent / "cdp_accessibility_journey.mjs"
    chrome_dir = tmp_path / "chrome_t407"
    chrome_dir.mkdir(parents=True, exist_ok=True)

    proc = subprocess.Popen(
        [
            "node",
            str(cdp_script),
            "--scenario",
            "t4_07_accessibility_resilience",
            "--url",
            harness.base_url,
            "--handle",
            handle,
            "--password",
            password,
            "--user-data-dir",
            str(chrome_dir),
            "--interactive",
        ],
        cwd=repo_root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    api_client = ApiClient(harness.base_url)
    try:
        assert proc.stdout is not None and proc.stdin is not None
        line1 = proc.stdout.readline()
        assert line1, f"CDP exited before handshake 1; stderr={proc.stderr.read() if proc.stderr else ''}"
        ev1 = json.loads(line1)
        assert ev1.get("event") == "registered_and_consented", f"Unexpected event 1: {ev1}"
        session_cookie = str(ev1.get("sessionCookie") or "")
        assert session_cookie, f"Missing sessionCookie in event 1: {ev1}"
        api_client.cookies["session"] = session_cookie
        me_status, _h, _me = api_client.request("GET", "/api/v1/me")
        assert me_status == 200, f"Shared session cookie rejected by /api/v1/me: {me_status}"
        put_byok_slot(
            api_client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t407",
            api_key="sk-t407-12345678",
        )
        put_byok_slot(
            api_client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t407",
            copy_key_from_slot="actor",
        )

        proc.stdin.write(json.dumps({"action": "continue_to_catalog"}) + "\n")
        proc.stdin.flush()

        line2 = proc.stdout.readline()
        assert line2, f"CDP exited before handshake 2; stderr={proc.stderr.read() if proc.stderr else ''}"
        ev2 = json.loads(line2)
        assert ev2.get("event") == "report_verified", f"Unexpected event 2: {ev2}"
        if ev2.get("sessionCookie"):
            api_client.cookies["session"] = str(ev2["sessionCookie"])

        # Complete 2nd comparable C01-v4 session so /progress has 2 chronological points
        c01_rel = get_release_id(api_client, "c01")
        sess2 = create_session(api_client, "c01", c01_rel, modality="text")
        rev2 = complete_scenario_turns(api_client, str(sess2["sessionId"]), initial_revision=int(sess2["revision"]))
        rep2 = submit_and_wait_report(api_client, str(sess2["sessionId"]), revision=rev2)
        assert rep2["quality"] == "complete"

        proc.stdin.write(json.dumps({"action": "continue_to_progress"}) + "\n")
        proc.stdin.flush()

        stdout_rest, stderr_rest = proc.communicate(timeout=180)
        assert proc.returncode == 0, f"CDP journey failed:\n{stdout_rest}\n{stderr_rest}"
        final_lines = [ln for ln in stdout_rest.strip().splitlines() if ln.strip()]
        assert final_lines, f"Missing final JSON from CDP: stderr={stderr_rest}"
        result = json.loads(final_lines[-1])
        assert result.get("ok") is True, f"CDP accessibility/resilience checks failed: {result}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=10)
        try:
            if api_client.request("GET", "/api/v1/me")[0] != 200:
                api_client.login(handle, password)
        except Exception:
            pass
        cleanup_byok_slots(api_client)
        cleanup_new_cmdkey_targets(before_targets)


@pytest.mark.tier4
@pytest.mark.feature("F01")
@pytest.mark.feature("F02")
@pytest.mark.feature("F08")
@pytest.mark.feature("F11")
@pytest.mark.feature("F14")
@pytest.mark.postgres
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_git_baseline")
@pytest.mark.requires_capability("has_root_cleanup")
@pytest.mark.requires_capability("has_18_scenarios")
@pytest.mark.requires_capability("has_research_receipt_cli")
@pytest.mark.requires_capability("has_full_metrics_ci_holm")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_tauri_bundle")
def test_t4_08_full_baseline_quality_gate_and_release_parity(repo_root: Path, tmp_path: Path) -> None:
    """T4-08: Full 8-gate release parity verification (Git, VERSION/alembic, contracts, <10s content, research, PG, pnpm, cargo)."""
    # Gate 1: Clean Git baseline on main
    from fixtures.capability import check_git_baseline_cleanliness

    ok_before, reason_before, untracked_before = check_git_baseline_cleanliness(repo_root)
    assert ok_before, f"Dirty git tree before gate run: {reason_before}"

    # Gate 2: VERSION.md migration head matches alembic heads & highest migration file
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    cfg = Config(str(repo_root / "services" / "platform" / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "services" / "platform" / "migrations"))
    heads = ScriptDirectory.from_config(cfg).get_heads()
    assert len(heads) == 1, f"Expected single Alembic head, got {heads}"
    versions_dir = repo_root / "services" / "platform" / "migrations" / "versions"
    revs = sorted(m.group(1) for p in versions_dir.iterdir() if p.is_file() and (m := _MIGRATION_FILE_RE.match(p.name)))
    latest_rev = revs[-1]
    assert heads[0].startswith(latest_rev) or heads[0] == latest_rev
    version_text = (repo_root / "VERSION.md").read_text(encoding="utf-8")
    ver_heads = _VERSION_HEAD_RE.findall(version_text)
    assert ver_heads and all(h == latest_rev for h in ver_heads), f"VERSION.md heads {ver_heads} != {latest_rev}"

    # Gate 3: Contracts validator
    c_res = run_cli([sys.executable, str(repo_root / "contracts" / "tools" / "validate_contracts.py")], timeout=60.0)
    assert c_res.returncode == 0, f"validate_contracts failed:\n{c_res.stdout}\n{c_res.stderr}"
    assert "0 项失败" in c_res.stdout and "全部通过" in c_res.stdout

    # Gate 4: Content validator (<10s, 18 scenarios, fixtures & negative cases)
    t0 = time.monotonic()
    v_res = run_cli(
        [sys.executable, str(CONTENT_DIR / "tools" / "validate_content.py"), "--self-test", "--check-fixture"],
        timeout=30.0,
    )
    elapsed = time.monotonic() - t0
    assert v_res.returncode == 0, f"validate_content failed:\n{v_res.stdout}\n{v_res.stderr}"
    assert elapsed < 10.0, f"validate_content took {elapsed:.2f}s (>= 10.0s)"
    assert "完全一致" in v_res.stdout and "按预期报错" in v_res.stdout and "全部通过" in v_res.stdout

    # Gate 5: Research pytest suite (basetemp in ASCII tmp_path)
    r_tmp = tmp_path / "research_basetemp"
    deps_str = str(repo_root / "services" / "platform" / ".deps")
    existing_pp = os.environ.get("PYTHONPATH", "")
    r_pp = os.pathsep.join([deps_str, existing_pp]) if existing_pp else deps_str
    r_res = run_cli(
        [sys.executable, "-m", "pytest", "research", "-p", "no:cacheprovider", "--basetemp", str(r_tmp), "-q"],
        cwd=repo_root,
        env={"PYTHONPATH": r_pp},
        timeout=120.0,
    )
    assert r_res.returncode == 0, f"pytest research failed:\n{r_res.stdout}\n{r_res.stderr}"

    # Gate 6: jsonschema available via .deps + full PostgreSQL suite (default %TEMP% mode, no --safe-copy)
    deps_str = str(repo_root / "services" / "platform" / ".deps")
    if deps_str not in sys.path:
        sys.path.append(deps_str)
    assert importlib.util.find_spec("jsonschema") is not None, "jsonschema missing from platform/.deps"
    pg_res = run_cli([sys.executable, str(repo_root / "qa" / "run_postgres_checks.py"), "-ra"], timeout=1000.0)
    assert pg_res.returncode == 0, f"run_postgres_checks failed:\n{pg_res.stdout}\n{pg_res.stderr}"

    # Gate 7: Frontend verify (lint + typecheck + test:ui + check:contrast + build)
    pnpm_bin = shutil.which("pnpm")
    assert pnpm_bin, "pnpm not found on PATH"
    fe_res = run_cli([pnpm_bin, "--dir", str(repo_root / "apps" / "desktop"), "verify"], timeout=300.0)
    assert fe_res.returncode == 0, f"pnpm verify failed:\n{fe_res.stdout}\n{fe_res.stderr}"

    # Gate 8: Cargo check + frozen dist catalog parity + clean git status after gates
    cargo_res = run_cli(
        [
            "cargo",
            "check",
            "--manifest-path",
            str(repo_root / "apps" / "desktop" / "src-tauri" / "Cargo.toml"),
            "--locked",
            "--offline",
        ],
        timeout=180.0,
    )
    assert cargo_res.returncode == 0, f"cargo check failed:\n{cargo_res.stdout}\n{cargo_res.stderr}"

    dist_catalog = json.loads(
        (repo_root / "services" / "platform" / "packaging" / "dist" / "career-sim" / "content" / "catalog.json").read_text(
            encoding="utf-8"
        )
    )
    src_catalog = json.loads((CONTENT_DIR / "catalog.json").read_text(encoding="utf-8"))
    assert dist_catalog == src_catalog and len(src_catalog.get("packs") or []) == 18

    pkg_ver = json.loads((repo_root / "apps" / "desktop" / "package.json").read_text(encoding="utf-8")).get("version")
    tauri_ver = json.loads((repo_root / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8")).get(
        "version"
    )
    assert pkg_ver and pkg_ver == tauri_ver and str(pkg_ver) in version_text

    ok_after, reason_after, untracked_after = check_git_baseline_cleanliness(repo_root)
    assert ok_after, f"Quality gates dirtied git tree: {reason_after}"
    assert untracked_after == untracked_before, (
        f"Quality gates added/removed untracked files: before={untracked_before!r}, after={untracked_after!r}"
    )


@pytest.mark.tier4
@pytest.mark.feature("F05")
@pytest.mark.feature("F07")
@pytest.mark.feature("F15")
@pytest.mark.browser
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_local_asr")
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_chrome_cdp")
def test_t4_09_browser_zero_config_local_voice_tts_and_report_cdp(
    repo_root: Path, pg_instance, app_server_factory, tmp_path: Path
) -> None:
    """T4-09: Full browser CDP journey with zero-config local ASR, opt-in local TTS, AcousticMetricsCard, and report export."""
    ui_dir = repo_root / "apps" / "desktop" / "out"
    if not (ui_dir / "index.html").is_file():
        pytest.skip("[capability:has_desktop_out] apps/desktop/out/index.html missing")

    harness, _client = start_stubbed_stack(
        pg_instance,
        app_server_factory,
        None,
        db_name="t4_09",
        seed_mode="default",
        provider_mode="auto",
        set_stub_base_url=False,
        ui_dir=ui_dir,
    )

    audio_path = tmp_path / "spoken_zh_t409.wav"
    audio_path.write_bytes(make_spoken_zh_wav())
    chrome_dir = tmp_path / "chrome_t409"
    chrome_dir.mkdir(parents=True, exist_ok=True)
    download_dir = tmp_path / "dl_t409"
    download_dir.mkdir(parents=True, exist_ok=True)

    handle = f"t409_{uuid.uuid4().hex[:8]}"
    cdp_script = Path(__file__).resolve().parent / "cdp_accessibility_journey.mjs"
    proc = subprocess.run(
        [
            "node",
            str(cdp_script),
            "--scenario",
            "t4_09_voice_local_tts",
            "--url",
            harness.base_url,
            "--handle",
            handle,
            "--password",
            DEFAULT_TEST_PASSWORD,
            "--user-data-dir",
            str(chrome_dir),
            "--download-dir",
            str(download_dir),
            "--audio-file",
            str(audio_path),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180.0,
        check=False,
    )
    assert proc.returncode == 0, f"T4-09 CDP failed:\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    lines = [ln for ln in proc.stdout.strip().splitlines() if ln.strip()]
    assert lines, f"Missing final JSON from T4-09 CDP: stderr={proc.stderr}"
    result = json.loads(lines[-1])
    assert result.get("ok") is True, f"T4-09 CDP checks failed: {result}"
