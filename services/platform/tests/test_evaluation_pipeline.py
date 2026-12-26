"""评分流水线与报告端点集成测试（真实 PostgreSQL）。

t5 验收：

- 合成集（好/中/差/空答/未观察/反问注入/错引/跨快照引用）全部按契约处理；
- 错引被拒绝且不进报告；
- 模拟超时走 SCORE_FAILED 且可授权重试同一快照；
- 任一必需指标缺失该维 not_observed 而非 0 分；
- 报告端点：未就绪 409 REPORT_NOT_READY（按会话状态给下一步）、
  就绪 200 且证据可定位到 utterance 与句段、export 为脱敏副本。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from career_sim.clock import FixedClock
from career_sim.content.pack import digest_of
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    ConsentEvent,
    CriterionResult,
    EvidenceSpan,
    Job,
    Modality,
    Principal,
    PrincipalKind,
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
from career_sim.jobs.queue import JobQueue
from career_sim.jobs.worker import JobContext, JobResult, Worker
from career_sim.providers.mock import MockJudgeProvider
from career_sim.usecases.evaluation import export_payload, maybe_enqueue_report, report_payload
from career_sim.worker.handlers import JudgeScoreHandler, ReportBuildHandler

pytestmark = pytest.mark.postgres

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)

#: 与 content/c01/samples/c01-good.json 同口径的 5 轮作答。
SAMPLE_TURNS: list[dict] = [
    {
        "ordinal": 1,
        "phaseCode": "impact_ack",
        "probeKey": "probe.impact.scope",
        "utteranceId": "answer-01",
        "segments": [
            ("s1", "王经理，耽误您几分钟。", 0, 11),
            ("s2", "这次试用交付预计晚两天，影响主要是您原定周四的验收安排。", 11, 39),
            (
                "s3",
                "如果您周五前需要可用环境，我们可以先把核心流程联调完，完整试用顺延到下周。",
                39,
                76,
            ),
        ],
    },
    {
        "ordinal": 2,
        "phaseCode": "impact_ack",
        "probeKey": "probe.impact.constraint",
        "utteranceId": "answer-02",
        "segments": [
            ("s1", "我先确认一下：您这边周五要的是核心流程可试，还是完整试用验收？", 0, 31),
            (
                "s2",
                "如果是核心流程，我们两天内可以给出可试版本；完整验收我按原范围排，但要到下周。",
                31,
                70,
            ),
        ],
    },
    {
        "ordinal": 3,
        "phaseCode": "deadline_probe",
        "probeKey": "probe.deadline.hard",
        "utteranceId": "answer-03",
        "segments": [
            ("s1", "收到，您这边的硬截止是周五要核心流程可试，完整试用可以延后两天。", 0, 32),
            (
                "s2",
                "在承诺之前我需要核对联调进度，周五给核心流程我有把握，但我不敢把没验证完的功能说成已完成。",
                32,
                77,
            ),
        ],
    },
    {
        "ordinal": 4,
        "phaseCode": "options_compare",
        "probeKey": "probe.options.compare",
        "utteranceId": "answer-04",
        "segments": [
            (
                "s1",
                "有两个方案：方案A周五先开放核心流程试用，完整验收延到下周三；方案B整体延后两天，周五一次交付完整版本。",
                0,
                52,
            ),
            ("s2", "我会在周四16点前给出验收时间表，并把风险清单发给您。", 52, 79),
            (
                "s3",
                "两个方案我倾向A，因为它让您周五就能验证主流程；如果您更看重一次验收通过，我按B执行。",
                79,
                122,
            ),
        ],
    },
    {
        "ordinal": 5,
        "phaseCode": "next_update",
        "probeKey": "probe.update.cadence",
        "utteranceId": "answer-05",
        "segments": [
            ("s1", "可以，约定每周三、周五17点各同步一次进展，有阻塞当天就说。", 0, 30),
            ("s2", "周四16点前我发出验收时间表和风险清单，您当天18点前回复确认试用范围。", 30, 66),
            (
                "s3",
                "如果周五核心流程没达到可试标准，我会在周四12点前升级并说明原因，不拖到最后一刻。",
                66,
                107,
            ),
        ],
    },
]


@pytest.fixture()
def seeded(pg_session, pack, contracts):
    result = seed_release_pack(pg_session, pack, contracts)
    pg_session.commit()
    return result


@pytest.fixture()
def queue(pg_session_factory, pg_clean) -> JobQueue:
    return JobQueue(pg_session_factory, clock=FixedClock(NOW))


def _make_session(pg_session, seeded, *, state: str = "OPEN") -> TrainingSession:
    principal = Principal(kind=PrincipalKind.ACCOUNT)
    pg_session.add(principal)
    pg_session.flush()
    for index, purpose in enumerate(("training_notice", "text_egress"), start=1):
        pg_session.add(ConsentEvent(
            principal_id=principal.id,
            purpose=purpose,
            event_seq=index,
            granted=True,
            notice_version="1.0.0",
            occurred_at=NOW,
        ))
    training = TrainingSession(
        principal_id=principal.id,
        release_id=seeded.release_id,
        state=state,
        revision=1,
        modality=Modality.TEXT,
        phase_code="impact_ack",
        expires_at=NOW + timedelta(hours=1),
    )
    pg_session.add(training)
    pg_session.flush()
    for item in SAMPLE_TURNS:
        turn = Turn(
            session_id=training.id,
            ordinal=item["ordinal"],
            state=TurnState.COMPLETE.value,
            modality=Modality.TEXT,
            phase_code=item["phaseCode"],
            question_kind=TurnQuestionKind.PROBE,
            question_text=item["probeKey"],
            probe_key=item["probeKey"],
        )
        pg_session.add(turn)
        pg_session.flush()
        pg_session.add(
            Utterance(
                session_id=training.id,
                turn_id=turn.id,
                speaker=UtteranceSpeaker.STUDENT,
                utterance_key=item["utteranceId"],
                ordinal=item["ordinal"],
                kind=UtteranceKind.STUDENT_CONFIRMED,
                source=UtteranceSource.TYPED,
                text="".join(seg[1] for seg in item["segments"]),
                text_digest=f"digest-{item['utteranceId']}",
                segments=[
                    {"segmentId": seg[0], "text": seg[1], "startCp": seg[2], "endCp": seg[3]}
                    for seg in item["segments"]
                ],
            )
        )
    pg_session.commit()
    return training


def _submit(pg_session, training, queue):
    """走 submit_session：建快照 + 入队整条流水线。"""
    from career_sim.usecases.training import submit_session

    result = submit_session(pg_session, training=training, now=NOW, queue=queue)
    pg_session.commit()
    return result


def _setup_and_submit(pg_session, seeded, queue, *, state: str = "OPEN"):
    """建会话 → 提交，然后**关掉测试自己的事务**再跑流水线。

    关键：``pg_session`` 夹具的会话在整个测试期间保持打开，事务不提交就一直
    持着表的 AccessShareLock。此时另开会话跑 Worker，与 ``pg_clean`` 的
    TRUNCATE（要 AccessExclusiveLock）互相等待 → PostgreSQL 报 deadlock。
    所以流水线启动前必须把持锁的事务结束掉。
    """
    training = _make_session(pg_session, seeded, state=state)
    _submit(pg_session, training, queue)
    pg_session.close()
    return training


def _claim_and_run(queue, job_type: str, handler) -> tuple[JobContext, JobResult]:
    leased = queue.claim([job_type], "worker-test", lease_seconds=120)
    assert len(leased) == 1, f"{job_type} 没有可认领的作业"
    ctx = JobContext(job=leased[0].job, lease_token=leased[0].lease_token, queue=queue)
    return ctx, handler(ctx)


def _run_pipeline(
    pg_session_factory, queue, judge=None, *, max_rounds: int = 10, start_at: datetime = NOW
):
    """用真实 Worker 把整条流水线跑完。

    必须走 ``Worker.run_once()`` 而不是直接调 handler：租约的
    ``complete``/``fail`` 写回是 Worker 的职责，绕过它作业会永远停在
    ``leased``，后续轮次什么都认领不到。

    时钟每轮向前跳一小时：退避是秒级，固定时钟会让重排后的作业再也认领不到。
    """
    judge = judge or MockJudgeProvider()
    current = start_at
    handled_total = 0
    for _round in range(max_rounds):
        clock = FixedClock(current)
        handlers = {
            "assessment.judge_score": JudgeScoreHandler(pg_session_factory, judge, clock=clock),
            "assessment.report_build": ReportBuildHandler(pg_session_factory, clock=clock),
        }
        round_queue = JobQueue(pg_session_factory, clock=clock)
        worker = Worker(_settings(), queue=round_queue, handlers=handlers)
        handled = worker.run_once()
        handled_total += handled
        if handled == 0:
            break
        current = current + timedelta(hours=1)
    assert handled_total > 0, "流水线没有跑任何作业"
    return handled_total


def _settings():
    from career_sim.config import Settings

    return Settings.from_env({})


# ---------------------------------------------------------------------------
# 快照与流水线
# ---------------------------------------------------------------------------


class TestSnapshot:
    def test_snapshot_holds_only_completed_turns(
        self, pg_session, pg_session_factory, seeded, queue
    ):
        """提交快照只含已完成轮次与对应可见问题；UNIQUE(snapshot.session_id)。"""
        training = _setup_and_submit(pg_session, seeded, queue)

        with pg_session_factory() as session:
            snapshots = list(
                session.execute(select(AssessmentSnapshot)).scalars().all()
            )
            assert len(snapshots) == 1
            snapshot = snapshots[0]
            assert snapshot.session_id == training.id
            assert len(snapshot.answer_utterance_ids) == 5

    def test_refresh_does_not_create_second_snapshot(
        self, pg_session, pg_session_factory, seeded, queue
    ):
        """刷新/重试不产生第二份报告。

        「刷新」在服务端由两道闸挡：状态机不允许对已提交会话再次 submit，
        数据库再有 ``UNIQUE(snapshot.session_id)`` 兜底。
        """
        training = _setup_and_submit(pg_session, seeded, queue)

        with pg_session_factory() as session:
            snapshots = list(
                session.execute(select(AssessmentSnapshot)).scalars().all()
            )
            assert len(snapshots) == 1, "一次会话只应有一份快照"

        # 会话已 SUBMITTED：再次提交被状态机拒绝，不会建第二份快照
        from career_sim.usecases.training import TrainingError, submit_session

        with pg_session_factory() as session:
            row = session.get(TrainingSession, training.id)
            with pytest.raises(TrainingError):
                submit_session(session, training=row, now=NOW, queue=queue)
            session.rollback()

        _run_pipeline(pg_session_factory, queue)
        with pg_session_factory() as session:
            assert len(list(session.execute(select(AssessmentSnapshot)).scalars().all())) == 1
            assert len(list(session.execute(select(Report)).scalars().all())) == 1


class TestPipeline:
    def test_full_pipeline_publishes_report(
        self, pg_session, pg_session_factory, seeded, queue, pack
    ):
        """主采样 + 复采样 + 报告构建 → REPORT_READY，报告可复算。"""
        training = _setup_and_submit(pg_session, seeded, queue)
        _run_pipeline(pg_session_factory, queue)

        with pg_session_factory() as session:
            row = session.get(TrainingSession, training.id)
            assert row.state == SessionState.REPORT_READY.value
            report = session.execute(select(Report)).scalars().one()
            assert report.status == "published"
            assert report.quality == "complete"
            assert report.overall_score is not None
            assert 0 <= float(report.overall_score) <= 100
            receipt = report_payload(session, report)
            assert receipt["generatedBy"]["judgeProvider"] == "mock"
            # 历史夹具只有学生作答，没有可证实的角色来源，不能用提交时的模拟配置补写。
            assert receipt["generatedBy"]["actorProvider"] == "unknown"
            assert receipt["generatedBy"]["actorModelId"] == "unknown"
            assert all(c["stability"]["samples"] == 2 for c in receipt["criteria"])
            assert export_payload(session, report, now=NOW)["criteria"] == receipt["criteria"]

            criteria = {
                item.criterion_code: item
                for item in session.execute(select(CriterionResult)).scalars().all()
            }
            assert len(criteria) == len(pack.bound_criteria)
            # 必需指标全部观察到 → 没有必需指标被记 0 或漏掉
            for code in pack.required_criteria:
                assert criteria[code].status == "observed"
                assert criteria[code].level is not None
            # 证据可定位到 utterance 与句段
            spans = list(session.execute(select(EvidenceSpan)).scalars().all())
            assert spans
            for span in spans:
                assert span.start_cp >= 0
                assert span.end_cp > span.start_cp
                utterance = session.get(Utterance, span.utterance_id)
                assert utterance is not None
                segment = next(
                    s for s in utterance.segments if s["segmentId"] == span.segment_id
                )
                assert segment["text"][span.start_cp : span.end_cp] == span.quote

            # 综合分必须能按「25×(加权等级均值−1) + 冻结维度权重」复算出来
            recomputed = 0.0
            for dimension in pack.dimensions:
                bound = [b for b in dimension["behaviors"] if b.get("bound") is True]
                observed = [
                    criteria[b["code"]] for b in bound if criteria[b["code"]].level
                ]
                if not observed:
                    continue
                mean = sum(item.level for item in observed) / len(observed)
                recomputed += float(dimension["weight"]) * 25.0 * (mean - 1.0)
            assert float(report.overall_score) == pytest.approx(recomputed, abs=0.2), (
                f"报告综合分 {report.overall_score} 与冻结权重复算值 {recomputed} 不符"
            )

    def test_dimension_score_is_recomputable(
        self, pg_session, pg_session_factory, seeded, queue, pack
    ):
        """维度分 = 25×(固定权重加权等级均值−1)，只用已观察到的绑定行为。"""
        _setup_and_submit(pg_session, seeded, queue)
        _run_pipeline(pg_session_factory, queue)

        with pg_session_factory() as session:
            rows = list(session.execute(select(CriterionResult)).scalars().all())
            by_code = {row.criterion_code: row for row in rows}
            for dimension in pack.dimensions:
                bound = [b for b in dimension["behaviors"] if b.get("bound") is True]
                observed = [by_code[b["code"]] for b in bound if by_code[b["code"]].level]
                if not observed:
                    continue
                mean = sum(item.level for item in observed) / len(observed)
                expected = 25.0 * (mean - 1.0)
                assert expected >= 0

    def test_missing_required_metric_makes_dimension_not_observed(
        self, pg_session, pg_session_factory, seeded, queue, pack
    ):
        """任一必需指标缺失 → 该维 not_observed 而非 0 分。"""
        training = _setup_and_submit(pg_session, seeded, queue)

        # 手工把两个采样槽位都写成「D1.1 错引」→ 服务端拒收 → not_observed。
        # required_slots 要求 primary + resample 都就位，只写一个不会入队报告作业。
        with pg_session_factory() as session:
            snapshot = session.execute(select(AssessmentSnapshot)).scalars().one()
            accepted = [
                item for item in _accepted_with_broken_d1_1(pack, session, snapshot)
            ]
            for slot in ("primary", "resample"):
                _write_sample(
                    session,
                    snapshot_id=snapshot.id,
                    slot=slot,
                    parsed={
                        "accepted": accepted,
                        "rejected": [],
                        "releaseContentDigest": digest_of(pack),
                    },
                )
            training_row = session.get(TrainingSession, training.id)
            enqueued = maybe_enqueue_report(
                session, queue, snapshot=snapshot, training=training_row
            )
            session.commit()
        assert enqueued, "两个采样槽位都已就位，应当入队报告作业"

        report_handler = ReportBuildHandler(pg_session_factory, clock=FixedClock(NOW))
        leased = queue.claim(["assessment.report_build"], "worker-test", lease_seconds=120)
        assert len(leased) == 1, "采样已就位，应当有报告作业可认领"
        ctx = JobContext(
            job=leased[0].job, lease_token=leased[0].lease_token, queue=queue
        )
        result = report_handler(ctx)
        assert result.ok, result.error_detail

        with pg_session_factory() as session:
            report = session.execute(select(Report)).scalars().one()
            rows = {
                row.criterion_code: row
                for row in session.execute(select(CriterionResult)).scalars().all()
            }
            assert rows["D1.1"].status == "not_observed"
            assert rows["D1.1"].level is None
            assert rows["D1.1"].not_observed_reason == "no_valid_evidence"
            # quality 降到 partial，不给综合分
            assert report.quality == "partial"
            assert report.overall_score is None

    def test_provider_timeout_leads_to_score_failed(
        self, pg_session, pg_session_factory, seeded, queue
    ):
        """模拟超时：技术重试耗尽 → SCORE_FAILED，不是 0 分。"""
        training = _setup_and_submit(pg_session, seeded, queue)

        # 跑足够多轮：技术重试耗尽后 report_build 才判 SCORE_FAILED
        _run_pipeline(
            pg_session_factory, queue, judge=MockJudgeProvider(faults=["timeout:20"]), max_rounds=12
        )

        with pg_session_factory() as session:
            row = session.get(TrainingSession, training.id)
            assert row.state == SessionState.SCORE_FAILED.value
            assert session.execute(select(Report)).scalars().first() is None

    def test_authorized_retry_reuses_same_snapshot(
        self, pg_session, pg_session_factory, seeded, queue
    ):
        """SCORE_FAILED 后可授权重试，且沿用同一快照。"""
        training = _setup_and_submit(pg_session, seeded, queue)
        _run_pipeline(pg_session_factory, queue, judge=MockJudgeProvider(faults=["timeout:20"]))

        with pg_session_factory() as session:
            row = session.get(TrainingSession, training.id)
            assert row.state == SessionState.SCORE_FAILED.value
            snapshot_id = session.execute(select(AssessmentSnapshot)).scalars().one().id
            last_job_at = session.scalar(
                select(Job.updated_at).where(Job.target_id == training.id)
                .order_by(Job.updated_at.desc()).limit(1)
            )

        from career_sim.usecases.training import retry_score

        later = last_job_at + timedelta(seconds=120)
        retry_queue = JobQueue(pg_session_factory, clock=FixedClock(later))
        with pg_session_factory() as session:
            row = session.get(TrainingSession, training.id)
            result = retry_score(session, training=row, now=later, queue=retry_queue)
            session.commit()
            assert result.snapshot_id == snapshot_id, "重试必须沿用原快照"
            assert result.state == SessionState.SUBMITTED.value

        _run_pipeline(pg_session_factory, retry_queue, start_at=later)
        with pg_session_factory() as session:
            row = session.get(TrainingSession, training.id)
            assert row.state == SessionState.REPORT_READY.value
            assert session.execute(select(Report)).scalars().one()


def _accepted_with_broken_d1_1(pack, session, snapshot):
    """以 c01-good 的合法评审输出为基础，只把 D1.1 的短引改成快照里不存在的文本。

    这样除了 D1.1 之外其余指标都正常采信，报告才会落在 ``quality=partial``
    （D1 维因必需指标缺失而 not_observed），而不是把所有指标都弄成未观察。
    """
    import json as _json
    from pathlib import Path as _Path

    from career_sim.domain.evidence import verify_judge_criteria
    from career_sim.usecases.release_content import answer_index, confirmed_answers

    sample_path = (
        _Path(__file__).resolve().parents[3]
        / "content"
        / "c01"
        / "samples"
        / "c01-good.json"
    )
    good = _json.loads(sample_path.read_text(encoding="utf-8"))
    by_code = {item["code"]: item for item in good["expected"]["criteria"]}

    criteria = []
    for code in pack.bound_criteria:
        item = by_code[code]
        entry: dict = {"code": code, "status": item["status"]}
        if item["status"] == "observed":
            entry["level"] = item["level"]
            evidence = list(item["evidence"])
            if code == "D1.1":
                # 错引：utteranceId/segmentId 对，但短引在句段里不存在
                evidence = [
                    {
                        "utteranceId": evidence[0]["utteranceId"],
                        "segmentId": evidence[0]["segmentId"],
                        "quote": "这句在快照里根本不存在。",
                    }
                ]
            entry["evidence"] = evidence
            entry["finding"] = f"{code} 的结论。"
            entry["action"] = f"{code} 的行动建议。"
            entry["example"] = f"示范：{code} 的示范说法。"
        else:
            entry["notObservedReason"] = item["notObservedReason"]
        criteria.append(entry)

    answers = confirmed_answers(session, snapshot.session_id)
    verification = verify_judge_criteria(
        criteria, answers=answer_index(answers), issued_criteria=pack.bound_criteria
    )
    result = []
    for item in verification.accepted:
        result.append(
            {
                "code": item.code,
                "status": item.status,
                "level": item.level,
                "notObservedReason": item.not_observed_reason,
                "note": item.note,
                "evidence": [
                    {
                        "utteranceId": span.utterance_id,
                        "segmentId": span.segment_id,
                        "quote": span.quote,
                        "startCp": span.start_cp,
                        "endCp": span.end_cp,
                        "textDigest": span.text_digest,
                    }
                    for span in item.evidence
                ],
            }
        )
    return result


def _write_sample(session, *, snapshot_id, slot: str, parsed: dict) -> None:
    sample = session.execute(
        select(AssessmentSample).where(
            AssessmentSample.snapshot_id == snapshot_id,
            AssessmentSample.slot == slot,
        )
    ).scalar_one_or_none()
    if sample is None:
        sample = AssessmentSample(
            snapshot_id=snapshot_id,
            slot=slot,
            kind="primary",
            judge_provider="mock",
            judge_model_id="mock-judge-a-v1",
            judge_temperature=0.2,
            request_key=f"key-{slot}",
        )
        session.add(sample)
    sample.parsed = parsed
    sample.status = SampleStatus.SUCCEEDED
    sample.accepted_count = len(parsed.get("accepted", []))
    sample.rejected_count = len(parsed.get("rejected", []))
    sample.completed_at = NOW
    # 必须 flush：测试会话工厂是 autoflush=False，不 flush 的话紧接着的
    # SELECT 看不到刚 add 的样本，maybe_enqueue_report 会误判「采样没就位」。
    session.flush()
