"use client";

import { useState } from "react";
import { announce } from "@/lib/announcer";
import { downloadJsonFile, downloadJsonText, jsonSaveError, jsonSaveMessage, researchReceiptFilename } from "@/lib/download";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { ApiError, api } from "@/api/client";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { ConsentGate } from "@/components/domain/ConsentGate";
import { useAuth } from "@/stores/auth";
import { checkResearchConsent, hasResearchConsent, receiptErrorMessage } from "@/lib/research-consent";
import { HistorySessionNavigation } from "@/components/domain/HistorySessionNavigation";
import { Badge, type BadgeVariant } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Checkbox } from "@/components/ui/Choice";
import { Dialog } from "@/components/ui/Dialog";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { Input, Select } from "@/components/ui/Field";
import { LoadingBlock } from "@/components/ui/LoadingBlock";
import { Table, type Column } from "@/components/ui/Table";
import { LinkButton } from "@/components/ui/LinkButton";
import { formatDateTime } from "@/utils/time";
import type { SessionListItem, SessionPage, StudyArm, StudyFormId, StudyTimepoint } from "@/types/models";

const RECEIPT_ARM_OPTIONS: Array<{ value: StudyArm | ""; label: string }> = [
  { value: "", label: "沿用会话或默认（未分组）" },
  { value: "intervention", label: "干预组" },
  { value: "control", label: "对照组" },
  { value: "unspecified", label: "未分组" },
];

const RECEIPT_TIMEPOINT_OPTIONS: Array<{ value: StudyTimepoint | ""; label: string }> = [
  { value: "", label: "沿用会话或默认（日常施测）" },
  { value: "T0", label: "前测 T0" },
  { value: "T4", label: "后测 T4" },
  { value: "practice", label: "日常施测" },
];

