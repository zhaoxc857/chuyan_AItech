"""Tier 5 白盒对抗性回归测试（覆盖 Finding 1-6 与边界安全加固）。"""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import sys
import tempfile
import uuid
import wave
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from career_sim.api.app import create_app
from career_sim.audio import validate_and_inspect_audio
from career_sim.clock import FixedClock
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.evidence import AnswerSegments, verify_judge_criteria
from career_sim.domain.models import (
    AssessmentSnapshot,
    AudioStaging,
    AudioStagingStatus,
    Job,
    JobState,
    Modality,
    Principal,
    PrincipalKind,
    Report,
    SessionState,
    TrainingSession,
    Turn,
    TurnFailureCode,
    TurnState,
)
from career_sim.enums import ConsentPurpose, ErrorCode, JudgeRejectionReason
from career_sim.jobs.queue import EnqueueRequest, JobQueue
from career_sim.jobs.worker import Worker
from career_sim.providers.base import (
    JudgeConfig,
    JudgeCriterion,
    JudgeEvidence,
    JudgeOutput,
    ProviderTimeout,
    Usage,
)
from career_sim.providers.mock import MockActorProvider, MockAsrProvider
from career_sim.providers.openai_compatible import _encode_multipart, _is_public_ip
from career_sim.providers.resolver import ProviderResolver
from career_sim.usecases import evaluation, identity, research, training
from career_sim.usecases.release_content import confirmed_answers
from career_sim.worker.handlers import (
    ActorTurnHandler,
    AsrTranscribeHandler,
    JudgeScoreHandler,
    PurgeAudioHandler,
    ReportBuildHandler,
)
from conftest import make_sqlite_engine

REPO_ROOT = Path(__file__).resolve().parents[3]
RESEARCH_DIR = REPO_ROOT / "research"
if str(RESEARCH_DIR) not in sys.path:
    sys.path.append(str(RESEARCH_DIR))

import receipt_importer  # noqa: E402


