import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

const fixtureSession = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/session-detail-sample.json", import.meta.url), "utf8"));
const fixtureReport = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/report-receipt-sample.json", import.meta.url), "utf8"));

const RELEASE_ID = "44444444-4444-4444-8444-444444444441";

function buildWavBytes(durationSec = 1) {
  const sampleRate = 16000;
  const dataLen = sampleRate * durationSec * 2;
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
  return Array.from(new Uint8Array(buf));
}

test("真实 Chrome / React：语音入口、ConsentGate 恢复、ASR 确认/补救/丢弃、刷新水合及独立声学指标展示", { timeout: 120000 }, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "scenario");
  let state;
  const wait = async (predicate, label) => {
    try {
      await waitFor(predicate, label, errors);
    } catch (cause) {
      const bodyText = await evaluate(cdp, "document.body?.innerText?.slice(0, 400) ?? ''").catch(() => "");
      throw new Error(`${cause instanceof Error ? cause.message : String(cause)} | calls=${JSON.stringify(state?.calls ?? [])} | text=${JSON.stringify(bodyText)}`);
    }
  };
  const visible = (text) => evaluate(cdp, textExpression(text));
  const click = async (label) => {
    const clicked = await evaluate(cdp, `(() => {
      const node = ${buttonExpression(label)};
      if (!node || node.disabled) return false;
      node.click();
      return true;
    })()`);
    assert.equal(clicked, true, `必须能点击「${label}」`);
  };
  const ignoreAbortedInterception = (error) => {
    const message = error instanceof Error ? error.message : String(error);
    if (message.includes("Invalid InterceptionId")) return;
    throw error;
  };
  const fulfill = (requestId, body, responseCode = 200) => cdp.send("Fetch.fulfillRequest", {
    requestId,
    responseCode,
    responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
    ...(responseCode === 204 ? {} : { body: Buffer.from(JSON.stringify(body)).toString("base64") }),
  }).catch(ignoreAbortedInterception);

  const wavBytes = buildWavBytes(1);

  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin) {
      errors.push(`拒绝外部请求：${url.origin}`);
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" }).catch(ignoreAbortedInterception);
    }
    if (!url.pathname.startsWith("/api/")) {
      return cdp.send("Fetch.continueRequest", { requestId }).catch(ignoreAbortedInterception);
    }
    const path = url.pathname.slice("/api/v1".length);
    const method = request.method;
    state.calls.push(`${method} ${path}`);

    if (method === "GET" && path === "/auth/csrf") {
      return fulfill(requestId, { csrfToken: "synthetic-voice-csrf", headerName: "X-CSRF-Token" });
    }
    if (method === "GET" && path === "/me") {
      return fulfill(requestId, {
        id: "11111111-1111-4111-8111-111111111111",
        kind: "account",
        handle: "synthetic-voice-user",
        state: "active",
        statusUrl: "/api/v1/me",
        consents: ["training_notice", "text_egress", "voice_asr_egress", "research_participation"].map((purpose) => ({
          purpose,
          noticeVersion: "1.0.0",
          granted: Boolean(state.consents[purpose]),
          grantedAt: state.consents[purpose] ? "2026-11-30T00:00:00Z" : null,
          revokedAt: null,
          revision: 1,
          statusUrl: "/api/v1/me",
        })),
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
        deletion: { requested: false, state: null, requestedAt: null },
      });
    }
    if (method === "GET" && path === "/me/model-connection/capabilities") {
      return fulfill(requestId, {
        storageAvailable: true,
        textProviders: { actor: "mock", judge: "mock" },
        textPlan: { planId: "0".repeat(64), actor: { provider: "mock" }, judge: { provider: "mock" } },
        voice_capabilities: {
          local_asr_available: true,
          local_asr_ready: true,
          local_asr_provider: "local-sherpa",
          local_asr_error: null,
          active_asr_mode: state.asrRequiresEgress ? "byok" : "local",
          asr_requires_egress_consent: Boolean(state.asrRequiresEgress),
          local_tts_available: true,
          local_tts_provider: "local-windows",
        },
      });
    }
    if (method === "PUT" && path.startsWith("/me/consents/")) {
      const purpose = path.split("/").pop();
      state.consents[purpose] = true;
      return fulfill(requestId, {
        purpose,
        noticeVersion: "1.0.0",
        granted: true,
        grantedAt: "2026-11-30T00:00:00Z",
        revokedAt: null,
        revision: 2,
        statusUrl: "/api/v1/me",
      });
    }
    if (method === "GET" && path === "/scenarios/c01") {
      return fulfill(requestId, {
        scenarioStableKey: "c01",
        scenarioTitle: "解释项目延期",
        releaseId: RELEASE_ID,
        summary: "向关键客户沟通排期变更。",
        goal: "达成可落地缓冲方案",
        publicConstraints: ["不得承诺未确认上线时间"],
        role: { name: "王经理", summary: "关注交付期限的客户代表" },
        opening: { roleText: "下周就要评审了，为什么还要延后？", phaseCode: "impact_ack", studentHint: "先回应对方关切" },
        phases: [{ code: "impact_ack", name: "影响澄清", objective: "对齐影响" }],
        modalitySupport: { text: true, voice: true },
        estimatedMinutes: 8,
        maxCompletedTurns: 6,
        minCompletedTurns: 2,
        rubricSummary: { dimensions: [{ code: "D1", name: "需求澄清", requiredMetrics: 2 }] },
        consentRequirements: [
          { purpose: "training_notice", noticeVersion: "1.0.0" },
          { purpose: "text_egress", noticeVersion: "1.0.0" },
          { purpose: "voice_asr_egress", noticeVersion: "1.0.0" },
        ],
        publishedAt: "2026-11-30T00:00:00Z",
      });
    }
    if (method === "POST" && path === "/sessions") {
      const body = JSON.parse(request.postData);
      assert.equal(body.modality, "voice");
      if (!state.consents.training_notice || !state.consents.text_egress || (state.asrRequiresEgress && !state.consents.voice_asr_egress)) {
        return fulfill(requestId, {
          code: "CONSENT_REQUIRED",
          message: "语音练习需要授权。",
          requestId: "req-consent",
          retryable: false,
        }, 403);
      }
      return fulfill(requestId, state.session, 201);
    }
    if (method === "GET" && path === `/sessions/${state.session.sessionId}`) {
      return fulfill(requestId, state.session);
    }
    if (method === "POST" && path === `/sessions/${state.session.sessionId}/turns`) {
      state.createTurnCalls += 1;
      const body = JSON.parse(request.postData);
      assert.deepEqual(body, { modality: "voice" });
      state.session.revision += 1;
      state.turn.revision = state.session.revision;
      state.turn.state = "ASR_PENDING";
      state.session.progress.pendingTurn = { turnId: state.turn.turnId, state: "ASR_PENDING" };
      return fulfill(requestId, {
        id: state.turn.turnId,
        turnId: state.turn.turnId,
        sessionId: state.session.sessionId,
        ordinal: state.turn.ordinal,
        modality: "voice",
        state: "ASR_PENDING",
        revision: state.session.revision,
        statusUrl: `/api/v1/sessions/${state.session.sessionId}/turns/${state.turn.turnId}`,
        uploadUrl: `/api/v1/sessions/${state.session.sessionId}/turns/${state.turn.turnId}/audio`,
      }, 202);
    }
    if (method === "POST" && path === `/sessions/${state.session.sessionId}/turns/${state.turn.turnId}/audio`) {
      state.uploadCalls += 1;
      const headers = Object.fromEntries(Object.entries(request.headers).map(([k, v]) => [k.toLowerCase(), v]));
      assert.ok(headers["content-type"]?.includes("multipart/form-data"));
      assert.equal(headers["if-match"], `"${state.session.revision}"`);
      assert.equal(headers["x-csrf-token"], "synthetic-voice-csrf");
      assert.ok(headers["idempotency-key"]);
      if (state.failNextUpload) {
        state.failNextUpload = false;
        return fulfill(requestId, {
          code: "PROVIDER_UNAVAILABLE",
          message: "合成音频上传暂不可用。",
          requestId: "req-upload-fail",
          retryable: true,
        }, 503);
      }
      state.session.revision += 1;
      state.turn.revision = state.session.revision;
      state.turn.state = "TRANSCRIPT_REVIEW";
      state.turn.allowedActions = ["confirm_turn", "discard_turn", "view_status"];
      state.turn.asrDraft = {
        text: "合成语音转写草稿：先确认里程碑影响并给出两套方案。",
        editable: true,
        quality: "complete",
        acoustic: {
          speechRateCharsPerMin: 205.2,
          pauseCount: 2,
          totalPauseSec: 1.3,
          meanPauseSec: 0.65,
          fillerWordCount: 1,
          fillerRate: 0.03,
          effectiveSpeechSec: 11.2,
          sampleCount: 1,
        },
        expiresAt: "2099-01-01T00:00:00Z",
      };
      state.session.progress.pendingTurn = { turnId: state.turn.turnId, state: "TRANSCRIPT_REVIEW" };
      return fulfill(requestId, {
        id: state.turn.turnId,
        turnId: state.turn.turnId,
        sessionId: state.session.sessionId,
        ordinal: state.turn.ordinal,
        modality: "voice",
        state: "ASR_PENDING",
        revision: state.session.revision,
        statusUrl: `/api/v1/sessions/${state.session.sessionId}/turns/${state.turn.turnId}`,
      }, 202);
    }
    if (method === "GET" && path === `/sessions/${state.session.sessionId}/turns/${state.turn.turnId}`) {
      if (state.advanceRoleOnRead && state.turn.state === "ROLE_PENDING") {
        state.turn.state = "COMPLETE";
        state.turn.allowedActions = ["view_status"];
        state.session.progress.completedTurns += 1;
        state.session.progress.pendingTurn = null;
        state.session.recentTurns.push({
          turnId: state.turn.turnId,
          ordinal: state.turn.ordinal,
          state: "COMPLETE",
          modality: "voice",
          roleMode: "model",
          phaseCode: "impact_ack",
          question: state.turn.question,
          studentAnswer: {
            utteranceId: "ans-1",
            text: state.confirmedBody.text,
            source: state.confirmedBody.source,
            confirmedAt: "2026-11-30T00:01:00Z",
            segments: [{ segmentId: "s1", text: state.confirmedBody.text }],
          },
          createdAt: "2026-11-30T00:00:00Z",
        });
      }
      return fulfill(requestId, state.turn);
    }
    if (method === "PUT" && path === `/sessions/${state.session.sessionId}/turns/${state.turn.turnId}/confirm`) {
      assert.equal(new Headers(request.headers).get("x-text-plan"), "0".repeat(64));
      state.confirmedBody = JSON.parse(request.postData);
      state.session.revision += 1;
      state.turn.revision = state.session.revision;
      state.turn.state = "ROLE_PENDING";
      state.turn.asrDraft = null;
      state.turn.failure = null;
      state.turn.allowedActions = ["view_status"];
      state.session.progress.pendingTurn = { turnId: state.turn.turnId, state: "ROLE_PENDING" };
      state.advanceRoleOnRead = true;
      return fulfill(requestId, {
        id: state.turn.turnId,
        turnId: state.turn.turnId,
        sessionId: state.session.sessionId,
        ordinal: state.turn.ordinal,
        modality: "voice",
        state: "ROLE_PENDING",
        revision: state.session.revision,
        statusUrl: `/api/v1/sessions/${state.session.sessionId}/turns/${state.turn.turnId}`,
      }, 202);
    }
    if (method === "POST" && path === `/sessions/${state.session.sessionId}/turns/${state.turn.turnId}/discard`) {
      state.discardCalls += 1;
      state.session.revision += 1;
      state.turn.state = "DISCARDED";
      state.turn.asrDraft = null;
      state.turn.failure = null;
      state.session.progress.pendingTurn = null;
      return fulfill(requestId, undefined, 204);
    }
    if (method === "GET" && path === "/me/progress") {
      return fulfill(requestId, { baseline: null, series: [], incomparable: [], recommendations: [], notice: "" });
    }
    if (method === "GET" && path === `/sessions/${state.session.sessionId}/report`) {
      return fulfill(requestId, state.report);
    }
    errors.push(`未预期请求：${method} ${path}`);
    return fulfill(requestId, { code: "INTERNAL_ERROR", message: "unexpected", requestId: "err", retryable: false }, 500);
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  function resetScenarioState(overrides = {}) {
    const session = structuredClone(fixtureSession);
    session.sessionId = "voice-session-1";
    session.modality = "voice";
    session.state = "OPEN";
    session.revision = 1;
    session.allowedActions = ["view_status", "create_turn", "submit", "abandon"];
    session.recentTurns = [];
    session.progress.completedTurns = 0;
    session.progress.pendingTurn = null;
    session.links = { statusUrl: `/api/v1/sessions/${session.sessionId}` };

    const turn = {
      schemaVersion: "1.0.0",
      turnId: "voice-turn-1",
      sessionId: session.sessionId,
      ordinal: 1,
      state: "ASR_PENDING",
      modality: "voice",
      roleMode: "model",
      phaseCode: "impact_ack",
      question: { probeKey: "probe.impact.ack", text: "下周就要评审了，为什么还要延后？", source: "model" },
      utterances: [{ utteranceId: "role-01", role: "role", text: "下周就要评审了，为什么还要延后？", source: "role_model", createdAt: "2026-11-30T00:00:00Z" }],
      asrDraft: null,
      failure: null,
      allowedActions: ["view_status"],
      revision: 1,
      createdAt: "2026-11-30T00:00:00Z",
    };

    state = {
      consents: { training_notice: true, text_egress: true, voice_asr_egress: false, research_participation: false },
      asrRequiresEgress: false,
      session,
      turn,
      report: structuredClone(fixtureReport),
      calls: [],
      createTurnCalls: 0,
      uploadCalls: 0,
      discardCalls: 0,
      failNextUpload: false,
      advanceRoleOnRead: false,
      confirmedBody: null,
      ...overrides,
    };
  }

  async function selectWavFile() {
    const attached = await evaluate(cdp, `(() => {
      const input = document.querySelector('#voice-audio-file');
      if (!input) return false;
      const bytes = new Uint8Array(${JSON.stringify(wavBytes)});
      const file = new File([bytes], 'sample.wav', { type: 'audio/wav' });
      const dt = new DataTransfer();
      dt.items.add(file);
      input.files = dt.files;
      input.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    })()`);
    assert.equal(attached, true);
    await wait(() => visible("sample.wav"), "已加载本地 WAV 文件");
  }

  await t.test("情境页开始语音练习 -> 行内 ConsentGate 恢复 -> 上传转写编辑确认 -> 完成轮次", async () => {
    resetScenarioState({ asrRequiresEgress: true });
    await cdp.send("Page.navigate", { url: `${origin}/scenario/?id=c01` });
    await wait(() => visible("开始语音练习"), "情境页展示可用的语音练习按钮");
    await click("开始语音练习");
    await wait(() => visible("同意「录音与语音识别外发同意」"), "403 CONSENT_REQUIRED 时行内展示 ConsentGate");
    await click("同意「录音与语音识别外发同意」");
    await wait(() => visible("上传并转写"), "授权成功后进入语音作答面板");
    await selectWavFile();
    await click("上传并转写");
    await wait(() => visible("转写草稿（可修改后确认）") && visible("本次录音声学参考（不计入评分）"), "进入 TRANSCRIPT_REVIEW");
    assert.equal(await evaluate(cdp, "document.querySelector('#answer')?.value"), "合成语音转写草稿：先确认里程碑影响并给出两套方案。");
    await evaluate(cdp, `(() => {
      const box = document.querySelector('#answer');
      box.focus();
      box.select();
    })()`);
    await cdp.send("Input.insertText", { text: "人工修正后的语音作答：先对齐核心交付节点再给双备选。" });
    await click("确认并发送作答");
    await wait(() => evaluate(cdp, `document.body.innerText.replace(/\\s+/g, ' ').includes('已完成轮次 1/' + ${fixtureSession.progress.maxCompletedTurns})`), "确认后推进至 COMPLETE");
    assert.equal(state.confirmedBody.source, "corrected_asr");
    assert.equal(state.confirmedBody.text, "人工修正后的语音作答：先对齐核心交付节点再给双备选。");
  });

  await t.test("音频上传失败后重传与整页刷新均复用 awaitingAudioTurnId，不重复 createTurn，且重置文件输入", async () => {
    resetScenarioState({
      consents: { training_notice: true, text_egress: true, voice_asr_egress: true, research_participation: false },
      failNextUpload: true,
    });
    await cdp.send("Page.navigate", { url: `${origin}/practice/?session=${encodeURIComponent(state.session.sessionId)}` });
    await wait(() => visible("上传并转写"), "加载语音练习会话");
    await selectWavFile();
    assert.equal(await evaluate(cdp, "document.querySelector('#voice-audio-file')?.value"), "", "选择文件后立即清空 input.value 以支持后续轮次重选同名文件");
    await click("上传并转写");
    await wait(() => visible("等待上传本轮音频"), "上传失败保留 awaitingAudioTurnId");
    assert.equal(state.createTurnCalls, 1);
    assert.equal(state.uploadCalls, 1);
    assert.equal(
      await evaluate(cdp, `sessionStorage.getItem('cs_awaiting_audio_turn:' + ${JSON.stringify(state.session.sessionId)})`),
      state.turn.turnId,
    );

    // 整页刷新后仍可重新选文件上传，不陷入 ASR_PENDING 死锁
    await cdp.send("Page.navigate", { url: `${origin}/practice/?session=${encodeURIComponent(state.session.sessionId)}&reload=1` });
    await wait(() => visible("等待上传本轮音频"), "刷新后从 sessionStorage 恢复 awaitingAudioTurnId");
    assert.equal(await visible("正在上传并转写录音"), false);
    assert.equal(await evaluate(cdp, "document.querySelector('#voice-audio-file')?.disabled"), false);
    await selectWavFile();
    await click("上传并转写");
    await wait(() => visible("转写草稿（可修改后确认）"), "刷新后重传直接调用 /audio 且不重复建轮");
    assert.equal(state.createTurnCalls, 1);
    assert.equal(state.uploadCalls, 2);
    assert.equal(
      await evaluate(cdp, `sessionStorage.getItem('cs_awaiting_audio_turn:' + ${JSON.stringify(state.session.sessionId)})`),
      null,
      "上传成功后清理 sessionStorage 持久化标记",
    );
  });

  await t.test("刷新水合 TRANSCRIPT_REVIEW、discardTurn 及 FAILED 文字补救恢复", async () => {
    resetScenarioState({
      consents: { training_notice: true, text_egress: true, voice_asr_egress: true, research_participation: false },
    });
    state.turn.state = "TRANSCRIPT_REVIEW";
    state.turn.allowedActions = ["confirm_turn", "discard_turn", "view_status"];
    state.turn.asrDraft = {
      text: "刷新恢复后的转写草稿",
      editable: true,
      quality: "complete",
      expiresAt: "2099-01-01T00:00:00Z",
    };
    state.session.progress.pendingTurn = { turnId: state.turn.turnId, state: "TRANSCRIPT_REVIEW" };

    await cdp.send("Page.navigate", { url: `${origin}/practice/?session=${encodeURIComponent(state.session.sessionId)}` });
    await wait(() => visible("转写草稿（可修改后确认）"), "刷新后水合 TRANSCRIPT_REVIEW");
    assert.equal(await evaluate(cdp, "document.querySelector('#answer')?.value"), "刷新恢复后的转写草稿");
    await click("放弃本轮录音");
    await wait(() => visible("上传并转写"), "放弃转写轮次后回到可录音上传态");
    assert.equal(state.discardCalls, 1);

    // 放弃后重录生成新的轮次，详情与会话接口均返回当前 training.revision。
    state.turn.turnId = "voice-turn-2";
    state.session.revision += 1;
    state.turn.revision = state.session.revision;
    state.turn.state = "FAILED";
    state.turn.failure = { code: "ASR_TIMEOUT", message: "合成语音识别超时", retryable: true, recoverableActions: ["confirm_turn", "discard_turn"] };
    state.turn.allowedActions = ["confirm_turn", "discard_turn", "view_status"];
    state.session.recentTurns = [{
      turnId: state.turn.turnId,
      ordinal: 1,
      state: "FAILED",
      modality: "voice",
      roleMode: "model",
      phaseCode: "impact_ack",
      question: state.turn.question,
      studentAnswer: null,
      createdAt: "2026-11-30T00:00:00Z",
    }];
    await cdp.send("Page.navigate", { url: `${origin}/practice/?session=${encodeURIComponent(state.session.sessionId)}` });
    await wait(() => visible("文字补救作答"), "刷新后从末尾 FAILED 轮次水合补救界面");
    await evaluate(cdp, "document.querySelector('#answer')?.focus()");
    await cdp.send("Input.insertText", { text: "改用文字补救提交本轮作答。" });
    await click("改用文字发送本轮");
    await wait(() => evaluate(cdp, `document.body.innerText.replace(/\\s+/g, ' ').includes('已完成轮次 1/' + ${fixtureSession.progress.maxCompletedTurns})`), "typed_recovery 确认后推进至 COMPLETE");
    assert.equal(state.confirmedBody.source, "typed_recovery");
    assert.ok(state.calls.includes("PUT /sessions/voice-session-1/turns/voice-turn-2/confirm"));
  });

  await t.test("报告页仅在存在 auxiliaryMetrics.acoustic 时独立展示声学指标，不改动六维与综合分", async () => {
    resetScenarioState();
    state.report.sessionId = state.session.sessionId;
    const expectedScore = state.report.overallScoreDisplay;
    delete state.report.auxiliaryMetrics;

    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(state.session.sessionId)}` });
    await wait(() => visible("维度明细"), "无声学指标报告页加载完成");
    assert.equal(await visible("表达声学参考"), false);
    assert.equal(await visible(expectedScore), true);

    state.report.auxiliaryMetrics = {
      acoustic: {
        speechRateCharsPerMin: 210.5,
        pauseCount: 3,
        totalPauseSec: 2.1,
        meanPauseSec: 0.7,
        fillerWordCount: 2,
        fillerRate: 0.04,
        effectiveSpeechSec: 18.0,
        sampleCount: 3,
      },
    };
    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(state.session.sessionId)}&v=2` });
    await wait(() => visible("表达声学参考"), "存在声学指标时独立展示 AcousticMetricsCard");
    assert.equal(await visible("辅助参考 · 不计分"), true);
    assert.equal(await visible("210.5 字/分"), true);
    assert.equal(await visible("下次练习动作"), true);
    assert.equal(await visible("口径说明"), true);
    const validActions = await evaluate(
      cdp,
      "[...document.querySelectorAll('[data-acoustic-action=\"true\"]')].map(el => el.textContent?.trim() ?? '')",
    );
    assert.equal(validActions.length, 1, "有效声学样本必须只提供 1 条可执行练习动作");
    assert.match(validActions[0], /先说结论.*停一下/);
    assert.doesNotMatch(validActions[0], /紧张|焦虑|不自信|性格|心理|胜任|录用/);
    assert.equal(await visible(expectedScore), true);

    // 360px 窄屏检查声学反馈卡片无横向溢出
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: true });
    const narrowOverflow = await evaluate(cdp, `(() => {
      const sec = document.querySelector('section[aria-labelledby="report-acoustic"]');
      if (!sec?.clientWidth) return -1;
      return sec.scrollWidth - sec.clientWidth;
    })()`);
    assert.ok(narrowOverflow >= 0 && narrowOverflow <= 1, `360px 下声学卡片应显示且不横向溢出（overflow=${narrowOverflow}）`);
    await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });

    // 无有效语音样本时不编造指标，也不生成练习动作，保留口径与不计分说明
    state.report.auxiliaryMetrics = {
      acoustic: {
        speechRateCharsPerMin: 0,
        pauseCount: 0,
        totalPauseSec: 0,
        meanPauseSec: 0,
        fillerWordCount: 0,
        fillerRate: 0,
        effectiveSpeechSec: 0,
        sampleCount: 0,
        notice: "录音中未检测到有效语音能量。",
      },
    };
    await cdp.send("Page.navigate", { url: `${origin}/report/?session=${encodeURIComponent(state.session.sessionId)}&v=3` });
    await wait(() => visible("录音中未检测到有效语音能量。"), "无有效样本时保留原始口径说明");
    assert.equal(await visible("表达声学参考"), true);
    assert.equal(await visible("辅助参考 · 不计分"), true);
    assert.equal(await visible("有效语音样本"), true);
    assert.equal(await visible("0.0 字/分"), false, "无有效样本时不得编造语速指标");
    assert.equal(await visible("下次练习动作"), false, "无有效样本时不得生成练习动作");
    assert.equal(
      await evaluate(cdp, "document.querySelectorAll('[data-acoustic-action=\"true\"]').length"),
      0,
    );
    assert.equal(await visible(expectedScore), true);
  });

  assert.deepEqual(errors.map(String), []);
});
