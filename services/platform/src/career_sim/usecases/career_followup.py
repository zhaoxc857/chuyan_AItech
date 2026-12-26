"""岗位追问只保留本次请求的模型和授权快照，不建立训练会话。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from career_sim.errors import ApiError, FieldIssue
from career_sim.errors import ErrorCode as E
from career_sim.jobs.lease import LeaseLostError
from career_sim.providers.profiles import provider_profile_digest
from career_sim.providers.resolver import ProviderResolver
from career_sim.usecases.async_guard import DispatchConsent, account_dispatch_consent


@dataclass(frozen=True)
class Plan:
    actor: dict[str, Any]
    consent: DispatchConsent


def _plan_id(text_plan_id: str, login_id: UUID, actor: dict[str, Any], consent: DispatchConsent) -> str:
    return provider_profile_digest({
        "scope": "career-followup", "principal": str(consent.principal_id), "login": str(login_id),
        "textPlan": text_plan_id, "actor": actor, "notice": consent.notice_version,
        "consents": [str(event_id) for _, event_id, _ in consent.events],
    }).removeprefix("sha256:")


def preview(
    session: Session, principal_id: UUID, login_id: UUID, resolver: ProviderResolver,
) -> dict[str, Any]:
    """只在本机账号、有效授权和合格对话模型同时满足时附上追问专用标识。"""
    public, actor = resolver.text_plan_with_followup(session, principal_id)
    if actor is None:
        return public
    try:
        consent = account_dispatch_consent(session, principal_id, "career-followup")
    except LeaseLostError:
        return public
    public["careerFollowupPlanId"] = _plan_id(public["planId"], login_id, actor, consent)
    return public


def prepare(
    session: Session, principal_id: UUID, login_id: UUID, resolver: ProviderResolver, plan_id: str,
    *, previous: Plan | None = None,
) -> Plan:
    """主体锁内检查告知版本、授权事件及本机实际接收方。撤回后重新同意仍需重新确认。"""
    try:
        consent = account_dispatch_consent(session, principal_id, "career-followup")
    except LeaseLostError:
        raise ApiError(E.CONSENT_REQUIRED, "请先确认训练告知和文本外发授权。") from None
    if previous and previous.consent != consent:
        raise ApiError(E.CONSENT_REQUIRED, "文本外发授权已变化，请重新确认。")
    public, actor = resolver.text_plan_with_followup(session, principal_id)
    if actor is None:
        raise ApiError(
            E.PROVIDER_UNAVAILABLE, "请在账号设置中确认 ChatGPT 订阅或 DeepSeek 官方对话模型。",
            retryable=False, details=[FieldIssue("textPlan", "unavailable")],
        )
    current_id = _plan_id(public["planId"], login_id, actor, consent)
    if current_id != plan_id or (previous and previous.actor != actor):
        raise ApiError(
            E.STALE_REVISION, "登录、授权或模型连接已变化，请核对后重新确认。",
            details=[FieldIssue("textPlan", "changed")],
        )
    return Plan(actor, consent)
