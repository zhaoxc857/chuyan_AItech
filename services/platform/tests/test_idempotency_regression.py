"""5.6：具体资源作用域、TTL、业务/回执原子性与真实 PG 并发。

默认 SQLite 回归不启动服务。postgres 用例只供独立测试库统一运行，复用
conftest 的 create_all/pg_clean；并发用独立连接或独立 HTTP 请求重叠执行。
"""

from __future__ import annotations

import hashlib
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, timedelta
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, text

from career_sim.api.app import create_app
from career_sim.api.deps import canonical_path
from career_sim.api.idempotency import IDEMPOTENCY_TTL, claim_receipt
from career_sim.clock import utcnow
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AssessmentSnapshot,
    AuditEvent,
    ConsentEvent,
    IdempotencyRecord,
    Job,
    LoginSession,
    Principal,
    PrivacyRequest,
    TrainingSession,
    Turn,
    Utterance,
)
from career_sim.errors import ApiError
from career_sim.security.sessions import hash_token, issue_csrf_token
from career_sim.usecases import identity, training

RELEASE_ID = "4a2e8c1d-7b3f-4e9a-8c5d-1f2e3d4c5b6a"
CREATE_BODY = {"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"}


@dataclass
class ApiCase:
    app: object
    factory: object
    principal_id: uuid.UUID
    token: str
    csrf: str

    def client(self, *, raise_server_exceptions=True):
        return TestClient(
            self.app,
            cookies={"session": self.token},
            headers={"Origin": "http://testserver", "X-CSRF-Token": self.csrf},
            raise_server_exceptions=raise_server_exceptions,
        )

    def request(
        self, method, path, *, key="idem-regression-key", body=None, revision=None,
        raise_server_exceptions=True,
    ):
        headers = {"Idempotency-Key": key}
        if revision is not None:
            headers["If-Match"] = f'"{revision}"'
        with self.client(raise_server_exceptions=raise_server_exceptions) as client:
            return client.request(method, path, json=body, headers=headers)

    def create(self, key=None):
        response = self.request(
            "POST", "/api/v1/sessions", body=CREATE_BODY, key=key or uuid.uuid4().hex
        )
        assert response.status_code == 201, response.text
        return response.json()


def _make_case(factory, contracts, pack):
    now = utcnow()
    with factory() as session:
        seed_release_pack(session, pack, contracts)
        outcome = identity.guest(session, display_alias="幂等回归", now=now)
        for purpose in ("training_notice", "text_egress"):
            identity.update_consent(
                session,
                outcome.principal,
                purpose=purpose,
                granted=True,
                notice_version="1.0.0",
                now=now,
            )
            session.flush()
        session.commit()
        principal_id = outcome.principal.id
        token = outcome.session_token
    app = create_app(
        Settings.from_env({"PLATFORM_DATABASE_URL": "sqlite+pysqlite://"}),
        session_factory=factory,
    )
    return ApiCase(app, factory, principal_id, token, issue_csrf_token(token))


@pytest.fixture()
def api_case(sqlite_session_factory, contracts, pack):
    return _make_case(sqlite_session_factory, contracts, pack)


@pytest.fixture()
def pg_api_case(pg_session_factory, pg_clean, contracts, pack):
    return _make_case(pg_session_factory, contracts, pack)


def _count(case, model):
    with case.factory() as session:
        return session.scalar(select(func.count()).select_from(model))


def _receipt(case, key):
    with case.factory() as session:
        return session.execute(
            select(IdempotencyRecord).where(IdempotencyRecord.idempotency_key == key)
        ).scalar_one()


@pytest.mark.parametrize(
    "template",
    ["/sessions/{sessionId}/turns/{turnId}", "/api/v1/sessions/{sessionId}/turns/{turnId}", None],
)
def test_canonical_path_preserves_prefix_and_normalizes_uuid_segments(template):
    session_id, turn_id = uuid.uuid4(), uuid.uuid4()
    session_alias, turn_alias = session_id.hex.upper(), str(turn_id).upper()
    path = f"/mounted/api/v1/sessions/{session_alias}/turns/{turn_alias}"
    request = Request({
        "type": "http", "scheme": "http", "server": ("testserver", 80),
        "path": path, "root_path": "/mounted", "query_string": b"ignored=true", "headers": [],
        "path_params": {"sessionId": session_alias, "turnId": turn_alias},
        "route": SimpleNamespace(path_format=template),
    })

    assert canonical_path(request) == f"/mounted/api/v1/sessions/{session_id}/turns/{turn_id}"


