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
    "@/components/ui/Dialog": { Dialog: ({ open, title, children, footer }) => open ? [title, children, footer] : null },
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
      if (request.method === "POST" && request.path === `${sessionPath}/turns` && state.postTurn) {
        return state.postTurn();
      }
      assert.equal(request.body, null, "评分重试只能复用服务端快照，不能重新发送作答");
      if (request.method === "POST" && request.path === `${sessionPath}/submit` && state.submit) {
        return state.submit();
      }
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

const finalTurn = {
  sessionId, turnId: "final", ordinal: 3, revision: 21, state: "COMPLETE", modality: "text",
  allowedActions: [], utterances: [], studentAnswer: { text: "最后的回答" },
};
const completedSession = {
  ...openSession, revision: 21, recentTurns: [finalTurn],
  progress: { ...openSession.progress, completedTurns: 3 },
};

function finishPractice(t, draft = "最后的回答", session = openSession) {
  const page = setup(t, { session });
  page.postTurn = () => response({ ...finalTurn, state: "ROLE_PENDING", revision: 20 }, 202);
  page.submit = () => response({ ...accepted, revision: 22 }, 202);
  page.draft = () => page.nodes(node => node.type === "textarea")[0].props;
  page.draft().onChange(draft);
  page.render();
  page.click("结束并评分");
  page.render();
  return page;
}

test("主动结束回执先于末轮回执时，自动提交只执行一次，停止等待并保留原话进入报告", async t => {
  const page = finishPractice(t, "你是傻子");
  await page.settle();
  const message = "您又骂人，今天就到这里。";
  const ended = {
    ...completedSession, controlledMode: false, state: "SUBMITTED", revision: 22,
    allowedActions: ["view_status"], nextQuestion: undefined,
    recentTurns: [{ ...finalTurn, studentAnswer: {text: "你是傻子"}, roleReply: {text: message} }],
    conversationEnd: { reason: "repeated_hostility", turn: 3, message },
  };
  page.receive(ended);
  assert.match(page.text(), /你是傻子.*您又骂人.*第 3 轮.*人身攻击.*自动提交评分.*评分进行中/s);
  assert.doesNotMatch(page.text(), /正在回复|发送回答|结束并评分/);
  page.receive({ ...ended, state: "REPORT_READY", revision: 23 });
  assert.match(page.text(), /回看第 3 轮.*查看诊断报告/s);
  assert.equal(page.writes().filter(r => r.path.endsWith("/submit")).length, 0);
});

test("提前结束：草稿默认保留，继续编辑不触发写入，放弃草稿仅提交已完成的快照", async (t) => {
  const page = finishPractice(t);
  assert.match(page.text(), /提前结束可能让部分能力缺少评估依据/);
  page.click("继续编辑");
  page.render();
  assert.equal(page.draft().value, "最后的回答");
  assert.deepEqual(page.requests, []);
  page.click("结束并评分");
  page.render();
  page.click("放弃草稿并结束");
  page.click("放弃草稿并结束");
  await page.settle();
  assert.deepEqual(page.writes().map(req => [req.path, req.body, req.headers["If-Match"]]),
    [[sessionPath + "/submit", null, '"19"']]);
});

test("提前结束：空白无需二次确认，受控施测不显示覆盖提示", async (t) => {
  const page = finishPractice(t, "　 ", { ...openSession, controlledMode: true });
  await page.settle();
  assert.doesNotMatch(page.text(), /提前结束|未发送|评估依据/);
  assert.deepEqual(page.writes().map(req => req.path), [sessionPath + "/submit"]);
});

test("提前结束：只有零宽字符不算未发草稿", async (t) => {
  const page = finishPractice(t, "\u200b\u200d \ufe0f");
  await page.settle();
  assert.doesNotMatch(page.text(), /还有一条回答未发送/);
  assert.deepEqual(page.writes().map(req => req.path), [sessionPath + "/submit"]);
});

test("提前结束：等待交卷时不误报发送草稿，交卷失败仍可继续编辑", async (t) => {
  const page = finishPractice(t);
  const submit = deferred(t);
  page.submit = () => submit.promise;
  page.click("放弃草稿并结束");
  await page.settle();
  assert.match(page.text(), /正在结束/);
  assert.doesNotMatch(page.text(), /发送中/);
  submit.resolve(failure("STALE_REVISION", "请刷新"));
  await page.settle();
  assert.equal(page.draft().value, "最后的回答");
  assert.equal(page.draft().disabled, false);
  assert.deepEqual(page.writes().map(req => req.path), [sessionPath + "/submit"]);
});

