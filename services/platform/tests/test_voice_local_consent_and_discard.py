"""Item 7 回归测试：条件化 voice_asr_egress 授权、异常音频与 ASR_PENDING 放弃闭环。"""

from __future__ import annotations

import io
import math
import struct
import uuid
import wave
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from career_sim.api.app import create_app
from career_sim.audio import MAX_AUDIO_BYTES
from career_sim.clock import Clock, FixedClock
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AudioStaging,
    AudioStagingStatus,
    Job,
    JobState,
    Modality,
    Principal,
    PrincipalKind,
    SessionState,
    TrainingSession,
    Turn,
    TurnQuestionKind,
    TurnState,
    Utterance,
    UtteranceKind,
)
from career_sim.domain.session_rules import allowed_actions
from career_sim.jobs.lease import LeaseLostError, WritebackRejection
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import Worker
from career_sim.providers.base import AsrRequest, AsrResult, ProviderTimeout, Usage
from career_sim.providers.local_asr import LocalAsrProvider
from career_sim.providers.mock import MockActorProvider, MockAsrProvider
from career_sim.providers.resolver import ProviderResolver
from career_sim.usecases import evaluation, identity
from career_sim.usecases.async_guard import require_dispatch_consent
from career_sim.worker.handlers import (
    ActorTurnHandler,
    AsrTranscribeHandler,
    PurgeAudioHandler,
)

NOW = datetime(2026, 12, 6, 12, 30, tzinfo=UTC)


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


class _FakeStream:
    def __init__(self, text: str, lang: str = "zh") -> None:
        self.result = type("Res", (), {"text": text, "lang": lang})()

    def accept_waveform(self, sample_rate: int, samples: list[float]) -> None:
        self.sample_rate = sample_rate
        self.samples = list(samples)


class _FakeRecognizer:
    def __init__(self, transcript: str = "这是本地语音识别出来的作答内容。", *, fail: bool = False) -> None:
        self._transcript = transcript
        self._fail = fail
        self.calls = 0

    def create_stream(self) -> _FakeStream:
        return _FakeStream(self._transcript)

    def decode_stream(self, stream: _FakeStream) -> None:
        self.calls += 1
        if self._fail:
            raise RuntimeError("synthetic sherpa decode crash")


def _make_pcm16_wav(*, duration_sec: float = 0.6, sample_rate: int = 16000, amp: float = 0.35) -> bytes:
    nframes = max(1, int(round(duration_sec * sample_rate)))
    pcm = bytearray()
    for i in range(nframes):
        val = int(round(amp * 32767.0 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate)))
        pcm.extend(struct.pack("<h", max(-32768, min(32767, val))))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


def _make_float32_wav(*, duration_sec: float = 0.6, sample_rate: int = 16000, amp: float = 0.35) -> bytes:
    """生成 IEEE float32 (format tag 3) WAV；stdlib wave.open 会抛 wave.Error。"""
    nframes = max(1, int(round(duration_sec * sample_rate)))
    data_bytes = bytearray()
    for i in range(nframes):
        sample = amp * math.sin(2.0 * math.pi * 440.0 * i / sample_rate)
        data_bytes.extend(struct.pack("<f", sample))
    block_align = 4
    byte_rate = sample_rate * block_align
    data_size = len(data_bytes)
    fmt_chunk = struct.pack(
        "<4sIHHIIHH",
        b"fmt ",
        16,
        3,  # WAVE_FORMAT_IEEE_FLOAT
        1,
        sample_rate,
        byte_rate,
        block_align,
        32,
    )
    data_chunk = struct.pack("<4sI", b"data", data_size) + bytes(data_bytes)
    riff_size = 4 + len(fmt_chunk) + len(data_chunk)
    return struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE") + fmt_chunk + data_chunk


