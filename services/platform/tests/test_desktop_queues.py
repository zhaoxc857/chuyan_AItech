"""桌面评审并发边界、限流和断点恢复。跨线程写回必须走 PostgreSQL。"""

from __future__ import annotations

import threading
from datetime import timedelta

import pytest
from sqlalchemy import select

from career_sim.clock import FixedClock
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import AssessmentSample, Job, Report, TrainingSession
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import JobContext, Worker
from career_sim.providers.base import ProviderInvalidOutput, ProviderUnavailable
from career_sim.providers.mock import MockJudgeProvider
from career_sim.usecases.training import retry_score
from career_sim.worker import split_assessment_worker, split_voice_worker
from career_sim.worker.handlers import JudgeScoreHandler, ReportBuildHandler
from test_evaluation_pipeline import NOW, _make_session, _submit

pytestmark = pytest.mark.postgres
JUDGE = JudgeScoreHandler.job_type
REPORT = ReportBuildHandler.job_type


@pytest.fixture()
def clock():
    return FixedClock(NOW)


@pytest.fixture()
def queue(pg_session_factory, clock):
    return JobQueue(pg_session_factory, clock=clock, backoff_jitter_ratio=0)


@pytest.fixture()
def submit(pg_session, pack, contracts, queue):
    seeded = seed_release_pack(pg_session, pack, contracts)

    def submit_new():
        training = _make_session(pg_session, seeded)
        _submit(pg_session, training, queue)
        return training.id

    return submit_new


def _worker(factory, queue, clock, judge, *, parallel=True):
    env = {"PLATFORM_WORKER_BATCH": "5"}
    if parallel:
        env["PLATFORM_ALLOW_PARALLEL_JUDGES"] = "1"
    worker = Worker(
        Settings.from_env(env), queue=queue, clock=clock,
        handlers={
            "training.actor_turn": lambda ctx: None,
            "training.asr_transcribe": lambda ctx: None,
            JUDGE: JudgeScoreHandler(factory, judge, clock=clock),
            REPORT: ReportBuildHandler(factory, clock=clock),
        },
    )
    voice = split_voice_worker(worker)
    assessment = split_assessment_worker(worker)
    assert worker.job_types == ("training.actor_turn",)
    assert voice.job_types == ("training.asr_transcribe",)
    assert assessment.job_types == (JUDGE, REPORT)
    assert worker.stop_event is voice.stop_event is assessment.stop_event
    return assessment


def _assert_published(factory, session_id):
    with factory() as session:
        assert session.get(TrainingSession, session_id).state == "REPORT_READY"
        reports = session.scalars(select(Report).where(Report.session_id == session_id)).all()
        assert len(reports) == 1 and reports[0].status == "published"
        samples = session.scalars(select(AssessmentSample).where(
            AssessmentSample.snapshot_id == reports[0].snapshot_id,
        )).all()
        assert len(samples) == 2 and all(s.status == "succeeded" for s in samples)


def _run_serial(worker, jobs):
    for _ in range(jobs):
        assert worker.run_once() == 1


def test_default_serial_even_with_large_batch(submit, pg_session_factory, queue, clock):
    session_id = submit()
    judge = MockJudgeProvider()
    worker = _worker(pg_session_factory, queue, clock, judge, parallel=False)
    assert worker.run_once(batch=2) == 1
    assert len(judge.calls) == 1
    assert queue.stats((JUDGE,))["pending"] == 1
    _run_serial(worker, 2)
    _assert_published(pg_session_factory, session_id)


def test_simultaneous_reviews_schedule_one_report(submit, pg_session_factory, queue, clock):
    session_id = submit()
    ready = threading.Barrier(2, timeout=5)

    class SimultaneousJudge(MockJudgeProvider):
        def review(self, request):
            result = super().review(request)
            ready.wait()
            return result

    judge = SimultaneousJudge()
    worker = _worker(pg_session_factory, queue, clock, judge)
    assert worker.run_once() == 2
    assert len({call.request_key for call in judge.calls}) == 2
    assert queue.stats((REPORT,))["pending"] == 1
    assert worker.run_once() == 1
    assert worker.run_once() == 0
    _assert_published(pg_session_factory, session_id)
    with pg_session_factory() as session:
        assert session.scalars(select(Job).where(Job.job_type == REPORT)).one().state == "succeeded"


