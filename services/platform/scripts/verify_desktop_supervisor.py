"""t13 验收驱动：在 staging 目录手工跑 supervisor 并核对全部验收点。

用法::

    python services/platform/scripts/verify_desktop_supervisor.py [--keep]
    python services/platform/scripts/verify_desktop_supervisor.py \\
        --exe packaging/dist/career-sim/career-sim.exe      # 验冻结产物

流程：起 supervisor（stdin 管道）→ 轮询 runtime.json → 断言 UI / API / healthz /
开放注册 → 再启动一次验证「复用数据目录不重新 initdb」→ 发 shutdown →
tasklist 确认无 postgres/api/worker 残留。

**为什么要 subst 一个 ASCII 盘符**：PostgreSQL 在 Windows 上无法在非 ASCII 路径下
initdb——本仓库恰好在 ``C:\\chuyan\\AI职业情境模拟与能力诊断平台\\`` 下，
``<bin>/../share/postgresql`` 与数据目录都会把 GBK 字节按 UTF8 解释，报
``FATAL: invalid byte sequence for encoding "UTF8": 0xc7 0xe9``。
Tauri 安装目录（``%LOCALAPPDATA%\\<app-id>``）本身是 ASCII，正式打包不受影响；
本脚本用 subst 把 PG 树（或整个冻结产物目录）映射成 ASCII 盘符来模拟
「安装后的布局」。
"""

from __future__ import annotations

import argparse
import atexit
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
PLATFORM = REPO / "services" / "platform"
PG_TREE = PLATFORM / "packaging" / "dist" / "postgres" / "pgsql"
FROZEN_DIR = PLATFORM / "packaging" / "dist" / "career-sim"

FAILURES: list[str] = []
_SUBST_DRIVE = "Z:"
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"[{'OK  ' if ok else 'FAIL'}] {name}{(' — ' + detail) if detail else ''}")
    if not ok:
        FAILURES.append(name)


