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
