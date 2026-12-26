"""隔离 PostgreSQL 中以合成报告验证本地草稿、授权、留存和删除。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from career_sim.api.routes import practice_notes
from career_sim.clock import FixedClock, iso_utc
from career_sim.domain.models import (
    AssessmentSnapshot,
    CriterionResult,
    IdempotencyRecord,
    Job,
    PracticeNote,
    Report,
    StudyEnrollment,
    StudySlot,
    TrainingSession,
    Utterance,
)
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import Worker
from career_sim.worker import _MaintenanceWorker
from career_sim.worker.handlers import PurgePrivacyHandler
from test_byok_api import ClientAddress, MemoryCredentials, headers, register
from test_report_endpoints import _run_report_pipeline, _setup

pytestmark = pytest.mark.postgres
PATH = "/api/v1/me/practice-notes"
DRAFT = "周四核对合成验收结果。\n如受阻两小时，我会联系组长。"


@pytest.fixture()
def case(http_app, http_clean):
    client = TestClient(ClientAddress(http_app), base_url="http://127.0.0.1")
    _setup(client, "note-owner")
    sid = _run_report_pipeline(http_app, "note-owner")
    body = {
        "sessionId": sid, "utteranceId": "answer-01", "criterionCode": "D1.1",
        "draft": DRAFT, "planned": True, "expectedUpdatedAt": None,
    }
    return client, http_app.state.session_factory, body


def _put(client, body, **changes):
    result = client.put(PATH, json={**body, **changes}, headers=headers(client))
    assert result.status_code == 204 and result.content == b"", result.text


def _stale(client, body, **changes):
    result = client.put(PATH, json={**body, **changes}, headers=headers(client))
    assert result.status_code == 412 and result.json()["code"] == "STALE_REVISION"


def _items(client):
    response = client.get(PATH)
    assert response.status_code == 200, response.text
    assert response.headers["Cache-Control"] == "no-store"
    return response.json()["items"]


def test_save_restore_clear_and_replay_without_copying_draft(case, monkeypatch):
    client, factory, body = case
    clock = FixedClock()
    monkeypatch.setattr(practice_notes, "utcnow", clock.now)
    monkeypatch.setattr("career_sim.usecases.practice_targets._published_scenarios", lambda session: [
        ("p04", [{"code": "D1", "behaviors": [{"code": "D1.1", "bound": True}]}]),
    ])
    report = f"/api/v1/sessions/{body['sessionId']}/report"
    before = client.get(report)
    assert before.status_code == 200 and _items(client) == []
    with factory() as session:
        jobs = session.scalar(select(func.count()).select_from(Job))
    original = headers(client)
    saved = client.put(PATH, json=body, headers=original)
    assert saved.status_code == 204 and not saved.content
    created = iso_utc(clock.now())
    version = "2026-11-21T12:00:00.000000Z"
    assert _items(client) == [{
        **{k: v for k, v in body.items() if k != "expectedUpdatedAt"},
        "scenarioStableKey": "c01", "createdAt": created, "updatedAt": version,
        "expiresAt": iso_utc(clock.now() + timedelta(days=30)), "nextScenarioKey": "p04",
    }]
    consent = client.put(
        "/api/v1/me/consents/research_participation", headers=headers(client),
        json={"granted": True, "noticeVersion": "1.0.0"},
    )
    assert consent.status_code == 200
    for url in (report + "/export", f"/api/v1/sessions/{body['sessionId']}/research-receipt"):
        exported = client.get(url)
        assert exported.status_code == 200, exported.text
        assert DRAFT.splitlines()[0] not in str(exported.json())
    clock.advance(3700)
    _put(client, body, draft=None, expectedUpdatedAt=version)
    item, = _items(client)
    assert item["planned"] and item["draft"] is None and item["createdAt"] == created
    assert item["updatedAt"] == "2026-11-21T13:01:40.000000Z"
    assert item["expiresAt"] == iso_utc(clock.now() + timedelta(days=30))
    assert client.put(PATH, json=body, headers=original).status_code == 204
    assert _items(client) == [item]
    assert client.put(PATH, json={**body, "draft": None}, headers=original).status_code == 409
    _put(client, body, planned=False, expectedUpdatedAt=item["updatedAt"])
    version = _items(client)[0]["updatedAt"]
    _put(client, body, utteranceId="answer-02", draft="另一个回答")
    assert len(_items(client)) == 2
    _put(client, body, draft=None, planned=False, expectedUpdatedAt=version)
    _put(client, body, draft=None, planned=False)
    assert [note["draft"] for note in _items(client)] == ["另一个回答"]
    assert client.get(report).json() == before.json()
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(Job)) == jobs
        receipts = session.scalars(select(IdempotencyRecord).where(IdempotencyRecord.path == PATH)).all()
        assert receipts and all(r.response_status == 204 and r.response_body == {} for r in receipts)


def test_local_account_only_csrf_and_isolation(case):
    client, _, body = case
    _put(client, body)
    other = TestClient(ClientAddress(client.app.app), base_url="http://127.0.0.1")
    assert other.get(PATH).status_code == 401
    register(other, "other-student")
    assert not _items(other)
    assert other.put(PATH, json=body, headers=headers(other)).status_code == 404
    other.post("/api/v1/auth/guest", json={}, headers={"Idempotency-Key": uuid4().hex})
    assert other.get(PATH).status_code == 403
    assert other.put(PATH, json=body, headers=headers(other)).status_code == 403
    assert client.get(PATH, headers={"Forwarded": "for=127.0.0.1"}).status_code == 403
    for name, value, status in (
        ("Origin", "https://example.invalid", 403), ("X-CSRF-Token", "", 403),
        ("Idempotency-Key", "", 422), ("X-Forwarded-For", "127.0.0.1", 403),
    ):
        response = client.put(PATH, json=body, headers={**headers(client), name: value})
        assert response.status_code == status
    assert _items(client)[0]["draft"] == DRAFT


def test_invalid_input_or_source_not_stored(case):
    client, factory, body = case
    incomplete = {k: v for k, v in body.items() if k != "expectedUpdatedAt"}
    assert client.put(PATH, json=incomplete, headers=headers(client)).status_code == 422
    for fields in (
        {"draft": ""}, {"draft": " "}, {"draft": "\x00"}, {"draft": "字" * 1501},
        {"planned": 1}, {"utteranceId": "role-01"}, {"utteranceId": "answer-99"},
        {"criterionCode": "D1.9"}, {"scenarioStableKey": "forged"},
        {"expectedUpdatedAt": 123456}, {"expectedUpdatedAt": "123456"},
        {"expectedUpdatedAt": "2026-11-21T12:00:00"}, {"expectedUpdatedAt": "invalid"},
    ):
        result = client.put(PATH, json={**body, **fields}, headers=headers(client))
        assert result.status_code == 422 and DRAFT not in result.text
    with factory.begin() as session:
        issued = set(session.scalars(select(CriterionResult.criterion_code)))
    missing = next(f"D{d}.{i}" for d in range(1, 7) for i in range(1, 4) if f"D{d}.{i}" not in issued)
    assert client.put(PATH, json={**body, "criterionCode": missing}, headers=headers(client)).status_code == 422
    assert not _items(client)
    _put(client, body, draft="字" * 1500)
    assert len(_items(client)[0]["draft"]) == 1500


def test_two_pages_cannot_overwrite_clear_or_restore_stale_drafts(case, monkeypatch):
    client, _, body = case
    clock = FixedClock()
    monkeypatch.setattr(practice_notes, "utcnow", clock.now)
    _put(client, body)
    first = _items(client)[0]["updatedAt"]
    _stale(client, body, draft="另一页认为还没有笔记")
    _put(client, body, draft="第一轮修订", expectedUpdatedAt=first)
    current, = _items(client)
    assert current["updatedAt"] == "2026-11-21T12:00:00.000001Z"
    _stale(client, body, draft="旧页更新", expectedUpdatedAt=first)
    _stale(client, body, draft=None, planned=False, expectedUpdatedAt=first)
    assert _items(client) == [current]
    _put(client, body, draft=None, planned=False, expectedUpdatedAt=current["updatedAt"])
    _stale(client, body, planned=False, expectedUpdatedAt=current["updatedAt"])
    assert not _items(client)
    clock.advance(0.001)
    _put(client, body, draft="重新创建")
    _stale(client, body, draft=None, planned=False, expectedUpdatedAt=current["updatedAt"])
    assert _items(client)[0]["draft"] == "重新创建"


def test_expiry_is_immediate_and_maintenance_purges_only_expired_rows(case, monkeypatch):
    client, factory, body = case
    clock = FixedClock()
    monkeypatch.setattr(practice_notes, "utcnow", clock.now)
    _put(client, body)
    _put(client, body, utteranceId="answer-02", draft=None)
    versions = {n["utteranceId"]: n["updatedAt"] for n in _items(client)}
    clock.advance(24 * 3600)
    _put(client, body, utteranceId="answer-03", draft="仍未过期", planned=False)
    worker = _MaintenanceWorker(
        client.app.app.state.settings, queue=JobQueue(factory, clock=clock),
        clock=clock, session_factory=factory,
    )
    clock.advance(29 * 24 * 3600 - 1)
    worker.reap()
    assert len(_items(client)) == 3
    clock.advance(1)
    assert [n["draft"] for n in _items(client)] == ["仍未过期"]
    _stale(client, body, expectedUpdatedAt=versions["answer-01"])
    _stale(client, body, draft=None, planned=False, expectedUpdatedAt=versions["answer-01"])
    assert [n["draft"] for n in _items(client)] == ["仍未过期"]
    _put(client, body, draft="新的草稿")
    assert _items(client)[0]["createdAt"] == iso_utc(clock.now())
    with factory() as session:
        assert session.scalar(select(func.count()).select_from(PracticeNote)) == 3
    clock.advance(3600)
    worker.reap()
    _stale(client, body, utteranceId="answer-02", expectedUpdatedAt=versions["answer-02"])
    with factory() as session:
        assert set(session.scalars(select(PracticeNote.draft))) == {"新的草稿", "仍未过期"}


def test_recheck_source_before_reading_or_saving(case):
    client, factory, body = case
    _put(client, body)
    for model, column, value, status in (
        (TrainingSession, "controlled_mode", True, 403),
        (TrainingSession, "study_arm", "control", 403),
        (TrainingSession, "timepoint", "T0", 403),
        (TrainingSession, "form_id", "form_a", 403),
        (TrainingSession, "state", "SUBMITTED", 409),
        (Report, "status", "withdrawn", 422),
        (AssessmentSnapshot, "answer_utterance_ids", [], 422),
        (Utterance, "kind", "asr_draft", 422),
    ):
        query = select(model)
        if model is Utterance:
            query = query.where(Utterance.utterance_key == body["utteranceId"])
        with factory.begin() as session:
            row = session.scalars(query).one()
            old = getattr(row, column)
            setattr(row, column, value)
        assert _items(client) == [], column
        assert client.put(PATH, json=body, headers=headers(client)).status_code == status, column
        with factory.begin() as session:
            setattr(session.scalars(query).one(), column, old)
    with factory.begin() as session:
        training = session.get(TrainingSession, UUID(body["sessionId"]))
        enrollment = StudyEnrollment(
            principal_id=training.principal_id, research_pseudonym_id="synthetic", protocol_version="1.0.0",
        )
        session.add(enrollment)
        session.flush()
        session.add(StudySlot(
            enrollment_id=enrollment.id, timepoint_code="T0", slot_type="practice", session_id=training.id,
        ))
    assert _items(client) == []
    assert client.put(PATH, json=body, headers=headers(client)).status_code == 422


@pytest.mark.parametrize("account", [False, True])
def test_deletion_hides_immediately_then_purges(case, account, monkeypatch):
    client, factory, body = case
    _put(client, body)
    monkeypatch.setattr("career_sim.providers.chatgpt_login.purge", lambda owner: None)
    if account:
        result = client.delete("/api/v1/me", headers=headers(client))
        assert client.get(PATH).status_code == 401
    else:
        with factory() as session:
            revision = session.get(TrainingSession, UUID(body["sessionId"])).revision
        result = client.delete(
            f"/api/v1/sessions/{body['sessionId']}", headers={**headers(client), "If-Match": str(revision)},
        )
        assert _items(client) == []
        assert client.put(PATH, json=body, headers=headers(client)).status_code == 404
    assert result.status_code == 202
    handler = PurgePrivacyHandler(factory, credential_store=MemoryCredentials())
    worker = Worker(
        client.app.app.state.settings, queue=JobQueue(factory), handlers={handler.job_type: handler},
    )
    assert worker.run_once() == 1 and worker.succeeded == 1
    with factory() as session:
        assert session.scalar(select(PracticeNote)) is None


def test_simultaneous_creates_only_persist_winner(case):
    client, factory, body = case
    requests = [headers(client), headers(client)]

    def save(index):
        with TestClient(ClientAddress(client.app.app), base_url="http://127.0.0.1") as sibling:
            sibling.cookies.update(dict(client.cookies))
            return sibling.put(PATH, json={**body, "draft": f"并发编辑{index}"}, headers=requests[index])

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = [r.status_code for r in pool.map(save, range(2))]
    assert sorted(statuses) == [204, 412]
    with factory() as session:
        assert session.scalars(select(PracticeNote.draft)).one() == f"并发编辑{statuses.index(204)}"


def test_cross_scenario_comparison_uses_only_cited_later_personal_runs(case, http_app, contracts, monkeypatch):
    from career_sim.clock import utcnow
    from career_sim.content.loader import load_and_validate_pack
    from career_sim.content.seed import seed_release_pack

    client, factory, body = case
    with factory.begin() as session:
        pack, validation = load_and_validate_pack(Path(__file__).resolve().parents[3] / "content/p04/release.p04.json", contracts)
        assert validation.ok
        release = str(seed_release_pack(session, pack, contracts).release_id)
    body = {**body, "criterionCode": "D6.3"}
    _put(client, body)
    _put(client, body, utteranceId="answer-02")
    assert all("comparisonSessionId" not in item for item in _items(client))
    sid = _run_report_pipeline(http_app, "note-owner", release_id=release, now=utcnow() + timedelta(seconds=1))

    def read():
        notes = {n["utteranceId"]: n for n in _items(client)}
        assert "comparisonSessionId" not in notes["answer-02"]  # 本轮作答未被引用
        if notes["answer-01"]["planned"]:
            assert notes["answer-01"]["nextScenarioKey"] == "p04"
        return notes["answer-01"]

    item = read()
    assert item["comparisonScenarioKey"] == "p04" and item["comparisonSessionId"] == sid, item
    assert not any(word in key.lower() for key in item for word in ("score", "level", "delta"))
    for field, value in (("controlled_mode", True), ("study_arm", "control"), ("deleted_at", utcnow()),
                         ("created_at", utcnow() - timedelta(days=1))):
        with factory.begin() as session:
            other = session.get(TrainingSession, UUID(sid))
            old = getattr(other, field)
            setattr(other, field, value)
        assert "comparisonSessionId" not in read()
        with factory.begin() as session:
            setattr(session.get(TrainingSession, UUID(sid)), field, old)
    with factory.begin() as session:
        snapshot = session.scalars(select(AssessmentSnapshot).where(AssessmentSnapshot.session_id == UUID(sid))).one()
        ids = snapshot.answer_utterance_ids
        snapshot.answer_utterance_ids = []
    assert "comparisonSessionId" not in read()
    with factory.begin() as session:
        snapshot = session.scalars(select(AssessmentSnapshot).where(AssessmentSnapshot.session_id == UUID(sid))).one()
        snapshot.answer_utterance_ids = ids
    # 只更新草稿应保留计划。移出后重加要从新计划开始计，不能配给上次的报告。
    _put(client, body, draft="修订", expectedUpdatedAt=item["updatedAt"])
    assert read()["comparisonSessionId"] == sid
    _put(client, body, planned=False, expectedUpdatedAt=read()["updatedAt"])
    assert "comparisonSessionId" not in read()
    monkeypatch.setattr(practice_notes, "utcnow", lambda: utcnow() + timedelta(days=1))
    _put(client, body, expectedUpdatedAt=read()["updatedAt"])
    assert "comparisonSessionId" not in read()
