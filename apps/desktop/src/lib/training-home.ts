import { noteLink, practiceDay, type PracticeNote } from "@/lib/practice-notes";
import { CRITERION_NAMES, DIMENSIONS, PRACTICE_TIPS } from "@/lib/practice-tips";
import { studyForm } from "@/lib/study-use";
import type { ProgressResponse, SessionListItem, SessionPage } from "@/types/models";

type FetchPage = (query: { limit: number; cursor?: string; view?: "training" }) => Promise<SessionPage>;

// 新服务按最近活动直接返回三个入口。旧服务忽略 view，此时继续读取它返回的游标。
export async function loadTrainingSessions(fetchPage: FetchPage) {
  const sessions = new Map<string, SessionListItem>();
  const seen = new Set<string>();
  let cursor: string | undefined;
  let partial = false;
  do {
    let page: SessionPage;
    try {
      page = await fetchPage(cursor ? { limit: 100, cursor } : { limit: 100, view: "training" });
    } catch (error) {
      if (!cursor) throw error;
      partial = true;
      break;
    }
    for (const item of page.items) {
      if (!item.sessionId) continue;
      const previous = sessions.get(item.sessionId);
      if (!previous || previous.revision <= item.revision) sessions.set(item.sessionId, item);
    }
    cursor = page.nextCursor || undefined;
    if (cursor) {
      if (seen.has(cursor)) {
        partial = true;
        break;
      }
      seen.add(cursor);
    }
  } while (cursor);
  return { ...latestTrainingSessions([...sessions.values()]), partial };
}

export function latestTrainingSessions(items: SessionListItem[]) {
  const updated = (item: SessionListItem) => Date.parse(item.updatedAt) || Date.parse(item.createdAt) || 0;
  items.sort((a, b) => updated(b) - updated(a) || b.sessionId.localeCompare(a.sessionId));
  return {
    active: items.find(item => item.state === "OPEN"),
    pending: items.find(item => item.state === "SUBMITTED" || item.state === "SCORE_FAILED" ||
      (item.state === "REPORT_READY" && !item.hasReport)),
    report: items.find(item => item.state === "REPORT_READY" && item.hasReport),
  };
}

export type TrainingSessions = Awaited<ReturnType<typeof loadTrainingSessions>>;

type Mode = "external" | "simulated";
const localDay = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();

export function nextMidnight(today: Date): number {
  const tomorrow = new Date(today);
  return tomorrow.setHours(24, 0, 0, 0);
}

/** 30 天保留期可能超出单次定时上限。提前唤醒时继续等待，恢复可见时立即校时。 */
export function watchPracticeDeadline(deadline: number, refresh: () => void) {
  let timer: ReturnType<typeof setTimeout>;
  function cancel() {
    clearTimeout(timer);
    document.removeEventListener("visibilitychange", check);
  }
  function check() {
    clearTimeout(timer);
    const remaining = deadline - Date.now();
    if (remaining > 0) {
      timer = setTimeout(check, Math.min(remaining, 2_147_483_647));
    } else {
      cancel();
      refresh();
    }
  }
  document.addEventListener("visibilitychange", check);
  check();
  return cancel;
}

/** 只数练习次数。按报告生成时的本地日期归档，跨月、跨年和夏令时都以日历为准。 */
export function trainingActivity(progress: ProgressResponse, now = new Date()) {
  const days = Array.from({ length: 7 }, (_, index) => ({
    date: new Date(now.getFullYear(), now.getMonth(), now.getDate() - 6 + index),
    external: 0, simulated: 0,
  }));
  const byDay = new Map(days.map(day => [day.date.getTime(), day]));
  const excluded = new Set(progress.incomparable.map(item => item.sessionId));
  const sources = new Map<string, Mode>();
  for (const group of progress.series) {
    const mode = group.assessmentMode;
    if (!group.seriesId || (mode !== "external" && mode !== "simulated")) continue;
    for (const point of group.points) {
      const { sessionId, quality, overallScore } = point;
      const measured = new Date(point.measuredAt);
      if (!sessionId || excluded.has(sessionId) || sources.has(sessionId) || quality !== "complete" ||
          typeof overallScore !== "number" || !Number.isFinite(overallScore) || overallScore < 0 || overallScore > 100 ||
          !Number.isFinite(measured.getTime()) || measured > now) continue;
      sources.set(sessionId, mode);
      const day = byDay.get(localDay(measured));
      if (day) day[mode]++;
    }
  }
  const totals = (mode: Mode) => ({
    count: days.reduce((sum, day) => sum + day[mode], 0),
    days: days.filter(day => day[mode] > 0).length,
  });
  return { days, external: totals("external"), simulated: totals("simulated"), sources };
}

export type TrainingActivity = ReturnType<typeof trainingActivity>;

