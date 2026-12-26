"""供应商调用中的确定性交错与业务写回围栏（真实 PostgreSQL、离线 mock）。

在 generate/review 内用另一事务提交删除或租约变化，不靠 sleep 调度，也不把
「调用前已失效」误当成 provider-in-flight。NOWAIT 同时验证外部 I/O 不持行锁。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from career_sim.clock import FixedClock
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    CriterionResult,
    EvidenceSpan,
    Job,
    Principal,
    Release,
    Report,
    TrainingSession,
    Turn,
    Utterance,
)
from career_sim.jobs.lease import LeaseLostError, WritebackRejection
from career_sim.jobs.queue import EnqueueRequest, JobQueue
from career_sim.jobs.worker import JobContext, Worker
from career_sim.providers.mock import MockActorProvider, MockJudgeProvider
from career_sim.textutil import segment_text, text_digest
from career_sim.usecases.identity import request_account_deletion
from career_sim.usecases.training import delete_session
from career_sim.worker.handlers import ActorTurnHandler, JudgeScoreHandler, ReportBuildHandler

pytestmark = pytest.mark.postgres

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
ANSWER = "合成作答：这次交付晚两天，我会在周四确认核心流程的验收安排。"


@pytest.fixture()
def env(pg_session_factory, pg_clean, pack, contracts):
    clock = FixedClock(NOW)
    queue = JobQueue(pg_session_factory, clock=clock, backoff_jitter_ratio=0)
    with pg_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        principal = Principal(kind="account", display_alias="synthetic-race")
        session.add(principal)
        session.flush()
        training = TrainingSession(
            principal_id=principal.id,
            release_id=seeded.release_id,
            state="OPEN",
            revision=1,
            modality="text",
            phase_code="impact_ack",
            expires_at=NOW + timedelta(hours=1),
        )
        session.add(training)
        session.flush()
        turn = Turn(
            session_id=training.id,
            ordinal=1,
            state="ROLE_PENDING",
            modality="text",
            phase_code="impact_ack",
            question_kind="opening",
            question_text="请说明交付安排。",
        )
        session.add(turn)
        session.flush()
        answer = Utterance(
            session_id=training.id,
            turn_id=turn.id,
            speaker="student",
            utterance_key="answer-01",
            ordinal=1,
            kind="student_confirmed",
            source="typed",
            text=ANSWER,
            text_digest=text_digest(ANSWER),
            segments=[segment.as_dict() for segment in segment_text(ANSWER)],
        )
        session.add(answer)
        session.commit()
        return SimpleNamespace(
            factory=pg_session_factory,
            clock=clock,
            queue=queue,
            principal_id=principal.id,
            session_id=training.id,
            turn_id=turn.id,
            answer_id=answer.id,
            release_id=seeded.release_id,
        )


def _snapshot(env, *, slots=("resample",)):
    """另一个槽位已成功：晚到的 primary 若穿透围栏，确实会触发 report job。"""
    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        training.state = "SUBMITTED"
        session.get(Turn, env.turn_id).state = "COMPLETE"
        release = session.get(Release, env.release_id)
        snapshot = AssessmentSnapshot(
            session_id=env.session_id,
            principal_id=env.principal_id,
            release_id=env.release_id,
            rubric_version_id=release.rubric_version_id,
            prompt_version_id=release.prompt_version_id,
            scorer_policy_version="1.0.0",
            provider_profile=dict(release.provider_profile),
            answer_utterance_ids=["answer-01"],
            content_digest="sha256:" + "1" * 64,
            release_content_digest=release.digest,
        )
        session.add(snapshot)
        session.flush()
        for slot in slots:
            session.add(AssessmentSample(
                snapshot_id=snapshot.id,
                slot=slot,
                kind=slot,
                judge_provider="mock",
                judge_model_id="mock-judge-a-v1",
                judge_temperature=0.2,
                request_key=f"synthetic-{slot}",
                status="succeeded",
                raw_output={"sentinel": "must-not-change"},
                parsed={"accepted": [], "rejected": [], "releaseContentDigest": release.digest},
                completed_at=NOW,
            ))
        session.commit()
        return snapshot.id


def _enqueue(env, job_type, logical_key, payload, **kwargs):
    with env.factory() as session:
        job, created = env.queue.enqueue(session, EnqueueRequest(
            job_type, logical_key, payload,
            target_kind="training_session", target_id=env.session_id, **kwargs,
        ))
        assert created
        session.commit()
        return job.id


def _claim(env, job_type):
    claimed = env.queue.claim([job_type], "synthetic-race", lease_seconds=120)
    assert len(claimed) == 1
    return JobContext(claimed[0].job, claimed[0].lease_token, env.queue)


def _invalidate(env, ctx, change):
    # handler 已进入 provider：这里是独立连接、独立提交的事务。若 handler 把锁
    # 带进 I/O，NOWAIT 会立即失败，而不是把测试挂成数据库死锁。
    with env.factory() as session:
        principal = session.get(Principal, env.principal_id, with_for_update={"nowait": True})
        training = session.get(TrainingSession, env.session_id, with_for_update={"nowait": True})
        job = session.get(Job, ctx.job_id, with_for_update={"nowait": True})
        assert job.state == "leased"
        assert job.lease_token == ctx.lease_token
        if change == "delete":
            delete_session(session, training=training, now=NOW)
        elif change == "account_delete":
            request_account_deletion(session, principal, now=NOW)
        elif change == "disable":
            # 独立验证主体围栏：租约仍有效，不依赖删除用例的 cancel 来挡写回。
            principal.disabled_at = NOW
        elif change == "deleted_flag":
            training.deleted_at = NOW
        elif change == "expire":
            job.lease_until = NOW - timedelta(seconds=1)
        elif change == "generation":
            # 保留 token/state，只推进持久化代次，单独验证 generation fencing。
            job.generation += 1
        elif change == "score_failed":
            training.state = "SCORE_FAILED"
        elif change == "open":
            training.state = "OPEN"
        else:
            assert change in {"cancel", "unchanged"}
        session.commit()
    if change == "cancel":
        assert env.queue.cancel(ctx.job_type, logical_key=ctx.job.logical_key) == 1


def _rejection(change):
    return {
        "expire": WritebackRejection.LEASE_EXPIRED,
        "generation": WritebackRejection.STALE_GENERATION,
    }.get(change, WritebackRejection.WRONG_STATE)


class _InFlightActor(MockActorProvider):
    def __init__(self, during_call, *, outcome="normal"):
        faults = [outcome] if outcome in {"timeout", "invalid_output"} else []
        replies = {"impact_ack": ""} if outcome == "invalid_text" else None
        super().__init__(faults=faults, replies=replies)
        self.during_call = during_call
        self.entered = 0

    def generate(self, request):
        self.entered += 1
        self.during_call()
        return super().generate(request)


class _InFlightJudge(MockJudgeProvider):
    def __init__(self, during_call, *, outcome="normal"):
        super().__init__(faults=[] if outcome == "normal" else [outcome])
        self.during_call = during_call
        self.entered = 0

    def review(self, request):
        self.entered += 1
        self.during_call()
        return super().review(request)


def _assert_no_publication(session, env):
    assert session.scalars(select(Utterance).where(
        Utterance.session_id == env.session_id, Utterance.kind == "role_reply",
    )).all() == []
    for model in (Report, CriterionResult, EvidenceSpan):
        assert session.scalars(select(model)).all() == []
    assert session.scalars(select(Job).where(Job.job_type == "assessment.report_build")).all() == []
    answer = session.get(Utterance, env.answer_id)
    assert answer.text == ANSWER
    assert answer.text_digest == text_digest(ANSWER)


@pytest.mark.parametrize(("change", "outcome"), [
    ("delete", "normal"),
    ("disable", "normal"),
    ("cancel", "normal"),
    ("expire", "normal"),
    ("generation", "normal"),
    ("account_delete", "timeout"),
    ("delete", "invalid_output"),
    ("disable", "invalid_text"),
])
def test_actor_in_flight_rejects_all_business_writeback(env, change, outcome):
    """成功、技术失败、异常降级和输出校验降级均不能绕过晚到结果围栏。"""
    _enqueue(env, ActorTurnHandler.job_type, f"turn:{env.turn_id}", {"turnId": str(env.turn_id)})
    ctx = _claim(env, ActorTurnHandler.job_type)
    actor = _InFlightActor(lambda: _invalidate(env, ctx, change), outcome=outcome)

    with pytest.raises(LeaseLostError) as rejected:
        ActorTurnHandler(env.factory, actor, clock=env.clock)(ctx)

    assert rejected.value.reason == _rejection(change)
    assert actor.entered == len(actor.calls) == 1
    with env.factory() as session:
        turn = session.get(Turn, env.turn_id)
        assert turn.state == "ROLE_PENDING"
        assert turn.role_mode is None
        assert turn.completed_at is None
        assert turn.failure_code is None
        assert turn.failure_detail is None
        assert session.scalars(select(AssessmentSample)).all() == []
        _assert_no_publication(session, env)


@pytest.mark.parametrize(("change", "outcome"), [
    ("delete", "normal"),
    ("disable", "normal"),
    ("cancel", "normal"),
    ("expire", "normal"),
    ("generation", "normal"),
    ("account_delete", "timeout"),
    ("disable", "timeout"),
    ("generation", "timeout"),
])
def test_judge_in_flight_rejects_sample_and_report_enqueue(env, change, outcome):
    """不仅无报告：成功/失败采样都不能新写，已有 sibling 采样也不被覆盖。"""
    snapshot_id = _snapshot(env)
    _enqueue(env, JudgeScoreHandler.job_type, f"snapshot:{snapshot_id}:primary", {
        "snapshotId": str(snapshot_id), "slot": "primary",
    })
    ctx = _claim(env, JudgeScoreHandler.job_type)
    judge = _InFlightJudge(lambda: _invalidate(env, ctx, change), outcome=outcome)

    with pytest.raises(LeaseLostError) as rejected:
        JudgeScoreHandler(env.factory, judge, clock=env.clock)(ctx)

    assert rejected.value.reason == _rejection(change)
    assert judge.entered == len(judge.calls) == 1
    with env.factory() as session:
        samples = session.scalars(select(AssessmentSample)).all()
        assert len(samples) == 1
        assert samples[0].slot == "resample"
        assert samples[0].status == "succeeded"
        assert samples[0].raw_output == {"sentinel": "must-not-change"}
        assert samples[0].error_code is None
        training = session.get(TrainingSession, env.session_id)
        assert training.state == ("DELETING" if change == "delete" else "SUBMITTED")
        assert training.revision == (2 if change == "delete" else 1)
        _assert_no_publication(session, env)


@pytest.mark.parametrize("kind", ["actor", "judge"])
def test_in_flight_hook_does_not_suppress_valid_writeback(env, kind):
    """同一测试钩子的正对照，确保无发布不是因为 provider 根本没有执行。"""
    if kind == "actor":
        _enqueue(env, ActorTurnHandler.job_type, f"turn:{env.turn_id}", {"turnId": str(env.turn_id)})
        ctx = _claim(env, ActorTurnHandler.job_type)
        provider = _InFlightActor(lambda: _invalidate(env, ctx, "unchanged"))
        result = ActorTurnHandler(env.factory, provider, clock=env.clock)(ctx)
    else:
        snapshot_id = _snapshot(env)
        _enqueue(env, JudgeScoreHandler.job_type, f"snapshot:{snapshot_id}:primary", {
            "snapshotId": str(snapshot_id), "slot": "primary",
        })
        ctx = _claim(env, JudgeScoreHandler.job_type)
        provider = _InFlightJudge(lambda: _invalidate(env, ctx, "unchanged"))
        result = JudgeScoreHandler(env.factory, provider, clock=env.clock)(ctx)
    assert result.ok, result.error_detail
    assert provider.entered == len(provider.calls) == 1
    with env.factory() as session:
        if kind == "actor":
            assert session.get(Turn, env.turn_id).state == "COMPLETE"
            role = session.scalars(select(Utterance).where(Utterance.kind == "role_reply")).one()
            assert role.source == "role_model"
        else:
            assert len(session.scalars(select(AssessmentSample)).all()) == 2
            assert session.scalars(select(Job).where(
                Job.job_type == ReportBuildHandler.job_type,
            )).one().state == "pending"


@pytest.mark.parametrize("change", [
    "score_failed", "open", "disable", "deleted_flag", "cancel", "expire", "generation",
])
def test_report_guard_rejects_invalid_target_or_lease(env, change):
    snapshot_id = _snapshot(env, slots=("primary", "resample"))
    _enqueue(env, ReportBuildHandler.job_type, f"snapshot:{snapshot_id}:report", {
        "snapshotId": str(snapshot_id),
    })
    ctx = _claim(env, ReportBuildHandler.job_type)
    _invalidate(env, ctx, change)

    with pytest.raises(LeaseLostError) as rejected:
        ReportBuildHandler(env.factory, clock=env.clock)(ctx)

    assert rejected.value.reason == _rejection(change)
    with env.factory() as session:
        for model in (Report, CriterionResult, EvidenceSpan):
            assert session.scalars(select(model)).all() == []
        training = session.get(TrainingSession, env.session_id)
        assert training.state == {"score_failed": "SCORE_FAILED", "open": "OPEN"}.get(
            change, "SUBMITTED",
        )
        assert training.revision == 1
        assert training.report_ready_at is None
        assert len(session.scalars(select(AssessmentSample)).all()) == 2


def test_report_retry_cannot_ack_another_scoring_failure(env):
    """普通退避后再认领也不能代替别的评分作业确认失败。"""
    snapshot_id = _snapshot(env, slots=("primary", "resample"))
    _enqueue(env, ReportBuildHandler.job_type, f"snapshot:{snapshot_id}:report", {
        "snapshotId": str(snapshot_id),
    })
    first = _claim(env, ReportBuildHandler.job_type)
    env.queue.fail(first.job_id, first.lease_token, error_code="samples_pending")
    env.clock.advance(3)
    retry = _claim(env, ReportBuildHandler.job_type)
    assert retry.job.attempts == 2
    _invalidate(env, retry, "score_failed")

    with pytest.raises(LeaseLostError) as rejected:
        ReportBuildHandler(env.factory, clock=env.clock)(retry)

    assert rejected.value.reason == WritebackRejection.WRONG_STATE
    with env.factory() as session:
        assert session.get(TrainingSession, env.session_id).revision == 1
        assert session.get(Job, retry.job_id).last_error_code == "samples_pending"
        assert not session.scalar(select(Report.id))


@pytest.mark.parametrize("failure", ["judge_timeout", "report_unexpected_exception"])
def test_terminal_scoring_failure_revokes_leased_and_pending_siblings(env, failure):
    """真实 Worker.fail：SCORE_FAILED、dead 和 sibling 撤租在终态收敛。"""
    snapshot_id = _snapshot(env, slots=())
    sibling_id = _enqueue(env, JudgeScoreHandler.job_type, f"snapshot:{snapshot_id}:resample", {
        "snapshotId": str(snapshot_id), "slot": "resample",
    })
    sibling_ctx = _claim(env, JudgeScoreHandler.job_type)
    if failure == "judge_timeout":
        root_type = JudgeScoreHandler.job_type
        handler = JudgeScoreHandler(env.factory, MockJudgeProvider(faults=["timeout"]), clock=env.clock)
        pending_type = ReportBuildHandler.job_type
    else:
        root_type = ReportBuildHandler.job_type
        pending_type = JudgeScoreHandler.job_type

        def handler(_ctx):
            raise RuntimeError("synthetic report build failure")

    root_id = _enqueue(env, root_type, "synthetic-root", {
        "snapshotId": str(snapshot_id), "slot": "primary",
    }, max_attempts=1)
    pending_id = _enqueue(env, pending_type, "synthetic-pending-sibling", {
        "snapshotId": str(snapshot_id), "slot": "adjudicate",
    }, run_after=NOW + timedelta(hours=1))
    non_scoring_id = _enqueue(env, ActorTurnHandler.job_type, "synthetic-non-scoring", {})
    with env.factory() as session:
        unrelated = TrainingSession(
            principal_id=env.principal_id, release_id=env.release_id, state="SUBMITTED",
            modality="text", phase_code="impact_ack",
        )
        session.add(unrelated)
        session.flush()
        other_job, _ = env.queue.enqueue(session, EnqueueRequest(
            root_type, "synthetic-other-session", {},
            target_kind="training_session", target_id=unrelated.id,
            run_after=NOW + timedelta(hours=1),
        ))
        session.commit()
        unrelated_id, other_job_id = unrelated.id, other_job.id

    worker = Worker(Settings.from_env({}), queue=env.queue, handlers={root_type: handler}, clock=env.clock)
    assert worker.run_once() == 1
    assert worker.failed == 1

    with env.factory() as session:
        training = session.get(TrainingSession, env.session_id)
        assert training.state == "SCORE_FAILED"
        assert training.revision == 2, "handler 与 queue.fail 不能各加一次 revision"
        assert session.get(Job, root_id).state == "dead"
        for job_id in (sibling_id, pending_id):
            job = session.get(Job, job_id)
            assert job.state == "cancelled"
            assert job.lease_token is None
            assert job.lease_until is None
            assert job.last_error_code == "score_failed"
        assert session.get(Job, non_scoring_id).state == "pending"
        assert session.get(Job, other_job_id).state == "pending"
        assert session.get(TrainingSession, unrelated_id).state == "SUBMITTED"
        assert session.scalars(select(Report)).all() == []
        samples = session.scalars(select(AssessmentSample)).all()
        assert len(samples) == (1 if failure == "judge_timeout" else 0)
        if samples:
            assert samples[0].status == "failed"
            assert samples[0].error_code == "timeout"

    late_judge = MockJudgeProvider()
    with pytest.raises(LeaseLostError):
        JudgeScoreHandler(env.factory, late_judge, clock=env.clock)(sibling_ctx)
    assert late_judge.calls == []
