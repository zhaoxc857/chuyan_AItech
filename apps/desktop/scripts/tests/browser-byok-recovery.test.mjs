import assert from "node:assert/strict";
import { setTimeout as sleep } from "node:timers/promises";
import test from "node:test";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

const syntheticKey = "synthetic-byok-browser-key-not-a-real-credential";
const syntheticCsrf = "synthetic-byok-csrf";
const initial = {
  id: "33333333-3333-4333-8333-333333333331", slot: "actor", protocol: "chat_completions",
  baseUrl: "https://synthetic-provider.invalid/v1", modelId: "synthetic-saved-model",
  revision: 3, hasKey: true, testStatus: "untested", testedAt: null, cleanupPending: false,
};
const latest = { ...initial, modelId: "synthetic-current-model", revision: 7 };
const asrInitial = {
  id: "33333333-3333-4333-8333-333333333339", slot: "asr", protocol: "audio_transcriptions",
  baseUrl: "https://synthetic-asr.invalid/v1", modelId: "synthetic-asr-model",
  revision: 1, hasKey: true, testStatus: "untested", testedAt: null, cleanupPending: false,
};
const judgeShared = {
  id: "33333333-3333-4333-8333-333333333338", slot: "judge", protocol: "chat_completions",
  baseUrl: initial.baseUrl, modelId: "synthetic-judge-model",
  revision: 1, hasKey: true, testStatus: "untested", testedAt: null, cleanupPending: false,
};
function connectionsPayload(actor, { judge = null, asr = null, storageAvailable = true } = {}) {
  return { storageAvailable, slots: { actor, judge, asr }, connection: actor };
}
const guestPrincipal = {
  id: "44444444-4444-4444-8444-444444444444", kind: "guest", handle: "synthetic-byok-switched-guest",
  state: "active", statusUrl: "/api/v1/me", consents: [],
  retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
  deletion: { requested: false, state: null, requestedAt: null },
};
const secondAccount = {
  ...guestPrincipal,
  id: "55555555-5555-4555-8555-555555555555", kind: "account", handle: "synthetic-byok-second-account",
};
const secondConnection = {
  ...initial, id: "66666666-6666-4666-8666-666666666666",
  baseUrl: "https://synthetic-second-provider.invalid/v1", modelId: "synthetic-second-account-model", revision: 11,
};
const secondPassword = "synthetic-second-account-password-not-a-real-credential";
const secondKey = "synthetic-second-account-key-not-a-real-credential";
const modelInput = "[...document.querySelectorAll('main label')].find(node => node.textContent.startsWith('模型标识'))?.control";
const keyInput = "document.querySelector('main input[type=password]')";
const baseInput = "document.querySelector('main input[type=url]')";
const copySelect = "[...document.querySelectorAll('main label')].find(node => node.textContent.startsWith('复用同地址槽位 Key'))?.control";
const apiBaseInput = "[...document.querySelectorAll('main label')].find(node => node.textContent.startsWith('API 基址'))?.control";
const tabExpression = (label) => `[...document.querySelectorAll('main [role=tab]')].find(node => node.textContent.includes(${JSON.stringify(label)}))`;
const saveNotice = "配置已保存，未调用模型。请在新练习开始前核对对话和评审来源。";
const deleteNotice = "模型配置与系统凭据已删除。供应商已经接收的数据不在本机删除范围内。";

const scenarioGroups = {
  read: { label: "读取恢复、基址与访客读取/草稿隔离", count: 7 },
  account: { label: "正式账号 A→B 在途请求隔离", count: 16 },
  save: { label: "保存恢复与访客在途保存隔离", count: 6 },
  delete: { label: "删除恢复与访客在途删除隔离", count: 6 },
  slots: { label: "多槽位切换、同地址 Key 复用与改址校验", count: 6 },
};

