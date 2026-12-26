"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { canManageModelConnection } from "@/api/client";
import { Button, type ButtonSize, type ButtonVariant } from "@/components/ui/Button";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { LinkButton } from "@/components/ui/LinkButton";
import { hasBehaviorMatch, readBehaviorComparison, type BehaviorEvidence } from "@/lib/behavior-comparison";
import { hasValidBehaviorMatch, watchPracticeDeadline } from "@/lib/training-home";
import type { PracticeNote } from "@/lib/practice-notes";
import { CRITERION_NAMES, PRACTICE_TIPS } from "@/lib/practice-tips";
import { useSettings } from "@/lib/settings";
import { useAuth } from "@/stores/auth";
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

export interface BehaviorComparisonProps {
  note: PracticeNote;
  owner: string;
  variant?: ButtonVariant;
  size?: ButtonSize;
}

type MatchedNote = PracticeNote & { comparisonSessionId: string; comparisonScenarioKey: string };

function BehaviorComparisonPanel({
  note,
  owner,
  variant = "secondary",
  size = "sm",
}: Omit<BehaviorComparisonProps, "note"> & { note: MatchedNote }) {
  const id = useId();
  const [state, setState] = useState<State>("closed");
  const request = useRef<AbortController | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const comparisonRef = useRef<HTMLDivElement | null>(null);

  // 在视口下沿展开时，保留收起入口并露出对照开头。等待期间移焦或滚离后不再定位。
  useEffect(() => {
    const trigger = triggerRef.current;
    const comparison = comparisonRef.current;
    if (!request.current || state === "closed" || !trigger || !comparison || document.activeElement !== trigger) return;
    const { top, bottom } = comparison.getBoundingClientRect();
    if (top > 0 && top < window.innerHeight && bottom > window.innerHeight) {
      comparison.scrollIntoView({ block: "start", inline: "nearest" });
    }
  }, [state]);

  // 卸载时中止在途请求并丢弃迟到回执。
  useEffect(() => {
    return () => {
      request.current?.abort();
      request.current = null;
    };
  }, []);

  // 已展开或加载中时，如果记录到期，立即隐藏双侧内容并允许重试/刷新。
  useEffect(() => {
    if (state === "closed" || state === "error") return;
    return watchPracticeDeadline(Date.parse(note.expiresAt), () => {
      request.current?.abort();
      request.current = null;
      setState("error");
    });
  }, [note.expiresAt, state]);

  function close(restoreFocus = false) {
    request.current?.abort();
    request.current = null;
    setState("closed");
    if (restoreFocus) triggerRef.current?.focus();
  }

  async function open() {
    // 重试按钮随后会卸载，先把焦点留在可操作的收起按钮。
    triggerRef.current?.focus({ preventScroll: true });
    request.current?.abort();
    const expiry = Date.parse(note.expiresAt);
    if (!Number.isFinite(expiry) || Date.now() >= expiry) {
      request.current = null;
      setState("error");
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setState("loading");
    try {
      const result = await readBehaviorComparison(note, owner, controller.signal);
      if (!controller.signal.aborted && request.current === controller) {
        setState(result ?? "error");
      }
    } catch {
      if (!controller.signal.aborted && request.current === controller) {
        setState("error");
      }
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === "Escape" && state !== "closed" && !event.nativeEvent?.isComposing) {
      event.preventDefault();
      close(true);
    }
  }

  const criterionName = CRITERION_NAMES[note.criterionCode];
  const tip = PRACTICE_TIPS[note.criterionCode];
  const openLabel = "对照换题原话 · " + note.comparisonScenarioKey.trim().toUpperCase();

  return (
    <div ref={comparisonRef} className="min-w-0 scroll-mt-4 print:hidden" onKeyDown={onKeyDown}>
      <Button
        ref={triggerRef}
        size={size}
        variant={state === "closed" ? variant : "secondary"}
        aria-controls={id}
        aria-expanded={state !== "closed"}
        onClick={() => { if (state === "closed") void open(); else close(true); }}
      >
        {state === "closed" ? openLabel : "收起换题对照"}
      </Button>
      <div id={id} hidden={state === "closed"} className="mt-3 space-y-3">
        {state === "loading" && <p role="status" className="text-help text-ink-soft">正在核对两份报告引用的原话…</p>}
        {state === "error" && (
          <ErrorAlert title="暂时无法核对两次作答" onRetry={() => void open()}>
            报告、轮次或引文未能完整匹配，或记录已过期。请重试或刷新复练记录。
          </ErrorAlert>
        )}
        {typeof state === "object" && (
          <>
            <div className="rounded-md bg-primary-tint px-3 py-2 text-help text-primary-on-tint [overflow-wrap:anywhere]">
              <p className="font-semibold">
                同一项自检 · {note.criterionCode}{criterionName ? " " + criterionName : ""}
              </p>
              <p className="mt-1">
                对照两段原话：在两次作答里，你是否具体做到了「{tip}」？
              </p>
            </div>
            <p className="text-help text-ink-soft">
              对照 {note.criterionCode} 的练习目标，看看换题后你具体说出了哪些做法。两题情境不同，仅凭措辞变化无法判断进步。
            </p>
            <div className="grid min-w-0 gap-3 lg:grid-cols-2">
              <EvidenceColumn label="原题" item={state.original} />
              <EvidenceColumn label="换题" item={state.later} />
            </div>
          </>
        )}
      </div>
    </div>
  );
}

export function BehaviorComparison({ note, owner, variant = "secondary", size = "sm" }: BehaviorComparisonProps) {
  const { principal } = useAuth();
  const { mode } = useSettings();
  if (
    principal?.kind !== "account" ||
    principal.id !== owner ||
    mode !== "live" ||
    !canManageModelConnection() ||
    !hasValidBehaviorMatch(note, hasBehaviorMatch)
  ) {
    return null;
  }
  const identity = JSON.stringify([
    owner,
    note.sessionId,
    note.scenarioStableKey,
    note.createdAt,
    note.utteranceId,
    note.criterionCode,
    note.comparisonSessionId,
    note.comparisonScenarioKey,
    note.updatedAt,
    note.expiresAt,
  ]);
  return <BehaviorComparisonPanel key={identity} note={note} owner={owner} variant={variant} size={size} />;
}
