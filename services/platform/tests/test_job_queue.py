"""租约队列集成测试（真实 PostgreSQL）。

覆盖 docs/domain-and-api.md §3 的队列约定：事务入队、SKIP LOCKED 认领、
租约与续租、退避与最大次数、过期租约与旧代次结果拒绝写回、取消与回收。
"""

from __future__ import annotations

import uuid
from datetime import UTC, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from career_sim.clock import FixedClock
from career_sim.domain.models import (
    Job,
    JobState,
    Modality,
    TrainingSession,
)
from career_sim.jobs.lease import LeaseLostError, WritebackRejection
from career_sim.jobs.queue import EnqueueRequest, JobQueue

pytestmark = pytest.mark.postgres

NOW_YEAR = 2026


@pytest.fixture()
def clock() -> FixedClock:
    from datetime import datetime

    return FixedClock(datetime(2026, 11, 21, 12, 0, tzinfo=UTC))


@pytest.fixture()
def queue(pg_session_factory, clock, pg_clean) -> JobQueue:
    return JobQueue(
        pg_session_factory,
        clock=clock,
        backoff_base_seconds=2.0,
        backoff_cap_seconds=60.0,
        backoff_jitter_ratio=0.0,
        default_max_attempts=3,
    )


def _get_job(pg_session_factory, job_id) -> Job:
    with pg_session_factory() as session:
        return session.get(Job, job_id)


# ---------------------------------------------------------------------------
# 入队
# ---------------------------------------------------------------------------


def test_enqueue_is_idempotent(queue, pg_session_factory):
    """同一 (job_type, logical_key) 重复入队复用同一活跃作业，不新建代次。"""
    with pg_session_factory() as session:
        first, created = queue.enqueue(session, EnqueueRequest("demo.echo", "k1", {"a": 1}))
        assert created
        second, created_again = queue.enqueue(session, EnqueueRequest("demo.echo", "k1", {"a": 2}))
        assert not created_again
        assert first.id == second.id
        assert second.generation == 1
        session.commit()
    assert _get_job(pg_session_factory, first.id).payload == {"a": 1}


def test_enqueue_rolls_back_with_caller_transaction(queue, pg_session_factory):
    with pg_session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-rollback"))
        session.rollback()
    assert queue.stats(["demo.echo"])["pending"] == 0


def test_enqueue_next_generation_requires_terminal_predecessor(queue, pg_session_factory):
    """上一代仍活跃时新建下一代必须报错，而不是撞数据库唯一索引。"""
    from career_sim.jobs.queue import QueueError

    with pg_session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-gen"))
        with pytest.raises(QueueError):
            queue.enqueue_next_generation(session, EnqueueRequest("demo.echo", "k-gen"))
        session.rollback()


def test_enqueue_next_generation_after_terminal(queue, pg_session_factory):
    """上一代终态后才能新建代次（用户重试 SCORE_FAILED 的真实路径）。"""
    with pg_session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-gen"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w1", lease_seconds=30)
    assert len(leased) == 1
    queue.complete(leased[0].job.id, leased[0].lease_token, result={"ok": True})

    with pg_session_factory() as session:
        job2, created = queue.enqueue_next_generation(
            session, EnqueueRequest("demo.echo", "k-gen")
        )
        assert created
        assert job2.generation == 2
        session.commit()
    stats = queue.stats(["demo.echo"])
    assert stats["succeeded"] == 1 and stats["pending"] == 1


def test_partial_unique_index_blocks_two_active_jobs(queue, pg_session_factory):
    """显式指定代次也绕不过「同键最多一个活跃作业」。

    ``JobQueue.enqueue`` 现在会复用活跃作业，所以这里直接用 SQL 插第二行，
    验证数据库层的部分唯一索引真的在把关（而不是只靠应用层自觉）。
    """
    from sqlalchemy import text

    with pg_session_factory() as session:
        job, created = queue.enqueue(session, EnqueueRequest("demo.echo", "k-active"))
        assert created
        session.commit()

    engine = pg_session_factory.kw["bind"]
    with engine.begin() as conn, pytest.raises(IntegrityError):
        conn.execute(
            text(
                "INSERT INTO jobs (id, job_type, logical_key, generation, state) "
                "VALUES (gen_random_uuid(), 'demo.echo', 'k-active', 2, 'pending')"
            )
        )


def test_terminal_job_allows_new_generation(queue, pg_session_factory):
    with pg_session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-terminal"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w1", lease_seconds=30)
    assert len(leased) == 1
    queue.complete(leased[0].job.id, leased[0].lease_token, result={"ok": True})
    with pg_session_factory() as session:
        _job, created = queue.enqueue(
            session, EnqueueRequest("demo.echo", "k-terminal", generation=2)
        )
        assert created
        session.commit()


