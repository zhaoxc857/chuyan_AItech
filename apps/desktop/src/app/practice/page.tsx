"use client";

import { Suspense, useCallback, useEffect, useRef, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { auth } from "@/stores/auth";
import { reportScope, trackReport } from "@/lib/report-notices";
import { announce } from "@/lib/announcer";
import { usePolling } from "@/hooks/usePolling";
import { ApiError, api, canManageModelConnection } from "@/api/client";
import { getSettings, useSettings } from "@/lib/settings";
import { canPreviewVoice } from "@/lib/voice-preview";
import { ttsPlayer, useTtsPlayer } from "@/lib/tts-player";
import { errorGuidance, turnFailureText } from "@/utils/errors";
import { countCodePoints, hasVisibleText } from "@/lib/answer-counter";
import { RolePortrait, roleProfile } from "@/components/domain/RolePortrait";
import { PracticeThread } from "@/components/domain/PracticeThread";
import { sessionEnding } from "@/lib/engagement";
import { ScoringWait } from "@/components/domain/ScoringWait";
import { TextPlanSummary, textPlanLabel } from "@/components/domain/TextPlanSummary";
import { modelIssueMessage } from "@/lib/actor-source";
import { ChatGPTUsage } from "@/components/domain/ChatGPTUsage";
import { IconFocus, IconBulb, IconProgress, IconSend } from "@/components/ui/icons";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { AnswerComposer } from "@/components/domain/AnswerComposer";
import { ConsentGate } from "@/components/domain/ConsentGate";
import { VoiceTurnPanel } from "@/components/domain/VoiceTurnPanel";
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
  TextPlan,
  TurnDetail,
  VoiceCapabilities,
} from "@/types/models";

/** 终态：评分就绪 / 评分失败 / 已放弃——轮询到此即停（docs/domain-and-api.md §4）。 */
const TERMINAL_STATES = new Set<SessionState>(["REPORT_READY", "SCORE_FAILED", "ABANDONED"]);
const AWAITING_AUDIO_KEY_PREFIX = "cs_awaiting_audio_turn:";

