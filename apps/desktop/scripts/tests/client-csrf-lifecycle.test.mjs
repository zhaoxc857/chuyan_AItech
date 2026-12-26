import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import { createSourceLoader } from "./load-source.mjs";

const origin = "http://127.0.0.1:43127";
const loginInput = {
  handle: "synthetic-csrf-account-b",
  "password": "synthetic-login-value-not-a-real-credential",
};
const connection = Object.freeze({
  protocol: "chat_completions",
  baseUrl: "https://synthetic-csrf-provider.invalid/v1",
  modelId: "synthetic-csrf-model",
  revision: 7,
  apiKey: "synthetic-csrf-key-not-a-real-credential",
});

function response(body, status = 200, headers = {}) {
  return {
    status, ok: status >= 200 && status < 300,
    json: async () => body,
    header: (name) => headers[name] ?? null,
    headers: { get: (name) => headers[name] ?? null },
  };
}

function failure(code, status) {
  return response({
    code, message: "合成 CSRF 生命周期错误。",
    requestId: `synthetic-csrf-${code}`, retryable: false,
  }, status);
}

function deferred(t, fallback) {
  let resolve;
  const promise = new Promise((success) => { resolve = success; });
  t.after(() => resolve(fallback));
  return { promise, resolve };
}

function setup(t, mode, getApiBaseUrl = () => "/api/v1") {
  const steps = [];
  const requests = [];
  const idempotencyKeys = new Set();
  let phase = "account-a";
  let mockToken = "synthetic-session-account-a";
  let csrfIndex = 0;

  function receive(request) {
    requests.push({ ...request, phase });
    const step = steps.shift();
    assert.ok(step, `禁止非预期请求：${request.method} ${request.path}`);
    assert.equal(request.method, step.method);
    assert.equal(request.path, step.path);
    assert.equal(phase, step.phase);
    assert.equal(request.query.size, 0, "合成 Key 和配置不得进入 URL");
    assert.deepEqual(request.body, step.body ?? null);
    if (mode === "mock") assert.equal(request.headers["x-mock-session"], mockToken ?? "");
    if (request.method === "GET") {
      assert.equal(request.headers["Idempotency-Key"], undefined);
      assert.equal(Object.keys(request.headers).some((key) => key.startsWith("X-Synthetic-CSRF-")), false);
    } else {
      assert.equal(request.headers[step.csrf.headerName], step.csrf.csrfToken);
      assert.equal(Object.keys(request.headers).filter((key) => key.startsWith("X-Synthetic-CSRF-")).length, 1);
      const key = request.headers["Idempotency-Key"];
      assert.ok(key, "每次显式写入必须携带幂等键");
      assert.equal(idempotencyKeys.has(key), false, "不同显式写入不得复用幂等键");
      idempotencyKeys.add(key);
      if (request.method === "DELETE") assert.equal(request.headers["If-Match"], '"7"');
    }
    if (step.nextPhase) phase = step.nextPhase;
    return step.result;
  }

  for (const [name, value] of Object.entries({
    window: { location: { origin } },
    location: { origin },
    fetch: async (input, options) => {
      assert.equal(mode, "live", "mock 回归禁止 fetch");
      const url = new URL(input);
      assert.equal(url.origin, origin, "禁止真实后端及外部供应商请求");
      assert.ok(url.pathname.startsWith("/api/v1/"));
      assert.equal(options.credentials, "include");
      if (url.pathname.endsWith("/report/rewrite-review")) {
        assert.equal(options.redirect, "error");
        assert.equal(options.mode, "same-origin");
        assert.equal(options.cache, "no-store");
      }
      if (options.body !== undefined) assert.equal(options.headers["Content-Type"], "application/json");
      else assert.equal(options.headers["Content-Type"], undefined);
      return receive({
        method: options.method, path: url.pathname.slice("/api/v1".length),
        query: url.searchParams, headers: options.headers,
        body: options.body === undefined ? null : JSON.parse(options.body),
      });
    },
  })) {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { configurable: true, writable: true, value });
    t.after(() => {
      if (descriptor) Object.defineProperty(globalThis, name, descriptor);
      else delete globalThis[name];
    });
  }

  const loadSource = createSourceLoader({ mocks: {
    "@/lib/settings": { apiMode: () => mode, getApiBaseUrl },
    "@/lib/mock/db": { getToken: () => mockToken, setToken: (value) => { mockToken = value; } },
    "@/lib/mock": { mockRequest: (request) => {
      assert.equal(mode, "mock", "live 回归不得转入 mock");
      return receive(request);
    } },
  } });
  const { api, ApiError } = loadSource("api/client.ts");
  const path = mode === "live" ? "/me/model-connection" : "/me/consents/synthetic-csrf";
  const body = mode === "live" ? connection : { granted: true, noticeVersion: "synthetic-notice" };
  const readPath = mode === "live" ? path : "/me";
  const deletePath = mode === "live" ? path : "/sessions/synthetic-csrf-session";
  const fixture = {
    api, requests,
    expect(method, requestPath, result, options = {}) {
      steps.push({ method, path: requestPath, result, phase, ...options });
    },
    csrf() {
      const csrf = { csrfToken: `synthetic-csrf-${phase}-${++csrfIndex}`, headerName: `X-Synthetic-CSRF-${phase}` };
      fixture.expect("GET", "/auth/csrf", response(csrf));
      return csrf;
    },
    expectWrite(csrf, result = response({ revision: 8 })) {
      fixture.expect("PUT", path, result, { csrf, body });
    },
    write: () => mode === "live" ? api.saveModelConnection(connection) : api.putConsent("synthetic-csrf", body),
    stale(method, csrf, result) {
      const requestPath = method === "GET" ? readPath : method === "DELETE" ? deletePath : path;
      fixture.expect(method, requestPath, result, { csrf, ...(method === "PUT" ? { body } : {}) });
      if (method === "GET") return mode === "live" ? api.modelConnection() : api.me();
      if (method === "DELETE") return mode === "live" ? api.deleteModelConnection(7) : api.deleteSession("synthetic-csrf-session", 7);
      return fixture.write();
    },
    async switchAccount(csrf) {
      fixture.expect("POST", "/auth/logout", response(null, 204), { csrf, nextPhase: "anonymous" });
      await api.logout();
      const anonymousCsrf = fixture.csrf();
      fixture.expect("POST", "/auth/login", response({ userId: "synthetic-account-b" }, 200, {
        "X-Mock-Session": "synthetic-session-account-b",
      }), { csrf: anonymousCsrf, body: loginInput, nextPhase: "account-b" });
      await api.login(loginInput);
    },
    rejects(promise, code, status) {
      return assert.rejects(promise, (error) => {
        assert.ok(error instanceof ApiError);
        assert.equal(error.code, code);
        assert.equal(error.status, status);
        assert.equal(error.message, "合成 CSRF 生命周期错误。");
        assert.equal(error.requestId, `synthetic-csrf-${code}`);
        assert.equal(error.retryable, false);
        return true;
      });
    },
    async settle() {
      await nextTurn();
      assert.equal(steps.length, 0, "必须完成精确的合成请求序列");
    },
    async quiet() {
      const count = requests.length;
      await fixture.settle();
      assert.equal(requests.length, count, "处理错误不得自动请求 CSRF 或重发业务写入");
    },
  };
  return fixture;
}

