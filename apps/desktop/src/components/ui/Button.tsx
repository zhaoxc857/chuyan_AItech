"use client";

import { forwardRef, useEffect, useRef, useState } from "react";
import type { ButtonHTMLAttributes, ReactNode } from "react";
import { cn } from "@/lib/cn";
import { Spinner } from "./Spinner";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "md" | "sm";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** 加载中：文案前加 16px spinner，aria-busy，禁止重复提交，宽度锁定。 */
  loading?: boolean;
  /** 加载时替换按钮可见文案（可选）；不提供则保留原文案。 */
  loadingLabel?: string;
  /** 图标按钮：方形，无最小宽度，必须提供 ariaLabel。 */
  iconOnly?: boolean;
  icon?: ReactNode;
}

/**
 * 按钮基础规格（design.md §4.1）：md 高 40 / sm 高 32，圆角 radius-md，
 * 字重 600，过渡 120ms ease-out。导出供 LinkButton 复用，保证「链接长得像按钮」时
 * 视觉完全一致（不复制一套类名，避免两处漂移）。
 */
export const BUTTON_BASE =
  "cs-button inline-flex items-center justify-center rounded-md border font-semibold " +
  "transition-[background-color,border-color,color] duration-120 ease-out select-none";

export const BUTTON_VARIANTS: Record<ButtonVariant, string> = {
  primary:
    "bg-primary text-on-primary border-primary hover:bg-primary-hover hover:border-primary-hover active:bg-primary-active active:border-primary-active",
  secondary:
    "bg-surface text-primary border-line-strong hover:bg-primary-tint hover:text-primary-on-tint hover:border-primary active:bg-primary-tint-strong",
  ghost:
    "bg-transparent text-primary border-transparent hover:bg-primary-tint hover:text-primary-on-tint active:bg-primary-tint-strong",
  danger:
    "bg-danger text-on-primary border-danger hover:bg-danger-hover hover:border-danger-hover active:bg-danger-active active:border-danger-active",
};

export const BUTTON_SIZES: Record<ButtonSize, string> = {
  md: "h-10 text-body gap-2 px-4 min-w-[88px]",
  sm: "h-8 text-help gap-2 px-3 min-w-[64px]",
};

export const BUTTON_DISABLED =
  "disabled:bg-disabled-bg disabled:text-disabled disabled:border-disabled-bg disabled:cursor-not-allowed disabled:shadow-none";

/** 组合出完整按钮类名（Button 与 LinkButton 共用的唯一入口）。 */
export function buttonClass(options: {
  variant?: ButtonVariant;
  size?: ButtonSize;
  className?: string;
}): string {
  const { variant = "secondary", size = "md", className } = options;
  return cn(BUTTON_BASE, BUTTON_SIZES[size], BUTTON_VARIANTS[variant], className);
}

/**
 * 按钮（design.md §4.1）：四变体 × 两尺寸全状态。
 * 焦点环由全局 :focus-visible 统一提供（outline 2px + offset 2px）。
 */
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  {
    variant = "secondary",
    size = "md",
    loading = false,
    loadingLabel,
    iconOnly = false,
    icon,
    className,
    children,
    disabled,
    type = "button",
    onClick,
    ...rest
  },
  ref,
) {
  const innerRef = useRef<HTMLButtonElement | null>(null);
  const [lockedWidth, setLockedWidth] = useState<number | undefined>(undefined);

  // 宽度锁定：进入 loading 前测量一次，避免 spinner 插入导致按钮宽度跳动。
  useEffect(() => {
    if (!loading) {
      setLockedWidth(undefined);
      return;
    }
    const node = innerRef.current;
    if (node) setLockedWidth(node.getBoundingClientRect().width);
  }, [loading]);

  const isBlocked = disabled === true || loading;

  return (
    <button
      ref={(node) => {
        innerRef.current = node;
        if (typeof ref === "function") ref(node);
        else if (ref) ref.current = node;
      }}
      type={type}
      disabled={disabled}
      aria-busy={loading || undefined}
      aria-disabled={loading && !disabled ? true : undefined}
      data-loading={loading ? "true" : undefined}
      onClick={(event) => {
        if (isBlocked) {
          event.preventDefault();
          return;
        }
        onClick?.(event);
      }}
      className={cn(
        BUTTON_BASE,
        BUTTON_SIZES[size],
        BUTTON_VARIANTS[variant],
        BUTTON_DISABLED,
        iconOnly && (size === "md" ? "size-10 min-w-0 px-0" : "size-8 min-w-0 px-0"),
        loading && "pointer-events-none",
        className,
      )}
      style={lockedWidth !== undefined ? { minWidth: `${lockedWidth}px` } : undefined}
      {...rest}
    >
      {loading ? <Spinner /> : icon}
      {loading && loadingLabel ? <span>{loadingLabel}</span> : children}
    </button>
  );
});
