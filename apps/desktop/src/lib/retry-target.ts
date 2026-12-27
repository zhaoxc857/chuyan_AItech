import { resolveSource } from "@/lib/answer-evidence";
import { CRITERION_NAMES } from "@/lib/practice-tips";
import { studyForm } from "@/lib/study-use";
import type {
  CriterionReceipt,
  DimensionResult,
  EvidenceRef,
  ProgressResponse,
  Report,
  SessionDetail,
  TurnDetail,
  TurnSummary,
  Utterance,
} from "@/types/models";

export type RetryTarget = {
  sessionId: string;
  utteranceId: string;
  ordinal: number;
  question: string;
  original: string;
  criterionCode: string;
};

export type RetrySessionMeta = Pick<
  SessionDetail,
  "sessionId" | "state" | "scenarioStableKey" | "releaseId" | "report" | "controlledMode" | "studyArm" | "timepoint" | "formId"
>;

export type RetrySources = {
  session?: RetrySessionMeta | null;
  completed?: readonly TurnSummary[];
  details?: readonly TurnDetail[];
  missingTurns?: boolean;
};

export type VerifiedRoundEvidence = {
  target: RetryTarget;
  quotes: EvidenceRef[];
};

export type KeepableHighlight = {
  code: string;
  name: string;
  level: number;
  ordinals: number[];
  multiTurn: boolean;
  quotes: Array<{
    ordinal: number;
    utteranceId: string;
    quote: string;
    startCp: number;
    endCp: number;
  }>;
};

export type FocusPlan = {
  ordinaryReport: boolean;
  verifiedByCode: Map<string, VerifiedRoundEvidence[]>;
  retryTargets: RetryTarget[];
  weakDimensions: DimensionResult[];
  weakCriteria: CriterionReceipt[];
  matchedRec: ProgressResponse["recommendations"][number] | undefined;
  targetKey: string | null;
  fallbackDim: string;
  focusDimension: DimensionResult | undefined;
  focusCriterion: CriterionReceipt | undefined;
  focusTargets: RetryTarget[];
  focusRounds: VerifiedRoundEvidence[];
};

const OMITTED_FINDING = "这条点评中的引文与作答不符，已省略。请以原话为准。";
const QUOTED_FRAGMENT = /“([^”\n]+)”|‘([^’\n]+)’|「([^」\n]+)」|『([^』\n]+)』|"([^"\n]+)"|(?<![a-zA-Z])'([^'\n]+)'(?![a-zA-Z])/gu;

const VALID_STUDENT_SOURCES = new Set(["typed", "corrected_asr", "typed_recovery"]);

function nonEmpty(value: unknown): value is string {
  return typeof value === "string" && value.trim().length > 0;
}

function sameTime(left: string, right: string): boolean {
  const a = Date.parse(left);
  const b = Date.parse(right);
  return Number.isFinite(a) && a === b;
}

function plainText(text: string): string {
  return text.replace(/\*\*([^*\r\n]+)\*\*/gu, "$1");
}

function hasCriterionConflict(criterion: CriterionReceipt): boolean {
  if (criterion.notObservedReason != null) return true;
  if (typeof criterion.note === "string" && criterion.note.startsWith("评审与原话不符。")) return true;
  const sample = criterion.stability;
  if (sample) {
    if (sample.agreement === "disagreement") return true;
    const levels = [sample.primaryLevel, sample.resampleLevel, sample.adjudicationLevel];
    if (levels.includes(1) && levels.includes(5)) return true;
  }
  if (typeof criterion.finding === "string" && criterion.finding.trim()) {
    const text = plainText(criterion.finding).trim();
    if (text === OMITTED_FINDING) return true;
    if (criterion.evidence?.length) {
      for (const match of text.matchAll(QUOTED_FRAGMENT)) {
        const fragment = match[0].slice(1, -1).trim();
        if (fragment && !criterion.evidence.some((ref) => typeof ref?.quote === "string" && ref.quote.includes(fragment))) {
          return true;
        }
      }
    }
  }
  return false;
}

