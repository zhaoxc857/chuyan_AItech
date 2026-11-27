import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { IconEmpty } from "./icons";

export interface EmptyStateProps {
  title: string;
  description?: ReactNode;
  icon?: ReactNode;
  action?: ReactNode;
  className?: string;
}

/**
 * 空态（design.md §5.5）：居中容器 max-width 400px / padding 48px sp-6；
 * 48px 线性图标（text-tertiary）→ 标题 text-h3/600 → 说明 text-help → 主操作。
 * 空态必须给下一步动作，否则学生会在目录空页失去方向。
 */
export function EmptyState({
  title,
  description,
  icon,
  action,
  className,
}: EmptyStateProps): React.JSX.Element {
  return (
    <div className={cn("mx-auto max-w-[400px] px-6 py-12 text-center", className)}>
      <span className="mx-auto flex size-12 items-center justify-center text-ink-faint">
        {icon ?? <IconEmpty size={48} strokeWidth={1.5} />}
      </span>
      <h3 className="mt-4 text-h3 font-semibold text-ink">{title}</h3>
      {description ? (
        <p className="mt-2 text-help text-ink-soft">{description}</p>
      ) : null}
      {action ? <div className="mt-5">{action}</div> : null}
    </div>
  );
}
