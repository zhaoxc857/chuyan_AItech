import assert from "node:assert/strict";
import test from "node:test";
import * as React from "react";
import { createHookDriver } from "./hook-driver.mjs";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

function installGlobals(overrides) {
  const saved = [];
  for (const [key, value] of Object.entries(overrides)) {
    saved.push([key, Object.getOwnPropertyDescriptor(globalThis, key)]);
    Object.defineProperty(globalThis, key, { configurable: true, writable: true, value });
  }
  return () => {
    for (const [key, desc] of saved.reverse()) {
      if (desc) Object.defineProperty(globalThis, key, desc);
      else delete globalThis[key];
    }
  };
}

function flushMicrotasks() {
  return new Promise((resolve) => setImmediate(resolve));
}

function expandLite(node) {
  if (node === null || node === undefined || typeof node === "boolean") return [];
  if (Array.isArray(node)) return node.flatMap(expandLite);
  if (typeof node === "string" || typeof node === "number") return [String(node)];
  if (!React.isValidElement(node)) return [];
  const { type, props } = node;
  if (type === React.Fragment) return expandLite(props.children);
  if (typeof type === "function") return expandLite(type(props));
  if (typeof type?.render === "function") return expandLite(type.render(props, null));
  const { children, ...attributes } = props;
  return [{ type, props: attributes, children: expandLite(children) }];
}

function createFakeAudioElement(url, tracker) {
  const el = {
    src: url,
    paused: true,
    onplay: null,
    onpause: null,
    onended: null,
    onerror: null,
    playCalls: 0,
    pauseCalls: 0,
    loadCalls: 0,
    removedAttrs: [],
    play() {
      this.playCalls += 1;
      tracker.playCalls += 1;
      if (tracker.deferPlay) {
        return new Promise((resolve, reject) => {
          tracker.pendingPlays.push({ el: this, resolve, reject });
        });
      }
      if (tracker.failNextPlay) {
        tracker.failNextPlay = false;
        return Promise.reject(new Error("Audio decode failed"));
      }
      this.paused = false;
      this.onplay?.();
      return Promise.resolve();
    },
    pause() {
      this.pauseCalls += 1;
      tracker.pauseCalls += 1;
      const wasPlaying = !this.paused;
      this.paused = true;
      if (wasPlaying) this.onpause?.();
    },
    removeAttribute(attr) {
      this.removedAttrs.push(attr);
      if (attr === "src") this.src = "";
    },
    load() {
      this.loadCalls += 1;
    },
  };
  tracker.elements.push(el);
  return el;
}

