"use client";

import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { api, ApiError } from "@/api/client";
import { apiMode, useSettings } from "@/lib/settings";
import { TextPlanSummary } from "@/components/domain/TextPlanSummary";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { RolePortrait, roleProfile } from "@/components/domain/RolePortrait";
import { studyForm, studyUse } from "@/lib/study-use";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Switch } from "@/components/ui/Choice";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { Select } from "@/components/ui/Field";
import { Notice } from "@/components/ui/Notice";
import { Skeleton, SkeletonGroup } from "@/components/ui/Skeleton";
import { LinkButton } from "@/components/ui/LinkButton";
import { IconWarning } from "@/components/ui/icons";
import { NOTICE_VERSION } from "@/constants";
import type { Modality, ScenarioDetail, StudyArm, StudyFormId, StudyTimepoint } from "@/types/models";

interface ControlledStartOptions {
  controlledMode: true;
  studyArm: StudyArm;
  timepoint: StudyTimepoint;
  formId: StudyFormId | null;
}

const STUDY_ARM_OPTIONS: Array<{ value: StudyArm; label: string }> = [
  { value: "unspecified", label: "未分组" },
  { value: "intervention", label: "干预组" },
  { value: "control", label: "对照组" },
];

const TIMEPOINT_OPTIONS: Array<{ value: StudyTimepoint; label: string }> = [
  { value: "T0", label: "前测 T0" },
  { value: "T4", label: "后测 T4" },
  { value: "practice", label: "日常施测" },
];

const FORM_ID_OPTIONS: Array<{ value: StudyFormId | ""; label: string }> = [
  { value: "", label: "不指定等值卷" },
  { value: "form_a", label: "等值卷 A（I01 + C01）" },
  { value: "form_b", label: "等值卷 B（I02 + P01）" },
];

/** 输入方式文案（契约 modalitySupport）。 */
function modalityText(detail: ScenarioDetail): string {
  if (detail.modalitySupport.text && detail.modalitySupport.voice) return "文字 / 语音";
  if (detail.modalitySupport.text) return "文字";
  return "语音";
}

const SOURCE_LABELS = {
  mock: "本机模拟",
  "chatgpt-plan": "ChatGPT 套餐",
  "openai-compatible": "已配置的 API 服务",
  unavailable: "暂不可用",
};

