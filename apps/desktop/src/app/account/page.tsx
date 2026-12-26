"use client";

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { announce } from "@/lib/announcer";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { desktopBaseUrl, usesDesktopProfile, useSettings, type ThemePreference } from "@/lib/settings";
import { isTauriShell } from "@/lib/desktop";
import { checkDesktopService, subscribeRuntimeInfo, type CareerSimRuntime, type DesktopStatus } from "@/lib/runtime-info";
import { api, ApiError } from "@/api/client";
import { auth } from "@/stores/auth";
import { errorGuidance } from "@/utils/errors";
import { NOTICE_VERSION } from "@/constants";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { ByokSettings } from "@/components/domain/ByokSettings";
import { ChatGPTSettings } from "./ChatGPTSettings";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dialog } from "@/components/ui/Dialog";
import { Input, Select } from "@/components/ui/Field";
import { Switch } from "@/components/ui/Choice";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { LoadingBlock } from "@/components/ui/LoadingBlock";
import { Notice } from "@/components/ui/Notice";
import { StatusBanner } from "@/components/ui/StatusBanner";
import type { ConsentPurpose } from "@/types/models";

const THEME_OPTIONS: Array<{ value: ThemePreference; label: string }> = [
  { value: "system", label: "跟随系统" },
  { value: "light", label: "浅色" },
  { value: "dark", label: "深色" },
];

const CONSENT_LABEL: Record<ConsentPurpose, string> = {
  training_notice: "训练告知",
  text_egress: "文本外发",
  voice_asr_egress: "语音识别外发",
  research_participation: "研究样本导出",
};

const CONSENT_HELP: Record<ConsentPurpose, string> = {
  training_notice: "用于评分练习的作答处理与评审；拒绝后无法开始正式评分练习。",
  text_egress: "文字作答按任务需要发送给已批准的模型；拒绝后不影响查看既有报告。",
  voice_asr_egress:
    "录音会发送给已批准的语音识别服务生成可检查的转写草稿；拒绝或撤回后停止后续语音外发，不影响文字通道。",
  research_participation: "脱敏样本用于研究导出；拒绝不阻碍练习与报告。",
};

/** live 模式基址校验：空 = 同源相对；否则必须是 http(s) 且带路径。 */
function normalizeBaseUrl(raw: string): { ok: true; value: string } | { ok: false; issue: string } {
  const value = raw.trim();
  if (value.length === 0) return { ok: true, value: "" };
  if (usesDesktopProfile()) {
    const prefix = desktopBaseUrl(value);
    return prefix === null
      ? { ok: false, issue: "桌面档案只接受当前本机服务的 /api/v1 地址。" }
      : { ok: true, value: prefix };
  }
  if (!/^https?:\/\//i.test(value)) {
    return { ok: false, issue: "需要以 http:// 或 https:// 开头" };
  }
  try {
    const url = new URL(value);
    if (!url.pathname || url.pathname === "/") {
      return { ok: false, issue: "请带上 API 前缀，例如 /api/v1" };
    }
    return { ok: true, value };
  } catch {
    return { ok: false, issue: "不是合法的 URL" };
  }
}

const SERVICE_LABEL = {
  ready: "本地服务和数据库可用",
  database: "本地服务已响应，数据库暂不可用",
  unavailable: "本地服务未响应，请检查日志或重启应用",
  unknown: "无法确认当前服务，请检查是否打开了其他版本",
};

function ModelConnections({ accountId, guest, onAsrChange }: {
  accountId: string; guest: boolean; onAsrChange: () => void;
}) {
  const [planEnabled, setPlanEnabled] = useState<boolean | null>(null);
  return (
    <div className="space-y-section">
      <ChatGPTSettings accountId={accountId} guest={guest} onPlanChange={setPlanEnabled} />
      <ByokSettings guest={guest} onAsrChange={onAsrChange} planEnabled={planEnabled} />
    </div>
  );
}

