"""成长读模型的分值口径回归测试。"""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import event

from career_sim.content.loader import load_and_validate_pack, load_catalog_pack_paths
from career_sim.content.pack import ReleasePack
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    CriterionResult,
    Principal,
    Release,
    ReleaseStatus,
    Report,
    TrainingSession,
    Turn,
)
from career_sim.domain.scoring import weighted_dimension_score
from career_sim.enums import CriterionStatus
from career_sim.usecases.evaluation import _comparison_key, _comparison_key_string
from career_sim.usecases.growth import (
    _assessment_mode,
    _dimension_scores_for_rubric,
    _recommendations,
    _rubric_binds_dimension,
    progress,
)

ROOT = Path(__file__).resolve().parents[3]
RUBRIC = json.loads(
    (ROOT / "content" / "c01" / "rubric.c01-rubric.v4.json").read_text(
        encoding="utf-8"
    )
)


def _row(code: str, level: int, *, status: str = CriterionStatus.OBSERVED.value):
    return SimpleNamespace(
        criterion_code=code,
        status=status,
        level=level,
    )


def test_growth_dimension_scores_use_weighted_percent_scale() -> None:
    dimension = next(item for item in RUBRIC["dimensions"] if item["code"] == "D1")
    rows = [_row("D1.1", 2), _row("D1.2", 5)]

    actual = _dimension_scores_for_rubric(RUBRIC, rows)

    assert actual["D1"] == weighted_dimension_score(
        dimension, {"D1.1": 2, "D1.2": 5}
    )
    assert actual["D1"] == 62.5
    assert actual["D1"] != 2.0


def test_growth_dimension_scores_stay_unobserved_when_required_criterion_missing() -> None:
    actual = _dimension_scores_for_rubric(RUBRIC, [_row("D1.2", 5)])

    assert actual["D1"] is None
    assert actual["D2"] is None


def test_rubric_binds_dimension_checks_bound_flags() -> None:
    assert _rubric_binds_dimension(RUBRIC["dimensions"], "D1") is True
    assert _rubric_binds_dimension(RUBRIC["dimensions"], "D4") is True
    assert _rubric_binds_dimension(RUBRIC["dimensions"], "D9") is False
    assert _rubric_binds_dimension(
        [{"code": "D2", "behaviors": [{"code": "D2.1", "bound": False}]}], "D2"
    ) is False


def _d2_report(code: str, level: int) -> Report:
    return Report(criterion_results=[
        CriterionResult(
            dimension_code="D2", criterion_code=code,
            status=CriterionStatus.OBSERVED.value, level=level,
        )
    ])


def _seed_scenario(session, contracts, key: str) -> ReleasePack:
    path = ROOT / "content" / key / f"release.{key}.json"
    pack, validation = load_and_validate_pack(path, contracts)
    assert validation.ok, validation.errors
    seed_release_pack(session, pack, contracts)
    return pack


@pytest.mark.parametrize("single", [True, False])
def test_d21_recommends_only_bound_tasks_with_practice_before_reserved_forms(
    sqlite_session, contracts, single,
):
    for key in ("c01", "c02", "i01", "p02"):
        _seed_scenario(sqlite_session, contracts, key)
    [advice] = _recommendations(
        sqlite_session, [(_d2_report("D2.1", 2), {"D2": 25.0})], single=single,
    )
    # C01 只绑定 D2.2，C02 绑定可选 D2.1，P02 与保留卷 I01 均绑定必需 D2.1。
    assert advice["criterionCode"] == "D2.1"
    assert advice["scenarioStableKeys"] == ["c02", "p02", "i01"]


def test_no_direct_practice_when_current_release_drops_criterion(sqlite_session, contracts):
    original = _seed_scenario(sqlite_session, contracts, "c02")
    newer = deepcopy(original.raw)
    newer.update(releaseId=str(uuid.uuid4()), scenarioVersion=2, rubricVersion=2)
    newer["content"]["scenario"]["version"] = 2
    rubric = newer["content"]["rubric"]
    rubric["version"] = 2
    dimension = next(d for d in rubric["dimensions"] if d["code"] == "D2")
    next(b for b in dimension["behaviors"] if b["code"] == "D2.1")["bound"] = False
    seeded = seed_release_pack(sqlite_session, ReleasePack(newer), contracts)
    reports = [(_d2_report("D2.1", 2), {"D2": 25.0})]
    [advice] = _recommendations(sqlite_session, reports, single=False)
    assert advice["scenarioStableKeys"] == []
    assert advice["criterionCode"] == "D2.1"
    assert advice["status"] == "available"
    # 新版下架后，目录重新使用依然有效的旧版。
    sqlite_session.get(Release, seeded.release_id).release_status = ReleaseStatus.RETIRED
    sqlite_session.flush()
    [restored] = _recommendations(sqlite_session, reports, single=False)
    assert restored["scenarioStableKeys"] == ["c02"]


