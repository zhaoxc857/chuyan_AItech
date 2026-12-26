"""本机临时字幕只读验证，全程使用 SQLite、合成短音频和内存识别器。"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from career_sim.api.app import create_app
from career_sim.clock import utcnow
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AudioStaging,
    IdempotencyRecord,
    SessionState,
    TrainingSession,
    Turn,
    Utterance,
)
from career_sim.providers.local_asr import MODEL_FILENAME, TOKENS_FILENAME, LocalAsrProvider
from career_sim.providers.resolver import ProviderResolver
from career_sim.usecases.identity import NOTICE_VERSION
from test_local_asr import (
    _FakeRecognizer,
    _make_silent_wav,
    _make_tone_wav,
    _write_dummy_model_files,
)
from test_tts_and_capabilities_api import (
    _create_session,
    _csrf,
    _grant_consents,
    _guest,
    _LoopbackClient,
    _register,
)

ORIGIN = "http://127.0.0.1:41990"


@pytest.fixture
def preview(tmp_path, sqlite_session_factory, pack, contracts, monkeypatch):
    with sqlite_session_factory() as db:
        release = str(seed_release_pack(db, pack, contracts).release_id)
        db.commit()
    model_dir = tmp_path / "model"
    model_sha, tokens_sha = _write_dummy_model_files(model_dir)
    recognizer = _FakeRecognizer("  临时字幕样例  ")
    loads = []

    def load(path):
        loads.append(path)
        return recognizer

    def forbidden(*args, **kwargs):
        pytest.fail("预览不得使用下载、外发或录音暂存")

    monkeypatch.setattr("urllib.request.urlopen", forbidden)
    settings = Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto", "PLATFORM_PROVIDER_ASR": "local"})
    resolver = ProviderResolver(settings, audio_loader=forbidden)
    local = LocalAsrProvider(
        model_dir=model_dir, auto_download=True, recognizer_factory=load, audio_loader=forbidden,
        expected_file_hashes={MODEL_FILENAME: model_sha, TOKENS_FILENAME: tokens_sha},
    )
    resolver._local_asr = local
    app = create_app(settings, session_factory=sqlite_session_factory, provider_resolver=resolver)
    client = TestClient(_LoopbackClient(app), base_url=ORIGIN)
    _register(client, "preview-owner")
    _grant_consents(client, ("training_notice", "text_egress"))
    session = _create_session(client, release, modality="voice")
    path = "/api/v1/sessions/" + session["sessionId"] + "/voice-preview"
    headers = {"Origin": ORIGIN, "Content-Type": "audio/wav", "X-CSRF-Token": _csrf(client)}
    wav = _make_tone_wav()
    return SimpleNamespace(
        client=client, app=app, session=session, path=path, db=sqlite_session_factory,
        settings=settings, resolver=resolver, local=local, loads=loads, recognizer=recognizer,
        wav=wav, headers=headers, model_dir=model_dir,
        send=lambda body=wav, **extra: client.post(path, content=body, headers={**headers, **extra}),
    )


def test_preview_only_in_memory_reuses_loaded_model_no_write_or_replay(preview):
    def snapshot():
        with preview.db() as db:
            return [db.scalar(select(func.count()).select_from(table))
                    for table in (IdempotencyRecord, Turn, Utterance, AudioStaging)] + [
                db.get(TrainingSession, uuid.UUID(preview.session["sessionId"])).revision
            ]

    before = snapshot()
    for body in [preview.wav, _make_tone_wav(duration_sec=6)]:
        response = preview.send(body, **{"Idempotency-Key": "preview-not-stored"})
        assert response.status_code == 200, response.text
        assert response.json() == {"text": "临时字幕样例"}
        assert response.headers["cache-control"] == "no-store"
    assert preview.loads == [preview.model_dir]
    assert [len(s.samples) for s in preview.recognizer.streams] == [9600, 96000]
    assert all(s.sample_rate == 16000 for s in preview.recognizer.streams)
    assert preview.send(_make_silent_wav()).json() == {"text": ""}
    preview.recognizer._transcript = ""
    assert preview.send().json() == {"text": ""}
    assert snapshot() == before


def test_preview_auth_csrf_owner_and_origin(preview):
    for address, identity, status in [
        ("127.0.0.1", None, 401), ("127.0.0.1", "guest", 403),
        ("127.0.0.1", "other", 404), ("192.0.2.1", "remote", 403),
    ]:
        client = TestClient(_LoopbackClient(preview.app, address), base_url=ORIGIN)
        if identity == "guest":
            _guest(client)
        elif identity:
            _register(client, "preview-" + identity)
        headers = {**preview.headers, "X-CSRF-Token": _csrf(client) if identity else ""}
        assert client.post(preview.path, headers=headers, content=preview.wav).status_code == status
    for extra in [
        {"X-CSRF-Token": ""}, {"Origin": "https://example.invalid"},
        {"Origin": ORIGIN.replace("http:", "https:")}, {"X-Forwarded-For": "127.0.0.1"},
    ]:
        assert preview.send(**extra).status_code == 403
    assert not preview.loads


def test_preview_requires_open_normal_voice_and_current_training_notice(preview):
    def set_fields(**values):
        with preview.db() as db:
            row = db.get(TrainingSession, uuid.UUID(preview.session["sessionId"]))
            for field, value in values.items():
                setattr(row, field, value)
            db.commit()

    set_fields(controlled_mode=True)
    assert preview.send().status_code == 403
    set_fields(controlled_mode=False, modality="text")
    assert preview.send().status_code == 403
    set_fields(modality="voice", state=SessionState.ABANDONED.value)
    assert preview.send().status_code == 409
    set_fields(state=SessionState.OPEN.value, expires_at=utcnow() - timedelta(minutes=1))
    assert preview.send().status_code == 409
    set_fields(expires_at=utcnow() + timedelta(minutes=1))
    revoked = preview.client.put(
        "/api/v1/me/consents/training_notice", headers={"Idempotency-Key": "withdraw-notice"},
        json={"granted": False, "noticeVersion": NOTICE_VERSION},
    )
    assert revoked.is_success
    assert preview.send().json()["code"] == "CONSENT_REQUIRED"
    assert not preview.loads


def test_preview_strict_wav_and_stream_limits(preview):
    assert preview.send(**{"Content-Type": "audio/mpeg"}).status_code == 415
    for body in (b"", b"bad", preview.wav[:-2], _make_tone_wav(sample_rate=8000)):
        assert preview.send(body).status_code == 415
    assert preview.send(b"x" * 192045).status_code == 413
    assert preview.send(iter([b"x" * 120000, b"y" * 80000])).status_code == 413
    assert not preview.loads


def test_preview_local_model_only_no_wait_download_or_fallback(preview, monkeypatch):
    for mode in ("mock", "http", "byok"):
        preview.resolver.settings = replace(preview.settings, provider_mode=mode, provider_asr="auto",
                                            provider_http_base_url="https://example.invalid" if mode == "http" else "")
        assert preview.send().status_code == 503
    preview.resolver.settings = preview.settings
    with preview.local._infer_lock:
        assert preview.send().status_code == 429
    (preview.model_dir / MODEL_FILENAME).unlink()
    monkeypatch.setattr("career_sim.providers.local_asr._DOWNLOAD_LOCK", None)
    assert preview.send().status_code == 503
    assert not preview.loads
