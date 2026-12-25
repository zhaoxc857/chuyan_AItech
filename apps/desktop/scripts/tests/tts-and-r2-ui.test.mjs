import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

function installGlobals(t, overrides) {
  const saved = [];
  for (const [key, value] of Object.entries(overrides)) {
    saved.push([key, Object.getOwnPropertyDescriptor(globalThis, key)]);
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  t.after(() => {
    for (const [key, desc] of saved.reverse()) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  });
}

test("桌面可用性仅认同源同一次启动，能区分数据库异常和服务无响应", async (t) => {
  const origin = "http://127.0.0.1:48080";
  let reply;
  let calls = 0;
  installGlobals(t, {
    window: { location: { origin }, __CAREER_SIM_RUNTIME__: { version: "0.1.3", port: 48080, instanceId: "current" } },
    fetch: async (path, options) => {
      calls++;
      assert.equal(path, "/readyz");
      assert.equal(options.cache, "no-store");
      if (!reply) throw new Error("connection refused");
      return reply;
    },
  });
  const { getRuntimeInfo, checkDesktopService } = createSourceLoader()("lib/runtime-info.ts");
  const runtime = getRuntimeInfo();
  assert.equal(runtime.instanceId, "current");
  assert.equal(await checkDesktopService({ ...runtime, port: 48081 }), "unknown");
  assert.equal(calls, 0);
  assert.equal(await checkDesktopService(runtime), "unavailable");
  const response = (id, status, data) => new Response(JSON.stringify(data), {
    status, headers: { "X-Career-Instance": id },
  });
  reply = response("stale", 200, { status: "ready" });
  assert.equal(await checkDesktopService(runtime), "unknown");
  reply = response("current", 503, { status: "not_ready", reason: "database_unavailable" });
  assert.equal(await checkDesktopService(runtime), "database");
  reply = response("current", 200, { status: "ready" });
  assert.equal(await checkDesktopService(runtime), "ready");
});

function makeStorage() {
  const store = new Map();
  return {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => { store.set(k, String(v)); },
    removeItem: (k) => { store.delete(k); },
    clear: () => { store.clear(); },
  };
}

test("settings：保持 SETTINGS_VERSION=2 并持久化 ttsAutoPlay（默认 false）", async (t) => {
  const storage = makeStorage();
  storage.setItem(
    "career-sim.desktop.settings",
    JSON.stringify({ version: 2, theme: "dark", mode: "live", apiBaseUrl: "" }),
  );
  installGlobals(t, {
    window: { localStorage: storage },
    document: { documentElement: { setAttribute() {}, removeAttribute() {} } },
  });

  const loadSource = createSourceLoader();
  const settings = loadSource("lib/settings.ts");
  const initial = settings.getSettings();
  assert.equal(initial.mode, "live", "version 2 兼容不得把 live 丢弃回 mock");
  assert.equal(initial.theme, "dark");
  assert.equal(initial.ttsAutoPlay, false, "缺省 ttsAutoPlay 默认 false");

  const updated = settings.updateSettings({ ttsAutoPlay: true });
  assert.equal(updated.ttsAutoPlay, true);
  const persisted = JSON.parse(storage.getItem("career-sim.desktop.settings"));
  assert.equal(persisted.version, 2);
  assert.equal(persisted.ttsAutoPlay, true);
});

test("client：synthesizeSessionTts 仅发 X-CSRF-Token 且支持 AbortSignal 与 capabilities 免门禁", async (t) => {
  const storage = makeStorage();
  installGlobals(t, {
    localStorage: storage,
    window: { location: { origin: "http://127.0.0.1:3000" }, localStorage: storage },
  });

  const requests = [];
  const loadSource = createSourceLoader({
    mocks: {
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "" },
      "@/lib/mock/db": { getToken: () => "tok-1", setToken: () => {} },
      "@/lib/mock": {
        mockRequest: async (req) => {
          requests.push(req);
          if (req.method === "GET" && req.path === "/auth/csrf") {
            return {
              status: 200,
              ok: true,
              json: async () => ({ csrfToken: "csrf-tts", headerName: "X-CSRF-Token" }),
              header: () => null,
            };
          }
          if (req.method === "GET" && req.path === "/me/model-connection/capabilities") {
            return {
              status: 200,
              ok: true,
              json: async () => ({
                storageAvailable: false,
                voice_capabilities: {
                  local_asr_available: true,
                  local_asr_ready: true,
                  local_asr_provider: "mock",
                  local_asr_error: null,
                  active_asr_mode: "mock",
                  asr_requires_egress_consent: false,
                  local_tts_available: true,
                  local_tts_provider: "mock",
                },
              }),
              header: () => null,
            };
          }
          if (req.method === "POST" && req.path === "/sessions/s-1/tts") {
            return {
              status: 200,
              ok: true,
              json: async () => ({}),
              blob: async () => new Blob([new Uint8Array([82, 73, 70, 70])], { type: "audio/wav" }),
              header: (name) => (name === "X-TTS-Provider" ? "mock" : null),
            };
          }
          throw new Error(`unexpected: ${req.method} ${req.path}`);
        },
      },
    },
  });

  const { api } = loadSource("api/client.ts");
  const caps = await api.modelConnectionCapabilities();
  assert.equal(caps.voice_capabilities.asr_requires_egress_consent, false);

  const ttsRes = await api.synthesizeSessionTts("s-1", { source: "opening" });
  assert.equal(ttsRes.provider, "mock");
  assert.equal(ttsRes.audio.size, 4);
  const postReq = requests.find((r) => r.path === "/sessions/s-1/tts");
  assert.equal(postReq.headers["x-csrf-token"], "csrf-tts");
  assert.equal(postReq.headers["idempotency-key"], undefined);
  assert.equal(postReq.headers["if-match"], undefined);

  const ac = new AbortController();
  ac.abort();
  await assert.rejects(
    () => api.synthesizeSessionTts("s-1", { source: "opening" }, { signal: ac.signal }),
    (err) => err && err.name === "AbortError",
  );
});