// 专项建议由服务端在历次外部评审中选取。没有外部记录时才使用演示建议。
export function nextFocus(progress: ProgressResponse, activity = trainingActivity(progress)) {
  const recommendation = progress.recommendations.find(item =>
    item.status === "available" && item.dimensionCode && Object.hasOwn(DIMENSIONS, item.dimensionCode));
  if (!recommendation?.dimensionCode || !activity.sources.size) return null;
  const dimension = recommendation.dimensionCode;
  const mode = [...activity.sources.values()].includes("external") ? "external" : "simulated";
  if (mode === "simulated" && progress.baseline) return null;
  const code = recommendation.criterionCode;
  const validCriterion = Boolean(code && code.startsWith(dimension + ".") && Object.hasOwn(PRACTICE_TIPS, code));
  const tip = validCriterion && code ? PRACTICE_TIPS[code] : null;
  const criterionName = validCriterion && code && Object.hasOwn(CRITERION_NAMES, code) ? CRITERION_NAMES[code] : null;
  const scenario = recommendation.scenarioStableKeys
    .map(key => key.trim())
    .find(key => key && !studyForm(key));
  return {
    mode,
    label: DIMENSIONS[dimension],
    criterionCode: validCriterion && code ? code : null,
    criterionName,
    action: tip ?? "选一项关联任务，回看报告里的原话，再试着换一种说法。",
    href: "/catalog?dimension=" + encodeURIComponent(dimension),
    scenarioHref: scenario ? "/scenario?id=" + encodeURIComponent(scenario) : null,
  };
}

export type TrainingFocus = NonNullable<ReturnType<typeof nextFocus>>;

const compareText = (a: string, b: string) => (a < b ? -1 : a > b ? 1 : 0);

function isIdentifier(value: unknown): value is string {
  return typeof value === "string" && value.length > 0 && value.trim() === value;
}

function hasValidNoteIdentity(note: PracticeNote): boolean {
  return (
    isIdentifier(note?.sessionId) &&
    isIdentifier(note.scenarioStableKey) &&
    typeof note.utteranceId === "string" &&
    /^answer-(?:0[1-9]|[1-9][0-9])$/.test(note.utteranceId) &&
    typeof note.criterionCode === "string" &&
    Object.hasOwn(PRACTICE_TIPS, note.criterionCode)
  );
}

function isCurrentNote(note: PracticeNote, today: Date): boolean {
  return hasValidNoteIdentity(note) &&
    typeof note.expiresAt === "string" && Date.parse(note.expiresAt) > today.getTime() &&
    typeof note.updatedAt === "string" && Number.isFinite(Date.parse(note.updatedAt)) &&
    (note.draft == null || typeof note.draft === "string");
}

/** 有效且已加入复练计划的本机记录。原题可是普通模式保留卷，指标须属于公开口径。 */
export function isValidPracticePlan(note: PracticeNote, today: Date): boolean {
  return (
    note?.planned === true &&
    typeof note.createdAt === "string" &&
    Number.isFinite(Date.parse(note.createdAt)) &&
    isCurrentNote(note, today)
  );
}

/** 有效但未加入复练计划的本机草稿。 */
export function isValidPracticeDraft(note: PracticeNote, today: Date): boolean {
  return (
    note?.planned === false &&
    typeof note.draft === "string" && Boolean(note.draft.trim()) &&
    isCurrentNote(note, today)
  );
}

/** 换题推荐仅接受非保留卷且不同于原题的日常题；缺失或无效时返回 null。 */
export function validNextScenarioKey(note: Pick<PracticeNote, "scenarioStableKey" | "nextScenarioKey">): string | null {
  if (typeof note.nextScenarioKey !== "string" || !isIdentifier(note.scenarioStableKey)) return null;
  const key = note.nextScenarioKey.trim();
  if (!key || studyForm(key) || key.toLowerCase() === note.scenarioStableKey.trim().toLowerCase()) {
    return null;
  }
  return key;
}

export function pendingSessionLabel(session: Pick<SessionListItem, "state">): string {
  return session.state === "SCORE_FAILED"
    ? "查看评分失败原因"
    : session.state === "SUBMITTED"
      ? "查看评分进度"
      : "查看评分状态";
}

export function swapScenarioLabel(scenarioKey: string): string {
  const code = scenarioKey.toUpperCase();
  return `换题练习 · ${code}${scenarioKey.toLowerCase() === "p04" ? " 新人进度出现风险" : ""}`;
}

type MatchedNote = PracticeNote & { comparisonSessionId: string; comparisonScenarioKey: string };
export type BehaviorMatchCheck = (note: PracticeNote) => note is MatchedNote;

