"use client";

/**
 * 统一设置存储（**全应用唯一 localStorage 键**）+ 桌面模式解析。
 *
 * 取代 t4 的 `app-settings.ts`（当时只是 UI 挂载点）：现在由 api-layer 提供真实实现，
 * 导出的调用面与 t4 完全一致（`useSettings` / `getSettings` / `updateSettings` /
 * `subscribeSettings` / `bootstrapSettings` / `applyTheme` / `ThemePreference`），
 * 因此 AppShell 与账号页无需改动即可切换到统一存储。
 *
 * ## 桌面模式解析（本模块的重点）
 *
 * | 场景 | 模式 | 基址 |
 * | --- | --- | --- |
 * | Tauri 壳内 | `live`（默认） | 同源相对 `/api/v1`——后端在同源端口同时服务 UI 与 API，cookie / CSRF 原生可用 |
 * | 浏览器开发 | `mock`（默认） | 内置 mock（`src/api/mock`），不等后端 |
 * | 任意场景下用户在设置中覆盖 | 覆盖值 | `live` 可填自定义基址（dev 代理或直连场景） |
 *
 * 覆盖与主题共用同一存储键，持久化到 localStorage；`bootstrapSettings()` 在
 * 客户端首次绘制前把主题落到 `<html data-theme>`，避免闪白（design.md §1.10）。
 */

import { useCallback, useEffect, useState } from "react";
import { isTauriShell } from "./desktop";

/* -------------------------------------------------------------------------- */
/* 类型                                                                        */
/* -------------------------------------------------------------------------- */

export type ThemePreference = "system" | "light" | "dark";
export type ApiMode = "mock" | "live";

export interface AppSettings {
  theme: ThemePreference;
  mode: ApiMode;
  /** live 模式自定义基址；空 = 同源相对 `/api/v1`。 */
  apiBaseUrl: string;
  /** 是否在角色发表新台词后自动朗读（默认关闭）。 */
  ttsAutoPlay: boolean;
}

/** 契约公共前缀（contracts/openapi/v1.json servers[0]）。 */
export const API_PREFIX = "/api/v1";
const THEME_ATTRIBUTE = "data-theme";
const STORAGE_KEY = "career-sim.desktop.settings";
const SETTINGS_VERSION = 2;

const DEFAULTS: AppSettings = {
  theme: "system",
  mode: "mock",
  apiBaseUrl: "",
  ttsAutoPlay: false,
};

/* -------------------------------------------------------------------------- */
/* 默认值解析                                                                  */
/* -------------------------------------------------------------------------- */

/**
 * 未覆盖时的默认数据模式：壳内 live（同源），浏览器开发 mock。
 * 这是「桌面场景确定默认模式」的唯一出处，client.ts 也走这里。
 */
export function resolveApiMode(): ApiMode {
  return isTauriShell() ? "live" : "mock";
}

/**
 * 未覆盖时的默认 API 基址。
 *
 * - live：同源相对路径。桌面壳内后端与 UI 同源（同端口），因此用相对基址即可，
 *   cookie 与同源 Origin 校验都原生成立；无需硬编码 127.0.0.1 端口。
 * - mock：不使用网络，返回空串由 mock 分支忽略。
 */
export function resolveDefaultApiBaseUrl(mode: ApiMode = resolveApiMode()): string {
  return mode === "live" ? API_PREFIX : "";
}

/* -------------------------------------------------------------------------- */
/* 持久化                                                                      */
/* -------------------------------------------------------------------------- */

function readSettings(): AppSettings {
  if (typeof window === "undefined") {
    return { theme: DEFAULTS.theme, mode: resolveApiMode(), apiBaseUrl: "", ttsAutoPlay: DEFAULTS.ttsAutoPlay };
  }
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) {
      return { theme: DEFAULTS.theme, mode: resolveApiMode(), apiBaseUrl: "", ttsAutoPlay: DEFAULTS.ttsAutoPlay };
    }
    const parsed = JSON.parse(raw) as Partial<AppSettings> & { version?: number };
    if (parsed.version !== SETTINGS_VERSION) {
      // t4 旧版结构（无 version）或未来版本：丢弃旧值，按当前默认重新解析。
      return { theme: DEFAULTS.theme, mode: resolveApiMode(), apiBaseUrl: "", ttsAutoPlay: DEFAULTS.ttsAutoPlay };
    }
    return {
      theme:
        parsed.theme === "light" || parsed.theme === "dark" || parsed.theme === "system"
          ? parsed.theme
          : DEFAULTS.theme,
      mode: parsed.mode === "live" || parsed.mode === "mock" ? parsed.mode : resolveApiMode(),
      apiBaseUrl:
        typeof parsed.apiBaseUrl === "string" && parsed.apiBaseUrl.trim().length > 0
          ? parsed.apiBaseUrl.trim()
          : "",
      ttsAutoPlay: parsed.ttsAutoPlay === true,
    };
  } catch {
    return { theme: DEFAULTS.theme, mode: resolveApiMode(), apiBaseUrl: "", ttsAutoPlay: DEFAULTS.ttsAutoPlay };
  }
}

