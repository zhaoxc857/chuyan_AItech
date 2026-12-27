"""外发授权批次与晚到响应围栏：SQLite、合成作答、纯离线供应商替身。"""

from __future__ import annotations

import hashlib
import json
import uuid
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from career_sim.api.app import create_app
from career_sim.api.deps import current_principal
from career_sim.clock import Clock, FixedClock
from career_sim.config import Settings
from career_sim.content.pack import digest_of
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
    PromptVersion,
    Release,
    Report,
    RoleVersion,
    RubricVersion,
    ScenarioVersion,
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
from career_sim.jobs.lease import LeaseLostError
from career_sim.jobs.queue import EnqueueRequest, JobQueue
from career_sim.jobs.worker import JobContext, Worker
from career_sim.providers.mock import MockActorProvider, MockAsrProvider, MockJudgeProvider
from career_sim.providers.profiles import is_snapshot_profile_valid, provider_profile_digest
from career_sim.providers.resolver import ProviderResolver
from career_sim.textutil import segment_text, text_digest
from career_sim.usecases.async_guard import require_dispatch_consent, require_writeback_consent
from career_sim.usecases.identity import NOTICE_VERSION, update_consent
from career_sim.usecases.release_content import release_pack_from_db
from career_sim.usecases.training import retry_score, submit_session
from career_sim.worker.handlers import (
    ActorTurnHandler,
    AsrTranscribeHandler,
    JudgeScoreHandler,
    ReportBuildHandler,
)

NOW = datetime(2026, 11, 26, 12, 0, tzinfo=UTC)
ANSWER = "这是一条合成作答，周五先交付核心流程，完整验收顺延两天。"
HANDLERS = {"actor": ActorTurnHandler, "judge": JudgeScoreHandler, "asr": AsrTranscribeHandler}
OUTCOMES = [
    ("actor", "success"),
    ("actor", "timeout"),
    ("actor", "invalid_output"),
    ("actor", "invalid_reply"),
    ("actor", "no_fallback"),
    ("judge", "success"),
    ("judge", "timeout"),
    ("judge", "timeout_exhausted"),
    ("judge", "output_unparsable"),
    ("asr", "success"),
    ("asr", "asr_timeout"),
    ("asr", "asr_unrecognized"),
    ("asr", "empty"),
]


@pytest.fixture()
def dispatch_env(sqlite_session_factory, pack, contracts):
    def create(
        kind, outcome="success", *, provider="synthetic-test", claim=True, confirmed_answer=True,
        real_submission=False, prepare_release=None, answer=ANSWER,
    ):
        with sqlite_session_factory() as session:
            seeded = seed_release_pack(session, pack, contracts)
            release = session.get(Release, seeded.release_id)
            if prepare_release is not None:
                # 正常变体必须在快照冻结前准备，不能改写快照来接纳提交后漂移。
                prepare_release(session, release)
                session.flush()
                release.digest = digest_of(release_pack_from_db(session, release.id))
            profile = dict(release.provider_profile)
            profile[kind] = {**profile.get(kind, {}), "provider": provider}
            release.provider_profile = profile
            if outcome == "no_fallback":
                scenario = session.get(ScenarioVersion, release.scenario_version_id)
                scenario.fallback_probes = []
            principal = Principal(kind=PrincipalKind.ACCOUNT)
            session.add(principal)
            session.flush()
            training = TrainingSession(
                principal_id=principal.id,
                release_id=release.id,
                state=SessionState.SUBMITTED if kind == "judge" else SessionState.OPEN,
                revision=1,
                modality=Modality.VOICE if kind == "asr" else Modality.TEXT,
                phase_code="impact_ack",
                expires_at=NOW + timedelta(hours=1),
            )
            session.add(training)
            session.flush()
            state = {
                "actor": TurnState.ROLE_PENDING,
                "judge": TurnState.COMPLETE,
                "asr": TurnState.ASR_PENDING,
            }[kind]
            turn = Turn(
                session_id=training.id,
                ordinal=1,
                state=state,
                modality=training.modality,
                phase_code="impact_ack",
                question_kind=TurnQuestionKind.OPENING,
                question_text="请说明当前安排。",
            )
            session.add(turn)
            session.flush()
            if confirmed_answer:
                session.add(Utterance(
                    session_id=training.id,
                    turn_id=turn.id,
                    speaker=UtteranceSpeaker.STUDENT,
                    utterance_key="answer-01",
                    ordinal=1,
                    kind=UtteranceKind.STUDENT_CONFIRMED,
                    source=UtteranceSource.TYPED,
                    text=answer,
                    text_digest=text_digest(answer),
                    segments=[segment.as_dict() for segment in segment_text(answer)],
                ))
            payload = {"turnId": str(turn.id)}
            if kind == "asr":
                session.add(AudioStaging(
                    session_id=training.id,
                    turn_id=turn.id,
                    storage_key=f"synthetic/audio/{turn.id}",
                    detected_mime="audio/webm",
                    detected_format="webm",
                    size_bytes=1024,
                    duration_ms=2000,
                    checksum_sha256="a" * 64,
                    status=AudioStagingStatus.REGISTERED,
                    ttl_expires_at=NOW + timedelta(hours=1),
                ))
            if kind == "judge" and not real_submission:
                snapshot = AssessmentSnapshot(
                    session_id=training.id,
                    principal_id=principal.id,
                    release_id=release.id,
                    rubric_version_id=release.rubric_version_id,
                    prompt_version_id=release.prompt_version_id,
                    scorer_policy_version=release.scorer_policy_version,
                    provider_profile=profile,
                    answer_utterance_ids=["answer-01"],
                    content_digest="sha256:" + "3" * 64,
                    release_content_digest=digest_of(release_pack_from_db(session, release.id)),
                )
                session.add(snapshot)
                session.flush()
                payload = {"snapshotId": str(snapshot.id), "slot": "primary"}
            session.commit()
            env = SimpleNamespace(
                kind=kind,
                principal_id=principal.id,
                session_id=training.id,
                turn_id=turn.id,
                initial_state=state,
                egress="voice_asr_egress" if kind == "asr" else "text_egress",
                factory=sqlite_session_factory,
            )
        fault = {"no_fallback": "invalid_output", "timeout_exhausted": "timeout"}.get(
            outcome, outcome
        )
        faults = [] if outcome in {"success", "invalid_reply", "empty"} else [fault]
        if kind == "actor":
            adapter = MockActorProvider(
                faults=faults,
                replies={"impact_ack": ""} if outcome == "invalid_reply" else None,
            )
        elif kind == "judge":
            adapter = MockJudgeProvider(faults=faults)
        else:
            adapter = MockAsrProvider(faults=faults, text="" if outcome == "empty" else ANSWER)
        env.clock = FixedClock(NOW)
        queue = JobQueue(sqlite_session_factory, clock=env.clock)
        handler_type = HANDLERS[kind]
        with sqlite_session_factory() as session:
            if real_submission:
                assert kind == "judge"
                training = session.get(TrainingSession, env.session_id)
                training.state = SessionState.OPEN
                session.flush()
                submit_session(session, training=training, now=NOW, queue=queue)
                session.flush()
                # 两个槽位同刻入队；与队列认领顺序一致，不假定 primary 先执行。
                job = session.execute(
                    select(Job).where(
                        Job.job_type == handler_type.job_type,
                        Job.target_id == env.session_id,
                    ).order_by(Job.run_after, Job.id).limit(1)
                ).scalar_one()
            else:
                job, _ = queue.enqueue(session, EnqueueRequest(
                    handler_type.job_type,
                    f"snapshot:{payload['snapshotId']}:primary" if kind == "judge" else f"turn:{env.turn_id}",
                    payload=payload,
                    target_kind="training_session",
                    target_id=env.session_id,
                    max_attempts=1 if outcome == "timeout_exhausted" else 3,
                ))
            session.commit()
            env.job_id = job.id
        if claim:
            leased = queue.claim([handler_type.job_type], "consent-test", lease_seconds=60)
            assert len(leased) == 1
            env.ctx = JobContext(job=leased[0].job, lease_token=leased[0].lease_token, queue=queue)
        env.queue = queue
        env.adapter = adapter
        env.handler = handler_type(sqlite_session_factory, adapter, clock=env.clock)
        return env

    return create


def _event(session, principal, purpose, *, granted=True, version=NOTICE_VERSION):
    # 所有事件时间相同，确保门禁使用 event_seq 而非时间戳判定最新授权。
    update_consent(
        session, principal, purpose=purpose, granted=granted, notice_version=version, now=NOW
    )


def _authorize(env, case="granted"):
    with env.factory() as session:
        principal = session.get(Principal, env.principal_id)
        for label, purpose in (("training", "training_notice"), ("egress", env.egress)):
            if case == f"missing_{label}" or (case == "wrong_purpose" and label == "egress"):
                continue
            _event(
                session, principal, purpose,
                version="0.9.0" if case == f"obsolete_{label}" else NOTICE_VERSION,
            )
            if case == f"revoked_{label}":
                _event(session, principal, purpose, granted=False)
            elif case == f"latest_obsolete_{label}":
                _event(session, principal, purpose, version="0.9.0")
        if case == "wrong_purpose":
            _event(session, principal, _other_purpose(env))
        session.commit()


def _other_purpose(env):
    return "text_egress" if env.kind == "asr" else "voice_asr_egress"


def _during_call(env, monkeypatch, callback):
    method = {"actor": "generate", "judge": "review", "asr": "transcribe"}[env.kind]
    original = getattr(env.adapter, method)

    def invoke(request):
        callback()
        return original(request)

    monkeypatch.setattr(env.adapter, method, invoke)


def _assert_no_writeback(env):
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        assert training.state == (SessionState.SUBMITTED if env.kind == "judge" else SessionState.OPEN)
        assert training.revision == 1
        assert turn.state == env.initial_state
        assert turn.failure_code is None
        assert turn.failure_detail is None
        assert turn.role_mode is None
        assert turn.completed_at is None
        assert session.execute(select(Utterance.kind)).scalars().all() == [
            UtteranceKind.STUDENT_CONFIRMED
        ]
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
        assert session.execute(select(Job.job_type)).scalars().all() == [env.ctx.job_type]
        if env.kind == "asr":
            audio = session.execute(select(AudioStaging)).scalar_one()
            assert audio.status == AudioStagingStatus.REGISTERED
            assert audio.ttl_expires_at.replace(tzinfo=UTC) == NOW + timedelta(hours=1)


@pytest.mark.parametrize("kind", HANDLERS)
@pytest.mark.parametrize("case", [
    "missing_training", "missing_egress", "wrong_purpose",
    "revoked_training", "revoked_egress", "obsolete_training", "obsolete_egress",
    "latest_obsolete_training", "latest_obsolete_egress",
])
def test_dispatch_denied_without_current_required_consent(dispatch_env, kind, case):
    env = dispatch_env(kind)
    _authorize(env, case)

    with pytest.raises(LeaseLostError):
        env.handler(env.ctx)

    assert env.adapter.calls == []
    _assert_no_writeback(env)


@pytest.mark.parametrize(("kind", "outcome"), OUTCOMES)
@pytest.mark.parametrize("purpose_label", ["training", "egress"])
@pytest.mark.parametrize("change", ["revoke", "regrant", "obsolete"])
def test_inflight_authorization_change_rejects_all_writeback_paths(
    dispatch_env, monkeypatch, kind, outcome, purpose_label, change
):
    env = dispatch_env(kind, outcome)
    _authorize(env)

    def invalidate():
        with env.factory() as session:
            principal = session.get(Principal, env.principal_id)
            purpose = "training_notice" if purpose_label == "training" else env.egress
            if change in {"revoke", "regrant"}:
                _event(session, principal, purpose, granted=False)
            if change == "regrant":
                _event(session, principal, purpose)
            elif change == "obsolete":
                _event(session, principal, purpose, version="0.9.0")
            session.commit()

    _during_call(env, monkeypatch, invalidate)
    with pytest.raises(LeaseLostError):
        env.handler(env.ctx)

    assert len(env.adapter.calls) == 1
    _assert_no_writeback(env)


@pytest.mark.parametrize(("kind", "outcome"), OUTCOMES)
def test_unchanged_consent_preserves_success_failure_and_fallback(
    dispatch_env, monkeypatch, kind, outcome
):
    env = dispatch_env(kind, outcome)
    _authorize(env)

    def unrelated_consent():
        with env.factory() as session:
            _event(session, session.get(Principal, env.principal_id), _other_purpose(env))
            session.commit()

    _during_call(env, monkeypatch, unrelated_consent)
    result = env.handler(env.ctx)
    succeeds = outcome == "success" or (kind == "actor" and outcome in {"invalid_output", "invalid_reply"})
    assert result.ok is succeeds
    assert len(env.adapter.calls) == 1
    with env.factory() as session:
        turn = session.get(Turn, env.turn_id)
        if kind == "actor":
            assert turn.state == (TurnState.COMPLETE if succeeds else TurnState.FAILED)
            if succeeds:
                assert turn.role_mode == ("model" if outcome == "success" else "script_fallback")
        elif kind == "asr":
            assert turn.state == (TurnState.TRANSCRIPT_REVIEW if succeeds else TurnState.FAILED)
            audio = session.execute(select(AudioStaging)).scalar_one()
            assert audio.status == (AudioStagingStatus.PROCESSED if succeeds else AudioStagingStatus.REGISTERED)
        else:
            sample = session.execute(select(AssessmentSample)).scalar_one()
            assert sample.status == ("succeeded" if succeeds else "failed")
            training = session.get(TrainingSession, env.session_id)
            assert training.state == (
                SessionState.SCORE_FAILED if outcome in {"timeout_exhausted", "output_unparsable"}
                else SessionState.SUBMITTED
            )
            if succeeds:
                assert sample.accepted_count > 0


def test_actor_replay_after_saving_never_calls_provider_twice(dispatch_env):
    env = dispatch_env("actor", "success")
    _authorize(env)
    assert env.handler(env.ctx).ok
    assert env.handler(env.ctx).result == {"skipped": "turn_already_saved"}
    assert len(env.adapter.calls) == 1


@pytest.mark.parametrize("outcome", ["invalid_output", "invalid_reply"])
def test_actor_fallback_reacts_to_question_mark_and_preserves_source(dispatch_env, outcome):
    env = dispatch_env("actor", outcome, answer="？")
    _authorize(env)
    assert env.handler(env.ctx).ok
    with env.factory() as session:
        reply = session.scalar(select(Utterance).where(Utterance.kind == UtteranceKind.ROLE_REPLY))
        assert reply.quality["actorSource"] == "script_fallback"
        assert "不清楚" in reply.text and "生气" not in reply.text
        assert reply.quality["nextQuestion"]["probeKey"] == env.adapter.calls[0].probe_candidates[0]


@pytest.mark.parametrize("kind", HANDLERS)
def test_reauthorization_allows_fresh_request_not_inflight_result(dispatch_env, monkeypatch, kind):
    env = dispatch_env(kind)
    _authorize(env)

    def reauthorize():
        with env.factory() as session:
            principal = session.get(Principal, env.principal_id)
            _event(session, principal, env.egress, granted=False)
            _event(session, principal, env.egress)
            session.commit()

    with monkeypatch.context() as call_patch:
        _during_call(env, call_patch, reauthorize)
        with pytest.raises(LeaseLostError):
            env.handler(env.ctx)
    _assert_no_writeback(env)

    # 只验收重新核验后的新调用；不把直接调用处理器当作 Worker 作业恢复验收。
    assert env.handler(env.ctx).ok
    assert len(env.adapter.calls) == 2
    with env.factory() as session:
        if kind == "judge":
            sample = session.execute(select(AssessmentSample)).scalar_one()
            assert sample.status == "succeeded"
        else:
            turn = session.get(Turn, env.turn_id)
            assert turn.state == (
                TurnState.TRANSCRIPT_REVIEW if kind == "asr" else TurnState.COMPLETE
            )


@pytest.mark.parametrize("kind", HANDLERS)
def test_offline_mock_retains_no_egress_consent_behavior(dispatch_env, kind):
    env = dispatch_env(kind, provider="mock")
    assert env.handler(env.ctx).ok
    assert len(env.adapter.calls) == 1


def test_consent_snapshot_cannot_be_used_for_another_principal(dispatch_env):
    env = dispatch_env("actor")
    _authorize(env)
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        consent = require_dispatch_consent(session, training, "synthetic-test")
        assert consent is not None
        other = Principal(kind=PrincipalKind.ACCOUNT)
        session.add(other)
        session.flush()
        training.principal_id = other.id
        with pytest.raises(LeaseLostError):
            require_writeback_consent(session, training, consent)


