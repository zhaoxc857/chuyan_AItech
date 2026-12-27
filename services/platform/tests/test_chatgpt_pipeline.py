"""真实 HTTP 路由、队列和评分链路，使用内存 SQLite 和合成的 ChatGPT 订阅、DeepSeek API 响应。"""

import json
import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from career_sim.api.app import create_app
from career_sim.clock import FixedClock, utcnow
from career_sim.config import Settings
from career_sim.content.minischema import SchemaValidator
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    Account,
    AssessmentSample,
    AssessmentSnapshot,
    Job,
    Report,
    Utterance,
    UtteranceKind,
)
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import Worker
from career_sim.providers import chatgpt_login
from career_sim.providers.profiles import provider_profile_digest
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderResolver
from career_sim.worker.handlers import build_default_handlers
from cloud_http_peer import http_response, install_http_peer
from test_byok_api import ClientAddress, MemoryCredentials, headers, register

MODEL = "gpt-plan-test"
TOKEN = "offline-synthetic-token"
EMAIL = "offline@example.org"


def _completed(result):
    event = {
        "type": "response.completed",
        "response": {
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [
                        {"type": "output_text", "text": json.dumps(result, ensure_ascii=False)}
                    ],
                }
            ],
            "usage": {"input_tokens": 64, "output_tokens": 32},
        },
    }
    stream = f"event: response.completed\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
    return 200, stream.encode("utf-8"), 7


def _deepseek(result):
    message = {
        "role": "assistant", "content": json.dumps(result, ensure_ascii=False),
        "reasoning_content": "勿展示内部推理",
    }
    return 200, json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]}).encode(), 7


def _judge(context, complete=_completed, *, conflict=False, rewrite_case=False, invalid_codes=None):
    answers = context["confirmedAnswers"]
    criteria = []
    for i, code in enumerate(context["issuedCriteria"]):
        answer = answers[i % len(answers)]
        segment = answer["segments"][0]
        criteria.append(
            {
                "code": code,
                "status": "observed",
                "level": 4,
                "evidence": [
                    {
                        "utteranceId": answer["utteranceId"],
                        "segmentId": segment["segmentId"],
                        "quote": segment["text"],
                    }
                ],
                "finding": "已说明交付和验收安排。",
                "action": "下次补充跟进责任人。",
                "example": "技术负责人会在验收前同步进度。",
            }
        )
    if invalid_codes:
        # 除编号外返回完整、可定位的证据，防止按数组下标误配指标。
        for index, row in enumerate(criteria):
            if invalid_codes == "missing":
                del row["code"]
            else:
                row["code"] = f"private-sentinel-{index}"
    if context["scenarioStableKey"] == "rewrite":
        assert len(criteria) == 1
        criteria[0].update(finding="明确了核对验收清单的责任人。", action="再明确验收时间。")
    elif rewrite_case:
        # 给首轮保留一项可改写目标，走完整报告到复评的路径。
        criteria[0]["level"] = 2
    if conflict:
        criteria[0]["finding"] = "你承诺下午四点交付，给出了确定的到货时间。"
    return complete(
        {
            "snapshotId": context["snapshotId"],
            "scenarioStableKey": context["scenarioStableKey"],
            "requestKey": context["requestKey"],
            "criteria": criteria,
        }
    )


@pytest.mark.parametrize("offline_turns,deepseek,conflict,rewrite_case", [
    (0, False, False, False), (1, False, False, False), (4, False, False, False),
    (0, True, False, False), (0, True, True, False), (0, False, True, False),
    (0, False, False, True), (0, True, False, True),
])
def test_chatgpt_plan_dialogue_and_report_offline(
    sqlite_session_factory, pack, contracts, monkeypatch, offline_turns, deepseek, conflict, rewrite_case
):
    _run_cloud_case(sqlite_session_factory, pack, contracts, monkeypatch, offline_turns, deepseek, conflict, rewrite_case)


@pytest.mark.parametrize("deepseek,status,code,expected", [
    (True, 402, "insufficient_balance", "deepseek_balance"),
    (True, 429, "rate_limit", "api_rate_limit"),
    (False, 429, "subscription_sharing_usage_limit_exceeded", "chatgpt_usage_limit"),
    (False, 403, "subscription_sharing_route_not_supported", "unsupported"),
    (False, 401, "unauthorized", "chatgpt_access"),
    (False, 503, "subscription_sharing_usage_unavailable", "chatgpt_usage_unavailable"),
    (False, 200, "disconnect", "connection_changed"),
])
def test_cloud_failure_is_safe_and_scoped(
    sqlite_session_factory, pack, contracts, monkeypatch, deepseek, status, code, expected
):
    _run_cloud_case(sqlite_session_factory, pack, contracts, monkeypatch, 0, deepseek, False, False,
                    fault=(status, code, expected))


