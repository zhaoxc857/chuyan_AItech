import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import * as React from "react";
import { behaviorFixture } from "./behavior-fixture.mjs";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

function prepare() {
  const state = { ...behaviorFixture(), local: true, principal: { id: "owner", kind: "account" },
    controller: new AbortController(), reads: [] };
  const { signal } = state.controller;
  const get = async (id, path, access) => {
    assert.equal(access.expectedPrincipal, "owner");
    assert.equal(access.signal, signal);
    state.reads.push([id, path]);
    state.afterRead?.(path);
    const side = state[id];
    return side[path] ?? side.details.find(detail => detail.turnId === path);
  };
  const api = {
    session: (id, access) => get(id, "session", access),
    report: (id, access) => get(id, "report", access),
    turn: get,
  };
  const load = createSourceLoader({ mocks: {
    "@/api/client": { api, canManageModelConnection: () => state.local },
    "@/stores/auth": { auth: { getPrincipal: () => state.principal } },
  } });
  const { readBehaviorComparison } = load("lib/behavior-comparison");
  return Object.assign(state, { read: () => readBehaviorComparison(state.note, "owner", signal) });
}

test("原题只回读已保存的一轮，换题同指标的引文用该场次的学生原话核实，不比较成绩", async () => {
  const state = prepare();
  const evidence = state.later.report.criteria[0].evidence;
  evidence.push({ ...evidence[0] });
  const { original, later } = await state.read();
  assert.deepEqual(state.reads, [
    ["original", "session"], ["later", "session"], ["original", "report"], ["later", "report"],
    ["original", "original-turn-2"], ["later", "later-turn-1"],
  ]);
  assert.equal(original.source, "本地模拟评审");
  assert.equal(later.source, "ChatGPT 订阅评审");
  assert.deepEqual(original.rounds[0].quotes.map(ref => [ref.quote, ref.startCp, ref.endCp]), [["我稍后跟进", 1, 6]]);
  assert.equal(later.rounds[0].answer, "💬我会核对验收单，明早同步。");
  assert.deepEqual(later.rounds[0].quotes, [evidence[0]]);
  assert.equal(original.rounds[0].href, "/report?session=original&utterance=answer-02&criterion=D6.3#report-rounds");
  assert.equal(later.rounds[0].href, "/report?session=later&utterance=answer-01&criterion=D6.3#report-rounds");
  assert.doesNotMatch(JSON.stringify({ original, later }), /未选中|private|draft|score|level|delta|finding|action|不应/i);
});

async function rejectsEach(changes, maxReads) {
  for (const change of changes) {
    const state = prepare();
    change(state);
    assert.equal(await state.read(), null, String(change));
    assert.ok(state.reads.length <= maxReads, String(change));
  }
}

test("仅本机当前账号的有效计划可按需读取，排除同题、保留题和不完整配对", async () => {
  await rejectsEach([
    s => s.local = false,
    s => s.principal = null,
    s => s.principal.kind = "guest",
    s => s.principal.id = "other",
    s => s.controller.abort(),
    s => s.note.planned = false,
    s => s.note.expiresAt = new Date(0).toISOString(),
    s => s.note.criterionCode = "D7.1",
    s => delete s.note.comparisonScenarioKey,
    s => delete s.note.comparisonSessionId,
    s => s.note.comparisonSessionId = s.note.sessionId,
    s => { s.note.scenarioStableKey = "p04"; s.note.comparisonScenarioKey = "P04"; },
    ...["i01", "i02", "C01", "p01"].map(key => s => s.note.comparisonScenarioKey = key),
  ], 0);
});

test("受控、研究、非本人、未发布或在保存前已开始的场次不读报告", async () => {
  await rejectsEach([
    s => s.original.session.controlledMode = true,
    s => delete s.later.session.controlledMode,
    s => s.original.session.studyArm = "control",
    s => s.later.session.timepoint = "T4",
    s => s.later.session.formId = "form_a",
    s => s.original.session.principalKind = "guest",
    s => s.later.session.sessionId = "other",
    s => s.later.session.scenarioStableKey = "c03",
    s => s.original.session.report.available = false,
    s => s.later.session.state = "SUBMITTED",
    s => s.later.session.createdAt = s.original.session.createdAt,
  ], 2);
});