function writeSettings(next: AppSettings): void {
  if (typeof window === "undefined") return;
  try {
    window.localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({ version: SETTINGS_VERSION, ...next }),
    );
  } catch {
    /* 隐私模式下 localStorage 不可用时静默降级为内存态 */
  }
}

/** 将主题偏好落到 `<html data-theme>`；system 时移除属性，交由 prefers-color-scheme 决定。 */
export function applyTheme(preference: ThemePreference): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (preference === "system") {
    root.removeAttribute(THEME_ATTRIBUTE);
    return;
  }
  root.setAttribute(THEME_ATTRIBUTE, preference);
}

/* -------------------------------------------------------------------------- */
/* 订阅式单例（供非 React 代码读取，如 api/client.ts）                            */
/* -------------------------------------------------------------------------- */

/**
 * 模块加载期同步读一次 localStorage（t12 finding #2）。
 *
 * **为什么必须在模块顶层读**：`AuthGuard` 在受保护页会先渲染 `GuardFallback`，
 * `AppShell`（因而 `useSettings` 里的 `bootstrapSettings()`）要等 `auth.init()`
 * 完成、`ready` 置 true 之后才挂载。若模块级缓存仍停留在构造时的默认值，那么
 * `auth.init() → api.me() → apiMode()` 读到的是「默认 mock」而不是用户覆盖的
 * 「live」——浏览器下冷加载会被弹回 /login 一次。
 *
 * 放到模块顶层后，任何 import 了本模块的代码（api/client.ts、stores/auth.ts、
 * AuthGuard…）在**第一个 effect 之前**就能读到正确的 mode / apiBaseUrl。
 * SSR（Node）下 `readSettings()` 走 `typeof window === "undefined"` 分支返回默认值，
 * 无副作用；导出调用面完全不变。
 */
let current: AppSettings = readSettings();

const listeners = new Set<(next: AppSettings) => void>();

function commit(next: AppSettings): void {
  current = next;
  writeSettings(next);
  listeners.forEach((listener) => listener(next));
}

export function getSettings(): AppSettings {
  return current;
}

export function updateSettings(patch: Partial<AppSettings>): AppSettings {
  const next = { ...current, ...patch };
  if (patch.theme !== undefined) applyTheme(next.theme);
  commit(next);
  return next;
}

export function subscribeSettings(listener: (next: AppSettings) => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

/** 在客户端首次渲染前同步存储与主题，避免闪白（design.md §1.10）。 */
export function bootstrapSettings(): AppSettings {
  current = readSettings();
  applyTheme(current.theme);
  return current;
}

/* -------------------------------------------------------------------------- */
/* 模式 / 基址读取（api/client.ts 的唯一入口）                                    */
/* -------------------------------------------------------------------------- */

/** 当前数据模式（已应用设置覆盖）。 */
export function apiMode(): ApiMode {
  return getSettings().mode;
}

/** 当前 API 基址（已应用设置覆盖；mock 模式返回空串）。 */
export function getApiBaseUrl(): string {
  const settings = getSettings();
  if (settings.mode === "mock") return "";
  return settings.apiBaseUrl || resolveDefaultApiBaseUrl("live");
}

/* -------------------------------------------------------------------------- */
/* React hook                                                                  */
/* -------------------------------------------------------------------------- */

export function useSettings(): {
  theme: ThemePreference;
  mode: ApiMode;
  apiBaseUrl: string;
  ttsAutoPlay: boolean;
  setTheme: (theme: ThemePreference) => void;
  setMode: (mode: ApiMode) => void;
  setApiBaseUrl: (url: string) => void;
  setTtsAutoPlay: (enabled: boolean) => void;
} {
  const [settings, setSettings] = useState<AppSettings>(() =>
    typeof window === "undefined"
      ? { theme: "system", mode: resolveApiMode(), apiBaseUrl: "", ttsAutoPlay: false }
      : readSettings(),
  );

  useEffect(() => {
    // 首次挂载：把持久化主题落到 <html data-theme>，并同步模块级缓存。
    bootstrapSettings();
    return subscribeSettings((next) => setSettings(next));
  }, []);

  const setTheme = useCallback((theme: ThemePreference) => {
    setSettings(updateSettings({ theme }));
  }, []);

  const setMode = useCallback((mode: ApiMode) => {
    setSettings(updateSettings({ mode }));
  }, []);

  const setApiBaseUrl = useCallback((apiBaseUrl: string) => {
    setSettings(updateSettings({ apiBaseUrl: apiBaseUrl.trim() }));
  }, []);

  const setTtsAutoPlay = useCallback((ttsAutoPlay: boolean) => {
    setSettings(updateSettings({ ttsAutoPlay }));
  }, []);

  return {
    theme: settings.theme,
    mode: settings.mode,
    apiBaseUrl: settings.apiBaseUrl,
    ttsAutoPlay: settings.ttsAutoPlay,
    setTheme,
    setMode,
    setApiBaseUrl,
    setTtsAutoPlay,
  };
}