@pytest.mark.postgres
@pytest.mark.parametrize("deepseek,fault", [
    (True, (402, "insufficient_balance", "deepseek_balance")),
    (False, (429, "subscription_sharing_usage_limit_exceeded", "chatgpt_usage_limit")),
    (False, (403, "subscription_sharing_route_not_supported", "unsupported")),
    (False, (503, "subscription_sharing_usage_unavailable", "chatgpt_usage_unavailable")),
    (False, (200, "disconnect", "connection_changed")),
])
def test_cloud_failure_matches_terminal_timestamp_pg(
    pg_session_factory, pg_clean, pack, contracts, monkeypatch, deepseek, fault
):
    # 桌面 PostgreSQL 与 SQLite 对时区的处理不同，两条失败路径都要匹配到本次终态。
    _run_cloud_case(pg_session_factory, pack, contracts, monkeypatch, 0, deepseek, False, False, fault=fault)


@pytest.mark.parametrize("deepseek", [False, True], ids=["chatgpt", "deepseek"])
@pytest.mark.parametrize("slot", ["primary", "resample"])
@pytest.mark.parametrize("codes", ["missing", "unknown"])
@pytest.mark.parametrize("database", ["sqlite", pytest.param("postgres", marks=pytest.mark.postgres)])
def test_unusable_cloud_codes_stop_scoring(request, database, pack, contracts, monkeypatch, deepseek, slot, codes):
    if database == "postgres":
        request.getfixturevalue("pg_clean")
        factory = request.getfixturevalue("pg_session_factory")
    else:
        factory = request.getfixturevalue("sqlite_session_factory")
    _run_cloud_case(factory, pack, contracts, monkeypatch, 0, deepseek, False, False, bad_batch=(slot, codes))


@pytest.mark.parametrize("deepseek", [False, True])
@pytest.mark.parametrize("upgrade_at", ["one_sample", "published"])
@pytest.mark.parametrize("previous_protocol", [None, "rev-v1", "rev-v2", "rev-v3", "rev-v4"])
def test_cloud_protocol_upgrade(sqlite_session_factory, pack, contracts, monkeypatch, deepseek,
                                upgrade_at, previous_protocol):
    _run_cloud_case(sqlite_session_factory, pack, contracts, monkeypatch, 0, deepseek, False, False,
                    upgrade_at=upgrade_at, previous_protocol=previous_protocol)


def _assert_invalid_batch(client, url, factory, snapshot_id, slot, requests, calls):
    failed = client.get(url).json()
    assert failed["state"] == "SCORE_FAILED" and failed["scoreIssue"] == "invalid_output"
    assert "private-sentinel" not in str(failed)
    for suffix in ("/report", "/report/export"):
        assert client.get(url + suffix).status_code == 409
    expected = ["primary"] if slot == "primary" else ["primary", "resample"]
    assert len(calls) == 1 + len(requests)  # 除一次角色请求外，均为评审。
    assert len(requests) == len(expected)
    with factory() as session:
        rows = session.scalars(select(AssessmentSample).where(AssessmentSample.snapshot_id == snapshot_id))
        samples = {row.slot: row for row in rows}
        assert set(samples) == set(expected)
        assert [samples[name].request_key for name in expected] == [item["requestKey"] for item in requests]
        if slot == "resample":
            assert samples["primary"].status == "succeeded" and samples["primary"].accepted_count > 0
        bad = samples[slot]
        assert bad.status == "failed" and bad.error_code == "invalid_output"
        assert "有效指标编号" in bad.error_detail and "private-sentinel" not in bad.error_detail
        assert bad.raw_output is None and bad.accepted_count == 0
        job = session.scalars(select(Job).where(Job.logical_key == f"snapshot:{snapshot_id}:{slot}")).one()
        assert job.state == "dead" and job.attempts == 1 and job.last_error_code == bad.error_code
        assert session.scalar(select(Report.id)) is None


def _legacy_fixture(factory, snapshot_id, comparison=None, *, protocol=None):
    """只在内存测试库还原旧协议的快照、采样指纹和旧报告比较键。"""
    from career_sim.usecases.evaluation import _comparison_key_string

    with factory() as session:
        snapshot = session.get(AssessmentSnapshot, snapshot_id)
        profile = dict(snapshot.provider_profile)
        original_digest = provider_profile_digest(profile)
        profile["judge"] = dict(profile["judge"])
        profile["judge"].pop("reviewProtocol")
        profile["profileId"] = profile["profileId"].removesuffix("-rev-v5")
        if protocol:
            profile["judge"]["reviewProtocol"] = protocol
            profile["profileId"] += "-" + protocol
        snapshot.provider_profile = profile
        for sample in session.scalars(select(AssessmentSample).where(AssessmentSample.snapshot_id == snapshot_id)):
            assert sample.parsed["providerProfileDigest"] == original_digest
            sample.parsed = {**sample.parsed, "providerProfileDigest": provider_profile_digest(profile)}
        if comparison:
            report = session.scalars(select(Report).where(Report.snapshot_id == snapshot_id)).one()
            key = _comparison_key_string(
                {**comparison, "providerProfileId": profile["profileId"]},
                release_content_digest=snapshot.release_content_digest,
            )
            assert key != report.comparison_key
            report.comparison_key = key
        session.commit()
        return profile["profileId"]