def test_same_batch_spreads_first_choices_without_requerying_catalog(sqlite_session, contracts):
    for key in ("c01", "c02", "i01", "p02"):
        _seed_scenario(sqlite_session, contracts, key)
    report = _d2_report("D2.1", 2)
    report.criterion_results.append(CriterionResult(
        dimension_code="D1", criterion_code="D1.1", status="observed", level=1,
    ))
    reads = []
    event.listen(sqlite_session.connection(), "after_cursor_execute", lambda *_: reads.append(1))
    advice = _recommendations(sqlite_session, [(report, {"D1": 0, "D2": 25})], single=True)
    assert len(reads) == 1
    assert [rec["criterionCode"] for rec in advice] == ["D1.1", "D2.1"]
    assert {rec["scenarioStableKeys"][0] for rec in advice} == {"c02", "p02"}
    assert all(set(rec["scenarioStableKeys"][:2]) == {"c02", "p02"} for rec in advice)


def test_single_criterion_ties_do_not_concentrate_on_first_three_catalog_entries(
    sqlite_session, contracts,
):
    for path in load_catalog_pack_paths(ROOT / "content" / "catalog.json"):
        _seed_scenario(sqlite_session, contracts, path.parent.name)
    first_choices = set()
    for dimension in RUBRIC["dimensions"]:
        code = dimension["code"]
        for behavior in dimension["behaviors"]:
            row = CriterionResult(
                dimension_code=code, criterion_code=behavior["code"], status="observed", level=2,
            )
            reports = [(Report(criterion_results=[row]), {code: 25.0})]
            [one] = _recommendations(sqlite_session, reports, single=True)
            [history] = _recommendations(sqlite_session, reports, single=False)
            assert one["scenarioStableKeys"] == history["scenarioStableKeys"]
            first_choices.add(one["scenarioStableKeys"][0])
    assert len(first_choices) > 3


def test_unscored_dimension_cannot_supply_weak_criterion_to_another_report(sqlite_session):
    reports = [
        (_d2_report("D2.1", 1), {"D2": None}),
        (_d2_report("D2.2", 5), {"D2": 100.0}),
    ]
    assert _recommendations(sqlite_session, reports, single=False) == []


@pytest.mark.parametrize("provider", ["openai-compatible", "chatgpt-plan"])
def test_external_growth_requires_approved_matching_judge(provider: str) -> None:
    profile = {"status": "approved", "judge": {"provider": provider}}
    assert _assessment_mode(profile, provider) == "external"
    assert _assessment_mode(profile, None) == "external"  # 已清理评审样本时采用冻结配置。
    assert _assessment_mode(profile, "mock") == "simulated"
    assert _assessment_mode({**profile, "status": "simulated"}, provider) == "simulated"
    assert _assessment_mode({**profile, "status": "draft"}, provider) == "unknown"
    other = "chatgpt-plan" if provider == "openai-compatible" else "openai-compatible"
    assert _assessment_mode(profile, other) == "unknown"
    assert _assessment_mode({"status": "approved"}, provider) == "unknown"