def _make_wav_bytes(duration_ms: int = 200, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    frames = max(1, int(sample_rate * duration_ms / 1000))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x01\x00" * frames)
    return buf.getvalue()


def _setup_principal_and_session(
    session_factory,
    pack,
    contracts,
    *,
    now: datetime,
    modality: Modality = Modality.TEXT,
    controlled_mode: bool = False,
    study_arm: str | None = None,
    timepoint: str | None = None,
    form_id: str | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    with session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        principal = Principal(kind=PrincipalKind.ACCOUNT.value, revision=1, last_seen_at=now)
        session.add(principal)
        session.flush()
        for purpose in (
            ConsentPurpose.TRAINING_NOTICE.value,
            ConsentPurpose.TEXT_EGRESS.value,
            ConsentPurpose.VOICE_ASR_EGRESS.value,
            ConsentPurpose.RESEARCH_PARTICIPATION.value,
        ):
            identity.update_consent(
                session,
                principal,
                purpose=purpose,
                granted=True,
                notice_version=identity.NOTICE_VERSION,
                now=now,
            )
        sess = TrainingSession(
            principal_id=principal.id,
            release_id=seeded.release_id,
            state=SessionState.OPEN.value,
            revision=1,
            modality=modality.value,
            phase_code=pack.opening_phase_code,
            controlled_mode=controlled_mode,
            study_arm=study_arm,
            timepoint=timepoint,
            form_id=form_id,
            expires_at=now + timedelta(hours=1),
            created_at=now,
            updated_at=now,
        )
        session.add(sess)
        session.commit()
        return principal.id, sess.id, seeded.release_id


def test_discarded_turns_do_not_exhaust_max_completed_turns_or_pollute_recent_turns(
    pack, contracts
) -> None:
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
        clock = FixedClock(now)
        queue = JobQueue(factory, clock=clock)
        principal_id, session_id, _ = _setup_principal_and_session(
            factory, pack, contracts, now=now, modality=Modality.VOICE
        )

        # 1. 创建并丢弃 max_completed_turns (8) 个失败语音轮次
        for _ in range(pack.max_completed_turns):
            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                assert ts is not None
                turn = training.create_voice_turn(session, training=ts, now=now)
                turn.state = TurnState.FAILED.value
                turn.failure_code = TurnFailureCode.ASR_TIMEOUT.value
                session.commit()
            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                t = session.execute(
                    select(Turn)
                    .where(Turn.session_id == session_id)
                    .order_by(Turn.ordinal.desc())
                    .limit(1)
                ).scalar_one()
                assert ts is not None
                training.discard_turn(session, training=ts, turn=t, now=now, queue=queue)
                session.commit()

        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            assert ts is not None
            detail = training.session_detail(session, ts, PrincipalKind.ACCOUNT.value)
            assert detail["progress"]["completedTurns"] == 0
            assert detail["recentTurns"] == []
            assert "submit" not in detail["allowedActions"]
            assert "create_turn" in detail["allowedActions"]

        # 2. 仍应能完整创建并完成全部 8 个有效作答轮次
        actor_worker = Worker(
            Settings.from_env({"PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:"}),
            queue=queue,
            handlers={"training.actor_turn": ActorTurnHandler(factory, MockActorProvider(), clock=clock)},
            clock=clock,
        )
        for idx in range(pack.max_completed_turns):
            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                assert ts is not None
                turn = training.create_text_turn(
                    session,
                    training=ts,
                    text=f"第 {idx + 1} 轮完整说明：我们先对齐影响范围，周五前先交付核心流程联调版本。",
                    now=now,
                    queue=queue,
                )
                session.commit()
                assert turn.ordinal == pack.max_completed_turns + idx + 1
            assert actor_worker.run_once() == 1

        # 第 9 个已完成轮次必须被 max_completed_turns 拦截
        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            assert ts is not None
            with pytest.raises(training.TrainingError) as exc_info:
                training.create_text_turn(
                    session, training=ts, text="超出轮次上限", now=now, queue=queue
                )
            assert exc_info.value.code == ErrorCode.SUBMIT_NOT_ALLOWED

            detail = training.session_detail(session, ts, PrincipalKind.ACCOUNT.value)
            assert detail["progress"]["completedTurns"] == pack.max_completed_turns
            assert len(detail["recentTurns"]) == pack.max_completed_turns
            assert all(t["state"] == TurnState.COMPLETE.value for t in detail["recentTurns"])
            utterance_ids = [t["studentAnswer"]["utteranceId"] for t in detail["recentTurns"]]
            assert utterance_ids == [
                f"answer-{n:02d}"
                for n in range(pack.max_completed_turns + 1, 2 * pack.max_completed_turns + 1)
            ]
    finally:
        engine.dispose()


def test_worker_resolve_asr_terminal_failure_marks_turn_failed_and_purges_audio(
    pack, contracts
) -> None:
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 8, 5, tzinfo=UTC)
        clock = FixedClock(now)
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings.from_env(
                {
                    "PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:",
                    "PLATFORM_PROVIDER_MODE": "byok",
                    "PLATFORM_AUDIO_STAGING_DIR": tmp,
                }
            )
            queue = JobQueue(
                factory,
                clock=clock,
                backoff_base_seconds=0.0,
                backoff_cap_seconds=0.0,
                backoff_jitter_ratio=0.0,
                default_max_attempts=2,
            )
            _, session_id, _ = _setup_principal_and_session(
                factory, pack, contracts, now=now, modality=Modality.VOICE
            )
            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                assert ts is not None
                turn = training.create_voice_turn(session, training=ts, now=now)
                training.attach_turn_audio(
                    session,
                    training=ts,
                    turn=turn,
                    file_bytes=_make_wav_bytes(),
                    declared_mime="audio/wav",
                    duration_ms=200,
                    now=now,
                    queue=queue,
                    settings=settings,
                )
                turn_id = turn.id
                audio_row = session.execute(
                    select(AudioStaging).where(AudioStaging.turn_id == turn_id)
                ).scalar_one()
                storage_path = Path(tmp) / audio_row.storage_key
                assert storage_path.is_file()
                session.commit()

            resolver = ProviderResolver(settings)
            worker = Worker(
                settings,
                queue=queue,
                handlers={
                    "training.asr_transcribe": AsrTranscribeHandler(
                        factory, resolver=resolver, clock=clock, settings=settings
                    ),
                    "maintenance.purge_audio": PurgeAudioHandler(
                        factory, clock=clock, settings=settings
                    ),
                },
                clock=clock,
            )
            # 连续执行直到重试耗尽并执行 purge_audio
            for _ in range(5):
                if worker.run_once() == 0:
                    break

            with factory() as session:
                asr_job = session.execute(
                    select(Job).where(Job.job_type == "training.asr_transcribe")
                ).scalar_one()
                refreshed_turn = session.get(Turn, turn_id)
                refreshed_audio = session.execute(
                    select(AudioStaging).where(AudioStaging.turn_id == turn_id)
                ).scalar_one()
                assert asr_job.state == JobState.DEAD.value
                assert refreshed_turn is not None
                assert refreshed_turn.state == TurnState.FAILED.value
                assert refreshed_audio.status == AudioStagingStatus.PURGED.value
                assert not storage_path.exists()
    finally:
        engine.dispose()


def test_worker_asr_consent_revoked_expires_and_purges_staged_audio(pack, contracts) -> None:
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 8, 10, tzinfo=UTC)
        clock = FixedClock(now)
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings.from_env(
                {
                    "PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:",
                    "PLATFORM_PROVIDER_MODE": "http",
                    "PLATFORM_PROVIDER_HTTP_BASE_URL": "http://127.0.0.1:9999/v1",
                    "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "true",
                    "PLATFORM_AUDIO_STAGING_DIR": tmp,
                }
            )
            queue = JobQueue(factory, clock=clock)
            principal_id, session_id, _ = _setup_principal_and_session(
                factory, pack, contracts, now=now, modality=Modality.VOICE
            )
            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                assert ts is not None
                turn = training.create_voice_turn(session, training=ts, now=now)
                training.attach_turn_audio(
                    session,
                    training=ts,
                    turn=turn,
                    file_bytes=_make_wav_bytes(),
                    declared_mime="audio/wav",
                    duration_ms=200,
                    now=now,
                    queue=queue,
                    settings=settings,
                )
                turn_id = turn.id
                audio_row = session.execute(
                    select(AudioStaging).where(AudioStaging.turn_id == turn_id)
                ).scalar_one()
                storage_path = Path(tmp) / audio_row.storage_key
                assert storage_path.is_file()
                session.commit()

            # 上传后、ASR 执行前撤销 voice_asr_egress 同意
            with factory() as session:
                p_row = session.get(Principal, principal_id)
                assert p_row is not None
                identity.update_consent(
                    session,
                    p_row,
                    purpose=ConsentPurpose.VOICE_ASR_EGRESS.value,
                    granted=False,
                    notice_version=identity.NOTICE_VERSION,
                    now=now + timedelta(seconds=1),
                )
                session.commit()

            resolver = ProviderResolver(settings, overrides={"asr": MockAsrProvider(text="不应写回")})
            worker = Worker(
                settings,
                queue=queue,
                handlers={
                    "training.asr_transcribe": AsrTranscribeHandler(
                        factory,
                        resolver=resolver,
                        clock=clock,
                        settings=settings,
                    ),
                    "maintenance.purge_audio": PurgeAudioHandler(
                        factory, clock=clock, settings=settings
                    ),
                },
                clock=clock,
            )

            assert worker.run_once() == 1
            assert worker.run_once() == 1

            with factory() as session:
                asr_job = session.execute(
                    select(Job).where(Job.job_type == "training.asr_transcribe")
                ).scalar_one()
                refreshed_turn = session.get(Turn, turn_id)
                refreshed_audio = session.execute(
                    select(AudioStaging).where(AudioStaging.turn_id == turn_id)
                ).scalar_one()
                assert asr_job.state == JobState.DEAD.value
                assert asr_job.last_error_code == "consent_required"
                assert refreshed_turn is not None
                assert refreshed_turn.state == TurnState.FAILED.value
                assert refreshed_audio.status == AudioStagingStatus.PURGED.value
                assert not storage_path.exists()
    finally:
        engine.dispose()