test("tts-player：代次防竞态、stop 暂停并回收 URL、503/播放失败降级为 error 且不抛异常", async () => {
  const loadSource = createSourceLoader({
    mocks: {
      "@/api/client": {
        ApiError: class extends Error {
          constructor(status, code, message) {
            super(message);
            this.status = status;
            this.code = code;
          }
        },
        api: {
          synthesizeSessionTts: async () => {
            throw new Error("should use injected synthesize");
          },
        },
      },
    },
  });
  const { createTtsPlayer } = loadSource("lib/tts-player.ts");

  const pausedAudios = [];
  const revokedUrls = [];
  const pending = [];
  const audioInstances = [];

  const player = createTtsPlayer({
    synthesize: (_sid, input, opts) =>
      new Promise((resolve, reject) => {
        opts?.signal?.addEventListener("abort", () => reject(new DOMException("Aborted", "AbortError")), { once: true });
        pending.push({ input, resolve, reject });
      }),
    createObjectUrl: (blob) => `blob:mock/${blob.size}`,
    revokeObjectUrl: (url) => revokedUrls.push(url),
    createAudio: (src) => {
      const el = {
        src,
        onended: null,
        onerror: null,
        pause() { pausedAudios.push(src); },
        removeAttribute() {},
        load() {},
        play: async () => {},
      };
      audioInstances.push(el);
      return el;
    },
  });

  // Rapid switch: opening -> turn1 aborts opening request and ignores stale arrival
  const p1 = player.play("s-1", { key: "opening", source: "opening" });
  const p2 = player.play("s-1", { key: "turn:t1", source: "turn", turnId: "t1" });
  assert.equal(pending.length, 2);
  pending[1].resolve({ audio: new Blob([new Uint8Array(64)]), provider: "mock" });
  await Promise.all([p1, p2]);
  assert.equal(player.getState().status, "playing");
  assert.equal(player.getState().activeKey, "turn:t1");
  assert.equal(audioInstances.length, 1);

  player.stop();
  assert.equal(player.getState().status, "idle");
  assert.deepEqual(pausedAudios, ["blob:mock/64"]);
  assert.deepEqual(revokedUrls, ["blob:mock/64"]);

  // Error fallback does not throw and sets status=error
  const errPlayer = createTtsPlayer({
    synthesize: async () => {
      throw new Error("TTS down");
    },
  });
  await errPlayer.play("s-1", { key: "opening", source: "opening" });
  assert.equal(errPlayer.getState().status, "error");
  assert.ok(errPlayer.getState().errorMessage.includes("仍可正常阅读"));
});

test("audio-recorder：stop 幂等、空采样拒绝、AudioContext.resume 及损坏非 WAV 校验拒绝", async (t) => {
  const processor = { onaudioprocess: null, connect() {}, disconnect() {} };
  let resumeCalls = 0;
  let stopTrackCalls = 0;
  class FakeAudioCtx {
    constructor() {
      this.state = "suspended";
      this.sampleRate = 16000;
      this.destination = {};
    }
    async resume() { resumeCalls += 1; this.state = "running"; }
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createScriptProcessor() { return processor; }
    async close() {}
  }

  installGlobals(t, {
    navigator: {
      mediaDevices: {
        getUserMedia: async () => ({
          getTracks: () => [{ stop: () => { stopTrackCalls += 1; } }],
        }),
      },
    },
    window: { AudioContext: FakeAudioCtx },
    URL: {
      createObjectURL: () => "blob:fake",
      revokeObjectURL: () => {},
    },
    document: {
      createElement: (tag) => {
        assert.equal(tag, "audio");
        const el = {
          preload: "",
          duration: 0,
          onloadedmetadata: null,
          onerror: null,
          set src(_v) {
            queueMicrotask(() => el.onerror?.());
          },
        };
        return el;
      },
    },
  });

  const loadSource = createSourceLoader();
  const { createVoiceRecorder, validateAudioFile } = loadSource("lib/audio-recorder.ts");

  const corruptMp3 = new File([new Uint8Array([1, 2, 3, 4])], "corrupt.mp3", { type: "audio/mpeg" });
  const checkCorrupt = await validateAudioFile(corruptMp3);
  assert.equal(checkCorrupt.ok, false);
  assert.ok(checkCorrupt.message.includes("无法解析或已损坏"));

  const rec = createVoiceRecorder();
  await rec.start();
  assert.equal(resumeCalls, 1);
  processor.onaudioprocess({ inputBuffer: { getChannelData: () => new Float32Array(1600) } });
  const [r1, r2] = await Promise.all([rec.stop(), rec.stop()]);
  assert.equal(r1, r2, "并发/重复 stop 必须幂等返回同一结果");
  assert.equal(stopTrackCalls, 1);
  assert.ok(r1.blob.size > 44);

  const limitRec = createVoiceRecorder();
  await limitRec.start();
  processor.onaudioprocess({ inputBuffer: { getChannelData: () => new Float32Array(16000 * 120 + 4096) } });
  const atLimit = await limitRec.stop();
  assert.equal(atLimit.blob.size, 44 + 16000 * 120 * 2, "WAV data must stop at exactly 120 seconds");

  const emptyRec = createVoiceRecorder();
  await emptyRec.start();
  await assert.rejects(() => emptyRec.stop(), /未采集到有效音频数据/);
});

test("ByokSettings 与 StatusBanner：失败徽标语义分级、role=alert 及服务模式文案", () => {
  const driver = createPageDriver();
  let idCounter = 0;
  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks, useId: () => `id-${++idCounter}` },
      "@/api/client": {
        ApiError: class extends Error {},
        canManageModelConnection: () => true,
        api: { modelConnections: async () => ({ storageAvailable: true, slots: {} }) },
      },
      "@/lib/announcer": { announce: () => {} },
    },
  });
  const { ByokSettings } = loadSource("components/domain/ByokSettings.tsx");
  const { StatusBanner } = loadSource("components/ui/StatusBanner.tsx");

  const byokTree = driver.render(() => React.createElement(ByokSettings, { guest: false }));
  assert.ok(textContent(byokTree).includes("首次使用可能需要联网下载模型"));

  const bannerTree = driver.render(() => React.createElement(StatusBanner, { state: "connected", endpoint: "/api/v1" }));
  assert.ok(textContent(bannerTree).includes("HTTP 服务模式"));
  assert.ok(!textContent(bannerTree).includes("服务已连接"));
  assert.ok(!JSON.stringify(bannerTree).includes("bg-success-tint"));
});

