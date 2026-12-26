import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

const SYNTHETIC_DEVICE_SCRIPT = `(() => {
  const origDateNow = Date.now.bind(Date);
  const origCreateObjectURL = URL.createObjectURL.bind(URL);
  const origRevokeObjectURL = URL.revokeObjectURL.bind(URL);

  const harness = {
    mode: "immediate", // "immediate" | "pending" | "reject"
    rejectName: "NotAllowedError",
    getUserMediaCalls: 0,
    streams: [],
    pending: [],
    createdUrls: [],
    revokedUrls: [],
    audioCtxClosed: 0,
    playCalls: 0,
    pauseCalls: 0,
    lastProcessor: null,
    clockOffsetMs: 0,
    hidden: false,
    makeStream() {
      const tracks = [0, 1].map((idx) => ({
        id: "synthetic-track-" + harness.streams.length + "-" + idx,
        kind: "audio",
        readyState: "live",
        stopCount: 0,
        stop() {
          this.stopCount += 1;
          this.readyState = "ended";
        },
      }));
      const stream = {
        tracks,
        getTracks() { return this.tracks; },
        getAudioTracks() { return this.tracks; },
      };
      harness.streams.push(stream);
      return stream;
    },
    activeTracks() {
      let count = 0;
      for (const s of harness.streams) {
        for (const tr of s.tracks) {
          if (tr.readyState === "live") count += 1;
        }
      }
      return count;
    },
    liveUrls() {
      const revoked = new Set(harness.revokedUrls);
      return harness.createdUrls.filter((u) => !revoked.has(u));
    },
    emitPcm(seconds = 0.5) {
      if (!harness.lastProcessor || typeof harness.lastProcessor.onaudioprocess !== "function") {
        throw new Error("no active ScriptProcessorNode");
      }
      const len = Math.max(4096, Math.round(16000 * seconds));
      const data = new Float32Array(len);
      for (let i = 0; i < len; i += 1) data[i] = Math.sin(i / 20) * 0.25;
      harness.lastProcessor.onaudioprocess({
        inputBuffer: { getChannelData: () => data },
      });
    },
    resolvePending() {
      const item = harness.pending.shift();
      if (!item) throw new Error("no pending getUserMedia");
      item.resolve(harness.makeStream());
    },
    setHidden(flag) {
      harness.hidden = !!flag;
      document.dispatchEvent(new Event("visibilitychange"));
    },
    advanceMs(ms) {
      harness.clockOffsetMs += ms;
    },
  };

  Date.now = () => origDateNow() + harness.clockOffsetMs;

  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    get() { return harness.hidden ? "hidden" : "visible"; },
  });

  URL.createObjectURL = (blob) => {
    const url = origCreateObjectURL(blob);
    harness.createdUrls.push(url);
    return url;
  };
  URL.revokeObjectURL = (url) => {
    harness.revokedUrls.push(url);
    return origRevokeObjectURL(url);
  };

  HTMLMediaElement.prototype.play = function () {
    harness.playCalls += 1;
    this.dispatchEvent(new Event("play"));
    return Promise.resolve();
  };
  HTMLMediaElement.prototype.pause = function () {
    harness.pauseCalls += 1;
    this.dispatchEvent(new Event("pause"));
  };

  class SyntheticAudioContext {
    constructor() {
      this.sampleRate = 16000;
      this.state = "running";
      this.destination = {};
    }
    resume() {
      this.state = "running";
      return Promise.resolve();
    }
    createMediaStreamSource() {
      return { connect() {}, disconnect() {} };
    }
    createScriptProcessor() {
      const node = {
        onaudioprocess: null,
        connect() {},
        disconnect() {},
      };
      harness.lastProcessor = node;
      return node;
    }
    close() {
      this.state = "closed";
      harness.audioCtxClosed += 1;
      return Promise.resolve();
    }
  }
  window.AudioContext = SyntheticAudioContext;
  window.webkitAudioContext = SyntheticAudioContext;

  const mediaDevices = {
    getUserMedia() {
      harness.getUserMediaCalls += 1;
      if (harness.mode === "reject") {
        return Promise.reject(new DOMException("合成麦克风权限被拒绝", harness.rejectName));
      }
      if (harness.mode === "pending") {
        return new Promise((resolve, reject) => {
          harness.pending.push({ resolve, reject });
        });
      }
      return Promise.resolve(harness.makeStream());
    },
  };
  Object.defineProperty(navigator, "mediaDevices", {
    configurable: true,
    value: mediaDevices,
  });

  window.__VOICE_HARNESS__ = harness;
})();`;

