import assert from "node:assert/strict";
import { mkdirSync, readFileSync, readdirSync, statSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

const fixture = (name) => JSON.parse(readFileSync(new URL(`../../../../contracts/fixtures/${name}.json`, import.meta.url), "utf8"));
const session = fixture("session-detail-sample");
const report = fixture("report-receipt-sample");
const sessionPath = `/api/v1/sessions/${session.sessionId}`;
const reportPath = `${sessionPath}/report`;
const progressPath = "/api/v1/me/progress";
const exportPath = `${reportPath}/export`;
const exportLabel = "下载脱敏报告";
const downloadMessage = "下载已开始，请按浏览器提示保存文件。";
const filename = "职业情境练习报告-2026-11-25.json";
const payload = structuredClone(report);
delete payload.snapshotId;
delete payload.releaseId;
payload.generatedAt = "2026-11-25T23:59:59Z";
payload.summary = "专用导出响应：合成内容，含中文、引号\"与换行\n及 Unicode 🧪，不用于研究。";
payload.export = {
  deidentified: true,
  notice: "本导出为个人脱敏副本，仅用于培训用途自查。",
  exportedAt: "2026-11-26T00:00:00Z",
  excludes: ["snapshotId", "releaseId", "internal_job_ids", "provider_raw_outputs", "assessment_samples", "other_party_authorized_data"],
};
const referenced = new Set(report.criteria.flatMap((criterion) => (criterion.evidence ?? []).map((item) => item.utteranceId)));
const turns = session.recentTurns.filter((turn) => referenced.has(turn.studentAnswer?.utteranceId)).map((turn) => {
  let offset = 0;
  const answer = turn.studentAnswer;
  const segments = answer.segments.map((segment) => {
    const startCp = offset;
    offset += [...segment.text].length;
    return { ...segment, startCp, endCp: offset };
  });
  return {
    turnId: turn.turnId, sessionId: session.sessionId, ordinal: turn.ordinal, state: turn.state,
    modality: turn.modality, roleMode: turn.roleMode, phaseCode: turn.phaseCode,
    question: { ...turn.question, source: "model" },
    utterances: [{ ...answer, segments, role: "student", confirmed: true, createdAt: answer.confirmedAt }],
    asrDraft: null, failure: null, allowedActions: [], revision: session.revision,
    statusUrl: `${sessionPath}/turns/${turn.turnId}`, createdAt: turn.createdAt, updatedAt: answer.confirmedAt,
  };
});

// 需要本机 Chrome；下载只写入本次测试目录，API、供应商与凭据均不接触。
test("真实 Chrome / React：报告导出显式操作、异常恢复与实际 JSON 下载", { timeout: 90000 }, async (t) => {
  const { cdp, origin, errors, temporary } = await openStaticBrowser(t, "report");
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));
  // 检查报告正文的可见反馈，不将壳层常驻的读屏播报容器当成页面错误。
  const statuses = () => evaluate(cdp, "[...document.querySelectorAll('main p[role=status]')].map(node => node.textContent.trim())");
  const alerts = () => evaluate(cdp, "[...document.querySelectorAll('main [role=alert]')].map(node => node.textContent.trim())");
  let state;
  let sequence = 0;
  const fulfill = (requestId, body, responseCode = 200) => cdp.send("Fetch.fulfillRequest", {
    requestId, responseCode,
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
    assert.equal(request.method, "GET", "报告导出不能创建、作答、提交、重试评分或删除");
    assert.equal(request.postData, undefined, "报告读取和导出不能发送作答");
    assert.equal(url.search, url.pathname === progressPath
      ? `?sessionId=${encodeURIComponent(session.sessionId)}&reportOnly=true` : "",
    "仅当次推荐可携带查询参数，且只能指定当前报告会话");
    state.requests.push(url.pathname);
    if (url.pathname === "/api/v1/me") return fulfill(requestId, {
      id: "11111111-1111-4111-8111-111111111111", kind: "account", handle: "synthetic-browser-report",
      state: "active", statusUrl: "/api/v1/me", consents: [],
      retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
      deletion: { requested: false, state: null, requestedAt: null },
    });
    if (url.pathname === progressPath) return fulfill(requestId, {
      baseline: null, series: [], incomparable: [], recommendations: [], notice: "",
    });
    if (url.pathname === reportPath) return fulfill(requestId, report);
    if (url.pathname === sessionPath) return fulfill(requestId, session);
    const turn = turns.find((item) => url.pathname === item.statusUrl);
    if (turn) {
      state.turns.add(turn.turnId);
      return fulfill(requestId, turn);
    }
    assert.equal(url.pathname, exportPath, "不能读取其他会话、调用 CSRF、BYOK 或非预期 API");
    assert.equal(state.pending, null, "导出不能并行发送");
    state.exports.push(requestId);
    state.pending = requestId; // 仅延迟 API 响应；不替换下载函数、DOM 或浏览器保存机制。
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  async function quiet(expectedExports, expectedFiles = []) {
    await sleep(650); // 有界观察：不将短时静默声明为任意未来时刻的保证。
    assert.deepEqual(errors.map(String), []);
    assert.equal(state.exports.length, expectedExports, "挂载、等待或失败后不能自动导出/重试");
    assert.deepEqual(readdirSync(state.directory), expectedFiles);
  }
  async function begin() {
    const directory = join(temporary, `downloads-${++sequence}`);
    mkdirSync(directory);
    state = { directory, requests: [], exports: [], turns: new Set(), pending: null };
    await cdp.send("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: directory }, null);
    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(session.sessionId)}` });
    await wait(() => state.turns.size === turns.length && visible(report.summary), "认证后挂载完整生产报告页并加载合成证据原文");
    await wait(() => state.requests.filter((path) => path === progressPath).length === 1, "加载当前会话的专项推荐");
    await wait(async () => (await evaluate(cdp, `(${buttonExpression(exportLabel)})?.disabled === false`)), "导出按钮可用");
    // The fetch handler records each request before React renders its evidence.
    // Wait only for that transient state. Unrelated statuses must still fail.
    await wait(async () => !(await statuses()).includes("正在加载作答原文…"), "逐项作答原文加载结束");
    assert.equal(await visible("模拟评分，仅供演示"), true);
    assert.deepEqual(await statuses(), []);
    assert.deepEqual(await alerts(), []);
    await quiet(0);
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
  async function pending(label, count) {
    await click(label);
    await wait(() => state.pending !== null, "显式点击后才请求专用报告导出 API");
    await wait(() => evaluate(cdp, `(() => {
      const node = ${buttonExpression("正在导出")};
      return node?.getAttribute('aria-busy') === 'true' && node.getAttribute('aria-disabled') === 'true';
    })()`), "真实 React 导出忙碌态与重复操作阻挡");
    assert.equal(state.exports.length, count);
    assert.deepEqual(await statuses(), [], "新导出立即清除旧提示，不能提前宣称成功");
    assert.deepEqual(await alerts(), [], "显式恢复清除旧错误");
    // 即使绕过 pointer-events 直接投递 DOM 点击，真实 Button 也必须阻挡重复提交。
    await evaluate(cdp, `(${buttonExpression("正在导出")}).click()`);
    await quiet(count);
  }
  async function complete() {
    const requestId = state.pending;
    state.pending = null;
    await fulfill(requestId, payload);
    await wait(async () => (await statuses()).includes(downloadMessage), "页面仅声称下载开始而非系统保存成功");
    await wait(() => readdirSync(state.directory).includes(filename), "Chrome 实际写出完整中文文件名的 JSON");
    const path = join(state.directory, filename);
    const contents = readFileSync(path, "utf8");
    assert.equal(statSync(path).size, Buffer.byteLength(JSON.stringify(payload, null, 2)));
    assert.deepEqual(JSON.parse(contents), payload, "落盘内容必须完整来自专用导出响应，而非屏幕数据重建");
    assert.equal(JSON.parse(contents).export.exportedAt.slice(0, 10), "2026-11-26");
    assert.equal(JSON.parse(contents).generatedAt.slice(0, 10), "2026-11-25", "文件名日期使用报告生成日期而非导出/系统日期");
    assert.equal(Object.hasOwn(JSON.parse(contents), "snapshotId"), false);
    assert.equal(Object.hasOwn(JSON.parse(contents), "releaseId"), false);
    assert.deepEqual(await statuses(), [downloadMessage]);
    assert.deepEqual(await alerts(), []);
    assert.equal(await evaluate(cdp, `(${buttonExpression(exportLabel)})?.getAttribute('aria-busy')`), null);
    await quiet(state.exports.length, [filename]);
  }

  await t.test("挂载不导出；显式点击期间保持忙碌且阻挡重复请求，实际文件与服务端导出响应一致", async () => {
    await begin();
    await pending(exportLabel, 1);
    await complete();
  });
  for (const [code, message, status, guidance] of [
    ["REPORT_NOT_EXPORTABLE", "合成报告暂不可导出。", 409, "报告当前不可导出，请稍后重试。"],
    ["UNAUTHENTICATED", "合成会话已过期。", 401, "请重新登录，或使用访客会话继续。"],
    ["network", null, null, "Failed to fetch"],
  ]) {
    await t.test(`${code}：不写文件、不自动重试，用户显式恢复后才下载`, async () => {
      await begin();
      await pending(exportLabel, 1);
      const requestId = state.pending;
      state.pending = null;
      if (code === "network") await cdp.send("Fetch.failRequest", { requestId, errorReason: "ConnectionFailed" });
      else await fulfill(requestId, { code, message, requestId: `synthetic-report-${code}`, retryable: false }, status);
      await wait(async () => (await alerts()).some((text) => text.includes("报告导出失败") && text.includes(guidance)), "真实 API 错误与可见恢复指引");
      assert.deepEqual(await statuses(), [], "导出失败不能保留或产生成功提示");
      assert.equal(await evaluate(cdp, `(${buttonExpression(exportLabel)})?.getAttribute('aria-busy')`), null);
      await quiet(1);
      await pending("重试", 2);
      await complete();
    });
  }
  assert.deepEqual(errors.map(String), []);
});
