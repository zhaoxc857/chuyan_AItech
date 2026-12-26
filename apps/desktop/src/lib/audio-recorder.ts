import { AUDIO_MAX_BYTES, AUDIO_MAX_SECONDS } from "@/constants";

export const SUPPORTED_AUDIO_MIME_TYPES = [
  "audio/wav",
  "audio/x-wav",
  "audio/wave",
  "audio/webm",
  "audio/ogg",
  "audio/mp4",
  "audio/x-m4a",
  "audio/m4a",
  "audio/mpeg",
  "audio/mp3",
] as const;

export const SUPPORTED_AUDIO_EXTENSIONS = new Set(["wav", "webm", "ogg", "m4a", "mp4", "mp3"]);

export const AUDIO_FILE_ACCEPT =
  "audio/wav,audio/webm,audio/ogg,audio/mp4,audio/mpeg,.wav,.webm,.ogg,.m4a,.mp3";

export interface RecordedAudio {
  blob: Blob;
  file: File;
  durationMs: number;
  mimeType: string;
}

export type AudioValidationResult =
  | { ok: true; durationMs: number }
  | { ok: false; message: string };

export function extensionOf(filename: string): string {
  const dot = filename.lastIndexOf(".");
  return dot >= 0 ? filename.slice(dot + 1).toLowerCase() : "";
}

export function isSupportedAudioFile(file: Pick<File, "type" | "name">): boolean {
  const mime = (file.type || "").split(";")[0].trim().toLowerCase();
  if (mime && (SUPPORTED_AUDIO_MIME_TYPES as readonly string[]).includes(mime)) return true;
  const ext = extensionOf(file.name || "");
  return SUPPORTED_AUDIO_EXTENSIONS.has(ext);
}

/** 解析 RIFF/WAVE 文件头并返回时长（毫秒），非合法 WAV 返回 null。 */
export function parseWavDurationMs(buffer: ArrayBuffer): number | null {
  if (buffer.byteLength < 44) return null;
  const view = new DataView(buffer);
  const tag = (offset: number): string =>
    String.fromCharCode(
      view.getUint8(offset),
      view.getUint8(offset + 1),
      view.getUint8(offset + 2),
      view.getUint8(offset + 3),
    );
  if (tag(0) !== "RIFF" || tag(8) !== "WAVE") return null;

  let offset = 12;
  let byteRate = 0;
  let dataSize: number | null = null;
  let dataBodyStart = -1;
  while (offset + 8 <= buffer.byteLength) {
    const chunkId = tag(offset);
    const chunkSize = view.getUint32(offset + 4, true);
    const bodyStart = offset + 8;
    if (chunkId === "fmt " && chunkSize >= 16 && bodyStart + 16 <= buffer.byteLength) {
      byteRate = view.getUint32(bodyStart + 8, true);
    } else if (chunkId === "data") {
      dataBodyStart = bodyStart;
      dataSize = chunkSize === 0xffffffff ? Math.max(0, buffer.byteLength - bodyStart) : chunkSize;
      break;
    }
    offset = bodyStart + chunkSize + (chunkSize % 2);
  }
  if (!byteRate || dataSize === null || dataSize <= 0 || dataBodyStart < 0) return null;
  const availableBytes = Math.min(dataSize, Math.max(0, buffer.byteLength - dataBodyStart));
  if (availableBytes <= 0) return null;
  return Math.max(1, Math.round((availableBytes / byteRate) * 1000));
}

type MediaProbeResult =
  | { status: "ok"; durationMs: number }
  | { status: "unprobed" }
  | { status: "invalid" };

async function probeMediaElementDurationMs(file: File): Promise<MediaProbeResult> {
  if (typeof document === "undefined" || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") {
    return { status: "unprobed" };
  }
  const objectUrl = URL.createObjectURL(file);
  try {
    return await new Promise<MediaProbeResult>((resolve) => {
      const audio = document.createElement("audio");
      let settled = false;
      const finish = (value: MediaProbeResult): void => {
        if (settled) return;
        settled = true;
        audio.onloadedmetadata = null;
        audio.onerror = null;
        resolve(value);
      };
      const timer = setTimeout(() => finish({ status: "invalid" }), 2500);
      audio.preload = "metadata";
      audio.onloadedmetadata = () => {
        clearTimeout(timer);
        if (audio.duration === Infinity) {
          finish({ status: "unprobed" });
          return;
        }
        finish(
          Number.isFinite(audio.duration) && audio.duration > 0
            ? { status: "ok", durationMs: Math.round(audio.duration * 1000) }
            : { status: "invalid" },
        );
      };
      audio.onerror = () => {
        clearTimeout(timer);
        finish({ status: "invalid" });
      };
      audio.src = objectUrl;
    });
  } finally {
    URL.revokeObjectURL(objectUrl);
  }
}

