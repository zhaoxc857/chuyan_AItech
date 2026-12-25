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
      ? `?sessionId=${encodeURIComponent(state.data.session.sessionId)}` : "",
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
  const controlsCount = () => evaluate(cdp, "document.querySelectorAll('main button[aria-controls]').length");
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
      const node = [...card.querySelectorAll('p')].find(item => item.textContent.trim() === '证据 ' + (index + 1) + ' · 已确认作答').parentElement;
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
  async function begin(data = makeData(), failTurnOnce = false) {
    state = { data, requests: [], pending: null, failTurnOnce };
    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(data.session.sessionId)}` });
    await wait(() => state.pending !== null && visible(data.report.summary), "生产报告正文先就绪，原文仍在请求中");
    await wait(() => count(progressPath) === 1, "加载当前会话的专项推荐");
    await wait(async () => (await primaryEntries()).every((item) => item.status === "正在加载作答原文…"), "所有合成证据展示原文加载态");
    assert.equal(await visible("模拟评分，仅供演示"), true);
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
    const targets = await evaluate(cdp, `[...document.querySelectorAll('main button[aria-controls]')].map(button => {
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
  for (const identity of ["role", "unconfirmed", "missing"]) {
    const label = { role: "非学生角色即使已确认", unconfirmed: "学生明确未确认且无确认时间", missing: "学生缺少确认标记及确认时间" }[identity];
    await t.test(`${label}：保留短引，拒绝定位且其他证据仍可用`, async () => {
      const data = makeData();
      if (identity === "role") {
        data.source.role = "role";
        assert.equal(data.source.confirmed, true, "非学生用例不能同时因未确认而失败");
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
