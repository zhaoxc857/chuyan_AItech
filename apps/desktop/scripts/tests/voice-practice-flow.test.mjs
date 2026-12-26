import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const releasePackFixture = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/c01-release-pack.json", import.meta.url), "utf8"));
const reportSampleFixture = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/report-receipt-sample.json", import.meta.url), "utf8"));

function installStorageMock(t) {
  const store = new Map();
  const prev = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    writable: true,
    value: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => { store.set(k, String(v)); },
      removeItem: (k) => { store.delete(k); },
      clear: () => { store.clear(); },
    },
  });
  t.after(() => {
    if (prev) Object.defineProperty(globalThis, "localStorage", prev);
    else delete globalThis.localStorage;
  });
}

test("audio-recorder：WAV 编码、RIFF 时长解析与大小/格式校验", async () => {
  const loadSource = createSourceLoader();
  const { encodePcm16Wav, parseWavDurationMs, validateAudioFile } = loadSource("lib/audio-recorder.ts");

  const samples = new Float32Array(16000 * 1.5);
  const wavBlob = encodePcm16Wav(samples, 16000, 16000);
  const wavBuffer = await wavBlob.arrayBuffer();
  assert.equal(parseWavDurationMs(wavBuffer), 1500);

  const wavFile = new File([wavBlob], "sample.wav", { type: "audio/wav" });
  const valid = await validateAudioFile(wavFile);
  assert.deepEqual(valid, { ok: true, durationMs: 1500 });

  const badExt = new File([new Uint8Array([1, 2, 3])], "note.txt", { type: "text/plain" });
  const badExtRes = await validateAudioFile(badExt);
  assert.equal(badExtRes.ok, false);

  const tooBig = new File([new Uint8Array(8 * 1024 * 1024 + 16)], "huge.wav", { type: "audio/wav" });
  const tooBigRes = await validateAudioFile(tooBig);
  assert.equal(tooBigRes.ok, false);

  const longHeader = new Uint8Array(44);
  const view = new DataView(longHeader.buffer);
  longHeader.set([82, 73, 70, 70], 0);
  view.setUint32(4, 36 + 16000 * 2 * 130, true);
  longHeader.set([87, 65, 86, 69, 102, 109, 116, 32], 8);
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, 16000, true);
  view.setUint32(28, 32000, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  longHeader.set([100, 97, 116, 97], 36);
  view.setUint32(40, 16000 * 2 * 130, true);
  const longFile = new File([longHeader], "long.wav", { type: "audio/wav" });
  const longRes = await validateAudioFile(longFile);
  assert.equal(longRes.ok, false);

  // 非有限采样（Infinity / NaN）不得在插值时污染相邻有限采样
  const adjBlob = encodePcm16Wav(new Float32Array([0.5, Infinity]), 16000, 16000);
  const adjView = new DataView(await adjBlob.arrayBuffer());
  assert.equal(adjView.getInt16(44, true), Math.round(0.5 * 0x7fff));
  assert.equal(adjView.getInt16(46, true), 0);

  const edgeBlob = encodePcm16Wav(new Float32Array([Number.NaN, -Infinity, -1.5, 1.5, 0.25]), 16000, 16000);
  const edgeView = new DataView(await edgeBlob.arrayBuffer());
  assert.deepEqual(
    [0, 1, 2, 3, 4].map((idx) => edgeView.getInt16(44 + idx * 2, true)),
    [0, 0, -32768, 32767, Math.round(0.25 * 0x7fff)],
  );
});

