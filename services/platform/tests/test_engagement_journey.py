"""普通练习的提前提交、角色收场与复盘。使用内存 SQLite、真实 API 和本机演示工作线程。"""
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from career_sim.api.app import create_app
from career_sim.clock import FixedClock, utcnow
from career_sim.config import Settings
from career_sim.content.loader import load_and_validate_pack
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import AssessmentSnapshot, Job, Utterance, UtteranceKind
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import JobContext, Worker
from career_sim.providers import chatgpt_login
from career_sim.providers.base import ProviderInvalidOutput, ProviderTimeout
from career_sim.providers.demo import DEMO_MODEL
from career_sim.providers.mock import MockActorProvider, MockJudgeProvider
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderResolver
from career_sim.worker.handlers import build_default_handlers
from test_byok_api import ClientAddress, MemoryCredentials, headers, register

ANSWERS = ("我现在不想安排", "这你不生气？", "？", "？", "？")


@contextmanager
def _practice(factory, contracts, monkeypatch, scenario="c02"):
    release = Path(__file__).resolve().parents[3] / f"content/{scenario}/release.{scenario}.json"
    pack, validation = load_and_validate_pack(release, contracts)
    assert validation.ok
    with factory() as session:
        release_id = str(seed_release_pack(session, pack, contracts).release_id)
        session.commit()

    monkeypatch.setattr(chatgpt_login, "status", lambda _: {"available": True, "enabled": False})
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
        register(client, "engagement-c02")
        for purpose in ("training_notice", "text_egress"):
            consent = client.put(
                f"/api/v1/me/consents/{purpose}", headers=headers(client),
                json={"granted": True, "noticeVersion": "1.0.0"},
            )
            assert consent.status_code == 200, consent.text
        created = client.post("/api/v1/sessions", headers=headers(client), json={
            "scenarioId": scenario, "releaseId": release_id, "modality": "text",
        })
        assert created.status_code == 201, created.text
        detail = created.json()
        url = "/api/v1/sessions/" + detail["sessionId"]
        yield client, url, clock, worker, detail


@pytest.mark.parametrize(("scenario", "timeout"), [
    *((f"{role}{i:02}", False) for role, n in (("c", 7), ("i", 9), ("p", 6)) for i in range(1, n + 1)),
    ("p02", True),
])
def test_hostile_exchange_freezes_actual_words_and_scores_once(
    sqlite_session_factory, contracts, monkeypatch, scenario, timeout,
):
    if timeout:
        generate = MockActorProvider.generate

        def fail_on_end(actor, request):
            if request.end_reason:
                raise ProviderTimeout()
            return generate(actor, request)

        monkeypatch.setattr(MockActorProvider, "generate", fail_on_end)
    with _practice(sqlite_session_factory, contracts, monkeypatch, scenario) as journey:
        client, url, clock, worker, detail = journey
        initial = detail["phaseCode"]
        for index, text in enumerate(("你是傻子", "你就是个傻子"), 1):
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": text},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"'},
            )
            assert sent.status_code == 202, sent.text
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(url).json()
            latest = detail["recentTurns"][-1]
            reply = latest["roleReply"]["text"]
            assert latest["studentAnswer"]["text"] == text and reply
            if index == 1:
                assert detail["state"] == "OPEN" and "conversationEnd" not in detail
                assert detail["nextQuestion"]["text"] == reply
                assert detail["phaseCode"] == initial and not detail["nextQuestion"].get("probeKey")
        ended = {"reason": "repeated_hostility", "turn": 2, "message": reply}
        assert latest["actorSource"] == ("script_fallback" if timeout else "mock")
        assert {"c": "换", "i": "面试", "p": "书面"}[scenario[0]] in reply
        assert detail["state"] == "SUBMITTED" and detail["conversationEnd"] == ended
        assert not detail.get("nextQuestion") and not detail["progress"]["canSubmit"]
        assert not {"create_turn", "submit"}.intersection(detail["allowedActions"])
        for route, body in (("/submit", {}), ("/turns", {"modality": "text", "text": "继续"})):
            blocked = client.post(url + route, headers={**headers(client), "If-Match": f'"{detail["revision"]}"'}, json=body)
            assert 400 <= blocked.status_code < 500
        for _ in range(6):
            clock.advance(seconds=10)
            if not worker.run_once():
                break
        assert client.get(url).json()["conversationEnd"] == ended
        report = client.get(url + "/report").json()
        assert report["state"] == "REPORT_READY" and report["generatedBy"]["samples"] == 2
        assert report["conversationEnd"] == client.get(url + "/report/export").json()["conversationEnd"] == ended
        assert report["coverage"]["completedTurns"] == 2 and report["overallScore"] is None
        criteria = {c["code"]: c for c in report["criteria"]}
        if scenario in {"c01", "c03", "c06", "c07", "i07", "i08", "i09"}:
            # 没有对抗或回避追问的锚点。不能把冒犯当成擅自变更、越权承诺或贬低他人动机。
            assert all(c.get("level") is None for c in criteria.values())
        else:
            item = criteria["D5.1" if "D5.1" in criteria else "D5.2"]
            assert item["level"] == 1 and item["action"] and "人身攻击" in item["finding"]
            assert {e["quote"] for e in item["evidence"]} == {"你是傻子", "你就是个傻子"}
        with sqlite_session_factory() as session:
            snapshot = session.scalars(select(AssessmentSnapshot)).one()
            assert snapshot.answer_utterance_ids == [t["studentAnswer"]["utteranceId"] for t in detail["recentTurns"]]