def test_canonical_path_preserves_non_resource_segments():
    session_id = uuid.uuid4()
    alias = session_id.hex.upper()
    path = f"/prefix-{alias}/api/v1/sessions/{alias}"
    request = Request({
        "type": "http", "scheme": "http", "server": ("testserver", 80),
        "path": path, "root_path": "", "query_string": b"", "headers": [],
        "path_params": {"sessionId": alias},
    })

    assert canonical_path(request) == f"/prefix-{alias}/api/v1/sessions/{session_id}"


def test_same_key_empty_body_targets_both_sessions_and_replays_empty_204(api_case):
    first, second = api_case.create(), api_case.create()
    for row in (first, second):
        path = f"/api/v1/sessions/{row['sessionId']}/abandon"
        response = api_case.request("POST", path, revision=1)
        assert response.status_code == 204, response.text
        assert response.content == b""
        # 原 revision 已旧，仍应重放原 204，且没有 JSON 的 {}。
        replay = api_case.request("POST", path, revision=1)
        assert replay.status_code == 204
        assert replay.content == b""
    with api_case.factory() as session:
        states = session.scalars(select(TrainingSession.state)).all()
        assert states == ["ABANDONED", "ABANDONED"]
        paths = session.scalars(
            select(IdempotencyRecord.path).where(
                IdempotencyRecord.idempotency_key == "idem-regression-key"
            )
        ).all()
    assert set(paths) == {
        f"/api/v1/sessions/{first['sessionId']}/abandon",
        f"/api/v1/sessions/{second['sessionId']}/abandon",
    }


def test_same_key_turn_creation_is_scoped_to_concrete_session(api_case):
    first, second = api_case.create(), api_case.create()
    replies = []
    for row in (first, second):
        response = api_case.request(
            "POST",
            f"/api/v1/sessions/{row['sessionId']}/turns",
            body={"modality": "text", "text": "同一份作答。"},
            revision=1,
        )
        assert response.status_code == 202, response.text
        assert response.json()["sessionId"] == row["sessionId"]
        replies.append(response.json()["turnId"])
    assert len(set(replies)) == 2
    assert _count(api_case, Turn) == _count(api_case, Utterance) == _count(api_case, Job) == 2


