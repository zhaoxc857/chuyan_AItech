import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const initial = {
  available: true, pending: false, connected: false, enabled: false, sharing: false,
  models: [], email: null, modelId: null, connectionId: null, error: null,
};
const accounts = [
  { id: "reg-001", email: "demo@example.invalid" },
  { id: "reg-002", email: "demo@example.invalid" },
];
const signedIn = {
  ...initial, connected: true, email: accounts[0].email,
  registrations: accounts, activeRegistrationId: accounts[0].id,
};
const permitted = {
  ...signedIn, sharing: true, modelId: "model-a", connectionId: "connection-1",
  models: [{ id: "model-a", name: "A" }, { id: "model-b", name: "B" }],
};

function mount(t, { guest = false, local = true, snapshot = initial } = {}) {
  const storage = new Map();
  const previous = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true, value: { getItem: (k) => storage.get(k), setItem: (k, v) => storage.set(k, v) },
  });
  t.after(() => {
    if (previous) Object.defineProperty(globalThis, "localStorage", previous);
    else delete globalThis.localStorage;
  });
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const driver = createPageDriver();
  const effects = [];
  let cursor = 0;
  // 只推进本组件实际的副作用与定时器，浏览器和所有网络请求均由替身隔离。
  function useEffect(effect, deps) {
    const i = cursor++;
    const previous = effects[i];
    if (previous && deps.every((value, n) => Object.is(value, previous.deps[n]))) return;
    previous?.cleanup?.();
    effects[i] = { deps, cleanup: effect() };
  }
  t.after(() => effects.forEach((effect) => effect.cleanup?.()));
  const calls = [];
  const api = new Proxy({}, {
    get: (_unused, name) => async (input) => {
      calls.push([name, name === "chatgptStatus" ? undefined : input]);
      if (snapshot instanceof Error) throw snapshot;
      return await snapshot;
    },
  });
  const load = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks, useEffect },
    "next/image": { default: () => null, __esModule: true },
    "./chatgpt-logo-white.svg": {},
    "@/api/client": { api, ApiError: class extends Error {}, canManageModelConnection: () => local },
    "@/components/ui/Dialog": {
      Dialog: ({ open, title, children, footer }) => open ? React.createElement("section", { role: "dialog" }, title, children, footer) : null,
    },
  } });
  const { ChatGPTSettings } = load("app/account/ChatGPTSettings.tsx");
  let tree;
  const render = () => {
    cursor = 0;
    tree = driver.render(() => React.createElement(ChatGPTSettings, { accountId: "local-account", guest }));
  };
  render();
  const nodes = (fn) => findNodes(tree, fn);
  const button = (label) => nodes((n) => n.type === "button" && textContent(n) === label)[0];
  return {
    calls, storage, button, nodes,
    text: () => textContent(tree),
    async advance(next = snapshot) {
      snapshot = next;
      t.mock.timers.tick(2000);
      await nextTurn();
      render();
    },
    change(id, value) {
      nodes((n) => n.props.id === id)[0].props.onChange({ target: { value } });
      render();
    },
    async click(label, next = snapshot) {
      const control = button(label);
      assert.ok(control && !control.props.disabled, `expected active control ${label}`);
      snapshot = next;
      control.props.onClick({ preventDefault() {} });
      render();
      await nextTurn();
      render();
    },
  };
}

test("ChatGPT 登录、允许使用套餐和明确启用分别处理，首次启用只提示一次", async (t) => {
  const page = mount(t);
  await page.advance();
  assert.deepEqual(page.calls, [["chatgptStatus", undefined]]);
  assert.equal(page.nodes((n) => n.type === "input").length, 0);
  await page.click("Continue with ChatGPT", { ...initial, pending: true });
  assert.match(page.text(), /系统浏览器/);
  assert.equal(page.button("Continue with ChatGPT"), undefined);
  await page.advance(signedIn);
  assert.match(page.text(), /已登录 ChatGPT/);
  assert.match(page.text(), /未获套餐授权/);
  assert.equal(page.button("启用 ChatGPT 套餐"), undefined);
  const count = page.calls.length;
  await page.advance();
  assert.equal(page.calls.length, count, "授权完成后停止轮询");
  await page.click("刷新授权和模型", permitted);
  assert.match(page.text(), /已获套餐授权/);
  assert.match(page.text(), /未启用/);
  page.change("chatgpt-model", "model-b");
  assert.equal(page.calls.some(([name]) => name === "chatgptConfigure"), false);
  const active = { ...permitted, enabled: true, modelId: "model-b" };
  await page.click("启用 ChatGPT 套餐", active);
  assert.deepEqual(page.calls.at(-1), ["chatgptConfigure", { modelId: "model-b", enabled: true }]);
  assert.match(page.text(), /正在使用 ChatGPT 套餐/);
  await page.click("知道了");
  await page.click("管理用量");
  assert.equal(page.calls.at(-1)[0], "chatgptUsage");
  await page.click("停用套餐", { ...active, enabled: false });
  assert.deepEqual(page.calls.at(-1), ["chatgptConfigure", { modelId: "model-b", enabled: false }]);
  await page.click("启用 ChatGPT 套餐", active);
  assert.equal(page.button("知道了"), undefined);
  assert.deepEqual([...page.storage.values()], ["1"]);
  await page.click("退出 ChatGPT", initial);
  assert.doesNotMatch(page.text(), /demo@example/);
});