def test_notice_version_upgrade_invalidates_inflight_snapshot(dispatch_env, monkeypatch):
    from career_sim.usecases import identity

    env = dispatch_env("actor")
    _authorize(env)
    _during_call(env, monkeypatch, lambda: monkeypatch.setattr(identity, "NOTICE_VERSION", "1.1.0"))

    with pytest.raises(LeaseLostError):
        env.handler(env.ctx)
    assert len(env.adapter.calls) == 1
    _assert_no_writeback(env)


@pytest.mark.parametrize("target", ["release", "snapshot"])
@pytest.mark.parametrize("field,value", [
    ("provider", "mock"),
    ("modelId", "other-judge"),
    ("temperature", 0.9),
    ("maxOutputTokens", 17),
    ("timeoutMs", 1234),
])
def test_judge_frozen_profile_drift_blocks_dispatch(dispatch_env, target, field, value):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        row = session.get(Release, snapshot.release_id) if target == "release" else snapshot
        profile = dict(row.provider_profile)
        profile["judge"] = {**profile["judge"], field: value}
        row.provider_profile = profile
        session.commit()

    worker = _judge_worker(env)
    assert worker.run_once() == 1
    assert env.adapter.calls == []
    job = env.queue.get(env.job_id)
    assert job.state == "dead"
    assert job.last_error_code == "provider_profile_mismatch"
    assert job.attempts == 1
    assert worker.run_once() == 0
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None


def test_judge_missing_frozen_profile_blocks_dispatch(dispatch_env):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        snapshot.provider_profile = {}
        session.commit()
    assert _judge_worker(env).run_once() == 1
    assert env.adapter.calls == []
    assert env.queue.get(env.job_id).last_error_code == "provider_profile_mismatch"


@pytest.mark.parametrize("field,value", [
    ("snapshot_id", "another-snapshot"),
    ("scenario_stable_key", "another-scenario"),
    ("request_key", "another-request:g99"),
    ("issued_criteria", ("unissued-criterion",)),
    ("judge.provider", "another-provider"),
    ("judge.model_id", "actor-model-not-judge"),
    ("judge.temperature", 0.9),
    ("judge.max_output_tokens", 17),
    ("judge.timeout_ms", 1234),
])
def test_judge_response_identity_mismatch_is_terminal(
    dispatch_env, monkeypatch, field, value
):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    review = env.adapter.review

    def mismatched(request):
        output = review(request)
        if field.startswith("judge."):
            return replace(output, judge=replace(output.judge, **{field.split(".")[1]: value}))
        return replace(output, **{field: value})

    monkeypatch.setattr(env.adapter, "review", mismatched)
    worker = _judge_worker(env)
    assert worker.run_once() == 1
    assert len(env.adapter.calls) == 1
    request = env.adapter.calls[0]
    job = env.queue.get(env.job_id)
    assert job.state == "dead"
    assert job.last_error_code == "invalid_output"
    assert job.attempts == 1
    assert worker.run_once() == 0
    with env.factory() as session:
        sample = session.execute(select(AssessmentSample)).scalar_one()
        assert sample.status == "failed"
        assert sample.judge_provider == request.judge.provider
        assert sample.judge_model_id == request.judge.model_id
        assert sample.request_key == request.request_key
        assert sample.raw_output is None
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        assert sample.parsed == {
            "accepted": [], "rejected": [],
            "providerProfileDigest": provider_profile_digest(snapshot.provider_profile),
            "releaseContentDigest": digest_of(release_pack_from_db(session, snapshot.release_id)),
        }
        assert sample.accepted_count == 0
        assert sample.error_code == "invalid_output"
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(Report.id)).first() is None


def test_judge_matching_identity_preserves_frozen_judge_config(dispatch_env):
    env = dispatch_env("judge")
    _authorize(env)
    result = env.handler(env.ctx)
    assert result.ok
    request = env.adapter.calls[0]
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        profile = snapshot.provider_profile
        config = profile["judge"]
        assert config["modelId"] != profile["actor"]["modelId"]
        assert request.judge.provider == config["provider"]
        assert request.judge.model_id == config["modelId"]
        assert request.judge.temperature == config["temperature"]
        assert request.judge.max_output_tokens == config["maxOutputTokens"]
        assert request.judge.timeout_ms == config["timeoutMs"]
        sample = session.execute(select(AssessmentSample)).scalar_one()
        assert sample.status == "succeeded"
        assert sample.judge_model_id == config["modelId"]
        assert sample.raw_output["snapshotId"] == str(snapshot.id)
        assert sample.raw_output["requestKey"] == request.request_key
        assert sample.raw_output["judge"]["modelId"] == config["modelId"]
        assert sample.accepted_count > 0


def _drift_judge_profile(env, target, field, value):
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        release = session.get(Release, snapshot.release_id)
        rows = {"release": [release], "snapshot": [snapshot], "both": [release, snapshot]}
        for row in rows[target]:
            profile = dict(row.provider_profile)
            profile["judge"] = {**profile["judge"], field: value}
            row.provider_profile = profile
        session.commit()


@pytest.mark.parametrize("target", ["release", "snapshot", "both"])
@pytest.mark.parametrize("field,value", [
    ("provider", "mock"),
    ("modelId", "other-judge"),
    ("temperature", 0.9),
    ("maxOutputTokens", 17),
    ("timeoutMs", 1234),
])
@pytest.mark.parametrize("outcome", ["success", "timeout", "timeout_exhausted", "output_unparsable"])
def test_judge_inflight_profile_drift_rejects_all_writeback(
    dispatch_env, monkeypatch, target, field, value, outcome
):
    env = dispatch_env("judge", outcome, claim=False)
    _authorize(env)
    _during_call(
        env, monkeypatch, lambda: _drift_judge_profile(env, target, field, value)
    )
    worker = _judge_worker(env)

    assert worker.run_once() == 1

    assert len(env.adapter.calls) == 1
    job = env.queue.get(env.job_id)
    assert job.state == "dead"
    assert job.last_error_code == "provider_profile_mismatch"
    assert job.attempts == 1
    assert job.lease_token is None
    assert job.lease_until is None
    assert job.result is None
    assert worker.run_once() == 0
    env.clock.advance(61)
    assert env.queue.reap_expired_leases() == 0
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == 1
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.SCORE_FAILED
        assert training.revision == 2
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
        assert session.execute(select(Utterance.text)).scalars().all() == [ANSWER]
        assert session.execute(select(Job.job_type)).scalars().all() == [JudgeScoreHandler.job_type]


def _prepare_report_job(env, stage):
    if stage == "ready":
        worker = _judge_worker(env)
        assert worker.run_once() == 1
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            env.queue.enqueue(session, EnqueueRequest(
                JudgeScoreHandler.job_type,
                f"snapshot:{snapshot.id}:resample",
                payload={"snapshotId": str(snapshot.id), "slot": "resample"},
                target_kind="training_session",
                target_id=env.session_id,
            ))
            session.commit()
        assert worker.run_once() == 1
    else:
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            env.queue.enqueue(session, EnqueueRequest(
                ReportBuildHandler.job_type,
                f"snapshot:{snapshot.id}:report",
                payload={"snapshotId": str(snapshot.id)},
                target_kind="training_session",
                target_id=env.session_id,
            ))
            session.commit()
    with env.factory() as session:
        return session.execute(
            select(Job.id).where(Job.job_type == ReportBuildHandler.job_type)
        ).scalar_one()


def _report_worker(env):
    return Worker(
        Settings.from_env({"PLATFORM_WORKER_HEARTBEAT_SECONDS": "3600"}),
        queue=env.queue,
        handlers={ReportBuildHandler.job_type: ReportBuildHandler(env.factory, clock=env.clock)},
        clock=env.clock,
    )


@pytest.mark.parametrize("target", ["release", "snapshot"])
@pytest.mark.parametrize("field,value", [
    ("provider", "mock"),
    ("modelId", "other-judge"),
    ("temperature", 0.9),
    ("maxOutputTokens", 17),
    ("timeoutMs", 1234),
])
@pytest.mark.parametrize("stage", ["pending", "ready"])
def test_report_profile_drift_is_terminal_before_waiting_or_publishing(
    dispatch_env, target, field, value, stage
):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    report_job_id = _prepare_report_job(env, stage)
    _drift_judge_profile(env, target, field, value)
    with env.factory() as session:
        original_jobs = set(session.execute(select(Job.id)).scalars())
        original_samples = set(session.execute(select(AssessmentSample.id)).scalars())
    worker = _report_worker(env)

    assert worker.run_once() == 1

    job = env.queue.get(report_job_id)
    assert job.state == "dead"
    assert job.last_error_code == "score_failed"
    assert "供应商配置" in job.last_error_detail
    assert job.attempts == 1
    assert job.lease_token is None
    assert job.lease_until is None
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == (2 if stage == "ready" else 0)
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.SCORE_FAILED
        assert training.revision == 2
        assert session.execute(select(Report.id)).first() is None
        assert set(session.execute(select(Job.id)).scalars()) == original_jobs
        assert set(session.execute(select(AssessmentSample.id)).scalars()) == original_samples


def test_report_matching_profile_preserves_successful_pipeline(dispatch_env):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    report_job_id = _prepare_report_job(env, "ready")
    worker = _report_worker(env)

    assert worker.run_once() == 1

    assert env.queue.get(report_job_id).state == "succeeded"
    assert len(env.adapter.calls) == 2
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.REPORT_READY
        assert session.execute(select(Report)).scalar_one().status == "published"
    assert worker.run_once() == 0


@pytest.mark.parametrize("stage", ["primary_only", "ready"])
@pytest.mark.parametrize("field,value", [
    ("provider", "mock"),
    ("modelId", "other-judge"),
    ("temperature", 0.9),
    ("maxOutputTokens", 17),
    ("timeoutMs", 1234),
])
def test_report_rejects_synchronized_profile_drift_after_sampling(
    dispatch_env, stage, field, value
):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    if stage == "primary_only":
        assert _judge_worker(env).run_once() == 1
        report_job_id = _prepare_report_job(env, "pending")
    else:
        report_job_id = _prepare_report_job(env, "ready")
    _drift_judge_profile(env, "both", field, value)
    worker = _report_worker(env)

    assert worker.run_once() == 1

    job = env.queue.get(report_job_id)
    assert job.state == "dead"
    assert job.last_error_code == "score_failed"
    assert "供应商配置" in job.last_error_detail
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == (1 if stage == "primary_only" else 2)
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(Report.id)).first() is None


@pytest.mark.parametrize("slot", ["primary", "resample", "adjudicate"])
@pytest.mark.parametrize("digest", [None, "", "sha256:" + "0" * 64])
@pytest.mark.parametrize("sample_status", ["succeeded", "failed"])
def test_report_rejects_missing_or_mismatched_sample_profile_binding(
    dispatch_env, slot, digest, sample_status
):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    report_job_id = _prepare_report_job(env, "ready")
    if slot == "adjudicate":
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            env.queue.enqueue(session, EnqueueRequest(
                JudgeScoreHandler.job_type,
                f"snapshot:{snapshot.id}:adjudicate",
                payload={"snapshotId": str(snapshot.id), "slot": "adjudicate"},
                target_kind="training_session",
                target_id=env.session_id,
            ))
            session.commit()
        assert _judge_worker(env).run_once() == 1
    with env.factory() as session:
        sample = session.execute(
            select(AssessmentSample).where(AssessmentSample.slot == slot)
        ).scalar_one()
        parsed = dict(sample.parsed)
        if digest is None:
            parsed.pop("providerProfileDigest", None)
        else:
            parsed["providerProfileDigest"] = digest
        sample.parsed = parsed
        sample.status = sample_status
        session.commit()

    worker = _report_worker(env)
    assert worker.run_once() == 1

    job = env.queue.get(report_job_id)
    assert job.state == "dead"
    assert job.last_error_code == "score_failed"
    assert "供应商配置" in job.last_error_detail
    assert worker.run_once() == 0
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(Report.id)).first() is None


@pytest.mark.parametrize("outcome", ["success", "timeout", "timeout_exhausted", "output_unparsable"])
def test_judge_persists_server_owned_identity_binding_on_success_and_failure(dispatch_env, outcome):
    env = dispatch_env("judge", outcome, claim=False)
    _authorize(env)

    assert _judge_worker(env).run_once() == 1

    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        sample = session.execute(select(AssessmentSample)).scalar_one()
        digest = sample.parsed["providerProfileDigest"]
        assert digest == provider_profile_digest(snapshot.provider_profile)
        assert digest.startswith("sha256:") and len(digest) == 71
        assert sample.parsed["releaseContentDigest"] == digest_of(
            release_pack_from_db(session, snapshot.release_id)
        )
        assert sample.status == ("succeeded" if outcome == "success" else "failed")
        if outcome == "success":
            assert "providerProfileDigest" not in sample.raw_output
            assert "releaseContentDigest" not in sample.raw_output
        else:
            assert sample.parsed["accepted"] == []
            assert sample.parsed["rejected"] == []


@pytest.mark.parametrize("case", [
    "legacy_mock", "legacy_external", "non_simulated_mock", "external_actor", "external_asr",
    "corrupt_mock", "null_mock",
])
def test_report_legacy_profile_binding_exception_is_mock_only(dispatch_env, case):
    env = dispatch_env("judge", provider="synthetic-test" if case == "legacy_external" else "mock", claim=False)
    _authorize(env)
    report_job_id = _prepare_report_job(env, "ready")
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        release = session.get(Release, snapshot.release_id)
        for row in (snapshot, release):
            profile = dict(row.provider_profile)
            if case == "non_simulated_mock":
                profile["status"] = "validated"
            elif case in {"external_actor", "external_asr"}:
                role = case.removeprefix("external_")
                profile[role] = {**profile[role], "provider": "synthetic-test"}
            row.provider_profile = profile
        for sample in session.execute(select(AssessmentSample)).scalars():
            parsed = dict(sample.parsed)
            parsed.pop("providerProfileDigest")
            if case in {"corrupt_mock", "null_mock"}:
                parsed["providerProfileDigest"] = "" if case == "corrupt_mock" else None
            sample.parsed = parsed
        session.commit()

    worker = _report_worker(env)
    assert worker.run_once() == 1

    published = case == "legacy_mock"
    assert env.queue.get(report_job_id).state == ("succeeded" if published else "dead")
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == 2
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == (SessionState.REPORT_READY if published else SessionState.SCORE_FAILED)
        assert (session.execute(select(Report.id)).first() is not None) is published


@pytest.mark.parametrize("role,field,value", [
    (None, "profileId", "other-profile"),
    (None, "status", "validated"),
    ("actor", "temperature", 0.99),
    ("asr", "modelId", "other-asr"),
    ("judge", "additionalPolicy", {"limit": 10}),
])
def test_report_profile_binding_covers_complete_profile(dispatch_env, role, field, value):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    report_job_id = _prepare_report_job(env, "ready")
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        release = session.get(Release, snapshot.release_id)
        for row in (snapshot, release):
            profile = dict(row.provider_profile)
            if role is None:
                profile[field] = value
            else:
                profile[role] = {**profile[role], field: value}
            row.provider_profile = profile
        session.commit()

    assert _report_worker(env).run_once() == 1

    assert env.queue.get(report_job_id).state == "dead"
    with env.factory() as session:
        assert session.execute(select(Report.id)).first() is None


def test_report_profile_binding_ignores_json_object_key_order(dispatch_env):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    report_job_id = _prepare_report_job(env, "ready")
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        release = session.get(Release, snapshot.release_id)
        for row in (snapshot, release):
            row.provider_profile = {
                key: dict(reversed(list(value.items()))) if isinstance(value, dict) else value
                for key, value in reversed(list(row.provider_profile.items()))
            }
        session.commit()

    assert _report_worker(env).run_once() == 1

    assert env.queue.get(report_job_id).state == "succeeded"


def test_report_rejects_samples_dispatched_under_different_profiles(dispatch_env):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    worker = _judge_worker(env)
    assert worker.run_once() == 1
    _drift_judge_profile(env, "both", "maxOutputTokens", 17)
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        env.queue.enqueue(session, EnqueueRequest(
            JudgeScoreHandler.job_type,
            f"snapshot:{snapshot.id}:resample",
            payload={"snapshotId": str(snapshot.id), "slot": "resample"},
            target_kind="training_session",
            target_id=env.session_id,
        ))
        session.commit()
    assert worker.run_once() == 1
    with env.factory() as session:
        samples = session.execute(select(AssessmentSample)).scalars().all()
        assert len(samples) == 2
        assert len({sample.parsed["providerProfileDigest"] for sample in samples}) == 2
        report_job_id = session.execute(
            select(Job.id).where(Job.job_type == ReportBuildHandler.job_type)
        ).scalar_one()

    report_worker = _report_worker(env)
    assert report_worker.run_once() == 1

    assert env.queue.get(report_job_id).state == "dead"
    assert report_worker.run_once() == 0
    assert len(env.adapter.calls) == 2
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(Report.id)).first() is None


