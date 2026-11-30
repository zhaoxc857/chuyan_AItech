import assert from "node:assert/strict";
import test from "node:test";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

function makeBaseReport(overrides = {}) {
  return {
    schemaVersion: "1.0.0",
    sessionId: "s-weak-1",
    reportId: "r-weak-1",
    releaseId: "rel-c01",
    scenarioStableKey: "c01",
    scenarioTitle: "向客户解释项目延期",
    state: "REPORT_READY",
    quality: "complete",
    overallScore: 68.0,
    overallScoreDisplay: "68.0",
    summary: "合成报告",
    notice: "本报告仅描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。",
    dimensions: [
      { code: "D1", name: "表达结构", status: "observed", score: 85.0, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
      { code: "D4", name: "方案对比", status: "observed", score: 50.0, weight: 1, criteria: ["D4.2"], observedCriteria: 1 },
    ],
    criteria: [
      { code: "D1.1", status: "observed", level: 4, weight: 1, finding: "结构清晰", action: "保持", evidence: [] },
      { code: "D4.2", status: "observed", level: 3, weight: 1, finding: "方案比较不足", action: "补齐对比维度", evidence: [] },
    ],
    coverage: { observedCriteria: 2, boundCriteria: 2 },
    comparisonKey: { providerProfileId: "mock-poc-01", scorerPolicyVersion: "1.0.0" },
    generatedBy: { judgeModelId: "mock", promptVersion: "1.0.0" },
    generatedAt: "2026-11-30T00:00:00Z",
    ...overrides,
  };
}

function setupReportPage({ report, progressResource }) {
  const driver = createPageDriver();
  let idCounter = 0;
  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks, useMemo: (fn) => fn(), useId: () => `select-id-${++idCounter}` },
      "next/navigation": { useSearchParams: () => new URLSearchParams({ session: report.sessionId }) },
      "@/components/shell/AppShell": {
        AppShell: ({ header, children }) => React.createElement("div", null, header, React.createElement("main", null, children)),
      },
      "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
      "@/components/domain/ChartContainer": { ChartContainer: () => null },
      "@/components/domain/charts/DimensionRadar": { DimensionRadar: () => null },
      "@/components/domain/CriterionCard": { CriterionCard: () => null },
      "@/components/ui/Dialog": { Dialog: () => null },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: (_load, deps) => {
          if (deps[0] === "progress") return progressResource;
          if (deps[0] === report.sessionId) return { data: report, loading: false, error: null, reload: () => {} };
          return { data: [], loading: false, error: null, reload: () => {} };
        },
      },
      "@/lib/announcer": { announce: () => {} },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => ({ status: 200, ok: true, json: async () => ({}), header: () => null }) },
    },
  });
  const Page = loadSource("app/report/page.tsx").default;
  const tree = driver.render(Page);
  return {
    tree,
    text: textContent(tree),
    links: findNodes(tree, (n) => n.type === "a"),
    alerts: findNodes(tree, (n) => n.props.role === "alert"),
  };
}

test("report 页：薄弱维度优先推荐非当前任务的专项复练链接且移除禁用占位按钮", () => {
  const view = setupReportPage({
    report: makeBaseReport(),
    progressResource: {
      data: {
        baseline: null,
        series: [],
        incomparable: [],
        notice: "test",
        recommendations: [
          {
            dimensionCode: "D4",
            criterionCode: "D4.2",
            reason: "该维度平均得分 50.0/100",
            scenarioStableKeys: ["c01", "i01", "p01"],
            status: "available",
          },
        ],
      },
      loading: false,
      error: null,
      reload: () => {},
    },
  });
  assert.equal(view.text.includes("专项训练尚未开放"), false);
  assert.equal(view.alerts.length, 0);
  const target = view.links.find((node) => /专项|复练|去练习/.test(textContent(node)));
  assert.ok(target, "应渲染匹配 /专项|复练|去练习/ 的可执行链接");
  assert.equal(target.props.href, "/scenario?id=i01");
});

