import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import * as React from "react";
import { behaviorFixture } from "./behavior-fixture.mjs";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const { noteEdit, noteLink, practiceDay } = createSourceLoader()("lib/practice-notes");
const { matchReportPracticeGoals } = createSourceLoader()("lib/training-home");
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

class MockApiError extends Error {
  constructor(status) {
    super("status-" + status);
    this.status = status;
  }
}

test("PracticeNotebook 共享单次读取、不泄露草稿正文、保留完成复练后草稿并处理 412 冲突", async () => {
  const { note: fixtureNote } = behaviorFixture();
  const savedInputs = [];
  let asyncCalls = 0;
  let saveError = null;
  let reloadCount = 0;
  const driver = createPageDriver();
  const principal = { id: "owner", kind: "account" };
  const resource = {
    data: { items: [fixtureNote], today: new Date("2026-01-03T13:00:00Z") },
    loading: false,
    error: null,
    reload() { reloadCount++; },
  };
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/api/client": {
      ApiError: MockApiError,
      canManageModelConnection: () => true,
      api: {
        listPracticeNotes: async () => ({ items: [fixtureNote] }),
        savePracticeNote: async (input) => {
          savedInputs.push(input);
          if (saveError) throw saveError;
        },
      },
    },
    "@/lib/settings": { useSettings: () => ({ mode: "live" }) },
    "@/stores/auth": { useAuth: () => ({ principal }), auth: { getPrincipal: () => principal } },
    "@/hooks/useAsyncResource": { useAsyncResource: () => { asyncCalls++; return resource; } },
    "next/link": ({ children, ...rest }) => React.createElement("a", rest, children),
  } });

  const { PracticeNotebook, usePracticeNotes } = load("components/domain/PracticeNotes.tsx");
  let tree;
  function SharedHost({ featuredCompareKey = null }) {
    const notes = usePracticeNotes("owner");
    return React.createElement(PracticeNotebook, { owner: "owner", notes, featuredCompareKey });
  }
  const render = (featuredCompareKey = null) => {
    tree = driver.render(() => React.createElement(SharedHost, { featuredCompareKey }));
  };
  render(noteLink(fixtureNote));
  assert.equal(asyncCalls, 1, "共享读取下仅调用一次 useAsyncResource");
  assert.doesNotMatch(JSON.stringify(tree), /private-local-draft/, "首屏列表与属性绝不出现草稿正文");
  const buttons = () => findNodes(tree, n => n.type === "button");
  const links = () => findNodes(tree, n => n.type === "a");
  assert.equal(buttons().some(b => textContent(b).includes("对照换题原话")), false, "顶部主操作已展示对照时不重复渲染");
  assert.equal(links().some(a => String(a.props.className).includes("bg-primary text-on-primary")), false, "列表内不抢占主按钮样式");

  // 完成复练仅移出计划，保留草稿
  buttons().find(b => textContent(b) === "完成复练").props.onClick({});
  await nextTurn();
  render(noteLink(fixtureNote));
  assert.equal(savedInputs.length, 1);
  assert.equal(savedInputs[0].planned, false);
  assert.equal(savedInputs[0].draft, "private-local-draft");
  assert.match(textContent(tree), /已完成复练.*保留/);
  assert.equal(reloadCount, 1);

  // 412 版本冲突提示重新读取，不泄露内部错误
  saveError = new MockApiError(412);
  buttons().find(b => textContent(b) === "完成复练").props.onClick({});
  await nextTurn();
  render(noteLink(fixtureNote));
  assert.match(textContent(tree), /本机记录已变化或过期/);
  assert.doesNotMatch(textContent(tree), /status-412|private-local-draft/);
  assert.ok(buttons().find(b => textContent(b) === "重新读取"));

  principal.id = "different-user";
  render();
  assert.deepEqual(tree, [], "当前账号不应展示旧账号提供的计划与链接");
});

