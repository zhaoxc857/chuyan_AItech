"use client";

import { useCallback, useEffect, useId, useRef } from "react";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";
import { Button } from "./Button";
import { IconClose } from "./icons";

export interface DialogProps {
  open: boolean;
  onClose: () => void;
  title: string;
  children?: ReactNode;
  /** 操作区；右对齐，主操作放最右。 */
  footer?: ReactNode;
  /** 危险确认：面板收窄到 400px，从版式上与普通对话框区分。 */
  variant?: "default" | "danger";
  /** 危险确认时把初始焦点放在「取消」（安全默认，design.md §4.10）。 */
  initialFocusSelector?: string;
  className?: string;
}

const FOCUSABLE =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

/**
 * 对话框（design.md §4.10）：
 * role="dialog" aria-modal="true" aria-labelledby；焦点陷阱；Escape 关闭；
 * 关闭后焦点返回触发元素；打开时焦点落在面板内第一个可聚焦元素
 * （危险确认默认落在「取消」）。
 */
export function Dialog({
  open,
  onClose,
  title,
  children,
  footer,
  variant = "default",
  initialFocusSelector,
  className,
}: DialogProps): React.JSX.Element {
  const titleId = useId();
  const panelRef = useRef<HTMLDivElement | null>(null);
  const returnFocusRef = useRef<HTMLElement | null>(null);

  const focusFirst = useCallback(() => {
    const panel = panelRef.current;
    if (!panel) return;
    const preferred = initialFocusSelector
      ? panel.querySelector<HTMLElement>(initialFocusSelector)
      : null;
    const target = preferred ?? panel.querySelector<HTMLElement>(FOCUSABLE);
    target?.focus();
  }, [initialFocusSelector]);

  // 打开时记录触发元素并把焦点移入面板。
  useEffect(() => {
    if (!open) return;
    returnFocusRef.current = document.activeElement as HTMLElement | null;
    const raf = window.requestAnimationFrame(focusFirst);
    return () => window.cancelAnimationFrame(raf);
  }, [open, focusFirst]);

  // 关闭后焦点归还。
  useEffect(() => {
    if (open) return;
    const node = returnFocusRef.current;
    if (node && typeof node.focus === "function") node.focus();
    returnFocusRef.current = null;
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        event.stopPropagation();
        onClose();
        return;
      }
      if (event.key !== "Tab") return;
      const panel = panelRef.current;
      if (!panel) return;
      const items = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        (node) => node.offsetParent !== null || node === document.activeElement,
      );
      if (items.length === 0) return;
      const first = items[0];
      const last = items[items.length - 1];
      if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      } else if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      }
    };
    document.addEventListener("keydown", onKeyDown, true);
    return () => document.removeEventListener("keydown", onKeyDown, true);
  }, [open, onClose]);

  if (!open) return <></>;

  return (
    <div
      className="cs-dialog-scrim fixed inset-0 z-50 flex items-center justify-center bg-scrim p-4 backdrop-blur-[2px]"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className={cn(
          "w-full rounded-xl bg-raised p-6 shadow-lg",
          variant === "danger" ? "max-w-[400px]" : "max-w-[480px]",
          className,
        )}
      >
        <div className="mb-4 flex items-start justify-between gap-4">
          <h2 id={titleId} className="text-h2 font-semibold text-ink">
            {title}
          </h2>
          <Button
            variant="ghost"
            size="md"
            iconOnly
            aria-label="关闭对话框"
            onClick={onClose}
            className="-mt-1 -mr-2 size-8 min-w-0"
            icon={<IconClose size={16} />}
          />
        </div>
        <div className="text-body text-ink-soft">{children}</div>
        {footer ? <div className="mt-6 flex justify-end gap-3">{footer}</div> : null}
      </div>
    </div>
  );
}