def _publish_report(env):
    _authorize(env)
    report_job_id = _prepare_report_job(env, "ready")
    assert _report_worker(env).run_once() == 1
    assert env.queue.get(report_job_id).state == "succeeded"
    return report_job_id


def _report_client(env):
    # 只替换认证主体；真实路由、报告组装与 SQLite 查询仍执行。
    app = create_app(Settings(), session_factory=env.factory)
    app.dependency_overrides[current_principal] = lambda: SimpleNamespace(
        principal_id=env.principal_id
    )
    return TestClient(app)


@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("target", ["release", "snapshot", "both"])
@pytest.mark.parametrize("field,value", [
    ("provider", "other-provider"),
    ("modelId", "other-judge"),
    ("temperature", 0.9),
    ("maxOutputTokens", 17),
    ("timeoutMs", 1234),
])
def test_published_report_read_rejects_profile_drift(
    dispatch_env, suffix, target, field, value
):
    env = dispatch_env("judge", claim=False)
    report_job_id = _publish_report(env)
    with _report_client(env) as client:
        path = f"/api/v1/sessions/{env.session_id}/report{suffix}"
        assert client.get(path).status_code == 200
        _drift_judge_profile(env, target, field, value)

        response = client.get(path)

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "REPORT_NOT_READY"
    assert response.json()["retryable"] is False
    assert "配置" in response.json()["message"]
    assert "other-judge" not in response.text
    assert "other-provider" not in response.text
    assert len(env.adapter.calls) == 2
    assert _report_worker(env).run_once() == 0
    assert env.queue.get(report_job_id).state == "succeeded"
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.REPORT_READY
        assert session.execute(select(Report)).scalar_one().status == "published"
        assert len(session.execute(select(AssessmentSample)).scalars().all()) == 2
        assert len(session.execute(select(Job)).scalars().all()) == 3


@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("role,field,value", [
    (None, "profileId", "other-profile"),
    (None, "status", "validated"),
    ("actor", "temperature", 0.99),
    ("asr", "modelId", "other-asr"),
    ("judge", "additionalPolicy", {"limit": 10}),
])
def test_published_report_read_binds_complete_profile(dispatch_env, suffix, role, field, value):
    env = dispatch_env("judge", claim=False)
    _publish_report(env)
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        release = session.get(Release, snapshot.release_id)
        for row in (snapshot, release):
            profile = dict(row.provider_profile)
            if role is None:
                profile[field] = value
            else:
                profile[role] = {**profile[role], field: value}
            row.provider_profile = profile
        session.commit()

    with _report_client(env) as client:
        response = client.get(f"/api/v1/sessions/{env.session_id}/report{suffix}")

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "REPORT_NOT_READY"
    assert response.json()["retryable"] is False
    assert len(env.adapter.calls) == 2


@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("slot", ["primary", "resample"])
@pytest.mark.parametrize("digest", [None, "", "sha256:" + "0" * 64])
def test_published_report_read_requires_sample_profile_binding(dispatch_env, suffix, slot, digest):
    env = dispatch_env("judge", claim=False)
    _publish_report(env)
    with env.factory() as session:
        sample = session.execute(
            select(AssessmentSample).where(AssessmentSample.slot == slot)
        ).scalar_one()
        parsed = dict(sample.parsed)
        if digest is None:
            parsed.pop("providerProfileDigest")
        else:
            parsed["providerProfileDigest"] = digest
        sample.parsed = parsed
        session.commit()

    with _report_client(env) as client:
        response = client.get(f"/api/v1/sessions/{env.session_id}/report{suffix}")

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "REPORT_NOT_READY"
    assert response.json()["retryable"] is False
    assert len(env.adapter.calls) == 2


@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("case", ["legacy_mock", "legacy_external", "null_mock", "corrupt_mock"])
def test_published_report_read_preserves_only_legacy_mock_exception(dispatch_env, suffix, case):
    env = dispatch_env("judge", provider="mock" if case != "legacy_external" else "synthetic-test", claim=False)
    _publish_report(env)
    with env.factory() as session:
        for sample in session.execute(select(AssessmentSample)).scalars():
            parsed = dict(sample.parsed)
            parsed.pop("providerProfileDigest")
            if case in {"null_mock", "corrupt_mock"}:
                parsed["providerProfileDigest"] = None if case == "null_mock" else ""
            sample.parsed = parsed
        session.commit()

    with _report_client(env) as client:
        response = client.get(f"/api/v1/sessions/{env.session_id}/report{suffix}")

    assert response.status_code == (200 if case == "legacy_mock" else 409), response.text
    if case != "legacy_mock":
        assert response.json()["code"] == "REPORT_NOT_READY"
        assert response.json()["retryable"] is False
    assert len(env.adapter.calls) == 2


@pytest.mark.parametrize("suffix", ["", "/export"])
def test_published_report_read_is_stable_for_matching_reordered_profile(dispatch_env, suffix):
    env = dispatch_env("judge", claim=False)
    _publish_report(env)
    with _report_client(env) as client:
        path = f"/api/v1/sessions/{env.session_id}/report{suffix}"
        before = client.get(path)
        assert before.status_code == 200, before.text
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            release = session.get(Release, snapshot.release_id)
            for row in (snapshot, release):
                row.provider_profile = {
                    key: dict(reversed(list(value.items()))) if isinstance(value, dict) else value
                    for key, value in reversed(list(row.provider_profile.items()))
                }
            session.commit()

        after = client.get(path)

    assert after.status_code == 200, after.text
    before_payload, after_payload = before.json(), after.json()
    if suffix:
        # 导出时间不是报告冻结字段，不要求两次 GET 的当前时间相同。
        before_payload["export"].pop("exportedAt")
        after_payload["export"].pop("exportedAt")
    assert after_payload == before_payload
    assert len(env.adapter.calls) == 2


def _content_row(session, env, kind):
    training = session.get(TrainingSession, env.session_id)
    release = session.get(Release, training.release_id)
    if kind == "policy":
        return release
    model, version_id = {
        "role": (RoleVersion, release.role_version_id),
        "scenario": (ScenarioVersion, release.scenario_version_id),
        "rubric": (RubricVersion, release.rubric_version_id),
        "prompt": (PromptVersion, release.prompt_version_id),
    }[kind]
    return session.get(model, version_id)


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("digest", ["", "not-a-digest", "sha256:" + "0" * 64])
def test_judge_rejects_invalid_content_digest_before_dispatch(dispatch_env, provider, digest):
    env = dispatch_env("judge", provider=provider, claim=False)
    _authorize(env)
    with env.factory() as session:
        _content_row(session, env, "policy").digest = digest
        session.commit()
    worker = _judge_worker(env)

    assert worker.run_once() == 1

    job = env.queue.get(env.job_id)
    assert job.state == "dead"
    assert job.last_error_code == "release_content_mismatch"
    assert worker.run_once() == 0
    assert env.adapter.calls == []
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
        assert len(session.execute(select(Job)).scalars().all()) == 1


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("synchronize_digest", [False, True])
@pytest.mark.parametrize("kind", ["role", "scenario", "rubric", "prompt", "policy"])
def test_judge_content_drift_before_first_dispatch(
    dispatch_env, provider, synchronize_digest, kind
):
    env = dispatch_env("judge", provider=provider, claim=False, real_submission=True)
    _authorize(env)
    _drift_release_content(env, kind, synchronize_digest=synchronize_digest)
    with env.factory() as session:
        original_jobs = set(session.execute(select(Job.id)).scalars())
        original_answer_digest = session.execute(select(AssessmentSnapshot)).scalar_one().content_digest
    worker = _judge_worker(env)

    assert worker.run_once() == 1

    job = env.queue.get(env.job_id)
    assert job.state == "dead"
    assert job.last_error_code == "release_content_mismatch"
    assert job.attempts == 1
    assert job.result is None
    assert job.lease_token is None and job.lease_until is None
    assert "synthetic-private-content-drift" not in job.last_error_detail
    env.clock.advance(3600)
    assert worker.run_once() == 0
    assert env.adapter.calls == []
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
        assert set(session.execute(select(Job.id)).scalars()) == original_jobs
        assert session.execute(select(Utterance.text)).scalars().all() == [ANSWER]
        assert session.execute(select(AssessmentSnapshot)).scalar_one().content_digest == original_answer_digest
        jobs = session.execute(select(Job)).scalars().all()
        assert len(jobs) == 2
        assert all(job.state in {"dead", "cancelled"} for job in jobs)
        assert all(job.lease_token is None and job.lease_until is None for job in jobs)
        assert sum(job.attempts for job in jobs) == 1


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
def test_real_submission_freezes_content_separately_from_answers(dispatch_env, provider):
    env = dispatch_env("judge", provider=provider, claim=False, real_submission=True)
    _authorize(env)
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        frozen_digest = snapshot.release_content_digest
        assert frozen_digest == digest_of(release_pack_from_db(session, snapshot.release_id))
        answers = json.dumps(
            [{"utteranceId": "answer-01", "text": ANSWER}],
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        assert snapshot.content_digest == "sha256:" + hashlib.sha256(answers.encode()).hexdigest()
        assert snapshot.content_digest != frozen_digest
        snapshot_id = snapshot.id
    worker = _judge_worker(env)
    assert worker.run_once() == 1
    assert worker.run_once() == 1
    assert _report_worker(env).run_once() == 1
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == 2
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.REPORT_READY
        assert session.execute(select(AssessmentSnapshot.id)).scalars().all() == [snapshot_id]
        assert session.get(AssessmentSnapshot, snapshot_id).release_content_digest == frozen_digest
        samples = session.execute(select(AssessmentSample)).scalars().all()
        assert {sample.slot for sample in samples} == {"primary", "resample"}
        assert all(sample.parsed["releaseContentDigest"] == frozen_digest for sample in samples)
        assert len(session.execute(select(Report.id)).scalars().all()) == 1


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("stage", ["judge", "report", "read", "export"])
@pytest.mark.parametrize("digest", [None, "", "sha256:" + "0" * 64])
def test_missing_or_wrong_snapshot_content_identity_is_not_backfilled(
    dispatch_env, provider, stage, digest
):
    env = dispatch_env("judge", provider=provider, claim=False)
    _authorize(env)
    if stage == "report":
        job_id = _prepare_report_job(env, "ready")
    elif stage in {"read", "export"}:
        _publish_report(env)
    else:
        job_id = env.job_id
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        snapshot.release_content_digest = digest
        answer_digest = snapshot.content_digest
        session.commit()
    original_calls = len(env.adapter.calls)
    if stage in {"read", "export"}:
        suffix = "/export" if stage == "export" else ""
        with _report_client(env) as client:
            response = client.get(f"/api/v1/sessions/{env.session_id}/report{suffix}")
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "REPORT_NOT_READY"
        assert response.json()["retryable"] is False
    else:
        worker = _judge_worker(env) if stage == "judge" else _report_worker(env)
        assert worker.run_once() == 1
        job = env.queue.get(job_id)
        assert job.state == "dead"
        assert job.last_error_code == ("release_content_mismatch" if stage == "judge" else "score_failed")
        env.clock.advance(3600)
        assert worker.run_once() == 0
    assert len(env.adapter.calls) == original_calls
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        assert snapshot.release_content_digest == digest
        assert snapshot.content_digest == answer_digest


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("change", ["unchanged", "synchronized_drift", "legacy"])
def test_explicit_score_retry_preserves_submitted_content_identity(dispatch_env, provider, change):
    env = dispatch_env(
        "judge", "output_unparsable", provider=provider, claim=False, real_submission=True,
    )
    _authorize(env)
    worker = _judge_worker(env)
    assert worker.run_once() == 1
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == 1
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        original_jobs = set(session.execute(select(Job.id)).scalars())
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        if change == "legacy":
            snapshot.release_content_digest = None
        identity = (snapshot.id, snapshot.content_digest, snapshot.release_content_digest)
        session.commit()
    if change == "synchronized_drift":
        _drift_release_content(env, "role", synchronize_digest=True)
    env.clock.advance(3600)
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        result = retry_score(session, training=training, now=env.clock.now(), queue=env.queue)
        assert result.snapshot_id == identity[0]
        session.commit()
        snapshot = session.get(AssessmentSnapshot, result.snapshot_id)
        assert (snapshot.id, snapshot.content_digest, snapshot.release_content_digest) == identity
        jobs = session.execute(select(Job)).scalars().all()
        retried_jobs = [job for job in jobs if job.id not in original_jobs]
        assert len(retried_jobs) == 2
        assert {job.payload["slot"] for job in retried_jobs} == {"primary", "resample"}
        assert all(job.generation == 2 and job.state == "pending" for job in retried_jobs)
        assert all(job.payload["snapshotId"] == str(identity[0]) for job in retried_jobs)
        assert all(job.state in {"dead", "cancelled"} for job in jobs if job.id in original_jobs)
    assert worker.run_once() == 1
    if change == "unchanged":
        assert worker.run_once() == 1
        assert _report_worker(env).run_once() == 1
        assert len(env.adapter.calls) == 3
        with env.factory() as session:
            assert session.get(TrainingSession, env.session_id).state == SessionState.REPORT_READY
    else:
        assert worker.run_once() == 0
        assert len(env.adapter.calls) == 1
        with env.factory() as session:
            assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
            assert session.execute(select(AssessmentSample.id)).first() is None
            assert session.execute(select(Report.id)).first() is None
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        assert (snapshot.id, snapshot.content_digest, snapshot.release_content_digest) == identity


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("synchronize_digest", [False, True])
@pytest.mark.parametrize("next_slot", ["resample", "adjudicate", "technical_retry"])
def test_judge_content_drift_blocks_further_dispatch(
    dispatch_env, provider, synchronize_digest, next_slot
):
    env = dispatch_env(
        "judge", "timeout" if next_slot == "technical_retry" else "success",
        provider=provider, claim=False,
    )
    _authorize(env)
    worker = _judge_worker(env)
    assert worker.run_once() == 1
    next_job_id = env.job_id
    if next_slot == "technical_retry":
        retry_job = env.queue.get(next_job_id)
        assert retry_job.state == "pending"
        assert retry_job.attempts == 1
        assert retry_job.last_error_code == "timeout"
        assert worker.run_once() == 0
        env.clock.advance(3600)
    else:
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            job, _ = env.queue.enqueue(session, EnqueueRequest(
                JudgeScoreHandler.job_type,
                f"snapshot:{snapshot.id}:{next_slot}",
                payload={"snapshotId": str(snapshot.id), "slot": next_slot},
                target_kind="training_session",
                target_id=env.session_id,
            ))
            session.commit()
            next_job_id = job.id
    _drift_release_content(env, "role", synchronize_digest=synchronize_digest)
    with env.factory() as session:
        original = session.execute(select(AssessmentSample)).scalar_one()
        sample_identity = (original.id, deepcopy(original.parsed), original.status)
        original_jobs = set(session.execute(select(Job.id)).scalars())

    assert worker.run_once() == 1

    job = env.queue.get(next_job_id)
    assert job.state == "dead"
    assert job.last_error_code == "release_content_mismatch"
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == 1
    with env.factory() as session:
        sample = session.execute(select(AssessmentSample)).scalar_one()
        assert (sample.id, sample.parsed, sample.status) == sample_identity
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(Report.id)).first() is None
        assert set(session.execute(select(Job.id)).scalars()) == original_jobs


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("slot", ["primary", "resample", "adjudicate"])
@pytest.mark.parametrize("digest", [None, "", "sha256:" + "0" * 64])
@pytest.mark.parametrize("sample_status", ["succeeded", "failed"])
def test_report_requires_sample_content_binding(
    dispatch_env, provider, slot, digest, sample_status
):
    env = dispatch_env("judge", provider=provider, claim=False)
    _authorize(env)
    report_job_id = _prepare_report_job(env, "ready")
    if slot == "adjudicate":
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            env.queue.enqueue(session, EnqueueRequest(
                JudgeScoreHandler.job_type,
                f"snapshot:{snapshot.id}:adjudicate",
                payload={"snapshotId": str(snapshot.id), "slot": slot},
                target_kind="training_session",
                target_id=env.session_id,
            ))
            session.commit()
        assert _judge_worker(env).run_once() == 1
    with env.factory() as session:
        sample = session.execute(
            select(AssessmentSample).where(AssessmentSample.slot == slot)
        ).scalar_one()
        parsed = dict(sample.parsed)
        if digest is None:
            parsed.pop("releaseContentDigest")
        else:
            parsed["releaseContentDigest"] = digest
        sample.parsed = parsed
        sample.status = sample_status
        session.commit()
        original_jobs = set(session.execute(select(Job.id)).scalars())
    worker = _report_worker(env)

    assert worker.run_once() == 1

    job = env.queue.get(report_job_id)
    assert job.state == "dead"
    assert job.last_error_code == "score_failed"
    assert "内容指纹" in job.last_error_detail
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == (3 if slot == "adjudicate" else 2)
    with env.factory() as session:
        sample = session.execute(
            select(AssessmentSample).where(AssessmentSample.slot == slot)
        ).scalar_one()
        assert sample.parsed == parsed  # 不根据当前发布内容倒填旧样本。
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(Report.id)).first() is None
        assert set(session.execute(select(Job.id)).scalars()) == original_jobs


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("slot", ["primary", "resample"])
@pytest.mark.parametrize("digest", [None, "", "sha256:" + "0" * 64])
def test_published_report_content_binding_read_recovery(dispatch_env, provider, suffix, slot, digest):
    env = dispatch_env("judge", provider=provider, claim=False)
    report_job_id = _publish_report(env)
    with _report_client(env) as client:
        path = f"/api/v1/sessions/{env.session_id}/report{suffix}"
        before = client.get(path)
        assert before.status_code == 200, before.text
        with env.factory() as session:
            sample = session.execute(
                select(AssessmentSample).where(AssessmentSample.slot == slot)
            ).scalar_one()
            original = deepcopy(sample.parsed)
            parsed = dict(original)
            if digest is None:
                parsed.pop("releaseContentDigest")
            else:
                parsed["releaseContentDigest"] = digest
            sample.parsed = parsed
            session.commit()

        response = client.get(path)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "REPORT_NOT_READY"
        assert response.json()["retryable"] is False
        assert "sha256:" not in response.text
        with env.factory() as session:
            sample = session.execute(
                select(AssessmentSample).where(AssessmentSample.slot == slot)
            ).scalar_one()
            assert sample.parsed == parsed
            assert session.get(TrainingSession, env.session_id).state == SessionState.REPORT_READY
            assert session.execute(select(Report)).scalar_one().status == "published"
            assert len(session.execute(select(Job)).scalars().all()) == 3
            sample.parsed = original  # 恢复原有证据，不重新计算或升级历史身份。
            session.commit()
        restored = client.get(path)

    assert restored.status_code == 200, restored.text
    before_payload, restored_payload = before.json(), restored.json()
    if suffix:
        before_payload["export"].pop("exportedAt")
        restored_payload["export"].pop("exportedAt")
    assert restored_payload == before_payload
    assert len(env.adapter.calls) == 2
    assert _report_worker(env).run_once() == 0
    assert env.queue.get(report_job_id).state == "succeeded"


