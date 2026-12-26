"""显式运行 python qa/run_postgres_checks.py tests/benchmark_desktop_queues.py -s

真实 PostgreSQL、默认轮询和租约、桌面 Worker。只有离线 mock 评审增加两次 50 秒等待。
"""

from __future__ import annotations

import math
import threading
import time

import pytest
from sqlalchemy import select

from career_sim.clock import utcnow
from career_sim.config import Settings
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import AssessmentSample, Job, Report, TrainingSession
from career_sim.providers.mock import MockJudgeProvider
from career_sim.usecases.training import create_session, create_text_turn, submit_session
from career_sim.worker import build_worker, split_assessment_worker, split_voice_worker
from test_evaluation_pipeline import _make_session


@pytest.mark.postgres
@pytest.mark.slow
def test_new_dialogues_during_two_fifty_second_reviews(
    pg_url, pg_session, pg_session_factory, pack, contracts, monkeypatch,
):
    settings = Settings.from_env({
        "PLATFORM_DATABASE_URL": pg_url, "PLATFORM_PROVIDER_MODE": "mock",
        "PLATFORM_PROVIDER_ASR": "mock", "PLATFORM_PROVIDER_TTS": "mock",
        "PLATFORM_ALLOW_PARALLEL_JUDGES": "1",
    })
    actor = build_worker(settings)
    workers = (actor, split_voice_worker(actor), split_assessment_worker(actor))
    threads = [threading.Thread(target=w.run_forever, daemon=True) for w in workers]
    seeded = seed_release_pack(pg_session, pack, contracts)
    training = _make_session(pg_session, seeded)
    both_started = threading.Event()
    rendezvous = threading.Barrier(2, action=both_started.set, timeout=5)
    judge_calls = []
    review = MockJudgeProvider.review

    def delayed_review(self, request):
        judge_calls.append(request.request_key)
        rendezvous.wait()
        time.sleep(50)
        return review(self, request)

    monkeypatch.setattr(MockJudgeProvider, "review", delayed_review)
    count = 32
    start = time.monotonic()
    submit_session(pg_session, training=training, now=utcnow(), queue=actor.queue)
    pg_session.commit()
    for thread in threads:
        thread.start()
    try:
        assert both_started.wait(8), "两次评审没有同时进入供应商"
        for _ in range(count):
            with pg_session_factory.begin() as session:
                next_training = create_session(
                    session, principal_id=training.principal_id, scenario_id=pack.stable_key,
                    release_id=str(seeded.release_id), modality="text", now=utcnow(),
                )
                create_text_turn(
                    session, training=next_training, text="我先核对验收范围，周四同步进度。",
                    now=utcnow(), queue=actor.queue,
                )
            time.sleep(1)
        with pg_session_factory() as session:
            assert not session.scalar(select(AssessmentSample.id))
        while time.monotonic() - start < 65:
            with pg_session_factory() as session:
                if session.scalar(select(Report.id).where(Report.status == "published")):
                    break
            time.sleep(0.05)
        elapsed = time.monotonic() - start
    finally:
        actor.stop_event.set()
        for thread in threads:
            thread.join(timeout=55)
        assert not any(thread.is_alive() for thread in threads)

    with pg_session_factory() as session:
        assert session.get(TrainingSession, training.id).state == "REPORT_READY"
        assert session.scalars(select(Report)).one().session_id == training.id
        report_jobs = select(Job).where(Job.job_type == "assessment.report_build")
        assert session.scalars(report_jobs).one().state == "succeeded"
        samples = session.scalars(select(AssessmentSample)).all()
        assert len(judge_calls) == len(set(judge_calls)) == len(samples) == 2
        assert {s.slot for s in samples if s.status == "succeeded"} == {"primary", "resample"}
        turns = session.scalars(select(Job).where(Job.job_type == "training.actor_turn")).all()
        assert len(turns) == count and all(job.state == "succeeded" for job in turns)
        assert max(job.started_at for job in turns) < min(s.completed_at for s in samples)
        waits = sorted((job.started_at - job.run_after).total_seconds() for job in turns)
        p95 = waits[math.ceil(0.95 * count) - 1]
        print(f"new_dialogues={count} local_queue_p95={p95:.3f}s max={max(waits):.3f}s "
              f"submit_to_report={elapsed:.3f}s judge_calls=2 published_reports=1")
        assert p95 <= 2
        assert 50 <= elapsed <= 65