function reviewProtocolChanged(session: SessionDetail): boolean {
  return session.state === "SCORE_FAILED" && session.scoreIssue === "unsupported" &&
    !session.allowedActions.includes("retry_score");
}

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
    <AppShell className="practice-shell"
      header={
        <PageHeader
          title="作答练习"
          subtitle="从任务库开始练习，也可以在历史记录中继续上次的对话。"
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
  const routePlan = params.get("textPlan");
  const initialPlan = routePlan && /^[a-f0-9]{64}$/.test(routePlan) ? routePlan : null;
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

  const { mode, apiBaseUrl, ttsAutoPlay, setTtsAutoPlay } = useSettings();
  const tts = useTtsPlayer();
  const [session, setSession] = useState<SessionDetail | null>(null);
  useEffect(() => {
    const owner = auth.getPrincipal()?.id;
    if (owner && session) trackReport(reportScope(owner, mode, apiBaseUrl), session);
  }, [session, mode, apiBaseUrl]);
  const [answer, setAnswer] = useState("");
  const [answerError, setAnswerError] = useState<string | undefined>(undefined);
  const [submitting, setSubmitting] = useState(false);
  const [ending, setEnding] = useState(false);
  const [submitError, setSubmitError] = useState<unknown>(null);
  const [focused, setFocused] = useState(false);
  const [infoOpen, setInfoOpen] = useState(false);
  const [acceptedText, setAcceptedText] = useState<{ id: string; text: string } | null>(null);
  const [providerHint, setProviderHint] = useState<{ label: string; usesPlan: boolean }>();
  // undefined 表示正在读取，null 表示本机服务未能提供可信的选择。
  const [textPlan, setTextPlan] = useState<TextPlan | null>();
  const [acceptedPlanId, setAcceptedPlanId] = useState<string | null>(initialPlan);
  const [planRefresh, setPlanRefresh] = useState(0);
  const localText = mode === "live" && apiBaseUrl === "";
  const textPlanId = mode === "live" ? textPlan?.planId : undefined;
  const planBlocked = (localText || !!textPlanId) && (!textPlanId || textPlanId !== acceptedPlanId);

  const [abandonOpen, setAbandonOpen] = useState(false);
  const [finishDraftRevision, setFinishDraftRevision] = useState<number | null>(null);
  const [pendingTurnId, setPendingTurnId] = useState<string | null>(null);
  const [awaitingAudioTurnId, setAwaitingAudioTurnId] = useState<string | null>(null);
  const [lastDiscardedTurnId, setLastDiscardedTurnId] = useState<string | null>(null);
  const [turnDetail, setTurnDetail] = useState<TurnDetail | null>(null);
  const [phaseNotice, setPhaseNotice] = useState<string | null>(null);
  const [createError, setCreateError] = useState<unknown>(null);
  const [createNonce, setCreateNonce] = useState(0);
  const [sessionPollPaused, setSessionPollPaused] = useState(false);
  const [scoringRefreshFailed, setScoringRefreshFailed] = useState(false);
  const [turnPollPaused, setTurnPollPaused] = useState(false);
  const [isVoiceRecording, setIsVoiceRecording] = useState(false);
  const [pendingAudio, setPendingAudio] = useState(false);
  const [leaveHref, setLeaveHref] = useState<string | null>(null);
  const resumeEditing = useRef(false);
  const [asrRequiresEgressConsent, setAsrRequiresEgressConsent] = useState<boolean | null>(null);
  const [asrModelMissing, setAsrModelMissing] = useState(false);
  const [previewCaps, setPreviewCaps] = useState<VoiceCapabilities | null>(null);
  const lastPhaseRef = useRef<string | null>(null);
  const lastStateRef = useRef<SessionState | null>(null);
  const initializedDraftKeyRef = useRef<string | null>(null);
  const hydratedTurnRef = useRef<string | null>(null);
  const dismissedTurnIdsRef = useRef<Set<string>>(new Set());
  const latestSessionRevisionRef = useRef<number>(0);
  const activeRef = useRef(true);
  const writingRef = useRef(false);
  const finishAfterTurnRef = useRef<{ sessionId: string; turnId: string; completedTurns: number; textPlanId?: string } | null>(null);
  const lastAutoPlayedKeyRef = useRef<string | null>(null);

  function refreshPlan(requireConfirmation = false): void {
    if (requireConfirmation) setAcceptedPlanId("");
    setTextPlan(undefined);
    setPlanRefresh((previous) => previous + 1);
  }

  function handleTextFailure(cause: unknown): void {
    if (cause instanceof ApiError && cause.details?.some((item) => item.field === "textPlan")) {
      finishAfterTurnRef.current = null;
      setSubmitError(null);
      refreshPlan(true);
      announce("模型配置已变化。未发送，请核对后重新操作。", "assertive");
    } else setSubmitError(cause);
  }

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
    isTerminal: (result) => {
      if (!result) return true;
      // 用户已重试时，旧版本的终态也不能让新一轮查询停止。
      if (result.sessionId !== sessionId || result.revision < latestSessionRevisionRef.current) return false;
      return TERMINAL_STATES.has(result.state);
    },
    onError: () => {
      if (session?.state === "SUBMITTED") setScoringRefreshFailed(true);
    },
    onResult: (result) => {
      if (!result || !activeRef.current || result.sessionId !== sessionId) return;
      if (result.revision < latestSessionRevisionRef.current) return;
      latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, result.revision);
      setSession(result);
      setSessionPollPaused(false);
      setScoringRefreshFailed(false);

      // 阶段推进：只播「阶段变化」这一种中间态（design.md §6.3 允许清单），
      // 播报用阶段名与序号，不播 phaseCode 原值。
      if (result.state === "OPEN" && lastPhaseRef.current !== null && lastPhaseRef.current !== result.phaseCode) {
        const message = `已进入第 ${phaseIndex(result, result.phaseCode)} 阶段：${phaseName(result, result.phaseCode)}`;
        setPhaseNotice(message);
        announce(message);
      }
      lastPhaseRef.current = result.phaseCode;

      // 评分终态：播报一次，之后不再重复（lastStateRef 已更新）。
      if (lastStateRef.current !== null && lastStateRef.current !== result.state) {
        if (result.state === "REPORT_READY") announce("评分已完成，报告已就绪");
        if (result.state === "SCORE_FAILED") announce(reviewProtocolChanged(result)
          ? "原评审规则已变更，评分已停止，作答已保留。"
          : "评分失败，可以原样重试，不会重新作答");
      }
      lastStateRef.current = result.state;

      // 收场可能使同一份回执同时完成本轮、提交评分。先停止本轮等待，再处理会话状态。
      if (pendingTurnId && (result.state !== "OPEN" || result.recentTurns.some(
        (turn) => turn.turnId === pendingTurnId && turn.state === "COMPLETE",
      ))) {
        dismissedTurnIdsRef.current.add(pendingTurnId);
        hydratedTurnRef.current = pendingTurnId;
        initializedDraftKeyRef.current = null;
        setPendingTurnId(null);
        setTurnDetail(null);
        setTurnPollPaused(false);
      }
      const storedAwaitingId = readAwaitingAudioTurnId(result.sessionId);
      if (result.state !== "OPEN") {
        finishAfterTurnRef.current = null;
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
      // 轮次与会话回执可能乱序。只用含本次完整回答的会话快照交卷，且仅消费一次。
      const finish = finishAfterTurnRef.current;
      if (finish && finish.sessionId === result.sessionId && !writingRef.current) {
        if (activePending && activePending !== finish.turnId) {
          finishAfterTurnRef.current = null;
        } else if (!activePending && (result.progress.completedTurns >= finish.completedTurns ||
            (lastTurn?.turnId === finish.turnId && ["FAILED", "DISCARDED"].includes(lastTurn.state)))) {
          finishAfterTurnRef.current = null;
          if (finish.textPlanId === textPlanId && !planBlocked && result.progress.completedTurns === finish.completedTurns &&
              lastTurn?.turnId === finish.turnId && lastTurn.state === "COMPLETE") {
            submitSession(result);
          }
        }
      }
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
      if (reason === "error-limit") {
        finishAfterTurnRef.current = null;
        setSessionPollPaused(true);
      }
    },
  });

  useEffect(() => {
    activeRef.current = true;
    hydratedTurnRef.current = null;
    initializedDraftKeyRef.current = null;
    dismissedTurnIdsRef.current = new Set();
    latestSessionRevisionRef.current = 0;
    lastAutoPlayedKeyRef.current = null;
    ttsPlayer.stop();
    if (sessionId && sessionId !== "new") sessionPolling.start();
    return () => {
      activeRef.current = false;
      finishAfterTurnRef.current = null;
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

  const checkText = mode === "live" && session?.state === "OPEN";
  // 首次完整转写可能刚把本机模型准备好，下一轮再核实可用性。
  const completedVoiceTurns = session?.modality === "voice" ? session.progress.completedTurns : null;
  useEffect(() => {
    if (!needsVoiceCapabilities && !checkText) return;
    let cancelled = false;
    void api
      .modelConnectionCapabilities()
      .then((caps) => {
        if (!cancelled) {
          const sources = caps.textProviders;
          const plan = caps.textPlan;
          setTextPlan(plan ?? null);
          if (plan?.planId && plan.actor.provider === "mock" && plan.judge.provider === "mock") {
            // 从历史直接进入纯模拟练习时，没有外部接收方。
            setAcceptedPlanId((previous) => previous ?? plan.planId ?? null);
          }
          if (plan) {
            setProviderHint({
              usesPlan: plan.actor.provider === "chatgpt-plan" || plan.judge.provider === "chatgpt-plan",
              label: textPlanLabel(plan),
            });
          } else if (sources) {
            const names = { "chatgpt-plan": "ChatGPT 订阅", "openai-compatible": "兼容接口", mock: "本地模拟", unavailable: "未连接" };
            setProviderHint({
              usesPlan: sources.actor === "chatgpt-plan" || sources.judge === "chatgpt-plan",
              label: sources.actor === sources.judge
                ? names[sources.actor] + (sources.actor === "mock" ? " · 连接 AI" : " · 对话与评估")
                : "对话 " + names[sources.actor] + " · 评估 " + names[sources.judge],
            });
          } else setProviderHint(undefined);
          setAsrRequiresEgressConsent(caps.voice_capabilities.asr_requires_egress_consent);
          setAsrModelMissing(caps.voice_capabilities.active_asr_mode === "local" && !caps.voice_capabilities.local_asr_ready);
          setPreviewCaps(mode === "live" && apiBaseUrl === "" ? caps.voice_capabilities : null);
        }
      })
      .catch(() => {
        if (cancelled) return;
        setProviderHint(undefined);
        setTextPlan(null);
        setPreviewCaps(null);
        const error = submitError ?? createError;
        const needsConsent = error instanceof ApiError && error.code === "CONSENT_REQUIRED" &&
          /语音(识别|转写).*外发/.test(error.message);
        setAsrRequiresEgressConsent(needsConsent ? true : null);
        setAsrModelMissing(false);
      });
    return () => {
      cancelled = true;
    };
  }, [checkText, needsVoiceCapabilities, createError, submitError, mode, apiBaseUrl, completedVoiceTurns, planRefresh]);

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
      if (!result || !activeRef.current || result.sessionId !== sessionId ||
          (pendingTurnId && result.turnId !== pendingTurnId) ||
          dismissedTurnIdsRef.current.has(result.turnId) ||
          result.revision < latestSessionRevisionRef.current) return;
      latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, result.revision);
      if (actorRetryPending(result)) {
        setTurnDetail({ ...result, state: "ROLE_PENDING" });
        setTurnPollPaused(false);
        return;
      }
      if (finishAfterTurnRef.current?.turnId === result.turnId &&
          (result.state === "FAILED" || result.state === "DISCARDED")) {
        finishAfterTurnRef.current = null;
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
          setAnswer((draft) => recovering && hasVisibleText(draft) ? draft : result.asrDraft?.text ?? "");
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
            if (localText) refreshPlan();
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
      if (reason === "error-limit") {
        finishAfterTurnRef.current = null;
        setTurnPollPaused(true);
      }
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
        const selected = initialPlan ? `&textPlan=${initialPlan}` : "";
        router.replace(`/practice?session=${encodeURIComponent(created.sessionId)}${selected}`);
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
    initialPlan,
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
  const emptyDraft = !hasVisibleText(answer);
  const emptyDraftHint = "请输入至少一个可见字符。";
  const draftError = answerError ?? (emptyDraft && codepoints > 0 ? emptyDraftHint : undefined);
  const turnBlocked = !canCreateTurn || submitting || emptyDraft || overLimit || planBlocked;

  const unsentAudio = isVoiceRecording || pendingAudio;
  const protectDraft = session?.state === "OPEN" && (unsentAudio || !emptyDraft);
  useEffect(() => {
    if (!protectDraft || typeof document === "undefined" || typeof window === "undefined") return;
    // 练习区和侧栏都可以离开当前会话。只拦截当前窗口内的站内跳转。
    function checkLink(event: MouseEvent): void {
      if (event.defaultPrevented || event.button !== 0 || event.ctrlKey || event.metaKey ||
          event.altKey || event.shiftKey || !(event.target instanceof Element)) return;
      const link = event.target.closest<HTMLAnchorElement>("a[href]");
      if (!link || link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
      const url = new URL(link.href);
      if (url.origin !== location.origin || url.pathname.startsWith("//") ||
          (url.pathname === location.pathname && url.search === location.search && url.hash)) return;
      event.preventDefault();
      setInfoOpen(false);
      setLeaveHref(url.pathname + url.search + url.hash);
    }
    function checkUnload(event: BeforeUnloadEvent): void {
      event.preventDefault();
      event.returnValue = true;
    }
    document.addEventListener("click", checkLink, true);
    window.addEventListener("beforeunload", checkUnload);
    return () => {
      document.removeEventListener("click", checkLink, true);
      window.removeEventListener("beforeunload", checkUnload);
    };
  }, [protectDraft]);

  function continueEditing(): void {
    resumeEditing.current = true;
    setFinishDraftRevision(null);
    setLeaveHref(null);
  }

  // 弹窗关闭时会先将焦点归还触发按钮。仅在主动选择继续编辑时交还输入框。
  useEffect(() => {
    if (!resumeEditing.current || finishDraftRevision !== null || leaveHref !== null) return;
    resumeEditing.current = false;
    document.getElementById("answer")?.focus();
  }, [finishDraftRevision, leaveHref]);

  // 等待期间浏览器会让禁用的输入框失焦。只在用户没有移向其他控件时交还焦点。
  const returnToAnswer = useRef(false);
  useEffect(() => {
    if (!returnToAnswer.current || submitting || pendingTurnId || !session) return;
    if (session.state !== "OPEN") {
      returnToAnswer.current = false;
      return;
    }
    const done = session.progress.completedTurns >= session.progress.maxCompletedTurns;
    if (!canCreateTurn && !done) return;
    returnToAnswer.current = false;
    if (typeof document === "undefined" || document.activeElement !== document.body || abandonOpen || infoOpen) return;
    document.getElementById(done ? "finish-session" : "answer")?.focus({ preventScroll: true });
  }, [submitting, pendingTurnId, session, canCreateTurn, abandonOpen, infoOpen]);

  function onSubmitTurn(finishAfter = false): void {
    if (planBlocked || !session || !activeRef.current || writingRef.current || submitting || !canCreateTurn ||
        session.revision < latestSessionRevisionRef.current) return;
    if (emptyDraft) {
      setAnswerError(emptyDraftHint);
      return;
    }
    if (overLimit) {
      setAnswerError(`作答需为 1–${TEXT_MAX_CODEPOINTS} 码点，当前 ${codepoints}。`);
      return;
    }
    writingRef.current = true;
    setFinishDraftRevision(null);
    returnToAnswer.current = !finishAfter;
    setAnswerError(undefined);
    setSubmitting(true);
    setSubmitError(null);
    api
      .createTurn(session.sessionId, session.revision, { modality: "text", text: answer }, textPlanId)
      .then((accepted) => {
        if (!activeRef.current) return;
        if (accepted.sessionId !== session.sessionId) throw new Error("会话已变更，请刷新后确认作答。");
        if (finishAfter) {
          finishAfterTurnRef.current = {
            sessionId: session.sessionId, turnId: accepted.turnId,
            completedTurns: session.progress.completedTurns + 1, textPlanId,
          };
          announce("回答已发送，收到本轮回复后将结束练习。");
        }
        // 只清除本次已受理的草稿，完成通知晚到时不得再操作输入框。
        setAcceptedText({ id: accepted.turnId, text: answer });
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
        if (!activeRef.current) return;
        handleTextFailure(cause);
        if (cause instanceof ApiError && cause.code === "STALE_REVISION") {
          sessionPolling.pollNow();
        }
      })
      .finally(() => {
        writingRef.current = false;
        if (!activeRef.current) return;
        setSubmitting(false);
        if (finishAfterTurnRef.current) sessionPolling.pollNow();
      });
  }

  async function onUploadVoice(file: File | Blob, durationMs: number): Promise<boolean> {
    if (!session || !activeRef.current || submitting || writingRef.current) return false;
    writingRef.current = true;
    setAnswerError(undefined);
    setSubmitting(true);
    setSubmitError(null);
    try {
      let targetTurnId = awaitingAudioTurnId;
      let targetRevision = session.revision;
      if (!targetTurnId) {
        const accepted = await api.createTurn(session.sessionId, session.revision, { modality: "voice" });
        if (!activeRef.current || accepted.sessionId !== session.sessionId) return false;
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
      if (!activeRef.current) return false;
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
      writingRef.current = false;
      setSubmitting(false);
    }
  }

  async function onConfirmTurn(source: ConfirmSource, text: string): Promise<void> {
    if (planBlocked || !session || !activeRef.current || !turnDetail || submitting || writingRef.current) return;
    const cp = countCodePoints(text);
    if (!hasVisibleText(text)) {
      setAnswerError(emptyDraftHint);
      return;
    }
    if (cp > TEXT_MAX_CODEPOINTS) {
      setAnswerError(`作答需为 1–${TEXT_MAX_CODEPOINTS} 码点，当前 ${cp}。`);
      return;
    }
    writingRef.current = true;
    setAnswerError(undefined);
    setSubmitting(true);
    setSubmitError(null);
    try {
      const accepted = await api.confirmTurn(session.sessionId, turnDetail.turnId, turnDetail.revision, { text, source }, textPlanId);
      if (!activeRef.current) return;
      setAcceptedText({ id: turnDetail.turnId, text });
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
      handleTextFailure(cause);
      if (cause instanceof ApiError && (
        cause.code === "STALE_REVISION" ||
        (source === "typed_recovery" && cause.code === "TURN_NOT_CONFIRMABLE")
      )) {
        turnPolling.pollNow();
        sessionPolling.pollNow();
      }
    } finally {
      writingRef.current = false;
      setSubmitting(false);
    }
  }

  async function onDiscardTurn(): Promise<void> {
    const targetTurnId = turnDetail?.turnId ?? awaitingAudioTurnId ?? pendingTurnId;
    if (!session || !activeRef.current || !targetTurnId || submitting || writingRef.current) return;
    writingRef.current = true;
    finishAfterTurnRef.current = null;
    const targetRevision = Math.max(session.revision, turnDetail?.revision ?? 0);
    setSubmitting(true);
    setSubmitError(null);
    try {
      await api.discardTurn(session.sessionId, targetTurnId, targetRevision);
      if (!activeRef.current) return;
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
      writingRef.current = false;
      setSubmitting(false);
    }
  }

  function onSubmitSession(): void {
    if (planBlocked || !session || !canSubmit || submitting || writingRef.current) return;
    if (session.modality !== "voice" && !emptyDraft) {
      setFinishDraftRevision(session.revision);
      return;
    }
    submitSession(session);
  }

  function submitSession(snapshot: SessionDetail): void {
    if (planBlocked || !activeRef.current || writingRef.current || snapshot.sessionId !== sessionId ||
        snapshot.revision < latestSessionRevisionRef.current || snapshot.state !== "OPEN" ||
        snapshot.progress.pendingTurn || !snapshot.allowedActions.includes("submit")) return;
    writingRef.current = true;
    setFinishDraftRevision(null);
    setEnding(true);
    setSubmitting(true);
    setSubmitError(null);
    api
      .submit(snapshot.sessionId, snapshot.revision, textPlanId)
      .then((accepted) => {
        if (!activeRef.current || accepted.sessionId !== snapshot.sessionId ||
            accepted.revision < latestSessionRevisionRef.current) return;
        latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, accepted.revision);
        setSession((current) => current ? { ...current, state: accepted.state, revision: accepted.revision } : current);
        setSessionPollPaused(false);
        announce("已提交回答，正在评分");
        sessionPolling.start();
      })
      .catch((cause) => {
        if (!activeRef.current) return;
        handleTextFailure(cause);
        if (cause instanceof ApiError && cause.code === "STALE_REVISION") {
          sessionPolling.pollNow();
        }
      })
      .finally(() => {
        writingRef.current = false;
        setEnding(false);
        setSubmitting(false);
      });
  }

  function onRetryScore(): void {
    if (!session || !activeRef.current || submitting || writingRef.current ||
        session.state !== "SCORE_FAILED" || session.revision < latestSessionRevisionRef.current ||
        !session.allowedActions.includes("retry_score")) return;
    writingRef.current = true;
    setSubmitting(true);
    setSubmitError(null);
    api.retryScore(session.sessionId, session.revision)
      .then((accepted) => {
        if (!activeRef.current || accepted.sessionId !== session.sessionId ||
            accepted.revision < latestSessionRevisionRef.current) return;
        latestSessionRevisionRef.current = Math.max(latestSessionRevisionRef.current, accepted.revision);
        setSession((current) => current
          ? { ...current, state: accepted.state, revision: accepted.revision, scoringProgress: undefined, scoreIssue: undefined }
          : current);
        setSessionPollPaused(false);
        setScoringRefreshFailed(false);
        announce("已重新排队评分");
        sessionPolling.start();
      })
      .catch((cause) => {
        if (!activeRef.current || session.revision < latestSessionRevisionRef.current) return;
        setSubmitError(cause);
        if (cause instanceof ApiError && cause.code === "STALE_REVISION") {
          sessionPolling.pollNow();
        }
      })
      .finally(() => {
        writingRef.current = false;
        setSubmitting(false);
      });
  }

  function onAbandon(): void {
    if (!session || submitting || writingRef.current) return;
    finishAfterTurnRef.current = null;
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
        <Notice variant="info" title="请选择练习任务">
          选择一个情境，再决定用文字还是语音作答。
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
        <Notice variant="info" title="请选择练习任务">
          选择一个情境，再决定用文字还是语音作答。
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
        {!isConsentRequired && <ErrorAlert
          title="暂时无法开始练习"
          onRetry={() => {
            // 保留查询参数重试：router.replace(pathname) 会丢掉 scenario/release，
            // 退化成「缺少任务参数」的死路。
            setCreateError(null);
            setCreateNonce((value) => value + 1);
          }}
        >
          {errorText(createError)}
        </ErrorAlert>}
        {isConsentRequired ? (
          <ConsentGate
            className="cs-card rounded-xl border border-line p-6"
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

  const canConfigure = mode === "live" && auth.getPrincipal()?.kind === "account" && canManageModelConnection();
  const modelInfo = mode === "mock" ? "本地模拟" : providerHint?.label;
  const scoreIssue = modelIssueMessage(session.scoreIssue);
  const progress = session.progress;
  const steps = progress.phases.map((phase) => ({ key: phase.code, label: phase.name }));
  const activeIndex = progress.phases.findIndex((phase) => phase.status === "active");
  const currentStep = progress.completedTurns >= progress.maxCompletedTurns
    ? steps.length
    : activeIndex >= 0 ? activeIndex : progress.phases.findIndex((phase) => phase.code === session.phaseCode);
  const retryAnswer = turnDetail?.state === "FAILED" && turnDetail.allowedActions.includes("confirm_turn")
    ? turnDetail.utterances.find((u) => u.role === "student" && u.confirmed)?.text
    : undefined;
  const remainingTurns = Math.max(0, progress.maxCompletedTurns - progress.completedTurns);
  const turnLimitReached = progress.completedTurns >= progress.maxCompletedTurns;
  const waitingTurn =
    session.state === "OPEN" &&
    pendingTurnId !== null &&
    awaitingAudioTurnId !== pendingTurnId &&
    (!turnDetail || turnDetail.state === "ASR_PENDING" || turnDetail.state === "ROLE_PENDING");
  const showVoicePanel =
    session.modality === "voice" ||
    awaitingAudioTurnId !== null ||
    turnDetail?.modality === "voice" ||
    turnDetail?.state === "TRANSCRIPT_REVIEW";
  const previewAllowed = showVoicePanel && typeof window !== "undefined" &&
    canPreviewVoice(session, previewCaps, mode, apiBaseUrl, window.location?.origin ?? "");
  const submitConsentPurposes: ConsentPurpose[] =
    session.modality === "voice" &&
    (asrRequiresEgressConsent || (session.consent?.missingPurposes ?? []).includes("voice_asr_egress"))
      ? ["training_notice", "text_egress", "voice_asr_egress"]
      : ["training_notice", "text_egress"];

  const who = roleProfile(session.scenarioStableKey);
  const conversationEnd = sessionEnding(session);
  const activePhase = conversationEnd ? "对方已结束" : turnLimitReached ? "已完成" : phaseName(session, session.phaseCode);
  const progressPanel = (
    <div className="practice-info">
      <div className="practice-landscape" aria-hidden="true" />
      <div className="practice-info-body">
        <div className="flex items-center justify-between gap-2">
          <h2>练习进度</h2>
          <span className="progress-percent">{Math.round(progress.completedTurns * 100 / Math.max(1, progress.maxCompletedTurns))}%</span>
        </div>
        <progress className="chat-meter" value={progress.completedTurns} max={progress.maxCompletedTurns} aria-label="已完成轮次" />
        <dl className="chat-stats">
          <div><dt>已完成轮次</dt><dd>{progress.completedTurns}/{progress.maxCompletedTurns}</dd></div>
          <div><dt>当前阶段</dt><dd>{activePhase}</dd></div>
        </dl>
        <Stepper steps={steps} current={currentStep} className="chat-phases"/>
        {!session.controlledMode && session.opening.studentHint && progress.completedTurns === 0 ? (
          <div className="practice-tip">
            <h3><IconBulb size={18}/>开场提示</h3>
            <p>{session.opening.studentHint}</p>
          </div>
        ) : null}
        {session.controlledMode ? (
          <div className="practice-tip">
            <h3>受控施测模式</h3>
            <p>{[session.formId && (session.formId === "form_a" ? "等值卷 A" : "等值卷 B"), session.timepoint].filter(Boolean).join(" · ")}</p>
          </div>
        ) : null}
        <div className="practice-meta">
          <LinkButton href={`/scenario?id=${encodeURIComponent(session.scenarioStableKey)}`} variant="ghost" size="sm">查看任务详情</LinkButton>
          <details>
            <summary>练习信息</summary>
            <dl>
              <dt>会话 ID</dt><dd>{session.sessionId}</dd>
              <dt>发布版本</dt><dd>{session.releaseId}</dd>
            </dl>
          </details>
        </div>
        <p className="practice-ethics">练习反馈仅供自我提升，不用于招聘筛选或排名。</p>
      </div>
    </div>
  );

  return (
    <div className="practice-room" data-state={session.state} data-revision={session.revision} data-immersive={focused || undefined}>
      <div className="chat-glass">
        <div className="chat-header">
          <RolePortrait person={who.key}/>
          <div className="chat-title">
            <h1>{session.scenarioTitle}</h1>
            <p><span>{who.label}</span><span>{session.modality === "voice" ? "语音练习" : "文字练习"}</span>
              {session.controlledMode && <span>受控施测</span>}</p>
          </div>
          <Switch className="chat-auto" label="自动朗读角色台词" checked={ttsAutoPlay}
            onChange={setTtsAutoPlay} onText="自动朗读" offText="自动朗读" />
          <button type="button" className="chat-tool chat-progress-toggle" aria-label="查看练习进度" onClick={() => setInfoOpen(true)}>
            <IconProgress size={18}/>{progress.completedTurns}/{progress.maxCompletedTurns}
          </button>
          <button type="button" className="chat-tool chat-focus" aria-pressed={focused}
            aria-label={focused ? "退出专注" : "专注模式"} title={focused ? "退出专注模式" : "专注模式"} onClick={() => setFocused(value => !value)}>
            <IconFocus size={19}/><span>{focused ? "退出专注" : "专注模式"}</span>
          </button>
        </div>
        <PracticeThread session={session}
          pending={pendingTurnId && turnDetail?.turnId === pendingTurnId ? turnDetail : null}
          accepted={acceptedText?.id === pendingTurnId ? acceptedText : null}
          waiting={waitingTurn} recording={isVoiceRecording} tts={tts}>
          {phaseNotice && !turnLimitReached && session.state === "OPEN" && <p className="chat-phase-update">{phaseNotice}</p>}
          {conversationEnd && (
            <p className="chat-phase-update" role="status">
              第 {conversationEnd.turn} 轮再次出现人身攻击，{who.label}结束了对话。已确认的回答已自动提交评分。
            </p>
          )}
        </PracticeThread>
        <div className="chat-composer" data-mode={showVoicePanel ? "voice" : "text"}>
          {session.state === "OPEN" && <div className="chat-mode">
            <div className="flex min-w-0 flex-wrap items-center gap-x-2">
              {canConfigure ? (
                <a className="min-w-0 [overflow-wrap:anywhere]" href="/account#model-connections">{modelInfo ?? "对话与评估设置"}<span aria-hidden="true"> ↗</span></a>
              ) : (
                <span className="min-w-0 [overflow-wrap:anywhere]">{modelInfo?.replace(/ · 连接 AI$/, "") ?? "对话与评估"}</span>
              )}
              {mode === "live" && providerHint?.usesPlan && <ChatGPTUsage />}
            </div>
            <span>{turnLimitReached ? "已达到轮次上限" : `还可回答 ${remainingTurns} 轮`}</span>
          </div>}
          {session.state === "OPEN" && planBlocked && (
            <div className="mb-3 rounded-lg border border-line bg-surface p-3 text-help text-ink" role="status">
              {textPlan === undefined ? "正在核对对话和评审服务…" : (
                <>
                  <p className="mb-2 font-semibold">{!textPlanId
                    ? "模型连接暂不可用，请先检查账号设置。"
                    : acceptedPlanId === null ? "继续练习前，请确认本次使用的模型。"
                      : "对话或评审配置已变化，请重新确认。"}</p>
                  {textPlan && <TextPlanSummary plan={textPlan} />}
                  <p className="mt-2 text-ink-soft">确认只更新选择，不会自动发送作答。后续回复和评分可能产生用量。{!session.controlledMode && "若反复人身攻击导致对方结束对话，已确认的回答会自动提交评分。"}</p>
                  <div className="mt-2 flex flex-wrap gap-2">
                    {textPlanId && <Button size="sm" variant="primary" disabled={submitting}
                      onClick={() => { setAcceptedPlanId(textPlanId); announce("已确认模型，可继续作答或评分。"); }}>
                      确认使用以上模型
                    </Button>}
                    <Button size="sm" variant="secondary" disabled={submitting}
                      onClick={() => refreshPlan()}>重新读取模型</Button>
                  </div>
                </>
              )}
            </div>
          )}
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

          {session.state === "OPEN" ? (
            <div className="chat-input">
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
              {!session.controlledMode && canSubmit && !turnLimitReached && !submitting && (
                <p className="mb-2 text-help text-ink-soft">提前结束可能让部分能力缺少评估依据。</p>
              )}
              {showVoicePanel ? (
                <VoiceTurnPanel
                  key={`${session.sessionId}:${lastDiscardedTurnId ?? ""}`}
                  canCreateTurn={canCreateTurn}
                  canSubmit={canSubmit && !planBlocked}
                  textBlocked={planBlocked}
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
                  draftError={draftError}
                  submitting={submitting}
                  ending={ending}
                  onUploadVoice={onUploadVoice}
                  onPreviewVoice={previewAllowed ? async (wav, signal) => {
                    const settings = getSettings();
                    if (!activeRef.current || signal.aborted ||
                        !canPreviewVoice(session, previewCaps, settings.mode, settings.apiBaseUrl, window.location.origin)) {
                      throw new Error("本机字幕已停用");
                    }
                    return api.previewVoice(session.sessionId, wav, signal);
                  } : undefined}
                  onConfirmTurn={(source, text) => void onConfirmTurn(source, text)}
                  onDiscardTurn={() => void onDiscardTurn()}
                  onSubmitSession={onSubmitSession}
                  onAbandonRequest={() => setAbandonOpen(true)}
                  onBeforeRecordStart={() => ttsPlayer.stop()}
                  onRecordingChange={setIsVoiceRecording}
                  onPendingAudioChange={setPendingAudio}
                />
              ) : turnDetail?.state === "FAILED" ? (
                <div className="space-y-4">
                  <Notice
                    variant="danger"
                    assertive
                    title={turnFailureText(turnDetail.failure?.code ?? "") || "本轮处理失败"}
                  >
                    {retryAnswer
                      ? "原作答已保留。请核对当前模型、训练与文本外发授权，确认后可用原作答重试。"
                      : turnDetail.failure?.message ?? "本轮角色回应失败，请放弃本轮后重新作答。"}
                  </Notice>
                  <div className="flex flex-wrap items-center gap-3">
                    {retryAnswer ? (
                      <Button variant="primary" disabled={submitting || planBlocked}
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
                  {turnLimitReached && emptyDraft ? (
                    <p className="text-help text-ink-soft">对话已完成。可以回看回答，然后结束并评分。</p>
                  ) : <AnswerComposer
                    value={answer}
                    onChange={(value) => {
                      setAnswer(value);
                      if (answerError) setAnswerError(undefined);
                    }}
                    onSubmit={() => onSubmitTurn()}
                    error={draftError}
                    disabled={!canCreateTurn || submitting}
                    className="chat-draft"
                    placeholder={waitingTurn ? "请稍等，正在生成回复…" : "输入你的回答…"}
                    help=""
                  />}
                  <div className="chat-actions">
                    <Button variant="ghost" size="sm" onClick={() => setAbandonOpen(true)}>放弃练习</Button>
                    <Button id="finish-session" variant={turnLimitReached ? "primary" : "secondary"} size="sm"
                      loading={ending} loadingLabel="正在结束"
                      disabled={!canSubmit || submitting || planBlocked} onClick={onSubmitSession}>结束并评分</Button>
                    {!turnLimitReached && <span className="chat-shortcut">Ctrl + Enter 发送</span>}
                    <Button className="chat-send" variant="primary" icon={<IconSend size={18}/>}
                      loading={submitting && !ending} loadingLabel="发送中" disabled={turnBlocked} onClick={() => onSubmitTurn()}>发送回答</Button>
                  </div>
                </>
              )}
            </div>
          ) : null}

          {session.state === "SUBMITTED" ? (
            <ScoringWait session={session} refreshFailed={sessionPollPaused || scoringRefreshFailed} />
          ) : null}

          {session.state === "REPORT_READY" ? (
            <Card className="mt-6" title="报告就绪">
              <p className="text-body text-ink-soft">
                {conversationEnd ? `回看第 ${conversationEnd.turn} 轮，看看哪句话让对方决定结束，试着换一种说法。` :
                  "看看哪些回答有说服力，哪些地方还可以说得更具体。"}
              </p>
              <div className="mt-5">
                <LinkButton href={`/report?session=${encodeURIComponent(session.sessionId)}`} variant="primary">
                  查看诊断报告
                </LinkButton>
              </div>
            </Card>
          ) : null}

          {reviewProtocolChanged(session) ? (
            <Card className="mt-6" title="原评审规则已变更">
              <p role="status" className="text-body text-ink">
                已保留你的作答。为避免两次评审使用不同规则，本次评分已停止。请重新开始练习，按新规则评审。
              </p>
              <div className="mt-5">
                <LinkButton href={`/scenario?id=${encodeURIComponent(session.scenarioStableKey)}`} variant="primary">
                  查看任务详情
                </LinkButton>
              </div>
            </Card>
          ) : session.state === "SCORE_FAILED" ? (
            <Card className="mt-6" title="评分失败">
              {scoreIssue && (
                <div className="mb-3 space-y-2">
                  <p role="status" className="text-body text-ink">{scoreIssue}</p>
                  <p className="text-help text-ink-soft">重试沿用提交时的评审连接和模型，可能再次使用额度。</p>
                  {mode === "live" && (
                    <div className="flex flex-wrap items-center gap-3">
                      <a href="/account#model-connections" className="text-primary underline">检查模型连接</a>
                      {session.scoreIssue === "chatgpt_usage_limit" && <ChatGPTUsage />}
                    </div>
                  )}
                </div>
              )}
              <p className="text-body text-ink-soft">
                你的作答已保留，可以按原内容重新评分，无需再次作答。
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
                本次练习已结束，不会生成报告。你仍可在历史记录中查看或删除这段对话。
              </p>
              <div className="mt-5">
                <LinkButton href="/history" variant="primary">
                  查看历史
                </LinkButton>
              </div>
            </Card>
          ) : null}

        </div>
      </div>
      <aside className="chat-sidebar" aria-label="练习详情">{progressPanel}</aside>
      <Dialog open={infoOpen} onClose={() => setInfoOpen(false)} title="练习详情">
        {progressPanel}
      </Dialog>

      <Dialog
        open={finishDraftRevision === session.revision && session.state === "OPEN" && canSubmit && !submitting && !emptyDraft}
        onClose={() => setFinishDraftRevision(null)}
        title="还有一条回答未发送"
        initialFocusSelector='button[data-autofocus="edit"]'
        footer={
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="ghost" data-autofocus="edit" onClick={continueEditing}>
              继续编辑
            </Button>
            <Button variant="primary" disabled={turnBlocked} onClick={() => onSubmitTurn(true)}>
              发送后再结束
            </Button>
            <Button variant="danger" disabled={planBlocked} onClick={() => submitSession(session)}>
              放弃草稿并结束
            </Button>
          </div>
        }
      >
        {overLimit ? "草稿过长，请先缩短回答再发送。" : "选择发送后，会等本轮回复完成再结束练习。"}
        放弃草稿将只提交此前已完成的回答。
      </Dialog>
      <Dialog
        open={leaveHref !== null && protectDraft}
        onClose={() => setLeaveHref(null)}
        title={unsentAudio ? "离开会丢失未上传的录音" : "离开会丢失未发送的回答"}
        initialFocusSelector='button[data-autofocus="stay"]'
        footer={
          <div className="flex flex-wrap justify-end gap-2">
            <Button variant="primary" data-autofocus="stay" onClick={continueEditing}>
              {unsentAudio ? "返回练习" : "继续编辑"}
            </Button>
            <Button variant="danger" onClick={() => {
              if (leaveHref) router.push(leaveHref);
              setLeaveHref(null);
            }}>仍要离开</Button>
          </div>
        }
      >
        已提交的轮次会保留。{unsentAudio ? "未上传的录音" : "当前编辑的内容"}不会自动保存。
      </Dialog>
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
          放弃后不能继续回答，也不会生成报告。已确认的回答仍保存在历史记录中，你可以随时删除。
        </p>
      </Dialog>
    </div>
  );
}
