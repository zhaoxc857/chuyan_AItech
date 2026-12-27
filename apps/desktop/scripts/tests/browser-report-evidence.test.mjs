import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";
import { behaviorFixture } from "./behavior-fixture.mjs";

const fixture = (name) => JSON.parse(readFileSync(new URL(`../../../../contracts/fixtures/${name}.json`, import.meta.url), "utf8"));
const baseSession = fixture("session-detail-sample");
const baseReport = fixture("report-receipt-sample");
const sessionPath = `/api/v1/sessions/${baseSession.sessionId}`;
const reportPath = `${sessionPath}/report`;
const progressPath = "/api/v1/me/progress";
const criterionCode = "D1.1";
const quote = "我会在周四📅16点同步风险。";
const repeatedSegment = `先核对🧪：${quote}然后确认依赖。\n`;
const segmentTexts = [
  "🧭合成开场：先确认影响。\n", repeatedSegment, "中间说明🧩：这是另一处作答。\n", repeatedSegment,
  "📝合成补充：核对依赖后同步。\n".repeat(40), // 点击下方按钮时，两个目标均在视口外，确实需要滚动。
];
const primaryCard = `([...document.querySelectorAll('main h3')].find(node => node.textContent.trim() === ${JSON.stringify(criterionCode)}))?.parentElement.parentElement.parentElement`;
const entryExpression = (index) => `[...(${primaryCard}).querySelectorAll('p')].find(node => node.textContent.trim() === '证据 ${index + 1} · 已确认作答')?.parentElement`;
const locateExpression = (index) => `(${entryExpression(index)})?.querySelector('button[aria-controls]')`;

function makeData(texts = segmentTexts) {
  const session = structuredClone(baseSession);
  const report = structuredClone(baseReport);
  const criterion = report.criteria.find((item) => item.code === criterionCode);
  const answer = session.recentTurns.find((turn) => turn.studentAnswer?.utteranceId === criterion.evidence[0].utteranceId).studentAnswer;
  answer.text = texts.join("");
  answer.segments = texts.map((text, index) => ({ segmentId: `s${index + 1}`, text }));
  criterion.evidence = [1, 3].map((index) => ({
    utteranceId: answer.utteranceId, segmentId: answer.segments[index].segmentId, quote,
    startCp: [..."先核对🧪："].length, endCp: [...`先核对🧪：${quote}`].length,
  }));
  const referenced = new Set(report.criteria.flatMap((item) => (item.evidence ?? []).map((evidence) => evidence.utteranceId)));
  const turns = session.recentTurns.filter((turn) => referenced.has(turn.studentAnswer?.utteranceId)).map((turn) => {
    let offset = 0;
    const source = turn.studentAnswer;
    const segments = source.segments.map((segment) => {
      const startCp = offset;
      offset += [...segment.text].length;
      return { ...segment, startCp, endCp: offset };
    });
    return {
      turnId: turn.turnId, sessionId: session.sessionId, ordinal: turn.ordinal, state: turn.state,
      modality: turn.modality, roleMode: turn.roleMode, phaseCode: turn.phaseCode,
      question: { ...turn.question, source: "model" },
      utterances: [{ ...source, segments, role: "student", confirmed: true, createdAt: source.confirmedAt }],
      asrDraft: null, failure: null, allowedActions: [], revision: session.revision,
      statusUrl: `${sessionPath}/turns/${turn.turnId}`, createdAt: turn.createdAt, updatedAt: source.confirmedAt,
    };
  });
  const primaryTurn = turns.find((turn) => turn.utterances[0].utteranceId === answer.utteranceId);
  return { session, report, criterion, turns, source: primaryTurn.utterances[0], primaryTurn };
}

