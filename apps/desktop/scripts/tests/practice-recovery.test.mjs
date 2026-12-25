import assert from "node:assert/strict";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const sessionId = "synthetic/retry?练习=1";
const sessionPath = `/sessions/${encodeURIComponent(sessionId)}`;
// 仅提供评分恢复回调所读的合成字段，不替代完整 DTO 契约校验。
const failedSession = Object.freeze({
  sessionId, revision: 19, state: "SCORE_FAILED", allowedActions: ["retry_score"],
  scenarioTitle: "合成任务：评分恢复", scenarioStableKey: "C01", releaseId: "synthetic-release",
  phaseCode: "synthetic-phase", recentTurns: [],
  progress: {
    completedTurns: 2, maxCompletedTurns: 6,
    phases: [{ code: "synthetic-phase", name: "合成阶段", status: "active" }],
  },
  opening: { roleText: "合成开场", studentHint: "离线回归，不用于研究" },
});
const accepted = Object.freeze({ sessionId, state: "SUBMITTED", revision: 20 });

function response(body, status = 200) {
  return { status, ok: status >= 200 && status < 300, json: async () => body, header: () => null };
}

function failure(code, message, status = 409) {
  return response({ code, message, requestId: "synthetic-request", retryable: false }, status);
}

function deferred(t) {
  let resolve;
  const promise = new Promise((success) => { resolve = success; });
  t.after(() => resolve(response(accepted, 202)));
  return { promise, resolve };
}

function setup(t, { id = sessionId, session = failedSession } = {}) {
  const driver = createPageDriver();
  const state = {
    requests: [], announcements: [],
    retry: async () => response(accepted, 202),
    read: async () => response(failedSession),
    pollers: Array.from({ length: 2 }, () => ({
      options: null, starts: 0, refreshes: 0, stops: 0,
      start() { this.starts += 1; },
      stop() { this.stops += 1; },
      pollNow() { this.refreshes += 1; },
    })),
  };
  const fetchDescriptor = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  Object.defineProperty(globalThis, "fetch", {
    configurable: true, writable: true,
    value: () => assert.fail("练习恢复回归不能发送真实网络请求"),
  });
  t.after(() => {
    if (fetchDescriptor) Object.defineProperty(globalThis, "fetch", fetchDescriptor);
    else delete globalThis.fetch;
  });
  let pollIndex;
  const loadSource = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "next/navigation": {
      useSearchParams: () => new URLSearchParams(id ? { session: id } : {}),
      useRouter: () => ({
        push: () => assert.fail("评分恢复不能自动导航"),
        replace: () => assert.fail("评分恢复不能创建或替换会话"),
      }),
    },
    "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
    "@/components/shell/PageHeader": { PageHeader: () => null },
    "@/components/domain/AnswerComposer": { AnswerComposer: (props) => React.createElement("textarea", props) },
    "@/components/ui/Dialog": { Dialog: () => null },
    "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
    // 保留页面交给轮询的实际函数与回调；本套件不模拟计时器或执行 effect。
    "@/hooks/usePolling": { usePolling: (options) => {
      const poller = state.pollers[pollIndex++];
      assert.ok(poller, "练习页应只有会话与轮次两个轮询控制器");
      poller.options = options;
      return poller;
    } },
    "@/lib/announcer": { announce: (message) => state.announcements.push(message) },
    "@/lib/settings": {
      apiMode: () => "mock",
      getApiBaseUrl: () => assert.fail("不应读取真实后端基址"),
      useSettings: () => ({
        theme: "system",
        mode: "mock",
        apiBaseUrl: "",
        ttsAutoPlay: false,
        setTheme: () => {},
        setMode: () => {},
        setApiBaseUrl: () => {},
        setTtsAutoPlay: () => {},
      }),
    },
    "@/lib/mock/db": { getToken: () => "synthetic-token", setToken: () => assert.fail("评分恢复不能修改账号") },
    "@/lib/mock": { mockRequest: (request) => {
      state.requests.push(request);
      assert.equal(request.query.size, 0);
      assert.equal(request.body, null, "评分重试只能复用服务端快照，不能重新发送作答");
      if (request.method === "GET" && request.path === "/auth/csrf") {
        return response({ csrfToken: "synthetic-csrf", headerName: "X-CSRF-Token" });
      }
      if (request.method === "GET" && request.path === sessionPath) return state.read();
      assert.equal(request.method, "POST", "不能触发其他写操作");
      assert.equal(request.path, `${sessionPath}/retry-score`, "不能创建会话、作答或重新提交封存");
      return state.retry();
    } },
  } });
  const Page = loadSource("app/practice/page.tsx").default;
  let tree;
  const page = Object.assign(state, {
    render() {
      pollIndex = 0;
      tree = driver.render(Page);
      assert.equal(pollIndex, 2);
    },
    text: () => textContent(tree),
    nodes: (predicate) => findNodes(tree, predicate),
    errors: () => findNodes(tree, (node) => node.props.role === "alert").map(textContent),
    button(label) {
      const matches = findNodes(tree, (node) => node.type === "button" && textContent(node) === label);
      assert.equal(matches.length, 1, `应只有一个「${label}」按钮`);
      return matches[0];
    },
    click(label) {
      let prevented = false;
      page.button(label).props.onClick({ preventDefault() { prevented = true; } });
      return prevented;
    },
    receive(result) { state.pollers[0].options.onResult(result); page.render(); },
    pause(reason = "error-limit") { state.pollers[0].options.onStop(reason); page.render(); },
    // 显式执行页面的真实 GET 及结果回调，不把控制器调用记录当作定时器执行证据。
    async readSession() {
      const options = state.pollers[0].options;
      const result = await options.fn();
      options.onResult(result);
      page.render();
      return result;
    },
    async settle() { await nextTurn(); page.render(); },
    writes: () => state.requests.filter((request) => request.method !== "GET"),
  });
  page.render();
  if (session) page.receive(session);
  return page;
}

