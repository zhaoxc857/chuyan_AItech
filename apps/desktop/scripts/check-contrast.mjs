/**
 * 对比度自检（acceptance #2）。
 *
 * 输入：src/styles/globals.css 中落地后的 `--cs-*` 变量表（浅色 / 深色两套）。
 * 方法：WCAG 2.1 相对亮度公式逐对实算——
 *   sRGB → 线性化（c/12.92 if c≤0.03928 else ((c+0.055)/1.055)^2.4）
 *   → L = 0.2126R + 0.7152G + 0.0722B → (L₁+0.05)/(L₂+0.05)
 * 门限：正文文字 ≥4.5:1；UI 组件边界 / 图形对象 ≥3:1（WCAG 1.4.3 与 1.4.11）。
 *
 * 除 65+65 对色值外，还额外断言：
 *   P1 深色主题两处声明（`[data-theme="dark"]` 与 prefers-color-scheme）取值零分歧；
 *   P2 浅 / 深两套 `--cs-*` 名称集合完全一致（无缺失、无多余）。
 *
 * 用法：node scripts/check-contrast.mjs [--verbose]
 * 退出码：0 = 全部达标；1 = 存在失败。
 */

import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const CSS_PATH = join(HERE, "..", "src", "styles", "globals.css");
const VERBOSE = process.argv.includes("--verbose");

/* -------------------------------------------------------------------------- */
/* 1. CSS 解析                                                                */
/* -------------------------------------------------------------------------- */