# ---------------------------------------------------------------------------
# 认领
# ---------------------------------------------------------------------------


def test_claim_sets_lease_token_and_attempts(queue):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-claim"))
        session.commit()
    leased = queue.claim(["demo.echo"], "worker-a", lease_seconds=30)
    assert len(leased) == 1
    job = leased[0].job
    assert job.state == JobState.LEASED.value
    assert job.lease_token
    assert job.attempts == 1
    assert job.lease_until is not None
    assert job.worker_id == "worker-a"


def test_claim_respects_run_after(queue, pg_session_factory, clock):
    with pg_session_factory() as session:
        queue.enqueue(
            session,
            EnqueueRequest(
                "demo.echo", "k-future", run_after=clock.now().replace(year=NOW_YEAR + 1)
            ),
        )
        session.commit()
    assert queue.claim(["demo.echo"], "w") == []


def test_claim_respects_job_type_filter(queue, pg_session_factory):
    with pg_session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-type"))
        session.commit()
    assert queue.claim(["assessment.judge_score"], "w") == []


def test_claim_skips_locked_rows(queue, pg_session_factory):
    with pg_session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-lock"))
        session.commit()

    holder = pg_session_factory()
    holder.execute(select(Job.id).where(Job.logical_key == "k-lock").with_for_update())
    try:
        assert queue.claim(["demo.echo"], "w-blocked") == []
    finally:
        holder.rollback()
        holder.close()

    leased = queue.claim(["demo.echo"], "w-free")
    assert len(leased) == 1


def test_second_worker_cannot_claim_same_job(queue, pg_session_factory):
    with pg_session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-single"))
        session.commit()
    first = queue.claim(["demo.echo"], "w1", lease_seconds=30)
    second = queue.claim(["demo.echo"], "w2", lease_seconds=30)
    assert len(first) == 1
    assert second == []


def test_claim_batch_limit(queue, pg_session_factory):
    with pg_session_factory() as session:
        for index in range(3):
            queue.enqueue(session, EnqueueRequest("demo.echo", f"k-batch-{index}"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w", lease_seconds=30, batch=2)
    assert len(leased) == 2
    assert queue.claim(["demo.echo"], "w", lease_seconds=30) != []


# ---------------------------------------------------------------------------
# 续租与写回
# ---------------------------------------------------------------------------


def test_heartbeat_extends_lease(queue, clock):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-hb"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w", lease_seconds=30)
    original = leased[0].job.lease_until
    clock.advance(20)
    assert queue.heartbeat(leased[0].job.id, leased[0].lease_token, extend_seconds=30)
    refreshed = _get_job(queue._session_factory, leased[0].job.id)
    assert refreshed.lease_until > original
    assert refreshed.state == JobState.LEASED.value


def test_heartbeat_rejects_foreign_token(queue):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-hb2"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w", lease_seconds=30)
    assert not queue.heartbeat(leased[0].job.id, "not-my-token", extend_seconds=30)


def test_complete_writes_result(queue):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-done"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w", lease_seconds=30)
    queue.complete(leased[0].job.id, leased[0].lease_token, result={"echo": "hi"})
    job = _get_job(queue._session_factory, leased[0].job.id)
    assert job.state == JobState.SUCCEEDED.value
    assert job.result == {"echo": "hi"}
    assert job.lease_token is None
    assert job.finished_at is not None


def test_expired_lease_cannot_write_back(queue, clock):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-expired"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w1", lease_seconds=30)
    clock.advance(31)  # 租约过期
    with pytest.raises(LeaseLostError) as excinfo:
        queue.complete(leased[0].job.id, leased[0].lease_token, result={"late": True})
    assert excinfo.value.reason is WritebackRejection.LEASE_EXPIRED
    job = _get_job(queue._session_factory, leased[0].job.id)
    assert job.state == JobState.LEASED.value
    assert job.result is None  # 旧结果未写回


def test_stale_generation_cannot_write_back(queue):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-stale"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w1", lease_seconds=30)
    with pytest.raises(LeaseLostError) as excinfo:
        queue.complete(
            leased[0].job.id,
            leased[0].lease_token,
            result={"x": 1},
            generation=99,
        )
    assert excinfo.value.reason is WritebackRejection.STALE_GENERATION
    job = _get_job(queue._session_factory, leased[0].job.id)
    assert job.state == JobState.LEASED.value
    assert job.result is None


