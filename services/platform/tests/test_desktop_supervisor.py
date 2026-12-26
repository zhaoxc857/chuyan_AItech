"""桌面 supervisor 单元测试：非 ASCII %LOCALAPPDATA% 回退、runtime.json、崩溃恢复。"""

from __future__ import annotations

import hashlib
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

import pytest

from career_sim.desktop import supervisor


@pytest.mark.parametrize("preferred", [48080, 55432, 65535, 0])
def test_busy_port_range_uses_an_os_assigned_loopback_port(monkeypatch, preferred):
    attempts = []

    def busy(port, host):
        attempts.append((port, host))
        return False

    monkeypatch.setattr(supervisor, "_port_is_free", busy)
    selected = supervisor._pick_port(preferred)
    assert 0 < selected <= 65535
    expected = range(preferred, min(65536, preferred + supervisor.PORT_SCAN_LIMIT)) if preferred else ()
    assert attempts == [(port, "127.0.0.1") for port in expected]
    with supervisor.socket.socket() as service:
        service.bind(("127.0.0.1", selected))


def test_port_selection_prefers_first_free_candidate_and_catches_bind_error(monkeypatch):
    monkeypatch.setattr(supervisor, "_port_is_free", lambda port, host: port == 48082)
    assert supervisor._pick_port(48080) == 48082

    def fail(*args):
        raise OSError("test-only bind failure")

    monkeypatch.setattr(supervisor.socket, "socket", fail)
    with pytest.raises(supervisor.StartupError, match="系统未能分配本地端口") as failure:
        supervisor._pick_port(55432)
    assert failure.value.code == "PORT_UNAVAILABLE"


@pytest.mark.parametrize(("operation", "winerror", "expected", "tries"), [
    ("mkdir", 5, 81, 1), ("open", 5, 81, 1),
    ("mkdir", 32, 82, 3), ("open", 33, 82, 3),
    ("open", 112, 83, 1),
])
def test_early_log_failure_has_a_bounded_private_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    operation: str, winerror: int, expected: int, tries: int,
) -> None:
    logs = tmp_path / "logs"
    attempts = []
    target = logs if operation == "mkdir" else logs / "supervisor.log"
    original = getattr(Path, operation)

    def deny(path: Path, *args, **kwargs):
        if path != target:
            return original(path, *args, **kwargs)
        attempts.append(path)
        error = PermissionError("private-user") if winerror != 112 else OSError("private-user")
        error.winerror = winerror
        raise error

    monkeypatch.setattr(Path, operation, deny)
    monkeypatch.setattr(supervisor.time, "sleep", lambda _: None)
    monkeypatch.setattr(supervisor, "Supervisor", lambda **_: pytest.fail("must not start"))
    captured = io.StringIO()
    monkeypatch.setattr(sys, "stderr", captured)
    stdout = sys.stdout
    assert supervisor.main(["--data-dir", str(tmp_path)]) == expected
    assert len(attempts) == tries
    assert sys.stdout is stdout and sys.stderr is captured
    assert "private-user" not in captured.getvalue()
    assert str(tmp_path) not in captured.getvalue()
    assert not (tmp_path / "runtime.json").exists()
    assert not (logs / "startup-error.txt").exists()


def _clean_env(monkeypatch: pytest.MonkeyPatch, **overrides: str) -> None:
    for key in (
        "CAREER_SIM_DATA_DIR",
        "CAREER_SIM_DATA_DIR_FALLBACK",
        "CAREER_SIM_DATA_DIR_REASON",
        "CAREER_SIM_ORIGINAL_LOCALAPPDATA",
        "LOCALAPPDATA",
        "APPDATA",
        "PUBLIC",
        "ProgramData",
        "PROGRAMDATA",
        "SystemDrive",
        "SYSTEMDRIVE",
        "USERPROFILE",
        "HOME",
    ):
        monkeypatch.delenv(key, raising=False)
    for key, val in overrides.items():
        monkeypatch.setenv(key, val)


def test_ascii_localappdata_uses_standard_dir_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        local = Path(tmp) / "alice" / "AppData" / "Local"
        _clean_env(monkeypatch, LOCALAPPDATA=str(local), PUBLIC=str(Path(tmp) / "pub"))
        res = supervisor.resolve_data_dir_info()
        assert res.data_dir == local / "com.career-sim.desktop"
        assert res.fallback is False
        assert res.reason is None
        assert res.original_local_appdata is None
        assert supervisor._default_data_dir() == res.data_dir


