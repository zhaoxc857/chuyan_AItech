import { Badge } from "./Badge";
import { cn } from "@/lib/cn";

export type ServiceState = "connected" | "connecting" | "unavailable" | "mock";

export interface StatusBannerProps {
  state: ServiceState;
  /** 服务地址 / 端口 / 路径（等宽展示，design.md §2.4）。 */
  endpoint?: string;
  className?: string;
}

const COPY: Record<ServiceState, { label: string; variant: Parameters<typeof Badge>[0]["variant"]; description: string }> = {
  connected: {
    label: "HTTP 服务模式", variant: "info",
    description: "已选择 HTTP 后端，可用性以实际请求结果为准。关闭窗口不会删除已有练习与报告。",
  },
  connecting: {
    label: "正在连接服务", variant: "info",
    description: "正在尝试连接配置的后端，请等待请求结果。",
  },
  unavailable: {
    label: "服务不可用", variant: "danger",
    description: "暂时无法取得服务响应，请检查服务地址和网络后重试。",
  },
  mock: {
    label: "本地模拟数据", variant: "neutral",
    description: "当前使用浏览器本地模拟数据；需要在账号页切换配置才会使用 HTTP 后端。",
  },
};

/**
 * 服务连接状态横幅：徽标三通道 + 等宽地址 + 文字说明。
 * 连接状态变化由 aria-live 播报（LiveRegion），横幅本身不重复播报。
 */
export function StatusBanner({ state, endpoint, className }: StatusBannerProps): React.JSX.Element {
  const copy = COPY[state];
  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-3 rounded-md border border-line bg-surface px-4 py-3",
        className,
      )}
    >
      <Badge variant={copy.variant}>{copy.label}</Badge>
      {endpoint ? (
        <span className="cs-numeric text-left text-help text-ink-soft">{endpoint}</span>
      ) : null}
      <span className="text-help text-ink-soft">
        {copy.description}
      </span>
    </div>
  );
}
