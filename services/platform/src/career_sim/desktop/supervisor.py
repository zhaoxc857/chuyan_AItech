"""桌面端 supervisor：托管 postgres / api / worker 三个子进程的生命周期。

被 PyInstaller 冻结后的 exe 以 ``career-sim.exe supervisor`` 启动（见
``packaging/career-sim.spec`` 与 ``packaging/README.md``）；开发期也可以直接
``python -m career_sim.desktop supervisor`` 跑，用于本地验证。

设计约束：

- **全程无控制台窗口**：子进程一律带 ``CREATE_NO_WINDOW``；supervisor 与子进程的
  stdout/stderr 都重定向到数据目录下的日志文件。PyInstaller windowed 模式下
  ``sys.stdout``/``sys.stderr`` 是 ``None``，任何裸 ``print`` 都会 AttributeError，
  所以 ``main()`` 第一件事就是换掉它们。
- **幂等 bootstrap**：``alembic upgrade head`` 与 content seed 都可重复执行，因此每次
  启动都跑一遍，不引入「版本升级」分支。
- **端口自适应**：PG 与 API 端口都可能被占用（例如用户本机装有 PostgreSQL 且
  用了 55432），依次尝试首选区间和系统动态分配，把最终端口写进 ``runtime.json``。
- **注册已开放**（t14 移除邀请码）：``runtime.json`` 只含端口/版本/日志路径，
  不含任何邀请码字段。
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import ctypes
import hashlib
import io
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any

from career_sim import __version__
from career_sim.desktop import (
    API_READY_TIMEOUT,
    CREATE_NO_WINDOW,
    DEFAULT_API_PORT,
    DEFAULT_APP_ID,
    DEFAULT_PG_PORT,
    PG_READY_TIMEOUT,
    PORT_SCAN_LIMIT,
    TERMINATE_GRACE,
)

#: 数据目录的环境变量名（Rust sidecar 注入）。
DATA_DIR_ENV = "CAREER_SIM_DATA_DIR"
#: Rust sidecar 告知 supervisor 已发生非 ASCII 回退的环境变量名。
DATA_DIR_FALLBACK_ENV = "CAREER_SIM_DATA_DIR_FALLBACK"
#: 数据目录回退原因环境变量名。
DATA_DIR_REASON_ENV = "CAREER_SIM_DATA_DIR_REASON"
#: 触发回退前的原始 %LOCALAPPDATA% 路径环境变量名。
ORIGINAL_LOCALAPPDATA_ENV = "CAREER_SIM_ORIGINAL_LOCALAPPDATA"
#: 默认回退原因标识（Interface Contract 5）。
DEFAULT_FALLBACK_REASON = "non_ascii_localappdata"
#: PostgreSQL bin/ 目录的环境变量名。
PG_BIN_ENV = "CAREER_SIM_PG_BIN"
#: PG 端口环境变量名。
PG_PORT_ENV = "CAREER_SIM_PG_PORT"
#: 关闭指令（Rust 写入 supervisor 的 stdin）。
SHUTDOWN_COMMAND = "shutdown"
# 日志尚不可用，无法写本次启动标记。与桌面 main.rs 的 log_startup_failure 一一对应。
EXIT_LOG_PERMISSION = 81
EXIT_LOG_BUSY = 82
EXIT_LOG_UNAVAILABLE = 83
#: 回环健康检查专用无代理 opener（绕过 HTTP_PROXY 与 Windows 系统代理）。
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


class StartupError(RuntimeError):
    """稳定的桌面诊断标识。可读文案可以调整，不参与分类。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class DataDirResolution:
    """数据目录解析结果（含非 ASCII 回退元数据）。"""

    data_dir: Path
    fallback: bool = False
    reason: str | None = None
    original_local_appdata: str | None = None


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def _bundle_root() -> Path:
    """定位 alembic.ini / migrations / contracts 所在的目录。

    冻结运行时（onedir）优先使用与 ``career-sim.exe`` 同级的目录（与构建后同步布局对齐），
    否则回退到 PyInstaller ``sys._MEIPASS``；源码树里位于 ``parents[3]``。
    """
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        if (exe_dir / "alembic.ini").is_file():
            return exe_dir
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(str(meipass))
    return Path(__file__).resolve().parents[3]


def _is_ascii_str(value: str) -> bool:
    return all(ord(ch) <= 127 for ch in value)


def _user_hash_8(local_appdata: str) -> str:
    normalized = local_appdata.rstrip("\\/")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:8]


def _try_short_path_ascii(path: Path) -> Path | None:
    if os.name != "nt" or not path.exists():
        return None
    try:
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        get_short = kernel32.GetShortPathNameW
        get_short.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        get_short.restype = wintypes.DWORD
        buf = ctypes.create_unicode_buffer(1024)
        written = get_short(str(path), buf, len(buf))
        if written == 0 or written >= len(buf):
            return None
        short = buf.value
        if not short or not _is_ascii_str(short):
            return None
        short_path = Path(short)
        return short_path if short_path.exists() else None
    except Exception:
        return None


def _is_dir_writable(path: Path) -> bool:
    if not _is_ascii_str(str(path)):
        return False
    try:
        path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            return False
        probe = path / f".cs-write-probe-{os.getpid()}"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def _normalize_drive_root(raw_drive: str) -> Path:
    cleaned = raw_drive.strip()
    if len(cleaned) == 2 and cleaned[1] == ":":
        return Path(f"{cleaned}\\")
    return Path(cleaned)


