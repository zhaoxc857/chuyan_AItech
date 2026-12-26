import assert from "node:assert/strict";
import test from "node:test";
import * as React from "react";
import { createHookDriver } from "./hook-driver.mjs";
import { createSourceLoader } from "./load-source.mjs";
import { createPageDriver, findNodes, textContent } from "./page-driver.mjs";

const original = "尽快反馈。";
const revised = "我在今天 16 点前发处理结果。";
const question = "我什么时候能收到处理结果？";
const d62Coach = {
  listener: "谁会在什么时间交付什么？",
  checks: [
    { label: "我说清了负责人", prompt: "说出负责这件事的人。" },
    { label: "我说明了时间", prompt: "约定一个明确的截止时间。" },
    { label: "我说明了交付物", prompt: "写出对方会收到什么。" },
  ],
};

function createRetryHarness(initialProps = {}) {
  const driver = createPageDriver();
  const load = createSourceLoader({
    mocks: {
      react: { ...React, ...driver.hooks },
    },
  });
  const { RoundRetry } = load("components/domain/RoundRetry.tsx");
  let closed = 0;
  let currentKey = "u1:s1:utt2:D6.2";
  let currentProps = {
    ordinal: 2,
    question,
    original,
    criterionCode: "D6.2",
    coach: d62Coach,
    onClose() {
      closed += 1;
    },
    ...initialProps,
  };
  let tree;

  function render(nextProps, nextKey) {
    if (nextProps) currentProps = { ...currentProps, ...nextProps };
    if (nextKey !== undefined) currentKey = nextKey;
    tree = driver.render(() =>
      React.createElement(RoundRetry, { key: currentKey, ...currentProps }),
    );
    return tree;
  }

  function unmount() {
    tree = driver.render(() => null);
  }

  function nodes(type) {
    return findNodes(tree, (node) => node.type === type);
  }

  function buttons(label) {
    return nodes("button").filter(
      (node) => textContent(node) === label || node.props["aria-label"] === label,
    );
  }

  function button(label) {
    const matches = buttons(label);
    assert.equal(matches.length, 1, `应恰好找到一个按钮：${label}`);
    return matches[0].props;
  }

  render();

  return {
    hooks: driver.hooks,
    get tree() {
      return tree;
    },
    get closed() {
      return closed;
    },
    nodes,
    buttons,
    button,
    render,
    unmount,
    text: () => textContent(tree),
    click(label) {
      const action = button(label);
      assert.ok(!action.disabled, `按钮不可点击：${label}`);
      action.onClick({ preventDefault() {} });
      render();
    },
    type(value) {
      const area = nodes("textarea")[0];
      assert.ok(area, "当前视图不存在文本输入框");
      area.props.onChange({ target: { value } });
      render();
    },
    keydown(event) {
      const area = nodes("textarea")[0];
      assert.ok(area, "当前视图不存在文本输入框");
      let prevented = false;
      area.props.onKeyDown({
        key: "Enter",
        ctrlKey: true,
        metaKey: false,
        repeat: false,
        keyCode: 13,
        nativeEvent: { isComposing: false },
        preventDefault() {
          prevented = true;
        },
        ...event,
      });
      render();
      return prevented;
    },
    check(index, checked = true) {
      nodes("input")[index].props.onChange({ target: { checked } });
      render();
    },
  };
}

