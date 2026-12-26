import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const sessionId = "synthetic-export-session";
const report = Object.freeze({
  sessionId,
  reportId: "synthetic-report",
  releaseId: "synthetic-release",
  scenarioTitle: "合成任务：解释项目延期",
  overallScoreDisplay: "—",
  summary: "合成报告，不用于研究",
  notice: "离线回归",
  criteria: [],
  dimensions: [],
  coverage: { observedCriteria: 0, boundCriteria: 0 },
  comparisonKey: { providerProfileId: "mock-poc-01", scorerPolicyVersion: "synthetic" },
});
// 只提供回调所需的合成字段；此套件不替代完整 DTO 契约校验。
const exportPayload = Object.freeze({
  generatedAt: "2026-11-25T23:59:59Z",
  summary: "服务端合成导出，不从页面重算",
  overallScore: 0,
  export: {
    deidentified: true,
    notice: "本导出为个人脱敏副本，仅用于培训用途自查。",
    exportedAt: "2026-11-26T00:00:00Z",
    excludes: ["internal_job_ids", "provider_raw_outputs", "assessment_samples", "other_party_authorized_data"],
  },
});
const records = Object.freeze([
  Object.freeze({
    sessionId, revision: 4, scenarioStableKey: "C01", scenarioTitle: report.scenarioTitle,
    createdAt: "2026-11-25T12:00:00Z", state: "REPORT_READY", hasReport: true,
    quality: "complete", overallScore: 0, internalOnly: "不导出的合成字段",
  }),
  Object.freeze({
    sessionId: "synthetic-pending-session", revision: 2, scenarioStableKey: "C01",
    scenarioTitle: "合成未评分练习", createdAt: "2026-11-26T00:00:00Z",
    state: "SUBMITTED", hasReport: false, overallScore: null,
  }),
]);

function response(body, status = 200) {
  return { status, ok: status >= 200 && status < 300, json: async () => body, header: () => null };
}

function deferred(t) {
  let resolve;
  let reject;
  const promise = new Promise((success, failure) => { resolve = success; reject = failure; });
  t.after(() => resolve(true));
  return { promise, resolve, reject };
}

function installGlobals(t, values) {
  for (const [key, value] of Object.entries(values)) {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
    t.after(() => {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    });
  }
}

function setup(t, kind, options = {}) {
  const id = Object.hasOwn(options, "sessionId") ? options.sessionId : sessionId;
  const driver = createPageDriver();
  const state = {
    requests: [], saves: [], announcements: [],
    save: async () => true,
    request: async () => response(exportPayload),
    resource: {
      data: kind === "report" ? (id ? report : null) : { items: records, nextCursor: "synthetic-next-page" },
      loading: false,
      error: null,
      reload: () => assert.fail("导出不能触发页面资源重载"),
    },
  };
  installGlobals(t, {
    window: { __TAURI__: { core: { invoke(command, args) {
      assert.equal(command, "save_json_file");
      state.saves.push(args);
      return state.save();
    } } } },
    document: { createElement: () => assert.fail("壳内不能回退浏览器下载") },
    fetch: () => assert.fail("回归不能发送真实网络请求"),
  });
  const loadSource = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "next/navigation": { useSearchParams: () => new URLSearchParams(id ? { session: id } : {}) },
    "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
    "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
    "@/components/domain/ChartContainer": { ChartContainer: () => null },
    "@/components/domain/charts/DimensionRadar": { DimensionRadar: () => null },
    "@/components/domain/CriterionCard": { CriterionCard: () => null },
    "@/components/ui/Dialog": { Dialog: () => null },
    "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
    "@/hooks/useAsyncResource": { useAsyncResource: (_load, deps) =>
      kind === "history" || deps[0] === id ? state.resource : { data: [], loading: false, error: null } },
    "@/lib/announcer": { announce: (message, priority = "polite") => state.announcements.push({ message, priority }) },
    "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => assert.fail("不应读取真实服务基址") },
    "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => assert.fail("导出不能修改账号") },
    "@/lib/mock": { mockRequest: (request) => {
      state.requests.push(request);
      assert.equal(kind, "report", "历史导出只能使用已加载记录");
      assert.equal(request.method, "GET", "导出不能执行写操作");
      assert.equal(request.path, `/sessions/${encodeURIComponent(id)}/report/export`);
      assert.equal(request.body, null);
      assert.equal(request.query.size, 0);
      return state.request();
    } },
  } });
  const Page = loadSource(`app/${kind}/page.tsx`).default;
  let tree;
  const page = Object.assign(state, {
    label: kind === "report" ? "下载脱敏报告" : "下载已加载记录",
    render() { tree = driver.render(Page); },
    nodes: (predicate) => findNodes(tree, predicate),
    text: () => textContent(tree),
    status: () => findNodes(tree, (node) => node.type === "p" && node.props.role === "status").map(textContent),
    errors: () => findNodes(tree, (node) => node.props.role === "alert").map(textContent),
    button(label) {
      const matches = findNodes(tree, (node) => node.type === "button" && textContent(node) === label);
      assert.equal(matches.length, 1, `应只有一个「${label}」按钮`);
      return matches[0];
    },
    click(label) {
      let prevented = false;
      page.button(label).props.onClick({ preventDefault() { prevented = true; } });
      return prevented;
    },
    async settle() { await nextTurn(); page.render(); },
  });
  page.render();
  return page;
}

