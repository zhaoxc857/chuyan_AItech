import type { Report, TurnDetail, TurnSummary } from "@/types/models";

// 与后端 public_actor_model_id 保持一致，旧报告中的地址、密钥形态和长编号也不回显。
const modelLabel = /^[a-z0-9][a-z0-9_.+-]*(?:[/:][a-z0-9][a-z0-9_.+-]*){0,2}$/i;
const privateLabel = /(?:^|[/:])(?:sk[-_]|AIza|gh[pousr]_|github_pat_|xox[baprs]-|https?\b)|api[-_]?key|token|secret|bearer|password|[a-z0-9]{28,}|\d{11,}/i;

export function publicModelLabel(value: unknown): string {
  return typeof value === "string" && value.length <= 100 && modelLabel.test(value) &&
    !privateLabel.test(value) && !/^(mixed|unknown|script_fallback)$/i.test(value)
    ? value : "型号未记录";
}

// 以本次报告冻结的评审配置为准，不从型号、成长分组或当前账号设置推断。
export function usesLocalEvidenceFilter(report: Report): boolean {
  const source = report.generatedBy;
  return source?.judgeProvider === "openai-compatible" &&
    /^(?:http|byok)-openai-compatible-ref-v[456]$/.test(source.providerProfileId ?? "");
}

/** 报告、逐轮复盘和两次对照必须使用同一条已冻结的评审来源。 */
export function judgeSource(report: Report): string {
  const origin = report.generatedBy;
  if (origin?.judgeProvider === "chatgpt-plan") return "ChatGPT 订阅评审";
  if (origin?.judgeProvider === "mock") return "本地模拟评审";
  if (origin?.judgeProvider !== "openai-compatible") return "评审来源未记录";
  if (/^(?:byok|http)-(?:openai-compatible-deepseek-json-v1|deepseek-json-v1-claims-v1(?:-rev-v[123])?)$/.test(origin.providerProfileId ?? "")) {
    return "DeepSeek API 评审";
  }
  return usesLocalEvidenceFilter(report) ? "本机 AI 评审" : "兼容接口评审";
}

// 仅用于本人当前 BYOK 配置，允许网关部署路径和 @ 别名。历史回执仍走 publicModelLabel。
export function isDisplayableByokModel(value: unknown): value is string {
  return typeof value === "string" && /^[a-z0-9][a-z0-9._:/@+-]{0,127}$/i.test(value) &&
    !privateLabel.test(value.replaceAll("@", "/")) && !/^(mock|mixed|unknown|script_fallback)$/i.test(value);
}

/** 仅呈现固定原因。旧数据、未知码和上游报错不能作为界面文案。 */
export function modelIssueMessage(issue: unknown): string | undefined {
  switch (issue) {
    case "deepseek_balance": return "DeepSeek API 余额不足。请核对这把密钥所属账户的余额。";
    case "chatgpt_usage_limit": return "ChatGPT 套餐用量暂不可用。请查看用量限制，稍后再试。";
    case "chatgpt_usage_unavailable": return "暂时无法查询 ChatGPT 套餐用量。请稍后再试，无需重新授权。";
    case "chatgpt_access": return "ChatGPT 授权不可用。请核对账号、工作区和套餐权限。";
    case "api_access": return "接口授权失败。请核对 API 密钥和模型权限。";
    case "api_rate_limit": return "接口请求受限。请核对调用额度和频率，稍后再试。";
    case "unsupported": return "当前模型或接口不支持这次请求。请检查模型和接口配置。";
    case "connection_changed": return "提交时的评审连接已变更或失效。请先恢复原连接。";
    case "timeout": return "模型响应超时。请检查网络，稍后再试。";
    case "service_unavailable": return "模型服务暂不可用。请检查网络或稍后再试。";
    case "invalid_output": return "模型回复未通过内容或格式校验，已隐藏。";
    case "incomplete": return "模型没有返回完整结果。请稍后再试。";
    case "refused": return "模型未接受这次请求。请检查内容是否适合发送。";
    default: return undefined;
  }
}

export function actorIssueMessage(turn: TurnSummary): string | undefined {
  return turn.actorSource === "script_fallback" && turn.roleMode === "script_fallback"
    ? modelIssueMessage(turn.actorIssue) : undefined;
}

const unknown = "来源未记录";

export function isDeepSeekModel(modelId: string | undefined): boolean {
  return /^(?:deepseek-flash|deepseek-v4-flash|deepseek-v4-pro)$/.test(modelId ?? "");
}

// 同一型号可在不同服务上运行。只解释本轮实际连接的接口，不能推断是否转发。
export function actorInterface(turn: TurnSummary): string {
  if (turn.actorSource === "openai-compatible" && turn.actorEndpointScope === "remote" &&
    turn.actorService === "deepseek" && isDeepSeekModel(turn.actorModelId)) {
    return "DeepSeek API";
  }
  return turn.actorEndpointScope === "loopback" ? "本机接口"
    : turn.actorEndpointScope === "remote" ? "远程接口" : "兼容接口";
}

/** 旧会话的 roleMode=model 也可能是模拟。只认本轮回应的记录，不从提问或提交时配置推断。 */
export function replySource(turn: TurnSummary, detail?: TurnDetail): string {
  if (turn.roleMode === "script_fallback" || turn.actorSource === "script_fallback" ||
      turn.roleReply?.source === "role_script_fallback" || detail?.roleMode === "script_fallback" ||
      detail?.utterances.some((item) => item.role === "role" && item.source === "role_script_fallback")) {
    return "预设话术";
  }
  if (turn.actorSource === "mock") return "本地模拟";
  if (turn.actorSource === "chatgpt-plan" || turn.actorSource === "openai-compatible") {
    const provider = turn.actorSource === "chatgpt-plan" ? "ChatGPT 订阅" : actorInterface(turn);
    return `${provider}（${publicModelLabel(turn.actorModelId)}）`;
  }
  return unknown;
}

export function summarizeReplySources(completed: TurnSummary[], details: TurnDetail[], completedTurns: number) {
  const counts = new Map<string, number>();
  const known = new Set<string>();
  let missing = Math.max(0, (completedTurns ?? 0) - completed.length);
  for (const turn of completed) {
    const label = replySource(turn, details.find((item) => item.turnId === turn.turnId));
    if (label === unknown) {
      missing++;
      continue;
    }
    counts.set(label, (counts.get(label) ?? 0) + 1);
    known.add(label.split("（")[0]);
  }
  if (missing) counts.set(unknown, missing);
  if (!counts.size) return unknown;
  const summary = Array.from(counts, ([label, n]) => `${label} ${n} 轮`).join(" · ");
  return known.size > 1 ? `混合来源 · ${summary}` : summary;
}
