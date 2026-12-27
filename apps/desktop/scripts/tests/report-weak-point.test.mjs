import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

function makeBaseReport(overrides = {}) {
  return {
    schemaVersion: "1.0.0",
    sessionId: "s-weak-1",
    reportId: "r-weak-1",
    releaseId: "rel-c01",
    scenarioStableKey: "c01",
    scenarioTitle: "向客户解释项目延期",
    state: "REPORT_READY",
    quality: "complete",
    overallScore: 68.0,
    overallScoreDisplay: "68.0",
    summary: "合成报告",
    notice: "本报告仅描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。",
    dimensions: [
      { code: "D1", name: "表达结构", status: "observed", score: 85.0, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
      { code: "D4", name: "方案对比", status: "observed", score: 50.0, weight: 1, criteria: ["D4.2"], observedCriteria: 1 },
    ],
    criteria: [
      { code: "D1.1", status: "observed", level: 4, weight: 1, finding: "结构清晰", action: "保持", evidence: [] },
      { code: "D4.2", status: "observed", level: 3, weight: 1, finding: "方案比较不足", action: "补齐对比维度", evidence: [] },
    ],
    coverage: { observedCriteria: 2, boundCriteria: 2 },
    comparisonKey: { providerProfileId: "mock-poc-01", scorerPolicyVersion: "1.0.0" },
    generatedBy: { judgeModelId: "mock", promptVersion: "1.0.0" },
    generatedAt: "2026-11-30T00:00:00Z",
    ...overrides,
  };
}

function setupReportPage({ report, progressResource, session, api, sources, sourceState, renderCards = false, authState, reportState, settingsMode = "mock", cachePerMount = false }) {
  const driver = createPageDriver();
  let loadEvidence;
  let idCounter = 0;
  const current = reportState ?? {
    sessionId: report.sessionId,
    report,
    sources: sources ?? (session ? { meta: session, utterances: [] } : null),
    sourceState,
  };
  const loadSource = createSourceLoader({
    mocks: {
      ...(api ? { "@/api/client": { api, ApiError: class extends Error {}, canManageModelConnection: () => settingsMode === "live" } } : {}),
      ...(authState ? { "@/stores/auth": { useAuth: () => ({ principal: authState.principal }), auth: { getPrincipal: () => authState.principal } } } : {}),
      react: { ...React, ...driver.hooks, useMemo: (fn) => fn(), useId: () => `select-id-${++idCounter}` },
      "next/navigation": { useSearchParams: () => new URLSearchParams({ session: current.sessionId, ...current.resume }) },
      "@/components/shell/AppShell": {
        AppShell: ({ header, children }) => React.createElement("div", null, header, React.createElement("main", null, children)),
      },
      "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
      ...(!renderCards ? { "@/components/domain/ChartContainer": { ChartContainer: () => null } } : {}),
      "@/components/domain/charts/DimensionRadar": { DimensionRadar: () => null },
      ...(!renderCards ? { "@/components/domain/CriterionCard": { CriterionCard: () => null } } : {}),
      "@/components/domain/RewritePractice": {
        RewritePractice: ({ original, target, review, resume }) => React.createElement("div", {
          "data-original": original, "data-target": target?.code, "data-review": Boolean(review), "data-resume": resume,
        }, "动手改写"),
      },
      "@/components/ui/Dialog": {
        Dialog: ({ open, title, onClose, children, footer }) => (open
          ? React.createElement(
            "div",
            { role: "dialog", "aria-modal": "true", "aria-label": title },
            React.createElement("h2", null, title),
            React.createElement("button", { type: "button", "aria-label": "关闭对话框", onClick: onClose }, "关闭"),
            children,
            footer,
          )
          : null),
      },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: (_load, deps) => {
          if (deps[0] === "progress") return progressResource;
          if (cachePerMount && deps[0] === current.sessionId) {
            // 模拟 useAsyncResource 在组件实例中保留上次成功结果的行为。
            const [data] = driver.hooks.useState(current.report);
            return { data, loading: false, error: null, reload: () => {} };
          }
          if (deps[0] === current.sessionId) return { data: current.report, loading: false, error: null, reload: () => {} };
          loadEvidence = _load;
          return { data: current.sources, loading: false, error: null, reload: () => {}, ...current.sourceState };
        },
      },
      "@/lib/announcer": { announce: () => {} },
      "@/lib/settings": { apiMode: () => settingsMode, getApiBaseUrl: () => current.baseUrl ?? "/api/v1", useSettings: () => ({ mode: settingsMode }) },
      "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => ({ status: 200, ok: true, json: async () => ({}), header: () => null }) },
    },
  });
  const Page = loadSource("app/report/page.tsx").default;
  const tree = driver.render(Page);
  return {
    tree,
    loadEvidence,
    render: () => driver.render(Page),
    text: textContent(tree),
    links: findNodes(tree, (n) => n.type === "a"),
    alerts: findNodes(tree, (n) => n.props.role === "alert"),
  };
}

async function roundReviewFixture(change = () => {}) {
  const report = makeBaseReport({
    comparisonKey: { providerProfileId: "plan", scriptFallbackUsed: false },
    generatedBy: { judgeProvider: "chatgpt-plan", judgeModelId: "review-test", providerProfileId: "plan" },
  });
  const confirmedAt = "2026-12-05T08:00:00Z";
  const turns = ["我来协调。\n📆周四交付。", "先评估成本，再确定工期。", "没有被评分引用的第三次回答。"].map((text, i) => ({
    turnId: "t" + i, ordinal: i + 1, state: "COMPLETE", roleMode: "model", modality: "text",
    question: { text: ["怎么安排交付？", "工期受什么影响？", "还有要补充的吗？"][i] },
    actorSource: ["mock", "script_fallback", undefined][i],
    roleReply: { text: ["追问工期", "进一步补充", "本次已结束"][i], source: i === 1 ? "role_script_fallback" : "role_model" },
    studentAnswer: { utteranceId: "a" + i, confirmedAt, text, source: "typed", segments: [{ segmentId: "s", text }] },
  }));
  const session = {
    sessionId: report.sessionId,
    state: "REPORT_READY",
    scenarioStableKey: report.scenarioStableKey,
    releaseId: report.releaseId,
    report: { available: true, quality: report.quality, reportId: report.reportId },
    controlledMode: false,
    recentTurns: [
      turns[1], turns[0], turns[2], { ...turns[2], state: "DISCARDED", turnId: "t3", ordinal: 4 },
    ],
  };
  const details = turns.map((turn) => ({
    turnId: turn.turnId, sessionId: report.sessionId, ordinal: turn.ordinal, state: "COMPLETE",
    modality: turn.modality, question: { text: turn.question.text },
    utterances: [{ ...turn.studentAnswer, role: "student", confirmed: true }],
  }));
  report.criteria[0].evidence = [{ utteranceId: "a0", segmentId: "s", quote: "周四交付", startCp: 7, endCp: 11 }];
  report.criteria[0].example = "先报交期，再说明责任人。";
  report.criteria[1].evidence = [{ utteranceId: "a1", segmentId: "s", quote: "先评估成本", startCp: 0, endCp: 5 }];
  change({ report, session, turns, details });
  const requested = [];
  const api = {
    session: async () => session,
    turn: async (_sessionId, id) => {
      requested.push(id);
      return details[Number(id.slice(1))];
    },
  };
  const options = { report, api, progressResource: { data: null } };
  const sources = await setupReportPage(options).loadEvidence();
  const view = setupReportPage({ ...options, sources });
  const section = () => {
    const found = findNodes(view.render(), (node) => node.props.id === "report-rounds");
    assert.equal(found.length, 1, "报告必须有一个独立的逐轮复盘区");
    return [found[0]];
  };
  const button = (n) => findNodes(section(), (node) => node.type === "button" && textContent(node) === "第 " + n + " 轮")[0];
  return {
    requested, turns, details, report, session, sources, button, text: () => textContent(section()),
    render: () => view.render(),
    conclusion: () => textContent(findNodes(view.render(), (node) => node.props["aria-labelledby"] === "report-conclusion")),
    sourceSummary: () => textContent(findNodes(view.render(), (node) =>
      node.type === "details" && textContent(node).includes("评分来源与报告编号"))),
    original: () => findNodes(section(), (n) => n.props["data-original"] != null)[0]?.props["data-original"],
  };
}

test("报告首屏交代客户提前结束的原因和评分范围，受控或结束回执不一致时不推断", async () => {
  for (const mode of ["ordinary", "reportOnly", "sessionOnly", "controlled", "mismatch", "missingOtherTurn"]) {
    const view = await roundReviewFixture(({report, session, turns}) => {
      const message = "我已经提醒过了，今天谈到这里。";
      turns[2].studentAnswer.text = "滚开";
      turns[2].roleReply.text = message;
      report.conversationEnd = { reason: "repeated_hostility", turn: 3, message };
      session.conversationEnd = { ...report.conversationEnd, turn: mode === "mismatch" ? 2 : 3 };
      if (mode === "reportOnly") delete session.conversationEnd;
      if (mode === "sessionOnly") delete report.conversationEnd;
      session.controlledMode = mode === "controlled";
      report.quality = "insufficient";
      report.overallScore = report.overallScoreDisplay = null;
      report.criteria = mode === "missingOtherTurn"
        ? [{code: "D1.1", status: "not_observed", evidence: [{utteranceId: "a0"}]}] : [];
      if (mode === "missingOtherTurn") turns[0].turnId = "unknown";
    });
    if (!["controlled", "mismatch"].includes(mode)) {
      assert.match(view.conclusion(), /第 3 轮.*结束.*人身攻击.*评分/s);
      assert.match(view.conclusion(), /综合分.*证据不足/s);
      assert.doesNotMatch(view.conclusion(), /暂不评分/);
      assert.match(view.text(), /滚开.*我已经提醒过了.*1 \/ 5/s);
    } else {
      assert.doesNotMatch(view.conclusion(), /人身攻击/);
      assert.doesNotMatch(view.text(), /我已经提醒过了/);
    }
  }
});

test("报告第一屏重点指向有证据的第二轮，标出另一指标的可保留原话，M1 装配后提供真实重答入口", async () => {
  const view = await roundReviewFixture();
  const conclusion = view.conclusion();
  assert.match(conclusion, /先练「方案对比」.*对比可行备选.*第 2 轮/s);
  assert.match(conclusion, /先评估成本/);
  assert.match(conclusion, /从对方的角度想.*方案/s);
  assert.match(conclusion, /重答第 2 轮/);
  assert.doesNotMatch(conclusion, /重答第 1 轮/);
  assert.match(conclusion, /值得保留.*先给结论.*第 1 轮.*周四交付/s);
  assert.match(view.text(), /脱稿重答/);
});

