"""自愿开启的单次岗位追问。只持久化空幂等回执和请求摘要。"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from career_sim.api.deps import (
    WriteContext,
    get_provider_resolver,
    get_session_factory,
    lock_principal,
    write_context,
)
from career_sim.api.routes.byok import local_account
from career_sim.clock import utcnow
from career_sim.domain.models import IdempotencyRecord
from career_sim.errors import ApiError, FieldIssue
from career_sim.errors import ErrorCode as E
from career_sim.providers.base import ProviderError, text_model_issue
from career_sim.usecases.career_followup import prepare

router = APIRouter(prefix="/me", tags=["career"])

ShortText = Annotated[str, Field(min_length=1, max_length=600, pattern=r"\S")]


class CareerFollowupRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    planId: str = Field(pattern=r"^[a-f0-9]{64}$")
    requirement: str = Field(min_length=1, max_length=240, pattern=r"\S")
    experience: ShortText
    answers: list[ShortText] = Field(max_length=2)
    confirmCost: Literal[True]

    @field_validator("confirmCost", mode="before")
    @classmethod
    def explicit_confirmation(cls, value):
        if value is not True:
            raise ValueError("请明确确认本次追问可能使用额度。")
        return value


@router.post("/career-followup", operation_id="careerFollowup", dependencies=[Depends(local_account)])
def career_followup(
    body: CareerFollowupRequest, ctx: WriteContext = Depends(write_context),
    factory=Depends(get_session_factory), resolver=Depends(get_provider_resolver),
) -> JSONResponse:
    if ctx.replay is not None:
        raise ApiError(E.IDEMPOTENCY_CONFLICT, "本次追问已受理。没有重复发送，也未保存问题。")
    owner, token = ctx.principal.principal_id, ctx.principal.token
    login_id = ctx.principal.login_session.id
    plan = prepare(ctx.session, owner, login_id, resolver, body.planId)
    pending = ctx.session.scalar(select(IdempotencyRecord.id).where(
        IdempotencyRecord.principal_id == owner,
        IdempotencyRecord.path == ctx.record.path,
        IdempotencyRecord.response_status == 202,
        IdempotencyRecord.created_at > utcnow() - timedelta(minutes=2),
    ).limit(1))
    if pending:
        raise ApiError(E.RATE_LIMITED, "另有岗位追问进行中，请稍后再确认。", retryable=False)

    def recheck() -> None:
        with factory() as session:
            current = lock_principal(session, token)
            if current.kind != "account" or current.principal_id != owner or current.login_session.id != login_id:
                raise ApiError(E.UNAUTHENTICATED, "登录已变化，请重新确认。")
            prepare(session, owner, current.login_session.id, resolver, body.planId, previous=plan)

    # 先提交空回执。令牌刷新和推理均在主体锁之外，客户端重放不能触发第二次派发。
    receipt_id = ctx.record.id
    ctx.remember(JSONResponse({}, status_code=202))
    try:
        with factory() as session:
            actor = resolver.connected_actor(session, principal_id=owner, actor_cfg=plan.actor)
        recheck()
        question = actor.career_followup(body.requirement, body.experience, body.answers)
        recheck()
        return JSONResponse({
            "question": question, "provider": plan.actor["provider"],
            "modelId": plan.actor["modelId"], "step": len(body.answers) + 1,
        }, headers={"Cache-Control": "no-store"})
    except ProviderError as exc:
        issue = text_model_issue(plan.actor["provider"], exc.kind.value, exc.detail)
        raise ApiError(
            E.PROVIDER_UNAVAILABLE, "追问未完成，本次可能已使用额度。没有自动重试。",
            retryable=False, details=[FieldIssue("provider", issue)] if issue else [],
        ) from None
    finally:
        with factory() as session:
            receipt = session.get(IdempotencyRecord, receipt_id, with_for_update=True)
            if receipt and receipt.principal_id == owner and receipt.response_status == 202:
                receipt.response_status = 204
                session.commit()
