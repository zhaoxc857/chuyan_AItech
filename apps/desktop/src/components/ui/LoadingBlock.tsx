import { cn } from "@/lib/cn";
import { Skeleton } from "./Skeleton";

export interface LoadingBlockProps {
  /** 卡片骨架数量（整页加载用 3–5 个）。 */
  cards?: number;
  label?: string;
  className?: string;
}

/**
 * 整页加载态（design.md §5.5）：3–5 个卡片骨架（auto-fill minmax 300px 防半张卡）
 * + 可见「正在加载」文字；骨架 aria-busy。
 */
export function LoadingBlock({
  cards = 4,
  label = "正在加载",
  className,
}: LoadingBlockProps): React.JSX.Element {
  return (
    <div aria-busy="true" className={cn("space-y-6", className)}>
      <div
        className="grid gap-6"
        style={{ gridTemplateColumns: "repeat(auto-fill, minmax(300px, 1fr))" }}
      >
        {Array.from({ length: cards }, (_, index) => (
          <div key={index} className="rounded-lg border border-line bg-surface p-5 shadow-sm">
            <Skeleton className="mb-4 h-5 w-1/2" />
            <Skeleton className="mb-2 w-full" />
            <Skeleton className="mb-2 w-full" />
            <Skeleton className="w-2/3" />
          </div>
        ))}
      </div>
      <p className="text-help text-ink-soft">{label}</p>
    </div>
  );
}
