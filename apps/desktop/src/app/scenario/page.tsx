"use client";

import { Suspense } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { api, ApiError } from "@/api/client";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { Notice } from "@/components/ui/Notice";
import { Skeleton, SkeletonGroup } from "@/components/ui/Skeleton";
import { LinkButton } from "@/components/ui/LinkButton";
import { IconWarning } from "@/components/ui/icons";
import { NOTICE_VERSION } from "@/constants";
import type { ScenarioDetail } from "@/types/models";

/** 输入方式文案（契约 modalitySupport）。 */
function modalityText(detail: ScenarioDetail): string {
  if (detail.modalitySupport.text) {
    return detail.modalitySupport.voice ? "文字（语音暂未接入）" : "文字";
  }
  return "语音（暂未接入）";
}

function ScenarioBody({
  scenarioId,
  onStart,
}: {
  scenarioId: string | null;
  onStart: (scenarioId: string, releaseId: string) => void;
}): React.JSX.Element {
  const { data, loading, error, reload } = useAsyncResource(
    () => (scenarioId ? api.scenario(scenarioId) : Promise.resolve(null)),
    [scenarioId],
  );

  if (loading) {
    return (
      <div className="max-w-content">
        <SkeletonGroup className="space-y-4">
          <Skeleton className="h-8 w-1/3" />
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-2/3" />
        </SkeletonGroup>
      </div>
    );
  }

  // 整页错误态（design.md §5.5）：居中容器 + danger 48px 图标 + 重试；
  // 404 走「找不到这个任务」而不是错误态——下架与不存在都要能回到目录。
  if (error && !(error instanceof ApiError && error.code === "RESOURCE_NOT_FOUND")) {
    return (
      <div className="mx-auto max-w-[400px] px-6 py-12 text-center">
        <span className="mx-auto flex size-12 items-center justify-center text-danger">
          <IconWarning size={48} strokeWidth={1.5} />
        </span>
        <h2 className="mt-4 text-h3 font-semibold text-ink">任务详情读取失败</h2>
        <p className="mt-2 text-help text-ink-soft">
          {error instanceof ApiError
            ? `${error.message}${errorGuidance(error.code)}`
            : "请重试；若持续失败，请保留页面信息联系平台管理员。"}
        </p>
        <div className="mt-5 flex flex-wrap items-center justify-center gap-3">
          <Button variant="secondary" onClick={reload}>
            重试
          </Button>
          <LinkButton href="/catalog" variant="ghost">
            回到任务库
          </LinkButton>
        </div>
      </div>
    );
  }

  if (error || !data) {
    return (
      <div className="max-w-content">
        <Card padded="roomy">
          <h2 className="text-h2 font-semibold text-ink">找不到这个任务</h2>
          <p className="mt-2 text-body text-ink-soft">
            任务可能已下架，或链接中的 <code className="cs-numeric">id</code> 已失效。下架不会抹掉已生成的报告。
          </p>
          {error instanceof ApiError ? (
            <ErrorAlert className="mt-4" onRetry={reload}>
              {errorGuidance(error.code)}
            </ErrorAlert>
          ) : null}
          <div className="mt-5">
            <LinkButton href="/catalog" variant="primary">
              回到任务库
            </LinkButton>
          </div>
        </Card>
      </div>
    );
  }

  const scenario = data as ScenarioDetail;

  return (
    <div className="grid max-w-content gap-6 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
      <div className="space-y-6">
        <Card
          padded="roomy"
          title={scenario.scenarioTitle}
          subtitle={`${scenario.role.name} · 约 ${scenario.estimatedMinutes} 分钟`}
          actions={<Badge variant="primary">{scenario.scenarioStableKey}</Badge>}
        >
          <h2 className="text-h2 font-semibold text-ink">训练目标</h2>
          <p className="mt-2 text-body text-ink-soft">{scenario.goal}</p>
          <p className="mt-2 text-help text-ink-soft">{scenario.summary}</p>

          <h3 className="mt-6 text-h3 font-semibold text-ink">公开开场</h3>
          <p className="mt-2 text-body text-ink-soft">{scenario.opening.roleText}</p>
          <p className="mt-2 text-help text-ink-soft">{scenario.opening.studentHint}</p>

          <h3 className="mt-6 text-h3 font-semibold text-ink">公开约束</h3>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-body text-ink-soft">
            {scenario.publicConstraints.map((constraint) => (
              <li key={constraint}>{constraint}</li>
            ))}
          </ul>
        </Card>

        <Card
          title="阶段说明"
          subtitle={`共 ${scenario.phases.length} 个阶段；每阶段的目标与推进条件由服务端掌握`}
        >
          <ol className="mt-2 space-y-3">
            {scenario.phases.map((phase, index) => (
              <li key={phase.code} className="flex gap-3">
                <span
                  aria-hidden="true"
                  className="cs-numeric mt-0.5 flex size-6 shrink-0 items-center justify-center rounded-md border border-line-strong bg-surface text-help font-semibold text-ink-faint"
                >
                  {index + 1}
                </span>
                <div className="min-w-0">
                  <p className="text-body font-semibold text-ink">
                    {phase.name}
                    <span className="cs-numeric ml-2 text-micro text-ink-faint">{phase.code}</span>
                  </p>
                  <p className="mt-0.5 text-help text-ink-soft">{phase.objective}</p>
                </div>
              </li>
            ))}
          </ol>
        </Card>

        <Card title="评分会看什么" subtitle="每个维度注册若干必需指标，本任务只测其中一部分">
          <ul className="space-y-2 text-body text-ink-soft">
            {scenario.rubricSummary.dimensions.map((dimension) => (
              <li key={dimension.code}>
                <span className="cs-numeric">{dimension.code}</span> {dimension.name}
                <span className="text-ink-faint"> · 必需指标 {dimension.requiredMetrics}</span>
              </li>
            ))}
          </ul>
          <p className="mt-4 text-body text-ink-soft">
            拿不到有效证据的维度会显示「未观察到」，
            <strong className="font-semibold text-ink">不会</strong>
            被算成 0 分。
          </p>
          {/* 隐藏判据与标准答案只属于评审侧：这里明确说明不展示，避免学生按答案排练 */}
          <p className="mt-2 text-help text-ink-faint">
            本页不展示隐藏判据与标准答案；评分参考只会在报告里按你的原话逐条呈现。
          </p>
        </Card>
      </div>

      <div className="space-y-6">
        <Card title="角色卡" subtitle="与你对话的角色定位">
          <p className="text-body font-semibold text-ink">{scenario.role.name}</p>
          <p className="mt-2 text-body text-ink-soft">{scenario.role.summary}</p>
        </Card>

        <Card title="开始前确认">
          <dl className="space-y-4 text-body">
            <div>
              <dt className="text-help text-ink-soft">所需输入</dt>
              <dd className="m-0 text-ink">{modalityText(scenario)}</dd>
            </div>
            <div>
              <dt className="text-help text-ink-soft">轮次范围</dt>
              <dd className="cs-numeric m-0 text-left text-ink">
                {scenario.minCompletedTurns}–{scenario.maxCompletedTurns} 轮
              </dd>
            </div>
            <div>
              <dt className="text-help text-ink-soft">发布版本</dt>
              <dd className="cs-numeric m-0 text-left text-ink">{scenario.releaseId}</dd>
            </div>
            <div>
              <dt className="text-help text-ink-soft">外发数据</dt>
              <dd className="m-0 text-ink">
                当前训练与评分使用模拟模型，不向模型供应商发送练习作答。自备 Key 的连接测试是独立操作；接入真实训练后须另行确认外发范围。
              </dd>
            </div>
          </dl>
          <div className="mt-6 space-y-3">
            <Button
              variant="primary"
              className="w-full"
              onClick={() => onStart(scenario.scenarioStableKey, scenario.releaseId)}
            >
              开始文字练习
            </Button>
            <Button variant="secondary" className="w-full" disabled>
              语音练习（暂未接入）
            </Button>
            <p className="text-help text-ink-soft">
              当前仅支持文字练习，不会请求麦克风权限；录音、转写与确认流程尚未交付。
            </p>
          </div>
        </Card>

        <Notice variant="info" title="开始前需要两项同意">
          「训练告知」与「文本外发」，告知版本{" "}
          <span className="cs-numeric">{NOTICE_VERSION}</span>
          。没有同意时创建会话会返回 403 CONSENT_REQUIRED。
        </Notice>
      </div>
    </div>
  );
}

