import assert from "node:assert/strict";
import test from "node:test";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const planId = "a".repeat(64);
const chat = { provider: "chatgpt-plan", modelId: "example-mini" };
const deepseek = {
  provider: "openai-compatible", modelId: "deepseek-v4-flash",
  deepseek: true, serviceOrigin: "https://api.deepseek.com",
};
const user = {
  id: "synthetic", kind: "account",
  consents: ["training_notice", "text_egress"].map(purpose => ({ purpose, granted: true })),
};

class MockApiError extends Error {
  constructor(status, code, message = "错误") {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function practice(options = {}) {
  const driver = createPageDriver();
  const calls = [];
  const state = {
    local: true, mode: "live", user, skill: "SQL",
    plan: { planId: "b".repeat(64), careerFollowupPlanId: planId, actor: chat, judge: { provider: "mock" } },
    reply: input => ({
      provider: state.plan.actor.provider, modelId: state.plan.actor.modelId,
      question: "请举例说明 " + input.answers.length, step: input.answers.length + 1,
    }),
  };
  const api = {
    async modelConnectionCapabilities() {
      calls.push("plan");
      return { textPlan: state.plan };
    },
    async careerFollowup(input, signal) {
      calls.push(input);
      return state.reply(input, signal);
    },
  };
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/api/client": { api, ApiError: MockApiError, canManageModelConnection: () => state.local },
    "@/lib/settings": { useSettings: () => ({ mode: state.mode }) },
    "@/stores/auth": { useAuth: () => ({ principal: state.user }), auth: { getPrincipal: () => state.user } },
  } });
  const { CareerFollowup } = load("components/domain/CareerFollowup.tsx");
  const render = () => driver.render(() => React.createElement(CareerFollowup, {
    skill: state.skill,
    ...(options.stableKey ? {} : { key: state.user.id + state.skill }),
  }));
  const nodes = type => findNodes(render(), n => n.type === type);
  const button = label => {
    const matches = nodes("button").filter(n => textContent(n) === label);
    assert.equal(matches.length, 1, label);
    return matches[0].props;
  };
  const buttons = label => nodes("button").filter(n => textContent(n) === label).map(n => n.props);
  const click = label => button(label).onClick({ preventDefault() {} });
  const type = (value, field = "textarea") => nodes(field)[0].props.onChange({ target: { value } });
  const settle = () => new Promise(resolve => setImmediate(resolve));
  return {
    state, calls, nodes, button, buttons, click, type, settle,
    text: () => textContent(render()),
    accept: () => nodes("input")[0].props.onChange({ target: { checked: true } }),
    async preview() { click("预览发送内容"); await settle(); },
    async send() { this.accept(); click("确认发送并追问"); await settle(); },
    async finishThreeRounds(answers = ["我们完成了数据核对。", "准确率提高了很多。", "遇到异常再沟通。"]) {
      click("开启 AI 追问");
      type("我参与了订单核对项目。");
      for (let step = 0; step < 3; step++) {
        if (step) type(answers[step - 1]);
        await this.preview();
        await this.send();
      }
      type(answers[2]);
      click("完成并回顾");
    },
  };
}

test("岗位追问只开放给本机已授权账号，手动预览前没有任何请求，字数按码点核算", () => {
  const p = practice();
  for (const patch of [{ local: false }, { mode: "mock" }, { user: { ...user, kind: "guest" } },
    ...user.consents.map(c => ({ user: { ...user, consents: [c] } }))]) {
    Object.assign(p.state, { local: true, mode: "live", user }, patch);
    assert.doesNotMatch(p.text(), /开启 AI 追问/);
  }
  p.state.user = user;
  assert.match(p.text(), /不计入标准成绩和研究记录/);
  p.click("开启 AI 追问");
  assert.equal(p.nodes("input")[0].props.value, "SQL");
  assert.equal(p.nodes("textarea")[0].props.value, "");
  assert.equal(p.nodes("textarea")[0].props.autoComplete, "off");
  for (const invalid of ["", "　 ", "\u200B\uFEFF", "🙂".repeat(601)]) {
    p.type(invalid);
    assert.equal(p.button("预览发送内容").disabled, true);
  }
  p.type("🙂".repeat(599) + "答");
  p.type("　", "input");
  assert.equal(p.button("预览发送内容").disabled, true);
  p.type("文".repeat(241), "input");
  assert.equal(p.button("预览发送内容").disabled, true);
  p.type("文".repeat(240), "input");
  assert.equal(p.button("预览发送内容").disabled, false);
  p.state.skill = "Excel";
  p.click("开启 AI 追问");
  assert.equal(p.nodes("input")[0].props.value, "Excel");
  assert.equal(p.nodes("textarea")[0].props.value, "");
  assert.deepEqual(p.calls, []);
});