test("提前结束：超长回答可以继续编辑，受控施测保留草稿操作且无评估提示", (t) => {
  const page = finishPractice(t, "字".repeat(20000), { ...openSession, controlledMode: true });
  assert.doesNotMatch(page.text(), /提前结束|评估依据/);
  assert.equal(page.button("发送后再结束").props.disabled, true);
  page.click("继续编辑");
  page.render();
  assert.equal(page.draft().value.length, 20000);
  assert.deepEqual(page.requests, []);
});

for (const order of ["turn-first", "session-first", "before-create-ack"]) {
  test(`发送后再结束：${order} 仅按本轮完成后的版本提交一次`, async (t) => {
    const page = finishPractice(t);
    const ack = deferred(t);
    page.postTurn = () => ack.promise;
    page.click("发送后再结束");
    page.click("发送后再结束");
    await page.settle();
    if (order === "before-create-ack") page.receive(completedSession);
    ack.resolve(response({ ...finalTurn, state: "ROLE_PENDING", revision: 20 }, 202));
    await page.settle();
    assert.equal(page.writes().length, 1);
    assert.deepEqual(page.writes()[0].body, { modality: "text", text: "最后的回答" });
    assert.equal(page.writes()[0].headers["If-Match"], '"19"');
    assert.ok(page.pollers[0].refreshes >= 1);
    const receiveTurn = page.pollers[1].options.onResult;
    if (order === "turn-first") receiveTurn(finalTurn);
    page.receive({ ...completedSession, sessionId: "other" });
    page.receive(openSession);
    await page.settle();
    assert.equal(page.writes().length, 1, "异会话、旧快照或仅轮次回执均不可提交");
    page.receive(completedSession);
    receiveTurn(finalTurn);
    page.receive(completedSession);
    await page.settle();
    assert.deepEqual(page.writes().map(req => [req.path, req.headers["If-Match"]]),
      [[sessionPath + "/turns", '"19"'], [sessionPath + "/submit", '"21"']]);
  });
}

test("发送后再结束：创建失败保留原稿，随后轮询不会自动提交", async (t) => {
  const page = finishPractice(t);
  page.postTurn = () => failure("STALE_REVISION", "请刷新");
  page.click("发送后再结束");
  await page.settle();
  assert.equal(page.draft().value, "最后的回答");
  page.receive(completedSession);
  await page.settle();
  assert.deepEqual(page.writes().map(req => req.path), [sessionPath + "/turns"]);
});

test("发送后再结束：交卷失败后不重发回答，也不随轮询反复交卷", async (t) => {
  const page = finishPractice(t);
  page.submit = () => failure("STALE_REVISION", "请刷新");
  page.click("发送后再结束");
  await page.settle();
  page.receive(completedSession);
  await page.settle();
  page.receive(completedSession);
  await page.settle();
  assert.equal(page.draft().value, "");
  assert.equal(page.button("结束并评分").props.disabled, false);
  assert.deepEqual(page.writes().map(req => req.path), [sessionPath + "/turns", sessionPath + "/submit"]);
});

for (const reason of ["FAILED", "DISCARDED", "interrupted", "other-turn"]) {
  test(`发送后再结束：${reason} 时撤销自动结束，迟到回执不生效`, async (t) => {
    const page = finishPractice(t);
    page.click("发送后再结束");
    await page.settle();
    if (reason === "interrupted") page.pause();
    else if (reason === "other-turn") page.receive({ ...completedSession, recentTurns: [{ ...finalTurn, turnId: "other" }] });
    else page.pollers[1].options.onResult({ ...finalTurn, state: reason });
    page.receive({ ...completedSession, revision: 22 });
    await page.settle();
    assert.deepEqual(page.writes().map(req => req.path), [sessionPath + "/turns"]);
  });
}

