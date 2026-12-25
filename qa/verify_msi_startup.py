"""Windows MSI 首启回归。使用 /a 解包，不安装产品，保留独立测试目录和日志。"""

from __future__ import annotations

import argparse
import ctypes
import json
import os
import subprocess
import tempfile
import time
import urllib.request
from ctypes import wintypes
from pathlib import Path


def windows(proc: subprocess.Popen, *, close: bool = False) -> list[str]:
    """只操作本脚本创建的桌面进程所拥有的 Tauri 窗口。"""
    user = ctypes.windll.user32
    titles = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        owner = wintypes.DWORD()
        user.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == proc.pid:
            buf = ctypes.create_unicode_buffer(512)
            user.GetClassNameW(hwnd, buf, len(buf))
            if buf.value == "Tauri Window":
                user.GetWindowTextW(hwnd, buf, len(buf))
                titles.append(buf.value)
                if close:
                    user.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        return True

    user.EnumWindows(visit, 0)
    return titles


class Desktop:
    def __init__(self, exe: Path, work: Path) -> None:
        self.exe = exe
        self.work = work
        local = work / "Local"
        local.mkdir(parents=True)
        self.data = local / "com.career-sim.desktop"
        self.runtime = self.data / "runtime.json"
        self.children: list[subprocess.Popen] = []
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
        deadline = time.monotonic() + 160
        while time.monotonic() < deadline and self.children[0].poll() is None:
            if initializing:
                if log.is_file() and "首启：initdb" in log.read_text(encoding="utf-8"):
                    return
            elif self.runtime.is_file():
                # 避免在加载窗和主窗交接的瞬间同时关闭两扇窗。
                titles = windows(self.children[0])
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
            assert resp.status == 200 and len(json.load(resp)["items"]) == 18
        print(self.work.name, version, "首启" if first else "重开", base, runtime["pgPort"], "18 题就绪")
        return runtime

    def stop(self) -> None:
        for proc in self.children:
            if proc.poll() is None:
                windows(proc, close=True)
        for proc in self.children:
            assert proc.wait(60) == 0
        self.children.clear()
        # 管道 EOF 也会触发后台停机。桌面进程退出时 PostgreSQL 可能仍在做最后的检查点。
        pid = self.data / "pgdata/postmaster.pid"
        deadline = time.monotonic() + 30
        while (pid.exists() or self.runtime.exists()) and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not pid.exists()
        assert not self.runtime.exists()


def run(exe: Path, work: Path, version: str) -> None:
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
        b.stop()
        assert a.check(version, first=True) == initial
        a.stop()
        a.launch()
        assert a.check(version, first=False)["instanceId"] != initial["instanceId"]
    finally:
        try:
            a.stop()
        finally:
            b.stop()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("msi", type=Path)
    parser.add_argument("--version", required=True)
    args = parser.parse_args()
    if os.name != "nt" or not __debug__:
        parser.error("请使用 Windows Python，不要使用 -O")
    package = args.msi.resolve(strict=True)
    if package.suffix.lower() != ".msi" or not package.is_file():
        parser.error("需要指定 MSI 文件")
    work = Path(tempfile.mkdtemp(prefix="career-msi-"))
    print("测试目录", work, flush=True)
    if not str(work).isascii():
        parser.error("请将 TEMP 指向可写的 ASCII 目录，避免两个用户共用回退路径")
    image = work / "image"
    image.mkdir()
    subprocess.run(
        ["msiexec.exe", "/a", str(package), "/qn", f"TARGETDIR={image}",
         "/L*v", str(work / "extract.log")],
        creationflags=subprocess.CREATE_NO_WINDOW, check=True,
    )
    (app,) = image.rglob("career-sim-desktop.exe")
    run(app, work, args.version)
    print("MSI 首启、双开、目录隔离和重开验证通过")
