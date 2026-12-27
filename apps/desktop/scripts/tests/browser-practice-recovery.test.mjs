import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";
import { createSourceLoader } from "./load-source.mjs";

const fixture = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/session-detail-sample.json", import.meta.url), "utf8"));
const sessionId = fixture.sessionId;
const sessionPath = `/api/v1/sessions/${sessionId}`;

test("真实 Chrome / React：客户提醒、再次冒犯、自动评分、报告逐轮复盘和改写", { timeout: 60000 }, async t => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "practice");
  const files = ["c01-release-pack", "report-receipt-sample"];
  const db = createSourceLoader({ mocks: Object.fromEntries(files.map(name => [
    "../../../../../contracts/fixtures/" + name + ".json",
    JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/" + name + ".json", import.meta.url), "utf8")),
  ])) })("lib/mock/db.ts");
  const principal = db.createPrincipal("guest", "mock-client-only", null);
  for (const name of ["training_notice", "text_egress"]) {
    Object.assign(principal.consents[name], { granted: true, grantedAt: new Date().toISOString() });
  }
  const token = db.issueToken(principal.id);
  const session = db.createSession(principal.id, "text");
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = text => evaluate(cdp, textExpression(text));
  await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
    source: `
      localStorage.setItem('career-sim.desktop.settings', JSON.stringify({version:2, mode:'mock', theme:'dark', apiBaseUrl:''}));
      localStorage.setItem('career-sim.mock.speed', 'fast');
      if (!localStorage.getItem('career-sim.mock.v1')) {
        localStorage.setItem('career-sim.mock.v1', ${JSON.stringify(JSON.stringify(db.getState()))});
        localStorage.setItem('career-sim.mock.session-token', ${JSON.stringify(token)});
      }
    `,
  });
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
  await cdp.send("Page.navigate", {url: origin + "/practice/?session=" + session.sessionId});
  const send = async text => {
    await wait(() => evaluate(cdp, "!!document.querySelector('textarea:not(:disabled)')"), "允许输入回答");
    await evaluate(cdp, "document.querySelector('textarea').focus()");
    await cdp.send("Input.insertText", {text});
    const button = buttonExpression("发送回答");
    await wait(() => evaluate(cdp, `(${button})?.disabled === false`), "允许发送");
    await evaluate(cdp, `(${button}).click()`);
  };
  await send("你是傻子");
  await wait(() => visible("您再这样骂人"), "客户第一次设限");
  await send("滚开！");
  await wait(() => visible("自动提交评分"), "看到当轮回应和自动提交说明");
  await wait(() => visible("查看诊断报告"), "自动评分进入报告");
  assert.equal(await visible("发送回答"), false);
  assert.equal(await visible("正在回复"), false);
  const responses = await evaluate(cdp, "[...document.querySelectorAll('[data-speaker=role]')].map(el=>el.innerText)");
  assert.equal(responses.filter(text => text.includes("别再骂人")).length, 1);
  assert.doesNotMatch(responses.at(-1), /[?？]/);
  await evaluate(cdp, "[...document.links].find(a => a.textContent.trim() === '查看诊断报告').click()");
  await wait(() => visible("客户代表提前结束了对话"), "报告说明原因").catch(async error => {
    t.diagnostic(await evaluate(cdp, "location.pathname + location.search + '\\n' + document.body.innerText.slice(0,1400)"));
    throw error;
  });
  await evaluate(cdp, "document.querySelector('a[href=\"#report-rounds\"]').click()");
  const review = "document.getElementById('report-rounds')";
  const text = await evaluate(cdp, review + ".innerText");
  assert.match(text, /滚开！.*别再骂人.*1 \/ 5.*本机自检.*回到这轮.*抱歉.*D5.1/s);
  assert.doesNotMatch(text, /未被引用不代表答错/);
  assert.ok(await evaluate(cdp, "document.documentElement.scrollWidth <= innerWidth"));
  await evaluate(cdp, `(${buttonExpression("动手改写")}).click()`);
  await wait(() => evaluate(cdp, review + ".querySelector('textarea') !== null"), "可以现场改写");
});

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
      if (state.disconnect) {
        return fulfill(requestId, {
          code: "PROVIDER_UNAVAILABLE", message: "合成查询中断", requestId: "synthetic-disconnect", retryable: true,
        }, 503);
      }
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
    await wait(() => state.reads > 0 && visible("你的作答已保留，可以按原内容重新评分"), "挂载真实练习页并自动取得失败终态");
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
    const label = { SCORE_FAILED: "评分失败", REPORT_READY: "报告就绪", SUBMITTED: "评分进行中" }[next.state];
    await wait(async () => await visible(label) && await evaluate(cdp,
      `document.querySelector('.practice-room')?.dataset.state === ${JSON.stringify(next.state)} &&
       document.querySelector('.practice-room')?.dataset.revision === '${next.revision}'`
    ), "页面展示对应状态并采用最新服务端版本");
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
  await t.test("长等待从服务端恢复计时，断线后只读重连，重试与追加复核不重发作答", async () => {
    const pending = (stage, elapsedSeconds, completedSamples, plannedSamples = 2) => ({
      ...snapshot("SUBMITTED", 31, []),
      scoringProgress: { stage, elapsedSeconds, completedSamples, plannedSamples },
    });
    state = { current: pending("reviewing", 80, 0), requests: [], retries: [], reads: 0 };
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
    await cdp.send("Page.navigate", { url: `${origin}/practice/?session=${encodeURIComponent(sessionId)}` });
    await wait(() => state.reads > 0 && visible("正在评审作答"), "加载评分进度");
    assert.equal(await visible("已等待 1 分 20 秒"), true);
    state.disconnect = true;
    await wait(() => visible("暂时无法更新评分进度"), "中断期间不显示过时状态");
    assert.equal(await visible("已等待"), false);
    state.current = pending("retrying", 358, 1);
    state.disconnect = false;
    await wait(() => visible("正在自动重试"), "状态恢复后按服务端耗时继续显示");
    assert.equal(await visible("已等待 5 分 58 秒"), true);
    assert.equal(await visible("已完成 1 / 2 次评审"), true);
    assert.equal(await evaluate(cdp, `Boolean(${buttonExpression("重试评分")})`), false);
    const panel = 'section[aria-label="评分进度"]';
    const display = await evaluate(cdp, `(() => {
      const node = document.querySelector('${panel}');
      const link = node.querySelector("a");
      link.focus();
      return {
        timer: node.querySelector('[role="timer"]')?.getAttribute('aria-live'),
        focused: document.activeElement === link,
        history: link.getAttribute('href'),
        overflow: node.scrollWidth > node.clientWidth,
        hasPercentage: node.innerText.includes('%'),
      };
    })()`);
    assert.deepEqual(display, { timer: "off", focused: true, history: "/history/", overflow: false, hasPercentage: false });
    const reads = state.reads;
    state.current = pending("adjudicating", 368, 2, 3);
    await cdp.send("Page.reload", { ignoreCache: true });
    await wait(() => state.reads > reads && visible("正在追加复核"), "刷新后显示本场追加复核进度");
    assert.equal(await visible("已等待 6 分 8 秒"), true);
    assert.equal(await visible("已完成 2 / 3 次评审"), true);
    state.current = pending("finalizing", 390, 3, 3);
    await wait(() => visible("正在生成报告"), "会话版本不变也刷新评审进度");
    assert.equal(await visible("已等待 6 分 30 秒"), true);
    state.current = snapshot("REPORT_READY", 32, ["view_report"]);
    await wait(() => visible("查看诊断报告"), "终态只提供已有报告入口");
    assert.equal(await evaluate(cdp, `Boolean(document.querySelector('${panel}'))`), false);
    await assertStopped();
    assert.ok(state.requests.every(r => r.method === "GET"), "重连和查看进度只能读取，不能自动确认或重新评分");
  });
  assert.deepEqual(errors.map(String), []);
});

