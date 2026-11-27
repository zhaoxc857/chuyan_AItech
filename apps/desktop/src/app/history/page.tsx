"use client";

import { useState } from "react";
import { announce } from "@/lib/announcer";
import { downloadJsonFile, jsonSaveError, jsonSaveMessage } from "@/lib/download";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { ApiError, api } from "@/api/client";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { HistorySessionNavigation } from "@/components/domain/HistorySessionNavigation";
import { Badge, type BadgeVariant } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dialog } from "@/components/ui/Dialog";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { LoadingBlock } from "@/components/ui/LoadingBlock";
import { Table, type Column } from "@/components/ui/Table";
import { LinkButton } from "@/components/ui/LinkButton";
import { formatDateTime } from "@/utils/time";
import type { SessionListItem } from "@/types/models";

const STATE_COPY: Record<SessionListItem["state"], { label: string; variant: BadgeVariant }> = {
  OPEN: { label: "进行中", variant: "primary" },
  SUBMITTED: { label: "评分中", variant: "info" },
  SCORE_FAILED: { label: "评分失败", variant: "danger" },
  REPORT_READY: { label: "报告就绪", variant: "success" },
  ABANDONED: { label: "已放弃", variant: "neutral" },
  DELETING: { label: "删除中", variant: "neutral" },
};

const QUALITY_COPY: Record<string, string> = {
  complete: "全部维度有效",
  partial: "部分维度有效",
  insufficient: "无可报告维度",
};

