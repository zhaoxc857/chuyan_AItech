"use client";

/**
 * aria-live 播报总线（design.md §6.3）。
 *
 * 全局一个 polite 容器 + 一个 assertive 容器（由 AppShell 渲染）。
 * 业务代码在终态与阶段变化处调用 `announce("…")`，无需逐层传参。
 *
 * **只播报**：阶段推进、提交成功、评分完成 / 失败、保存成功、
 * 服务连接状态变化、删除完成。
 * **不播报**：轮询 1–2s 的中间态、码点计数变化、骨架出现。
 * 播报内容是一句完整中文，不播代码或 ID。
 */

import { useCallback, useEffect, useState } from "react";

export type LivePolarity = "polite" | "assertive";

type Listener = (message: string, polarity: LivePolarity) => void;

const listeners = new Set<Listener>();
const timers: Record<LivePolarity, number | undefined> = {
  polite: undefined,
  assertive: undefined,
};

export function announce(message: string, polarity: LivePolarity = "polite"): void {
  listeners.forEach((listener) => listener(message, polarity));
}

/** 订阅播报总线；返回当前两个容器的内容。 */
export function useAnnouncer(): {
  polite: string;
  assertive: string;
} {
  const [polite, setPolite] = useState("");
  const [assertive, setAssertive] = useState("");

  const listener = useCallback((message: string, polarity: LivePolarity) => {
    const set = polarity === "polite" ? setPolite : setAssertive;
    // 先清空再写入：同一句重复播报时读屏仍能捕获到变化。
    set("");
    const show = window.setTimeout(() => set(message), 60);
    if (timers[polarity] !== undefined) window.clearTimeout(timers[polarity]);
    timers[polarity] = window.setTimeout(() => set(""), 8000);
    window.setTimeout(() => window.clearTimeout(show), 100);
  }, []);

  useEffect(() => {
    listeners.add(listener);
    return () => {
      listeners.delete(listener);
    };
  }, [listener]);

  return { polite, assertive };
}
