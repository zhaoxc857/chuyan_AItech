import test from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import * as React from "react";
import { createPageDriver, textContent } from "./page-driver.mjs";
import { renderToStaticMarkup } from "react-dom/server";
import { behaviorFixture } from "./behavior-fixture.mjs";
import { createSourceLoader } from "./load-source.mjs";

const {
  loadTrainingSessions,
  trainingActivity,
  nextFocus,
  sortPracticePlans,
  selectHomeAction,
  validNextScenarioKey,
} = createSourceLoader()("lib/training-home.ts");

const now = new Date(2026, 0, 3, 13, 0);
const when = (day, hour = 12, minute = 0) => new Date(2026, 0, 3 + day, hour, minute).toISOString();
const session = (sessionId, state, day, hasReport = state === "REPORT_READY") => ({
  sessionId, state, hasReport, scenarioStableKey: "i03", scenarioTitle: "练习 " + sessionId,
  createdAt: when(-9), updatedAt: when(day), revision: 1,
});
const point = (sessionId, day, extra = {}) => ({
  sessionId, measuredAt: when(day), overallScore: 76.3, quality: "complete", dimensionScores: { D1: 74 }, ...extra,
});
const group = (seriesId, assessmentMode, ...points) => ({
  seriesId, assessmentMode, points, comparisonGroup: "同名组", scenarioStableKey: "i03",
});
const progress = (series = [], recommendations = [], incomparable = []) => ({
  series, recommendations, incomparable, baseline: null, notice: "",
});

test("训练中心只请求一次最近会话摘要，不翻阅完整历史", async () => {
  const requests = [];
  const result = await loadTrainingSessions(async query => {
    requests.push(query);
    return { items: [session("f", "OPEN", -4), session("g", "REPORT_READY", -1),
      session("p", "SCORE_FAILED", -2)], nextCursor: null };
  });
  assert.equal(requests.length, 1);
  assert.equal(requests[0].view, "training");
  assert.equal(result.active.sessionId, "f");
  assert.equal(result.pending.sessionId, "p");
  assert.equal(result.report.sessionId, "g");
});

test("旧服务未提供摘要时遍历分页，按更新时间选择可继续的会话和确实可读的报告", async () => {
  const pages = [
    { items: [session("a", "OPEN", -8), session("b", "REPORT_READY", -9), session("c", "SUBMITTED", 0)], nextCursor: "more" },
    { items: [
      session("d", "REPORT_READY", 0, false), session("e", "ABANDONED", 0), session("a", "DELETING", -7),
      session("f", "OPEN", -2), session("g", "REPORT_READY", -1), session("h", "OPEN", -3),
    ], nextCursor: null },
  ];
  const result = await loadTrainingSessions(async query => {
    assert.equal(query.limit, 100);
    if (query.cursor) assert.equal(query.view, undefined);
    return pages[query.cursor === "more" ? 1 : 0];
  });
  assert.equal(result.active.sessionId, "f");
  assert.equal(result.report.sessionId, "g");
  assert.equal(result.partial, false);
});

test("重复游标和翻页中断都标明仅部分可用，首屏失败交给页面提供重试", async () => {
  for (const fail of [true, false]) {
    let count = 0;
    const result = await loadTrainingSessions(async ({ cursor }) => {
      count++;
      assert.ok(count <= 2);
      if (cursor && fail) throw new Error("offline");
      return { items: [session("s", "SCORE_FAILED", -1)], nextCursor: "same" };
    });
    assert.equal(count, 2);
    assert.equal(result.partial, true);
    assert.equal(result.active, undefined);
    assert.equal(result.pending.sessionId, "s");
  }
  await assert.rejects(loadTrainingSessions(async () => { throw new Error("offline"); }), /offline/);
});

test("近七天按本地日期跨年、含今天和第七天零点，按会话去重，外部与模拟分开累计", () => {
  const { days, external, simulated } = trainingActivity(progress([
    group("v1", "external", point("a", -6, { measuredAt: when(-6, 0) }), point("b", -7, { measuredAt: when(-7, 23, 59) })),
    group("v2", "external", point("a", -6), point("c", 0), point("d", 0), point("after", 0, { measuredAt: when(0, 13, 1) })),
    group("v3", "simulated", point("e", 0), point("f", -2)),
  ]), now);
  assert.equal(days.length, 7);
  assert.deepEqual(days.map(day => day.external), [1, 0, 0, 0, 0, 0, 2]);
  assert.deepEqual(days.map(day => day.simulated), [0, 0, 0, 0, 1, 0, 1]);
  assert.deepEqual(external, { count: 3, days: 2 });
  assert.deepEqual(simulated, { count: 2, days: 2 });
});

