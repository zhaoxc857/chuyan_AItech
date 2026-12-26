"""训练会话路由：创建/列表/详情/提交/重试/放弃/删除。

对应 contracts/openapi/v1.json 的 sessions(9) 操作。
写操作复用 ctx.session，由 ctx.remember 一次提交业务、作业和幂等回执。
"""

from __future__ import annotations

from datetime import UTC
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse, Response

from career_sim.api.deps import (
    PrincipalContext,
    WriteContext,
    current_principal,
    get_provider_resolver,
    get_session_factory,
    get_settings,
    require_csrf,
    require_if_match,
    write_context,
)
from career_sim.api.routes.byok import local_account
from career_sim.api.schemas import SessionCreateRequest, TtsSynthesizeRequest
from career_sim.audio import preview_samples
from career_sim.clock import utcnow
from career_sim.config import Settings
from career_sim.domain.models import Modality, SessionState
from career_sim.errors import ApiError, not_found
from career_sim.errors import ErrorCode as E
from career_sim.providers.base import (
    ProviderError,
    ProviderInvalidOutput,
    ProviderTimeout,
    TtsRequest,
)
from career_sim.usecases import training
from career_sim.usecases.identity import granted_purposes

router = APIRouter(prefix="/sessions", tags=["sessions"])


def _owned(session, principal_id, session_id: str):
    training_session = training.get_owned_session(session, principal_id, session_id)
    if training_session is None:
        raise not_found()
    return training_session


@router.post("", operation_id="postSessions", status_code=201)
def post_sessions(
    body: SessionCreateRequest,
    ctx: WriteContext = Depends(write_context),
) -> JSONResponse:
    """创建会话：锁 releaseId、校验训练告知与文本外发同意。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = training.create_session(
        session,
        principal_id=ctx.principal.principal_id,
        scenario_id=body.scenarioId,
        release_id=body.releaseId,
        modality=body.modality,
        now=now,
        creation_key=ctx.mutation_key,
        controlled_mode=body.controlledMode,
        study_arm=body.studyArm,
        timepoint=body.timepoint,
        form_id=body.formId,
    )
    detail = training.session_detail(session, training_session, ctx.principal.kind)
    response = JSONResponse(status_code=201, content=detail)
    ctx.remember(response)
    return response


@router.get("", operation_id="getSessions")
def get_sessions(
    cursor: str | None = Query(default=None, max_length=512),
    limit: int = Query(default=20, ge=1, le=100),
    view: Literal["training"] | None = Query(default=None),
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> dict:
    """本人会话。训练中心按状态取最近记录，历史列表沿用创建时间游标。"""
    with factory() as session:
        if view == "training":
            return training.latest_sessions(session, principal.principal_id)
        return training.list_sessions(
            session, principal.principal_id, cursor=cursor, limit=limit
        )


@router.get("/{sessionId}", operation_id="getSessionById")
def get_session_by_id(
    sessionId: str,
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
) -> JSONResponse:
    with factory() as session:
        training_session = _owned(session, principal.principal_id, sessionId)
        detail = training.session_detail(
            session, training_session, principal.kind
        )
    return JSONResponse(status_code=200, content=detail)


@router.post("/{sessionId}/submit", operation_id="postSessionSubmit", status_code=202)
def post_submit(
    sessionId: str,
    request: Request,
    ctx: WriteContext = Depends(write_context),
    resolver=Depends(get_provider_resolver),
) -> JSONResponse:
    """提交封存并排队评分：快照与评分入队同事务。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = ctx.owned_session(sessionId)
    require_if_match(request, training_session.revision)
    result = training.submit_session(
        session,
        training=training_session,
        now=now,
        queue=ctx.queue,
        resolver=resolver,
        expected_plan=request.headers.get("X-Text-Plan"),
    )
    detail = training.session_detail(session, training_session, ctx.principal.kind)
    payload = {
        "sessionId": str(result.session_id),
        "id": str(result.session_id),
        "state": result.state,
        "revision": result.revision,
        "statusUrl": f"/api/v1/sessions/{result.session_id}",
        "snapshotId": str(result.snapshot_id),
        "detail": detail,
    }
    response = JSONResponse(status_code=202, content=payload)
    ctx.remember(response)
    return response


@router.post(
    "/{sessionId}/retry-score", operation_id="postSessionRetryScore", status_code=202
)
def post_retry_score(
    sessionId: str,
    request: Request,
    ctx: WriteContext = Depends(write_context),
) -> JSONResponse:
    """重试评分：仅 SCORE_FAILED；沿用原快照，限制频率。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = ctx.owned_session(sessionId)
    require_if_match(request, training_session.revision)
    result = training.retry_score(
        session, training=training_session, now=now, queue=ctx.queue
    )
    payload = {
        "sessionId": str(result.session_id),
        "id": str(result.session_id),
        "state": result.state,
        "revision": result.revision,
        "statusUrl": f"/api/v1/sessions/{result.session_id}",
        "snapshotId": str(result.snapshot_id),
    }
    response = JSONResponse(status_code=202, content=payload)
    ctx.remember(response)
    return response


@router.post("/{sessionId}/abandon", operation_id="postSessionAbandon", status_code=204)
def post_abandon(
    sessionId: str,
    request: Request,
    ctx: WriteContext = Depends(write_context),
) -> Response:
    """放弃会话。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = ctx.owned_session(sessionId)
    require_if_match(request, training_session.revision)
    training.abandon_session(session, training=training_session, now=now, queue=ctx.queue)
    response = Response(status_code=204)
    ctx.remember(response)
    return response


