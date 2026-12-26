"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import { AUDIO_MAX_SECONDS } from "@/constants";
import {
  createVoiceRecorder,
  mapRecorderError,
  type RecordedAudio,
  type VoiceRecorderHandle,
} from "@/lib/audio-recorder";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Notice } from "@/components/ui/Notice";
import { IconMic, IconSound } from "@/components/ui/icons";

export interface RetryVoiceProps {
  onBack: () => void;
}

type VoicePhase = "idle" | "requesting" | "recording" | "stopping" | "ready";

const BACKGROUND_PAUSE = "切到后台后，试听已暂停。点击「试听」可从暂停处继续。";

interface LocalVoiceClip {
  url: string;
  durationMs: number;
}

interface RecorderAttempt {
  gen: number;
  recorder: VoiceRecorderHandle;
  settled: boolean;
  stopping: boolean;
}

function formatClock(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  const min = String(Math.floor(totalSec / 60)).padStart(2, "0");
  const sec = String(totalSec % 60).padStart(2, "0");
  return `${min}:${sec}`;
}

function formatRetryVoiceError(cause: unknown): string {
  const raw = typeof cause === "string" ? cause : mapRecorderError(cause);
  const name =
    cause instanceof DOMException || (cause instanceof Error && "name" in cause)
      ? cause.name
      : "";

  if (
    name === "NotAllowedError" ||
    name === "PermissionDeniedError" ||
    name === "SecurityError" ||
    raw.includes("未获得麦克风权限")
  ) {
    return "未获得麦克风权限，请在系统或浏览器设置中允许访问后重试，或返回文字回答。";
  }
  if (
    name === "NotFoundError" ||
    name === "DevicesNotFoundError" ||
    raw.includes("未检测到可用麦克风")
  ) {
    return "未检测到可用麦克风设备，请检查设备连接后重试，或返回文字回答。";
  }
  if (
    name === "NotReadableError" ||
    name === "TrackStartError" ||
    raw.includes("被其他程序占用")
  ) {
    return "麦克风正被其他程序占用，请关闭占用后重试，或返回文字回答。";
  }
  if (raw.includes("音频采集上下文") || raw.includes("不支持麦克风录音")) {
    return "当前环境不支持本机麦克风录音，请返回文字回答。";
  }
  if (raw.includes("未采集到有效音频数据")) {
    return "未采集到有效音频，请确认麦克风正常后重试，或返回文字回答。";
  }
  if (raw.includes("切到后台")) {
    return "页面已切到后台，已取消本次录音。可回到当前页面后重新开始，或返回文字回答。";
  }
  if (raw.includes("回到当前页面")) {
    return "请保持在当前页面后再开始录音，或返回文字回答。";
  }
  if (raw.includes("8 MiB")) {
    return "这段录音超出单次 8 MiB 上限，请缩短后重录，或返回文字回答。";
  }
  if (/上传|音频文件/.test(raw)) {
    return "当前无法完成本机录音，请重试或返回文字回答。";
  }
  const trimmed = raw.trim();
  if (trimmed) {
    return trimmed.includes("文字") ? trimmed : `${trimmed} 可重试或返回文字回答。`;
  }
  return "当前无法完成本机录音，请重试或返回文字回答。";
}

/**
 * 重答弹窗内的本机临时口述练习：
 * 仅在当前页内存中使用 RecordedAudio.blob 试听，不上传、不保存、不导出、不转写。
 */
