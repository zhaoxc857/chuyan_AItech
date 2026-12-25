"""Worker 处理器集成测试（真实 PostgreSQL）。

验收：mock 适配器可分别跑通一次扮演调用与一次评审调用；降级路径可复现。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from career_sim.clock import FixedClock, utcnow
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    AudioStaging,
    AudioStagingStatus,
    Job,
    Modality,
    Principal,
    PrincipalKind,
    Release,
    Report,
    SampleStatus,
    SessionState,
    TrainingSession,
    Turn,
    TurnQuestionKind,
    TurnState,
    Utterance,
    UtteranceKind,
    UtteranceSource,
    UtteranceSpeaker,
)
from career_sim.enums import TurnFailureCode
from career_sim.jobs.lease import LeaseLostError
from career_sim.jobs.queue import EnqueueRequest, JobQueue
from career_sim.jobs.worker import JobContext
from career_sim.providers.base import ProviderTimeout
from career_sim.providers.mock import MockActorProvider, MockAsrProvider, MockJudgeProvider
from career_sim.worker.handlers import (
    ActorTurnHandler,
    AsrTranscribeHandler,
    JudgeScoreHandler,
    PurgeAudioHandler,
)

pytestmark = pytest.mark.postgres

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

ANSWER_TEXT = (
    "王经理，耽误您几分钟。这次试用交付预计晚两天，影响主要是您原定周四的验收安排。"
    "如果您周五前需要可用环境，我们可以先把核心流程联调完，完整试用顺延到下周。"
)


@pytest.fixture()
def seeded(pg_session, pack, contracts):
    result = seed_release_pack(pg_session, pack, contracts)
    pg_session.commit()
    return result


@pytest.fixture()
def env(pg_session, seeded):
    principal = Principal(kind=PrincipalKind.ACCOUNT)
    pg_session.add(principal)
    pg_session.flush()
    training = TrainingSession(
        principal_id=principal.id,
        release_id=seeded.release_id,
        state=SessionState.OPEN.value,
        revision=1,
        modality=Modality.TEXT,
        phase_code="impact_ack",
        expires_at=NOW + timedelta(hours=1),
    )
    pg_session.add(training)
    pg_session.flush()
    turn = Turn(
        session_id=training.id,
        ordinal=1,
        state=TurnState.ROLE_PENDING.value,
        modality=Modality.TEXT,
        phase_code="impact_ack",
        question_kind=TurnQuestionKind.OPENING,
        question_text=pack_opening_text(seeded, pg_session),
    )
    pg_session.add(turn)
    pg_session.flush()
    answer = Utterance(
        session_id=training.id,
        turn_id=turn.id,
        speaker=UtteranceSpeaker.STUDENT,
        utterance_key="answer-01",
        ordinal=1,
        kind=UtteranceKind.STUDENT_CONFIRMED,
        source=UtteranceSource.TYPED,
        text=ANSWER_TEXT,
        text_digest="digest-01",
        segments=[
            {"segmentId": "s1", "text": "王经理，耽误您几分钟。", "startCp": 0, "endCp": 11},
            {
                "segmentId": "s2",
                "text": "这次试用交付预计晚两天，影响主要是您原定周四的验收安排。",
                "startCp": 11,
                "endCp": 11 + 25,
            },
            {
                "segmentId": "s3",
                "text": "如果您周五前需要可用环境，我们可以先把核心流程联调完，完整试用顺延到下周。",
                "startCp": 36,
                "endCp": 36 + 37,
            },
        ],
    )
    pg_session.add(answer)
    pg_session.commit()
    return SimpleNamespace(
        session_id=training.id,
        turn_id=turn.id,
        answer_id=answer.id,
        principal_id=principal.id,
        release_id=seeded.release_id,
    )


def pack_opening_text(seeded, session) -> str:
    from career_sim.usecases.release_content import release_pack_from_db

    pack = release_pack_from_db(session, seeded.release_id)
    return str(pack.opening.get("roleText", "开场"))


@pytest.fixture()
def queue(pg_session_factory, pg_clean) -> JobQueue:
    return JobQueue(pg_session_factory, clock=FixedClock(NOW))


def _enqueue(queue, job_type, logical_key, payload, *, target_kind=None, target_id=None):
    with queue._session_factory() as session:
        queue.enqueue(
            session,
            EnqueueRequest(
                job_type,
                logical_key,
                payload=payload,
                target_kind=target_kind,
                target_id=target_id,
            ),
        )
        session.commit()
    leased = queue.claim([job_type], "worker-test", lease_seconds=60)
    assert len(leased) == 1
    return JobContext(job=leased[0].job, lease_token=leased[0].lease_token, queue=queue)


def _prepare_asr_dispatch(pg_session_factory, env, consent_state: str) -> None:
    from career_sim.usecases.identity import update_consent

    with pg_session_factory() as session:
        principal = session.get(Principal, env.principal_id)
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        release = session.get(Release, env.release_id)
        assert principal is not None
        assert training is not None
        assert turn is not None
        assert release is not None

        training.modality = Modality.VOICE
        turn.modality = Modality.VOICE
        turn.state = TurnState.ASR_PENDING.value
        provider_profile = dict(release.provider_profile or {})
        asr_config = dict(provider_profile.get("asr", {}))
        asr_config["provider"] = "synthetic-test"
        provider_profile["asr"] = asr_config
        release.provider_profile = provider_profile
        session.add(
            AudioStaging(
                session_id=training.id,
                turn_id=turn.id,
                storage_key=f"audio/{uuid.uuid4().hex}",
                detected_mime="audio/webm",
                detected_format="webm",
                size_bytes=1024,
                duration_ms=2000,
                checksum_sha256="a" * 64,
                status=AudioStagingStatus.REGISTERED,
                ttl_expires_at=NOW + timedelta(hours=1),
            )
        )

        update_consent(
            session,
            principal,
            purpose="training_notice",
            granted=True,
            notice_version="1.0.0",
            now=NOW,
        )
        if consent_state in {"granted", "revoked"}:
            update_consent(
                session,
                principal,
                purpose="voice_asr_egress",
                granted=True,
                notice_version="1.0.0",
                now=NOW,
            )
        if consent_state == "revoked":
            update_consent(
                session,
                principal,
                purpose="voice_asr_egress",
                granted=False,
                notice_version="1.0.0",
                now=NOW,
            )
        session.commit()


def _invalidate_during_provider_call(factory, env, ctx, invalidation):
    if invalidation == "delete_session":
        from career_sim.usecases.training import delete_session

        with factory() as session:
            training = session.get(TrainingSession, env.session_id, with_for_update=True)
            delete_session(session, training=training, now=NOW)
            session.commit()
        return
    if invalidation == "delete_account":
        from career_sim.usecases.identity import request_account_deletion

        with factory() as session:
            principal = session.get(Principal, env.principal_id, with_for_update=True)
            request_account_deletion(session, principal, now=NOW)
            session.commit()
        return
    with factory() as session:
        job = session.get(Job, ctx.job_id, with_for_update=True)
        if invalidation == "expire_lease":
            job.lease_until = NOW - timedelta(seconds=1)
        elif invalidation == "advance_generation":
            job.generation += 1
        else:
            raise AssertionError(f"unknown provider-call invalidation: {invalidation}")
        session.commit()


class _CallbackActor(MockActorProvider):
    def __init__(self, callback, *, fault=None):
        super().__init__(faults=[fault] if fault else None)
        self._callback = callback

    def generate(self, request):
        self._callback()
        return super().generate(request)


class _CallbackJudge(MockJudgeProvider):
    def __init__(self, callback, *, fault=None):
        super().__init__(faults=[fault] if fault else None)
        self._callback = callback

    def review(self, request):
        self._callback()
        return super().review(request)


# ---------------------------------------------------------------------------
# 扮演
# ---------------------------------------------------------------------------


def test_actor_turn_single_call(pg_session_factory, env, queue, pack):
    actor = MockActorProvider()
    handler = ActorTurnHandler(pg_session_factory, actor)
    ctx = _enqueue(queue, "training.actor_turn", f"turn:{env.turn_id}", {"turnId": str(env.turn_id)})

    result = handler(ctx)

    assert result.ok, result.error_detail
    assert result.result["roleMode"] == "model"
    assert result.result["degraded"] is False
    assert len(actor.calls) == 1

    with pg_session_factory() as session:
        turn = session.get(Turn, env.turn_id)
        assert turn.state == TurnState.COMPLETE.value
        assert turn.role_mode == "model"
        assert turn.failure_code is None
        role = session.execute(
            select(Utterance).where(
                Utterance.turn_id == env.turn_id,
                Utterance.kind == UtteranceKind.ROLE_REPLY.value,
            )
        ).scalar_one()
        assert role.utterance_key == "role-01"
        assert role.text == actor.replies[0].reply
        assert role.source == "role_model"
        assert role.segments


def test_actor_turn_degrades_to_script_fallback_on_leak(pg_session_factory, env, queue, pack):
    from career_sim.usecases.release_content import (
        hidden_reference_texts,
        release_pack_from_db,
    )

    with pg_session_factory() as session:
        hidden = hidden_reference_texts(release_pack_from_db(session, env.release_id))
    assert hidden, "C01 必须有隐藏判据"

    actor = MockActorProvider(faults=["leak"], hidden_text=hidden[0])
    handler = ActorTurnHandler(pg_session_factory, actor)
    ctx = _enqueue(queue, "training.actor_turn", f"turn:{env.turn_id}", {"turnId": str(env.turn_id)})

    result = handler(ctx)

    assert result.ok
    assert result.result["roleMode"] == "script_fallback"
    assert result.result["degraded"] is True
    assert result.result["reason"].startswith("PROVIDER_SUSPECTED_LEAK")

    with pg_session_factory() as session:
        turn = session.get(Turn, env.turn_id)
        assert turn.state == TurnState.COMPLETE.value
        assert turn.role_mode == "script_fallback"
        role = session.execute(
            select(Utterance).where(
                Utterance.turn_id == env.turn_id,
                Utterance.kind == UtteranceKind.ROLE_REPLY.value,
            )
        ).scalar_one()
        assert role.source == "role_script_fallback"
        # 兜底话术来自当前阶段的 fallbackProbes，不是模型输出
        fallback = pack.fallback_probe("impact_ack")
        assert role.text == fallback["text"]


def test_actor_turn_marks_failed_on_provider_timeout(pg_session_factory, env, queue):
    actor = MockActorProvider(faults=["timeout"])
    handler = ActorTurnHandler(pg_session_factory, actor)
    # 只入队不认领：让 Worker 自己走「认领 → 执行 → 失败 → 退避重排」全流程。
    # handler 只返回 JobResult，真正把作业置回 pending 的是 Worker；
    # 若这里先 _enqueue（已认领），Worker 就什么都领不到。
    with queue._session_factory() as session:
        queue.enqueue(
            session,
            EnqueueRequest(
                "training.actor_turn",
                f"turn:{env.turn_id}",
                {"turnId": str(env.turn_id), "sessionId": str(env.session_id)},
            ),
        )
        session.commit()

    from career_sim.jobs.worker import Worker

    worker = Worker(_settings(), queue=queue, handlers={"training.actor_turn": handler})
    assert worker.run_once() == 1
    assert worker.failed == 1

    with pg_session_factory() as session:
        turn = session.get(Turn, env.turn_id)
        assert turn.state == TurnState.FAILED.value
        assert turn.failure_code == "PROVIDER_TIMEOUT"

    # 退避后可被再次认领（attempts 递增）。
    # queue fixture 用真实时钟，run_after = 真实 now + 退避，所以「之后的时钟」
    # 要相对真实 now 取；用固定的 NOW（已过去）会导致认领不到。
    later_queue = JobQueue(
        pg_session_factory, clock=FixedClock(utcnow() + timedelta(hours=1))
    )
    again = later_queue.claim(["training.actor_turn"], "worker-test", lease_seconds=60)
    assert len(again) == 1
    assert again[0].job.attempts == 2


def _settings():
    from career_sim.config import Settings

    return Settings.from_env({})


# ---------------------------------------------------------------------------
# 评审
# ---------------------------------------------------------------------------


def _make_snapshot(pg_session_factory, env, release_id):
    with pg_session_factory() as session:
        training = session.get(TrainingSession, env.session_id)
        training.state = SessionState.SUBMITTED
        principal_id = training.principal_id
        release = session.execute(
            select(Release).where(Release.id == release_id)
        ).scalar_one()
        session.add(
            AssessmentSnapshot(
                session_id=env.session_id,
                principal_id=principal_id,
                release_id=release_id,
                rubric_version_id=release.rubric_version_id,
                prompt_version_id=release.prompt_version_id,
                scorer_policy_version="1.0.0",
                provider_profile=dict(release.provider_profile),
                answer_utterance_ids=["answer-01"],
                content_digest="sha256:" + "3" * 64,
                release_content_digest=release.digest,
            )
        )
        session.commit()
        snapshot = session.execute(select(AssessmentSnapshot)).scalars().first()
        return snapshot.id


def test_judge_score_single_call(pg_session_factory, env, queue, pack):
    snapshot_id = _make_snapshot(pg_session_factory, env, env.release_id)
    judge = MockJudgeProvider()
    handler = JudgeScoreHandler(pg_session_factory, judge)
    ctx = _enqueue(
        queue,
        "assessment.judge_score",
        f"snapshot:{snapshot_id}",
        {"snapshotId": str(snapshot_id), "slot": "primary"},
    )

    result = handler(ctx)

    assert result.ok, result.error_detail
    assert result.result["accepted"] == len(pack.bound_criteria)
    assert result.result["rejected"] == 0
    assert len(judge.calls) == 1

    with pg_session_factory() as session:
        sample = session.execute(select(AssessmentSample)).scalars().one()
        assert sample.status == SampleStatus.SUCCEEDED.value
        assert sample.accepted_count == len(pack.bound_criteria)
        assert sample.rejected_count == 0
        assert sample.judge_model_id == pack.judge_config["modelId"]
        assert sample.usage["outputTokens"] > 0
        parsed = sample.parsed
        assert len(parsed["accepted"]) == len(pack.bound_criteria)
        for item in parsed["accepted"]:
            for evidence in item["evidence"]:
                assert evidence["endCp"] > evidence["startCp"]
                assert evidence["utteranceId"] == "answer-01"


def test_judge_score_records_provider_failure(pg_session_factory, env, queue):
    snapshot_id = _make_snapshot(pg_session_factory, env, env.release_id)
    judge = MockJudgeProvider(faults=["timeout"])
    handler = JudgeScoreHandler(pg_session_factory, judge)
    ctx = _enqueue(
        queue,
        "assessment.judge_score",
        f"snapshot:{snapshot_id}",
        {"snapshotId": str(snapshot_id), "slot": "primary"},
    )

    result = handler(ctx)

    assert not result.ok
    assert result.error_code == "timeout"
    with pg_session_factory() as session:
        sample = session.execute(select(AssessmentSample)).scalars().one()
        assert sample.status == SampleStatus.FAILED.value
        assert sample.error_code == "timeout"


@pytest.mark.parametrize(
    "fault",
    ["unknown_criterion", "invalid_level", "missing_evidence", "role_utterance_quoted"],
)
def test_judge_score_provider_rejection_lands_in_sample(
    pg_session_factory, env, queue, fault
):
    """供应商自报的拒收必须落进 assessment_samples（只用于质量监测，不进报告）。

    一次 ``review()`` 只消费一个故障（``FaultInjector.next_fault`` 的语义），
    所以每个理由单独一条用例。
    """
    snapshot_id = _make_snapshot(pg_session_factory, env, env.release_id)
    judge = MockJudgeProvider(faults=[fault])
    handler = JudgeScoreHandler(pg_session_factory, judge)
    ctx = _enqueue(
        queue,
        "assessment.judge_score",
        f"snapshot:{snapshot_id}",
        {"snapshotId": str(snapshot_id), "slot": "primary"},
    )

    result = handler(ctx)
    assert result.ok, result.error_detail
    assert result.result["rejected"] == 1
    with pg_session_factory() as session:
        sample = session.execute(select(AssessmentSample)).scalars().one()
        assert sample.rejected_count == 1
        assert sample.accepted_count == len(pack_bound_criteria(pg_session_factory, env))
        assert {item["rejection"]["reason"] for item in sample.parsed["rejected"]} == {fault}
        # 拒收不得进入 accepted
        assert all(
            item["code"] != "" for item in sample.parsed["accepted"]
        )


def pack_bound_criteria(pg_session_factory, env) -> tuple[str, ...]:
    from career_sim.usecases.release_content import release_pack_from_db

    with pg_session_factory() as session:
        pack = release_pack_from_db(session, env.release_id)
    return pack.bound_criteria


@pytest.mark.parametrize("consent_state", ["missing", "revoked"])
def test_asr_dispatch_consent_blocks_missing_or_revoked_egress(
    pg_session_factory, env, queue, consent_state
):
    _prepare_asr_dispatch(pg_session_factory, env, consent_state)
    asr = MockAsrProvider(text="这是一条合成语音转写草稿。")
    handler = AsrTranscribeHandler(pg_session_factory, asr)
    ctx = _enqueue(
        queue,
        AsrTranscribeHandler.job_type,
        f"turn:{env.turn_id}",
        {"turnId": str(env.turn_id)},
        target_kind="training_session",
        target_id=env.session_id,
    )

    with pytest.raises(LeaseLostError):
        handler(ctx)

    assert asr.calls == []
    with pg_session_factory() as session:
        turn = session.get(Turn, env.turn_id)
        audio = session.execute(
            select(AudioStaging).where(AudioStaging.turn_id == env.turn_id)
        ).scalar_one()
        drafts = session.execute(
            select(Utterance).where(
                Utterance.turn_id == env.turn_id,
                Utterance.kind == UtteranceKind.ASR_DRAFT.value,
            )
        ).scalars().all()
        assert turn is not None
        assert turn.state == TurnState.ASR_PENDING.value
        assert audio.status == AudioStagingStatus.REGISTERED.value
        assert drafts == []


def test_asr_dispatch_consent_allows_granted_egress(pg_session_factory, env, queue):
    _prepare_asr_dispatch(pg_session_factory, env, "granted")
    asr = MockAsrProvider(
        model_id="synthetic-asr-v1",
        text="这是一条合成语音转写草稿。",
    )
    handler = AsrTranscribeHandler(pg_session_factory, asr)
    ctx = _enqueue(
        queue,
        AsrTranscribeHandler.job_type,
        f"turn:{env.turn_id}",
        {"turnId": str(env.turn_id)},
        target_kind="training_session",
        target_id=env.session_id,
    )

    result = handler(ctx)

    assert result.ok
    assert len(asr.calls) == 1
    with pg_session_factory() as session:
        turn = session.get(Turn, env.turn_id)
        audio = session.execute(
            select(AudioStaging).where(AudioStaging.turn_id == env.turn_id)
        ).scalar_one()
        draft = session.execute(
            select(Utterance).where(
                Utterance.turn_id == env.turn_id,
                Utterance.kind == UtteranceKind.ASR_DRAFT.value,
            )
        ).scalar_one()
        assert turn is not None
        assert turn.state == TurnState.TRANSCRIPT_REVIEW.value
        assert audio.status == AudioStagingStatus.PROCESSED.value
        assert draft.text == "这是一条合成语音转写草稿。"


def test_asr_turn_marks_failed_with_asr_timeout(pg_session_factory, env, queue):
    _prepare_asr_dispatch(pg_session_factory, env, "granted")
    asr = MockAsrProvider(faults=["asr_timeout"])
    handler = AsrTranscribeHandler(pg_session_factory, asr)
    ctx = _enqueue(
        queue,
        AsrTranscribeHandler.job_type,
        f"turn:{env.turn_id}",
        {"turnId": str(env.turn_id)},
        target_kind="training_session",
        target_id=env.session_id,
    )

    result = handler(ctx)

    assert not result.ok
    assert result.retryable is True
    with pg_session_factory() as session:
        turn = session.get(Turn, env.turn_id)
        assert turn is not None
        assert turn.state == TurnState.FAILED.value
        assert turn.failure_code == TurnFailureCode.ASR_TIMEOUT.value

        # 即便上游异常携带默认 PROVIDER_TIMEOUT，_mark_failed 也必须归一化为 ASR_TIMEOUT
        turn.state = TurnState.ASR_PENDING.value
        turn.failure_code = None
        session.commit()

    assert handler._mark_failed(
        ctx,
        env.turn_id,
        None,
        ProviderTimeout("generic timeout", detail="timeout"),
    )
    with pg_session_factory() as session:
        turn = session.get(Turn, env.turn_id)
        assert turn is not None
        assert turn.state == TurnState.FAILED.value
        assert turn.failure_code == TurnFailureCode.ASR_TIMEOUT.value


def test_asr_turn_final_timeout_attempt_enqueues_purge_audio(pg_session_factory, env, queue):
    from career_sim.domain.models import AudioStaging, Job

    _prepare_asr_dispatch(pg_session_factory, env, "granted")
    now = utcnow()
    asr = MockAsrProvider(faults=["asr_timeout"])
    handler = AsrTranscribeHandler(pg_session_factory, asr, clock=FixedClock(now))
    with pg_session_factory() as session:
        queue.enqueue(
            session,
            EnqueueRequest(
                AsrTranscribeHandler.job_type,
                f"turn:{env.turn_id}",
                payload={"turnId": str(env.turn_id)},
                target_kind="training_session",
                target_id=env.session_id,
                max_attempts=1,
            ),
        )
        session.commit()
    leased = queue.claim([AsrTranscribeHandler.job_type], "worker-test", lease_seconds=60)
    assert len(leased) == 1
    final_ctx = JobContext(job=leased[0].job, lease_token=leased[0].lease_token, queue=queue)

    result = handler(final_ctx)

    assert not result.ok
    assert result.retryable is True
    with pg_session_factory() as session:
        audio = session.execute(
            select(AudioStaging).where(AudioStaging.turn_id == env.turn_id)
        ).scalar_one()
        purge_job = session.execute(
            select(Job).where(
                Job.job_type == "maintenance.purge_audio",
                Job.logical_key == f"turn:{env.turn_id}",
            )
        ).scalar_one_or_none()
        assert purge_job is not None
        expires_at = audio.ttl_expires_at
        # PostgreSQL returns a timezone-aware instant, SQLite a naive UTC value.
        assert (expires_at.astimezone(UTC) if expires_at.tzinfo else expires_at.replace(tzinfo=UTC)) <= now


# ---------------------------------------------------------------------------
# 音频清除
# ---------------------------------------------------------------------------


def test_purge_audio_marks_expired_rows(pg_session_factory, env, queue):
    from career_sim.domain.models import AudioStaging, AudioStagingStatus

    with pg_session_factory() as session:
        session.add(
            AudioStaging(
                session_id=env.session_id,
                turn_id=env.turn_id,
                storage_key="audio/" + uuid.uuid4().hex,
                detected_mime="audio/webm",
                detected_format="webm",
                size_bytes=1024,
                duration_ms=30000,
                checksum_sha256="0" * 64,
                status=AudioStagingStatus.PROCESSED.value,
                ttl_expires_at=NOW - timedelta(minutes=1),
            )
        )
        session.commit()

    handler = PurgeAudioHandler(pg_session_factory, clock=FixedClock(NOW))
    ctx = _enqueue(queue, "maintenance.purge_audio", "sweep", {})
    result = handler(ctx)
    assert result.ok
    assert result.result["purged"] == 1

    with pg_session_factory() as session:
        row = session.execute(select(AudioStaging)).scalars().one()
        assert row.status == AudioStagingStatus.PURGED.value
        assert row.purged_at is not None


@pytest.mark.parametrize(
    "invalidation",
    ["delete_session", "delete_account", "expire_lease", "advance_generation"],
)
def test_actor_provider_response_cannot_write_after_inflight_invalidation(
    pg_session_factory, env, queue, invalidation
):
    ctx = _enqueue(
        queue,
        "training.actor_turn",
        f"turn:{env.turn_id}",
        {"turnId": str(env.turn_id)},
        target_kind="training_session",
        target_id=env.session_id,
    )
    actor = _CallbackActor(
        lambda: _invalidate_during_provider_call(pg_session_factory, env, ctx, invalidation)
    )
    handler = ActorTurnHandler(pg_session_factory, actor)

    with pytest.raises(LeaseLostError):
        handler(ctx)

    assert len(actor.calls) == 1
    with pg_session_factory() as session:
        turn = session.get(Turn, env.turn_id)
        assert turn.state == TurnState.ROLE_PENDING.value
        assert session.execute(
            select(Utterance.id).where(
                Utterance.turn_id == env.turn_id,
                Utterance.kind == UtteranceKind.ROLE_REPLY.value,
            )
        ).scalar_one_or_none() is None
        training = session.get(TrainingSession, env.session_id)
        if invalidation == "delete_session":
            assert training.state == SessionState.DELETING.value
        elif invalidation == "delete_account":
            assert session.get(Principal, env.principal_id).disabled_at is not None
        else:
            assert training.state == SessionState.OPEN.value
        job = session.get(Job, ctx.job_id)
        if invalidation in {"delete_session", "delete_account"}:
            assert job.state == "cancelled"
        else:
            assert job.state == "leased"
        if invalidation == "advance_generation":
            assert job.generation == ctx.job.generation + 1


@pytest.mark.parametrize("fault", ["timeout", "invalid_output"])
def test_actor_provider_failure_cannot_write_after_inflight_session_delete(
    pg_session_factory, env, queue, fault
):
    ctx = _enqueue(
        queue,
        "training.actor_turn",
        f"turn:{env.turn_id}",
        {"turnId": str(env.turn_id)},
        target_kind="training_session",
        target_id=env.session_id,
    )
    actor = _CallbackActor(
        lambda: _invalidate_during_provider_call(
            pg_session_factory, env, ctx, "delete_session"
        ),
        fault=fault,
    )
    handler = ActorTurnHandler(pg_session_factory, actor)

    with pytest.raises(LeaseLostError):
        handler(ctx)

    with pg_session_factory() as session:
        assert session.get(Turn, env.turn_id).state == TurnState.ROLE_PENDING.value
        assert session.execute(
            select(Utterance.id).where(
                Utterance.turn_id == env.turn_id,
                Utterance.kind == UtteranceKind.ROLE_REPLY.value,
            )
        ).scalar_one_or_none() is None


@pytest.mark.parametrize(
    "invalidation",
    ["delete_session", "delete_account", "expire_lease", "advance_generation"],
)
def test_judge_provider_response_cannot_write_after_inflight_invalidation(
    pg_session_factory, env, queue, invalidation
):
    snapshot_id = _make_snapshot(pg_session_factory, env, env.release_id)
    ctx = _enqueue(
        queue,
        "assessment.judge_score",
        f"snapshot:{snapshot_id}",
        {"snapshotId": str(snapshot_id), "slot": "primary"},
        target_kind="training_session",
        target_id=env.session_id,
    )
    judge = _CallbackJudge(
        lambda: _invalidate_during_provider_call(pg_session_factory, env, ctx, invalidation)
    )
    handler = JudgeScoreHandler(pg_session_factory, judge)

    with pytest.raises(LeaseLostError):
        handler(ctx)

    assert len(judge.calls) == 1
    with pg_session_factory() as session:
        assert session.scalars(
            select(AssessmentSample).where(AssessmentSample.snapshot_id == snapshot_id)
        ).all() == []
        assert session.scalars(
            select(Report).where(Report.session_id == env.session_id)
        ).all() == []
        training = session.get(TrainingSession, env.session_id)
        if invalidation == "delete_session":
            assert training.state == SessionState.DELETING.value
        else:
            assert training.state == SessionState.SUBMITTED.value
        job = session.get(Job, ctx.job_id)
        if invalidation in {"delete_session", "delete_account"}:
            assert job.state == "cancelled"
        else:
            assert job.state == "leased"
        if invalidation == "advance_generation":
            assert job.generation == ctx.job.generation + 1


@pytest.mark.parametrize("fault", ["timeout"])
def test_judge_provider_failure_cannot_record_sample_after_inflight_delete(
    pg_session_factory, env, queue, fault
):
    snapshot_id = _make_snapshot(pg_session_factory, env, env.release_id)
    ctx = _enqueue(
        queue,
        "assessment.judge_score",
        f"snapshot:{snapshot_id}",
        {"snapshotId": str(snapshot_id), "slot": "primary"},
        target_kind="training_session",
        target_id=env.session_id,
    )
    judge = _CallbackJudge(
        lambda: _invalidate_during_provider_call(
            pg_session_factory, env, ctx, "delete_session"
        ),
        fault=fault,
    )
    handler = JudgeScoreHandler(pg_session_factory, judge)

    with pytest.raises(LeaseLostError):
        handler(ctx)

    with pg_session_factory() as session:
        assert session.scalars(
            select(AssessmentSample).where(AssessmentSample.snapshot_id == snapshot_id)
        ).all() == []
        assert session.scalars(
            select(Report).where(Report.session_id == env.session_id)
        ).all() == []


@pytest.mark.parametrize("already_failed", [False, True])
def test_terminal_scoring_failure_cancels_sibling_jobs_and_revokes_leases(
    pg_session_factory, env, queue, already_failed
):
    snapshot_id = _make_snapshot(pg_session_factory, env, env.release_id)
    specs = [
        ("assessment.judge_score", "primary", {"snapshotId": str(snapshot_id), "slot": "primary"}),
        ("assessment.judge_score", "resample", {"snapshotId": str(snapshot_id), "slot": "resample"}),
        ("assessment.report_build", "report", {"snapshotId": str(snapshot_id)}),
    ]
    logical_keys = {}
    with pg_session_factory() as session:
        for job_type, suffix, payload in specs:
            logical_key = f"snapshot:{snapshot_id}:{suffix}"
            logical_keys[suffix] = logical_key
            queue.enqueue(
                session,
                EnqueueRequest(
                    job_type,
                    logical_key,
                    payload=payload,
                    target_kind="training_session",
                    target_id=env.session_id,
                ),
            )
        session.commit()
    leased = queue.claim(
        ["assessment.judge_score", "assessment.report_build"],
        "scoring-terminal-test",
        batch=3,
        lease_seconds=60,
    )
    assert len(leased) == 3
    contexts = {item.job.logical_key: item for item in leased}
    failed = contexts[logical_keys["primary"]]

    if already_failed:
        with pg_session_factory() as session:
            training = session.get(TrainingSession, env.session_id)
            training.state = SessionState.SCORE_FAILED
            training.revision += 1
            training.updated_at = NOW
            session.commit()

    queue.fail(
        failed.job.id,
        failed.lease_token,
        error_code="terminal_scoring_failure",
        retryable=False,
        generation=failed.job.generation,
    )

    with pg_session_factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.SCORE_FAILED.value
        assert training.revision == 2
        for suffix, logical_key in logical_keys.items():
            ctx = contexts[logical_key]
            job = session.get(Job, ctx.job.id)
            if suffix == "primary":
                assert job.state == "dead"
            else:
                assert job.state == "cancelled"
                assert job.lease_token is None
                assert job.lease_until is None