test("mock 语音链路：同意门校验、上传幂等、转写确认、丢弃及声学指标与主分隔离", async (t) => {
  installStorageMock(t);
  const loadSource = createSourceLoader({
    mocks: {
      "../../../../../contracts/fixtures/c01-release-pack.json": releasePackFixture,
      "../../../../../contracts/fixtures/report-receipt-sample.json": reportSampleFixture,
    },
  });
  const db = loadSource("lib/mock/db.ts");
  const { handleMockRequest, MockHttpError } = loadSource("lib/mock/handlers.ts");

  db.resetState();
  const principal = db.createPrincipal("account", "voice-tester", "pw-123456");
  const sessionToken = db.issueToken(principal.id);
  const csrf = db.csrfForSession(sessionToken);

  const req = (method, path, body = null, extraHeaders = {}) =>
    handleMockRequest({
      method,
      path,
      query: new URLSearchParams(),
      body,
      headers: {
        "x-mock-session": sessionToken,
        ...(method !== "GET" ? { "x-csrf-token": csrf, "idempotency-key": `k-${Math.random()}` } : {}),
        ...extraHeaders,
      },
    });

  const caps = req("GET", "/me/model-connection/capabilities").body;
  assert.equal(caps.voice_capabilities.local_asr_ready, true);
  assert.equal(caps.voice_capabilities.local_tts_available, true);
  assert.equal(caps.voice_capabilities.asr_requires_egress_consent, false);

  const detail = req("GET", "/scenarios/c01").body;
  assert.equal(detail.modalitySupport.voice, true);
  assert.equal(detail.consentRequirements.some((item) => item.purpose === "voice_asr_egress"), false);

  // 默认本机/模拟模式下，仅授予 training_notice 与 text_egress 即可创建并完成语音轮次（无需 voice_asr_egress）
  req("PUT", "/me/consents/training_notice", { granted: true, noticeVersion: "1.0.0" });
  req("PUT", "/me/consents/text_egress", { granted: true, noticeVersion: "1.0.0" });
  const localVoiceSession = req("POST", "/sessions", { scenarioId: "c01", releaseId: detail.releaseId, modality: "voice" }).body;
  assert.equal(localVoiceSession.modality, "voice");
  const second = req("POST", "/sessions", { scenarioId: "c01", releaseId: detail.releaseId, modality: "text" }).body;
  db.getState().sessions[second.sessionId].updatedAt = "2001-02-03T00:00:00Z";
  const summary = handleMockRequest({
    method: "GET", path: "/sessions", query: new URLSearchParams("view=training"),
    headers: { "x-mock-session": sessionToken }, body: null,
  }).body;
  assert.deepEqual(summary.items.map(item => item.sessionId), [localVoiceSession.sessionId]);
  assert.equal(summary.nextCursor, null);
  assert.equal(req("GET", "/sessions").body.items.length, 2);

  // 打开外部 ASR 出境开关后，voice_asr_egress 成为必需同意
  globalThis.localStorage.setItem("career-sim.mock.asr_egress", "1");
  const egressDetail = req("GET", "/scenarios/c01").body;
  assert.ok(egressDetail.consentRequirements.some((item) => item.purpose === "voice_asr_egress"));
  assert.throws(
    () => req("POST", "/sessions", { scenarioId: "c01", releaseId: detail.releaseId, modality: "voice" }),
    (err) => err instanceof MockHttpError && err.code === "CONSENT_REQUIRED" && err.status === 403,
  );

  req("PUT", "/me/consents/voice_asr_egress", { granted: true, noticeVersion: "1.0.0" });
  const created = req("POST", "/sessions", { scenarioId: "c01", releaseId: detail.releaseId, modality: "voice" }).body;
  assert.equal(created.modality, "voice");
  globalThis.localStorage.removeItem("career-sim.mock.asr_egress");

  // 验证 mock TTS 合成（开场、未完成轮次 422、已完成轮次 200）与 ASR_PENDING 放弃
  const openTts = req("POST", `/sessions/${created.sessionId}/tts`, { source: "opening" });
  assert.equal(openTts.status, 200);
  assert.equal(openTts.headers["X-TTS-Provider"], "mock");
  assert.ok(openTts.body instanceof Blob && openTts.body.size >= 44);

  // 初始化第 1 轮语音轮次 -> 上传 FormData -> 幂等冲突检查 -> ASR 完成 -> 确认转写 -> 完成轮次
  const turn1 = req("POST", `/sessions/${created.sessionId}/turns`, { modality: "voice" }, { "if-match": `"${created.revision}"` }).body;
  assert.equal(turn1.state, "ASR_PENDING");
  assert.ok(turn1.uploadUrl.endsWith(`/turns/${turn1.turnId}/audio`));

  assert.throws(
    () => req("POST", `/sessions/${created.sessionId}/tts`, { source: "turn", turn_id: turn1.turnId }),
    (err) => err instanceof MockHttpError && err.code === "TTS_TEXT_UNAVAILABLE" && err.status === 422,
  );

  const formA = new FormData();
  formA.append("file", new File([new Uint8Array(64)], "a.wav", { type: "audio/wav" }));
  formA.append("durationMs", "4200");
  const upload1 = req(
    "POST",
    `/sessions/${created.sessionId}/turns/${turn1.turnId}/audio`,
    formA,
    { "if-match": `"${turn1.revision}"`, "idempotency-key": "same-upload-key" },
  ).body;

  // 相同 Idempotency-Key + 不同 FormData 文件必须被判为 409 IDEMPOTENCY_CONFLICT
  const formB = new FormData();
  formB.append("file", new File([new Uint8Array(128)], "b.wav", { type: "audio/wav" }));
  formB.append("durationMs", "8400");
  assert.throws(
    () => req(
      "POST",
      `/sessions/${created.sessionId}/turns/${turn1.turnId}/audio`,
      formB,
      { "if-match": `"${upload1.revision}"`, "idempotency-key": "same-upload-key" },
    ),
    (err) => err instanceof MockHttpError && err.code === "IDEMPOTENCY_CONFLICT" && err.status === 409,
  );

  db.completeAsrTurn(created.sessionId, turn1.turnId);
  const reviewTurn = req("GET", `/sessions/${created.sessionId}/turns/${turn1.turnId}`).body;
  assert.equal(reviewTurn.state, "TRANSCRIPT_REVIEW");
  assert.equal(reviewTurn.asrDraft.editable, true);
  assert.ok(reviewTurn.asrDraft.acoustic.speechRateCharsPerMin > 0);
  assert.match(reviewTurn.asrDraft.acoustic.notice, /本次使用模拟转写/);
  assert.ok(reviewTurn.allowedActions.includes("confirm_turn"));
  assert.ok(reviewTurn.allowedActions.includes("discard_turn"));

  const confirmed = req(
    "PUT",
    `/sessions/${created.sessionId}/turns/${turn1.turnId}/confirm`,
    { text: "修改后的语音作答内容，先对齐交付期限与阻塞原因。", source: "corrected_asr" },
    { "if-match": `"${reviewTurn.revision}"` },
  ).body;
  assert.equal(confirmed.state, "ROLE_PENDING");
  db.completeTurn(created.sessionId, turn1.turnId);
  const turnTts = req("POST", `/sessions/${created.sessionId}/tts`, { source: "turn", turn_id: turn1.turnId });
  assert.equal(turnTts.status, 200);
  assert.equal(turnTts.headers["X-TTS-Provider"], "mock");

  // 验证 ASR_PENDING 尚未上传录音的语音轮次也可直接放弃
  const sessionBeforeAsrDiscard = req("GET", `/sessions/${created.sessionId}`).body;
  const pendingVoiceTurn = req("POST", `/sessions/${created.sessionId}/turns`, { modality: "voice" }, { "if-match": `"${sessionBeforeAsrDiscard.revision}"` }).body;
  const pendingVoiceDetail = req("GET", `/sessions/${created.sessionId}/turns/${pendingVoiceTurn.turnId}`).body;
  assert.ok(pendingVoiceDetail.allowedActions.includes("discard_turn"));
  const asrDiscardRes = req("POST", `/sessions/${created.sessionId}/turns/${pendingVoiceTurn.turnId}/discard`, null, { "if-match": `"${pendingVoiceDetail.revision}"` });
  assert.equal(asrDiscardRes.status, 204);

  // 第 2 轮进入 TRANSCRIPT_REVIEW 后放弃
  const sessionAfter1 = req("GET", `/sessions/${created.sessionId}`).body;
  const turn2 = req("POST", `/sessions/${created.sessionId}/turns`, { modality: "voice" }, { "if-match": `"${sessionAfter1.revision}"` }).body;
  const form2 = new FormData();
  form2.append("file", new File([new Uint8Array(64)], "t2.wav", { type: "audio/wav" }));
  form2.append("durationMs", "3000");
  const up2 = req("POST", `/sessions/${created.sessionId}/turns/${turn2.turnId}/audio`, form2, { "if-match": `"${turn2.revision}"` }).body;
  db.completeAsrTurn(created.sessionId, turn2.turnId);
  const review2 = req("GET", `/sessions/${created.sessionId}/turns/${turn2.turnId}`).body;
  const discarded = req("POST", `/sessions/${created.sessionId}/turns/${turn2.turnId}/discard`, null, { "if-match": `"${review2.revision}"` });
  assert.equal(discarded.status, 204);
  const afterDiscard = req("GET", `/sessions/${created.sessionId}`).body;
  assert.equal(afterDiscard.progress.pendingTurn, null);
  assert.equal(up2.turnId, turn2.turnId);

  // 第 3 轮模拟 FAILED -> typed_recovery 恢复
  const turn3 = req("POST", `/sessions/${created.sessionId}/turns`, { modality: "voice" }, { "if-match": `"${afterDiscard.revision}"` }).body;
  const mockSession = db.getState().sessions[created.sessionId];
  const mockTurn3 = mockSession.turns.find((item) => item.turnId === turn3.turnId);
  mockTurn3.state = "FAILED";
  mockTurn3.failure = { code: "ASR_TIMEOUT", message: "转写超时", retryable: true, recoverableActions: ["confirm_turn", "discard_turn"] };
  const failedDetail = req("GET", `/sessions/${created.sessionId}/turns/${turn3.turnId}`).body;
  assert.ok(failedDetail.allowedActions.includes("confirm_turn"));
  const recovered = req(
    "PUT",
    `/sessions/${created.sessionId}/turns/${turn3.turnId}/confirm`,
    { text: "文字补救作答：提出两个风险可控的替代排期方案。", source: "typed_recovery" },
    { "if-match": `"${failedDetail.revision}"` },
  ).body;
  assert.equal(recovered.state, "ROLE_PENDING");
  db.completeTurn(created.sessionId, turn3.turnId);

  // 声学辅助指标进入 auxiliaryMetrics.acoustic，不影响 dimensions[*].score 或 overallScore
  const textSession = db.createSession(principal.id, "text");
  for (const turn of mockSession.turns.filter((item) => item.state === "COMPLETE")) {
    const tText = db.createTurn(textSession, turn.utterances.find((u) => u.role === "student").text);
    db.completeTurn(textSession.sessionId, tText.turnId);
  }
  const voiceReport = db.buildReport(mockSession);
  const textReport = db.buildReport(textSession);
  assert.ok(voiceReport.auxiliaryMetrics?.acoustic);
  assert.match(voiceReport.auxiliaryMetrics.acoustic.notice, /本次使用模拟转写/);
  assert.equal(textReport.auxiliaryMetrics, undefined);
  assert.equal(voiceReport.overallScore, textReport.overallScore);
  assert.deepEqual(voiceReport.dimensions, textReport.dimensions);
});