test("ChatGPT 仅查询本地状态，各次主动操作独立携带 CSRF 和幂等键", async (t) => {
  const fixture = setup(t, "live");
  const { api } = fixture;
  const snapshot = { connected: false, sharing: false, enabled: false, pending: false };
  fixture.expect("GET", "/me/chatgpt", response(snapshot));
  assert.deepEqual(await api.chatgptStatus(), snapshot);
  assert.equal(fixture.requests.length, 1);
  const csrf = fixture.csrf();
  const selected = { registrationId: "saved", connectionId: "connection", modelId: "model", confirmCost: true };
  assert.throws(() => api.chatgptTest({ ...selected, confirmCost: false }), { code: "VALIDATION_FAILED" });
  for (const [action, perform, body] of [
    ["login", api.chatgptLogin, {}],
    ["cancel", api.chatgptCancel, {}],
    ["login", () => api.chatgptLogin({ registrationId: "synthetic", ignored: true }), { registrationId: "synthetic" }],
    ["login", () => api.chatgptLogin({ newAccount: true }), { newAccount: true }],
    ["refresh", api.chatgptRefresh, {}],
    ["test", () => api.chatgptTest({ ...selected, ignored: "private" }), selected],
    ["configure", () => api.chatgptConfigure({ modelId: "example", enabled: true, ignored: true }), { modelId: "example", enabled: true }],
    ["usage", api.chatgptUsage, {}],
    ["configure", () => api.chatgptConfigure({ modelId: "example", enabled: false }), { modelId: "example", enabled: false }],
    ["logout", api.chatgptLogout, {}],
  ]) {
    fixture.expect("POST", "/me/chatgpt/" + action, response(snapshot), { csrf, body });
    assert.deepEqual(await perform(), snapshot);
  }
  await fixture.quiet();
});

