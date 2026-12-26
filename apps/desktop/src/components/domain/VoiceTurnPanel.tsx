"use client";

import { IconMic } from "../ui/icons";

import { useEffect, useRef, useState } from "react";
import { AUDIO_MAX_SECONDS, TEXT_MAX_CODEPOINTS } from "@/constants";
import { countCodePoints, hasVisibleText } from "@/lib/answer-counter";
import {
  AUDIO_FILE_ACCEPT,
  createVoiceRecorder,
  mapRecorderError,
  SILENCE_STOP_MS,
  validateAudioFile,
  type MicrophoneLevel,
  type VoiceRecorderHandle,
} from "@/lib/audio-recorder";
import { createVoicePreview, type PreviewVoice } from "@/lib/voice-preview";
import { includesSimulatedAsr } from "@/lib/acoustic";
import { turnFailureText } from "@/utils/errors";
import type { ConfirmSource, TurnDetail } from "@/types/models";
import { AnswerComposer } from "@/components/domain/AnswerComposer";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Notice } from "@/components/ui/Notice";

export interface VoiceTurnPanelProps {
  canCreateTurn: boolean;
  canSubmit: boolean;
  textBlocked?: boolean;
  turnLimitReached: boolean;
  remainingTurns: number;
  nextOrdinal: number;
  pendingTurnId: string | null;
  awaitingAudioTurnId: string | null;
  turnDetail: TurnDetail | null;
  draftText: string;
  onDraftChange: (text: string) => void;
  draftError?: string;
  submitting: boolean;
  ending?: boolean;
  onUploadVoice: (file: File | Blob, durationMs: number) => Promise<boolean>;
  onConfirmTurn: (source: ConfirmSource, text: string) => void;
  onDiscardTurn: () => void;
  onSubmitSession: () => void;
  onAbandonRequest: () => void;
  onBeforeRecordStart?: () => void;
  onRecordingChange?: (recording: boolean) => void;
  onPendingAudioChange?: (pending: boolean) => void;
  onPreviewVoice?: PreviewVoice;
}

interface SelectedAudio {
  file: File | Blob;
  name: string;
  durationMs: number;
  previewUrl: string | null;
}

function formatClock(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const min = String(Math.floor(totalSec / 60)).padStart(2, "0");
  const sec = String(totalSec % 60).padStart(2, "0");
  return `${min}:${sec}`;
}

