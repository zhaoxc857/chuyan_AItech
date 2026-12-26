"""普通训练的单项新稿复评。复用量规与引文校验，不生成评分样本或训练记录。"""

from __future__ import annotations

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
    if item.status == "not_observed" and not output.criteria[0].evidence and output.criteria[0].level is None:
        if isinstance(item.note, str) and item.note in CONFLICT_NOTES:
            return {**result, "finding": item.note, "action": "请对照新稿原话核对这项判断，原报告和分数不变。"}
        return {
            **result, "finding": "评审未找到能支持本项目标的新稿原话。",
            "action": "请补充一项可核对的具体做法，再对照目标自查。",
        }
    if item.status != "observed" or not item.evidence:
        raise invalid
    for key, value in (("finding", item.finding), ("action", item.action)):
        if not isinstance(value, str) or not value.strip() or len(value) > 1000:
            raise invalid
        result[key] = value.strip()
    return {**result, "quote": item.evidence[0].quote}