function ScenarioFallback(): React.JSX.Element {
  return (
    <div className="max-w-content">
      <SkeletonGroup rows={3}>
        <Skeleton className="h-8 w-1/3" />
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-2/3" />
      </SkeletonGroup>
    </div>
  );
}

export default function ScenarioPage(): React.JSX.Element {
  return (
    <AppShell
      header={
        <PageHeader
          title="情境详情"
          subtitle="开始前展示目标、约束、所需输入与外发方式"
          breadcrumb={[{ label: "任务库", href: "/catalog" }, { label: "情境详情" }]}
          actions={
            <LinkButton href="/catalog" variant="ghost">
              返回任务库
            </LinkButton>
          }
        />
      }
    >
      <Suspense fallback={<ScenarioFallback />}>
        <ScenarioContent />
      </Suspense>
    </AppShell>
  );
}

function ScenarioContent(): React.JSX.Element {
  const router = useRouter();
  const params = useSearchParams();
  const scenarioId = params.get("id");
  return (
    <>
      {scenarioId ? null : (
        <Notice variant="warning" title="链接里缺少任务 ID" className="mb-6">
          请从任务库进入；查询参数形式为 <code className="cs-numeric">/scenario?id=&lt;id&gt;</code>，
          静态托管与刷新下都稳定。
        </Notice>
      )}
      <ScenarioBody
        scenarioId={scenarioId}
        onStart={(id, releaseId) => {
          // 会话真正创建在练习页（session=new）；这里只做导航，
          // 「已创建练习会话，进入第 N 阶段」由练习页在拿到 SessionDetail 后播报，
          // 避免创建失败（如 403 CONSENT_REQUIRED）时先播了一句没发生的成功。
          router.push(
            `/practice?session=new&scenario=${encodeURIComponent(id)}&release=${encodeURIComponent(releaseId)}`,
          );
        }}
      />
    </>
  );
}