for (const action of ["取消预览", "撤销勾选", "成功", "失败", "停止等待"]) {
  test("旧的发送确认在" + action + "后失效，不得重复报送或扣费", async () => {
    const p = practice();
    p.click("开启 AI 追问");
    p.type("我核对过账单。");
    await p.preview();
    p.accept();
    const submit = p.button("确认发送并追问").onClick;
    if (action === "取消预览") p.click("返回修改");
    else if (action === "撤销勾选") p.nodes("input")[0].props.onChange({ target: { checked: false } });
    else {
      if (action === "失败") p.state.reply = () => { throw new Error("offline"); };
      if (action === "停止等待") p.state.reply = () => new Promise(() => {});
      submit({});
      if (action === "停止等待") p.click(action);
      await p.settle();
    }
    const count = p.calls.length;
    submit({});
    await p.settle();
    assert.equal(p.calls.length, count);
  });
}

test("服务端以 PROVIDER_UNAVAILABLE 携带 timeout 详情时提示可能产生用量，不回显内部错误", async () => {
  const p = practice();
  p.click("开启 AI 追问");
  p.type("测试脱敏经历");
  p.state.reply = () => {
    throw Object.assign(new MockApiError(503, "PROVIDER_UNAVAILABLE", "private-detail"),
      { details: [{ field: "provider", issue: "timeout" }] });
  };
  await p.preview();
  await p.send();
  assert.match(p.text(), /超时.*可能已产生用量.*未自动重发/);
  assert.doesNotMatch(p.text(), /private-detail/);
  assert.equal(p.calls.length, 2);
});

test("每轮重新读取对话模型、预览本次发送全文并确认用量，末轮回答只参与本页回顾", async () => {
  for (const actor of [chat, deepseek]) {
    const p = practice();
    p.state.plan.actor = actor;
    p.click("开启 AI 追问");
    const requirement = "用 SQL 分析订单";
    const experience = "我核对了重复订单。\n抽样复查。";
    const answers = ["我写了核对脚本。", "由同学独立复查。", "遇到退款再逐条确认。"];
    p.type(requirement, "input");
    p.type("  " + experience + " ");
    const expected = [];
    for (let step = 0; step < 3; step++) {
      if (step) p.type(answers[step - 1]);
      await p.preview();
      expected.push("plan");
      assert.deepEqual(p.calls, expected);
      assert.match(p.text(), actor === chat ? /ChatGPT 订阅.*套餐额度/s : /DeepSeek API.*https:\/\/api.deepseek.com.*API 费用/s);
      assert.ok(p.text().includes(actor.modelId));
      assert.deepEqual(p.nodes("dd").map(textContent), [requirement, experience, ...answers.slice(0, step)]);
      assert.equal(p.nodes("input")[0].props.checked, false);
      assert.equal(p.button("确认发送并追问").disabled, true);
      p.accept();
      if (step === 0) {
        p.click("返回修改");
        assert.equal(p.nodes("textarea")[0].props.value.trim(), experience);
        await p.preview();
        expected.push("plan");
        assert.equal(p.nodes("input")[0].props.checked, false);
        p.accept();
      }
      const submit = p.button("确认发送并追问");
      submit.onClick({});
      submit.onClick({});
      await p.settle();
      expected.push({ planId, requirement, experience, answers: answers.slice(0, step), confirmCost: true });
      assert.deepEqual(p.calls, expected);
      assert.ok(p.text().includes("第 " + (step + 1) + " 轮 · " + ["个人贡献", "证据", "例外情形"][step]));
      assert.ok(p.text().includes("请举例说明 " + step));
      assert.equal(p.nodes("textarea")[0].props.value, "");
    }
    p.type(answers[2]);
    p.click("完成并回顾");
    assert.match(p.text(), /三轮问答回顾/);
    answers.forEach(answer => assert.ok(p.text().includes(answer)));
    assert.deepEqual(p.calls, expected);
    p.click("退出并清空追问");
    assert.ok(!p.text().includes(answers[0]));
  }
});

