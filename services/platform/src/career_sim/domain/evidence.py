"""证据锚定与评审输出校验（领域规则）。

docs/ai-and-scoring.md §3.3：服务端在已确认、换行统一、NFC 的作答上切出稳定
``segmentId``；模型只返回该句段上的精确短引。服务端验证
``utteranceId/segmentId/quote``，在句段中**须唯一匹配**，计算 Unicode 码点
``[startCp, endCp)`` 与作答摘要；匹配失败不自动模糊纠正。

未知指标、非枚举分值、无文本引用、引用别人的话或跨快照一律不采信（§3.2）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from career_sim.enums import JudgeRejectionReason, NotObservedReason
from career_sim.textutil import (
    count_code_points,
    count_quote_occurrences,
    find_unique_quote,
    normalize_text,
    text_digest,
)

_CRITERION_CODE_RE = re.compile(r"^D[1-8]\.[1-9]$")
_NOT_OBSERVED_REASONS = {item.value for item in NotObservedReason}
_VALID_LEVELS = {1, 2, 3, 4, 5}


@dataclass(frozen=True)
class AnswerSegments:
    """一条已确认学生作答的句段索引。"""

    utterance_id: str
    text: str
    segments: dict[str, str]

    @classmethod
    def build(cls, utterance_id: str, text: str, segments: dict[str, str]) -> AnswerSegments:
        return cls(
            utterance_id=utterance_id,
            text=normalize_text(text),
            segments={key: normalize_text(value) for key, value in segments.items()},
        )


@dataclass(frozen=True)
class VerifiedEvidence:
    utterance_id: str
    segment_id: str
    quote: str
    start_cp: int
    end_cp: int
    text_digest: str


@dataclass
class RejectedCandidate:
    code: str
    status: str
    level: object
    evidence: list
    reason: JudgeRejectionReason
    detail: str


@dataclass
class AcceptedCriterion:
    code: str
    status: str
    level: int | None
    evidence: list[VerifiedEvidence] = field(default_factory=list)
    finding: str | None = None
    action: str | None = None
    example: str | None = None
    not_observed_reason: str | None = None
    note: str | None = None


@dataclass
class EvidenceVerification:
    accepted: list[AcceptedCriterion] = field(default_factory=list)
    rejected: list[RejectedCandidate] = field(default_factory=list)

    @property
    def accepted_codes(self) -> tuple[str, ...]:
        return tuple(item.code for item in self.accepted)


def _digest(text: str) -> str:
    return text_digest(text)


def verify_judge_criteria(
    criteria: list,
    *,
    answers: dict[str, AnswerSegments],
    issued_criteria: tuple[str, ...],
    max_quote_code_points: int = 120,
) -> EvidenceVerification:
    """逐条校验评审候选；返回采信列表与拒收列表。"""
    result = EvidenceVerification()
    issued = set(issued_criteria)
    seen: set[str] = set()

    for raw in criteria:
        if not isinstance(raw, dict):
            result.rejected.append(
                RejectedCandidate(
                    code="",
                    status="",
                    level=None,
                    evidence=[],
                    reason=JudgeRejectionReason.SCHEMA_INVALID,
                    detail="候选不是对象",
                )
            )
            continue

        code = raw.get("code")
        status = raw.get("status")
        level = raw.get("level")
        evidence = raw.get("evidence")
        common = dict(
            code=str(code) if code is not None else "",
            status=str(status) if status is not None else "",
            level=level,
            evidence=list(evidence) if isinstance(evidence, list) else [],
        )

        def reject(
            reason: JudgeRejectionReason, detail: str, _common: dict = common
        ) -> None:
            result.rejected.append(RejectedCandidate(reason=reason, detail=detail, **_common))

        if not isinstance(code, str) or not _CRITERION_CODE_RE.match(code):
            reject(JudgeRejectionReason.UNKNOWN_CRITERION, f"指标编号形态非法: {code!r}")
            continue
        if code not in issued:
            reject(JudgeRejectionReason.UNKNOWN_CRITERION, f"应用清单中不存在 {code}")
            continue
        if code in seen:
            reject(JudgeRejectionReason.SCHEMA_INVALID, f"指标 {code} 重复出现")
            continue
        seen.add(code)

        if status not in {"observed", "not_observed", "not_applicable"}:
            reject(JudgeRejectionReason.SCHEMA_INVALID, f"status 非法: {status!r}")
            continue

        if status == "not_observed":
            reason = raw.get("notObservedReason")
            if reason not in _NOT_OBSERVED_REASONS:
                reject(
                    JudgeRejectionReason.SCHEMA_INVALID,
                    f"notObservedReason 非法: {reason!r}",
                )
                continue
            result.accepted.append(
                AcceptedCriterion(
                    code=code,
                    status="not_observed",
                    level=None,
                    not_observed_reason=str(reason),
                    note=raw.get("note"),
                )
            )
            continue

        if status == "not_applicable":
            result.accepted.append(
                AcceptedCriterion(code=code, status="not_applicable", level=None)
            )
            continue

        # status == observed
        if not isinstance(level, int) or isinstance(level, bool) or level not in _VALID_LEVELS:
            reject(JudgeRejectionReason.INVALID_LEVEL, f"等级必须是 1–5 的整数: {level!r}")
            continue
        if not isinstance(evidence, list) or not evidence:
            reject(
                JudgeRejectionReason.MISSING_EVIDENCE,
                "observed 必须带至少一条句段内唯一匹配的证据短引",
            )
            continue

        verified: list[VerifiedEvidence] = []
        failure: tuple[JudgeRejectionReason, str] | None = None
        for item in evidence:
            if not isinstance(item, dict):
                failure = (JudgeRejectionReason.SCHEMA_INVALID, "evidence 项不是对象")
                break
            utterance_id = item.get("utteranceId")
            segment_id = item.get("segmentId")
            quote = item.get("quote")
            if not isinstance(utterance_id, str) or utterance_id not in answers:
                failure = (
                    JudgeRejectionReason.EVIDENCE_NOT_IN_SNAPSHOT,
                    f"utteranceId 不在本次提交快照内: {utterance_id!r}",
                )
                break
            answer = answers[utterance_id]
            if not isinstance(segment_id, str) or segment_id not in answer.segments:
                failure = (
                    JudgeRejectionReason.EVIDENCE_NOT_IN_SNAPSHOT,
                    f"句段不存在: {utterance_id}/{segment_id!r}",
                )
                break
            if not isinstance(quote, str) or not quote:
                failure = (JudgeRejectionReason.SCHEMA_INVALID, "quote 必须是非空字符串")
                break
            if count_code_points(quote) > max_quote_code_points:
                failure = (
                    JudgeRejectionReason.SCHEMA_INVALID,
                    f"quote 超过 {max_quote_code_points} 码点",
                )
                break
            # 证据锚定失败按**定位结果**三分（contracts/enums.json v1.1.0）：
            #   - utteranceId / segmentId 解析不到      → evidence_not_in_snapshot（上面已处理）
            #   - 句段可解析但短引出现 **0 次**         → quote_not_in_segment
            #   - 句段可解析但短引出现 **≥2 次**        → quote_not_unique
            # 三者监测的缺陷不同：前者是引用错对象，中者是引文根本不存在，
            # 后者是引文无法唯一定位。混成一个原因会让质量监测看不出区别。
            occurrences = count_quote_occurrences(answer.segments[segment_id], quote)
            if occurrences == 0:
                failure = (
                    JudgeRejectionReason.QUOTE_NOT_IN_SEGMENT,
                    f"短引在所引句段 {segment_id} 内一次都没出现（错引），"
                    "服务端不自动模糊纠正",
                )
                break
            if occurrences >= 2:
                failure = (
                    JudgeRejectionReason.QUOTE_NOT_UNIQUE,
                    f"短引在句段 {segment_id} 内出现 {occurrences} 次，无法唯一匹配",
                )
                break
            span = find_unique_quote(answer.segments[segment_id], quote)
            if span is None:  # pragma: no cover - 上面已按次数分流，理论上到不了
                failure = (
                    JudgeRejectionReason.QUOTE_NOT_UNIQUE,
                    f"短引在句段 {segment_id} 内无法唯一匹配",
                )
                break
            start_cp, end_cp = span
            verified.append(
                VerifiedEvidence(
                    utterance_id=utterance_id,
                    segment_id=segment_id,
                    quote=quote,
                    start_cp=start_cp,
                    end_cp=end_cp,
                    text_digest=_digest(answer.segments[segment_id]),
                )
            )

        if failure is not None:
            reject(failure[0], failure[1])
            continue

        result.accepted.append(
            AcceptedCriterion(
                code=code,
                status="observed",
                level=int(level),
                evidence=verified,
                finding=raw.get("finding"),
                action=raw.get("action"),
                example=raw.get("example"),
                note=raw.get("note"),
            )
        )

    return result


__all__ = [
    "AcceptedCriterion",
    "AnswerSegments",
    "EvidenceVerification",
    "RejectedCandidate",
    "VerifiedEvidence",
    "verify_judge_criteria",
]