def test_worker_resolve_actor_terminal_failure_marks_turn_failed(pack, contracts) -> None:
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 8, 15, tzinfo=UTC)
        clock = FixedClock(now)
        settings = Settings.from_env(
            {
                "PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:",
                "PLATFORM_PROVIDER_MODE": "byok",
            }
        )
        queue = JobQueue(
            factory,
            clock=clock,
            backoff_base_seconds=0.0,
            backoff_cap_seconds=0.0,
            backoff_jitter_ratio=0.0,
            default_max_attempts=2,
        )
        _, session_id, _ = _setup_principal_and_session(
            factory, pack, contracts, now=now, modality=Modality.TEXT
        )
        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            assert ts is not None
            turn = training.create_text_turn(
                session, training=ts, text="测试 Actor 缺失 BYOK 槽位终态失败", now=now, queue=queue
            )
            turn_id = turn.id
            session.commit()

        resolver = ProviderResolver(settings)
        worker = Worker(
            settings,
            queue=queue,
            handlers={
                "training.actor_turn": ActorTurnHandler(factory, resolver=resolver, clock=clock)
            },
            clock=clock,
        )
        for _ in range(4):
            if worker.run_once() == 0:
                break

        with factory() as session:
            actor_job = session.execute(
                select(Job).where(Job.job_type == "training.actor_turn")
            ).scalar_one()
            refreshed_turn = session.get(Turn, turn_id)
            assert actor_job.state == JobState.DEAD.value
            assert refreshed_turn is not None
            assert refreshed_turn.state == TurnState.FAILED.value
    finally:
        engine.dispose()


def test_concurrent_register_same_handle_returns_409_handle_taken(
    sqlite_session_factory, monkeypatch
) -> None:
    app = create_app(Settings(), session_factory=sqlite_session_factory)
    client = TestClient(app)

    from sqlalchemy.orm import Session as SqlSession

    original_flush = SqlSession.flush
    calls = {"count": 0}

    def _race_flush(self, *args, **kwargs):
        calls["count"] += 1
        # 第 1 次 flush 为 Principal；第 2 次 flush 为 Account，模拟并发事务先写入唯一账号名
        if calls["count"] == 2:
            raise IntegrityError(
                "INSERT INTO accounts ...",
                {},
                Exception("UNIQUE constraint failed: accounts.handle_norm"),
            )
        return original_flush(self, *args, **kwargs)

    monkeypatch.setattr(SqlSession, "flush", _race_flush)

    resp = client.post(
        "/api/v1/auth/register",
        json={"handle": "concurrent_user_01", "password": "correct-horse-battery-42"},
        headers={"Idempotency-Key": f"race-{uuid.uuid4().hex}"},
    )
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == ErrorCode.HANDLE_TAKEN.value


def test_research_receipt_pii_in_transcript_redacted_and_verified_by_importer(
    pack, contracts
) -> None:
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 8, 20, tzinfo=UTC)
        clock = FixedClock(now)
        queue = JobQueue(factory, clock=clock)
        principal_id, session_id, _ = _setup_principal_and_session(
            factory, pack, contracts, now=now, modality=Modality.TEXT, controlled_mode=True,
            study_arm="intervention", timepoint="T0", form_id="form_a",
        )
        answer_with_pii = (
            r"王经理您好，请把最新验收清单发至 wang@example.com 或致电 13800138000 / 010-12345678，"
            r"本地日志路径在 C:\Users\alice\a.txt 和 /home/bob/report.log。"
            "周五前先交付核心流程联调版本，完整验收顺延到下周二。"
        )
        actor_worker = Worker(
            Settings.from_env({"PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:"}),
            queue=queue,
            handlers={"training.actor_turn": ActorTurnHandler(factory, MockActorProvider(), clock=clock)},
            clock=clock,
        )
        for idx in range(pack.min_completed_turns):
            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                assert ts is not None
                training.create_text_turn(
                    session,
                    training=ts,
                    text=answer_with_pii if idx == 0 else "已同步核心版本缓冲方案并预约周五前复核。",
                    now=now,
                    queue=queue,
                )
                session.commit()
            assert actor_worker.run_once() == 1

        class _PiiQuotingJudge:
            def review(self, request):
                first = request.confirmed_answers[0]
                seg_id = first.segments[0][0]
                quote = "wang@example.com 或致电 13800138000"
                criteria = []
                for code in request.issued_criteria:
                    criteria.append(
                        JudgeCriterion(
                            code=code,
                            status="observed",
                            level=4,
                            evidence=[
                                JudgeEvidence(
                                    utterance_id=first.utterance_id,
                                    segment_id=seg_id,
                                    quote=quote,
                                )
                            ],
                            finding="已说明影响与缓冲方案",
                            action="继续保持",
                        )
                    )
                return JudgeOutput(
                    schema_version="1.0.0",
                    sample_id=f"sample-{uuid.uuid4().hex[:8]}",
                    kind="primary",
                    snapshot_id=request.snapshot_id,
                    scenario_stable_key=request.scenario_stable_key,
                    judge=request.judge
                    or JudgeConfig(
                        provider="mock",
                        model_id="mock-judge-v1",
                        temperature=0.0,
                    ),
                    issued_criteria=request.issued_criteria,
                    criteria=criteria,
                    rejected=[],
                    usage=Usage(input_tokens=10, output_tokens=10, latency_ms=1),
                    request_key=request.request_key,
                )

        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            assert ts is not None
            training.submit_session(session, training=ts, now=now, queue=queue)
            session.commit()

        judge_worker = Worker(
            Settings.from_env({"PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:"}),
            queue=queue,
            handlers={
                "assessment.judge_score": JudgeScoreHandler(factory, _PiiQuotingJudge(), clock=clock),
                "assessment.report_build": ReportBuildHandler(factory, clock=clock),
            },
            clock=clock,
        )
        for _ in range(10):
            if judge_worker.run_once() == 0:
                break

        with factory() as session:
            receipt = research.build_research_receipt(
                session,
                principal_id=principal_id,
                session_ids=[str(session_id)],
                study_pseudonym="P-TIER5-01",
                study_arm="intervention",
                timepoint="T0",
                form_id="form_a",
                now=now,
            )

        ok, errs = receipt_importer.verify_receipt(receipt)
        assert ok is True, errs
        assert errs == []
        assert receipt["payload"]["studyArm"] == "intervention"
        assert receipt["payload"]["timepoint"] == "T0"
        assert receipt["payload"]["formId"] == "form_a"
        serialized = json.dumps(receipt, ensure_ascii=False)
        for secret in ("wang@example.com", "13800138000", "010-12345678", r"C:\Users\alice", "/home/bob"):
            assert secret not in serialized
        assert "[REDACTED_EMAIL]" in serialized
        assert "[REDACTED_PHONE]" in serialized
        assert "[REDACTED_PATH]" in serialized
    finally:
        engine.dispose()


