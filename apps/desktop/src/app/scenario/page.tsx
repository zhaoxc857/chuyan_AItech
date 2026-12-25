"use client";

import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { api, ApiError } from "@/api/client";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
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

function suggestedFormForScenario(stableKey: string): StudyFormId | "" {
  const key = stableKey.toLowerCase();
  if (key === "i01" || key === "c01") return "form_a";
  if (key === "i02" || key === "p01") return "form_b";
  return "";
}

/** 输入方式文案（契约 modalitySupport）。 */
function modalityText(detail: ScenarioDetail): string {
  if (detail.modalitySupport.text && detail.modalitySupport.voice) return "文字 / 语音";
  if (detail.modalitySupport.text) return "文字";
  return "语音";
}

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
  const effectiveFormId = formOverride !== null ? formOverride : suggestedFormForScenario(scenario.scenarioStableKey);
  const controlledOptions: ControlledStartOptions | undefined = controlledMode
    ? { controlledMode: true, studyArm, timepoint, formId: effectiveFormId || null }
    : undefined;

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
            {controlledMode
              ? "受控施测期间不展示内部评审细则、作答提示与参考答案；评分参考只会在报告里按你的原话逐条呈现。"
              : "本页不展示隐藏判据与标准答案；评分参考只会在报告里按你的原话逐条呈现。"}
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
                {asrRequiresEgress == null
                  ? "语音服务状态尚未确认。使用语音前请先在账号页核实识别方式及授权。"
                  : asrRequiresEgress
                  ? "文字练习会按配置使用本机服务或自备模型服务。当前已配置外部语音识别服务，语音模式会在录音上传转写时外发至语音识别服务，原音按策略清除。"
                  : "文字练习会按配置使用本机服务或自备模型服务。首次转写可能需要联网下载模型。语音练习默认使用内置离线语音识别与语音播报，录音仅在本机处理，不外发第三方；仅当配置外部语音识别（BYOK ASR）时才需额外外发授权。"}
              </dd>
            </div>
          </dl>
          <div className="mt-6 rounded-lg border border-line bg-sunken p-4">
            <h3 className="text-body font-semibold text-ink">受控施测设置</h3>
            <div className="mt-3">
              <Switch
                label="受控施测模式"
                checked={controlledMode}
                onChange={setControlledMode}
                onText="已开启受控施测（隐藏作答提示）"
                offText="常规练习模式"
              />
            </div>
            {controlledMode ? (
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
              </div>
            ) : null}
          </div>
          <div className="mt-6 space-y-3">
            <Button
              variant="primary"
              className="w-full"
              onClick={() => onStart(scenario.scenarioStableKey, scenario.releaseId, "text", controlledOptions)}
            >
              开始文字练习
            </Button>
            {scenario.modalitySupport.voice ? (
              <>
                <Button
                  variant="secondary"
                  className="w-full"
                  onClick={() => onStart(scenario.scenarioStableKey, scenario.releaseId, "voice", controlledOptions)}
                >
                  开始语音练习
                </Button>
                <p className="text-help text-ink-soft">
                  语音练习会在按轮录音并转写后由你确认文本，不请求持续后台监听。
                </p>
              </>
            ) : (
              <>
                <Button variant="secondary" className="w-full" disabled>
                  暂不支持语音练习
                </Button>
                <p className="text-help text-ink-soft">
                  当前任务仅开放文字练习，不会请求麦克风权限。
                </p>
              </>
            )}
          </div>
        </Card>

        <Notice variant="info" title="开始前需要授权同意">
          {asrRequiresEgress == null
            ? "语音识别授权要求待确认。告知版本 "
            : asrRequiresEgress
            ? "「训练告知」与「文本外发」（外部语音识别模式另需「语音识别外发」），告知版本 "
            : "「训练告知」与「文本外发」（内置离线语音识别免外发授权），告知版本 "}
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
        onStart={(id, releaseId, modality, controlled) => {
          // 会话真正创建在练习页（session=new）；这里只做导航，
          // 「已创建练习会话，进入第 N 阶段」由练习页在拿到 SessionDetail 后播报，
          // 避免创建失败（如 403 CONSENT_REQUIRED）时先播了一句没发生的成功。
          const search = new URLSearchParams({
            session: "new",
            scenario: id,
            release: releaseId,
            modality,
          });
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