for (const [kind, label, failureTitle] of [["report", "报告", "报告"], ["history", "历史", "历史记录"]]) {
  test(`${label}：等待保存回执时保持忙碌且阻止重复操作，成功后恢复按钮`, async (t) => {
    const page = setup(t, kind);
    const pending = deferred(t);
    page.save = () => pending.promise;
    assert.equal(page.requests.length, 0);
    assert.equal(page.saves.length, 0);
    page.click(page.label);
    await page.settle();
    assert.equal(page.button("正在导出").props["aria-busy"], true);
    assert.equal(page.button("正在导出").props["aria-disabled"], true);
    assert.equal(page.saves.length, 1);
    assert.deepEqual(page.status(), []);
    assert.deepEqual(page.errors(), []);
    assert.deepEqual(page.announcements, []);
    assert.equal(page.click("正在导出"), true);
    await page.settle();
    assert.equal(page.saves.length, 1);
    assert.equal(page.requests.length, kind === "report" ? 1 : 0);
    pending.resolve(true);
    await page.settle();
    assert.equal(page.button(page.label).props["aria-busy"], undefined);
    assert.deepEqual(page.status(), ["文件已保存。"]);
    assert.deepEqual(page.errors(), []);
    assert.deepEqual(page.announcements, [{ message: "文件已保存。", priority: "polite" }]);
  });

  test(`${label}：取消不报成功、不自动重试，下一次主动导出清除取消提示`, async (t) => {
    const page = setup(t, kind);
    page.save = async () => false;
    page.click(page.label);
    await page.settle();
    assert.deepEqual(page.status(), ["已取消保存，未导出文件。"]);
    assert.deepEqual(page.errors(), []);
    assert.equal(page.button(page.label).props["aria-busy"], undefined);
    assert.equal(page.saves.length, 1);
    assert.deepEqual(page.announcements, [{ message: "已取消保存，未导出文件。", priority: "polite" }]);
    const pending = deferred(t);
    page.save = () => pending.promise;
    page.click(page.label);
    await page.settle();
    assert.deepEqual(page.status(), []);
    assert.deepEqual(page.errors(), []);
    assert.equal(page.button("正在导出").props["aria-busy"], true);
    pending.resolve(true);
    await page.settle();
    assert.deepEqual(page.status(), ["文件已保存。"]);
    assert.equal(page.saves.length, 2);
    assert.equal(page.requests.length, kind === "report" ? 2 : 0);
  });

  for (const [failureLabel, failure, message] of [
    ["Error", new Error("合成目录权限错误"), "合成目录权限错误"],
    ["Rust 字符串", "合成磁盘空间不足", "合成磁盘空间不足"],
    ["无效回执", undefined, "桌面保存未返回有效结果，请重新启动应用后重试。"],
  ]) {
    test(`${label}：${failureLabel} 释放忙碌态，错误重试清除旧提示且只由用户启动`, async (t) => {
      const page = setup(t, kind);
      page.save = async () => {
        if (failureLabel === "无效回执") return failure;
        throw failure;
      };
      page.click(page.label);
      await page.settle();
      assert.deepEqual(page.status(), []);
      assert.equal(page.button(page.label).props["aria-busy"], undefined);
      assert.equal(page.errors().length, 1);
      assert.ok(page.errors()[0].includes(message));
      assert.deepEqual(page.announcements, [{ message: `${failureTitle}导出失败。${message}`, priority: "assertive" }]);
      assert.equal(page.saves.length, 1);
      await page.settle();
      assert.equal(page.saves.length, 1);
      const pending = deferred(t);
      page.save = () => pending.promise;
      page.click("重试");
      await page.settle();
      assert.deepEqual(page.errors(), []);
      assert.deepEqual(page.status(), []);
      assert.equal(page.button("正在导出").props["aria-busy"], true);
      pending.resolve(true);
      await page.settle();
      assert.deepEqual(page.status(), ["文件已保存。"]);
      assert.deepEqual(page.errors(), []);
      assert.equal(page.button(page.label).props["aria-busy"], undefined);
      assert.equal(page.saves.length, 2);
    });
  }

  test(`${label}：再次导出立即移除旧成功提示，后续失败不会保留假成功`, async (t) => {
    const page = setup(t, kind);
    page.click(page.label);
    await page.settle();
    assert.deepEqual(page.status(), ["文件已保存。"]);
    const pending = deferred(t);
    page.save = () => pending.promise;
    page.click(page.label);
    page.render();
    assert.deepEqual(page.status(), []);
    assert.deepEqual(page.errors(), []);
    assert.equal(page.button("正在导出").props["aria-busy"], true);
    await page.settle();
    pending.reject(new Error("合成第二次保存失败"));
    await page.settle();
    assert.deepEqual(page.status(), []);
    assert.ok(page.errors()[0].includes("合成第二次保存失败"));
    assert.equal(page.button(page.label).props["aria-busy"], undefined);
  });
}

