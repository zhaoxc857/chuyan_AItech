"""Item 6 回归测试：POST /sessions/{id}/tts、GET /me/model-connection/capabilities 与 /healthz。"""

from __future__ import annotations

import io
import json
import struct
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from career_sim.api.app import create_app
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    Modality,
    Turn,
    TurnQuestionKind,
    TurnState,
    Utterance,
    UtteranceKind,
    UtteranceSource,
    UtteranceSpeaker,
)
from career_sim.providers.base import (
    ProviderInvalidOutput,
    ProviderTimeout,
    ProviderUnavailable,
    TtsRequest,
    TtsResult,
    Usage,
)
from career_sim.providers.credentials import CredentialError
from career_sim.providers.resolver import ProviderResolver
from career_sim.textutil import text_digest
from career_sim.usecases import identity

CONTRACTS_DIR = Path(__file__).resolve().parents[3] / "contracts"
NOW = datetime(2026, 12, 6, 12, 0, tzinfo=UTC)


class _LoopbackClient:
    def __init__(self, app: Any, address: str = "127.0.0.1") -> None:
        self.app = app
        self.address = address

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        scope["client"] = (self.address, 12345)
        await self.app(scope, receive, send)


class _MemoryCredentials:
    available = True

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def write(self, reference: str, secret: str) -> None:
        self.values[reference] = secret

    def read(self, reference: str) -> str | None:
        return self.values.get(reference)

    def delete(self, reference: str) -> None:
        self.values.pop(reference, None)


class _UnavailableCredentials(_MemoryCredentials):
    available = False

    def write(self, reference: str, secret: str) -> None:
        raise CredentialError()


class _RecordingTtsProvider:
    provider_id = "local-windows"
    egress = False

    def __init__(self, *, error: Exception | None = None, audio_bytes: bytes | None = None) -> None:
        self.calls: list[TtsRequest] = []
        self._error = error
        self._audio_bytes = audio_bytes

    def is_available(self) -> bool:
        return True

    def synthesize(self, request: TtsRequest) -> TtsResult:
        self.calls.append(request)
        if self._error is not None:
            raise self._error
        if self._audio_bytes is not None:
            return TtsResult(
                audio_bytes=self._audio_bytes,
                content_type="audio/wav",
                duration_ms=250,
                sample_rate=22050,
                provider_id=self.provider_id,
                usage=Usage(latency_ms=1),
            )
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(22050)
            wf.writeframes(struct.pack("<h", 0) * 2205)
        wav_bytes = buf.getvalue()
        return TtsResult(
            audio_bytes=wav_bytes,
            content_type="audio/wav",
            duration_ms=100,
            sample_rate=22050,
            provider_id=self.provider_id,
            usage=Usage(latency_ms=1),
        )


def _capabilities_validator() -> Draft202012Validator:
    byok_schema = json.loads(
        (CONTRACTS_DIR / "schemas" / "byok.schema.json").read_text(encoding="utf-8")
    )
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": byok_schema["$defs"],
        "$ref": "#/$defs/Capabilities",
    }
    return Draft202012Validator(schema)


def _voice_capabilities_validator() -> Draft202012Validator:
    byok_schema = json.loads(
        (CONTRACTS_DIR / "schemas" / "byok.schema.json").read_text(encoding="utf-8")
    )
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": byok_schema["$defs"],
        "$ref": "#/$defs/VoiceCapabilities",
    }
    return Draft202012Validator(schema)


def _error_envelope_validator() -> Draft202012Validator:
    openapi = json.loads((CONTRACTS_DIR / "openapi" / "v1.json").read_text(encoding="utf-8"))
    schemas = openapi["components"]["schemas"]
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "components": {"schemas": schemas},
        "$ref": "#/components/schemas/ErrorEnvelope",
    }
    return Draft202012Validator(schema)


def _register(client: TestClient, handle: str) -> None:
    res = client.post(
        "/api/v1/auth/register",
        json={"handle": handle, "password": "tts-test-passphrase-42"},
        headers={"Idempotency-Key": f"reg-{uuid.uuid4().hex}"},
    )
    assert res.status_code == 201, res.text


def _guest(client: TestClient) -> None:
    res = client.post(
        "/api/v1/auth/guest",
        json={"displayAlias": "语音访客"},
        headers={"Idempotency-Key": f"guest-{uuid.uuid4().hex}"},
    )
    assert res.status_code == 201, res.text


def _csrf(client: TestClient) -> str:
    res = client.get("/api/v1/auth/csrf")
    assert res.status_code == 200
    return res.json()["csrfToken"]


def _grant_consents(client: TestClient, purposes: tuple[str, ...]) -> None:
    for purpose in purposes:
        res = client.put(
            f"/api/v1/me/consents/{purpose}",
            json={"granted": True, "noticeVersion": identity.NOTICE_VERSION},
            headers={"Idempotency-Key": f"consent-{purpose}-{uuid.uuid4().hex}"},
        )
        assert res.status_code == 200, res.text