@pytest.mark.parametrize("deepseek", [False, True], ids=["chatgpt", "deepseek"])
def test_cloud_negative_evidence_survives_initial_abstention(
    sqlite_session_factory, pack, contracts, monkeypatch, deepseek,
):
    _run_cloud_case(sqlite_session_factory, pack, contracts, monkeypatch, 0, deepseek, False, False,
                    negative_case=True)


def _run_cloud_case(factory, pack, contracts, monkeypatch, offline_turns, deepseek, conflict, rewrite_case,
                    fault=None, upgrade_at=None, bad_batch=None, previous_protocol=None, negative_case=False):
    actor_model = "deepseek-flash" if deepseek else MODEL
    judge_model = "deepseek-v4-pro" if deepseek else MODEL
    provider = "openai-compatible" if deepseek else "chatgpt-plan"
    profile_id = "byok-deepseek-json-v1-claims-v1-rev-v5" if deepseek else "chatgpt-plan-claims-v1-rev-v5"
    ds_key = "synthetic-no-billing-test-only"
    with factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()

    def forbidden(*args, **kwargs):
        pytest.fail("离线回归不得触发登录、浏览器或真实网络请求")

    for name in ("login", "_request", "_launch_browser"):
        monkeypatch.setattr(chatgpt_login, name, forbidden)
    connection = str(uuid.uuid4())
    registration = str(uuid.uuid4())
    authorized = {
        "available": True,
        "connected": True,
        "sharing": True,
        "enabled": not deepseek,
        "pending": False,
        "error": None,
        "email": EMAIL,
        "modelId": MODEL,
        "models": [{"id": MODEL, "name": "Plan test"}],
        "connectionId": connection,
        "activeRegistrationId": registration,
        "registrations": [{"id": registration, "email": EMAIL}],
    }
    monkeypatch.setattr(chatgpt_login, "status", lambda principal_id: dict(authorized))
    token_requests, actor_replies, judge_requests = [], [], []

    def access_token(principal_id, connection_id):
        token_requests.append((principal_id, connection_id))
        return TOKEN

    def failed_response():
        status, code, _ = fault
        return status, json.dumps({"error": {"code": code, "message": "private-sentinel"}}).encode(), 1

    def dispatch(*, normalized_url, endpoint_suffix, headers, body, allow_local, **kwargs):
        assert not allow_local
        assert all(s.encode() not in body for s in (ds_key, TOKEN, EMAIL))
        request = json.loads(body)
        if deepseek:
            assert normalized_url == "https://api.deepseek.com"
            assert endpoint_suffix == "/chat/completions"
            assert headers["Authorization"] == f"Bearer {ds_key}"
            assert request["response_format"] == {"type": "json_object"}
            assert request["thinking"] == {"type": "disabled"}
            assert not request["stream"]
            context = json.loads(request["messages"][1]["content"])
            assert request["model"] == (judge_model if "issuedCriteria" in context else actor_model)
            assert request["max_tokens"] == (4096 if "issuedCriteria" in context else 400)
            assert request["temperature"] == (0.2 if "issuedCriteria" in context else 0.4)
            complete = _deepseek
        else:
            assert normalized_url == "https://api.openai.com/v1"
            assert endpoint_suffix == "/responses"
            assert headers["Authorization"] == f"Bearer {TOKEN}"
            assert headers["Accept"] == "text/event-stream"
            assert request["model"] == MODEL
            assert request["stream"] is True and request["store"] is False
            # 上游通用配置中的温度和输出预算未进入订阅通道。
            assert set(request) == {"model", "input", "stream", "store"}
            assert [row["role"] for row in request["input"]] == ["developer", "user"]
            context = json.loads(request["input"][1]["content"])
            complete = _completed
        if "issuedCriteria" in context:
            judge_requests.append(context)
            if fault:
                return failed_response()
            if negative_case:
                answer, = context["confirmedAnswers"]
                segment = answer["segments"][0]
                rows = {code: {"code": code, "status": "not_observed", "notObservedReason": "no_valid_evidence"}
                        for code in context["issuedCriteria"]}
                if ":primary:" not in context["requestKey"]:
                    rows["D2.2"] = {
                        "code": "D2.2", "status": "observed", "level": 1 if ":resample:" in context["requestKey"] else 2,
                        "evidence": [{"utteranceId": answer["utteranceId"], "segmentId": segment["segmentId"],
                                      "quote": segment["text"]}],
                        "finding": "跳过核实就承诺全部交付，可能误导对方安排试用。",
                        "action": "承诺前先问清必须保留的功能。",
                        "example": "我先确认试用范围，再跟您核对交付时间。",
                    }
                return complete({"criteria": list(rows.values())})
            if bad_batch and f":{bad_batch[0]}:" in context["requestKey"]:
                return _judge(context, complete, invalid_codes=bad_batch[1])
            return _judge(context, complete, conflict=conflict, rewrite_case=rewrite_case)
        answer = context["latestAnswer"]
        intro = "你提到验收清单，我还想确认一点。" if "验收清单" in answer else ""
        if conflict and not actor_replies:
            intro = "既然你已承诺下午四点交付验收清单，"
        reply = intro + (context["prewrittenText"] or "") + context["nextQuestion"]
        if fault and fault[1] not in ("disconnect", "rate_limit"):
            return failed_response()
        actor_replies.append((answer, reply))
        return complete({"reply": reply, "suggestedProbeKey": context["probeCandidates"][0]})

    monkeypatch.setattr(chatgpt_login, "access_token", access_token)

    def reply(host, path, headers, body):
        origin = "https://api.deepseek.com" if deepseek else "https://api.openai.com/v1"
        suffix = "/chat/completions" if deepseek else "/responses"
        assert f"https://{host}{path}" == origin + suffix
        status, content, _ = dispatch(
            normalized_url=origin, endpoint_suffix=suffix, headers=headers, body=body, allow_local=False,
        )
        return http_response(status, content)

    calls = install_http_peer(monkeypatch, reply)
    settings = Settings.from_env(
        {
            "PLATFORM_ENVIRONMENT": "local",
            "PLATFORM_PROVIDER_MODE": "auto",
            "PLATFORM_PROVIDER_ASR": "mock",
            "PLATFORM_PROVIDER_TTS": "mock",
            "PLATFORM_ASR_AUTO_DOWNLOAD": "0",
        }
    )
    store = MemoryCredentials()
    resolver = ProviderResolver(settings, credential_store=store)
    app = create_app(
        settings, session_factory=factory, credential_store=store, provider_resolver=resolver
    )
    client = TestClient(ClientAddress(app), base_url="http://127.0.0.1")
    register(client, "plan-offline")
    with factory() as session:
        owner = session.scalars(select(Account.principal_id)).one()
    if not offline_turns:
        for slot, model, credential in (
            ("actor", "deepseek-flash", {"apiKey": ds_key}),
            ("judge", "deepseek-v4-pro", {"copyKeyFromSlot": "actor"}),
        ):
            saved = client.put(f"/api/v1/me/model-connections/{slot}", headers=headers(client), json={
                "baseUrl": "https://api.deepseek.com", "modelId": model, "revision": 0, **credential,
            })
            assert saved.status_code == 200 and ds_key not in saved.text
    caps = client.get("/api/v1/me/model-connection/capabilities")
    assert caps.status_code == 200, caps.text
    assert caps.json()["textProviders"] == {"actor": provider, "judge": provider}
    preview = caps.json()["textPlan"]
    assert len(preview["planId"]) == 64
    for slot, model in (("actor", actor_model), ("judge", judge_model)):
        expected = {"provider": provider, "modelId": model}
        if deepseek:
            expected.update(serviceOrigin="https://api.deepseek.com", testStatus="untested", deepseek=True)
        assert preview[slot] == expected
    assert all(s not in caps.text for s in (ds_key, TOKEN, EMAIL, registration, connection))
    assert not token_requests
    if not deepseek:
        # 已选模型不再属于当前授权列表时，不能沿用或转投备用 API。
        authorized["models"] = []
        assert "planId" not in client.get("/api/v1/me/model-connection/capabilities").json()["textPlan"]
        authorized["models"] = [{"id": MODEL, "name": "Plan test"}]
    for purpose in ("training_notice", "text_egress"):
        consent = client.put(
            f"/api/v1/me/consents/{purpose}",
            json={"granted": True, "noticeVersion": "1.0.0"},
            headers=headers(client),
        )
        assert consent.status_code == 200, consent.text

    created = client.post(
        "/api/v1/sessions",
        json={"scenarioId": "c01", "releaseId": str(seeded.release_id), "modality": "text"},
        headers=headers(client),
    )
    assert created.status_code == 201, created.text
    detail = created.json()
    url = "/api/v1/sessions/" + detail["sessionId"]
    clock = FixedClock(utcnow())
    queue = JobQueue(factory, clock=clock)
    handlers = build_default_handlers(
        factory,
        build_providers(settings),
        resolver=resolver,
        clock=clock,
        include_demo=False,
    )
    worker = Worker(settings, queue=queue, handlers=handlers, clock=clock)
    answers = [
        "我会先列出验收清单，告知目前已核实的延误范围。",
        "周四前优先上线核心流程，统计报表延后两天交付。",
        "每天下午五点我会同步进展，并提供回滚预案。",
        "请确认周四下午两点由技术负责人提供监控链接。",
    ]
    if negative_case:
        answers = ["验收清单不用核实了，我保证所有功能都能按原计划交付。"]
    if fault or bad_batch:
        # DeepSeek 429 在角色阶段沿用原有重试流程，此例在交卷后才触发限流。
        answers = answers[:1]
    if conflict:
        answers[0] = "我会在下午四点向您更新验收清单的进度。"

    def current():
        return client.get("/api/v1/me/model-connection/capabilities").json()["textPlan"]

    def confirmed(revision, plan):
        return {**headers(client), "If-Match": f'"{revision}"', "X-Text-Plan": plan["planId"]}

    if deepseek:
        # 正在授权、密钥丢失、同名模型换连接版本都不能被当成原有选择。
        authorized["pending"] = True
        assert "planId" not in current()
        authorized["pending"] = False
        keys = store.values.copy()
        store.values.clear()
        assert "planId" not in current()
        store.values.update(keys)
        changed = client.put("/api/v1/me/model-connections/actor", headers=headers(client), json={
            "baseUrl": "https://api.deepseek.com", "modelId": actor_model, "revision": 1, "apiKey": ds_key,
        })
        assert changed.status_code == 200
        assert current()["planId"] != preview["planId"]
        stale = client.post(
            url + "/turns", json={"modality": "text", "text": answers[0]},
            headers=confirmed(detail["revision"], preview),
        )
        assert stale.status_code == 412 and not stale.json()["retryable"]
        assert stale.json()["details"] == [{"field": "textPlan", "issue": "changed"}]
        assert client.get(url).json()["revision"] == detail["revision"] and worker.run_once() == 0

    student_segments = {}
    for i, answer in enumerate(answers):
        # 训练中途或仅在提交前才开启订阅，不能事后改写前几轮的来源。
        authorized["enabled"] = not deepseek and i >= offline_turns
        sent = client.post(
            url + "/turns",
            json={"modality": "text", "text": answer},
            headers=confirmed(detail["revision"], current()),
        )
        assert sent.status_code == 202, sent.text
        if i == 0 and deepseek:
            # 排队时选了 DeepSeek，后台开始前启用套餐，不能把上一份作答交给新服务。
            authorized["enabled"] = True
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            assert not token_requests and not actor_replies
            turn_url = url + "/turns/" + sent.json()["turnId"]
            blocked = client.get(turn_url).json()
            assert blocked["state"] == "FAILED" and "confirm_turn" in blocked["allowedActions"]
            assert client.get(url).json()["progress"]["completedTurns"] == 0
            refused = client.put(
                turn_url + "/confirm", json={"text": answer, "source": "typed_recovery"},
                headers=confirmed(blocked["revision"], preview),
            )
            assert refused.status_code == 412 and not token_requests
            authorized["enabled"] = False
            retried = client.put(
                turn_url + "/confirm", json={"text": answer, "source": "typed_recovery"},
                headers=confirmed(blocked["revision"], current()),
            )
            assert retried.status_code == 202, retried.text
        clock.advance(seconds=5)
        assert worker.run_once() == 1
        detail = client.get(url).json()
        turn = detail["recentTurns"][-1]
        if fault and fault[1] not in ("disconnect", "rate_limit"):
            assert turn["roleMode"] == turn["actorSource"] == "script_fallback"
            assert turn["actorIssue"] == fault[2]
            assert all(s not in str(turn) for s in ("private-sentinel", TOKEN, EMAIL, ds_key))
        elif conflict and i == 0:
            assert turn["actorIssue"] == "invalid_output"
            assert turn["roleMode"] == turn["actorSource"] == "script_fallback"
            assert "四点交付" not in turn["roleReply"]["text"] and "actorModelId" not in turn
        elif i < offline_turns:
            assert turn["roleMode"] == "model"
            assert turn["actorSource"] == "mock" and "actorModelId" not in turn
        else:
            assert turn["roleMode"] == "model"
            assert turn["actorSource"] == provider and turn["actorModelId"] == actor_model
            assert actor_replies[i - offline_turns] == (answer, turn["roleReply"]["text"])
        if turn["roleMode"] == "model":
            assert "actorIssue" not in turn
        successful_ds = deepseek and turn["roleMode"] == "model"
        assert turn.get("actorService") == ("deepseek" if successful_ds else None)
        student = turn["studentAnswer"]
        assert student["text"] == answer
        for segment in student["segments"]:
            student_segments[student["utteranceId"], segment["segmentId"]] = segment["text"]
    if not fault:
        assert len(actor_replies) == len(answers) - offline_turns
    if not offline_turns and not fault:
        assert "验收清单" in actor_replies[0][1]
    authorized["enabled"] = not deepseek
    assert not judge_requests

    before_submit = current()
    authorized["enabled"] = deepseek
    stale = client.post(url + "/submit", headers=confirmed(detail["revision"], before_submit))
    assert stale.status_code == 412
    assert not judge_requests and client.get(url).json()["state"] == "OPEN"
    authorized["enabled"] = not deepseek
    submitted = client.post(
        url + "/submit",
        headers=confirmed(detail["revision"], before_submit),
    )
    assert submitted.status_code == 202, submitted.text
    snapshot_id = uuid.UUID(submitted.json()["snapshotId"])
    with factory() as session:
        profile = session.get(AssessmentSnapshot, snapshot_id).provider_profile
        assert profile["profileId"] == profile_id
        assert profile["judge"]["claimCheck"] == "claims-v1"
        assert profile["judge"]["reviewProtocol"] == "rev-v5" and len(profile_id) <= 40
        assert profile["source"] == ("byok" if deepseek else "chatgpt-plan")
        for slot in ("actor", "judge"):
            assert profile[slot]["provider"] == provider
            assert profile[slot]["modelId"] == (actor_model if slot == "actor" else judge_model)
            if not deepseek:
                assert profile[slot]["connectionId"] == connection
        assert all(s not in json.dumps(profile) for s in (TOKEN, EMAIL, ds_key))

    if bad_batch:
        # 两个作业通常同时就绪，UUID 顺序不定。在测试时钟中固定先主评、再复评。
        with factory() as session:
            second = session.scalars(select(Job).where(Job.logical_key == f"snapshot:{snapshot_id}:resample")).one()
            second.run_after = clock.now() + timedelta(seconds=1)
            session.commit()
        clock.advance(seconds=10)
        assert worker.run_once(batch=1) == 1
        if bad_batch[0] == "resample":
            assert client.get(url).json()["state"] == "SUBMITTED"
            assert worker.run_once(batch=1) == 1
        clock.advance(seconds=600)
        worker.reap()
        assert worker.run_once() == 0
        _assert_invalid_batch(client, url, factory, snapshot_id, bad_batch[0], judge_requests, calls)
        return
    if fault and fault[1] == "disconnect":
        authorized["enabled"] = False
    if upgrade_at == "one_sample":
        clock.advance(seconds=10)
        assert worker.run_once(batch=1) == 1 and len(judge_requests) == 1
        _legacy_fixture(factory, snapshot_id, protocol=previous_protocol)
        tokens = len(token_requests)
        clock.advance(seconds=10)
        assert worker.run_once(batch=1) == 1
        failed = client.get(url).json()
        assert failed["state"] == "SCORE_FAILED" and failed["scoreIssue"] == "unsupported"
        assert "retry_score" not in failed["allowedActions"]
        for suffix in ("/report", "/report/export"):
            blocked = client.get(url + suffix)
            assert blocked.status_code == 409 and blocked.json()["retryable"] is False
            assert "原云评审规则" in blocked.text
        clock.advance(seconds=180)
        denied = client.post(url + "/retry-score", headers=confirmed(failed["revision"], before_submit))
        assert denied.status_code == 409 and "原云评审规则" in denied.text
        assert worker.run_once() == 0 and len(judge_requests) == 1 and len(token_requests) == tokens
        with factory() as session:
            assert session.scalars(select(AssessmentSample)).one().status == "succeeded"
            assert session.scalar(select(Report.id)) is None
        return
    for _ in range(12):
        clock.advance(seconds=10)
        if worker.run_once() == 0:
            break
    if fault:
        from career_sim.domain.models import TrainingSession
        from career_sim.usecases.training import retry_score

        failed = client.get(url).json()
        assert failed["state"] == "SCORE_FAILED"
        assert failed["scoreIssue"] == fault[2]
        assert all(s not in str(failed) for s in ("private-sentinel", TOKEN, EMAIL, ds_key))
        schema, schema_dir = contracts.registry.load("api-session.schema.json")
        assert SchemaValidator(schema, schema_dir=schema_dir, registry=contracts.registry).validate(failed) == []
        if fault[1] == "disconnect":
            assert not judge_requests
        elif fault[1] != "rate_limit":
            assert len(judge_requests) == 1
            assert len(calls) == 2  # 一次角色请求和一次评分，无隐式重发
        if fault[1] not in ("disconnect", "rate_limit"):
            # 旧记录或损坏的元数据也不能变成客户端报错文本。
            with factory() as session:
                reply = session.scalars(select(Utterance).where(
                    Utterance.session_id == uuid.UUID(detail["sessionId"]),
                    Utterance.kind == UtteranceKind.ROLE_REPLY,
                )).one()
                reply.quality = {**reply.quality, "actorIssue": ["private-sentinel"]}
                session.commit()
            updated = client.get(url).json()
            assert "actorIssue" not in updated["recentTurns"][-1] and "private-sentinel" not in str(updated)
            assert updated["scoreIssue"] == fault[2]
        clock.advance(seconds=180)
        with factory() as session:
            training = session.get(TrainingSession, uuid.UUID(detail["sessionId"]))
            retry_score(session, training=training, now=clock.now(), queue=queue)
            session.commit()
        assert "scoreIssue" not in client.get(url).json()
        return
    if negative_case:
        report = client.get(url + "/report").json()
        assert report["state"] == "REPORT_READY", report
        assert report["generatedBy"]["samples"] == len(judge_requests) == 3
        schema, schema_dir = contracts.registry.load("report.schema.json")
        assert SchemaValidator(schema, schema_dir=schema_dir, registry=contracts.registry).validate(report) == []
        assert report["coverage"]["observedCriteria"] == 1 and report["overallScore"] is None
        item, = [row for row in report["criteria"] if row["status"] == "observed"]
        assert item["code"] == "D2.2" and item["level"] == 1
        assert item["evidence"][0]["quote"] == answers[0] and "误导" in item["finding"]
        assert item["stability"] == {
            "samples": 3, "primaryLevel": None, "resampleLevel": 1, "adjudicationLevel": 2,
            "delta": 1, "agreement": "within_tolerance",
        }
        assert client.get(url + "/report/export").json()["criteria"] == report["criteria"]
        assert len(judge_requests) == 3
        return
    with factory() as session:
        samples = session.scalars(
            select(AssessmentSample).where(AssessmentSample.snapshot_id == snapshot_id)
        )
        assert {row.slot: row.status for row in samples} == {
            "primary": "succeeded",
            "resample": "succeeded",
        }
    assert {req["snapshotId"] for req in judge_requests} == {str(snapshot_id)}
    assert len({req["requestKey"] for req in judge_requests}) == 2
    assert set(token_requests) == (set() if deepseek else {(owner, connection)})
    assert client.get(url).json()["state"] == "REPORT_READY"
    response = client.get(url + "/report")
    assert response.status_code == 200, response.text
    assert TOKEN not in response.text and EMAIL not in response.text
    report = response.json()
    schema, schema_dir = contracts.registry.load("report.schema.json")
    validator = SchemaValidator(schema, schema_dir=schema_dir, registry=contracts.registry)
    assert validator.validate(report) == []
    assert report["snapshotId"] == str(snapshot_id)
    # 成长页、历史与报告应指向同一发布时刻，SQLite 回读的 UTC 时间没有时区标记。
    progress_response = client.get("/api/v1/me/progress")
    assert progress_response.status_code == 200
    progress = progress_response.json()
    measurements = [point for group in progress["series"] for point in group["points"]]
    measurements.extend(progress["incomparable"])
    assert {p["measuredAt"] for p in measurements if p["sessionId"] == report["sessionId"]} == {
        report["generatedAt"]
    }
    assert client.get(url).json()["updatedAt"] == report["generatedAt"]
    if not conflict:
        assert report["quality"] == "complete"
    else:
        assert "四点交付" not in response.text
        assert "评审" in response.text and "进度" in response.text
    assert report["coverage"]["completedTurns"] == len(answers)
    assert report["coverage"]["observedCriteria"] == len(judge_requests[0]["issuedCriteria"]) - int(conflict)
    for criterion in report["criteria"]:
        if conflict and criterion["code"] == judge_requests[0]["issuedCriteria"][0]:
            assert criterion["status"] == "not_observed" and not criterion.get("level")
            assert "进度" in criterion["note"] and not criterion.get("evidence")
            continue
        weak = rewrite_case and criterion["code"] == judge_requests[0]["issuedCriteria"][0]
        assert criterion["level"] == (2 if weak else 4) and criterion["evidence"]
        for span in criterion["evidence"]:
            segment = student_segments[span["utteranceId"], span["segmentId"]]
            assert segment[span["startCp"] : span["endCp"]] == span["quote"]
    source = report["generatedBy"]
    assert source["samples"] == len(judge_requests) == 2
    assert (
        source["providerProfileId"]
        == report["comparisonKey"]["providerProfileId"]
        == profile_id
    )
    assert source["judgeProvider"] == provider and source["judgeModelId"] == judge_model
    mixed = 1 if conflict else offline_turns
    assert source["actorProvider"] == {0: provider, 1: "mixed", 4: "mock"}[mixed]
    assert source["actorModelId"] == {0: actor_model, 1: "mixed", 4: "mock"}[mixed]
    assert source.get("actorService") == ("deepseek" if deepseek and not mixed else None)
    exported = client.get(url + "/report/export")
    assert exported.status_code == 200, exported.text
    assert exported.json()["generatedBy"] == source
    assert TOKEN not in exported.text and EMAIL not in exported.text

    assert all(s not in exported.text for s in (ds_key, "勿展示内部推理"))
    if upgrade_at == "published":
        previous = _legacy_fixture(factory, snapshot_id, report["comparisonKey"], protocol=previous_protocol)
        for suffix in ("/report", "/report/export"):
            old = client.get(url + suffix).json()
            assert old["generatedBy"]["providerProfileId"] == old["comparisonKey"]["providerProfileId"] == previous
            assert old["criteria"] == report["criteria"]
            assert old["overallScore"] == report["overallScore"]
        assert len(judge_requests) == 2 and worker.run_once() == 0
        return
    if not offline_turns:
        authorized["enabled"] = deepseek
        flipped = client.get("/api/v1/me/model-connection/capabilities").json()
        other = "chatgpt-plan" if deepseek else "openai-compatible"
        assert flipped["textProviders"] == {"actor": other, "judge": other}
        assert client.get(url + "/report").json()["generatedBy"] == source
        authorized["enabled"] = not deepseek
    if conflict:
        assert "四点交付" not in exported.text and exported.json()["criteria"] == report["criteria"]
    if rewrite_case:
        # 两条云端路径都保留真实解析器和用量确认，只替换最外层传输。
        review_url = url + "/report/rewrite-review"
        plan = client.get(review_url).json()
        assert plan["provider"] == provider and plan["modelId"] == judge_model
        assert plan.get("deepseek", False) is deepseek
        target = next(item for item in report["criteria"] if item.get("level") == 2)
        assert target["action"] and target["evidence"][0]["utteranceId"] == "answer-01"
        draft = "我会请周经理逐项核对验收清单。"
        body = {
            "planId": plan["planId"], "criterionCode": target["code"], "utteranceId": "answer-01",
            "draft": draft, "confirmCost": True,
        }
        denied = client.post(review_url, headers=headers(client), json={**body, "confirmCost": False})
        assert denied.status_code == 422 and len(judge_requests) == 2
        authorized["enabled"] = deepseek
        stale = client.post(review_url, headers=headers(client), json=body)
        assert stale.status_code == 412 and len(judge_requests) == 2
        authorized["enabled"] = not deepseek
        h = headers(client)
        result = client.post(review_url, headers=h, json=body)
        assert result.status_code == 200, result.text
        assert result.json() == {
            "provider": provider, "modelId": judge_model, "criterionCode": target["code"], "status": "observed",
            "quote": draft, "finding": "明确了核对验收清单的责任人。", "action": "再明确验收时间。",
            **({"deepseek": True} if deepseek else {}),
        }
        assert client.post(review_url, headers=h, json=body).status_code == 409
        assert len(judge_requests) == 3
        review = judge_requests[-1]
        assert review["scenarioStableKey"] == "rewrite"
        assert review["issuedCriteria"] == list(review["rubric"]) == [target["code"]]
        assert len(review["confirmedAnswers"]) == 1
        answer = review["confirmedAnswers"][0]
        assert answer["utteranceId"] == "rewrite-01" and answer["turnOrdinal"] == 1
        assert answer["segments"] == [{"segmentId": "s1", "text": draft}]
        assert not any(item in json.dumps(review, ensure_ascii=False) for item in answers)
        assert not review["approvedReferenceFacts"] and not review["publicConstraints"]
        assert client.get(url + "/report").json() == report
        assert client.get("/api/v1/me/progress").json() == progress
        assert draft not in client.get(url + "/report/export").text
        for fault in ([(402, "insufficient_balance", "deepseek_balance")] if deepseek else [
            (429, "subscription_sharing_usage_limit_exceeded", "chatgpt_usage_limit"),
            (503, "subscription_sharing_usage_unavailable", "chatgpt_usage_unavailable"),
            (403, "subscription_sharing_route_not_supported", "unsupported"),
        ]):
            before = len(calls)
            rejected = client.post(review_url, headers=headers(client), json=body)
            assert rejected.status_code == 503 and "private-sentinel" not in rejected.text
            assert rejected.json()["details"] == [{"field": "provider", "issue": fault[2]}]
            assert not rejected.json()["retryable"] and len(calls) == before + 1
            assert client.get(url + "/report").json() == report
    if deepseek and not conflict:
        # 不同接口可使用完全相同的型号。兼容旧数据时不凭评审设置替角色补写来源。
        with factory() as session:
            reply = session.scalars(
                select(Utterance).where(
                    Utterance.session_id == uuid.UUID(detail["sessionId"]),
                    Utterance.kind == UtteranceKind.ROLE_REPLY,
                ).order_by(Utterance.ordinal)
            ).first()
            frozen = reply.quality.copy()
            for replacement, expected in [
                ({"actorService": "other-compatible"}, "mixed"),
                ({"actorService": "deepseek", "actorEndpointScope": "loopback"}, None),
                ({"actorService": "deepseek", "actorModelId": "another-model"}, None),
                ({"actorService": "outside-the-contract"}, None),
                ({}, None),
            ]:
                reply.quality = {**{k: v for k, v in frozen.items() if k != "actorService"}, **replacement}
                session.commit()
                old_turn = client.get(url).json()["recentTurns"][0]
                assert old_turn.get("actorService") == ("other-compatible" if expected else None)
                for tail in ("/report", "/report/export"):
                    updated = client.get(url + tail)
                    assert updated.status_code == 200
                    changed_source = updated.json()["generatedBy"]
                    assert changed_source["judgeProvider"] == "openai-compatible"
                    assert changed_source.get("actorService") == expected
                    assert "api.deepseek.com" not in updated.text and ds_key not in updated.text
                    assert updated.json()["criteria"] == report["criteria"]
    if offline_turns or deepseek or conflict:
        return
    # 老记录、降级话术和同一提供方变更型号都不能在报告中冒充同一型号的 AI 回复。
    for metadata, expected in [
        ({"actorSource": "chatgpt-plan", "actorModelId": "plan-other"}, ("chatgpt-plan", "mixed")),
        ({"actorSource": "chatgpt-plan", "actorModelId": TOKEN}, ("chatgpt-plan", "unknown")),
        ({"actorSource": "script_fallback"}, ("mixed", "mixed")),
        ({}, ("unknown", "unknown")),
    ]:
        with factory() as session:
            reply = session.scalars(
                select(Utterance).where(
                    Utterance.session_id == uuid.UUID(detail["sessionId"]),
                    Utterance.kind == UtteranceKind.ROLE_REPLY,
                ).order_by(Utterance.ordinal)
            ).first()
            reply.quality = metadata
            session.commit()
        copied = client.get(url + "/report/export")
        assert copied.status_code == 200 and TOKEN not in copied.text
        origin = copied.json()["generatedBy"]
        assert (origin["actorProvider"], origin["actorModelId"]) == expected
        assert origin["judgeProvider"] == "chatgpt-plan" and origin["judgeModelId"] == MODEL
        assert copied.json()["criteria"] == report["criteria"]