test("两份报告均须与场次、版本和行为指标对应，原题引文还须命中保存时所选轮次", async () => {
  await rejectsEach([
    s => s.original.report.generatedAt = s.later.report.generatedAt,
    s => s.later.report.generatedAt = s.original.report.generatedAt,
    s => s.later.report.reportId = "unpublished",
    s => s.later.report.sessionId = "original",
    s => s.original.report.releaseId = "other",
    s => s.original.report.scenarioStableKey = "p04",
    s => s.later.report.state = "SUBMITTED",
    s => s.later.report.dimensions[0].criteria = ["D6.2"],
    s => s.later.report.criteria[0].code = "D6.1",
    s => s.original.report.criteria[0].status = "not_observed",
    s => s.later.report.criteria[0].notObservedReason = "rater_disagreement",
    s => s.original.report.criteria[0].evidence.pop(),
    s => s.later.report.criteria[0].evidence = [],
    s => s.original.report.criteria.push(s.original.report.criteria[0]),
  ], 4);
});

test("任一场的轮次、问题、确认状态、角色、句段或码点区间不符即隐藏两侧", async () => {
  await rejectsEach([
    s => s.later.session.recentTurns.push(s.later.session.recentTurns[0]),
    s => s.original.session.recentTurns[1].studentAnswer.confirmedAt = null,
    s => s.later.details[0].sessionId = "original",
    s => s.original.details[1].ordinal = 1,
    s => s.later.details[0].question = { text: "另一场提问" },
    s => s.original.details[1].utterances[0].confirmed = false,
    s => s.later.details[0].utterances[0].role = "role",
    s => s.later.details[0].utterances[0].source = "role_model",
    s => s.later.details[0].utterances[0].confirmedAt = s.original.session.createdAt,
    s => s.original.session.recentTurns[1].studentAnswer.segments = [{ segmentId: "s1", text: "摘要与详情不符" }],
    s => s.later.details[0].utterances[0].text = "替换回答",
    s => s.later.report.criteria[0].evidence[0].segmentId = "missing",
    s => s.later.report.criteria[0].evidence[0].startCp = 2,
    s => s.original.report.criteria[0].evidence[1].quote = "篡改的短引",
    s => s.later.report.criteria[0].evidence.push({ ...s.later.report.criteria[0].evidence[0], utteranceId: "answer-02" }),
  ], 6);
});

test("读取期间切换账号、模式变化、到期或收起后，迟到回执不显示也不触发下一步", async () => {
  for (const [path, limit, change] of [
    ["session", 2, s => s.principal.id = "other"],
    ["report", 4, s => s.local = false],
    ["later-turn-1", 6, s => s.note.expiresAt = new Date(0).toISOString()],
    ["later-turn-1", 6, s => s.controller.abort()],
    ["later-turn-1", 6, s => s.principal = null],
  ]) {
    const state = prepare();
    state.afterRead = current => { if (current === path) change(state); };
    assert.equal(await state.read(), null);
    assert.equal(state.reads.length, limit);
  }
});

