"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent } from "react";
import { api, canManageModelConnection } from "@/api/client";
import { useLocalOwner } from "@/components/domain/PracticeNotes";
import { BehaviorComparison } from "@/components/domain/BehaviorComparison";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { LinkButton } from "@/components/ui/LinkButton";
import { hasBehaviorMatch } from "@/lib/behavior-comparison";
import { practiceDay } from "@/lib/practice-notes";
import { CRITERION_NAMES, DIMENSIONS, PRACTICE_TIPS } from "@/lib/practice-tips";
import { matchReportPracticeGoals, nextMidnight, watchPracticeDeadline, type MatchedPracticeGoal } from "@/lib/training-home";
import { auth } from "@/stores/auth";

export interface ReportPracticeGoalProps {
  sessionId: string;
  scenarioStableKey: string;
}

type GoalState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "error" }
  | { status: "ready"; goals: MatchedPracticeGoal[]; checkedAt: Date };

function ReportPracticeGoalPanel({
  owner,
  sessionId,
  scenarioStableKey,
}: {
  owner: string;
  sessionId: string;
  scenarioStableKey: string;
}): React.JSX.Element {
  const panelId = useId();
  const [state, setState] = useState<GoalState>({ status: "idle" });
  const request = useRef<AbortController | null>(null);
  const triggerRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    return () => {
      request.current?.abort();
      request.current = null;
    };
  }, []);

  // 已展开的目标到期后自动移出显示，不在界面保留过期计划。
  useEffect(() => {
    if (state.status !== "ready" || !state.goals.length) return;
    const midnight = state.goals.some(goal => goal.dayLabel === "明日复练")
      ? nextMidnight(state.checkedAt) : Infinity;
    const stop = Math.min(midnight, ...state.goals.map(goal => Date.parse(goal.expiresAt)));
    return watchPracticeDeadline(stop, () => {
      const checkedAt = new Date();
      setState(previous => {
        if (previous !== state) return previous;
        const goals = state.goals.filter(goal => Date.parse(goal.expiresAt) > checkedAt.getTime())
          .map(goal => ({ ...goal, dayLabel: practiceDay(goal, checkedAt) }));
        return { status: "ready", goals, checkedAt };
      });
    });
  }, [state]);

  function close(restoreFocus = false) {
    request.current?.abort();
    request.current = null;
    setState({ status: "idle" });
    if (restoreFocus) triggerRef.current?.focus();
  }

  async function checkGoals() {
    request.current?.abort();
    if (auth.getPrincipal()?.id !== owner || !canManageModelConnection()) {
      request.current = null;
      setState({ status: "error" });
      return;
    }
    const controller = new AbortController();
    request.current = controller;
    setState({ status: "loading" });
    try {
      const { items } = await api.listPracticeNotes(owner, controller.signal);
      if (
        controller.signal.aborted ||
        request.current !== controller ||
        auth.getPrincipal()?.id !== owner ||
        !canManageModelConnection()
      ) {
        return;
      }
      // 立即筛出当前场次与题目的精确配对，并丢弃所有草稿正文。
      const checkedAt = new Date();
      const goals = matchReportPracticeGoals(items, sessionId, scenarioStableKey, checkedAt, hasBehaviorMatch);
      setState({ status: "ready", goals, checkedAt });
    } catch {
      if (!controller.signal.aborted && request.current === controller) {
        setState({ status: "error" });
      }
    }
  }

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (!event.defaultPrevented && event.key === "Escape" && state.status !== "idle" && !event.nativeEvent?.isComposing) {
      event.preventDefault();
      close(true);
    }
  }

  const open = state.status !== "idle";

  return (
    <div
      className="min-w-0 space-y-3 rounded-lg border border-line bg-surface p-4 [overflow-wrap:anywhere] print:hidden"
      onKeyDown={onKeyDown}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-body font-semibold text-ink">换题复练目标核对</h3>
          <p className="text-help text-ink-soft">
            仅在点击后读取本机复练计划，不自动拉取另一场全文，也不自动完成计划。
          </p>
        </div>
        <Button
          ref={triggerRef}
          size="sm"
          variant="secondary"
          aria-controls={panelId}
          aria-expanded={open}
          onClick={() => { if (open) close(true); else void checkGoals(); }}
        >
          {open ? "收起复练目标" : "核对本次复练目标"}
        </Button>
      </div>
      <div id={panelId} hidden={!open} className="space-y-3">
        {state.status === "loading" && (
          <p role="status" className="text-help text-ink-soft">正在读取本机复练计划…</p>
        )}
        {state.status === "error" && (
          <ErrorAlert title="暂时无法读取本机复练目标" onRetry={() => void checkGoals()}>
            读取失败仅影响本区核对，不影响当前报告内容。请稍后重试。
          </ErrorAlert>
        )}
        {state.status === "ready" && (
          state.goals.length > 0 ? (
            <div className="space-y-3">
              <p role="status" className="text-help text-ink-soft">
                找到了对应的复练目标。展开对照后才会读取两场的相关问答，核对不会自动将计划标为已完成。
              </p>
              <ul className="space-y-2">
                {state.goals.map(goal => {
                  const dimension = DIMENSIONS[goal.criterionCode.slice(0, 2)];
                  const name = CRITERION_NAMES[goal.criterionCode];
                  const tip = PRACTICE_TIPS[goal.criterionCode];
                  const roundNo = Number(goal.utteranceId.slice(-2));
                  const key = `${goal.sessionId}:${goal.utteranceId}:${goal.criterionCode}`;
                  return (
                    <li key={key} aria-label={`原题 ${goal.scenarioStableKey.toUpperCase()} · ${goal.criterionCode} ${name ?? ""}`}
                      className="space-y-1.5 rounded-md border border-line bg-sunken p-3">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant={goal.dayLabel === "今天复练" ? "primary" : "info"}>{goal.dayLabel}</Badge>
                        <span className="text-body font-semibold text-ink">
                          {goal.criterionCode} {dimension}{name ? " · " + name : ""}
                        </span>
                      </div>
                      {tip && <p className="text-body text-ink">{tip}</p>}
                      <p className="text-help text-ink-soft">
                        原题 {goal.scenarioStableKey.toUpperCase()}
                        {Number.isFinite(roundNo) && roundNo > 0 ? ` 第 ${roundNo} 轮` : ""} · 本次换题 {goal.comparisonScenarioKey.toUpperCase()}
                      </p>
                      <BehaviorComparison owner={owner} note={{ ...goal, planned: true, draft: null }} />
                    </li>
                  );
                })}
              </ul>
              <div className="flex flex-wrap items-center gap-2">
                <LinkButton href="/home" size="sm" variant="secondary">去训练中心对照换题原话</LinkButton>
              </div>
            </div>
          ) : (
            <div className="space-y-2">
              <p role="status" className="text-help text-ink-soft">
                本次练习暂无对应的有效复练目标。你可以在训练中心查看现有计划或安排新的换题复练。
              </p>
              <LinkButton href="/home" size="sm" variant="ghost">前往训练中心</LinkButton>
            </div>
          )
        )}
      </div>
    </div>
  );
}

export function ReportPracticeGoal({ sessionId, scenarioStableKey }: ReportPracticeGoalProps): React.JSX.Element | null {
  const owner = useLocalOwner();
  const cleanSessionId = sessionId.trim();
  const cleanScenarioKey = scenarioStableKey.trim();
  if (!owner || !cleanSessionId || !cleanScenarioKey) return null;
  return (
    <ReportPracticeGoalPanel
      key={JSON.stringify([owner, cleanSessionId, cleanScenarioKey])}
      owner={owner}
      sessionId={cleanSessionId}
      scenarioStableKey={cleanScenarioKey}
    />
  );
}