def test_pairs_never_borrow_another_snapshot_or_early_retry(
    submit, pg_session_factory, queue, clock,
):
    first = submit()
    with pg_session_factory.begin() as session:
        other = session.scalar(select(Job).where(Job.target_id == first).limit(1))
        other.run_after = NOW + timedelta(seconds=30)
    clock.advance(1)
    second = submit()
    judge = MockJudgeProvider()
    worker = _worker(pg_session_factory, queue, clock, judge)
    assert worker.run_once() == 1
    assert worker.run_once() == 2
    assert judge.calls[0].snapshot_id != judge.calls[1].snapshot_id == judge.calls[2].snapshot_id
    assert worker.run_once() == 1
    assert worker.run_once() == 0
    _assert_published(pg_session_factory, second)
    clock.advance(30)
    _run_serial(worker, 2)
    _assert_published(pg_session_factory, first)


def test_rate_limit_backs_off_and_stays_serial(submit, pg_session_factory, queue, clock):
    first = submit()
    ready = threading.Barrier(2, timeout=5)

    class RateLimitedJudge(MockJudgeProvider):
        def review(self, request):
            if clock.now() == NOW:
                ready.wait()
                raise ProviderUnavailable(detail="rate_limited")
            return super().review(request)

    judge = RateLimitedJudge()
    worker = _worker(pg_session_factory, queue, clock, judge)
    assert worker.run_once() == 2
    with pg_session_factory() as session:
        jobs = session.scalars(select(Job)).all()
        assert len(jobs) == 2
        for job in jobs:
            assert job.last_error_detail == "rate_limited"
            assert job.state == "pending" and job.run_after == NOW + timedelta(seconds=2)
    clock.advance(1)
    assert worker.run_once() == 0
    clock.advance(1)
    _run_serial(worker, 3)
    _assert_published(pg_session_factory, first)
    second = submit()
    _run_serial(worker, 3)
    _assert_published(pg_session_factory, second)


@pytest.mark.parametrize("terminal", [False, True])
def test_parallel_failure_cannot_publish_or_resend_the_successful_slot(
    submit, pg_session_factory, queue, clock, terminal,
):
    session_id = submit()
    ready = threading.Barrier(2, timeout=5)
    calls = []

    class InterruptedJudge(MockJudgeProvider):
        def review(self, request):
            calls.append(request.request_key)
            if clock.now() == NOW:
                ready.wait()
                if ":resample:" in request.request_key:
                    if terminal:
                        raise ProviderInvalidOutput()
                    raise ProviderUnavailable(detail="network_error")
            return super().review(request)

    judge = InterruptedJudge()
    worker = _worker(pg_session_factory, queue, clock, judge)
    assert worker.run_once() == 2
    with pg_session_factory() as session:
        assert not session.scalar(select(Report.id))
        assert not session.scalar(select(Job.id).where(Job.job_type == REPORT))
        if terminal:
            assert session.get(TrainingSession, session_id).state == "SCORE_FAILED"
            assert len(calls) == 2
            return
    reopened = _worker(pg_session_factory, JobQueue(pg_session_factory, clock=clock), clock, judge)
    assert reopened.run_once() == 0
    clock.advance(3)
    _run_serial(reopened, 2)
    assert sum(":primary:" in key for key in calls) == 1
    assert sum(":resample:" in key for key in calls) == 2
    _assert_published(pg_session_factory, session_id)


