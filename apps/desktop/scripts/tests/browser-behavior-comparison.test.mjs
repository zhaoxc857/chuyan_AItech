import assert from "node:assert/strict";
import test from "node:test";
import { setTimeout as sleep } from "node:timers/promises";
import { behaviorFixture } from "./behavior-fixture.mjs";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

test("稳定首屏只读 1 次本机计划、展开前跨场原话 0 次；取消迟到回执不显示；错引隐藏两侧、重试恢复、键盘返回与窄屏适配", { timeout: 60000 }, async t => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "home");
  const { original, later, note } = behaviorFixture();
  const records = new Map([
    ["/api/v1/me", { id: "owner", kind: "account", state: "active", handle: "demo", consents: [],
      retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" }, deletion: { requested: false } }],
    ["/api/v1/sessions", { items: [], nextCursor: null }],
    ["/api/v1/me/progress", { series: [], incomparable: [], recommendations: [], baseline: null, notice: "" }],
    ["/api/v1/me/practice-notes", { items: [note] }],
  ]);
  const reads = [];
  let noteListRequests = 0;
  for (const side of [original, later]) {
    const path = "/api/v1/sessions/" + side.session.sessionId;
    records.set(path, side.session);
    records.set(path + "/report", side.report);
    for (const detail of side.details) records.set(path + "/turns/" + detail.turnId, detail);
  }
  let invalid = true;
  let holdLaterReport = false;
  let releaseLaterReport = null;
  let laterReportPaused = null;
  let heldRequestAborted = false;

  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    const path = url.pathname;
    if (url.origin !== origin || !["GET", "HEAD"].includes(request.method)) {
      errors.push("只允许同源只读请求");
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    assert.doesNotMatch(decodeURIComponent(request.url), /private-local-draft|稍后跟进|核对验收单/);
    if (!path.startsWith("/api/")) return cdp.send("Fetch.continueRequest", { requestId });
    assert.ok(records.has(path), path);
    const payload = structuredClone(records.get(path));
    if (path === "/api/v1/me/practice-notes") {
      noteListRequests++;
      assert.equal(new Headers(request.headers).get("X-Expected-Principal"), "owner");
      assert.equal(url.search, "");
      assert.equal(request.postData, undefined);
    }
    let wasHeld = false;
    if (path.startsWith("/api/v1/sessions/")) {
      assert.equal(new Headers(request.headers).get("X-Expected-Principal"), "owner");
      assert.equal(url.search, "");
      assert.equal(request.postData, undefined);
      reads.push(path);
      if (holdLaterReport && path.endsWith("/later/report")) {
        holdLaterReport = false;
        wasHeld = true;
        await new Promise(resolve => {
          releaseLaterReport = resolve;
          laterReportPaused?.();
        });
      }
    }
    if (invalid && path.endsWith("/later/report")) payload.criteria[0].evidence[0].quote = "错引内容";
    try {
      return await cdp.send("Fetch.fulfillRequest", {
        requestId, responseCode: 200, responseHeaders: [{ name: "Content-Type", value: "application/json" }],
        body: Buffer.from(JSON.stringify(payload)).toString("base64"),
      });
    } catch (error) {
      if (wasHeld && /Invalid InterceptionId/i.test(String(error))) {
        heldRequestAborted = true;
        return;
      }
      throw error;
    }
  });

  const run = expression => evaluate(cdp, expression);
  const wait = (expression, label) => waitFor(() => run(expression), label, errors);
  async function press(label) {
    const button = "(" + buttonExpression(label) + ")";
    await wait("Boolean(" + button + "?.getClientRects().length && !" + button + ".disabled)", label);
    await run(button + ".click()");
  }

  const open = "对照换题原话 · P04";
  await cdp.send("Page.navigate", { url: origin + "/home/" });
  await wait(textExpression(open), "复练计划已匹配");
  // 等待首屏稳定，核实真实浏览器中只请求 1 次计划列表且未提前拉取任何跨场原话
  await wait(textExpression("近 7 天有效练习"), "统计区已渲染");
  await sleep(150);
  assert.equal(noteListRequests, 1, "稳定首屏仅发出 1 次 GET /me/practice-notes");
  assert.deepEqual(reads, [], "未主动展开前跨场原话请求必须为 0");
  assert.equal(await run(`[...document.querySelectorAll('a, button')].filter(el => el.className.includes('bg-primary') && el.className.includes('text-on-primary')).length`), 1, "首屏仅一个主操作");
  assert.equal(await run(`[...document.querySelectorAll('button')].filter(b => b.textContent.trim() === ${JSON.stringify(open)}).length`), 1, "对照入口不重复渲染");
  assert.ok(await run(textExpression("D6.3 风险与闭环")));
  assert.ok(await run(textExpression("约定验证、下一次沟通或升级")));
  assert.ok(await run(textExpression("说清验证标准、下次同步时间")));
  assert.doesNotMatch(await run("document.body.textContent"), /private-local-draft|我稍后跟进|核对验收单/);

  // 取消在途读取后的迟到回复不显示双侧原话
  invalid = false;
  holdLaterReport = true;
  const paused = new Promise(resolve => { laterReportPaused = resolve; });
  await press(open);
  await paused;
  await press("收起换题对照");
  await wait(textExpression(open), "取消加载并收起");
  releaseLaterReport();
  await sleep(150);
  assert.equal(heldRequestAborted, true, "收起时浏览器真实中止了在途跨场报告请求");
  assert.equal(await run("(" + buttonExpression(open) + ")?.getAttribute('aria-expanded')"), "false");
  assert.doesNotMatch(await run("document.body.textContent"), /我稍后跟进|核对验收单/);

  // 错引时隐藏双侧，重试后正常核验并展示同一项自检问题
  const readsBeforeInvalid = reads.length;
  invalid = true;
  await press(open);
  await wait(textExpression("暂时无法核对两次作答"), "原话错引");
  assert.doesNotMatch(await run("document.body.textContent"), /我稍后跟进|核对验收单|错引内容/);
  assert.equal(await run(textExpression("我的自评")), false);
  assert.equal(reads.length - readsBeforeInvalid, 6);

  invalid = false;
  await press("重试");
  await wait(textExpression("查看换题报告"), "换题原话核验通过");
  assert.equal(reads.length - readsBeforeInvalid, 12);
  assert.equal(reads.some(path => path.endsWith("original-turn-1")), false);

  const panel = "document.getElementById((" + buttonExpression("收起换题对照") + ").getAttribute('aria-controls'))";
  const evidence = await run(panel + ".innerText");
  for (const text of [
    "同一项自检 · D6.3 约定验证、下一次沟通或升级",
    "原题 · C01 客户催进度",
    "换题 · P04 新人进度出现风险",
    "本地模拟评审",
    "ChatGPT 订阅评审",
    "客户催进度，你会怎么做？",
    "新人进度出现风险，你会怎么做？",
    "“我稍后跟进”",
    "“我会核对验收单，明早同步”",
  ]) {
    assert.ok(evidence.includes(text), text);
  }
  assert.doesNotMatch(await run(panel + ".textContent"), /未选中|不应显示|不应带入|73\.4|评级|分数|提升了/);
  assert.doesNotMatch(await run("document.body.textContent"), /private-local-draft/);
  assert.deepEqual(await run("Array.from(" + panel + ".querySelectorAll('a'), a => [a.textContent, a.search + a.hash])"), [
    ["查看原题报告", "?session=original&utterance=answer-02&criterion=D6.3#report-rounds"],
    ["查看换题报告", "?session=later&utterance=answer-01&criterion=D6.3#report-rounds"],
  ]);

  // 360px 窄屏展开完整作答无横向溢出
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: true });
  await run(panel + ".querySelector('summary').click()");
  await wait(textExpression("💬我稍后跟进。"), "展开整轮作答");
  await wait("document.documentElement.scrollWidth <= 360", "窄屏不溢出");

  // 选一项即可自评，结果不重新请求两场数据，也不保存至浏览器存储。
  const selfCheck = panel + ".querySelectorAll('select')[1]";
  const readsBeforeCheck = reads.length;
  assert.ok(await run(selfCheck + ".labels[0].innerText.includes('下一次同步进度的时间')"));
  await run(`(() => {
    const field = ${selfCheck};
    field.focus();
    field.selectedIndex = [...field.options].findIndex(o => o.text === "仅换题找到");
    field.dispatchEvent(new Event("change", { bubbles: true }));
  })()`);
  await wait(panel + ".querySelector('[role=status]')?.innerText.includes('给出明确的下次同步时间点')", "反馈指向用户选中的同步时间");
  assert.ok(await run("document.activeElement === " + selfCheck));
  assert.equal(await run("document.documentElement.scrollWidth <= 360"), true);
  assert.equal(reads.length, readsBeforeCheck);
  assert.equal(noteListRequests, 1);
  assert.equal(await run("[localStorage, sessionStorage].some(s => /我约定了下一次同步进度的时间|仅换题找到/.test(JSON.stringify(s)))"), false);

  // 键盘 Escape 收起对照，焦点回到触发按钮
  await run(panel + ".querySelector('a').focus()");
  await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  await wait(textExpression(open), "Escape 收起对照");
  assert.equal(await run("document.activeElement?.textContent?.trim()"), open, "收起后焦点回到触发按钮");
  assert.doesNotMatch(await run("document.body.textContent"), /我稍后跟进|核对验收单/);

  // 用户在视口下沿展开时，让收起按钮和对照开头一起可见。
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 440, deviceScaleFactor: 1, mobile: true });
  const trigger = "(" + buttonExpression(open) + ")";
  await run(trigger + ".scrollIntoView({ block: 'end' })");
  await press(open);
  await wait(textExpression("查看换题报告"), "窄屏再次核验完成");
  assert.deepEqual(await run("Array.from(" + panel + ".querySelectorAll('select'), field => field.value)"), ["", "", ""]);
  assert.equal(await run(panel + ".querySelector('[role=status]').textContent"), "");
  await sleep(100);
  assert.equal(await run("document.activeElement?.textContent?.trim()"), "收起换题对照");
  assert.ok(await run("document.activeElement.getBoundingClientRect().top >= 0"));
  assert.ok(await run(panel + ".firstElementChild.getBoundingClientRect().bottom <= innerHeight"), "展开后应看见自检问题");
  await press("收起换题对照");

  // 读取期间切换焦点，回包不能把用户拉回已离开的对照区域。
  holdLaterReport = true;
  const delayed = new Promise(resolve => { laterReportPaused = resolve; });
  await press(open);
  await delayed;
  const refresh = "(" + buttonExpression("刷新") + ")";
  await run(refresh + ".focus()");
  releaseLaterReport();
  await wait(textExpression("查看换题报告"), "移焦后完成核验");
  await sleep(100);
  assert.equal(await run("document.activeElement === " + refresh), true);
  assert.ok(await run(refresh + ".getBoundingClientRect().top >= 0 && " + refresh + ".getBoundingClientRect().bottom <= innerHeight"));
  await press("收起换题对照");

  // 移除计划后保留草稿且不再出现换题对照，不新增跨场读取
  const readsBeforeUnplan = reads.length;
  note.planned = false;
  await press("刷新复练记录");
  await wait("!" + "(" + textExpression(open) + ") && " + "(" + textExpression("本机草稿 · D6.3") + ")", "仅存草稿不出现换题对照");
  assert.equal(reads.length, readsBeforeUnplan);
  assert.equal(noteListRequests, 2, "手动刷新后总计读取 2 次本机计划");
  assert.equal(await run("[localStorage, sessionStorage].some(s => /private-local-draft|我稍后跟进|核对验收单/.test(JSON.stringify(s)))"), false);
  assert.deepEqual(errors.map(String), []);
});

