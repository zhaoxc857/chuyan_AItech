"""PostgreSQL 真实库 + OpenAIStubServer 语音/ASR/声学指标全链路与评分隔离测试。"""

from __future__ import annotations

import importlib.util
import io
import json
import math
import struct
import sys
import uuid
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator
from referencing import Registry as SchemaRegistry
from referencing.jsonschema import DRAFT202012
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from career_sim.api.app import create_app
from career_sim.audio import MAX_AUDIO_BYTES, load_audio
from career_sim.clock import FixedClock, utcnow
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AudioStaging,
    AudioStagingStatus,
    Job,
    JobState,
    TrainingSession,
    Turn,
    TurnState,
    Utterance,
    UtteranceKind,
)
from career_sim.jobs.queue import EnqueueRequest, JobQueue
from career_sim.jobs.worker import JobContext, Worker
from career_sim.providers.base import ProviderError, ProviderErrorKind
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderResolver
from career_sim.worker.handlers import AsrTranscribeHandler, build_default_handlers

pytestmark = pytest.mark.postgres

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = REPO_ROOT / "contracts"


def _load_stub_server():
    stub_path = REPO_ROOT / "qa" / "e2e_suite" / "stubs" / "openai_stub.py"
    spec = importlib.util.spec_from_file_location("qa_openai_stub_voice_pg", stub_path)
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


def _headers(client: TestClient, *, if_match: str | None = None, idem_key: str | None = None) -> dict[str, str]:
    csrf = client.get("/api/v1/auth/csrf").json()["csrfToken"]
    out = {
        "X-CSRF-Token": csrf,
        "Idempotency-Key": idem_key or uuid.uuid4().hex,
        "Origin": "http://127.0.0.1",
    }
    if if_match is not None:
        out["If-Match"] = if_match
    return out


def _make_wav(segments: list[tuple[float, float]], framerate: int = 8000) -> bytes:
    buf = io.BytesIO()
    raw = bytearray()
    for dur_sec, amp in segments:
        nframes = int(round(dur_sec * framerate))
        for i in range(nframes):
            val = amp * math.sin(2.0 * math.pi * 440.0 * (i / framerate)) if amp > 0 else 0.0
            sample = max(-32768, min(32767, int(round(val * 32767.0))))
            raw.extend(struct.pack("<h", sample))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(framerate)
        wf.writeframes(bytes(raw))
    return buf.getvalue()


