import assert from "node:assert/strict";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

const PRINCIPAL_ID = "00000000-0000-4000-9000-000000000001";
const PLAN_ID = "a".repeat(64);
const SECTION = 'section[aria-label="AI 岗位追问"]';

const ACTORS = [
  {
    name: "DeepSeek API",
    actor: { provider: "openai-compatible", modelId: "deepseek-v4-flash", serviceOrigin: "https://api.deepseek.com", deepseek: true },
    costNotice: "支付 DeepSeek API 费用",
    receiverNotice: "https://api.deepseek.com",
  },
  {
    name: "ChatGPT 订阅",
    actor: { provider: "chatgpt-plan", modelId: "example-mini" },
    costNotice: "消耗 ChatGPT 套餐额度或积分",
    receiverNotice: "ChatGPT 订阅",
  },
];

function createHelpers(cdp, errors) {
  const run = expression => evaluate(cdp, expression);
  const wait = (expression, label) => waitFor(() => run(expression), label, errors);
  async function press(label, scope = "") {
    const expr = scope
      ? `[...document.querySelectorAll(${JSON.stringify(scope + " button")})].find(node => node.textContent.trim() === ${JSON.stringify(label)} && node.getClientRects().length)`
      : buttonExpression(label);
    await wait("Boolean((" + expr + ")?.getClientRects().length && !(" + expr + ").disabled)", label);
    await run("(" + expr + ").click()");
  }
  async function fill(selector, text) {
    const field = "document.querySelector(" + JSON.stringify(selector) + ")";
    await wait("Boolean(" + field + ")", selector);
    await run(field + ".focus(); " + field + ".select()");
    await cdp.send("Input.insertText", { text });
  }
  return { run, wait, press, fill };
}