test("ChatGPT 相同邮箱的不同注册仍可区分，切换、取消和新增须主动操作", async (t) => {
  const page = mount(t, { snapshot: permitted });
  await page.advance();
  assert.match(page.text(), /reg-001（当前）/);
  assert.match(page.text(), /reg-002/);
  page.change("chatgpt-registration", "reg-002");
  assert.equal(page.calls.length, 1);
  assert.equal(page.button("启用 ChatGPT 套餐"), undefined, "切换登录前不能把启用操作发送给上一个账号");
  await page.click("Continue with ChatGPT", { ...permitted, pending: true });
  assert.deepEqual(page.calls.at(-1), ["chatgptLogin", { registrationId: "reg-002" }]);
  await page.click("取消登录", permitted);
  assert.equal(page.calls.at(-1)[0], "chatgptCancel");
  page.change("chatgpt-registration", "__new__");
  await page.click("Continue with ChatGPT", { ...permitted, pending: true });
  assert.deepEqual(page.calls.at(-1), ["chatgptLogin", { newAccount: true }]);
});

test("ChatGPT 取消登录后，晚到的旧查询不能恢复已取消的登录", async (t) => {
  const page = mount(t);
  await page.advance();
  await page.click("Continue with ChatGPT", { ...initial, pending: true });
  let resolveStatus;
  const delayed = new Promise((resolve) => { resolveStatus = resolve; });
  await page.advance(delayed);
  await page.click("取消登录", initial);
  resolveStatus(permitted);
  await page.advance();
  assert.equal(page.calls.at(-1)[0], "chatgptCancel");
  assert.match(page.text(), /未登录 ChatGPT/);
  assert.doesNotMatch(page.text(), /demo@example/);
});

for (const [name, context] of [["访客", { guest: true }], ["非本机服务", { local: false }]]) {
  test(`ChatGPT ${name}仅显示使用说明，不读写连接`, async (t) => {
    const page = mount(t, context);
    await page.advance();
    assert.equal(page.calls.length, 0);
    assert.match(page.text(), /正式账号/);
    assert.equal(page.button("Continue with ChatGPT"), undefined);
  });
}

test("ChatGPT 旧服务连接不可用时可重读，旧响应不依赖多账号字段", async (t) => {
  const page = mount(t, { snapshot: new Error("unavailable") });
  await page.advance();
  assert.match(page.text(), /重新读取状态/);
  await page.click("重新读取状态");
  await page.advance(initial);
  assert.ok(page.button("Continue with ChatGPT"));
  assert.equal(page.calls.every(([name]) => name === "chatgptStatus"), true);
});

test("ChatGPT 只有用户确认使用额度后单次测试当前已应用模型，不发送练习数据", async (t) => {
  const page = mount(t, { snapshot: { ...permitted, enabled: true } });
  await page.advance();
  await page.advance();
  assert.deepEqual(page.calls, [["chatgptStatus", undefined]]);
  await page.click("测试连接");
  assert.match(page.text(), /套餐额度/);
  assert.match(page.text(), /连接测试/);
  assert.match(page.text(), /model-a/);
  await page.click("取消");
  assert.equal(page.calls.length, 1);
  await page.click("测试连接");
  const confirm = page.button("确认使用额度并测试");
  let finish;
  await page.click("确认使用额度并测试", new Promise((resolve) => { finish = resolve; }));
  confirm.props.onClick();
  assert.equal(page.calls.length, 2, "重复点击不能再次调用");
  assert.deepEqual(page.calls.at(-1), ["chatgptTest", {
    registrationId: "reg-001", connectionId: "connection-1", modelId: "model-a", confirmCost: true,
  }]);
  finish({ status: "connected", message: "模型已回复 OK", modelId: "model-a", latencyMs: 321 });
  await page.advance();
  assert.match(page.text(), /连接测试通过/);
  assert.match(page.text(), /321 毫秒/);
  page.change("chatgpt-model", "model-b");
  assert.doesNotMatch(page.text(), /连接测试通过/);
  assert.equal(page.button("测试连接"), undefined, "必须先应用模型更改");
  page.change("chatgpt-registration", "reg-002");
  assert.equal(page.button("测试连接"), undefined, "不能代替另一个注册发起请求");
  assert.equal(page.storage.size, 0);
});

test("ChatGPT 额度受限时显示用量入口，不自动重试或切换连接", async (t) => {
  const page = mount(t, { snapshot: { ...permitted, enabled: true } });
  await page.advance();
  await page.click("测试连接");
  await page.click("确认使用额度并测试", { status: "rate_limited", message: "请查看套餐限额", modelId: "model-a" });
  await page.advance();
  assert.match(page.text(), /请查看套餐限额/);
  assert.ok(page.button("管理用量"));
  assert.deepEqual(page.calls.map(([name]) => name), ["chatgptStatus", "chatgptTest"]);
});

test("ChatGPT 未启用套餐不能发起测试", async (t) => {
  const page = mount(t, { snapshot: permitted });
  await page.advance();
  assert.equal(page.button("测试连接"), undefined);
  assert.deepEqual(page.calls, [["chatgptStatus", undefined]]);
});
