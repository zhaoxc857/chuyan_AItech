"use client";

import { useId } from "react";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

/**
 * 复选框 / 单选（design.md §4.4）：18×18px，accent-color 跟随主色，
 * 标签可点，命中区 ≥32px；focus-visible 由全局焦点环覆盖。
 */
export interface CheckboxProps {
  label: ReactNode;
  checked: boolean;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
  className?: string;
  id?: string;
  name?: string;
}

export function Checkbox({
  label,
  checked,
  onChange,
  disabled,
  className,
  id,
  name,
}: CheckboxProps): React.JSX.Element {
  const autoId = useId();
  const controlId = id ?? autoId;
  return (
    <div className={cn("flex items-center gap-2", className)}>
      <input
        id={controlId}
        name={name}
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
        className="size-[18px] shrink-0 cursor-pointer rounded-sm accent-primary disabled:cursor-not-allowed"
      />
      <label
        htmlFor={controlId}
        className={cn(
          "cursor-pointer text-body text-ink",
          disabled && "cursor-not-allowed text-disabled",
        )}
      >
        {label}
      </label>
    </div>
  );
}

export interface SwitchProps {
  checked: boolean;
  onChange: (checked: boolean) => void;
  label: string;
  /** 开态文字说明（与位置线索一起构成「不只用颜色」的第二通道）。 */
  onText?: string;
  offText?: string;
  disabled?: boolean;
  className?: string;
  id?: string;
}

/**
 * 开关（design.md §4.4）：44×24px，radius-full；开态圆点在右是位置线索，
 * 配 role="switch" + aria-checked，不单一依赖颜色。
 */
export function Switch({
  checked,
  onChange,
  label,
  onText = "已开启",
  offText = "已关闭",
  disabled,
  className,
  id,
}: SwitchProps): React.JSX.Element {
  const autoId = useId();
  const controlId = id ?? autoId;
  return (
    <div className={cn("flex items-center gap-3", className)}>
      <button
        id={controlId}
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={label}
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className={cn(
          "relative inline-flex h-6 w-11 shrink-0 items-center rounded-full border transition-colors duration-120 ease-out",
          "disabled:cursor-not-allowed disabled:opacity-60",
          checked
            ? "border-primary bg-primary"
            : "border-line-strong bg-line-strong",
        )}
      >
        <span
          aria-hidden="true"
          className={cn(
            "absolute size-5 rounded-full bg-surface transition-[left] duration-120 ease-out",
            checked ? "left-[22px]" : "left-0.5",
          )}
        />
      </button>
      <span className="text-body text-ink">
        {checked ? onText : offText}
      </span>
    </div>
  );
}
