"""活跃 PostgreSQL 的物理隐私清理、范围隔离、重入与事务回滚。

仅造合成数据库行；无真实账号/供应商/音频文件，不声称清除了导出文件、备份
或外部供应商副本，也不覆盖备份恢复后的删除水位重放。
"""

from __future__ import annotations

import copy
import hashlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from career_sim.clock import FixedClock
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    Account,
    AssessmentSample,
    AssessmentSnapshot,
    AudioStaging,
    AuditEvent,
    ConsentEvent,
    CriterionResult,
    EvidenceSpan,
    ExportBatch,
    IdempotencyRecord,
    Job,
    LoginSession,
    Principal,
    PrivacyRequest,
    Release,
    Report,
    StudyEnrollment,
    StudySlot,
    TrainingSession,
    Turn,
    Utterance,
)
from career_sim.jobs.lease import LeaseLostError, WritebackRejection
from career_sim.jobs.queue import EnqueueRequest, JobQueue
from career_sim.jobs.worker import JobContext
from career_sim.textutil import text_digest
from career_sim.usecases import privacy
from career_sim.usecases.identity import request_account_deletion
from career_sim.usecases.training import delete_session
from career_sim.worker.handlers import PurgePrivacyHandler

pytestmark = pytest.mark.postgres

NOW = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)


