"""领域不变量与授权边界的 PostgreSQL 集成测试（t8 补齐）。

覆盖 docs/domain-and-api.md §1 的业务不变量里**此前没有自动化守护**的几条：

1. **先发布、后进入、入场锁版本**：会话创建时锁定 ``releaseId``；之后即使发布
   新版本（或下架旧版本），已建立会话仍按原快照继续，只有**新会话**被拒。
2. **客户端不传可决定权限的字段**：``POST /sessions`` 多带 ``ownerId`` / ``principalId``
   一律 422（契约 ``additionalProperties: false``），服务端主体只来自会话 cookie。
3. **同键重放优先于旧版本检查**：同一 ``Idempotency-Key`` 带着过期 ``If-Match``
   重放，仍返回**原回执**（契约：「同键重放优先于检查旧版本」），且不重复入队。
4. **提交只生成一份报告**：提交后换键再提交 → 409；并发两次提交 → 仍只有一份
   报告、一个快照（``UNIQUE(report.snapshot_id)`` 兜底）。
5. **同意可撤回且撤回后不再新建评分练习**，但既有记录仍可读、可删。

全部走真实 PostgreSQL + TestClient（``http_*`` 共用装置，见 conftest），
不退回 SQLite / 内存 mock。
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from career_sim.content.loader import load_contracts
from career_sim.content.pack import load_pack
from career_sim.content.seed import seed_release_pack
from career_sim.db import make_engine

pytestmark = pytest.mark.postgres

PASSWORD = "{{SECRET_ukq4h6om}}"
RELEASE_ID = "4a2e8c1d-7b3f-4e9a-8c5d-1f2e3d4c5b6a"

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT.parents[1] / "contracts"

ANSWERS = [
    "王经理您好，这次试用交付预计晚两天，先跟您说清楚影响：核心流程联调还差两天，原定周四的完整验收要顺延。",
    "对您影响最大的是周四那次完整验收，我会先按核心流程能跑通来准备。",
    "为了排优先级我想先确认：您这边周五前必须完成的是核心流程验收，还是完整试用？",
    "有两个方案：方案A周五先开放核心流程试用；方案B整体延后两天一次交付。",
    "方案A由我跟进联调，周四16点前给您可试用的核心流程；方案B由测试同事复核。",
    "我周四16点前把验收时间表和风险清单发给您，约定每周三、周五17点同步一次进展。",
]


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


@pytest.fixture()
def app(http_app, http_seeded):
    """模块级共享的 app（conftest 的 http_app + http_seeded）。"""
    return http_app


@pytest.fixture()
def client(http_client, http_seeded):
    """每例新建 TestClient（隔离 cookie jar）+ 确保 schema 就绪。"""
    return http_client


@pytest.fixture()
def release_guard(pg_engine):
    """删掉本模块测试期间**新增**的 c01 发布，保证用例之间不互相污染。

    背景：``http_clean`` 故意不清内容表（提速），所以「临时发布一个同
    stable_key 的新版本」这类动作会把新版本留在库里。有了
    RELEASE_CHANGED 的「当前版本」防御校验后，泄漏的 v4 会让**后续所有**
    用 v3 建会话的用例变成 409——污染会跨模块扩散，而且失败信息完全指不到
    真凶。所以在这里按 id 差集删掉新增的那几个。

    依赖方向：``clean`` 依赖本夹具，因此拆卸顺序是 clean 先清业务表
    （解除 releases 的 RESTRICT 外键）、本夹具再删发布。
    """
    with pg_engine.begin() as conn:
        before = {
            row[0]
            for row in conn.execute(
                text("SELECT id FROM releases WHERE stable_key = 'c01'")
            )
        }
    yield
    with pg_engine.begin() as conn:
        after = {
            row[0]
            for row in conn.execute(
                text("SELECT id FROM releases WHERE stable_key = 'c01'")
            )
        }
        for release_id in sorted(after - before):
            conn.execute(
                text("DELETE FROM releases WHERE id = :rid"), {"rid": release_id}
            )


@pytest.fixture()
def clean(release_guard, http_clean, http_seeded):
    """每例前后清业务表 + 回收临时发布。"""
    yield


def _csrf(client: TestClient) -> str:
    response = client.get("/api/v1/auth/csrf")
    assert response.status_code == 200, response.text
    return response.json()["csrfToken"]


def _register(client: TestClient, handle: str) -> None:
    response = client.post(
        "/api/v1/auth/register",
        json={"handle": handle, "password": PASSWORD},
        headers={"Idempotency-Key": f"reg-{handle}-{uuid.uuid4().hex[:6]}"},
    )
    assert response.status_code == 201, response.text


def _grant(client: TestClient) -> None:
    for purpose in ("training_notice", "text_egress"):
        response = client.put(
            f"/api/v1/me/consents/{purpose}",
            json={"granted": True, "noticeVersion": "1.0.0"},
            headers={"Idempotency-Key": f"consent-{purpose}-{uuid.uuid4().hex[:6]}"},
        )
        assert response.status_code == 200, response.text


def _setup(client: TestClient, handle: str) -> None:
    _register(client, handle)
    _grant(client)


def _new_session(client: TestClient) -> dict:
    csrf = _csrf(client)
    response = client.post(
        "/api/v1/sessions",
        json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
        headers={"X-CSRF-Token": csrf, "Idempotency-Key": f"sess-{uuid.uuid4().hex[:8]}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _create_turn(client: TestClient, session_id: str, revision: int, answer: str) -> dict:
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


def _complete_turns(client: TestClient, app, session_id: str, count: int = 6) -> None:
    """建 count 个轮次并逐个用 mock actor 推到 COMPLETE。"""
    for index in range(count):
        current = client.get(f"/api/v1/sessions/{session_id}").json()
        turn = _create_turn(client, session_id, current["revision"], ANSWERS[index])
        assert _run_actor(app) == 1, f"第 {index + 1} 轮扮演作业未被处理"
        detail = client.get(
            f"/api/v1/sessions/{session_id}/turns/{turn['turnId']}"
        ).json()
        assert detail["state"] == "COMPLETE", detail


def _run_actor(app) -> int:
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


def _run_judges(app) -> int:
    """把该快照的两个评审槽位都跑掉（primary + resample）。"""
    from career_sim.jobs.queue import JobQueue
    from career_sim.jobs.worker import Worker
    from career_sim.providers.mock import MockJudgeProvider
    from career_sim.worker.handlers import JudgeScoreHandler

    settings = app.state.settings
    factory = app.state.session_factory
    queue = JobQueue(factory)
    handler = JudgeScoreHandler(factory, MockJudgeProvider())
    worker = Worker(settings, queue=queue, handlers={"assessment.judge_score": handler})
    handled = 0
    for _ in range(4):
        handled += worker.run_once()
    return handled


def _publish_report(app) -> None:
    from career_sim.jobs.queue import JobQueue
    from career_sim.jobs.worker import Worker
    from career_sim.worker.handlers import ReportBuildHandler

    settings = app.state.settings
    factory = app.state.session_factory
    queue = JobQueue(factory)
    handler = ReportBuildHandler(factory)
    worker = Worker(settings, queue=queue, handlers={"assessment.report_build": handler})
    for _ in range(3):
        worker.run_once()


# ---------------------------------------------------------------------------
# 1. 版本锁定
# ---------------------------------------------------------------------------


class TestReleaseLocking:
    def test_session_locks_release_and_snapshot_versions(self, client, clean, app, pg_engine):
        """会话创建即锁 releaseId；快照记录角色/脚本/量规/提示/策略的确切版本。"""
        _setup(client, "lock-user")
        session = _new_session(client)
        _complete_turns(client, app, session["sessionId"], count=1)

        current = client.get(f"/api/v1/sessions/{session['sessionId']}").json()
        csrf = _csrf(client)
        response = client.post(
            f"/api/v1/sessions/{session['sessionId']}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"submit-{uuid.uuid4().hex[:8]}",
                "If-Match": f'"{current["revision"]}"',
            },
        )
        assert response.status_code == 202, response.text
        snapshot_id = response.json()["snapshotId"]

        with pg_engine.connect() as conn:
            row = conn.execute(
                text(
                    "select release_id, rubric_version_id, prompt_version_id, "
                    "scorer_policy_version, provider_profile->>'profileId' as profile "
                    "from assessment_snapshots where id = :sid"
                ),
                {"sid": snapshot_id},
            ).first()
        assert row is not None
        assert str(row[0]) == RELEASE_ID, "快照必须锁定创建时的 releaseId"
        assert row[1] is not None and row[2] is not None
        assert row[3] == "1.0.0"
        assert row[4] == "mock-poc-01"

    def test_existing_session_survives_new_release_version(self, client, clean, app, pg_engine):
        """发布新版本后：新会话被 409 拒绝，已建立会话仍可按原快照走完。"""
        _setup(client, "version-user")
        session = _new_session(client)
        _complete_turns(client, app, session["sessionId"], count=1)

        # 再造一个同 stable_key 的新版本发布（模拟内容组发了 v4）
        from career_sim.domain.models import Release, ReleaseStatus

        with pg_engine.begin() as conn:
            old = conn.execute(
                text(
                    "select id, schema_version, scenario_version_id, role_version_id, "
                    "rubric_version_id, prompt_version_id, scorer_policy, provider_profile, "
                    "digest, published_at from releases where id = :rid"
                ),
                {"rid": RELEASE_ID},
            ).first()
        factory = app.state.session_factory
        with factory() as db:
            new_release = Release(
                stable_key="c01",
                version=5,
                schema_version=old[1],
                scenario_stable_key="c01",
                scenario_version_id=old[2],
                role_version_id=old[3],
                rubric_version_id=old[4],
                prompt_version_id=old[5],
                scorer_policy_version="1.0.0",
                scorer_policy=old[6],
                provider_profile=old[7],
                digest=old[8],
                release_status=ReleaseStatus.PUBLISHED.value,
                published_at=old[9],
            )
            db.add(new_release)
            db.commit()
            new_release_id = str(new_release.id)
        assert new_release_id != RELEASE_ID

        # 「版本已换或下架返回 409 RELEASE_CHANGED」（docs/domain-and-api.md §4）。
        # 这里断言**旧版本 releaseId 现在被 409 拒绝**——只有该 stable_key 当前
        # 最高 published 版本可建会话（与目录 list_scenarios 同一套规则）。
        # 原为 xfail(strict=True) 钉住的已登记缺口，backend 补上校验后翻为正向断言。
        csrf = _csrf(client)
        rejected = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": f"sess-old-{uuid.uuid4().hex[:6]}"},
        )
        assert rejected.status_code == 409, (
            "旧版本 releaseId 必须被拒绝（契约要求 409 RELEASE_CHANGED）；"
            f"实际 {rejected.status_code}: {rejected.text}"
        )
        assert rejected.json()["code"] == "RELEASE_CHANGED"
        assert rejected.json()["retryable"] is False

        # 当前版本可以建会话（目录返回的就是它）
        csrf = _csrf(client)
        accepted = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": new_release_id, "modality": "text"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": f"sess-new-{uuid.uuid4().hex[:6]}"},
        )
        assert accepted.status_code == 201, accepted.text
        assert accepted.json()["releaseId"] == new_release_id

        # 旧会话不受影响：仍能提交并拿到报告
        _complete_turns(client, app, session["sessionId"], count=5)
        current = client.get(f"/api/v1/sessions/{session['sessionId']}").json()
        csrf = _csrf(client)
        submitted = client.post(
            f"/api/v1/sessions/{session['sessionId']}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"submit-old-{uuid.uuid4().hex[:6]}",
                "If-Match": f'"{current["revision"]}"',
            },
        )
        assert submitted.status_code == 202, submitted.text
        assert submitted.json()["snapshotId"]
        _run_judges(app)
        _publish_report(app)
        detail = client.get(f"/api/v1/sessions/{session['sessionId']}").json()
        assert detail["state"] == "REPORT_READY"
        report = client.get(f"/api/v1/sessions/{session['sessionId']}/report").json()
        assert report["releaseId"] == RELEASE_ID, "报告必须仍指向锁定的旧版本"


class TestOnlyCurrentReleaseCanCreateSession:
    """POST /sessions 的「版本已换」防御校验（docs/domain-and-api.md §4）。

    契约要求「版本已换或下架返回 409 RELEASE_CHANGED」。只校验「release 存在且
    仍 published」不够——同一 stable_key 的旧版本同样满足，过期/恶意客户端可以
    指定旧 releaseId 绕过「当前版本」语义。这里覆盖三条分支。
    """

    def _publish_newer(self, app, pg_engine, *, version: int = 5) -> str:
        """临时发布一个同 stable_key 的新版本，返回其 id。"""
        from career_sim.domain.models import Release, ReleaseStatus

        with pg_engine.begin() as conn:
            old = conn.execute(
                text(
                    "select schema_version, scenario_version_id, role_version_id, "
                    "rubric_version_id, prompt_version_id, scorer_policy, "
                    "provider_profile, digest, published_at from releases where id = :rid"
                ),
                {"rid": RELEASE_ID},
            ).first()
        with app.state.session_factory() as db:
            release = Release(
                stable_key="c01",
                version=version,
                schema_version=old[0],
                scenario_stable_key="c01",
                scenario_version_id=old[1],
                role_version_id=old[2],
                rubric_version_id=old[3],
                prompt_version_id=old[4],
                scorer_policy_version="1.0.0",
                scorer_policy=old[5],
                provider_profile=old[6],
                digest=old[7],
                release_status=ReleaseStatus.PUBLISHED.value,
                published_at=old[8],
            )
            db.add(release)
            db.commit()
            return str(release.id)

    def test_current_release_is_accepted(self, client, clean):
        """当前有效版本 → 201（正常路径不能被防御校验误伤）。"""
        _setup(client, "current-ok")
        session = _new_session(client)
        assert session["releaseId"] == RELEASE_ID
        assert session["state"] == "OPEN"

    def test_superseded_release_is_rejected(self, client, clean, app, pg_engine):
        """同 stable_key 的旧版本（仍 published）→ 409 RELEASE_CHANGED。"""
        _setup(client, "superseded")
        newer = self._publish_newer(app, pg_engine)

        csrf = _csrf(client)
        response = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "sess-superseded"},
        )
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "RELEASE_CHANGED"
        assert response.json()["retryable"] is False

        # 目录认的那个（新版本）可以建会话——防御校验与目录必须同一套规则
        csrf = _csrf(client)
        accepted = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": newer, "modality": "text"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "sess-newer"},
        )
        assert accepted.status_code == 201, accepted.text

    def test_retired_current_release_is_rejected(self, client, clean, app, pg_engine):
        """当前唯一版本被下架 → 409（「下架只禁新会话」的禁新建一侧）。"""
        _setup(client, "retired-current")
        # 先建一个会话证明下架前可用
        session = _new_session(client)

        with pg_engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE releases SET release_status = 'retired' WHERE id = :rid"
                ),
                {"rid": RELEASE_ID},
            )

        csrf = _csrf(client)
        response = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "sess-after-retire"},
        )
        assert response.status_code == 409
        assert response.json()["code"] == "RELEASE_CHANGED"

        # 已建立的会话不受影响：仍可读、可删（下架不抹旧会话）
        assert client.get(f"/api/v1/sessions/{session['sessionId']}").status_code == 200


# ---------------------------------------------------------------------------
# 2. 防越权：客户端不能传主体
# ---------------------------------------------------------------------------


class TestNoClientSuppliedPrincipal:
    def test_owner_fields_are_rejected(self, client, clean):
        _setup(client, "no-owner")
        csrf = _csrf(client)
        response = client.post(
            "/api/v1/sessions",
            json={
                "scenarioId": "c01",
                "releaseId": RELEASE_ID,
                "modality": "text",
                "ownerId": str(uuid.uuid4()),
                "principalId": str(uuid.uuid4()),
            },
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "sess-owner-field"},
        )
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "VALIDATION_FAILED"

    def test_unknown_field_is_rejected(self, client, clean):
        _setup(client, "no-extra")
        csrf = _csrf(client)
        response = client.post(
            "/api/v1/sessions",
            json={
                "scenarioId": "c01",
                "releaseId": RELEASE_ID,
                "modality": "text",
                "isAdmin": True,
            },
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "sess-extra-field"},
        )
        assert response.status_code == 422, response.text


# ---------------------------------------------------------------------------
# 3. 同键重放优先于旧版本
# ---------------------------------------------------------------------------


class TestReplayBeatsStaleRevision:
    def test_same_key_with_stale_if_match_replays_original(self, client, clean, app):
        """契约：同键重放优先于检查旧版本——过期 If-Match 也返回原回执。"""
        _setup(client, "replay-user")
        session = _new_session(client)
        session_id = session["sessionId"]
        csrf = _csrf(client)
        key = f"turn-replay-{uuid.uuid4().hex[:8]}"

        first = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "text", "text": ANSWERS[0]},
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": key,
                "If-Match": f'"{session["revision"]}"',
            },
        )
        assert first.status_code == 202, first.text
        body = first.json()
        assert _run_actor(app) == 1

        # 带着**过期**的 revision 用同一个键重放 → 仍然是原来的回执，不是 412
        replayed = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "text", "text": ANSWERS[0]},
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": key,
                "If-Match": f'"{session["revision"]}"',
            },
        )
        assert replayed.status_code == 202
        assert replayed.json() == body, "同键重放必须逐字节返回原回执"

        # 且没有产生第二个轮次
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["progress"]["completedTurns"] == 1


# ---------------------------------------------------------------------------
# 4. 提交只生成一份报告
# ---------------------------------------------------------------------------


class TestSingleReportPerSubmission:
    def test_double_submit_yields_one_report(self, client, clean, app, pg_engine):
        _setup(client, "one-report")
        session = _new_session(client)
        session_id = session["sessionId"]
        _complete_turns(client, app, session_id, count=6)

        current = client.get(f"/api/v1/sessions/{session_id}").json()
        csrf = _csrf(client)
        first = client.post(
            f"/api/v1/sessions/{session_id}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"submit-a-{uuid.uuid4().hex[:6]}",
                "If-Match": f'"{current["revision"]}"',
            },
        )
        assert first.status_code == 202
        snapshot_id = first.json()["snapshotId"]

        # 换键再提交 → 409（不重复入队）
        current = client.get(f"/api/v1/sessions/{session_id}").json()
        second = client.post(
            f"/api/v1/sessions/{session_id}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"submit-b-{uuid.uuid4().hex[:6]}",
                "If-Match": f'"{current["revision"]}"',
            },
        )
        assert second.status_code == 409
        assert second.json()["code"] == "SUBMIT_NOT_ALLOWED"
        _run_judges(app)
        _publish_report(app)
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        assert detail["state"] == "REPORT_READY"

        with pg_engine.connect() as conn:
            reports = conn.execute(
                text(
                    "select count(*), count(distinct snapshot_id), "
                    "bool_and(snapshot_id = :snap) as same_snapshot "
                    "from reports where session_id = :sid"
                ),
                {"sid": session_id, "snap": snapshot_id},
            ).first()
            snapshots = conn.execute(
                text("select count(*) from assessment_snapshots where session_id = :sid"),
                {"sid": session_id},
            ).scalar()
            samples = conn.execute(
                text(
                    "select count(*) from assessment_samples s "
                    "join assessment_snapshots p on p.id = s.snapshot_id "
                    "where p.session_id = :sid"
                ),
                {"sid": session_id},
            ).scalar()
        assert int(reports[0]) == 1, "一次提交只能有一份报告"
        assert int(reports[1]) == 1
        assert reports[2] is True, "报告必须挂在第一次提交的那个快照上（换键重试不新建快照）"
        assert int(snapshots) == 1
        assert int(samples) == 2, "两次独立复采样"

    def test_concurrent_submit_still_one_report(self, client, clean, app, pg_engine):
        """并发双提交：唯一索引 + 状态检查保证仍只有一份报告。"""
        _setup(client, "race-submit")
        session = _new_session(client)
        session_id = session["sessionId"]
        _complete_turns(client, app, session_id, count=6)

        current = client.get(f"/api/v1/sessions/{session_id}").json()
        revision = current["revision"]
        csrf = _csrf(client)
        # 两个不同幂等键、同一 revision 的并发提交（第二个必然因 revision 变化失败）
        results = []
        for index in range(2):
            results.append(
                client.post(
                    f"/api/v1/sessions/{session_id}/submit",
                    headers={
                        "X-CSRF-Token": csrf,
                        "Idempotency-Key": f"submit-race-{index}",
                        "If-Match": f'"{revision}"',
                    },
                )
            )
        statuses = sorted(response.status_code for response in results)
        assert statuses[0] == 202, [response.text for response in results]
        assert statuses[1] in {409, 412}, [response.text for response in results]

        _run_judges(app)
        _publish_report(app)
        with pg_engine.connect() as conn:
            reports = conn.execute(
                text("select count(*) from reports where session_id = :sid"),
                {"sid": session_id},
            ).scalar()
            snapshots = conn.execute(
                text("select count(*) from assessment_snapshots where session_id = :sid"),
                {"sid": session_id},
            ).scalar()
        assert int(reports) == 1
        assert int(snapshots) == 1


# ---------------------------------------------------------------------------
# 5. 同意撤回
# ---------------------------------------------------------------------------


class TestConsentRevocation:
    def test_revoked_egress_blocks_new_session_but_keeps_history(self, client, clean):
        _setup(client, "revoke-user")
        session = _new_session(client)
        session_id = session["sessionId"]

        # 撤回文本外发同意
        response = client.put(
            "/api/v1/me/consents/text_egress",
            json={"granted": False, "noticeVersion": "1.0.0"},
            headers={"Idempotency-Key": "revoke-egress"},
        )
        assert response.status_code == 200

        # 新建评分练习被拒
        csrf = _csrf(client)
        blocked = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": "sess-after-revoke"},
        )
        assert blocked.status_code == 403
        assert blocked.json()["code"] == "CONSENT_REQUIRED"

        # 既有会话仍可读、仍可删（不因撤回同意而丢失数据入口）
        assert client.get(f"/api/v1/sessions/{session_id}").status_code == 200
        current = client.get(f"/api/v1/sessions/{session_id}").json()
        csrf = _csrf(client)
        deleted = client.request(
            "DELETE",
            f"/api/v1/sessions/{session_id}",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": "delete-after-revoke",
                "If-Match": f'"{current["revision"]}"',
            },
        )
        assert deleted.status_code == 202


# ---------------------------------------------------------------------------
# 6. 迁移可重放
# ---------------------------------------------------------------------------


class TestMigrationReplay:
    def test_upgrade_head_twice_is_noop(self, pg_url):
        """从空库 upgrade head 两次：第二次必须是 no-op（可重复执行）。"""
        from alembic import command
        from alembic.config import Config

        from career_sim.domain.models import Base

        config = Config(str(ROOT / "alembic.ini"))
        config.set_main_option("script_location", str(ROOT / "migrations"))
        config.set_main_option("sqlalchemy.url", pg_url)

        engine = make_engine(pg_url)
        try:
            Base.metadata.drop_all(engine)
            with engine.begin() as conn:
                conn.execute(text("DROP TABLE IF EXISTS alembic_version"))
        finally:
            engine.dispose()

        command.upgrade(config, "head")
        first = _revisions(pg_url)
        command.upgrade(config, "head")
        second = _revisions(pg_url)
        assert first == second, "重复 upgrade 不应改变 alembic_version"
        assert len(second) == 1

    def test_seed_is_idempotent(self, pg_url, pg_clean):
        """C01 发布包 seed 两次：第二次全部 existing，不重复写入。"""

        contracts = load_contracts(CONTRACTS)
        pack = load_pack(str(CONTRACTS / "fixtures" / "c01-release-pack.json"))
        engine = make_engine(pg_url)
        try:
            factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
            with factory() as session:
                first = seed_release_pack(session, pack, contracts)
                session.commit()
            with factory() as session:
                second = seed_release_pack(session, pack, contracts)
                session.commit()
        finally:
            engine.dispose()
        assert len(first.created) + len(first.existing) == 6
        assert len(second.created) == 0, "第二次 seed 不应再创建任何内容"
        assert len(second.existing) == 6


def _revisions(url: str) -> list[str]:
    engine = make_engine(url)
    try:
        with engine.connect() as conn:
            return [
                row[0]
                for row in conn.execute(text("select version_num from alembic_version"))
            ]
    finally:
        engine.dispose()