test("同题成长对照仍须使用同一评审配置，两个复评版本不可合并", () => {
  const { pairReportRows } = createSourceLoader()("lib/growth-review");
  const { original, later } = behaviorFixture();
  const comparisonGroup = "c01/v1";
  const providerProfileId = "byok-deepseek-json-v1-claims-v1-rev-v1";
  const points = [original, later].map(({ session, report }) => {
    session.scenarioStableKey = report.scenarioStableKey = "c01";
    session.releaseId = report.releaseId = "pack-c01";
    const profile = { providerProfileId, promptVersion: "1.0.0", scorerPolicyVersion: "1.0.0", judgeModelId: "deepseek-flash" };
    report.generatedBy = { judgeProvider: "openai-compatible", ...profile };
    report.comparisonKey = { comparisonGroup, modality: "text", comparable: true, scriptFallbackUsed: false, ...profile };
    return { sessionId: session.sessionId, releaseId: session.releaseId, measuredAt: report.generatedAt,
      overallScore: report.overallScore, dimensionScores: { D6: 75 }, quality: "complete" };
  });
  const run = { seriesId: "one", assessmentMode: "external", scenarioStableKey: "c01", comparisonGroup, points };
  assert.deepEqual(pairReportRows(run, "previous", original, later).rows.map(r => r.code), ["D6.3"]);
  later.report.comparisonKey.providerProfileId = later.report.generatedBy.providerProfileId = "byok-deepseek-json-v1-claims-v1-rev-v2";
  assert.equal(pairReportRows(run, "previous", original, later), null);
});

test("换题自评按本人标出的原话给出具体练习，不推断未核对的做法，收起即清空", async () => {
  const state = prepare();
  const driver = createPageDriver();
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/api/client": { canManageModelConnection: () => true },
    "@/lib/settings": { useSettings: () => ({ mode: "live" }) },
    "@/stores/auth": { useAuth: () => ({ principal: state.principal }) },
    "@/lib/behavior-comparison": { hasBehaviorMatch: () => true, readBehaviorComparison: state.read },
    "next/link": ({ children, ...rest }) => React.createElement("a", rest, children),
  } });
  const { BehaviorComparison } = load("components/domain/BehaviorComparison.tsx");
  const render = () => driver.render(() =>
    React.createElement(BehaviorComparison, { note: state.note, owner: "owner" }));
  const toggle = async () => {
    findNodes(render(), n => n.type === "button" && n.props["aria-expanded"] !== undefined)[0].props.onClick();
    await nextTurn();
  };
  const choices = () => findNodes(render(), n => n.type === "select");
  const feedback = () => textContent(findNodes(render(), n => n.props.role === "status"));
  const choose = (i, label) => {
    const choice = choices()[i];
    const option = findNodes([choice], n => n.type === "option" && textContent(n) === label)[0];
    assert.ok(option, label);
    choice.props.onChange({ target: { value: option.props.value } });
  };
  await toggle();
  assert.equal(choices().length, 3);
  assert.ok(choices().every(field => field.props.value === ""));
  assert.match(textContent(render()), /我的自评/);
  assert.equal(feedback(), "");
  choose(1, "仅换题找到");
  assert.match(feedback(), /仅换题找到.*我约定了下一次同步进度的时间.*原题 C01 第 2 轮.*给出明确的下次同步时间点/);
  assert.doesNotMatch(feedback(), /升级|没有做到|退步|提升/);
  choose(0, "两题都找到");
  assert.match(feedback(), /两题都找到.*如何验证.*可核对的结果/);
  choose(2, "仅原题找到");
  assert.match(feedback(), /仅原题找到.*换题 P04 第 1 轮.*何时向哪位负责人升级/);
  choose(2, "两题都没找到");
  assert.match(feedback(), /两题都没找到.*何时向哪位负责人升级/);
  choose(2, "未核对");
  assert.equal(choices()[2].props.value, "");
  assert.doesNotMatch(feedback(), /升级/);
  assert.ok(choices()[1].props.value);
  assert.equal(state.reads.length, 6);
  await toggle();
  assert.equal(choices().length, 0);
  // 同一项有两轮引文时，不能把个人自评擅自归到第一轮。
  const { session, report, details } = state.later;
  const turn = structuredClone(session.recentTurns[0]);
  const detail = structuredClone(details[0]);
  turn.ordinal = detail.ordinal = 2;
  turn.turnId = detail.turnId = "later-turn-2";
  turn.studentAnswer.utteranceId = detail.utterances[0].utteranceId = "answer-02";
  session.recentTurns.push(turn);
  details.push(detail);
  const refs = report.criteria[0].evidence;
  refs.push({ ...refs[0], utteranceId: "answer-02" });
  await toggle();
  assert.equal(choices().length, 3);
  assert.ok(choices().every(field => field.props.value === ""));
  assert.equal(feedback(), "");
  choose(1, "仅原题找到");
  assert.match(feedback(), /换题 P04/);
  assert.doesNotMatch(feedback(), /第 .+ 轮/);
  state.principal.id = "other";
  assert.deepEqual(render(), []);
  state.principal.id = "owner";
  await toggle();
  assert.ok(choices().every(field => field.props.value === ""));
  assert.equal(feedback(), "");
});