def _register(client: TestClient, handle: str) -> None:
    res = client.post(
        "/api/v1/auth/register",
        json={"handle": handle, "password": "voice-test-passphrase-42"},
        headers={"Idempotency-Key": f"reg-{uuid.uuid4().hex}"},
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


def _create_voice_session(client: TestClient, release_id: str) -> dict[str, Any]:
    res = client.post(
        "/api/v1/sessions",
        json={"scenarioId": "c01", "releaseId": release_id, "modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"sess-{uuid.uuid4().hex}",
        },
    )
    assert res.status_code == 201, res.text
    return res.json()


def _attach_fake_local_asr(
    resolver: ProviderResolver, recognizer: _FakeRecognizer, model_dir: Path
) -> None:
    model_dir.mkdir(parents=True, exist_ok=True)
    local_asr = resolver._local_asr
    local_asr._model_dir = model_dir
    local_asr._auto_download = False
    local_asr._recognizer = recognizer


# ---------------------------------------------------------------------------
# 1. 条件化 voice_asr_egress 授权门禁
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("mode,override_mock", [("auto", False), ("mock", False), ("auto", True)])
def test_local_and_mock_voice_flow_works_without_voice_asr_egress(
    sqlite_session_factory, pack, contracts, tmp_path: Path, mode: str, override_mock: bool, monkeypatch
) -> None:
    # Auto mode checks local subscription selection before the mock actor override.
    # Keep this test independent of the desktop user's model connections.
    monkeypatch.setenv("CAREER_SIM_DATA_DIR", str(tmp_path))
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    staging_dir = tmp_path / "audio"
    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": mode,
            "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir),
        }
    )
    store = _MemoryCredentials()
    from career_sim.audio import load_audio

    overrides: dict[str, Any] = {"actor": MockActorProvider()}
    if override_mock:
        # 解析结果仍是 local-sherpa，但实际产出草稿的适配器是 mock。
        overrides["asr"] = MockAsrProvider()
    resolver = ProviderResolver(
        settings,
        credential_store=store,
        audio_loader=lambda key: load_audio(settings, key),
        overrides=overrides,
    )
    fake_recognizer = _FakeRecognizer("本地零配置语音转写成功。")
    if mode == "auto":
        _attach_fake_local_asr(resolver, fake_recognizer, tmp_path / "model")

    app = create_app(
        settings,
        session_factory=sqlite_session_factory,
        credential_store=store,
        provider_resolver=resolver,
    )
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, f"local-voice-{mode}")
    # 故意不授予 voice_asr_egress
    _grant_consents(client, ("training_notice", "text_egress"))

    sess = _create_voice_session(client, release_id)
    session_id = sess["sessionId"]
    rev = sess["revision"]

    vt = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert vt.status_code == 202, vt.text
    turn_id = vt.json()["turnId"]
    rev = vt.json()["revision"]

    wav = _make_pcm16_wav(amp=0.0 if override_mock else 0.35)
    up = client.post(
        f"/api/v1/sessions/{session_id}/turns/{turn_id}/audio",
        files={"file": ("voice.wav", wav, "audio/wav")},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert up.status_code == 202, up.text
    rev = up.json()["revision"]

    clock = Clock()
    queue = JobQueue(sqlite_session_factory, clock=clock)
    worker = Worker(
        settings,
        queue=queue,
        handlers={
            "training.asr_transcribe": AsrTranscribeHandler(
                sqlite_session_factory, resolver=resolver, clock=clock, settings=settings
            ),
            "training.actor_turn": ActorTurnHandler(
                sqlite_session_factory, resolver=resolver, clock=clock
            ),
            "maintenance.purge_audio": PurgeAudioHandler(
                sqlite_session_factory, clock=clock, settings=settings
            ),
        },
        clock=clock,
    )
    assert worker.run_once() == 1
    assert worker.run_once() == 1

    td = client.get(f"/api/v1/sessions/{session_id}/turns/{turn_id}")
    assert td.status_code == 200
    assert td.json()["state"] == "TRANSCRIPT_REVIEW"
    draft_text = td.json()["asrDraft"]["text"]
    assert draft_text
    expected_notice = None
    if mode == "mock" or override_mock:
        expected_notice = "本次使用模拟转写，声学数据仅供演示。"
        if override_mock:
            expected_notice += "录音中未检测到有效语音能量。"
    assert td.json()["asrDraft"]["acoustic"].get("notice") == expected_notice

    conf = client.put(
        f"/api/v1/sessions/{session_id}/turns/{turn_id}/confirm",
        json={"text": draft_text + "补充说明。", "source": "corrected_asr"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"conf-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert conf.status_code == 202, conf.text
    assert worker.run_once() == 1
    td2 = client.get(f"/api/v1/sessions/{session_id}/turns/{turn_id}")
    assert td2.json()["state"] == "COMPLETE"
    with sqlite_session_factory() as session:
        acoustic = evaluation._aggregate_session_acoustic(session, uuid.UUID(session_id))
        assert acoustic is not None
        assert acoustic.get("notice") == expected_notice
    if mode == "auto" and not override_mock:
        assert fake_recognizer.calls == 1


def test_byok_and_http_asr_still_require_voice_asr_egress_including_mid_turn_slot_add(
    sqlite_session_factory, pack, contracts, tmp_path: Path
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    store = _MemoryCredentials()
    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "auto",
            "PLATFORM_AUDIO_STAGING_DIR": str(tmp_path / "audio"),
        }
    )
    app = create_app(
        settings,
        session_factory=sqlite_session_factory,
        credential_store=store,
    )
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "midturn-byok")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    session_id = sess["sessionId"]
    rev = sess["revision"]

    # 1) 未配置 BYOK ASR 时先初始化语音轮次（成功）
    vt = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert vt.status_code == 202
    turn_id = vt.json()["turnId"]
    rev = vt.json()["revision"]

    # 2) 上传前突然配置 BYOK ASR 槽位 -> attach_turn_audio 必须要求 voice_asr_egress 并拒绝上传
    put_asr = client.put(
        "/api/v1/me/model-connections/asr",
        json={
            "baseUrl": "https://api.openai.com/v1",
            "modelId": "whisper-1",
            "apiKey": "synthetic-byok-key-1234",
            "revision": 0,
        },
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"put-asr-{uuid.uuid4().hex}",
        },
    )
    assert put_asr.status_code == 200

    up = client.post(
        f"/api/v1/sessions/{session_id}/turns/{turn_id}/audio",
        files={"file": ("voice.wav", _make_pcm16_wav(), "audio/wav")},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert up.status_code == 403
    assert up.json()["code"] == "CONSENT_REQUIRED"

    # 未上传成功的音频不得入库 AudioStaging
    with sqlite_session_factory() as session:
        assert session.execute(select(AudioStaging)).scalars().all() == []

    # 3) 已有 BYOK ASR 时直接 create_voice_turn -> 403 CONSENT_REQUIRED
    sess2 = _create_voice_session(client, release_id)
    vt2 = client.post(
        f"/api/v1/sessions/{sess2['sessionId']}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt2-{uuid.uuid4().hex}",
            "If-Match": f'"{sess2["revision"]}"',
        },
    )
    assert vt2.status_code == 403
    assert vt2.json()["code"] == "CONSENT_REQUIRED"


