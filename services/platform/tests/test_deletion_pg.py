"""删除受理后的 API 隐藏、调用前租约失效与业务写入保护（真实 PostgreSQL）。

仅验证活跃数据库中的逻辑删除与隐私请求记录，不执行物理 purge；
不覆盖供应商调用中的交错、备份恢复或删除水位回放。
"""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

pytestmark = pytest.mark.postgres

PASSWORD = "{{SECRET_pz1sv5as}}"
RELEASE_ID = "4a2e8c1d-7b3f-4e9a-8c5d-1f2e3d4c5b6a"


@pytest.fixture()
def app(http_app, http_seeded):
    return http_app


@pytest.fixture()
def client(http_client, http_seeded):
    """每例新建 TestClient（隔离 cookie jar）。"""
    return http_client


@pytest.fixture()
def clean(http_clean, http_seeded):
    """每例前后清业务表。"""
    yield

ANSWER = (
    "王经理您好，这次试用交付预计晚两天，先跟您说清楚影响：核心流程联调还差两天，"
    "原定周四的完整验收要顺延，您这边的验收排期需要相应调整。"
)


def _csrf(client: TestClient) -> str:
    response = client.get("/api/v1/auth/csrf")
    assert response.status_code == 200, response.text
    return response.json()["csrfToken"]


def _setup(client: TestClient, handle: str) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={"handle": handle, "password": PASSWORD},
        headers={"Idempotency-Key": f"reg-{handle}-{uuid.uuid4().hex[:6]}"},
    )
    assert response.status_code == 201, response.text
    for purpose in ("training_notice", "text_egress"):
        granted = client.put(
            f"/api/v1/me/consents/{purpose}",
            json={"granted": True, "noticeVersion": "1.0.0"},
            headers={"Idempotency-Key": f"consent-{purpose}-{uuid.uuid4().hex[:6]}"},
        )
        assert granted.status_code == 200, granted.text