for (const config of ACTORS) {
  test(`隔离浏览器（${config.name}）：逐轮预览确认、三轮回顾、局部重练防串稿、零额外外发与窄屏排版`, { timeout: 75000 }, async t => {
    const { cdp, origin, errors } = await openStaticBrowser(t, "career");
    const { run, wait, press, fill } = createHelpers(cdp, errors);
    const experience = "我用脚本排查过 synthetic-excerpt 重复记录。";
    const answers = [
      "我们完成了 synthetic-answer 数据核对。",
      "准确率提高了很多。",
      "遇到异常再沟通。",
    ];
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
      assert.doesNotMatch(request.url, /synthetic-|private-|local-drill-secret|local-practice-secret/);
      if (!url.pathname.startsWith("/api/")) {
        assert.ok(["GET", "HEAD"].includes(request.method));
        return cdp.send("Fetch.continueRequest", { requestId });
      }
      assert.equal(url.search, "");
      if (request.method === "GET") {
        assert.equal(request.postData, undefined);
        if (url.pathname === "/api/v1/me") return fulfill({
          id: PRINCIPAL_ID, kind: "account", state: "active", handle: "career-demo", statusUrl: "/api/v1/me",
          consents: ["training_notice", "text_egress"].map(purpose => ({ purpose, granted: true, noticeVersion: "1.0.0" })),
          retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
          deletion: { requested: false, state: null, requestedAt: null },
        });
        if (url.pathname === "/api/v1/auth/csrf") {
          assert.ok(authorized);
          return fulfill({ csrfToken: "synthetic-csrf", headerName: "X-CSRF-Token" });
        }
        assert.equal(url.pathname, "/api/v1/me/model-connection/capabilities");
        assert.equal(new Headers(request.headers).get("X-Expected-Principal"), PRINCIPAL_ID);
        previews++;
        return fulfill({ textPlan: { planId: "b".repeat(64), careerFollowupPlanId: PLAN_ID, actor: config.actor, judge: { provider: "mock" } } });
      }
      assert.equal(request.method, "POST");
      assert.equal(new Headers(request.headers).get("X-Expected-Principal"), PRINCIPAL_ID);
      assert.equal(url.pathname, "/api/v1/me/career-followup");
      assert.ok(authorized && requests.length < 3);
      authorized = false;
      assert.equal(new Headers(request.headers).get("X-CSRF-Token"), "synthetic-csrf");
      assert.doesNotMatch(request.postData, /private-resume|private-job|local-drill-secret|local-practice-secret/);
      const body = JSON.parse(request.postData);
      assert.equal(body.answers.length, requests.length);
      assert.deepEqual(body, {
        planId: PLAN_ID, requirement: "SQL", experience,
        answers: answers.slice(0, requests.length), confirmCost: true,
      });
      requests.push(body);
      return fulfill({
        question: `模拟问题 ${requests.length}（${config.name}）`,
        step: requests.length,
        provider: config.actor.provider,
        modelId: config.actor.modelId,
      });
    });

    await cdp.send("Page.navigate", { url: origin + "/career/" });
    await wait(textExpression("试用示例"), "初始化岗位页");
    await fill("#resume", "我使用 SQL 核对 private-resume 订单数据。\n另有 Excel 记录。");
    await fill("#job", "熟练使用 SQL、Excel 核对 private-job 订单。");
    await press("分析岗位要求");

    // 先在本地两轮专项中写草稿，验证绝不自动带入 AI 追问
    await press("开始专项演练");
    await fill("main textarea", "我填写了 local-drill-secret 本地草稿。");

    await press("开启 AI 追问");
    await wait(`document.querySelector('${SECTION} textarea')?.value === ''`, "经历必须手填");
    assert.equal(previews, 0);
    await fill(`${SECTION} textarea`, experience);
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });

    for (let step = 0; step < 3; step++) {
      await press("预览发送内容", SECTION);
      await wait(textExpression("确认发送并追问"), "展示预览");
      assert.equal(requests.length, step);
      assert.equal(await run(`(${buttonExpression("确认发送并追问")}).disabled`), true);
      assert.deepEqual(
        await run(`Array.from(document.querySelectorAll('${SECTION} dd'), el => el.textContent)`),
        ["SQL", experience, ...answers.slice(0, step)],
      );
      assert.ok(await run(textExpression(config.costNotice)));
      assert.ok(await run(textExpression(config.receiverNotice)));
      assert.ok(await run(textExpression(config.actor.modelId)));
      assert.ok(await run("document.documentElement.scrollWidth <= 360"));

      // 第 1 轮先取消预览，验证零额外外发且再次预览须重新勾选
      if (step === 0) {
        await run(`document.querySelector('${SECTION} input[type=checkbox]').click()`);
        await press("返回修改", SECTION);
        await wait(`Boolean(document.querySelector('${SECTION} textarea'))`, "返回编辑");
        assert.equal(requests.length, 0);
        await press("预览发送内容", SECTION);
        await wait(textExpression("确认发送并追问"), "重新预览");
        assert.equal(await run(`document.querySelector('${SECTION} input[type=checkbox]').checked`), false);
      }

      await run(`document.querySelector('${SECTION} input[type=checkbox]').click()`);
      authorized = true;
      await press("确认发送并追问", SECTION);
      await wait(textExpression(`模拟问题 ${step + 1}（${config.name}）`), "展示追问");
      await fill(`${SECTION} textarea`, answers[step]);
    }

    const previewsAfterThree = previews;
    assert.equal(requests.length, 3);
    assert.deepEqual(requests.map(r => r.answers.length), [0, 1, 2]);

    // 末轮完成进入“三轮问答回顾”，零额外请求
    await press("完成并回顾", SECTION);
    await wait(textExpression("三轮问答回顾"), "本页回顾");
    assert.equal(requests.length, 3);
    assert.equal(previews, previewsAfterThree);
    assert.ok(await run(textExpression("本地规则自检")));
    assert.ok(await run(textExpression("其中哪一步是你亲手完成的？")));
    assert.ok(await run(textExpression("别人能去哪里核实？当时拿什么作比较？")));
    assert.ok(await run(textExpression("什么情况会触发调整？谁来处理？")));
    assert.equal(await run(`/得分|录用率|百分位|已证实真实/.test(document.querySelector('${SECTION}').innerText)`), false);
    assert.ok(await run("document.documentElement.scrollWidth <= 360"));

    // 局部重练：先点第 1 轮写未提交草稿，再切换到第 2 轮防串稿
    const inView = `(() => {
      const rect = document.activeElement.getBoundingClientRect();
      return rect.top >= 0 && rect.bottom <= innerHeight;
    })()`;
    await run(`document.querySelectorAll('${SECTION} ol button')[0].focus()`);
    await run(`document.querySelectorAll('${SECTION} ol button')[0].click()`);
    await wait(textExpression("局部重练 · 第 1 轮"), "打开第 1 轮局部重练");
    await wait(`document.activeElement.matches("h5") && ${inView}`, "第一轮补练标题获得焦点且在当前视口内");
    assert.equal(await run(`(${buttonExpression("完成并对照")}).disabled`), true);
    await fill(`${SECTION} textarea`, "draft-leak-r1 未提交草稿");

    await run(`document.querySelectorAll('${SECTION} ol button')[1].click()`);
    await wait(textExpression("局部重练 · 第 2 轮"), "切换到第 2 轮局部重练");
    assert.equal(await run(`document.querySelector('${SECTION} textarea').value`), "");
    assert.equal(await run(textExpression("draft-leak-r1")), false);
    assert.ok(await run("document.documentElement.scrollWidth <= 360"));
    await run(`document.querySelectorAll('${SECTION} ol button')[0].click()`);
    await wait(`document.querySelector('${SECTION} textarea')?.value === "draft-leak-r1 未提交草稿"`, "同一要求切回原轮恢复补练草稿");
    await run(`document.querySelectorAll('${SECTION} ol button')[1].click()`);
    await wait(`document.querySelector('${SECTION} textarea')?.value === ""`, "回到另一轮不带入第一轮草稿");

    const supplement = "local-practice-secret 对比上周订单台账，我抽样核对 20 条退款记录，差错率从 12% 降到 3%。🙂";
    await fill(`${SECTION} textarea`, supplement);
    await press("完成并对照", SECTION);
    await wait(textExpression("局部重练对照 · 第 2 轮"), "完成新旧对照");
    assert.ok(await run(textExpression(answers[1])));
    assert.ok(await run(textExpression(supplement)));
    assert.ok(await run(`document.querySelectorAll('${SECTION} ins, ${SECTION} del').length > 0`));
    assert.ok(await run("document.documentElement.scrollWidth <= 360"));
    assert.equal(requests.length, 3);
    assert.equal(previews, previewsAfterThree);

    // 验证修改、放弃修改、返回回顾（焦点回触发按钮）以及放弃本轮补练
    await press("继续修改", SECTION);
    await wait(`Boolean(document.querySelector('${SECTION} textarea'))`, "重新进入修改");
    await fill(`${SECTION} textarea`, "准备放弃的修改内容");
    await press("放弃本次修改", SECTION);
    await wait(textExpression(supplement), "放弃修改保留原补练");
    assert.equal(await run(textExpression("准备放弃的修改内容")), false);

    await press("返回回顾", SECTION);
    await wait(`!document.body.innerText.includes("局部重练对照")`, "收起对照回三轮回顾");
    assert.equal(await run("document.activeElement?.textContent?.trim()"), "查看补充对照");
    assert.ok(await run(inView), "回到原轮时按钮应在屏内");

    await press("查看补充对照", SECTION);
    await wait(textExpression("局部重练对照 · 第 2 轮"), "再次回看对照");
    await press("放弃本轮补练", SECTION);
    await wait(`!document.body.innerText.includes("局部重练对照")`, "放弃补练");
    assert.equal(await run("document.activeElement?.textContent?.trim()"), "还想补充");
    assert.ok(await run(textExpression(answers[1])));
    assert.equal(requests.length, 3);
    assert.equal(previews, previewsAfterThree);

    // 切换岗位要求清空 AI 追问，切回时两轮本地专项草稿仍保留
    await run('document.querySelector("#career-options button[aria-pressed=false]").click()');
    await wait(textExpression("开启 AI 追问"), "切换要求清空追问");
    assert.equal(await run(textExpression(answers[0])), false);
    assert.equal(await run(textExpression("local-practice-secret")), false);
    await run('document.querySelector("#career-options button").click()');
    await wait(`document.querySelector("main textarea")?.value.includes("local-drill-secret")`, "切回恢复本地专项草稿");
    assert.equal(await run(textExpression(answers[0])), false);

    assert.equal(requests.length, 3);
    assert.equal(previews, previewsAfterThree);
    assert.equal(
      await run("[localStorage,sessionStorage].some(s => /private-|synthetic-excerpt|synthetic-answer|local-drill-secret|local-practice-secret/.test(JSON.stringify(s)))"),
      false,
    );
    assert.deepEqual(errors.map(String), []);
  });
}

