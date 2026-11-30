"""受控施测与脱敏研究回执包（research-receipt.v1）构造用例。"""

from __future__ import annotations

import hashlib
import json
import math
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from career_sim.domain.models import (
    Account,
    Principal,
    Report,
    ReportStatus,
    SessionState,
    StudyEnrollment,
    StudyStatus,
    TrainingSession,
    Turn,
    TurnState,
    Utterance,
    UtteranceKind,
)
from career_sim.enums import CriterionStatus
from career_sim.errors import ApiError, FieldIssue, not_found
from career_sim.errors import ErrorCode as E
from career_sim.usecases import evaluation, training
from career_sim.usecases.release_content import release_pack_from_db

_ALLOWED_ARMS = frozenset({"intervention", "control", "unspecified"})
_ALLOWED_TIMEPOINTS = frozenset({"T0", "T4", "practice"})
_ALLOWED_FORMS = frozenset({"form_a", "form_b"})
_RETRYABLE_STATES = frozenset({"SUBMITTED", "SCORE_FAILED"})

_ACOUSTIC_NUMERIC_FIELDS = (
    "speechRateCharsPerMin",
    "pauseCount",
    "totalPauseSec",
    "meanPauseSec",
    "fillerWordCount",
    "fillerRate",
    "effectiveSpeechSec",
    "sampleCount",
)
_ACOUSTIC_INT_FIELDS = frozenset({"pauseCount", "fillerWordCount", "sampleCount"})

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_WIN_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\/\s\"']+", re.IGNORECASE)
_POSIX_USER_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/(?:Users|home)/[^/\s\"']+")
_CN_MOBILE_RE = re.compile(r"(?<![0-9A-Za-z])(?:\+?86[-\s]?)?1[3-9]\d{9}(?![0-9A-Za-z])")
_LANDLINE_RE = re.compile(r"(?<![0-9A-Za-z])0\d{2,3}-\d{7,8}(?![0-9A-Za-z])")
_RAW_AUDIO_HEADERS = ("OggS", "fLaC", "ID3")
_RAW_AUDIO_BASE64_PREFIXES = ("UklGR", "T2dnUw", "SUQz", "GkXfo")


def _value_of(value: Any) -> str:
    return value.value if hasattr(value, "value") else str(value)


def _iso_z(value: datetime | None) -> str:
    if value is None:
        return ""
    dt = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return dt.isoformat(timespec="seconds").replace("+00:00", "Z")


def _normalize_number(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise ApiError(E.REPORT_NOT_READY, "报告数值格式异常，无法导出研究回执。", retryable=False)
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ApiError(E.REPORT_NOT_READY, "报告数值格式异常，无法导出研究回执。", retryable=False) from exc
    if not math.isfinite(num):
        raise ApiError(E.REPORT_NOT_READY, "报告包含非有限数值，无法导出研究回执。", retryable=False)
    return 0.0 if num == 0.0 else num


def _canonical_jcs(value: Any) -> str:
    """RFC 8785 JCS 等价规范化序列化（与 research/receipt_importer.py 一致）。"""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("非有限浮点数无法进行 JCS 规范化")
        normalized = 0.0 if value == 0.0 else value
        return repr(normalized)
    if isinstance(value, list):
        return "[" + ",".join(_canonical_jcs(item) for item in value) + "]"
    if isinstance(value, dict):
        parts: list[str] = []
        for key in sorted(value.keys()):
            if not isinstance(key, str):
                raise TypeError("JSON 对象键必须为字符串")
            parts.append(json.dumps(key, ensure_ascii=False) + ":" + _canonical_jcs(value[key]))
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"不支持的 JCS 类型: {type(value).__name__}")


def _compute_jcs_sha256(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_jcs(payload).encode("utf-8")).hexdigest()


def _not_ready(training_session: TrainingSession) -> ApiError:
    guidance = {
        "OPEN": "会话仍在进行中，请先提交作答。",
        "SUBMITTED": "评分仍在进行中，请稍后重试。",
        "ABANDONED": "会话已放弃，不会生成报告。",
        "DELETING": "会话正在删除，报告将不可用。",
        "SCORE_FAILED": "评分失败，可调用 retry-score 用同一快照重试。",
    }
    state = _value_of(training_session.state)
    return ApiError(
        E.REPORT_NOT_READY,
        guidance.get(state, "报告尚未就绪。"),
        retryable=state in _RETRYABLE_STATES,
        details=[FieldIssue(field="state", issue=state)],
    )


