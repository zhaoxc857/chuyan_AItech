import assert from "node:assert/strict";

/**
 * 单 hook 的确定性驱动器：批量提交 state/reducer，按依赖执行 effect/cleanup。
 * 不是 React renderer；不模拟并发渲染、StrictMode、DOM 或真实浏览器调度。
 */
export function createHookDriver() {
  const slots = [];
  let cursor = 0;
  let rendering = false;
  let mounted = true;
  let dirty = false;
  let readHook;
  let current;

  function slot(kind, initialize) {
    assert.ok(rendering, "hook 必须在计算期间使用");
    const index = cursor++;
    if (!slots[index]) slots[index] = { kind, ...initialize() };
    const entry = slots[index];
    assert.equal(entry.kind, kind, "不能改变 hook 顺序");
    return entry;
  }

  function sameDeps(previous, next) {
    return previous && next && previous.length === next.length &&
      next.every((value, index) => Object.is(value, previous[index]));
  }

  function stateSlot(kind, initial, reduce) {
    const entry = slot(kind, () => ({ value: initial(), queue: [] }));
    entry.reduce = reduce;
    entry.dispatch ??= (action) => {
      assert.ok(mounted, "卸载后不能更新 state");
      entry.queue.push(action);
      dirty = true;
    };
    for (const action of entry.queue) entry.value = entry.reduce(entry.value, action);
    entry.queue = [];
    return [entry.value, entry.dispatch];
  }

  const hooks = {
    useState(initial) {
      return stateSlot("state", () => typeof initial === "function" ? initial() : initial,
        (previous, next) => typeof next === "function" ? next(previous) : next);
    },
    useReducer(reducer, initial) {
      return stateSlot("reducer", () => initial, reducer);
    },
    useRef(initial) {
      return slot("ref", () => ({ value: { current: initial } })).value;
    },
    useCallback(callback, deps) {
      const entry = slot("callback", () => ({ callback, deps }));
      if (!sameDeps(entry.deps, deps)) Object.assign(entry, { callback, deps });
      return entry.callback;
    },
    useEffect(effect, deps) {
      const entry = slot("effect", () => ({ committed: false }));
      entry.pending = !entry.committed || !sameDeps(entry.deps, deps);
      Object.assign(entry, { effect, deps });
    },
  };

  function commit() {
    assert.ok(mounted, "不能重新计算已卸载的 hook");
    cursor = 0;
    dirty = false;
    rendering = true;
    try {
      current = readHook();
      assert.equal(cursor, slots.length, "不能遗漏既有 hook");
    } finally {
      rendering = false;
    }
    // 所有旧 cleanup 先执行，再按声明顺序执行新 effect。
    const pending = slots.filter((entry) => entry.kind === "effect" && entry.pending);
    for (const entry of pending) entry.cleanup?.();
    for (const entry of pending) {
      entry.cleanup = entry.effect();
      entry.committed = true;
      entry.pending = false;
    }
  }

  function flush() {
    let commits = 0;
    while (dirty) {
      assert.ok(commits++ < 25, "hook 更新没有收敛");
      commit();
    }
    return current;
  }

  return {
    hooks,
    get current() { return current; },
    mount(hook) {
      assert.equal(readHook, undefined, "每个驱动器只能挂载一个 hook");
      readHook = hook;
      commit();
      return flush();
    },
    render() { commit(); return flush(); },
    flush,
    unmount() {
      if (!mounted) return;
      mounted = false;
      for (const entry of slots) if (entry.kind === "effect") entry.cleanup?.();
    },
  };
}