const openSession = {
  ...failedSession, state: "OPEN", modality: "text", allowedActions: ["create_turn", "submit"],
  nextQuestion: { text: "这是已呈现的第三题。" },
};

test("文字练习：服务器先呈现题文，空白字符不会启用提交", (t) => {
  const page = setup(t, { session: openSession });
  const draft = page.nodes(n => n.type === "textarea")[0];
  draft.props.onChange("　   ");
  page.render();
  assert.equal(page.button("提交本轮").props.disabled, true);
  assert.ok(page.text().includes(openSession.nextQuestion.text));
});

test("文字练习：会话先完成时，迟到的轮次响应不得覆盖下一轮输入", (t) => {
  const turn = {
    turnId: "prior", ordinal: 2, state: "COMPLETE", sessionId, modality: "text", phaseCode: openSession.phaseCode,
    roleMode: "model", revision: 19, createdAt: "2026-12-25T00:00:00Z", allowedActions: [],
    roleReply: { text: openSession.nextQuestion.text, utteranceId: "role-02", source: "role_model" },
    utterances: [],
  };
  const page = setup(t, { session: {
    ...openSession, allowedActions: [], progress: { ...openSession.progress, pendingTurn: {turnId: "prior", state: "ROLE_PENDING"} },
  } });
  const priorResult = page.pollers[1].options.onResult;
  page.receive({ ...openSession, recentTurns: [turn] });
  const input = () => page.nodes(n => n.type === "textarea")[0].props;
  assert.equal(input().disabled, false);
  input().onChange("刚写的第三轮作答");
  page.render();
  priorResult(turn);
  page.render();
  assert.equal(input().value, "刚写的第三轮作答");
  assert.equal(page.button("提交本轮").props.disabled, false);
  const following = { ...turn, turnId: "next", ordinal: 3, question: openSession.nextQuestion, roleReply: undefined };
  page.receive({ ...openSession, nextQuestion: undefined, recentTurns: [turn, following] });
  assert.equal(page.text().split(openSession.nextQuestion.text).length - 1, 1, "已展示的追问不应紧接着重复");
});