// 使用合成原文与生产组件；不替换 React、DOM、定位回调、焦点或滚动 API。
test("真实 Chrome / React：报告证据码点定位、失配护栏与原文恢复", { timeout: 90000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "report");
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));
  // 使用浏览器真实的减少动态效果偏好，避免把平滑滚动中间帧当成最终位置。
  await cdp.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });
  let state;
  const fulfill = (requestId, body) => cdp.send("Fetch.fulfillRequest", {
    requestId, responseCode: 200,
    responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
    body: Buffer.from(JSON.stringify(body)).toString("base64"),
  });
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin) {
      errors.push(`拒绝外部请求：${url.origin}`);
      await cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
      return;
    }
    if (!url.pathname.startsWith("/api/")) {
      assert.ok(["GET", "HEAD"].includes(request.method), "静态页面只允许只读请求");
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    assert.equal(request.method, "GET", "定位或原文恢复不能创建、作答、评分或删除");
    assert.equal(request.postData, undefined, "只读请求不能发送作答正文");
    assert.equal(url.search, url.pathname === progressPath
      ? `?sessionId=${encodeURIComponent(state.data.session.sessionId)}&reportOnly=true` : "",
    "仅当次推荐可携带查询参数，且只能指定当前报告会话");
    state.requests.push(url.pathname);
    if (url.pathname === "/api/v1/me") return fulfill(requestId, {
      id: "11111111-1111-4111-8111-111111111111", kind: "account", handle: "synthetic-browser-evidence",
      state: "active", statusUrl: "/api/v1/me", consents: [],
      retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
      deletion: { requested: false, state: null, requestedAt: null },
    });
    if (url.pathname === progressPath) return fulfill(requestId, {
      baseline: null, series: [], incomparable: [], recommendations: [], notice: "",
    });
    if (url.pathname === reportPath) return fulfill(requestId, state.data.report);
    if (url.pathname === sessionPath) {
      assert.equal(state.pending, null, "原文恢复不能并行查询会话");
      state.pending = requestId; // 只延迟 API 响应，不替换资源 hook 或计时器。
      return;
    }
    const turn = state.data.turns.find((item) => item.statusUrl === url.pathname);
    assert.ok(turn, "不能导出报告、调用 CSRF/BYOK、读取其他会话或非预期 API");
    if (state.failTurnOnce && turn.turnId === state.data.primaryTurn.turnId) {
      state.failTurnOnce = false;
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "ConnectionFailed" });
    }
    return fulfill(requestId, turn);
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  const count = (path) => state.requests.filter((item) => item === path).length;
  const controlsCount = () => evaluate(cdp, "document.querySelectorAll('section[aria-labelledby=report-evidence] button[aria-controls]').length");
  const evidenceCount = () => state.data.report.criteria.reduce((sum, item) => sum + (item.evidence?.length ?? 0), 0);
  async function quiet() {
    const requests = [...state.requests];
    await sleep(650); // 有界观察，不声称任意未来时刻都不会有请求。
    assert.deepEqual(errors.map(String), []);
    assert.deepEqual(state.requests, requests, "等待、定位或失败后不能自动重取原文或触发业务请求");
  }
  async function primaryEntries() {
    return evaluate(cdp, `([0, 1].map(index => {
      const card = ${primaryCard};
      const node = [...card.querySelectorAll('p')].find(item => item.textContent.trim().startsWith('证据 ' + (index + 1) + ' · ')).parentElement;
      return {
        quote: node.querySelector('blockquote p')?.textContent,
        status: node.querySelector('[role=status]')?.textContent ?? null,
        controls: node.querySelectorAll('button[aria-controls]').length,
        marks: node.querySelectorAll('mark.evidence-mark').length,
      };
    }))`);
  }
  async function click(expression, label) {
    const point = await evaluate(cdp, `(() => {
      const node = ${expression};
      if (!node || node.disabled || node.getAttribute('aria-disabled') === 'true') return null;
      node.scrollIntoView({ block: 'center' });
      const box = node.getBoundingClientRect();
      const target = document.getElementById(node.getAttribute('aria-controls'));
      const targetBox = target?.getBoundingClientRect();
      return {
        x: box.x + box.width / 2, y: box.y + box.height / 2,
        targetOutside: !target || (document.activeElement !== target && (targetBox.bottom <= 0 || targetBox.top >= window.innerHeight)),
      };
    })()`);
    assert.ok(point, `必须能点击「${label}」`);
    assert.equal(point.targetOutside, true, "定位前目标必须在视口外且未获焦，不把测试准备滚动当作产品定位");
    const { x, y } = point;
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", clickCount: 1, x, y });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", clickCount: 1, x, y });
  }
  async function key(key, code, virtualKeyCode) {
    const text = code === "Enter" ? "\r" : code === "Space" ? " " : "";
    await cdp.send("Input.dispatchKeyEvent", {
      type: text ? "keyDown" : "rawKeyDown", key, code, windowsVirtualKeyCode: virtualKeyCode,
      ...(text ? { text, unmodifiedText: text } : {}),
    });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key, code, windowsVirtualKeyCode: virtualKeyCode });
  }
  async function begin(data = makeData(), failTurnOnce = false, judgeLabel = "模拟评分，仅供演示") {
    state = { data, requests: [], pending: null, failTurnOnce };
    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(data.session.sessionId)}` });
    await wait(() => state.pending !== null && visible(data.report.summary), "生产报告正文先就绪，原文仍在请求中");
    await wait(() => count(progressPath) === 1, "加载当前会话的专项推荐");
    await wait(async () => (await primaryEntries()).every((item) => item.status === "正在加载作答原文…"), "所有合成证据展示原文加载态");
    assert.equal(await visible(judgeLabel), true);
    assert.equal(await controlsCount(), 0, "原文尚未校验时不能提供定位");
    assert.equal(await evaluate(cdp, "document.querySelectorAll('main mark.evidence-mark').length"), 0);
    assert.deepEqual((await primaryEntries()).map((item) => item.quote), [quote, quote], "等待时仍可查看短引");
    await quiet();
  }
  async function releaseSources() {
    const requestId = state.pending;
    assert.ok(requestId, "必须存在本次原文请求");
    state.pending = null;
    await fulfill(requestId, state.data.session);
    await wait(() => state.data.turns.every((turn) => count(turn.statusUrl) === count(sessionPath)), "所有引用轮次均通过生产 API 客户端读取");
  }
  async function ready() {
    await wait(async () => (await controlsCount()) === evidenceCount(), "所有有效证据均完成校验并提供独立定位按钮");
    assert.deepEqual(await primaryEntries(), [0, 1].map(() => ({ quote, status: null, controls: 1, marks: 1 })));
    const targets = await evaluate(cdp, `[...document.querySelectorAll('section[aria-labelledby=report-evidence] button[aria-controls]')].map(button => {
      const id = button.getAttribute('aria-controls');
      const mark = document.getElementById(id);
      return { id, valid: mark?.matches('mark.evidence-mark') && mark.tabIndex === -1 };
    })`);
    assert.equal(new Set(targets.map((item) => item.id)).size, evidenceCount(), "重复短引也必须具有唯一锚点");
    assert.ok(targets.every((item) => item.valid));
    assert.equal(count(reportPath), 1, "加载原文不应重新读取报告");
    assert.equal(await visible("作答原文加载失败"), false);
  }
  async function assertLocated(index) {
    await wait(() => evaluate(cdp, `(() => {
      const button = ${locateExpression(index)};
      const mark = document.getElementById(button.getAttribute('aria-controls'));
      const box = mark.getBoundingClientRect();
      return document.activeElement === mark && box.top >= 0 && box.bottom <= window.innerHeight && box.left >= 0 && box.right <= window.innerWidth;
    })()`), "实际定位锚点获得焦点且完整进入视口");
  }
  async function locateBoth(expectedSegmentStarts) {
    const { source, criterion } = state.data;
    for (const [index, evidence] of criterion.evidence.entries()) {
      const segment = source.segments.find((item) => item.segmentId === evidence.segmentId);
      const segmentStart = expectedSegmentStarts?.[index] ?? segment.startCp;
      const start = segmentStart + evidence.startCp;
      const end = segmentStart + evidence.endCp;
      assert.ok(segmentStart > 0 && evidence.startCp > 0, "覆盖句段与短引两级非零偏移");
      assert.notEqual(source.text.slice(start, end), quote, "合成数据必须能检测错误的 UTF-16 寻址");
      const actual = await evaluate(cdp, `(() => {
        const button = ${locateExpression(index)};
        const mark = document.getElementById(button.getAttribute('aria-controls'));
        return { text: mark.textContent, before: mark.previousSibling?.textContent ?? '', after: mark.nextSibling?.textContent ?? '', full: mark.parentElement.textContent };
      })()`);
      assert.deepEqual(actual, {
        text: quote, before: [...source.text].slice(0, start).join(""),
        after: [...source.text].slice(end).join(""), full: source.text,
      }, "高亮前后文本必须指向对应句段的那一次引用，而非同文短引的首次出现");
      await click(locateExpression(index), `证据 ${index + 1} 定位`);
      await assertLocated(index);
      await key("Tab", "Tab", 9);
      assert.equal(await evaluate(cdp, `document.activeElement === (${locateExpression(index)})`), true, "从证据锚点按 Tab 返回其定位按钮");
      assert.equal(await evaluate(cdp, `(() => {
        const button = ${locateExpression(index)};
        const box = document.getElementById(button.getAttribute('aria-controls')).getBoundingClientRect();
        return box.bottom <= 0 || box.top >= window.innerHeight;
      })()`), true, "键盘激活前目标也在视口外，需要生产定位回调实际滚动");
      await key(index === 0 ? "Enter" : " ", index === 0 ? "Enter" : "Space", index === 0 ? 13 : 32);
      await assertLocated(index);
    }
    await quiet();
  }

  await t.test("延迟原文后校验多条重复短引，Unicode 双层偏移、鼠标与键盘均定位到正确锚点", async () => {
    await begin();
    await releaseSources();
    await ready();
    await locateBoth();
  });
  await t.test("本机评审的评分分歧只在整场说明原因，逐轮仍保留已核验的其他点评", async () => {
    const data = makeData();
    const profile = "http-openai-compatible-ref-v5";
    const note = "同一指标的评审结果同时出现 1 级和 5 级。";
    const reason = "rater_disagreement";
    Object.assign(data.report.generatedBy, {
      providerProfileId: profile, judgeProvider: "openai-compatible", judgeModelId: "qwen3.5:4b",
    });
    data.report.comparisonKey.providerProfileId = profile;
    Object.assign(data.report, { quality: "partial", overallScore: null, overallScoreDisplay: null, summary: "本次有部分维度未计分。" });
    data.report.criteria = data.report.criteria.map(item => item.code === "D3.1"
      ? { code: item.code, status: "not_observed", notObservedReason: reason, note } : item);
    Object.assign(data.report.dimensions.find(d => d.code === "D3"), {
      status: "not_observed", score: null, observedCriteria: 0, notObservedReason: reason,
    });
    Object.assign(data.report.coverage, {
      observedCriteria: 9, notObservedCriteria: 2, requiredObservedCriteria: 5, coverageRatio: 0.82, requiredCoverageRatio: 0.83,
    });
    await begin(data, false, "本机 AI 评审");
    await releaseSources();
    await ready();
    const text = selector => evaluate(cdp, `document.querySelector(${JSON.stringify(selector)}).innerText`);
    assert.match(await text("section[aria-labelledby=report-conclusion]"), /仅显示部分维度分.*评分分歧/s);
    assert.ok((await text("section[aria-labelledby=report-evidence]")).includes(note));
    const rounds = await text("#report-rounds");
    assert.match(rounds, /整场.*评分分歧/s);
    assert.ok(rounds.includes(quote));
    assert.doesNotMatch(rounds, /D3\.1|1 级和 5 级/);
    assert.doesNotMatch(await text("main"), /ref-v5|rater_disagreement|专业准确」缺少评分依据|probe\.options/);
    await quiet();
  });
  await t.test("同型号不同接口分开显示，评语跨轮错引时给出原话轮次并保留短引定位", async () => {
    const data = makeData();
    const profile = "byok-openai-compatible-ref-v6";
    Object.assign(data.report.generatedBy, { providerProfileId: profile, judgeProvider: "openai-compatible", judgeModelId: "qwen3.5:4b" });
    data.report.comparisonKey.providerProfileId = profile;
    const [first, second, third] = data.session.recentTurns;
    for (const [index, turn] of [first, second, third].entries()) {
      Object.assign(turn, { actorSource: "openai-compatible", actorModelId: "qwen3.5:4b",
        actorEndpointScope: ["loopback", "remote", undefined][index] });
    }
    const fragment = third.studentAnswer.text.slice(0, 8);
    assert.ok(fragment.length >= 4 && !first.studentAnswer.text.includes(fragment));
    data.criterion.finding = "误将‘" + fragment + "’作为第一轮承诺。";
    data.criterion.action = "请**核实**范围。";
    data.criterion.level = 1;
    await begin(data, false, "本机 AI 评审");
    await releaseSources();
    await ready();
    await evaluate(cdp, "[...document.querySelectorAll('summary')].find(n => n.textContent.trim() === '评分来源与报告编号').click()");
    for (const name of ["本机接口", "远程接口", "兼容接口"]) {
      assert.equal(await visible(name + "（qwen3.5:4b） 1 轮"), true, name);
    }
    const panel = await evaluate(cdp, "document.getElementById('report-rounds').innerText");
    assert.match(panel, /角色回应 · 本机接口.*评语待核对.*第 3 轮/s);
    assert.ok(panel.includes(quote) && !panel.includes(fragment));
    assert.equal(await visible("请核实范围。"), true);
    assert.equal(await visible("**核实**"), false);
    assert.equal(await visible("第一轮承诺"), false);
    await quiet();
  });
  await t.test("DeepSeek 评审认冻结的服务来源，不能仅凭相同型号推断接口", async () => {
    for (const official of [true, false]) {
      const data = makeData();
      const profile = official ? "byok-openai-compatible-deepseek-json-v1" : "byok-openai-compatible";
      Object.assign(data.report.generatedBy, {
        providerProfileId: profile, judgeProvider: "openai-compatible", judgeModelId: "deepseek-v4-pro",
      });
      data.report.comparisonKey.providerProfileId = profile;
      for (const turn of data.session.recentTurns) {
        Object.assign(turn, { actorSource: "openai-compatible", actorEndpointScope: "remote", actorModelId: "deepseek-flash" });
      }
      // 同一报告中，只有首轮有直连记录。评审走另一种服务也不能改变首轮的来源。
      data.session.recentTurns[0].actorService = "deepseek";
      data.session.recentTurns[1].actorService = "other-compatible";
      await begin(data, false, official ? "DeepSeek API 评审" : "兼容接口评审");
      await releaseSources();
      await ready();
      await evaluate(cdp, "[...document.querySelectorAll('summary')].find(n => n.textContent.trim() === '评分来源与报告编号').click()");
      assert.equal(await visible("DeepSeek API 评审"), official);
      assert.equal(await visible("评审模型 deepseek-v4-pro"), true);
      assert.equal(await visible("远程接口（deepseek-flash）"), true);
      assert.equal(await visible("DeepSeek API（deepseek-flash） 1 轮"), true);
      assert.equal(await visible("混合来源"), true);
      assert.match(await evaluate(cdp, "document.getElementById('report-rounds').innerText"),
        /角色回应 · DeepSeek API（deepseek-flash）/);
      assert.equal(await visible("ChatGPT 订阅评审"), false);
      await quiet();
    }
  });
  await t.test("评审误读与一般证据不足分开说明，不把误读归咎于学生", async () => {
    const data = makeData();
    const profile = "byok-deepseek-json-v1-claims-v1";
    const note = "评审与原话不符。进度更新被当成交付承诺，本项暂不定级。";
    Object.assign(data.report.generatedBy, {
      providerProfileId: profile, judgeProvider: "openai-compatible", judgeModelId: "deepseek-v4-pro",
    });
    data.report.comparisonKey.providerProfileId = profile;
    Object.assign(data.report, { quality: "partial", overallScore: null, overallScoreDisplay: null });
    data.report.criteria = data.report.criteria.map(item => item.code === "D3.1"
      ? { code: item.code, status: "not_observed", notObservedReason: "no_valid_evidence", note } : item);
    Object.assign(data.report.dimensions.find(d => d.code === "D3"), {
      status: "not_observed", score: null, observedCriteria: 0, notObservedReason: "no_valid_evidence",
    });
    await begin(data, false, "逐轮复盘");
    await releaseSources();
    await ready();
    assert.equal(await visible("DeepSeek API 评审"), true);
    const text = selector => evaluate(cdp, `document.querySelector(${JSON.stringify(selector)}).innerText`);
    assert.match(await text("section[aria-labelledby=report-conclusion]"), /评语待核对.*D3\.1/s);
    assert.ok((await text("section[aria-labelledby=report-evidence]")).includes(note));
    assert.match(await text("section[aria-labelledby=report-action]"), /D3\.1[^\n]*评语待核对/);
    assert.doesNotMatch(await text("#report-rounds"), /进度更新被当成/);
    assert.doesNotMatch(await text("main"), /claims-v1|no_valid_evidence/);
    await quiet();
  });
  await t.test("提交时选择的 ChatGPT 评审不能替代逐轮角色来源，原文加载前也不误标", async () => {
    const data = makeData();
    const profile = "chatgpt-plan";
    Object.assign(data.report.generatedBy, {
      providerProfileId: profile, judgeProvider: profile, judgeModelId: "judge-demo",
      actorProvider: profile, actorModelId: "old-submit-only",
    });
    data.report.comparisonKey.providerProfileId = profile;
    const [first, second, third, fourth] = data.session.recentTurns;
    first.actorSource = "mock";
    second.actorSource = "mock";
    Object.assign(third, { actorSource: profile, actorModelId: "actor-demo" });
    Object.assign(fourth, { actorSource: "script_fallback", roleMode: "script_fallback" });
    await begin(data, false, "ChatGPT 订阅评审");
    await evaluate(cdp, "[...document.querySelectorAll('summary')].find(n => n.textContent.trim() === '评分来源与报告编号').click()");
    assert.equal(await visible("正在核对逐轮来源"), true);
    assert.equal(await visible("old-submit-only"), false);
    await releaseSources();
    await ready();
    for (const label of ["混合来源", "本地模拟 2 轮", "ChatGPT 订阅（actor-demo） 1 轮",
      "预设话术 1 轮", "来源未记录 1 轮", "评审模型 judge-demo"]) {
      assert.equal(await visible(label), true, label);
    }
    assert.equal(await visible("old-submit-only"), false);
    assert.equal(await visible("模拟评分，仅供演示"), false);
    await quiet();
  });

  for (const invalid of [false, true]) {
    await t.test(invalid ? "逐轮复盘隐藏失配的引文和点评，保留另一轮有效点评" : "逐轮复盘按本轮证据切换两套点评、改法、示例和角色来源", async () => {
      const data = makeData();
      data.session.controlledMode = false;
      const profile = "chatgpt-plan";
      Object.assign(data.report.generatedBy, {
        providerProfileId: profile, judgeProvider: profile, judgeModelId: "judge-demo",
        actorProvider: profile, actorModelId: "old-submit-only",
      });
      data.report.comparisonKey.providerProfileId = profile;
      const [first, second] = data.session.recentTurns;
      Object.assign(first, { actorSource: "mock", roleReply: { text: "风险会影响谁？", source: "role_model" } });
      Object.assign(second, { actorSource: "openai-compatible", actorModelId: "role-two",
        roleReply: { text: "如何确认进度？", source: "role_model" } });
      const criteria = [data.criterion, data.report.criteria.find(c => c.code === "D5.1")];
      for (const item of criteria) item.level = 2;
      Object.assign(criteria[0], { finding: "已给出同步时间", action: "补齐通知对象", example: "同步给本周负责人" });
      Object.assign(criteria[1], { finding: "已确认下一步", action: "补齐检查节点", example: "下班前复核清单" });
      if (invalid) {
        criteria[0].evidence[0].startCp++;
        criteria[0].evidence[1].segmentId = "missing-segment";
      }
      await begin(data, false, "ChatGPT 订阅评审");
      await releaseSources();
      if (invalid) await wait(async () => (await controlsCount()) === evidenceCount() - 2, "仅第一轮两处证据失配");
      else await ready();
      const requests = [...state.requests];
      for (const index of [0, 1, 0]) {
        const turn = [first, second][index];
        const button = `[...document.querySelectorAll('#report-rounds button[aria-pressed]')].find(b => b.innerText.trim() === '第 ${turn.ordinal} 轮')`;
        await evaluate(cdp, `(${button}).click()`);
        await wait(() => evaluate(cdp, `(${button}).getAttribute('aria-pressed') === 'true'`), "选中本轮");
        const shown = await evaluate(cdp, `(() => {
          const find = title => [...document.querySelectorAll('#report-rounds h3')].find(n => n.innerText.startsWith(title));
          const judge = find('关联点评'), box = judge.parentElement, role = find('角色回应');
          return { answer: find('你的作答').nextElementSibling.textContent, role: role.innerText.trim(),
            reply: role.nextElementSibling.textContent, judge: judge.querySelector('span').innerText,
            quotes: [...box.querySelectorAll('blockquote')].map(n => n.innerText.trim()),
            codes: [...box.querySelectorAll('h4, summary')].map(n => n.innerText.trim().split(' ')[0]),
            text: box.innerText, raw: box.textContent };
        })()`);
        assert.equal(shown.answer, turn.studentAnswer.text);
        assert.equal(shown.role, index ? "角色回应 · 兼容接口（role-two）" : "角色回应 · 本地模拟");
        assert.equal(shown.reply, turn.roleReply.text);
        assert.equal(shown.judge, "ChatGPT 订阅评审");
        const current = criteria[index], hidden = invalid && index === 0;
        assert.equal(shown.text.includes("部分评分引用未能核验"), hidden);
        assert.deepEqual(shown.codes, hidden ? [] : [current.code]);
        assert.deepEqual(shown.quotes, hidden ? [] : current.evidence.map(ref => `“${ref.quote}”`));
        for (const field of ["finding", "action", "example"]) {
          assert.equal((hidden ? shown.raw : shown.text).includes(current[field]), !hidden, current[field]);
          assert.equal(shown.raw.includes(criteria[1 - index][field]), false, "不能串入其他轮点评");
        }
        const panel = "document.getElementById('report-rounds')";
        await evaluate(cdp, `[...${panel}.querySelectorAll('button')].find(b => b.innerText.trim() === "动手改写").click()`);
        await wait(() => evaluate(cdp, `Boolean(${panel}.querySelector('textarea'))`), "本轮改写区");
        const editor = await evaluate(cdp, `${panel}.querySelector('textarea').closest('[id]:not(textarea)').innerText`);
        assert.equal(editor.includes("本轮改写目标"), !hidden);
        assert.equal(editor.includes(current.action), !hidden);
        assert.equal(editor.includes(criteria[1 - index].action), false);
      }
      assert.deepEqual(state.requests, requests);
      await quiet();
    });
  }

  for (const partial of [false, true]) {
    await t.test(partial ? "雷达保留真实零分且不跨缺测轴连线" : "提前交卷全缺测时雷达无分数点", async () => {
      const data = makeData();
      const scores = partial ? [0, null, 60, 70, null, 50] : Array(6).fill(null);
      data.report.overallScore = null;
      data.report.overallScoreDisplay = "—";
      data.report.quality = partial ? "partial" : "insufficient";
      data.report.dimensions.forEach((d, i) => {
        d.score = scores[i];
        d.status = d.score === null ? "not_observed" : "observed";
      });
      await begin(data);
      await releaseSources();
      await ready();
      const actual = await evaluate(cdp, `(() => {
        const radar = document.querySelector("figure [data-chart-ready] svg");
        return {
          dots: Array.from(radar.querySelectorAll("circle"), dot => dot.dataset.code),
          edges: Array.from(radar.querySelectorAll("line[data-from]"), edge => [edge.dataset.from, edge.dataset.to]),
          fills: radar.querySelectorAll("polygon[fill-opacity]").length,
          message: radar.textContent.includes("暂无可计分的维度"),
        };
      })()`);
      assert.deepEqual(actual, {
        dots: partial ? ["D1", "D3", "D4", "D6"] : [],
        edges: partial ? [["D3", "D4"], ["D6", "D1"]] : [],
        fills: 0, message: !partial,
      });
    });
  }

  await t.test("逐轮复盘按真实原话切换，改写对照不触发网络保存", async () => {
    const data = makeData();
    data.session.controlledMode = false;
    Object.assign(data.criterion, { level: 2, action: "补齐通知对象" });
    await begin(data);
    await releaseSources();
    await ready();
    const panel = "document.getElementById('report-rounds')";
    const has = text => evaluate(cdp, `${panel}?.innerText.includes(${JSON.stringify(text)})`);
    const press = async label => {
      const expression = `[...${panel}.querySelectorAll('button')].find(b => b.innerText.trim() === ${JSON.stringify(label)})`;
      await wait(() => evaluate(cdp, `Boolean(${expression})`), label);
      await evaluate(cdp, `(${expression}).click()`);
    };
    await wait(() => has("逐轮复盘"), "复盘入口");
    const requests = [...state.requests];
    await press(`第 ${data.primaryTurn.ordinal} 轮`);
    await wait(() => has(quote), "对应作答");
    await press("动手改写");
    await wait(() => evaluate(cdp, `Boolean(${panel}.querySelector('textarea'))`), "改写编辑器");
    await evaluate(cdp, `${panel}.querySelector("textarea").focus()`);
    await cdp.send("Input.insertText", { text: "我会在周四📅16点核实风险。再向项目组同步。" });
    await press("查看改动");
    await wait(() => has("改写自检"), "显示本地改动和自检");
    assert.ok(await evaluate(cdp, `Boolean(${panel}.querySelector('ins') && ${panel}.querySelector('del'))`));
    const selection = `${panel}.querySelector('[aria-label="选择新稿中的支撑句"] button[aria-pressed="true"]')`;
    await press("再向项目组同步。");
    await wait(() => evaluate(cdp, `${selection}?.innerText.trim() === '再向项目组同步。'`), "核对新稿支撑句");
    await evaluate(cdp, `${panel}.querySelector("textarea").focus()`);
    await cdp.send("Input.insertText", { text: "周五确认。" });
    await wait(() => evaluate(cdp, `!${selection}`), "编辑后清空过期选择");
    const sibling = data.turns.find(turn => turn.ordinal !== data.primaryTurn.ordinal);
    await press(`第 ${sibling.ordinal} 轮`);
    await wait(() => has(sibling.utterances[0].text.slice(0, 6)), "切换到另一轮原话");
    assert.equal(await has("再向项目组同步"), false);
    assert.deepEqual(state.requests, requests);
    await quiet();
  });
  await t.test("连续回避后未被引的轮次也有回应分和改写建议，窄屏可读，受控时隐藏", async () => {
    for (const controlled of [false, true]) {
      const data = makeData();
      data.session.controlledMode = controlled;
      data.report.criteria = [data.criterion];
      data.session.recentTurns = data.session.recentTurns.filter(turn => turn.turnId === data.primaryTurn.turnId);
      data.turns = [data.primaryTurn];
      const added = ["我现在不想安排", "这你不生气？", "？", "？", "？", "抱歉，我先核对数据。"];
      const start = data.session.recentTurns.length;
      for (const [i, text] of added.entries()) {
        const extra = structuredClone(data.session.recentTurns[0]);
        extra.turnId = "local-round-" + i;
        extra.ordinal = start + i + 1;
        extra.question.text = i === 3 ? "怎么验收？" : "下个月要看的经营看板，有什么问题？";
        Object.assign(extra.studentAnswer, { utteranceId: "local-answer-" + i, text, segments: [{segmentId: "s1", text}] });
        data.session.recentTurns.push(extra);
      }
      await begin(data);
      await releaseSources();
      await ready();
      const panel = "document.getElementById('report-rounds')";
      const requests = [...state.requests];
      const select = async i => {
        const ordinal = start + i;
        const button = `[...${panel}.querySelectorAll('button[aria-pressed]')].find(b => b.innerText.trim() === '第 ${ordinal} 轮')`;
        await evaluate(cdp, `(${button}).click()`);
        await wait(() => evaluate(cdp, `(${button}).getAttribute('aria-pressed') === 'true'`), "复盘切换");
        return evaluate(cdp, `${panel}.innerText`);
      };
      if (controlled) {
        assert.doesNotMatch(await select(3), /^本轮回应|本机自检|可以这样接/m);
        continue;
      }
      assert.match(await select(1), /本轮回应.*1 \/ 5.*只表达了拒绝/s);
      assert.match(await select(2), /2 \/ 5.*对方的情绪/s);
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
      const fourth = await select(4);
      assert.match(fourth, /1 \/ 5.*本机自检.*连续 4 轮.*可以这样接.*验收/s);
      assert.doesNotMatch(fourth, /这轮没有对应的评分引用/);
      assert.ok(await evaluate(cdp, `${panel}.scrollWidth <= ${panel}.clientWidth + 1`));
      assert.match(await select(6), /对话重新接上了/);
      await cdp.send("Emulation.clearDeviceMetricsOverride");
      assert.deepEqual(state.requests, requests);
    }
  });
  await t.test("受控记录不开放改写练习", async () => {
    const data = makeData();
    data.session.controlledMode = true;
    await begin(data);
    await releaseSources();
    await ready();
    assert.equal(await visible("动手改写"), false);
    await quiet();
  });
  await t.test("短引码点或句段全局位置失配：保留引用与明确原因，不生成错误定位入口", async () => {
    const data = makeData();
    data.criterion.evidence[0].startCp += 1;
    const segment = data.source.segments.find((item) => item.segmentId === data.criterion.evidence[1].segmentId);
    segment.startCp += 1;
    segment.endCp += 1;
    await begin(data);
    await releaseSources();
    await wait(async () => (await primaryEntries()).every((item) => item.status && item.status !== "正在加载作答原文…"), "失配证据拒绝定位并提供可见原因");
    assert.deepEqual(await primaryEntries(), [
      { quote, status: "证据短引与句段码点位置不一致，暂时无法定位。", controls: 0, marks: 0 },
      { quote, status: "句段与完整作答的位置不一致，暂时无法定位。", controls: 0, marks: 0 },
    ]);
    assert.equal(await controlsCount(), evidenceCount() - 2, "其他有效证据仍能定位");
    await quiet();
  });
  await t.test("旧回执缺少句段偏移且原文出现重复句段：不猜测首次位置", async () => {
    const data = makeData();
    for (const segment of data.source.segments) {
      delete segment.startCp;
      delete segment.endCp;
    }
    await begin(data);
    await releaseSources();
    await wait(async () => (await primaryEntries()).every((item) => item.status === "句段在作答中无法唯一定位，请重新加载原文。"), "缺少偏移时明确拒绝歧义引用");
    assert.deepEqual(await primaryEntries(), [0, 1].map(() => ({
      quote, status: "句段在作答中无法唯一定位，请重新加载原文。", controls: 0, marks: 0,
    })));
    assert.equal(await controlsCount(), evidenceCount() - 2);
    await quiet();
  });
  for (const confirmation of ["boolean", "timestamp"]) {
    await t.test(`旧格式唯一句段无偏移，${confirmation === "boolean" ? "仅确认标记" : "仅确认时间"}仍定位到各自原文`, async () => {
      const texts = [...segmentTexts];
      texts[3] = repeatedSegment.replace("确认依赖", "复核依赖");
      const data = makeData(texts);
      // 期望位置由构造顺序计算，不复制生产代码的 indexOf 唯一匹配算法。
      const starts = [1, 3].map((index) => [...texts.slice(0, index).join("")].length);
      assert.equal(data.criterion.evidence[0].quote, data.criterion.evidence[1].quote, "短引仍重复，须按各自完整句段定位");
      assert.notEqual(texts[1], texts[3], "两个完整句段必须不同");
      for (const segment of data.source.segments) {
        delete segment.startCp;
        delete segment.endCp;
      }
      if (confirmation === "boolean") {
        assert.equal(data.source.confirmed, true);
        delete data.source.confirmedAt;
      } else {
        assert.ok(data.source.confirmedAt, "旧格式必须保留真实合成确认时间");
        delete data.source.confirmed;
      }
      await begin(data);
      await releaseSources();
      await ready();
      await locateBoth(starts);
    });
  }
  for (const identity of ["role", "unconfirmed", "contradiction", "missing"]) {
    const label = { role: "非学生角色即使已确认", unconfirmed: "学生明确未确认且无确认时间",
      contradiction: "学生明确未确认但仍留有确认时间", missing: "学生缺少确认标记及确认时间" }[identity];
    await t.test(`${label}：保留短引，拒绝定位且其他证据仍可用`, async () => {
      const data = makeData();
      if (identity === "role") {
        data.source.role = "role";
        assert.equal(data.source.confirmed, true, "非学生用例不能同时因未确认而失败");
        assert.ok(data.source.confirmedAt);
      } else if (identity === "contradiction") {
        data.source.confirmed = false;
        assert.ok(data.source.confirmedAt);
      } else {
        delete data.source.confirmedAt;
        if (identity === "unconfirmed") data.source.confirmed = false;
        else delete data.source.confirmed;
      }
      await begin(data);
      await releaseSources();
      const status = "这条引用未对应到已确认的学生作答，无法定位。";
      await wait(async () => (await primaryEntries()).every((item) => item.status === status), "详细作答身份/确认信息不符时拒绝定位");
      assert.equal(await evaluate(cdp, `(${primaryCard}).innerText.includes("已确认作答")`), false);
      assert.deepEqual(await primaryEntries(), [0, 1].map(() => ({ quote, status, controls: 0, marks: 0 })));
      await wait(async () => (await controlsCount()) === evidenceCount() - 2, "其他已确认学生证据保持可定位");
      assert.equal(await visible(data.report.summary), true, "身份异常不隐藏报告结论");
      assert.equal(await visible("作答原文加载失败"), false, "身份拒绝不是网络异常，不提供无效重试");
      assert.equal(count(reportPath), 1);
      assert.equal(count(sessionPath), 1);
      assert.ok(data.turns.every((turn) => count(turn.statusUrl) === 1));
      await quiet();
    });
  }
  await t.test("引用轮次网络失败不自动重试，用户明确恢复后才加载原文并重新提供定位", async () => {
    await begin(makeData(), true);
    await releaseSources();
    await wait(() => visible("作答原文加载失败"), "真实资源 hook 显示失败恢复入口");
    assert.equal(await visible(state.data.report.summary), true, "原文失败不移除报告结论");
    assert.equal(await visible("证据短引仍可查看；重新加载原文后才能校验位置并定位。"), true);
    assert.deepEqual((await primaryEntries()).map((item) => item.quote), [quote, quote]);
    assert.equal(await controlsCount(), 0, "原文读取整体失败时不提供未经校验的定位");
    await quiet();
    assert.equal(count(sessionPath), 1);
    assert.ok(state.data.turns.every((turn) => count(turn.statusUrl) === 1));
    await click(buttonExpression("重试"), "原文加载重试");
    await wait(() => state.pending !== null, "明确点击后重新查询原文会话");
    await wait(async () => (await primaryEntries()).every((item) => item.status === "正在加载作答原文…"), "重试清除旧错误并回到校验前的加载态");
    assert.equal(await visible("作答原文加载失败"), false);
    assert.equal(await controlsCount(), 0);
    await quiet();
    await releaseSources();
    await ready();
    assert.equal(count(sessionPath), 2);
    assert.ok(state.data.turns.every((turn) => count(turn.statusUrl) === 2));
    await locateBoth();
  });
  assert.deepEqual(errors.map(String), []);
});

// 独立的已授权账号场景，原文定位和本地改写用例仍禁止任何业务写入。
test("真实 Chrome / React：AI 复评新稿经逐次确认，原报告和本地改写独立", { timeout: 60000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "report");
  const data = makeData();
  data.session.controlledMode = false;
  const reviewPath = `${reportPath}/rewrite-review`;
  const replies = new Map([
    ["/api/v1/me", {
      id: "11111111-1111-4111-8111-111111111111", kind: "account", handle: "synthetic-rewrite",
      state: "active", statusUrl: "/api/v1/me", consents: [],
      retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
      deletion: { requested: false, state: null, requestedAt: null },
    }],
    [sessionPath, data.session], [reportPath, data.report],
    [progressPath, { baseline: null, series: [], incomparable: [], recommendations: [], notice: "" }],
    ...data.turns.map(turn => [turn.statusUrl, turn]),
  ]);
  const planId = "a".repeat(64);
  const operations = [];
  const keys = new Set();
  let plan, pending, confirmedDraft;
  const fulfill = (requestId, body) => cdp.send("Fetch.fulfillRequest", {
    requestId, responseCode: 200,
    responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
    body: Buffer.from(JSON.stringify(body)).toString("base64"),
  });
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin) {
      errors.push("改写练习不得由浏览器直连外部服务");
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    if (!url.pathname.startsWith("/api/")) {
      assert.ok(["GET", "HEAD"].includes(request.method));
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    assert.equal(url.search, url.pathname === progressPath ? `?sessionId=${data.session.sessionId}&reportOnly=true` : "");
    if (request.method === "GET") {
      assert.equal(request.postData, undefined);
      if (url.pathname === reviewPath) {
        operations.push("plan");
        return fulfill(requestId, { planId, ...plan });
      }
      if (url.pathname === "/api/v1/auth/csrf") {
        assert.ok(confirmedDraft, "确认前不能初始化写请求");
        return fulfill(requestId, { csrfToken: "synthetic-rewrite", headerName: "X-CSRF-Token" });
      }
      assert.ok(replies.has(url.pathname), "只读取本轮复盘数据");
      return fulfill(requestId, replies.get(url.pathname));
    }
    assert.equal(url.pathname, reviewPath);
    assert.equal(request.method, "POST");
    assert.ok(confirmedDraft && !pending, "只有明确确认的新稿允许单次复评");
    const headers = new Headers(request.headers);
    assert.equal(headers.get("X-CSRF-Token"), "synthetic-rewrite");
    const key = headers.get("Idempotency-Key");
    assert.ok(key && !keys.has(key));
    keys.add(key);
    assert.deepEqual(JSON.parse(request.postData), {
      planId, utteranceId: "answer-03", criterionCode: "D2.2", draft: confirmedDraft, confirmCost: true,
    }, "只发本轮单项目标与已确认的新稿，不附带原答或完整报告");
    operations.push("review");
    confirmedDraft = null;
    pending = requestId;
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const box = `document.querySelector('#report-rounds [aria-label="AI 复评新稿"]')`;
  const contains = text => evaluate(cdp, `${box}?.innerText.includes(${JSON.stringify(text)})`);
  async function press(label) {
    const button = buttonExpression(label);
    await wait(() => evaluate(cdp, `Boolean((${button})?.getClientRects().length && !(${button}).disabled)`), label);
    await evaluate(cdp, `(${button}).click()`);
  }
  await cdp.send("Page.navigate", { url: `${origin}/report/?session=${data.session.sessionId}` });
  await press("第 3 轮");
  await press("动手改写");
  await wait(() => evaluate(cdp, textExpression("本轮改写目标 · D2.2")), "有已核验引文的改写目标");

  const expected = [];
  const originDS = "https://api.deepseek.com";
  for (const [provider, label, fee, draft, evidence, modelId, serviceOrigin, direct] of [
    ["openai-compatible", "DeepSeek API", "API 费用", "我会请项目经理确认本轮验收范围。", "请项目经理确认本轮验收范围",
      "deepseek-v4-pro", originDS, true],
    ["openai-compatible", "OpenAI 兼容接口", "API 费用", "我会确认验收。", null, "deepseek-v4-pro", originDS],
    ["chatgpt-plan", "ChatGPT 订阅", "套餐额度", "我会先对照清单。🧭我会请项目经理按三条用例验收。", "请项目经理按三条用例验收",
      "demo-plan-model", "https://judge.example.invalid"],
    ["openai-compatible", "OpenAI 兼容接口", "API 费用", "我准备尽快联系大家。", null,
      "team/region/deployments/qwen@prod", "https://judge.example.invalid"],
  ]) {
    const service = direct ? { deepseek: true } : {};
    plan = { provider, modelId, ...service, ...(provider === "openai-compatible" ? { serviceOrigin } : {}) };
    await evaluate(cdp, `document.querySelector('#report-rounds textarea').select()`);
    await cdp.send("Input.insertText", { text: draft });
    await wait(() => evaluate(cdp, `!${box}`), "编辑后清除上一次反馈或确认");
    await press("查看改动");
    await wait(() => contains("AI 复评新稿"), "本地对照后才提供复评入口");
    const choices = `document.querySelectorAll('#report-rounds [aria-label="选择新稿中的支撑句"] button')`;
    await evaluate(cdp, `${choices}[0].click()`);
    assert.deepEqual(operations, expected);
    for (const cancel of [true, false]) {
      await press("AI 复评新稿");
      await wait(() => contains("确认发送并复评"), "确认用量与发送内容");
      for (const text of [label, modelId, fee, "本轮问题", "新稿", "D2.2", "简历片段", "原答", "完整报告"]) {
        assert.ok(await contains(text), text);
      }
      assert.equal(await contains(serviceOrigin), provider === "openai-compatible", "仅兼容接口显示实际接收地址");
      assert.equal(await evaluate(cdp, `${box}.querySelector('blockquote')?.textContent`),
        data.session.recentTurns.find(turn => turn.ordinal === 3).question.text, "确认时核对实际外发的题面");
      assert.equal(await evaluate(cdp, `${box}.querySelector('blockquote[aria-label="待发送的新稿"]')?.textContent`), draft);
      assert.equal(await contains("DeepSeek API"), !!direct, "仅凭服务域名不足以认定是直连");
      expected.push("plan");
      assert.deepEqual(operations, expected);
      if (cancel) {
        await press("取消复评");
        await wait(() => contains("AI 复评新稿"), "取消回到初始态");
        assert.deepEqual(operations, expected);
      }
    }
    confirmedDraft = draft;
    await press("确认发送并复评");
    await wait(() => pending && contains("停止等待"), "浏览器等待唯一一次复评请求");
    const finding = evidence ? "新稿说明了验收责任人。" : "新稿没有说明检查人。";
    const action = "再写出具体验收时间。";
    await fulfill(pending, {
      provider, modelId, ...service, criterionCode: "D2.2", finding, action,
      ...(evidence ? { status: "observed", quote: evidence } : { status: "not_observed" }),
    });
    pending = null;
    expected.push("review");
    await wait(() => contains("单项练习反馈 · D2.2"), "展示复评结果");
    for (const text of [label, modelId, "不计分", "原答引文", "新稿引文", "待补信息与建议", finding, action]) {
      assert.ok(await contains(text), text);
    }
    assert.equal(await contains("DeepSeek API"), !!direct, "只有本次复评计划和结果均核实直连时才标注 DeepSeek");
    const original = `${box}.querySelector('[aria-label="原答引文"]')`;
    const updated = `${box}.querySelector('[aria-label="新稿引文"]')`;
    const picked = data.report.criteria.find(item => item.code === "D2.2").evidence.filter(ref => ref.utteranceId === "answer-03");
    assert.deepEqual(await evaluate(cdp, `[...${original}.querySelectorAll('blockquote')].map(el => el.textContent)`),
      picked.map(ref => `“${ref.quote}”`), "只看当前轮次 D2.2 的引文，不混入 D3.1 或其他轮次");
    const citation = await evaluate(cdp, `${updated}.querySelector('blockquote')?.innerText ?? null`);
    assert.equal(citation, evidence ? `“${evidence}”` : null);
    assert.equal(await contains("没有可单独核对的新稿引文"), !evidence);
    if (evidence) {
      assert.equal(await evaluate(cdp, `${original}.getBoundingClientRect().right <= ${updated}.getBoundingClientRect().left`), true);
      assert.equal(await contains(provider === "chatgpt-plan" ? "你选了第 1 句，AI 引用了第 2 句" : "你和 AI 都选中了第 1 句"), true);
      if (provider === "chatgpt-plan") {
        await evaluate(cdp, `${choices}[1].click()`);
        await wait(() => contains("你和 AI 都选中了第 2 句"), "本人重选不需要重新复评");
      }
      assert.equal(await evaluate(cdp, `${updated}.querySelector('details[open] mark')?.innerText`), evidence);
      assert.equal(await evaluate(cdp, `${updated}.querySelector('details[open] p')?.textContent`), draft);
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
      await evaluate(cdp, `document.documentElement.dataset.theme = "dark"`);
      await wait(() => evaluate(cdp, `${original}.getBoundingClientRect().bottom <= ${updated}.getBoundingClientRect().top`), "窄屏上下对照");
      assert.equal(await evaluate(cdp, `getComputedStyle(document.documentElement).colorScheme`), "dark");
      assert.equal(await evaluate(cdp, `${box}.scrollWidth <= ${box}.clientWidth && ${box}.getBoundingClientRect().right <= innerWidth`), true);
      await evaluate(cdp, `document.documentElement.dataset.theme = "light"`);
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
      await press("定位到新稿引文末尾");
      const cursor = draft.indexOf(evidence) + evidence.length;
      assert.deepEqual(await evaluate(cdp, "[document.activeElement.value, document.activeElement.selectionStart, document.activeElement.selectionEnd]"),
        [draft, cursor, cursor], "回到引文后只放置光标，保留原文与表情字符");
    } else {
      assert.equal(await evaluate(cdp, `${updated}.querySelectorAll('mark, blockquote').length`), 0);
      assert.equal(await contains("请项目经理按三条用例验收"), false, "不得残留上一稿的复评引文");
      assert.equal(await contains("你选的第 1 句"), true);
      await press("继续修改新稿");
      assert.equal(await evaluate(cdp, "document.activeElement.value"), draft);
    }
    assert.equal(await evaluate(cdp, textExpression(data.report.summary)), true);
    assert.deepEqual(operations, expected);
  }

  // The model name can be identical on two services. Do not show feedback under the wrong provider.
  const mismatchDraft = "我会核对负责人和日期。";
  plan = { provider: "openai-compatible", modelId: "deepseek-flash", serviceOrigin: originDS, deepseek: true };
  await evaluate(cdp, `document.querySelector('#report-rounds textarea').select()`);
  await cdp.send("Input.insertText", { text: mismatchDraft });
  await wait(() => evaluate(cdp, `!${box}`), "撤销旧稿");
  await press("查看改动");
  await press("AI 复评新稿");
  await wait(() => contains("确认发送并复评"), "再次确认直连");
  confirmedDraft = mismatchDraft;
  await press("确认发送并复评");
  await wait(() => !!pending, "等待复评");
  await fulfill(pending, {
    provider: plan.provider, modelId: plan.modelId, criterionCode: "D2.2",
    finding: "来源未核对的评语", action: "核实日期。", status: "observed", quote: "负责人",
  });
  pending = null;
  expected.push("plan", "review");
  await wait(() => contains("已隐藏反馈"), "来源标记丢失时隐藏反馈");
  assert.equal(await contains("来源未核对的评语"), false);
  plan.serviceOrigin = "https://judge.example.invalid";
  await press("AI 复评新稿");
  await wait(() => contains("无法核实评审模型"), "域名与直连标记冲突时不进入发送确认");
  expected.push("plan");
  assert.deepEqual(operations, expected);
  assert.deepEqual(errors.map(String), []);
});

test("真实 Chrome / React：单独存目标、保存、换轮、预览恢复和清除均不发起复评", { timeout: 55000 }, async t => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "report");
  const data = makeData();
  data.session.controlledMode = false;
  const path = "/api/v1/me/practice-notes";
  const records = [];
  const writes = [];
  let reads = 0;
  const csrf = "notes-test-csrf";
  const replies = new Map([
    ["/api/v1/me", { id: "notes-owner", kind: "account", handle: "synthetic", consents: [],
      retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" } }],
    ["/api/v1/auth/csrf", { csrfToken: csrf, headerName: "X-CSRF-Token" }],
    [sessionPath, data.session], [reportPath, data.report], [path, { items: records }],
    [progressPath, { baseline: null, series: [], incomparable: [], recommendations: [], notice: "" }],
    ...data.turns.map(turn => [turn.statusUrl, turn]),
  ]);
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    assert.equal(url.origin, origin);
    if (!url.pathname.startsWith("/api/")) return cdp.send("Fetch.continueRequest", { requestId });
    if (url.pathname === path) assert.equal(new Headers(request.headers).get("X-Expected-Principal"), "notes-owner");
    if (request.method === "GET") {
      if (url.pathname === path) reads++;
      assert.ok(replies.has(url.pathname), url.pathname);
      return cdp.send("Fetch.fulfillRequest", {
        requestId, responseCode: 200, responseHeaders: [{ name: "Content-Type", value: "application/json" }],
        body: Buffer.from(JSON.stringify(replies.get(url.pathname))).toString("base64"),
      });
    }
    assert.equal(url.pathname, path);
    assert.equal(request.method, "PUT");
    const headers = new Headers(request.headers);
    assert.equal(headers.get("X-CSRF-Token"), csrf);
    assert.ok(headers.get("Idempotency-Key"));
    const value = JSON.parse(request.postData);
    assert.deepEqual(value, { sessionId: data.session.sessionId, utteranceId: "answer-03",
      criterionCode: "D2.2", draft: value.draft, planned: value.planned, expectedUpdatedAt: records[0]?.updatedAt ?? null });
    writes.push(value);
    records.length = 0;
    if (value.draft || value.planned) records.push({ ...value, createdAt: new Date().toISOString(),
      updatedAt: new Date().toISOString(), expiresAt: "2099-01-01T00:00:00Z", scenarioStableKey: "c04" });
    await cdp.send("Fetch.fulfillRequest", { requestId, responseCode: 204 });
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  async function press(label) {
    const button = "(" + buttonExpression(label) + ")";
    await wait(() => evaluate(cdp, "Boolean(" + button + "?.getClientRects().length && !" + button + ".disabled)"), label);
    await evaluate(cdp, button + ".click()");
  }
  const area = "document.querySelector('#report-rounds textarea')";
  const draft = "我先找客户确认最晚的交付时间。";
  const url = origin + "/report/?session=" + data.session.sessionId + "&utterance=answer-03&criterion=D2.2#report-rounds";
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 740, deviceScaleFactor: 1, mobile: false });
  await cdp.send("Page.navigate", { url });
  await wait(() => evaluate(cdp, "!!" + area), "直达已核对的原话和指标");
  const inView = expr => evaluate(cdp, `(() => {
    const el = ${expr};
    const box = el?.getBoundingClientRect();
    return !!box && box.top >= 0 && box.bottom <= innerHeight;
  })()`);
  await wait(() => evaluate(cdp, "document.activeElement === " + area), "异步深链首次定位到本轮空白新稿");
  assert.ok(await inView(area));
  assert.ok(await inView(buttonExpression("本机草稿与复练")));
  assert.equal(await evaluate(cdp, area + ".value"), "");
  assert.equal(reads, 0, "深链不自动读取草稿");
  await cdp.send("Input.insertText", { text: draft });
  await press("查看改动");
  await wait(() => evaluate(cdp, "document.activeElement.matches('#report-rounds [role=status]') && document.activeElement.innerText.includes('改动对照')"), "对照结果获得焦点");
  assert.ok(await inView("document.activeElement"));
  assert.ok(await inView("document.querySelector('#report-rounds ins')"));
  assert.equal(reads, 0);
  await press("本机草稿与复练");
  await press("加入明日复练");
  await wait(() => evaluate(cdp, textExpression("移出复练计划")), "目标独立保存");
  assert.deepEqual(writes.map(i => i.draft), [null]);
  await press("保存到本机");
  await wait(() => evaluate(cdp, textExpression("预览并恢复")), "已保存新稿");
  await press("第 1 轮");
  await press("第 3 轮");
  assert.equal(await evaluate(cdp, "document.activeElement === " + area), false, "切回同轮不重复抢焦点");
  await press("本机草稿与复练");
  await press("预览并恢复");
  assert.equal(await evaluate(cdp, area + ".value"), "");
  await press("确认恢复");
  assert.equal(await evaluate(cdp, area + ".value"), draft);
  await press("删除本机草稿");
  await press("确认删除草稿");
  await wait(() => evaluate(cdp, textExpression("仅存目标")), "清除草稿保留复练");
  await press("移出复练计划");
  await wait(() => writes.length === 4, "清除目标");
  assert.deepEqual(writes.map(i => [i.draft, i.planned]), [[null, true], [draft, true], [null, true], [null, false]]);
  assert.deepEqual(errors.map(String), []);
});

test("真实 Chrome / React：M1 单轮重答完整流程、键盘焦点、IME、360px 与边界隔离", { timeout: 120000 }, async (t) => {
  const { cdp, origin, errors, temporary } = await openStaticBrowser(t, "report");
  const rewriteDraft = "本地改写草稿保留校验：周四先交付核心流程。";
  const substantive = "方案A本周四先上核心功能，方案B下周一全量交付；按风险和工期比较，我建议先走方案A并周五复盘。";
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));
  await cdp.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });

  const makeM1Data = (mutate = () => {}) => {
    const sid = "m1-retry-session-01";
    const rid = "m1-retry-report-01";
    const rel = "rel-c01-m1";
    const confirmedAt = "2026-12-10T09:00:00Z";
    const t1Text = "我来协调。\n📆周四交付。";
    const t2Text = "先评估成本，再确定工期。";
    const t3Text = "没有被评分引用的第三次回答。";
    const t1 = {
      turnId: "m1-t1", ordinal: 1, state: "COMPLETE", modality: "text", roleMode: "model", phaseCode: "impact_ack",
      question: { text: "怎么安排交付？" },
      actorSource: "mock",
      roleReply: { text: "请补充工期和备选安排。", source: "role_model" },
      studentAnswer: { utteranceId: "m1-a1", confirmedAt, text: t1Text, source: "typed", segments: [{ segmentId: "s1", text: t1Text }] },
      createdAt: "2026-12-10T08:55:00Z",
    };
    const t2 = {
      turnId: "m1-t2", ordinal: 2, state: "COMPLETE", modality: "text", roleMode: "model", phaseCode: "options_compare",
      question: { text: "工期受什么影响？" },
      actorSource: "mock",
      roleReply: { text: "还有其他备选方案吗？", source: "role_model" },
      studentAnswer: { utteranceId: "m1-a2", confirmedAt, text: t2Text, source: "typed", segments: [{ segmentId: "s1", text: t2Text }] },
      createdAt: "2026-12-10T08:57:00Z",
    };
    const t3 = {
      turnId: "m1-t3", ordinal: 3, state: "COMPLETE", modality: "text", roleMode: "model", phaseCode: "next_update",
      question: { text: "还有要补充的吗？" },
      actorSource: "mock",
      roleReply: { text: "本次练习结束。", source: "role_model" },
      studentAnswer: { utteranceId: "m1-a3", confirmedAt, text: t3Text, source: "typed", segments: [{ segmentId: "s1", text: t3Text }] },
      createdAt: "2026-12-10T08:59:00Z",
    };
    const discarded = { ...t3, turnId: "m1-t4", ordinal: 4, state: "DISCARDED" };
    // 故意乱序排列 recentTurns（第 2 轮在前、第 1 轮在后），检验不按数组下标取轮次。
    const session = {
      schemaVersion: "1.0.0",
      sessionId: sid,
      principalKind: "account",
      scenarioStableKey: "c01",
      scenarioTitle: "向客户解释项目延期",
      releaseId: rel,
      state: "REPORT_READY",
      revision: 8,
      modality: "text",
      phaseCode: "next_update",
      quality: "complete",
      controlledMode: false,
      studyArm: null,
      timepoint: null,
      formId: null,
      allowedActions: ["view_report", "export_report"],
      recentTurns: [t2, t1, discarded, t3],
      report: { available: true, quality: "complete", reportId: rid },
      createdAt: "2026-12-10T08:54:00Z",
      updatedAt: confirmedAt,
    };
    const makeDetail = (turn) => ({
      turnId: turn.turnId,
      sessionId: sid,
      ordinal: turn.ordinal,
      state: "COMPLETE",
      modality: turn.modality,
      roleMode: turn.roleMode,
      phaseCode: turn.phaseCode,
      question: { text: turn.question.text, source: "model" },
      utterances: [{
        ...turn.studentAnswer,
        role: "student",
        confirmed: true,
        createdAt: confirmedAt,
        segments: [{ segmentId: "s1", text: turn.studentAnswer.text, startCp: 0, endCp: [...turn.studentAnswer.text].length }],
      }],
      asrDraft: null,
      failure: null,
      allowedActions: [],
      revision: 8,
      statusUrl: `/api/v1/sessions/${sid}/turns/${turn.turnId}`,
      createdAt: turn.createdAt,
      updatedAt: confirmedAt,
    });
    const details = [makeDetail(t2), makeDetail(t1), makeDetail(t3)];
    const report = {
      schemaVersion: "1.0.0",
      reportId: rid,
      sessionId: sid,
      scenarioStableKey: "c01",
      scenarioTitle: "向客户解释项目延期",
      releaseId: rel,
      state: "REPORT_READY",
      quality: "complete",
      overallScore: 68.0,
      overallScoreDisplay: "68.0",
      summary: "M1 合成验收报告",
      notice: "本报告仅描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。",
      dimensions: [
        { code: "D1", name: "表达结构", status: "observed", score: 85.0, weight: 0.5, criteria: ["D1.1"], observedCriteria: 1 },
        { code: "D4", name: "方案解决", status: "observed", score: 50.0, weight: 0.5, criteria: ["D4.2"], observedCriteria: 1 },
      ],
      criteria: [
        {
          code: "D1.1", status: "observed", level: 4,
          evidence: [{ utteranceId: "m1-a1", segmentId: "s1", quote: "周四交付", startCp: [..."我来协调。\n📆"].length, endCp: [..."我来协调。\n📆周四交付"].length }],
          finding: "先给结论并点出时间。", action: "保持清晰结论。", example: "周四交付核心流程。",
        },
        {
          code: "D4.2", status: "observed", level: 3,
          evidence: [{ utteranceId: "m1-a2", segmentId: "s1", quote: "先评估成本", startCp: 0, endCp: [..."先评估成本"].length }],
          finding: "方案对比维度不足。", action: "补齐备选方案与取舍依据。", example: "对比方案 A 与方案 B 的工期与成本。",
        },
      ],
      coverage: { completedTurns: 3, maxCompletedTurns: 8, boundCriteria: 2, observedCriteria: 2, notObservedCriteria: 0, notApplicableCriteria: 0 },
      comparisonKey: { providerProfileId: "plan", scorerPolicyVersion: "1.0.0", scriptFallbackUsed: false },
      generatedBy: { judgeProvider: "chatgpt-plan", judgeModelId: "m1-review-demo", providerProfileId: "plan" },
      generatedAt: confirmedAt,
    };
    mutate({ session, report, details, turns: { t1, t2, t3 } });
    return { session, report, details };
  };

  let state;
  const fulfill = (requestId, body, code = 200) => cdp.send("Fetch.fulfillRequest", {
    requestId, responseCode: code,
    responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
    ...(code === 204 ? {} : { body: Buffer.from(JSON.stringify(body)).toString("base64") }),
  });

  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    const decoded = decodeURIComponent(request.url);
    for (const marker of [rewriteDraft, substantive, "账号A专属敏感草稿内容", "先评估成本", "我来协调"]) {
      assert.ok(!decoded.includes(marker), "请求地址不能含有原话或草稿");
    }
    if (url.origin !== origin) {
      errors.push(`拒绝外部请求：${url.origin}`);
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    if (!url.pathname.startsWith("/api/")) {
      assert.ok(["GET", "HEAD"].includes(request.method));
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    state.requests.push(`${request.method} ${url.pathname}`);
    if (url.pathname === "/api/v1/me") {
      return fulfill(requestId, state.principal);
    }
    if (url.pathname === "/api/v1/auth/csrf") {
      assert.equal(state.allowAuthSwitch, true, "普通重答路径禁止请求 CSRF");
      return fulfill(requestId, { csrfToken: "m1-switch-csrf", headerName: "X-CSRF-Token" });
    }
    if (url.pathname === "/api/v1/auth/logout" && request.method === "POST") {
      assert.equal(state.allowAuthSwitch, true, "普通重答路径禁止退出请求");
      state.principal = null;
      return fulfill(requestId, undefined, 204);
    }
    if (url.pathname === "/api/v1/auth/login" && request.method === "POST") {
      assert.equal(state.allowAuthSwitch, true, "普通重答路径禁止登录请求");
      state.principal = state.nextPrincipal;
      return fulfill(requestId, state.nextPrincipal);
    }
    assert.equal(request.method, "GET", `单轮重答仅允许既有只读请求，收到：${request.method} ${url.pathname}`);
    if (url.pathname === `/api/v1/sessions/${state.data.session.sessionId}/report/export`) {
      assert.ok(state.exportPayload && !url.search, "仅允许用户显式下载一次当前场次的脱敏报告");
      const payload = state.exportPayload;
      state.exportPayload = null;
      return fulfill(requestId, payload);
    }
    if (url.pathname === progressPath) {
      return fulfill(requestId, { baseline: null, series: [], incomparable: [], recommendations: [], notice: "" });
    }
    if (url.pathname === `/api/v1/sessions/${state.data.session.sessionId}/report`) {
      return fulfill(requestId, state.data.report);
    }
    if (url.pathname === `/api/v1/sessions/${state.data.session.sessionId}`) {
      return fulfill(requestId, state.data.session);
    }
    const detail = state.data.details.find((item) => item.statusUrl === url.pathname);
    assert.ok(detail, `收到非预期 API 请求：${url.pathname}`);
    return fulfill(requestId, detail);
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  const principalA = {
    id: "aaaa1111-1111-4111-8111-111111111111", kind: "account", handle: "synthetic-m1-a",
    state: "active", statusUrl: "/api/v1/me", consents: [],
    retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
    deletion: { requested: false, state: null, requestedAt: null },
  };
  const principalB = { ...principalA, id: "bbbb2222-2222-4222-8222-222222222222", handle: "synthetic-m1-b" };

  async function key(keyName, code, virtualKeyCode, modifiers = 0) {
    const text = code === "Enter" ? "\r" : code === "Space" ? " " : "";
    await cdp.send("Input.dispatchKeyEvent", {
      type: text && modifiers === 0 ? "keyDown" : "rawKeyDown",
      key: keyName, code, windowsVirtualKeyCode: virtualKeyCode, modifiers,
      ...(text && modifiers === 0 ? { text, unmodifiedText: text } : {}),
    });
    await cdp.send("Input.dispatchKeyEvent", {
      type: "keyUp", key: keyName, code, windowsVirtualKeyCode: virtualKeyCode, modifiers,
    });
  }

  async function clickButton(label, rootSelector = "document") {
    const expr = `([...(${rootSelector}).querySelectorAll('button')].find(node => node.textContent.trim() === ${JSON.stringify(label)}))`;
    await wait(() => evaluate(cdp, `Boolean((${expr}) && !(${expr}).disabled && (${expr}).getClientRects().length)`), `可点击按钮：${label}`);
    const point = await evaluate(cdp, `(() => {
      const node = ${expr};
      node.scrollIntoView({ block: 'center' });
      const box = node.getBoundingClientRect();
      return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    })()`);
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", clickCount: 1, ...point });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", clickCount: 1, ...point });
  }

  async function setDialogTextarea(value) {
    await evaluate(cdp, `(() => {
      const el = document.querySelector('[role="dialog"] textarea');
      if (!el) throw new Error('missing dialog textarea');
      el.focus();
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(el, ${JSON.stringify(value)});
      el.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
  }

  async function loadReport(data, principal = principalA) {
    state = { data, principal, nextPrincipal: principalB, allowAuthSwitch: false, requests: [] };
    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(data.session.sessionId)}` });
    await wait(() => visible(data.report.summary), "加载 M1 报告正文");
    await wait(async () => !(await evaluate(cdp, "document.body.innerText.includes('正在加载作答原文…')")), "等待原文校验完成");
    await wait(() => evaluate(cdp, "Boolean(document.getElementById('report-rounds'))"), "逐轮复盘已挂载");
    await sleep(200);
  }

  await t.test("乱序回执：首屏重点/可保留 + 点击重答第 2 轮完整流程、焦点、IME、360px 与零外发", async () => {
    const data = makeM1Data();
    await loadReport(data);

    const conclusion = await evaluate(cdp, "document.querySelector('section[aria-labelledby=report-conclusion]').innerText");
    assert.match(conclusion, /先练「方案解决」.*对比可行备选.*第 2 轮/s);
    assert.match(conclusion, /先评估成本/);
    assert.match(conclusion, /从对方的角度想.*方案/s);
    assert.match(conclusion, /值得保留.*先给结论.*第 1 轮.*周四交付/s);
    assert.match(conclusion, /重答第 2 轮/);
    assert.doesNotMatch(conclusion, /重答第 1 轮/);
    assert.equal(await visible("核对本次复练目标"), true, "M2 已挂载 renderGoal 且默认不拉取计划");
    assert.equal(await visible("口述练习"), false, "未打开重答弹窗时不显示口述练习");

    // 先在逐轮复盘录入一段本地改写草稿，验证重答流程不会破坏既有改写草稿
    await evaluate(cdp, "[...document.querySelectorAll('#report-rounds button')].find(b => b.textContent.trim() === '动手改写').click()");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('#report-rounds textarea'))"), "改写编辑器已打开");
    await evaluate(cdp, `(() => {
      const el = document.querySelector('#report-rounds textarea');
      el.focus();
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(el, ${JSON.stringify(rewriteDraft)});
      el.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);

    const requestsBefore = [...state.requests];
    const storageBefore = await evaluate(cdp, "({ local: JSON.stringify(localStorage), session: JSON.stringify(sessionStorage) })");

    await wait(() => visible("继续编辑当前新稿"), "第一轮有稿时，不从报告静默覆盖");
    assert.equal(await visible("改写第 2 轮"), false);
    await clickButton("动手改写", "document.getElementById('report-rounds')");
    await wait(() => evaluate(cdp, "!document.querySelector('#report-rounds textarea')"), "收起新稿");
    await clickButton("继续编辑当前新稿");
    await wait(() => evaluate(cdp, "document.activeElement === document.querySelector('#report-rounds textarea')"), "恢复草稿和焦点");
    assert.equal(await evaluate(cdp, "document.activeElement.value"), rewriteDraft);

    // 一次点击首屏「重答第 2 轮」
    await clickButton("重答第 2 轮", "document.querySelector('section[aria-labelledby=report-conclusion]')");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=dialog] textarea'))"), "打开重答第 2 轮弹窗");
    await wait(() => evaluate(cdp, "document.activeElement === document.querySelector('[role=dialog] textarea')"), "打开后初始焦点落入输入框");

    // 盲答初态不渲染原答/提示/自检（M3 提供口述练习入口但不提前进入录音），遮罩不透明覆盖底层原答
    const initialDialog = await evaluate(cdp, "document.querySelector('[role=dialog]').innerText");
    assert.match(initialDialog, /重答第 2 轮.*工期受什么影响？.*口述练习/s);
    assert.doesNotMatch(initialDialog, /先评估成本|再确定工期|除了这个做法还有别的方案吗|重答自检|开始录音/);
    const scrimOpaque = await evaluate(cdp, `(() => {
      const scrim = document.querySelector('.cs-dialog-scrim');
      const bg = getComputedStyle(scrim).backgroundColor;
      const canvas = getComputedStyle(document.body).backgroundColor;
      return { bg, canvas, same: bg === canvas && !bg.startsWith('rgba(') };
    })()`);
    assert.equal(scrimOpaque.same, true, `盲答遮罩应为不透明画布色：${JSON.stringify(scrimOpaque)}`);

    // Tab / Shift+Tab 焦点陷阱停留在弹窗内
    await key("Tab", "Tab", 9, 8); // Shift+Tab 回到关闭按钮
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]').contains(document.activeElement)"), true);
    await key("Tab", "Tab", 9, 8); // Shift+Tab 循环至弹窗最后一个可用控件
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]').contains(document.activeElement)"), true);
    await key("Tab", "Tab", 9, 0); // Tab 回到首控件
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]').contains(document.activeElement)"), true);

    // 按需展开提示：显示听者问句，不泄露原答
    await clickButton("给我提示", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('除了这个做法还有别的方案吗')"), "展示听者问句");
    assert.doesNotMatch(await evaluate(cdp, "document.querySelector('[role=dialog]').innerText"), /先评估成本|再确定工期/);

    // 空白、零宽字符、纯标点禁交
    for (const invalid of ["   ", "\u200B\u200D", "，。！？"]) {
      await setDialogTextarea(invalid);
      assert.equal(await evaluate(cdp, "[...document.querySelectorAll('[role=dialog] button')].find(b => b.textContent.trim() === '对照原回答').disabled"), true, `无效输入禁交：${JSON.stringify(invalid)}`);
    }

    // 1501 个 𠮷 禁交且不截断，1500 个 𠮷 允许对照
    await setDialogTextarea("𠮷".repeat(1501));
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('1501/1500 · 超出上限')"), "1501 码点超限");
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog] textarea').value.length"), 3002, "不截断代理对输入");
    assert.equal(await evaluate(cdp, "[...document.querySelectorAll('[role=dialog] button')].find(b => b.textContent.trim() === '对照原回答').disabled"), true);

    await setDialogTextarea("𠮷".repeat(1500));
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('1500/1500 · 已达上限')"), "1500 码点达上限可用");
    assert.equal(await evaluate(cdp, "[...document.querySelectorAll('[role=dialog] button')].find(b => b.textContent.trim() === '对照原回答').disabled"), false);

    // 仅改标点不开放自检，继续编辑留稿藏原答
    await setDialogTextarea("先评估成本，再确定工期！");
    await clickButton("对照原回答", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('只改了空格、标点等格式')"), "仅格式差异提示");
    assert.doesNotMatch(await evaluate(cdp, "document.querySelector('[role=dialog]').innerText"), /重答自检/);
    await clickButton("继续编辑", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog] textarea')?.value === '先评估成本，再确定工期！'"), "继续编辑保留原草稿");

    // 中文输入法组合态下 Ctrl+Enter 不误提交，组字结束后 Ctrl+Enter 正常提交
    await setDialogTextarea(substantive);
    await evaluate(cdp, `document.querySelector('[role=dialog] textarea').dispatchEvent(new CompositionEvent('compositionstart', { bubbles: true, data: 'fangan' }))`);
    await key("Escape", "Escape", 27);
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog] textarea')?.value"), substantive, "组字时 Escape 只能取消组字，不能关闭弹窗丢稿");
    await key("Enter", "Enter", 13, 2); // Ctrl+Enter during IME composition
    await sleep(150);
    assert.equal(await evaluate(cdp, "Boolean(document.querySelector('[role=dialog] textarea'))"), true, "IME 组合态不得误提交");
    await evaluate(cdp, `document.querySelector('[role=dialog] textarea').dispatchEvent(new CompositionEvent('compositionend', { bubbles: true, data: '方案' }))`);
    await key("Enter", "Enter", 13, 2); // Ctrl+Enter after IME composition ends
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('重答自检')"), "实质改写后开放重答自检");
    await wait(() => evaluate(cdp, "document.activeElement?.textContent?.trim() === '原回答'"), "进入对照后焦点落至原回答标题");
    assert.match(await evaluate(cdp, "document.querySelector('[role=dialog]').innerText"), /先评估成本，再确定工期。/);
    assert.ok(await evaluate(cdp, "Boolean(document.querySelector('[role=dialog] ins'))"));

    // 逐项勾选 D4.2 自检，全勾后仅中性复盘不宣称进步
    const checkCount = await evaluate(cdp, "document.querySelectorAll('[role=dialog] input[type=checkbox]').length");
    assert.equal(checkCount, 3);
    for (let i = 0; i < checkCount; i++) {
      await evaluate(cdp, `document.querySelectorAll('[role=dialog] input[type=checkbox]')[${i}].click()`);
    }
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('再看一遍问题，想想对方听完后还需要追问什么')"), "全部勾选后保持中性引导");
    assert.doesNotMatch(await evaluate(cdp, "document.querySelector('[role=dialog]').innerText"), /已提升|进步明显|通过评分/);

    // 360px 窄屏检查：无横向溢出、对照区上下堆叠
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
    await sleep(120);
    const narrow = await evaluate(cdp, `(() => {
      const dialog = document.querySelector('[role=dialog]');
      const blocks = dialog.querySelectorAll('blockquote');
      const b0 = blocks[0].getBoundingClientRect();
      const b1 = blocks[1].getBoundingClientRect();
      return {
        noOverflow: dialog.scrollWidth <= dialog.clientWidth + 1 && dialog.getBoundingClientRect().right <= window.innerWidth + 1,
        stacked: b0.bottom <= b1.top + 1,
      };
    })()`);
    assert.deepEqual(narrow, { noOverflow: true, stacked: true }, "360px 窄屏弹窗无溢出且上下对照");
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });

    // 第二项还没核对，下一次只带回相应提示，先隐藏上次的作答。
    await evaluate(cdp, "document.querySelectorAll('[role=dialog] input[type=checkbox]')[1].click()");
    await clickButton("再答一次", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog] textarea')?.value === ''"), "再答一次清空输入框");
    assert.doesNotMatch(await evaluate(cdp, "document.querySelector('[role=dialog]').innerText"), /除了这个做法还有别的方案吗|重答自检/);
    assert.match(await evaluate(cdp, "document.querySelector('[role=dialog]').innerText"), /这次先练.*同一套维度/s);
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]').textContent").then(text => text.includes(substantive)), false);
    await setDialogTextarea("标准方案需要两天，精简方案一天就够。为了赶上周五验收，我建议先交精简版。");
    await clickButton("对照原回答", "document.querySelector('[role=dialog]')");
    await wait(() => visible("查看上次重答"), "第二版提交后再展示上次回答");
    await evaluate(cdp, "document.querySelector('[role=dialog] details summary').click()");
    assert.ok((await evaluate(cdp, "document.querySelector('[role=dialog] details[open]').innerText")).includes(substantive));
    await evaluate(cdp, "document.querySelectorAll('[role=dialog] input[type=checkbox]')[1].click()");
    await evaluate(cdp, "document.querySelectorAll('[role=dialog] input[type=checkbox]')[0].click()");
    await wait(async () => await visible("这次新勾选") && await visible("两次都勾选"), "能分清自检的新增项和保留项");

    // Escape 关闭并恢复焦点到「重答第 2 轮」按钮
    await key("Escape", "Escape", 27);
    await wait(() => evaluate(cdp, "!document.querySelector('[role=dialog]')"), "Escape 关闭弹窗");
    await wait(() => evaluate(cdp, "document.activeElement?.textContent?.trim() === '重答第 2 轮'"), "关闭后焦点恢复至触发按钮");

    // 逐轮复盘点击「脱稿重答」打开第 1 轮，关闭后原改写草稿与原综合分不变
    await clickButton("脱稿重答", "document.getElementById('report-rounds')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]')?.innerText.includes('重答第 1 轮')"), "逐轮打开第 1 轮重答");
    assert.match(await evaluate(cdp, "document.querySelector('[role=dialog]').innerText"), /怎么安排交付？/);
    await key("Escape", "Escape", 27);
    await wait(() => evaluate(cdp, "!document.querySelector('[role=dialog]')"), "Escape 关闭逐轮重答");
    assert.equal(await evaluate(cdp, "document.querySelector('#report-rounds textarea').value"), rewriteDraft, "重答不得改动原有改写草稿");
    assert.equal(await visible("68.0"), true, "原报告综合分不变");

    // 整个重答流程零新增网络请求、零存储写入
    await sleep(300);
    assert.deepEqual(state.requests, requestsBefore, "重答全流程额外业务请求必须为 0");
    const storageAfter = await evaluate(cdp, "({ local: JSON.stringify(localStorage), session: JSON.stringify(sessionStorage) })");
    assert.deepEqual(storageAfter, storageBefore, "重答全流程禁止写入任何本地存储");

    // 先核对重答期间零请求，再允许一次手动导出。比较 Chrome 实际写出的文件。
    const directory = join(temporary, "after-retry");
    mkdirSync(directory);
    await cdp.send("Browser.setDownloadBehavior", { behavior: "allow", downloadPath: directory }, null);
    const payload = structuredClone(data.report);
    delete payload.releaseId;
    delete payload.snapshotId;
    payload.export = { deidentified: true, exportedAt: "2026-12-10T09:05:00Z", excludes: ["snapshotId", "releaseId"] };
    state.exportPayload = payload;
    await clickButton("下载脱敏报告");
    const file = join(directory, "职业情境练习报告-2026-12-10.json");
    await wait(() => existsSync(file), "重答后下载当前脱敏报告");
    const saved = readFileSync(file, "utf8");
    assert.deepEqual(JSON.parse(saved), payload);
    assert.ok(!saved.includes(substantive) && !saved.includes(rewriteDraft), "脱敏副本不能混入重答或改写草稿");
    assert.deepEqual(state.requests.slice(requestsBefore.length), [`GET /api/v1/sessions/${data.session.sessionId}/report/export`]);
    assert.equal(await evaluate(cdp, "document.querySelector('#report-rounds textarea').value"), rewriteDraft);
  });

  await t.test("跨轮弱项（第 1、2 轮）：首屏分别提供两轮重答入口且互不串题", async () => {
    const data = makeM1Data(({ report }) => {
      report.criteria[1].evidence.push(...report.criteria[0].evidence);
    });
    await loadReport(data);
    const conclusion = await evaluate(cdp, "document.querySelector('section[aria-labelledby=report-conclusion]').innerText");
    assert.match(conclusion, /涉及多轮.*重答第 1 轮.*重答第 2 轮/s);
    const requestsBefore = [...state.requests];

    await clickButton("重答第 1 轮", "document.querySelector('section[aria-labelledby=report-conclusion]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]')?.innerText.includes('怎么安排交付？')"), "第 1 轮原题");
    await key("Escape", "Escape", 27);
    await wait(() => evaluate(cdp, "!document.querySelector('[role=dialog]')"), "关闭第 1 轮");

    await clickButton("重答第 2 轮", "document.querySelector('section[aria-labelledby=report-conclusion]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]')?.innerText.includes('工期受什么影响？')"), "第 2 轮原题");
    await key("Escape", "Escape", 27);
    await wait(() => evaluate(cdp, "!document.querySelector('[role=dialog]')"), "关闭第 2 轮");
    assert.match(conclusion, /当时对方问.*怎么安排交付？.*周四交付.*当时对方问.*工期受什么影响？.*先评估成本/s);
    for (const n of [2, 1, 1]) {
      await clickButton("改写第 " + n + " 轮", "document.querySelector('section[aria-labelledby=report-conclusion]')");
      await wait(() => evaluate(cdp, "document.activeElement === document.querySelector('#report-rounds textarea')"), "直达第 " + n + " 轮新稿并聚焦");
      const round = await evaluate(cdp, "document.getElementById('report-rounds').innerText");
      assert.ok(round.includes(n === 1 ? "怎么安排交付？" : "工期受什么影响？"));
      assert.match(round, /本轮改写目标 · D4.2.*只改写上方本轮原话.*相同标准比较/s);
    }
    assert.deepEqual(state.requests, requestsBefore);
  });

  for (const [label, mutate, expectKeepable] of [
    ["错引码点偏移", ({ report }) => { report.criteria[1].evidence[0].startCp = 1; }, true],
    ["受控模式", ({ session }) => { session.controlledMode = true; }, true],
    ["缺少 controlledMode 属性", ({ session }) => { delete session.controlledMode; }, true],
    ["后测 T4 施测记录", ({ session }) => { session.timepoint = "T4"; }, true],
  ]) {
    await t.test(`${label}：拒绝开放该重答入口与听者判断，保留主报告与可核验表现`, async () => {
      const data = makeM1Data(mutate);
      await loadReport(data);
      const conclusion = await evaluate(cdp, "document.querySelector('section[aria-labelledby=report-conclusion]').innerText");
      assert.doesNotMatch(conclusion, /重答第|改写第|从对方的角度想/);
      assert.equal(conclusion.includes("值得保留"), expectKeepable);
      if (label === "错引码点偏移") {
        assert.match(conclusion, /评语待核对/);
        assert.doesNotMatch(conclusion, /先评估成本/);
      }
      if (label !== "错引码点偏移") {
        assert.equal(await evaluate(cdp, "document.getElementById('report-rounds').innerText.includes('脱稿重答')"), false);
      }
      assert.equal(await visible("68.0"), true);
    });
  }

  await t.test("换账号隔离：账号 A 输入重答草稿后切换至账号 B，不自动重开且无任何草稿残留", async () => {
    const data = makeM1Data();
    await loadReport(data, principalA);
    await clickButton("重答第 2 轮", "document.querySelector('section[aria-labelledby=report-conclusion]')");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=dialog] textarea'))"), "账号 A 打开重答");
    await setDialogTextarea("账号A专属敏感草稿内容");
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog] textarea').value"), "账号A专属敏感草稿内容");

    // 切换至账号 B 重新访问同一报告页
    state.principal = principalB;
    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(data.session.sessionId)}` });
    await wait(() => visible(data.report.summary), "账号 B 加载报告");
    await wait(() => evaluate(cdp, "document.querySelector('section[aria-labelledby=report-conclusion]').innerText.includes('重答第 2 轮')"), "账号 B 报告就绪");
    assert.equal(await evaluate(cdp, "Boolean(document.querySelector('[role=dialog]'))"), false, "切换账号后不自动打开旧弹窗");
    assert.equal(await visible("账号A专属敏感草稿内容"), false, "页面不得残留账号 A 草稿");

    await clickButton("重答第 2 轮", "document.querySelector('section[aria-labelledby=report-conclusion]')");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=dialog] textarea'))"), "账号 B 打开全新重答");
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog] textarea').value"), "", "账号 B 打开后草稿为空");
    await key("Escape", "Escape", 27);
    await wait(() => evaluate(cdp, "!document.querySelector('[role=dialog]')"), "关闭弹窗");
  });

  assert.deepEqual(errors.map(String), []);
});

test("真实 Chrome / React：M2 报告页换题复练目标核对、精准放行、失败隔离与账号场次切换", { timeout: 90000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "report");
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));
  await cdp.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });

  const notesPath = "/api/v1/me/practice-notes";
  const secretDraft = "M2-PRIVATE-DRAFT-MUST-NOT-LEAK";
  const principalA = {
    id: "cccc1111-1111-4111-8111-111111111111", kind: "account", handle: "synthetic-m2-a",
    state: "active", statusUrl: "/api/v1/me", consents: [],
    retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
    deletion: { requested: false, state: null, requestedAt: null },
  };
  const principalB = { ...principalA, id: "dddd2222-2222-4222-8222-222222222222", handle: "synthetic-m2-b" };
  const guestPrincipal = { ...principalA, id: "eeee3333-3333-4333-8333-333333333333", kind: "guest", handle: "synthetic-m2-guest" };

  function makeGoalReport(sid, scenarioStableKey, mutate = () => {}) {
    const rid = `rid-${sid}`;
    const rel = `rel-${scenarioStableKey}`;
    const confirmedAt = "2026-12-12T10:00:00Z";
    const t1Text = "我会在周四前发验证清单，卡住两小时后向项目经理升级。";
    const turn = {
      turnId: `turn-${sid}-1`, ordinal: 1, state: "COMPLETE", modality: "text", roleMode: "model", phaseCode: "next_update",
      question: { text: "如何确保后续推进闭环？" },
      actorSource: "mock",
      roleReply: { text: "好的，请按约同步。", source: "role_model" },
      studentAnswer: { utteranceId: `utt-${sid}-1`, confirmedAt, text: t1Text, source: "typed", segments: [{ segmentId: "s1", text: t1Text }] },
      createdAt: "2026-12-12T09:58:00Z",
    };
    const session = {
      schemaVersion: "1.0.0", sessionId: sid, principalKind: "account", scenarioStableKey,
      scenarioTitle: `换题复练任务 ${scenarioStableKey.toUpperCase()}`, releaseId: rel,
      state: "REPORT_READY", revision: 5, modality: "text", phaseCode: "next_update", quality: "complete",
      controlledMode: false, studyArm: null, timepoint: null, formId: null,
      allowedActions: ["view_report", "export_report"], recentTurns: [turn],
      report: { available: true, quality: "complete", reportId: rid },
      createdAt: "2026-12-12T09:55:00Z", updatedAt: confirmedAt,
    };
    const detail = {
      turnId: turn.turnId, sessionId: sid, ordinal: 1, state: "COMPLETE", modality: "text", roleMode: "model", phaseCode: "next_update",
      question: { text: turn.question.text, source: "model" },
      utterances: [{
        ...turn.studentAnswer, role: "student", confirmed: true, createdAt: confirmedAt,
        segments: [{ segmentId: "s1", text: t1Text, startCp: 0, endCp: [...t1Text].length }],
      }],
      asrDraft: null, failure: null, allowedActions: [], revision: 5,
      statusUrl: `/api/v1/sessions/${sid}/turns/${turn.turnId}`, createdAt: turn.createdAt, updatedAt: confirmedAt,
    };
    // 全 4 级无弱项报告：验证 renderGoal 与是否有可练弱项无关
    const report = {
      schemaVersion: "1.0.0", reportId: rid, sessionId: sid, scenarioStableKey,
      scenarioTitle: session.scenarioTitle, releaseId: rel, state: "REPORT_READY", quality: "complete",
      overallScore: 86.0, overallScoreDisplay: "86.0", summary: `M2 合成报告 ${sid}`,
      notice: "本报告仅描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。",
      dimensions: [
        { code: "D6", name: "风险与闭环", status: "observed", score: 86.0, weight: 1, criteria: ["D6.3"], observedCriteria: 1 },
      ],
      criteria: [
        {
          code: "D6.3", status: "observed", level: 4,
          evidence: [{ utteranceId: turn.studentAnswer.utteranceId, segmentId: "s1", quote: "周四前发验证清单", startCp: 3, endCp: 11 }],
          finding: "约定了验证方式与升级路径。", action: "继续保持闭环意识。", example: "周四 16 点前同步验收结果。",
        },
      ],
      coverage: { completedTurns: 1, maxCompletedTurns: 8, boundCriteria: 1, observedCriteria: 1, notObservedCriteria: 0, notApplicableCriteria: 0 },
      comparisonKey: { providerProfileId: "plan", scorerPolicyVersion: "1.0.0", scriptFallbackUsed: false },
      generatedBy: { judgeProvider: "chatgpt-plan", judgeModelId: "m2-review-demo", providerProfileId: "plan" },
      generatedAt: confirmedAt,
    };
    mutate({ session, report, detail });
    return { session, report, detail };
  }

  let state;
  const fulfill = (requestId, body, code = 200) => cdp.send("Fetch.fulfillRequest", {
    requestId, responseCode: code,
    responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
    body: Buffer.from(JSON.stringify(body)).toString("base64"),
  });

  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    assert.ok(!decodeURIComponent(request.url).includes(secretDraft), "计划草稿不能出现在请求地址中");
    if (url.origin !== origin) {
      errors.push(`拒绝外部请求：${url.origin}`);
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    if (!url.pathname.startsWith("/api/")) {
      assert.ok(["GET", "HEAD"].includes(request.method));
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    assert.equal(request.method, "GET", `目标核对严禁任何写请求或自动完成计划，收到：${request.method} ${url.pathname}`);
    assert.equal(request.postData, undefined, "目标核对不得发送正文");
    state.requests.push(url.pathname);
    if (url.pathname === "/api/v1/me") return fulfill(requestId, state.principal);
    if (url.pathname === progressPath) {
      return fulfill(requestId, { baseline: null, series: [], incomparable: [], recommendations: [], notice: "" });
    }
    if (url.pathname === notesPath) {
      assert.equal(state.allowNotes, true, "未主动点击核对前禁止读取 /me/practice-notes");
      const headers = new Headers(request.headers);
      assert.equal(headers.get("X-Expected-Principal"), state.principal.id, "只允许携带当前合成账号标识读取计划列表");
      if (state.failNotesOnce) {
        state.failNotesOnce = false;
        return fulfill(requestId, { code: "SERVICE_UNAVAILABLE", message: "合成计划服务暂不可用。", requestId: "m2-notes-503", retryable: true }, 503);
      }
      return fulfill(requestId, { items: state.notes });
    }
    if (url.pathname === `/api/v1/sessions/${state.data.session.sessionId}/report`) return fulfill(requestId, state.data.report);
    if (url.pathname === `/api/v1/sessions/${state.data.session.sessionId}`) return fulfill(requestId, state.data.session);
    if (url.pathname === state.data.detail.statusUrl) return fulfill(requestId, state.data.detail);
    if (state.other && url.pathname.startsWith("/api/v1/sessions/original")) {
      assert.equal(new Headers(request.headers).get("X-Expected-Principal"), state.principal.id);
      if (url.pathname === "/api/v1/sessions/original") return fulfill(requestId, state.other.session);
      if (url.pathname === "/api/v1/sessions/original/report") return fulfill(requestId, state.other.report);
      if (url.pathname === "/api/v1/sessions/original/turns/original-turn-2") return fulfill(requestId, state.other.details[1]);
    }
    assert.fail(`拒绝未知请求或跨场全文拉取：${url.pathname}`);
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  async function clickLabel(label) {
    const expr = buttonExpression(label);
    await wait(() => evaluate(cdp, `Boolean((${expr}) && !(${expr}).disabled && (${expr}).getClientRects().length)`), label);
    const point = await evaluate(cdp, `(() => {
      const node = ${expr};
      node.scrollIntoView({ block: 'center' });
      const box = node.getBoundingClientRect();
      return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    })()`);
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", clickCount: 1, ...point });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", clickCount: 1, ...point });
  }

  async function openReport(data, { principal = principalA, notes = [], failNotesOnce = false } = {}) {
    state = { data, principal, notes, allowNotes: false, failNotesOnce, requests: [] };
    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(data.session.sessionId)}` });
    await wait(() => visible(data.report.summary), "加载 M2 报告页");
    await wait(async () => !(await evaluate(cdp, "document.body.innerText.includes('正在加载作答原文…')")), "原文校验完成");
    await sleep(300);
  }

  await t.test("本页核对目标再展开原话，换题自评不重新读取，Escape 逐层收起", async () => {
    const { original, later, note } = behaviorFixture();
    const data = makeGoalReport("later", "p04");
    Object.assign(data.session, later.session);
    Object.assign(data.detail, later.details[0], { statusUrl: "/api/v1/sessions/later/turns/later-turn-1" });
    Object.assign(data.report, {
      reportId: later.report.reportId, releaseId: later.report.releaseId,
      generatedAt: later.report.generatedAt, scenarioTitle: later.report.scenarioTitle,
    });
    data.report.criteria[0].evidence = later.report.criteria[0].evidence;
    await openReport(data, { notes: [note] });
    state.allowNotes = true;
    await clickLabel("核对本次复练目标");
    await wait(() => visible("对照换题原话 · P04"), "报告页显示本次匹配目标");
    assert.equal(state.requests.some(path => path.includes("/original")), false);
    state.other = original;
    await clickLabel("对照换题原话 · P04");
    await wait(() => visible("我稍后跟进"), "原题按第二轮精准定位");
    assert.equal(await visible("未选中的第一轮"), false);
    const before = [...state.requests];
    await evaluate(cdp, `(() => {
      const choice = document.querySelectorAll("fieldset select")[1];
      choice.focus();
      choice.value = "later";
      choice.dispatchEvent(new Event("change", { bubbles: true }));
    })()`);
    await wait(() => visible("把这个做法带回原题 C01 第 2 轮"), "自评有具体重答建议");
    assert.deepEqual(state.requests, before);
    assert.equal(await evaluate(cdp, "document.body.innerHTML.includes('private-local-draft')"), false);
    for (const label of ["对照换题原话 · P04", "核对本次复练目标"]) {
      await cdp.send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
      await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
      await wait(() => evaluate(cdp, `document.activeElement?.textContent.trim() === ${JSON.stringify(label)}`), label);
      assert.equal(await visible("我稍后跟进"), false);
    }
  });

  await t.test("默认零计划请求；主动点击精准放行，命中 C01→P04 D6.3 且排除同题/保留卷/他场，草稿零泄露，Escape 归还焦点", async () => {
    const data = makeGoalReport("m2-p04-session", "p04");
    const notes = [
      {
        sessionId: "m2-origin-c01", utteranceId: "answer-05", criterionCode: "D6.3", scenarioStableKey: "c01",
        planned: true, draft: secretDraft,
        comparisonSessionId: "m2-p04-session", comparisonScenarioKey: "p04",
        createdAt: "2026-12-01T08:00:00Z", updatedAt: "2026-12-01T08:00:00Z", expiresAt: "2099-01-01T00:00:00Z",
      },
      // 对照：同题不配对、保留卷目标不配对、计划前/其他场次不配对
      {
        sessionId: "m2-same-p04", utteranceId: "answer-02", criterionCode: "D1.1", scenarioStableKey: "p04",
        planned: true, draft: secretDraft,
        comparisonSessionId: "m2-p04-session", comparisonScenarioKey: "p04",
        createdAt: "2026-12-01T08:00:00Z", updatedAt: "2026-12-01T08:00:00Z", expiresAt: "2099-01-01T00:00:00Z",
      },
      {
        sessionId: "m2-reserved-target", utteranceId: "answer-03", criterionCode: "D4.2", scenarioStableKey: "p02",
        planned: true, draft: secretDraft,
        comparisonSessionId: "m2-p04-session", comparisonScenarioKey: "c01",
        createdAt: "2026-12-01T08:00:00Z", updatedAt: "2026-12-01T08:00:00Z", expiresAt: "2099-01-01T00:00:00Z",
      },
      {
        sessionId: "m2-other-session", utteranceId: "answer-04", criterionCode: "D2.2", scenarioStableKey: "c02",
        planned: true, draft: secretDraft,
        comparisonSessionId: "earlier-session-before-plan", comparisonScenarioKey: "p04",
        createdAt: "2026-12-01T08:00:00Z", updatedAt: "2026-12-01T08:00:00Z", expiresAt: "2099-01-01T00:00:00Z",
      },
    ];
    await openReport(data, { notes });
    assert.equal(await visible("核对本次复练目标"), true);
    assert.equal(await visible("口述练习"), false, "未打开重答弹窗时不显示口述练习");
    assert.equal(state.requests.filter((p) => p === notesPath).length, 0, "报告页默认不得新增计划请求");

    state.allowNotes = true;
    await clickLabel("核对本次复练目标");
    await wait(() => visible("去训练中心对照换题原话"), "展示命中的 C01→P04 D6.3 复练目标");
    assert.equal(await visible("对照换题原话 · P04"), true, "只在命中计划后显示本页原话对照入口");
    assert.equal(state.requests.filter((p) => p === notesPath).length, 1);
    assert.equal(await visible("原题 C01 第 5 轮 · 本次换题 P04"), true);
    assert.equal(await visible("核对不会自动将计划标为已完成"), true);
    assert.equal(await visible("D1.1"), false, "同题记录不得匹配");
    assert.equal(await visible("D4.2"), false, "保留卷目标不得匹配");
    assert.equal(await visible("D2.2"), false, "其他场次不得匹配");
    const leak = await evaluate(cdp, `({
      html: document.documentElement.innerHTML.includes(${JSON.stringify(secretDraft)}),
      url: location.href.includes(${JSON.stringify(secretDraft)}),
      local: JSON.stringify(localStorage).includes(${JSON.stringify(secretDraft)}),
      session: JSON.stringify(sessionStorage).includes(${JSON.stringify(secretDraft)}),
    })`);
    assert.deepEqual(leak, { html: false, url: false, local: false, session: false }, "草稿正文严禁泄露");
    await sleep(300);
    assert.equal(state.requests.filter((p) => p === notesPath).length, 1, "不自动轮询或拉取另一场全文");

    // Escape 收起并把焦点归还触发按钮
    await cdp.send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    await wait(() => evaluate(cdp, "document.activeElement?.textContent?.trim() === '核对本次复练目标'"), "Escape 归还焦点");
    assert.equal(await visible("去训练中心对照换题原话"), false);
  });

  await t.test("未匹配目标给出中性说明；读取失败仅影响本区且可手动重试恢复", async () => {
    const data = makeGoalReport("m2-unmatched", "p04");
    await openReport(data, { notes: [], failNotesOnce: true });
    state.allowNotes = true;
    await clickLabel("核对本次复练目标");
    await wait(() => visible("暂时无法读取本机复练目标"), "失败提示仅影响本区");
    assert.equal(await visible(data.report.summary), true, "读取失败不影响主报告");
    assert.equal(await visible("86.0"), true);
    await sleep(300);
    assert.equal(state.requests.filter((p) => p === notesPath).length, 1, "失败后不自动重试");

    await clickLabel("重试");
    await wait(() => visible("本次练习暂无对应的有效复练目标"), "手动重试后展示未匹配说明");
    assert.equal(state.requests.filter((p) => p === notesPath).length, 2);
  });

  await t.test("受控记录、T4 与访客账号隐藏目标核对，账号/场次切换卸载旧目标且零自动请求", async () => {
    for (const [id, label, opts, mutate] of [
      ["controlled", "受控记录", {}, ({ session }) => { session.controlledMode = true; }],
      ["t4", "T4 后测", {}, ({ session }) => { session.timepoint = "T4"; }],
      ["guest", "访客账号", { principal: guestPrincipal }, () => {}],
    ]) {
      const data = makeGoalReport(`m2-hide-${id}`, "p04", mutate);
      await openReport(data, opts);
      assert.equal(await visible("核对本次复练目标"), false, `${label}不得显示目标核对入口`);
      assert.equal(state.requests.filter((p) => p === notesPath).length, 0);
    }

    // 账号与场次切换后旧目标立即卸载
    const first = makeGoalReport("m2-switch-1", "p04");
    const second = makeGoalReport("m2-switch-2", "p05");
    const matching = [{
      sessionId: "m2-origin-c01", utteranceId: "answer-05", criterionCode: "D6.3", scenarioStableKey: "c01",
      planned: true, draft: secretDraft, comparisonSessionId: "m2-switch-1", comparisonScenarioKey: "p04",
      createdAt: "2026-12-01T08:00:00Z", updatedAt: "2026-12-01T08:00:00Z", expiresAt: "2099-01-01T00:00:00Z",
    }];
    await openReport(first, { principal: principalA, notes: matching });
    state.allowNotes = true;
    await clickLabel("核对本次复练目标");
    await wait(() => visible("去训练中心对照换题原话"), "账号 A 展开第 1 场目标");

    await openReport(second, { principal: principalB, notes: matching });
    assert.equal(await visible("去训练中心对照换题原话"), false, "切换账号与场次后旧目标必须卸载");
    assert.equal(await visible("核对本次复练目标"), true);
    assert.equal(state.requests.filter((p) => p === notesPath).length, 0, "切换后不得自动拉取计划");
  });

  assert.deepEqual(errors.map(String), []);
});
