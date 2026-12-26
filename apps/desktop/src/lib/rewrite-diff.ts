import { ANSWER_CODE_POINT_LIMIT, countCodePoints } from "@/lib/answer-counter";

type Part = { op: "keep" | "remove" | "add"; text: string };
type Comparison = { kind: "unchanged" | "format" | "empty" | "long" } |
  { kind: "changed"; parts: Part[] };

function characters(text: string): string[] {
  if (typeof Intl.Segmenter !== "function") return Array.from(text);
  const segmenter = new Intl.Segmenter("zh", { granularity: "grapheme" });
  return Array.from(segmenter.segment(text), item => item.segment);
}

/** 仅比较文本，不推断作答质量。保留原始字符，便于逐段核对。 */
export function compareRewrite(original: string, draft: string): Comparison {
  if (!draft.trim()) return { kind: "empty" };
  if (original.trim() === draft.trim()) return { kind: "unchanged" };
  if (countCodePoints(original) > ANSWER_CODE_POINT_LIMIT || countCodePoints(draft) > ANSWER_CODE_POINT_LIMIT) {
    return { kind: "long" };
  }
  const content = (s: string) => s.normalize().replace(/[\s\p{P}\p{Cf}]/gu, "");
  if (!content(draft)) return { kind: "empty" };
  if (content(original) === content(draft)) return { kind: "format" };

  // 只在点“查看改动”时计算最长公共子序列。作答上限 1500 码点，表格最大约 4.3 MiB。
  const a = characters(original);
  const b = characters(draft);
  const width = b.length + 1;
  const table = new Uint16Array((a.length + 1) * width);
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      const index = i * width + j;
      table[index] = a[i] === b[j]
        ? 1 + table[index + width + 1]
        : Math.max(table[index + width], table[index + 1]);
    }
  }

  const parts: Part[] = [];
  function append(op: Part["op"], text: string): void {
    const last = parts.at(-1);
    if (last?.op === op) last.text += text;
    else parts.push({ op, text });
  }
  let i = 0, j = 0;
  while (i < a.length || j < b.length) {
    const index = i * width + j;
    if (a[i] === b[j]) {
      append("keep", a[i++]);
      j++;
    } else if (j === b.length || (i < a.length && table[index + width] >= table[index + 1])) {
      append("remove", a[i++]);
    } else {
      append("add", b[j++]);
    }
  }
  return { kind: "changed", parts };
}
