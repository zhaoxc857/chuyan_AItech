import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

const fixture = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/session-detail-sample.json", import.meta.url), "utf8"));
const sessionId = fixture.sessionId;
const sessionPath = `/api/v1/sessions/${sessionId}`;

// 有意独立于 test:ui：需要本机 Chrome 和本次源码的静态构建，缺失时失败而非跳过。
test("真实 Chrome / React：评分重试版本冲突后的自动只读恢复", { timeout: 120000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "practice");

  let state;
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
      await cdp.send("Fetch.continueRequest", { requestId });
      return;
    }
    const entry = { method: request.method, path: url.pathname, headers: Object.fromEntries(Object.entries(request.headers).map(([key, value]) => [key.toLowerCase(), value])), body: request.postData };
    state.requests.push(entry);
    assert.equal(url.search, "");
    if (entry.method === "GET" && entry.path === "/api/v1/me") {
      return fulfill(requestId, {
        id: "11111111-1111-4111-8111-111111111111", kind: "account", handle: "synthetic-browser-practice",
        state: "active", statusUrl: "/api/v1/me", consents: [],
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
        deletion: { requested: false, state: null, requestedAt: null },
      });
    }
    if (entry.method === "GET" && entry.path === "/api/v1/auth/csrf") {
      return fulfill(requestId, { csrfToken: "synthetic-browser-csrf", headerName: "X-CSRF-Token", expiresAt: "2099-01-01T00:00:00Z" });
    }
    if (entry.method === "GET" && entry.path === sessionPath) {
      state.reads += 1;
      if (state.retries.length === 1) {
        assert.equal(state.pendingRead, null, "恢复查询不能并行");
        state.pendingRead = requestId;
        return;
      }
      if (state.retries.length === 2 && ++state.acceptedReads >= 2) {
        state.current = snapshot("REPORT_READY", 25, ["view_report", "export_report"]);
      }
      return fulfill(requestId, state.current);
    }
    assert.equal(entry.method, "POST", "不能触发其他业务请求");
    assert.equal(entry.path, `${sessionPath}/retry-score`, "不能新建会话、作答、提交或删除");
    assert.equal(entry.body, undefined, "只能重试已有快照，不发送作答");
    assert.equal(entry.headers["x-csrf-token"], "synthetic-browser-csrf");
    assert.ok(entry.headers["idempotency-key"]);
    state.retries.push(entry);
    if (state.retries.length === 1) { state.pendingRetry = requestId; return; }
    assert.ok(state.allowSecondRetry, "版本冲突后不能自动重发评分 POST");
    assert.equal(state.retries.length, 2, "显式重试也不能重复请求");
    state.current = snapshot("SUBMITTED", 24, []);
    return fulfill(requestId, { sessionId, state: "SUBMITTED", revision: 24, statusUrl: sessionPath }, 202);
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  function snapshot(sessionState, revision, allowedActions) {
    const ready = sessionState === "REPORT_READY";
    const data = structuredClone(fixture);
    return { ...data, scenarioTitle: "合成浏览器回归：评分恢复", state: sessionState, revision, allowedActions,
      quality: ready ? data.quality : undefined,
      report: ready ? data.report : undefined,
      links: ready ? data.links : { statusUrl: sessionPath },
    };
  }
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));
  const click = async (label) => {
    assert.equal(await evaluate(cdp, `(() => { const node = ${buttonExpression(label)}; if (!node || node.disabled) return false; node.click(); return true; })()`), true, `必须能点击「${label}」`);
  };
  async function assertStopped() {
    const reads = state.reads;
    await sleep(5500); // 超过生产正常退避上限 5000ms，避免只观察到两次轮询之间的空档。
    assert.equal(state.reads, reads, "终态必须停止实际浏览器计时器驱动的查询");
    assert.deepEqual(errors.map(String), []);
  }
  async function conflict() {
    state = { current: snapshot("SCORE_FAILED", 19, ["retry_score"]), requests: [], retries: [], reads: 0,
      pendingRetry: null, pendingRead: null, allowSecondRetry: false, acceptedReads: 0 };
    await cdp.send("Page.navigate", { url: `${origin}/practice/?session=${encodeURIComponent(sessionId)}` });
    await wait(() => state.reads > 0 && visible("你的作答已保留，可以重试同一快照"), "挂载真实练习页并自动取得失败终态");
    assert.equal(state.reads, 1);
    await assertStopped();
    assert.equal(state.retries.length, 0, "初次读到评分失败不能自动重试");
    await click("重试评分");
    await wait(() => state.pendingRetry !== null, "首个评分重试请求");
    assert.equal(state.retries[0].headers["if-match"], '"19"');
    await wait(() => evaluate(cdp, `(${buttonExpression("正在重试")})?.getAttribute('aria-busy') === 'true'`), "React 提交忙碌态");
    await evaluate(cdp, `(${buttonExpression("正在重试")} ).click()`);
    await sleep(150);
    assert.equal(state.retries.length, 1, "等待回执时重复点击不能重发");
    await fulfill(state.pendingRetry, { code: "STALE_REVISION", message: "合成版本冲突。", requestId: "synthetic-browser-conflict", retryable: false }, 412);
    state.pendingRetry = null;
    await wait(() => state.pendingRead !== null, "终态停止后由生产 pollNow 和 React effect 自动恢复 GET");
    await wait(() => visible("正在为你刷新最新状态"), "版本冲突的可见指引");
    assert.equal(state.retries.length, 1);
    assert.equal(state.reads, 2, "不由测试手动调用 hook 或注入页面结果");
  }
  async function refresh(next) {
    state.current = next;
    const requestId = state.pendingRead;
    state.pendingRead = null;
    await fulfill(requestId, next);
    await wait(() => visible(next.state), "页面采用最新服务端状态");
  }

  await t.test("冲突刷新到新失败版本后，仅手动重试使用最新 If-Match，自动查询至报告就绪", async () => {
    await conflict();
    await refresh(snapshot("SCORE_FAILED", 23, ["retry_score"]));
    await assertStopped();
    assert.equal(state.retries.length, 1);
    state.allowSecondRetry = true;
    await click("重试评分");
    await wait(() => visible("查看诊断报告"), "真实轮询持续查询至报告就绪");
    assert.equal(state.retries.length, 2);
    assert.equal(state.retries[1].headers["if-match"], '"23"');
    assert.notEqual(state.retries[0].headers["idempotency-key"], state.retries[1].headers["idempotency-key"]);
    assert.ok(state.acceptedReads >= 2, "成功后不是仅查询一次");
    const reportHref = await evaluate(cdp, "[...document.querySelectorAll('a')].find(node => node.textContent.trim() === '查看诊断报告')?.getAttribute('href')");
    assert.ok(reportHref, "必须展示真实报告链接");
    const reportUrl = new URL(reportHref, origin);
    assert.equal(reportUrl.origin, origin);
    assert.equal(reportUrl.pathname, "/report/");
    assert.equal(reportUrl.searchParams.get("session"), sessionId);
    await assertStopped();
  });
  await t.test("冲突刷新到 REPORT_READY 后展示报告入口，不重发评分", async () => {
    await conflict();
    await refresh(snapshot("REPORT_READY", 26, ["view_report"]));
    await wait(() => visible("查看诊断报告"), "报告入口");
    assert.equal(await evaluate(cdp, `Boolean(${buttonExpression("重试评分")})`), false);
    await assertStopped();
    assert.equal(state.retries.length, 1);
  });
  await t.test("冲突刷新到 SUBMITTED 后继续自动只读查询，不重发评分", async () => {
    await conflict();
    await refresh(snapshot("SUBMITTED", 27, []));
    await wait(() => visible("评分进行中"), "评分等待状态");
    assert.equal(await evaluate(cdp, `Boolean(${buttonExpression("重试评分")})`), false);
    await wait(() => state.pendingRead !== null, "非终态下继续实际计时器轮询");
    await refresh(snapshot("REPORT_READY", 28, ["view_report"]));
    await wait(() => visible("查看诊断报告"), "其他窗口完成后的报告入口");
    await assertStopped();
    assert.equal(state.retries.length, 1);
  });
  await t.test("冲突刷新收回 retry_score 权限后禁用重试，点击不产生请求", async () => {
    await conflict();
    await refresh(snapshot("SCORE_FAILED", 29, []));
    await wait(() => evaluate(cdp, `(${buttonExpression("重试评分")})?.disabled === true`), "服务端权限控制真实按钮");
    await evaluate(cdp, `(${buttonExpression("重试评分")}).click()`);
    await assertStopped();
    assert.equal(state.retries.length, 1);
  });
  assert.deepEqual(errors.map(String), []);
});
