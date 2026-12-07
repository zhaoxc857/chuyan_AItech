"""契约枚举的 Python 侧唯一来源。

这些枚举与 ``contracts/enums.json`` 的 ``$defs`` 一一对应；
``tests/test_enums_contract.py`` 会逐组比对，防止两处漂移
（contracts/README.md 冻结规则第 1、2 条）。

新增枚举值必须：
1. 追加到 ``contracts/enums.json`` 对应 ``$defs``；
2. 追加到本文件对应枚举类；
3. 保持 ``tests/test_enums_contract.py`` 绿色。
"""

from __future__ import annotations

import enum


class SessionState(str, enum.Enum):
    """docs/domain-and-api.md §2 会话状态机。"""

    OPEN = "OPEN"
    SUBMITTED = "SUBMITTED"
    ABANDONED = "ABANDONED"
    REPORT_READY = "REPORT_READY"
    SCORE_FAILED = "SCORE_FAILED"
    DELETING = "DELETING"


class TurnState(str, enum.Enum):
    """ASR_PENDING→TRANSCRIPT_REVIEW→ROLE_PENDING→COMPLETE；FAILED 可文字恢复。"""

    ASR_PENDING = "ASR_PENDING"
    TRANSCRIPT_REVIEW = "TRANSCRIPT_REVIEW"
    ROLE_PENDING = "ROLE_PENDING"
    FAILED = "FAILED"
    COMPLETE = "COMPLETE"
    DISCARDED = "DISCARDED"


class RoleMode(str, enum.Enum):
    """model=已批准模型按阶段上下文组织表达；script_fallback=改用预审固定话术。"""

    MODEL = "model"
    SCRIPT_FALLBACK = "script_fallback"


class Quality(str, enum.Enum):
    """REPORT_READY 可携带的报告质量。"""

    COMPLETE = "complete"
    PARTIAL = "partial"
    INSUFFICIENT = "insufficient"


class CriterionStatus(str, enum.Enum):
    OBSERVED = "observed"
    NOT_OBSERVED = "not_observed"
    NOT_APPLICABLE = "not_applicable"


class DimensionStatus(str, enum.Enum):
    OBSERVED = "observed"
    NOT_OBSERVED = "not_observed"
    NOT_APPLICABLE = "not_applicable"


class Modality(str, enum.Enum):
    TEXT = "text"
    VOICE = "voice"


class ConfirmSource(str, enum.Enum):
    CORRECTED_ASR = "corrected_asr"
    TYPED_RECOVERY = "typed_recovery"


class ConsentPurpose(str, enum.Enum):
    TRAINING_NOTICE = "training_notice"
    TEXT_EGRESS = "text_egress"
    VOICE_ASR_EGRESS = "voice_asr_egress"
    RESEARCH_PARTICIPATION = "research_participation"


class PrincipalKind(str, enum.Enum):
    ACCOUNT = "account"
    GUEST = "guest"


class AllowedAction(str, enum.Enum):
    VIEW_STATUS = "view_status"
    CREATE_TURN = "create_turn"
    CONFIRM_TURN = "confirm_turn"
    DISCARD_TURN = "discard_turn"
    SUBMIT = "submit"
    ABANDON = "abandon"
    RETRY_SCORE = "retry_score"
    VIEW_REPORT = "view_report"
    EXPORT_REPORT = "export_report"
    DELETE_SESSION = "delete_session"


class NotObservedReason(str, enum.Enum):
    NO_OPPORTUNITY = "no_opportunity"
    NO_VALID_EVIDENCE = "no_valid_evidence"
    RATER_DISAGREEMENT = "rater_disagreement"
    NOT_APPLICABLE = "not_applicable"
    MODALITY_UNAVAILABLE = "modality_unavailable"


class JudgeRejectionReason(str, enum.Enum):
    UNKNOWN_CRITERION = "unknown_criterion"
    INVALID_LEVEL = "invalid_level"
    MISSING_EVIDENCE = "missing_evidence"
    EVIDENCE_NOT_IN_SNAPSHOT = "evidence_not_in_snapshot"
    #: 短引在所引句段内出现 **0 次**（错引/引文不存在）。
    #: contracts/enums.json v1.1.0 新增：与「出现 ≥2 次」的 quote_not_unique 分开，
    #: 便于监测「引文根本不存在」与「引文无法唯一匹配」两类不同缺陷。
    QUOTE_NOT_IN_SEGMENT = "quote_not_in_segment"
    #: 短引在所引句段内出现 **≥2 次**，无法唯一匹配。
    QUOTE_NOT_UNIQUE = "quote_not_unique"
    ROLE_UTTERANCE_QUOTED = "role_utterance_quoted"
    SCHEMA_INVALID = "schema_invalid"
    OUTPUT_UNPARSABLE = "output_unparsable"


