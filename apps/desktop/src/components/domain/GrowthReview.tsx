"use client";

import { useId, useState } from "react";
import { api } from "@/api/client";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { judgeSource, publicModelLabel, replySource } from "@/lib/actor-source";
import { compareRuns, type ComparableRun } from "@/lib/growth-insights";
import {
  pairReportRows, readQuotedRounds, type PairedCriterion, type QuotedRound, type ReviewRecord,
} from "@/lib/growth-review";
import { DIMENSIONS, PRACTICE_TIPS } from "@/lib/practice-tips";
import type { CriterionReceipt } from "@/types/models";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { Select } from "@/components/ui/Field";
import { ReportFinding, plainFeedback } from "./ReportFinding";
import { RewritePractice } from "./RewritePractice";

interface Selection {
  run: ComparableRun;
  reference: "previous" | "first";
  focus?: string;
}

const displayTime = new Intl.DateTimeFormat("zh-CN", { dateStyle:"medium", timeStyle:"short", hour12:false });

async function loadRecord(sessionId: string): Promise<ReviewRecord> {
  const [session, report] = await Promise.all([api.session(sessionId), api.report(sessionId)]);
  return { session, report };
}

function ReviewColumn({ label, record, item, rounds, recent = false }: {
  label: string; record: ReviewRecord; item: CriterionReceipt; rounds: QuotedRound[]; recent?: boolean;
}) {
  return (
    <section aria-label={label + "作答与评语"}
      className="min-w-0 space-y-3 rounded-xl border border-line p-4 text-body text-ink [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="font-semibold">{label}</h4>
        <Badge variant={recent ? "primary" : "neutral"} dot={false}>{item.level} 级</Badge>
      </div>
      <p className="text-help text-ink-soft">{displayTime.format(new Date(record.report.generatedAt))}</p>
      {rounds.map(({ turn, quotes }) => (
        <div key={turn.turnId} className="space-y-2">
          <p className="text-help font-semibold text-ink-soft">第 {turn.ordinal} 轮 · 我的原话</p>
          {quotes.map(ref => (
            <blockquote key={ref.startCp + "-" + ref.endCp}
              className="whitespace-pre-wrap border-l-2 border-primary pl-3 font-medium">“{ref.quote}”</blockquote>
          ))}
          <details className="text-help text-ink-soft">
            <summary className="cursor-pointer font-medium text-primary">查看问题和完整作答</summary>
            <p className="mt-2 whitespace-pre-wrap">{turn.question?.text}</p>
            <p className="mt-2 whitespace-pre-wrap text-ink">{turn.studentAnswer?.text}</p>
          </details>
          <p className="pt-1 text-help font-semibold text-ink-soft">角色回应 · {replySource(turn)}</p>
          <p className="whitespace-pre-wrap">{turn.roleReply?.text || "未记录该轮回应。"}</p>
        </div>
      ))}
      <div className="space-y-2 border-t border-line pt-3">
        {item.finding ? (
          <div>
            <ReportFinding finding={item.finding} action={item.action} label="AI 评语" evidence={item.evidence}
              turns={record.session.recentTurns} />
          </div>
        ) : <p className="text-help text-ink-soft">本项没有单独的评语。</p>}
        {item.action?.trim() && <p><strong className="mr-2 font-semibold">建议</strong>{plainFeedback(item.action)}</p>}
      </div>
    </section>
  );
}