def _is_pii_or_caller_identity(
    session: Session,
    principal_id: uuid.UUID,
    value: str,
) -> bool:
    lower = value.lower()
    if "data:audio/" in lower or "file://" in lower:
        return True
    if (value.startswith("RIFF") and "WAVE" in value[:16]) or value.startswith(
        _RAW_AUDIO_HEADERS
    ):
        return True
    if len(value) >= 16 and value.startswith(_RAW_AUDIO_BASE64_PREFIXES):
        return True
    if (
        _WIN_USER_PATH_RE.search(value)
        or _POSIX_USER_PATH_RE.search(value)
        or _EMAIL_RE.search(value)
        or _CN_MOBILE_RE.search(value)
        or _LANDLINE_RE.search(value)
    ):
        return True

    principal = session.get(Principal, principal_id)
    account = session.execute(
        select(Account).where(Account.principal_id == principal_id)
    ).scalar_one_or_none()
    identity_values: list[str] = []
    if account is not None:
        if account.handle_norm and account.handle_norm.strip():
            identity_values.append(account.handle_norm.strip())
        if account.handle_display and account.handle_display.strip():
            identity_values.append(account.handle_display.strip())
    if (
        principal is not None
        and principal.display_alias
        and principal.display_alias.strip()
    ):
        identity_values.append(principal.display_alias.strip())
    for ident in identity_values:
        ident_lower = ident.lower()
        if lower == ident_lower or (
            len(ident_lower) >= 3 and ident_lower in lower
        ):
            return True
    return False


def _resolve_pseudonym(
    session: Session,
    principal_id: uuid.UUID,
    override: str | None,
) -> str:
    if override is not None:
        cleaned = override.strip()
        if not cleaned or len(cleaned) > 64:
            raise ApiError(
                E.VALIDATION_FAILED,
                "studyPseudonym 必须为 1–64 个字符。",
                details=[FieldIssue(field="studyPseudonym", issue="invalid")],
            )
        if _is_pii_or_caller_identity(session, principal_id, cleaned):
            raise ApiError(
                E.VALIDATION_FAILED,
                "studyPseudonym 不能包含账号标识或直接个人隐私信息。",
                details=[FieldIssue(field="studyPseudonym", issue="pii_forbidden")],
            )
        return cleaned
    enrollment = session.execute(
        select(StudyEnrollment)
        .where(
            StudyEnrollment.principal_id == principal_id,
            StudyEnrollment.status == StudyStatus.ACTIVE.value,
        )
        .order_by(StudyEnrollment.created_at.desc(), StudyEnrollment.id.desc())
    ).scalars().first()
    if enrollment is not None and enrollment.research_pseudonym_id.strip():
        return enrollment.research_pseudonym_id.strip()
    digest = hashlib.sha256(str(principal_id).encode("utf-8")).hexdigest()[:12].upper()
    return f"SUBJ-{digest}"


def _resolve_batch_field(
    *,
    field_name: str,
    override: str | None,
    allowed: frozenset[str],
    session_values: list[str | None],
    default: str | None,
) -> str | None:
    if override is not None:
        if override not in allowed:
            raise ApiError(
                E.VALIDATION_FAILED,
                f"{field_name} 取值不合法。",
                details=[FieldIssue(field=field_name, issue="invalid")],
            )
        return override
    distinct = {v for v in session_values if v is not None}
    if len(distinct) > 1:
        raise ApiError(
            E.VALIDATION_FAILED,
            f"批次内会话的 {field_name} 不一致，请显式指定 {field_name}。",
            details=[FieldIssue(field=field_name, issue="conflicting_values")],
        )
    return next(iter(distinct), default)