function mountRetryVoice(t, options = {}) {
  const docTarget = Object.assign(new EventTarget(), {
    visibilityState: "visible",
    activeElement: null,
  });
  const winTarget = new EventTarget();

  let activeTracks = 0;
  let totalTrackStops = 0;
  let getUserMediaCalls = 0;
  let audioCtxClosed = 0;
  let audioCtxCreated = 0;
  const processors = [];
  const pendingMedia = [];
  const pendingResumes = [];

  const createdUrls = [];
  const revokedUrls = [];
  const urlBlobs = new Map();
  let urlSeq = 0;

  let fetchCalls = 0;
  let storageWrites = 0;
  let clipboardWrites = 0;

  const intervals = new Map();
  let nextIntervalId = 1;
  let fakeNow = 1_000_000;

  const audioTracker = {
    elements: [],
    playCalls: 0,
    pauseCalls: 0,
    deferPlay: false,
    failNextPlay: false,
    pendingPlays: [],
  };

  function makeStream(trackCount = 1) {
    const tracks = Array.from({ length: trackCount }, () => {
      activeTracks += 1;
      let stopped = false;
      return {
        get readyState() {
          return stopped ? "ended" : "live";
        },
        stop() {
          if (!stopped) {
            stopped = true;
            activeTracks -= 1;
            totalTrackStops += 1;
          }
        },
      };
    });
    return { getTracks: () => tracks };
  }

  class FakeAudioContext {
    constructor() {
      audioCtxCreated += 1;
      this.state = options.suspendedAudioContext ? "suspended" : "running";
      this.sampleRate = 16000;
      this.destination = {};
    }
    async resume() {
      if (options.deferAudioResume) {
        await new Promise((resolve, reject) => {
          pendingResumes.push({
            resolve: () => {
              this.state = "running";
              resolve();
            },
            reject,
          });
        });
        return;
      }
      this.state = "running";
    }
    createMediaStreamSource() {
      return { connect() {}, disconnect() {} };
    }
    createScriptProcessor() {
      const processor = { onaudioprocess: null, connect() {}, disconnect() {} };
      processors.push(processor);
      return processor;
    }
    async close() {
      audioCtxClosed += 1;
    }
  }

  const fakeStorage = {
    getItem: () => null,
    setItem: () => { storageWrites += 1; },
    removeItem: () => { storageWrites += 1; },
    clear: () => { storageWrites += 1; },
  };

  const mediaDevices = options.noMediaDevices
    ? undefined
    : {
        getUserMedia: () => {
          getUserMediaCalls += 1;
          if (options.getUserMediaError) {
            return Promise.reject(options.getUserMediaError);
          }
          if (options.deferGetUserMedia) {
            return new Promise((resolve, reject) => {
              pendingMedia.push({
                resolveStream: (trackCount = 1) => resolve(makeStream(trackCount)),
                reject,
              });
            });
          }
          return Promise.resolve(makeStream(1));
        },
      };

  winTarget.AudioContext = options.noAudioContext ? undefined : FakeAudioContext;
  winTarget.localStorage = fakeStorage;
  winTarget.sessionStorage = fakeStorage;

  const origDateNow = Date.now;
  Date.now = () => fakeNow;

  const restoreGlobals = installGlobals({
    document: docTarget,
    window: winTarget,
    navigator: {
      mediaDevices,
      clipboard: {
        writeText: async () => { clipboardWrites += 1; },
      },
    },
    localStorage: fakeStorage,
    sessionStorage: fakeStorage,
    fetch: async () => {
      fetchCalls += 1;
      throw new Error("RetryVoice 不允许任何网络请求");
    },
    Audio: function FakeAudio(src) {
      return createFakeAudioElement(src, audioTracker);
    },
    URL: {
      createObjectURL: (blob) => {
        if (options.urlError) throw new Error("URL creation failed");
        const url = `blob:retry-voice/${++urlSeq}`;
        createdUrls.push(url);
        urlBlobs.set(url, blob);
        return url;
      },
      revokeObjectURL: (url) => {
        revokedUrls.push(url);
      },
    },
    setInterval: (fn, ms) => {
      const id = nextIntervalId++;
      intervals.set(id, { fn, ms });
      return id;
    },
    clearInterval: (id) => {
      intervals.delete(id);
    },
  });

  const driver = createHookDriver();
  let backCalls = 0;
  let backArgs = null;
  const onBack = (...args) => {
    backCalls += 1;
    backArgs = args;
  };

  let idSeq = 0;
  const load = createSourceLoader({
    mocks: {
      react: {
        ...React,
        ...driver.hooks,
        useId: () => `rv-${++idSeq}`,
      },
      "@/components/ui/Button": {
        Button: ({ children, loading, loadingLabel, disabled, onClick, icon: _icon, variant: _variant, size: _size, iconOnly: _iconOnly, ...rest }) =>
          React.createElement(
            "button",
            { ...rest, type: "button", disabled: Boolean(disabled || loading), onClick },
            loading && loadingLabel ? loadingLabel : children,
          ),
      },
    },
  });

  const { RetryVoice } = load("components/domain/RetryVoice.tsx");
  const audioNodeElements = new Map();
  const focusedLabels = [];
  const trackedRefs = new Set();

  function syncDomRefs(rawElement) {
    const tree = expandLite(rawElement);
    const activeRefs = new Set();
    for (const node of findNodes(tree, (n) => n.props?.ref && typeof n.props.ref === "object")) {
      const refObj = node.props.ref;
      activeRefs.add(refObj);
      trackedRefs.add(refObj);
      if (node.type === "audio") {
        const src = node.props.src;
        if (src) {
          let el = audioNodeElements.get(src);
          if (!el) {
            el = createFakeAudioElement(src, audioTracker);
            audioNodeElements.set(src, el);
          }
          el.onplay = () => { node.props.onPlay?.(); driver.flush(); };
          el.onpause = () => { node.props.onPause?.(); driver.flush(); };
          el.onended = () => { node.props.onEnded?.(); driver.flush(); };
          el.onerror = () => { node.props.onError?.(); driver.flush(); };
          refObj.current = el;
        }
      } else {
        const label = textContent(node).trim();
        refObj.current = {
          tag: node.type,
          label,
          focus() { focusedLabels.push(label); },
        };
      }
    }
    // 卸载的节点 ref 必须清空为 null，真实模拟 React DOM ref 生命周期。
    for (const refObj of trackedRefs) {
      if (!activeRefs.has(refObj)) {
        refObj.current = null;
      }
    }
    return tree;
  }

  function getTree() {
    const raw = driver.flush();
    return syncDomRefs(raw);
  }

  const section = driver.mount(() => {
    const el = RetryVoice({ onBack });
    syncDomRefs(el);
    return el;
  });
  section.props.ref?.({ tag: "section" });
  let mounted = true;
  function unmount() {
    if (!mounted) return;
    mounted = false;
    try {
      // React 先解绑外层 section 和子节点的 ref，再清理被动 effect。
      section.props.ref?.(null);
      for (const ref of trackedRefs) ref.current = null;
      driver.unmount();
    } finally {
      Date.now = origDateNow;
      restoreGlobals();
    }
  }
  t.after(unmount);

  function buttons() {
    return findNodes(getTree(), (n) => n.type === "button");
  }
  function button(label) {
    return buttons().find((n) => textContent(n).trim() === label);
  }
  function click(label) {
    const target = button(label);
    assert.ok(target, `找不到按钮「${label}」；当前按钮：${buttons().map((b) => textContent(b).trim()).join(" / ")}`);
    assert.equal(Boolean(target.props.disabled), false, `按钮「${label}」应可点击`);
    target.props.onClick?.({ preventDefault() {} });
    getTree();
  }
  function feedSamples(seconds = 1, amplitude = 0.25) {
    const processor = processors.at(-1);
    assert.ok(processor?.onaudioprocess, "当前应有活动音频采样处理器");
    const samples = new Float32Array(Math.round(16000 * seconds)).fill(amplitude);
    processor.onaudioprocess({ inputBuffer: { getChannelData: () => samples } });
  }
  function advanceTime(ms) {
    fakeNow += ms;
    for (const entry of [...intervals.values()]) {
      entry.fn();
    }
    getTree();
  }

  return {
    driver,
    docTarget,
    winTarget,
    audioTracker,
    pendingMedia,
    pendingResumes,
    createdUrls,
    revokedUrls,
    urlBlobs,
    intervals,
    focusedLabels,
    getTree,
    text: () => textContent(getTree()),
    buttons,
    button,
    click,
    feedSamples,
    advanceTime,
    activeTracks: () => activeTracks,
    totalTrackStops: () => totalTrackStops,
    getUserMediaCalls: () => getUserMediaCalls,
    audioCtxClosed: () => audioCtxClosed,
    audioCtxCreated: () => audioCtxCreated,
    backCalls: () => backCalls,
    backArgs: () => backArgs,
    networkAndPersistenceZero() {
      assert.equal(fetchCalls, 0, "禁止发起任何网络请求");
      assert.equal(storageWrites, 0, "禁止写入本地持久化存储");
      assert.equal(clipboardWrites, 0, "禁止写入剪贴板");
    },
    async settle() {
      await flushMicrotasks();
      if (mounted) getTree();
    },
    unmount,
  };
}