test("盲答初态不泄露原答或自检，按需提示仅展示听者问题与练习动作，实质修改才开自检且不宣称进步", () => {
  const page = createRetryHarness();
  assert.match(page.text(), /重答第 2 轮/);
  assert.ok(page.text().includes(question));
  assert.doesNotMatch(
    page.text(),
    /尽快反馈|谁会在什么时间|说明由谁在什么时间前完成哪一步|我说清了负责人|重答自检/,
  );
  assert.equal(page.buttons("口述练习").length, 0, "未传 renderVoice 时必须隐藏口述入口");
  assert.match(page.text(), /仅在本机练习.*不上传.*不影响原成绩.*关闭后清空/);

  const area = page.nodes("textarea")[0].props;
  assert.equal(area.value, "");
  assert.equal(area.autoComplete, "off");
  assert.equal(area.spellCheck, false);
  assert.ok(
    page.nodes("label").some(
      (node) => node.props.htmlFor === area.id && textContent(node) === "这次的回答",
    ),
  );
  assert.ok(area["aria-describedby"]);
  assert.equal(page.button("给我提示")["aria-expanded"], false);

  page.click("给我提示");
  assert.equal(page.button("收起提示")["aria-expanded"], true);
  assert.match(page.text(), /谁会在什么时间交付什么/);
  assert.match(page.text(), /说明由谁在什么时间前完成哪一步/);
  assert.doesNotMatch(page.text(), /尽快反馈|我说清了负责人|重答自检/);

  page.click("收起提示");
  assert.doesNotMatch(page.text(), /谁会在什么时间交付什么/);

  page.type(revised);
  page.click("对照原回答");
  assert.deepEqual(page.nodes("blockquote").map(textContent), [original, revised]);
  assert.ok(page.nodes("ins").length >= 1, "实质新增内容应以 ins 标出");
  assert.match(page.text(), /重答自检.*负责人.*时间.*交付物.*负责这件事的人/);
  assert.doesNotMatch(page.text(), /明确的截止时间|对方会收到什么/);

  page.check(0, true);
  assert.match(page.text(), /明确的截止时间/);
  assert.doesNotMatch(page.text(), /负责这件事的人|对方会收到什么/);

  page.check(1, true);
  assert.match(page.text(), /对方会收到什么/);

  page.check(2, true);
  assert.doesNotMatch(page.text(), /进步|已提升|已达标|分数提高|加分|复评|保存草稿/);
  assert.match(page.text(), /追问/);

  page.check(0, false);
  assert.match(page.text(), /负责这件事的人/);

  page.click("继续编辑");
  assert.equal(page.nodes("textarea")[0].props.value, revised);
  assert.doesNotMatch(page.text(), /尽快反馈|重答自检/);

  page.click("对照原回答");
  assert.ok(page.nodes("input").every((node) => !node.props.checked), "重新对照时自检必须重置");

  page.click("再答一次");
  assert.equal(page.nodes("textarea")[0].props.value, "");
  assert.doesNotMatch(page.text(), /尽快反馈|谁会在什么时间|我说清了负责人|重答自检/);
});

test("带着一项具体目标重答，写完再核对上一版与这次亲自勾选的要点", () => {
  const page = createRetryHarness({
    renderVoice: onBack => React.createElement("button", { type: "button", onClick: onBack }, "返回文字"),
  });
  const first = "处理结果我来发。";
  page.type(first);
  page.click("对照原回答");
  page.check(0);
  page.check(2);
  page.click("再答一次");
  const editor = page.nodes("textarea")[0];
  assert.equal(editor.props.value, "");
  assert.equal(page.nodes("input").length, 0);
  assert.doesNotMatch(page.text(), /尽快反馈|处理结果我来发|重答自检|负责这件事的人|对方会收到什么/);
  const target = findNodes(page.tree, n => n.props?.id && textContent(n).includes("约定一个明确的截止时间"));
  assert.ok(target.some(n => editor.props["aria-describedby"].split(" ").includes(n.props.id)));
  page.type(revised);
  page.click("口述练习");
  assert.match(page.text(), /约定一个明确的截止时间/);
  assert.doesNotMatch(page.text(), /尽快反馈|处理结果我来发/);
  page.click("返回文字");
  page.click("对照原回答");
  assert.ok(page.nodes("input").every(node => !node.props.checked));
  assert.match(textContent(page.nodes("details")[0]), /上次重答.*处理结果我来发/);
  const checks = () => page.nodes("label").map(textContent);
  assert.match(checks()[0], /负责人.*上次勾选/);
  assert.doesNotMatch(checks()[1], /勾选/);
  assert.match(page.text(), /约定一个明确的截止时间/);
  page.check(1);
  assert.match(checks()[1], /时间.*这次新勾选/);
  assert.match(page.text(), /负责这件事的人/);
  page.check(0);
  assert.match(checks()[0], /负责人.*两次都勾选/);
  assert.match(page.text(), /对方会收到什么/);
  assert.doesNotMatch(page.text(), /进步|退步|未做到|已达标|已提升|得分/);
  page.check(1, false);
  assert.doesNotMatch(checks()[1], /新勾选/);
  page.click("继续编辑");
  assert.doesNotMatch(page.text(), /尽快反馈|处理结果我来发/);
  page.click("对照原回答");
  assert.ok(page.nodes("input").every(node => !node.props.checked));
  assert.match(textContent(page.nodes("details")[0]), /处理结果我来发/);
  page.check(1);
  page.click("再答一次");
  assert.match(page.text(), /负责这件事的人/);
  page.type("我会发清单。");
  page.click("对照原回答");
  assert.match(textContent(page.nodes("details")[0]), /今天 16 点/);
  assert.doesNotMatch(page.text(), /处理结果我来发/);
});

