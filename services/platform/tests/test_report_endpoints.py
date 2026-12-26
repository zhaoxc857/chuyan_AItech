"""报告端点契约测试（真实 PostgreSQL + TestClient）。

t5 追加的两条验收（captain 裁决 1）：

- ``GET /sessions/{id}/report``：未就绪 → ``409 REPORT_NOT_READY``，
  且按会话状态给出下一步该做什么；就绪 → ``200``，证据可定位到 utterance 与句段；
- ``GET /sessions/{id}/report/export``：本人脱敏副本，不带系统内部标识，
  注明仅培训用途。
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = ROOT.parents[1] / "contracts"
PASSWORD = "correct-horse-battery-42"
RELEASE_ID = "4a2e8c1d-7b3f-4e9a-8c5d-1f2e3d4c5b6a"


@pytest.fixture()
def app(http_app, http_seeded):
    """模块级共享的 app（conftest.http_app）。"""
    return http_app


@pytest.fixture()
def client(http_client, http_seeded):
    """每例新建 TestClient，隔离 cookie jar。

    显式依赖 ``http_seeded``（``http_client`` 不会传递请求它），否则发布包没灌。
    """
    return http_client


@pytest.fixture()
def clean(http_clean, http_seeded):
    """每例前后清表（复用 session 级引擎）。"""
    yield


# ---------------------------------------------------------------------------
# 辅助
# ---------------------------------------------------------------------------


def _csrf(client: TestClient) -> str:
    response = client.get("/api/v1/auth/csrf")
    assert response.status_code == 200, response.text
    return response.json()["csrfToken"]


def _register(client: TestClient, handle: str) -> dict:
    import uuid as _uuid

    response = client.post(
        "/api/v1/auth/register",
        json={"handle": handle, "password": PASSWORD},
        headers={"Idempotency-Key": f"reg-{handle}-{_uuid.uuid4().hex[:6]}"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _grant_consents(client: TestClient) -> None:
    import uuid as _uuid

    for purpose in ("training_notice", "text_egress"):
        response = client.put(
            f"/api/v1/me/consents/{purpose}",
            json={"granted": True, "noticeVersion": "1.0.0"},
            headers={"Idempotency-Key": f"consent-{purpose}-{_uuid.uuid4().hex[:6]}"},
        )
        assert response.status_code == 200, response.text


def _new_session(client: TestClient) -> dict:
    import uuid as _uuid

    csrf = _csrf(client)
    response = client.post(
        "/api/v1/sessions",
        json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
        headers={
            "X-CSRF-Token": csrf,
            "Idempotency-Key": f"sess-{_uuid.uuid4().hex[:8]}",
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _setup(client: TestClient, handle: str) -> None:
    _register(client, handle)
    _grant_consents(client)


def test_rewrite_plan_never_offers_mock_as_ai(app, clean):
    from test_byok_api import ClientAddress

    client = TestClient(ClientAddress(app), base_url="http://127.0.0.1")
    _setup(client, "rewrite-local")
    sid = _run_report_pipeline(app, "rewrite-local")
    path = f"/api/v1/sessions/{sid}/report/rewrite-review"
    response = client.get(path)
    assert response.status_code == 503, response.text
    assert "评审模型" in response.json()["message"]


@pytest.fixture()
def rewrite_case(app, clean, monkeypatch):
    from career_sim.config import Settings
    from career_sim.providers import chatgpt_login
    from career_sim.providers.mock import MockJudgeProvider
    from career_sim.providers.openai_compatible import OpenAIJudgeProvider
    from career_sim.providers.resolver import ProviderResolver
    from test_byok_api import ClientAddress, MemoryCredentials, headers

    client = TestClient(ClientAddress(app), base_url="http://127.0.0.1")
    name = "review-draft"
    _setup(client, name)
    sid = _run_report_pipeline(app, name, judge=MockJudgeProvider(level_overrides={"D1.1": 2}))
    path = f"/api/v1/sessions/{sid}/report/rewrite-review"
    store = MemoryCredentials()
    resolver = ProviderResolver(Settings(provider_mode="auto"), credential_store=store)
    monkeypatch.setattr(app.state, "credential_store", store, raising=False)
    monkeypatch.setattr(app.state, "provider_resolver", resolver, raising=False)
    monkeypatch.setattr(chatgpt_login, "status", lambda owner: {"available": True, "enabled": False})
    calls = []
    draft = "我先说明延期影响，周五前核对验收范围。"
    body = {"criterionCode": "D1.1", "utteranceId": "answer-01", "draft": draft, "confirmCost": True}
    item = {
        "code": "D1.1", "status": "observed", "level": 3,
        "finding": "说明了延期影响。", "action": "明确需要重新安排的验收事项。",
        "evidence": [{"utteranceId": "rewrite-01", "segmentId": "s1", "quote": "说明延期影响"}],
    }

    def complete(self, payload, timeout_ms):
        calls.append(json.loads(json.loads(payload)["messages"][1]["content"]))
        return json.dumps({"criteria": [item]}), 120, 18, 10

    monkeypatch.setattr(OpenAIJudgeProvider, "_complete", complete)

    def configure(revision):
        result = client.put("/api/v1/me/model-connections/judge", headers=headers(client), json={
            "baseUrl": "https://api.openai.com/v1", "modelId": "test-judge@prod",
            "apiKey": "synthetic-test-key", "revision": revision,
        })
        assert result.status_code == 200, result.text

    configure(0)
    response = client.get(path)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert set(plan) == {"planId", "modelId", "provider", "serviceOrigin"} and not calls
    assert plan["serviceOrigin"] == "https://api.openai.com"
    assert plan["provider"] == "openai-compatible" and plan["modelId"] == "test-judge@prod"
    body["planId"] = plan["planId"]
    return client, path, body, calls, item, configure


def test_deepseek_rewrite_requires_new_consent_and_only_sends_one_item(rewrite_case, monkeypatch):
    from career_sim.providers.openai_compatible import OpenAIJudgeProvider
    from test_byok_api import headers

    client, path, body, calls, item, _configure = rewrite_case
    origin = "https://api.deepseek.com"
    before = client.get(path.rsplit("/", 1)[0]).json()
    response = client.put("/api/v1/me/model-connections/judge", headers=headers(client), json={
        "baseUrl": origin, "modelId": "deepseek-v4-pro", "apiKey": "synthetic-test-only", "revision": 1,
    })
    assert response.status_code == 200, response.text
    stale = client.post(path, headers=headers(client), json=body)
    assert stale.status_code == 412 and "STALE_REVISION" in stale.text
    plan = client.get(path).json()
    assert plan["serviceOrigin"] == origin and plan["modelId"] == "deepseek-v4-pro"
    assert plan.get("deepseek") is True
    assert plan["planId"] != body["planId"] and not calls

    def complete(self, payload, timeout_ms):
        request = json.loads(payload)
        assert self.base_url == origin
        assert request["response_format"] == {"type": "json_object"}
        assert request["thinking"] == {"type": "disabled"}
        calls.append(json.loads(request["messages"][1]["content"]))
        return json.dumps({"criteria": [item]}), 120, 18, 10

    monkeypatch.setattr(OpenAIJudgeProvider, "_complete", complete)
    result = client.post(path, headers=headers(client), json={**body, "planId": plan["planId"]})
    assert result.status_code == 200, result.text
    assert result.json()["modelId"] == "deepseek-v4-pro"
    assert result.json()["deepseek"] is True
    assert len(calls) == 1 and calls[0]["issuedCriteria"] == ["D1.1"]
    assert len(calls[0]["confirmedAnswers"]) == 1
    assert calls[0]["confirmedAnswers"][0]["segments"] == [{"segmentId": "s1", "text": body["draft"]}]
    assert client.get(path.rsplit("/", 1)[0]).json() == before


@pytest.mark.parametrize("endpoint,model,direct", [
    ("https://api.deepseek.com/v1", "deepseek-flash", True),
    ("https://api.deepseek.com/gateway", "deepseek-flash", False),
    ("https://api.deepseek.com", "test-judge", False),
    ("https://judge.example.com/v1", "deepseek-v4-pro", False),
])
def test_rewrite_identifies_service_from_verified_configuration(rewrite_case, endpoint, model, direct):
    from test_byok_api import headers

    client, path, body, calls, _, _ = rewrite_case
    saved = client.put("/api/v1/me/model-connections/judge", headers=headers(client), json={
        "baseUrl": endpoint, "modelId": model, "apiKey": "synthetic-test-only", "revision": 1,
    })
    assert saved.status_code == 200, saved.text
    preview = client.get(path)
    plan = preview.json()
    assert preview.status_code == 200 and not calls
    assert plan.get("deepseek", False) is direct
    assert "gateway" not in preview.text and "synthetic-test-only" not in preview.text
    assert plan["serviceOrigin"] == endpoint.split("/v1")[0].split("/gateway")[0]
    result = client.post(path, headers=headers(client), json={**body, "planId": plan["planId"]})
    assert result.status_code == 200 and len(calls) == 1
    assert result.json().get("deepseek", False) is direct
    assert all(s not in result.text for s in ("serviceOrigin", "gateway", endpoint, "synthetic-test-only"))


def test_rewrite_new_draft_only_once_no_report_changes(rewrite_case, app):
    from test_byok_api import headers

    client, path, body, calls, _, _configure = rewrite_case
    report_path = path.rsplit("/", 1)[0]
    before = client.get(report_path).json()
    h = headers(client)
    result = client.post(path, headers=h, json=body)
    assert result.status_code == 200, result.text
    assert result.json() == {
        "provider": "openai-compatible", "modelId": "test-judge@prod",
        "criterionCode": "D1.1", "status": "observed", "quote": "说明延期影响",
        "finding": "说明了延期影响。", "action": "明确需要重新安排的验收事项。",
    }
    assert client.post(path, headers=h, json=body).status_code == 409
    assert len(calls) == 1
    call = calls[0]
    assert call["issuedCriteria"] == list(call["rubric"]) == ["D1.1"]
    assert call["approvedReferenceFacts"] == [] and not call["publicConstraints"]
    assert call["confirmedAnswers"] == [{
        "utteranceId": "rewrite-01", "turnOrdinal": 1, "question": "probe.impact.scope",
        "segments": [{"segmentId": "s1", "text": body["draft"]}],
    }]
    sent = json.dumps(call, ensure_ascii=False)
    assert before["sessionId"] not in sent and "王经理" not in sent and "review-draft" not in sent
    assert before == client.get(report_path).json()
    with app.state.session_factory() as session:
        receipt = session.execute(text(
            "SELECT response_body FROM idempotency_records WHERE path = :path"
        ), {"path": path}).scalar_one()
        assert receipt == {}


def test_rewrite_reject_invalid_target_cost_and_stale_config(rewrite_case, app):
    from test_byok_api import ClientAddress, headers
    from test_evaluation_pipeline import SAMPLE_TURNS

    client, path, body, calls, _, configure = rewrite_case
    assert client.get(path, headers={"Forwarded": "for=127.0.0.1"}).status_code == 403
    assert client.post(path, json=body).status_code == 403
    other = TestClient(ClientAddress(app), base_url="http://127.0.0.1")
    _setup(other, "rewrite-another")
    assert other.get(path).status_code == 404
    assert other.post(path, json=body, headers=headers(other)).status_code == 404
    original = "".join(s[1] for s in SAMPLE_TURNS[0]["segments"])
    for change in (
        {"confirmCost": False}, {"confirmCost": 1}, {"utteranceId": "answer-02"},
        {"criterionCode": "D1.2"}, {"draft": "  "}, {"draft": original + " "},
        {"draft": "长" * 1501}, {"extra": "意外字段"},
    ):
        invalid = client.post(path, json={**body, **change}, headers=headers(client))
        assert invalid.status_code == 422, invalid.text
        assert body["draft"] not in invalid.text
    configure(1)
    assert client.post(path, json=body, headers=headers(client)).status_code == 412
    assert not calls


def test_rewrite_checks_evidence_and_consent(rewrite_case, monkeypatch):
    from career_sim.providers.openai_compatible import OpenAIJudgeProvider
    from test_byok_api import headers

    client, path, body, calls, item, _configure = rewrite_case
    item["evidence"][0]["quote"] = "根本没说过"
    h = headers(client)
    invalid = client.post(path, json=body, headers=h)
    assert invalid.status_code == 503 and invalid.json()["retryable"] is False
    assert client.post(path, json=body, headers=h).status_code == 409
    assert len(calls) == 1
    item.clear()
    item.update(code="D1.1", status="not_observed", notObservedReason="no_valid_evidence")
    absent = client.post(path, json=body, headers=headers(client))
    assert absent.status_code == 200 and absent.json()["status"] == "not_observed"
    assert "quote" not in absent.json() and "level" not in absent.json()
    complete = OpenAIJudgeProvider._complete

    def revoke(*args):
        response = client.put("/api/v1/me/consents/text_egress", headers=headers(client),
                              json={"granted": False, "noticeVersion": "1.0.0"})
        assert response.status_code == 200
        return complete(*args)

    monkeypatch.setattr(OpenAIJudgeProvider, "_complete", revoke)
    assert client.post(path, json=body, headers=headers(client)).status_code == 403
    assert client.get(path).status_code == 403
    _grant_consents(client)
    assert client.post(path, json=body, headers=headers(client)).status_code == 412
    assert len(calls) == 3


def test_rewrite_subscription_explicit_dispatch_and_no_overlapping_calls(rewrite_case, monkeypatch):
    from career_sim.providers import chatgpt_login
    from career_sim.providers.openai_compatible import OpenAIJudgeProvider
    from test_byok_api import headers

    client, path, body, calls, _, _configure = rewrite_case
    state = {
        "available": True, "enabled": True, "connected": True, "sharing": True,
        "activeRegistrationId": "local-test", "connectionId": "conn-a",
        "modelId": "test-subscription", "models": [{"id": "test-subscription"}],
    }
    tokens = []
    monkeypatch.setattr(chatgpt_login, "status", lambda owner: state.copy())
    monkeypatch.setattr(chatgpt_login, "access_token",
                        lambda owner, conn: tokens.append(conn) or "test-only")
    plan = client.get(path).json()
    assert plan["provider"] == "chatgpt-plan" and plan["modelId"] == "test-subscription"
    assert "serviceOrigin" not in plan and "deepseek" not in plan
    assert client.post(path, headers=headers(client), json=body).status_code == 412
    body["planId"] = plan["planId"]
    state["activeRegistrationId"] = "different-registration"
    assert client.post(path, headers=headers(client), json=body).status_code == 412
    assert not calls and not tokens
    body["planId"] = client.get(path).json()["planId"]
    complete = OpenAIJudgeProvider._complete

    def overlap(*args):
        second = client.post(path, headers=headers(client), json=body)
        assert second.status_code == 429 and second.json()["retryable"] is False
        return complete(*args)

    monkeypatch.setattr(OpenAIJudgeProvider, "_complete", overlap)
    result = client.post(path, headers=headers(client), json=body)
    assert result.status_code == 200, result.text
    assert result.json()["provider"] == "chatgpt-plan" and "deepseek" not in result.json()
    assert len(calls) == 1 and tokens == ["conn-a"]

    from career_sim.providers.base import ProviderError

    def unavailable(*args):
        raise ProviderError("private", detail="rate_limited", retryable=False)

    monkeypatch.setattr(OpenAIJudgeProvider, "_complete", unavailable)
    blocked = client.post(path, headers=headers(client), json=body)
    assert blocked.status_code == 503 and blocked.json()["retryable"] is False
    assert blocked.json()["details"] == [{"field": "provider", "issue": "chatgpt_usage_limit"}]
    assert "private" not in blocked.text and tokens == ["conn-a", "conn-a"]
    state["pending"] = True
    assert client.get(path).status_code == 503


def test_rewrite_excludes_controlled_training_and_bad_source(rewrite_case, app):
    from sqlalchemy import select

    from career_sim.domain.models import EvidenceSpan, TrainingSession
    from test_byok_api import headers

    client, path, body, calls, _, _configure = rewrite_case
    sid = uuid.UUID(path.split("/")[4])
    with app.state.session_factory() as session:
        for span in session.scalars(select(EvidenceSpan)):
            span.start_cp += 1
        session.commit()
    assert client.post(path, headers=headers(client), json=body).status_code == 422
    with app.state.session_factory() as session:
        session.get(TrainingSession, sid).controlled_mode = True
        session.commit()
    assert client.get(path).status_code == 403
    assert client.post(path, headers=headers(client), json=body).status_code == 403
    assert not calls


def _turn(client: TestClient, revision: int, session_id: str, answer: str) -> dict:
    import uuid as _uuid

    csrf = _csrf(client)
    response = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "text", "text": answer},
        headers={
            "X-CSRF-Token": csrf,
            "Idempotency-Key": f"turn-{_uuid.uuid4().hex[:8]}",
            "If-Match": f'"{revision}"',
        },
    )
    assert response.status_code == 202, response.text
    return response.json()


def _run_actor_once(app) -> None:
    """跑一次扮演作业，把 ROLE_PENDING 的轮次推到 COMPLETE。

    用**真实时钟**：HTTP 路径入队的作业 run_after 是真实当前时间，
    换成固定的过去时间会让 ``run_after <= now`` 不成立，什么都认领不到。
    """
    from career_sim.jobs.queue import JobQueue
    from career_sim.jobs.worker import Worker
    from career_sim.providers.mock import MockActorProvider
    from career_sim.worker.handlers import ActorTurnHandler

    factory = app.state.session_factory
    handlers = {"training.actor_turn": ActorTurnHandler(factory, MockActorProvider())}
    worker = Worker(app.state.settings, queue=JobQueue(factory), handlers=handlers)
    assert worker.run_once() == 1, "应当有一次扮演作业可认领"


def _run_report_pipeline(
    app, handle: str, *, release_id: str = RELEASE_ID, judge=None, now=None
) -> str:
    """给 HTTP 客户端已认证的那个主体跑完整条评分流水线，返回 sessionId。

    关键：会话必须挂在**同一个 principal** 上，否则 HTTP 客户端访问会 404，
    「就绪报告」的断言就失去意义了。
    """
    import datetime as dt
    import sys
    import uuid as _uuid

    sys.path.insert(0, str(ROOT / "tests"))
    from career_sim.clock import FixedClock
    from career_sim.domain.models import (
        Modality,
        SessionState,
        TrainingSession,
        Turn,
        TurnQuestionKind,
        TurnState,
        Utterance,
        UtteranceKind,
        UtteranceSource,
        UtteranceSpeaker,
    )
    from career_sim.jobs.queue import JobQueue
    from career_sim.jobs.worker import Worker
    from career_sim.providers.mock import MockJudgeProvider
    from career_sim.usecases.training import submit_session
    from career_sim.worker.handlers import JudgeScoreHandler, ReportBuildHandler
    from test_evaluation_pipeline import SAMPLE_TURNS  # noqa: PLC0415

    factory = app.state.session_factory
    now = now or dt.datetime(2026, 11, 21, 12, 0, tzinfo=dt.UTC)
    with factory() as session:
        principal_id = session.execute(
            text(
                "SELECT p.id FROM principals p JOIN accounts a ON a.principal_id = p.id "
                "WHERE a.handle_norm = :handle"
            ),
            {"handle": handle.lower()},
        ).scalar()
        assert principal_id is not None, f"找不到 {handle} 对应的主体"
        training = TrainingSession(
            principal_id=principal_id,
            release_id=_uuid.UUID(release_id),
            state=SessionState.OPEN.value,
            revision=1,
            modality=Modality.TEXT,
            phase_code="impact_ack",
            expires_at=now,
        )
        session.add(training)
        session.flush()
        for item in SAMPLE_TURNS:
            turn = Turn(
                session_id=training.id,
                ordinal=item["ordinal"],
                state=TurnState.COMPLETE.value,
                modality=Modality.TEXT,
                phase_code=item["phaseCode"],
                question_kind=TurnQuestionKind.PROBE,
                question_text=item["probeKey"],
                probe_key=item["probeKey"],
            )
            session.add(turn)
            session.flush()
            session.add(
                Utterance(
                    session_id=training.id,
                    turn_id=turn.id,
                    speaker=UtteranceSpeaker.STUDENT,
                    utterance_key=item["utteranceId"],
                    ordinal=item["ordinal"],
                    kind=UtteranceKind.STUDENT_CONFIRMED,
                    source=UtteranceSource.TYPED,
                    text="".join(seg[1] for seg in item["segments"]),
                    text_digest=f"digest-{item['utteranceId']}",
                    segments=[
                        {"segmentId": s[0], "text": s[1], "startCp": s[2], "endCp": s[3]}
                        for s in item["segments"]
                    ],
                )
            )
        session.commit()
        session_id = str(training.id)

    queue = JobQueue(factory, clock=FixedClock(now))
    with factory() as session:
        row = session.get(TrainingSession, _uuid.UUID(session_id))
        submit_session(session, training=row, now=now, queue=queue)
        session.commit()

    judge = judge or MockJudgeProvider()
    current = now
    for _round in range(10):
        clock = FixedClock(current)
        handlers = {
            "assessment.judge_score": JudgeScoreHandler(factory, judge, clock=clock),
            "assessment.report_build": ReportBuildHandler(factory, clock=clock),
        }
        worker = Worker(
            app.state.settings,
            queue=JobQueue(factory, clock=clock),
            handlers=handlers,
        )
        if worker.run_once() == 0:
            break
        current = current + dt.timedelta(hours=1)
    return session_id


# ---------------------------------------------------------------------------
# 测试
# ---------------------------------------------------------------------------


class TestReportEndpoints:
    def test_report_not_ready_is_409_with_next_step(self, client, clean):
        """未就绪：409 REPORT_NOT_READY，按会话状态给下一步。"""
        _setup(client, "report-pending")
        session = _new_session(client)
        sid = session["sessionId"]

        response = client.get(f"/api/v1/sessions/{sid}/report")
        assert response.status_code == 409
        body = response.json()
        assert body["code"] == "REPORT_NOT_READY"
        # OPEN：需要先提交，重试同一个 GET 不会成功 → retryable=False
        assert body["retryable"] is False
        assert "提交" in body["message"]

        # 导出同样 409
        export = client.get(f"/api/v1/sessions/{sid}/report/export")
        assert export.status_code == 409
        assert export.json()["code"] == "REPORT_NOT_READY"

    def test_report_not_ready_while_scoring_is_retryable(self, client, clean, app):
        """SUBMITTED（评分中）：同一个请求稍后重试可能成功 → retryable=True。"""
        _setup(client, "report-scoring")
        session = _new_session(client)
        sid = session["sessionId"]
        _turn(
            client,
            session["revision"],
            sid,
            "王经理，耽误您几分钟。这次试用交付预计晚两天，影响您周四的验收。",
        )
        # 扮演作业要先跑完，轮次才 COMPLETE，提交才不被未决轮次挡住
        _run_actor_once(app)

        csrf = _csrf(client)
        submit = client.post(
            f"/api/v1/sessions/{sid}/submit",
            headers={
                "X-CSRF-Token": csrf,
                "Idempotency-Key": f"submit-{sid}",
                "If-Match": '"2"',
            },
        )
        assert submit.status_code == 202, submit.text

        response = client.get(f"/api/v1/sessions/{sid}/report")
        assert response.status_code == 409
        assert response.json()["retryable"] is True
        assert "稍后" in response.json()["message"]

    def test_report_ready_exposes_anchored_evidence(self, client, clean, app):
        """就绪：200，证据可定位到 utterance 与句段；未观察不渲染为 0。"""
        _setup(client, "report-ready")
        sid = _run_report_pipeline(app, "report-ready")

        response = client.get(f"/api/v1/sessions/{sid}/report")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["state"] == "REPORT_READY"
        assert body["quality"] in {"complete", "partial", "insufficient"}
        assert body["notice"].startswith("本报告仅描述")
        assert body["dimensions"]
        assert body["criteria"]

        for dimension in body["dimensions"]:
            if dimension["status"] == "observed":
                assert dimension["score"] is not None
                assert 0 <= dimension["score"] <= 100
            else:
                # 未观察/不适用 → null，绝不渲染成 0
                assert dimension["score"] is None

        for criterion in body["criteria"]:
            if criterion["status"] == "observed":
                assert 1 <= criterion["level"] <= 5
                assert criterion["evidence"]
                for span in criterion["evidence"]:
                    assert span["endCp"] > span["startCp"]
                    assert span["quote"]
            else:
                assert criterion.get("level") is None
                assert criterion["notObservedReason"]

        # 覆盖率字段齐全
        coverage = body["coverage"]
        assert coverage["completedTurns"] == 5
        assert coverage["maxCompletedTurns"] == 8
        assert coverage["boundCriteria"] == 11

    def test_session_detail_includes_report_metadata_when_ready(
        self, client, clean, app
    ):
        """GET /sessions/{id}：未就绪省略 report，REPORT_READY 返回 report 元信息并匹配契约。"""
        _setup(client, "session-detail-report")
        open_session = _new_session(client)
        assert "report" not in open_session
        assert "quality" not in open_session
        open_detail = client.get(
            f"/api/v1/sessions/{open_session['sessionId']}"
        ).json()
        assert "report" not in open_detail
        assert "quality" not in open_detail

        sid = _run_report_pipeline(app, "session-detail-report")
        detail_response = client.get(f"/api/v1/sessions/{sid}")
        assert detail_response.status_code == 200, detail_response.text
        detail = detail_response.json()

        report_response = client.get(f"/api/v1/sessions/{sid}/report")
        assert report_response.status_code == 200, report_response.text
        report_body = report_response.json()

        assert detail["state"] == "REPORT_READY"
        assert detail["report"] == {
            "available": True,
            "quality": report_body["quality"],
            "reportId": report_body["reportId"],
        }
        assert detail["links"]["reportUrl"] == f"/api/v1/sessions/{sid}/report"

        from career_sim.content.minischema import SchemaRegistry, SchemaValidator

        registry = SchemaRegistry(CONTRACTS / "schemas")
        schema, schema_dir = registry.load("api-session.schema.json")
        errors = SchemaValidator(
            schema, schema_dir=schema_dir, registry=registry
        ).validate(detail)
        assert errors == [], errors

    def test_export_is_desensitized(self, client, clean, app):
        """导出：脱敏副本，不带系统内部标识，注明仅培训用途。"""
        _setup(client, "report-export")
        sid = _run_report_pipeline(app, "report-export")

        response = client.get(f"/api/v1/sessions/{sid}/report/export")
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["export"]["deidentified"] is True
        assert body["export"]["notice"] == "本导出为个人脱敏副本，仅用于培训用途自查。"
        assert set(body["export"]["excludes"]) >= {
            "internal_job_ids",
            "provider_raw_outputs",
            "assessment_samples",
            "other_party_authorized_data",
        }
        # 不带系统内部标识
        blob = json.dumps(body)
        assert "snapshotId" not in blob
        assert "releaseId" not in blob
        # 脱敏副本必须通过与普通报告相同的条件 Schema。
        from career_sim.content.minischema import SchemaRegistry, SchemaValidator

        registry = SchemaRegistry(CONTRACTS / "schemas")
        schema, schema_dir = registry.load("report.schema.json")
        errors = SchemaValidator(
            schema, schema_dir=schema_dir, registry=registry
        ).validate(body)
        assert errors == [], errors
        # 但保留可读的诊断内容
        assert body["criteria"]
        assert body["dimensions"]

    def test_progress_uses_report_scale_and_matching_contract_fields(
        self, client, clean, app
    ):
        """成长 API 的非空分值和时间字段与报告契约保持一致。"""
        _setup(client, "progress-report-scale")
        _run_report_pipeline(app, "progress-report-scale")
        session_id = _run_report_pipeline(app, "progress-report-scale")

        report = client.get(f"/api/v1/sessions/{session_id}/report").json()
        progress = client.get("/api/v1/me/progress").json()

        assert progress["baseline"] is None  # 模拟评审不建立正式基线
        assert len(progress["series"]) == 1
        series = progress["series"][0]
        assert series["assessmentMode"] == "simulated"
        assert series["seriesId"]
        assert len(series["points"]) == 2
        point = next(item for item in series["points"] if item["sessionId"] == session_id)
        assert point["measuredAt"]
        assert point["releaseId"] == report["releaseId"]
        assert point["dimensionScores"] == {
            dimension["code"]: dimension["score"] for dimension in report["dimensions"]
        }
        assert all(
            value is None or 0 <= value <= 100
            for value in point["dimensionScores"].values()
        )

    def test_cross_principal_report_is_404(self, client, clean, app):
        """跨主体访问报告一律 404。"""
        _setup(client, "report-owner")
        sid = _run_report_pipeline(app, "report-owner")

        # 入侵者用访客会话：与账号主体互相不可见
        guest = client.post(
            "/api/v1/auth/guest",
            json={"displayAlias": "访客入侵者"},
            headers={"Idempotency-Key": "guest-intruder-report"},
        )
        assert guest.status_code == 201

        response = client.get(f"/api/v1/sessions/{sid}/report")
        assert response.status_code == 404
        assert response.json()["code"] == "RESOURCE_NOT_FOUND"
        assert client.get(f"/api/v1/sessions/{sid}/report/export").status_code == 404

    def test_unauthenticated_report_is_401(self, client, clean, app):
        """未登录读报告 → 401（不泄露对象是否存在）。"""
        _setup(client, "report-anon")
        sid = _run_report_pipeline(app, "report-anon")

        client.post("/api/v1/auth/logout", headers={"Idempotency-Key": "logout-anon"})
        response = client.get(f"/api/v1/sessions/{sid}/report")
        assert response.status_code == 401
        assert response.json()["code"] == "UNAUTHENTICATED"

    def test_unknown_session_report_is_404(self, client, clean):
        """不存在的会话 → 404。"""
        _setup(client, "report-unknown")
        response = client.get(
            f"/api/v1/sessions/{uuid.uuid4()}/report"
        )
        assert response.status_code == 404
        assert response.json()["code"] == "RESOURCE_NOT_FOUND"
