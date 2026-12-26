"use client";

import { useEffect, useMemo, useState } from "react";
import { api } from "@/api/client";
import { BehaviorComparison } from "@/components/domain/BehaviorComparison";
import { PracticeNotebook, useLocalOwner, usePracticeNotes, type PracticeNotesState } from "@/components/domain/PracticeNotes";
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
import { hasBehaviorMatch } from "@/lib/behavior-comparison";
import { noteLink } from "@/lib/practice-notes";
import { CRITERION_NAMES, DIMENSIONS, PRACTICE_TIPS } from "@/lib/practice-tips";
import {
  loadTrainingSessions,
  nextFocus,
  nextMidnight,
  pendingSessionLabel,
  selectHomeAction,
  trainingActivity,
  watchPracticeDeadline,
  type HomePrimaryAction,
  type TrainingActivity,
  type TrainingSessions,
} from "@/lib/training-home";
import { useAuth } from "@/stores/auth";
import { useSettings } from "@/lib/settings";
import type { ProgressResponse } from "@/types/models";
import { formatDateTime } from "@/utils/time";

function PrimaryActionCard({
  action,
  sessions,
  activity,
  owner,
  notebook,
}: {
  action: HomePrimaryAction;
  sessions: AsyncResource<TrainingSessions>;
  activity: TrainingActivity | null;
  owner: string | null;
  notebook: PracticeNotesState | null;
}) {
  const { data, reload } = sessions;
  const pending = data?.pending;
  const report = data?.report;
  const partial = data?.partial;
  const mode = report && activity?.sources.get(report.sessionId);
  const reportLabel = mode === "simulated" ? "模拟演示" : mode === "external" ? "外部评审" :
    report?.quality === "partial" ? "部分维度有效" : report?.quality === "insufficient" ? "暂无维度分" :
    activity ? "未计入统计" : "评审来源见报告";
  const pendingLabel = pending ? pendingSessionLabel(pending) : "";

  const catalogCopy = action.kind === "catalog"
    ? action.reason === "first"
      ? {
          title: "从一个熟悉的情境开始",
          description: "先讲清你做了什么、为什么这样做，以及怎么确认结果。挑一道日常任务开始练习。",
        }
      : action.reason === "demo"
        ? {
            title: "去任务库挑选日常练习",
            description: "目前只有模拟演示记录，正式专项会结合外部评审生成。下方保留模拟建议供参考。",
          }
        : action.reason === "draft"
          ? {
              title: "去任务库开始新练习",
              description: "你保存了未加入计划的本机草稿，可继续回看修改，或直接挑一道新题练习。",
            }
          : action.reason === "returning"
            ? {
                title: "换个情境再练一次",
                description: "选一条报告里的建议，试着把它用在新的回答里。",
              }
            : {
                title: "选择其他练习",
                description: "部分训练记录尚未完整读出，你可以先重试加载，或直接去任务库挑选练习。",
              }
    : null;

  return (
    <Card className="flex min-w-0 flex-col gap-4 [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 font-semibold text-ink">
          <IconPractice className="text-primary" />当前最优先行动
        </h2>
        <LinkButton href="/history" size="sm" variant="ghost">历史记录</LinkButton>
      </div>

      {partial && (
        <Notice variant="warning" title="只读到了部分记录">
          可能还有其他练习或更新的报告。
          <Button size="sm" variant="ghost" onClick={reload}>重试</Button>
        </Notice>
      )}

      {sessions.error ? (
        <ErrorAlert title="练习记录读取失败" onRetry={reload}>
          暂时无法显示进行中的任务和报告。也可以从历史记录进入。
        </ErrorAlert>
      ) : null}

      {action.kind === "loading" && (
        <SkeletonGroup label={
          action.source === "sessions" ? "正在读取练习记录…"
            : action.source === "notebook" ? "正在读取本机复练记录…"
              : "正在查找专项建议…"
        } />
      )}

      {action.kind === "resume" && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="primary">进行中</Badge>
          </div>
          <h3 className="text-h2 font-semibold break-words text-ink">{action.session.scenarioTitle}</h3>
          <p className="text-body text-ink-soft">上次更新 {formatDateTime(action.session.updatedAt)}</p>
          <div className="flex flex-wrap gap-2">
            <LinkButton href={action.href} variant="primary">{action.label}</LinkButton>
            {pending && (
              <LinkButton
                href={"/practice?session=" + encodeURIComponent(pending.sessionId)}
                variant="secondary"
                aria-label={pendingLabel + " · " + pending.scenarioTitle}
              >
                {pendingLabel}
              </LinkButton>
            )}
          </div>
        </div>
      )}

      {action.kind === "pending" && (
        <div className="space-y-3">
          <h3 className="text-h2 font-semibold break-words text-ink">{action.session.scenarioTitle}</h3>
          <p className="text-body text-ink-soft">上次更新 {formatDateTime(action.session.updatedAt)}</p>
          <div className="flex flex-wrap gap-2">
            <LinkButton href={action.href} variant="primary">{action.label}</LinkButton>
          </div>
        </div>
      )}

      {action.kind === "plan" && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={action.dayLabel === "今天复练" ? "primary" : "info"}>{action.dayLabel}</Badge>
            <span className="text-help text-ink-soft">
              {action.plan.criterionCode} {DIMENSIONS[action.plan.criterionCode.slice(0, 2)]}
            </span>
          </div>
          <h3 className="text-h2 font-semibold break-words text-ink">
            {CRITERION_NAMES[action.plan.criterionCode] ?? action.plan.criterionCode}
          </h3>
          <p className="text-body text-ink-soft">{PRACTICE_TIPS[action.plan.criterionCode]}</p>
          <p className="text-help text-ink-soft">
            {action.plan.scenarioStableKey.toUpperCase()} 第 {Number(action.plan.utteranceId.slice(-2))} 轮
            {action.plan.draft && " · 已存草稿"}
            {action.dayLabel === "明日复练" && " · 计划安排在明日，也可以现在开始"}
          </p>
          {action.mode === "compare" ? (
            <div className="space-y-2">
              {owner && !notebook?.disabled && (
                <BehaviorComparison
                  key={JSON.stringify([owner, action.plan.updatedAt, action.plan.comparisonSessionId])}
                  note={action.plan}
                  owner={owner}
                  variant="primary"
                  size="md"
                />
              )}
              <div className="flex flex-wrap gap-2">
                <LinkButton href={action.reviewHref} variant="secondary" size="sm">
                  回到原话{action.plan.draft && "与草稿"}
                </LinkButton>
              </div>
            </div>
          ) : action.mode === "swap" ? (
            <div className="flex flex-wrap gap-2">
              <LinkButton href={action.href} variant="primary">{action.label}</LinkButton>
              <LinkButton href={action.reviewHref} variant="secondary">
                回到原话{action.plan.draft && "与草稿"}
              </LinkButton>
            </div>
          ) : (
            <div className="flex flex-wrap gap-2">
              <LinkButton href={action.href} variant="primary">{action.label}</LinkButton>
            </div>
          )}
        </div>
      )}

      {action.kind === "focus" && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant="primary">来自历次外部评审</Badge>
            {action.focus.criterionCode && (
              <span className="text-help text-ink-soft">{action.focus.criterionCode}</span>
            )}
          </div>
          <h3 className="text-h2 font-semibold break-words text-ink">
            {action.focus.label}{action.focus.criterionName ? " · " + action.focus.criterionName : ""}
          </h3>
          <p className="text-body text-ink-soft">{action.focus.action}</p>
          <div className="flex flex-wrap gap-2">
            <LinkButton href={action.href} variant="primary">{action.label}</LinkButton>
            {action.catalogHref && (
              <LinkButton href={action.catalogHref} variant="secondary">按维度选题</LinkButton>
            )}
          </div>
        </div>
      )}

      {action.kind === "catalog" && catalogCopy && (
        <div className="space-y-3">
          <h3 className="text-h2 font-semibold break-words text-ink">{catalogCopy.title}</h3>
          <p className="text-body text-ink-soft">{catalogCopy.description}</p>
          <div className="flex flex-wrap gap-2">
            <LinkButton href={action.href} variant="primary">{action.label}</LinkButton>
          </div>
        </div>
      )}

      {data && (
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
          {report && (
            <LinkButton variant="secondary" size="sm" href={"/report?session=" + encodeURIComponent(report.sessionId)}>
              查看报告
            </LinkButton>
          )}
        </div>
      )}
    </Card>
  );
}

