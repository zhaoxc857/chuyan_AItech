import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

class ServiceError extends Error {}

function practice(original = "我会及时处理。", review, service = {}) {
  const driver = createPageDriver();
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/api/client": { api: service.api, ApiError: ServiceError },
    "@/stores/auth": { useAuth: () => ({ principal: service.principal }), auth: { getPrincipal: () => service.principal } },
  } });
  const { RewritePractice } = load("components/domain/RewritePractice.tsx");
  const RoundReview = review && load("components/domain/RoundReview.tsx").RoundReview;
  let tree;
  const render = (key = "one", source = original) => {
    tree = driver.render(() => review ? React.createElement(RoundReview, review)
      : React.createElement(RewritePractice, { key, original: source }));
  };
  const nodes = (type) => findNodes(tree, n => n.type === type);
  const button = label => {
    const matches = nodes("button").filter(n => textContent(n) === label);
    assert.equal(matches.length, 1, label);
    return matches[0].props;
  };
  render();
  return {
    nodes, button, render,
    async settle() { await nextTurn(); render(); },
    text: () => textContent(tree),
    click(label) { button(label).onClick({ preventDefault() {} }); render(); },
    type(value) { nodes("textarea")[0].props.onChange({ target: { value } }); render(); },
    check(index) { nodes("input")[index].props.onChange({ target: { checked: true } }); render(); },
  };
}

test("纯不可见新稿不能查看改动，保留含组合表情的原文", () => {
  const page = practice();
  page.click("动手改写");
  page.type("\u200b\ufeff");
  assert.equal(page.button("查看改动").disabled, true);
  assert.match(page.text(), /请输入可见/);
  page.type(" 👩‍💻\n");
  assert.equal(page.button("查看改动").disabled, false);
  assert.equal(page.nodes("textarea")[0].props.value, " 👩‍💻\n");
});

function roundFixture() {
  const turns = ["收到。", "我会确认。"].map((text, i) => ({
    turnId: `t${i}`, ordinal: i + 1, question: { text: "你提到的订单项目如何验收？" },
    studentAnswer: { utteranceId: `answer${i}`, confirmedAt: "2026-01-02T00:00:00Z", text },
  }));
  const details = turns.map(({ turnId, studentAnswer }) => ({
    turnId, utterances: [{ ...studentAnswer, role: "student", segments: [{ segmentId: "s1", text: studentAnswer.text }] }],
  }));
  const ref = { utteranceId: "answer0", segmentId: "s1", quote: "收到。", startCp: 0, endCp: 3 };
  const goal = { code: "D2.2", level: 2, status: "observed", evidence: [ref], action: "问清验收人和标准。" };
  const report = { sessionId: "session-a", dimensions: [], criteria: [goal] };
  return { turns, details, report, allowRewrite: true, loading: false, simulated: true };
}

const plan = { planId: "a".repeat(64), provider: "chatgpt-plan", modelId: "example-mini" };

test("主动结束时默认复盘触发轮次，量表证据不足也能看到作答、影响和补救", () => {
  const review = roundFixture();
  review.turns.forEach((t, i) => {
    t.state = "COMPLETE";
    t.studentAnswer.text = i ? "滚开！" : "你是傻子";
  });
  review.details = [];
  review.report.criteria = [];
  review.report.quality = "insufficient";
  review.report.conversationEnd = { reason: "repeated_hostility", turn: 2, message: "这样没法谈，我先挂了。" };
  const page = practice("", review);
  assert.match(page.text(), /滚开！/);
  assert.match(page.text(), /这样没法谈，我先挂了。/);
  assert.match(page.text(), /1\s*\/\s*5/);
  assert.match(page.text(), /本机自检.*不计入整场分数/);
  assert.match(page.text(), /再次.*攻击/);
  assert.match(page.text(), /抱歉.*验收/);
  page.click("第 1 轮");
  assert.match(page.text(), /你是傻子/);
  assert.doesNotMatch(page.text(), /这样没法谈/);
  const controlled = practice("", { ...review, allowRewrite: false });
  assert.doesNotMatch(controlled.text(), /这样没法谈|本机自检|滚开/);
});
const reviewResult = { provider: plan.provider, modelId: plan.modelId, criterionCode: "D2.2", status: "observed",
  finding: "明确询问了验收责任人。", action: "再确认通过条件。", quote: "由谁验收" };
const revised = "请问由谁验收？";
function reviewFixture(overrides = {}, data = roundFixture()) {
  const calls = [];
  const service = {
    principal: { id: "a", kind: "account" },
    api: {
      rewritePlan: async session => { calls.push(["GET", session]); return plan; },
      reviewRewrite: async (session, body) => { calls.push(["POST", session, body]); return reviewResult; },
      ...overrides,
    },
  };
  const page = practice(undefined, data, service);
  page.click("动手改写");
  page.type(revised);
  page.click("查看改动");
  return { page, calls, data, service };
}