test("RetryVoice：初始态不申请麦克风，明确告知本机内存/120 秒/不上传，返回不传出任何数据", (t) => {
  const view = mountRetryVoice(t);
  const text = view.text();
  assert.equal(view.getUserMediaCalls(), 0, "进入口述界面未点开始前绝不申请麦克风");
  assert.equal(view.audioCtxCreated(), 0);
  assert.match(text, /本机/);
  assert.match(text, /120\s*秒/);
  assert.match(text, /不上传/);
  assert.equal(findNodes(view.getTree(), (n) => n.type === "input" && n.props.type === "file").length, 0, "禁止出现上传文件控件");
  assert.doesNotMatch(text, /上传并转写|下载|导出|语速|填充词/);
  assert.ok(view.button("开始录音"));
  assert.ok(view.button("返回文字"));

  view.click("返回文字");
  assert.equal(view.backCalls(), 1);
  assert.deepEqual(view.backArgs(), [], "onBack 不得传出录音或转写");
  view.networkAndPersistenceZero();
});

test("RetryVoice：拒绝授权、无设备、被占用及环境不支持均改写为文字退路，不引导上传音频", async (t) => {
  const cases = [
    { name: "拒绝权限", opts: { getUserMediaError: new DOMException("denied", "NotAllowedError") }, match: /权限/ },
    { name: "未检测到设备", opts: { getUserMediaError: new DOMException("missing", "NotFoundError") }, match: /麦克风设备/ },
    { name: "设备占用", opts: { getUserMediaError: new DOMException("busy", "NotReadableError") }, match: /占用/ },
    { name: "无 mediaDevices", opts: { noMediaDevices: true }, match: /不支持/ },
    { name: "无 AudioContext", opts: { noAudioContext: true }, match: /不支持/ },
  ];

  for (const item of cases) {
    await t.test(item.name, async (st) => {
      const view = mountRetryVoice(st, item.opts);
      view.click("开始录音");
      await view.settle();
      const alertNode = findNodes(view.getTree(), (n) => n.props?.role === "alert")[0];
      assert.ok(alertNode, "失败时必须渲染 role=alert 提示");
      const alertText = textContent(alertNode);
      assert.match(alertText, item.match);
      assert.match(alertText, /文字/, "错误提示必须引导返回文字回答");
      assert.doesNotMatch(alertText, /上传音频|上传文件|直接上传/, "不得保留引导上传音频的错误文案");
      assert.equal(view.activeTracks(), 0);
      assert.equal(view.createdUrls.length, 0);
      view.click("返回文字");
      assert.equal(view.backCalls(), 1);
      view.networkAndPersistenceZero();
    });
  }
});