def test_explicit_non_ascii_data_dir_never_falls_back_and_rejects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        bad_dir = Path(tmp) / "中文显式目录"
        bad_dir.mkdir(parents=True, exist_ok=True)
        pg_bin = Path(tmp) / "pgbin"
        pg_bin.mkdir(parents=True, exist_ok=True)
        pub = Path(tmp) / "pub"
        pub.mkdir(parents=True, exist_ok=True)

        _clean_env(
            monkeypatch,
            CAREER_SIM_DATA_DIR=str(bad_dir),
            LOCALAPPDATA=r"C:\Users\测试用户\AppData\Local",
            PUBLIC=str(pub),
        )
        res = supervisor.resolve_data_dir_info(bad_dir)
        assert res.data_dir == bad_dir
        assert res.fallback is False

        code = supervisor.main(["--data-dir", str(bad_dir), "--pg-bin", str(pg_bin)])
        assert code == 1
        log_file = bad_dir / "logs" / "supervisor.log"
        assert log_file.is_file()
        assert "数据目录 含非 ASCII 字符" in log_file.read_text(encoding="utf-8", errors="replace")
        assert not (bad_dir / "runtime.json").exists()
        err = (bad_dir / "logs" / "startup-error.txt").read_text(encoding="utf-8")
        assert "检查安装和数据路径失败" in err
        assert len(err.splitlines()) == 2
        code = (bad_dir / "logs" / "startup-code.txt").read_text(encoding="utf-8").splitlines()
        assert code == [err.splitlines()[0], "PATH_UNSUPPORTED"]
        stage = (bad_dir / "logs" / "startup-stage.txt").read_text(encoding="utf-8").splitlines()
        assert stage == [err.splitlines()[0], "检查安装和数据路径"]


def test_non_ascii_localappdata_fallback_and_user_hash_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        pub = root / "ascii_public"
        prog = root / "ascii_progdata"
        pub.mkdir()
        prog.mkdir()

        orig_a = r"C:\Users\用户甲\AppData\Local"
        orig_a_slash = orig_a + "\\"
        orig_b = r"C:\Users\用户乙\AppData\Local"
        expected_hash_a = hashlib.sha256(orig_a.encode("utf-8")).hexdigest()[:8]
        assert supervisor._user_hash_8(orig_a) == expected_hash_a
        assert supervisor._user_hash_8(orig_a_slash) == expected_hash_a
        assert supervisor._user_hash_8(orig_b) != expected_hash_a

        _clean_env(
            monkeypatch,
            LOCALAPPDATA=orig_a,
            PUBLIC=str(pub),
            ProgramData=str(prog),
            PROGRAMDATA=str(prog),
        )
        monkeypatch.setattr(supervisor, "_try_short_path_ascii", lambda _p: None)
        res_a = supervisor.resolve_data_dir_info()
        assert res_a.fallback is True
        assert res_a.reason == "non_ascii_localappdata"
        assert res_a.original_local_appdata == orig_a
        assert res_a.data_dir == pub / "CareerSimDesktop" / expected_hash_a
        assert str(res_a.data_dir).isascii()

        monkeypatch.setenv("LOCALAPPDATA", orig_b)
        res_b = supervisor.resolve_data_dir_info()
        assert res_b.data_dir != res_a.data_dir
        assert str(res_b.data_dir).isascii()


