import type { TextPlan } from "@/types/models";

type Service = TextPlan["actor"];

export function serviceLabel(service: Service): string {
  if (service.provider === "mock") return "本机模拟";
  if (service.provider === "unavailable") return "暂不可用";
  if (service.provider === "chatgpt-plan") return "ChatGPT 套餐";
  if (service.deepseek) return "DeepSeek API";
  return service.serviceOrigin ?? "已配置的 API 服务";
}

function lastCheck(service: Service): string | null {
  if (service.provider === "chatgpt-plan") return "已授权 · 使用套餐额度或积分";
  if (service.provider === "unavailable") return "请检查账号、登录授权和已保存的连接";
  if (service.provider !== "openai-compatible") return null;
  switch (service.testStatus) {
    case "connected": return "上次测试通过";
    case "testing": return "连接测试中";
    case "auth_failed": return "上次验证失败，请检查 API Key";
    case "rate_limited": return "上次调用受限，请核对额度或稍后再试";
    case "network_error":
    case "timeout": return "上次连接中断，请检查网络和服务状态";
    case "untested": return "已保存 · 尚未测试";
    case undefined: return "由服务端配置";
    default: return "上次测试未通过，请在账号页检查连接";
  }
}

export function textPlanLabel(plan: TextPlan): string {
  const name = (service: Service) => [serviceLabel(service), service.modelId].filter(Boolean).join(" ");
  const actor = name(plan.actor);
  const judge = name(plan.judge);
  return actor === judge
    ? actor + (plan.actor.provider === "mock" ? " · 连接 AI" : " · 对话与评估")
    : "对话 " + actor + " · 评估 " + judge;
}

export function TextPlanSummary({ plan }: { plan: TextPlan }): React.JSX.Element {
  return (
    <dl className="space-y-3 text-body" aria-live="polite">
      {(["actor", "judge"] as const).map((slot) => {
        const service = plan[slot];
        const status = lastCheck(service);
        return (
          <div key={slot} className="min-w-0">
            <dt className="text-help text-ink-soft">{slot === "actor" ? "AI 对话" : "作答评审"}</dt>
            <dd className="m-0 break-words font-semibold text-ink [overflow-wrap:anywhere]">
              {serviceLabel(service)}
              {service.modelId && <span className="block text-help font-normal">{service.modelId}</span>}
            </dd>
            {status && <dd className="m-0 text-help text-ink-soft">{status}</dd>}
            {service.provider === "chatgpt-plan" && (
              <dd className="m-0 text-help text-ink-soft">订阅请求未指定温度或输出 token 上限。客户端最多读取 8 MiB 响应。</dd>
            )}
            {service.provider === "openai-compatible" && service.deepseek && (
              <dd className="m-0 text-help text-ink-soft">
                请求输出上限 {slot === "actor" ? "400" : "4096"} token，温度 {slot === "actor" ? "0.4" : "0.2"}。客户端最多读取 512 KiB 响应。
              </dd>
            )}
          </div>
        );
      })}
    </dl>
  );
}