@pytest.fixture()
def measurements(sqlite_session, contracts):
    db = sqlite_session
    owner = uuid.uuid4()
    db.add(Principal(id=owner, kind="account"))
    packs = {}

    def add(
        day, key="c01", *, levels=None, fmt="ref-v4", profile_id=None, model="qwen3.5:4b",
        actual=None, policy="1.0.0", simulated=False, modality="text", fallback=False,
        partial=False, cleared=False, legacy=False, review_protocol=None, external_provider="openai-compatible",
        controlled=False,
    ):
        if key not in packs:
            packs[key] = _seed_scenario(db, contracts, key)
        pack = packs[key]
        release = db.get(Release, uuid.UUID(pack.release_id))
        now = datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=day)
        training = TrainingSession(
            principal_id=owner, release_id=release.id, state="REPORT_READY",
            modality=modality, phase_code="opening", report_ready_at=now, controlled_mode=controlled,
        )
        db.add(training)
        db.flush()
        if fallback:
            db.add(Turn(
                session_id=training.id, ordinal=1, state="COMPLETE", modality=modality,
                role_mode="script_fallback", phase_code="opening", question_kind="opening",
                question_text="请说明。",
            ))
        provider = "mock" if simulated else external_provider
        profile = {
            "profileId": profile_id or ("mock-poc-01" if simulated else f"http-openai-compatible-{fmt}"),
            "status": "simulated" if simulated else "approved",
            "judge": {"provider": provider, "modelId": model},
        }
        if fmt and not simulated:
            profile["judge"]["localReviewFormat"] = fmt
        if review_protocol:
            profile["judge"]["reviewProtocol"] = review_protocol
            profile["profileId"] += "-" + review_protocol
        snapshot = AssessmentSnapshot(
            session_id=training.id, principal_id=owner, release_id=release.id,
            rubric_version_id=release.rubric_version_id, prompt_version_id=release.prompt_version_id,
            scorer_policy_version=policy, provider_profile=profile,
            content_digest="synthetic", release_content_digest=None if legacy else release.digest,
        )
        db.add(snapshot)
        db.flush()
        if not cleared:
            db.add(AssessmentSample(
                snapshot_id=snapshot.id, slot="primary", kind="primary", judge_provider=provider,
                judge_model_id=actual or model, judge_temperature=0.2, request_key=str(training.id),
                status="succeeded",
            ))
        comparison = _comparison_key(
            pack=pack, profile=profile, judge_model_id=actual or model, modality=modality,
            script_fallback_used=fallback, comparable=not partial,
        )
        comparison["scorerPolicyVersion"] = policy
        report = Report(
            session_id=training.id, principal_id=owner, release_id=release.id, snapshot_id=snapshot.id,
            status="published", quality="partial" if partial else "complete", published_at=now,
            overall_score=None if partial else 75,
            comparison_key="legacy|same" if legacy else _comparison_key_string(
                comparison, release_content_digest=release.digest,
            ),
            criterion_results=[
                CriterionResult(
                    criterion_code=code, dimension_code=code.split(".")[0],
                    level=(levels or {}).get(code, 5), status="observed", dimension_status="observed",
                ) for code in pack.bound_criteria
            ],
        )
        db.add(report)
        db.flush()
        return str(training.id)

    def read(sid=None, *, limit=20, cursor=None, report_only=False):
        db.expunge_all()
        return progress(
            db, owner, session_id=sid, limit=limit, cursor=cursor, report_only=report_only,
        )

    return add, read


def test_report_only_retains_baseline_and_rotation_without_loading_history(measurements, sqlite_session):
    add, read = measurements
    simulated = add(0, simulated=True, levels={"D2.2": 2})
    incomplete = add(1, partial=True)
    fallback = add(2, fallback=True)
    first = add(3, cleared=True, levels={"D1.1": 2})
    later = add(4, levels={"D2.2": 3})
    other = add(5, "p02", levels={"D1.1": 2})
    add(6, "c02", partial=True)
    history = read()
    assert history["baseline"]["sessionId"] == first
    assert len(history["series"]) == 3
    for sid in (first, later, other, simulated, incomplete, fallback, str(uuid.uuid4())):
        expected = read(sid)
        item = read(sid, report_only=True, limit=1)
        assert item["baseline"] == (history["baseline"] if sid == first else None)
        assert item["recommendations"] == expected["recommendations"]
        assert item["incomparable"] == [r for r in history["incomparable"] if r["sessionId"] == sid]
        assert item["nextCursor"] is None
        assert item["series"] == [
            {**g, "points": [p]} for g in history["series"]
            for p in g["points"] if p["sessionId"] == sid
        ]

    loads = []
    def record(_, __, statement, params, *args):
        if "FROM criterion_results" in statement:
            loads.append(len(params))

    event.listen(sqlite_session.connection(), "after_cursor_execute", record)
    read(later, report_only=True)
    assert loads == [1]


def test_report_only_cannot_use_another_principals_or_deleted_baseline(measurements, sqlite_session):
    add, read = measurements
    foreign, deleted, valid = (add(day) for day in range(3))
    stranger = Principal(id=uuid.uuid4(), kind="account")
    sqlite_session.add(stranger)
    sqlite_session.flush()
    sqlite_session.get(TrainingSession, uuid.UUID(foreign)).principal_id = stranger.id
    sqlite_session.get(TrainingSession, uuid.UUID(deleted)).deleted_at = datetime.now(UTC)
    sqlite_session.flush()
    for sid in (foreign, deleted):
        item = read(sid, report_only=True)
        assert not any(item[k] for k in ("baseline", "series", "incomparable", "recommendations"))
    assert read(valid, report_only=True)["baseline"]["sessionId"] == valid
    with pytest.raises(ValueError):
        read(report_only=True)


