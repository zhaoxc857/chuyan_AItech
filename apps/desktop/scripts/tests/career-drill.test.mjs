import assert from "node:assert/strict";
import test from "node:test";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const focus = {
  label: "Python", requirement: "熟悉 Python", evidence: "开发库存管理工具",
  question: "开发库存管理工具时，你亲自解决了什么问题？",
  followUp: "换一种做法，成本和风险会怎样变化？",
  scenarioKey: "i03", scenarioTitle: "解释一个专业项目",
};
const alternative = {
  label: "客户投诉处理", requirement: "回应客户投诉", evidence: null,
  question: "遇到投诉会怎样入手？", followUp: "你会向客户核实哪些情况？",
  scenarioKey: "c04", scenarioTitle: "回应不满意反馈",
};

function openDrill() {
  const driver = createPageDriver();
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/components/ui/LinkButton": {
      LinkButton: ({ href, children }) => React.createElement("a", { href }, children),
    },
  } });
  const { CareerDrill } = load("components/domain/CareerDrill.tsx");
  let tree;
  let current = focus;
  const render = (next = current) => {
    current = next;
    tree = driver.render(() => React.createElement(CareerDrill, { key: next.label, focus: next }));
  };
  const nodes = type => findNodes(tree, n => n.type === type);
  const button = label => {
    const matches = nodes("button").filter(n => textContent(n) === label);
    assert.equal(matches.length, 1, label);
    return matches[0].props;
  };
  render();
  return {
    nodes, button, render,
    text: () => textContent(tree),
    click(label) { button(label).onClick({ preventDefault() {} }); render(); },
    type(value) { nodes("textarea")[0].props.onChange({ target: { value } }); render(); },
  };
}

test("只在明确开始后出现问题，本机规则与临时回答的边界始终可见", () => {
  const drill = openDrill();
  assert.match(drill.text(), /本地规则.*非 AI/);
  assert.match(drill.text(), /不上传.*不保存.*不计入正式记录/);
  assert.equal(drill.nodes("textarea").length, 0);
  assert.equal(drill.nodes("a").length, 0);
  assert.equal(drill.button("开始专项演练")["aria-expanded"], false);
  drill.click("开始专项演练");
  assert.ok(drill.text().includes(focus.question));
  assert.ok(!drill.text().includes(focus.followUp));
  assert.equal(drill.button("收起演练")["aria-expanded"], true);
  const editor = drill.nodes("textarea")[0].props;
  assert.ok(drill.nodes("label").some(label => label.props.htmlFor === editor.id && textContent(label) === "我的回答"));
  assert.ok(editor["aria-describedby"]);
  assert.equal(editor.autoComplete, "off");
  for (const invalid of ["", "  \n　", "……", "📅".repeat(1500) + "字"]) {
    drill.type(invalid);
    assert.equal(drill.button("回答第 1 轮").disabled, true);
  }
  assert.equal(drill.nodes("textarea")[0].props["aria-invalid"], true);
  drill.type("项".repeat(1499) + "📅");
  assert.equal(drill.button("回答第 1 轮").disabled, false);
});

test("追问由首答缺口决定，岗位追问原文同时保留", () => {
  const { analyzeDrill } = createSourceLoader()("lib/career-drill.ts");
  const inputs = [
    ["我们团队很棒。", "action"],
    ["我没有做数据分析。", "action"],
    ["我整理了库存记录。", "reason"],
    ["因为库存重复，我整理了库存记录。", "result"],
    ["因为库存重复，我整理了库存记录，重复率降低了 20%。", "transfer"],
  ];
  const prompts = new Set();
  for (const [answer, missing] of inputs) {
    const result = analyzeDrill(answer);
    assert.equal(result.priority, missing);
    prompts.add(result.prompt);
    const drill = openDrill();
    drill.click("开始专项演练");
    drill.type(answer);
    drill.click("回答第 1 轮");
    assert.ok(drill.text().includes(focus.followUp));
    assert.ok(drill.text().includes(result.prompt));
    assert.equal(drill.nodes("textarea")[0].props.value, "");
    assert.equal(drill.button("查看练习反馈").disabled, true);
  }
  assert.equal(prompts.size, 4);
});