function makeReportData() {
  const sid = "m3-voice-session-01";
  const rid = "m3-voice-report-01";
  const rel = "rel-c01-m3";
  const confirmedAt = "2026-12-15T09:00:00Z";
  const t1Text = "我来协调。\n📆周四交付。";
  const t2Text = "先评估成本，再确定工期。";
  const t1 = {
    turnId: "m3-t1", ordinal: 1, state: "COMPLETE", modality: "text", roleMode: "model", phaseCode: "impact_ack",
    question: { text: "怎么安排交付？" },
    actorSource: "mock",
    roleReply: { text: "请补充备选安排。", source: "role_model" },
    studentAnswer: { utteranceId: "m3-a1", confirmedAt, text: t1Text, source: "typed", segments: [{ segmentId: "s1", text: t1Text }] },
    createdAt: "2026-12-15T08:55:00Z",
  };
  const t2 = {
    turnId: "m3-t2", ordinal: 2, state: "COMPLETE", modality: "text", roleMode: "model", phaseCode: "options_compare",
    question: { text: "工期受什么影响？" },
    actorSource: "mock",
    roleReply: { text: "请比较不同方案的取舍。", source: "role_model" },
    studentAnswer: { utteranceId: "m3-a2", confirmedAt, text: t2Text, source: "typed", segments: [{ segmentId: "s1", text: t2Text }] },
    createdAt: "2026-12-15T08:57:00Z",
  };
  const session = {
    schemaVersion: "1.0.0", sessionId: sid, principalKind: "account", scenarioStableKey: "c01",
    scenarioTitle: "向客户解释项目延期", releaseId: rel, state: "REPORT_READY", revision: 6,
    modality: "text", phaseCode: "options_compare", quality: "complete",
    controlledMode: false, studyArm: null, timepoint: null, formId: null,
    allowedActions: ["view_report", "export_report"], recentTurns: [t2, t1],
    report: { available: true, quality: "complete", reportId: rid },
    createdAt: "2026-12-15T08:54:00Z", updatedAt: confirmedAt,
  };
  const makeDetail = (turn) => ({
    turnId: turn.turnId, sessionId: sid, ordinal: turn.ordinal, state: "COMPLETE",
    modality: "text", roleMode: "model", phaseCode: turn.phaseCode,
    question: { text: turn.question.text, source: "model" },
    utterances: [{
      ...turn.studentAnswer, role: "student", confirmed: true, createdAt: confirmedAt,
      segments: [{ segmentId: "s1", text: turn.studentAnswer.text, startCp: 0, endCp: [...turn.studentAnswer.text].length }],
    }],
    asrDraft: null, failure: null, allowedActions: [], revision: 6,
    statusUrl: `/api/v1/sessions/${sid}/turns/${turn.turnId}`, createdAt: turn.createdAt, updatedAt: confirmedAt,
  });
  const report = {
    schemaVersion: "1.0.0", reportId: rid, sessionId: sid, scenarioStableKey: "c01",
    scenarioTitle: "向客户解释项目延期", releaseId: rel, state: "REPORT_READY", quality: "complete",
    overallScore: 68.0, overallScoreDisplay: "68.0", summary: "M3 口述合成报告",
    notice: "本报告仅描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。",
    dimensions: [
      { code: "D1", name: "表达结构", status: "observed", score: 85.0, weight: 0.5, criteria: ["D1.1"], observedCriteria: 1 },
      { code: "D4", name: "方案解决", status: "observed", score: 50.0, weight: 0.5, criteria: ["D4.2"], observedCriteria: 1 },
    ],
    criteria: [
      {
        code: "D1.1", status: "observed", level: 4,
        evidence: [{ utteranceId: "m3-a1", segmentId: "s1", quote: "周四交付", startCp: [..."我来协调。\n📆"].length, endCp: [..."我来协调。\n📆周四交付"].length }],
        finding: "先给结论。", action: "保持清晰结论。", example: "周四交付核心流程。",
      },
      {
        code: "D4.2", status: "observed", level: 3,
        evidence: [{ utteranceId: "m3-a2", segmentId: "s1", quote: "先评估成本", startCp: 0, endCp: [..."先评估成本"].length }],
        finding: "方案对比维度不足。", action: "补齐备选方案与取舍依据。", example: "对比方案 A 与方案 B。",
      },
    ],
    coverage: { completedTurns: 2, maxCompletedTurns: 8, boundCriteria: 2, observedCriteria: 2, notObservedCriteria: 0, notApplicableCriteria: 0 },
    comparisonKey: { providerProfileId: "plan", scorerPolicyVersion: "1.0.0", scriptFallbackUsed: false },
    generatedBy: { judgeProvider: "chatgpt-plan", judgeModelId: "m3-review-demo", providerProfileId: "plan" },
    generatedAt: confirmedAt,
  };
  return { session, report, details: [makeDetail(t2), makeDetail(t1)] };
}