def test_research_receipt_jcs_matches_rfc8785_for_neg_zero_and_integer_floats() -> None:
    payload = {"a": -0.0, "b": 75.0, "c": 1e-5, "d": 1e20, "e": 0.25}
    backend_jcs = research._canonical_jcs(payload)
    importer_jcs = receipt_importer.canonical_jcs(payload)
    assert backend_jcs == '{"a":0,"b":75,"c":0.00001,"d":100000000000000000000,"e":0.25}'
    assert backend_jcs == importer_jcs

    node_bin = shutil.which("node")
    if node_bin:
        js_out = subprocess.check_output(
            [node_bin, "-e", "console.log(JSON.stringify({a:-0,b:75.0,c:1e-5,d:1e20,e:0.25}))"],
            text=True,
            encoding="utf-8",
            timeout=10,
        ).strip()
        assert backend_jcs == js_out


def test_ssrf_and_wav_dos_and_evidence_unicode_boundaries() -> None:
    for non_public in (
        "100.64.0.1",
        "192.0.2.1",
        "198.51.100.1",
        "203.0.113.1",
        "198.18.0.1",
        "64:ff9b::808:808",
        "::ffff:127.0.0.1",
        "fc00::1",
        "169.254.169.254",
        "fe80::1%1",
    ):
        assert _is_public_ip(non_public) is False, non_public

    valid_wav = bytearray(_make_wav_bytes(duration_ms=200))
    data_idx = valid_wav.index(b"data")
    # 伪造 2 GiB data chunk 声明但实际只有 ~6.4 KiB 字节
    valid_wav[data_idx + 4 : data_idx + 8] = (0x7FFFFFF0).to_bytes(4, "little")
    inspected = validate_and_inspect_audio(bytes(valid_wav), declared_mime="audio/wav", duration_ms=200)
    assert inspected.duration_ms == 200

    # Evidence 边界：bool level 拒收、重叠重复 quote 拒收、4 字节 emoji 精确码点区间
    answers = {
        "answer-01": AnswerSegments.build(
            "answer-01",
            "前三字😀后两字；哈哈哈哈哈唯一",
            {"s1": "前三字😀后两字；哈哈哈哈哈唯一"},
        )
    }
    res = verify_judge_criteria(
        [
            {
                "code": "D1.1",
                "status": "observed",
                "level": True,
                "evidence": [{"utteranceId": "answer-01", "segmentId": "s1", "quote": "😀"}],
            },
            {
                "code": "D1.2",
                "status": "observed",
                "level": 4,
                "evidence": [{"utteranceId": "answer-01", "segmentId": "s1", "quote": "哈哈"}],
            },
            {
                "code": "D1.3",
                "status": "observed",
                "level": 4,
                "evidence": [{"utteranceId": "answer-01", "segmentId": "s1", "quote": "😀"}],
            },
        ],
        answers=answers,
        issued_criteria=("D1.1", "D1.2", "D1.3"),
    )
    rej_by_code = {item.code: item.reason for item in res.rejected}
    assert rej_by_code["D1.1"] == JudgeRejectionReason.INVALID_LEVEL
    assert rej_by_code["D1.2"] == JudgeRejectionReason.QUOTE_NOT_UNIQUE
    assert [item.code for item in res.accepted] == ["D1.3"]
    ev = res.accepted[0].evidence[0]
    assert (ev.start_cp, ev.end_cp) == (3, 4)


def test_encode_multipart_strips_crlf_and_quote_injection() -> None:
    content_type, body = _encode_multipart(
        fields={"model\r\nX-Evil: 1": "whisper-1"},
        file_field='file"\r\nX-Evil: 2',
        filename='a.wav"\r\nX-Bad: 3',
        content_type="audio/wav\r\nX-Injected: yes",
        file_bytes=b"RIFFdata",
    )
    assert content_type.startswith("multipart/form-data; boundary=")
    assert b"\r\nX-Evil:" not in body
    assert b"\r\nX-Bad:" not in body
    assert b"\r\nX-Injected:" not in body
    assert b"\r\n\r\nRIFFdata" in body