def _drift_release_content(env, kind, *, synchronize_digest):
    with env.factory() as session:
        row = _content_row(session, env, kind)
        field = {
            "role": "stance", "scenario": "goal", "rubric": "notes",
            "prompt": "judge", "policy": "scorer_policy",
        }[kind]
        value = deepcopy(getattr(row, field))
        if kind in {"prompt", "policy"}:
            value = {**value, "syntheticDrift": "synthetic-private-content-drift"}
        else:
            value = "synthetic-private-content-drift"
        setattr(row, field, value)
        session.flush()
        if synchronize_digest:
            training = session.get(TrainingSession, env.session_id)
            release = session.get(Release, training.release_id)
            release.digest = digest_of(release_pack_from_db(session, release.id))
        session.commit()


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("synchronize_digest", [False, True])
@pytest.mark.parametrize("outcome", ["success", "timeout", "timeout_exhausted", "output_unparsable"])
def test_judge_content_drift_rejects_late_results(
    dispatch_env, monkeypatch, provider, synchronize_digest, outcome
):
    env = dispatch_env("judge", outcome, provider=provider, claim=False)
    _authorize(env)
    _during_call(env, monkeypatch, lambda: _drift_release_content(
        env, "role", synchronize_digest=synchronize_digest
    ))
    worker = _judge_worker(env)

    assert worker.run_once() == 1

    job = env.queue.get(env.job_id)
    assert job.state == "dead"
    assert job.last_error_code == "release_content_mismatch"
    assert job.attempts == 1
    assert job.result is None
    assert "synthetic-private-content-drift" not in job.last_error_detail
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == 1
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.SCORE_FAILED
        assert training.revision == 2
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
        assert session.execute(select(Utterance.text)).scalars().all() == [ANSWER]
        assert session.execute(select(AssessmentSnapshot)).scalar_one().content_digest == "sha256:" + "3" * 64
        assert session.execute(select(Job.job_type)).scalars().all() == [JudgeScoreHandler.job_type]


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("stage,synchronize_digest", [
    ("pending", False),
    ("primary_only", False),
    ("primary_only", True),
    ("ready", False),
    ("ready", True),
])
@pytest.mark.parametrize("sampling", [
    None,
    [],
    "synthetic-private-policy-invalid",
    {"primarySamples": {}},
    {"resamples": "synthetic-private-policy-invalid"},
    {"temperature": "synthetic-private-policy-invalid"},
    {"agreementTolerance": None},
    {"maxAdditionalReviews": []},
])
def test_report_rejects_malformed_policy_drift_before_parsing(
    dispatch_env, provider, stage, synchronize_digest, sampling
):
    env = dispatch_env("judge", provider=provider, claim=False)
    _authorize(env)
    if stage == "primary_only":
        assert _judge_worker(env).run_once() == 1
        report_job_id = _prepare_report_job(env, "pending")
    else:
        report_job_id = _prepare_report_job(env, stage)
    with env.factory() as session:
        release = _content_row(session, env, "policy")
        release.scorer_policy = {**release.scorer_policy, "sampling": sampling}
        session.flush()
        if synchronize_digest:
            release.digest = digest_of(release_pack_from_db(session, release.id))
        session.commit()
        original_jobs = set(session.execute(select(Job.id)).scalars())
        original_samples = {
            sample.id: (sample.status, deepcopy(sample.parsed), sample.request_key)
            for sample in session.execute(select(AssessmentSample)).scalars()
        }
        original_policy = deepcopy(release.scorer_policy)
        original_digest = release.digest
    worker = _report_worker(env)

    assert worker.run_once() == 1

    job = env.queue.get(report_job_id)
    assert job.state == "dead"
    assert job.last_error_code == "score_failed"
    assert "内容" in job.last_error_detail
    assert "synthetic-private-policy-invalid" not in job.last_error_detail
    assert job.attempts == 1
    assert job.lease_token is None
    assert job.lease_until is None
    assert job.result is None
    assert worker.run_once() == 0
    env.clock.advance(3600)
    assert worker.run_once() == 0
    assert _judge_worker(env).run_once() == 0
    assert len(env.adapter.calls) == {"pending": 0, "primary_only": 1, "ready": 2}[stage]
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.SCORE_FAILED
        assert training.revision == 2
        assert session.execute(select(Report.id)).first() is None
        assert set(session.execute(select(Job.id)).scalars()) == original_jobs
        assert {
            sample.id: (sample.status, sample.parsed, sample.request_key)
            for sample in session.execute(select(AssessmentSample)).scalars()
        } == original_samples
        release = _content_row(session, env, "policy")
        assert release.scorer_policy == original_policy
        assert release.digest == original_digest
        jobs = session.execute(select(Job)).scalars().all()
        assert all(job.state in {"succeeded", "dead", "cancelled"} for job in jobs)
        assert all(job.lease_token is None and job.lease_until is None for job in jobs)
        if stage == "pending":
            judge_job = session.get(Job, env.job_id)
            assert judge_job.state == "cancelled"
            assert judge_job.attempts == 0
            assert judge_job.last_error_code == "score_failed"
        assert session.execute(select(Utterance.text)).scalars().all() == [ANSWER]
        assert session.execute(select(AssessmentSnapshot)).scalar_one().content_digest == "sha256:" + "3" * 64


@pytest.mark.parametrize("stage", ["primary_only", "ready"])
@pytest.mark.parametrize("synchronize_digest", [False, True])
@pytest.mark.parametrize("kind", ["role", "scenario", "rubric", "prompt", "policy"])
def test_report_rejects_content_drift_after_judge_dispatch(
    dispatch_env, stage, synchronize_digest, kind
):
    env = dispatch_env("judge", claim=False)
    _authorize(env)
    if stage == "primary_only":
        assert _judge_worker(env).run_once() == 1
        report_job_id = _prepare_report_job(env, "pending")
    else:
        report_job_id = _prepare_report_job(env, "ready")
    _drift_release_content(env, kind, synchronize_digest=synchronize_digest)
    with env.factory() as session:
        original_jobs = set(session.execute(select(Job.id)).scalars())
        original_samples = set(session.execute(select(AssessmentSample.id)).scalars())
    worker = _report_worker(env)

    assert worker.run_once() == 1

    job = env.queue.get(report_job_id)
    assert job.state == "dead"
    assert job.last_error_code == "score_failed"
    assert "内容" in job.last_error_detail
    assert "synthetic-private-content-drift" not in job.last_error_detail
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == (1 if stage == "primary_only" else 2)
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED
        assert session.execute(select(Report.id)).first() is None
        assert set(session.execute(select(Job.id)).scalars()) == original_jobs
        assert set(session.execute(select(AssessmentSample.id)).scalars()) == original_samples


@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("kind,field,value", [
    ("role", "stance", "synthetic-private-content-drift"),
    ("role", "version", 99),
    ("scenario", "title", "synthetic-private-content-drift"),
    ("scenario", "goal", "synthetic-private-content-drift"),
    ("scenario", "end_rules", {"maxCompletedTurns": 1}),
    ("rubric", "dimensions", None),
    ("rubric", "version", 99),
    ("prompt", "actor", {"system": "synthetic-private-content-drift"}),
    ("prompt", "judge", {"system": "synthetic-private-content-drift"}),
    ("prompt", "version", "99.0.0"),
    ("policy", "scorer_policy", {"policyVersion": "synthetic-private-content-drift"}),
])
def test_published_report_read_rejects_content_drift(dispatch_env, suffix, kind, field, value):
    env = dispatch_env("judge", claim=False)
    report_job_id = _publish_report(env)
    with _report_client(env) as client:
        path = f"/api/v1/sessions/{env.session_id}/report{suffix}"
        before = client.get(path)
        assert before.status_code == 200, before.text
        with env.factory() as session:
            row = _content_row(session, env, kind)
            original = deepcopy(getattr(row, field))
            if field == "dimensions":
                value = deepcopy(original)
                value[0]["behaviors"][0]["weight"] = 99
            setattr(row, field, value)
            session.commit()

        response = client.get(path)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "REPORT_NOT_READY"
        assert response.json()["retryable"] is False
        assert "synthetic-private-content-drift" not in response.text
        assert "sha256:" not in response.text
        with env.factory() as session:
            training = session.get(TrainingSession, env.session_id)
            report = session.execute(select(Report)).scalar_one()
            assert training.state == SessionState.REPORT_READY
            assert report.status == "published"
            assert len(session.execute(select(AssessmentSample)).scalars().all()) == 2
            assert len(session.execute(select(Job)).scalars().all()) == 3
            setattr(_content_row(session, env, kind), field, original)
            session.commit()
        restored = client.get(path)

    assert restored.status_code == 200, restored.text
    original_payload, restored_payload = before.json(), restored.json()
    if suffix:
        original_payload["export"].pop("exportedAt")
        restored_payload["export"].pop("exportedAt")
    assert restored_payload == original_payload
    assert len(env.adapter.calls) == 2
    assert _report_worker(env).run_once() == 0
    assert env.queue.get(report_job_id).state == "succeeded"


@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("digest", ["", "not-a-digest", "sha256:" + "0" * 64])
def test_published_report_read_requires_valid_content_digest(dispatch_env, suffix, digest):
    env = dispatch_env("judge", claim=False)
    _publish_report(env)
    with env.factory() as session:
        release = _content_row(session, env, "policy")
        release.digest = digest
        session.commit()

    with _report_client(env) as client:
        response = client.get(f"/api/v1/sessions/{env.session_id}/report{suffix}")

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "REPORT_NOT_READY"
    assert response.json()["retryable"] is False
    assert len(env.adapter.calls) == 2


def _reorder_json(value):
    if isinstance(value, dict):
        return {key: _reorder_json(item) for key, item in reversed(list(value.items()))}
    if isinstance(value, list):
        return [_reorder_json(item) for item in value]
    return value


@pytest.mark.parametrize("suffix", ["", "/export"])
def test_published_report_read_preserves_canonical_content_order(dispatch_env, suffix):
    env = dispatch_env("judge", claim=False)
    _publish_report(env)
    with _report_client(env) as client:
        path = f"/api/v1/sessions/{env.session_id}/report{suffix}"
        before = client.get(path)
        assert before.status_code == 200, before.text
        with env.factory() as session:
            for kind, fields in {
                "role": ["disclosable_fact_ids"],
                "scenario": ["phases", "opening", "end_rules", "audit"],
                "rubric": ["dimensions", "aggregation"],
                "prompt": ["actor", "judge", "separation"],
                "policy": ["scorer_policy"],
            }.items():
                row = _content_row(session, env, kind)
                for field in fields:
                    setattr(row, field, _reorder_json(getattr(row, field)))
            session.commit()
        after = client.get(path)

    assert after.status_code == 200, after.text
    before_payload, after_payload = before.json(), after.json()
    if suffix:
        before_payload["export"].pop("exportedAt")
        after_payload["export"].pop("exportedAt")
    assert after_payload == before_payload
    assert len(env.adapter.calls) == 2


