import assert from "node:assert/strict";
import test from "node:test";
import { createSourceLoader } from "./load-source.mjs";

const { downloadJsonFile, jsonSaveMessage, jsonSaveError } = createSourceLoader()("lib/download.ts");
const filename = "合成练习导出-2026-11-26.json";
const payload = Object.freeze({ text: "合成作答：延期说明😀", score: 0, missing: null, simulated: true });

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

function nativeEnvironment(t, injectedWindow) {
  installGlobals(t, {
    window: injectedWindow,
    document: { createElement: () => assert.fail("壳内保存不能回退到浏览器 DOM") },
  });
  t.mock.method(URL, "createObjectURL", () => assert.fail("壳内保存不能创建浏览器下载"));
  t.mock.method(URL, "revokeObjectURL", () => assert.fail("壳内保存不应撤销浏览器 URL"));
}

function browserEnvironment(t) {
  const state = { blobs: [], anchors: [], timers: [], revoked: [], clickError: null };
  installGlobals(t, {
    window: {
      setTimeout(callback, delay) {
        state.timers.push({ callback, delay });
        return state.timers.length;
      },
    },
    document: {
      body: { append: (anchor) => { anchor.attached = true; } },
      createElement(tag) {
        assert.equal(tag, "a");
        const anchor = {
          attached: false,
          clicked: false,
          removed: false,
          click() {
            assert.equal(this.attached, true);
            if (state.clickError) throw state.clickError;
            this.clicked = true;
          },
          remove() {
            this.attached = false;
            this.removed = true;
          },
        };
        state.anchors.push(anchor);
        return anchor;
      },
    },
  });
  t.mock.method(URL, "createObjectURL", (blob) => {
    state.blobs.push(blob);
    return `blob:offline-${state.blobs.length}`;
  });
  t.mock.method(URL, "revokeObjectURL", (url) => { state.revoked.push(url); });
  return state;
}

test("原生保存等待明确成功回执，只发送文件名和真实 JSON 内容", async (t) => {
  const calls = [];
  let finish;
  nativeEnvironment(t, { __TAURI__: { core: { invoke(command, args) {
    calls.push({ command, args });
    return new Promise((resolve) => { finish = resolve; });
  } } } });
  let settled = false;
  const pending = downloadJsonFile(payload, filename).then((result) => {
    settled = true;
    return result;
  });
  await Promise.resolve();
  assert.equal(settled, false);
  assert.deepEqual(calls, [{ command: "save_json_file", args: { filename, contents: JSON.stringify(payload, null, 2) } }]);
  finish(true);
  assert.equal(await pending, "saved");
  assert.equal(settled, true);
  assert.equal(calls.length, 1);
});

test("原生取消不报成功、不自动重试；下一次主动调用仍可保存", async (t) => {
  let calls = 0;
  nativeEnvironment(t, { __TAURI__: { core: { invoke: async () => ++calls > 1 } } });
  const result = await downloadJsonFile(payload, filename);
  assert.equal(result, "cancelled");
  assert.equal(jsonSaveMessage(result), "已取消保存，未导出文件。");
  assert.equal(calls, 1);
  assert.equal(await downloadJsonFile(payload, filename), "saved");
  assert.equal(calls, 2);
});

for (const [label, failure] of [
  ["Error", new Error("文件写入失败：合成权限错误")],
  ["Rust 字符串", "文件写入失败，请检查目录权限和可用空间：合成错误"],
]) {
  test(`原生 ${label} 失败原样传递、不兜底或自动重试；主动重试可恢复`, async (t) => {
    let calls = 0;
    nativeEnvironment(t, { __TAURI__: { core: { invoke: async () => {
      calls += 1;
      if (calls === 1) throw failure;
      return true;
    } } } });
    await assert.rejects(downloadJsonFile(payload, filename), (error) => error === failure);
    assert.equal(jsonSaveError(failure), failure instanceof Error ? failure.message : failure);
    assert.equal(calls, 1);
    assert.equal(await downloadJsonFile(payload, filename), "saved");
    assert.equal(calls, 2);
  });
}

test("桥接同步异常也拒绝保存，不转成成功或取消", async (t) => {
  const failure = new Error("合成桥接异常");
  nativeEnvironment(t, { __TAURI__: { core: { invoke: () => { throw failure; } } } });
  await assert.rejects(downloadJsonFile(payload, filename), (error) => error === failure);
});

for (const [label, injectedWindow] of [
  ["只有内部壳标记", { __TAURI_INTERNAL__: {} }],
  ["缺少 core", { __TAURI__: {} }],
  ["缺少 invoke", { __TAURI__: { core: {} } }],
]) {
  test(`${label}时明确报错，不降级浏览器下载`, async (t) => {
    nativeEnvironment(t, injectedWindow);
    await assert.rejects(downloadJsonFile(payload, filename), /桌面保存接口不可用/);
  });
}

