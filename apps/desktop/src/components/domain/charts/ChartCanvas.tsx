"use client";

import { cn } from "@/lib/cn";
import { Skeleton } from "@/components/ui/Skeleton";

export interface ChartCanvasProps {
  /** echarts 容器 ref（由 useEcharts 提供）。 */
  containerRef: React.RefObject<HTMLDivElement | null>;
  /** 是否已初始化（false 时显示骨架 + 「正在加载」文字，design.md §4.11 / §5.5）。 */
  ready: boolean;
  /** 图表加载失败（等价数据表仍是完整兜底）。 */
  failed?: boolean;
  /** 雷达 360px，其余 320px。 */
  minHeight?: "radar" | "default";
  className?: string;
}

/**
 * 画布区（design.md §4.12）：固定高度 320/360px，让挂载点的 size-full 有确定高度。
 * `role="img"` 由外层 ChartContainer 提供；这里只负责「echarts 挂载点 + 加载 / 失败兜底」。
 * 画布加载中不渲染空白框——骨架 + 可见文字，与全站加载态一致。
 */
export function ChartCanvas({
  containerRef,
  ready,
  failed = false,
  minHeight = "default",
  className,
}: ChartCanvasProps): React.JSX.Element {
  return (
    <div
      className={cn(
        "relative w-full",
        minHeight === "radar" ? "h-[360px]" : "h-[320px]",
        className,
      )}
    >
      <div
        ref={containerRef}
        data-chart-ready={ready ? "true" : "false"}
        className={cn("size-full", !ready && "invisible absolute inset-0")}
      />
      {!ready ? (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-3 px-6 text-center">
          {failed ? (
            <>
              <p className="text-help font-medium text-ink-soft">图表没能加载出来</p>
              <p className="text-help text-ink-faint">
                不影响阅读：展开下方「查看等价数据表」可拿到全部同源数据。
              </p>
            </>
          ) : (
            <>
              <Skeleton className="h-4 w-2/3" />
              <Skeleton className="h-4 w-1/2" />
              <p className="text-help text-ink-soft">正在加载图表</p>
            </>
          )}
        </div>
      ) : null}
    </div>
  );
}