test("模拟模式不会发送 ChatGPT 请求或启动登录", async (t) => {
  const fixture = setup(t, "mock");
  assert.throws(() => fixture.api.chatgptLogin(), { code: "FORBIDDEN" });
  assert.throws(() => fixture.api.chatgptStatus(), { code: "FORBIDDEN" });
  assert.throws(() => fixture.api.chatgptTest({ confirmCost: true }), { code: "FORBIDDEN" });
  assert.equal(fixture.requests.length, 0);
});

const reviewInput = {
  planId: "a".repeat(64), utteranceId: "answer1", criterionCode: "D2.2", draft: "谁负责验收？", confirmCost: true,
};

test("复评先只读配置，确认后同源 POST 只发送必要字段、CSRF 和幂等键", async (t) => {
  const fixture = setup(t, "live");
  const { api } = fixture;
  const path = "/sessions/test%2Fsession/report/rewrite-review";
  const plan = { planId: "a".repeat(64), provider: "chatgpt-plan", modelId: "m1" };
  fixture.expect("GET", path, response(plan));
  assert.deepEqual(await api.rewritePlan("test/session"), plan);
  assert.throws(() => api.reviewRewrite("test/session", { ...reviewInput, confirmCost: false }), { code: "VALIDATION_FAILED" });
  assert.throws(() => api.reviewRewrite("test/session", { ...reviewInput, draft: "📅".repeat(1501) }), { code: "TEXT_TOO_LONG" });
  assert.equal(fixture.requests.length, 1);
  const csrf = fixture.csrf();
  const result = { provider: "chatgpt-plan", modelId: "m1", criterionCode: "D2.2",
    status: "observed", quote: "谁负责验收", finding: "询问了验收人。", action: "补充验收标准。" };
  fixture.expect("POST", path, response(result), { csrf, body: reviewInput });
  assert.deepEqual(await api.reviewRewrite("test/session", { ...reviewInput, original: "原答", report: "原报告" }), result);
  const limit = { ...reviewInput, draft: "📅".repeat(1500) };
  fixture.expect("POST", path, response(result), { csrf, body: limit });
  await api.reviewRewrite("test/session", limit);
  await fixture.quiet();
});

test("复评在模拟模式下不读取配置或发送请求", (t) => {
  const mock = setup(t, "mock");
  assert.throws(() => mock.api.rewritePlan("s"), { code: "FORBIDDEN" });
  assert.throws(() => mock.api.reviewRewrite("s", reviewInput), { code: "FORBIDDEN" });
  assert.equal(mock.requests.length, 0);
});