test("report：推荐严格限定本报告薄弱维度，不串用其他会话的 D1 推荐", () => {
  const driver = createPageDriver();
  let idCounter = 0;
  const report = {
    schemaVersion: "1.0.0",
    sessionId: "s-d4",
    reportId: "r-d4",
    releaseId: "rel-1",
    scenarioStableKey: "c01",
    scenarioTitle: "任务 B",
    state: "REPORT_READY",
    quality: "complete",
    overallScore: 68.0,
    overallScoreDisplay: "68.0",
    summary: "摘要",
    notice: "口径",
    dimensions: [
      { code: "D1", name: "表达结构", status: "observed", score: 88.0, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
      { code: "D4", name: "方案对比", status: "observed", score: 52.0, weight: 1, criteria: ["D4.1"], observedCriteria: 1 },
    ],
    criteria: [
      { code: "D1.1", status: "observed", level: 4, finding: "好", action: "保持", evidence: [] },
      { code: "D4.1", status: "observed", level: 2, finding: "弱", action: "补方案", evidence: [] },
    ],
    coverage: { observedCriteria: 2, boundCriteria: 2 },
    comparisonKey: { providerProfileId: "local", scorerPolicyVersion: "1.0.0" },
    generatedBy: { judgeModelId: "local", promptVersion: "1.0.0" },
    generatedAt: "2026-12-01T00:00:00Z",
  };
  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks, useMemo: (fn) => fn(), useId: () => `id-${++idCounter}` },
      "next/navigation": { useSearchParams: () => new URLSearchParams({ session: "s-d4" }) },
      "@/components/shell/AppShell": { AppShell: ({ header, children }) => React.createElement("div", null, header, children) },
      "@/components/shell/PageHeader": { PageHeader: () => null },
      "@/components/domain/ChartContainer": { ChartContainer: () => null },
      "@/components/domain/charts/DimensionRadar": { DimensionRadar: () => null },
      "@/components/domain/CriterionCard": { CriterionCard: () => null },
      "@/components/ui/Dialog": { Dialog: () => null },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: (_fn, deps) =>
          deps[0] === "progress"
            ? {
                data: {
                  baseline: null,
                  series: [],
                  incomparable: [],
                  notice: "",
                  recommendations: [
                    { dimensionCode: "D1", criterionCode: "D1.1", reason: "Session A 推荐", scenarioStableKeys: ["i01"], status: "available" },
                  ],
                },
                loading: false,
                error: null,
                reload: () => {},
              }
            : deps[0] === "s-d4"
              ? { data: report, loading: false, error: null, reload: () => {} }
              : { data: [], loading: false, error: null, reload: () => {} },
      },
      "@/lib/announcer": { announce: () => {} },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "tok", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => ({ status: 200, ok: true, json: async () => ({}), header: () => null }) },
    },
  });
  const ReportPage = loadSource("app/report/page.tsx").default;
  const tree = driver.render(ReportPage);
  const links = findNodes(tree, (n) => n.type === "a");
  const recLink = links.find((n) => /专项|复练|去练习/.test(textContent(n)));
  assert.ok(recLink);
  assert.equal(recLink.props.href, "/catalog?dimension=D4");
  assert.equal(textContent(tree).includes("D1（i01）"), false);
});

test("tts-player：onended/onerror 先于 play() resolve 不得回写 playing；play() 非 stop AbortError 必须清理", async () => {
  const loadSource = createSourceLoader({
    mocks: {
      "@/api/client": {
        ApiError: class extends Error {
          constructor(status, code, message) {
            super(message);
            this.status = status;
            this.code = code;
          }
        },
        api: {
          synthesizeSessionTts: async () => {
            throw new Error("should use injected synthesize");
          },
        },
      },
    },
  });
  const { createTtsPlayer } = loadSource("lib/tts-player.ts");

  for (const eventName of ["onended", "onerror"]) {
    let resolvePlay;
    let el;
    const player = createTtsPlayer({
      synthesize: async () => ({ audio: new Blob([new Uint8Array(32)]), provider: "mock" }),
      createObjectUrl: () => `blob:race/${eventName}`,
      revokeObjectUrl: () => {},
      createAudio: (src) => {
        el = {
          src,
          onended: null,
          onerror: null,
          pause() {},
          removeAttribute() {},
          load() {},
          play: () => new Promise((res) => { resolvePlay = res; }),
        };
        return el;
      },
    });
    const p = player.play("s1", { key: "opening", source: "opening" });
    await new Promise((r) => setTimeout(r, 10));
    el[eventName]();
    resolvePlay();
    await p;
    assert.equal(player.getState().status, eventName === "onended" ? "idle" : "error");
  }

  const revoked = [];
  const abortPlayer = createTtsPlayer({
    synthesize: async () => ({ audio: new Blob([new Uint8Array(32)]), provider: "mock" }),
    createObjectUrl: () => "blob:abort/unsolicited",
    revokeObjectUrl: (u) => revoked.push(u),
    createAudio: (src) => ({
      src,
      onended: null,
      onerror: null,
      pause() {},
      removeAttribute() {},
      load() {},
      play: async () => {
        throw new DOMException("Interrupted", "AbortError");
      },
    }),
  });
  await abortPlayer.play("s1", { key: "opening", source: "opening" });
  assert.notEqual(abortPlayer.getState().status, "loading");
  assert.equal(abortPlayer.getState().status, "error");
  assert.deepEqual(revoked, ["blob:abort/unsolicited"]);
});