def test_require_dispatch_consent_exempts_local_sherpa_and_mock_only(
    sqlite_session_factory, pack, contracts
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        principal = Principal(kind=PrincipalKind.ACCOUNT)
        session.add(principal)
        session.flush()
        ts = TrainingSession(
            principal_id=principal.id,
            release_id=seeded.release_id,
            state=SessionState.OPEN,
            revision=1,
            modality=Modality.VOICE,
            phase_code="impact_ack",
            expires_at=NOW + timedelta(hours=1),
        )
        session.add(ts)
        session.commit()

        assert require_dispatch_consent(session, ts, "local-sherpa", egress_purpose="voice_asr_egress") is None
        assert require_dispatch_consent(session, ts, "mock", egress_purpose="voice_asr_egress") is None
        for gated in ("openai-compatible", "synthetic-test"):
            with pytest.raises(LeaseLostError) as exc_info:
                require_dispatch_consent(session, ts, gated, egress_purpose="voice_asr_egress")
            assert exc_info.value.reason == WritebackRejection.CONSENT_REJECTED


# ---------------------------------------------------------------------------
# 2. 异常音频边界与 Worker ASR 异常恢复
# ---------------------------------------------------------------------------


def test_float32_wav_upload_accepted_and_transcribed_by_local_asr(
    sqlite_session_factory, pack, contracts, tmp_path: Path
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    staging_dir = tmp_path / "audio"
    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "auto",
            "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir),
        }
    )
    from career_sim.audio import load_audio

    resolver = ProviderResolver(
        settings,
        audio_loader=lambda key: load_audio(settings, key),
    )
    fake_rec = _FakeRecognizer("IEEE float32 WAV 识别成功。")
    _attach_fake_local_asr(resolver, fake_rec, tmp_path / "model")

    app = create_app(
        settings,
        session_factory=sqlite_session_factory,
        provider_resolver=resolver,
    )
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "float32-user")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    vt = client.post(
        f"/api/v1/sessions/{sess['sessionId']}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt-{uuid.uuid4().hex}",
            "If-Match": f'"{sess["revision"]}"',
        },
    )
    assert vt.status_code == 202
    turn_id = vt.json()["turnId"]
    rev = vt.json()["revision"]

    f32_wav = _make_float32_wav(duration_sec=0.6)
    up = client.post(
        f"/api/v1/sessions/{sess['sessionId']}/turns/{turn_id}/audio",
        files={"file": ("float32.wav", f32_wav, "audio/wav")},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert up.status_code == 202, up.text

    clock = Clock()
    queue = JobQueue(sqlite_session_factory, clock=clock)
    worker = Worker(
        settings,
        queue=queue,
        handlers={
            "training.asr_transcribe": AsrTranscribeHandler(
                sqlite_session_factory, resolver=resolver, clock=clock, settings=settings
            ),
            "maintenance.purge_audio": PurgeAudioHandler(
                sqlite_session_factory, clock=clock, settings=settings
            ),
        },
        clock=clock,
    )
    assert worker.run_once() == 1
    assert worker.run_once() == 1
    td = client.get(f"/api/v1/sessions/{sess['sessionId']}/turns/{turn_id}")
    assert td.json()["state"] == "TRANSCRIPT_REVIEW"
    assert td.json()["asrDraft"]["text"] == "IEEE float32 WAV 识别成功。"
    assert fake_rec.calls == 1


def test_upload_abnormal_audio_boundaries(
    sqlite_session_factory, pack, contracts, tmp_path: Path
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "auto",
            "PLATFORM_AUDIO_STAGING_DIR": str(tmp_path / "audio"),
        }
    )
    app = create_app(settings, session_factory=sqlite_session_factory)
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "bad-upload")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    vt = client.post(
        f"/api/v1/sessions/{sess['sessionId']}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt-{uuid.uuid4().hex}",
            "If-Match": f'"{sess["revision"]}"',
        },
    )
    assert vt.status_code == 202
    upload_url = vt.json()["uploadUrl"]
    rev = vt.json()["revision"]

    cases = [
        ("empty.wav", b"", "audio/wav", None, 422, "VALIDATION_FAILED"),
        ("huge.wav", b"RIFF" + b"\x00" * (MAX_AUDIO_BYTES + 16), "audio/wav", None, 413, "AUDIO_TOO_LARGE"),
        ("badmagic.wav", b"NOT_AUDIO" * 16, "audio/wav", None, 415, "AUDIO_FORMAT_UNSUPPORTED"),
        ("mismatch.wav", _make_pcm16_wav(), "audio/ogg", None, 415, "AUDIO_FORMAT_UNSUPPORTED"),
        ("corrupt.wav", b"RIFF\x24\x00\x00\x00WAVEfmt \x00\x00\x00\x00", "audio/wav", None, 415, "AUDIO_FORMAT_UNSUPPORTED"),
        ("zero_dur.wav", _make_pcm16_wav(), "audio/wav", "0", 422, "VALIDATION_FAILED"),
        ("long_dur.wav", _make_pcm16_wav(), "audio/wav", "120001", 422, "AUDIO_TOO_LONG"),
    ]
    for fname, content, mime, dur, expected_status, expected_code in cases:
        files: dict[str, Any] = {"file": (fname, content, mime)}
        data = {"durationMs": dur} if dur is not None else {}
        res = client.post(
            upload_url,
            files=files,
            data=data,
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"bad-{fname}-{uuid.uuid4().hex}",
                "If-Match": f'"{rev}"',
            },
        )
        assert res.status_code == expected_status, f"{fname}: {res.text}"
        assert res.json()["code"] == expected_code, f"{fname}: {res.text}"


