"use client";

import { cn } from "@/lib/cn";

export interface LiveRegionProps {
  /** polite 播报内容（阶段推进、保存成功、连接状态变化等）。 */
  polite: string;
  /** assertive 播报内容（危险 / 阻塞）。 */
  assertive: string;
}

/**
 * aria-live 播报容器（design.md §6.3）：
 * 全局一个 polite + 一个 assertive，均为 sr-only。
 * 只播报终态与阶段变化；不播报轮询中间态、码点计数变化、骨架出现。
 */
export function LiveRegion({ polite, assertive }: LiveRegionProps): React.JSX.Element {
  return (
    <>
      <div aria-live="polite" role="status" className={cn("sr-only")}>
        {polite}
      </div>
      <div aria-live="assertive" role="alert" className="sr-only">
        {assertive}
      </div>
    </>
  );
}
