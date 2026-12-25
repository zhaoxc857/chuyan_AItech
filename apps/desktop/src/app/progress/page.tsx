"use client";

import { useAsyncResource } from "@/hooks/useAsyncResource";
import { api, ApiError } from "@/api/client";
import { errorGuidance, incomparableReasonText } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { ChartContainer } from "@/components/domain/ChartContainer";
import { TrendChart } from "@/components/domain/charts/TrendChart";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { EmptyState } from "@/components/ui/EmptyState";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { LoadingBlock } from "@/components/ui/LoadingBlock";
import { Notice } from "@/components/ui/Notice";
import { Table, type Column } from "@/components/ui/Table";
import { LinkButton } from "@/components/ui/LinkButton";
import type { ProgressPoint, ProgressResponse } from "@/types/models";

const timeFormatter = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
});

function formatDateTime(value: string): string {
  const date = new Date(value);
  return Number.isFinite(date.getTime()) ? timeFormatter.format(date) : "—";
}

interface SeriesPoint extends ProgressPoint {
  seriesId: string;
  seriesLabel: string;
}

interface TrendRow {
  key: string;
  dimension: string;
  values: Array<number | null>;
}

function buildTrendRows(points: SeriesPoint[]): TrendRow[] {
  const dimensions = new Set(points.flatMap((point) => Object.keys(point.dimensionScores)));
  return Array.from(dimensions).sort().map((code) => ({
    key: code,
    dimension: code,
    values: points.map((point) => point.dimensionScores[code] ?? null),
  }));
}

const TREND_COLUMNS: Array<Column<TrendRow>> = [
  { key: "dimension", header: "维度", render: (row) => <span className="cs-numeric">{row.dimension}</span> },
];

