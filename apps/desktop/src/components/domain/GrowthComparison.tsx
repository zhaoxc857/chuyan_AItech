"use client";

import { useMemo, useState } from "react";
import { GrowthReview } from "./GrowthReview";
import { Card } from "@/components/ui/Card";
import { Select } from "@/components/ui/Field";
import { LinkButton } from "@/components/ui/LinkButton";
import { comparableRuns, compareRuns } from "@/lib/growth-insights";
import type { ProgressResponse } from "@/types/models";

const signed = (value: number) => (value > 0 ? "+" : "") + value.toFixed(1);
const when = (value: string) => new Date(value).toLocaleString("zh-CN", { hour12: false });

export function GrowthComparison({ progress, labels }: {progress: ProgressResponse; labels: Record<string, string>}) {
  const [chosen, setChosen] = useState("");
  const [reference, setReference] = useState<"first" | "previous">("previous");
  const runs = useMemo(() => comparableRuns(progress), [progress]);
  const run = runs.find(r => r.seriesId === chosen) ?? runs[0];
  if (!run) return (
    <Card title="两次练习对照">
      <p className="text-body text-ink-soft">同一比较组需要两份完整的外部评审报告。模拟、缺分或采用预设话术补救的练习不计算变化。</p>
    </Card>
  );
  const { latest, before, dimensions, delta } = compareRuns(run, reference);
  const lower = dimensions.filter(d => d.delta < 0).sort((a, b) => a.delta - b.delta)[0];
  const focus = lower ?? [...dimensions].sort((a,b)=>a.to-b.to)[0];
  return (
    <Card padded="roomy">
      <div className="grid items-end gap-4 lg:grid-cols-[1fr_minmax(0,1fr)_12rem]">
        <div>
          <h2 className="text-h2 font-semibold text-ink">两次练习对照</h2>
          <p className="mt-1 text-help text-ink-soft">同组共 {run.points.length} 次完整评审</p>
        </div>
        <Select label="比较组" value={run.seriesId}
          options={runs.map((item, i) => ({ value: item.seriesId,
            label: item.scenarioStableKey.toUpperCase() + " · " + item.comparisonGroup + "（组 " + (i + 1) + "）" }))}
          onChange={e => setChosen(e.target.value)} />
        <Select label="与最近一次对照" value={reference}
          options={[{value:"previous", label:"上一次"}, {value:"first", label:"本组第一次"}]}
          onChange={e => setReference(e.target.value === "first" ? "first" : "previous")} />
      </div>
      <div className="mt-5 grid gap-5 lg:grid-cols-[minmax(15rem,0.8fr)_minmax(0,1.6fr)]">
        <div className="rounded-xl bg-primary-tint p-5 text-primary-on-tint">
          <p className="text-help font-semibold">综合分变化</p>
          <p className="cs-numeric mt-2 text-h1 font-semibold" aria-live="polite">{signed(delta)} 分</p>
          <p className="cs-numeric mt-1 text-body">{before.overallScore.toFixed(1)} → {latest.overallScore.toFixed(1)}</p>
          <dl className="mt-5 space-y-2 text-help">
            <div><dt>{reference === "first" ? "本组第一次" : "上一次"}</dt><dd>{when(before.measuredAt)}</dd></div>
            <div><dt>最近一次</dt><dd>{when(latest.measuredAt)}</dd></div>
          </dl>
        </div>
        <div>
          <h3 className="text-h3 font-semibold text-ink">两次都有分数的维度</h3>
          {dimensions.length ? (
            <ul className="mt-2 divide-y divide-line">
              {dimensions.map(d => (
                <li key={d.code} className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1 py-2 text-body">
                  <span>{labels[d.code] ?? d.code}</span>
                  <span className="cs-numeric inline-flex items-center gap-2">
                    <span className="text-ink-soft">{d.from.toFixed(1)} → {d.to.toFixed(1)}</span>
                    <strong className="min-w-16 text-right text-ink">{signed(d.delta)}</strong>
                  </span>
                </li>
              ))}
            </ul>
          ) : <p className="mt-2 text-help text-ink-soft">两份报告暂无可对照的维度分。</p>}
          {focus && <p className="mt-3 text-body text-ink">
            {lower ? "降幅最大的是" : "本次可先复盘"}「{labels[focus.code] ?? focus.code}」。可在下方对照两次原话，再试着改写一轮。
          </p>}
        </div>
      </div>
      <p className="mt-4 text-help text-ink-soft">这些差值只描述两次作答。一次波动不足以判断能力上升或下降。</p>
      <div className="mt-4 flex flex-wrap gap-2">
        <LinkButton href={"/report?session=" + encodeURIComponent(before.sessionId)} size="sm" variant="secondary">对照报告</LinkButton>
        <LinkButton href={"/report?session=" + encodeURIComponent(latest.sessionId)} size="sm" variant="secondary">最近报告</LinkButton>
        <LinkButton href={"/scenario?id=" + encodeURIComponent(run.scenarioStableKey)} size="sm">再练同一题</LinkButton>
      </div>
      <GrowthReview key={JSON.stringify([run.seriesId, reference, before.sessionId, latest.sessionId])}
        run={run} reference={reference} focus={focus?.code} />
    </Card>
  );
}