for (const [label, response] of [
  ["undefined", undefined], ["null", null], ["零", 0], ["一", 1],
  ["字符串 false", "false"], ["字符串 true", "true"], ["对象", {}], ["数组", []],
]) {
  test(`异常桥接回执 ${label} 不冒充成功或取消`, async (t) => {
    let calls = 0;
    nativeEnvironment(t, { __TAURI__: { core: { invoke: async () => { calls += 1; return response; } } } });
    await assert.rejects(downloadJsonFile(payload, filename), /桌面保存未返回有效结果/);
    assert.equal(calls, 1);
  });
}

test("无法产生 JSON 的值在调用原生保存前报错", async (t) => {
  nativeEnvironment(t, { __TAURI__: { core: { invoke: () => assert.fail("无 JSON 不应打开保存对话框") } } });
  for (const value of [undefined, () => {}, Symbol("synthetic")]) {
    await assert.rejects(downloadJsonFile(value, filename), /没有可导出的 JSON 内容/);
  }
});

test("循环引用和 BigInt 的序列化失败不调用原生保存，之后可主动重试", async (t) => {
  let calls = 0;
  nativeEnvironment(t, { __TAURI__: { core: { invoke: async () => { calls += 1; return true; } } } });
  const circular = {};
  circular.self = circular;
  for (const value of [circular, { value: 1n }]) {
    await assert.rejects(downloadJsonFile(value, filename), TypeError);
  }
  assert.equal(calls, 0);
  assert.equal(await downloadJsonFile(payload, filename), "saved");
  assert.equal(calls, 1);
});

test("浏览器路径生成真实 UTF-8 JSON Blob，只报告下载已开始并延后释放 URL", async (t) => {
  const state = browserEnvironment(t);
  const result = await downloadJsonFile(payload, filename);
  assert.equal(result, "downloaded");
  assert.equal(jsonSaveMessage(result), "下载已开始，请按浏览器提示保存文件。");
  assert.equal(state.blobs.length, 1);
  assert.equal(state.blobs[0].type, "application/json;charset=utf-8");
  assert.equal(await state.blobs[0].text(), JSON.stringify(payload, null, 2));
  assert.deepEqual(JSON.parse(await state.blobs[0].text()), payload);
  const [anchor] = state.anchors;
  assert.equal(anchor.href, "blob:offline-1");
  assert.equal(anchor.download, filename);
  assert.equal(anchor.hidden, true);
  assert.equal(anchor.clicked, true);
  assert.equal(anchor.removed, true);
  assert.equal(anchor.attached, false);
  assert.deepEqual(state.revoked, []);
  assert.equal(state.timers.length, 1);
  assert.equal(state.timers[0].delay, 60_000);
  state.timers[0].callback();
  assert.deepEqual(state.revoked, ["blob:offline-1"]);
});

test("浏览器触发下载异常仍清理节点与 URL，下一次主动调用可恢复", async (t) => {
  const state = browserEnvironment(t);
  const failure = new Error("合成浏览器下载异常");
  state.clickError = failure;
  await assert.rejects(downloadJsonFile(payload, filename), (error) => error === failure);
  assert.equal(state.anchors.length, 1);
  assert.equal(state.anchors[0].removed, true);
  assert.equal(state.anchors[0].attached, false);
  assert.equal(state.anchors[0].clicked, false);
  assert.equal(state.timers.length, 1);
  state.clickError = null;
  assert.equal(await downloadJsonFile(payload, filename), "downloaded");
  assert.equal(state.anchors.length, 2);
  assert.equal(state.anchors[1].clicked, true);
  assert.equal(state.anchors[1].removed, true);
  assert.equal(state.timers.length, 2);
  for (const timer of state.timers) timer.callback();
  assert.deepEqual(state.revoked, ["blob:offline-1", "blob:offline-2"]);
});

test("保存消息区分原生成功、取消和浏览器触发；未知异常保留可恢复指引", () => {
  assert.equal(jsonSaveMessage("saved"), "文件已保存。");
  assert.equal(jsonSaveMessage("cancelled"), "已取消保存，未导出文件。");
  assert.equal(jsonSaveMessage("downloaded"), "下载已开始，请按浏览器提示保存文件。");
  assert.equal(jsonSaveError(new Error("合成错误")), "合成错误");
  assert.equal(jsonSaveError("合成 Rust 错误"), "合成 Rust 错误");
  for (const value of [undefined, null, "", 0, false, {}]) {
    assert.equal(jsonSaveError(value), "文件保存失败，请检查连接、目录权限和可用空间后重试。");
  }
});
