"""会话历史和训练中心摘要。使用真实结果集计数，防止先取全量再截页。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event

from career_sim.content.seed import seed_release_pack
from career_sim.domain.models import AssessmentSnapshot, Principal, Release, Report, TrainingSession
from career_sim.usecases import training

NOW = datetime(2026, 12, 1, tzinfo=UTC)
OWNER, OTHER = uuid4(), uuid4()


def _sid(number):
    return UUID(int=number)


@pytest.fixture(params=["sqlite_session", pytest.param("pg_session", marks=pytest.mark.postgres)])
def history(request, pack, contracts):
    db = request.getfixturevalue(request.param)
    release = db.get(Release, seed_release_pack(db, pack, contracts).release_id)
    db.add_all([Principal(id=key, kind="account") for key in (OWNER, OTHER)])
    db.flush()

    def add(number, state, *, created=0, updated=0, owner=OWNER, deleted=False, score=None):
        row = TrainingSession(
            id=_sid(number), principal_id=owner, release_id=release.id, state=state,
            created_at=NOW + timedelta(seconds=created),
            updated_at=NOW + timedelta(seconds=updated),
            deleted_at=NOW if deleted else None, modality="text", phase_code="opening",
        )
        db.add(row)
        if state == "REPORT_READY":
            row.quality = "complete" if score is not None else "partial"
            db.flush()
            snapshot = AssessmentSnapshot(
                session_id=row.id, principal_id=owner, release_id=release.id,
                rubric_version_id=release.rubric_version_id,
                prompt_version_id=release.prompt_version_id,
                scorer_policy_version="1.0.0", content_digest="synthetic",
            )
            db.add(snapshot)
            db.flush()
            db.add(Report(
                session_id=row.id, principal_id=owner, release_id=release.id,
                snapshot_id=snapshot.id, status="published", quality=row.quality,
                overall_score=score,
            ))

    # 创建时间相同时按 UUID 排序，跨时间时低 UUID 也应保留。
    add(30, "OPEN", created=-5, updated=3)
    add(13, "SCORE_FAILED", updated=1)
    add(10, "REPORT_READY", updated=1, score=54.5)
    add(11, "REPORT_READY", updated=4, score=0)
    add(12, "REPORT_READY", updated=2)
    add(14, "SUBMITTED", updated=1)
    add(1, "OPEN", created=1, updated=2)
    add(2, "OPEN", created=1, updated=9, owner=OTHER)
    add(3, "SCORE_FAILED", created=1, updated=9, deleted=True)
    add(4, "DELETING", created=1, updated=9)
    for number in range(100, 130):
        add(number, "ABANDONED", created=1, updated=9)
    db.flush()
    db.expunge_all()
    return db


@pytest.fixture()
def reads(history):
    counts = []
    conn = history.connection()

    def capture(_conn, cursor, *args):
        counts.append(cursor.rowcount)

    event.listen(conn, "after_cursor_execute", capture)
    try:
        yield counts
    finally:
        event.remove(conn, "after_cursor_execute", capture)


def test_session_history_limits_database_reads_and_preserves_zero(history, reads):
    page = training.list_sessions(history, OWNER, cursor=str(_sid(30)), limit=3)
    first, zero, partial = page["items"]
    assert [item["sessionId"] for item in page["items"]] == [str(_sid(i)) for i in (10, 11, 12)]
    assert first["scenarioStableKey"] == "c01"
    assert first["scenarioTitle"] == "向客户解释项目延期"
    assert first["overallScore"] == 54.5
    assert zero["overallScore"] == 0
    assert partial["hasReport"] and partial["quality"] == "partial"
    assert "overallScore" not in partial
    assert page["nextCursor"] == str(_sid(12))
    assert len(reads) <= 2  # 一条游标定位，另一次读取当页，禁止逐行查包或报告。
    if history.get_bind().dialect.name == "postgresql":
        assert sum(reads) <= 5  # 一个游标，三条记录和下一页探针。


def test_history_crosses_ties_and_excludes_deleted_or_foreign_rows(history):
    page = training.list_sessions(history, OWNER, cursor=str(_sid(12)), limit=4)
    assert [item["sessionId"] for item in page["items"]] == [str(_sid(i)) for i in (13, 14, 1, 4)]
    assert all(not item["hasReport"] and "overallScore" not in item for item in page["items"])
    tail = training.list_sessions(history, OWNER, cursor=page["nextCursor"], limit=30)
    assert len(tail["items"]) == 30 and tail["nextCursor"] is None
    assert training.list_sessions(history, OWNER, cursor=str(_sid(129)), limit=1) == {
        "items": [], "nextCursor": None,
    }


def test_invalid_history_cursors_restart_on_owners_first_page(history):
    for cursor in (None, "bad", str(_sid(10)).upper(), str(_sid(2)), str(_sid(3)), str(uuid4())):
        page = training.list_sessions(history, OWNER, cursor=cursor, limit=1)
        assert page["items"][0]["sessionId"] == page["nextCursor"] == str(_sid(30))


def test_latest_groups_by_update_time_and_id_in_one_read(history, reads):
    page = training.latest_sessions(history, OWNER)
    assert page["nextCursor"] is None
    assert [item["sessionId"] for item in page["items"]] == [str(_sid(i)) for i in (30, 14, 11)]
    assert page["items"][2]["overallScore"] == 0
    assert len(reads) == 1
    if history.get_bind().dialect.name == "postgresql":
        assert reads == [3]

    assert training.latest_sessions(history, uuid4()) == {"items": [], "nextCursor": None}
    assert [item["sessionId"] for item in training.latest_sessions(history, OTHER)["items"]] == [
        str(_sid(2))
    ]
    history.get(TrainingSession, _sid(13)).updated_at = NOW + timedelta(seconds=2)
    history.flush()
    assert training.latest_sessions(history, OWNER)["items"][1]["state"] == "SCORE_FAILED"