test("拒绝陌生接口、未核实型号、错误计划和错轮回复，不回显错误原文", async () => {
  const p = practice();
  p.click("开启 AI 追问");
  p.type("我负责去重。");
  for (const actor of [undefined, { provider: "mock" }, { ...chat, modelId: "sk-private" },
    { ...chat, serviceOrigin: deepseek.serviceOrigin }, { ...deepseek, deepseek: false },
    { ...deepseek, serviceOrigin: "https://proxy.invalid" }, { ...deepseek, modelId: "other" }]) {
    p.state.plan = { planId: "b".repeat(64), careerFollowupPlanId: planId, actor, judge: chat };
    await p.preview();
    assert.doesNotMatch(p.text(), /确认发送并追问|sk-private|proxy.invalid/);
  }
  p.state.plan = { planId, actor: chat };
  await p.preview();
  assert.doesNotMatch(p.text(), /确认发送并追问/);
  assert.ok(p.calls.every(call => call === "plan"));
  p.state.plan = { planId: "b".repeat(64), careerFollowupPlanId: planId, actor: chat };
  for (const patch of [{ modelId: "other" }, { provider: deepseek.provider }, { step: 2 },
    { question: " " }, { question: "\u200B" }, { question: "字".repeat(401) }, null]) {
    p.state.reply = () => {
      if (!patch) throw new Error("private-token");
      return { ...chat, step: 1, question: "错误问题", ...patch };
    };
    await p.preview();
    await p.send();
    assert.match(p.text(), /可能已产生用量/);
    assert.doesNotMatch(p.text(), /错误问题|private-token|确认发送并追问/);
    assert.equal(p.nodes("textarea")[0].props.value, "我负责去重。");
  }
});

test("停止等待后丢弃迟到结果，重新预览才能发送，账号切换后旧确认失效", async () => {
  const p = practice();
  p.click("开启 AI 追问");
  p.type("我负责去重。");
  await p.preview();
  let finish, signal;
  p.state.reply = (_, requestSignal) => new Promise(resolve => { signal = requestSignal; finish = resolve; });
  await p.send();
  p.click("停止等待");
  assert.equal(signal.aborted, true);
  await p.preview();
  finish({ ...chat, question: "旧结果", step: 1 });
  await p.settle();
  assert.doesNotMatch(p.text(), /旧结果/);
  p.accept();
  const stale = p.button("确认发送并追问");
  p.state.user = { ...user, id: "other" };
  stale.onClick({});
  await p.settle();
  assert.doesNotMatch(p.text(), /确认发送并追问|旧结果/);
  assert.equal(p.calls.length, 3);
});

test("补练同一要求的不同轮次分别保留草稿，放弃仅清空当前轮，退出追问后全部清空", async () => {
  const p = practice();
  await p.finishThreeRounds(["我们做了复核。", "结果有变化。", "有异常就汇报。"]);
  const before = p.calls.length;
  const openFirstOther = () => p.buttons("还想补充")[0].onClick({});
  const draft = () => p.nodes("textarea")[0].props.value;
  openFirstOther();
  p.type("我核对了重复记录。");
  openFirstOther();
  assert.equal(draft(), "");
  p.type("参考每周退款表。");
  openFirstOther();
  assert.equal(draft(), "我核对了重复记录。");
  p.click("放弃补充");
  openFirstOther();
  assert.equal(draft(), "");
  openFirstOther();
  assert.equal(draft(), "参考每周退款表。");
  p.click("完成并对照");
  p.click("继续修改");
  p.type("参考首周退款明细。");
  openFirstOther();
  p.click("查看补充对照");
  assert.equal(draft(), "参考首周退款明细。");
  p.click("放弃本次修改");
  assert.ok(p.text().includes("参考每周退款表。"));
  assert.ok(!p.text().includes("参考首周退款明细。"));
  p.click("退出并清空追问");
  assert.equal(p.nodes("textarea").length, 0);
  assert.equal(p.calls.length, before);
});