/** 保留原话核验入口的配对检查，先排除空白、同题和保留卷等不可用标识。 */
export function hasValidBehaviorMatch(note: PracticeNote, isMatched?: BehaviorMatchCheck): note is MatchedNote {
  return (
    note?.planned === true &&
    hasValidNoteIdentity(note) &&
    isIdentifier(note.comparisonSessionId) &&
    note.comparisonSessionId !== note.sessionId &&
    isIdentifier(note.comparisonScenarioKey) &&
    !studyForm(note.comparisonScenarioKey) &&
    note.comparisonScenarioKey.toLowerCase() !== note.scenarioStableKey.toLowerCase() &&
    (!isMatched || isMatched(note))
  );
}

/** 多计划稳定排序：今天复练优先于明日复练 -> 已有配对优先 -> 创建时间升序 -> 原场次/发言/指标兜底。 */
export function comparePracticePlans(
  a: PracticeNote,
  b: PracticeNote,
  today: Date,
  isMatched?: BehaviorMatchCheck,
): number {
  const dayRank = (note: PracticeNote) => (practiceDay(note, today) === "今天复练" ? 0 : 1);
  const matchRank = (note: PracticeNote) => (hasValidBehaviorMatch(note, isMatched) ? 0 : 1);
  return (
    dayRank(a) - dayRank(b) ||
    matchRank(a) - matchRank(b) ||
    Date.parse(a.createdAt) - Date.parse(b.createdAt) ||
    compareText(a.sessionId, b.sessionId) ||
    compareText(a.utteranceId, b.utteranceId) ||
    compareText(a.criterionCode, b.criterionCode)
  );
}

export function sortPracticePlans(
  notes: readonly PracticeNote[],
  today: Date,
  isMatched?: BehaviorMatchCheck,
): PracticeNote[] {
  return notes
    .filter(note => isValidPracticePlan(note, today))
    .sort((a, b) => comparePracticePlans(a, b, today, isMatched));
}

export interface MatchedPracticeGoal {
  sessionId: string;
  utteranceId: string;
  criterionCode: string;
  scenarioStableKey: string;
  comparisonSessionId: string;
  comparisonScenarioKey: string;
  dayLabel: string;
  createdAt: string;
  updatedAt: string;
  expiresAt: string;
}

/** 报告页按当前场次与题目标识精确匹配有效换题计划，且绝不携带草稿正文。 */
export function matchReportPracticeGoals(
  notes: readonly PracticeNote[],
  sessionId: string,
  scenarioStableKey: string,
  today: Date = new Date(),
  isMatched?: BehaviorMatchCheck,
): MatchedPracticeGoal[] {
  const currentSession = sessionId.trim();
  const currentScenario = scenarioStableKey.trim().toLowerCase();
  if (!currentSession || !currentScenario) return [];
  return sortPracticePlans(notes, today, isMatched)
    .filter((note): note is MatchedNote =>
      hasValidBehaviorMatch(note, isMatched) &&
      note.comparisonSessionId === currentSession &&
      note.comparisonScenarioKey.trim().toLowerCase() === currentScenario)
    .map(note => ({
      sessionId: note.sessionId,
      utteranceId: note.utteranceId,
      criterionCode: note.criterionCode,
      scenarioStableKey: note.scenarioStableKey,
      comparisonSessionId: note.comparisonSessionId,
      comparisonScenarioKey: note.comparisonScenarioKey.trim(),
      dayLabel: practiceDay(note, today),
      createdAt: note.createdAt,
      updatedAt: note.updatedAt,
      expiresAt: note.expiresAt,
    }));
}

export interface ResourceSnapshot<T> {
  data: T | null;
  loading: boolean;
  error: unknown;
}

export interface HomeActionInput {
  sessions: ResourceSnapshot<TrainingSessions>;
  progress: ResourceSnapshot<ProgressResponse>;
  notebook: ResourceSnapshot<{ items: PracticeNote[]; today: Date }> & { enabled: boolean };
  activity?: TrainingActivity | null;
  today?: Date;
  isMatched?: BehaviorMatchCheck;
}

export type HomePrimaryAction =
  | { kind: "loading"; source: "sessions" | "notebook" | "progress" }
  | { kind: "resume"; priority: 1; session: SessionListItem; href: string; label: string }
  | { kind: "pending"; priority: 2; session: SessionListItem; href: string; label: string }
  | {
      kind: "plan";
      priority: 3;
      mode: "compare";
      plan: PracticeNote & { comparisonSessionId: string; comparisonScenarioKey: string };
      dayLabel: string;
      label: string;
      reviewHref: string;
    }
  | {
      kind: "plan";
      priority: 3;
      mode: "swap";
      plan: PracticeNote;
      dayLabel: string;
      nextScenarioKey: string;
      href: string;
      label: string;
      reviewHref: string;
    }
  | {
      kind: "plan";
      priority: 3;
      mode: "review";
      plan: PracticeNote;
      dayLabel: string;
      href: string;
      label: string;
    }
  | {
      kind: "focus";
      priority: 4;
      focus: TrainingFocus;
      href: string;
      label: string;
      catalogHref: string | null;
    }
  | {
      kind: "catalog";
      priority: 5;
      reason: "first" | "demo" | "draft" | "returning" | "partial";
      href: "/catalog";
      label: string;
    };