export async function validateAudioFile(file: File): Promise<AudioValidationResult> {
  if (file.size === 0) {
    return { ok: false, message: "音频文件为空，请重新选择或录制。" };
  }
  if (file.size > AUDIO_MAX_BYTES) {
    return { ok: false, message: "音频文件超过 8 MiB 上限，请缩短录音或选择更小的文件。" };
  }
  if (!isSupportedAudioFile(file)) {
    return { ok: false, message: "音频格式不受支持，请上传 WAV、WebM、OGG、MP4/M4A 或 MP3 文件。" };
  }
  const mime = (file.type || "").split(";")[0].trim().toLowerCase();
  const ext = extensionOf(file.name || "");
  if (mime === "audio/wav" || mime === "audio/x-wav" || mime === "audio/wave" || ext === "wav") {
    const buffer = await file.arrayBuffer();
    const durationMs = parseWavDurationMs(buffer);
    if (durationMs === null) {
      return { ok: false, message: "WAV 文件头无效或已损坏，请重新录制或选择其他音频。" };
    }
    if (durationMs > AUDIO_MAX_SECONDS * 1000) {
      return { ok: false, message: `录音超过 ${AUDIO_MAX_SECONDS} 秒上限，请缩短后重传。` };
    }
    return { ok: true, durationMs };
  }

  const probed = await probeMediaElementDurationMs(file);
  if (probed.status === "invalid") {
    return { ok: false, message: "音频文件无法解析或已损坏，请重新录制或选择其他音频文件。" };
  }
  if (probed.status === "ok" && probed.durationMs > AUDIO_MAX_SECONDS * 1000) {
    return { ok: false, message: `录音超过 ${AUDIO_MAX_SECONDS} 秒上限，请缩短后重传。` };
  }
  return { ok: true, durationMs: probed.status === "ok" ? probed.durationMs : 0 };
}

function sanitizePcmSample(value: number): number {
  if (!Number.isFinite(value)) return 0;
  return Math.max(-1, Math.min(1, value));
}

function writeAscii(view: DataView, offset: number, text: string): void {
  for (let i = 0; i < text.length; i += 1) {
    view.setUint8(offset + i, text.charCodeAt(i));
  }
}

/** 将单声道浮点采样重采样并编码为 16 kHz / 16-bit PCM WAV（单声道，32 KB/s）。 */
export function encodePcm16Wav(samples: Float32Array, sourceSampleRate: number, targetSampleRate = 16000): Blob {
  const safeRate = sourceSampleRate > 0 ? sourceSampleRate : targetSampleRate;
  const targetLength = Math.max(1, Math.round((samples.length * targetSampleRate) / safeRate));
  const dataSize = targetLength * 2;
  const buffer = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buffer);

  writeAscii(view, 0, "RIFF");
  view.setUint32(4, 36 + dataSize, true);
  writeAscii(view, 8, "WAVE");
  writeAscii(view, 12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, targetSampleRate, true);
  view.setUint32(28, targetSampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeAscii(view, 36, "data");
  view.setUint32(40, dataSize, true);

  const ratio = samples.length / targetLength;
  for (let i = 0; i < targetLength; i += 1) {
    let sample = 0;
    if (samples.length > 0) {
      const srcPos = i * ratio;
      const idx0 = Math.min(samples.length - 1, Math.floor(srcPos));
      const idx1 = Math.min(samples.length - 1, idx0 + 1);
      const frac = srcPos - idx0;
      const s0 = sanitizePcmSample(samples[idx0]);
      sample = frac === 0 ? s0 : s0 * (1 - frac) + sanitizePcmSample(samples[idx1]) * frac;
    }
    const clamped = Math.max(-1, Math.min(1, sample));
    view.setInt16(44 + i * 2, clamped < 0 ? Math.round(clamped * 0x8000) : Math.round(clamped * 0x7fff), true);
  }
  return new Blob([buffer], { type: "audio/wav" });
}