def _extract_numeric_acoustic(report_dict: dict[str, Any]) -> dict[str, int | float] | None:
    raw = (report_dict.get("auxiliaryMetrics") or {}).get("acoustic")
    if not isinstance(raw, dict):
        return None
    cleaned: dict[str, int | float] = {}
    for key in _ACOUSTIC_NUMERIC_FIELDS:
        if key not in raw or raw[key] is None:
            continue
        val = raw[key]
        if isinstance(val, bool) or not isinstance(val, int | float | Decimal):
            continue
        if isinstance(val, float) and not math.isfinite(val):
            raise ApiError(
                E.REPORT_NOT_READY,
                "报告包含非有限数值，无法导出研究回执。",
                retryable=False,
            )
        if isinstance(val, Decimal) and not val.is_finite():
            raise ApiError(
                E.REPORT_NOT_READY,
                "报告包含非有限数值，无法导出研究回执。",
                retryable=False,
            )
        if key in _ACOUSTIC_INT_FIELDS:
            int_val = int(val)
            if int_val >= 0:
                cleaned[key] = int_val
        else:
            num_val = _normalize_number(val)
            if num_val is not None and num_val >= 0.0:
                cleaned[key] = num_val
    return cleaned or None


def _criterion_weights(rubric: dict[str, Any]) -> dict[str, float]:
    weights: dict[str, float] = {}
    for dim in rubric.get("dimensions", []):
        for behavior in dim.get("behaviors", []):
            code = str(behavior.get("code", "")).strip()
            if not code:
                continue
            try:
                weight = float(behavior.get("weight", 1.0) or 1.0)
            except (TypeError, ValueError):
                weight = 1.0
            weights[code] = weight if (math.isfinite(weight) and weight > 0.0) else 1.0
    return weights


def _build_session_entry(
    session: Session,
    training_session: TrainingSession,
    report: Report,
    *,
    now: datetime,
) -> dict[str, Any]:
    rp = evaluation.report_payload(session, report)
    pack = release_pack_from_db(session, report.release_id)
    weight_by_code = _criterion_weights(pack.rubric)

    session_digest = hashlib.sha256(
        f"career-sim:session:{training_session.id}:report:{report.id}".encode("utf-8")
    ).hexdigest()
    task_code = (
        f"{pack.scenario_stable_key.upper()}-v{pack.scenario_version}"
        if pack.scenario_version > 1
        else pack.scenario_stable_key.upper()
    )
    completed_at = _iso_z(
        training_session.report_ready_at
        or report.published_at
        or training_session.submitted_at
        or now
    )
    provider_profile_id = (
        str((rp.get("generatedBy") or {}).get("providerProfileId") or "").strip() or None
    )
    dimensions: dict[str, float | None] = {
        str(d["code"]): _normalize_number(d.get("score")) for d in rp["dimensions"]
    }

    criteria: list[dict[str, Any]] = []
    for item in rp["criteria"]:
        code = str(item["code"])
        status = str(item["status"])
        if status == CriterionStatus.OBSERVED.value:
            level: int | None = int(item["level"])
            quotes = [
                str(ev["quote"])
                for ev in (item.get("evidence") or [])
                if ev.get("quote") is not None
            ]
        else:
            level = None
            quotes = []
        criteria.append(
            {
                "code": code,
                "status": status,
                "level": level,
                "weight": _normalize_number(weight_by_code.get(code, 1.0)),
                "evidenceQuotes": quotes,
            }
        )

    turns = list(
        session.execute(
            select(Turn)
            .where(
                Turn.session_id == training_session.id,
                Turn.state == TurnState.COMPLETE.value,
            )
            .order_by(Turn.ordinal.asc())
        )
        .scalars()
        .all()
    )
    transcript_turns: list[dict[str, Any]] = []
    for idx, turn in enumerate(turns, start=1):
        confirmed = session.execute(
            select(Utterance).where(
                Utterance.turn_id == turn.id,
                Utterance.kind == UtteranceKind.STUDENT_CONFIRMED.value,
            )
        ).scalar_one_or_none()
        transcript_turns.append(
            {
                "turnIndex": idx,
                "rolePrompt": str(turn.question_text or ""),
                "userConfirmedText": str(confirmed.text if confirmed is not None else ""),
            }
        )

    entry: dict[str, Any] = {
        "sessionDigest": session_digest,
        "scenarioStableKey": pack.scenario_stable_key,
        "taskCode": task_code,
        "releaseVersion": int(pack.scenario_version),
        "roleStableKey": pack.role_stable_key,
        "completedAt": completed_at,
        "providerProfileId": provider_profile_id,
        "quality": str(rp["quality"]),
        "overallScore": _normalize_number(rp.get("overallScore")),
        "dimensions": dimensions,
        "criteria": criteria,
        "transcriptTurns": transcript_turns,
    }
    acoustic = _extract_numeric_acoustic(rp)
    if acoustic is not None:
        entry["auxiliaryAcoustic"] = acoustic
    return entry