def test_non_ascii_fallback_skips_blocked_candidates_and_fails_if_all_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        blocked_pub = root / "blocked_pub_file"
        blocked_pub.write_text("x", encoding="utf-8")
        prog = root / "writable_prog"
        prog.mkdir()
        orig = r"C:\Users\测试用户\AppData\Local"

        _clean_env(
            monkeypatch,
            LOCALAPPDATA=orig,
            PUBLIC=str(blocked_pub),
            ProgramData=str(prog),
            PROGRAMDATA=str(prog),
        )
        monkeypatch.setattr(supervisor, "_try_short_path_ascii", lambda _p: None)
        res = supervisor.resolve_data_dir_info()
        assert res.fallback is True
        assert res.data_dir == prog / "CareerSimDesktop" / supervisor._user_hash_8(orig)

        # 全部候选阻塞时应报错并让 main 返回 1（不挂起、不写 runtime.json）
        blocked_prog = root / "blocked_prog_file"
        blocked_prog.write_text("x", encoding="utf-8")
        blocked_drive = root / "blocked_drive_file"
        blocked_drive.write_text("x", encoding="utf-8")
        blocked_home = root / "blocked_home_file"
        blocked_home.write_text("x", encoding="utf-8")
        _clean_env(
            monkeypatch,
            LOCALAPPDATA=orig,
            PUBLIC=str(blocked_pub),
            ProgramData=str(blocked_prog),
            PROGRAMDATA=str(blocked_prog),
            SystemDrive=str(blocked_drive),
            SYSTEMDRIVE=str(blocked_drive),
            USERPROFILE=str(blocked_home),
            HOME=str(blocked_home),
        )
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: blocked_home))
        with pytest.raises(RuntimeError, match="ASCII"):
            supervisor.resolve_data_dir_info()
        assert supervisor.main([]) == 1