test("复评禁止异源，等 CSRF 期间后端改址也不得发送新稿", async (t) => {
  let base = "https://example.invalid/api/v1";
  const fixture = setup(t, "live", () => base);
  assert.throws(() => fixture.api.rewritePlan("s"), { code: "FORBIDDEN" });
  assert.throws(() => fixture.api.reviewRewrite("s", reviewInput), { code: "FORBIDDEN" });
  base = "/api/v1";
  fixture.csrf();
  const pending = fixture.api.reviewRewrite("s", reviewInput);
  base = "https://example.invalid/api/v1";
  await assert.rejects(pending, { code: "FORBIDDEN" });
  assert.equal(fixture.requests.length, 1);
  await fixture.quiet();
});

for (const mode of ["live", "mock"]) {
  for (const [method, status, code] of [
    ["GET", 401, "UNAUTHENTICATED"],
    ["PUT", 401, "UNAUTHENTICATED"],
    ["PUT", 403, "CSRF_TOKEN_INVALID"],
    ["DELETE", 401, "UNAUTHENTICATED"],
    ["DELETE", 403, "CSRF_TOKEN_INVALID"],
  ]) {
    test(`CSRF ${mode}：A 的旧 ${method}/${status} 不清除 B 主动写入已建立的缓存`, async (t) => {
      const fixture = setup(t, mode);
      const csrfA = fixture.csrf();
      fixture.expectWrite(csrfA);
      await fixture.write();
      const oldResponse = deferred(t, failure(code, status));
      const oldFailure = fixture.rejects(fixture.stale(method, csrfA, oldResponse.promise), code, status);
      // 确认 A 已发出请求，再执行真实客户端退出与登录，而非重载模块隐藏竞态。
      await fixture.settle();
      await fixture.switchAccount(csrfA);
      const csrfB = fixture.csrf();
      fixture.expectWrite(csrfB);
      await fixture.write();
      const beforeOldError = fixture.requests.length;
      oldResponse.resolve(failure(code, status));
      await oldFailure;
      await fixture.quiet();
      assert.equal(fixture.requests.length, beforeOldError);
      fixture.expectWrite(csrfB);
      await fixture.write();
      await fixture.quiet();
      assert.deepEqual(fixture.requests.map(({ phase, method, path }) => `${phase} ${method} ${path}`), [
        "account-a GET /auth/csrf",
        `account-a PUT ${mode === "live" ? "/me/model-connection" : "/me/consents/synthetic-csrf"}`,
        `account-a ${method} ${mode === "live" ? "/me/model-connection" : method === "GET" ? "/me" : method === "DELETE" ? "/sessions/synthetic-csrf-session" : "/me/consents/synthetic-csrf"}`,
        "account-a POST /auth/logout", "anonymous GET /auth/csrf", "anonymous POST /auth/login",
        "account-b GET /auth/csrf",
        ...Array(2).fill(`account-b PUT ${mode === "live" ? "/me/model-connection" : "/me/consents/synthetic-csrf"}`),
      ]);
    });
  }

  for (const [status, code] of [[401, "UNAUTHENTICATED"], [403, "CSRF_TOKEN_INVALID"]]) {
    test(`CSRF ${mode}：当前代 ${status} 仍失效缓存，下次显式写入重新初始化`, async (t) => {
      const fixture = setup(t, mode);
      const csrf = fixture.csrf();
      fixture.expectWrite(csrf);
      await fixture.write();
      fixture.expectWrite(csrf, failure(code, status));
      await fixture.rejects(fixture.write(), code, status);
      await fixture.quiet();
      const refreshedCsrf = fixture.csrf();
      fixture.expectWrite(refreshedCsrf);
      await fixture.write();
      await fixture.quiet();
    });

    test(`CSRF ${mode}：错误体解析跨过身份切换后，旧 ${status} 不清除 B 缓存`, async (t) => {
      const fixture = setup(t, mode);
      const csrfA = fixture.csrf();
      fixture.expectWrite(csrfA);
      await fixture.write();
      const oldErrorBody = deferred(t, await failure(code, status).json());
      let parsing = false;
      const oldResponse = failure(code, status);
      oldResponse.json = () => { parsing = true; return oldErrorBody.promise; };
      const oldFailure = fixture.rejects(fixture.stale("GET", csrfA, oldResponse), code, status);
      await fixture.settle();
      assert.equal(parsing, true, "A 的错误头已到达，错误体仍未解析完成");
      await fixture.switchAccount(csrfA);
      const csrfB = fixture.csrf();
      fixture.expectWrite(csrfB);
      await fixture.write();
      oldErrorBody.resolve(await failure(code, status).json());
      await oldFailure;
      await fixture.quiet();
      fixture.expectWrite(csrfB);
      await fixture.write();
      await fixture.quiet();
    });
  }

  test(`CSRF ${mode}：非认证错误保留当前缓存，不自动重试`, async (t) => {
    const fixture = setup(t, mode);
    const csrf = fixture.csrf();
    fixture.expectWrite(csrf, failure("SERVICE_UNAVAILABLE", 503));
    await fixture.rejects(fixture.write(), "SERVICE_UNAVAILABLE", 503);
    await fixture.quiet();
    fixture.expectWrite(csrf);
    await fixture.write();
    await fixture.quiet();
  });
}