def build_research_receipt(
    session: Session,
    *,
    principal_id: uuid.UUID,
    session_ids: Sequence[str],
    study_pseudonym: str | None = None,
    study_arm: str | None = None,
    timepoint: str | None = None,
    form_id: str | None = None,
    now: datetime,
) -> dict[str, Any]:
    """校验所有权与报告就绪态后，构造带 JCS SHA-256 摘要的 research-receipt.v1 回执包。"""
    if not session_ids:
        raise ApiError(
            E.VALIDATION_FAILED,
            "sessionIds 至少需要 1 个会话。",
            details=[FieldIssue(field="sessionIds", issue="min_items")],
        )

    # 1. 所有权与存在性校验最先执行（非所有者/已删除一律 404，不泄露存在性）。
    trainings: list[TrainingSession] = []
    for sid in session_ids:
        row = training.get_owned_session(session, principal_id, sid)
        if row is None:
            raise not_found()
        trainings.append(row)

    # 2. 禁止重复会话 ID（否则会生成重复 sessionDigest 导致研究导入器拒收）。
    if len({t.id for t in trainings}) != len(trainings):
        raise ApiError(
            E.VALIDATION_FAILED,
            "sessionIds 不能包含重复会话。",
            details=[FieldIssue(field="sessionIds", issue="duplicate")],
        )

    # 3. 报告就绪态校验（任一会话未到 REPORT_READY / published -> 409）。
    pairs: list[tuple[TrainingSession, Report]] = []
    for row in trainings:
        state = _value_of(row.state)
        report = evaluation.report_for_session(session, row)
        if (
            state != SessionState.REPORT_READY.value
            or report is None
            or _value_of(report.status) != ReportStatus.PUBLISHED.value
        ):
            raise _not_ready(row)
        pairs.append((row, report))

    resolved_pseudonym = _resolve_pseudonym(session, principal_id, study_pseudonym)
    resolved_arm = _resolve_batch_field(
        field_name="studyArm",
        override=study_arm,
        allowed=_ALLOWED_ARMS,
        session_values=[t.study_arm for t in trainings],
        default="unspecified",
    )
    resolved_timepoint = _resolve_batch_field(
        field_name="timepoint",
        override=timepoint,
        allowed=_ALLOWED_TIMEPOINTS,
        session_values=[t.timepoint for t in trainings],
        default="practice",
    )
    resolved_form_id = _resolve_batch_field(
        field_name="formId",
        override=form_id,
        allowed=_ALLOWED_FORMS,
        session_values=[t.form_id for t in trainings],
        default=None,
    )
    resolved_controlled = all(bool(t.controlled_mode) for t in trainings)

    session_entries = [
        _build_session_entry(session, row, report, now=now)
        for row, report in pairs
    ]

    payload: dict[str, Any] = {
        "packageId": str(uuid.uuid4()),
        "studyPseudonym": resolved_pseudonym,
        "studyArm": resolved_arm,
        "timepoint": resolved_timepoint,
        "formId": resolved_form_id,
        "controlledMode": resolved_controlled,
        "sessions": session_entries,
    }
    return {
        "schemaVersion": "research-receipt.v1",
        "exportedAt": _iso_z(now),
        "integrity": {
            "algorithm": "sha256-jcs",
            "payloadDigest": _compute_jcs_sha256(payload),
        },
        "payload": payload,
    }


__all__ = ["build_research_receipt"]
