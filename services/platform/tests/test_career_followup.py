"""岗位追问端到端检查。只用隔离数据库、合成凭据和内存 HTTP 对端。"""

import json
import uuid
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from career_sim.api.app import create_app
from career_sim.config import Settings
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    IdempotencyRecord,
    Job,
    Report,
    StudyEnrollment,
    TrainingSession,
    Utterance,
)
from career_sim.providers import chatgpt_login
from career_sim.usecases.identity import NOTICE_VERSION
from cloud_http_peer import http_response, install_http_peer
from test_byok_api import SECRET, ClientAddress, MemoryCredentials, headers, save
from test_chatgpt_pipeline import MODEL, TOKEN, _completed, _deepseek

PATH = "/api/v1/me/career-followup"
DS_URL, DS_MODEL = "https://api.deepseek.com", "deepseek-flash"
QUESTIONS = ["在验收中，你本人负责了哪一步？", "哪条记录能核实这次验收？", "如果记录缺失，你会如何核对？"]
MATERIAL = {"requirement": "独立验收", "experience": "与同学一起验收项目", "answers": [], "confirmCost": True}


def _grant(client, purpose, granted=True):
    result = client.put(
        f"/api/v1/me/consents/{purpose}", headers=headers(client),
        json={"granted": granted, "noticeVersion": NOTICE_VERSION},
    )
    assert result.status_code == 200, result.text


def _preview(client):
    return client.get("/api/v1/me/model-connection/capabilities").json()["textPlan"]


def _case(factory, monkeypatch, *, subscription=True, grant=True, settings=None):
    state = {
        "available": True, "connected": True, "sharing": True, "enabled": subscription,
        "modelId": MODEL, "models": [{"id": MODEL}], "connectionId": uuid.uuid4().hex,
        "activeRegistrationId": uuid.uuid4().hex,
    }
    case = SimpleNamespace(
        state=state, tokens=[], requests=[], output={"question": QUESTIONS[0]},
        error=None, on_refresh=None, on_send=None, factory=factory,
    )

    def access_token(owner, connection):
        case.tokens.append((owner, connection))
        if case.on_refresh:
            case.on_refresh()
        return TOKEN

    def reply(host, path, headers, body):
        case.requests.append(json.loads(body))
        assert TOKEN.encode() not in body and SECRET.encode() not in body
        if subscription:
            assert (host, path) == ("api.openai.com", "/v1/responses")
            assert headers["Authorization"] == "Bearer " + TOKEN
        else:
            assert (host, path) == ("api.deepseek.com", "/chat/completions")
            assert headers["Authorization"] == "Bearer " + SECRET
        if case.on_send:
            case.on_send()
        if case.error:
            return http_response(*case.error)
        status, content, _ = (_completed if subscription else _deepseek)(case.output)
        return http_response(status, content)

    monkeypatch.setattr(chatgpt_login, "status", lambda owner: state.copy())
    monkeypatch.setattr(chatgpt_login, "access_token", access_token)
    install_http_peer(monkeypatch, reply)
    app = create_app(
        settings or Settings(provider_mode="auto", provider_asr="mock"),
        session_factory=factory, credential_store=MemoryCredentials(),
    )
    client = case.client = TestClient(ClientAddress(app), base_url="http://127.0.0.1")
    case.account = {"handle": "interview-test", "password": uuid.uuid4().hex}
    registered = client.post("/api/v1/auth/register", json=case.account, headers={"Idempotency-Key": uuid.uuid4().hex})
    assert registered.status_code == 201, registered.text
    if settings is None:
        # 始终配置备用对话 API。订阅失效或账号切换时不得自动改投。
        assert save(client, base_url=DS_URL, model=DS_MODEL).status_code == 200
    if grant:
        for purpose in ("training_notice", "text_egress"):
            _grant(client, purpose)
    preview = _preview(client)
    if grant and settings is None:
        assert len(preview["careerFollowupPlanId"]) == 64 and preview["careerFollowupPlanId"] != preview["planId"]
    else:
        assert "careerFollowupPlanId" not in preview
    case.body = {**MATERIAL, "planId": preview.get("careerFollowupPlanId", preview["planId"])}
    assert not case.requests and not case.tokens
    return case


def _post(case, *, h=None, **changes):
    return case.client.post(PATH, headers=h or headers(case.client), json={**case.body, **changes})