class IncomparableReason(str, enum.Enum):
    DIFFERENT_TASK_VERSION = "different_task_version"
    DIFFERENT_RUBRIC_VERSION = "different_rubric_version"
    DIFFERENT_SCORER_POLICY = "different_scorer_policy"
    DIFFERENT_PROVIDER_PROFILE = "different_provider_profile"
    DIFFERENT_LANGUAGE = "different_language"
    DIFFERENT_INPUT_CONTRACT = "different_input_contract"
    SCRIPT_FALLBACK_AFFECTED = "script_fallback_affected"
    INSUFFICIENT_POINTS = "insufficient_points"
    QUALITY_NOT_COMPLETE = "quality_not_complete"


class TurnFailureCode(str, enum.Enum):
    ASR_TIMEOUT = "ASR_TIMEOUT"
    ASR_UNRECOGNIZED = "ASR_UNRECOGNIZED"
    AUDIO_TOO_LARGE = "AUDIO_TOO_LARGE"
    AUDIO_TOO_LONG = "AUDIO_TOO_LONG"
    AUDIO_FORMAT_UNSUPPORTED = "AUDIO_FORMAT_UNSUPPORTED"
    PROVIDER_TIMEOUT = "PROVIDER_TIMEOUT"
    PROVIDER_INVALID_OUTPUT = "PROVIDER_INVALID_OUTPUT"
    PROVIDER_SUSPECTED_LEAK = "PROVIDER_SUSPECTED_LEAK"


class ErrorCode(str, enum.Enum):
    UNAUTHENTICATED = "UNAUTHENTICATED"
    CSRF_TOKEN_INVALID = "CSRF_TOKEN_INVALID"
    FORBIDDEN = "FORBIDDEN"
    RESOURCE_NOT_FOUND = "RESOURCE_NOT_FOUND"
    CONSENT_REQUIRED = "CONSENT_REQUIRED"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    TEXT_TOO_LONG = "TEXT_TOO_LONG"
    AUDIO_TOO_LARGE = "AUDIO_TOO_LARGE"
    AUDIO_TOO_LONG = "AUDIO_TOO_LONG"
    AUDIO_FORMAT_UNSUPPORTED = "AUDIO_FORMAT_UNSUPPORTED"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    IDEMPOTENCY_KEY_REQUIRED = "IDEMPOTENCY_KEY_REQUIRED"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    IF_MATCH_REQUIRED = "IF_MATCH_REQUIRED"
    STALE_REVISION = "STALE_REVISION"
    RELEASE_CHANGED = "RELEASE_CHANGED"
    SCENARIO_UNAVAILABLE = "SCENARIO_UNAVAILABLE"
    SESSION_NOT_OPEN = "SESSION_NOT_OPEN"
    TURN_PENDING = "TURN_PENDING"
    TURN_NOT_CONFIRMABLE = "TURN_NOT_CONFIRMABLE"
    TURN_NOT_DISCARDABLE = "TURN_NOT_DISCARDABLE"
    SUBMIT_NOT_ALLOWED = "SUBMIT_NOT_ALLOWED"
    SCORE_RETRY_TOO_SOON = "SCORE_RETRY_TOO_SOON"
    REPORT_NOT_READY = "REPORT_NOT_READY"
    REPORT_NOT_EXPORTABLE = "REPORT_NOT_EXPORTABLE"
    HANDLE_TAKEN = "HANDLE_TAKEN"
    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    RATE_LIMITED = "RATE_LIMITED"
    PROVIDER_UNAVAILABLE = "PROVIDER_UNAVAILABLE"
    TTS_TEXT_UNAVAILABLE = "TTS_TEXT_UNAVAILABLE"
    TTS_UNAVAILABLE = "TTS_UNAVAILABLE"
    INTERNAL_ERROR = "INTERNAL_ERROR"


#: 枚举名（contracts/enums.json 的 $defs 键）→ Python 枚举类。
#: tests/test_enums_contract.py 按这张表逐组比对，缺组即失败。
ENUM_GROUPS: dict[str, type[enum.Enum]] = {
    "SessionState": SessionState,
    "TurnState": TurnState,
    "RoleMode": RoleMode,
    "Quality": Quality,
    "CriterionStatus": CriterionStatus,
    "DimensionStatus": DimensionStatus,
    "Modality": Modality,
    "ConfirmSource": ConfirmSource,
    "ConsentPurpose": ConsentPurpose,
    "PrincipalKind": PrincipalKind,
    "AllowedAction": AllowedAction,
    "NotObservedReason": NotObservedReason,
    "JudgeRejectionReason": JudgeRejectionReason,
    "IncomparableReason": IncomparableReason,
    "TurnFailureCode": TurnFailureCode,
    "ErrorCode": ErrorCode,
}


def values(enum_cls: type[enum.Enum]) -> tuple[str, ...]:
    """返回枚举的持久化值元组（与 contracts/enums.json 的顺序一致）。"""
    return tuple(member.value for member in enum_cls)


__all__ = [
    "ENUM_GROUPS",
    "AllowedAction",
    "ConfirmSource",
    "ConsentPurpose",
    "CriterionStatus",
    "DimensionStatus",
    "ErrorCode",
    "IncomparableReason",
    "JudgeRejectionReason",
    "Modality",
    "NotObservedReason",
    "PrincipalKind",
    "Quality",
    "RoleMode",
    "SessionState",
    "TurnFailureCode",
    "TurnState",
    "values",
]