test("AcousticMetricsCard 与报告页隔离：有声学数据时独立展示，缺失时不渲染", () => {
  const driver = createPageDriver();
  const baseReport = {
    sessionId: "s-1",
    reportId: "r-1",
    releaseId: "rel-1",
    scenarioTitle: "合成任务",
    overallScoreDisplay: "72.5",
    summary: "合成摘要",
    notice: "合成口径",
    criteria: [],
    dimensions: [{ code: "D1", name: "需求澄清", status: "observed", score: 72.5, weight: 1, criteria: ["D1.1"], observedCriteria: 1 }],
    coverage: { observedCriteria: 1, boundCriteria: 1 },
    comparisonKey: { providerProfileId: "mock-poc-01", scorerPolicyVersion: "1.0.0" },
  };
  let currentReport = baseReport;
  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks },
      "next/navigation": { useSearchParams: () => new URLSearchParams({ session: "s-1" }) },
      "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
      "@/components/shell/PageHeader": { PageHeader: () => null },
      "@/components/domain/ChartContainer": { ChartContainer: ({ table, children }) => [children, table] },
      "@/components/domain/charts/DimensionRadar": { DimensionRadar: () => null },
      "@/components/domain/CriterionCard": { CriterionCard: () => null },
      "@/components/ui/Dialog": { Dialog: () => null },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: (_fn, deps) =>
          deps[0] === "s-1"
            ? { data: currentReport, loading: false, error: null, reload: () => {} }
            : { data: [], loading: false, error: null, reload: () => {} },
      },
      "@/lib/announcer": { announce: () => {} },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => ({ status: 200, ok: true, json: async () => ({}), header: () => null }) },
    },
  });

  const ReportPage = loadSource("app/report/page.tsx").default;
  const withoutAcoustic = textContent(driver.render(ReportPage));
  assert.equal(withoutAcoustic.includes("表达声学参考"), false);
  assert.ok(withoutAcoustic.includes("72.5"));

  currentReport = {
    ...baseReport,
    auxiliaryMetrics: {
      acoustic: {
        speechRateCharsPerMin: 198.4,
        pauseCount: 3,
        totalPauseSec: 2.1,
        meanPauseSec: 0.7,
        fillerWordCount: 2,
        fillerRate: 0.04,
        effectiveSpeechSec: 18.5,
        sampleCount: 2,
      },
    },
  };
  const withAcoustic = textContent(driver.render(ReportPage));
  assert.ok(withAcoustic.includes("表达声学参考"));
  assert.ok(withAcoustic.includes("辅助参考 · 不计分"));
  assert.ok(withAcoustic.includes("198.4 字/分"));
  assert.ok(withAcoustic.includes("72.5"));
});

