"use client";

/**
 * 路由守卫（布局级实现）。
 *
 * `output: 'export'` 下没有服务端中间件，因此守卫在客户端 hydration 后执行，
 * 语义与参考项目的 `router.beforeEach` 一致：
 *
 * - 未登录访问受保护页 → 跳 `/login?redirect=<原路径>`；
 * - 已登录访问认证页（welcome / register / login / guest）→ 跳 `/catalog`；
 * - 公开页：welcome / register / login / guest / not-found。
 *
 * 主体从服务端会话解析（GET /me），客户端不传 ownerId / 角色。
 *
 * 渲染策略：**只有已知受保护路径**在会话解析完成前显示加载态，其余一律直接渲染
 * 子内容。这样静态 HTML 一定包含真实页面内容（qa 可直接断言 welcome / register /
 * login / guest / not-found 的锚点），而已登录用户访问受保护页没有任何额外闪烁。
 */
import { useEffect, useState } from "react";
import { usePathname, useRouter } from "next/navigation";
import { auth } from "@/stores/auth";
import { getRuntimeInfo } from "@/lib/runtime-info";
import { bootstrapSettings, getSettings } from "@/lib/settings";
import { Button } from "@/components/ui/Button";
import { Skeleton } from "@/components/ui/Skeleton";

/** 需要登录的路径前缀（其余均为公开页）。 */
const PROTECTED_PATHS = [
  "/home",
  "/catalog",
  "/career",
  "/scenario",
  "/practice",
  "/report",
  "/history",
  "/progress",
  "/account",
];

/** 已登录时应避开的认证入口页。 */
const AUTH_ENTRY_PATHS = new Set(["/welcome", "/register", "/login", "/guest"]);

function isProtected(pathname: string | null): boolean {
  if (!pathname) return false;
  return PROTECTED_PATHS.some((prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`));
}

function GuardFallback(): React.JSX.Element {
  return (
    <div className="flex min-h-dvh items-center justify-center bg-canvas px-4">
      <div className="w-full max-w-content-narrow" aria-busy="true">
        <Skeleton className="mb-3 h-6 w-1/3" />
        <Skeleton className="mb-2 h-4 w-full" />
        <Skeleton className="h-4 w-2/3" />
        <p className="mt-4 text-help text-ink-soft">正在读取登录状态…</p>
      </div>
    </div>
  );
}

export function AuthGuard({ children }: { children: React.ReactNode }): React.JSX.Element {
  const router = useRouter();
  const pathname = usePathname();
  const [ready, setReady] = useState(false);
  const [profile, setProfile] = useState<"loading" | "failed" | "local">("loading");

  useEffect(() => {
    let cancelled = false;
    void (async () => {
      if (profile === "failed") return;
      if (profile === "loading") {
        try {
          await bootstrapSettings();
        } catch {
          if (!cancelled) setProfile("failed");
          return;
        }
      }
      if (cancelled) return;
      await auth.init();
      if (cancelled) return;
      setReady(true);
    })();
    return () => {
      cancelled = true;
    };
  }, [profile]);

  useEffect(() => {
    if (!ready) return;
    const authenticated = auth.isAuthenticated();
    if (!authenticated && isProtected(pathname)) {
      router.replace(`/login?redirect=${encodeURIComponent(pathname)}`);
      return;
    }
    if (authenticated && pathname !== null && AUTH_ENTRY_PATHS.has(pathname)) {
      router.replace("/catalog");
      return;
    }
    // 已解除 inert 且没有待执行的重定向。在首个可交互帧通知桌面壳，页面不等待回执。
    if (pathname !== "/") return;
    const runtime = getRuntimeInfo();
    const instanceId = runtime?.instanceId;
    if (!instanceId || window.location.origin !== `http://127.0.0.1:${runtime.port}`) return;
    const bridge = window.__TAURI__ as {
      core?: { invoke?: (command: string, args: Record<string, string>) => Promise<unknown> };
    } | undefined;
    const frame = window.requestAnimationFrame(() => {
      void bridge?.core?.invoke?.("first_interactive", { instanceId }).catch(() => {});
    });
    return () => window.cancelAnimationFrame(frame);
  }, [ready, pathname, router]);

  if (profile === "failed") {
    return (
      <div className="mx-auto max-w-content-narrow space-y-4 p-6">
        <p role="alert">无法读取桌面档案中的偏好。请重试，或确认使用当前端口的设置继续。</p>
        <div className="flex flex-wrap gap-3">
          <Button onClick={() => window.location.reload()}>重新读取</Button>
          <Button variant="secondary" onClick={() => setProfile("local")}>
            使用{getSettings().mode === "mock" ? "本地模拟" : "本机服务"}继续
          </Button>
        </div>
      </div>
    );
  }
  if (!ready && isProtected(pathname)) return <GuardFallback />;
  // 公开页保留静态 HTML，在确认模式前禁止提前提交登录、注册或访客请求。
  return <div className="contents" inert={!ready}>{children}</div>;
}
