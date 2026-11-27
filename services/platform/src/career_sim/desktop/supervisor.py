"""桌面端 supervisor：托管 postgres / api / worker 三个子进程的生命周期。

被 PyInstaller 冻结后的 exe 以 ``career-sim.exe supervisor`` 启动（见
``packaging/career-sim.spec`` 与 ``packaging/README.md``）；开发期也可以直接
``python -m career_sim.desktop supervisor`` 跑，用于本地验证。

设计约束：

- **全程无控制台窗口**：子进程一律带 ``CREATE_NO_WINDOW``；supervisor 与子进程的
  stdout/stderr 都重定向到数据目录下的日志文件。PyInstaller windowed 模式下
  ``sys.stdout``/``sys.stderr`` 是 ``None``，任何裸 ``print`` 都会 AttributeError，
  所以 ``main()`` 第一件事就是换掉它们。
- **幂等 bootstrap**：``alembic upgrade head`` 与 C01 seed 都可重复执行，因此每次
  启动都跑一遍，不引入「版本升级」分支。
- **端口自适应**：PG 与 API 端口都可能被占用（例如用户本机装有 PostgreSQL 且
  用了 55432），顺序向上扫描并把最终端口写进 ``runtime.json``。
- **注册已开放**（t14 移除邀请码）：``runtime.json`` 只含端口/版本/日志路径，
  不含任何邀请码字段。
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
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
#: PostgreSQL bin/ 目录的环境变量名。
PG_BIN_ENV = "CAREER_SIM_PG_BIN"
#: PG 端口环境变量名。
PG_PORT_ENV = "CAREER_SIM_PG_PORT"
#: 关闭指令（Rust 写入 supervisor 的 stdin）。
SHUTDOWN_COMMAND = "shutdown"


# --------------------------------------------------------------------------- #
# 小工具
# --------------------------------------------------------------------------- #
def _bundle_root() -> Path:
    """定位 alembic.ini / migrations / contracts 所在的目录。

    冻结运行时（onedir 或 onefile）PyInstaller 把 datas 解到 ``sys._MEIPASS``；
    源码树里本文件位于 ``services/platform/src/career_sim/desktop/supervisor.py``，
    根即 ``parents[3]``。
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(str(meipass))
    return Path(__file__).resolve().parents[3]


def _creationflags() -> int:
    """Windows 上不弹控制台窗口；其它平台没有这个概念。"""
    return CREATE_NO_WINDOW if os.name == "nt" else 0


