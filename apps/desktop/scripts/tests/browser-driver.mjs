import assert from "node:assert/strict";
import { spawn, spawnSync } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";
import { existsSync, mkdtempSync, readFileSync, rmSync, statSync } from "node:fs";
import { tmpdir } from "node:os";
import { extname, join, relative, resolve, sep } from "node:path";
import { setTimeout as sleep } from "node:timers/promises";
import { fileURLToPath } from "node:url";

const desktopRoot = fileURLToPath(new URL("../../", import.meta.url));
const outputRoot = join(desktopRoot, "out");
const mime = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".txt": "text/plain", ".json": "application/json", ".ico": "image/x-icon", ".woff2": "font/woff2" };

/** CDP 仅走本次子进程的管道，不占调试端口或连接已有浏览器。 */
class Cdp {
  constructor(child, errors, origin) {
    this.child = child;
    this.origin = origin;
    this.errors = errors;
    this.id = 0;
    this.pending = new Map();
    this.handlers = new Map();
    let buffer = "";
    child.stdio[4].setEncoding("utf8");
    child.stdio[4].on("data", (chunk) => {
      buffer += chunk;
      let end;
      while ((end = buffer.indexOf("\0")) >= 0) {
        const message = JSON.parse(buffer.slice(0, end));
        buffer = buffer.slice(end + 1);
        if (message.id) {
          const pending = this.pending.get(message.id);
          if (!pending) continue;
          this.pending.delete(message.id);
          clearTimeout(pending.timer);
          if (message.error) pending.reject(new Error(message.error.message));
          else pending.resolve(message.result);
        } else if (message.sessionId === this.sessionId) {
          for (const handler of this.handlers.get(message.method) ?? []) {
            Promise.resolve().then(() => handler(message.params)).catch((error) => errors.push(error));
          }
        }
      }
    });
    child.once("exit", () => this.dispose());
    child.stdio[3].on("error", () => this.dispose());
  }
  send(method, params = {}, sessionId = this.sessionId) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`CDP 超时：${method}`));
      }, 5000);
      this.pending.set(id, { resolve, reject, timer });
      this.child.stdio[3].write(`${JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) })}\0`);
    });
  }
  on(method, handler) {
    const callback = method === "Fetch.requestPaused"
      ? (event) => this.localDocument(event) ?? handler(event)
      : handler;
    this.handlers.set(method, [...(this.handlers.get(method) ?? []), callback]);
  }
  // 直接使用构建的 HTML，保证测试页面与磁盘内容逐字节一致。其他请求仍走原路由检查。
  localDocument({ requestId, request, resourceType }) {
    if (resourceType !== "Document" || request.method !== "GET") return;
    const url = new URL(request.url);
    if (url.origin !== this.origin || !/^\/[a-z-]+\/$/.test(url.pathname) || url.pathname === "/api/") return;
    const html = join(outputRoot, url.pathname.slice(1), "index.html");
    if (!existsSync(html)) return;
    return this.send("Fetch.fulfillRequest", {
      requestId, responseCode: 200,
      responseHeaders: [{ name: "Content-Type", value: "text/html; charset=utf-8" }],
      body: readFileSync(html).toString("base64"),
    });
  }
  dispose() {
    for (const pending of this.pending.values()) {
      clearTimeout(pending.timer);
      pending.reject(new Error("本次浏览器连接已关闭"));
    }
    this.pending.clear();
  }
}

export async function evaluate(cdp, expression) {
  const result = await cdp.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description ?? "页面脚本异常");
  return result.result.value;
}

export async function waitFor(predicate, label, errors, timeout = 10000) {
  const deadline = Date.now() + timeout;
  while (Date.now() < deadline) {
    assert.deepEqual(errors.map(String), [], "浏览器、请求路由或静态服务出现异常");
    if (await predicate()) return;
    await sleep(50);
  }
  assert.fail(`等待超时：${label}`);
}

export const buttonExpression = (label) => `[...document.querySelectorAll('button')].find(node => node.textContent.trim() === ${JSON.stringify(label)})`;
export const textExpression = (text) => `document.body?.innerText.includes(${JSON.stringify(text)}) ?? false`;