function ReviewEvidence({ before, latest, row, reference }: {
  before: ReviewRecord; latest: ReviewRecord; row: PairedCriterion; reference: Selection["reference"];
}) {
  const [chosen, setChosen] = useState("");
  const { data, loading, error, reload } = useAsyncResource(() => Promise.all([
    readQuotedRounds(before, row.before, api.turn),
    readQuotedRounds(latest, row.latest, api.turn),
  ]), [before, latest, row]);
  if (loading) return <p role="status">正在核对两次练习的原话…</p>;
  if (error || !data?.[0] || !data[1]) return (
    <ErrorAlert title="暂时无法核对本项原话" onRetry={reload}>
      引文或轮次记录未能完整匹配。可换一项，或打开两份报告分别核对。
    </ErrorAlert>
  );
  const [earlier, recent] = data;
  const turn = (recent.find(r => r.turn.turnId === chosen) ?? recent[0]).turn;
  const tip = PRACTICE_TIPS[row.code] ?? "补充一个具体做法，说明它解决了什么问题。";
  return (
    <>
      <p className="text-help text-ink-soft">
        {judgeSource(latest.report)} · {publicModelLabel(latest.report.generatedBy.judgeModelId)}。
        评语针对整场练习中的这一项。两次可能引用不同轮次，角色回应仅供回看。
      </p>
      <div className="grid min-w-0 gap-4 lg:grid-cols-2">
        <ReviewColumn label={reference === "first" ? "本组第一次" : "上一次"}
          record={before} item={row.before} rounds={earlier} />
        <ReviewColumn label="最近一次" record={latest} item={row.latest} rounds={recent} recent />
      </div>
      <div className="min-w-0 rounded-xl bg-sunken p-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div>
            <h4 className="font-semibold text-ink">试改最近一次的第 {turn.ordinal} 轮</h4>
            <p className="mt-1 text-body text-ink">{tip}</p>
          </div>
          {recent.length > 1 && <Select label="选择改写轮次" value={turn.turnId}
            options={recent.map(r => ({ value:r.turn.turnId, label:"第 " + r.turn.ordinal + " 轮" }))}
            onChange={event => setChosen(event.target.value)} />}
        </div>
        <p className="mt-2 text-help text-ink-soft">改写只供自己练习。切换轮次、指标或比较对象前，请先保存或复制新稿。</p>
        <RewritePractice key={JSON.stringify([latest.report.sessionId, turn.turnId, row.code])}
          source={latest.session.controlledMode === false && turn.studentAnswer?.utteranceId
            ? {sessionId: latest.report.sessionId, utteranceId: turn.studentAnswer.utteranceId} : undefined}
          original={turn.studentAnswer!.text} target={{code:row.code, action:tip}} />
      </div>
    </>
  );
}

function ReviewBody({ run, reference, focus }: Selection) {
  const [chosen, setChosen] = useState("");
  const { before, latest } = compareRuns(run, reference);
  const { data, loading, error, reload } = useAsyncResource(async () => {
    const [a, b] = await Promise.all([loadRecord(before.sessionId), loadRecord(latest.sessionId)]);
    const pair = pairReportRows(run, reference, a, b);
    return pair && { ...pair, before: a, latest: b };
  }, [run, reference, before.sessionId, latest.sessionId]);
  if (loading) return <p role="status">正在读取这两次的练习记录…</p>;
  if (error) return (
    <ErrorAlert title="两次练习记录未能完整加载" onRetry={reload}>
      请重试，或使用上方的链接分别查看报告。
    </ErrorAlert>
  );
  if (!data) return <p role="status">这两次记录暂时不能逐项对照。仅支持同组、来源和版本可核对的普通练习。</p>;
  const row = data.rows.find(item => item.code === chosen) ?? data.rows.find(item => item.dimension === focus) ?? data.rows[0];
  if (!row) return <p role="status">两次还没有都定级且有原话可核对的指标。未定级不计零分。</p>;
  return (
    <div className="min-w-0 space-y-4">
      <div className="grid min-w-0 gap-3 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] md:items-end">
        <Select label="对照指标" value={row.code} onChange={event => setChosen(event.target.value)}
          options={data.rows.map(r => ({ value:r.code, label:r.code + " · " + (DIMENSIONS[r.dimension] ?? r.dimension) }))} />
        <p className="text-help text-ink-soft">共 {data.rows.length} 项都有等级和引文。
          {data.unavailable.length > 0 && "另有 " + data.unavailable.length + " 项缺少一侧等级或引文，不计算变化。"}</p>
      </div>
      <ReviewEvidence key={row.code} before={data.before} latest={data.latest} row={row} reference={reference} />
    </div>
  );
}

/** 仅在本人展开后读取，切换时销毁原文与改写状态。 */
export function GrowthReview(props: Selection) {
  const id = useId();
  const [open, setOpen] = useState(false);
  return (
    <div className="mt-5 min-w-0 border-t border-line pt-4 print:hidden">
      <div className="flex flex-wrap items-center gap-3">
        <Button variant="secondary" size="sm" aria-expanded={open} aria-controls={id} onClick={() => setOpen(!open)}>
          {open ? "收起原话对照" : "对照原话和 AI 评语"}
        </Button>
        <span className="text-help text-ink-soft">只读取已有记录，不调用模型，不改变分数。</span>
      </div>
      <div id={id} className="mt-4 min-w-0 text-body text-ink-soft" hidden={!open}>
        {open && <ReviewBody {...props} />}
      </div>
    </div>
  );
}
