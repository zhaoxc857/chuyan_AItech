"""在隔离的 Windows MSI 管理映像中验证中文目录、两段端口占满和跨端口复练。"""

import argparse
import json
import os
import secrets
import socket
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

from verify_msi_startup import cleanup_work
from verify_msi_upgrade import (
    cluster_identity,
    complete_scenario_turns,
    create_session,
    extract,
    fingerprint,
    get_release_id,
    get_session,
    grant_consents,
    isolated_desktop,
    package_version,
    read,
    register_account,
    running,
    submit_and_wait_report,
)

PORTS = {*range(48080, 48130), *range(55432, 55482)}


@contextmanager
def hold_preferred_ports():
    """只占用当前空闲的回环端口，保留已有进程和系统预留端口。"""
    with ExitStack() as stack:
        held = set()
        for port in sorted(PORTS):
            sock = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_STREAM))
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError as exc:
                if exc.winerror not in (10048, 10013):
                    raise
            else:
                sock.listen(1)
                held.add(port)
        print("回环端口已占用", len(held), "已有占用或系统预留", len(PORTS - held), flush=True)
        yield held


def run(exe: Path, root: Path, version: str) -> None:
    desktop = isolated_desktop(exe, root / "profile")
    local = desktop.work / "用户资料" / "本地应用"
    alias = root / "aliases"
    local.mkdir(parents=True)
    alias.mkdir()
    desktop.data = local / "职业训练档案"
    desktop.runtime = desktop.data / "runtime.json"
    desktop.env.update(LOCALAPPDATA=str(local), USERPROFILE=str(local.parent), HOME=str(local.parent),
                       CAREER_SIM_DATA_DIR=str(desktop.data), CAREER_SIM_ALIAS_DIR=str(alias))
    assert not desktop.data.exists() and desktop.env["PLATFORM_PROVIDER_MODE"] == "mock"
    sample = Path(__file__).resolve().parents[1] / "content/i07/samples/i07-good.json"
    turns = json.loads(sample.read_text(encoding="utf-8"))["snapshot"]["turns"]
    answers = tuple(turn["studentAnswer"]["text"] for turn in turns)
    with hold_preferred_ports() as held, running(desktop, version, first=True) as client:
        initial = json.loads(desktop.runtime.read_text(encoding="utf-8"))
        assert not PORTS.intersection({initial["port"], initial["pgPort"]})
        handle, password = register_account(client, prefix="practice", password="Qa!" + secrets.token_hex(12))
        grant_consents(client, "training_notice", "text_egress")
        principal = read(client, "me")["id"]
        task = create_session(client, "i07", get_release_id(client, "i07"))
        sid = task["sessionId"]
        revision = complete_scenario_turns(client, sid, initial_revision=task["revision"], answers=answers)
        report = submit_and_wait_report(client, sid, revision=revision)
        assert report["coverage"]["completedTurns"] == 8 and report["generatedBy"]["samples"] == 2
        before = fingerprint(get_session(client, sid), report)
        body = {
            "sessionId": sid, "utteranceId": "answer-06", "criterionCode": "D6.2",
            "draft": "先由我在三点前把文案交给校方。", "planned": True, "expectedUpdatedAt": None,
        }
        status, _, _ = client.write("PUT", "/api/v1/me/practice-notes", body, csrf_token=client.csrf(),
                                    idempotency_key=client.new_key())
        assert status == 204, f"保存草稿返回 {status}"
        notes = read(client, "me/practice-notes")["items"]
        assert len(notes) == 1 and notes[0]["nextScenarioKey"] == "i08" and notes[0]["draft"] == body["draft"]
        print("I07 八轮作答与两次模拟评审完成，D6.2 推荐 I08，已保存合成草稿", flush=True)
    identity = cluster_identity(desktop.data)
    with running(desktop, version, first=False) as client:
        reopened = json.loads(desktop.runtime.read_text(encoding="utf-8"))
        assert reopened["instanceId"] != initial["instanceId"]
        if set(range(48080, 48130)) & held:
            assert reopened["port"] in range(48080, 48130)
        if set(range(55432, 55482)) & held:
            assert reopened["pgPort"] in range(55432, 55482)
        assert client.login(handle, password)[0] == 200 and read(client, "me")["id"] == principal
        assert fingerprint(get_session(client, sid), read(client, f"sessions/{sid}/report")) == before
        assert read(client, "me/practice-notes")["items"] == notes
        print("重开后账号、原文、报告、引文、目标和草稿一致", flush=True)
    assert cluster_identity(desktop.data) == identity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("msi", type=Path)
    parser.add_argument("--version")
    args = parser.parse_args()
    if os.name != "nt" or not __debug__:
        parser.error("需要 Windows Python 3.11+，不可使用 -O")
    version = package_version(args.msi, args.version)
    scratch = tempfile.TemporaryDirectory(prefix="career-upgrade-")
    try:
        root = Path(scratch.name).resolve()
        print("本次临时目录", root, flush=True)
        if not str(root).isascii():
            parser.error("需要可写的 ASCII 临时目录")
        run(extract(args.msi, root / "image"), root, version)
    finally:
        cleaned = cleanup_work(scratch, appdata=("profile/用户资料/AppData",), finish_partial=True)
    print("组合回归通过，临时档案与管理映像均已清理" if cleaned else "组合回归通过，临时目录仍有上方列出的第三方缓存")


if __name__ == "__main__":
    main()