test("BehaviorComparison 组件默认收起、展开显示同一项自检、失败/取消/过期/换账号均隐藏双侧", async () => {
  const fixture = behaviorFixture();
  let principal = { id: "owner", kind: "account" };
  let mode = "live";
  let local = true;
  let reads = 0;
  let nextResult = {
    original: {
      scenario: "C01", title: "客户催进度", generatedAt: "2026-01-01T12:15:00Z", source: "本地模拟评审",
      rounds: [{ ordinal: 2, question: "客户催进度，你会怎么做？", answer: "💬我稍后跟进。",
        quotes: [{ quote: "我稍后跟进", startCp: 1, endCp: 6 }],
        href: "/report?session=original&utterance=answer-02&criterion=D6.3#report-rounds" }],
    },
    later: {
      scenario: "P04", title: "新人进度出现风险", generatedAt: "2026-01-03T12:15:00Z", source: "ChatGPT 订阅评审",
      rounds: [{ ordinal: 1, question: "新人进度出现风险，你会怎么做？", answer: "💬我会核对验收单，明早同步。",
        quotes: [{ quote: "我会核对验收单，明早同步", startCp: 1, endCp: 13 }],
        href: "/report?session=later&utterance=answer-01&criterion=D6.3#report-rounds" }],
    },
  };
  let deferred = null;

  const driver = createPageDriver();
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/api/client": { canManageModelConnection: () => local },
    "@/lib/settings": { useSettings: () => ({ mode }) },
    "@/stores/auth": { useAuth: () => ({ principal }), auth: { getPrincipal: () => principal } },
    "@/lib/behavior-comparison": {
      hasBehaviorMatch: createSourceLoader({ mocks: {
        "@/api/client": { api: {}, canManageModelConnection: () => true },
        "@/stores/auth": { auth: { getPrincipal: () => null } },
      } })("lib/behavior-comparison").hasBehaviorMatch,
      readBehaviorComparison: (_note, _owner, signal) => {
        reads++;
        if (deferred === "defer") {
          return new Promise(resolve => { deferred = { resolve, signal }; });
        }
        return Promise.resolve(nextResult);
      },
    },
    "next/link": ({ children, ...rest }) => React.createElement("a", rest, children),
  } });

  const { BehaviorComparison } = load("components/domain/BehaviorComparison.tsx");
  let currentNote = { ...fixture.note };
  let tree;
  const render = () => {
    tree = driver.render(() => React.createElement(BehaviorComparison, { note: currentNote, owner: "owner", variant: "primary" }));
  };
  const btn = label => findNodes(tree, n => n.type === "button" && textContent(n) === label)[0];

  // 1. 默认收起，0 读取，无双侧原话
  render();
  assert.equal(reads, 0);
  assert.equal(btn("对照换题原话 · P04").props["aria-expanded"], false);
  assert.doesNotMatch(textContent(tree), /我稍后跟进|核对验收单|同一项自检/);

  // 2. 展开后核验通过，展示双侧原话与同一项自检问题，不出现分数或已提升
  btn("对照换题原话 · P04").props.onClick({});
  await nextTurn();
  render();
  assert.equal(reads, 1);
  assert.match(textContent(tree), /同一项自检 · D6\.3 约定验证、下一次沟通或升级/);
  assert.match(textContent(tree), /我稍后跟进/);
  assert.match(textContent(tree), /我会核对验收单，明早同步/);
  assert.doesNotMatch(textContent(tree), /分数|已提升|提升了/);

  // 3. Escape 键盘收起，隐藏双侧
  const container = findNodes(tree, n => n.type === "div" && typeof n.props.onKeyDown === "function")[0];
  let prevented = false;
  container.props.onKeyDown({ key: "Escape", preventDefault() { prevented = true; } });
  render();
  assert.equal(prevented, true);
  assert.equal(btn("对照换题原话 · P04").props["aria-expanded"], false);
  assert.doesNotMatch(textContent(tree), /我稍后跟进|核对验收单/);

  // 4. 取消在途请求后，迟到回复不会显示
  deferred = "defer";
  btn("对照换题原话 · P04").props.onClick({});
  render();
  assert.equal(reads, 2);
  const inflight = deferred;
  btn("收起换题对照").props.onClick({});
  render();
  assert.equal(inflight.signal.aborted, true);
  inflight.resolve(nextResult);
  await nextTurn();
  render();
  assert.equal(btn("对照换题原话 · P04").props["aria-expanded"], false);
  assert.doesNotMatch(textContent(tree), /我稍后跟进|核对验收单/);

  // 5. 失败/错引时隐藏两侧并支持重试
  deferred = null;
  nextResult = null;
  btn("对照换题原话 · P04").props.onClick({});
  await nextTurn();
  render();
  assert.match(textContent(tree), /暂时无法核对两次作答/);
  assert.equal(findNodes(tree, n => n.type === "select").length, 0);
  assert.doesNotMatch(textContent(tree), /我稍后跟进|核对验收单/);
  nextResult = {
    original: { scenario: "C01", title: "客户催进度", generatedAt: "2026-01-01T12:15:00Z", source: "本地模拟评审",
      rounds: [{ ordinal: 2, question: "问1", answer: "答1", quotes: [{ quote: "答1", startCp: 0, endCp: 2 }], href: "/report?a=1" }] },
    later: { scenario: "P04", title: "新人进度出现风险", generatedAt: "2026-01-03T12:15:00Z", source: "ChatGPT 订阅评审",
      rounds: [{ ordinal: 1, question: "问2", answer: "答2", quotes: [{ quote: "答2", startCp: 0, endCp: 2 }], href: "/report?a=2" }] },
  };
  btn("重试").props.onClick({});
  await nextTurn();
  render();
  assert.match(textContent(tree), /答1.*答2/);

  currentNote = { ...fixture.note, scenarioStableKey: "c03" };
  render();
  assert.doesNotMatch(textContent(tree), /答1|答2/, "原题变更后须重新核验两侧引文");
  for (const patch of [{ comparisonScenarioKey: " I01 " }, { comparisonSessionId: " " }, { utteranceId: "answer-00" }]) {
    currentNote = { ...fixture.note, ...patch };
    render();
    assert.deepEqual(tree, []);
  }
  currentNote = { ...fixture.note };

  // 6. 切换账号或退出本机模式后立即隐藏两侧
  principal = { id: "other", kind: "account" };
  render();
  assert.deepEqual(tree, []);
  principal = { id: "owner", kind: "account" };
  mode = "mock";
  render();
  assert.deepEqual(tree, []);

  // 7. 过期计划点击展开不发读取请求，直接显示错误并隐藏两侧
  mode = "live";
  const readsBeforeExpired = reads;
  currentNote = { ...fixture.note, expiresAt: new Date(0).toISOString() };
  render();
  btn("对照换题原话 · P04").props.onClick({});
  await nextTurn();
  render();
  assert.equal(reads, readsBeforeExpired);
  assert.match(textContent(tree), /暂时无法核对两次作答/);
  assert.doesNotMatch(textContent(tree), /答1|答2/);
});