@pytest.mark.parametrize("hold_report_lease", [False, True])
def test_early_end_waits_for_retried_adjudication_before_publishing(
    sqlite_session_factory, contracts, monkeypatch, hold_report_lease,
):
    review = MockJudgeProvider.review
    attempts = []

    def disagree_then_timeout(provider, request):
        attempts.append(request.request_key)
        if len(attempts) == 3:
            raise ProviderTimeout()
        output = review(provider, request)
        item = next(c for c in output.criteria if c.code == "D5.1")
        if len(attempts) == 2:
            item.level = 4
        return output

    monkeypatch.setattr(MockJudgeProvider, "review", disagree_then_timeout)
    with _practice(sqlite_session_factory, contracts, monkeypatch) as journey:
        client, url, clock, worker, detail = journey
        for text in ("你是傻子", "你就是个傻子"):
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": text},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"'},
            )
            assert sent.status_code == 202
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(url).json()
        for _ in range(2):
            assert worker.run_once(batch=1) == 1
        if hold_report_lease:
            # 首次裁决写回后、队列确认前，另一个工作线程可能已经跑完复评。
            report_type = "assessment.report_build"
            initial = worker.queue.claim((report_type,), "other", lease_seconds=300)[0]
            ctx = JobContext(initial.job, initial.lease_token, worker.queue)
            assert worker.handlers[report_type](ctx).ok
        else:
            assert worker.run_once(batch=1) == 1
        assert len(attempts) == 2
        # 第三次评审耗时超过报告的退避间隔，技术重试期间不能发布。
        clock.advance(seconds=60)
        leased = worker.queue.claim(("assessment.judge_score",), "slow", lease_seconds=60)[0]
        ctx = JobContext(leased.job, leased.lease_token, worker.queue)
        assert not worker.handlers["assessment.judge_score"](ctx).ok
        worker.queue.fail(leased.job.id, leased.lease_token, error_code="timeout")
        worker.run_once(batch=1)
        assert client.get(url).json()["state"] == "SUBMITTED"
        clock.advance(seconds=60)
        for _ in range(3):
            worker.run_once(batch=1)
        report = client.get(url + "/report").json()
        assert report["state"] == "REPORT_READY" and report["generatedBy"]["samples"] == 3
        assert next(c for c in report["criteria"] if c["code"] == "D5.1")["level"] == 1
        assert len(attempts) == 4


