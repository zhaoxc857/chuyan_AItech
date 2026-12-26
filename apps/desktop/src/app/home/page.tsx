"use client";

import { PracticeNotebook } from "@/components/domain/PracticeNotes";

import { useMemo } from "react";
import { api } from "@/api/client";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { IconCareer, IconFocus, IconPractice, IconRefresh, IconReport } from "@/components/ui/icons";
import { LinkButton } from "@/components/ui/LinkButton";
import { Notice } from "@/components/ui/Notice";
import { SkeletonGroup } from "@/components/ui/Skeleton";
import { useAsyncResource, type AsyncResource } from "@/hooks/useAsyncResource";
import { loadTrainingSessions, nextFocus, trainingActivity } from "@/lib/training-home";
import { useAuth } from "@/stores/auth";
import type { ProgressResponse } from "@/types/models";
import { formatDateTime } from "@/utils/time";

type Activity = ReturnType<typeof trainingActivity>;
type Sessions = Awaited<ReturnType<typeof loadTrainingSessions>>;

function CurrentPractice({ resource, activity }: { resource: AsyncResource<Sessions>; activity: Activity | null }) {
  const { data, loading, reload } = resource;
  if (loading) return <SkeletonGroup label="正在读取练习记录…" />;
  if (!data) return (
    <ErrorAlert title="练习记录读取失败" onRetry={reload}>
      暂时无法显示进行中的任务和报告。也可以从历史记录进入。
    </ErrorAlert>
  );
  const { active, pending, report, partial } = data;
  const task = active ?? pending;
  const mode = report && activity?.sources.get(report.sessionId);
  const reportLabel = mode === "simulated" ? "模拟演示" : mode === "external" ? "外部评审" :
    report?.quality === "partial" ? "部分维度有效" : report?.quality === "insufficient" ? "暂无维度分" :
    activity ? "未计入统计" : "评审来源见报告";
  const pendingLabel = pending?.state === "SCORE_FAILED" ? "查看评分失败原因" :
    pending?.state === "SUBMITTED" ? "查看评分进度" : "查看评分状态";
  return (
    <>
      {partial && (
        <Notice variant="warning" title="只读到了部分记录">
          可能还有其他练习或更新的报告。
          <Button size="sm" variant="ghost" onClick={reload}>重试</Button>
        </Notice>
      )}
      <div className="flex-1 space-y-3">
        <h3 className="text-h2 font-semibold break-words text-ink">
          {task?.scenarioTitle ?? (partial ? "选择其他练习" : report ? "换个情境再练一次" : "从一个熟悉的情境开始")}
        </h3>
        <p className="text-body text-ink-soft">
          {task ? "上次更新 " + formatDateTime(task.updatedAt) :
            report ? "选一条报告里的建议，试着把它用在新的回答里。" :
            "试试面试、工作汇报或客户沟通。选好任务后，先读清角色和目标。"}
        </p>
        <div className="flex flex-wrap gap-2">
          {task ? (
            <LinkButton href={"/practice?session=" + encodeURIComponent(task.sessionId)}>
              {active ? "继续练习" : pendingLabel}
            </LinkButton>
          ) : <LinkButton href="/catalog">去任务库选题</LinkButton>}
          {active && pending && (
            <LinkButton href={"/practice?session=" + encodeURIComponent(pending.sessionId)} variant="secondary"
              aria-label={pendingLabel + " · " + pending.scenarioTitle}>{pendingLabel}</LinkButton>
          )}
        </div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-line pt-4">
        <div className="min-w-0 flex-1 basis-40">
          <div className="flex flex-wrap items-center gap-2 text-help text-ink-soft">
            <IconReport size={16} />{partial ? "已读取的报告" : "最近报告"}
            {report && <Badge variant={mode === "simulated" ? "warning" : "neutral"}>{reportLabel}</Badge>}
          </div>
          {report ? (
            <>
              <p className="mt-1 break-words text-body font-medium text-ink">{report.scenarioTitle}</p>
              <p className="text-micro text-ink-soft tabular-nums">更新于 {formatDateTime(report.updatedAt)}</p>
            </>
          ) : (
            <p className="mt-1 text-help text-ink-soft">
              {partial ? "这部分记录里暂无报告。" : "练习提交并完成评分后，可在这里回看报告。"}
            </p>
          )}
        </div>
        {report && <LinkButton variant="secondary" size="sm" href={"/report?session=" + encodeURIComponent(report.sessionId)}>
          查看报告
        </LinkButton>}
      </div>
    </>
  );
}

const weekday = new Intl.DateTimeFormat("zh-CN", { weekday: "short" });
const dateLabel = new Intl.DateTimeFormat("zh-CN", { month: "long", day: "numeric" });

