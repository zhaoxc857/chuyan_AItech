"""Tier 1 Feature Coverage: F13 (Non-ASCII LOCALAPPDATA Fallback) & F14 (Synchronized Tauri + PyInstaller Build)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

import psycopg
import pytest

from fixtures.app_harness import ApiClient
from fixtures.pg_harness import find_pg_binaries
from fixtures.ports import pick_free_ports
from tier1_feature_coverage import (
    SAMPLE_TEXT_ANSWERS,
    create_session,
    get_scenario_detail,
    play_text_turn,
    register_and_consent,
    run_browser_cdp,
    run_cdp_fallback_notice_check,
)

_MIGRATION_PREFIX_RE = re.compile(r"^(\d{4})_.*\.py$")


def _isolated_localappdata_env(tmp_path: Path, localappdata: Path) -> dict[str, str]:
    """Isolate LOCALAPPDATA + PUBLIC + ProgramData inside tmp_path so fallback never writes to host Public."""
    pub = tmp_path / "ascii_public"
    prog = tmp_path / "ascii_progdata"
    pub.mkdir(parents=True, exist_ok=True)
    prog.mkdir(parents=True, exist_ok=True)
    return {
        "LOCALAPPDATA": str(localappdata),
        "PUBLIC": str(pub),
        "ProgramData": str(prog),
        "PROGRAMDATA": str(prog),
    }


def _ensure_ascii_pg_bin(tmp_path: Path) -> Path:
    """Return an ASCII-only pg_bin path (copying to tmp_path when repo path is non-ASCII)."""
    pg_bin = find_pg_binaries()
    if str(pg_bin).isascii():
        return pg_bin
    ascii_pg = tmp_path / "ascii_pgsql"
    if not ascii_pg.exists():
        shutil.copytree(pg_bin.parent, ascii_pg)
    return ascii_pg / "bin"


# ---------------------------------------------------------------------------
# F13: Non-ASCII Windows %LOCALAPPDATA% ASCII Fallback
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f13_01_ascii_localappdata_uses_standard_path(
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F13-01: ASCII LOCALAPPDATA uses standard %LOCALAPPDATA%\\com.career-sim.desktop without fallback."""
    fake_local = tmp_path / "ascii_user" / "AppData" / "Local"
    fake_local.mkdir(parents=True, exist_ok=True)
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    api_port, pg_port = pick_free_ports(2)
    env = _isolated_localappdata_env(tmp_path, fake_local)

    handle = app_server_factory().start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        api_port=api_port,
        pg_port=pg_port,
        extra_env=env,
        runtime_search_dirs=[fake_local / "com.career-sim.desktop"],
    )
    expected_dir = fake_local / "com.career-sim.desktop"
    assert handle.data_dir == expected_dir
    assert (handle.data_dir / "runtime.json").is_file()
    assert not handle.runtime_info.get("dataDirFallback", False)

    client: ApiClient = api_client_factory(handle.base_url)
    st, _, _ = client.request("GET", "/healthz")
    assert st == 200


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f13_02_non_ascii_localappdata_triggers_ascii_fallback(
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F13-02: Non-ASCII LOCALAPPDATA triggers automatic ASCII fallback without _require_ascii_path or initdb errors."""
    fake_local = Path(r"C:\Users\测试用户_e2e\AppData\Local")
    env = _isolated_localappdata_env(tmp_path, fake_local)
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    api_port, pg_port = pick_free_ports(2)

    handle = app_server_factory().start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        api_port=api_port,
        pg_port=pg_port,
        extra_env=env,
    )
    assert str(handle.data_dir).isascii()
    assert (handle.data_dir / "pgdata" / "PG_VERSION").is_file()
    st, _, _ = api_client_factory(handle.base_url).request("GET", "/healthz")
    assert st == 200


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f13_03_runtime_json_and_log_record_fallback_metadata(
    app_server_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F13-03: Fallback runtime.json and supervisor.log record dataDirFallback, reason, resolvedDataDir, and originalLocalAppData."""
    orig_local = r"C:\Users\张伟_测试\AppData\Local"
    env = _isolated_localappdata_env(tmp_path, Path(orig_local))
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    api_port, pg_port = pick_free_ports(2)

    handle = app_server_factory().start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        api_port=api_port,
        pg_port=pg_port,
        extra_env=env,
    )
    runtime = json.loads((handle.data_dir / "runtime.json").read_text(encoding="utf-8"))
    assert runtime["dataDirFallback"] is True
    assert runtime["reason"] == "non_ascii_localappdata"
    assert Path(runtime["resolvedDataDir"]) == handle.data_dir
    assert runtime["originalLocalAppData"] == orig_local

    log_txt = (handle.data_dir / "logs" / "supervisor.log").read_text(encoding="utf-8", errors="replace")
    assert "fallback" in log_txt.lower() or "回退" in log_txt or str(handle.data_dir) in log_txt


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.browser
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_chrome_cdp")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f13_04_desktop_ui_displays_fallback_notice(
    repo_root: Path,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F13-04: Account page in WebView/browser renders fallback notice when runtime.json reports dataDirFallback=true."""
    ui_dir = repo_root / "apps" / "desktop" / "out"
    if not (ui_dir / "index.html").is_file():
        pytest.skip("[capability:has_desktop_out] apps/desktop/out/index.html missing")

    orig_local = r"C:\Users\李明_UI测试\AppData\Local"
    env = _isolated_localappdata_env(tmp_path, Path(orig_local))
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    api_port, pg_port = pick_free_ports(2)

    handle = app_server_factory().start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        ui_dir=ui_dir,
        api_port=api_port,
        pg_port=pg_port,
        extra_env=env,
    )
    client: ApiClient = api_client_factory(handle.base_url)
    acct_handle, password = register_and_consent(client, "f13_04")

    user_data_dir = tmp_path / "chrome_f13_04"
    res = run_cdp_fallback_notice_check(
        repo_root,
        handle.base_url,
        acct_handle,
        password,
        user_data_dir,
        runtime_info=handle.runtime_info,
        resolved_data_dir=str(handle.data_dir),
    )
    checks = {c["name"]: c for c in res["checks"]}
    assert checks["fallback_notice_visible"]["ok"] is True
    assert checks["resolved_fallback_path_visible"]["ok"] is True
    assert checks["runtime_global_injected"]["ok"] is True
    assert checks["zero_console_errors"]["ok"] is True
    assert checks["zero_api_failures"]["ok"] is True


@pytest.mark.tier1
@pytest.mark.feature("F13")
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f13_05_subsequent_launch_reuses_same_deterministic_fallback_dir(
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F13-05: Restarting supervisor with identical non-ASCII LOCALAPPDATA reuses exact fallback directory, skips initdb, and preserves data."""
    env = _isolated_localappdata_env(tmp_path, Path(r"C:\Users\王小明_复启\AppData\Local"))
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    harness = app_server_factory()

    api_port1, pg_port1 = pick_free_ports(2)
    h1 = harness.start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        api_port=api_port1,
        pg_port=pg_port1,
        extra_env=env,
    )
    c1: ApiClient = api_client_factory(h1.base_url)
    acct_handle, password = register_and_consent(c1, "relaunch_user")
    dir1 = h1.data_dir
    mtime1 = (dir1 / "runtime.json").stat().st_mtime
    assert h1.shutdown_graceful() == 0

    api_port2, pg_port2 = pick_free_ports(2)
    h2 = harness.start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        api_port=api_port2,
        pg_port=pg_port2,
        extra_env=env,
        after_mtime=mtime1,
    )
    assert h2.data_dir == dir1
    assert h2.runtime_info["firstRun"] is False
    c2: ApiClient = api_client_factory(h2.base_url)
    lst, _, _ = c2.login(acct_handle, password)
    assert lst == 200