@router.delete("/{sessionId}", operation_id="deleteSession", status_code=202)
def delete_session(
    sessionId: str,
    request: Request,
    ctx: WriteContext = Depends(write_context),
) -> JSONResponse:
    """删除单个会话：立即隐藏并取消未发布作业。"""
    if ctx.replay is not None:
        return ctx.replay
    now = utcnow()
    session = ctx.session
    training_session = ctx.owned_session(sessionId)
    require_if_match(request, training_session.revision)
    payload = training.delete_session(session, training=training_session, now=now)
    response = JSONResponse(status_code=202, content=payload)
    ctx.remember(response)
    return response


@router.post("/{sessionId}/voice-preview", operation_id="postSessionVoicePreview")
def post_session_voice_preview(
    sessionId: str,
    request: Request,
    principal: PrincipalContext = Depends(local_account),
    factory=Depends(get_session_factory),
    resolver=Depends(get_provider_resolver),
) -> JSONResponse:
    """只读字幕预览。音频留在当前请求中，绝不走写操作的幂等回执或正式作答流程。"""
    require_csrf(request, principal)
    if request.headers.get("origin") != f"{request.url.scheme}://{request.url.netloc}":
        raise ApiError(E.CSRF_TOKEN_INVALID, "字幕预览仅允许本机同源请求。")
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "audio/wav":
        raise ApiError(E.AUDIO_FORMAT_UNSUPPORTED, "字幕预览仅支持 WAV。")
    try:
        with factory() as session:
            current = _owned(session, principal.principal_id, sessionId)
            expiry = current.expires_at
            if expiry and expiry.tzinfo is None:
                expiry = expiry.replace(tzinfo=UTC)
            if current.state != SessionState.OPEN.value or (expiry and expiry <= utcnow()):
                raise ApiError(E.SESSION_NOT_OPEN, "练习已结束，无法继续预览字幕。")
            if current.controlled_mode or current.modality != Modality.VOICE.value:
                raise ApiError(E.FORBIDDEN, "字幕预览仅适用于普通语音练习。")
            if "training_notice" not in granted_purposes(session, principal.principal_id):
                raise ApiError(E.CONSENT_REQUIRED, "请先确认训练告知。")
            provider = resolver.local_preview_provider(session, principal_id=principal.principal_id)

        samples = preview_samples(request.state.raw_body)
        text = provider.preview(samples)
    except ProviderError as exc:
        if exc.detail == "local_asr_busy":
            raise ApiError(E.RATE_LIMITED, "本机识别正忙，本段暂不显示字幕。") from None
        raise ApiError(
            E.PROVIDER_UNAVAILABLE, "本机字幕暂不可用，仍可继续录音。", retryable=False,
        ) from None
    return JSONResponse(content={"text": text}, headers={"Cache-Control": "no-store"})


@router.post("/{sessionId}/tts", operation_id="postSessionTts")
def post_session_tts(
    sessionId: str,
    body: TtsSynthesizeRequest,
    request: Request,
    principal: PrincipalContext = Depends(current_principal),
    factory=Depends(get_session_factory),
    settings: Settings = Depends(get_settings),
    resolver=Depends(get_provider_resolver),
) -> Response:
    """合成开场或本轮已审定角色可见台词语音（audio/wav）。"""
    require_csrf(request, principal)
    with factory() as session:
        training_session = _owned(session, principal.principal_id, sessionId)
        text, language, request_key = training.resolve_tts_target(
            session,
            training=training_session,
            source=body.source,
            turn_id=body.turn_id,
        )

    _provider_name, tts_provider = resolver.resolve_tts()
    try:
        result = tts_provider.synthesize(
            TtsRequest(
                request_key=request_key,
                text=text,
                language=language,
                timeout_ms=settings.tts_timeout_ms,
            )
        )
    except ProviderInvalidOutput as exc:
        if exc.detail in {"empty_text", "text_too_long"}:
            raise ApiError(
                E.TTS_TEXT_UNAVAILABLE,
                "当前台词过长或暂无可朗读文本。"
                if exc.detail == "text_too_long"
                else "当前台词暂无可朗读文本。",
                retryable=False,
            ) from None
        raise ApiError(
            E.TTS_UNAVAILABLE,
            "本地语音合成暂不可用，请直接阅读文字内容。",
            retryable=True,
        ) from None
    except (ProviderTimeout, ProviderError) as exc:
        raise ApiError(
            E.TTS_UNAVAILABLE,
            "本地语音合成暂不可用，请直接阅读文字内容。",
            retryable=bool(exc.retryable),
        ) from None
    except Exception:
        raise ApiError(
            E.TTS_UNAVAILABLE,
            "本地语音合成暂不可用，请直接阅读文字内容。",
            retryable=True,
        ) from None

    if not result.audio_bytes:
        raise ApiError(
            E.TTS_UNAVAILABLE,
            "本地语音合成暂不可用，请直接阅读文字内容。",
            retryable=True,
        )

    return Response(
        content=result.audio_bytes,
        status_code=200,
        media_type="audio/wav",
        headers={
            "Cache-Control": "no-store",
            "X-TTS-Provider": result.provider_id,
        },
    )


__all__ = ["router"]
