import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import * as React from "react";
import { catalogFixture } from "./catalog-fixture.mjs";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

function catalog(fetchPage, dimension = "") {
  const driver = createPageDriver();
  const params = new URLSearchParams({ dimension });
  let retry;
  const state = { loading: true, data: null, error: null, reload: () => { retry = load(); } };
  let read;
  const Page = createSourceLoader({ mocks: {
    react: { ...React, ...driver.hooks },
    "next/navigation": { useSearchParams: () => params },
    "next/link": ({ children, ...props }) => React.createElement("a", props, children),
    "@/api/client": { api: { scenarios: fetchPage }, ApiError: class extends Error {} },
    "@/components/shell/AppShell": {
      AppShell: ({ header, children }) => React.createElement("main", null, header, children),
    },
    "@/components/shell/PageHeader": { PageHeader: ({ actions }) => actions ?? null },
    "@/hooks/useAsyncResource": { useAsyncResource: fn => { read = fn; return state; } },
    "@/lib/announcer": { announce() {} },
  } })("app/catalog/page.tsx").default;

  const render = () => driver.render(Page);
  const nodes = type => findNodes(render(), node => node.type === type);
  const select = label => {
    const target = nodes("label").find(node => textContent(node) === label)?.props.htmlFor;
    return nodes("select").find(node => node.props.id === target);
  };
  async function load() {
    render();
    try {
      state.data = await read();
      state.error = null;
    } catch (error) {
      state.data = null;
      state.error = error;
    }
    state.loading = false;
  }
  return {
    load, select, params, text: () => textContent(render()),
    keys: () => nodes("a").map(node => node.props.href.split("?id=")[1]).filter(Boolean),
    choose(label, value) {
      const control = select(label);
      assert.ok(control, label);
      assert.ok(control.children.some(option => option.props.value === value), label + " " + value);
      control.props.onChange({ target: { value } });
    },
    press(label) {
      const button = nodes("button").find(node => textContent(node) === label);
      assert.ok(button, label);
      button.props.onClick();
      return retry;
    },
  };
}

const role = "按角色筛选";
const dimension = "按维度筛选";
const behavior = "按行为筛选";
const singlePage = items => async () => ({ items, nextCursor: null });

test("行为选项的编号和名称与量表一致，维度和无效绑定不冒充行为", async () => {
  const path = new URL("../../../../contracts/fixtures/c01-release-pack.json", import.meta.url);
  const { dimensions } = JSON.parse(readFileSync(path, "utf8")).content.rubric;
  const behaviors = dimensions.flatMap(d => d.behaviors);
  const page = catalog(singlePage([{
    ...catalogFixture()[4], dimensionCodes: dimensions.map(d => d.code),
    boundCriterionCodes: [...behaviors.map(b => b.code), "D5", "D8.1", null, ""],
  }]));
  await page.load();
  const labels = page.select(behavior).children.map(textContent);
  assert.deepEqual(labels, ["全部行为", ...behaviors.map(b => b.code + " " + b.description)]);
});

test("先读满 20 + 2 题，角色和具体行为取交集，保留题不进入专项及选项", async () => {
  const items = catalogFixture();
  const requests = [];
  const page = catalog(async query => {
    requests.push(query?.cursor);
    if (query?.cursor === "page+2/=") return { items: items.slice(20), nextCursor: null };
    return { items: items.slice(0, 20), nextCursor: "page+2/=" };
  });
  await page.load();
  assert.deepEqual(page.keys(), items.map(task => task.scenarioStableKey));
  assert.match(page.text(), /共 22 个已发布任务/);
  assert.match(page.text(), /等值卷 A/);
  assert.doesNotMatch(textContent(page.select(behavior)), /D1\.2/);
  assert.match(textContent(page.select(behavior)), /D6\.2 明确行动者与时间/);
  page.choose(behavior, "D6.2");
  assert.deepEqual(page.keys(), ["c02", "i07", "i08"]);
  assert.doesNotMatch(page.text(), /等值卷 A|等值卷 B/);
  assert.match(page.text(), /得分/);
  page.choose(role, "面试官");
  assert.deepEqual(page.keys(), ["i07", "i08"]);
  page.choose(behavior, "D5.1");
  assert.deepEqual(page.keys(), ["i04", "i09"]);
  page.choose(role, "客户方对接人");
  page.choose(behavior, "D5.2");
  assert.deepEqual(page.keys(), ["c04", "c07"]);
  page.press("清空筛选");
  assert.equal(page.keys().length, 22);
  assert.deepEqual(requests, [undefined, "page+2/="]);
});