test("真实 Chrome / React：M3 重答内本机口述全生命周期、迟到授权、三轮清理、360px 与零外发", { timeout: 90000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "report");
  await cdp.send("Page.addScriptToEvaluateOnNewDocument", { source: SYNTHETIC_DEVICE_SCRIPT });
  await cdp.send("Emulation.setEmulatedMedia", { features: [{ name: "prefers-reduced-motion", value: "reduce" }] });

  const data = makeReportData();
  const requests = [];
  const fulfill = (requestId, body) => cdp.send("Fetch.fulfillRequest", {
    requestId, responseCode: 200,
    responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
    body: Buffer.from(JSON.stringify(body)).toString("base64"),
  });

  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    assert.doesNotMatch(decodeURIComponent(request.url), /文字草稿保留验证|三轮口述往返后的文字草稿|blob:|data:audio/i,
      "请求地址不得包含文字草稿或录音地址");
    if (url.origin !== origin) {
      errors.push(`拒绝外部请求：${url.origin}`);
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    if (!url.pathname.startsWith("/api/")) {
      assert.ok(["GET", "HEAD"].includes(request.method));
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    assert.equal(request.method, "GET", `重答与本机口述严禁任何上传或写请求：${request.method} ${url.pathname}`);
    assert.equal(request.postData, undefined, "口述练习不得发送任何正文或音频");
    requests.push(url.pathname);
    if (url.pathname === "/api/v1/me") {
      return fulfill(requestId, {
        id: "ffff1111-1111-4111-8111-111111111111", kind: "account", handle: "synthetic-m3-voice",
        state: "active", statusUrl: "/api/v1/me", consents: [],
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
        deletion: { requested: false, state: null, requestedAt: null },
      });
    }
    if (url.pathname === "/api/v1/me/progress") {
      return fulfill(requestId, { baseline: null, series: [], incomparable: [], recommendations: [], notice: "" });
    }
    if (url.pathname === `/api/v1/sessions/${data.session.sessionId}/report`) return fulfill(requestId, data.report);
    if (url.pathname === `/api/v1/sessions/${data.session.sessionId}`) return fulfill(requestId, data.session);
    const detail = data.details.find((item) => item.statusUrl === url.pathname);
    assert.ok(detail, `禁止口述链路请求未知接口：${url.pathname}`);
    return fulfill(requestId, detail);
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));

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

  async function setDraft(text) {
    await evaluate(cdp, `(() => {
      const el = document.querySelector('[role=dialog] textarea');
      el.focus();
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set.call(el, ${JSON.stringify(text)});
      el.dispatchEvent(new Event('input', { bubbles: true }));
    })()`);
  }

  async function pressEscape() {
    await cdp.send("Input.dispatchKeyEvent", { type: "rawKeyDown", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Escape", code: "Escape", windowsVirtualKeyCode: 27 });
  }

  const metrics = () => evaluate(cdp, `(() => {
    const h = window.__VOICE_HARNESS__;
    return {
      getUserMediaCalls: h.getUserMediaCalls,
      activeTracks: h.activeTracks(),
      createdUrls: h.createdUrls.length,
      revokedUrls: h.revokedUrls.length,
      liveUrls: h.liveUrls().length,
      audioCtxClosed: h.audioCtxClosed,
      playCalls: h.playCalls,
      pauseCalls: h.pauseCalls,
    };
  })()`);

  await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(data.session.sessionId)}` });
  await wait(() => visible(data.report.summary), "加载 M3 报告");
  await wait(() => evaluate(cdp, "document.querySelector('section[aria-labelledby=report-conclusion]').innerText.includes('重答第 2 轮')"), "重答按钮就绪");
  await sleep(250);

  const requestsBaseline = [...requests];
  const storageBaseline = await evaluate(cdp, "({ local: JSON.stringify(localStorage), session: JSON.stringify(sessionStorage) })");

  await t.test("拒权退回文字、无上传文案且草稿完整保留，未点开始前不申请麦克风", async () => {
    await clickButton("重答第 2 轮", "document.querySelector('section[aria-labelledby=report-conclusion]')");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=dialog] textarea'))"), "打开重答第 2 轮");
    const textDraft = "文字草稿保留验证：先比较两套方案成本与工期。";
    await setDraft(textDraft);
    await clickButton("口述练习", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('本机口述练习')"), "进入口述练习");

    const dialogText = await evaluate(cdp, "document.querySelector('[role=dialog]').innerText");
    assert.match(dialogText, /工期受什么影响？.*120 秒.*不上传/s);
    assert.doesNotMatch(dialogText, /先评估成本|再确定工期/);
    assert.equal(await evaluate(cdp, "document.querySelectorAll('[role=dialog] input[type=file]').length"), 0, "口述练习不得出现文件上传控件");
    assert.equal((await metrics()).getUserMediaCalls, 0, "未点开始录音前不得申请麦克风");

    await evaluate(cdp, "window.__VOICE_HARNESS__.mode = 'reject'");
    await clickButton("开始录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=dialog] [role=alert]'))"), "展示拒权提示");
    const alertText = await evaluate(cdp, "document.querySelector('[role=dialog] [role=alert]').innerText");
    assert.match(alertText, /未获得麦克风权限.*返回文字回答/);
    assert.doesNotMatch(alertText, /上传音频|上传文件/);

    await clickButton("返回文字", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=dialog] textarea'))"), "返回文字编辑区");
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog] textarea').value"), textDraft, "返回文字不得丢稿");
    const m = await metrics();
    assert.equal(m.activeTracks, 0);
    assert.equal(m.createdUrls, 0);
  });

  await t.test("迟到授权：等待授权时返回文字或 Escape 关闭后才到来的流，音轨全停且零 Object URL", async () => {
    // 1. 返回文字取消挂起授权
    await clickButton("口述练习", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('开始录音')"), "重新进入口述");
    await evaluate(cdp, "window.__VOICE_HARNESS__.mode = 'pending'");
    await clickButton("开始录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('等待授权')"), "进入等待授权态");
    await clickButton("返回文字", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=dialog] textarea'))"), "等待中返回文字");
    await evaluate(cdp, "window.__VOICE_HARNESS__.resolvePending()");
    await sleep(120);
    let m = await metrics();
    assert.equal(m.activeTracks, 0, "返回文字后迟到授权流必须立即释放所有音轨");
    assert.equal(m.createdUrls, 0);

    // 2. Escape 关闭整个重答弹窗取消挂起授权，焦点归还触发按钮
    await clickButton("口述练习", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('开始录音')"), "再次进入口述");
    await clickButton("开始录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('等待授权')"), "再次等待授权");
    await pressEscape();
    await wait(() => evaluate(cdp, "!document.querySelector('[role=dialog]')"), "Escape 关闭弹窗");
    await wait(() => evaluate(cdp, "document.activeElement?.textContent?.trim() === '重答第 2 轮'"), "Escape 后焦点归还触发按钮");
    await evaluate(cdp, "window.__VOICE_HARNESS__.resolvePending()");
    await sleep(120);
    m = await metrics();
    assert.equal(m.activeTracks, 0, "关闭弹窗后迟到授权流必须立即释放所有音轨");
    assert.equal(m.createdUrls, 0);
  });

  await t.test("连续 3 轮录制→试听→重录连点→切后台/120 秒自动停→删除（焦点回开始）→360px→关闭全清", async () => {
    await evaluate(cdp, "window.__VOICE_HARNESS__.mode = 'immediate'");
    await clickButton("重答第 2 轮", "document.querySelector('section[aria-labelledby=report-conclusion]')");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=dialog] textarea'))"), "打开重答第 2 轮");
    const keptDraft = "三轮口述往返后的文字草稿。";
    await setDraft(keptDraft);
    await clickButton("口述练习", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('开始录音')"), "进入口述练习");

    // 第 1 轮：手动停止 + 试听/暂停 + 删除（验证焦点落回开始录音）
    await clickButton("开始录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('停止录音')"), "第 1 轮录音中");
    const focusedWhileRecording = await evaluate(cdp, "document.querySelector('[role=dialog]').contains(document.activeElement)");
    await evaluate(cdp, "window.__VOICE_HARNESS__.emitPcm(0.6)");
    await clickButton("停止录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('可试听')"), "第 1 轮进入可试听");
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog] audio')?.getAttribute('controlsList')"), "nodownload");
    assert.equal((await metrics()).activeTracks, 0);
    assert.equal((await metrics()).liveUrls, 1);

    await clickButton("试听", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('暂停试听')"), "第 1 轮试听中");
    await clickButton("暂停试听", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('试听') && !document.querySelector('[role=dialog]').innerText.includes('暂停试听')"), "第 1 轮已暂停");

    await clickButton("删除录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('已删除本机临时录音')"), "第 1 轮已删除");
    await wait(() => evaluate(cdp, "document.activeElement?.textContent?.trim() === '开始录音'"), "删除录音后焦点回到开始录音按钮");
    assert.equal((await metrics()).liveUrls, 0);

    // 第 2 轮：切后台自动停止 + 快速连点重录（仅 1 次申请、旧 URL 先释放）+ 停止 + 删除
    await clickButton("开始录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('停止录音')"), "第 2 轮录音中");
    await evaluate(cdp, "window.__VOICE_HARNESS__.emitPcm(0.5)");
    await evaluate(cdp, "window.__VOICE_HARNESS__.setHidden(true)");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('页面已切到后台，已自动停止录音')"), "切后台自动停止");
    await evaluate(cdp, "window.__VOICE_HARNESS__.setHidden(false)");
    assert.equal((await metrics()).activeTracks, 0);
    assert.equal((await metrics()).liveUrls, 1);

    const callsBeforeRerecord = (await metrics()).getUserMediaCalls;
    await evaluate(cdp, `(() => {
      const btn = [...document.querySelectorAll('[role=dialog] button')].find(b => b.textContent.trim() === '重录');
      btn.click();
      btn.click();
    })()`);
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('停止录音')"), "快速连点重录进入单次新录");
    assert.equal((await metrics()).getUserMediaCalls, callsBeforeRerecord + 1, "快速连点重录不得并行录制");
    assert.equal((await metrics()).liveUrls, 0, "重录前旧 Object URL 已释放");
    await evaluate(cdp, "window.__VOICE_HARNESS__.emitPcm(0.5)");
    await clickButton("停止录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('可试听')"), "重录进入可试听");
    await clickButton("试听", "document.querySelector('[role=dialog]')");
    await clickButton("删除录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('开始录音')"), "第 2 轮删除完成");
    assert.equal((await metrics()).liveUrls, 0);

    // 第 3 轮：120 秒到时自动停止 + 360px 窄屏无溢出 + 返回文字保留草稿 + Escape 全清
    await clickButton("开始录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('停止录音')"), "第 3 轮录音中");
    await evaluate(cdp, "window.__VOICE_HARNESS__.emitPcm(0.8)");
    await evaluate(cdp, "window.__VOICE_HARNESS__.advanceMs(121000)");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('已达到 120 秒上限，已自动停止录音')"), "120 秒上限自动停止");
    assert.equal((await metrics()).activeTracks, 0);
    assert.equal((await metrics()).liveUrls, 1);

    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: false });
    await sleep(100);
    const noOverflow = await evaluate(cdp, `(() => {
      const dialog = document.querySelector('[role=dialog]');
      return dialog.scrollWidth <= dialog.clientWidth + 1 && dialog.getBoundingClientRect().right <= window.innerWidth + 1;
    })()`);
    assert.equal(noOverflow, true, "360px 窄屏口述试听区无横向溢出");
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });

    await clickButton("返回文字", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=dialog] textarea'))"), "第 3 轮返回文字");
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog] textarea').value"), keptDraft, "返回文字后文字草稿完整未丢");
    assert.equal((await metrics()).liveUrls, 0, "返回文字后全部 Object URL 已释放");

    // 录音中直接 Escape 关闭弹窗：停止所有音轨并归还焦点
    await clickButton("口述练习", "document.querySelector('[role=dialog]')");
    await clickButton("开始录音", "document.querySelector('[role=dialog]')");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('停止录音')"), "再次录音中");
    assert.equal((await metrics()).activeTracks, 2);
    await pressEscape();
    await wait(() => evaluate(cdp, "!document.querySelector('[role=dialog]')"), "录音中 Escape 关闭弹窗");
    await wait(() => evaluate(cdp, "document.activeElement?.textContent?.trim() === '重答第 2 轮'"), "关闭后焦点归还触发按钮");

    const finalMetrics = await metrics();
    assert.equal(finalMetrics.activeTracks, 0, "关闭后活动音轨必须为 0");
    assert.ok(finalMetrics.createdUrls >= 4, `至少经历 3 轮以上完整音频生成，实际 ${finalMetrics.createdUrls}`);
    assert.equal(finalMetrics.liveUrls, 0, "创建的全部 Object URL 必须 100% 释放");
    assert.equal(finalMetrics.revokedUrls, finalMetrics.createdUrls);
    assert.ok(finalMetrics.playCalls >= 2 && finalMetrics.pauseCalls >= 2);
    assert.equal(await visible("68.0"), true, "原综合分不受口述练习影响");
    await sleep(300);
    assert.deepEqual(requests, requestsBaseline, "整个重答+口述流程新增业务请求必须为 0");
    const storageAfter = await evaluate(cdp, "({ local: JSON.stringify(localStorage), session: JSON.stringify(sessionStorage) })");
    assert.deepEqual(storageAfter, storageBaseline, "整个重答+口述流程禁止写入本地存储");
    assert.equal(focusedWhileRecording, true, "开始按钮卸载后焦点仍须留在弹窗内");
  });

  await t.test("正在试听时直接关闭弹窗也暂停旧播放器并解绑临时地址", async () => {
    await evaluate(cdp, "window.__VOICE_HARNESS__.mode = 'immediate'");
    const root = "document.querySelector('[role=dialog]')";
    await clickButton("重答第 2 轮", "document.querySelector('section[aria-labelledby=report-conclusion]')");
    await clickButton("口述练习", root);
    await clickButton("开始录音", root);
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('停止录音')"), "录制试听样本");
    await evaluate(cdp, "window.__VOICE_HARNESS__.emitPcm(0.8)");
    await clickButton("停止录音", root);
    await clickButton("试听", root);
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog]').innerText.includes('暂停试听')"), "正在试听");
    const before = await metrics();
    await evaluate(cdp, `(() => {
      window.__VOICE_HARNESS__.player = document.querySelector('[role=dialog] audio');
      document.querySelector('[role=dialog] button[aria-label="关闭对话框"]').click();
    })()`);
    await wait(() => evaluate(cdp, "!document.querySelector('[role=dialog]') && !window.__VOICE_HARNESS__.liveUrls().length"), "关闭并释放录音");
    assert.equal(await evaluate(cdp, "window.__VOICE_HARNESS__.player.hasAttribute('src')"), false);
    const after = await metrics();
    assert.ok(after.pauseCalls > before.pauseCalls, "卸载时播放器应收到暂停指令");
    assert.equal(after.activeTracks, 0);
    assert.deepEqual(requests, requestsBaseline);
  });

  assert.deepEqual(errors.map(String), []);
});
