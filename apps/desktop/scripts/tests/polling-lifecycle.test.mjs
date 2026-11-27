import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import { createSourceLoader } from "./load-source.mjs";
import { createHookDriver } from "./hook-driver.mjs";

const open = Object.freeze({ state: "SUBMITTED", revision: 20 });
const failed = Object.freeze({ state: "SCORE_FAILED", revision: 19 });
const ready = Object.freeze({ state: "REPORT_READY", revision: 21 });

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((success, failure) => { resolve = success; reject = failure; });
  return { promise, resolve, reject };
}

/** 只加载真实 hook/ApiError；传输全被禁止，时钟、可见性和 hook 提交由测试显式推进。 */
function setup(t, overrides = {}) {
  const driver = createHookDriver();
  const timers = new Map();
  const listeners = new Set();
  let now = 0;
  let timerId = 0;
  let visibility = "visible";
  const document = new EventTarget();
  Object.defineProperty(document, "visibilityState", { get: () => visibility });
  const add = document.addEventListener.bind(document);
  const remove = document.removeEventListener.bind(document);
  document.addEventListener = (type, listener) => {
    assert.equal(type, "visibilitychange");
    listeners.add(listener);
    add(type, listener);
  };
  document.removeEventListener = (type, listener) => {
    assert.equal(type, "visibilitychange");
    listeners.delete(listener);
    remove(type, listener);
  };
  const documentDescriptor = Object.getOwnPropertyDescriptor(globalThis, "document");
  Object.defineProperty(globalThis, "document", { configurable: true, value: document });
  t.mock.method(globalThis, "setTimeout", (callback, delay = 0) => {
    assert.equal(typeof callback, "function");
    assert.ok(Number.isFinite(delay) && delay >= 0);
    const id = ++timerId;
    timers.set(id, { callback, at: now + delay });
    return id;
  });
  t.mock.method(globalThis, "clearTimeout", (id) => timers.delete(id));
  t.mock.method(globalThis, "fetch", () => assert.fail("轮询回归不能发送真实网络请求"));
  t.after(() => {
    driver.unmount();
    assert.equal(timers.size, 0, "卸载必须清理全部轮询计时器");
    assert.equal(listeners.size, 0, "卸载必须清理可见性监听");
    if (documentDescriptor) Object.defineProperty(globalThis, "document", documentDescriptor);
    else delete globalThis.document;
  });

  const forbidden = () => assert.fail("隔离 hook 测试不能访问传输、凭据或持久化");
  const loadSource = createSourceLoader({ mocks: {
    react: driver.hooks,
    "@/lib/mock": { mockRequest: forbidden },
    "@/lib/mock/db": { getToken: forbidden, setToken: forbidden },
    "@/lib/settings": { apiMode: forbidden, getApiBaseUrl: forbidden },
  } });
  const { usePolling } = loadSource("hooks/usePolling.ts");
  const { ApiError } = loadSource("api/client.ts");
  const state = { calls: [], results: [], errors: [], stops: [], query: async () => open };
  let options = {
    fn: () => { state.calls.push(now); return state.query(); },
    isTerminal: (value) => ["SCORE_FAILED", "REPORT_READY"].includes(value.state),
    onResult: (value) => state.results.push(value),
    onError: (error) => state.errors.push(error),
    onStop: (reason) => state.stops.push(reason),
    initialIntervalMs: 100,
    maxIntervalMs: 500,
    maxConsecutiveErrors: 3,
    ...overrides,
  };
  driver.mount(() => usePolling(options));

  async function settle() {
    await nextTurn();
    driver.flush();
  }
  return Object.assign(state, {
    ApiError,
    getController: () => driver.current,
    flush: () => driver.flush(),
    replaceOptions(next) { options = { ...options, ...next }; driver.render(); },
    start() { driver.current.start(); driver.flush(); },
    refresh() { driver.current.pollNow(); driver.flush(); },
    stop() { driver.current.stop(); driver.flush(); },
    unmount: () => driver.unmount(),
    settle,
    visibility(next) { visibility = next; document.dispatchEvent(new Event("visibilitychange")); driver.flush(); },
    listenerCount: () => listeners.size,
    delays: () => [...timers.values()].map((timer) => timer.at - now).sort((a, b) => a - b),
    async advance(milliseconds) {
      assert.ok(milliseconds >= 0);
      const target = now + milliseconds;
      let ticks = 0;
      while (true) {
        const next = [...timers].sort((a, b) => a[1].at - b[1].at || a[0] - b[0])[0];
        if (!next || next[1].at > target) break;
        assert.ok(ticks++ < 100, "时钟推进不能无限生成零延迟轮询");
        timers.delete(next[0]);
        now = next[1].at;
        next[1].callback();
        await settle();
      }
      now = target;
      await settle();
    },
  });
}

