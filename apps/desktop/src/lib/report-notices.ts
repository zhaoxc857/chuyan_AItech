import type { SessionDetail } from "@/types/models";

export type ReportWatch = {
  scope: string;
  id: string;
  revision: number;
  result?: { label: string; href: string; ready: boolean };
};

// 仅在本次登录期间记录待查询的场次。绝不缓存用户的回答、报告或评分。
const EMPTY: readonly ReportWatch[] = [];
let entries = EMPTY;
const subscribers = new Set<() => void>();

export function subscribeReports(fn: () => void): () => void {
  subscribers.add(fn);
  return () => { subscribers.delete(fn); };
}
export function reportWatches() { return entries; }
export function reportScope(owner: string, mode: string, base: string): string {
  return JSON.stringify([owner, mode, base]);
}
function commit(next: readonly ReportWatch[]) {
  entries = next;
  subscribers.forEach(fn => fn());
}
export function clearReportWatches() {
  if (entries.length) commit(EMPTY);
}
export function dismissReport(item: ReportWatch) {
  if (entries.includes(item)) commit(entries.filter(entry => entry !== item));
}

export function trackReport(scope: string, session: Pick<SessionDetail,
  "sessionId" | "revision" | "controlledMode" | "state">): void {
  const { sessionId: id, revision } = session;
  const prior = entries.find(entry => entry.scope === scope && entry.id === id);
  if (prior && revision < prior.revision) return;
  if (session.state !== "SUBMITTED" || session.controlledMode) {
    if (prior) dismissReport(prior);
    return;
  }
  if (prior?.revision === revision) return;
  commit([...entries.filter(entry => entry.scope === scope && entry.id !== id).slice(-3), { scope, id, revision }]);
}

/** 只依据同场次最新的服务端回执提示。旧请求不能改写后一次重试或已关闭的通知。 */
export function receiveReport(item: ReportWatch, session: SessionDetail): void {
  if (!entries.includes(item) || item.result || session.sessionId !== item.id || session.revision < item.revision) return;
  if (session.state === "SUBMITTED") return;
  const ready = session.state === "REPORT_READY" && session.allowedActions.includes("view_report");
  if (session.controlledMode || (!ready && session.state !== "SCORE_FAILED")) {
    dismissReport(item);
    return;
  }
  const result = {
    label: session.scenarioStableKey,
    href: (ready ? "/report" : "/practice") + "?session=" + encodeURIComponent(item.id),
    ready,
  };
  commit(entries.map(entry => entry === item ? { ...entry, revision: session.revision, result } : entry));
}