test("不可比、来源不明、质量不全或损坏的记录不计数，真实零分仍是一次练习", () => {
  const { external, simulated } = trainingActivity(progress([
    group("v1", "external", point("fallback", 0), point("missing", 0, { overallScore: null }),
      point("bad", 0, { overallScore: Infinity }), point("partial", 0, { quality: "partial" }),
      point("broken", 0, { measuredAt: "unknown" }), point("zero", 0, { overallScore: 0 })),
    group("v2", undefined, point("legacy", 0)),
    group("v3", "simulated", point("demo", 0, { quality: "insufficient" })),
  ], [], [{ sessionId: "fallback", reason: "script_fallback_affected" }]), now);
  assert.deepEqual(external, { count: 1, days: 1 });
  assert.deepEqual(simulated, { count: 0, days: 0 });
});

const rec = { status: "available", dimensionCode: "D2", criterionCode: "D2.1", scenarioStableKeys: ["c03"], reason: "历次平均维度分 78.4/100" };
const past = { measuredAt: "2001-01-01T10:30:00Z" };
const demo = group("demo", "simulated", point("mock", -9, past));
test("专项只采用服务端已有建议，明确模拟来源，未观察到和无薄弱项均不虚构短板，且排除保留卷推荐", () => {
  const missing = { ...rec, status: "need_measurement" };
  assert.equal(nextFocus(progress([demo], [missing])), null);
  assert.equal(nextFocus(progress([demo])), null);
  assert.equal(nextFocus(progress([], [rec])), null);
  const focus = nextFocus(progress([demo], [missing, rec]));
  assert.equal(focus.mode, "simulated");
  assert.equal(focus.href, "/catalog?dimension=D2");
  assert.match(focus.label, /理解需求/);
  assert.match(focus.action, /复述/);
  const reservedOnly = nextFocus(progress([demo], [{ ...rec, scenarioStableKeys: ["i01", "C01", "i02", "p01"] }]));
  assert.equal(reservedOnly.scenarioHref, null);
  assert.equal(reservedOnly.href, "/catalog?dimension=D2");
});

test("有历次外部评审时只标注外部建议，个人基线缺失的旧数据也不会被伪装成外部评审", () => {
  const external = group("v1", "external", point("external", 0, past));
  assert.equal(nextFocus(progress([demo, external], [rec])).mode, "external");
  assert.equal(nextFocus(progress([group("legacy", undefined, point("old", 0, past))], [rec])), null);
  const inconsistent = { ...progress([demo], [rec]), baseline: { sessionId: "unknown" } };
  assert.equal(nextFocus(inconsistent), null);
});

const ready = data => ({ data, loading: false, error: null, reload() {} });
const failed = { ...ready(null), error: new Error("private details") };
const loading = { ...ready(null), loading: true };
const recent = { active: session("x&y", "OPEN", -1), report: session("mock", "REPORT_READY", -1), partial: false };
const localAccount = { id: "owner", kind: "account" };
const { note } = behaviorFixture();
const { comparisonScenarioKey: _cs, comparisonSessionId: _ci, ...planBase } = note;
const plan = { ...planBase };
const notes = (...items) => ready({ items, today: now });
const externalProgress = progress([group("v1", "external", point("external", -1, past))], [rec]);
const recommended = ready(externalProgress);

function makePlan(overrides = {}) {
  return {
    planned: true,
    sessionId: "s-1",
    scenarioStableKey: "c01",
    utteranceId: "answer-01",
    criterionCode: "D6.3",
    draft: "private-local-draft",
    createdAt: when(-1, 10),
    updatedAt: when(-1, 10),
    expiresAt: when(20, 10),
    nextScenarioKey: "p04",
    ...overrides,
  };
}