def _create_session(client: TestClient, release_id: str, *, modality: str = "text") -> dict[str, Any]:
    res = client.post(
        "/api/v1/sessions",
        json={"scenarioId": "c01", "releaseId": release_id, "modality": modality},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"sess-{uuid.uuid4().hex}",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


@pytest.mark.parametrize("mode", ["mock", "invalid", "repeat", "timeout", "mixed", "adaptive"])
def test_presented_question_round_trip_and_final_closure(sqlite_session_factory, pack, contracts, mode):
    """The next submitted answer must use the exact question seen after reload."""
    from career_sim.jobs.queue import JobQueue
    from career_sim.jobs.worker import Worker
    from career_sim.providers.base import ActorReply
    from career_sim.providers.mock import MockActorProvider
    from career_sim.providers.openai_compatible import OpenAIActorProvider
    from career_sim.worker.handlers import ActorTurnHandler

    with sqlite_session_factory() as session:
        release_id = str(seed_release_pack(session, pack, contracts).release_id)
        session.commit()
    settings = Settings.from_env({"PLATFORM_PROVIDER_MODE": "mock"})
    app = create_app(settings, session_factory=sqlite_session_factory)
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "question-history")
    _grant_consents(client, ("training_notice", "text_egress", "voice_asr_egress"))
    detail = _create_session(client, release_id)
    url = "/api/v1/sessions/" + detail["sessionId"]
    class Actor(MockActorProvider):
        def generate(self, request):
            if mode == "invalid":
                return ActorReply(reply="")
            if mode == "repeat":
                return ActorReply(reply="还需要我确认什么？")
            return super().generate(request)

    actor = Actor(faults=["timeout"] if mode == "timeout" else [])
    class TestActor(OpenAIActorProvider):
        def generate(self, request):
            assert request.presented_questions[-1] == question["text"]
            if i == 1:
                return ActorReply(reply="这点我知道了。" + request.presented_questions[-1])
            if i == 3:
                return ActorReply(reply="那么我们就定在凌晨03:45交接，可以吗？")
            text = f"{request.prewritten_text or ''} {request.probe_text}".strip()
            return ActorReply(reply=text, model_id=self.model_id)

    external = TestActor(base_url="http://127.0.0.1:1/v1", model_id="org/actor-v2", api_key="unused", allow_local=True)
    handler = ActorTurnHandler(sqlite_session_factory, actor)
    worker = Worker(
        settings,
        queue=JobQueue(sqlite_session_factory, backoff_base_seconds=0),
        handlers={ActorTurnHandler.job_type: handler},
    )

    def post(path, payload):
        res = client.post(url + path, json=payload, headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"question-{uuid.uuid4().hex}",
            "If-Match": f'"{detail["revision"]}"',
        })
        assert res.is_success, res.text
        return res.json() if res.content else None

    # Dropping a voice take changes the physical ordinal, not the next question.
    voice = post("/turns", {"modality": "voice"})
    detail = client.get(url).json()
    post(f"/turns/{voice['turnId']}/discard", {})
    detail = client.get(url).json()
    assert detail["nextQuestion"]["text"] == detail["opening"]["roleText"]
    presented = set()
    for i in range(8):
        question = detail["nextQuestion"]
        if mode == "mixed":
            handler._actor = external if i < 5 else actor
            if i == 2:
                external.actor_source = "chatgpt-plan"
                external.model_id = "plan-model"
            if i == 4:
                external.model_id = "sk-test-should-never-be-public"
        assert question["text"] not in presented
        presented.add(question["text"])
        assert [p["code"] for p in detail["progress"]["phases"] if p["status"] == "active"] == [detail["phaseCode"]]
        answer = "影响不大。" if mode == "adaptive" and not i else f"第{i + 1}轮作答，已核对交付事项。"
        accepted = post("/turns", {"modality": "text", "text": answer})
        assert worker.run_once() == 1
        if mode == "timeout" and i == 0:
            pending = client.get(url + "/turns/" + accepted["turnId"]).json()
            assert pending["state"] == "FAILED"
            assert pending["failure"]["retryable"] is True
            assert "confirm_turn" not in pending["allowedActions"]
            assert worker.run_once() == 1
        after = client.get(url).json()
        last = after["recentTurns"][-1]
        assert last["turnId"] == accepted["turnId"]
        assert last["question"] == question
        assert last["phaseCode"] == detail["phaseCode"]
        if mode == "adaptive" and not i:
            assert after["nextQuestion"]["probeKey"] == "probe.impact.scope"
            assert after["nextQuestion"]["text"].endswith(pack.probe("probe.impact.scope")["text"])
            assert "哪些安排要变" in after["nextQuestion"]["text"]
        if mode == "invalid" or (mode == "repeat" and i) or (mode == "mixed" and i in (1, 3)):
            assert last["roleMode"] == "script_fallback"
            assert last["actorSource"] == "script_fallback" and "actorModelId" not in last
        else:
            assert last["roleMode"] == "model"
            if mode == "mixed" and i < 5:
                assert last["actorSource"] == ("openai-compatible" if i == 0 else "chatgpt-plan")
                assert last.get("actorModelId") == {0: "org/actor-v2", 2: "plan-model"}.get(i)
            else:
                assert last["actorSource"] == "mock" and "actorModelId" not in last
        if i < 7:
            assert after["nextQuestion"]["text"] == last["roleReply"]["text"]
        detail = after
    assert "create_turn" not in detail["allowedActions"]
    assert "submit" in detail["allowedActions"]
    assert "nextQuestion" not in detail
    assert all(p["status"] == "completed" for p in detail["progress"]["phases"])
    assert "结束" in last["roleReply"]["text"]
    assert "？" not in last["roleReply"]["text"]
    if mode == "mixed":
        # A later provider switch must not relabel older replies.
        assert detail["recentTurns"][0]["actorModelId"] == "org/actor-v2"
        assert detail["recentTurns"][0]["actorEndpointScope"] == "loopback"
        assert all("actorEndpointScope" not in t for t in detail["recentTurns"][1:])
        assert "127.0.0.1:1" not in json.dumps(detail)
        assert detail["recentTurns"][2]["actorModelId"] == "plan-model"
        assert "sk-test-" not in json.dumps(detail)
        with sqlite_session_factory() as session:
            old = session.get(Turn, uuid.UUID(detail["recentTurns"][0]["turnId"]))
            reply = session.query(Utterance).filter_by(turn_id=old.id, kind=UtteranceKind.ROLE_REPLY).one()
            reply.quality = None
            session.commit()
        legacy = client.get(url).json()["recentTurns"][0]
        assert "actorSource" not in legacy and "actorModelId" not in legacy
        assert "actorEndpointScope" not in legacy
    if mode == "mock":
        assert "scoringProgress" not in detail
        post("/submit", {})
        waiting = client.get(url).json()
        assert waiting["state"] == "SUBMITTED"
        score = waiting["scoringProgress"]
        assert set(score) == {"stage", "completedSamples", "plannedSamples", "elapsedSeconds"}
        assert score["stage"] == "queued" and score["elapsedSeconds"] >= 0
        assert (score["completedSamples"], score["plannedSamples"]) == (0, 2)
        assert waiting["revision"] == client.get(url).json()["revision"]