export function mapRecorderError(error: unknown): string {
  if (error instanceof DOMException || (error instanceof Error && "name" in error)) {
    const name = error.name;
    if (name === "NotAllowedError" || name === "PermissionDeniedError" || name === "SecurityError") {
      return "未获得麦克风权限，请在系统或浏览器设置中允许访问后重试，或直接上传音频文件。";
    }
    if (name === "NotFoundError" || name === "DevicesNotFoundError") {
      return "未检测到可用麦克风设备，可连接麦克风或直接上传音频文件。";
    }
    if (name === "NotReadableError" || name === "TrackStartError") {
      return "麦克风正被其他程序占用，请关闭占用后重试。";
    }
  }
  return error instanceof Error && error.message
    ? error.message
    : "当前环境不支持麦克风录音，请直接上传音频文件或改用文字作答。";
}

export interface VoiceRecorderHandle {
  start(): Promise<void>;
  stop(): Promise<RecordedAudio>;
  dispose(): void;
}

export interface MicrophoneLevel {
  level: number;
  quietMs: number;
  heardSound: boolean;
}

export const SILENCE_STOP_MS = 3000;

export function createVoiceRecorder(options: {
  onTick?: (elapsedMs: number) => void;
  onMaxDuration?: (recorded: RecordedAudio) => void;
  onAutomaticStop?: (recorded: RecordedAudio, reason: "silence" | "background" | "limit") => void;
  stopOnSilence?: () => boolean;
  onLevel?: (level: MicrophoneLevel) => void;
  onSamples?: (frame: Float32Array, sampleRate: number, audible: boolean) => void;
  onCaptureEnd?: () => void;
  onError?: (message: string) => void;
} = {}): VoiceRecorderHandle {
  let stream: MediaStream | null = null;
  let audioCtx: AudioContext | null = null;
  let sourceNode: MediaStreamAudioSourceNode | null = null;
  let processorNode: ScriptProcessorNode | null = null;
  let tickTimer: ReturnType<typeof setInterval> | null = null;
  let chunks: Float32Array[] = [];
  let startedAt = 0;
  let active = false;
  let stopPromise: Promise<RecordedAudio> | null = null;
  let opGen = 0;

  function finish(reason: "silence" | "background" | "limit"): void {
    if (!active || stopPromise) return;
    void stop().then(
      recorded => {
        if (options.onAutomaticStop) options.onAutomaticStop(recorded, reason);
        else if (reason === "limit") options.onMaxDuration?.(recorded);
      },
      cause => options.onError?.(mapRecorderError(cause)),
    );
  }

  function leavePage(): void {
    if (active) finish("background");
    else {
      // 权限弹窗或音频上下文仍在准备时离开，迟到的设备授权也要立即释放。
      cleanup();
      options.onError?.("页面已切到后台，已取消启动录音。");
    }
  }

  function visibilityChanged(): void {
    if (document.visibilityState === "hidden") leavePage();
  }

  function cleanup(): void {
    opGen += 1;
    if (typeof document !== "undefined") document.removeEventListener?.("visibilitychange", visibilityChanged);
    if (typeof window !== "undefined") window.removeEventListener?.("pagehide", leavePage);
    if (tickTimer !== null) {
      clearInterval(tickTimer);
      tickTimer = null;
    }
    if (processorNode) {
      processorNode.onaudioprocess = null;
      try { processorNode.disconnect(); } catch { /* ignore */ }
      processorNode = null;
    }
    if (sourceNode) {
      try { sourceNode.disconnect(); } catch { /* ignore */ }
      sourceNode = null;
    }
    if (stream) {
      for (const track of stream.getTracks()) {
        try { track.stop(); } catch { /* ignore */ }
      }
      stream = null;
    }
    if (audioCtx) {
      const closing = audioCtx;
      audioCtx = null;
      void closing.close().catch(() => {});
    }
    active = false;
    options.onCaptureEnd?.();
  }

  async function stop(): Promise<RecordedAudio> {
    if (stopPromise) return stopPromise;
    stopPromise = (async () => {
      const elapsedMs = startedAt > 0 ? Math.max(1, Date.now() - startedAt) : 0;
      const sampleRate = audioCtx?.sampleRate ?? 16000;
      const collected = chunks;
      chunks = [];
      cleanup();

      const totalLen = collected.reduce((sum, c) => sum + c.length, 0);
      if (totalLen === 0) {
        throw new Error("未采集到有效音频数据，请确认麦克风权限与设备后重试。");
      }
      const merged = new Float32Array(Math.min(totalLen, Math.floor(sampleRate * AUDIO_MAX_SECONDS)));
      let offset = 0;
      for (const chunk of collected) {
        const samples = chunk.subarray(0, merged.length - offset);
        merged.set(samples, offset);
        offset += samples.length;
        if (offset === merged.length) break;
      }
      const blob = encodePcm16Wav(merged, sampleRate, 16000);
      if (blob.size > AUDIO_MAX_BYTES) {
        throw new Error("录音超过 8 MiB 上限，请缩短录音后重试。");
      }
      const durationMs = Math.min(AUDIO_MAX_SECONDS * 1000, Math.max(elapsedMs, Math.round((merged.length / sampleRate) * 1000)));
      const file = new File([blob], "recording.wav", { type: "audio/wav" });
      return { blob, file, durationMs, mimeType: "audio/wav" };
    })();
    return stopPromise;
  }

  return {
    async start(): Promise<void> {
      if (active) return;
      if (typeof navigator === "undefined" || !navigator.mediaDevices?.getUserMedia) {
        throw new Error("当前环境不支持麦克风录音，请直接上传音频文件或改用文字作答。");
      }
      const Ctx =
        typeof window !== "undefined"
          ? (window.AudioContext ?? (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext)
          : undefined;
      if (!Ctx) {
        throw new Error("当前浏览器不支持音频采集上下文，请直接上传音频文件。");
      }
      const myGen = ++opGen;
      try {
        stopPromise = null;
        if (typeof document !== "undefined") {
          if (document.visibilityState === "hidden") throw new Error("请回到当前页面后再录音。");
          document.addEventListener?.("visibilitychange", visibilityChanged);
        }
        window.addEventListener?.("pagehide", leavePage);
        const acquiredStream = await navigator.mediaDevices.getUserMedia({ audio: true });
        if (myGen !== opGen) {
          for (const track of acquiredStream.getTracks()) {
            try { track.stop(); } catch { /* ignore */ }
          }
          return;
        }
        stream = acquiredStream;
        audioCtx = new Ctx();
        if (audioCtx.state === "suspended" && typeof audioCtx.resume === "function") {
          await audioCtx.resume();
          if (myGen !== opGen) {
            return;
          }
        }
        if (myGen !== opGen) {
          return;
        }
        sourceNode = audioCtx.createMediaStreamSource(stream);
        processorNode = audioCtx.createScriptProcessor(4096, 1, 1);
        chunks = [];
        startedAt = Date.now();
        active = true;
        const rate = audioCtx.sampleRate;
        let soundSamples = 0;
        let quietSamples = 0;
        let heardSound = false;
        processorNode.onaudioprocess = (event) => {
          if (!active) return;
          const channel = event.inputBuffer.getChannelData(0);
          chunks.push(new Float32Array(channel));
          if (!options.onLevel && !options.stopOnSilence && !options.onSamples) return;
          let energy = 0;
          for (const value of channel) energy += value * value;
          const rms = Math.sqrt(energy / Math.max(channel.length, 1));
          // -40 dBFS 附近视为低音量，用采样数计时，避免定时器卡顿导致误停。
          const audible = rms >= 0.01;
          soundSamples = audible ? soundSamples + channel.length : 0;
          quietSamples = audible ? 0 : quietSamples + channel.length;
          heardSound ||= soundSamples >= rate * 0.25;
          const quietMs = Math.floor(quietSamples * 1000 / rate);
          const db = 20 * Math.log10(Math.max(rms, 0.001));
          const level = Math.min(100, Math.max(0, Math.round((db + 60) / 0.6)));
          options.onLevel?.({ level, quietMs, heardSound });
          options.onSamples?.(channel, rate, audible);
          if (heardSound && quietMs >= SILENCE_STOP_MS && options.stopOnSilence?.()) finish("silence");
        };
        sourceNode.connect(processorNode);
        processorNode.connect(audioCtx.destination);
        tickTimer = setInterval(() => {
          const elapsed = Date.now() - startedAt;
          options.onTick?.(elapsed);
          if (elapsed >= AUDIO_MAX_SECONDS * 1000) finish("limit");
        }, 250);
      } catch (cause) {
        if (myGen === opGen) {
          cleanup();
        }
        throw new Error(mapRecorderError(cause));
      }
    },
    stop,
    dispose: () => {
      chunks = [];
      cleanup();
    },
  };
}