test("旁观同事操作不能填补个人行动，后续本人操作与共同参与仍能识别", () => {
  const { analyzeDrill } = createSourceLoader()("lib/career-drill.ts");
  for (const observed of [
    "我看到同事使用 SQL 核对订单", "我旁观团队整理清单", "我听说后端同事优化了查询",
    "我们使用 SQL 核对了订单", "我没有参与订单核对", "我所在的团队核对了订单",
  ]) {
    const first = analyzeDrill(observed);
    assert.equal(first.rows[0].first, null, observed);
    assert.equal(first.priority, "action");
    const next = analyzeDrill(observed, "我和同事一起核对了退款单。");
    assert.equal(next.rows[0].second, "我和同事一起核对了退款单");
    assert.equal(next.priority, "reason");
  }
  const mine = "我看到异常后亲自核对了明细";
  assert.equal(analyzeDrill("我看到同事核对订单。" + mine).rows[0].first, mine);
  assert.equal(analyzeDrill("我向同事核对数据。").rows[0].first, "我向同事核对数据");
});

test("岗位页将团队线索列为待核对，进入练习时再核实本人分工", t => {
  const driver = createPageDriver();
  const principal = { id: "owner", kind: "account" };
  const settings = { mode: "live", apiBaseUrl: "/api/v1" };
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/components/shell/AppShell": { AppShell: ({ children }) => children },
    "@/components/shell/PageHeader": { PageHeader: () => null },
    "@/stores/auth": { useAuth: () => ({ principal }) },
    "@/lib/settings": { useSettings: () => settings },
    "@/api/client": { api: {}, canManageModelConnection: () => false },
    "@/components/ui/Dialog": { Dialog: () => null },
    "@/components/ui/LinkButton": { LinkButton: ({ children }) => children },
  } });
  const Page = load("app/career/page.tsx").default;
  const previous = globalThis.requestAnimationFrame;
  t.after(() => {
    if (previous) globalThis.requestAnimationFrame = previous;
    else delete globalThis.requestAnimationFrame;
  });
  globalThis.requestAnimationFrame = callback => callback();
  const render = () => driver.render(Page);
  const click = label => findNodes(render(), n => n.type === "button" && textContent(n) === label)[0].props.onClick();
  const quote = "团队用 SQL 核对订单";
  for (const [id, value] of [["resume", quote], ["job", "熟悉 SQL"]]) {
    findNodes(render(), n => n.props.id === id)[0].props.onChange({ target: { value } });
  }
  click("分析岗位要求");
  const overview = textContent(render());
  assert.match(overview, /0 项简历依据，1 项待核对/);
  assert.match(overview, /团队线索.*个人分工待核对.*团队用 SQL 核对订单/);
  assert.doesNotMatch(overview, /有依据/);
  click("开始专项演练");
  assert.match(textContent(render()), /团队用 SQL 核对订单.*(?:本人|你个人|你自己)/);
  for (const change of [
    () => { principal.kind = "guest"; },
    () => { settings.mode = "mock"; },
    () => { settings.apiBaseUrl = "https://new.invalid/api/v1"; },
  ]) {
    change();
    assert.doesNotMatch(textContent(render()), /团队用 SQL 核对订单/);
    const resume = findNodes(render(), n => n.props.id === "resume")[0];
    assert.equal(resume.props.value, "", "相同账号 ID 在访客、模拟或另一服务中不复用简历");
    resume.props.onChange({ target: { value: quote } });
  }
});

test("对照只摘录实际回答，时间或普通数字不当作结果，重复回答不宣称进步", () => {
  const { analyzeDrill } = createSourceLoader()("lib/career-drill.ts");
  const first = "我在 2024 年整理了 30 份记录。";
  const second = "因为盘点时间紧，我先核实了重复订单。错误率降低了 8%。";
  const result = analyzeDrill(first, second);
  const row = key => result.rows.find(item => item.key === key);
  assert.ok(row("action").first.includes("整理了 30 份记录"));
  assert.equal(row("reason").first, null);
  assert.equal(row("result").first, null);
  assert.ok(row("reason").second.includes("因为盘点时间紧"));
  assert.ok(row("result").second.includes("错误率降低了 8%"));
  assert.equal(result.priority, "transfer");
  assert.equal(analyzeDrill(first, first.replace("。", "！ ")).repeated, true);
  assert.equal(analyzeDrill("最终没有通过验收。").rows.find(r => r.key === "result").first, null);
  const sample = analyzeDrill("从 2024 年开始，我用 SQL 按订单编号去重，再用 Excel 分组。");
  assert.match(sample.rows[0].first, /订单编号去重/);
  assert.equal(sample.rows[2].first, null);
  assert.equal(analyzeDrill("我在整理数据时并未降低差错率。").rows[2].first, null);
  assert.ok(analyzeDrill("差错率从 12% 降到 3%。").rows[2].first);
});

