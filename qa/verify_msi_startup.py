"""Windows MSI 首启回归。支持 /a 解包或复用 --image，保留日志并清理临时数据。"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path


def window_titles(proc: subprocess.Popen) -> dict[int, str]:
    """只操作本脚本创建的桌面进程所拥有的 Tauri 窗口。"""
    user = ctypes.windll.user32
    titles = {}
    user.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user.GetClassNameW.argtypes = user.GetWindowTextW.argtypes = [
        wintypes.HWND, wintypes.LPWSTR, ctypes.c_int,
    ]

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == proc.pid:
            buf = ctypes.create_unicode_buffer(512)
            user.GetClassNameW(hwnd, buf, len(buf))
            if buf.value == "Tauri Window":
                user.GetWindowTextW(hwnd, buf, len(buf))
                titles[hwnd] = buf.value
        return True

    user.EnumWindows(visit, 0)
    return titles


def post_close(hwnd: int) -> None:
    send = ctypes.windll.user32.PostMessageW
    send.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    if not send(hwnd, 0x0010, 0, 0):  # WM_CLOSE
        raise ctypes.WinError()


def window_text(hwnd: int, pid: int) -> str:
    """读取真实加载窗的 UI Automation 文本。CDP 调试模式会绕过这个窗口。"""
    script = """
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]([long]$env:QA_WINDOW_HANDLE))
if ($root.Current.ProcessId -ne [int]$env:QA_DESKTOP_PID) { throw 'Window owner changed' }
$root.FindAll([System.Windows.Automation.TreeScope]::Descendants,
    [System.Windows.Automation.Condition]::TrueCondition) | ForEach-Object { $_.Current.Name }
