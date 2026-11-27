import { forwardRef } from "react";
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export interface EvidenceMarkProps {
  children: ReactNode;
  className?: string;
  /** 定位锚点 id（「定位证据」滚动目标）。 */
  id?: string;
  /** 设为 -1 时可被脚本聚焦（键盘用户跳转到证据处）。 */
  tabIndex?: number;
}

/**
 * 行内证据高亮（design.md §1.7 四通道）：
 * ① 暖底 ② 深赭字 ③ 2px 实线下划线 ④ 「证据」pill（.evidence-mark::after）。
 * 被标注的原文必须可选中复制（design.md §6.7）。
 */
export const EvidenceMark = forwardRef<HTMLElement, EvidenceMarkProps>(function EvidenceMark(
  { children, className, id, tabIndex },
  ref,
) {
  return (
    <mark
      ref={ref}
      id={id}
      tabIndex={tabIndex}
      className={cn("evidence-mark", tabIndex === -1 && "rounded-[2px]", className)}
    >
      {children}
    </mark>
  );
});

export interface EvidenceQuoteProps {
  /** 证据出处 ID（等宽，design.md §2.4）。 */
  sourceId: string;
  children: ReactNode;
  className?: string;
}

/**
 * 证据引文块（design.md §4.9 / §1.7）：evidence-bg 底 + 左侧 3px evidence-mark 条
 * + evidence-text 引文 + 块标题「证据」与出处 ID。
 */
export function EvidenceQuote({
  sourceId,
  children,
  className,
}: EvidenceQuoteProps): React.JSX.Element {
  return (
    <figure className={cn("m-0", className)}>
      <blockquote className="evidence-quote m-0">
        <p className="text-body">{children}</p>
      </blockquote>
      <figcaption className="mt-2 flex flex-wrap items-center gap-2 text-micro text-ink-faint">
        <span className="rounded-full bg-evidence-tag-bg px-1.5 py-0.5 font-medium text-evidence-tag-text">
          证据
        </span>
        <span className="cs-numeric text-left">{sourceId}</span>
      </figcaption>
    </figure>
  );
}
