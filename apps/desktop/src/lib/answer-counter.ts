/**
 * 作答码点计数器的等级与文案（design.md §4.4 / §6.4）。
 *
 * 上限按 Unicode 码点计（而非 UTF-16 code unit），否则一个 emoji 或生僻字会被
 * 算成 2 而误判超限。≥90% 时**同时**变色与显示文字「接近上限」，≥100% 显示
 * 「已达上限，需删减」——色盲用户看不到颜色变化，文字通道必须保留。
 */
import { COUNTER_NEAR_RATIO, TEXT_MAX_CODEPOINTS } from "@/constants";
import { codepointLength } from "@/utils/text";

/** 作答上限（契约 TurnCreateTextRequest.text maxLength）。 */
export const ANSWER_CODE_POINT_LIMIT = TEXT_MAX_CODEPOINTS;

export type CounterLevel = "normal" | "near" | "over";

/**
 * 按码点计数：Array.from 会按 code point 迭代，代理对只算 1。
 */
export function countCodePoints(text: string): number {
  return codepointLength(text);
}

/** 仅判断是否有可见内容，保留作答原文及组合表情中的连接符。 */
export function hasVisibleText(text: string): boolean {
  return /[^\s\p{Default_Ignorable_Code_Point}]/u.test(text);
}

/**
 * 计数器等级（design.md §4.4）：
 * - `normal`：< 90%
 * - `near`：≥90%（1350/1500）→ 变 warning **并同时显示文字**「接近上限」
 * - `over`：≥100%（1500/1500）→ 变 danger + 「已达上限，需删减」
 *
 * 两个阈值都同时给颜色与文字：色盲用户看不到颜色变化（design.md §6.4 硬约束）。
 */
export function counterLevel(
  count: number,
  limit: number = TEXT_MAX_CODEPOINTS,
): CounterLevel {
  if (count >= limit) return "over";
  if (count >= Math.ceil(limit * COUNTER_NEAR_RATIO)) return "near";
  return "normal";
}

/** 计数器辅助文字：≥90% 与 ≥100% 都给明确文字，不只靠颜色。 */
export function counterHint(
  count: number,
  limit: number = TEXT_MAX_CODEPOINTS,
): string {
  const level = counterLevel(count, limit);
  if (level === "over") return "已达上限，需删减";
  if (level === "near") return "接近上限";
  return "正常";
}
