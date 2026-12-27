"""供应商适配器接口（协议 + 请求/回执数据结构）。

ADR-05 / docs/architecture.md §4：供应商适配器只负责**协议、预算与错误翻译**；
领域层不依赖任何供应商 SDK。P0 纵切默认使用离线 mock 实现
（``career_sim.providers.mock``），接入已批准供应商前不得传真实数据
（docs/delivery-and-study.md §2）。

扮演与评审必须使用不同模型标识/调用配置；本模块在协议层保留各自的
``model_id`` 与 ``temperature``，由发布包 providerProfile 决定。
"""

from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from career_sim.enums import TurnFailureCode


class ProviderErrorKind(str, enum.Enum):
    """适配器错误的归一化分类。"""

    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    INVALID_OUTPUT = "invalid_output"
    SUSPECTED_LEAK = "suspected_leak"
    QUOTA_EXCEEDED = "quota_exceeded"


# 只有这些原因可进入本人会话。供应商正文、请求标识和异常字符串始终留在边界之外。
TEXT_MODEL_ISSUES = frozenset({
    "deepseek_balance", "chatgpt_usage_limit", "chatgpt_usage_unavailable", "chatgpt_access", "api_access", "api_rate_limit",
    "unsupported", "connection_changed", "timeout", "service_unavailable", "invalid_output", "incomplete", "refused",
})


def text_model_issue(provider: str, kind: str | None, detail: str | None) -> str | None:
    """从本次使用的通道及规范化错误推导原因，不读取当前账号设置。"""
    if provider not in ("chatgpt-plan", "openai-compatible"):
        return None
    plan = provider == "chatgpt-plan"
    if detail == "deepseek_balance" and not plan:
        return "deepseek_balance"
    if plan and detail == "usage_unavailable":
        return "chatgpt_usage_unavailable"
    if detail == "rate_limited":
        return "chatgpt_usage_limit" if plan else "api_rate_limit"
    if detail == "auth_failed":
        return "chatgpt_access" if plan else "api_access"
    if detail in ("unsupported", "incomplete", "refused"):
        return detail
    return {
        "timeout": "timeout",
        "unavailable": "service_unavailable",
        "invalid_output": "invalid_output",
        "suspected_leak": "invalid_output",
    }.get(kind or "")


class ProviderError(Exception):
    """供应商调用失败；由 Worker 翻译为技术重试或终态失败。"""

    def __init__(
        self,
        message: str,
        *,
        kind: ProviderErrorKind = ProviderErrorKind.UNAVAILABLE,
        retryable: bool = True,
        failure_code: TurnFailureCode | None = None,
        detail: str | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.failure_code = failure_code
        self.detail = detail


class ProviderTimeout(ProviderError):
    def __init__(
        self,
        message: str = "供应商调用超时",
        *,
        detail: str | None = None,
        failure_code: TurnFailureCode = TurnFailureCode.PROVIDER_TIMEOUT,
    ) -> None:
        super().__init__(
            message,
            kind=ProviderErrorKind.TIMEOUT,
            retryable=True,
            failure_code=failure_code,
            detail=detail,
        )


class ProviderUnavailable(ProviderError):
    def __init__(
        self,
        message: str = "供应商暂不可用",
        *,
        detail: str | None = None,
        retryable: bool = True,
    ) -> None:
        super().__init__(
            message,
            kind=ProviderErrorKind.UNAVAILABLE,
            retryable=retryable,
            detail=detail,
        )


class ProviderInvalidOutput(ProviderError):
    def __init__(self, message: str = "供应商输出不符合输出契约", *, detail: str | None = None) -> None:
        super().__init__(
            message,
            kind=ProviderErrorKind.INVALID_OUTPUT,
            retryable=False,
            failure_code=TurnFailureCode.PROVIDER_INVALID_OUTPUT,
            detail=detail,
        )


class ProviderSuspectedLeak(ProviderError):
    def __init__(self, message: str = "供应商输出疑似越权披露", *, detail: str | None = None) -> None:
        super().__init__(
            message,
            kind=ProviderErrorKind.SUSPECTED_LEAK,
            retryable=False,
            failure_code=TurnFailureCode.PROVIDER_SUSPECTED_LEAK,
            detail=detail,
        )


class AsrUnrecognized(ProviderError):
    def __init__(self, message: str = "语音无法识别", *, detail: str | None = None) -> None:
        super().__init__(
            message,
            kind=ProviderErrorKind.INVALID_OUTPUT,
            retryable=False,
            failure_code=TurnFailureCode.ASR_UNRECOGNIZED,
            detail=detail,
        )


@dataclass(frozen=True)
class Usage:
    """用量；进入采样回执用于成本核算（docs/delivery-and-study.md §2）。"""

    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            "inputTokens": self.input_tokens,
            "outputTokens": self.output_tokens,
            "latencyMs": self.latency_ms,
        }


