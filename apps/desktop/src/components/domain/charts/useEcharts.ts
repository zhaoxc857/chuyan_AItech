"use client";

/**
 * ECharts 运行时桥接（design.md §4.12）。
 *
 * 三条约束：
 * 1. **动态 import**：`import("echarts")` 只在客户端执行，静态导出（`output:'export'`）
 *    不会因为 echarts 引用 `window`/`document` 而在预渲染阶段炸掉；echarts 也会被
 *    bundler 单独拆包，首屏不加载它。
 * 2. **颜色全部来自 `--cs-chart-*`**：每次构建 option 前用 getComputedStyle 读一次，
 *    主题切换（`data-theme`）后重建 option，图表跟随主题，不写死十六进制（A1）。
 * 3. **reduced-motion**：关掉动画，与全站降级一致（§6.6）。
 */
import { useEffect, useRef, useState } from "react";
import { subscribeSettings } from "@/lib/settings";

/** 图表序列色 / 网格 / 轴文字（design.md §1.8）：运行时从 CSS 变量读取。 */
export interface ChartPalette {
  series: [string, string, string, string];
  grid: string;
  axisText: string;
  /** 主题标识，仅用于触发重建。 */
  theme: string;
}

/**
 * 读一个 CSS 变量；缺失时退回另一个**一定存在**的语义变量
 * （globals.css 三段主题都声明了它们）——源码里不出现任何十六进制色值（A1）。
 */
function readVar(styles: CSSStyleDeclaration, name: string, fallbackName: string): string {
  const value = styles.getPropertyValue(name).trim();
  if (value.length > 0) return value;
  return styles.getPropertyValue(fallbackName).trim();
}

export function readChartPalette(): ChartPalette {
  if (typeof document === "undefined") {
    return { series: ["", "", "", ""], grid: "", axisText: "", theme: "system" };
  }
  const styles = getComputedStyle(document.documentElement);
  const theme = document.documentElement.getAttribute("data-theme") ?? "system";
  return {
    series: [
      readVar(styles, "--cs-chart-1", "--cs-primary"),
      readVar(styles, "--cs-chart-2", "--cs-accent"),
      readVar(styles, "--cs-chart-3", "--cs-warning"),
      readVar(styles, "--cs-chart-4", "--cs-info"),
    ],
    grid: readVar(styles, "--cs-chart-grid", "--cs-border-subtle"),
    axisText: readVar(styles, "--cs-chart-axis-text", "--cs-text-secondary"),
    theme,
  };
}

/** 系统是否要求减少动效（图表动画同步降级）。 */
function prefersReducedMotion(): boolean {
  if (typeof window === "undefined" || !window.matchMedia) return false;
  return window.matchMedia("(prefers-reduced-motion: reduce)").matches;
}

type EChartsOption = Record<string, unknown>;

interface EChartsInstance {
  setOption: (option: EChartsOption, notMerge?: boolean) => void;
  resize: () => void;
  dispose: () => void;
}

interface EChartsModule {
  init: (element: HTMLElement) => EChartsInstance;
}

export interface UseEchartsOptions {
  /** 生成 option；依赖变化或主题变化时重建。 */
  build: (palette: ChartPalette) => EChartsOption;
  /** 依赖数组（数据变化）。 */
  deps?: readonly unknown[];
  /** 加载中 / 空数据时为 true：不初始化图表。 */
  disabled?: boolean;
}

export interface UseEchartsResult {
  containerRef: React.RefObject<HTMLDivElement | null>;
  /** 图表已就绪（false 时调用方显示骨架 + 「正在加载」文字）。 */
  ready: boolean;
  /** 图表加载失败（等价数据表仍是完整兜底）。 */
  failed: boolean;
}

/**
 * 把 echarts 挂到容器 ref 上。
 *
 * 实现要点（避免三种常见 lint / 渲染陷阱）：
 * - `build` 是调用方的内联函数，不能进依赖数组 → 用 ref 保存最新值，
 *   且在 effect 里同步（`useEffect(() => { ref.current = build })`），
 *   不在渲染期写 ref；
 * - 就绪状态只在异步回调里置 true，**不在 effect 体里同步 setState**
 *   （那会引发级联渲染）；disabled 通过派生值让骨架回来，不需要 setState。
 */
export function useEcharts({ build, deps = [], disabled = false }: UseEchartsOptions): UseEchartsResult {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const buildRef = useRef(build);
  const [initialized, setInitialized] = useState(false);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    buildRef.current = build;
  });

  // 主题变化 → 重建 option（颜色来自 CSS 变量，必须重新读取）
  const [palette, setPalette] = useState<ChartPalette>(() => readChartPalette());
  useEffect(() => {
    const apply = (): void => setPalette(readChartPalette());
    const unsubscribe = subscribeSettings(apply);
    const observer =
      typeof MutationObserver === "undefined" ? null : new MutationObserver(apply);
    if (observer && typeof document !== "undefined") {
      observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    }
    return () => {
      unsubscribe();
      observer?.disconnect();
    };
  }, []);

  useEffect(() => {
    if (disabled) return;
    const element = containerRef.current;
    if (!element) return;

    let chart: EChartsInstance | null = null;
    let observer: ResizeObserver | null = null;
    let cancelled = false;

    void (async () => {
      try {
        const mod = (await import("echarts")) as unknown as EChartsModule;
        if (cancelled) return;
        chart = mod.init(element);
        chart.setOption(buildRef.current(palette), true);
        setInitialized(true);
        if (typeof ResizeObserver !== "undefined") {
          observer = new ResizeObserver(() => chart?.resize());
          observer.observe(element);
        }
      } catch {
        if (!cancelled) setFailed(true);
      }
    })();

    return () => {
      cancelled = true;
      observer?.disconnect();
      chart?.dispose();
    };
    // palette / deps 变化即重建；build 走 ref，不进依赖。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [disabled, palette, ...deps]);

  return { containerRef, ready: initialized && !disabled && !failed, failed };
}

/**
 * 供图表组件复用的公共 option 片段（动画降级 / 字体 / 网格 / 提示）。
 * 坐标轴与序列由各图表自己声明——它们需要 palette，且形态不同（雷达没有 x/y 轴）。
 */
export function baseOption(): Record<string, unknown> {
  return {
    animation: !prefersReducedMotion(),
    textStyle: { fontFamily: "var(--cs-font-sans)" },
    tooltip: {
      trigger: "axis",
      backgroundColor: "var(--cs-raised)",
      borderColor: "var(--cs-border-subtle)",
      textStyle: { color: "var(--cs-text-primary)", fontSize: 12 },
    },
  };
}