test("previewVoice：同源本机直传短 WAV，保留取消信号，字幕预览不写幂等回执", async (t) => {
  let base = "/api/v1";
  let mode = "live";
  let changeDuringCsrf = false;
  const calls = [];
  for (const [key, value] of [["window", { location: { origin } }], ["location", { origin }]]) {
    const previous = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, value });
    t.after(() => previous ? Object.defineProperty(globalThis, key, previous) : delete globalThis[key]);
  }
  t.mock.method(globalThis, "fetch", async (url, options) => {
    calls.push({ url, options });
    if (url.endsWith("/auth/csrf")) {
      if (changeDuringCsrf) base = "https://example.invalid/api/v1";
      return response({ csrfToken: "preview-only", headerName: "X-CSRF-Token" });
    }
    return response({ text: "本机字幕" });
  });
  const build = () => createSourceLoader({
    mocks: {
      "@/lib/settings": { apiMode: () => mode, getApiBaseUrl: () => base },
      "@/lib/mock/db": { getToken: () => null, setToken: () => {} },
      "@/lib/mock": { mockRequest: () => assert.fail("禁止模拟字幕") },
    },
  })("api/client.ts").api;
  const api = build();
  const wav = new Blob([new Uint8Array(64)], { type: "audio/wav" });
  const { signal } = new AbortController();
  assert.deepEqual(await api.previewVoice("s-1", wav, signal), { text: "本机字幕" });
  assert.equal(calls.length, 2);
  const { url, options } = calls[1];
  assert.equal(url, origin + "/api/v1/sessions/s-1/voice-preview");
  assert.equal(options.method, "POST");
  assert.equal(options.headers["X-CSRF-Token"], "preview-only");
  assert.equal(options.headers["Content-Type"], "audio/wav");
  assert.equal(options.headers["Idempotency-Key"], undefined);
  assert.equal(options.headers["If-Match"], undefined);
  assert.equal(options.redirect, "error");
  assert.equal(options.signal, signal);
  assert.equal(options.body, wav);
  mode = "mock";
  await assert.rejects(api.previewVoice("s-1", wav), { code: "FORBIDDEN" });
  mode = "live";
  base = "https://example.invalid/api/v1";
  await assert.rejects(build().previewVoice("s-1", wav), { code: "FORBIDDEN" });
  assert.equal(calls.length, 2);
  base = "/api/v1";
  changeDuringCsrf = true;
  await assert.rejects(build().previewVoice("s-1", wav), { code: "FORBIDDEN" });
  assert.equal(calls.length, 3);
});

