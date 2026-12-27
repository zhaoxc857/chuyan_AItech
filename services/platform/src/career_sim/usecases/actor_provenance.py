"""会话与报告共用的角色来源。只读取已展示的回复，不从提交时的配置倒推。"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from career_sim.domain.actor_output import public_actor_model_id
from career_sim.domain.models import (
    Turn,
    TurnState,
    Utterance,
    UtteranceKind,
    UtteranceSource,
    UtteranceSpeaker,
)
from career_sim.enums import RoleMode
from career_sim.providers.base import TEXT_MODEL_ISSUES
from career_sim.providers.openai_compatible import DEEPSEEK_MODELS


def actor_reply_info(turn: Turn, reply: Utterance) -> dict[str, str]:
    metadata = reply.quality if isinstance(reply.quality, dict) else {}
    source = metadata.get("actorSource")
    if (
        reply.source == UtteranceSource.ROLE_SCRIPT_FALLBACK
        or turn.role_mode == RoleMode.SCRIPT_FALLBACK
        or source == "script_fallback"
    ):
        issue = metadata.get("actorIssue")
        if isinstance(issue, str) and issue in TEXT_MODEL_ISSUES:
            return {"actorSource": "script_fallback", "actorIssue": issue}
        return {"actorSource": "script_fallback"}
    if source == "mock":
        return {"actorSource": "mock"}
    if source not in ("openai-compatible", "chatgpt-plan"):
        return {}
    info = {"actorSource": source}
    scope = metadata.get("actorEndpointScope")
    if source == "openai-compatible" and scope in ("loopback", "remote"):
        info["actorEndpointScope"] = scope
    if model_id := public_actor_model_id(metadata.get("actorModelId")):
        info["actorModelId"] = model_id
    if source == "openai-compatible" and "actorEndpointScope" in info:
        if metadata.get("actorService") == "other-compatible":
            info["actorService"] = "other-compatible"
        elif metadata.get("actorService") == "deepseek" and scope == "remote" and model_id in DEEPSEEK_MODELS:
            info["actorService"] = "deepseek"
    return info


def conversation_end(session: Session, training_id: uuid.UUID) -> dict:
    """只取最后一条已完成回复上的服务端标记，旧会话不按新规则重判。"""
    last = session.scalar(
        select(Utterance).join(Turn, Turn.id == Utterance.turn_id)
        .where(
            Utterance.session_id == training_id, Turn.session_id == training_id,
            Turn.state == TurnState.COMPLETE, Utterance.speaker == UtteranceSpeaker.ROLE,
            Utterance.kind == UtteranceKind.ROLE_REPLY,
        )
        .order_by(Turn.ordinal.desc()).limit(1)
    )
    if last and isinstance(last.quality, dict) and last.quality.get("endReason") == "repeated_hostility":
        return {"conversationEnd": {"reason": "repeated_hostility", "turn": last.ordinal, "message": last.text}}
    return {}


def actor_summary(session: Session, training_id: uuid.UUID, completed: int) -> dict[str, str]:
    """单一来源才显示该来源，历史缺记录时不能推断为 AI。"""
    rows = session.execute(
        select(Turn, Utterance)
        .join(Utterance, Utterance.turn_id == Turn.id)
        .where(
            Turn.session_id == training_id,
            Turn.state == TurnState.COMPLETE,
            Utterance.session_id == training_id,
            Utterance.speaker == UtteranceSpeaker.ROLE,
            Utterance.kind == UtteranceKind.ROLE_REPLY,
            Utterance.source.in_((UtteranceSource.ROLE_MODEL, UtteranceSource.ROLE_SCRIPT_FALLBACK)),
        )
    )
    sources: set[str] = set()
    models: set[str] = set()
    services: set[str] = set()
    unknown = {"actorProvider": "unknown", "actorModelId": "unknown"}
    seen: set[uuid.UUID] = set()
    for turn, reply in rows:
        if turn.id in seen or not reply.text.strip():
            return unknown
        seen.add(turn.id)
        info = actor_reply_info(turn, reply)
        sources.add(info.get("actorSource", "unknown"))
        models.add(info.get("actorModelId", "unknown"))
        services.add(info.get("actorService", "unknown"))
    if not seen or len(seen) != completed or "unknown" in sources:
        return unknown
    if len(sources) > 1:
        return {"actorProvider": "mixed", "actorModelId": "mixed"}
    source = sources.pop()
    if source in {"mock", "script_fallback"}:
        return {"actorProvider": source, "actorModelId": source}
    model = "unknown" if "unknown" in models else models.pop() if len(models) == 1 else "mixed"
    summary = {"actorProvider": source, "actorModelId": model}
    if source == "openai-compatible" and "unknown" not in services:
        summary["actorService"] = services.pop() if len(services) == 1 else "mixed"
    return summary