def test_discarded_failed_turn_after_confirmed_does_not_leak_answers_or_acoustics(
    pack, contracts
) -> None:
    """Gap 1: 已写入 STUDENT_CONFIRMED 且扮演失败后放弃的轮次不得泄露到确认作答、快照、声学指标或报告引用。"""
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 8, 30, tzinfo=UTC)
        clock = FixedClock(now)
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings.from_env(
                {
                    "PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:",
                    "PLATFORM_AUDIO_STAGING_DIR": tmp,
                }
            )
            queue = JobQueue(
                factory,
                clock=clock,
                backoff_base_seconds=0.0,
                backoff_cap_seconds=0.0,
                backoff_jitter_ratio=0.0,
                default_max_attempts=3,
            )
            _, session_id, _ = _setup_principal_and_session(
                factory, pack, contracts, now=now, modality=Modality.VOICE
            )

            # 第 1 轮语音转写并确认，随后 ActorTurnHandler 遭遇可重试超时（Turn=FAILED, Job=PENDING）
            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                assert ts is not None
                turn1 = training.create_voice_turn(session, training=ts, now=now)
                training.attach_turn_audio(
                    session,
                    training=ts,
                    turn=turn1,
                    file_bytes=_make_wav_bytes(),
                    declared_mime="audio/wav",
                    duration_ms=1000,
                    now=now,
                    queue=queue,
                    settings=settings,
                )
                turn1_id = turn1.id
                session.commit()

            asr_worker = Worker(
                settings,
                queue=queue,
                handlers={
                    "training.asr_transcribe": AsrTranscribeHandler(
                        factory,
                        MockAsrProvider(text="这是被放弃的语音作答。"),
                        clock=clock,
                        settings=settings,
                    )
                },
                clock=clock,
            )
            assert asr_worker.run_once() == 1

            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                turn1 = session.get(Turn, turn1_id)
                assert ts is not None and turn1 is not None
                training.confirm_turn(
                    session,
                    training=ts,
                    turn=turn1,
                    text="这是第一轮已确认但随后因扮演失败被放弃的语音作答。",
                    source="corrected_asr",
                    now=now,
                    queue=queue,
                )
                session.commit()

            class _TimeoutActor:
                def generate(self, request):
                    raise ProviderTimeout("actor timeout")

            failing_actor_worker = Worker(
                settings,
                queue=queue,
                handlers={"training.actor_turn": ActorTurnHandler(factory, _TimeoutActor(), clock=clock)},
                clock=clock,
            )
            assert failing_actor_worker.run_once() == 1

            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                turn1 = session.get(Turn, turn1_id)
                assert ts is not None and turn1 is not None
                assert turn1.state == TurnState.FAILED.value
                # 放弃轮次必须同时取消待重试的 training.actor_turn 作业
                training.discard_turn(session, training=ts, turn=turn1, now=now, queue=queue)
                session.commit()

            with factory() as session:
                actor_job = session.execute(
                    select(Job).where(
                        Job.job_type == "training.actor_turn",
                        Job.logical_key == f"turn:{turn1_id}",
                    )
                ).scalar_one()
                assert actor_job.state == JobState.CANCELLED.value
                assert actor_job.last_error_code == "turn_discarded"
                assert confirmed_answers(session, session_id) == []

            # 完成 2 个正常文字轮次并提交评分
            ok_actor_worker = Worker(
                settings,
                queue=queue,
                handlers={"training.actor_turn": ActorTurnHandler(factory, MockActorProvider(), clock=clock)},
                clock=clock,
            )
            for idx in range(max(2, pack.min_completed_turns)):
                with factory() as session:
                    ts = session.get(TrainingSession, session_id)
                    assert ts is not None
                    training.create_text_turn(
                        session,
                        training=ts,
                        text=f"正常作答第{idx + 1}轮：先核对当前里程碑状态，对齐客户预期并给出周五前交付缓冲方案。",
                        now=now,
                        queue=queue,
                    )
                    session.commit()
                assert ok_actor_worker.run_once() == 1

            seen_utterance_ids: list[str] = []

            class _RecordingJudge:
                def review(self, request):
                    seen_utterance_ids[:] = [ans.utterance_id for ans in request.confirmed_answers]
                    first = request.confirmed_answers[0]
                    seg_id = first.segments[0][0]
                    quote = first.text[:10]
                    criteria = [
                        JudgeCriterion(
                            code=code,
                            status="observed",
                            level=4,
                            evidence=[
                                JudgeEvidence(
                                    utterance_id=first.utterance_id,
                                    segment_id=seg_id,
                                    quote=quote,
                                )
                            ],
                            finding="表现稳定",
                            action="保持",
                        )
                        for code in request.issued_criteria
                    ]
                    return JudgeOutput(
                        schema_version="1.0.0",
                        sample_id=f"sample-{uuid.uuid4().hex[:8]}",
                        kind="primary",
                        snapshot_id=request.snapshot_id,
                        scenario_stable_key=request.scenario_stable_key,
                        judge=request.judge
                        or JudgeConfig(provider="mock", model_id="mock-judge-v1", temperature=0.0),
                        issued_criteria=request.issued_criteria,
                        criteria=criteria,
                        rejected=[],
                        usage=Usage(input_tokens=10, output_tokens=10, latency_ms=1),
                        request_key=request.request_key,
                    )

            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                assert ts is not None
                training.submit_session(session, training=ts, now=now, queue=queue)
                session.commit()

            judge_worker = Worker(
                settings,
                queue=queue,
                handlers={
                    "assessment.judge_score": JudgeScoreHandler(factory, _RecordingJudge(), clock=clock),
                    "assessment.report_build": ReportBuildHandler(factory, clock=clock),
                },
                clock=clock,
            )
            for _ in range(10):
                if judge_worker.run_once() == 0:
                    break

            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                snapshot = session.execute(
                    select(AssessmentSnapshot).where(AssessmentSnapshot.session_id == session_id)
                ).scalar_one()
                report = session.execute(
                    select(Report).where(Report.session_id == session_id)
                ).scalar_one()
                assert ts is not None
                assert "answer-01" not in seen_utterance_ids
                assert snapshot.answer_utterance_ids == ["answer-02", "answer-03"]
                assert report.auxiliary_metrics is None
                detail = training.session_detail(session, ts, PrincipalKind.ACCOUNT.value)
                recent_utt_ids = {
                    t["studentAnswer"]["utteranceId"]
                    for t in detail["recentTurns"]
                    if t.get("studentAnswer")
                }
                assert recent_utt_ids == {"answer-02", "answer-03"}
                report_payload = evaluation.report_payload(session, report)
                cited_utt_ids = {
                    ev["utteranceId"]
                    for c in report_payload["criteria"]
                    for ev in c.get("evidence", [])
                }
                assert cited_utt_ids.issubset(recent_utt_ids)
    finally:
        engine.dispose()