test("NoteEditor 保持原调用兼容，仅在主动预览确认后才展示草稿正文", () => {
  const { note: fixtureNote } = behaviorFixture();
  const driver = createPageDriver();
  let principal = { id: "owner", kind: "account" };
  let mode = "live";
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/api/client": { ApiError: MockApiError, canManageModelConnection: () => true, api: {} },
    "@/lib/settings": { useSettings: () => ({ mode }) },
    "@/stores/auth": { useAuth: () => ({ principal }), auth: { getPrincipal: () => principal } },
    "@/hooks/useAsyncResource": {
      useAsyncResource: () => ({
        data: { items: [fixtureNote], today: new Date("2026-01-03T13:00:00Z") },
        loading: false, error: null, reload() {},
      }),
    },
    "next/link": ({ children, ...rest }) => React.createElement("a", rest, children),
  } });
  const { NoteEditor } = load("components/domain/PracticeNotes.tsx");
  const props = {
    source: { sessionId: fixtureNote.sessionId, utteranceId: fixtureNote.utteranceId, criterionCode: fixtureNote.criterionCode },
    draft: "新改写内容",
    over: false,
    onRestore() {},
  };
  let tree = driver.render(() => React.createElement(NoteEditor, props));
  assert.doesNotMatch(JSON.stringify(tree), /private-local-draft/);
  findNodes(tree, n => n.type === "button" && textContent(n) === "本机草稿与复练")[0].props.onClick({});
  tree = driver.render(() => React.createElement(NoteEditor, props));
  assert.doesNotMatch(JSON.stringify(tree), /private-local-draft/, "展开编辑区未点预览前不渲染草稿正文");
  props.draft = "\u200b";
  tree = driver.render(() => React.createElement(NoteEditor, props));
  assert.equal(findNodes(tree, n => n.type === "button" && textContent(n) === "更新本机草稿")[0].props.disabled, true);
  props.draft = "新改写内容";
  tree = driver.render(() => React.createElement(NoteEditor, props));
  for (const action of ["更新本机草稿", "删除本机草稿"]) {
    findNodes(tree, n => n.type === "button" && textContent(n) === action)[0].props.onClick({});
    tree = driver.render(() => React.createElement(NoteEditor, props));
    assert.doesNotMatch(JSON.stringify(tree), /private-local-draft/, action + "不能替代主动预览");
  }
  findNodes(tree, n => n.type === "button" && textContent(n) === "预览并恢复")[0].props.onClick({});
  tree = driver.render(() => React.createElement(NoteEditor, props));
  assert.match(textContent(tree), /private-local-draft/, "显式点击预览并恢复后才展示正文");
  fixtureNote.draft = "refreshed-private-draft";
  fixtureNote.updatedAt = "2026-01-03T11:00:00Z";
  tree = driver.render(() => React.createElement(NoteEditor, props));
  assert.doesNotMatch(textContent(tree), /refreshed-private-draft|确认恢复/, "自动刷新后不能沿用上一版预览");
  principal = { id: "another-owner", kind: "account" };
  tree = driver.render(() => React.createElement(NoteEditor, props));
  assert.doesNotMatch(textContent(tree), /预览并恢复/, "切换账号后须重新展开");

  // 非本机/模拟模式隐藏
  mode = "mock";
  tree = driver.render(() => React.createElement(NoteEditor, props));
  assert.deepEqual(tree, []);
});

test("matchReportPracticeGoals 精确按场次与换题匹配有效计划，排除同题、旧场次、保留卷、草稿与过期记录并剥离草稿正文", () => {
  const { note: valid } = behaviorFixture();
  const today = new Date("2026-01-03T13:00:00Z");
  const items = [
    valid,
    { ...valid, sessionId: "same-scenario", scenarioStableKey: "p04", comparisonScenarioKey: "p04" },
    { ...valid, sessionId: "reserved-target", comparisonScenarioKey: "c01" },
    { ...valid, sessionId: "draft-only", planned: false },
    { ...valid, sessionId: "expired", expiresAt: "2026-01-01T00:00:00Z" },
    { ...valid, sessionId: "other-session", comparisonSessionId: "another" },
    { ...valid, sessionId: "next-only", comparisonSessionId: undefined, comparisonScenarioKey: undefined, nextScenarioKey: "p04" },
  ];
  const matched = matchReportPracticeGoals(items, "later", "P04", today);
  assert.equal(matched.length, 1);
  assert.equal(matched[0].sessionId, "original");
  assert.equal(matched[0].criterionCode, "D6.3");
  assert.equal(matched[0].dayLabel, "今天复练");
  assert.equal("draft" in matched[0], false, "返回结构彻底剥离草稿字段");

  assert.deepEqual(matchReportPracticeGoals(items, "original", "c01", today), []);
  assert.deepEqual(matchReportPracticeGoals(items, "later", "c01", today), []);
  assert.deepEqual(matchReportPracticeGoals(items, "earlier", "p04", today), []);
});

test("含空格的保留卷和同题配对不能绕过报告核对", () => {
  const { note } = behaviorFixture();
  const today = new Date("2026-01-03T13:00:00Z");
  for (const key of ["I01", "p04"]) {
    const changed = { ...note, scenarioStableKey: "p04", comparisonScenarioKey: " " + key + " " };
    assert.deepEqual(matchReportPracticeGoals([changed], "later", key, today), []);
  }
});

