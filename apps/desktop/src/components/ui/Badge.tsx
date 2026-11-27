import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export type BadgeVariant =
  | "neutral"
  | "primary"
  | "accent"
  | "success"
  | "warning"
  | "danger"
  | "info";

export interface BadgeProps {
  variant?: BadgeVariant;
  /** 前置 6px 实色圆点（默认）；传 icon 则改为 14px 图标。 */
  dot?: boolean;
  icon?: ReactNode;
  className?: string;
  children: ReactNode;
}

/**
 * 徽标（design.md §4.5）：高 22px / radius-full / padding 2px sp-2 / text-micro / 500。
 * 结构 = tint 底 + on-tint 字 + 实色圆点或图标，「色 + 字 + 点」三通道，
 * 不让色盲用户靠猜（「未观察到」「不可比」「固定话术」是核心语义）。
 */
const VARIANTS: Record<BadgeVariant, { shell: string; dot: string }> = {
  neutral: { shell: "bg-sunken text-ink-soft", dot: "bg-line-strong" },
  primary: { shell: "bg-primary-tint text-primary-on-tint", dot: "bg-primary" },
  accent: { shell: "bg-accent-tint text-accent-on-tint", dot: "bg-accent" },
  success: { shell: "bg-success-tint text-success-on-tint", dot: "bg-success" },
  warning: { shell: "bg-warning-tint text-warning-on-tint", dot: "bg-warning" },
  danger: { shell: "bg-danger-tint text-danger-on-tint", dot: "bg-danger" },
  info: { shell: "bg-info-tint text-info-on-tint", dot: "bg-info" },
};

export function Badge({
  variant = "neutral",
  dot = true,
  icon,
  className,
  children,
}: BadgeProps): React.JSX.Element {
  const tone = VARIANTS[variant];
  return (
    <span
      className={cn(
        "inline-flex h-[22px] select-none items-center gap-1.5 rounded-full px-2 text-micro font-medium",
        tone.shell,
        className,
      )}
    >
      {icon ? (
        <span className="flex size-3.5 shrink-0 items-center justify-center">{icon}</span>
      ) : dot ? (
        <span aria-hidden="true" className={cn("size-1.5 shrink-0 rounded-full", tone.dot)} />
      ) : null}
      {children}
    </span>
  );
}