export async function openStaticBrowser(t, page) {
  assert.ok(existsSync(join(outputRoot, page, "index.html")), "请先执行 pnpm --dir apps/desktop build");
  const chromeExe = process.env.QA_CHROME ?? "C:/Program Files/Google/Chrome/Application/chrome.exe";
  assert.ok(existsSync(chromeExe), "需要本机 Chrome；可用 QA_CHROME 指定浏览器可执行文件");
  // Next.js 构建会清理 .next，不能让它碰到 Chrome 正在使用的配置和下载文件。
  const temporary = mkdtempSync(join(tmpdir(), "career-sim-browser-"));
  const errors = [];
  let chrome;
  let cdp;
  const server = createServer((request, response) => {
    try {
      assert.ok(["GET", "HEAD"].includes(request.method), "静态服务仅允许只读请求");
      const pathname = decodeURIComponent(new URL(request.url, "http://127.0.0.1").pathname);
      assert.ok(!pathname.startsWith("/api/"), "合成 API 必须全部在 CDP 中截获，不能访问实际服务");
      let filename = resolve(outputRoot, `.${pathname}`);
      const local = relative(outputRoot, filename);
      assert.ok(local !== ".." && !local.startsWith(`..${sep}`) && !local.includes(":"));
      if (existsSync(filename) && statSync(filename).isDirectory()) filename = join(filename, "index.html");
      if (!existsSync(filename)) { response.writeHead(404).end(); return; }
      response.writeHead(200, { "Content-Type": `${mime[extname(filename)] ?? "application/octet-stream"}; charset=utf-8`, "Cache-Control": "no-store" });
      response.end(request.method === "HEAD" ? undefined : readFileSync(filename));
    } catch (error) {
      errors.push(error);
      response.writeHead(500).end();
    }
  });
  t.after(async () => {
    try {
      if (chrome?.pid && chrome.exitCode === null && chrome.signalCode === null) {
        const exited = once(chrome, "exit").catch(() => {});
        await cdp?.send("Browser.close", {}, null).catch(() => {});
        await Promise.race([exited, sleep(3000)]);
        if (chrome.exitCode === null && chrome.signalCode === null) {
          if (process.platform === "win32") spawnSync("taskkill", ["/PID", String(chrome.pid), "/T", "/F"], { stdio: "ignore", timeout: 5000 });
          else chrome.kill("SIGKILL");
          await Promise.race([exited, sleep(3000)]);
        }
        assert.ok(chrome.exitCode !== null || chrome.signalCode !== null, "本次浏览器必须退出");
      }
    } finally {
      cdp?.dispose();
      server.closeAllConnections();
      await new Promise((resolve) => server.close(resolve));
      rmSync(temporary, { recursive: true, force: true, maxRetries: 10, retryDelay: 100 });
      assert.ok(!existsSync(temporary), "必须清理本次隔离浏览器 profile、缓存和临时文件");
    }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const origin = `http://127.0.0.1:${server.address().port}`;
  chrome = spawn(chromeExe, [
    "--headless=new", "--remote-debugging-pipe", `--user-data-dir=${join(temporary, "profile")}`,
    `--crash-dumps-dir=${temporary}`, "--no-first-run", "--no-default-browser-check", "--disable-gpu",
    "--disable-extensions", "--disable-background-networking", "--disable-component-update",
    "--disable-sync", "--disable-breakpad", "--disable-crash-reporter", "--no-pings", "--no-proxy-server",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1", "about:blank",
  ], {
    stdio: ["ignore", "ignore", "ignore", "pipe", "pipe"],
    env: { ...process.env, TEMP: temporary, TMP: temporary, TMPDIR: temporary },
  });
  chrome.on("error", (error) => errors.push(error));
  cdp = new Cdp(chrome, errors, origin);
  const { targetId } = await cdp.send("Target.createTarget", { url: "about:blank" });
  const attached = await cdp.send("Target.attachToTarget", { targetId, flatten: true });
  cdp.sessionId = attached.sessionId;
  await cdp.send("Page.enable");
  await cdp.send("Runtime.enable");
  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 1280, height: 900, deviceScaleFactor: 1, mobile: false });
  await cdp.send("Browser.setDownloadBehavior", { behavior: "deny" }, null);
  cdp.on("Runtime.exceptionThrown", (event) => errors.push(event.exceptionDetails.exception?.description ?? "未捕获页面异常"));
  await cdp.send("Page.addScriptToEvaluateOnNewDocument", {
    source: `localStorage.setItem('career-sim.desktop.settings', JSON.stringify({ version: 2, theme: 'light', mode: 'live', apiBaseUrl: '' }));`,
  });
  return { cdp, origin, errors, temporary };
}
