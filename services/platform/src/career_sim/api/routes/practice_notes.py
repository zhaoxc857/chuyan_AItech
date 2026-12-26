"""只在本机保存普通练习的目标和改写草稿，独立于复评和研究导出。"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Response
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from career_sim.api.deps import PrincipalContext, WriteContext, get_session_factory, write_context
from career_sim.api.routes.byok import local_account
from career_sim.clock import iso_utc, utcnow
from career_sim.content.practice import RESERVED_FORM_KEYS
from career_sim.domain.models import (
    AssessmentSnapshot,
    CriterionResult,
    EvidenceSpan,
    PracticeNote,
    Release,
    Report,
    StudySlot,
    TrainingSession,
    Turn,
    Utterance,
)
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.usecases.practice_targets import attach_targets

router = APIRouter(prefix="/me", tags=["me"])
NOTE_TTL = timedelta(days=30)


class PracticeNoteInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sessionId: str = Field(min_length=1, max_length=64)
    utteranceId: str = Field(pattern=r"^answer-[0-9]{2}$")
    criterionCode: str = Field(pattern=r"^D[1-6]\.[1-3]$")
    draft: str | None = Field(min_length=1, max_length=1500, repr=False)
    planned: StrictBool
    expectedUpdatedAt: AwareDatetime | None

    @field_validator("expectedUpdatedAt", mode="before")
    @classmethod
    def timestamp_string(cls, value: object) -> object:
        # AwareDatetime 默认还会把数字和数字字符串解析为 Unix 时间。
        if value is not None and (not isinstance(value, str) or value[10:11].upper() != "T"):
            raise ValueError("请传入上次读取的 updatedAt，首次保存请传 null。")
        return value

    @field_validator("draft")
    @classmethod
    def valid_text(cls, value: str | None) -> str | None:
        if value is not None and ("\x00" in value or not value.strip()):
            raise ValueError("请输入有效草稿，清除草稿请传 null。")
        return value


def _utc(value: datetime) -> datetime:
    """SQLite 读取的 UTC 时间没有时区标记。"""
    return value.astimezone(UTC) if value.tzinfo else value.replace(tzinfo=UTC)


def _sources(owner: UUID):
    """读写共用同一归属和来源检查。已下发指标可作为目标，无需已有引文。"""
    return (
        select(
            TrainingSession.id.label("session_id"), Release.scenario_stable_key,
            Utterance.id.label("answer_id"), Utterance.utterance_key,
            CriterionResult.id.label("criterion_id"), CriterionResult.criterion_code,
            AssessmentSnapshot.answer_utterance_ids,
        )
        .select_from(TrainingSession)
        .join(Release, Release.id == TrainingSession.release_id)
        .join(Report, Report.session_id == TrainingSession.id)
        .join(AssessmentSnapshot, AssessmentSnapshot.id == Report.snapshot_id)
        .join(CriterionResult, CriterionResult.report_id == Report.id)
        .join(Utterance, Utterance.session_id == TrainingSession.id)
        .join(Turn, Turn.id == Utterance.turn_id)
        .where(
            TrainingSession.principal_id == owner, TrainingSession.deleted_at.is_(None),
            TrainingSession.state == "REPORT_READY", TrainingSession.controlled_mode.is_(False),
            TrainingSession.study_arm.is_(None), TrainingSession.timepoint.is_(None),
            TrainingSession.form_id.is_(None),
            ~select(StudySlot.id).where(StudySlot.session_id == TrainingSession.id).exists(),
            Report.status == "published", Report.principal_id == owner,
            Report.release_id == TrainingSession.release_id,
            AssessmentSnapshot.session_id == TrainingSession.id, AssessmentSnapshot.principal_id == owner,
            AssessmentSnapshot.release_id == TrainingSession.release_id,
            Turn.session_id == TrainingSession.id, Turn.state == "COMPLETE",
            Utterance.kind == "student_confirmed", Utterance.speaker == "student",
        )
    )


def _cited():
    # 只查是否确有该学生作答的引用。引文和文字在用户展开时才由前端取回核对。
    return and_(
        CriterionResult.status == "observed", CriterionResult.not_observed_reason.is_(None),
        select(EvidenceSpan.id).where(
            EvidenceSpan.criterion_result_id == CriterionResult.id,
            EvidenceSpan.session_id == TrainingSession.id, EvidenceSpan.report_id == Report.id,
            EvidenceSpan.turn_id == Turn.id, EvidenceSpan.utterance_id == Utterance.id,
        ).exists(),
    )


def _attach_comparisons(
    session: Session, owner: UUID, targets: list[tuple[dict[str, Any], datetime]],
) -> None:
    if not targets:
        return
    # 同一条批量查询只传输场次和指标的定位信息。不同题只提供行为对照，不用等级筛选。
    after = min(created for _, created in targets)
    query = (
        _sources(owner)
        .add_columns(TrainingSession.created_at, Report.published_at)
        .where(
            _cited(), CriterionResult.criterion_code.in_({item["criterionCode"] for item, _ in targets}),
            TrainingSession.created_at > after, Report.published_at > after,
            Release.scenario_stable_key.not_in(RESERVED_FORM_KEYS),
        )
        .order_by(TrainingSession.created_at.desc(), TrainingSession.id.desc())
    )
    latest: dict[str, dict[str, Any]] = {}
    for row in session.execute(query):
        if row.utterance_key in row.answer_utterance_ids:
            latest.setdefault(row.criterion_code, {}).setdefault(row.scenario_stable_key, row)
    for item, created in targets:
        for scenario, match in latest.get(item["criterionCode"], {}).items():
            if (scenario.lower() == item["scenarioStableKey"].lower()
                    or scenario.lower() in RESERVED_FORM_KEYS
                    or _utc(match.created_at) <= created or _utc(match.published_at) <= created):
                continue
            item.update(comparisonSessionId=str(match.session_id), comparisonScenarioKey=scenario)
            break


@router.get("/practice-notes", operation_id="listPracticeNotes")
def list_notes(
    principal: PrincipalContext = Depends(local_account), factory=Depends(get_session_factory),
) -> dict:
    query = (
        _sources(principal.principal_id)
        .join(PracticeNote, and_(
            PracticeNote.utterance_id == Utterance.id,
            PracticeNote.criterion_result_id == CriterionResult.id,
        ))
        .add_columns(PracticeNote, _cited().label("cited"))
        .where(PracticeNote.expires_at > utcnow())
        .order_by(
            PracticeNote.updated_at.desc(), TrainingSession.id, Utterance.utterance_key,
            CriterionResult.criterion_code,
        )
    )
    with factory() as session:
        items = []
        targets = []
        for row in session.execute(query):
            if row.utterance_key not in row.answer_utterance_ids:
                continue
            note = row.PracticeNote
            items.append({
                "sessionId": str(row.session_id), "scenarioStableKey": row.scenario_stable_key,
                "utteranceId": row.utterance_key, "criterionCode": row.criterion_code,
                "draft": note.draft, "planned": note.planned, "createdAt": iso_utc(note.created_at),
                "updatedAt": _utc(note.updated_at).isoformat(timespec="microseconds").replace("+00:00", "Z"),
                "expiresAt": iso_utc(note.expires_at),
            })
            # 草稿可以不加入计划。完成或移出计划后不再主动寻找对照。
            if note.planned and row.cited:
                targets.append((items[-1], _utc(note.created_at)))
        if items:
            attach_targets(session, items)
            _attach_comparisons(session, principal.principal_id, targets)
        return {"items": items}


@router.put(
    "/practice-notes", operation_id="savePracticeNote", status_code=204,
    dependencies=[Depends(local_account)],
)
def save_note(body: PracticeNoteInput, ctx: WriteContext = Depends(write_context)) -> Response:
    if ctx.replay is not None:
        return ctx.replay
    training = ctx.owned_session(body.sessionId)
    if training.controlled_mode or training.study_arm or training.timepoint or training.form_id:
        raise ApiError(E.FORBIDDEN, "受控和研究练习不提供本地草稿或计划。")
    if training.state != "REPORT_READY":
        raise ApiError(E.REPORT_NOT_READY, "请在报告发布后保存练习。")
    source = ctx.session.execute(_sources(ctx.principal.principal_id).where(
        TrainingSession.id == training.id, Utterance.utterance_key == body.utteranceId,
        CriterionResult.criterion_code == body.criterionCode,
    )).one_or_none()
    if source is None or body.utteranceId not in source.answer_utterance_ids:
        raise ApiError(E.VALIDATION_FAILED, "请选择已发布的普通练习报告中的作答和指标。")

    # 主体和会话锁串行化同一账号的保存，另锁笔记以防到期清理与续存交错。
    key = (source.answer_id, source.criterion_id)
    note = ctx.session.get(PracticeNote, key, with_for_update=True)
    now = utcnow()
    version = _utc(note.updated_at) if note is not None and _utc(note.expires_at) > now else None
    if body.expectedUpdatedAt != version:
        raise ApiError(E.STALE_REVISION, "练习计划或草稿已变更、清除或过期，请重新读取后再操作。")
    if body.draft is None and not body.planned:
        if note is not None:
            ctx.session.delete(note)
    else:
        if note is None:
            note = PracticeNote(utterance_id=key[0], criterion_result_id=key[1], created_at=now)
            ctx.session.add(note)
        elif version is None or (body.planned and not note.planned):
            # 保留草稿时也可能重建复练计划，只匹配本次加入以后新开的练习。
            note.created_at = now
        note.draft = body.draft
        note.planned = body.planned
        # 系统时钟精度有限或回拨时，同一笔记的连续写入仍需不同版本。
        note.updated_at = max(now, version + timedelta(microseconds=1)) if version else now
        note.expires_at = now + NOTE_TTL
    response = Response(status_code=204)
    ctx.remember(response)
    return response
