import { Badge } from "@/components/ui/Badge";
import { LinkButton } from "@/components/ui/LinkButton";
import type { SessionDetail } from "@/types/models";

type Progress = NonNullable<SessionDetail["scoringProgress"]>;

const STAGES: Record<Progress["stage"], string> = {
  queued: "作答已排队",
  reviewing: "正在评审作答",
  retrying: "正在自动重试",
  adjudicating: "正在追加复核",
  finalizing: "正在生成报告",
};

function hasProgress(progress: SessionDetail["scoringProgress"]): progress is Progress {
  if (!progress || !Object.hasOwn(STAGES, progress.stage)) return false;
  const { elapsedSeconds, completedSamples, plannedSamples } = progress;
  return Number.isSafeInteger(elapsedSeconds) && elapsedSeconds >= 0 &&
    Number.isSafeInteger(completedSamples) && completedSamples >= 0 &&
    (plannedSamples === 2 || plannedSamples === 3) && completedSamples <= plannedSamples;
}

function waitDuration(seconds: number): string {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  return (hours ? `${hours} 小时 ` : "") + (hours || minutes ? `${minutes} 分 ` : "") + `${seconds % 60} 秒`;
}

/** 耗时和评审次数均随会话回执更新。追加复核会增加总次数，不能折算成报告完成百分比。 */
export function ScoringWait({ session, refreshFailed }: {
  session: SessionDetail;
  refreshFailed: boolean;
}): React.JSX.Element {
  const progress = !refreshFailed && hasProgress(session.scoringProgress) ? session.scoringProgress : null;
  const title = refreshFailed ? "暂时无法更新评分进度" : progress ? STAGES[progress.stage] : "评分进行中";
  return (
    <section aria-label="评分进度" className="mx-auto max-w-[600px] py-2 text-center">
      <div className="flex flex-wrap items-center justify-center gap-3">
        <Badge variant={refreshFailed ? "warning" : "info"}>{refreshFailed ? "已提交" : "评分中"}</Badge>
        {progress && (
          <span role="timer" aria-live="off" className="text-help tabular-nums text-ink-soft">
            已等待 {waitDuration(progress.elapsedSeconds)}
          </span>
        )}
      </div>
      <h2 className="mt-2 text-h3 font-semibold text-ink">{title}</h2>
      <p className="mt-1 text-help tabular-nums text-ink-soft">
        {progress ? `已完成 ${progress.completedSamples} / ${progress.plannedSamples} 次评审`
          : `已提交 ${session.progress.completedTurns} 轮作答`}
        {progress?.stage === "retrying" && "，无需重新提交"}
      </p>
      <p className="mt-2 text-help text-ink-soft">
        {session.controlledMode ? "保持应用运行，稍后从历史记录查看进度。" :
          "可以继续练下一题。保持应用运行和当前登录，报告完成后会在应用内提醒你。"}
      </p>
      <div className="mt-3 flex flex-wrap justify-center gap-2">
        <LinkButton href="/history" variant="secondary" size="sm">查看历史记录</LinkButton>
        {!session.controlledMode && <LinkButton href="/catalog" size="sm">继续选题</LinkButton>}
      </div>
    </section>
  );
}
