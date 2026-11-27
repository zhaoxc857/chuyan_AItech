"use client";

import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { IconClose, IconInfo, IconSuccess, IconWarning } from "./icons";

export type NoticeVariant = "info" | "success" | "warning" | "danger";

export interface NoticeProps {
  variant?: NoticeVariant;
  title?: ReactNode;
  children?: ReactNode;
  /** 危险 / 阻塞用 role="alert"，提示用 role="status"（design.md §4.6）。 */
  assertive?: boolean;
  /** 可关闭变体：32×32 ghost 图标按钮。 */
  onDismiss?: () => void;
  dismissLabel?: string;
  className?: string;
}

const TONES: Record<
  NoticeVariant,
  { shell: string; bar: string; icon: string; iconNode: ReactNode }
> = {
  info: {
    shell: "bg-info-tint text-info-on-tint",
    bar: "border-l-info",
    icon: "text-info",
    iconNode: <IconInfo size={20} />,
  },
  success: {
    shell: "bg-success-tint text-success-on-tint",
    bar: "border-l-success",
    icon: "text-success",
    iconNode: <IconSuccess size={20} />,
  },
  warning: {
    shell: "bg-warning-tint text-warning-on-tint",
    bar: "border-l-warning",
    icon: "text-warning",
    iconNode: <IconWarning size={20} />,
  },
  danger: {
    shell: "bg-danger-tint text-danger-on-tint",
    bar: "border-l-danger",
    icon: "text-danger",
    iconNode: <IconWarning size={20} />,
  },
};

/**
 * 提示条（design.md §4.6）：radius-md / 语义 tint 底 / padding sp-3 sp-4 /
 * 左侧 20px 语义实色图标 + 3px 左侧实色条 + 内容区（标题 text-body 600）。
 */
export function Notice({
  variant = "info",
  title,
  children,
  assertive = false,
  onDismiss,
  dismissLabel = "关闭提示",
  className,
}: NoticeProps): React.JSX.Element {
  const tone = TONES[variant];
  return (
    <div
      role={assertive ? "alert" : "status"}
      className={cn(
        "flex gap-3 rounded-md border-l-[3px] py-3 pr-4 pl-3",
        tone.shell,
        tone.bar,
        className,
      )}
    >
      <span className={cn("mt-0.5 shrink-0", tone.icon)}>{tone.iconNode}</span>
      <div className="min-w-0 flex-1">
        {title ? <p className="text-body font-semibold">{title}</p> : null}
        {children ? <div className="text-help">{children}</div> : null}
      </div>
      {onDismiss ? (
        <button
          type="button"
          onClick={onDismiss}
          aria-label={dismissLabel}
          className="-my-1 flex size-8 shrink-0 items-center justify-center rounded-md text-current transition-colors duration-120 ease-out hover:bg-canvas"
        >
          <IconClose size={16} />
        </button>
      ) : null}
    </div>
  );
}