test("文字练习：完成最后一轮后收起空白编辑框与发送快捷键，仍可交卷", t => {
  const page = setup(t, { session: {
    ...openSession,
    progress: { ...openSession.progress, completedTurns: openSession.progress.maxCompletedTurns },
  } });
  assert.match(page.text(), /已达到轮次上限/);
  assert.doesNotMatch(page.text(), /Ctrl \+ Enter/);
  assert.equal(page.nodes(node => node.type === "textarea").length, 0);
  assert.equal(page.button("发送回答").props.disabled, true);
  assert.equal(page.button("结束并评分").props.disabled, false);
});

test("文字练习：服务器先呈现题文，空白字符不会启用提交", (t) => {
  const page = setup(t, { session: openSession });
  const draft = page.nodes(n => n.type === "textarea")[0];
  draft.props.onChange("　   ");
  page.render();
  assert.equal(page.button("发送回答").props.disabled, true);
  assert.ok(page.text().includes(openSession.nextQuestion.text));
});

test("文字练习：零宽字符不能提交，单个表情可发送，保留原始作答", async (t) => {
  const page = setup(t, { session: openSession });
  page.postTurn = () => response({ ...finalTurn, state: "ROLE_PENDING", revision: 20 }, 202);
  const input = () => page.nodes(n => n.type === "textarea")[0].props;
  for (const blank of ["\u200b", " \u200c\u200d\u2060\ufeff\ufe0f", "\u00ad\u034f"]) {
    input().onChange(blank);
    page.render();
    assert.equal(page.button("发送回答").props.disabled, true);
    assert.match(input().error, /可见字符/);
    input().onSubmit();
    await page.settle();
    assert.deepEqual(page.requests, []);
  }
  const original = " \u200b👩‍💻\n";
  for (const visible of ["🙂", original]) {
    input().onChange(visible);
    page.render();
    assert.equal(page.button("发送回答").props.disabled, false);
    assert.equal(input().error, undefined);
  }
  input().onSubmit();
  await page.settle();
  assert.deepEqual(page.writes().map(req => req.body), [{ modality: "text", text: original }]);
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
  assert.equal(page.button("发送回答").props.disabled, false);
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
  assert.equal(page.button("发送回答").props.disabled, false);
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
  assert.equal(page.button("发送回答").props.disabled, true);
  page.pollers[1].options.onResult({ ...failure, failure: undefined, allowedActions: [...failure.allowedActions, "confirm_turn"] });
  page.render();
  assert.equal(page.button("用原作答重试").props.disabled, false);
});

function submitted(stage, elapsedSeconds = 0, completedSamples = 0, plannedSamples = 2) {
  return {
    ...failedSession, ...accepted, allowedActions: [],
    scoringProgress: stage ? { stage, completedSamples, plannedSamples, elapsedSeconds } : undefined,
  };
}

test("评分进度：同一会话版本可更新阶段，追加复核会调整轮次，计时与阶段变化不重复播报", (t) => {
  const page = setup(t, { session: submitted("queued") });
  const panel = () => page.nodes(node => node.props["aria-label"] === "评分进度")[0];
  const timer = () => page.nodes(node => node.props.role === "timer")[0];
  assert.match(textContent(panel()), /已排队/);
  assert.match(textContent(timer()), /已等待 0 秒/);
  assert.equal(timer().props["aria-live"], "off");
  assert.equal(page.nodes(n => n.type === "a" && n.props.href === "/history").length, 1);
  page.receive(submitted("reviewing", 58));
  assert.match(textContent(panel()), /正在评审作答/);
  page.receive(submitted("retrying", 358, 1));
  assert.match(textContent(panel()), /正在自动重试/);
  assert.match(textContent(panel()), /已完成 1 \/ 2 次评审/);
  assert.match(textContent(timer()), /已等待 5 分 58 秒/);
  page.receive(submitted("adjudicating", 368, 2, 3));
  assert.match(textContent(panel()), /正在追加复核/);
  assert.match(textContent(panel()), /已完成 2 \/ 3 次评审/);
  assert.doesNotMatch(textContent(panel()), /%|预计|剩余/);
  page.receive(submitted("finalizing", 390, 3, 3));
  assert.match(textContent(panel()), /正在生成报告/);
  assert.match(textContent(timer()), /已等待 6 分 30 秒/);
  assert.deepEqual(page.announcements, []);
  page.receive({ ...submitted("finalizing", 390, 3, 3), state: "REPORT_READY", revision: 21 });
  assert.equal(panel(), undefined);
  assert.equal(timer(), undefined);
  assert.deepEqual(page.announcements, ["评分已完成，报告已就绪"]);
  assert.deepEqual(page.requests, []);
});