# ---------------------------------------------------------------------------
# 扮演（Actor）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ActorRequest:
    """一次扮演调用的冻结输入。

    docs/ai-and-scoring.md §3.1：只送发布角色、当前公开阶段、允许披露的参考事实、
    已确认且去标识的作答与固定上下文窗口。不送个人标识、其他学生数据、
    评分参考答案、评审身份或生产秘密。
    """

    request_key: str
    phase_code: str
    phase_name: str
    phase_objective: str
    role_name: str
    role_identity: str
    role_stance: str
    role_knowledge_boundary: str
    role_emotion_tone: str
    allowed_facts: tuple[str, ...] = ()
    prewritten_text: str | None = None
    confirmed_answers: tuple[str, ...] = ()
    probe_candidates: tuple[str, ...] = ()
    max_reply_chars: int = 300
    model_id: str = ""
    temperature: float = 0.4
    max_output_tokens: int = 400
    timeout_ms: int = 8000
    probe_text: str | None = None
    closing: bool = False
    presented_questions: tuple[str, ...] = ()
    controlled_mode: bool = False
    end_reason: str | None = None
    boundary_warning: bool = False
    boundary_pause: bool = False
    # 仅供本机回放关系状态。上线前未实际示警的旧作答不能触发自动封存。
    boundary_start: int = 0

    def context_payload(self) -> dict[str, Any]:
        """阶段上下文模板的取值（{role.name} {phase.code} … 的机读形式）。"""
        return {
            "role.name": self.role_name,
            "role.identity": self.role_identity,
            "role.stance": self.role_stance,
            "role.knowledgeBoundary": self.role_knowledge_boundary,
            "role.emotionTone": self.role_emotion_tone,
            "phase.code": self.phase_code,
            "phase.name": self.phase_name,
            "phase.objective": self.phase_objective,
            "allowedFacts": list(self.allowed_facts),
            "prewrittenText": self.prewritten_text,
            "confirmedAnswers": list(self.confirmed_answers),
            "probeCandidates": list(self.probe_candidates),
            "maxReplyChars": self.max_reply_chars,
        }


@dataclass(frozen=True)
class ActorReply:
    """受限响应：``reply + suggestedProbeKey``，不含控制命令或数据库路径。"""

    reply: str
    suggested_probe_key: str | None = None
    model_id: str = ""
    usage: Usage = field(default_factory=Usage)
    raw: dict[str, Any] | None = None


@runtime_checkable
class ActorProvider(Protocol):
    """扮演适配器协议。"""

    def generate(self, request: ActorRequest) -> ActorReply: ...


# ---------------------------------------------------------------------------
# 评审（Judge）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ConfirmedAnswer:
    """提交快照内的一条已确认学生作答（含服务端切出的句段）。"""

    utterance_id: str
    turn_ordinal: int
    text: str
    segments: tuple[tuple[str, str], ...] = ()
    question: str = ""
    # 仅供请求装配时匹配已回答的追问，随后从评审输入中移除。
    probe_key: str | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class JudgeConfig:
    provider: str
    model_id: str
    temperature: float
    max_output_tokens: int = 2048
    timeout_ms: int = 20000


@dataclass(frozen=True)
class JudgeRequest:
    """一次评审调用的隔离输入。

    docs/ai-and-scoring.md §3.2：只看公开题目/问题、固定量规、适用项、审定参考事实
    与提交快照中的学生作答；不读 actor 内部建议、草稿或自评。
    """

    request_key: str
    snapshot_id: str
    scenario_stable_key: str
    scenario_title: str
    scenario_goal: str
    public_constraints: tuple[str, ...] = ()
    issued_criteria: tuple[str, ...] = ()
    approved_reference_facts: tuple[str, ...] = ()
    confirmed_answers: tuple[ConfirmedAnswer, ...] = ()
    judge: JudgeConfig | None = None
    max_quote_code_points: int = 120
    rubric: dict[str, dict[str, Any]] = field(default_factory=dict)
    # 供服务端核对。缺键表示未知，空元组表示追问记录完整但未匹配。
    # 即使没有直接匹配，学生也可能主动提供有效证据。
    opportunity_turns: dict[str, tuple[int, ...]] = field(default_factory=dict, repr=False, compare=False)
    controlled_mode: bool = False