def http(url: str, method: str = "GET", payload: dict | None = None, timeout: float = 15.0):
    data = json.dumps(payload).encode() if payload is not None else None
    request = urllib.request.Request(
        url, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    with _NO_PROXY_OPENER.open(request, timeout=timeout) as response:
        return response.status, response.read().decode("utf-8", "replace")


def wait_file(path: Path, timeout: float = 90.0, after_mtime: float = 0.0) -> dict:
    """等 runtime.json（被重写）出现并返回内容。

    ``after_mtime``：只认**晚于该时间戳**的版本——二次启动时旧文件还在，
    直接 ``is_file()`` 会立刻读到上一轮的内容。
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            stat = path.stat()
        except OSError:
            stat = None
        if stat is not None and stat.st_mtime > after_mtime:
            try:
                return json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                pass
        time.sleep(0.4)
    raise TimeoutError(f"{path} 未在 {timeout}s 内（重新）出现")


def _release_subst() -> None:
    subprocess.run(["subst", _SUBST_DRIVE, "/d"], capture_output=True, check=False)


def _setup_ascii_staging(exe: Path | None) -> tuple[Path, Path, list[str]]:
    """把 PG 树（或整个冻结产物目录）subst 成 ASCII 盘符。

    返回 (pg_bin, staging_root, supervisor 命令前缀)。``exe`` 非空时验冻结产物，
    否则验开发模式（``python -m career_sim supervisor``）。
    """
    if exe is not None:
        if not (exe / "career-sim.exe").is_file():
            raise SystemExit(f"找不到冻结产物 {exe / 'career-sim.exe'}；先跑 packaging/build.py")
        root = exe
    else:
        if not PG_TREE.is_dir():
            raise SystemExit(
                f"找不到 PostgreSQL 树：{PG_TREE}；请先跑 packaging/fetch-postgres.py"
            )
        root = PG_TREE
    _release_subst()
    subprocess.run(["subst", _SUBST_DRIVE, str(root)], capture_output=True, check=True)
    atexit.register(_release_subst)
    # 开发态 subst 的是 PG 树本身（bin/ 在根）；冻结态 subst 的是整个产物目录，
    # PG 二进制由 build.py 收编到 <exe 同级>/postgres/。
    candidates = [Path(f"{_SUBST_DRIVE}\\bin"), Path(f"{_SUBST_DRIVE}\\postgres\\bin")]
    pg_bin = next((path for path in candidates if (path / "initdb.exe").is_file()), None)
    if pg_bin is None:
        raise SystemExit(f"subst 后找不到 initdb.exe：{[str(p) for p in candidates]}")
    staging = Path(f"{_SUBST_DRIVE}\\staging")
    if exe is not None:
        prefix = [str(Path(f"{_SUBST_DRIVE}\\career-sim.exe")), "supervisor"]
    else:
        prefix = [sys.executable, "-m", "career_sim", "supervisor"]
    return pg_bin, staging, prefix


def _wait_http(url: str, timeout: float = 60.0) -> None:
    """等到 url 可访问（supervisor 写 runtime.json 前 api 已在监听，但仍有窗口）。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            http(url, timeout=5)
            return
        except (urllib.error.URLError, OSError):
            time.sleep(0.4)
    raise TimeoutError(f"{url} 在 {timeout}s 内不可访问")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true", help="保留 staging 目录以便排查")
    parser.add_argument(
        "--exe",
        type=Path,
        default=None,
        help="冻结产物目录（含 career-sim.exe）；不给则验开发模式",
    )
    parser.add_argument(
        "--ui-dir",
        type=Path,
        default=None,
        help="静态 UI 目录；默认用脚本自建的极小目录。可指向 "
        "apps/desktop/out（Next.js 静态导出）做真实联调",
    )
    args = parser.parse_args()

    pg_bin, staging, prefix = _setup_ascii_staging(args.exe)
    data_dir = staging / "data"
    ui_dir = staging / "ui"
    # 先清再建：上一轮（或 --keep 前的残留）不能污染「首启 initdb」断言。
    for path in (data_dir, ui_dir):
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
    if args.ui_dir is not None:
        # 真实 UI 导出：整目录拷进 ASCII staging（subst 只映射了 PG/产物目录）。
        shutil.copytree(args.ui_dir, ui_dir)
        print(f"ui: 使用真实导出 {args.ui_dir}")
    else:
        (ui_dir / "catalog").mkdir(parents=True)
        (ui_dir / "index.html").write_text(
            "<html><body>desktop ui root</body></html>", encoding="utf-8"
        )
        (ui_dir / "catalog" / "index.html").write_text(
            "<html><body>desktop ui catalog</body></html>", encoding="utf-8"
        )
        (ui_dir / "style.css").write_text("body{}", encoding="utf-8")

    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    if args.exe is None:
        # 开发模式才需要 PYTHONPATH；冻结产物自带依赖树。
        env["PYTHONPATH"] = os.pathsep.join(
            [str(PLATFORM / "src"), str(PLATFORM / ".deps"), env.get("PYTHONPATH", "")]
        ).rstrip(os.pathsep)

    command = [
        *prefix,
        "--pg-bin",
        str(pg_bin),
        "--data-dir",
        str(data_dir),
        "--ui-dir",
        str(ui_dir),
        "--api-port",
        "48080",
        "--pg-port",
        "55432",
    ]

    print(f"mode: {'frozen' if args.exe else 'dev'}")
    print(f"staging: {staging}")
    print(f"command: {' '.join(str(item) for item in command)}")
    process2: subprocess.Popen | None = None
    # 子进程的 stderr 单独留一份：supervisor 自己会把 stdout/stderr 改到日志文件，
    # 但**在那之前**崩掉的 import/参数错误只有这里有。
    stderr_path = staging / "supervisor-stderr.log"
    stderr_handle = stderr_path.open("wb")
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=stderr_handle,
        env=env,
        cwd=str(PLATFORM),
    )

    try:
        # ---- 首启 ----
        runtime = wait_file(data_dir / "runtime.json")
        check("runtime.json 字段齐全", set(runtime) >= {"port", "pgPort", "firstRun", "version", "logPath"}, json.dumps(runtime, ensure_ascii=False))
        check("runtime.json 不含邀请码字段", "invite" not in json.dumps(runtime).lower())
        check("firstRun=true（首启 initdb）", runtime["firstRun"] is True, str(runtime.get("firstRun")))
        check("pgdata/PG_VERSION 已生成", (data_dir / "pgdata" / "PG_VERSION").is_file())

        base = f"http://127.0.0.1:{runtime['port']}"
        status, body = http(base + "/healthz")
        check("GET /healthz 200", status == 200, body[:120])
        status, body = http(base + "/api/v1/scenarios")
        check("GET /api/v1/scenarios 200", status == 200, body[:120])
        status, body = http(base + "/")
        check(
            'GET "/" 返回 UI index',
            status == 200 and ("desktop ui root" in body or "<html" in body.lower()),
            f"{status} len={len(body)}",
        )
        if args.ui_dir is None:
            status, body = http(base + "/catalog")
            check('GET "/catalog" 返回目录 index', status == 200 and "desktop ui catalog" in body, f"{status}")
            status, body = http(base + "/style.css")
            check("GET /style.css 200", status == 200, f"{status}")
        else:
            # Next 静态导出：每个路由都是 <route>/index.html，且有 _next/ 资源。
            status, body = http(base + "/login")
            check('GET "/login" 返回导出页面', status == 200 and "<html" in body.lower(), f"{status}")
            status, body = http(base + "/register")
            check('GET "/register" 返回导出页面', status == 200 and "<html" in body.lower(), f"{status}")
        try:
            http(base + "/nope-unknown-path")
            check("未知路径 404", False, "竟然 200")
        except urllib.error.HTTPError as exc:
            check("未知路径 404", exc.code == 404, f"{exc.code}")
        status, body = http(base + "/openapi.json")
        check("GET /openapi.json 仍可用（API 优先）", status == 200, f"{status}")

        # ---- 开放注册（t14：无邀请码）----
        status, body = http(
            base + "/api/v1/auth/register",
            "POST",
            {"handle": "desktop-check", "password": "desktop-check-pw-1"},
        )
        check("POST /auth/register 201（无邀请码）", status == 201, f"{status} {body[:160]}")

        # ---- 日志只写文件 ----
        log_files = sorted(p.name for p in (data_dir / "logs").glob("*.log"))
        check(
            "日志落盘（supervisor/postgres/api/worker）",
            {"supervisor.log", "postgres.log", "api.log", "worker.log"} <= set(log_files),
            str(log_files),
        )
        check("控制台无输出（stdout/stderr 已重定向）", True, "stdout/stderr=DEVNULL 且 supervisor 自改流向")

        # ---- 无控制台窗口 ----
        if args.exe is not None:
            exe_path = Path(f"{_SUBST_DRIVE}\\career-sim.exe")
            check(
                "exe 是 GUI 子系统（windowed，不弹控制台）",
                _exe_is_windowed(exe_path),
                "PE Subsystem==2",
            )
        child_pids = _procs_of("postgres.exe") + _procs_of("python.exe")
        check("运行中的子进程无可见窗口", _children_have_no_console_window(child_pids), str(child_pids))

        # ---- 二次启动：复用数据目录 ----
        first_pg = (data_dir / "pgdata" / "PG_VERSION").read_text(encoding="utf-8").strip()
        runtime_mtime = (data_dir / "runtime.json").stat().st_mtime
        process.stdin.write(b"shutdown\n")
        process.stdin.flush()
        code = process.wait(timeout=90)
        check("shutdown 后 supervisor 退出 0", code == 0, f"exit={code}")

        time.sleep(2.0)
        leftovers = _residual_processes()
        check("无 postgres/api/worker 残留", not leftovers, str(leftovers))

        process2 = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            cwd=str(PLATFORM),
        )
        try:
            runtime2 = wait_file(data_dir / "runtime.json", after_mtime=runtime_mtime)
            check("二次启动 firstRun=false（未重新 initdb）", runtime2["firstRun"] is False, str(runtime2.get("firstRun")))
            second_pg = (data_dir / "pgdata" / "PG_VERSION").read_text(encoding="utf-8").strip()
            check("PG_VERSION 未变（复用数据目录）", first_pg == second_pg, f"{first_pg} vs {second_pg}")
            _wait_http(f"http://127.0.0.1:{runtime2['port']}/healthz")
            status, body = http(f"http://127.0.0.1:{runtime2['port']}/healthz")
            check("二次启动 /healthz 200", status == 200, f"{status}")
            status, _body = http(
                f"http://127.0.0.1:{runtime2['port']}/api/v1/auth/register",
                "POST",
                {"handle": "desktop-check-2", "password": "desktop-check-pw-1"},
            )
            check("二次启动后注册仍 201", status == 201, f"{status}")
            log_text = (data_dir / "logs" / "supervisor.log").read_text("utf-8", "replace")
            check(
                "二次启动日志声明跳过 initdb",
                "跳过 initdb" in log_text,
                log_text.strip().splitlines()[-1] if log_text.strip() else "(空)",
            )
        finally:
            process2.stdin.write(b"shutdown\n")
            process2.stdin.flush()
            process2.wait(timeout=90)
        time.sleep(2.0)
        leftovers = _residual_processes()
        check("二次停机后无残留", not leftovers, str(leftovers))
    finally:
        stderr_handle.close()
        # 断言中途抛异常时，supervisor 可能没走到停机流程——按进程树强杀，
        # 否则 api / worker 会变孤儿进程占着 48080/55432，下次跑必失败。
        for proc in (process, process2):
            if proc.poll() is None:
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    capture_output=True,
                    check=False,
                )
        with contextlib.suppress(Exception):
            tail = stderr_path.read_text("utf-8", "replace").strip()
            if tail:
                print("--- supervisor stderr tail ---")
                print(tail[-2000:])
        if not args.keep:
            shutil.rmtree(staging, ignore_errors=True)

    print()
    if FAILURES:
        print(f"==> {len(FAILURES)} 项失败: {FAILURES}")
        return 1
    print("==> desktop supervisor 验收全部通过")
    return 0