test("评分进度：旧版、未知阶段和异常数字不推算进度，终态手动重试不保留上次计时", async (t) => {
  const page = setup(t, { session: submitted() });
  for (const snapshot of [submitted(), submitted("unreleased", 52), submitted("reviewing", -1),
    submitted("reviewing", 30, 8, 2), submitted("reviewing", 30, 1, 7)]) {
    page.receive(snapshot);
    assert.match(page.text(), /评分进行中/);
    assert.doesNotMatch(page.text(), /已等待|次评审|unreleased|NaN/);
  }
  page.receive(submitted("retrying", 3630, 1));
  assert.match(page.text(), /已等待 1 小时 0 分 30 秒/);
  page.receive({ ...failedSession, revision: 21 });
  assert.doesNotMatch(page.text(), /已等待|正在自动重试/);
  page.retry = () => response({ ...accepted, revision: 22 }, 202);
  page.click("重试评分");
  await page.settle();
  assert.doesNotMatch(page.text(), /已等待|正在自动重试/);
  page.receive({ ...submitted("queued"), revision: 22 });
  assert.match(page.text(), /已等待 0 秒/);
  assert.equal(page.writes().length, 1);
});

test("评分进度：连接异常时不把旧阶段当成最新结果，恢复后只读查询", (t) => {
  const page = setup(t, { session: submitted("reviewing", 33) });
  page.pollers[0].options.onError(new TypeError("模拟断网"));
  page.render();
  assert.match(page.text(), /暂时无法更新评分进度/);
  assert.doesNotMatch(page.text(), /已等待|正在评审作答|正在自动重试/);
  page.pause();
  assert.match(page.text(), /自动刷新已暂停/);
  page.click("恢复自动刷新");
  page.render();
  assert.equal(page.pollers[0].starts, 1);
  assert.doesNotMatch(page.text(), /已等待|正在评审作答/);
  page.receive(submitted("retrying", 120, 1));
  assert.match(page.text(), /已等待 2 分 0 秒/);
  assert.doesNotMatch(page.text(), /暂时无法更新评分进度/);
  assert.deepEqual(page.writes(), []);
});