@pytest.mark.parametrize("change", [
    {"fmt": "ref-v3"}, {"profile_id": "previous-profile"}, {"model": "other-model"},
    {"actual": "served-model"}, {"policy": "1.1.0"}, {"modality": "voice"},
    {"fmt": "ref-v3", "profile_id": "http-openai-compatible-ref-v4", "legacy": True},
])
def test_recommendations_select_latest_eligible_external_protocol(measurements, change):
    add, read = measurements
    old = add(1, levels={"D2.2": 1}, **change)
    current = add(2, cleared=True)
    demo = add(3, simulated=True, levels={"D1.1": 1})
    incomplete = add(4, partial=True, model="other-model", levels={"D3.1": 1})
    fallback = add(5, fallback=True, model="other-model", levels={"D5.1": 1})
    result = read()
    assert result["baseline"]["sessionId"] == old
    assert {p["sessionId"] for g in result["series"] for p in g["points"]} == {old, current, demo}
    assert result["recommendations"] == []
    assert read(old)["recommendations"][0]["criterionCode"] == "D2.2"
    assert read(demo)["recommendations"][0]["criterionCode"] == "D1.1"
    assert read(incomplete)["recommendations"] == read(fallback)["recommendations"] == []


@pytest.mark.parametrize("provider,profile,model", [
    ("chatgpt-plan", "chatgpt-plan-claims-v1", "gpt-plan-test"),
    ("openai-compatible", "byok-deepseek-json-v1-claims-v1", "deepseek-v4-pro"),
])
def test_cloud_protocol_separates_series_and_cross_task_recommendations(measurements, provider, profile, model):
    add, read = measurements
    base = dict(fmt=None, external_provider=provider, profile_id=profile, model=model)
    old = add(1, levels={"D2.2": 1}, **base)
    later = add(2, cleared=True, **base)
    # 两份 claims-v1 报告可能分别来自 v0.6.6 和 v0.6.7。不能据此求平均。
    assert read()["recommendations"] == []
    assert read(old, report_only=True)["recommendations"][0]["criterionCode"] == "D2.2"
    other_task = add(3, "p02", levels={"D5.1": 1}, **base)
    assert [item["criterionCode"] for item in read()["recommendations"]] == ["D5.1"]
    rev1 = [add(day, review_protocol="rev-v1", levels={"D1.1": 1}, **base) for day in (4, 5)]
    rev2 = [add(day, review_protocol="rev-v2", levels={"D2.2": 1}, **base) for day in (6, 7)]
    rev3 = [add(day, review_protocol="rev-v3", levels={"D5.1": 1}, **base) for day in (8, 9)]
    rev4 = [add(day, review_protocol="rev-v4", **base) for day in (10, 11)]
    current = [add(day, review_protocol="rev-v5", **base) for day in (12, 13)]
    history = read()
    groups = [[p["sessionId"] for p in group["points"]] for group in history["series"]]
    assert sorted(groups) == sorted([[old], [later], [other_task], rev1, rev2, rev3, rev4, current])
    assert history["recommendations"] == []
    assert read(other_task)["recommendations"][0]["criterionCode"] == "D5.1"


@pytest.mark.parametrize("profile", [
    {"simulated": True, "model": "mock-judge-demo-v7"},
    {"fmt": None, "profile_id": "byok-deepseek-json-v1-claims-v1", "model": "deepseek-v4-pro",
     "review_protocol": "rev-v5"},
])
def test_controlled_and_practice_results_keep_separate_series_and_recommendations(measurements, profile):
    add, read = measurements
    practice = add(1, **profile)
    original = read()["series"][0]["seriesId"]
    controlled = [add(day, controlled=True, levels={"D5.1": 1}, **profile) for day in (2, 3)]
    other_task = add(4, "p02", controlled=True, levels={"D5.1": 1}, **profile)
    assert read(other_task)["recommendations"][0]["criterionCode"] == "D5.1"
    latest = add(5, cleared=True, **profile)
    history = read()
    series = {s["seriesId"]: [p["sessionId"] for p in s["points"]] for s in history["series"]}
    assert series[original] == [practice, latest]
    single = read(controlled[0], report_only=True)
    assert series[single["series"][0]["seriesId"]] == controlled
    assert single["recommendations"][0]["criterionCode"] == "D5.1"
    assert history["recommendations"] == []


def test_legacy_local_review_format_keeps_matching_reports_comparable(measurements):
    add, read = measurements
    first = add(1, fmt="ref-v5", legacy=True, levels={"D2.2": 1})
    second = add(2, fmt="ref-v5", legacy=True, levels={"D2.2": 3}, cleared=True)
    history = read()
    [group] = history["series"]
    assert [point["sessionId"] for point in group["points"]] == [first, second]
    assert "同组 2 次平均" in history["recommendations"][0]["reason"]


