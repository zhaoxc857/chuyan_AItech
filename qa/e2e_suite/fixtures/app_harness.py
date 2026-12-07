"""Opaque-box HTTP ApiClient and platform/supervisor process harnesses."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Callable, TypeVar
from urllib.parse import urlparse

from fixtures.ports import pick_free_port, wait_port_open

REPO_ROOT = Path(__file__).resolve().parents[3]
PLATFORM_ROOT = REPO_ROOT / "services" / "platform"
PLATFORM_SRC = PLATFORM_ROOT / "src"
PLATFORM_DEPS = PLATFORM_ROOT / ".deps"
WINDOWS = os.name == "nt"

T = TypeVar("T")


class ApiClientError(RuntimeError):
    """Raised when an ApiClient convenience call encounters an unexpected HTTP error."""


class ApiClient:
    """Zero-dependency HTTP client matching career-sim cookie, CSRF, Origin, and Idempotency rules."""

    def __init__(
        self,
        base_url: str,
        origin: str | None = None,
        *,
        diag_fn: Callable[[], str] | None = None,
        abort_fn: Callable[[], str | None] | None = None,
    ) -> None:
        parsed = urlparse(base_url)
        self.base_url = base_url.rstrip("/")
        self.scheme = parsed.scheme or "http"
        self.host = parsed.hostname or "127.0.0.1"
        self.port = parsed.port or (443 if self.scheme == "https" else 80)
        self.origin = origin or f"{self.scheme}://{parsed.netloc}"
        self.cookies: dict[str, str] = {}
        self._diag_fn = diag_fn
        self._abort_fn = abort_fn

    def diagnostics(self) -> str:
        if self._diag_fn is None:
            return ""
        try:
            return self._diag_fn()
        except Exception:
            return ""

    def check_alive(self) -> str | None:
        if self._abort_fn is None:
            return None
        try:
            return self._abort_fn()
        except Exception:
            return None

    @staticmethod
    def new_key() -> str:
        return uuid.uuid4().hex

    def request_raw(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        headers: dict[str, str] | None = None,
        raw_body: bytes | None = None,
        timeout: float = 30.0,
        omit_cookies: bool = False,
    ) -> tuple[int, dict[str, str], bytes]:
        conn_cls = http.client.HTTPSConnection if self.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(self.host, self.port, timeout=timeout)
        request_headers: dict[str, str] = {"Accept": "*/*", "Origin": self.origin}
        payload: bytes | None = raw_body
        if payload is None and body is not None:
            payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
            request_headers["Content-Type"] = "application/json"
        if self.cookies and not omit_cookies:
            request_headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if headers:
            request_headers.update(headers)

        try:
            conn.request(method, path, body=payload, headers=request_headers)
            response = conn.getresponse()
            raw = response.read()
            resp_headers = {k.lower(): v for k, v in response.getheaders()}
            set_cookies = [v for k, v in response.getheaders() if k.lower() == "set-cookie"]
        finally:
            conn.close()

        for cookie_val in set_cookies:
            segments = [seg.strip() for seg in cookie_val.split(";")]
            if not segments or "=" not in segments[0]:
                continue
            name, _, val = segments[0].partition("=")
            cookie_name = name.strip()
            cookie_value = val.strip()
            if not cookie_name:
                continue
            expired = False
            for attr in segments[1:]:
                if "=" in attr:
                    ak, _, av = attr.partition("=")
                    if ak.strip().lower() == "max-age":
                        try:
                            if int(av.strip()) <= 0:
                                expired = True
                        except ValueError:
                            pass
            if expired or cookie_value == "" or cookie_value == '""':
                self.cookies.pop(cookie_name, None)
            else:
                self.cookies[cookie_name] = cookie_value

        return response.status, resp_headers, raw

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        headers: dict[str, str] | None = None,
        raw_body: bytes | None = None,
        timeout: float = 30.0,
        omit_cookies: bool = False,
    ) -> tuple[int, dict[str, str], Any]:
        merged_headers = {"Accept": "application/json"}
        if headers:
            merged_headers.update(headers)
        status, resp_headers, raw = self.request_raw(
            method,
            path,
            body=body,
            headers=merged_headers,
            raw_body=raw_body,
            timeout=timeout,
            omit_cookies=omit_cookies,
        )
        text = raw.decode("utf-8", errors="replace")
        try:
            data = json.loads(text) if text else None
        except json.JSONDecodeError:
            data = text
        return status, resp_headers, data

    def csrf(self) -> str:
        status, _headers, data = self.request("GET", "/api/v1/auth/csrf")
        if status != 200 or not isinstance(data, dict) or "csrfToken" not in data:
            raise ApiClientError(f"GET /api/v1/auth/csrf -> {status}: {data}")
        return str(data["csrfToken"])

    def write(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        if_match: int | str | None = None,
        idempotency_key: str | None = None,
        csrf_token: str | None = None,
        origin: str | None = None,
        timeout: float = 30.0,
    ) -> tuple[int, dict[str, str], Any]:
        headers: dict[str, str] = {}
        if csrf_token is not None:
            headers["X-CSRF-Token"] = csrf_token
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        if if_match is not None:
            headers["If-Match"] = str(if_match)
        if origin is not None:
            headers["Origin"] = origin
        return self.request(method, path, body=body, headers=headers, timeout=timeout)

    def register(self, handle: str, password: str) -> tuple[int, dict[str, str], Any]:
        token = self.csrf()
        res = self.write(
            "POST",
            "/api/v1/auth/register",
            {"handle": handle, "password": password},
            idempotency_key=self.new_key(),
            csrf_token=token,
        )
        if res[0] in (200, 201):
            # Session token rotation invalidates prior CSRF token
            self.csrf()
        return res

    def login(self, handle: str, password: str) -> tuple[int, dict[str, str], Any]:
        token = self.csrf()
        res = self.write(
            "POST",
            "/api/v1/auth/login",
            {"handle": handle, "password": password},
            idempotency_key=self.new_key(),
            csrf_token=token,
        )
        if res[0] == 200:
            self.csrf()
        return res

    def guest(self) -> tuple[int, dict[str, str], Any]:
        token = self.csrf()
        res = self.write(
            "POST",
            "/api/v1/auth/guest",
            {},
            idempotency_key=self.new_key(),
            csrf_token=token,
        )
        if res[0] in (200, 201):
            self.csrf()
        return res

    def grant_consents(
        self, *purposes: str, notice_version: str = "1.0.0"
    ) -> list[tuple[int, dict[str, str], Any]]:
        results: list[tuple[int, dict[str, str], Any]] = []
        for purpose in purposes:
            token = self.csrf()
            res = self.write(
                "PUT",
                f"/api/v1/me/consents/{purpose}",
                {"granted": True, "noticeVersion": notice_version},
                idempotency_key=self.new_key(),
                csrf_token=token,
            )
            results.append(res)
        return results

    def upload_multipart(
        self,
        path: str,
        field_name: str,
        filename: str,
        content_type: str,
        data: bytes,
        *,
        extra_fields: dict[str, str] | None = None,
        if_match: int | str | None = None,
        idempotency_key: str | None = None,
        csrf_token: str | None = None,
        timeout: float = 30.0,
    ) -> tuple[int, dict[str, str], Any]:
        boundary = f"----CareerSimE2E{uuid.uuid4().hex}"
        chunks: list[bytes] = []
        for k, v in (extra_fields or {}).items():
            chunks.append(
                (
                    f"--{boundary}\r\n"
                    f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                    f"{v}\r\n"
                ).encode("utf-8")
            )
        chunks.append(
            (
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
                f"Content-Type: {content_type}\r\n\r\n"
            ).encode("utf-8")
        )
        chunks.append(data)
        chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
        body_bytes = b"".join(chunks)

        headers: dict[str, str] = {
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        }
        if csrf_token is not None:
            headers["X-CSRF-Token"] = csrf_token
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        if if_match is not None:
            headers["If-Match"] = str(if_match)
        return self.request("POST", path, raw_body=body_bytes, headers=headers, timeout=timeout)

    @staticmethod
    def poll_until(
        predicate: Callable[[], T | None],
        *,
        timeout: float = 60.0,
        interval: float = 0.5,
        diag_fn: Callable[[], str] | None = None,
        abort_fn: Callable[[], str | None] | None = None,
        max_connection_refused: int | None = None,
    ) -> T:
        deadline = time.monotonic() + timeout
        last_exc: Exception | None = None
        refused_streak = 0
        while time.monotonic() < deadline:
            if abort_fn is not None:
                abort_msg = abort_fn()
                if abort_msg:
                    raise RuntimeError(f"poll_until aborted: {abort_msg}")
            try:
                val = predicate()
                refused_streak = 0
                if val:
                    return val
            except ConnectionRefusedError as exc:
                last_exc = exc
                refused_streak += 1
                if max_connection_refused is not None and refused_streak >= max_connection_refused:
                    diag = ""
                    if diag_fn is not None:
                        try:
                            diag = diag_fn()
                        except Exception:
                            diag = ""
                    suffix = f"\n--- Process Diagnostics ---\n{diag}" if diag else ""
                    raise ConnectionRefusedError(
                        f"poll_until aborted after {refused_streak} consecutive ConnectionRefusedError(s): {exc}{suffix}"
                    ) from exc
            except Exception as exc:
                refused_streak = 0
                last_exc = exc
            time.sleep(interval)
        diag = ""
        if diag_fn is not None:
            try:
                diag = diag_fn()
            except Exception:
                diag = ""
        suffix = f"\n--- Process Diagnostics ---\n{diag}" if diag else ""
        raise TimeoutError(f"poll_until timed out after {timeout:.1f}s (last_exc={last_exc!r}){suffix}")


def _kill_process_tree(proc: subprocess.Popen[Any] | None, *, timeout: float = 10.0) -> None:
    if proc is None:
        return
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=timeout)
        return
    except Exception:
        pass
    if WINDOWS:
        subprocess.run(
            ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
    else:
        proc.kill()
    try:
        proc.wait(timeout=5)
    except Exception:
        pass


def _merge_loopback_no_proxy(env: dict[str, str]) -> None:
    existing: list[str] = []
    seen: set[str] = set()
    for key, raw in env.items():
        if key.lower() != "no_proxy":
            continue
        for part in raw.split(","):
            token = part.strip()
            if token and token.lower() not in seen:
                seen.add(token.lower())
                existing.append(token)
    if "*" in seen:
        merged = "*"
    else:
        for host in ("127.0.0.1", "localhost", "::1"):
            if host.lower() not in seen:
                seen.add(host.lower())
                existing.append(host)
        merged = ",".join(existing)
    env["NO_PROXY"] = merged
    env["no_proxy"] = merged


def _sanitized_base_env() -> dict[str, str]:
    removed = {"DATABASE_URL", "PYTHONPATH", "PYTHONHOME", "PYTHONPYCACHEPREFIX"}
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.upper().startswith(("PLATFORM_", "PG", "PYTEST_", "COVERAGE_"))
        and k.upper() not in removed
    }
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONNOUSERSITE"] = "1"
    _merge_loopback_no_proxy(env)
    return env


def _candidate_runtime_paths(
    env: dict[str, str],
    runtime_search_dirs: Sequence[Path] | None = None,
) -> list[Path]:
    """Build ordered candidate `runtime.json` paths when `data_dir` is omitted."""
    candidates: list[Path] = []

    def _add_dir_and_children(base: Path) -> None:
        candidates.append(base / "runtime.json")
        try:
            if base.is_dir():
                for child in sorted(base.iterdir()):
                    if child.is_dir():
                        candidates.append(child / "runtime.json")
        except OSError:
            pass

    for d in runtime_search_dirs or ():
        _add_dir_and_children(Path(d))

    if env.get("CAREER_SIM_DATA_DIR"):
        candidates.append(Path(env["CAREER_SIM_DATA_DIR"]) / "runtime.json")
    if env.get("LOCALAPPDATA"):
        candidates.append(Path(env["LOCALAPPDATA"]) / "com.career-sim.desktop" / "runtime.json")
    if env.get("PUBLIC"):
        _add_dir_and_children(Path(env["PUBLIC"]) / "CareerSimDesktop")
    prog_data = env.get("ProgramData") or env.get("PROGRAMDATA")
    if prog_data:
        _add_dir_and_children(Path(prog_data) / "CareerSimDesktop")
    sys_drive = env.get("SystemDrive") or env.get("SYSTEMDRIVE") or ("C:" if WINDOWS else "")
    if sys_drive:
        _add_dir_and_children(Path(f"{sys_drive}\\") / "CareerSimData")
    candidates.append(Path.home() / ".career-sim" / "data" / "runtime.json")
    if env.get("USERPROFILE"):
        candidates.append(Path(env["USERPROFILE"]) / ".career-sim" / "data" / "runtime.json")

    return list(dict.fromkeys(candidates))


class SupervisorHandle:
    """Handle for a running career-sim supervisor (dev or frozen career-sim.exe)."""

    def __init__(
        self,
        *,
        process: subprocess.Popen[bytes],
        data_dir: Path,
        stderr_path: Path,
        runtime_info: dict[str, Any],
    ) -> None:
        self.process = process
        self.data_dir = data_dir
        self.stderr_path = stderr_path
        self.runtime_info = runtime_info

    @property
    def api_port(self) -> int:
        return int(self.runtime_info["port"])

    @property
    def pg_port(self) -> int:
        return int(self.runtime_info["pgPort"])

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    def shutdown_graceful(self, *, timeout: float = 90.0) -> int:
        if self.process.poll() is not None:
            return int(self.process.returncode)
        if self.process.stdin is not None:
            try:
                self.process.stdin.write(b"shutdown\n")
                self.process.stdin.flush()
            except OSError:
                pass
        return int(self.process.wait(timeout=timeout))

    def kill_hard(self) -> None:
        _kill_process_tree(self.process, timeout=0.1)

    def stop(self) -> None:
        try:
            if self.process.poll() is None:
                self.shutdown_graceful(timeout=20.0)
        except Exception:
            self.kill_hard()
        finally:
            if self.process.poll() is None:
                self.kill_hard()

    def diagnostics(self, tail_chars: int = 3000) -> str:
        rc = self.process.poll()
        parts: list[str] = [
            f"supervisor_pid={self.process.pid} supervisor_poll={rc!r} data_dir={self.data_dir}"
        ]
        candidate_logs: list[tuple[str, Path]] = [("supervisor-stderr.log", self.stderr_path)]
        logs_dir = self.data_dir / "logs"
        for name in ("supervisor.log", "api.log", "worker.log", "postgres.log"):
            candidate_logs.append((name, logs_dir / name))
        for label, path in candidate_logs:
            try:
                if path.is_file():
                    txt = path.read_text(encoding="utf-8", errors="replace")
                    if txt:
                        parts.append(f"=== {label} (tail) ===\n{txt[-tail_chars:]}")
            except OSError:
                pass
        return "\n".join(parts)

    def check_alive(self) -> str | None:
        rc = self.process.poll()
        if rc is not None:
            return f"Supervisor process exited unexpectedly with returncode={rc}\n{self.diagnostics()}"
        return None


class PlatformProcessHarness:
    """Manages API + Worker subprocesses (Mode A) or Supervisor (Mode B) with clean teardown."""

    def __init__(self, *, keep_logs: bool = False) -> None:
        self.keep_logs = keep_logs
        self._log_dir: Path | None = None
        self._api_proc: subprocess.Popen[str] | None = None
        self._worker_proc: subprocess.Popen[str] | None = None
        self._api_port: int | None = None
        self._env: dict[str, str] = {}
        self._supervisors: list[SupervisorHandle] = []

    @property
    def api_port(self) -> int:
        if self._api_port is None:
            raise RuntimeError("API process has not been started")
        return self._api_port

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.api_port}"

    def _ensure_log_dir(self) -> Path:
        if self._log_dir is None:
            d = Path(tempfile.gettempdir()).resolve() / f"cs_e2e_app_{uuid.uuid4().hex[:10]}"
            d.mkdir(parents=True, exist_ok=True)
            self._log_dir = d
        return self._log_dir

    def start_api_worker(
        self,
        *,
        database_url: str,
        stub_base_url: str | None = None,
        ui_dir: Path | None = None,
        provider_mode: str = "mock",
        extra_env: dict[str, str] | None = None,
        timeout: float = 30.0,
    ) -> "PlatformProcessHarness":
        log_dir = self._ensure_log_dir()
        self._api_port = pick_free_port("127.0.0.1")

        env = _sanitized_base_env()
        env["PYTHONPATH"] = os.pathsep.join([str(PLATFORM_SRC), str(PLATFORM_DEPS)])
        env["PLATFORM_DATABASE_URL"] = database_url
        env["PLATFORM_API_HOST"] = "127.0.0.1"
        env["PLATFORM_API_PORT"] = str(self._api_port)
        env["PLATFORM_CONTRACTS_DIR"] = str(REPO_ROOT / "contracts")
        env["PLATFORM_ALEMBIC_INI"] = str(PLATFORM_ROOT / "alembic.ini")
        env["PLATFORM_MIGRATIONS_DIR"] = str(PLATFORM_ROOT / "migrations")
        env["PLATFORM_PROVIDER_MODE"] = provider_mode
        env["PLATFORM_WORKER_POLL_INTERVAL_SECONDS"] = "0.2"
        env["PLATFORM_JOB_BACKOFF_BASE_SECONDS"] = "0.5"
        if ui_dir is not None:
            env["PLATFORM_UI_DIR"] = str(ui_dir)
        if stub_base_url is not None:
            env["PLATFORM_OPENAI_BASE_URL"] = stub_base_url
        if extra_env:
            env.update(extra_env)
        self._env = env

        self._start_api_proc(log_dir, timeout=timeout)
        self._start_worker_proc(log_dir)
        return self

    def _start_api_proc(self, log_dir: Path, *, timeout: float = 30.0) -> None:
        api_log = (log_dir / "api.log").open("a", encoding="utf-8", errors="replace")
        try:
            self._api_proc = subprocess.Popen(
                [sys.executable, "-m", "career_sim", "api"],
                cwd=REPO_ROOT,
                env=self._env,
                stdin=subprocess.DEVNULL,
                stdout=api_log,
                stderr=subprocess.STDOUT,
                text=True,
            )
        finally:
            api_log.close()

        wait_port_open("127.0.0.1", self.api_port, timeout=timeout)
        client = ApiClient(self.base_url)

        def _ready() -> bool:
            if self._api_proc is not None and self._api_proc.poll() is not None:
                raise RuntimeError(f"API exited early ({self._api_proc.returncode}):\n{self.read_logs()}")
            s1, _, _ = client.request("GET", "/healthz")
            s2, _, _ = client.request("GET", "/readyz")
            return s1 == 200 and s2 == 200

        ApiClient.poll_until(_ready, timeout=timeout, interval=0.25)

    def _start_worker_proc(self, log_dir: Path) -> None:
        worker_log = (log_dir / "worker.log").open("a", encoding="utf-8", errors="replace")
        try:
            self._worker_proc = subprocess.Popen(
                [sys.executable, "-m", "career_sim", "worker"],
                cwd=REPO_ROOT,
                env=self._env,
                stdin=subprocess.DEVNULL,
                stdout=worker_log,
                stderr=subprocess.STDOUT,
                text=True,
            )
        finally:
            worker_log.close()
        time.sleep(0.25)
        if self._worker_proc.poll() is not None:
            raise RuntimeError(f"Worker exited early ({self._worker_proc.returncode}):\n{self.read_logs()}")

    def restart_worker(self, *, extra_env: dict[str, str] | None = None) -> None:
        _kill_process_tree(self._worker_proc)
        self._worker_proc = None
        if extra_env:
            self._env.update(extra_env)
        self._start_worker_proc(self._ensure_log_dir())

    def restart_api(self, *, extra_env: dict[str, str] | None = None, timeout: float = 30.0) -> None:
        _kill_process_tree(self._api_proc)
        self._api_proc = None
        if extra_env:
            self._env.update(extra_env)
        self._start_api_proc(self._ensure_log_dir(), timeout=timeout)

    def start_supervisor(
        self,
        *,
        data_dir: Path | None = None,
        pg_bin: Path,
        ui_dir: Path | None = None,
        api_port: int | None = None,
        pg_port: int | None = None,
        exe_path: Path | None = None,
        extra_env: dict[str, str] | None = None,
        runtime_search_dirs: Sequence[Path] | None = None,
        after_mtime: float = 0.0,
        timeout: float = 90.0,
    ) -> SupervisorHandle:
        log_dir = self._ensure_log_dir()
        stderr_path = log_dir / f"supervisor-stderr-{len(self._supervisors)}.log"
        env = _sanitized_base_env()
        if exe_path is None:
            env["PYTHONPATH"] = os.pathsep.join([str(PLATFORM_SRC), str(PLATFORM_DEPS)])
            cmd: list[str] = [sys.executable, "-m", "career_sim", "supervisor"]
        else:
            cmd = [str(exe_path), "supervisor"]

        if data_dir is not None:
            cmd.extend(["--data-dir", str(data_dir)])
        cmd.extend(["--pg-bin", str(pg_bin)])
        if ui_dir is not None:
            cmd.extend(["--ui-dir", str(ui_dir)])
        if api_port is not None:
            cmd.extend(["--api-port", str(api_port)])
        if pg_port is not None:
            cmd.extend(["--pg-port", str(pg_port)])
        if extra_env:
            env.update(extra_env)

        start_ts = max(after_mtime, time.time() - 1.0)
        stderr_fh = stderr_path.open("wb")
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=REPO_ROOT if exe_path is None else exe_path.parent,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=stderr_fh,
            )
        finally:
            stderr_fh.close()

        # Poll for runtime.json (either in explicit data_dir or discovered from fallback search dirs)
        deadline = time.monotonic() + timeout
        runtime_info: dict[str, Any] | None = None
        runtime_path = (data_dir / "runtime.json") if data_dir is not None else None
        resolved_data_dir = data_dir

        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stderr_txt = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.is_file() else ""
                raise RuntimeError(f"Supervisor exited early ({proc.returncode}):\n{stderr_txt}")
            candidates = (
                [runtime_path]
                if runtime_path is not None
                else _candidate_runtime_paths(env, runtime_search_dirs)
            )
            best_mtime = -1.0
            for cand in candidates:
                try:
                    if not cand.is_file():
                        continue
                    stat = cand.stat()
                except OSError:
                    continue
                if stat.st_mtime <= after_mtime:
                    continue
                if runtime_path is None and after_mtime == 0.0 and stat.st_mtime < start_ts:
                    continue
                try:
                    parsed = json.loads(cand.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if isinstance(parsed, dict) and "port" in parsed and stat.st_mtime > best_mtime:
                    best_mtime = stat.st_mtime
                    runtime_info = parsed
                    resolved_data_dir = cand.parent
            if runtime_info is not None:
                break
            time.sleep(0.3)

        if runtime_info is None:
            _kill_process_tree(proc)
            stderr_txt = stderr_path.read_text(encoding="utf-8", errors="replace") if stderr_path.is_file() else ""
            raise TimeoutError(f"Supervisor did not produce runtime.json within {timeout}s:\n{stderr_txt}")

        handle = SupervisorHandle(
            process=proc,
            data_dir=resolved_data_dir or Path(str(runtime_info.get("resolvedDataDir", "."))),
            stderr_path=stderr_path,
            runtime_info=runtime_info,
        )
        client = ApiClient(f"http://127.0.0.1:{runtime_info['port']}")
        try:
            ApiClient.poll_until(
                lambda: client.request("GET", "/healthz")[0] == 200,
                timeout=30.0,
                interval=0.25,
                diag_fn=handle.diagnostics,
                abort_fn=handle.check_alive,
                max_connection_refused=20,
            )
        except Exception:
            handle.stop()
            raise

        self._supervisors.append(handle)
        return handle

    def diagnostics(self, tail_chars: int = 3000) -> str:
        parts: list[str] = []
        if self._api_proc is not None:
            parts.append(f"api_pid={self._api_proc.pid} api_poll={self._api_proc.poll()!r}")
        if self._worker_proc is not None:
            parts.append(f"worker_pid={self._worker_proc.pid} worker_poll={self._worker_proc.poll()!r}")
        logs = self.read_logs()
        if logs:
            parts.append(logs)
        for sup in self._supervisors:
            parts.append(sup.diagnostics(tail_chars=tail_chars))
        return "\n".join(parts)

    def check_alive(self) -> str | None:
        if self._api_proc is not None and self._api_proc.poll() is not None:
            return f"API process exited unexpectedly with returncode={self._api_proc.returncode}\n{self.diagnostics()}"
        if self._worker_proc is not None and self._worker_proc.poll() is not None:
            return f"Worker process exited unexpectedly with returncode={self._worker_proc.returncode}\n{self.diagnostics()}"
        for sup in self._supervisors:
            msg = sup.check_alive()
            if msg:
                return msg
        return None

    def read_logs(self) -> str:
        if self._log_dir is None or not self._log_dir.is_dir():
            return ""
        parts: list[str] = []
        for p in sorted(self._log_dir.glob("*.log")):
            txt = p.read_text(encoding="utf-8", errors="replace")
            parts.append(f"=== {p.name} ===\n{txt[-4000:]}")
        return "\n".join(parts)

    def stop(self) -> None:
        for sup in reversed(self._supervisors):
            sup.stop()
        self._supervisors.clear()
        _kill_process_tree(self._worker_proc)
        _kill_process_tree(self._api_proc)
        self._worker_proc = None
        self._api_proc = None
        if not self.keep_logs and self._log_dir is not None and self._log_dir.exists():
            shutil.rmtree(self._log_dir, ignore_errors=True)
            self._log_dir = None

    def __enter__(self) -> "PlatformProcessHarness":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


__all__ = ["ApiClient", "ApiClientError", "PlatformProcessHarness", "SupervisorHandle"]