// 仅服务端回执由测试提供，保留正式页面、请求头、输入法事件和确认按钮。
test("真实 Chrome / React：切换模型后保留草稿，重新确认不代替发送和评分", { timeout: 70000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "practice");
  const wait = (fn, message) => waitFor(fn, message, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));
  const click = async (label) => {
    await wait(() => evaluate(cdp, `(${buttonExpression(label)})?.disabled === false`), label);
    await evaluate(cdp, `(${buttonExpression(label)}).click()`);
  };
  const ds = { provider: "openai-compatible", modelId: "deepseek-flash", serviceOrigin: "https://api.deepseek.com", deepseek: true };
  const plan = { provider: "chatgpt-plan", modelId: "test-plan" };
  const old = { planId: "1".repeat(64), actor: ds, judge: { ...ds, modelId: "deepseek-v4-pro" } };
  const next = { planId: "2".repeat(64), actor: plan, judge: plan };
  let chosen = old;
  const data = structuredClone(fixture);
  Object.assign(data, { state: "OPEN", allowedActions: ["create_turn", "submit", "abandon"], recentTurns: [],
    links: { statusUrl: sessionPath }, quality: undefined, report: undefined });
  Object.assign(data.progress, { completedTurns: 4, maxCompletedTurns: 8, pendingTurn: null });
  const writes = [];
  const draft = "我会在今天下午四点前向客户更新进度。";
  const answerBox = 'document.querySelector(".chat-draft textarea")';
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    const respond = (body, responseCode = 200) => cdp.send("Fetch.fulfillRequest", {
      requestId, responseCode, responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
      body: Buffer.from(JSON.stringify(body)).toString("base64"),
    });
    assert.equal(url.origin, origin);
    if (!url.pathname.startsWith("/api/")) return cdp.send("Fetch.continueRequest", { requestId });
    const path = url.pathname;
    if (request.method === "GET") {
      if (path === sessionPath) return respond(data);
      if (path === "/api/v1/me") return respond({ id: "11111111-1111-4111-8111-111111111111", kind: "account",
        handle: "synthetic-user", state: "active", consents: [], statusUrl: path,
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
        deletion: { requested: false, state: null, requestedAt: null } });
      if (path === "/api/v1/auth/csrf") return respond({ csrfToken: "synthetic-browser-csrf", headerName: "X-CSRF-Token" });
      if (path === "/api/v1/me/model-connection/capabilities") {
        if (!chosen) return respond({ code: "PROVIDER_UNAVAILABLE", message: "暂不可用", requestId: "temporary", retryable: true }, 503);
        return respond({ textPlan: chosen, textProviders: { actor: chosen.actor.provider, judge: chosen.judge.provider },
          voice_capabilities: { active_asr_mode: "mock", asr_requires_egress_consent: false } });
      }
      assert.fail("未知的只读请求 " + path);
    }
    assert.equal(request.method, "POST");
    const headers = new Headers(request.headers);
    assert.ok(headers.get("idempotency-key"));
    assert.equal(headers.get("x-csrf-token"), "synthetic-browser-csrf");
    const index = writes.length;
    writes.push(path);
    if (index === 0) {
      assert.equal(path, sessionPath + "/turns");
      assert.equal(JSON.parse(request.postData).text, draft);
      assert.equal(headers.get("x-text-plan"), old.planId);
      chosen = next;
    } else {
      assert.equal(index, 1, "不允许自动重发");
      assert.equal(path, sessionPath + "/submit");
      assert.equal(request.postData, undefined);
      assert.equal(headers.get("x-text-plan"), next.planId);
      chosen = null;
    }
    return respond({ code: "STALE_REVISION", message: "配置已变化", retryable: false, requestId: "changed",
      details: [{ field: "textPlan", issue: "changed" }] }, 412);
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  await cdp.send("Page.navigate", { url: origin + "/practice/?session=" + sessionId + "&textPlan=" + old.planId });
  await wait(() => visible("deepseek-v4-pro"), "显示预选评审服务");
  await evaluate(cdp, `(${answerBox}).focus()`);
  await cdp.send("Input.insertText", { text: draft });
  await evaluate(cdp, `(${buttonExpression("结束并评分")}).focus()`);
  await click("结束并评分");
  await wait(() => evaluate(cdp, `document.activeElement === ${buttonExpression("继续编辑")}`), "优先保留草稿");
  await click("继续编辑");
  await wait(() => evaluate(cdp, `document.activeElement === ${answerBox}`), "继续编辑后可直接打字");
  for (const selector of ['.practice-info a[href*="scenario"]', '.chat-mode a', 'a[href*="/home"]']) {
    await evaluate(cdp, `document.querySelector(${JSON.stringify(selector)}).click()`);
    await wait(() => visible("离开会丢失未发送的回答"), "更换页面前提醒");
    await click("继续编辑");
    await wait(() => evaluate(cdp, `document.activeElement === ${answerBox}`), "取消离开后可直接编辑");
    assert.equal(await evaluate(cdp, `(${answerBox}).value`), draft);
    assert.deepEqual(writes, []);
  }
  await click("结束并评分");
  await click("发送后再结束");
  await wait(() => visible("确认使用以上模型"), "发送前拦下已变化的服务");
  assert.equal(await visible("test-plan"), true);
  assert.equal(await evaluate(cdp, `(${answerBox}).value`), draft);
  assert.equal(await evaluate(cdp, `(${buttonExpression("发送回答")}).disabled`), true);
  await click("确认使用以上模型");
  await sleep(240);
  assert.equal(writes.length, 1);
  await click("结束并评分");
  await click("放弃草稿并结束");
  await wait(() => visible("模型连接暂不可用"), "评分前拦下已变化的服务，读取失败可重试");
  assert.equal(await evaluate(cdp, `(${answerBox}).value`), draft);
  assert.equal(await evaluate(cdp, `(${buttonExpression("结束并评分")}).disabled`), true);
  chosen = old;
  await click("重新读取模型");
  await click("确认使用以上模型");
  await sleep(300);
  assert.deepEqual(writes, [sessionPath + "/turns", sessionPath + "/submit"]);
  assert.deepEqual(errors.map(String), []);
});

