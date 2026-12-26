"""成长、报告与导出的非空 HTTP 契约回归（真实 PostgreSQL）。"""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from career_sim.content.minischema import SchemaRegistry, SchemaValidator
from career_sim.content.pack import digest_of
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    Release,
    Report,
    RubricVersion,
    TrainingSession,
    Turn,
    TurnState,
)
from career_sim.providers.mock import MockJudgeProvider
from career_sim.usecases.release_content import release_pack_from_db
from test_report_endpoints import RELEASE_ID, _csrf, _run_report_pipeline, _setup

pytestmark = pytest.mark.postgres
CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
NOW = datetime(2026, 11, 20, 8, 0, tzinfo=UTC)


@pytest.fixture()
def app(http_app, http_clean):
    return http_app


@pytest.fixture()
def client(http_client, http_clean):
    return http_client


@pytest.fixture()
def weighted_release(app, client):
    """独立发布版本冻结 1:2 行为权重，不修改原发布量规。"""
    # app 的数据库工厂按首个 HTTP 请求惰性创建。
    assert client.get("/api/v1/scenarios").status_code == 200
    factory = app.state.session_factory
    with factory() as session:
        base = session.get(Release, uuid.UUID(RELEASE_ID))
        rubric = session.get(RubricVersion, base.rubric_version_id)
        dimensions = deepcopy(rubric.dimensions)
        d1 = next(item for item in dimensions if item["code"] == "D1")
        next(item for item in d1["behaviors"] if item["code"] == "D1.2")["weight"] = 2
        rubric_values = {
            column.key: deepcopy(getattr(rubric, column.key))
            for column in RubricVersion.__table__.columns
            if column.key not in {"id", "created_at", "updated_at"}
        }
        rubric_values.update(stable_key="c01-test-weighted", version=1, dimensions=dimensions)
        weighted = RubricVersion(**rubric_values)
        session.add(weighted)
        session.flush()
        release_values = {
            column.key: deepcopy(getattr(base, column.key))
            for column in Release.__table__.columns
            if column.key not in {"id", "created_at", "updated_at"}
        }
        release_values.update(
            stable_key="c01-test-weighted", version=1, rubric_version_id=weighted.id
        )
        release = Release(**release_values)
        session.add(release)
        session.flush()
        release.digest = digest_of(release_pack_from_db(session, release.id))
        session.commit()
        release_id, rubric_id = release.id, weighted.id
    try:
        yield str(release_id)
    finally:
        with factory() as session:
            session.execute(delete(TrainingSession).where(TrainingSession.release_id == release_id))
            session.execute(delete(Release).where(Release.id == release_id))
            session.execute(delete(RubricVersion).where(RubricVersion.id == rubric_id))
            session.commit()


def _get(client, path: str) -> dict:
    response = client.get(path)
    assert response.status_code == 200, response.text
    return response.json()


def _assert_openapi(payload: dict, name: str) -> None:
    document = json.loads((CONTRACTS / "openapi/v1.json").read_text(encoding="utf-8"))
    schema = {"$ref": f"#/components/schemas/{name}", "components": document["components"]}
    errors = SchemaValidator(
        schema,
        schema_dir=CONTRACTS / "openapi",
        registry=SchemaRegistry(CONTRACTS / "openapi"),
    ).validate(payload)
    assert errors == [], errors


def test_demo_singleton_is_visible_but_not_a_formal_baseline(client, app):
    _setup(client, "demo-singleton")
    session_id = _run_report_pipeline(
        app, "demo-singleton", judge=MockJudgeProvider(default_level=5), now=NOW
    )
    progress = _get(client, "/api/v1/me/progress")
    _assert_openapi(progress, "ProgressResponse")
    assert progress["baseline"] is None
    assert progress["incomparable"] == []
    assert progress["recommendations"] == []
    assert len(progress["series"]) == 1
    series = progress["series"][0]
    assert series["assessmentMode"] == "simulated"
    assert [point["sessionId"] for point in series["points"]] == [session_id]