// 本套件执行生产 hook 的 effect 函数，但 state/effect 提交不是 React 调度器。
test("轮询生命周期：挂载保持空闲，手动刷新才开始查询", async (t) => {
  const poll = setup(t);
  assert.equal(poll.getController().running, false);
  assert.deepEqual(poll.delays(), []);
  assert.equal(poll.listenerCount(), 0);
  poll.stop();
  await poll.advance(1000);
  assert.deepEqual(poll.calls, []);
  assert.deepEqual(poll.stops, []);
  poll.refresh();
  assert.equal(poll.getController().running, true);
  assert.deepEqual(poll.delays(), [0]);
  assert.equal(poll.listenerCount(), 1);
  await poll.advance(0);
  assert.deepEqual(poll.results, [open]);
});

test("轮询生命周期：评分失败终态停止，pollNow 恢复查询直到报告就绪", async (t) => {
  const poll = setup(t);
  poll.query = async () => failed;
  poll.start();
  await poll.advance(0);
  assert.equal(poll.getController().running, false);
  assert.deepEqual(poll.results, [failed]);
  assert.deepEqual(poll.stops, ["terminal"]);
  assert.deepEqual(poll.delays(), []);
  assert.equal(poll.listenerCount(), 0);
  await poll.advance(1000);
  assert.equal(poll.calls.length, 1);
  poll.query = async () => open;
  poll.refresh();
  await poll.advance(0);
  assert.equal(poll.getController().running, true);
  assert.deepEqual(poll.results, [failed, open]);
  assert.deepEqual(poll.delays(), [150]);
  poll.query = async () => ready;
  await poll.advance(150);
  assert.equal(poll.getController().running, false);
  assert.deepEqual(poll.results, [failed, open, ready]);
  assert.deepEqual(poll.stops, ["terminal", "terminal"]);
  assert.deepEqual(poll.delays(), []);
  assert.equal(poll.listenerCount(), 0);
});

test("轮询生命周期：终态停止与恢复在同批提交中也创建新循环", async (t) => {
  const poll = setup(t);
  poll.query = async () => poll.calls.length === 1 ? failed : open;
  poll.replaceOptions({ onStop: (reason) => {
    poll.stops.push(reason);
    poll.getController().pollNow();
  } });
  poll.start();
  await poll.advance(0);
  assert.deepEqual(poll.results, [failed, open]);
  assert.deepEqual(poll.stops, ["terminal"]);
  assert.equal(poll.getController().running, true);
  assert.deepEqual(poll.delays(), [150]);
  assert.equal(poll.listenerCount(), 1);
});

test("轮询生命周期：连续错误达到上限停止，手动恢复重置错误计数", async (t) => {
  const poll = setup(t, { maxConsecutiveErrors: 2 });
  const error = new TypeError("合成断网");
  poll.query = async () => { throw error; };
  poll.start();
  await poll.advance(0);
  assert.equal(poll.getController().running, true);
  await poll.advance(150);
  assert.equal(poll.getController().running, false);
  assert.deepEqual(poll.errors, [error, error]);
  assert.deepEqual(poll.stops, ["error-limit"]);
  assert.deepEqual(poll.delays(), []);
  assert.equal(poll.listenerCount(), 0);
  await poll.advance(1000);
  assert.equal(poll.calls.length, 2);
  poll.refresh();
  await poll.advance(0);
  assert.equal(poll.getController().running, true, "新循环不能继承旧错误计数");
  poll.query = async () => open;
  await poll.advance(150);
  assert.deepEqual(poll.results, [open]);
  assert.deepEqual(poll.stops, ["error-limit"]);
  assert.equal(poll.calls.length, 4);
});

test("轮询生命周期：成功查询清零连续错误，间隔按 1.5 倍取整并封顶", async (t) => {
  const poll = setup(t);
  const error = new Error("合成间歇异常");
  poll.query = async () => {
    if ([1, 2, 4, 5].includes(poll.calls.length)) throw error;
    return open;
  };
  poll.start();
  const delays = [0, 150, 225, 338, 500, 500];
  for (const delay of delays) {
    assert.deepEqual(poll.delays(), [delay]);
    await poll.advance(delay);
    assert.equal(poll.getController().running, true);
  }
  assert.deepEqual(poll.calls, [0, 150, 375, 713, 1213, 1713]);
  assert.deepEqual(poll.results, [open, open]);
  assert.deepEqual(poll.errors, [error, error, error, error]);
  assert.deepEqual(poll.stops, []);
  assert.deepEqual(poll.delays(), [500]);
});