@pytest.mark.parametrize(
    "scenario",
    [
        "corrupt_ogg",
        "silent_wav",
        "short_wav",
        "missing_model",
        "infer_crash",
        "missing_staged_file",
    ],
)
def test_worker_asr_failures_never_wedge_in_asr_pending(
    sqlite_session_factory,
    pack,
    contracts,
    tmp_path: Path,
    scenario: str,
) -> None:
    payload_map = {
        "corrupt_ogg": ("bad.ogg", b"OggS" + b"\x00" * 64, "audio/ogg"),
        "silent_wav": ("silent.wav", _make_pcm16_wav(amp=0.0), "audio/wav"),
        "short_wav": ("short.wav", _make_pcm16_wav(duration_sec=0.02), "audio/wav"),
        "missing_model": ("ok.wav", _make_pcm16_wav(), "audio/wav"),
        "infer_crash": ("ok.wav", _make_pcm16_wav(), "audio/wav"),
        "missing_staged_file": ("ok.wav", _make_pcm16_wav(), "audio/wav"),
    }
    file_name, file_bytes, mime = payload_map[scenario]
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    staging_dir = tmp_path / "audio"
    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "auto",
            "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir),
            "PLATFORM_ASR_AUTO_DOWNLOAD": "0",
            "PLATFORM_ASR_MODEL_DIR": str(tmp_path / "empty-model"),
        }
    )
    from career_sim.audio import load_audio

    resolver = ProviderResolver(
        settings,
        audio_loader=lambda key: load_audio(settings, key),
    )
    if scenario == "infer_crash":
        _attach_fake_local_asr(resolver, _FakeRecognizer(fail=True), tmp_path / "model")
    elif scenario != "missing_model":
        _attach_fake_local_asr(resolver, _FakeRecognizer("正常"), tmp_path / "model")

    app = create_app(
        settings,
        session_factory=sqlite_session_factory,
        provider_resolver=resolver,
    )
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, f"asr-fail-{scenario}")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    vt = client.post(
        f"/api/v1/sessions/{sess['sessionId']}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt-{uuid.uuid4().hex}",
            "If-Match": f'"{sess["revision"]}"',
        },
    )
    assert vt.status_code == 202
    turn_id = vt.json()["turnId"]
    rev = vt.json()["revision"]

    up = client.post(
        f"/api/v1/sessions/{sess['sessionId']}/turns/{turn_id}/audio",
        files={"file": (file_name, file_bytes, mime)},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert up.status_code == 202, up.text

    if scenario == "missing_staged_file":
        for p in staging_dir.rglob("*"):
            if p.is_file():
                p.unlink()

    clock = Clock()
    queue = JobQueue(sqlite_session_factory, clock=clock)
    worker = Worker(
        settings,
        queue=queue,
        handlers={
            "training.asr_transcribe": AsrTranscribeHandler(
                sqlite_session_factory, resolver=resolver, clock=clock, settings=settings
            ),
            "maintenance.purge_audio": PurgeAudioHandler(
                sqlite_session_factory, clock=clock, settings=settings
            ),
        },
        clock=clock,
    )
    assert worker.run_once() == 1
    assert worker.run_once() == 1  # PurgeAudioHandler

    td = client.get(f"/api/v1/sessions/{sess['sessionId']}/turns/{turn_id}")
    assert td.status_code == 200
    body = td.json()
    assert body["state"] == "FAILED"
    assert body["failure"]["code"] == "ASR_UNRECOGNIZED"
    assert body["failure"]["retryable"] is False
    assert "discard_turn" in body["allowedActions"]
    assert "confirm_turn" in body["allowedActions"]

    with sqlite_session_factory() as session:
        audio_row = session.execute(
            select(AudioStaging).where(AudioStaging.turn_id == uuid.UUID(turn_id))
        ).scalar_one()
        assert audio_row.status == AudioStagingStatus.PURGED.value


def test_asr_handler_unexpected_exception_marks_turn_failed(
    sqlite_session_factory, pack, contracts, tmp_path: Path
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    class _BoomAsr:
        def transcribe(self, request: AsrRequest):
            raise ZeroDivisionError("unexpected boom")

    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "mock",
            "PLATFORM_AUDIO_STAGING_DIR": str(tmp_path / "audio"),
        }
    )
    app = create_app(settings, session_factory=sqlite_session_factory)
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "boom-asr")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    vt = client.post(
        f"/api/v1/sessions/{sess['sessionId']}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt-{uuid.uuid4().hex}",
            "If-Match": f'"{sess["revision"]}"',
        },
    )
    turn_id = vt.json()["turnId"]
    rev = vt.json()["revision"]
    up = client.post(
        f"/api/v1/sessions/{sess['sessionId']}/turns/{turn_id}/audio",
        files={"file": ("ok.wav", _make_pcm16_wav(), "audio/wav")},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert up.status_code == 202

    clock = Clock()
    queue = JobQueue(sqlite_session_factory, clock=clock)
    worker = Worker(
        settings,
        queue=queue,
        handlers={
            "training.asr_transcribe": AsrTranscribeHandler(
                sqlite_session_factory, asr=_BoomAsr(), clock=clock, settings=settings  # type: ignore[arg-type]
            ),
            "maintenance.purge_audio": PurgeAudioHandler(
                sqlite_session_factory, clock=clock, settings=settings
            ),
        },
        clock=clock,
    )
    assert worker.run_once() == 1
    assert worker.failed == 1
    td = client.get(f"/api/v1/sessions/{sess['sessionId']}/turns/{turn_id}").json()
    assert td["state"] == "FAILED"
    assert td["failure"]["code"] == "ASR_UNRECOGNIZED"
    assert td["failure"]["retryable"] is False


def test_local_asr_provider_audio_loader_exception_maps_to_unavailable() -> None:
    def _broken_loader(_key: str) -> bytes:
        raise FileNotFoundError("gone")

    provider = LocalAsrProvider(audio_loader=_broken_loader, auto_download=False)
    from career_sim.providers.base import ProviderUnavailable

    with pytest.raises(ProviderUnavailable) as exc_info:
        provider.transcribe(
            AsrRequest(request_key="rk", storage_key="missing/key", mime="audio/wav", duration_ms=500)
        )
    assert exc_info.value.retryable is False
    assert "audio_load_failed" in (exc_info.value.detail or "")


# ---------------------------------------------------------------------------
# 3. ASR_PENDING 语音轮次放弃与并发写回防护
# ---------------------------------------------------------------------------


def test_discard_asr_pending_unuploaded_and_queued_and_inflight_race(
    sqlite_session_factory, pack, contracts, tmp_path: Path
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    # 领域纯规则：ASR_PENDING 包含 discard_turn
    pending_stub = Turn(
        session_id=uuid.uuid4(),
        ordinal=1,
        state=TurnState.ASR_PENDING.value,
        modality=Modality.VOICE.value,
        phase_code="impact_ack",
        question_kind=TurnQuestionKind.OPENING,
        question_text="问题",
    )
    assert "discard_turn" in allowed_actions(
        state=SessionState.OPEN.value,
        pending_turn=pending_stub,
    )

    staging_dir = tmp_path / "audio"
    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "mock",
            "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir),
        }
    )
    app = create_app(settings, session_factory=sqlite_session_factory)
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "discard-user")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    session_id = sess["sessionId"]
    rev = sess["revision"]

    # A) 未上传音频的 ASR_PENDING 轮次放弃（无冗余 purge_audio，且幂等重放 + If-Match 校验）
    vt1 = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt1-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert vt1.status_code == 202
    t1_id = vt1.json()["turnId"]
    rev = vt1.json()["revision"]

    sd = client.get(f"/api/v1/sessions/{session_id}").json()
    assert "discard_turn" in sd["allowedActions"]
    td1 = client.get(f"/api/v1/sessions/{session_id}/turns/{t1_id}").json()
    assert "discard_turn" in td1["allowedActions"]

    # 缺 If-Match -> 428; stale If-Match -> 412
    assert (
        client.post(
            f"/api/v1/sessions/{session_id}/turns/{t1_id}/discard",
            headers={"X-CSRF-Token": _csrf(client), "Idempotency-Key": f"d-no-im-{uuid.uuid4().hex}"},
        ).status_code
        == 428
    )
    assert (
        client.post(
            f"/api/v1/sessions/{session_id}/turns/{t1_id}/discard",
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"d-bad-im-{uuid.uuid4().hex}",
                "If-Match": '"999"',
            },
        ).status_code
        == 412
    )

    idem_discard = f"discard-t1-{uuid.uuid4().hex}"
    d1 = client.post(
        f"/api/v1/sessions/{session_id}/turns/{t1_id}/discard",
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": idem_discard,
            "If-Match": f'"{rev}"',
        },
    )
    assert d1.status_code == 204
    # 幂等重放 -> 204
    d1_replay = client.post(
        f"/api/v1/sessions/{session_id}/turns/{t1_id}/discard",
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": idem_discard,
            "If-Match": f'"{rev}"',
        },
    )
    assert d1_replay.status_code == 204

    with sqlite_session_factory() as session:
        assert session.get(Turn, uuid.UUID(t1_id)).state == TurnState.DISCARDED.value
        assert (
            session.execute(
                select(Job).where(Job.job_type == "maintenance.purge_audio")
            )
            .scalars()
            .all()
            == []
        )

    # 放弃后可立即再建新一轮语音轮次
    rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]
    vt2 = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt2-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert vt2.status_code == 202
    t2_id = vt2.json()["turnId"]
    rev = vt2.json()["revision"]

    # B) 已上传排队中的 ASR_PENDING 放弃 -> 取消 ASR 作业并物理清理暂存文件
    up2 = client.post(
        f"/api/v1/sessions/{session_id}/turns/{t2_id}/audio",
        files={"file": ("t2.wav", _make_pcm16_wav(), "audio/wav")},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up2-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert up2.status_code == 202
    rev = up2.json()["revision"]
    assert len(list(staging_dir.rglob("*"))) >= 1

    d2 = client.post(
        f"/api/v1/sessions/{session_id}/turns/{t2_id}/discard",
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"d2-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert d2.status_code == 204
    with sqlite_session_factory() as session:
        asr_job = session.execute(
            select(Job).where(
                Job.job_type == "training.asr_transcribe",
                Job.logical_key == f"turn:{t2_id}",
            )
        ).scalar_one()
        assert asr_job.state == JobState.CANCELLED.value
        assert asr_job.last_error_code == "turn_discarded"

    clock = Clock()
    queue = JobQueue(sqlite_session_factory, clock=clock)
    worker = Worker(
        settings,
        queue=queue,
        handlers={
            "training.asr_transcribe": AsrTranscribeHandler(
                sqlite_session_factory, asr=MockAsrProvider(), clock=clock, settings=settings
            ),
            "maintenance.purge_audio": PurgeAudioHandler(
                sqlite_session_factory, clock=clock, settings=settings
            ),
        },
        clock=clock,
    )
    assert worker.run_once() == 1  # PurgeAudioHandler
    with sqlite_session_factory() as session:
        row2 = session.execute(
            select(AudioStaging).where(AudioStaging.turn_id == uuid.UUID(t2_id))
        ).scalar_one()
        assert row2.status == AudioStagingStatus.PURGED.value
        assert not any(p.is_file() for p in staging_dir.rglob("*"))

    # C) 并发竞态：AsrTranscribeHandler 执行期间 discard_turn -> Worker 跳过写回，不产生 ASR_DRAFT
    rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]
    vt3 = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt3-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert vt3.status_code == 202
    t3_id = vt3.json()["turnId"]
    rev = vt3.json()["revision"]
    up3 = client.post(
        f"/api/v1/sessions/{session_id}/turns/{t3_id}/audio",
        files={"file": ("t3.wav", _make_pcm16_wav(), "audio/wav")},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up3-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert up3.status_code == 202
    rev = up3.json()["revision"]

    class _RacingAsr(MockAsrProvider):
        def transcribe(self, request: AsrRequest):
            res = client.post(
                f"/api/v1/sessions/{session_id}/turns/{t3_id}/discard",
                headers={
                    "X-CSRF-Token": _csrf(client),
                    "Idempotency-Key": f"race-d3-{uuid.uuid4().hex}",
                    "If-Match": f'"{rev}"',
                },
            )
            assert res.status_code == 204
            return super().transcribe(request)

    race_worker = Worker(
        settings,
        queue=queue,
        handlers={
            "training.asr_transcribe": AsrTranscribeHandler(
                sqlite_session_factory, asr=_RacingAsr(), clock=clock, settings=settings
            ),
            "maintenance.purge_audio": PurgeAudioHandler(
                sqlite_session_factory, clock=clock, settings=settings
            ),
        },
        clock=clock,
    )
    assert race_worker.run_once() == 1
    assert race_worker.skipped == 1
    assert race_worker.run_once() == 1  # PurgeAudioHandler

    with sqlite_session_factory() as session:
        t3 = session.get(Turn, uuid.UUID(t3_id))
        assert t3 is not None and t3.state == TurnState.DISCARDED.value
        assert (
            session.execute(
                select(Utterance).where(
                    Utterance.turn_id == uuid.UUID(t3_id),
                    Utterance.kind == UtteranceKind.ASR_DRAFT.value,
                )
            ).scalar_one_or_none()
            is None
        )

    # D) ROLE_PENDING 与 COMPLETE 仍然返回 409 TURN_NOT_DISCARDABLE
    rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]
    with sqlite_session_factory() as session:
        for state_val in (TurnState.ROLE_PENDING.value, TurnState.COMPLETE.value):
            t_locked = Turn(
                session_id=uuid.UUID(session_id),
                ordinal=10 if state_val == TurnState.ROLE_PENDING.value else 11,
                state=state_val,
                modality=Modality.VOICE.value,
                phase_code="impact_ack",
                question_kind=TurnQuestionKind.PROBE,
                question_text="不可放弃",
            )
            session.add(t_locked)
            session.flush()
            tid = t_locked.id
            session.commit()
            res = client.post(
                f"/api/v1/sessions/{session_id}/turns/{tid}/discard",
                headers={
                    "X-CSRF-Token": _csrf(client),
                    "Idempotency-Key": f"nodisc-{state_val}-{uuid.uuid4().hex}",
                    "If-Match": f'"{rev}"',
                },
            )
            assert res.status_code == 409
            assert res.json()["code"] == "TURN_NOT_DISCARDABLE"


def test_asr_retryable_failure_typed_recovery_cancels_job_and_attempt2_recovers(
    sqlite_session_factory, pack, contracts, tmp_path: Path
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    staging_dir = tmp_path / "retry-audio"
    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "mock",
            "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir),
        }
    )
    app = create_app(settings, session_factory=sqlite_session_factory)
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "asr-retry-user")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    session_id = sess["sessionId"]

    class _FlakyTimeoutAsr:
        provider_id = "mock"
        egress = False

        def __init__(self, fail_times: int) -> None:
            self.fail_times = fail_times
            self.calls = 0

        def transcribe(self, _request: AsrRequest) -> AsrResult:
            self.calls += 1
            if self.calls <= self.fail_times:
                raise ProviderTimeout("asr timed out", detail="timeout_attempt_1")
            return AsrResult(
                text="重试后成功转写的作答内容",
                confidence=0.95,
                model_id="mock-asr",
                usage=Usage(latency_ms=5),
                quality={"provider": "mock"},
            )

    def _create_and_upload_turn() -> tuple[str, int]:
        cur_rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]
        vt = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "voice"},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"vt-{uuid.uuid4().hex}",
                "If-Match": f'"{cur_rev}"',
            },
        )
        assert vt.status_code == 202, vt.text
        tid = vt.json()["turnId"]
        rev_after_vt = vt.json()["revision"]
        up = client.post(
            f"/api/v1/sessions/{session_id}/turns/{tid}/audio",
            files={"file": ("retry.wav", _make_pcm16_wav(), "audio/wav")},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"up-{uuid.uuid4().hex}",
                "If-Match": f'"{rev_after_vt}"',
            },
        )
        assert up.status_code == 202, up.text
        return tid, up.json()["revision"]

    clock = FixedClock(datetime.now(UTC))
    queue = JobQueue(sqlite_session_factory, clock=clock)

    # A) 尝试 1 可重试超时 -> Turn=FAILED 且 Job 仍为 pending(attempts=1)，随后 typed_recovery 取消重试作业并清理暂存音频
    t1_id, rev1 = _create_and_upload_turn()
    clock.advance(5)
    worker1 = Worker(
        settings,
        queue=queue,
        handlers={
            "training.asr_transcribe": AsrTranscribeHandler(
                sqlite_session_factory,
                asr=_FlakyTimeoutAsr(fail_times=2),  # type: ignore[arg-type]
                clock=clock,
                settings=settings,
            ),
            "maintenance.purge_audio": PurgeAudioHandler(
                sqlite_session_factory, clock=clock, settings=settings
            ),
        },
        clock=clock,
    )
    assert worker1.run_once() == 1
    assert worker1.failed == 1

    with sqlite_session_factory() as session:
        t1 = session.get(Turn, uuid.UUID(t1_id))
        assert t1 is not None and t1.state == TurnState.FAILED.value
        assert t1.failure_code == "ASR_TIMEOUT"
        j1 = session.execute(
            select(Job).where(
                Job.job_type == "training.asr_transcribe",
                Job.logical_key == f"turn:{t1_id}",
            )
        ).scalar_one()
        assert j1.state == JobState.PENDING.value
        assert j1.attempts == 1
        assert j1.attempts < j1.max_attempts

    rec_res = client.put(
        f"/api/v1/sessions/{session_id}/turns/{t1_id}/confirm",
        json={"source": "typed_recovery", "text": "超时后直接改为文字补救提交。"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"rec-{uuid.uuid4().hex}",
            "If-Match": f'"{rev1}"',
        },
    )
    assert rec_res.status_code == 202, rec_res.text
    clock.advance(5)

    with sqlite_session_factory() as session:
        j1_after = session.execute(
            select(Job).where(
                Job.job_type == "training.asr_transcribe",
                Job.logical_key == f"turn:{t1_id}",
            )
        ).scalar_one()
        assert j1_after.state == JobState.CANCELLED.value
        assert j1_after.last_error_code == "typed_recovery"

    assert worker1.run_once() == 1  # maintenance.purge_audio
    with sqlite_session_factory() as session:
        row1 = session.execute(
            select(AudioStaging).where(AudioStaging.turn_id == uuid.UUID(t1_id))
        ).scalar_one()
        assert row1.status == AudioStagingStatus.PURGED.value

    # 将轮次 1 完成以继续创建轮次 2 验证第 2 次重试从 FAILED -> TRANSCRIPT_REVIEW 恢复
    actor_worker = Worker(
        settings,
        queue=queue,
        handlers={
            "training.actor_turn": ActorTurnHandler(
                sqlite_session_factory, actor=MockActorProvider(), clock=clock
            )
        },
        clock=clock,
    )
    assert actor_worker.run_once() == 1
    assert client.get(f"/api/v1/sessions/{session_id}/turns/{t1_id}").json()["state"] == "COMPLETE"

    # B) 尝试 1 失败进入 FAILED，到达重试时间后尝试 2 成功并从 FAILED -> TRANSCRIPT_REVIEW
    t2_id, _ = _create_and_upload_turn()
    clock.advance(5)
    flaky_asr = _FlakyTimeoutAsr(fail_times=1)
    worker2 = Worker(
        settings,
        queue=queue,
        handlers={
            "training.asr_transcribe": AsrTranscribeHandler(
                sqlite_session_factory,
                asr=flaky_asr,  # type: ignore[arg-type]
                clock=clock,
                settings=settings,
            ),
            "maintenance.purge_audio": PurgeAudioHandler(
                sqlite_session_factory, clock=clock, settings=settings
            ),
        },
        clock=clock,
    )
    assert worker2.run_once() == 1
    assert worker2.failed == 1
    assert client.get(f"/api/v1/sessions/{session_id}/turns/{t2_id}").json()["state"] == "FAILED"

    clock.advance(300)
    assert worker2.run_once() == 1
    assert worker2.succeeded == 1
    td2 = client.get(f"/api/v1/sessions/{session_id}/turns/{t2_id}").json()
    assert td2["state"] == "TRANSCRIPT_REVIEW"
    assert td2["asrDraft"]["text"] == "重试后成功转写的作答内容"
    assert td2.get("failure") is None


