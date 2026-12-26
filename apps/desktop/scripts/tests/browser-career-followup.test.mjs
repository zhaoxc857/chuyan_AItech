import assert from "node:assert/strict";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

test("隔离浏览器逐轮确认岗位追问，仅外发选中要求和手填片段，切换后不留稿", { timeout: 45000 }, async t => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "career");
  const planId = "a".repeat(64);
  const actor = { provider: "openai-compatible", modelId: "deepseek-v4-flash", serviceOrigin: "https://api.deepseek.com", deepseek: true };
  const experience = "我用脚本排查过 synthetic-excerpt 重复记录。";
  const answers = ["我写了 synthetic-answer 去重规则。", "抽样核对 20 条。", "遇到撤单会单独复核。"];
  const requests = [];
  let authorized = false;
  let previews = 0;

  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    const fulfill = body => cdp.send("Fetch.fulfillRequest", {
      requestId, responseCode: 200, responseHeaders: [{ name: "Content-Type", value: "application/json" }],
      body: Buffer.from(JSON.stringify(body)).toString("base64"),
    });
    if (url.origin !== origin) {
      errors.push("页面不能直连外部服务");
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    assert.doesNotMatch(request.url, /synthetic-|private-/);
    if (!url.pathname.startsWith("/api/")) {
      assert.ok(["GET", "HEAD"].includes(request.method));
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    assert.equal(url.search, "");
    if (request.method === "GET") {
      assert.equal(request.postData, undefined);
      if (url.pathname === "/api/v1/me") return fulfill({
        id: "00000000-0000-4000-9000-000000000001", kind: "account", state: "active", handle: "career-demo", statusUrl: "/api/v1/me",
        consents: ["training_notice", "text_egress"].map(purpose => ({ purpose, granted: true, noticeVersion: "1.0.0" })),
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
        deletion: { requested: false, state: null, requestedAt: null },
      });
      if (url.pathname === "/api/v1/auth/csrf") {
        assert.ok(authorized);
        return fulfill({ csrfToken: "synthetic-csrf", headerName: "X-CSRF-Token" });
      }
      assert.equal(url.pathname, "/api/v1/me/model-connection/capabilities");
      assert.equal(new Headers(request.headers).get("X-Expected-Principal"), "00000000-0000-4000-9000-000000000001");
      previews++;
      return fulfill({ textPlan: { planId: "b".repeat(64), careerFollowupPlanId: planId, actor, judge: { provider: "mock" } } });
    }
    assert.equal(request.method, "POST");
    assert.equal(new Headers(request.headers).get("X-Expected-Principal"), "00000000-0000-4000-9000-000000000001");
    assert.equal(url.pathname, "/api/v1/me/career-followup");
    assert.ok(authorized && requests.length < 3);
    authorized = false;
    assert.equal(new Headers(request.headers).get("X-CSRF-Token"), "synthetic-csrf");
    const body = JSON.parse(request.postData);
    assert.deepEqual(body, { planId, requirement: "SQL", experience, answers: answers.slice(0, requests.length), confirmCost: true });
    requests.push(body);
    return fulfill({ question: "模拟问题 " + requests.length, step: requests.length, provider: actor.provider, modelId: actor.modelId });
  });

  const section = 'section[aria-label="AI 岗位追问"]';
  const run = expression => evaluate(cdp, expression);
  const wait = (expression, label) => waitFor(() => run(expression), label, errors);
  async function press(label) {
    const button = buttonExpression(label);
    await wait("Boolean((" + button + ")?.getClientRects().length && !(" + button + ").disabled)", label);
    await run("(" + button + ").click()");
  }
  async function fill(selector, text) {
    const field = "document.querySelector(" + JSON.stringify(selector) + ")";
    await wait("Boolean(" + field + ")", selector);
    await run(field + ".select()");
    await cdp.send("Input.insertText", { text });
  }

  await cdp.send("Page.navigate", { url: origin + "/career/" });
  await wait(textExpression("试用示例"), "初始化岗位页");
  await fill("#resume", "我使用 SQL 核对 private-resume 订单数据。\n另有 Excel 记录。");
  await fill("#job", "熟练使用 SQL、Excel 核对 private-job 订单。");
  await press("分析岗位要求");
  await press("开启 AI 追问");
  await wait("document.querySelector('" + section + " textarea')?.value === ''", "经历必须手填");
  assert.equal(previews, 0);
  await fill(section + " textarea", experience);
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
  for (let step = 0; step < 3; step++) {
    await press("预览发送内容");
    await wait(textExpression("确认发送并追问"), "展示预览");
    assert.equal(previews, step + 1);
    assert.equal(requests.length, step);
    assert.equal(await run("(" + buttonExpression("确认发送并追问") + ").disabled"), true);
    assert.deepEqual(await run("Array.from(document.querySelectorAll('" + section + " dd'), el => el.textContent)"),
      ["SQL", experience, ...answers.slice(0, step)]);
    assert.ok(await run(textExpression("支付 DeepSeek API 费用")));
    assert.ok(await run("document.documentElement.scrollWidth <= 360"));
    await run("document.querySelector('" + section + " input[type=checkbox]').click()");
    authorized = true;
    await press("确认发送并追问");
    await wait(textExpression("模拟问题 " + (step + 1)), "展示追问");
    await fill(section + " textarea", answers[step]);
  }
  await press("完成并回顾");
  await wait(textExpression("三轮问答回顾"), "本页回顾");
  assert.equal(requests.length, 3);
  assert.equal(previews, 3);
  assert.ok(await run(textExpression(answers[2])));
  await run('document.querySelector("#career-options button[aria-pressed=false]").click()');
  await wait(textExpression("开启 AI 追问"), "切换要求清空追问");
  assert.equal(await run(textExpression(answers[0])), false);
  assert.equal(await run("[localStorage,sessionStorage].some(s => /private-|synthetic-excerpt|synthetic-answer/.test(JSON.stringify(s)))"), false);
  assert.deepEqual(errors.map(String), []);
});
