"use client";

import { useEffect, useSyncExternalStore } from "react";
import { usePathname, useSearchParams } from "next/navigation";
import { api, ApiError } from "@/api/client";
import { useAuth } from "@/stores/auth";
import { useSettings } from "@/lib/settings";
import { usePolling } from "@/hooks/usePolling";
import {
  dismissReport, receiveReport, reportScope, reportWatches, subscribeReports, type ReportWatch,
} from "@/lib/report-notices";
import { LinkButton } from "../ui/LinkButton";
import { Button } from "../ui/Button";

function Watch({ item }: { item: ReportWatch }) {
  const { start } = usePolling({
    fn: () => api.session(item.id),
    isTerminal: data => data.sessionId === item.id && data.revision >= item.revision && data.state !== "SUBMITTED",
    onResult: data => receiveReport(item, data),
    onError: error => {
      if (error instanceof ApiError && [401, 403, 404, 410].includes(error.status)) dismissReport(item);
    },
    // 离开评分页后这里没有手动重连按钮。暂时断网时降低频率，恢复后只读查询。
    initialIntervalMs: 2500,
    maxIntervalMs: 30000,
    maxConsecutiveErrors: Infinity,
  });
  useEffect(() => { start(); }, [start]);
  return null;
}

export function ReportNotices() {
  const { principal } = useAuth();
  const { mode, apiBaseUrl } = useSettings();
  const scope = principal ? reportScope(principal.id, mode, apiBaseUrl) : null;
  const path = usePathname()?.replace(/\/$/, "");
  const params = useSearchParams();
  const current = path === "/practice" || path === "/report" ? params.get("session") : null;
  const all = useSyncExternalStore(subscribeReports, reportWatches, reportWatches);
  useEffect(() => {
    if (path !== "/report" || !current) return;
    const seen = all.find(item => item.scope === scope && item.id === current);
    if (seen) dismissReport(seen);
  }, [path, current, all, scope]);
  const other = all.filter(item => item.scope === scope && item.id !== current);
  const notice = other.find(item => item.result);
  return (
    <>
      {other.filter(item => !item.result).map(item =>
        <Watch key={JSON.stringify([item.scope, item.id, item.revision])} item={item} />)}
      {notice?.result && (
        <aside aria-label="后台评审提醒"
          className="flex shrink-0 flex-wrap items-center justify-center gap-2 border-b border-border bg-surface px-3 py-2 text-help text-ink">
          <span role="status">{notice.result.label} {notice.result.ready ? "练习报告已就绪" : "评审已停止，作答已保留"}</span>
          {path === "/practice" && <span className="text-ink-soft">离开前请保留未发送的回答。</span>}
          <LinkButton href={notice.result.href} size="sm">{notice.result.ready ? "查看这份报告" : "查看原因"}</LinkButton>
          <Button size="sm" variant="secondary" onClick={() => dismissReport(notice)}>关闭提醒</Button>
        </aside>
      )}
    </>
  );
}
