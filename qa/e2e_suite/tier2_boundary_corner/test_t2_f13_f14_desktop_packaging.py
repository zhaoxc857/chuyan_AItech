"""Tier 2 Boundary & Corner Cases: F13 (Non-ASCII LOCALAPPDATA Fallback) & F14 (Desktop Packaging & Native File Ops)."""

from __future__ import annotations

import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

import pytest

from fixtures.app_harness import ApiClient, SupervisorHandle
from fixtures.pg_harness import find_pg_binaries
from fixtures.ports import is_port_open, pick_free_port, pick_free_ports
from tier2_boundary_corner import (
    SAMPLE_TEXT_ANSWERS,
    create_session,
    get_release_id,
    play_text_turn,
    register_with_consents,
)

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _ensure_ascii_pg_bin(tmp_path: Path) -> Path:
    """Provide an ASCII pg_bin path by copying PostgreSQL binaries if repo path contains non-ASCII chars."""
    pg_bin = find_pg_binaries()
    if str(pg_bin).isascii():
        return pg_bin
    ascii_pg = tmp_path / "ascii_pgsql"
    if not ascii_pg.exists():
        shutil.copytree(pg_bin.parent, ascii_pg)
    return ascii_pg / "bin"


def _isolated_env(
    tmp_path: Path,
    *,
    localappdata: Path,
    public_dir: Path | None = None,
    progdata_dir: Path | None = None,
) -> dict[str, str]:
    pub = public_dir if public_dir is not None else (tmp_path / "ascii_public")
    prog = progdata_dir if progdata_dir is not None else (tmp_path / "ascii_progdata")
    user_prof = tmp_path / "ascii_userprofile"
    user_prof.mkdir(parents=True, exist_ok=True)
    return {
        "LOCALAPPDATA": str(localappdata),
        "APPDATA": str(localappdata.parent / "Roaming"),
        "USERPROFILE": str(user_prof),
        "PUBLIC": str(pub),
        "ProgramData": str(prog),
        "PROGRAMDATA": str(prog),
    }