@dataclass
class JudgeEvidence:
    utterance_id: str
    segment_id: str
    quote: str


@dataclass
class JudgeCriterion:
    code: str
    status: str  # observed | not_observed | not_applicable
    level: int | None = None
    evidence: list[JudgeEvidence] = field(default_factory=list)
    finding: str | None = None
    action: str | None = None
    example: str | None = None
    not_observed_reason: str | None = None
    note: str | None = None


@dataclass
class JudgeRejection:
    code: str
    status: str
    level: int | str | None
    evidence: list[dict[str, Any]]
    reason: str
    detail: str


@dataclass
class JudgeOutput:
    """评审结构化输出；服务端负责结构校验、证据锚定与规则聚合。"""

    schema_version: str
    sample_id: str
    kind: str
    snapshot_id: str
    scenario_stable_key: str
    judge: JudgeConfig
    issued_criteria: tuple[str, ...]
    criteria: list[JudgeCriterion]
    rejected: list[JudgeRejection]
    usage: Usage
    request_key: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "sampleId": self.sample_id,
            "kind": self.kind,
            "snapshotId": self.snapshot_id,
            "scenarioStableKey": self.scenario_stable_key,
            "judge": {
                "provider": self.judge.provider,
                "modelId": self.judge.model_id,
                "temperature": self.judge.temperature,
            },
            "issuedCriteria": list(self.issued_criteria),
            "criteria": [
                {
                    "code": item.code,
                    "status": item.status,
                    "level": item.level,
                    "evidence": [
                        {
                            "utteranceId": e.utterance_id,
                            "segmentId": e.segment_id,
                            "quote": e.quote,
                        }
                        for e in item.evidence
                    ]
                    or None,
                    "finding": item.finding,
                    "action": item.action,
                    "example": item.example,
                    "notObservedReason": item.not_observed_reason,
                    "note": item.note,
                }
                for item in self.criteria
            ],
            "rejected": [
                {
                    "code": item.code,
                    "status": item.status,
                    "level": item.level,
                    "evidence": item.evidence,
                    "rejection": {"reason": item.reason, "detail": item.detail},
                }
                for item in self.rejected
            ],
            "usage": self.usage.as_dict(),
            "requestKey": self.request_key,
        }


@runtime_checkable
class JudgeProvider(Protocol):
    """评审适配器协议。"""

    def review(self, request: JudgeRequest) -> JudgeOutput: ...


# ---------------------------------------------------------------------------
# 语音识别（ASR）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AsrRequest:
    request_key: str
    storage_key: str
    mime: str
    duration_ms: int
    language: str = "zh-CN"
    model_id: str = ""
    timeout_ms: int = 15000


@dataclass(frozen=True)
class AsrResult:
    """转写草稿；由学生修改/确认后才进入同一对话链路。"""

    text: str
    confidence: float = 0.0
    model_id: str = ""
    usage: Usage = field(default_factory=Usage)
    quality: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class AsrProvider(Protocol):
    def transcribe(self, request: AsrRequest) -> AsrResult: ...


# ---------------------------------------------------------------------------
# 语音合成（TTS）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TtsRequest:
    request_key: str
    text: str
    language: str = "zh-CN"
    voice: str | None = None
    rate: float = 1.0
    timeout_ms: int = 10000
    max_chars: int = 2000


@dataclass(frozen=True)
class TtsResult:
    audio_bytes: bytes
    content_type: str = "audio/wav"
    provider_id: str = "local-windows"
    voice_name: str = ""
    sample_rate: int = 22050
    duration_ms: int = 0
    usage: Usage = field(default_factory=Usage)


@runtime_checkable
class TtsProvider(Protocol):
    provider_id: str
    egress: bool

    def synthesize(self, request: TtsRequest) -> TtsResult: ...


__all__ = [
    "ActorProvider",
    "ActorReply",
    "ActorRequest",
    "AsrProvider",
    "AsrRequest",
    "AsrResult",
    "AsrUnrecognized",
    "ConfirmedAnswer",
    "JudgeConfig",
    "JudgeCriterion",
    "JudgeEvidence",
    "JudgeOutput",
    "JudgeProvider",
    "JudgeRejection",
    "JudgeRequest",
    "ProviderError",
    "ProviderErrorKind",
    "ProviderInvalidOutput",
    "ProviderSuspectedLeak",
    "ProviderTimeout",
    "ProviderUnavailable",
    "TtsProvider",
    "TtsRequest",
    "TtsResult",
    "Usage",
]