def test_webm_upload_omitted_duration_succeeds_while_zero_duration_rejected(
    sqlite_session_factory, pack, contracts, tmp_path: Path
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "mock",
            "PLATFORM_AUDIO_STAGING_DIR": str(tmp_path / "webm-dur-audio"),
        }
    )
    app = create_app(settings, session_factory=sqlite_session_factory)
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "webm-duration-user")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    session_id = sess["sessionId"]

    vt = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt-webm-{uuid.uuid4().hex}",
            "If-Match": f'"{sess["revision"]}"',
        },
    )
    assert vt.status_code == 202, vt.text
    tid = vt.json()["turnId"]
    rev = vt.json()["revision"]
    webm_bytes = b"\x1a\x45\xdf\xa3" + b"\x00" * 64

    bad_res = client.post(
        f"/api/v1/sessions/{session_id}/turns/{tid}/audio",
        files={"file": ("unprobed.webm", webm_bytes, "audio/webm;codecs=opus")},
        data={"durationMs": "0"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up-webm-zero-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert bad_res.status_code == 422, bad_res.text
    assert bad_res.json()["code"] == "VALIDATION_FAILED"

    ok_res = client.post(
        f"/api/v1/sessions/{session_id}/turns/{tid}/audio",
        files={"file": ("unprobed.webm", webm_bytes, "audio/webm;codecs=opus")},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up-webm-omit-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert ok_res.status_code == 202, ok_res.text
    assert ok_res.json()["state"] == "ASR_PENDING"

    with sqlite_session_factory() as session:
        staged = session.execute(
            select(AudioStaging).where(AudioStaging.turn_id == uuid.UUID(tid))
        ).scalar_one()
        assert staged.detected_format == "webm"
        assert staged.duration_ms >= 1


def test_voice_upload_accepts_x_m4a_and_audio_mp3_and_rejects_mismatched_headers(
    sqlite_session_factory, pack, contracts, tmp_path: Path
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "mock",
            "PLATFORM_AUDIO_STAGING_DIR": str(tmp_path / "mime-alias-audio"),
        }
    )
    app = create_app(settings, session_factory=sqlite_session_factory)
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "mime-alias-user")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    session_id = sess["sessionId"]
    rev = sess["revision"]

    m4a_magic = b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A isom" + b"\x00" * 32
    mp3_magic = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 32

    for fname, blob, mime, expected_mime, expected_fmt in (
        ("clip.m4a", m4a_magic, "audio/x-m4a", "audio/mp4", "mp4"),
        ("clip.mp3", mp3_magic, "audio/mp3", "audio/mpeg", "mpeg"),
    ):
        vt = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={"modality": "voice"},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"vt-{fname}-{uuid.uuid4().hex}",
                "If-Match": f'"{rev}"',
            },
        )
        assert vt.status_code == 202, vt.text
        tid = vt.json()["turnId"]
        rev = vt.json()["revision"]

        bad = client.post(
            f"/api/v1/sessions/{session_id}/turns/{tid}/audio",
            files={"file": (fname, _make_pcm16_wav(), mime)},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"bad-{fname}-{uuid.uuid4().hex}",
                "If-Match": f'"{rev}"',
            },
        )
        assert bad.status_code == 415, bad.text
        assert bad.json()["code"] == "AUDIO_FORMAT_UNSUPPORTED"

        ok = client.post(
            f"/api/v1/sessions/{session_id}/turns/{tid}/audio",
            files={"file": (fname, blob, mime)},
            data={"durationMs": "1200"},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"ok-{fname}-{uuid.uuid4().hex}",
                "If-Match": f'"{rev}"',
            },
        )
        assert ok.status_code == 202, ok.text
        assert ok.json()["state"] == "ASR_PENDING"
        rev = ok.json()["revision"]

        with sqlite_session_factory() as session:
            staged = session.execute(
                select(AudioStaging).where(AudioStaging.turn_id == uuid.UUID(tid))
            ).scalar_one()
            assert staged.detected_mime == expected_mime
            assert staged.detected_format == expected_fmt

        discard = client.post(
            f"/api/v1/sessions/{session_id}/turns/{tid}/discard",
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"disc-{fname}-{uuid.uuid4().hex}",
                "If-Match": f'"{rev}"',
            },
        )
        assert discard.status_code == 204, discard.text
        rev = client.get(f"/api/v1/sessions/{session_id}").json()["revision"]


