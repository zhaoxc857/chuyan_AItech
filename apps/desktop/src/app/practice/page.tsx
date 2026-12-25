"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { announce } from "@/lib/announcer";
import { usePolling } from "@/hooks/usePolling";
import { ApiError, api } from "@/api/client";
import { useSettings } from "@/lib/settings";
import { ttsPlayer, useTtsPlayer } from "@/lib/tts-player";
import { errorGuidance, turnFailureText } from "@/utils/errors";
import { countCodePoints } from "@/lib/answer-counter";
import { formatDateTime } from "@/utils/time";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { AnswerComposer } from "@/components/domain/AnswerComposer";
import { ConsentGate } from "@/components/domain/ConsentGate";
import { VoiceTurnPanel } from "@/components/domain/VoiceTurnPanel";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Switch } from "@/components/ui/Choice";
import { Dialog } from "@/components/ui/Dialog";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { Notice } from "@/components/ui/Notice";
import { Skeleton, SkeletonGroup } from "@/components/ui/Skeleton";
import { Stepper } from "@/components/ui/Stepper";
import { LinkButton } from "@/components/ui/LinkButton";
import { TEXT_MAX_CODEPOINTS } from "@/constants";
import type {
  ConfirmSource,
  ConsentPurpose,
  Modality,
  SessionDetail,
  SessionState,
  StudyArm,
  StudyFormId,
  StudyTimepoint,
  TurnDetail,
  TurnSummary,
} from "@/types/models";

/** 终态：评分就绪 / 评分失败 / 已放弃——轮询到此即停（docs/domain-and-api.md §4）。 */
const TERMINAL_STATES = new Set<SessionState>(["REPORT_READY", "SCORE_FAILED", "ABANDONED"]);
const AWAITING_AUDIO_KEY_PREFIX = "cs_awaiting_audio_turn:";

function actorRetryPending(turn: TurnDetail): boolean {
  return turn.state === "FAILED" && turn.failure?.retryable === true &&
    turn.utterances.some((u) => u.role === "student" && u.confirmed);
}

function readAwaitingAudioTurnId(sessionId: string): string | null {
  try {
    if (typeof window === "undefined" || typeof window.sessionStorage === "undefined") return null;
    const value = window.sessionStorage.getItem(`${AWAITING_AUDIO_KEY_PREFIX}${sessionId}`);
    return value && value.trim() ? value : null;
  } catch {
    return null;
  }
}

function writeAwaitingAudioTurnId(sessionId: string, turnId: string | null): void {
  try {
    if (typeof window === "undefined" || typeof window.sessionStorage === "undefined") return;
    const key = `${AWAITING_AUDIO_KEY_PREFIX}${sessionId}`;
    if (turnId) window.sessionStorage.setItem(key, turnId);
    else window.sessionStorage.removeItem(key);
  } catch {
    // 隐私模式或无存储环境忽略持久化失败
  }
}

/** 契约错误体 → 一句完整中文（服务端 message 在前，可执行的下一步在后）。 */
function errorText(error: unknown): string {
  if (error instanceof ApiError) return `${error.message}${errorGuidance(error.code)}`;
  return "请重试；若持续失败，请保留页面信息联系平台管理员。";
}

function PracticeFallback(): React.JSX.Element {
  return (
    <div className="mx-auto max-w-content-answer">
      <SkeletonGroup rows={3}>
        <Skeleton className="h-6 w-1/2" />
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-2/3" />
      </SkeletonGroup>
    </div>
  );
}

export default function PracticePage(): React.JSX.Element {
  return (
    <AppShell
      header={
        <PageHeader
          title="作答练习"
          subtitle="Ctrl+Enter 提交本轮；全程可键盘完成"
          breadcrumb={[{ label: "任务库", href: "/catalog" }, { label: "作答练习" }]}
        />
      }
    >
      <Suspense fallback={<PracticeFallback />}>
        <PracticeRoute />
      </Suspense>
    </AppShell>
  );
}

function PracticeRoute(): React.JSX.Element {
  const params = useSearchParams();
  const sessionKey = params.get("session") ?? "__missing__";
  return <PracticeContent key={sessionKey} />;
}