def test_same_key_consent_is_scoped_to_purpose(api_case):
    for purpose in ("training_notice", "text_egress"):
        response = api_case.request(
            "PUT",
            f"/api/v1/me/consents/{purpose}",
            body={"granted": True, "noticeVersion": "1.0.0"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["purpose"] == purpose
    assert _count(api_case, ConsentEvent) == 4


def test_replay_precedes_if_match_but_new_stale_key_does_not_mutate(api_case):
    row = api_case.create()
    path = f"/api/v1/sessions/{row['sessionId']}/turns"
    body = {"modality": "text", "text": "原始作答。"}
    first = api_case.request("POST", path, body=body, revision=1)
    assert first.status_code == 202, first.text
    replay = api_case.request("POST", path, body=body, revision=999)
    assert replay.status_code == 202
    assert replay.content == first.content
    stale = api_case.request("POST", path, body=body, revision=1, key="new-stale-key")
    assert stale.status_code == 412, stale.text
    assert stale.json()["code"] == "STALE_REVISION"
    conflict = api_case.request(
        "POST", path, body={**body, "text": "不同作答。"}, revision=1
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert _count(api_case, Turn) == _count(api_case, Utterance) == _count(api_case, Job) == 1
    assert _count(api_case, IdempotencyRecord) == 2  # create + 原轮次，无失败占位。


def test_uuid_aliases_share_one_resource_scope(api_case):
    row = api_case.create()
    path = f"/api/v1/sessions/{row['sessionId']}/abandon"
    first = api_case.request("POST", path, revision=1)
    alias = uuid.UUID(row["sessionId"]).hex.upper()
    replay = api_case.request("POST", f"/api/v1/sessions/{alias}/abandon", revision=1)
    assert first.status_code == replay.status_code == 204
    assert replay.content == b""
    assert _count(api_case, IdempotencyRecord) == 2


@pytest.mark.parametrize("expiry", ["past", "boundary", "null"])
@pytest.mark.parametrize("changed_body", [False, True])
def test_expired_receipt_starts_new_creation_generation(
    api_case, monkeypatch, expiry, changed_body
):
    key = "ttl-generation-key"
    first = api_case.create(key=key)
    old_record = _receipt(api_case, key)
    now = utcnow()
    monkeypatch.setattr("career_sim.api.idempotency.utcnow", lambda: now)
    with api_case.factory() as session:
        record = session.get(IdempotencyRecord, old_record.id)
        record.expires_at = (
            None if expiry == "null" else now - timedelta(seconds=expiry == "past")
        )
        session.commit()
    body = {**CREATE_BODY, "releaseId": RELEASE_ID.upper()} if changed_body else CREATE_BODY
    second = api_case.request("POST", "/api/v1/sessions", body=body, key=key)
    assert second.status_code == 201, second.text
    assert second.json()["sessionId"] != first["sessionId"]
    record = _receipt(api_case, key)
    assert record.id != old_record.id
    assert record.response_body == second.json()
    assert _count(api_case, IdempotencyRecord) == 1
    with api_case.factory() as session:
        rows = session.scalars(select(TrainingSession)).all()
        assert len(rows) == 2
        assert {row.creation_key for row in rows} == {str(old_record.id), str(record.id)}


def _snapshot(case):
    """只忽略认证触碰的 last_seen/idle_expiry；所有业务与队列字段逐项比对。"""
    columns = {
        Principal: ("id", "revision", "disabled_at"),
        LoginSession: ("id", "revoked_at"),
        TrainingSession: ("id", "state", "revision", "deleted_at", "phase_code"),
        Turn: ("id", "state", "confirmed_at", "discarded_at"),
        Utterance: ("id", "kind", "text"),
        AssessmentSnapshot: ("id", "content_digest"),
        Job: ("id", "job_type", "state", "lease_token", "generation"),
        ConsentEvent: ("id", "event_seq", "purpose", "granted"),
        PrivacyRequest: ("id", "status"),
        AuditEvent: ("id", "action"),
        IdempotencyRecord: ("id", "request_digest", "response_status", "response_body"),
    }
    with case.factory() as session:
        return {
            model.__tablename__: sorted(
                [tuple(getattr(row, name) for name in names) for row in session.scalars(select(model))],
                key=lambda row: str(row[0]),
            )
            for model, names in columns.items()
        }


def _completed_turn(session, row, ordinal):
    turn = Turn(
        session_id=row.id,
        ordinal=ordinal,
        state="COMPLETE",
        modality="text",
        phase_code=row.phase_code,
        question_kind="opening",
        question_text="问题",
    )
    session.add(turn)
    session.flush()
    session.add(
        Utterance(
            session_id=row.id,
            turn_id=turn.id,
            speaker="student",
            utterance_key=f"answer-{ordinal:02d}",
            ordinal=ordinal,
            kind="student_confirmed",
            source="typed",
            text="确认作答",
            text_digest="a" * 32,
            segments=[],
            confirmed_at=utcnow(),
        )
    )


def _prepare_mutation(case, operation):
    if operation == "create":
        return "POST", "/api/v1/sessions", CREATE_BODY, None, 201
    if operation == "consent":
        return (
            "PUT", "/api/v1/me/consents/training_notice",
            {"granted": True, "noticeVersion": "1.0.0"}, None, 200,
        )
    if operation == "delete-me":
        return "DELETE", "/api/v1/me", None, None, 202
    if operation == "logout":
        return "POST", "/api/v1/auth/logout", None, None, 204
    created = case.create()
    path = f"/api/v1/sessions/{created['sessionId']}"
    if operation == "turn":
        return "POST", f"{path}/turns", {"modality": "text", "text": "作答。"}, 1, 202
    if operation == "abandon":
        return "POST", f"{path}/abandon", None, 1, 204
    if operation == "delete-session":
        return "DELETE", path, None, 1, 202
    with case.factory() as session:
        row = session.get(TrainingSession, uuid.UUID(created["sessionId"]))
        if operation in {"confirm", "discard"}:
            turn = Turn(
                session_id=row.id,
                ordinal=1,
                state="FAILED",
                modality="text",
                phase_code=row.phase_code,
                question_kind="opening",
                question_text="待恢复的问题",
            )
            session.add(turn)
            session.flush()
            path = f"{path}/turns/{turn.id}"
        else:
            for ordinal in (1, 2, 3):
                _completed_turn(session, row, ordinal)
            session.flush()
            if operation == "retry-score":
                from career_sim.jobs.queue import JobQueue, mark_score_failed

                training.submit_session(
                    session, training=row, now=utcnow(), queue=JobQueue(case.factory)
                )
                session.flush()
                # 建立真实提交留下的快照，但没有仍活跃的评审作业。
                for job in session.scalars(select(Job)):
                    job.state = "dead"
                    job.updated_at = utcnow() - timedelta(minutes=10)
                # 退避从会话失败时算起，作业的更新时间可因重新认领而改变。
                mark_score_failed(row, utcnow() - timedelta(minutes=10))
        revision = int(row.revision)
        session.commit()
    if operation == "confirm":
        return "PUT", f"{path}/confirm", {"text": "恢复作答", "source": "typed_recovery"}, revision, 202
    if operation == "discard":
        return "POST", f"{path}/discard", None, revision, 204
    return "POST", f"{path}/{operation}", None, revision, 202


@pytest.mark.parametrize(
    "operation",
    ["create", "turn", "submit", "retry-score", "abandon", "delete-session",
     "confirm", "discard", "consent", "delete-me", "logout"],
)
def test_receipt_failure_rolls_back_every_mutation_and_allows_retry(api_case, operation):
    method, path, body, revision, expected_status = _prepare_mutation(api_case, operation)
    before = _snapshot(api_case)
    engine = api_case.factory.kw["bind"]
    injected = False

    def fail_final_receipt(_conn, _cursor, statement, _parameters, _context, _many):
        nonlocal injected
        if statement.lstrip().upper().startswith("UPDATE IDEMPOTENCY_RECORDS"):
            injected = True
            raise RuntimeError("injected final receipt write failure")

    event.listen(engine, "before_cursor_execute", fail_final_receipt)
    try:
        failed = api_case.request(
            method, path, body=body, revision=revision, raise_server_exceptions=False
        )
    finally:
        event.remove(engine, "before_cursor_execute", fail_final_receipt)
    assert failed.status_code == 500, failed.text
    assert injected, "请求必须到达最终回执写入后才注入故障"
    assert _snapshot(api_case) == before
    retried = api_case.request(method, path, body=body, revision=revision)
    assert retried.status_code == expected_status, retried.text
    receipt = _receipt(api_case, "idem-regression-key")
    assert receipt.response_status == expected_status
    expires = receipt.expires_at.replace(tzinfo=UTC) if receipt.expires_at.tzinfo is None else receipt.expires_at
    assert abs((expires - utcnow() - IDEMPOTENCY_TTL).total_seconds()) < 10
    if operation not in {"delete-me", "logout"}:
        replay = api_case.request(method, path, body=body, revision=revision)
        assert replay.status_code == retried.status_code
        assert replay.content == retried.content
    else:
        # 仍先认证：账号删除/注销后，不能靠知道幂等 key 绕过撤销状态。
        denied = api_case.request(method, path, body=body, revision=revision)
        assert denied.status_code == 401


def test_authentication_and_csrf_still_precede_replay(api_case):
    row = api_case.create()
    path = f"/api/v1/sessions/{row['sessionId']}/abandon"
    first = api_case.request("POST", path, revision=1)
    assert first.status_code == 204
    with api_case.client() as client:
        blocked = client.post(
            path,
            headers={"Idempotency-Key": "idem-regression-key", "X-CSRF-Token": "invalid"},
        )
    assert blocked.status_code == 403
    with api_case.factory() as session:
        session.get(Principal, api_case.principal_id).disabled_at = utcnow()
        session.commit()
    blocked = api_case.request("POST", path, revision=1)
    assert blocked.status_code == 401


@pytest.mark.parametrize("mount_prefix", ["", "/desktop"])
def test_logout_key_targets_current_login_session_not_previous_login(api_case, mount_prefix):
    if mount_prefix:
        parent = FastAPI()
        parent.mount(mount_prefix, api_case.app)
        api_case.app = parent
    path = f"{mount_prefix}/api/v1/auth/logout"
    first = api_case.request("POST", path)
    assert first.status_code == 204
    # 模拟同一主体再次拿到新的登录令牌；注销相同 key 必须撤销新的 LoginSession。
    token = uuid.uuid4().hex
    now = utcnow()
    with api_case.factory() as session:
        login = LoginSession(
            principal_id=api_case.principal_id,
            token_hash=hash_token(token),
            csrf_token_hash="c" * 64,
            issued_at=now,
            last_seen_at=now,
            idle_expires_at=now + timedelta(hours=1),
            absolute_expires_at=now + timedelta(hours=2),
        )
        session.add(login)
        session.commit()
        login_id = login.id
    api_case.token = token
    api_case.csrf = issue_csrf_token(token)
    second = api_case.request("POST", path)
    assert second.status_code == 204
    assert second.content == b""
    with api_case.factory() as session:
        assert session.get(LoginSession, login_id).revoked_at is not None
        records = session.scalars(select(IdempotencyRecord)).all()
        assert len(records) == 2
        assert len({record.path for record in records}) == 2


def test_same_key_and_path_are_isolated_by_principal(api_case, contracts, pack):
    other = _make_case(api_case.factory, contracts, pack)
    first = api_case.create(key="shared-principal-key")
    second = other.create(key="shared-principal-key")
    assert first["sessionId"] != second["sessionId"]
    assert _count(api_case, IdempotencyRecord) == 2


@pytest.mark.parametrize("resource", ["invalid-uuid", "x" * 300])
def test_invalid_resource_cannot_overflow_receipt_path(api_case, resource):
    response = api_case.request("POST", f"/api/v1/sessions/{resource}/abandon", revision=1)
    assert response.status_code == 404
    assert _count(api_case, IdempotencyRecord) == 0


def test_csrf_refresh_reuses_active_login_with_principal_first_auth_helper(api_case):
    with api_case.client() as client:
        response = client.get("/api/v1/auth/csrf")
    assert response.status_code == 200, response.text
    assert _count(api_case, LoginSession) == _count(api_case, Principal) == 1


# ---------------------------------------------------------------------------
# 真实 PostgreSQL：由主代理在独立测试库运行，本模块不启动/创建数据库服务。
# ---------------------------------------------------------------------------


def _wait_for_blocker(engine, backend_pid):
    deadline = time.monotonic() + 10
    with engine.connect() as connection:
        while time.monotonic() < deadline:
            blockers = connection.scalar(
                text("SELECT pg_blocking_pids(:pid)"), {"pid": backend_pid}
            )
            if blockers:
                return
            time.sleep(0.02)
    pytest.fail("竞争事务没有在 PostgreSQL 内形成等待，不能视为并发回归")


@pytest.mark.postgres
@pytest.mark.parametrize("outcome", ["commit", "rollback", "conflict", "expired"])
def test_pg_unique_scope_serializes_before_business_and_replays(pg_api_case, outcome):
    case = pg_api_case
    engine = case.factory.kw["bind"]
    digest = hashlib.sha256(b"first").hexdigest()
    contender_digest = hashlib.sha256(b"changed").hexdigest() if outcome == "conflict" else digest
    args = dict(
        principal_id=case.principal_id, method="POST", path="/api/v1/concurrent-scope",
        key="unique-conflict-key", digest=digest,
    )
    if outcome == "expired":
        with case.factory() as session:
            session.add(IdempotencyRecord(
                principal_id=case.principal_id, method=args["method"], path=args["path"],
                idempotency_key=args["key"], request_digest="old", response_status=200,
                response_body={"old": True}, expires_at=utcnow() - timedelta(seconds=1),
            ))
            session.commit()
    contender_ready = threading.Event()
    start_contender = threading.Event()
    contender_pid = []

    def contender():
        with case.factory() as session:
            contender_pid.append(session.scalar(text("SELECT pg_backend_pid()")))
            contender_ready.set()
            assert start_contender.wait(30), "首个事务没有发出竞争信号"
            try:
                record, replay = claim_receipt(session, **{**args, "digest": contender_digest})
            except ApiError as exc:
                return exc.code.value
            if replay is not None:
                return replay.body
            # 胜者回滚，竞争者接管并且只执行一次业务。
            row = session.get(Principal, case.principal_id)
            row.revision += 1
            record.response_status = 200
            record.response_body = {"winner": "contender"}
            record.expires_at = utcnow() + IDEMPOTENCY_TTL
            session.commit()
            return b"took-over"

    baseline_revision = None
    with case.factory() as first, ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(contender)
        try:
            # 先完成竞争连接的建连握手，再持有首事务的业务锁；建连耗时不是
            # 幂等锁等待。竞争是否真实发生仍由 pg_blocking_pids 单独证明。
            if not contender_ready.wait(30):
                if future.done():
                    future.result()  # 保留实际建连异常，而不是只报 Event 超时。
                pytest.fail("竞争连接未就绪")
            record, replay = claim_receipt(first, **args)
            assert replay is None
            principal = first.get(Principal, case.principal_id)
            baseline_revision = principal.revision
            principal.revision += 1
            first.flush()
            start_contender.set()
            _wait_for_blocker(engine, contender_pid[0])
            assert not future.done()
            if outcome == "rollback":
                first.rollback()
            else:
                record.response_status = 200
                record.response_body = {"winner": "first"}
                record.expires_at = utcnow() + IDEMPOTENCY_TTL
                first.commit()
        finally:
            first.rollback()  # 断言失败也必须放开锁，让后台连接正常退出。
            start_contender.set()
        result = future.result(timeout=10)
    assert result == (
        b"took-over" if outcome == "rollback" else
        "IDEMPOTENCY_CONFLICT" if outcome == "conflict" else b'{"winner":"first"}'
    )
    with case.factory() as session:
        assert session.get(Principal, case.principal_id).revision == baseline_revision + 1
        assert session.scalar(select(func.count()).select_from(IdempotencyRecord)) == 1


@pytest.mark.postgres
@pytest.mark.parametrize("mode", ["replay", "conflict", "stale-key"])
def test_pg_overlapping_http_turn_requests_serialize_and_mutate_once(
    pg_api_case, monkeypatch, mode
):
    case = pg_api_case
    created = case.create()
    path = f"/api/v1/sessions/{created['sessionId']}/turns"
    entered_business = threading.Event()
    release_first = threading.Event()
    second_waiting_on_principal = threading.Event()
    second_backend_pid = []
    original = training.create_text_turn
    engine = case.factory.kw["bind"]

    def paused_mutation(*args, **kwargs):
        result = original(*args, **kwargs)
        entered_business.set()
        assert release_first.wait(30), "未及时释放首个请求的业务事务"
        return result

    def observe_second_principal(_conn, _cursor, statement, _parameters, _context, _many):
        if entered_business.is_set() and "FROM principals" in statement and "FOR UPDATE" in statement:
            second_backend_pid.append(_conn.scalar(text("SELECT pg_backend_pid()")))
            second_waiting_on_principal.set()

    monkeypatch.setattr(training, "create_text_turn", paused_mutation)
    event.listen(engine, "before_cursor_execute", observe_second_principal)
    body = {"modality": "text", "text": "并发作答。"}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(case.request, "POST", path, body=body, revision=1)
        try:
            assert entered_business.wait(10)
            second = pool.submit(
                case.request, "POST", path,
                body={**body, "text": "不同作答。"} if mode == "conflict" else body,
                key="second-key" if mode == "stale-key" else "idem-regression-key",
                revision=1,
            )
            assert second_waiting_on_principal.wait(10)
            _wait_for_blocker(engine, second_backend_pid[0])
            assert not second.done()
        finally:
            release_first.set()
            event.remove(engine, "before_cursor_execute", observe_second_principal)
        first_response, second_response = first.result(timeout=10), second.result(timeout=10)
    assert first_response.status_code == 202, first_response.text
    if mode == "replay":
        assert second_response.status_code == 202, second_response.text
        # JSONB 会重排对象键；契约要求完整资源回执相同，不固定 JSON 字段序。
        assert second_response.json() == first_response.json()
    else:
        assert second_response.status_code == (409 if mode == "conflict" else 412)
        assert second_response.json()["code"] == (
            "IDEMPOTENCY_CONFLICT" if mode == "conflict" else "STALE_REVISION"
        )
    assert _count(case, Turn) == _count(case, Utterance) == _count(case, Job) == 1
    with case.factory() as session:
        row = session.get(TrainingSession, uuid.UUID(created["sessionId"]))
        assert row.revision == 2
        assert session.scalar(select(func.count()).select_from(IdempotencyRecord)) == 2