test("audio-recorder：拒绝 44B dataSize=0 及截断 WAV；getUserMedia 挂起时 dispose 不泄漏流；兼容 Infinity 时长 WebM", async (t) => {
  let resolveGUM;
  let stopped = 0;
  let closed = 0;
  class FakeAudioCtx {
    constructor() {
      this.state = "running";
      this.sampleRate = 16000;
      this.destination = {};
    }
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createScriptProcessor() { return { onaudioprocess: null, connect() {}, disconnect() {} }; }
    async close() { closed += 1; }
  }
  installGlobals(t, {
    navigator: {
      mediaDevices: {
        getUserMedia: () => new Promise((res) => { resolveGUM = res; }),
      },
    },
    window: { AudioContext: FakeAudioCtx },
    URL: { createObjectURL: () => "blob:webm", revokeObjectURL: () => {} },
    document: {
      createElement: () => {
        const el = {
          preload: "",
          duration: Infinity,
          onloadedmetadata: null,
          onerror: null,
          set src(_) { queueMicrotask(() => el.onloadedmetadata?.()); },
        };
        return el;
      },
    },
  });
  const { parseWavDurationMs, validateAudioFile, createVoiceRecorder } = createSourceLoader()("lib/audio-recorder.ts");

  const makeHdr = (dataSize) => {
    const buf = new ArrayBuffer(44);
    const v = new DataView(buf);
    "RIFF".split("").forEach((c, i) => v.setUint8(i, c.charCodeAt(0)));
    v.setUint32(4, 36 + dataSize, true);
    "WAVEfmt ".split("").forEach((c, i) => v.setUint8(8 + i, c.charCodeAt(0)));
    v.setUint32(16, 16, true);
    v.setUint16(20, 1, true);
    v.setUint16(22, 1, true);
    v.setUint32(24, 16000, true);
    v.setUint32(28, 32000, true);
    v.setUint16(32, 2, true);
    v.setUint16(34, 16, true);
    "data".split("").forEach((c, i) => v.setUint8(36 + i, c.charCodeAt(0)));
    v.setUint32(40, dataSize, true);
    return buf;
  };
  assert.equal(parseWavDurationMs(makeHdr(0)), null);
  assert.equal((await validateAudioFile(new File([makeHdr(0)], "z.wav", { type: "audio/wav" }))).ok, false);
  assert.equal(parseWavDurationMs(makeHdr(32000)), null);
  assert.equal((await validateAudioFile(new File([makeHdr(32000)], "trunc.wav", { type: "audio/wav" }))).ok, false);

  const webmRes = await validateAudioFile(
    new File([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 0x01])], "rec.webm", { type: "audio/webm" }),
  );
  assert.equal(webmRes.ok, true);
  assert.equal(webmRes.durationMs, 0);

  const rec = createVoiceRecorder();
  const p = rec.start();
  rec.dispose();
  resolveGUM({ getTracks: () => [{ stop: () => { stopped += 1; } }] });
  await p.catch(() => {});
  assert.equal(stopped, 1);
  assert.equal(closed, 0);
});

