"""用正式题的合成作答经由真实 API 走完练习，隔离数据库与外部凭据。"""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from career_sim.api.app import create_app
from career_sim.clock import FixedClock, utcnow
from career_sim.config import Settings
from career_sim.content.loader import load_and_validate_pack
from career_sim.content.seed import seed_release_pack
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import Worker
from career_sim.providers import chatgpt_login
from career_sim.providers.demo import DEMO_MODEL
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderResolver
from career_sim.worker.handlers import build_default_handlers
from test_byok_api import ClientAddress, MemoryCredentials, headers, register

CONTENT = Path(__file__).resolve().parents[3] / "content"


@pytest.mark.postgres
@pytest.mark.parametrize(("key", "target"), [
    ("i04", "D5.1"), ("i07", "D6.2"), ("i08", "D6.2"), ("i09", "D5.1"), ("c07", "D5.2"),
])
def test_specialist_practice_report(pg_session_factory, pg_clean, contracts, key, target, monkeypatch):
    folder = CONTENT / key
    pack, validation = load_and_validate_pack(folder / f"release.{key}.json", contracts)
    assert validation.ok
    with pg_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
    sample = json.loads((folder / "samples" / f"{key}-good.json").read_text(encoding="utf-8"))
    assert sample["releaseId"] == str(seeded.release_id)
    monkeypatch.setattr(chatgpt_login, "status", lambda _: {"available": True, "enabled": False})
    settings = Settings.from_env({
        "PLATFORM_PROVIDER_MODE": "auto", "PLATFORM_ASR_AUTO_DOWNLOAD": "0",
        "PLATFORM_PROVIDER_ASR": "mock", "PLATFORM_PROVIDER_TTS": "mock",
    })
    store = MemoryCredentials()
    resolver = ProviderResolver(settings, credential_store=store)
    app = create_app(settings, session_factory=pg_session_factory, credential_store=store, provider_resolver=resolver)
    clock = FixedClock(utcnow())
    worker = Worker(
        settings, queue=JobQueue(pg_session_factory, clock=clock), clock=clock,
        handlers=build_default_handlers(pg_session_factory, build_providers(settings), resolver=resolver, clock=clock),
    )
    with TestClient(ClientAddress(app), base_url="http://127.0.0.1") as client:
        register(client, f"practice-{key}")
        for purpose in ("training_notice", "text_egress"):
            notice = client.put(
                f"/api/v1/me/consents/{purpose}", headers=headers(client),
                json={"granted": True, "noticeVersion": "1.0.0"},
            )
            assert notice.status_code == 200
        created = client.post(
            "/api/v1/sessions", headers=headers(client),
            json={"scenarioId": key, "releaseId": sample["releaseId"], "modality": "text"},
        )
        assert created.status_code == 201, created.text
        detail = created.json()
        url = "/api/v1/sessions/" + detail["sessionId"]
        segments = {}
        turns = sample["snapshot"]["turns"]
        for turn in turns:
            answer = turn["studentAnswer"]["text"]
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": answer},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"'},
            )
            assert sent.status_code == 202, sent.text
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(url).json()
            latest = detail["recentTurns"][-1]
            assert latest["roleReply"]["text"] and latest["actorSource"] == "mock"
            student = latest["studentAnswer"]
            assert student["text"] == answer
            for part in student["segments"]:
                segments[student["utteranceId"], part["segmentId"]] = part["text"]
        submitted = client.post(
            url + "/submit", headers={**headers(client), "If-Match": f'"{detail["revision"]}"'},
        )
        assert submitted.status_code == 202, submitted.text
        for _ in range(6):
            clock.advance(seconds=10)
            if not worker.run_once():
                break
        response = client.get(url + "/report")
        assert response.status_code == 200, response.text
        report = response.json()
        assert report["state"] == "REPORT_READY" and report["generatedBy"]["samples"] == 2
        assert report["coverage"]["completedTurns"] == len(turns)
        assert report["generatedBy"]["judgeModelId"] == DEMO_MODEL
        behavior = next(item for item in report["criteria"] if item["code"] == target)
        assert behavior["status"] == "observed" and behavior["evidence"], behavior
        for criterion in report["criteria"]:
            for span in criterion.get("evidence", []):
                segment = segments[span["utteranceId"], span["segmentId"]]
                assert segment[span["startCp"]:span["endCp"]] == span["quote"]