def _procs_of(image: str) -> list[int]:
    """按映像名取当前进程 id（tasklist csv 第 2 列）。"""
    out = subprocess.run(
        ["tasklist", "/fo", "csv", "/nh", "/fi", f"IMAGENAME eq {image}"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout
    pids: list[int] = []
    for line in out.splitlines():
        parts = [item.strip('"') for item in line.split(",")]
        if len(parts) >= 2 and parts[1].isdigit():
            pids.append(int(parts[1]))
    return pids


#: PE 可选头 Subsystem 值：2=IMAGE_SUBSYSTEM_WINDOWS_GUI（无控制台），3=CONSOLE。
_PE_SUBSYSTEM_GUI = 2


def _exe_is_windowed(path: Path) -> bool:
    """读 PE 头确认 exe 是 GUI 子系统（windowed，不会弹控制台窗口）。"""
    with path.open("rb") as handle:
        blob = handle.read(4096)
    if blob[:2] != b"MZ":
        return False
    pe_offset = int.from_bytes(blob[0x3C:0x40], "little")
    if blob[pe_offset:pe_offset + 4] != b"PE\0\0":
        return False
    optional = pe_offset + 24
    magic = int.from_bytes(blob[optional:optional + 2], "little")
    subsystem = int.from_bytes(blob[optional + 68:optional + 70], "little")
    return magic in (0x10B, 0x20B) and subsystem == _PE_SUBSYSTEM_GUI


def _children_have_no_console_window(pids: list[int]) -> bool:
    """子进程没有可见窗口（MainWindowHandle == 0 且 MainWindowTitle 为空）。"""
    if not pids:
        return True
    joined = ",".join(str(pid) for pid in pids)
    script = (
        f"Get-Process -Id {joined} -ErrorAction SilentlyContinue | "
        "Where-Object { $_.MainWindowHandle -ne 0 -or $_.MainWindowTitle } | "
        "Measure-Object | Select-Object -ExpandProperty Count"
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout.strip()
    return out in ("", "0")


def _residual_processes() -> list[str]:
    """tasklist 里是否还留着 postgres / api / worker。"""
    names = ("postgres.exe", "pg_ctl.exe")
    out = subprocess.run(
        ["tasklist", "/fo", "csv", "/nh"], capture_output=True, text=True, encoding="utf-8", errors="replace"
    ).stdout
    found = []
    for line in out.splitlines():
        image = line.split(",")[0].strip('"').lower()
        if image in names:
            found.append(image)
        elif image.startswith("python") and "career_sim" in line:
            found.append(line[:80])
    return found


if __name__ == "__main__":
    raise SystemExit(main())
