import assert from "node:assert/strict";
import { mkdirSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

const exportLabel = "下载已加载记录";
const downloadMessage = "下载已开始，请按浏览器提示保存文件。";
const records = [
  {
    sessionId: "22222222-2222-4222-8222-222222222221", revision: 8, scenarioStableKey: "C01",
    scenarioTitle: '合成零分练习：中文、引号"、换行\n与 Unicode 🧪', state: "REPORT_READY",
    createdAt: "2026-11-26T12:00:00Z", updatedAt: "2026-11-26T12:05:00Z",
    hasReport: true, quality: "complete", overallScore: 0, internalOnly: "不能进入历史导出的合成内部字段",
  },
  {
    sessionId: "22222222-2222-4222-8222-222222222222", revision: 6, scenarioStableKey: "C01",
    scenarioTitle: "合成小数练习", state: "REPORT_READY",
    createdAt: "2026-11-25T10:00:00Z", updatedAt: "2026-11-25T10:05:00Z",
    hasReport: true, quality: "partial", overallScore: 42.75,
  },
  {
    sessionId: "22222222-2222-4222-8222-222222222223", revision: 5, scenarioStableKey: "C01",
    scenarioTitle: "合成无可报告分值练习", state: "REPORT_READY",
    createdAt: "2026-11-24T08:00:00Z", updatedAt: "2026-11-24T08:05:00Z",
    hasReport: true, quality: "insufficient", overallScore: null,
  },
  {
    sessionId: "22222222-2222-4222-8222-222222222224", revision: 3, scenarioStableKey: "C01",
    scenarioTitle: "合成未评分练习", state: "SUBMITTED",
    createdAt: "2026-11-23T06:00:00Z", updatedAt: "2026-11-23T06:05:00Z", hasReport: false,
  },
];
// 独立写明期望白名单，不复用页面的映射逻辑；小数不能被表格显示精度截断。
const expectedRecords = [
  { scenario: records[0].scenarioTitle, startedAt: "2026-11-26T12:00:00Z", state: "REPORT_READY", quality: "complete", overallScore: 0 },
  { scenario: "合成小数练习", startedAt: "2026-11-25T10:00:00Z", state: "REPORT_READY", quality: "partial", overallScore: 42.75 },
  { scenario: "合成无可报告分值练习", startedAt: "2026-11-24T08:00:00Z", state: "REPORT_READY", quality: "insufficient", overallScore: null },
  { scenario: "合成未评分练习", startedAt: "2026-11-23T06:00:00Z", state: "SUBMITTED", quality: null, overallScore: null },
];

// 仅 API 响应合成；生产 React、资源 hook、下载模块与 Chrome 落盘均真实执行。
test("真实 Chrome / React：历史导出的加载边界、分页标记与实际 JSON 下载", { timeout: 90000 }, async (t) => {
  const { cdp, origin, errors, temporary } = await openStaticBrowser(t, "history");
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));
  const statuses = () => evaluate(cdp, "[...document.querySelectorAll('main p[role=status]')].map(node => node.textContent.trim())");
  const alerts = () => evaluate(cdp, "[...document.querySelectorAll('main [role=alert]')].map(node => node.textContent.trim())");
  let state;
  let sequence = 0;
  const fulfill = (requestId, body) => cdp.send("Fetch.fulfillRequest", {
    requestId, responseCode: 200,
    responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
    body: Buffer.from(JSON.stringify(body)).toString("base64"),
  });
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin) {
      errors.push(`拒绝外部请求：${url.origin}`);
      await cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
      return;
    }
    if (!url.pathname.startsWith("/api/")) {
      assert.ok(["GET", "HEAD"].includes(request.method), "静态页面不能产生写请求");
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    assert.equal(request.method, "GET", "历史读取/导出不能创建、提交、重试评分或删除");
    assert.equal(request.postData, undefined, "历史读取/导出不能发送作答");
    assert.equal(url.search, "", "不能为导出自动追加 cursor、分页或其他查询");
    if (url.pathname === "/api/v1/me") return fulfill(requestId, {
      id: "11111111-1111-4111-8111-111111111111", kind: "account", handle: "synthetic-browser-history",
      state: "active", statusUrl: "/api/v1/me", consents: [],
      retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
      deletion: { requested: false, state: null, requestedAt: null },
    });
    assert.equal(url.pathname, "/api/v1/sessions", "不能读取报告、其他会话、CSRF、BYOK 或非预期 API");
    assert.equal(state.pending, null, "列表读取不能并行发送");
    state.lists.push(requestId);
    state.pending = requestId;
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  async function quiet(expectedLists, expectedFiles = []) {
    await sleep(650); // 有界观察，不把短时静默声明为任意未来时刻的保证。
    assert.deepEqual(errors.map(String), []);
    assert.equal(state.lists.length, expectedLists, "导出、等待或加载失败不能自动翻页/重试列表");
    assert.deepEqual(readdirSync(state.directory), expectedFiles);
  }
  async function disabled() {
    assert.equal(await evaluate(cdp, `(${buttonExpression(exportLabel)})?.disabled`), true);
    await evaluate(cdp, `(${buttonExpression(exportLabel)}).click()`);
  }
  async function begin() {
    const directory = join(temporary, `downloads-${++sequence}`);
    mkdirSync(directory);
    state = { directory, lists: [], pending: null };
    await cdp.send("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: directory }, null);
    await cdp.send("Page.navigate", { url: `${origin}/history/` });
    await wait(() => state.pending !== null && visible("正在加载历史记录"), "真实认证后挂载历史页并等待列表响应");
    await disabled();
    assert.deepEqual(await statuses(), []);
    assert.deepEqual(await alerts(), []);
    await quiet(1);
  }
  async function load(items, nextCursor) {
    const expectedLists = state.lists.length;
    const requestId = state.pending;
    assert.ok(requestId, "必须有明确的列表读取请求");
    state.pending = null;
    await fulfill(requestId, { items, nextCursor });
    await wait(() => visible(items.length ? "已加载会话" : "还没有练习记录"), "真实资源 hook 完成列表加载");
    if (items.length) {
      assert.equal(await visible("访客模式只保留"), false, "正式账号不应看到访客时限");
      await wait(() => evaluate(cdp, `(${buttonExpression(exportLabel)})?.disabled === false`), "有记录时允许显式导出");
      const rows = await evaluate(cdp, "[...document.querySelectorAll('main table tbody tr')].map(row => [...row.cells].map(cell => cell.textContent.trim()))");
      assert.equal(rows.length, items.length, "实际列表数量必须与合成响应一致");
      assert.deepEqual(rows.map((cells) => cells[1]), items.map((item) => item.scenarioTitle));
      assert.deepEqual(rows.map((cells) => cells[5]), ["0.0", "42.8", "—", "—"], "显示值与空值真实渲染，导出仍应保留原小数");
    }
    assert.deepEqual(await statuses(), []);
    assert.deepEqual(await alerts(), []);
    await quiet(expectedLists);
  }
  async function click(label) {
    const point = await evaluate(cdp, `(() => {
      const node = ${buttonExpression(label)};
      if (!node || node.disabled || node.getAttribute('aria-disabled') === 'true') return null;
      node.scrollIntoView({ block: 'center' });
      const box = node.getBoundingClientRect();
      return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    })()`);
    assert.ok(point, `必须能点击「${label}」`);
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", clickCount: 1, ...point });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", clickCount: 1, ...point });
  }
  async function download(hasMore) {
    const expectedLists = state.lists.length;
    const before = Date.now();
    await click(exportLabel);
    await wait(async () => (await statuses()).includes(downloadMessage), "页面仅声明下载已开始");
    await wait(() => readdirSync(state.directory).some((name) => name.endsWith(".json")), "Chrome 实际下载历史 JSON 文件");
    const after = Date.now();
    const files = readdirSync(state.directory);
    assert.equal(files.length, 1, "一次显式操作只写一个文件");
    const [filename] = files;
    const possibleDates = new Set([before, after].map((time) => new Date(time).toISOString().slice(0, 10)));
    assert.ok([...possibleDates].some((date) => filename === `职业情境练习历史-${date}.json`), "中文文件名日期来自本次导出时间");
    const path = join(state.directory, filename);
    const contents = readFileSync(path, "utf8");
    const payload = JSON.parse(contents);
    const exportedAt = Date.parse(payload.exportedAt);
    assert.equal(new Date(exportedAt).toISOString(), payload.exportedAt);
    assert.ok(exportedAt >= before && exportedAt <= after, "时间戳来自本次明确导出，不是会话创建时间");
    assert.deepEqual(payload, { exportedAt: payload.exportedAt, scope: "loaded_records", hasMore, records: expectedRecords }, "仅按已加载顺序导出白名单，保留零分、小数、空值和 Unicode");
    assert.equal(contents, JSON.stringify(payload, null, 2));
    assert.equal(statSync(path).size, Buffer.byteLength(contents));
    assert.equal(contents.includes("internalOnly"), false);
    assert.equal(contents.includes("sessionId"), false);
    assert.equal(contents.includes("revision"), false);
    assert.equal(contents.includes("synthetic-next-page"), false, "只导出分页布尔标记，不写原始 cursor");
    assert.deepEqual(await statuses(), [downloadMessage]);
    assert.deepEqual(await alerts(), []);
    assert.equal(await evaluate(cdp, `(${buttonExpression(exportLabel)})?.getAttribute('aria-busy')`), null);
    await quiet(expectedLists, [filename]);
  }

  await t.test("有下一页：挂载不下载，只导出已加载记录且保留零分/小数/空值与 hasMore=true", async () => {
    await begin();
    await load(records, "synthetic-next-page-do-not-fetch");
    await download(true);
  });
  await t.test("末页：完整保留加载顺序，实际文件的 hasMore=false 且不读取更多会话", async () => {
    await begin();
    await load(records, null);
    await download(false);
  });
  await t.test("空列表：展示真实空态，禁用下载且不创建空文件", async () => {
    await begin();
    await load([], null);
    await disabled();
    await quiet(1);
    assert.deepEqual(await statuses(), []);
    assert.deepEqual(await alerts(), []);
  });
  await t.test("列表网络失败：不下载/自动重试，用户明确恢复列表后才允许导出", async () => {
    await begin();
    const requestId = state.pending;
    state.pending = null;
    await cdp.send("Fetch.failRequest", { requestId, errorReason: "ConnectionFailed" });
    await wait(async () => (await alerts()).some((text) => text.includes("历史记录加载失败")), "真实列表网络错误可见");
    await disabled();
    assert.deepEqual(await statuses(), []);
    await quiet(1);
    await click("重试");
    await wait(() => state.pending !== null && visible("正在加载历史记录"), "只由显式重试触发新的只读请求");
    assert.equal(state.lists.length, 2);
    await disabled();
    assert.deepEqual(await alerts(), [], "加载重试清除旧错误");
    await load(records, null);
    await download(false);
  });
  assert.deepEqual(errors.map(String), []);
});