test("文字练习：轮次先完成时须等会话给出下一题，再恢复提交", (t) => {
  const page = setup(t, { session: {
    ...openSession, allowedActions: [], progress: { ...openSession.progress, pendingTurn: {turnId: "prior", state: "ROLE_PENDING"} },
  } });
  const done = {
    turnId: "prior", ordinal: 2, state: "COMPLETE", revision: 20, sessionId, modality: "text",
    phaseCode: openSession.phaseCode, utterances: [], createdAt: "2026-12-25T00:00:00Z",
  };
  page.pollers[1].options.onResult(done);
  page.render();
  const input = () => page.nodes(n => n.type === "textarea")[0].props;
  assert.equal(input().disabled, true);
  page.receive({ ...openSession, revision: 20, recentTurns: [done] });
  assert.equal(input().disabled, false);
  input().onChange("保持刚输入的内容");
  page.receive({ ...openSession, revision: 19, allowedActions: [] });
  assert.equal(input().value, "保持刚输入的内容");
  assert.equal(page.button("提交本轮").props.disabled, false);
});

test("文字练习：自动重试期间继续轮询，授权失败才允许显式重发原文", (t) => {
  const page = setup(t, { session: {
    ...openSession, allowedActions: [], progress: { ...openSession.progress, pendingTurn: {turnId: "retry", state: "FAILED"} },
  } });
  const failure = {
    turnId: "retry", ordinal: 3, state: "FAILED", sessionId, modality: "text", phaseCode: openSession.phaseCode,
    allowedActions: ["view_status", "discard_turn"], revision: 19, failure: { code: "PROVIDER_TIMEOUT", retryable: true },
    utterances: [{ utteranceId: "answer-03", role: "student", confirmed: true, text: "第三轮原文" }],
  };
  assert.equal(page.pollers[1].options.isTerminal(failure), false);
  page.pollers[1].options.onResult(failure);
  page.render();
  assert.ok(page.text().includes("自动重试"));
  assert.equal(page.button("提交本轮").props.disabled, true);
  page.pollers[1].options.onResult({ ...failure, failure: undefined, allowedActions: [...failure.allowedActions, "confirm_turn"] });
  page.render();
  assert.equal(page.button("用原作答重试").props.disabled, false);
});

test("练习恢复：读到评分失败只展示手动入口，不自动重试或重新提交", async (t) => {
  const page = setup(t);
  assert.ok(page.text().includes("你的作答已保留，可以重试同一快照"));
  assert.equal(page.button("重试评分").props.disabled, false);
  await page.settle();
  assert.deepEqual(page.requests, []);
  assert.deepEqual(page.announcements, []);
  assert.equal(page.pollers[0].starts, 0);
});

test("练习恢复：重试等待期间保持忙碌，成功回执恢复查询且不重发作答", async (t) => {
  const page = setup(t);
  const pending = deferred(t);
  page.retry = () => pending.promise;
  page.click("重试评分");
  await page.settle();
  assert.equal(page.button("正在重试").props["aria-busy"], true);
  assert.equal(page.button("正在重试").props["aria-disabled"], true);
  assert.equal(page.click("正在重试"), true);
  await page.settle();
  assert.equal(page.writes().length, 1);
  const request = page.writes()[0];
  assert.equal(request.headers["If-Match"], '"19"');
  assert.equal(request.headers["X-CSRF-Token"], "synthetic-csrf");
  assert.ok(request.headers["Idempotency-Key"]);
  assert.equal(page.pollers[0].starts, 0);
  assert.deepEqual(page.announcements, []);
  pending.resolve(response(accepted, 202));
  await page.settle();
  assert.ok(page.text().includes("评分进行中"));
  assert.equal(page.pollers[0].starts, 1);
  assert.deepEqual(page.announcements, ["已重新排队评分"]);
  assert.deepEqual(page.errors(), []);
  page.receive({ ...failedSession, ...accepted, state: "REPORT_READY", allowedActions: [] });
  const links = page.nodes((node) => node.type === "a" && textContent(node) === "查看诊断报告");
  assert.equal(links.length, 1);
  assert.equal(links[0].props.href, `/report?session=${encodeURIComponent(sessionId)}`);
  assert.deepEqual(page.announcements, ["已重新排队评分", "评分已完成，报告已就绪"]);
  page.receive({ ...failedSession, ...accepted, state: "REPORT_READY", allowedActions: [] });
  assert.equal(page.announcements.length, 2, "同一终态不能重复播报");
  assert.equal(page.writes().length, 1);
});

