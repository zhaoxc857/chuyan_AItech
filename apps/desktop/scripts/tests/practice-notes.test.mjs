import assert from "node:assert/strict";
import test from "node:test";
import { createSourceLoader } from "./load-source.mjs";

const { noteEdit, noteLink, practiceDay } = createSourceLoader()("lib/practice-notes");
const source = { sessionId: "a /b", utteranceId: "answer-03", criterionCode: "D6.3" };
const note = { ...source, draft: "本人保存过的草稿", planned: true, updatedAt: "2026-12-26T08:26:13.333421Z", expiresAt: "private", nextScenarioKey: "p04" };

test("只加目标不保存正在编辑的文字，更新和清除草稿均保留已有计划", () => {
  assert.deepEqual(noteEdit(source, undefined, "plan", "编辑中"), { ...source, expectedUpdatedAt: null, draft: null, planned: true });
  assert.deepEqual(noteEdit(source, note, "plan", "编辑中"), { ...source, expectedUpdatedAt: note.updatedAt, draft: note.draft, planned: false });
  assert.deepEqual(noteEdit(note, note, "save", "新稿"), { ...source, expectedUpdatedAt: note.updatedAt, draft: "新稿", planned: true });
  assert.deepEqual(noteEdit(note, note, "erase", "新稿"), { ...source, expectedUpdatedAt: note.updatedAt, draft: null, planned: true });
  assert.deepEqual(noteEdit(note, note, "clear", ""), { ...source, expectedUpdatedAt: note.updatedAt, draft: null, planned: false });
});
test("不同场次、答句或指标的旧记录均不串入新稿，链接没有草稿和时间", () => {
  for (const k of Object.keys(source)) {
    const next = noteEdit(source, { ...note, [k]: "other" }, "plan", "未保存");
    assert.equal(next.draft, null);
    assert.equal(next.planned, true);
  }
  assert.equal(noteLink(note), "/report?session=a+%2Fb&utterance=answer-03&criterion=D6.3#report-rounds");
});
test("明日复练按自然日跨年，不要求等待完整二十四小时", () => {
  const saved = { createdAt: new Date(2026, 11, 31, 23, 59).toISOString() };
  assert.equal(practiceDay(saved, new Date(2026, 11, 31, 23, 59)), "明日复练");
  assert.equal(practiceDay(saved, new Date(2027, 0, 1)), "今天复练");
  assert.equal(practiceDay(saved, new Date(2027, 0, 7)), "今天复练");
});

test("隔日只编辑草稿不顺延复练，重新加入计划才重新计算", () => {
  const today = new Date(2027, 0, 1, 9);
  const edited = { ...note, createdAt: new Date(2026, 11, 31, 14).toISOString(), updatedAt: today.toISOString() };
  assert.equal(practiceDay(edited, today), "今天复练");
  assert.equal(practiceDay({ ...edited, createdAt: edited.updatedAt }, today), "明日复练");
});
