import assert from "node:assert/strict";
import test from "node:test";
import { behaviorFixture } from "./behavior-fixture.mjs";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

test("换题原话按需读取，错引时两边都隐藏，重试后可查看上下文并回到对应报告", { timeout: 45000 }, async t => {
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
  for (const side of [original, later]) {
    const path = "/api/v1/sessions/" + side.session.sessionId;
    records.set(path, side.session);
    records.set(path + "/report", side.report);
    for (const detail of side.details) records.set(path + "/turns/" + detail.turnId, detail);
  }
  let invalid = true;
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
    if (path === "/api/v1/me/practice-notes" || path.startsWith("/api/v1/sessions/")) {
      assert.equal(new Headers(request.headers).get("X-Expected-Principal"), "owner");
      assert.equal(url.search, "");
      assert.equal(request.postData, undefined);
      if (path.startsWith("/api/v1/sessions/")) reads.push(path);
    }
    if (invalid && path.endsWith("/later/report")) payload.criteria[0].evidence[0].quote = "错引内容";
    return cdp.send("Fetch.fulfillRequest", {
      requestId, responseCode: 200, responseHeaders: [{ name: "Content-Type", value: "application/json" }],
      body: Buffer.from(JSON.stringify(payload)).toString("base64"),
    });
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
  assert.deepEqual(reads, []);
  assert.ok(await run(textExpression("D6.3 风险与闭环")));
  assert.ok(await run(textExpression("说清验证标准、下次同步时间")));
  await press(open);
  await wait(textExpression("暂时无法核对两次作答"), "原话错引");
  assert.doesNotMatch(await run("document.body.textContent"), /我稍后跟进|核对验收单|错引内容/);
  assert.equal(reads.length, 6);
  invalid = false;
  await press("重试");
  await wait(textExpression("查看换题报告"), "换题原话核验通过");
  assert.equal(reads.length, 12);
  assert.equal(reads.some(path => path.endsWith("original-turn-1")), false);
  const panel = "document.getElementById((" + buttonExpression("收起换题对照") + ").getAttribute('aria-controls'))";
  const evidence = await run(panel + ".innerText");
  for (const text of ["原题 · C01 客户催进度", "换题 · P04 新人进度出现风险", "本地模拟评审", "ChatGPT 订阅评审",
    "客户催进度，你会怎么做？", "新人进度出现风险，你会怎么做？", "“我稍后跟进”", "“我会核对验收单，明早同步”"]) {
    assert.ok(evidence.includes(text), text);
  }
  assert.doesNotMatch(await run(panel + ".textContent"), /未选中|不应显示|不应带入|73\.4|评级|分数|提升了/);
  assert.doesNotMatch(await run("document.body.textContent"), /private-local-draft/);
  assert.deepEqual(await run("Array.from(" + panel + ".querySelectorAll('a'), a => [a.textContent, a.search + a.hash])"), [
    ["查看原题报告", "?session=original&utterance=answer-02&criterion=D6.3#report-rounds"],
    ["查看换题报告", "?session=later&utterance=answer-01&criterion=D6.3#report-rounds"],
  ]);
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: true });
  await run(panel + ".querySelector('summary').click()");
  await wait(textExpression("💬我稍后跟进。"), "展开整轮作答");
  await wait("document.documentElement.scrollWidth <= 360", "窄屏不溢出");
  await press("收起换题对照");
  await wait(textExpression(open), "收起对照");
  assert.doesNotMatch(await run("document.body.textContent"), /我稍后跟进|核对验收单/);
  note.planned = false;
  await press("刷新复练记录");
  await wait("!" + "(" + textExpression(open) + ") && " + "(" + textExpression("本机草稿 · D6.3") + ")", "仅存草稿不出现换题对照");
  assert.equal(reads.length, 12);
  assert.equal(await run("[localStorage, sessionStorage].some(s => /private-local-draft|我稍后跟进|核对验收单/.test(JSON.stringify(s)))"), false);
  assert.deepEqual(errors.map(String), []);
});