"""
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        env={**os.environ, "QA_WINDOW_HANDLE": str(hwnd), "QA_DESKTOP_PID": str(pid)},
        creationflags=subprocess.CREATE_NO_WINDOW, check=True, timeout=15,
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return result.stdout


def expected_scenarios(version: str) -> set[str]:
    # 升级回归在同一份数据目录先运行历史包，再运行本版。
    keys = {f"{role}{n:02}" for role in "icp" for n in range(1, 7)}
    if tuple(map(int, version.split("."))) >= (0, 7, 2):
        keys.update({"i07", "i08", "i09", "c07"})
    return keys


def startup_timing(log: Path, runtime: dict) -> dict[str, int] | None:
    """只等待当前实例的首屏。服务端子步骤已包含在 service_ready 内，不与总耗时相加。"""
    if tuple(map(int, runtime["version"].split("."))) < (0, 6, 9):
        return None
    instance = runtime["instanceId"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        events = {}
        if log.is_file():
            for line in log.read_text(encoding="utf-8").splitlines(keepends=True):
                if not line.endswith("\n"):  # 正在追加，下一轮重读。
                    break
                row = json.loads(line)
                if row.get("instanceId") == instance:
                    phase = row["phase"]
                    assert phase not in events, f"本次实例重复记录 {phase}"
                    events[phase] = row
        if "first_interactive" in events:
            break
        time.sleep(0.2)
    else:
        raise AssertionError(f"未记录本次实例 {instance} 的 first_interactive，请查阅 {log}")

    durations = {}
    for phase in (
        "desktop_prepare", "initdb", "postgres_start", "database", "migrations",
        "seed", "api_ready", "service_ready", "first_interactive",
    ):
        assert phase in events, f"本次启动缺少计时 {phase}"
        event = events[phase]
        status = "skipped" if phase == "initdb" and not runtime["firstRun"] else "ok"
        assert event["status"] == status, f"{phase} 未按预期完成"
        ms = event["durationMs"]
        assert type(ms) is int and ms >= 0, f"{phase} 耗时无效"
        durations[phase] = ms
    # 桌面三条记录来自同一单调钟。每次换算为整毫秒最多损失不到 1 ms。
    previous = 0
    for phase in ("desktop_prepare", "service_ready", "first_interactive"):
        elapsed = events[phase]["elapsedMs"]
        assert type(elapsed) is int and 0 <= elapsed - previous - durations[phase] <= 1, (
            f"{phase} 累计计时与分段耗时不符"
        )
        previous = elapsed
    durations["elapsedMs"] = previous
    return durations


class Desktop:
    def __init__(self, exe: Path, work: Path) -> None:
        self.exe = exe
        self.work = work
        local = work / "Local"
        local.mkdir(parents=True)
        self.data = local / "com.career-sim.desktop"
        self.runtime = self.data / "runtime.json"
        self.children: list[subprocess.Popen] = []
        self.timings: dict[str, tuple[bool, dict[str, int]]] = {}
        self.env = {
            k: v for k, v in os.environ.items()
            if not k.upper().startswith(("PLATFORM_", "CAREER_SIM_", "WEBVIEW2_"))
        }
        self.env.update(
            LOCALAPPDATA=str(local), APPDATA=str(work / "Roaming"),
            PUBLIC=str(work / "Public"), WEBVIEW2_USER_DATA_FOLDER=str(work / "WebView"),
        )

    def launch(self) -> subprocess.Popen:
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        proc = subprocess.Popen(
            [str(self.exe)], cwd=self.exe.parent, env=self.env,
            startupinfo=startup, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.children.append(proc)
        return proc

    def duplicate(self) -> None:
        other = self.launch()
        assert other.wait(45) == 0
        assert self.children[0].poll() is None
        print(self.work.name, "重复启动已退出，原实例仍在运行")

    def wait(self, *, initializing: bool = False) -> None:
        log = self.data / "logs/supervisor.log"
        deadline = time.monotonic() + 310
        while time.monotonic() < deadline and self.children[0].poll() is None:
            if initializing:
                if log.is_file() and "首启：initdb" in log.read_text(encoding="utf-8"):
                    return
            elif self.runtime.is_file():
                # 避免在加载窗和主窗交接的瞬间同时关闭两扇窗。
                titles = list(window_titles(self.children[0]).values())
                if len(titles) == 1 and "职业情境" in titles[0]:
                    return
            time.sleep(0.2)
        raise AssertionError(f"未完成启动，请查阅 {log}")

    def check(self, version: str, *, first: bool) -> dict:
        self.wait()
        runtime = json.loads(self.runtime.read_text(encoding="utf-8"))
        assert Path(runtime["resolvedDataDir"]).samefile(self.data)
        assert runtime["version"] == version and runtime["firstRun"] == first
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = f"http://127.0.0.1:{runtime['port']}"
        with opener.open(base + "/readyz", timeout=10) as resp:
            assert resp.status == 200 and resp.headers["X-Career-Instance"] == runtime["instanceId"]
        with opener.open(base + "/api/v1/scenarios?limit=50", timeout=10) as resp:
            assert resp.status == 200
            catalog = json.load(resp)
        expected = expected_scenarios(version)
        assert catalog.get("nextCursor") is None and len(catalog["items"]) == len(expected)
        assert {item["scenarioStableKey"] for item in catalog["items"]} == expected
        label = "首启" if first else "重开"
        print(self.work.name, version, label, base, runtime["pgPort"], f"{len(expected)} 题就绪")
        timing = startup_timing(self.data / "logs/startup-timing.jsonl", runtime)
        if timing is not None:
            instance = runtime["instanceId"]
            if instance not in self.timings:
                print(self.work.name, version, label, "启动分段（毫秒）", json.dumps(timing), flush=True)
                self.timings[instance] = (first, timing)
            else:
                assert self.timings[instance] == (first, timing), "重复启动改变了原实例的计时"
        return runtime

    def verify_missing_version(self) -> None:
        """仅在已正常关闭的测试库中暂存版本文件，检查报错和原库保护。"""
        pg = self.data / "pgdata"
        marker = pg / "PG_VERSION"
        saved = self.work / "PG_VERSION.saved"
        control = pg / "global/pg_control"
        error = self.data / "logs/startup-error.txt"
        assert not self.children and not self.runtime.exists() and not (pg / "postmaster.pid").exists()
        assert marker.resolve(strict=True).is_relative_to(self.work.resolve(strict=True))
        original = control.read_bytes()
        marker.rename(saved)
        self.env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = "--force-renderer-accessibility"
        try:
            proc = self.launch()
            deadline = time.monotonic() + 60
            text = ""
            while time.monotonic() < deadline and proc.poll() is None:
                titles = window_titles(proc)
                if error.is_file() and "本地服务启动失败" in titles.values():
                    instance, detail = error.read_text(encoding="utf-8").splitlines()
                    assert instance.startswith(f"{proc.pid}-"), "错误必须来自本次启动"
                    assert "检查数据库目录失败" in detail and "缺少 PG_VERSION" in detail, detail
                    hwnd = next(key for key, title in titles.items() if title == "本地服务启动失败")
                    text = window_text(hwnd, proc.pid)
                    if detail in text:
                        break
                time.sleep(0.2)
            else:
                raise AssertionError(f"加载窗未显示本次数据库错误。窗口文本 {text!r}")
            assert not self.runtime.exists() and not (pg / "postmaster.pid").exists()
            assert not marker.exists() and control.read_bytes() == original
            print(self.work.name, "错误窗已显示", detail, flush=True)
        finally:
            self.env.pop("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS", None)
            self.stop()
            assert not marker.exists() and control.read_bytes() == original
            saved.rename(marker)

    def stop(self, *, double: bool = False) -> None:
        for proc in self.children:
            if proc.poll() is None:
                titles = window_titles(proc)
                if double:
                    assert len(titles) == 1, f"预期一个主窗，实际 {titles}"
                for hwnd in titles:
                    post_close(hwnd)
                    if double:
                        post_close(hwnd)
        for proc in self.children:
            assert proc.wait(60) == 0
        if double:
            assert not self.runtime.exists(), "连续关窗时桌面早于服务退出"
            assert not (self.data / "pgdata/postmaster.pid").exists(), "连续关窗时数据库仍在运行"
        self.children.clear()
        # 管道 EOF 也会触发后台停机。桌面进程退出时 PostgreSQL 可能仍在做最后的检查点。
        pid = self.data / "pgdata/postmaster.pid"
        deadline = time.monotonic() + 30
        while (pid.exists() or self.runtime.exists()) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not pid.exists()
        assert not self.runtime.exists()


_CACHE_PATHS = {
    Path("LocalLow/ChatterflyPY/LOG/APP"): ("ChatterflyPY", re.compile(r"FyTool_[0-9]+\.log")),
    Path("Roaming/Tencent/beacon"): (
        "Tencent/beacon", re.compile(r"bc_[A-Za-z0-9]+_[0-9]+\.db(?:-(?:wal|shm|journal))?"),
    ),
}


def _cache_kind(path: Path, appdata: tuple[str, ...]) -> str | None:
    """只识别测试配置内已知的第三方路径和文件名，不凭扩展名放行。"""
    if re.search("postgres|sqlite|career", path.name, re.I):
        return None
    for base in appdata:
        for suffix, (label, pattern) in _CACHE_PATHS.items():
            if path.parent == Path(base) / suffix and pattern.fullmatch(path.name):
                return label
    return None


def check_cleanup(root: Path, *, appdata: tuple[str, ...]) -> bool:
    """只读核对本次工作目录。目录消失才算清理完成，未知残留一律失败。"""
    allowed_dirs = {Path(".")}
    for base in appdata:
        for suffix in _CACHE_PATHS:
            leaf = Path(base) / suffix
            allowed_dirs.update((leaf, *leaf.parents))
    counts = {"ChatterflyPY": 0, "Tencent/beacon": 0}
    pending = [root]
    while pending:
        item = pending.pop()
        try:
            info = item.lstat()
        except FileNotFoundError:
            if item == root:
                return True
            continue
        assert not stat.S_ISLNK(info.st_mode) and not (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ), "清理后存在链接或重解析点"
        assert item.resolve(strict=True) == item, "残留路径指向了其他位置"
        relative = item.relative_to(root)
        if stat.S_ISDIR(info.st_mode):
            assert relative in allowed_dirs, "清理后仍有未知目录"
            pending.extend(item.iterdir())
        else:
            assert stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "清理后存在特殊文件或硬链接"
            kind = _cache_kind(relative, appdata)
            assert kind, "清理后仍有未知文件"
            counts[kind] += 1
    print("警告：临时目录清理未完成。残留仅匹配已知第三方路径及其父目录。",
          f"ChatterflyPY={counts['ChatterflyPY']}，Tencent/beacon={counts['Tencent/beacon']}。",
          "仅核对文件属性和路径，未读取文件内容。", flush=True)
    return False


def cleanup_work(scratch: tempfile.TemporaryDirectory, *, appdata: tuple[str, ...] = (),
                 finish_partial: bool = False) -> bool:
    # WebView2 退出时可能短暂持有自己的缓存锁。只重试本次新建的临时目录。
    root = Path(scratch.name).absolute() if appdata else None
    for attempt in range(21):
        try:
            scratch.cleanup()
            break
        except OSError as exc:
            code = getattr(exc, "winerror", None)
            if code not in {5, 32, 145}:
                raise
            if attempt < 20:
                time.sleep(0.25)
                continue
            if root is None or not isinstance(exc, PermissionError) or code != 32 or not exc.filename:
                raise
            locked = Path(exc.filename).resolve()
            if not locked.is_relative_to(root) or not _cache_kind(locked.relative_to(root), appdata):
                raise
            if finish_partial:
                # 升级脚本原有的一次收尾，只处理本次创建的临时目录。
                assert root.parent == Path(tempfile.gettempdir()).resolve() and root.name.startswith("career-upgrade-")
                assert root.resolve(strict=True) == root
                shutil.rmtree(root, ignore_errors=True)
    return root is None or check_cleanup(root, appdata=appdata)


def check_payload(exe: Path) -> None:
    """拒绝不完整的镜像，避免桌面壳回退到开发机上的源码树。"""
    for relative in ("career-sim/career-sim.exe", "career-sim/ui/index.html"):
        path = exe.parent / relative
        assert path.is_file(), f"安装包缺少 {path}"
    content = exe.parent / "career-sim/content"
    catalog = content / "catalog.json"
    assert catalog.is_file(), f"安装包缺少 {catalog}"
    packs = json.loads(catalog.read_text(encoding="utf-8"))["packs"]
    assert len(packs) in (18, 22) and len({p["stableKey"] for p in packs}) == len(packs)
    for pack in packs:
        path = content / pack["path"]
        assert path.is_file(), f"安装包缺少 {path}"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        assert manifest["stableKey"] == pack["stableKey"]
        assert pack["status"] == manifest["releaseStatus"] == "published"
        parts = manifest["parts"]
        assert set(parts) == {"role", "scenario", "rubric", "prompt", "scorerPolicy"}
        assert len(set(parts.values())) == len(parts)
        for filename in parts.values():
            part = path.parent / filename
            assert part.is_file() and part.stat().st_size, f"安装包缺少或清空了 {part}"


def run(exe: Path, work: Path, version: str) -> None:
    check_payload(exe)
    a, b = (Desktop(exe, work / name) for name in ("one", "two"))
    try:
        a.launch()
        b.launch()
        a.wait(initializing=True)
        a.duplicate()
        initial = a.check(version, first=True)
        other = b.check(version, first=True)
        for key in ("instanceId", "pgPort", "port"):
            assert initial[key] != other[key], key
        a.duplicate()
        assert a.check(version, first=True) == initial
        b.stop(double=True)
        assert a.check(version, first=True) == initial
        b.verify_missing_version()
        b.launch()
        assert b.check(version, first=False)["instanceId"] != other["instanceId"]
        b.stop()
        a.stop()
        a.launch()
        assert a.check(version, first=False)["instanceId"] != initial["instanceId"]
        if a.timings or b.timings:
            for desktop in (a, b):
                assert [first for first, _ in desktop.timings.values()] == [True, False]
            for first, label in ((True, "首启"), (False, "重开")):
                totals = [
                    timing["elapsedMs"] for desktop in (a, b)
                    for is_first, timing in desktop.timings.values() if is_first == first
                ]
                print(f"{label}至首屏可操作（毫秒，按 one、two 排列）", totals, flush=True)
    finally:
        try:
            a.stop()
        finally:
            b.stop()


def main(argv: list[str] | None = None, *, logs: Path | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("msi", nargs="?", type=Path)
    source.add_argument("--image", type=Path, help="已通过 msiexec /a 解出的测试目录，原目录不会删除")
    parser.add_argument("--version", required=True)
    args = parser.parse_args(argv)
    if os.name != "nt" or not __debug__:
        parser.error("请使用 Windows Python，不要使用 -O")
    if args.msi and (args.msi.suffix.lower() != ".msi" or not args.msi.is_file()):
        parser.error("需要指定 MSI 文件")
    if args.image and not args.image.is_dir():
        parser.error("--image 需要已解包的目录")
    if logs is None:
        logs = Path(tempfile.mkdtemp(prefix="career-msi-"))
    else:
        logs.mkdir(parents=True)
    print("测试日志", logs, flush=True)
    if not str(logs.resolve()).isascii():
        parser.error("请将 TEMP 指向可写的 ASCII 目录，避免两个用户共用回退路径")
    scratch = tempfile.TemporaryDirectory(prefix="work-", dir=logs)
    try:
        work = Path(scratch.name)
        if args.image:
            image = args.image.resolve(strict=True)
        else:
            image = work / "image"
            image.mkdir()
            command = subprocess.list2cmdline([
                "msiexec.exe", "/a", str(args.msi.resolve(strict=True)), "/qn",
                "/L*v", str(logs / "extract.log"), "REBOOT=ReallySuppress",
            ])
            # msiexec expects TARGETDIR="path with spaces", not "TARGETDIR=path with spaces".
            subprocess.run(
                command + f' TARGETDIR="{image}"', shell=False, timeout=180,
                creationflags=subprocess.CREATE_NO_WINDOW, check=True,
            )
        apps = list(image.rglob("career-sim-desktop.exe"))
        if len(apps) != 1 or not apps[0].is_file():
            parser.error(f"镜像中必须且只能有一个 career-sim-desktop.exe，找到 {len(apps)} 个")
        try:
            run(apps[0], work, args.version)
        finally:
            for name in ("one", "two"):
                source_logs = work / name / "Local/com.career-sim.desktop/logs"
                if source_logs.is_dir():
                    shutil.copytree(source_logs, logs / name / "logs")
    finally:
        cleanup_work(scratch, appdata=("one", "two"))
    print("MSI 首启、双开、目录隔离、连续关窗、错误提示和恢复重开验证通过")


if __name__ == "__main__":
    main()