@pytest.mark.parametrize("report_ready", [False, True])
def test_recovered_actor_job_after_automatic_submission_is_acknowledged_once(
    sqlite_session_factory, contracts, monkeypatch, report_ready,
):
    actor = "training.actor_turn"
    with _practice(sqlite_session_factory, contracts, monkeypatch) as journey:
        client, url, clock, worker, detail = journey
        for index, text in enumerate(("你是傻子", "你就是个傻子")):
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": text},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"'},
            )
            assert sent.status_code == 202, sent.text
            clock.advance(seconds=5)
            if index == 0:
                assert worker.run_once() == 1
                detail = client.get(url).json()

        # 终局已落库，模拟进程在 queue.complete 前退出。
        leased = worker.queue.claim((actor,), "interrupted", lease_seconds=30)[0]
        assert worker.handlers[actor](JobContext(leased.job, leased.lease_token, worker.queue)).ok
        assert client.get(url).json()["state"] == "SUBMITTED"
        if report_ready:
            for _ in range(3):  # 两次评分与报告构建
                assert worker.run_once(batch=1) == 1
            assert client.get(url).json()["state"] == "REPORT_READY"

        def unexpected_dispatch(*args):
            pytest.fail("重领已完成轮次时不应再次调用角色模型")

        monkeypatch.setattr(MockActorProvider, "generate", unexpected_dispatch)
        recovered = Worker(
            worker.settings, queue=JobQueue(sqlite_session_factory, clock=clock),
            handlers={actor: worker.handlers[actor]}, clock=clock,
        )
        clock.advance(seconds=31)
        assert recovered.reap() == 1
        assert recovered.run_once() == 1
        saved = recovered.queue.get(leased.job.id)
        assert saved.state == "succeeded" and saved.result["skipped"] == "turn_already_saved"
        clock.advance(seconds=worker.settings.worker_lease_seconds + 1)
        assert recovered.reap() == 0
        assert recovered.run_once() == 0
        with sqlite_session_factory() as session:
            snapshot = session.scalars(select(AssessmentSnapshot)).one()
            jobs = session.scalars(select(Job).where(Job.job_type == "assessment.judge_score"))
            assert sorted(job.logical_key for job in jobs) == [
                f"snapshot:{snapshot.id}:primary", f"snapshot:{snapshot.id}:resample",
            ]


def test_open_legacy_session_needs_actual_warning_and_business_resumes_where_paused(
    sqlite_session_factory, contracts, monkeypatch,
):
    with _practice(sqlite_session_factory, contracts, monkeypatch) as journey:
        client, url, clock, worker, detail = journey
        phase = detail["phaseCode"]
        lines = ("你是傻子", "你是傻子", "这你不生气？", "对不起，我收回刚才那句话。", "我先确认看板给谁用。")
        for index, text in enumerate(lines):
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": text},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"'},
            )
            assert sent.status_code == 202
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(url).json()
            assert detail["state"] == "OPEN" and detail["phaseCode"] == phase
            if index == 0:
                with sqlite_session_factory() as session:
                    # 模拟升级前的角色从未处理冲突，也没有实际的警告标记。
                    reply = session.scalar(select(Utterance).where(Utterance.kind == UtteranceKind.ROLE_REPLY))
                    reply.quality = {"actorSource": "mock", "nextQuestion": {
                        "phaseCode": phase, "kind": "probe", "probeKey": None,
                    }}
                    reply.text = "能再说清楚一点吗？"
                    session.commit()
            if index < 4:
                assert not detail["nextQuestion"].get("probeKey")
                assert "销售部" not in detail["nextQuestion"]["text"]
        assert detail["nextQuestion"]["probeKey"] == "probe.req.restate"


def test_paused_turn_survives_actor_fallback_and_resumes_at_pending_disclosure(
    sqlite_session_factory, contracts, monkeypatch,
):
    generate = MockActorProvider.generate

    def fail_when_paused(actor, request):
        if request.boundary_pause:
            raise ProviderInvalidOutput("invalid reply")
        return generate(actor, request)

    monkeypatch.setattr(MockActorProvider, "generate", fail_when_paused)
    with _practice(sqlite_session_factory, contracts, monkeypatch) as journey:
        client, url, clock, worker, detail = journey
        phase = detail["phaseCode"]
        lines = ("我先确认用途。", "管理层关注哪些变化？", "？", "随便你", "抱歉，我先核对使用权限。")
        for index, answer in enumerate(lines):
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": answer},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"'},
            )
            assert sent.status_code == 202, sent.text
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(url).json()
            if index in (2, 3):
                assert detail["recentTurns"][-1]["actorSource"] == "script_fallback"
                assert detail["phaseCode"] == phase and not detail["nextQuestion"].get("probeKey")
                assert "销售部" not in detail["nextQuestion"]["text"]
                assert ("问号" if index == 2 else "原因") in detail["nextQuestion"]["text"]
        assert detail["nextQuestion"]["probeKey"] == "probe.req.acceptance"
        assert detail["nextQuestion"]["text"].count("销售部") == 1
        assert detail["phaseCode"] != phase and detail["state"] == "OPEN"