// 每组独立浏览器、请求状态及清理；仅 API 边界合成，生产页面与输入事件均真实执行。
async function runByokGroup(t, group) {
  const { cdp, origin, errors } = await openStaticBrowser(t, "account");
  const wait = (predicate, label) => waitFor(predicate, label, errors);
  const visible = (text) => evaluate(cdp, textExpression(text));
  const operationErrors = () => evaluate(cdp, "[...document.querySelectorAll('main [role=alert], main [role=status]')].filter(node => [...node.querySelectorAll('p')].some(title => title.textContent.trim() === '操作未完成')).map(node => node.textContent.trim())");
  let state;
  const fulfill = (requestId, body, responseCode = 200) => cdp.send("Fetch.fulfillRequest", {
    requestId, responseCode,
    responseHeaders: [{ name: "Content-Type", value: "application/json; charset=utf-8" }],
    ...(responseCode === 204 ? {} : { body: Buffer.from(JSON.stringify(body)).toString("base64") }),
  });
  const completedRequests = new Set();
  const failedRequests = new Map();
  cdp.on("Network.loadingFinished", ({ requestId }) => completedRequests.add(requestId));
  cdp.on("Network.loadingFailed", ({ requestId, errorText, canceled }) => failedRequests.set(requestId, { errorText, canceled }));
  cdp.on("Fetch.requestPaused", async ({ requestId, networkId, request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin) {
      errors.push(`拒绝外部请求：${url.origin}`);
      await cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
      return;
    }
    if (!url.pathname.startsWith("/api/")) {
      assert.ok(["GET", "HEAD"].includes(request.method), "静态资源只能读取");
      return cdp.send("Fetch.continueRequest", { requestId });
    }
    assert.equal(url.search, "", "Key 和模型配置不能进入查询参数");
    if (state.identity && url.pathname.startsWith("/api/v1/auth/")) {
      const identity = state.identity;
      const path = url.pathname.slice("/api/v1".length);
      const headers = Object.fromEntries(Object.entries(request.headers).map(([key, value]) => [key.toLowerCase(), value]));
      assert.ok(["account", "anonymous"].includes(identity.phase), "身份切换完成后不能自动进行认证写入或初始化 CSRF");
      const token = identity.phase === "account" && state.csrf === 1
        ? syntheticCsrf : `synthetic-identity-${identity.phase}-csrf`;
      identity.operations.push(`${request.method} ${path}`);
      if (path === "/auth/csrf") {
        assert.equal(request.method, "GET");
        assert.equal(request.postData, undefined);
        assert.ok(!identity.csrfPhases.has(identity.phase), "每阶段只显式初始化一次合成 CSRF");
        identity.csrfPhases.add(identity.phase);
        return fulfill(requestId, { csrfToken: token, headerName: "X-CSRF-Token" });
      }
      assert.equal(request.method, "POST");
      assert.equal(headers["x-csrf-token"], token, "退出后的新会话不得复用旧 CSRF");
      assert.ok(headers["idempotency-key"], "身份操作经过生产幂等客户端");
      if (path === "/auth/logout") {
        assert.equal(identity.phase, "account");
        assert.equal(request.postData, undefined, "退出不发送模型、Key 或其他正文");
        assert.equal(headers["content-type"], undefined);
        identity.phase = "anonymous";
        return fulfill(requestId, undefined, 204);
      }
      if (identity.nextAccount) {
        assert.equal(path, "/auth/login", "正式账号切换只允许显式退出及登录，不创建访客或注册");
        assert.equal(identity.phase, "anonymous");
        assert.equal(headers["content-type"], "application/json");
        assert.deepEqual(JSON.parse(request.postData), { handle: identity.nextAccount.handle, password: secondPassword }, "登录仅发送新合成账号及口令，不携带旧账号配置或 Key");
        identity.phase = "second-account";
        return fulfill(requestId, {
          id: identity.nextAccount.id, kind: identity.nextAccount.kind, handle: identity.nextAccount.handle,
          state: identity.nextAccount.state, statusUrl: identity.nextAccount.statusUrl,
        });
      }
      assert.equal(path, "/auth/guest", "只允许显式退出和创建访客，不开放其他认证写入");
      assert.equal(identity.phase, "anonymous");
      assert.equal(headers["content-type"], "application/json");
      assert.deepEqual(JSON.parse(request.postData), {}, "访客创建不携带旧账号、配置或 Key");
      identity.phase = "guest";
      return fulfill(requestId, {
        id: guestPrincipal.id, kind: guestPrincipal.kind, handle: guestPrincipal.handle,
        state: guestPrincipal.state, statusUrl: guestPrincipal.statusUrl,
      });
    }
    if (state.identity && url.pathname === "/api/v1/scenarios") {
      assert.equal(state.identity.phase, state.identity.nextAccount ? "second-account" : "guest");
      assert.equal(request.method, "GET");
      assert.equal(request.postData, undefined);
      state.identity.operations.push("GET /scenarios");
      return fulfill(requestId, { items: [], nextCursor: null });
    }
    if (url.pathname === "/api/v1/me") {
      assert.equal(request.method, "GET");
      assert.equal(request.postData, undefined);
      if (state.identity) {
        assert.equal(state.identity.phase, state.identity.nextAccount ? "second-account" : "guest", "只允许读取本场景明确切换后的身份");
        state.identity.operations.push("GET /me");
        return fulfill(requestId, state.identity.nextAccount ?? guestPrincipal);
      }
      return fulfill(requestId, {
        id: "33333333-3333-4333-8333-333333333332", kind: "account", handle: "synthetic-browser-byok",
        state: "active", statusUrl: "/api/v1/me", consents: [],
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" },
        deletion: { requested: false, state: null, requestedAt: null },
      });
    }
    if (url.pathname === "/api/v1/auth/csrf") {
      assert.notEqual(state.writeMethod, "GET", "只读恢复不初始化写操作凭据");
      assert.equal(request.method, "GET");
      assert.equal(request.postData, undefined);
      state.csrf += 1;
      assert.equal(state.csrf, 1, "同一页面只初始化一次合成 CSRF");
      return fulfill(requestId, { csrfToken: syntheticCsrf, headerName: "X-CSRF-Token" });
    }
    if (url.pathname === "/api/v1/me/chatgpt") {
      assert.equal(request.method, "GET", "查看账号页不启动 ChatGPT 登录");
      assert.equal(request.postData, undefined);
      return fulfill(requestId, {
        available: true, connected: false, sharing: false, enabled: false, pending: false,
        email: null, modelId: null, models: [], connectionId: null, error: null,
      });
    }
    if (url.pathname === "/api/v1/me/model-connection/capabilities") {
      assert.equal(request.method, "GET");
      assert.equal(request.postData, undefined);
      return fulfill(requestId, {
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
      });
    }
    const isSlotsRead = url.pathname === "/api/v1/me/model-connections";
    const isSlotWrite = /^\/api\/v1\/me\/model-connections\/(actor|judge|asr)$/.test(url.pathname);
    assert.ok(isSlotsRead || isSlotWrite, "不能调用连接测试、训练、评分或其他 API");
    if (request.method === "GET") assert.equal(isSlotsRead, true);
    else assert.equal(isSlotWrite, true);
    if (state.identity?.nextAccount) {
      assert.equal(state.identity.phase, "second-account");
      assert.equal(request.method, "GET", "新正式账号只允许独立读取，不自动写入或测试");
      state.identity.operations.push("GET /me/model-connections");
    } else {
      assert.equal(state.identity, undefined, "退出后的访客不得读取或写入模型连接配置");
    }
    assert.ok(["GET", state.writeMethod].includes(request.method), "只允许读取和本场景明确授权的写操作");
    assert.equal(state.pending, null, "不并行读取、保存或删除配置");
    const headers = Object.fromEntries(Object.entries(request.headers).map(([key, value]) => [key.toLowerCase(), value]));
    const body = request.postData === undefined ? undefined : JSON.parse(request.postData);
    if (request.method === "GET") {
      assert.equal(body, undefined, "重新读取不能再次发送 Key");
    } else {
      assert.equal(headers["x-csrf-token"], syntheticCsrf);
      assert.ok(headers["idempotency-key"], "写操作仍经过生产 CSRF 与幂等客户端");
      if (request.method === "PUT") assert.equal(headers["content-type"], "application/json");
      else {
        assert.equal(request.postData, undefined, "删除不发送 Key、模型或其他正文");
        assert.equal(headers["content-type"], undefined);
      }
    }
    const operation = { method: request.method, path: url.pathname.slice("/api/v1".length), requestId, networkId, body, headers };
    state.operations.push(operation);
    state.pending = operation;
  });
  await cdp.send("Network.enable");
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });

  const scenarios = Object.fromEntries(Object.keys(scenarioGroups).map((key) => [key, []]));
  function scenario(key, name, run) {
    scenarios[key].push({ name, run });
  }

  async function click(label, expression = buttonExpression(label)) {
    const point = await evaluate(cdp, `(() => {
      const node = ${expression};
      if (!node || node.disabled || node.getAttribute('aria-disabled') === 'true') return null;
      node.scrollIntoView({ block: 'center' });
      const box = node.getBoundingClientRect();
      return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    })()`);
    assert.ok(point, `必须能点击「${label}」`);
    await cdp.send("Input.dispatchMouseEvent", { type: "mousePressed", button: "left", clickCount: 1, ...point });
    await cdp.send("Input.dispatchMouseEvent", { type: "mouseReleased", button: "left", clickCount: 1, ...point });
  }
  async function fill(expression, text) {
    assert.equal(await evaluate(cdp, `(() => {
      const node = ${expression};
      if (!node || node.disabled) return false;
      node.focus(); node.select(); return true;
    })()`), true, "必须通过可编辑的生产 input 输入");
    await cdp.send("Input.insertText", { text });
    await wait(() => evaluate(cdp, `(${expression})?.value === ${JSON.stringify(text)}`), "真实输入事件更新表单");
  }
  async function quiet(methods) {
    await sleep(650); // 有界观察，不声明任意未来时刻不会重试。
    assert.deepEqual(errors.map(String), []);
    assert.deepEqual(state.operations.map(({ method }) => method), methods, "等待/错误/读取均不得自动写入或重读");
  }
  async function privateKeyCleared() {
    assert.equal(await evaluate(cdp, `(${keyInput})?.value`), "", "提交完成或失败后必须清空内存表单 Key");
    assert.equal(await evaluate(cdp, `(${keyInput})?.type`), "password");
    assert.equal(await evaluate(cdp, `(() => {
      const persisted = [document.body.innerText, ...Object.values(localStorage), ...Object.values(sessionStorage)];
      return persisted.some(value => value.includes(${JSON.stringify(syntheticKey)}));
    })()`), false, "合成 Key 不得进入可见文本或浏览器持久化存储");
  }
  async function blocked(loading = false) {
    for (const label of ["保存配置", "测试连接", "重新读取", "删除配置与 Key"]) {
      assert.equal(await evaluate(cdp, `(${buttonExpression(label)})?.disabled`), true, `忙碌时禁用「${label}」`);
      await evaluate(cdp, `(${buttonExpression(label)}).click()`);
    }
    assert.equal(await evaluate(cdp, `(${keyInput})?.disabled`), true);
    assert.equal(await evaluate(cdp, `(${modelInput})?.disabled`), true);
    assert.equal(await evaluate(cdp, `(${baseInput})?.disabled`), true);
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.getAttribute('aria-busy')`), loading ? "true" : null);
  }
  async function respond(body, code = 200) {
    const operation = state.pending;
    assert.ok(operation, "必须存在等待中的显式请求");
    state.pending = null;
    await fulfill(operation.requestId, body, code);
  }
  async function beginRead(writeMethod = "PUT") {
    state = { operations: [], pending: null, csrf: 0, writeMethod };
    await cdp.send("Page.navigate", { url: `${origin}/account/` });
    await wait(() => state.pending?.method === "GET" && visible("正在读取模型配置"), "认证后读取账号模型配置");
  }
  async function begin(writeMethod = "PUT") {
    await beginRead(writeMethod);
    await respond(connectionsPayload(initial));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(initial.modelId)} && !(${modelInput}).disabled`), "初始配置可编辑");
    await privateKeyCleared();
    assert.deepEqual(await operationErrors(), []);
    assert.equal(await visible("多槽位自备 Key 配置"), true);
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.disabled`), true, "未更改时不能保存");
    await quiet(["GET"]);
  }
  async function startSave() {
    await fill(modelInput, "synthetic-requested-model");
    await fill(keyInput, syntheticKey);
    assert.equal(await evaluate(cdp, `(${buttonExpression("测试连接")})?.disabled`), true, "未保存更改不能触发付费测试");
    await click("保存配置");
    await wait(() => state.pending?.method === "PUT", "明确点击才发送保存");
    assert.deepEqual(state.pending.body, {
      protocol: "chat_completions", baseUrl: initial.baseUrl, modelId: "synthetic-requested-model",
      revision: 3, apiKey: syntheticKey,
    }, "仅保存当前配置和本次输入的合成 Key");
    await blocked(true);
    assert.equal(await visible(saveNotice), false);
    await quiet(["GET", "PUT"]);
  }
  async function failed(message) {
    await wait(async () => (await operationErrors()).some((text) => text.includes(message)), "保存错误真实呈现");
    await wait(() => evaluate(cdp, `(${buttonExpression("重新读取")})?.disabled === false`), "失败释放读取入口");
    await privateKeyCleared();
    assert.equal(await visible(saveNotice), false, "失败不显示保存成功");
    assert.equal(await evaluate(cdp, `(${modelInput})?.value`), "synthetic-requested-model", "失败保留非敏感草稿供用户识别");
    assert.equal(await evaluate(cdp, `(${buttonExpression("测试连接")})?.disabled`), true);
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.getAttribute('aria-busy')`), null);
    await quiet(["GET", "PUT"]);
  }
  async function reload(connection) {
    await click("重新读取");
    await wait(() => state.pending?.method === "GET" && visible("正在读取模型配置"), "显式恢复只发只读请求");
    assert.deepEqual(await operationErrors(), [], "重新读取清除保存错误");
    await blocked();
    await privateKeyCleared();
    await quiet(["GET", "PUT", "GET"]);
    await respond(connectionsPayload(connection));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(connection.modelId)} && !(${modelInput}).disabled`), "以最新配置替换旧草稿");
    assert.equal(await evaluate(cdp, `(${baseInput})?.value`), connection.baseUrl);
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.disabled`), true, "最新配置未更改时不能再次保存");
    assert.equal(await evaluate(cdp, `(${buttonExpression("测试连接")})?.disabled`), false, "恢复后仍须明确确认才能测试");
    assert.deepEqual(await operationErrors(), []);
    assert.equal(await visible(saveNotice), false, "读取成功不能伪装成保存成功");
    await privateKeyCleared();
    await quiet(["GET", "PUT", "GET"]);
  }

  async function unreadableConfiguration({ loading = false, storageUnavailable = false, byokCsrf = 0 } = {}) {
    for (const expression of [baseInput, modelInput, keyInput]) {
      assert.equal(await evaluate(cdp, `(${expression})?.value`), "", "未取得可用配置时不填入猜测的地址、模型或 Key");
      assert.equal(await evaluate(cdp, `(${expression})?.disabled`), true, "未确认安全存储可用前不可编辑");
    }
    for (const label of ["保存配置", "测试连接"]) {
      assert.equal(await evaluate(cdp, `(${buttonExpression(label)})?.disabled`), true);
      await evaluate(cdp, `(${buttonExpression(label)}).click()`);
    }
    assert.equal(await evaluate(cdp, `(${buttonExpression("重新读取")})?.disabled`), loading);
    if (loading) await evaluate(cdp, `(${buttonExpression("重新读取")}).click()`);
    assert.equal(await evaluate(cdp, `(${buttonExpression("删除配置与 Key")}) === undefined`), true);
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]') === null"), true);
    assert.equal(await visible("正在读取模型配置"), loading);
    assert.equal(await visible("安全存储不可用"), storageUnavailable, "读取失败不等于已确认安全存储不可用");
    assert.equal(await visible(saveNotice), false);
    assert.equal(await visible(deleteNotice), false);
    await privateKeyCleared();
    assert.equal(state.csrf, byokCsrf, "只允许场景内已明确提交的 BYOK 写操作初始化 CSRF，读取本身不触发业务写入");
  }
  async function initialReadFailed(message, methods) {
    await wait(async () => (await operationErrors()).some((text) => text.includes(message)), "首次配置读取错误真实呈现");
    await wait(() => evaluate(cdp, `(${buttonExpression("重新读取")})?.disabled === false`), "读取失败后提供显式恢复入口");
    await unreadableConfiguration();
    await quiet(methods);
  }
  async function retryInitialRead(methods) {
    await click("重新读取");
    await wait(() => state.pending?.method === "GET" && visible("正在读取模型配置"), "明确重新读取才再次查询");
    assert.deepEqual(await operationErrors(), [], "显式恢复清除旧读取错误");
    await unreadableConfiguration({ loading: true });
    await quiet(methods);
  }

  scenario("read", "首次读取连续 503：不自动重试或开放表单，逐次显式读取后恢复已有配置", async () => {
    await beginRead("GET");
    await unreadableConfiguration({ loading: true });
    await quiet(["GET"]);
    await respond({ code: "SERVICE_UNAVAILABLE", message: "合成首次配置读取暂不可用。", requestId: "synthetic-initial-read-unavailable", retryable: true }, 503);
    await initialReadFailed("合成首次配置读取暂不可用。", ["GET"]);
    await retryInitialRead(["GET", "GET"]);
    await respond({ code: "SERVICE_UNAVAILABLE", message: "合成再次读取仍暂不可用。", requestId: "synthetic-repeated-read-unavailable", retryable: true }, 503);
    await initialReadFailed("合成再次读取仍暂不可用。", ["GET", "GET"]);
    assert.equal(await visible("合成首次配置读取暂不可用。"), false, "新错误替换旧错误");
    await retryInitialRead(["GET", "GET", "GET"]);
    await respond(connectionsPayload(latest));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(latest.modelId)} && !(${modelInput}).disabled`), "首次成功读取后才使用最新配置");
    assert.equal(await evaluate(cdp, `(${baseInput})?.value`), latest.baseUrl);
    assert.equal(await evaluate(cdp, `(${keyInput})?.disabled`), false);
    assert.equal(await evaluate(cdp, `(${keyInput})?.getAttribute('aria-required')`), null, "已有安全凭据时不要求重新输入 Key");
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.disabled`), true, "只读成功不生成未保存草稿");
    assert.equal(await evaluate(cdp, `(${buttonExpression("测试连接")})?.disabled`), false, "测试恢复为可用入口但不自动调用");
    assert.equal(await evaluate(cdp, `(${buttonExpression("删除配置与 Key")})?.disabled`), false);
    assert.equal(await visible("已安全保存，不回显"), true);
    assert.equal(await visible("安全存储不可用"), false);
    assert.equal(await visible("正在读取模型配置"), false);
    assert.equal(await visible(saveNotice), false, "读取成功不能当作保存成功");
    assert.equal(await visible(deleteNotice), false);
    assert.deepEqual(await operationErrors(), []);
    await privateKeyCleared();
    assert.equal(state.csrf, 0);
    await quiet(["GET", "GET", "GET"]);
  });
  scenario("read", "首次读取网络失败：显式读取区分安全存储不可用与可用空配置，不猜测凭据或写入", async () => {
    await beginRead("GET");
    await unreadableConfiguration({ loading: true });
    const operation = state.pending;
    state.pending = null;
    await cdp.send("Fetch.failRequest", { requestId: operation.requestId, errorReason: "ConnectionFailed" });
    await initialReadFailed("本机服务请求失败，请重新读取配置；不会自动测试。", ["GET"]);
    await retryInitialRead(["GET", "GET"]);
    await respond(connectionsPayload(null, { storageAvailable: false }));
    await wait(() => visible("安全存储不可用"), "成功回执明确报告安全存储不可用");
    await unreadableConfiguration({ storageUnavailable: true });
    assert.deepEqual(await operationErrors(), [], "安全存储不可用不是残留的网络错误");
    assert.equal(await visible("不会退回明文文件、数据库或浏览器 localStorage 保存 Key。"), true);
    await quiet(["GET", "GET"]);
    await retryInitialRead(["GET", "GET", "GET"]);
    await respond(connectionsPayload(null));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === '' && !(${modelInput}).disabled`), "安全存储恢复后空配置才允许编辑");
    for (const expression of [baseInput, modelInput, keyInput]) {
      assert.equal(await evaluate(cdp, `(${expression})?.value`), "");
      assert.equal(await evaluate(cdp, `(${expression})?.disabled`), false);
    }
    assert.equal(await evaluate(cdp, `(${keyInput})?.getAttribute('aria-required')`), "true", "空配置必须输入自备 Key");
    assert.equal(await evaluate(cdp, `(${buttonExpression("删除配置与 Key")}) === undefined`), true);
    assert.equal(await evaluate(cdp, `(${buttonExpression("重新读取")})?.disabled`), false);
    for (const label of ["保存配置", "测试连接"]) {
      assert.equal(await evaluate(cdp, `(${buttonExpression(label)})?.disabled`), true);
      await evaluate(cdp, `(${buttonExpression(label)}).click()`);
    }
    assert.equal(await visible("安全存储不可用"), false);
    assert.equal(await visible(saveNotice), false);
    assert.equal(await visible(deleteNotice), false);
    assert.deepEqual(await operationErrors(), []);
    await privateKeyCleared();
    assert.equal(state.csrf, 0);
    await quiet(["GET", "GET", "GET"]);
  });

  const switched = { ...latest, baseUrl: "https://synthetic-switched-provider.invalid/v1", modelId: "synthetic-switched-model" };
  function holdRead() {
    const operation = state.pending;
    assert.equal(operation?.method, "GET", "只延迟当前只读请求");
    assert.equal(typeof operation.networkId, "string", "旧请求须有可观察的浏览器网络身份");
    state.pending = null;
    return operation;
  }
  async function switchApiBase(value, methods) {
    if (value) await fill(apiBaseInput, value);
    else {
      assert.equal(await evaluate(cdp, `(() => {
        const node = ${apiBaseInput};
        if (!node || node.disabled) return false;
        node.focus(); node.select(); return true;
      })()`), true);
      await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Backspace", code: "Backspace", windowsVirtualKeyCode: 8 });
      await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Backspace", code: "Backspace", windowsVirtualKeyCode: 8 });
      await wait(() => evaluate(cdp, `(${apiBaseInput})?.value === ''`), "真实键盘清空自定义 API 基址");
    }
    await cdp.send("Input.dispatchKeyEvent", { type: "keyDown", key: "Tab", code: "Tab", windowsVirtualKeyCode: 9 });
    await cdp.send("Input.dispatchKeyEvent", { type: "keyUp", key: "Tab", code: "Tab", windowsVirtualKeyCode: 9 });
    await wait(() => state.pending?.method === "GET" && visible("正在读取模型配置"), "基址失焦生效后新组件独立读取配置");
    assert.equal(await evaluate(cdp, "JSON.parse(localStorage.getItem('career-sim.desktop.settings')).apiBaseUrl"), value);
    await unreadableConfiguration({ loading: true });
    await quiet(methods);
  }
  async function switchedConfiguration({ model = switched.modelId, key = "", apiBase = `${origin}/api/v1` } = {}) {
    assert.equal(await evaluate(cdp, `(${modelInput})?.value`), model, "只保留新读取配置或新组件中的草稿");
    assert.equal(await evaluate(cdp, `(${baseInput})?.value`), switched.baseUrl);
    for (const expression of [baseInput, modelInput, keyInput]) {
      assert.equal(await evaluate(cdp, `(${expression})?.disabled`), false, "旧回执不能改变当前表单可用性");
    }
    assert.equal(await evaluate(cdp, `(${keyInput})?.value`), key, "旧回执不能恢复旧 Key 或清空新 Key 草稿");
    assert.equal(await evaluate(cdp, `(${keyInput})?.type`), "password");
    assert.equal(await evaluate(cdp, `(${keyInput})?.getAttribute('aria-required')`), null);
    assert.equal(await evaluate(cdp, `(${apiBaseInput})?.value`), apiBase);
    const dirty = model !== switched.modelId || key !== "";
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.disabled`), !dirty);
    assert.equal(await evaluate(cdp, `(${buttonExpression("测试连接")})?.disabled`), dirty);
    assert.equal(await evaluate(cdp, `(${buttonExpression("删除配置与 Key")})?.disabled`), false);
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]') === null"), true);
    for (const text of [saveNotice, deleteNotice, "安全存储不可用", "正在读取模型配置", "连接可用"]) {
      assert.equal(await visible(text), false, "不展示旧回执状态或虚假完成信息");
    }
    assert.deepEqual(await operationErrors(), []);
    assert.equal(await evaluate(cdp, `(() => {
      const persisted = [document.body.innerText, ...Object.values(localStorage), ...Object.values(sessionStorage)];
      return persisted.some(value => value.includes(${JSON.stringify(syntheticKey)}));
    })()`), false, "基址切换不能持久化或回显合成 Key");
    assert.equal(state.csrf, 0, "切换与延迟读取均不得初始化写操作凭据");
  }
  async function finishOldRead(operation, body, methods, code = 200) {
    await fulfill(operation.requestId, body, code);
    await wait(() => completedRequests.has(operation.networkId), "旧响应在真实浏览器网络栈完成");
    await quiet(methods);
  }

  scenario("read", "同源基址切换：新读取先完成，旧首次读取成功不能覆盖新配置或 Key 草稿", async () => {
    await beginRead("GET");
    const oldRead = holdRead();
    await switchApiBase(`${origin}/api/v1`, ["GET", "GET"]);
    await respond(connectionsPayload(switched));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(switched.modelId)} && !(${modelInput}).disabled`), "新基址配置先完成读取");
    await privateKeyCleared();
    await fill(modelInput, "synthetic-after-switch-draft");
    await fill(keyInput, syntheticKey);
    const draft = { model: "synthetic-after-switch-draft", key: syntheticKey };
    await switchedConfiguration(draft);
    await finishOldRead(oldRead, connectionsPayload({ ...initial, testStatus: "connected" }), ["GET", "GET"]);
    await switchedConfiguration(draft);
  });
  scenario("read", "同源基址往返切换：清除旧 Key 草稿，旧读取 503 不污染已恢复的新表单", async () => {
    await beginRead("GET");
    await respond(connectionsPayload(initial));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(initial.modelId)} && !(${modelInput}).disabled`), "旧组件配置可编辑");
    await fill(modelInput, "synthetic-before-switch-draft");
    await fill(keyInput, syntheticKey);
    await switchApiBase(`${origin}/api/v1`, ["GET", "GET"]);
    const oldRead = holdRead();
    await switchApiBase("", ["GET", "GET", "GET"]);
    await respond(connectionsPayload(switched));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(switched.modelId)} && !(${modelInput}).disabled`), "返回默认同源基址后重新读取而非复用旧草稿");
    await switchedConfiguration({ apiBase: "" });
    await privateKeyCleared();
    await finishOldRead(oldRead, {
      code: "SERVICE_UNAVAILABLE", message: "合成旧基址读取失败，不应污染当前配置。", requestId: "synthetic-obsolete-read", retryable: true,
    }, ["GET", "GET", "GET"], 503);
    await switchedConfiguration({ apiBase: "" });
    await privateKeyCleared();
  });

  async function logoutToWelcome(nextAccount) {
    const timeOrigin = await evaluate(cdp, "performance.timeOrigin");
    state.identity = { phase: "account", operations: [], csrfPhases: new Set(), ...(nextAccount ? { nextAccount } : {}) };
    await click("退出登录");
    await wait(async () =>
      await evaluate(cdp, "location.pathname.replace(/\\/$/, '') === '/welcome'") &&
      await visible("以访客身份开始"), "生产退出路径到达欢迎页");
    assert.equal(state.identity.phase, "anonymous");
    return timeOrigin;
  }
  async function enterGuestAccount() {
    await click("以访客身份开始");
    await wait(async () =>
      await evaluate(cdp, "location.pathname.replace(/\\/$/, '') === '/catalog'") &&
      state.identity.operations.includes("GET /scenarios"), "真实创建访客并进入任务库");
    await click("账号与模式", "[...document.querySelectorAll('a[href=\"/account\"], a[href=\"/account/\"]')].find(node => node.getClientRects().length > 0)");
    await wait(async () =>
      await evaluate(cdp, "location.pathname.replace(/\\/$/, '') === '/account'") &&
      await visible(guestPrincipal.handle) && await visible("正式账号可管理模型连接"), "通过生产导航回到访客账号页");
  }
  async function guestConfiguration(timeOrigin, { byokCsrf = 0, staleError = "合成旧账号读取失败，不应影响访客。" } = {}) {
    assert.equal(await evaluate(cdp, "performance.timeOrigin"), timeOrigin, "身份切换必须使用同一文档中的生产客户端导航，不以整页重载掩盖竞态");
    assert.equal(state.identity.phase, "guest");
    assert.deepEqual(state.identity.operations, [
      ...(byokCsrf === 0 ? ["GET /auth/csrf"] : []),
      "POST /auth/logout", "GET /auth/csrf", "POST /auth/guest",
      "GET /me", "GET /scenarios", "GET /me",
    ], "只允许显式身份操作与必要读取；退出可复用账号已缓存的 CSRF，创建访客必须重新初始化");
    assert.deepEqual([...state.identity.csrfPhases], byokCsrf === 0 ? ["account", "anonymous"] : ["anonymous"]);
    assert.equal(await visible(guestPrincipal.handle), true);
    assert.equal(await visible("访客不保存 Key。登录正式账号后，可配置自己的 OpenAI 兼容服务。"), true);
    for (const expression of [baseInput, modelInput, keyInput]) {
      assert.equal(await evaluate(cdp, `(${expression}) == null`), true, "访客不渲染模型、地址或 Key 表单");
    }
    for (const label of ["保存配置", "测试连接", "重新读取", "删除配置与 Key"]) {
      assert.equal(await evaluate(cdp, `(${buttonExpression(label)}) === undefined`), true, "访客无 BYOK 读写或测试入口");
    }
    for (const text of [initial.baseUrl, initial.modelId, staleError, saveNotice, deleteNotice, "连接可用", "正在读取模型配置"]) {
      assert.equal(await visible(text), false, "旧账号响应不能出现在访客界面或显示假成功");
    }
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]') === null"), true);
    assert.deepEqual(await operationErrors(), []);
    assert.equal(state.csrf, byokCsrf, "只允许本场景显式 BYOK 写入前的 CSRF 初始化，身份切换不额外初始化");
    assert.equal(await evaluate(cdp, `(() => {
      const persisted = [...Object.values(localStorage), ...Object.values(sessionStorage)];
      return persisted.some(value => [${JSON.stringify(initial.baseUrl)}, ${JSON.stringify(initial.modelId)}, ${JSON.stringify(syntheticKey)}].some(secret => value.includes(secret)));
    })()`), false, "旧模型配置及 Key 不进入浏览器持久化存储");
  }

  for (const responseCode of [200, 503]) {
    scenario("read", `账号退出后创建访客：旧配置读取迟到 ${responseCode} 不泄露账号配置或污染访客界面`, async () => {
      await beginRead("GET");
      const oldRead = holdRead();
      const timeOrigin = await logoutToWelcome();
      await enterGuestAccount();
      await quiet(["GET"]);
      await guestConfiguration(timeOrigin);
      const body = responseCode === 200
        ? connectionsPayload({ ...initial, testStatus: "connected" })
        : { code: "SERVICE_UNAVAILABLE", message: "合成旧账号读取失败，不应影响访客。", requestId: "synthetic-obsolete-account-read", retryable: true };
      await finishOldRead(oldRead, body, ["GET"], responseCode);
      await guestConfiguration(timeOrigin);
    });
  }

  for (const { method, outcome } of [
    { method: "GET", outcome: 200 },
    { method: "GET", outcome: 503 },
    { method: "GET", outcome: 401 },
    { method: "GET", outcome: "network-error" },
    { method: "PUT", outcome: 200 },
    { method: "PUT", outcome: 503 },
    { method: "PUT", outcome: 401 },
    { method: "PUT", outcome: 403 },
    { method: "PUT", outcome: 412 },
    { method: "PUT", outcome: "network-error" },
    { method: "DELETE", outcome: 204 },
    { method: "DELETE", outcome: 503 },
    { method: "DELETE", outcome: 401 },
    { method: "DELETE", outcome: 403 },
    { method: "DELETE", outcome: 412 },
    { method: "DELETE", outcome: "network-error" },
  ]) {
    const networkFailure = outcome === "network-error";
    const label = networkFailure ? "传输失败" : `迟到 ${outcome}${outcome === 403 ? " CSRF_TOKEN_INVALID" : ""}`;
    const saving = method === "PUT";
    const deleting = method === "DELETE";
    const writing = saving || deleting;
    const byokCsrf = writing ? 1 : 0;
    const methods = writing ? ["GET", method, "GET"] : ["GET", "GET"];
    scenario("account", `账号 A 退出并登录正式账号 B：旧配置${saving ? "保存 PUT" : deleting ? "删除 DELETE" : "读取"}${label} 不覆盖 B 的配置或 Key 草稿`, async () => {
      const staleError = networkFailure
        ? "本机服务请求失败，请重新读取配置；不会自动测试。"
        : outcome === 401
          ? saving ? "合成旧正式账号 A 保存认证失效，不应影响 B。" : deleting ? "合成旧正式账号 A 删除认证失效，不应影响 B。" : "合成旧正式账号 A 读取认证失效，不应影响 B。"
          : outcome === 403
            ? deleting ? "合成旧正式账号 A 删除 CSRF 失效，不应影响 B。" : "合成旧正式账号 A 保存 CSRF 失效，不应影响 B。"
            : outcome === 412
              ? deleting ? "合成旧正式账号 A 删除版本冲突，不应影响 B。" : "合成旧正式账号 A 保存版本冲突，不应影响 B。"
              : saving
                ? "合成旧正式账号 A 保存失败，不应影响 B。"
                : deleting
                  ? "合成旧正式账号 A 删除失败，不应影响 B。"
                  : "合成旧正式账号 A 读取失败，不应影响 B。";
      let oldOperation;
      if (saving) {
        await begin();
        await startSave();
        oldOperation = state.pending;
        assert.equal(oldOperation?.method, "PUT");
        assert.equal(typeof oldOperation.networkId, "string", "旧保存须有可观察的浏览器网络身份");
        state.pending = null; // 仅移出当前请求槽位；原 PUT 仍在 Fetch 边界保持在途。
      } else if (deleting) {
        await begin("DELETE");
        await fill(keyInput, syntheticKey);
        await openDelete();
        await quiet(["GET"]);
        assert.equal(state.csrf, 0, "打开删除确认不会初始化写操作凭据或提交 Key 草稿");
        await confirmDelete(initial.revision, ["GET", "DELETE"]);
        oldOperation = state.pending;
        assert.equal(oldOperation?.method, "DELETE");
        assert.equal(typeof oldOperation.networkId, "string", "旧删除须有可观察的浏览器网络身份");
        assert.equal(state.csrf, 1, "显式删除已初始化账号 CSRF，退出应复用该缓存");
        assert.equal(await evaluate(cdp, `(${keyInput})?.value`), syntheticKey, "删除在途的旧 Key 草稿须在退出时移除，不能由旧回执清除 B 的新草稿");
        state.pending = null; // 仅移出当前请求槽位；原 DELETE 保持在途，让 B 独立读取。
      } else {
        await beginRead("GET");
        oldOperation = holdRead();
      }
      const timeOrigin = await logoutToWelcome(secondAccount);
      async function noOldAccount() {
        assert.equal(await evaluate(cdp, "performance.timeOrigin"), timeOrigin, "正式账号切换必须走同文档生产导航，不能重载清除旧请求");
        assert.equal(await evaluate(cdp, `(() => {
          const exposed = [document.documentElement.outerHTML, location.href,
            ...[...document.querySelectorAll('input, textarea')].map(node => node.value),
            ...Object.values(localStorage), ...Object.values(sessionStorage)];
          return exposed.some(value => ${JSON.stringify(["synthetic-browser-byok", initial.baseUrl, initial.modelId, "synthetic-requested-model", syntheticKey, staleError, saveNotice, deleteNotice, "模型配置已保存，未发起模型调用", "模型配置与 Key 已删除", "连接可用"])}.some(secret => value.includes(secret)));
        })()`), false, "欢迎页、登录页及新账号页的隐藏 DOM、表单值、URL 和存储不残留 A 的配置、提交模型、Key、旧错误、连接状态或成功播报");
        assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]') === null"), true);
        assert.deepEqual(await operationErrors(), []);
      }
      await noOldAccount();
      for (const expression of [baseInput, modelInput, keyInput]) {
        assert.equal(await evaluate(cdp, `(${expression}) == null`), true, "退出必须卸载 A 的 BYOK 表单");
      }
      await quiet(methods.slice(0, -1));
      await noOldAccount();
      await click("登录", "[...document.querySelectorAll('a[href=\"/login\"], a[href=\"/login/\"]')].find(node => node.getClientRects().length > 0)");
      await wait(() => evaluate(cdp, "location.pathname.replace(/\\/$/, '') === '/login' && document.querySelector('#login-handle') !== null"), "欢迎页生产链接进入登录表单");
      await noOldAccount();
      await fill("document.querySelector('#login-handle')", secondAccount.handle);
      await fill("document.querySelector('#login-password')", secondPassword);
      await click("登录");
      await wait(async () =>
        await evaluate(cdp, "location.pathname.replace(/\\/$/, '') === '/catalog'") &&
        state.identity.operations.includes("GET /scenarios"), "真实登录合成正式账号 B 并进入任务库");
      await noOldAccount();
      await click("账号与模式", "[...document.querySelectorAll('a[href=\"/account\"], a[href=\"/account/\"]')].find(node => node.getClientRects().length > 0)");
      await wait(async () =>
        await evaluate(cdp, "location.pathname.replace(/\\/$/, '') === '/account'") &&
        await visible(secondAccount.handle) && state.pending?.method === "GET" &&
        await visible("正在读取模型配置"), "B 的生产账号页重挂载并独立读取配置");
      await unreadableConfiguration({ loading: true, byokCsrf });
      await quiet(methods);
      await noOldAccount();
      const secondRead = state.pending;
      assert.equal(typeof secondRead.networkId, "string", "B 的读取也必须具有可观察的浏览器网络身份");
      assert.notEqual(secondRead.requestId, oldOperation.requestId, "B 不能复用 A 的 Fetch 请求");
      assert.notEqual(secondRead.networkId, oldOperation.networkId, "两个账号请求具有独立网络身份");
      await respond(connectionsPayload(secondConnection));
      await wait(() => completedRequests.has(secondRead.networkId), "B 的独立响应在真实浏览器网络栈完成");
      await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(secondConnection.modelId)} && !(${modelInput}).disabled`), "B 的独立配置先成功加载");
      await privateKeyCleared();
      const draftModel = "synthetic-second-account-unsaved-model";
      await fill(modelInput, draftModel);
      await fill(keyInput, secondKey);
      async function secondAccountConfiguration() {
        await noOldAccount();
        assert.equal(state.identity.phase, "second-account");
        assert.deepEqual(state.identity.operations, [
          ...(writing ? [] : ["GET /auth/csrf"]),
          "POST /auth/logout", "GET /auth/csrf", "POST /auth/login",
          "GET /me", "GET /scenarios", "GET /me", "GET /me/model-connections",
        ], "只发生真实退出、B 登录及必要读取；退出可复用 A 显式写入时的 CSRF，不额外认证、重读、写入或测试");
        assert.deepEqual([...state.identity.csrfPhases], writing ? ["anonymous"] : ["account", "anonymous"], "登录 B 必须初始化退出后的匿名 CSRF，不复用 A 的 token");
        assert.equal(state.csrf, byokCsrf, "只允许 A 已明确提交的写操作初始化 BYOK CSRF，B 不发生写入");
        assert.equal(await visible(secondAccount.handle), true);
        assert.equal(await visible("多槽位自备 Key 配置"), true);
        assert.equal(await visible("正式账号可管理模型连接"), false);
        assert.equal(await evaluate(cdp, `(${baseInput})?.value`), secondConnection.baseUrl);
        assert.equal(await evaluate(cdp, `(${modelInput})?.value`), draftModel);
        assert.equal(await evaluate(cdp, `(${keyInput})?.value`), secondKey, "旧 A 回执不能清除或替换 B 的内存 Key 草稿");
        assert.equal(await evaluate(cdp, `(${keyInput})?.type`), "password");
        assert.equal(await evaluate(cdp, `(${keyInput})?.getAttribute('aria-required')`), null);
        assert.equal(await evaluate(cdp, `(${apiBaseInput})?.value`), "", "账号切换不改变默认同源后端设置");
        for (const expression of [baseInput, modelInput, keyInput]) {
          assert.equal(await evaluate(cdp, `(${expression})?.disabled`), false, "旧 finally 不改变 B 的编辑状态");
        }
        for (const [label, disabled] of [["保存配置", false], ["测试连接", true], ["重新读取", false], ["删除配置与 Key", false]]) {
          assert.equal(await evaluate(cdp, `(${buttonExpression(label)})?.disabled`), disabled);
        }
        assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.getAttribute('aria-busy')`), null);
        assert.equal(await visible("有未保存的更改；保存后才能测试。"), true);
        for (const text of ["正在读取模型配置", "安全存储不可用"]) assert.equal(await visible(text), false);
        assert.equal(await evaluate(cdp, `(() => {
          const stored = [...Object.values(localStorage), ...Object.values(sessionStorage)];
          return stored.some(value => ${JSON.stringify([secondConnection.baseUrl, secondConnection.modelId, draftModel, secondKey, secondPassword])}.some(secret => value.includes(secret)));
        })()`), false, "B 的配置、草稿、Key 及合成登录口令不进入浏览器持久化存储");
        assert.equal(await evaluate(cdp, `(() => {
          const exposed = [document.documentElement.outerHTML, location.href,
            ...[...document.querySelectorAll('input, textarea')].map(node => node.value)];
          return exposed.some(value => value.includes(${JSON.stringify(secondPassword)}));
        })()`), false, "离开登录页后不残留合成口令表单");
      }
      await quiet(methods);
      await secondAccountConfiguration();
      assert.equal(state.operations[writing ? 1 : 0], oldOperation, `全程保留 A 的原 ${method}，不用重发或替代请求伪造迟到`);
      assert.equal(state.operations[writing ? 2 : 1], secondRead);
      assert.equal(state.pending, null);
      assert.equal(completedRequests.has(oldOperation.networkId), false, "B 的配置及草稿稳定后才释放 A 的旧请求终态");
      assert.equal(failedRequests.has(oldOperation.networkId), false, "不能以导航取消或预先失败掩盖旧请求终态");
      if (networkFailure) {
        await cdp.send("Fetch.failRequest", { requestId: oldOperation.requestId, errorReason: "ConnectionFailed" });
        await wait(() => failedRequests.has(oldOperation.networkId), `A 的原 ${method} 在真实浏览器网络栈报告传输失败`);
        assert.equal(failedRequests.get(oldOperation.networkId).errorText, "net::ERR_CONNECTION_FAILED");
        assert.notEqual(failedRequests.get(oldOperation.networkId).canceled, true, "合成传输失败而非导航取消请求");
        assert.equal(completedRequests.has(oldOperation.networkId), false, "传输失败不能用 HTTP 响应完成事件代替");
        await quiet(methods);
      } else {
        const body = outcome === 204 ? undefined
          : saving && outcome === 200
            ? { ...initial, modelId: "synthetic-requested-model", revision: 4 }
            : outcome === 200
              ? connectionsPayload({ ...initial, testStatus: "connected" })
              : outcome === 401
                ? { code: "UNAUTHENTICATED", message: staleError, requestId: `synthetic-obsolete-formal-account-${saving ? "save" : deleting ? "delete" : "read"}-unauthenticated`, retryable: false }
                : outcome === 403
                  ? { code: "CSRF_TOKEN_INVALID", message: staleError, requestId: `synthetic-obsolete-formal-account-${deleting ? "delete" : "save"}-csrf-invalid`, retryable: false }
                  : outcome === 412
                    ? { code: "STALE_REVISION", message: staleError, requestId: `synthetic-obsolete-formal-account-${deleting ? "delete" : "save"}-conflict`, retryable: false }
                    : { code: "SERVICE_UNAVAILABLE", message: staleError, requestId: `synthetic-obsolete-formal-account-${saving ? "save" : deleting ? "delete" : "read"}`, retryable: true };
        // 仅合成旧回执；客户端隔离不证明 A 的服务端保存或删除已取消、回滚或完成。
        await fulfill(oldOperation.requestId, body, outcome);
        await wait(() => completedRequests.has(oldOperation.networkId), `A 的原 ${method} 响应在真实浏览器网络栈完成`);
        await quiet(methods);
        assert.equal(failedRequests.has(oldOperation.networkId), false);
      }
      await secondAccountConfiguration();
    });
  }

  scenario("read", "账号退出后创建访客：未保存的地址、模型及 Key 草稿不残留或自动提交", async () => {
    await beginRead("GET");
    await respond(connectionsPayload(initial));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(initial.modelId)} && !(${modelInput}).disabled`), "已有配置读取完成后才输入草稿");
    const draftBase = "https://synthetic-unsaved-provider.invalid/v1";
    const draftModel = "synthetic-unsaved-account-model";
    await fill(baseInput, draftBase);
    await fill(modelInput, draftModel);
    await fill(keyInput, syntheticKey);
    assert.equal(await evaluate(cdp, `(${keyInput})?.type`), "password");
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.disabled`), false, "草稿完整但没有点击保存");
    assert.equal(await evaluate(cdp, `(${buttonExpression("测试连接")})?.disabled`), true, "未保存草稿不可测试");
    assert.equal(await visible("有未保存的更改；保存后才能测试。"), true);
    assert.equal(await evaluate(cdp, `(() => {
      const persisted = [...Object.values(localStorage), ...Object.values(sessionStorage)];
      return persisted.some(value => ${JSON.stringify([initial.baseUrl, initial.modelId, draftBase, draftModel, syntheticKey])}.some(secret => value.includes(secret)));
    })()`), false, "退出前草稿也不能进入浏览器持久化存储");
    await quiet(["GET"]);

    async function noAccountDrafts(timeOrigin) {
      assert.equal(await evaluate(cdp, "performance.timeOrigin"), timeOrigin, "清除检查不能靠重载页面重置内存");
      assert.equal(await evaluate(cdp, `(() => {
        const exposed = [document.documentElement.outerHTML, location.href,
          ...[...document.querySelectorAll('input, textarea')].map(node => node.value),
          ...Object.values(localStorage), ...Object.values(sessionStorage)];
        return exposed.some(value => ${JSON.stringify([initial.baseUrl, initial.modelId, draftBase, draftModel, syntheticKey])}.some(secret => value.includes(secret)));
      })()`), false, "退出后的页面 DOM、表单值、URL 和浏览器存储不得残留旧配置或草稿");
      for (const expression of [baseInput, modelInput, keyInput]) {
        assert.equal(await evaluate(cdp, `(${expression}) == null`), true, "旧 BYOK 表单必须从当前文档移除");
      }
      assert.equal(await visible("有未保存的更改；保存后才能测试。"), false);
    }
    const timeOrigin = await logoutToWelcome();
    await noAccountDrafts(timeOrigin);
    await quiet(["GET"]);
    await noAccountDrafts(timeOrigin);
    await enterGuestAccount();
    await guestConfiguration(timeOrigin);
    await noAccountDrafts(timeOrigin);
    await quiet(["GET"]);
    await guestConfiguration(timeOrigin);
    await noAccountDrafts(timeOrigin);
  });

  for (const outcome of [200, 503, 412, "network-error"]) {
    const networkFailure = outcome === "network-error";
    const label = networkFailure ? "传输失败" : `旧响应 ${outcome}${outcome === 412 ? " STALE_REVISION" : ""}`;
    scenario("save", `保存 PUT 在途时退出并创建访客：${label} 不恢复账号配置、Key 或污染访客状态`, async () => {
      await begin();
      await startSave();
      const oldSave = state.pending;
      const staleError = networkFailure
        ? "本机服务请求失败，请重新读取配置；不会自动测试。"
        : outcome === 412
          ? "合成旧账号配置版本冲突，不应影响访客。"
          : "合成旧账号保存暂不可用，不应影响访客。";
      assert.equal(oldSave?.method, "PUT");
      assert.equal(typeof oldSave.networkId, "string", "旧保存须有可观察的浏览器网络身份");
      assert.equal(state.csrf, 1, "显式保存已初始化账号 CSRF，退出应复用缓存而非修改生产客户端");
      const timeOrigin = await logoutToWelcome();
      async function noAccountSave() {
        assert.equal(await evaluate(cdp, "performance.timeOrigin"), timeOrigin, "不能靠整页重载掩盖旧保存完成");
        assert.equal(await evaluate(cdp, `(() => {
          const exposed = [document.documentElement.outerHTML, location.href,
            ...[...document.querySelectorAll('input, textarea')].map(node => node.value),
            ...Object.values(localStorage), ...Object.values(sessionStorage)];
          return exposed.some(value => ${JSON.stringify([initial.baseUrl, initial.modelId, "synthetic-requested-model", syntheticKey, staleError, saveNotice, "模型配置已保存，未发起模型调用"])}.some(secret => value.includes(secret)));
        })()`), false, "旧配置、提交内容、Key、错误、成功提示及 aria-live 播报不能进入切换后的 DOM、表单、URL 或存储");
        for (const expression of [baseInput, modelInput, keyInput]) {
          assert.equal(await evaluate(cdp, `(${expression}) == null`), true, "保存仍在途也必须移除旧 BYOK 表单");
        }
        assert.equal(await visible("有未保存的更改；保存后才能测试。"), false);
        assert.deepEqual(await operationErrors(), [], "欢迎页和访客页均不呈现旧保存错误");
      }
      await noAccountSave();
      await quiet(["GET", "PUT"]);
      await noAccountSave();
      await enterGuestAccount();
      await quiet(["GET", "PUT"]);
      await guestConfiguration(timeOrigin, { byokCsrf: 1, staleError });
      await noAccountSave();
      assert.equal(state.pending, oldSave, "真实退出及访客导航期间保留原 PUT，不能用重发替代旧响应");
      assert.equal(completedRequests.has(oldSave.networkId), false, "先确认访客界面，再允许旧保存完成");
      assert.equal(failedRequests.has(oldSave.networkId), false, "身份导航不能预先取消或使原 PUT 失败");
      // 仅合成旧保存回执或传输失败；客户端忽略结果不代表服务端写入已取消或回滚。
      if (networkFailure) {
        state.pending = null;
        await cdp.send("Fetch.failRequest", { requestId: oldSave.requestId, errorReason: "ConnectionFailed" });
        await wait(() => failedRequests.has(oldSave.networkId), "原 PUT 在真实浏览器网络栈报告传输失败");
        assert.equal(failedRequests.get(oldSave.networkId).errorText, "net::ERR_CONNECTION_FAILED");
        assert.notEqual(failedRequests.get(oldSave.networkId).canceled, true, "合成传输失败而非导航取消请求");
        assert.equal(completedRequests.has(oldSave.networkId), false, "传输失败不能用 HTTP 响应完成事件代替");
      } else {
        const body = outcome === 200
          ? { ...initial, modelId: "synthetic-requested-model", revision: 4 }
          : outcome === 412
            ? { code: "STALE_REVISION", message: staleError, requestId: "synthetic-obsolete-account-save-conflict", retryable: false }
            : { code: "SERVICE_UNAVAILABLE", message: staleError, requestId: "synthetic-obsolete-account-save", retryable: true };
        await respond(body, outcome);
        await wait(() => completedRequests.has(oldSave.networkId), "旧保存响应在真实浏览器网络栈完成");
      }
      await quiet(["GET", "PUT"]);
      await guestConfiguration(timeOrigin, { byokCsrf: 1, staleError });
      await noAccountSave();
    });
  }

  scenario("save", "412 配置冲突：不自动覆盖，重新读取后下一次保存使用最新 revision 且不重发 Key", async () => {
    await begin();
    await startSave();
    await respond({ code: "STALE_REVISION", message: "合成配置已更新，请重新读取。", requestId: "synthetic-byok-conflict", retryable: false }, 412);
    await failed("合成配置已更新，请重新读取。");
    await reload(connectionsPayload(latest).connection);
    await fill(modelInput, "synthetic-explicit-retry-model");
    await click("保存配置");
    await wait(() => state.pending?.method === "PUT", "恢复后再次明确点击才保存");
    assert.deepEqual(state.pending.body, {
      protocol: "chat_completions", baseUrl: latest.baseUrl, modelId: "synthetic-explicit-retry-model", revision: 7,
    }, "使用重新读取的 revision；不复用失败时清空的 Key");
    const writes = state.operations.filter(({ method }) => method === "PUT");
    assert.notEqual(writes[0].headers["idempotency-key"], writes[1].headers["idempotency-key"], "新内容的显式保存使用新幂等键");
    await blocked(true);
    await respond({ ...latest, modelId: "synthetic-explicit-retry-model", revision: 8 });
    await wait(() => visible(saveNotice), "仅收到成功回执才显示已保存");
    assert.deepEqual(await operationErrors(), []);
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.disabled`), true);
    assert.equal(await evaluate(cdp, `(${buttonExpression("测试连接")})?.disabled`), false);
    await privateKeyCleared();
    assert.equal(state.csrf, 1);
    await quiet(["GET", "PUT", "GET", "PUT"]);
  });
  scenario("save", "保存网络失败：不猜测提交结果，显式读取已提交的最新配置而不重复写入或测试", async () => {
    await begin();
    await startSave();
    const operation = state.pending;
    state.pending = null;
    await cdp.send("Fetch.failRequest", { requestId: operation.requestId, errorReason: "ConnectionFailed" });
    await failed("本机服务请求失败，请重新读取配置；不会自动测试。");
    // 合成“服务端已提交但回执丢失”；不声称测试了真实后端事务或系统凭据。
    await reload(connectionsPayload({ ...initial, modelId: "synthetic-requested-model", revision: 4 }).connection);
    assert.equal(state.csrf, 1);
    await quiet(["GET", "PUT", "GET"]);
  });
  async function openDelete() {
    await click("删除配置与 Key");
    await wait(() => evaluate(cdp, "document.querySelector('[role=dialog] [data-cancel-byok]') === document.activeElement"), "危险删除确认默认聚焦取消");
    assert.equal(await visible("删除模型配置与 Key"), true);
    assert.equal(await visible("不会撤回供应商已经接收的数据"), true);
  }
  async function confirmDelete(revision, methods) {
    await click("确认删除");
    await wait(() => state.pending?.method === "DELETE", "再次明确确认才删除配置");
    assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]') === null"), true, "提交后关闭确认框");
    assert.equal(state.pending.headers["if-match"], `"${revision}"`, "删除使用当前已读取的 revision");
    assert.equal(state.pending.body, undefined);
    assert.equal(await visible(deleteNotice), false, "未收到成功回执不能声称已删除");
    await blocked();
    await quiet(methods);
  }
  async function deleteFailed(message) {
    await wait(async () => (await operationErrors()).some((text) => text.includes(message)), "删除错误真实呈现");
    await wait(() => evaluate(cdp, `(${buttonExpression("重新读取")})?.disabled === false`), "删除失败释放显式读取入口");
    assert.equal(await visible(deleteNotice), false, "删除失败或结果未知不能报成功");
    assert.equal(await evaluate(cdp, `(${modelInput})?.value`), initial.modelId, "结果未知时不猜测配置已删除");
    assert.equal(await evaluate(cdp, `(${buttonExpression("删除配置与 Key")})?.disabled`), false);
    await privateKeyCleared();
    await quiet(["GET", "DELETE"]);
  }
  async function readAfterDelete(methods) {
    await click("重新读取");
    await wait(() => state.pending?.method === "GET" && visible("正在读取模型配置"), "删除失败后明确重新读取");
    assert.deepEqual(await operationErrors(), [], "显式读取清除旧错误");
    await blocked();
    await privateKeyCleared();
    await quiet(methods);
  }
  async function emptyConfiguration(methods, deleted) {
    await wait(() => evaluate(cdp, `(${modelInput})?.value === '' && !(${modelInput}).disabled`), "空配置回执恢复可编辑表单");
    assert.equal(await evaluate(cdp, `(${baseInput})?.value`), "");
    assert.equal(await evaluate(cdp, `(${keyInput})?.getAttribute('aria-required')`), "true", "空配置恢复 Key 必填语义");
    assert.equal(await evaluate(cdp, `(${buttonExpression("删除配置与 Key")}) === undefined`), true, "不再展示旧配置删除入口");
    assert.equal(await evaluate(cdp, `(${buttonExpression("测试连接")})?.disabled`), true);
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.disabled`), true);
    assert.equal(await visible(deleteNotice), deleted, "只读结果为空不能冒充删除成功回执");
    assert.equal(await visible(saveNotice), false);
    assert.deepEqual(await operationErrors(), []);
    await privateKeyCleared();
    assert.equal(state.csrf, 1);
    await quiet(methods);
  }

  for (const outcome of [204, 503, 412, "network-error"]) {
    const networkFailure = outcome === "network-error";
    const label = networkFailure ? "传输失败" : `旧响应 ${outcome}${outcome === 412 ? " STALE_REVISION" : ""}`;
    scenario("delete", `删除 DELETE 在途时退出并创建访客：${label} 不恢复账号配置、Key、错误或播报删除成功`, async () => {
      await begin("DELETE");
      await fill(keyInput, syntheticKey);
      await openDelete();
      await quiet(["GET"]);
      assert.equal(state.csrf, 0, "打开删除确认不会初始化写操作凭据或提交 Key 草稿");
      await confirmDelete(3, ["GET", "DELETE"]);
      const oldDelete = state.pending;
      const staleError = networkFailure
        ? "本机服务请求失败，请重新读取配置；不会自动测试。"
        : outcome === 412
          ? "合成旧账号删除版本冲突，不应影响访客。"
          : "合成旧账号删除暂不可用，不应影响访客。";
      assert.equal(oldDelete?.method, "DELETE");
      assert.equal(typeof oldDelete.networkId, "string", "旧删除须有可观察的浏览器网络身份");
      assert.equal(state.csrf, 1, "显式删除已初始化账号 CSRF，退出应复用该缓存");
      assert.equal(await evaluate(cdp, `(${keyInput})?.value`), syntheticKey, "删除在途时保留的合成 Key 草稿必须在身份切换时移除");
      const timeOrigin = await logoutToWelcome();
      async function noAccountDelete() {
        assert.equal(await evaluate(cdp, "performance.timeOrigin"), timeOrigin, "不能靠整页重载掩盖旧删除完成");
        assert.equal(await evaluate(cdp, `(() => {
          const exposed = [document.documentElement.outerHTML, location.href,
            ...[...document.querySelectorAll('input, textarea')].map(node => node.value),
            ...Object.values(localStorage), ...Object.values(sessionStorage)];
          return exposed.some(value => ${JSON.stringify([initial.baseUrl, initial.modelId, syntheticKey, staleError, saveNotice, deleteNotice, "模型配置已保存，未发起模型调用", "模型配置与 Key 已删除"])}.some(secret => value.includes(secret)));
        })()`), false, "旧配置、Key、错误、保存/删除成功提示及 aria-live 播报不能进入切换后的 DOM、表单、URL 或存储");
        for (const expression of [baseInput, modelInput, keyInput]) {
          assert.equal(await evaluate(cdp, `(${expression}) == null`), true, "删除仍在途也必须移除旧 BYOK 表单");
        }
        assert.equal(await evaluate(cdp, "document.querySelector('[role=dialog]') === null"), true);
        assert.equal(await visible("有未保存的更改；保存后才能测试。"), false);
        assert.deepEqual(await operationErrors(), [], "欢迎页和访客页均不呈现旧删除错误");
      }
      await noAccountDelete();
      await quiet(["GET", "DELETE"]);
      await noAccountDelete();
      await enterGuestAccount();
      await quiet(["GET", "DELETE"]);
      await guestConfiguration(timeOrigin, { byokCsrf: 1, staleError });
      await noAccountDelete();
      assert.equal(state.pending, oldDelete, "真实退出及访客导航期间保留原 DELETE，不能重发或以其他请求替代");
      assert.equal(completedRequests.has(oldDelete.networkId), false, "先确认访客界面，再允许旧删除完成");
      assert.equal(failedRequests.has(oldDelete.networkId), false, "身份导航不能预先取消或使原 DELETE 失败");
      // 仅合成旧删除回执或传输失败；客户端忽略结果不证明真实服务端或系统凭据的删除状态。
      if (networkFailure) {
        state.pending = null;
        await cdp.send("Fetch.failRequest", { requestId: oldDelete.requestId, errorReason: "ConnectionFailed" });
        await wait(() => failedRequests.has(oldDelete.networkId), "原 DELETE 在真实浏览器网络栈报告传输失败");
        assert.equal(failedRequests.get(oldDelete.networkId).errorText, "net::ERR_CONNECTION_FAILED");
        assert.notEqual(failedRequests.get(oldDelete.networkId).canceled, true, "合成传输失败而非导航取消请求");
        assert.equal(completedRequests.has(oldDelete.networkId), false, "传输失败不能用 HTTP 响应完成事件代替");
      } else {
        const body = outcome === 204 ? undefined
          : outcome === 412
            ? { code: "STALE_REVISION", message: staleError, requestId: "synthetic-obsolete-account-delete-conflict", retryable: false }
            : { code: "SERVICE_UNAVAILABLE", message: staleError, requestId: "synthetic-obsolete-account-delete", retryable: true };
        await respond(body, outcome);
        await wait(() => completedRequests.has(oldDelete.networkId), "旧删除响应在真实浏览器网络栈完成");
      }
      await quiet(["GET", "DELETE"]);
      await guestConfiguration(timeOrigin, { byokCsrf: 1, staleError });
      await noAccountDelete();
    });
  }

  scenario("delete", "删除冲突与读取失败：取消不发请求，显式恢复后重新确认使用最新 If-Match 与新幂等键", async () => {
    await begin("DELETE");
    await openDelete();
    await quiet(["GET"]);
    await click("取消");
    await wait(() => evaluate(cdp, `document.querySelector('[role=dialog]') === null && document.activeElement === (${buttonExpression("删除配置与 Key")})`), "取消关闭确认框并返回删除入口焦点");
    await quiet(["GET"]);
    assert.equal(state.csrf, 0, "取消不初始化写操作凭据");
    await openDelete();
    await confirmDelete(3, ["GET", "DELETE"]);
    await respond({ code: "STALE_REVISION", message: "合成删除冲突，请重新读取。", requestId: "synthetic-delete-conflict", retryable: false }, 412);
    await deleteFailed("合成删除冲突，请重新读取。");
    await readAfterDelete(["GET", "DELETE", "GET"]);
    await respond({ code: "SERVICE_UNAVAILABLE", message: "合成配置读取暂不可用。", requestId: "synthetic-read-unavailable", retryable: true }, 503);
    await wait(async () => (await operationErrors()).some((text) => text.includes("合成配置读取暂不可用。")), "读取失败单独呈现真实错误");
    await wait(() => evaluate(cdp, `(${buttonExpression("重新读取")})?.disabled === false`), "读取失败后仍可手动恢复");
    assert.equal(await evaluate(cdp, `(${modelInput})?.value`), initial.modelId, "读取失败不清空旧配置或猜测远端结果");
    assert.equal(await visible(deleteNotice), false);
    await quiet(["GET", "DELETE", "GET"]);
    await readAfterDelete(["GET", "DELETE", "GET", "GET"]);
    await respond(connectionsPayload(latest));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(latest.modelId)} && !(${modelInput}).disabled`), "恢复最新模型配置");
    assert.equal(await evaluate(cdp, `(${baseInput})?.value`), latest.baseUrl);
    assert.equal(await evaluate(cdp, `(${buttonExpression("保存配置")})?.disabled`), true);
    assert.equal(await visible(deleteNotice), false);
    assert.deepEqual(await operationErrors(), []);
    await privateKeyCleared();
    await quiet(["GET", "DELETE", "GET", "GET"]);
    await openDelete();
    await confirmDelete(7, ["GET", "DELETE", "GET", "GET", "DELETE"]);
    const deletes = state.operations.filter(({ method }) => method === "DELETE");
    assert.notEqual(deletes[0].headers["idempotency-key"], deletes[1].headers["idempotency-key"], "重新读取后明确重删使用新幂等键");
    await respond(undefined, 204);
    await wait(() => visible(deleteNotice), "只有 204 删除回执才显示删除成功");
    await emptyConfiguration(["GET", "DELETE", "GET", "GET", "DELETE"], true);
  });
  scenario("delete", "删除网络失败：不猜测已删除，显式只读空配置后恢复，不重复删除或调用模型", async () => {
    await begin("DELETE");
    await openDelete();
    await confirmDelete(3, ["GET", "DELETE"]);
    const operation = state.pending;
    state.pending = null;
    await cdp.send("Fetch.failRequest", { requestId: operation.requestId, errorReason: "ConnectionFailed" });
    await deleteFailed("本机服务请求失败，请重新读取配置；不会自动测试。");
    await readAfterDelete(["GET", "DELETE", "GET"]);
    // 仅合成“删除已提交但回执丢失”；不访问系统凭据或证明后端删除事务。
    await respond(connectionsPayload(null));
    await emptyConfiguration(["GET", "DELETE", "GET"], false);
  });

  scenario("slots", "DeepSeek 预设不自动发送，切换地址清空草稿，角色和评审单独保存", async () => {
    await begin();
    await fill(keyInput, syntheticKey);
    await click("DeepSeek Flash");
    await wait(() => evaluate(cdp, `(${modelInput})?.value === "deepseek-flash"`), "角色填入 Flash");
    assert.equal(await evaluate(cdp, `(${baseInput})?.value`), "https://api.deepseek.com");
    await privateKeyCleared();
    await quiet(["GET"]);
    await fill(keyInput, syntheticKey);
    await click("DeepSeek Pro");
    assert.equal(await evaluate(cdp, `(${keyInput})?.value === ${JSON.stringify(syntheticKey)}`), true);
    await click("DeepSeek Flash");
    await click("保存配置");
    await wait(() => state.pending?.method === "PUT", "用户保存角色配置");
    assert.equal(state.pending.path, "/me/model-connections/actor");
    const saved = { ...initial, baseUrl: "https://api.deepseek.com", modelId: "deepseek-flash",
      revision: initial.revision + 1, testStatus: "untested" };
    assert.equal(state.pending.body.baseUrl, saved.baseUrl);
    assert.equal(state.pending.body.modelId, saved.modelId);
    await respond(saved);
    await wait(() => visible(saveNotice), "角色保存完成");
    await click("Judge", tabExpression("Judge"));
    await click("DeepSeek Pro");
    await wait(() => evaluate(cdp, `Boolean(${copySelect})`), "评审只能显式选择同地址的 Key");
    assert.equal(await evaluate(cdp, `(${copySelect}).value`), "");
    await evaluate(cdp, `(() => {const s = ${copySelect};s.value='actor';s.dispatchEvent(new Event('change',{bubbles:true}));})()`);
    await click("保存配置");
    await wait(() => state.pending?.method === "PUT", "用户保存评审配置");
    assert.equal(state.pending.path, "/me/model-connections/judge");
    assert.deepEqual(state.pending.body, {
      protocol: "chat_completions", baseUrl: saved.baseUrl, modelId: "deepseek-v4-pro",
      revision: 0, copyKeyFromSlot: "actor",
    });
    await respond({ ...judgeShared, baseUrl: saved.baseUrl, modelId: "deepseek-v4-pro" });
    await wait(() => visible(saveNotice), "评审保存完成");
    await click("ASR", tabExpression("ASR"));
    await wait(() => visible("协议：OpenAI 兼容 Audio Transcriptions"), "语音独立");
    assert.equal(await visible("DeepSeek Flash"), false);
    await quiet(["GET","PUT","PUT"]);
  });

  scenario("slots", "切换至 ASR 槽位锁定 audio_transcriptions 协议并独立保存 modelId", async () => {
    await begin();
    await click("ASR", tabExpression("ASR"));
    await wait(() => visible("协议：OpenAI 兼容 Audio Transcriptions"), "切换到 ASR 槽位后锁定转写协议");
    assert.equal(await evaluate(cdp, `(${modelInput})?.value`), "");
    await fill(baseInput, asrInitial.baseUrl);
    await fill(modelInput, asrInitial.modelId);
    await fill(keyInput, syntheticKey);
    await click("保存配置");
    await wait(() => state.pending?.method === "PUT", "明确保存 ASR 槽位");
    assert.equal(state.pending.path, "/me/model-connections/asr");
    assert.deepEqual(state.pending.body, {
      protocol: "audio_transcriptions",
      baseUrl: asrInitial.baseUrl,
      modelId: asrInitial.modelId,
      revision: 0,
      apiKey: syntheticKey,
    });
    await respond(asrInitial);
    await wait(() => visible(saveNotice), "ASR 槽位保存成功");
    await privateKeyCleared();
    await click("Actor", tabExpression("Actor"));
    await wait(() => evaluate(cdp, `(${modelInput})?.value === ${JSON.stringify(initial.modelId)}`), "切换回 Actor 仍保留各自独立配置");
    await quiet(["GET", "PUT"]);
  });

  scenario("slots", "同地址槽位选择 copyKeyFromSlot 时禁用明文 Key 输入且仅提交复用字段", async () => {
    await begin();
    await click("Judge", tabExpression("Judge"));
    await wait(() => visible("独立评审 (Judge)"), "切换到 Judge 槽位");
    await fill(baseInput, initial.baseUrl);
    await fill(modelInput, judgeShared.modelId);
    await wait(() => evaluate(cdp, `Boolean(${copySelect})`), "同地址已配置 Actor 时展示 Key 复用选择器");
    await evaluate(cdp, `(() => {
      const select = ${copySelect};
      select.value = 'actor';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    await wait(() => evaluate(cdp, `(${copySelect})?.value === 'actor' && (${keyInput})?.disabled === true`), "选择复用槽位后禁用明文 Key 输入");
    await click("保存配置");
    await wait(() => state.pending?.method === "PUT", "保存复用 Key 的 Judge 槽位");
    assert.equal(state.pending.path, "/me/model-connections/judge");
    assert.deepEqual(state.pending.body, {
      protocol: "chat_completions",
      baseUrl: initial.baseUrl,
      modelId: judgeShared.modelId,
      revision: 0,
      copyKeyFromSlot: "actor",
    });
    assert.equal("apiKey" in state.pending.body, false, "copyKeyFromSlot 与 apiKey 互斥");
    await respond(judgeShared);
    await wait(() => visible(saveNotice), "Judge 槽位保存成功");
    await quiet(["GET", "PUT"]);
  });

  scenario("slots", "更改已保存槽位服务地址但未重输 Key 或复用时阻断提交", async () => {
    await begin();
    await fill(baseInput, "https://synthetic-changed-provider.invalid/v1");
    await click("保存配置");
    await wait(async () => (await operationErrors()).some((text) => text.includes("更换服务地址后必须重新输入 Key")), "客户端校验阻断改址无 Key 保存");
    await quiet(["GET"]);
  });

  scenario("slots", "规范化同地址对比：大写主机、默认端口与多斜杠仍可复用同地址槽位 Key", async () => {
    await begin();
    await click("Judge", tabExpression("Judge"));
    await wait(() => visible("独立评审 (Judge)"), "切换到 Judge 槽位");
    await fill(baseInput, "HTTPS://SYNTHETIC-PROVIDER.INVALID:443/v1//");
    await fill(modelInput, judgeShared.modelId);
    await wait(() => evaluate(cdp, `Boolean(${copySelect})`), "URL 规范化匹配后仍展示 Key 复用选择器");
    await evaluate(cdp, `(() => {
      const select = ${copySelect};
      select.value = 'actor';
      select.dispatchEvent(new Event('change', { bubbles: true }));
    })()`);
    await wait(() => evaluate(cdp, `(${copySelect})?.value === 'actor' && (${keyInput})?.disabled === true`), "选择复用槽位后禁用明文 Key 输入");
    await click("保存配置");
    await wait(() => state.pending?.method === "PUT", "保存复用 Key 的 Judge 槽位");
    assert.equal(state.pending.path, "/me/model-connections/judge");
    assert.equal(state.pending.body.copyKeyFromSlot, "actor");
    assert.equal("apiKey" in state.pending.body, false);
    await respond(judgeShared);
    await wait(() => visible(saveNotice), "Judge 槽位保存成功");
    await quiet(["GET", "PUT"]);
  });

  scenario("slots", "规范化同地址对比：仅大小写、默认端口或末尾斜杠变化时不触发改址重输 Key 校验", async () => {
    await begin();
    await fill(baseInput, "https://SYNTHETIC-PROVIDER.INVALID:443/v1//");
    await fill(modelInput, "synthetic-canonical-model");
    await click("保存配置");
    await wait(() => state.pending?.method === "PUT", "规范化等价 URL 允许直接保存 modelId 而无需重输 Key");
    assert.equal(state.pending.path, "/me/model-connections/actor");
    assert.equal(state.pending.body.modelId, "synthetic-canonical-model");
    assert.equal("apiKey" in state.pending.body, false);
    await respond({ ...initial, modelId: "synthetic-canonical-model", revision: 4 });
    await wait(() => visible(saveNotice), "规范化等价 URL 保存成功");
    await quiet(["GET", "PUT"]);
  });

  for (const [key, { count }] of Object.entries(scenarioGroups)) {
    assert.equal(scenarios[key].length, count, `${key} 组必须完整注册既有业务场景`);
  }
  for (const { name, run } of scenarios[group]) await t.test(name, run);
  assert.deepEqual(errors.map(String), []);
}

// 顶层组与组内场景均串行；90 秒只约束当前组，不由全部业务场景累计共享。
for (const [group, { label }] of Object.entries(scenarioGroups)) {
  test(`真实 Chrome / React：BYOK ${label}，不自动写入或调用模型`, { timeout: 90000, concurrency: false }, (t) => runByokGroup(t, group));
}
