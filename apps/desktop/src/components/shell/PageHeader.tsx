"use client";

import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { Button } from "../ui/Button";
import { IconMenu } from "../ui/icons";
import { useShellDrawer } from "./shell-context";

export interface PageHeaderProps {
  title: string;
  subtitle?: ReactNode;
  breadcrumb?: Array<{ label: string; href?: string }>;
  actions?: ReactNode;
  className?: string;
}

/**
 * 页头（design.md §5.4）：与内容同底（canvas）、只用 1px 线分隔；
 * padding sp-4 sp-8（响应式 sp-4 / sp-7 / sp-8），min-height 72px；
 * 左列面包屑 → h1 → 副标题，右列操作区。
 * narrow 档左侧出现 40×40 菜单按钮用于打开抽屉。
 */
export function PageHeader({
  title,
  subtitle,
  breadcrumb,
  actions,
  className,
}: PageHeaderProps): React.JSX.Element {
  const { openDrawer, drawerOpen, drawerId } = useShellDrawer();
  return (
    <header
      className={cn(
        "cs-header flex min-h-header flex-col items-start justify-between gap-3 border-b border-line bg-canvas px-4 py-4 min-compact:flex-row min-compact:gap-6 lg:px-7 xl:px-8",
        className,
      )}
    >
      <div className="flex min-w-0 items-start gap-3">
        <Button
          variant="ghost"
          size="md"
          iconOnly
          aria-label="打开导航菜单"
          aria-haspopup="dialog"
          aria-expanded={drawerOpen}
          aria-controls={drawerId}
          onClick={openDrawer}
          className="size-10 min-w-0 shrink-0 min-compact:hidden"
          icon={<IconMenu size={20} />}
        />
        {/* Tauri 自定义标题栏拖拽区：与左侧 rail 的品牌区共存，高 56px */}
        <div
          data-tauri-drag-region
          className="min-h-14 min-w-0 flex-1 select-none"
        >
          {breadcrumb && breadcrumb.length > 0 ? (
            <nav aria-label="面包屑" className="text-help text-ink-soft">
              {breadcrumb.map((crumb, index) => (
                <span key={`${crumb.label}-${index}`}>
                  {index > 0 ? <span aria-hidden="true"> / </span> : null}
                  {crumb.href ? (
                    <a href={crumb.href} className="hover:text-ink">
                      {crumb.label}
                    </a>
                  ) : (
                    <span>{crumb.label}</span>
                  )}
                </span>
              ))}
            </nav>
          ) : null}
          <h1 className="text-h1 font-semibold text-ink">{title}</h1>
          {subtitle ? (
            <p className="mt-0.5 text-help text-ink-soft">{subtitle}</p>
          ) : null}
        </div>
      </div>
      {actions ? (
        <div className="flex shrink-0 items-center gap-3">{actions}</div>
      ) : null}
    </header>
  );
}