const weekday = new Intl.DateTimeFormat("zh-CN", { weekday: "short" });
const dateLabel = new Intl.DateTimeFormat("zh-CN", { month: "long", day: "numeric" });

function TrainingWeek({ activity }: { activity: TrainingActivity }) {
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

function Today({ progress, activity }: { progress: ProgressResponse; activity: TrainingActivity }) {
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

function TrainingHomeView({
  sessions,
  progress,
  owner,
  notebook,
}: {
  sessions: AsyncResource<TrainingSessions>;
  progress: AsyncResource<ProgressResponse>;
  owner: string | null;
  notebook: PracticeNotesState | null;
}) {
  const [today, setToday] = useState(() => new Date());
  useEffect(() => watchPracticeDeadline(nextMidnight(today), () => setToday(new Date())), [today]);
  const activity = useMemo(() => progress.data && trainingActivity(progress.data, today), [progress.data, today]);
  const action = useMemo(() => selectHomeAction({
    sessions,
    progress,
    notebook: notebook
      ? { enabled: true, data: notebook.data, loading: notebook.loading, error: notebook.error }
      : { enabled: false, data: null, loading: false, error: null },
    activity,
    isMatched: hasBehaviorMatch,
  }), [sessions, progress, notebook, activity]);

  const featuredCompareKey = action.kind === "plan" && action.mode === "compare"
    ? noteLink(action.plan)
    : null;

  return (
    <AppShell header={
      <PageHeader title="训练中心" subtitle="先完成当前最有用的一项练习，再回看统计与其他入口。" actions={
        <Button
          size="sm"
          variant="secondary"
          icon={<IconRefresh size={16} />}
          disabled={sessions.loading || progress.loading || Boolean(notebook?.loading)}
          onClick={() => { setToday(new Date()); sessions.reload(); progress.reload(); notebook?.reload(); }}
        >
          刷新
        </Button>
      } />
    }>
      <div className="mx-auto max-w-content-wide space-y-6">
        <PrimaryActionCard
          action={action}
          sessions={sessions}
          activity={activity ?? null}
          owner={owner}
          notebook={notebook}
        />
        {owner && notebook && (
          <PracticeNotebook owner={owner} notes={notebook} featuredCompareKey={featuredCompareKey} />
        )}
        <section aria-labelledby="week-title">
          <Card className={panel}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h2 id="week-title" className="font-semibold text-ink">近 7 天有效练习</h2>
              <LinkButton href="/progress" size="sm" variant="ghost">成长曲线</LinkButton>
            </div>
            {progress.loading ? <SkeletonGroup label="正在读取训练天数与次数…" /> : activity ? (
              <TrainingWeek activity={activity} />
            ) : (
              <ErrorAlert title="成长记录读取失败" onRetry={progress.reload}>暂时无法统计练习次数或提供专项建议。</ErrorAlert>
            )}
          </Card>
        </section>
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
                <IconCareer size={21} className="text-accent" />准备目标岗位的面试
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

function LocalTrainingHome({ owner }: { owner: string }) {
  const sessions = useAsyncResource(() => loadTrainingSessions(api.sessions), []);
  const progress = useAsyncResource(() => api.progress(), []);
  const notebook = usePracticeNotes(owner);
  return <TrainingHomeView sessions={sessions} progress={progress} owner={owner} notebook={notebook} />;
}

function StandardTrainingHome() {
  const sessions = useAsyncResource(() => loadTrainingSessions(api.sessions), []);
  const progress = useAsyncResource(() => api.progress(), []);
  return <TrainingHomeView sessions={sessions} progress={progress} owner={null} notebook={null} />;
}

export default function HomePage() {
  const { principal } = useAuth();
  const owner = useLocalOwner();
  const { mode, apiBaseUrl } = useSettings();
  if (!principal) return null;
  const scope = JSON.stringify([mode, apiBaseUrl, principal.kind, principal.id]);
  return owner
    ? <LocalTrainingHome key={scope} owner={owner} />
    : <StandardTrainingHome key={scope} />;
}