test("维度深链限制行为选项，切换维度清掉冲突项，零结果仍可切角色或一键复原", async () => {
  const page = catalog(singlePage(catalogFixture()), "D6");
  await page.load();
  assert.equal(page.select(dimension).props.value, "D6");
  assert.doesNotMatch(textContent(page.select(behavior)), /D5\.1/);
  page.choose(role, "面试官");
  page.choose(behavior, "D6.2");
  page.choose(dimension, "D5");
  assert.equal(page.select(behavior).props.value, "all");
  assert.equal(page.select(role).props.value, "面试官");
  assert.equal(page.keys().length, 9);
  page.choose(behavior, "D5.2");
  assert.match(page.text(), /没有符合条件的任务/);
  assert.deepEqual(page.keys(), []);
  page.choose(role, "客户方对接人");
  assert.deepEqual(page.keys(), ["c04", "c07"]);
  page.choose(role, "项目经理");
  page.press("看全部任务");
  for (const label of [role, dimension, behavior]) assert.equal(page.select(label).props.value, "all");
  assert.equal(page.keys().length, 22);
  page.choose(behavior, "D5.2");
  page.params.set("dimension", "D1");
  assert.equal(page.select(dimension).props.value, "D1");
  assert.equal(page.select(behavior).props.value, "all");
});

test("缺少绑定时只支持角色和维度，不能按题号猜测，也不能把字符串当成指标数组", async () => {
  const tasks = catalogFixture();
  const interview = tasks.find(task => task.scenarioStableKey === "i07");
  const old = [tasks[1], { ...interview, boundCriterionCodes: undefined }];
  const legacy = catalog(singlePage(old));
  await legacy.load();
  assert.equal(legacy.select(behavior), undefined);
  legacy.choose(role, "面试官");
  legacy.choose(dimension, "D6");
  assert.deepEqual(legacy.keys(), ["i07"]);
  const demo = catalog(singlePage([{ ...tasks[1], boundCriterionCodes: undefined }]));
  await demo.load();
  assert.equal(demo.select(behavior), undefined);
  assert.deepEqual(demo.keys(), ["c01"]);

  const other = { ...interview, scenarioStableKey: "fresh", boundCriterionCodes: ["D6.2"] };
  const changed = catalog(singlePage([...old, { ...tasks[19], boundCriterionCodes: "D6.2" }, other]));
  await changed.load();
  changed.choose(behavior, "D6.2");
  assert.deepEqual(changed.keys(), ["fresh"]);
});

test("分页中断、游标循环或跨页重叠时不展示不完整目录，可重试", async () => {
  const items = catalogFixture();
  for (const next of [
    () => { throw new Error("private details"); },
    () => ({ items: items.slice(20), nextCursor: "again" }),
    () => ({ items: items.slice(19), nextCursor: null }),
  ]) {
    let calls = 0;
    const page = catalog(async query => {
      calls++;
      if (calls === 3 && !query?.cursor) return { items, nextCursor: null };
      if (calls > 2) throw new Error("不应重复请求");
      return query?.cursor ? next() : { items: items.slice(0, 20), nextCursor: "again" };
    });
    await page.load();
    assert.equal(calls, 2);
    assert.match(page.text(), /任务目录加载失败.*重试/);
    assert.doesNotMatch(page.text(), /private details/);
    assert.deepEqual(page.keys(), []);
    await page.press("重试");
    assert.equal(calls, 3);
    assert.equal(page.keys().length, 22);
  }
});