export default function HistoryPage(): React.JSX.Element {
  const { data, loading, error, reload } = useAsyncResource(() => api.sessions(), []);
  const [pendingDelete, setPendingDelete] = useState<SessionListItem | null>(null);
  const [deleteError, setDeleteError] = useState<unknown>(null);
  const [deleting, setDeleting] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportStatus, setExportStatus] = useState<string | null>(null);

  const rows = data?.items ?? [];

  async function onExport(): Promise<void> {
    if (exporting || rows.length === 0) return;
    setExporting(true);
    setExportError(null);
    setExportStatus(null);
    try {
      const today = new Date().toISOString().slice(0, 10);
      const result = await downloadJsonFile({
        exportedAt: new Date().toISOString(),
        scope: "loaded_records",
        hasMore: Boolean(data?.nextCursor),
        records: rows.map((row) => ({
          scenario: row.scenarioTitle,
          startedAt: row.createdAt,
          state: row.state,
          quality: row.quality ?? null,
          overallScore: row.overallScore ?? null,
        })),
      }, `职业情境练习历史-${today}.json`);
      const message = jsonSaveMessage(result);
      setExportStatus(message);
      announce(message);
    } catch (cause) {
      const message = jsonSaveError(cause);
      setExportError(message);
      announce(`历史记录导出失败。${message}`, "assertive");
    } finally {
      setExporting(false);
    }
  }

  async function onConfirmDelete(): Promise<void> {
    if (!pendingDelete) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await api.deleteSession(pendingDelete.sessionId, pendingDelete.revision);
      announce("会话已删除，普通接口不再返回这条记录");
      setPendingDelete(null);
      reload();
    } catch (cause) {
      // 跨主体 / 已删除统一 404（服务端不暴露存在性），按可读文案处理
      setDeleteError(cause);
    } finally {
      setDeleting(false);
    }
  }

  const columns: Array<Column<SessionListItem>> = [
    {
      key: "code",
      header: "编号",
      render: (row) => <span className="cs-numeric">{row.scenarioStableKey}</span>,
    },
    { key: "scenario", header: "任务", render: (row) => row.scenarioTitle },
    {
      key: "createdAt",
      header: "开始时间",
      render: (row) => <span className="cs-numeric">{formatDateTime(row.createdAt)}</span>,
    },
    {
      key: "state",
      header: "状态",
      render: (row) => <Badge variant={STATE_COPY[row.state].variant}>{STATE_COPY[row.state].label}</Badge>,
    },
    {
      key: "quality",
      header: "覆盖",
      render: (row) => (
        <span className="text-help text-ink-soft">
          {row.quality ? QUALITY_COPY[row.quality] ?? row.quality : "—"}
        </span>
      ),
    },
    {
      key: "overall",
      header: "综合分",
      numeric: true,
      render: (row) =>
        row.overallScore === null || row.overallScore === undefined ? "—" : row.overallScore.toFixed(1),
    },
    {
      key: "actions",
      header: "操作",
      render: (row) => (
        <div className="flex flex-wrap items-center gap-3">
          <HistorySessionNavigation session={row} />
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setDeleteError(null);
              setPendingDelete(row);
            }}
          >
            删除
          </Button>
        </div>
      ),
    },
  ];

  return (
    <AppShell
      header={
        <PageHeader
          title="历史记录"
          subtitle="按创建时间排序；删除立即从普通接口隐藏，并取消未发布作业"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "历史记录" }]}
          actions={
            <Button
              variant="ghost"
              size="sm"
              disabled={rows.length === 0}
              loading={exporting}
              loadingLabel="正在导出"
              onClick={() => void onExport()}
            >
              下载已加载记录
            </Button>
          }
        />
      }
    >
      <div className="mx-auto max-w-content">
        {exportStatus ? <p className="mb-4 text-help text-ink-soft" role="status">{exportStatus}</p> : null}
        {exportError ? <ErrorAlert className="mb-4" title="历史记录导出失败" onRetry={() => void onExport()}>{exportError}</ErrorAlert> : null}
        {loading ? (
          <LoadingBlock cards={1} label="正在加载历史记录" />
        ) : error ? (
          <ErrorAlert title="历史记录加载失败" onRetry={reload}>
            {error instanceof ApiError
              ? `${error.message}${errorGuidance(error.code)}`
              : "请重试；若持续失败，请保留页面信息联系平台管理员。"}
          </ErrorAlert>
        ) : rows.length === 0 ? (
          <EmptyState
            title="还没有练习记录"
            description="完成第一次练习并提交后，这里会出现会话、状态与报告入口。"
            action={
              <LinkButton href="/catalog" variant="primary">
                开始文字练习
              </LinkButton>
            }
          />
        ) : (
          <Card title="已加载会话" subtitle="访客模式只保留 24 小时，且不跨设备">
            <Table
              caption="历史会话等价数据表：编号、任务、时间、状态、覆盖与综合分"
              rows={rows}
              rowKey={(row) => row.sessionId}
              columns={columns}
            />
          </Card>
        )}
      </div>

      <Dialog
        open={pendingDelete !== null}
        onClose={() => {
          setPendingDelete(null);
          setDeleteError(null);
        }}
        title="删除这条练习记录？"
        variant="danger"
        initialFocusSelector='button[data-autofocus="cancel"]'
        footer={
          <>
            <Button
              variant="ghost"
              data-autofocus="cancel"
              onClick={() => {
                setPendingDelete(null);
                setDeleteError(null);
              }}
            >
              取消
            </Button>
            <Button variant="danger" loading={deleting} loadingLabel="删除中" onClick={() => void onConfirmDelete()}>
              确认删除
            </Button>
          </>
        }
      >
        <p>
          删除后这条会话会立即从普通接口隐藏，未发布的评分作业一并取消；已生成的报告也不再可取回。
          这个操作不可撤销。
        </p>
        {pendingDelete ? (
          <p className="mt-2 text-help text-ink-soft">
            {pendingDelete.scenarioTitle} · 开始于 {formatDateTime(pendingDelete.createdAt)} · 会话 ID{" "}
            <span className="cs-numeric">{pendingDelete.sessionId}</span>
          </p>
        ) : null}
        {deleteError ? (
          <ErrorAlert className="mt-4" title="删除失败">
            {deleteError instanceof ApiError
              ? `${deleteError.message}${errorGuidance(deleteError.code)}`
              : "请稍后重试。"}
          </ErrorAlert>
        ) : null}
        <p className="mt-2 text-help text-ink-faint">
          默认焦点放在「取消」上——破坏性确认需要你多按一次 Tab 才能到达确认按钮。
        </p>
      </Dialog>
    </AppShell>
  );
}
