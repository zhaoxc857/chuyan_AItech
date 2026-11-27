import { cn } from "@/lib/cn";

/** 16px 加载指示器，颜色继承 currentColor（design.md §4.1 loading）。 */
export function Spinner({ className }: { className?: string }): React.JSX.Element {
  return (
    <span
      className={cn("cs-spinner", "inline-block size-4 shrink-0", className)}
      role="presentation"
    />
  );
}
