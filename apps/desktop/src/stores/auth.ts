"use client";

/**
 * 认证状态（单例）：主体从服务端会话解析，客户端不传 ownerId/角色。
 * 访客与账号共用同一套授权逻辑；删除账号后本地状态立即清空。
 *
 * 移植自参考项目（Vue 版学生端，已下线）的 auth store（Vue ref 单例 → React 单例 +
 * useSyncExternalStore，语义一致：跨页面共享同一份主体状态）。
 */
import { useSyncExternalStore } from "react";
import { clearReportWatches } from "@/lib/report-notices";
import { api } from "@/api/client";
import type { ConsentPurpose, MeResponse } from "@/types/models";

interface AuthSnapshot {
  principal: MeResponse | null;
  loading: boolean;
  initialized: boolean;
}

let snapshot: AuthSnapshot = { principal: null, loading: false, initialized: false };
const listeners = new Set<() => void>();

function emit(): void {
  listeners.forEach((listener) => listener());
}

function patch(next: Partial<AuthSnapshot>): void {
  if ("principal" in next && snapshot.principal?.id !== next.principal?.id) clearReportWatches();
  snapshot = { ...snapshot, ...next };
  emit();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function getSnapshot(): AuthSnapshot {
  return snapshot;
}

async function init(): Promise<void> {
  if (snapshot.initialized) return;
  patch({ loading: true });
  try {
    snapshot = { ...snapshot, principal: await api.me() };
  } catch {
    snapshot = { ...snapshot, principal: null };
  } finally {
    patch({ loading: false, initialized: true });
  }
}

async function refresh(): Promise<void> {
  const principal = await api.me();
  patch({ principal });
}

async function login(handle: string, password: string): Promise<void> {
  await api.login({ handle, password });
  await refresh();
}

/** 注册（t14 起开放注册，无邀请码）：账号名唯一约束即全部准入控制。 */
async function register(handle: string, password: string): Promise<void> {
  await api.register({ handle, password });
  await refresh();
}

async function guest(displayAlias?: string): Promise<void> {
  await api.guest({ displayAlias });
  await refresh();
}

async function logout(): Promise<void> {
  await api.logout();
  patch({ principal: null });
}

async function setConsent(purpose: ConsentPurpose, granted: boolean): Promise<void> {
  // 告知版本以服务端当前登记为准（GET /me 的 retention/consents 携带）
  const current = snapshot.principal?.retention.noticeVersion ?? "1.0.0";
  // 研究同意可能对应旧告知，重签必须使用界面向用户展示的当前版本。
  const noticeVersion = purpose === "research_participation" ? current
    : snapshot.principal?.consents.find((c) => c.purpose === purpose)?.noticeVersion ?? current;
  await api.putConsent(purpose, { granted, noticeVersion });
  await refresh();
}

async function deleteAccount(): Promise<void> {
  await api.deleteMe();
  patch({ principal: null });
}

function reset(): void {
  clearReportWatches();
  snapshot = { principal: null, loading: false, initialized: false };
  emit();
}

export interface AuthStore {
  principal: MeResponse | null;
  loading: boolean;
  initialized: boolean;
  isAuthenticated: boolean;
  isGuest: boolean;
  missingConsents: ConsentPurpose[];
}

/** 读取认证状态（组件内使用）。 */
export function useAuth(): AuthStore {
  const current = useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
  return {
    principal: current.principal,
    loading: current.loading,
    initialized: current.initialized,
    isAuthenticated: current.principal !== null,
    isGuest: current.principal?.kind === "guest",
    missingConsents: current.principal
      ? current.principal.consents.filter((c) => !c.granted).map((c) => c.purpose)
      : [],
  };
}

/** 命令式访问（事件处理、路由守卫等非渲染场景）。 */
export const auth = {
  init,
  refresh,
  login,
  register,
  guest,
  logout,
  setConsent,
  deleteAccount,
  reset,
  getPrincipal: (): MeResponse | null => snapshot.principal,
  isAuthenticated: (): boolean => snapshot.principal !== null,
};