test("切要求、编辑资料或退出时取消未完成追问并丢弃迟到响应，超时后可安全重新预览或退出", { timeout: 60000 }, async t => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "career");
  const { run, wait, press, fill } = createHelpers(cdp, errors);
  const actor = ACTORS[1].actor;
  const pendingFollowups = [];
  let postCount = 0;
  let mode = "hold";

  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    const fulfill = (body, code = 200) => cdp.send("Fetch.fulfillRequest", {
      requestId, responseCode: code, responseHeaders: [{ name: "Content-Type", value: "application/json" }],
      body: Buffer.from(JSON.stringify(body)).toString("base64"),
    }).catch(() => {});
    if (url.origin !== origin) {
      errors.push("页面不能直连外部服务");
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    if (!url.pathname.startsWith("/api/")) return cdp.send("Fetch.continueRequest", { requestId });
    if (request.method === "GET") {
      if (url.pathname === "/api/v1/me") return fulfill({
        id: PRINCIPAL_ID, kind: "account", state: "active", handle: "career-demo", statusUrl: "/api/v1/me",
        consents: ["training_notice", "text_egress"].map(purpose => ({ purpose, granted: true, noticeVersion: "1.0.0" })),
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
        deletion: { requested: false, state: null, requestedAt: null },
      });
      if (url.pathname === "/api/v1/auth/csrf") return fulfill({ csrfToken: "synthetic-csrf", headerName: "X-CSRF-Token" });
      if (url.pathname === "/api/v1/me/model-connection/capabilities") {
        return fulfill({ textPlan: { planId: "b".repeat(64), careerFollowupPlanId: PLAN_ID, actor, judge: { provider: "mock" } } });
      }
    }
    assert.equal(request.method, "POST");
    assert.equal(url.pathname, "/api/v1/me/career-followup");
    postCount++;
    if (mode === "timeout") {
      return fulfill({ code: "UPSTREAM_TIMEOUT", message: "raw-secret-timeout", requestId: "req-timeout", retryable: true }, 504);
    }
    pendingFollowups.push(() => fulfill({
      question: "late-response-should-never-show", step: 1, provider: actor.provider, modelId: actor.modelId,
    }));
  });

  await cdp.send("Page.navigate", { url: origin + "/career/" });
  await wait(textExpression("试用示例"), "初始化岗位页");
  await press("试用示例");
  await press("分析岗位要求");

  // 1) 请求进行中切换岗位要求 -> 取消请求，迟到响应不显示
  await press("开启 AI 追问");
  await fill(`${SECTION} textarea`, "我独立核对了重复订单。");
  await press("预览发送内容", SECTION);
  await wait(textExpression("确认发送并追问"), "等待预览");
  await run(`document.querySelector('${SECTION} input[type=checkbox]').click()`);
  await press("确认发送并追问", SECTION);
  await wait(textExpression("正在生成追问"), "等待发送态");
  await run('document.querySelector("#career-options button[aria-pressed=false]").click()');
  await wait(textExpression("开启 AI 追问"), "切要求后清空");
  for (const resolveLate of pendingFollowups.splice(0)) await resolveLate();
  assert.equal(await run(textExpression("late-response-should-never-show")), false);

  // 2) 请求进行中点“编辑资料” -> 清空追问且迟到响应不显示
  await press("开启 AI 追问");
  await fill(`${SECTION} textarea`, "我用 Excel 整理了退款清单。");
  await press("预览发送内容", SECTION);
  await wait(textExpression("确认发送并追问"), "再次预览");
  await run(`document.querySelector('${SECTION} input[type=checkbox]').click()`);
  await press("确认发送并追问", SECTION);
  await wait(textExpression("正在生成追问"), "进入发送态");
  await press("编辑资料");
  await wait(textExpression("分析岗位要求"), "回到编辑资料");
  for (const resolveLate of pendingFollowups.splice(0)) await resolveLate();
  assert.equal(await run(textExpression("late-response-should-never-show")), false);

  // 3) 超时失败：不回显上游报错原文、不自动重发、保留草稿并允许安全退出或重新预览
  mode = "timeout";
  await press("分析岗位要求");
  await press("开启 AI 追问");
  await fill(`${SECTION} textarea`, "我独立排查了异常退款。");
  await press("预览发送内容", SECTION);
  await wait(textExpression("确认发送并追问"), "超时前预览");
  await run(`document.querySelector('${SECTION} input[type=checkbox]').click()`);
  const beforeTimeout = postCount;
  await press("确认发送并追问", SECTION);
  await wait(textExpression("请求超时"), "展示超时提示");
  assert.equal(postCount, beforeTimeout + 1);
  assert.ok(await run(textExpression("可能已产生用量")));
  assert.equal(await run(textExpression("raw-secret-timeout")), false);
  assert.equal(await run(`document.querySelector('${SECTION} textarea').value`), "我独立排查了异常退款。");
  await press("退出并清空追问", SECTION);
  await wait(textExpression("开启 AI 追问"), "安全退出");
  assert.equal(postCount, beforeTimeout + 1);
  assert.deepEqual(errors.map(String), []);
});