test("损坏的本机记录不能中断训练中心、显示空草稿或压过可用计划", () => {
  const invalid = [
    makePlan({ scenarioStableKey: 42 }), makePlan({ sessionId: {} }),
    makePlan({ planned: false, draft: null }), makePlan({ utteranceId: "answer-00" }),
  ];
  const valid = makePlan({ comparisonScenarioKey: " I01 ", comparisonSessionId: "later" });
  assert.deepEqual(sortPracticePlans([...invalid, valid], now), [valid]);
  const html = renderHome(ready({ partial: false }), recommended, localAccount, notes(...invalid, valid));
  assert.doesNotMatch(html, /对照换题原话|本机草稿|ANSWER-00/);
  assert.match(html, /换题练习 · P04/);
});

test("多计划无副作用稳定排序：今日优先于明日、组内配对优先、创建时间升序、场次/发言/指标兜底", () => {
  const todayMatchedOld = makePlan({
    sessionId: "s-b", utteranceId: "answer-02", criterionCode: "D6.3",
    createdAt: when(-2, 9), comparisonSessionId: "cmp-1", comparisonScenarioKey: "p04",
  });
  const todayMatchedNew = makePlan({
    sessionId: "s-a", utteranceId: "answer-01", criterionCode: "D1.1",
    createdAt: when(-1, 8), comparisonSessionId: "cmp-2", comparisonScenarioKey: "p04",
  });
  const todayUnmatchedA = makePlan({
    sessionId: "s-a", utteranceId: "answer-01", criterionCode: "D1.1",
    createdAt: when(-1, 9), updatedAt: when(0, 12), // 隔日编辑草稿不重置计划日
  });
  const todayUnmatchedB = makePlan({
    sessionId: "s-a", utteranceId: "answer-01", criterionCode: "D2.1",
    createdAt: when(-1, 9),
  });
  const todayUnmatchedC = makePlan({
    sessionId: "s-a", utteranceId: "answer-02", criterionCode: "D1.1",
    createdAt: when(-1, 9),
  });
  const todayUnmatchedD = makePlan({
    sessionId: "s-b", utteranceId: "answer-01", criterionCode: "D1.1",
    createdAt: when(-1, 9),
  });
  const tomorrowMatched = makePlan({
    sessionId: "s-0", utteranceId: "answer-01", criterionCode: "D1.1",
    createdAt: when(0, 8), comparisonSessionId: "cmp-3", comparisonScenarioKey: "p04",
  });
  const tomorrowUnmatched = makePlan({
    sessionId: "s-0", utteranceId: "answer-02", criterionCode: "D1.1",
    createdAt: when(0, 9),
  });
  const invalidItems = [
    makePlan({ sessionId: "draft-only", planned: false }),
    makePlan({ sessionId: "expired", expiresAt: when(-1, 0) }),
    makePlan({ sessionId: "bad-code", criterionCode: "D9.9" }),
    makePlan({ sessionId: "bad-utt", utteranceId: "turn-1" }),
  ];

  const input = [
    tomorrowUnmatched, todayUnmatchedD, tomorrowMatched, todayUnmatchedC,
    ...invalidItems, todayUnmatchedB, todayMatchedNew, todayUnmatchedA, todayMatchedOld,
  ];
  const snapshot = [...input];
  const sorted = sortPracticePlans(input, now);
  assert.deepEqual(input, snapshot, "排序不得修改原数组");
  assert.deepEqual(
    sorted.map(item => `${item.sessionId}/${item.utteranceId}/${item.criterionCode}`),
    [
      "s-b/answer-02/D6.3",
      "s-a/answer-01/D1.1",
      "s-a/answer-01/D1.1",
      "s-a/answer-01/D2.1",
      "s-a/answer-02/D1.1",
      "s-b/answer-01/D1.1",
      "s-0/answer-01/D1.1",
      "s-0/answer-02/D1.1",
    ],
  );
  // 即使明日计划已有配对，今日未配对计划也优先于明日计划
  const todayVsTomorrow = sortPracticePlans([tomorrowMatched, todayUnmatchedA], now);
  assert.equal(todayVsTomorrow[0].sessionId, todayUnmatchedA.sessionId);
});