def _assert_valid_wav(data: bytes) -> None:
    assert data[:4] == b"RIFF"
    assert data[8:12] == b"WAVE"
    with wave.open(io.BytesIO(data), "rb") as wf:
        assert wf.getnchannels() >= 1
        assert wf.getsampwidth() in {1, 2, 3, 4}
        assert wf.getframerate() > 0
        assert wf.getnframes() > 0


# ---------------------------------------------------------------------------
# POST /api/v1/sessions/{sessionId}/tts
# ---------------------------------------------------------------------------


def test_tts_opening_and_complete_turn_synthesize_only_vetted_role_text(
    sqlite_session_factory, pack, contracts
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    tts_spy = _RecordingTtsProvider()
    settings = Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"})
    resolver = ProviderResolver(settings, overrides={"tts": tts_spy})
    app = create_app(
        settings,
        session_factory=sqlite_session_factory,
        provider_resolver=resolver,
    )
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "tts-owner")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess_detail = _create_session(client, release_id)
    session_id = uuid.UUID(sess_detail["sessionId"])

    # 1) source="opening" 无需 Idempotency-Key 与 If-Match
    csrf = _csrf(client)
    res_open = client.post(
        f"/api/v1/sessions/{session_id}/tts",
        json={"source": "opening"},
        headers={"X-CSRF-Token": csrf},
    )
    assert res_open.status_code == 200, res_open.text
    assert res_open.headers["Content-Type"].startswith("audio/wav")
    assert res_open.headers["Cache-Control"] == "no-store"
    assert res_open.headers["X-TTS-Provider"] == "local-windows"
    _assert_valid_wav(res_open.content)
    assert tts_spy.calls[-1].text == pack.opening["roleText"].strip()

    # 2) source="turn" 支持 role_model 与 role_script_fallback，且绝不朗读学生作答
    with sqlite_session_factory() as session:
        t1 = Turn(
            session_id=session_id,
            ordinal=1,
            state=TurnState.COMPLETE.value,
            modality=Modality.TEXT.value,
            phase_code="impact_ack",
            question_kind=TurnQuestionKind.OPENING,
            question_text=pack.opening["roleText"],
            completed_at=NOW,
        )
        t2 = Turn(
            session_id=session_id,
            ordinal=2,
            state=TurnState.COMPLETE.value,
            modality=Modality.TEXT.value,
            phase_code="impact_ack",
            question_kind=TurnQuestionKind.PROBE,
            question_text="固定兜底追问",
            completed_at=NOW,
        )
        session.add_all([t1, t2])
        session.flush()
        student_secret = "学生隐私作答：绝对禁止被 TTS 朗读的内容。"
        role_model_text = "模型角色回复：请进一步说明具体的时间窗口。"
        role_fallback_text = "脚本兜底回复：请确认负责人的交付日期。"
        session.add_all(
            [
                Utterance(
                    session_id=session_id,
                    turn_id=t1.id,
                    speaker=UtteranceSpeaker.STUDENT,
                    utterance_key="answer-01",
                    ordinal=1,
                    kind=UtteranceKind.STUDENT_CONFIRMED,
                    source=UtteranceSource.TYPED,
                    text=student_secret,
                    text_digest=text_digest(student_secret),
                    segments=[],
                ),
                Utterance(
                    session_id=session_id,
                    turn_id=t1.id,
                    speaker=UtteranceSpeaker.ROLE,
                    utterance_key="role-01",
                    ordinal=1,
                    kind=UtteranceKind.ROLE_REPLY,
                    source=UtteranceSource.ROLE_MODEL,
                    text=role_model_text,
                    text_digest=text_digest(role_model_text),
                    segments=[],
                ),
                Utterance(
                    session_id=session_id,
                    turn_id=t2.id,
                    speaker=UtteranceSpeaker.ROLE,
                    utterance_key="role-02",
                    ordinal=2,
                    kind=UtteranceKind.ROLE_REPLY,
                    source=UtteranceSource.ROLE_SCRIPT_FALLBACK,
                    text=role_fallback_text,
                    text_digest=text_digest(role_fallback_text),
                    segments=[],
                ),
            ]
        )
        session.commit()
        t1_id, t2_id = t1.id, t2.id

    res_t1 = client.post(
        f"/api/v1/sessions/{session_id}/tts",
        json={"source": "turn", "turn_id": str(t1_id)},
        headers={"X-CSRF-Token": csrf},
    )
    assert res_t1.status_code == 200
    _assert_valid_wav(res_t1.content)
    assert tts_spy.calls[-1].text == role_model_text
    assert student_secret not in tts_spy.calls[-1].text

    res_t2 = client.post(
        f"/api/v1/sessions/{session_id}/tts",
        json={"source": "turn", "turn_id": str(t2_id)},
        headers={"X-CSRF-Token": csrf},
    )
    assert res_t2.status_code == 200
    _assert_valid_wav(res_t2.content)
    assert tts_spy.calls[-1].text == role_fallback_text


