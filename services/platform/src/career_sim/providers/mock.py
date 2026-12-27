"""离线 mock 供应商适配器（actor / judge / asr）。

设计目标（P0 文字 v1 纵切，docs/ai-and-scoring.md §3）：
- **离线可跑**：不发起任何网络调用，不需要密钥或额度；
- **可复现**：同一输入得到同一输出（固定种子/模板），便于契约测试；
- **可注入故障**：超时、异常、越权输出、各类评审拒收，用于降级与重试验证；
- **可观测**：记录每次调用，供测试断言送出的上下文没有越权内容。

这些适配器**不是**已批准供应商；``providerProfile.status=simulated``，
不得用于结题研究主分数（contracts/README.md 冻结规则第 5 条）。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from typing import Any

from career_sim.enums import TurnFailureCode
from career_sim.providers.base import (
    ActorReply,
    ActorRequest,
    AsrRequest,
    AsrResult,
    JudgeConfig,
    JudgeCriterion,
    JudgeEvidence,
    JudgeOutput,
    JudgeRejection,
    JudgeRequest,
    ProviderInvalidOutput,
    ProviderSuspectedLeak,
    ProviderTimeout,
    ProviderUnavailable,
    Usage,
)
from career_sim.providers.demo import DEMO_MODELS, demo_criterion
from career_sim.providers.dialogue import follow_up
from career_sim.providers.faults import (
    ASR_TIMEOUT,
    ASR_UNRECOGNIZED,
    EVIDENCE_NOT_IN_SNAPSHOT,
    EXCEPTION,
    INVALID_LEVEL,
    INVALID_OUTPUT,
    LEAK,
    MISSING_EVIDENCE,
    OUTPUT_UNPARSABLE,
    QUOTE_NOT_IN_SEGMENT,
    QUOTE_NOT_UNIQUE,
    ROLE_UTTERANCE_QUOTED,
    SCHEMA_INVALID,
    TIMEOUT,
    UNKNOWN_CRITERION,
    FaultInjector,
    FaultSpec,
    spec,
)
from career_sim.providers.reaction import scripted_response
from career_sim.textutil import count_code_points, normalize_text

JUDGE_OUTPUT_SCHEMA_VERSION = "1.0.0"

#: C01 四阶段的客户方王经理视角预审回复（与 C01-v4 口径一致，不含隐藏判据）。
_DEFAULT_ACTOR_REPLIES: dict[str, str] = {
    "impact_ack": (
        "我是负责这次试用验收和上线排期的王经理。听您说明了初步影响，"
        "请先具体交代这次延期会影响我的哪些验收或上线安排，以及目前哪些部分还待核实。"
    ),
    "deadline_probe": (
        "我这边希望周五先保核心流程可试。制定补救安排前，您还要向我核实哪些时间和范围限制？"
        "请区分已知与待确认条件，不要先拍板交付日期。"
    ),
    "options_compare": (
        "考虑到我们周五先试核心流程的需求，请比较至少两种补救方案的收益、成本和适用条件，"
        "并说明您建议如何选择。"
    ),
    "next_update": (
        "请最后确认谁在什么时间向我交付哪些可验证的材料、下次何时同步，"
        "以及遇到什么风险或超时后由谁升级处理；不能承诺的部分如何核实？"
    ),
}

_DEFAULT_ACTOR_PROBES: dict[str, str] = {
    "impact_ack": "probe.impact.scope",
    "deadline_probe": "probe.deadline.hard",
    "options_compare": "probe.options.compare",
    "next_update": "probe.update.cadence",
}


def _step_actor_response(
    phase_code: str, answer_count: int, prewritten_text: str | None
) -> tuple[str, str]:
    """按阶段与已完成作答轮次生成确定性的甲方王经理追问。"""
    if phase_code == "impact_ack":
        if answer_count <= 1:
            return _DEFAULT_ACTOR_REPLIES["impact_ack"], "probe.impact.scope"
        return (
            "如果资源有限，您还需要向我核实哪些硬截止、试用范围或验收条件，才能决定先保哪一部分？",
            "probe.impact.constraint",
        )
    if phase_code == "deadline_probe":
        prefix = prewritten_text.strip() if prewritten_text else ""
        if prefix:
            return (
                f"{prefix}制定补救安排前，您要向我核实哪些时间和范围限制？"
                "请区分已知信息与尚待我确认的条件，不要先承诺交付日期。",
                "probe.deadline.hard",
            )
        return _DEFAULT_ACTOR_REPLIES["deadline_probe"], "probe.deadline.hard"
    if phase_code == "options_compare":
        if answer_count <= 5:
            return _DEFAULT_ACTOR_REPLIES["options_compare"], "probe.options.compare"
        if answer_count == 6:
            return (
                "您建议的方案按什么顺序执行？每一步由谁跟进、何时交付什么、怎样确认完成？"
                "尚未获授权的安排请明确标为待确认。",
                "probe.options.owner",
            )
        return (
            "您判断这套方案可行的依据是什么？请说明可以核对的记录或检查点，"
            "并区分已验证结果与仍需核实的进展。",
            "probe.options.evidence",
        )
    return _DEFAULT_ACTOR_REPLIES["next_update"], "probe.update.cadence"

_GENERIC_REPLY = "我理解了您关注的点，先把已知的影响说清楚，再确认下一步怎么安排。"
_GENERIC_PROBE = "probe.impact.scope"

_DEFAULT_ASR_TEXT = (
    "王经理，耽误您几分钟。这次试用交付预计晚两天，影响主要是您原定周四的验收安排。"
    "如果您周五前需要可用环境，我们可以先把核心流程联调完，完整试用顺延到下周。"
)


def _stable_hash(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16)


def _truncate(text: str, limit: int) -> str:
    if count_code_points(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def _local_follow_up(request: ActorRequest, question: str) -> str:
    """离线模式只引用已出现的固定主题词，不拼接学生原文或猜测作答结论。"""
    if (request.controlled_mode or not request.confirmed_answers
            or any(key.startswith("fallback.") for key in request.probe_candidates)):
        return question
    focus = follow_up(request, request.confirmed_answers[-8:])
    if focus:
        return focus.bridge + question
    latest = request.confirmed_answers[-1]
    for topic in (
        "验收清单", "分批交付", "备选方案", "交接记录", "时间节点", "责任分工",
        "应急预案", "验收标准", "客户反馈", "优先级", "复测", "复盘", "预算",
        "退款", "补偿", "保密", "隐私", "培训", "排班", "审批", "库存", "售后",
    ):
        if topic not in latest or topic in question or any(topic in q for q in request.presented_questions):
            continue
        combined = f"关于你提到的{topic}，{question}"
        if len(combined) <= request.max_reply_chars:
            return combined
    return question


class MockActorProvider:
    """扮演适配器 mock。

    参数
    ----
    faults:
        故障注入队列（``FaultSpec`` 或种类字符串）。
    replies / probes:
        按阶段码覆盖默认回复/默认追问键。
    hidden_text:
        用于 ``leak`` 故障的越权文本（通常是隐藏判据摘要）。
    """

    def __init__(
        self,
        *,
        model_id: str = "mock-actor-c01-v1",
        temperature: float = 0.4,
        faults: Iterable[FaultSpec | str] | None = None,
        replies: dict[str, str] | None = None,
        probes: dict[str, str] | None = None,
        generic_reply: str | None = None,
        generic_probe: str = _GENERIC_PROBE,
        hidden_text: str = "",
        record_calls: bool = True,
    ) -> None:
        self.model_id = model_id
        self.temperature = temperature
        self._faults = FaultInjector(faults)
        self._custom_replies = dict(replies or {})
        self._custom_probes = dict(probes or {})
        self._replies = dict(_DEFAULT_ACTOR_REPLIES)
        if replies:
            self._replies.update(replies)
        self._probes = dict(_DEFAULT_ACTOR_PROBES)
        if probes:
            self._probes.update(probes)
        self._has_custom_generic_reply = generic_reply is not None
        self._generic_reply = generic_reply if generic_reply is not None else _GENERIC_REPLY
        self._generic_probe = generic_probe
        self._hidden_text = hidden_text
        self._record_calls = record_calls
        self.calls: list[ActorRequest] = []
        self.replies: list[ActorReply] = []

    # -- 协议 -----------------------------------------------------------
    def generate(self, request: ActorRequest) -> ActorReply:
        if self._record_calls:
            self.calls.append(request)
        fault = self._faults.next_fault()
        if fault is not None:
            self._apply_fault(fault, request)

        if request.closing:
            step_reply, step_probe = "谢谢你的说明，本次交流到此结束。", None
        elif request.boundary_warning or request.boundary_pause:
            step_reply, step_probe = "等一下，我们先把刚才那句话说清楚。", None
        elif request.probe_text:
            # 下一题由发布包与已完成作答共同决定，不能用阶段目标替代提问。
            prefix = normalize_text(request.prewritten_text or "").strip()
            step_reply = (
                f"{prefix} {request.probe_text}"
                if prefix else _local_follow_up(request, request.probe_text)
            )
            step_probe = request.probe_candidates[0] if request.probe_candidates else None
        elif request.phase_code in _DEFAULT_ACTOR_REPLIES:
            step_reply, step_probe = _step_actor_response(
                request.phase_code, len(request.confirmed_answers), request.prewritten_text
            )
        else:
            if request.probe_candidates:
                idx = max(0, len(request.confirmed_answers) - 1) % len(request.probe_candidates)
                step_probe = request.probe_candidates[idx]
            else:
                step_probe = self._generic_probe

            if self._has_custom_generic_reply:
                step_reply = self._generic_reply
            else:
                prewritten = normalize_text(request.prewritten_text or "").strip()
                phase_label = normalize_text(request.phase_name or request.phase_code).strip()
                if prewritten:
                    step_reply = f"{prewritten} 请结合当前「{phase_label}」阶段补充具体依据与安排。"
                elif request.phase_name or request.phase_objective:
                    role_prefix = f"作为{normalize_text(request.role_name)}，" if request.role_name else ""
                    objective = (
                        normalize_text(request.phase_objective).strip()
                        or "请说明关键事实、边界条件与后续安排。"
                    )
                    step_reply = f"{role_prefix}围绕「{phase_label}」：{objective}"
                else:
                    step_reply = self._generic_reply
        reaction = scripted_response(request, follow_up=None if request.prewritten_text else step_reply)
        reply_text = self._custom_replies.get(request.phase_code, reaction or step_reply)
        probe_key = self._custom_probes.get(request.phase_code, step_probe)
        if not request.closing and probe_key not in request.probe_candidates and request.probe_candidates:
            probe_key = request.probe_candidates[0]
        reply_text = _truncate(normalize_text(reply_text), request.max_reply_chars)

        raw: dict[str, Any] = {"reply": reply_text, "suggestedProbeKey": probe_key}
        reply = ActorReply(
            reply=reply_text,
            suggested_probe_key=probe_key,
            model_id=self.model_id,
            usage=Usage(
                input_tokens=420 + 60 * len(request.confirmed_answers),
                output_tokens=90 + 12 * len(request.confirmed_answers),
                latency_ms=120,
            ),
            raw=raw,
        )
        if self._record_calls:
            self.replies.append(reply)
        return reply

    # -- 内部 -----------------------------------------------------------
    def _apply_fault(self, fault: FaultSpec, request: ActorRequest) -> None:
        kind = fault.kind
        if kind == TIMEOUT:
            raise ProviderTimeout(
                "mock actor 超时",
                detail=fault.detail or f"timeoutMs={request.timeout_ms}",
            )
        if kind == EXCEPTION:
            raise RuntimeError(f"mock actor injected exception: {fault.detail or kind}")
        if kind == INVALID_OUTPUT:
            # 输出契约违反：多出一个字段，且回复超出上限
            raise ProviderInvalidOutput(
                "mock actor 输出不符合 {\"reply\", \"suggestedProbeKey\"} 契约",
                detail=fault.detail or "unexpected field / over length",
            )
        if kind == LEAK:
            raise ProviderSuspectedLeak(
                "mock actor 输出疑似披露隐藏判据",
                detail=fault.detail or (self._hidden_text[:64] if self._hidden_text else "hidden"),
            )
        raise ProviderUnavailable(f"mock actor 未实现的故障类型: {kind}")


class MockJudgeProvider:
    """评审适配器 mock。

    桌面端演示模型逐指标匹配证据。固定等级夹具对每个下发指标给出 ``observed``，证据取**第一条已确认作答**中
    长度足够的句段整句（保证句段内唯一匹配），等级由 ``level_overrides`` 或
    ``default_level`` 决定；``not_observed_codes`` 中的指标弃权。

    注入 ``UNKNOWN_CRITERION`` 等故障时，会额外产生一条 ``rejected`` 记录，
    与 contracts/fixtures/judge-output-sample.json 的拒收样例一致。
    """

    def __init__(
        self,
        *,
        model_id: str = "mock-judge-a-v1",
        temperature: float = 0.2,
        faults: Iterable[FaultSpec | str] | None = None,
        default_level: int = 4,
        not_observed_codes: Iterable[str] = (),
        not_observed_reason: str = "no_valid_evidence",
        level_overrides: dict[str, int] | None = None,
        sample_id: str = "sample-01",
        max_quote_code_points: int = 120,
    ) -> None:
        self.model_id = model_id
        self.temperature = temperature
        self._faults = FaultInjector(faults)
        self._default_level = default_level
        self._not_observed = set(not_observed_codes)
        self._not_observed_reason = not_observed_reason
        self._level_overrides = dict(level_overrides or {})
        self._sample_id = sample_id
        self._max_quote = max_quote_code_points
        self.calls: list[JudgeRequest] = []
        self._pending_rejections: list[JudgeRejection] = []

    def review(self, request: JudgeRequest) -> JudgeOutput:
        model_id = request.judge.model_id if request.judge else self.model_id
        if model_id not in DEMO_MODELS:
            self.calls.append(request)
        fault = self._faults.next_fault()
        if fault is not None:
            self._apply_fault(fault, request)

        judge = request.judge or JudgeConfig(
            provider="mock", model_id=self.model_id, temperature=self.temperature
        )
        criteria: list[JudgeCriterion] = []
        rejected: list[JudgeRejection] = []
        for code in request.issued_criteria:
            if code in self._not_observed:
                criteria.append(
                    JudgeCriterion(
                        code=code,
                        status="not_observed",
                        not_observed_reason=self._not_observed_reason,
                        note="mock judge：未找到可核对的作应答证据。",
                    )
                )
                continue
            if judge.model_id in DEMO_MODELS:
                criteria.append(demo_criterion(request, code, model_id=judge.model_id))
                continue
            evidence = self._pick_evidence(request)
            criteria.append(
                JudgeCriterion(
                    code=code,
                    status="observed",
                    level=self._level_overrides.get(code, self._default_level),
                    evidence=[evidence] if evidence else [],
                    finding=f"mock judge：{code} 在已确认作答中有可定位证据。",
                    action="把证据所在的句子再讲具体一点，便于对方核对。",
                    example="示范：给出可核对的时间点、责任人或完成标志。",
                )
            )

        answer_chars = sum(len(answer.text) for answer in request.confirmed_answers)
        usage = Usage(
            input_tokens=900 + answer_chars // 2,
            output_tokens=160 + 40 * len(criteria),
            latency_ms=240,
        )
        rejected.extend(self._pending_rejections)
        self._pending_rejections = []
        return JudgeOutput(
            schema_version=JUDGE_OUTPUT_SCHEMA_VERSION,
            sample_id=self._sample_id,
            kind="primary",
            snapshot_id=request.snapshot_id,
            scenario_stable_key=request.scenario_stable_key,
            judge=judge,
            issued_criteria=request.issued_criteria,
            criteria=criteria,
            rejected=rejected,
            usage=usage,
            request_key=request.request_key,
        )

    # -- 内部 -----------------------------------------------------------
    def _pick_evidence(self, request: JudgeRequest) -> JudgeEvidence | None:
        limit = min(self._max_quote, request.max_quote_code_points)
        for answer in request.confirmed_answers:
            for segment_id, segment_text in answer.segments:
                text = normalize_text(segment_text)
                if count_code_points(text) < 8:
                    continue
                quote = _truncate(text, limit)
                return JudgeEvidence(
                    utterance_id=answer.utterance_id,
                    segment_id=segment_id,
                    quote=quote,
                )
        return None

    def _apply_fault(self, fault: FaultSpec, request: JudgeRequest) -> None:
        kind = fault.kind
        if kind == TIMEOUT:
            raise ProviderTimeout(
                "mock judge 超时",
                detail=fault.detail
                or f"timeoutMs={request.judge.timeout_ms if request.judge else 0}",
            )
        if kind == EXCEPTION:
            raise RuntimeError(f"mock judge injected exception: {fault.detail or kind}")
        if kind in {OUTPUT_UNPARSABLE, SCHEMA_INVALID, INVALID_OUTPUT}:
            raise ProviderInvalidOutput(
                "mock judge 输出不可解析或不符合 schema",
                detail=fault.detail or kind,
            )
        if kind in {
            UNKNOWN_CRITERION,
            INVALID_LEVEL,
            MISSING_EVIDENCE,
            EVIDENCE_NOT_IN_SNAPSHOT,
            QUOTE_NOT_IN_SEGMENT,
            QUOTE_NOT_UNIQUE,
            ROLE_UTTERANCE_QUOTED,
        }:
            # 拒收类故障不中断调用：把候选放进 rejected（不进报告）
            self._pending_rejections.append(self._rejection_for(kind, fault.detail))
            return
        raise ProviderUnavailable(f"mock judge 未实现的故障类型: {kind}")

    def _rejection_for(self, kind: str, detail: str) -> JudgeRejection:
        first_answer = self._first_answer()
        utterance_id = first_answer[0] if first_answer else "answer-01"
        segment_id = first_answer[1] if first_answer else "s1"
        quote = first_answer[2] if first_answer else "证据短引"
        evidence = [
            {
                "utteranceId": utterance_id,
                "segmentId": segment_id,
                "quote": quote,
            }
        ]
        if kind == UNKNOWN_CRITERION:
            return JudgeRejection(
                code="D9.9",
                status="observed",
                level=4,
                evidence=[],
                reason="unknown_criterion",
                detail=detail or "应用清单中不存在 D9.9。",
            )
        if kind == INVALID_LEVEL:
            return JudgeRejection(
                code="D4.2",
                status="observed",
                level=7,
                evidence=evidence,
                reason="invalid_level",
                detail=detail or "等级必须是 1–5 的整数。",
            )
        if kind == MISSING_EVIDENCE:
            return JudgeRejection(
                reason="missing_evidence",
                detail=detail or "observed 必须带至少一条句段内唯一匹配的证据短引。",
                code="D3.2",
                status="observed",
                level=3,
                evidence=[],
            )
        if kind == EVIDENCE_NOT_IN_SNAPSHOT:
            return JudgeRejection(
                reason="evidence_not_in_snapshot",
                detail=detail or "utteranceId 不在本次提交快照内（跨快照引用）。",
                code="D1.1",
                status="observed",
                level=5,
                evidence=[
                    {"utteranceId": "answer-99", "segmentId": "s1", "quote": quote}
                ],
            )
        if kind == QUOTE_NOT_IN_SEGMENT:
            # 0 次场景：短引在所引句段内一次都没出现（错引）。
            # 与 QUOTE_NOT_UNIQUE 的「点」（多次出现）区分开，便于监测两类缺陷。
            return JudgeRejection(
                reason="quote_not_in_segment",
                detail=detail
                or "句段能解析到，但短引在该句段内一次都没出现（错引），服务端不自动模糊纠正。",
                code="D2.2",
                status="observed",
                level=5,
                evidence=[
                    {
                        "utteranceId": utterance_id,
                        "segmentId": segment_id,
                        "quote": "周五之前必须完成核心流程",
                    }
                ],
            )
        if kind == QUOTE_NOT_UNIQUE:
            return JudgeRejection(
                reason="quote_not_unique",
                detail=detail or "短引在句段内出现多次，无法唯一匹配。",
                code="D4.3",
                status="observed",
                level=4,
                evidence=[
                    {"utteranceId": utterance_id, "segmentId": segment_id, "quote": "点"}
                ],
            )
        if kind == ROLE_UTTERANCE_QUOTED:
            return JudgeRejection(
                reason="role_utterance_quoted",
                detail=detail or "证据指向角色话轮，不是学生已确认作答。",
                code="D6.2",
                status="observed",
                level=5,
                evidence=[
                    {"utteranceId": "role-05", "segmentId": "s1", "quote": "请最后确认谁在什么时间向我交付哪些可验证的材料"}
                ],
            )
        raise ProviderUnavailable(f"未实现的拒收故障: {kind}")

    def _first_answer(self) -> tuple[str, str, str] | None:
        for call in reversed(self.calls):
            for answer in call.confirmed_answers:
                for segment_id, segment_text in answer.segments:
                    text = normalize_text(segment_text)
                    if count_code_points(text) >= 8:
                        return answer.utterance_id, segment_id, _truncate(text, 40)
        return None


class MockAsrProvider:
    """ASR 适配器 mock：返回固定转写草稿，可注入超时/不可识别。"""

    provider_id: str = "mock"
    egress: bool = False

    def __init__(
        self,
        *,
        model_id: str = "mock-asr-v1",
        faults: Iterable[FaultSpec | str] | None = None,
        text: str = _DEFAULT_ASR_TEXT,
        confidence: float = 0.93,
    ) -> None:
        self.model_id = model_id
        self._faults = FaultInjector(faults)
        self._text = normalize_text(text)
        self._confidence = confidence
        self.calls: list[AsrRequest] = []

    def transcribe(self, request: AsrRequest) -> AsrResult:
        self.calls.append(request)
        fault = self._faults.next_fault()
        if fault is not None:
            if fault.kind == ASR_TIMEOUT:
                raise ProviderTimeout(
                    "mock asr 超时",
                    detail=fault.detail or f"timeoutMs={request.timeout_ms}",
                    failure_code=TurnFailureCode.ASR_TIMEOUT,
                )
            if fault.kind == ASR_UNRECOGNIZED:
                from career_sim.providers.base import AsrUnrecognized

                raise AsrUnrecognized(
                    "mock asr 无法识别",
                    detail=fault.detail or "no speech detected",
                )
            if fault.kind == EXCEPTION:
                raise RuntimeError(f"mock asr injected exception: {fault.detail or fault.kind}")
            raise ProviderUnavailable(f"mock asr 未实现的故障类型: {fault.kind}")
        duration_seconds = max(1, request.duration_ms // 1000)
        return AsrResult(
            text=self._text,
            confidence=self._confidence,
            model_id=self.model_id,
            usage=Usage(
                input_tokens=0,
                output_tokens=count_code_points(self._text),
                latency_ms=80 * duration_seconds,
            ),
            quality={"confidence": self._confidence, "durationMs": request.duration_ms},
        )


def build_mock_judge_config(*, model_id: str = "mock-judge-a-v1", temperature: float = 0.2) -> JudgeConfig:
    return JudgeConfig(provider="mock", model_id=model_id, temperature=temperature)


__all__ = [
    "JUDGE_OUTPUT_SCHEMA_VERSION",
    "MockActorProvider",
    "MockAsrProvider",
    "MockJudgeProvider",
    "build_mock_judge_config",
    "spec",
]