@pytest.mark.parametrize("deepseek", [False, True], ids=["chatgpt", "deepseek"])
@pytest.mark.parametrize(("key", "phase", "ordinal"), [
    ("i07", "venue_handoff", 6), ("i08", "import_replay", 4),
    ("i09", "queue_concerns", 4), ("c07", "store_limit", 7),
])
def test_cloud_omitting_required_fact_keeps_it_in_fallback(
    sqlite_session_factory, contracts, key, phase, ordinal, deepseek, monkeypatch,
):
    """前几轮正常，到关键一轮模型漏说条件。真实工作线程必须用带事实的固定追问。"""
    import uuid

    from cloud_http_peer import http_response, install_http_peer
    from test_chatgpt_pipeline import EMAIL, MODEL, TOKEN, _completed, _deepseek

    factory = sqlite_session_factory
    folder = CONTENT / key
    pack, validation = load_and_validate_pack(folder / f"release.{key}.json", contracts)
    assert validation.ok
    turns = json.loads((folder / "samples" / f"{key}-good.json").read_text(encoding="utf-8"))["snapshot"]["turns"]
    assert turns[ordinal - 1]["phaseCode"] == phase
    fact = next(r["prewrittenText"] for r in pack.scenario["disclosureRules"] if r["visibleFromPhase"] == phase)
    with factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()

    connection, registration = str(uuid.uuid4()), str(uuid.uuid4())
    monkeypatch.setattr(chatgpt_login, "status", lambda _: {
        "available": True, "connected": True, "sharing": True, "enabled": not deepseek,
        "pending": False, "error": None, "email": EMAIL, "modelId": MODEL,
        "models": [{"id": MODEL, "name": "Plan test"}], "connectionId": connection,
        "activeRegistrationId": registration, "registrations": [{"id": registration, "email": EMAIL}],
    })
    monkeypatch.setattr(chatgpt_login, "access_token", lambda *a, **kw: TOKEN)
    prompts = []

    def reply(host, path, headers, body):
        request = json.loads(body)
        context = json.loads(request["messages" if deepseek else "input"][1]["content"])
        prompts.append(context)
        # 只省去指定阶段的披露，保留有效的问题、编号和响应格式。
        pre = context["prewrittenText"] or ""
        text = ("" if pre == fact else pre) + context["nextQuestion"]
        status, payload, _ = (_deepseek if deepseek else _completed)({
            "reply": text, "suggestedProbeKey": context["probeCandidates"][0],
        })
        return http_response(status, payload)

    install_http_peer(monkeypatch, reply)
    settings = Settings.from_env({
        "PLATFORM_PROVIDER_MODE": "auto", "PLATFORM_ASR_AUTO_DOWNLOAD": "0",
        "PLATFORM_PROVIDER_ASR": "mock", "PLATFORM_PROVIDER_TTS": "mock",
    })
    store = MemoryCredentials()
    resolver = ProviderResolver(settings, credential_store=store)
    app = create_app(settings, session_factory=factory, credential_store=store, provider_resolver=resolver)
    clock = FixedClock(utcnow())
    worker = Worker(
        settings, queue=JobQueue(factory, clock=clock), clock=clock,
        handlers=build_default_handlers(factory, build_providers(settings), resolver=resolver, clock=clock),
    )
    with TestClient(ClientAddress(app), base_url="http://127.0.0.1") as client:
        register(client, f"cloud-{key}")
        if deepseek:
            for slot in ("actor", "judge"):
                saved = client.put(f"/api/v1/me/model-connections/{slot}", headers=headers(client), json={
                    "baseUrl": "https://api.deepseek.com", "revision": 0,
                    "modelId": "deepseek-flash" if slot == "actor" else "deepseek-v4-pro",
                    "apiKey": "synthetic-no-billing-test-only",
                })
                assert saved.status_code == 200, saved.text
        for purpose in ("training_notice", "text_egress"):
            notice = client.put(f"/api/v1/me/consents/{purpose}", headers=headers(client),
                                json={"granted": True, "noticeVersion": "1.0.0"})
            assert notice.status_code == 200
        created = client.post(
            "/api/v1/sessions", headers=headers(client),
            json={"scenarioId": key, "releaseId": str(seeded.release_id), "modality": "text"},
        )
        assert created.status_code == 201, created.text
        detail = created.json()
        url = "/api/v1/sessions/" + detail["sessionId"]
        for index, turn in enumerate(turns[:ordinal - 1], 2):
            plan = client.get("/api/v1/me/model-connection/capabilities").json()["textPlan"]["planId"]
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": turn["studentAnswer"]["text"]},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"', "X-Text-Plan": plan},
            )
            assert sent.status_code == 202, sent.text
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(url).json()
            latest = detail["recentTurns"][-1]
            assert len(prompts) == index - 1
            if index < ordinal:
                assert fact not in json.dumps(prompts[-1], ensure_ascii=False)
                assert latest["actorSource"] == ("openai-compatible" if deepseek else "chatgpt-plan"), latest
            else:
                assert prompts[-1]["prewrittenText"] == fact and fact not in prompts[-1]["nextQuestion"]
                assert latest["actorSource"] == "script_fallback" and latest["actorIssue"] == "invalid_output"
                assert fact in latest["roleReply"]["text"]
                assert latest["roleReply"]["text"] == pack.fallback_probe(phase)["text"]

        if key == "c07":
            # 第七题用降级话术公开了十分钟限制，第七答之后仍可在最后一题核对时间。
            assert "followUp" not in prompts[-1]
            plan = client.get("/api/v1/me/model-connection/capabilities").json()["textPlan"]["planId"]
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": "四人轮流上机，每人三分钟。"},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"', "X-Text-Plan": plan},
            )
            assert sent.status_code == 202, sent.text
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(url).json()
            latest = detail["recentTurns"][-1]
            assert len(prompts) == 7 and fact in prompts[-1]["presentedQuestions"][-1]
            assert set(prompts[-1]["followUp"]) == {"focus", "answerNumbers"}
            assert prompts[-1]["followUp"]["answerNumbers"] == [7]
            assert prompts[-1]["probeCandidates"] == ["probe.store.followup"]
            assert prompts[-1]["maxReplyChars"] == pack.max_reply_chars
            assert latest["actorSource"] == ("openai-compatible" if deepseek else "chatgpt-plan")
            assert detail["nextQuestion"]["text"] == pack.probe("probe.store.followup")["text"]


