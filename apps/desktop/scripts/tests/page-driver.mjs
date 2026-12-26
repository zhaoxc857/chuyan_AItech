import assert from "node:assert/strict";
import { Fragment, Suspense, isValidElement } from "react";

/**
 * 页面回调的确定性 hook 替身，不是 React renderer 或 DOM 挂载。
 * 显式重算 JSX 树，保留 state/ref；不执行 effect、调度、焦点或布局。
 */
export function createPageDriver() {
  const frames = new Map();
  let active;
  let visited;
  let idCounter = 0;

  function slot(kind, initialize) {
    assert.ok(active, "hook 必须在组件计算期间使用");
    const index = active.cursor++;
    if (!active.slots[index]) active.slots[index] = { kind, value: initialize() };
    const entry = active.slots[index];
    assert.equal(entry.kind, kind, "组件不能改变 hook 顺序");
    return entry;
  }

  const hooks = {
    useState(initial) {
      const entry = slot("state", () => typeof initial === "function" ? initial() : initial);
      return [entry.value, (next) => {
        entry.value = typeof next === "function" ? next(entry.value) : next;
      }];
    },
    useRef(initial) {
      return slot("ref", () => ({ current: initial })).value;
    },
    useCallback(callback, deps) {
      const entry = slot("callback", () => ({ callback, deps }));
      if (!deps || !entry.value.deps || deps.length !== entry.value.deps.length ||
          deps.some((value, index) => !Object.is(value, entry.value.deps[index]))) {
        entry.value = { callback, deps };
      }
      return entry.value.callback;
    },
    // Button 的宽度测量不属于本驱动器的验证范围。
    useEffect() {},
    useSyncExternalStore(_subscribe, getSnapshot) {
      return getSnapshot();
    },
    useId() {
      return slot("id", () => `driver-id-${++idCounter}`).value;
    },
    useMemo(factory) {
      return factory();
    },
  };

  function component(type, props, path, invoke) {
    let frame = frames.get(path);
    if (!frame || frame.type !== type) {
      frame = { type, cursor: 0, slots: [] };
      frames.set(path, frame);
    }
    visited.add(path);
    frame.cursor = 0;
    const previous = active;
    active = frame;
    let result;
    try {
      result = invoke(props);
      assert.equal(frame.cursor, frame.slots.length, "组件不能遗漏既有 hook");
    } finally {
      active = previous;
    }
    return expand(result, `${path}/render`);
  }

  function expand(node, path) {
    if (node === null || node === undefined || typeof node === "boolean") return [];
    if (Array.isArray(node)) return node.flatMap((child, index) => expand(child, `${path}/${index}`));
    if (typeof node === "string" || typeof node === "number") return [String(node)];
    assert.ok(isValidElement(node), "仅支持 JSX 元素及文本");
    const { type, props } = node;
    if (node.key !== null) path += `/key:${encodeURIComponent(node.key)}`;
    if (type === Fragment || type === Suspense) return expand(props.children, `${path}/children`);
    if (typeof type === "function") return component(type, props, path, type);
    if (typeof type?.render === "function") return component(type, props, path, (value) => type.render(value, null));
    assert.equal(typeof type, "string", "未支持的组件类型需要显式替身");
    const { children, ...attributes } = props;
    return [{ type, props: attributes, children: expand(children, `${path}/children`) }];
  }

  return {
    hooks,
    render(Page) {
      visited = new Set();
      const tree = component(Page, {}, "page", Page);
      for (const path of frames.keys()) {
        if (!visited.has(path)) frames.delete(path);
      }
      return tree;
    },
  };
}

export function textContent(node) {
  if (Array.isArray(node)) return node.map(textContent).join("");
  return typeof node === "string" ? node : node.children.map(textContent).join("");
}

export function findNodes(tree, predicate) {
  return tree.flatMap((node) => typeof node === "string" ? [] : [
    ...(predicate(node) ? [node] : []),
    ...findNodes(node.children, predicate),
  ]);
}