@pytest.mark.parametrize("suffix", ["", "/export"])
def test_published_report_read_accepts_valid_weighted_release(dispatch_env, suffix):
    def prepare_release(session, release):
        rubric = session.get(RubricVersion, release.rubric_version_id)
        dimensions = deepcopy(rubric.dimensions)
        dimensions[0]["behaviors"][0]["weight"] = 2
        rubric.dimensions = dimensions

    env = dispatch_env("judge", claim=False, prepare_release=prepare_release)
    _publish_report(env)

    with _report_client(env) as client:
        response = client.get(f"/api/v1/sessions/{env.session_id}/report{suffix}")

    assert response.status_code == 200, response.text
    assert len(env.adapter.calls) == 2


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("target", ["release", "snapshot"])
@pytest.mark.parametrize("version", ["", "synthetic-private-policy-drift"])
@pytest.mark.parametrize("stage", ["pending", "ready"])
def test_report_policy_version_drift_is_terminal_before_waiting_or_publishing(
    dispatch_env, provider, target, version, stage
):
    env = dispatch_env("judge", provider=provider, claim=False)
    _authorize(env)
    report_job_id = _prepare_report_job(env, stage)
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        row = snapshot if target == "snapshot" else session.get(Release, snapshot.release_id)
        row.scorer_policy_version = version
        session.commit()
        original_jobs = set(session.execute(select(Job.id)).scalars())
        original_samples = set(session.execute(select(AssessmentSample.id)).scalars())
    worker = _report_worker(env)

    assert worker.run_once() == 1

    job = env.queue.get(report_job_id)
    assert job.state == "dead"
    assert job.last_error_code == "score_failed"
    assert "评分策略版本" in job.last_error_detail
    assert job.attempts == 1
    assert job.lease_token is None
    assert job.lease_until is None
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == (2 if stage == "ready" else 0)
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.SCORE_FAILED
        assert training.revision == 2
        assert session.execute(select(Report.id)).first() is None
        assert set(session.execute(select(Job.id)).scalars()) == original_jobs
        assert set(session.execute(select(AssessmentSample.id)).scalars()) == original_samples


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("target", ["release", "snapshot"])
@pytest.mark.parametrize("version", ["", "synthetic-private-policy-drift"])
def test_published_report_read_rejects_policy_version_drift(
    dispatch_env, provider, suffix, target, version
):
    env = dispatch_env("judge", provider=provider, claim=False)
    report_job_id = _publish_report(env)
    with _report_client(env) as client:
        path = f"/api/v1/sessions/{env.session_id}/report{suffix}"
        before = client.get(path)
        assert before.status_code == 200, before.text
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            row = snapshot if target == "snapshot" else session.get(Release, snapshot.release_id)
            original = row.scorer_policy_version
            row.scorer_policy_version = version
            session.commit()
            report = session.execute(select(Report)).scalar_one()
            original_report = (report.comparison_key, report.overall_score, report.published_at)
            training = session.get(TrainingSession, env.session_id)
            original_revision = training.revision

        response = client.get(path)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "REPORT_NOT_READY"
        assert response.json()["retryable"] is False
        assert "synthetic-private-policy-drift" not in response.text
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            row = snapshot if target == "snapshot" else session.get(Release, snapshot.release_id)
            assert row.scorer_policy_version == version
            report = session.execute(select(Report)).scalar_one()
            assert report.status == "published"
            assert (report.comparison_key, report.overall_score, report.published_at) == original_report
            training = session.get(TrainingSession, env.session_id)
            assert training.state == SessionState.REPORT_READY
            assert training.revision == original_revision
            assert len(session.execute(select(AssessmentSample)).scalars().all()) == 2
            assert len(session.execute(select(Job)).scalars().all()) == 3
            row.scorer_policy_version = original
            session.commit()
        restored = client.get(path)

    assert restored.status_code == 200, restored.text
    original_payload, restored_payload = before.json(), restored.json()
    if suffix:
        original_payload["export"].pop("exportedAt")
        restored_payload["export"].pop("exportedAt")
    assert restored_payload == original_payload
    assert len(env.adapter.calls) == 2
    assert _report_worker(env).run_once() == 0
    assert env.queue.get(report_job_id).state == "succeeded"


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("suffix", ["", "/export"])
def test_published_report_read_accepts_matching_policy_version(dispatch_env, provider, suffix):
    env = dispatch_env("judge", provider=provider, claim=False)
    version = "synthetic-matching-policy"
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        release = session.get(Release, snapshot.release_id)
        snapshot.scorer_policy_version = release.scorer_policy_version = version
        session.commit()
    _publish_report(env)

    with _report_client(env) as client:
        response = client.get(f"/api/v1/sessions/{env.session_id}/report{suffix}")

    assert response.status_code == 200, response.text
    assert response.json()["generatedBy"]["scorerPolicyVersion"] == version
    assert response.json()["comparisonKey"]["scorerPolicyVersion"] == version
    assert len(env.adapter.calls) == 2


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("target", ["policy", "rubric", "prompt", "judge_model"])
def test_published_report_read_rejects_synchronized_identity_drift(
    dispatch_env, provider, suffix, target
):
    env = dispatch_env("judge", provider=provider, claim=False)
    report_job_id = _publish_report(env)
    with _report_client(env) as client:
        path = f"/api/v1/sessions/{env.session_id}/report{suffix}"
        before = client.get(path)
        assert before.status_code == 200, before.text
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            release = session.get(Release, snapshot.release_id)
            report = session.execute(select(Report)).scalar_one()
            original_report = (report.comparison_key, report.overall_score, report.published_at)
            original_revision = session.get(TrainingSession, env.session_id).revision
            original_digest = release.digest
            if target == "policy":
                original = (snapshot.scorer_policy_version, deepcopy(release.scorer_policy))
                snapshot.scorer_policy_version = release.scorer_policy_version = "99.0.0"
                release.scorer_policy = {**release.scorer_policy, "policyVersion": "99.0.0"}
            elif target == "judge_model":
                row = session.execute(
                    select(AssessmentSample).where(AssessmentSample.slot == "primary")
                ).scalar_one()
                original = row.judge_model_id
                row.judge_model_id = "synthetic-private-judge-drift"
            else:
                row = _content_row(session, env, target)
                original = row.version
                row.version = 99 if target == "rubric" else "99.0.0"
            session.flush()
            release.digest = digest_of(release_pack_from_db(session, release.id))
            session.commit()

        response = client.get(path)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "REPORT_NOT_READY"
        assert response.json()["retryable"] is False
        assert "99.0.0" not in response.text
        assert "synthetic-private-judge-drift" not in response.text
        assert "sha256:" not in response.text
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            release = session.get(Release, snapshot.release_id)
            assert digest_of(release_pack_from_db(session, release.id)) == release.digest
            assert snapshot.scorer_policy_version == release.scorer_policy_version
            report = session.execute(select(Report)).scalar_one()
            assert report.status == "published"
            assert (report.comparison_key, report.overall_score, report.published_at) == original_report
            training = session.get(TrainingSession, env.session_id)
            assert training.state == SessionState.REPORT_READY
            assert training.revision == original_revision
            assert len(session.execute(select(AssessmentSample)).scalars().all()) == 2
            assert len(session.execute(select(Job)).scalars().all()) == 3
            if target == "policy":
                snapshot.scorer_policy_version = release.scorer_policy_version = original[0]
                release.scorer_policy = original[1]
            elif target == "judge_model":
                row = session.execute(
                    select(AssessmentSample).where(AssessmentSample.slot == "primary")
                ).scalar_one()
                row.judge_model_id = original
            else:
                _content_row(session, env, target).version = original
            release.digest = original_digest
            session.commit()
        restored = client.get(path)

    assert restored.status_code == 200, restored.text
    original_payload, restored_payload = before.json(), restored.json()
    if suffix:
        original_payload["export"].pop("exportedAt")
        restored_payload["export"].pop("exportedAt")
    assert restored_payload == original_payload
    assert len(env.adapter.calls) == 2
    assert _report_worker(env).run_once() == 0
    assert env.queue.get(report_job_id).state == "succeeded"


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("kind,field,value", [
    ("role", "stance", "synthetic-private-content-drift"),
    ("scenario", "title", "synthetic-private-content-drift"),
    ("scenario", "goal", "synthetic-private-content-drift"),
    ("scenario", "end_rules", {"maxCompletedTurns": 1}),
    ("rubric", "dimensions", None),
    ("prompt", "actor", {"system": "synthetic-private-content-drift"}),
    ("prompt", "judge", {"system": "synthetic-private-content-drift"}),
    ("policy", "scorer_policy", None),
])
def test_published_report_read_rejects_synchronized_content_drift(
    dispatch_env, provider, suffix, kind, field, value
):
    env = dispatch_env("judge", provider=provider, claim=False)
    report_job_id = _publish_report(env)
    with _report_client(env) as client:
        path = f"/api/v1/sessions/{env.session_id}/report{suffix}"
        before = client.get(path)
        assert before.status_code == 200, before.text
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            release = session.get(Release, snapshot.release_id)
            original_pack = release_pack_from_db(session, release.id)
            original_digest = release.digest
            original_answer_digest = snapshot.content_digest
            report = session.execute(select(Report)).scalar_one()
            original_report = (report.comparison_key, report.overall_score, report.published_at)
            original_revision = session.get(TrainingSession, env.session_id).revision
            original_jobs = set(session.execute(select(Job.id)).scalars())
            original_samples = set(session.execute(select(AssessmentSample.id)).scalars())
            row = _content_row(session, env, kind)
            original = deepcopy(getattr(row, field))
            if kind == "rubric":
                value = deepcopy(original)
                value[0]["behaviors"][0]["weight"] = 99
            elif kind == "policy":
                value = {**original, "sampling": {**original["sampling"], "agreementTolerance": 99}}
            setattr(row, field, value)
            session.flush()
            changed_pack = release_pack_from_db(session, release.id)
            assert changed_pack.scorer_policy_version == original_pack.scorer_policy_version
            assert changed_pack.rubric_version == original_pack.rubric_version
            assert changed_pack.prompt_version == original_pack.prompt_version
            assert changed_pack.provider_profile == original_pack.provider_profile
            release.digest = digest_of(changed_pack)
            assert release.digest != original_digest
            session.commit()

        response = client.get(path)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "REPORT_NOT_READY"
        assert response.json()["retryable"] is False
        assert "synthetic-private-content-drift" not in response.text
        assert "sha256:" not in response.text
        with env.factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
            release = session.get(Release, snapshot.release_id)
            assert digest_of(release_pack_from_db(session, release.id)) == release.digest
            assert snapshot.content_digest == original_answer_digest
            report = session.execute(select(Report)).scalar_one()
            assert report.status == "published"
            assert (report.comparison_key, report.overall_score, report.published_at) == original_report
            training = session.get(TrainingSession, env.session_id)
            assert training.state == SessionState.REPORT_READY
            assert training.revision == original_revision
            assert set(session.execute(select(Job.id)).scalars()) == original_jobs
            assert set(session.execute(select(AssessmentSample.id)).scalars()) == original_samples
            setattr(_content_row(session, env, kind), field, original)
            release.digest = original_digest
            session.commit()
        restored = client.get(path)

    assert restored.status_code == 200, restored.text
    original_payload, restored_payload = before.json(), restored.json()
    if suffix:
        original_payload["export"].pop("exportedAt")
        restored_payload["export"].pop("exportedAt")
    assert restored_payload == original_payload
    assert len(env.adapter.calls) == 2
    assert _report_worker(env).run_once() == 0
    assert env.queue.get(report_job_id).state == "succeeded"


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("suffix", ["", "/export"])
def test_published_report_read_accepts_original_nondefault_identity(dispatch_env, provider, suffix):
    def prepare_release(session, release):
        release.scorer_policy_version = "9.8.7"
        release.scorer_policy = {**release.scorer_policy, "policyVersion": "9.8.7"}
        session.get(RubricVersion, release.rubric_version_id).version = 99
        session.get(PromptVersion, release.prompt_version_id).version = "9.8.7"

    env = dispatch_env("judge", provider=provider, claim=False, prepare_release=prepare_release)
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        original_answer_digest = snapshot.content_digest
        original_release_digest = snapshot.release_content_digest
        assert original_release_digest == digest_of(release_pack_from_db(session, snapshot.release_id))
    _publish_report(env)
    with env.factory() as session:
        original_key = session.execute(select(Report)).scalar_one().comparison_key

    with _report_client(env) as client:
        response = client.get(f"/api/v1/sessions/{env.session_id}/report{suffix}")

    assert response.status_code == 200, response.text
    comparison = response.json()["comparisonKey"]
    assert comparison["scorerPolicyVersion"] == "9.8.7"
    assert comparison["rubricVersion"] == 99
    assert comparison["promptVersion"] == "9.8.7"
    with env.factory() as session:
        assert session.execute(select(Report)).scalar_one().comparison_key == original_key
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        assert snapshot.content_digest == original_answer_digest
        assert snapshot.release_content_digest == original_release_digest
    assert len(env.adapter.calls) == 2