function TrainingWeek({ activity }: { activity: Activity }) {
  const modes = ["external", "simulated"] as const;
  return (
    <>
      <dl className="grid grid-cols-2 divide-x divide-line">
        {modes.map(mode => (
          <div key={mode} className="pl-4 first:pl-0">
            <dt className="text-help text-ink-soft">{mode === "external" ? "外部评审" : "模拟演示"}</dt>
            <dd className="flex flex-wrap items-baseline gap-x-2 text-body text-ink-soft tabular-nums">
              <span className="text-h2 font-semibold text-ink">{activity[mode].count} 次</span>
              <span>{activity[mode].days} 天</span>
            </dd>
          </div>
        ))}
      </dl>
      <table className="w-full table-fixed text-center text-micro">
        <caption className="sr-only">近 7 天每日有效练习次数，横线表示当天没有记录</caption>
        <thead>
          <tr className="text-ink-soft">
            <th scope="col" className="w-9 text-left font-medium">次数</th>
            {activity.days.map((day, index) => (
              <th key={day.date.getTime()} scope="col" title={dateLabel.format(day.date)}
                className={index === 6 ? "font-semibold text-primary" : "font-medium"}>
                {index === 6 ? "今天" : weekday.format(day.date)}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {modes.map(mode => (
            <tr key={mode}>
              <th scope="row" className="text-left font-medium text-ink-soft">{mode === "external" ? "外部" : "模拟"}</th>
              {activity.days.map(day => (
                <td key={day.date.getTime()} className="p-0.5">
                  <span className={"block rounded-md py-1 font-medium tabular-nums " + (!day[mode]
                    ? "bg-sunken text-ink-soft" : mode === "external"
                      ? "bg-primary-tint-strong text-primary-on-tint" : "bg-accent-tint text-accent-on-tint")}>
                    {day[mode] || "—"}
                  </span>
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
      <p className="text-help text-ink-soft">
        按本地报告生成日统计，含今天。仅计入成长曲线中有综合分的完整练习。模拟演示单列，不计入成长基线。
      </p>
    </>
  );
}

function Today({ progress, activity }: { progress: ProgressResponse; activity: Activity }) {
  const focus = nextFocus(progress, activity);
  const needEvidence = !activity.sources.size || progress.recommendations.some(item => item.status === "need_measurement");
  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        <IconFocus size={21} className="text-primary" />
        <h3 className="text-h3 font-semibold text-ink">
          {focus?.label ?? (needEvidence ? "说清一次具体经历" : "换个角色练表达")}
        </h3>
        {focus && <Badge variant={focus.mode === "simulated" ? "warning" : "primary"}>
          {focus.mode === "simulated" ? "模拟建议，仅供演示" : "来自历次外部评审"}
        </Badge>}
      </div>
      <p className="flex-1 text-body text-ink-soft">
        {focus?.action ?? (needEvidence
          ? "目前还没有足够的依据推荐专项。下一次试着说清你做了什么、为什么这样做，以及如何确认结果。"
          : "暂时没有专项建议。试着对不同的人解释同一件事，看看哪些细节需要补充。")}
      </p>
      <div className="flex flex-wrap gap-2">
        {focus?.scenarioHref && (
          <LinkButton href={focus.scenarioHref} size="sm" variant="secondary">查看推荐任务</LinkButton>
        )}
        <LinkButton href={focus?.href ?? "/catalog"} size="sm" variant={focus?.scenarioHref ? "ghost" : "secondary"}>
          {focus ? "按维度选题" : "浏览任务库"}
        </LinkButton>
      </div>
    </>
  );
}

const grid = "grid gap-5 md:grid-cols-2 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]";
const panel = "flex min-w-0 flex-col gap-4";

function TrainingHome() {
  const sessions = useAsyncResource(() => loadTrainingSessions(api.sessions), []);
  const progress = useAsyncResource(() => api.progress(), []);
  const activity = useMemo(() => progress.data && trainingActivity(progress.data), [progress.data]);
  return (
    <AppShell header={
      <PageHeader title="训练中心" subtitle="继续上次练习，看看今天可以练什么。" actions={
        <Button size="sm" variant="secondary" icon={<IconRefresh size={16} />}
          disabled={sessions.loading || progress.loading} onClick={() => { sessions.reload(); progress.reload(); }}>刷新</Button>
      } />
    }>
      <div className="mx-auto max-w-content-wide space-y-6">
        <div className={grid}>
          <Card className={panel}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="flex items-center gap-2 font-semibold text-ink">
                <IconPractice className="text-primary" />我的练习
              </h2>
              <LinkButton href="/history" size="sm" variant="ghost">历史记录</LinkButton>
            </div>
            <CurrentPractice resource={sessions} activity={activity} />
          </Card>
          <Card className={panel}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 className="font-semibold text-ink">近 7 天有效练习</h2>
              <LinkButton href="/progress" size="sm" variant="ghost">成长曲线</LinkButton>
            </div>
            {progress.loading ? <SkeletonGroup label="正在读取训练天数与次数…" /> : activity ? (
              <TrainingWeek activity={activity} />
            ) : (
              <ErrorAlert title="成长记录读取失败" onRetry={progress.reload}>暂时无法统计练习次数或提供专项建议。</ErrorAlert>
            )}
          </Card>
        </div>
        <PracticeNotebook />
        <section aria-labelledby="today-title">
          <h2 id="today-title" className="mb-3 text-h2 font-semibold text-ink">今天练什么</h2>
          <div className={grid}>
            <Card className={panel}>
              {activity && progress.data ? <Today progress={progress.data} activity={activity} /> : progress.loading
                ? <SkeletonGroup label="正在查找专项建议…" />
                : <><h3 className="text-h3 font-semibold text-ink">自主选题</h3>
                  <p className="flex-1 text-body text-ink-soft">专项建议暂不可用，仍可按角色和能力维度挑选任务。</p>
                  <LinkButton href="/catalog" size="sm" variant="secondary" className="self-start">浏览任务库</LinkButton></>}
            </Card>
            <Card className={panel}>
              <h3 className="flex items-center gap-2 text-h3 font-semibold text-ink">
                <IconCareer size={21} className="text-accent"/>准备目标岗位的面试
              </h3>
              <p className="flex-1 text-body text-ink-soft">对照简历和岗位要求，挑一段真实经历，练习回答面试问题和追问。</p>
              <LinkButton href="/career" size="sm" variant="secondary" className="self-start">岗位训练</LinkButton>
            </Card>
          </div>
        </section>
      </div>
    </AppShell>
  );
}

export default function HomePage() {
  const { principal } = useAuth();
  return principal ? <TrainingHome key={principal.id} /> : null;
}
