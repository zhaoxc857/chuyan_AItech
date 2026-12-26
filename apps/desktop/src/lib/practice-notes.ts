import type { components } from "@/types/api";

export type PracticeNote = components["schemas"]["PracticeNote"];
export type NoteInput = components["schemas"]["PracticeNoteInput"];
export type NoteSource = Pick<NoteInput, "sessionId" | "utteranceId" | "criterionCode">;

export function sameSource(a: NoteSource, b: NoteSource): boolean {
  return a.sessionId === b.sessionId && a.utteranceId === b.utteranceId && a.criterionCode === b.criterionCode;
}

export function noteLink(source: NoteSource): string {
  const params = new URLSearchParams({
    session: source.sessionId, utterance: source.utteranceId, criterion: source.criterionCode,
  });
  return "/report?" + params + "#report-rounds";
}

// 明日按本地自然日计算。夏令时变化时不把 24 小时误当成一天。
export function practiceDay(note: Pick<PracticeNote, "createdAt">, today: Date): string {
  // 编辑草稿只更新 updatedAt，移出再加入计划才会重设计时起点。
  const target = new Date(note.createdAt);
  target.setDate(target.getDate() + 1);
  target.setHours(0, 0, 0, 0);
  const local = new Date(today);
  local.setHours(0, 0, 0, 0);
  return target <= local ? "今天复练" : "明日复练";
}

export function noteEdit(
  source: NoteSource, existing: PracticeNote | undefined, action: "save" | "plan" | "erase" | "clear", draft: string,
): NoteInput {
  const { sessionId, utteranceId, criterionCode } = source;
  const prior = existing && sameSource(existing, source) ? existing : undefined;
  return {
    sessionId, utteranceId, criterionCode,
    expectedUpdatedAt: prior?.updatedAt ?? null,
    // 加入计划不等于同意保存正在编辑的文字。
    draft: action === "save" ? draft : action === "plan" ? prior?.draft ?? null : null,
    planned: action === "plan" ? !prior?.planned : action === "clear" ? false : prior?.planned ?? false,
  };
}