def _port_is_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def _pick_port(preferred: int, host: str = "127.0.0.1") -> int:
    """从 preferred 起顺序扫描第一个可用端口。"""
    for port in range(preferred, min(preferred + PORT_SCAN_LIMIT, 65536)):
        if _port_is_free(port, host):
            return port
    raise RuntimeError(
        f"{preferred}–{preferred + PORT_SCAN_LIMIT - 1} 全部被占用，无法启动本地服务"
    )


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
        raise RuntimeError(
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
        self._stopping = False
        self._children: list[tuple[str, subprocess.Popen]] = []
        self._pg_process: subprocess.Popen | None = None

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
        env["PLATFORM_CONTRACTS_DIR"] = str(self.contracts_dir)
        env["PLATFORM_ALEMBIC_INI"] = str(root / "alembic.ini")
        env["PLATFORM_MIGRATIONS_DIR"] = str(root / "migrations")
        if self.ui_dir is not None:
            env["PLATFORM_UI_DIR"] = str(self.ui_dir)
        else:
            env.pop("PLATFORM_UI_DIR", None)
        # 桌面端永远只监听回环；供应商默认 mock（接入真实供应商前不得传真实数据）。
        env.setdefault("PLATFORM_PROVIDER_MODE", "mock")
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

    # -- PostgreSQL ---------------------------------------------------------
    def _initdb_if_needed(self) -> None:
        if (self.pgdata / "PG_VERSION").is_file():
            self.log("复用已有数据目录 %s（跳过 initdb）", self.pgdata)
            return
        self.log("首启：initdb -> %s", self.pgdata)
        self._first_run = True
        command = [
            str(self.pg_bin / "initdb.exe"),
            "-D",
            str(self.pgdata),
            "-U",
            "postgres",
            "-E",
            "UTF8",
            "--locale=C",
            "-A",
            "trust",
        ]
        self._run(command, self.logs_dir / "initdb.log", "initdb")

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
            raise RuntimeError(f"{name} 退出码 {completed.returncode}，日志 {log_path}")

    def start_postgres(self) -> None:
        self._initdb_if_needed()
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
        handle.close()  # 子进程已继承句柄
        self._wait_postgres_ready()

    def _wait_postgres_ready(self) -> None:
        import psycopg

        deadline = time.monotonic() + PG_READY_TIMEOUT
        last: Exception | None = None
        while time.monotonic() < deadline:
            if self._pg_process is not None and self._pg_process.poll() is not None:
                raise RuntimeError(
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
                    connection.execute("SELECT 1")
                self.log("postgres 就绪（127.0.0.1:%s）", self.pg_port)
                return
            except Exception as exc:  # noqa: BLE001 - 就绪探测要吃掉所有连接错误
                last = exc
                time.sleep(0.4)
        raise RuntimeError(f"postgres 在 {PG_READY_TIMEOUT}s 内未就绪：{last!r}")

    def stop_postgres(self) -> None:
        pg_ctl = self.pg_bin / "pg_ctl.exe"
        if pg_ctl.is_file():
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
            return
        # 没有 pg_ctl（裁剪过的 bin/）就退回信号/终止。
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
            raise RuntimeError(
                f"无法创建数据库 {self.database_url}；请检查 {self.logs_dir / 'postgres.log'}"
            )
        self.log("数据库就绪：%s", self.database_url)

    def bootstrap(self) -> None:
        """进程内跑「建库 + alembic upgrade head + C01 seed」（幂等）。"""
        root = _bundle_root()
        os.environ.update(
            {
                "PLATFORM_DATABASE_URL": self.database_url,
                "PLATFORM_CONTRACTS_DIR": str(self.contracts_dir),
                "PLATFORM_ALEMBIC_INI": str(root / "alembic.ini"),
                "PLATFORM_MIGRATIONS_DIR": str(root / "migrations"),
            }
        )
        self._ensure_database()
        from career_sim.cli import run_migrations
        from career_sim.content.seed import main as seed_main

        code = run_migrations(self.database_url)
        if code != 0:
            raise RuntimeError(f"alembic upgrade head 退出码 {code}")
        code = seed_main(
            ["--default", "--database-url", self.database_url, "--contracts", str(self.contracts_dir)]
        )
        if code != 0:
            raise RuntimeError(f"seed C01 退出码 {code}")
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
            handle.close()
            self._children.append((name, process))

    def _wait_api_ready(self) -> None:
        url = f"http://127.0.0.1:{self.api_port}/healthz"
        deadline = time.monotonic() + API_READY_TIMEOUT
        last: Exception | None = None
        while time.monotonic() < deadline:
            for name, process in self._children:
                if process.poll() is not None:
                    raise RuntimeError(
                        f"{name} 提前退出（码 {process.returncode}），"
                        f"见 {self.logs_dir / (name + '.log')}"
                    )
            try:
                with urllib.request.urlopen(url, timeout=3) as response:
                    if response.status == 200:
                        self.log("api 就绪：%s", url)
                        return
            except (urllib.error.URLError, OSError) as exc:
                last = exc
            time.sleep(0.4)
        raise RuntimeError(f"api 在 {API_READY_TIMEOUT}s 内未就绪：{last!r}")

    # -- runtime.json -------------------------------------------------------
    def write_runtime(self) -> None:
        payload = {
            "port": self.api_port,
            "pgPort": self.pg_port,
            "firstRun": self._first_run,
            "version": __version__,
            "logPath": str(self.logs_dir),
        }
        self.runtime_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        self.log("runtime.json -> %s %s", self.runtime_path, payload)

    # -- 主流程 -------------------------------------------------------------
    def start(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.log(
            "supervisor 启动 version=%s data=%s apiPort=%s pgPort=%s",
            __version__,
            self.data_dir,
            self.api_port,
            self.pg_port,
        )
        # PostgreSQL 的 Windows 限制：路径必须 ASCII（见 _require_ascii_path）。
        _require_ascii_path(self.pg_bin, "PostgreSQL bin/ 目录")
        _require_ascii_path(self.data_dir, "数据目录")
        self.start_postgres()
        self.bootstrap()
        self.start_services()
        self._wait_api_ready()
        self.write_runtime()

    def stop(self) -> None:
        if self._stopping:
            return
        self._stopping = True
        self.log("开始停机")
        for name, process in reversed(self._children):
            _terminate(process, name, self.log)
        self._children.clear()
        self.stop_postgres()
        self.log("停机完成")
        with contextlib.suppress(Exception):
            self._log_stream.flush()

    def wait_for_shutdown(self, stdin: Any) -> None:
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
def _default_data_dir() -> Path:
    env = os.environ.get(DATA_DIR_ENV)
    if env and env.strip():
        return Path(env.strip()).expanduser()
    local = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if local:
        return Path(local) / DEFAULT_APP_ID
    return Path.home() / ".career-sim" / "data"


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
    data_dir = args.data_dir or _default_data_dir()
    logs_dir = data_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_stream = _redirect_console_to_log(logs_dir / "supervisor.log")

    supervisor = Supervisor(
        data_dir=data_dir,
        pg_bin=args.pg_bin or _default_pg_bin(),
        ui_dir=args.ui_dir if args.ui_dir is not None else _default_ui_dir(),
        api_port=args.api_port if args.api_port is not None else DEFAULT_API_PORT,
        pg_port=args.pg_port if args.pg_port is not None else DEFAULT_PG_PORT,
        log_stream=log_stream,
    )

    def _on_signal(signum: int, _frame: Any) -> None:
        supervisor.log("收到信号 %s，准备停机", signum)
        supervisor.stop()
        raise SystemExit(0)

    for signum in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(ValueError, OSError):
            signal.signal(signum, _on_signal)

    try:
        supervisor.api_port = _pick_port(supervisor.api_port)
        supervisor.pg_port = _pick_port(supervisor.pg_port)
        supervisor.start()
    except Exception as exc:  # noqa: BLE001 - 启动失败必须落日志再退出
        supervisor.log("启动失败：%s: %s", type(exc).__name__, exc)
        supervisor.stop()
        return 1

    try:
        supervisor.wait_for_shutdown(sys.stdin)
    finally:
        supervisor.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
