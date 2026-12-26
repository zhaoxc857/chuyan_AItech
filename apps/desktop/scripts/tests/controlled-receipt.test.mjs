import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import test from "node:test";
import { setImmediate as nextTurn } from "node:timers/promises";
import * as React from "react";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const releasePackFixture = JSON.parse(
  readFileSync(new URL("../../../../contracts/fixtures/c01-release-pack.json", import.meta.url), "utf8"),
);
const reportSampleFixture = JSON.parse(
  readFileSync(new URL("../../../../contracts/fixtures/report-receipt-sample.json", import.meta.url), "utf8"),
);

function installStorageMock(t) {
  const store = new Map();
  const prev = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    writable: true,
    value: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => {
        store.set(k, String(v));
      },
      removeItem: (k) => {
        store.delete(k);
      },
      clear: () => {
        store.clear();
      },
    },
  });
  t.after(() => {
    if (prev) Object.defineProperty(globalThis, "localStorage", prev);
    else delete globalThis.localStorage;
  });
}

function installGlobals(t, values) {
  for (const [key, value] of Object.entries(values)) {
    const descriptor = Object.getOwnPropertyDescriptor(globalThis, key);
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
    t.after(() => {
      if (descriptor) Object.defineProperty(globalThis, key, descriptor);
      else delete globalThis[key];
    });
  }
}

function makeReactMock(driver) {
  let idCounter = 0;
  return {
    ...React,
    ...driver.hooks,
    useMemo: (fn) => fn(),
    useId: () => `id-${++idCounter}`,
    useSyncExternalStore: (_sub, getSnapshot) => getSnapshot(),
  };
}

function response(body, status = 200) {
  return { status, ok: status >= 200 && status < 300, json: async () => body, header: () => null };
}

test("首次开练：登记中的快速连点不会并发授权或重复创建，失败可重试", async () => {
  const driver = createPageDriver();
  const principal = { retention: { noticeVersion: "1" }, consents: [] };
  const calls = [];
  const pending = [];
  let created = 0;
  const auth = {
    getPrincipal: () => principal,
    async setConsent(purpose) {
      calls.push(purpose);
      await new Promise((resolve, reject) => pending.push({ resolve, reject }));
      principal.consents.push({ purpose, granted: true });
    },
  };
  const load = createSourceLoader({ mocks: {
    react: makeReactMock(driver),
    "@/stores/auth": { auth, useAuth: () => ({ principal }) },
    "@/lib/announcer": { announce() {} },
  } });
  const { ConsentGate } = load("components/domain/ConsentGate.tsx");
  const Page = () => React.createElement(ConsentGate, {
    purposes: ["training_notice", "text_egress"], onGranted: () => created++,
  });
  const gate = () => driver.render(Page);
  const render = () => findNodes(gate(), n => n.type === "button");
  const [first, second] = render();
  first.props.onClick();
  second.props.onClick();
  assert.deepEqual(calls, ["training_notice"]);
  assert.ok(render().every(button => button.props.disabled));
  pending.shift().reject(new Error("请重试"));
  await nextTurn();
  assert.match(textContent(gate()), /未能确认登记结果，请重试/);
  assert.equal(created, 0);
  assert.equal(render()[0].props.disabled, false);
  render()[0].props.onClick();
  pending.shift().resolve();
  await nextTurn();
  assert.equal(created, 0);
  const [remaining] = render();
  remaining.props.onClick();
  remaining.props.onClick();
  pending.shift().resolve();
  await nextTurn();
  assert.deepEqual(calls, ["training_notice", "training_notice", "text_egress"]);
  assert.equal(created, 1);
});

test("catalog 页：Form A / Form B 仅以非聚焦徽标展示，不改变按钮顺序", () => {
  const driver = createPageDriver();
  const scenarios = [
    {
      scenarioStableKey: "i01",
      scenarioTitle: "结构化面试 A",
      releaseId: "rel-i01",
      roleName: "面试官",
      summary: "s1",
      goal: "g1",
      estimatedMinutes: 8,
      modalitySupport: { text: true, voice: false },
      dimensionCodes: ["D1", "D2", "D3"],
      publishedAt: "2026-11-30T00:00:00Z",
    },
    {
      scenarioStableKey: "c01",
      scenarioTitle: "解释项目延期",
      releaseId: "rel-c01",
      roleName: "客户方代表",
      summary: "s2",
      goal: "g2",
      estimatedMinutes: 8,
      modalitySupport: { text: true, voice: true },
      dimensionCodes: ["D4", "D5", "D6"],
      publishedAt: "2026-11-30T00:00:00Z",
    },
    {
      scenarioStableKey: "i02",
      scenarioTitle: "结构化面试 B",
      releaseId: "rel-i02",
      roleName: "面试官",
      summary: "s3",
      goal: "g3",
      estimatedMinutes: 8,
      modalitySupport: { text: true, voice: false },
      dimensionCodes: ["D1", "D2", "D3"],
      publishedAt: "2026-11-30T00:00:00Z",
    },
    {
      scenarioStableKey: "p01",
      scenarioTitle: "项目管理协同",
      releaseId: "rel-p01",
      roleName: "项目经理",
      summary: "s4",
      goal: "g4",
      estimatedMinutes: 8,
      modalitySupport: { text: true, voice: false },
      dimensionCodes: ["D4", "D5", "D6"],
      publishedAt: "2026-11-30T00:00:00Z",
    },
  ];
  const loadSource = createSourceLoader({
    mocks: {
      react: makeReactMock(driver),
      "next/navigation": { useSearchParams: () => new URLSearchParams() },
      "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
      "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: () => ({ data: { items: scenarios, nextCursor: null }, loading: false, error: null, reload: () => {} }),
      },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "tok", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => response({}) },
      "@/lib/announcer": { announce: () => {} },
    },
  });
  const Page = loadSource("app/catalog/page.tsx").default;
  const tree = driver.render(Page);
  const text = textContent(tree);
  assert.ok(text.includes("等值卷 A"));
  assert.ok(text.includes("等值卷 B"));
  const links = findNodes(tree, (n) => n.type === "a" && textContent(n) === "查看任务");
  assert.equal(links.length, 4);
  assert.equal(
    findNodes(tree, (n) => n.type === "button" && textContent(n).includes("等值卷")).length,
    0,
    "等值卷徽标不能成为可聚焦按钮",
  );
});