function stripComments(css) {
  return css.replace(/\/\*[\s\S]*?\*\//g, "");
}

/**
 * 极简 CSS 解析：只取规则的前置选择器与声明体，支持 @media / @layer 嵌套。
 * 顶层 `;` 是语句边界（如 `@import "tailwindcss";`）；
 * 块内 `;` 是声明边界，其后到 `{` 之间的文本才是嵌套规则的前置选择器。
 */
function parseRules(css) {
  const rules = [];
  let i = 0;

  function readBody(prelude) {
    const node = { prelude, decls: "", rules: [] };
    let buf = "";
    while (i < css.length) {
      const ch = css[i];
      if (ch === "{") {
        const lastSemi = buf.lastIndexOf(";");
        i += 1; // 先消费 '{'，再递归读块体
        if (lastSemi === -1) {
          node.rules.push(readBody(buf.trim()));
        } else {
          node.decls += buf.slice(0, lastSemi + 1);
          node.rules.push(readBody(buf.slice(lastSemi + 1).trim()));
        }
        buf = "";
      } else if (ch === "}") {
        i += 1;
        node.decls += buf;
        return node;
      } else {
        buf += ch;
        i += 1;
      }
    }
    node.decls += buf;
    return node;
  }

  function readTop() {
    let prelude = "";
    while (i < css.length) {
      const ch = css[i];
      if (ch === ";") {
        prelude = "";
        i += 1;
        continue;
      }
      if (ch === "{") {
        i += 1;
        return readBody(prelude.trim());
      }
      if (ch === "}") {
        i += 1;
        return null;
      }
      prelude += ch;
      i += 1;
    }
    return null;
  }

  while (i < css.length) {
    const before = i;
    const node = readTop();
    if (node) rules.push(node);
    if (i === before) break;
  }
  return rules;
}

function parseDeclarations(text) {
  const out = new Map();
  const re = /(--[\w-]+)\s*:\s*([^;]+);/g;
  let match;
  while ((match = re.exec(text)) !== null) {
    out.set(match[1], match[2].trim());
  }
  return out;
}

function collect(rootRules) {
  const light = new Map();
  const darkAttr = new Map();
  const darkMedia = new Map();

  const walk = (rules, insideDarkMedia) => {
    for (const rule of rules) {
      const prelude = rule.prelude;
      const decls = parseDeclarations(rule.decls);
      const isDarkMedia =
        insideDarkMedia || /@media\s*\(prefers-color-scheme:\s*dark\)/.test(prelude);

      if (/:root\[data-theme="light"\]/.test(prelude)) {
        for (const [key, value] of decls) light.set(key, value);
      }
      if (/:root\[data-theme="dark"\]/.test(prelude)) {
        for (const [key, value] of decls) darkAttr.set(key, value);
      }
      if (isDarkMedia && /:root:not\(/.test(prelude)) {
        for (const [key, value] of decls) darkMedia.set(key, value);
      }
      walk(rule.rules, isDarkMedia);
    }
  };

  walk(rootRules, false);
  return { light, darkAttr, darkMedia };
}

/* -------------------------------------------------------------------------- */
/* 2. WCAG 计算                                                               */
/* -------------------------------------------------------------------------- */

function parseColor(value) {
  const hex = value.trim().match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if (hex) {
    const raw = hex[1];
    const full =
      raw.length === 3
        ? raw
            .split("")
            .map((c) => c + c)
            .join("")
        : raw;
    return [0, 2, 4].map((offset) => parseInt(full.slice(offset, offset + 2), 16));
  }
  const rgb = value.trim().match(/^rgba?\(([^)]+)\)$/i);
  if (rgb) {
    const parts = rgb[1].split(/[\s,/]+/).filter(Boolean).map(Number);
    return [parts[0], parts[1], parts[2]];
  }
  return null;
}

function channelLuminance(channel) {
  const c = channel / 255;
  return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
}

function relativeLuminance(rgb) {
  const [r, g, b] = rgb.map(channelLuminance);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(foreground, background) {
  const a = relativeLuminance(foreground);
  const b = relativeLuminance(background);
  const lighter = Math.max(a, b);
  const darker = Math.min(a, b);
  return (lighter + 0.05) / (darker + 0.05);
}

/* -------------------------------------------------------------------------- */
/* 3. 配对表（浅 / 深各 65 对，来源 .local/design-foundation.md §7）            */
/*    每项：[前景令牌, 背景令牌, 门限, 分组]                                    */
/* -------------------------------------------------------------------------- */

const TEXT = 4.5;
const UI = 3.0;

const PAIRS = [
  // 文字三级（含 raised）
  ["text-primary", "surface", TEXT, "文字三级"],
  ["text-primary", "canvas", TEXT, "文字三级"],
  ["text-primary", "sunken", TEXT, "文字三级"],
  ["text-primary", "raised", TEXT, "文字三级"],
  ["text-secondary", "surface", TEXT, "文字三级"],
  ["text-secondary", "canvas", TEXT, "文字三级"],
  ["text-secondary", "sunken", TEXT, "文字三级"],
  ["text-tertiary", "surface", TEXT, "文字三级"],
  ["text-tertiary", "canvas", TEXT, "文字三级"],
  ["text-tertiary", "sunken", TEXT, "文字三级"],

  // 主色 · 青瓷
  ["on-primary", "primary", TEXT, "主色"],
  ["on-primary", "primary-hover", TEXT, "主色"],
  ["on-primary", "primary-active", TEXT, "主色"],
  ["primary", "surface", TEXT, "主色"],
  ["primary", "canvas", TEXT, "主色"],
  ["primary", "sunken", TEXT, "主色"],
  ["primary", "primary-tint", UI, "主色"],
  ["primary-on-tint", "primary-tint", TEXT, "主色"],
  ["primary-on-tint", "primary-tint-strong", TEXT, "主色"],
  ["primary-on-tint", "surface", TEXT, "主色"],
  ["primary-on-tint", "canvas", TEXT, "主色"],
  ["accent", "surface", TEXT, "主色"],
  ["accent", "canvas", TEXT, "主色"],
  ["accent", "accent-tint", UI, "主色"],
  ["accent-on-tint", "accent-tint", TEXT, "主色"],
  ["on-accent", "accent", TEXT, "主色"],

  // 语义色
  ["success", "surface", TEXT, "语义色"],
  ["success", "canvas", TEXT, "语义色"],
  ["success-on-tint", "success-tint", TEXT, "语义色"],
  ["warning", "surface", TEXT, "语义色"],
  ["warning", "canvas", TEXT, "语义色"],
  ["warning-on-tint", "warning-tint", TEXT, "语义色"],
  ["danger", "surface", TEXT, "语义色"],
  ["danger", "canvas", TEXT, "语义色"],
  ["danger-on-tint", "danger-tint", TEXT, "语义色"],
  ["info", "surface", TEXT, "语义色"],
  ["info", "canvas", TEXT, "语义色"],
  ["info-on-tint", "info-tint", TEXT, "语义色"],

  // 证据高亮
  ["evidence-text", "evidence-bg", TEXT, "证据高亮"],
  ["evidence-text", "surface", TEXT, "证据高亮"],
  ["evidence-tag-text", "evidence-tag-bg", TEXT, "证据高亮"],
  ["evidence-mark", "evidence-bg", UI, "证据高亮"],
  ["evidence-mark", "surface", UI, "证据高亮"],

  // 禁用态与图表文字
  ["disabled-text", "disabled-bg", TEXT, "禁用与图表"],
  ["chart-axis-text", "surface", TEXT, "禁用与图表"],
  ["chart-axis-text", "canvas", TEXT, "禁用与图表"],

  // UI 非文本：焦点 / 边框 / 图表序列
  ["focus", "surface", UI, "UI 非文本"],
  ["focus", "canvas", UI, "UI 非文本"],
  ["focus", "sunken", UI, "UI 非文本"],
  ["focus", "primary-tint", UI, "UI 非文本"],
  ["border-strong", "surface", UI, "UI 非文本"],
  ["border-strong", "canvas", UI, "UI 非文本"],
  ["border-strong", "sunken", UI, "UI 非文本"],
  ["border-strong", "raised", UI, "UI 非文本"],
  ["chart-1", "surface", UI, "UI 非文本"],
  ["chart-2", "surface", UI, "UI 非文本"],
  ["chart-3", "surface", UI, "UI 非文本"],
  ["chart-4", "surface", UI, "UI 非文本"],
  ["chart-1", "canvas", UI, "UI 非文本"],
  ["chart-2", "canvas", UI, "UI 非文本"],
  ["chart-3", "canvas", UI, "UI 非文本"],
  ["chart-4", "canvas", UI, "UI 非文本"],
  ["accent", "primary-tint", UI, "UI 非文本"],
  ["primary", "raised", UI, "UI 非文本"],
  ["accent", "raised", UI, "UI 非文本"],
];

const EXPECTED_PAIRS_PER_THEME = 65;

/* -------------------------------------------------------------------------- */
/* 4. 执行                                                                     */
/* -------------------------------------------------------------------------- */

const css = stripComments(readFileSync(CSS_PATH, "utf8"));
const { light, darkAttr, darkMedia } = collect(parseRules(css));

const failures = [];
const notes = [];

if (light.size === 0) {
  console.error(`✗ 未能从 ${CSS_PATH} 解析到浅色主题块（:root[data-theme="light"]）`);
  process.exit(1);
}

// P1：深色两处声明必须零分歧
for (const [key, value] of darkAttr) {
  const mirror = darkMedia.get(key);
  if (mirror === undefined) {
    failures.push(`P1 深色 prefers-color-scheme 块缺少 ${key}`);
  } else if (mirror !== value) {
    failures.push(`P1 深色两处声明不一致：${key} = ${value} vs ${mirror}`);
  }
}
for (const key of darkMedia.keys()) {
  if (!darkAttr.has(key)) {
    failures.push(`P1 prefers-color-scheme 块多出 ${key}（[data-theme="dark"] 未声明）`);
  }
}

// P2：浅 / 深名称集合一致
const lightNames = new Set(light.keys());
const darkNames = new Set(darkAttr.keys());
for (const name of lightNames) {
  if (!darkNames.has(name)) failures.push(`P2 深色主题缺少 ${name}`);
}
for (const name of darkNames) {
  if (!lightNames.has(name)) failures.push(`P2 浅色主题缺少 ${name}`);
}

// P0：色对实算
function runTheme(label, tokens) {
  let passed = 0;
  const byGroup = new Map();
  for (const [fgName, bgName, threshold, group] of PAIRS) {
    const fgRaw = tokens.get(`--cs-${fgName}`);
    const bgRaw = tokens.get(`--cs-${bgName}`);
    if (fgRaw === undefined || bgRaw === undefined) {
      failures.push(`${label} 缺少变量：${fgName} / ${bgName}`);
      continue;
    }
    const fg = parseColor(fgRaw);
    const bg = parseColor(bgRaw);
    if (!fg || !bg) {
      failures.push(`${label} 无法解析色值：${fgName}=${fgRaw} / ${bgName}=${bgRaw}`);
      continue;
    }
    const ratio = contrast(fg, bg);
    const ok = ratio >= threshold;
    if (ok) passed += 1;
    else
      failures.push(
        `${label} ${fgName} / ${bgName} = ${ratio.toFixed(2)}:1 < ${threshold}:1（${fgRaw} on ${bgRaw}）`,
      );
    if (!byGroup.has(group)) byGroup.set(group, { passed: 0, total: 0 });
    const bucket = byGroup.get(group);
    bucket.total += 1;
    if (ok) bucket.passed += 1;
    if (VERBOSE)
      console.log(
        `  ${ok ? "✓" : "✗"} ${label} ${fgName}/${bgName} ${ratio.toFixed(2)}:1 ≥ ${threshold}`,
      );
  }
  notes.push({ label, passed, total: PAIRS.length, byGroup });
}

console.log(`对比度自检 · ${CSS_PATH}`);
console.log(`浅色主题变量 ${light.size} 个，深色主题变量 ${darkAttr.size} 个\n`);
runTheme("浅色", light);
runTheme("深色", darkAttr);

for (const note of notes) {
  console.log(`${note.label}：${note.passed}/${note.total} 对达标`);
  for (const [group, bucket] of note.byGroup) {
    console.log(`  · ${group} ${bucket.passed}/${bucket.total}`);
  }
}

if (PAIRS.length !== EXPECTED_PAIRS_PER_THEME) {
  failures.push(
    `配对表数量异常：${PAIRS.length}，预期 ${EXPECTED_PAIRS_PER_THEME}（请同步 design-foundation.md §7）`,
  );
}

console.log("");
if (failures.length > 0) {
  console.error(`✗ ${failures.length} 项失败：`);
  for (const failure of failures) console.error(`  - ${failure}`);
  process.exit(1);
}
console.log(
  `✓ 全部通过：浅色 ${EXPECTED_PAIRS_PER_THEME} 对 + 深色 ${EXPECTED_PAIRS_PER_THEME} 对 = ` +
    `${EXPECTED_PAIRS_PER_THEME * 2} 对，0 失败；深色两处声明零分歧；浅深名称集合一致。`,
);
process.exit(0);