def test_c02_customer_reacts_and_early_report_scores_repeated_nonresponses(
    sqlite_session_factory, contracts, monkeypatch,
):
    with _practice(sqlite_session_factory, contracts, monkeypatch) as journey:
        client, url, clock, worker, detail = journey
        turns = []
        initial_phase = detail["phaseCode"]
        for answer in ANSWERS:
            question = detail["nextQuestion"]
            sent = client.post(
                url + "/turns", json={"modality": "text", "text": answer},
                headers={**headers(client), "If-Match": f'"{detail["revision"]}"'},
            )
            assert sent.status_code == 202, sent.text
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(url).json()
            latest = detail["recentTurns"][-1]
            assert latest["studentAnswer"]["text"] == answer and latest["question"] == question
            assert latest["actorSource"] == "mock" and latest["roleReply"]["text"] == detail["nextQuestion"]["text"]
            assert detail["phaseCode"] == initial_phase and not detail["nextQuestion"].get("probeKey")
            turns.append(latest)

        _assert_customer_replies(turns)
        assert "conversationEnd" not in detail
        assert {"submit", "create_turn"} <= set(detail["allowedActions"])
        submitted = client.post(url + "/submit", headers={**headers(client), "If-Match": f'"{detail["revision"]}"'})
        assert submitted.status_code == 202, submitted.text
        for _ in range(6):
            clock.advance(seconds=10)
            if not worker.run_once():
                break
        result = client.get(url + "/report")
        assert result.status_code == 200, result.text
        report = result.json()
        assert report["state"] == "REPORT_READY" and report["generatedBy"]["samples"] == 2
        assert report["generatedBy"]["judgeModelId"] == DEMO_MODEL
        exported = client.get(url + "/report/export")
        assert exported.status_code == 200, exported.text
        assert exported.json()["criteria"] == report["criteria"]
        _assert_early_report(turns, report)


def _assert_customer_replies(turns):
    replies = [turn["roleReply"]["text"] for turn in turns]
    assert "不满" in replies[0] or "着急" in replies[0]
    assert "生气" in replies[1]
    assert all(not any(word in reply for word in ("权限", "销售部", "运营部", "验收", "梳理", "第一步"))
               for reply in replies)
    assert all("问号" in reply or "标点" in reply for reply in replies[2:])
    assert all("你说" not in reply and "我同意" not in reply for reply in replies)
    assert len(set(replies)) == len(turns)


def _assert_early_report(turns, report):
    coverage = report["coverage"]
    assert coverage["completedTurns"] == 5 < coverage["maxCompletedTurns"]
    assert coverage["observedCriteria"] == 1
    assert report["quality"] == "partial" and report["overallScore"] is None
    dimension = next(d for d in report["dimensions"] if d["code"] == "D5")
    assert dimension["score"] == 0 and dimension["observedCriteria"] == 1
    criterion = next(c for c in report["criteria"] if c["code"] == "D5.1")
    assert criterion["status"] == "observed" and criterion["level"] == 1
    assert criterion["finding"] and criterion["action"] and criterion["example"]
    # 三次相同的问号不能错链到同一个或更早的作答。
    for span, index in zip(criterion["evidence"], (0, 1, 4), strict=True):
        student = turns[index]["studentAnswer"]
        assert span["utteranceId"] == student["utteranceId"]
        segment = next(s for s in student["segments"] if s["segmentId"] == span["segmentId"])
        assert segment["text"][span["startCp"]:span["endCp"]] == span["quote"] == ANSWERS[index]