test("RetryVoice：等待授权期间返回、按 Escape、卸载或切后台均立即失效，迟到授权释放全部音轨且不污染新实例", async (t) => {
  await t.test("等待授权时点返回文字，迟到授权释放多条音轨", async (st) => {
    const view = mountRetryVoice(st, { deferGetUserMedia: true });
    view.click("开始录音");
    assert.equal(view.getUserMediaCalls(), 1);
    view.click("返回文字");
    assert.equal(view.backCalls(), 1);
    view.unmount();

    view.pendingMedia[0].resolveStream(2);
    await flushMicrotasks();
    assert.equal(view.activeTracks(), 0, "迟到授权必须立即停止全部音轨");
    assert.equal(view.totalTrackStops(), 2);
    assert.equal(view.createdUrls.length, 0);
    view.networkAndPersistenceZero();
  });

  await t.test("等待授权时按 Escape 立即取消，迟到授权释放音轨且不进入录音态", async (st) => {
    const view = mountRetryVoice(st, { deferGetUserMedia: true });
    view.click("开始录音");
    assert.equal(view.getUserMediaCalls(), 1);

    const esc = new Event("keydown");
    Object.defineProperty(esc, "key", { value: "Escape" });
    view.docTarget.dispatchEvent(esc);
    view.getTree();

    view.pendingMedia[0].resolveStream(1);
    await view.settle();
    assert.equal(view.activeTracks(), 0);
    assert.equal(view.button("停止录音"), undefined, "迟到授权不得让组件进入录音中");
    assert.ok(view.button("开始录音"), "取消后回到可开始状态");
    view.networkAndPersistenceZero();
  });

  await t.test("卸载旧实例后启动新实例，旧实例迟到授权不得更新新实例", async (st) => {
    const first = mountRetryVoice(st, { deferGetUserMedia: true });
    first.click("开始录音");
    assert.equal(first.pendingMedia.length, 1);
    first.unmount();

    const second = mountRetryVoice(st, { deferGetUserMedia: true });
    assert.equal(second.getUserMediaCalls(), 0);

    first.pendingMedia[0].resolveStream(2);
    await flushMicrotasks();
    assert.equal(first.activeTracks(), 0, "旧实例迟到音轨必须全部释放");
    assert.equal(second.button("停止录音"), undefined, "新实例状态不受旧回调影响");
    assert.ok(second.button("开始录音"));
    second.networkAndPersistenceZero();
  });

  await t.test("等待授权时切到后台，迟到授权释放音轨并提示返回文字", async (st) => {
    const view = mountRetryVoice(st, { deferGetUserMedia: true });
    view.click("开始录音");
    view.docTarget.visibilityState = "hidden";
    view.docTarget.dispatchEvent(new Event("visibilitychange"));
    view.getTree();

    view.pendingMedia[0].resolveStream(1);
    await view.settle();
    assert.equal(view.activeTracks(), 0);
    assert.equal(view.button("停止录音"), undefined);
    assert.match(view.text(), /后台/);
    assert.match(view.text(), /文字/);
    view.networkAndPersistenceZero();
  });

  await t.test("等待授权或 AudioContext.resume 挂起时卸载，迟到拒绝或恢复均释放资源且不抛异常", async (st) => {
    const rejectedLate = mountRetryVoice(st, { deferGetUserMedia: true });
    rejectedLate.click("开始录音");
    rejectedLate.unmount();
    rejectedLate.pendingMedia[0].reject(new DOMException("late deny", "NotAllowedError"));
    await flushMicrotasks();
    assert.equal(rejectedLate.activeTracks(), 0);
    assert.equal(rejectedLate.createdUrls.length, 0);
    rejectedLate.networkAndPersistenceZero();

    const resumeLate = mountRetryVoice(st, { suspendedAudioContext: true, deferAudioResume: true });
    resumeLate.click("开始录音");
    await flushMicrotasks();
    assert.equal(resumeLate.pendingResumes.length, 1);
    assert.equal(resumeLate.activeTracks(), 1);
    resumeLate.click("返回文字");
    assert.equal(resumeLate.activeTracks(), 0, "返回文字须立即停止已获取音轨");
    assert.equal(resumeLate.audioCtxClosed(), 1, "返回文字须立即关闭 AudioContext");
    resumeLate.unmount();
    resumeLate.pendingResumes[0].resolve();
    await flushMicrotasks();
    assert.equal(resumeLate.activeTracks(), 0);
    assert.equal(resumeLate.createdUrls.length, 0);
    resumeLate.networkAndPersistenceZero();
  });
});

test("RetryVoice：空音频、切后台自动停录、120 秒到时停录及手动/自动并发停止去重", async (t) => {
  await t.test("空音频报错且可返回文字或重录", async (st) => {
    const view = mountRetryVoice(st);
    view.click("开始录音");
    await view.settle();
    assert.equal(view.activeTracks(), 1);
    view.click("停止录音");
    await view.settle();
    assert.equal(view.activeTracks(), 0);
    assert.equal(view.intervals.size, 0);
    assert.equal(view.createdUrls.length, 0);
    const alertNode = findNodes(view.getTree(), (n) => n.props?.role === "alert")[0];
    assert.ok(alertNode);
    assert.match(textContent(alertNode), /未采集到有效|文字/);
    assert.doesNotMatch(textContent(alertNode), /上传音频|上传文件/);
    view.networkAndPersistenceZero();
  });

  await t.test("切后台自动停止生成本机试听并清理音轨与计时器", async (st) => {
    const view = mountRetryVoice(st);
    view.click("开始录音");
    await view.settle();
    view.feedSamples(1.2, 0.2);
    view.docTarget.visibilityState = "hidden";
    view.docTarget.dispatchEvent(new Event("visibilitychange"));
    await view.settle();

    assert.equal(view.activeTracks(), 0);
    assert.equal(view.intervals.size, 0);
    assert.equal(view.createdUrls.length, 1);
    assert.match(view.text(), /后台/);
    assert.ok(view.button("试听"));
    assert.ok(view.button("重录"));
    assert.ok(view.button("删除录音"));
    view.networkAndPersistenceZero();
  });

  await t.test("达到 120 秒上限自动停止且只创建 1 个对象 URL", async (st) => {
    const view = mountRetryVoice(st);
    view.click("开始录音");
    await view.settle();
    view.feedSamples(1, 0.25);
    view.advanceTime(120_000);
    await view.settle();

    assert.equal(view.activeTracks(), 0);
    assert.equal(view.intervals.size, 0);
    assert.equal(view.createdUrls.length, 1);
    assert.match(view.text(), /120\s*秒|上限/);
    assert.ok(view.button("试听"));
    view.networkAndPersistenceZero();
  });

  await t.test("手动停止与自动停止同时触发时仅处理一次，不重复创建或泄漏 URL", async (st) => {
    const view = mountRetryVoice(st);
    view.click("开始录音");
    await view.settle();
    view.feedSamples(1, 0.3);

    // 同一步中同时触发后台自动停止与手动点击停止录音
    const stopBtn = view.button("停止录音");
    assert.ok(stopBtn);
    view.docTarget.visibilityState = "hidden";
    view.docTarget.dispatchEvent(new Event("visibilitychange"));
    stopBtn.props.onClick({ preventDefault() {} });
    await view.settle();

    assert.equal(view.activeTracks(), 0);
    assert.equal(view.intervals.size, 0);
    assert.equal(view.createdUrls.length, 1, "并发停止只能创建 1 个对象 URL");
    assert.equal(view.revokedUrls.length, 0);

    view.click("删除录音");
    assert.deepEqual(view.revokedUrls, view.createdUrls);
    view.networkAndPersistenceZero();
  });
});