async function submitReview(page) {
  page.click("AI 复评新稿");
  await page.settle();
  page.click("确认发送并复评");
  await page.settle();
}

function comparisonPanel(page) {
  return page.nodes("div").find(node => node.props["aria-label"] === "同一指标的证据对照");
}

test("对照自选支撑句与 AI 短引，重选不再发请求，改动后不沿用旧位置", async () => {
  const { page, calls } = reviewFixture();
  const draft = "  🧭我先整理材料。\r\n请问由谁验收？  ";
  page.type(draft);
  page.click("查看改动");
  page.click("🧭我先整理材料。");
  await submitReview(page);
  assert.match(page.text(), /你选了第 1 句，AI 引用了第 2 句/);
  assert.ok(page.button("定位到新稿引文末尾"));
  page.click("请问由谁验收？");
  assert.match(page.text(), /你和 AI 都选中了第 2 句/);
  page.click("请问由谁验收？");
  assert.doesNotMatch(page.text(), /你和 AI|你选了第/);
  assert.equal(calls.length, 2);
  assert.deepEqual(Object.keys(calls[1][2]).sort(), ["confirmCost", "criterionCode", "draft", "planId", "utteranceId"]);
  page.type(draft + "谢谢。");
  assert.doesNotMatch(page.text(), /新稿点评|定位到新稿引文/);
});

test("跳过支撑句也能看到该指标的追问，并在动笔前了解反馈何时清空", async () => {
  const { page, calls } = reviewFixture();
  await submitReview(page);
  assert.match(page.text(), /对方可能想问.*时间或条件限制/s);
  assert.doesNotMatch(page.text(), /你选了第|你和 AI/);
  assert.match(page.text(), /修改新稿、切换指标或收起改写区.*清空这次反馈/);
  page.type(revised + "最晚周五吗？");
  assert.doesNotMatch(page.text(), /对方可能想问|清空这次反馈/);
  assert.equal(calls.length, 2);
});

test("短引重复、横跨两句、未观察到均不猜测对应句，未核定位时只返回编辑", async () => {
  for (const quote of ["收到。", "到。请问", undefined]) {
    const { page } = reviewFixture({ reviewRewrite: async () => ({
      ...reviewResult, quote, status: quote ? "observed" : "not_observed",
    }) });
    page.type("收到。请问由谁验收？收到。");
    page.click("查看改动");
    page.click("请问由谁验收？");
    await submitReview(page);
    assert.doesNotMatch(page.text(), /你和 AI|AI 引用了第/);
    if (quote !== "到。请问") assert.ok(page.button("继续修改新稿"));
    if (!quote) assert.match(page.text(), /你选的第 2 句/);
  }
});

test("同一指标对照只用本轮已定位引文，支持多段、重复文字与码点，不增加发送字段", async () => {
  const data = roundFixture();
  const current = data.details[0].utterances[0];
  const original = "收到。🧭收到。周五再谈。";
  current.text = data.turns[0].studentAnswer.text = original;
  current.segments = [
    { segmentId: "s1", text: "收到。", startCp: 0, endCp: 3 },
    { segmentId: "s2", text: "🧭收到。", startCp: 3, endCp: 7 },
    { segmentId: "s3", text: "周五再谈。", startCp: 7, endCp: 12 },
  ];
  const goal = data.report.criteria[0];
  const first = goal.evidence[0];
  const second = { ...first, segmentId: "s2", startCp: 1, endCp: 4 };
  const third = { ...first, segmentId: "s3", startCp: 0, endCp: 2, quote: "周五" };
  goal.evidence = [second, second, third, { ...third, startCp: 1, quote: "伪引文" },
    { ...first, utteranceId: "answer1", quote: "我会确认。", endCp: 5 }];
  data.report.criteria.unshift(
    { ...goal, code: "D1.1", level: 1, action: "", evidence: [first] },
    { ...goal, code: "D3.1", level: 3, action: "另一项建议", evidence: [{ ...third, quote: "再谈", startCp: 2, endCp: 4 }] },
  );
  const { page, calls } = reviewFixture({}, data);
  assert.equal(comparisonPanel(page), undefined);
  assert.match(page.text(), /本轮改写目标 · D2\.2.*只改写上方本轮原话/s);
  assert.doesNotMatch(page.text(), /问清验收人和标准/);
  await submitReview(page);
  const panel = comparisonPanel(page);
  assert.ok(panel);
  const side = label => findNodes([panel], n => n.props["aria-label"] === label)[0];
  const quotes = label => findNodes([side(label)], n => n.type === "blockquote").map(textContent);
  assert.deepEqual(quotes("原答引文"), ["“收到。”", "“周五”"]);
  assert.deepEqual(quotes("新稿引文"), ["“由谁验收”"]);
  assert.doesNotMatch(textContent(panel), /伪引文|我会确认|另一项建议/);
  assert.match(page.text(), /待补信息与建议.*再确认通过条件/);
  assert.doesNotMatch(page.text(), /已达标|已提升|进步了|分数提高/);
  const locations = findNodes([side("原答引文")], n => n.type === "mark");
  assert.deepEqual(locations.map(textContent), ["收到。", "周五"]);
  const contexts = findNodes([side("原答引文")], n => n.type === "details");
  const excerpt = findNodes([contexts[0]], n => n.type === "p")[0];
  assert.equal(excerpt.children[0], "收到。🧭", "原答同文两处，标记应落在第二处");
  assert.deepEqual(calls, [["GET", "session-a"], ["POST", "session-a", {
    planId: plan.planId, utteranceId: "answer0", criterionCode: "D2.2", draft: revised, confirmCost: true,
  }]]);
  goal.evidence = [first];
  page.render();
  assert.equal(comparisonPanel(page), undefined, "同一指标的原答依据改变后不能复用上次复评");
  assert.ok(page.button("AI 复评新稿"));
});

