"use client";

import { useMemo, useState } from "react";
import { HistoryPager } from "@/components/domain/HistoryPager";
import { Select } from "@/components/ui/Field";
import { groupExclusions, recentPage } from "@/lib/growth-insights";
import { DIMENSIONS, PRACTICE_TIPS } from "@/lib/practice-tips";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { api, ApiError } from "@/api/client";
import { errorGuidance, incomparableReasonText } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { ChartContainer } from "@/components/domain/ChartContainer";
import { GrowthComparison } from "@/components/domain/GrowthComparison";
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
  { key: "dimension", header: "维度", render: (row) => <span>{row.dimension} {DIMENSIONS[row.dimension]}</span> },
];

function prepareHistory(progress: ProgressResponse | null) {
  // seriesId 是服务端冻结口径的身份；相同 comparisonGroup 文案不能用来合并序列。
  const groups = [...(progress?.series ?? [])].sort((a, b) => a.seriesId.localeCompare(b.seriesId));
  const labels = new Map<string, number>();
  const key = (item: ProgressResponse["series"][number]) =>
    JSON.stringify([item.assessmentMode, item.scenarioStableKey, item.comparisonGroup]);
  for (const item of groups) labels.set(key(item), (labels.get(key(item)) ?? 0) + 1);
  const series = groups.map((item, index) => {
    const source = item.assessmentMode === "simulated" ? "模拟演示" :
      item.assessmentMode === "external" ? "外部评审" : "来源未标记";
    const label = `${item.scenarioStableKey} · ${source} · ${item.comparisonGroup}`;
    const duplicateLabel = (labels.get(key(item)) ?? 0) > 1;
    return {
      id: item.seriesId,
      name: duplicateLabel ? `${label}（组 ${index + 1}）` : label,
      points: item.points,
    };
  });
  const seriesPoints: SeriesPoint[] = series.flatMap((item) => item.points.map((point) => ({
    ...point, seriesId: item.id, seriesLabel: item.name,
  }))).sort((a, b) => Date.parse(a.measuredAt) - Date.parse(b.measuredAt) || a.seriesId.localeCompare(b.seriesId));
  return {
    series, points: seriesPoints, excluded: groupExclusions(progress?.incomparable ?? []),
    hasDemo: groups.some((group) => group.assessmentMode === "simulated"),
  };
}