for (const [code, result, guidance] of [
  ["SCORE_RETRY_TOO_SOON", () => failure("SCORE_RETRY_TOO_SOON", "合成冷却中。"), "评分重试过于频繁，请稍后再试。"],
  ["RATE_LIMITED", () => failure("RATE_LIMITED", "合成限流。", 429), "操作过于频繁，请稍后再试。"],
  ["PROVIDER_UNAVAILABLE", () => failure("PROVIDER_UNAVAILABLE", "合成服务不可用。", 503), "评分服务暂不可用，你的作答已保留，可稍后重试。"],
  ["网络异常", () => { throw new TypeError("合成断网"); }, "请重试；若持续失败，请保留页面信息联系平台管理员。"],
]) {
  test(`练习恢复：${code} 释放忙碌态，不自动重发；用户可显式重试`, async (t) => {
    const page = setup(t);
    page.retry = result;
    page.click("重试评分");
    await page.settle();
    assert.ok(page.errors()[0].includes(guidance));
    assert.equal(page.button("重试评分").props["aria-busy"], undefined);
    assert.deepEqual(page.announcements, []);
    assert.equal(page.pollers[0].starts, 0);
    assert.equal(page.pollers[0].refreshes, 0);
    await page.settle();
    assert.equal(page.writes().length, 1);
    const pending = deferred(t);
    page.retry = () => pending.promise;
    page.click("重试评分");
    page.render();
    assert.deepEqual(page.errors(), []);
    assert.equal(page.button("正在重试").props["aria-busy"], true);
    await page.settle();
    assert.equal(page.writes().length, 2);
    pending.resolve(response(accepted, 202));
    await page.settle();
    assert.ok(page.text().includes("评分进行中"));
    assert.equal(page.pollers[0].starts, 1);
  });
}

test("练习恢复：STALE_REVISION 主动恢复只读查询，不自动重试评分；刷新后使用新 revision", async (t) => {
  const page = setup(t);
  page.retry = async () => failure("STALE_REVISION", "合成版本冲突。", 412);
  page.click("重试评分");
  await page.settle();
  assert.ok(page.errors()[0].includes("正在为你刷新最新状态"));
  assert.equal(page.pollers[0].refreshes, 1);
  assert.equal(page.pollers[0].starts, 0, "版本冲突不是提交成功");
  assert.deepEqual(page.announcements, []);
  assert.equal(page.writes().length, 1);
  page.read = async () => response({ ...failedSession, revision: 23 });
  await page.readSession();
  assert.equal(page.requests.filter((request) => request.path === sessionPath).length, 1);
  assert.equal(page.writes().length, 1, "刷新只读，不自动重试有副作用的操作");
  page.retry = async () => response({ ...accepted, revision: 24 }, 202);
  page.click("重试评分");
  await page.settle();
  assert.equal(page.writes()[1].headers["If-Match"], '"23"');
  assert.equal(page.pollers[0].starts, 1);
  assert.deepEqual(page.errors(), []);
});

for (const state of ["SUBMITTED", "REPORT_READY"]) {
  test(`练习恢复：版本冲突后以服务端 ${state} 为准，不再次评分`, async (t) => {
    const page = setup(t);
    page.retry = async () => failure("STALE_REVISION", "合成另一窗口已更新。", 412);
    page.click("重试评分");
    await page.settle();
    assert.equal(page.pollers[0].refreshes, 1);
    page.read = async () => response({ ...failedSession, revision: 25, state, allowedActions: [] });
    await page.readSession();
    assert.ok(page.text().includes(state === "REPORT_READY" ? "查看诊断报告" : "评分进行中"));
    assert.equal(page.nodes((node) => node.type === "button" && textContent(node) === "重试评分").length, 0);
    assert.equal(page.writes().length, 1);
    assert.deepEqual(page.announcements, state === "REPORT_READY" ? ["评分已完成，报告已就绪"] : []);
  });
}