def _new_session(client: TestClient) -> dict:
    csrf = _csrf(client)
    response = client.post(
        "/api/v1/sessions",
        json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": f"sess-{uuid.uuid4().hex[:8]}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _create_turn(client: TestClient, session_id: str, revision: int) -> dict:
    csrf = _csrf(client)
    response = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "text", "text": ANSWER},
        headers={
            "X-CSRF-Token": csrf,
            "Idempotency-Key": f"turn-{uuid.uuid4().hex[:8]}",
            "If-Match": f'"{revision}"',
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


def _delete_session(client: TestClient, session_id: str) -> int:
    current = client.get(f"/api/v1/sessions/{session_id}").json()
    csrf = _csrf(client)
    response = client.request(
        "DELETE",
        f"/api/v1/sessions/{session_id}",
        headers={
            "X-CSRF-Token": csrf,
            "Idempotency-Key": f"del-{uuid.uuid4().hex[:8]}",
            "If-Match": f'"{current["revision"]}"',
        },
    )
    return response.status_code


# ---------------------------------------------------------------------------


class TestDeleteSession:
    def test_delete_hides_session_and_cancels_jobs(self, client, clean, app, pg_engine):
        _setup(client, "del-session")
        session = _new_session(client)
        session_id = session["sessionId"]
        turn = _create_turn(client, session_id, session["revision"])

        assert _delete_session(client, session_id) == 202

        # 立即从普通 API 隐藏
        assert client.get(f"/api/v1/sessions/{session_id}").status_code == 404
        assert (
            client.get(f"/api/v1/sessions/{session_id}/turns/{turn['turnId']}").status_code
            == 404
        )
        assert client.get(f"/api/v1/sessions/{session_id}/report").status_code == 404

        # 未发布作业被取消（不再有可认领的活跃作业）
        with pg_engine.connect() as conn:
            active = conn.execute(
                text(
                    "select count(*) from jobs where target_kind = 'training_session' "
                    "and target_id = :sid and state in ('pending', 'leased')"
                ),
                {"sid": session_id},
            ).scalar()
            cancelled = conn.execute(
                text(
                    "select count(*) from jobs where target_kind = 'training_session' "
                    "and target_id = :sid and state = 'cancelled'"
                ),
                {"sid": session_id},
            ).scalar()
        assert int(active) == 0, "删除后不应再有可认领作业"
        assert int(cancelled) >= 1, "未发布作业应被取消"

        # 历史列表也不再出现
        history = client.get("/api/v1/sessions").json()
        assert all(item["sessionId"] != session_id for item in history["items"])


class TestDeleteAccount:
    def test_delete_me_leaves_deletion_watermark(self, client, clean, app, pg_engine):
        """账号删除立即禁用主体，并留下待处理的账号级隐私请求记录。"""
        _setup(client, "del-account")
        session = _new_session(client)
        session_id = session["sessionId"]

        response = client.request("DELETE", "/api/v1/me", headers={"Idempotency-Key": "del-me-1"})
        assert response.status_code == 202
        assert response.json()["state"] == "DELETING"

        # 令牌撤销 → 401；已删除会话不可见
        assert client.get("/api/v1/me").status_code == 401
        assert client.get(f"/api/v1/sessions/{session_id}").status_code == 401

        with pg_engine.connect() as conn:
            request_row = conn.execute(
                text(
                    "select kind, status, requested_at from privacy_requests "
                    "order by requested_at desc limit 1"
                ),
            ).first()
            hidden = conn.execute(
                text(
                    "select count(*) from principals where id = ("
                    "  select principal_id from privacy_requests order by requested_at desc limit 1"
                    ") and disabled_at is not null"
                ),
            ).scalar()
        assert request_row is not None, "删除必须留下可追踪的后台隐私请求"
        assert request_row[0] == "account_deletion"
        assert request_row[1] in {"pending", "in_progress"}
        assert int(hidden) == 1, "账号删除应立即把主体置为 disabled（隐藏）"

        # 账号级删除是**异步**的（契约：202 + DELETING，活跃存储清除目标 ≤24h）：
        # 行的物理清除由后台作业完成，这里只验证「API 已不可见」。
        assert client.get("/api/v1/me").status_code == 401
        assert client.get("/api/v1/sessions").status_code == 401


class TestDeleteRace:
    def test_late_actor_write_back_is_rejected_after_delete(self, client, clean, app, pg_engine):
        """删除竞态：轮次还在 ROLE_PENDING 时删会话，晚到的扮演结果不许发布。

        处理器必须在业务写入事务内拒绝失效租约；队列 complete 另行拒绝写回。
        """
        from career_sim.jobs.lease import LeaseLostError
        from career_sim.jobs.queue import JobQueue
        from career_sim.jobs.worker import JobContext
        from career_sim.providers.mock import MockActorProvider
        from career_sim.worker.handlers import ActorTurnHandler

        _setup(client, "del-race")
        session = _new_session(client)
        session_id = session["sessionId"]
        _create_turn(client, session_id, session["revision"])

        # 先抢占作业租约（模拟 Worker 正在调用供应商）
        factory = app.state.session_factory
        queue = JobQueue(factory)
        claimed = queue.claim(["training.actor_turn"], "qa-race", batch=1)
        assert claimed, "应当能认领到扮演作业"
        leased = claimed[0]

        # 作业在外部执行期间，用户删除了会话
        assert _delete_session(client, session_id) == 202

        # 迟到结果按真实路径写回 → 必须被拒
        handler = ActorTurnHandler(factory, MockActorProvider())
        context = JobContext(job=leased.job, lease_token=leased.lease_token, queue=queue)
        with pytest.raises(LeaseLostError):
            handler(context)
        with pytest.raises(LeaseLostError):
            queue.complete(leased.job.id, leased.lease_token, result={"late": True})

        with pg_engine.connect() as conn:
            job_state = conn.execute(
                text("select state from jobs where id = :jid"), {"jid": leased.job.id}
            ).scalar()
            reports = conn.execute(
                text("select count(*) from reports where session_id = :sid"),
                {"sid": session_id},
            ).scalar()
        assert job_state == "cancelled", f"删除后作业应保持取消态，实际 {job_state}"
        assert int(reports) == 0

    def test_expired_lease_write_back_is_rejected(self, client, clean, app, pg_engine):
        """租约过期后写回被拒（队列层已覆盖，这里验证端到端不污染会话）。"""
        from datetime import UTC, datetime

        from career_sim.jobs.lease import LeaseLostError
        from career_sim.jobs.queue import JobQueue
        _setup(client, "lease-race")
        session = _new_session(client)
        session_id = session["sessionId"]
        _create_turn(client, session_id, session["revision"])

        factory = app.state.session_factory
        queue = JobQueue(factory)
        claimed = queue.claim(["training.actor_turn"], "qa-lease", batch=1)
        assert claimed

        # 把租约改到过去（模拟 Worker 卡死、租约过期）
        with factory() as db:
            db.execute(
                text("update jobs set lease_until = :past where id = :jid"),
                {"past": datetime(2020, 1, 1, tzinfo=UTC), "jid": claimed[0].job.id},
            )
            db.commit()

        from career_sim.jobs.worker import JobContext
        from career_sim.providers.mock import MockActorProvider
        from career_sim.worker.handlers import ActorTurnHandler

        actor = MockActorProvider()
        handler = ActorTurnHandler(factory, actor)
        context = JobContext(
            job=claimed[0].job, lease_token=claimed[0].lease_token, queue=queue
        )
        with pytest.raises(LeaseLostError):
            handler(context)
        assert actor.calls == [], "失效租约不能再发起供应商请求"

        # 过期租约的队列写回同样必须被拒。
        with pytest.raises(LeaseLostError):
            queue.complete(
                claimed[0].job.id,
                claimed[0].lease_token,
                result={"late": True},
            )

        # 会话仍在，轮次未被迟到结果推进
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["state"] == "OPEN"
        assert detail["progress"]["completedTurns"] == 0
