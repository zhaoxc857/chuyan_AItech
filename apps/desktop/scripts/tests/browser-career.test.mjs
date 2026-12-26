import assert from "node:assert/strict";
import test from "node:test";
import { evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

function installLocalOnlyFetch(cdp, origin, errors) {
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin || !["GET", "HEAD"].includes(request.method) || request.postData || url.search.includes("proof-private") ||
       (url.pathname.startsWith("/api/") && url.pathname !== "/api/v1/me")) {
      errors.push("不应出现网络外发、业务提交或额外查询");
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    if (url.pathname !== "/api/v1/me") return cdp.send("Fetch.continueRequest", { requestId });
    return cdp.send("Fetch.fulfillRequest", {
      requestId, responseCode: 200,
      responseHeaders: [{ name: "Content-Type", value: "application/json" }],
      body: Buffer.from(JSON.stringify({
        id: "11111111-1111-4111-8111-111111111111", kind: "account", handle: "career-demo", state: "active", consents: [], statusUrl: "/api/v1/me",
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" }, deletion: { requested: false, state: null, requestedAt: null },
      })).toString("base64"),
    });
  });
}

// 岗位页在下一帧把焦点交给新标题。等待该交互完成，避免同一帧内连续模拟切换、输入和重练。
async function waitForAnalysis(cdp, errors) {
  await waitFor(() => evaluate(cdp, 'document.activeElement?.matches("main h2") && document.activeElement.innerText.includes("选择一个面试重点")'),
    "分析后聚焦面试重点", errors);
}

async function selectRequirement(cdp, errors, index) {
  const button = index == null ? 'document.querySelector("#career-options button[aria-pressed=false]")'
    : `document.querySelectorAll("#career-options button")[${index}]`;
  await evaluate(cdp, `(() => { const target = ${button}; target.focus(); target.click(); })()`);
  await waitFor(() => evaluate(cdp, 'document.activeElement?.id === "career-focus"'), "切换要求后聚焦当前能力项", errors);
}

test("岗位训练全程在本机完成，切换能力项隔离且可恢复，窄屏可用", { timeout: 60000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "career");
  const wait = (f, label) => waitFor(f, label, errors);
  const visible = s => evaluate(cdp, textExpression(s));
  const press = async name => {
    const node = `[...document.querySelectorAll('main button, [role=dialog] button')].find(b=>b.getClientRects().length && b.innerText.trim()===${JSON.stringify(name)} && !b.disabled)`;
    await wait(() => evaluate(cdp, `Boolean(${node})`), name);
    await evaluate(cdp, `(${node}).click()`);
  };
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  installLocalOnlyFetch(cdp, origin, errors);

  await cdp.send("Page.navigate", { url: origin + "/career/" });
  await press("试用示例");
  await press("分析岗位要求");
  await waitForAnalysis(cdp, errors);
  await wait(() => visible("简历依据"), "匹配明细");
  const count = await evaluate(cdp, 'document.querySelectorAll("#career-options button").length');
  assert.ok(count >= 2);
  const initialIndex = await evaluate(cdp, '[...document.querySelectorAll("#career-options button")].findIndex(b => b.getAttribute("aria-pressed") === "true")');
  assert.ok(initialIndex >= 0);
  await press("开始专项演练");
  for (const [answer, label] of [
    ["我分析了 proof-private 日志并核对双方记录。", "回答第 1 轮"],
    ["我会请项目同事复核，周五一起检查结果。", "查看练习反馈"],
  ]) {
    await wait(() => evaluate(cdp, 'Boolean(document.querySelector("main textarea"))'), "本轮输入框");
    await evaluate(cdp, 'document.querySelector("main textarea").focus()');
    await cdp.send("Input.insertText", { text: answer });
    await press(label);
  }
  await wait(() => visible("两轮对照"), "完成反馈");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 760, deviceScaleFactor: 1, mobile: true });
  assert.ok(await evaluate(cdp, "document.documentElement.scrollWidth<=360"));

  // 切到另一项：隔离不串稿
  await selectRequirement(cdp, errors);
  await wait(() => visible("开始专项演练"), "另一能力项");
  assert.equal(await visible("proof-private"), false);

  // 切回原项：两轮专项演练仍保留且可恢复
  await selectRequirement(cdp, errors, initialIndex);
  await wait(() => visible("两轮对照"), "切回恢复两轮专项");
  assert.equal(await visible("proof-private"), true);
  assert.ok(await evaluate(cdp, "document.documentElement.scrollWidth<=360"));

  // 从对照底部重练，以及只写有第一轮草稿时重练，都应返回可见的首轮题目。
  for (const firstDraft of [false, true]) {
    if (firstDraft) {
      await evaluate(cdp, 'document.querySelector("main textarea").focus()');
      await cdp.send("Input.insertText", { text: "待重新整理的说明" });
    }
    await press("重新练习");
    await wait(() => visible("确认重练"), "展示重练确认");
    await evaluate(cdp, '[...document.querySelectorAll("button")].find(b => b.innerText === "确认重练").focus()');
    await press("确认重练");
    await wait(() => evaluate(cdp, 'document.querySelector("main textarea")?.value === ""'), "重练清空回答");
    await wait(() => evaluate(cdp, `(() => {
      const title = document.activeElement;
      const rect = title.getBoundingClientRect();
      return title.matches("h4") && title.innerText.includes("第 1 轮") && rect.top >= 0 && rect.bottom <= innerHeight;
    })()`), "重新练习后首轮标题在屏内且持有焦点");
  }

  await press("清空资料");
  await press("确认清空");
  await wait(() => evaluate(cdp, 'document.querySelector("#resume")?.value === "" && document.querySelector("#job")?.value === ""'), "清空输入");
  assert.equal(await evaluate(cdp, '[localStorage, sessionStorage].some(s => JSON.stringify(s).includes("proof-private"))'), false);
  assert.deepEqual(errors.map(String), []);
});