test("五级主操作选择覆盖加载、部分失败、保留卷排除、省略推荐题与首次使用", () => {
  const nb = (resource, enabled = true) => ({ ...resource, enabled });

  // 1. OPEN 优先
  const p1 = selectHomeAction({
    sessions: ready({ ...recent, pending: session("sub", "SUBMITTED", -1) }),
    progress: recommended,
    notebook: nb(notes(note)),
    today: now,
  });
  assert.equal(p1.kind, "resume");
  assert.equal(p1.priority, 1);
  assert.equal(p1.href, "/practice?session=x%26y");

  // 2. PENDING 次之
  const p2 = selectHomeAction({
    sessions: ready({ pending: session("sub/1", "SCORE_FAILED", -1), partial: false }),
    progress: recommended,
    notebook: nb(notes(note)),
    today: now,
  });
  assert.equal(p2.kind, "pending");
  assert.equal(p2.priority, 2);
  assert.equal(p2.href, "/practice?session=sub%2F1");

  // 3a. 计划已配对（即使省略 nextScenarioKey）
  const { nextScenarioKey: _omit, ...matchedWithoutNext } = note;
  const p3a = selectHomeAction({
    sessions: ready({ partial: false }),
    progress: recommended,
    notebook: nb(notes(matchedWithoutNext)),
    today: now,
  });
  assert.equal(p3a.kind, "plan");
  assert.equal(p3a.mode, "compare");
  assert.equal(p3a.dayLabel, "今天复练");

  // 3b. 计划未配对，保留卷或同题推荐无效时回退 noteLink
  for (const badNext of [undefined, "", "i01", "C01", "i02", "p01"]) {
    const item = makePlan({ scenarioStableKey: "c01", nextScenarioKey: badNext });
    assert.equal(validNextScenarioKey(item), null);
    const act = selectHomeAction({
      sessions: ready({ partial: false }),
      progress: recommended,
      notebook: nb(notes(item)),
      today: now,
    });
    assert.equal(act.kind, "plan");
    assert.equal(act.mode, "review");
    assert.equal(act.href, "/report?session=s-1&utterance=answer-01&criterion=D6.3#report-rounds");
  }
  assert.equal(validNextScenarioKey(makePlan({ scenarioStableKey: "p04", nextScenarioKey: "P04" })), null);

  // 3c. 明日计划标明明日，不显示逾期
  const tomorrowAction = selectHomeAction({
    sessions: ready({ partial: false }),
    progress: recommended,
    notebook: nb(notes(makePlan({ createdAt: when(0, 9), nextScenarioKey: "p04" }))),
    today: now,
  });
  assert.equal(tomorrowAction.kind, "plan");
  assert.equal(tomorrowAction.dayLabel, "明日复练");
  assert.equal(tomorrowAction.mode, "swap");

  // 4. 外部评审专项推荐
  const p4 = selectHomeAction({
    sessions: ready({ partial: false }),
    progress: recommended,
    notebook: nb(notes(makePlan({ planned: false }))),
    today: now,
  });
  assert.equal(p4.kind, "focus");
  assert.equal(p4.priority, 4);
  assert.equal(p4.href, "/scenario?id=c03");

  // 5. 首次使用 vs 模拟建议 vs 仅草稿 vs 部分失败 vs 加载中
  assert.equal(
    selectHomeAction({ sessions: ready({ partial: false }), progress: ready(progress()), notebook: nb(ready(null), false), today: now }).reason,
    "first",
  );
  assert.equal(
    selectHomeAction({ sessions: ready({ partial: false }), progress: ready(progress([demo], [rec])), notebook: nb(ready(null), false), today: now }).reason,
    "demo",
  );
  assert.equal(
    selectHomeAction({ sessions: ready({ partial: false }), progress: ready(progress()), notebook: nb(notes(makePlan({ planned: false }))), today: now }).reason,
    "draft",
  );
  assert.equal(
    selectHomeAction({ sessions: ready({ partial: true }), progress: ready(progress()), notebook: nb(ready(null), false), today: now }).reason,
    "partial",
  );
  assert.equal(
    selectHomeAction({ sessions: failed, progress: ready(progress()), notebook: nb(ready(null), false), today: now }).reason,
    "partial",
  );
  assert.equal(
    selectHomeAction({ sessions: ready({ partial: false }), progress: ready(progress()), notebook: nb(failed), today: now }).reason,
    "partial",
  );
  assert.equal(
    selectHomeAction({ sessions: loading, progress: ready(progress()), notebook: nb(notes(note)), today: now }).kind,
    "loading",
  );
  assert.equal(
    selectHomeAction({ sessions: ready({ partial: false }), progress: ready(progress()), notebook: nb(loading), today: now }).kind,
    "loading",
  );
  assert.equal(
    selectHomeAction({ sessions: ready({ partial: false }), progress: loading, notebook: nb(ready({ items: [], today: now })), today: now }).kind,
    "loading",
  );
});