/** 核验会话与报告是否就绪且主标识一致；用于严格证据校验，不改变历史报告只读展示。 */
export function isReportSessionReady(
  report: Report | null | undefined,
  sources: RetrySources | null | undefined,
): boolean {
  if (!report || !sources || sources.missingTurns === true) return false;
  if (report.state !== "REPORT_READY") return false;
  if (!nonEmpty(report.sessionId) || !nonEmpty(report.reportId) || !nonEmpty(report.scenarioStableKey) || !nonEmpty(report.releaseId)) {
    return false;
  }
  const session = sources.session;
  if (!session) return false;
  return (
    session.state === "REPORT_READY" &&
    session.report?.available === true &&
    nonEmpty(session.report.reportId) &&
    session.report.reportId === report.reportId &&
    session.sessionId === report.sessionId &&
    session.scenarioStableKey === report.scenarioStableKey &&
    nonEmpty(session.releaseId) &&
    session.releaseId === report.releaseId
  );
}

/** 仅普通练习且受控元数据明确为空的就绪报告才允许开放重答和目标核对。 */
export function isOrdinaryReport(
  report: Report | null | undefined,
  sources: RetrySources | null | undefined,
): boolean {
  if (!isReportSessionReady(report, sources)) return false;
  const session = sources!.session!;
  return (
    session.controlledMode === false &&
    session.studyArm == null &&
    session.timepoint == null &&
    session.formId == null
  );
}

function verifyTurnAndDetail(
  sessionId: string,
  utteranceId: string,
  completed: readonly TurnSummary[],
  details: readonly TurnDetail[],
): { turn: TurnSummary; detail: TurnDetail; student: Utterance } | null {
  const matchedTurns = completed.filter((item) => item.studentAnswer?.utteranceId === utteranceId);
  if (matchedTurns.length !== 1) return null;
  const turn = matchedTurns[0];
  const answer = turn.studentAnswer;
  if (
    !answer ||
    turn.state !== "COMPLETE" ||
    !nonEmpty(turn.turnId) ||
    !Number.isInteger(turn.ordinal) ||
    turn.ordinal < 1 ||
    !nonEmpty(turn.question?.text) ||
    !nonEmpty(answer.text) ||
    !nonEmpty(answer.confirmedAt) ||
    !Number.isFinite(Date.parse(answer.confirmedAt)) ||
    (answer.source != null && !VALID_STUDENT_SOURCES.has(answer.source))
  ) {
    return null;
  }
  if (
    completed.filter((item) => item.turnId === turn.turnId).length !== 1 ||
    completed.filter((item) => item.ordinal === turn.ordinal).length !== 1
  ) {
    return null;
  }

  const matchedDetails = details.filter((item) => item.turnId === turn.turnId);
  if (matchedDetails.length !== 1) return null;
  const detail = matchedDetails[0];
  if (
    details.filter((item) => item.ordinal === turn.ordinal).length !== 1 ||
    details.filter((item) => Array.isArray(item.utterances) && item.utterances.some((u) => u.utteranceId === utteranceId)).length !== 1
  ) {
    return null;
  }
  if (
    detail.sessionId !== sessionId ||
    detail.turnId !== turn.turnId ||
    detail.ordinal !== turn.ordinal ||
    detail.state !== "COMPLETE" ||
    typeof detail.question?.text !== "string" ||
    detail.question.text !== turn.question.text ||
    (turn.question.probeKey != null && detail.question.probeKey != null && detail.question.probeKey !== turn.question.probeKey) ||
    (turn.phaseCode != null && detail.phaseCode != null && detail.phaseCode !== turn.phaseCode) ||
    (turn.modality !== "text" && turn.modality !== "voice") ||
    detail.modality !== turn.modality
  ) {
    return null;
  }
  if (turn.createdAt != null && detail.createdAt != null && !sameTime(turn.createdAt, detail.createdAt)) {
    return null;
  }

  const matchedUtterances = Array.isArray(detail.utterances)
    ? detail.utterances.filter((item) => item.utteranceId === utteranceId)
    : [];
  if (matchedUtterances.length !== 1 || detail.utterances.filter(item => item.role === "student").length !== 1) return null;
  const student = matchedUtterances[0];
  if (
    student.role !== "student" ||
    student.text !== answer.text ||
    student.confirmed === false ||
    (student.confirmed !== true && !nonEmpty(student.confirmedAt)) ||
    (student.source != null && !VALID_STUDENT_SOURCES.has(student.source))
  ) {
    return null;
  }
  if (student.confirmedAt != null && !sameTime(student.confirmedAt, answer.confirmedAt)) {
    return null;
  }
  if (answer.source != null && student.source != null && student.source !== answer.source) {
    return null;
  }
  return { turn, detail, student };
}