test("uploadTurnAudio：live 模式直传 FormData 且不覆盖 Content-Type", async (t) => {
  const seen = [];
  const fetchDescriptor = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  const windowDescriptor = Object.getOwnPropertyDescriptor(globalThis, "window");
  const locationDescriptor = Object.getOwnPropertyDescriptor(globalThis, "location");
  Object.defineProperty(globalThis, "window", { configurable: true, writable: true, value: { location: { origin } } });
  Object.defineProperty(globalThis, "location", { configurable: true, writable: true, value: { origin } });
  Object.defineProperty(globalThis, "fetch", {
    configurable: true,
    writable: true,
    value: async (input, options) => {
      const url = new URL(input);
      seen.push({ method: options.method, path: url.pathname.slice("/api/v1".length), headers: options.headers, body: options.body });
      if (url.pathname === "/api/v1/auth/csrf") {
        return response({ csrfToken: "synthetic-audio-csrf", headerName: "X-CSRF-Token" });
      }
      assert.equal(options.headers["Content-Type"], undefined, "FormData 上传禁止手动设置 Content-Type");
      assert.equal(options.headers["X-CSRF-Token"], "synthetic-audio-csrf");
      assert.equal(options.headers["If-Match"], '"5"');
      assert.ok(options.headers["Idempotency-Key"]);
      assert.ok(options.body instanceof FormData);
      return response({
        id: "turn-1", turnId: "turn-1", sessionId: "sess-1", ordinal: 1,
        modality: "voice", state: "ASR_PENDING", revision: 6, statusUrl: "/api/v1/sessions/sess-1/turns/turn-1",
      }, 202);
    },
  });
  t.after(() => {
    for (const [key, desc] of [["fetch", fetchDescriptor], ["window", windowDescriptor], ["location", locationDescriptor]]) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  });
  const loadSource = createSourceLoader({
    mocks: {
      "@/lib/settings": { apiMode: () => "live", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => null, setToken: () => {} },
      "@/lib/mock": { mockRequest: () => assert.fail("live 模式不应转入 mock") },
    },
  });
  const { api } = loadSource("api/client.ts");
  const wavBlob = new Blob([new Uint8Array([82, 73, 70, 70])], { type: "audio/wav" });
  const accepted = await api.uploadTurnAudio("sess-1", "turn-1", 5, wavBlob, 3200);
  assert.equal(accepted.turnId, "turn-1");
  assert.equal(seen.length, 2);
  assert.equal(seen[1].path, "/sessions/sess-1/turns/turn-1/audio");
  assert.equal(seen[1].body.get("durationMs"), "3200");
  assert.ok(seen[1].body.get("file") instanceof Blob);

  // 未探测时长（0 / <0.5 / 负数 / NaN / undefined）不得携带 durationMs；正整数按四舍五入透传
  const webmFile = new File([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 0x01])], "rec.webm", { type: "audio/webm" });
  for (const unprobed of [0, 0.4, -100, Number.NaN, undefined]) {
    const beforeCount = seen.length;
    await api.uploadTurnAudio("sess-1", "turn-1", 5, webmFile, unprobed);
    assert.equal(seen.length, beforeCount + 1);
    const sentForm = seen.at(-1).body;
    assert.equal(sentForm.has("durationMs"), false, `durationMs=${String(unprobed)} 时应省略 durationMs 字段`);
    assert.equal(sentForm.get("file").name, "rec.webm");
  }
  await api.uploadTurnAudio("sess-1", "turn-1", 5, webmFile, 1250);
  assert.equal(seen.at(-1).body.get("durationMs"), "1250");
});

