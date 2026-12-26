import type { HTMLAttributes, ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface CardProps extends Omit<HTMLAttributes<HTMLDivElement>, "title"> {
  /** 卡片标题（text-h3 / 600）。 */
  title?: ReactNode;
  /** 副标题 / 元信息（text-help / text-secondary）。 */
  subtitle?: ReactNode;
  /** 右上角操作区。 */
  actions?: ReactNode;
  /** 可交互：hover 边框加深 + shadow-md + translateY(-1px)。 */
  interactive?: boolean;
  /** 选中态：1px primary 边框 + 左侧 3px primary 指示条。 */
  selected?: boolean;
  /** 大卡片 / 对话框用 sp-6 内边距，其余默认 sp-5。 */
  padded?: "default" | "roomy";
}

/**
 * 卡片（design.md §4.2）：
 * 底 surface / radius-lg / 1px border-subtle / shadow-sm / 内边距 sp-5。
 * 「纸」的层级由描边 + 极淡阴影建立，不靠背景反差。
 */
export function Card({
  title,
  subtitle,
  actions,
  interactive = false,
  selected = false,
  padded = "default",
  className,
  children,
  ...rest
}: CardProps): React.JSX.Element {
  return (
    <div
      className={cn(
        "cs-card relative rounded-lg border bg-surface shadow-sm",
        padded === "roomy" ? "p-6" : "p-5",
        selected ? "border-primary shadow-md" : "border-line",
        interactive &&
          "cursor-pointer transition-[border-color,box-shadow,transform] duration-120 ease-out hover:-translate-y-px hover:border-line-strong hover:shadow-md active:translate-y-0 active:shadow-sm",
        className,
      )}
      {...rest}
    >
      {selected ? (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute top-5 left-0 h-5 w-[3px] rounded-r-[2px] bg-primary"
        />
      ) : null}
      {title || actions ? (
        <div className="mb-2 flex items-start justify-between gap-4">
          <div className="min-w-0">
            {title ? <h3 className="text-h3 font-semibold text-ink">{title}</h3> : null}
            {subtitle ? (
              <p className="mt-0.5 text-help text-ink-soft">{subtitle}</p>
            ) : null}
          </div>
          {actions ? <div className="flex shrink-0 items-center gap-3">{actions}</div> : null}
        </div>
      ) : null}
      {children}
    </div>
  );
}