def test_cancelled_job_cannot_write_back(queue):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-cancel"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w1", lease_seconds=30)
    assert queue.cancel("demo.echo", logical_key="k-cancel", reason="user_deleted") == 1
    with pytest.raises(LeaseLostError):
        queue.complete(leased[0].job.id, leased[0].lease_token, result={"late": True})


def test_release_returns_job_to_pending(queue):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-release"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w1", lease_seconds=30)
    assert queue.release(leased[0].job.id, leased[0].lease_token, reason="requeued")
    job = _get_job(queue._session_factory, leased[0].job.id)
    assert job.state == JobState.PENDING.value
    assert job.lease_token is None


# ---------------------------------------------------------------------------
# 重试与退避
# ---------------------------------------------------------------------------


def test_fail_schedules_backoff_without_jitter(queue, clock):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-fail"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w", lease_seconds=30)
    started = leased[0].job.started_at
    queue.fail(
        leased[0].job.id,
        leased[0].lease_token,
        error_code="timeout",
        error_detail="供应商超时",
    )
    job = _get_job(queue._session_factory, leased[0].job.id)
    assert job.state == JobState.PENDING.value
    assert job.attempts == 1
    assert job.last_error_code == "timeout"
    assert job.last_error_detail == "供应商超时"
    # 无抖动：base=2.0，第 1 次失败后等待 2 秒
    assert (job.run_after - started).total_seconds() == pytest.approx(2.0, abs=0.001)


def test_fail_goes_dead_after_max_attempts(queue, clock):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-dead", max_attempts=3))
        session.commit()
    for expected_attempts in (1, 2, 3):
        leased = queue.claim(["demo.echo"], "w", lease_seconds=30)
        assert len(leased) == 1, f"第 {expected_attempts} 次应能认领"
        queue.fail(
            leased[0].job.id,
            leased[0].lease_token,
            error_code="timeout",
            retryable=True,
        )
        clock.advance(3600)  # 越过退避窗口
        job = _get_job(queue._session_factory, leased[0].job.id)
        if expected_attempts < 3:
            assert job.state == JobState.PENDING.value
        else:
            assert job.state == JobState.DEAD.value
            assert job.finished_at is not None
    assert queue.claim(["demo.echo"], "w") == []


def test_non_retryable_failure_goes_dead_immediately(queue):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-perm", max_attempts=5))
        session.commit()
    leased = queue.claim(["demo.echo"], "w", lease_seconds=30)
    queue.fail(
        leased[0].job.id,
        leased[0].lease_token,
        error_code="invalid_output",
        retryable=False,
    )
    job = _get_job(queue._session_factory, leased[0].job.id)
    assert job.state == JobState.DEAD.value
    assert job.attempts == 1


def test_expired_lease_is_reaped_back_to_pending(queue, clock):
    with queue._session_factory() as session:
        queue.enqueue(session, EnqueueRequest("demo.echo", "k-reap"))
        session.commit()
    leased = queue.claim(["demo.echo"], "w1", lease_seconds=30)
    clock.advance(31)
    assert queue.reap_expired_leases(["demo.echo"]) == 1
    job = _get_job(queue._session_factory, leased[0].job.id)
    assert job.state == JobState.PENDING.value
    assert job.lease_token is None
    reclaimed = queue.claim(["demo.echo"], "w2", lease_seconds=30)
    assert len(reclaimed) == 1
    assert reclaimed[0].job.attempts == 2


# ---------------------------------------------------------------------------
# 唯一约束（docs/domain-and-api.md §3）
# ---------------------------------------------------------------------------


def _make_release(session):
    from career_sim.domain.models import (
        PromptVersion,
        Release,
        ReleaseStatus,
        RoleVersion,
        RubricVersion,
        ScenarioVersion,
    )

    # 用唯一 stable_key：测试库可能已被 seed 灌进真实的 C01 发布包，
    # 复用 c01/c01-prompts 会撞 UNIQUE(stable_key, version)。
    suffix = uuid.uuid4().hex[:8]
    role = RoleVersion(
        stable_key=f"liaison-{suffix}", version=2, name="客户方对接人",
        identity="i", stance="s", knowledge_boundary="k", emotion_tone="e",
        probe_strategy="p", disclosable_fact_ids=[],
    )
    scenario = ScenarioVersion(
        stable_key=f"scn-{suffix}", version=3, title="向客户解释项目延期", summary="s",
        goal="g", role_stable_key=role.stable_key, role_version=2,
    )
    rubric = RubricVersion(stable_key=f"rubric-{suffix}", version=3, title="r")
    prompt = PromptVersion(stable_key=f"prompt-{suffix}", version="1.0.0")
    session.add_all([role, scenario, rubric, prompt])
    session.flush()
    release = Release(
        stable_key=f"rel-{suffix}",
        version=3,
        schema_version="1.0.0",
        scenario_stable_key=scenario.stable_key,
        role_version_id=role.id,
        scenario_version_id=scenario.id,
        rubric_version_id=rubric.id,
        prompt_version_id=prompt.id,
        scorer_policy_version="1.0.0",
        scorer_policy={},
        provider_profile={},
        digest="sha256:" + "0" * 64,
        release_status=ReleaseStatus.PUBLISHED.value,
        published_at=clock_now(),
    )
    session.add(release)
    session.flush()
    return release


