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

function practice() {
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
    "@/api/client": { api, ApiError: class extends Error {}, canManageModelConnection: () => state.local },
    "@/lib/settings": { useSettings: () => ({ mode: state.mode }) },
    "@/stores/auth": { useAuth: () => ({ principal: state.user }), auth: { getPrincipal: () => state.user } },
  } });
  const { CareerFollowup } = load("components/domain/CareerFollowup.tsx");
  const render = () => driver.render(() => React.createElement(CareerFollowup, {
    skill: state.skill, key: state.user.id + state.skill,
  }));
  const nodes = type => findNodes(render(), n => n.type === type);
  const button = label => {
    const matches = nodes("button").filter(n => textContent(n) === label);
    assert.equal(matches.length, 1, label);
    return matches[0].props;
  };
  const click = label => button(label).onClick({ preventDefault() {} });
  const type = (value, field = "textarea") => nodes(field)[0].props.onChange({ target: { value } });
  const settle = () => new Promise(resolve => setImmediate(resolve));
  return {
    state, calls, nodes, button, click, type, settle,
    text: () => textContent(render()),
    accept: () => nodes("input")[0].props.onChange({ target: { checked: true } }),
    async preview() { click("预览发送内容"); await settle(); },
    async send() { this.accept(); click("确认发送并追问"); await settle(); },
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
  for (const invalid of ["", "　 ", "🙂".repeat(601)]) {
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
    { question: " " }, { question: "字".repeat(401) }, null]) {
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
