"""受控施测模式与脱敏研究回执导出端到端契约测试（真实 PostgreSQL）。"""

from __future__ import annotations

import copy
import datetime as dt
import json
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

pytestmark = pytest.mark.postgres

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parents[1]
CONTRACTS = REPO_ROOT / "contracts"
PASSWORD = "correct-horse-battery-42"
RELEASE_ID = "4a2e8c1d-7b3f-4e9a-8c5d-1f2e3d4c5b6a"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


@pytest.fixture()
def app(http_app, http_seeded):
    return http_app


@pytest.fixture()
def client(http_client, http_seeded):
    return http_client


@pytest.fixture()
def clean(http_clean, http_seeded):
    yield


def _csrf(client: TestClient) -> str:
    resp = client.get("/api/v1/auth/csrf")
    assert resp.status_code == 200, resp.text
    return resp.json()["csrfToken"]


def _register(client: TestClient, handle: str) -> dict:
    resp = client.post(
        "/api/v1/auth/register",
        json={"handle": handle, "password": PASSWORD},
        headers={"Idempotency-Key": f"reg-{handle}-{uuid.uuid4().hex[:6]}"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _set_consent(client: TestClient, purpose: str, granted: bool, version: str = "1.0.0") -> None:
    resp = client.put(
        f"/api/v1/me/consents/{purpose}",
        json={"granted": granted, "noticeVersion": version},
        headers={"Idempotency-Key": f"consent-{purpose}-{uuid.uuid4().hex}"},
    )
    assert resp.status_code == 200, resp.text


def _grant_consents(client: TestClient) -> None:
    for purpose in ("training_notice", "text_egress", "research_participation"):
        _set_consent(client, purpose, True)


def _setup(client: TestClient, handle: str) -> None:
    _register(client, handle)
    _grant_consents(client)


def _run_controlled_report_pipeline(
    app,
    handle: str,
    *,
    release_id: str = RELEASE_ID,
    controlled_mode: bool = True,
    study_arm: str | None = "intervention",
    timepoint: str | None = "T0",
    form_id: str | None = "form_a",
    with_acoustic_notice: bool = False,
) -> str:
    sys.path.insert(0, str(ROOT / "tests"))
    from career_sim.clock import FixedClock
    from career_sim.domain.models import (
        Modality,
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
    from career_sim.jobs.worker import Worker
    from career_sim.providers.mock import MockJudgeProvider
    from career_sim.usecases.training import submit_session
    from career_sim.worker.handlers import JudgeScoreHandler, ReportBuildHandler
    from test_evaluation_pipeline import SAMPLE_TURNS  # noqa: PLC0415

    factory = app.state.session_factory
    now = dt.datetime(2026, 11, 30, 10, 0, tzinfo=dt.UTC)
    with factory() as session:
        principal_id = session.execute(
            text(
                "SELECT p.id FROM principals p JOIN accounts a ON a.principal_id = p.id "
                "WHERE a.handle_norm = :handle"
            ),
            {"handle": handle.lower()},
        ).scalar()
        assert principal_id is not None
        training = TrainingSession(
            principal_id=principal_id,
            release_id=uuid.UUID(release_id),
            state=SessionState.OPEN.value,
            revision=1,
            modality=Modality.VOICE if with_acoustic_notice else Modality.TEXT,
            phase_code="impact_ack",
            expires_at=now,
            controlled_mode=controlled_mode,
            study_arm=study_arm,
            timepoint=timepoint,
            form_id=form_id,
        )
        session.add(training)
        session.flush()
        for idx, item in enumerate(SAMPLE_TURNS):
            turn = Turn(
                session_id=training.id,
                ordinal=item["ordinal"],
                state=TurnState.COMPLETE.value,
                modality=Modality.VOICE if with_acoustic_notice else Modality.TEXT,
                phase_code=item["phaseCode"],
                question_kind=TurnQuestionKind.PROBE,
                question_text=f"角色追问-{item['ordinal']}",
                probe_key=item["probeKey"],
            )
            session.add(turn)
            session.flush()
            quality = None
            if with_acoustic_notice and idx == 0:
                quality = {
                    "acoustic": {
                        "speechRateCharsPerMin": 205.0,
                        "pauseCount": 2,
                        "totalPauseSec": 1.2,
                        "meanPauseSec": 0.6,
                        "fillerWordCount": 1,
                        "fillerRate": 0.02,
                        "effectiveSpeechSec": 18.5,
                        "notice": "本地音频已按降级时长策略估算",
                    }
                }
            session.add(
                Utterance(
                    session_id=training.id,
                    turn_id=turn.id,
                    speaker=UtteranceSpeaker.STUDENT,
                    utterance_key=item["utteranceId"],
                    ordinal=item["ordinal"],
                    kind=UtteranceKind.STUDENT_CONFIRMED,
                    source=(
                        UtteranceSource.ASR_CORRECTED
                        if with_acoustic_notice
                        else UtteranceSource.TYPED
                    ),
                    text="".join(seg[1] for seg in item["segments"]),
                    text_digest=f"digest-{item['utteranceId']}",
                    segments=[
                        {"segmentId": s[0], "text": s[1], "startCp": s[2], "endCp": s[3]}
                        for s in item["segments"]
                    ],
                    quality=quality,
                )
            )
        session.commit()
        session_id = str(training.id)

    queue = JobQueue(factory, clock=FixedClock(now))
    with factory() as session:
        row = session.get(TrainingSession, uuid.UUID(session_id))
        submit_session(session, training=row, now=now, queue=queue)
        session.commit()

    judge = MockJudgeProvider()
    current = now
    for _ in range(10):
        clock = FixedClock(current)
        worker = Worker(
            app.state.settings,
            queue=JobQueue(factory, clock=clock),
            handlers={
                "assessment.judge_score": JudgeScoreHandler(factory, judge, clock=clock),
                "assessment.report_build": ReportBuildHandler(factory, clock=clock),
            },
        )
        if worker.run_once() == 0:
            break
        current = current + dt.timedelta(hours=1)
    return session_id


def _validate_receipt_schema(receipt: dict) -> list[str]:
    from career_sim.content.minischema import SchemaRegistry, SchemaValidator

    registry = SchemaRegistry(CONTRACTS / "schemas")
    schema, schema_dir = registry.load("research-receipt.schema.json")
    return SchemaValidator(schema, schema_dir=schema_dir, registry=registry).validate(
        receipt
    )


class TestControlledModeAndReceiptExport:
    @pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])
    def test_research_consent_lifecycle(self, client, clean, app, batch):
        handle = "ctrl-consent-01"
        _register(client, handle)
        for purpose in ("training_notice", "text_egress"):
            _set_consent(client, purpose, True)
        sid = _run_controlled_report_pipeline(app, handle)
        base = f"/api/v1/sessions/{sid}"

        def export():
            if not batch:
                return client.get(base + "/research-receipt")
            return client.post(
                "/api/v1/research-receipts",
                json={"sessionIds": [sid]},
                headers={"X-CSRF-Token": _csrf(client), "Idempotency-Key": uuid.uuid4().hex},
            )

        original = client.get(base + "/report")
        assert original.status_code == 200
        for granted in (None, True, False, True):
            if granted is not None:
                _set_consent(client, "research_participation", granted)
            response = export()
            if granted:
                assert response.status_code == 200
                assert _validate_receipt_schema(response.json()) == []
            else:
                assert response.status_code == 403
                assert response.json()["code"] == "CONSENT_REQUIRED"
                assert "payload" not in response.json()
            assert client.get(base).status_code == 200
            assert client.get(base + "/report").json() == original.json()
            assert client.get(base + "/report/export").status_code == 200

    def test_batch_replay_rechecks_research_consent_and_session_visibility(self, client, clean, app):
        handle = "ctrl-consent-02"
        _setup(client, handle)
        ids = [_run_controlled_report_pipeline(app, handle) for _ in range(2)]
        headers = {"X-CSRF-Token": _csrf(client), "Idempotency-Key": uuid.uuid4().hex}

        def replay():
            return client.post("/api/v1/research-receipts", json={"sessionIds": ids}, headers=headers)

        original = replay()
        assert original.status_code == 200
        assert replay().json() == original.json()
        _set_consent(client, "research_participation", False)
        blocked = replay()
        assert blocked.status_code == 403
        assert blocked.json()["code"] == "CONSENT_REQUIRED"
        assert "payload" not in blocked.json()
        _set_consent(client, "research_participation", True, "0.9.0")
        assert replay().status_code == 403
        assert client.get(f"/api/v1/sessions/{ids[0]}/research-receipt").status_code == 403
        _set_consent(client, "research_participation", True)
        assert replay().json() == original.json()
        path = f"/api/v1/sessions/{ids[-1]}"
        revision = client.get(path).json()["revision"]
        deletion = client.delete(
            path,
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": uuid.uuid4().hex,
                "If-Match": f'"{revision}"',
            },
        )
        assert deletion.status_code == 202
        _set_consent(client, "research_participation", False)
        assert replay().status_code == 404
        assert client.get(path + "/research-receipt").status_code == 404

    def test_unpublished_report_still_not_ready_without_research_consent(self, client, clean):
        _register(client, "ctrl-consent-03")
        for purpose in ("training_notice", "text_egress"):
            _set_consent(client, purpose, True)
        created = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={"X-CSRF-Token": _csrf(client), "Idempotency-Key": uuid.uuid4().hex},
        )
        assert created.status_code == 201
        sid = created.json()["sessionId"]
        single = client.get(f"/api/v1/sessions/{sid}/research-receipt")
        batch = client.post(
            "/api/v1/research-receipts",
            json={"sessionIds": [sid]},
            headers={"X-CSRF-Token": _csrf(client), "Idempotency-Key": uuid.uuid4().hex},
        )
        for response in (single, batch):
            assert response.status_code == 409
            assert response.json()["code"] == "REPORT_NOT_READY"

    def test_openapi_registers_single_receipt_before_batch(self, app):
        paths = list(app.openapi().get("paths", {}).keys())
        single_idx = paths.index("/api/v1/sessions/{sessionId}/research-receipt")
        batch_idx = paths.index("/api/v1/research-receipts")
        assert single_idx < batch_idx

    def test_controlled_mode_suppresses_hint_and_enforces_idempotency(
        self, client, clean
    ):
        from career_sim.content.minischema import SchemaRegistry, SchemaValidator

        _setup(client, "ctrl-user-01")
        csrf = _csrf(client)
        idem = f"ctrl-create-{uuid.uuid4().hex[:8]}"
        body = {
            "scenarioId": "c01",
            "releaseId": RELEASE_ID,
            "modality": "text",
            "controlledMode": True,
            "studyArm": "intervention",
            "timepoint": "T0",
            "formId": "form_a",
        }
        created = client.post(
            "/api/v1/sessions",
            json=body,
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": idem},
        )
        assert created.status_code == 201, created.text
        detail = created.json()
        assert detail["controlledMode"] is True
        assert detail["studyArm"] == "intervention"
        assert detail["timepoint"] == "T0"
        assert detail["formId"] == "form_a"
        assert detail["opening"]["studentHint"] == ""

        # GET /sessions/{id} 同样抑制提示且通过 api-session.schema.json
        fetched = client.get(f"/api/v1/sessions/{detail['sessionId']}")
        assert fetched.status_code == 200
        fetched_detail = fetched.json()
        assert fetched_detail["opening"]["studentHint"] == ""
        assert fetched_detail["controlledMode"] is True

        registry = SchemaRegistry(CONTRACTS / "schemas")
        schema, schema_dir = registry.load("api-session.schema.json")
        validator = SchemaValidator(schema, schema_dir=schema_dir, registry=registry)
        assert validator.validate(detail) == []
        assert validator.validate(fetched_detail) == []

        # 复用相同 Idempotency-Key 修改 studyArm -> 409 IDEMPOTENCY_CONFLICT
        conflict = client.post(
            "/api/v1/sessions",
            json={**body, "studyArm": "control"},
            headers={"X-CSRF-Token": _csrf(client), "Idempotency-Key": idem},
        )
        assert conflict.status_code == 409
        assert conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"

    def test_single_receipt_round_trip_with_importer_and_acoustic_filtering(
        self, client, clean, app
    ):
        from research.receipt_importer import (
            export_tabular_csvs,
            import_receipts,
            verify_receipt,
        )

        handle = "ctrl-receipt-01"
        _setup(client, handle)
        sid = _run_controlled_report_pipeline(
            app,
            handle,
            controlled_mode=True,
            study_arm="intervention",
            timepoint="T0",
            form_id="form_a",
            with_acoustic_notice=True,
        )

        report = client.get(f"/api/v1/sessions/{sid}/report").json()
        resp = client.get(f"/api/v1/sessions/{sid}/research-receipt")
        assert resp.status_code == 200, resp.text
        receipt = resp.json()

        assert _validate_receipt_schema(receipt) == []
        ok, errs = verify_receipt(receipt, forbidden_values=(handle, PASSWORD))
        assert ok, errs

        payload = receipt["payload"]
        assert payload["controlledMode"] is True
        assert payload["studyArm"] == "intervention"
        assert payload["timepoint"] == "T0"
        assert payload["formId"] == "form_a"
        assert payload["studyPseudonym"] != handle

        s_entry = payload["sessions"][0]
        assert s_entry["taskCode"] == "C01-v4"
        assert s_entry["judgeProvider"] == "mock"
        assert s_entry["judgeModelId"] == report["generatedBy"]["judgeModelId"]
        assert s_entry["scorerPolicyVersion"] == report["generatedBy"]["scorerPolicyVersion"]
        assert not s_entry["scriptFallbackUsed"]
        assert s_entry["overallScore"] == report["overallScore"]
        assert s_entry["dimensions"] == {
            d["code"]: d["score"] for d in report["dimensions"]
        }
        for c in s_entry["criteria"]:
            if c["status"] != "observed":
                assert c["level"] is None
                assert c["evidenceQuotes"] == []
            else:
                assert 1 <= c["level"] <= 5

        acoustic = s_entry["auxiliaryAcoustic"]
        assert isinstance(acoustic, dict)
        assert "notice" not in acoustic
        assert all(
            isinstance(v, int | float) and not isinstance(v, bool)
            for v in acoustic.values()
        )
        assert len(s_entry["transcriptTurns"]) >= 1

        # 篡改 1 字节 -> verify_receipt 失败
        tampered = copy.deepcopy(receipt)
        tampered["payload"]["studyPseudonym"] = "SUBJ-TAMPERED"
        ok_tamper, errs_tamper = verify_receipt(tampered)
        assert not ok_tamper
        assert any("payloadDigest mismatch" in e for e in errs_tamper)

        # 导入器端到端落地验证
        import tempfile

        base = Path(tempfile.gettempdir()) / "career-sim-tests"
        base.mkdir(parents=True, exist_ok=True)
        receipt_path = base / f"receipt-{uuid.uuid4().hex[:8]}.json"
        out_dir = base / f"out-{uuid.uuid4().hex[:8]}"
        try:
            receipt_path.write_text(
                json.dumps(receipt, ensure_ascii=False), encoding="utf-8"
            )
            imported = import_receipts(
                receipt_path, forbidden_values=(handle, PASSWORD)
            )
            export_tabular_csvs(imported, out_dir)
            assert len(imported.sessions) == 1
            assert imported.sessions[0]["overallScore"] == report["overallScore"]
            assert (out_dir / "sessions.csv").is_file()
        finally:
            receipt_path.unlink(missing_ok=True)
            if out_dir.exists():
                for child in out_dir.iterdir():
                    child.unlink(missing_ok=True)
                out_dir.rmdir()

    def test_controlled_exports_cannot_reassign_participants_or_promote_unlabelled_sessions(
        self, client, clean, app
    ):
        handle = "ctrl-frozen-labels"
        _setup(client, handle)
        sid = _run_controlled_report_pipeline(
            app, handle, controlled_mode=True, study_arm="control", timepoint="T0", form_id="form_a",
        )
        path = f"/api/v1/sessions/{sid}/research-receipt"
        for field, value in (("studyArm", "intervention"), ("timepoint", "T4"), ("formId", "form_b")):
            response = client.get(path, params={field: value})
            assert response.status_code == 422, (field, response.text)
            assert response.json()["code"] == "VALIDATION_FAILED"
        demoted = client.get(path, params={"studyArm": "unspecified", "timepoint": "practice"})
        assert demoted.status_code == 200
        assert demoted.json()["payload"]["studyArm"] == "unspecified"
        assert demoted.json()["payload"]["timepoint"] == "practice"
        assert client.get(path).json()["payload"]["studyArm"] == "control"

        legacy = _run_controlled_report_pipeline(
            app, handle, controlled_mode=True, study_arm=None, timepoint="T0", form_id="form_a",
        )
        assert client.get(f"/api/v1/sessions/{legacy}/research-receipt").json()[
            "payload"
        ]["studyArm"] == "unspecified"
        for labels in ({}, {"studyArm": "control"}):
            response = client.post(
                "/api/v1/research-receipts",
                json={"sessionIds": [sid, legacy], **labels},
                headers={"X-CSRF-Token": _csrf(client), "Idempotency-Key": uuid.uuid4().hex},
            )
            assert response.status_code == 422, response.text

    def test_batch_receipt_enrollment_conflicts_and_error_ordering(
        self, client, clean, app
    ):
        from research.receipt_importer import verify_receipt

        from career_sim.domain.models import StudyEnrollment, StudyStatus

        handle = "ctrl-batch-01"
        _setup(client, handle)
        sid_1 = _run_controlled_report_pipeline(
            app,
            handle,
            controlled_mode=True,
            study_arm="control",
            timepoint="T4",
            form_id="form_b",
        )
        sid_2 = _run_controlled_report_pipeline(
            app,
            handle,
            controlled_mode=True,
            study_arm="control",
            timepoint="T4",
            form_id="form_b",
        )
        # 写入 StudyEnrollment，验证自动采用入组化名
        with app.state.session_factory() as session:
            principal_id = session.execute(
                text(
                    "SELECT p.id FROM principals p JOIN accounts a ON a.principal_id = p.id "
                    "WHERE a.handle_norm = :handle"
                ),
                {"handle": handle.lower()},
            ).scalar()
            session.add(
                StudyEnrollment(
                    principal_id=principal_id,
                    research_pseudonym_id="STU-ENROLLED-001",
                    protocol_version="1.0.0",
                    status=StudyStatus.ACTIVE,
                )
            )
            session.commit()

        csrf = _csrf(client)
        idem = f"batch-{uuid.uuid4().hex[:8]}"
        batch = client.post(
            "/api/v1/research-receipts",
            json={"sessionIds": [sid_1, sid_2]},
            headers={"X-CSRF-Token": csrf, "Idempotency-Key": idem},
        )
        assert batch.status_code == 200, batch.text
        receipt = batch.json()
        assert _validate_receipt_schema(receipt) == []
        ok, errs = verify_receipt(receipt, forbidden_values=(handle, PASSWORD))
        assert ok, errs
        assert receipt["payload"]["studyPseudonym"] == "STU-ENROLLED-001"
        assert receipt["payload"]["studyArm"] == "control"
        assert receipt["payload"]["timepoint"] == "T4"
        assert receipt["payload"]["formId"] == "form_b"
        assert len(receipt["payload"]["sessions"]) == 2
        assert (
            receipt["payload"]["sessions"][0]["sessionDigest"]
            != receipt["payload"]["sessions"][1]["sessionDigest"]
        )

        # 幂等重放返回同一包；同键改内容 -> 409 IDEMPOTENCY_CONFLICT
        replay = client.post(
            "/api/v1/research-receipts",
            json={"sessionIds": [sid_1, sid_2]},
            headers={"X-CSRF-Token": _csrf(client), "Idempotency-Key": idem},
        )
        assert replay.status_code == 200
        assert replay.json() == receipt

        idem_conflict = client.post(
            "/api/v1/research-receipts",
            json={"sessionIds": [sid_1]},
            headers={"X-CSRF-Token": _csrf(client), "Idempotency-Key": idem},
        )
        assert idem_conflict.status_code == 409
        assert idem_conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"

        # 重复 sessionIds -> 422
        dup = client.post(
            "/api/v1/research-receipts",
            json={"sessionIds": [sid_1, sid_1]},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"dup-{uuid.uuid4().hex[:8]}",
            },
        )
        assert dup.status_code == 422
        assert dup.json()["code"] == "VALIDATION_FAILED"

        # 未完成会话（OPEN / ABANDONED / SCORE_FAILED）-> 409 REPORT_NOT_READY
        open_sess = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"open-{uuid.uuid4().hex[:8]}",
            },
        ).json()
        not_ready = client.get(
            f"/api/v1/sessions/{open_sess['sessionId']}/research-receipt"
        )
        assert not_ready.status_code == 409
        assert not_ready.json()["code"] == "REPORT_NOT_READY"

        abandoned_sess = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"ab-{uuid.uuid4().hex[:8]}",
            },
        ).json()
        ab_resp = client.post(
            f"/api/v1/sessions/{abandoned_sess['sessionId']}/abandon",
            json={},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"ab-act-{uuid.uuid4().hex[:8]}",
                "If-Match": f'"{abandoned_sess["revision"]}"',
            },
        )
        assert ab_resp.status_code == 204
        ab_receipt = client.get(
            f"/api/v1/sessions/{abandoned_sess['sessionId']}/research-receipt"
        )
        assert ab_receipt.status_code == 409
        assert ab_receipt.json()["code"] == "REPORT_NOT_READY"

        score_failed_sess = client.post(
            "/api/v1/sessions",
            json={"scenarioId": "c01", "releaseId": RELEASE_ID, "modality": "text"},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"sf-{uuid.uuid4().hex[:8]}",
            },
        ).json()
        with app.state.session_factory() as session:
            session.execute(
                text(
                    "UPDATE training_sessions SET state = 'SCORE_FAILED' "
                    "WHERE id = :sid"
                ),
                {"sid": uuid.UUID(score_failed_sess["sessionId"])},
            )
            session.commit()
        sf_receipt = client.get(
            f"/api/v1/sessions/{score_failed_sess['sessionId']}/research-receipt"
        )
        assert sf_receipt.status_code == 409
        assert sf_receipt.json()["code"] == "REPORT_NOT_READY"

        # 分组冲突不可改写，允许显式移除正式分组标签后导出。
        sid_3 = _run_controlled_report_pipeline(
            app,
            handle,
            controlled_mode=True,
            study_arm="intervention",
            timepoint="T4",
            form_id="form_b",
        )
        conflict_meta = client.post(
            "/api/v1/research-receipts",
            json={"sessionIds": [sid_1, sid_3]},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"cmeta-{uuid.uuid4().hex[:8]}",
            },
        )
        assert conflict_meta.status_code == 422
        assert conflict_meta.json()["code"] == "VALIDATION_FAILED"
        relabelled = client.post(
            "/api/v1/research-receipts",
            json={"sessionIds": [sid_1, sid_3], "studyArm": "control"},
            headers={"X-CSRF-Token": _csrf(client), "Idempotency-Key": uuid.uuid4().hex},
        )
        assert relabelled.status_code == 422

        override_meta = client.post(
            "/api/v1/research-receipts",
            json={"sessionIds": [sid_1, sid_3], "studyArm": "unspecified"},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"ometa-{uuid.uuid4().hex[:8]}",
            },
        )
        assert override_meta.status_code == 200
        assert override_meta.json()["payload"]["studyArm"] == "unspecified"

        # 跨用户访问 -> 404 RESOURCE_NOT_FOUND（先于 409/403）
        _register(client, "ctrl-other-02")
        cross_single = client.get(f"/api/v1/sessions/{sid_1}/research-receipt")
        assert cross_single.status_code == 404
        assert cross_single.json()["code"] == "RESOURCE_NOT_FOUND"

        cross_batch = client.post(
            "/api/v1/research-receipts",
            json={"sessionIds": [sid_1]},
            headers={
                "X-CSRF-Token": _csrf(client),
                "Idempotency-Key": f"cross-{uuid.uuid4().hex[:8]}",
            },
        )
        assert cross_batch.status_code == 404
        assert cross_batch.json()["code"] == "RESOURCE_NOT_FOUND"

        # 未登录 -> 401 UNAUTHENTICATED
        client.post(
            "/api/v1/auth/logout",
            headers={"Idempotency-Key": f"logout-{uuid.uuid4().hex[:8]}"},
        )
        anon_single = client.get(f"/api/v1/sessions/{sid_1}/research-receipt")
        assert anon_single.status_code == 401
        assert anon_single.json()["code"] == "UNAUTHENTICATED"

    def test_study_pseudonym_override_rejects_pii_and_caller_identity(
        self, client, clean, app
    ):
        from urllib.parse import quote

        from research.receipt_importer import verify_receipt

        handle = "ctrl-pii-guard-01"
        display_alias = "TestAliasGuard"
        _setup(client, handle)
        sid = _run_controlled_report_pipeline(
            app,
            handle,
            controlled_mode=True,
            study_arm="intervention",
            timepoint="T0",
            form_id="form_a",
        )
        with app.state.session_factory() as session:
            session.execute(
                text(
                    "UPDATE principals SET display_alias = :alias "
                    "WHERE id = ("
                    "  SELECT principal_id FROM accounts WHERE handle_norm = :handle"
                    ")"
                ),
                {"alias": display_alias, "handle": handle.lower()},
            )
            session.commit()

        bad_overrides = [
            handle,
            handle.upper(),
            f"SUBJ-{handle}",
            display_alias,
            display_alias.lower(),
            "alice@example.com",
            "13800138000",
            "010-12345678",
            r"C:\Users\Alice\secret",
            "/home/alice/x",
            "file:///tmp/x",
            "data:audio/wav;base64,AAA",
            "UklGRgAAAAAAAAAA",
        ]
        for bad in bad_overrides:
            get_resp = client.get(
                f"/api/v1/sessions/{sid}/research-receipt?studyPseudonym={quote(bad, safe='')}"
            )
            assert get_resp.status_code == 422, f"GET accepted {bad!r}: {get_resp.text}"
            get_body = get_resp.json()
            assert get_body["code"] == "VALIDATION_FAILED"
            assert any(
                d.get("field") == "studyPseudonym"
                for d in get_body.get("details", [])
            )

            post_resp = client.post(
                "/api/v1/research-receipts",
                json={"sessionIds": [sid], "studyPseudonym": bad},
                headers={
                    "X-CSRF-Token": _csrf(client),
                    "Idempotency-Key": f"pii-{uuid.uuid4().hex[:8]}",
                },
            )
            assert post_resp.status_code == 422, f"POST accepted {bad!r}: {post_resp.text}"
            post_body = post_resp.json()
            assert post_body["code"] == "VALIDATION_FAILED"
            assert any(
                d.get("field") == "studyPseudonym"
                for d in post_body.get("details", [])
            )

        # 合法脱敏代号可正常导出并通过 importer 校验
        ok_get = client.get(
            f"/api/v1/sessions/{sid}/research-receipt?studyPseudonym=P-VALID-001"
        )
        assert ok_get.status_code == 200, ok_get.text
        assert ok_get.json()["payload"]["studyPseudonym"] == "P-VALID-001"
        ok_verify, errs = verify_receipt(
            ok_get.json(), forbidden_values=(handle, display_alias, PASSWORD)
        )
        assert ok_verify, errs

        # 跨用户即使传 PII studyPseudonym 也必须先返回 404（反枚举优先级）
        _register(client, "ctrl-pii-other-02")
        cross_get = client.get(
            f"/api/v1/sessions/{sid}/research-receipt?studyPseudonym=alice@example.com"
        )
        assert cross_get.status_code == 404
        assert cross_get.json()["code"] == "RESOURCE_NOT_FOUND"

    def test_extract_numeric_acoustic_rejects_non_finite_decimal_and_float(self):
        from decimal import Decimal

        from career_sim.enums import ErrorCode as E
        from career_sim.errors import ApiError
        from career_sim.usecases.research import _extract_numeric_acoustic

        bad_cases = [
            {"pauseCount": Decimal("NaN")},
            {"pauseCount": Decimal("Infinity")},
            {"pauseCount": Decimal("-Infinity")},
            {"pauseCount": Decimal("sNaN")},
            {"pauseCount": float("nan")},
            {"pauseCount": float("inf")},
            {"speechRateCharsPerMin": Decimal("NaN")},
            {"speechRateCharsPerMin": Decimal("Infinity")},
        ]
        for acoustic in bad_cases:
            with pytest.raises(ApiError) as exc_info:
                _extract_numeric_acoustic({"auxiliaryMetrics": {"acoustic": acoustic}})
            assert exc_info.value.code == E.REPORT_NOT_READY
