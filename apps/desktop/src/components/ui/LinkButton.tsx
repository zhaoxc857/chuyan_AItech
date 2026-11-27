"use client";

import type { ReactNode } from "react";
import Link from "next/link";
import { cn } from "@/lib/cn";
import {
  BUTTON_BASE,
  BUTTON_DISABLED,
  BUTTON_SIZES,
  BUTTON_VARIANTS,
  type ButtonSize,
  type ButtonVariant,
} from "./Button";

export interface LinkButtonProps {
  href: string;
  variant?: ButtonVariant;
  size?: ButtonSize;
  /** 禁用态：渲染为不可聚焦的 span + aria-disabled，避免出现「能点但没反应」的链接。 */
  disabled?: boolean;
  className?: string;
  children: ReactNode;
  "aria-label"?: string;
}

/**
 * 链接按钮（design.md §4.1 + §6.5）：
 * 视觉与 Button 完全同源（共用 BUTTON_* 类映射），但渲染 `<a>` 而非 `<button>`。
 *
 * **为什么需要它**：`<Link><Button/></Link>` 会产出 `<a><button></button></a>`——
 * HTML 规范禁止交互元素嵌套，读屏会只念其中一个，键盘用户也可能被 Tab 顺序骗到。
 * 目录卡「查看任务」、详情页「返回任务库」这类「看起来是按钮、语义是导航」的控件
 * 一律走本组件；真正的动作（提交 / 放弃 / 重试）仍用 Button。
 */
export function LinkButton({
  href,
  variant = "primary",
  size = "md",
  disabled = false,
  className,
  children,
  ...rest
}: LinkButtonProps): React.JSX.Element {
  const classes = cn(
    BUTTON_BASE,
    BUTTON_SIZES[size],
    BUTTON_VARIANTS[variant],
    BUTTON_DISABLED,
    disabled && "pointer-events-none border-disabled-bg bg-disabled-bg text-disabled shadow-none",
    className,
  );

  if (disabled) {
    return (
      <span aria-disabled="true" className={classes} {...rest}>
        {children}
      </span>
    );
  }

  return (
    <Link href={href} className={classes} {...rest}>
      {children}
    </Link>
  );
}
