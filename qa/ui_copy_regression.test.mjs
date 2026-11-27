// node --test qa/ui_copy_regression.test.mjs
// Render the real stateless UI components; no browser, server, credentials or network.
import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import test from "node:test";

const desktop = fileURLToPath(new URL("../apps/desktop/", import.meta.url));
const source = resolve(desktop, "src");
const requirePackage = createRequire(resolve(desktop, "package.json"));
const ts = requirePackage("typescript");
const React = requirePackage("react");
const { renderToStaticMarkup } = requirePackage("react-dom/server");
const modules = new Map();

function load(filename) {
  if (modules.has(filename)) return modules.get(filename).exports;
  const module = { exports: {} };
  modules.set(filename, module);
  const compiled = ts.transpileModule(readFileSync(filename, "utf8"), {
    fileName: filename,
    compilerOptions: {
      target: ts.ScriptTarget.ES2022,
      module: ts.ModuleKind.CommonJS,
      jsx: ts.JsxEmit.ReactJSX,
    },
  }).outputText;
  const localRequire = (specifier) => {
    if (specifier === "react/jsx-runtime") return requirePackage(specifier);
    const base = specifier.startsWith("@/")
      ? resolve(source, specifier.slice(2))
      : specifier.startsWith(".") ? resolve(dirname(filename), specifier) : null;
    if (!base) throw new Error(`Unexpected component import: ${specifier}`);
    const target = [`${base}.tsx`, `${base}.ts`].find(existsSync);
    if (!target) throw new Error(`Component import not found: ${specifier}`);
    return load(target);
  };
  new Function("require", "module", "exports", compiled)(localRequire, module, module.exports);
  return module.exports;
}

const { AppFooter } = load(resolve(source, "components/shell/AppFooter.tsx"));
const { StatusBanner } = load(resolve(source, "components/ui/StatusBanner.tsx"));
const render = (state, endpoint = "/api/v1") =>
  renderToStaticMarkup(React.createElement(StatusBanner, { state, endpoint }));

test("页脚不承诺所有数据永远留在本机", () => {
  const output = renderToStaticMarkup(React.createElement(AppFooter));
  assert.match(output, /数据去向与保留范围以当前后端及授权说明为准/);
  assert.doesNotMatch(output, /数据留在本机/);
});

test("HTTP 模式不冒充已探测连接，也不声称关窗删除服务端数据", () => {
  const output = render("connected");
  assert.match(output, /HTTP 服务模式/);
  assert.match(output, /可用性以实际请求结果为准/);
  assert.match(output, /关闭窗口不会删除已有练习与报告/);
  assert.doesNotMatch(output, /服务已连接|不保留任何服务端会话/);
});

test("模拟模式不宣称会自动切换后端", () => {
  const output = render("mock");
  assert.match(output, /需要在账号页切换配置/);
  assert.doesNotMatch(output, /自动切换/);
});

test("连接中与不可用分别给出正确状态", () => {
  assert.match(render("connecting"), /正在尝试连接配置的后端/);
  assert.match(render("unavailable"), /暂时无法取得服务响应/);
});

test("服务地址按文本转义，不插入 HTML", () => {
  const output = render("connected", "<script>not-html</script>");
  assert.match(output, /&lt;script&gt;not-html&lt;\/script&gt;/);
  assert.doesNotMatch(output, /<script>/);
});