test("多个引文无法对应点评时说明核验限制，不声称用户没有写到", async () => {
  const { page } = reviewFixture({ reviewRewrite: async () => ({
    ...reviewResult, quote: undefined, status: "not_observed",
    finding: "评审引用了多段新稿，无法确认点评对应哪一句，已省略。",
    action: "本地自练建议 · 在承诺之前先问一句，哪些期限或条件不能变？",
  }) });
  page.click(revised);
  await submitReview(page);
  assert.match(page.text(), /单项练习反馈 · D2.2.*主动确认关键限制.*多段新稿.*本地自练建议/s);
  assert.doesNotMatch(page.text(), /证据不足|没找到足够的依据/);
});

test("新稿按评审使用的换行和 Unicode 规范定位，仍只提交输入的新稿", async () => {
  const draft = "  🧭核对\r\nCafe\u0301 标准。  ";
  let sent;
  const { page } = reviewFixture({
    reviewRewrite: async (session, body) => { sent = body.draft; return { ...reviewResult, quote: "Café 标准" }; },
  });
  page.type(draft);
  page.click("查看改动");
  await submitReview(page);
  const updated = findNodes([comparisonPanel(page)], n => n.props["aria-label"] === "新稿引文")[0];
  const context = findNodes([updated], n => n.type === "details")[0];
  assert.equal(context.props.open, true, "默认带出引文前后的条件和限定语");
  assert.ok(page.button("继续修改新稿"), "规范化会改变偏移时不猜测光标位置");
  assert.equal(textContent(findNodes([context], n => n.type === "p")[0]), "🧭核对\nCafé 标准。");
  assert.equal(textContent(findNodes([context], n => n.type === "mark")[0]), "Café 标准");
  assert.equal(sent, draft);
});

test("复评不把相同引文当作改善，重复短引不猜位置，修改或换轮后清空前一稿", async () => {
  const { page } = reviewFixture({ reviewRewrite: async () => ({ ...reviewResult, quote: "收到。" }) });
  for (const draft of ["收到。请问由谁验收？", "收到。收到。请告知验收人。"]) {
    page.type(draft);
    assert.equal(comparisonPanel(page), undefined);
    page.click("查看改动");
    assert.equal(comparisonPanel(page), undefined);
    await submitReview(page);
    const panel = comparisonPanel(page);
    assert.ok(panel);
    const updated = findNodes([panel], n => n.props["aria-label"] === "新稿引文")[0];
    assert.match(page.text(), /引文相同/);
    assert.doesNotMatch(page.text(), /已达标|已提升|进步了|分数提高/);
    const repeated = draft.startsWith("收到。收到。");
    assert.equal(findNodes([updated], n => n.type === "mark").length, repeated ? 0 : 1);
    assert.equal(textContent(updated).includes("多次出现"), repeated);
  }
  page.click("第 2 轮");
  assert.equal(comparisonPanel(page), undefined);
});

test("新稿点评仅重复引文时保留两边证据、重复位置提醒和建议，另标本地提示", async () => {
  for (const finding of [reviewResult.quote, "模型只复述了原话，未解释该项判断。"]) {
    const { page } = reviewFixture({ reviewRewrite: async () => ({ ...reviewResult, finding }) });
    page.type(revised + revised);
    page.click("查看改动");
    await submitReview(page);
    const text = page.text();
    assert.ok(comparisonPanel(page));
    assert.match(text, /原答引文.*新稿引文.*由谁验收.*多次出现/);
    assert.match(text, /本地提示.*建议/);
    assert.ok(text.includes(reviewResult.action));
    assert.doesNotMatch(text, /新稿点评|模型只复述了原话|已提升/);
  }
});

