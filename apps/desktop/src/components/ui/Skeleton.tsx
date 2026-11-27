import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface SkeletonProps {
  className?: string;
  /** 文本行（高 12px / radius 3px）或方块（radius-md）。 */
  shape?: "line" | "block";
}

/**
 * 骨架屏（design.md §4.11）：底 sunken；shimmer 动画在
 * prefers-reduced-motion 下降为静态 sunken + opacity .7（见 globals.css）。
 */
export function Skeleton({ className, shape = "line" }: SkeletonProps): React.JSX.Element {
  return (
    <span
      aria-hidden="true"
      className={cn(
        "cs-skeleton block",
        shape === "line" ? "h-3 rounded-[3px]" : "rounded-md",
        className,
      )}
    />
  );
}

export interface SkeletonGroupProps {
  /** 可见文字「正在加载」——骨架只是装饰，状态必须同时有文字。 */
  label?: string;
  rows?: number;
  className?: string;
  children?: ReactNode;
}

/** 骨架容器：aria-busy + 可见「正在加载」文字。 */
export function SkeletonGroup({
  label = "正在加载",
  rows = 3,
  className,
  children,
}: SkeletonGroupProps): React.JSX.Element {
  return (
    <div aria-busy="true" className={cn("space-y-3", className)}>
      {children ?? (
        <>
          {Array.from({ length: rows }, (_, index) => (
            <Skeleton key={index} className={index === rows - 1 ? "w-2/3" : "w-full"} />
          ))}
        </>
      )}
      <p className="text-help text-ink-soft">{label}</p>
    </div>
  );
}
