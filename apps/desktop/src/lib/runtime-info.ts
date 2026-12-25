"use client";

/**
 * 本地服务运行时信息（桌面壳注入）。
 *
 * Tauri 端在每次页面加载前用 `initialization_script` 注入
 * `window.__CAREER_SIM_RUNTIME__`（见 `src-tauri/src/main.rs` 的
 * `runtime_injection_script`），载荷来自 `<数据目录>/runtime.json`：
 *
 * ```json
 * { "port": 8123, "pgPort": 55432, "firstRun": true, "version": "0.1.0", "logPath": "..." }
 * ```
 *
 * 注入脚本同时派发 `career-sim:runtime` CustomEvent，因此这里既支持
 * 「挂载时读一次」，也支持「晚到的事件补一次」——静态导出是多页应用，
 * 每次导航都重新加载文档，不能假设注入一定早于 React 挂载。
 *
 * 浏览器开发环境没有这个全局：返回 null，账号页据此只展示「未检测到本地服务」。
 */

export interface CareerSimRuntime {
  /** 本次启动标识，避免将端口上的其他服务误判为当前桌面实例。 */
  instanceId?: string;
  /** 本地后端 API 端口（UI 与 API 同源：http://127.0.0.1:<port>/）。 */
  port: number;
  /** 内嵌 PostgreSQL 端口。 */
  pgPort: number;
  /** 是否首次运行（用于提示初始化耗时）。 */
  firstRun: boolean;
  /** 平台版本号。 */
  version: string;
  /** 日志目录（排障时给用户路径）。 */
  logPath: string;
  /** 是否因非 ASCII %LOCALAPPDATA% 自动回退至纯 ASCII 数据目录。 */
  dataDirFallback?: boolean;
  /** 回退原因（例如 non_ascii_localappdata）。 */
  reason?: string;
  /** 实际解析并使用的纯 ASCII 数据目录。 */
  resolvedDataDir?: string;
  /** 触发回退前的原始 LOCALAPPDATA 路径。 */
  originalLocalAppData?: string;
}

export const RUNTIME_EVENT = "career-sim:runtime";

function readGlobal(): CareerSimRuntime | null {
  if (typeof window === "undefined") return null;
  const raw = (window as unknown as { __CAREER_SIM_RUNTIME__?: unknown }).__CAREER_SIM_RUNTIME__;
  if (!raw || typeof raw !== "object") return null;
  const value = raw as Partial<CareerSimRuntime>;
  if (typeof value.port !== "number" || typeof value.version !== "string") return null;
  const runtime: CareerSimRuntime = {
    port: value.port,
    pgPort: typeof value.pgPort === "number" ? value.pgPort : 0,
    firstRun: value.firstRun === true,
    version: value.version,
    logPath: typeof value.logPath === "string" ? value.logPath : "",
  };
  if (typeof value.instanceId === "string") runtime.instanceId = value.instanceId;
  if (typeof value.dataDirFallback === "boolean") {
    runtime.dataDirFallback = value.dataDirFallback;
  }
  if (typeof value.reason === "string" && value.reason.length > 0) {
    runtime.reason = value.reason;
  }
  if (typeof value.resolvedDataDir === "string" && value.resolvedDataDir.length > 0) {
    runtime.resolvedDataDir = value.resolvedDataDir;
  }
  if (typeof value.originalLocalAppData === "string" && value.originalLocalAppData.length > 0) {
    runtime.originalLocalAppData = value.originalLocalAppData;
  }
  return runtime;
}

/** 同步读取（可能为 null：非桌面壳或尚未注入）。 */
export function getRuntimeInfo(): CareerSimRuntime | null {
  return readGlobal();
}

export type DesktopStatus = "ready" | "database" | "unavailable" | "unknown";

export async function checkDesktopService(runtime: CareerSimRuntime): Promise<DesktopStatus> {
  if (!runtime.instanceId || window.location.origin !== `http://127.0.0.1:${runtime.port}`) return "unknown";
  try {
    const response = await fetch("/readyz", {
      cache: "no-store", credentials: "omit", redirect: "error", signal: AbortSignal.timeout(4000),
    });
    if (response.headers.get("X-Career-Instance") !== runtime.instanceId) return "unknown";
    const body = await response.json();
    if (response.status === 200 && body.status === "ready") return "ready";
    if (response.status === 503 && body.reason === "database_unavailable") return "database";
    return "unknown";
  } catch {
    return "unavailable";
  }
}

/** 订阅运行时信息；立即用当前值回调一次，注入晚到时再回调。返回退订函数。 */
export function subscribeRuntimeInfo(listener: (info: CareerSimRuntime | null) => void): () => void {
  if (typeof window === "undefined") return () => {};
  const onEvent = (event: Event): void => {
    const detail = (event as CustomEvent<CareerSimRuntime>).detail;
    listener(detail ?? readGlobal());
  };
  window.addEventListener(RUNTIME_EVENT, onEvent);
  listener(readGlobal());
  return () => window.removeEventListener(RUNTIME_EVENT, onEvent);
}
