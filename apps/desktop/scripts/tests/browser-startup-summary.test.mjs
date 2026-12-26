import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { evaluate, openStaticBrowser, waitFor } from "./browser-driver.mjs";

const render = readFileSync(new URL("../../src-tauri/src/loading.js", import.meta.url), "utf8");
const localMessage = "本地服务进程提前退出（退出码 1）。\n日志目录：C:\\Users\\private-user\\logs\n<img src=x> sample-secret 模拟作答";
const summary = "雏雁计划 v0.0.0 · 启动失败\n阶段：阶段未知\n类型：原因待确认\n建议：仅凭退出码无法确定原因。请保留数据，核对本次启动时的本机日志。";

test("启动失败页兼容初始化顺序，只复制可分享摘要，剪贴板不可用时选中摘要", async (t) => {
  // 复用隔离浏览器，不打开应用页面，不连接后端，不读写主机剪贴板。
  const { cdp, errors } = await openStaticBrowser(t, "report");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 540, height: 430, deviceScaleFactor: 1, mobile: false });
  const run = (expression) => evaluate(cdp, expression);
  const bootstrap = "(" + render + ")()";
  const failure = "(" + render + ")(" + JSON.stringify({ localMessage, summary }) + ")";
  for (const order of ["bootstrap-first", "error-first", "error-only"]) {
    await run(`
      document.open();
      document.write('<!doctype html><html><head></head><body>');
      delete window.__CS_LOADING_ERROR__;
      window.commands = [];
      window.copies = [];
      window.__TAURI__ = {core: { invoke: async command => commands.push(command) }};
      Object.defineProperty(navigator, 'clipboard', {
        configurable: true, value: { writeText: async text => copies.push(text) }
      });
      document.readyState
    `);
    assert.equal(await run("document.readyState"), "loading");
    if (order === "bootstrap-first") {
      await run(bootstrap);
      await run("document.close()");
      await waitFor(() => run("document.querySelector('#cs-cancel')?.textContent === '取消启动'"), "初始化加载页", errors);
      assert.equal(await run("document.getElementById('cs-copy').hidden"), true);
      await run("document.getElementById('cs-cancel').click()");
      assert.deepEqual(await run("commands.splice(0)"), ["cancel_startup"]);
    }
    await run(failure);
    if (order === "error-first") await run(bootstrap);
    if (order !== "bootstrap-first") await run("document.close()");
    await waitFor(() => run("document.querySelector('#cs-title')?.textContent === '本地服务启动失败'"), order, errors);
    // WebView 首次导航完成时，原生侧可能重放画面。不可重置错误或重复绑定事件。
    await run(failure);
    await run(bootstrap);
    assert.equal(await run("document.querySelectorAll('main').length"), 1);
    assert.equal(await run("document.querySelector('img')"), null);
    assert.equal(await run("document.querySelector('#cs-hint').textContent"), localMessage);
    assert.equal(await run("document.querySelector('#cs-summary').value"), summary);
    assert.equal(await run("document.querySelector('#cs-summary').readOnly"), true);
    assert.equal(await run("document.querySelector('#cs-cancel').textContent"), "退出");
    assert.equal(await run("document.querySelector('#cs-copy').getBoundingClientRect().bottom <= innerHeight"), true);
    assert.deepEqual(await run("copies"), []);
    await run("document.querySelector('#cs-copy').click()");
    assert.deepEqual(await run("copies"), [summary]);
    assert.match(await run("document.querySelector('#cs-status').textContent"), /已复制/);
    for (const clipboard of ["{ writeText: async () => { throw new Error('denied'); } }", "undefined"]) {
      await run("Object.defineProperty(navigator, 'clipboard', { configurable: true, value: " + clipboard + " }); document.querySelector('#cs-copy').click()");
      assert.match(await run("document.querySelector('#cs-status').textContent"), /Ctrl\+C/);
      assert.equal(await run("document.activeElement.id"), "cs-summary");
      assert.equal(await run("window.getSelection().toString()"), summary);
    }
    await run("document.querySelector('#cs-cancel').click()");
    assert.deepEqual(await run("commands"), ["cancel_startup"]);
    assert.deepEqual(errors, []);
  }
});

test("首屏解除交互限制后才发出本次启动信号，桌面回执失败不阻塞使用", async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "");
  const run = (expression) => evaluate(cdp, expression);
  await cdp.send("Page.addScriptToEvaluateOnNewDocument", { source: `
    window.__CAREER_SIM_RUNTIME__ = { instanceId: "boot", port: Number(location.port), version: "test" };
    window.commands = [];
    window.__TAURI__ = { core: { invoke: async (name, args) => {
      const button = document.querySelector(".cs-auth-start");
      window.commands.push({ name, args, usable: !!button && !button.disabled && !button.closest("[inert]") });
      throw new Error("synthetic unavailable bridge");
    } } };
  ` });
  let auth;
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    assert.equal(request.method, "GET");
    if (request.url === origin + "/api/v1/me") {
      auth = requestId;
      return;
    }
    assert.equal(request.url, origin + "/desktop/preferences");
    await cdp.send("Fetch.fulfillRequest", {
      requestId, responseCode: 200,
      responseHeaders: [
        { name: "Content-Type", value: "application/json" },
        { name: "X-Career-Instance", value: "boot" },
      ],
      body: Buffer.from(JSON.stringify({ version: 2, mode: "live", theme: "light" })).toString("base64"),
    });
  });
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*/desktop/preferences" }, { urlPattern: "*/api/*" }] });
  await cdp.send("Page.navigate", { url: origin + "/" });
  await waitFor(() => !!auth, "已加载偏好，登录状态待定", errors);
  assert.equal(await run("!!document.querySelector('.cs-auth-start')?.closest('[inert]')"), true);
  assert.deepEqual(await run("window.commands"), []);
  await cdp.send("Fetch.fulfillRequest", {
    requestId: auth, responseCode: 401,
    responseHeaders: [{ name: "Content-Type", value: "application/json" }],
    body: Buffer.from(JSON.stringify({ code: "UNAUTHENTICATED" })).toString("base64"),
  });
  await waitFor(() => run("window.commands.length > 0"), "首屏可交互", errors);
  assert.deepEqual(await run("window.commands"), [
    { name: "first_interactive", args: { instanceId: "boot" }, usable: true },
  ]);
  assert.deepEqual(errors, []);
});