test("报告：API 等待期间保持忙碌，不提前保存；下载内容与文件日期来自导出响应", async (t) => {
  const page = setup(t, "report");
  const pending = deferred(t);
  page.request = () => pending.promise;
  page.click(page.label);
  await page.settle();
  assert.equal(page.requests.length, 1);
  assert.equal(page.saves.length, 0);
  assert.equal(page.button("正在导出").props["aria-busy"], true);
  assert.deepEqual(page.status(), []);
  assert.equal(page.click("正在导出"), true);
  pending.resolve(response(exportPayload));
  await page.settle();
  assert.equal(page.saves.length, 1);
  assert.deepEqual(JSON.parse(page.saves[0].contents), exportPayload);
  assert.equal(page.saves[0].filename, "职业情境练习报告-2026-11-25.json");
  assert.deepEqual(page.status(), ["文件已保存。"]);
});

for (const [code, message, guidance] of [
  ["REPORT_NOT_EXPORTABLE", "合成报告暂不可导出。", "报告当前不可导出，请稍后重试。"],
  ["UNAUTHENTICATED", "合成会话已过期。", "请重新登录，或使用访客会话继续。"],
]) {
  test(`报告：${code} 显示真实 ApiError 指引，不调用保存；用户重试可恢复`, async (t) => {
    const page = setup(t, "report");
    page.request = async () => response({ code, message, requestId: "synthetic-request", retryable: false }, 403);
    page.click(page.label);
    await page.settle();
    assert.equal(page.saves.length, 0);
    assert.deepEqual(page.status(), []);
    assert.ok(page.errors()[0].includes(`${message}${guidance}`));
    assert.deepEqual(page.announcements, [{ message: `报告导出失败。${message}${guidance}`, priority: "assertive" }]);
    assert.equal(page.button(page.label).props["aria-busy"], undefined);
    assert.equal(page.requests.length, 1);
    page.request = async () => response(exportPayload);
    page.click("重试");
    page.render();
    assert.deepEqual(page.errors(), []);
    await page.settle();
    assert.equal(page.requests.length, 2);
    assert.equal(page.saves.length, 1);
    assert.deepEqual(page.status(), ["文件已保存。"]);
  });
}

