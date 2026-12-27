"""Worker 处理器：扮演、转写、评审、报告构建、音频清除与演练回显。

处理器只在**认领提交后**执行 I/O，并在短事务内核验租约后写回
（docs/domain-and-api.md §3）。降级口径见 docs/ai-and-scoring.md §3.3：

- 扮演超时 / 异常 / 输出不合法 / 疑似越权 → 轮次进 ``FAILED``（技术失败，可文字恢复）
  或改用当前阶段预审固定追问并以 ``roleMode=script_fallback`` 完成该轮；
- 评审不可用 → 作业技术重试，耗尽后 ``dead``（SCORE_FAILED），**不得**给默认分；
- 报告构建：先等技术重试跑完再判质量；主采样彻底失败 → SCORE_FAILED，
  两次复采样差超过容忍度 → 追加一次复评，仍不一致 → 弃权并标
  ``rater_disagreement``，不渲染为 0 分。
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from collections.abc import Iterable
from copy import deepcopy
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session, sessionmaker

from career_sim.audio import (
    MOCK_ASR_NOTICE,
    AudioFeatures,
    audio_features_from_duration,
    compute_acoustic_metrics,
    delete_audio,
    extract_audio_features,
    load_audio,
    merge_acoustic_notices,
)
from career_sim.clock import Clock
from career_sim.config import Settings
from career_sim.content.pack import ReleasePack
from career_sim.domain.actor_output import (
    ActorOutputCheck,
    has_unprovided_detail,
    public_actor_model_id,
    repeats_question,
    validate_actor_output,
)
from career_sim.domain.evidence import verify_judge_criteria
from career_sim.domain.models import (
    AssessmentSample,
    AssessmentSnapshot,
    AudioStaging,
    AudioStagingStatus,
    Job,
    SampleKind,
    SampleStatus,
    SessionState,
    TrainingSession,
    Turn,
    TurnFailureCode,
    TurnState,
    Utterance,
    UtteranceKind,
    UtteranceSource,
    UtteranceSpeaker,
)
from career_sim.domain.session_rules import Question, plan_question
from career_sim.enums import RoleMode
from career_sim.jobs.queue import EnqueueRequest, mark_score_failed
from career_sim.jobs.worker import JobContext, JobResult
from career_sim.providers.answer_focus import answer_probe
from career_sim.providers.base import (
    ActorProvider,
    ActorRequest,
    AsrProvider,
    JudgeProvider,
    ProviderError,
    ProviderInvalidOutput,
    text_model_issue,
)
from career_sim.providers.faults import FaultSpec
from career_sim.providers.mock import MockActorProvider
from career_sim.providers.openai_compatible import OpenAIActorProvider, deepseek_chat
from career_sim.providers.profiles import (
    REVIEW_PROTOCOL_CHANGED,
    is_snapshot_profile_valid,
    provider_profile_digest,
    review_protocol_supported,
)
from career_sim.providers.reaction import scripted_response
from career_sim.providers.resolver import ProviderProfileDriftError, ProviderResolver

if TYPE_CHECKING:
    from career_sim.providers.credentials import CredentialStore
from career_sim.textutil import normalize_text, segment_text, text_digest
from career_sim.usecases.async_guard import (
    DispatchConsent,
    lock_job_training,
    lock_job_turn,
    require_dispatch_consent,
    require_writeback_consent,
)
from career_sim.usecases.evaluation import (
    SLOT_ADJUDICATE,
    EvaluationError,
    load_samples,
    maybe_enqueue_report,
    require_evaluation_content,
    resolve_and_publish,
)
from career_sim.usecases.release_content import (
    answer_index,
    build_actor_request,
    build_judge_request,
    confirmed_answers,
    hidden_reference_texts,
    last_warning_index,
    presented_plan,
    release_pack_from_db,
)
from career_sim.usecases.training import submit_session


def _request_key(job_type: str, logical_key: str, generation: int) -> str:
    return f"{job_type}:{logical_key}:g{generation}"[:128]


def _segments_payload(text: str) -> list[dict[str, Any]]:
    return [segment.as_dict() for segment in segment_text(text)]


# ---------------------------------------------------------------------------
# 演练回显
# ---------------------------------------------------------------------------


class EchoHandler:
    """``demo.echo``：不入库的演练处理器，用于冒烟与队列测试。"""

    job_type = "demo.echo"

    def __init__(self, *, delay_seconds: float = 0.0, fail_first: int = 0) -> None:
        self.delay_seconds = delay_seconds
        self.fail_first = fail_first
        self.calls = 0

    def __call__(self, ctx: JobContext) -> JobResult:
        self.calls += 1
        if self.calls <= self.fail_first:
            return JobResult.failure("injected_failure", "演示用注入失败", retryable=True)
        ctx.heartbeat()
        if self.delay_seconds:
            ctx.heartbeat()
        return JobResult.success(
            {
                "echo": dict(ctx.job.payload),
                "jobId": str(ctx.job.id),
                "attempts": ctx.job.attempts,
            }
        )


# ---------------------------------------------------------------------------
# 扮演
# ---------------------------------------------------------------------------


def _asks_after_limit(request: ActorRequest, reply: str) -> bool:
    if "？" in reply or "?" in reply:
        return True
    if request.end_reason:
        return False
    if not request.controlled_mode:
        # 只排除明确的申请状态，保留“请再核实”“你先申请”等新任务。
        reply = re.sub(r"(?:已(?:经)?|尚未|还没(?:有)?|未)申请", "", reply)
    return "请" in reply


def _echoes_original_probe(request: ActorRequest, reply: str) -> bool:
    """只拦可定向追问时照搬原题的回复，允许模型自行承接作答或换一种问法。"""
    if request.controlled_mode or not request.probe_text:
        return False

    def compact(text: str) -> str:
        return "".join(
            c for c in unicodedata.normalize("NFKC", text)
            if not c.isspace() and not unicodedata.category(c).startswith("P")
        )

    original = compact(request.probe_text)
    body = compact(reply.replace(request.prewritten_text, "", 1) if request.prewritten_text else reply)
    if not original or body not in (original, "好的" + original, "收到" + original):
        return False
    probe = answer_probe(request)
    return bool(probe and compact(probe) != original)


class ActorTurnHandler:
    """``training.actor_turn``：用固定阶段上下文请求扮演，校验后固化角色话轮。"""

    job_type = "training.actor_turn"

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        actor: ActorProvider | None = None,
        *,
        resolver: ProviderResolver | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._actor = actor
        self._resolver = resolver
        self._clock = clock or Clock()

    def __call__(self, ctx: JobContext) -> JobResult:
        payload = dict(ctx.job.payload)
        turn_id = uuid.UUID(str(payload["turnId"]))
        resolve_error: ProviderError | None = None
        profile: dict[str, Any] | None = None
        with self._session_factory() as session:
            # 角色回复和自动提交已落库，作业确认前进程可能退出。重领时只核验租约并确认。
            saved = session.get(Turn, turn_id)
            if saved is not None and saved.state == TurnState.COMPLETE:
                lock_job_training(
                    session, ctx, saved.session_id,
                    states=(SessionState.OPEN.value, SessionState.SUBMITTED.value,
                            SessionState.REPORT_READY.value, SessionState.SCORE_FAILED.value),
                )
                return JobResult.success({"skipped": "turn_already_saved"})
            turn, training = lock_job_turn(session, ctx, turn_id)
            if turn.state == TurnState.COMPLETE:
                return JobResult.success({"skipped": "turn_already_saved"})
            pack = release_pack_from_db(session, training.release_id)
            if self._resolver is not None:
                try:
                    profile = self._resolver.resolve_runtime_profile(
                        session, principal_id=training.principal_id, pack=pack,
                    )
                    if ("textPlanId" in payload
                            and self._resolver.text_plan_id(training.principal_id, profile) != payload["textPlanId"]):
                        raise ProviderProfileDriftError()
                    provider_name, actor_provider, actor_cfg = self._resolver.resolve_actor(
                        session, principal_id=training.principal_id, pack=pack, profile=profile,
                    )
                except ProviderError as exc:
                    if "textPlanId" in payload:
                        # 仅在尚未调用 generate 时允许原答重试，禁止把已派发的失败当成未发送。
                        return JobResult.failure("provider_profile_mismatch", retryable=False)
                    resolve_error = exc
            else:
                if self._actor is None:
                    raise RuntimeError("ActorTurnHandler 需要 actor 或 resolver")
                actor_cfg = pack.actor_config
                provider_name = str(actor_cfg.get("provider", "mock"))
                actor_provider = self._actor
            if resolve_error is None:
                consent = require_dispatch_consent(session, training, provider_name)
                answers = confirmed_answers(session, training.id, include_turn_id=turn.id)
                prior = list(session.scalars(
                    select(Turn).where(
                        Turn.session_id == training.id,
                        Turn.state == TurnState.COMPLETE.value,
                        Turn.ordinal < turn.ordinal,
                    ).order_by(Turn.ordinal)
                ))
                planned = plan_question(pack, [*prior, turn])
                asked = {item.question_text for item in (*prior, turn)}
                request = build_actor_request(
                    pack,
                    turn=turn,
                    answers=answers,
                    request_key=_request_key(ctx.job_type, ctx.job.logical_key, ctx.job.generation),
                    actor_config=actor_cfg,
                    next_question=planned,
                    controlled_mode=bool(training.controlled_mode),
                    boundary_start=last_warning_index(session, training.id, answers),
                )
                planned = presented_plan(request, planned)

        if resolve_error is not None:
            if not resolve_error.retryable or ctx.job.attempts >= ctx.job.max_attempts:
                self._mark_turn_failed(ctx, turn_id, None, resolve_error)
            return JobResult.failure(
                resolve_error.kind.value,
                resolve_error.detail or str(resolve_error),
                retryable=resolve_error.retryable,
            )

        try:
            reply = actor_provider.generate(request)
        except ProviderError as exc:
            # docs/ai-and-scoring.md §3.3 故障降级口径：
            #   - 超时/不可用（可重试）→ 轮次进 FAILED，作业按退避重试；
            #   - 输出不合法/疑似越权（不可重试）→ 改用当前阶段预审固定话术，
            #     轮次照常 COMPLETE 并记录 roleMode=script_fallback。
            # 两种情况都保留学生已提交的有效作答，不伪造模型答复。
            if exc.retryable and not request.end_reason:
                self._mark_turn_failed(ctx, turn_id, consent, exc)
                return JobResult.failure(
                    exc.kind.value, exc.detail or str(exc), retryable=True
                )
            check = ActorOutputCheck(
                ok=False,
                reason=exc.failure_code.value if exc.failure_code else "provider_error",
                failure_code=exc.failure_code,
                detail=exc.detail or str(exc),
            )
            issue = text_model_issue(provider_name, exc.kind.value, exc.detail)
            return self._degrade(ctx, turn_id, profile, pack, check, consent, planned, asked, request, issue=issue)

        check = validate_actor_output(
            reply.reply,
            reply.suggested_probe_key,
            probe_candidates=request.probe_candidates,
            max_reply_chars=request.max_reply_chars,
            hidden_texts=hidden_reference_texts(pack),
            forbidden=tuple(str(item) for item in pack.actor_prompt.get("forbidden", [])),
        )

        reply_text = normalize_text(reply.reply).strip() if check.ok else ""
        if check.ok and repeats_question(reply_text, asked):
            check = ActorOutputCheck(ok=False, reason="repeated_question")
        if check.ok and isinstance(actor_provider, OpenAIActorProvider):
            material = (
                *request.allowed_facts, *request.presented_questions, *request.confirmed_answers,
                request.prewritten_text or "", request.probe_text or "",
                request.role_identity, request.role_stance,
            )
            if has_unprovided_detail(reply_text, material):
                check = ActorOutputCheck(ok=False, reason="unprovided_detail")
            elif planned and request.prewritten_text and request.prewritten_text not in reply_text:
                check = ActorOutputCheck(ok=False, reason="missing_disclosure")
            elif planned and request.controlled_mode and planned[1].text not in reply_text:
                check = ActorOutputCheck(ok=False, reason="controlled_question_changed")
            elif planned and _echoes_original_probe(request, reply_text):
                check = ActorOutputCheck(ok=False, reason="unadapted_probe")
        if check.ok and planned is None and _asks_after_limit(request, reply_text):
            check = ActorOutputCheck(ok=False, reason="question_after_limit")
        if not check.ok:
            issue = text_model_issue(provider_name, "invalid_output", None)
            return self._degrade(ctx, turn_id, profile, pack, check, consent, planned, asked, request, issue=issue)

        self._complete(
            ctx, turn_id, consent, request, profile, reply_text, RoleMode.MODEL,
            self._prompt_metadata(planned, actor_provider, reply.model_id),
        )
        return JobResult.success({
            "turnId": str(turn_id), "roleMode": RoleMode.MODEL.value,
            "degraded": False, "reason": None, "modelId": reply.model_id,
        })

    def _complete(
        self, ctx: JobContext, turn_id: uuid.UUID, consent: DispatchConsent | None,
        request: ActorRequest, profile: dict[str, Any] | None, reply_text: str,
        role_mode: RoleMode, metadata: dict,
    ) -> None:
        """最后一句、轮次完成与可选的封存评分共用事务，重试不能拆开这些操作。"""
        with self._session_factory() as session:
            turn, training = lock_job_turn(session, ctx, turn_id)
            require_writeback_consent(session, training, consent)
            if turn.state == TurnState.COMPLETE:
                return
            if request.end_reason:
                metadata["endReason"] = request.end_reason
            elif request.boundary_warning:
                metadata["boundaryWarning"] = True
            source = (UtteranceSource.ROLE_MODEL if role_mode == RoleMode.MODEL
                      else UtteranceSource.ROLE_SCRIPT_FALLBACK)
            session.add(Utterance(
                session_id=turn.session_id, turn_id=turn_id, speaker=UtteranceSpeaker.ROLE,
                utterance_key=f"role-{turn.ordinal:02d}", ordinal=turn.ordinal,
                kind=UtteranceKind.ROLE_REPLY, source=source, text=reply_text, quality=metadata,
                text_digest=text_digest(reply_text), segments=_segments_payload(reply_text),
            ))
            now = self._clock.now()
            turn.state = TurnState.COMPLETE
            turn.role_mode = role_mode
            turn.completed_at = turn.updated_at = now
            turn.failure_code = turn.failure_detail = None
            if request.end_reason:
                session.flush()
                submit_session(
                    session, training=training, now=now, queue=ctx.queue, actor_profile=profile,
                )
            session.commit()

    @staticmethod
    def _prompt_metadata(
        planned: tuple[str, Question] | None,
        provider: ActorProvider | None,
        model_id: str = "",
    ) -> dict:
        # 与本轮可见回复一起落库。用户之后改选供应商时不能影响历史标识。
        metadata: dict = {}
        if planned:
            phase, question = planned
            metadata["nextQuestion"] = {
                "phaseCode": phase, "kind": question.kind, "probeKey": question.probe_key,
            }
        if provider is None:
            metadata["actorSource"] = "script_fallback"
        elif isinstance(provider, MockActorProvider):
            metadata["actorSource"] = "mock"
        elif isinstance(provider, OpenAIActorProvider):
            metadata["actorSource"] = provider.actor_source
            if provider.actor_source == "openai-compatible":
                metadata["actorEndpointScope"] = provider.endpoint_scope
                metadata["actorService"] = (
                    "deepseek" if deepseek_chat(provider.base_url, model_id) else "other-compatible"
                )
            if safe_id := public_actor_model_id(model_id):
                metadata["actorModelId"] = safe_id
        return metadata

    def _degrade(
        self,
        ctx: JobContext,
        turn_id: uuid.UUID,
        profile: dict[str, Any] | None,
        pack: ReleasePack,
        check: ActorOutputCheck,
        consent: DispatchConsent | None,
        planned: tuple[str, Question] | None,
        asked: set[str],
        request: ActorRequest,
        *,
        issue: str | None,
    ) -> JobResult:
        """降级到当前阶段的预审固定话术，轮次照常完成。

        docs/ai-and-scoring.md §3.3：超时、异常输出或疑似越权时使用当前阶段的
        预审固定话术并记录 ``roleMode=script_fallback``；保留有效作答，不伪造模型答复。
        只有「连兜底话术都没有」时才让轮次进 FAILED（那已无可展示内容）。
        """
        reply_text = "谢谢你的说明，本次交流到此结束。"
        reaction = scripted_response(request)
        if not reaction and (probe := answer_probe(request)):
            # 情绪前缀重复或过长时，仍可单独使用已校验长度、未问过的定向追问。
            reaction = (request.prewritten_text or "") + probe
        if reaction and not repeats_question(reaction, asked):
            # 固定回应保留原追问键、阶段披露与脚本来源，不把模型的不当归因带入下一轮。
            reply_text = reaction
        elif planned and (request.boundary_warning or request.boundary_pause):
            reply_text = planned[1].text
        elif planned:
            phase_code, question = planned
            fallback = pack.fallback_probe(phase_code) or {}
            reply_text = normalize_text(str(fallback.get("text", "")))
            disclosure = "" if request.controlled_mode else request.prewritten_text or ""
            if repeats_question(reply_text, asked) or disclosure not in reply_text:
                # 兜底题重复或只简述了披露内容时，改用完整披露与同阶段的原题。
                reply_text = disclosure + question.text
            else:
                planned = (phase_code, Question("fallback", fallback.get("probeKey"), reply_text))
        if not reply_text:
            self._mark_turn_failed(
                ctx, turn_id, consent,
                code=check.failure_code or TurnFailureCode.PROVIDER_INVALID_OUTPUT,
                detail=f"{check.reason}: {check.detail}",
            )
            return JobResult.failure(
                "provider_invalid_output",
                f"{check.reason}: {check.detail}",
                retryable=False,
            )

        metadata = self._prompt_metadata(planned, None)
        if issue:
            metadata["actorIssue"] = issue
        self._complete(
            ctx, turn_id, consent, request, profile, reply_text, RoleMode.SCRIPT_FALLBACK, metadata,
        )

        return JobResult.success(
            {
                "turnId": str(turn_id),
                "roleMode": RoleMode.SCRIPT_FALLBACK.value,
                "degraded": True,
                "reason": f"{check.reason}: {check.detail}",
                "modelId": "",
            }
        )

    def _mark_turn_failed(
        self,
        ctx: JobContext,
        turn_id: uuid.UUID,
        consent: DispatchConsent | None,
        exc: ProviderError | None = None,
        *,
        code: TurnFailureCode | None = None,
        detail: str = "",
    ) -> None:
        failure_code = code or (exc.failure_code if exc is not None else None)
        failure_code = failure_code or TurnFailureCode.PROVIDER_INVALID_OUTPUT
        detail = detail or (exc.detail if exc is not None else "") or str(exc or "")
        now = self._clock.now()
        with self._session_factory() as session:
            _, training = lock_job_turn(session, ctx, turn_id)
            require_writeback_consent(session, training, consent)
            session.execute(
                update(Turn)
                .where(Turn.id == turn_id)
                .values(
                    state=TurnState.FAILED.value,
                    failure_code=failure_code.value,
                    failure_detail=detail[:300],
                    updated_at=now,
                )
            )
            session.commit()


# ---------------------------------------------------------------------------
# 转写
# ---------------------------------------------------------------------------


class AsrTranscribeHandler:
    """``training.asr_transcribe``：转写授权音频，写入草稿并触发音频清除。"""

    job_type = "training.asr_transcribe"

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        asr: AsrProvider | None = None,
        *,
        resolver: ProviderResolver | None = None,
        clock: Clock | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._asr = asr
        self._resolver = resolver
        self._clock = clock or Clock()
        self._settings = settings

    def __call__(self, ctx: JobContext) -> JobResult:
        from career_sim.providers.base import AsrRequest

        payload = dict(ctx.job.payload)
        turn_id = uuid.UUID(str(payload["turnId"]))
        resolve_error: ProviderError | None = None
        early_failure: JobResult | None = None
        with self._session_factory() as session:
            turn, training = lock_job_turn(session, ctx, turn_id)
            if not self._is_turn_transcribable(session, turn):
                return JobResult.failure(
                    "turn_already_confirmed",
                    "该轮次已确认或不再处于待转写状态",
                    retryable=False,
                )
            pack = release_pack_from_db(session, training.release_id)
            if self._resolver is not None:
                try:
                    provider_name, asr_provider, asr_cfg = self._resolver.resolve_asr(
                        session, principal_id=training.principal_id, pack=pack
                    )
                except ProviderError as exc:
                    resolve_error = exc
            else:
                if self._asr is None:
                    raise RuntimeError("AsrTranscribeHandler 需要 asr 或 resolver")
                asr_cfg = pack.asr_config
                provider_name = str(asr_cfg.get("provider", "mock"))
                asr_provider = self._asr
            if resolve_error is None:
                consent = require_dispatch_consent(
                    session,
                    training,
                    provider_name,
                    egress_purpose="voice_asr_egress",
                )
                audio = session.execute(
                    select(AudioStaging).where(AudioStaging.turn_id == turn_id)
                ).scalar_one_or_none()
                if audio is None:
                    early_failure = JobResult.failure("audio_missing", "未找到音频登记", retryable=False)
                else:
                    audio_id = audio.id
                    audio_storage_key = audio.storage_key
                    audio_fmt = audio.detected_format
                    audio_duration_ms = audio.duration_ms
                    request = AsrRequest(
                        request_key=_request_key(ctx.job_type, ctx.job.logical_key, ctx.job.generation),
                        storage_key=audio.storage_key,
                        mime=audio.detected_mime,
                        duration_ms=audio.duration_ms,
                        model_id=str(asr_cfg.get("modelId", "")),
                        timeout_ms=int(asr_cfg.get("timeoutMs", 15000)),
                    )

        if resolve_error is not None:
            if not resolve_error.retryable or ctx.job.attempts >= ctx.job.max_attempts:
                self._mark_failed(ctx, turn_id, None, resolve_error)
            return JobResult.failure(
                resolve_error.kind.value,
                resolve_error.detail or str(resolve_error),
                retryable=resolve_error.retryable,
            )
        if early_failure is not None:
            self._mark_failed(
                ctx,
                turn_id,
                None,
                code=TurnFailureCode.ASR_UNRECOGNIZED,
                detail="未找到音频登记",
            )
            return early_failure

        try:
            result = asr_provider.transcribe(request)
        except ProviderError as exc:
            marked = self._mark_failed(ctx, turn_id, consent, exc)
            if not marked:
                return JobResult.failure(
                    "turn_already_confirmed",
                    "该轮次已确认或不再处于待转写状态",
                    retryable=False,
                )
            return JobResult.failure(
                exc.kind.value, exc.detail or str(exc), retryable=exc.retryable
            )
        except Exception as exc:  # noqa: BLE001
            marked = self._mark_failed(
                ctx,
                turn_id,
                consent,
                code=TurnFailureCode.ASR_UNRECOGNIZED,
                detail=f"语音转写异常: {type(exc).__name__}",
            )
            if not marked:
                return JobResult.failure(
                    "turn_already_confirmed",
                    "该轮次已确认或不再处于待转写状态",
                    retryable=False,
                )
            return JobResult.failure(
                "asr_internal_error",
                f"{type(exc).__name__}: {exc}",
                retryable=False,
            )

        text = normalize_text(result.text)
        if not text.strip():
            marked = self._mark_failed(
                ctx, turn_id, consent, code=TurnFailureCode.ASR_UNRECOGNIZED, detail="空转写"
            )
            if not marked:
                return JobResult.failure(
                    "turn_already_confirmed",
                    "该轮次已确认或不再处于待转写状态",
                    retryable=False,
                )
            return JobResult.failure("asr_unrecognized", "空转写结果", retryable=False)

        try:
            raw_features = payload.get("audioFeatures")
            features: AudioFeatures | dict[str, Any]
            if isinstance(raw_features, dict):
                features = raw_features
            else:
                raw_bytes = b""
                if self._settings is not None:
                    try:
                        raw_bytes = load_audio(self._settings, audio_storage_key)
                    except (ValueError, OSError):
                        raw_bytes = b""
                if raw_bytes:
                    features = extract_audio_features(raw_bytes, audio_fmt, audio_duration_ms)
                else:
                    features = audio_features_from_duration(audio_duration_ms, audio_fmt)

            draft_quality = dict(result.quality or {})
            acoustic = compute_acoustic_metrics(features, text)
            if getattr(asr_provider, "provider_id", None) == "mock":
                acoustic["notice"] = merge_acoustic_notices(MOCK_ASR_NOTICE, acoustic.get("notice", ""))
            draft_quality["acoustic"] = acoustic
        except Exception as exc:  # noqa: BLE001
            marked = self._mark_failed(
                ctx,
                turn_id,
                consent,
                code=TurnFailureCode.ASR_UNRECOGNIZED,
                detail=f"语音转写异常: {type(exc).__name__}",
            )
            if not marked:
                return JobResult.failure(
                    "turn_already_confirmed",
                    "该轮次已确认或不再处于待转写状态",
                    retryable=False,
                )
            return JobResult.failure(
                "asr_internal_error",
                f"{type(exc).__name__}: {exc}",
                retryable=False,
            )

        now = self._clock.now()
        with self._session_factory() as session:
            turn, training = lock_job_turn(session, ctx, turn_id)
            require_writeback_consent(session, training, consent)
            if not self._is_turn_transcribable(session, turn):
                return JobResult.failure(
                    "turn_already_confirmed",
                    "该轮次已确认或不再处于待转写状态",
                    retryable=False,
                )
            session.add(
                Utterance(
                    session_id=turn.session_id,
                    turn_id=turn_id,
                    speaker=UtteranceSpeaker.STUDENT,
                    utterance_key=f"draft-{turn.ordinal:02d}",
                    ordinal=turn.ordinal,
                    kind=UtteranceKind.ASR_DRAFT,
                    source=UtteranceSource.ASR_DRAFT,
                    text=text,
                    text_digest=text_digest(text),
                    segments=_segments_payload(text),
                    quality=draft_quality,
                )
            )
            session.execute(
                update(Turn)
                .where(Turn.id == turn_id)
                .values(
                    state=TurnState.TRANSCRIPT_REVIEW.value,
                    failure_code=None,
                    failure_detail=None,
                    updated_at=now,
                )
            )
            session.execute(
                update(AudioStaging)
                .where(AudioStaging.turn_id == turn_id)
                .values(
                    status=AudioStagingStatus.PROCESSED.value,
                    ttl_expires_at=now,
                    updated_at=now,
                )
            )
            ctx.queue.enqueue(
                session,
                EnqueueRequest(
                    job_type="maintenance.purge_audio",
                    logical_key=f"audio:{audio_id}",
                    payload={"audioId": str(audio_id), "turnId": str(turn_id)},
                    target_kind="training_session",
                    target_id=training.id,
                ),
            )
            session.commit()
        return JobResult.success(
            {
                "turnId": str(turn_id),
                "state": TurnState.TRANSCRIPT_REVIEW.value,
                "modelId": result.model_id,
            }
        )

    @staticmethod
    def _is_turn_transcribable(session: Session, turn: Turn) -> bool:
        if turn.state not in (TurnState.ASR_PENDING.value, TurnState.FAILED.value):
            return False
        stmt = select(Utterance.id).where(
            Utterance.turn_id == turn.id,
            Utterance.kind == UtteranceKind.STUDENT_CONFIRMED.value,
        )
        if turn.state == TurnState.ASR_PENDING.value:
            stmt = stmt.where(
                Utterance.source.in_(
                    (
                        UtteranceSource.ASR_CORRECTED.value,
                        UtteranceSource.ASR_CONFIRMED.value,
                        UtteranceSource.TYPED_RECOVERY.value,
                    )
                )
            )
        confirmed = session.execute(stmt).scalar_one_or_none()
        return confirmed is None

    def _mark_failed(
        self,
        ctx: JobContext,
        turn_id: uuid.UUID,
        consent: DispatchConsent | None,
        exc: ProviderError | None = None,
        *,
        code: TurnFailureCode | None = None,
        detail: str = "",
    ) -> bool:
        failure_code = code or (exc.failure_code if exc is not None else None)
        if failure_code is None:
            if exc is not None and not exc.retryable:
                failure_code = TurnFailureCode.ASR_UNRECOGNIZED
            else:
                failure_code = TurnFailureCode.ASR_TIMEOUT
        elif failure_code == TurnFailureCode.PROVIDER_TIMEOUT:
            failure_code = TurnFailureCode.ASR_TIMEOUT
        now = self._clock.now()
        with self._session_factory() as session:
            turn, training = lock_job_turn(session, ctx, turn_id)
            require_writeback_consent(session, training, consent)
            if not self._is_turn_transcribable(session, turn):
                return False
            session.execute(
                update(Turn)
                .where(Turn.id == turn_id)
                .values(
                    state=TurnState.FAILED.value,
                    failure_code=failure_code.value,
                    failure_detail=(detail or str(exc or ""))[:300],
                    updated_at=now,
                )
            )
            if exc is None or not exc.retryable or ctx.job.attempts >= ctx.job.max_attempts:
                session.execute(
                    update(AudioStaging)
                    .where(
                        AudioStaging.turn_id == turn_id,
                        AudioStaging.status != AudioStagingStatus.PURGED.value,
                    )
                    .values(
                        ttl_expires_at=now,
                        updated_at=now,
                    )
                )
                ctx.queue.enqueue(
                    session,
                    EnqueueRequest(
                        job_type="maintenance.purge_audio",
                        logical_key=f"turn:{turn_id}",
                        payload={"turnId": str(turn_id)},
                        target_kind="training_session",
                        target_id=training.id,
                    ),
                )
            session.commit()
            return True


# ---------------------------------------------------------------------------
# 评审
# ---------------------------------------------------------------------------


class JudgeScoreHandler:
    """``assessment.judge_score``：独立评审冻结作答，校验证据并落采样槽位。"""

    job_type = "assessment.judge_score"

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        judge: JudgeProvider | None = None,
        *,
        resolver: ProviderResolver | None = None,
        clock: Clock | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._judge = judge
        self._resolver = resolver
        self._clock = clock or Clock()

    def __call__(self, ctx: JobContext) -> JobResult:
        payload = dict(ctx.job.payload)
        snapshot_id = uuid.UUID(str(payload["snapshotId"]))
        slot = str(payload.get("slot") or "primary")
        kind = SampleKind(str(payload.get("kind") or {
            "primary": "primary", "resample": "resample", "adjudicate": "additional_review"
        }.get(slot, "primary")))

        with self._session_factory() as session:
            snapshot = session.get(AssessmentSnapshot, snapshot_id)
            if snapshot is None:
                return JobResult.failure("snapshot_missing", "快照不存在", retryable=False)
            training = lock_job_training(
                session, ctx, snapshot.session_id,
                states=(SessionState.SUBMITTED.value, SessionState.REPORT_READY.value,
                        SessionState.SCORE_FAILED.value),
            )
            # 评分失败已提交但 queue.fail 前退出。让队列终结本租约并取消同组，
            # 不再派发请求。调用后的写回仍只接受 SUBMITTED。
            if training.state == SessionState.SCORE_FAILED:
                return JobResult.failure("score_failed", retryable=False)
            if training.state == SessionState.REPORT_READY:
                return JobResult.success({"skipped": "report_already_published"})
            pack = release_pack_from_db(session, snapshot.release_id)
            # 提交后的配置不能随发布记录漂移，更不能从真实供应商漂成 mock 绕过同意。
            if not review_protocol_supported(snapshot.provider_profile):
                return JobResult.failure("review_protocol_changed", REVIEW_PROTOCOL_CHANGED, retryable=False)
            if not is_snapshot_profile_valid(snapshot.provider_profile, pack.provider_profile):
                return JobResult.failure(
                    "provider_profile_mismatch",
                    "供应商配置与提交快照不一致，已停止评分；不会自动切换模型。",
                    retryable=False,
                )
            samples = load_samples(session, snapshot.id)
            try:
                release_content_digest = require_evaluation_content(
                    pack, samples,
                    frozen_digest=snapshot.release_content_digest,
                )
            except EvaluationError as exc:
                return JobResult.failure("release_content_mismatch", str(exc), retryable=False)
            # 采样与报告入队同事务，但作业确认在另一个事务。若其间退出，
            # 过期作业只补确认，不能重新派发已经落库的模型请求。
            if slot in samples and samples[slot].status == SampleStatus.SUCCEEDED:
                maybe_enqueue_report(session, ctx.queue, snapshot=snapshot, training=training)
                session.commit()
                return JobResult.success({"skipped": "sample_already_saved", "slot": slot})
            provider_profile = deepcopy(snapshot.provider_profile)
            if self._resolver is not None:
                try:
                    provider_name, judge_provider, judge_cfg = self._resolver.resolve_judge(
                        session,
                        principal_id=training.principal_id,
                        pack=pack,
                        profile=provider_profile,
                    )
                except ProviderProfileDriftError as exc:
                    return JobResult.failure(
                        "provider_profile_mismatch", str(exc), retryable=False
                    )
                except ProviderError as exc:
                    return JobResult.failure(
                        exc.kind.value, exc.detail or str(exc), retryable=exc.retryable
                    )
            else:
                if self._judge is None:
                    raise RuntimeError("JudgeScoreHandler 需要 judge 或 resolver")
                judge_cfg = dict((provider_profile or {}).get("judge") or pack.judge_config)
                provider_name = str(judge_cfg.get("provider", "mock"))
                judge_provider = self._judge
            consent = require_dispatch_consent(session, training, provider_name)
            answers = confirmed_answers(session, snapshot.session_id)
            request = build_judge_request(
                pack,
                snapshot_id=str(snapshot.id),
                answers=answers,
                request_key=_request_key(ctx.job_type, ctx.job.logical_key, ctx.job.generation),
                approved_reference_facts=hidden_reference_texts(pack),
                judge_config=judge_cfg,
                controlled_mode=bool(training.controlled_mode),
            )

        try:
            output = judge_provider.review(request)
            # 先绑定本次冻结调用身份，再验证证据；不信任供应商自报的其他模型/快照。
            if (
                output.snapshot_id != request.snapshot_id
                or output.scenario_stable_key != request.scenario_stable_key
                or output.request_key != request.request_key
                or output.judge != request.judge
                or output.issued_criteria != request.issued_criteria
            ):
                raise ProviderInvalidOutput("评审响应与本次冻结请求身份不一致。")
        except ProviderError as exc:
            rejection = self._record_sample_failure(
                ctx, snapshot_id, slot, kind, request, exc.kind.value, exc.detail or str(exc),
                consent=consent,
                provider_profile=provider_profile,
                release_content_digest=release_content_digest,
                terminal=not exc.retryable or ctx.job.attempts >= ctx.job.max_attempts,
            )
            if rejection is not None:
                return rejection
            return JobResult.failure(
                exc.kind.value, exc.detail or str(exc), retryable=exc.retryable
            )

        raw = output.as_dict()
        verification = verify_judge_criteria(
            list(raw.get("criteria") or []),
            answers=answer_index(answers),
            issued_criteria=request.issued_criteria,
            max_quote_code_points=request.max_quote_code_points,
        )
        # 供应商**自报**的拒收（mock 的故障注入、真实模型的越权输出）与服务端
        # 校验拒收合并后一起落库：两者都只用于质量监测，不进报告
        # （contracts/schemas/judge-output.schema.json 的 rejected 说明）。
        provider_rejected = _normalize_provider_rejections(raw.get("rejected"))
        rejected_payload = [
            _rejected_as_dict(item) for item in verification.rejected
        ] + provider_rejected

        now = self._clock.now()
        with self._session_factory() as session:
            snapshot = session.get(AssessmentSnapshot, snapshot_id)
            if snapshot is None:
                return JobResult.success({"skipped": "snapshot_deleted"})
            training = lock_job_training(
                session, ctx, snapshot.session_id, states=(SessionState.SUBMITTED.value,)
            )
            require_writeback_consent(session, training, consent)
            rejection = self._identity_writeback_rejection(
                session, snapshot, provider_profile, release_content_digest
            )
            if rejection is not None:
                return rejection
            sample = session.execute(
                select(AssessmentSample).where(
                    AssessmentSample.snapshot_id == snapshot_id,
                    AssessmentSample.slot == slot,
                )
            ).scalar_one_or_none()
            values = {
                "kind": kind,
                "judge_provider": output.judge.provider,
                "judge_model_id": output.judge.model_id,
                "judge_temperature": output.judge.temperature,
                "request_key": request.request_key,
                "raw_output": raw,
                "parsed": {
                    "accepted": [_accepted_as_dict(item) for item in verification.accepted],
                    "rejected": rejected_payload,
                    "providerProfileDigest": provider_profile_digest(provider_profile),
                    "releaseContentDigest": release_content_digest,
                },
                "accepted_count": len(verification.accepted),
                "rejected_count": len(rejected_payload),
                "usage": output.usage.as_dict(),
                "latency_ms": output.usage.latency_ms,
                "status": SampleStatus.SUCCEEDED.value,
                "error_code": None,
                "error_detail": None,
                "completed_at": now,
                "updated_at": now,
            }
            if sample is None:
                session.add(AssessmentSample(snapshot_id=snapshot_id, slot=slot, **values))
            else:
                for key, value in values.items():
                    setattr(sample, key, value)
            session.flush()
            maybe_enqueue_report(session, ctx.queue, snapshot=snapshot, training=training)
            session.commit()

        return JobResult.success(
            {
                "snapshotId": str(snapshot_id),
                "slot": slot,
                "accepted": len(verification.accepted),
                "rejected": len(rejected_payload),
                "modelId": output.judge.model_id,
            }
        )

    def _identity_writeback_rejection(
        self,
        session: Session,
        snapshot: AssessmentSnapshot,
        provider_profile: dict[str, Any],
        release_content_digest: str,
    ) -> JobResult | None:
        # 同时比较派发副本：快照与发布记录一起变化也不能接纳旧调用结果。
        pack = release_pack_from_db(session, snapshot.release_id)
        if not is_snapshot_profile_valid(
            snapshot.provider_profile,
            pack.provider_profile,
            dispatched_profile=provider_profile,
        ):
            return JobResult.failure(
                "provider_profile_mismatch",
                "供应商配置在评审期间发生变化，已丢弃晚到结果；不会自动重试或切换模型。",
                retryable=False,
            )
        if self._resolver is not None and provider_profile.get("source") == "byok":
            try:
                self._resolver.resolve_judge(
                    session,
                    principal_id=snapshot.principal_id,
                    pack=pack,
                    profile=provider_profile,
                )
            except ProviderProfileDriftError:
                return JobResult.failure(
                    "provider_profile_mismatch",
                    "BYOK 供应商配置在评审期间发生变化，已丢弃晚到结果；不会自动重试或切换模型。",
                    retryable=False,
                )
        try:
            require_evaluation_content(
                pack,
                load_samples(session, snapshot.id),
                frozen_digest=snapshot.release_content_digest,
                dispatched_digest=release_content_digest,
            )
        except EvaluationError as exc:
            return JobResult.failure("release_content_mismatch", str(exc), retryable=False)
        return None

    def _record_sample_failure(
        self,
        ctx: JobContext,
        snapshot_id: uuid.UUID,
        slot: str,
        kind: SampleKind,
        request,
        error_code: str,
        detail: str,
        *,
        consent: DispatchConsent | None,
        provider_profile: dict[str, Any],
        release_content_digest: str,
        terminal: bool,
    ) -> JobResult | None:
        now = self._clock.now()
        judge = request.judge
        with self._session_factory() as session:
            snapshot = session.get(AssessmentSnapshot, snapshot_id)
            if snapshot is None:
                return None
            training = lock_job_training(
                session, ctx, snapshot.session_id, states=(SessionState.SUBMITTED.value,)
            )
            require_writeback_consent(session, training, consent)
            rejection = self._identity_writeback_rejection(
                session, snapshot, provider_profile, release_content_digest
            )
            if rejection is not None:
                return rejection
            if terminal:
                mark_score_failed(training, now)
            sample = session.execute(
                select(AssessmentSample).where(
                    AssessmentSample.snapshot_id == snapshot_id,
                    AssessmentSample.slot == slot,
                )
            ).scalar_one_or_none()
            values = {
                "kind": kind,
                "judge_provider": judge.provider if judge else "mock",
                "judge_model_id": judge.model_id if judge else "",
                "judge_temperature": judge.temperature if judge else 0,
                "request_key": request.request_key,
                "parsed": {
                    "accepted": [],
                    "rejected": [],
                    "providerProfileDigest": provider_profile_digest(provider_profile),
                    "releaseContentDigest": release_content_digest,
                },
                "status": SampleStatus.FAILED.value,
                "error_code": error_code,
                "error_detail": detail[:300],
                "completed_at": now,
                "updated_at": now,
            }
            if sample is None:
                session.add(AssessmentSample(snapshot_id=snapshot_id, slot=slot, **values))
            else:
                for key, value in values.items():
                    setattr(sample, key, value)
            session.commit()
        return None


def _normalize_provider_rejections(items: object) -> list[dict[str, Any]]:
    """把供应商自报的 rejected 归一成与服务端拒收一致的形态。

    输入形如 ``{code, status, level, evidence, rejection: {reason, detail}}``
    （contracts/schemas/judge-output.schema.json 的 RejectedCriterion）；
    缺字段给安全默认值，绝不因为供应商少给一个字段就崩掉整个评分作业。
    """
    if not isinstance(items, list):
        return []
    result: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        rejection = item.get("rejection")
        rejection = rejection if isinstance(rejection, dict) else {}
        result.append(
            {
                "code": str(item.get("code") or ""),
                "status": str(item.get("status") or ""),
                "level": item.get("level"),
                "evidence": item.get("evidence") if isinstance(item.get("evidence"), list) else [],
                "rejection": {
                    "reason": str(rejection.get("reason") or "schema_invalid"),
                    "detail": str(rejection.get("detail") or "供应商未给出拒收详情"),
                },
            }
        )
    return result


def _accepted_as_dict(item) -> dict[str, Any]:
    return {
        "code": item.code,
        "status": item.status,
        "level": item.level,
        "evidence": [
            {
                "utteranceId": e.utterance_id,
                "segmentId": e.segment_id,
                "quote": e.quote,
                "startCp": e.start_cp,
                "endCp": e.end_cp,
                "textDigest": e.text_digest,
            }
            for e in item.evidence
        ],
        "finding": item.finding,
        "action": item.action,
        "example": item.example,
        "notObservedReason": item.not_observed_reason,
        "note": item.note,
    }


def _rejected_as_dict(item) -> dict[str, Any]:
    return {
        "code": item.code,
        "status": item.status,
        "level": item.level,
        "evidence": item.evidence,
        "rejection": {"reason": item.reason.value, "detail": item.detail},
    }


# ---------------------------------------------------------------------------
# 活跃数据清除
# ---------------------------------------------------------------------------


class PurgePrivacyHandler:
    job_type = "maintenance.purge_privacy"

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        clock: Clock | None = None,
        settings: Settings | None = None,
        audio_staging_dir: Path | None = None,
        credential_store: CredentialStore | None = None,
    ):
        self._session_factory = session_factory
        self._clock = clock or Clock()
        self._settings = settings
        self._audio_staging_dir = audio_staging_dir
        self._credential_store = credential_store

    def __call__(self, ctx: JobContext) -> JobResult:
        from career_sim.domain.models import Principal, PrivacyRequest
        from career_sim.usecases.privacy import (
            purge_account_data,
            purge_training_data,
            record_completion,
        )

        request_id = uuid.UUID(str(ctx.job.payload["requestId"]))
        staging_target: Settings | Path | None = (
            self._audio_staging_dir if self._audio_staging_dir is not None else self._settings
        )
        with self._session_factory() as session:
            request = session.get(PrivacyRequest, request_id)
            if request is None:
                return JobResult.failure("privacy_request_missing", retryable=False)
            principal = session.get(
                Principal, request.principal_id, with_for_update=True, populate_existing=True
            )
            training_rows = list(session.execute(
                select(TrainingSession).where(TrainingSession.principal_id == request.principal_id)
                .order_by(TrainingSession.id).with_for_update()
            ).scalars())
            request = session.get(PrivacyRequest, request_id, with_for_update=True, populate_existing=True)
            ctx.queue.guard_in_transaction(session, ctx.job_id, ctx.lease_token, generation=ctx.job.generation)
            if request is None:
                return JobResult.failure("privacy_request_missing", retryable=False)
            if request.status == "completed":
                return JobResult.success({"skipped": "already_purged"})
            if principal is None:
                return JobResult.failure("principal_missing", retryable=False)
            if request.kind == "account_deletion":
                if principal.disabled_at is None:
                    return JobResult.failure("principal_not_disabled", retryable=False)
                count = purge_account_data(
                    session,
                    principal,
                    settings=staging_target,
                    credential_store=self._credential_store,
                )
            elif request.kind == "session_deletion":
                requested = set((request.scope or {}).get("sessionIds", []))
                ids = [row.id for row in training_rows if str(row.id) in requested and row.deleted_at is not None]
                count = purge_training_data(session, ids, settings=staging_target)
                # 会话级旧幂等回执可能含已删除作答的副本，也需要清除。
                from sqlalchemy import delete, or_

                from career_sim.domain.models import IdempotencyRecord

                paths = [
                    IdempotencyRecord.path.startswith(path)
                    for session_id in requested for path in (
                        f"/sessions/{session_id}", f"/api/v1/sessions/{session_id}"
                    )
                ]
                session.execute(delete(IdempotencyRecord).where(
                    IdempotencyRecord.principal_id == principal.id,
                    or_(
                        *paths,
                        IdempotencyRecord.response_body["id"].as_string().in_(requested),
                        IdempotencyRecord.response_body["sessionId"].as_string().in_(requested),
                    ),
                ).execution_options(synchronize_session=False))
            else:
                return JobResult.failure("privacy_kind_unsupported", retryable=False)
            record_completion(session, request, now=self._clock.now(), count=count)
            session.commit()
        return JobResult.success({"requestId": str(request_id), "sessionsPurged": count})


# ---------------------------------------------------------------------------
# 音频清除
# ---------------------------------------------------------------------------


class PurgeAudioHandler:
    """``maintenance.purge_audio``：按 TTL 回收已处理/孤儿音频登记并删除物理暂存文件。"""

    job_type = "maintenance.purge_audio"

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        clock: Clock | None = None,
        settings: Settings | None = None,
        audio_staging_dir: Path | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock or Clock()
        self._staging_target: Settings | Path | None = (
            audio_staging_dir if audio_staging_dir is not None else settings
        )

    def __call__(self, ctx: JobContext) -> JobResult:
        payload = dict(ctx.job.payload)
        now = self._clock.now()
        with self._session_factory() as session:
            filters = [
                AudioStaging.status != AudioStagingStatus.PURGED.value,
                AudioStaging.ttl_expires_at <= now,
            ]
            if payload.get("audioId"):
                filters.append(AudioStaging.id == uuid.UUID(str(payload["audioId"])))
            if payload.get("turnId"):
                filters.append(AudioStaging.turn_id == uuid.UUID(str(payload["turnId"])))
            if payload.get("sessionId"):
                filters.append(AudioStaging.session_id == uuid.UUID(str(payload["sessionId"])))
            rows = session.execute(
                select(AudioStaging.id, AudioStaging.storage_key).where(*filters)
            ).all()
            if not rows:
                return JobResult.success({"purged": 0})
            for _audio_id, storage_key in rows:
                delete_audio(self._staging_target, storage_key)
            row_ids = [audio_id for audio_id, _ in rows]
            result = session.execute(
                update(AudioStaging)
                .where(AudioStaging.id.in_(row_ids))
                .values(
                    status=AudioStagingStatus.PURGED.value,
                    purged_at=now,
                    updated_at=now,
                )
            )
            session.commit()
            purged = int(cast("CursorResult[Any]", result).rowcount or 0)
        return JobResult.success({"purged": purged})


# ---------------------------------------------------------------------------
# 报告构建
# ---------------------------------------------------------------------------


class ReportBuildHandler:
    """``assessment.report_build``：稳定性裁决 → 规则聚合 → 原子发布报告。

    执行顺序（docs/ai-and-scoring.md §3.3–§3.5）：

    1. **先等技术重试**：主采样或复采样还是 ``pending`` 就退避重跑，
       不在供应商还在重试时判质量；
    2. 主采样彻底失败 → 作业终态失败，会话转 ``SCORE_FAILED``
       （始终无法解析输出不是 0 分）；
    3. 两次采样差超过容忍度 → 追加一次复评，由复评成功写回时重新安排报告；
    4. 聚合与写报告**同一个事务**，会话转 ``REPORT_READY``。
    """

    job_type = "assessment.report_build"

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        clock: Clock | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._clock = clock or Clock()

    def __call__(self, ctx: JobContext) -> JobResult:
        payload = dict(ctx.job.payload)
        snapshot_id = uuid.UUID(str(payload["snapshotId"]))

        with self._session_factory() as session:
            snapshot = session.get(AssessmentSnapshot, snapshot_id)
            if snapshot is None:
                return JobResult.failure(
                    "snapshot_missing", "快照不存在", retryable=False
                )
            # 只有本作业已提交失败、尚未执行 queue.fail 就退出时，才允许补确认。
            # 普通退避也会增加 attempts，不能据此放行其他作业导致的 SCORE_FAILED。
            training = lock_job_training(
                session, ctx, snapshot.session_id,
                states=(
                    (SessionState.SCORE_FAILED.value,)
                    if ctx.job.last_error_code == "score_failed"
                    else (SessionState.SUBMITTED.value, SessionState.REPORT_READY.value)
                ),
            )
            if training.state == SessionState.SCORE_FAILED:
                return JobResult.failure("score_failed", ctx.job.last_error_detail or "", retryable=False)
            if training.state == "REPORT_READY":
                # 已发布：刷新/重试不产生第二份报告（幂等）。
                return JobResult.success({"skipped": "report_already_published"})

            try:
                outcome = resolve_and_publish(
                    session, snapshot=snapshot, training=training, now=self._clock.now()
                )
            except EvaluationError as exc:
                session.rollback()
                training = lock_job_training(
                    session, ctx, snapshot.session_id, states=(SessionState.SUBMITTED.value,)
                )
                now = self._clock.now()
                mark_score_failed(training, now)
                # 上面的校验已锁定该租约，失败来源与会话状态必须同时提交。
                session.execute(
                    update(Job).where(Job.id == ctx.job_id).values(
                        last_error_code="score_failed", last_error_detail=str(exc)[:300], updated_at=now,
                    )
                )
                session.commit()
                return JobResult.failure("score_failed", str(exc), retryable=False)

            status = outcome.get("status")

            if status == "waiting":
                if outcome.get("reason") == "adjudication_pending":
                    # 兼容已退避的旧版任务。等复评成功后另行入队，避免耗尽报告重试次数。
                    return JobResult.success({"waitingFor": SLOT_ADJUDICATE})
                # 采样还没跑完：按退避重排，不判质量。
                session.commit()
                return JobResult.failure(
                    "samples_pending", str(outcome.get("reason") or ""), retryable=True
                )

            if status == "need_adjudication":
                ctx.queue.enqueue(
                    session,
                    EnqueueRequest(
                        job_type=JudgeScoreHandler.job_type,
                        logical_key=f"snapshot:{snapshot.id}:adjudicate",
                        payload={
                            "snapshotId": str(snapshot.id),
                            "sessionId": str(training.id),
                            "slot": SLOT_ADJUDICATE,
                        },
                        target_kind="training_session",
                        target_id=training.id,
                    ),
                )
                session.commit()
                return JobResult.success({"waitingFor": SLOT_ADJUDICATE})

            session.commit()
            result = {
                "snapshotId": str(snapshot.id),
                "sessionId": str(training.id),
                "quality": outcome.get("quality"),
                "reportId": str(outcome["payload"]["reportId"]),
            }
        return JobResult.success(result)


# ---------------------------------------------------------------------------
# 装配
# ---------------------------------------------------------------------------


def build_default_handlers(
    session_factory: sessionmaker[Session],
    providers: Any,
    *,
    resolver: ProviderResolver | None = None,
    clock: Clock | None = None,
    include_demo: bool = True,
    faults: Iterable[FaultSpec | str] | None = None,
    settings: Settings | None = None,
    audio_staging_dir: Path | None = None,
    credential_store: CredentialStore | None = None,
) -> dict[str, Any]:
    """按处理器类型装配默认集合。"""
    clock = clock or Clock()
    resolved_store = (
        credential_store
        if credential_store is not None
        else getattr(resolver, "credential_store", None)
    )
    handlers: dict[str, Any] = {
        ActorTurnHandler.job_type: ActorTurnHandler(
            session_factory, providers.actor, resolver=resolver, clock=clock
        ),
        AsrTranscribeHandler.job_type: AsrTranscribeHandler(
            session_factory, providers.asr, resolver=resolver, clock=clock, settings=settings
        ),
        JudgeScoreHandler.job_type: JudgeScoreHandler(
            session_factory, providers.judge, resolver=resolver, clock=clock
        ),
        ReportBuildHandler.job_type: ReportBuildHandler(session_factory, clock=clock),
        PurgeAudioHandler.job_type: PurgeAudioHandler(
            session_factory,
            clock=clock,
            settings=settings,
            audio_staging_dir=audio_staging_dir,
        ),
        PurgePrivacyHandler.job_type: PurgePrivacyHandler(
            session_factory,
            clock=clock,
            settings=settings,
            audio_staging_dir=audio_staging_dir,
            credential_store=resolved_store,
        ),
    }
    if include_demo:
        handlers[EchoHandler.job_type] = EchoHandler()
    return handlers


__all__ = [
    "ActorTurnHandler",
    "AsrTranscribeHandler",
    "EchoHandler",
    "JudgeScoreHandler",
    "PurgeAudioHandler",
    "PurgePrivacyHandler",
    "ReportBuildHandler",
    "build_default_handlers",
]
