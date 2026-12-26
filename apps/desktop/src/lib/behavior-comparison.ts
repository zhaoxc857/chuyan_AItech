import { api, canManageModelConnection } from "@/api/client";
import { judgeSource } from "@/lib/actor-source";
import { resolveSource } from "@/lib/answer-evidence";
import { noteLink, type PracticeNote } from "@/lib/practice-notes";
import { PRACTICE_TIPS } from "@/lib/practice-tips";
import { studyForm } from "@/lib/study-use";
import { auth } from "@/stores/auth";
import type { EvidenceRef, Report, SessionDetail } from "@/types/models";

type MatchedNote = PracticeNote & { comparisonSessionId: string; comparisonScenarioKey: string };

export function hasBehaviorMatch(note: PracticeNote): note is MatchedNote {
  return note.planned === true && Object.hasOwn(PRACTICE_TIPS, note.criterionCode) &&
    /^answer-[0-9]{2}$/.test(note.utteranceId) && !!note.sessionId && !!note.scenarioStableKey &&
    !!note.comparisonSessionId && note.comparisonSessionId !== note.sessionId &&
    typeof note.comparisonScenarioKey === "string" && !!note.comparisonScenarioKey.trim() &&
    !studyForm(note.comparisonScenarioKey) &&
    note.comparisonScenarioKey.toLowerCase() !== note.scenarioStableKey.toLowerCase();
}

function ordinary(session: SessionDetail, id: string, key: string) {
  return session.sessionId === id && session.scenarioStableKey === key && !!session.releaseId &&
    session.principalKind === "account" && session.controlledMode === false &&
    session.studyArm == null && session.timepoint == null && session.formId == null &&
    session.state === "REPORT_READY" && session.report?.available === true && !!session.report.reportId;
}

function citations(session: SessionDetail, report: Report, code: string, utteranceId?: string) {
  if (report.state !== "REPORT_READY" || report.sessionId !== session.sessionId ||
      report.reportId !== session.report?.reportId || report.releaseId !== session.releaseId ||
      report.scenarioStableKey !== session.scenarioStableKey ||
      !(Date.parse(report.generatedAt) >= Date.parse(session.createdAt))) return null;
  const dimensions = report.dimensions.filter(d => d.criteria.includes(code));
  const rows = report.criteria.filter(c => c.code === code);
  if (dimensions.length !== 1 || dimensions[0].code !== code.slice(0, 2) ||
      rows.length !== 1 || rows[0].status !== "observed" || rows[0].notObservedReason) return null;
  // 原题只看本人选定的作答，换题保留该指标涉及的所有轮次。
  return rows[0].evidence?.filter(ref => !utteranceId || ref.utteranceId === utteranceId);
}

type Access = { expectedPrincipal: string; signal: AbortSignal };

async function readSide(
  session: SessionDetail, report: Report, refs: EvidenceRef[], criterionCode: string, access: Access,
) {
  const { sessionId, recentTurns } = session;
  const ids = new Set(refs.map(ref => ref.utteranceId));
  const rounds = await Promise.all([...ids].map(async utteranceId => {
    const matches = recentTurns.filter(turn => turn.studentAnswer?.utteranceId === utteranceId);
    const turn = matches[0];
    const answer = turn?.studentAnswer;
    if (matches.length !== 1 || turn.state !== "COMPLETE" || !turn.turnId || !turn.question?.text.trim() ||
        !answer?.confirmedAt || !answer.text.trim() || !Number.isInteger(turn.ordinal) || turn.ordinal < 1 ||
        utteranceId !== "answer-" + String(turn.ordinal).padStart(2, "0") ||
        recentTurns.some(other => other !== turn && (other.ordinal === turn.ordinal || other.turnId === turn.turnId))) return null;
    const detail = await api.turn(sessionId, turn.turnId, access);
    const students = detail.utterances.filter(u => u.utteranceId === utteranceId);
    const student = students[0];
    if (detail.sessionId !== sessionId || detail.turnId !== turn.turnId || detail.ordinal !== turn.ordinal ||
        detail.state !== "COMPLETE" || detail.modality !== turn.modality || detail.question.text !== turn.question.text ||
        students.length !== 1 || student.role !== "student" || student.confirmed !== true ||
        student.source?.startsWith("role_") || student.text !== answer.text ||
        (student.confirmedAt != null && Date.parse(student.confirmedAt) !== Date.parse(answer.confirmedAt))) return null;
    const quotes = new Map<string, EvidenceRef>();
    for (const ref of refs) {
      if (ref.utteranceId !== utteranceId) continue;
      const segments = answer.segments.filter(segment => segment.segmentId === ref.segmentId);
      if (segments.length !== 1 || !student.segments?.some(segment =>
        segment.segmentId === ref.segmentId && segment.text === segments[0].text)) return null;
      const resolved = resolveSource(ref, students);
      if (!("highlight" in resolved)) return null;
      const span = resolved.highlight;
      quotes.set(span.startCp + "-" + span.endCp, span);
    }
    return {
      ordinal: turn.ordinal, question: turn.question.text, answer: student.text,
      quotes: [...quotes.values()].sort((a, b) => a.startCp! - b.startCp!),
      href: noteLink({ sessionId, utteranceId, criterionCode }),
    };
  }));
  const verified = rounds.filter(round => round !== null);
  if (!verified.length || verified.length !== rounds.length) return null;
  // 只把核实过的问答带到界面，不带两份报告的分数、等级或自由文本评语。
  return {
    scenario: session.scenarioStableKey.toUpperCase(), title: session.scenarioTitle,
    generatedAt: report.generatedAt, source: judgeSource(report),
    rounds: verified.sort((a, b) => a.ordinal - b.ordinal),
  };
}

export type BehaviorEvidence = NonNullable<Awaited<ReturnType<typeof readSide>>>;

export async function readBehaviorComparison(note: PracticeNote, owner: string, signal: AbortSignal) {
  const active = () => {
    const principal = auth.getPrincipal();
    return !signal.aborted && principal?.kind === "account" && principal.id === owner &&
      canManageModelConnection() && Date.parse(note.expiresAt) > Date.now();
  };
  if (!active() || !hasBehaviorMatch(note)) return null;
  const access = { expectedPrincipal: owner, signal };
  const [original, later] = await Promise.all([
    api.session(note.sessionId, access), api.session(note.comparisonSessionId, access),
  ]);
  // 服务端按微秒筛选保存之后开始的场次。回执时间只精确到秒，同一秒仍可能有效。
  if (!active() || !ordinary(original, note.sessionId, note.scenarioStableKey) ||
      !ordinary(later, note.comparisonSessionId, note.comparisonScenarioKey) ||
      !(Date.parse(later.createdAt) >= Date.parse(note.createdAt))) return null;
  const [first, next] = await Promise.all([
    api.report(original.sessionId, access), api.report(later.sessionId, access),
  ]);
  if (!active() || first.reportId === next.reportId || !(Date.parse(first.generatedAt) <= Date.parse(note.createdAt))) return null;
  const before = citations(original, first, note.criterionCode, note.utteranceId);
  const after = citations(later, next, note.criterionCode);
  if (!before?.length || !after?.length) return null;
  const [left, right] = await Promise.all([
    readSide(original, first, before, note.criterionCode, access),
    readSide(later, next, after, note.criterionCode, access),
  ]);
  return active() && left && right ? { original: left, later: right } : null;
}