test("本地自检无模型请求，AI 复评须先读费用说明再确认，双击只交一次新稿", async () => {
  const { page, calls } = reviewFixture();
  page.click(revised);
  page.check(0);
  assert.deepEqual(calls, []);
  page.click("AI 复评新稿");
  await page.settle();
  assert.deepEqual(calls, [["GET", "session-a"]]);
  for (const word of ["ChatGPT 订阅", "example-mini", "套餐额度", "本轮问题", "单项评分标准", "原答", "音频", "简历片段", "完整报告"]) {
    assert.ok(page.text().includes(word), word);
  }
  assert.equal(page.text().match(/你提到的订单项目如何验收？/g).length, 2, "确认时须再次展示将发送的题面");
  page.click("取消复评");
  assert.doesNotMatch(page.text(), /确认发送并复评/);
  page.click("AI 复评新稿");
  await page.settle();
  const confirm = page.button("确认发送并复评");
  confirm.onClick({});
  confirm.onClick({});
  await page.settle();
  assert.equal(calls.length, 3);
  assert.deepEqual(calls[2], ["POST", "session-a", {
    planId: "a".repeat(64), utteranceId: "answer0", criterionCode: "D2.2", draft: revised, confirmCost: true,
  }]);
  assert.match(page.text(), /单项练习反馈 · D2\.2/);
  assert.match(page.text(), /不计分/);
  assert.ok(page.nodes("blockquote").some(node => textContent(node).includes(reviewResult.quote)));
  assert.ok(page.text().includes(reviewResult.action));
  assert.ok(page.text().includes(reviewResult.finding));
  assert.equal(page.nodes("input")[0].props.checked, true);
  page.click("动手改写");
  page.click("动手改写");
  assert.doesNotMatch(page.text(), /单项练习反馈|确认发送并复评/);
  assert.equal(page.nodes("textarea")[0].props.value, revised);
});

test("证据不足仅给建议，未配置或身份与引文校验失败时不展示可疑内容", async () => {
  let config = null;
  let result;
  const { page } = reviewFixture({
    rewritePlan: async () => { if (!config) throw Error("private-key"); return config; },
    reviewRewrite: async () => result,
  });
  page.click("AI 复评新稿");
  await page.settle();
  assert.ok(page.nodes("a").some(n => n.props.href === "/account#model-connections"));
  assert.doesNotMatch(page.text(), /private-key|确认发送并复评/);
  for (const bad of [{ provider: "mock" }, { planId: "bad" }, { modelId: "sk-must-not-show" }]) {
    config = { ...plan, ...bad };
    page.click("AI 复评新稿");
    await page.settle();
    assert.doesNotMatch(page.text(), /确认发送并复评|sk-must-not-show/);
  }
  config = { ...plan, provider: "openai-compatible", serviceOrigin: "https://judge.example.invalid" };
  const review = async () => {
    page.click("AI 复评新稿");
    await page.settle();
    assert.match(page.text(), /OpenAI 兼容接口[\s\S]*API 费用/);
    page.click("确认发送并复评");
    await page.settle();
  };
  for (const mismatch of [{ provider: "mock" }, { modelId: "m2" }, { criterionCode: "D2.3" }, { quote: "杜撰的引文" }, { quote: "" }]) {
    result = { ...reviewResult, provider: config.provider, ...mismatch };
    await review();
    assert.doesNotMatch(page.text(), /单项练习反馈|杜撰|明确询问/);
  }
  result = { ...reviewResult, provider: config.provider, status: "not_observed", finding: "缺少依据。", quote: undefined };
  await review();
  assert.match(page.text(), /没有可单独核对的新稿引文.*缺少依据/);
  assert.match(page.text(), /再确认通过条件/);
  const panel = comparisonPanel(page);
  assert.ok(panel);
  assert.deepEqual(findNodes([panel], n => n.type === "blockquote").map(textContent), ["“收到。”"]);
  assert.match(textContent(panel), /新稿引文.*没有可单独核对的新稿引文/);
});

test("兼容接口确认前展示实际接收地址并支持账号已配置的多层型号，历史显示保持保守", async () => {
  let config;
  const { page } = reviewFixture({ rewritePlan: async () => config });
  const { publicModelLabel } = createSourceLoader()("lib/actor-source.ts");
  const longest = "team/".repeat(24) + "qwen@dev";
  for (const [modelId, serviceOrigin] of [
    ["qwen@prod", "https://judge.example.invalid"],
    ["team/region/deployments/qwen", "http://127.0.0.1:11434"],
    [longest, "http://[::1]:8080"],
    ["qwen@prod", "http://localhost:9000"],
  ]) {
    config = { ...plan, provider: "openai-compatible", modelId, serviceOrigin };
    page.click("AI 复评新稿");
    await page.settle();
    assert.ok(page.text().includes(serviceOrigin), serviceOrigin);
    assert.ok(page.text().includes(modelId), modelId);
    assert.ok(page.button("确认发送并复评"));
    assert.equal(publicModelLabel(modelId), "型号未记录");
    page.click("取消复评");
  }
});