export function RetryVoice({ onBack }: RetryVoiceProps): React.JSX.Element {
  const headingId = useId();
  const headingRef = useRef<HTMLHeadingElement | null>(null);
  const primaryButtonRef = useRef<HTMLButtonElement | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  const mountedRef = useRef(true);
  const opGenRef = useRef(0);
  const playGenRef = useRef(0);
  const playPendingRef = useRef(false);
  const previousPhase = useRef<VoicePhase>("idle");
  const startingRef = useRef(false);
  const activeAttemptRef = useRef<RecorderAttempt | null>(null);
  const clipUrlRef = useRef<string | null>(null);

  const [phase, setPhase] = useState<VoicePhase>("idle");
  const [elapsedMs, setElapsedMs] = useState(0);
  const [clip, setClip] = useState<LocalVoiceClip | null>(null);
  const [playing, setPlaying] = useState(false);
  const [stopNotice, setStopNotice] = useState("");
  const [error, setError] = useState<string | null>(null);

  const stopAndDetachAudio = useCallback(() => {
    playGenRef.current += 1;
    playPendingRef.current = false;
    const el = audioRef.current;
    if (!el) return;
    try {
      el.pause();
    } catch {
      /* 即使暂停失败，也要解除音源。 */
    }
    try {
      el.removeAttribute("src");
      el.load();
    } catch {
      /* 继续释放对象 URL。 */
    }
  }, []);

  const clearClip = useCallback(
    (updateState: boolean) => {
      const url = clipUrlRef.current;
      clipUrlRef.current = null;
      stopAndDetachAudio();
      if (url && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
        try {
          URL.revokeObjectURL(url);
        } catch {
          /* ignore */
        }
      }
      if (updateState && mountedRef.current) {
        setPlaying(false);
        setClip(null);
      }
    },
    [stopAndDetachAudio],
  );

  const teardownAll = useCallback(
    (updateState: boolean) => {
      opGenRef.current += 1;
      startingRef.current = false;
      const attempt = activeAttemptRef.current;
      activeAttemptRef.current = null;
      if (attempt) {
        attempt.settled = true;
        attempt.recorder.dispose();
      }
      clearClip(updateState);
      if (updateState && mountedRef.current) {
        setPhase("idle");
        setElapsedMs(0);
        setStopNotice("");
        setError(null);
      }
    },
    [clearClip],
  );

  // React 在被动 effect 清理前解绑 DOM ref。在外层 section 解绑时立即清理，
  // 此时仍能取得子节点的播放器，关闭按钮、遮罩和换轮都走同一路径。
  const bindSection = useCallback((node: HTMLElement | null) => {
    mountedRef.current = node !== null;
    if (!node) teardownAll(false);
  }, [teardownAll]);

  useEffect(() => {
    headingRef.current?.focus();
  }, []);

  // 当前按钮被替换后让焦点跟随下一步。等待中主动移到返回或关闭按钮时保留选择。
  useEffect(() => {
    if (previousPhase.current === phase) return;
    previousPhase.current = phase;
    const active = document.activeElement;
    if (active && active !== document.body && active !== headingRef.current) return;
    (primaryButtonRef.current ?? headingRef.current)?.focus();
  }, [phase]);

  // Escape 时同步取消当前录音或试听并释放资源，不拦截外层 Dialog 的关闭与焦点归还。
  useEffect(() => {
    if (typeof document === "undefined" || typeof document.addEventListener !== "function") {
      return;
    }
    const doc = document;
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        teardownAll(true);
      }
    };
    doc.addEventListener("keydown", onKeyDown, { capture: true });
    return () => {
      doc.removeEventListener("keydown", onKeyDown, { capture: true });
    };
  }, [teardownAll]);

  // 暂停而不释放临时音频，回到前台由学生决定何时继续播放。
  const pauseForBackground = useCallback(() => {
    const audio = audioRef.current;
    if (!audio || document.visibilityState !== "hidden") return;
    if (audio.paused && !playing && !playPendingRef.current) return;
    playGenRef.current += 1;
    playPendingRef.current = false;
    audio.pause();
    setPlaying(false);
    setStopNotice(BACKGROUND_PAUSE);
  }, [playing]);

  useEffect(() => {
    if (phase !== "ready") return;
    document.addEventListener("visibilitychange", pauseForBackground);
    return () => document.removeEventListener("visibilitychange", pauseForBackground);
  }, [phase, pauseForBackground]);

  const settleClip = useCallback(
    (attempt: RecorderAttempt, recorded: RecordedAudio, notice: string) => {
      if (attempt.settled || !mountedRef.current || opGenRef.current !== attempt.gen) return;
      attempt.settled = true;
      startingRef.current = false;
      if (activeAttemptRef.current === attempt) {
        activeAttemptRef.current = null;
      }
      clearClip(false);
      let url: string;
      try {
        url = URL.createObjectURL(recorded.blob);
      } catch {
        setPhase("idle");
        setElapsedMs(0);
        setError("当前无法生成本机试听音频，请重试或返回文字回答。");
        return;
      }
      clipUrlRef.current = url;
      setElapsedMs(Math.min(recorded.durationMs, AUDIO_MAX_SECONDS * 1000));
      setStopNotice(notice);
      setError(null);
      setPlaying(false);
      setClip({ url, durationMs: recorded.durationMs });
      setPhase("ready");
    },
    [clearClip],
  );

  const settleError = useCallback((attempt: RecorderAttempt, cause: unknown) => {
    attempt.recorder.dispose();
    if (attempt.settled || !mountedRef.current || opGenRef.current !== attempt.gen) return;
    attempt.settled = true;
    startingRef.current = false;
    if (activeAttemptRef.current === attempt) {
      activeAttemptRef.current = null;
    }
    setPhase("idle");
    setError(formatRetryVoiceError(cause));
  }, []);

  const beginRecording = useCallback(async () => {
    if (startingRef.current || activeAttemptRef.current) return;
    clearClip(true);
    const myGen = ++opGenRef.current;
    startingRef.current = true;
    setPhase("requesting");
    setElapsedMs(0);
    setStopNotice("");
    setError(null);

    const attempt: RecorderAttempt = {
      gen: myGen,
      recorder: null as unknown as VoiceRecorderHandle,
      settled: false,
      stopping: false,
    };

    const recorder = createVoiceRecorder({
      onTick: (ms) => {
        if (attempt.settled || !mountedRef.current || opGenRef.current !== attempt.gen) return;
        setElapsedMs(Math.min(ms, AUDIO_MAX_SECONDS * 1000));
      },
      onAutomaticStop: (recorded, reason) => {
        const notice =
          reason === "background"
            ? "页面已切到后台，已自动停止录音，可直接试听。"
            : reason === "limit"
              ? `已达到 ${AUDIO_MAX_SECONDS} 秒上限，已自动停止录音，可直接试听。`
              : "已自动停止录音，可直接试听。";
        settleClip(attempt, recorded, notice);
      },
      onError: (message) => {
        settleError(attempt, message);
      },
    });
    attempt.recorder = recorder;
    activeAttemptRef.current = attempt;

    try {
      await recorder.start();
      if (attempt.settled || !mountedRef.current || opGenRef.current !== attempt.gen) {
        recorder.dispose();
        return;
      }
      startingRef.current = false;
      setElapsedMs(0);
      setPhase("recording");
    } catch (cause) {
      settleError(attempt, cause);
    } finally {
      if (activeAttemptRef.current === attempt && !attempt.settled) {
        startingRef.current = false;
      }
    }
  }, [clearClip, settleClip, settleError]);

  const handleStopRecording = useCallback(async () => {
    const attempt = activeAttemptRef.current;
    if (!attempt || attempt.stopping || attempt.settled || opGenRef.current !== attempt.gen) return;
    attempt.stopping = true;
    setPhase("stopping");
    try {
      const recorded = await attempt.recorder.stop();
      settleClip(attempt, recorded, "");
    } catch (cause) {
      settleError(attempt, cause);
    }
  }, [settleClip, settleError]);

  const handleTogglePlay = useCallback(() => {
    if (!clip?.url || startingRef.current || activeAttemptRef.current) return;
    if (document.visibilityState === "hidden") return;
    const target = audioRef.current;

    if (playing) {
      playGenRef.current += 1;
      playPendingRef.current = false;
      try {
        target?.pause();
      } catch {
        /* ignore */
      }
      setPlaying(false);
      return;
    }

    if (playPendingRef.current) return;

    if (!target) {
      setError("当前环境暂不支持音频回放，可返回文字回答。");
      return;
    }

    const myPlayGen = ++playGenRef.current;
    setError(null);
    setStopNotice("");
    try {
      const result = target.play();
      if (result && typeof result.then === "function") {
        playPendingRef.current = true;
        void result.then(
          () => {
            if (myPlayGen === playGenRef.current) {
              playPendingRef.current = false;
            }
            if (!mountedRef.current || clipUrlRef.current !== clip.url || document.visibilityState === "hidden") {
              try {
                target.pause();
              } catch {
                /* ignore */
              }
              return;
            }
            if (myPlayGen === playGenRef.current) setPlaying(true);
          },
          () => {
            if (myPlayGen === playGenRef.current) {
              playPendingRef.current = false;
            }
            if (myPlayGen !== playGenRef.current || !mountedRef.current || clipUrlRef.current !== clip.url) {
              return;
            }
            setPlaying(false);
            setError("当前无法播放这段录音，可尝试重录或返回文字回答。");
          },
        );
      } else {
        setPlaying(true);
      }
    } catch {
      if (myPlayGen === playGenRef.current) {
        playPendingRef.current = false;
      }
      if (myPlayGen === playGenRef.current && mountedRef.current) {
        setPlaying(false);
        setError("当前无法播放这段录音，可尝试重录或返回文字回答。");
      }
    }
  }, [clip, playing]);

  function finishPlayback(): void {
    if (!mountedRef.current || !clip || clipUrlRef.current !== clip.url) return;
    playGenRef.current += 1;
    playPendingRef.current = false;
    setPlaying(false);
  }

  const handleDelete = useCallback(() => {
    if (startingRef.current || activeAttemptRef.current) return;
    opGenRef.current += 1;
    clearClip(true);
    setElapsedMs(0);
    setStopNotice("已删除本机临时录音。");
    setError(null);
    setPhase("idle");
  }, [clearClip]);

  const handleBack = useCallback(() => {
    teardownAll(true);
    onBack();
  }, [onBack, teardownAll]);

  const badgeVariant =
    phase === "recording"
      ? "warning"
      : phase === "requesting"
        ? "info"
        : phase === "ready"
          ? error ? "warning" : "primary"
          : "neutral";
  const badgeText =
    phase === "recording"
      ? "录音中"
      : phase === "requesting"
        ? "等待授权"
        : phase === "stopping"
          ? "整理中"
          : phase === "ready"
            ? error ? "已录制" : playing ? "试听中" : "可试听"
            : "仅本机内存 · 120 秒";

  return (
    <section
      ref={bindSection}
      aria-labelledby={headingId}
      className="min-w-0 space-y-3 rounded-md border border-line bg-sunken p-4 [overflow-wrap:anywhere]"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3
          id={headingId}
          ref={headingRef}
          tabIndex={-1}
          className="text-body font-semibold text-ink"
        >
          本机口述练习
        </h3>
        <Badge variant={badgeVariant}>{badgeText}</Badge>
      </div>

      <p className="text-help text-ink-soft">
        {phase === "ready"
          ? "录音仅供本机试听，不上传、不转写。重录、返回文字或关闭窗口都会清除这段录音。"
          : <>点击「开始录音」后才会申请麦克风。最长 {AUDIO_MAX_SECONDS} 秒，仅在本机临时使用，不上传、不保存、不转写，也不计入评分。返回文字或关闭窗口会立即清除。</>}
      </p>

      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="cs-numeric text-help text-ink-soft" aria-live="off">
          {formatClock(elapsedMs)} / {formatClock(AUDIO_MAX_SECONDS * 1000)}
        </span>
        {phase === "ready" && clip ? (
          <span className="cs-numeric text-help text-ink-soft">
            本次时长 {(clip.durationMs / 1000).toFixed(1)} 秒
          </span>
        ) : null}
      </div>

      {phase === "requesting" ? (
        <p role="status" className="text-help text-ink">
          正在等待麦克风授权，请在浏览器或系统提示中确认；也可随时返回文字回答。
        </p>
      ) : null}

      {phase === "stopping" ? (
        <p role="status" className="text-help text-ink">
          正在整理本机录音…
        </p>
      ) : null}

      {stopNotice && !error && (phase === "idle" || phase === "ready") ? (
        <p role="status" className="text-help text-ink">
          {stopNotice}
        </p>
      ) : null}

      {phase === "ready" && clip ? (
        <audio
          ref={audioRef}
          controls
          controlsList="nodownload"
          preload="metadata"
          src={clip.url}
          aria-label="口述录音试听"
          className="w-full"
          onPlay={() => {
            if (mountedRef.current && clipUrlRef.current === clip.url) {
              if (document.visibilityState === "hidden") {
                pauseForBackground();
                return;
              }
              setStopNotice("");
              setError(null);
              setPlaying(true);
            }
          }}
          onPause={finishPlayback}
          onEnded={finishPlayback}
          onError={() => {
            if (mountedRef.current && clipUrlRef.current === clip.url) {
              finishPlayback();
              setError("当前无法播放这段录音，可尝试重录或返回文字回答。");
            }
          }}
        />
      ) : null}

      {error ? (
        <Notice variant="danger" assertive title={phase === "ready" ? "试听失败" : "未能完成本机录音"}>
          {error}
        </Notice>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        {phase === "idle" ? (
          <Button
            ref={primaryButtonRef}
            variant="primary"
            icon={<IconMic size={16} />}
            onClick={() => void beginRecording()}
          >
            开始录音
          </Button>
        ) : null}

        {phase === "requesting" ? (
          <Button variant="primary" disabled loading loadingLabel="正在开启麦克风">
            开始录音
          </Button>
        ) : null}

        {phase === "recording" ? (
          <Button ref={primaryButtonRef} variant="danger" onClick={() => void handleStopRecording()}>
            停止录音
          </Button>
        ) : null}

        {phase === "stopping" ? (
          <Button variant="secondary" disabled loading loadingLabel="正在停止">
            停止录音
          </Button>
        ) : null}

        {phase === "ready" && clip ? (
          <>
            <Button
              ref={primaryButtonRef}
              variant="primary"
              icon={<IconSound size={16} />}
              onClick={handleTogglePlay}
            >
              {playing ? "暂停试听" : "试听"}
            </Button>
            <Button
              variant="secondary"
              icon={<IconMic size={16} />}
              onClick={() => void beginRecording()}
            >
              重录
            </Button>
            <Button variant="ghost" onClick={handleDelete}>
              删除录音
            </Button>
          </>
        ) : null}

        <Button variant="ghost" onClick={handleBack}>
          返回文字
        </Button>
      </div>
    </section>
  );
}