test("RetryVoice：异常停止、快速连点防并行录制、重录先停播释源再建新录音", async (t) => {
  await t.test("快速连点开始录音不触发并行 getUserMedia", async (st) => {
    const view = mountRetryVoice(st, { deferGetUserMedia: true });
    const startBtn = view.button("开始录音");
    startBtn.props.onClick({ preventDefault() {} });
    startBtn.props.onClick({ preventDefault() {} });
    startBtn.props.onClick({ preventDefault() {} });
    assert.equal(view.getUserMediaCalls(), 1, "快速连点只能发起 1 次麦克风申请");

    view.pendingMedia[0].resolveStream(1);
    await view.settle();
    assert.equal(view.activeTracks(), 1);
    view.unmount();
    assert.equal(view.activeTracks(), 0);
    view.networkAndPersistenceZero();
  });

  await t.test("试听中快速连点重录：先暂停并解除音源、释放旧 URL，且不并行录制", async (st) => {
    const view = mountRetryVoice(st);
    view.click("开始录音");
    await view.settle();
    view.feedSamples(1, 0.2);
    view.click("停止录音");
    await view.settle();

    const firstUrl = view.createdUrls[0];
    assert.ok(firstUrl);
    view.click("试听");
    await view.settle();
    const firstAudio = view.audioTracker.elements[0];
    assert.ok(firstAudio);
    assert.equal(firstAudio.paused, false);
    assert.ok(view.button("暂停试听"));

    // 快速连点重录按钮两次
    const rerecordBtn = view.button("重录");
    assert.ok(rerecordBtn);
    rerecordBtn.props.onClick({ preventDefault() {} });
    rerecordBtn.props.onClick({ preventDefault() {} });
    await view.settle();

    assert.equal(firstAudio.paused, true, "重录前必须先暂停旧播放器");
    assert.ok(firstAudio.removedAttrs.includes("src"), "重录前必须解除旧音源");
    assert.ok(firstAudio.loadCalls >= 1, "重录前必须调用 load() 重置媒体元素");
    assert.deepEqual(view.revokedUrls, [firstUrl], "重录前必须释放旧 Object URL");
    assert.equal(view.getUserMediaCalls(), 2, "重录连点仅发起 1 次新的 getUserMedia");
    assert.equal(view.activeTracks(), 1);

    view.feedSamples(1, 0.25);
    view.click("停止录音");
    await view.settle();
    assert.equal(view.createdUrls.length, 2);
    assert.equal(view.activeTracks(), 0);

    view.unmount();
    assert.deepEqual(view.revokedUrls, view.createdUrls, "卸载后 100% 释放所有 URL");
    view.networkAndPersistenceZero();
  });

  await t.test("播放失败降级为提示，快速连点试听不触发自暂停或误报错，删除后焦点回到开始录音且迟到 play() 不更新状态", async (st) => {
    const view = mountRetryVoice(st);
    assert.deepEqual(view.focusedLabels, ["本机口述练习"], "挂载时焦点应进入口述标题");
    view.click("开始录音");
    await view.settle();
    view.feedSamples(0.8, 0.2);
    view.click("停止录音");
    await view.settle();

    // 1) 延迟 play() 未决期间快速连点「试听」三次 -> 只发起 1 次 play()，不自暂停、不报假错误
    view.audioTracker.deferPlay = true;
    const playBtn = view.button("试听");
    assert.ok(playBtn);
    playBtn.props.onClick({ preventDefault() {} });
    playBtn.props.onClick({ preventDefault() {} });
    playBtn.props.onClick({ preventDefault() {} });
    assert.equal(view.audioTracker.playCalls, 1, "play() 未决期间快速连点试听只允许调用 1 次 play()");
    assert.equal(view.audioTracker.pendingPlays.length, 1);
    const firstPending = view.audioTracker.pendingPlays[0];
    firstPending.el.paused = false;
    firstPending.resolve();
    await view.settle();
    assert.equal(firstPending.el.pauseCalls, 0, "快速连点试听不得触发自暂停");
    assert.equal(findNodes(view.getTree(), (n) => n.props?.role === "alert").length, 0, "不得弹出虚假播放失败提示");
    assert.ok(view.button("暂停试听"));
    view.click("暂停试听");
    await view.settle();
    assert.ok(view.button("试听"));

    // 2) 播放失败降级为可继续操作的提示
    view.audioTracker.deferPlay = false;
    view.audioTracker.failNextPlay = true;
    view.click("试听");
    await view.settle();
    const alertNode = findNodes(view.getTree(), (n) => n.props?.role === "alert")[0];
    assert.ok(alertNode);
    assert.match(textContent(alertNode), /播放|重录|文字/);

    // 3) 延迟 play() 期间点击删除 -> 迟到 resolve 必须暂停并忽略，且删除后键盘焦点移回「开始录音」
    view.audioTracker.deferPlay = true;
    view.click("试听");
    assert.equal(view.audioTracker.pendingPlays.length, 2);
    const focusCountBeforeDelete = view.focusedLabels.length;
    view.click("删除录音");
    assert.equal(
      view.focusedLabels[focusCountBeforeDelete],
      "开始录音",
      "删除录音切回空闲态并挂载「开始录音」按钮后，键盘焦点必须落回「开始录音」",
    );
    const pending = view.audioTracker.pendingPlays[1];
    pending.resolve();
    await view.settle();
    assert.equal(pending.el.paused, true);
    assert.equal(view.button("暂停试听"), undefined);
    assert.deepEqual(view.revokedUrls, view.createdUrls);
    view.networkAndPersistenceZero();
  });
});