test("uploadTurnAudio 与 mock handler 一致性：省略 durationMs 成功而显式 durationMs=0 返回 422 VALIDATION_FAILED", async (t) => {
  const store = new Map();
  const prevStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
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
    if (prevStorage) Object.defineProperty(globalThis, "localStorage", prevStorage);
    else delete globalThis.localStorage;
  });

  const releasePackFixture = JSON.parse(
    readFileSync(new URL("../../../../contracts/fixtures/c01-release-pack.json", import.meta.url), "utf8"),
  );
  const reportSampleFixture = JSON.parse(
    readFileSync(new URL("../../../../contracts/fixtures/report-receipt-sample.json", import.meta.url), "utf8"),
  );
  const mockLoader = createSourceLoader({
    mocks: {
      "../../../../../contracts/fixtures/c01-release-pack.json": releasePackFixture,
      "../../../../../contracts/fixtures/report-receipt-sample.json": reportSampleFixture,
    },
  });
  const db = mockLoader("lib/mock/db.ts");
  const { handleMockRequest, MockHttpError } = mockLoader("lib/mock/handlers.ts");
  db.resetState();
  const principal = db.createPrincipal("account", "webm-parity-user", "pw-123456");
  const sessionToken = db.issueToken(principal.id);
  const csrf = db.csrfForSession(sessionToken);

  const clientLoader = createSourceLoader({
    mocks: {
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => sessionToken, setToken: () => {} },
      "@/lib/mock": {
        mockRequest: async (request) => {
          try {
            const res = handleMockRequest(request);
            return {
              status: res.status,
              ok: res.status >= 200 && res.status < 300,
              json: async () => res.body,
              header: (name) => res.headers?.[name] ?? res.headers?.[name.toLowerCase()] ?? null,
            };
          } catch (err) {
            if (err instanceof MockHttpError) {
              return {
                status: err.status,
                ok: false,
                json: async () => ({
                  code: err.code,
                  message: err.message,
                  requestId: "mock-req",
                  retryable: false,
                }),
                header: () => null,
              };
            }
            throw err;
          }
        },
      },
    },
  });
  const { api } = clientLoader("api/client.ts");

  await api.putConsent("training_notice", { granted: true, noticeVersion: "2026-12" });
  await api.putConsent("text_egress", { granted: true, noticeVersion: "2026-12" });
  const detail = await api.scenario("c01");
  const sess = await api.createSession({ scenarioId: "c01", releaseId: detail.releaseId, modality: "voice" });

  // 1) 显式发送 durationMs="0" 时，mock handler 必须与真实后端一致返回 422 VALIDATION_FAILED
  const t1 = await api.createTurn(sess.sessionId, sess.revision, { modality: "voice" });
  const badForm = new FormData();
  badForm.append("file", new File([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 0x01])], "bad.webm", { type: "audio/webm" }));
  badForm.append("durationMs", "0");
  assert.throws(
    () =>
      handleMockRequest({
        method: "POST",
        path: `/sessions/${sess.sessionId}/turns/${t1.turnId}/audio`,
        headers: {
          "x-mock-session": sessionToken,
          "x-csrf-token": csrf,
          "if-match": `"${t1.revision}"`,
          "idempotency-key": "mock-zero-dur-1",
        },
        body: badForm,
        query: new URLSearchParams(),
      }),
    (err) => err instanceof MockHttpError && err.status === 422 && err.code === "VALIDATION_FAILED",
  );

  // 2) api.uploadTurnAudio(..., 0) 省略 durationMs 后，mock 模式下同一轮次可正常上传
  const webmFile = new File([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 0x01])], "unprobed.webm", { type: "audio/webm" });
  const uploaded0 = await api.uploadTurnAudio(sess.sessionId, t1.turnId, t1.revision, webmFile, 0);
  assert.equal(uploaded0.turnId, t1.turnId);
  assert.equal(uploaded0.state, "ASR_PENDING");

  // 3) 合法正整数 durationMs=1250 同样可正常上传
  await api.discardTurn(sess.sessionId, t1.turnId, uploaded0.revision);
  const afterDiscard = await api.session(sess.sessionId);
  const t2 = await api.createTurn(sess.sessionId, afterDiscard.revision, { modality: "voice" });
  const uploaded1250 = await api.uploadTurnAudio(sess.sessionId, t2.turnId, t2.revision, webmFile, 1250);
  assert.equal(uploaded1250.turnId, t2.turnId);
  assert.equal(uploaded1250.state, "ASR_PENDING");
});
