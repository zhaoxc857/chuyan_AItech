import type { ProgressPoint, ProgressResponse } from "@/types/models";

const PAGE_SIZE = 12;

/** 输入按时间升序。第 0 页为最近一批，保留页内的测量先后顺序。 */
export function recentPage<T>(history: T[], index: number) {
  const pages = Math.max(1, Math.ceil(history.length / PAGE_SIZE));
  const current = Math.min(Math.max(0, index), pages - 1);
  const end = history.length - current * PAGE_SIZE;
  const start = Math.max(0, end - PAGE_SIZE);
  return { rows: history.slice(start, end), start, end, index: current, pages, total: history.length };
}

export function groupExclusions(items: ProgressResponse["incomparable"]) {
  const groups = new Map<string, typeof items>();
  for (const item of items) {
    const reasons = groups.get(item.sessionId);
    if (reasons) reasons.push(item);
    else groups.set(item.sessionId, [item]);
  }
  const time = (group: typeof items) => Date.parse(group[0].measuredAt ?? "") || 0;
  return [...groups.values()].sort((a, b) => time(a) - time(b));
}

type Series = ProgressResponse["series"][number];
type Scored = ProgressPoint & { overallScore: number };
export type ComparableRun = Omit<Series, "points"> & { points: Scored[] };

function score(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 100;
}

/** Use only provider-approved, complete measurements within one frozen series. */
export function comparableRuns(progress: ProgressResponse): ComparableRun[] {
  const excluded = new Set(progress.incomparable?.map(item => item.sessionId));
  const groups: ComparableRun[] = [];
  for (const series of progress.series) {
    if (!series.seriesId || series.assessmentMode !== "external") continue;
    const seen = new Set<string>();
    const points = series.points.filter((point): point is Scored => {
      if (!point.sessionId || excluded.has(point.sessionId) || seen.has(point.sessionId) ||
          point.quality !== "complete" || !score(point.overallScore) || !Number.isFinite(Date.parse(point.measuredAt))) return false;
      seen.add(point.sessionId);
      return true;
    }).sort((a,b) => Date.parse(a.measuredAt) - Date.parse(b.measuredAt));
    const releases = new Set(points.map(point => point.releaseId).filter(Boolean));
    if (points.length < 2 || releases.size > 1) continue;
    if (Date.parse(points.at(-1)!.measuredAt) === Date.parse(points.at(-2)!.measuredAt)) continue;
    groups.push({...series, points});
  }
  return groups.sort((a,b) => Date.parse(b.points.at(-1)!.measuredAt) - Date.parse(a.points.at(-1)!.measuredAt));
}

const difference = (latest: number, before: number) => (Math.round(latest * 10) - Math.round(before * 10)) / 10;

export function compareRuns(run: ComparableRun, reference: "first" | "previous") {
  const latest = run.points.at(-1)!;
  const before = reference === "first" ? run.points[0] : run.points.at(-2)!;
  const dimensions = Object.keys(latest.dimensionScores).sort().flatMap(code => {
    const from = before.dimensionScores[code], to = latest.dimensionScores[code];
    if (!score(from) || !score(to)) return [];
    return [{ code, from, to, delta: difference(to, from) }];
  });
  return { latest, before, dimensions, delta: difference(latest.overallScore, before.overallScore) };
}