def test_abandon_session_expires_and_purges_staged_audio_on_disk(
    sqlite_session_factory, pack, contracts, tmp_path: Path
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    staging_dir = tmp_path / "abandon-purge-audio"
    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "mock",
            "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir),
        }
    )
    app = create_app(settings, session_factory=sqlite_session_factory)
    client = TestClient(_LoopbackClient(app), base_url="http://127.0.0.1")
    _register(client, "abandon-audio-user")
    _grant_consents(client, ("training_notice", "text_egress"))
    sess = _create_voice_session(client, release_id)
    session_id = sess["sessionId"]
    rev = sess["revision"]

    vt = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "voice"},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"vt-ab-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert vt.status_code == 202, vt.text
    tid = vt.json()["turnId"]
    rev = vt.json()["revision"]

    up = client.post(
        f"/api/v1/sessions/{session_id}/turns/{tid}/audio",
        files={"file": ("中文录音.wav", _make_pcm16_wav(), "audio/wav")},
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"up-ab-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert up.status_code == 202, up.text
    assert up.json()["state"] == "ASR_PENDING"
    rev = up.json()["revision"]
    assert any(p.is_file() for p in staging_dir.rglob("*"))

    ab = client.post(
        f"/api/v1/sessions/{session_id}/abandon",
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": f"ab-{uuid.uuid4().hex}",
            "If-Match": f'"{rev}"',
        },
    )
    assert ab.status_code == 204, ab.text

    with sqlite_session_factory() as session:
        asr_job = session.execute(
            select(Job).where(
                Job.job_type == "training.asr_transcribe",
                Job.logical_key == f"turn:{tid}",
            )
        ).scalar_one()
        assert asr_job.state == JobState.CANCELLED.value
        purge_job = session.execute(
            select(Job).where(
                Job.job_type == "maintenance.purge_audio",
                Job.target_id == uuid.UUID(session_id),
            )
        ).scalar_one()
        assert purge_job.state == JobState.PENDING.value

    clock = Clock()
    queue = JobQueue(sqlite_session_factory, clock=clock)
    worker = Worker(
        settings,
        queue=queue,
        handlers={
            "training.asr_transcribe": AsrTranscribeHandler(
                sqlite_session_factory, asr=MockAsrProvider(), clock=clock, settings=settings
            ),
            "maintenance.purge_audio": PurgeAudioHandler(
                sqlite_session_factory, clock=clock, settings=settings
            ),
        },
        clock=clock,
    )
    assert worker.run_once() == 1
    assert worker.succeeded == 1

    with sqlite_session_factory() as session:
        staged = session.execute(
            select(AudioStaging).where(AudioStaging.turn_id == uuid.UUID(tid))
        ).scalar_one()
        assert staged.status == AudioStagingStatus.PURGED.value
        assert staged.purged_at is not None
    assert not any(p.is_file() for p in staging_dir.rglob("*"))
