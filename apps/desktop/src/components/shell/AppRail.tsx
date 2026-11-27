"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/cn";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { IconClose } from "../ui/icons";
import { NAV_ACCOUNT, NAV_GROUPS, type NavItem } from "./nav-items";
export type RailVariant = "full" | "compact" | "drawer";

export interface AppRailProps {
  variant: RailVariant;
  onNavigate?: () => void;
  /**
   * 数据模式徽标文案（底部槽）。
   *
   * `undefined` = 尚未挂载（SSR / 首帧客户端渲染）。此时渲染中性占位「检测中」而非
   * 猜测一个值：`isTauriShell()` 在 SSR 阶段不可知，首屏写死任一文案都会与客户端
   * 不一致 → React #418 水合 mismatch（t12 finding #1）。
   * 占位行高度与真实行一致（Badge 固定 22px），因此不产生布局跳动。
   */
  modeLabel?: string;
  className?: string;
}

function isActive(pathname: string, href: string): boolean {
  return pathname === href || pathname.startsWith(`${href}/`);
}

function NavLink({
  item,
  active,
  variant,
  onNavigate,
}: {
  item: NavItem;
  active: boolean;
  variant: RailVariant;
  onNavigate?: () => void;
}): React.JSX.Element {
  const Icon = item.icon;
  const compact = variant === "compact";
  return (
    <Link
      href={item.href}
      onClick={onNavigate}
      aria-current={active ? "page" : undefined}
      title={compact ? item.label : undefined}
      aria-label={compact ? item.label : undefined}
      className={cn(
        "relative flex h-10 items-center gap-3 rounded-md px-3 transition-colors duration-120 ease-out select-none",
        compact && "size-10 justify-center px-0",
        active
          ? "bg-primary-tint font-semibold text-primary-on-tint"
          : "text-ink-soft hover:bg-canvas hover:text-ink",
      )}
    >
      {/* 激活态四通道之一：左侧 3px primary 指示条（design.md §4.3） */}
      {active ? (
        <span
          aria-hidden="true"
          className="absolute top-2.5 left-0 h-5 w-[3px] rounded-r-[2px] bg-primary"
        />
      ) : null}
      <Icon size={20} className={active ? "text-primary" : "text-ink-faint"} />
      {compact ? null : <span className="truncate text-body">{item.label}</span>}
    </Link>
  );
}

/**
 * 左侧竖排导航（design.md §4.3）：
 * 248px 完整 / compact 档 64px 图标栏 / narrow 档抽屉。
 * 激活态四通道：背景 + 文字色 + 字重 600 + 左侧 3px 指示条 + aria-current="page"。
 */
export function AppRail({
  variant,
  onNavigate,
  modeLabel,
  className,
}: AppRailProps): React.JSX.Element {
  const pathname = usePathname();
  const compact = variant === "compact";
  const accountActive = isActive(pathname, NAV_ACCOUNT.href);

  return (
    <nav
      aria-label="主导航"
      className={cn(
        "flex h-dvh flex-col overflow-y-auto border-r border-line bg-surface",
        variant === "drawer" && "fixed top-0 left-0 z-40 w-rail shadow-lg",
        variant === "compact" && "w-rail-compact",
        variant === "full" && "w-rail",
        className,
      )}
    >
      {/* 品牌区：高 56px，28px 方形标志 + 字标（compact 档只留标志） */}
      <div
        className={cn(
          "flex h-14 shrink-0 items-center px-5",
          compact && "justify-center px-0",
        )}
      >
        <span
          aria-hidden="true"
          className="flex size-7 shrink-0 items-center justify-center rounded-md bg-primary text-help font-bold text-on-primary"
        >
          雁
        </span>
        {compact ? null : (
          <span className="ml-2 truncate text-body font-bold text-ink">雏雁计划</span>
        )}
        {variant === "drawer" ? (
          <Button variant="ghost" size="sm" iconOnly icon={<IconClose size={18} />}
            aria-label="关闭导航菜单" onClick={onNavigate} className="ml-auto" />
        ) : null}
      </div>

      <div className={cn("flex-1", compact ? "px-2" : "px-3")}>
        {NAV_GROUPS.map((group) => (
          <div key={group.title} className={cn(compact ? "mt-3" : "mt-5")}>
            {compact ? null : (
              <p className="px-3 text-micro font-medium text-ink-faint">{group.title}</p>
            )}
            <div className={cn("mt-1 space-y-1", compact && "mt-2")}>
              {group.items.map((item) => (
                <NavLink
                  key={item.href}
                  item={item}
                  variant={variant}
                  active={isActive(pathname, item.href)}
                  onNavigate={onNavigate}
                />
              ))}
            </div>
          </div>
        ))}
      </div>

      {/* 底部槽：账号入口 + 模式徽标 */}
      <div
        className={cn(
          "mt-auto shrink-0 border-t border-line",
          compact ? "flex flex-col items-center gap-2 p-3" : "p-4",
        )}
      >
        <NavLink
          item={NAV_ACCOUNT}
          variant={variant}
          active={accountActive}
          onNavigate={onNavigate}
        />
        {compact ? null : (
          <div className="mt-3 flex items-center justify-between gap-2">
            <span className="text-micro text-ink-faint">数据模式</span>
            {/* 行高恒定（Badge h-[22px]），只换文案 → 无布局跳动 */}
            <Badge variant="neutral">{modeLabel ?? "检测中"}</Badge>
          </div>
        )}
        {compact && modeLabel ? (
          <span className="sr-only">数据模式：{modeLabel}</span>
        ) : null}
      </div>
    </nav>
  );
}