def _is_postgres_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            proc = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=_creationflags(),
                timeout=10,
                check=False,
            )
            if proc.returncode != 0 or not proc.stdout.strip():
                raise OSError("tasklist did not complete")
            for row in csv.reader(io.StringIO(proc.stdout)):
                if len(row) >= 2 and row[1].strip().isdigit() and int(row[1].strip()) == pid:
                    return "postgres" in row[0].strip().lower()
            return False
        except (OSError, subprocess.SubprocessError, csv.Error) as exc:
            raise StartupError("POSTGRES_OWNER_UNKNOWN", "无法确认数据库进程是否存活，已保留 postmaster.pid，请稍后重试") from exc
    proc_comm = Path(f"/proc/{pid}/comm")
    if proc_comm.is_file():
        with contextlib.suppress(OSError):
            return "postgres" in proc_comm.read_text(encoding="utf-8", errors="replace").lower()
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError as exc:
        raise StartupError("POSTGRES_OWNER_UNKNOWN", "无法确认数据库进程是否存活，已保留 postmaster.pid") from exc


def _creationflags() -> int:
    """Windows 上不弹控制台窗口；其它平台没有这个概念。"""
    return CREATE_NO_WINDOW if os.name == "nt" else 0


def _create_kill_on_close_job() -> int | None:
    """Windows 作业对象：supervisor 异常退出时内核自动终止全部子进程，防止孤儿 postgres/api/worker。"""
    if os.name != "nt":
        return None
    try:
        from ctypes import wintypes

        class _IoCounters(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_uint64),
                ("WriteOperationCount", ctypes.c_uint64),
                ("OtherOperationCount", ctypes.c_uint64),
                ("ReadTransferCount", ctypes.c_uint64),
                ("WriteTransferCount", ctypes.c_uint64),
                ("OtherTransferCount", ctypes.c_uint64),
            ]

        class _BasicLimitInfo(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class _ExtendedLimitInfo(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", _BasicLimitInfo),
                ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [
            wintypes.HANDLE,
            wintypes.INT,
            wintypes.LPVOID,
            wintypes.DWORD,
        ]
        kernel32.SetInformationJobObject.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            return None
        info = _ExtendedLimitInfo()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))
        if not ok:
            kernel32.CloseHandle(job)
            return None
        return int(job)
    except Exception:
        return None


def _assign_process_to_job(job_handle: int | None, process: subprocess.Popen[Any]) -> None:
    if os.name != "nt" or not job_handle:
        return
    try:
        from ctypes import wintypes

        proc_handle = getattr(process, "_handle", None)
        if not proc_handle:
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject(wintypes.HANDLE(job_handle), wintypes.HANDLE(int(proc_handle)))
    except Exception:
        pass


def _close_job_handle(job_handle: int | None) -> None:
    if os.name != "nt" or not job_handle:
        return
    with contextlib.suppress(Exception):
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle(wintypes.HANDLE(job_handle))


def _port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def _pick_port(preferred: int, host: str = "127.0.0.1") -> int:
    """优先复用惯用范围，整段不可用或显式指定 0 时由系统在原地址分配。"""
    if preferred:
        for port in range(preferred, min(preferred + PORT_SCAN_LIMIT, 65536)):
            if _port_is_free(port, host):
                return port
    # Windows 可整段保留或占用端口。让系统挑选可绑定的动态端口，仍只使用
    # 同一回环地址。探测与子进程绑定之间的竞争由原有启动重试处理。
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((host, 0))
            return probe.getsockname()[1]
    except OSError as exc:
        raise StartupError("PORT_UNAVAILABLE", "系统未能分配本地端口，无法启动本地服务") from exc


def _require_ascii_path(path: Path, label: str) -> None:
    """PostgreSQL 在 Windows 上无法在**非 ASCII 路径**下初始化/运行。

    实测：initdb 的 bootstrap 后端会把安装目录（``<bin>/../share/postgresql``）
    与数据目录按 GBK 取字节再按 UTF8 解释，报
    ``FATAL: invalid byte sequence for encoding "UTF8": 0xc7 0xe9``
    （``职`` 的 GBK 字节），initdb 退出码 1 且不产生 PG_VERSION。
    这与数据库编码无关，只与路径编码有关；换成 ASCII 路径（或 subst 出一个
    ASCII 盘符）即通过。Tauri 安装目录（``%LOCALAPPDATA%\\<app-id>``）本身是
    ASCII，正式打包不受影响——这里挡的是「用户把数据目录指到中文路径」和
    「开发仓库恰好在中文路径下」这两种情况，避免白屏且无任何提示。
    """
    try:
        path_str = str(path)
    except Exception:  # pragma: no cover - Path 总可 str
        return
    offenders = sorted({char for char in path_str if ord(char) > 127})
    if offenders:
        raise StartupError(
            "PATH_UNSUPPORTED",
            f"{label} 含非 ASCII 字符 {offenders!r}：{path_str}。"
            "PostgreSQL 在 Windows 上无法在非 ASCII 路径下初始化，"
            "请把数据目录与 PostgreSQL 安装目录放到纯 ASCII 路径下"
            "（或用 subst 映射一个 ASCII 盘符）。"
        )


def _terminate(process: subprocess.Popen | None, name: str, log: Any) -> int | None:
    """先 terminate、宽限后 kill；返回退出码（仍在跑则 None）。"""
    if process is None or process.poll() is not None:
        return None if process is None else process.returncode
    log("停止 %s (pid=%s)", name, process.pid)
    with contextlib.suppress(Exception):
        process.terminate()
    deadline = time.monotonic() + TERMINATE_GRACE
    while time.monotonic() < deadline:
        if process.poll() is not None:
            return process.returncode
        time.sleep(0.2)
    log("%s 未在 %ss 内退出，强制结束", name, TERMINATE_GRACE)
    with contextlib.suppress(Exception):
        process.kill()
    with contextlib.suppress(Exception):
        process.wait(timeout=10)
    return process.returncode