test("PracticePage 语音状态机回归：上传失败刷新恢复、转写草稿防覆盖、弃轮防回流及终态屏蔽 FAILED", async (t) => {
  const sessionStore = new Map();
  const prevWindow = Object.getOwnPropertyDescriptor(globalThis, "window");
  Object.defineProperty(globalThis, "window", {
    configurable: true,
    writable: true,
    value: {
      sessionStorage: {
        getItem: (k) => (sessionStore.has(k) ? sessionStore.get(k) : null),
        setItem: (k, v) => { sessionStore.set(k, String(v)); },
        removeItem: (k) => { sessionStore.delete(k); },
        clear: () => { sessionStore.clear(); },
      },
    },
  });
  t.after(() => {
    if (prevWindow) Object.defineProperty(globalThis, "window", prevWindow);
    else delete globalThis.window;
  });

  function mountPractice(sessionId, handlers) {
    const driver = createPageDriver();
    const pollers = Array.from({ length: 2 }, () => ({
      options: null,
      starts: 0,
      refreshes: 0,
      stops: 0,
      start() { this.starts += 1; },
      stop() { this.stops += 1; },
      pollNow() { this.refreshes += 1; },
    }));
    let pollIndex = 0;
    const loadSource = createSourceLoader({
      mocks: {
        react: { ...React, ...driver.hooks },
        "next/navigation": {
          useSearchParams: () => new URLSearchParams({ session: sessionId }),
          useRouter: () => ({ push: () => {}, replace: () => {} }),
        },
        "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
        "@/components/shell/PageHeader": { PageHeader: () => null },
        "@/components/domain/AnswerComposer": {
          AnswerComposer: ({ label, value, onChange, disabled, onSubmit, error }) =>
            React.createElement(
              "div",
              null,
              label ? React.createElement("label", { htmlFor: "answer" }, label) : null,
              React.createElement("textarea", {
                id: "answer",
                value,
                disabled,
                onSubmit,
                error,
                onChange: (event) => onChange(event.target.value),
              }),
            ),
        },
        "@/components/ui/Dialog": { Dialog: () => null },
        "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
        "@/hooks/usePolling": {
          usePolling: (options) => {
            const p = pollers[pollIndex++];
            p.options = options;
            return p;
          },
        },
        "@/lib/announcer": { announce: () => {} },
        "@/lib/settings": {
          apiMode: () => "mock",
          getApiBaseUrl: () => "/api/v1",
          useSettings: () => ({
            theme: "system",
            mode: "mock",
            apiBaseUrl: "",
            ttsAutoPlay: false,
            setTheme: () => {},
            setMode: () => {},
            setApiBaseUrl: () => {},
            setTtsAutoPlay: () => {},
          }),
        },
        "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => {} },
        "@/lib/mock": {
          mockRequest: async (req) => {
            if (req.method === "GET" && req.path === "/auth/csrf") {
              return { status: 200, ok: true, json: async () => ({ csrfToken: "csrf", headerName: "X-CSRF-Token" }), header: () => null };
            }
            return handlers(req);
          },
        },
      },
    });
    const PracticePage = loadSource("app/practice/page.tsx").default;
    let tree;
    const render = () => {
      pollIndex = 0;
      tree = driver.render(PracticePage);
      assert.equal(pollIndex, 2);
      return tree;
    };
    render();
    return {
      pollers,
      render,
      text: () => textContent(tree),
      nodes: (pred) => findNodes(tree, pred),
      receiveSession: (res) => { pollers[0].options.onResult(res); render(); },
      receiveTurn: (res) => { pollers[1].options.onResult(res); render(); },
      async settle() { await nextTurn(); render(); },
    };
  }

  const baseSession = {
    sessionId: "v-sess-1",
    revision: 1,
    state: "OPEN",
    modality: "voice",
    allowedActions: ["view_status", "create_turn", "submit", "abandon"],
    scenarioTitle: "合成语音回归",
    scenarioStableKey: "c01",
    releaseId: "rel-1",
    phaseCode: "impact_ack",
    recentTurns: [],
    progress: {
      completedTurns: 0,
      maxCompletedTurns: 6,
      pendingTurn: null,
      phases: [{ code: "impact_ack", name: "影响澄清", status: "active" }],
    },
    opening: { roleText: "开场白", studentHint: "先回应对方" },
  };

  // 1) 上传失败 + 刷新：恢复 awaitingAudioTurnId，不陷入死锁，也不重复 createTurn
  let createCalls = 0;
  let uploadCalls = 0;
  let shouldFailUpload = true;
  const apiHandler = (req) => {
    if (req.method === "POST" && req.path === "/sessions/v-sess-1/turns") {
      createCalls += 1;
      return {
        status: 202,
        ok: true,
        json: async () => ({
          id: "v-turn-1",
          turnId: "v-turn-1",
          sessionId: "v-sess-1",
          ordinal: 1,
          modality: "voice",
          state: "ASR_PENDING",
          revision: 2,
          statusUrl: "/api/v1/sessions/v-sess-1/turns/v-turn-1",
        }),
        header: () => null,
      };
    }
    if (req.method === "POST" && req.path === "/sessions/v-sess-1/turns/v-turn-1/audio") {
      uploadCalls += 1;
      if (shouldFailUpload) {
        return {
          status: 503,
          ok: false,
          json: async () => ({ code: "PROVIDER_UNAVAILABLE", message: "上传暂不可用", requestId: "req-up", retryable: true }),
          header: () => null,
        };
      }
      return {
        status: 202,
        ok: true,
        json: async () => ({
          id: "v-turn-1",
          turnId: "v-turn-1",
          sessionId: "v-sess-1",
          ordinal: 1,
          modality: "voice",
          state: "ASR_PENDING",
          revision: 3,
          statusUrl: "/api/v1/sessions/v-sess-1/turns/v-turn-1",
        }),
        header: () => null,
      };
    }
    if (req.method === "POST" && req.path === "/sessions/v-sess-1/turns/v-turn-1/discard") {
      return { status: 204, ok: true, json: async () => ({}), header: () => null };
    }
    throw new Error(`unexpected request: ${req.method} ${req.path}`);
  };

  const { encodePcm16Wav } = createSourceLoader()("lib/audio-recorder.ts");
  const attachAndUpload = async (page) => {
    const wavBlob = encodePcm16Wav(new Float32Array(16000), 16000, 16000);
    const wavFile = new File([wavBlob], "sample.wav", { type: "audio/wav" });
    const fileInput = page.nodes((n) => n.type === "input" && n.props.id === "voice-audio-file")[0];
    assert.ok(fileInput);
    const target = { files: [wavFile], value: "sample.wav" };
    fileInput.props.onChange({ target });
    assert.equal(target.value, "");
    await new Promise((r) => setTimeout(r, 20));
    page.render();
    const uploadBtn = page.nodes((n) => n.type === "button" && textContent(n) === "上传并转写")[0];
    assert.ok(uploadBtn);
    assert.equal(uploadBtn.props.disabled, false);
    uploadBtn.props.onClick();
    await new Promise((r) => setTimeout(r, 20));
    page.render();
  };

  const page1 = mountPractice("v-sess-1", apiHandler);
  page1.receiveSession(baseSession);
  await attachAndUpload(page1);
  assert.equal(createCalls, 1);
  assert.equal(uploadCalls, 1);
  assert.equal(sessionStore.get("cs_awaiting_audio_turn:v-sess-1"), "v-turn-1");

  // 模拟整页刷新：全新组件实例通过 sessionStorage + ASR_PENDING 恢复可重传状态
  const page2 = mountPractice("v-sess-1", apiHandler);
  page2.receiveSession({
    ...baseSession,
    revision: 2,
    progress: { ...baseSession.progress, pendingTurn: { turnId: "v-turn-1", state: "ASR_PENDING" } },
  });
  assert.ok(page2.text().includes("等待上传本轮音频"));
  assert.equal(page2.text().includes("正在上传并转写录音"), false);
  const fileInputAfterReload = page2.nodes((n) => n.type === "input" && n.props.id === "voice-audio-file")[0];
  const recordBtnAfterReload = page2.nodes((n) => n.type === "button" && textContent(n) === "开始录音")[0];
  assert.equal(fileInputAfterReload.props.disabled, false);
  assert.equal(recordBtnAfterReload.props.disabled, false);

  shouldFailUpload = false;
  await attachAndUpload(page2);
  assert.equal(createCalls, 1, "刷新重传不得重复创建轮次");
  assert.equal(uploadCalls, 2);
  assert.equal(sessionStore.has("cs_awaiting_audio_turn:v-sess-1"), false);

  // ASR 队列重试会在同一 revision 下恢复。失败码的 retryable 既可能漏报，也可能在终态为真。
  for (const manualDraft of ["", "我先核实影响，再回复解决时间。"]) {
    const sameTurnSession = (state) => ({
      ...baseSession,
      revision: 3,
      progress: { ...baseSession.progress, pendingTurn: { turnId: "v-turn-1", state } },
    });
    const failed = {
      turnId: "v-turn-1", sessionId: baseSession.sessionId, ordinal: 1, revision: 3,
      state: "FAILED", modality: "voice", phaseCode: "impact_ack", roleMode: "model",
      utterances: [], allowedActions: ["confirm_turn", "discard_turn", "view_status"],
      failure: { code: "ASR_TIMEOUT", message: "暂未获取转写结果", retryable: Boolean(manualDraft) },
    };
    const confirmations = [];
    const recovering = mountPractice(baseSession.sessionId, (req) => {
      if (req.method !== "PUT" || !req.path.endsWith("/confirm")) return apiHandler(req);
      confirmations.push(req.body);
      if (req.body.source === "typed_recovery") {
        return {
          status: 409, ok: false, header: () => null,
          json: async () => ({ code: "TURN_NOT_CONFIRMABLE", message: "轮次已更新" }),
        };
      }
      return { status: 202, ok: true, header: () => null, json: async () => ({ state: "ROLE_PENDING", revision: 4 }) };
    });
    recovering.receiveSession(sameTurnSession("FAILED"));
    recovering.receiveTurn(failed);
    const turnPoll = recovering.pollers[1];
    assert.equal(turnPoll.options.isTerminal(failed), true);
    const refreshes = turnPoll.refreshes;
    recovering.receiveSession(sameTurnSession("FAILED"));
    assert.equal(turnPoll.refreshes, refreshes, "终态失败保持文字补救，不循环查轮次");
    assert.match(recovering.text(), /改用文字发送本轮/);
    const editor = () => recovering.nodes((n) => n.type === "textarea" && n.props.id === "answer")[0];
    const checkInvisible = async (label) => {
      for (const blank of ["　 ", "\u200b\u200d\ufe0f"]) {
        editor().props.onChange({ target: { value: blank } });
        recovering.render();
        assert.equal(recovering.nodes((n) => n.type === "button" && textContent(n) === label)[0].props.disabled, true);
        assert.match(editor().props.error, /可见字符/);
        editor().props.onSubmit();
        await recovering.settle();
        assert.deepEqual(confirmations, [], "快捷键也不能提交空白作答");
      }
    };
    if (!manualDraft) await checkInvisible("改用文字发送本轮");
    if (manualDraft) {
      editor().props.onChange({ target: { value: manualDraft } });
      recovering.render();
      recovering.nodes((n) => n.type === "button" && textContent(n) === "改用文字发送本轮")[0].props.onClick();
      await recovering.settle();
      assert.equal(turnPoll.refreshes, refreshes + 1, "提交与重试成功同时发生时立即同步");
      assert.deepEqual(confirmations, [{ source: "typed_recovery", text: manualDraft }]);
    }
    const previous = turnPoll.refreshes;
    recovering.receiveSession(sameTurnSession("TRANSCRIPT_REVIEW"));
    assert.equal(turnPoll.refreshes, previous + 1, "后台重试成功后主动取回同一轮转写");
    recovering.receiveTurn({
      ...failed, state: "TRANSCRIPT_REVIEW", failure: undefined,
      asrDraft: { text: "队列重试得到的转写", editable: true },
    });
    assert.match(recovering.text(), /待核对转写/);
    assert.equal(editor().props.value, manualDraft || "队列重试得到的转写");
    assert.doesNotMatch(recovering.text(), /该轮次已不能确认|轮次已更新/);
    recovering.receiveSession(sameTurnSession("TRANSCRIPT_REVIEW"));
    assert.equal(turnPoll.refreshes, previous + 1, "核对期间不重复取回同一草稿");
    if (!manualDraft) await checkInvisible("确认并发送作答");
    if (manualDraft) {
      assert.match(recovering.text(), /查看原始转写/);
      assert.match(recovering.text(), /队列重试得到的转写/);
      assert.equal(confirmations.length, 1, "不自动提交手输的草稿");
      recovering.nodes((n) => n.type === "button" && textContent(n) === "确认并发送作答")[0].props.onClick();
      await recovering.settle();
      assert.deepEqual(confirmations[1], { source: "corrected_asr", text: manualDraft });
    }
  }

  // 2) TRANSCRIPT_REVIEW 阶段 revision 变化不得覆盖用户正在编辑的转写草稿
  page2.receiveTurn({
    schemaVersion: "1.0.0",
    turnId: "v-turn-1",
    sessionId: "v-sess-1",
    ordinal: 1,
    state: "TRANSCRIPT_REVIEW",
    modality: "voice",
    roleMode: "model",
    phaseCode: "impact_ack",
    question: { text: "问题" },
    utterances: [],
    asrDraft: { text: "原始转写草稿", editable: true, quality: "complete", expiresAt: "2099-01-01T00:00:00Z" },
    allowedActions: ["confirm_turn", "discard_turn", "view_status"],
    revision: 4,
    createdAt: "2026-11-30T00:00:00Z",
  });
  const textareaBefore = page2.nodes((n) => n.type === "textarea" && n.props.id === "answer")[0];
  assert.equal(textareaBefore.props.value, "原始转写草稿");
  textareaBefore.props.onChange({ target: { value: "用户精心修改后的作答" } });
  page2.render();
  page2.receiveTurn({
    schemaVersion: "1.0.0",
    turnId: "v-turn-1",
    sessionId: "v-sess-1",
    ordinal: 1,
    state: "TRANSCRIPT_REVIEW",
    modality: "voice",
    roleMode: "model",
    phaseCode: "impact_ack",
    question: { text: "问题" },
    utterances: [],
    asrDraft: { text: "原始转写草稿", editable: true, quality: "complete", expiresAt: "2099-01-01T00:00:00Z" },
    allowedActions: ["confirm_turn", "discard_turn", "view_status"],
    revision: 5,
    createdAt: "2026-11-30T00:00:00Z",
  });
  const textareaAfter = page2.nodes((n) => n.type === "textarea" && n.props.id === "answer")[0];
  assert.equal(textareaAfter.props.value, "用户精心修改后的作答");

  // 3) 不刷新弃轮后，旧 revision 的在途 sessionPolling（甚至同 turnId 残留快照）不得回流死锁
  const discardBtn = page2.nodes((n) => n.type === "button" && textContent(n) === "放弃本轮录音")[0];
  discardBtn.props.onClick();
  await page2.settle();
  assert.ok(page2.nodes((n) => n.type === "button" && textContent(n) === "上传并转写").length > 0);
  page2.receiveSession({
    ...baseSession,
    revision: 4,
    progress: { ...baseSession.progress, pendingTurn: { turnId: "v-turn-1", state: "TRANSCRIPT_REVIEW" } },
  });
  assert.equal(page2.text().includes("正在等待扮演回应"), false);
  page2.receiveSession({
    ...baseSession,
    revision: 6,
    progress: { ...baseSession.progress, pendingTurn: { turnId: "v-turn-1", state: "TRANSCRIPT_REVIEW" } },
  });
  assert.equal(page2.text().includes("正在等待扮演回应"), false);

  // 上传失败后可重传。仅当服务端确认放弃时才清理本轮试听与待上传录音。
  shouldFailUpload = true;
  let discardFails = true;
  const pageDiscard = mountPractice(baseSession.sessionId, (req) => {
    if (discardFails && req.method === "POST" && req.path.endsWith("/discard")) {
      return {
        status: 503, ok: false, header: () => null,
        json: async () => ({ code: "PROVIDER_UNAVAILABLE", message: "稍后重试" }),
      };
    }
    return apiHandler(req);
  });
  pageDiscard.receiveSession(baseSession);
  await attachAndUpload(pageDiscard);
  const discardRecording = async () => {
    pageDiscard.nodes((n) => n.type === "button" && textContent(n) === "放弃本轮")[0].props.onClick();
    await pageDiscard.settle();
  };
  const canUpload = () => !pageDiscard.nodes((n) =>
    n.type === "button" && textContent(n) === "上传并转写")[0].props.disabled;
  const preview = () => pageDiscard.nodes((n) => n.type === "audio")[0]?.props.src;
  const originalPreview = preview();
  assert.ok(originalPreview);
  await discardRecording();
  assert.equal(preview(), originalPreview, "放弃失败仍可试听及重传");
  assert.equal(canUpload(), true);
  assert.equal(sessionStore.get("cs_awaiting_audio_turn:v-sess-1"), "v-turn-1");
  discardFails = false;
  await discardRecording();
  assert.equal(sessionStore.has("cs_awaiting_audio_turn:v-sess-1"), false);
  assert.equal(preview(), undefined, "放弃成功后下一轮必须移除旧录音");
  assert.doesNotMatch(pageDiscard.text(), /sample\.wav/);
  assert.equal(canUpload(), false);

  // 验证 turn 离开 ASR_PENDING / pendingTurn 变化 / 非 OPEN 会话均会清理持久化条目
  sessionStore.set("cs_awaiting_audio_turn:v-sess-clear", "t-stale");
  const pageClear = mountPractice("v-sess-clear", apiHandler);
  pageClear.receiveSession({
    ...baseSession,
    sessionId: "v-sess-clear",
    state: "REPORT_READY",
    recentTurns: [{
      turnId: "t-fail",
      ordinal: 1,
      state: "FAILED",
      modality: "voice",
      roleMode: "model",
      phaseCode: "impact_ack",
      question: { text: "问题" },
      studentAnswer: null,
      createdAt: "2026-11-30T00:00:00Z",
    }],
  });
  assert.equal(sessionStore.has("cs_awaiting_audio_turn:v-sess-clear"), false);
  // 4) REPORT_READY 与 ABANDONED 会话不得水合末尾 FAILED 轮次
  assert.equal(pageClear.text().includes("FAILED"), false);
  assert.equal(pageClear.text().includes("处理失败"), false);

  const pageAbandoned = mountPractice("v-sess-abandoned", apiHandler);
  pageAbandoned.receiveSession({
    ...baseSession,
    sessionId: "v-sess-abandoned",
    state: "ABANDONED",
    recentTurns: [{
      turnId: "t-fail-2",
      ordinal: 1,
      state: "FAILED",
      modality: "voice",
      roleMode: "model",
      phaseCode: "impact_ack",
      question: { text: "问题" },
      studentAnswer: null,
      createdAt: "2026-11-30T00:00:00Z",
    }],
  });
  assert.equal(pageAbandoned.text().includes("FAILED"), false);
  assert.equal(pageAbandoned.text().includes("处理失败"), false);
});