test("PracticePage：语音录制与 TTS 互锁（禁用按钮+停止播报）及 ttsAutoPlay 单次触发不随轮询重复", async (t) => {
  const sessionStore = new Map();
  let resolveGUM;
  class FakeAudioCtx {
    constructor() { this.state = "running"; this.sampleRate = 16000; this.destination = {}; }
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createScriptProcessor() { return { onaudioprocess: null, connect() {}, disconnect() {} }; }
    async close() {}
  }
  const fakeAudios = [];
  class FakeAudio {
    constructor(src) {
      this.src = src;
      this.onended = null;
      this.onerror = null;
      this.paused = false;
      fakeAudios.push(this);
    }
    pause() { this.paused = true; }
    removeAttribute() {}
    load() {}
    async play() {}
  }

  installGlobals(t, {
    window: {
      AudioContext: FakeAudioCtx,
      sessionStorage: {
        getItem: (k) => (sessionStore.has(k) ? sessionStore.get(k) : null),
        setItem: (k, v) => { sessionStore.set(k, String(v)); },
        removeItem: (k) => { sessionStore.delete(k); },
        clear: () => { sessionStore.clear(); },
      },
    },
    navigator: {
      mediaDevices: {
        getUserMedia: () => new Promise((res) => { resolveGUM = res; }),
      },
    },
    URL: {
      createObjectURL: () => `blob:tts-${fakeAudios.length + 1}`,
      revokeObjectURL: () => {},
    },
    Audio: FakeAudio,
  });

  const driver = createPageDriver();
  const pendingEffects = [];
  const trackedHooks = {
    ...driver.hooks,
    useState(initial) {
      const setterRef = driver.hooks.useRef(null);
      const [val, setVal] = driver.hooks.useState(initial);
      if (!setterRef.current) {
        setterRef.current = (next) => setVal(next);
      }
      return [val, setterRef.current];
    },
    useEffect(fn, deps) {
      const ref = driver.hooks.useRef(null);
      const changed =
        !ref.current ||
        !deps ||
        !ref.current.deps ||
        deps.length !== ref.current.deps.length ||
        deps.some((d, i) => !Object.is(d, ref.current.deps[i]));
      if (changed) {
        pendingEffects.push({ ref, fn, deps });
      }
    },
  };
  function flushEffects() {
    while (pendingEffects.length > 0) {
      const item = pendingEffects.shift();
      item.ref.current?.cleanup?.();
      const cleanup = item.fn();
      item.ref.current = { deps: item.deps, cleanup: typeof cleanup === "function" ? cleanup : undefined };
    }
  }

  const pollers = Array.from({ length: 2 }, () => ({
    options: null,
    start() {},
    stop() {},
    pollNow() {},
  }));
  let pollIndex = 0;
  const ttsCalls = [];

  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...trackedHooks },
      "next/navigation": {
        useSearchParams: () => new URLSearchParams({ session: "v-sess-tts" }),
        useRouter: () => ({ push: () => {}, replace: () => {} }),
      },
      "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
      "@/components/shell/PageHeader": { PageHeader: () => null },
      "@/components/domain/AnswerComposer": {
        AnswerComposer: ({ value, onChange }) =>
          React.createElement("textarea", { value, onChange: (e) => onChange(e.target.value) }),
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
          ttsAutoPlay: true,
          setTheme: () => {},
          setMode: () => {},
          setApiBaseUrl: () => {},
          setTtsAutoPlay: () => {},
        }),
      },
      "@/lib/mock/db": { getToken: () => "tok-tts", setToken: () => {} },
      "@/lib/mock": {
        mockRequest: async (req) => {
          if (req.method === "GET" && req.path === "/auth/csrf") {
            return { status: 200, ok: true, json: async () => ({ csrfToken: "csrf", headerName: "X-CSRF-Token" }), header: () => null };
          }
          if (req.method === "GET" && req.path === "/me/model-connection/capabilities") {
            return {
              status: 200,
              ok: true,
              json: async () => ({
                storageAvailable: true,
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
              }),
              header: () => null,
            };
          }
          if (req.method === "POST" && req.path === "/sessions/v-sess-tts/tts") {
            ttsCalls.push(req.body);
            return {
              status: 200,
              ok: true,
              json: async () => ({}),
              blob: async () => new Blob([new Uint8Array(64)], { type: "audio/wav" }),
              header: () => "mock",
            };
          }
          throw new Error(`unexpected: ${req.method} ${req.path}`);
        },
      },
    },
  });

  const PracticePage = loadSource("app/practice/page.tsx").default;
  const { ttsPlayer } = loadSource("lib/tts-player.ts");
  let tree;
  const render = () => {
    pollIndex = 0;
    tree = driver.render(PracticePage);
    flushEffects();
    return tree;
  };
  const baseSession = {
    sessionId: "v-sess-tts",
    revision: 1,
    state: "OPEN",
    modality: "voice",
    allowedActions: ["view_status", "create_turn", "submit", "abandon"],
    scenarioTitle: "TTS 互锁测试",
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
    opening: { roleText: "开场台词", studentHint: "" },
  };

  render();
  pollers[0].options.onResult(baseSession);
  render();
  await new Promise((r) => setTimeout(r, 20));
  render();
  assert.equal(ttsCalls.length, 1, "ttsAutoPlay=true 仅应触发一次开场自动朗读");
  assert.equal(ttsCalls[0].source, "opening");
  assert.equal(ttsPlayer.getState().status, "playing");

  // 后续轮询刷新相同开场，不得重复触发自动朗读
  pollers[0].options.onResult({ ...baseSession, revision: 2 });
  render();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ttsCalls.length, 1);

  // 点击开始录音 -> 必须立即停止 TTS 并禁用 TTS 按钮
  const recordBtn = findNodes(tree, (n) => n.type === "button" && textContent(n) === "开始录音")[0];
  assert.ok(recordBtn);
  void recordBtn.props.onClick();
  render();
  render();
  assert.equal(ttsPlayer.getState().status, "idle", "开始录音前必须停止 TTS 播放");
  assert.equal(fakeAudios[0].paused, true);

  const openingTtsBtnWhileRec = findNodes(
    tree,
    (n) => n.type === "button" && /朗读开场|停止朗读/.test(textContent(n)),
  )[0];
  assert.equal(openingTtsBtnWhileRec.props.disabled, true, "录音期间必须禁用 TTS 按钮");

  // 清理挂起的 getUserMedia 并完成一轮后验证 turn 自动朗读同样只触发一次
  resolveGUM({ getTracks: () => [{ stop: () => {} }] });
  await new Promise((r) => setTimeout(r, 20));
  render();
  const stopRecBtn = findNodes(tree, (n) => n.type === "button" && textContent(n) === "停止录音")[0];
  if (stopRecBtn) {
    await stopRecBtn.props.onClick();
    render();
    render();
  }
  const withTurn = {
    ...baseSession,
    revision: 3,
    recentTurns: [
      {
        turnId: "t-done-1",
        ordinal: 1,
        state: "COMPLETE",
        phaseCode: "impact_ack",
        roleMode: "model",
        question: { text: "第一轮提问" },
        roleReply: { utteranceId: "role-01", text: "第一轮角色回复", source: "role_model" },
        studentAnswer: { utteranceId: "u1", text: "学生作答" },
        createdAt: "2026-12-01T00:00:00Z",
      },
    ],
    progress: { ...baseSession.progress, completedTurns: 1 },
  };
  pollers[0].options.onResult(withTurn);
  render();
  await new Promise((r) => setTimeout(r, 20));
  assert.equal(ttsCalls.length, 2);
  assert.deepEqual(ttsCalls[1], { source: "turn", turn_id: "t-done-1" });
  pollers[0].options.onResult({ ...withTurn, revision: 4 });
  render();
  await new Promise((r) => setTimeout(r, 10));
  assert.equal(ttsCalls.length, 2, "同轮次轮询不得重复自动朗读");
  ttsPlayer.stop();
});

test("tts-player：pre-resolve onended/onerror 触发 cleanupMedia() pause()->AbortError 不得覆盖 idle/error 状态", async () => {
  const loadSource = createSourceLoader({
    mocks: {
      "@/api/client": {
        ApiError: class extends Error {
          constructor(status, code, message) {
            super(message);
            this.status = status;
            this.code = code;
          }
        },
        api: {
          synthesizeSessionTts: async () => {
            throw new Error("should use injected synthesize");
          },
        },
      },
    },
  });
  const { createTtsPlayer } = loadSource("lib/tts-player.ts");

  for (const eventName of ["onended", "onerror"]) {
    let rejectPlay;
    let el;
    const revoked = [];
    const player = createTtsPlayer({
      synthesize: async () => ({ audio: new Blob([new Uint8Array(32)]), provider: "mock" }),
      createObjectUrl: () => `blob:abort-race/${eventName}`,
      revokeObjectUrl: (u) => revoked.push(u),
      createAudio: (src) => {
        el = {
          src,
          onended: null,
          onerror: null,
          pause() {
            queueMicrotask(() => {
              rejectPlay?.(
                new DOMException("The play() request was interrupted by a call to pause().", "AbortError"),
              );
            });
          },
          removeAttribute() {},
          load() {},
          play: () => new Promise((_res, rej) => { rejectPlay = rej; }),
        };
        return el;
      },
    });

    const playPromise = player.play("s1", { key: "opening", source: "opening" });
    await new Promise((r) => setTimeout(r, 10));
    el[eventName]();
    await playPromise;

    if (eventName === "onended") {
      assert.deepEqual(player.getState(), {
        status: "idle",
        activeKey: null,
        errorMessage: null,
        errorKey: null,
      });
    } else {
      assert.deepEqual(player.getState(), {
        status: "error",
        activeKey: null,
        errorMessage: "音频播放失败，角色台词文字仍可正常阅读。",
        errorKey: "opening",
      });
    }
    assert.deepEqual(revoked, [`blob:abort-race/${eventName}`]);
  }
});