test("缺少接收地址、含私密字段、非本机明文服务或不可信模型名时不允许确认发送", async () => {
  let config;
  const { page } = reviewFixture({ rewritePlan: async () => config });
  const byok = { ...plan, provider: "openai-compatible", serviceOrigin: "https://judge.example.invalid" };
  for (const serviceOrigin of [undefined, "", "http://judge.example.invalid", "http://127.0.0.1.example.invalid",
    "https://user:private@judge.example.invalid", "https://judge.example.invalid/private",
    "https://judge.example.invalid?private", "https://judge.example.invalid#private"]) {
    config = { ...byok, serviceOrigin };
    page.click("AI 复评新稿");
    await page.settle();
    assert.doesNotMatch(page.text(), /确认发送并复评|private|example\.invalid/);
  }
  for (const bad of [
    { ...plan, serviceOrigin: "https://unexpected.example.invalid" },
    { ...byok, modelId: "team/".repeat(24) + "qwen@prod" },
    { ...byok, modelId: "qwen@sk-private" },
    { ...byok, modelId: "https://unexpected.example.invalid" },
  ]) {
    config = bad;
    page.click("AI 复评新稿");
    await page.settle();
    assert.doesNotMatch(page.text(), /确认发送并复评|private|example\.invalid/);
  }
});

test("套餐限额时可核对用量，管理页面不会重发新稿", async () => {
  let opens = 0;
  let reviews = 0;
  const { page } = reviewFixture({
    chatgptUsage: async () => { opens++; },
    reviewRewrite: async () => {
      reviews++;
      throw Object.assign(new ServiceError("private"), {
        status: 503, retryable: false, code: "PROVIDER_UNAVAILABLE",
        details: [{ field: "provider", issue: "chatgpt_usage_limit" }],
      });
    },
  });
  page.click("AI 复评新稿");
  await page.settle();
  page.click("管理用量");
  await page.settle();
  assert.equal(opens, 1);
  assert.equal(reviews, 0);
  page.click("确认发送并复评");
  await page.settle();
  assert.match(page.text(), /套餐用量暂不可用/);
  assert.doesNotMatch(page.text(), /private|未重复发送|暂无可用的评审模型/);
  page.click("管理用量");
  await page.settle();
  assert.equal(opens, 2);
  assert.equal(reviews, 1);
});

test("套餐用量查询中断时不提示限额或重新登录，复评不重发", async () => {
  let calls = 0;
  const { page } = reviewFixture({
    reviewRewrite: async () => {
      calls++;
      throw Object.assign(new ServiceError("private"), {
        status: 503, retryable: false, code: "PROVIDER_UNAVAILABLE",
        details: [{ field: "provider", issue: "chatgpt_usage_unavailable" }],
      });
    },
  });
  page.click("AI 复评新稿");
  await page.settle();
  page.click("确认发送并复评");
  await page.settle();
  assert.match(page.text(), /暂时无法查询 ChatGPT 套餐用量/);
  assert.doesNotMatch(page.text(), /用量限制|重新登录|private/);
  assert.equal(calls, 1);
});

test("模型未配置可进入账号设置，失败不重发，停止等待后忽略旧响应", async () => {
  let configured = false;
  let sent = 0;
  let resolveLate;
  const { page } = reviewFixture({
    rewritePlan: async () => {
      if (!configured) throw Object.assign(new ServiceError("private"), { status: 503, retryable: false });
      return plan;
    },
    reviewRewrite: async () => {
      if (++sent === 1) throw Object.assign(new ServiceError("private"), { status: 503, retryable: false });
      return new Promise(resolve => { resolveLate = resolve; });
    },
  });
  page.click("AI 复评新稿");
  await page.settle();
  assert.match(page.text(), /暂无可用的评审模型/);
  assert.ok(page.nodes("a").some(n => n.props.href === "/account#model-connections"));
  configured = true;
  page.click("AI 复评新稿");
  await page.settle();
  page.click("确认发送并复评");
  await page.settle();
  assert.equal(sent, 1);
  assert.match(page.text(), /可能已产生用量/);
  assert.doesNotMatch(page.text(), /private|确认发送并复评/);
  page.click("AI 复评新稿");
  await page.settle();
  assert.equal(sent, 1);
  page.click("确认发送并复评");
  page.click("停止等待");
  resolveLate(reviewResult);
  await page.settle();
  assert.equal(sent, 2);
  assert.doesNotMatch(page.text(), /单项练习反馈/);
  assert.ok(page.button("AI 复评新稿"));
});