export default function ProgressPage(): React.JSX.Element {
  const { data, loading, error, reload } = useAsyncResource(() => api.progress(), []);
  const progress = data as ProgressResponse | null;

  // seriesId 是服务端冻结口径的身份；相同 comparisonGroup 文案不能用来合并序列。
  const groups = [...(progress?.series ?? [])].sort((a, b) => a.seriesId.localeCompare(b.seriesId));
  const series = groups.map((item, index) => {
    const source = item.assessmentMode === "simulated" ? "模拟演示" :
      item.assessmentMode === "external" ? "外部评审" : "来源未标记";
    const label = `${item.scenarioStableKey} · ${source} · ${item.comparisonGroup}`;
    const duplicateLabel = groups.some((other) => other.seriesId !== item.seriesId &&
      other.assessmentMode === item.assessmentMode &&
      other.scenarioStableKey === item.scenarioStableKey && other.comparisonGroup === item.comparisonGroup);
    return {
      id: item.seriesId,
      name: duplicateLabel ? `${label}（组 ${index + 1}）` : label,
      points: [...item.points].sort((a, b) => Date.parse(a.measuredAt) - Date.parse(b.measuredAt)),
    };
  });
  const seriesPoints: SeriesPoint[] = series.flatMap((item) => item.points.map((point) => ({
    ...point, seriesId: item.id, seriesLabel: item.name,
  }))).sort((a, b) => Date.parse(a.measuredAt) - Date.parse(b.measuredAt) || a.seriesId.localeCompare(b.seriesId));
  const pointCount = seriesPoints.length;
  const trendRows = buildTrendRows(seriesPoints);

  const dimensionColumns: Array<Column<TrendRow>> = [
    ...TREND_COLUMNS,
    ...Array.from({ length: pointCount }, (_unused, index): Column<TrendRow> => ({
      key: `point-${index}`,
      header: `${seriesPoints[index].seriesLabel} · ${formatDateTime(seriesPoints[index].measuredAt)}`,
      numeric: true,
      render: (row) => {
        const value = row.values[index];
        return value === null || value === undefined ? "未观察到" : value.toFixed(1);
      },
    })),
  ];

  const trendSummary = `共 ${pointCount} 个测量时间点，${progress?.series.length ?? 0} 个比较组。${
    series.some((item) => item.points.length < 2) ? "仅有一个测量点的比较组只显示点，至少两次同口径测量才连线。" : ""
  }${progress?.incomparable.length ? `另有 ${new Set(progress.incomparable.map((entry) => entry.sessionId)).size} 个会话未进入趋势。` : ""}`;

  return (
    <AppShell
      header={
        <PageHeader
          title="成长曲线"
          subtitle="只画同口径趋势；版本不一致或证据不足时并列展示，不声称上升或下降"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "成长曲线" }]}
        />
      }
    >
      <div className="mx-auto max-w-content-wide space-y-section">
        {loading ? (
          <LoadingBlock cards={2} label="正在加载成长曲线" />
        ) : error ? (
          <ErrorAlert title="成长曲线加载失败" onRetry={reload}>
            {error instanceof ApiError
              ? `${error.message}${errorGuidance(error.code)}`
              : "请重试；若持续失败，请保留页面信息联系平台管理员。"}
          </ErrorAlert>
        ) : !progress || (progress.series.length === 0 && progress.incomparable.length === 0) ? (
          <EmptyState
            title="还没有可比较的趋势"
            description="至少需要两次同任务、同发布版本、同评分策略且质量为 complete 的报告，才能连成一条曲线。"
            action={
              <LinkButton href="/catalog" variant="primary">
                去做第一次练习
              </LinkButton>
            }
          />
        ) : (
          <>
            <Notice variant="info" title="曲线怎么看">
              {progress.notice}
            </Notice>
            {groups.some((group) => group.assessmentMode === "simulated") ? (
              <Notice variant="warning" title="包含模拟演示记录">
                模拟分数独立成组，仅展示练习过程，不代表正式能力变化。
              </Notice>
            ) : null}

            <div className="grid gap-6 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
              <ChartContainer
                title="综合分趋势"
                summary={trendSummary}
                legend={
                  series.length > 1 ? (
                    <>
                      {series.map((item, index) => (
                        <span key={item.id} className="flex items-center gap-1.5">
                          <span
                            aria-hidden="true"
                            className={cnChartSwatch(index)}
                          />
                          {item.name}
                        </span>
                      ))}
                    </>
                  ) : (
                    <span className="flex items-center gap-1.5">
                      <span aria-hidden="true" className="size-2.5 rounded-sm bg-chart-1" />
                      {series[0]?.name ?? "综合分"}
                    </span>
                  )
                }
                table={
                  <Table
                    caption="趋势图等价数据：测量时间 × 综合分（0–100，一位小数）"
                    rows={seriesPoints}
                    rowKey={(row) => `${row.seriesId}-${row.sessionId}`}
                    columns={[
                      {
                        key: "comparisonGroup",
                        header: "比较组",
                        render: (row) => row.seriesLabel,
                      },
                      {
                        key: "measuredAt",
                        header: "测量时间",
                        render: (row) => <span className="cs-numeric">{formatDateTime(row.measuredAt)}</span>,
                      },
                      {
                        key: "quality",
                        header: "质量",
                        render: (row) => <span className="cs-numeric">{row.quality}</span>,
                      },
                      {
                        key: "overall",
                        header: "综合分",
                        numeric: true,
                        render: (row) =>
                          row.overallScore === null || row.overallScore === undefined
                            ? "未观察到"
                            : row.overallScore.toFixed(1),
                      },
                      {
                        key: "release",
                        header: "发布版本",
                        render: (row) => <span className="cs-numeric">{row.releaseId ?? "—"}</span>,
                      },
                    ]}
                  />
                }
              >
                <TrendChart series={series} />
              </ChartContainer>

              <div className="space-y-6">
                <Card title="可比性判定">
                  {progress.baseline ? (
                    <p className="text-body text-ink-soft">
                      基线测量于 <span className="cs-numeric">{formatDateTime(progress.baseline.measuredAt)}</span>{" "}
                      （质量 <span className="cs-numeric">{progress.baseline.quality}</span>）。
                    </p>
                  ) : (
                    <p className="text-body text-ink-soft">暂无正式基线测量点。</p>
                  )}
                  {progress.incomparable.length === 0 ? (
                    <p className="mt-3 text-body text-ink-soft">没有不可比的会话。</p>
                  ) : (
                    <ul className="mt-3 space-y-3 text-body text-ink-soft">
                      {progress.incomparable.map((item) => (
                        <li key={`${item.sessionId}-${item.reason}`}>
                          <Badge variant="warning">不可比</Badge>
                          <span className="ml-2 cs-numeric">{item.scenarioStableKey}
                            {item.measuredAt ? ` · ${formatDateTime(item.measuredAt)}` : ""}
                          </span>
                          <span className="ml-2">
                            {incomparableReasonText(item.reason)}
                            {item.detail ? `——${item.detail}` : ""}
                          </span>
                        </li>
                      ))}
                    </ul>
                  )}
                </Card>

                <Card title="专项推荐" subtitle={progress.baseline ? "按历次外部评审记录汇总" : "模拟练习建议，仅供演示"}>
                  {progress.recommendations.length === 0 ? (
                    <p className="text-body text-ink-soft">
                      {pointCount ? "已测指标暂无明显薄弱项，可继续拓展其他情境。" : "完成一次证据充分的练习后再查看建议。"}
                    </p>
                  ) : (
                    <ul className="space-y-4 text-body text-ink-soft">
                      {progress.recommendations.map((item) => (
                        <li key={`${item.dimensionCode}-${item.criterionCode ?? "dim"}`}>
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge variant={item.status === "available" ? "accent" : "neutral"}>
                              {item.status === "available" ? "可练习" : "需补测"}
                            </Badge>
                            <span className="cs-numeric font-medium text-ink">
                              {item.dimensionCode}
                              {item.criterionCode ? ` · ${item.criterionCode}` : ""}
                            </span>
                          </div>
                          <p className="mt-1">{item.reason}</p>
                          <div className="mt-2 flex flex-wrap items-center gap-2">
                            {item.scenarioStableKeys.map((key) => (
                              <LinkButton
                                key={key}
                                href={`/scenario?id=${encodeURIComponent(key)}`}
                                variant="secondary"
                                size="sm"
                              >
                                去练习：{key}
                              </LinkButton>
                            ))}
                            <LinkButton
                              href={
                                item.status === "available" && item.dimensionCode
                                  ? `/catalog?dimension=${encodeURIComponent(item.dimensionCode)}`
                                  : "/catalog"
                              }
                              variant="ghost"
                              size="sm"
                            >
                              {item.status === "available"
                                ? `按维度查看（${item.dimensionCode}）`
                                : "去任务库补测"}
                            </LinkButton>
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                </Card>
              </div>
            </div>

            <Card
              title="维度明细"
              subtitle="每个维度在各测量点上的得分；「未观察到」不计 0 分"
            >
              <Table
                caption="维度等价数据表：维度 × 各测量点（0–100，一位小数）"
                rows={trendRows}
                rowKey={(row) => row.key}
                columns={dimensionColumns}
              />
            </Card>
          </>
        )}
      </div>
    </AppShell>
  );
}

/** 多序列时的图例色块（与 echarts 取色顺序一致：chart-1..4）。 */
function cnChartSwatch(index: number): string {
  const colors = ["bg-chart-1", "bg-chart-2", "bg-chart-3", "bg-chart-4"];
  return `size-2.5 rounded-sm ${colors[index % colors.length]}`;
}