test("三轮问答回顾明确标注本地自检来源，不定级不背书，支持自选局部重练、新旧对照与防串稿", async () => {
  const p = practice();
  const originalAnswers = [
    "我们完成了数据核对。",
    "准确率提高了很多。",
    "遇到异常再沟通。",
  ];
  await p.finishThreeRounds(originalAnswers);
  const callsBeforePractice = p.calls.length;
  assert.equal(callsBeforePractice, 6); // 3x plan + 3x careerFollowup

  const reviewText = p.text();
  assert.match(reviewText, /三轮问答回顾/);
  assert.match(reviewText, /本地.*自检.*非 AI/);
  assert.match(reviewText, /其中哪一步是你亲手完成的/);
  assert.match(reviewText, /别人能去哪里核实.*当时拿什么作比较/);
  assert.match(reviewText, /什么情况会触发调整.*谁来处理/);
  assert.doesNotMatch(reviewText, /得分|分数|评级|定级为|录用率|录用概率|百分位|已证实真实/);
  for (let i = 0; i < 3; i++) {
    assert.ok(reviewText.includes("请举例说明 " + i));
    assert.ok(reviewText.includes(originalAnswers[i]));
  }

  // 三项均有“还想补充”入口
  const triggers = p.buttons("还想补充");
  assert.equal(triggers.length, 3);

  // 选中第 1 轮，验证复用第 1 轮真问题、原答只读、空白与超长不可提交
  triggers[0].onClick({ preventDefault() {} });
  assert.match(p.text(), /局部重练.*第 1 轮.*个人贡献/);
  assert.ok(p.text().includes("请举例说明 0"));
  assert.ok(p.text().includes(originalAnswers[0]));
  for (const invalid of ["", "  \n　", "\u200B\uFEFF", "……", "🙂".repeat(601)]) {
    p.type(invalid);
    assert.equal(p.button("完成并对照").disabled, true);
  }
  p.type("🙂".repeat(599) + "答");
  assert.equal(p.button("完成并对照").disabled, false);

  // 未提交前写草稿并直接切换到第 2 轮，必须防串稿
  p.type("仅第1轮未提交草稿");
  const nextTriggers = p.buttons("还想补充");
  assert.equal(nextTriggers.length, 2); // 第 2、3 轮仍为“还想补充”
  nextTriggers[0].onClick({ preventDefault() {} });
  assert.match(p.text(), /局部重练.*第 2 轮.*证据/);
  assert.ok(p.text().includes("请举例说明 1"));
  assert.equal(p.nodes("textarea")[0].props.value, "");
  assert.ok(!p.text().includes("仅第1轮未提交草稿"));

  // 中文输入法合成态和长按不触发提交，Ctrl+Enter 可完成并对照
  const improved = "对比上周订单台账，我抽样核对 20 条退款记录，差错率从 12% 降到 3%。";
  p.type(improved);
  const key = props => p.nodes("textarea")[0].props.onKeyDown({
    key: "Enter", ctrlKey: true, nativeEvent: {}, preventDefault() {}, ...props,
  });
  key({ nativeEvent: { isComposing: true } });
  key({ keyCode: 229 });
  key({ repeat: true });
  assert.equal(p.nodes("textarea").length, 1);
  key({});

  // 完成后新旧对照，原答只读未改，不写回历史、不发第 4 轮请求
  const compareText = p.text();
  assert.match(compareText, /局部重练对照.*第 2 轮.*证据/);
  assert.ok(compareText.includes(originalAnswers[1]));
  assert.ok(compareText.includes(improved));
  assert.equal(p.calls.length, callsBeforePractice);

  // 切换到第 3 轮时第 2 轮补练不串入第 3 轮输入框
  p.buttons("还想补充")[1].onClick({ preventDefault() {} });
  assert.match(p.text(), /局部重练.*第 3 轮.*例外情形/);
  assert.equal(p.nodes("textarea")[0].props.value, "");
  // 空白补练可放弃
  p.type("准备放弃的草稿");
  p.click("放弃补充");
  assert.equal(p.nodes("textarea").length, 0);
  assert.ok(!p.text().includes("准备放弃的草稿"));

  // 可回看第 2 轮补练、继续修改、放弃本次修改，以及放弃本轮补练
  p.click("查看补充对照");
  assert.ok(p.text().includes(improved));
  p.click("继续修改");
  assert.equal(p.nodes("textarea")[0].props.value, improved);
  p.type("未保存的新改稿");
  p.click("放弃本次修改");
  assert.ok(p.text().includes(improved));
  assert.ok(!p.text().includes("未保存的新改稿"));

  // 提交与原答相同的内容给出中性提醒
  p.click("继续修改");
  p.type(originalAnswers[1]);
  p.click("完成并对照");
  assert.match(p.text(), /完全相同|未变/);

  // 放弃本轮补练后恢复初始状态，原回答完好无损
  p.click("放弃本轮补练");
  assert.equal(p.buttons("还想补充").length, 3);
  assert.ok(p.text().includes(originalAnswers[1]));

  // 全程零额外网络请求，退出清空全部内容
  assert.equal(p.calls.length, callsBeforePractice);
  p.click("退出并清空追问");
  assert.ok(!p.text().includes(originalAnswers[0]));
  assert.equal(p.calls.length, callsBeforePractice);
});

