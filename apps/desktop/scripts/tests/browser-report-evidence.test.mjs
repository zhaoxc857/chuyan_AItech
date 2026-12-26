import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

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
    ["chatgpt-plan", "ChatGPT 订阅", "套餐额度", "我会请项目经理按三条用例验收。", "请项目经理按三条用例验收",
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
    assert.equal(await contains("新稿中的证据不足"), !evidence);
    if (evidence) {
      assert.equal(await evaluate(cdp, `${original}.getBoundingClientRect().right <= ${updated}.getBoundingClientRect().left`), true);
      await evaluate(cdp, `${updated}.querySelector('summary').click()`);
      assert.equal(await evaluate(cdp, `${updated}.querySelector('details[open] mark')?.innerText`), evidence);
      assert.equal(await evaluate(cdp, `${updated}.querySelector('details[open] p')?.textContent`), draft);
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
      await evaluate(cdp, `document.documentElement.dataset.theme = "dark"`);
      await wait(() => evaluate(cdp, `${original}.getBoundingClientRect().bottom <= ${updated}.getBoundingClientRect().top`), "窄屏上下对照");
      assert.equal(await evaluate(cdp, `getComputedStyle(document.documentElement).colorScheme`), "dark");
      assert.equal(await evaluate(cdp, `${box}.scrollWidth <= ${box}.clientWidth && ${box}.getBoundingClientRect().right <= innerWidth`), true);
      await evaluate(cdp, `document.documentElement.dataset.theme = "light"`);
      await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
    } else {
      assert.equal(await evaluate(cdp, `${updated}.querySelectorAll('mark, blockquote').length`), 0);
      assert.equal(await contains("请项目经理按三条用例验收"), false, "不得残留上一稿的复评引文");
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
  await cdp.send("Page.navigate", { url });
  await wait(() => evaluate(cdp, "!!" + area), "直达已核对的原话和指标");
  await evaluate(cdp, area + ".focus()");
  await cdp.send("Input.insertText", { text: draft });
  await press("本机草稿与复练");
  await press("加入明日复练");
  await wait(() => evaluate(cdp, textExpression("移出复练计划")), "目标独立保存");
  assert.deepEqual(writes.map(i => i.draft), [null]);
  await press("保存到本机");
  await wait(() => evaluate(cdp, textExpression("预览并恢复")), "已保存新稿");
  await press("第 1 轮");
  await press("第 3 轮");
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