test("跳过勾选、切换指标或关闭时不借用早先的重答记录，相同内容不推断提升", () => {
  const page = createRetryHarness();
  function practice() {
    page.type(revised);
    page.click("对照原回答");
    for (const i of [0, 1, 2]) page.check(i);
    page.click("再答一次");
    assert.match(page.text(), /更简短/);
    assert.doesNotMatch(page.text(), /今天 16 点|尽快反馈|重答自检/);
  }
  practice();
  page.type("我在今天16点前，发处理结果！");
  page.click("对照原回答");
  assert.match(page.text(), /上次重答.*忽略空格和标点.*文字相同/);
  assert.doesNotMatch(page.text(), /进步|已提升/);
  page.click("再答一次");
  assert.doesNotMatch(page.text(), /更简短/);
  page.type("我会及时回复。");
  page.click("对照原回答");
  assert.equal(page.nodes("details").length, 0);
  page.click("再答一次");
  practice();
  page.render({ criterionCode: "D1.1" });
  assert.doesNotMatch(page.text(), /更简短/);
  practice();
  page.unmount();
  page.render();
  assert.doesNotMatch(page.text(), /更简短/);
  page.type("我来完成。");
  page.click("对照原回答");
  assert.equal(page.nodes("details").length, 0);
});

test("未知指标码或 __proto__ 不会读取原型属性，标签原文按纯文本展示", () => {
  const page = createRetryHarness({ criterionCode: "__proto__" });
  page.click("给我提示");
  assert.match(page.text(), /谁会在什么时间交付什么/);
  assert.doesNotMatch(page.text(), /function|native code|\[object/);

  const rawHtml = "<i>今天 16 点前我来同步。</i>";
  page.type(rawHtml);
  page.click("对照原回答");
  assert.equal(page.nodes("i").length, 0);
  assert.equal(textContent(page.nodes("blockquote")[1]), rawHtml);
});

test("空白、零宽字符、纯标点与 1501 个𠮷禁用且不截断，1500 个𠮷可对照，长原答不崩溃", () => {
  const page = createRetryHarness();
  for (const draft of ["", " \t\n　", "\u200b", "\u200c\u200d\ufeff", " ，…。\u200b", "\ufe0f\u034f", "𠮷".repeat(1501)]) {
    page.type(draft);
    assert.equal(page.button("对照原回答").disabled, true, `非法草稿不应允许对照：${JSON.stringify(draft)}`);
    assert.equal(page.nodes("textarea")[0].props.value, draft, "输入不得截断");
    assert.doesNotMatch(page.text(), /尽快反馈|重答自检/);
  }
  assert.match(page.text(), /1501\/1500/);
  assert.match(page.text(), /请精简 1 个字/);
  assert.equal(page.nodes("textarea")[0].props["aria-invalid"], true);

  const exactLimit = "𠮷".repeat(1500);
  page.type(exactLimit);
  assert.match(page.text(), /1500\/1500/);
  assert.equal(page.nodes("textarea")[0].props["aria-invalid"], undefined);
  assert.equal(page.button("对照原回答").disabled, false);
  page.click("对照原回答");
  assert.equal(textContent(page.nodes("blockquote")[1]), exactLimit);

  const longOriginal = "原".repeat(1501);
  const longPage = createRetryHarness({ original: longOriginal });
  longPage.type(revised);
  longPage.click("对照原回答");
  assert.deepEqual(longPage.nodes("blockquote").map(textContent), [longOriginal, revised]);
  assert.match(longPage.text(), /原回答较长/);
  assert.equal(longPage.nodes("input").length, 0);
});

test("照抄原答或仅改空格标点只提示差异，不开放自检或宣称进步", () => {
  const page = createRetryHarness();
  for (const [draft, expected] of [
    [original, /相同/],
    ["尽快，反馈！", /标点/],
    [" 尽快 反馈 。 ", /标点/],
    ["尽快\u034f反馈。\ufe0f", /标点/],
  ]) {
    page.type(draft);
    page.click("对照原回答");
    assert.match(page.text(), expected);
    assert.doesNotMatch(page.text(), /自检|进步|已提升|已达标|分数提高/);
    assert.equal(page.nodes("input").length, 0);
    page.click("继续编辑");
    assert.equal(page.nodes("textarea")[0].props.value, draft);
  }
});

test("中文输入法组字期间 Escape 先留给输入法，组字完成后仍允许关闭并清理监听", (t) => {
  const previous = globalThis.window;
  const events = new EventTarget();
  globalThis.window = events;
  t.after(() => {
    if (previous === undefined) delete globalThis.window;
    else globalThis.window = previous;
  });
  const driver = createHookDriver();
  const load = createSourceLoader({
    mocks: { react: { ...React, ...driver.hooks, useId: () => "ime-id" } },
  });
  const { RoundRetry } = load("components/domain/RoundRetry.tsx");
  const tree = driver.mount(() => {
    const dialog = RoundRetry({
      ordinal: 2, question, original, criterionCode: "D6.2", coach: d62Coach, onClose() {},
    }).props.children;
    const panel = dialog.props.children;
    return panel.type(panel.props);
  });
  function findEditor(node) {
    if (!React.isValidElement(node)) return null;
    if (node.type === "textarea") return node;
    return React.Children.toArray(node.props.children).map(findEditor).find(Boolean);
  }
  const area = findEditor(tree);
  area.props.ref.current = events;
  function dispatchEscape() {
    const event = new Event("keydown");
    Object.defineProperty(event, "key", { value: "Escape" });
    let stopped = false;
    event.stopPropagation = () => { stopped = true; };
    events.dispatchEvent(event);
    return stopped;
  }
  area.props.onCompositionStart();
  assert.equal(dispatchEscape(), true);
  area.props.onCompositionEnd();
  assert.equal(dispatchEscape(), false);
  area.props.onCompositionStart();
  driver.unmount();
  assert.equal(dispatchEscape(), false);
});

test("中文输入法组合态、keyCode 229、长按与普通 Enter 均不提交，结束组合后 Ctrl/Meta+Enter 可对照", () => {
  const page = createRetryHarness();
  page.type(revised);

  // 1. compositionStart ~ compositionEnd 期间，快捷键和点击均不提交
  page.nodes("textarea")[0].props.onCompositionStart({});
  assert.equal(page.keydown({ key: "Enter", ctrlKey: true }), false);
  assert.doesNotMatch(page.text(), /尽快反馈|重答自检/);
  page.button("对照原回答").onClick({ preventDefault() {} });
  page.render();
  assert.doesNotMatch(page.text(), /尽快反馈|重答自检/);

  // 2. compositionEnd 后，但事件本身仍标 isComposing / keyCode=229 / repeat / 非快捷键也不提交
  page.nodes("textarea")[0].props.onCompositionEnd({});
  assert.equal(page.keydown({ nativeEvent: { isComposing: true } }), false);
  assert.equal(page.keydown({ keyCode: 229 }), false);
  assert.equal(page.keydown({ repeat: true }), false);
  assert.equal(page.keydown({ ctrlKey: false, metaKey: false }), false);
  assert.doesNotMatch(page.text(), /尽快反馈|重答自检/);

  // 3. 结束组合后 Ctrl+Enter 提交
  assert.equal(page.keydown({ key: "Enter", ctrlKey: true }), true);
  assert.deepEqual(page.nodes("blockquote").map(textContent), [original, revised]);

  // 4. 失焦也会清除残留组合态，避免点击按钮时卡死
  page.click("继续编辑");
  page.nodes("textarea")[0].props.onCompositionStart({});
  page.nodes("textarea")[0].props.onBlur({});
  page.click("对照原回答");
  assert.deepEqual(page.nodes("blockquote").map(textContent), [original, revised]);

  // 5. Meta+Enter 同样可用，但无效草稿不会提交
  page.click("再答一次");
  page.type("   ");
  assert.equal(page.keydown({ key: "Enter", metaKey: true }), true);
  assert.doesNotMatch(page.text(), /尽快反馈|重答自检/);

  page.type(revised);
  assert.equal(page.keydown({ key: "Enter", metaKey: true }), true);
  assert.deepEqual(page.nodes("blockquote").map(textContent), [original, revised]);
});

test("传入 renderVoice 时开放口述入口，口述保留问题与草稿，返回卸载口述并忽略误传参数", () => {
  let voiceMounts = 0;
  let capturedArgs = null;
  let hooks;

  function FakeVoice({ onBack }) {
    const [instance] = hooks.useState(() => ++voiceMounts);
    return React.createElement(
      "div",
      { "data-testid": "fake-voice" },
      React.createElement("p", null, `模拟口述实例 #${instance}`),
      React.createElement(
        "button",
        {
          type: "button",
          onClick: () => onBack("不应泄露进草稿的伪转写"),
        },
        "返回文字",
      ),
    );
  }

  const renderVoice = (...args) => {
    capturedArgs = args;
    return React.createElement(FakeVoice, { onBack: args[0] });
  };
  const page = createRetryHarness({ renderVoice });
  hooks = page.hooks;

  assert.equal(page.buttons("口述练习").length, 1);
  page.type("先暂存的文字草稿");
  page.click("口述练习");

  assert.equal(capturedArgs.length, 1, "renderVoice 只能收到 onBack 一个参数");
  assert.equal(typeof capturedArgs[0], "function");
  assert.ok(page.text().includes(question), "口述时必须保留本轮问题");
  assert.match(page.text(), /模拟口述实例 #1/);
  assert.equal(page.nodes("textarea").length, 0);
  assert.doesNotMatch(page.text(), /尽快反馈|重答自检/);

  // 返回文字：卸载 F、恢复文字草稿、忽略任何多余实参
  page.click("返回文字");
  assert.doesNotMatch(page.text(), /模拟口述实例/);
  assert.equal(page.nodes("textarea")[0].props.value, "先暂存的文字草稿");
  assert.doesNotMatch(page.text(), /伪转写/);

  // 再次进入口述：应为全新挂载实例（证明前一次已卸载而非隐藏）
  page.click("口述练习");
  assert.match(page.text(), /模拟口述实例 #2/);

  // 外部撤掉 renderVoice 后再重新传入：立即退回文字态并保留草稿，且不会自动弹回口述
  page.render({ renderVoice: undefined });
  assert.doesNotMatch(page.text(), /模拟口述实例/);
  assert.equal(page.buttons("口述练习").length, 0);
  assert.equal(page.nodes("textarea")[0].props.value, "先暂存的文字草稿");
  page.render({ renderVoice });
  assert.equal(page.buttons("口述练习").length, 1);
  assert.doesNotMatch(page.text(), /模拟口述实例/);

  // 经由“再答一次”后清空草稿并重置口述实例
  page.click("对照原回答");
  page.click("再答一次");
  assert.equal(page.nodes("textarea")[0].props.value, "");
  page.click("口述练习");
  assert.match(page.text(), /模拟口述实例 #3/);
});

test("关闭按钮、遮罩点击、隔离键变化与属性切换均彻底清理旧文字、提示、勾选与口述", () => {
  let voiceMounts = 0;
  let hooks;
  function FakeVoice({ onBack }) {
    const [instance] = hooks.useState(() => ++voiceMounts);
    return React.createElement(
      "div",
      null,
      React.createElement("p", null, `口述实例 #${instance}`),
      React.createElement("button", { type: "button", onClick: () => onBack() }, "返回文字"),
    );
  }

  const page = createRetryHarness({
    renderVoice: (onBack) => React.createElement(FakeVoice, { onBack }),
  });
  hooks = page.hooks;

  // 关闭按钮和遮罩点击触发 onClose
  page.click("关闭对话框");
  assert.equal(page.closed, 1);
  const scrim = page.nodes("div").find(
    (node) =>
      String(node.props.className).split(/\s+/).includes("cs-dialog-scrim") &&
      typeof node.props.onMouseDown === "function",
  );
  assert.ok(scrim);
  const fakeTarget = {};
  scrim.props.onMouseDown({ target: fakeTarget, currentTarget: {} });
  assert.equal(page.closed, 1, "点击弹窗内部不应关闭");
  scrim.props.onMouseDown({ target: fakeTarget, currentTarget: fakeTarget });
  assert.equal(page.closed, 2, "点击遮罩应触发 onClose");

  // 换隔离 key（换用户/换场/换轮/换指标）彻底重置
  page.click("给我提示");
  page.type("上一场草稿");
  page.click("口述练习");
  assert.match(page.text(), /口述实例 #1/);

  page.render({ ordinal: 3, question: "第三轮的新问题？", original: "第三轮原答。" }, "u2:s2:utt3:D4.2");
  assert.match(page.text(), /重答第 3 轮/);
  assert.match(page.text(), /第三轮的新问题/);
  assert.equal(page.nodes("textarea")[0].props.value, "");
  assert.doesNotMatch(page.text(), /上一场草稿|口述实例|谁会在什么时间/);

  // 即使父层未换 key，仅切换目标属性也会重置内部面板并卸载口述
  page.type("第三轮草稿");
  page.click("口述练习");
  assert.match(page.text(), /口述实例 #2/);
  page.render({ ordinal: 4, question: "第四轮问题？", original: "第四轮原答。", criterionCode: "D2.2" });
  assert.match(page.text(), /重答第 4 轮/);
  assert.equal(page.nodes("textarea")[0].props.value, "");
  assert.doesNotMatch(page.text(), /第三轮草稿|口述实例/);

  // 外部卸载后再重新打开
  page.type("关闭前未提交草稿");
  page.unmount();
  page.render();
  assert.equal(page.nodes("textarea")[0].props.value, "");
});

test("分别验证 RoundRetry 直接卸载的焦点恢复清理与 Dialog 关闭/Escape 路径（真实浏览器焦点另列清单）", (t) => {
  const prevDocument = globalThis.document;
  const prevWindow = globalThis.window;
  t.after(() => {
    if (prevDocument === undefined) delete globalThis.document;
    else globalThis.document = prevDocument;
    if (prevWindow === undefined) delete globalThis.window;
    else globalThis.window = prevWindow;
  });

  // 路径 A：RoundRetry 关闭即直接卸载（无 open=false 帧）
  for (const isConnected of [true, false]) {
    const trigger = {
      isConnected,
      focused: 0,
      focus() {
        this.focused += 1;
      },
    };
    globalThis.document = { activeElement: trigger };
    const driver = createHookDriver();
    const load = createSourceLoader({
      mocks: {
        react: { ...React, ...driver.hooks, useId: () => "retry-id" },
      },
    });
    const { RoundRetry } = load("components/domain/RoundRetry.tsx");
    driver.mount(() =>
      RoundRetry({
        ordinal: 2,
        question,
        original,
        criterionCode: "D6.2",
        coach: d62Coach,
        onClose() {},
      }),
    );
    assert.equal(trigger.focused, 0);
    driver.unmount();
    assert.equal(
      trigger.focused,
      isConnected ? 1 : 0,
      isConnected ? "已连接触发元素应在直接卸载时恢复焦点" : "已脱离 DOM 的元素不得强行聚焦",
    );
  }

  // 路径 B：Dialog 的 open=true -> open=false 关闭状态与 Escape 监听清理
  const listeners = new Map();
  let rafId = 0;
  const cancelled = [];
  const trigger = {
    isConnected: true,
    focused: 0,
    focus() {
      this.focused += 1;
    },
  };
  globalThis.document = {
    activeElement: trigger,
    addEventListener(type, fn, capture) {
      listeners.set(`${type}:${Boolean(capture)}`, fn);
    },
    removeEventListener(type, fn, capture) {
      const key = `${type}:${Boolean(capture)}`;
      if (listeners.get(key) === fn) listeners.delete(key);
    },
  };
  globalThis.window = {
    requestAnimationFrame() {
      return ++rafId;
    },
    cancelAnimationFrame(id) {
      cancelled.push(id);
    },
  };

  let closed = 0;
  let open = true;
  const dialogDriver = createHookDriver();
  const loadDialog = createSourceLoader({
    mocks: {
      react: { ...React, ...dialogDriver.hooks, useId: () => "dialog-id" },
    },
  });
  const { Dialog } = loadDialog("components/ui/Dialog.tsx");
  dialogDriver.mount(() =>
    Dialog({
      open,
      title: "重答第 2 轮",
      onClose() {
        closed += 1;
      },
      initialFocusSelector: "textarea",
    }),
  );
  const keydown = listeners.get("keydown:true");
  assert.equal(typeof keydown, "function", "Dialog 打开时应注册 Escape 监听");
  let stopped = false;
  keydown({
    key: "Escape",
    stopPropagation() {
      stopped = true;
    },
  });
  assert.equal(stopped, true);
  assert.equal(closed, 1);

  open = false;
  dialogDriver.render();
  assert.equal(trigger.focused, 1, "Dialog 从 open=true 切到 open=false 应归还焦点");
  assert.equal(listeners.size, 0, "Dialog 关闭后应移除键盘监听");
  assert.ok(cancelled.includes(rafId), "Dialog 关闭后应取消未执行的 rAF");
  dialogDriver.unmount();
});

test("重答全流程不调用网络请求，也不读写本机存储", (t) => {
  const calls = [];
  const prevFetch = Object.getOwnPropertyDescriptor(globalThis, "fetch");
  const prevLocalStorage = Object.getOwnPropertyDescriptor(globalThis, "localStorage");
  const prevSessionStorage = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  t.after(() => {
    for (const [name, desc] of [
      ["fetch", prevFetch],
      ["localStorage", prevLocalStorage],
      ["sessionStorage", prevSessionStorage],
    ]) {
      if (desc) Object.defineProperty(globalThis, name, desc);
      else delete globalThis[name];
    }
  });

  Object.defineProperty(globalThis, "fetch", {
    configurable: true,
    writable: true,
    value: (...args) => {
      calls.push(["fetch", ...args]);
      throw new Error("重答不应发起网络请求");
    },
  });
  const guardStorage = (name) => ({
    getItem: (k) => calls.push([`${name}.getItem`, k]),
    setItem: (k) => calls.push([`${name}.setItem`, k]),
    removeItem: (k) => calls.push([`${name}.removeItem`, k]),
  });
  Object.defineProperty(globalThis, "localStorage", {
    configurable: true,
    writable: true,
    value: guardStorage("localStorage"),
  });
  Object.defineProperty(globalThis, "sessionStorage", {
    configurable: true,
    writable: true,
    value: guardStorage("sessionStorage"),
  });

  const page = createRetryHarness({
    renderVoice: (onBack) =>
      React.createElement("button", { type: "button", onClick: () => onBack() }, "返回文字"),
  });
  page.click("给我提示");
  page.type(revised);
  page.click("口述练习");
  page.click("返回文字");
  page.click("对照原回答");
  page.check(0, true);
  page.click("继续编辑");
  page.click("对照原回答");
  page.check(0);
  page.click("再答一次");
  page.type("我会在周一发出清单。");
  page.click("对照原回答");
  page.check(1);
  page.click("关闭对话框");
  page.unmount();

  assert.deepEqual(calls, []);
});
