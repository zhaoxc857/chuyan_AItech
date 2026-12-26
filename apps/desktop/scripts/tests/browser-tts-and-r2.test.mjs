import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

const fixtureSession = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/session-detail-sample.json", import.meta.url), "utf8"));
const fixtureReport = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/report-receipt-sample.json", import.meta.url), "utf8"));

function buildWavBytes(durationMs = 200) {
  const sampleRate = 16000;
  const dataLen = Math.round((sampleRate * durationMs) / 1000) * 2;
  const buf = new ArrayBuffer(44 + dataLen);
  const view = new DataView(buf);
  const ascii = (offset, s) => { for (let i = 0; i < s.length; i += 1) view.setUint8(offset + i, s.charCodeAt(i)); };
  ascii(0, "RIFF");
  view.setUint32(4, 36 + dataLen, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  ascii(36, "data");
  view.setUint32(40, dataLen, true);
  return Buffer.from(buf);
}

test("真实 Chrome / React：TTS 播报与麦克风互斥、503 文字可读、文本 FAILED 恢复与历史分页", { timeout: 120000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "practice");
  const wavBuffer = buildWavBytes(300);

  await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
    source: `
      (() => {
        window.__qaAudioState = { playCalls: 0, pauseCalls: 0, activeCount: 0, lastSrc: null };
        window.__qaMediaCalls = 0;
        const origPlay = HTMLMediaElement.prototype.play;
        const origPause = HTMLMediaElement.prototype.pause;
        HTMLMediaElement.prototype.play = function () {
          window.__qaAudioState.playCalls += 1;
          window.__qaAudioState.activeCount += 1;
          window.__qaAudioState.lastSrc = this.currentSrc || this.src || null;
          if (!this.__qaHooked) {
            this.__qaHooked = true;
            this.addEventListener('ended', () => {
              if (window.__qaAudioState.activeCount > 0) window.__qaAudioState.activeCount -= 1;
            });
            this.addEventListener('error', () => {
              if (window.__qaAudioState.activeCount > 0) window.__qaAudioState.activeCount -= 1;
            });
          }
          return Promise.resolve();
        };
        HTMLMediaElement.prototype.pause = function () {
          window.__qaAudioState.pauseCalls += 1;
          if (window.__qaAudioState.activeCount > 0) window.__qaAudioState.activeCount -= 1;
          if (typeof origPause === 'function') {
            try { return origPause.apply(this, arguments); } catch {}
          }
        };
        class FakeAudioCtx {
          constructor() { this.state = 'running'; this.sampleRate = 16000; this.destination = {}; }
          resume() { return Promise.resolve(); }
          createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
          createScriptProcessor() { return { onaudioprocess: null, connect() {}, disconnect() {} }; }
          close() { return Promise.resolve(); }
        }
        window.AudioContext = FakeAudioCtx;
        if (!navigator.mediaDevices) navigator.mediaDevices = {};
        navigator.mediaDevices.getUserMedia = () => {
          window.__qaMediaCalls += 1;
          return new Promise((resolve) => setTimeout(() => resolve({ getTracks: () => [{ stop() {} }] }), 30));
        };
      })();
    `,
  });

  let state;
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));
  const click = async (label, expr = buttonExpression(label)) => {
    const ok = await evaluate(cdp, `(() => {
      const node = ${expr};
      if (!node || node.disabled) return false;
      node.click();
      return true;
    })()`);
    assert.equal(ok, true, `必须能点击「${label}」`);
  };
  const fulfillJson = (requestId, body, responseCode = 200) => cdp.send("Fetch.fulfillRequest", {
    requestId,
    responseCode,
    responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
    ...(responseCode === 204 ? {} : { body: Buffer.from(JSON.stringify(body)).toString("base64") }),
  });

  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin) {
      errors.push(`拒绝外部请求：${url.origin}`);
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    if (!url.pathname.startsWith("/api/")) {
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    const path = url.pathname.slice("/api/v1".length);
    const method = request.method;
    state.calls.push(`${method} ${path}${url.search}`);

    if (method === "GET" && path === "/auth/csrf") {
      return fulfillJson(requestId, { csrfToken: "csrf-browser", headerName: "X-CSRF-Token" });
    }
    if (method === "GET" && path === "/me") {
      return fulfillJson(requestId, {
        id: "11111111-1111-4111-8111-111111111111",
        kind: "account",
        handle: "tts-browser-user",
        state: "active",
        statusUrl: "/api/v1/me",
        consents: ["training_notice", "text_egress"].map((purpose) => ({
          purpose,
          noticeVersion: "1.0.0",
          granted: true,
          grantedAt: "2026-12-01T00:00:00Z",
          revokedAt: null,
          revision: 1,
          statusUrl: "/api/v1/me",
        })),
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
        deletion: { requested: false, state: null, requestedAt: null },
      });
    }
    if (method === "GET" && path === "/me/model-connection/capabilities") {
      return fulfillJson(requestId, {
        storageAvailable: true,
        textProviders: { actor: "mock", judge: "mock" },
        textPlan: { planId: "0".repeat(64), actor: { provider: "mock" }, judge: { provider: "mock" } },
        voice_capabilities: {
          local_asr_available: true,
          local_asr_ready: true,
          local_asr_provider: "local-sherpa",
          local_asr_error: null,
          active_asr_mode: "local",
          asr_requires_egress_consent: false,
          local_tts_available: true,
          local_tts_provider: "local-windows",
        },
      });
    }
    if (method === "GET" && path === `/sessions/${state.session.sessionId}`) {
      return fulfillJson(requestId, state.session);
    }
    if (method === "GET" && path === `/sessions/${state.session.sessionId}/turns/${state.turn.turnId}`) {
      return fulfillJson(requestId, state.turn);
    }
    if (method === "POST" && path === `/sessions/${state.session.sessionId}/turns/${state.turn.turnId}/discard`) {
      state.turn.state = "DISCARDED";
      state.session.progress.pendingTurn = null;
      state.session.recentTurns = [];
      state.session.allowedActions = ["view_status", "create_turn", "submit", "abandon"];
      return fulfillJson(requestId, undefined, 204);
    }
    if (method === "POST" && path === `/sessions/${state.session.sessionId}/tts`) {
      const headers = Object.fromEntries(Object.entries(request.headers).map(([k, v]) => [k.toLowerCase(), v]));
      assert.equal(headers["x-csrf-token"], "csrf-browser");
      assert.equal(headers["idempotency-key"], undefined);
      assert.equal(headers["if-match"], undefined);
      if (state.tts503) {
        return fulfillJson(requestId, {
          code: "TTS_UNAVAILABLE",
          message: "本地语音合成暂不可用",
          requestId: "req-tts-503",
          retryable: true,
        }, 503);
      }
      return cdp.send("Fetch.fulfillRequest", {
        requestId,
        responseCode: 200,
        responseHeaders: [
          { name: "Content-Type", value: "audio/wav" },
          { name: "Cache-Control", value: "no-store" },
          { name: "X-TTS-Provider", value: "local-windows" },
        ],
        body: wavBuffer.toString("base64"),
      });
    }
    if (method === "GET" && path === "/sessions") {
      const cursor = url.searchParams.get("cursor");
      if (!cursor) {
        return fulfillJson(requestId, {
          items: Array.from({ length: 20 }, (_, i) => ({
            sessionId: `hist-${i + 1}`,
            scenarioStableKey: "c01",
            scenarioTitle: `历史任务 ${i + 1}`,
            state: "REPORT_READY",
            revision: 1,
            quality: "complete",
            overallScore: 80,
            createdAt: `2026-12-01T00:${String(i).padStart(2, "0")}:00Z`,
            updatedAt: `2026-12-01T00:${String(i).padStart(2, "0")}:00Z`,
            hasReport: true,
          })),
          nextCursor: "hist-20",
        });
      }
      return fulfillJson(requestId, {
        items: Array.from({ length: 3 }, (_, i) => ({
          sessionId: `hist-${21 + i}`,
          scenarioStableKey: "c01",
          scenarioTitle: `历史任务 ${21 + i}`,
          state: "REPORT_READY",
          revision: 1,
          quality: "complete",
          overallScore: 82,
          createdAt: `2026-11-30T00:${String(i).padStart(2, "0")}:00Z`,
          updatedAt: `2026-11-30T00:${String(i).padStart(2, "0")}:00Z`,
          hasReport: true,
        })),
        nextCursor: null,
      });
    }
    if (method === "GET" && path === `/sessions/${state.session.sessionId}/report`) {
      return fulfillJson(requestId, state.report);
    }
    if (method === "GET" && path === "/me/progress") {
      return fulfillJson(requestId, {
        baseline: null,
        series: [],
        incomparable: [],
        recommendations: [
          { dimensionCode: "D1", criterionCode: "D1.1", reason: "Session A 弱项", scenarioStableKeys: ["i01"], status: "available" },
        ],
        notice: "",
      });
    }
    errors.push(`未预期请求：${method} ${path}`);
    return fulfillJson(requestId, { code: "INTERNAL_ERROR", message: "unexpected", requestId: "err", retryable: false }, 500);
  });

  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  function resetState(modality = "voice") {
    const session = structuredClone(fixtureSession);
    session.sessionId = "sess-browser-r2";
    session.modality = modality;
    session.state = "OPEN";
    session.revision = 1;
    session.allowedActions = ["view_status", "create_turn", "submit", "abandon"];
    session.recentTurns = [];
    session.progress.completedTurns = 0;
    session.progress.pendingTurn = null;
    session.opening.roleText = "固定开场：请说明交付延期的原因与缓冲方案。";
    const turn = {
      schemaVersion: "1.0.0",
      turnId: "turn-failed-1",
      sessionId: session.sessionId,
      ordinal: 1,
      state: "FAILED",
      modality: "text",
      roleMode: "model",
      phaseCode: "impact_ack",
      question: { text: "问题" },
      utterances: [],
      asrDraft: null,
      failure: { code: "PROVIDER_TIMEOUT", message: "扮演服务超时", retryable: true, recoverableActions: ["discard_turn"] },
      allowedActions: ["discard_turn", "view_status"],
      revision: 2,
      createdAt: "2026-12-01T00:00:00Z",
    };
    const report = structuredClone(fixtureReport);
    report.sessionId = session.sessionId;
    report.dimensions = [
      { code: "D1", name: "表达结构", status: "observed", score: 90, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
      { code: "D4", name: "方案对比", status: "observed", score: 50, weight: 1, criteria: ["D4.1"], observedCriteria: 1 },
    ];
    report.criteria = [
      { code: "D1.1", status: "observed", level: 4, finding: "清晰", action: "保持", evidence: [] },
      { code: "D4.1", status: "observed", level: 2, finding: "缺对比", action: "补对比", evidence: [] },
    ];
    state = { session, turn, report, calls: [], tts503: false };
  }

  await t.test("语音页：默认不自动拉 /tts，手动播放 -> 麦克风防连点与互斥 -> SPA 切页停播 -> 503 文字可读", async () => {
    resetState("voice");
    await cdp.send("Page.navigate", { url: `${origin}/practice/?session=${state.session.sessionId}` });
    await wait(() => visible("固定开场：请说明交付延期的原因与缓冲方案。"), "加载语音练习开场");
    assert.equal(state.calls.some((c) => c.includes("/tts")), false, "ttsAutoPlay 默认关闭，挂载不得请求 /tts");

    // 1. Click TTS play
    await click("朗读开场", "[...document.querySelectorAll('button')].find(b => /播放|朗读|语音播报/.test(b.textContent || ''))");
    await wait(() => evaluate(cdp, "window.__qaAudioState.playCalls >= 1 && window.__qaAudioState.activeCount === 1"), "TTS 开始播放");

    // 2. Rapid double-click Start Recording stops TTS synchronously and calls getUserMedia only once
    await evaluate(cdp, `(() => {
      const btn = [...document.querySelectorAll('button')].find(b => (b.textContent || '').includes('开始录音'));
      btn.click();
      btn.click();
    })()`);
    await wait(() => visible("停止录音"), "进入录音态");
    assert.equal(await evaluate(cdp, "window.__qaMediaCalls"), 1, "连续双击开始录音只能触发一次 getUserMedia");
    assert.equal(await evaluate(cdp, "window.__qaAudioState.activeCount"), 0, "开始录音必须停止 TTS 播放");
    await click("停止录音");
    await wait(() => visible("开始录音"), "停止录音后恢复按钮");

    // 3. 503 TTS_UNAVAILABLE keeps role text readable and renders alert
    state.tts503 = true;
    await click("朗读开场", "[...document.querySelectorAll('button')].find(b => /播放|朗读|语音播报/.test(b.textContent || ''))");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('[role=alert]'))"), "503 显示非阻塞 alert");
    assert.equal(await visible("固定开场：请说明交付延期的原因与缓冲方案。"), true);

    // 4. Play again then SPA navigate to /history -> audio pauses & activeCount becomes 0
    state.tts503 = false;
    await click("朗读开场", "[...document.querySelectorAll('button')].find(b => /播放|朗读|语音播报/.test(b.textContent || ''))");
    await wait(() => evaluate(cdp, "window.__qaAudioState.activeCount === 1"), "再次播放 TTS");
    await evaluate(cdp, "document.querySelector('nav[aria-label=\"主导航\"] a[href^=\"/history\"]')?.click()");
    await wait(() => evaluate(cdp, "location.pathname.includes('/history') && document.querySelectorAll('tbody tr').length === 20"), "SPA 跳转历史页加载前 20 条");
    assert.equal(await evaluate(cdp, "window.__qaAudioState.activeCount"), 0, "离开练习页必须停止 TTS");

    // 5. History pagination loads remaining 3 rows
    await click("加载更多");
    await wait(() => evaluate(cdp, "document.querySelectorAll('tbody tr').length === 23"), "点击加载更多后显示 23 条");
  });

  await t.test("文字 FAILED 轮次不渲染 VoiceTurnPanel 且放弃本轮恢复输入框", async () => {
    resetState("text");
    state.session.recentTurns = [{
      turnId: state.turn.turnId,
      ordinal: 1,
      state: "FAILED",
      modality: "text",
      roleMode: "model",
      phaseCode: "impact_ack",
      question: state.turn.question,
      studentAnswer: null,
      createdAt: "2026-12-01T00:00:00Z",
    }];
    await cdp.send("Page.navigate", { url: `${origin}/practice/?session=${state.session.sessionId}` });
    await wait(() => visible("FAILED") && visible("放弃本轮"), "文本 FAILED 轮次展示恢复动作");
    assert.equal(await visible("开始录音"), false);
    assert.equal(await evaluate(cdp, "Boolean(document.querySelector('#voice-audio-file'))"), false);
    await click("放弃本轮");
    await wait(() => evaluate(cdp, "Boolean(document.querySelector('#answer')) && !document.querySelector('#answer').disabled"), "放弃本轮后恢复文本作答框");
  });

  await t.test("报告页薄弱维度 D4 仅匹配自身薄弱项，不串用 D1", async () => {
    resetState("text");
    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${state.session.sessionId}` });
    await wait(() => evaluate(cdp, `(() => {
      const sec = document.querySelector('section[aria-labelledby="report-action"]');
      return [...(sec?.querySelectorAll('a') ?? [])].some(a => /专项|复练|去练习/.test(a.textContent || ''));
    })()`), "报告页加载完成且推荐链接就绪");
    const actionHref = await evaluate(cdp, `(() => {
      const sec = document.querySelector('section[aria-labelledby="report-action"]');
      const link = [...(sec?.querySelectorAll('a') ?? [])].find(a => /专项|复练|去练习/.test(a.textContent || ''));
      return link ? link.getAttribute('href') : null;
    })()`);
    assert.match(actionHref ?? "", /^\/catalog\/?\?dimension=D4$/);
  });

  assert.deepEqual(errors.map(String), []);
});
