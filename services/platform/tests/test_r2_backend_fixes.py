"""Item 8 后端 R2 缺陷修复回归测试（SQLite，纯离线）。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import MetaData, select

from career_sim.clock import FixedClock
from career_sim.config import Settings
from career_sim.content.pack import digest_of
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    AuditEvent,
    Modality,
    ModelConnection,
    Principal,
    PrincipalKind,
    Release,
    SampleKind,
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
from career_sim.jobs.worker import JobContext
from career_sim.providers.credentials import WindowsCredentialStore
from career_sim.providers.profiles import provider_profile_digest
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderResolver
from career_sim.textutil import segment_text, text_digest
from career_sim.usecases import catalog, identity, privacy, training
from career_sim.usecases.evaluation import resolve_and_publish
from career_sim.worker.handlers import PurgePrivacyHandler, build_default_handlers

NOW = datetime(2026, 12, 6, 13, 0, tzinfo=UTC)


class _MemoryCredentials:
    available = True

    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.deleted_refs: list[str] = []

    def write(self, reference: str, secret: str) -> None:
        self.values[reference] = secret

    def read(self, reference: str) -> str | None:
        return self.values.get(reference)

    def delete(self, reference: str) -> None:
        self.deleted_refs.append(reference)
        self.values.pop(reference, None)


def test_identity_audit_events_populate_event_metadata_not_sqlalchemy_metadata(
    sqlite_session_factory,
) -> None:
    assert isinstance(AuditEvent.metadata, MetaData)

    with sqlite_session_factory() as session:
        reg = identity.register(
            session,
            handle="r2-audit-user",
            password="r2-audit-password-123",
            now=NOW,
        )
        identity.update_consent(
            session,
            reg.principal,
            purpose="training_notice",
            granted=True,
            notice_version=identity.NOTICE_VERSION,
            now=NOW,
        )
        identity.logout(session, reg.login_session, now=NOW)
        identity.login(
            session,
            handle="r2-audit-user",
            password="r2-audit-password-123",
            now=NOW,
        )
        guest_res = identity.guest(session, display_alias="审计访客", now=NOW)
        identity.request_account_deletion(session, reg.principal, now=NOW)
        session.commit()

        events = list(
            session.execute(select(AuditEvent).order_by(AuditEvent.occurred_at)).scalars().all()
        )
        assert len(events) >= 5
        actions = {ev.action for ev in events}
        assert {
            "principal.registered",
            "consent.granted",
            "principal.logout",
            "principal.login",
            "principal.guest",
            "principal.deletion_requested",
        } <= actions
        for ev in events:
            assert ev.event_metadata == {}
            assert ev.actor_principal_id in {reg.principal.id, guest_res.principal.id}


def test_purge_account_data_and_handlers_use_injected_credential_store(
    sqlite_session_factory, monkeypatch, tmp_path: Path
) -> None:
    def _forbid_windows_store(*_args, **_kwargs):
        raise AssertionError("WindowsCredentialStore 不应在注入自定义 CredentialStore 时被实例化")

    monkeypatch.setattr(WindowsCredentialStore, "__init__", _forbid_windows_store)

    store = _MemoryCredentials()
    store.write("cred-ref-actor", "secret-actor")
    store.write("cred-ref-asr", "secret-asr")

    with sqlite_session_factory() as session:
        p1 = Principal(kind=PrincipalKind.ACCOUNT, disabled_at=NOW)
        p2 = Principal(kind=PrincipalKind.ACCOUNT, disabled_at=NOW)
        session.add_all([p1, p2])
        session.flush()
        session.add_all(
            [
                ModelConnection(
                    principal_id=p1.id,
                    slot="actor",
                    protocol="chat_completions",
                    base_url="https://api.openai.com/v1",
                    model_id="gpt-4o-mini",
                    credential_ref="cred-ref-actor",
                    retired_refs=[],
                    revision=1,
                ),
                ModelConnection(
                    principal_id=p2.id,
                    slot="asr",
                    protocol="audio_transcriptions",
                    base_url="https://api.openai.com/v1",
                    model_id="whisper-1",
                    credential_ref="cred-ref-asr",
                    retired_refs=[],
                    revision=1,
                ),
            ]
        )
        session.commit()
        p1_id, p2_id = p1.id, p2.id

    # 1) 直接调用 privacy.purge_account_data 注入 MemoryCredentials
    with sqlite_session_factory() as session:
        p1_row = session.get(Principal, p1_id)
        assert p1_row is not None
        privacy.purge_account_data(
            session,
            p1_row,
            settings=tmp_path,
            credential_store=store,
        )
        session.commit()
        assert "cred-ref-actor" in store.deleted_refs
        assert "cred-ref-actor" not in store.values

    # 2) 通过 build_default_handlers + resolver.credential_store 注入 PurgePrivacyHandler
    settings = Settings.from_env({"PLATFORM_PROVIDER_MODE": "mock"})
    resolver = ProviderResolver(settings, credential_store=store)
    handlers = build_default_handlers(
        sqlite_session_factory,
        build_providers(settings),
        resolver=resolver,
        clock=FixedClock(NOW),
        settings=settings,
        audio_staging_dir=tmp_path,
    )
    purge_handler = handlers[PurgePrivacyHandler.job_type]
    assert isinstance(purge_handler, PurgePrivacyHandler)
    assert purge_handler._credential_store is store

    queue = JobQueue(sqlite_session_factory, clock=FixedClock(NOW))
    with sqlite_session_factory() as session:
        p2_row = session.get(Principal, p2_id)
        assert p2_row is not None
        req = privacy.enqueue_privacy_request(
            session,
            principal_id=p2_row.id,
            kind="account_deletion",
            now=NOW,
            scope={"sessions": True},
        )
        session.commit()
        req_id = req.id

    claimed = queue.claim([PurgePrivacyHandler.job_type], "r2-purge-worker", lease_seconds=60)
    assert len(claimed) == 1
    ctx = JobContext(claimed[0].job, claimed[0].lease_token, queue)
    res = purge_handler(ctx)
    assert res.ok, res.error_detail
    assert "cred-ref-asr" in store.deleted_refs
    assert "cred-ref-asr" not in store.values
    with sqlite_session_factory() as session:
        from career_sim.domain.models import PrivacyRequest

        pr = session.get(PrivacyRequest, req_id)
        assert pr is not None and pr.status == "completed"


def test_resolve_and_publish_counts_three_samples_when_adjudicated(
    sqlite_session_factory, pack, contracts
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        release = session.get(Release, seeded.release_id)
        assert release is not None
        principal = Principal(kind=PrincipalKind.ACCOUNT)
        session.add(principal)
        session.flush()
        training_row = TrainingSession(
            principal_id=principal.id,
            release_id=release.id,
            state=SessionState.SUBMITTED.value,
            revision=2,
            modality=Modality.TEXT.value,
            phase_code="impact_ack",
            expires_at=NOW + timedelta(hours=1),
            submitted_at=NOW,
        )
        session.add(training_row)
        session.flush()
        answer_text = "我会先明确告知交付延迟两天，并给出周四验收时间表。"
        turn = Turn(
            session_id=training_row.id,
            ordinal=1,
            state=TurnState.COMPLETE.value,
            modality=Modality.TEXT.value,
            phase_code="impact_ack",
            question_kind=TurnQuestionKind.OPENING,
            question_text="开场",
            completed_at=NOW,
        )
        session.add(turn)
        session.flush()
        session.add(
            Utterance(
                session_id=training_row.id,
                turn_id=turn.id,
                speaker=UtteranceSpeaker.STUDENT,
                utterance_key="answer-01",
                ordinal=1,
                kind=UtteranceKind.STUDENT_CONFIRMED,
                source=UtteranceSource.TYPED,
                text=answer_text,
                text_digest=text_digest(answer_text),
                segments=[seg.as_dict() for seg in segment_text(answer_text)],
            )
        )
        release_digest = digest_of(pack)
        profile_digest = provider_profile_digest(release.provider_profile)
        snapshot = AssessmentSnapshot(
            session_id=training_row.id,
            principal_id=principal.id,
            release_id=release.id,
            rubric_version_id=release.rubric_version_id,
            prompt_version_id=release.prompt_version_id,
            scorer_policy_version=release.scorer_policy_version,
            provider_profile=dict(release.provider_profile),
            answer_utterance_ids=["answer-01"],
            content_digest="sha256:" + "1" * 64,
            release_content_digest=release_digest,
            comparison_key=training_row.comparison_key,
        )
        session.add(snapshot)
        session.flush()

        for slot, kind in (
            ("primary", SampleKind.PRIMARY),
            ("resample", SampleKind.RESAMPLE),
            ("adjudicate", SampleKind.ADDITIONAL_REVIEW),
        ):
            session.add(
                AssessmentSample(
                    snapshot_id=snapshot.id,
                    slot=slot,
                    kind=kind,
                    judge_provider="mock",
                    judge_model_id="mock-judge",
                    judge_temperature=0.2,
                    request_key=f"rk-{slot}",
                    status=SampleStatus.SUCCEEDED.value,
                    raw_output={"slot": slot},
                    parsed={
                        "accepted": [],
                        "rejected": [],
                        "providerProfileDigest": profile_digest,
                        "releaseContentDigest": release_digest,
                    },
                    accepted_count=0,
                    completed_at=NOW,
                )
            )
        session.flush()

        out = resolve_and_publish(session, snapshot=snapshot, training=training_row, now=NOW)
        assert out["status"] == "published"
        assert out["payload"]["generatedBy"]["samples"] == 3


def test_catalog_list_scenarios_and_submit_session_regression(
    sqlite_session_factory, pack, contracts
) -> None:
    with sqlite_session_factory() as session:
        seeded = seed_release_pack(session, pack, contracts)
        listed = catalog.list_scenarios(session, cursor=None, limit=10)
        assert len(listed["items"]) == 1
        assert listed["items"][0]["dimensionCodes"]

        reg = identity.register(
            session,
            handle="r2-submit-user",
            password="r2-submit-password-123",
            now=NOW,
        )
        for purpose in ("training_notice", "text_egress"):
            identity.update_consent(
                session,
                reg.principal,
                purpose=purpose,
                granted=True,
                notice_version=identity.NOTICE_VERSION,
                now=NOW,
            )
        ts = training.create_session(
            session,
            principal_id=reg.principal.id,
            scenario_id="c01",
            release_id=str(seeded.release_id),
            modality="text",
            now=NOW,
            creation_key="r2-submit-key",
        )
        release = session.get(Release, seeded.release_id)
        assert release is not None
        for ord_idx in range(1, max(1, pack.min_completed_turns) + 1):
            t_item = Turn(
                session_id=ts.id,
                ordinal=ord_idx,
                state=TurnState.COMPLETE.value,
                modality=Modality.TEXT.value,
                phase_code=ts.phase_code,
                question_kind=TurnQuestionKind.OPENING if ord_idx == 1 else TurnQuestionKind.PROBE,
                question_text="开场" if ord_idx == 1 else f"追问 {ord_idx}",
                completed_at=NOW,
            )
            session.add(t_item)
            session.flush()
            session.add(
                Utterance(
                    session_id=ts.id,
                    turn_id=t_item.id,
                    speaker=UtteranceSpeaker.STUDENT,
                    utterance_key=f"answer-{ord_idx:02d}",
                    ordinal=ord_idx,
                    kind=UtteranceKind.STUDENT_CONFIRMED,
                    source=UtteranceSource.TYPED,
                    text=f"完整作答内容 {ord_idx}。",
                    text_digest=text_digest(f"完整作答内容 {ord_idx}。"),
                    segments=[],
                )
            )
        session.flush()
        queue = JobQueue(sqlite_session_factory, clock=FixedClock(NOW))
        sub = training.submit_session(session, training=ts, now=NOW, queue=queue)
        snap = session.get(AssessmentSnapshot, sub.snapshot_id)
        assert snap is not None
        assert snap.rubric_version_id == release.rubric_version_id