test("报告：网络异常不会打开保存对话框，也不触发自动重试", async (t) => {
  const page = setup(t, "report");
  page.request = async () => { throw new TypeError("合成网络中断"); };
  page.click(page.label);
  await page.settle();
  assert.equal(page.requests.length, 1);
  assert.equal(page.saves.length, 0);
  assert.ok(page.errors()[0].includes("合成网络中断"));
  assert.deepEqual(page.status(), []);
  assert.equal(page.button(page.label).props["aria-busy"], undefined);
  await page.settle();
  assert.equal(page.requests.length, 1);
});

test("历史：只导出已加载的脱敏字段，保留零分、空值和分页边界，不发业务请求", async (t) => {
  const page = setup(t, "history");
  page.click(page.label);
  await page.settle();
  assert.equal(page.requests.length, 0);
  assert.equal(page.saves.length, 1);
  const payload = JSON.parse(page.saves[0].contents);
  assert.deepEqual(Object.keys(payload).sort(), ["exportedAt", "hasMore", "records", "scope"]);
  assert.equal(payload.scope, "loaded_records");
  assert.equal(payload.hasMore, true);
  assert.ok(Number.isFinite(Date.parse(payload.exportedAt)));
  assert.match(page.saves[0].filename, /^职业情境练习历史-\d{4}-\d{2}-\d{2}\.json$/);
  assert.deepEqual(payload.records, records.map((row) => ({
    scenario: row.scenarioTitle, startedAt: row.createdAt, state: row.state,
    quality: row.quality ?? null, overallScore: row.overallScore ?? null,
  })));
  assert.equal(payload.records[0].overallScore, 0);
  assert.equal(payload.records[1].overallScore, null);
  assert.doesNotMatch(page.saves[0].contents, /sessionId|revision|internalOnly|synthetic-token/);
});

test("历史：没有下一页时 hasMore 为 false，不扩展导出范围", async (t) => {
  const page = setup(t, "history");
  page.resource.data = { items: [records[0]], nextCursor: null };
  page.render();
  page.click(page.label);
  await page.settle();
  const payload = JSON.parse(page.saves[0].contents);
  assert.equal(payload.hasMore, false);
  assert.equal(payload.records.length, 1);
  assert.equal(page.requests.length, 0);
});

test("历史：空列表禁用导出，不保存空文件或产生成功提示", async (t) => {
  const page = setup(t, "history");
  page.resource.data = { items: [], nextCursor: null };
  page.render();
  assert.equal(page.button(page.label).props.disabled, true);
  assert.equal(page.click(page.label), true);
  await page.settle();
  assert.equal(page.saves.length, 0);
  assert.equal(page.requests.length, 0);
  assert.deepEqual(page.status(), []);
  assert.deepEqual(page.announcements, []);
});

test("报告：缺少会话参数不暴露导出动作、不读取或保存其他报告", (t) => {
  const page = setup(t, "report", { sessionId: null });
  assert.ok(page.text().includes("这个链接没有指定练习。请在历史记录中找到对应任务，再打开报告。"));
  assert.equal(page.nodes((node) => node.type === "button" && textContent(node) === page.label).length, 0);
  assert.equal(page.requests.length, 0);
  assert.equal(page.saves.length, 0);
  assert.deepEqual(page.announcements, []);
});
