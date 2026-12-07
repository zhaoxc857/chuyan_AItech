"use client";

import { useEffect, useState } from "react";
import { ApiError, api } from "@/api/client";
import { errorGuidance } from "@/utils/errors";
import type { TtsSynthesizeRequest } from "@/types/models";

export type TtsTarget =
  | { key: string; source: "opening" }
  | { key: string; source: "turn"; turnId: string };

export type TtsPlayerStatus = "idle" | "loading" | "playing" | "error";

export interface TtsPlayerState {
  status: TtsPlayerStatus;
  activeKey: string | null;
  errorMessage: string | null;
  errorKey: string | null;
}

export interface TtsPlayerDeps {
  synthesize?: (
    sessionId: string,
    input: TtsSynthesizeRequest,
    options?: { signal?: AbortSignal },
  ) => Promise<{ audio: Blob; provider: string | null }>;
  createAudio?: (src: string) => HTMLAudioElement;
  createObjectUrl?: (blob: Blob) => string;
  revokeObjectUrl?: (url: string) => void;
}

export interface TtsPlayerController {
  getState: () => TtsPlayerState;
  subscribe: (listener: (state: TtsPlayerState) => void) => () => void;
  play: (sessionId: string, target: TtsTarget) => Promise<void>;
  stop: () => void;
  toggle: (sessionId: string, target: TtsTarget) => void;
}

const IDLE_STATE: TtsPlayerState = {
  status: "idle",
  activeKey: null,
  errorMessage: null,
  errorKey: null,
};

function toFriendlyTtsError(error: unknown): string {
  if (error instanceof ApiError) {
    return `${error.message}${errorGuidance(error.code)}`;
  }
  return "本地语音播报暂不可用，角色台词文字仍可正常阅读。";
}

export function createTtsPlayer(deps: TtsPlayerDeps = {}): TtsPlayerController {
  let state: TtsPlayerState = { ...IDLE_STATE };
  let generation = 0;
  let abortController: AbortController | null = null;
  let currentAudio: HTMLAudioElement | null = null;
  let currentObjectUrl: string | null = null;
  const listeners = new Set<(next: TtsPlayerState) => void>();

  const emit = (next: TtsPlayerState): void => {
    state = next;
    listeners.forEach((listener) => listener(next));
  };

  const cleanupMedia = (): void => {
    if (currentAudio) {
      currentAudio.onended = null;
      currentAudio.onerror = null;
      try {
        currentAudio.pause();
      } catch {
        /* ignore */
      }
      try {
        if (typeof currentAudio.removeAttribute === "function") {
          currentAudio.removeAttribute("src");
        }
        if (typeof currentAudio.load === "function") {
          currentAudio.load();
        }
      } catch {
        /* ignore */
      }
      currentAudio = null;
    }
    if (currentObjectUrl) {
      const revoke =
        deps.revokeObjectUrl ??
        (typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function"
          ? (url: string) => URL.revokeObjectURL(url)
          : undefined);
      try {
        revoke?.(currentObjectUrl);
      } catch {
        /* ignore */
      }
      currentObjectUrl = null;
    }
  };

  const stop = (): void => {
    generation += 1;
    if (abortController) {
      abortController.abort();
      abortController = null;
    }
    cleanupMedia();
    if (
      state.status !== "idle" ||
      state.activeKey !== null ||
      state.errorMessage !== null ||
      state.errorKey !== null
    ) {
      emit({ ...IDLE_STATE });
    }
  };

  const play = async (sessionId: string, target: TtsTarget): Promise<void> => {
    stop();
    const token = ++generation;
    const controller = typeof AbortController !== "undefined" ? new AbortController() : null;
    abortController = controller;
    emit({
      status: "loading",
      activeKey: target.key,
      errorMessage: null,
      errorKey: null,
    });

    let audioEl: HTMLAudioElement | null = null;
    try {
      const synthesize = deps.synthesize ?? api.synthesizeSessionTts;
      const body: TtsSynthesizeRequest =
        target.source === "opening"
          ? { source: "opening" }
          : { source: "turn", turn_id: target.turnId };
      const { audio } = await synthesize(sessionId, body, { signal: controller?.signal });
      if (token !== generation || controller?.signal.aborted) return;
      abortController = null;

      const makeUrl =
        deps.createObjectUrl ??
        (typeof URL !== "undefined" && typeof URL.createObjectURL === "function"
          ? (blob: Blob) => URL.createObjectURL(blob)
          : undefined);
      if (!makeUrl) {
        throw new Error("URL.createObjectURL unavailable");
      }
      const objectUrl = makeUrl(audio);
      if (token !== generation || controller?.signal.aborted) {
        try {
          (deps.revokeObjectUrl ?? URL.revokeObjectURL)(objectUrl);
        } catch {
          /* ignore */
        }
        return;
      }

      const audioFactory =
        deps.createAudio ??
        (typeof Audio !== "undefined" ? (src: string) => new Audio(src) : undefined);
      if (!audioFactory) {
        try {
          (deps.revokeObjectUrl ?? URL.revokeObjectURL)(objectUrl);
        } catch {
          /* ignore */
        }
        throw new Error("HTMLAudioElement unavailable");
      }

      audioEl = audioFactory(objectUrl);
      currentObjectUrl = objectUrl;
      currentAudio = audioEl;

      audioEl.onended = () => {
        if (token !== generation || currentAudio !== audioEl) return;
        cleanupMedia();
        emit({ ...IDLE_STATE });
      };
      audioEl.onerror = () => {
        if (token !== generation || currentAudio !== audioEl) return;
        cleanupMedia();
        emit({
          status: "error",
          activeKey: null,
          errorMessage: "音频播放失败，角色台词文字仍可正常阅读。",
          errorKey: target.key,
        });
      };

      const playPromise = audioEl.play();
      if (playPromise && typeof playPromise.then === "function") {
        await playPromise;
      }
      if (token !== generation || currentAudio !== audioEl) {
        if (currentAudio === audioEl) {
          try {
            audioEl.pause();
          } catch {
            /* ignore */
          }
          cleanupMedia();
        }
        return;
      }
      emit({
        status: "playing",
        activeKey: target.key,
        errorMessage: null,
        errorKey: null,
      });
    } catch (error) {
      if (token !== generation || controller?.signal.aborted || currentAudio !== audioEl) {
        return;
      }
      abortController = null;
      cleanupMedia();
      emit({
        status: "error",
        activeKey: null,
        errorMessage: toFriendlyTtsError(error),
        errorKey: target.key,
      });
    }
  };

  const toggle = (sessionId: string, target: TtsTarget): void => {
    if (
      state.activeKey === target.key &&
      (state.status === "loading" || state.status === "playing")
    ) {
      stop();
      return;
    }
    void play(sessionId, target);
  };

  return {
    getState: () => state,
    subscribe: (listener) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    play,
    stop,
    toggle,
  };
}

export const ttsPlayer = createTtsPlayer();

export function useTtsPlayer(): TtsPlayerState & {
  play: (sessionId: string, target: TtsTarget) => Promise<void>;
  stop: () => void;
  toggle: (sessionId: string, target: TtsTarget) => void;
} {
  const [state, setState] = useState<TtsPlayerState>(() => ttsPlayer.getState());

  useEffect(() => {
    const unsubscribe = ttsPlayer.subscribe(setState);
    return () => {
      unsubscribe();
      ttsPlayer.stop();
    };
  }, []);

  return {
    ...state,
    play: ttsPlayer.play,
    stop: ttsPlayer.stop,
    toggle: ttsPlayer.toggle,
  };
}