test("负向原话单独支撑 1 级时，即便维度未计分也显示原话、评语和重答入口", async () => {
  const view = await roundReviewFixture(({ report, session, turns, details }) => {
    const text = "你是傻子";
    const answer = turns[0].studentAnswer;
    answer.text = answer.segments[0].text = details[0].utterances[0].text = text;
    const profile = "byok-deepseek-json-v1-claims-v1-rev-v5";
    Object.assign(report.generatedBy, { judgeProvider: "openai-compatible", providerProfileId: profile });
    report.comparisonKey.providerProfileId = profile;
    report.quality = session.report.quality = "insufficient";
    report.overallScore = report.overallScoreDisplay = null;
    report.summary = "本次练习中，暂未找到足以评分的作答依据。";
    report.coverage = { observedCriteria: 1, boundCriteria: 2 };
    report.dimensions = [{ code: "D5", name: "沟通协作", status: "not_observed", score: null,
      criteria: ["D5.1", "D5.2"], observedCriteria: 1, weight: 1 }];
    report.criteria = [
      { code: "D5.1", status: "observed", level: 1, finding: "人身攻击让合作难以继续。", action: "先道歉，再说明分歧。",
        stability: { samples: 3, primaryLevel: null, resampleLevel: 1, adjudicationLevel: 1, agreement: "exact", delta: 0 },
        evidence: [{ utteranceId: "a0", segmentId: "s", startCp: 0, endCp: text.length, quote: text }] },
      { code: "D5.2", status: "not_observed", notObservedReason: "no_opportunity" },
    ];
  });
  assert.match(view.conclusion(), /优点.*不足.*评分.*缺少依据/s);
  assert.match(view.conclusion(), /已评单项.*未生成综合分.*D5\.1 · 1 级.*你是傻子.*人身攻击让合作难以继续.*重答第 1 轮/s);
  assert.doesNotMatch(view.conclusion(), /暂不评分|暂未找到足以评分|值得保留/);
  assert.match(view.text(), /DeepSeek API 评审.*整场评审.*引用了这轮原话.*D5\.1.*1 级.*你是傻子.*人身攻击让合作难以继续.*本机补充建议.*刚才语气太冲/s);
  assert.doesNotMatch(view.text(), /本机自检分|1\s*\/\s*5/);
  const cards = setupReportPage({ report: view.report, progressResource: {data: null}, sources: view.sources, renderCards: true });
  assert.match(cards.text, /沟通协作.*仅单项等级/s);
  assert.match(cards.text, /首次未给出有效等级.*第二次 1 级.*追加复评 1 级/);
  assert.doesNotMatch(cards.text, /首次\s*级|首次 0 级/);
});

test("同段原话在一项得高分、另一项得低分时，不把有争议的句子单独推荐为值得保留", async () => {
  const view = await roundReviewFixture(({ report }) => {
    report.criteria[1].level = 2;
    report.criteria[1].evidence = [{ utteranceId: "a0", segmentId: "s", quote: "周四", startCp: 7, endCp: 9 }];
  });
  assert.doesNotMatch(view.conclusion(), /值得保留/);
  assert.match(view.conclusion(), /D4\.2 · 2 级.*周四.*重答第 1 轮/s);
  assert.match(view.text(), /D4\.2.*2 级.*D1\.1.*4 级/s);
  // 同轮另一段低分引文没有重叠，保留独立的亮点。
  Object.assign(view.report.criteria[1].evidence[0], { quote: "我来协调", startCp: 0, endCp: 4 });
  assert.match(view.conclusion(), /值得保留.*周四交付/s);
});

function allStrong({ report }) {
  report.criteria[1].level = 4;
  report.dimensions[1].score = 85;
}

test("全强项只为首屏已核验指标提供巩固入口，复盘预选同项且可切回通用自检", async () => {
  const view = await roundReviewFixture(allStrong);
  assert.match(view.conclusion(), /巩固.*重答第 1 轮/s);
  assert.doesNotMatch(view.conclusion(), /薄弱|重答第 2 轮|从对方的角度想/);
  const rewrite = () => findNodes(view.render(), node => node.props["data-original"] != null)[0].props;
  const select = () => findNodes(view.render(), node => node.type === "select" && textContent(node).includes("通用自检"))[0];
  assert.equal(select().props.value, "D1.1");
  assert.equal(rewrite()["data-target"], "D1.1");
  assert.equal(rewrite()["data-review"], false);
  select().props.onChange({ target: { value: "" } });
  assert.equal(select().props.value, "");
  assert.equal(rewrite()["data-target"], undefined);
  view.button(2).props.onClick();
  assert.equal(rewrite()["data-target"], "D4.2");
  findNodes(view.render(), node => node.type === "button" && textContent(node) === "重答第 1 轮")[0].props.onClick();
  const dialog = textContent(findNodes(view.render(), node => node.props.role === "dialog"));
  assert.match(dialog, /重答第 1 轮.*怎么安排交付？/s);
  assert.doesNotMatch(dialog, /周四交付|工期受什么影响/);
});

test("全强项受控、所有引文错位或有未定级指标时不新增巩固入口", async () => {
  for (const change of [
    ({ session }) => { session.controlledMode = true; },
    ({ report }) => { for (const item of report.criteria) item.evidence[0].startCp += 1; },
    ({ report }) => { report.criteria[1] = { code: "D4.2", status: "not_observed", notObservedReason: "rater_disagreement" }; },
  ]) {
    const view = await roundReviewFixture(args => { allStrong(args); change(args); });
    assert.doesNotMatch(view.conclusion(), /巩固|重答第/);
    assert.equal(findNodes(view.render(), n => Boolean(n.props["data-target"])).length, 0);
  }
});

test("只替换本机模拟评审精确模板，逐轮、首屏和明细一致，原报告及真实评语保留", async () => {
  const template = "mock judge：D1.1 在已确认作答中有可定位证据。";
  const view = await roundReviewFixture(({ report }) => {
    report.generatedBy.judgeProvider = "mock";
    report.criteria[0].finding = template;
    report.criteria[1].finding = "mock judge：D4.2 在已确认作答中有可定位证据。";
    allStrong({ report });
  });
  assert.doesNotMatch(textContent(view.render()), /mock judge/);
  assert.match(view.conclusion(), /模拟评审.*先给结论/s);
  assert.match(view.text(), /模拟评审.*先给结论/s);
  assert.equal(view.report.criteria[0].finding, template);
  for (const [provider, finding] of [["chatgpt-plan", template], ["mock", template + "请补上时间。"]]) {
    const real = await roundReviewFixture(({ report }) => {
      report.generatedBy.judgeProvider = provider;
      report.criteria[0].finding = finding;
    });
    assert.ok(real.text().includes(finding));
  }
});

test("两轮请求互换了合法详情时不按返回编号重新拼接成可重答原话", async () => {
  const view = await roundReviewFixture(({ details }) => {
    [details[0], details[1]] = [details[1], details[0]];
  });
  assert.deepEqual(view.sources.details, []);
  assert.deepEqual(view.sources.utterances, []);
  assert.equal(view.sources.missingTurns, false);
  assert.doesNotMatch(view.conclusion(), /重答第|值得保留|从对方的角度想/);
  assert.match(view.conclusion(), /评语待核对/);
});

test("等候原文和网络失败时首屏不抢先显示待核对的引文及点评，原报告可读", async () => {
  const fixture = await roundReviewFixture();
  for (const sourceState of [{ loading: true }, { error: new Error("offline") }]) {
    const view = setupReportPage({ report: fixture.report, sourceState, progressResource: { data: null } });
    const conclusion = textContent(findNodes(view.tree, node => node.props["aria-labelledby"] === "report-conclusion"));
    assert.doesNotMatch(conclusion, /先评估成本|方案比较不足|重答第/);
    assert.match(conclusion, sourceState.loading ? /正在核对作答原文/ : /评语待核对/);
    assert.ok(view.text.includes(fixture.report.summary));
  }
});

test("受控、缺少明确场次属性、错引、未确认和问题错位都不显示听者判断或重答入口，并保留能核验的内容", async () => {
  const round2Only = [
    ({ report }) => { report.criteria[1].evidence[0].startCp = 1; },
    ({ details }) => { details[1].utterances[0].confirmed = false; },
    ({ details }) => { details[1].question = { text: "其他问题" }; },
    ({ turns }) => { turns[1].question.text = ""; },
    ({ details }) => { details[1].modality = "voice"; },
  ];
  const sessionWide = [
    ({ session }) => { session.controlledMode = true; },
    ({ session }) => { delete session.controlledMode; },
    ({ session }) => { session.timepoint = "T4"; },
    ({ session }) => { session.report.available = false; },
  ];
  for (const change of [...sessionWide, ...round2Only]) {
    const view = await roundReviewFixture(change);
    assert.doesNotMatch(view.conclusion(), /重答第|从对方的角度想/);
    view.button(2).props.onClick();
    assert.doesNotMatch(view.text(), /脱稿重答/);
  }
  // 仅第二轮失配时，第一轮已核验的可保留表现仍正常显示
  for (const change of round2Only) {
    const view = await roundReviewFixture(change);
    assert.match(view.conclusion(), /值得保留.*先给结论.*周四交付/s);
  }
});

test("点评跨轮时标注涉及多轮并提供各轮重答入口，跨轮引用不全时隐藏该指标的整场听者判断", async () => {
  const valid = await roundReviewFixture(({ report }) => {
    report.criteria[1].evidence.push(...report.criteria[0].evidence);
  });
  assert.match(valid.conclusion(), /涉及多轮.*第 1 轮.*周四交付.*第 2 轮.*先评估成本.*从对方的角度想.*重答第 1 轮.*重答第 2 轮/s);

  const findButton = (tree, label) => findNodes(Array.isArray(tree) ? tree : [tree], (n) => n.type === "button" && textContent(n) === label)[0];
  const findDialog = (tree) => findNodes(Array.isArray(tree) ? tree : [tree], (n) => n.props.role === "dialog")[0];
  findButton(valid.render(), "重答第 1 轮").props.onClick();
  let dialog = findDialog(valid.render());
  assert.ok(dialog, "跨轮点击重答第 1 轮应打开真实弹窗");
  assert.match(textContent(dialog), /重答第 1 轮.*怎么安排交付？/s);
  assert.doesNotMatch(textContent(dialog), /我来协调|周四交付|开始录音/);
  assert.match(textContent(dialog), /口述练习/);
  findNodes([dialog], (n) => n.type === "button" && n.props["aria-label"] === "关闭对话框")[0].props.onClick();
  assert.equal(findDialog(valid.render()), undefined);

  findButton(valid.render(), "重答第 2 轮").props.onClick();
  dialog = findDialog(valid.render());
  assert.ok(dialog, "跨轮点击重答第 2 轮应打开真实弹窗");
  assert.match(textContent(dialog), /重答第 2 轮.*工期受什么影响？/s);
  assert.doesNotMatch(textContent(dialog), /先评估成本|怎么安排交付|开始录音/);
  assert.match(textContent(dialog), /口述练习/);

  const incomplete = await roundReviewFixture(({ report }) => {
    report.criteria[1].evidence.push({ ...report.criteria[0].evidence[0], startCp: 8 });
  });
  assert.doesNotMatch(incomplete.conclusion(), /涉及多轮|从对方的角度想|重答第/);
  assert.doesNotMatch(incomplete.conclusion(), /先评估成本|方案比较不足|补齐对比维度/);
  assert.match(incomplete.conclusion(), /评语待核对/);
  assert.match(incomplete.conclusion(), /值得保留.*先给结论.*周四交付/s);
});

test("首屏按已核验的问题和原话直达本轮改写，受控场次不显示入口", async () => {
  const view = await roundReviewFixture();
  assert.match(view.conclusion(), /当时对方问.*工期受什么影响？.*第 2 轮原话.*先评估成本/s);
  const action = () => findNodes(view.render(), n => n.type === "button" && textContent(n) === "改写第 2 轮");
  assert.equal(action().length, 1);
  action()[0].props.onClick();
  const editor = findNodes(view.render(), n => n.props["data-resume"]);
  assert.equal(editor[0].props["data-original"], view.turns[1].studentAnswer.text);
  assert.equal(editor[0].props["data-target"], "D4.2");
  assert.match(view.text(), /D4.2.*对比可行备选/);
  view.sources.session.controlledMode = true;
  assert.equal(action().length, 0);
});