test("VoiceTurnPanel：handleFileChange 竞态隔离、unmount 清理 previewAudio/blob URL 及录制停止竞态无泄漏", async (t) => {
  const activeUrls = new Set();
  const createdUrls = [];
  let urlCounter = 0;
  let resolveSlowStop;
  let audioPauseCount = 0;

  class FakeAudioCtx {
    constructor() { this.state = "running"; this.sampleRate = 16000; this.destination = {}; }
    createMediaStreamSource() { return { connect() {}, disconnect() {} }; }
    createScriptProcessor() { return { onaudioprocess: null, connect() {}, disconnect() {} }; }
    async close() {}
  }

  installGlobals(t, {
    window: { AudioContext: FakeAudioCtx },
    URL: {
      createObjectURL: (file) => {
        const name = file && typeof file === "object" && "name" in file ? file.name : "blob";
        const u = `blob:vtp/${++urlCounter}/${name}`;
        createdUrls.push(u);
        activeUrls.add(u);
        return u;
      },
      revokeObjectURL: (u) => {
        activeUrls.delete(u);
      },
    },
    document: {
      createElement: (tag) => {
        assert.equal(tag, "audio");
        const el = {
          preload: "",
          duration: 0,
          onloadedmetadata: null,
          onerror: null,
          set src(_v) {
            setTimeout(() => el.onerror?.(), 25);
          },
        };
        return el;
      },
    },
  });

  const driver = createPageDriver();
  const pendingEffects = [];
  const mountedEffects = [];
  const trackedHooks = {
    ...driver.hooks,
    useState(initial) {
      const setterRef = driver.hooks.useRef(null);
      const [val, setVal] = driver.hooks.useState(initial);
      if (!setterRef.current) {
        setterRef.current = (next) => setVal(next);
      }
      return [val, setterRef.current];
    },
    useEffect(fn, deps) {
      const ref = driver.hooks.useRef(null);
      const changed =
        !ref.current ||
        !deps ||
        !ref.current.deps ||
        deps.length !== ref.current.deps.length ||
        deps.some((d, i) => !Object.is(d, ref.current.deps[i]));
      if (changed) {
        pendingEffects.push({ ref, fn, deps });
      }
    },
  };
  function flushEffects() {
    while (pendingEffects.length > 0) {
      const item = pendingEffects.shift();
      item.ref.current?.cleanup?.();
      const cleanup = item.fn();
      item.ref.current = { deps: item.deps, cleanup: typeof cleanup === "function" ? cleanup : undefined };
      if (!mountedEffects.includes(item.ref)) mountedEffects.push(item.ref);
    }
  }
  function unmountEffects() {
    for (const ref of mountedEffects) {
      ref.current?.cleanup?.();
      ref.current = null;
    }
  }

  let recorderFactoryMode = "normal";
  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...trackedHooks },
      "@/components/domain/AnswerComposer": { AnswerComposer: () => null },
      "@/lib/audio-recorder": {
        AUDIO_FILE_ACCEPT: "audio/wav,audio/mp3",
        createVoiceRecorder: () => ({
          start: async () => {},
          stop: async () => {
            if (recorderFactoryMode === "slow") {
              return new Promise((res) => { resolveSlowStop = res; });
            }
            return { file: new File([new Uint8Array(64)], "rec.wav", { type: "audio/wav" }), durationMs: 500 };
          },
          dispose: () => {},
        }),
        mapRecorderError: (e) => String(e),
        validateAudioFile: async (file) => {
          if (file.name === "slow-invalid.mp3") {
            await new Promise((r) => setTimeout(r, 30));
            return { ok: false, message: "慢速文件损坏" };
          }
          if (file.name === "slow-valid.wav") {
            await new Promise((r) => setTimeout(r, 30));
            return { ok: true, durationMs: 400 };
          }
          return { ok: true, durationMs: 300 };
        },
      },
    },
  });

  const { VoiceTurnPanel } = loadSource("components/domain/VoiceTurnPanel.tsx");
  const baseProps = {
    canCreateTurn: true,
    canSubmit: false,
    turnLimitReached: false,
    remainingTurns: 5,
    nextOrdinal: 1,
    pendingTurnId: null,
    awaitingAudioTurnId: null,
    turnDetail: null,
    draftText: "",
    onDraftChange: () => {},
    submitting: false,
    onUploadVoice: async () => true,
    onConfirmTurn: () => {},
    onDiscardTurn: () => {},
    onSubmitSession: () => {},
    onAbandonRequest: () => {},
  };

  let tree = driver.render(() => React.createElement(VoiceTurnPanel, baseProps));
  flushEffects();

  // 1) Overlapping handleFileChange(slow-invalid.mp3) vs handleFileChange(fast.wav)
  const fileInput = findNodes(tree, (n) => n.type === "input" && n.props.id === "voice-audio-file")[0];
  assert.ok(fileInput);
  const slowInvalid = new File([new Uint8Array([1, 2, 3])], "slow-invalid.mp3", { type: "audio/mp3" });
  const fastValid = new File([new Uint8Array(64)], "fast.wav", { type: "audio/wav" });

  const pSlow = fileInput.props.onChange({ target: { files: [slowInvalid], value: "a" } });
  const pFast = fileInput.props.onChange({ target: { files: [fastValid], value: "b" } });
  await Promise.all([pSlow, pFast]);
  tree = driver.render(() => React.createElement(VoiceTurnPanel, baseProps));
  // Attach mock <audio> ref during commit phase before effects run (matching React DOM commit order)
  const audioNode = findNodes(tree, (n) => n.type === "audio")[0];
  assert.ok(audioNode && audioNode.props && audioNode.props.ref);
  audioNode.props.ref.current = { pause() { audioPauseCount += 1; } };
  flushEffects();

  assert.ok(textContent(tree).includes("fast.wav"), "后选中的快速有效 WAV 不得被先触发的慢速无效文件覆盖");
  assert.equal(textContent(tree).includes("慢速文件损坏"), false);
  assert.equal(activeUrls.size, 1);

  // 2) Pending handleFileChange resolving AFTER unmount must leak zero blob: URLs and pause previewAudio
  const slowValid = new File([new Uint8Array(64)], "slow-valid.wav", { type: "audio/wav" });
  const input2 = findNodes(tree, (n) => n.type === "input" && n.props.id === "voice-audio-file")[0];
  const pAfterUnmount = input2.props.onChange({ target: { files: [slowValid], value: "c" } });
  unmountEffects();
  await pAfterUnmount;

  assert.equal(audioPauseCount, 1, "unmount 清理必须暂停挂载后产生的 previewAudioRef.current");
  assert.equal(activeUrls.size, 0, "unmount 后完成的校验不得泄漏 blob: URL");

  // 3) Pending handleStopRecording resolving AFTER unmount must also leak zero blob: URLs
  mountedEffects.length = 0;
  recorderFactoryMode = "slow";
  let tree2 = driver.render(() => React.createElement(VoiceTurnPanel, baseProps));
  flushEffects();
  const startBtn = findNodes(tree2, (n) => n.type === "button" && textContent(n) === "开始录音")[0];
  await startBtn.props.onClick();
  tree2 = driver.render(() => React.createElement(VoiceTurnPanel, baseProps));
  flushEffects();
  const stopBtn = findNodes(tree2, (n) => n.type === "button" && textContent(n) === "停止录音")[0];
  assert.ok(stopBtn);
  const pStop = stopBtn.props.onClick();
  unmountEffects();
  resolveSlowStop({ file: new File([new Uint8Array(64)], "after-unmount-rec.wav", { type: "audio/wav" }), durationMs: 400 });
  await pStop;
  assert.equal(activeUrls.size, 0, "unmount 后完成的 stop() 不得泄漏 blob: URL");
  assert.ok(createdUrls.length >= 1);
});