test("改文或失去核验目标不再授权，迟到的反馈无法跨稿或跨账号显示", async () => {
  let resolveReview;
  const { page, service, data } = reviewFixture({
    reviewRewrite: () => new Promise(resolve => { resolveReview = resolve; }),
  });
  page.click("AI 复评新稿");
  await page.settle();
  page.type("收到！");
  page.click("查看改动");
  assert.doesNotMatch(page.text(), /AI 复评新稿|确认发送并复评/);
  page.type(revised);
  page.click("查看改动");
  page.click("AI 复评新稿");
  await page.settle();
  page.click("确认发送并复评");
  page.type(revised + "我来跟进。");
  page.click("查看改动");
  resolveReview(reviewResult);
  await page.settle();
  assert.doesNotMatch(page.text(), /单项练习反馈|确认发送并复评/);
  page.click("AI 复评新稿");
  await page.settle();
  data.details[0].utterances[0].confirmed = false;
  page.render();
  assert.doesNotMatch(page.text(), /AI 复评新稿|确认发送并复评/);
  data.details[0].utterances[0].confirmed = true;
  page.render();
  page.click("AI 复评新稿");
  await page.settle();
  service.principal = { id: "b", kind: "account" };
  page.render();
  assert.doesNotMatch(page.text(), /确认发送并复评|已选第|由谁验收/);
});

test("改写以本轮有核验引文及建议的最低等级薄弱项为目标，不借用其他轮或无效引文", () => {
  const data = roundFixture();
  const goal = data.report.criteria[0];
  const ref = goal.evidence[0];
  data.report.criteria = [
    { ...goal, code: "D1.1", level: 3, action: "先说结论。" },
    { ...goal, code: "D1.2", level: 1, action: "说明原因。", evidence: [{ ...ref, endCp: 2 }] },
    { ...goal, code: "D1.3", level: 1, action: "说出依据。", evidence: [{ ...ref, utteranceId: "answer1", quote: "我会确认。", endCp: 5 }] },
    { ...goal, code: "D2.1", level: 1, action: "  " },
    goal,
  ];
  const page = practice(undefined, data);
  page.click("动手改写");
  assert.match(page.text(), /本轮改写目标 · D2\.2 主动确认关键限制问清验收人和标准。/);
  assert.equal(page.text().match(/本轮改写目标/g).length, 1);
  page.click("第 2 轮");
  page.click("动手改写");
  assert.match(page.text(), /本轮改写目标 · D1\.3 使用事实支撑且表达简洁说出依据。/);
  assert.doesNotMatch(page.text(), /验收人/);
});

test("只有实质改动可选新稿支撑句，自查不增加评分，改动、换轮或证据失效清除选择", () => {
  const data = roundFixture();
  const page = practice(undefined, data);
  const choices = () => page.nodes("div").find(n => n.props["aria-label"] === "选择新稿中的支撑句");
  page.click("动手改写");
  for (const draft of ["收到。", " 收到！"]) {
    page.type(draft);
    page.click("查看改动");
    assert.equal(choices(), undefined);
  }
  const first = "我抽查3.5%的记录。";
  const second = "请问谁来验收，按什么标准？";
  const draft = first + "\n" + second;
  page.type(draft);
  page.click("查看改动");
  assert.ok(choices());
  assert.deepEqual(findNodes([choices()], n => n.type === "button").map(textContent), [first, second]);
  page.click(first);
  assert.equal(page.button(first)["aria-pressed"], true);
  page.click(second);
  assert.equal(page.button(first)["aria-pressed"], false);
  assert.equal(page.button(second)["aria-pressed"], true);
  assert.match(page.text(), /已选第 2 句/);
  assert.match(page.text(), /本人.*不.*AI 复评/);
  assert.doesNotMatch(page.text(), /已达标|已提升|加分/);
  assert.equal(page.nodes("input").length, 3);
  page.click(second);
  assert.equal(page.button(second)["aria-pressed"], false);
  page.click(first);
  page.type(draft + "我来跟进。");
  assert.equal(choices(), undefined);
  page.click("查看改动");
  assert.equal(page.button(first)["aria-pressed"], false);
  page.click(first);
  data.details[0].utterances[0].confirmed = false;
  page.render();
  assert.equal(choices(), undefined);
  assert.doesNotMatch(page.text(), /本轮改写目标/);
  data.details[0].utterances[0].confirmed = true;
  page.render();
  assert.equal(page.button(first)["aria-pressed"], false);
  page.click(first);
  page.click("第 2 轮");
  page.click("第 1 轮");
  page.click("动手改写");
  assert.equal(page.nodes("textarea")[0].props.value, "");
  assert.equal(choices(), undefined);
});

test("受控记录不开放改写，无有效弱项或缺少建议时仍可通用自检", () => {
  const data = roundFixture();
  const goal = data.report.criteria[0];
  data.report.criteria = [
    { ...goal, level: 4 }, { ...goal, code: "D1.1", level: undefined },
    { ...goal, code: "D1.2", status: "not_observed" }, { ...goal, code: "D1.3", action: "  " },
    { ...goal, code: "D2.3", level: 0 }, { ...goal, code: "D4.2", evidence: [] },
  ];
  const page = practice(undefined, data);
  page.click("动手改写");
  page.type("我来跟进。");
  page.click("查看改动");
  assert.doesNotMatch(page.text(), /本轮改写目标|支撑句/);
  assert.equal(page.nodes("input").length, 3);
  data.allowRewrite = false;
  data.report.criteria = [goal];
  page.render();
  assert.doesNotMatch(page.text(), /动手改写|本轮改写目标|改写自检/);
});

