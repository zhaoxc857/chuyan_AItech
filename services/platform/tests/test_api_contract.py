"""HTTP 契约测试（真实 PostgreSQL + TestClient）。

覆盖 t4 的验收项：

- **状态机每条主要分支**：创建 → 文字轮次 → 提交 → 放弃 → 删除；
- **跨主体访问一律 404**（不暴露对象存在）；
- **同键重放返回原回执、不同载荷 409 IDEMPOTENCY_CONFLICT**；
- **stale revision 412 / 缺头 428**；
- **未决轮次唯一**：有未决轮不得提交、不得开新一轮；
- **CSRF / 会话 cookie / 登录轮换**；
- 响应体对照 contracts 的 JSON Schema 校验。

CSRF 口径按契约：只有 ``/sessions/*`` 的写操作声明 ``CsrfHeader``；
``/auth/register|login|guest|logout``、``/me``、``/me/consents/{purpose}``
只声明 ``Idempotency-Key``。

夹具（t12 提速后）：``seeded`` 仍是模块级（建 schema + 灌发布包只做一次），
但 ``app``/``client``/``clean`` 改用 conftest 的 ``http_*`` 共用装置——
app 在模块内共享、引擎不再每例新建销毁，TestClient 仍每例新建以隔离 cookie。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT.parents[1] / "contracts"

PASSWORD = "correct-horse-battery-42"
RELEASE_ID = "4a2e8c1d-7b3f-4e9a-8c5d-1f2e3d4c5b6a"
NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


@pytest.fixture()
def app(http_app, http_seeded):
    """模块级共享的 app（conftest.http_app）。"""
    return http_app


@pytest.fixture()
def client(http_client, http_seeded):
    """每例新建 TestClient，隔离 cookie jar。

    显式依赖 ``http_seeded``：``http_client`` 不会传递请求它，少了这一句
    发布包根本没灌，用例会以 RELEASE_CHANGED 失败（真实踩到过）。
    """
    return http_client


@pytest.fixture()
def clean(http_clean, http_seeded):
    """每例前后清表（复用 session 级引擎）。"""
    yield


# ---------------------------------------------------------------------------
# 测试辅助
# ---------------------------------------------------------------------------


def _csrf(client: TestClient) -> str:
    response = client.get("/api/v1/auth/csrf")
    assert response.status_code == 200, response.text
    return response.json()["csrfToken"]


def _register(client: TestClient, handle: str) -> dict:
    """开放注册（契约不要求 CSRF，只要 Idempotency-Key）。"""
    response = client.post(
        "/api/v1/auth/register",
        json={"handle": handle, "password": PASSWORD},
        headers={"Idempotency-Key": f"reg-{handle}-{uuid.uuid4().hex[:6]}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _grant_consents(client: TestClient) -> None:
    for purpose in ("training_notice", "text_egress"):
        response = client.put(
            f"/api/v1/me/consents/{purpose}",
            json={"granted": True, "noticeVersion": "1.0.0"},
            headers={"Idempotency-Key": f"consent-{purpose}-{uuid.uuid4().hex[:6]}"},
        )
        assert response.status_code == 200, response.text


def _new_session(client: TestClient) -> dict:
    csrf = _csrf(client)
    response = client.post(
        "/api/v1/sessions",
        json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": f"sess-{uuid.uuid4().hex[:8]}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _turn(client: TestClient, session_id: str, revision: int, answer: str) -> dict:
    csrf = _csrf(client)
    response = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "text", "text": answer},
        headers={
            "X-CSRF-Token": csrf,
            "Idempotency-Key": f"turn-{uuid.uuid4().hex[:8]}",
            "If-Match": f'"{revision}"',
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


def _setup(client: TestClient, handle: str) -> None:
    _register(client, handle)
    _grant_consents(client)


def _run_worker_once(app, job_types: set[str]) -> int:
    """用 mock actor 跑一次 Worker，把 ROLE_PENDING 轮次推到 COMPLETE。"""
    from career_sim.jobs.queue import JobQueue
    from career_sim.jobs.worker import Worker
    from career_sim.providers.mock import MockActorProvider
    from career_sim.worker.handlers import ActorTurnHandler

    settings = app.state.settings
    factory = app.state.session_factory
    queue = JobQueue(factory)
    handler = ActorTurnHandler(factory, MockActorProvider())
    worker = Worker(settings, queue=queue, handlers={"training.actor_turn": handler})
    return worker.run_once()


# ---------------------------------------------------------------------------
# 认证 / 会话
# ---------------------------------------------------------------------------


class TestAuth:
    def test_csrf_issues_token_and_sets_cookies(self, client):
        response = client.get("/api/v1/auth/csrf")
        assert response.status_code == 200
        body = response.json()
        assert body["headerName"] == "X-CSRF-Token"
        assert len(body["csrfToken"]) >= 16
        assert "session" in response.cookies

    def test_register_creates_account(self, client, clean):
        first = _register(client, "intern-lin")
        assert first["kind"] == "account"
        assert first["state"] == "active"
        assert first["statusUrl"] == "/api/v1/me"
        assert first["revision"] >= 1

    def test_register_is_open_to_any_new_handle(self, client, clean):
        """开放注册：第二个不同账号名同样直接注册成功（账号名不重复即可）。"""
        _register(client, "user-one")
        second = _register(client, "user-two")
        assert second["kind"] == "account"
        assert second["handle"] == "user-two"

    def test_register_rejects_duplicate_handle(self, client, clean):
        _register(client, "dup-handle")
        response = client.post(
            "/api/v1/auth/register",
            json={"handle": "dup-handle", "password": PASSWORD},
            headers={"Idempotency-Key": "reg-dup-handle"},
        )
        assert response.status_code == 409
        assert response.json()["code"] == "HANDLE_TAKEN"

    def test_login_and_logout(self, client, clean):
        _register(client, "login-user")
        client.post("/api/v1/auth/logout", headers={"Idempotency-Key": "logout-first"})

        response = client.post(
            "/api/v1/auth/login",
            json={"handle": "login-user", "password": PASSWORD},
            headers={"Idempotency-Key": "login-1"},
        )
        assert response.status_code == 200
        assert response.json()["handle"] == "login-user"

        client.post("/api/v1/auth/logout", headers={"Idempotency-Key": "logout-second"})
        me = client.get("/api/v1/me")
        assert me.status_code == 401
        assert me.json()["code"] == "UNAUTHENTICATED"

    def test_login_failure_is_uniform(self, client, clean):
        _register(client, "known-user")
        response = client.post(
            "/api/v1/auth/login",
            json={"handle": "known-user", "password": "wrong-password-123"},
            headers={"Idempotency-Key": "login-bad-pw"},
        )
        assert response.status_code == 401
        assert response.json()["code"] == "INVALID_CREDENTIALS"

    def test_guest_session(self, client, clean):
        response = client.post(
            "/api/v1/auth/guest",
            json={"displayAlias": "访客小明"},
            headers={"Idempotency-Key": "guest-alias-1"},
        )
        assert response.status_code == 201
        assert response.json()["kind"] == "guest"
        assert response.json()["handle"] == "访客小明"

    def test_write_without_csrf_is_rejected(self, client, clean):
        """训练资源写操作缺 CSRF → 403（契约要求 X-CSRF-Token）。"""
        _setup(client, "no-csrf-user")
        response = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={"Idempotency-Key": "no-csrf-key"},
        )
        assert response.status_code == 403
        assert response.json()["code"] == "CSRF_TOKEN_INVALID"

    def test_write_with_stale_csrf_is_rejected(self, client, clean):
        """登录轮换后旧 CSRF token 失效（绑定的是旧会话令牌）。"""
        csrf = _csrf(client)
        _register(client, "rotate-user")
        response = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "stale-csrf-key"},
        )
        assert response.status_code == 403
        assert response.json()["code"] == "CSRF_TOKEN_INVALID"

    def test_write_without_idempotency_key_is_rejected(self, client, clean):
        _setup(client, "no-idem-user")
        csrf = _csrf(client)
        response = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={"X-CSRF-Token": csrf},
        )
        # 契约里没有 400：缺必需参数按 422（与 FastAPI 对缺失必需参数的行为一致）
        assert response.status_code == 422
        assert response.json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"

    def test_unauthenticated_is_401(self, client, clean):
        response = client.get("/api/v1/me")
        assert response.status_code == 401
        assert response.json()["code"] == "UNAUTHENTICATED"

    def test_every_error_status_is_declared_by_the_contract(self):
        """4xx 错误码映射到的状态必须在契约里被某个操作真实声明过。

        真实踩到过：曾有错误码映射到 400，而契约没有任何操作
        声明 400——register 只声明 409/422/429。这个测试把这类漂移挡住。

        只查 4xx：契约不枚举 5xx（docs/domain-and-api.md §4 另行规定
        「供应商不可用 → 503」），把它们纳入会让断言永远红。
        """
        contract = json.loads((CONTRACTS / "openapi" / "v1.json").read_text("utf-8"))
        declared: set[int] = set()
        for path_item in contract["paths"].values():
            for operation in path_item.values():
                declared.update(int(code) for code in operation.get("responses", {}))

        from career_sim.errors import ERROR_STATUS

        undeclared = {
            code.value: status
            for code, status in ERROR_STATUS.items()
            if 400 <= status < 500 and status not in declared
        }
        assert not undeclared, f"这些错误码映射到了契约未声明的 4xx 状态: {undeclared}"


# ---------------------------------------------------------------------------
# 本人信息 / 同意 / 删除
# ---------------------------------------------------------------------------


class TestMe:
    def test_me_and_consents(self, client, clean):
        _register(client, "me-user")
        me = client.get("/api/v1/me")
        assert me.status_code == 200
        body = me.json()
        assert body["kind"] == "account"
        assert {item["purpose"] for item in body["consents"]} == {
            "training_notice",
            "text_egress",
            "voice_asr_egress",
            "research_participation",
        }
        assert all(item["granted"] is False for item in body["consents"])
        assert body["retention"]["profileDays"] == 180
        assert body["retention"]["guestHours"] == 24
        assert body["deletion"]["requested"] is False

        _grant_consents(client)
        granted = {
            item["purpose"]: item for item in client.get("/api/v1/me").json()["consents"]
        }
        assert granted["training_notice"]["granted"] is True
        assert granted["text_egress"]["grantedAt"] is not None
        assert granted["voice_asr_egress"]["granted"] is False

    def test_consent_rejects_unknown_purpose(self, client, clean):
        _register(client, "bad-purpose")
        response = client.put(
            "/api/v1/me/consents/not_a_purpose",
            json={"granted": True, "noticeVersion": "1.0.0"},
            headers={"Idempotency-Key": "consent-bad-purpose"},
        )
        assert response.status_code == 422
        assert response.json()["code"] == "VALIDATION_FAILED"

    def test_delete_me_hides_everything(self, client, clean):
        _setup(client, "delete-user")
        session = _new_session(client)

        response = client.request(
            "DELETE",
            "/api/v1/me",
            headers={"Idempotency-Key": "delete-me-1"},
        )
        assert response.status_code == 202
        assert response.json()["state"] == "DELETING"

        # 令牌已撤销 → 401
        assert client.get("/api/v1/me").status_code == 401
        # 已删除会话不可见
        assert client.get(f"/api/v1/sessions/{session['sessionId']}").status_code == 401


# ---------------------------------------------------------------------------
# 目录
# ---------------------------------------------------------------------------


class TestCatalog:
    def test_list_scenarios_only_published(self, client, clean):
        response = client.get("/api/v1/scenarios")
        assert response.status_code == 200
        items = response.json()["items"]
        assert items, "C01 应该已发布"
        item = items[0]
        assert item["scenarioStableKey"] == "c01"
        assert item["releaseId"] == RELEASE_ID
        assert "hiddenReferences" not in json.dumps(item)

    def test_scenario_detail_hides_hidden_references(self, client, clean):
        response = client.get("/api/v1/scenarios/c01")
        assert response.status_code == 200
        blob = json.dumps(response.json())
        for phrase in ("hiddenReferences", "评分参考", "mock-judge", "argon2"):
            assert phrase not in blob, f"目录详情泄露了 {phrase}"
        assert response.json()["maxCompletedTurns"] == 8

    def test_unknown_scenario_is_404(self, client, clean):
        response = client.get("/api/v1/scenarios/nope")
        assert response.status_code == 404
        assert response.json()["code"] == "RESOURCE_NOT_FOUND"


# ---------------------------------------------------------------------------
# 训练：状态机主分支
# ---------------------------------------------------------------------------


class TestTraining:
    def test_create_session_requires_consent(self, client, clean):
        _register(client, "no-consent")
        csrf = _csrf(client)
        response = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "sess-no-consent"},
        )
        assert response.status_code == 403
        assert response.json()["code"] == "CONSENT_REQUIRED"

    def test_create_session_rejects_wrong_release(self, client, clean):
        _setup(client, "wrong-release")
        csrf = _csrf(client)
        response = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": str(uuid.uuid4()), "modality": "text"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "sess-wrong-release"},
        )
        assert response.status_code == 409
        assert response.json()["code"] == "RELEASE_CHANGED"

    def test_full_state_machine_path(self, client, clean, app):
        """创建 → 轮次 →（Worker 扮演）→ 提交 的完整主干路径。"""
        _setup(client, "fsm-user")
        session = _new_session(client)
        session_id = session["sessionId"]
        assert session["state"] == "OPEN"
        assert session["revision"] == 1
        assert session["phaseCode"] == "impact_ack"
        assert "create_turn" in session["allowedActions"]
        assert "submit" not in session["allowedActions"]  # 还没有已完成轮次

        turn = _turn(
            client,
            session_id,
            session["revision"],
            "王经理，耽误您几分钟。这次试用交付预计晚两天，影响主要是您原定周四的验收安排。",
        )
        assert turn["state"] == "ROLE_PENDING"
        assert turn["ordinal"] == 1

        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["revision"] == 2
        # 未决轮次存在 → 不得提交（契约不变量 3）
        assert detail["progress"]["pendingTurn"]["turnId"] == turn["turnId"]
        assert "submit" not in detail["allowedActions"]

        # Worker 跑完扮演作业后轮次才完成，提交才开放
        _run_worker_once(app, {"training.actor_turn"})
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["progress"]["completedTurns"] == 1
        assert detail["progress"]["pendingTurn"] is None
        assert "submit" in detail["allowedActions"]

        csrf = _csrf(client)
        submit = client.post(
            f"/api/v1/sessions/{session_id}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"submit-{session_id}",
                "If-Match": f'"{detail["revision"]}"',
            },
        )
        assert submit.status_code == 202, submit.text
        assert submit.json()["state"] == "SUBMITTED"
        assert submit.json()["snapshotId"]

    def test_submit_requires_min_completed_turns(self, client, clean):
        _setup(client, "empty-submit")
        session = _new_session(client)
        csrf = _csrf(client)
        response = client.post(
            f"/api/v1/sessions/{session['sessionId']}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "submit-empty",
                "If-Match": f'"{session["revision"]}"',
            },
        )
        assert response.status_code == 409
        assert response.json()["code"] == "SUBMIT_NOT_ALLOWED"

    def test_turn_after_submit_is_rejected(self, client, clean, app):
        _setup(client, "after-submit")
        session = _new_session(client)
        _turn(
            client,
            session["sessionId"],
            session["revision"],
            "王经理，耽误您几分钟。这次试用交付预计晚两天。",
        )
        # 先把扮演作业跑完，轮次才 COMPLETE，提交才不被未决轮次挡住
        assert _run_worker_once(app, {"training.actor_turn"}) == 1

        detail = client.get(f"/api/v1/sessions/{session['sessionId']}").json()
        csrf = _csrf(client)
        submit = client.post(
            f"/api/v1/sessions/{session['sessionId']}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"submit-{session['sessionId']}",
                "If-Match": f'"{detail["revision"]}"',
            },
        )
        assert submit.status_code == 202

        csrf2 = _csrf(client)
        blocked = client.post(
            f"/api/v1/sessions/{session['sessionId']}/turns",
            json={"modality": "text", "text": "提交后再说一句。"},
            headers={
                "X-CSRF-Token": csrf2,
                "Idempotency-Key": "turn-after-submit",
                "If-Match": f'"{submit.json()["revision"]}"',
            },
        )
        assert blocked.status_code == 409
        assert blocked.json()["code"] == "SESSION_NOT_OPEN"

    def test_abandon_and_delete(self, client, clean):
        _setup(client, "abandon-user")
        session = _new_session(client)
        sid = session["sessionId"]

        csrf = _csrf(client)
        abandon = client.post(
            f"/api/v1/sessions/{sid}/abandon",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "abandon-1",
                "If-Match": f'"{session["revision"]}"',
            },
        )
        assert abandon.status_code == 204
        detail = client.get(f"/api/v1/sessions/{sid}").json()
        assert detail["state"] == "ABANDONED"
        assert "abandon" not in detail["allowedActions"]

        csrf2 = _csrf(client)
        delete = client.request(
            "DELETE",
            f"/api/v1/sessions/{sid}",
            headers={
                "X-CSRF-Token": csrf2,
                "Idempotency-Key": "delete-session-1",
                "If-Match": f'"{detail["revision"]}"',
            },
        )
        assert delete.status_code == 202
        assert client.get(f"/api/v1/sessions/{sid}").status_code == 404

    def test_retry_score_only_when_score_failed(self, client, clean):
        _setup(client, "retry-user")
        session = _new_session(client)
        csrf = _csrf(client)
        response = client.post(
            f"/api/v1/sessions/{session['sessionId']}/retry-score",
            headers={
                "X-CSRF-Token": csrf,
                # Idempotency-Key 至少 8 字符（"retry-1" 只有 7 个，会先被 422 挡下）
                "Idempotency-Key": "retry-score-1",
                "If-Match": f'"{session["revision"]}"',
            },
        )
        assert response.status_code == 409
        assert response.json()["code"] == "SESSION_NOT_OPEN"


# ---------------------------------------------------------------------------
# 并发 / 幂等 / 版本
# ---------------------------------------------------------------------------


def test_training_home_only_returns_latest_updated_session_per_group(client, clean):
    _setup(client, "home-user")
    first = _new_session(client)
    second = _new_session(client)
    _turn(client, first["sessionId"], first["revision"], "我会先核对当前任务目标。")

    history = client.get("/api/v1/sessions").json()
    assert [row["sessionId"] for row in history["items"]] == [
        first["sessionId"], second["sessionId"]
    ]
    summary = client.get("/api/v1/sessions?view=training")
    assert summary.status_code == 200
    assert summary.json() == {"items": [history["items"][0]], "nextCursor": None}

    _setup(client, "other-home-user")
    assert client.get("/api/v1/sessions?view=training").json() == {
        "items": [], "nextCursor": None
    }


class TestConcurrency:
    def test_cross_principal_is_404(self, client, clean):
        """跨主体访问一律 404，不暴露对象存在。

        入侵者用访客会话：与账号主体互相不可见。
        """
        _setup(client, "owner-a")
        session_a = _new_session(client)

        guest = client.post(
            "/api/v1/auth/guest",
            json={"displayAlias": "访客入侵者"},
            headers={"Idempotency-Key": "guest-intruder-1"},
        )
        assert guest.status_code == 201

        response = client.get(f"/api/v1/sessions/{session_a['sessionId']}")
        assert response.status_code == 404
        assert response.json()["code"] == "RESOURCE_NOT_FOUND"

        csrf = _csrf(client)
        blocked = client.post(
            f"/api/v1/sessions/{session_a['sessionId']}/turns",
            json={"modality": "text", "text": "越权作答。"},
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "cross-turn",
                "If-Match": '"1"',
            },
        )
        assert blocked.status_code == 404

    def test_idempotent_replay_returns_original_receipt(self, client, clean):
        _setup(client, "idem-user")
        key = "idem-session-key-001"
        payload = {"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"}
        csrf = _csrf(client)
        headers = {"X-CSRF-Token": csrf, "Idempotency-Key": key}

        first = client.post("/api/v1/sessions", json=payload, headers=headers)
        assert first.status_code == 201
        second = client.post("/api/v1/sessions", json=payload, headers=headers)
        assert second.status_code == 201
        assert second.json() == first.json()
        assert first.json()["sessionId"] == second.json()["sessionId"]

        # 库里只有一个会话
        listing = client.get("/api/v1/sessions").json()
        assert len(listing["items"]) == 1

    def test_same_key_different_payload_is_409(self, client, clean):
        _setup(client, "conflict-user")
        csrf = _csrf(client)
        headers = {"X-CSRF-Token": csrf, "Idempotency-Key": "conflict-key-001"}

        first = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers=headers,
        )
        assert first.status_code == 201

        second = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "voice"},
            headers=headers,
        )
        assert second.status_code == 409
        assert second.json()["code"] == "IDEMPOTENCY_CONFLICT"

    def test_stale_revision_is_412(self, client, clean):
        _setup(client, "stale-user")
        session = _new_session(client)
        csrf = _csrf(client)
        response = client.post(
            f"/api/v1/sessions/{session['sessionId']}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "stale-submit",
                "If-Match": '"99"',
            },
        )
        assert response.status_code == 412
        assert response.json()["code"] == "STALE_REVISION"

    def test_missing_if_match_is_428(self, client, clean):
        _setup(client, "no-if-match")
        session = _new_session(client)
        csrf = _csrf(client)
        response = client.post(
            f"/api/v1/sessions/{session['sessionId']}/submit",
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "no-if-match-submit"},
        )
        assert response.status_code == 428
        assert response.json()["code"] == "IF_MATCH_REQUIRED"

    def test_one_pending_turn_blocks_new_turn_and_submit(self, client, clean):
        """单轮串行：有未决轮次不得开新一轮，也不得提交。"""
        _setup(client, "pending-user")
        session = _new_session(client)
        sid = session["sessionId"]
        _turn(client, sid, session["revision"], "第一轮作答。")

        # 用**实际** revision，不写死 "2"：将来任何有意义的状态变更都会递增它，
        # 写死会让这条断言在无关改动后莫名其妙地 412。
        current = client.get(f"/api/v1/sessions/{sid}").json()["revision"]

        csrf = _csrf(client)
        second = client.post(
            f"/api/v1/sessions/{sid}/turns",
            json={"modality": "text", "text": "第二轮作答。"},
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "second-turn",
                "If-Match": f'"{current}"',
            },
        )
        assert second.status_code == 409
        assert second.json()["code"] == "TURN_PENDING"

        submit = client.post(
            f"/api/v1/sessions/{sid}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "pending-submit",
                "If-Match": f'"{current}"',
            },
        )
        assert submit.status_code == 409
        assert submit.json()["code"] == "TURN_PENDING"

    def test_text_over_limit_is_422(self, client, clean):
        """超过 1,500 码点被请求体 Schema 挡下（契约 maxLength: 1500）。

        注意错误码是 ``VALIDATION_FAILED`` 而不是 ``TEXT_TOO_LONG``：
        Pydantic 的 ``max_length`` 在进入用例之前就拒了。用例里那道
        ``TEXT_TOO_LONG`` 是兜底（例如从其他入口进来的超长文本）。
        """
        _setup(client, "long-text")
        session = _new_session(client)
        csrf = _csrf(client)
        response = client.post(
            f"/api/v1/sessions/{session['sessionId']}/turns",
            json={"modality": "text", "text": "长" * 1501},
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "long-text-turn",
                "If-Match": f'"{session["revision"]}"',
            },
        )
        assert response.status_code == 422
        assert response.json()["code"] == "VALIDATION_FAILED"

    def test_text_at_limit_is_accepted(self, client, clean, app):
        """正好 1,500 码点应被接受。"""
        _setup(client, "exact-limit")
        session = _new_session(client)
        csrf = _csrf(client)
        response = client.post(
            f"/api/v1/sessions/{session['sessionId']}/turns",
            json={"modality": "text", "text": "字" * 1500},
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "exact-limit-turn",
                "If-Match": f'"{session["revision"]}"',
            },
        )
        assert response.status_code == 202, response.text

    def test_progress_endpoint_is_schema_valid(self, client, clean):
        _setup(client, "progress-user")
        response = client.get("/api/v1/me/progress")
        assert response.status_code == 200
        body = response.json()
        assert body["series"] == []
        assert body["baseline"] is None
        assert body["recommendations"]
        assert body["notice"]


# ---------------------------------------------------------------------------
# 响应体对照 JSON Schema
# ---------------------------------------------------------------------------


def _schema_errors(instance: dict, schema_name: str) -> list[str]:
    from career_sim.content.minischema import SchemaRegistry, SchemaValidator

    registry = SchemaRegistry(CONTRACTS / "schemas")
    document, node_dir = registry.load(schema_name)
    validator = SchemaValidator(document, schema_dir=node_dir, registry=registry)
    return validator.validate(instance)


class TestContractShapes:
    def test_session_detail_matches_schema(self, client, clean):
        _setup(client, "shape-user")
        session = _new_session(client)
        errors = _schema_errors(session, "api-session.schema.json")
        assert errors == [], errors

    def test_auth_session_matches_openapi_shape(self, client, clean):
        body = _register(client, "shape-auth")
        assert set(body) >= {"id", "kind", "handle", "state", "statusUrl"}
        assert body["state"] == "active"