test("练习恢复：读到评分失败只展示手动入口，不自动重试或重新提交", async (t) => {
  const page = setup(t);
  assert.ok(page.text().includes("你的作答已保留，可以按原内容重新评分"));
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
  page.click("重试评分"); // 第一次请求后、按钮尚未重新渲染时。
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

test("评分进度：迟到的重试回执不能覆盖新报告，旧失败状态不能停止新一轮查询", async (t) => {
  const page = setup(t);
  const pending = deferred(t);
  page.retry = () => pending.promise;
  page.click("重试评分");
  await page.settle();
  page.receive({ ...submitted("reviewing"), revision: 21 });
  assert.equal(page.pollers[0].options.isTerminal(failedSession), false);
  assert.equal(page.pollers[0].options.isTerminal({ ...failedSession, sessionId: "other", revision: 23 }), false);
  page.receive({ ...failedSession, state: "REPORT_READY", revision: 22, allowedActions: [] });
  pending.resolve(response(accepted, 202));
  await page.settle();
  assert.match(page.text(), /查看诊断报告/);
  assert.equal(page.pollers[0].starts, 0);
  assert.deepEqual(page.announcements, ["评分已完成，报告已就绪"]);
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

test("练习恢复：升级后原评审规则不可用时保留作答，不能误导学生重试", async (t) => {
  const page = setup(t, { session: { ...failedSession, state: "SUBMITTED", allowedActions: [] } });
  page.read = async () => response({ ...failedSession, revision: 20, allowedActions: [], scoreIssue: "unsupported" });
  await page.readSession();
  assert.match(page.text(), /已保留你的作答/);
  assert.match(page.text(), /重新开始练习/);
  assert.doesNotMatch(page.text(), /重试评分|检查模型连接|无需再次作答/);
  assert.deepEqual(page.announcements, ["原评审规则已变更，评分已停止，作答已保留。"]);
  assert.equal(page.writes().length, 0);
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
  for (const state of ["REPORT_READY", "SCORE_FAILED", "ABANDONED"]) assert.equal(terminal({ ...failedSession, state }), true);
  for (const state of ["OPEN", "SUBMITTED"]) assert.equal(terminal({ ...failedSession, state }), false);
  for (const reason of ["terminal", "manual"]) {
    page.pause(reason);
    assert.deepEqual(page.errors(), []);
  }
  assert.deepEqual(page.requests, []);
});

test("练习恢复：缺少会话参数不暴露重试，不查询或修改其他会话", async (t) => {
  const page = setup(t, { id: null, session: null });
  assert.ok(page.text().includes("请选择练习任务"));
  assert.equal(await page.pollers[0].options.fn(), null);
  assert.equal(page.nodes((node) => node.type === "button").length, 0);
  assert.deepEqual(page.requests, []);
  assert.deepEqual(page.announcements, []);
});

test("两轮由不同接口返回同名型号时，练习气泡只标记实际直连的 DeepSeek 回复", (t) => {
  const turns = ["deepseek", "other-compatible"].map((actorService, i) => ({
    turnId: String(i + 1), ordinal: i + 1, state: "COMPLETE",
    studentAnswer: { text: "答复" + i }, roleReply: { text: "追问" + i, source: "role_model" },
    actorSource: "openai-compatible", actorEndpointScope: "remote", actorService, actorModelId: "deepseek-flash",
  }));
  const page = setup(t, { session: { ...openSession, recentTurns: turns } });
  assert.match(page.text(), /AI 回复 · DeepSeek API · deepseek-flash/);
  assert.match(page.text(), /AI 回复 · 远程接口 · deepseek-flash/);
  assert.equal(page.text().split("DeepSeek API").length, 2);
});

test("沉浸对话保留开场、角色和原话，追问只出现一次，受控状态隐藏提示", (t) => {
  const session = { ...openSession, scenarioStableKey: "i01", controlledMode: true,
    opening: { roleText: "请介绍一个项目。", studentHint: "不能展示的提示" },
    nextQuestion: { text: "结果如何？" },
    recentTurns: [
      { turnId: "1", ordinal: 1, question: { text: "请介绍一个项目。" }, state: "COMPLETE",
        studentAnswer: { text: "我带队做了调研。", utteranceId: "internal-id-1" },
        actorSource: "chatgpt-plan", actorModelId: "demo-model", roleReply: { text: "如何分工？" } },
      { turnId: "2", ordinal: 2, question: { text: "如何分工？" }, state: "COMPLETE",
        studentAnswer: { text: "每人负责三位客户。" }, actorSource: "script_fallback", roleReply: { text: "结果如何？" } },
      { turnId: "3", ordinal: 3, state: "DISCARDED", studentAnswer: { text: "被弃掉的作答" } },
    ],
  };
  const page = setup(t, { session });
  const messages = () => page.nodes(n => n.props["data-speaker"]);
  assert.deepEqual(messages().map(n => n.props["data-speaker"]), ["role", "self", "role", "self", "role"]);
  assert.deepEqual(messages().map(n => textContent(n)), [
    "请介绍一个项目。", "我带队做了调研。", "如何分工？", "每人负责三位客户。", "结果如何？",
  ]);
  assert.ok(page.text().includes("面试官"));
  assert.match(page.text(), /ChatGPT 订阅 · demo-model/);
  assert.match(page.text(), /预设话术/);
  assert.doesNotMatch(page.text(), /不能展示的提示|internal-id-1|被弃掉的作答/);
  page.receive({ ...session, revision: 20, state: "REPORT_READY", allowedActions: [], nextQuestion: { text: "过期题目" } });
  assert.ok(!page.text().includes("过期题目"));
});

test("评分失败只呈现本次已识别的云端原因，不展示外部消息或自动重试", t => {
  const page = setup(t, { session: { ...failedSession, scoreIssue: "deepseek_balance" } });
  assert.match(page.text(), /DeepSeek API 余额不足/);
  page.receive({ ...failedSession, revision: 20, scoreIssue: "chatgpt_usage_limit" });
  assert.match(page.text(), /ChatGPT 套餐用量暂不可用/);
  assert.doesNotMatch(page.text(), /余额不足/);
  page.receive({ ...failedSession, revision: 21, scoreIssue: "chatgpt_usage_unavailable" });
  assert.match(page.text(), /暂时无法查询 ChatGPT 套餐用量/);
  assert.doesNotMatch(page.text(), /余额不足|用量限制|授权不可用/);
  page.receive({ ...failedSession, revision: 22, scoreIssue: "unsupported" });
  assert.match(page.text(), /模型或接口不支持/);
  assert.doesNotMatch(page.text(), /用量|授权不可用/);
  page.receive({ ...failedSession, revision: 23, scoreIssue: "sk-private-sentinel" });
  assert.doesNotMatch(page.text(), /private|余额不足|套餐用量/);
  assert.equal(page.writes().length, 0);
});

test("练习中预设回复显示该轮原因，正常 AI 回复忽略残留原因", t => {
  const turn = {
    turnId: "prior", ordinal: 1, state: "COMPLETE", sessionId, modality: "text", phaseCode: openSession.phaseCode,
    roleMode: "script_fallback", actorSource: "script_fallback", actorIssue: "deepseek_balance", revision: 19,
    roleReply: { text: "请继续。", utteranceId: "role-02", source: "role_script_fallback" }, utterances: [],
  };
  const page = setup(t, { session: { ...openSession, recentTurns: [turn] } });
  assert.match(page.text(), /DeepSeek API 余额不足/);
  page.receive({ ...openSession, revision: 22, recentTurns: [{ ...turn, roleMode: "model", actorSource: "chatgpt-plan" }] });
  assert.doesNotMatch(page.text(), /余额不足/);
});

test("后台评审只接受当前登录、当前场次的新回执，重新排队和退出丢弃晚到的通知", () => {
  const notices = createSourceLoader()("lib/report-notices.ts");
  const scope = notices.reportScope("owner", "live", "");
  const pending = { sessionId, revision: 3, state: "SUBMITTED" };
  const ready = { ...pending, revision: 4, state: "REPORT_READY", scenarioStableKey: "C01", allowedActions: ["view_report"] };
  notices.trackReport(scope, { ...pending, controlledMode: true });
  assert.deepEqual(notices.reportWatches(), []);
  notices.trackReport(scope, pending);
  const [entry] = notices.reportWatches();
  notices.receiveReport(entry, { ...ready, sessionId: "other" });
  notices.receiveReport(entry, { ...ready, revision: 2 });
  assert.equal(notices.reportWatches()[0].result, undefined);
  notices.receiveReport(entry, ready);
  const [done] = notices.reportWatches();
  assert.deepEqual(done.result, { label: "C01", ready: true, href: "/report?session=" + encodeURIComponent(sessionId) });
  notices.dismissReport(done);
  notices.trackReport(scope, { ...pending, revision: 5 });
  const [second] = notices.reportWatches();
  notices.receiveReport(entry, { ...ready, revision: 6 });
  assert.equal(notices.reportWatches()[0].result, undefined);
  notices.receiveReport(second, { ...ready, revision: 6, state: "SCORE_FAILED" });
  assert.equal(notices.reportWatches()[0].result.href, "/practice?session=" + encodeURIComponent(sessionId));
  notices.trackReport(notices.reportScope("other", "live", ""), pending);
  assert.equal(notices.reportWatches().length, 1);
  assert.notEqual(notices.reportWatches()[0].scope, scope);
  const [last] = notices.reportWatches();
  notices.clearReportWatches();
  notices.receiveReport(last, ready);
  assert.deepEqual(notices.reportWatches(), []);
});

test("模型确认区分订阅与 API 真实请求限制和响应体保护", () => {
  const driver = createPageDriver();
  const { TextPlanSummary } = createSourceLoader()("components/domain/TextPlanSummary.tsx");
  const ds = { provider: "openai-compatible", deepseek: true };
  const plan = { actor: { provider: "chatgpt-plan" }, judge: ds };
  const render = () => textContent(driver.render(() => React.createElement(TextPlanSummary, { plan })));
  assert.match(render(), /订阅请求未指定温度或输出 token 上限。客户端最多读取 8 MiB 响应/);
  assert.match(render(), /4096 token，温度 0.2。客户端最多读取 512 KiB/);
  plan.actor = ds;
  assert.match(render(), /400 token，温度 0.4/);
});