test("轮询生命周期：未覆盖配置时使用生产默认间隔与连续错误上限", async (t) => {
  const poll = setup(t, {
    initialIntervalMs: undefined, maxIntervalMs: undefined, maxConsecutiveErrors: undefined,
  });
  poll.query = async () => { throw new Error("合成断网"); };
  poll.start();
  for (const delay of [0, 2250, 3375, 5000, 5000, 5000, 5000, 5000]) {
    assert.deepEqual(poll.delays(), [delay]);
    await poll.advance(delay);
  }
  assert.equal(poll.calls.length, 8);
  assert.equal(poll.errors.length, 8);
  assert.deepEqual(poll.stops, ["error-limit"]);
  assert.equal(poll.getController().running, false);
  assert.deepEqual(poll.delays(), []);
});

for (const [seconds, delay] of [[2, 2000], [0.01, 250], [0, 150], [-2, 150]]) {
  test(`轮询生命周期：真实 ApiError 的 Retry-After=${seconds} 秒对应 ${delay} 毫秒`, async (t) => {
    const poll = setup(t);
    const error = new poll.ApiError(429, "RATE_LIMITED", "合成限流", "synthetic-request", true, undefined, seconds);
    poll.query = async () => { throw error; };
    poll.start();
    await poll.advance(0);
    assert.deepEqual(poll.errors, [error]);
    assert.deepEqual(poll.delays(), [delay]);
    await poll.advance(delay - 1);
    assert.equal(poll.calls.length, 1, "到期前不能自动再次查询");
    await poll.advance(1);
    assert.equal(poll.calls.length, 2);
  });
}

test("轮询生命周期：普通异常即使有 retryAfterSeconds 也不冒充 ApiError", async (t) => {
  const poll = setup(t);
  const error = Object.assign(new Error("合成非 API 异常"), { retryAfterSeconds: 2 });
  poll.query = async () => { throw error; };
  poll.start();
  await poll.advance(0);
  assert.deepEqual(poll.errors, [error]);
  assert.deepEqual(poll.delays(), [150]);
});

test("轮询生命周期：空闲时多次 pollNow 合并刷新，替换旧计时器", async (t) => {
  const poll = setup(t);
  poll.start();
  await poll.advance(0);
  await poll.advance(50);
  for (let index = 0; index < 3; index++) poll.refresh();
  assert.deepEqual(poll.delays(), [0]);
  await poll.advance(0);
  assert.deepEqual(poll.calls, [0, 50]);
  assert.deepEqual(poll.delays(), [225]);
  await poll.advance(100);
  assert.deepEqual(poll.calls, [0, 50], "原计时器不得残留");
});

test("轮询生命周期：在途刷新只登记一次，原请求完成前不并行查询", async (t) => {
  const poll = setup(t);
  const pending = deferred();
  poll.query = () => poll.calls.length === 1 ? pending.promise : Promise.resolve(open);
  poll.start();
  await poll.advance(0);
  for (let index = 0; index < 3; index++) poll.refresh();
  assert.deepEqual(poll.delays(), []);
  await poll.advance(1000);
  assert.equal(poll.calls.length, 1);
  pending.resolve(open);
  await poll.settle();
  assert.deepEqual(poll.delays(), [0]);
  await poll.advance(0);
  assert.deepEqual(poll.calls, [0, 1000]);
  assert.deepEqual(poll.results, [open, open]);
  assert.deepEqual(poll.delays(), [225]);
});

test("轮询生命周期：在途请求已到终态时不执行登记的额外刷新", async (t) => {
  const poll = setup(t);
  const pending = deferred();
  poll.query = () => pending.promise;
  poll.start();
  await poll.advance(0);
  poll.refresh();
  pending.resolve(ready);
  await poll.settle();
  assert.equal(poll.getController().running, false);
  assert.deepEqual(poll.results, [ready]);
  assert.deepEqual(poll.stops, ["terminal"]);
  assert.deepEqual(poll.delays(), []);
  await poll.advance(1000);
  assert.equal(poll.calls.length, 1);
});

for (const outcome of ["resolve", "reject"]) {
  test(`轮询生命周期：同批 stop/start 后旧请求 ${outcome} 不影响新循环`, async (t) => {
    const poll = setup(t);
    const pending = deferred();
    poll.query = () => poll.calls.length === 1 ? pending.promise : Promise.resolve(open);
    poll.start();
    await poll.advance(0);
    const controller = poll.getController();
    controller.stop();
    controller.stop();
    controller.start();
    poll.flush();
    assert.deepEqual(poll.stops, ["manual"], "停止回调不能重复");
    assert.equal(poll.listenerCount(), 1);
    await poll.advance(0);
    assert.deepEqual(poll.results, [open]);
    const delays = poll.delays();
    if (outcome === "resolve") pending.resolve(ready);
    else pending.reject(new Error("合成旧请求失败"));
    await poll.settle();
    assert.deepEqual(poll.results, [open]);
    assert.deepEqual(poll.errors, []);
    assert.deepEqual(poll.stops, ["manual"]);
    assert.equal(poll.getController().running, true);
    assert.deepEqual(poll.delays(), delays);
    poll.refresh();
    await poll.advance(0);
    assert.equal(poll.calls.length, 3, "旧循环不得清除新控制器");
  });
}

