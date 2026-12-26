import { resolveSource } from "@/lib/answer-evidence";
import { compareRuns, type ComparableRun } from "@/lib/growth-insights";
import type { CriterionReceipt, EvidenceRef, ProgressPoint, Report, SessionDetail, TurnDetail, TurnSummary } from "@/types/models";

export interface ReviewRecord {
  session: SessionDetail;
  report: Report;
}

export interface PairedCriterion {
  code: string;
  dimension: string;
  before: CriterionReceipt;
  latest: CriterionReceipt;
}

export interface QuotedRound {
  turn: TurnSummary;
  quotes: EvidenceRef[];
}

// 同一题可有同名比较组。只接受所选两个时间点各自的报告和普通练习，不从账号现有配置推断评审来源。
function matchesPoint(run: ComparableRun, point: ProgressPoint, { report, session }: ReviewRecord) {
  const key = report.comparisonKey;
  const origin = report.generatedBy;
  const turns = session.recentTurns;
  return point.sessionId === session.sessionId && point.sessionId === report.sessionId &&
    session.controlledMode === false && session.state === "REPORT_READY" && report.state === "REPORT_READY" &&
    session.report?.available && !!report.reportId && session.report.reportId === report.reportId &&
    session.report.quality === "complete" && report.quality === "complete" && point.quality === "complete" &&
    session.scenarioStableKey === run.scenarioStableKey && report.scenarioStableKey === run.scenarioStableKey &&
    !!point.releaseId && point.releaseId === report.releaseId && point.releaseId === session.releaseId &&
    Date.parse(point.measuredAt) === Date.parse(report.generatedAt) && point.overallScore === report.overallScore &&
    key?.comparable && !key.incomparableReason && key.scriptFallbackUsed === false &&
    key.modality === session.modality && key.comparisonGroup === run.comparisonGroup &&
    (origin?.judgeProvider === "chatgpt-plan" || origin?.judgeProvider === "openai-compatible") &&
    !!key.providerProfileId && key.providerProfileId === origin.providerProfileId &&
    !!key.judgeModelId && key.judgeModelId === origin.judgeModelId &&
    key.scorerPolicyVersion === origin.scorerPolicyVersion && key.promptVersion === origin.promptVersion &&
    turns.length === report.coverage.completedTurns && turns.length > 0 &&
    new Set(turns.map(t => t.turnId)).size === turns.length && new Set(turns.map(t => t.ordinal)).size === turns.length &&
    turns.every(t => t.state === "COMPLETE" && t.roleMode === "model" && t.actorSource !== "script_fallback" &&
      t.roleReply?.source !== "role_script_fallback");
}

function graded(report: Report, code: string) {
  const rows = report.criteria.filter(c => c.code === code);
  const row = rows[0];
  if (rows.length !== 1 || row.status !== "observed" || !row.evidence?.length ||
      ![1, 2, 3, 4, 5].includes(row.level ?? 0) || row.notObservedReason) return null;
  return row;
}

/** 只配对同一已评分维度下两次都绑定且定级的指标。未定级不参与排序，也不替换成零。 */
export function pairReportRows(
  run: ComparableRun, reference: "previous" | "first", before: ReviewRecord, latest: ReviewRecord,
) {
  if (run.assessmentMode !== "external" || run.points.length < 2) return null;
  const comparison = compareRuns(run, reference);
  if (!matchesPoint(run, comparison.before, before) || !matchesPoint(run, comparison.latest, latest) ||
      before.report.releaseId !== latest.report.releaseId || before.report.reportId === latest.report.reportId ||
      before.report.sessionId === latest.report.sessionId ||
      before.report.generatedBy.judgeProvider !== latest.report.generatedBy.judgeProvider) return null;
  const a = before.report.comparisonKey;
  const b = latest.report.comparisonKey;
  const fields = Object.keys(a) as Array<keyof typeof a>;
  if (fields.length !== Object.keys(b).length || fields.some(k => a[k] !== b[k])) return null;

  const rows: PairedCriterion[] = [];
  const unavailable: string[] = [];
  for (const { code: dimension, from, to } of comparison.dimensions) {
    const left = before.report.dimensions.filter(d => d.code === dimension);
    const right = latest.report.dimensions.filter(d => d.code === dimension);
    if (!left.length && !right.length) continue;
    if (left.length !== 1 || right.length !== 1 || left[0].status !== "observed" || right[0].status !== "observed" ||
        left[0].score !== from || right[0].score !== to) return null;
    for (const code of new Set(left[0].criteria)) {
      if (!code.startsWith(dimension + ".") || !right[0].criteria.includes(code)) continue;
      const first = graded(before.report, code);
      const last = graded(latest.report, code);
      if (first && last) rows.push({ code, dimension, before: first, latest: last });
      else unavailable.push(code);
    }
  }
  rows.sort((x, y) => (x.latest.level! - y.latest.level!) || (y.before.level! - x.before.level!) ||
    x.code.localeCompare(y.code));
  return { rows, unavailable };
}

/** 回执中的 answer-01 仅在一场练习内有意义。按该场次的轮次详情核对所有短引后再显示。 */
export async function readQuotedRounds(
  { session }: ReviewRecord, criterion: CriterionReceipt,
  read: (sessionId: string, turnId: string) => Promise<TurnDetail>,
): Promise<QuotedRound[] | null> {
  if (!criterion.evidence?.length) return null;
  const grouped = new Map<TurnSummary, EvidenceRef[]>();
  for (const ref of criterion.evidence) {
    const matches = session.recentTurns.filter(t => t.studentAnswer?.utteranceId === ref.utteranceId);
    if (matches.length !== 1 || !matches[0].studentAnswer?.confirmedAt) return null;
    const turn = matches[0];
    const refs = grouped.get(turn) ?? [];
    refs.push(ref);
    grouped.set(turn, refs);
  }
  const details = await Promise.all([...grouped.keys()].map(turn => read(session.sessionId, turn.turnId)));
  const rounds: QuotedRound[] = [];
  for (const [turn, refs] of grouped) {
    const detail = details.find(d => d.turnId === turn.turnId);
    const answer = turn.studentAnswer!;
    const reply = turn.roleReply;
    if (!detail || detail.sessionId !== session.sessionId || detail.ordinal !== turn.ordinal ||
        detail.state !== "COMPLETE" || detail.roleMode !== "model" || detail.modality !== turn.modality ||
        detail.question.text !== turn.question?.text) return null;
    const student = detail.utterances.filter(u => u.utteranceId === answer.utteranceId);
    if (student.length !== 1 || student[0].text !== answer.text || student[0].confirmed !== true) return null;
    if (reply) {
      const role = detail.utterances.filter(u => u.utteranceId === reply.utteranceId);
      if (role.length !== 1 || role[0].role !== "role" || role[0].source !== "role_model" ||
          role[0].text !== reply.text || reply.source !== "role_model") return null;
    }
    const quotes = new Map<string, EvidenceRef>();
    for (const ref of refs) {
      const checked = resolveSource(ref, student);
      if (!("highlight" in checked)) return null;
      const span = checked.highlight;
      quotes.set(span.startCp + ":" + span.endCp, span);
    }
    rounds.push({ turn, quotes: [...quotes.values()].sort((x,y) => x.startCp! - y.startCp!) });
  }
  return rounds.sort((x,y) => x.turn.ordinal - y.turn.ordinal);
}