def clock_now():
    from datetime import datetime

    return datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


def _make_training(session) -> TrainingSession:
    """灌一条最小训练会话（principal + release + session）。"""
    from career_sim.domain.models import (
        Modality,
        Principal,
        PrincipalKind,
        SessionState,
    )

    principal = Principal(kind=PrincipalKind.ACCOUNT)
    session.add(principal)
    session.flush()
    release = _make_release(session)
    training = TrainingSession(
        principal_id=principal.id,
        release_id=release.id,
        state=SessionState.OPEN.value,
        revision=1,
        modality=Modality.TEXT,
        phase_code="impact_ack",
        expires_at=clock_now() + timedelta(hours=1),
    )
    session.add(training)
    session.flush()
    return training


def test_unique_constraints_on_training_tables(pg_session_factory, pg_clean):
    """UNIQUE(session_id, ordinal) 与 UNIQUE(session_id, utterance_key) 由数据库强制。"""
    from career_sim.domain.models import (
        Turn,
        TurnQuestionKind,
        TurnState,
        Utterance,
        UtteranceKind,
        UtteranceSource,
        UtteranceSpeaker,
    )

    def add_turn(session, training, ordinal: int, text: str) -> Turn:
        turn = Turn(
            session_id=training.id,
            ordinal=ordinal,
            state=TurnState.ROLE_PENDING.value,
            modality=Modality.TEXT,
            phase_code="impact_ack",
            question_kind=TurnQuestionKind.OPENING,
            question_text=text,
        )
        session.add(turn)
        return turn

    def add_utterance(session, training, turn, key: str) -> None:
        session.add(
            Utterance(
                session_id=training.id,
                turn_id=turn.id,
                speaker=UtteranceSpeaker.STUDENT,
                utterance_key=key,
                ordinal=1,
                kind=UtteranceKind.STUDENT_CONFIRMED,
                source=UtteranceSource.TYPED,
                text="已确认作答。",
                text_digest="d",
                segments=[],
            )
        )

    with pg_session_factory() as session:
        training = _make_training(session)
        turn = add_turn(session, training, 1, "开场")
        session.flush()
        add_utterance(session, training, turn, "answer-01")
        session.commit()

    # 同 ordinal 的第二个轮次 → UNIQUE(session_id, ordinal)
    with pg_session_factory() as session:
        training = session.execute(select(TrainingSession)).scalars().first()
        add_turn(session, training, 1, "重复序号")
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()

    # 同 utterance_key 的第二个话轮 → UNIQUE(session_id, utterance_key)
    with pg_session_factory() as session:
        training = session.execute(select(TrainingSession)).scalars().first()
        turn = session.execute(select(Turn)).scalars().first()
        add_utterance(session, training, turn, "answer-01")
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_one_pending_turn_per_session(pg_session_factory, pg_clean):
    from career_sim.domain.models import Turn, TurnQuestionKind, TurnState

    with pg_session_factory() as session:
        _make_training(session)
        session.commit()
    with pg_session_factory() as session:
        training = session.execute(select(TrainingSession)).scalars().first()

        def add_turn(ordinal: int, state: str) -> None:
            session.add(
                Turn(
                    session_id=training.id,
                    ordinal=ordinal,
                    state=state,
                    modality=Modality.TEXT,
                    phase_code="impact_ack",
                    question_kind=TurnQuestionKind.OPENING,
                    question_text=f"第 {ordinal} 轮",
                )
            )

        add_turn(1, TurnState.ROLE_PENDING.value)
        session.flush()
        with pytest.raises(IntegrityError):
            add_turn(2, TurnState.ASR_PENDING.value)
            session.flush()
        session.rollback()

    # 已完成轮次不占未决名额。上面那段以 rollback 收尾，夹具需重新灌并 commit。
    with pg_session_factory() as session:
        _make_training(session)
        session.commit()
    with pg_session_factory() as session:
        training = session.execute(select(TrainingSession)).scalars().first()
        session.add(
            Turn(
                session_id=training.id,
                ordinal=1,
                state=TurnState.COMPLETE.value,
                modality=Modality.TEXT,
                phase_code="impact_ack",
                question_kind=TurnQuestionKind.OPENING,
                question_text="第 1 轮",
            )
        )
        session.add(
            Turn(
                session_id=training.id,
                ordinal=2,
                state=TurnState.ROLE_PENDING.value,
                modality=Modality.TEXT,
                phase_code="impact_ack",
                question_kind=TurnQuestionKind.PROBE,
                question_text="第 2 轮",
            )
        )
        session.flush()
        session.commit()