@pytest.mark.parametrize("subscription", [True, False], ids=["chatgpt", "deepseek"])
@pytest.mark.parametrize("database", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def test_three_questions_only_send_confirmed_material(request, monkeypatch, subscription, database):
    if database == "postgres":
        request.getfixturevalue("pg_clean")
    factory = request.getfixturevalue(f"{'pg' if database == 'postgres' else 'sqlite'}_session_factory")
    case = _case(factory, monkeypatch, subscription=subscription)
    provider, model = ("chatgpt-plan", MODEL) if subscription else ("openai-compatible", DS_MODEL)
    answers = ["我核查了清单。", "有验收记录。"]
    for index, focus in enumerate(("个人贡献", "证据", "例外情形")):
        case.output = {"question": QUESTIONS[index]}
        h = headers(case.client)
        result = _post(case, h=h, answers=answers[:index])
        assert result.status_code == 200, result.text
        assert result.json() == {
            **case.output, "step": index + 1, "provider": provider, "modelId": model,
        }
        assert result.headers["cache-control"] == "no-store"
        assert _post(case, h=h, answers=answers[:index]).status_code == 409
        assert _post(case, h=h, experience="另一段经历").status_code == 409
        assert len(case.requests) == index + 1
        sent = case.requests[-1]
        assert sent["model"] == model
        if subscription:
            assert sent["store"] is False and sent["stream"] is True
            assert len(case.tokens) == index + 1
        else:
            assert not case.tokens and sent["response_format"] == {"type": "json_object"}
            assert sent["thinking"] == {"type": "disabled"}
        system, user = sent["input" if subscription else "messages"]
        assert focus in system["content"] and MATERIAL["experience"] not in system["content"]
        assert json.loads(user["content"]) == {
            "requirement": MATERIAL["requirement"], "experience": MATERIAL["experience"],
            "answers": answers[:index],
        }
    with factory() as session:
        rows = session.scalars(select(IdempotencyRecord).filter_by(path=PATH)).all()
        assert len(rows) == 3 and all(r.response_status == 204 and r.response_body == {} for r in rows)
        for table in (TrainingSession, Utterance, Job, Report, AssessmentSnapshot, AssessmentSample, StudyEnrollment):
            assert session.scalar(select(table).limit(1)) is None


def test_strict_input_local_account_and_consent(sqlite_session_factory, monkeypatch):
    case = _case(sqlite_session_factory, monkeypatch, grant=False)
    client = case.client
    guest = TestClient(client.app, base_url="http://127.0.0.1")
    assert guest.post(PATH, json=case.body).status_code == 401
    assert guest.post(PATH, json=case.body, headers=headers(guest)).status_code == 403
    assert "careerFollowupPlanId" not in _preview(guest)
    assert _post(case, h={**headers(client), "X-Forwarded-For": "127.0.0.1"}).status_code == 403
    assert _post(case, h={**headers(client), "X-CSRF-Token": "invalid"}).status_code == 403
    assert _post(case, h={**headers(client), "Idempotency-Key": ""}).status_code == 422
    for purpose in ("training_notice", "text_egress"):
        assert "careerFollowupPlanId" not in _preview(client)
        assert _post(case).json()["code"] == "CONSENT_REQUIRED"
        _grant(client, purpose)
    assert _post(case).status_code == 412  # 普通训练 planId 不得用于追问。
    case.body["planId"] = _preview(client)["careerFollowupPlanId"]
    for invalid in (
        {"confirmCost": 1}, {"confirmCost": "true"}, {"confirmCost": False},
        {"planId": "bad"}, {"requirement": "\t "}, {"requirement": "甲" * 241},
        {"experience": ""}, {"experience": "乙" * 601}, {"answers": ["\n"]},
        {"answers": ["丙" * 601]}, {"answers": ["一", "二", "三"]}, {"answers": [1]},
        {"resume": "private-sentinel"}, {"modelId": "other-model"},
    ):
        result = _post(case, **invalid)
        assert result.status_code == 422 and "private-sentinel" not in result.text
    assert _post(case, planId="a" * 64).status_code == 412
    assert not case.tokens and not case.requests
    assert _post(case, requirement="甲" * 240, experience="乙" * 600, answers=["丙" * 600] * 2).status_code == 200


def test_personal_actor_only(sqlite_session_factory, monkeypatch):
    case = _case(sqlite_session_factory, monkeypatch, subscription=False, settings=Settings(
        provider_mode="auto", provider_http_base_url=DS_URL, provider_actor_model=DS_MODEL,
    ))
    # 环境变量中的官方地址、第三方网关、非官方路径、未认可型号均不可用于个性化材料。
    assert _post(case).status_code == 503
    for revision, (url, model) in enumerate((
        ("https://gateway.example.com", DS_MODEL), (DS_URL + "/tenant", DS_MODEL),
        (DS_URL, "other-model"),
    )):
        assert save(case.client, revision=revision, base_url=url, model=model).status_code == 200
        assert "careerFollowupPlanId" not in _preview(case.client)
        assert _post(case, planId=_preview(case.client)["planId"]).status_code == 503
    assert not case.tokens and not case.requests


@pytest.mark.parametrize("subscription", [True, False], ids=["chatgpt", "deepseek"])
def test_preview_bound_to_login_registration_and_consent_events(sqlite_session_factory, monkeypatch, subscription):
    case = _case(sqlite_session_factory, monkeypatch, subscription=subscription)
    client = case.client
    regular = _preview(client)["planId"]
    assert _post(case, planId=regular).status_code == 412

    def reject_stale_and_refresh():
        preview = _preview(client)
        assert preview["planId"] == regular
        assert preview["careerFollowupPlanId"] != case.body["planId"]
        assert _post(case).status_code == 412
        assert not case.tokens and not case.requests
        case.body["planId"] = preview["careerFollowupPlanId"]

    assert client.post("/api/v1/auth/logout", headers=headers(client)).status_code == 204
    assert client.post("/api/v1/auth/login", json=case.account).status_code == 200
    reject_stale_and_refresh()
    for purpose in ("training_notice", "text_egress"):
        _grant(client, purpose, False)
        assert "careerFollowupPlanId" not in _preview(client)
        assert _post(case).status_code == 403
        _grant(client, purpose)
        reject_stale_and_refresh()
    if subscription:
        case.state.update(activeRegistrationId=None)
        assert "careerFollowupPlanId" not in _preview(client)
        case.state.update(activeRegistrationId=uuid.uuid4().hex)
        reject_stale_and_refresh()
    assert _post(case).status_code == 200 and len(case.requests) == 1


def test_recheck_before_send_and_after_return(sqlite_session_factory, monkeypatch):
    case = _case(sqlite_session_factory, monkeypatch)
    case.on_refresh = lambda: case.state.update(enabled=False)
    assert _post(case).status_code == 412 and not case.requests
    case.on_refresh = None
    case.state.update(enabled=True)
    case.on_send = lambda: case.state.update(activeRegistrationId=uuid.uuid4().hex)
    changed = _post(case)
    assert changed.status_code == 412 and QUESTIONS[0] not in changed.text
    case.body["planId"] = _preview(case.client)["careerFollowupPlanId"]
    case.on_send = lambda: case.state.update(connected=False)
    lost = _post(case)
    assert lost.status_code == 503 and QUESTIONS[0] not in lost.text
    assert _post(case).status_code == 503 and len(case.requests) == 2


def test_revoke_regrant_and_inflight_guard(sqlite_session_factory, monkeypatch):
    case = _case(sqlite_session_factory, monkeypatch, subscription=False)
    h = headers(case.client)

    def during_call():
        case.on_send = None
        assert _post(case, h=h).status_code == 409
        assert _post(case).status_code == 429
        _grant(case.client, "text_egress", False)
        _grant(case.client, "text_egress")

    case.on_send = during_call
    revoked = _post(case, h=h)
    assert revoked.status_code == 403 and QUESTIONS[0] not in revoked.text
    assert _post(case, h=h).status_code == 409 and len(case.requests) == 1
    case.body["planId"] = _preview(case.client)["careerFollowupPlanId"]
    case.on_send = lambda: save(case.client, revision=1, base_url=DS_URL, model=DS_MODEL)
    assert _post(case).status_code == 412 and len(case.requests) == 2


@pytest.mark.parametrize("subscription", [True, False])
def test_mask_contacts_and_reject_bad_output_without_retry(sqlite_session_factory, monkeypatch, subscription):
    case = _case(sqlite_session_factory, monkeypatch, subscription=subscription)
    ok = _post(case, experience="邮箱 user@example.org", answers=["热线 13812345678"])
    assert ok.status_code == 200
    assert "user@example.org" not in str(case.requests) and "13812345678" not in str(case.requests)
    for output in (
        {}, {"question": "private-sentinel？", "score": 4}, {"question": 1},
        {"question": "太" * 400 + "？"}, {"question": "打了 90 分。"},
        {"question": "……？"}, {"question": "能上传你的简历吗？"},
        {"question": "有记录吗？可以公开吗？"}, {"question": "到 https://example.org 核对吗？"},
        {"question": "你的邮箱是 user@example.org 吗？"}, {"question": "你将效率提高了 32% 吗？"},
    ):
        case.output = output
        before = len(case.requests)
        h = headers(case.client)
        failure = _post(case, h=h)
        assert failure.status_code == 503 and not failure.json()["retryable"]
        assert failure.json()["details"] == [{"field": "provider", "issue": "invalid_output"}]
        assert "private-sentinel" not in failure.text
        assert _post(case, h=h).status_code == 409 and len(case.requests) == before + 1
    before = len(case.requests)
    case.error = (429 if subscription else 402, b'{"error":{"message":"private-sentinel"}}')
    failed = _post(case)
    assert failed.status_code == 503 and "private-sentinel" not in failed.text
    issue = "chatgpt_usage_limit" if subscription else "deepseek_balance"
    assert failed.json()["details"] == [{"field": "provider", "issue": issue}]
    assert not failed.json()["retryable"] and len(case.requests) == before + 1

def test_another_window_changed_accounts_before_preview(sqlite_session_factory, monkeypatch):
    case = _case(sqlite_session_factory, monkeypatch)
    client = case.client
    other = {"X-Expected-Principal": str(uuid.uuid4())}
    owner = {"X-Expected-Principal": client.get("/api/v1/me").json()["id"]}
    for path in ("/api/v1/me/model-connection/capabilities", "/api/v1/me/practice-notes"):
        assert client.get(path, headers=owner).status_code == 200
        assert client.get(path, headers=other).status_code == 401
    assert _post(case, h={**headers(client), **other}).status_code == 401