# ---------------------------------------------------------------------------
# F13: Non-ASCII Windows %LOCALAPPDATA% ASCII Fallback (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.postgres
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f13_01_non_ascii_localappdata_falls_back_when_8dot3_unavailable(
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-F13-01: Non-ASCII LOCALAPPDATA falls back to an ASCII directory and boots PG + API cleanly."""
    local_app = tmp_path / "中文测试_用户名" / "AppData" / "Local"
    pub_root = tmp_path / "ascii_public"
    prog_root = tmp_path / "ascii_progdata"
    pub_root.mkdir(parents=True, exist_ok=True)
    prog_root.mkdir(parents=True, exist_ok=True)

    env = _isolated_env(tmp_path, localappdata=local_app, public_dir=pub_root, progdata_dir=prog_root)
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    api_port, pg_port = pick_free_ports(2)

    handle = app_server_factory().start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        api_port=api_port,
        pg_port=pg_port,
        extra_env=env,
        runtime_search_dirs=[pub_root / "CareerSimDesktop", prog_root / "CareerSimDesktop"],
    )
    assert str(handle.data_dir).isascii()
    assert handle.runtime_info.get("dataDirFallback") is True
    assert handle.runtime_info.get("reason") == "non_ascii_localappdata"

    st, _, _ = api_client_factory(handle.base_url).request("GET", "/healthz")
    assert st == 200


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.baseline
@pytest.mark.desktop
def test_t2_f13_02_explicit_non_ascii_career_sim_data_dir_rejected(
    repo_root: Path,
    tmp_path: Path,
) -> None:
    """T2-F13-02: Explicit non-ASCII CAREER_SIM_DATA_DIR / --data-dir fails fast with clear error log and no runtime.json."""
    bad_dir = tmp_path / "中文目录"
    bad_dir.mkdir(parents=True, exist_ok=True)
    pg_bin = tmp_path / "pgbin"
    pg_bin.mkdir(parents=True, exist_ok=True)

    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("PLATFORM_", "PG", "PYTEST_"))
    }
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["CAREER_SIM_DATA_DIR"] = str(bad_dir)
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(repo_root / "services" / "platform" / "src"),
            str(repo_root / "services" / "platform" / ".deps"),
        ]
    )

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "career_sim",
            "supervisor",
            "--data-dir",
            str(bad_dir),
            "--pg-bin",
            str(pg_bin),
        ],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 1
    log_path = bad_dir / "logs" / "supervisor.log"
    assert log_path.is_file()
    assert "数据目录 含非 ASCII 字符" in log_path.read_text(encoding="utf-8", errors="replace")
    assert not (bad_dir / "runtime.json").exists()


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f13_03_unwritable_fallback_candidate_skips_to_next_or_fails_cleanly(
    repo_root: Path,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-F13-03: Unwritable first fallback candidate skips cleanly to next writable ASCII location, or fails fast if all blocked."""
    local_app = tmp_path / "用户甲" / "AppData" / "Local"
    blocked_pub = tmp_path / "blocked_public_file"
    blocked_pub.write_text("file-blocking-mkdir", encoding="utf-8")
    prog_root = tmp_path / "writable_progdata"
    prog_root.mkdir(parents=True, exist_ok=True)

    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    api_port, pg_port = pick_free_ports(2)
    env1 = _isolated_env(tmp_path, localappdata=local_app, public_dir=blocked_pub, progdata_dir=prog_root)

    handle = app_server_factory().start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        api_port=api_port,
        pg_port=pg_port,
        extra_env=env1,
        runtime_search_dirs=[prog_root / "CareerSimDesktop"],
    )
    assert str(prog_root) in str(handle.data_dir)
    assert (handle.data_dir / "runtime.json").is_file()
    assert api_client_factory(handle.base_url).request("GET", "/healthz")[0] == 200
    handle.stop()

    # Subcase 2: block ALL fallback candidates -> must exit non-zero cleanly without hanging
    sub2 = tmp_path / "sub2_all_blocked"
    sub2.mkdir(parents=True, exist_ok=True)
    local_app_2 = sub2 / "用户甲" / "AppData" / "Local"
    blocked_pub_2 = sub2 / "blocked_public_file"
    blocked_pub_2.write_text("file-blocking-mkdir", encoding="utf-8")
    blocked_prog = sub2 / "blocked_prog_file"
    blocked_prog.write_text("file-blocking-mkdir", encoding="utf-8")
    blocked_drive = sub2 / "blocked_drive_file"
    blocked_drive.write_text("file-blocking-mkdir", encoding="utf-8")
    blocked_home = sub2 / "blocked_home_file"
    blocked_home.write_text("file-blocking-mkdir", encoding="utf-8")

    env2 = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("PLATFORM_", "PG", "PYTEST_", "CAREER_SIM_"))
    }
    env2.update(
        {
            "PYTHONUTF8": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONPATH": os.pathsep.join(
                [str(repo_root / "services" / "platform" / "src"), str(repo_root / "services" / "platform" / ".deps")]
            ),
            "LOCALAPPDATA": str(local_app_2),
            "PUBLIC": str(blocked_pub_2),
            "ProgramData": str(blocked_prog),
            "PROGRAMDATA": str(blocked_prog),
            "SystemDrive": str(blocked_drive),
            "SYSTEMDRIVE": str(blocked_drive),
            "USERPROFILE": str(blocked_home),
            "HOME": str(blocked_home),
        }
    )
    proc = subprocess.run(
        [sys.executable, "-m", "career_sim", "supervisor", "--pg-bin", str(pg_bin)],
        cwd=repo_root,
        env=env2,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=25,
        check=False,
    )
    assert proc.returncode != 0
    assert not list(sub2.rglob("runtime.json"))
    log_texts = "\n".join(
        p.read_text(encoding="utf-8", errors="replace") for p in sub2.rglob("*.log")
    )
    diag = f"{proc.stderr}\n{proc.stdout}\n{log_texts}"
    assert any(
        tok in diag
        for tok in (
            "ASCII",
            "ascii",
            "数据目录",
            "回退",
            "不可写",
            "权限",
            "无法",
            "fallback",
            "writable",
            "Permission",
            "FileExistsError",
            "RuntimeError",
        )
    ), f"Expected fallback/permission error diagnostic, got:\n{diag}"


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.postgres
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f13_04_non_ascii_install_dir_and_localappdata_junction_succeeds(
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-F13-04: Non-ASCII PG install dir bridged via ASCII NTFS junction + non-ASCII LOCALAPPDATA boots cleanly."""
    pg_src_bin = find_pg_binaries()
    non_ascii_pg = tmp_path / "中文安装目录" / "postgres"
    shutil.copytree(pg_src_bin.parent, non_ascii_pg)

    ascii_junction = tmp_path / "ascii_bridge" / "pgsql"
    ascii_junction.parent.mkdir(parents=True, exist_ok=True)
    local_app = tmp_path / "中文用户_安装" / "AppData" / "Local"
    pub_root = tmp_path / "ascii_pub"
    pub_root.mkdir(parents=True, exist_ok=True)
    env = _isolated_env(tmp_path, localappdata=local_app, public_dir=pub_root)

    try:
        if os.name == "nt":
            mk = subprocess.run(
                ["cmd", "/c", "mklink", "/J", str(ascii_junction), str(non_ascii_pg)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            assert mk.returncode == 0, mk.stderr
            pg_bin = ascii_junction / "bin"
        else:
            ascii_junction.symlink_to(non_ascii_pg, target_is_directory=True)
            pg_bin = ascii_junction / "bin"

        api_port, pg_port = pick_free_ports(2)
        handle = app_server_factory().start_supervisor(
            data_dir=None,
            pg_bin=pg_bin,
            api_port=api_port,
            pg_port=pg_port,
            extra_env=env,
            runtime_search_dirs=[pub_root / "CareerSimDesktop"],
        )
        assert (handle.data_dir / "runtime.json").is_file()
        assert api_client_factory(handle.base_url).request("GET", "/healthz")[0] == 200
    finally:
        if ascii_junction.exists():
            if os.name == "nt":
                subprocess.run(["cmd", "/c", "rmdir", str(ascii_junction)], capture_output=True, check=False)
            else:
                ascii_junction.unlink(missing_ok=True)


@pytest.mark.tier2
@pytest.mark.feature("F13")
@pytest.mark.postgres
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f13_05_distinct_non_ascii_usernames_isolate_hash8_dirs(
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-F13-05: Distinct non-ASCII LOCALAPPDATA usernames resolve distinct hash8 fallback dirs with isolated DBs."""
    pub_root = tmp_path / "shared_pub"
    prog_root = tmp_path / "shared_prog"
    pub_root.mkdir(parents=True, exist_ok=True)
    prog_root.mkdir(parents=True, exist_ok=True)
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    harness = app_server_factory()

    env_a = _isolated_env(
        tmp_path,
        localappdata=tmp_path / "甲" / "AppData" / "Local",
        public_dir=pub_root,
        progdata_dir=prog_root,
    )
    api_a, pg_a = pick_free_ports(2)
    h_a = harness.start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        api_port=api_a,
        pg_port=pg_a,
        extra_env=env_a,
        runtime_search_dirs=[pub_root / "CareerSimDesktop", prog_root / "CareerSimDesktop"],
    )
    c_a: ApiClient = api_client_factory(h_a.base_url)
    acct_a, pw_a = register_with_consents(c_a, "user_jia")
    dir_a = h_a.data_dir
    mtime_a = (dir_a / "runtime.json").stat().st_mtime
    assert h_a.shutdown_graceful() == 0

    env_b = _isolated_env(
        tmp_path,
        localappdata=tmp_path / "乙" / "AppData" / "Local",
        public_dir=pub_root,
        progdata_dir=prog_root,
    )
    api_b, pg_b = pick_free_ports(2)
    h_b = harness.start_supervisor(
        data_dir=None,
        pg_bin=pg_bin,
        api_port=api_b,
        pg_port=pg_b,
        extra_env=env_b,
        runtime_search_dirs=[pub_root / "CareerSimDesktop", prog_root / "CareerSimDesktop"],
        after_mtime=mtime_a,
    )
    assert h_b.data_dir != dir_a
    assert str(h_b.data_dir).isascii()

    c_b: ApiClient = api_client_factory(h_b.base_url)
    lst, _, _ = c_b.login(acct_a, pw_a)
    assert lst == 401