test("模拟练习的通用改法和示例按指标替换，特定建议和存档保留原样", async () => {
  const action = "把证据所在的句子再讲具体一点，便于对方核对。";
  const example = "示范：给出可核对的时间点、责任人或完成标志。";
  const view = await roundReviewFixture(({ report }) => {
    report.generatedBy.judgeProvider = "mock";
    for (const item of report.criteria.slice(0, 2)) {
      Object.assign(item, { finding: `mock judge：${item.code} 在已确认作答中有可定位证据。`, action, example });
    }
  });
  assert.match(view.conclusion(), /用相同标准比较两种方案/);
  assert.match(view.text(), /开头用一句话说出结论/);
  assert.doesNotMatch(view.conclusion(), /把证据所在|给出可核对的时间点/);
  assert.equal(view.report.criteria[1].action, action);
  assert.equal(view.report.criteria[1].example, example);
  view.report.criteria[1].action = "保留特定建议。";
  assert.match(view.conclusion(), /保留特定建议/);
});

test("回到原话与草稿仅在轮次和指标完整核验后打开改写，部分引文或受控场次不直达", async () => {
  const fixture = await roundReviewFixture();
  const reportState = {
    sessionId: fixture.report.sessionId, report: fixture.report, sources: null,
    resume: { utterance: "a1", criterion: "D4.2" },
  };
  const view = setupReportPage({ reportState, progressResource: { data: null } });
  const resumed = () => findNodes(view.render(), node => node.props["data-resume"]);
  assert.equal(resumed().length, 0);
  reportState.sources = fixture.sources;
  assert.equal(resumed()[0].props["data-original"], fixture.turns[1].studentAnswer.text);
  assert.equal(resumed()[0].props["data-target"], "D4.2");
  reportState.sources.session.studyArm = "control";
  assert.equal(resumed().length, 0);
  reportState.sources.session.studyArm = null;
  fixture.report.criteria[1].evidence.push({ ...fixture.report.criteria[0].evidence[0], quote: "错引" });
  assert.equal(resumed().length, 0);
});

test("同页切换账号不能复用原报告，切换回看定位不能保留重答或重开旧稿", async () => {
  const first = await roundReviewFixture();
  const authState = { principal: { id: "first", kind: "account", consents: [] } };
  const reportState = { sessionId: first.report.sessionId, report: first.report, sources: first.sources };
  const view = setupReportPage({ reportState, authState, progressResource: { data: null }, cachePerMount: true, settingsMode: "live" });
  assert.match(view.text, /我来协调/);
  reportState.report = null;
  authState.principal = { id: "second", kind: "account", consents: [] };
  assert.doesNotMatch(textContent(view.render()), /我来协调|先评估成本|重答第|合成报告/);
  reportState.report = first.report;
  authState.principal = { id: "first", kind: "account", consents: [] };
  const dialog = () => findNodes(view.render(), n => n.props.role === "dialog")[0];
  findNodes(view.render(), n => n.type === "button" && textContent(n) === "重答第 2 轮")[0].props.onClick();
  assert.ok(dialog());
  reportState.resume = { utterance: "a0", criterion: "D1.1" };
  assert.equal(dialog(), undefined);
  delete reportState.resume;
  assert.equal(dialog(), undefined);
  reportState.baseUrl = "/another-api";
  reportState.report = null;
  assert.doesNotMatch(textContent(view.render()), /我来协调|先评估成本|重答第|合成报告/);
});

test("逐轮选择尚未完整核验的跨轮指标时，不能改用同轮其他指标重答", async () => {
  const fixture = await roundReviewFixture(({ report }) => {
    report.criteria[1].evidence[0].startCp = 1;
    report.criteria[1].evidence.push(...report.criteria[0].evidence);
  });
  const rounds = () => findNodes(fixture.render(), n => n.props.id === "report-rounds");
  const select = () => findNodes(rounds(), n => n.type === "select")[0];
  assert.equal(select().props.value, "D4.2");
  assert.doesNotMatch(fixture.text(), /脱稿重答/);
  select().props.onChange({ target: { value: "D1.1" } });
  assert.match(fixture.text(), /脱稿重答.*针对 D1.1/);
});

test("M1 整页点击重答与脱稿重答挂载真实 RoundRetry，关闭、切账号、切报告与证据失效均立刻清理且不重开", async () => {
  const first = await roundReviewFixture();
  const second = await roundReviewFixture(({ report, session, details }) => {
    report.sessionId = "s-weak-2";
    report.reportId = "r-weak-2";
    session.sessionId = "s-weak-2";
    session.report.reportId = "r-weak-2";
    for (const detail of details) detail.sessionId = "s-weak-2";
  });
  const authState = { principal: { id: "acc-1", kind: "account", handle: "user-1", consents: [] } };
  const reportState = { sessionId: first.report.sessionId, report: first.report, sources: first.sources, sourceState: undefined };
  const view = setupReportPage({ report: first.report, progressResource: { data: null }, authState, reportState });

  const renderTree = () => view.render();
  const nodesOf = (root, predicate) => findNodes(Array.isArray(root) ? root : [root], predicate);
  const dialogOf = (tree) => nodesOf(tree, (n) => n.props.role === "dialog")[0];
  const buttonOf = (tree, label) => nodesOf(tree, (n) => n.type === "button" && textContent(n) === label)[0];

  // 未打开重答弹窗时不显示口述练习；mock 模式下 ReportPracticeGoal 也不显示
  assert.doesNotMatch(textContent(renderTree()), /核对本次复练目标|口述练习/);

  // 1. 首屏点击「重答第 2 轮」：盲答初态不渲染原答、提供口述练习入口、按需提示、实质改写后开放 D4.2 自检
  buttonOf(renderTree(), "重答第 2 轮").props.onClick();
  let tree = renderTree();
  let dialog = dialogOf(tree);
  assert.ok(dialog, "点击重答第 2 轮应真实挂载 RoundRetry");
  assert.match(textContent(dialog), /重答第 2 轮.*工期受什么影响？/s);
  assert.match(textContent(dialog), /口述练习/);
  assert.doesNotMatch(textContent(dialog), /先评估成本|再确定工期|除了这个做法还有别的方案吗|开始录音/);

  // M3：在文字草稿输入后切换到真实 RetryVoice，返回文字时卸载口述并完整保留文字草稿
  nodesOf(dialog, (n) => n.type === "textarea")[0].props.onChange({ target: { value: "切口述前已写好的文字草稿" } });
  dialog = dialogOf(renderTree());
  buttonOf(dialog, "口述练习").props.onClick();
  dialog = dialogOf(renderTree());
  assert.match(textContent(dialog), /工期受什么影响？.*本机口述练习.*仅本机内存 · 120 秒.*开始录音/s);
  assert.doesNotMatch(textContent(dialog), /先评估成本|再确定工期/);
  buttonOf(dialog, "返回文字").props.onClick();
  dialog = dialogOf(renderTree());
  assert.doesNotMatch(textContent(dialog), /本机口述练习|开始录音/);
  assert.equal(nodesOf(dialog, (n) => n.type === "textarea")[0].props.value, "切口述前已写好的文字草稿");

  buttonOf(dialog, "给我提示").props.onClick();
  dialog = dialogOf(renderTree());
  assert.match(textContent(dialog), /除了这个做法还有别的方案吗/);
  assert.doesNotMatch(textContent(dialog), /先评估成本，再确定工期。/);

  const textarea = nodesOf(dialog, (n) => n.type === "textarea")[0];
  textarea.props.onChange({ target: { value: "方案A先控成本周四交付，方案B延后两天保完整范围，我建议方案A。" } });
  dialog = dialogOf(renderTree());
  buttonOf(dialog, "对照原回答").props.onClick();
  dialog = dialogOf(renderTree());
  assert.match(textContent(dialog), /原回答.*先评估成本，再确定工期。.*重答自检.*备选方案/s);

  // 关闭弹窗并重开：不残留草稿与提示
  nodesOf(dialog, (n) => n.type === "button" && n.props["aria-label"] === "关闭对话框")[0].props.onClick();
  assert.equal(dialogOf(renderTree()), undefined);
  buttonOf(renderTree(), "重答第 2 轮").props.onClick();
  dialog = dialogOf(renderTree());
  assert.equal(nodesOf(dialog, (n) => n.type === "textarea")[0].props.value, "");
  assert.doesNotMatch(textContent(dialog), /除了这个做法还有别的方案吗/);

  // 2. 切换账号：弹窗立即卸载；切回原账号不自动重开
  nodesOf(dialog, (n) => n.type === "textarea")[0].props.onChange({ target: { value: "账号1临时重答草稿" } });
  authState.principal = { id: "acc-2", kind: "account", handle: "user-2", consents: [] };
  assert.equal(dialogOf(renderTree()), undefined, "切换账号后弹窗必须立即卸载");
  authState.principal = { id: "acc-1", kind: "account", handle: "user-1", consents: [] };
  assert.equal(dialogOf(renderTree()), undefined, "切回原账号后不得自动重开旧弹窗");

  // 3. 逐轮复盘点击「脱稿重答」打开第 1 轮（D1.1），随后切换报告立刻卸载且切回不重开
  buttonOf(renderTree(), "脱稿重答").props.onClick();
  dialog = dialogOf(renderTree());
  assert.ok(dialog, "逐轮复盘点击脱稿重答应挂载第 1 轮 RoundRetry");
  assert.match(textContent(dialog), /重答第 1 轮.*怎么安排交付？/s);
  buttonOf(dialog, "给我提示").props.onClick();
  dialog = dialogOf(renderTree());
  assert.match(textContent(dialog), /你最想让我先记住的结论是什么/);

  reportState.sessionId = second.report.sessionId;
  reportState.report = second.report;
  reportState.sources = second.sources;
  assert.equal(dialogOf(renderTree()), undefined, "切换报告后弹窗必须立即卸载");
  reportState.sessionId = first.report.sessionId;
  reportState.report = first.report;
  reportState.sources = first.sources;
  assert.equal(dialogOf(renderTree()), undefined, "切回原报告后不得自动重开旧弹窗");

  // 4. 证据失效：打开第 2 轮后使第 2 轮证据失配，弹窗立刻卸载且恢复后不自动重开
  buttonOf(renderTree(), "重答第 2 轮").props.onClick();
  assert.ok(dialogOf(renderTree()));
  const savedStart = first.report.criteria[1].evidence[0].startCp;
  first.report.criteria[1].evidence[0].startCp = 1;
  assert.equal(dialogOf(renderTree()), undefined, "目标证据失效后弹窗必须立即卸载");
  first.report.criteria[1].evidence[0].startCp = savedStart;
  assert.equal(dialogOf(renderTree()), undefined, "证据恢复后不得自动重开旧弹窗");

  // 5. 原分数与改写原答保持不变
  tree = renderTree();
  assert.match(textContent(tree), /68\.0/);
  const rounds = findNodes(tree, (n) => n.props.id === "report-rounds");
  assert.equal(findNodes(rounds, (n) => n.props["data-original"] != null)[0]?.props["data-original"], first.turns[0].studentAnswer.text);
});

