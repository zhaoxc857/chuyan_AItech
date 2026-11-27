import { LinkButton } from "@/components/ui/LinkButton";
import type { SessionListItem } from "@/types/models";

type HistorySession = Pick<SessionListItem, "sessionId" | "scenarioTitle" | "state" | "hasReport">;

/** 只导航到已有会话；是否可作答、提交或重试仍由详情页的 allowedActions 决定。 */
export function HistorySessionNavigation({ session }: { session: HistorySession }): React.JSX.Element {
  let label: string;
  let page: "practice" | "report" = "practice";

  switch (session.state) {
    case "OPEN":
      label = "继续练习";
      break;
    case "SUBMITTED":
      label = "查看评分进度";
      break;
    case "SCORE_FAILED":
      label = "查看评分失败";
      break;
    case "REPORT_READY":
      // 列表未确认报告可用时，先查询详情，不把尚不可取回的报告显示成可下载。
      label = session.hasReport ? "看报告" : "查看评分状态";
      page = session.hasReport ? "report" : "practice";
      break;
    case "ABANDONED":
      return <span className="text-help text-ink-faint">已放弃，无报告</span>;
    case "DELETING":
      return <span className="text-help text-ink-faint">删除中</span>;
    default:
      return <span className="text-help text-ink-faint">暂无可用入口</span>;
  }

  return (
    <LinkButton
      href={`/${page}?session=${encodeURIComponent(session.sessionId)}`}
      variant="ghost"
      size="sm"
      aria-label={`${label}：${session.scenarioTitle}`}
    >
      {label}
    </LinkButton>
  );
}