export default function AccountPage(): React.JSX.Element {
  const router = useRouter();
  const { theme, mode, apiBaseUrl, setTheme, setMode, setApiBaseUrl, profileSaveFailed } = useSettings();
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<unknown>(null);
  const [baseUrlDraft, setBaseUrlDraft] = useState(apiBaseUrl);
  const [baseUrlIssue, setBaseUrlIssue] = useState<string | undefined>(undefined);
  const [consentBusy, setConsentBusy] = useState<ConsentPurpose | null>(null);
  const [runtime, setRuntime] = useState<CareerSimRuntime | null>(null);
  const [health, setHealth] = useState<{ runtime: CareerSimRuntime; status: DesktopStatus } | null>(null);
  const { data, loading, error, reload } = useAsyncResource(() => api.me(), []);
  const capsResource = useAsyncResource(
    () => api.modelConnectionCapabilities().catch(() => null),
    ["capabilities", mode, apiBaseUrl],
  );
  const voiceCaps = capsResource.loading ? null : capsResource.data?.voice_capabilities ?? null;
  const asrRequiresEgress = voiceCaps?.asr_requires_egress_consent === true;

  useEffect(() => {
    if (data?.id && typeof window !== "undefined" && window.location.hash === "#model-connections") {
      document.getElementById("model-connections")?.scrollIntoView({ block: "start" });
    }
  }, [data?.id]);

  // 本地服务信息：桌面壳注入的 runtime.json（可能晚于挂载，故订阅事件）
  useEffect(() => subscribeRuntimeInfo(setRuntime), []);
  useEffect(() => {
    if (!runtime || !isTauriShell()) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh(info: CareerSimRuntime) {
      const status = await checkDesktopService(info);
      if (!active) return;
      setHealth({ runtime: info, status });
      timer = setTimeout(() => refresh(info), 15000);
    }
    void refresh(runtime);
    return () => { active = false; clearTimeout(timer); };
  }, [runtime]);

  async function onLogout(): Promise<void> {
    await auth.logout();
    announce("已退出登录");
    router.push("/welcome");
  }

  async function onConfirmDelete(): Promise<void> {
    setDeleting(true);
    setDeleteError(null);
    try {
      await auth.deleteAccount();
      announce("删除请求已受理，账号数据将在 24 小时内清除");
      setDeleteOpen(false);
      router.push("/welcome");
    } catch (cause) {
      setDeleteError(cause);
    } finally {
      setDeleting(false);
    }
  }

  async function onToggleConsent(purpose: ConsentPurpose, granted: boolean): Promise<void> {
    setConsentBusy(purpose);
    try {
      await auth.setConsent(purpose, granted);
      announce(granted ? `已授予「${CONSENT_LABEL[purpose]}」` : `已撤回「${CONSENT_LABEL[purpose]}」`);
      reload();
    } catch (cause) {
      announce(
        cause instanceof ApiError
          ? `${cause.message}${errorGuidance(cause.code)}`
          : "授权更新失败，请稍后重试",
      );
    } finally {
      setConsentBusy(null);
    }
  }

  return (
    <AppShell
      header={
        <PageHeader
          title="账号与模式"
          subtitle="身份、同意、数据模式与删除都在这一页"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "账号与模式" }]}
          actions={
            <Button variant="ghost" size="sm" onClick={() => void onLogout()}>
              退出登录
            </Button>
          }
        />
      }
    >
      <div className="mx-auto max-w-content space-y-section">
        {loading ? (
          <LoadingBlock cards={1} label="正在读取账号信息" />
        ) : error ? (
          <ErrorAlert title="账号信息加载失败" onRetry={reload}>
            {error instanceof ApiError
              ? `${error.message}${errorGuidance(error.code)}`
              : "请重试；若持续失败，请保留页面信息联系平台管理员。"}
          </ErrorAlert>
        ) : data ? (
          <Card title="当前身份">
            <dl className="grid gap-5 sm:grid-cols-3">
              <div>
                <dt className="text-help text-ink-soft">账号名</dt>
                <dd className="m-0 text-body text-ink">{data.handle}</dd>
              </div>
              <div>
                <dt className="text-help text-ink-soft">主体类型</dt>
                <dd className="m-0">
                  <Badge variant={data.kind === "guest" ? "neutral" : "primary"}>
                    {data.kind === "guest" ? "访客" : "账号"}
                  </Badge>
                </dd>
              </div>
              <div>
                <dt className="text-help text-ink-soft">档案留存</dt>
                <dd className="cs-numeric m-0 text-left text-body text-ink">
                  {data.retention.profileDays} 天 / 访客 {data.retention.guestHours} 小时
                </dd>
              </div>
            </dl>
          </Card>
        ) : null}

        <Card
          title="模式设置"
          subtitle={usesDesktopProfile()
            ? "主题、数据模式和自动朗读保存在当前桌面档案中，切换端口后仍会保留。"
            : "设置保存在当前浏览器的本地存储中。"}
        >
          {profileSaveFailed ? (
            <Notice variant="warning" className="mb-4">
              当前设置已生效，但未能保存到桌面档案。请检查数据目录的写入权限后再试。
            </Notice>
          ) : null}
          <div className="grid gap-6 sm:grid-cols-2">
            <Select
              label="主题"
              value={theme}
              onChange={(event) => setTheme(event.target.value as ThemePreference)}
              options={THEME_OPTIONS}
              help="切换时不做整页过渡动画，只让背景与文字走 120ms 过渡，避免闪白。"
            />
            <div>
              <p className="mb-1.5 text-help font-medium text-ink-soft">数据模式</p>
              <Switch
                label="使用本机服务数据"
                checked={mode === "live"}
                onChange={(checked: boolean) => {
                  setMode(checked ? "live" : "mock");
                  announce(
                    checked
                      ? "已切换到本机服务数据，请求将发往同源 /api/v1"
                      : "已切换到本地模拟数据",
                  );
                }}
                onText="本机服务"
                offText="本地模拟"
              />
              <p className="mt-1.5 text-help text-ink-soft">
                {isTauriShell()
                  ? "检测到 Tauri 桌面壳，默认使用本机服务（同源相对路径）。"
                  : "浏览器开发环境默认使用本地模拟数据，不等后端。"}
              </p>
            </div>
          </div>

          {mode === "live" ? (
            <div className="mt-6">
              <Input
                label="API 基址（live 模式）"
                value={baseUrlDraft}
                onChange={(event) => {
                  setBaseUrlDraft(event.target.value);
                  setBaseUrlIssue(undefined);
                }}
                onBlur={() => {
                  const result = normalizeBaseUrl(baseUrlDraft);
                  if (result.ok) {
                    setApiBaseUrl(result.value);
                    setBaseUrlDraft(result.value);
                    setBaseUrlIssue(undefined);
                  } else {
                    setBaseUrlIssue(result.issue);
                  }
                }}
                placeholder="/api/v1"
                error={baseUrlIssue}
                help={
                  apiBaseUrl
                    ? `当前生效：${apiBaseUrl}`
                    : usesDesktopProfile()
                      ? "留空或填写 /api/v1，自动跟随本机服务端口。"
                      : "留空使用同源路径。开发代理或直连可填 http://127.0.0.1:8000/api/v1。"
                }
              />
              <p className="mt-2 text-help text-ink-soft">
                切换数据模式或基址后立即生效，并写入本机设置；下次启动仍按此配置连接。
              </p>
            </div>
          ) : null}

          <div className="mt-6">
            <StatusBanner
              state={mode === "live" ? "connected" : "mock"}
              endpoint={mode === "live" ? apiBaseUrl || "/api/v1" : undefined}
            />
          </div>
        </Card>

        <div id="model-connections" className="scroll-mt-6 space-y-section">
          {data ? (
            <ModelConnections key={`${data.id}:${mode}:${apiBaseUrl}`} accountId={data.id}
              guest={data.kind !== "account"} onAsrChange={capsResource.reload} />
          ) : null}
        </div>

        {isTauriShell() ? (
          <Card
            title="本地服务信息"
            subtitle="每 15 秒检查一次本次启动的本地服务和数据库"
          >
            {runtime ? (
              <dl className="grid gap-5 sm:grid-cols-3">
                <div className="sm:col-span-3">
                  <dt className="sr-only">当前状态</dt>
                  <dd role="status" className="m-0">
                    {health?.runtime === runtime ? (
                      <Badge variant={health.status === "ready" ? "success" : "warning"}>
                        {SERVICE_LABEL[health.status]}
                      </Badge>
                    ) : "正在检查本地服务…"}
                  </dd>
                </div>
                <div>
                  <dt className="text-help text-ink-soft">服务端口</dt>
                  <dd className="cs-numeric m-0 text-left text-body text-ink">
                    127.0.0.1:{runtime.port}
                  </dd>
                </div>
                <div>
                  <dt className="text-help text-ink-soft">数据库端口</dt>
                  <dd className="cs-numeric m-0 text-left text-body text-ink">
                    127.0.0.1:{runtime.pgPort}
                  </dd>
                </div>
                <div>
                  <dt className="text-help text-ink-soft">平台版本</dt>
                  <dd className="cs-numeric m-0 text-left text-body text-ink">{runtime.version}</dd>
                </div>
                <div className="sm:col-span-3">
                  <dt className="text-help text-ink-soft">日志目录</dt>
                  <dd className="m-0 font-mono text-help text-ink">
                    {runtime.logPath || "—"}
                  </dd>
                </div>
                {runtime.resolvedDataDir ? (
                  <div className="sm:col-span-3">
                    <dt className="text-help text-ink-soft">数据目录</dt>
                    <dd className="m-0 font-mono text-help break-all text-ink">
                      {runtime.resolvedDataDir}
                    </dd>
                  </div>
                ) : null}
              </dl>
            ) : (
              <p className="text-body text-ink-soft">
                正在读取本地服务信息…若长时间没有出现，请从日志目录查看后端启动情况。
              </p>
            )}
            {runtime?.dataDirFallback ? (
              <Notice
                variant="info"
                title="数据目录已自动回退至纯 ASCII 路径"
                className="mt-4"
              >
                <p className="m-0">
                  检测到当前 Windows 用户目录包含非 ASCII 字符，内嵌 PostgreSQL 需要纯 ASCII 路径，已自动回退并隔离数据目录：
                </p>
                {runtime.resolvedDataDir ? (
                  <p className="mt-1 mb-0 font-mono break-all">
                    当前数据目录：{runtime.resolvedDataDir}
                  </p>
                ) : null}
                {runtime.originalLocalAppData ? (
                  <p className="mt-1 mb-0 font-mono break-all">
                    原始 LOCALAPPDATA：{runtime.originalLocalAppData}
                  </p>
                ) : null}
              </Notice>
            ) : null}
            {runtime?.firstRun ? (
              <Notice variant="info" title="首次运行" className="mt-4">
                首次启动会初始化本地数据库，可能需要多等一会儿；此后启动会直接复用。
              </Notice>
            ) : null}
          </Card>
        ) : null}

        {data ? (
          <Card title="授权与留存" subtitle={`告知版本 ${NOTICE_VERSION}；可随时授予或撤回`}>
            {voiceCaps ? (
              <div className="mb-4 flex flex-wrap items-center gap-2 rounded-md border border-line bg-sunken px-3 py-2 text-help text-ink-soft">
                <Badge variant={voiceCaps.local_asr_ready ? "success" : "warning"}>
                  {voiceCaps.local_asr_ready ? "本机离线识别就绪" : "本机离线识别未就绪"}
                </Badge>
                <Badge variant={voiceCaps.local_tts_available ? "success" : "neutral"}>
                  {voiceCaps.local_tts_available ? "本机语音播报可用" : "本机语音播报不可用"}
                </Badge>
                <span>
                  {asrRequiresEgress
                    ? "当前使用外部语音识别（BYOK/HTTP），语音作答需授予「语音识别外发」。"
                    : voiceCaps.local_asr_ready
                      ? "语音识别在本机完成，录音无需外发。"
                      : "本机识别尚未就绪。首次转写需要联网下载模型，下载失败后可重试或改用文字练习。"}
                </span>
              </div>
            ) : (
              <p className="mb-4 text-help text-ink-soft">
                {capsResource.loading ? "正在确认语音服务…" : "暂时无法确认语音处理方式，请刷新后再使用语音。"}
              </p>
            )}
            <dl className="space-y-4">
              {data.consents.map((consent) => (
                <div
                  key={consent.purpose}
                  className="flex flex-wrap items-center justify-between gap-3 border-b border-line pb-4 last:border-0 last:pb-0"
                >
                  <div className="min-w-0">
                    <dt className="flex flex-wrap items-center gap-2 text-ink">
                      <span>{CONSENT_LABEL[consent.purpose]}</span>
                      {consent.purpose === "voice_asr_egress" && voiceCaps && !asrRequiresEgress ? (
                        <Badge variant="info">本机免外发</Badge>
                      ) : null}
                    </dt>
                    <dd className="m-0 text-help text-ink-soft">
                      {consent.purpose === "voice_asr_egress" && voiceCaps && !asrRequiresEgress
                        ? "当前使用本机离线语音识别（免外发授权）；仅在配置外部 BYOK 语音识别服务时需要此授权。"
                        : CONSENT_HELP[consent.purpose]}
                      {consent.grantedAt ? (
                        <>
                          {" · 授予于 "}
                          <span className="cs-numeric">{consent.grantedAt}</span>
                        </>
                      ) : null}
                      {consent.revokedAt ? (
                        <>
                          {" · 撤回于 "}
                          <span className="cs-numeric">{consent.revokedAt}</span>
                        </>
                      ) : null}
                    </dd>
                  </div>
                  <div className="flex items-center gap-3">
                    <Badge variant={consent.granted ? "success" : "neutral"}>
                      {consent.granted ? "已授权" : "未授权"}
                    </Badge>
                    <Switch
                      label={`${CONSENT_LABEL[consent.purpose]}授权`}
                      checked={consent.granted}
                      disabled={consentBusy !== null}
                      onChange={(checked: boolean) => void onToggleConsent(consent.purpose, checked)}
                      onText="已授予"
                      offText="未授予"
                    />
                  </div>
                </div>
              ))}
            </dl>
            <p className="mt-5 text-help text-ink-soft">
              拒绝研究不阻碍练习；未配置外部语音识别时，本机离线语音识别无需「语音识别外发」授权；
              撤回训练 / 外发授权会停止后续相应处理，可继续读取与删除自己的既有记录。
            </p>
          </Card>
        ) : null}

        <Card title="删除账号" subtitle="异步删除，202 后立即从普通接口隐藏">
          <p className="text-body text-ink-soft">
            删除会撤销令牌、取消未发布作业，并清除数据库中的练习内容与研究侧可识别派生；
            你已经下载到本机的文件不在追回范围内。
          </p>
          <div className="mt-5 flex flex-wrap items-center gap-3">
            <Button variant="danger" onClick={() => setDeleteOpen(true)}>
              删除账号
            </Button>
            <Button variant="ghost" onClick={() => void onLogout()}>
              退出登录
            </Button>
          </div>
        </Card>
      </div>

      <Dialog
        open={deleteOpen}
        onClose={() => {
          setDeleteOpen(false);
          setDeleteError(null);
        }}
        title="删除账号？"
        variant="danger"
        initialFocusSelector='button[data-autofocus="cancel"]'
        footer={
          <>
            <Button
              variant="ghost"
              data-autofocus="cancel"
              onClick={() => {
                setDeleteOpen(false);
                setDeleteError(null);
              }}
            >
              取消
            </Button>
            <Button variant="danger" loading={deleting} loadingLabel="删除中" onClick={() => void onConfirmDelete()}>
              确认删除
            </Button>
          </>
        }
      >
        <Notice variant="danger" title="这个操作不可撤销" className="mb-4">
          删除后无法恢复账号、练习历史与已生成报告。请先导出需要的脱敏副本。
        </Notice>
        <p>删除会同时退出当前会话，并把练习记录从普通接口隐藏。</p>
        {deleteError ? (
          <ErrorAlert className="mt-4" title="删除失败">
            {deleteError instanceof ApiError
              ? `${deleteError.message}${errorGuidance(deleteError.code)}`
              : "请稍后重试。"}
          </ErrorAlert>
        ) : null}
        <p className="mt-2 text-help text-ink-faint">
          默认焦点放在「取消」上——破坏性确认需要你多按一次 Tab 才能到达确认按钮。
        </p>
        <p className="mt-2 text-help text-ink-soft">
          当前告知版本 <span className="cs-numeric">{NOTICE_VERSION}</span>。
        </p>
      </Dialog>
    </AppShell>
  );
}
