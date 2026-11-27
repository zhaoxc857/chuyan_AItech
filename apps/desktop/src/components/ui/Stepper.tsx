import { cn } from "@/lib/cn";
import { IconCheck } from "./icons";

export interface Step {
  key: string;
  label: string;
}

export interface StepperProps {
  steps: Step[];
  /** 当前步骤索引（0 起）。 */
  current: number;
  className?: string;
}

/**
 * 阶段步进器（design.md §4.8）：三态各用「填充 / 2px 描边 / ✓ 图标」区分，
 * 不依赖颜色；当前态用 2px 描边而非改色，灰度与打印下仍突出。
 * 方块而非圆形，与「文档」气质一致。
 */
export function Stepper({ steps, current, className }: StepperProps): React.JSX.Element {
  return (
    <ol className={cn("flex select-none items-center gap-2", className)}>
      {steps.map((step, index) => {
        const done = index < current;
        const active = index === current;
        return (
          <li key={step.key} className="flex min-w-0 flex-1 items-center gap-2">
            <span
              aria-current={active ? "step" : undefined}
              title={step.label}
              className={cn(
                "flex size-6 shrink-0 items-center justify-center rounded-md text-help font-semibold",
                done && "bg-primary text-on-primary",
                active && "border-2 border-primary bg-primary-tint text-primary-on-tint",
                !done && !active && "border border-line-strong bg-surface text-ink-faint",
              )}
            >
              {done ? <IconCheck size={14} /> : index + 1}
            </span>
            <span
              className={cn(
                "truncate text-help",
                active && "font-semibold text-ink",
                done && "text-ink-soft",
                !done && !active && "text-ink-faint",
              )}
            >
              {step.label}
            </span>
            {index < steps.length - 1 ? (
              <span
                aria-hidden="true"
                className={cn(
                  "h-0.5 min-w-2 flex-1 rounded-full",
                  done ? "bg-primary" : "bg-line",
                )}
              />
            ) : null}
          </li>
        );
      })}
    </ol>
  );
}