test("请求超时、授权撤回、账号或技能变更均可安全退出或重新预览，不自动重发也不残留状态", async () => {
  const p = practice({ stableKey: true });
  p.click("开启 AI 追问");
  p.type("我负责核对订单。");

  // 1) 超时错误：保留输入，提示可能已产生用量且未自动重发，可重新预览
  await p.preview();
  p.state.reply = () => Promise.reject(new DOMException("timeout", "TimeoutError"));
  await p.send();
  assert.match(p.text(), /超时/);
  assert.match(p.text(), /可能已产生用量/);
  assert.equal(p.nodes("textarea")[0].props.value, "我负责核对订单。");
  assert.equal(p.button("预览发送内容").disabled, false);

  // 2) CONSENT_REQUIRED 与 STALE_REVISION
  await p.preview();
  p.state.reply = () => Promise.reject(new MockApiError(403, "CONSENT_REQUIRED"));
  await p.send();
  assert.match(p.text(), /授权.*可能已产生用量/s);

  await p.preview();
  p.state.reply = () => Promise.reject(new MockApiError(409, "STALE_REVISION"));
  await p.send();
  assert.match(p.text(), /已变更.*重新预览.*可能已产生用量/s);

  // 3) 即使父组件未换 key，撤回授权后再次授权也不会自动重新打开或保留旧草稿
  p.state.user = { ...user, consents: [user.consents[0]] };
  assert.doesNotMatch(p.text(), /我负责核对订单|退出并清空追问/);
  p.state.user = user;
  assert.match(p.text(), /开启 AI 追问/);
  assert.doesNotMatch(p.text(), /我负责核对订单/);

  // 4) 切换账号或切换技能（即便未换外层 key）也会立即清空追问
  p.click("开启 AI 追问");
  p.type("另一段私密草稿");
  p.state.user = { ...user, id: "account-2" };
  assert.match(p.text(), /开启 AI 追问/);
  assert.doesNotMatch(p.text(), /另一段私密草稿/);

  p.click("开启 AI 追问");
  p.type("技能A草稿");
  p.state.skill = "Excel";
  assert.match(p.text(), /开启 AI 追问/);
  assert.doesNotMatch(p.text(), /技能A草稿/);
});