# ---------------------------------------------------------------------------
# F14: Synchronized Windows Tauri + PyInstaller Build, Recovery & Native File Ops (6 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_tauri_bundle")
def test_t2_f14_01_stale_frozen_backend_fails_freshness_gate(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F14-01: Tauri pre-build freshness gate detects stale frozen backend binary against newer source/content."""
    tauri_conf = json.loads((repo_root / "apps" / "desktop" / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    before_cmd = str((tauri_conf.get("build") or {}).get("beforeBuildCommand") or "")
    assert "pnpm build" in before_cmd
    # Inspect build script / check-freshness gate in apps/desktop or services/platform/packaging
    pkg_dir = repo_root / "services" / "platform" / "packaging"
    scripts_dir = repo_root / "apps" / "desktop" / "scripts"
    fresh_candidates = [
        *sorted((repo_root / "apps" / "desktop").glob("*fresh*")),
        *(sorted(scripts_dir.glob("*.mjs")) if scripts_dir.is_dir() else []),
        *sorted(pkg_dir.glob("*fresh*")),
        pkg_dir / "build.py",
    ]
    gate_script = next((p for p in fresh_candidates if p.is_file() and "stale" in p.read_text(encoding="utf-8", errors="ignore").lower()), None)
    assert gate_script is not None or ("build.py" in before_cmd or "fresh" in before_cmd.lower()), (
        f"beforeBuildCommand lacks frozen-backend freshness gate: {before_cmd!r}"
    )

    # Exercise freshness check against a lightweight temp dist copy without mutating repo mtimes
    dist_src = pkg_dir / "dist" / "career-sim"
    dist_tmp = tmp_path / "dist" / "career-sim"
    dist_tmp.mkdir(parents=True, exist_ok=True)
    exe_tmp = dist_tmp / "career-sim.exe"
    shutil.copy2(dist_src / "career-sim.exe", exe_tmp)
    shutil.copy2(dist_src / "alembic.ini", dist_tmp / "alembic.ini")
    (dist_tmp / "contracts").mkdir(parents=True, exist_ok=True)
    shutil.copy2(dist_src / "contracts" / "enums.json", dist_tmp / "contracts" / "enums.json")
    shutil.copytree(dist_src / "content", dist_tmp / "content")
    shutil.copytree(dist_src / "migrations" / "versions", dist_tmp / "migrations" / "versions")
    (dist_tmp / "postgres" / "bin").mkdir(parents=True, exist_ok=True)
    shutil.copy2(dist_src / "postgres" / "bin" / "initdb.exe", dist_tmp / "postgres" / "bin" / "initdb.exe")
    internal_tmp = dist_tmp / "_internal"
    for rel_marker in (
        Path("sherpa_onnx") / "lib" / "onnxruntime.dll",
        Path("sherpa_onnx") / "lib" / "sherpa-onnx-c-api.dll",
        Path("sherpa_onnx") / "lib" / "sherpa-onnx-cxx-api.dll",
        Path("sherpa_onnx") / "lib" / "_sherpa_onnx.pyd",
        Path("av") / "_core.pyd",
        Path("av.libs") / "avcodec-61.dll",
        Path("av.libs") / "avformat-61.dll",
        Path("av.libs") / "avutil-59.dll",
        Path("pywin32_system32") / "pythoncom312.dll",
        Path("pywin32_system32") / "pywintypes312.dll",
        Path("win32") / "win32api.pyd",
        Path("win32") / "win32crypt.pyd",
        Path("cryptography") / "hazmat" / "bindings" / "_rust.pyd",
    ):
        marker_path = internal_tmp / rel_marker
        marker_path.parent.mkdir(parents=True, exist_ok=True)
        marker_path.write_bytes(b"")

    fresh_script = repo_root / "apps" / "desktop" / "scripts" / "check-backend-freshness.mjs"
    fresh_proc = subprocess.run(
        ["node", str(fresh_script), "--dist", str(dist_tmp)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert fresh_proc.returncode == 0, fresh_proc.stderr or fresh_proc.stdout

    src_mtime = (repo_root / "services" / "platform" / "src" / "career_sim" / "__init__.py").stat().st_mtime
    old_ts = min(time.time() - 86400.0, src_mtime - 60.0)
    os.utime(exe_tmp, (old_ts, old_ts))
    assert src_mtime > exe_tmp.stat().st_mtime

    stale_proc = subprocess.run(
        ["node", str(fresh_script), "--dist", str(dist_tmp)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert stale_proc.returncode == 1, (
        f"Expected stale dist to fail, stdout={stale_proc.stdout!r}, stderr={stale_proc.stderr!r}"
    )
    assert "stale:" in stale_proc.stderr and "is newer than" in stale_proc.stderr, stale_proc.stderr

    real_build_check = subprocess.run(
        [sys.executable, str(pkg_dir / "build.py"), "--check-freshness"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=30,
        check=False,
    )
    assert real_build_check.returncode == 0, real_build_check.stderr or real_build_check.stdout


@contextmanager
def _hold_loopback_ports(ports: Iterable[int]) -> Iterator[None]:
    with ExitStack() as stack:
        for port in ports:
            sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            try:
                sock.bind(("127.0.0.1", port))
            except OSError as exc:
                # Windows may already reserve or own a port. Never stop its owner.
                if exc.errno not in (errno.EADDRINUSE, errno.EACCES) and getattr(exc, "winerror", None) not in (10048, 10013):
                    raise
                continue
            sock.listen(1)
        yield


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f14_02_port_conflict_scans_to_next_free_ports(
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-F14-02: Occupied preferred API/PG ports (48080/55432) cause supervisor to scan forward to free ports cleanly."""
    with _hold_loopback_ports((48080, 55432)):
        pg_bin = _ensure_ascii_pg_bin(tmp_path)
        handle = app_server_factory().start_supervisor(
            data_dir=tmp_path / "sup_data",
            pg_bin=pg_bin,
            api_port=48080,
            pg_port=55432,
        )
        assert handle.api_port >= 48081
        assert handle.pg_port >= 55433
        assert int(handle.runtime_info["port"]) == handle.api_port
        assert int(handle.runtime_info["pgPort"]) == handle.pg_port
        assert api_client_factory(handle.base_url).request("GET", "/healthz")[0] == 200


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f14_03_graceful_shutdown_terminates_supervisor_child_tree(
    app_server_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-F14-03: Graceful shutdown exits supervisor cleanly (0), releases API/PG ports, and logs completion."""
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    api_port, pg_port = pick_free_ports(2)
    sup_dir = tmp_path / "sup_stop"
    handle = app_server_factory().start_supervisor(
        data_dir=sup_dir,
        pg_bin=pg_bin,
        api_port=api_port,
        pg_port=pg_port,
    )
    _assert_clean_shutdown(handle)


def _assert_clean_shutdown(handle: SupervisorHandle) -> None:
    assert is_port_open("127.0.0.1", handle.api_port)
    assert is_port_open("127.0.0.1", handle.pg_port)

    rc = handle.shutdown_graceful(timeout=30.0)
    assert rc == 0
    assert handle.process.poll() == 0

    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline and (
        is_port_open("127.0.0.1", handle.api_port) or is_port_open("127.0.0.1", handle.pg_port)
    ):
        time.sleep(0.2)
    assert not is_port_open("127.0.0.1", handle.api_port)
    assert not is_port_open("127.0.0.1", handle.pg_port)

    assert not (handle.data_dir / "runtime.json").exists()
    log_txt = (handle.data_dir / "logs" / "supervisor.log").read_text(encoding="utf-8", errors="replace")
    assert "停机完成" in log_txt


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f14_06_both_port_ranges_exhausted_preserves_history_on_reopen(
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T2-F14-06: Exhaust both scans, save a mock practice, release the ranges and reopen the same profile."""
    blocked = set(range(48080, 48130)) | set(range(55432, 55482))
    data = tmp_path / "port_reopen"
    pg_bin = _ensure_ascii_pg_bin(tmp_path)
    harness = app_server_factory()

    def start() -> tuple[SupervisorHandle, ApiClient]:
        handle = harness.start_supervisor(
            data_dir=data,
            pg_bin=pg_bin,
            api_port=48080,
            pg_port=55432,
            extra_env={"PLATFORM_PROVIDER_MODE": "mock"},
        )
        assert Path(handle.runtime_info["resolvedDataDir"]).samefile(data)
        client: ApiClient = api_client_factory(handle.base_url)
        assert client.request("GET", "/healthz")[0] == 200
        status, headers, _ = client.request("GET", "/readyz")
        assert status == 200 and headers["x-career-instance"] == handle.runtime_info["instanceId"]
        return handle, client

    with _hold_loopback_ports(blocked):
        first, client = start()
        assert first.api_port != first.pg_port
        assert {first.api_port, first.pg_port}.isdisjoint(blocked)
        account, password = register_with_consents(client, "ports", "training_notice", "text_egress")
        session = create_session(client, "c01", get_release_id(client))
        session_id = session["sessionId"]
        _, revision = play_text_turn(client, session_id, session["revision"], SAMPLE_TEXT_ANSWERS[0])
        _assert_clean_shutdown(first)

    reopened, client = start()
    assert reopened.runtime_info["firstRun"] is False
    assert client.login(account, password)[0] == 200
    status, _, history = client.request("GET", "/api/v1/sessions")
    assert status == 200 and [item["sessionId"] for item in history["items"]] == [session_id]
    status, _, practice = client.request("GET", f"/api/v1/sessions/{session_id}")
    assert status == 200 and practice["revision"] == revision
    _assert_clean_shutdown(reopened)


def _resolve_desktop_exe(repo_root: Path) -> Path:
    release_dir = repo_root / "apps" / "desktop" / "src-tauri" / "target" / "release"
    preferred = release_dir / "career-sim-desktop.exe"
    if preferred.is_file():
        return preferred
    candidates = sorted(release_dir.glob("*.exe"))
    if not candidates:
        pytest.skip("[capability:has_tauri_bundle] Desktop release binary missing")
    return candidates[0]


def _wait_cdp_page_ws(proc: subprocess.Popen[Any], cdp_port: int, timeout: float = 90.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"Desktop exe exited early ({proc.returncode})")
        try:
            with _NO_PROXY_OPENER.open(f"http://127.0.0.1:{cdp_port}/json/list", timeout=2.0) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            page = next(
                (
                    t
                    for t in targets
                    if t.get("type") == "page"
                    and str(t.get("url") or "").startswith(("http://127.0.0.1:", "http://localhost:"))
                    and t.get("webSocketDebuggerUrl")
                ),
                None,
            )
            if page is not None:
                return str(page["webSocketDebuggerUrl"])
        except Exception:
            pass
        time.sleep(0.5)
    raise AssertionError("WebView2 CDP target for http://127.0.0.1 or http://localhost did not become ready")


def _cdp_eval_after_tauri_ready(ws_url: str, expr: str, *, timeout_sec: float = 30.0) -> Any:
    ready_expr = (
        "(location.href.startsWith('http://127.0.0.1:') || location.href.startsWith('http://localhost:')) "
        "&& document.readyState === 'complete' && Boolean(window.__TAURI__?.core?.invoke)"
    )
    ready_req = json.dumps(
        {
            "id": 1,
            "method": "Runtime.evaluate",
            "params": {"expression": ready_expr, "awaitPromise": False, "returnByValue": True},
        }
    )
    eval_req = json.dumps(
        {
            "id": 2,
            "method": "Runtime.evaluate",
            "params": {"expression": expr, "awaitPromise": True, "returnByValue": True},
        }
    )
    timeout_ms = int(timeout_sec * 1000)
    node_script = f"""
const READY_REQ = {json.dumps(ready_req)};
const EVAL_REQ = {json.dumps(eval_req)};
const ws = new WebSocket({json.dumps(ws_url)});
let readyAttempts = 0;
let evalSent = false;

function pollReady() {{
  readyAttempts += 1;
  if (readyAttempts > 80) {{
    console.error("Timed out polling Tauri IPC readiness in WebView2");
    process.exit(3);
  }}
  ws.send(READY_REQ);
}}

ws.addEventListener('open', () => {{
  pollReady();
}});

ws.addEventListener('error', (err) => {{
  console.error("CDP WebSocket error:", err?.message || String(err));
  process.exit(1);
}});

ws.addEventListener('message', (ev) => {{
  const msg = JSON.parse(ev.data);
  if (msg.id === 1) {{
    if (msg.error) {{
      console.error("CDP ready check error:", JSON.stringify(msg.error));
      process.exit(1);
    }}
    if (msg.result?.exceptionDetails) {{
      console.error("CDP ready check exception:", JSON.stringify(msg.result.exceptionDetails));
      process.exit(1);
    }}
    if (msg.result?.result?.value === true) {{
      if (!evalSent) {{
        evalSent = true;
        ws.send(EVAL_REQ);
      }}
    }} else {{
      setTimeout(pollReady, 250);
    }}
  }} else if (msg.id === 2) {{
    if (msg.error) {{
      console.error("CDP eval error:", JSON.stringify(msg.error));
      process.exit(1);
    }}
    if (msg.result?.exceptionDetails) {{
      console.error("CDP eval exception:", JSON.stringify(msg.result.exceptionDetails));
      process.exit(1);
    }}
    const val = msg.result?.result?.value;
    if (val === undefined) {{
      console.error("CDP eval returned undefined:", JSON.stringify(msg));
      process.exit(1);
    }}
    console.log(JSON.stringify(val));
    process.exit(0);
  }}
}});

setTimeout(() => {{
  console.error("CDP helper timed out after {timeout_ms}ms");
  process.exit(2);
}}, {timeout_ms});
"""
    node_proc = subprocess.run(
        ["node", "-e", node_script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout_sec + 5.0,
        check=False,
    )
    assert node_proc.returncode == 0, (
        f"CDP eval failed (rc={node_proc.returncode}): stderr={node_proc.stderr!r}, stdout={node_proc.stdout!r}"
    )
    stdout_txt = node_proc.stdout.strip()
    assert stdout_txt, f"CDP eval produced empty stdout; stderr={node_proc.stderr!r}"
    return json.loads(stdout_txt)


def _kill_proc_tree(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is None:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_tauri_bundle")
def test_t2_f14_04_save_json_file_rejects_path_traversal_and_invalid_json(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F14-04: Tauri save_json_file IPC rejects path traversal, colon, slash, empty name, and invalid JSON before modal dialog."""
    desktop_exe = _resolve_desktop_exe(repo_root)

    cdp_port = pick_free_port("127.0.0.1")
    data_dir = tmp_path / "tauri_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["CAREER_SIM_DATA_DIR"] = str(data_dir)
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={cdp_port}"

    proc = subprocess.Popen(
        [str(desktop_exe)],
        cwd=desktop_exe.parent,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ws_url = _wait_cdp_page_ws(proc, cdp_port, timeout=90.0)
        expr = """(async () => {
          const cases = [
            ["../evil.json", "{}"],
            ["a:b.json", "{}"],
            ["a/b.json", "{}"],
            ["", "{}"],
            ["ok.json", "{bad json"]
          ];
          const out = [];
          for (const [fn, body] of cases) {
            try {
              await window.__TAURI__.core.invoke("save_json_file", { filename: fn, contents: body });
              out.push({ fn, ok: true });
            } catch (e) {
              out.push({ fn, ok: false, err: String(e) });
            }
          }
          return out;
        })()"""
        results = _cdp_eval_after_tauri_ready(ws_url, expr, timeout_sec=30.0)
        assert isinstance(results, list) and len(results) == 5
        for item in results:
            assert item["ok"] is False, f"Invalid save_json_file unexpectedly succeeded: {item}"
            assert ("文件名无效" in item["err"]) or ("JSON" in item["err"]), item
    finally:
        _kill_proc_tree(proc)


@pytest.mark.tier2
@pytest.mark.feature("F14")
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_tauri_bundle")
def test_t2_f14_05_save_json_file_handles_readonly_target_write_error(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F14-05: Attempting save_json_file to a read-only destination surfaces write error cleanly without crashing app."""
    desktop_exe = _resolve_desktop_exe(repo_root)

    readonly_target = tmp_path / "readonly.json"
    readonly_target.write_text('{"sentinel": true}', encoding="utf-8")
    readonly_target.chmod(0o444)

    cdp_port = pick_free_port("127.0.0.1")
    data_dir = tmp_path / "tauri_ro_data"
    data_dir.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["CAREER_SIM_DATA_DIR"] = str(data_dir)
    env["CAREER_SIM_TEST_SAVE_PATH"] = str(readonly_target)
    env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={cdp_port}"

    proc = subprocess.Popen(
        [str(desktop_exe)],
        cwd=desktop_exe.parent,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        ws_url = _wait_cdp_page_ws(proc, cdp_port, timeout=90.0)
        expr = """(async () => {
          try {
            const ok = await window.__TAURI__.core.invoke("save_json_file", {
              filename: "readonly.json",
              contents: JSON.stringify({ a: 1 })
            });
            return { ok, err: null };
          } catch (e) {
            return { ok: false, err: String(e) };
          }
        })()"""
        res = _cdp_eval_after_tauri_ready(ws_url, expr, timeout_sec=30.0)
        assert isinstance(res, dict)
        assert res["ok"] is False and res["err"] is not None, res
        assert "文件写入失败" in res["err"], res
        assert readonly_target.read_text(encoding="utf-8") == '{"sentinel": true}'

        # Backend remains responsive
        runtime = json.loads((data_dir / "runtime.json").read_text(encoding="utf-8"))
        with _NO_PROXY_OPENER.open(f"http://127.0.0.1:{runtime['port']}/healthz", timeout=5.0) as resp:
            assert resp.status == 200
    finally:
        try:
            readonly_target.chmod(0o644)
        except OSError:
            pass
        _kill_proc_tree(proc)
