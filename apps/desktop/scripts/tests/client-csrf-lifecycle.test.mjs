import assert from "node:assert/strict";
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

function setup(t, mode) {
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
    "@/lib/settings": { apiMode: () => mode, getApiBaseUrl: () => "/api/v1" },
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
});
