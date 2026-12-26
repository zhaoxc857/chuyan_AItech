import { encodePcm16Wav } from "@/lib/audio-recorder";
import type { SessionDetail, VoiceCapabilities } from "@/types/models";

export type PreviewVoice = (wav: Blob, signal: AbortSignal) => Promise<{ text: string }>;

export function canPreviewVoice(
  session: SessionDetail, voice: VoiceCapabilities | null, mode: string, apiBaseUrl: string, origin: string,
): boolean {
  if (mode !== "live" || apiBaseUrl !== "" || session.principalKind !== "account" ||
      session.state !== "OPEN" || session.modality !== "voice" || session.controlledMode !== false ||
      voice?.active_asr_mode !== "local" || voice.local_asr_provider !== "local-sherpa" ||
      !voice.local_asr_available || !voice.local_asr_ready || voice.asr_requires_egress_consent !== false) return false;
  try {
    const url = new URL(origin);
    return ["http:", "https:"].includes(url.protocol) && ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname);
  } catch {
    return false;
  }
}

/** 每三秒处理一个新片段。识别忙时跳过本段，不积压，完整录音由录音器单独保留。 */
export function createVoicePreview(recognize: PreviewVoice, onText: (text: string) => void, onError: () => void) {
  let samples: Float32Array | null = null;
  let used = 0;
  let spoken = false;
  let current: AbortController | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let lastStart = -Infinity;
  let closed = false;

  function dispose(): void {
    closed = true;
    clearTimeout(timer);
    current?.abort();
    current = null;
    samples = null;
  }

  function fail(): void {
    if (closed) return;
    dispose();
    onError();
  }

  async function preview(buffer: Float32Array, rate: number): Promise<void> {
    const now = performance.now();
    if (current || now - lastStart < 2000) return;
    const controller = new AbortController();
    current = controller;
    lastStart = now;
    timer = setTimeout(fail, 10_000);
    try {
      const { text } = await recognize(encodePcm16Wav(buffer, rate), controller.signal);
      if (!closed && text.trim()) onText(text.trim());
    } catch {
      fail();
    } finally {
      clearTimeout(timer);
      current = null;
    }
  }

  function push(frame: Float32Array, rate: number, audible: boolean): void {
    if (closed) return;
    if (!Number.isFinite(rate) || rate <= 0) return fail();
    samples ??= new Float32Array(rate * 3);
    let offset = 0;
    while (offset < frame.length && samples && !closed) {
      const n = Math.min(samples.length - used, frame.length - offset);
      samples.set(frame.subarray(offset, offset + n), used);
      used += n;
      offset += n;
      spoken ||= audible;
      if (used === samples.length) {
        if (spoken) void preview(samples, rate);
        used = 0;
        spoken = false;
      }
    }
  }

  return { push, dispose };
}