test("M2 报告页接入 ReportPracticeGoal：默认零请求、主动核对剥离草稿、账号/场次切换卸载且受控隐藏", async () => {
  const first = await roundReviewFixture(({ report, session }) => {
    report.sessionId = "s-p04-1";
    report.reportId = "r-p04-1";
    report.scenarioStableKey = "p04";
    report.dimensions[1].score = 88.0;
    report.criteria[1].level = 4; // 全强项无弱项：普通有效报告仍可核对复练目标
    session.sessionId = "s-p04-1";
    session.scenarioStableKey = "p04";
    session.report.reportId = "r-p04-1";
  });
  const second = await roundReviewFixture(({ report, session, details }) => {
    report.sessionId = "s-p04-2";
    report.reportId = "r-p04-2";
    report.scenarioStableKey = "p05";
    session.sessionId = "s-p04-2";
    session.scenarioStableKey = "p05";
    session.report.reportId = "r-p04-2";
    for (const detail of details) detail.sessionId = "s-p04-2";
  });

  const listCalls = [];
  const api = {
    listPracticeNotes: async (owner) => {
      listCalls.push(owner);
      return {
        items: [
          {
            sessionId: "origin-c01",
            utteranceId: "answer-05",
            criterionCode: "D6.3",
            scenarioStableKey: "c01",
            planned: true,
            draft: "UNIT-SECRET-DRAFT-MUST-NOT-RENDER",
            comparisonSessionId: "s-p04-1",
            comparisonScenarioKey: "p04",
            createdAt: "2026-12-01T08:00:00Z",
            updatedAt: "2026-12-01T08:00:00Z",
            expiresAt: "2099-01-01T00:00:00Z",
          },
        ],
      };
    },
  };
  const authState = { principal: { id: "local-acc-1", kind: "account", handle: "user-1", consents: [] } };
  const reportState = { sessionId: first.report.sessionId, report: first.report, sources: first.sources, sourceState: undefined };
  const view = setupReportPage({
    report: first.report,
    progressResource: { data: null },
    api,
    authState,
    reportState,
    settingsMode: "live",
  });
  const nodesOf = (root, predicate) => findNodes(Array.isArray(root) ? root : [root], predicate);
  const buttonOf = (tree, label) => nodesOf(tree, (n) => n.type === "button" && textContent(n) === label)[0];

  // 默认加载普通有效报告：显示入口但 0 请求，且不泄露草稿、未开重答弹窗时不显示口述入口
  let tree = view.render();
  assert.ok(buttonOf(tree, "核对本次复练目标"), "无弱项普通报告也应提供复练目标核对入口");
  assert.equal(listCalls.length, 0, "默认加载报告不得主动拉取本机计划");
  assert.doesNotMatch(textContent(tree), /UNIT-SECRET-DRAFT-MUST-NOT-RENDER|口述练习/);

  // 主动点击后才拉取一次，匹配目标并剥离草稿正文
  buttonOf(tree, "核对本次复练目标").props.onClick();
  await new Promise((resolve) => setTimeout(resolve, 0));
  tree = view.render();
  assert.deepEqual(listCalls, ["local-acc-1"]);
  assert.match(textContent(tree), /D6\.3.*原题 C01 第 5 轮 · 本次换题 P04.*去训练中心对照换题原话/s);
  assert.doesNotMatch(textContent(tree), /UNIT-SECRET-DRAFT-MUST-NOT-RENDER/);

  // 切换账号：旧目标面板立即卸载并复位；切回原账号不自动重查
  authState.principal = { id: "local-acc-2", kind: "account", handle: "user-2", consents: [] };
  tree = view.render();
  assert.ok(buttonOf(tree, "核对本次复练目标"), "新账号应复位为未展开初始态");
  assert.equal(buttonOf(tree, "收起复练目标"), undefined);
  assert.equal(listCalls.length, 1);

  authState.principal = { id: "local-acc-1", kind: "account", handle: "user-1", consents: [] };
  tree = view.render();
  assert.ok(buttonOf(tree, "核对本次复练目标"));
  assert.equal(listCalls.length, 1);

  // 再次展开后切换场次：旧场次目标立即卸载复位
  buttonOf(tree, "核对本次复练目标").props.onClick();
  await new Promise((resolve) => setTimeout(resolve, 0));
  tree = view.render();
  assert.ok(buttonOf(tree, "收起复练目标"));
  reportState.sessionId = second.report.sessionId;
  reportState.report = second.report;
  reportState.sources = second.sources;
  tree = view.render();
  assert.ok(buttonOf(tree, "核对本次复练目标"), "切换场次后旧目标面板必须卸载复位");
  assert.equal(buttonOf(tree, "收起复练目标"), undefined);

  // 受控记录隐藏目标核对入口
  second.sources.session.controlledMode = true;
  tree = view.render();
  assert.equal(buttonOf(tree, "核对本次复练目标"), undefined, "受控记录不得渲染目标核对入口");
  assert.equal(listCalls.length, 2);
});

test("RoundReview 仅在提供 onRetry 且存在已核验目标时展示脱稿重答并回传准确目标", async () => {
  const fixture = await roundReviewFixture();
  const load = createSourceLoader({
    mocks: {
      "@/components/domain/RewritePractice": {
        RewritePractice: () => React.createElement("div", null, "动手改写"),
      },
    },
  });
  const { buildRetryTargets } = load("lib/retry-target.ts");
  const retryTargets = buildRetryTargets(fixture.report, fixture.sources);
  assert.equal(retryTargets.length, 2);

  const mountRoundReview = (extraProps) => {
    const driver = createPageDriver();
    const scopedLoad = createSourceLoader({
      mocks: {
        react: { ...React, ...driver.hooks },
        "@/stores/auth": { useAuth: () => ({ principal: null }) },
        "@/components/domain/RewritePractice": {
          RewritePractice: () => React.createElement("div", null, "动手改写"),
        },
      },
    });
    const { RoundReview } = scopedLoad("components/domain/RoundReview.tsx");
    let tree;
    const render = () => {
      tree = driver.render(() => React.createElement(RoundReview, {
        report: fixture.report,
        turns: fixture.sources.completed,
        details: fixture.sources.details,
        loading: false,
        allowRewrite: true,
        simulated: false,
        retryTargets,
        ...extraProps,
      }));
    };
    render();
    const button = (label) => findNodes(tree, (n) => n.type === "button" && textContent(n) === label)[0];
    return {
      text: () => textContent(tree),
      button,
      click(label) {
        const node = button(label);
        assert.ok(node, `应存在按钮：${label}`);
        node.props.onClick();
        render();
      },
    };
  };

  // 未传 onRetry 时不显示占位按钮
  const unwired = mountRoundReview({});
  assert.doesNotMatch(unwired.text(), /脱稿重答/);

  // 传入 onRetry 后第 1、2 轮各回传对应轮次的已核目标，无引用的第 3 轮隐藏入口
  const opened = [];
  const wired = mountRoundReview({ onRetry: (target) => opened.push(target) });
  assert.match(wired.text(), /脱稿重答/);
  wired.click("脱稿重答");
  assert.deepEqual(opened[0], {
    sessionId: fixture.report.sessionId,
    utteranceId: "a0",
    ordinal: 1,
    question: "怎么安排交付？",
    original: "我来协调。\n📆周四交付。",
    criterionCode: "D1.1",
  });
  wired.click("第 2 轮");
  wired.click("脱稿重答");
  assert.deepEqual(opened[1], {
    sessionId: fixture.report.sessionId,
    utteranceId: "a1",
    ordinal: 2,
    question: "工期受什么影响？",
    original: "先评估成本，再确定工期。",
    criterionCode: "D4.2",
  });
  wired.click("第 3 轮");
  assert.doesNotMatch(wired.text(), /脱稿重答/);

  // 受控模式（allowRewrite: false）隐藏入口
  const controlled = mountRoundReview({ allowRewrite: false, onRetry: () => {} });
  assert.doesNotMatch(controlled.text(), /脱稿重答/);
});

test("RoundReview 同轮多个已核验指标切换改写指标后，脱稿重答回传切换后的目标", async () => {
  const fixture = await roundReviewFixture(({ report }) => {
    report.criteria[1].evidence = [
      { utteranceId: "a0", segmentId: "s", quote: "周四交付", startCp: 7, endCp: 11 },
    ];
  });
  const driver = createPageDriver();
  const scopedLoad = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks },
      "@/stores/auth": { useAuth: () => ({ principal: null }) },
      "@/components/domain/RewritePractice": {
        RewritePractice: () => React.createElement("div", null, "动手改写"),
      },
    },
  });
  const { buildRetryTargets } = scopedLoad("lib/retry-target.ts");
  const { RoundReview } = scopedLoad("components/domain/RoundReview.tsx");
  const retryTargets = buildRetryTargets(fixture.report, fixture.sources);
  const opened = [];
  let tree;
  const render = () => {
    tree = driver.render(() => React.createElement(RoundReview, {
      report: fixture.report,
      turns: fixture.sources.completed,
      details: fixture.sources.details,
      loading: false,
      allowRewrite: true,
      simulated: false,
      retryTargets,
      onRetry: (target) => opened.push(target),
    }));
  };
  render();
  findNodes(tree, (n) => n.type === "button" && textContent(n) === "脱稿重答")[0].props.onClick();
  assert.equal(opened[0].criterionCode, "D4.2");
  findNodes(tree, (n) => n.type === "select")[0].props.onChange({ target: { value: "D1.1" } });
  render();
  findNodes(tree, (n) => n.type === "button" && textContent(n) === "脱稿重答")[0].props.onClick();
  assert.equal(opened[1].criterionCode, "D1.1");
});

test("载入失败、只读历史、评审分歧与冲突时保留主报告和重试入口，不显示无依据听者判断", async () => {
  const fixture = await roundReviewFixture();
  const failed = setupReportPage({
    report: fixture.report,
    progressResource: { data: null },
    sourceState: { error: new Error("network"), loading: false, reload: () => {} },
  });
  assert.match(failed.text, /练习详情加载失败/);
  assert.match(failed.text, /先练「方案对比」/);
  assert.doesNotMatch(failed.text, /从对方的角度想|值得保留|重答第|脱稿重答/);

  const missingTurns = setupReportPage({
    report: fixture.report,
    progressResource: { data: null },
    sources: { ...fixture.sources, missingTurns: true },
  });
  assert.match(missingTurns.text, /作答原文加载失败/);
  assert.doesNotMatch(missingTurns.text, /从对方的角度想|值得保留|重答第|脱稿重答/);

  const conflict = await roundReviewFixture(({ report }) => {
    report.criteria[1].finding = "承诺‘明天全量交付’与题设冲突。";
  });
  assert.match(conflict.conclusion(), /评语待核对/);
  assert.doesNotMatch(conflict.conclusion(), /从对方的角度想|重答第/);
  assert.match(conflict.conclusion(), /值得保留.*先给结论.*周四交付/s);
});

test("对话来源按已完成轮次归并，优先标明预设降级，缺失轮次不套用提交配置", async () => {
  const view = await roundReviewFixture(({ report, turns }) => {
    report.coverage.completedTurns = 4;
    Object.assign(report.generatedBy, { actorProvider: "openai-compatible", actorModelId: "stale-at-submit" });
    Object.assign(turns[0], { actorSource: "openai-compatible", actorModelId: "org/actor-v1" });
    Object.assign(turns[1], { actorSource: "chatgpt-plan", actorModelId: "not-used", roleMode: "script_fallback" });
    turns[1].roleReply.source = "role_model";
    turns[2].actorModelId = "missing-provider";
  });
  assert.doesNotMatch(view.sourceSummary(), /stale-at-submit|not-used|missing-provider/);
  assert.match(view.sourceSummary(), /混合来源.*兼容接口（org\/actor-v1） 1 轮.*预设话术 1 轮.*来源未记录 2 轮/);
  assert.match(view.sourceSummary(), /评审模型 review-test/);
  assert.match(view.text(), /角色回应 · 兼容接口（org\/actor-v1）/);
  view.button(2).props.onClick();
  assert.match(view.text(), /角色回应 · 预设话术/);
  assert.doesNotMatch(view.text(), /not-used/);
  view.button(3).props.onClick();
  assert.match(view.text(), /角色回应 · 来源未记录/);
});

