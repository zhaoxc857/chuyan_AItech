import test from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { createSourceLoader } from "./load-source.mjs";

const { loadTrainingSessions, trainingActivity, nextFocus } = createSourceLoader()("lib/training-home.ts");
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
test("专项只采用服务端已有建议，明确模拟来源，未观察到和无薄弱项均不虚构短板", () => {
  const missing = { ...rec, status: "need_measurement" };
  assert.equal(nextFocus(progress([demo], [missing])), null);
  assert.equal(nextFocus(progress([demo])), null);
  assert.equal(nextFocus(progress([], [rec])), null);
  const focus = nextFocus(progress([demo], [missing, rec]));
  assert.equal(focus.mode, "simulated");
  assert.equal(focus.href, "/catalog?dimension=D2");
  assert.match(focus.label, /理解需求/);
  assert.match(focus.action, /复述/);
});

test("有历次外部评审时只标注外部建议，个人基线缺失的旧数据也不会被伪装成外部评审", () => {
  const external = group("v1", "external", point("external", 0, past));
  assert.equal(nextFocus(progress([demo, external], [rec])).mode, "external");
  assert.equal(nextFocus(progress([group("legacy", undefined, point("old", 0, past))], [rec])), null);
  const inconsistent = { ...progress([demo], [rec]), baseline: { sessionId: "unknown" } };
  assert.equal(nextFocus(inconsistent), null);
});

function renderHome(sessions, growth, principal = { id: "user" }) {
  const load = createSourceLoader({ mocks: {
    "@/components/shell/AppShell": { AppShell: ({ header, children }) => createElement("main", null, header, children) },
    "@/components/shell/PageHeader": { PageHeader: ({ title }) => createElement("h1", null, title) },
    "@/stores/auth": { useAuth: () => ({ principal }) },
    "@/api/client": { api: {} },
    "@/hooks/useAsyncResource": { useAsyncResource: () => resources.shift() },
    "next/link": ({ children, ...rest }) => createElement("a", rest, children),
  } });
  const resources = [sessions, growth];
  return renderToStaticMarkup(createElement(load("app/home/page.tsx").default));
}
const ready = data => ({ data, loading: false, error: null, reload() {} });
const failed = { ...ready(null), error: new Error("private details") };
const loading = { ...ready(null), loading: true };
const recent = { active: session("x&y", "OPEN", -1), report: session("mock", "REPORT_READY", -1), partial: false };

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
  assert.doesNotMatch(failedSessions, /private details|第一项练习/);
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
