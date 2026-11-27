import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface ChartContainerProps {
  /** 图表标题。 */
  title: string;
  /** 一句中文结论摘要，作为 role="img" 的 aria-label（design.md §4.12）。 */
  summary: string;
  /** 画布内容：echarts 容器（后续 dynamic import + ssr:false）。 */
  children: ReactNode;
  /** 等价数据表：与图表同源，caption 必须含「等价数据」。 */
  table: ReactNode;
  /** 图例（text-micro，10px 色块 + 文字，置于画布上方右侧）。 */
  legend?: ReactNode;
  /** 雷达图 360px，其余 320px。 */
  minHeight?: "radar" | "default";
  empty?: ReactNode;
  className?: string;
}

/**
 * 图表容器（design.md §4.12）：
 * <figure> + role="img" + aria-label（结论摘要）+ <figcaption> + <details> 等价数据表。
 * 产品底线要求「雷达图、成长图有等价文字 / 表格」，这是最贴合语义且最省成本的容器。
 */
export function ChartContainer({
  title,
  summary,
  children,
  table,
  legend,
  minHeight = "default",
  empty,
  className,
}: ChartContainerProps): React.JSX.Element {
  return (
    <figure
      className={cn("m-0 rounded-lg border border-line bg-surface p-5", className)}
    >
      <div className="mb-3 flex flex-wrap items-start justify-between gap-3">
        <h3 className="text-h3 font-semibold text-ink">{title}</h3>
        {legend ? <div className="flex flex-wrap items-center gap-3 text-micro text-ink-soft">{legend}</div> : null}
      </div>
      <div
        role="img"
        aria-label={summary}
        className={cn(
          "flex items-center justify-center rounded-md border border-line bg-canvas",
          minHeight === "radar" ? "min-h-[360px]" : "min-h-[320px]",
        )}
      >
        {empty ?? children}
      </div>
      <figcaption className="mt-3 text-help text-ink-soft">
        {summary}
      </figcaption>
      <details className="mt-2">
        <summary className="cursor-pointer text-help text-primary">查看等价数据表</summary>
        <div className="mt-3">{table}</div>
      </details>
    </figure>
  );
}