test("改写区默认折叠，使用本轮原话起稿，折叠保留新稿，换轮不串稿", () => {
  const page = practice();
  const toggle = page.button("动手改写");
  assert.equal(toggle["aria-expanded"], false);
  assert.equal(page.nodes("textarea").length, 0);
  page.click("动手改写");
  assert.equal(page.button("动手改写")["aria-expanded"], true);
  assert.ok(page.nodes("div").some(n => n.props.id === toggle["aria-controls"]));
  const field = page.nodes("textarea")[0].props;
  assert.equal(field.value, "");
  assert.ok(page.nodes("label").some(n => n.props.htmlFor === field.id && textContent(n) === "我的新稿"));
  assert.ok(field["aria-describedby"]);
  assert.match(page.text(), /不上传.*不保存.*不改变.*得分/);
  assert.equal(page.button("查看改动").disabled, true);
  page.click("从原话开始");
  assert.equal(page.nodes("textarea")[0].props.value, "我会及时处理。");
  page.type("我会在今天内回电。");
  page.click("动手改写");
  page.click("动手改写");
  assert.equal(page.nodes("textarea")[0].props.value, "我会在今天内回电。");
  page.render("two", "第二轮");
  assert.equal(page.button("动手改写")["aria-expanded"], false);
  assert.doesNotMatch(page.text(), /回电|及时处理/);
});

test("改写按指标核对限制条件，不复用无关的通用动作提示", () => {
  const page = practice(undefined, roundFixture());
  page.click("动手改写");
  page.type("请问最晚要在几点前交付？");
  page.click("查看改动");
  assert.match(page.text(), /我先问清了影响承诺的限制/);
  assert.doesNotMatch(page.text(), /我解释了这样做的原因/);
});

test("公开的每个行为都有听者问题与独立自检", () => {
  const load = createSourceLoader({});
  const { CRITERION_NAMES } = load("lib/practice-tips.ts");
  const { coachFor } = load("lib/training-coach.ts");
  const prompts = new Set();
  for (const code of Object.keys(CRITERION_NAMES)) {
    const { listener, checks } = coachFor(code);
    assert.match(listener, /？$/);
    assert.ok(checks.length >= 2 && checks.length <= 3 && checks.every(({ label, prompt }) => label && prompt));
    prompts.add(listener);
  }
  assert.equal(prompts.size, 18);
  assert.deepEqual(coachFor("__proto__"), coachFor("unknown"));
  assert.match(coachFor("D4.2").listener, /方案/);
  assert.ok(coachFor("D4.2").checks.some(({ label, prompt }) => /相同标准|比较/.test(label + prompt)));
  const d62 = coachFor("D6.2").checks.map(({ label, prompt }) => label + prompt).join(" ");
  assert.match(d62, /负责|谁/);
  assert.match(d62, /时间|期限/);
  assert.match(d62, /交付/);
});

test("切换改写指标时更新自检并清空已勾选项，保留当前新稿", () => {
  const data = roundFixture();
  const ref = data.report.criteria[0].evidence[0];
  data.report.criteria.push({
    code: "D6.2", level: 3, status: "observed", evidence: [ref], action: "说明负责人与交付时间。",
  });
  const page = practice(undefined, data);
  page.click("动手改写");
  page.type("请问最晚在周四几点前由我发给您？");
  page.click("查看改动");
  assert.match(page.text(), /我先问清了影响承诺的限制/);
  page.click("请问最晚在周四几点前由我发给您？");
  page.check(0);
  assert.equal(page.nodes("input")[0].props.checked, true);
  page.nodes("select")[0].props.onChange({ target: { value: "D6.2" } });
  page.render();
  assert.equal(page.nodes("textarea")[0].props.value, "请问最晚在周四几点前由我发给您？");
  assert.doesNotMatch(page.text(), /我先问清了影响承诺的限制/);
  assert.match(page.text(), /负责|截止时间/);
  assert.ok(page.nodes("input").every((node) => !node.props.checked));
  page.nodes("select")[0].props.onChange({ target: { value: "D2.2" } });
  page.render();
  assert.doesNotMatch(page.text(), /已选第/);
  assert.ok(page.nodes("input").every((node) => !node.props.checked), "返回旧指标时不复活旧自检");
});

test("空白、原话、只改标点都不给出改善判断或自检进度", () => {
  const page = practice();
  page.click("动手改写");
  page.type(" 　\n ");
  assert.equal(page.button("查看改动").disabled, true);
  for (const [value, message] of [["我会及时处理。", /与原话相同/], ["我会 及时\n处理！", /空格或标点/]]) {
    page.type(value);
    page.click("查看改动");
    assert.match(page.text(), message);
    assert.equal(page.nodes("input").length, 0);
    assert.doesNotMatch(page.text(), /改写自检|已改善|已提升|加分/);
  }
});

