"use client";

import { Suspense, useCallback, useEffect, useId, useRef, useSyncExternalStore, useState } from "react";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { useAnnouncer } from "@/lib/announcer";
import { useSettings } from "@/lib/settings";
import { ReportNotices } from "./ReportNotices";
import { AppRail } from "./AppRail";
import { AppFooter } from "./AppFooter";
import { LiveRegion } from "./LiveRegion";
import { ShellDrawerContext } from "./shell-context";
import { SkipLink } from "../ui/SkipLink";

export interface AppShellProps {
  children: ReactNode;
  /** 页头（PageHeader 组件）。 */
  header?: ReactNode;
  className?: string;
}

const MENU_BUTTON_SELECTOR = 'button[aria-label="打开导航菜单"]';

/**
 * 「是否已挂载」标记（t12 finding #1）。
 *
 * 模式徽标依赖 `isTauriShell()`，而 SSR 阶段没有 `window`，服务端只能渲染「本地模拟」。
 * 用 `useSyncExternalStore` 表达「这个值只在客户端可知」：水合首帧取服务端快照
 * （`false`，与 SSR HTML 一致 → 不出 React #418），水合完成后切到客户端快照（`true`）
 * 并重渲染。比 `useState` + `useEffect(setState)` 更符合 React 19 规范
 * （后者会触发 react-hooks/set-state-in-effect）。
 */
const subscribeNothing = (): (() => void) => () => {};
const getMountedClient = (): boolean => true;
const getMountedServer = (): boolean => false;

function focusMenuButton(): void {
  if (typeof document === "undefined") return;
  document.querySelector<HTMLButtonElement>(MENU_BUTTON_SELECTOR)?.focus();
}

/**
 * App Shell（design.md §5.1 / §5.6）：
 * 248px rail + 页头 + main#main + footer；rail sticky 不随主内容滚动。
 * 响应式四档：wide(≥1280) / standard(1024–1279) 完整 rail；
 * compact(860–1023) 收 64px 图标栏；narrow(<860) 抽屉 + 遮罩 + Escape 关闭。
 */
export function AppShell({ children, header, className }: AppShellProps): React.JSX.Element {
  const { mode } = useSettings();
  const { polite, assertive } = useAnnouncer();
  const [drawerOpen, setDrawerOpen] = useState(false);
  const drawerId = useId();
  const drawerRef = useRef<HTMLDivElement | null>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);
  const mounted = useSyncExternalStore(
    subscribeNothing,
    getMountedClient,
    getMountedServer,
  );
  const openDrawer = useCallback(() => {
    returnFocusRef.current = document.activeElement as HTMLElement | null;
    setDrawerOpen(true);
  }, []);
  const closeDrawer = useCallback(() => setDrawerOpen(false), []);

  useEffect(() => {
    if (!drawerOpen) return;
    const panel = drawerRef.current;
    if (!panel) return;
    const focusable = (): HTMLElement[] => Array.from(panel.querySelectorAll<HTMLElement>(
      'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])',
    )).filter((node) => node.getClientRects().length > 0);
    const focusFirst = (): void => (focusable()[0] ?? panel).focus();
    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    const raf = window.requestAnimationFrame(focusFirst);
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        closeDrawer();
      } else if (event.key === "Tab") {
        const items = focusable();
        const first = items[0] ?? panel;
        const last = items[items.length - 1] ?? panel;
        if (!panel.contains(document.activeElement) || document.activeElement === panel ||
          (!event.shiftKey && document.activeElement === last) ||
          (event.shiftKey && document.activeElement === first)) {
          event.preventDefault();
          (event.shiftKey ? last : first).focus();
        }
      }
    };
    const onFocusIn = (event: FocusEvent): void => {
      if (!panel.contains(event.target as Node)) focusFirst();
    };
    const compact = window.matchMedia("(min-width: 860px)");
    const onResize = (): void => { if (compact.matches) closeDrawer(); };
    document.addEventListener("keydown", onKeyDown, true);
    document.addEventListener("focusin", onFocusIn);
    compact.addEventListener("change", onResize);
    return () => {
      window.cancelAnimationFrame(raf);
      document.body.style.overflow = previousOverflow;
      document.removeEventListener("keydown", onKeyDown, true);
      document.removeEventListener("focusin", onFocusIn);
      compact.removeEventListener("change", onResize);
      const trigger = returnFocusRef.current;
      if (trigger?.isConnected) trigger.focus();
      else focusMenuButton();
    };
  }, [drawerOpen, closeDrawer]);

  // 模式徽标依赖 `isTauriShell()`，而 SSR 阶段没有 `window`，服务端只能渲染「本地模拟」；
  // 若首屏直接渲染真实文案，Tauri 壳内就会 SSR=「本地模拟」/CSR=「本机服务」→ React #418。
  // 因此挂载前一律渲染中性占位（AppRail 内部处理），挂载后再按真实模式渲染：
  // 既不出水合错误，也绝不会闪现一个错值（t12 finding #1）。
  const modeLabel = mounted ? (mode === "live" ? "本机服务" : "本地模拟") : undefined;

  return (
    <ShellDrawerContext.Provider value={{ openDrawer, drawerOpen, drawerId }}>
      <div
        className={cn(
          "app-shell grid min-h-dvh grid-cols-1",
          "min-compact:grid-cols-[64px_1fr]",
          "lg:grid-cols-[248px_1fr]",
          className,
        )}
      >
        <SkipLink />

        {/* wide / standard：248px 完整 rail */}
        <div className="hidden lg:block">
          <AppRail variant="full" modeLabel={modeLabel} />
        </div>

        {/* compact：64px 图标栏 */}
        <div className="hidden min-compact:block lg:hidden">
          <AppRail variant="compact" modeLabel={modeLabel} />
        </div>

        {/* narrow：抽屉 + 遮罩 */}
        {drawerOpen ? (
          <>
            <div
              className="cs-dialog-scrim fixed inset-0 z-30 bg-scrim backdrop-blur-[2px]"
              onClick={closeDrawer}
              aria-hidden="true"
            />
            <div ref={drawerRef} id={drawerId} role="dialog" aria-modal="true" aria-label="导航菜单"
              tabIndex={-1} className="fixed inset-y-0 left-0 z-40 w-rail">
              <AppRail variant="drawer" modeLabel={modeLabel} onNavigate={closeDrawer} />
            </div>
          </>
        ) : null}

        <div inert={drawerOpen || undefined} className="app-main flex min-w-0 flex-col overscroll-contain">
          {header}
          <Suspense fallback={null}><ReportNotices /></Suspense>
          <main id="main" tabIndex={-1} className="flex-1 px-4 pt-6 pb-10 lg:px-7 xl:px-8">
            {children}
          </main>
          <AppFooter />
        </div>

        <LiveRegion polite={polite} assertive={assertive} />
      </div>
    </ShellDrawerContext.Provider>
  );
}