test("同一型号按各轮冻结的服务范围显示，评审配置和型号都不能替代缺失的角色范围", async () => {
  const view = await roundReviewFixture(({ report, turns }) => {
    report.generatedBy = { judgeProvider: "openai-compatible", providerProfileId: "byok-openai-compatible-ref-v6" };
    for (const [i, turn] of turns.entries()) {
      Object.assign(turn, { actorSource: "openai-compatible", actorModelId: "qwen3.5:4b",
        actorEndpointScope: ["loopback", "remote", undefined][i] });
      turn.roleReply.source = "role_model";
    }
  });
  assert.match(view.sourceSummary(), /混合来源.*本机接口（qwen3\.5:4b） 1 轮.*远程接口（qwen3\.5:4b） 1 轮.*兼容接口（qwen3\.5:4b） 1 轮/);
  for (const [index, expected] of ["本机接口", "远程接口", "兼容接口"].entries()) {
    view.button(index + 1).props.onClick();
    assert.ok(view.text().includes("角色回应 · " + expected + "（qwen3.5:4b）"));
    assert.match(view.text(), /本机 AI 评审/);
  }
});

test("DeepSeek 评审来源识别新版及旧版快照，保留未知版本的兼容接口标记", () => {
  const { judgeSource } = createSourceLoader()("lib/actor-source.ts");
  for (const source of ["http", "byok"]) {
    for (const version of [1, 2, 3, 4, 5, 6]) {
      const providerProfileId = `${source}-deepseek-json-v1-claims-v1-rev-v${version}`;
      const report = { generatedBy: { judgeProvider: "openai-compatible", providerProfileId } };
      assert.equal(judgeSource(report), version === 6 ? "兼容接口评审" : "DeepSeek API 评审");
    }
  }
});

test("同名的 DeepSeek 型号按实际连接逐轮标注，不能把旧记录或其他接口当成官方来源", async () => {
  const view = await roundReviewFixture(({ report, turns }) => {
    Object.assign(report.generatedBy, { judgeProvider: "openai-compatible", providerProfileId: "byok-deepseek-json-v1-claims-v1-rev-v3" });
    for (const [i, turn] of turns.entries()) {
      Object.assign(turn, { actorSource: "openai-compatible", actorModelId: "deepseek-flash",
        actorEndpointScope: "remote", actorService: ["deepseek", "other-compatible", undefined][i] });
      turn.roleReply.source = "role_model";
    }
  });
  assert.match(view.sourceSummary(), /混合来源.*DeepSeek API（deepseek-flash） 1 轮.*远程接口（deepseek-flash） 2 轮/);
  for (const [index, expected] of ["DeepSeek API", "远程接口", "远程接口"].entries()) {
    view.button(index + 1).props.onClick();
    assert.ok(view.text().includes("角色回应 · " + expected + "（deepseek-flash）"));
    assert.match(view.text(), /DeepSeek API 评审/);
  }
});

test("对话来源核对详情降级，并隐藏未核实或不宜公开的型号", async () => {
  const view = await roundReviewFixture(({ turns, details }) => {
    Object.assign(turns[0], { actorSource: "openai-compatible", actorModelId: "unused" });
    details[0].roleMode = "script_fallback";
    Object.assign(turns[1], { actorSource: "chatgpt-plan", actorModelId: "org/sk-test-invalid" });
    turns[1].roleReply.source = "role_model";
    Object.assign(turns[2], { actorSource: "chatgpt-plan", actorModelId: "https://example.invalid" });
  });
  assert.match(view.sourceSummary(), /预设话术 1 轮.*ChatGPT 订阅（型号未记录） 2 轮/);
  assert.doesNotMatch(view.sourceSummary(), /unused|sk-test|example\.invalid/);
  assert.match(view.text(), /角色回应 · 预设话术/);
  view.button(2).props.onClick();
  assert.match(view.text(), /角色回应 · ChatGPT 订阅（型号未记录）/);
  assert.doesNotMatch(view.text(), /sk-test/);
});

test("对话来源在练习未读到或加载失败时不推定外部 AI", () => {
  const report = makeBaseReport({ generatedBy: { actorProvider: "openai-compatible", actorModelId: "stale-at-submit" } });
  const show = (sourceState) => setupReportPage({ report, sourceState, progressResource: { data: null } }).text;
  assert.match(show({ loading: true }), /正在核对逐轮来源/);
  const failed = show({ error: new Error("offline") });
  assert.match(failed, /无法核对对话来源/);
  assert.doesNotMatch(failed, /对话角色[^。]*外部 AI|stale-at-submit/);
});

test("逐轮复盘只展示选中回合的提问、完整作答、来源和经码点核验的同指标反馈", async () => {
  const view = await roundReviewFixture();
  assert.equal(view.button(1).props["aria-pressed"], true);
  assert.equal(view.button(4), undefined);
  assert.match(view.text(), /逐轮复盘.*怎么安排交付？[\s\S]*我来协调。\n📆周四交付。/);
  assert.match(view.text(), /本地模拟/);
  assert.match(view.text(), /ChatGPT 订阅评审/);
  assert.match(view.text(), /D1\.1[\s\S]*周四交付[\s\S]*结构清晰[\s\S]*保持[\s\S]*先报交期/);
  assert.doesNotMatch(view.text(), /工期受什么影响|方案比较不足/);
  assert.equal(view.original(), view.turns[0].studentAnswer.text);
  assert.match(view.text(), /改写草稿只在当前轮临时保留，切换轮次或离开即清空/);
  view.button(2).props.onClick();
  assert.equal(view.button(2).props["aria-pressed"], true);
  assert.match(view.text(), /工期受什么影响/);
  assert.match(view.text(), /预设话术/);
  assert.match(view.text(), /先评估成本.*方案比较不足.*补齐对比维度/);
  assert.doesNotMatch(view.text(), /怎么安排交付|结构清晰|先报交期/);
  assert.equal(view.original(), view.turns[1].studentAnswer.text);
  view.button(3).props.onClick();
  assert.match(view.text(), /没有被评分引用的第三次回答/);
  assert.match(view.text(), /没有.*评分引用/);
  assert.doesNotMatch(view.text(), /AI 回复|结构清晰|方案比较不足/);
  assert.deepEqual(view.requested.sort(), ["t0", "t1"], "未引用的轮次直接复用已确认记录");
});

test("逐轮复盘拒绝错位引用、跨轮详情与未确认发言，受控练习隐藏改写", async () => {
  const view = await roundReviewFixture(({ report, session, details, turns }) => {
    session.controlledMode = true;
    report.generatedBy.judgeProvider = "mock";
    report.criteria[0].evidence[0].quote = "伪造的短引";
    details[1].turnId = "other-turn";
    turns[2].studentAnswer.confirmedAt = null;
  });
  assert.match(view.text(), /未能核验/);
  assert.match(view.text(), /模拟评审/);
  assert.doesNotMatch(view.text(), /改写草稿|动手改写|伪造的短引|结构清晰|先报交期|AI 评语|ChatGPT/);
  view.button(2).props.onClick();
  assert.match(view.text(), /未能核验/);
  assert.doesNotMatch(view.text(), /方案比较不足|补齐对比维度|动手改写/);
  view.button(3).props.onClick();
  assert.match(view.text(), /缺少已确认的作答/);
  assert.doesNotMatch(view.text(), /第三次回答|动手改写/);
});

test("report 页：个人成长以服务端同会话分组为准，研究提示仅在对应的受控施测中显示", () => {
  const report = makeBaseReport({
    comparisonKey: { providerProfileId: "plan", scriptFallbackUsed: false },
    generatedBy: { judgeProvider: "chatgpt-plan", judgeModelId: "test-model", providerProfileId: "plan", scorerPolicyVersion: "1" },
  });
  const session = { sessionId: report.sessionId, controlledMode: true, studyArm: "intervention", formId: "form_a", timepoint: "T0" };
  const progress = { recommendations: [], series: [{ assessmentMode: "external", points: [{ sessionId: report.sessionId }] }] };
  const show = (changes = {}, meta = session, data = progress) =>
    setupReportPage({ report: { ...report, ...changes }, session: meta, progressResource: { data } }).text;
  assert.match(show(), /已纳入个人成长曲线.*不接受 ChatGPT 套餐评审/);
  assert.match(show({}, session, { ...progress, baseline: session }), /本次是你的个人成长基线/);
  assert.doesNotMatch(show({}, { ...session, sessionId: "another" }), /研究用途/);
  assert.doesNotMatch(show({}, { ...session, controlledMode: false }), /研究用途|正式研究/);
  assert.doesNotMatch(show({}, session, null), /已纳入个人成长曲线/);
  const api = { generatedBy: { ...report.generatedBy, judgeProvider: "openai-compatible" } };
  assert.match(show(api), /正式研究仍需核验/);
  const fallback = show({ ...api, comparisonKey: { ...report.comparisonKey, scriptFallbackUsed: true } });
  assert.match(fallback, /预设话术.*不纳入成长曲线.*不能纳入正式研究/);
  assert.doesNotMatch(fallback, /已纳入个人成长曲线/);
  assert.match(show({ ...api, quality: "partial" }), /评分不完整.*不能纳入正式研究/);
});

test("report 页：无引用和原文请求失败时均保留受控施测元数据，未校验原文不可定位", async () => {
  const report = makeBaseReport();
  const meta = { sessionId: report.sessionId, controlledMode: true, studyArm: "control", formId: "form_a", timepoint: "T4" };
  const api = {
    session: async () => ({ ...meta, recentTurns: [{ turnId: "t1", studentAnswer: { utteranceId: "u1" } }] }),
    turn: async () => { throw new Error("offline"); },
  };
  const load = () => setupReportPage({ report, api, progressResource: { data: null } }).loadEvidence();
  const noEvidence = await load();
  assert.deepEqual(noEvidence.meta, meta);
  assert.equal(noEvidence.missingTurns, false);
  report.criteria[0].evidence = [{ utteranceId: "u1" }];
  const failed = await load();
  assert.deepEqual(failed.meta, meta);
  assert.equal(failed.missingTurns, true);
  assert.equal(failed.utterances.length, 0);
});

test("report 页：薄弱维度优先推荐非当前任务的专项复练链接且移除禁用占位按钮", () => {
  const view = setupReportPage({
    report: makeBaseReport(),
    progressResource: {
      data: {
        baseline: null,
        series: [],
        incomparable: [],
        notice: "test",
        recommendations: [
          {
            dimensionCode: "D4",
            criterionCode: "D4.2",
            reason: "该维度平均得分 50.0/100",
            scenarioStableKeys: ["c01", "i01", "p01", "p04"],
            status: "available",
          },
        ],
      },
      loading: false,
      error: null,
      reload: () => {},
    },
  });
  assert.equal(view.text.includes("专项训练尚未开放"), false);
  assert.match(view.text, /先练「方案对比」/);
  assert.match(view.text, /D4\.2 · 3 级/);
  assert.match(view.text, /补齐对比维度/);
  assert.doesNotMatch(view.text, /为中等表现|所有指标都显示为/);
  assert.match(view.text, /不计入个人成长基线/);
  assert.match(view.text, /本次未使用外部 AI 评估/);
  assert.ok(view.links.some((node) => node.props.href === "/account#model-connections"));
  assert.equal(view.alerts.length, 0);
  const target = view.links.find((node) => /专项|复练|去练习/.test(textContent(node)));
  assert.ok(target, "应渲染匹配 /专项|复练|去练习/ 的可执行链接");
  assert.equal(target.props.href, "/scenario?id=p04");
});