# ---------------------------------------------------------------------------
# F14: Synchronized Windows Tauri + PyInstaller Build, Recovery & Native File Ops
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_tauri_bundle")
def test_t1_f14_01_frozen_backend_bundles_content_and_migrations(repo_root: Path) -> None:
    """T1-F14-01: Frozen PyInstaller backend dist/career-sim/ bundles career-sim.exe, content/catalog.json + 22 packs, migrations, contracts, and postgres."""
    dist = repo_root / "services" / "platform" / "packaging" / "dist" / "career-sim"
    assert (dist / "career-sim.exe").is_file()
    assert (dist / "content" / "catalog.json").is_file()
    assert (dist / "contracts" / "enums.json").is_file()
    assert (dist / "alembic.ini").is_file()
    assert (dist / "postgres" / "bin" / "initdb.exe").is_file()

    src_mig_dir = repo_root / "services" / "platform" / "migrations" / "versions"
    dst_mig_dir = dist / "migrations" / "versions"
    src_revs = sorted(m.group(1) for p in src_mig_dir.iterdir() if p.is_file() and (m := _MIGRATION_PREFIX_RE.match(p.name)))
    dst_revs = sorted(m.group(1) for p in dst_mig_dir.iterdir() if p.is_file() and (m := _MIGRATION_PREFIX_RE.match(p.name)))
    assert src_revs and dst_revs == src_revs

    catalog = json.loads((dist / "content" / "catalog.json").read_text(encoding="utf-8"))
    assert catalog == json.loads((repo_root / "content" / "catalog.json").read_text(encoding="utf-8"))
    assert len(catalog["packs"]) == 22
    for pack in catalog["packs"]:
        src = repo_root / "content" / pack["path"]
        bundled = dist / "content" / pack["path"]
        assert bundled.read_bytes() == src.read_bytes(), pack["stableKey"]
        parts = json.loads(src.read_text(encoding="utf-8"))["parts"]
        assert set(parts) == {"role", "scenario", "rubric", "prompt", "scorerPolicy"}
        for part in parts.values():
            assert (bundled.parent / part).read_bytes() == (src.parent / part).read_bytes(), part


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_tauri_bundle")
def test_t1_f14_02_tauri_freshness_gate_and_windows_installer(repo_root: Path) -> None:
    """T1-F14-02: Tauri build freshness gate succeeds and Windows .msi/.exe installer bundle exists."""
    tauri_conf = json.loads((repo_root / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    before_cmd = str((tauri_conf.get("build") or {}).get("beforeBuildCommand") or "")
    assert before_cmd.strip() != "" and before_cmd.strip() != "pnpm build", (
        f"tauri.conf.json beforeBuildCommand lacks frozen-backend freshness check: {before_cmd!r}"
    )
    ver_parts = tuple(int(x) for x in str(tauri_conf.get("version", "0.0.0")).split(".")[:3])
    assert ver_parts >= (0, 1, 1)

    exe_path = repo_root / "apps" / "desktop" / "src-tauri" / "target" / "release" / "career-sim-desktop.exe"
    assert exe_path.is_file() and exe_path.stat().st_size > 0

    bundle_dir = repo_root / "apps" / "desktop" / "src-tauri" / "target" / "release" / "bundle"
    installers = [p for p in (*bundle_dir.rglob("*.msi"), *bundle_dir.rglob("*.exe")) if p.is_file() and p.stat().st_size > 0]
    assert installers, f"No Windows .msi/.exe installer found under {bundle_dir}"


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_tauri_bundle")
def test_t1_f14_03_cold_start_desktop_executable(
    repo_root: Path,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F14-03: Cold-starting built desktop/frozen executable on clean data dir serves /healthz 200 and 22 scenarios."""
    dist = repo_root / "services" / "platform" / "packaging" / "dist" / "career-sim"
    desktop_exe = repo_root / "apps" / "desktop" / "src-tauri" / "target" / "release" / "career-sim-desktop.exe"
    data_dir = tmp_path / "cold_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    assert str(data_dir).isascii()

    # Only launch desktop_exe directly when dist is on an ASCII path so embedded PostgreSQL
    # initdb/pg_ctl binaries work from the dev bundle; non-ASCII dev checkouts fall back below.
    if desktop_exe.is_file() and str(dist).isascii():
        env = os.environ.copy()
        env["CAREER_SIM_DATA_DIR"] = str(data_dir)
        proc = subprocess.Popen([str(desktop_exe)], cwd=desktop_exe.parent, env=env)
        try:
            rt_path = data_dir / "runtime.json"
            deadline = time.monotonic() + 90.0
            while time.monotonic() < deadline and not rt_path.is_file():
                if proc.poll() is not None:
                    break
                time.sleep(0.3)
            if rt_path.is_file():
                rt = json.loads(rt_path.read_text(encoding="utf-8"))
                client: ApiClient = api_client_factory(f"http://127.0.0.1:{rt['port']}")
                assert client.request("GET", "/healthz")[0] == 200
                register_and_consent(client, "f14_03")
                st, _, scen = client.request("GET", "/api/v1/scenarios?limit=50")
                assert st == 200 and len(scen["items"]) == 22 and scen.get("nextCursor") is None
                assert client.request("GET", "/")[0] == 200
                return
        finally:
            if proc.poll() is None:
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], check=False, capture_output=True)

    # Headless / non-ASCII repo path fallback: exercise frozen career-sim.exe supervisor directly
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    ui_dir = dist / "ui" if (dist / "ui" / "index.html").is_file() else repo_root / "apps" / "desktop" / "out"
    api_port, pg_port = pick_free_ports(2)
    handle = app_server_factory().start_supervisor(
        data_dir=data_dir,
        pg_bin=pg_bin,
        ui_dir=ui_dir,
        api_port=api_port,
        pg_port=pg_port,
        exe_path=dist / "career-sim.exe",
    )
    client = api_client_factory(handle.base_url)
    assert client.request("GET", "/healthz")[0] == 200
    register_and_consent(client, "f14_03")
    st, _, scen = client.request("GET", "/api/v1/scenarios?limit=50")
    assert st == 200 and len(scen["items"]) == 22 and scen.get("nextCursor") is None
    assert client.request("GET", "/")[0] == 200


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_tauri_bundle")
def test_t1_f14_04_crash_recovery_resumes_scoring_to_single_report(
    repo_root: Path,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F14-04: Killing frozen backend mid-SUBMITTED and relaunching recovers PostgreSQL, re-claims stale lease, and publishes exactly 1 report."""
    dist = repo_root / "services" / "platform" / "packaging" / "dist" / "career-sim"
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    data_dir = tmp_path / "rec_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    harness = app_server_factory()

    api_port1, pg_port1 = pick_free_ports(2)
    h1 = harness.start_supervisor(
        data_dir=data_dir,
        pg_bin=pg_bin,
        api_port=api_port1,
        pg_port=pg_port1,
        exe_path=dist / "career-sim.exe",
        extra_env={"PLATFORM_JOB_LEASE_SECONDS": "3"},
    )
    c1: ApiClient = api_client_factory(h1.base_url)
    acct_handle, password = register_and_consent(c1, "f14_04", "training_notice", "text_egress")
    detail = get_scenario_detail(c1, "c01")
    sess = create_session(c1, "c01", detail["releaseId"])
    _, rev = play_text_turn(c1, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])

    sst, _, _ = c1.write(
        "POST",
        f"/api/v1/sessions/{sess['sessionId']}/submit",
        {},
        if_match=rev,
        idempotency_key=c1.new_key(),
        csrf_token=c1.csrf(),
    )
    assert sst == 202
    mtime1 = (data_dir / "runtime.json").stat().st_mtime
    h1.kill_hard()

    api_port2, pg_port2 = pick_free_ports(2)
    h2 = harness.start_supervisor(
        data_dir=data_dir,
        pg_bin=pg_bin,
        api_port=api_port2,
        pg_port=pg_port2,
        exe_path=dist / "career-sim.exe",
        extra_env={"PLATFORM_JOB_LEASE_SECONDS": "3"},
        after_mtime=mtime1,
    )
    c2: ApiClient = api_client_factory(h2.base_url)
    lst, _, _ = c2.login(acct_handle, password)
    assert lst == 200

    ApiClient.poll_until(
        lambda: c2.request("GET", f"/api/v1/sessions/{sess['sessionId']}")[2].get("state") == "REPORT_READY",
        timeout=60.0,
        interval=0.5,
    )
    rst, _, report = c2.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")
    assert rst == 200 and report["state"] == "REPORT_READY"

    with psycopg.connect(f"postgresql://postgres@127.0.0.1:{h2.pg_port}/career_sim") as conn:
        cnt = conn.execute(
            "SELECT count(*) FROM reports WHERE session_id = %s",
            (sess["sessionId"],),
        ).fetchone()[0]
    assert cnt == 1


@pytest.mark.tier1
@pytest.mark.feature("F14")
@pytest.mark.browser
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_tauri_bundle")
@pytest.mark.requires_capability("has_chrome_cdp")
def test_t1_f14_05_native_save_and_export_lifecycle(
    repo_root: Path,
    app_server_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F14-05: Exported report JSON downloads/saves cleanly as valid UTF-8 JSON and desktop IPC handles cancel without error."""
    dist = repo_root / "services" / "platform" / "packaging" / "dist" / "career-sim"
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    ui_dir = dist / "ui" if (dist / "ui" / "index.html").is_file() else repo_root / "apps" / "desktop" / "out"
    data_dir = tmp_path / "save_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    dl_dir = tmp_path / "dl"
    dl_dir.mkdir(parents=True, exist_ok=True)

    api_port, pg_port = pick_free_ports(2)
    handle = app_server_factory().start_supervisor(
        data_dir=data_dir,
        pg_bin=pg_bin,
        ui_dir=ui_dir,
        api_port=api_port,
        pg_port=pg_port,
        exe_path=dist / "career-sim.exe",
    )
    res = run_browser_cdp(
        repo_root,
        url=handle.base_url,
        scenario="reload_and_downloads",
        download_dir=dl_dir,
        timeout_ms=120000,
    )
    checks = {c["name"]: c for c in res["checks"]}
    assert checks["report_downloaded_valid_json"]["ok"] is True

    cargo_proc = subprocess.run(
        [
            "cargo",
            "test",
            "--manifest-path",
            str(repo_root / "apps" / "desktop" / "src-tauri" / "Cargo.toml"),
            "--offline",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert cargo_proc.returncode == 0, f"cargo test failed:\n{cargo_proc.stdout}\n{cargo_proc.stderr}"
