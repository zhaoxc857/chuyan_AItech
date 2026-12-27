"use client";

import { CRITERION_NAMES, PRACTICE_TIPS } from "@/lib/practice-tips";
import { useEffect, useRef, useState } from "react";
import { RewritePractice } from "@/components/domain/RewritePractice";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { actorIssueMessage, judgeSource, replySource } from "@/lib/actor-source";
import { useAuth } from "@/stores/auth";
import type { CriterionReceipt, EvidenceRef, Report, TurnDetail, TurnSummary } from "@/types/models";
import { resolveSource } from "@/lib/answer-evidence";
import { responseNotes, type ResponseNote } from "@/lib/response-notes";
import type { RetryTarget } from "@/lib/retry-target";
import { plainFeedback, ReportFinding } from "./ReportFinding";

interface RoundReviewProps {
  report: Report;
  turns: TurnSummary[];
  details: TurnDetail[];
  loading: boolean;
  allowRewrite: boolean;
  resumeUtterance?: string | null;
  resumeCriterion?: string | null;
  focusRewrite?: boolean;
  onDraftEditor?: (editor: { focus: () => void } | null) => void;
  simulated: boolean;
  retryTargets?: readonly RetryTarget[];
  consolidationTarget?: RetryTarget;
  onRetry?: (target: RetryTarget) => void;
}

/** 指标评语属于整次评审。只有引用命中本轮已确认原文时，才把该指标关联到本轮。 */
function feedbackFor(turn: TurnSummary, detail: TurnDetail | undefined, report: Report) {
  const answer = turn.studentAnswer;
  const matches = detail?.utterances.filter((item) => item.utteranceId === answer?.utteranceId) ?? [];
  const source = matches.length === 1 && matches[0].confirmed !== false && matches[0].text === answer?.text
    ? matches[0] : null;
  const items: Array<{ criterion: CriterionReceipt; quotes: EvidenceRef[]; multiTurn: boolean }> = [];
  let unverified = false;
  for (const criterion of report.criteria) {
    if (criterion.status !== "observed") continue;
    const refs = (criterion.evidence ?? []).filter((ref) => ref.utteranceId === answer?.utteranceId);
    const quotes = refs.flatMap((ref) => {
      if (!source) return [];
      const verified = resolveSource(ref, [source]);
      // 保留完整作答中的码点位置。相同短引可能出现在两处，不能再按文字搜索原答。
      return "highlight" in verified ? [verified.highlight] : [];
    });
    if (quotes.length < refs.length) unverified = true;
    if (quotes.length) {
      const unique = new Map(quotes.map(ref => [`${ref.startCp}:${ref.endCp}`, ref]));
      items.push({ criterion, quotes: [...unique.values()], multiTurn: refs.length !== criterion.evidence?.length });
    }
  }
  items.sort((a, b) => (a.criterion.level ?? Infinity) - (b.criterion.level ?? Infinity));
  return { items, unverified };
}