const RECEIPT_FORM_OPTIONS: Array<{ value: StudyFormId | ""; label: string }> = [
  { value: "", label: "沿用会话或无" },
  { value: "form_a", label: "等值卷 A（I01 + C01）" },
  { value: "form_b", label: "等值卷 B（I02 + P01）" },
];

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
  const [extraPages, setExtraPages] = useState<{
    baseData: SessionPage;
    items: SessionListItem[];
    nextCursor: string | null;
  } | null>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const [loadMoreError, setLoadMoreError] = useState<unknown>(null);
  const [pendingDelete, setPendingDelete] = useState<SessionListItem | null>(null);
  const [deleteError, setDeleteError] = useState<unknown>(null);
  const [deleting, setDeleting] = useState(false);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportStatus, setExportStatus] = useState<string | null>(null);
  const [receiptDialogOpen, setReceiptDialogOpen] = useState(false);
  const [selectedSessionIds, setSelectedSessionIds] = useState<string[]>([]);
  const [receiptExporting, setReceiptExporting] = useState(false);
  const [receiptError, setReceiptError] = useState<unknown>(null);
  const { principal } = useAuth();
  const researchGranted = hasResearchConsent(principal, receiptError);
  const [receiptStatus, setReceiptStatus] = useState<string | null>(null);
  const [studyPseudonym, setStudyPseudonym] = useState("");
  const [studyArm, setStudyArm] = useState<StudyArm | "">("");
  const [timepoint, setTimepoint] = useState<StudyTimepoint | "">("");
  const [formId, setFormId] = useState<StudyFormId | "">("");

  const activeExtra = extraPages && data && extraPages.baseData === data ? extraPages : null;
  const seenIds = new Set<string>();
  const rows: SessionListItem[] = [];
  for (const item of [...(data?.items ?? []), ...(activeExtra?.items ?? [])]) {
    if (seenIds.has(item.sessionId)) continue;
    seenIds.add(item.sessionId);
    rows.push(item);
  }
  const nextCursor = activeExtra ? activeExtra.nextCursor : (data?.nextCursor ?? null);
  const readyRows = rows.filter((row) => row.state === "REPORT_READY" && row.hasReport);
  const latestFormARowIds = (["i01", "c01"] as const)
    .map((key) => readyRows.find((row) => row.scenarioStableKey.toLowerCase() === key)?.sessionId)
    .filter((id): id is string => Boolean(id));
  const latestFormBRowIds = (["i02", "p01"] as const)
    .map((key) => readyRows.find((row) => row.scenarioStableKey.toLowerCase() === key)?.sessionId)
    .filter((id): id is string => Boolean(id));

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
        hasMore: Boolean(nextCursor),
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

  async function onLoadMore(): Promise<void> {
    if (!data || !nextCursor || loadingMore) return;
    setLoadingMore(true);
    setLoadMoreError(null);
    try {
      const page = await api.sessions({ cursor: nextCursor });
      setExtraPages((prev) => {
        const currentItems = prev && prev.baseData === data ? prev.items : [];
        const seen = new Set([...data.items, ...currentItems].map((item) => item.sessionId));
        const appended = page.items.filter((item) => !seen.has(item.sessionId));
        return {
          baseData: data,
          items: [...currentItems, ...appended],
          nextCursor: page.nextCursor ?? null,
        };
      });
    } catch (cause) {
      setLoadMoreError(cause);
    } finally {
      setLoadingMore(false);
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

  function openReceiptDialog(): void {
    setReceiptError(null);
    setReceiptStatus(null);
    setStudyPseudonym("");
    setStudyArm("");
    setTimepoint("");
    setFormId("");
    setSelectedSessionIds(readyRows.slice(0, 1).map((row) => row.sessionId));
    setReceiptDialogOpen(true);
  }

  function toggleSessionSelection(sessionId: string, checked: boolean): void {
    setSelectedSessionIds((current) => {
      if (checked) {
        if (current.includes(sessionId) || current.length >= 20) return current;
        return [...current, sessionId];
      }
      return current.filter((id) => id !== sessionId);
    });
  }

  async function onExportReceipt(): Promise<void> {
    if (receiptExporting || selectedSessionIds.length === 0) return;
    setReceiptExporting(true);
    setReceiptError(null);
    setReceiptStatus(null);
    try {
      checkResearchConsent(principal?.id, receiptError);
      const cleanedPseudonym = studyPseudonym.trim();
      const { rawText } = selectedSessionIds.length === 1
        ? await api.exportResearchReceiptFile(selectedSessionIds[0], {
            ...(cleanedPseudonym ? { studyPseudonym: cleanedPseudonym } : {}),
            ...(studyArm ? { studyArm } : {}),
            ...(timepoint ? { timepoint } : {}),
            ...(formId ? { formId } : {}),
          })
        : await api.exportResearchReceiptsBatchFile({
            sessionIds: selectedSessionIds,
            ...(cleanedPseudonym ? { studyPseudonym: cleanedPseudonym } : {}),
            ...(studyArm ? { studyArm } : {}),
            ...(timepoint ? { timepoint } : {}),
            ...(formId ? { formId } : {}),
          });
      checkResearchConsent(principal?.id);
      const filename = researchReceiptFilename(
        cleanedPseudonym || formId || "batch",
        "research-receipt",
      );
      const result = await downloadJsonText(rawText, filename);
      const message = jsonSaveMessage(result);
      setReceiptStatus(message);
      announce(message);
      setReceiptDialogOpen(false);
    } catch (cause) {
      setReceiptError(cause);
      const message = receiptErrorMessage(cause);
      announce(`研究回执导出失败。${message}`, "assertive");
    } finally {
      setReceiptExporting(false);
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
          subtitle="按创建时间排列。删除后，练习将从列表中移除，尚未完成的评分也会取消。"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "历史记录" }]}
          actions={
            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="secondary"
                size="sm"
                disabled={readyRows.length === 0}
                onClick={openReceiptDialog}
              >
                导出研究回执包
              </Button>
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
            </div>
          }
        />
      }
    >
      <div className="mx-auto max-w-content">
        {exportStatus ? <p className="mb-4 text-help text-ink-soft" role="status">{exportStatus}</p> : null}
        {exportError ? <ErrorAlert className="mb-4" title="历史记录导出失败" onRetry={() => void onExport()}>{exportError}</ErrorAlert> : null}
        {receiptStatus ? <p className="mb-4 text-help text-ink-soft" role="status">{receiptStatus}</p> : null}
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
          <Card title="已加载会话" subtitle={principal?.kind === "guest" && principal.retention
            ? `访客模式只保留 ${principal.retention.guestHours} 小时的记录，且不跨设备。`
            : undefined}>
            <Table
              caption="历史会话等价数据表：编号、任务、时间、状态、覆盖与综合分"
              rows={rows}
              rowKey={(row) => row.sessionId}
              columns={columns}
            />
            {loadMoreError ? (
              <ErrorAlert className="mt-4" title="加载更多记录失败" onRetry={() => void onLoadMore()}>
                {loadMoreError instanceof ApiError
                  ? `${loadMoreError.message}${errorGuidance(loadMoreError.code)}`
                  : "请重试；若持续失败，请保留页面信息联系平台管理员。"}
              </ErrorAlert>
            ) : null}
            {nextCursor ? (
              <div className="mt-4 flex justify-center">
                <Button
                  variant="secondary"
                  loading={loadingMore}
                  loadingLabel="正在加载"
                  onClick={() => void onLoadMore()}
                >
                  加载更多
                </Button>
              </div>
            ) : null}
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

      <Dialog
        open={receiptDialogOpen}
        onClose={() => {
          if (receiptExporting) return;
          setReceiptDialogOpen(false);
          setReceiptError(null);
        }}
        title="导出研究回执包"
        footer={
          <>
            <Button
              variant="ghost"
              disabled={receiptExporting}
              onClick={() => {
                setReceiptDialogOpen(false);
                setReceiptError(null);
              }}
            >
              取消
            </Button>
            <Button
              variant="primary"
              disabled={!researchGranted || selectedSessionIds.length === 0}
              loading={receiptExporting}
              loadingLabel="正在导出回执"
              onClick={() => void onExportReceipt()}
            >
              确认导出回执包
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <p className="text-help text-ink-soft">
            选择 1–20 份已就绪（<code className="cs-numeric">REPORT_READY</code>）会话，导出带 JCS SHA-256 校验摘要的脱敏研究回执包。
          </p>
          {latestFormARowIds.length > 0 || latestFormBRowIds.length > 0 ? (
            <div className="flex flex-wrap gap-2">
              {latestFormARowIds.length > 0 ? (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    setSelectedSessionIds(latestFormARowIds);
                    setFormId("form_a");
                  }}
                >
                  选用最近等值卷 A（{latestFormARowIds.length} 份）
                </Button>
              ) : null}
              {latestFormBRowIds.length > 0 ? (
                <Button
                  variant="secondary"
                  size="sm"
                  onClick={() => {
                    setSelectedSessionIds(latestFormBRowIds);
                    setFormId("form_b");
                  }}
                >
                  选用最近等值卷 B（{latestFormBRowIds.length} 份）
                </Button>
              ) : null}
            </div>
          ) : null}
          <div className="max-h-48 space-y-2 overflow-y-auto rounded-lg border border-line bg-sunken p-3">
            {readyRows.map((row) => {
              const checked = selectedSessionIds.includes(row.sessionId);
              const disabled = !checked && selectedSessionIds.length >= 20;
              return (
                <Checkbox
                  key={row.sessionId}
                  label={`${row.scenarioStableKey} · ${row.scenarioTitle} · ${formatDateTime(row.createdAt)}`}
                  checked={checked}
                  disabled={disabled}
                  onChange={(nextChecked) => toggleSessionSelection(row.sessionId, nextChecked)}
                />
              );
            })}
          </div>
          <Input
            label="受试者编号（可选）"
            placeholder="例如：P-001"
            help="留空将使用已登记的研究编号或匿名主题编号；切勿填写姓名、账号名、邮箱或手机号。"
            value={studyPseudonym}
            onChange={(event) => setStudyPseudonym(event.target.value)}
          />
          <Select
            label="研究分组"
            value={studyArm}
            onChange={(event) => setStudyArm(event.target.value as StudyArm | "")}
            options={RECEIPT_ARM_OPTIONS}
          />
          <Select
            label="施测时间点"
            value={timepoint}
            onChange={(event) => setTimepoint(event.target.value as StudyTimepoint | "")}
            options={RECEIPT_TIMEPOINT_OPTIONS}
          />
          <Select
            label="等值卷别"
            value={formId}
            onChange={(event) => setFormId(event.target.value as StudyFormId | "")}
            options={RECEIPT_FORM_OPTIONS}
          />
          {receiptError ? (
            <ErrorAlert title="研究回执导出失败" onRetry={researchGranted ? () => void onExportReceipt() : undefined}>
              {receiptErrorMessage(receiptError)}
            </ErrorAlert>
          ) : null}
          {!researchGranted ? (
            <ConsentGate
              reconfirmResearch
              className="mt-4"
              purposes={["research_participation"]}
              onGranted={() => setReceiptError(null)}
            />
          ) : null}
        </div>
      </Dialog>
    </AppShell>
  );
}
