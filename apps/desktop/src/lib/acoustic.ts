// 随本轮转写保留的来源说明也会出现在跨轮汇总中。不能用当前模型配置推断历史录音。
export const SIMULATED_ASR_NOTICE = "本次使用模拟转写，声学数据仅供演示。";

export function includesSimulatedAsr(notice?: string): boolean {
  return typeof notice === "string" && notice.includes(SIMULATED_ASR_NOTICE);
}
