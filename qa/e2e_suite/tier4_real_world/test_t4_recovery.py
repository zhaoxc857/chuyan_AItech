"""T4-10 仅限本次新建的合成测试库。没有导入外部备份、选择用户数据库或保留密钥的入口。"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import tempfile
import uuid
from pathlib import Path

import pytest

from fixtures.app_harness import ApiClient
from fixtures.pg_harness import _sanitized_env
from tier4_real_world import (
    complete_scenario_turns,
    create_session,
    get_release_id,
    get_session,
    grant_consents,
    register_account,
    submit_and_wait_report,
)


def _archive(pg, database, *, restore=None):
    """直接走管道。仅允许一对测试库，恢复目标永远不是源库。"""
    assert database.startswith("drill_") and database.isidentifier()
    restoring = restore is not None
    assert database.startswith("drill_copy_" if restoring else "drill_original_")
    tool = "pg_restore" if restoring else "pg_dump"
    args = ["--single-transaction", "--exit-on-error"] if restoring else ["--format=custom"]
    command = [
        str(pg.binaries_dir / (tool + (".exe" if os.name == "nt" else ""))),
        "--host=127.0.0.1", f"--port={pg.port}", "--username=postgres", "--no-password",
        "--no-owner", "--no-privileges", f"--dbname={database}", *args,
    ]
    r = subprocess.run(
        command, cwd=pg.runtime_dir, env=_sanitized_env(), input=restore, capture_output=True, timeout=90,
    )
    assert r.returncode == 0, f"{tool} failed: {r.stderr.decode(errors='replace')[:250]}"
    return r.stdout


def _read(client, path):
    status, _, data = client.request("GET", "/api/v1/" + path)
    assert status == 200, (path, status)
    return data


def _write(client, method, path, body=None, *, revision=None, request_id=None):
    return client.write(
        method, "/api/v1/" + path, body, if_match=revision,
        idempotency_key=request_id or client.new_key(), csrf_token=client.csrf(),
    )


def _exercise(client, release, count):
    created = create_session(client, "c01", release)
    sid = created["sessionId"]
    revision = complete_scenario_turns(
        client, sid, initial_revision=created["revision"], max_turns=count,
    )
    return sid, submit_and_wait_report(client, sid, revision=revision)


def _verify_evidence(client, sid, report):
    segments = {}
    for turn in get_session(client, sid)["recentTurns"]:
        detail = _read(client, f"sessions/{sid}/turns/{turn['turnId']}")
        for utterance in detail["utterances"]:
            if utterance["role"] == "student" and utterance["confirmed"]:
                for segment in utterance["segments"]:
                    segments[utterance["utteranceId"], segment["segmentId"]] = segment["text"]
    spans = [span for item in report["criteria"] for span in item.get("evidence", [])]
    assert spans
    for span in spans:
        segment = segments[span["utteranceId"], span["segmentId"]]
        assert 0 <= span["startCp"] < span["endCp"] <= len(segment)
        assert segment[span["startCp"]:span["endCp"]] == span["quote"]
    return len(spans)


def _watermark(url, owner, deleted_id, backup_hash):
    """从实际删除回执与同意事件提取本次训练的水位。只支持本次单主体、单次删除及两次撤回。"""
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import Session

    from career_sim.domain.models import ConsentEvent, PrivacyRequest, TrainingSession

    engine = create_engine(url)
    try:
        def completed():
            with Session(engine) as db:
                req = db.scalar(select(PrivacyRequest).where(
                    PrivacyRequest.principal_id == owner, PrivacyRequest.kind == "session_deletion"
                ))
                if not req or req.status != "completed":
                    return None
                assert req.receipt["activeDatabasePurged"] and req.receipt["sessionsPurged"] == 1
                assert req.scope["sessionIds"] == [deleted_id]
                assert db.get(TrainingSession, uuid.UUID(deleted_id)) is None
                rows = db.scalars(select(ConsentEvent).where(
                    ConsentEvent.principal_id == owner, ConsentEvent.granted.is_(False)
                ).order_by(ConsentEvent.event_seq)).all()
                revoked = [[row.event_seq, row.purpose.value, row.notice_version] for row in rows]
                assert [row[1] for row in revoked] == ["text_egress", "research_participation"]
                return {"backup": backup_hash, "owner": str(owner), "deleted": req.scope["sessionIds"],
                        "revoked": revoked}
        return ApiClient.poll_until(completed, timeout=45, interval=0.2)
    finally:
        engine.dispose()


def _replay(url, events, backup_hash):
    """在副本没有 API 与 Worker 时，用正常的领域操作一次性应用水位，先隐藏后异步清理。"""
    from sqlalchemy import create_engine, func, select
    from sqlalchemy.orm import Session

    from career_sim.clock import utcnow
    from career_sim.domain.models import ConsentEvent, Principal, TrainingSession
    from career_sim.usecases.identity import granted_purposes, update_consent
    from career_sim.usecases.training import delete_session

    assert events["backup"] == backup_hash
    engine = create_engine(url)
    try:
        with Session(engine) as db, db.begin():
            owner = db.get(Principal, uuid.UUID(events["owner"]))
            assert owner is not None
            previous = db.scalar(select(func.max(ConsentEvent.event_seq)).where(
                ConsentEvent.principal_id == owner.id
            ))
            assert {"text_egress", "research_participation"} <= granted_purposes(db, owner.id)
            for sid in events["deleted"]:
                item = db.get(TrainingSession, uuid.UUID(sid))
                assert item is not None and item.principal_id == owner.id and item.deleted_at is None
                delete_session(db, training=item, now=utcnow())
                assert item.deleted_at is not None
            for seq, purpose, version in events["revoked"]:
                assert seq == previous + 1
                update_consent(db, owner, purpose=purpose, granted=False, notice_version=version, now=utcnow())
                previous = seq
            assert not {"text_egress", "research_participation"} & granted_purposes(db, owner.id)
    finally:
        engine.dispose()


@pytest.mark.tier4
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.feature("F12")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t4_10_recover_report_and_replay_privacy_watermark(pg_instance, app_server_factory, tmp_path):
    """真实 pg_dump → 撤回和删除 → 不同库 pg_restore → 回放水位 → 重新登录复核。"""
    from cryptography.fernet import Fernet

    pg = pg_instance
    tag = uuid.uuid4().hex[:12]
    original, clone = "drill_original_" + tag, "drill_copy_" + tag
    source = pg.create_database(original)
    restored = pg.create_database(clone, migrate=False, seed_mode=None)
    assert source != restored

    def start(url):
        harness = app_server_factory()
        harness.start_api_worker(
            database_url=url, provider_mode="mock",
            extra_env={"PLATFORM_ASR_AUTO_DOWNLOAD": "0", "PLATFORM_PROVIDER_ASR": "mock",
                       "PLATFORM_PROVIDER_TTS": "mock", "PLATFORM_AUDIO_STAGING_DIR": str(tmp_path / "audio")},
        )
        return harness, ApiClient(harness.base_url)

    server, client = start(source)
    handle, password = register_account(client, prefix="recovery", password="Qa!" + secrets.token_hex(12))
    owner = uuid.UUID(_read(client, "me")["id"])
    grant_consents(client, "training_notice", "text_egress", "research_participation")
    release = get_release_id(client, "c01")
    kept, report = _exercise(client, release, 8)
    forgotten, _ = _exercise(client, release, 1)
    assert kept != forgotten and report["overallScore"] is not None
    evidence = _verify_evidence(client, kept, report)
    assert _read(client, f"sessions/{kept}/research-receipt")["schemaVersion"] == "research-receipt.v1"

    batch_request_id = client.new_key()
    batch_args = ("POST", "research-receipts", {"sessionIds": [kept]})
    assert _write(client, *batch_args, request_id=batch_request_id)[0] == 200
    peer = ApiClient(server.base_url)
    peer_handle, peer_pw = register_account(peer, prefix="parallel", password="Qa!" + secrets.token_hex(12))
    grant_consents(peer, "training_notice", "text_egress")
    peer_session = create_session(peer, "c01", release)["sessionId"]
    assert _read(peer, "me")["id"] != str(owner)

    with tempfile.TemporaryDirectory(dir=pg.runtime_dir) as temp:
        # 测试备份与删除水位分开加密，只在本次进程中持有两把临时密钥。
        backup, ledger = Path(temp) / "backup.enc", Path(temp) / "watermark.enc"
        db_cipher, event_cipher = Fernet(Fernet.generate_key()), Fernet(Fernet.generate_key())
        backup.write_bytes(db_cipher.encrypt(_archive(pg, original)))
        digest = hashlib.sha256(backup.read_bytes()).hexdigest()
        for purpose in ("text_egress", "research_participation"):
            status, _, body = _write(client, "PUT", "me/consents/" + purpose,
                                     {"granted": False, "noticeVersion": "1.0.0"})
            assert status == 200 and body["revokedAt"] and not body["granted"]
        rev = get_session(client, forgotten)["revision"]
        assert _write(client, "DELETE", "sessions/" + forgotten, revision=rev)[0] == 202
        event = _watermark(source, owner, forgotten, digest)
        ledger.write_bytes(event_cipher.encrypt(json.dumps(event).encode()))
        server.stop()
        sealed = backup.read_bytes()
        events = json.loads(event_cipher.decrypt(ledger.read_bytes()))
        assert hashlib.sha256(sealed).hexdigest() == events["backup"]
        _archive(pg, clone, restore=db_cipher.decrypt(sealed))
        _replay(restored, events, digest)
    assert not backup.exists() and not ledger.exists()
    restored_app, fresh = start(restored)
    assert fresh.login(handle, password)[0] == 200
    me = _read(fresh, "me")
    assert me["id"] == str(owner)
    consents = {row["purpose"]: row for row in me["consents"]}
    for purpose in ("text_egress", "research_participation"):
        assert not consents[purpose]["granted"] and consents[purpose]["revokedAt"]
    assert {s["sessionId"] for s in _read(fresh, "sessions")["items"]} == {kept}
    assert _read(fresh, f"sessions/{kept}/report") == report
    assert _read(fresh, f"sessions/{kept}/report/export")["criteria"] == report["criteria"]
    assert _verify_evidence(fresh, kept, report) == evidence
    for suffix in ("", "/report", "/report/export", "/research-receipt"):
        assert fresh.request("GET", f"/api/v1/sessions/{forgotten}" + suffix)[0] == 404
    attempt = _write(fresh, "POST", "sessions",
                     {"scenarioId": "c01", "releaseId": release, "modality": "text"})
    assert attempt[0] == 403 and attempt[2]["code"] == "CONSENT_REQUIRED"
    single = fresh.request("GET", f"/api/v1/sessions/{kept}/research-receipt")
    batch = _write(fresh, *batch_args)
    retry = _write(fresh, *batch_args, request_id=batch_request_id)
    for response in (single, batch, retry):
        assert response[0] == 403 and response[2]["code"] == "CONSENT_REQUIRED"
    peer_after = ApiClient(restored_app.base_url)
    assert peer_after.login(peer_handle, peer_pw)[0] == 200
    assert {s["sessionId"] for s in _read(peer_after, "sessions")["items"]} == {peer_session}
    assert get_session(peer_after, peer_session)["state"] == "OPEN"
    assert _watermark(restored, owner, forgotten, digest) == event