test("访客与无账号或非本机模式下不请求本机复练计划，首屏窄屏与长中文不溢出", { timeout: 60000 }, async t => {
  for (const scenario of [
    {
      name: "访客账号",
      settings: { version: 2, theme: "light", mode: "live", apiBaseUrl: "" },
      meStatus: 200,
      meBody: { id: "guest-1", kind: "guest", state: "active", handle: "访客", consents: [],
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" }, deletion: { requested: false } },
      expectText: "先讲清你做了什么",
    },
    {
      name: "无登录账号",
      settings: { version: 2, theme: "light", mode: "live", apiBaseUrl: "" },
      meStatus: 401,
      meBody: { code: "UNAUTHENTICATED", message: "未登录", requestId: "req-1", retryable: false },
      expectText: null,
    },
    {
      name: "非本机同源设置（非同源 API 地址）",
      settings: { version: 2, theme: "light", mode: "live", apiBaseUrl: "http://127.0.0.1:9/api/v1" },
      meStatus: 200,
      meBody: { id: "owner", kind: "account", state: "active", handle: "remote-user", consents: [],
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" }, deletion: { requested: false } },
      expectText: "超长中文情境名称",
      openSession: {
        sessionId: "long-1",
        state: "OPEN",
        hasReport: false,
        scenarioStableKey: "c03",
        scenarioTitle: "超长中文情境名称🌟在高压客户交付沟通中同步风险边界与升级节奏",
        createdAt: "2026-01-01T12:00:00Z",
        updatedAt: "2026-01-02T12:00:00Z",
        revision: 1,
      },
    },
  ]) {
    await t.test(scenario.name, async st => {
      const { cdp, origin, errors } = await openStaticBrowser(st, "home");
      await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
        source: `localStorage.setItem('career-sim.desktop.settings', ${JSON.stringify(JSON.stringify(scenario.settings))});`,
      });
      let noteListRequests = 0;
      const crossReads = [];
      await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
      cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
        const url = new URL(request.url);
        const path = url.pathname;
        if (!["GET", "HEAD"].includes(request.method)) {
          errors.push("只允许只读请求");
          return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
        }
        if (url.origin === origin && !path.startsWith("/api/")) {
          return cdp.send("Fetch.continueRequest", { requestId });
        }
        if (path === "/api/v1/me/practice-notes") {
          noteListRequests++;
          errors.push("非合格本机账号不应请求 /me/practice-notes");
        }
        if (path.startsWith("/api/v1/sessions/")) {
          crossReads.push(path);
          errors.push("不应请求跨场会话详情");
        }
        if (path === "/api/v1/me") {
          return cdp.send("Fetch.fulfillRequest", {
            requestId,
            responseCode: scenario.meStatus,
            responseHeaders: [
              { name: "Content-Type", value: "application/json" },
              { name: "Access-Control-Allow-Origin", value: origin },
              { name: "Access-Control-Allow-Credentials", value: "true" },
            ],
            body: Buffer.from(JSON.stringify(scenario.meBody)).toString("base64"),
          });
        }
        if (path === "/api/v1/sessions") {
          const payload = { items: scenario.openSession ? [scenario.openSession] : [], nextCursor: null };
          return cdp.send("Fetch.fulfillRequest", {
            requestId,
            responseCode: 200,
            responseHeaders: [
              { name: "Content-Type", value: "application/json" },
              { name: "Access-Control-Allow-Origin", value: origin },
              { name: "Access-Control-Allow-Credentials", value: "true" },
            ],
            body: Buffer.from(JSON.stringify(payload)).toString("base64"),
          });
        }
        if (path === "/api/v1/me/progress") {
          const payload = { series: [], incomparable: [], recommendations: [], baseline: null, notice: "" };
          return cdp.send("Fetch.fulfillRequest", {
            requestId,
            responseCode: 200,
            responseHeaders: [
              { name: "Content-Type", value: "application/json" },
              { name: "Access-Control-Allow-Origin", value: origin },
              { name: "Access-Control-Allow-Credentials", value: "true" },
            ],
            body: Buffer.from(JSON.stringify(payload)).toString("base64"),
          });
        }
        return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
      });

      const run = expression => evaluate(cdp, expression);
      const wait = (expression, label) => waitFor(() => run(expression), label, errors);
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: true });
      await cdp.send("Page.navigate", { url: origin + "/home/" });
      if (scenario.expectText) {
        await wait(textExpression(scenario.expectText), scenario.name + "渲染完成");
        await sleep(150);
        assert.equal(await run("document.documentElement.scrollWidth <= 360"), true, "360px 窄屏无横向溢出");
        assert.doesNotMatch(await run("document.body.textContent"), /我的复练计划与草稿|对照换题原话/);
      } else {
        await sleep(300);
        assert.doesNotMatch(await run("document.body?.textContent ?? ''"), /我的复练计划与草稿|对照换题原话/);
      }
      assert.equal(noteListRequests, 0, scenario.name + "不得请求本机计划");
      assert.deepEqual(crossReads, [], scenario.name + "不得请求跨场原话");
      assert.deepEqual(errors.map(String), []);
    });
  }
});