function verifyCriterionRounds(
  report: Report,
  criterion: CriterionReceipt,
  completed: readonly TurnSummary[],
  details: readonly TurnDetail[],
  turnCache: Map<string, { turn: TurnSummary; detail: TurnDetail; student: Utterance } | null>,
): VerifiedRoundEvidence[] | null {
  if (typeof criterion.code !== "string" || !Object.hasOwn(CRITERION_NAMES, criterion.code)) return null;
  if (report.criteria.filter((item) => item.code === criterion.code).length !== 1) return null;
  if (criterion.status !== "observed") return null;
  if (typeof criterion.level !== "number" || !Number.isInteger(criterion.level) || criterion.level < 1 || criterion.level > 5) {
    return null;
  }
  if (hasCriterionConflict(criterion)) return null;
  if (!Array.isArray(criterion.evidence) || criterion.evidence.length === 0) return null;

  const byUtterance = new Map<string, { target: RetryTarget; quotes: Map<string, EvidenceRef> }>();
  // 任一条引文无法核验即整项拒绝，防止跨轮引用不全时误做整场归因或开放该指标重答。
  for (const ref of criterion.evidence) {
    if (!ref || !nonEmpty(ref.utteranceId) || !nonEmpty(ref.segmentId) || !nonEmpty(ref.quote)) {
      return null;
    }
    let verifiedTurn = turnCache.get(ref.utteranceId);
    if (verifiedTurn === undefined) {
      verifiedTurn = verifyTurnAndDetail(report.sessionId, ref.utteranceId, completed, details);
      turnCache.set(ref.utteranceId, verifiedTurn);
    }
    if (!verifiedTurn) return null;
    const { turn, student } = verifiedTurn;
    const summarySegments = turn.studentAnswer?.segments;
    if (Array.isArray(summarySegments)) {
      const matchedSummary = summarySegments.filter((seg) => seg.segmentId === ref.segmentId);
      if (
        matchedSummary.length !== 1 ||
        !student.segments?.some((seg) => seg.segmentId === ref.segmentId && seg.text === matchedSummary[0].text)
      ) {
        return null;
      }
    }
    const resolved = resolveSource(ref, [student]);
    if (!("highlight" in resolved)) return null;
    const highlight = resolved.highlight;
    if (highlight.startCp === undefined || highlight.endCp === undefined) return null;

    let entry = byUtterance.get(ref.utteranceId);
    if (!entry) {
      entry = {
        target: {
          sessionId: report.sessionId,
          utteranceId: ref.utteranceId,
          ordinal: turn.ordinal,
          question: turn.question!.text,
          original: student.text,
          criterionCode: criterion.code,
        },
        quotes: new Map(),
      };
      byUtterance.set(ref.utteranceId, entry);
    }
    entry.quotes.set(`${highlight.startCp}:${highlight.endCp}`, highlight);
  }

  return [...byUtterance.values()]
    .map(({ target, quotes }) => ({
      target,
      quotes: [...quotes.values()].sort((a, b) => (a.startCp! - b.startCp!) || (a.endCp! - b.endCp!)),
    }))
    .sort((a, b) => a.target.ordinal - b.target.ordinal);
}

/** 从报告与已核源数据提取各公开指标的严格核验引文与轮次目标（不放宽码点与确认校验）。 */
export function buildVerifiedEvidence(
  report: Report | null | undefined,
  sources: RetrySources | null | undefined,
): Map<string, VerifiedRoundEvidence[]> {
  const result = new Map<string, VerifiedRoundEvidence[]>();
  if (!isReportSessionReady(report, sources)) return result;
  const completed = sources!.completed ?? [];
  const details = sources!.details ?? [];
  const turnCache = new Map<string, { turn: TurnSummary; detail: TurnDetail; student: Utterance } | null>();
  for (const criterion of report!.criteria) {
    const rounds = verifyCriterionRounds(report!, criterion, completed, details, turnCache);
    if (rounds?.length) {
      result.set(criterion.code, rounds);
    }
  }
  return result;
}

