"""普通训练的单项新稿复评。复用量规与引文校验，不生成评分样本或训练记录。"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID, uuid4

from sqlalchemy.orm import Session

from career_sim.content.pack import ReleasePack
from career_sim.domain.cloud_claims import CONFLICT_NOTES
from career_sim.domain.evidence import verify_judge_criteria
from career_sim.domain.models import Report, TrainingSession
from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.jobs.lease import LeaseLostError
from career_sim.providers.base import ConfirmedAnswer, JudgeOutput, JudgeRequest, ProviderError
from career_sim.providers.openai_compatible import DEEPSEEK_JSON, deepseek_chat
from career_sim.providers.profiles import provider_profile_digest
from career_sim.providers.resolver import ProviderResolver
from career_sim.textutil import find_unique_quote, normalize_text, segment_text
from career_sim.usecases import evaluation
from career_sim.usecases.async_guard import require_dispatch_consent
from career_sim.usecases.release_content import (
    answer_index,
    build_judge_request,
    confirmed_answers,
    release_pack_from_db,
)


@dataclass(frozen=True)
class Plan:
    plan_id: str
    pack: ReleasePack
    report: Report
    config: dict[str, Any]

    def service_marker(self) -> dict[str, bool]:
        # 预览与反馈共用同一次确认的评审配置。serviceOrigin 去掉了路径，不能据此识别直连。
        if (
            self.config["provider"] == "openai-compatible" and self.config.get("textFormat") == DEEPSEEK_JSON
            and deepseek_chat(self.config["baseUrl"], self.config["modelId"])
        ):
            return {"deepseek": True}
        return {}

    def public(self) -> dict[str, str | bool]:
        result = {"planId": self.plan_id, "provider": self.config["provider"], "modelId": self.config["modelId"]}
        if self.config["provider"] == "openai-compatible":
            # 仅公开已通过连接校验的服务来源。具体租户或项目路径仍参与计划比对。
            parts = urlsplit(self.config["baseUrl"])
            result["serviceOrigin"] = f"{parts.scheme}://{parts.netloc}"
        return {**result, **self.service_marker()}


def prepare(
    session: Session, training: TrainingSession, login_id: UUID, resolver: ProviderResolver,
    *, expected: str | None = None,
) -> Plan:
    if training.controlled_mode:
        raise ApiError(E.FORBIDDEN, "受控练习不提供改写复评。")
    report = evaluation.report_for_session(session, training)
    if training.state != "REPORT_READY" or report is None or report.status != "published":
        raise ApiError(E.REPORT_NOT_READY, "请在报告发布后使用改写复评。")
    try:
        consent = require_dispatch_consent(session, training, "rewrite")
    except LeaseLostError:
        raise ApiError(E.CONSENT_REQUIRED, "请先确认训练告知和文本外发授权。") from None
    pack = release_pack_from_db(session, training.release_id)
    try:
        config = resolver.rewrite_config(session, principal_id=training.principal_id, pack=pack)
    except ProviderError:
        raise ApiError(
            E.PROVIDER_UNAVAILABLE, "请在账号设置中确认可用的评审模型。", retryable=False,
        ) from None
    assert consent is not None
    digest = provider_profile_digest({
        "principal": str(training.principal_id), "login": str(login_id), "session": str(training.id),
        "report": str(report.id), "judge": config,
        "consents": [str(event_id) for _, event_id, _ in consent.events],
    }).removeprefix("sha256:")
    if expected is not None and expected != digest:
        raise ApiError(E.STALE_REVISION, "登录、授权或评审模型已变化，请重新确认。")
    return Plan(digest, pack, report, config)


def _matches(answer: ConfirmedAnswer, ref: dict) -> bool:
    if ref.get("utteranceId") != answer.utterance_id or not ref.get("quote"):
        return False
    segments = [text for key, text in answer.segments if key == ref.get("segmentId")]
    return (
        len(segments) == 1 and segments[0] in answer.text
        and find_unique_quote(segments[0], ref["quote"]) == (ref.get("startCp"), ref.get("endCp"))
    )


def make_request(
    session: Session, plan: Plan, utterance_id: str, code: str, draft: str,
) -> JudgeRequest:
    # 与逐轮复盘保持相同顺序。同等级按报告顺序取第一项，客户端不能改派另一指标。
    payload = evaluation.report_payload(session, plan.report)
    answers = [item for item in confirmed_answers(session, plan.report.session_id)
               if item.utterance_id == utterance_id]
    if len(answers) != 1:
        raise ApiError(E.VALIDATION_FAILED, "找不到本轮已确认的作答。")
    source = answers[0]
    target = min((
        c for c in payload["criteria"]
        if c["status"] == "observed" and c.get("level") in (1, 2, 3)
        and (c.get("action") or "").strip()
        and any(_matches(source, ref) for ref in c.get("evidence", []))
    ), key=lambda c: c["level"], default=None)
    if not target or target["code"] != code or code not in plan.pack.bound_criteria:
        raise ApiError(E.VALIDATION_FAILED, "请从本轮有原文依据的改写目标发起复评。")
    text = normalize_text(draft).strip()
    if not text or text == normalize_text(source.text).strip() or len(text) > 1500:
        raise ApiError(E.VALIDATION_FAILED, "请先修改本轮作答，新稿最多 1500 字。")
    answer = ConfirmedAnswer(
        utterance_id="rewrite-01", turn_ordinal=source.turn_ordinal, question=source.question,
        probe_key=source.probe_key,
        text=text, segments=tuple((s.segment_id, s.text) for s in segment_text(text)),
    )
    request = build_judge_request(
        plan.pack, snapshot_id=str(uuid4()), request_key=uuid4().hex,
        answers=[answer], judge_config=plan.config,
    )
    return replace(
        request, issued_criteria=(code,), rubric={code: request.rubric[code]},
        opportunity_turns={k: v for k, v in request.opportunity_turns.items() if k == code},
        public_constraints=(), scenario_goal="", scenario_title="", scenario_stable_key="rewrite",
    )


# 不把模型未核实的解释、示例或原报告建议拼入新稿。这里只给当前公开行为的一步练习。
_LOCAL_EDITS = {
    "D1.1": "把要传达的结论移到开头，让对方先听到对这次提问的直接回答。",
    "D1.2": "在原因和结果之间补一句，说明哪一步直接造成了这个结果。",
    "D1.3": "用一条可以查证的事实替换笼统判断，说明它支持什么结论。",
    "D2.1": "用一句问话复述对方要达成的目标，请对方确认。",
    "D2.2": "在承诺之前先问一句，哪些期限或条件不能变？",
    "D2.3": "把对方的要求改成一个验收问题，问清怎样才算做到了。",
    "D3.1": "对照提问核实一句事实陈述，把推测的部分标为待确认。",
    "D3.2": "在判断后补上对方能查到的记录或核对方法。",
    "D3.3": "把尚不能确认的部分单列一句，说明还要核实什么。",
    "D4.1": "针对卡住的那一步，点明自己现在能先解决的部分。",
    "D4.2": "用同一项限制比较两个方案，说清各自要付出的代价。",
    "D4.3": "给下一步补一个完成标志，让对方知道何时能继续。",
    "D5.1": "针对对方最担心的影响，补一句你会怎样调整安排。",
    "D5.2": "回应这次追问，点明原安排中需要调整的具体一步。",
    "D5.3": "结尾用一句话区分双方已同意和仍需确认的事项。",
    "D6.1": "在风险前补一个能观察到的触发条件。",
    "D6.2": "把下一步写成谁在什么时间前做什么，未定的时间标为待确认。",
    "D6.3": "在结尾约定下次同步时要一起核对的具体结果。",
}

# 新稿请求没有原答和历次成绩，不能据此做前后比较。只拦截明确的断言及整句套话。
_COMPARISON = re.compile(
    r"原稿|原答|原回答|上一稿|上一?次作答"
    r"|(?:比|较|相对)(?:你|您)?(?:上一?次|之前|以前|原来|[上前]一版)"
    r"(?:的?(?:作答|回答|表达|说得|写得))?(?:更|更加)?(?:好|清楚|清晰|明确|具体|详细|完整|简洁)"
    r"|(?:进步|退步)(?:了|很?明显|很大)|(?:明显|显著|很大|有了?所)(?:进步|提升|退步)"
    r"|(?:达到|评为|属于|评定为|符合|可得|得了|得分|评分)[了第为：:]*[1-5一二三四五][级分](?!钟)"
    r"|(?:你|您|本次作答|新稿)(?:已(?:经)?)?从第?[1-5一二三四五]级(?:提升|提高|上升|下降)到第?[1-5一二三四五]级"
)
_GENERIC = re.compile(
    r"(?:回答|表达|做得|说得|写得)?(?:很|非常)?(?:好|棒|不错|清楚|优秀)|继续保持|再接再厉"
    r"|(?:请|建议)?(?:再|更|再更)?(?:具体|详细|明确|清晰)(?:一些|一点|点|【确认时间】)?"
)
_QUOTED = re.compile(r'''“[^”\n]+”|‘[^’\n]+’|「[^」\n]+」|『[^』\n]+』|"[^"\n]+"|(?<![a-zA-Z])'[^'\n]+'(?![a-zA-Z])''')


def _unsupported(text: str, quote: str) -> bool:
    # 只有呈现给用户的短引可用于逐字核对，不能用同轮其他文字替代。
    if any(match[0][1:-1].strip() not in quote for match in _QUOTED.finditer(text)):
        return True
    if text == "这条点评中的引文与作答不符，已省略。请以原话为准。":
        return True
    compact = re.sub(r"[\s*]+", "", _QUOTED.sub("", text)).rstrip("。！!.")
    return bool(_COMPARISON.search(compact) or _GENERIC.fullmatch(compact))


def feedback(request: JudgeRequest, output: JudgeOutput) -> dict[str, str]:
    invalid = ApiError(
        E.PROVIDER_UNAVAILABLE, "无法核实模型返回的单项反馈。本次可能已使用额度，未自动重试。",
        retryable=False,
    )
    if (
        output.request_key != request.request_key or output.snapshot_id != request.snapshot_id
        or output.issued_criteria != request.issued_criteria or output.judge != request.judge
        or output.scenario_stable_key != request.scenario_stable_key
        or output.rejected or len(output.criteria) != 1 or request.judge is None
    ):
        raise invalid
    verified = verify_judge_criteria(
        output.as_dict()["criteria"], answers=answer_index(list(request.confirmed_answers)),
        issued_criteria=request.issued_criteria, max_quote_code_points=request.max_quote_code_points,
    )
    if verified.rejected or len(verified.accepted) != 1:
        raise invalid
    item = verified.accepted[0]
    result = {
        "modelId": request.judge.model_id, "provider": request.judge.provider,
        "criterionCode": item.code, "status": item.status,
    }
    edit = "本地自练建议 · " + _LOCAL_EDITS.get(item.code, "对照本轮提问，在回答中补一项可核对的做法。")
    if item.status == "not_observed" and not output.criteria[0].evidence and output.criteria[0].level is None:
        if isinstance(item.note, str) and item.note in CONFLICT_NOTES:
            return {**result, "finding": item.note, "action": "请对照新稿原话核对这项判断，原报告和分数不变。"}
        return {
            **result, "finding": "评审未找到能支持本项目标的新稿原话。",
            "action": edit,
        }
    if item.status != "observed" or not item.evidence:
        raise invalid
    # 当前复评只展示一条引文。多条都能定位也不能假定点评针对第一条。
    if len(item.evidence) > 1:
        return {
            **result, "status": "not_observed",
            "finding": "评审引用了多段新稿，无法确认点评对应哪一句，已省略。",
            "action": edit,
        }
    quote = item.evidence[0].quote
    for key, value in (("finding", item.finding), ("action", item.action)):
        if not isinstance(value, str) or not value.strip() or len(value) > 1000:
            raise invalid
        if _unsupported(value, quote):
            result[key] = edit if key == "action" else "本地提示 · 无法从这段新稿原话核实点评，已省略。"
        else:
            result[key] = value.strip()
    return {**result, "quote": quote}
