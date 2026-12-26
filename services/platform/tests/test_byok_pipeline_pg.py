"""PostgreSQL 真实库 + BYOK 多槽位 + OpenAIStubServer 全链路集成测试。"""

from __future__ import annotations

import importlib.util
import json
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry as SchemaRegistry
from referencing.jsonschema import DRAFT202012
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from career_sim.api.app import create_app
from career_sim.clock import FixedClock, utcnow
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    ModelConnection,
    SessionState,
    TrainingSession,
    Turn,
    TurnState,
)
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import Worker
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderResolver
from career_sim.worker.handlers import build_default_handlers

pytestmark = pytest.mark.postgres

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = REPO_ROOT / "contracts"


def _load_stub_server():
    stub_path = REPO_ROOT / "qa" / "e2e_suite" / "stubs" / "openai_stub.py"
    spec = importlib.util.spec_from_file_location("qa_openai_stub_pg", stub_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.OpenAIStubServer


OpenAIStubServer = _load_stub_server()


class _ClientAddress:
    def __init__(self, app, address: str = "127.0.0.1") -> None:
        self.app = app
        self.address = address

    async def __call__(self, scope, receive, send):
        scope["client"] = (self.address, 12345)
        await self.app(scope, receive, send)


class MemoryCredentials:
    available = True

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def write(self, reference: str, secret: str) -> None:
        self.values[reference] = secret

    def read(self, reference: str) -> str | None:
        return self.values.get(reference)

    def delete(self, reference: str) -> None:
        self.values.pop(reference, None)


def _schema_registry() -> SchemaRegistry:
    reg = SchemaRegistry()
    for path in (CONTRACTS / "schemas").glob("*.json"):
        doc = json.loads(path.read_text(encoding="utf-8"))
        resource = DRAFT202012.create_resource(doc)
        reg = reg.with_resource(path.name, resource)
        reg = reg.with_resource(f"../schemas/{path.name}", resource)
    enums_doc = json.loads((CONTRACTS / "enums.json").read_text(encoding="utf-8"))
    enums_res = DRAFT202012.create_resource(enums_doc)
    reg = reg.with_resource("../enums.json", enums_res)
    reg = reg.with_resource("enums.json", enums_res)
    return reg


def _headers(client: TestClient, *, if_match: str | None = None) -> dict[str, str]:
    csrf = client.get("/api/v1/auth/csrf").json()["csrfToken"]
    out = {
        "X-CSRF-Token": csrf,
        "Idempotency-Key": uuid.uuid4().hex,
        "Origin": "http://127.0.0.1",
    }
    if if_match is not None:
        out["If-Match"] = if_match
    return out


def _configure_3slot_byok(client: TestClient, base_url: str) -> None:
    r_actor = client.put(
        "/api/v1/me/model-connections/actor",
        json={
            "protocol": "chat_completions",
            "baseUrl": base_url,
            "modelId": "stub-actor-model",
            "apiKey": "sk-stub-shared-secret-key",
            "revision": 0,
        },
        headers=_headers(client),
    )
    assert r_actor.status_code == 200, r_actor.text

    r_judge = client.put(
        "/api/v1/me/model-connections/judge",
        json={
            "protocol": "chat_completions",
            "baseUrl": base_url,
            "modelId": "stub-judge-model",
            "copyKeyFromSlot": "actor",
            "revision": 0,
        },
        headers=_headers(client),
    )
    assert r_judge.status_code == 200, r_judge.text

    r_asr = client.put(
        "/api/v1/me/model-connections/asr",
        json={
            "protocol": "audio_transcriptions",
            "baseUrl": base_url,
            "modelId": "stub-asr-model",
            "copyKeyFromSlot": "actor",
            "revision": 0,
        },
        headers=_headers(client),
    )
    assert r_asr.status_code == 200, r_asr.text


def test_byok_3slot_full_pipeline_adjudication_and_report_pg(pg_engine, pg_url, pg_clean, pack, contracts):
    factory = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()

    store = MemoryCredentials()
    settings = Settings.from_env(
        {
            "PLATFORM_DATABASE_URL": pg_url,
            "PLATFORM_ENVIRONMENT": "local",
            "PLATFORM_PROVIDER_MODE": "byok",
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
        }
    )

    with OpenAIStubServer() as stub:
        stub.set_actor_mode("healthy", model="stub-actor-model")
        stub.set_judge_mode("healthy", model="stub-judge-model")
        resolver = ProviderResolver(settings, credential_store=store)
        app = create_app(
            settings,
            session_factory=factory,
            credential_store=store,
            provider_resolver=resolver,
        )
        client = TestClient(_ClientAddress(app), base_url="http://127.0.0.1")

        reg = client.post(
            "/api/v1/auth/register",
            json={"handle": "byok_pg_user", "password": "byok-pg-password-123"},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        assert reg.status_code == 201, reg.text
        _configure_3slot_byok(client, stub.base_url)

        for purpose in ("training_notice", "text_egress"):
            c_res = client.put(
                f"/api/v1/me/consents/{purpose}",
                json={"granted": True, "noticeVersion": "1.0.0"},
                headers=_headers(client),
            )
            assert c_res.status_code == 200

        created = client.post(
            "/api/v1/sessions",
            json={
                "scenarioId": "c01",
                "releaseId": str(seeded.release_id),
                "modality": "text",
            },
            headers=_headers(client),
        )
        assert created.status_code == 201, created.text
        session_id = created.json()["sessionId"]
        rev = created.json()["revision"]

        clock = FixedClock(utcnow())
        queue = JobQueue(factory, clock=clock)
        providers = build_providers(settings)
        handlers = build_default_handlers(
            factory, providers, resolver=resolver, clock=clock, include_demo=False
        )
        worker = Worker(settings, queue=queue, handlers=handlers, clock=clock)

        # 进行 4 轮对话（含 1 轮 leak_hidden_ref -> script_fallback，验证主路径和降级）
        answers = [
            "王经理，非常抱歉带来不便，这次交付预计晚两天，会影响您周四的验收计划。",
            "我们的核心流程可以在周四前先稳定上线，非关键统计报表延后两天并安排专人跟进。",
            "每天下午五点我会同步进展给您，同时提供回滚预案，若周四上午未通过即切换旧版本。",
            "请您确认周四下午两点由技术负责人张工向您交付核心流程验收清单和监控链接。",
        ]
        for idx, ans in enumerate(answers):
            if idx == 1:
                leak_text = str((pack.hidden_references or [{}])[0].get("summary", ""))
                stub.set_actor_mode(
                    "leak_hidden_ref",
                    model="stub-actor-model",
                    hidden_leak_text=leak_text or None,
                )
            else:
                stub.set_actor_mode("healthy", model="stub-actor-model")
            t_res = client.post(
                f"/api/v1/sessions/{session_id}/turns",
                json={"modality": "text", "text": ans},
                headers=_headers(client, if_match=f'"{rev}"'),
            )
            assert t_res.status_code == 202, t_res.text
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            detail = client.get(f"/api/v1/sessions/{session_id}").json()
            rev = detail["revision"]
            if idx == 1:
                with factory() as s:
                    last_turn = s.execute(
                        select(Turn).where(Turn.session_id == uuid.UUID(session_id)).order_by(Turn.ordinal.desc())
                    ).scalars().first()
                    assert last_turn is not None
                    assert last_turn.state == TurnState.COMPLETE.value
                    assert last_turn.role_mode == "script_fallback"

        # 提交并冻结 BYOK 运行时配置（不再依赖 mock-poc-01）
        sub = client.post(
            f"/api/v1/sessions/{session_id}/submit",
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert sub.status_code == 202, sub.text
        snapshot_id = uuid.UUID(sub.json()["snapshotId"])
        with factory() as s:
            snap = s.get(AssessmentSnapshot, snapshot_id)
            assert snap is not None
            assert snap.provider_profile["profileId"] == "byok-openai-compatible-rev-v3"
            assert snap.provider_profile["source"] == "byok"
            assert snap.provider_profile["judge"]["modelId"] == "stub-judge-model"

        # 双采样触发分歧 (level 5 vs 2) → ReportBuildHandler 入队第 3 轮 adjudicate → 解决并发布
        stub.set_judge_mode(
            "healthy",
            model="stub-judge-model",
            queue=[
                {"mode": "healthy", "default_level": 5},
                {"mode": "healthy", "default_level": 2},
                {"mode": "healthy", "default_level": 4},
            ],
        )
        for _ in range(12):
            clock.advance(seconds=10)
            if worker.run_once() == 0:
                break

        with factory() as s:
            samples = {
                row.slot: row
                for row in s.execute(
                    select(AssessmentSample).where(AssessmentSample.snapshot_id == snapshot_id)
                )
                .scalars()
                .all()
            }
            assert set(samples) == {"primary", "resample", "adjudicate"}
            assert all(row.status == "succeeded" for row in samples.values())
            training = s.get(TrainingSession, uuid.UUID(session_id))
            assert training is not None
            assert training.state == SessionState.REPORT_READY.value

        rep_res = client.get(f"/api/v1/sessions/{session_id}/report")
        assert rep_res.status_code == 200, rep_res.text
        report = rep_res.json()
        assert report["comparisonKey"]["providerProfileId"] == "byok-openai-compatible-rev-v3"
        assert report["generatedBy"]["providerProfileId"] == "byok-openai-compatible-rev-v3"
        # 真正使用过的型号仍见于本轮记录与冻结配置。第二轮的模型输出被舍弃，
        # 学生实际看到的是预设话术，不能把整场标为同一外部模型。
        assert snap.provider_profile["actor"]["modelId"] == "stub-actor-model"
        assert detail["recentTurns"][0]["actorModelId"] == "stub-actor-model"
        assert detail["recentTurns"][1]["actorSource"] == "script_fallback"
        assert report["generatedBy"]["actorProvider"] == "mixed"
        assert report["generatedBy"]["actorModelId"] == "mixed"
        assert report["generatedBy"]["judgeModelId"] == "stub-judge-model"
        assert report["generatedBy"]["samples"] == 3

        report_schema = json.loads((CONTRACTS / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
        Draft202012Validator(report_schema, registry=_schema_registry()).validate(report)


def test_byok_mid_evaluation_drift_rejects_scoring_pg(pg_engine, pg_url, pg_clean, pack, contracts):
    factory = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()

    store = MemoryCredentials()
    settings = Settings.from_env(
        {
            "PLATFORM_DATABASE_URL": pg_url,
            "PLATFORM_ENVIRONMENT": "local",
            "PLATFORM_PROVIDER_MODE": "byok",
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
        }
    )

    with OpenAIStubServer() as stub:
        stub.set_actor_mode("healthy", model="stub-actor-model")
        stub.set_judge_mode("healthy", model="stub-judge-model")
        resolver = ProviderResolver(settings, credential_store=store)
        app = create_app(
            settings,
            session_factory=factory,
            credential_store=store,
            provider_resolver=resolver,
        )
        client = TestClient(_ClientAddress(app), base_url="http://127.0.0.1")

        client.post(
            "/api/v1/auth/register",
            json={"handle": "byok_drift_user", "password": "byok-pg-password-123"},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        _configure_3slot_byok(client, stub.base_url)
        for purpose in ("training_notice", "text_egress"):
            client.put(
                f"/api/v1/me/consents/{purpose}",
                json={"granted": True, "noticeVersion": "1.0.0"},
                headers=_headers(client),
            )

        created = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": str(seeded.release_id), "modality": "text"},
            headers=_headers(client),
        )
        session_id = created.json()["sessionId"]
        rev = created.json()["revision"]

        clock = FixedClock(utcnow())
        queue = JobQueue(factory, clock=clock)
        providers = build_providers(settings)
        handlers = build_default_handlers(
            factory, providers, resolver=resolver, clock=clock, include_demo=False
        )
        worker = Worker(settings, queue=queue, handlers=handlers, clock=clock)

        for idx in range(pack.min_completed_turns):
            res = client.post(
                f"/api/v1/sessions/{session_id}/turns",
                json={"modality": "text", "text": f"第{idx + 1}轮方案说明：周四先交付核心功能。"},
                headers=_headers(client, if_match=f'"{rev}"'),
            )
            assert res.status_code == 202
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]

        sub = client.post(
            f"/api/v1/sessions/{session_id}/submit",
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert sub.status_code == 202

        # 提交后立即修改 judge 槽位模型 → 评分作业必须拒绝派发并置为 SCORE_FAILED
        upd = client.put(
            "/api/v1/me/model-connections/judge",
            json={
                "protocol": "chat_completions",
                "baseUrl": stub.base_url,
                "modelId": "stub-judge-changed",
                "revision": 1,
            },
            headers=_headers(client),
        )
        assert upd.status_code == 200

        with factory() as s:
            conn = s.execute(select(ModelConnection).where(ModelConnection.slot == "judge")).scalar_one()
            assert conn.model_id == "stub-judge-changed"

        clock.advance(seconds=5)
        assert worker.run_once() == 1
        with factory() as s:
            training = s.get(TrainingSession, uuid.UUID(session_id))
            assert training is not None
            assert training.state == SessionState.SCORE_FAILED.value