def _configure_3slot_byok(client: TestClient, base_url: str) -> None:
    # 同时验证含 @ 与 + 的模型 ID 可正常保存
    r_actor = client.put(
        "/api/v1/me/model-connections/actor",
        json={
            "protocol": "chat_completions",
            "baseUrl": base_url,
            "modelId": "org/stub-actor@2026+v1",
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


def _setup_env(pg_engine, pg_url: str, tmp_path: Path, pack, contracts, stub):
    factory = sessionmaker(bind=pg_engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()

    store = MemoryCredentials()
    staging_dir = tmp_path / "audio_staging"
    settings = Settings.from_env(
        {
            "PLATFORM_DATABASE_URL": pg_url,
            "PLATFORM_ENVIRONMENT": "local",
            "PLATFORM_PROVIDER_MODE": "byok",
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir),
        }
    )
    resolver = ProviderResolver(
        settings,
        credential_store=store,
        audio_loader=lambda key: load_audio(settings, key),
    )
    app = create_app(
        settings,
        session_factory=factory,
        credential_store=store,
        provider_resolver=resolver,
    )
    client = TestClient(_ClientAddress(app), base_url="http://127.0.0.1")
    clock = FixedClock(utcnow())
    queue = JobQueue(factory, clock=clock)
    providers = build_providers(settings)
    handlers = build_default_handlers(
        factory,
        providers,
        resolver=resolver,
        clock=clock,
        include_demo=False,
        settings=settings,
    )
    worker = Worker(settings, queue=queue, handlers=handlers, clock=clock)
    return factory, seeded, settings, staging_dir, client, clock, worker


def test_voice_asr_full_pipeline_and_score_isolation_pg(
    pg_engine, pg_url, pg_clean, pack, contracts, tmp_path: Path
) -> None:
    reg = _schema_registry()
    turn_schema = json.loads((CONTRACTS / "schemas" / "api-turn.schema.json").read_text(encoding="utf-8"))
    report_schema = json.loads((CONTRACTS / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
    turn_validator = Draft202012Validator(turn_schema, registry=reg)
    report_validator = Draft202012Validator(report_schema, registry=reg)

    with OpenAIStubServer() as stub:
        stub.set_actor_mode("healthy", model="org/stub-actor@2026+v1")
        stub.set_judge_mode("healthy", model="stub-judge-model", default_level=4)
        factory, seeded, _settings, staging_dir, client, clock, worker = _setup_env(
            pg_engine, pg_url, tmp_path, pack, contracts, stub
        )

        # 1. 注册并先仅授予 text_egress，验证语音通道门禁 403 CONSENT_REQUIRED
        reg_res = client.post(
            "/api/v1/auth/register",
            json={"handle": "voice_pg_user", "password": "voice-pg-password-123"},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        )
        assert reg_res.status_code == 201
        _configure_3slot_byok(client, stub.base_url)

        for purpose in ("training_notice", "text_egress"):
            assert client.put(
                f"/api/v1/me/consents/{purpose}",
                json={"granted": True, "noticeVersion": "1.0.0"},
                headers=_headers(client),
            ).status_code == 200

        # 创建语音会话（未授权 voice_asr_egress 时允许建会话，但发起语音轮次必须 403）
        v_sess = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": str(seeded.release_id), "modality": "voice"},
            headers=_headers(client),
        )
        assert v_sess.status_code == 201, v_sess.text
        v_session_id = v_sess.json()["sessionId"]
        v_rev = v_sess.json()["revision"]

        denied_turn = client.post(
            f"/api/v1/sessions/{v_session_id}/turns",
            json={"modality": "voice"},
            headers=_headers(client, if_match=f'"{v_rev}"'),
        )
        assert denied_turn.status_code == 403
        assert denied_turn.json()["code"] == "CONSENT_REQUIRED"

        # 授予 voice_asr_egress
        assert client.put(
            "/api/v1/me/consents/voice_asr_egress",
            json={"granted": True, "noticeVersion": "1.0.0"},
            headers=_headers(client),
        ).status_code == 200

        confirmed_answers = [
            "王经理，非常抱歉带来不便，这次交付预计晚两天，会影响您周四的验收计划。",
            "我们的核心流程可以在周四前先稳定上线，非关键统计报表延后两天并安排专人跟进。",
            "每天下午五点我会同步进展给您，同时提供回滚预案，若周四上午未通过即切换旧版本。",
            "请您确认周四下午两点由技术负责人张工向您交付核心流程验收清单和监控链接。",
        ]
        wav_payload = _make_wav([(0.6, 0.35), (0.35, 0.0), (0.6, 0.35)])
        webm_payload = b"\x1a\x45\xdf\xa3" + b"\x00" * 64

        for idx, confirmed_text in enumerate(confirmed_answers):
            t_init = client.post(
                f"/api/v1/sessions/{v_session_id}/turns",
                json={"modality": "voice"},
                headers=_headers(client, if_match=f'"{v_rev}"'),
            )
            assert t_init.status_code == 202, t_init.text
            t_body = t_init.json()
            assert t_body["state"] == "ASR_PENDING"
            assert t_body["uploadUrl"] == f"/api/v1/sessions/{v_session_id}/turns/{t_body['turnId']}/audio"
            turn_id = t_body["turnId"]
            v_rev = t_body["revision"]

            if idx == 2:
                # 第 3 轮：模拟 ASR 失败 (empty_text) -> FAILED -> typed_recovery（不计入声学样本数）
                stub.set_asr_mode("empty_text")
                up_res = client.post(
                    t_body["uploadUrl"],
                    files={"file": ("turn.wav", wav_payload, "audio/wav")},
                    headers=_headers(client, if_match=f'"{v_rev}"'),
                )
                assert up_res.status_code == 202, up_res.text
                v_rev = up_res.json()["revision"]

                clock.advance(seconds=5)
                assert worker.run_once() == 1
                clock.advance(seconds=5)
                assert worker.run_once() == 1
                assert list(staging_dir.glob("*")) == []
                failed_detail = client.get(f"/api/v1/sessions/{v_session_id}/turns/{turn_id}").json()
                turn_validator.validate(failed_detail)
                assert failed_detail["state"] == "FAILED"
                assert "asrDraft" not in failed_detail

                conf_res = client.put(
                    f"/api/v1/sessions/{v_session_id}/turns/{turn_id}/confirm",
                    json={"text": confirmed_text, "source": "typed_recovery"},
                    headers=_headers(client, if_match=f'"{v_rev}"'),
                )
                assert conf_res.status_code == 202, conf_res.text
            else:
                draft_text = f"嗯，{confirmed_text}" if idx == 0 else "那个，这是初步转写草稿。"
                stub.set_asr_mode("healthy", text=draft_text)
                if idx == 1:
                    # 第 2 轮使用 WebM 压缩格式 + durationMs
                    files = {"file": ("turn.webm", webm_payload, "audio/webm;codecs=opus")}
                    data = {"durationMs": "4500"}
                else:
                    files = {"file": ("turn.wav", wav_payload, "audio/wav")}
                    data = {}

                idem = uuid.uuid4().hex
                up_headers = _headers(client, if_match=f'"{v_rev}"', idem_key=idem)
                if idx == 0:
                    boundary = "----careerSimTestBoundary123"
                    raw_multipart = (
                        f"--{boundary}\r\n"
                        'Content-Disposition: form-data; name="file"; filename="turn.wav"\r\n'
                        "Content-Type: audio/wav\r\n\r\n"
                    ).encode() + wav_payload + f"\r\n--{boundary}--\r\n".encode()
                    mp_headers = {
                        **up_headers,
                        "Content-Type": f"multipart/form-data; boundary={boundary}",
                    }
                    up_res = client.post(t_body["uploadUrl"], content=raw_multipart, headers=mp_headers)
                    assert up_res.status_code == 202, up_res.text
                    v_rev = up_res.json()["revision"]

                    # 同字节 + 同 Idempotency-Key -> 202 幂等重放
                    replay_res = client.post(t_body["uploadUrl"], content=raw_multipart, headers=mp_headers)
                    assert replay_res.status_code == 202
                    assert replay_res.json() == up_res.json()

                    # 不同字节 + 同 Idempotency-Key -> 409 IDEMPOTENCY_CONFLICT
                    diff_multipart = raw_multipart + b" "
                    conflict_res = client.post(t_body["uploadUrl"], content=diff_multipart, headers=mp_headers)
                    assert conflict_res.status_code == 409
                    assert conflict_res.json()["code"] == "IDEMPOTENCY_CONFLICT"
                else:
                    up_res = client.post(t_body["uploadUrl"], files=files, data=data, headers=up_headers)
                    assert up_res.status_code == 202, up_res.text
                    v_rev = up_res.json()["revision"]

                dup_res = client.post(
                    t_body["uploadUrl"],
                    files=files,
                    data=data,
                    headers=_headers(client, if_match=f'"{v_rev}"'),
                )
                assert dup_res.status_code == 409

                # 执行 AsrTranscribeHandler
                clock.advance(seconds=5)
                assert worker.run_once() == 1

                # 执行自动入队的 maintenance.purge_audio，验证物理文件已被删除
                clock.advance(seconds=5)
                assert worker.run_once() == 1
                assert list(staging_dir.glob("*")) == []

                review_detail = client.get(f"/api/v1/sessions/{v_session_id}/turns/{turn_id}").json()
                turn_validator.validate(review_detail)
                assert review_detail["state"] == "TRANSCRIPT_REVIEW"
                assert all(u["utteranceId"] != f"draft-0{idx + 1}" for u in review_detail["utterances"])
                assert "asrDraft" in review_detail
                assert review_detail["asrDraft"]["text"] == draft_text
                assert "quality" not in review_detail["asrDraft"]
                assert review_detail["asrDraft"]["acoustic"]["pauseCount"] == (1 if idx != 1 else 0)

                conf_res = client.put(
                    f"/api/v1/sessions/{v_session_id}/turns/{turn_id}/confirm",
                    json={"text": confirmed_text, "source": "corrected_asr"},
                    headers=_headers(client, if_match=f'"{v_rev}"'),
                )
                assert conf_res.status_code == 202, conf_res.text

                # 确认后 asrDraft 不再返回
                after_conf = client.get(f"/api/v1/sessions/{v_session_id}/turns/{turn_id}").json()
                turn_validator.validate(after_conf)
                assert "asrDraft" not in after_conf

            # 运行 ActorTurnHandler
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            s_detail = client.get(f"/api/v1/sessions/{v_session_id}").json()
            v_rev = s_detail["revision"]

        # 提交并完成语音会话评分与报告发布
        v_sub = client.post(
            f"/api/v1/sessions/{v_session_id}/submit",
            headers=_headers(client, if_match=f'"{v_rev}"'),
        )
        assert v_sub.status_code == 202, v_sub.text
        for _ in range(15):
            clock.advance(seconds=10)
            if worker.run_once() == 0:
                break

        v_report_res = client.get(f"/api/v1/sessions/{v_session_id}/report")
        assert v_report_res.status_code == 200, v_report_res.text
        v_report = v_report_res.json()
        report_validator.validate(v_report)
        assert "auxiliaryMetrics" in v_report
        acoustic = v_report["auxiliaryMetrics"]["acoustic"]
        assert acoustic["sampleCount"] == 3  # 4 轮中第 3 轮为 typed_recovery，不计入声学样本
        assert acoustic["pauseCount"] == 2  # 第 1、4 轮各 1 个停顿，第 2 轮 WebM 为 0
        assert acoustic["speechRateCharsPerMin"] > 0.0
        assert "notice" in acoustic  # 第 2 轮压缩编码提示被汇总

        v_export_res = client.get(f"/api/v1/sessions/{v_session_id}/report/export")
        assert v_export_res.status_code == 200, v_export_res.text
        v_export = v_export_res.json()
        assert v_export["auxiliaryMetrics"] == v_report["auxiliaryMetrics"]

        # 2. 数学评分隔离证明：完全相同已确认文本的纯文字会话应产生 100% 相同的维度分、综合分与指标
        t_sess = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": str(seeded.release_id), "modality": "text"},
            headers=_headers(client),
        )
        assert t_sess.status_code == 201
        t_session_id = t_sess.json()["sessionId"]
        t_rev = t_sess.json()["revision"]
        for ans in confirmed_answers:
            tr = client.post(
                f"/api/v1/sessions/{t_session_id}/turns",
                json={"modality": "text", "text": ans},
                headers=_headers(client, if_match=f'"{t_rev}"'),
            )
            assert tr.status_code == 202
            clock.advance(seconds=5)
            assert worker.run_once() == 1
            t_rev = client.get(f"/api/v1/sessions/{t_session_id}").json()["revision"]

        assert client.post(
            f"/api/v1/sessions/{t_session_id}/submit",
            headers=_headers(client, if_match=f'"{t_rev}"'),
        ).status_code == 202
        for _ in range(15):
            clock.advance(seconds=10)
            if worker.run_once() == 0:
                break

        t_report = client.get(f"/api/v1/sessions/{t_session_id}/report").json()
        report_validator.validate(t_report)
        assert "auxiliaryMetrics" not in t_report
        assert v_report["overallScore"] == t_report["overallScore"]
        assert v_report["dimensions"] == t_report["dimensions"]
        assert v_report["criteria"] == t_report["criteria"]


def test_voice_upload_limits_discard_and_privacy_physical_deletion_pg(
    pg_engine, pg_url, pg_clean, pack, contracts, tmp_path: Path
) -> None:
    with OpenAIStubServer() as stub:
        stub.set_actor_mode("healthy", model="org/stub-actor@2026+v1")
        stub.set_asr_mode("healthy", text="准备放弃的转写文本。")
        factory, seeded, _settings, staging_dir, client, clock, worker = _setup_env(
            pg_engine, pg_url, tmp_path, pack, contracts, stub
        )

        assert client.post(
            "/api/v1/auth/register",
            json={"handle": "voice_cleanup_u", "password": "voice-cleanup-pwd-123"},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        ).status_code == 201
        _configure_3slot_byok(client, stub.base_url)
        for purpose in ("training_notice", "text_egress", "voice_asr_egress"):
            assert client.put(
                f"/api/v1/me/consents/{purpose}",
                json={"granted": True, "noticeVersion": "1.0.0"},
                headers=_headers(client),
            ).status_code == 200

        s_res = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": str(seeded.release_id), "modality": "voice"},
            headers=_headers(client),
        )
        assert s_res.status_code == 201
        session_id = s_res.json()["sessionId"]
        rev = s_res.json()["revision"]

        # 初始化文字轮次不能传 /audio
        text_turn = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "text", "text": "文字轮次内容。"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert text_turn.status_code == 202
        bad_audio_on_text = client.post(
            f"/api/v1/sessions/{session_id}/turns/{text_turn.json()['turnId']}/audio",
            files={"file": ("a.wav", _make_wav([(0.5, 0.2)]), "audio/wav")},
            headers=_headers(client, if_match=f'"{text_turn.json()["revision"]}"'),
        )
        assert bad_audio_on_text.status_code == 422
        clock.advance(seconds=5)
        assert worker.run_once() == 1
        rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]

        # 新建语音轮次并测试超限/格式拦截（包括中间件 413 的 X-Request-Id 与 Cache-Control）
        vt = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "voice"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert vt.status_code == 202
        turn_id = vt.json()["turnId"]
        upload_url = vt.json()["uploadUrl"]
        rev = vt.json()["revision"]

        oversized = client.post(
            upload_url,
            files={"file": ("big.wav", b"RIFF\x00\x00\x00\x00WAVE" + b"\x00" * (MAX_AUDIO_BYTES + 300_000), "audio/wav")},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert oversized.status_code == 413
        assert oversized.json()["code"] == "AUDIO_TOO_LARGE"
        assert oversized.headers.get("X-Request-Id")
        assert oversized.headers.get("Cache-Control") == "no-store"

        bad_magic = client.post(
            upload_url,
            files={"file": ("fake.wav", b"NOT_A_WAV" * 10, "audio/wav")},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert bad_magic.status_code == 415
        assert bad_magic.json()["code"] == "AUDIO_FORMAT_UNSUPPORTED"

        # 正常上传 -> AsrTranscribeHandler -> discard_turn -> PurgeAudioHandler 物理删除
        wav_bytes = _make_wav([(0.6, 0.3), (0.3, 0.0), (0.6, 0.3)])
        up = client.post(
            upload_url,
            files={"file": ("ok.wav", wav_bytes, "audio/wav")},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert up.status_code == 202
        rev = up.json()["revision"]
        staged_files = list(staging_dir.glob("*"))
        assert len(staged_files) == 1

        clock.advance(seconds=5)
        assert worker.run_once() == 1

        # 放弃轮次 + 运行 PurgeAudioHandler
        disc = client.post(
            f"/api/v1/sessions/{session_id}/turns/{turn_id}/discard",
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert disc.status_code == 204
        for _ in range(3):
            clock.advance(seconds=5)
            if worker.run_once() == 0:
                break
        assert list(staging_dir.glob("*")) == []
        with factory() as s:
            row = s.execute(select(AudioStaging).where(AudioStaging.turn_id == uuid.UUID(turn_id))).scalar_one()
            assert row.status == AudioStagingStatus.PURGED.value

        # 再建一轮上传后直接 delete_session -> PurgePrivacyHandler 必须删除物理文件
        rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]
        vt2 = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "voice"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert vt2.status_code == 202
        rev = vt2.json()["revision"]
        up2 = client.post(
            vt2.json()["uploadUrl"],
            files={"file": ("ok2.wav", wav_bytes, "audio/wav")},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert up2.status_code == 202
        rev = up2.json()["revision"]
        assert len(list(staging_dir.glob("*"))) == 1

        del_res = client.delete(
            f"/api/v1/sessions/{session_id}",
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert del_res.status_code == 202
        for _ in range(5):
            clock.advance(seconds=5)
            if worker.run_once() == 0:
                break
        assert list(staging_dir.glob("*")) == []
        with factory() as s:
            assert s.execute(select(TrainingSession)).scalars().all() == []
            assert s.execute(select(AudioStaging)).scalars().all() == []


def test_voice_asr_retryable_failure_typed_recovery_race_pg(
    pg_engine, pg_url, pg_clean, pack, contracts, tmp_path: Path
) -> None:
    reg = _schema_registry()
    report_schema = json.loads((CONTRACTS / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
    report_validator = Draft202012Validator(report_schema, registry=reg)

    with OpenAIStubServer() as stub:
        stub.set_actor_mode("healthy", model="org/stub-actor@2026+v1")
        stub.set_judge_mode("healthy", model="stub-judge-model", default_level=4)
        factory, seeded, settings, staging_dir, client, clock, worker = _setup_env(
            pg_engine, pg_url, tmp_path, pack, contracts, stub
        )

        assert client.post(
            "/api/v1/auth/register",
            json={"handle": "voice_race_user", "password": "voice-race-pwd-123"},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        ).status_code == 201
        _configure_3slot_byok(client, stub.base_url)
        for purpose in ("training_notice", "text_egress", "voice_asr_egress"):
            assert client.put(
                f"/api/v1/me/consents/{purpose}",
                json={"granted": True, "noticeVersion": "1.0.0"},
                headers=_headers(client),
            ).status_code == 200

        s_res = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": str(seeded.release_id), "modality": "voice"},
            headers=_headers(client),
        )
        assert s_res.status_code == 201
        session_id = s_res.json()["sessionId"]
        rev = s_res.json()["revision"]

        t_init = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "voice"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert t_init.status_code == 202
        turn_id = t_init.json()["turnId"]
        upload_url = t_init.json()["uploadUrl"]
        rev = t_init.json()["revision"]

        wav_payload = _make_wav([(0.6, 0.35), (0.35, 0.0), (0.6, 0.35)])
        stub.set_asr_mode("http_500")
        up_res = client.post(
            upload_url,
            files={"file": ("race.wav", wav_payload, "audio/wav")},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert up_res.status_code == 202
        rev = up_res.json()["revision"]

        # 第 1 次 ASR 尝试遭遇可重试错误 (500) -> 轮次进 FAILED，作业回到 pending 等待重试
        clock.advance(seconds=5)
        assert worker.run_once() == 1
        assert len(list(staging_dir.glob("*"))) == 1
        with factory() as s:
            turn_row = s.get(Turn, uuid.UUID(turn_id))
            assert turn_row is not None
            assert turn_row.state == TurnState.FAILED.value
            asr_job = s.execute(
                select(Job).where(
                    Job.job_type == "training.asr_transcribe",
                    Job.logical_key == f"turn:{turn_id}",
                )
            ).scalar_one()
            assert asr_job.state == JobState.PENDING.value
            assert asr_job.attempts == 1

        # 用户选择 typed_recovery：必须取消待重试的 training.asr_transcribe 作业并触发音频清理
        conf_res = client.put(
            f"/api/v1/sessions/{session_id}/turns/{turn_id}/confirm",
            json={"text": "王经理您好，核心流程将在周四按期上线，完整报表顺延两天同步。", "source": "typed_recovery"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert conf_res.status_code == 202, conf_res.text
        with factory() as s:
            asr_job = s.execute(
                select(Job).where(
                    Job.job_type == "training.asr_transcribe",
                    Job.logical_key == f"turn:{turn_id}",
                )
            ).scalar_one()
            assert asr_job.state == JobState.CANCELLED.value
            assert asr_job.last_error_code == "typed_recovery"

        # 将 stub 恢复为健康并跑完队列（ActorTurnHandler + PurgeAudioHandler）
        stub.set_asr_mode("healthy", text="迟到的转写草稿不应写入。")
        asr_reqs_before = sum(1 for req in stub.requests if req.path.endswith("/audio/transcriptions"))
        for _ in range(10):
            clock.advance(seconds=30)
            if worker.run_once() == 0:
                break

        assert list(staging_dir.glob("*")) == []
        asr_reqs_after = sum(1 for req in stub.requests if req.path.endswith("/audio/transcriptions"))
        assert asr_reqs_after == asr_reqs_before

        with factory() as s:
            turn_row = s.get(Turn, uuid.UUID(turn_id))
            assert turn_row is not None
            assert turn_row.state == TurnState.COMPLETE.value
            drafts = s.execute(
                select(Utterance).where(
                    Utterance.turn_id == uuid.UUID(turn_id),
                    Utterance.kind == UtteranceKind.ASR_DRAFT.value,
                )
            ).scalars().all()
            assert drafts == []

        # 显式重放一个处于 leased 的 AsrTranscribeHandler 上下文：不得调用 ASR、不得改写 Turn/Utterance
        replay_queue = JobQueue(factory, clock=clock)
        with factory() as s:
            replay_job, _ = replay_queue.enqueue_next_generation(
                s,
                EnqueueRequest(
                    job_type="training.asr_transcribe",
                    logical_key=f"turn:{turn_id}",
                    payload={"turnId": turn_id, "sessionId": session_id},
                    target_kind="training_session",
                    target_id=uuid.UUID(session_id),
                ),
            )
            s.commit()
            replay_job_id = replay_job.id
        leased = replay_queue.claim(("training.asr_transcribe",), "test-replay-worker")
        assert len(leased) == 1 and leased[0].job.id == replay_job_id
        asr_handler = worker.handlers["training.asr_transcribe"]
        assert isinstance(asr_handler, AsrTranscribeHandler)
        replay_ctx = JobContext(job=leased[0].job, lease_token=leased[0].lease_token, queue=replay_queue)
        replay_result = asr_handler(replay_ctx)
        assert replay_result.ok is False
        assert replay_result.error_code == "turn_already_confirmed"
        assert replay_result.retryable is False
        assert sum(1 for req in stub.requests if req.path.endswith("/audio/transcriptions")) == asr_reqs_before

        # 直接验证 _mark_failed 也不会把已确认/完成轮次改写回 FAILED
        marked = asr_handler._mark_failed(
            replay_ctx,
            uuid.UUID(turn_id),
            None,
            ProviderError("late timeout", kind=ProviderErrorKind.TIMEOUT, retryable=True),
        )
        assert marked is False
        replay_queue.cancel("training.asr_transcribe", logical_key=f"turn:{turn_id}", reason="test_done")

        with factory() as s:
            turn_row = s.get(Turn, uuid.UUID(turn_id))
            assert turn_row is not None
            assert turn_row.state == TurnState.COMPLETE.value
            drafts = s.execute(
                select(Utterance).where(
                    Utterance.turn_id == uuid.UUID(turn_id),
                    Utterance.kind == UtteranceKind.ASR_DRAFT.value,
                )
            ).scalars().all()
            assert drafts == []

        # 会话可正常提交并完成评分报告
        rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]
        sub_res = client.post(
            f"/api/v1/sessions/{session_id}/submit",
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert sub_res.status_code == 202, sub_res.text
        for _ in range(15):
            clock.advance(seconds=10)
            if worker.run_once() == 0:
                break
        rep_res = client.get(f"/api/v1/sessions/{session_id}/report")
        assert rep_res.status_code == 200, rep_res.text
        report_validator.validate(rep_res.json())


def test_voice_asr_whitespace_transcript_rejected_pg(
    pg_engine, pg_url, pg_clean, pack, contracts, tmp_path: Path
) -> None:
    with OpenAIStubServer() as stub:
        stub.set_actor_mode("healthy", model="org/stub-actor@2026+v1")
        factory, seeded, _settings, staging_dir, client, clock, worker = _setup_env(
            pg_engine, pg_url, tmp_path, pack, contracts, stub
        )

        assert client.post(
            "/api/v1/auth/register",
            json={"handle": "voice_ws_user", "password": "voice-ws-pwd-123"},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        ).status_code == 201
        _configure_3slot_byok(client, stub.base_url)
        for purpose in ("training_notice", "text_egress", "voice_asr_egress"):
            assert client.put(
                f"/api/v1/me/consents/{purpose}",
                json={"granted": True, "noticeVersion": "1.0.0"},
                headers=_headers(client),
            ).status_code == 200

        s_res = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": str(seeded.release_id), "modality": "voice"},
            headers=_headers(client),
        )
        assert s_res.status_code == 201
        session_id = s_res.json()["sessionId"]
        rev = s_res.json()["revision"]
        wav_payload = _make_wav([(0.6, 0.35), (0.35, 0.0), (0.6, 0.35)])

        # 1. ASR 返回纯空白字符串 -> 必须按 ASR_UNRECOGNIZED 进入 FAILED（不得进入 TRANSCRIPT_REVIEW）
        t1 = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "voice"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert t1.status_code == 202
        t1_id = t1.json()["turnId"]
        rev = t1.json()["revision"]
        stub.set_asr_mode("healthy", text="   \n\t  ")
        up1 = client.post(
            t1.json()["uploadUrl"],
            files={"file": ("ws.wav", wav_payload, "audio/wav")},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert up1.status_code == 202
        rev = up1.json()["revision"]
        for _ in range(5):
            clock.advance(seconds=5)
            if worker.run_once() == 0:
                break
        assert list(staging_dir.glob("*")) == []
        t1_detail = client.get(f"/api/v1/sessions/{session_id}/turns/{t1_id}").json()
        assert t1_detail["state"] == "FAILED"
        assert t1_detail["failure"]["code"] == "ASR_UNRECOGNIZED"
        assert "asrDraft" not in t1_detail

        # typed_recovery 提交纯空白文本 -> 422 VALIDATION_FAILED
        ws_recovery = client.put(
            f"/api/v1/sessions/{session_id}/turns/{t1_id}/confirm",
            json={"text": "   \n\t  ", "source": "typed_recovery"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert ws_recovery.status_code == 422
        assert ws_recovery.json()["code"] == "VALIDATION_FAILED"

        # 正常恢复第 1 轮并推动 Actor 完成
        ok_recovery = client.put(
            f"/api/v1/sessions/{session_id}/turns/{t1_id}/confirm",
            json={"text": "王经理您好，核心流程将在周四先上线。", "source": "typed_recovery"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert ok_recovery.status_code == 202
        clock.advance(seconds=5)
        assert worker.run_once() == 1
        rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]

        # 2. 第 2 轮转写成功进入 TRANSCRIPT_REVIEW 后，corrected_asr 提交纯空白 -> 422 VALIDATION_FAILED
        t2 = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "voice"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert t2.status_code == 202
        t2_id = t2.json()["turnId"]
        rev = t2.json()["revision"]
        stub.set_asr_mode("healthy", text="有效的语音转写文本。")
        up2 = client.post(
            t2.json()["uploadUrl"],
            files={"file": ("ok.wav", wav_payload, "audio/wav")},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert up2.status_code == 202
        rev = up2.json()["revision"]
        for _ in range(5):
            clock.advance(seconds=5)
            if worker.run_once() == 0:
                break

        ws_corrected = client.put(
            f"/api/v1/sessions/{session_id}/turns/{t2_id}/confirm",
            json={"text": "   \n\t  ", "source": "corrected_asr"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert ws_corrected.status_code == 422
        assert ws_corrected.json()["code"] == "VALIDATION_FAILED"
        t2_detail = client.get(f"/api/v1/sessions/{session_id}/turns/{t2_id}").json()
        assert t2_detail["state"] == "TRANSCRIPT_REVIEW"


def test_voice_asr_timeout_persists_asr_timeout_and_discard_cancels_job_pg(
    pg_engine, pg_url, pg_clean, pack, contracts, tmp_path: Path
) -> None:
    with OpenAIStubServer() as stub:
        stub.set_actor_mode("healthy", model="org/stub-actor@2026+v1")
        factory, seeded, _settings, staging_dir, client, clock, worker = _setup_env(
            pg_engine, pg_url, tmp_path, pack, contracts, stub
        )

        assert client.post(
            "/api/v1/auth/register",
            json={"handle": "voice_timeout_user", "password": "voice-timeout-pwd-123"},
            headers={"Idempotency-Key": uuid.uuid4().hex},
        ).status_code == 201
        _configure_3slot_byok(client, stub.base_url)
        for purpose in ("training_notice", "text_egress", "voice_asr_egress"):
            assert client.put(
                f"/api/v1/me/consents/{purpose}",
                json={"granted": True, "noticeVersion": "1.0.0"},
                headers=_headers(client),
            ).status_code == 200

        s_res = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": str(seeded.release_id), "modality": "voice"},
            headers=_headers(client),
        )
        assert s_res.status_code == 201
        session_id = s_res.json()["sessionId"]
        rev = s_res.json()["revision"]

        t_init = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "voice"},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert t_init.status_code == 202
        turn_id = t_init.json()["turnId"]
        rev = t_init.json()["revision"]

        wav_payload = _make_wav([(0.6, 0.35), (0.35, 0.0), (0.6, 0.35)])
        stub.set_asr_mode("timeout", delay_sec=0.05)
        up_res = client.post(
            t_init.json()["uploadUrl"],
            files={"file": ("timeout.wav", wav_payload, "audio/wav")},
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert up_res.status_code == 202
        rev = up_res.json()["revision"]

        clock.advance(seconds=5)
        assert worker.run_once() == 1

        detail = client.get(f"/api/v1/sessions/{session_id}/turns/{turn_id}").json()
        assert detail["state"] == "FAILED"
        assert detail["failure"]["code"] == "ASR_TIMEOUT"

        with factory() as s:
            turn_row = s.get(Turn, uuid.UUID(turn_id))
            assert turn_row is not None
            assert turn_row.failure_code == "ASR_TIMEOUT"
            asr_job = s.execute(
                select(Job).where(
                    Job.job_type == "training.asr_transcribe",
                    Job.logical_key == f"turn:{turn_id}",
                )
            ).scalar_one()
            assert asr_job.state == JobState.PENDING.value

        # discard_turn 取消待重试的 ASR 作业并触发音频清理
        dis_res = client.post(
            f"/api/v1/sessions/{session_id}/turns/{turn_id}/discard",
            headers=_headers(client, if_match=f'"{rev}"'),
        )
        assert dis_res.status_code == 204, dis_res.text
        with factory() as s:
            asr_job = s.execute(
                select(Job).where(
                    Job.job_type == "training.asr_transcribe",
                    Job.logical_key == f"turn:{turn_id}",
                )
            ).scalar_one()
            assert asr_job.state == JobState.CANCELLED.value
            assert asr_job.last_error_code == "turn_discarded"

        for _ in range(5):
            clock.advance(seconds=5)
            if worker.run_once() == 0:
                break
        assert list(staging_dir.glob("*")) == []