test("RetryVoice：切到后台暂停试听，保留进度和音频，回到前台须主动继续", async (t) => {
  const view = mountRetryVoice(t);
  view.click("开始录音");
  await view.settle();
  view.feedSamples(8);
  view.click("停止录音");
  await view.settle();
  view.click("试听");
  await view.settle();
  const audio = view.audioTracker.elements[0];
  audio.currentTime = 3;
  view.docTarget.visibilityState = "hidden";
  view.docTarget.dispatchEvent(new Event("visibilitychange"));
  await view.settle();
  assert.equal(audio.paused, true);
  assert.ok(view.button("试听"));
  assert.match(view.text(), /试听已暂停/);
  assert.equal(view.revokedUrls.length, 0);
  view.docTarget.visibilityState = "visible";
  view.docTarget.dispatchEvent(new Event("visibilitychange"));
  await view.settle();
  assert.equal(audio.playCalls, 1);
  assert.equal(audio.currentTime, 3);
  view.click("试听");
  await view.settle();
  assert.ok(view.button("暂停试听"));
  assert.doesNotMatch(view.text(), /试听已暂停/);
  view.networkAndPersistenceZero();
});

test("RetryVoice：准备播放时切后台，迟到的播放回执和原生播放事件不会恢复试听", async (t) => {
  const view = mountRetryVoice(t);
  view.click("开始录音");
  await view.settle();
  view.feedSamples();
  view.click("停止录音");
  await view.settle();
  view.audioTracker.deferPlay = true;
  view.click("试听");
  const { el, resolve } = view.audioTracker.pendingPlays[0];
  view.docTarget.visibilityState = "hidden";
  view.docTarget.dispatchEvent(new Event("visibilitychange"));
  assert.ok(el.pauseCalls > 0);
  el.paused = false;
  el.onplay();
  resolve();
  await view.settle();
  assert.equal(el.paused, true);
  assert.ok(view.button("试听"));
  assert.doesNotMatch(view.text(), /播放失败/);
});

test("RetryVoice：试听故障只提示播放异常，保留已录片段并允许重试", async (t) => {
  const view = mountRetryVoice(t);
  view.click("开始录音");
  await view.settle();
  view.feedSamples();
  view.click("停止录音");
  await view.settle();
  assert.match(view.text(), /重录.*清除/);
  view.audioTracker.failNextPlay = true;
  view.click("试听");
  await view.settle();
  assert.match(view.text(), /试听失败/);
  assert.doesNotMatch(view.text(), /未能完成本机录音|可试听|录音已就绪/);
  assert.equal(view.revokedUrls.length, 0);
  view.click("试听");
  await view.settle();
  assert.doesNotMatch(view.text(), /试听失败/);
  assert.ok(view.button("暂停试听"));
});

test("RetryVoice：试听中直接卸载时，解绑 DOM ref 前就要停播、解除音源并释放 URL", async (t) => {
  const view = mountRetryVoice(t);
  view.click("开始录音");
  await view.settle();
  view.feedSamples();
  view.click("停止录音");
  await view.settle();
  view.click("试听");
  await view.settle();
  const audio = view.audioTracker.elements[0];
  assert.equal(audio.paused, false);
  view.unmount();
  assert.equal(audio.paused, true);
  assert.equal(audio.src, "");
  assert.ok(audio.loadCalls > 0);
  assert.deepEqual(view.revokedUrls, view.createdUrls);
});

test("RetryVoice：授权、停止和重试切换时焦点跟随可用操作，保留用户主动移走的焦点", async (t) => {
  const view = mountRetryVoice(t, { deferGetUserMedia: true });
  view.click("开始录音");
  view.pendingMedia[0].resolveStream();
  await view.settle();
  assert.equal(view.focusedLabels.at(-1), "停止录音");
  view.click("停止录音"); // 空音频，允许重新开始
  await view.settle();
  assert.equal(view.focusedLabels.at(-1), "开始录音");
  view.click("开始录音");
  view.pendingMedia[1].resolveStream();
  await view.settle();
  view.feedSamples();
  view.click("停止录音");
  await view.settle();
  assert.equal(view.focusedLabels.at(-1), "试听");
  view.click("重录");
  const before = view.focusedLabels.length;
  view.docTarget.activeElement = { textContent: "返回文字" };
  view.pendingMedia[2].resolveStream();
  await view.settle();
  assert.equal(view.focusedLabels.length, before, "异步授权后不要抢走返回文字焦点");
});

for (const mode of ["手动停止", "自动停止"]) {
  test(`RetryVoice：${mode}后创建本机试听地址失败时允许重试，不停留在整理中`, async (t) => {
    const view = mountRetryVoice(t, { urlError: true });
    view.click("开始录音");
    await view.settle();
    view.feedSamples();
    if (mode === "手动停止") view.click("停止录音");
    else view.advanceTime(120_000);
    await view.settle();
    assert.ok(view.button("开始录音"));
    assert.match(view.text(), /无法.*试听/);
    assert.doesNotMatch(view.text(), /整理中|可试听/);
    assert.equal(view.activeTracks(), 0);
    assert.equal(view.intervals.size, 0);
    assert.equal(view.createdUrls.length, 0);
  });
}

