import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";
import { createSourceLoader } from "./load-source.mjs";

const loadSource = createSourceLoader();
const { HistorySessionNavigation } = loadSource("components/domain/HistorySessionNavigation.tsx");
const sessionId = "8c4400ab-b833-4a99-82cb-cd088cf59228";
const scenarioTitle = "合成任务：解释项目延期";

function render(state, hasReport, id = sessionId) {
  const session = Object.freeze({ sessionId: id, scenarioTitle, state, hasReport });
  return renderToStaticMarkup(createElement(HistorySessionNavigation, { session }));
}

const cases = [
  ["OPEN", "继续练习", "practice"],
  ["SUBMITTED", "查看评分进度", "practice"],
  ["SCORE_FAILED", "查看评分失败", "practice"],
  ["REPORT_READY", "看报告", "report"],
  ["ABANDONED", "已放弃，无报告", null],
  ["DELETING", "删除中", null],
];

for (const [state, copy, page] of cases) {
  for (const hasReport of [false, true]) {
    test(`${state} / hasReport=${hasReport}：按会话状态提供导航`, () => {
      const html = render(state, hasReport);
      const awaitingReport = state === "REPORT_READY" && !hasReport;
      const label = awaitingReport ? "查看评分状态" : copy;
      assert.ok(html.includes(`>${label}<`));
      assert.doesNotMatch(html, /<button\b|session=new|scenario=|release=/);
      if (page) {
        const target = awaitingReport ? "practice" : page;
        assert.ok(html.includes(`href="/${target}?session=${sessionId}"`));
        assert.ok(html.includes(`aria-label="${label}：${scenarioTitle}"`));
        assert.equal((html.match(/<a\b/g) ?? []).length, 1);
      } else {
        assert.doesNotMatch(html, /<a\b|href=|tabindex=/i);
      }
    });
  }
}

test("会话 ID 作为一个查询参数编码，不注入额外参数或片段", () => {
  const id = "合成 id/&session=new?release=x#片段";
  for (const state of ["OPEN", "REPORT_READY"]) {
    const html = render(state, true, id);
    const href = /href="([^"]+)"/.exec(html)?.[1];
    assert.ok(href);
    const url = new URL(href, "https://offline.invalid");
    assert.deepEqual([...url.searchParams.entries()], [["session", id]]);
    assert.equal(url.hash, "");
  }
});

test("未知会话状态不猜测可操作入口，即使 hasReport 为真", () => {
  const html = render("UNRECOGNIZED", true);
  assert.ok(html.includes("暂无可用入口"));
  assert.doesNotMatch(html, /<a\b|<button\b|href=|tabindex=/i);
});

test("导航组件不导入业务 API、不注册 effect 或点击动作", () => {
  const filename = new URL("../../src/components/domain/HistorySessionNavigation.tsx", import.meta.url);
  const source = ts.createSourceFile(filename.pathname, readFileSync(filename, "utf8"), ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const runtimeImports = [];
  const eventHandlers = [];
  const calls = [];
  function visit(node) {
    if (ts.isImportDeclaration(node) && !node.importClause?.isTypeOnly) runtimeImports.push(node.moduleSpecifier.text);
    if (ts.isJsxAttribute(node) && /^on[A-Z]/.test(node.name.getText(source))) eventHandlers.push(node.name.getText(source));
    if (ts.isCallExpression(node)) calls.push(node.expression.getText(source));
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.deepEqual(runtimeImports, ["@/components/ui/LinkButton"]);
  assert.deepEqual(eventHandlers, []);
  assert.deepEqual(calls, ["encodeURIComponent"]);
});

test("历史页实际操作列使用导航组件，仍保留删除确认与导出", () => {
  const text = readFileSync(new URL("../../src/app/history/page.tsx", import.meta.url), "utf8");
  const source = ts.createSourceFile("history/page.tsx", text, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  let navigationCount = 0;
  function visit(node) {
    if (ts.isJsxSelfClosingElement(node) && node.tagName.getText(source) === "HistorySessionNavigation") {
      navigationCount += 1;
      const prop = node.attributes.properties.find((item) => ts.isJsxAttribute(item) && item.name.getText(source) === "session");
      assert.equal(prop?.initializer?.getText(source), "{row}");
    }
    ts.forEachChild(node, visit);
  }
  visit(source);
  assert.equal(navigationCount, 1);
  assert.ok(text.includes("setPendingDelete(row)"));
  assert.ok(text.includes("删除这条练习记录？"));
  assert.ok(text.includes("api.deleteSession(pendingDelete.sessionId, pendingDelete.revision)"));
  assert.ok(text.includes("downloadJsonFile({"));
  assert.ok(text.includes('scope: "loaded_records"'));
});