test("GAP-13：PracticePage 渲染 distinct roleReply.text 于朗读回复旁，且 TTS 503 时仍可读", async (t) => {
  const sessionStore = new Map();
  let failTts503 = false;
  const ttsRequests = [];

  class FakeAudio {
    constructor(src) { this.src = src; this.onended = null; this.onerror = null; }
    pause() {}
    removeAttribute() {}
    load() {}
    async play() {}
  }

  installGlobals(t, {
    window: {
      sessionStorage: {
        getItem: (k) => (sessionStore.has(k) ? sessionStore.get(k) : null),
        setItem: (k, v) => { sessionStore.set(k, String(v)); },
        removeItem: (k) => { sessionStore.delete(k); },
        clear: () => { sessionStore.clear(); },
      },
    },
    URL: {
      createObjectURL: () => "blob:gap13-tts",
      revokeObjectURL: () => {},
    },
    Audio: FakeAudio,
  });

  const driver = createPageDriver();
  const pendingEffects = [];
  const trackedHooks = {
    ...driver.hooks,
    useState(initial) {
      const setterRef = driver.hooks.useRef(null);
      const [val, setVal] = driver.hooks.useState(initial);
      if (!setterRef.current) setterRef.current = (next) => setVal(next);
      return [val, setterRef.current];
    },
    useEffect(fn, deps) {
      const ref = driver.hooks.useRef(null);
      const changed =
        !ref.current ||
        !deps ||
        !ref.current.deps ||
        deps.length !== ref.current.deps.length ||
        deps.some((d, i) => !Object.is(d, ref.current.deps[i]));
      if (changed) pendingEffects.push({ ref, fn, deps });
    },
  };
  function flushEffects() {
    while (pendingEffects.length > 0) {
      const item = pendingEffects.shift();
      item.ref.current?.cleanup?.();
      const cleanup = item.fn();
      item.ref.current = { deps: item.deps, cleanup: typeof cleanup === "function" ? cleanup : undefined };
    }
  }

  const pollers = Array.from({ length: 2 }, () => ({
    options: null,
    start() {},
    stop() {},
    pollNow() {},
  }));
  let pollIndex = 0;

  const loadSource = createSourceLoader({
    mocks: {
      react: { ...React, ...trackedHooks },
      "next/navigation": {
        useSearchParams: () => new URLSearchParams({ session: "gap13-sess" }),
        useRouter: () => ({ push: () => {}, replace: () => {} }),
      },
      "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
      "@/components/shell/PageHeader": { PageHeader: () => null },
      "@/components/domain/AnswerComposer": { AnswerComposer: () => null },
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
      "@/lib/mock/db": { getToken: () => "tok-gap13", setToken: () => {} },
      "@/lib/mock": {
        mockRequest: async (req) => {
          if (req.method === "GET" && req.path === "/auth/csrf") {
            return { status: 200, ok: true, json: async () => ({ csrfToken: "csrf-gap13", headerName: "X-CSRF-Token" }), header: () => null };
          }
          if (req.method === "POST" && req.path === "/sessions/gap13-sess/tts") {
            ttsRequests.push(req.body);
            if (failTts503) {
              return {
                status: 503,
                ok: false,
                json: async () => ({ code: "TTS_UNAVAILABLE", message: "本地语音合成暂不可用", requestId: "r-503", retryable: true }),
                header: () => null,
              };
            }
            return {
              status: 200,
              ok: true,
              json: async () => ({}),
              blob: async () => new Blob([new Uint8Array(64)], { type: "audio/wav" }),
              header: () => "local-windows",
            };
          }
          throw new Error(`unexpected: ${req.method} ${req.path}`);
        },
      },
    },
  });

  const PracticePage = loadSource("app/practice/page.tsx").default;
  const { ttsPlayer } = loadSource("lib/tts-player.ts");
  let tree;
  const render = () => {
    pollIndex = 0;
    tree = driver.render(PracticePage);
    flushEffects();
    return tree;
  };

  render();
  pollers[0].options.onResult({
    sessionId: "gap13-sess",
    revision: 2,
    state: "OPEN",
    modality: "text",
    allowedActions: ["view_status", "create_turn", "submit", "abandon"],
    scenarioTitle: "GAP-13 角色回复可见性",
    scenarioStableKey: "c01",
    releaseId: "rel-1",
    phaseCode: "impact_ack",
    recentTurns: [
      {
        turnId: "turn-gap13-1",
        ordinal: 1,
        state: "COMPLETE",
        modality: "text",
        roleMode: "model",
        phaseCode: "impact_ack",
        question: { text: "第1轮开场问题：请说明延期范围。" },
        roleReply: {
          utteranceId: "role-01",
          text: "第1轮真实角色回复：我需要明确周五哪些模块可以验收。",
          source: "role_model",
        },
        studentAnswer: {
          utteranceId: "answer-01",
          text: "学生回答：核心流程周五前先交付。",
          source: "typed",
          confirmedAt: "2026-12-01T00:00:30Z",
          segments: [{ segmentId: "s1", text: "核心流程周五前先交付。" }],
        },
        createdAt: "2026-12-01T00:00:00Z",
      },
    ],
    progress: {
      completedTurns: 1,
      maxCompletedTurns: 8,
      pendingTurn: null,
      phases: [{ code: "impact_ack", name: "影响澄清", status: "active" }],
    },
    opening: { roleText: "第1轮开场问题：请说明延期范围。", studentHint: "" },
  });
  render();

  const pageText = textContent(tree);
  assert.ok(pageText.includes("第1轮开场问题：请说明延期范围。"));
  assert.ok(pageText.includes("第1轮真实角色回复：我需要明确周五哪些模块可以验收。"));

  // 确认「朗读回复」按钮位于包含 roleReply.text 的容器内，而非 question.text 容器内
  const replyContainer = findNodes(
    tree,
    (n) =>
      n.type === "div" &&
      textContent(n).includes("第1轮真实角色回复：我需要明确周五哪些模块可以验收。") &&
      !textContent(n).includes("第1轮开场问题：请说明延期范围。") &&
      findNodes(n.children, (b) => b.type === "button" && textContent(b) === "朗读回复").length === 1,
  );
  assert.ok(replyContainer.length >= 1, "朗读回复按钮必须与可见 roleReply.text 位于同一区块");

  const playBtn = findNodes(tree, (n) => n.type === "button" && textContent(n) === "朗读回复")[0];
  assert.ok(playBtn);
  failTts503 = true;
  await playBtn.props.onClick();
  await new Promise((r) => setTimeout(r, 20));
  render();

  assert.deepEqual(ttsRequests, [{ source: "turn", turn_id: "turn-gap13-1" }]);
  assert.equal(ttsPlayer.getState().status, "error");
  assert.ok(
    textContent(tree).includes("第1轮真实角色回复：我需要明确周五哪些模块可以验收。"),
    "TTS 503 后可见角色回复全文必须继续留在页面可读",
  );
  assert.ok(textContent(tree).includes("语音播报暂不可用"));
  ttsPlayer.stop();
});