def test_tts_guest_and_mock_mode_and_security_boundaries(
    sqlite_session_factory, pack, contracts
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    app = create_app(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "mock"}),
        session_factory=sqlite_session_factory,
    )
    anon = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    guest = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    other = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")

    _guest(guest)
    _grant_consents(guest, ("training_notice", "text_egress"))
    sess = _create_session(guest, release_id)
    session_id = sess["sessionId"]

    # 未登录 -> 401
    r_unauth = anon.post(f"/api/v1/sessions/{session_id}/tts", json={"source": "opening"})
    assert r_unauth.status_code == 401
    assert r_unauth.json()["code"] == "UNAUTHENTICATED"

    # 缺 CSRF / 错误 CSRF -> 403
    r_nocsrf = guest.post(f"/api/v1/sessions/{session_id}/tts", json={"source": "opening"})
    assert r_nocsrf.status_code == 403
    assert r_nocsrf.json()["code"] == "CSRF_TOKEN_INVALID"

    # 访客在 mock 模式下合成开场台词 -> 200 + X-TTS-Provider: mock
    r_guest = guest.post(
        f"/api/v1/sessions/{session_id}/tts",
        json={"source": "opening"},
        headers={"X-CSRF-Token": _csrf(guest)},
    )
    assert r_guest.status_code == 200, r_guest.text
    assert r_guest.headers["X-TTS-Provider"] == "mock"
    assert r_guest.headers["Cache-Control"] == "no-store"
    _assert_valid_wav(r_guest.content)

    # 跨主体 -> 404，不存在会话 -> 404
    _register(other, "other-tts-user")
    other_csrf = _csrf(other)
    r_cross = other.post(
        f"/api/v1/sessions/{session_id}/tts",
        json={"source": "opening"},
        headers={"X-CSRF-Token": other_csrf},
    )
    assert r_cross.status_code == 404
    r_missing = other.post(
        f"/api/v1/sessions/{uuid.uuid4()}/tts",
        json={"source": "opening"},
        headers={"X-CSRF-Token": other_csrf},
    )
    assert r_missing.status_code == 404