test("模拟转写固定样例必须提示核对，不能把计算出的样例语速当作个人录音数据", () => {
  const driver = createPageDriver();
  const load = createSourceLoader({ mocks: { react: { ...React, ...driver.hooks } } });
  const { VoiceTurnPanel } = load("components/domain/VoiceTurnPanel.tsx");
  const render = notice => driver.render(() => React.createElement(VoiceTurnPanel, {
    draftText: "演示样例",
    turnDetail: { state: "TRANSCRIPT_REVIEW", allowedActions: ["confirm_turn"],
      asrDraft: { text: "演示样例", acoustic: { notice, speechRateCharsPerMin: 20700, effectiveSpeechSec: 0.2 } } },
  }));
  const sample = render("本次使用模拟转写，声学数据仅供演示。");
  assert.match(textContent(sample), /模拟转写.*示例.*确认并发送作答/s);
  assert.doesNotMatch(textContent(sample), /字\/分|识别出的文本/);
  assert.match(textContent(render("按时长估算")), /本次录音声学参考/);
});

test("语音结束：录音、校验、上传失败及未确认转写期间均不得静默结束", async () => {
  const driver = createPageDriver();
  let check, start, stop, submitted = 0;
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "@/components/domain/AnswerComposer": { AnswerComposer: () => null },
    "@/lib/audio-recorder": {
      AUDIO_FILE_ACCEPT: "audio/wav",
      validateAudioFile: () => new Promise(resolve => { check = resolve; }),
      createVoiceRecorder: () => ({
        start: () => new Promise(resolve => { start = resolve; }),
        stop: () => new Promise(resolve => { stop = resolve; }),
        dispose() {},
      }),
    },
  } });
  const { VoiceTurnPanel } = load("components/domain/VoiceTurnPanel.tsx");
  const file = new File([new Uint8Array(64)], "本机录音.wav", { type: "audio/wav" });
  const props = {
    canCreateTurn: true, canSubmit: true, turnLimitReached: false, remainingTurns: 3, nextOrdinal: 3,
    pendingTurnId: null, awaitingAudioTurnId: null, turnDetail: null, draftText: "", submitting: false,
    onUploadVoice: async () => false, onSubmitSession: () => { submitted++; },
  };
  const render = () => driver.render(() => React.createElement(VoiceTurnPanel, props));
  const button = (name) => findNodes(render(), n => n.type === "button" && textContent(n) === name)[0];
  const blocked = () => {
    const finish = button("结束并评分");
    assert.equal(finish.props.disabled, true);
    finish.props.onClick({ preventDefault() {} });
    assert.equal(submitted, 0);
  };
  button("开始录音").props.onClick();
  blocked();
  start();
  await nextTurn();
  blocked();
  button("停止录音").props.onClick();
  blocked();
  stop({ file, durationMs: 300 });
  await nextTurn();
  blocked();
  button("移除未上传录音").props.onClick();
  assert.equal(button("结束并评分").props.disabled, false);
  const input = findNodes(render(), n => n.props.id === "voice-audio-file")[0];
  input.props.onChange({ target: { files: [file] } });
  blocked();
  check({ ok: true, durationMs: 300 });
  await nextTurn();
  blocked();
  button("上传并转写").props.onClick();
  await nextTurn();
  assert.match(textContent(render()), /本机录音.wav/);
  blocked();
  button("移除未上传录音").props.onClick();
  assert.equal(button("结束并评分").props.disabled, false);
  props.onUploadVoice = async () => true;
  button("开始录音").props.onClick();
  start();
  await nextTurn();
  button("停止录音").props.onClick();
  stop({ file, durationMs: 2200 });
  await nextTurn();
  assert.match(textContent(render()), /00:02\s*\/\s*02:00/);
  button("上传并转写").props.onClick();
  await nextTurn();
  assert.match(textContent(render()), /00:00\s*\/\s*02:00/);
  props.awaitingAudioTurnId = "voice";
  blocked();
  props.pendingTurnId = "voice";
  props.awaitingAudioTurnId = null;
  blocked();
  props.turnDetail = { state: "TRANSCRIPT_REVIEW", allowedActions: ["confirm_turn", "discard_turn"] };
  assert.equal(button("结束并评分"), undefined);
  assert.ok(button("确认并发送作答"));
  assert.ok(button("放弃本轮录音"));
});