/** 无副作用的五级首屏主操作选择。高顺位尚在加载时保留加载态，部分失败时不误判为首次使用。 */
export function selectHomeAction(input: HomeActionInput): HomePrimaryAction {
  const { sessions, progress, notebook } = input;
  const fallbackToday = input.today ?? new Date();
  const activity = input.activity !== undefined
    ? input.activity
    : progress.data
      ? trainingActivity(progress.data, fallbackToday)
      : null;
  const focus = progress.data && activity ? nextFocus(progress.data, activity) : null;

  // 顺位 1：进行中的未完场次
  if (sessions.data?.active) {
    const active = sessions.data.active;
    return {
      kind: "resume",
      priority: 1,
      session: active,
      href: "/practice?session=" + encodeURIComponent(active.sessionId),
      label: "继续练习",
    };
  }

  // 顺位 2：评分中、评分异常或报告暂不可用
  if (sessions.data?.pending) {
    const pending = sessions.data.pending;
    return {
      kind: "pending",
      priority: 2,
      session: pending,
      href: "/practice?session=" + encodeURIComponent(pending.sessionId),
      label: pendingSessionLabel(pending),
    };
  }

  // 会话仍在加载时，先不降级为下级操作或首次使用
  if (sessions.loading) {
    return { kind: "loading", source: "sessions" };
  }

  // 顺位 3：有效且已加入计划的本机复练目标
  if (notebook.enabled && notebook.loading) {
    return { kind: "loading", source: "notebook" };
  }
  const notesToday = notebook.data?.today ?? fallbackToday;
  const isMatched = input.isMatched;
  const plans = notebook.enabled && notebook.data ? sortPracticePlans(notebook.data.items, notesToday, isMatched) : [];
  const primaryPlan = plans[0];
  if (primaryPlan) {
    const dayLabel = practiceDay(primaryPlan, notesToday);
    const reviewHref = noteLink(primaryPlan);
    if (hasValidBehaviorMatch(primaryPlan, isMatched)) {
      return {
        kind: "plan",
        priority: 3,
        mode: "compare",
        plan: primaryPlan,
        dayLabel,
        label: "对照换题原话 · " + primaryPlan.comparisonScenarioKey.trim().toUpperCase(),
        reviewHref,
      };
    }
    const nextScenarioKey = validNextScenarioKey(primaryPlan);
    if (nextScenarioKey) {
      return {
        kind: "plan",
        priority: 3,
        mode: "swap",
        plan: primaryPlan,
        dayLabel,
        nextScenarioKey,
        href: "/scenario?id=" + encodeURIComponent(nextScenarioKey),
        label: swapScenarioLabel(nextScenarioKey),
        reviewHref,
      };
    }
    return {
      kind: "plan",
      priority: 3,
      mode: "review",
      plan: primaryPlan,
      dayLabel,
      href: reviewHref,
      label: "回到原话" + (primaryPlan.draft ? "与草稿" : ""),
    };
  }

  // 顺位 4：可靠的外部评审专项推荐
  if (progress.loading) {
    return { kind: "loading", source: "progress" };
  }
  if (focus && focus.mode === "external") {
    return {
      kind: "focus",
      priority: 4,
      focus,
      href: focus.scenarioHref ?? focus.href,
      label: focus.scenarioHref ? "进入推荐任务" : "按维度选题",
      catalogHref: focus.scenarioHref ? focus.href : null,
    };
  }

  // 顺位 5：部分失败保留提示，不误判首次使用；模拟建议和草稿只作次入口
  const hasPartialOrError = Boolean(
    sessions.error ||
    sessions.data?.partial ||
    progress.error ||
    (notebook.enabled && notebook.error),
  );
  const hasDrafts = notebook.enabled && Boolean(
    notebook.data?.items.some(item => isValidPracticeDraft(item, notesToday)),
  );
  const hasHistory = Boolean(sessions.data?.report || (activity && activity.sources.size > 0));
  const reason = hasPartialOrError
    ? "partial"
    : focus?.mode === "simulated"
      ? "demo"
      : hasDrafts
        ? "draft"
        : hasHistory
          ? "returning"
          : "first";

  return {
    kind: "catalog",
    priority: 5,
    reason,
    href: "/catalog",
    label: "去任务库选题",
  };
}
