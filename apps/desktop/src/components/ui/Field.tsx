"use client";

import { useId } from "react";
import type {
  InputHTMLAttributes,
  ReactNode,
  SelectHTMLAttributes,
  TextareaHTMLAttributes,
} from "react";
import { cn } from "@/lib/cn";
import { IconWarning } from "./icons";

/** label：text-help / 500 / text-secondary，下边距 6px（design.md §4.4）。 */
const LABEL = "mb-1.5 block text-help font-medium text-ink-soft";

/** 控件公共规格：高 40px / radius-md / surface / 1px border-strong / px-3 / text-body。 */
const CONTROL =
  "w-full rounded-md border border-line-strong bg-surface px-3 text-body text-ink " +
  "placeholder:text-ink-faint " +
  "transition-[border-color] duration-120 ease-out " +
  "hover:border-line-strong-hover " +
  "focus-visible:border-primary " +
  "disabled:cursor-not-allowed disabled:border-line disabled:bg-disabled-bg disabled:text-disabled " +
  "read-only:border-line read-only:bg-sunken";

/** 错误态：danger 边框（配合 aria-invalid 与文字说明，不只变红）。 */
const CONTROL_INVALID =
  "border-danger hover:border-danger focus-visible:border-danger";

interface FieldMeta {
  label: string;
  /** 帮助文字（常态）。 */
  help?: ReactNode;
  /** 错误文字（aria-invalid 时显示，带警告图标）。 */
  error?: ReactNode;
  required?: boolean;
  /** 码点计数器等右对齐附加信息。 */
  counter?: ReactNode;
  className?: string;
}

function FieldFrame({
  label,
  help,
  error,
  required,
  counter,
  controlId,
  describedBy,
  className,
  children,
}: FieldMeta & {
  controlId: string;
  describedBy?: string;
  children: ReactNode;
}): React.JSX.Element {
  return (
    <div className={className}>
      <div className="flex items-baseline justify-between gap-3">
        <label className={LABEL} htmlFor={controlId}>
          {label}
          {required ? (
            <span className="ml-0.5 text-danger" aria-hidden="true">
              *
            </span>
          ) : null}
        </label>
        {counter ? <div className="mb-1.5 shrink-0">{counter}</div> : null}
      </div>
      {children}
      {error ? (
        <p
          id={describedBy}
          className="mt-1.5 flex items-start gap-1.5 text-help text-danger"
        >
          <IconWarning size={16} className="mt-0.5 shrink-0" />
          <span>{error}</span>
        </p>
      ) : help ? (
        <p id={describedBy} className="mt-1.5 text-help text-ink-soft">
          {help}
        </p>
      ) : null}
    </div>
  );
}

export interface InputProps
  extends Omit<InputHTMLAttributes<HTMLInputElement>, "className">,
    FieldMeta {}

export function Input({
  label,
  help,
  error,
  required,
  counter,
  className,
  id,
  ...rest
}: InputProps): React.JSX.Element {
  const autoId = useId();
  const controlId = id ?? autoId;
  const helpId = `${controlId}-help`;
  const invalid = Boolean(error);
  return (
    <FieldFrame
      label={label}
      help={help}
      error={error}
      required={required}
      counter={counter}
      controlId={controlId}
      describedBy={help || error ? helpId : undefined}
      className={className}
    >
      <input
        id={controlId}
        aria-invalid={invalid || undefined}
        aria-required={required || undefined}
        aria-describedby={help || error ? helpId : undefined}
        className={cn(CONTROL, "h-10", invalid && CONTROL_INVALID)}
        {...rest}
      />
    </FieldFrame>
  );
}

export interface TextareaProps
  extends Omit<TextareaHTMLAttributes<HTMLTextAreaElement>, "className">,
    FieldMeta {}

export function Textarea({
  label,
  help,
  error,
  required,
  counter,
  className,
  id,
  ...rest
}: TextareaProps): React.JSX.Element {
  const autoId = useId();
  const controlId = id ?? autoId;
  const helpId = `${controlId}-help`;
  const invalid = Boolean(error);
  return (
    <FieldFrame
      label={label}
      help={help}
      error={error}
      required={required}
      counter={counter}
      controlId={controlId}
      describedBy={help || error ? helpId : undefined}
      className={className}
    >
      <textarea
        id={controlId}
        aria-invalid={invalid || undefined}
        aria-required={required || undefined}
        aria-describedby={help || error ? helpId : undefined}
        className={cn(CONTROL, "min-h-24 resize-y px-3 py-2 leading-[1.7]", invalid && CONTROL_INVALID)}
        {...rest}
      />
    </FieldFrame>
  );
}

export interface SelectProps
  extends Omit<SelectHTMLAttributes<HTMLSelectElement>, "className">,
    FieldMeta {
  options: Array<{ value: string; label: string }>;
}

export function Select({
  label,
  help,
  error,
  required,
  counter,
  className,
  id,
  options,
  ...rest
}: SelectProps): React.JSX.Element {
  const autoId = useId();
  const controlId = id ?? autoId;
  const helpId = `${controlId}-help`;
  const invalid = Boolean(error);
  return (
    <FieldFrame
      label={label}
      help={help}
      error={error}
      required={required}
      counter={counter}
      controlId={controlId}
      describedBy={help || error ? helpId : undefined}
      className={className}
    >
      <div className="relative">
        <select
          id={controlId}
          aria-invalid={invalid || undefined}
          aria-required={required || undefined}
          aria-describedby={help || error ? helpId : undefined}
          className={cn(
            CONTROL,
            "h-10 cursor-pointer appearance-none py-0 pr-9",
            invalid && CONTROL_INVALID,
          )}
          {...rest}
        >
          {options.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        <span
          aria-hidden="true"
          className="pointer-events-none absolute top-1/2 right-3 -translate-y-1/2 text-ink-faint"
        >
          <svg
            width="16"
            height="16"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth={1.5}
            strokeLinecap="round"
            strokeLinejoin="round"
          >
            <path d="m6 9 6 6 6-6" />
          </svg>
        </span>
      </div>
    </FieldFrame>
  );
}