@pytest.mark.parametrize("deepseek", [False, True], ids=["chatgpt", "deepseek"])
@pytest.mark.parametrize(("answer", "expect_follow_up", "fallback_first"), [
    ("我们把查询耗时降低了30%。", True, False),
    ("我们完成了改造，我负责测试。", False, False),
    ("我们完成了改造。", False, True),
])
def test_cloud_intern_first_turn_follow_up(
    sqlite_session_factory, contracts, deepseek, answer, expect_follow_up, fallback_first, monkeypatch,
):
    """I01 首答经真实 API/Worker 走模拟 ChatGPT 与 DeepSeek，命中与未命中均保留原探针。"""
    import uuid

    from cloud_http_peer import http_response, install_http_peer
    from test_chatgpt_pipeline import EMAIL, MODEL, TOKEN, _completed, _deepseek

    factory = sqlite_session_factory
    pack, validation = load_and_validate_pack(CONTENT / "i01" / "release.i01.json", contracts)
    assert validation.ok
    with factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()

    connection, registration = str(uuid.uuid4()), str(uuid.uuid4())
    monkeypatch.setattr(chatgpt_login, "status", lambda _: {
        "available": True, "connected": True, "sharing": True, "enabled": not deepseek,
        "pending": False, "error": None, "email": EMAIL, "modelId": MODEL,
        "models": [{"id": MODEL, "name": "Plan test"}], "connectionId": connection,
        "activeRegistrationId": registration, "registrations": [{"id": registration, "email": EMAIL}],
    })
    monkeypatch.setattr(chatgpt_login, "access_token", lambda *a, **kw: TOKEN)
    prompts = []

    def reply(host, path, headers, body):
        request = json.loads(body)
        context = json.loads(request["messages" if deepseek else "input"][1]["content"])
        prompts.append(context)
        status, payload, _ = (_deepseek if deepseek else _completed)({
            "reply": "" if fallback_first and len(prompts) == 1 else context["nextQuestion"],
            "suggestedProbeKey": context["probeCandidates"][0],
        })
        return http_response(status, payload)

    install_http_peer(monkeypatch, reply)
    settings = Settings.from_env({
        "PLATFORM_PROVIDER_MODE": "auto", "PLATFORM_ASR_AUTO_DOWNLOAD": "0",
        "PLATFORM_PROVIDER_ASR": "mock", "PLATFORM_PROVIDER_TTS": "mock",
    })
    store = MemoryCredentials()
    resolver = ProviderResolver(settings, credential_store=store)
    app = create_app(settings, session_factory=factory, credential_store=store, provider_resolver=resolver)
    clock = FixedClock(utcnow())
    worker = Worker(
        settings, queue=JobQueue(factory, clock=clock), clock=clock,
        handlers=build_default_handlers(factory, build_providers(settings), resolver=resolver, clock=clock),
    )
    with TestClient(ClientAddress(app), base_url="http://127.0.0.1") as client:
        register(client, "cloud-i01")
        if deepseek:
            for slot in ("actor", "judge"):
                saved = client.put(f"/api/v1/me/model-connections/{slot}", headers=headers(client), json={
                    "baseUrl": "https://api.deepseek.com", "revision": 0,
                    "modelId": "deepseek-flash" if slot == "actor" else "deepseek-v4-pro",
                    "apiKey": "synthetic-no-billing-test-only",
                })
                assert saved.status_code == 200, saved.text
        for purpose in ("training_notice", "text_egress"):
            notice = client.put(
                f"/api/v1/me/consents/{purpose}", headers=headers(client),
                json={"granted": True, "noticeVersion": "1.0.0"},
            )
            assert notice.status_code == 200
        created = client.post(
            "/api/v1/sessions", headers=headers(client),
            json={"scenarioId": "i01", "releaseId": str(seeded.release_id), "modality": "text"},
        )
        assert created.status_code == 201, created.text
        detail = created.json()
        url = "/api/v1/sessions/" + detail["sessionId"]
        # 首轮无效回复触发固定降级题，第二答后会再次选中相同的 summary key。
        texts = ["我实习了两个月。", answer] if fallback_first else [answer]
        for index, text in enumerate(texts, 1):
            plan = client.get("/api/v1/me/model-connection/capabilities").json()["textPlan"]["planId"]
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": text},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"', "X-Text-Plan": plan},
            )
            assert sent.status_code == 202, sent.text
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(url).json()
            latest = detail["recentTurns"][-1]
            assert len(prompts) == index
            assert prompts[-1]["probeCandidates"] == ["probe.intern.summary"]
            assert prompts[-1]["maxReplyChars"] == pack.max_reply_chars
            if fallback_first and index == 1:
                assert latest["actorSource"] == "script_fallback"
                assert detail["nextQuestion"]["text"] == pack.fallback_probe("scope_clarify")["text"]
                assert "followUp" not in prompts[-1]
        assert latest["actorSource"] == ("openai-compatible" if deepseek else "chatgpt-plan")
        assert detail["nextQuestion"]["text"] == pack.probe("probe.intern.summary")["text"]
        if expect_follow_up:
            assert set(prompts[-1]["followUp"]) == {"focus", "answerNumbers"}
            assert prompts[-1]["followUp"]["answerNumbers"] == [1]
        else:
            assert "followUp" not in prompts[-1]
