"use client";

import { useCallback, useId, useRef, useState } from "react";
import { cn } from "@/lib/cn";
import { announce } from "@/lib/announcer";
import { isExactCodepointRange, sliceByCodepoints } from "@/utils/text";
import { EvidenceMark } from "./Evidence";
import { Button } from "@/components/ui/Button";
import type { EvidenceRef } from "@/types/models";

export interface AnswerWithHighlightProps {
  /** 学生已确认的作答原文。 */
  text: string;
  /** 证据引用（码点半开区间）。缺省时不渲染高亮，只展示原文。 */
  evidence?: EvidenceRef;
  className?: string;
}

/**
 * 带证据高亮的作答原文（design.md §1.7 / §4.9 / §6.7）：
 *
 * - **四通道高亮**：暖底 + 深赭字 + 2px 下划线 + 「证据」pill（见 `.evidence-mark`）；
 * - **可选中复制**：原文区域 `user-select: text`，另给「复制原文」按钮
 *   （学生要把自己的证据粘到别处时不必手动拖选）；
 * - **定位证据**：「定位证据」把 `<mark>` 滚进视口并聚焦，键盘用户也能跳到证据处。
 */
export function AnswerWithHighlight({
  text,
  evidence,
  className,
}: AnswerWithHighlightProps): React.JSX.Element {
  const markId = useId();
  const markRef = useRef<HTMLElement | null>(null);
  const [copied, setCopied] = useState(false);

  const hasRange = evidence !== undefined &&
    isExactCodepointRange(text, evidence.startCp, evidence.endCp, evidence.quote);

  const onLocate = useCallback((): void => {
    const node = markRef.current;
    if (!node) return;
    node.scrollIntoView({
      block: "center",
      behavior: window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "instant" : "smooth",
    });
    node.focus();
  }, []);

  const onCopy = useCallback((): void => {
    const value = text;
    void (async () => {
      try {
        await navigator.clipboard.writeText(value);
        setCopied(true);
        announce("已复制这段作答原文");
        window.setTimeout(() => setCopied(false), 2000);
      } catch {
        announce("复制失败，请手动选中原文复制");
      }
    })();
  }, [text]);

  const annotated = (): React.ReactNode => {
    if (!hasRange || !evidence) return text;
    const { before, target, after } = sliceByCodepoints(text, evidence.startCp, evidence.endCp);
    if (!target) return text;
    return (
      <>
        {before}
        <EvidenceMark
          ref={markRef}
          id={markId}
          tabIndex={-1}
          className="rounded-[2px]"
        >
          {target}
        </EvidenceMark>
        {after}
      </>
    );
  };

  return (
    <div className={cn("group", className)}>
      <p className="whitespace-pre-wrap text-body leading-[1.7] text-ink [&::selection]:bg-primary-tint-strong">
        {annotated()}
      </p>
      <div className="mt-2 flex flex-wrap items-center gap-2">
        {hasRange ? (
          <Button variant="ghost" size="sm" onClick={onLocate} aria-controls={markId}>
            定位证据
          </Button>
        ) : null}
        <Button variant="ghost" size="sm" onClick={onCopy}>
          {copied ? "已复制" : "复制原文"}
        </Button>
      </div>
    </div>
  );
}