def test_tts_rejects_unvetted_states_arbitrary_text_and_maps_faults(
    sqlite_session_factory, pack, contracts
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    err_validator = _error_envelope_validator()
    app = create_app(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "mock"}),
        session_factory=sqlite_session_factory,
    )
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "tts-boundary")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_session(client, release_id)
    other_sess = _create_session(client, release_id)
    session_id = uuid.UUID(sess["sessionId"])
    other_session_id = uuid.UUID(other_sess["sessionId"])
    csrf = _csrf(client)

    # 准备各种不可朗读状态的轮次（每个未决状态独立会话以遵守 uq_turns_single_pending_per_session）及另一会话的轮次
    state_cases: list[tuple[str, uuid.UUID, uuid.UUID]] = []
    pending_session_ids = [session_id]
    for _ in range(3):
        pending_session_ids.append(uuid.UUID(_create_session(client, release_id)["sessionId"]))

    with sqlite_session_factory() as session:
        pending_states = [
            TurnState.ASR_PENDING.value,
            TurnState.TRANSCRIPT_REVIEW.value,
            TurnState.ROLE_PENDING.value,
            TurnState.FAILED.value,
        ]
        for idx, (sid, state) in enumerate(zip(pending_session_ids, pending_states, strict=True), start=1):
            t = Turn(
                session_id=sid,
                ordinal=1,
                state=state,
                modality=Modality.VOICE.value,
                phase_code="impact_ack",
                question_kind=TurnQuestionKind.PROBE,
                question_text="问题",
            )
            session.add(t)
            session.flush()
            session.add(
                Utterance(
                    session_id=sid,
                    turn_id=t.id,
                    speaker=UtteranceSpeaker.STUDENT,
                    utterance_key=f"draft-{idx:02d}",
                    ordinal=1,
                    kind=UtteranceKind.ASR_DRAFT,
                    source=UtteranceSource.ASR_DRAFT,
                    text="未审定学生草稿",
                    text_digest=text_digest("未审定学生草稿"),
                    segments=[],
                )
            )
            state_cases.append((state, sid, t.id))

        # DISCARDED 轮次（同主会话）
        t_disc = Turn(
            session_id=session_id,
            ordinal=2,
            state=TurnState.DISCARDED.value,
            modality=Modality.VOICE.value,
            phase_code="impact_ack",
            question_kind=TurnQuestionKind.PROBE,
            question_text="已放弃",
        )
        session.add(t_disc)
        session.flush()
        state_cases.append((TurnState.DISCARDED.value, session_id, t_disc.id))

        # 已完成但角色回复为空白文本（同主会话）
        t_empty_role = Turn(
            session_id=session_id,
            ordinal=3,
            state=TurnState.COMPLETE.value,
            modality=Modality.TEXT.value,
            phase_code="impact_ack",
            question_kind=TurnQuestionKind.PROBE,
            question_text="问题",
            completed_at=NOW,
        )
        session.add(t_empty_role)
        session.flush()
        session.add(
            Utterance(
                session_id=session_id,
                turn_id=t_empty_role.id,
                speaker=UtteranceSpeaker.ROLE,
                utterance_key="role-03",
                ordinal=3,
                kind=UtteranceKind.ROLE_REPLY,
                source=UtteranceSource.ROLE_MODEL,
                text="   ",
                text_digest=text_digest("   "),
                segments=[],
            )
        )
        state_cases.append(("EMPTY_ROLE", session_id, t_empty_role.id))

        # 另一会话的 COMPLETE 轮次 -> 跨会话访问必须 404
        t_other = Turn(
            session_id=other_session_id,
            ordinal=1,
            state=TurnState.COMPLETE.value,
            modality=Modality.TEXT.value,
            phase_code="impact_ack",
            question_kind=TurnQuestionKind.OPENING,
            question_text="其他会话",
            completed_at=NOW,
        )
        session.add(t_other)
        session.commit()
        other_turn_id = t_other.id

    # 1) 额外任意 text 字段被 extra="forbid" 拒绝
    r_extra = client.post(
        f"/api/v1/sessions/{session_id}/tts",
        json={"source": "opening", "text": "恶意注入朗读文本"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_extra.status_code == 422
    assert r_extra.json()["code"] == "VALIDATION_FAILED"
    err_validator.validate(r_extra.json())

    # 2) source="turn" 缺 turn_id -> 422 VALIDATION_FAILED
    r_missing_tid = client.post(
        f"/api/v1/sessions/{session_id}/tts",
        json={"source": "turn"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_missing_tid.status_code == 422
    assert r_missing_tid.json()["code"] == "VALIDATION_FAILED"

    # 3) 不存在或他人的 turn_id -> 404
    for bad_tid in (uuid.uuid4(), other_turn_id):
        r_bad_tid = client.post(
            f"/api/v1/sessions/{session_id}/tts",
            json={"source": "turn", "turn_id": str(bad_tid)},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_bad_tid.status_code == 404

    # 4) 未完成轮次或空白角色回复 -> 422 TTS_TEXT_UNAVAILABLE
    for key, sid, tid in state_cases:
        r_unavail = client.post(
            f"/api/v1/sessions/{sid}/tts",
            json={"source": "turn", "turn_id": str(tid)},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_unavail.status_code == 422, f"{key}: {r_unavail.text}"
        assert r_unavail.json()["code"] == "TTS_TEXT_UNAVAILABLE"
        err_validator.validate(r_unavail.json())

    # 5) 故障注入映射：unavailable / timeout / invalid_output / exception -> 503 TTS_UNAVAILABLE（不泄露内部异常）
    for env_overrides in (
        {"PLATFORM_PROVIDER_MODE": "auto", "PLATFORM_PROVIDER_TTS": "unavailable"},
        {"PLATFORM_PROVIDER_MODE": "mock", "PLATFORM_MOCK_TTS_FAULT": "unavailable"},
        {"PLATFORM_PROVIDER_MODE": "mock", "PLATFORM_MOCK_TTS_FAULT": "timeout"},
        {"PLATFORM_PROVIDER_MODE": "mock", "PLATFORM_MOCK_TTS_FAULT": "invalid_output"},
        {"PLATFORM_PROVIDER_MODE": "mock", "PLATFORM_MOCK_TTS_FAULT": "exception"},
    ):
        fault_app = create_app(
            Settings.from_env(env_overrides),
            session_factory=sqlite_session_factory,
        )
        fault_client = TestClient(_LoopbackClient(fault_app), base_url="http://127.0.0.1")
        _register(fault_client, f"fault-{uuid.uuid4().hex[:8]}")
        _grant_consents(fault_client, ("training_notice", "text_egress"))
        f_sess = _create_session(fault_client, release_id)
        r_fault = fault_client.post(
            f"/api/v1/sessions/{f_sess['sessionId']}/tts",
            json={"source": "opening"},
            headers={"X-CSRF-Token": _csrf(fault_client)},
        )
        assert r_fault.status_code == 503, f"{env_overrides}: {r_fault.text}"
        body = r_fault.json()
        assert body["code"] == "TTS_UNAVAILABLE"
        assert "Traceback" not in body["message"]
        assert "RuntimeError" not in body["message"]
        err_validator.validate(body)

    # 6) ProviderInvalidOutput(detail="empty_text") -> 422 TTS_TEXT_UNAVAILABLE; 空音频 -> 503 TTS_UNAVAILABLE
    for exc_obj, expected_status, expected_code in (
        (ProviderInvalidOutput("empty", detail="empty_text"), 422, "TTS_TEXT_UNAVAILABLE"),
        (ProviderTimeout("timeout"), 503, "TTS_UNAVAILABLE"),
        (ProviderUnavailable("down"), 503, "TTS_UNAVAILABLE"),
        (RuntimeError("SECRET_INTERNAL_STACK"), 503, "TTS_UNAVAILABLE"),
    ):
        spy = _RecordingTtsProvider(error=exc_obj)
        s = Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"})
        ov_app = create_app(
            s,
            session_factory=sqlite_session_factory,
            provider_resolver=ProviderResolver(s, overrides={"tts": spy}),
        )
        ov_client = TestClient(_LoopbackClient(ov_app), base_url="http://127.0.0.1")
        _register(ov_client, f"ov-{uuid.uuid4().hex[:8]}")
        _grant_consents(ov_client, ("training_notice", "text_egress"))
        ov_sess = _create_session(ov_client, release_id)
        r_ov = ov_client.post(
            f"/api/v1/sessions/{ov_sess['sessionId']}/tts",
            json={"source": "opening"},
            headers={"X-CSRF-Token": _csrf(ov_client)},
        )
        assert r_ov.status_code == expected_status
        assert r_ov.json()["code"] == expected_code
        assert "SECRET_INTERNAL_STACK" not in r_ov.text
        err_validator.validate(r_ov.json())

    empty_audio_spy = _RecordingTtsProvider(audio_bytes=b"")
    s_empty = Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"})
    empty_app = create_app(
        s_empty,
        session_factory=sqlite_session_factory,
        provider_resolver=ProviderResolver(s_empty, overrides={"tts": empty_audio_spy}),
    )
    empty_client = TestClient(_LoopbackClient(empty_app), base_url="http://127.0.0.1")
    _register(empty_client, "empty-wav-user")
    _grant_consents(empty_client, ("training_notice", "text_egress"))
    es = _create_session(empty_client, release_id)
    r_empty_wav = empty_client.post(
        f"/api/v1/sessions/{es['sessionId']}/tts",
        json={"source": "opening"},
        headers={"X-CSRF-Token": _csrf(empty_client)},
    )
    assert r_empty_wav.status_code == 503
    assert r_empty_wav.json()["code"] == "TTS_UNAVAILABLE"


# ---------------------------------------------------------------------------
# GET /api/v1/me/model-connection/capabilities & GET /healthz
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("env_vars", "expected_mode", "expected_egress", "expected_tts_avail", "expected_tts_prov"),
    [
        ({"PLATFORM_PROVIDER_MODE": "mock"}, "mock", False, True, "mock"),
        ({"PLATFORM_PROVIDER_MODE": "auto"}, "local", False, None, "local-windows"),
        (
            {
                "PLATFORM_PROVIDER_MODE": "auto",
                "PLATFORM_PROVIDER_HTTP_BASE_URL": "http://127.0.0.1:19999/v1",
                "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            },
            "http",
            True,
            None,
            "local-windows",
        ),
        (
            {"PLATFORM_PROVIDER_MODE": "auto", "PLATFORM_PROVIDER_TTS": "unavailable"},
            "local",
            False,
            False,
            "local-windows",
        ),
    ],
)
def test_capabilities_endpoint_matches_schema_across_modes(
    sqlite_session_factory,
    env_vars: dict[str, str],
    expected_mode: str,
    expected_egress: bool,
    expected_tts_avail: bool | None,
    expected_tts_prov: str,
) -> None:
    validator = _capabilities_validator()
    store = _MemoryCredentials()
    app = create_app(
        Settings.from_env(env_vars),
        session_factory=sqlite_session_factory,
        credential_store=store,
    )
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _guest(client)

    res = client.get("/api/v1/me/model-connection/capabilities")
    assert res.status_code == 200, res.text
    body = res.json()
    validator.validate(body)
    assert body["storageAvailable"] is True
    vc = body["voice_capabilities"]
    assert vc["active_asr_mode"] == expected_mode
    assert vc["asr_requires_egress_consent"] is expected_egress
    assert vc["local_tts_provider"] == expected_tts_prov
    if expected_tts_avail is not None:
        assert vc["local_tts_available"] is expected_tts_avail


def test_capabilities_endpoint_byok_asr_slot_and_security_boundaries(
    sqlite_session_factory,
) -> None:
    validator = _capabilities_validator()
    store = _UnavailableCredentials()
    app = create_app(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}),
        session_factory=sqlite_session_factory,
        credential_store=_MemoryCredentials(),
    )

    # 1) 未认证 -> 401
    unauth = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    assert unauth.get("/api/v1/me/model-connection/capabilities").status_code == 401

    # 2) 非回环 / 代理请求 -> 403
    account = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(account, "cap-account")
    r_proxy = account.get(
        "/api/v1/me/model-connection/capabilities",
        headers={"x-forwarded-for": "203.0.113.10"},
    )
    assert r_proxy.status_code == 403
    remote = TestClient(_LoopbackClient(app, address="203.0.113.10"), base_url="http://127.0.0.1")
    _register(remote, "cap-remote")
    assert remote.get("/api/v1/me/model-connection/capabilities").status_code == 403

    # 3) 配置 BYOK ASR 槽位后 -> active_asr_mode="byok", asr_requires_egress_consent=True
    put_res = account.put(
        "/api/v1/me/model-connections/asr",
        json={
            "baseUrl": "https://api.openai.com/v1",
            "modelId": "whisper-1",
            "apiKey": "synthetic-byok-key-1234",
            "revision": 0,
        },
        headers={
            "X-CSRF-Token": _csrf(account),
            "Idempotency-Key": f"put-asr-{uuid.uuid4().hex}",
        },
    )
    assert put_res.status_code == 200, put_res.text

    cap_res = account.get("/api/v1/me/model-connection/capabilities")
    assert cap_res.status_code == 200
    body = cap_res.json()
    validator.validate(body)
    assert body["voice_capabilities"]["active_asr_mode"] == "byok"
    assert body["voice_capabilities"]["asr_requires_egress_consent"] is True

    # 4) store.available == False 时 storageAvailable 为 False
    unavail_app = create_app(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}),
        session_factory=sqlite_session_factory,
        credential_store=store,
    )
    unavail_client = TestClient(_LoopbackClient(unavail_app), base_url="http://127.0.0.1")
    _guest(unavail_client)
    cap_unavail = unavail_client.get("/api/v1/me/model-connection/capabilities")
    assert cap_unavail.status_code == 200
    validator.validate(cap_unavail.json())
    assert cap_unavail.json()["storageAvailable"] is False


def test_healthz_exposes_voice_capabilities_without_touching_database() -> None:
    validator = _voice_capabilities_validator()
    settings = Settings.from_env(
        {
            "PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:",
            "PLATFORM_PROVIDER_MODE": "auto",
        }
    )
    app = create_app(settings)
    client = TestClient(app)
    res = client.get("/healthz")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert "voice_capabilities" in body
    validator.validate(body["voice_capabilities"])
    assert body["voice_capabilities"]["active_asr_mode"] == "local"
    assert body["voice_capabilities"]["asr_requires_egress_consent"] is False


def test_tts_rejects_punctuation_only_and_oversized_role_text_with_422_and_byok_delete_resets_caps(
    sqlite_session_factory, pack, contracts
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    err_validator = _error_envelope_validator()
    cap_validator = _capabilities_validator()
    app = create_app(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}),
        session_factory=sqlite_session_factory,
        credential_store=_MemoryCredentials(),
    )
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "tts-punct-len")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_session(client, release_id)
    session_id = uuid.UUID(sess["sessionId"])
    csrf = _csrf(client)

    with sqlite_session_factory() as session:
        t_dots = Turn(
            session_id=session_id,
            ordinal=1,
            state=TurnState.COMPLETE.value,
            modality=Modality.TEXT.value,
            phase_code="impact_ack",
            question_kind=TurnQuestionKind.PROBE,
            question_text="问题",
            completed_at=NOW,
        )
        t_long = Turn(
            session_id=session_id,
            ordinal=2,
            state=TurnState.COMPLETE.value,
            modality=Modality.TEXT.value,
            phase_code="impact_ack",
            question_kind=TurnQuestionKind.PROBE,
            question_text="问题2",
            completed_at=NOW,
        )
        session.add_all([t_dots, t_long])
        session.flush()
        dots_text = "\u00a0...\u00a0"
        long_text = "字" * 2001
        session.add_all(
            [
                Utterance(
                    session_id=session_id,
                    turn_id=t_dots.id,
                    speaker=UtteranceSpeaker.ROLE,
                    utterance_key="role-dots",
                    ordinal=1,
                    kind=UtteranceKind.ROLE_REPLY,
                    source=UtteranceSource.ROLE_MODEL,
                    text=dots_text,
                    text_digest=text_digest(dots_text),
                    segments=[],
                ),
                Utterance(
                    session_id=session_id,
                    turn_id=t_long.id,
                    speaker=UtteranceSpeaker.ROLE,
                    utterance_key="role-long",
                    ordinal=2,
                    kind=UtteranceKind.ROLE_REPLY,
                    source=UtteranceSource.ROLE_MODEL,
                    text=long_text,
                    text_digest=text_digest(long_text),
                    segments=[],
                ),
            ]
        )
        session.commit()
        dots_id, long_id = t_dots.id, t_long.id

    for tid in (dots_id, long_id):
        res = client.post(
            f"/api/v1/sessions/{session_id}/tts",
            json={"source": "turn", "turn_id": str(tid)},
            headers={"X-CSRF-Token": csrf},
        )
        assert res.status_code == 422, res.text
        body = res.json()
        assert body["code"] == "TTS_TEXT_UNAVAILABLE"
        assert body["retryable"] is False
        err_validator.validate(body)

    # Host 伪造与 Forwarded / X-Forwarded-Host / X-Real-Ip 代理头均拒绝 403
    assert (
        client.get(
            "/api/v1/me/model-connection/capabilities",
            headers={"Host": "evil.example.com"},
        ).status_code
        == 403
    )
    for bad_hdr in (
        {"Forwarded": "for=198.51.100.1"},
        {"X-Forwarded-Host": "evil.example.com"},
        {"X-Real-Ip": "198.51.100.1"},
    ):
        assert (
            client.get("/api/v1/me/model-connection/capabilities", headers=bad_hdr).status_code
            == 403
        )

    # BYOK ASR PUT -> DELETE 切换 asr_requires_egress_consent: False -> True -> False
    cap0 = client.get("/api/v1/me/model-connection/capabilities").json()
    assert cap0["voice_capabilities"]["active_asr_mode"] == "local"
    assert cap0["voice_capabilities"]["asr_requires_egress_consent"] is False

    put_res = client.put(
        "/api/v1/me/model-connections/asr",
        json={
            "baseUrl": "https://api.openai.com/v1",
            "modelId": "whisper-1",
            "apiKey": "synthetic-byok-toggle-1234",
            "revision": 0,
        },
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"put-toggle-{uuid.uuid4().hex}",
        },
    )
    assert put_res.status_code == 200, put_res.text
    cap1 = client.get("/api/v1/me/model-connection/capabilities").json()
    cap_validator.validate(cap1)
    assert cap1["voice_capabilities"]["active_asr_mode"] == "byok"
    assert cap1["voice_capabilities"]["asr_requires_egress_consent"] is True

    del_res = client.delete(
        "/api/v1/me/model-connections/asr",
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"del-toggle-{uuid.uuid4().hex}",
            "If-Match": '"1"',
        },
    )
    assert del_res.status_code == 204, del_res.text
    cap2 = client.get("/api/v1/me/model-connection/capabilities").json()
    cap_validator.validate(cap2)
    assert cap2["voice_capabilities"]["active_asr_mode"] == "local"
    assert cap2["voice_capabilities"]["asr_requires_egress_consent"] is False