test("report 页：仅有未观察到维度时引导补做本任务测量", () => {
  const view = setupReportPage({
    report: makeBaseReport({
      dimensions: [
        { code: "D1", name: "表达结构", status: "observed", score: 85.0, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
        { code: "D3", name: "权衡取舍", status: "not_observed", score: null, weight: 1, criteria: ["D3.2"], observedCriteria: 0, notObservedReason: "no_opportunity" },
      ],
      criteria: [
        { code: "D1.1", status: "observed", level: 4, weight: 1, finding: "清晰", action: "保持", evidence: [] },
        { code: "D3.2", status: "not_observed", notObservedReason: "no_opportunity", evidence: [] },
      ],
    }),
    progressResource: {
      data: { baseline: null, series: [], incomparable: [], recommendations: [], notice: "" },
      loading: false,
      error: null,
      reload: () => {},
    },
  });
  const link = view.links.find((node) => textContent(node) === "补做本任务测量");
  assert.ok(link);
  assert.equal(link.props.href, "/scenario?id=c01");
});

test("report 页：全强项报告不渲染薄弱专项引导且不出现误导文案", () => {
  const view = setupReportPage({
    report: makeBaseReport({
      dimensions: [
        { code: "D1", name: "表达结构", status: "observed", score: 90.0, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
      ],
      criteria: [
        { code: "D1.1", status: "observed", level: 5, weight: 1, finding: "优秀", action: "保持", evidence: [] },
      ],
    }),
    progressResource: {
      data: {
        baseline: null,
        series: [],
        incomparable: [],
        notice: "",
        recommendations: [{ dimensionCode: "D1", criterionCode: "D1.1", reason: "暂无薄弱", scenarioStableKeys: [], status: "need_measurement" }],
      },
      loading: false,
      error: null,
      reload: () => {},
    },
  });
  assert.equal(view.links.some((node) => /专项|复练|去练习/.test(textContent(node))), false);
  const allLink = view.links.find((node) => textContent(node) === "查看全部任务");
  assert.ok(allLink);
  assert.equal(allLink.props.href, "/catalog");
});

test("progress 页：专项推荐展示维度/指标与可点击任务及维度筛选链接", () => {
  const driver = createPageDriver();
  const progressPayload = {
    baseline: { sessionId: "s-1", reportId: "r-1", measuredAt: "2026-11-30T00:00:00Z", quality: "complete" },
    series: [],
    incomparable: [{ sessionId: "s-1", scenarioStableKey: "c01", reason: "insufficient_points", detail: "不足2点" }],
    recommendations: [
      {
        dimensionCode: "D4",
        criterionCode: "D4.2",
        reason: "该维度平均得分 50.0/100，可针对练习提升。",
        scenarioStableKeys: ["c01", "i01"],
        status: "available",
      },
    ],
    notice: "口径说明",
  };
  let idCounter = 0;
  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks, useMemo: (fn) => fn(), useId: () => `select-id-${++idCounter}` },
      "@/components/shell/AppShell": { AppShell: ({ header, children }) => React.createElement("div", null, header, children) },
      "@/components/shell/PageHeader": { PageHeader: () => null },
      "@/components/domain/ChartContainer": { ChartContainer: () => null },
      "@/components/domain/charts/TrendChart": { TrendChart: () => null },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: () => ({ data: progressPayload, loading: false, error: null, reload: () => {} }),
      },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => ({ status: 200, ok: true, json: async () => ({}), header: () => null }) },
    },
  });
  const ProgressPage = loadSource("app/progress/page.tsx").default;
  const tree = driver.render(ProgressPage);
  const links = findNodes(tree, (n) => n.type === "a");
  assert.ok(textContent(tree).includes("D4 · D4.2"));
  assert.ok(links.some((n) => n.props.href === "/scenario?id=c01"));
  assert.ok(links.some((n) => n.props.href === "/scenario?id=i01"));
  assert.ok(links.some((n) => n.props.href === "/catalog?dimension=D4"));
});

test("catalog 页：支持 ?dimension= 过滤且「按角色筛选」保持在 DOM 第一个 select", () => {
  const driver = createPageDriver();
  const announcements = [];
  const scenariosPayload = {
    items: [
      {
        scenarioStableKey: "c01",
        scenarioTitle: "向客户解释项目延期",
        releaseId: "rel-c01",
        roleName: "客户方对接人",
        summary: "s1",
        goal: "g1",
        estimatedMinutes: 8,
        modalitySupport: { text: true, voice: true },
        dimensionCodes: ["D1", "D4"],
        publishedAt: "2026-11-30T00:00:00Z",
      },
      {
        scenarioStableKey: "i01",
        scenarioTitle: "介绍实习经历",
        releaseId: "rel-i01",
        roleName: "面试官",
        summary: "s2",
        goal: "g2",
        estimatedMinutes: 8,
        modalitySupport: { text: true, voice: false },
        dimensionCodes: ["D1", "D2"],
        publishedAt: "2026-11-30T00:00:00Z",
      },
    ],
    nextCursor: null,
  };
  let idCounter = 0;
  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks, useMemo: (fn) => fn(), useId: () => `select-id-${++idCounter}` },
      "next/navigation": { useSearchParams: () => new URLSearchParams({ dimension: "D4" }) },
      "@/components/shell/AppShell": {
        AppShell: ({ header, children }) => React.createElement("div", null, header, React.createElement("main", null, children)),
      },
      "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: () => ({ data: scenariosPayload, loading: false, error: null, reload: () => {} }),
      },
      "@/lib/announcer": { announce: (msg) => announcements.push(msg) },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => ({ status: 200, ok: true, json: async () => ({}), header: () => null }) },
    },
  });
  const CatalogPage = loadSource("app/catalog/page.tsx").default;
  const tree = driver.render(CatalogPage);
  const text = textContent(tree);
  assert.ok(text.includes("共 1 个已发布任务"));
  assert.ok(text.includes("c01"));
  assert.equal(text.includes("i01"), false);
  const selects = findNodes(tree, (n) => n.type === "select");
  assert.equal(selects.length, 2);
  const firstLabels = findNodes(tree, (n) => n.type === "label").map(textContent);
  assert.equal(firstLabels[0], "按角色筛选");
  assert.equal(firstLabels[1], "按维度筛选");
});