@pytest.mark.parametrize("report_published", [False, True])
def test_restart_after_commit_before_ack_does_not_resend(
    submit, pg_session_factory, queue, clock, report_published,
):
    session_id = submit()
    judge = MockJudgeProvider()
    first = queue.claim((JUDGE,), "crashed")[0]
    handler = JudgeScoreHandler(pg_session_factory, judge, clock=clock)
    assert handler(JobContext(first.job, first.lease_token, queue)).ok
    # 模拟采样提交后、确认租约前进程退出。
    reopened = JobQueue(pg_session_factory, clock=clock)
    worker = _worker(pg_session_factory, reopened, clock, judge)
    if report_published:
        _run_serial(worker, 2)
    else:
        # 先回收未确认的第一次采样，再运行延迟中的另一个槽位。
        with pg_session_factory.begin() as session:
            other = session.scalar(select(Job).where(Job.id != first.job.id))
            other.run_after = NOW + timedelta(seconds=60)
    clock.advance(31)
    assert worker.reap() == 1
    assert worker.run_once() == 1
    saved = reopened.get(first.job.id)
    assert saved.state == "succeeded"
    assert saved.result["skipped"] == (
        "report_already_published" if report_published else "sample_already_saved"
    )
    if not report_published:
        clock.advance(30)
        _run_serial(worker, 2)
    assert worker.run_once() == 0
    assert len(judge.calls) == 2
    _assert_published(pg_session_factory, session_id)


@pytest.mark.parametrize("failed_stage", [JUDGE, REPORT])
def test_terminal_failure_committed_before_job_ack(
    submit, pg_session_factory, queue, clock, failed_stage,
):
    session_id = submit()
    judge = MockJudgeProvider(faults=["invalid_output"] if failed_stage == JUDGE else [])
    worker = _worker(pg_session_factory, queue, clock, judge, parallel=False)
    if failed_stage == REPORT:
        _run_serial(worker, 2)
        with pg_session_factory.begin() as session:
            sample = session.scalar(select(AssessmentSample).limit(1))
            sample.parsed = {}
    crashed = queue.claim((failed_stage,), "crashed")[0]
    result = worker.handlers[failed_stage](JobContext(crashed.job, crashed.lease_token, queue))
    assert not result.ok and not result.retryable
    with pg_session_factory() as session:
        training = session.get(TrainingSession, session_id)
        assert training.state == "SCORE_FAILED"
        revision = training.revision
    # 业务已提交，模拟未执行 queue.fail 便退出。让该作业先被重新认领。
    if failed_stage == JUDGE:
        with pg_session_factory.begin() as session:
            other = session.scalar(select(Job).where(Job.id != crashed.job.id))
            other.run_after = NOW + timedelta(seconds=90)
    clock.advance(31)
    reopened = JobQueue(pg_session_factory, clock=clock)
    resumed = _worker(pg_session_factory, reopened, clock, judge)
    assert resumed.reap() == 1
    assert resumed.run_once() == 1
    assert reopened.get(crashed.job.id).state == "dead"
    if failed_stage == JUDGE:
        assert reopened.stats((JUDGE,))["cancelled"] == 1
    clock.advance(31)
    assert resumed.reap() == resumed.run_once() == 0
    assert len(judge.calls) == (1 if failed_stage == JUDGE else 2)
    with pg_session_factory.begin() as session:
        training = session.get(TrainingSession, session_id)
        assert training.revision == revision
        assert not session.scalar(select(Report.id))
        retry_score(session, training=training, now=clock.now(), queue=reopened)
        assert training.state == "SUBMITTED"


@pytest.mark.parametrize("failed_stage", [JUDGE, REPORT])
def test_explicit_retry_only_repeats_unfinished_work(
    submit, pg_session_factory, queue, clock, failed_stage,
):
    session_id = submit()
    judge = MockJudgeProvider()
    worker = _worker(pg_session_factory, queue, clock, judge, parallel=False)
    assert worker.run_once() == 1
    if failed_stage == REPORT:
        assert worker.run_once() == 1
    failed = queue.claim((failed_stage,), "disconnected")[0]
    queue.fail(failed.job.id, failed.lease_token, error_code="unavailable", retryable=False)
    with pg_session_factory.begin() as session:
        training = session.get(TrainingSession, session_id)
        assert training.state == "SCORE_FAILED"
        clock.advance(120)
        retry_score(session, training=training, now=clock.now(), queue=queue)
    assert queue.stats((JUDGE,))["pending"] == (1 if failed_stage == JUDGE else 0)
    if failed_stage == JUDGE:
        assert worker.run_once() == 1
    assert worker.run_once() == 1
    assert worker.run_once() == 0
    assert len(judge.calls) == 2
    _assert_published(pg_session_factory, session_id)
