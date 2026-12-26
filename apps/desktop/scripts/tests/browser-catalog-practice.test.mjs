import assert from "node:assert/strict";
import test from "node:test";
import { catalogFixture } from "./catalog-fixture.mjs";
import { buttonExpression, evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

test("任务库合并 22 题后在本页筛选，窄屏可换题和清空，旧版单题目录仍可用", { timeout: 45000 }, async t => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "catalog");
  const tasks = catalogFixture();
  const cursor = "page+2/=";
  const reads = [];
  let legacy = false;
  await cdp.send("Fetch.enable", { patterns: [{ urlPattern: "*" }] });
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    if (url.origin !== origin || !["GET", "HEAD"].includes(request.method)) {
      errors.push("只允许同源只读请求");
      return cdp.send("Fetch.failRequest", { requestId, errorReason: "BlockedByClient" });
    }
    if (!url.pathname.startsWith("/api/")) return cdp.send("Fetch.continueRequest", { requestId });
    let payload;
    if (url.pathname === "/api/v1/me") {
      payload = { id: "student", kind: "account", state: "active", handle: "demo", consents: [],
        retention: { profileDays: 180, guestHours: 24, noticeVersion: "1.0.0" }, deletion: { requested: false } };
    } else {
      assert.equal(url.pathname, "/api/v1/scenarios");
      const next = url.searchParams.get("cursor");
      reads.push(next);
      assert.deepEqual([...url.searchParams], next ? [["cursor", cursor]] : []);
      payload = legacy
        ? { items: [{ ...tasks[1], boundCriterionCodes: undefined }], nextCursor: null }
        : next ? { items: tasks.slice(20), nextCursor: null } : { items: tasks.slice(0, 20), nextCursor: cursor };
    }
    return cdp.send("Fetch.fulfillRequest", {
      requestId, responseCode: 200, responseHeaders: [{ name: "Content-Type", value: "application/json" }],
      body: Buffer.from(JSON.stringify(payload)).toString("base64"),
    });
  });

  const run = expression => evaluate(cdp, expression);
  const wait = (expression, label) => waitFor(() => run(expression), label, errors);
  const filter = label => `[...document.querySelectorAll("main label")].find(n => n.textContent === ${JSON.stringify(label)})?.control`;
  const role = filter("按角色筛选");
  const dimension = filter("按维度筛选");
  const behavior = filter("按行为筛选");
  const ids = 'Array.from(document.querySelectorAll("main li a"), a => new URL(a.href).searchParams.get("id"))';
  const results = keys => wait(`${ids}.join(",") === ${JSON.stringify(keys.join(","))}`, "任务列表 " + keys.join(","));
  async function choose(control, value) {
    const expected = JSON.stringify(value);
    await wait(`Array.from(${control}?.options ?? []).some(o => o.value === ${expected})`, value);
    await run(`(() => {
      const select = ${control};
      select.focus();
      select.value = ${expected};
      select.dispatchEvent(new Event("change", { bubbles: true }));
    })()`);
    await wait(`${control}?.value === ${expected}`, "筛选 " + value);
  }

  await cdp.send("Page.navigate", { url: origin + "/catalog/?dimension=D6" });
  await wait(textExpression("共 22 个已发布任务"), "翻页完成");
  assert.equal(await run(dimension + ".value"), "D6");
  assert.deepEqual(await run(`Array.from(${behavior}.options, o => o.value)`), ["all", "D6.1", "D6.2", "D6.3"]);
  await choose(behavior, "D6.2");
  await results(["c02", "i07", "i08"]);
  await choose(role, "面试官");
  await results(["i07", "i08"]);
  assert.match(await run("document.querySelector('main').innerText"), /得分取决于实际作答/);
  assert.doesNotMatch(await run("document.querySelector('main').innerText"), /等值卷 [AB]/);

  await cdp.send("Emulation.setDeviceMetricsOverride", { width: 360, height: 800, deviceScaleFactor: 1, mobile: true });
  await choose(dimension, "D5");
  await wait(behavior + ".value === 'all'", "换维度清除不相容的行为");
  await choose(behavior, "D5.1");
  await results(["i04", "i09"]);
  await choose(behavior, "D5.2");
  await wait(textExpression("没有符合条件的任务"), "无匹配仍可切换筛选");
  assert.deepEqual(await run(ids), []);
  await choose(role, "客户方对接人");
  await results(["c04", "c07"]);
  await wait(`document.documentElement.scrollWidth <= 360 && [...document.querySelectorAll("main select")].every(n => {
    const box = n.getBoundingClientRect();
    return box.width > 0 && box.left >= 0 && box.right <= 360;
  })`, "窄屏筛选控件完整可见");
  await run(`(${buttonExpression("清空筛选")}).click()`);
  await results(tasks.map(task => task.scenarioStableKey));
  assert.deepEqual(await run("Array.from(document.querySelectorAll('main select'), n => n.value)"), ["all", "all", "all"]);
  assert.deepEqual(reads, [null, cursor]);

  legacy = true;
  await cdp.send("Page.navigate", { url: origin + "/catalog/" });
  await results(["c01"]);
  assert.equal(await run("document.querySelectorAll('main select').length"), 2);
  assert.equal(await run(behavior + " === undefined"), true);
  assert.deepEqual(reads, [null, cursor, null]);
  assert.deepEqual(errors.map(String), []);
});
