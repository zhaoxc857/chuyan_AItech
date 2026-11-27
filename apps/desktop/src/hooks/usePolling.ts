"use client";

/** 有上限的轮询；手动刷新会恢复已停止的循环，旧请求不会覆盖新一轮结果。 */
import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { ApiError } from "@/api/client";
import { POLL_INITIAL_MS, POLL_MAX_MS } from "@/constants";

export interface PollingOptions<T> {
  fn: () => Promise<T>;
  isTerminal: (result: T) => boolean;
  onResult: (result: T) => void;
  onError?: (error: unknown) => void;
  onStop?: (reason: "terminal" | "error-limit" | "manual") => void;
  initialIntervalMs?: number;
  maxIntervalMs?: number;
  maxConsecutiveErrors?: number;
}

export interface PollingController {
  running: boolean;
  start: () => void;
  stop: (reason?: "manual") => void;
  /** 立即刷新；已到终态或连续错误上限时开启新一轮轮询。 */
  pollNow: () => void;
}

export function usePolling<T>(options: PollingOptions<T>): PollingController {
  const [running, setRunning] = useState(false);
  const [cycle, nextCycle] = useReducer((value: number) => value + 1, 0);
  const initial = options.initialIntervalMs ?? POLL_INITIAL_MS;
  const max = options.maxIntervalMs ?? POLL_MAX_MS;
  const maxErrors = options.maxConsecutiveErrors ?? 8;
  const optionsRef = useRef(options);
  useEffect(() => {
    optionsRef.current = options;
  });

  const controlRef = useRef<{
    stop: (reason: "terminal" | "error-limit" | "manual") => void;
    pollNow: () => void;
  } | null>(null);

  useEffect(() => {
    if (!running) return;
    let timer: ReturnType<typeof setTimeout> | null = null;
    let interval = initial;
    let stopped = false;
    let inFlight = false;
    let refreshRequested = false;
    let errorStreak = 0;

    const clearTimer = (): void => {
      if (timer !== null) clearTimeout(timer);
      timer = null;
    };
    const scheduleNext = (delay: number): void => {
      clearTimer();
      timer = setTimeout(() => void tick(), delay);
    };
    const stop = (reason: "terminal" | "error-limit" | "manual"): void => {
      if (stopped) return;
      stopped = true;
      clearTimer();
      document.removeEventListener("visibilitychange", onVisibilityChange);
      controlRef.current = null;
      setRunning(false);
      optionsRef.current.onStop?.(reason);
    };
    const tick = async (): Promise<void> => {
      if (stopped || inFlight) return;
      if (document.visibilityState === "hidden") {
        scheduleNext(interval);
        return;
      }
      inFlight = true;
      try {
        const result = await optionsRef.current.fn();
        if (stopped) return;
        errorStreak = 0;
        optionsRef.current.onResult(result);
        if (optionsRef.current.isTerminal(result)) {
          stop("terminal");
          return;
        }
        interval = Math.min(Math.round(interval * 1.5), max);
      } catch (error) {
        if (stopped) return;
        errorStreak += 1;
        interval = error instanceof ApiError && (error.retryAfterSeconds ?? 0) > 0
          ? Math.max(error.retryAfterSeconds! * 1000, 250)
          : Math.min(Math.round(interval * 1.5), max);
        optionsRef.current.onError?.(error);
        if (errorStreak >= maxErrors) {
          stop("error-limit");
          return;
        }
      } finally {
        inFlight = false;
      }
      if (!stopped) {
        scheduleNext(refreshRequested ? 0 : interval);
        refreshRequested = false;
      }
    };
    const pollNow = (): void => {
      // 请求尚未结束时只登记刷新，避免并行请求以旧状态覆盖新状态。
      if (inFlight) refreshRequested = true;
      else scheduleNext(0);
    };
    const onVisibilityChange = (): void => {
      if (document.visibilityState === "visible" && !stopped) pollNow();
    };
    controlRef.current = { stop, pollNow };
    document.addEventListener("visibilitychange", onVisibilityChange);
    scheduleNext(0);

    return () => {
      stopped = true;
      clearTimer();
      document.removeEventListener("visibilitychange", onVisibilityChange);
      controlRef.current = null;
    };
  }, [running, cycle, initial, max, maxErrors]);

  const start = useCallback(() => {
    setRunning(true);
    // 即使 stop/start 在同一批更新里，也必须创建新的循环。
    nextCycle();
  }, []);
  const stop = useCallback((reason: "manual" = "manual") => {
    controlRef.current?.stop(reason);
    setRunning(false);
  }, []);
  const pollNow = useCallback(() => {
    if (controlRef.current) controlRef.current.pollNow();
    else start();
  }, [start]);

  return { running, start, stop, pollNow };
}
