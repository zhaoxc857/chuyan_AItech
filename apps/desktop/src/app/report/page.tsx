"use client";

import { Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
import { announce } from "@/lib/announcer";
import { downloadJsonFile, jsonSaveError, jsonSaveMessage } from "@/lib/download";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { ApiError, api } from "@/api/client";
import { errorGuidance, notObservedReasonText } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { ChartContainer } from "@/components/domain/ChartContainer";
import { DimensionRadar } from "@/components/domain/charts/DimensionRadar";
import { CriterionCard } from "@/components/domain/CriterionCard";
import { DimensionTable } from "@/components/domain/DimensionTable";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { Notice } from "@/components/ui/Notice";
import { Skeleton, SkeletonGroup } from "@/components/ui/Skeleton";
import { Table, type Column } from "@/components/ui/Table";
import { LinkButton } from "@/components/ui/LinkButton";
import type { CriterionReceipt, Report } from "@/types/models";

function ReportFallback(): React.JSX.Element {
  return (
    <div className="max-w-content">
      <SkeletonGroup>
        <Skeleton className="h-8 w-1/3" />
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-2/3" />
      </SkeletonGroup>
    </div>
  );
}

const CRITERION_COLUMNS: Array<Column<CriterionReceipt>> = [
  { key: "code", header: "指标", render: (row) => <span className="cs-numeric">{row.code}</span> },
  {
    key: "status",
    header: "状态",
    render: (row) => (
      <span className="text-help text-ink-soft">
        {row.status === "observed"
          ? `已观察 · 等级 ${row.level ?? "—"}`
          : row.status === "not_applicable"
            ? "不适用"
            : notObservedReasonText(row.notObservedReason)}
      </span>
    ),
  },
  {
    key: "finding",
    header: "结论",
    render: (row) => row.finding ?? row.note ?? "—",
  },
  {
    key: "action",
    header: "下一步",
    render: (row) => row.action ?? "—",
  },
];

function ReportBody({ sessionId }: { sessionId: string | null }): React.JSX.Element {
  const { data, loading, error, reload } = useAsyncResource(
    () => (sessionId ? api.report(sessionId) : Promise.resolve(null)),
    [sessionId],
  );

  const sources = useAsyncResource(async () => {
    if (!data) return [];
    const referenced = new Set(data.criteria.flatMap((criterion) =>
      (criterion.evidence ?? []).map((item) => item.utteranceId),
    ));
    if (referenced.size === 0) return [];
    const session = await api.session(data.sessionId);
    const turnIds = session.recentTurns
      .filter((turn) => turn.studentAnswer && referenced.has(turn.studentAnswer.utteranceId))
      .map((turn) => turn.turnId);
    const turns = await Promise.all([...new Set(turnIds)].map((turnId) => api.turn(data.sessionId, turnId)));
    return turns.flatMap((turn) => turn.utterances);
  }, [data]);
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportStatus, setExportStatus] = useState<string | null>(null);

  async function onExport(): Promise<void> {
    if (!sessionId || exporting) return;
    setExporting(true);
    setExportError(null);
    setExportStatus(null);
    try {
      const payload = await api.reportExport(sessionId);
      const result = await downloadJsonFile(payload, `职业情境练习报告-${payload.generatedAt.slice(0, 10)}.json`);
      const message = jsonSaveMessage(result);
      setExportStatus(message);
      announce(message);
    } catch (cause) {
      const message = cause instanceof ApiError ? `${cause.message}${errorGuidance(cause.code)}` : jsonSaveError(cause);
      setExportError(message);
      announce(`报告导出失败。${message}`, "assertive");
    } finally {
      setExporting(false);
    }
  }

  if (loading) return <ReportFallback />;

  if (error || !data) {
    const notReady = error instanceof ApiError && error.code === "REPORT_NOT_READY";
    return (
      <div className="mx-auto max-w-content-narrow">
        <Card padded="roomy">
          <h2 className="text-h2 font-semibold text-ink">
            {!sessionId ? "链接里缺少会话 ID" : notReady ? "报告还没有就绪" : "读不到这份报告"}
          </h2>
          <p className="mt-2 text-body text-ink-soft">
            {!sessionId
              ? "报告查询参数形式为 /report?session=<id>，从历史记录进入最稳妥。"
              : notReady
                ? "评分仍在进行中，可稍后点击下方重试按钮重新查询，也可以从历史记录重新进入。"
                : "报告可能已被删除，或不属于当前账号。"}
          </p>
          {error ? (
            <ErrorAlert className="mt-4" onRetry={reload}>
              {error instanceof ApiError
                ? `${error.message}${errorGuidance(error.code)}`
                : "请重试；若持续失败，请保留页面信息联系平台管理员。"}
            </ErrorAlert>
          ) : null}
          <div className="mt-5 flex flex-wrap items-center gap-3">
            <LinkButton href="/history" variant="primary">
              去看历史记录
            </LinkButton>
            <LinkButton href="/catalog" variant="ghost">
              回到任务库
            </LinkButton>
          </div>
        </Card>
      </div>
    );
  }

  const report = data as Report;
  const observed = report.criteria.filter((c) => c.status === "observed");
  const withEvidence = observed.filter((c) => c.evidence && c.evidence.length > 0);
  const notObserved = report.criteria.filter((c) => c.status === "not_observed");
  const nullDimensions = report.dimensions.filter((d) => d.score === null);

  return (
    <div className="max-w-content space-y-section">
      {report.comparisonKey.providerProfileId === "mock-poc-01" ? (
        <Notice variant="warning" title="模拟评分，仅供演示">
          本报告来自离线模拟评审，不代表真实模型能力或量表有效性，不可作为正式测评或研究结论。
        </Notice>
      ) : null}
      {/* 结论 */}
      <section aria-labelledby="report-conclusion">
        <h2 id="report-conclusion" className="text-h2 font-semibold text-ink">
          结论
        </h2>
        <div className="mt-4 grid gap-6 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
          <Card padded="roomy">
            <div className="flex flex-wrap items-end gap-4">
              <div>
                <p className="text-help text-ink-soft">任务综合分</p>
                <p className="text-display font-bold text-ink">
                  {report.overallScoreDisplay ?? "—"}
                </p>
              </div>
              <Badge variant="success">报告就绪</Badge>
              <Badge variant="accent">
                观察到 {report.coverage.observedCriteria}/{report.coverage.boundCriteria} 个指标
              </Badge>
              {report.comparisonKey.scriptFallbackUsed ? (
                <Badge variant="warning">含固定话术轮次</Badge>
              ) : null}
            </div>
            <p className="mt-4 text-body text-ink-soft">{report.summary}</p>
            <p className="mt-3 text-help text-ink-soft">{report.notice}</p>
            <p className="mt-3 text-help text-ink-soft">
              报告 ID <span className="cs-numeric">{report.reportId}</span> · 发布版本{" "}
              <span className="cs-numeric">{report.releaseId}</span> · 评分策略{" "}
              <span className="cs-numeric">{report.comparisonKey.scorerPolicyVersion}</span>
            </p>
          </Card>

          <ChartContainer
            title="六维雷达"
            summary={`六维得分：${report.dimensions
              .map((d) => `${d.name} ${d.score === null ? "未观察到" : d.score.toFixed(1)}`)
              .join("，")}。${nullDimensions.length > 0 ? `其中 ${nullDimensions.map((d) => d.name).join("、")} 未观察到，雷达图上留缺口而不是画成 0。` : ""}`}
            minHeight="radar"
            legend={
              <span className="flex items-center gap-1.5">
                <span aria-hidden="true" className="size-2.5 rounded-sm bg-chart-1" />
                本次报告
              </span>
            }
            table={
              <DimensionTable
                dimensions={report.dimensions}
                caption="雷达图等价数据：维度 × 维度分（0–100，一位小数）"
              />
            }
          >
            <DimensionRadar dimensions={report.dimensions} scenarioTitle={report.scenarioTitle} />
          </ChartContainer>
        </div>
      </section>

      {/* 证据 */}
      <section aria-labelledby="report-evidence">
        <h2 id="report-evidence" className="text-h2 font-semibold text-ink">
          证据
        </h2>
        <p className="mt-2 text-help text-ink-soft">
          每条证据都指向你已确认的作答原文；点不开或对不上，就是我们的问题。未覆盖的指标显示为
          「未观察到」，不计入低分。
        </p>

        <Card className="mt-4" title="维度明细" subtitle="全部指标的结论与下一步">
          <Table
            caption="维度明细等价数据表"
            rows={report.criteria}
            rowKey={(row) => row.code}
            columns={CRITERION_COLUMNS}
          />
        </Card>

        {sources.error ? (
          <ErrorAlert className="mt-4" title="作答原文加载失败" onRetry={sources.reload}>
            证据短引仍可查看；重新加载原文后才能校验位置并定位。
          </ErrorAlert>
        ) : null}
        {withEvidence.length > 0 ? (
          <div className="mt-6 space-y-6">
            {withEvidence.map((criterion) => (
              <CriterionCard
                key={criterion.code}
                criterion={criterion}
                utterances={sources.data ?? []}
                sourcesLoading={sources.loading}
              />
            ))}
          </div>
        ) : (
          <Notice variant="warning" title="本次没有可引用的证据" className="mt-4">
            所有指标都显示为「未观察到」。证据不足是独立的第三种状态，不会渲染成 0 分。
          </Notice>
        )}

        {notObserved.length > 0 ? (
          <Notice variant="info" title="未观察到的指标" className="mt-6">
            <ul className="mt-1 list-disc space-y-1 pl-5">
              {notObserved.map((c) => (
                <li key={c.code}>
                  <span className="cs-numeric">{c.code}</span>：
                  {notObservedReasonText(c.notObservedReason)}
                  {c.note ? `——${c.note}` : ""}
                </li>
              ))}
            </ul>
          </Notice>
        ) : null}
      </section>

      {/* 行动 */}
      <section aria-labelledby="report-action">
        <h2 id="report-action" className="text-h2 font-semibold text-ink">
          行动
        </h2>
        <Card className="mt-4" title="下一步练什么">
          <ul className="list-disc space-y-2 pl-5 text-body text-ink-soft">
            {report.dimensions
              .filter((dimension) => dimension.status === "not_observed")
              .map((dimension) => (
                <li key={dimension.code}>
                  「{dimension.name}」本次未观察到（{notObservedReasonText(dimension.notObservedReason)}），
                  建议补做测量而不是下结论。
                </li>
              ))}
            {observed
              .filter((criterion) => typeof criterion.level === "number" && criterion.level <= 3)
              .map((criterion) => (
                <li key={criterion.code}>
                  <span className="cs-numeric">{criterion.code}</span> 为中等表现：
                  {criterion.action ?? "建议专项练习。"}
                </li>
              ))}
          </ul>
          <div className="mt-5 flex flex-wrap items-center gap-3">
            <Button variant="primary" disabled>
              专项训练尚未开放
            </Button>
            <Button
              variant="secondary"
              disabled={!sessionId}
              loading={exporting}
              loadingLabel="正在导出"
              onClick={() => void onExport()}
            >
              下载脱敏报告
            </Button>
            <LinkButton href="/catalog" variant="ghost">
              再练一次
            </LinkButton>
          </div>
          {exportStatus ? <p className="mt-3 text-help text-ink-soft" role="status">{exportStatus}</p> : null}
          {exportError ? <ErrorAlert className="mt-3" title="报告导出失败" onRetry={() => void onExport()}>{exportError}</ErrorAlert> : null}
        </Card>
      </section>
    </div>
  );
}

export default function ReportPage(): React.JSX.Element {
  return (
    <AppShell
      header={
        <PageHeader
          title="诊断报告"
          subtitle="结论 → 证据 → 行动；证据可定位到你确认过的原话"
          breadcrumb={[{ label: "历史记录", href: "/history" }, { label: "诊断报告" }]}
          actions={<Badge variant="neutral">服务端数据</Badge>}
        />
      }
    >
      <Suspense fallback={<ReportFallback />}>
        <ReportContent />
      </Suspense>
    </AppShell>
  );
}

function ReportContent(): React.JSX.Element {
  const params = useSearchParams();
  return <ReportBody sessionId={params.get("session")} />;
}