def test_recommendations_keep_task_scores_distinct_and_rotate_all_visible_tasks(measurements):
    add, read = measurements
    add(1, "p02", fmt="ref-v3", levels={"D5.1": 1})
    add(2, levels={"D1.1": 1, "D2.2": 1})
    add(3, levels={"D1.1": 3, "D2.2": 3}, cleared=True)
    add(4, "i01", levels={"D3.2": 1})
    page = read(limit=1)
    assert page["nextCursor"]
    advice = page["recommendations"]
    assert advice == read(limit=1, cursor=page["nextCursor"])["recommendations"]
    assert {r["criterionCode"] for r in advice} == {"D1.1", "D2.2", "D3.2"}
    [d2] = [r for r in advice if r["dimensionCode"] == "D2"]
    assert "C01" in d2["reason"] and "25.0/100" in d2["reason"] and "2.0 级" in d2["reason"]
    # 不同模型下练过的 P02 不参与平均，仍然影响轮换顺序。
    add(5, "c02", partial=True)
    [d1] = [r for r in read()["recommendations"] if r["dimensionCode"] == "D1"]
    assert d1["scenarioStableKeys"].index("p02") < d1["scenarioStableKeys"].index("c02")


def test_simulated_history_uses_latest_model_and_same_task_version(measurements):
    add, read = measurements
    add(1, simulated=True, model="mock-judge-demo-v6", levels={"D2.2": 1})
    add(2, simulated=True, model="mock-judge-demo-v7", legacy=True, levels={"D1.1": 1})
    add(3, simulated=True, model="mock-judge-demo-v7", levels={"D5.1": 2})
    result = read()
    assert result["baseline"] is None
    assert len(result["series"]) == 3
    assert [r["criterionCode"] for r in result["recommendations"]] == ["D5.1"]


def test_same_legacy_comparison_key_still_separates_review_format_and_model(measurements):
    add, read = measurements
    # 老配置可能沿用同一个标签和系列标识。不能因缺少新字段而忽略已有的模型身份。
    shared = {"legacy": True, "profile_id": "unknown"}
    old = add(1, fmt="ref-v3", levels={"D2.2": 1}, **shared)
    add(2, actual="other-model", levels={"D3.1": 1}, **shared)
    add(3, levels={"D5.1": 2}, **shared)
    result = read()
    assert sum(len(s["points"]) for s in result["series"]) == 3
    assert [r["criterionCode"] for r in result["recommendations"]] == ["D5.1"]
    assert read(old)["recommendations"][0]["criterionCode"] == "D2.2"


def test_separate_task_weaknesses_rank_once_per_dimension_in_one_catalog_read(
    measurements, sqlite_session,
):
    add, read = measurements
    add(1, levels={"D1.1": 1, "D2.2": 2})
    add(2, "i01", levels={"D1.3": 3, "D1.1": 3, "D3.2": 1})
    reads = []
    event.listen(sqlite_session.connection(), "after_cursor_execute", lambda *_: reads.append(1))
    advice = read()["recommendations"]
    assert len(reads) == 3  # 报告与冻结口径、批量指标、可练题库
    assert [r["criterionCode"] for r in advice] == ["D2.2", "D1.1", "D3.2"]
    assert "C01" in advice[1]["reason"] and "I01" in advice[2]["reason"]


def test_growth_repeated_rubric_is_not_decoded_for_every_point(measurements, sqlite_session, monkeypatch):
    from career_sim.usecases import growth

    add, read = measurements
    add(0, partial=True)
    first = add(1, levels={"D1.1": 1})
    second = add(2, levels={"D1.1": 3})
    other = add(3, key="i01", levels={"D1.1": 3})
    seen = []
    original = growth._dimension_scores_for_rubric

    def capture(rubric, rows):
        seen.append(rubric["dimensions"])
        return original(rubric, rows)

    monkeypatch.setattr(growth, "_dimension_scores_for_rubric", capture)
    calls = []
    event.listen(sqlite_session.connection(), "after_cursor_execute", lambda *_: calls.append(1))
    out = read()
    assert len(calls) == 3
    assert len(out["incomparable"]) == 1
    assert len(seen) == 3
    assert seen[0] is seen[1] and seen[1] is not seen[2]
    points = {p["sessionId"]: p for g in out["series"] for p in g["points"]}
    assert set(points) == {first, second, other}
    assert points[first]["dimensionScores"]["D1"] < points[second]["dimensionScores"]["D1"]
