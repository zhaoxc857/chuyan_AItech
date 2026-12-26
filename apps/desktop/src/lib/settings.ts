"use client";

import { useCallback, useSyncExternalStore } from "react";
import { isTauriShell } from "./desktop";
import { getRuntimeInfo, RUNTIME_EVENT } from "./runtime-info";

export type ThemePreference = "system" | "light" | "dark";
export type ApiMode = "mock" | "live";

export interface AppSettings {
  theme: ThemePreference;
  mode: ApiMode;
  apiBaseUrl: string;
  ttsAutoPlay: boolean;
}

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

export function resolveApiMode(): ApiMode {
  return isTauriShell() ? "live" : "mock";
}

export function resolveDefaultApiBaseUrl(mode: ApiMode = resolveApiMode()): string {
  return mode === "live" ? API_PREFIX : "";
}

/** 打包桌面端只复用当前实例的 API 前缀，绝不固定上一次的端口。 */
export function desktopBaseUrl(raw: string): string | null {
  const value = raw.trim().replace(/\/$/, "");
  if (!raw.trim()) return "";
  return value === API_PREFIX || value === window.location.origin + API_PREFIX ? "" : null;
}

export function usesDesktopProfile(): boolean {
  // desktop:dev 只启动 Next 开发服务器，无本机服务注入。发布壳即使注入晚到，
  // 也要从模块首次同步读取开始限制旧基址，不能先使用缓存里的任意 URL。
  return isTauriShell() && (!!getRuntimeInfo()?.instanceId || process.env.NODE_ENV !== "development");
}

function waitForRuntime(): Promise<void> {
  return new Promise((resolve, reject) => {
    function finish() {
      window.removeEventListener(RUNTIME_EVENT, onRuntime);
      clearTimeout(timer);
    }
    function onRuntime() {
      if (!getRuntimeInfo()?.instanceId) return;
      finish();
      resolve();
    }
    const timer = setTimeout(() => {
      finish();
      reject(new Error("未收到桌面实例信息"));
    }, 4000);
    window.addEventListener(RUNTIME_EVENT, onRuntime);
  });
}

/** 逐项复制，禁止将多余字段、凭据或任意 URL 一并迁移。 */
function sanitize(value: Partial<AppSettings>): AppSettings {
  const base = typeof value.apiBaseUrl === "string" ? value.apiBaseUrl.trim() : "";
  return {
    theme: value.theme === "light" || value.theme === "dark" ? value.theme : "system",
    mode: value.mode === "live" || value.mode === "mock" ? value.mode : resolveApiMode(),
    apiBaseUrl: usesDesktopProfile() ? desktopBaseUrl(base) ?? "" : base,
    ttsAutoPlay: value.ttsAutoPlay === true,
  };
}

function readCache(): AppSettings | null {
  if (typeof window === "undefined") return null;
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    const value = raw && JSON.parse(raw);
    return value?.version === SETTINGS_VERSION ? sanitize(value) : null;
  } catch {
    return null;
  }
}

function writeCache(next: AppSettings): void {
  if (typeof window === "undefined" || usesDesktopProfile()) return;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify({ version: SETTINGS_VERSION, ...next }));
  } catch {
    // 禁用 localStorage 不影响桌面档案。
  }
}

function clearLegacyCache(): void {
  // 桌面档案已持久化后，只清理旧设置键，绝不读写模拟账号、会话或练习记录。
  try {
    window.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // 禁用本地存储时仍以档案文件为准。
  }
}

export function applyTheme(preference: ThemePreference): void {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  if (preference === "system") root.removeAttribute(THEME_ATTRIBUTE);
  else root.setAttribute(THEME_ATTRIBUTE, preference);
}

// 浏览器和桌面首屏仍可同步读当前来源缓存。桌面端等待档案恢复后才允许登录。
let current = readCache() ?? sanitize({});
let loading: Promise<AppSettings> | undefined;
let saving = Promise.resolve();
let saveFailed = false;
const listeners = new Set<(next: AppSettings) => void>();