@pytest.mark.parametrize("provider", ["mock", "synthetic-test"])
@pytest.mark.parametrize("suffix", ["", "/export"])
def test_published_report_read_rejects_legacy_version_only_identity(
    dispatch_env, provider, suffix
):
    env = dispatch_env("judge", provider=provider, claim=False)
    report_job_id = _publish_report(env)
    with _report_client(env) as client:
        path = f"/api/v1/sessions/{env.session_id}/report{suffix}"
        before = client.get(path)
        assert before.status_code == 200, before.text
        comparison = before.json()["comparisonKey"]
        # 独立复刻旧算法，不从当前内容倒填无法证明的历史身份。
        identity = json.dumps(comparison, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
        legacy_key = f"{comparison['comparisonGroup']}|{hashlib.sha256(identity.encode('utf-8')).hexdigest()}"
        with env.factory() as session:
            report = session.execute(select(Report)).scalar_one()
            original_report = (report.comparison_key, report.overall_score, report.published_at)
            assert report.comparison_key != legacy_key
            assert len(report.comparison_key) <= 128
            report.comparison_key = legacy_key
            original_revision = session.get(TrainingSession, env.session_id).revision
            original_jobs = set(session.execute(select(Job.id)).scalars())
            original_samples = set(session.execute(select(AssessmentSample.id)).scalars())
            original_answer_digest = session.execute(select(AssessmentSnapshot)).scalar_one().content_digest
            session.commit()

        response = client.get(path)

        assert response.status_code == 409, response.text
        assert response.json()["code"] == "REPORT_NOT_READY"
        assert response.json()["retryable"] is False
        assert legacy_key not in response.text
        assert "sha256:" not in response.text
        with env.factory() as session:
            report = session.execute(select(Report)).scalar_one()
            assert report.status == "published"
            assert report.comparison_key == legacy_key
            assert (report.overall_score, report.published_at) == original_report[1:]
            training = session.get(TrainingSession, env.session_id)
            assert training.state == SessionState.REPORT_READY
            assert training.revision == original_revision
            assert set(session.execute(select(Job.id)).scalars()) == original_jobs
            assert set(session.execute(select(AssessmentSample.id)).scalars()) == original_samples
            assert session.execute(select(AssessmentSnapshot)).scalar_one().content_digest == original_answer_digest
            report.comparison_key = original_report[0]
            session.commit()
        restored = client.get(path)

    assert restored.status_code == 200, restored.text
    original_payload, restored_payload = before.json(), restored.json()
    if suffix:
        original_payload["export"].pop("exportedAt")
        restored_payload["export"].pop("exportedAt")
    assert restored_payload == original_payload
    assert len(env.adapter.calls) == 2
    assert _report_worker(env).run_once() == 0
    assert env.queue.get(report_job_id).state == "succeeded"


@pytest.mark.parametrize("suffix", ["", "/export"])
@pytest.mark.parametrize("comparison_key", [None, "", "not-an-identity", "other|" + "0" * 64])
def test_published_report_read_requires_frozen_comparison_key(
    dispatch_env, suffix, comparison_key
):
    env = dispatch_env("judge", claim=False)
    _publish_report(env)
    with env.factory() as session:
        report = session.execute(select(Report)).scalar_one()
        report.comparison_key = comparison_key
        session.commit()

    with _report_client(env) as client:
        response = client.get(f"/api/v1/sessions/{env.session_id}/report{suffix}")

    assert response.status_code == 409, response.text
    assert response.json()["code"] == "REPORT_NOT_READY"
    assert response.json()["retryable"] is False
    assert len(env.adapter.calls) == 2
    with env.factory() as session:
        report = session.execute(select(Report)).scalar_one()
        assert report.status == "published"
        assert report.comparison_key == comparison_key
        assert len(session.execute(select(Job)).scalars().all()) == 3


def _judge_worker(env):
    return Worker(
        Settings.from_env({"PLATFORM_WORKER_HEARTBEAT_SECONDS": "3600"}),
        queue=env.queue,
        handlers={JudgeScoreHandler.job_type: env.handler},
        clock=env.clock,
    )


def _assert_consent_score_failed(env):
    job = env.queue.get(env.job_id)
    assert job.state == "dead"
    assert job.attempts == 1
    assert job.last_error_code == "consent_required"
    assert job.lease_token is None
    assert job.lease_until is None
    assert job.finished_at is not None
    assert job.result is None
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.SCORE_FAILED
        assert training.revision == 2
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
        assert session.execute(select(Utterance.text)).scalars().all() == [ANSWER]
    env.clock.advance(61)
    assert env.queue.reap_expired_leases() == 0
    assert env.queue.claim([JudgeScoreHandler.job_type], "no-auto-retry") == []


@pytest.mark.parametrize("case", [
    "missing_training", "missing_egress", "wrong_purpose",
    "revoked_training", "revoked_egress", "obsolete_training", "obsolete_egress",
    "latest_obsolete_training", "latest_obsolete_egress",
])
def test_worker_terminalizes_queued_judge_consent_denial(dispatch_env, case):
    env = dispatch_env("judge", claim=False)
    _authorize(env, case)
    worker = _judge_worker(env)

    assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert worker.failed == 1
    assert worker.skipped == 0
    _assert_consent_score_failed(env)
    assert worker.run_once() == 0


@pytest.mark.parametrize("outcome", ["success", "timeout", "timeout_exhausted", "output_unparsable"])
@pytest.mark.parametrize("purpose_label", ["training", "egress"])
@pytest.mark.parametrize("change", ["revoke", "regrant", "obsolete"])
def test_worker_terminalizes_inflight_judge_consent_denial(
    dispatch_env, monkeypatch, outcome, purpose_label, change
):
    env = dispatch_env("judge", outcome, claim=False)
    _authorize(env)

    def invalidate():
        with env.factory() as session:
            principal = session.get(Principal, env.principal_id)
            purpose = "training_notice" if purpose_label == "training" else env.egress
            if change in {"revoke", "regrant"}:
                _event(session, principal, purpose, granted=False)
            if change == "regrant":
                _event(session, principal, purpose)
            elif change == "obsolete":
                _event(session, principal, purpose, version="0.9.0")
            session.commit()

    _during_call(env, monkeypatch, invalidate)
    worker = _judge_worker(env)
    assert worker.run_once() == 1

    assert len(env.adapter.calls) == 1
    assert worker.failed == 1
    _assert_consent_score_failed(env)
    assert worker.run_once() == 0


def test_worker_consent_denial_revokes_pending_and_leased_score_siblings(dispatch_env):
    env = dispatch_env("judge", claim=False)
    with env.factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        sibling, _ = env.queue.enqueue(session, EnqueueRequest(
            JudgeScoreHandler.job_type,
            f"snapshot:{snapshot.id}:resample",
            payload={"snapshotId": str(snapshot.id), "slot": "resample"},
            run_after=NOW + timedelta(days=1),
            target_kind="training_session",
            target_id=env.session_id,
        ))
        report_job, _ = env.queue.enqueue(session, EnqueueRequest(
            "assessment.report_build",
            f"snapshot:{snapshot.id}",
            payload={"snapshotId": str(snapshot.id)},
            target_kind="training_session",
            target_id=env.session_id,
        ))
        session.commit()
        sibling_id, report_job_id = sibling.id, report_job.id
    leased_report = env.queue.claim(["assessment.report_build"], "old-report")[0]
    worker = _judge_worker(env)

    assert worker.run_once() == 1

    _assert_consent_score_failed(env)
    for job_id in (sibling_id, report_job_id):
        job = env.queue.get(job_id)
        assert job.state == "cancelled"
        assert job.lease_token is None
        assert job.lease_until is None
    with pytest.raises(LeaseLostError):
        env.queue.complete(report_job_id, leased_report.lease_token, result={"late": True})


def test_worker_consent_denial_leaves_other_session_jobs_untouched(dispatch_env):
    env = dispatch_env("judge", claim=False)
    other = dispatch_env("judge", claim=False)
    with env.factory() as session:
        other_training = session.get(TrainingSession, other.session_id)
        other_training.principal_id = env.principal_id
        other_snapshot = session.execute(
            select(AssessmentSnapshot).where(AssessmentSnapshot.session_id == other.session_id)
        ).scalar_one()
        other_snapshot.principal_id = env.principal_id
        session.get(Job, other.job_id).run_after = NOW + timedelta(days=1)
        session.commit()
    worker = _judge_worker(env)

    assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert other.adapter.calls == []
    rejected = env.queue.get(env.job_id)
    assert rejected.state == "dead"
    assert rejected.last_error_code == "consent_required"
    untouched = env.queue.get(other.job_id)
    assert untouched.state == "pending"
    assert untouched.attempts == 0
    assert untouched.last_error_code is None
    assert worker.run_once() == 0
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.SCORE_FAILED
        assert training.revision == 2
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
        other_training = session.get(TrainingSession, other.session_id)
        assert other_training.state == SessionState.SUBMITTED
        assert other_training.revision == 1


def test_worker_regrant_before_failure_commit_does_not_resume_old_request(
    dispatch_env, monkeypatch
):
    env = dispatch_env("judge", claim=False)
    original_fail = env.queue.fail

    def regrant_before_failure(*args, **kwargs):
        _authorize(env)
        return original_fail(*args, **kwargs)

    monkeypatch.setattr(env.queue, "fail", regrant_before_failure)
    worker = _judge_worker(env)

    assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert worker.failed == 1
    assert worker.skipped == 0
    _assert_consent_score_failed(env)
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert require_dispatch_consent(session, training, "synthetic-test") is not None
    assert worker.run_once() == 0


@pytest.mark.parametrize("when", ["queued", "inflight"])
def test_worker_reauthorization_requires_explicit_score_retry(dispatch_env, monkeypatch, when):
    from career_sim.errors import ErrorCode
    from career_sim.usecases.training import TrainingError, retry_score
    from career_sim.worker.handlers import ReportBuildHandler

    env = dispatch_env("judge", claim=False)
    _authorize(env)

    def revoke():
        with env.factory() as session:
            _event(session, session.get(Principal, env.principal_id), env.egress, granted=False)
            session.commit()

    if when == "queued":
        revoke()
    old_contexts = []

    def record_context(ctx):
        old_contexts.append(ctx)
        return env.handler(ctx)

    worker = _judge_worker(env)
    worker.register(JudgeScoreHandler.job_type, record_context)
    with monkeypatch.context() as call_patch:
        if when == "inflight":
            _during_call(env, call_patch, revoke)
        assert worker.run_once() == 1
    old = old_contexts[0]
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        with pytest.raises(TrainingError) as too_soon:
            retry_score(session, training=training, now=env.clock.now(), queue=env.queue)
        assert too_soon.value.code == ErrorCode.SCORE_RETRY_TOO_SOON
    _assert_consent_score_failed(env)
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        with pytest.raises(TrainingError) as rejected:
            retry_score(session, training=training, now=env.clock.now(), queue=env.queue)
        assert rejected.value.code == ErrorCode.CONSENT_REQUIRED

    _authorize(env)
    assert worker.run_once() == 0
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        result = retry_score(session, training=training, now=env.clock.now(), queue=env.queue)
        assert result.snapshot_id == snapshot.id
        session.commit()
        fresh_jobs = session.execute(select(Job).where(Job.state == "pending")).scalars().all()
        assert len(fresh_jobs) == 2
        assert env.job_id not in {job.id for job in fresh_jobs}
        primary = next(job for job in fresh_jobs if job.payload["slot"] == "primary")
        assert primary.logical_key == old.job.logical_key
        assert primary.generation == old.job.generation + 1
        assert session.execute(select(AssessmentSample.id)).first() is None
    with pytest.raises(LeaseLostError):
        env.handler(old)

    worker.register(JudgeScoreHandler.job_type, env.handler)
    worker.register("assessment.report_build", ReportBuildHandler(env.factory, clock=env.clock))
    assert worker.run_once(batch=1) == 1
    assert worker.run_once(batch=1) == 1
    assert worker.run_once(batch=1) == 1
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == (3 if when == "inflight" else 2)
    with pytest.raises(LeaseLostError):
        env.queue.complete(old.job_id, old.lease_token, result={"late": True})
    with pytest.raises(LeaseLostError):
        env.queue.fail(old.job_id, old.lease_token, error_code="late_failure", retryable=False)
    assert env.queue.get(env.job_id).state == "dead"
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == SessionState.REPORT_READY
        assert session.execute(select(AssessmentSnapshot.id)).scalars().all() == [result.snapshot_id]
        samples = session.execute(select(AssessmentSample)).scalars().all()
        assert {sample.slot for sample in samples} == {"primary", "resample"}
        assert all(sample.status == "succeeded" for sample in samples)
        assert all(sample.request_key != f"{old.job_type}:{old.job.logical_key}:g1" for sample in samples)
        assert len(session.execute(select(Report.id)).scalars().all()) == 1


def test_worker_preserves_actual_lease_loss_during_consent_change(dispatch_env, monkeypatch):
    env = dispatch_env("judge", claim=False)
    _authorize(env)

    def cancel_and_revoke():
        assert env.queue.cancel(JudgeScoreHandler.job_type) == 1
        with env.factory() as session:
            _event(session, session.get(Principal, env.principal_id), env.egress, granted=False)
            session.commit()

    _during_call(env, monkeypatch, cancel_and_revoke)
    worker = _judge_worker(env)
    assert worker.run_once() == 1

    assert worker.skipped == 1
    assert worker.failed == 0
    assert env.queue.get(env.job_id).state == "cancelled"
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SUBMITTED
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None


@pytest.mark.parametrize("outcome", ["success", "timeout"])
def test_worker_notice_upgrade_rejects_inflight_judge_result(dispatch_env, monkeypatch, outcome):
    from career_sim.usecases import identity

    env = dispatch_env("judge", outcome, claim=False)
    _authorize(env)
    _during_call(env, monkeypatch, lambda: monkeypatch.setattr(identity, "NOTICE_VERSION", "2.0.0"))
    worker = _judge_worker(env)

    assert worker.run_once() == 1

    assert len(env.adapter.calls) == 1
    assert worker.failed == 1
    _assert_consent_score_failed(env)


@pytest.mark.parametrize("lease_change", ["cancel", "expire"])
def test_worker_consent_failure_rechecks_lease_before_terminalizing(
    dispatch_env, monkeypatch, lease_change
):
    env = dispatch_env("judge", claim=False)
    worker = _judge_worker(env)
    original_fail = env.queue.fail

    def lose_lease(*args, **kwargs):
        if lease_change == "cancel":
            assert env.queue.cancel(JudgeScoreHandler.job_type) == 1
        else:
            env.clock.advance(worker.settings.worker_lease_seconds + 1)
        return original_fail(*args, **kwargs)

    with monkeypatch.context() as fail_patch:
        fail_patch.setattr(env.queue, "fail", lose_lease)
        assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert worker.skipped == 1
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).state == SessionState.SUBMITTED
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
    if lease_change == "cancel":
        assert env.queue.get(env.job_id).state == "cancelled"
        assert env.queue.reap_expired_leases() == 0
        assert worker.run_once() == 0
    else:
        assert env.queue.get(env.job_id).state == "leased"
        assert env.queue.reap_expired_leases() == 1
        assert worker.run_once() == 1
        assert env.queue.get(env.job_id).state == "dead"
        assert env.queue.get(env.job_id).attempts == 2
        with env.factory() as session:
            assert session.get(TrainingSession, env.session_id).state == SessionState.SCORE_FAILED


def _asr_worker(env):
    return Worker(
        Settings.from_env({"PLATFORM_WORKER_HEARTBEAT_SECONDS": "3600"}),
        queue=env.queue,
        handlers={AsrTranscribeHandler.job_type: env.handler},
        clock=env.clock,
    )


def _assert_consent_asr_failed(env):
    from career_sim.usecases.training import turn_detail

    job = env.queue.get(env.job_id)
    assert job.state == "dead"
    assert job.attempts == 1
    assert job.last_error_code == "consent_required"
    assert job.lease_token is None
    assert job.lease_until is None
    assert job.finished_at is not None
    assert job.result is None
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        assert training.state == SessionState.OPEN
        assert training.revision == 2
        assert turn.state == TurnState.FAILED
        # 既有契约没有授权类 TurnFailureCode，不能伪装为 ASR 超时。
        assert turn.failure_code is None
        assert "授权" in turn.failure_detail
        assert turn.role_mode is None
        assert turn.completed_at is None
        assert session.execute(select(Utterance.id)).first() is None
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
        audio = session.execute(select(AudioStaging)).scalar_one()
        assert audio.status == AudioStagingStatus.REGISTERED
        assert audio.ttl_expires_at.replace(tzinfo=UTC) <= NOW
        purge_jobs = session.execute(
            select(Job.job_type).where(Job.state == "pending", Job.logical_key == f"turn:{env.turn_id}")
        ).scalars().all()
        assert purge_jobs == ["maintenance.purge_audio"]
        detail = turn_detail(session, training=training, turn=turn)
        assert detail["state"] == TurnState.FAILED
        assert "confirm_turn" in detail["allowedActions"]
        assert "discard_turn" in detail["allowedActions"]
        assert "failure" not in detail
    env.clock.advance(61)
    assert env.queue.reap_expired_leases() == 0
    assert env.queue.claim([AsrTranscribeHandler.job_type], "no-auto-asr-retry") == []


@pytest.mark.parametrize("case", [
    "missing_training", "missing_egress", "wrong_purpose",
    "revoked_training", "revoked_egress", "obsolete_training", "obsolete_egress",
    "latest_obsolete_training", "latest_obsolete_egress",
])
def test_worker_terminalizes_queued_asr_consent_denial(dispatch_env, case):
    env = dispatch_env("asr", claim=False, confirmed_answer=False)
    _authorize(env, case)
    worker = _asr_worker(env)

    assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert worker.failed == 1
    assert worker.skipped == 0
    _assert_consent_asr_failed(env)
    assert worker.run_once() == 0


@pytest.mark.parametrize("outcome", ["success", "asr_timeout", "asr_unrecognized", "empty"])
@pytest.mark.parametrize("purpose_label", ["training", "egress"])
@pytest.mark.parametrize("change", ["revoke", "regrant", "obsolete"])
def test_worker_terminalizes_inflight_asr_consent_denial(
    dispatch_env, monkeypatch, outcome, purpose_label, change
):
    env = dispatch_env("asr", outcome, claim=False, confirmed_answer=False)
    _authorize(env)

    def invalidate():
        with env.factory() as session:
            principal = session.get(Principal, env.principal_id)
            purpose = "training_notice" if purpose_label == "training" else env.egress
            if change in {"revoke", "regrant"}:
                _event(session, principal, purpose, granted=False)
            if change == "regrant":
                _event(session, principal, purpose)
            elif change == "obsolete":
                _event(session, principal, purpose, version="0.9.0")
            session.commit()

    _during_call(env, monkeypatch, invalidate)
    worker = _asr_worker(env)
    assert worker.run_once() == 1

    assert len(env.adapter.calls) == 1
    assert worker.failed == 1
    assert worker.skipped == 0
    _assert_consent_asr_failed(env)
    assert worker.run_once() == 0


@pytest.mark.parametrize("outcome", ["success", "asr_timeout"])
def test_worker_notice_upgrade_rejects_inflight_asr_result(dispatch_env, monkeypatch, outcome):
    from career_sim.usecases import identity

    env = dispatch_env("asr", outcome, claim=False, confirmed_answer=False)
    _authorize(env)
    _during_call(env, monkeypatch, lambda: monkeypatch.setattr(identity, "NOTICE_VERSION", "2.0.0"))
    worker = _asr_worker(env)

    assert worker.run_once() == 1

    assert len(env.adapter.calls) == 1
    assert worker.failed == 1
    _assert_consent_asr_failed(env)


def test_worker_asr_regrant_before_failure_commit_does_not_resume_old_request(
    dispatch_env, monkeypatch
):
    env = dispatch_env("asr", claim=False, confirmed_answer=False)
    original_fail = env.queue.fail

    def regrant_before_failure(*args, **kwargs):
        _authorize(env)
        return original_fail(*args, **kwargs)

    monkeypatch.setattr(env.queue, "fail", regrant_before_failure)
    worker = _asr_worker(env)

    assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert worker.failed == 1
    _assert_consent_asr_failed(env)
    assert worker.run_once() == 0


@pytest.mark.parametrize("when", ["queued", "inflight"])
def test_worker_asr_denial_requires_explicit_typed_recovery(dispatch_env, monkeypatch, when):
    from career_sim.errors import ErrorCode
    from career_sim.usecases.training import TrainingError, confirm_turn

    env = dispatch_env("asr", claim=False, confirmed_answer=False)
    _authorize(env)
    # 恢复后的 Actor 也使用独立外发门禁，但适配器仍是本地替身。
    with env.factory() as session:
        release = session.get(Release, session.get(TrainingSession, env.session_id).release_id)
        release.provider_profile = {
            **release.provider_profile, "actor": {"provider": "synthetic-test"}
        }
        session.commit()

    def revoke():
        with env.factory() as session:
            _event(session, session.get(Principal, env.principal_id), env.egress, granted=False)
            session.commit()

    if when == "queued":
        revoke()
    old_contexts = []

    def record_context(ctx):
        old_contexts.append(ctx)
        return env.handler(ctx)

    worker = _asr_worker(env)
    worker.register(AsrTranscribeHandler.job_type, record_context)
    with monkeypatch.context() as call_patch:
        if when == "inflight":
            _during_call(env, call_patch, revoke)
        assert worker.run_once() == 1
    old = old_contexts[0]
    _assert_consent_asr_failed(env)

    _authorize(env)
    assert worker.run_once() == 0
    assert env.queue.get(env.job_id).state == "dead"
    with env.factory() as session:
        principal = session.get(Principal, env.principal_id)
        # 改用文字不恢复语音权限；另行取得文本外发同意。
        _event(session, principal, env.egress, granted=False)
        _event(session, principal, "text_egress")
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        confirm_turn(
            session, training=training, turn=turn, text=ANSWER,
            source="typed_recovery", now=env.clock.now(), queue=env.queue,
        )
        session.commit()
        assert training.revision == 3
        assert turn.state == TurnState.ROLE_PENDING
        assert turn.failure_code is None
        assert turn.failure_detail is None
        confirmed = session.execute(select(Utterance)).scalar_one()
        assert confirmed.kind == UtteranceKind.STUDENT_CONFIRMED
        assert confirmed.source == UtteranceSource.TYPED_RECOVERY
        assert confirmed.text == ANSWER
        fresh = session.execute(
            select(Job).where(Job.state == "pending", Job.job_type == ActorTurnHandler.job_type)
        ).scalar_one()
        assert fresh.id != env.job_id
        assert fresh.job_type == ActorTurnHandler.job_type
        assert fresh.payload["turnId"] == str(env.turn_id)
        assert fresh.logical_key == f"turn:{env.turn_id}"
        # 既有保护不能因恢复流程而允许覆盖确认作答。
        with pytest.raises(TrainingError) as duplicate:
            confirm_turn(
                session, training=training, turn=turn, text="不能覆盖原作答",
                source="typed_recovery", now=env.clock.now(), queue=env.queue,
            )
        assert duplicate.value.code == ErrorCode.TURN_NOT_CONFIRMABLE

    with pytest.raises(LeaseLostError):
        env.handler(old)
    with pytest.raises(LeaseLostError):
        env.queue.complete(old.job_id, old.lease_token, result={"late": True})
    with pytest.raises(LeaseLostError):
        env.queue.fail(old.job_id, old.lease_token, error_code="late", retryable=False)
    actor = MockActorProvider()
    worker.register(ActorTurnHandler.job_type, ActorTurnHandler(env.factory, actor, clock=env.clock))
    assert worker.run_once() == 1
    assert worker.run_once() == 0
    assert len(actor.calls) == 1
    assert len(env.adapter.calls) == (1 if when == "inflight" else 0)
    with env.factory() as session:
        assert session.get(Turn, env.turn_id).state == TurnState.COMPLETE
        assert session.get(TrainingSession, env.session_id).state == SessionState.OPEN
        assert session.execute(select(Utterance.text).where(
            Utterance.kind == UtteranceKind.STUDENT_CONFIRMED
        )).scalars().all() == [ANSWER]
        assert len(session.execute(select(Utterance.id)).scalars().all()) == 2
        assert env.queue.get(env.job_id).state == "dead"
        assert session.execute(select(AudioStaging.status)).scalar_one() == AudioStagingStatus.REGISTERED