function renderHome(sessions, growth, principal = { id: "user" }, notebook) {
  const load = createSourceLoader({ mocks: {
    "@/components/shell/AppShell": { AppShell: ({ header, children }) => createElement("main", null, header, children) },
    "@/components/shell/PageHeader": { PageHeader: ({ title }) => createElement("h1", null, title) },
    "@/stores/auth": { useAuth: () => ({ principal }), auth: { getPrincipal: () => principal } },
    "@/api/client": { api: {}, canManageModelConnection: () => true },
    "@/lib/settings": { useSettings: () => ({ mode: "live" }) },
    "@/hooks/useAsyncResource": { useAsyncResource: () => resources.shift() },
    "next/link": ({ children, ...rest }) => createElement("a", rest, children),
  } });
  const resources = [sessions, growth, ...(notebook ? [notebook] : [])];
  const html = renderToStaticMarkup(createElement(load("app/home/page.tsx").default));
  if (principal) assert.equal(resources.length, 0, "每个数据源只读取一次，符合条件的本机账号共用一次计划读取");
  else assert.equal(resources.length, 2, "未登录时不发起任何数据读取");
  return html;
}

function primaryAction(html) {
  const buttons = html.match(/<(?:a|button)\b[^>]*class="[^"]*\bbg-primary text-on-primary\b[^"]*"[^>]*>.*?<\/(?:a|button)>/g) ?? [];
  assert.equal(buttons.length, 1, "只突出当前最优先的操作");
  return buttons[0];
}

test("同 ID 切换账号类型、服务地址或模式时不复用上个训练中心的会话", () => {
  const driver = createPageDriver();
  const principal = { id: "same-id", kind: "guest" };
  const settings = { mode: "live", apiBaseUrl: "/api/v1" };
  let calls = 0;
  let active;
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/components/shell/AppShell": { AppShell: ({ children }) => children },
    "@/components/shell/PageHeader": { PageHeader: () => null },
    "@/stores/auth": { useAuth: () => ({ principal }) },
    "@/api/client": { api: {}, canManageModelConnection: () => false },
    "@/lib/settings": { useSettings: () => settings },
    "@/hooks/useAsyncResource": { useAsyncResource: () => {
      const next = calls++ % 2 ? ready(progress()) : ready({ active, partial: false });
      return driver.hooks.useState(next)[0];
    } },
    "next/link": ({ children, ...rest }) => createElement("a", rest, children),
  } });
  const Page = load("app/home/page.tsx").default;
  for (const [name, change] of [
    ["访客场次", () => {}],
    ["正式场次", () => { principal.kind = "account"; }],
    ["另一服务", () => { settings.apiBaseUrl = "/other"; }],
    ["离线演示", () => { settings.mode = "mock"; }],
  ]) {
    change();
    active = session(name, "OPEN", -1);
    assert.ok(textContent(driver.render(Page)).includes(name), name);
  }
});

test("无复练计划时训练中心跨午夜也会刷新七日统计，不重发请求", t => {
  t.mock.timers.enable({ apis: ["Date", "setTimeout"], now: new Date(2026, 0, 3, 23, 59).getTime() });
  const previous = globalThis.document;
  globalThis.document = new EventTarget();
  t.after(() => {
    if (previous) globalThis.document = previous;
    else delete globalThis.document;
  });
  const effects = [];
  const driver = createPageDriver();
  const growth = ready(progress([group("v1", "external", point("earliest", -6))]));
  const resources = [ready({ partial: false }), growth];
  let calls = 0;
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks, useEffect: effect => effects.push(effect) },
    "@/components/shell/AppShell": { AppShell: ({ children }) => children },
    "@/components/shell/PageHeader": { PageHeader: () => null },
    "@/stores/auth": { useAuth: () => ({ principal: { id: "guest", kind: "guest" } }) },
    "@/api/client": { api: {}, canManageModelConnection: () => false },
    "@/lib/settings": { useSettings: () => ({ mode: "live" }) },
    "@/hooks/useAsyncResource": { useAsyncResource: () => resources[calls++ % 2] },
    "next/link": ({ children, ...rest }) => createElement("a", rest, children),
  } });
  const Page = load("app/home/page.tsx").default;
  assert.match(textContent(driver.render(Page)), /外部评审1 次/);
  const clean = effects.map(run => run());
  assert.ok(clean.some(dispose => typeof dispose === "function"), "应注册日期刷新");
  t.mock.timers.tick(61000);
  assert.match(textContent(driver.render(Page)), /外部评审0 次/);
  clean.forEach(dispose => dispose?.());
});

