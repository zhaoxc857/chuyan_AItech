import type { ReactNode } from "react";
import { Button } from "./Button";
import { Notice } from "./Notice";

export interface ErrorAlertProps {
  title?: string;
  /** 错误说明；服务端错误码用等宽展示，便于反馈排查。 */
  children?: ReactNode;
  onRetry?: () => void;
  retryLabel?: string;
  className?: string;
}

/**
 * 错误态（design.md §5.5）：danger Alert（role="alert"）+ 重试 secondary 按钮。
 * 文字说明始终保留，不只变红。
 *
 * 重试按钮一律走 `Button` 组件（variant="secondary" size="sm"），**不手抄类名**——
 * 否则 Button 的变体定义就有了第二个来源，将来改样式会漏掉这里（t11 验收 F-03）。
 */
export function ErrorAlert({
  title = "加载失败",
  children,
  onRetry,
  retryLabel = "重试",
  className,
}: ErrorAlertProps): React.JSX.Element {
  return (
    <Notice variant="danger" title={title} assertive className={className}>
      {children ? <p className="mt-1">{children}</p> : null}
      {onRetry ? (
        <Button variant="secondary" size="sm" onClick={onRetry} className="mt-3">
          {retryLabel}
        </Button>
      ) : null}
    </Notice>
  );
}