def _hash(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _idempotency(session, principal_id, key, path, body):
    row = IdempotencyRecord(
        principal_id=principal_id, method="POST", path=path, idempotency_key=key,
        request_digest=_hash(key), response_status=201, response_body=body,
        expires_at=NOW + timedelta(days=1),
    )
    session.add(row)
    session.flush()
    return row.id


def _training_bundle(session, owner, release, label, queue):
    raw = f"合成原文-{label}：我会在周四确认延期两天后的验收安排。"
    training = TrainingSession(
        principal_id=owner.principal_id, release_id=release.id, state="REPORT_READY",
        revision=3, modality="text", phase_code="impact_ack",
        expires_at=NOW + timedelta(hours=1), submitted_at=NOW, report_ready_at=NOW,
    )
    session.add(training)
    session.flush()
    turn = Turn(
        session_id=training.id, ordinal=1, state="COMPLETE", modality="text",
        role_mode="model", phase_code="impact_ack", question_kind="opening",
        question_text=f"合成问题-{label}", completed_at=NOW,
    )
    session.add(turn)
    session.flush()
    answer = Utterance(
        session_id=training.id, turn_id=turn.id, speaker="student",
        utterance_key="answer-01", ordinal=1, kind="student_confirmed", source="typed",
        text=raw, text_digest=text_digest(raw),
        segments=[{"segmentId": "s1", "text": raw, "startCp": 0, "endCp": len(raw)}],
    )
    role = Utterance(
        session_id=training.id, turn_id=turn.id, speaker="role", utterance_key="role-01",
        ordinal=1, kind="role_reply", source="role_model", text=f"合成角色回复-{label}",
        text_digest=text_digest(label), segments=[],
    )
    audio = AudioStaging(
        session_id=training.id, turn_id=turn.id, storage_key=f"synthetic/{label}",
        detected_mime="audio/webm", detected_format="webm", size_bytes=16,
        duration_ms=100, checksum_sha256=_hash(label), status="processed",
        ttl_expires_at=NOW + timedelta(hours=1),
    )
    snapshot = AssessmentSnapshot(
        session_id=training.id, principal_id=owner.principal_id, release_id=release.id,
        rubric_version_id=release.rubric_version_id, prompt_version_id=release.prompt_version_id,
        scorer_policy_version="1.0.0", provider_profile={"status": "simulated"},
        answer_utterance_ids=["answer-01"], content_digest="sha256:" + _hash(raw),
    )
    session.add_all([answer, role, audio, snapshot])
    session.flush()
    samples = [AssessmentSample(
        snapshot_id=snapshot.id, slot=slot, kind=slot, judge_provider="mock",
        judge_model_id="synthetic-judge", judge_temperature=0.2,
        request_key=f"synthetic-{label}-{slot}", status="succeeded",
        raw_output={"syntheticOriginal": raw},
        parsed={"accepted": [{"code": "D1.1", "finding": raw}], "rejected": []},
        accepted_count=1, completed_at=NOW,
    ) for slot in ("primary", "resample")]
    report = Report(
        snapshot_id=snapshot.id, session_id=training.id, principal_id=owner.principal_id,
        release_id=release.id, status="published", quality="partial", overall_score=None,
        coverage={"syntheticOriginal": raw}, published_at=NOW,
    )
    session.add_all([*samples, report])
    session.flush()
    criterion = CriterionResult(
        report_id=report.id, dimension_code="D1", criterion_code="D1.1",
        status="observed", dimension_status="observed", level=4,
        finding=raw, action=f"合成建议-{label}", example=f"合成示范-{label}",
    )
    session.add(criterion)
    session.flush()
    evidence = EvidenceSpan(
        criterion_result_id=criterion.id, report_id=report.id, session_id=training.id,
        turn_id=turn.id, utterance_id=answer.id, segment_id="s1", quote=raw,
        start_cp=0, end_cp=len(raw), text_digest=text_digest(raw),
    )
    slot = StudySlot(
        enrollment_id=owner.enrollment_id, timepoint_code=label, slot_type="practice",
        session_id=training.id, completed_at=NOW,
    )
    session.add_all([evidence, slot])
    session.flush()
    jobs = []
    for job_type, state in (("training.actor_turn", "pending"), ("assessment.report_build", "succeeded")):
        job, created = queue.enqueue(session, EnqueueRequest(
            job_type, f"synthetic:{label}:{job_type}", {"sessionId": str(training.id)},
            target_kind="training_session", target_id=training.id,
        ))
        assert created
        job.state = state
        if state == "succeeded":
            job.result = {"syntheticOriginal": raw}
            job.finished_at = NOW
        jobs.append(job)
    # 四种旧回执副本：规范路径、API 前缀路径、创建回执 sessionId、创建回执 id。
    # 不调用 API，也不重复父任务负责的 API 幂等行为测试。
    sid = str(training.id)
    idem_ids = [
        _idempotency(session, owner.principal_id, f"{label}-{suffix}", path, body)
        for suffix, path, body in (
            ("turn", f"/sessions/{sid}/turns", {"text": raw}),
            ("export", f"/api/v1/sessions/{sid}/report/export", {"quote": raw}),
            ("create", "/sessions", {"sessionId": sid, "text": raw}),
            ("create-api", "/api/v1/sessions", {"id": sid, "text": raw}),
        )
    ]
    session.flush()
    return SimpleNamespace(
        session_id=training.id, raw=raw, slot_id=slot.id,
        idem_refs=[(IdempotencyRecord, row_id) for row_id in idem_ids],
        refs=[
            (TrainingSession, training.id), (Turn, turn.id),
            (Utterance, answer.id), (Utterance, role.id), (AudioStaging, audio.id),
            (AssessmentSnapshot, snapshot.id),
            *((AssessmentSample, sample.id) for sample in samples),
            (Report, report.id), (CriterionResult, criterion.id), (EvidenceSpan, evidence.id),
            *((Job, job.id) for job in jobs),
        ],
    )


def _owner(session, label):
    principal = Principal(kind="account", display_alias=f"synthetic-{label}")
    session.add(principal)
    session.flush()
    account = Account(
        principal_id=principal.id, handle_norm=f"synthetic-{label}",
        handle_display=f"synthetic-{label}", password_hash="synthetic-unusable-hash",
    )
    login = LoginSession(
        principal_id=principal.id, token_hash=_hash(f"token-{label}"),
        csrf_token_hash=_hash(f"csrf-{label}"), issued_at=NOW, last_seen_at=NOW,
        idle_expires_at=NOW + timedelta(hours=1), absolute_expires_at=NOW + timedelta(days=1),
    )
    consents = [ConsentEvent(
        principal_id=principal.id, purpose=purpose, event_seq=1,
        granted=True, notice_version="1.0.0", occurred_at=NOW,
    ) for purpose in ("training_notice", "text_egress")]
    enrollment = StudyEnrollment(
        principal_id=principal.id, research_pseudonym_id=f"synthetic-{label}",
        protocol_version="1.0.0", measurement_timepoints=[], authorized_snapshot_ids=[],
    )
    export = ExportBatch(requested_by_principal_id=principal.id, scope={"synthetic": True})
    audit = AuditEvent(
        actor_principal_id=principal.id, action="synthetic.created", resource_kind="principal",
        resource_id=principal.id, occurred_at=NOW, event_metadata={"fixture": True},
    )
    session.add_all([account, login, *consents, enrollment, export, audit])
    session.flush()
    idem_id = _idempotency(
        session, principal.id, f"identity-{label}", "/api/v1/me/consents/text_egress",
        {"granted": True},
    )
    return SimpleNamespace(
        principal_id=principal.id, enrollment_id=enrollment.id, audit_id=audit.id,
        identity_refs=[
            (Account, account.id), (LoginSession, login.id),
            *((ConsentEvent, consent.id) for consent in consents),
            (StudyEnrollment, enrollment.id), (ExportBatch, export.id),
            (IdempotencyRecord, idem_id),
        ],
        bundles=[],
    )


def _all_refs(owner):
    return [
        (Principal, owner.principal_id), (AuditEvent, owner.audit_id), *owner.identity_refs,
        *(ref for bundle in owner.bundles for ref in [
            *bundle.refs, *bundle.idem_refs, (StudySlot, bundle.slot_id),
        ]),
    ]


def _capture(session, refs):
    result = {}
    for model, row_id in refs:
        row = session.get(model, row_id)
        assert row is not None, f"fixture missing: {model.__tablename__}/{row_id}"
        result[model, row_id] = {
            column.name: copy.deepcopy(getattr(row, column.name)) for column in model.__table__.columns
        }
    return result


def _assert_unchanged(session, captured):
    assert _capture(session, captured) == captured


def _assert_gone(session, refs):
    for model, row_id in refs:
        assert session.get(model, row_id) is None, f"not purged: {model.__tablename__}/{row_id}"


@pytest.fixture()
def env(pg_session_factory, pg_clean, pack, contracts):
    clock = FixedClock(NOW)
    queue = JobQueue(pg_session_factory, clock=clock, backoff_jitter_ratio=0)
    with pg_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        release = session.get(Release, seeded.release_id)
        owner = _owner(session, "target")
        other = _owner(session, "unrelated")
        owner.bundles = [
            _training_bundle(session, owner, release, f"target-{index}", queue)
            for index in (1, 2)
        ]
        other.bundles = [_training_bundle(session, other, release, "unrelated-1", queue)]
        # 即便路径恰好相同，清除 owner 的幂等副本也不能跨主体删掉 other 的回执。
        decoy_id = _idempotency(
            session, other.principal_id, "other-same-path",
            f"/api/v1/sessions/{owner.bundles[0].session_id}/turns",
            {"syntheticOriginal": other.bundles[0].raw},
        )
        other.identity_refs.append((IdempotencyRecord, decoy_id))
        session.commit()
    return SimpleNamespace(factory=pg_session_factory, clock=clock, queue=queue, owner=owner, other=other)


def _request(env, kind, *, bundle=None):
    with env.factory() as session:
        principal = session.get(Principal, env.owner.principal_id, with_for_update=True)
        if kind == "account_deletion":
            request_account_deletion(session, principal, now=env.clock.now())
        else:
            training = session.get(TrainingSession, bundle.session_id, with_for_update=True)
            delete_session(session, training=training, now=env.clock.now())
        session.commit()
        request = session.scalars(select(PrivacyRequest).where(
            PrivacyRequest.principal_id == principal.id, PrivacyRequest.kind == kind,
        )).one()
        return request.id


def _claim(env, request_id):
    claimed = env.queue.claim([privacy.PURGE_JOB_TYPE], "synthetic-purge", lease_seconds=120)
    assert len(claimed) == 1
    assert claimed[0].job.target_id == request_id
    return JobContext(claimed[0].job, claimed[0].lease_token, env.queue)


def _run(env, ctx):
    result = PurgePrivacyHandler(env.factory, clock=env.clock)(ctx)
    assert result.ok, result.error_detail
    env.queue.complete(ctx.job_id, ctx.lease_token, generation=ctx.job.generation, result=result.result)
    return result


def _completion(session, env, request_id, count):
    request = session.get(PrivacyRequest, request_id)
    assert request.status == "completed"
    assert request.completed_at == env.clock.now()
    assert request.requested_at == NOW
    assert request.due_at == NOW + timedelta(hours=24)
    assert request.receipt == {
        "activeDatabasePurged": True,
        "sessionsPurged": count,
        "retained": ["disabled_principal_tombstone", "privacy_receipt", "audit_metadata"],
        "excludes": ["user_exports", "backups", "external_provider_copies"],
    }
    events = session.scalars(select(AuditEvent).where(
        AuditEvent.action == "privacy.purge_completed", AuditEvent.resource_id == request_id,
    )).all()
    assert len(events) == 1
    assert events[0].actor_principal_id == env.owner.principal_id
    assert events[0].event_metadata == {"kind": request.kind, "sessionsPurged": count}
    for bundle in env.owner.bundles:
        assert bundle.raw not in str(request.receipt)
        assert bundle.raw not in str(events[0].event_metadata)
    assert session.get(AuditEvent, env.owner.audit_id) is not None


def test_account_purge_removes_full_graph_but_keeps_tombstone_receipt_and_audit(env):
    with env.factory() as session:
        unrelated = _capture(session, _all_refs(env.other))
    request_id = _request(env, "account_deletion")
    ctx = _claim(env, request_id)
    result = _run(env, ctx)
    assert result.result["sessionsPurged"] == 2

    with env.factory() as session:
        _assert_gone(session, env.owner.identity_refs)
        for bundle in env.owner.bundles:
            _assert_gone(session, [*bundle.refs, *bundle.idem_refs, (StudySlot, bundle.slot_id)])
        principal = session.get(Principal, env.owner.principal_id)
        assert principal.disabled_at == NOW
        assert principal.display_alias is None
        assert principal.kind == "account"
        assert principal.revision == 2
        _completion(session, env, request_id, 2)
        assert session.get(Job, ctx.job_id).state == "succeeded"
        _assert_unchanged(session, unrelated)
        retained = _capture(session, [
            (Principal, principal.id), (PrivacyRequest, request_id),
            *[(AuditEvent, row.id) for row in session.scalars(select(AuditEvent)).all()],
        ])

    # 模拟完成后作业重投：新 generation 仍只返回完成回执，不重复审计/改完成时间。
    env.clock.advance(30)
    with env.factory() as session:
        job, created = env.queue.enqueue_next_generation(session, EnqueueRequest(
            privacy.PURGE_JOB_TYPE, ctx.job.logical_key, dict(ctx.job.payload),
            target_kind="privacy_request", target_id=request_id,
        ))
        assert created
        assert job.generation == ctx.job.generation + 1
        session.commit()
    replay = _run(env, _claim(env, request_id))
    assert replay.result == {"skipped": "already_purged"}
    with env.factory() as session:
        _assert_unchanged(session, retained)
        _assert_unchanged(session, unrelated)


def test_session_purge_clears_raw_idempotency_copies_and_preserves_sibling_session(env):
    target, sibling = env.owner.bundles
    with env.factory() as session:
        preserved = _capture(session, [
            (Principal, env.owner.principal_id), (AuditEvent, env.owner.audit_id),
            *env.owner.identity_refs, *sibling.refs, *sibling.idem_refs,
            (StudySlot, sibling.slot_id), *_all_refs(env.other),
        ])
    request_id = _request(env, "session_deletion", bundle=target)
    result = _run(env, _claim(env, request_id))
    assert result.result["sessionsPurged"] == 1

    with env.factory() as session:
        _assert_gone(session, [*target.refs, *target.idem_refs])
        # 会话级删除只解除研究槽位的会话引用，不删除主体/研究登记/其他训练。
        assert session.get(StudySlot, target.slot_id).session_id is None
        assert session.get(Principal, env.owner.principal_id).disabled_at is None
        _completion(session, env, request_id, 1)
        _assert_unchanged(session, preserved)


def test_open_session_deletion_scopes_merge_without_duplicate_request_or_job(env):
    first, second = env.owner.bundles
    request_id = _request(env, "session_deletion", bundle=first)
    with env.factory() as session:
        first_job = session.scalars(select(Job).where(Job.job_type == privacy.PURGE_JOB_TYPE)).one()
        first_job_id = first_job.id
    env.clock.advance(10)
    assert _request(env, "session_deletion", bundle=second) == request_id
    with env.factory() as session:
        duplicate = privacy.enqueue_privacy_request(
            session, principal_id=env.owner.principal_id, kind="session_deletion",
            now=env.clock.now(), scope={"sessionIds": [str(second.session_id), str(first.session_id)]},
        )
        session.commit()
        assert duplicate.id == request_id
        assert duplicate.scope == {"sessionIds": sorted([str(first.session_id), str(second.session_id)])}
        assert duplicate.requested_at == NOW
        assert duplicate.due_at == NOW + timedelta(hours=24)
        assert len(session.scalars(select(PrivacyRequest)).all()) == 1
        purge_jobs = session.scalars(select(Job).where(Job.job_type == privacy.PURGE_JOB_TYPE)).all()
        assert [row.id for row in purge_jobs] == [first_job_id]
        unrelated = _capture(session, _all_refs(env.other))
    ctx = _claim(env, request_id)
    handler = PurgePrivacyHandler(env.factory, clock=env.clock)
    result = handler(ctx)
    assert result.ok
    assert result.result["sessionsPurged"] == 2
    # 业务事务已完成而 queue.complete 尚未写回的重入窗口也必须幂等。
    repeated = handler(ctx)
    assert repeated.ok
    assert repeated.result == {"skipped": "already_purged"}
    env.queue.complete(ctx.job_id, ctx.lease_token, result=result.result)
    with env.factory() as session:
        for bundle in env.owner.bundles:
            _assert_gone(session, [*bundle.refs, *bundle.idem_refs])
            assert session.get(StudySlot, bundle.slot_id).session_id is None
        _completion(session, env, request_id, 2)
        _assert_unchanged(session, unrelated)


@pytest.mark.parametrize("kind", ["account_deletion", "session_deletion"])
def test_purge_failure_rolls_back_all_rows_and_retries_with_new_lease(env, monkeypatch, kind):
    target = env.owner.bundles[0]
    request_id = _request(env, kind, bundle=target)
    ctx = _claim(env, request_id)
    with env.factory() as session:
        before = _capture(session, [
            *_all_refs(env.owner), *_all_refs(env.other), (PrivacyRequest, request_id),
        ])
    original = privacy.record_completion

    def fail_after_deletes_and_receipt(session, request, **kwargs):
        original(session, request, **kwargs)
        session.flush()  # 连完成回执与完成审计也已发 SQL，仍须随整个清除事务回滚。
        raise RuntimeError("synthetic failure after physical deletes")

    with monkeypatch.context() as patch:
        patch.setattr(privacy, "record_completion", fail_after_deletes_and_receipt)
        with pytest.raises(RuntimeError, match="synthetic failure after physical deletes"):
            PurgePrivacyHandler(env.factory, clock=env.clock)(ctx)
    with env.factory() as session:
        _assert_unchanged(session, before)
        assert session.scalars(select(AuditEvent).where(
            AuditEvent.action == "privacy.purge_completed",
        )).all() == []
        assert session.get(Job, ctx.job_id).state == "leased"

    env.queue.fail(
        ctx.job_id, ctx.lease_token, error_code="synthetic_cleanup_failure",
        retryable=True, generation=ctx.job.generation,
    )
    env.clock.advance(60)
    retry_ctx = _claim(env, request_id)
    assert retry_ctx.job_id == ctx.job_id
    assert retry_ctx.job.attempts == 2
    assert retry_ctx.lease_token != ctx.lease_token
    result = _run(env, retry_ctx)
    expected = 2 if kind == "account_deletion" else 1
    assert result.result["sessionsPurged"] == expected
    with env.factory() as session:
        purged = env.owner.bundles if kind == "account_deletion" else [target]
        for bundle in purged:
            _assert_gone(session, [*bundle.refs, *bundle.idem_refs])
        _completion(session, env, request_id, expected)
        assert session.get(Job, ctx.job_id).state == "succeeded"


def test_expired_purge_lease_cannot_delete_or_complete_request(env):
    request_id = _request(env, "account_deletion")
    ctx = _claim(env, request_id)
    with env.factory() as session:
        before = _capture(session, [
            *_all_refs(env.owner), *_all_refs(env.other), (PrivacyRequest, request_id),
        ])
        session.get(Job, ctx.job_id).lease_until = NOW - timedelta(seconds=1)
        session.commit()
    with pytest.raises(LeaseLostError) as rejected:
        PurgePrivacyHandler(env.factory, clock=env.clock)(ctx)
    assert rejected.value.reason == WritebackRejection.LEASE_EXPIRED
    with env.factory() as session:
        _assert_unchanged(session, before)
        assert session.scalars(select(AuditEvent).where(
            AuditEvent.action == "privacy.purge_completed",
        )).all() == []
    assert env.queue.reap_expired_leases([privacy.PURGE_JOB_TYPE]) == 1
    retry = _claim(env, request_id)
    assert retry.job.attempts == 2
    assert _run(env, retry).result["sessionsPurged"] == 2


def test_account_purge_requires_disabled_principal_before_removing_any_rows(env):
    with env.factory() as session:
        request = privacy.enqueue_privacy_request(
            session, principal_id=env.owner.principal_id, kind="account_deletion",
            now=NOW, scope={"sessions": True, "reports": True, "consents": True},
        )
        session.commit()
        request_id = request.id
        before = _capture(session, [
            *_all_refs(env.owner), *_all_refs(env.other), (PrivacyRequest, request_id),
        ])
    ctx = _claim(env, request_id)
    result = PurgePrivacyHandler(env.factory, clock=env.clock)(ctx)
    assert not result.ok
    assert not result.retryable
    assert result.error_code == "principal_not_disabled"
    with env.factory() as session:
        _assert_unchanged(session, before)
    # 真正受理账号删除后，同一个待处理请求可以安全执行。
    assert _request(env, "account_deletion") == request_id
    assert _run(env, ctx).result["sessionsPurged"] == 2
