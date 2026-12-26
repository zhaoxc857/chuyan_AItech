"use client";

import { useId } from "react";
import { cn } from "@/lib/cn";
import { ANSWER_CODE_POINT_LIMIT, countCodePoints, counterLevel } from "@/lib/answer-counter";
import { IconWarning } from "../ui/icons";

export interface AnswerComposerProps {
  value: string;
  onChange: (value: string) => void;
  /** 提交；Ctrl+Enter 触发（design.md §6.5：练习页可纯键盘完成）。 */
  onSubmit?: () => void;
  disabled?: boolean;
  label?: string;
  help?: string;
  placeholder?: string;
  error?: string;
  limit?: number;
  className?: string;
}

/**
 * 作答区（design.md §4.4 / §6.4 / §6.5）：
 * - `textarea#answer` 与 `#answer-counter` 是 qa 回归依赖的语义锚点；
 * - 码点计数按 Unicode code point（代理对只算 1）；
 * - ≥90% 时**同时**变色与显示文字「接近上限」，≥100% 显示「已达上限，需删减」
 *   ——色盲用户看不到颜色变化，文字通道必须保留；
 * - 超过上限时额外给「警告图标 + 文字说明 + aria-invalid」三通道（不只变红）；
 * - Ctrl+Enter 提交，全程可键盘完成。
 */
export function AnswerComposer({
  value,
  onChange,
  onSubmit,
  disabled = false,
  label = "你的作答",
  help = "写清你的判断与理由；报告中的证据会引用你在这里写下的原话。",
  placeholder = "写下你的回答…",
  error,
  limit = ANSWER_CODE_POINT_LIMIT,
  className,
}: AnswerComposerProps): React.JSX.Element {
  const autoId = useId();
  const helpId = `${autoId}-help`;
  const count = countCodePoints(value);
  const level = counterLevel(count, limit);
  // 超过上限（>limit）才是契约拒绝的 422 区间：正好 limit 码点仍可提交
  // （TurnCreateTextRequest.text 为 1–1,500 码点，含端点）。
  const over = count > limit;
  const invalid = Boolean(error) || over;
  const overBy = over ? count - limit : 0;

  return (
    <div className={className}>
      <div className="mb-1.5 flex items-baseline justify-between gap-3">
        <label htmlFor="answer" className="text-help font-medium text-ink-soft">
          {label}
        </label>
        <span
          id="answer-counter"
          aria-live="off"
          className={cn(
            "cs-numeric text-left text-micro",
            level === "over" && "text-danger",
            level === "near" && "text-warning",
            level === "normal" && "text-ink-faint",
          )}
        >
          {count}/{limit}
          {level === "near" ? " · 接近上限" : null}
          {level === "over" ? (over ? " · 已达上限，需删减" : " · 已达上限") : null}
        </span>
      </div>
      <textarea
        id="answer"
        value={value}
        disabled={disabled}
        aria-invalid={invalid || undefined}
        aria-describedby={cn((help || invalid) && helpId, "answer-counter") || undefined}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.nativeEvent?.isComposing || event.keyCode === 229) return;
          if (onSubmit && (event.ctrlKey || event.metaKey) && event.key === "Enter") {
            event.preventDefault();
            onSubmit();
          }
        }}
        placeholder={placeholder}
        className={cn(
          "min-h-24 w-full resize-y rounded-md border border-line-strong bg-surface px-3 py-2 text-body leading-[1.7] text-ink",
          "placeholder:text-ink-faint transition-[border-color] duration-120 ease-out",
          "hover:border-line-strong-hover focus-visible:border-primary",
          "disabled:cursor-not-allowed disabled:border-line disabled:bg-disabled-bg disabled:text-disabled",
          "read-only:border-line read-only:bg-sunken",
          invalid && "border-danger hover:border-danger focus-visible:border-danger",
        )}
      />
      {over ? (
        <p id={helpId} className="mt-1.5 flex items-start gap-1.5 text-help text-danger">
          <IconWarning size={16} className="mt-0.5 shrink-0" />
          <span>
            超出 {overBy} 个字，请精简到 {limit} 字以内或分多轮发送。
          </span>
        </p>
      ) : invalid ? (
        <p id={helpId} className="mt-1.5 flex items-start gap-1.5 text-help text-danger">
          <IconWarning size={16} className="mt-0.5 shrink-0" />
          <span>{error}</span>
        </p>
      ) : help ? (
        <p id={helpId} className="mt-1.5 text-help text-ink-soft">
          {help}
        </p>
      ) : null}
    </div>
  );
}
