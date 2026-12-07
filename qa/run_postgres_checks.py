"""用独立 PostgreSQL 跑质量门；PG 不可用即失败，不降级 SQLite。

用法：python qa/run_postgres_checks.py [--safe-copy] [pytest 参数...]
--safe-copy 默认写入副本内 .local/postgres-checks/<随机标识>/，也可用 --runtime-dir
指定副本内尚不存在的目录。始终排除 tests/test_byok_windows.py（Windows 系统凭据）。
安全模式仅接受 -q/-v/-x/-r/-k/-m/--maxfail 等选择与报告参数，不接受测试路径或插件覆盖。
默认模式保留系统临时目录及完整后端测试行为；两种模式均保留运行目录便于排错。
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "services" / "platform"
WINDOWS = os.name == "nt"
INIT_TIMEOUT = 120
START_WAIT = 30
STOP_WAIT = 10
STATUS_TIMEOUT = 5
TEST_TIMEOUT = 900
CREDENTIAL_TEST = "tests/test_byok_windows.py"


class CheckError(Exception):
    """运行前安全检查不满足；不能通过回退目录或数据库绕过。"""


def confined(path: Path, boundary: Path, label: str) -> Path:
    """先解析 ..、符号链接及 Windows junction，再判断严格子路径。"""
    resolved = path.resolve()
    root = boundary.resolve()
    if resolved == root or not resolved.is_relative_to(root):
        raise CheckError(f"{label}必须位于 {root} 内，解析后为 {resolved}")
    return resolved


def runtime_path(safe_copy: bool, requested: str | None) -> Path:
    if requested is not None and not safe_copy:
        raise CheckError("--runtime-dir 仅可与 --safe-copy 一起使用")
    if safe_copy:
        candidate = Path(requested) if requested else Path(".local/postgres-checks") / uuid.uuid4().hex
        if not candidate.is_absolute():
            candidate = ROOT / candidate
        runtime = confined(candidate, ROOT, "运行目录")
    else:
        try:
            runtime = Path(tempfile.gettempdir()).resolve() / f"career-sim-qa-{uuid.uuid4().hex}"
        except (OSError, RuntimeError) as exc:
            raise CheckError(f"无法解析系统临时目录：{exc}") from exc
    # 不复用已有目录，也就不会对已有实例执行 stop 或让 pytest 删除旧 basetemp。
    if runtime.exists() or runtime.is_symlink():
        raise CheckError(f"运行目录已存在，拒绝复用：{runtime}")
    return runtime


def require_ascii(runtime: Path, binaries: Path | None = None) -> None:
    if WINDOWS and (not str(runtime).isascii() or (binaries is not None and not str(binaries).isascii())):
        raise CheckError(
            "Windows PostgreSQL 的 ASCII 路径要求不满足："
            f"运行目录={runtime}，工具目录={binaries}。"
            "在启动前退出；安全模式不创建副本外目录、链接或 ASCII 副本。"
        )


def find_binaries() -> Path:
    suffix = ".exe" if WINDOWS else ""
    candidates = [
        PLATFORM / "packaging/dist/postgres/pgsql/bin",
        PLATFORM / "packaging/dist/career-sim/postgres/bin",
    ]
    binaries = next((path for path in candidates if (path / f"pg_ctl{suffix}").is_file()), None)
    if binaries is None:
        pg_ctl = shutil.which(f"pg_ctl{suffix}")
        if pg_ctl is None:
            raise CheckError("需要本机 PostgreSQL bin 或桌面打包目录中的 PostgreSQL；不会降级 SQLite。")
        binaries = Path(pg_ctl).resolve().parent
    for name in ("initdb", "pg_ctl", "postgres"):
        if not (binaries / f"{name}{suffix}").is_file():
            raise CheckError(f"PostgreSQL 工具不完整：缺少 {binaries / (name + suffix)}")
    return binaries.resolve()


def safe_pytest_args(args: list[str]) -> list[str]:
    """安全模式只允许选择/报告选项，禁止覆盖路径、配置、插件及排除规则。"""
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in {"-x", "--exitfirst", "--quiet", "--verbose"} or re.fullmatch(r"-(?:q+|v+|r[fsxXapPFEANw]+)", arg):
            index += 1
            continue
        if arg in {"-k", "-m", "-r", "--maxfail"}:
            index += 1
            if index >= len(args) or not args[index] or args[index].startswith("-"):
                raise CheckError(f"安全模式参数 {arg} 需要一个非选项值")
            value = args[index]
            if arg == "--maxfail" and (not value.isdecimal() or int(value) < 1):
                raise CheckError("--maxfail 必须为正整数")
            if arg == "-r" and not re.fullmatch(r"[fsxXapPFEANw]+", value):
                raise CheckError("-r 只接受 pytest 报告字符")
            index += 1
            continue
        if re.fullmatch(r"--maxfail=[0-9]+", arg) and int(arg.split("=", 1)[1]) > 0:
            index += 1
            continue
        raise CheckError(f"安全模式不允许 pytest 参数 {arg!r}；仅允许 -q/-v/-x/-r/-k/-m/--maxfail")
    return args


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


def child_environment(runtime: Path, port: int, safe_copy: bool) -> dict[str, str]:
    # libpq 的 PGHOST/PGSERVICE/PGOPTIONS 等也不能把本次连接重定向到外部实例。
    removed = {"DATABASE_URL", "PYTHONPATH", "PYTHONHOME", "PYTHONPYCACHEPREFIX"}
    env = {
        key: value for key, value in os.environ.items()
        if not key.upper().startswith(("PLATFORM_", "PG", "PYTEST_", "COVERAGE_"))
        and key.upper() not in removed
    }
    url = f"postgresql+psycopg://postgres@127.0.0.1:{port}/career_sim_test"
    env.update(
        PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1",
        PLATFORM_REQUIRE_POSTGRES="1", PLATFORM_DATABASE_URL=url, PLATFORM_TEST_DATABASE_URL=url,
        PLATFORM_ENVIRONMENT="test", PLATFORM_CONTRACTS_DIR=str(ROOT / "contracts"),
        PLATFORM_PROVIDER_MODE="mock", PLATFORM_PROVIDER_ACTOR="mock",
        PLATFORM_PROVIDER_JUDGE="mock", PLATFORM_PROVIDER_ASR="mock",
        PGHOST="127.0.0.1", PGPORT=str(port), PGUSER="postgres", PGDATABASE="career_sim_test",
        PGCONNECT_TIMEOUT="5", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    )
    if safe_copy:
        home = runtime / "home"
        env.update(
            TMP=str(runtime / "tmp"), TEMP=str(runtime / "tmp"), TMPDIR=str(runtime / "tmp"),
            HOME=str(home), USERPROFILE=str(home), APPDATA=str(home / "config"),
            LOCALAPPDATA=str(home / "local"), XDG_CACHE_HOME=str(runtime / "cache"),
            XDG_CONFIG_HOME=str(home / "config"), XDG_DATA_HOME=str(home / "data"),
            XDG_STATE_HOME=str(home / "state"), XDG_RUNTIME_DIR=str(home / "run"),
            PYTHONUSERBASE=str(home / "python"), PYTHONPYCACHEPREFIX=str(runtime / "cache/pycache"),
            PGSYSCONFDIR=str(home / "config"),
        )
    _merge_loopback_no_proxy(env)
    return env


def test_command(runtime: Path, args: list[str], safe_copy: bool) -> list[str]:
    command = [sys.executable, "-B", "-s", str(PLATFORM / "scripts/run-tests.py")]
    if safe_copy:
        command += [
            "-c", str(PLATFORM / "pyproject.toml"), str(PLATFORM / "tests"),
            "-p", "no:cacheprovider", "-o", f"cache_dir={runtime / 'cache/pytest'}",
            "--basetemp", str(runtime / "pytest-tmp"),
            "--ignore", str(PLATFORM / CREDENTIAL_TEST),
        ]
    return [*command, *args]


def stop_instance(binaries: Path, runtime: Path, env: dict[str, str], safe_copy: bool) -> bool:
    """仅停止本次新目录的实例；fast + immediate + 状态探测总等待上限 40 秒。"""
    suffix = ".exe" if WINDOWS else ""
    data = runtime / "data"
    for mode in ("fast", "immediate"):
        try:
            # 测试可能改动目录；绝不沿被替换的链接停止别的实例。
            if runtime.resolve() != runtime or confined(data, runtime, "清理数据目录") != data:
                raise CheckError("运行目录或数据目录解析结果已改变，拒绝停止未知实例")
            if safe_copy:
                confined(runtime, ROOT, "清理运行目录")
        except (CheckError, OSError, RuntimeError) as exc:
            print(f"清理安全检查失败：{exc}", file=sys.stderr, flush=True)
            return False
        base = [str(binaries / f"pg_ctl{suffix}"), "-D", str(data)]
        try:
            subprocess.run(
                [*base, "-m", mode, "-w", "-t", str(STOP_WAIT), "stop"],
                check=True, env=env, cwd=ROOT, timeout=STOP_WAIT + 5,
            )
            return True
        except (OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            print(f"清理 {mode} stop 失败：{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        try:
            status = subprocess.run(
                [*base, "status"], env=env, cwd=ROOT, capture_output=True,
                timeout=STATUS_TIMEOUT,
            )
            if status.returncode == 3:  # pg_ctl 明确报告该目录没有运行中的服务器。
                print("本次实例已停止（pg_ctl status=3）。", flush=True)
                return True
            if status.returncode != 0:
                print(f"清理 status 返回 {status.returncode}，无法确认已停止。", file=sys.stderr, flush=True)
        except (OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            print(f"清理 status 失败：{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
    print(f"无法确认本次实例已停止，请人工检查 {data}；未停止任何其他实例。", file=sys.stderr, flush=True)
    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--safe-copy", action="store_true", help="副本内安全模式；不是完整后端全部通过")
    parser.add_argument("--runtime-dir", help="安全模式的新运行目录，相对路径按源码副本根解析；拒绝已有目录及解析后逃逸")
    options, args = parser.parse_known_args(argv)
    if args[:1] == ["--"]:
        args = args[1:]
    args = args or ["-ra"]
    runtime = None
    binaries = None
    env: dict[str, str] = {}
    startup_attempted = False
    result = 1
    phase = "运行前检查"
    try:
        if options.safe_copy:
            safe_pytest_args(args)
            for path in (PLATFORM, PLATFORM / "scripts/run-tests.py", PLATFORM / "tests", PLATFORM / "pyproject.toml", ROOT / "contracts"):
                confined(path, ROOT, "源码路径")
            print(
                f"副本内安全模式：排除 {CREDENTIAL_TEST}（Windows 系统凭据写入/跨进程往返）。"
                "结果不代表完整后端全部通过；PG 不可用即失败，不降级 SQLite。",
                flush=True,
            )
        runtime = runtime_path(options.safe_copy, options.runtime_dir)
        # 中文副本路径在 Windows 下直接失败，不创建外部 ASCII 目录或链接。
        require_ascii(runtime)
        binaries = find_binaries()
        if options.safe_copy:
            require_ascii(runtime, binaries)
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        env = child_environment(runtime, port, options.safe_copy)
        runtime.mkdir(parents=True)
        if WINDOWS:
            phase = "运行目录 ACL 设置"
            # 仅本次新目录：initdb 降权进程需要低完整性可写目录。
            subprocess.run(
                ["icacls", str(runtime), "/setintegritylevel", "(OI)(CI)L"],
                check=True, stdout=subprocess.DEVNULL, env=env, cwd=ROOT, timeout=10,
            )
            if not str(binaries).isascii():
                # 仅旧模式保留原有 ASCII 复制行为，目的地仍是本次运行目录。
                copied = runtime / "postgres"
                shutil.copytree(binaries.parent, copied)
                # 可执行文件与 DLL 不可继承 Low IL，否则在受限令牌下触发 0xC0000142。
                subprocess.run(
                    ["icacls", str(copied), "/setintegritylevel", "(OI)(CI)M", "/T", "/Q"],
                    check=True, stdout=subprocess.DEVNULL, env=env, cwd=ROOT, timeout=20,
                )
                binaries = copied / "bin"
        for relative in ("data", "logs", "tmp", "cache", "home/config", "home/local", "home/data", "home/state", "home/run", "home/python"):
            confined(runtime / relative, runtime, "运行子目录").mkdir(parents=True, exist_ok=True)
        suffix = ".exe" if WINDOWS else ""
        data = runtime / "data"
        phase = "initdb"
        subprocess.run(
            [str(binaries / f"initdb{suffix}"), "-D", str(data), "-U", "postgres", "-A", "trust", "--encoding=UTF8", "--locale=C"],
            check=True, env=env, cwd=ROOT, timeout=INIT_TIMEOUT,
        )
        print(f"独立测试实例：{runtime}，端口 {port}；运行目录保留用于排错。", flush=True)
        phase = "PostgreSQL 启动"
        # pg_ctl 失败/超时不等于服务器没启动；必须在调用前建立清理责任。
        startup_attempted = True
        pg_opts = f"-h 127.0.0.1 -p {port} -F"
        if not WINDOWS:
            pg_opts += " -c unix_socket_directories=''"
        subprocess.run(
            [str(binaries / f"pg_ctl{suffix}"), "-D", str(data), "-l", str(runtime / "logs/postgres.log"),
             "-o", pg_opts, "-w", "-t", str(START_WAIT), "start"],
            check=True, env=env, cwd=ROOT, timeout=START_WAIT + 5,
        )
        phase = "后端测试"
        result = subprocess.run(
            test_command(runtime, args, options.safe_copy), cwd=PLATFORM, env=env,
            timeout=TEST_TIMEOUT,
        ).returncode
        if result:
            print(f"后端测试失败：退出码 {result}", file=sys.stderr, flush=True)
    except (CheckError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"{phase}失败：{type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        if isinstance(exc, subprocess.TimeoutExpired):
            result = 124
        elif isinstance(exc, subprocess.CalledProcessError):
            result = exc.returncode if exc.returncode > 0 else 1
        else:
            result = 1
    except KeyboardInterrupt:
        print(f"{phase}被中断。", file=sys.stderr, flush=True)
        result = 130
    finally:
        if startup_attempted and binaries is not None and runtime is not None:
            if not stop_instance(binaries, runtime, env, options.safe_copy) and result == 0:
                result = 1
    return result


if __name__ == "__main__":
    raise SystemExit(main())
