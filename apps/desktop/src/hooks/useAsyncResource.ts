"use client";

/**
 * 极简异步资源 hook：页面只依赖 `api` 对象，不再依赖任何本地样例数据。
 * 覆盖 design.md §5.5 的加载 / 错误 / 空态三态。
 */
import { useCallback, useEffect, useReducer, useState } from "react";

export interface AsyncResource<T> {
  data: T | null;
  loading: boolean;
  error: unknown;
  /** 重新执行（错误态「重试」按钮用）。 */
  reload: () => void;
}

type State<T> =
  | { status: "loading"; data: null; error: null }
  | { status: "ready"; data: T; error: null }
  | { status: "error"; data: null; error: unknown };

type Action<T> =
  | { type: "load" }
  | { type: "done"; data: T }
  | { type: "fail"; error: unknown };

function reducer<T>(state: State<T>, action: Action<T>): State<T> {
  switch (action.type) {
    case "load":
      return { status: "loading", data: null, error: null };
    case "done":
      return { status: "ready", data: action.data, error: null };
    case "fail":
      return { status: "error", data: null, error: action.error };
    default:
      return state;
  }
}

export function useAsyncResource<T>(
  load: () => Promise<T>,
  deps: readonly unknown[],
): AsyncResource<T> {
  const [state, dispatch] = useReducer(reducer<T>, undefined, () => ({
    status: "loading" as const,
    data: null,
    error: null,
  }));
  const [nonce, setNonce] = useState(0);

  const reload = useCallback(() => setNonce((value) => value + 1), []);

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      dispatch({ type: "load" });
      try {
        const result = await load();
        if (!cancelled) dispatch({ type: "done", data: result });
      } catch (cause) {
        if (!cancelled) dispatch({ type: "fail", error: cause });
      }
    })();
    return () => {
      cancelled = true;
    };
    // load 由调用方按 deps 重建；nonce 用于手动重试。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, nonce]);

  return {
    data: state.data,
    loading: state.status === "loading",
    error: state.error,
    reload,
  };
}
