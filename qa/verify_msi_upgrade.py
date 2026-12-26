"""两个 Windows MSI 的隔离升级回归。只做 /a 管理解包，不安装、不卸载。"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time

from verify_msi_startup import Desktop, check_payload, cleanup_work, window_titles

sys.path.insert(0, str(Path(__file__).resolve().parent / "e2e_suite"))
from fixtures.ports import is_port_open  # noqa: E402
from tier4_real_world import (  # noqa: E402
    ApiClient,
    C01_EIGHT_TURN_ANSWERS,
    complete_scenario_turns,
    create_session,
    get_release_id,
    get_session,
    grant_consents,
    register_account,
    run_text_turn,
    submit_and_wait_report,
)

sys.path.pop(0)


def package_version(msi: Path, expected: str | None = None) -> str:
    match = re.fullmatch(r"CareerSim-(\d+\.\d+\.\d+)-windows-x64-zh-CN\.msi", msi.name)
    if not msi.is_file() or msi.suffix.lower() != ".msi":
        raise ValueError("需提供 CareerSim Windows MSI 文件")
    if expected is not None and (not re.fullmatch(r"\d+\.\d+\.\d+", expected) or (match and match[1] != expected)):
        raise ValueError("指定版本格式错误或与安装包文件名不符")
    if not match and not expected:
        raise ValueError("原始构建文件需显式给出版本")
    sums = msi.parent / "SHA256SUMS.txt"
    if sums.is_file():
        with msi.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if f"{digest}  {msi.name}" not in sums.read_text(encoding="utf-8-sig").splitlines():
            raise ValueError(f"{msi.name} 摘要与同目录的发布清单不符")
    return expected or match[1]


def extract(msi: Path, dest: Path) -> Path:
    dest.mkdir()
    command = subprocess.list2cmdline([
        str(Path(os.environ["SystemRoot"]) / "System32/msiexec.exe"),
        "/a", str(msi.resolve(strict=True)), "/qn", "REBOOT=ReallySuppress",
    ])
    subprocess.run(
        command + f' TARGETDIR="{dest}"', shell=False, timeout=180,
        creationflags=subprocess.CREATE_NO_WINDOW, check=True,
    )
    apps = list(dest.rglob("career-sim-desktop.exe"))
    assert len(apps) == 1 and apps[0].is_file(), "镜像中的桌面程序不唯一或不存在"
    check_payload(apps[0])
    return apps[0]


class UpgradeDesktop(Desktop):
    def wait(self, *, initializing=False):
        # 失败窗会等用户确认。只在属于本进程的窗口里检测，交给 finally 正常关窗。
        proc = self.children[0]
        deadline = time.monotonic() + 310
        while time.monotonic() < deadline and proc.poll() is None:
            titles = list(window_titles(proc).values())
            if "本地服务启动失败" in titles:
                failure = self.data / "logs/startup-error.txt"
                lines = failure.read_text(encoding="utf-8").splitlines() if failure.is_file() else []
                if len(lines) >= 2 and lines[0].startswith(f"{proc.pid}-") and "ASCII" in lines[1]:
                    alias = self.data / "pgsql"
                    kind = "普通目录" if alias.is_dir() and alias.resolve() == alias else "链接或不存在"
                    raise AssertionError(f"本地服务启动失败，PostgreSQL 非 ASCII 路径。pgsql 为{kind}")
                raise AssertionError("本地服务启动失败，出现了本次进程的错误窗口")
            if self.runtime.is_file() and len(titles) == 1 and "职业情境" in titles[0]:
                return
            time.sleep(0.2)
        raise AssertionError("桌面程序在就绪前退出或超时")


def isolated_desktop(exe: Path, work: Path) -> Desktop:
    desktop = UpgradeDesktop(exe, work)
    for directory in ("Profile", "Roaming", "Public", "Temp"):
        (work / directory).mkdir()
    keep = {
        "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "USERNAME", "USERDOMAIN", "COMPUTERNAME",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PATH", "PATHEXT", "PROGRAMFILES",
        "PROGRAMFILES(X86)", "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
        "LOCALAPPDATA", "APPDATA", "PUBLIC", "WEBVIEW2_USER_DATA_FOLDER",
    }
    desktop.env = {k: v for k, v in desktop.env.items() if k.upper() in keep}
    desktop.env.update(
        USERPROFILE=str(work / "Profile"), HOME=str(work / "Profile"),
        TEMP=str(work / "Temp"), TMP=str(work / "Temp"),
        CAREER_SIM_DATA_DIR=str(desktop.data), PLATFORM_PROVIDER_MODE="mock",
        PLATFORM_PROVIDER_ASR="mock", PLATFORM_PROVIDER_TTS="mock", PLATFORM_ASR_AUTO_DOWNLOAD="false",
    )
    return desktop


def verify_pg_binary(desktop, runtime):
    """确认新实例实际运行的是当前镜像的 postgres，不允许旧链接绕回旧程序。"""
    log = (desktop.data / "logs/supervisor.log").read_text(encoding="utf-8")
    _, marker, current = log.partition(f"instance={runtime['instanceId']} ")
    assert marker, "没有本次启动记录"
    _, marker, command = current.rpartition("exec postgres: ")
    assert marker, "未发现本次 PostgreSQL 启动命令"
    binary = Path(command.splitlines()[0].partition(" -D ")[0])
    expected = desktop.exe.parent / "career-sim/postgres/bin/postgres.exe"
    assert str(binary).isascii() and binary.is_file() and binary.samefile(expected), "PostgreSQL 别名未指向当前镜像"
    if not runtime["firstRun"]:
        assert "首启：initdb" not in current and "exec initdb:" not in current, "升级时重新初始化了数据库"
    print("本次 PostgreSQL 路径已核对，指向当前镜像", flush=True)


@contextmanager
def running(desktop: Desktop, version: str, *, first: bool):
    runtime = None
    try:
        desktop.launch()
        runtime = desktop.check(version, first=first)
        assert desktop.data.resolve().is_relative_to(desktop.work.resolve())
        verify_pg_binary(desktop, runtime)
        yield ApiClient(f"http://127.0.0.1:{runtime['port']}")
    finally:
        desktop.stop()
        if runtime:
            deadline = time.monotonic() + 10
            while any(is_port_open("127.0.0.1", runtime[key]) for key in ("port", "pgPort")):
                assert time.monotonic() < deadline, "本次启动的端口未释放"
                time.sleep(0.2)
            print(version, "已正常关闭，运行标记和本次端口均已释放", flush=True)


def cluster_identity(data: Path):
    """仅在测试应用正常关闭后读取临时库的 PG_VERSION 与控制文件开头的集群标识。"""
    pg = data / "pgdata"
    assert not (pg / "postmaster.pid").exists() and not (data / "runtime.json").exists()
    version = pg / "PG_VERSION"
    with (pg / "global/pg_control").open("rb") as stream:
        identifier = stream.read(8)
    assert len(identifier) == 8 and any(identifier)
    return version.read_bytes(), version.stat().st_ino, identifier


def read(client, path):
    status, _, data = client.request("GET", "/api/v1/" + path)
    assert status == 200 and isinstance(data, dict), f"GET {path} 返回 {status}"
    return data


def transcript(session):
    return [
        (turn["ordinal"], turn["turnId"], turn["studentAnswer"]["text"], (turn.get("roleReply") or {}).get("text"))
        for turn in session["recentTurns"]
    ]


def fingerprint(session, report):
    assert report["sessionId"] == session["sessionId"] and report["reportId"]
    assert report["state"] == session["state"] == "REPORT_READY" and report["quality"] == "complete"
    assert report["generatedBy"]["providerProfileId"].startswith("mock")
    assert report["generatedBy"].get("judgeProvider", "mock") == "mock"
    assert isinstance(report["overallScore"], (float, int)) and 0 <= report["overallScore"] <= 100
    turns = transcript(session)
    assert len(turns) == 8 and all(turn[2] for turn in turns)
    assert len(report["dimensions"]) == 6 and report["criteria"]
    # 仅单独核对历史 AI 扮演者标注。其余报告字段、证据、评分和原文全部入摘要。
    generated = {k: v for k, v in report["generatedBy"].items() if k not in ("actorProvider", "actorModelId")}
    records = {"report": {**report, "generatedBy": generated}, "text": turns}
    return hashlib.sha256(json.dumps(records, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def expected_upgrade_report(report, old_version, new_version):
    """C01 固定模拟回答在 0.5.3 首次按并列维度生成摘要。其他字段仍逐一入指纹。"""
    old = tuple(map(int, old_version.split(".")))
    new = tuple(map(int, new_version.split(".")))
    if not old < (0, 5, 3) <= new:
        return report
    assert report["scenarioStableKey"] == "c01" and report["overallScore"] == 75
    assert len(report["dimensions"]) == 6 and all(d["score"] == 75 for d in report["dimensions"])
    assert len(report["criteria"]) == 11 and all(
        c["status"] == "observed" and c["level"] == 4 for c in report["criteria"]
    )
    assert report["summary"] == "本次「向客户解释项目延期」练习中，「表达结构」表现最好。已观察 11/11 项绑定指标，任务综合分 75.0。"
    return {**report, "summary": (
        "本次「向客户解释项目延期」练习中，已计分的 6 个维度均为 75.0 分。"
        "已观察 11/11 项绑定指标，任务综合分 75.0。"
    )}


def compare_actor(old, new, session):
    def pair(report):
        source = report["generatedBy"]
        return source.get("actorProvider"), source.get("actorModelId")

    before, after = pair(old), pair(new)
    for provider, model in (before, after):
        assert provider in (None, "unknown", "mixed", "mock"), "模拟账号的报告标记成了真实扮演者"
        assert model in (None, "", "mock", "unknown", "mixed") or model.startswith("mock-"), "扮演模型标识异常"
    turns = session["recentTurns"]
    sources = {turn.get("actorSource") or "unknown" for turn in turns if turn.get("roleReply")}
    assert sources <= {"mock", "unknown", "script_fallback"}, "历史轮次不应标记成真实模型"
    if before == after:
        print("actorProvider 和 actorModelId 保持不变", *after, flush=True)
        return
    if not sources or "unknown" in sources or not all(turn.get("roleReply") for turn in turns):
        expected = "unknown"
    else:
        expected = next(iter(sources)) if len(sources) == 1 else "mixed"
    if after[0] == "unknown":
        assert expected == "unknown" and after[1] == "unknown", "历史来源缺失时才可归为 unknown"
    elif after[0] == "mock":
        assert expected == "mock" and after[1] == "mock", "模拟来源修订缺少逐轮依据"
    else:
        assert expected == "mixed" and after == ("mixed", "mixed"), "混合来源修订缺少逐轮依据"
    print("actorProvider", before[0], "→", after[0], "actorModelId", before[1], "→", after[1], flush=True)


def image_paths(root, old_exe, new_exe):
    """移动前再次核对本次临时目录、两个解包镜像及目标唯一性。"""
    assert root.parent == Path(tempfile.gettempdir()).resolve() and root.name.startswith("career-upgrade-")
    old, new, saved = (root / name for name in ("old", "new", "retired"))
    assert not os.path.lexists(saved), "退役位置已被占用"
    for directory, exe in ((old, old_exe), (new, new_exe)):
        assert directory.resolve(strict=True) == directory and exe.is_relative_to(directory)
        assert exe.resolve(strict=True) == exe and exe.is_file()
        assert list(directory.rglob("career-sim-desktop.exe")) == [exe], "镜像内必须只有一个桌面程序"
    return old, new, saved


def swap_images(root, old_exe, new_exe):
    """只切换本次管理解包的两个新目录，保留旧镜像至本次测试结束。"""
    old, new, saved = image_paths(root, old_exe, new_exe)
    assert old_exe.relative_to(old) == new_exe.relative_to(new), "安装包相对路径不同，无法执行同路径升级"
    old.rename(saved)
    new.rename(old)
    check_payload(old_exe)
    return old_exe


def verify_retired(alias, identity):
    assert not alias.exists() and os.path.lexists(alias), "预期旧目录已移走，旧别名仍是断链"
    assert (alias.lstat().st_ino, os.readlink(alias)) == identity, "原有断链被修改"


def retire_image(root, old_exe, new_exe):
    """只重命名本次生成的 old，不创建、修补或移除别名。"""
    old, _, saved = image_paths(root, old_exe, new_exe)
    data = root / "profile/Local/com.career-sim.desktop"
    assert data.resolve(strict=True) == data
    assert not (data / "runtime.json").exists() and not (data / "pgdata/postmaster.pid").exists()
    alias = data / "pgsql"
    target = old_exe.parent / "career-sim/postgres"
    assert target.resolve(strict=True) == target and target.is_dir()
    assert alias.resolve(strict=True) == target, "当前机器未以 pgsql 作为旧版的 PostgreSQL 别名"
    info = alias.lstat()
    assert info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT, "旧版未使用 NTFS 目录联接"
    identity = info.st_ino, os.readlink(alias)
    old.rename(saved)
    verify_retired(alias, identity)
    print("旧镜像已在隔离目录内移走，原 pgsql 目录联接已断开，原库未移动", flush=True)
    return alias, identity


def run(old_exe, new_exe, work, old_version, new_version, *, same_path=False, retired_path=False):
    assert not (same_path and retired_path)
    desktop = isolated_desktop(old_exe, work)
    assert not desktop.data.exists()
    with running(desktop, old_version, first=True) as client:
        handle, password = register_account(client, prefix="upgrade", password="Qa!" + secrets.token_hex(12))
        grant_consents(client, "training_notice", "text_egress")
        principal = read(client, "me")["id"]
        release = get_release_id(client, "c01")
        task = create_session(client, "c01", release)
        sid = task["sessionId"]
        revision = complete_scenario_turns(client, sid, initial_revision=task["revision"])
        report = submit_and_wait_report(client, sid, revision=revision)
        previous = get_session(client, sid)
        assert tuple(t[2] for t in transcript(previous)) == C01_EIGHT_TURN_ANSWERS
        before = fingerprint(previous, report)
        pending = create_session(client, "c01", release)
        opened = pending["sessionId"]
        assert opened != sid
        complete_scenario_turns(client, opened, initial_revision=pending["revision"], max_turns=1)
        original = transcript(get_session(client, opened))
        assert len(original) == 1 and original[0][2] == C01_EIGHT_TURN_ANSWERS[0]
        print(old_version, "已创建临时账号、八轮模拟报告及一轮未提交练习", "综合分", report["overallScore"],
              "报告指纹", before[:16], flush=True)
    identity = cluster_identity(desktop.data)
    retired = retire_image(work.parent, old_exe, new_exe) if retired_path else None
    desktop.exe = swap_images(work.parent, old_exe, new_exe) if same_path else new_exe
    with running(desktop, new_version, first=False) as client:
        assert not client.cookies and client.login(handle, password)[0] == 200, "升级后重新登录失败"
        assert read(client, "me")["id"] == principal, "登录主体发生变化"
        history = {row["sessionId"]: row for row in read(client, "sessions")["items"]}
        assert history.keys() == {sid, opened}
        assert history[sid]["hasReport"] and history[sid]["overallScore"] == report["overallScore"]
        assert history[opened]["state"] == "OPEN"
        upgraded = read(client, f"sessions/{sid}/report")
        restored = get_session(client, sid)
        compare_actor(report, upgraded, restored)
        after = fingerprint(restored, upgraded)
        expected = expected_upgrade_report(report, old_version, new_version)
        assert fingerprint(previous, expected) == after, "历史报告、学生原文、角色回复、评分或证据引文发生意外变化"
        if expected is not report:
            print("已核对六维同分摘要的新旧全文，除摘要外报告指纹字段均未变化", flush=True)
        current = get_session(client, opened)
        assert transcript(current) == original and "create_turn" in current["allowedActions"]
        detail, _ = run_text_turn(client, opened, C01_EIGHT_TURN_ANSWERS[1], revision=current["revision"])
        resumed = transcript(get_session(client, opened))
        assert detail["state"] == "COMPLETE" and len(resumed) == 2 and resumed[:1] == original
        assert resumed[1][2] == C01_EIGHT_TURN_ANSWERS[1]
        print(new_version, "重新登录和历史核对通过，续答至第 2 轮", "综合分", upgraded["overallScore"],
              "报告指纹", after[:16], flush=True)
    assert identity == cluster_identity(desktop.data), "测试数据库集群被重建"
    if retired:
        verify_retired(*retired)
        print("复核旧目录联接仍为原断链，程序使用新版镜像的 PostgreSQL", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("old", type=Path, help="旧版 MSI")
    parser.add_argument("new", type=Path, help="新版 MSI")
    parser.add_argument("--old-version", help="原始构建文件的旧版版本号")
    parser.add_argument("--new-version", help="原始构建文件的新版版本号")
    layout = parser.add_mutually_exclusive_group()
    layout.add_argument("--same-path", action="store_true", help="在同一临时路径切换版本，默认迁移路径")
    layout.add_argument("--retired-path", action="store_true", help="在隔离目录内移走旧镜像，保留原 pgsql 断链")
    args = parser.parse_args()
    if os.name != "nt" or not __debug__:
        parser.error("请使用 Windows Python 3.11+，不要使用 -O")
    old, new = package_version(args.old, args.old_version), package_version(args.new, args.new_version)
    if tuple(map(int, new.split("."))) <= tuple(map(int, old.split("."))):
        parser.error("第二个 MSI 必须高于第一个版本")
    scratch = tempfile.TemporaryDirectory(prefix="career-upgrade-")
    try:
        root = Path(scratch.name).resolve()
        if not str(root).isascii():
            parser.error("需可写的 ASCII 临时目录")
        mode = "同路径" if args.same_path else "原路径退役" if args.retired_path else "迁移路径"
        print("仅 /a 管理解包", old, "→", new, mode, flush=True)
        old_exe = extract(args.old, root / "old")
        new_exe = extract(args.new, root / "new")
        run(old_exe, new_exe, root / "profile", old, new,
            same_path=args.same_path, retired_path=args.retired_path)
    finally:
        cleaned = cleanup_work(scratch, appdata=("profile/Profile/AppData",), finish_partial=True)
    print("同库跨版回归通过，集群标识未变" + ("，临时数据和解包目录均已清理" if cleaned else "，清理未完成"))


if __name__ == "__main__":
    main()