test("真实 Chrome / React：离开评分页继续选题，完成提醒只读、直达原场次且可关闭", { timeout: 45000 }, async t => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "practice");
  const wait = (fn, label) => waitFor(fn, label, errors, 20000);
  let catalog = false;
  let complete = false;
  let failures = 0;
  let reads = 0;
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    assert.equal(url.origin, origin);
    if (!url.pathname.startsWith("/api/")) {
      assert.ok(["GET", "HEAD"].includes(request.method));
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    assert.equal(request.method, "GET");
    const respond = body => cdp.send("Fetch.fulfillRequest", {
      requestId, responseCode: 200, responseHeaders: [{ name: "Content-Type", value: "application/json" }],
      body: Buffer.from(JSON.stringify(body)).toString("base64"),
    });
    if (url.pathname === "/api/v1/me") return respond({
      id: "11111111-1111-4111-8111-111111111111", kind: "account", handle: "synthetic", consents: [],
      retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
    });
    if (url.pathname === "/api/v1/scenarios") {
      catalog = true;
      return respond({ items: [], nextCursor: null });
    }
    assert.equal(url.pathname, sessionPath);
    reads++;
    if (catalog && failures++ < 9) {
      return cdp.send("Fetch.fulfillRequest", {
        requestId, responseCode: 503, responseHeaders: [
          { name: "Content-Type", value: "application/json" }, { name: "Retry-After", value: "1" },
        ],
        body: Buffer.from(JSON.stringify({ code: "PROVIDER_UNAVAILABLE", message: "短暂断开", retryable: true })).toString("base64"),
      });
    }
    return respond(complete ? { ...fixture, controlledMode: false } :
      { ...fixture, controlledMode: false, state: "SUBMITTED", allowedActions: [], revision: 10, report: undefined });
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  await cdp.send("Page.navigate", { url: origin + "/practice/?session=" + sessionId });
  const link = label => "[...document.querySelectorAll('a')].find(a => a.textContent.trim()===" + JSON.stringify(label) + ")";
  await wait(() => evaluate(cdp, "!!" + link("继续选题")), "评分等待页提供下一题入口");
  await evaluate(cdp, link("继续选题") + ".click()");
  await wait(() => catalog, "选题页");
  const before = reads;
  complete = true;
  await wait(() => evaluate(cdp, "!!" + link("查看这份报告")), "跨页面完成提醒");
  assert.ok(reads > before && failures >= 10);
  assert.equal(await evaluate(cdp, "location.pathname"), "/catalog/");
  const href = await evaluate(cdp, link("查看这份报告") + ".href");
  assert.equal(href, origin + "/report/?session=" + sessionId);
  const after = reads;
  await evaluate(cdp, "(" + buttonExpression("关闭提醒") + ").click()");
  await wait(() => evaluate(cdp, "!" + link("查看这份报告")), "手动关闭提醒");
  await sleep(3000);
  assert.equal(reads, after);
  assert.deepEqual(errors.map(String), []);
});