@pytest.mark.parametrize("lease_change", ["cancel", "expire"])
def test_worker_asr_consent_failure_rechecks_lease_before_terminalizing(
    dispatch_env, monkeypatch, lease_change
):
    env = dispatch_env("asr", claim=False, confirmed_answer=False)
    worker = _asr_worker(env)
    original_fail = env.queue.fail

    def lose_lease(*args, **kwargs):
        if lease_change == "cancel":
            assert env.queue.cancel(AsrTranscribeHandler.job_type) == 1
        else:
            env.clock.advance(worker.settings.worker_lease_seconds + 1)
        return original_fail(*args, **kwargs)

    with monkeypatch.context() as fail_patch:
        fail_patch.setattr(env.queue, "fail", lose_lease)
        assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert worker.skipped == 1
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).revision == 1
        assert session.get(Turn, env.turn_id).state == TurnState.ASR_PENDING
        assert session.execute(select(Utterance.id)).first() is None
    if lease_change == "cancel":
        assert env.queue.get(env.job_id).state == "cancelled"
        assert env.queue.reap_expired_leases() == 0
        assert worker.run_once() == 0
    else:
        assert env.queue.get(env.job_id).state == "leased"
        assert env.queue.reap_expired_leases() == 1
        assert worker.run_once() == 1
        assert env.queue.get(env.job_id).state == "dead"
        assert env.queue.get(env.job_id).attempts == 2
        with env.factory() as session:
            assert session.get(Turn, env.turn_id).state == TurnState.FAILED
            assert session.get(TrainingSession, env.session_id).revision == 2


@pytest.mark.parametrize("change", ["disabled", "deleted", "submitted", "discarded", "complete"])
def test_worker_asr_consent_failure_preserves_concurrent_business_state(
    dispatch_env, monkeypatch, change
):
    env = dispatch_env("asr", claim=False, confirmed_answer=False)
    original_fail = env.queue.fail

    def change_before_failure(*args, **kwargs):
        with env.factory() as session:
            training = session.get(TrainingSession, env.session_id)
            turn = session.get(Turn, env.turn_id)
            if change == "disabled":
                session.get(Principal, env.principal_id).disabled_at = NOW
            elif change == "deleted":
                training.deleted_at = NOW
                training.state = SessionState.DELETING
            elif change == "submitted":
                training.state = SessionState.SUBMITTED
            else:
                turn.state = TurnState.DISCARDED if change == "discarded" else TurnState.COMPLETE
            session.commit()
        return original_fail(*args, **kwargs)

    monkeypatch.setattr(env.queue, "fail", change_before_failure)
    worker = _asr_worker(env)
    assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert env.queue.get(env.job_id).state == "dead"
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        assert training.revision == 1
        assert training.state == {
            "deleted": SessionState.DELETING, "submitted": SessionState.SUBMITTED,
        }.get(change, SessionState.OPEN)
        assert turn.state == {
            "discarded": TurnState.DISCARDED, "complete": TurnState.COMPLETE,
        }.get(change, TurnState.ASR_PENDING)
        assert turn.failure_code is None
        assert turn.failure_detail is None
        assert session.execute(select(Utterance.id)).first() is None


def test_worker_asr_consent_denial_leaves_same_principal_other_session_untouched(dispatch_env):
    env = dispatch_env("asr", claim=False, confirmed_answer=False)
    other = dispatch_env("asr", claim=False, confirmed_answer=False)
    with env.factory() as session:
        session.get(TrainingSession, other.session_id).principal_id = env.principal_id
        session.get(Job, other.job_id).run_after = NOW + timedelta(days=1)
        session.commit()
    worker = _asr_worker(env)

    assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert other.adapter.calls == []
    assert env.queue.get(env.job_id).state == "dead"
    untouched = env.queue.get(other.job_id)
    assert untouched.state == "pending"
    assert untouched.attempts == 0
    assert untouched.last_error_code is None
    assert worker.run_once() == 0
    with env.factory() as session:
        assert session.get(Turn, env.turn_id).state == TurnState.FAILED
        assert session.get(TrainingSession, env.session_id).revision == 2
        assert session.get(Turn, other.turn_id).state == TurnState.ASR_PENDING
        assert session.get(TrainingSession, other.session_id).revision == 1


@pytest.mark.parametrize("target", ["other_session", "invalid_uuid", "missing"])
def test_asr_consent_terminalization_does_not_mutate_unrelated_turn(dispatch_env, target):
    env = dispatch_env("asr", confirmed_answer=False)
    other = dispatch_env("asr", claim=False, confirmed_answer=False)
    with env.factory() as session:
        session.get(Job, env.job_id).payload = {
            "turnId": {"other_session": str(other.turn_id), "invalid_uuid": "not-a-uuid"}.get(target)
        }
        session.commit()

    env.queue.fail(env.job_id, env.ctx.lease_token, error_code="consent_required", retryable=False)

    assert env.queue.get(env.job_id).state == "dead"
    with env.factory() as session:
        for candidate in (env, other):
            assert session.get(Turn, candidate.turn_id).state == TurnState.ASR_PENDING
            assert session.get(TrainingSession, candidate.session_id).revision == 1


def test_worker_asr_consent_denial_can_be_explicitly_discarded(dispatch_env):
    from career_sim.usecases.training import discard_turn

    env = dispatch_env("asr", claim=False, confirmed_answer=False)
    worker = _asr_worker(env)
    assert worker.run_once() == 1
    _assert_consent_asr_failed(env)

    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        discard_turn(session, training=training, turn=turn, now=env.clock.now(), queue=env.queue)
        session.commit()
        assert turn.state == TurnState.DISCARDED
        assert training.revision == 3
        assert turn.failure_detail is None
        assert session.execute(select(Job.job_type).where(Job.state == "pending")).scalars().all() == [
            "maintenance.purge_audio"
        ]
    assert env.queue.get(env.job_id).state == "dead"
    assert worker.run_once() == 0
    assert env.adapter.calls == []


@pytest.mark.parametrize("kind", ["judge", "asr", "actor"])
def test_consent_failure_checks_expiry_after_waiting_for_business_lock(
    dispatch_env, monkeypatch, kind
):
    from career_sim.jobs.lease import WritebackRejection

    env = dispatch_env(kind)
    session_type = env.factory.class_
    original_get = session_type.get

    def wait_for_lock(session, entity, ident, **kwargs):
        result = original_get(session, entity, ident, **kwargs)
        if entity is Principal and kwargs.get("with_for_update"):
            env.clock.advance(61)
        return result

    with monkeypatch.context() as lock_patch:
        lock_patch.setattr(session_type, "get", wait_for_lock)
        with pytest.raises(LeaseLostError) as expired:
            env.queue.fail(
                env.job_id, env.ctx.lease_token, error_code="consent_required", retryable=False
            )
    assert expired.value.reason == WritebackRejection.LEASE_EXPIRED
    assert env.queue.get(env.job_id).state == "leased"
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).revision == 1
        assert session.get(Turn, env.turn_id).state == env.initial_state


@pytest.mark.parametrize("lease_change", ["cancel", "expire"])
def test_worker_asr_actual_lease_loss_takes_precedence_over_consent_change(
    dispatch_env, monkeypatch, lease_change
):
    env = dispatch_env("asr", claim=False, confirmed_answer=False)
    _authorize(env)
    worker = _asr_worker(env)

    def invalidate():
        if lease_change == "cancel":
            assert env.queue.cancel(AsrTranscribeHandler.job_type) == 1
        else:
            env.clock.advance(worker.settings.worker_lease_seconds + 1)
        with env.factory() as session:
            _event(session, session.get(Principal, env.principal_id), env.egress, granted=False)
            session.commit()

    _during_call(env, monkeypatch, invalidate)
    assert worker.run_once() == 1
    assert worker.skipped == 1
    assert worker.failed == 0
    assert len(env.adapter.calls) == 1
    with env.factory() as session:
        assert session.get(Turn, env.turn_id).state == TurnState.ASR_PENDING
        assert session.get(TrainingSession, env.session_id).revision == 1
        assert session.execute(select(Utterance.id)).first() is None
    assert env.queue.get(env.job_id).state == ("cancelled" if lease_change == "cancel" else "leased")


def _actor_worker(env):
    return Worker(
        Settings.from_env({"PLATFORM_WORKER_HEARTBEAT_SECONDS": "3600"}),
        queue=env.queue,
        handlers={ActorTurnHandler.job_type: env.handler},
        clock=env.clock,
    )


def _assert_consent_actor_failed(env):
    from career_sim.usecases.training import turn_detail

    job = env.queue.get(env.job_id)
    assert job.state == "dead"
    assert job.attempts == 1
    assert job.last_error_code == "consent_required"
    assert job.lease_token is None
    assert job.lease_until is None
    assert job.finished_at is not None
    assert job.result is None
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        assert training.state == SessionState.OPEN
        assert training.revision == 2
        assert turn.state == TurnState.FAILED
        assert turn.failure_code is None
        assert "授权" in turn.failure_detail
        assert turn.role_mode is None
        assert turn.completed_at is None
        assert session.execute(select(Utterance.text)).scalars().all() == [ANSWER]
        assert session.execute(select(AssessmentSample.id)).first() is None
        assert session.execute(select(Report.id)).first() is None
        detail = turn_detail(session, training=training, turn=turn)
        assert "confirm_turn" in detail["allowedActions"]
        assert "failure" not in detail
    env.clock.advance(61)
    assert env.queue.reap_expired_leases() == 0
    assert env.queue.claim([ActorTurnHandler.job_type], "no-auto-actor-retry") == []


@pytest.mark.parametrize("case", [
    "missing_training", "missing_egress", "wrong_purpose",
    "revoked_training", "revoked_egress", "obsolete_training", "obsolete_egress",
    "latest_obsolete_training", "latest_obsolete_egress",
])
def test_worker_terminalizes_queued_actor_consent_denial(dispatch_env, case):
    env = dispatch_env("actor", claim=False)
    _authorize(env, case)
    worker = _actor_worker(env)

    assert worker.run_once() == 1

    assert env.adapter.calls == []
    assert worker.failed == 1
    assert worker.skipped == 0
    _assert_consent_actor_failed(env)
    assert worker.run_once() == 0


@pytest.mark.parametrize("outcome", [
    "success", "timeout", "invalid_output", "invalid_reply", "no_fallback",
])
@pytest.mark.parametrize("purpose_label", ["training", "egress"])
@pytest.mark.parametrize("change", ["revoke", "regrant", "obsolete", "notice_upgrade"])
def test_worker_terminalizes_inflight_actor_consent_denial(
    dispatch_env, monkeypatch, outcome, purpose_label, change
):
    from career_sim.usecases import identity

    env = dispatch_env("actor", outcome, claim=False)
    _authorize(env)

    def invalidate():
        if change == "notice_upgrade":
            monkeypatch.setattr(identity, "NOTICE_VERSION", "2.0.0")
            return
        with env.factory() as session:
            principal = session.get(Principal, env.principal_id)
            purpose = "training_notice" if purpose_label == "training" else env.egress
            if change in {"revoke", "regrant"}:
                _event(session, principal, purpose, granted=False)
            if change == "regrant":
                _event(session, principal, purpose)
            elif change == "obsolete":
                _event(session, principal, purpose, version="0.9.0")
            session.commit()

    _during_call(env, monkeypatch, invalidate)
    worker = _actor_worker(env)
    assert worker.run_once() == 1

    assert len(env.adapter.calls) == 1
    assert worker.failed == 1
    assert worker.skipped == 0
    _assert_consent_actor_failed(env)
    assert worker.run_once() == 0


def _answer_snapshot(env):
    with env.factory() as session:
        answer = session.execute(select(Utterance).where(
            Utterance.turn_id == env.turn_id,
            Utterance.kind == UtteranceKind.STUDENT_CONFIRMED,
        )).scalar_one()
        return {column.name: getattr(answer, column.name) for column in Utterance.__table__.columns}


@pytest.mark.parametrize("when", ["queued", "inflight"])
def test_worker_actor_denial_requires_explicit_original_answer_retry(
    dispatch_env, monkeypatch, when
):
    from career_sim.errors import ErrorCode
    from career_sim.usecases.release_content import confirmed_answers
    from career_sim.usecases.training import TrainingError, confirm_turn

    env = dispatch_env("actor", claim=False)
    _authorize(env)
    original_answer = _answer_snapshot(env)

    def revoke():
        with env.factory() as session:
            _event(session, session.get(Principal, env.principal_id), env.egress, granted=False)
            session.commit()

    if when == "queued":
        revoke()
    contexts = []

    def record_context(ctx):
        contexts.append(ctx)
        return env.handler(ctx)

    worker = _actor_worker(env)
    worker.register(ActorTurnHandler.job_type, record_context)
    with monkeypatch.context() as call_patch:
        if when == "inflight":
            _during_call(env, call_patch, revoke)
        assert worker.run_once() == 1
    old = contexts[0]
    _assert_consent_actor_failed(env)
    with env.factory() as session:
        with pytest.raises(TrainingError) as rejected:
            confirm_turn(
                session, training=session.get(TrainingSession, env.session_id),
                turn=session.get(Turn, env.turn_id), text=ANSWER,
                source="typed_recovery", now=env.clock.now(), queue=env.queue,
            )
        assert rejected.value.code == ErrorCode.CONSENT_REQUIRED
        assert session.get(Turn, env.turn_id).state == TurnState.FAILED
        assert session.get(TrainingSession, env.session_id).revision == 2
        assert session.execute(select(Job.id)).scalars().all() == [env.job_id]

    _authorize(env)
    assert worker.run_once() == 0
    assert _answer_snapshot(env) == original_answer
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        original_confirmed_at = turn.confirmed_at
        confirm_turn(
            session, training=training, turn=turn, text=ANSWER,
            source="typed_recovery", now=env.clock.now(), queue=env.queue,
        )
        session.commit()
        assert turn.state == TurnState.ROLE_PENDING
        assert turn.confirmed_at == original_confirmed_at
        assert turn.failure_detail is None
        assert turn.failure_code is None
        assert training.revision == 3
        fresh = session.execute(select(Job).where(Job.state == "pending")).scalar_one()
        assert fresh.id != env.job_id
        assert fresh.logical_key == old.job.logical_key
        assert fresh.generation == old.job.generation + 1
        assert fresh.payload == {"turnId": str(env.turn_id), "sessionId": str(env.session_id)}
        with pytest.raises(TrainingError) as duplicate:
            confirm_turn(
                session, training=training, turn=turn, text=ANSWER,
                source="typed_recovery", now=env.clock.now(), queue=env.queue,
            )
        assert duplicate.value.code == ErrorCode.TURN_NOT_CONFIRMABLE

    assert _answer_snapshot(env) == original_answer
    with pytest.raises(LeaseLostError):
        env.handler(old)
    with pytest.raises(LeaseLostError):
        env.queue.complete(old.job_id, old.lease_token, result={"late": True})
    with pytest.raises(LeaseLostError):
        env.queue.fail(old.job_id, old.lease_token, error_code="late", retryable=False)
    worker.register(ActorTurnHandler.job_type, env.handler)
    assert worker.run_once() == 1
    assert worker.run_once() == 0
    assert len(env.adapter.calls) == (2 if when == "inflight" else 1)
    assert _answer_snapshot(env) == original_answer
    with env.factory() as session:
        assert session.get(Turn, env.turn_id).state == TurnState.COMPLETE
        assert len(confirmed_answers(session, env.session_id)) == 1
        assert len(session.execute(select(Utterance).where(
            Utterance.kind == UtteranceKind.ROLE_REPLY
        )).scalars().all()) == 1
        assert env.queue.get(env.job_id).state == "dead"
        assert env.queue.get(fresh.id).state == "succeeded"


