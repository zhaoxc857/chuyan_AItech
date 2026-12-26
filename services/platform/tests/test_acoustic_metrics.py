"""单元测试：音频魔数/大小/时长校验、WAV PCM VAD、声学指标装配、暂存越界防护与报告隔离。"""

from __future__ import annotations

import io
import json
import math
import struct
import uuid
import wave
from datetime import UTC, datetime
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry as SchemaRegistry
from referencing.jsonschema import DRAFT202012

from career_sim.audio import (
    MAX_AUDIO_BYTES,
    AudioFeatures,
    compute_acoustic_metrics,
    delete_audio,
    load_audio,
    merge_acoustic_notices,
    resolve_audio_staging_dir,
    save_audio,
    validate_and_inspect_audio,
)
from career_sim.content.pack import ReleasePack
from career_sim.domain.scoring import (
    Aggregation,
    Coverage,
    DimensionResult,
    ResolvedCriterion,
    build_report_payload,
)
from career_sim.enums import CriterionStatus, DimensionStatus, ErrorCode, Quality
from career_sim.errors import ApiError
from career_sim.usecases.evaluation import _comparison_key

REPO_ROOT = Path(__file__).resolve().parents[3]
CONTRACTS = REPO_ROOT / "contracts"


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


def _make_pcm_wav(
    segments: list[tuple[float, float]],
    *,
    sampwidth: int = 2,
    nchannels: int = 1,
    framerate: int = 16000,
    freq_hz: float = 440.0,
) -> bytes:
    """生成多段语音/静音拼接的 PCM WAV（支持 8/16/24/32-bit 与多声道）。"""
    buf = io.BytesIO()
    raw = bytearray()
    for dur_sec, amp in segments:
        nframes = int(round(dur_sec * framerate))
        for i in range(nframes):
            val = amp * math.sin(2.0 * math.pi * freq_hz * (i / framerate)) if amp > 0 else 0.0
            for _ in range(nchannels):
                if sampwidth == 1:
                    sample = max(0, min(255, int(round(val * 127.0 + 128.0))))
                    raw.append(sample)
                elif sampwidth == 2:
                    sample = max(-32768, min(32767, int(round(val * 32767.0))))
                    raw.extend(struct.pack("<h", sample))
                elif sampwidth == 3:
                    sample = max(-8388608, min(8388607, int(round(val * 8388607.0))))
                    raw.extend(sample.to_bytes(3, "little", signed=True))
                elif sampwidth == 4:
                    sample = max(-2147483648, min(2147483647, int(round(val * 2147483647.0))))
                    raw.extend(struct.pack("<i", sample))
                else:
                    raise ValueError(sampwidth)
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(nchannels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(framerate)
        wf.writeframes(bytes(raw))
    return buf.getvalue()


@pytest.mark.parametrize("sampwidth,nchannels", [(1, 1), (2, 1), (3, 1), (4, 2)])
def test_wav_pcm_vad_across_bit_depths_and_channels(sampwidth: int, nchannels: int) -> None:
    # 前导静音 0.4s -> 语音 0.6s -> 内部停顿 0.36s (>=250ms) -> 语音 0.6s -> 尾随静音 0.4s
    # 再加一段 <250ms 的微停顿 0.12s -> 语音 0.4s
    wav_bytes = _make_pcm_wav(
        [
            (0.40, 0.0),
            (0.60, 0.35),
            (0.36, 0.0),
            (0.60, 0.35),
            (0.12, 0.0),
            (0.40, 0.35),
            (0.40, 0.0),
        ],
        sampwidth=sampwidth,
        nchannels=nchannels,
        framerate=8000,
    )
    inspected = validate_and_inspect_audio(wav_bytes, declared_mime="audio/wav")
    assert inspected.fmt == "wav"
    assert inspected.mime == "audio/wav"
    assert inspected.duration_ms == 2880
    feat = inspected.audio_features
    # 前导/尾随静音不计入停顿，0.12s 微停顿不计入停顿，仅 0.36s 停顿计入
    assert feat.pause_count == 1
    assert 0.30 <= feat.total_pause_sec <= 0.42
    assert feat.mean_pause_sec == feat.total_pause_sec
    assert 1.60 <= feat.effective_speech_sec <= 1.85
    assert feat.notice is None


def test_wav_quiet_speech_and_pure_silence() -> None:
    # 低音量语音（amp=0.01，高于 0.003 底噪下限）应被自适应阈值检出
    quiet_wav = _make_pcm_wav([(0.5, 0.01), (0.3, 0.0), (0.5, 0.01)], sampwidth=2)
    quiet = validate_and_inspect_audio(quiet_wav, declared_mime="audio/x-wav")
    assert quiet.audio_features.pause_count == 1
    assert quiet.audio_features.effective_speech_sec > 0.8

    # 纯静音 WAV：effectiveSpeechSec == 0.0 且带提示
    silent_wav = _make_pcm_wav([(1.0, 0.0)], sampwidth=2)
    silent = validate_and_inspect_audio(silent_wav, declared_mime="audio/wave")
    assert silent.audio_features.effective_speech_sec == 0.0
    assert silent.audio_features.pause_count == 0
    assert silent.audio_features.notice is not None
    metrics = compute_acoustic_metrics(silent.audio_features, "你好")
    assert metrics["speechRateCharsPerMin"] == 0.0
    assert metrics["effectiveSpeechSec"] == 0.0


@pytest.mark.parametrize(
    "mime,magic,expected_fmt",
    [
        ("audio/webm;codecs=opus", b"\x1a\x45\xdf\xa3" + b"\x00" * 32, "webm"),
        ("audio/ogg", b"OggS" + b"\x00" * 32, "ogg"),
        ("audio/mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 16, "mp4"),
        ("audio/mpeg", b"ID3\x04\x00\x00" + b"\x00" * 24, "mpeg"),
        ("audio/mpeg", b"\xff\xfb\x90\x00" + b"\x00" * 24, "mpeg"),
    ],
)
def test_compressed_containers_and_duration_fallbacks(
    mime: str, magic: bytes, expected_fmt: str
) -> None:
    with_dur = validate_and_inspect_audio(magic, declared_mime=mime, duration_ms=12_000)
    assert with_dur.fmt == expected_fmt
    assert with_dur.duration_ms == 12_000
    assert with_dur.audio_features.effective_speech_sec == 12.0
    assert with_dur.audio_features.pause_count == 0
    assert with_dur.audio_features.notice is not None

    no_dur = validate_and_inspect_audio(magic, declared_mime=mime, duration_ms=None)
    assert no_dur.duration_ms == 1
    assert no_dur.audio_features.effective_speech_sec == 0.0
    assert no_dur.audio_features.notice is not None


def test_compute_acoustic_metrics_matches_json_schema_and_bounds() -> None:
    common_schema = json.loads((CONTRACTS / "schemas" / "common.schema.json").read_text(encoding="utf-8"))
    acoustic_schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": common_schema["$defs"],
        "$ref": "#/$defs/AcousticMetrics",
    }
    validator = Draft202012Validator(acoustic_schema, registry=_schema_registry())

    features = AudioFeatures(
        pause_count=2,
        total_pause_sec=0.85,
        mean_pause_sec=0.425,
        effective_speech_sec=6.0,
        notice=None,
    )
    metrics = compute_acoustic_metrics(
        features,
        "嗯，王经理您好！那个，我想先说一下周四上线的事情，就是核心流程会按期交付。",
    )
    validator.validate(metrics)
    assert metrics["fillerWordCount"] == 3  # 嗯, 那个, 就是
    assert 0.0 < metrics["fillerRate"] <= 1.0
    assert metrics["speechRateCharsPerMin"] > 0.0
    assert "notice" not in metrics

    # 纯填充词/极短文本 fillerRate 钳制在 [0, 1]
    extreme = compute_acoustic_metrics(features, "嗯啊呃就是然后那个这个")
    validator.validate(extreme)
    assert 0.0 <= extreme["fillerRate"] <= 1.0

    # 空文本与纯标点文本
    empty_metrics = compute_acoustic_metrics(features, "  ...！？ ")
    validator.validate(empty_metrics)
    assert empty_metrics["fillerWordCount"] == 0
    assert empty_metrics["fillerRate"] == 0.0
    assert empty_metrics["speechRateCharsPerMin"] == 0.0


def test_mixed_asr_notices_keep_demo_warning_once_before_truncation() -> None:
    demo = "本次使用模拟转写，声学数据仅供演示。"
    fallback = "语速基于录音总时长估算。"
    assert merge_acoustic_notices(fallback, demo, demo + fallback) == demo + fallback
    assert merge_acoustic_notices("长" * 300, demo) == (demo + "长" * 300)[:300]


def test_audio_upload_validation_rejections() -> None:
    # 空文件 -> 422
    with pytest.raises(ApiError) as exc_empty:
        validate_and_inspect_audio(b"", declared_mime="audio/wav")
    assert exc_empty.value.code == ErrorCode.VALIDATION_FAILED
    assert exc_empty.value.status == 422

    # 超过 8 MiB -> 413
    with pytest.raises(ApiError) as exc_large:
        validate_and_inspect_audio(b"RIFF\x00\x00\x00\x00WAVE" + b"\x00" * MAX_AUDIO_BYTES, declared_mime="audio/wav")
    assert exc_large.value.code == ErrorCode.AUDIO_TOO_LARGE
    assert exc_large.value.status == 413

    # 魔数伪装 / 类型不匹配 -> 415
    wav_bytes = _make_pcm_wav([(0.3, 0.2)])
    with pytest.raises(ApiError) as exc_mismatch:
        validate_and_inspect_audio(wav_bytes, declared_mime="audio/webm")
    assert exc_mismatch.value.code == ErrorCode.AUDIO_FORMAT_UNSUPPORTED
    assert exc_mismatch.value.status == 415

    with pytest.raises(ApiError) as exc_bad_magic:
        validate_and_inspect_audio(b"NOT_AUDIO_BYTES" * 4, declared_mime="audio/wav")
    assert exc_bad_magic.value.code == ErrorCode.AUDIO_FORMAT_UNSUPPORTED
    assert exc_bad_magic.value.status == 415

    # WAV / 压缩格式 durationMs <= 0 或 > 120s
    with pytest.raises(ApiError) as exc_wav_zero_dur:
        validate_and_inspect_audio(wav_bytes, declared_mime="audio/wav", duration_ms=0)
    assert exc_wav_zero_dur.value.code == ErrorCode.VALIDATION_FAILED
    assert exc_wav_zero_dur.value.status == 422

    with pytest.raises(ApiError) as exc_wav_neg_dur:
        validate_and_inspect_audio(wav_bytes, declared_mime="audio/wav", duration_ms=-1)
    assert exc_wav_neg_dur.value.code == ErrorCode.VALIDATION_FAILED
    assert exc_wav_neg_dur.value.status == 422

    webm_magic = b"\x1a\x45\xdf\xa3" + b"\x00" * 32
    with pytest.raises(ApiError) as exc_zero_dur:
        validate_and_inspect_audio(webm_magic, declared_mime="audio/webm", duration_ms=0)
    assert exc_zero_dur.value.code == ErrorCode.VALIDATION_FAILED

    with pytest.raises(ApiError) as exc_neg_dur:
        validate_and_inspect_audio(webm_magic, declared_mime="audio/webm", duration_ms=-1)
    assert exc_neg_dur.value.code == ErrorCode.VALIDATION_FAILED

    with pytest.raises(ApiError) as exc_long_dur:
        validate_and_inspect_audio(webm_magic, declared_mime="audio/webm", duration_ms=120_001)
    assert exc_long_dur.value.code == ErrorCode.AUDIO_TOO_LONG
    assert exc_long_dur.value.status == 422

    # WAV 真实帧长超过 120s -> 422 AUDIO_TOO_LONG（使用 100 Hz 采样率生成轻量化 121s WAV）
    long_wav = _make_pcm_wav([(121.0, 0.2)], sampwidth=1, framerate=100)
    with pytest.raises(ApiError) as exc_wav_long:
        validate_and_inspect_audio(long_wav, declared_mime="audio/wav")
    assert exc_wav_long.value.code == ErrorCode.AUDIO_TOO_LONG
    assert exc_wav_long.value.status == 422


def test_staging_path_traversal_confinement(tmp_path: Path) -> None:
    staging = resolve_audio_staging_dir(tmp_path)
    key = save_audio(staging, b"RIFF1234WAVE", ext="wav")
    assert (staging / key).is_file()
    assert load_audio(staging, key) == b"RIFF1234WAVE"

    with pytest.raises(ValueError):
        load_audio(staging, "../escape.wav")
    with pytest.raises(ValueError):
        load_audio(staging, str((tmp_path.parent / "abs.wav").resolve()))

    assert delete_audio(staging, "../escape.wav") is False
    assert delete_audio(staging, key) is True
    assert delete_audio(staging, key) is False
    assert load_audio(staging, key) == b""


def test_report_payload_auxiliary_metrics_and_input_contract_isolation() -> None:
    pack_doc = json.loads((CONTRACTS / "fixtures" / "c01-release-pack.json").read_text(encoding="utf-8"))
    pack = ReleasePack(pack_doc)
    assert _comparison_key(
        pack=pack,
        judge_model_id="stub-judge",
        script_fallback_used=False,
        modality="text",
    )["inputContract"] == "text_only"

    pack_doc["content"]["rubric"]["inputContract"] = "text_or_voice"
    voice_pack = ReleasePack(pack_doc)
    assert _comparison_key(
        pack=voice_pack,
        judge_model_id="stub-judge",
        script_fallback_used=False,
        modality="voice",
    )["inputContract"] == "text_or_voice"

    agg = Aggregation(
        quality=Quality.COMPLETE.value,
        overall_score=80.0,
        overall_score_display="80.0",
        dimensions=[
            DimensionResult(
                code="D1",
                name="结论先行",
                status=DimensionStatus.OBSERVED.value,
                score=80.0,
                weight=1.0,
                criteria=["D1.1"],
                observed_criteria=1,
            )
        ],
        coverage=Coverage(
            completed_turns=1,
            max_completed_turns=4,
            bound_criteria=1,
            observed_criteria=1,
            not_observed_criteria=0,
            not_applicable_criteria=0,
            required_criteria=1,
            required_observed_criteria=1,
            coverage_ratio=1.0,
            required_coverage_ratio=1.0,
            insufficient_coverage=False,
        ),
    )
    resolved = [
        ResolvedCriterion(
            code="D1.1",
            status=CriterionStatus.NOT_OBSERVED.value,
            level=None,
            not_observed_reason="no_valid_evidence",
        )
    ]
    base_kwargs = dict(
        report_id=uuid.uuid4(),
        session_id=uuid.uuid4(),
        snapshot_id=uuid.uuid4(),
        scenario_stable_key="c01",
        scenario_title="测试场景",
        release_id=uuid.uuid4(),
        resolved=resolved,
        aggregation=agg,
        comparison_key=_comparison_key(
            pack=voice_pack,
            judge_model_id="stub-judge",
            script_fallback_used=False,
            modality="voice",
        ),
        generated_by={
            "providerProfileId": "byok-openai-compatible",
            "actorModelId": "stub-actor",
            "judgeModelId": "stub-judge",
            "scorerPolicyVersion": "0.1.0",
            "promptVersion": "0.1.0",
            "pipeline": "actor_judge_separated",
        },
        generated_at=datetime.now(UTC),
        summary="测试总结",
        samples_used=2,
    )
    without_aux = build_report_payload(**base_kwargs)
    assert "auxiliaryMetrics" not in without_aux

    acoustic = compute_acoustic_metrics(
        AudioFeatures(pause_count=1, total_pause_sec=0.35, mean_pause_sec=0.35, effective_speech_sec=4.0),
        "周四可以交付核心流程，谢谢。",
    )
    acoustic["sampleCount"] = 1
    with_aux = build_report_payload(**base_kwargs, auxiliary_metrics={"acoustic": acoustic})
    assert with_aux["auxiliaryMetrics"] == {"acoustic": acoustic}
    assert with_aux["overallScore"] == without_aux["overallScore"]
    assert with_aux["dimensions"] == without_aux["dimensions"]
    assert with_aux["criteria"] == without_aux["criteria"]

    report_schema = json.loads((CONTRACTS / "schemas" / "report.schema.json").read_text(encoding="utf-8"))
    Draft202012Validator(report_schema, registry=_schema_registry()).validate(with_aux)
    Draft202012Validator(report_schema, registry=_schema_registry()).validate(without_aux)


def test_post_audio_commit_failure_cleans_up_staged_file(
    sqlite_session_factory, pack, contracts, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient
    from sqlalchemy import select

    from career_sim.api.app import create_app
    from career_sim.api.deps import WriteContext
    from career_sim.config import Settings
    from career_sim.content.seed import seed_release_pack
    from career_sim.domain.models import AudioStaging

    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()

    staging_dir = tmp_path / "audio_staging"
    settings = Settings.from_env(
        {
            "PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:",
            "PLATFORM_ENVIRONMENT": "local",
            "PLATFORM_PROVIDER_MODE": "mock",
            "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir),
        }
    )
    app = create_app(settings, session_factory=sqlite_session_factory)
    client = TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)

    def _headers(if_match: str | None = None) -> dict[str, str]:
        csrf = client.get("/api/v1/auth/csrf").json()["csrfToken"]
        out = {
            "X-CSRF-Token": csrf,
            "Idempotency-Key": uuid.uuid4().hex,
            "Origin": "http://127.0.0.1",
        }
        if if_match is not None:
            out["If-Match"] = if_match
        return out

    assert client.post(
        "/api/v1/auth/register",
        json={"handle": "commit_fail_user", "password": "commit-fail-pwd-123"},
        headers={"Idempotency-Key": uuid.uuid4().hex},
    ).status_code == 201
    for purpose in ("training_notice", "text_egress", "voice_asr_egress"):
        assert client.put(
            f"/api/v1/me/consents/{purpose}",
            json={"granted": True, "noticeVersion": "1.0.0"},
            headers=_headers(),
        ).status_code == 200

    sess_res = client.post(
        "/api/v1/sessions",
        json={"scenarioId": "c01", "releaseId": str(seeded.release_id), "modality": "voice"},
        headers=_headers(),
    )
    assert sess_res.status_code == 201
    session_id = sess_res.json()["sessionId"]
    rev = sess_res.json()["revision"]

    turn_res = client.post(
        f"/api/v1/sessions/{session_id}/turns",
        json={"modality": "voice"},
        headers=_headers(if_match=f'"{rev}"'),
    )
    assert turn_res.status_code == 202
    upload_url = turn_res.json()["uploadUrl"]
    rev = turn_res.json()["revision"]

    def _boom(self, response) -> None:
        raise RuntimeError("simulated_commit_failure")

    monkeypatch.setattr(WriteContext, "remember", _boom)

    wav_bytes = _make_pcm_wav([(0.5, 0.2)])
    res = client.post(
        upload_url,
        files={"file": ("fail.wav", wav_bytes, "audio/wav")},
        headers=_headers(if_match=f'"{rev}"'),
    )
    assert res.status_code == 500
    assert list(staging_dir.glob("*")) == []
    with sqlite_session_factory() as s:
        assert s.execute(select(AudioStaging)).scalars().all() == []