def test_turn_detail_allowed_actions_consistent_with_confirm_turn_on_failed_turns(
    pack, contracts
) -> None:
    """Gap 2: 非授权原因失败的 Actor 轮次不得在 allowedActions 中广告 confirm_turn；授权失败与 ASR 失败仍保留 confirm_turn。"""
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 8, 40, tzinfo=UTC)
        clock = FixedClock(now)
        settings = Settings.from_env(
            {
                "PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:",
                "PLATFORM_PROVIDER_MODE": "byok",
            }
        )
        queue = JobQueue(
            factory,
            clock=clock,
            backoff_base_seconds=0.0,
            backoff_cap_seconds=0.0,
            backoff_jitter_ratio=0.0,
            default_max_attempts=1,
        )
        _, session_id, _ = _setup_principal_and_session(
            factory, pack, contracts, now=now, modality=Modality.VOICE
        )

        # 1) 非授权失败的 Actor 轮次（已有 STUDENT_CONFIRMED，BYOK 缺槽位终态失败）
        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            assert ts is not None
            turn1 = training.create_text_turn(
                session, training=ts, text="测试非授权失败的 Actor 轮次。", now=now, queue=queue
            )
            turn1_id = turn1.id
            session.commit()

        worker = Worker(
            settings,
            queue=queue,
            handlers={
                "training.actor_turn": ActorTurnHandler(
                    factory, resolver=ProviderResolver(settings), clock=clock
                )
            },
            clock=clock,
        )
        assert worker.run_once() == 1

        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            turn1 = session.get(Turn, turn1_id)
            assert ts is not None and turn1 is not None
            assert turn1.state == TurnState.FAILED.value
            detail = training.turn_detail(session, training=ts, turn=turn1)
            assert "confirm_turn" not in detail["allowedActions"]
            assert detail["allowedActions"] == ["discard_turn", "view_status"]
            assert detail["failure"]["recoverableActions"] == ["discard_turn", "view_status"]
            with pytest.raises(training.TrainingError) as exc_info:
                training.confirm_turn(
                    session,
                    training=ts,
                    turn=turn1,
                    text="尝试覆盖已确认作答",
                    source="typed_recovery",
                    now=now,
                    queue=queue,
                )
            assert exc_info.value.code == ErrorCode.TURN_NOT_CONFIRMABLE
            training.discard_turn(session, training=ts, turn=turn1, now=now, queue=queue)
            session.commit()

        # 2) 无 STUDENT_CONFIRMED 的 ASR 失败轮次仍应允许 confirm_turn(typed_recovery)
        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            assert ts is not None
            turn2 = training.create_voice_turn(session, training=ts, now=now)
            turn2.state = TurnState.FAILED.value
            turn2.failure_code = TurnFailureCode.ASR_TIMEOUT.value
            turn2.failure_detail = "转写超时"
            session.commit()
            detail2 = training.turn_detail(session, training=ts, turn=turn2)
            assert detail2["allowedActions"] == ["confirm_turn", "discard_turn", "view_status"]
            assert detail2["failure"]["recoverableActions"] == [
                "confirm_turn",
                "discard_turn",
                "view_status",
            ]
    finally:
        engine.dispose()


def test_asr_missing_audio_staging_marks_turn_failed_instead_of_wedging(
    pack, contracts
) -> None:
    """Gap 3: AudioStaging 缺失时 AsrTranscribeHandler 必须将 Turn 转为 FAILED，避免卡死在 ASR_PENDING。"""
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 8, 50, tzinfo=UTC)
        clock = FixedClock(now)
        settings = Settings.from_env({"PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:"})
        queue = JobQueue(factory, clock=clock)
        _, session_id, _ = _setup_principal_and_session(
            factory, pack, contracts, now=now, modality=Modality.VOICE
        )

        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            assert ts is not None
            turn = training.create_voice_turn(session, training=ts, now=now)
            turn_id = turn.id
            queue.enqueue(
                session,
                EnqueueRequest(
                    job_type="training.asr_transcribe",
                    logical_key=f"turn:{turn_id}",
                    payload={"turnId": str(turn_id), "sessionId": str(session_id)},
                    target_kind="training_session",
                    target_id=session_id,
                ),
            )
            session.commit()

        worker = Worker(
            settings,
            queue=queue,
            handlers={
                "training.asr_transcribe": AsrTranscribeHandler(
                    factory, MockAsrProvider(), clock=clock, settings=settings
                )
            },
            clock=clock,
        )
        assert worker.run_once() == 1

        with factory() as session:
            job = session.execute(
                select(Job).where(Job.job_type == "training.asr_transcribe")
            ).scalar_one()
            turn = session.get(Turn, turn_id)
            ts = session.get(TrainingSession, session_id)
            assert job.state == JobState.DEAD.value
            assert job.last_error_code == "audio_missing"
            assert turn is not None and ts is not None
            assert turn.state == TurnState.FAILED.value
            assert turn.failure_code == TurnFailureCode.ASR_UNRECOGNIZED.value
            # 不应卡死，应可正常放弃该轮次
            training.discard_turn(session, training=ts, turn=turn, now=now, queue=queue)
            session.commit()
            assert session.get(Turn, turn_id).state == TurnState.DISCARDED.value
    finally:
        engine.dispose()


