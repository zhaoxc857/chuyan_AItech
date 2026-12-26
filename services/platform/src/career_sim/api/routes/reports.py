"""报告路由：GET /sessions/{id}/report、/report/export、/research-receipt。

另提供普通训练的新稿复评预览和单次调用。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from career_sim.api.deps import (
    PrincipalContext,
    WriteContext,
    current_principal,
    get_provider_resolver,
    get_session_factory,
    lock_principal,
    write_context,
)
from career_sim.api.routes.byok import local_account
from career_sim.clock import utcnow
from career_sim.domain.models import IdempotencyRecord, TrainingSession
from career_sim.errors import ApiError, FieldIssue
from career_sim.errors import ErrorCode as E
from career_sim.providers.base import ProviderError, text_model_issue
from career_sim.providers.profiles import REVIEW_PROTOCOL_CHANGED
from career_sim.usecases import evaluation, research, rewrite, training

router = APIRouter(prefix="/sessions/{sessionId}", tags=["reports"])


def _owned(session, principal: PrincipalContext, session_id: str) -> TrainingSession:
    row = training.get_owned_session(session, principal.principal_id, session_id)
    if row is None:
        from career_sim.errors import not_found

        raise not_found()
    return row


#: 未就绪时「等一等再试同一个请求」是否可能成功。
#: 只有评分仍在进行（SUBMITTED）或可授权重试（SCORE_FAILED）才算可重试；
#: OPEN 需要先提交、ABANDONED/DELETING 是终态，重试同一个 GET 永远不会成功。
_RETRYABLE_STATES = frozenset({"SUBMITTED", "SCORE_FAILED"})


def _not_ready(session, row: TrainingSession) -> ApiError:
    """未就绪 409，并按会话状态给出下一步该做什么。"""
    guidance = {
        "OPEN": "会话仍在进行中，请先提交作答。",
        "SUBMITTED": "评分仍在进行中，请稍后重试。",
        "ABANDONED": "会话已放弃，不会生成报告。",
        "DELETING": "会话正在删除，报告将不可用。",
        "SCORE_FAILED": "评分失败，可调用 retry-score 用同一快照重试。",
    }
    state = row.state if isinstance(row.state, str) else row.state.value
    stopped = training.review_protocol_changed(session, row)
    return ApiError(
        E.REPORT_NOT_READY,
        REVIEW_PROTOCOL_CHANGED if stopped else guidance.get(state, "报告尚未就绪。"),
        retryable=not stopped and state in _RETRYABLE_STATES,
        details=[FieldIssue(field="state", issue=state)],
    )


@router.get("/report", operation_id="getSessionReport")
def get_report(
    sessionId: str,
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """读取诊断报告；未就绪 409 REPORT_NOT_READY，按会话状态决定后续操作。"""
    with factory() as session:
        training_session = _owned(session, principal, sessionId)
        report = evaluation.report_for_session(session, training_session)
        if report is None or report.status != "published":
            raise _not_ready(session, training_session)
        payload = evaluation.report_payload(session, report)
    return JSONResponse(status_code=200, content=payload)


class RewriteReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    planId: str = Field(pattern=r"^[a-f0-9]{64}$")
    utteranceId: str = Field(pattern=r"^answer-[0-9]{2}$")
    criterionCode: str = Field(pattern=r"^D[1-6]\.[1-3]$")
    draft: str = Field(min_length=1, max_length=1500)
    confirmCost: Literal[True]

    @field_validator("confirmCost", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("请明确确认本次复评可能使用额度。")
        return value


@router.get("/report/rewrite-review", operation_id="getRewritePlan")
def get_rewrite_plan(
    sessionId: str, principal: PrincipalContext = Depends(local_account),
    factory=Depends(get_session_factory), resolver=Depends(get_provider_resolver),
) -> JSONResponse:
    with factory() as session:
        row = _owned(session, principal, sessionId)
        plan = rewrite.prepare(session, row, principal.login_session.id, resolver)
        return JSONResponse(plan.public(), headers={"Cache-Control": "no-store"})


@router.post("/report/rewrite-review", operation_id="reviewRewrite", dependencies=[Depends(local_account)])
def review_rewrite(
    sessionId: str, body: RewriteReviewRequest, ctx: WriteContext = Depends(write_context),
    factory=Depends(get_session_factory), resolver=Depends(get_provider_resolver),
) -> JSONResponse:
    if ctx.replay is not None:
        raise ApiError(E.IDEMPOTENCY_CONFLICT, "本次复评已受理。没有重复发送，也未保存反馈。")
    row = ctx.owned_session(sessionId)
    owner, token = ctx.principal.principal_id, ctx.principal.token
    plan = rewrite.prepare(ctx.session, row, ctx.principal.login_session.id, resolver, expected=body.planId)
    request = rewrite.make_request(ctx.session, plan, body.utteranceId, body.criterionCode, body.draft)
    pending = ctx.session.scalar(select(IdempotencyRecord.id).where(
        IdempotencyRecord.principal_id == owner,
        IdempotencyRecord.path == ctx.record.path,
        IdempotencyRecord.response_status == 202,
        IdempotencyRecord.created_at > utcnow() - timedelta(minutes=2),
    ).limit(1))
    if pending:
        raise ApiError(E.RATE_LIMITED, "本场另有复评进行中，请稍后再确认。", retryable=False)
    # 受理状态先提交。同键重复请求和进程中断均不自动重试，数据库不留新稿或模型文本。
    receipt_id = ctx.record.id
    ctx.remember(JSONResponse({}, status_code=202))
    try:
        with factory() as session:
            _, judge, _ = resolver.resolve_judge(
                session, principal_id=owner, pack=plan.pack, profile={"judge": plan.config},
            )
        # 令牌刷新可能耗时，派发前再查当前授权。外部调用期间不持数据库锁。
        with factory() as session:
            current = lock_principal(session, token)
            rewrite.prepare(session, _owned(session, current, sessionId), current.login_session.id,
                            resolver, expected=body.planId)
        output = judge.review(request)
        result = rewrite.feedback(request, output)
        with factory() as session:
            current = lock_principal(session, token)
            rewrite.prepare(session, _owned(session, current, sessionId), current.login_session.id,
                            resolver, expected=body.planId)
        return JSONResponse({**result, **plan.service_marker()}, headers={"Cache-Control": "no-store"})
    except ProviderError as exc:
        issue = text_model_issue(plan.config["provider"], exc.kind.value, exc.detail)
        if issue == "chatgpt_usage_limit":
            raise ApiError(
                E.PROVIDER_UNAVAILABLE, "ChatGPT 套餐用量暂不可用，请查看用量设置。",
                retryable=False, details=[FieldIssue(field="provider", issue="chatgpt_usage_limit")],
            ) from None
        raise ApiError(
            E.PROVIDER_UNAVAILABLE, "复评未完成，本次可能已使用额度。没有自动重试。",
            retryable=False, details=[FieldIssue(field="provider", issue=issue)] if issue else [],
        ) from None
    finally:
        with factory() as session:
            receipt = session.get(IdempotencyRecord, receipt_id, with_for_update=True)
            if receipt and receipt.principal_id == owner and receipt.response_status == 202:
                receipt.response_status = 204
                session.commit()


@router.get("/report/export", operation_id="getSessionReportExport")
def get_report_export(
    sessionId: str,
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """导出个人脱敏副本：不带系统内部标识与被其他方授权的数据；注明仅培训用途。"""
    with factory() as session:
        training_session = _owned(session, principal, sessionId)
        report = evaluation.report_for_session(session, training_session)
        if report is None or report.status != "published":
            raise _not_ready(session, training_session)
        payload = evaluation.export_payload(session, report, now=utcnow())
    return JSONResponse(status_code=200, content=payload)


@router.get("/research-receipt", operation_id="getSessionResearchReceipt")
def get_research_receipt(
    sessionId: str,
    studyPseudonym: str | None = Query(default=None, min_length=1, max_length=64),
    studyArm: Literal["intervention", "control", "unspecified"] | None = Query(
        default=None
    ),
    timepoint: Literal["T0", "T4", "practice"] | None = Query(default=None),
    formId: Literal["form_a", "form_b"] | None = Query(default=None),
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    """导出单会话脱敏研究回执包（research-receipt.v1）。"""
    with factory() as session:
        payload = research.build_research_receipt(
            session,
            principal_id=principal.principal_id,
            session_ids=[sessionId],
            study_pseudonym=studyPseudonym,
            study_arm=studyArm,
            timepoint=timepoint,
            form_id=formId,
            now=utcnow(),
        )
    return JSONResponse(status_code=200, content=payload)


__all__ = ["router"]
