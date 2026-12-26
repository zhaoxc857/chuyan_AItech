"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/Button";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { LinkButton } from "@/components/ui/LinkButton";
import { readBehaviorComparison, type BehaviorEvidence } from "@/lib/behavior-comparison";
import type { PracticeNote } from "@/lib/practice-notes";
import { formatDateTime } from "@/utils/time";

function EvidenceColumn({ label, item }: { label: string; item: BehaviorEvidence }) {
  return (
    <section className="min-w-0 space-y-3 rounded-lg border border-line p-3 [overflow-wrap:anywhere]">
      <div>
        <h4 className="font-semibold">{label} · {item.scenario} {item.title}</h4>
        <p className="mt-1 text-help text-ink-soft">{formatDateTime(item.generatedAt)} · {item.source}</p>
      </div>
      {item.rounds.map(round => (
        <div key={round.href} className="space-y-2">
          <p className="text-help text-ink-soft">第 {round.ordinal} 轮提问</p>
          <p className="whitespace-pre-wrap">{round.question}</p>
          <p className="text-help text-ink-soft">报告引用的原话</p>
          {round.quotes.map(ref => (
            <blockquote key={ref.startCp + "-" + ref.endCp} className="evidence-quote whitespace-pre-wrap">
              “{ref.quote}”
            </blockquote>
          ))}
          {round.quotes[0].quote !== round.answer && (
            <details>
              <summary className="cursor-pointer text-help font-medium text-primary">查看完整作答</summary>
              <p className="mt-2 whitespace-pre-wrap">{round.answer}</p>
            </details>
          )}
          <LinkButton size="sm" variant="secondary" href={round.href}
            aria-label={"查看" + label + "报告 · " + item.scenario + " 第 " + round.ordinal + " 轮"}>查看{label}报告</LinkButton>
        </div>
      ))}
    </section>
  );
}

type State = "closed" | "loading" | "error" | { original: BehaviorEvidence; later: BehaviorEvidence };

export function BehaviorComparison({ note, owner }: { note: PracticeNote; owner: string }) {
  const id = useId();
  const [state, setState] = useState<State>("closed");
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  function close() {
    request.current?.abort();
    setState("closed");
  }

  async function open() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setState("loading");
    try {
      const result = await readBehaviorComparison(note, owner, controller.signal);
      if (!controller.signal.aborted) setState(result ?? "error");
    } catch {
      if (!controller.signal.aborted) setState("error");
    }
  }

  return (
    <div className="min-w-0 print:hidden">
      <Button size="sm" aria-controls={id} aria-expanded={state !== "closed"}
        onClick={state === "closed" ? open : close}>
        {state === "closed" ? "对照换题原话 · " + note.comparisonScenarioKey?.toUpperCase() : "收起换题对照"}
      </Button>
      <div id={id} hidden={state === "closed"} className="mt-3 space-y-3">
        {state === "loading" && <p role="status">正在核对两份报告引用的原话…</p>}
        {state === "error" && <ErrorAlert title="暂时无法核对两次作答" onRetry={open}>
          报告、轮次或引文未能完整匹配。请重试或刷新复练记录。
        </ErrorAlert>}
        {typeof state === "object" && <>
          <p className="text-help text-ink-soft">对照 {note.criterionCode} 的练习目标，看看换题后你具体说出了哪些做法。
            两题情境不同，仅凭措辞变化无法判断进步。</p>
          <div className="grid min-w-0 gap-3 lg:grid-cols-2">
            <EvidenceColumn label="原题" item={state.original} />
            <EvidenceColumn label="换题" item={state.later} />
          </div>
        </>}
      </div>
    </div>
  );
}