test("优先续练、再处理评分，保存的目标与专项仍可从统计前进入", () => {
  const pending = session("submitted", "SUBMITTED", -1);
  for (const [data, target] of [
    [{ ...recent, pending }, "/practice?session=x%26y"],
    [{ pending }, "/practice?session=submitted"],
    [{}, "/scenario?id=p04"],
  ]) {
    const html = renderHome(ready(data), recommended, localAccount, notes(plan));
    assert.ok(primaryAction(html).includes('href="' + target + '"'), target);
    assert.ok(html.includes('href="/scenario?id=c03"'));
    assert.ok(html.includes('href="/scenario?id=p04"'));
    if (data.pending) assert.ok(html.includes('href="/practice?session=submitted"'));
    assert.match(html.split("近 7 天")[0], /约定验证、下一次沟通或升级/);
    assert.doesNotMatch(html, /private-local-draft|我稍后跟进|核对验收单/);
  }
});

test("同目标已换题时优先核对原话，无配对和省略推荐题时仍能回到自己的原话，明日计划不显示逾期", () => {
  const matched = renderHome(ready({}), recommended, localAccount, notes(note));
  assert.match(primaryAction(matched), /对照换题原话/);
  assert.equal(matched.match(/对照换题原话/g)?.length, 1);
  assert.match(matched, /aria-expanded="false"/);
  assert.doesNotMatch(matched, /private-local-draft|我稍后跟进|核对验收单/);

  const { nextScenarioKey: _omit, ...noNext } = plan;
  const noTarget = renderHome(ready({}), recommended, localAccount, notes(noNext));
  assert.match(primaryAction(noTarget), /session=original&amp;utterance=answer-02&amp;criterion=D6\.3#report-rounds/);

  const tomorrowPlan = makePlan({ createdAt: when(0, 9), nextScenarioKey: "p04" });
  const tomorrowHtml = renderHome(ready({}), recommended, localAccount, notes(tomorrowPlan));
  assert.match(primaryAction(tomorrowHtml), /href="\/scenario\?id=p04"/);
  assert.match(tomorrowHtml.split("近 7 天")[0], /明日复练/);
  assert.doesNotMatch(tomorrowHtml, /逾期|private-local-draft/);
});

test("未加入计划的草稿不抢占专项，模拟建议只作为次选，首次练习有具体起点", () => {
  const draft = notes({ ...plan, planned: false });
  const focused = renderHome(ready({}), recommended, localAccount, draft);
  assert.match(primaryAction(focused), /scenario\?id=c03/);
  assert.match(focused.split("近 7 天")[0], /复述对方的目标/);
  assert.match(focused, /本机草稿/);
  assert.doesNotMatch(focused, /private-local-draft/);

  const demoOnly = renderHome(ready(recent.report ? { report: recent.report } : {}), ready(progress([demo], [rec])));
  assert.match(primaryAction(demoOnly), /href="\/catalog"/);
  assert.match(demoOnly, /模拟建议/);

  const first = renderHome(ready({ partial: false }), ready(progress()));
  assert.match(primaryAction(first), /href="\/catalog"/);
  assert.match(first.split("近 7 天")[0], /先讲清你做了什么/);
  assert.doesNotMatch(first, /暂无报告|薄弱项|建议暂不可用/);
});

test("本机计划和会话可单独读取，任一侧出错仍能使用另一侧，部分失败不误判首次使用", () => {
  const recordsFailed = renderHome(failed, failed, localAccount, notes(plan));
  assert.match(primaryAction(recordsFailed), /scenario\?id=p04/);
  assert.match(recordsFailed, /重试/);
  assert.doesNotMatch(recordsFailed, /private details|private-local-draft|先讲清你做了什么/);

  const notebookFailed = renderHome(ready(recent), recommended, localAccount, failed);
  assert.match(primaryAction(notebookFailed), /继续练习/);
  assert.match(notebookFailed, /重新读取/);
  assert.doesNotMatch(notebookFailed, /private details/);

  const notebookFailedEmpty = renderHome(ready({ partial: false }), ready(progress()), localAccount, failed);
  assert.match(notebookFailedEmpty, /重新读取/);
  assert.doesNotMatch(notebookFailedEmpty, /先讲清你做了什么|private details/);
});

test("最近报告只有评分状态时不推断未计分原因，允许进入原报告核对", () => {
  const report = { ...session("recent", "REPORT_READY", 0), quality: "insufficient" };
  const html = renderHome(ready({ report, partial: false }), ready(progress()));
  assert.match(html, /暂无维度分/);
  assert.match(html, /href="\/report\?session=recent"/);
  assert.doesNotMatch(html, /作答依据不足|评分分歧|补交/);
});

test("训练中心提供继续、报告、专项和岗位训练入口，模拟评审不显示为真实得分", () => {
  const html = renderHome(ready(recent), ready(progress([demo], [rec])));
  for (const target of ["/practice?session=x%26y", "/report?session=mock", "/career", "/scenario?id=c03", "/catalog?dimension=D2", "/progress", "/history"]) {
    assert.ok(html.includes('href="' + target + '"'), target);
  }
  assert.match(html, /继续练习/);
  assert.match(html, /模拟演示/);
  assert.doesNotMatch(html, /78\.4|76\.3/);
});

test("一侧故障或仍在加载，另一侧入口可用；不显示伪造的零次或敏感报错", () => {
  const partial = renderHome(ready({ ...recent, partial: true }), failed);
  assert.match(partial, /部分记录/);
  assert.match(partial, /继续练习/);
  assert.match(partial, /重试/);
  assert.doesNotMatch(partial, /private details|0 次|最近报告/);
  const failedSessions = renderHome(failed, ready(progress([demo], [rec])));
  assert.match(failedSessions, /理解需求/);
  assert.match(failedSessions, /重试/);
  assert.doesNotMatch(failedSessions, /private details|第一项练习|先讲清你做了什么/);
  const pending = renderHome(loading, ready(progress()));
  assert.match(pending, /正在读取练习/);
  assert.match(pending, /近 7 天/);
  assert.match(pending, /\/career/);
});

test("空记录引导进入任务库；未登录或没有报告时不拼接错误链接", () => {
  const empty = renderHome(ready({ partial: false }), ready(progress()));
  assert.match(empty, /href="\/catalog"/);
  assert.doesNotMatch(empty, /session=|\/catalog\?dimension=|薄弱项/);
  const signedOut = renderHome(ready(recent), ready(progress()), null);
  assert.doesNotMatch(signedOut, /session=|练习 mock/);
});

test("评分中、评分异常或报告尚不可用时，只链接到练习详情查询，绝不承诺可重试或继续作答", async () => {
  for (const [state, label] of [["SUBMITTED", "查看评分进度"], ["SCORE_FAILED", "查看评分失败原因"], ["REPORT_READY", "查看评分状态"]]) {
    const list = await loadTrainingSessions(async () => ({
      items: [session("s/p", state, 0, false)], nextCursor: null,
    }));
    const html = renderHome(ready(list), ready(progress()));
    assert.match(html, /href="\/practice\?session=s%2Fp"/);
    assert.ok(html.includes(label));
    assert.doesNotMatch(html, /\/report\?session=|重新评分|继续练习/);
  }
});

test("近期报告没有可比的评审来源时仍可回看，不声称该报告来自外部或模拟", () => {
  const html = renderHome(ready(recent), ready(progress([], [], [{ sessionId: "mock", reason: "different_provider_profile" }])));
  assert.match(html, /未计入统计/);
  assert.match(html, /href="\/report\?session=mock"/);
  assert.doesNotMatch(html, /来自历次外部评审|模拟建议/);
});