test("换题报告可直接对照原话，核对目标不自动读取任何一场原文，内层 Escape 只收起对照", async () => {
  const fixture = behaviorFixture();
  const principal = { id: "owner", kind: "account" };
  const driver = createPageDriver();
  const reads = [];
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/stores/auth": { useAuth: () => ({ principal }), auth: { getPrincipal: () => principal } },
    "@/lib/settings": { useSettings: () => ({ mode: "live" }) },
    "@/api/client": { canManageModelConnection: () => true, api: {
      listPracticeNotes: async () => ({ items: [fixture.note] }),
      session: async (key, access) => { reads.push([key, access.expectedPrincipal]); return fixture[key].session; },
      report: async key => fixture[key].report,
      turn: async (key, id) => fixture[key].details.find(turn => turn.turnId === id),
    } },
    "next/link": ({ children, ...rest }) => React.createElement("a", rest, children),
  } });
  const { ReportPracticeGoal } = load("components/domain/ReportPracticeGoal.tsx");
  const render = () => driver.render(() => React.createElement(ReportPracticeGoal, { sessionId: "later", scenarioStableKey: "p04" }));
  const button = label => findNodes(render(), n => n.type === "button" && textContent(n) === label)[0];
  button("核对本次复练目标").props.onClick({});
  await nextTurn();
  assert.deepEqual(reads, []);
  const compare = button("对照换题原话 · P04");
  assert.ok(compare, "留在报告就能展开两场原话");
  compare.props.onClick({});
  await nextTurn();
  assert.deepEqual(reads, [["original", "owner"], ["later", "owner"]]);
  assert.match(textContent(render()), /我稍后跟进.*我会核对验收单，明早同步/s);
  assert.doesNotMatch(JSON.stringify(render()), /private-local-draft|未选中的第一轮/);
  const [outer, inner] = findNodes(render(), n => n.type === "div" && n.props.onKeyDown);
  const event = { key: "Escape", nativeEvent: {}, preventDefault() { this.defaultPrevented = true; } };
  inner.props.onKeyDown(event);
  outer.props.onKeyDown(event);
  assert.ok(button("对照换题原话 · P04"));
  assert.doesNotMatch(textContent(render()), /稍后跟进/);
});

test("报告核对持续展开时跨日更新，到 30 天有效期自动隐藏，期间不额外读取", async t => {
  const start = new Date(2026, 11, 31, 23, 59);
  const end = new Date(2027, 0, 30, 23, 59);
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: start.getTime() });
  const previous = globalThis.document;
  globalThis.document = new EventTarget();
  t.after(() => {
    if (previous) globalThis.document = previous;
    else delete globalThis.document;
  });
  const note = {
    ...behaviorFixture().note, createdAt: start.toISOString(), updatedAt: start.toISOString(), expiresAt: end.toISOString(),
  };
  const driver = createPageDriver();
  let reads = 0;
  const effects = [];
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks, useEffect: effect => effects.push(effect) },
    "@/api/client": { canManageModelConnection: () => true, api: {
      listPracticeNotes: async () => { reads++; return { items: [note] }; },
    } },
    "@/stores/auth": { useAuth: () => ({ principal: { id: "owner", kind: "account" } }), auth: { getPrincipal: () => ({ id: "owner", kind: "account" }) } },
    "@/lib/settings": { useSettings: () => ({ mode: "live" }) },
    "@/components/domain/PracticeNotes": { useLocalOwner: () => "owner" },
    "next/link": ({ children, ...rest }) => React.createElement("a", rest, children),
  } });
  const { ReportPracticeGoal } = load("components/domain/ReportPracticeGoal.tsx");
  const render = () => {
    effects.length = 0;
    return driver.render(() => React.createElement(ReportPracticeGoal, { sessionId: "later", scenarioStableKey: "p04" }));
  };
  findNodes(render(), n => n.type === "button")[0].props.onClick({});
  await nextTurn();
  assert.match(textContent(render()), /明日复练/);
  const clean = effects.map(run => run());
  t.mock.timers.tick(61_000);
  assert.match(textContent(render()), /今天复练/);
  clean.forEach(dispose => dispose?.());
  const finish = effects.map(run => run());
  t.mock.timers.tick(2_147_483_647);
  t.mock.timers.tick(end.getTime() - Date.now() + 100);
  assert.doesNotMatch(textContent(render()), /D6\.3/);
  assert.equal(reads, 1);
  finish.forEach(dispose => dispose?.());
});