export function VoiceTurnPanel({
  canCreateTurn,
  canSubmit,
  textBlocked = false,
  turnLimitReached,
  remainingTurns,
  nextOrdinal,
  pendingTurnId,
  awaitingAudioTurnId,
  turnDetail,
  draftText,
  onDraftChange,
  draftError,
  submitting,
  ending = false,
  onUploadVoice,
  onConfirmTurn,
  onDiscardTurn,
  onSubmitSession,
  onAbandonRequest,
  onBeforeRecordStart,
  onRecordingChange,
  onPendingAudioChange,
  onPreviewVoice,
}: VoiceTurnPanelProps): React.JSX.Element {
  const [recording, setRecording] = useState(false);
  const [starting, setStarting] = useState(false);
  const [preparing, setPreparing] = useState(false);
  const [elapsedMs, setElapsedMs] = useState(0);
  const [selectedAudio, setSelectedAudio] = useState<SelectedAudio | null>(null);
  const [localError, setLocalError] = useState<string | null>(null);
  const [activity, setActivity] = useState<MicrophoneLevel>({ level: 0, quietMs: 0, heardSound: false });
  const [stopOnSilence, setStopOnSilence] = useState(false);
  const silenceRef = useRef(false);
  const [stopReason, setStopReason] = useState("");
  const [captions, setCaptions] = useState(false);
  const [captionText, setCaptionText] = useState("");
  const [captionFailed, setCaptionFailed] = useState(false);
  const captionRef = useRef<ReturnType<typeof createVoicePreview> | null>(null);
  const startingRef = useRef(false);
  const mountedRef = useRef(true);
  const selectionGenRef = useRef(0);
  const recorderRef = useRef<VoiceRecorderHandle | null>(null);
  const previewUrlRef = useRef<string | null>(null);
  const previewAudioRef = useRef<HTMLAudioElement | null>(null);

  function closeCaptions(): void {
    captionRef.current?.dispose();
    captionRef.current = null;
    setCaptions(false);
    setCaptionText("");
    setCaptionFailed(false);
  }

  function toggleCaptions(enabled: boolean): void {
    closeCaptions();
    if (!enabled || !onPreviewVoice) return;
    setCaptions(true);
    captionRef.current = createVoicePreview(onPreviewVoice, text => {
      setCaptionText(previous => Array.from(previous ? previous + " " + text : text).slice(-120).join(""));
    }, () => {
      closeCaptions();
      setCaptionFailed(true);
    });
  }

  const previewAllowed = Boolean(onPreviewVoice);
  // 可用性收回后立即隐藏旧字幕，再次开放时仍需用户主动勾选。
  if (!previewAllowed && (captions || captionFailed || captionText)) {
    setCaptions(false);
    setCaptionText("");
    setCaptionFailed(false);
  }
  useEffect(() => {
    if (!previewAllowed) {
      captionRef.current?.dispose();
      captionRef.current = null;
    }
  }, [previewAllowed]);

  useEffect(() => {
    onRecordingChange?.(recording || starting);
  }, [onRecordingChange, recording, starting]);

  useEffect(() => {
    onPendingAudioChange?.(preparing || selectedAudio !== null);
    return () => onPendingAudioChange?.(false);
  }, [onPendingAudioChange, preparing, selectedAudio]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      startingRef.current = false;
      selectionGenRef.current += 1;
      captionRef.current?.dispose();
      captionRef.current = null;
      onRecordingChange?.(false);
      recorderRef.current?.dispose();
      recorderRef.current = null;
      if (previewUrlRef.current && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
        URL.revokeObjectURL(previewUrlRef.current);
        previewUrlRef.current = null;
      }
    };
  }, [onRecordingChange]);

  useEffect(() => {
    const previewEl = previewAudioRef.current;
    return () => {
      if (previewEl) {
        try {
          previewEl.pause();
        } catch {
          /* ignore */
        }
      }
    };
  }, [selectedAudio?.previewUrl]);

  function replaceSelectedAudio(next: Omit<SelectedAudio, "previewUrl"> | null): void {
    if (previewAudioRef.current) {
      try {
        previewAudioRef.current.pause();
      } catch {
        /* ignore */
      }
    }
    if (previewUrlRef.current && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
      URL.revokeObjectURL(previewUrlRef.current);
      previewUrlRef.current = null;
    }
    if (!mountedRef.current) {
      return;
    }
    if (!next) {
      setElapsedMs(0);
      setStopReason("");
      setSelectedAudio(null);
      return;
    }
    const url =
      typeof URL !== "undefined" && typeof URL.createObjectURL === "function"
        ? URL.createObjectURL(next.file)
        : null;
    previewUrlRef.current = url;
    setElapsedMs(next.durationMs);
    setSelectedAudio({ ...next, previewUrl: url });
  }

  async function handleStartRecording(): Promise<void> {
    if (startingRef.current || recorderRef.current || recording) return;
    selectionGenRef.current += 1;
    startingRef.current = true;
    setStarting(true);
    setLocalError(null);
    setStopReason("");
    setActivity({ level: 0, quietMs: 0, heardSound: false });
    if (previewAudioRef.current) {
      try {
        previewAudioRef.current.pause();
      } catch {
        /* ignore */
      }
    }
    onBeforeRecordStart?.();
    const recorder: VoiceRecorderHandle = createVoiceRecorder({
      onTick: (ms) => {
        if (mountedRef.current) setElapsedMs(ms);
      },
      stopOnSilence: () => silenceRef.current,
      onLevel: setActivity,
      onSamples: (frame, rate, audible) => captionRef.current?.push(frame, rate, audible),
      onCaptureEnd: () => {
        if (mountedRef.current && recorderRef.current === recorder) closeCaptions();
      },
      onAutomaticStop: (recorded, reason) => {
        if (!mountedRef.current || recorderRef.current !== recorder) return;
        recorderRef.current = null;
        selectionGenRef.current += 1;
        setRecording(false);
        setStopReason(reason === "silence" ? "连续静音 3 秒，已自动停止录音。" :
          reason === "background" ? "页面已切到后台，已停止录音。" : "达到录音时长上限，已停止录音。");
        replaceSelectedAudio({ file: recorded.file, name: recorded.file.name, durationMs: recorded.durationMs });
      },
      onError: (msg) => {
        if (!mountedRef.current || recorderRef.current !== recorder) return;
        recorderRef.current = null;
        startingRef.current = false;
        setStarting(false);
        setRecording(false);
        setLocalError(msg);
      },
    });
    recorderRef.current = recorder;
    try {
      await recorder.start();
      if (!mountedRef.current || recorderRef.current !== recorder) {
        recorder.dispose();
        return;
      }
      setElapsedMs(0);
      setRecording(true);
    } catch (cause) {
      recorder.dispose();
      if (!mountedRef.current || recorderRef.current !== recorder) return;
      recorderRef.current = null;
      closeCaptions();
      setRecording(false);
      setLocalError(mapRecorderError(cause));
    } finally {
      if (mountedRef.current && (!recorderRef.current || recorderRef.current === recorder)) {
        startingRef.current = false;
        setStarting(false);
      }
    }
  }

  async function handleStopRecording(): Promise<void> {
    const recorder = recorderRef.current;
    if (!recorder) return;
    const gen = ++selectionGenRef.current;
    recorderRef.current = null;
    closeCaptions();
    setPreparing(true);
    setRecording(false);
    try {
      const recorded = await recorder.stop();
      if (!mountedRef.current || gen !== selectionGenRef.current) return;
      replaceSelectedAudio({ file: recorded.file, name: recorded.file.name, durationMs: recorded.durationMs });
    } catch (cause) {
      if (!mountedRef.current || gen !== selectionGenRef.current) return;
      setLocalError(mapRecorderError(cause));
    } finally {
      if (mountedRef.current && gen === selectionGenRef.current) setPreparing(false);
    }
  }

  async function handleFileChange(file: File | null): Promise<void> {
    if (!file || startingRef.current || recorderRef.current || recording) return;
    const gen = ++selectionGenRef.current;
    setLocalError(null);
    setPreparing(true);
    try {
      const checked = await validateAudioFile(file);
      if (!mountedRef.current || gen !== selectionGenRef.current) return;
      if (!checked.ok) {
        setLocalError(checked.message);
        return;
      }
      setStopReason("");
      closeCaptions();
      replaceSelectedAudio({ file, name: file.name, durationMs: checked.durationMs });
    } catch {
      if (mountedRef.current && gen === selectionGenRef.current) setLocalError("无法读取音频，请重新选择。");
    } finally {
      if (mountedRef.current && gen === selectionGenRef.current) setPreparing(false);
    }
  }

  const codepoints = countCodePoints(draftText);
  const overLimit = codepoints > TEXT_MAX_CODEPOINTS;
  const emptyDraft = !hasVisibleText(draftText);
  const canConfirm = turnDetail?.allowedActions.includes("confirm_turn") ?? false;
  const canDiscard = turnDetail?.allowedActions.includes("discard_turn") ?? false;

  if (turnDetail?.state === "TRANSCRIPT_REVIEW") {
    const acoustic = turnDetail.asrDraft?.acoustic;
    const simulated = includesSimulatedAsr(acoustic?.notice);
    return (
      <div className="space-y-4">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="info">{simulated ? "模拟转写 · 待核对" : "待核对转写"}</Badge>
          <span className="text-help text-ink-soft">{simulated
            ? "下方是示例文字，可能与录音不同。请改成你的实际回答，再确认发送。"
            : "请确认或修改识别出的文本，确认后才会推进对话并计入后续评估。"}</span>
        </div>
        {acoustic && !simulated ? (
          <div className="rounded-md border border-line bg-sunken p-3">
            <p className="text-help font-medium text-ink-soft">本次录音声学参考（不计入评分）</p>
            <dl className="mt-2 flex flex-wrap gap-x-5 gap-y-1 text-micro text-ink-soft">
              <div className="flex items-center gap-1">
                <dt>语速</dt>
                <dd className="cs-numeric m-0 text-ink">{acoustic.speechRateCharsPerMin.toFixed(1)} 字/分</dd>
              </div>
              <div className="flex items-center gap-1">
                <dt>有效发声</dt>
                <dd className="cs-numeric m-0 text-ink">{acoustic.effectiveSpeechSec.toFixed(1)} 秒</dd>
              </div>
              <div className="flex items-center gap-1">
                <dt>停顿</dt>
                <dd className="cs-numeric m-0 text-ink">{acoustic.pauseCount} 次</dd>
              </div>
              <div className="flex items-center gap-1">
                <dt>填充词</dt>
                <dd className="cs-numeric m-0 text-ink">{acoustic.fillerWordCount} 次</dd>
              </div>
            </dl>
          </div>
        ) : null}
        <AnswerComposer
          label="转写草稿（可修改后确认）"
          value={draftText}
          onChange={onDraftChange}
          onSubmit={() => onConfirmTurn("corrected_asr", draftText)}
          error={draftError}
          disabled={submitting}
          help={simulated ? "确认前不会发送给扮演角色。" : "支持直接编辑识别文本；确认前不会发送给扮演角色。"}
        />
        <div className="flex flex-wrap items-center gap-3">
          <Button
            variant="primary"
            loading={submitting}
            loadingLabel="正在确认"
            disabled={textBlocked || submitting || !canConfirm || emptyDraft || overLimit}
            onClick={() => onConfirmTurn("corrected_asr", draftText)}
          >
            确认并发送作答
          </Button>
          <Button
            variant="ghost"
            disabled={submitting || !canDiscard}
            onClick={onDiscardTurn}
          >
            放弃本轮录音
          </Button>
          <Button variant="ghost" onClick={onAbandonRequest}>
            放弃练习
          </Button>
        </div>
      </div>
    );
  }

  if (turnDetail?.state === "FAILED") {
    const hasConfirmedStudent = turnDetail.utterances.some((u) => u.role === "student" && u.confirmed);
    return (
      <div className="space-y-4">
        <Notice
          variant="danger"
          assertive
          title={turnFailureText(turnDetail.failure?.code ?? "") || "本轮语音处理失败"}
        >
          {turnDetail.failure?.message ??
            (canConfirm
              ? "该轮次未能完成语音识别或角色回应，可改用文字补救或放弃本轮。"
              : "该轮次扮演回应失败，请放弃本轮后重新作答。")}
        </Notice>
        {canConfirm ? (
          <AnswerComposer
            label="文字补救作答"
            value={draftText}
            onChange={onDraftChange}
            onSubmit={() => onConfirmTurn("typed_recovery", draftText)}
            error={draftError}
            disabled={submitting || hasConfirmedStudent}
            help={
              hasConfirmedStudent
                ? "模型或授权恢复后须复用原已确认作答；如需修改内容请先放弃本轮。"
                : "录音或识别失败时，可以直接输入文字，不用重录。"
            }
          />
        ) : null}
        <div className="flex flex-wrap items-center gap-3">
          {canConfirm ? (
            <Button
              variant="primary"
              loading={submitting}
              loadingLabel="正在发送"
              disabled={textBlocked || submitting || emptyDraft || overLimit}
              onClick={() => onConfirmTurn("typed_recovery", draftText)}
            >
              改用文字发送本轮
            </Button>
          ) : null}
          <Button
            variant={canConfirm ? "ghost" : "primary"}
            disabled={submitting || !canDiscard}
            onClick={onDiscardTurn}
          >
            放弃本轮
          </Button>
          <Button variant="ghost" onClick={onAbandonRequest}>
            放弃练习
          </Button>
        </div>
      </div>
    );
  }

  const waitingPending = pendingTurnId !== null && awaitingAudioTurnId !== pendingTurnId;
  const canUpload =
    !waitingPending &&
    !starting && !preparing &&
    !submitting &&
    (awaitingAudioTurnId !== null || canCreateTurn);
  const showDiscardPending = Boolean(awaitingAudioTurnId || (waitingPending && canDiscard));

  return (
    <div className="space-y-4">
      {awaitingAudioTurnId ? (
        <Notice variant="warning" title="等待上传本轮音频">
          第 {nextOrdinal} 轮已创建，请重新选择或录制音频上传，或放弃本轮后重新开始；系统不会重复创建轮次。
        </Notice>
      ) : null}

      <div className="rounded-md border border-line bg-sunken p-4 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-2">
            {!recording ? (
              <Button
                variant="secondary"
                icon={<IconMic size={18} />}
                disabled={!canUpload}
                onClick={() => void handleStartRecording()}
              >
                开始录音
              </Button>
            ) : (
              <Button variant="danger" onClick={() => void handleStopRecording()}>
                停止录音
              </Button>
            )}
            <span className="cs-numeric text-help text-ink-soft" aria-live="off">
              {formatClock(elapsedMs)} / {formatClock(AUDIO_MAX_SECONDS * 1000)}
            </span>
          </div>
          <Badge variant={recording ? "warning" : "neutral"}>
            {recording ? "录音中" : "单轮 ≤ 8 MiB · 120 秒"}
          </Badge>
        </div>

        <div className="flex flex-wrap gap-x-5 gap-y-1 text-help text-ink">
          <label className="flex min-h-8 cursor-pointer items-center gap-2">
            <input type="checkbox" className="size-4 shrink-0 accent-primary" checked={stopOnSilence}
              disabled={!canUpload && !recording} onChange={event => {
                silenceRef.current = event.target.checked;
                setStopOnSilence(event.target.checked);
              }} />
            说完后静音 3 秒自动停止
          </label>
          {previewAllowed && (
            <label className="flex min-h-8 cursor-pointer items-center gap-2">
              <input type="checkbox" className="size-4 shrink-0 accent-primary" checked={captions}
                disabled={!canUpload && !recording} onChange={event => toggleCaptions(event.target.checked)} />
              本机实时字幕
            </label>
          )}
        </div>
        {recording && (
          <div className="space-y-1">
            <div className="flex flex-wrap items-center gap-2 text-help text-ink">
              麦克风音量
              <meter aria-label="麦克风音量" className="h-4 min-w-24 flex-1" min={0} max={100} value={activity.level} />
              <span className="cs-numeric text-ink-soft">{activity.quietMs >= 500 ? "静音" : "采集中"}</span>
            </div>
            {!activity.heardSound && activity.quietMs >= 2000 && (
              <p role="status" className="text-help text-ink-soft">未检测到声音，请检查麦克风或靠近一些再说。</p>
            )}
            {stopOnSilence && activity.heardSound && activity.quietMs >= 500 && (
              <p className="text-help text-ink-soft">
                继续静音 {Math.max(1, Math.ceil((SILENCE_STOP_MS - activity.quietMs) / 1000))} 秒后停止，继续说话可取消倒计时。
              </p>
            )}
          </div>
        )}
        {stopOnSilence && !recording && !selectedAudio && (
          <p className="text-help text-ink-soft">检测到声音后才开始判断停顿。停录仅供试听，不会自动上传或提交。</p>
        )}
        {previewAllowed && captions && (
          <div className="space-y-1 rounded-md bg-surface px-3 py-2">
            <p className="text-help text-ink-soft">约每 3 秒在本机识别一次，仅供预览。停录后清除，完整转写仍需你核对。</p>
            {recording && (
              <p role="status" aria-label="本机实时字幕预览" className="text-body text-ink [overflow-wrap:anywhere]">
                {captionText || "正在等待本机字幕…"}
              </p>
            )}
          </div>
        )}
        {recording && captionFailed && (
          <p role="status" className="text-help text-ink-soft">本机字幕暂不可用，录音仍在继续。可手动停止，再上传并核对转写。</p>
        )}
        <div className="space-y-1.5" hidden={recording || starting}>
          <label htmlFor="voice-audio-file" className="block text-help font-medium text-ink-soft">
            或上传本地音频文件（WAV / WebM / OGG / MP4 / MP3）
          </label>
          <input
            id="voice-audio-file"
            type="file"
            accept={AUDIO_FILE_ACCEPT}
            disabled={!canUpload || recording}
            onChange={(event) => {
              const file = event.target.files?.[0] ?? null;
              event.target.value = "";
              void handleFileChange(file);
            }}
            className="block w-full text-help text-ink-soft file:mr-3 file:rounded-md file:border file:border-line-strong file:bg-surface file:px-3 file:py-1.5 file:text-help file:font-medium file:text-ink disabled:cursor-not-allowed disabled:opacity-60"
          />
        </div>

        {preparing && <p role="status" className="text-help text-ink-soft">正在准备音频…</p>}
        {selectedAudio && !recording && !starting ? (
          <div className="space-y-2 pt-1">
            {stopReason && <p role="status" className="text-help font-medium text-ink">{stopReason}</p>}
            <p className="text-help text-ink">
              已就绪：<span className="font-medium">{selectedAudio.name}</span>
              {selectedAudio.durationMs > 0 ? (
                <span className="cs-numeric ml-2 text-ink-soft">
                  （{(selectedAudio.durationMs / 1000).toFixed(1)} 秒）
                </span>
              ) : null}
            </p>
            {selectedAudio.previewUrl ? (
              <audio ref={previewAudioRef} controls src={selectedAudio.previewUrl} aria-label="录音试听" className="w-full" />
            ) : null}
            <p className="text-help text-ink-soft">这段录音还未上传。请先上传并核对转写，或移除录音后再结束练习。</p>
            <Button variant="ghost" size="sm" disabled={submitting || starting || recording || preparing}
              onClick={() => {
                selectionGenRef.current += 1;
                replaceSelectedAudio(null);
                setLocalError(null);
              }}>
              移除未上传录音
            </Button>
          </div>
        ) : null}
      </div>

      {localError ? (
        <Notice variant="danger" assertive title="音频准备未完成">
          {localError}
        </Notice>
      ) : null}

      <div className="flex flex-wrap items-center gap-3">
        <Button
          variant="primary"
          loading={submitting && !ending}
          loadingLabel="上传转写中"
          disabled={!canUpload || recording || !selectedAudio}
          onClick={() => {
            if (!selectedAudio) return;
            void onUploadVoice(selectedAudio.file, selectedAudio.durationMs).then((ok) => {
              if (ok) replaceSelectedAudio(null);
            });
          }}
        >
          上传并转写
        </Button>
        <Button
          variant="primary"
          loading={ending}
          loadingLabel="正在结束"
          disabled={!canSubmit || submitting || pendingTurnId !== null || awaitingAudioTurnId !== null ||
            starting || recording || preparing || selectedAudio !== null}
          onClick={onSubmitSession}
        >
          结束并评分
        </Button>
        {showDiscardPending ? (
          <Button variant="ghost" disabled={submitting} onClick={onDiscardTurn}>
            放弃本轮
          </Button>
        ) : null}
        <Button variant="ghost" onClick={onAbandonRequest}>
          放弃练习
        </Button>
      </div>

      <p className="text-help text-ink-soft">
        {turnLimitReached
          ? "已达到轮次上限，请结束并评分。"
          : `还可以再录 ${remainingTurns} 轮；每轮转写后都会交由你核对确认。`}
      </p>
    </div>
  );
}