function RoundContent({ report, turns, turn, detail, note, allowRewrite, simulated, resumeCriterion, retryTargets, consolidationTarget, onRetry, onDraftEditor }: Pick<RoundReviewProps,
  "report" | "turns" | "allowRewrite" | "simulated" | "resumeCriterion" | "retryTargets" | "consolidationTarget" | "onRetry" | "onDraftEditor"> & { turn: TurnSummary; detail?: TurnDetail; note?: ResponseNote }) {
  const { principal } = useAuth();
  const answer = turn.studentAnswer?.confirmedAt && turn.studentAnswer.text.trim() ? turn.studentAnswer : null;
  const closing = allowRewrite && report.conversationEnd?.turn === turn.ordinal ? report.conversationEnd : undefined;
  const issue = actorIssueMessage(turn);
  const judgeLabel = simulated ? "本地模拟评审" : judgeSource(report);
  const { items, unverified } = feedbackFor(turn, detail, report);
  // 跨轮指标仍可单轮复评，但只传入本轮核验过的短引，也不套用整场建议。
  const [chosen, setChosen] = useState(resumeCriterion);
  const available = items.filter(({ criterion }) => [1, 2, 3, 4, 5].includes(criterion.level ?? 0));
  // 单项复评由服务端核对最低等级且有建议的弱项。其他指标仅本地自练。
  const weak = available.find(({ criterion }) =>
    [1, 2, 3].includes(criterion.level ?? 0) && criterion.action?.trim());
  const roundTargets = answer && retryTargets?.length
    ? retryTargets.filter(
      (target) =>
        target.sessionId === report.sessionId &&
        target.utteranceId === answer.utteranceId &&
        target.ordinal === turn.ordinal,
    )
    : [];
  // 首次进入时与本轮重答对齐；手动选择通用自检（空字符串）后保留选择。
  const initialTarget = consolidationTarget && chosen == null
    ? roundTargets.find(target => target.criterionCode === consolidationTarget.criterionCode) ?? roundTargets[0]
    : undefined;
  const focus = available.find(({ criterion }) => criterion.code === chosen) ?? weak ??
    available.find(({ criterion }) => criterion.code === initialTarget?.criterionCode);
  // 当前改写指标的证据不完整时，不能偷偷换到另一项。
  const roundRetryTarget = focus
    ? roundTargets.find((target) => target.criterionCode === focus.criterion.code)
    : roundTargets[0];
  // 模型已有可核验等级时，本机只补充练习建议，避免同轮出现两套分数。
  const modelGraded = !simulated && available.length > 0;
  const guidance = note && (
    <>
      <p className="mt-3 text-body font-semibold text-ink">{note.title}</p>
      <p className="mt-1 text-body text-ink-soft">{note.reason}</p>
      {note.example && <div className="mt-3 border-l-2 border-primary pl-3">
        <p className="text-help font-semibold text-primary">{closing ? "回到这轮，可以这样挽回" : "可以这样接"}</p>
        <p className="mt-1 text-body text-ink">{note.example}</p>
      </div>}
    </>
  );
  return (
    <div className="mt-5 grid min-w-0 gap-5 break-words lg:grid-cols-2">
      <div className="min-w-0 space-y-3">
        <div>
          <h3 className="text-help font-semibold text-ink-soft">本轮提问</h3>
          <p className="mt-1 whitespace-pre-wrap text-body text-ink">{turn.question?.text?.trim() ? turn.question.text : "未记录本轮题目。"}</p>
        </div>
        <div className="rounded-lg bg-primary-tint p-4 text-primary-on-tint">
          <h3 className="text-help font-semibold">你的作答</h3>
          <p className="mt-1 whitespace-pre-wrap text-body">{answer?.text ?? "缺少已确认的作答，无法还原本轮原文。"}</p>
        </div>
        <div>
          <h3 className="text-help font-semibold text-ink-soft">角色回应 · {replySource(turn, detail)}</h3>
          <p className="mt-1 whitespace-pre-wrap text-body text-ink">
            {turn.roleReply?.text?.trim() ? turn.roleReply.text : closing?.message ?? "未记录本轮回应。"}
          </p>
          {issue && <p className="mt-1 text-help text-ink-soft">{issue}</p>}
        </div>
      </div>
      <div className="min-w-0 rounded-lg bg-sunken p-4">
        {answer && note && !modelGraded && (
          <div className={items.length || unverified ? "mb-4 border-b border-line pb-4" : ""}>
            <h3 className="flex flex-wrap items-baseline gap-x-3 font-semibold text-ink">
              <span className="text-body">本轮回应</span>
              {note.score && <span className="text-h3 tabular-nums text-primary">{note.score} / 5</span>}
              <span className="text-help font-normal text-ink-soft">{note.score ? "本机自检分不计入整场分数" : "本机自检"}</span>
            </h3>
            {guidance}
          </div>
        )}
        {(!note || unverified || items.length > 0) && <h3 className="text-body font-semibold text-ink">关联点评 <span className="ml-2 text-help font-normal text-ink-soft">{judgeLabel}</span></h3>}
        {answer && items.length > 0 && (
          <p className="mt-1 text-help text-ink-soft">整场评审在以下指标中引用了这轮原话。</p>
        )}
        {!answer ? (
          <p className="mt-3 text-body text-ink-soft">没有可核验的作答，无法关联点评。</p>
        ) : (
          <>
            {unverified && <p className="mt-3 text-help text-ink-soft">部分评分引用未能核验，已隐藏相应引用。可在下方评分依据中查看原因。</p>}
            {!note && !unverified && !items.length && <p className="mt-3 text-body text-ink-soft">这轮没有对应的评分引用。可以回看作答，未被引用不代表答错。</p>}
            {items.map(({ criterion, quotes, multiTurn }, index) => {
              const dimension = report.dimensions.find((d) => d.code === criterion.code.split(".")[0]);
              const level = criterion.level != null ? `${criterion.level} 级` : null;
              const name = Object.hasOwn(CRITERION_NAMES, criterion.code) ? CRITERION_NAMES[criterion.code] : dimension?.name;
              const label = [criterion.code, name, level].filter(Boolean).join(" · ");
              const body = (
                <div className="mt-2 space-y-2 text-body text-ink">
                  {quotes.map((ref, i) => (
                    <blockquote key={i} className="whitespace-pre-wrap border-l-2 border-primary pl-3 text-ink-soft">
                      “{ref.quote}”
                    </blockquote>
                  ))}
                  {multiTurn ? (
                    <p className="text-help text-ink-soft">这项指标引用了多轮作答，此处只列本轮原话。
                      <a className="font-medium text-primary underline" href="#report-evidence">查看整场点评</a>
                    </p>
                  ) : (
                    <>
                      <p>
                        <ReportFinding finding={criterion.finding || criterion.note || "报告未提供文字点评。"}
                          turns={turns} evidence={quotes} action={criterion.action} label="点评" />
                      </p>
                      <p><strong className="mr-2">怎么改</strong>{criterion.action ? plainFeedback(criterion.action) : "报告未提供具体改法。"}</p>
                      {criterion.example && <p><strong className="mr-2">示例</strong>{plainFeedback(criterion.example)}</p>}
                    </>
                  )}
                </div>
              );
              return index === 0 ? (
                <div key={criterion.code} className="mt-4">
                  <h4 className="text-help font-semibold text-primary">{label}</h4>
                  {body}
                </div>
              ) : (
                <details key={criterion.code} className="mt-3 border-t border-line pt-3">
                  <summary className="cursor-pointer text-help font-semibold text-primary">{label}</summary>
                  {body}
                </details>
              );
            })}
            {modelGraded && guidance && (
              <details className="mt-3 border-t border-line pt-3">
                <summary className="cursor-pointer text-help font-semibold text-ink-soft">本机补充建议</summary>
                {guidance}
              </details>
            )}
          </>
        )}
      </div>
      {allowRewrite && answer && (
        <div className="min-w-0 lg:col-span-2 print:hidden">
          {(available.length > 1 || (!weak && available.length > 0)) && <label className="mt-2 flex flex-wrap items-center gap-2 text-help text-ink">
            改写指标
            <select className="min-w-0 max-w-full rounded-md border border-line bg-surface p-2" value={focus?.criterion.code ?? ""}
              onChange={event => setChosen(event.target.value)}>
              {!weak && <option value="">通用自检</option>}
              {available.map(({ criterion }) => <option key={criterion.code} value={criterion.code}>
                {criterion.code} · {CRITERION_NAMES[criterion.code]}
              </option>)}
            </select>
          </label>}
          {onRetry && roundRetryTarget && (
            <div className="mt-3 flex flex-wrap items-center gap-2">
              <Button size="sm" variant="secondary" onClick={() => onRetry(roundRetryTarget)}>
                脱稿重答
              </Button>
              <span className="text-help text-ink-soft">
                不看原答，针对 {roundRetryTarget.criterionCode} 重新回答第 {turn.ordinal} 轮
              </span>
            </div>
          )}
          <RewritePractice key={[report.sessionId, answer.utteranceId, principal?.id].join(":")} original={answer.text}
            onDraftEditor={onDraftEditor}
            resume={!!resumeCriterion && focus?.criterion.code === resumeCriterion}
            source={{sessionId: report.sessionId, utteranceId: answer.utteranceId}}
            review={focus && focus === weak && principal?.kind === "account" && report.sessionId && turn.question?.text?.trim()
              ? { accountId: principal.id, sessionId: report.sessionId, utteranceId: answer.utteranceId, question: turn.question.text,
                originalQuotes: focus.quotes.map(({ quote, startCp, endCp }) => ({ quote, startCp, endCp })) }
              : undefined}
            target={focus ? { code: focus.criterion.code, action: focus.multiTurn
              ? "这项指标涉及多轮。只改写上方本轮原话。" + (PRACTICE_TIPS[focus.criterion.code] || "补充具体做法和理由。")
              : plainFeedback(focus.criterion.action?.trim() || PRACTICE_TIPS[focus.criterion.code] || "写出下一步行动。") } : undefined} />
          <p className="mt-2 text-help text-ink-soft">未保存的改写草稿只在当前轮临时保留，切换轮次或离开即清空。</p>
        </div>
      )}
    </div>
  );
}