def test_tauri_fallback_env_flags_honored_and_written_to_runtime_json(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        resolved = Path(tmp) / "CareerSimDesktop" / "12345678"
        resolved.mkdir(parents=True, exist_ok=True)
        orig = r"C:\Users\王小明\AppData\Local"
        _clean_env(
            monkeypatch,
            CAREER_SIM_DATA_DIR=str(resolved),
            CAREER_SIM_DATA_DIR_FALLBACK="1",
            CAREER_SIM_DATA_DIR_REASON="non_ascii_localappdata",
            CAREER_SIM_ORIGINAL_LOCALAPPDATA=orig,
        )
        res = supervisor.resolve_data_dir_info(resolved)
        assert res.fallback is True
        assert res.reason == "non_ascii_localappdata"
        assert res.original_local_appdata == orig

        sup = supervisor.Supervisor(
            data_dir=resolved,
            pg_bin=Path(tmp) / "pgbin",
            ui_dir=None,
            api_port=48080,
            pg_port=55432,
            log_stream=io.StringIO(),
            data_dir_fallback=res.fallback,
            fallback_reason=res.reason,
            original_local_appdata=res.original_local_appdata,
        )
        sup.write_runtime()
        payload = json.loads((resolved / "runtime.json").read_text(encoding="utf-8"))
        assert payload["resolvedDataDir"] == str(resolved)
        assert payload["dataDirFallback"] is True
        assert payload["reason"] == "non_ascii_localappdata"
        assert payload["originalLocalAppData"] == orig


def test_recovery_preserves_unknown_pgdata_and_refuses_running_cluster(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        data_dir = root / "data"
        pg_bin = root / "pgbin"
        pg_bin.mkdir(parents=True, exist_ok=True)
        (data_dir / "logs").mkdir(parents=True, exist_ok=True)
        pgdata = data_dir / "pgdata"
        pgdata.mkdir(parents=True, exist_ok=True)
        (pgdata / "partial_file").write_text("incomplete", encoding="utf-8")

        log_buf = io.StringIO()
        sup = supervisor.Supervisor(
            data_dir=data_dir,
            pg_bin=pg_bin,
            ui_dir=None,
            api_port=48080,
            pg_port=55432,
            log_stream=log_buf,
        )
        monkeypatch.setattr(sup, "_ensure_pg_writable_acls", lambda *args: None)

        called: list[list[str]] = []

        def fake_run(cmd: list[str], _log: Path, _name: str) -> None:
            called.append(cmd)
            target = Path(cmd[cmd.index("-D") + 1])
            target.mkdir(parents=True, exist_ok=True)
            (target / "PG_VERSION").write_text("16\n", encoding="utf-8")

        monkeypatch.setattr(sup, "_run", fake_run)
        with pytest.raises(RuntimeError, match="PG_VERSION"):
            sup._initdb_if_needed()
        assert (pgdata / "partial_file").read_text() == "incomplete"
        assert not called
        pgdata.rename(data_dir / "preserved")
        sup._initdb_if_needed()
        assert len(called) == 1
        assert Path(called[0][2]) != pgdata
        assert not (pgdata / "partial_file").exists()
        assert (pgdata / "PG_VERSION").is_file()

        # 模拟崩溃后残留的 postmaster.pid（死 PID）
        pid_file = pgdata / "postmaster.pid"
        pid_file.write_text("999999\n", encoding="utf-8")
        monkeypatch.setattr(supervisor, "_is_postgres_pid_alive", lambda _pid: False)
        sup._cleanup_stale_postmaster_pid()
        assert not pid_file.exists()

        # 若 PID 仍在运行，不能误删
        pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
        monkeypatch.setattr(supervisor, "_is_postgres_pid_alive", lambda _pid: True)
        with pytest.raises(RuntimeError, match="运行"):
            sup._cleanup_stale_postmaster_pid()
        assert pid_file.exists()


@pytest.mark.parametrize("marker", ["", "broken", "-1", "0"])
def test_unknown_owner_preserves_postmaster_marker(tmp_path, marker):
    sup = supervisor.Supervisor(
        data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
        api_port=48080, pg_port=55432, log_stream=io.StringIO(),
    )
    sup.pgdata.mkdir()
    pid = sup.pgdata / "postmaster.pid"
    pid.write_text(marker)
    try:
        with pytest.raises(RuntimeError, match="postmaster.pid"):
            sup._cleanup_stale_postmaster_pid()
        assert pid.read_text() == marker
    finally:
        sup.stop()


@pytest.mark.skipif(os.name != "nt", reason="Windows process query")
@pytest.mark.parametrize("outcome", ["timeout", "error", "empty"])
def test_indeterminate_windows_process_query_preserves_marker(tmp_path, monkeypatch, outcome):
    import subprocess

    def query(*args, **kwargs):
        if outcome == "timeout":
            raise subprocess.TimeoutExpired("tasklist", 10)
        return subprocess.CompletedProcess(
            args, 1 if outcome == "error" else 0, stdout="" if outcome == "empty" else "ERROR"
        )

    sup = supervisor.Supervisor(
        data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
        api_port=48080, pg_port=55432, log_stream=io.StringIO(),
    )
    sup.pgdata.mkdir()
    pid = sup.pgdata / "postmaster.pid"
    pid.write_text("999999")
    monkeypatch.setattr(supervisor.subprocess, "run", query)
    try:
        with pytest.raises(RuntimeError, match="无法确认"):
            sup._cleanup_stale_postmaster_pid()
        assert pid.read_text() == "999999"
    finally:
        sup.stop()


def test_bundle_root_prefers_frozen_exe_parent_when_alembic_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        exe_path = root / "career-sim.exe"
        exe_path.write_bytes(b"MZ")
        (root / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")

        monkeypatch.setattr(sys, "frozen", True, raising=False)
        monkeypatch.setattr(sys, "executable", str(exe_path), raising=False)
        monkeypatch.setattr(sys, "_MEIPASS", str(root / "_internal"), raising=False)
        assert supervisor._bundle_root() == root.resolve()


def test_child_env_sets_auto_provider_asr_and_tts_defaults_without_overriding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for key in ("PLATFORM_PROVIDER_MODE", "PLATFORM_PROVIDER_ASR", "PLATFORM_PROVIDER_TTS"):
        monkeypatch.delenv(key, raising=False)

    sup = supervisor.Supervisor(
        data_dir=tmp_path / "data",
        pg_bin=tmp_path / "pgbin",
        ui_dir=None,
        api_port=48080,
        pg_port=55432,
        log_stream=io.StringIO(),
    )
    env_default = sup.child_env()
    assert env_default["PLATFORM_PROVIDER_MODE"] == "auto"
    assert env_default["PLATFORM_PROVIDER_ASR"] == "auto"
    assert env_default["PLATFORM_PROVIDER_TTS"] == "auto"

    monkeypatch.setenv("PLATFORM_PROVIDER_ASR", "mock")
    monkeypatch.setenv("PLATFORM_PROVIDER_TTS", "unavailable")
    env_override = sup.child_env()
    assert env_override["PLATFORM_PROVIDER_ASR"] == "mock"
    assert env_override["PLATFORM_PROVIDER_TTS"] == "unavailable"


@pytest.mark.parametrize("outcome", ["ready", "exit", "timeout"])
def test_wait_api_ready_allows_slow_cold_start_but_remains_bounded(tmp_path, monkeypatch, outcome):
    from unittest.mock import MagicMock, Mock

    stream = io.StringIO()
    sup = supervisor.Supervisor(data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
                                api_port=48080, pg_port=55432, log_stream=stream)
    clock = Mock()
    now = 0.0

    def sleep(seconds):
        nonlocal now
        now += seconds

    clock.monotonic.side_effect = lambda: now
    clock.sleep.side_effect = sleep
    monkeypatch.setattr(supervisor, "time", clock)
    api = Mock(returncode=1)
    api.poll.side_effect = lambda: 1 if outcome == "exit" and now >= 3 else None
    sup._children.append(("api", api))

    def open_ready(*args, **kwargs):
        if now < 85 or outcome == "timeout":
            raise ConnectionRefusedError()
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.headers = {"X-Career-Instance": sup.instance_id}
        return response

    monkeypatch.setattr(supervisor._NO_PROXY_OPENER, "open", open_ready)
    if outcome == "ready":
        sup._wait_api_ready()
        assert 85 <= now < 90
        assert "仍在等待" in stream.getvalue()
    elif outcome == "exit":
        with pytest.raises(supervisor.StartupError, match="api 提前退出") as failure:
            sup._wait_api_ready()
        assert failure.value.code == "API_EXITED"
        assert now < 5
    else:
        with pytest.raises(supervisor.StartupError, match="未就绪") as failure:
            sup._wait_api_ready()
        assert failure.value.code == "API_TIMEOUT"
        assert 85 < now < 180


def test_wait_api_ready_bypasses_http_proxy(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    class _HealthHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path != "/readyz":
                self.send_response(404)
                self.end_headers()
                return
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Career-Instance", expected_id)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = int(server.server_address[1])
        monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.setattr(urllib.request, "_opener", None)

        sup = supervisor.Supervisor(
            data_dir=tmp_path / "data",
            pg_bin=tmp_path / "pgbin",
            ui_dir=None,
            api_port=port,
            pg_port=55432,
            log_stream=io.StringIO(),
        )
        expected_id = "different-instance"
        monkeypatch.setattr(supervisor, "API_READY_TIMEOUT", 0.2)
        with pytest.raises(RuntimeError):
            sup._wait_api_ready()
        expected_id = sup.child_env()["CAREER_SIM_INSTANCE"]
        sup._wait_api_ready()
    finally:
        server.shutdown()
        server.server_close()


def test_failed_child_never_stops_another_postgres(tmp_path, monkeypatch):
    from unittest.mock import Mock

    sup = supervisor.Supervisor(data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
                                api_port=48080, pg_port=55432, log_stream=io.StringIO())
    (tmp_path / "pg_ctl.exe").touch()
    sup.pgdata.mkdir()
    (sup.pgdata / "PG_VERSION").write_text("16")
    (sup.pgdata / "postmaster.pid").write_text("100")
    pg_ctl = Mock()
    monkeypatch.setattr(sup, "_run", pg_ctl)
    for pid, code in [(100, 1), (200, None)]:
        sup._pg_process = Mock(pid=pid)
        sup._pg_process.poll.return_value = code
        sup.stop_postgres()
        pg_ctl.assert_not_called()


def test_second_supervisor_cannot_remove_active_runtime(tmp_path, monkeypatch):
    def make():
        return supervisor.Supervisor(data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
                                     api_port=48080, pg_port=55432, log_stream=io.StringIO())

    first, second = make(), make()
    for sup in (first, second):
        for method in ("start_postgres", "bootstrap", "start_services", "_wait_api_ready"):
            monkeypatch.setattr(sup, method, lambda: None)
    try:
        first.start()
        first.runtime_path.write_text("original")
        with pytest.raises(RuntimeError, match="运行"):
            second.start()
        second.stop()
        assert first.runtime_path.read_text() == "original"
    finally:
        second.stop()
        first.stop()


@pytest.mark.parametrize("name", ["worker", "api", "postgres"])
def test_supervisor_reports_child_exit_while_waiting_for_shutdown(tmp_path, name):
    from unittest.mock import Mock

    sup = supervisor.Supervisor(
        data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
        api_port=48080, pg_port=55432, log_stream=io.StringIO(),
    )
    failed = Mock(returncode=1)
    failed.poll.return_value = 1
    if name == "postgres":
        sup._pg_process = failed
    else:
        sup._children.append((name, failed))
    try:
        with pytest.raises(RuntimeError, match=f"{name} 异常退出"):
            sup.wait_for_shutdown(None)
    finally:
        sup._children.clear()
        sup._pg_process = None
        sup.stop()


def test_postgres_losing_port_after_selection_retries_on_new_port(tmp_path, monkeypatch):
    sup = supervisor.Supervisor(
        data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
        api_port=48080, pg_port=55432, log_stream=io.StringIO(),
    )
    for method in ("_initdb_if_needed", "_ensure_pg_writable_acls"):
        monkeypatch.setattr(sup, method, lambda: None)
    monkeypatch.setattr(supervisor, "_pick_port", lambda preferred: preferred)
    monkeypatch.setattr(supervisor, "_port_is_free", lambda port: port != 55432)
    attempts = []

    def launch():
        attempts.append(sup.pg_port)
        if sup.pg_port == 55432:
            raise RuntimeError("postgres 提前退出")

    monkeypatch.setattr(sup, "_launch_postgres", launch)
    try:
        sup.start_postgres()
        assert attempts == [55432, 55433]
    finally:
        sup.stop()


@pytest.mark.parametrize("blocked", ["initdb", "runtime"])
def test_one_sharing_violation_does_not_abort_first_launch(tmp_path, monkeypatch, blocked):
    sup = supervisor.Supervisor(data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
                                api_port=48080, pg_port=55432, log_stream=io.StringIO())
    calls = []
    method = "rename" if blocked == "initdb" else "replace"
    original = getattr(Path, method)

    def temporary_lock(path, target):
        if target in (sup.pgdata, sup.runtime_path) and not calls:
            calls.append(path)
            error = PermissionError("temporary sharing violation")
            error.winerror = 32
            raise error
        return original(path, target)

    def emulate_initdb(cmd, path, name):
        location = Path(cmd[cmd.index("-D") + 1])
        location.mkdir(exist_ok=True)
        (location / "PG_VERSION").write_text("17", encoding="ascii")

    monkeypatch.setattr(Path, method, temporary_lock)
    monkeypatch.setattr(sup, "_run", emulate_initdb)
    monkeypatch.setattr(sup, "_ensure_pg_writable_acls", lambda *a: None)
    monkeypatch.setattr(sup, "start_postgres", sup._initdb_if_needed)
    for step in ("bootstrap", "start_services", "_wait_api_ready"):
        monkeypatch.setattr(sup, step, lambda: None)
    try:
        sup.start()
        assert calls
        assert (sup.pgdata / "PG_VERSION").read_text() == "17"
        assert json.loads(sup.runtime_path.read_text(encoding="utf-8"))["firstRun"] is True
        assert not list(tmp_path.glob("pg-init-*"))
    finally:
        sup.stop()


def test_persistent_file_lock_has_bounded_retries(tmp_path, monkeypatch):
    sup = supervisor.Supervisor(data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
                                api_port=48080, pg_port=55432, log_stream=io.StringIO())
    sleeps = []

    def always_locked(*args):
        error = PermissionError("file locked")
        error.winerror = 33
        raise error

    monkeypatch.setattr(Path, "replace", always_locked)
    monkeypatch.setattr(supervisor.time, "sleep", sleeps.append)
    try:
        with pytest.raises(PermissionError):
            sup.write_runtime()
        assert 0 < sum(sleeps) <= 4
        assert not sup.runtime_path.exists()
    finally:
        sup.stop()


@pytest.mark.parametrize("fresh", [True, False])
def test_startup_timing_is_per_step_and_skips_existing_database(tmp_path, monkeypatch, fresh):
    from career_sim import cli
    from career_sim.content import seed

    sup = supervisor.Supervisor(data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
                                api_port=48080, pg_port=55432, log_stream=io.StringIO())
    if not fresh:
        sup.pgdata.mkdir()
        (sup.pgdata / "PG_VERSION").write_text("17")
    now = 0.0

    def advance(seconds):
        nonlocal now
        now += seconds
        return 0

    def initdb(cmd, path, name):
        staging = Path(cmd[cmd.index("-D") + 1])
        staging.mkdir()
        (staging / "PG_VERSION").write_text("17")
        advance(1)

    monkeypatch.setattr(supervisor.os, "environ", os.environ.copy())
    monkeypatch.setattr(supervisor.time, "monotonic", lambda: now)
    monkeypatch.setattr(supervisor, "_pick_port", lambda port: port)
    monkeypatch.setattr(sup, "_ensure_pg_writable_acls", lambda *args: None)
    monkeypatch.setattr(sup, "_run", initdb)
    monkeypatch.setattr(sup, "_launch_postgres", lambda: advance(2))
    monkeypatch.setattr(sup, "_ensure_database", lambda: advance(3))
    monkeypatch.setattr(cli, "run_migrations", lambda url: advance(4))
    monkeypatch.setattr(seed, "main", lambda args: advance(5))
    monkeypatch.setattr(sup, "start_services", lambda: advance(1))
    monkeypatch.setattr(sup, "_wait_api_ready", lambda: advance(5))
    try:
        sup.start()
        rows = (sup.logs_dir / "startup-timing.jsonl").read_text(encoding="utf-8").splitlines()
        phases = ("initdb", "postgres_start", "database", "migrations", "seed", "api_ready")
        assert [json.loads(line) for line in rows] == [
            {
                "instanceId": sup.instance_id,
                "phase": phase,
                "durationMs": 0 if i == 1 and not fresh else i * 1000,
                "status": "skipped" if i == 1 and not fresh else "ok",
            }
            for i, phase in enumerate(phases, 1)
        ]
    finally:
        sup.stop()


@pytest.mark.parametrize(("stage", "expected"), [
    ("migrations", "MIGRATION_FAILED"), ("seed", "SEED_FAILED")
])
def test_bootstrap_failure_has_stable_code_and_keeps_legacy_marker(
    tmp_path, monkeypatch, stage, expected
):
    from career_sim import cli
    from career_sim.content import seed

    sup = supervisor.Supervisor(data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
                                api_port=48080, pg_port=55432, log_stream=io.StringIO())
    sup.logs_dir.mkdir()
    sup._set_stage("数据库迁移与题库导入")

    def failed_import(args):
        raise ValueError("private-user")

    monkeypatch.setattr(supervisor.os, "environ", os.environ.copy())
    monkeypatch.setattr(sup, "_ensure_database", lambda: None)
    monkeypatch.setattr(cli, "run_migrations", lambda url: 1 if stage == "migrations" else 0)
    monkeypatch.setattr(seed, "main", failed_import)
    try:
        with pytest.raises(supervisor.StartupError) as failure:
            sup.bootstrap()
        sup.record_failure(failure.value)
        marker = (sup.logs_dir / "startup-code.txt").read_text(encoding="utf-8")
        assert marker.splitlines() == [sup.instance_id, expected]
        instance, detail = (sup.logs_dir / "startup-error.txt").read_text(encoding="utf-8").splitlines()
        assert instance == sup.instance_id and detail.startswith("数据库迁移与题库导入失败：")
        timing = (sup.logs_dir / "startup-timing.jsonl").read_text(encoding="utf-8")
        assert "private-user" not in detail + timing
        last = json.loads(timing.splitlines()[-1])
        assert last["phase"] == stage and last["status"] == "failed"
    finally:
        sup.stop()


def test_timing_io_is_best_effort_and_preserves_sharing_error(tmp_path):
    sup = supervisor.Supervisor(data_dir=tmp_path, pg_bin=tmp_path, ui_dir=None,
                                api_port=48080, pg_port=55432, log_stream=io.StringIO())
    (sup.logs_dir / "startup-timing.jsonl").mkdir(parents=True)
    try:
        with sup._timed_step("seed", "SEED_FAILED"):
            pass
        error = PermissionError("private-user")
        error.winerror = 32
        with pytest.raises(PermissionError) as failure, sup._timed_step("seed", "SEED_FAILED"):
            raise error
        sup.record_failure(failure.value)
        marker = (sup.logs_dir / "startup-code.txt").read_text(encoding="utf-8")
        assert marker.splitlines() == [sup.instance_id, "FILE_BUSY"]
    finally:
        sup.stop()