test("无匹配依据、多人分工模糊与同句重复在 360px 窄屏清晰提示且不打分不背书", { timeout: 60000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "career");
  const wait = (f, label) => waitFor(f, label, errors);
  const visible = s => evaluate(cdp, textExpression(s));
  const press = async name => {
    const node = `[...document.querySelectorAll('main button, [role=dialog] button')].find(b=>b.getClientRects().length && b.innerText.trim()===${JSON.stringify(name)} && !b.disabled)`;
    await wait(() => evaluate(cdp, `Boolean(${node})`), name);
    await evaluate(cdp, `(${node}).click()`);
  };
  const fill = async (selector, text) => {
    await wait(() => evaluate(cdp, `Boolean(document.querySelector(${JSON.stringify(selector)}))`), selector);
    await evaluate(cdp, `document.querySelector(${JSON.stringify(selector)}).focus()`);
    await cdp.send("Input.insertText", { text });
  };

  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  installLocalOnlyFetch(cdp, origin, errors);
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 760, deviceScaleFactor: 1, mobile: true });
  await cdp.send("Page.navigate", { url: origin + "/career/" });
  await wait(() => visible("试用示例"), "初始化页面");

  await fill("#resume", "我们团队用 SQL 核对了订单，没有写过其他工具。");
  await fill("#job", "熟悉 SQL 和 Python，能够独立整理业务报表。");
  await press("分析岗位要求");
  await waitForAnalysis(cdp, errors);
  await wait(() => visible("团队线索，个人分工待核对"), "团队分工待核对");
  assert.ok(await visible("0 项简历依据，2 项待核对"));
  assert.ok(await evaluate(cdp, "document.documentElement.scrollWidth<=360"));

  // 切到无匹配依据的 Python 项并做两轮重复回答
  const retainedFocus = await evaluate(cdp, `new Promise(resolve => {
    const from = document.querySelector("#career-options button[aria-pressed=true]");
    const next = document.querySelector("#career-options button[aria-pressed=false]");
    next.focus();
    next.click();
    // 下一帧到来前用户已将焦点移回上一项，不应被延迟的标题定位拉走。
    from.focus();
    requestAnimationFrame(() => resolve(document.activeElement === from));
  })`);
  assert.ok(retainedFocus, "切换要求的延迟定位不能抢走后续焦点");
  await wait(() => visible("暂未找到直接描述"), "无匹配依据提示");
  await press("开始专项演练");
  for (const label of ["回答第 1 轮", "查看练习反馈"]) {
    await wait(() => evaluate(cdp, 'Boolean(document.querySelector("main textarea"))'), "输入重复回答");
    await evaluate(cdp, 'document.querySelector("main textarea").focus()');
    await cdp.send("Input.insertText", { text: "我计划用脚本核对订单数据。" });
    await press(label);
  }
  await wait(() => visible("两轮回答内容重复"), "同句重复提醒");
  assert.equal(await evaluate(cdp, "/得分|录用率|百分位/.test(document.querySelector('main').innerText)"), false);
  assert.ok(await evaluate(cdp, "document.documentElement.scrollWidth<=360"));
  assert.deepEqual(errors.map(String), []);
});