function collectRetryTargets(
  report: Report,
  verifiedByCode: Map<string, VerifiedRoundEvidence[]>,
): RetryTarget[] {
  const orderByCode = new Map(report.criteria.map((c, index) => [c.code, index]));
  const deduped = new Map<string, RetryTarget>();
  for (const rounds of verifiedByCode.values()) {
    for (const { target } of rounds) {
      const key = `${target.sessionId}\0${target.utteranceId}\0${target.criterionCode}`;
      if (!deduped.has(key)) deduped.set(key, target);
    }
  }
  return [...deduped.values()].sort(
    (a, b) =>
      (a.ordinal - b.ordinal) ||
      ((orderByCode.get(a.criterionCode) ?? Infinity) - (orderByCode.get(b.criterionCode) ?? Infinity)),
  );
}

/** 按冻结单第 2 节生成所有可重答目标：去重以场次、发言、指标为准，多轮按轮号升序。 */
export function buildRetryTargets(
  report: Report | null | undefined,
  sources: RetrySources | null | undefined,
): RetryTarget[] {
  if (!isOrdinaryReport(report, sources)) return [];
  const verifiedByCode = buildVerifiedEvidence(report, sources);
  return collectRetryTargets(report!, verifiedByCode);
}

/** 每次渲染按场次、发言与指标重新核对当前打开的重答目标，避免切换或失效后残留。 */
export function findRetryTarget(
  targets: readonly RetryTarget[],
  selection: Pick<RetryTarget, "sessionId" | "utteranceId" | "criterionCode"> | null | undefined,
): RetryTarget | null {
  if (!selection) return null;
  return (
    targets.find(
      (item) =>
        item.sessionId === selection.sessionId &&
        item.utteranceId === selection.utteranceId &&
        item.criterionCode === selection.criterionCode,
    ) ?? null
  );
}

/** 复用当前弱项、推荐排序和可评等级，优先有匹配推荐及真实核验引文的弱项。 */
export function selectFocusPlan(
  report: Report,
  progressData: Pick<ProgressResponse, "recommendations"> | null | undefined,
  sources: RetrySources | null | undefined,
): FocusPlan {
  const ordinaryReport = isOrdinaryReport(report, sources);
  const verifiedByCode = buildVerifiedEvidence(report, sources);
  const retryTargets = ordinaryReport ? collectRetryTargets(report, verifiedByCode) : [];

  const observed = report.criteria.filter((c) => c.status === "observed");
  const weakDimensions = report.dimensions
    .filter((d) => d.status === "observed" && typeof d.score === "number" && d.score < 75)
    .sort((a, b) => (a.score ?? 100) - (b.score ?? 100));
  const weakCriteria = observed.filter(
    (criterion) => typeof criterion.level === "number" && Number.isInteger(criterion.level) && criterion.level >= 1 && criterion.level <= 3,
  );
  const weakDimCodes = new Set<string>([
    ...weakDimensions.map((d) => d.code),
    ...weakCriteria.map((c) => c.code.slice(0, 2)),
  ]);
  const availableRecs = (progressData?.recommendations ?? []).filter(
    (item) => item.status === "available",
  );
  // 具体指标的改法只能配同一指标的题。没有对应任务时保留按维度选题入口。
  const matchingRecs = availableRecs.filter(({ dimensionCode, criterionCode }) => {
    if (!dimensionCode || !weakDimCodes.has(dimensionCode)) return false;
    const targets = weakCriteria.filter((c) => c.code.startsWith(dimensionCode + "."));
    return !targets.length || targets.some((c) => c.code === criterionCode);
  });

  const verifiedWeak = weakCriteria.filter((c) => verifiedByCode.has(c.code));
  const verifiedRec = matchingRecs.find(
    (rec) => rec.criterionCode != null && verifiedWeak.some((c) => c.code === rec.criterionCode),
  );

  let matchedRec: ProgressResponse["recommendations"][number] | undefined;
  let focusCriterion: CriterionReceipt | undefined;

  if (verifiedRec) {
    matchedRec = verifiedRec;
    focusCriterion = verifiedWeak.find((c) => c.code === verifiedRec.criterionCode);
  } else if (verifiedWeak.length > 0) {
    const dimRank = new Map(weakDimensions.map((d, index) => [d.code, index]));
    const criterionRank = new Map(report.criteria.map((c, index) => [c.code, index]));
    const sorted = [...verifiedWeak].sort((a, b) => {
      const dimDiff = (dimRank.get(a.code.split(".")[0]) ?? dimRank.size) - (dimRank.get(b.code.split(".")[0]) ?? dimRank.size);
      if (dimDiff !== 0) return dimDiff;
      const levelDiff = (a.level ?? Infinity) - (b.level ?? Infinity);
      if (levelDiff !== 0) return levelDiff;
      return (criterionRank.get(a.code) ?? Infinity) - (criterionRank.get(b.code) ?? Infinity);
    });
    focusCriterion = sorted[0];
    matchedRec = matchingRecs.find((rec) => rec.criterionCode === focusCriterion!.code);
  } else {
    matchedRec = matchingRecs[0];
    const fallback = matchedRec?.dimensionCode ?? [...weakDimCodes][0] ?? "";
    focusCriterion =
      weakCriteria.find((c) => c.code === matchedRec?.criterionCode) ??
      weakCriteria.find((c) => c.code.split(".")[0] === fallback);
  }

  // 旧服务或旧回执也可能给出本题或保留卷。原题回看有独立入口。
  const currentKey = report.scenarioStableKey?.trim().toLowerCase();
  const targetKey = matchedRec?.scenarioStableKeys?.find(key =>
    nonEmpty(key) && key.trim().toLowerCase() !== currentKey && !studyForm(key.trim())
  )?.trim() ?? null;
  const fallbackDim = focusCriterion?.code.split(".")[0] ?? matchedRec?.dimensionCode ?? [...weakDimCodes][0] ?? "";
  const focusDimension = report.dimensions.find((d) => d.code === fallbackDim);
  const focusTargets = ordinaryReport && focusCriterion
    ? retryTargets.filter((target) => target.criterionCode === focusCriterion.code)
    : [];
  const focusRounds = focusCriterion ? (verifiedByCode.get(focusCriterion.code) ?? []) : [];

  return {
    ordinaryReport,
    verifiedByCode,
    retryTargets,
    weakDimensions,
    weakCriteria,
    matchedRec,
    targetKey,
    fallbackDim,
    focusDimension,
    focusCriterion,
    focusTargets,
    focusRounds,
  };
}

