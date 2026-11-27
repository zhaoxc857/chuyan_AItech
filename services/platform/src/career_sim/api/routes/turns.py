"""轮次路由：创建（文字）、查询、确认/恢复、放弃。

对应 contracts/openapi/v1.json 的 turns(4) 操作。
语音通道（multipart）在 P0 只跑文字链路，音频表单端点保留以便契约对齐。
写操作复用 ctx.session，由 ctx.remember 一次提交业务、作业和幂等回执。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from career_sim.api.deps import (
    PrincipalContext,
    WriteContext,
    current_principal,
    get_session_factory,
    require_if_match,
    write_context,
)
from career_sim.api.schemas import TurnConfirmRequest, TurnCreateTextRequest
from career_sim.clock import utcnow
from career_sim.errors import ApiError, not_found
from career_sim.errors import ErrorCode as E
from career_sim.usecases import training

router = APIRouter(prefix="/sessions/{sessionId}/turns", tags=["turns"])


def _owned_turn(session, training_session, turn_id: str):
    turn = training.get_owned_turn(session, training_session, turn_id)
    if turn is None:
        raise not_found()
    return turn


def _turn_payload(turn, training_session, session_id: str) -> dict:
    return {
        "id": str(turn.id),
        "state": turn.state,
        "revision": int(training_session.revision),
        "statusUrl": f"/api/v1/sessions/{session_id}/turns/{turn.id}",
        "turnId": str(turn.id),
        "sessionId": str(training_session.id),
        "ordinal": int(turn.ordinal),
        "modality": turn.modality,
    }


@router.post("", operation_id="postSessionTurn", status_code=202)
def post_turn(
    sessionId: str,
    body: TurnCreateTextRequest,
    request: Request,
    ctx: WriteContext = Depends(write_context),
) -> JSONResponse:
    """创建文字轮次：写入学生作答并入队扮演调用（同一事务）。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = ctx.owned_session(sessionId)
    require_if_match(request, training_session.revision)
    turn = training.create_text_turn(
        session,
        training=training_session,
        text=body.text,
        now=now,
        queue=ctx.queue,
    )
    payload = _turn_payload(turn, training_session, str(training_session.id))
    response = JSONResponse(status_code=202, content=payload)
    ctx.remember(response)
    return response


@router.get("/{turnId}", operation_id="getSessionTurn")
def get_turn(
    sessionId: str,
    turnId: str,
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    with factory() as session:
        training_session = training.get_owned_session(
            session, principal.principal_id, sessionId
        )
        if training_session is None:
            raise not_found()
        turn = _owned_turn(session, training_session, turnId)
        detail = training.turn_detail(session, training=training_session, turn=turn)
    return JSONResponse(status_code=200, content=detail)


@router.put("/{turnId}/confirm", operation_id="putSessionTurnConfirm", status_code=202)
def put_confirm(
    sessionId: str,
    turnId: str,
    body: TurnConfirmRequest,
    request: Request,
    ctx: WriteContext = Depends(write_context),
) -> JSONResponse:
    """确认转写或文字恢复：固化唯一的学生作答并进入扮演队列。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = ctx.owned_session(sessionId)
    turn = _owned_turn(session, training_session, turnId)
    require_if_match(request, training_session.revision)
    turn = training.confirm_turn(
        session,
        training=training_session,
        turn=turn,
        text=body.text,
        source=body.source,
        now=now,
        queue=ctx.queue,
    )
    payload = _turn_payload(turn, training_session, str(training_session.id))
    response = JSONResponse(status_code=202, content=payload)
    ctx.remember(response)
    return response


@router.post("/{turnId}/discard", operation_id="postSessionTurnDiscard", status_code=204)
def post_discard(
    sessionId: str,
    turnId: str,
    request: Request,
    ctx: WriteContext = Depends(write_context),
) -> Response:
    """放弃确认前的轮次：释放轮次约束并触发暂存清除。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = ctx.owned_session(sessionId)
    turn = _owned_turn(session, training_session, turnId)
    require_if_match(request, training_session.revision)
    training.discard_turn(
        session,
        training=training_session,
        turn=turn,
        now=now,
        queue=ctx.queue,
    )
    response = Response(status_code=204)
    ctx.remember(response)
    return response


@router.post("/{turnId}/audio", operation_id="postSessionTurnAudio", status_code=202)
def post_audio(
    sessionId: str,
    turnId: str,
    request: Request,
    ctx: WriteContext = Depends(write_context),
) -> JSONResponse:
    """录音轮次：P0 文字 v1 不接入；保留端点以便契约对齐。"""
    raise ApiError(
        E.UNSUPPORTED_MEDIA_TYPE,
        "P0 文字 v1 尚未开放语音通道；请使用文字作答。",
    )


__all__ = ["router"]