test("RetryVoice：原生停止播放先于 play() 返回时，迟到的结果不能复活已结束的播放", async (t) => {
  const view = mountRetryVoice(t);
  view.click("开始录音");
  await view.settle();
  view.feedSamples();
  view.click("停止录音");
  await view.settle();
  view.audioTracker.deferPlay = true;
  for (const event of ["onpause", "onended", "onerror"]) {
    view.click("试听");
    const pending = view.audioTracker.pendingPlays.at(-1);
    pending.el[event]();
    pending.resolve();
    await view.settle();
    assert.ok(view.button("试听"), event);
    assert.equal(view.button("暂停试听"), undefined);
  }
});

test("RetryVoice：连续 3 轮录制→试听→删除后，活动音轨为 0、对象 URL 100% 释放且零网络与持久化写入", async (t) => {
  const view = mountRetryVoice(t);

  for (let round = 1; round <= 3; round += 1) {
    view.click("开始录音");
    await view.settle();
    assert.equal(view.activeTracks(), 1, `第 ${round} 轮录音期间活动音轨应为 1`);
    view.feedSamples(0.6 + round * 0.2, 0.2);
    view.advanceTime(600);

    view.click("停止录音");
    await view.settle();
    assert.equal(view.activeTracks(), 0, `第 ${round} 轮停止后活动音轨必须为 0`);
    assert.equal(view.intervals.size, 0, `第 ${round} 轮停止后无残留计时器`);
    assert.equal(view.createdUrls.length, round);

    const audioNode = findNodes(view.getTree(), (n) => n.type === "audio")[0];
    assert.ok(audioNode, `第 ${round} 轮必须渲染本机试听元素`);
    assert.equal(audioNode.props.controlsList, "nodownload", "试听元素禁止提供下载导出入口");

    view.click("试听");
    await view.settle();
    assert.ok(view.button("暂停试听"));
    view.click("暂停试听");
    await view.settle();
    assert.ok(view.button("试听"));
    view.click("试听");
    await view.settle();

    view.click("删除录音");
    await view.settle();
    assert.equal(view.activeTracks(), 0);
    assert.equal(view.revokedUrls.length, round, `第 ${round} 轮删除后必须释放该轮 URL`);
    assert.equal(view.revokedUrls[round - 1], view.createdUrls[round - 1]);
    assert.equal(findNodes(view.getTree(), (n) => n.type === "audio").length, 0);
    assert.ok(view.button("开始录音"));
  }

  assert.equal(view.createdUrls.length, 3);
  assert.deepEqual(view.revokedUrls, view.createdUrls, "3 轮创建的对象 URL 必须 100% 释放");
  assert.equal(view.activeTracks(), 0, "最终活动音轨必须为 0");
  assert.equal(view.audioCtxClosed(), view.audioCtxCreated(), "所有 AudioContext 必须关闭");
  view.networkAndPersistenceZero();
});