test("报告指向 D4.2 时，不能把同维度 D4.1 的题目当成对应复练", () => {
  const other = { status: "available", dimensionCode: "D4", criterionCode: "D4.1", scenarioStableKeys: ["c02"] };
  const exercise = recommendations => setupReportPage({
    report: makeBaseReport(),
    progressResource: { data: { recommendations, series: [], incomparable: [] }, loading: false, error: null },
  }).links.find(node => /专项/.test(textContent(node)))?.props.href;
  assert.equal(exercise([other]), "/catalog?dimension=D4");
  assert.equal(exercise([{ ...other, criterionCode: "D4.2", scenarioStableKeys: ["c01", "I01", "i02", "p01"] }]), "/catalog?dimension=D4");
  assert.equal(exercise([other, { ...other, criterionCode: "D4.2", scenarioStableKeys: ["p03"] }]), "/scenario?id=p03");
});

test("原评语只复述引文时，结论、维度表与指标卡保留依据和改法，不把阅读提示当成 AI 评语", () => {
  const quote = "我会先核对工期。";
  for (const finding of [quote, "你说：“我会先核对工期。”", "模型只复述了原话，未解释该项判断。"]) {
    const report = makeBaseReport({
      comparisonKey: { providerProfileId: "plan" },
      generatedBy: { judgeProvider: "chatgpt-plan", judgeModelId: "review-test" },
    });
    const criterion = report.criteria[1];
    Object.assign(criterion, { finding, evidence: [{ quote, utteranceId: "a1", segmentId: "s1" }],
      example: "先比较两套安排各需要多少人天。" });
    const before = structuredClone(report);
    const view = setupReportPage({ report, progressResource: { data: null }, renderCards: true });
    const section = label => textContent(findNodes(view.tree, n => n.props["aria-labelledby"] === label));
    const conclusion = section("report-conclusion");
    const evidence = section("report-evidence");
    for (const text of [conclusion, evidence]) {
      assert.ok(text.includes("D4.2") && text.includes(criterion.action) && text.includes(criterion.example));
      assert.equal(text.split(quote).length - 1, 1);
      assert.match(text, /本地提示.*建议/);
      assert.doesNotMatch(text, /AI 评语|模型只复述了原话|你说：/);
    }
    assert.equal(evidence.split("本地提示").length - 1, 2);
    assert.deepEqual(report, before);
  }
});

test("逐轮复盘区分复述和有具体判断的评语，只看本指标的引文", async () => {
  const view = await roundReviewFixture(({ report }) => {
    report.criteria[0].finding = "“周四交付。”";
    report.criteria[1].finding = "“先评估成本”点出了比较依据，尚未说清取舍。";
  });
  assert.match(view.text(), /本地提示.*建议/);
  assert.doesNotMatch(view.text(), /点评“周四交付/);
  assert.match(view.text(), /D1\.1.*“周四交付”/s);
  view.button(2).props.onClick();
  assert.match(view.text(), /点评“先评估成本”点出了比较依据，尚未说清取舍。/);
  assert.doesNotMatch(view.text(), /本地提示/);
});

test("评语中的承诺来自其他轮时只提示回看，不把承诺归到当前轮或更改评分", async () => {
  const finding = "将未经验证的联调延误说成事实，且承诺‘全部交付’与题设冲突。";
  const view = await roundReviewFixture(({ report, turns }) => {
    report.criteria[0].finding = finding;
    turns[1].roleReply.text = "请问能否全部交付？";
    turns[2].studentAnswer.text = "即使没有回复，我也先保证周五全部交付。";
  });
  assert.match(view.text(), /周四交付.*评语待核对.*第 3 轮/s);
  assert.doesNotMatch(view.text(), /联调延误|第 2 轮出现|我也先保证/);
  view.button(3).props.onClick();
  assert.match(view.text(), /保证周五全部交付.*没有对应的评分引用/s);
  assert.doesNotMatch(view.text(), /评语待核对|联调延误/);
});

test("同一指标引用多轮时只展示本轮已核引文并引导查看整场点评", async () => {
  const view = await roundReviewFixture(({ report }) => {
    report.criteria[0].evidence.push(report.criteria[1].evidence[0]);
    report.criteria[0].finding = "“先评估成本”涉及工期因素。";
  });
  assert.match(view.text(), /周四交付.*引用了多轮.*整场点评/s);
  assert.doesNotMatch(view.text(), /先评估成本|涉及工期因素/);
});

test("浏览器演示的固定量规名不误报为用户原话，只接受来源、指标和模板全部匹配的评语", () => {
  const template = "本项演示如何评价「对比可行备选」。";
  const display = (overrides = {}, finding = template) => {
    const report = makeBaseReport({ generatedBy: {
      providerProfileId: "mock-poc-01", judgeModelId: "mock-judge-a-v1", ...overrides,
    } });
    Object.assign(report.criteria[1], { finding,
      evidence: [{ quote: "周四可以吗？", utteranceId: "a1", segmentId: "s1" }] });
    const before = structuredClone(report);
    const view = setupReportPage({ report, progressResource: { data: null }, renderCards: true });
    assert.deepEqual(report, before);
    return view.text;
  };
  for (const props of [{}, { judgeProvider: "mock" }]) {
    assert.doesNotMatch(display(props), /评语待核对/);
    assert.match(display(props), /本项演示.*对比可行备选/);
  }
  for (const props of [{ judgeProvider: "openai-compatible" }, { providerProfileId: "other" }, { judgeModelId: "other" }]) {
    assert.match(display(props), /评语待核对/);
  }
  assert.match(display({}, "本项演示如何评价「先给结论」。"), /评语待核对/);
  assert.match(display({}, template + "你说「准时交付」。"), /评语待核对/);
});

test("历史模拟量规名只在已知模板中按指标展示，不改写存档或跳过真实引文核对", () => {
  const finding = "离线演示在第 2 轮匹配到「主动确认关键限制」的文字线索。";
  const display = (judgeProvider, judgeModelId, text = finding) => {
    const report = makeBaseReport({ generatedBy: { judgeProvider, judgeModelId } });
    Object.assign(report.criteria[1], { status: "observed", finding: text, action: "请说明时间。",
      evidence: [{ quote: "周四可以吗？", utteranceId: "a1", segmentId: "s1" }] });
    const before = structuredClone(report);
    const view = setupReportPage({ report, progressResource: { data: null }, renderCards: true });
    assert.deepEqual(report, before);
    return view.text;
  };
  for (const version of [2, 3, 4, 5]) {
    const text = display("mock", "mock-judge-demo-v" + version);
    assert.match(text, /第 2 轮.*主动确认关键限制/s);
    assert.doesNotMatch(text, /评语待核对/);
  }
  for (const provider of ["openai-compatible", "chatgpt-plan"]) {
    assert.match(display(provider, "mock-judge-demo-v5"), /评语待核对/);
  }
  assert.match(display("mock", "mock-judge-demo-v6"), /评语待核对/);
  assert.match(display("mock", "mock-judge-demo-v5", finding + "你说「一定完成」。"), /评语待核对/);
});

test("旧报告评语中的引号与本项不符时标明待核对，处理成对加粗符号但不改动引文、分数和原文", () => {
  const report = makeBaseReport({ comparisonKey: { providerProfileId: "byok-openai-compatible-ref-v4" },
    generatedBy: { judgeProvider: "openai-compatible", providerProfileId: "byok-openai-compatible-ref-v4" } });
  const raw = "我还没有核实影响范围，应该问题不大，先按原计划走吧。";
  Object.assign(report.criteria[1], { finding: "承诺‘全部交付’与题设冲突。", action: "先**核对**再答复。",
    example: "目前**已确认**是**待核实**事项。", evidence: [{ quote: raw, utteranceId: "a1", segmentId: "s1" }],
    stability: { samples: 2, primaryLevel: 3, resampleLevel: 3, agreement: "exact", delta: 0 } });
  const before = structuredClone(report);
  const view = setupReportPage({ report, progressResource: { data: null }, renderCards: true });
  const section = label => textContent(findNodes(view.tree, n => n.props["aria-labelledby"] === label));
  assert.match(section("report-conclusion"), /评语待核对.*未在.*引文.*先核对再答复.*目前已确认是待核实事项/s);
  assert.equal(section("report-evidence").split("评语待核对").length - 1, 2);
  assert.match(section("report-evidence"), /记录的两次评分.*相同/);
  assert.match(view.text, /68\.0/);
  assert.ok(view.text.includes(raw));
  assert.doesNotMatch(view.text, /\*\*|采纳的两次评分一致/);
  assert.deepEqual(report, before);
});

test("引号核查不合并分散引文、不把小数换成整数、不信任未确认作答，不把模型内容当作 HTML", () => {
  const driver = createPageDriver();
  const { ReportFinding } = createSourceLoader()("components/domain/ReportFinding.tsx");
  const evidence = [{ quote: "费用为10.5元。" }, { quote: "周五全部" }, { quote: "交付。" }];
  const show = finding => driver.render(() => React.createElement(ReportFinding, { finding, evidence, label: "AI 评语",
    turns: [{ state: "COMPLETE", ordinal: 7, studentAnswer: { text: "全部交付" } }] }));
  for (const finding of ["你承诺「全部交付」。", "他说“105元”。", "你说'全部交付'。", '你说"全部交付"。']) {
    assert.match(textContent(show(finding)), /评语待核对/);
    assert.doesNotMatch(textContent(show(finding)), /第 7 轮/);
  }
  const tree = show("**“10.5元”** 是单价。<em>需核实</em>");
  assert.equal(textContent(tree), "AI 评语“10.5元” 是单价。<em>需核实</em>");
  assert.equal(findNodes(tree, node => node.type === "em").length, 0);
});

test("没有具体建议的旧模拟报告保留原话并提示可补充什么，不虚构评价", () => {
  const report = makeBaseReport();
  Object.assign(report.criteria[1], { finding: "先评估成本。", action: "", evidence: [{ quote: "先评估成本。" }] });
  const { text } = setupReportPage({ report, progressResource: { data: null }, renderCards: true });
  assert.match(text, /本地提示.*(?:具体做法|理由)/);
  assert.doesNotMatch(text, /观察结果先评估成本|AI 评语/);
});

test("旧评语可识别第二处引文中的长摘录，保留短词、数字差异和真正的分析", () => {
  const driver = createPageDriver();
  const { ReportFinding } = createSourceLoader()("components/domain/ReportFinding.tsx");
  const evidence = [{ quote: "费用为10.5元。" }, { quote: "我还没有核实影响范围，应该问题不大，先按原计划走吧。" }];
  const render = finding => textContent(driver.render(() => React.createElement(ReportFinding, {
    finding, evidence, label: "AI 评语", action: "先核实延期影响的流程。",
  })));
  assert.match(render("还没有核实影响范围, 应该问题不大"), /本地提示/);
  for (const finding of ["问题不大", "费用为105元。", "原话中的“应该问题不大”缺少核实依据。"]) {
    assert.equal(render(finding), "AI 评语" + finding);
  }
});

