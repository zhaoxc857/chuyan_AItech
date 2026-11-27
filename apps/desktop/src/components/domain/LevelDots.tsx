import { cn } from "@/lib/cn";

export type ObservationState = "observed" | "not_observed" | "not_applicable";

export interface LevelDotsProps {
  /** 1–5 等级；not_observed / not_applicable 时传 null。 */
  level: number | null;
  state: ObservationState;
  className?: string;
}

const STATE_TEXT: Record<ObservationState, string> = {
  observed: "已观察",
  not_observed: "未观察到",
  not_applicable: "不适用",
};

/**
 * 维度等级（design.md §0.2-1 / §6.4）：
 * 1–5 实心 / 空心圆点 + 等宽数字 + 文字状态，**不用红黄绿**，也**不把
 * 「未观察到」渲染成 0 分**——证据不足是独立的第三种状态。
 */
export function LevelDots({ level, state, className }: LevelDotsProps): React.JSX.Element {
  const observed = state === "observed" && level !== null;
  return (
    <span className={cn("inline-flex items-center gap-2", className)}>
      <span className="inline-flex items-center gap-1" aria-hidden="true">
        {Array.from({ length: 5 }, (_, index) => (
          <span
            key={index}
            className={cn(
              "size-2 rounded-full",
              observed && index < level! ? "bg-primary" : "border border-line-strong bg-surface",
            )}
          />
        ))}
      </span>
      <span className="cs-numeric text-left text-help text-ink">
        {observed ? level!.toFixed(1) : "—"}
      </span>
      <span className="text-help text-ink-soft">{STATE_TEXT[state]}</span>
    </span>
  );
}