function PracticeContent(): React.JSX.Element {
  const router = useRouter();
  const params = useSearchParams();
  const sessionId = params.get("session");
  const scenarioId = params.get("scenario");
  const releaseId = params.get("release");
  const modalityParam: Modality = params.get("modality") === "voice" ? "voice" : "text";
  const controlledParam = params.get("controlled") === "1";
  const armRaw = params.get("arm");
  const studyArmParam: StudyArm | undefined =
    armRaw === "intervention" || armRaw === "control" || armRaw === "unspecified" ? armRaw : undefined;
  const tpRaw = params.get("timepoint");
  const timepointParam: StudyTimepoint | undefined =
    tpRaw === "T0" || tpRaw === "T4" || tpRaw === "practice" ? tpRaw : undefined;
  const formRaw = params.get("form");
  const formIdParam: StudyFormId | undefined =
    formRaw === "form_a" || formRaw === "form_b" ? formRaw : undefined;

  const { ttsAutoPlay, setTtsAutoPlay } = useSettings();
  const tts = useTtsPlayer();
  const [session, setSession] = useState<SessionDetail | null>(null);
  const [answer, setAnswer] = useState("");
  const [answerError, setAnswerError] = useState<string | undefined>(undefined);
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState<unknown>(null);
  const [abandonOpen, setAbandonOpen] = useState(false);
  const [pendingTurnId, setPendingTurnId] = useState<string | null>(null);
  const [awaitingAudioTurnId, setAwaitingAudioTurnId] = useState<string | null>(null);
  const [lastDiscardedTurnId, setLastDiscardedTurnId] = useState<string | null>(null);
  const [turnDetail, setTurnDetail] = useState<TurnDetail | null>(null);
  const [phaseNotice, setPhaseNotice] = useState<string | null>(null);
  const [createError, setCreateError] = useState<unknown>(null);
  const [createNonce, setCreateNonce] = useState(0);
  const [sessionPollPaused, setSessionPollPaused] = useState(false);
  const [turnPollPaused, setTurnPollPaused] = useState(false);
  const [isVoiceRecording, setIsVoiceRecording] = useState(false);
  const [asrRequiresEgressConsent, setAsrRequiresEgressConsent] = useState<boolean | null>(null);
  const [asrModelMissing, setAsrModelMissing] = useState(false);
  const lastPhaseRef = useRef<string | null>(null);
  const lastStateRef = useRef<SessionState | null>(null);
  const initializedDraftKeyRef = useRef<string | null>(null);
  const hydratedTurnRef = useRef<string | null>(null);
  const dismissedTurnIdsRef = useRef<Set<string>>(new Set());
  const latestSessionRevisionRef = useRef<number>(0);
  const lastAutoPlayedKeyRef = useRef<string | null>(null);

  /* ---------------- 阶段名（播报与展示都不出现裸代码） ---------------- */

  const phaseName = useCallback(
    (target: SessionDetail | null, code: string): string =>
      target?.progress.phases.find((phase) => phase.code === code)?.name ?? code,
    [],
  );

  const phaseIndex = useCallback((target: SessionDetail | null, code: string): number => {
    const index = target?.progress.phases.findIndex((phase) => phase.code === code) ?? -1;
    return index < 0 ? 1 : index + 1;
  }, []);

  /* ---------------- 会话轮询（刷新后以服务端状态为准） ---------------- */

  const pollSession = useCallback(async (): Promise<SessionDetail | null> => {
    if (!sessionId || sessionId === "new") return null;
    return api.session(sessionId);
  }, [sessionId]);

  const sessionPolling = usePolling<SessionDetail | null>({
    fn: pollSession,
    isTerminal: (result) => result === null || TERMINAL_STATES.has(result.state),
    onResult: (result) => {
      if (!result) return;
      if (result.revision < latestSessionRevisionRef.current) return;
      latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, result.revision);
      setSession(result);
      setSessionPollPaused(false);

      // 阶段推进：只播「阶段变化」这一种中间态（design.md §6.3 允许清单），
      // 播报用阶段名与序号，不播 phaseCode 原值。
      if (lastPhaseRef.current !== null && lastPhaseRef.current !== result.phaseCode) {
        const message = `已进入第 ${phaseIndex(result, result.phaseCode)} 阶段：${phaseName(result, result.phaseCode)}`;
        setPhaseNotice(message);
        announce(message);
      }
      lastPhaseRef.current = result.phaseCode;

      // 评分终态：播报一次，之后不再重复（lastStateRef 已更新）。
      if (lastStateRef.current !== null && lastStateRef.current !== result.state) {
        if (result.state === "REPORT_READY") announce("评分已完成，报告已就绪");
        if (result.state === "SCORE_FAILED") announce("评分失败，可以原样重试，不会重新作答");
      }
      lastStateRef.current = result.state;

      const storedAwaitingId = readAwaitingAudioTurnId(result.sessionId);
      if (result.state !== "OPEN") {
        if (storedAwaitingId) writeAwaitingAudioTurnId(result.sessionId, null);
        if (awaitingAudioTurnId !== null) setAwaitingAudioTurnId(null);
        return;
      }

      const pendingTurn = result.progress.pendingTurn;
      // ASR 首次失败时允许立即文字补救。后台重试成功不增加会话版本，按同一轮的实际状态重新取草稿。
      if (
        pendingTurn?.state === "TRANSCRIPT_REVIEW" &&
        pendingTurn.turnId === pendingTurnId &&
        turnDetail?.turnId === pendingTurnId &&
        turnDetail.state === "FAILED" &&
        !turnPollPaused &&
        !dismissedTurnIdsRef.current.has(pendingTurn.turnId)
      ) {
        turnPolling.pollNow();
      }
      // 会话和轮次并行刷新，先到达的完成回执即解除当前轮次的等待。
      if (pendingTurnId && result.recentTurns.some(
        (turn) => turn.turnId === pendingTurnId && turn.state === "COMPLETE",
      )) {
        dismissedTurnIdsRef.current.add(pendingTurnId);
        hydratedTurnRef.current = pendingTurnId;
        initializedDraftKeyRef.current = null;
        setPendingTurnId(null);
        setTurnDetail(null);
        setTurnPollPaused(false);
      }
      if (storedAwaitingId) {
        if (
          pendingTurn?.turnId === storedAwaitingId &&
          pendingTurn.state === "ASR_PENDING" &&
          !dismissedTurnIdsRef.current.has(storedAwaitingId)
        ) {
          if (awaitingAudioTurnId !== storedAwaitingId) {
            setAwaitingAudioTurnId(storedAwaitingId);
          }
        } else {
          writeAwaitingAudioTurnId(result.sessionId, null);
          if (awaitingAudioTurnId === storedAwaitingId) {
            setAwaitingAudioTurnId(null);
          }
        }
      } else if (
        awaitingAudioTurnId !== null &&
        (pendingTurn?.turnId !== awaitingAudioTurnId || pendingTurn.state !== "ASR_PENDING")
      ) {
        setAwaitingAudioTurnId(null);
      }

      // 刷新恢复：仅在 OPEN 会话中从 progress.pendingTurn 或末尾 FAILED 轮次水合未决轮次。
      const activePending = pendingTurn?.turnId ?? null;
      const lastTurn = result.recentTurns[result.recentTurns.length - 1];
      const failedTurnId = !activePending && lastTurn?.state === "FAILED" ? lastTurn.turnId : null;
      const targetTurnId = activePending ?? failedTurnId;
      if (
        targetTurnId &&
        pendingTurnId === null &&
        hydratedTurnRef.current !== targetTurnId &&
        !dismissedTurnIdsRef.current.has(targetTurnId)
      ) {
        hydratedTurnRef.current = targetTurnId;
        setPendingTurnId(targetTurnId);
      }
    },
    onStop: (reason) => {
      if (reason === "error-limit") setSessionPollPaused(true);
    },
  });

  useEffect(() => {
    hydratedTurnRef.current = null;
    initializedDraftKeyRef.current = null;
    dismissedTurnIdsRef.current = new Set();
    latestSessionRevisionRef.current = 0;
    lastAutoPlayedKeyRef.current = null;
    ttsPlayer.stop();
    if (sessionId && sessionId !== "new") sessionPolling.start();
    return () => {
      sessionPolling.stop();
      ttsPlayer.stop();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 仅按 sessionId 变化启停
  }, [sessionId]);

  const needsVoiceCapabilities =
    (session?.state === "OPEN" && session.modality === "voice") ||
    (sessionId === "new" &&
      modalityParam === "voice" &&
      createError instanceof ApiError &&
      createError.code === "CONSENT_REQUIRED") ||
    (session?.modality === "voice" &&
      submitError instanceof ApiError &&
      submitError.code === "CONSENT_REQUIRED");

  useEffect(() => {
    if (!needsVoiceCapabilities) return;
    let cancelled = false;
    void api
      .modelConnectionCapabilities()
      .then((caps) => {
        if (!cancelled) {
          setAsrRequiresEgressConsent(caps.voice_capabilities.asr_requires_egress_consent);
          setAsrModelMissing(caps.voice_capabilities.active_asr_mode === "local" && !caps.voice_capabilities.local_asr_ready);
        }
      })
      .catch(() => {
        if (cancelled) return;
        const error = submitError ?? createError;
        const needsConsent = error instanceof ApiError && error.code === "CONSENT_REQUIRED" &&
          /语音(识别|转写).*外发/.test(error.message);
        setAsrRequiresEgressConsent(needsConsent ? true : null);
        setAsrModelMissing(false);
      });
    return () => {
      cancelled = true;
    };
  }, [needsVoiceCapabilities, createError, submitError]);

  /* ---------------- 轮次轮询 ---------------- */

  const pollTurn = useCallback(async (): Promise<TurnDetail | null> => {
    if (!sessionId || !pendingTurnId) return null;
    return api.turn(sessionId, pendingTurnId);
  }, [sessionId, pendingTurnId]);

  const turnPolling = usePolling<TurnDetail | null>({
    fn: pollTurn,
    isTerminal: (result) =>
      result === null ||
      result.state === "COMPLETE" ||
      (result.state === "FAILED" && !actorRetryPending(result)) ||
      result.state === "TRANSCRIPT_REVIEW" ||
      result.state === "DISCARDED",
    onResult: (result) => {
      if (!result || dismissedTurnIdsRef.current.has(result.turnId) ||
          result.revision < latestSessionRevisionRef.current) return;
      latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, result.revision);
      if (actorRetryPending(result)) {
        setTurnDetail({ ...result, state: "ROLE_PENDING" });
        setTurnPollPaused(false);
        return;
      }
      setTurnDetail(result);
      setTurnPollPaused(false);
      if (result.state !== "ASR_PENDING") {
        if (sessionId) writeAwaitingAudioTurnId(sessionId, null);
        setAwaitingAudioTurnId((prev) => (prev === result.turnId ? null : prev));
      }
      if (result.state === "TRANSCRIPT_REVIEW") {
        const draftKey = `${result.turnId}:review`;
        if (initializedDraftKeyRef.current !== draftKey) {
          const recovering = initializedDraftKeyRef.current === `${result.turnId}:failed`;
          initializedDraftKeyRef.current = draftKey;
          setAnswer((draft) => recovering && draft.trim() ? draft : result.asrDraft?.text ?? "");
          setAnswerError(undefined);
        }
        setSubmitError((error: unknown) => error instanceof ApiError &&
          (error.code === "TURN_NOT_CONFIRMABLE" || error.code === "STALE_REVISION") ? null : error);
        announce(`第 ${result.ordinal} 轮语音转写已完成，请核对后确认`);
        if (session?.revision !== result.revision) {
          sessionPolling.pollNow();
        }
      } else if (result.state === "FAILED") {
        const failedKey = `${result.turnId}:failed`;
        const canConfirmFailed = result.allowedActions.includes("confirm_turn");
        if (initializedDraftKeyRef.current !== failedKey) {
          initializedDraftKeyRef.current = failedKey;
          const confirmedStudent = result.utterances.find((u) => u.role === "student" && u.confirmed);
          if (confirmedStudent && canConfirmFailed) {
            setAnswer(confirmedStudent.text);
          }
          setAnswerError(undefined);
        }
        announce(
          canConfirmFailed
            ? `第 ${result.ordinal} 轮处理失败，可改用文字补救或放弃本轮`
            : `第 ${result.ordinal} 轮处理失败，请放弃本轮后重试`,
          "assertive",
        );
        sessionPolling.pollNow();
      } else if (result.state === "COMPLETE") {
        dismissedTurnIdsRef.current.add(result.turnId);
        hydratedTurnRef.current = result.turnId;
        setPendingTurnId(null);
        setTurnDetail(null);
        setAwaitingAudioTurnId(null);
        initializedDraftKeyRef.current = null;
        announce(`第 ${result.ordinal} 轮已完成，作答已固化`);
        // 轮次完成会改阶段与 revision，立刻拉一次最新会话
        sessionPolling.pollNow();
      } else if (result.state === "DISCARDED") {
        dismissedTurnIdsRef.current.add(result.turnId);
        setLastDiscardedTurnId(result.turnId);
        hydratedTurnRef.current = result.turnId;
        setPendingTurnId(null);
        setTurnDetail(null);
        setAwaitingAudioTurnId(null);
        initializedDraftKeyRef.current = null;
        setAnswer("");
        setAnswerError(undefined);
        announce(`第 ${result.ordinal} 轮已放弃`);
        sessionPolling.pollNow();
      }
    },
    onStop: (reason) => {
      if (reason === "error-limit") setTurnPollPaused(true);
    },
  });

  useEffect(() => {
    if (pendingTurnId && awaitingAudioTurnId !== pendingTurnId) turnPolling.start();
    return () => turnPolling.stop();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- 仅按 pendingTurnId 与 awaitingAudioTurnId 变化启停
  }, [pendingTurnId, awaitingAudioTurnId]);

  const completedTurnsList = session
    ? session.recentTurns.filter((turn) => turn.state === "COMPLETE" && Boolean(turn.roleReply?.text?.trim()))
    : [];
  const latestCompletedTurnId =
    completedTurnsList.length > 0 ? completedTurnsList[completedTurnsList.length - 1].turnId : null;
  const activeNonDiscardedCount = session
    ? session.recentTurns.filter((turn) => turn.state !== "DISCARDED").length
    : 0;

  useEffect(() => {
    if (!ttsAutoPlay || !session || session.state !== "OPEN" || pendingTurnId !== null || isVoiceRecording) {
      return;
    }
    if (activeNonDiscardedCount === 0) {
      if (!session.opening.roleText || lastAutoPlayedKeyRef.current === "opening") return;
      lastAutoPlayedKeyRef.current = "opening";
      void ttsPlayer.play(session.sessionId, { key: "opening", source: "opening" });
      return;
    }
    if (!latestCompletedTurnId) return;
    const targetKey = `turn:${latestCompletedTurnId}`;
    if (lastAutoPlayedKeyRef.current === targetKey) return;
    lastAutoPlayedKeyRef.current = targetKey;
    void ttsPlayer.play(session.sessionId, {
      key: targetKey,
      source: "turn",
      turnId: latestCompletedTurnId,
    });
  }, [
    ttsAutoPlay,
    session,
    activeNonDiscardedCount,
    latestCompletedTurnId,
    pendingTurnId,
    isVoiceRecording,
  ]);

  /* ---------------- 创建会话 ---------------- */

  // `session=new` 但 URL 里没有 scenario / release：这是「由 URL 派生的无效状态」，
  // 直接在渲染期判定，不写 state——没有参数时不猜默认 scenarioId 去撞 409。
  const missingCreateParams = sessionId === "new" && (!scenarioId || !releaseId);

  useEffect(() => {
    if (sessionId !== "new" || missingCreateParams) return;
    let cancelled = false;
    // 请求发起与结果处理都在异步回调里：同步 setState 会引发级联渲染
    // （react-hooks/set-state-in-effect），失败态只在 catch 里落一次。
    void (async () => {
      try {
        const created = await api.createSession(
          controlledParam
            ? {
                scenarioId: scenarioId as string,
                releaseId: releaseId as string,
                modality: modalityParam,
                controlledMode: true,
                ...(studyArmParam ? { studyArm: studyArmParam } : {}),
                ...(timepointParam ? { timepoint: timepointParam } : {}),
                ...(formIdParam ? { formId: formIdParam } : {}),
              }
            : {
                scenarioId: scenarioId as string,
                releaseId: releaseId as string,
                modality: modalityParam,
              },
        );
        if (cancelled) return;
        announce(
          `已创建练习会话，进入第 ${phaseIndex(created, created.phaseCode)} 阶段：${phaseName(created, created.phaseCode)}`,
        );
        router.replace(`/practice?session=${encodeURIComponent(created.sessionId)}`);
      } catch (cause) {
        if (cancelled) return;
        setCreateError(cause);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [
    sessionId,
    scenarioId,
    releaseId,
    modalityParam,
    controlledParam,
    studyArmParam,
    timepointParam,
    formIdParam,
    missingCreateParams,
    createNonce,
    router,
    phaseIndex,
    phaseName,
  ]);

  /* ---------------- 动作 ---------------- */

  const canCreateTurn = pendingTurnId === null && Boolean(session &&
    session.progress.completedTurns < session.progress.maxCompletedTurns &&
    session.allowedActions.includes("create_turn"));
  const canSubmit = pendingTurnId === null && (session?.allowedActions.includes("submit") ?? false);

  const codepoints = countCodePoints(answer);
  const overLimit = codepoints > TEXT_MAX_CODEPOINTS;
  const emptyDraft = !answer.trim();
  const turnBlocked = !canCreateTurn || submitting || emptyDraft || overLimit;

  function onSubmitTurn(): void {
    if (!session || submitting || !canCreateTurn) return;
    if (emptyDraft) {
      setAnswerError("请输入作答内容，不能只输入空白字符。");
      return;
    }
    if (overLimit) {
      setAnswerError(`作答需为 1–${TEXT_MAX_CODEPOINTS} 码点，当前 ${codepoints}。`);
      return;
    }
    setAnswerError(undefined);
    setSubmitting(true);
    setSubmitError(null);
    api
      .createTurn(session.sessionId, session.revision, { modality: "text", text: answer })
      .then((accepted) => {
        // 只清除本次已受理的草稿，完成通知晚到时不得再操作输入框。
        setAnswer((draft) => draft === answer ? "" : draft);
        const nextRevision = accepted.revision ?? session.revision + 1;
        latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, nextRevision);
        setSession((current) =>
          current && !current.recentTurns.some((turn) => turn.turnId === accepted.turnId && turn.state === "COMPLETE")
            ? {
                ...current, revision: Math.max(current.revision, nextRevision),
                allowedActions: current.allowedActions.filter((action) => action !== "create_turn" && action !== "submit"),
              }
            : current,
        );
        setPendingTurnId(accepted.turnId);
        setTurnDetail(null);
      })
      .catch((cause) => {
        setSubmitError(cause);
        if (cause instanceof ApiError && cause.code === "STALE_REVISION") {
          sessionPolling.pollNow();
        }
      })
      .finally(() => {
        setSubmitting(false);
      });
  }

  async function onUploadVoice(file: File | Blob, durationMs: number): Promise<boolean> {
    if (!session || submitting) return false;
    setAnswerError(undefined);
    setSubmitting(true);
    setSubmitError(null);
    try {
      let targetTurnId = awaitingAudioTurnId;
      let targetRevision = session.revision;
      if (!targetTurnId) {
        const accepted = await api.createTurn(session.sessionId, session.revision, { modality: "voice" });
        targetTurnId = accepted.turnId;
        targetRevision = accepted.revision ?? session.revision + 1;
        latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, targetRevision);
        setSession((current) =>
          current ? { ...current, revision: Math.max(current.revision, targetRevision) } : current,
        );
        writeAwaitingAudioTurnId(session.sessionId, targetTurnId);
        setAwaitingAudioTurnId(targetTurnId);
        setPendingTurnId(targetTurnId);
      }
      const uploaded = await api.uploadTurnAudio(session.sessionId, targetTurnId, targetRevision, file, durationMs);
      const nextRevision = uploaded.revision ?? targetRevision + 1;
      latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, nextRevision);
      setSession((current) =>
        current ? { ...current, revision: Math.max(current.revision, nextRevision) } : current,
      );
      writeAwaitingAudioTurnId(session.sessionId, null);
      setAwaitingAudioTurnId(null);
      setTurnDetail(null);
      announce("录音已上传，正在转写…");
      sessionPolling.pollNow();
      return true;
    } catch (cause) {
      setSubmitError(cause);
      if (cause instanceof ApiError && cause.code === "STALE_REVISION") {
        sessionPolling.pollNow();
      }
      return false;
    } finally {
      setSubmitting(false);
    }
  }

  async function onConfirmTurn(source: ConfirmSource, text: string): Promise<void> {
    if (!session || !turnDetail || submitting) return;
    const cp = countCodePoints(text);
    if (!text.trim() || cp > TEXT_MAX_CODEPOINTS) {
      setAnswerError(`作答需为 1–${TEXT_MAX_CODEPOINTS} 码点，当前 ${cp}。`);
      return;
    }
    setAnswerError(undefined);
    setSubmitting(true);
    setSubmitError(null);
    try {
      const accepted = await api.confirmTurn(session.sessionId, turnDetail.turnId, turnDetail.revision, { text, source });
      setAnswer((draft) => draft === text ? "" : draft);
      const nextRevision = accepted.revision ?? Math.max(session.revision, turnDetail.revision) + 1;
      latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, nextRevision);
      setSession((current) =>
        current ? { ...current, revision: Math.max(current.revision, nextRevision) } : current,
      );
      initializedDraftKeyRef.current = null;
      setTurnDetail((current) =>
        current ? { ...current, state: accepted.state, revision: accepted.revision ?? current.revision + 1 } : current,
      );
      announce("作答已确认，正在等待扮演回应");
      turnPolling.start();
      sessionPolling.pollNow();
    } catch (cause) {
      setSubmitError(cause);
      if (cause instanceof ApiError && (
        cause.code === "STALE_REVISION" ||
        (source === "typed_recovery" && cause.code === "TURN_NOT_CONFIRMABLE")
      )) {
        turnPolling.pollNow();
        sessionPolling.pollNow();
      }
    } finally {
      setSubmitting(false);
    }
  }

  async function onDiscardTurn(): Promise<void> {
    const targetTurnId = turnDetail?.turnId ?? awaitingAudioTurnId ?? pendingTurnId;
    if (!session || !targetTurnId || submitting) return;
    const targetRevision = Math.max(session.revision, turnDetail?.revision ?? 0);
    setSubmitting(true);
    setSubmitError(null);
    try {
      await api.discardTurn(session.sessionId, targetTurnId, targetRevision);
      const nextRevision = targetRevision + 1;
      dismissedTurnIdsRef.current.add(targetTurnId);
      setLastDiscardedTurnId(targetTurnId);
      hydratedTurnRef.current = targetTurnId;
      latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, nextRevision);
      writeAwaitingAudioTurnId(session.sessionId, null);
      setSession((current) =>
        current ? { ...current, revision: Math.max(current.revision, nextRevision) } : current,
      );
      setPendingTurnId(null);
      setTurnDetail(null);
      setAwaitingAudioTurnId(null);
      initializedDraftKeyRef.current = null;
      setAnswer("");
      setAnswerError(undefined);
      announce(turnDetail ? `第 ${turnDetail.ordinal} 轮已放弃` : "本轮已放弃");
      sessionPolling.pollNow();
    } catch (cause) {
      setSubmitError(cause);
      if (cause instanceof ApiError && cause.code === "STALE_REVISION") {
        turnPolling.pollNow();
        sessionPolling.pollNow();
      }
    } finally {
      setSubmitting(false);
    }
  }

  function onSubmitSession(): void {
    if (!session) return;
    setSubmitting(true);
    setSubmitError(null);
    api
      .submit(session.sessionId, session.revision)
      .then((accepted) => {
        latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, accepted.revision);
        setSession((current) => current ? { ...current, state: accepted.state, revision: accepted.revision } : current);
        setSessionPollPaused(false);
        announce("已提交封存，评分作业已创建");
        sessionPolling.start();
      })
      .catch((cause) => {
        setSubmitError(cause);
        if (cause instanceof ApiError && cause.code === "STALE_REVISION") {
          sessionPolling.pollNow();
        }
      })
      .finally(() => {
        setSubmitting(false);
      });
  }

  function onRetryScore(): void {
    if (!session || submitting || !session.allowedActions.includes("retry_score")) return;
    setSubmitting(true);
    setSubmitError(null);
    api.retryScore(session.sessionId, session.revision)
      .then((accepted) => {
        latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, accepted.revision);
        setSession((current) => current ? { ...current, state: accepted.state, revision: accepted.revision } : current);
        setSessionPollPaused(false);
        announce("已重新排队评分");
        sessionPolling.start();
      })
      .catch((cause) => {
        setSubmitError(cause);
        if (cause instanceof ApiError && cause.code === "STALE_REVISION") {
          sessionPolling.pollNow();
        }
      })
      .finally(() => setSubmitting(false));
  }

  function onAbandon(): void {
    if (!session || submitting) return;
    setSubmitting(true);
    setSubmitError(null);
    setAbandonOpen(false);
    api
      .abandon(session.sessionId, session.revision)
      .then(() => {
        writeAwaitingAudioTurnId(session.sessionId, null);
        announce("已放弃本次练习，会话不再生成报告");
        router.push("/history");
      })
      .catch((cause) => {
        setSubmitError(cause);
        if (cause instanceof ApiError && cause.code === "STALE_REVISION") {
          sessionPolling.pollNow();
        }
      })
      .finally(() => {
        setSubmitting(false);
      });
  }

  /* ---------------- 渲染 ---------------- */

  if (!sessionId) {
    return (
      <div className="mx-auto max-w-content-answer">
        <Notice variant="warning" title="链接里缺少会话 ID">
          请从情境详情页开始练习；查询参数形式为{" "}
          <code className="cs-numeric">/practice?session=&lt;id&gt;</code>。
        </Notice>
        <div className="mt-6">
          <LinkButton href="/catalog" variant="primary">
            回到任务库
          </LinkButton>
        </div>
      </div>
    );
  }

  // `session=new` 表示「正在创建会话」：URL 尚未替换成真实会话 ID。
  const creating = sessionId === "new" && createError === null && !missingCreateParams;

  if (missingCreateParams) {
    return (
      <div className="mx-auto max-w-content-answer">
        <Notice variant="warning" title="链接里缺少任务或发布版本参数">
          请从情境详情页点「开始文字练习」或「开始语音练习」进入；查询参数形式为{" "}
          <code className="cs-numeric">/practice?session=&lt;id&gt;</code>。
        </Notice>
        <div className="mt-6">
          <LinkButton href="/catalog" variant="primary">
            回到任务库
          </LinkButton>
        </div>
      </div>
    );
  }

  if (creating) {
    return (
      <div className="mx-auto max-w-content-answer">
        <SkeletonGroup rows={3}>
          <Skeleton className="h-6 w-1/2" />
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-2/3" />
        </SkeletonGroup>
      </div>
    );
  }

  if (sessionId === "new" && createError) {
    const isConsentRequired = createError instanceof ApiError && createError.code === "CONSENT_REQUIRED";
    return (
      <div className="mx-auto max-w-content-answer">
        <ErrorAlert
          title="无法创建练习会话"
          onRetry={() => {
            // 保留查询参数重试：router.replace(pathname) 会丢掉 scenario/release，
            // 退化成「缺少任务参数」的死路。
            setCreateError(null);
            setCreateNonce((value) => value + 1);
          }}
        >
          {errorText(createError)}
        </ErrorAlert>
        {isConsentRequired ? (
          <ConsentGate
            className="mt-6"
            purposes={
              modalityParam === "voice" && asrRequiresEgressConsent
                ? ["training_notice", "text_egress", "voice_asr_egress"]
                : ["training_notice", "text_egress"]
            }
            onGranted={() => {
              setCreateError(null);
              setCreateNonce((value) => value + 1);
            }}
          />
        ) : null}
        <div className="mt-6">
          <LinkButton href="/catalog" variant="primary">
            回到任务库
          </LinkButton>
        </div>
      </div>
    );
  }

  if (!session && sessionPollPaused) {
    return (
      <div className="mx-auto max-w-content-answer">
        <ErrorAlert title="会话状态暂不可用" retryLabel="恢复自动刷新" onRetry={() => {
          setSessionPollPaused(false);
          sessionPolling.start();
        }}>
          连续连接失败，自动刷新已暂停。连接恢复后可继续查询，已提交的作答不会丢失。
        </ErrorAlert>
      </div>
    );
  }

  if (!session) {
    return (
      <div className="mx-auto max-w-content-answer">
        <SkeletonGroup rows={3}>
          <Skeleton className="h-6 w-1/2" />
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-2/3" />
        </SkeletonGroup>
      </div>
    );
  }

  const turns: TurnSummary[] = session.recentTurns.filter((turn) => turn.state !== "DISCARDED");
  const progress = session.progress;
  const steps = progress.phases.map((phase) => ({ key: phase.code, label: phase.name }));
  const activeIndex = progress.phases.findIndex((phase) => phase.status === "active");
  const currentStep = progress.completedTurns >= progress.maxCompletedTurns
    ? steps.length
    : activeIndex >= 0 ? activeIndex : progress.phases.findIndex((phase) => phase.code === session.phaseCode);
  const latestReply = turns.at(-1)?.roleReply?.text;
  const nextText = session.nextQuestion?.text;
  const retryAnswer = turnDetail?.state === "FAILED" && turnDetail.allowedActions.includes("confirm_turn")
    ? turnDetail.utterances.find((u) => u.role === "student" && u.confirmed)?.text
    : undefined;
  const remainingTurns = Math.max(0, progress.maxCompletedTurns - progress.completedTurns);
  const turnLimitReached = progress.completedTurns >= progress.maxCompletedTurns;
  const waitingTurn =
    pendingTurnId !== null &&
    awaitingAudioTurnId !== pendingTurnId &&
    (!turnDetail || turnDetail.state === "ASR_PENDING" || turnDetail.state === "ROLE_PENDING");
  const showVoicePanel =
    session.modality === "voice" ||
    awaitingAudioTurnId !== null ||
    turnDetail?.modality === "voice" ||
    turnDetail?.state === "TRANSCRIPT_REVIEW";
  const submitConsentPurposes: ConsentPurpose[] =
    session.modality === "voice" &&
    (asrRequiresEgressConsent || (session.consent?.missingPurposes ?? []).includes("voice_asr_egress"))
      ? ["training_notice", "text_egress", "voice_asr_egress"]
      : ["training_notice", "text_egress"];

  return (
    <div className="mx-auto max-w-content-answer">
      <Card
        className="mb-6"
        title={session.scenarioTitle}
        subtitle={`发布版本 ${session.releaseId}`}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            {session.controlledMode ? <Badge variant="neutral">受控施测模式</Badge> : null}
            <LinkButton
              href={`/scenario?id=${encodeURIComponent(session.scenarioStableKey)}`}
              variant="ghost"
              size="sm"
            >
              查看任务详情
            </LinkButton>
          </div>
        }
      >
        <Stepper steps={steps} current={currentStep} />
        <dl className="mt-4 flex flex-wrap gap-x-6 gap-y-2 text-help text-ink-soft">
          <div className="flex items-center gap-1">
            <dt>已完成轮次</dt>
            <dd className="cs-numeric m-0 text-left text-ink">
              {progress.completedTurns}/{progress.maxCompletedTurns}
            </dd>
          </div>
          <div className="flex items-center gap-1">
            <dt>当前阶段</dt>
            <dd className="m-0 text-left text-ink">{phaseName(session, session.phaseCode)}</dd>
          </div>
          <div className="flex items-center gap-1">
            <dt>会话状态</dt>
            <dd className="m-0 text-left text-ink">{session.state}</dd>
          </div>
          <div className="flex items-center gap-1">
            <dt>会话 ID</dt>
            <dd className="cs-numeric m-0 text-left text-ink">{session.sessionId}</dd>
          </div>
          {session.controlledMode && session.formId ? (
            <div className="flex items-center gap-1">
              <dt>等值卷</dt>
              <dd className="m-0 text-left text-ink">
                {session.formId === "form_a" ? "等值卷 A" : "等值卷 B"}
              </dd>
            </div>
          ) : null}
          {session.controlledMode && session.timepoint ? (
            <div className="flex items-center gap-1">
              <dt>施测时点</dt>
              <dd className="cs-numeric m-0 text-left text-ink">{session.timepoint}</dd>
            </div>
          ) : null}
        </dl>
        <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
          <Switch
            label="自动朗读角色台词"
            checked={ttsAutoPlay}
            onChange={setTtsAutoPlay}
            onText="自动朗读已开启"
            offText="自动朗读已关闭（默认手动播放）"
          />
        </div>
      </Card>

      {phaseNotice ? (
        <Notice variant="info" title="阶段已推进" className="mb-6">
          {phaseNotice}
        </Notice>
      ) : null}

      {turnLimitReached && session.state === "OPEN" ? (
        <Notice variant="warning" title="已达到轮次上限" className="mb-6">
          已完成 {progress.completedTurns}/{progress.maxCompletedTurns} 轮，不再接受新轮次；
          可以提交封存并评分，或放弃本次练习。
        </Notice>
      ) : null}

      {submitError ? (
        <div className="mb-6 space-y-4">
          <ErrorAlert onRetry={() => setSubmitError(null)}>
            {errorText(submitError)}
          </ErrorAlert>
          {submitError instanceof ApiError && submitError.code === "CONSENT_REQUIRED" ? (
            <ConsentGate
              purposes={submitConsentPurposes}
              onGranted={() => {
                setSubmitError(null);
                sessionPolling.pollNow();
              }}
            />
          ) : null}
        </div>
      ) : null}

      {sessionPollPaused || turnPollPaused ? (
        <ErrorAlert className="mb-6" title="自动刷新已暂停" retryLabel="恢复自动刷新" onRetry={() => {
          if (sessionPollPaused) sessionPolling.start();
          if (turnPollPaused && pendingTurnId) turnPolling.start();
          setSessionPollPaused(false);
          setTurnPollPaused(false);
        }}>
          连续连接失败，暂时无法获取最新状态。已提交的作答与评分进度仍保存在服务端，恢复连接后可继续查询。
        </ErrorAlert>
      ) : null}

      {waitingTurn ? (
        <Notice variant="info" title={`第 ${turnDetail?.ordinal ?? progress.completedTurns + 1} 轮正在处理`} className="mb-6">
          {turnDetail?.state === "ASR_PENDING"
            ? "正在上传并转写录音，页面会自动刷新；转写完成后会由你核对并确认文本。"
            : turnDetail?.failure?.retryable
              ? "角色回应暂未成功，系统正在自动重试。已保留原作答，无需重复提交。"
              : "正在等待扮演回应，页面会自动刷新。你可以先离开，稍后回来继续。短时断网不会丢作答。"}
        </Notice>
      ) : null}

      {tts.status === "error" && tts.errorMessage ? (
        <Notice
          variant="danger"
          assertive
          title="语音播报暂不可用"
          onDismiss={() => tts.stop()}
          className="mb-6"
        >
          {tts.errorMessage}
        </Notice>
      ) : null}

      <section aria-label="对话记录" className="space-y-4">
        {turns.length === 0 ? (
          <Card className="shadow-xs">
            <p className="text-help font-medium text-ink-soft">固定开场 · 角色</p>
            <p className="mt-1 text-body text-ink">{session.opening.roleText}</p>
            {session.opening.roleText ? (
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <Button
                  variant="secondary"
                  size="sm"
                  disabled={isVoiceRecording}
                  aria-busy={tts.activeKey === "opening" && tts.status === "loading" ? true : undefined}
                  onClick={() => tts.toggle(session.sessionId, { key: "opening", source: "opening" })}
                >
                  {tts.activeKey === "opening" && (tts.status === "loading" || tts.status === "playing")
                    ? "停止朗读"
                    : "朗读开场"}
                </Button>
                {tts.activeKey === "opening" && tts.status === "loading" ? (
                  <span role="status" className="text-help text-ink-soft">正在合成语音…</span>
                ) : null}
              </div>
            ) : null}
            {!session.controlledMode && session.opening.studentHint ? (
              <p className="mt-3 text-help text-ink-soft">提示：{session.opening.studentHint}</p>
            ) : null}
          </Card>
        ) : (
          turns.map((turn, index) => {
            const degraded = turn.roleMode === "script_fallback";
            const turnTtsKey = `turn:${turn.turnId}`;
            const turnTtsActive =
              tts.activeKey === turnTtsKey && (tts.status === "loading" || tts.status === "playing");
            const roleReplyText = turn.roleReply?.text?.trim() ? turn.roleReply.text : null;
            return (
              <Card key={turn.turnId} className="shadow-xs">
                {/* 头部行（design.md §4.9）：左徽标 + 阶段名，右时间（等宽） */}
                <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
                  <div className="flex flex-wrap items-center gap-2">
                    <Badge variant="neutral">第 {turn.ordinal} 轮</Badge>
                    <span className="text-help text-ink-soft">
                      {phaseName(session, turn.phaseCode)}
                    </span>
                    {degraded ? <Badge variant="warning">固定话术</Badge> : null}
                  </div>
                  <time
                    dateTime={turn.createdAt}
                    className="font-mono text-micro text-ink-faint"
                  >
                    {formatDateTime(turn.createdAt)}
                  </time>
                </div>
                {/* 当轮角色提问：sunken 底 + radius-md + sp-3，与学生作答区分权重 */}
                {turn.question && turn.question.text !== turns[index - 1]?.roleReply?.text ? (
                  <div className="rounded-md bg-sunken p-3">
                    <p className="text-help font-medium text-ink-soft">角色提问</p>
                    <p className="mt-1 text-body text-ink-soft">{turn.question.text}</p>
                  </div>
                ) : null}
                {turn.studentAnswer ? (
                  <p className="mt-3 text-body text-ink">{turn.studentAnswer.text}</p>
                ) : (
                  <p className="mt-3 text-help text-ink-faint">本轮尚未确认作答。</p>
                )}
                {turn.studentAnswer ? (
                  <p className="mt-3 font-mono text-micro text-ink-faint">
                    {turn.studentAnswer.utteranceId}
                  </p>
                ) : null}
                {/* 角色回复：仅展示已审定可见角色回复，并在旁提供朗读按钮（故障仍可阅读全文） */}
                {roleReplyText ? (
                  <div className="mt-3 rounded-md bg-sunken p-3">
                    <p className="text-help font-medium text-ink-soft">
                      角色回复{canCreateTurn && turns.at(-1)?.turnId === turn.turnId && roleReplyText === nextText
                        ? ` · 请回答第 ${progress.completedTurns + 1} 轮` : ""}
                    </p>
                    <p className="mt-1 text-body text-ink">{roleReplyText}</p>
                    {turn.state === "COMPLETE" ? (
                      <div className="mt-3 flex flex-wrap items-center gap-2">
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={isVoiceRecording}
                          aria-busy={tts.activeKey === turnTtsKey && tts.status === "loading" ? true : undefined}
                          onClick={() =>
                            tts.toggle(session.sessionId, {
                              key: turnTtsKey,
                              source: "turn",
                              turnId: turn.turnId,
                            })
                          }
                        >
                          {turnTtsActive ? "停止朗读" : "朗读回复"}
                        </Button>
                        {tts.activeKey === turnTtsKey && tts.status === "loading" ? (
                          <span role="status" className="text-help text-ink-soft">正在合成语音…</span>
                        ) : null}
                      </div>
                    ) : null}
                    {degraded ? (
                      <p className="mt-2 text-help text-ink-faint">
                        本轮为预审固定追问，不是模型实时生成；你的作答照常计入评分。
                      </p>
                    ) : null}
                  </div>
                ) : degraded ? (
                  <p className="mt-3 text-help text-ink-faint">
                    本轮为预审固定追问，不是模型实时生成；你的作答照常计入评分。
                  </p>
                ) : null}
              </Card>
            );
          })
        )}

        {pendingTurnId && turnDetail && !turns.some((turn) => turn.turnId === pendingTurnId) ? (
          <Card className="shadow-xs">
            <div className="mb-3 flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-2">
                <Badge variant="info">第 {turnDetail.ordinal} 轮</Badge>
                <span className="text-help text-ink-soft">
                  {phaseName(session, turnDetail.phaseCode)}
                </span>
                {turnDetail.roleMode === "script_fallback" ? (
                  <Badge variant="warning">固定话术</Badge>
                ) : null}
              </div>
              <span className="font-mono text-micro text-ink-faint">{turnDetail.state}</span>
            </div>
            {turnDetail.utterances.map((utterance) => (
              <div
                key={utterance.utteranceId}
                className={
                  utterance.role === "student"
                    ? "mt-2 text-body text-ink"
                    : "mt-2 rounded-md bg-sunken p-3 text-body text-ink-soft"
                }
              >
                {utterance.role === "student" ? null : (
                  <p className="text-help font-medium text-ink-soft">角色</p>
                )}
                <p className={utterance.role === "student" ? undefined : "mt-1"}>
                  {utterance.text}
                </p>
              </div>
            ))}
          </Card>
        ) : null}
      </section>

      {session.state === "OPEN" ? (
        <Card className="mt-6" title="本轮作答">
          {canCreateTurn && nextText && nextText !== latestReply &&
            (turns.length > 0 || nextText !== session.opening.roleText) ? (
            <p className="mb-4 rounded-md bg-sunken p-3 text-body text-ink">{nextText}</p>
          ) : null}
          {showVoicePanel && asrRequiresEgressConsent === null ? (
            <p role="status" className="mb-3 text-help text-ink-soft">语音处理方式尚未确认，请核实账号页的语音配置与授权。</p>
          ) : null}
          {showVoicePanel && asrModelMissing ? (
            <p role="status" className="mb-3 text-help text-ink-soft">
              首次转写需要联网准备本机识别模型，录音在本机处理。下载失败可重试或改用文字练习。
            </p>
          ) : null}
          {showVoicePanel && turnDetail?.state === "TRANSCRIPT_REVIEW" && turnDetail.asrDraft?.text &&
          turnDetail.asrDraft.text !== answer ? (
            <details className="mb-3 text-help text-ink-soft">
              <summary className="cursor-pointer">已保留编辑内容，查看原始转写</summary>
              <p className="mt-2 whitespace-pre-wrap break-words">{turnDetail.asrDraft.text}</p>
            </details>
          ) : null}
          {showVoicePanel ? (
            <VoiceTurnPanel
              key={`${session.sessionId}:${lastDiscardedTurnId ?? ""}`}
              canCreateTurn={canCreateTurn}
              canSubmit={canSubmit}
              turnLimitReached={turnLimitReached}
              remainingTurns={remainingTurns}
              nextOrdinal={turnDetail?.ordinal ?? progress.completedTurns + 1}
              pendingTurnId={pendingTurnId}
              awaitingAudioTurnId={awaitingAudioTurnId}
              turnDetail={turnDetail}
              draftText={answer}
              onDraftChange={(value) => {
                setAnswer(value);
                if (answerError) setAnswerError(undefined);
              }}
              draftError={answerError}
              submitting={submitting}
              onUploadVoice={onUploadVoice}
              onConfirmTurn={(source, text) => void onConfirmTurn(source, text)}
              onDiscardTurn={() => void onDiscardTurn()}
              onSubmitSession={onSubmitSession}
              onAbandonRequest={() => setAbandonOpen(true)}
              onBeforeRecordStart={() => ttsPlayer.stop()}
              onRecordingChange={setIsVoiceRecording}
            />
          ) : turnDetail?.state === "FAILED" ? (
            <div className="space-y-4">
              <Notice
                variant="danger"
                assertive
                title={turnFailureText(turnDetail.failure?.code ?? "") || "本轮处理失败"}
              >
                {retryAnswer
                  ? "原作答已保留。请确认训练与文本外发授权后，用原作答重试。"
                  : turnDetail.failure?.message ?? "本轮角色回应失败，请放弃本轮后重新作答。"}
              </Notice>
              <div className="flex flex-wrap items-center gap-3">
                {retryAnswer ? (
                  <Button variant="primary" disabled={submitting}
                    onClick={() => void onConfirmTurn("typed_recovery", retryAnswer)}>
                    用原作答重试
                  </Button>
                ) : null}
                <Button
                  variant="primary"
                  loading={submitting}
                  loadingLabel="正在放弃"
                  disabled={submitting || !turnDetail.allowedActions.includes("discard_turn")}
                  onClick={() => void onDiscardTurn()}
                >
                  放弃本轮
                </Button>
                <Button variant="ghost" disabled={submitting} onClick={() => setAbandonOpen(true)}>
                  放弃练习
                </Button>
              </div>
            </div>
          ) : (
            <>
              <AnswerComposer
                value={answer}
                onChange={(value) => {
                  setAnswer(value);
                  if (answerError) setAnswerError(undefined);
                }}
                onSubmit={onSubmitTurn}
                error={answerError ?? (emptyDraft && codepoints > 0 ? "不能只输入空白字符。" : undefined)}
                disabled={!canCreateTurn || submitting}
                help={
                  canCreateTurn
                    ? "写清你的判断与理由；报告中的证据会引用你在这里写下的原话。"
                    : "当前阶段不接受新轮次，请等待本轮完成或直接提交封存。"
                }
              />
              <div className="mt-5 flex flex-wrap items-center gap-3">
                <Button
                  variant="primary"
                  loading={submitting}
                  loadingLabel="提交中"
                  disabled={turnBlocked}
                  onClick={onSubmitTurn}
                >
                  提交本轮
                </Button>
                <Button variant="primary" disabled={!canSubmit || submitting} onClick={onSubmitSession}>
                  提交封存并评分
                </Button>
                <Button variant="ghost" onClick={() => setAbandonOpen(true)}>
                  放弃练习
                </Button>
              </div>
              <p className="mt-3 text-help text-ink-soft">
                {overLimit
                  ? `作答已超过 ${TEXT_MAX_CODEPOINTS} 码点上限，删减后才能提交本轮。`
                  : turnLimitReached
                    ? "已达到轮次上限，请提交封存并评分。"
                    : `还可以再写 ${remainingTurns} 轮；阶段结束后仍可提前提交封存。`}
              </p>
            </>
          )}
        </Card>
      ) : null}

      {session.state === "SUBMITTED" ? (
        /* 评分等待（design.md §5.5）：居中容器 + info 徽标 + 进度提示，不用全屏遮罩 */
        <div className="mx-auto max-w-[400px] px-6 py-12 text-center">
          <Badge variant="info">评分中</Badge>
          <h2 className="mt-4 text-h3 font-semibold text-ink">评分进行中</h2>
          <p className="mt-2 text-help text-ink-soft">
            作答快照已封存，评分作业已创建。页面会自动刷新，报告就绪后自动停止轮询并展示入口；
            刷新或关闭页面都不会丢失进度。
          </p>
          <p className="mt-2 text-help text-ink-faint">
            已完成 {progress.completedTurns}/{progress.maxCompletedTurns} 轮作答。
          </p>
        </div>
      ) : null}

      {session.state === "REPORT_READY" ? (
        <Card className="mt-6" title="报告就绪">
          <p className="text-body text-ink-soft">
            评分已完成。提交后锁定已完成作答与发布版本，评审只看冻结快照，看不到扮演模型的内部思考。
          </p>
          <div className="mt-5">
            <LinkButton href={`/report?session=${encodeURIComponent(session.sessionId)}`} variant="primary">
              查看诊断报告
            </LinkButton>
          </div>
        </Card>
      ) : null}

      {session.state === "SCORE_FAILED" ? (
        <Card className="mt-6" title="评分失败">
          <p className="text-body text-ink-soft">
            本次评分未能完成。你的作答已保留，可以重试同一快照，无需重新作答。
          </p>
          <div className="mt-5 flex flex-wrap items-center gap-3">
            <Button
              variant="primary"
              loading={submitting}
              loadingLabel="正在重试"
              disabled={!session.allowedActions.includes("retry_score")}
              onClick={onRetryScore}
            >
              重试评分
            </Button>
            <Button variant="ghost" onClick={() => setAbandonOpen(true)}>
              放弃练习
            </Button>
          </div>
        </Card>
      ) : null}

      {session.state === "ABANDONED" ? (
        <Card className="mt-6" title="练习已放弃">
          <p className="text-body text-ink-soft">
            放弃的练习不生成报告；本次会话不再接受新轮次。记录仍会出现在历史里，可随时删除。
          </p>
          <div className="mt-5">
            <LinkButton href="/history" variant="primary">
              查看历史
            </LinkButton>
          </div>
        </Card>
      ) : null}

      <Dialog
        open={abandonOpen}
        onClose={() => setAbandonOpen(false)}
        title="放弃这次练习？"
        variant="danger"
        initialFocusSelector='button[data-autofocus="cancel"]'
        footer={
          <>
            <Button variant="ghost" data-autofocus="cancel" onClick={() => setAbandonOpen(false)}>
              继续练习
            </Button>
            <Button variant="danger" loading={submitting} loadingLabel="放弃中" disabled={submitting} onClick={onAbandon}>
              确认放弃
            </Button>
          </>
        }
      >
        <p>
          放弃后本次会话不会生成报告，已确认的作答仍会按账号留存策略保留到删除为止。
          这个操作不可撤销。
        </p>
        <p className="mt-2">
          默认焦点放在「继续练习」上——破坏性确认需要你多按一次 Tab 才能到达确认按钮。
        </p>
      </Dialog>
    </div>
  );
}