test("逐字改动可核对，勾选只影响自检，修改后撤销过时反馈", () => {
  const page = practice("我会今天处理。");
  page.click("动手改写");
  page.type("我会明天处理。");
  page.click("查看改动");
  assert.match(page.text(), /改动对照/);
  assert.equal(textContent(page.nodes("del")), "今");
  assert.equal(textContent(page.nodes("ins")), "明");
  assert.match(page.text(), /改写自检/);
  assert.equal(page.nodes("input").length, 3);
  for (let i = 0; i < 3; i++) {
    assert.equal(page.nodes("input")[i].props.type, "checkbox");
    page.check(i);
    assert.equal(page.nodes("input")[i].props.checked, true);
  }
  assert.match(page.text(), /不看稿/);
  page.type("我会先确认具体时间。");
  assert.equal(page.nodes("ins").length, 0);
  assert.doesNotMatch(page.text(), /改写自检|不看稿/);
  page.click("查看改动");
  assert.ok(page.nodes("input").every(n => !n.props.checked));
});

test("清空需明确确认，保留或继续编辑会撤销清空意图", () => {
  const page = practice();
  page.click("动手改写");
  page.type("新稿");
  page.click("查看改动");
  page.click("清空新稿");
  page.click("保留新稿");
  assert.equal(page.nodes("textarea")[0].props.value, "新稿");
  assert.match(page.text(), /改动对照/);
  page.click("清空新稿");
  page.type("继续改");
  assert.doesNotMatch(page.text(), /确认清空/);
  page.click("清空新稿");
  page.click("确认清空");
  assert.equal(page.nodes("textarea")[0].props.value, "");
  assert.match(page.text(), /我会及时处理/);
  assert.doesNotMatch(page.text(), /改动对照|改写自检/);
});

test("多处修改与表情按完整字符对照，两边都可还原", () => {
  const { compareRewrite } = createSourceLoader()("lib/rewrite-diff.ts");
  for (const [original, draft] of [
    ["先了解需求，再通知同事。", "先核实需求，再联系同事。"],
    ["我来负责", "明天由我来负责"],
    ["我来负责记录", "我来负责"],
    ["👩‍🔧在场", "👩‍💻在场"],
    ["a".repeat(1500), "b".repeat(1500)],
  ]) {
    const result = compareRewrite(original, draft);
    assert.equal(result.kind, "changed");
    const reconstruct = exclude => result.parts.filter(p => p.op !== exclude).map(p => p.text).join("");
    assert.equal(reconstruct("add"), original);
    assert.equal(reconstruct("remove"), draft);
    if (original.includes("👩")) assert.equal(result.parts.find(p => p.op === "add").text, "👩‍💻");
  }
});

test("按字符计数，超长新稿提示删减且不截断，短化后可继续核对", () => {
  const page = practice("明天复查。");
  page.click("动手改写");
  const draft = "📅".repeat(1500);
  page.type(draft + "日");
  assert.match(page.text(), /精简 1 个字/);
  assert.equal(page.nodes("textarea")[0].props.value, draft + "日");
  assert.equal(page.nodes("textarea")[0].props["aria-invalid"], true);
  assert.equal(page.button("查看改动").disabled, true);
  page.type(draft);
  assert.equal(page.button("查看改动").disabled, false);
  page.click("查看改动");
  assert.equal(textContent(page.nodes("ins")), draft);
});

test("读屏用户能区分删去和新增，粘贴的标签始终按文字显示", () => {
  const page = practice("原答");
  page.click("动手改写");
  page.type("<i>改写</i>");
  page.click("查看改动");
  assert.equal(page.nodes("i").length, 0);
  assert.equal(textContent(page.nodes("ins")), "<i>改写</i>");
  const cues = page.nodes("span").filter(n => n.props.className === "sr-only").map(textContent);
  assert.ok(cues.some(text => text.includes("删去")));
  assert.ok(cues.some(text => text.includes("新增")));
});

test("DeepSeek 复评余额不足时保留改写，不显示错误原文", async () => {
  const { page } = reviewFixture({
    rewritePlan: async () => ({ ...plan, provider: "openai-compatible", modelId: "deepseek-v4-pro",
      serviceOrigin: "https://api.deepseek.com", deepseek: true }),
    reviewRewrite: async () => {
      throw Object.assign(new ServiceError("private"), {
        status: 503, retryable: false, code: "PROVIDER_UNAVAILABLE",
        details: [{ field: "provider", issue: "deepseek_balance" }],
      });
    },
  });
  page.click("AI 复评新稿");
  await page.settle();
  page.click("确认发送并复评");
  await page.settle();
  assert.match(page.text(), /DeepSeek API 余额不足/);
  assert.doesNotMatch(page.text(), /private|管理用量/);
  assert.equal(page.nodes("textarea")[0].props.value, revised);
});