test("GAP-15：audio-recorder 与 mock handler 均支持 audio/wave MIME 类型并解析 WAV 时长", async (t) => {
  const storage = makeStorage();
  installGlobals(t, { localStorage: storage });

  const releasePackFixture = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/c01-release-pack.json", import.meta.url), "utf8"));
  const reportSampleFixture = JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/report-receipt-sample.json", import.meta.url), "utf8"));
  const loadSource = createSourceLoader({
    mocks: {
      "../../../../../contracts/fixtures/c01-release-pack.json": releasePackFixture,
      "../../../../../contracts/fixtures/report-receipt-sample.json": reportSampleFixture,
    },
  });
  const { encodePcm16Wav, isSupportedAudioFile, validateAudioFile } = loadSource("lib/audio-recorder.ts");
  assert.equal(isSupportedAudioFile({ name: "clip", type: "audio/wave" }), true);

  const wavBlob = encodePcm16Wav(new Float32Array(16000), 16000, 16000);
  const waveFile = new File([wavBlob], "clip", { type: "audio/wave" });
  const validation = await validateAudioFile(waveFile);
  assert.equal(validation.ok, true);
  if (validation.ok) {
    assert.ok(validation.durationMs >= 900 && validation.durationMs <= 1100);
  }

  // 验证 mock handler 接收无扩展名但 MIME=audio/wave 的上传，且 completeTurn 生成与 question.text 不同的 roleReply
  const db = loadSource("lib/mock/db.ts");
  const { handleMockRequest } = loadSource("lib/mock/handlers.ts");
  db.resetState();
  const principal = db.createPrincipal("account", "wave-mime-tester", "pw-123456");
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
        ...(method !== "GET" ? { "x-csrf-token": csrf, "idempotency-key": `wave-${Math.random()}` } : {}),
        ...extra,
      },
    });
  req("PUT", "/me/consents/training_notice", { granted: true, noticeVersion: "1.0.0" });
  req("PUT", "/me/consents/text_egress", { granted: true, noticeVersion: "1.0.0" });
  const detail = req("GET", "/scenarios/c01").body;
  const sess = req("POST", "/sessions", { scenarioId: "c01", releaseId: detail.releaseId, modality: "voice" }).body;
  const turn = req("POST", `/sessions/${sess.sessionId}/turns`, { modality: "voice" }, { "if-match": `"${sess.revision}"` }).body;
  const form = new FormData();
  form.append("file", waveFile);
  form.append("durationMs", String(validation.ok ? validation.durationMs : 1000));
  const uploaded = req("POST", `/sessions/${sess.sessionId}/turns/${turn.turnId}/audio`, form, { "if-match": `"${turn.revision}"` });
  assert.equal(uploaded.status, 202);
  db.completeAsrTurn(sess.sessionId, turn.turnId);
  const reviewTurn = req("GET", `/sessions/${sess.sessionId}/turns/${turn.turnId}`).body;
  req("PUT", `/sessions/${sess.sessionId}/turns/${turn.turnId}/confirm`, { text: "已确认语音作答。", source: "corrected_asr" }, { "if-match": `"${reviewTurn.revision}"` });
  db.completeTurn(sess.sessionId, turn.turnId);
  const sessAfter = req("GET", `/sessions/${sess.sessionId}`).body;
  assert.ok(sessAfter.recentTurns[0].roleReply?.text);
  assert.notEqual(sessAfter.recentTurns[0].roleReply.text, sessAfter.recentTurns[0].question.text);
});