def test_primary_judge_separates_mixed_profiles_and_recommendations(client, app):
    _setup(client, "progress-mixed")
    demo, external = [
        _run_report_pipeline(
            app, "progress-mixed", judge=MockJudgeProvider(default_level=level),
            now=NOW + timedelta(days=index),
        )
        for index, level in enumerate((1, 5))
    ]
    # 复现旧混合配置标签相同、实际主评审来源不同的两个历史样本。
    with app.state.session_factory() as session:
        for sid in (demo, external):
            snapshot, primary = session.execute(
                select(AssessmentSnapshot, AssessmentSample)
                .join(AssessmentSample, AssessmentSample.snapshot_id == AssessmentSnapshot.id)
                .join(Report, Report.snapshot_id == AssessmentSnapshot.id)
                .where(Report.session_id == uuid.UUID(sid), AssessmentSample.slot == "primary")
            ).one()
            snapshot.provider_profile = {
                **snapshot.provider_profile, "status": "approved", "profileId": "mixed",
                "judge": {"provider": "openai-compatible", "modelId": "external-model"},
            }
            if sid == external:
                primary.judge_provider = "openai-compatible"
        session.commit()
    progress = _get(client, "/api/v1/me/progress")
    _assert_openapi(progress, "ProgressResponse")
    assert progress["baseline"]["sessionId"] == external
    assert {group["assessmentMode"]: [point["sessionId"] for point in group["points"]]
            for group in progress["series"]} == {"simulated": [demo], "external": [external]}
    assert progress["recommendations"] == []
    assert _get(client, f"/api/v1/me/progress?sessionId={demo}")["recommendations"]
    focused = _get(client, f"/api/v1/me/progress?sessionId={external}&reportOnly=true")
    _assert_openapi(focused, "ProgressResponse")
    assert focused["baseline"] == progress["baseline"]
    assert [group["assessmentMode"] for group in focused["series"]] == ["external"]


def test_session_recommendations_are_distinct_from_history(client, app):
    _setup(client, "local-recommendations")
    weak = _run_report_pipeline(
        app, "local-recommendations", judge=MockJudgeProvider(default_level=3), now=NOW,
    )
    strong = _run_report_pipeline(
        app, "local-recommendations", judge=MockJudgeProvider(default_level=5),
        now=NOW + timedelta(days=1),
    )
    assert not _get(client, "/api/v1/me/progress")["recommendations"]
    selected = _get(client, f"/api/v1/me/progress?sessionId={weak}")
    assert selected["recommendations"][0]["status"] == "available"
    assert len(selected["series"][0]["points"]) == 2
    filtered = _get(client, f"/api/v1/me/progress?sessionId={weak}&reportOnly=true")
    _assert_openapi(filtered, "ProgressResponse")
    assert filtered["recommendations"] == selected["recommendations"]
    assert [p["sessionId"] for s in filtered["series"] for p in s["points"]] == [weak]
    assert client.get("/api/v1/me/progress?reportOnly=true").status_code == 422
    assert not _get(client, f"/api/v1/me/progress?sessionId={strong}")["recommendations"]
    assert not _get(client, f"/api/v1/me/progress?sessionId={uuid.uuid4()}")["recommendations"]


def test_practice_rotation_uses_only_visible_history_for_both_views(client, app, contracts):
    from fastapi.testclient import TestClient

    from career_sim.content.loader import load_and_validate_pack
    from career_sim.content.seed import seed_release_pack

    handle = "practice-rotation"
    _setup(client, handle)
    releases = {}
    with app.state.session_factory() as session:
        for key in ("c02", "p02", "i01"):
            path = CONTRACTS.parent / "content" / key / f"release.{key}.json"
            pack, validation = load_and_validate_pack(path, contracts)
            assert validation.ok, validation.errors
            releases[key] = str(seed_release_pack(session, pack, contracts).release_id)
        session.commit()

    def complete(key, day, account=handle):
        return _run_report_pipeline(
            app, account, release_id=releases[key], now=NOW + timedelta(days=day),
            judge=MockJudgeProvider(level_overrides={"D1.1": 1}),
        )

    selected = _run_report_pipeline(
        app, handle, now=NOW, judge=MockJudgeProvider(level_overrides={"D1.1": 1}),
    )

    def check_priority(first, second):
        for suffix in ("", f"?sessionId={selected}"):
            progress = _get(client, "/api/v1/me/progress" + suffix)
            [advice] = [r for r in progress["recommendations"] if r["criterionCode"] == "D1.1"]
            keys = advice["scenarioStableKeys"]
            assert keys.index(first) < keys.index(second) < keys.index("i01")

    complete("c02", 1)
    # 另一账号的 P02 不应让当前学生的 P02 失去「尚未练习」的优先级。
    _setup(TestClient(app), "practice-other")
    complete("p02", 5, "practice-other")
    check_priority("p02", "c02")
    complete("p02", 2)
    check_priority("c02", "p02")
    repeated = complete("c02", 3)
    check_priority("p02", "c02")
    detail = _get(client, f"/api/v1/sessions/{repeated}")
    deleted = client.delete(
        f"/api/v1/sessions/{repeated}",
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": "remove-rotation-test",
            "If-Match": f'"{detail["revision"]}"',
        },
    )
    assert deleted.status_code == 202, deleted.text
    check_priority("c02", "p02")