/** 从另一条已观察且有可靠正向依据（4–5 级）的公开行为中挑选可保留表现，不凑好评。 */
export function selectKeepableHighlight(
  report: Report | null | undefined,
  sources: RetrySources | null | undefined,
  excludeCode?: string | null,
  precomputed?: Map<string, VerifiedRoundEvidence[]>,
): KeepableHighlight | null {
  if (!report) return null;
  const verifiedByCode = precomputed ?? buildVerifiedEvidence(report, sources);
  const candidates: KeepableHighlight[] = [];
  // 同一句话可能结论清晰却伤害合作。只比对核验后的原文位置，避免把低分依据单独推荐给用户照搬。
  const lowQuotes = report.criteria
    .filter(c => c.level === 1 || c.level === 2)
    .flatMap(c => verifiedByCode.get(c.code) ?? [])
    .flatMap(round => round.quotes);
  for (const criterion of report.criteria) {
    if (criterion.code === excludeCode) continue;
    if (criterion.status !== "observed" || (criterion.level !== 4 && criterion.level !== 5)) continue;
    if (!Object.hasOwn(CRITERION_NAMES, criterion.code)) continue;
    const rounds = verifiedByCode.get(criterion.code);
    if (!rounds?.length) continue;
    const quotes = rounds.flatMap(({target, quotes}) => quotes.map(q => ({
      ordinal: target.ordinal,
      utteranceId: target.utteranceId,
      quote: q.quote,
      startCp: q.startCp!,
      endCp: q.endCp!,
    })));
    if (quotes.some(q => lowQuotes.some(low =>
      q.utteranceId === low.utteranceId && q.startCp < low.endCp! && low.startCp! < q.endCp
    ))) continue;
    candidates.push({
      code: criterion.code,
      name: CRITERION_NAMES[criterion.code],
      level: criterion.level,
      ordinals: rounds.map((r) => r.target.ordinal),
      multiTurn: rounds.length > 1,
      quotes,
    });
  }
  candidates.sort(
    (a, b) =>
      (b.level - a.level) ||
      (Number(a.multiTurn) - Number(b.multiTurn)) ||
      (a.ordinals[0] - b.ordinals[0]),
  );
  return candidates[0] ?? null;
}