test("练习恢复：版本冲突刷新后若服务端收回重试权限，不再发送评分请求", async (t) => {
  const page = setup(t);
  page.retry = async () => failure("STALE_REVISION", "合成权限变更。", 412);
  page.click("重试评分");
  await page.settle();
  assert.equal(page.pollers[0].refreshes, 1);
  page.read = async () => response({ ...failedSession, revision: 26, allowedActions: [] });
  await page.readSession();
  assert.equal(page.button("重试评分").props.disabled, true);
  assert.equal(page.click("重试评分"), true);
  await page.settle();
  assert.equal(page.writes().length, 1);
  assert.equal(page.pollers[0].starts, 0);
  assert.deepEqual(page.announcements, []);
});

test("练习恢复：服务端未授权 retry_score 时禁用按钮且不发送请求", async (t) => {
  const page = setup(t, { session: { ...failedSession, allowedActions: [] } });
  assert.equal(page.button("重试评分").props.disabled, true);
  assert.equal(page.click("重试评分"), true);
  await page.settle();
  assert.deepEqual(page.requests, []);
  assert.deepEqual(page.announcements, []);
});

test("练习恢复：初次查询连续失败后由用户恢复自动刷新，成功后移除错误", async (t) => {
  const page = setup(t, { session: null });
  page.pause();
  assert.ok(page.errors()[0].includes("会话状态暂不可用"));
  assert.equal(page.pollers[0].starts, 0);
  page.click("恢复自动刷新");
  page.render();
  assert.equal(page.pollers[0].starts, 1);
  assert.deepEqual(page.errors(), []);
  assert.deepEqual(page.requests, []);
  page.read = async () => response({ ...failedSession, state: "SUBMITTED", allowedActions: [] });
  await page.readSession();
  assert.ok(page.text().includes("评分进行中"));
  assert.equal(page.writes().length, 0);
});

test("练习恢复：已有会话查询暂停可恢复，恢复入口只重启已暂停的会话轮询", (t) => {
  const page = setup(t);
  page.pause();
  assert.ok(page.errors()[0].includes("自动刷新已暂停"));
  page.click("恢复自动刷新");
  page.render();
  assert.equal(page.pollers[0].starts, 1);
  assert.equal(page.pollers[1].starts, 0);
  assert.deepEqual(page.errors(), []);
  assert.deepEqual(page.requests, []);
  assert.deepEqual(page.announcements, []);
});

test("练习恢复：成功排队清除暂停提示并重启会话查询，不重启轮次查询", async (t) => {
  const page = setup(t);
  page.pause();
  page.click("重试评分");
  await page.settle();
  assert.ok(page.text().includes("评分进行中"));
  assert.deepEqual(page.errors(), []);
  assert.equal(page.pollers[0].starts, 1);
  assert.equal(page.pollers[1].starts, 0);
  assert.equal(page.writes().length, 1);
});

test("练习恢复：评分终态停止条件与手动停止不伪装网络错误", (t) => {
  const page = setup(t);
  const terminal = page.pollers[0].options.isTerminal;
  assert.equal(terminal(null), true);
  for (const state of ["REPORT_READY", "SCORE_FAILED", "ABANDONED"]) assert.equal(terminal({ state }), true);
  for (const state of ["OPEN", "SUBMITTED"]) assert.equal(terminal({ state }), false);
  for (const reason of ["terminal", "manual"]) {
    page.pause(reason);
    assert.deepEqual(page.errors(), []);
  }
  assert.deepEqual(page.requests, []);
});

test("练习恢复：缺少会话参数不暴露重试，不查询或修改其他会话", async (t) => {
  const page = setup(t, { id: null, session: null });
  assert.ok(page.text().includes("链接里缺少会话 ID"));
  assert.equal(await page.pollers[0].options.fn(), null);
  assert.equal(page.nodes((node) => node.type === "button").length, 0);
  assert.deepEqual(page.requests, []);
  assert.deepEqual(page.announcements, []);
});