@pytest.mark.parametrize("change", [
    "answer_changed", "source_changed", "technical_failure", "job_missing", "job_succeeded",
    "job_active", "latest_generation_active", "other_target", "other_pending_turn",
    "turn_complete", "turn_discarded", "session_submitted", "session_deleted",
    "obsolete_training", "obsolete_egress", "other_session_turn",
])
def test_actor_consent_retry_rejects_unsafe_recovery_without_mutation(dispatch_env, change):
    from career_sim.usecases.training import TrainingError, confirm_turn

    env = dispatch_env("actor", claim=False)
    worker = _actor_worker(env)
    assert worker.run_once() == 1
    _assert_consent_actor_failed(env)
    _authorize(env)
    original_answer = _answer_snapshot(env)
    text, source = ANSWER, "typed_recovery"
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        job = session.get(Job, env.job_id)
        if change == "answer_changed":
            text = "不能用新文字替换原确认作答"
        elif change == "source_changed":
            source = "corrected_asr"
        elif change == "technical_failure":
            job.last_error_code = "provider_timeout"
        elif change == "job_missing":
            session.delete(job)
        elif change == "job_succeeded":
            job.state = "succeeded"
        elif change == "job_active":
            job.state = "pending"
        elif change == "latest_generation_active":
            env.queue.enqueue_next_generation(session, EnqueueRequest(
                ActorTurnHandler.job_type, job.logical_key,
                target_kind="training_session", target_id=env.session_id,
            ))
        elif change == "other_target":
            job.target_id = None
        elif change == "other_pending_turn":
            session.add(Turn(
                session_id=training.id, ordinal=2, state=TurnState.ROLE_PENDING,
                modality=Modality.TEXT, phase_code=turn.phase_code,
                question_kind=TurnQuestionKind.OPENING, question_text="另一个合成轮次",
            ))
        elif change == "turn_complete":
            turn.state = TurnState.COMPLETE
        elif change == "turn_discarded":
            turn.state = TurnState.DISCARDED
        elif change == "session_submitted":
            training.state = SessionState.SUBMITTED
        elif change == "session_deleted":
            training.deleted_at = NOW
        elif change.startswith("obsolete_"):
            purpose = "training_notice" if change == "obsolete_training" else env.egress
            _event(session, session.get(Principal, env.principal_id), purpose, version="0.9.0")
        elif change == "other_session_turn":
            other = TrainingSession(
                principal_id=env.principal_id, release_id=training.release_id,
                state=SessionState.OPEN, revision=1, modality=Modality.TEXT,
                phase_code=training.phase_code, expires_at=NOW + timedelta(hours=1),
            )
            session.add(other)
            session.flush()
            turn.session_id = other.id
        session.commit()
        before = (training.revision, turn.state, turn.failure_detail)
        jobs_before = session.execute(select(Job.id)).scalars().all()
        with pytest.raises(TrainingError):
            confirm_turn(
                session, training=training, turn=turn, text=text, source=source,
                now=env.clock.now(), queue=env.queue,
            )
        session.commit()
        assert (training.revision, turn.state, turn.failure_detail) == before
        assert session.execute(select(Job.id)).scalars().all() == jobs_before
    assert _answer_snapshot(env) == original_answer
    assert env.adapter.calls == []


@pytest.mark.parametrize("lease_change", ["cancel", "expire"])
@pytest.mark.parametrize("when", ["inflight", "before_failure"])
def test_actor_consent_denial_preserves_lease_fences(
    dispatch_env, monkeypatch, lease_change, when
):
    env = dispatch_env("actor", claim=False)
    worker = _actor_worker(env)
    original_fail = env.queue.fail

    def lose_lease():
        if lease_change == "cancel":
            assert env.queue.cancel(ActorTurnHandler.job_type) == 1
        else:
            env.clock.advance(worker.settings.worker_lease_seconds + 1)

    def lose_before_failure(*args, **kwargs):
        lose_lease()
        return original_fail(*args, **kwargs)

    if when == "inflight":
        _authorize(env)

        def invalidate():
            lose_lease()
            with env.factory() as session:
                _event(session, session.get(Principal, env.principal_id), env.egress, granted=False)
                session.commit()

        _during_call(env, monkeypatch, invalidate)
    else:
        monkeypatch.setattr(env.queue, "fail", lose_before_failure)
    assert worker.run_once() == 1
    assert worker.skipped == 1
    assert worker.failed == (1 if when == "before_failure" else 0)
    assert env.queue.get(env.job_id).state == ("cancelled" if lease_change == "cancel" else "leased")
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).revision == 1
        assert session.get(Turn, env.turn_id).state == TurnState.ROLE_PENDING
        assert session.execute(select(Utterance.text)).scalars().all() == [ANSWER]


@pytest.mark.parametrize("change", ["disabled", "deleted", "submitted", "discarded", "complete"])
def test_actor_consent_failure_preserves_concurrent_business_state(dispatch_env, monkeypatch, change):
    env = dispatch_env("actor", claim=False)
    original_fail = env.queue.fail

    def change_before_failure(*args, **kwargs):
        with env.factory() as session:
            training = session.get(TrainingSession, env.session_id)
            turn = session.get(Turn, env.turn_id)
            if change == "disabled":
                session.get(Principal, env.principal_id).disabled_at = NOW
            elif change == "deleted":
                training.deleted_at = NOW
                training.state = SessionState.DELETING
            elif change == "submitted":
                training.state = SessionState.SUBMITTED
            else:
                turn.state = TurnState.DISCARDED if change == "discarded" else TurnState.COMPLETE
            session.commit()
        return original_fail(*args, **kwargs)

    monkeypatch.setattr(env.queue, "fail", change_before_failure)
    assert _actor_worker(env).run_once() == 1
    assert env.queue.get(env.job_id).state == "dead"
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        turn = session.get(Turn, env.turn_id)
        assert training.revision == 1
        assert training.state == {
            "deleted": SessionState.DELETING, "submitted": SessionState.SUBMITTED,
        }.get(change, SessionState.OPEN)
        assert turn.state == {
            "discarded": TurnState.DISCARDED, "complete": TurnState.COMPLETE,
        }.get(change, TurnState.ROLE_PENDING)
        assert turn.failure_detail is None
        assert session.execute(select(Utterance.text)).scalars().all() == [ANSWER]


def test_actor_consent_failure_does_not_resume_on_regrant_before_commit(dispatch_env, monkeypatch):
    env = dispatch_env("actor", claim=False)
    original_fail = env.queue.fail

    def regrant_before_failure(*args, **kwargs):
        _authorize(env)
        return original_fail(*args, **kwargs)

    monkeypatch.setattr(env.queue, "fail", regrant_before_failure)
    worker = _actor_worker(env)
    assert worker.run_once() == 1
    _assert_consent_actor_failed(env)
    assert worker.run_once() == 0
    assert env.adapter.calls == []


@pytest.mark.parametrize("target", ["other_session", "invalid_uuid", "missing"])
def test_actor_consent_terminalization_does_not_mutate_unrelated_turn(dispatch_env, target):
    env = dispatch_env("actor")
    other = dispatch_env("actor", claim=False)
    with env.factory() as session:
        session.get(Job, env.job_id).payload = {
            "turnId": {"other_session": str(other.turn_id), "invalid_uuid": "not-a-uuid"}.get(target)
        }
        session.commit()
    env.queue.fail(env.job_id, env.ctx.lease_token, error_code="consent_required", retryable=False)
    assert env.queue.get(env.job_id).state == "dead"
    with env.factory() as session:
        for candidate in (env, other):
            assert session.get(Turn, candidate.turn_id).state == TurnState.ROLE_PENDING
            assert session.get(TrainingSession, candidate.session_id).revision == 1


def test_actor_consent_failure_leaves_same_principal_other_session_untouched(dispatch_env):
    env = dispatch_env("actor", claim=False)
    other = dispatch_env("actor", claim=False)
    with env.factory() as session:
        session.get(TrainingSession, other.session_id).principal_id = env.principal_id
        session.get(Job, other.job_id).run_after = NOW + timedelta(days=1)
        session.commit()
    assert _actor_worker(env).run_once() == 1
    assert env.queue.get(env.job_id).state == "dead"
    assert env.queue.get(other.job_id).state == "pending"
    assert env.queue.get(other.job_id).attempts == 0
    with env.factory() as session:
        assert session.get(Turn, env.turn_id).state == TurnState.FAILED
        assert session.get(TrainingSession, env.session_id).revision == 2
        assert session.get(Turn, other.turn_id).state == TurnState.ROLE_PENDING
        assert session.get(TrainingSession, other.session_id).revision == 1


class _LoopbackAsgiClient:
    def __init__(self, app, address: str = "127.0.0.1") -> None:
        self.app = app
        self.address = address

    async def __call__(self, scope, receive, send) -> None:
        scope["client"] = (self.address, 12345)
        await self.app(scope, receive, send)


def test_auto_local_asr_without_byok_or_http_completes_submission_and_report(
    sqlite_session_factory, pack, contracts
) -> None:
    """GAP-16 端到端回归：PLATFORM_PROVIDER_MODE=auto + PLATFORM_PROVIDER_ASR=local（无 BYOK/HTTP）
    下完整执行建会话 -> 对话轮次 -> submit_session -> 评分 -> 报告构建 -> GET /report 200。
    """
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        session.commit()
        release_id = str(seeded.release_id)

    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "auto",
            "PLATFORM_PROVIDER_ASR": "local",
        }
    )
    resolver = ProviderResolver(settings)
    app = create_app(
        settings,
        session_factory=sqlite_session_factory,
        provider_resolver=resolver,
    )
    client = TestClient(_LoopbackAsgiClient(app), base_url="http://127.0.0.1")

    reg = client.post(
        "/api/v1/auth/register",
        json={"handle": "gap16-auto-local-user", "password": "gap16-passphrase-42"},
        headers={"Idempotency-Key": "gap16-reg-1"},
    )
    assert reg.status_code == 201, reg.text

    for purpose in ("training_notice", "text_egress"):
        consent_res = client.put(
            f"/api/v1/me/consents/{purpose}",
            json={"granted": True, "noticeVersion": NOTICE_VERSION},
            headers={"Idempotency-Key": f"gap16-consent-{purpose}"},
        )
        assert consent_res.status_code == 200, consent_res.text

    csrf_token = client.get("/api/v1/auth/csrf").json()["csrfToken"]
    sess_res = client.post(
        "/api/v1/sessions",
        json={"scenarioId": pack.scenario_stable_key, "releaseId": release_id, "modality": "text"},
        headers={"X-CSRF-Token": csrf_token, "Idempotency-Key": "gap16-sess-1"},
    )
    assert sess_res.status_code == 201, sess_res.text
    session_id = sess_res.json()["sessionId"]
    rev = sess_res.json()["revision"]

    clock = Clock()
    queue = JobQueue(sqlite_session_factory, clock=clock)
    worker = Worker(
        settings,
        queue=queue,
        handlers={
            ActorTurnHandler.job_type: ActorTurnHandler(
                sqlite_session_factory, resolver=resolver, clock=clock
            ),
            JudgeScoreHandler.job_type: JudgeScoreHandler(
                sqlite_session_factory, resolver=resolver, clock=clock
            ),
            ReportBuildHandler.job_type: ReportBuildHandler(sqlite_session_factory, clock=clock),
        },
        clock=clock,
    )

    for idx in range(pack.min_completed_turns):
        csrf_token = client.get("/api/v1/auth/csrf").json()["csrfToken"]
        turn_res = client.post(
            f"/api/v1/sessions/{session_id}/turns",
            json={
                "modality": "text",
                "text": f"第 {idx + 1} 轮沟通：先明确核心里程碑与风险边界，再同步备选交付方案。",
            },
            headers={
                "X-CSRF-Token": csrf_token,
                "Idempotency-Key": f"gap16-turn-{idx}",
                "If-Match": f'"{rev}"',
            },
        )
        assert turn_res.status_code == 202, turn_res.text
        assert worker.run_once() == 1
        detail = client.get(f"/api/v1/sessions/{session_id}").json()
        rev = detail["revision"]

    csrf_token = client.get("/api/v1/auth/csrf").json()["csrfToken"]
    submit_res = client.post(
        f"/api/v1/sessions/{session_id}/submit",
        headers={
            "X-CSRF-Token": csrf_token,
            "Idempotency-Key": "gap16-submit-1",
            "If-Match": f'"{rev}"',
        },
    )
    assert submit_res.status_code == 202, submit_res.text

    with sqlite_session_factory() as session:
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        assert snapshot.provider_profile["asr"]["provider"] == "local-sherpa"
        assert is_snapshot_profile_valid(snapshot.provider_profile, pack.provider_profile) is True

    # 运行 primary / resample 评分作业与报告构建作业（至少 3 个作业，含可能触发的复评）
    processed = 0
    while worker.run_once() > 0:
        processed += 1
        assert processed <= 10

    with sqlite_session_factory() as session:
        training = session.get(TrainingSession, uuid.UUID(session_id))
        assert training is not None
        assert training.state == SessionState.REPORT_READY

    report_res = client.get(f"/api/v1/sessions/{session_id}/report")
    assert report_res.status_code == 200, report_res.text


@pytest.mark.parametrize("slot", ["judge", "actor"])
def test_auto_local_asr_snapshot_with_mutated_judge_or_actor_fails_mismatch(
    sqlite_session_factory, pack, contracts, slot
) -> None:
    """GAP-16 负向回归：即使 asr.provider == local-sherpa，篡改 judge 或 actor 仍必须返回 False
    并触发 provider_profile_mismatch。
    """
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        principal = Principal(kind=PrincipalKind.ACCOUNT)
        session.add(principal)
        session.flush()
        _event(session, principal, "training_notice")
        _event(session, principal, "text_egress")
        training = TrainingSession(
            principal_id=principal.id,
            release_id=seeded.release_id,
            state=SessionState.OPEN,
            revision=1,
            modality=Modality.TEXT,
            phase_code=pack.opening_phase_code,
            expires_at=NOW + timedelta(hours=1),
        )
        session.add(training)
        session.flush()
        for ordinal in range(1, pack.min_completed_turns + 1):
            turn = Turn(
                session_id=training.id,
                ordinal=ordinal,
                state=TurnState.COMPLETE,
                modality=Modality.TEXT,
                phase_code=pack.opening_phase_code,
                question_kind=TurnQuestionKind.OPENING,
                question_text="请说明当前安排。",
            )
            session.add(turn)
            session.flush()
            session.add(
                Utterance(
                    session_id=training.id,
                    turn_id=turn.id,
                    speaker=UtteranceSpeaker.STUDENT,
                    utterance_key=f"answer-{ordinal:02d}",
                    ordinal=ordinal,
                    kind=UtteranceKind.STUDENT_CONFIRMED,
                    source=UtteranceSource.TYPED,
                    text=ANSWER,
                    text_digest=text_digest(ANSWER),
                    segments=[segment.as_dict() for segment in segment_text(ANSWER)],
                )
            )
        session.commit()
        session_id = training.id

    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "auto",
            "PLATFORM_PROVIDER_ASR": "local",
        }
    )
    resolver = ProviderResolver(settings)
    clock = FixedClock(NOW)
    queue = JobQueue(sqlite_session_factory, clock=clock)

    with sqlite_session_factory() as session:
        training = session.get(TrainingSession, session_id)
        assert training is not None
        submit_session(session, training=training, now=NOW, queue=queue, resolver=resolver)
        session.flush()
        snapshot = session.execute(select(AssessmentSnapshot)).scalar_one()
        assert snapshot.provider_profile["asr"]["provider"] == "local-sherpa"
        assert is_snapshot_profile_valid(snapshot.provider_profile, pack.provider_profile) is True

        tampered = dict(snapshot.provider_profile)
        tampered[slot] = {**tampered[slot], "modelId": f"tampered-{slot}-model"}
        snapshot.provider_profile = tampered
        assert is_snapshot_profile_valid(snapshot.provider_profile, pack.provider_profile) is False
        job = session.execute(
            select(Job)
            .where(
                Job.job_type == JudgeScoreHandler.job_type,
                Job.target_id == session_id,
            )
            .order_by(Job.run_after, Job.id)
            .limit(1)
        ).scalar_one()
        job_id = job.id
        session.commit()

    worker = Worker(
        settings,
        queue=queue,
        handlers={
            JudgeScoreHandler.job_type: JudgeScoreHandler(
                sqlite_session_factory, resolver=resolver, clock=clock
            )
        },
        clock=clock,
    )
    assert worker.run_once() == 1
    failed_job = queue.get(job_id)
    assert failed_job is not None
    assert failed_job.state == "dead"
    assert failed_job.last_error_code == "provider_profile_mismatch"
    with sqlite_session_factory() as session:
        training = session.get(TrainingSession, session_id)
        assert training is not None
        assert training.state == SessionState.SCORE_FAILED
        assert session.execute(select(Report.id)).first() is None