def test_frozen_weighted_scores_match_report_export_and_progress(client, app, weighted_release):
    _setup(client, "progress-weighted")
    ids = [
        _run_report_pipeline(
            app,
            "progress-weighted",
            release_id=weighted_release,
            judge=MockJudgeProvider(level_overrides={"D1.1": 2, "D1.2": 5}),
            now=NOW + timedelta(days=index),
        )
        for index in range(2)
    ]
    progress = _get(client, "/api/v1/me/progress")
    _assert_openapi(progress, "ProgressResponse")
    assert len(progress["series"]) == 1
    points = {point["sessionId"]: point for point in progress["series"][0]["points"]}
    assert set(points) == set(ids)
    for session_id in ids:
        report = _get(client, f"/api/v1/sessions/{session_id}/report")
        exported = _get(client, f"/api/v1/sessions/{session_id}/report/export")
        _assert_openapi(report, "Report")
        _assert_openapi(exported, "ReportExport")
        scores = {item["code"]: item["score"] for item in report["dimensions"]}
        # 25 * ((2 * 1 + 5 * 2) / 3 - 1)，不是首项等级或等权均值 62.5。
        assert scores["D1"] == 75.0
        assert points[session_id]["dimensionScores"] == scores
        assert points[session_id]["measuredAt"] == report["generatedAt"]
        assert points[session_id]["quality"] == report["quality"] == "complete"
        assert points[session_id]["overallScore"] == report["overallScore"]
        for key in ("dimensions", "quality", "overallScore", "generatedAt", "comparisonKey"):
            assert exported[key] == report[key]
        assert report["releaseId"] == weighted_release
        assert "releaseId" not in exported and "snapshotId" not in exported


def test_same_display_group_keeps_frozen_versions_and_dates_separate(client, app, weighted_release):
    _setup(client, "progress-groups")
    expected: dict[str, set[str]] = {}
    for index, release_id in enumerate((RELEASE_ID, weighted_release)):
        expected[release_id] = {
            _run_report_pipeline(
                app, "progress-groups", release_id=release_id,
                now=NOW + timedelta(days=index * 3 + point),
            )
            for point in range(2)
        }
    progress = _get(client, "/api/v1/me/progress")
    _assert_openapi(progress, "ProgressResponse")
    assert len(progress["series"]) == 2
    first, second = progress["series"]
    assert first["comparisonGroup"] == second["comparisonGroup"]
    assert first["seriesId"] != second["seriesId"]
    assert len(first["seriesId"]) == len(second["seriesId"]) == 64
    measured_at = set()
    for series in progress["series"]:
        release_id = series["points"][0]["releaseId"]
        assert {point["sessionId"] for point in series["points"]} == expected[release_id]
        dates = [point["measuredAt"] for point in series["points"]]
        assert dates == sorted(dates)
        measured_at.update(dates)
    assert len(measured_at) == 4
    page = _get(client, "/api/v1/me/progress?limit=1")
    _assert_openapi(page, "ProgressResponse")
    assert len(page["series"]) == 1 and page["nextCursor"] == first["seriesId"]
    next_page = _get(client, f"/api/v1/me/progress?limit=1&cursor={page['nextCursor']}")
    assert next_page["series"] == [second] and next_page["nextCursor"] is None
    assert next_page["baseline"] == page["baseline"]


def test_discarded_fallback_does_not_exclude_legacy_measurement(client, app):
    _setup(client, "discarded-fallback")
    sid = _run_report_pipeline(app, "discarded-fallback", now=NOW)
    # 旧数据可能保存了一条已放弃的追问。它没有作答，不能改变正式完成轮次的测量口径。
    with app.state.session_factory() as session:
        last = session.scalars(
            select(Turn).where(Turn.session_id == uuid.UUID(sid)).order_by(Turn.ordinal.desc())
        ).first()
        session.add(Turn(
            session_id=last.session_id, ordinal=last.ordinal + 1, state=TurnState.DISCARDED,
            modality=last.modality, phase_code=last.phase_code, question_kind=last.question_kind,
            question_text=last.question_text, probe_key=last.probe_key, role_mode="script_fallback",
        ))
        session.commit()
    report = _get(client, f"/api/v1/sessions/{sid}/report")
    assert report["comparisonKey"]["scriptFallbackUsed"] is False
    result = _get(client, "/api/v1/me/progress")
    assert result["incomparable"] == []
    assert [point["sessionId"] for group in result["series"] for point in group["points"]] == [sid]