export default function ProgressPage(): React.JSX.Element {
  const { data, loading, error, reload } = useAsyncResource(() => api.progress(), []);
  const progress = data as ProgressResponse | null;
  const [groupId, setGroupId] = useState("");
  const [offset, setOffset] = useState(0);
  const [excludedOffset, setExcludedOffset] = useState(0);
  const history = useMemo(() => prepareHistory(progress), [progress]);
  const { hasDemo } = history;
  const selected = history.series.find(item => item.id === groupId);
  const filtered = useMemo(() => selected
    ? history.points.filter(point => point.seriesId === selected.id)
    : history.points, [history, selected]);
  const trendPage = recentPage(filtered, offset);
  const excludedPage = recentPage(history.excluded, excludedOffset);
  const seriesPoints = trendPage.rows;
  const pointCount = seriesPoints.length;
  const trendRows = buildTrendRows(seriesPoints);
  const visible = new Set(seriesPoints.map(point => point.seriesId));
  const series = history.series.filter(group => visible.has(group.id)).map(group => ({
    id: group.id, name: group.name, points: seriesPoints.filter(point => point.seriesId === group.id),
  }));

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

  const trendSummary = `共 ${history.points.length} 个测量时间点，${history.series.length} 个比较组。${
    trendPage.pages > 1 || selected ? `当前显示 ${pointCount} 次，维度明细同步切换。` : ""
  }${series.some(item => item.points.length < 2) ? "当前范围内同组只有一次记录时只显示一个点。" : ""
  }${history.excluded.length ? `另有 ${history.excluded.length} 次练习未进入曲线。` : ""}`;

  return (
    <AppShell
      header={
        <PageHeader
          title="成长曲线"
          subtitle="在同一组里比较历次练习，再选一项重点练习。"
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
              : "请稍后重试。也可以先到历史记录查看单次报告。"}
          </ErrorAlert>
        ) : !progress || (progress.series.length === 0 && progress.incomparable.length === 0) ? (
          <EmptyState
            title="还没有练习记录"
            description="完成一份有综合分的练习后，这里会出现第一个点。用相同设置再练同一题，就能比较两次表现。"
            action={
              <LinkButton href="/catalog" variant="primary">
                去做第一次练习
              </LinkButton>
            }
          />
        ) : (
          <>
            <Notice variant={hasDemo ? "warning" : "info"} title={hasDemo ? "模拟练习单独展示" : "曲线怎么看"}>
              {hasDemo
                ? "模拟分数不计入个人成长基线。首次符合比较条件的 ChatGPT 套餐或 API 评审记录可建立基线。"
                : "同一任务、版本、评分规则和作答方式下的记录才可以连线。换题后请在新组中查看变化。"}
              {hasDemo && !progress.baseline ? (
                <div className="mt-2">
                  <LinkButton href="/account#model-connections" variant="secondary" size="sm">设置 AI 评审模型</LinkButton>
                </div>
              ) : null}
              <details className="mt-2 text-help">
                <summary className="cursor-pointer">查看分组和推荐规则</summary>
                {progress.notice && <p className="mt-1">{progress.notice}</p>}
                <p className="mt-1">ChatGPT 套餐和 API 评审都可用于个人成长对比。评分须完整，且未使用预设话术补救。正式研究另有要求，目前不接受 ChatGPT 套餐评审。</p>
              </details>
            </Notice>

            <GrowthComparison progress={progress} labels={DIMENSIONS} />
            {history.series.length > 1 || trendPage.pages > 1 ? (
              <div className="flex flex-wrap items-end justify-between gap-3">
                {history.series.length > 1 && (
                  <div className="w-full min-w-0 max-w-md">
                    <Select label="趋势和维度明细的比较组" value={selected?.id ?? ""}
                      options={[{ value: "", label: "全部比较组" }, ...history.series.map(item => ({
                        value: item.id, label: `${item.name} · ${item.points.length} 次`,
                      }))]}
                      onChange={event => { setGroupId(event.target.value); setOffset(0); }} />
                  </div>
                )}
                <HistoryPager label="趋势翻页" page={trendPage} onChange={setOffset} />
              </div>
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
                    className="overflow-x-auto"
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
                        header: "评分情况",
                        render: (row) => row.quality === "complete" ? "完整" : row.quality === "partial" ? "部分评分" : "证据不足",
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
                        header: "本次报告",
                        render: (row) => (
                          <LinkButton href={`/report?session=${encodeURIComponent(row.sessionId)}`} variant="ghost" size="sm">回看作答</LinkButton>
                        ),
                      },
                    ]}
                  />
                }
              >
                <TrendChart series={series} />
              </ChartContainer>

              <div className="space-y-6">
                <Card title="哪些练习计入了曲线" id="growth-inclusion">
                  {progress.baseline ? (
                    <p className="text-body text-ink-soft">
                      首次可比较的外部评审记录是个人成长基线，记录时间为 <span className="cs-numeric">{formatDateTime(progress.baseline.measuredAt)}</span>。
                    </p>
                  ) : (
                    <p className="text-body text-ink-soft">目前还没有符合条件的外部评审记录。</p>
                  )}
                  {progress.incomparable.length === 0 ? (
                    <p className="mt-3 text-body text-ink-soft">当前没有不可比记录。请在同一组里查看变化。</p>
                  ) : (
                    <div className="mt-3">
                    <HistoryPager label="不可比记录翻页" page={excludedPage} onChange={setExcludedOffset} />
                    <ul aria-label="不可比记录及原因" className="mt-3 space-y-3 text-body text-ink-soft">
                      {excludedPage.rows.flat().map((item) => (
                        <li key={`${item.sessionId}-${item.reason}`}>
                          <Badge variant="warning">未纳入</Badge>
                          <span className="ml-2 cs-numeric">{item.scenarioStableKey}
                            {item.measuredAt ? ` · ${formatDateTime(item.measuredAt)}` : ""}
                          </span>
                          <p className="mt-1 text-help">
                            {item.reason === "script_fallback_affected"
                              ? "部分追问使用了预设话术，本次不与正常对话比较。仍可回看作答和评语。"
                              : item.detail || (item.reason === "quality_not_complete"
                                ? "这次作答的证据不足，暂时没有综合分。"
                                : incomparableReasonText(item.reason))}
                          </p>
                          <LinkButton href={`/report?session=${encodeURIComponent(item.sessionId)}`} variant="ghost" size="sm">查看本次报告</LinkButton>
                        </li>
                      ))}
                    </ul>
                    </div>
                  )}
                </Card>

                <Card title="专项推荐" subtitle={progress.baseline ? "根据历次外部评审汇总，单次报告里的重点可能不同。" : hasDemo ? "根据模拟练习汇总，仅供演示。" : undefined}>
                  {progress.recommendations.length === 0 ? (
                    <p className="text-body text-ink-soft">
                      {pointCount ? "已测指标暂无明显薄弱项。换个角色，再试试能否说清楚你的依据和做法。" : "下一次回应角色追问时，补上一条具体事实和你的处理办法。"}
                    </p>
                  ) : (
                    <ul className="space-y-4 text-body text-ink-soft">
                      {progress.recommendations.map((item) => (
                        <li key={`${item.dimensionCode}-${item.criterionCode ?? "dim"}`}>
                          <div className="flex flex-wrap items-center gap-2">
                            <Badge variant={item.status === "available" ? "accent" : "neutral"}>
                              {item.status === "available" ? DIMENSIONS[item.dimensionCode ?? ""] ?? "可练习" : "需要更多作答"}
                            </Badge>
                            <span className="cs-numeric font-medium text-ink">
                              {item.dimensionCode}
                              {item.criterionCode ? ` · ${item.criterionCode}` : ""}
                            </span>
                          </div>
                          {item.status === "available" && item.criterionCode && PRACTICE_TIPS[item.criterionCode] ? (
                            <p className="mt-2 text-ink">{PRACTICE_TIPS[item.criterionCode]}</p>
                          ) : null}
                          <p className="mt-1 text-help">{item.reason}</p>
                          <div className="mt-2 flex flex-wrap items-center gap-2">
                            {item.scenarioStableKeys.map((key) => (
                              <LinkButton
                                key={key}
                                href={`/scenario?id=${encodeURIComponent(key)}`}
                                variant="secondary"
                                size="sm"
                              >
                                练习 {key.toUpperCase()}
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
                              {item.status === "available" && item.dimensionCode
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
              subtitle="每列对应一次练习。未观察到的维度不计零分。"
            >
              <HistoryPager label="维度明细翻页" page={trendPage} onChange={setOffset} />
              <Table
                className="mt-3 overflow-x-auto"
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