function notify(): void {
  listeners.forEach((listener) => listener(current));
}

function commit(next: AppSettings): void {
  current = next;
  applyTheme(next.theme);
  writeCache(next);
  notify();
}

async function profileRequest(next?: AppSettings): Promise<Response> {
  const runtime = getRuntimeInfo();
  if (!runtime?.instanceId || window.location.origin !== `http://127.0.0.1:${runtime.port}`) {
    throw new Error("桌面实例与当前地址不一致");
  }
  // 与业务客户端隔离，mock 下也只和同源桌面进程交换界面偏好。
  const response = await fetch("/desktop/preferences", {
    method: next ? "PUT" : "GET",
    credentials: "omit",
    mode: "same-origin",
    cache: "no-store",
    redirect: "error",
    referrerPolicy: "origin",
    signal: AbortSignal.timeout(4000),
    keepalive: !!next,
    headers: {
      "X-Career-Instance": runtime.instanceId,
      ...(next ? { "Content-Type": "application/json" } : {}),
    },
    body: next ? JSON.stringify({ version: SETTINGS_VERSION, ...sanitize(next) }) : undefined,
  });
  if (!response.ok || response.headers.get("X-Career-Instance") !== runtime.instanceId) {
    throw new Error("桌面偏好读写失败");
  }
  return response;
}

function saveProfile(next: AppSettings): Promise<void> {
  // 连续操作按修改顺序落盘，较慢的旧请求不能覆盖新设置。
  saving = saving.then(async () => {
    const failed = await profileRequest(next).then(() => false, () => true);
    if (!failed) clearLegacyCache();
    if (saveFailed !== failed) {
      saveFailed = failed;
      notify();
    }
  });
  return saving;
}

async function restoreProfile(): Promise<AppSettings> {
  applyTheme(current.theme);
  if (!usesDesktopProfile()) return current;
  const before = current;
  if (!getRuntimeInfo()?.instanceId) await waitForRuntime();
  const cached = readCache();
  const saved = await (await profileRequest()).json();
  if (current !== before) return current;
  if (saved === null) {
    // 首次打开新端口且没有旧设置时不写默认值，回到原端口仍可迁移。
    if (cached) {
      commit(cached);
      await saveProfile(cached);
    }
  } else {
    if (saved?.version !== SETTINGS_VERSION || !["live", "mock"].includes(saved.mode)) {
      throw new Error("无法识别桌面偏好");
    }
    commit(sanitize(saved));
    clearLegacyCache();
  }
  return current;
}

export function bootstrapSettings(): Promise<AppSettings> {
  return loading ??= restoreProfile().catch((error) => {
    loading = undefined;
    throw error;
  });
}

export function getSettings(): AppSettings {
  return current;
}

export function updateSettings(patch: Partial<AppSettings>): AppSettings {
  const next = sanitize({ ...current, ...patch });
  commit(next);
  if (usesDesktopProfile()) void saveProfile(next);
  return next;
}

export function subscribeSettings(listener: (next: AppSettings) => void): () => void {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

export function apiMode(): ApiMode {
  return current.mode;
}

export function getApiBaseUrl(): string {
  if (current.mode === "mock") return "";
  return current.apiBaseUrl || resolveDefaultApiBaseUrl("live");
}

export function useSettings() {
  const settings = useSyncExternalStore(subscribeSettings, getSettings, () => DEFAULTS);
  const profileSaveFailed = useSyncExternalStore(subscribeSettings, () => saveFailed, () => false);
  const setTheme = useCallback((theme: ThemePreference) => { updateSettings({ theme }); }, []);
  const setMode = useCallback((mode: ApiMode) => { updateSettings({ mode }); }, []);
  const setApiBaseUrl = useCallback((apiBaseUrl: string) => { updateSettings({ apiBaseUrl }); }, []);
  const setTtsAutoPlay = useCallback((ttsAutoPlay: boolean) => { updateSettings({ ttsAutoPlay }); }, []);
  return { ...settings, profileSaveFailed, setTheme, setMode, setApiBaseUrl, setTtsAutoPlay };
}