test("scenario 页：对话与评审来源独立展示，受控施测隐藏提示并传递 URL 参数", () => {
  function mountScenario(stableKey, caps = null, mode = "mock") {
    const driver = createPageDriver();
    const pushed = [];
    const scenarioDetail = {
      scenarioStableKey: stableKey,
      scenarioTitle: `任务 ${stableKey}`,
      releaseId: `rel-${stableKey}`,
      summary: "摘要",
      goal: "目标",
      publicConstraints: ["约束 1"],
      role: { name: "王经理", summary: "角色" },
      opening: {
        roleText: "为什么延期？",
        phaseCode: "impact_ack",
        studentHint: "作答提示：先共情再给方案",
      },
      phases: [{ code: "impact_ack", name: "影响澄清", objective: "对齐" }],
      modalitySupport: { text: true, voice: true },
      estimatedMinutes: 8,
      maxCompletedTurns: 6,
      minCompletedTurns: 2,
      rubricSummary: { dimensions: [
        { code: "D1", name: "沟通", requiredMetrics: 2 },
        { code: "D2", name: "协作", requiredMetrics: ["D2.1", "D2.2", "D2.3"] },
      ] },
      consentRequirements: [],
      publishedAt: "2026-11-30T00:00:00Z",
    };
    const loadSource = createSourceLoader({
      mocks: {
        react: makeReactMock(driver),
        "next/navigation": {
          useSearchParams: () => new URLSearchParams({ id: stableKey }),
          useRouter: () => ({ push: (url) => pushed.push(url) }),
        },
        "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
        "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
        "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
        "@/hooks/useAsyncResource": {
          useAsyncResource: (_load, deps) => ({
            data: deps.length ? scenarioDetail : caps, loading: false, error: null, reload: () => {},
          }),
        },
        "@/lib/settings": {
          apiMode: () => mode,
          getApiBaseUrl: () => "/api/v1",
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
        "@/lib/mock/db": { getToken: () => "tok", setToken: () => {} },
        "@/lib/mock": { mockRequest: () => response({}) },
      },
    });
    const Page = loadSource("app/scenario/page.tsx").default;
    let tree = driver.render(Page);
    return {
      pushed,
      render() {
        tree = driver.render(Page);
      },
      text: () => textContent(tree),
      nodes: (predicate) => findNodes(tree, predicate),
    };
  }

  const c01 = mountScenario("c01");
  assert.match(c01.text(), /沟通 · 2 项必需指标/);
  assert.match(c01.text(), /协作 · 3 项必需指标/);
  assert.doesNotMatch(c01.text(), /D2\.1/);
  assert.match(c01.text(), /AI 对话本机模拟作答评审本机模拟/);
  const mixed = mountScenario("c01", { textProviders: { actor: "openai-compatible", judge: "mock" } }, "live");
  assert.match(mixed.text(), /AI 对话已配置的 API 服务作答评审本机模拟/);
  assert.match(mixed.text(), /模拟评分仅供练习参考/);
  assert.equal(mixed.nodes((n) => n.props.href === "/account#model-connections").length, 1);
  const subscription = { provider: "chatgpt-plan" };
  const plan = mountScenario("c01", { textProviders: { actor: "chatgpt-plan", judge: "chatgpt-plan" },
    textPlan: { actor: subscription, judge: subscription, planId: "2".repeat(64) } }, "live");
  assert.match(plan.text(), /AI 对话ChatGPT 套餐.*作答评审ChatGPT 套餐/);
  assert.doesNotMatch(plan.text(), /模拟评分仅供练习参考|研究用途|正式研究/);
  assert.match(plan.text(), /个人成长对比/);
  plan.nodes((n) => n.type === "button" && n.props.role === "switch")[0].props.onClick();
  plan.render();
  assert.match(plan.text(), /不接受 ChatGPT 套餐评审/);
  assert.match(plan.text(), /仍可练习/);
  assert.doesNotMatch(plan.text(), /先共情再给方案|对齐/);
  assert.ok(!plan.nodes((n) => n.type === "button" && textContent(n) === "开始文字练习")[0].props.disabled);
  const apiPage = mountScenario("i02", { textProviders: { actor: "mock", judge: "openai-compatible" } }, "live");
  apiPage.nodes((n) => n.type === "button" && n.props.role === "switch")[0].props.onClick();
  apiPage.render();
  assert.match(apiPage.text(), /尚未指定研究分组/);
  const apiSelect = (i, value) => {
    apiPage.nodes((n) => n.type === "select")[i].props.onChange({ target: { value } });
    apiPage.render();
  };
  apiSelect(0, "intervention");
  assert.match(apiPage.text(), /正式研究仍需核验/);
  apiSelect(2, "form_a");
  assert.match(apiPage.text(), /等值卷 B，当前卷别不匹配/);
  apiSelect(1, "practice");
  assert.match(apiPage.text(), /日常施测.*不能纳入正式研究/);
  const textPlan = {
    actor: { provider: "openai-compatible", modelId: "deepseek-flash", serviceOrigin: "https://api.deepseek.com", deepseek: true, testStatus: "connected" },
    judge: { provider: "openai-compatible", modelId: "deepseek-v4-pro", serviceOrigin: "https://gateway.example", testStatus: "rate_limited" },
    planId: "1".repeat(64),
  };
  const paired = mountScenario("c01", { textPlan, textProviders: { actor: "openai-compatible", judge: "openai-compatible" } }, "live");
  assert.match(paired.text(), /DeepSeek API.*deepseek-flash.*上次测试通过/);
  assert.match(paired.text(), /作答评审.*gateway\.example.*deepseek-v4-pro.*额度/);
  assert.equal(paired.text().split("DeepSeek API").length, 2, "不将同名网关标为官方服务");
  for (const label of ["开始文字练习", "开始语音练习"]) {
    const start = paired.nodes((n) => n.type === "button" && textContent(n) === label)[0];
    assert.ok(!start.props.disabled);
    start.props.onClick();
    const search = new URL(paired.pushed.at(-1), "https://example.invalid").searchParams;
    assert.equal(search.get("textPlan"), textPlan.planId);
    assert.doesNotMatch(search.toString(), /gateway|deepseek/);
  }
  const stopped = mountScenario("c01", { textPlan: { ...textPlan, planId: undefined, actor: { provider: "unavailable" } },
    textProviders: { actor: "unavailable", judge: "openai-compatible" } }, "live");
  assert.ok(stopped.nodes((n) => n.type === "button" && textContent(n) === "开始文字练习")[0].props.disabled);
  assert.match(stopped.text(), /重新读取模型/);
  const legacy = mountScenario("c01", { storageAvailable: true }, "live");
  assert.match(legacy.text(), /AI 对话尚未确认作答评审尚未确认/);
  assert.ok(c01.text().includes("作答提示：先共情再给方案"));
  findNodes(c01.nodes(() => true), (n) => n.type === "button" && textContent(n) === "开始文字练习")[0].props.onClick();
  assert.equal(c01.pushed[0], "/practice?session=new&scenario=c01&release=rel-c01&modality=text");

  const sw = c01.nodes((n) => n.type === "button" && n.props.role === "switch")[0];
  assert.equal(sw.props["aria-checked"], false);
  sw.props.onClick();
  c01.render();

  const textControlled = c01.text();
  assert.match(textControlled, /模拟评分仅供演示.*不能纳入正式研究/);
  assert.equal(textControlled.includes("作答提示：先共情再给方案"), false, "受控模式应隐藏 studentHint");
  assert.equal(textControlled.includes("隐藏判据"), false, "受控模式不应包含「隐藏判据」");

  const selects = c01.nodes((n) => n.type === "select");
  assert.equal(selects.length, 3);
  assert.equal(selects[2].props.value, "form_a", "c01 自动推荐 form_a");
  selects[0].props.onChange({ target: { value: "intervention" } });
  selects[1].props.onChange({ target: { value: "T4" } });
  c01.render();

  c01.nodes((n) => n.type === "button" && textContent(n) === "开始文字练习")[0].props.onClick();
  assert.equal(
    c01.pushed[1],
    "/practice?session=new&scenario=c01&release=rel-c01&modality=text&controlled=1&arm=intervention&timepoint=T4&form=form_a",
  );

  const p01 = mountScenario("p01");
  p01.nodes((n) => n.type === "button" && n.props.role === "switch")[0].props.onClick();
  p01.render();
  assert.equal(p01.nodes((n) => n.type === "select")[2].props.value, "form_b", "p01 自动推荐 form_b");
});

test("practice 页：受控模式隐藏提示且禁止出现实时提示文案，非受控保留提示", async (t) => {
  for (const controlled of [false, true]) {
    const driver = createPageDriver();
    const session = {
      schemaVersion: "1.0.0",
      sessionId: "sess-ctrl-1",
      principalKind: "account",
      scenarioStableKey: "c01",
      scenarioTitle: "解释项目延期",
      releaseId: "rel-c01",
      state: "OPEN",
      revision: 1,
      modality: "text",
      phaseCode: "impact_ack",
      opening: {
        roleText: "为什么项目延期？",
        phaseCode: "impact_ack",
        studentHint: controlled ? "" : "常规练习提示",
      },
      allowedActions: ["create_turn", "view_status"],
      progress: {
        completedTurns: 0,
        maxCompletedTurns: 6,
        minCompletedTurns: 2,
        currentPhaseCode: "impact_ack",
        phases: [{ code: "impact_ack", name: "影响澄清", status: "active" }],
        canSubmit: false,
        pendingTurn: null,
      },
      recentTurns: [],
      latestRoleMode: "model",
      createdAt: "2026-11-30T00:00:00Z",
      updatedAt: "2026-11-30T00:00:00Z",
      expiresAt: "2026-12-01T00:00:00Z",
      links: { statusUrl: "/api/v1/sessions/sess-ctrl-1" },
      controlledMode: controlled,
      studyArm: controlled ? "intervention" : null,
      timepoint: controlled ? "T0" : null,
      formId: controlled ? "form_a" : null,
    };
    const loadSource = createSourceLoader({
      mocks: {
        react: makeReactMock(driver),
        "next/navigation": {
          useSearchParams: () => new URLSearchParams({ session: session.sessionId }),
          useRouter: () => ({ push: () => {}, replace: () => {} }),
        },
        "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
        "@/components/shell/PageHeader": { PageHeader: () => null },
        "@/components/domain/AnswerComposer": { AnswerComposer: () => null },
        "@/components/ui/Dialog": { Dialog: () => null },
        "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
        "@/hooks/usePolling": {
          usePolling: (opts) => ({
            start: () => opts.onResult(session),
            stop: () => {},
            pollNow: () => {},
          }),
        },
        "@/lib/settings": {
          apiMode: () => "mock",
          getApiBaseUrl: () => "/api/v1",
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
        "@/lib/mock/db": { getToken: () => "tok", setToken: () => {} },
        "@/lib/mock": { mockRequest: () => response({}) },
        "@/lib/announcer": { announce: () => {} },
      },
    });
    const Page = loadSource("app/practice/page.tsx").default;
    let pollOpts;
    // 重新用捕获 onResult 的 hook
    const driver2 = createPageDriver();
    const loadSource2 = createSourceLoader({
      mocks: {
        react: makeReactMock(driver2),
        "next/navigation": {
          useSearchParams: () => new URLSearchParams({ session: session.sessionId }),
          useRouter: () => ({ push: () => {}, replace: () => {} }),
        },
        "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
        "@/components/shell/PageHeader": { PageHeader: () => null },
        "@/components/domain/AnswerComposer": { AnswerComposer: () => null },
        "@/components/ui/Dialog": { Dialog: () => null },
        "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
        "@/hooks/usePolling": {
          usePolling: (opts) => {
            if (!pollOpts) pollOpts = opts;
            return { start: () => {}, stop: () => {}, pollNow: () => {} };
          },
        },
        "@/lib/settings": {
          apiMode: () => "mock",
          getApiBaseUrl: () => "/api/v1",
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
        "@/lib/mock/db": { getToken: () => "tok", setToken: () => {} },
        "@/lib/mock": { mockRequest: () => response({}) },
        "@/lib/announcer": { announce: () => {} },
      },
    });
    const Page2 = loadSource2("app/practice/page.tsx").default;
    assert.ok(Page);
    driver2.render(Page2);
    pollOpts.onResult(session);
    const tree = driver2.render(Page2);
    const text = textContent(tree);
    if (controlled) {
      assert.ok(text.includes("受控施测模式"));
      assert.ok(text.includes("等值卷 A"));
      assert.ok(text.includes("T0"));
      assert.equal(text.includes("提示："), false);
      for (const forbidden of ["实时评分提示", "studentHint", "隐藏判据"]) {
        assert.equal(text.includes(forbidden), false, `受控模式禁止出现 ${forbidden}`);
      }
    } else {
      assert.equal(text.includes("受控施测模式"), false);
      assert.ok(text.includes("开场提示") && text.includes("常规练习提示"));
    }
  }
  await t.test("practice 页仅在 controlled=1 时向 POST /sessions 发送受控字段", async () => {
    const requests = [];
    const loadSource = createSourceLoader({
      mocks: {
        "@/lib/settings": {
          apiMode: () => "mock",
          getApiBaseUrl: () => "/api/v1",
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
        "@/lib/mock/db": { getToken: () => "tok", setToken: () => {} },
        "@/lib/mock": {
          mockRequest: (req) => {
            requests.push(req);
            if (req.path === "/auth/csrf") {
              return response({ csrfToken: "c", headerName: "X-CSRF-Token" });
            }
            return response({ sessionId: "s1", phaseCode: "p1", progress: { phases: [{ code: "p1", name: "一" }] } }, 201);
          },
        },
      },
    });
    const { api } = loadSource("api/client.ts");
    await api.createSession({ scenarioId: "c01", releaseId: "r1", modality: "text" });
    await api.createSession({
      scenarioId: "c01",
      releaseId: "r1",
      modality: "text",
      controlledMode: true,
      studyArm: "control",
      timepoint: "T4",
      formId: "form_a",
    });
    const postBodies = requests.filter((r) => r.method === "POST").map((r) => r.body);
    assert.deepEqual(postBodies[0], { scenarioId: "c01", releaseId: "r1", modality: "text" });
    assert.deepEqual(postBodies[1], {
      scenarioId: "c01",
      releaseId: "r1",
      modality: "text",
      controlledMode: true,
      studyArm: "control",
      timepoint: "T4",
      formId: "form_a",
    });
  });
});

test("研究授权重签使用当前展示的告知版本，不沿用历史的旧版本", async () => {
  const sent = [];
  const principal = {
    id: "u-renew", retention: { noticeVersion: "1.0.0" },
    consents: [{ purpose: "research_participation", granted: true, noticeVersion: "0.9.0" }],
  };
  const load = createSourceLoader({ mocks: {
    "@/api/client": { api: {
      me: async () => structuredClone(principal),
      putConsent: async (purpose, input) => {
        sent.push({ purpose, ...input });
        Object.assign(principal.consents[0], input);
      },
    } },
  } });
  const { auth } = load("stores/auth.ts");
  await auth.init();
  await auth.setConsent("research_participation", true);
  assert.deepEqual(sent, [{ purpose: "research_participation", granted: true, noticeVersion: "1.0.0" }]);
  assert.equal(auth.getPrincipal().consents[0].noticeVersion, "1.0.0");
});

test("report 页：隔离的研究回执包导出、403 ConsentGate 恢复与既有脱敏报告隔离", async (t) => {
  const driver = createPageDriver();
  const state = {
    requests: [],
    saves: [],
    mode: "ok",
    consentsGranted: false,
    version: "0.9.0",
  };
  installGlobals(t, {
    window: {
      __TAURI__: {
        core: {
          invoke(command, args) {
            assert.equal(command, "save_json_file");
            state.saves.push(args);
            return Promise.resolve(true);
          },
        },
      },
    },
    document: { createElement: () => assert.fail("不应触发浏览器下载") },
    fetch: () => assert.fail("不应发起真实网络请求"),
  });
  const receiptPayload = {
    schemaVersion: "research-receipt.v1",
    exportedAt: "2026-11-30T00:00:00Z",
    integrity: { algorithm: "sha256-jcs", payloadDigest: "a".repeat(64) },
    payload: {
      packageId: "pkg-1",
      studyPseudonym: "P-001",
      studyArm: "intervention",
      timepoint: "T0",
      formId: "form_a",
      controlledMode: true,
      sessions: [],
    },
  };
  const report = {
    ...reportSampleFixture,
    sessionId: "sess-rep-1",
    scenarioStableKey: "c01",
    generatedBy: { ...reportSampleFixture.generatedBy, judgeProvider: "chatgpt-plan", providerProfileId: "plan" },
    comparisonKey: { ...reportSampleFixture.comparisonKey, providerProfileId: "plan" },
    criteria: [],
    dimensions: [],
  };
  const loadSource = createSourceLoader({
    mocks: {
      react: makeReactMock(driver),
      "next/navigation": { useSearchParams: () => new URLSearchParams({ session: report.sessionId }) },
      "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
      "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
      "@/components/domain/ChartContainer": { ChartContainer: () => null },
      "@/components/domain/charts/DimensionRadar": { DimensionRadar: () => null },
      "@/components/domain/CriterionCard": { CriterionCard: () => null },
      "@/components/ui/Dialog": {
        Dialog: ({ open, title, children, footer }) =>
          open ? React.createElement("div", { role: "dialog", "aria-label": title }, children, footer) : null,
      },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: (_load, deps) => {
          if (deps[0] === "progress") return { data: null, loading: false, error: null, reload: () => {} };
          if (deps[0] === report.sessionId) return { data: report, loading: false, error: null, reload: () => {} };
          return { data: [], loading: false, error: null, reload: () => {} };
        },
      },
      "@/stores/auth": {
        auth: {
          getPrincipal: () => ({
            id: "u1",
            kind: "account",
            handle: "real-user-handle-do-not-prefill",
            consents: [
              { purpose: "research_participation", granted: state.consentsGranted, noticeVersion: state.version },
            ],
            retention: { noticeVersion: "1.0.0" },
          }),
          setConsent: async (_p, granted) => {
            state.consentsGranted = granted;
            state.version = "1.0.0";
          },
        },
        useAuth: () => ({
          principal: {
            id: "u1",
            kind: "account",
            handle: "real-user-handle-do-not-prefill",
            consents: [
              { purpose: "research_participation", granted: state.consentsGranted, noticeVersion: state.version },
            ],
            retention: { noticeVersion: "1.0.0" },
          },
        }),
      },
      "@/lib/announcer": { announce: () => {} },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "tok", setToken: () => {} },
      "@/lib/mock": {
        mockRequest: (req) => {
          state.requests.push(req);
          if (state.mode === "consent") {
            return response({ code: "CONSENT_REQUIRED", message: "需要研究参与同意。", requestId: "r1", retryable: false }, 403);
          }
          if (state.mode === "not_ready") {
            return response({ code: "REPORT_NOT_READY", message: "报告未就绪。", requestId: "r2", retryable: false }, 409);
          }
          return response(receiptPayload, 200);
        },
      },
    },
  });
  const Page = loadSource("app/report/page.tsx").default;
  let tree = driver.render(Page);
  const rerender = () => {
    tree = driver.render(Page);
  };
  const findBtn = (label) => findNodes(tree, (n) => n.type === "button" && textContent(n) === label)[0];

  assert.ok(findBtn("下载脱敏报告"));
  findBtn("导出研究回执包").props.onClick();
  rerender();

  const dialog = findNodes(tree, (n) => n.props.role === "dialog")[0];
  assert.ok(dialog);
  assert.match(textContent(dialog), /不接受 ChatGPT 套餐评审.*不能纳入正式研究/);
  const input = findNodes(tree, (n) => n.type === "input")[0];
  assert.equal(input.props.value, "", "studyPseudonym 绝对不能预填账号 handle");
  assert.equal(input.props.placeholder, "例如：P-001");
  const selects = findNodes(tree, (n) => n.type === "select");
  assert.equal(selects[2].props.value, "form_a", "c01 报告默认推荐 form_a");

  const agree = "同意「研究采集同意（可选）」";
  assert.equal(findBtn("确认导出回执包").props.disabled, true);
  state.consentsGranted = true; // 旧版本授权仍需重新确认
  rerender();
  assert.equal(findBtn("确认导出回执包").props.disabled, true);
  findBtn(agree).props.onClick();
  await nextTurn();
  rerender();
  assert.equal(state.requests.length, 0, "授权操作本身不触发导出");
  assert.equal(findBtn("确认导出回执包").props.disabled, false);
  // 403 CONSENT_REQUIRED -> 缓存仍显示同意时也必须能重新授权
  state.mode = "consent";
  findBtn("确认导出回执包").props.onClick();
  await nextTurn();
  rerender();
  assert.ok(textContent(tree).includes("研究采集同意"));
  assert.equal(findBtn("确认导出回执包").props.disabled, true);
  assert.equal(textContent(tree).includes("文本外发"), false);
  assert.equal(state.saves.length, 0);
  findBtn(agree).props.onClick();
  await nextTurn();
  rerender();

  // 409 REPORT_NOT_READY
  state.mode = "not_ready";
  findBtn("确认导出回执包").props.onClick();
  await nextTurn();
  rerender();
  assert.ok(textContent(tree).includes("报告未就绪"));

  // 200 导出成功
  state.mode = "ok";
  input.props.onChange({ target: { value: "P-001" } });
  selects[0].props.onChange({ target: { value: "intervention" } });
  selects[1].props.onChange({ target: { value: "T0" } });
  rerender();
  findBtn("确认导出回执包").props.onClick();
  await nextTurn();
  rerender();

  const lastReq = state.requests.at(-1);
  assert.equal(lastReq.method, "GET");
  assert.equal(lastReq.path, "/sessions/sess-rep-1/research-receipt");
  assert.equal(lastReq.query.get("studyPseudonym"), "P-001");
  assert.equal(lastReq.query.get("studyArm"), "intervention");
  assert.equal(lastReq.query.get("timepoint"), "T0");
  assert.equal(lastReq.query.get("formId"), "form_a");
  assert.equal(state.saves.length, 1);
  assert.equal(state.saves[0].filename, "P-001.career-sim-receipt.json");
  assert.deepEqual(JSON.parse(state.saves[0].contents), receiptPayload);
});

test("history 页：仅在有 REPORT_READY 时启用导出研究回执包，支持等值卷快选与批量导出", async (t) => {
  const driver = createPageDriver();
  const consent = { purpose: "research_participation", granted: false, noticeVersion: "1.0.0" };
  const principal = { id: "u-history", handle: "secret-user", consents: [consent], retention: { noticeVersion: "1.0.0" } };
  const state = {
    requests: [],
    saves: [],
    rows: [
      {
        sessionId: "22222222-2222-4222-8222-222222222201",
        scenarioStableKey: "i01",
        scenarioTitle: "面试 A",
        state: "REPORT_READY",
        revision: 4,
        quality: "complete",
        overallScore: 80,
        createdAt: "2026-11-30T01:00:00Z",
        updatedAt: "2026-11-30T01:05:00Z",
        hasReport: true,
      },
      {
        sessionId: "22222222-2222-4222-8222-222222222202",
        scenarioStableKey: "c01",
        scenarioTitle: "客户沟通 A",
        state: "REPORT_READY",
        revision: 4,
        quality: "complete",
        overallScore: 76,
        createdAt: "2026-11-30T02:00:00Z",
        updatedAt: "2026-11-30T02:05:00Z",
        hasReport: true,
      },
      {
        sessionId: "22222222-2222-4222-8222-222222222203",
        scenarioStableKey: "p01",
        scenarioTitle: "未评分会话",
        state: "SUBMITTED",
        revision: 2,
        overallScore: null,
        createdAt: "2026-11-30T03:00:00Z",
        updatedAt: "2026-11-30T03:05:00Z",
        hasReport: false,
      },
    ],
  };
  installGlobals(t, {
    window: {
      __TAURI__: {
        core: {
          invoke(command, args) {
            assert.equal(command, "save_json_file");
            state.saves.push(args);
            return Promise.resolve(true);
          },
        },
      },
    },
    fetch: () => assert.fail("不应发起真实网络请求"),
  });
  const loadSource = createSourceLoader({
    mocks: {
      react: makeReactMock(driver),
      "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
      "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
      "@/components/domain/HistorySessionNavigation": { HistorySessionNavigation: () => null },
      "@/components/ui/Dialog": {
        Dialog: ({ open, title, children, footer }) =>
          open ? React.createElement("div", { role: "dialog", "aria-label": title }, children, footer) : null,
      },
      "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
      "@/hooks/useAsyncResource": {
        useAsyncResource: () => ({ data: { items: state.rows, nextCursor: null }, loading: false, error: null, reload: () => {} }),
      },
      "@/stores/auth": {
        auth: { getPrincipal: () => principal, setConsent: async (_, granted) => { consent.granted = granted; } },
        useAuth: () => ({ principal }),
      },
      "@/lib/announcer": { announce: () => {} },
      "@/lib/settings": { apiMode: () => "mock", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "tok", setToken: () => {} },
      "@/lib/mock": {
        mockRequest: (req) => {
          state.requests.push(req);
          if (req.path === "/auth/csrf") return response({ csrfToken: "csrf-hist", headerName: "X-CSRF-Token" });
          return response({ schemaVersion: "research-receipt.v1", exportedAt: "2026-11-30T00:00:00Z", integrity: { algorithm: "sha256-jcs", payloadDigest: "b".repeat(64) }, payload: { packageId: "p", studyPseudonym: "P-002", studyArm: "unspecified", timepoint: "T0", formId: "form_a", controlledMode: true, sessions: [] } }, 200);
        },
      },
    },
  });
  const Page = loadSource("app/history/page.tsx").default;
  let tree = driver.render(Page);
  const rerender = () => {
    tree = driver.render(Page);
  };
  const findBtn = (label) => findNodes(tree, (n) => n.type === "button" && textContent(n) === label)[0];

  assert.equal(findBtn("导出研究回执包").props.disabled, false);
  findBtn("导出研究回执包").props.onClick();
  rerender();

  // 默认选中 1 条，先走单条 GET
  assert.equal(findBtn("确认导出回执包").props.disabled, true);
  findBtn("同意「研究采集同意（可选）」").props.onClick();
  await nextTurn();
  rerender();
  assert.equal(state.requests.length, 0);
  assert.equal(findBtn("确认导出回执包").props.disabled, false);
  findBtn("确认导出回执包").props.onClick();
  await nextTurn();
  rerender();
  assert.equal(state.requests.at(-1).method, "GET");
  assert.equal(state.requests.at(-1).path, "/sessions/22222222-2222-4222-8222-222222222201/research-receipt");

  // 重新打开并选用最近等值卷 A（2 份）-> POST /research-receipts
  findBtn("导出研究回执包").props.onClick();
  rerender();
  findBtn("选用最近等值卷 A（2 份）").props.onClick();
  rerender();
  findNodes(tree, (n) => n.type === "input" && n.props.type !== "checkbox")[0].props.onChange({ target: { value: "P-002" } });
  rerender();
  findBtn("确认导出回执包").props.onClick();
  await nextTurn();
  rerender();

  const batchReq = state.requests.at(-1);
  assert.equal(batchReq.method, "POST");
  assert.equal(batchReq.path, "/research-receipts");
  assert.equal(batchReq.headers["X-CSRF-Token"], "csrf-hist");
  assert.ok(batchReq.headers["Idempotency-Key"]);
  assert.deepEqual(batchReq.body.sessionIds, [
    "22222222-2222-4222-8222-222222222201",
    "22222222-2222-4222-8222-222222222202",
  ]);
  assert.equal(batchReq.body.formId, "form_a");
  assert.equal(batchReq.body.studyPseudonym, "P-002");
  assert.equal(state.saves.at(-1).filename, "P-002.career-sim-receipt.json");

  findBtn("导出研究回执包").props.onClick();
  rerender();
  findBtn("确认导出回执包").props.onClick();
  consent.granted = false;
  await nextTurn();
  rerender();
  assert.equal(state.saves.length, 2, "响应到达前撤回，不能再交给本地文件保存");
  assert.equal(findBtn("确认导出回执包").props.disabled, true);
  findBtn("同意「研究采集同意（可选）」").props.onClick();
  await nextTurn();
  rerender();
  const stale = findBtn("确认导出回执包").props.onClick;
  consent.granted = false;
  const before = state.requests.length;
  stale();
  await nextTurn();
  rerender();
  assert.equal(state.requests.length, before, "旧回调不能在撤销后继续导出");
  assert.equal(findBtn("确认导出回执包").props.disabled, true);

  // 0 个 REPORT_READY 时禁用
  state.rows = [state.rows[2]];
  rerender();
  assert.equal(findBtn("导出研究回执包").props.disabled, true);
});

test("mock 层：受控模式隐藏 hint 且 research-receipt 校验所有权/就绪态/PII/幂等与 JCS SHA-256", async (t) => {
  installStorageMock(t);
  const loadSource = createSourceLoader({
    mocks: {
      "../../../../../contracts/fixtures/c01-release-pack.json": releasePackFixture,
      "../../../../../contracts/fixtures/report-receipt-sample.json": reportSampleFixture,
    },
  });
  const db = loadSource("lib/mock/db.ts");
  const { handleMockRequest, MockHttpError } = loadSource("lib/mock/handlers.ts");

  db.resetState();
  const principal = db.createPrincipal("account", "tester-alice", "pw-123456");
  const token = db.issueToken(principal.id);
  const csrf = db.csrfForSession(token);
  const other = db.createPrincipal("account", "tester-bob", "pw-123456");
  const otherToken = db.issueToken(other.id);

  const req = (method, path, body = null, extraHeaders = {}, query = new URLSearchParams(), tok = token) =>
    handleMockRequest({
      method,
      path,
      query,
      body,
      headers: {
        "x-mock-session": tok,
        "x-csrf-token": csrf,
        "idempotency-key": `k-${Math.random().toString(36).slice(2)}`,
        ...extraHeaders,
      },
    });

  // 0. 授予训练告知与文本外发同意
  req("PUT", "/me/consents/training_notice", { granted: true, noticeVersion: "1.0.0" });
  req("PUT", "/me/consents/text_egress", { granted: true, noticeVersion: "1.0.0" });

  // 1. POST /sessions controlledMode=true 隐藏 studentHint
  const created = req("POST", "/sessions", {
    scenarioId: "c01",
    releaseId: db.RELEASE_ID,
    modality: "text",
    controlledMode: true,
    studyArm: "intervention",
    timepoint: "T0",
    formId: "form_a",
  });
  assert.equal(created.status, 201);
  assert.equal(created.body.controlledMode, true);
  assert.equal(created.body.opening.studentHint, "");
  assert.equal(created.body.studyArm, "intervention");
  const sid = created.body.sessionId;
  assert.equal(req("GET", `/sessions/${sid}`).body.opening.studentHint, "");

  // 2. OPEN 会话导出研究回执 -> 409 REPORT_NOT_READY
  assert.throws(
    () => req("GET", `/sessions/${sid}/research-receipt`),
    (err) => err instanceof MockHttpError && err.status === 409 && err.code === "REPORT_NOT_READY",
  );

  // 3. 构造已就绪会话（含声学指标）与第二条受控会话
  const st = db.getState();
  const s1 = st.sessions[sid];
  s1.turns.push({
    turnId: "t-1",
    sessionId: sid,
    ordinal: 1,
    state: "COMPLETE",
    modality: "voice",
    roleMode: "model",
    phaseCode: "impact_ack",
    question: { probeKey: "p1", text: "请说明影响", source: "model" },
    utterances: [
      {
        utteranceId: "u-1",
        role: "student",
        text: "先对齐影响并给出缓冲方案。",
        source: "corrected_asr",
        segments: [{ segmentId: "s1", text: "先对齐影响并给出缓冲方案。", startCp: 0, endCp: 13 }],
        confirmed: true,
        confirmedAt: "2026-11-30T00:01:00Z",
        createdAt: "2026-11-30T00:00:00Z",
      },
    ],
    asrDraft: null,
    failure: null,
    revision: 2,
    createdAt: "2026-11-30T00:00:00Z",
    updatedAt: "2026-11-30T00:01:00Z",
    completeAt: null,
    acoustic: {
      speechRateCharsPerMin: 210.5,
      pauseCount: 2,
      totalPauseSec: 1.2,
      meanPauseSec: 0.6,
      fillerWordCount: 1,
      fillerRate: 0.04,
      effectiveSpeechSec: 10.5,
      sampleCount: 1,
    },
  });
  s1.report = db.buildReport(s1);
  s1.state = "REPORT_READY";

  // 4. 越权 404
  assert.throws(
    () => req("GET", `/sessions/${sid}/research-receipt`, null, {}, new URLSearchParams(), otherToken),
    (err) => err instanceof MockHttpError && err.status === 404 && err.code === "RESOURCE_NOT_FOUND",
  );

  const blocked = err => err instanceof MockHttpError && err.status === 403 && err.code === "CONSENT_REQUIRED";
  const consent = (granted, noticeVersion = "1.0.0") => req("PUT", "/me/consents/research_participation", { granted, noticeVersion });
  for (const version of [null, "0.9.0"]) {
    if (version) consent(true, version);
    assert.throws(() => req("GET", `/sessions/${sid}/research-receipt`), blocked);
    assert.throws(() => req("POST", "/research-receipts", { sessionIds: [sid] }), blocked);
    assert.equal(req("GET", `/sessions/${sid}/report`).status, 200);
  }
  consent(true);
  // 5. PII / caller handle pseudonym -> 422
  for (const badName of ["tester-alice", "a@b.com", "13800138000", "C:\\Users\\alice\\x"]) {
    assert.throws(
      () => req("GET", `/sessions/${sid}/research-receipt`, null, {}, new URLSearchParams({ studyPseudonym: badName })),
      (err) => err instanceof MockHttpError && err.status === 422 && err.code === "VALIDATION_FAILED",
    );
  }

  // 6. 单条成功导出 + 验证 JCS SHA-256 与 node:crypto 一致、auxiliaryAcoustic 无 notice
  const singleRes = req("GET", `/sessions/${sid}/research-receipt`, null, {}, new URLSearchParams({ studyPseudonym: "P-101" }));
  assert.equal(singleRes.status, 200);
  const receipt = singleRes.body;
  assert.equal(receipt.schemaVersion, "research-receipt.v1");
  assert.equal(receipt.integrity.algorithm, "sha256-jcs");
  assert.equal(receipt.payload.studyPseudonym, "P-101");
  assert.equal(receipt.payload.controlledMode, true);
  assert.equal(receipt.payload.sessions[0].auxiliaryAcoustic.speechRateCharsPerMin, 210.5);
  assert.equal(Object.hasOwn(receipt.payload.sessions[0].auxiliaryAcoustic, "notice"), false);
  const expectedHash = createHash("sha256").update(db.canonicalJcs(receipt.payload), "utf8").digest("hex");
  assert.equal(receipt.integrity.payloadDigest, expectedHash);

  // 7. 批量导出：重复 sessionIds 422、冲突 arm 422、幂等键冲突 409、成功 200
  const s2 = db.createSession(principal.id, "text", {
    controlledMode: true,
    studyArm: "control",
    timepoint: "T0",
    formId: "form_a",
  });
  s2.report = db.buildReport(s2);
  s2.state = "REPORT_READY";

  assert.throws(
    () => req("POST", "/research-receipts", { sessionIds: [sid, sid] }),
    (err) => err instanceof MockHttpError && err.status === 422,
  );
  assert.throws(
    () => req("POST", "/research-receipts", { sessionIds: [sid, s2.sessionId] }),
    (err) => err instanceof MockHttpError && err.status === 422,
  );

  const batchKey = "batch-idem-key-1";
  const batchOk = req("POST", "/research-receipts", {
    sessionIds: [sid, s2.sessionId],
    studyArm: "intervention",
    studyPseudonym: "P-102",
  }, { "idempotency-key": batchKey });
  assert.equal(batchOk.status, 200);
  assert.equal(batchOk.body.payload.sessions.length, 2);
  assert.throws(
    () =>
      req("POST", "/research-receipts", {
        sessionIds: [sid, s2.sessionId],
        studyArm: "control",
        studyPseudonym: "P-102",
      }, { "idempotency-key": batchKey }),
    (err) => err instanceof MockHttpError && err.status === 409 && err.code === "IDEMPOTENCY_CONFLICT",
  );
  consent(false);
  assert.throws(() => req("GET", `/sessions/${sid}/research-receipt`), blocked);
  assert.throws(() => req("POST", "/research-receipts", {
    sessionIds: [sid, s2.sessionId], studyArm: "intervention", studyPseudonym: "P-102",
  }, { "idempotency-key": batchKey }), blocked, "撤回后旧幂等键也不能返回回执");
  assert.equal(req("GET", `/sessions/${sid}/report`).status, 200);
});

function buildPythonFloatReceiptRawText({ studyPseudonym = "P-LIVE-01" } = {}) {
  // RFC 8785 JCS canonical payload (75.0 -> 75, 1.0 -> 1) while raw HTTP JSON keeps .0 floats:
  const canonicalPayload =
    `{"controlledMode":true,"formId":"form_a","packageId":"pkg-live-1","sessions":[` +
    `{"auxiliaryAcoustic":null,"completedAt":"2026-11-30T00:05:00Z","criteria":[` +
    `{"code":"D1.1","evidenceQuotes":["先对齐延期影响并给出可执行缓冲方案。"],"level":4,"status":"observed","weight":1}` +
    `],"dimensions":{"D1":75},"overallScore":75,"providerProfileId":"mock-poc-01","quality":"complete",` +
    `"releaseVersion":4,"roleStableKey":"customer-liaison","scenarioStableKey":"c01",` +
    `"sessionDigest":"${"c".repeat(64)}","taskCode":"C01-v4","transcriptTurns":[]}` +
    `],"studyArm":"intervention","studyPseudonym":${JSON.stringify(studyPseudonym)},"timepoint":"T0"}`;
  const payloadDigest = createHash("sha256").update(canonicalPayload, "utf8").digest("hex");
  const rawText = [
    "{",
    '  "schemaVersion": "research-receipt.v1",',
    '  "exportedAt": "2026-11-30T00:06:00Z",',
    '  "integrity": {',
    '    "algorithm": "sha256-jcs",',
    `    "payloadDigest": "${payloadDigest}"`,
    "  },",
    '  "payload": {',
    '    "packageId": "pkg-live-1",',
    `    "studyPseudonym": ${JSON.stringify(studyPseudonym)},`,
    '    "studyArm": "intervention",',
    '    "timepoint": "T0",',
    '    "formId": "form_a",',
    '    "controlledMode": true,',
    '    "sessions": [',
    "      {",
    `        "sessionDigest": "${"c".repeat(64)}",`,
    '        "scenarioStableKey": "c01",',
    '        "taskCode": "C01-v4",',
    '        "releaseVersion": 4,',
    '        "roleStableKey": "customer-liaison",',
    '        "completedAt": "2026-11-30T00:05:00Z",',
    '        "providerProfileId": "mock-poc-01",',
    '        "quality": "complete",',
    '        "overallScore": 75.0,',
    '        "dimensions": {',
    '          "D1": 75.0',
    "        },",
    '        "criteria": [',
    "          {",
    '            "code": "D1.1",',
    '            "level": 4,',
    '            "weight": 1.0,',
    '            "status": "observed",',
    '            "evidenceQuotes": ["先对齐延期影响并给出可执行缓冲方案。"]',
    "          }",
    "        ],",
    '        "auxiliaryAcoustic": null,',
    '        "transcriptTurns": []',
    "      }",
    "    ]",
    "  }",
    "}",
  ].join("\n");
  return { rawText, payloadDigest };
}

test("downloadJsonText 与 live 模式研究回执导出保留 Python .0 浮点表示（不经过 JSON.stringify 截断）", async (t) => {
  const savedFiles = [];
  const fetchCalls = [];
  const { rawText, payloadDigest } = buildPythonFloatReceiptRawText({ studyPseudonym: "P-LIVE-01" });

  installGlobals(t, {
    window: {
      __TAURI__: {
        core: {
          invoke(command, args) {
            assert.equal(command, "save_json_file");
            savedFiles.push(args);
            return Promise.resolve(true);
          },
        },
      },
    },
    fetch: async (url, init) => {
      fetchCalls.push({ url, init });
      if (String(url).endsWith("/auth/csrf")) {
        return {
          status: 200,
          ok: true,
          headers: new Headers(),
          json: async () => ({ csrfToken: "csrf-live", headerName: "X-CSRF-Token" }),
        };
      }
      return {
        status: 200,
        ok: true,
        headers: new Headers(),
        text: async () => rawText,
        json: async () => assert.fail("live raw-text export 不应优先调用 res.json() 丢弃原始文本"),
      };
    },
  });

  const loadSource = createSourceLoader({
    mocks: {
      "@/lib/settings": { apiMode: () => "live", getApiBaseUrl: () => "/api/v1" },
      "@/lib/mock/db": { getToken: () => "", setToken: () => {} },
      "@/lib/mock": { mockRequest: () => assert.fail("live 模式不应走 mockRequest") },
    },
  });
  const { api } = loadSource("api/client.ts");
  const { downloadJsonText } = loadSource("lib/download.ts");

  // 1. downloadJsonText 拒绝空串与非法 JSON
  await assert.rejects(downloadJsonText("", "bad.json"), /没有可导出的 JSON 内容/);
  await assert.rejects(downloadJsonText("{bad json", "bad.json"), /导出内容不是有效的 JSON/);
  assert.equal(savedFiles.length, 0);

  // 2. 单条 GET /sessions/:id/research-receipt 原样保留 .0 浮点
  const single = await api.exportResearchReceiptFile("sess-live-1", { studyPseudonym: "P-LIVE-01" });
  assert.equal(single.rawText, rawText);
  assert.equal(single.receipt.integrity.payloadDigest, payloadDigest);
  await downloadJsonText(single.rawText, "P-LIVE-01.career-sim-receipt.json");
  assert.equal(savedFiles.at(-1).contents, rawText);
  assert.ok(savedFiles.at(-1).contents.includes('"weight": 1.0'));
  assert.ok(savedFiles.at(-1).contents.includes('"overallScore": 75.0'));
  assert.ok(savedFiles.at(-1).contents.includes('"D1": 75.0'));

  // 3. 批量 POST /research-receipts 保留 CSRF / Idempotency-Key / credentials 与原始 .0 浮点
  const batch = await api.exportResearchReceiptsBatchFile({
    sessionIds: ["sess-live-1"],
    studyPseudonym: "P-LIVE-01",
    studyArm: "intervention",
    timepoint: "T0",
    formId: "form_a",
  });
  assert.equal(batch.rawText, rawText);
  const postCall = fetchCalls.find((c) => c.init?.method === "POST");
  assert.ok(postCall);
  assert.equal(postCall.init.credentials, "include");
  assert.equal(postCall.init.headers["X-CSRF-Token"], "csrf-live");
  assert.ok(postCall.init.headers["Idempotency-Key"]);
  await downloadJsonText(batch.rawText, "P-LIVE-01-batch.career-sim-receipt.json");
  assert.equal(savedFiles.at(-1).contents, rawText);

  // 4. 仅定义 .json() 的 fetch 测试桩安全回退
  installGlobals(t, {
    fetch: async () => ({
      status: 200,
      ok: true,
      headers: new Headers(),
      json: async () => JSON.parse(rawText),
    }),
  });
  const fallbackRes = await api.exportResearchReceiptFile("sess-live-1");
  assert.equal(fallbackRes.receipt.payload.packageId, "pkg-live-1");
  assert.equal(typeof fallbackRes.rawText, "string");
});

test("live 模式 /report 与 /history 页面导出回执包保留原始 HTTP JSON 浮点文本", async (t) => {
  const principal = { id: "u-live", consents: [{ purpose: "research_participation", granted: true, noticeVersion: "1.0.0" }], retention: { noticeVersion: "1.0.0" } };
  const { rawText } = buildPythonFloatReceiptRawText({ studyPseudonym: "P-LIVE-UI" });
  const saves = [];
  const report = {
    ...reportSampleFixture,
    sessionId: "sess-live-ui-1",
    scenarioStableKey: "c01",
    criteria: [],
    dimensions: [],
  };
  const historyRows = [
    {
      sessionId: "33333333-3333-4333-8333-333333333301",
      scenarioStableKey: "c01",
      scenarioTitle: "客户沟通 A",
      state: "REPORT_READY",
      revision: 3,
      quality: "complete",
      overallScore: 75,
      createdAt: "2026-11-30T01:00:00Z",
      updatedAt: "2026-11-30T01:05:00Z",
      hasReport: true,
    },
  ];

  installGlobals(t, {
    window: {
      __TAURI__: {
        core: {
          invoke(command, args) {
            assert.equal(command, "save_json_file");
            saves.push(args);
            return Promise.resolve(true);
          },
        },
      },
    },
    document: { createElement: () => assert.fail("Tauri 模式不应回退浏览器下载") },
    fetch: async () => ({
      status: 200,
      ok: true,
      headers: new Headers(),
      text: async () => rawText,
      json: async () => assert.fail("live 页面导出应读取 raw text"),
    }),
  });

  // /report live export
  {
    const driver = createPageDriver();
    const loadSource = createSourceLoader({
      mocks: {
        react: makeReactMock(driver),
        "next/navigation": { useSearchParams: () => new URLSearchParams({ session: report.sessionId }) },
        "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
        "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
        "@/components/domain/ChartContainer": { ChartContainer: () => null },
        "@/components/domain/charts/DimensionRadar": { DimensionRadar: () => null },
        "@/components/domain/CriterionCard": { CriterionCard: () => null },
        "@/components/ui/Dialog": {
          Dialog: ({ open, title, children, footer }) =>
            open ? React.createElement("div", { role: "dialog", "aria-label": title }, children, footer) : null,
        },
        "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
        "@/hooks/useAsyncResource": {
          useAsyncResource: (_load, deps) => {
            if (deps[0] === "progress") return { data: null, loading: false, error: null, reload: () => {} };
            if (deps[0] === report.sessionId) return { data: report, loading: false, error: null, reload: () => {} };
            return { data: [], loading: false, error: null, reload: () => {} };
          },
        },
        "@/stores/auth": {
          auth: { getPrincipal: () => principal, setConsent: async () => {} },
          useAuth: () => ({ principal }),
        },
        "@/lib/announcer": { announce: () => {} },
        "@/lib/settings": { apiMode: () => "live", getApiBaseUrl: () => "/api/v1" },
        "@/lib/mock/db": { getToken: () => "", setToken: () => {} },
        "@/lib/mock": { mockRequest: () => assert.fail("live 模式不应走 mockRequest") },
      },
    });
    const ReportPage = loadSource("app/report/page.tsx").default;
    let tree = driver.render(ReportPage);
    const findBtn = (label) => findNodes(tree, (n) => n.type === "button" && textContent(n) === label)[0];
    findBtn("导出研究回执包").props.onClick();
    tree = driver.render(ReportPage);
    findNodes(tree, (n) => n.type === "input")[0].props.onChange({ target: { value: "P-LIVE-UI" } });
    tree = driver.render(ReportPage);
    findBtn("确认导出回执包").props.onClick();
    await nextTurn();
    assert.equal(saves.at(-1).filename, "P-LIVE-UI.career-sim-receipt.json");
    assert.equal(saves.at(-1).contents, rawText);
    assert.ok(saves.at(-1).contents.includes('"weight": 1.0'));
    assert.ok(saves.at(-1).contents.includes('"overallScore": 75.0'));
  }

  // /history live export
  {
    const driver = createPageDriver();
    const loadSource = createSourceLoader({
      mocks: {
        react: makeReactMock(driver),
        "@/components/shell/AppShell": { AppShell: ({ header, children }) => [header, children] },
        "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
        "@/components/domain/HistorySessionNavigation": { HistorySessionNavigation: () => null },
        "@/components/ui/Dialog": {
          Dialog: ({ open, title, children, footer }) =>
            open ? React.createElement("div", { role: "dialog", "aria-label": title }, children, footer) : null,
        },
        "@/components/ui/LinkButton": { LinkButton: ({ href, children }) => React.createElement("a", { href }, children) },
        "@/hooks/useAsyncResource": {
          useAsyncResource: () => ({ data: { items: historyRows, nextCursor: null }, loading: false, error: null, reload: () => {} }),
        },
        "@/stores/auth": {
          auth: { getPrincipal: () => principal, setConsent: async () => {} },
          useAuth: () => ({ principal }),
        },
        "@/lib/announcer": { announce: () => {} },
        "@/lib/settings": { apiMode: () => "live", getApiBaseUrl: () => "/api/v1" },
        "@/lib/mock/db": { getToken: () => "", setToken: () => {} },
        "@/lib/mock": { mockRequest: () => assert.fail("live 模式不应走 mockRequest") },
      },
    });
    const HistoryPage = loadSource("app/history/page.tsx").default;
    let tree = driver.render(HistoryPage);
    const findBtn = (label) => findNodes(tree, (n) => n.type === "button" && textContent(n) === label)[0];
    findBtn("导出研究回执包").props.onClick();
    tree = driver.render(HistoryPage);
    findNodes(tree, (n) => n.type === "input" && n.props.type !== "checkbox")[0].props.onChange({
      target: { value: "P-LIVE-UI" },
    });
    tree = driver.render(HistoryPage);
    findBtn("确认导出回执包").props.onClick();
    await nextTurn();
    assert.equal(saves.at(-1).filename, "P-LIVE-UI.career-sim-receipt.json");
    assert.equal(saves.at(-1).contents, rawText);
    assert.ok(saves.at(-1).contents.includes('"weight": 1.0'));
    assert.ok(saves.at(-1).contents.includes('"overallScore": 75.0'));
  }
});

test("researchReceiptFilename 清理控制字符、不安全 fallback 与保留设备名", () => {
  const { researchReceiptFilename } = createSourceLoader()("lib/download.ts");
  assert.equal(researchReceiptFilename("P\x0101"), "P-01.career-sim-receipt.json");
  assert.equal(researchReceiptFilename("P\x00\x1f\x7f02"), "P-02.career-sim-receipt.json");
  assert.equal(researchReceiptFilename("...", "../evil"), "evil.career-sim-receipt.json");
  assert.equal(researchReceiptFilename("...", "..."), "research-receipt.career-sim-receipt.json");
  assert.equal(researchReceiptFilename("\x01\x02", "a:b"), "a-b.career-sim-receipt.json");
  assert.equal(researchReceiptFilename("CON", "P-001"), "P-001.career-sim-receipt.json");
  assert.equal(researchReceiptFilename("nul", "AUX"), "research-receipt.career-sim-receipt.json");
});

test("redactPiiText 彻底脱敏嵌套 POSIX 与 Windows 用户路径", () => {
  const loadSource = createSourceLoader({
    mocks: {
      "../../../../../contracts/fixtures/c01-release-pack.json": releasePackFixture,
      "../../../../../contracts/fixtures/report-receipt-sample.json": reportSampleFixture,
    },
  });
  const { redactPiiText } = loadSource("lib/mock/db.ts");
  for (const sample of [
    "/Users/alice/Users/bob/secret.txt",
    "/home/alice/home/bob/report.log",
    "C:\\Users\\alice\\C:\\Users\\bob\\secret.txt",
    "/Users/alice/Users/bob/home/charlie/a.txt",
    "/Users/seg".repeat(50),
    "C:\\Users\\seg\\".repeat(40),
  ]) {
    const out = redactPiiText(sample);
    assert.equal(/(?:^|[^A-Za-z0-9_])\/(?:Users|home)\//.test(out), false, out);
    assert.equal(/[A-Za-z]:\\Users\\/i.test(out), false, out);
    assert.equal(out.includes("alice"), false, out);
    assert.equal(out.includes("bob"), false, out);
    assert.equal(out.includes("seg"), false, out);
  }
});