test("ReportPracticeGoal 仅对合格本机账号展示，点击后按需读取、不漏草稿、不自动完成计划且切换账号场次清空", async () => {
  const { note: fixtureNote } = behaviorFixture();
  let principal = { id: "owner", kind: "account" };
  let mode = "live";
  let local = true;
  let calls = [];
  let shouldFail = false;
  let responseItems = [fixtureNote];
  let resolveDeferred = null;

  const driver = createPageDriver();
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/api/client": {
      canManageModelConnection: () => local,
      api: {
        listPracticeNotes: (expectedOwner, signal) => {
          calls.push({ expectedOwner, aborted: signal?.aborted });
          if (shouldFail) return Promise.reject(new Error("secret-backend-error"));
          if (resolveDeferred === "defer") {
            return new Promise(resolve => {
              resolveDeferred = () => resolve({ items: responseItems });
            });
          }
          return Promise.resolve({ items: responseItems });
        },
        savePracticeNote: () => { throw new Error("禁止自动写入或完成计划"); },
        session: () => { throw new Error("禁止拉取另一场会话"); },
        report: () => { throw new Error("禁止拉取另一份报告"); },
        turn: () => { throw new Error("禁止拉取另一场轮次"); },
      },
    },
    "@/lib/settings": { useSettings: () => ({ mode }) },
    "@/stores/auth": { useAuth: () => ({ principal }), auth: { getPrincipal: () => principal } },
    "next/link": ({ children, ...rest }) => React.createElement("a", rest, children),
  } });

  const { ReportPracticeGoal } = load("components/domain/ReportPracticeGoal.tsx");
  let props = { sessionId: "later", scenarioStableKey: "p04" };
  let tree;
  const render = () => { tree = driver.render(() => React.createElement(ReportPracticeGoal, props)); };

  // 未登录、访客、mock、非本机均不显示且不发请求
  for (const setup of [
    () => { principal = null; },
    () => { principal = { id: "g", kind: "guest" }; },
    () => { principal = { id: "owner", kind: "account" }; mode = "mock"; },
    () => { mode = "live"; local = false; },
  ]) {
    setup();
    render();
    assert.deepEqual(tree, []);
  }
  assert.equal(calls.length, 0);

  // 合格本机账号初始仅显示按钮，0 请求
  principal = { id: "owner", kind: "account" };
  mode = "live";
  local = true;
  render();
  assert.equal(calls.length, 0);
  const findBtn = label => findNodes(tree, n => n.type === "button" && textContent(n) === label)[0];
  assert.equal(findBtn("核对本次复练目标").props["aria-expanded"], false);

  // 点击核对 -> 命中精确计划，不显示草稿正文，提供训练中心对照入口
  findBtn("核对本次复练目标").props.onClick({});
  await nextTurn();
  render();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].expectedOwner, "owner");
  assert.match(textContent(tree), /D6\.3 风险与闭环 · 约定验证、下一次沟通或升级/);
  assert.match(textContent(tree), /说清验证标准、下次同步时间/);
  assert.match(textContent(tree), /不会自动将计划标为已完成/);
  assert.ok(findNodes(tree, n => n.type === "a" && n.props.href === "/home").length >= 1);
  assert.doesNotMatch(JSON.stringify(tree), /private-local-draft/);

  // 切换场次后卸载旧目标，新场次未命中时明确提示暂无对应目标
  props = { sessionId: "unmatched-session", scenarioStableKey: "p04" };
  render();
  assert.equal(findBtn("核对本次复练目标").props["aria-expanded"], false);
  assert.doesNotMatch(textContent(tree), /D6\.3/);
  findBtn("核对本次复练目标").props.onClick({});
  await nextTurn();
  render();
  assert.match(textContent(tree), /暂无对应的有效复练目标/);

  // 读取失败仅影响本区，不暴露内部错误，支持重试恢复
  props = { sessionId: "later", scenarioStableKey: "p04" };
  shouldFail = true;
  render();
  findBtn("核对本次复练目标").props.onClick({});
  await nextTurn();
  render();
  assert.match(textContent(tree), /暂时无法读取本机复练目标/);
  assert.doesNotMatch(textContent(tree), /secret-backend-error/);
  shouldFail = false;
  findBtn("重试").props.onClick({});
  await nextTurn();
  render();
  assert.match(textContent(tree), /D6\.3 风险与闭环/);

  // 键盘 Escape 收起核对结果
  const container = findNodes(tree, n => n.type === "div" && typeof n.props.onKeyDown === "function")[0];
  let escaped = false;
  container.props.onKeyDown({ key: "Escape", preventDefault() { escaped = true; } });
  render();
  assert.equal(escaped, true);
  assert.equal(findBtn("核对本次复练目标").props["aria-expanded"], false);

  // 在途请求期间切换账号，迟到回执不显示
  props = { sessionId: "later", scenarioStableKey: "p04" };
  resolveDeferred = "defer";
  principal = { id: "owner", kind: "account" };
  render();
  findBtn("核对本次复练目标").props.onClick({});
  render();
  const finishLate = resolveDeferred;
  principal = { id: "other", kind: "account" };
  render();
  finishLate();
  await nextTurn();
  render();
  assert.equal(findBtn("核对本次复练目标").props["aria-expanded"], false);
  assert.doesNotMatch(textContent(tree), /D6\.3/);
});
