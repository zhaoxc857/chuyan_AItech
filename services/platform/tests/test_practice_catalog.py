"""专项练习目录应以已发布量规为准，并覆盖真实分页边界。"""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import event

from career_sim.content.loader import load_and_validate_pack, load_catalog_pack_paths
from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import Release, ReleaseStatus
from career_sim.usecases.catalog import list_scenarios
from career_sim.usecases.practice_targets import attach_targets

CONTENT = Path(__file__).resolve().parents[3] / "content"
RESERVED = {"c01", "i01", "i02", "p01"}
PAIRS = {"D6.2": ("i07", "i08"), "D5.1": ("i04", "i09"), "D5.2": ("c04", "c07")}


def seed(session, contracts, paths):
    expected = {}
    for path in paths:
        pack, result = load_and_validate_pack(path, contracts)
        assert result.ok, result.errors
        seed_release_pack(session, pack, contracts)
        if pack.stable_key not in RESERVED:
            expected[pack.stable_key] = sorted(
                b["code"] for d in pack.rubric["dimensions"] for b in d["behaviors"] if b["bound"]
            )
    session.commit()
    return expected


def test_only_public_practice_codes_and_batched_queries(sqlite_session_factory, contracts):
    with sqlite_session_factory() as session:
        expected = seed(session, contracts, [CONTENT / key / f"release.{key}.json" for key in ("c01", "p04", "i04")])
        statements = []

        def count(_conn, _cursor, statement, *_):
            if statement.lstrip().upper().startswith("SELECT"):
                statements.append(statement)

        engine = session.get_bind()
        event.listen(engine, "before_cursor_execute", count)
        try:
            items = list_scenarios(session, cursor=None, limit=20)["items"]
        finally:
            event.remove(engine, "before_cursor_execute", count)
        assert len(statements) <= 2  # 发布目录一次、当页量规一次
        assert len(items) == 3
        for item in items:
            key = item["scenarioStableKey"]
            assert item["dimensionCodes"]
            if key in RESERVED:
                assert "boundCriterionCodes" not in item
            else:
                assert item["boundCriterionCodes"] == expected[key]


@pytest.mark.postgres
def test_published_catalog_pages_and_same_role_rehearsals(pg_session, contracts, http_client):
    paths = load_catalog_pack_paths(CONTENT / "catalog.json")
    expected = seed(pg_session, contracts, paths)
    assert len(expected) == 18 and sum(map(len, expected.values())) == 201
    response = http_client.get("/api/v1/scenarios")
    assert response.status_code == 200
    first = response.json()
    assert len(first["items"]) == 20 and first["nextCursor"]
    second = http_client.get("/api/v1/scenarios", params={"cursor": first["nextCursor"]}).json()
    assert len(second["items"]) == 2 and second["nextCursor"] is None
    rows = first["items"] + second["items"]
    assert [r["scenarioStableKey"] for r in rows] == sorted(RESERVED.union(expected))
    for row in rows:
        key = row["scenarioStableKey"]
        assert not {"hiddenReferences", "probeKeys", "anchors", "rubric"}.intersection(row)
        if key in RESERVED:
            assert "boundCriterionCodes" not in row
        else:
            assert row["boundCriterionCodes"] == expected[key]
    for code, (a, b) in PAIRS.items():
        assert {k for k, codes in expected.items() if k[0] == a[0] and code in codes} == {a, b}
        notes = [{"scenarioStableKey": k, "criterionCode": code, "planned": True} for k in (a, b)]
        attach_targets(pg_session, notes)
        assert [n["nextScenarioKey"] for n in notes] == [b, a]

    retired = pg_session.query(Release).filter_by(stable_key="i08").one()
    retired.release_status = ReleaseStatus.RETIRED.value
    pg_session.commit()
    assert "i08" not in {i["scenarioStableKey"] for i in list_scenarios(pg_session, cursor=None, limit=50)["items"]}
    note = {"scenarioStableKey": "i07", "criterionCode": "D6.2", "planned": True}
    attach_targets(pg_session, [note])
    assert note.get("nextScenarioKey") not in RESERVED.union({"i07", "i08"})