export function RoundReview({ report, turns, details, loading, allowRewrite, simulated, resumeUtterance, resumeCriterion, retryTargets, consolidationTarget, onRetry, focusRewrite, onDraftEditor }: RoundReviewProps) {
  const [selected, setSelected] = useState<string | null>(null);
  const rounds = useRef<HTMLElement>(null);
  const located = useRef(false);
  const notes = allowRewrite ? responseNotes(turns, details, report) : undefined;
  const active = turns.find((turn) => turn.turnId === selected)
    ?? (resumeUtterance ? turns.find(turn => turn.studentAnswer?.utteranceId === resumeUtterance) : undefined)
    ?? (allowRewrite && report.conversationEnd ? turns.find(turn => turn.ordinal === report.conversationEnd?.turn) : undefined)
    ?? (consolidationTarget ? turns.find(turn => turn.studentAnswer?.utteranceId === consolidationTarget.utteranceId) : undefined)
    ?? turns[0];
  // 异步加载后浏览器不会重试片段定位。只在首次就绪时定位，保留用户已移走的焦点。
  useEffect(() => {
    if (located.current || selected || !resumeCriterion || !resumeUtterance ||
      active?.studentAnswer?.utteranceId !== resumeUtterance) return;
    const editor = rounds.current?.querySelector<HTMLTextAreaElement>("textarea");
    if (!editor) return;
    located.current = true;
    if (!focusRewrite && document.activeElement !== document.body && document.activeElement !== rounds.current) return;
    editor.focus({ preventScroll: true });
    editor.scrollIntoView({ block: "center", behavior: "instant" });
  }, [active, resumeCriterion, resumeUtterance, selected, focusRewrite]);
  const disputed = report.criteria.some(c => c.status === "not_observed" && c.notObservedReason === "rater_disagreement");
  return (
    <section ref={rounds} id="report-rounds" aria-labelledby="rounds-title">
      <h2 id="rounds-title" className="text-h2 font-semibold text-ink">逐轮复盘</h2>
      {disputed && (
        <p className="mt-2 text-help text-ink-soft">
          整场评审有评分分歧。相关指标暂不定级，无法归到某一轮。
          <a className="font-medium text-primary underline" href="#report-evidence">查看逐项说明</a>
        </p>
      )}
      <Card className="mt-4">
        {active ? (
          <>
            <div className="flex flex-wrap gap-2" role="group" aria-label="选择复盘轮次">
              {turns.map((turn) => (
                <Button key={turn.turnId} size="sm" variant={active === turn ? "primary" : "secondary"}
                  aria-pressed={active === turn} onClick={() => setSelected(turn.turnId)}>
                  第 {turn.ordinal} 轮
                </Button>
              ))}
            </div>
            <RoundContent key={active.turnId} turns={turns} turn={active} report={report} simulated={simulated}
              note={notes?.get(active.turnId)}
              onDraftEditor={onDraftEditor}
              resumeCriterion={active.studentAnswer?.utteranceId === resumeUtterance ? resumeCriterion : null}
              detail={details.find((turn) => turn.turnId === active.turnId)} allowRewrite={allowRewrite}
              retryTargets={retryTargets} consolidationTarget={consolidationTarget} onRetry={onRetry} />
          </>
        ) : (
          <p className="text-body text-ink-soft" aria-busy={loading}>{loading ? "正在读取本次问答…" : "暂时没有可复盘的已完成轮次。"}</p>
        )}
      </Card>
    </section>
  );
}