def test_turn_summary_exposes_actor_role_reply_matching_turn_tts_target(
    sqlite_session_factory, pack, contracts
) -> None:
    """GAP-13 回归：ActorTurnHandler 生成的 ROLE_REPLY 与 question.text 不同，
    GET /sessions/{id}.recentTurns[0].roleReply 必须完整透出并和 POST /tts (source=turn) 完全一致。
    """
    from career_sim.jobs.queue import JobQueue
    from career_sim.jobs.worker import Worker
    from career_sim.providers.mock import MockActorProvider
    from career_sim.worker.handlers import ActorTurnHandler

    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    tts_spy = _RecordingTtsProvider()
    settings = Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"})
    resolver = ProviderResolver(settings, overrides={"tts": tts_spy})
    app = create_app(
        settings,
        session_factory=sqlite_session_factory,
        provider_resolver=resolver,
    )
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "gap13-owner")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess_detail = _create_session(client, release_id)
    session_id = sess_detail["sessionId"]

    create_turn_res = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "text", "text": "王经理您好，延期预计两天，核心流程周五前可先试用验收。"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"gap13-turn-{uuid.uuid4().hex}",
            "If-Match": f'"{sess_detail["revision"]}"',
        },
    )
    assert create_turn_res.status_code == 202, create_turn_res.text
    turn_id = create_turn_res.json()["turnId"]

    # 完成前（ROLE_PENDING）：roleReply 必须为 None，不泄露未完成回复
    pending_detail = client.get(f"/api/v1/sessions/{session_id}").json()
    assert pending_detail["recentTurns"][0]["roleReply"] is None

    # 运行 ActorTurnHandler 生成独立 ROLE_REPLY
    queue = JobQueue(sqlite_session_factory)
    worker = Worker(
        settings,
        queue=queue,
        handlers={ActorTurnHandler.job_type: ActorTurnHandler(sqlite_session_factory, MockActorProvider())},
    )
    assert worker.run_once() == 1

    # 校验 GET /sessions/{id} 返回的 recentTurns[0].roleReply 与 schema 且不同于 question.text
    completed_detail = client.get(f"/api/v1/sessions/{session_id}").json()
    session_schema = json.loads((CONTRACTS_DIR / "schemas" / "api-session.schema.json").read_text(encoding="utf-8"))
    turn_schema = json.loads((CONTRACTS_DIR / "schemas" / "api-turn.schema.json").read_text(encoding="utf-8"))
    common_schema = json.loads((CONTRACTS_DIR / "schemas" / "common.schema.json").read_text(encoding="utf-8"))
    enums_schema = json.loads((CONTRACTS_DIR / "enums.json").read_text(encoding="utf-8"))
    from referencing import Registry, Resource

    registry = Registry().with_resources(
        [
            ("api-session.schema.json", Resource.from_contents(session_schema)),
            ("api-turn.schema.json", Resource.from_contents(turn_schema)),
            ("common.schema.json", Resource.from_contents(common_schema)),
            ("../enums.json", Resource.from_contents(enums_schema)),
            ("enums.json", Resource.from_contents(enums_schema)),
        ]
    )
    Draft202012Validator(session_schema, registry=registry).validate(completed_detail)

    recent_turn = completed_detail["recentTurns"][0]
    assert recent_turn["turnId"] == turn_id
    assert recent_turn["state"] == "COMPLETE"
    assert recent_turn["roleReply"] is not None
    assert recent_turn["roleReply"]["utteranceId"] == "role-01"
    assert recent_turn["roleReply"]["source"] == "role_model"
    assert recent_turn["roleReply"]["text"] != recent_turn["question"]["text"]

    # POST /tts (source="turn") 合成的文本必须与 recentTurns[0].roleReply.text 完全一致
    tts_res = client.post(
        f"/api/v1/sessions/{session_id}/tts",
        json={"source": "turn", "turn_id": turn_id},
        headers={"X-CSRF-Token": _csrf(client)},
    )
    assert tts_res.status_code == 200, tts_res.text
    _assert_valid_wav(tts_res.content)
    assert tts_spy.calls[-1].text == recent_turn["roleReply"]["text"]