test("完成两轮才展示逐项对照、具体下一步和仅含情境编号的标准任务链接", () => {
  const drill = openDrill();
  drill.render({ ...alternative, scenarioKey: "c04/情境?x=1" });
  drill.click("开始专项演练");
  assert.match(drill.text(), /设想/);
  drill.type("我先联系客户核实情况。");
  drill.click("回答第 1 轮");
  assert.ok(drill.text().includes(alternative.followUp));
  const second = "因为订单信息有误，我会核对订单编号。";
  drill.type(second);
  drill.click("查看练习反馈");
  assert.equal(drill.nodes("textarea").length, 0);
  assert.match(drill.text(), /两轮对照.*个人行动.*判断依据.*结果核验/s);
  assert.match(drill.text(), /下一步练习.*客户投诉处理.*确认/s);
  assert.ok(drill.text().includes(second));
  assert.doesNotMatch(drill.text(), /得分|分数|提升了|百分位|[0-9]分/);
  assert.equal(drill.nodes("a").length, 1);
  assert.equal(drill.nodes("a")[0].props.href, "/scenario?id=" + encodeURIComponent("c04/情境?x=1"));
  assert.equal(textContent(drill.nodes("a")), "查看标准任务");
  assert.match(drill.text(), /不带入简历/);
});

test("收起、取消重练都保留原回答，确认重练后从首题重新开始", () => {
  const drill = openDrill();
  drill.click("开始专项演练");
  drill.type("我负责核实库存。");
  drill.click("回答第 1 轮");
  drill.type("待补充的说明");
  drill.click("收起演练");
  assert.equal(drill.nodes("textarea").length, 0);
  drill.click("继续演练");
  assert.equal(drill.nodes("textarea")[0].props.value, "待补充的说明");
  drill.click("查看练习反馈");
  drill.click("重新练习");
  drill.click("保留回答");
  assert.match(drill.text(), /待补充的说明/);
  drill.click("重新练习");
  drill.click("确认重练");
  assert.ok(drill.text().includes(focus.question));
  assert.doesNotMatch(drill.text(), /核实库存|待补充|下一步练习/);
  assert.equal(drill.nodes("textarea")[0].props.value, "");
});

test("重复回答给出补写提醒，切换岗位技能不复用上次回答", () => {
  const drill = openDrill();
  drill.click("开始专项演练");
  drill.type("我负责核实库存。");
  drill.click("回答第 1 轮");
  drill.type("我负责核实库存！");
  drill.click("查看练习反馈");
  assert.match(drill.text(), /两轮回答.*重复/);
  drill.render(alternative);
  assert.equal(drill.button("开始专项演练")["aria-expanded"], false);
  drill.click("开始专项演练");
  assert.ok(drill.text().includes(alternative.question));
  assert.doesNotMatch(drill.text(), /库存|Python|两轮对照/);
});

test("同时挂载的多个训练实例隔离 ID、回答和草稿", () => {
  const driver = createPageDriver();
  const load = createSourceLoader({ mocks: { react: { ...React, ...driver.hooks } } });
  const { CareerDrill } = load("components/domain/CareerDrill.tsx");
  const render = () => driver.render(() => [focus, alternative].map(item =>
    React.createElement(CareerDrill, { key: item.label, focus: item })));
  const buttons = findNodes(render(), n => n.type === "button");
  for (const button of buttons) button.props.onClick({ preventDefault() {} });
  const inputs = () => findNodes(render(), n => n.type === "textarea");
  assert.equal(inputs().length, 2);
  inputs()[0].props.onChange({ target: { value: "只在第一项可见" } });
  assert.equal(inputs()[1].props.value, "");
  const ids = findNodes(render(), n => n.props.id).map(n => n.props.id);
  assert.equal(new Set(ids).size, ids.length);
});

test("中文输入法合成与长按不会跳轮，Ctrl+Enter 可进入下一轮", () => {
  const drill = openDrill();
  drill.click("开始专项演练");
  drill.type("我先核实了异常订单。");
  const key = props => drill.nodes("textarea")[0].props.onKeyDown({
    key: "Enter", ctrlKey: true, nativeEvent: {}, preventDefault() {}, ...props,
  });
  key({ nativeEvent: { isComposing: true } });
  key({ repeat: true });
  key({ keyCode: 229 });
  drill.render();
  assert.equal(drill.nodes("textarea")[0].props.value, "我先核实了异常订单。");
  key({});
  drill.render();
  assert.ok(drill.text().includes(focus.followUp));
});