function ScenarioBody({
  scenarioId,
  onStart,
}: {
  scenarioId: string | null;
  onStart: (
    scenarioId: string,
    releaseId: string,
    modality: Modality,
    controlled?: ControlledStartOptions,
    textPlanId?: string,
  ) => void;
}): React.JSX.Element {
  const { data, loading, error, reload } = useAsyncResource(
    () => (scenarioId ? api.scenario(scenarioId) : Promise.resolve(null)),
    [scenarioId],
  );
  const capsResource = useAsyncResource(
    () => api.modelConnectionCapabilities().catch(() => null),
    [],
  );
  const { apiBaseUrl } = useSettings();
  const asrRequiresEgress = capsResource.data?.voice_capabilities?.asr_requires_egress_consent;
  const [controlledMode, setControlledMode] = useState(false);
  const [studyArm, setStudyArm] = useState<StudyArm>("unspecified");
  const [timepoint, setTimepoint] = useState<StudyTimepoint>("T0");
  const [formOverride, setFormOverride] = useState<StudyFormId | "" | null>(null);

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
          : "请稍后再试，或返回任务库选择其他任务。"}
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
            任务可能已下架，或链接已失效。你仍可以在历史记录里查看已有报告。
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
  const who = roleProfile(scenario.scenarioStableKey);
  const providers = capsResource.data?.textProviders ?? (
    apiMode() === "mock" ? { actor: "mock", judge: "mock" } as const : null
  );
  const textPlan = capsResource.data?.textPlan;
  const needsPlan = apiMode() === "live" && apiBaseUrl === "";
  const planBlocked = needsPlan && (capsResource.loading || !textPlan?.planId);
  const voice = capsResource.data?.voice_capabilities;
  const unknownSource = capsResource.loading ? "正在确认…" : "尚未确认";
  const sendsText = providers && [providers.actor, providers.judge].some(
    (source) => source === "chatgpt-plan" || source === "openai-compatible",
  );
  const effectiveFormId = formOverride !== null ? formOverride : studyForm(scenario.scenarioStableKey);
  const controlledOptions: ControlledStartOptions | undefined = controlledMode
    ? { controlledMode: true, studyArm, timepoint, formId: effectiveFormId || null }
    : undefined;

  return (
    <div className="mx-auto grid max-w-content items-start gap-6 min-compact:grid-cols-[minmax(0,1.6fr)_minmax(19rem,1fr)]">
        <Card padded="roomy" className="min-w-0">
          <div className="flex flex-wrap items-center gap-3">
            <Badge variant="primary">{scenario.scenarioStableKey}</Badge>
            <span className="text-help text-ink-soft">约 {scenario.estimatedMinutes} 分钟 · {modalityText(scenario)}</span>
          </div>
          <h2 className="mt-3 text-h2 font-semibold text-ink">{scenario.scenarioTitle}</h2>
          <p className="mt-2 text-body text-ink-soft">{scenario.summary}</p>
          <h3 className="mt-5 text-h3 font-semibold text-ink">练习目标</h3>
          <p className="mt-2 text-body text-ink-soft">{scenario.goal}</p>

          <div className="mt-6 rounded-lg bg-primary-tint p-4">
            <div className="flex items-start gap-3">
              <RolePortrait person={who.key} />
              <div>
                <h3 className="text-body font-semibold text-primary-on-tint">{scenario.role.name || who.label}</h3>
                <p className="mt-1 text-help text-primary-on-tint">{scenario.role.summary}</p>
              </div>
            </div>
            <blockquote className="mt-3 rounded-lg rounded-tl-sm bg-surface px-4 py-3 text-body text-ink">
              <span className="sr-only">开场白</span>{scenario.opening.roleText}
            </blockquote>
          </div>
          {!controlledMode && scenario.opening.studentHint ? (
            <p className="mt-2 text-help text-ink-soft">{scenario.opening.studentHint}</p>
          ) : null}

          <h3 className="mt-6 text-h3 font-semibold text-ink">公开约束</h3>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-body text-ink-soft">
            {scenario.publicConstraints.map((constraint) => (
              <li key={constraint}>{constraint}</li>
            ))}
          </ul>
        </Card>

      <div className="order-last min-w-0 space-y-6 min-compact:col-start-1 min-compact:row-start-2">
        <Card
          title="练习步骤"
          subtitle={`这次对话分为 ${scenario.phases.length} 个阶段。`}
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
                  </p>
                  {!controlledMode && <p className="mt-0.5 text-help text-ink-soft">{phase.objective}</p>}
                </div>
              </li>
            ))}
          </ol>
        </Card>

        <Card title="评分会看什么" subtitle="评审会从你的作答中寻找以下能力的具体表现。">
          <ul className="space-y-2 text-body text-ink-soft">
            {scenario.rubricSummary.dimensions.map(({ code, name, requiredMetrics }) => (
              <li key={code}>
                <span className="cs-numeric">{code}</span> {name}
                <span className="text-ink-soft">
                  {" · "}{Array.isArray(requiredMetrics) ? requiredMetrics.length : requiredMetrics} 项必需指标
                </span>
              </li>
            ))}
          </ul>
          <p className="mt-4 text-body text-ink-soft">
            证据不足时，报告会显示“未观察到”，不计零分。
          </p>
          {/* 隐藏判据与标准答案只属于评审侧：这里明确说明不展示，避免学生按答案排练 */}
          <p className="mt-2 text-help text-ink-faint">
            {controlledMode
              ? "受控施测期间会隐藏作答提示和参考答案。"
              : "请按自己的判断作答。练习结束后，可在报告中回看相关原话。"}
          </p>
        </Card>
      </div>

      <div className="min-w-0 space-y-5 min-compact:col-start-2 min-compact:row-span-2 min-compact:row-start-1">
        <Card title="开始前确认">
          <p className="text-body text-ink-soft">
            完成 {scenario.minCompletedTurns} 轮后可以提交，最多练习 {scenario.maxCompletedTurns} 轮。
          </p>
          {!controlledMode && (
            <p className="mt-2 text-help text-ink-soft">
              对方提醒后，若再次受到人身攻击，可能提前结束对话。已确认的回答会自动提交评分。
              {sendsText && "如使用外部评审，将按你的授权发送内容，可能消耗额度。"}
            </p>
          )}
          <div className="mt-4 rounded-lg border border-line bg-surface p-4">
            {textPlan ? <TextPlanSummary plan={textPlan} /> : (
            <dl className="space-y-2 text-body" aria-live="polite">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <dt className="text-ink-soft">AI 对话</dt>
                <dd className="m-0 font-semibold text-ink">{providers ? SOURCE_LABELS[providers.actor] ?? unknownSource : unknownSource}</dd>
              </div>
              <div className="flex flex-wrap items-center justify-between gap-2">
                <dt className="text-ink-soft">作答评审</dt>
                <dd className="m-0 font-semibold text-ink">{providers ? SOURCE_LABELS[providers.judge] ?? unknownSource : unknownSource}</dd>
              </div>
            </dl>
            )}
            {planBlocked && !capsResource.loading && (
              <p className="mt-2 text-help text-danger" role="alert">尚未确认对话和评审服务。请先核对账号设置，再重新读取。</p>
            )}
            {providers?.judge === "mock" ? (
              <p className="mt-2 text-help text-ink-soft">模拟评分仅供练习参考，不计入个人成长基线。</p>
            ) : providers?.judge === "chatgpt-plan" || providers?.judge === "openai-compatible" ? (
              <p className="mt-2 text-help text-ink-soft">评分完整且未使用预设话术补救时，可参与同组个人成长对比。</p>
            ) : null}
            {sendsText ? (
              <p className="mt-2 text-help text-ink-soft">授权后会发送相关作答和对话。对话与评审可能多次调用并产生用量。此处只读取配置，不测试连接或余额。请勿透露个人信息或工作机密。</p>
            ) : !providers && !capsResource.loading ? (
              <p className="mt-2 text-help text-ink-soft">请先到账号页核实模型配置和数据发送方式。</p>
            ) : null}
            <LinkButton href="/account#model-connections" size="sm" variant="secondary" className="mt-3">
              查看模型连接
            </LinkButton>
            {needsPlan && (
              <Button variant="ghost" size="sm" className="mt-3" disabled={capsResource.loading} onClick={capsResource.reload}>
                重新读取模型
              </Button>
            )}
          </div>
          <div className="mt-4">
              <Switch
                label="受控施测模式"
                checked={controlledMode}
                onChange={setControlledMode}
                onText="已开启受控施测（隐藏作答提示）"
                offText="常规练习模式"
              />
            {controlledOptions ? (
              <div className="mt-4 space-y-3">
                <Select
                  label="研究分组"
                  value={studyArm}
                  onChange={(event) => setStudyArm(event.target.value as StudyArm)}
                  options={STUDY_ARM_OPTIONS}
                />
                <Select
                  label="施测时间点"
                  value={timepoint}
                  onChange={(event) => setTimepoint(event.target.value as StudyTimepoint)}
                  options={TIMEPOINT_OPTIONS}
                />
                <Select
                  label="等值卷别"
                  value={effectiveFormId}
                  onChange={(event) => setFormOverride(event.target.value as StudyFormId | "")}
                  options={FORM_ID_OPTIONS}
                />
                <div className="rounded-lg bg-sunken p-3 text-help text-ink-soft" aria-live="polite">
                  <strong className="text-ink">研究用途</strong>
                  <p className="mt-1">{studyUse(scenario.scenarioStableKey, providers?.judge, controlledOptions)}</p>
                </div>
              </div>
            ) : null}
          </div>
          <div className="mt-6 space-y-3">
            <Button
              variant="primary"
              className="w-full"
              disabled={!scenario.modalitySupport.text || planBlocked}
              onClick={() => onStart(scenario.scenarioStableKey, scenario.releaseId, "text", controlledOptions, textPlan?.planId)}
            >
              开始文字练习
            </Button>
            {scenario.modalitySupport.voice ? (
              <>
                <Button
                  variant="secondary"
                  className="w-full"
                  disabled={planBlocked}
                  onClick={() => onStart(scenario.scenarioStableKey, scenario.releaseId, "voice", controlledOptions, textPlan?.planId)}
                >
                  开始语音练习
                </Button>
                <p className="text-help text-ink-soft">
                  每轮单独录音，转写后由你核对再发送。
                  {asrRequiresEgress == null
                    ? "请先在账号页确认录音的处理方式。"
                    : asrRequiresEgress
                      ? "录音会发送到已配置的外部语音识别服务，原音按留存设置清除。"
                      : voice?.active_asr_mode === "mock"
                        ? "当前为模拟转写。"
                        : voice?.local_asr_ready
                          ? "录音在本机转写。"
                          : "录音在本机转写，首次使用可能需要联网下载模型。"}
                </p>
              </>
            ) : (
              <>
                <Button variant="secondary" className="w-full" disabled>
                  暂不支持语音练习
                </Button>
                <p className="text-help text-ink-soft">
                  本任务只支持文字作答，无需麦克风。
                </p>
              </>
            )}
          </div>
          <p className="mt-4 break-all text-micro text-ink-soft">任务版本 {scenario.releaseId}</p>
        </Card>

        <Notice variant="info" title="练习授权">
          开始前需确认“训练告知”和“文本外发同意”。如未授权，系统会提示你逐项确认。
          {scenario.modalitySupport.voice && asrRequiresEgress ? "外部转写还需要你同意发送录音。" : null}
          <span className="cs-numeric">告知版本 {NOTICE_VERSION}</span>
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
          subtitle="先了解对话背景，再选择文字或语音练习。"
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
        <Notice variant="warning" title="任务链接不完整" className="mb-6">
          请返回任务库，重新选择想练习的情境。
        </Notice>
      )}
      <ScenarioBody
        scenarioId={scenarioId}
        onStart={(id, releaseId, modality, controlled, textPlanId) => {
          // 会话真正创建在练习页（session=new）；这里只做导航，
          // 「已创建练习会话，进入第 N 阶段」由练习页在拿到 SessionDetail 后播报，
          // 避免创建失败（如 403 CONSENT_REQUIRED）时先播了一句没发生的成功。
          const search = new URLSearchParams({
            session: "new",
            scenario: id,
            release: releaseId,
            modality,
          });
          if (textPlanId) search.set("textPlan", textPlanId);
          if (controlled?.controlledMode) {
            search.set("controlled", "1");
            search.set("arm", controlled.studyArm);
            search.set("timepoint", controlled.timepoint);
            if (controlled.formId) search.set("form", controlled.formId);
          }
          router.push(`/practice?${search.toString()}`);
        }}
      />
    </>
  );
}