test("VoiceTurnPanel 与 mock db：非授权失败轮次隐藏 confirm_turn 且丢弃后清除 acoustic", async (t) => {
  installStorageMock(t);
  const loadSource = createSourceLoader({
    mocks: {
      "../../../../../contracts/fixtures/c01-release-pack.json": releasePackFixture,
      "../../../../../contracts/fixtures/report-receipt-sample.json": reportSampleFixture,
    },
  });
  const db = loadSource("lib/mock/db.ts");
  const { handleMockRequest, MockHttpError } = loadSource("lib/mock/handlers.ts");

  db.resetState();
  const principal = db.createPrincipal("account", "voice-gap2-tester", "pw-123456");
  const token = db.issueToken(principal.id);
  const csrf = db.csrfForSession(token);
  const req = (method, path, body = null, extra = {}) =>
    handleMockRequest({
      method,
      path,
      query: new URLSearchParams(),
      body,
      headers: {
        "x-mock-session": token,
        ...(method !== "GET" ? { "x-csrf-token": csrf, "idempotency-key": `k-${Math.random()}` } : {}),
        ...extra,
      },
    });
  req("PUT", "/me/consents/training_notice", { granted: true, noticeVersion: "1.0.0" });
  req("PUT", "/me/consents/text_egress", { granted: true, noticeVersion: "1.0.0" });
  req("PUT", "/me/consents/voice_asr_egress", { granted: true, noticeVersion: "1.0.0" });
  const detail = req("GET", "/scenarios/c01").body;
  const created = req("POST", "/sessions", { scenarioId: "c01", releaseId: detail.releaseId, modality: "voice" }).body;
  const t1 = req("POST", `/sessions/${created.sessionId}/turns`, { modality: "voice" }, { "if-match": `"${created.revision}"` }).body;
  const form = new FormData();
  form.append("file", new File([new Uint8Array(64)], "a.wav", { type: "audio/wav" }));
  form.append("durationMs", "3000");
  req("POST", `/sessions/${created.sessionId}/turns/${t1.turnId}/audio`, form, { "if-match": `"${t1.revision}"` });
  db.completeAsrTurn(created.sessionId, t1.turnId);
  const revTurn = req("GET", `/sessions/${created.sessionId}/turns/${t1.turnId}`).body;
  req(
    "PUT",
    `/sessions/${created.sessionId}/turns/${t1.turnId}/confirm`,
    { text: "已确认的语音转写文本。", source: "corrected_asr" },
    { "if-match": `"${revTurn.revision}"` },
  );
  const mockTurn = db.getState().sessions[created.sessionId].turns.find((item) => item.turnId === t1.turnId);
  mockTurn.state = "FAILED";
  mockTurn.failure = { code: "PROVIDER_TIMEOUT", message: "扮演超时", retryable: true, recoverableActions: ["discard_turn"] };
  const failedActorDetail = req("GET", `/sessions/${created.sessionId}/turns/${t1.turnId}`).body;
  assert.deepEqual(failedActorDetail.allowedActions, ["discard_turn", "view_status"]);
  const sessionDuringFailed = req("GET", `/sessions/${created.sessionId}`).body;
  assert.equal(sessionDuringFailed.progress.pendingTurn?.turnId, t1.turnId);
  assert.equal(sessionDuringFailed.progress.pendingTurn?.state, "FAILED");
  assert.equal(sessionDuringFailed.progress.canSubmit, false);
  assert.equal(sessionDuringFailed.allowedActions.includes("create_turn"), false);
  assert.equal(sessionDuringFailed.allowedActions.includes("submit"), false);
  assert.throws(
    () =>
      req(
        "POST",
        `/sessions/${created.sessionId}/turns`,
        { modality: "text", text: "并发轮次" },
        { "if-match": `"${sessionDuringFailed.revision}"` },
      ),
    (err) => err instanceof MockHttpError && err.status === 409 && err.code === "TURN_PENDING",
  );
  assert.throws(
    () =>
      req(
        "PUT",
        `/sessions/${created.sessionId}/turns/${t1.turnId}/confirm`,
        { text: "试图覆盖", source: "typed_recovery" },
        { "if-match": `"${failedActorDetail.revision}"` },
      ),
    (err) => err instanceof MockHttpError && err.status === 409 && err.code === "TURN_NOT_CONFIRMABLE",
  );
  req("POST", `/sessions/${created.sessionId}/turns/${t1.turnId}/discard`, null, { "if-match": `"${failedActorDetail.revision}"` });
  assert.equal(mockTurn.state, "DISCARDED");
  assert.equal(mockTurn.acoustic, null);

  // VoiceTurnPanel 渲染：allowedActions 无 confirm_turn 时不得渲染文字补救输入框与按钮
  const driver = createPageDriver();
  const uiLoader = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks, useId: () => "id-1" },
      "@/lib/audio-recorder": {
        AUDIO_FILE_ACCEPT: ".wav",
        createVoiceRecorder: () => ({ start: async () => {}, stop: async () => ({}), dispose: () => {} }),
        mapRecorderError: () => "err",
        validateAudioFile: async () => ({ ok: true, durationMs: 1000 }),
      },
      "@/utils/errors": { turnFailureText: () => "扮演超时" },
    },
  });
  const { VoiceTurnPanel } = uiLoader("components/domain/VoiceTurnPanel.tsx");
  const tree = driver.render(() =>
    React.createElement(VoiceTurnPanel, {
      canCreateTurn: false,
      canSubmit: false,
      turnLimitReached: false,
      remainingTurns: 5,
      nextOrdinal: 1,
      pendingTurnId: t1.turnId,
      awaitingAudioTurnId: null,
      turnDetail: failedActorDetail,
      draftText: "",
      onDraftChange: () => {},
      submitting: false,
      onUploadVoice: async () => true,
      onConfirmTurn: () => {},
      onDiscardTurn: () => {},
      onSubmitSession: () => {},
      onAbandonRequest: () => {},
    }),
  );
  assert.equal(findNodes(tree, (n) => n.type === "textarea").length, 0);
  assert.equal(findNodes(tree, (n) => n.type === "button" && textContent(n) === "改用文字发送本轮").length, 0);
  assert.equal(findNodes(tree, (n) => n.type === "button" && textContent(n) === "放弃本轮").length, 1);

  // 授权失败重试（allowedActions 含 confirm_turn 且已有 confirmed student utterance）时，禁用改写并允许原样重发
  const consentRetryTree = driver.render(() =>
    React.createElement(VoiceTurnPanel, {
      canCreateTurn: false,
      canSubmit: false,
      turnLimitReached: false,
      remainingTurns: 5,
      nextOrdinal: 1,
      pendingTurnId: t1.turnId,
      awaitingAudioTurnId: null,
      turnDetail: {
        ...failedActorDetail,
        allowedActions: ["confirm_turn", "discard_turn", "view_status"],
      },
      draftText: "已确认的语音转写文本。",
      onDraftChange: () => {},
      submitting: false,
      onUploadVoice: async () => true,
      onConfirmTurn: () => {},
      onDiscardTurn: () => {},
      onSubmitSession: () => {},
      onAbandonRequest: () => {},
    }),
  );
  const retryTextarea = findNodes(consentRetryTree, (n) => n.type === "textarea");
  assert.equal(retryTextarea.length, 1);
  assert.equal(retryTextarea[0].props.disabled, true);
  assert.equal(retryTextarea[0].props.value, "已确认的语音转写文本。");
  const retryBtn = findNodes(consentRetryTree, (n) => n.type === "button" && textContent(n) === "改用文字发送本轮");
  assert.equal(retryBtn.length, 1);
  assert.equal(retryBtn[0].props.disabled, false);
});