def test_redact_pii_text_redacts_nested_posix_and_windows_paths() -> None:
    """Gap 4: 嵌套 POSIX/Windows 用户路径必须完整脱敏并通过 receipt_importer.scan_pii。"""
    nested_samples = [
        "/Users/alice/Users/bob/secret.txt",
        "/home/alice/home/bob/report.log",
        r"C:\Users\alice\C:\Users\bob\secret.txt",
        "/Users/alice/Users/bob/home/charlie/a.txt",
        "/Users/seg" * 50,
        r"C:\Users\seg\\" * 40,
    ]
    for sample in nested_samples:
        redacted = research._redact_pii_text(sample)
        assert "alice" not in redacted
        assert "bob" not in redacted
        assert "charlie" not in redacted
        assert "seg" not in redacted
        assert receipt_importer.scan_pii({"transcript": redacted}) == []


def test_undiscarded_failed_turn_blocked_from_submit_and_excluded_from_answers_and_acoustics(
    pack, contracts
) -> None:
    """R3 Gap 1 (PROBE_A): 未放弃的 FAILED 轮次禁止提交/建新轮，且不得泄露到确认作答、声学指标或评审/研究回执。"""
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
        clock = FixedClock(now)
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings.from_env(
                {
                    "PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:",
                    "PLATFORM_AUDIO_STAGING_DIR": tmp,
                }
            )
            queue = JobQueue(
                factory,
                clock=clock,
                backoff_base_seconds=0.0,
                backoff_cap_seconds=0.0,
                backoff_jitter_ratio=0.0,
                default_max_attempts=1,
            )
            principal_id, session_id, _ = _setup_principal_and_session(
                factory, pack, contracts, now=now, modality=Modality.VOICE
            )

            # 第 1 轮正常完成，使 completedTurns >= min_completed_turns (1)
            ok_actor_worker = Worker(
                settings,
                queue=queue,
                handlers={"training.actor_turn": ActorTurnHandler(factory, MockActorProvider(), clock=clock)},
                clock=clock,
            )
            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                assert ts is not None
                training.create_text_turn(
                    session,
                    training=ts,
                    text="第一轮已完成作答：先说明延期两天的直接影响并给出核心流程替代方案。",
                    now=now,
                    queue=queue,
                )
                session.commit()
            assert ok_actor_worker.run_once() == 1

            # 第 2 轮语音转写并确认，随后 Actor 失败进入 FAILED（不调用 discard_turn）
            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                assert ts is not None
                turn2 = training.create_voice_turn(session, training=ts, now=now)
                training.attach_turn_audio(
                    session,
                    training=ts,
                    turn=turn2,
                    file_bytes=_make_wav_bytes(),
                    declared_mime="audio/wav",
                    duration_ms=1000,
                    now=now,
                    queue=queue,
                    settings=settings,
                )
                turn2_id = turn2.id
                session.commit()

            asr_worker = Worker(
                settings,
                queue=queue,
                handlers={
                    "training.asr_transcribe": AsrTranscribeHandler(
                        factory,
                        MockAsrProvider(text="第二轮未放弃失败作答。"),
                        clock=clock,
                        settings=settings,
                    )
                },
                clock=clock,
            )
            assert asr_worker.run_once() == 1

            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                turn2 = session.get(Turn, turn2_id)
                assert ts is not None and turn2 is not None
                training.confirm_turn(
                    session,
                    training=ts,
                    turn=turn2,
                    text="第二轮已确认但随后扮演失败且未放弃的语音作答。",
                    source="corrected_asr",
                    now=now,
                    queue=queue,
                )
                session.commit()

            class _TimeoutActor:
                def generate(self, request):
                    raise ProviderTimeout("actor timeout")

            failing_actor_worker = Worker(
                settings,
                queue=queue,
                handlers={"training.actor_turn": ActorTurnHandler(factory, _TimeoutActor(), clock=clock)},
                clock=clock,
            )
            assert failing_actor_worker.run_once() == 1

            with factory() as session:
                ts = session.get(TrainingSession, session_id)
                turn2 = session.get(Turn, turn2_id)
                assert ts is not None and turn2 is not None
                assert turn2.state == TurnState.FAILED.value

                detail = training.session_detail(session, ts, PrincipalKind.ACCOUNT.value)
                assert detail["progress"]["completedTurns"] == 1
                assert detail["progress"]["canSubmit"] is False
                assert detail["progress"]["pendingTurn"] == {
                    "turnId": str(turn2_id),
                    "state": TurnState.FAILED.value,
                }
                assert "submit" not in detail["allowedActions"]
                assert "create_turn" not in detail["allowedActions"]
                assert "discard_turn" in detail["allowedActions"]

                with pytest.raises(training.TrainingError) as exc_submit:
                    training.submit_session(session, training=ts, now=now, queue=queue)
                assert exc_submit.value.code == ErrorCode.TURN_PENDING

                assert [ans.utterance_id for ans in confirmed_answers(session, session_id)] == ["answer-01"]
                assert evaluation._aggregate_session_acoustic(session, session_id) is None

                # 放弃未决 FAILED 轮次后恢复可提交，且后续快照/报告/研究回执不含 answer-02 或声学残留
                training.discard_turn(session, training=ts, turn=turn2, now=now, queue=queue)
                session.commit()
                detail_after = training.session_detail(session, ts, PrincipalKind.ACCOUNT.value)
                assert detail_after["progress"]["canSubmit"] is True
                assert detail_after["progress"]["pendingTurn"] is None
                assert "submit" in detail_after["allowedActions"]
                assert "create_turn" in detail_after["allowedActions"]

                training.submit_session(session, training=ts, now=now, queue=queue)
                session.commit()

            seen_utterance_ids: list[str] = []

            class _RecordingJudge:
                def review(self, request):
                    seen_utterance_ids[:] = [ans.utterance_id for ans in request.confirmed_answers]
                    first = request.confirmed_answers[0]
                    seg_id = first.segments[0][0]
                    quote = first.text[:10]
                    criteria = [
                        JudgeCriterion(
                            code=code,
                            status="observed",
                            level=4,
                            evidence=[
                                JudgeEvidence(
                                    utterance_id=first.utterance_id,
                                    segment_id=seg_id,
                                    quote=quote,
                                )
                            ],
                            finding="表现稳定",
                            action="保持",
                        )
                        for code in request.issued_criteria
                    ]
                    return JudgeOutput(
                        schema_version="1.0.0",
                        sample_id=f"sample-{uuid.uuid4().hex[:8]}",
                        kind="primary",
                        snapshot_id=request.snapshot_id,
                        scenario_stable_key=request.scenario_stable_key,
                        judge=request.judge
                        or JudgeConfig(provider="mock", model_id="mock-judge-v1", temperature=0.0),
                        issued_criteria=request.issued_criteria,
                        criteria=criteria,
                        rejected=[],
                        usage=Usage(input_tokens=10, output_tokens=10, latency_ms=1),
                        request_key=request.request_key,
                    )

            judge_worker = Worker(
                settings,
                queue=queue,
                handlers={
                    "assessment.judge_score": JudgeScoreHandler(factory, _RecordingJudge(), clock=clock),
                    "assessment.report_build": ReportBuildHandler(factory, clock=clock),
                },
                clock=clock,
            )
            for _ in range(10):
                if judge_worker.run_once() == 0:
                    break

            with factory() as session:
                snapshot = session.execute(
                    select(AssessmentSnapshot).where(AssessmentSnapshot.session_id == session_id)
                ).scalar_one()
                report = session.execute(
                    select(Report).where(Report.session_id == session_id)
                ).scalar_one()
                assert seen_utterance_ids == ["answer-01"]
                assert snapshot.answer_utterance_ids == ["answer-01"]
                assert report.auxiliary_metrics is None
                receipt = research.build_research_receipt(
                    session, principal_id=principal_id, session_ids=[str(session_id)], now=now
                )
                sess_entry = receipt["payload"]["sessions"][0]
                assert len(sess_entry["transcriptTurns"]) == 1
                assert "auxiliaryAcoustic" not in sess_entry
    finally:
        engine.dispose()