def test_report_snapshot_unique(pg_session_factory, pg_clean):
    from datetime import datetime, timedelta

    from career_sim.domain.models import (
        AssessmentSnapshot,
        Modality,
        Principal,
        PrincipalKind,
        Quality,
        Report,
        ReportStatus,
        SessionState,
        TrainingSession,
    )

    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    with pg_session_factory() as session:
        principal = Principal(kind=PrincipalKind.ACCOUNT)
        session.add(principal)
        session.flush()
        release = _make_release(session)
        training = TrainingSession(
            principal_id=principal.id,
            release_id=release.id,
            state=SessionState.SUBMITTED.value,
            revision=2,
            modality=Modality.TEXT,
            phase_code="next_update",
            expires_at=now + timedelta(hours=1),
        )
        session.add(training)
        session.flush()
        snapshot = AssessmentSnapshot(
            session_id=training.id,
            principal_id=principal.id,
            release_id=release.id,
            rubric_version_id=release.rubric_version_id,
            prompt_version_id=release.prompt_version_id,
            scorer_policy_version="1.0.0",
            provider_profile={},
            answer_utterance_ids=[],
            content_digest="sha256:" + "1" * 64,
        )
        session.add(snapshot)
        session.flush()
        report = Report(
            snapshot_id=snapshot.id,
            session_id=training.id,
            principal_id=principal.id,
            release_id=release.id,
            status=ReportStatus.PUBLISHED.value,
            quality=Quality.PARTIAL,
        )
        session.add(report)
        session.flush()
        session.commit()

        with pytest.raises(IntegrityError):
            session.add(
                Report(
                    snapshot_id=snapshot.id,
                    session_id=training.id,
                    principal_id=principal.id,
                    release_id=release.id,
                    status=ReportStatus.DRAFT.value,
                    quality=Quality.PARTIAL,
                )
            )
            session.flush()
        session.rollback()


def test_assessment_sample_slot_unique(pg_session_factory, pg_clean):
    from datetime import datetime, timedelta
    from decimal import Decimal

    from career_sim.domain.models import (
        AssessmentSample,
        AssessmentSnapshot,
        Modality,
        Principal,
        PrincipalKind,
        SampleKind,
        SampleStatus,
        SessionState,
        TrainingSession,
    )

    now = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
    with pg_session_factory() as session:
        principal = Principal(kind=PrincipalKind.ACCOUNT)
        session.add(principal)
        session.flush()
        release = _make_release(session)
        training = TrainingSession(
            principal_id=principal.id,
            release_id=release.id,
            state=SessionState.SUBMITTED.value,
            revision=2,
            modality=Modality.TEXT,
            phase_code="next_update",
            expires_at=now + timedelta(hours=1),
        )
        session.add(training)
        session.flush()
        snapshot = AssessmentSnapshot(
            session_id=training.id,
            principal_id=principal.id,
            release_id=release.id,
            rubric_version_id=release.rubric_version_id,
            prompt_version_id=release.prompt_version_id,
            scorer_policy_version="1.0.0",
            provider_profile={},
            answer_utterance_ids=[],
            content_digest="sha256:" + "2" * 64,
        )
        session.add(snapshot)
        session.flush()

        def add_sample(slot: str) -> None:
            session.add(
                AssessmentSample(
                    snapshot_id=snapshot.id,
                    slot=slot,
                    kind=SampleKind.PRIMARY,
                    judge_provider="mock",
                    judge_model_id="mock-judge-a-v1",
                    judge_temperature=Decimal("0.20"),
                    request_key=f"key-{slot}",
                    status=SampleStatus.SUCCEEDED.value,
                )
            )

        add_sample("primary")
        session.flush()
        with pytest.raises(IntegrityError):
            add_sample("primary")
            session.flush()
        session.rollback()
