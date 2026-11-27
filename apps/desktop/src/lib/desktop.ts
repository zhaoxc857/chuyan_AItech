/**
 * 桌面运行环境探测（纯函数，不涉及任何存储）。
 *
 * 产品形态：Tauri 2 桌面壳内的 WebView 加载本地后端同源地址
 * （http://127.0.0.1:<port>/，静态资源由后端 PLATFORM_UI_DIR 挂载）。
 *
 * 探测不依赖 @tauri-apps/api（该依赖由 Tauri 外壳工程在后续任务引入），
 * 直接读取 WebView 注入的全局标记；壳内两者至少有一个存在。
 */

declare global {
  interface Window {
    /** Tauri v2 内部注入点。 */
    __TAURI_INTERNAL__?: unknown
    /** Tauri v1 / 兼容注入点。 */
    __TAURI__?: unknown
  }
}

/** 是否运行在 Tauri 壳内。 */
export function isTauriShell(): boolean {
  if (typeof window === "undefined") return false
  return Boolean(window.__TAURI_INTERNAL__ ?? window.__TAURI__)
}
