"use client";

import { Button } from "@/components/ui/Button";
import type { recentPage } from "@/lib/growth-insights";

interface Props {
  label: string;
  page: ReturnType<typeof recentPage>;
  onChange: (index: number) => void;
}

/** 最近一页排在最前，也允许直接输入页码回看长历史。 */
export function HistoryPager({ label, page: { pages, index, start, end, total }, onChange }: Props) {
  if (pages < 2) return null;
  return (
    <nav aria-label={label} className="flex flex-wrap items-center gap-2 text-help text-ink-soft">
      <span aria-live="polite" className="cs-numeric">
        第 {start + 1}–{end} 次，共 {total} 次
      </span>
      <Button type="button" size="sm" disabled={index + 1 >= pages} onClick={() => onChange(index + 1)}>更早</Button>
      <Button type="button" size="sm" disabled={!index} onClick={() => onChange(index - 1)}>较新</Button>
      {pages > 2 && (
        <Button type="button" variant="ghost" size="sm" disabled={!index} onClick={() => onChange(0)}>回到最近</Button>
      )}
      {pages > 3 && (
        <form className="flex flex-wrap items-center gap-2" onSubmit={event => {
          event.preventDefault();
          const target = Number(new FormData(event.currentTarget).get("page"));
          if (Number.isInteger(target) && target >= 1 && target <= pages) onChange(target - 1);
        }}>
          <label>
            第 <input type="number" name="page" key={index} min={1} max={pages} required defaultValue={index + 1}
              aria-label={label + "页码，第一页为最近记录"}
              className="cs-numeric h-8 w-20 rounded-md border border-line bg-surface px-2 text-ink" /> / {pages} 页
          </label>
          <Button type="submit" variant="ghost" size="sm">跳转</Button>
        </form>
      )}
    </nav>
  );
}