test("浏览器固定等级样例不能将示例人物的优点归给当前作答者", () => {
  const fixture = name => JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/" + name, import.meta.url), "utf8"));
  const pack = fixture("c01-release-pack.json");
  const sample = fixture("report-receipt-sample.json");
  for (const c of sample.criteria) if (c.status === "observed") c.level = 4;
  const { buildReport } = createSourceLoader({ mocks: {
    "../../../../../contracts/fixtures/c01-release-pack.json": pack,
    "../../../../../contracts/fixtures/report-receipt-sample.json": sample,
  } })("lib/mock/db.ts");
  const report = buildReport({ sessionId: "simulated", modality: "text", turns: [{
    state: "COMPLETE", phaseCode: pack.content.scenario.endRules.terminalPhase, question: {},
    utterances: [{ role: "student", utteranceId: "student", segments: [{ segmentId: "s", text: "收到。" }] }],
  }] });
  assert.equal(report.quality, "complete");
  assert.ok(report.dimensions.every(d => d.score === 75));
  assert.match(report.summary, /固定样例/);
  assert.doesNotMatch(report.summary, /表现最好|先说明延期影响/);
  for (const c of report.criteria.filter(c => c.status === "observed")) {
    assert.equal(c.evidence[0].quote, "收到。");
    assert.notEqual(c.finding, sample.criteria.find(row => row.code === c.code).finding);
  }
});

test("report 页：只有外部评审回执才显示 AI 评估，引用、建议和评分来自同一指标", () => {
  const report = makeBaseReport({
    comparisonKey: { providerProfileId: "byok-openai-compatible", scorerPolicyVersion: "1.0.0" },
    generatedBy: {
      actorProvider: "mock", actorModelId: "role-local", judgeProvider: "openai-compatible",
      judgeModelId: "judge-example", providerProfileId: "byok-openai-compatible",
    },
  });
  report.criteria[0].evidence = [{ quote: "我们今天开会。" }];
  report.criteria[1].evidence = [{ quote: "我建议优先交付核心流程。" }];
  report.criteria[1].example = "如果优先交付，验证时间会缩短。";
  const render = () => setupReportPage({
    report, progressResource: { data: { recommendations: [] }, loading: false, error: null },
  });
  const view = render();
  assert.match(view.text, /AI 评估/);
  assert.match(view.text, /兼容接口评审/);
  assert.match(view.text, /judge-example/);
  assert.match(view.text, /我建议优先交付核心流程。/);
  assert.match(view.text, /方案比较不足/);
  assert.match(view.text, /补齐对比维度/);
  assert.match(view.text, /如果优先交付，验证时间会缩短。/);
  assert.doesNotMatch(view.text, /模拟评分，仅供演示/);
  report.generatedBy.judgeProvider = "chatgpt-plan";
  assert.match(render().text, /ChatGPT 订阅评审/);
  assert.match(render().text, /AI 评语/);
  report.generatedBy.judgeProvider = "mock";
  report.generatedBy.actorProvider = "openai-compatible";
  assert.match(render().text, /本次未使用外部 AI 评估/);
  delete report.generatedBy.judgeProvider;
  assert.match(render().text, /未记录评审来源/);
  assert.doesNotMatch(render().text, /外部评审模型/);
});

test("报告只按本次本机评审配置说明候选引文筛选，保留旧版来源和型号脱敏", () => {
  const profile = "http-openai-compatible-ref-v4";
  const show = (providerProfileId, judgeProvider = "openai-compatible") => setupReportPage({
    report: makeBaseReport({
      comparisonKey: { providerProfileId: profile, scorerPolicyVersion: "1.0.0" },
      generatedBy: { judgeProvider, judgeModelId: "org/sk-test-invalid", providerProfileId },
    }),
    progressResource: { data: null },
  }).text;
  const current = show(profile);
  assert.match(current, /本机 AI 评审.*型号未记录/);
  assert.match(current, /本地文字规则.*按指标.*候选短引.*模型判断/);
  assert.match(current, /漏掉同义表达.*误解.*核对原话.*不能用于正式评定/);
  assert.match(current, /任务综合分68\.0/);
  assert.doesNotMatch(current, /外部评审模型|sk-test-invalid|http-openai-compatible/);
  assert.match(show("byok-openai-compatible-ref-v7"), /本机 AI 评审.*候选短引.*优点和不足都能作为评分依据/);
  for (const old of ["http-openai-compatible-ref-v3", "byok-openai-compatible-ref-v8", profile + "-other", undefined]) {
    const previous = show(old);
    assert.match(previous, /兼容接口评审.*AI 根据已确认的作答/);
    assert.doesNotMatch(previous, /本机 AI 评审|候选短引/);
  }
  assert.doesNotMatch(show(profile, "chatgpt-plan"), /本机 AI 评审|候选短引/);
  assert.doesNotMatch(show(profile, "mock"), /本机 AI 评审|候选短引/);
});

test("逐轮复盘只在新版本机评审中标明本机模型，角色来源仍按回合核对", async () => {
  const view = await roundReviewFixture(({ report }) => {
    report.generatedBy = { judgeProvider: "openai-compatible", providerProfileId: "byok-openai-compatible-ref-v4" };
  });
  assert.match(view.text(), /角色回应 · 本地模拟.*关联点评.*本机 AI 评审/);
  view.button(2).props.onClick();
  assert.match(view.text(), /角色回应 · 预设话术.*关联点评.*本机 AI 评审/);
  assert.doesNotMatch(view.text(), /外部 AI 评审|候选短引/);
});

const localJudge = { judgeProvider: "openai-compatible", judgeModelId: "qwen3.5:4b", providerProfileId: "byok-openai-compatible-ref-v5" };
const disagreement = { code: "D3.1", status: "not_observed", notObservedReason: "rater_disagreement",
  note: "对同一指标的判断出现了 1 级和 5 级。", evidence: [] };
const disputedDimension = { code: "D3", name: "专业准确性", status: "not_observed", score: null,
  criteria: ["D3.1"], observedCriteria: 0, weight: 1, notObservedReason: "rater_disagreement" };

test("本机评审有分歧时只引导回看，不把分歧归咎于没作答、选为短板或要求重做", () => {
  for (const note of [disagreement.note, undefined]) {
    const report = makeBaseReport({
      generatedBy: localJudge, comparisonKey: { providerProfileId: localJudge.providerProfileId },
      quality: "insufficient", overallScore: null, overallScoreDisplay: null,
      summary: "本次「旧报告」练习中，暂未找到足以评分的作答依据。下次可以结合具体例子回答追问。",
      dimensions: [disputedDimension], criteria: [{ ...disagreement, note }],
      coverage: { observedCriteria: 0, boundCriteria: 1 },
    });
    const before = structuredClone(report);
    const view = setupReportPage({ report, progressResource: { data: null }, renderCards: true });
    const section = label => textContent(findNodes(view.tree, n => n.props["aria-labelledby"] === label));
    assert.match(section("report-conclusion"), /本机 AI 评审.*候选短引.*暂不评分.*评分分歧/s);
    assert.match(textContent(findNodes(view.tree, n => n.type === "figcaption")), /专业准确性.*评分分歧/);
    assert.match(textContent(findNodes(view.tree, n => n.type === "figure")), /专业准确性评分分歧/);
    assert.match(section("report-evidence"), /D3\.1.*评分分歧.*不.*零分/s);
    assert.equal(section("report-evidence").includes("1 级和 5 级"), Boolean(note));
    assert.match(section("report-action"), /D3\.1.*核对/s);
    assert.doesNotMatch(view.text, /先补充作答|缺少评分依据|没有足够的作答依据|暂未找到足以评分|不够清楚|两次评审|补做本任务|先练「|专项复练|rater_disagreement|ref-v5/);
    assert.ok(view.links.some(n => n.props.href === "#report-rounds"));
    assert.deepEqual(report, before);
  }
});