def test_partial_fallback_and_deleted_reports_do_not_become_normal_trends(client, app):
    _setup(client, "progress-exclusions")
    partial = _run_report_pipeline(
        app, "progress-exclusions", now=NOW,
        judge=MockJudgeProvider(not_observed_codes=("D1.1",)),
    )
    fallback = _run_report_pipeline(app, "progress-exclusions", now=NOW + timedelta(days=1))
    removed = _run_report_pipeline(app, "progress-exclusions", now=NOW + timedelta(days=2))
    with app.state.session_factory() as session:
        turn = session.scalars(select(Turn).where(Turn.session_id == uuid.UUID(fallback))).first()
        turn.role_mode = "script_fallback"
        session.commit()
    detail = _get(client, f"/api/v1/sessions/{removed}")
    deleted = client.delete(
        f"/api/v1/sessions/{removed}",
        headers={
            "X-CSRF-Token": _csrf(client),
            "Idempotency-Key": "progress-delete",
            "If-Match": f'"{detail["revision"]}"',
        },
    )
    assert deleted.status_code == 202, deleted.text
    report = _get(client, f"/api/v1/sessions/{partial}/report")
    exported = _get(client, f"/api/v1/sessions/{partial}/report/export")
    assert report["quality"] == exported["quality"] == "partial"
    assert next(item for item in report["dimensions"] if item["code"] == "D1")["score"] is None
    assert exported["dimensions"] == report["dimensions"]
    _assert_openapi(report, "Report")
    _assert_openapi(exported, "ReportExport")
    progress = _get(client, "/api/v1/me/progress")
    _assert_openapi(progress, "ProgressResponse")
    assert progress["baseline"] is None and progress["series"] == []
    reasons = {(item["sessionId"], item["reason"]) for item in progress["incomparable"]}
    assert (partial, "quality_not_complete") in reasons
    assert (fallback, "script_fallback_affected") in reasons
    assert removed not in {item[0] for item in reasons}
    assert all(item["status"] == "need_measurement" for item in progress["recommendations"])
    assert client.get(f"/api/v1/sessions/{removed}/report").status_code == 404


def test_weak_dimension_recommends_published_tasks_binding_criterion_and_excludes_retired(
    client, app, contracts
):
    from career_sim.content.loader import load_and_validate_pack, load_catalog_pack_paths
    from career_sim.content.seed import seed_release_pack
    from career_sim.content_path import default_content_dir
    from career_sim.domain.models import ReleaseStatus

    assert client.get("/api/v1/scenarios").status_code == 200
    content_dir = default_content_dir()
    assert content_dir is not None
    with app.state.session_factory() as session:
        for pack_path in load_catalog_pack_paths(content_dir / "catalog.json"):
            pack, report = load_and_validate_pack(pack_path, contracts)
            assert report.ok, (pack_path, report.errors)
            seed_release_pack(session, pack, contracts)
        session.commit()

    _setup(client, "progress-catalog-rec")
    _run_report_pipeline(
        app,
        "progress-catalog-rec",
        judge=MockJudgeProvider(level_overrides={"D4.2": 2, "D4.3": 2}),
        now=NOW,
    )
    progress = _get(client, "/api/v1/me/progress")
    _assert_openapi(progress, "ProgressResponse")
    d4_rec = next(
        item
        for item in progress["recommendations"]
        if item["dimensionCode"] == "D4" and item["status"] == "available"
    )
    keys = d4_rec["scenarioStableKeys"]
    assert d4_rec["criterionCode"] == "D4.2"
    # C02 同样能测 D4，却只绑定 D4.1、D4.3。保留卷 C01 在日常专项题之后。
    assert "c02" not in keys
    assert keys.index("c03") < keys.index("c01")
    target_to_retire = "c03"

    with app.state.session_factory() as session:
        release = session.scalars(
            select(Release).where(Release.stable_key == target_to_retire)
        ).one()
        release.release_status = ReleaseStatus.RETIRED.value
        session.commit()

    progress_after = _get(client, "/api/v1/me/progress")
    d4_after = next(
        item
        for item in progress_after["recommendations"]
        if item["dimensionCode"] == "D4" and item["status"] == "available"
    )
    assert target_to_retire not in d4_after["scenarioStableKeys"]