test("三轮自检对明确否定、旁观、委派及具名多人协作均不摘为个人行动或有效线索", () => {
  const { analyzeFollowupRound } = createSourceLoader()("lib/career-drill.ts");
  for (const text of ["我不负责数据核对。", "不是我核对了数据。", "我只是看着团队完成了数据核对。",
    "我跟小王一起核对了数据。", "我让团队负责数据核对。"]) {
    assert.equal(analyzeFollowupRound(1, text).excerpt, null, text);
  }
  assert.equal(analyzeFollowupRound(1, "我跟小王一起核对了数据。").teamOnly, true);
  assert.equal(analyzeFollowupRound(2, "我没法找到任何可供核验的订单台账。").excerpt, null);
  assert.equal(analyzeFollowupRound(3, "出现故障时没有回滚也没有复核。").excerpt, null);
  assert.match(analyzeFollowupRound(3, "如果系统报错，我不会回滚，会先暂停操作。").excerpt, /暂停/);
  assert.match(analyzeFollowupRound(1, "我不负责原表，但我独立编写了核对脚本。").excerpt, /编写/);
});

test("三轮追问本地自检覆盖个人贡献、证据与例外情形，识别分工模糊与重复原答，不评分不定级", () => {
  const { analyzeFollowupReview, analyzeFollowupRound } = createSourceLoader()("lib/career-drill.ts");

  const weak = analyzeFollowupReview([
    "我们完成了数据核对。",
    "准确率提高了很多。",
    "遇到异常再沟通。",
  ]);
  assert.equal(weak.length, 3);
  assert.deepEqual(weak.map(item => [item.step, item.topic]), [
    [1, "个人贡献"],
    [2, "证据"],
    [3, "例外情形"],
  ]);
  assert.equal(weak[0].excerpt, null);
  assert.equal(weak[0].teamOnly, true);
  assert.match(weak[0].question, /哪一步是你亲手完成的/);
  assert.match(weak[0].hint, /不把团队成绩归给个人/);
  assert.equal(weak[1].excerpt, null);
  assert.match(weak[1].question, /去哪里核实.*拿什么作比较/);
  assert.match(weak[1].hint, /不(?:要)?编造?数据/);
  assert.equal(weak[2].excerpt, null);
  assert.match(weak[2].question, /什么情况会触发调整.*谁来处理/);
  assert.match(weak[2].hint, /不再发给模型/);

  // 多人分工模糊、旁观与否定不能算明确个人贡献
  for (const ambiguous of [
    "我和同事一起核对了订单。",
    "团队共同完成了退款复盘。",
    "我看到同事编写了核对脚本。",
    "我没有参与订单核对。",
  ]) {
    const item = analyzeFollowupRound(1, ambiguous);
    assert.equal(item.excerpt, null, ambiguous);
  }
  assert.equal(analyzeFollowupRound(1, "我和同事一起核对了订单。").teamOnly, true);
  assert.equal(analyzeFollowupRound(1, "我看到同事编写了核对脚本。").teamOnly, false);

  // 具体自检线索能原话摘录，仍不做能力定级或真实性背书
  const strong = analyzeFollowupReview([
    "我独立编写了 SQL 核对脚本，先按订单号去重。",
    "对比上周退款台账，抽样核对 20 条，差错率从 12% 降到 3%。",
    "如果退款金额超过 500 元，先暂停结算并由我转交财务复核。",
  ]);
  assert.ok(strong[0].excerpt && strong[0].excerpt.includes("核对脚本"));
  assert.equal(strong[0].teamOnly, false);
  assert.ok(strong[1].excerpt);
  assert.match(strong[1].status, /不代表.*真实性/);
  assert.ok(strong[2].excerpt);

  // 否定证据与否定例外不应误判为有效线索
  assert.equal(analyzeFollowupRound(2, "没有核实过数据，也未做前后对比。").excerpt, null);
  assert.equal(analyzeFollowupRound(3, "没遇到过异常情况，没有特殊处理。").excerpt, null);

  // 同句重复识别（忽略空格与标点）
  const repeated = analyzeFollowupReview([
    "我独立核对了异常订单。",
    "我独立核对了异常订单！ ",
    "遇到异常再沟通。",
  ]);
  assert.equal(repeated[0].duplicateOf, null);
  assert.equal(repeated[1].duplicateOf, 1);
  assert.equal(repeated[2].duplicateOf, null);

  // 绝不出现打分、定级或录用背书文案
  const allCopy = [...weak, ...strong, ...repeated]
    .map(item => `${item.status} ${item.question} ${item.hint}`)
    .join(" ");
  assert.doesNotMatch(allCopy, /得分|分数|评级|定级为|录用率|录用概率|百分位|真实可靠|已证实真实/);
});