test("报告中低分、缺少可核验依据、评审有分歧同时出现时各给对应的行动", () => {
  const report = makeBaseReport({
    generatedBy: localJudge, comparisonKey: { providerProfileId: localJudge.providerProfileId },
    quality: "partial", overallScore: null, overallScoreDisplay: null,
    dimensions: [
      { code: "D1", name: "表达结构", status: "observed", score: 0, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
      disputedDimension,
      { code: "D4", name: "方案对比", status: "not_observed", score: null, weight: 1, criteria: ["D4.2"], observedCriteria: 0, notObservedReason: "no_valid_evidence" },
    ],
    criteria: [
      { code: "D4.2", status: "not_observed", notObservedReason: "no_valid_evidence", note: "probe.options.evidence 未命中。" },
      disagreement,
      { code: "D1.1", status: "observed", level: 1, action: "先报交期，再解释原因。" },
    ],
    coverage: { observedCriteria: 1, boundCriteria: 3 },
  });
  const view = setupReportPage({ report, progressResource: { data: null } });
  const section = label => textContent(findNodes(view.tree, n => n.props["aria-labelledby"] === label));
  assert.match(section("report-conclusion"), /评分分歧/);
  assert.match(section("report-conclusion"), /先练「表达结构」.*D1\.1 · 1 级.*先报交期/s);
  const actions = findNodes(view.tree, n => n.type === "li").map(textContent);
  assert.ok(actions.some(text => /D3\.1.*核对/s.test(text) && !text.includes("D4.2")));
  assert.ok(actions.some(text => /D4\.2.*可核对的事实/s.test(text) && !text.includes("D3.1")));
  assert.doesNotMatch(section("report-action"), /专业准确性、方案对比|专业准确性」缺少/);
  assert.doesNotMatch(view.text, /probe\.options/);
  assert.ok(view.links.some(node => node.props.href === "/catalog?dimension=D1"));
});

test("逐轮复盘保留已核实的低级别，整场分歧说明不充当任一回合的点评", async () => {
  const view = await roundReviewFixture(({ report }) => {
    report.generatedBy = localJudge;
    report.criteria = [{ ...report.criteria[0], level: 1 }, disagreement];
    report.dimensions[1] = disputedDimension;
  });
  assert.match(view.text(), /本机 AI 评审/);
  assert.match(view.text(), /D1\.1.*1 级.*周四交付/s);
  assert.match(view.text(), /整场.*评分分歧/s);
  assert.doesNotMatch(view.text(), /D3\.1|1 级和 5 级|rater_disagreement|ref-v5/);
  view.button(2).props.onClick();
  assert.match(view.text(), /未被引用不代表答错/);
  assert.doesNotMatch(view.text(), /D1\.1|D3\.1|1 级|5 级/);
  assert.deepEqual(view.requested, ["t0"]);
});

test("历史三次评审只要有 1 级和 5 级，即使采用的一对相同也明确提示并保留原分", () => {
  const report = makeBaseReport();
  const entry = report.criteria[0];
  Object.assign(entry, { level: 5, evidence: [{ quote: "先交付核心功能。", utteranceId: "a1", segmentId: "s1" }],
    stability: { samples: 3, primaryLevel: 5, resampleLevel: 1, adjudicationLevel: 5, agreement: "exact", delta: 0 } });
  const show = () => setupReportPage({ report, progressResource: { data: null }, renderCards: true });
  const before = structuredClone(report);
  const view = show();
  const summary = findNodes(view.tree, n => n.type === "summary").map(textContent).find(s => s.includes("三次评分"));
  assert.match(summary, /1 级.*5 级/);
  assert.match(view.text, /首次 5 级.*第二次 1 级.*追加复评 5 级/s);
  assert.match(view.text, /68\.0/);
  assert.deepEqual(report, before);
  entry.stability.resampleLevel = 5;
  assert.doesNotMatch(show().text, /1 级.*5 级/);
});

test("report 页：仅有未观察到维度时引导补做本任务测量", () => {
  const view = setupReportPage({
    report: makeBaseReport({
      dimensions: [
        { code: "D1", name: "表达结构", status: "observed", score: 85.0, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
        { code: "D3", name: "权衡取舍", status: "not_observed", score: null, weight: 1, criteria: ["D3.2"], observedCriteria: 0, notObservedReason: "no_opportunity" },
      ],
      criteria: [
        { code: "D1.1", status: "observed", level: 4, weight: 1, finding: "清晰", action: "保持", evidence: [] },
        { code: "D3.2", status: "not_observed", notObservedReason: "no_opportunity", evidence: [] },
      ],
    }),
    progressResource: {
      data: { baseline: null, series: [], incomparable: [], recommendations: [], notice: "" },
      loading: false,
      error: null,
      reload: () => {},
    },
  });
  const link = view.links.find((node) => textContent(node) === "补做本任务测量");
  assert.ok(link);
  assert.equal(link.props.href, "/scenario?id=c01");
  assert.match(view.text, /权衡取舍/);
  assert.match(view.text, /等角色提出追问/);
  assert.doesNotMatch(view.text, /先练「权衡取舍」/);
});

test("report 页：未观察到指标时说明如何补充，不把缺少数据误报为零分或强项", () => {
  const view = setupReportPage({
    report: makeBaseReport({
      quality: "insufficient", overallScore: null, overallScoreDisplay: null,
      dimensions: [{ code: "D1", name: "表达结构", status: "not_observed", score: null, criteria: ["D1.1"] }],
      criteria: [{ code: "D1.1", status: "not_observed", notObservedReason: "no_valid_evidence" }],
      coverage: { observedCriteria: 0, boundCriteria: 1 },
    }),
    progressResource: { data: null, loading: false, error: null },
  });
  assert.match(view.text, /暂不评分/);
  assert.match(view.text, /可核对的事实/);
  assert.match(view.text, /未找到足够的作答证据/);
  assert.doesNotMatch(view.text, /有机会但|表现稳健|先练「表达结构」/);
});

test("report 页：单项偏低时显示真实等级，推荐加载失败仍能按本次维度选题", () => {
  const view = setupReportPage({
    report: makeBaseReport({
      criteria: [{ code: "D4.2", status: "observed", level: 1, action: "比较两种方案的代价。" }],
    }),
    progressResource: { data: null, loading: false, error: new Error("offline") },
  });
  assert.match(view.text, /D4\.2 · 1 级/);
  assert.match(view.text, /暂时无法匹配练习题/);
  assert.doesNotMatch(view.text, /为中等表现/);
  assert.ok(view.links.some((node) => node.props.href === "/catalog?dimension=D4"));
});

test("report 页：全强项报告不渲染薄弱专项引导且不出现误导文案", () => {
  const view = setupReportPage({
    report: makeBaseReport({
      dimensions: [
        { code: "D1", name: "表达结构", status: "observed", score: 90.0, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
      ],
      criteria: [
        { code: "D1.1", status: "observed", level: 5, weight: 1, finding: "优秀", action: "保持", evidence: [] },
      ],
    }),
    progressResource: {
      data: {
        baseline: null,
        series: [],
        incomparable: [],
        notice: "",
        recommendations: [{ dimensionCode: "D1", criterionCode: "D1.1", reason: "暂无薄弱", scenarioStableKeys: [], status: "need_measurement" }],
      },
      loading: false,
      error: null,
      reload: () => {},
    },
  });
  assert.equal(view.links.some((node) => /专项|复练|去练习/.test(textContent(node))), false);
  const allLink = view.links.find((node) => textContent(node) === "查看全部任务");
  assert.ok(allLink);
  assert.equal(allLink.props.href, "/catalog");
});

test("progress 页：专项推荐展示维度/指标与可点击任务及维度筛选链接", () => {
  const driver = createPageDriver();
  const progressPayload = {
    baseline: { sessionId: "s-1", reportId: "r-1", measuredAt: "2026-11-30T00:00:00Z", quality: "complete" },
    series: [],
    incomparable: [{ sessionId: "s-2", scenarioStableKey: "c01", reason: "script_fallback_affected" }],
    recommendations: [
      {
        dimensionCode: "D4",
        criterionCode: "D4.2",
        reason: "该维度平均得分 50.0/100，可针对练习提升。",
        scenarioStableKeys: ["c01", "i01"],
        status: "available",
      },
    ],
    notice: "口径说明",
  };
  let idCounter = 0;
  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks, useMemo: (fn) => fn(), useId: () => `select-id-${++idCounter}` },
      "@/components/shell/AppShell": { AppShell: ({ header, children }) => React.createElement("div", null, header, children) },
      "@/components/shell/PageHeader": { PageHeader: () => null },
      "@/components/domain/ChartContainer": { ChartContainer: () => null },
      "@/components/domain/charts/TrendChart": { TrendChart: () => null },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: () => ({ data: progressPayload, loading: false, error: null, reload: () => {} }),
      },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => ({ status: 200, ok: true, json: async () => ({}), header: () => null }) },
    },
  });
  const ProgressPage = loadSource("app/progress/page.tsx").default;
  const tree = driver.render(ProgressPage);
  const links = findNodes(tree, (n) => n.type === "a");
  assert.ok(textContent(tree).includes("D4 · D4.2"));
  assert.match(textContent(tree), /ChatGPT 套餐和 API 评审都可用于个人成长对比/);
  assert.match(textContent(tree), /个人成长基线.*预设话术.*回看作答和评语/);
  assert.match(textContent(tree), /两种方案/);
  assert.doesNotMatch(textContent(tree), /质量 complete|不是 complete/);
  assert.ok(links.some((n) => n.props.href === "/scenario?id=c01"));
  assert.ok(links.some((n) => n.props.href === "/scenario?id=i01"));
  assert.ok(links.some((n) => n.props.href === "/catalog?dimension=D4"));
});

test("catalog 页：支持 ?dimension= 过滤且「按角色筛选」保持在 DOM 第一个 select", () => {
  const driver = createPageDriver();
  const announcements = [];
  const scenariosPayload = {
    items: [
      {
        scenarioStableKey: "c01",
        scenarioTitle: "向客户解释项目延期",
        releaseId: "rel-c01",
        roleName: "客户方对接人",
        summary: "s1",
        goal: "g1",
        estimatedMinutes: 8,
        modalitySupport: { text: true, voice: true },
        dimensionCodes: ["D1", "D4"],
        publishedAt: "2026-11-30T00:00:00Z",
      },
      {
        scenarioStableKey: "i01",
        scenarioTitle: "介绍实习经历",
        releaseId: "rel-i01",
        roleName: "面试官",
        summary: "s2",
        goal: "g2",
        estimatedMinutes: 8,
        modalitySupport: { text: true, voice: false },
        dimensionCodes: ["D1", "D2"],
        publishedAt: "2026-11-30T00:00:00Z",
      },
    ],
    nextCursor: null,
  };
  let idCounter = 0;
  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks, useMemo: (fn) => fn(), useId: () => `select-id-${++idCounter}` },
      "next/navigation": { useSearchParams: () => new URLSearchParams({ dimension: "D4" }) },
      "@/components/shell/AppShell": {
        AppShell: ({ header, children }) => React.createElement("div", null, header, React.createElement("main", null, children)),
      },
      "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: () => ({ data: scenariosPayload, loading: false, error: null, reload: () => {} }),
      },
      "@/lib/announcer": { announce: (msg) => announcements.push(msg) },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => ({ status: 200, ok: true, json: async () => ({}), header: () => null }) },
    },
  });
  const CatalogPage = loadSource("app/catalog/page.tsx").default;
  const tree = driver.render(CatalogPage);
  const text = textContent(tree);
  assert.ok(text.includes("共 1 个已发布任务"));
  assert.ok(text.includes("c01"));
  assert.equal(text.includes("i01"), false);
  const selects = findNodes(tree, (n) => n.type === "select");
  assert.equal(selects.length, 2);
  const firstLabels = findNodes(tree, (n) => n.type === "label").map(textContent);
  assert.equal(firstLabels[0], "按角色筛选");
  assert.equal(firstLabels[1], "按维度筛选");
  assert.doesNotMatch(text, /全部任务都覆盖/);
  selects[1].props.onChange({ target: { value: "D1" } });
  const all = textContent(driver.render(CatalogPage));
  assert.match(all, /全部任务都覆盖 D1/);
  assert.ok(all.includes("共 2 个已发布任务"));
});

function radarFor(scores) {
  const driver = createPageDriver();
  const { DimensionRadar } = createSourceLoader({ mocks: { react: { ...React, ...driver.hooks } } })("components/domain/charts/DimensionRadar.tsx");
  const dimensions = scores.map((score, i) => ({
    code: "D" + (i + 1), name: "能力" + (i + 1), score,
    status: score === null ? "not_observed" : "observed",
  }));
  const tree = driver.render(() => React.createElement(DimensionRadar, { dimensions }));
  return {
    dots: findNodes(tree, (n) => n.type === "circle"),
    edges: findNodes(tree, (n) => n.type === "line" && n.props["data-from"]),
    fill: findNodes(tree, (n) => n.type === "polygon" && n.props.fill && n.props.fill !== "none"),
    text: textContent(tree),
  };
}

test("六维雷达不把全缺测画成中心零分", () => {
  const radar = radarFor(Array(6).fill(null));
  assert.deepEqual([radar.dots.length, radar.edges.length, radar.fill.length], [0, 0, 0]);
  assert.match(radar.text, /暂无可计分的维度/);
});

test("雷达保留真实零分，缺测轴两侧均断开，首尾相邻时可连线", () => {
  const radar = radarFor([0, null, 60, 70, null, 50]);
  assert.deepEqual(radar.dots.map((n) => n.props["data-code"]), ["D1", "D3", "D4", "D6"]);
  assert.equal(radar.dots[0].props.cx, radar.dots[0].props.cy);
  assert.deepEqual(radar.edges.map((n) => [n.props["data-from"], n.props["data-to"]]), [["D3", "D4"], ["D6", "D1"]]);
  assert.equal(radar.fill.length, 0);
  assert.match(radar.text, /未观察到/);
});

test("雷达只在六维完整时填充，100 分标在最外圈", () => {
  const radar = radarFor([100, 70, 40, 50, 20, 75]);
  assert.equal(radar.dots.length, 6);
  assert.equal(radar.fill.length, 1);
  assert.equal(radar.dots[0].props.cy, 64);
  assert.match(radar.text, /100\.0/);
});

test("复盘保留该轮预设话术原因，不影响其他轮次", async () => {
  const view = await roundReviewFixture(({ turns }) => {
    Object.assign(turns[0], { roleMode: "script_fallback", actorSource: "script_fallback", actorIssue: "deepseek_balance" });
  });
  assert.match(view.text(), /DeepSeek API 余额不足/);
  view.button(2).props.onClick();
  assert.doesNotMatch(view.text(), /余额不足/);
});