# --------------------------------------------------------------------------- #
# Supervisor
# --------------------------------------------------------------------------- #
class Supervisor:
    """postgres + api + worker 的生命周期托管者（单实例，进程内）。"""

    def __init__(
        self,
        *,
        data_dir: Path,
        pg_bin: Path,
        ui_dir: Path | None,
        api_port: int,
        pg_port: int,
        log_stream: IO[str],
        data_dir_fallback: bool = False,
        fallback_reason: str | None = None,
        original_local_appdata: str | None = None,
    ) -> None:
        self.data_dir = data_dir
        self.pg_bin = pg_bin
        self.ui_dir = ui_dir
        self.api_port = api_port
        self.pg_port = pg_port
        self._log_stream = log_stream
        self.logs_dir = data_dir / "logs"
        self.runtime_path = data_dir / "runtime.json"
        self.pgdata = data_dir / "pgdata"
        self._first_run = False
        self.stage = "获取数据目录独占权"
        self._stopping = False
        self._lock_file: IO[bytes] | None = None
        self.instance_id = os.environ.get("CAREER_SIM_INSTANCE") or uuid.uuid4().hex
        self._children: list[tuple[str, subprocess.Popen]] = []
        self._pg_process: subprocess.Popen | None = None
        self._job_handle: int | None = _create_kill_on_close_job()
        self._data_dir_fallback = data_dir_fallback
        self._fallback_reason = fallback_reason
        self._original_local_appdata = original_local_appdata

    # -- 日志 ---------------------------------------------------------------
    def log(self, message: str, *args: Any) -> None:
        timestamp = time.strftime("%Y-%m-%dT%H:%M:%S")
        line = f"[{timestamp}] {message % args if args else message}"
        try:
            self._log_stream.write(line + "\n")
            self._log_stream.flush()
        except Exception:  # pragma: no cover - 日志写失败不能拖垮服务
            pass

    # -- 环境 ---------------------------------------------------------------
    def record_failure(self, error: Exception) -> None:
        # 只把可读的阶段和已知错误传给桌面，详细堆栈仍留在本地日志。
        detail = str(error).splitlines()[0][:180] if isinstance(error, RuntimeError) and str(error) else type(error).__name__
        code = error.code if isinstance(error, StartupError) else "UNKNOWN"
        if getattr(error, "winerror", None) in (32, 33):
            code = "FILE_BUSY"
            detail = "文件持续被占用。请关闭其他安装或升级窗口，稍后重试。请保留数据目录。"
        elif isinstance(error, PermissionError):
            code = "ACCESS_DENIED"
            detail = "当前账号无权操作该目录，请检查安装目录和数据目录的读写权限。"
        with contextlib.suppress(OSError):
            (self.logs_dir / "startup-error.txt").write_text(
                f"{self.instance_id}\n{self.stage}失败：{detail}", encoding="utf-8"
            )

        # 保留旧壳和安装验收工具依赖的两行原文。新壳只接受本次实例的独立错误码。
        with contextlib.suppress(OSError):
            (self.logs_dir / "startup-code.txt").write_text(
                f"{self.instance_id}\n{code}", encoding="utf-8"
            )

    @contextlib.contextmanager
    def _timed_step(self, phase: str, failure_code: str) -> Iterator[None]:
        """用单调钟记录各步骤耗时。桌面侧另计从进程入口到就绪和首屏的累计时间。"""
        started = time.monotonic()
        status = "failed"
        try:
            yield
            status = "skipped" if phase == "initdb" and not self._first_run else "ok"
        except (StartupError, PermissionError):
            raise
        except Exception as exc:
            # 迁移、导入等库调用也可能直接抛异常。仅保留异常类型，避免写出连接串。
            if getattr(exc, "winerror", None) in (32, 33):
                raise
            raise StartupError(failure_code, type(exc).__name__) from exc
        finally:
            event = {
                "instanceId": self.instance_id,
                "phase": phase,
                "status": status,
                "durationMs": round((time.monotonic() - started) * 1000),
            }
            with contextlib.suppress(OSError), (self.logs_dir / "startup-timing.jsonl").open(
                "a", encoding="utf-8"
            ) as stream:
                stream.write(json.dumps(event) + "\n")

    def child_env(self) -> dict[str, str]:
        """子进程环境：显式指向 bundle 内的 alembic/migrations/contracts。

        ``career_sim.cli`` 在**导入时**按「环境变量 > 源码树 > cwd」解析
        alembic.ini / migrations，冻结布局下源码树推断不成立，所以这里必须显式给。
        """
        root = _bundle_root()
        env = dict(os.environ)
        env["PLATFORM_DATABASE_URL"] = self.database_url
        env["PLATFORM_API_HOST"] = "127.0.0.1"
        env["PLATFORM_API_PORT"] = str(self.api_port)
        env["CAREER_SIM_INSTANCE"] = self.instance_id
        env["PLATFORM_CONTRACTS_DIR"] = str(self.contracts_dir)
        content_dir = self.content_dir
        if content_dir is not None:
            env["PLATFORM_CONTENT_DIR"] = str(content_dir)
        env["PLATFORM_ALEMBIC_INI"] = str(root / "alembic.ini")
        env["PLATFORM_MIGRATIONS_DIR"] = str(root / "migrations")
        if self.ui_dir is not None:
            env["PLATFORM_UI_DIR"] = str(self.ui_dir)
        else:
            env.pop("PLATFORM_UI_DIR", None)
        # 桌面端永远只监听回环；默认 auto，按账号 BYOK 槽位优先解析真实供应商，未配置时使用本地/内置能力。
        env.setdefault("PLATFORM_PROVIDER_MODE", "auto")
        env.setdefault("PLATFORM_PROVIDER_ASR", "auto")
        env.setdefault("PLATFORM_PROVIDER_TTS", "auto")
        env.setdefault("PLATFORM_AUDIO_STAGING_DIR", str(self.data_dir / "audio_staging"))
        env["CAREER_SIM_DATA_DIR"] = str(self.data_dir)
        if self._data_dir_fallback:
            env[DATA_DIR_FALLBACK_ENV] = "1"
            env[DATA_DIR_REASON_ENV] = self._fallback_reason or DEFAULT_FALLBACK_REASON
            if self._original_local_appdata is not None:
                env[ORIGINAL_LOCALAPPDATA_ENV] = self._original_local_appdata
        return env

    @property
    def database_url(self) -> str:
        return f"postgresql+psycopg://postgres@127.0.0.1:{self.pg_port}/career_sim"

    @property
    def contracts_dir(self) -> Path:
        bundled = _bundle_root() / "contracts"
        if (bundled / "enums.json").is_file():
            return bundled
        # 源码树/未打包运行：沿用逐级向上搜索。
        from career_sim.contracts_path import require_contracts_dir

        return require_contracts_dir()

    @property
    def content_dir(self) -> Path | None:
        bundled = _bundle_root() / "content"
        if (bundled / "catalog.json").is_file():
            return bundled
        from career_sim.content_path import default_content_dir

        return default_content_dir()

    # -- PostgreSQL ---------------------------------------------------------
    def _ensure_pg_writable_acls(self, cluster: Path | None = None) -> None:
        """在 Windows 上仅对 pgdata 与 logs 设 Low Integrity Level（绝不碰 <data_dir> 根或 pgsql 链接）。"""
        if os.name != "nt":
            return
        for target in (cluster or self.pgdata, self.logs_dir):
            try:
                target.mkdir(parents=True, exist_ok=True)
                completed = subprocess.run(
                    ["icacls", str(target), "/setintegritylevel", "(OI)(CI)L"],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=_creationflags(),
                    timeout=15,
                    check=False,
                )
                if completed.returncode != 0:
                    self.log(
                        "icacls 设置 Low IL 失败（非致命）%s: %s",
                        target,
                        (completed.stderr or completed.stdout).strip(),
                    )
            except Exception as exc:  # noqa: BLE001
                self.log("icacls 设置 Low IL 异常（非致命）%s: %s", target, exc)

    def _cleanup_stale_postmaster_pid(self) -> None:
        pid_file = self.pgdata / "postmaster.pid"
        if not pid_file.is_file():
            return
        try:
            first_line = pid_file.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
            pid = int(first_line)
            if not 0 < pid <= 0x7fffffff:
                raise ValueError("invalid PID")
        except (OSError, IndexError, ValueError) as exc:
            raise StartupError("POSTGRES_OWNER_UNKNOWN", "无法确认数据库进程，已保留 postmaster.pid，请检查数据库日志") from exc
        if _is_postgres_pid_alive(pid):
            raise StartupError("POSTGRES_ACTIVE", f"数据库仍在运行（PID {pid}），请关闭上一个实例后再试")
        # 进程查询期间另一个旧版本可能刚好关闭或启动。
        try:
            if pid_file.read_text(encoding="utf-8", errors="replace").splitlines()[:1] != [first_line]:
                raise StartupError("POSTGRES_OWNER_UNKNOWN", "数据库进程状态发生变化，已保留 postmaster.pid，请稍后重试")
            pid_file.unlink()
        except FileNotFoundError:
            return
        self.log("已清理崩溃残留的 postmaster.pid（pid=%s 未运行）：%s", pid, pid_file)

    def _set_stage(self, stage: str) -> None:
        self.stage = stage
        self.log("启动阶段：%s", stage)
        # 锁已归本实例持有。桌面只接受当前启动标识和固定的阶段名称。
        with contextlib.suppress(OSError):
            (self.logs_dir / "startup-stage.txt").write_text(
                f"{self.instance_id}\n{stage}", encoding="utf-8"
            )

    def _retry_sharing(self, operation: Callable[[], object]) -> None:
        """只重试本地文件共享/锁冲突，不重放数据库初始化、迁移或进程启动。"""
        delays = (0.08, 0.16, 0.32, 0.64, 1.28)
        for attempt in range(len(delays) + 1):
            try:
                operation()
                return
            except OSError as exc:
                if getattr(exc, "winerror", None) not in (32, 33) or attempt == len(delays):
                    raise
                self.log("%s：文件被占用，等待后重试（%s/%s）", self.stage, attempt + 1, len(delays))
                time.sleep(delays[attempt])

    def _initdb_if_needed(self) -> None:
        if (self.pgdata / "PG_VERSION").is_file():
            self.log("复用已有数据目录 %s（跳过 initdb）", self.pgdata)
            return
        if self.pgdata.exists():
            if any(self.pgdata.iterdir()):
                raise StartupError("PGDATA_INCOMPLETE", "数据库目录非空但缺少 PG_VERSION，已保留原数据，请检查备份并恢复")
            self.pgdata.rmdir()
        # 在同一卷的独立目录初始化。中断或失败时，下次不会把半成品当成原有数据库。
        staging = self.data_dir / f"pg-init-{uuid.uuid4().hex}"
        self._ensure_pg_writable_acls(staging)
        self._set_stage("初始化本地数据库")
        self.log("首启：initdb -> %s", self.pgdata)
        self._first_run = True
        command = [
            str(self.pg_bin / "initdb.exe"),
            "-D",
            str(staging),
            "-U",
            "postgres",
            "-E",
            "UTF8",
            "--locale=C",
            "-A",
            "trust",
        ]
        self._run(command, self.logs_dir / "initdb.log", "initdb")
        if not (staging / "PG_VERSION").is_file():
            raise StartupError("INITDB_FAILED", "初始化未生成 PG_VERSION，已保留临时目录")
        self._retry_sharing(lambda: staging.rename(self.pgdata))

    def _run(self, command: list[str], log_path: Path, name: str) -> None:
        self.log("exec %s: %s", name, " ".join(command))
        with log_path.open("a", encoding="utf-8", errors="replace") as handle:
            completed = subprocess.run(
                command,
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.STDOUT,
                creationflags=_creationflags(),
                check=False,
            )
        if completed.returncode != 0:
            detail = f"{name} 退出码 {completed.returncode}，日志 {log_path}"
            if name == "initdb":
                raise StartupError("INITDB_FAILED", detail)
            raise RuntimeError(detail)

    def start_postgres(self) -> None:
        with self._timed_step("initdb", "INITDB_FAILED"):
            self._initdb_if_needed()
        self._set_stage("启动数据库")
        with self._timed_step("postgres_start", "POSTGRES_FAILED"):
            self._ensure_pg_writable_acls()
            self._cleanup_stale_postmaster_pid()
            for attempt in range(3):
                self.pg_port = _pick_port(self.pg_port)
                try:
                    self._launch_postgres()
                    return
                except RuntimeError:
                    if attempt == 2 or _port_is_free(self.pg_port):
                        raise
                    self.log("数据库端口 %s 冲突，重新选端口", self.pg_port)
                    self.stop_postgres()
                    self._cleanup_stale_postmaster_pid()
                    self.pg_port += 1

    def _owns_postgres(self) -> bool:
        proc = self._pg_process
        if proc is None or proc.poll() is not None:
            return False
        try:
            lines = (self.pgdata / "postmaster.pid").read_text(encoding="utf-8").splitlines()
            return int(lines[0]) == proc.pid and int(lines[3]) == self.pg_port
        except (OSError, ValueError, IndexError):
            return False

    def _launch_postgres(self) -> None:
        command = [
            str(self.pg_bin / "postgres.exe"),
            "-D",
            str(self.pgdata),
            "-p",
            str(self.pg_port),
            "-c",
            "listen_addresses=127.0.0.1",
        ]
        self.log("exec postgres: %s", " ".join(command))
        handle = (self.logs_dir / "postgres.log").open("a", encoding="utf-8", errors="replace")
        self._pg_process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=handle,
            stderr=subprocess.STDOUT,
            creationflags=_creationflags(),
            cwd=str(self.pg_bin),
        )
        _assign_process_to_job(self._job_handle, self._pg_process)
        handle.close()  # 子进程已继承句柄
        self._wait_postgres_ready()

    def _wait_postgres_ready(self) -> None:
        import psycopg

        deadline = time.monotonic() + PG_READY_TIMEOUT
        last: Exception | None = None
        while time.monotonic() < deadline:
            if self._pg_process is not None and self._pg_process.poll() is not None:
                raise StartupError(
                    "POSTGRES_EXITED",
                    f"postgres 提前退出（码 {self._pg_process.returncode}），"
                    f"见 {self.logs_dir / 'postgres.log'}"
                )
            try:
                with psycopg.connect(
                    host="127.0.0.1",
                    port=self.pg_port,
                    user="postgres",
                    dbname="postgres",
                    connect_timeout=3,
                ) as connection:
                    row = connection.execute("SHOW data_directory").fetchone()
                    if not row or not self.pgdata.samefile(row[0]) or not self._owns_postgres():
                        raise RuntimeError("数据库目录或进程不属于本次启动")
                self.log("postgres 就绪（127.0.0.1:%s）", self.pg_port)
                return
            except Exception as exc:  # noqa: BLE001 - 就绪探测要吃掉所有连接错误
                last = exc
                time.sleep(0.4)
        raise StartupError("POSTGRES_TIMEOUT", f"postgres 在 {PG_READY_TIMEOUT}s 内未就绪：{last!r}")

    def stop_postgres(self) -> None:
        if self._pg_process is None:
            return
        pg_ctl = self.pg_bin / "pg_ctl.exe"
        if self._owns_postgres() and pg_ctl.is_file() and (self.pgdata / "PG_VERSION").is_file():
            try:
                self._run(
                    [
                        str(pg_ctl),
                        "-D",
                        str(self.pgdata),
                        "-m",
                        "fast",
                        "-t",
                        str(TERMINATE_GRACE),
                        "stop",
                    ],
                    self.logs_dir / "postgres-stop.log",
                    "pg_ctl stop",
                )
                self._pg_process = None
                return
            except Exception as exc:  # noqa: BLE001
                self.log("pg_ctl stop 失败，回退进程终止：%s", exc)
        # 没有 pg_ctl 或 pg_ctl 失败就退回信号/终止。
        _terminate(self._pg_process, "postgres", self.log)
        self._pg_process = None

    # -- bootstrap ----------------------------------------------------------
    def _database_name(self) -> str:
        return self.database_url.rsplit("/", 1)[1].split("?")[0]

    def _ensure_database(self) -> None:
        """确保目标库存在（initdb 只建 postgres/template0/template1）。"""
        from sqlalchemy import text

        from career_sim.db import ensure_database, make_engine

        ensure_database(self.database_url)
        admin_url = self.database_url.rsplit("/", 1)[0] + "/postgres"
        engine = make_engine(admin_url)
        try:
            with engine.connect() as conn:
                exists = conn.execute(
                    text("SELECT 1 FROM pg_database WHERE datname = :name"),
                    {"name": self._database_name()},
                ).scalar_one_or_none()
        finally:
            engine.dispose()
        if not exists:
            raise StartupError(
                "DATABASE_FAILED",
                f"无法创建数据库 {self.database_url}；请检查 {self.logs_dir / 'postgres.log'}"
            )
        self.log("数据库就绪：%s", self.database_url)

    def bootstrap(self) -> None:
        """进程内跑「建库 + alembic upgrade head + content seed」（幂等）。"""
        root = _bundle_root()
        env_updates = {
            "PLATFORM_DATABASE_URL": self.database_url,
            "PLATFORM_CONTRACTS_DIR": str(self.contracts_dir),
            "PLATFORM_ALEMBIC_INI": str(root / "alembic.ini"),
            "PLATFORM_MIGRATIONS_DIR": str(root / "migrations"),
        }
        content_dir = self.content_dir
        if content_dir is not None:
            env_updates["PLATFORM_CONTENT_DIR"] = str(content_dir)
        os.environ.update(env_updates)
        with self._timed_step("database", "DATABASE_FAILED"):
            self._ensure_database()
        with self._timed_step("migrations", "MIGRATION_FAILED"):
            from career_sim.cli import run_migrations

            code = run_migrations(self.database_url)
            if code != 0:
                raise StartupError("MIGRATION_FAILED", f"alembic upgrade head 退出码 {code}")
        with self._timed_step("seed", "SEED_FAILED"):
            from career_sim.content.seed import main as seed_main

            seed_args = [
                "--default",
                "--database-url",
                self.database_url,
                "--contracts",
                str(self.contracts_dir),
            ]
            if content_dir is not None:
                seed_args.extend(["--content", str(content_dir)])
            code = seed_main(seed_args)
            if code != 0:
                raise StartupError("SEED_FAILED", f"seed 退出码 {code}")
        self.log("bootstrap 完成（建库 + 迁移 + seed）")

    # -- api / worker -------------------------------------------------------
    def _service_argv(self, name: str) -> list[str]:
        """子进程命令行：冻结运行时用 exe 的 argv 分派，开发时退回 ``-m career_sim``。"""
        if getattr(sys, "frozen", False):
            return [str(Path(sys.executable).resolve()), name]
        return [sys.executable, "-m", "career_sim", name]

    def start_services(self) -> None:
        env = self.child_env()
        for name in ("api", "worker"):
            argv = self._service_argv(name)
            log_path = self.logs_dir / f"{name}.log"
            handle = log_path.open("a", encoding="utf-8", errors="replace")
            self.log("exec %s: %s", name, " ".join(argv))
            process = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=handle,
                stderr=subprocess.STDOUT,
                creationflags=_creationflags(),
                env=env,
                cwd=str(self.data_dir),
            )
            _assign_process_to_job(self._job_handle, process)
            handle.close()
            self._children.append((name, process))

    def _wait_api_ready(self) -> None:
        url = f"http://127.0.0.1:{self.api_port}/readyz"
        started = time.monotonic()
        deadline = started + API_READY_TIMEOUT
        next_notice = started + 30
        last: Exception | None = None
        while time.monotonic() < deadline:
            for name, process in self._children:
                if process.poll() is not None:
                    raise StartupError(
                        "API_EXITED" if name == "api" else "WORKER_EXITED",
                        f"{name} 提前退出（码 {process.returncode}），"
                        f"见 {self.logs_dir / (name + '.log')}"
                    )
            try:
                with _NO_PROXY_OPENER.open(url, timeout=3) as response:
                    if response.status == 200 and response.headers.get("X-Career-Instance") == self.instance_id:
                        self.log("api 就绪：%s", url)
                        return
            except (urllib.error.URLError, OSError) as exc:
                last = exc
            now = time.monotonic()
            if now >= next_notice:
                self.log("仍在等待本地 API 就绪，已等待 %.1f 秒，端口 %s", now - started, self.api_port)
                next_notice = now + 30
            time.sleep(0.4)
        raise StartupError("API_TIMEOUT", f"api 在 {API_READY_TIMEOUT}s 内未就绪：{last!r}")

    # -- runtime.json -------------------------------------------------------
    def write_runtime(self) -> None:
        payload: dict[str, Any] = {
            "port": self.api_port,
            "pgPort": self.pg_port,
            "instanceId": self.instance_id,
            "firstRun": self._first_run,
            "version": __version__,
            "logPath": str(self.logs_dir),
            "resolvedDataDir": str(self.data_dir),
        }
        if self._data_dir_fallback:
            payload["dataDirFallback"] = True
            payload["reason"] = self._fallback_reason or DEFAULT_FALLBACK_REASON
            if self._original_local_appdata is not None:
                payload["originalLocalAppData"] = self._original_local_appdata
        pending = self.runtime_path.with_suffix(".tmp")
        pending.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        self._retry_sharing(lambda: pending.replace(self.runtime_path))
        self.log("runtime.json -> %s %s", self.runtime_path, payload)

    # -- 主流程 -------------------------------------------------------------
    def start(self) -> None:
        started = time.monotonic()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        lock = (self.data_dir / "service.lock").open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            lock.close()
            raise StartupError("SERVICE_ACTIVE", "此目录的本地服务已在运行，请稍后重试") from exc
        self._lock_file = lock
        self._set_stage("检查安装和数据路径")
        self._retry_sharing(lambda: self.runtime_path.unlink(missing_ok=True))
        self.log(
            "supervisor 启动 version=%s instance=%s data=%s apiPort=%s pgPort=%s",
            __version__,
            self.instance_id,
            self.data_dir,
            self.api_port,
            self.pg_port,
        )
        if self._data_dir_fallback:
            self.log(
                "数据目录已自动回退（fallback）至纯 ASCII 路径：reason=%s originalLocalAppData=%s resolvedDataDir=%s",
                self._fallback_reason or DEFAULT_FALLBACK_REASON,
                self._original_local_appdata or "",
                self.data_dir,
            )
        # PostgreSQL 的 Windows 限制：路径必须 ASCII（见 _require_ascii_path）。
        _require_ascii_path(self.pg_bin, "PostgreSQL bin/ 目录")
        _require_ascii_path(self.data_dir, "数据目录")
        self._set_stage("检查数据库目录")
        self.start_postgres()
        self._set_stage("数据库迁移与题库导入")
        self.bootstrap()
        self._set_stage("启动 API 和后台任务")
        with self._timed_step("api_ready", "SERVICE_FAILED"):
            for attempt in range(3):
                self.api_port = _pick_port(self.api_port)
                self.start_services()
                try:
                    self._wait_api_ready()
                    break
                except RuntimeError:
                    if attempt == 2 or _port_is_free(self.api_port):
                        raise
                    self.log("API 端口 %s 冲突，重新选端口", self.api_port)
                    self._stop_services()
                    self.api_port += 1
        self._set_stage("写入服务运行信息")
        self.write_runtime()
        self.log("启动完成 instance=%s 用时 %.2f 秒", self.instance_id, time.monotonic() - started)
        self.stage = "监测本地服务"

    def _stop_services(self) -> None:
        for name, process in reversed(self._children):
            _terminate(process, name, self.log)
        self._children.clear()

    def stop(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        self.log("开始停机")
        self._stop_services()
        self.stop_postgres()
        if self._lock_file is not None:
            with contextlib.suppress(OSError):
                self.runtime_path.unlink(missing_ok=True)
            self._lock_file.close()
            self._lock_file = None
        _close_job_handle(self._job_handle)
        self._job_handle = None
        self.log("停机完成")
        with contextlib.suppress(Exception):
            self._log_stream.flush()

    def wait_for_shutdown(self, stdin: Any) -> None:
        # stdin 可能永远阻塞。让主线程持续观察三个子进程。
        done = threading.Event()

        def read_commands() -> None:
            try:
                self._read_commands(stdin)
            finally:
                done.set()

        threading.Thread(target=read_commands, daemon=True).start()
        while not done.wait(0.5) and not self._stopping:
            for name, child in [*self._children, ("postgres", self._pg_process)]:
                if child is not None and child.poll() is not None:
                    raise StartupError(f"{name.upper()}_EXITED", f"{name} 异常退出（码 {child.returncode}）")

    def _read_commands(self, stdin: Any) -> None:
        """阻塞直到 stdin 收到 ``shutdown`` 行、stdin 为 EOF/不可用，或收到终止信号。

        windowed 冻结下 ``sys.stdin`` 是 ``None``：此时退化成轮询，由信号处理器
        负责停机（见 ``main``）。
        """
        if stdin is None:
            self.log("stdin 不可用，改为轮询等待停机信号")
            while not self._stopping:
                time.sleep(0.5)
            return
        while True:
            try:
                line = stdin.readline()
            except Exception:  # noqa: BLE001 - stdin 关闭/异常都当作停机
                line = ""
            if line == "":
                # EOF（Rust 关掉了管道）：按停机处理，避免孤儿进程。
                self.log("stdin EOF，按停机处理")
                return
            command = line.strip().lower()
            if command == SHUTDOWN_COMMAND:
                self.log("收到 shutdown 指令")
                return
            if command:
                self.log("忽略未知指令: %r", command)


# --------------------------------------------------------------------------- #
# 入口
# --------------------------------------------------------------------------- #
def _resolve_fallback_data_dir(original_local_appdata: str) -> DataDirResolution:
    local_path = Path(original_local_appdata)
    short = _try_short_path_ascii(local_path)
    if short is not None:
        short_cand = short / DEFAULT_APP_ID
        if _is_dir_writable(short_cand):
            return DataDirResolution(
                data_dir=short_cand,
                fallback=True,
                reason=DEFAULT_FALLBACK_REASON,
                original_local_appdata=original_local_appdata,
            )

    hash8 = _user_hash_8(original_local_appdata)
    candidates: list[Path] = []
    pub = os.environ.get("PUBLIC", "").strip()
    if pub:
        candidates.append(Path(pub) / "CareerSimDesktop" / hash8)
    prog_data = os.environ.get("PROGRAMDATA", "").strip()
    if prog_data:
        candidates.append(Path(prog_data) / "CareerSimDesktop" / hash8)
    sys_drive = os.environ.get("SYSTEMDRIVE", "").strip()
    if sys_drive:
        candidates.append(_normalize_drive_root(sys_drive) / "CareerSimData" / hash8)
    user_profile = os.environ.get("USERPROFILE", "").strip()
    if user_profile:
        candidates.append(Path(user_profile) / ".career-sim" / "data" / hash8)
    home_env = os.environ.get("HOME", "").strip()
    if home_env:
        candidates.append(Path(home_env) / ".career-sim" / "data" / hash8)
    candidates.append(Path.home() / ".career-sim" / "data" / hash8)

    seen: set[Path] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        if _is_dir_writable(cand):
            return DataDirResolution(
                data_dir=cand,
                fallback=True,
                reason=DEFAULT_FALLBACK_REASON,
                original_local_appdata=original_local_appdata,
            )

    raise RuntimeError(
        f"LOCALAPPDATA 含非 ASCII 字符（{original_local_appdata}），"
        "且所有 ASCII 回退数据目录均不可写或无权限，无法启动本地 PostgreSQL。"
    )


def resolve_data_dir_info(explicit_data_dir: Path | None = None) -> DataDirResolution:
    """解析数据目录；显式指定时不自动回退，默认 %LOCALAPPDATA% 含非 ASCII 时回退。"""
    if explicit_data_dir is not None or os.environ.get(DATA_DIR_ENV, "").strip():
        chosen = (
            explicit_data_dir.expanduser()
            if explicit_data_dir is not None
            else Path(os.environ[DATA_DIR_ENV].strip()).expanduser()
        )
        fallback_flag = os.environ.get(DATA_DIR_FALLBACK_ENV, "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        if fallback_flag:
            return DataDirResolution(
                data_dir=chosen,
                fallback=True,
                reason=os.environ.get(DATA_DIR_REASON_ENV) or DEFAULT_FALLBACK_REASON,
                original_local_appdata=(
                    os.environ.get(ORIGINAL_LOCALAPPDATA_ENV)
                    or os.environ.get("LOCALAPPDATA")
                ),
            )
        return DataDirResolution(data_dir=chosen, fallback=False)

    local = (os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or "").strip()
    if local:
        standard = Path(local) / DEFAULT_APP_ID
        if _is_ascii_str(str(standard)):
            return DataDirResolution(data_dir=standard, fallback=False)
        return _resolve_fallback_data_dir(local)

    home_default = Path.home() / ".career-sim" / "data"
    if _is_ascii_str(str(home_default)):
        return DataDirResolution(data_dir=home_default, fallback=False)
    return _resolve_fallback_data_dir(str(home_default))


def _default_data_dir() -> Path:
    return resolve_data_dir_info().data_dir


def _default_pg_bin() -> Path:
    env = os.environ.get(PG_BIN_ENV)
    if env and env.strip():
        return Path(env.strip()).expanduser()
    # Tauri 打包布局：<bundle>/career-sim/postgres/bin
    return Path(sys.executable).resolve().parent / "postgres" / "bin"


def _default_ui_dir() -> Path | None:
    env = os.environ.get("PLATFORM_UI_DIR")
    if env and env.strip():
        return Path(env.strip()).expanduser()
    bundled = Path(sys.executable).resolve().parent / "ui"
    return bundled if bundled.is_dir() else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="career-sim-desktop",
        description="桌面端 supervisor：托管内嵌 PostgreSQL + API + Worker",
    )
    parser.add_argument("--data-dir", type=Path, default=None, help="数据目录（PG 数据/日志/runtime.json）")
    parser.add_argument("--pg-bin", type=Path, default=None, help="PostgreSQL bin/ 目录")
    parser.add_argument("--ui-dir", type=Path, default=None, help="静态 UI 目录（不传则不挂载）")
    parser.add_argument("--api-port", type=int, default=None, help="API 端口（被占则顺序扫描）")
    parser.add_argument("--pg-port", type=int, default=None, help="PostgreSQL 端口（被占则顺序扫描）")
    return parser


def _redirect_console_to_log(log_path: Path) -> IO[str]:
    """把 stdout/stderr 换成日志文件；返回日志句柄（调用方负责保持引用）。

    PyInstaller windowed 模式下 ``sys.stdout``/``sys.stderr`` 为 ``None``；
    即便有控制台，桌面端也不该往用户的终端刷日志。
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = log_path.open("a", encoding="utf-8", errors="replace")
    sys.stdout = handle
    sys.stderr = handle
    return handle


def main(argv: list[str] | None = None) -> int:
    args, _unknown = build_parser().parse_known_args(argv)
    try:
        resolution = resolve_data_dir_info(args.data_dir)
    except Exception as exc:  # noqa: BLE001 - 回退目录全部不可写时明确诊断并退出
        if sys.stderr is not None:
            with contextlib.suppress(Exception):
                sys.stderr.write(f"[career-sim supervisor] {type(exc).__name__}: {exc}\n")
                sys.stderr.flush()
        return 1

    data_dir = resolution.data_dir
    logs_dir = data_dir / "logs"
    orig_stdout, orig_stderr = sys.stdout, sys.stderr
    # mkdir 与追加打开都在重定向函数中。只重试短暂的 Windows 共享冲突，不启动任何子进程。
    for attempt in range(3):
        try:
            log_stream = _redirect_console_to_log(logs_dir / "supervisor.log")
            break
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if winerror in (32, 33):
                if attempt == 2:
                    return EXIT_LOG_BUSY
                time.sleep(0.08 * (attempt + 1))
                continue
            if winerror == 5 or (winerror is None and isinstance(exc, PermissionError)):
                return EXIT_LOG_PERMISSION
            return EXIT_LOG_UNAVAILABLE

    supervisor = Supervisor(
        data_dir=data_dir,
        pg_bin=args.pg_bin or _default_pg_bin(),
        ui_dir=args.ui_dir if args.ui_dir is not None else _default_ui_dir(),
        api_port=args.api_port if args.api_port is not None else DEFAULT_API_PORT,
        pg_port=args.pg_port if args.pg_port is not None else DEFAULT_PG_PORT,
        log_stream=log_stream,
        data_dir_fallback=resolution.fallback,
        fallback_reason=resolution.reason,
        original_local_appdata=resolution.original_local_appdata,
    )

    def _on_signal(signum: int, _frame: Any) -> None:
        supervisor.log("收到信号 %s，准备停机", signum)
        supervisor.stop()
        raise SystemExit(0)

    for signum in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(ValueError, OSError):
            signal.signal(signum, _on_signal)

    try:
        try:
            supervisor.start()
        except Exception as exc:  # noqa: BLE001 - 启动失败必须落日志再退出
            supervisor.log("启动失败：%s: %s", type(exc).__name__, exc)
            supervisor.record_failure(exc)
            supervisor.stop()
            return 1

        try:
            supervisor.wait_for_shutdown(sys.stdin)
        except RuntimeError as exc:
            supervisor.log("运行失败：%s", exc)
            supervisor.record_failure(exc)
            return 1
        finally:
            supervisor.stop()
        return 0
    finally:
        if sys.stdout is log_stream:
            sys.stdout = orig_stdout
        if sys.stderr is log_stream:
            sys.stderr = orig_stderr
        with contextlib.suppress(Exception):
            log_stream.close()


if __name__ == "__main__":
    raise SystemExit(main())