def test_retryable_actor_timeout_blocks_concurrent_turns_and_retries_with_own_answer(
    pack, contracts
) -> None:
    """R3 Gap 1 (PROBE_B): 可重试 Actor 超时将轮次标为 FAILED 且作业仍为 PENDING 时，禁止并发新建轮次或提交，并在重试时保留本轮作答。"""
    engine = make_sqlite_engine()
    try:
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
        now = datetime(2026, 12, 1, 9, 10, tzinfo=UTC)
        clock = FixedClock(now)
        settings = Settings.from_env({"PLATFORM_DATABASE_URL": "sqlite+pysqlite:///:memory:"})
        queue = JobQueue(
            factory,
            clock=clock,
            backoff_base_seconds=0.0,
            backoff_cap_seconds=0.0,
            backoff_jitter_ratio=0.0,
            default_max_attempts=3,
        )
        _, session_id, _ = _setup_principal_and_session(
            factory, pack, contracts, now=now, modality=Modality.VOICE
        )
        answer1_text = "第一轮超时重试作答：先核对阻塞范围，周五前交付核心流程并同步排期。"
        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            assert ts is not None
            turn1 = training.create_text_turn(
                session, training=ts, text=answer1_text, now=now, queue=queue
            )
            turn1_id = turn1.id
            session.commit()

        class _TimeoutActor:
            def generate(self, request):
                raise ProviderTimeout("transient timeout")

        timeout_worker = Worker(
            settings,
            queue=queue,
            handlers={"training.actor_turn": ActorTurnHandler(factory, _TimeoutActor(), clock=clock)},
            clock=clock,
        )
        assert timeout_worker.run_once() == 1

        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            turn1 = session.get(Turn, turn1_id)
            job1 = session.execute(
                select(Job).where(Job.job_type == "training.actor_turn", Job.logical_key == f"turn:{turn1_id}")
            ).scalar_one()
            assert ts is not None and turn1 is not None
            assert turn1.state == TurnState.FAILED.value
            assert job1.state == JobState.PENDING.value

            # 禁止在未决/重试 FAILED 轮次存在时并发开新轮或提交
            with pytest.raises(training.TrainingError) as exc_text:
                training.create_text_turn(
                    session, training=ts, text="并发第2轮", now=now, queue=queue
                )
            assert exc_text.value.code == ErrorCode.TURN_PENDING

            with pytest.raises(training.TrainingError) as exc_voice:
                training.create_voice_turn(session, training=ts, now=now)
            assert exc_voice.value.code == ErrorCode.TURN_PENDING

            with pytest.raises(training.TrainingError) as exc_submit:
                training.submit_session(session, training=ts, now=now, queue=queue)
            assert exc_submit.value.code == ErrorCode.TURN_PENDING

        seen_answers_on_retry: list[tuple[str, ...]] = []
        mock_actor = MockActorProvider()

        class _RecordingActor:
            def generate(self, request):
                seen_answers_on_retry.append(request.confirmed_answers)
                return mock_actor.generate(request)

        retry_worker = Worker(
            settings,
            queue=queue,
            handlers={"training.actor_turn": ActorTurnHandler(factory, _RecordingActor(), clock=clock)},
            clock=clock,
        )
        assert retry_worker.run_once() == 1
        assert seen_answers_on_retry == [(answer1_text,)]

        with factory() as session:
            ts = session.get(TrainingSession, session_id)
            turn1 = session.get(Turn, turn1_id)
            job1 = session.execute(
                select(Job).where(Job.job_type == "training.actor_turn", Job.logical_key == f"turn:{turn1_id}")
            ).scalar_one()
            assert ts is not None and turn1 is not None
            assert turn1.state == TurnState.COMPLETE.value
            assert job1.state == JobState.SUCCEEDED.value

            # 第 1 轮重试完成后可以正常开启第 2 轮
            turn2 = training.create_text_turn(
                session,
                training=ts,
                text="第二轮正常推进：明确周四16点同步风险清单。",
                now=now,
                queue=queue,
            )
            assert turn2.ordinal == 2
    finally:
        engine.dispose()
