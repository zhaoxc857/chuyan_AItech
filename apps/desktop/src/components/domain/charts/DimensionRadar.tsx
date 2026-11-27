"use client";

import { baseOption, useEcharts } from "./useEcharts";
import { ChartCanvas } from "./ChartCanvas";
import type { DimensionResult } from "@/types/models";

export interface DimensionRadarProps {
  dimensions: DimensionResult[];
  /** 任务名（提示用）。 */
  scenarioTitle?: string;
}

/**
 * 六维雷达（design.md §4.12）：
 * - 序列色 = `--cs-chart-1`，填充 18% 不透明度 + 2px 描边；
 * - **未观察到的维度不画成 0**：data 里给 null，ECharts 留缺口，
 *   等价的文字说明由 figcaption 与等价数据表承担（§0.2-2 / §6.4）；
 * - 单序列（本次报告），不虚构「任务基线」第二序列。
 */
export function DimensionRadar({ dimensions, scenarioTitle }: DimensionRadarProps): React.JSX.Element {
  const { containerRef, ready, failed } = useEcharts({
    deps: [dimensions.map((d) => `${d.code}:${d.score ?? "na"}`).join("|"), scenarioTitle],
    build: (palette) => ({
      ...baseOption(),
      grid: { left: 8, right: 8, top: 16, bottom: 8 },
      color: [palette.series[0]],
      radar: {
        indicator: dimensions.map((dimension) => ({
          name: dimension.name,
          max: 100,
        })),
        center: ["50%", "52%"],
        radius: "68%",
        axisName: { color: palette.axisText, fontSize: 12 },
        splitLine: { lineStyle: { color: palette.grid } },
        splitArea: { show: false },
        axisLine: { lineStyle: { color: palette.grid } },
      },
      series: [
        {
          type: "radar",
          data: [
            {
              value: dimensions.map((dimension) => dimension.score),
              name: scenarioTitle ? `${scenarioTitle} · 本次报告` : "本次报告",
              areaStyle: { color: palette.series[0], opacity: 0.18 },
              lineStyle: { color: palette.series[0], width: 2 },
              itemStyle: { color: palette.series[0] },
            },
          ],
        },
      ],
    }),
  });

  return (
    <ChartCanvas containerRef={containerRef} ready={ready} failed={failed} minHeight="radar" />
  );
}