test("RetryVoice：并发到时停止、录音/试听中 Escape 与返回、异常停止及慢停止卸载清理", async (t) => {
  await t.test("手动停止与 120 秒到时自动停止并发触发时仅处理一次，不重复创建 URL", async (st) => {
    const view = mountRetryVoice(st);
    view.click("开始录音");
    await view.settle();
    view.feedSamples(1, 0.3);

    const stopBtn = view.button("停止录音");
    assert.ok(stopBtn);
    view.advanceTime(120_000);
    stopBtn.props.onClick({ preventDefault() {} });
    await view.settle();

    assert.equal(view.activeTracks(), 0);
    assert.equal(view.intervals.size, 0);
    assert.equal(view.createdUrls.length, 1);
    view.unmount();
    assert.deepEqual(view.revokedUrls, view.createdUrls);
    view.networkAndPersistenceZero();
  });

  await t.test("录音中或试听中按 Escape / 点返回文字同步释放音轨、播放器与对象 URL", async (st) => {
    const recEsc = mountRetryVoice(st);
    recEsc.click("开始录音");
    await recEsc.settle();
    recEsc.feedSamples(0.8, 0.2);
    assert.equal(recEsc.activeTracks(), 1);
    const esc1 = new Event("keydown");
    Object.defineProperty(esc1, "key", { value: "Escape" });
    recEsc.docTarget.dispatchEvent(esc1);
    recEsc.getTree();
    assert.equal(recEsc.activeTracks(), 0, "录音中按 Escape 必须同步释放音轨");
    assert.equal(recEsc.intervals.size, 0, "录音中按 Escape 必须同步清除计时器");
    assert.equal(recEsc.createdUrls.length, 0);
    recEsc.networkAndPersistenceZero();
    recEsc.unmount();

    const playBack = mountRetryVoice(st);
    playBack.click("开始录音");
    await playBack.settle();
    playBack.feedSamples(1, 0.2);
    playBack.click("停止录音");
    await playBack.settle();
    playBack.click("试听");
    await playBack.settle();
    const audioEl = playBack.audioTracker.elements[0];
    assert.equal(audioEl.paused, false);
    playBack.click("返回文字");
    assert.equal(playBack.backCalls(), 1);
    assert.equal(audioEl.paused, true, "返回文字前必须同步暂停试听");
    assert.ok(audioEl.removedAttrs.includes("src"), "返回文字前必须解除音源");
    assert.deepEqual(playBack.revokedUrls, playBack.createdUrls, "返回文字前必须释放对象 URL");
    playBack.networkAndPersistenceZero();
    playBack.unmount();

    const playEsc = mountRetryVoice(st);
    playEsc.click("开始录音");
    await playEsc.settle();
    playEsc.feedSamples(1, 0.2);
    playEsc.click("停止录音");
    await playEsc.settle();
    playEsc.click("试听");
    await playEsc.settle();
    const escAudio = playEsc.audioTracker.elements[0];
    const esc2 = new Event("keydown");
    Object.defineProperty(esc2, "key", { value: "Escape" });
    playEsc.docTarget.dispatchEvent(esc2);
    playEsc.getTree();
    assert.equal(escAudio.paused, true, "试听中按 Escape 必须暂停播放器");
    assert.ok(escAudio.removedAttrs.includes("src"), "试听中按 Escape 必须解除音源");
    assert.deepEqual(playEsc.revokedUrls, playEsc.createdUrls, "试听中按 Escape 必须释放对象 URL");
    playEsc.networkAndPersistenceZero();
  });

  await t.test("异常停止（stop 拒绝或 onError 含上传文案）及慢停止中途返回卸载均无泄漏", async (st) => {
    const created = [];
    const revoked = [];
    const restore = installGlobals({
      document: Object.assign(new EventTarget(), { visibilityState: "visible" }),
      window: new EventTarget(),
      URL: {
        createObjectURL: () => {
          const u = `blob:custom/${created.length + 1}`;
          created.push(u);
          return u;
        },
        revokeObjectURL: (u) => { revoked.push(u); },
      },
    });
    const driver = createHookDriver();
    st.after(() => {
      driver.unmount();
      restore();
    });

    let disposeCalls = 0;
    let stopResolver = null;
    let stopRejecter = null;
    let recorderOpts = null;
    let backCalls = 0;
    let idSeq = 0;
    const load = createSourceLoader({
      mocks: {
        react: { ...React, ...driver.hooks, useId: () => `err-${++idSeq}` },
        "@/components/ui/Button": {
          Button: ({ children, loading, loadingLabel, disabled, onClick, icon: _i, variant: _v, size: _s, iconOnly: _o, ...rest }) =>
            React.createElement("button", { ...rest, disabled: Boolean(disabled || loading), onClick }, loading && loadingLabel ? loadingLabel : children),
        },
        "@/lib/audio-recorder": {
          mapRecorderError: (e) => (e instanceof Error ? e.message : String(e)),
          createVoiceRecorder: (opts) => {
            recorderOpts = opts;
            return {
              async start() {},
              stop: () => new Promise((resolve, reject) => {
                stopResolver = resolve;
                stopRejecter = reject;
              }),
              dispose() { disposeCalls += 1; },
            };
          },
        },
      },
    });
    const { RetryVoice } = load("components/domain/RetryVoice.tsx");
    driver.mount(() => RetryVoice({ onBack: () => { backCalls += 1; } }));
    const tree = () => expandLite(driver.flush());
    const clickBtn = (label) => {
      const btn = findNodes(tree(), (n) => n.type === "button" && textContent(n).trim() === label)[0];
      assert.ok(btn, `缺少按钮 ${label}`);
      btn.props.onClick?.({ preventDefault() {} });
      tree();
    };

    // 1) stop() 抛出异常且含上传文案 -> 改写为文字退路并释放
    clickBtn("开始录音");
    await flushMicrotasks();
    tree();
    clickBtn("停止录音");
    stopRejecter(new Error("编码失败，请直接上传音频文件"));
    await flushMicrotasks();
    const alert1 = textContent(findNodes(tree(), (n) => n.props?.role === "alert")[0]);
    assert.match(alert1, /文字/);
    assert.doesNotMatch(alert1, /上传音频|上传文件/);
    assert.ok(disposeCalls >= 1);

    // 2) onError 含 8 MiB / 上传文案 -> 改写为文字退路
    clickBtn("开始录音");
    await flushMicrotasks();
    tree();
    recorderOpts.onError("录音超过 8 MiB 上限，请缩短后直接上传音频文件。");
    const alert2 = textContent(findNodes(tree(), (n) => n.props?.role === "alert")[0]);
    assert.match(alert2, /8 MiB/);
    assert.match(alert2, /文字/);
    assert.doesNotMatch(alert2, /上传音频|上传文件/);

    // 3) 慢停止中途点击返回文字并卸载 -> 迟到 RecordedAudio 不得创建对象 URL 或更新状态
    clickBtn("开始录音");
    await flushMicrotasks();
    tree();
    clickBtn("停止录音");
    clickBtn("返回文字");
    assert.equal(backCalls, 1);
    driver.unmount();
    stopResolver({
      blob: new Blob([new Uint8Array(64)], { type: "audio/wav" }),
      file: new File([new Uint8Array(64)], "late.wav", { type: "audio/wav" }),
      durationMs: 1000,
      mimeType: "audio/wav",
    });
    await flushMicrotasks();
    assert.equal(created.length, 0, "返回并卸载后迟到 stop() 不得创建对象 URL");
    assert.equal(revoked.length, 0);
  });
});

test("RetryVoice：使用真实 Button/Badge/Notice 组件渲染且无跨模块依赖", () => {
  const driver = createPageDriver();
  const load = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks },
    },
  });
  const { RetryVoice } = load("components/domain/RetryVoice.tsx");
  const tree = driver.render(() => React.createElement(RetryVoice, { onBack() {} }));
  const text = textContent(tree);
  assert.match(text, /本机口述练习/);
  assert.match(text, /开始录音/);
  assert.match(text, /返回文字/);
  assert.match(text, /120\s*秒/);
  assert.match(text, /不上传/);
  assert.equal(findNodes(tree, (n) => n.type === "input" && n.props.type === "file").length, 0);
});
