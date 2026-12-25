"use client";

import { baseOption, useEcharts } from "./useEcharts";
import { ChartCanvas } from "./ChartCanvas";
import { formatDate } from "@/utils/time";
import type { ProgressPoint } from "@/types/models";

export interface TrendSeries {
  /** 服务端定义的冻结比较口径，不能以显示名称替代。 */
  id: string;
  name: string;
  points: Pick<ProgressPoint, "measuredAt" | "overallScore">[];
}

export interface TrendChartProps {
  series: TrendSeries[];
}

/** 各组使用各自的真实测量时间；单点只画点，空值不补零、不跨组连线。 */
export function TrendChart({ series }: TrendChartProps): React.JSX.Element {
  const signature = JSON.stringify(series);
  const empty = series.every((item) => item.points.length === 0);
  const { containerRef, ready, failed } = useEcharts({
    deps: [signature],
    disabled: empty,
    build: (palette) => ({
      ...baseOption(),
      color: palette.series,
      tooltip: {
        ...baseOption().tooltip as object,
        renderMode: "richText",
        axisPointer: { type: "line", snap: true },
      },
      legend: series.length > 1 ? {
        top: 0,
        right: 0,
        itemWidth: 10,
        itemHeight: 10,
        textStyle: { color: palette.axisText, fontSize: 12 },
      } : undefined,
      xAxis: {
        type: "time",
        axisLine: { lineStyle: { color: palette.grid } },
        axisTick: { show: false },
        axisLabel: { color: palette.axisText, fontSize: 12 },
        splitLine: { show: false },
      },
      yAxis: {
        type: "value",
        min: 0,
        max: 100,
        axisLine: { show: false },
        axisTick: { show: false },
        axisLabel: { color: palette.axisText, fontSize: 12 },
        splitLine: { lineStyle: { color: palette.grid } },
      },
      series: series.map((item, index) => ({
        id: item.id,
        name: item.name,
        type: "line",
        smooth: false,
        connectNulls: false,
        symbol: "circle",
        showSymbol: true,
        showAllSymbol: true,
        symbolSize: item.points.length === 1 ? 11 : 8,
        lineStyle: { color: palette.series[index % palette.series.length], width: 2 },
        itemStyle: { color: palette.series[index % palette.series.length] },
        data: item.points.map((point) => [Date.parse(point.measuredAt), point.overallScore ?? null]),
      })),
    }),
  });

  if (empty) return <p className="text-help text-ink-soft">暂无可比测量点，未将不可比报告画入趋势。</p>;
  return <ChartCanvas containerRef={containerRef} ready={ready} failed={failed} />;
}

export function trendLabel(iso: string): string {
  return formatDate(iso).slice(5);
}