test("轮询生命周期：手动停止清理待运行计时器与监听，可显式重新开始", async (t) => {
  const poll = setup(t);
  poll.start();
  poll.stop();
  assert.equal(poll.getController().running, false);
  assert.deepEqual(poll.stops, ["manual"]);
  assert.deepEqual(poll.delays(), []);
  assert.equal(poll.listenerCount(), 0);
  poll.visibility("visible");
  await poll.advance(1000);
  assert.deepEqual(poll.calls, []);
  poll.start();
  await poll.advance(0);
  assert.deepEqual(poll.results, [open]);
  assert.equal(poll.listenerCount(), 1);
});

test("轮询生命周期：隐藏时不查询，重新可见立即刷新且不重复计时", async (t) => {
  const poll = setup(t);
  poll.visibility("hidden");
  poll.start();
  await poll.advance(1000);
  assert.deepEqual(poll.calls, []);
  assert.deepEqual(poll.delays(), [100]);
  poll.visibility("visible");
  poll.visibility("visible");
  assert.deepEqual(poll.delays(), [0]);
  await poll.advance(0);
  assert.deepEqual(poll.calls, [1000]);
  assert.deepEqual(poll.results, [open]);
  assert.deepEqual(poll.delays(), [150]);
});

test("轮询生命周期：在途切回可见只排队刷新，不产生并行查询", async (t) => {
  const poll = setup(t);
  const pending = deferred();
  poll.query = () => poll.calls.length === 1 ? pending.promise : Promise.resolve(open);
  poll.start();
  await poll.advance(0);
  poll.visibility("hidden");
  poll.visibility("visible");
  poll.visibility("visible");
  await poll.advance(1000);
  assert.equal(poll.calls.length, 1);
  assert.deepEqual(poll.delays(), []);
  pending.resolve(open);
  await poll.settle();
  assert.deepEqual(poll.delays(), [0]);
  await poll.advance(0);
  assert.equal(poll.calls.length, 2);
  assert.equal(poll.listenerCount(), 1);
});

test("轮询生命周期：更新回调使用最新 options，不重置计时器或控制器引用", async (t) => {
  const poll = setup(t);
  const original = poll.getController();
  poll.start();
  await poll.advance(0);
  const latestResults = [];
  const latestStops = [];
  let latestQueries = 0;
  poll.replaceOptions({
    fn: async () => { latestQueries++; return ready; },
    isTerminal: (value) => value === ready,
    onResult: (value) => latestResults.push(value),
    onStop: (reason) => latestStops.push(reason),
  });
  for (const key of ["start", "stop", "pollNow"]) assert.equal(poll.getController()[key], original[key]);
  assert.deepEqual(poll.delays(), [150]);
  assert.equal(poll.listenerCount(), 1);
  await poll.advance(149);
  assert.equal(latestQueries, 0);
  await poll.advance(1);
  assert.equal(latestQueries, 1);
  assert.deepEqual(latestResults, [ready]);
  assert.deepEqual(latestStops, ["terminal"]);
  assert.deepEqual(poll.results, [open]);
  assert.deepEqual(poll.stops, []);
  assert.equal(poll.getController().running, false);
});

for (const outcome of ["resolve", "reject"]) {
  test(`轮询生命周期：卸载后旧请求 ${outcome} 不投递回调或更新 state`, async (t) => {
    const poll = setup(t);
    const pending = deferred();
    poll.query = () => pending.promise;
    poll.start();
    await poll.advance(0);
    poll.unmount();
    assert.deepEqual(poll.delays(), []);
    assert.equal(poll.listenerCount(), 0);
    if (outcome === "resolve") pending.resolve(ready);
    else pending.reject(new Error("合成卸载后的请求失败"));
    await poll.settle();
    poll.visibility("visible");
    await poll.advance(1000);
    assert.equal(poll.calls.length, 1);
    assert.deepEqual(poll.results, []);
    assert.deepEqual(poll.errors, []);
    assert.deepEqual(poll.stops, [], "卸载不伪装成业务终态、错误上限或手动停止");
  });
}
