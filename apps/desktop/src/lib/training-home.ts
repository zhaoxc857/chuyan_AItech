import { DIMENSIONS, PRACTICE_TIPS } from "@/lib/practice-tips";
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

type Mode = "external" | "simulated";
const localDay = (date: Date) => new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();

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

// 专项建议由服务端在历次外部评审中选取。没有外部记录时才使用演示建议。
export function nextFocus(progress: ProgressResponse, activity = trainingActivity(progress)) {
  const recommendation = progress.recommendations.find(item =>
    item.status === "available" && item.dimensionCode && Object.hasOwn(DIMENSIONS, item.dimensionCode));
  if (!recommendation?.dimensionCode || !activity.sources.size) return null;
  const dimension = recommendation.dimensionCode;
  const mode = [...activity.sources.values()].includes("external") ? "external" : "simulated";
  if (mode === "simulated" && progress.baseline) return null;
  const code = recommendation.criterionCode;
  const tip = code?.startsWith(dimension + ".") ? PRACTICE_TIPS[code] : null;
  const scenario = recommendation.scenarioStableKeys.find(key => key.trim());
  return {
    mode,
    label: DIMENSIONS[dimension],
    action: tip ?? "选一项关联任务，回看报告里的原话，再试着换一种说法。",
    href: "/catalog?dimension=" + encodeURIComponent(dimension),
    scenarioHref: scenario ? "/scenario?id=" + encodeURIComponent(scenario) : null,
  };
}
