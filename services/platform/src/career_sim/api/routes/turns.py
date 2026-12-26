"""轮次路由：创建（文字/语音初始化）、音频上传、查询、确认/恢复、放弃。

对应 contracts/openapi/v1.json 的 turns(5) 操作。
写操作复用 ctx.session，由 ctx.remember 一次提交业务、作业和幂等回执。
"""

from __future__ import annotations

import email.message
import email.parser
import email.policy

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select

from career_sim.api.deps import (
    PrincipalContext,
    WriteContext,
    current_principal,
    get_provider_resolver,
    get_session_factory,
    get_settings,
    require_if_match,
    write_context,
)
from career_sim.api.schemas import (
    TurnConfirmRequest,
    TurnCreateRequest,
    TurnCreateVoiceInitRequest,
)
from career_sim.audio import delete_audio
from career_sim.clock import utcnow
from career_sim.config import Settings
from career_sim.domain.models import AudioStaging
from career_sim.errors import ApiError, not_found
from career_sim.errors import ErrorCode as E
from career_sim.usecases import training

router = APIRouter(prefix="/sessions/{sessionId}/turns", tags=["turns"])


def _owned_turn(session, training_session, turn_id: str):
    turn = training.get_owned_turn(session, training_session, turn_id)
    if turn is None:
        raise not_found()
    return turn


def _turn_payload(
    turn,
    training_session,
    session_id: str,
    *,
    include_upload_url: bool = False,
) -> dict:
    payload = {
        "id": str(turn.id),
        "state": turn.state,
        "revision": int(training_session.revision),
        "statusUrl": f"/api/v1/sessions/{session_id}/turns/{turn.id}",
        "turnId": str(turn.id),
        "sessionId": str(training_session.id),
        "ordinal": int(turn.ordinal),
        "modality": turn.modality,
    }
    if include_upload_url:
        payload["uploadUrl"] = f"/api/v1/sessions/{session_id}/turns/{turn.id}/audio"
    return payload


@router.post("", operation_id="postSessionTurn", status_code=202)
def post_turn(
    sessionId: str,
    body: TurnCreateRequest,
    request: Request,
    ctx: WriteContext = Depends(write_context),
    resolver=Depends(get_provider_resolver),
) -> JSONResponse:
    """创建轮次：文字写入作答并入队扮演；语音仅初始化 ASR_PENDING 轮次。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = ctx.owned_session(sessionId)
    require_if_match(request, training_session.revision)
    if isinstance(body, TurnCreateVoiceInitRequest):
        turn = training.create_voice_turn(
            session,
            training=training_session,
            now=now,
            resolver=resolver,
        )
        payload = _turn_payload(
            turn,
            training_session,
            str(training_session.id),
            include_upload_url=True,
        )
    else:
        turn = training.create_text_turn(
            session,
            training=training_session,
            text=body.text,
            now=now,
            queue=ctx.queue,
            text_plan_id=training.actor_plan_id(
                session, training_session, resolver, request.headers.get("X-Text-Plan"),
            ),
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
    resolver=Depends(get_provider_resolver),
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
        text_plan_id=training.actor_plan_id(
            session, training_session, resolver, request.headers.get("X-Text-Plan"),
        ),
        now=now,
        queue=ctx.queue,
        resolver=resolver,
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
    settings: Settings = Depends(get_settings),
    resolver=Depends(get_provider_resolver),
) -> JSONResponse:
    """上传语音轮次音频并入队 ASR 转写。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = ctx.owned_session(sessionId)
    turn = _owned_turn(session, training_session, turnId)
    require_if_match(request, training_session.revision)

    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" not in content_type.lower():
        raise ApiError(
            E.UNSUPPORTED_MEDIA_TYPE,
            "请使用 multipart/form-data 上传录音文件。",
            retryable=False,
        )
    raw_body = getattr(request.state, "raw_body", b"") or b""
    header_bytes = (
        f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n"
    ).encode("latin-1", errors="replace")
    msg = email.parser.BytesParser(
        email.message.EmailMessage, policy=email.policy.default
    ).parsebytes(header_bytes + raw_body)
    if not msg.is_multipart():
        raise ApiError(E.VALIDATION_FAILED, "无法解析 multipart 录音表单。", retryable=False)

    file_bytes: bytes | None = None
    file_mime: str | None = None
    duration_ms: int | None = None
    for part in msg.iter_parts():
        if part.get_content_disposition() != "form-data":
            continue
        field_name = part.get_param("name", header="content-disposition")
        if field_name == "file":
            decoded = part.get_payload(decode=True)
            if isinstance(decoded, bytes):
                file_bytes = decoded
            else:
                raw_payload = part.get_payload()
                file_bytes = (
                    raw_payload.encode("utf-8")
                    if isinstance(raw_payload, str)
                    else b""
                )
            raw_part_ct = part.get("Content-Type")
            file_mime = str(raw_part_ct) if raw_part_ct else None
        elif field_name == "durationMs":
            decoded_val = part.get_payload(decode=True)
            val_str = (
                decoded_val.decode("utf-8", errors="replace").strip()
                if isinstance(decoded_val, bytes)
                else str(part.get_payload() or "").strip()
            )
            if val_str:
                try:
                    duration_ms = int(val_str)
                except ValueError:
                    raise ApiError(
                        E.VALIDATION_FAILED,
                        "durationMs 必须为整数。",
                        retryable=False,
                    ) from None

    if file_bytes is None:
        raise ApiError(E.VALIDATION_FAILED, "缺少必需的录音文件字段 file。", retryable=False)

    turn = training.attach_turn_audio(
        session,
        training=training_session,
        turn=turn,
        file_bytes=file_bytes,
        declared_mime=file_mime,
        duration_ms=duration_ms,
        now=now,
        queue=ctx.queue,
        settings=settings,
        resolver=resolver,
    )
    staged_key = session.execute(
        select(AudioStaging.storage_key).where(AudioStaging.turn_id == turn.id)
    ).scalar_one_or_none()
    try:
        payload = _turn_payload(turn, training_session, str(training_session.id))
        response = JSONResponse(status_code=202, content=payload)
        ctx.remember(response)
        return response
    except Exception:
        if staged_key:
            delete_audio(settings, staged_key)
        raise


__all__ = ["router"]
