"use client";

import Image from "next/image";
import { useEffect, useRef, useState } from "react";
import { api, ApiError, canManageModelConnection, type ChatGPTConnection, type ChatGPTConnectionTestRequest } from "@/api/client";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dialog } from "@/components/ui/Dialog";
import { Select } from "@/components/ui/Field";
import { Notice } from "@/components/ui/Notice";
import type { ModelConnectionTestResult } from "@/types/models";
import logo from "./chatgpt-logo-white.svg";

type Action = "login" | "cancel" | "refresh" | "logout" | "enable" | "disable" | "usage" | "test";
type TestTarget = Omit<ChatGPTConnectionTestRequest, "confirmCost">;
const ADD_ACCOUNT = "__new__";

function requestProblem(cause: unknown): string {
  if (cause instanceof ApiError) {
    if (cause.status === 404) return "当前本机服务尚不支持连接 ChatGPT，请更新应用后重试。";
    if (cause.status === 401 || cause.status === 403) return "请登录本机正式账号，确认仍在使用默认本机服务。";
    if (cause.status === 429) return cause.message || "已达使用限制，请查看 ChatGPT 用量或稍后重试。";
    if (cause.message) return cause.message;
  }
  return "未能确认 ChatGPT 连接状态，请重新读取。";
}

/** 只记住此本机账号是否已看过首次启用提示，不保存 ChatGPT 身份和凭据。 */
function firstActivation(accountId: string): boolean {
  const key = `cs.chatgpt.usage-notice.${accountId}`;
  try {
    if (localStorage.getItem(key)) return false;
    localStorage.setItem(key, "1");
  } catch {
    // 本地偏好存储不可用不应阻碍连接。
  }
  return true;
}

interface PlanProps {
  accountId: string;
  onPlanChange?: (enabled: boolean | null) => void;
}

export function ChatGPTSettings({ guest, accountId, onPlanChange }: PlanProps & { guest: boolean }): React.JSX.Element {
  return (
    <Card title="连接 ChatGPT" subtitle="在这台电脑上使用你个人 ChatGPT 套餐的可用额度，无需填写 API Key。">
      {guest || !canManageModelConnection() ? (
        <p className="mt-3 text-body text-ink-soft">
          {guest
            ? "访客无法连接个人套餐。请先登录本应用的正式账号，再到这里连接 ChatGPT。"
            : "请打开桌面应用，使用默认的同源本机服务并登录正式账号。模拟模式和远程服务无法连接个人套餐。"}
        </p>
      ) : (
        <PlanControls key={accountId} accountId={accountId} onPlanChange={onPlanChange} />
      )}
    </Card>
  );
}

function PlanControls({ accountId, onPlanChange }: PlanProps): React.JSX.Element {
  const [status, setStatus] = useState<ChatGPTConnection | null>(null);
  const [busy, setBusy] = useState<Action | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [registration, setRegistration] = useState<string | null>(null);
  const [model, setModel] = useState<string | null>(null);
  const [welcome, setWelcome] = useState(false);
  const [confirming, setConfirming] = useState<TestTarget | null>(null);
  const [testResult, setTestResult] = useState<ModelConnectionTestResult | null>(null);
  const requestId = useRef(0);
  const locked = useRef(false);

  useEffect(() => () => { requestId.current += 1; }, []);

  // 登录在系统浏览器完成。轮询仅查询本地状态，禁止自动登录、启用或重复请求授权。
  useEffect(() => {
    if (busy || problem || (status && !status.pending)) return;
    const id = ++requestId.current;
    const controller = new AbortController();
    const timer = setTimeout(async () => {
      try {
        const result = await api.chatgptStatus(controller.signal);
        if (!controller.signal.aborted && requestId.current === id) setStatus(result);
      } catch (cause) {
        if (!controller.signal.aborted && requestId.current === id) setProblem(requestProblem(cause));
      }
    }, status ? 1800 : 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [status, busy, problem]);

  const saved = status?.registrations ?? [];
  const chosen = registration ?? status?.activeRegistrationId ?? saved[0]?.id;
  const changingAccount = Boolean(status?.connected && chosen && chosen !== status.activeRegistrationId);
  const models = status?.models ?? [];
  const selected = model ?? status?.modelId ?? models[0]?.id;
  const validModel = models.some((item) => item.id === selected);
  const permitted = Boolean(status?.connected && status.sharing);
  const usingPlan = permitted && status?.enabled === true;
  const enabled = problem || busy || status?.pending || !status?.available ? null : status.enabled;
  useEffect(() => { onPlanChange?.(enabled); }, [enabled, onPlanChange]);
  const testTarget = usingPlan && validModel && !changingAccount && !status?.pending
    && selected && selected === status?.modelId && status.connectionId && status.activeRegistrationId
    ? { registrationId: status.activeRegistrationId, connectionId: status.connectionId, modelId: selected }
    : null;

  async function run(action: Action): Promise<void> {
    if (locked.current || !status) return;
    if (action === "enable" && (!permitted || !validModel || !selected)) return;
    locked.current = true;
    const id = ++requestId.current;
    setBusy(action);
    setProblem(null);
    setTestResult(null);
    try {
      if (action === "test") {
        setConfirming(null);
        if (!testTarget || !confirming || confirming.registrationId !== testTarget.registrationId
          || confirming.connectionId !== testTarget.connectionId || confirming.modelId !== testTarget.modelId) {
          setProblem("账号或模型已变更，请重新确认要测试的连接。");
          return;
        }
        const result = await api.chatgptTest({ ...confirming, confirmCost: true });
        if (id !== requestId.current) return;
        if (result.status === "superseded" || result.modelId !== confirming.modelId) {
          setProblem("账号、授权或模型已变更，请重新读取状态后再测试。");
        } else {
          setTestResult(result);
        }
        return;
      }
      const commands = {
        login: () => api.chatgptLogin(chosen === ADD_ACCOUNT ? { newAccount: true } : chosen ? { registrationId: chosen } : undefined),
        cancel: api.chatgptCancel,
        refresh: api.chatgptRefresh,
        logout: api.chatgptLogout,
        enable: () => api.chatgptConfigure({ modelId: selected ?? "", enabled: true }),
        disable: () => api.chatgptConfigure({ modelId: status.modelId ?? "", enabled: false }),
        usage: api.chatgptUsage,
      };
      const next = await commands[action]();
      if (id !== requestId.current) return;
      setStatus(next);
      if (action !== "usage") {
        setRegistration(null);
        setModel(null);
      }
      if (action === "enable" && next.connected && next.sharing && next.enabled && firstActivation(accountId)) {
        setWelcome(true);
      }
    } catch (cause) {
      if (id === requestId.current) setProblem(requestProblem(cause));
    } finally {
      if (id === requestId.current) {
        locked.current = false;
        setBusy(null);
      }
    }
  }

  const message = problem || status?.error;
  const limit = testResult?.status === "rate_limited" || Boolean(message && /额度|用量|使用限制|quota|usage.limit/i.test(message));
  const blocked = busy !== null || Boolean(status?.pending);

  return (
    <div className="mt-4 space-y-4">
      {message ? (
        <Notice variant="warning" assertive title="ChatGPT 连接提示">
          <p className="break-words">{message}</p>
          {problem ? (
            <Button size="sm" className="mt-2" disabled={busy !== null} onClick={() => {
              setProblem(null);
              setStatus(null);
              setRegistration(null);
              setModel(null);
            }}>重新读取状态</Button>
          ) : null}
        </Notice>
      ) : null}
      {!status ? (
        problem ? null : <p role="status" className="text-help text-ink-soft">正在读取本机连接状态…</p>
      ) : !status.available ? (
        <p className="text-help text-ink-soft">{status.error ? "无法读取已保存的授权，请使用原 Windows 账号重新打开桌面端。" : "当前环境暂不支持 ChatGPT 套餐。你也可以设置其他模型连接。"}</p>
      ) : (
        <>
          <div role="status" className="flex flex-wrap items-center gap-2">
            <Badge variant={status.connected ? "success" : "neutral"}>
              {status.connected ? "已登录 ChatGPT" : "未登录 ChatGPT"}
            </Badge>
            <Badge variant={permitted ? "success" : "neutral"}>{permitted ? "已获套餐授权" : "未获套餐授权"}</Badge>
            <Badge variant={usingPlan ? "accent" : "neutral"}>{usingPlan ? "正在使用 ChatGPT 套餐" : "未启用"}</Badge>
            {status.connected && status.email ? <span className="break-all text-help text-ink-soft">{status.email}</span> : null}
          </div>

          {status.pending ? (
            <div className="flex flex-wrap items-center gap-3">
              <p role="status" className="text-body text-ink">请在系统浏览器完成登录和授权。返回后会自动更新状态。</p>
              <Button disabled={busy !== null} loading={busy === "cancel"} onClick={() => void run("cancel")}>取消登录</Button>
            </div>
          ) : (
            <>
              {saved.length ? (
                <Select
                  id="chatgpt-registration"
                  label="ChatGPT 账号"
                  disabled={blocked}
                  value={chosen}
                  onChange={(e) => { setRegistration(e.target.value); setTestResult(null); }}
                  options={[
                    ...saved.map((entry) => ({
                      value: entry.id,
                      label: `${entry.email || "ChatGPT 账号"} · ${entry.id.slice(-8)}${entry.id === status.activeRegistrationId && status.connected ? "（当前）" : ""}`,
                    })),
                    { value: ADD_ACCOUNT, label: "添加其他账号" },
                  ]}
                />
              ) : null}
              {!status.connected || !permitted || changingAccount ? (
                <div className="space-y-3">
                  <p className="text-help text-ink-soft">
                    {changingAccount
                      ? "登录成功后才会切换账号。切换后，请重新确认是否启用套餐。"
                      : status.connected && !permitted
                        ? "已登录，但尚未允许本应用使用套餐。请重新授权，再刷新模型列表。"
                        : "登录会打开 OpenAI 官方页面。本应用不会索取或保存 ChatGPT 密码。"}
                    套餐能否使用及剩余额度以 ChatGPT 授权和用量设置为准。
                  </p>
                  {/* OpenAI 官方按钮图标，随应用打包以免展示登录入口时加载外部资源。 */}
                  <button
                    type="button"
                    className="inline-flex min-h-11 max-w-full items-center justify-center gap-2 rounded-full bg-black px-5 py-2 text-[15px] font-medium text-white disabled:opacity-60"
                    disabled={blocked}
                    aria-busy={busy === "login"}
                    onClick={() => void run("login")}
                  >
                    <Image src={logo} alt="" width={21} height={21} unoptimized />
                    Continue with ChatGPT
                  </button>
                </div>
              ) : null}
            </>
          )}

          {status.connected && !changingAccount ? (
            <div className="space-y-3 border-t border-line pt-4">
              {permitted && models.length ? (
                <Select
                  id="chatgpt-model"
                  label="对话与评审模型"
                  disabled={blocked}
                  value={validModel ? selected : ""}
                  options={[
                    ...(!validModel ? [{ value: "", label: "请选择可用模型" }] : []),
                    ...models.map((item) => ({ value: item.id, label: item.name || item.id })),
                  ]}
                  onChange={(event) => { setModel(event.target.value); setTestResult(null); }}
                />
              ) : permitted ? (
                <p className="text-help text-ink-soft">已获套餐授权，但尚未找到可用模型。请先刷新列表，仍为空时请检查账号和工作区权限。</p>
              ) : null}
              {testTarget ? (
                <div className="space-y-3 rounded-xl border border-line p-3">
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <p className="break-all text-body font-medium text-ink">当前模型 · {testTarget.modelId}</p>
                      <p className="mt-1 text-help text-ink-soft" role="status">
                        {busy === "test" ? "已发送一次测试请求，正在等待模型回复…"
                          : testResult ? "测试结果只适用于当前账号和模型。"
                            : "尚未验证模型能否回复。测试会使用套餐额度，确认后才会发送。"}
                      </p>
                    </div>
                    <Button variant="secondary" disabled={blocked} loading={busy === "test"}
                      onClick={() => setConfirming(testTarget)}>测试连接</Button>
                  </div>
                  {testResult ? (
                    <Notice variant={testResult.status === "connected" ? "success" : testResult.status === "testing" ? "info" : "warning"}
                      title={testResult.status === "connected" ? "连接测试通过" : testResult.status === "testing" ? "测试已受理" : "连接测试未通过"}>
                      {testResult.message}
                      {testResult.status === "connected" && testResult.latencyMs != null
                        ? <span> 本次请求耗时 {testResult.latencyMs} 毫秒。</span> : null}
                    </Notice>
                  ) : null}
                </div>
              ) : permitted && models.length > 0 && !status.pending ? (
                <p className="text-help text-ink-soft">
                  {!usingPlan ? "启用套餐后，可单独确认测试所选模型。"
                    : selected !== status.modelId ? "先应用模型更改，再测试新模型。"
                      : "当前连接信息不完整，请重新登录 ChatGPT 后再测试。"}
                </p>
              ) : null}
              <p className="text-help text-ink-soft">
                启用后，后续对话和评审会优先使用 ChatGPT。经你同意后，相关作答和对话会发送给 OpenAI，消耗套餐额度或积分。
                语音转写单独配置。自备 API Key 的用量由对应服务单独计费。
              </p>
              <div className="flex flex-wrap gap-2">
                {permitted && models.length > 0 && (!usingPlan || selected !== status.modelId) ? (
                  <Button variant={limit ? "secondary" : "primary"} disabled={blocked || !validModel}
                    loading={busy === "enable"} onClick={() => void run("enable")}>
                    {usingPlan ? "应用模型更改" : "启用 ChatGPT 套餐"}
                  </Button>
                ) : null}
                <Button variant={limit ? "primary" : "secondary"} disabled={blocked} loading={busy === "usage"}
                  onClick={() => void run("usage")}>管理用量</Button>
                {status.enabled ? (
                  <Button disabled={blocked} loading={busy === "disable"} onClick={() => void run("disable")}>停用套餐</Button>
                ) : null}
                <Button variant="ghost" disabled={blocked} loading={busy === "refresh"}
                  onClick={() => void run("refresh")}>刷新授权和模型</Button>
                <Button variant="ghost" disabled={blocked} loading={busy === "logout"}
                  onClick={() => void run("logout")}>退出 ChatGPT</Button>
              </div>
            </div>
          ) : null}
        </>
      )}
      <Dialog open={welcome} title="正在使用 ChatGPT 套餐" onClose={() => setWelcome(false)}
        footer={<Button variant="primary" onClick={() => setWelcome(false)}>知道了</Button>}>
        后续符合条件的对话和评审会使用你的套餐额度或积分。选择“管理用量”即可在 ChatGPT 设置中查看和调整使用限制。
      </Dialog>
      <Dialog open={confirming !== null} title="使用套餐额度测试连接？" onClose={() => setConfirming(null)}
        footer={<>
          <Button onClick={() => setConfirming(null)}>取消</Button>
          <Button variant="primary" disabled={blocked || !testTarget}
            onClick={() => void run("test")}>确认使用额度并测试</Button>
        </>}>
        {confirming ? (
          <div className="space-y-2 break-words text-body">
            <p>将使用 {status?.email || "当前 ChatGPT 账号"}（{confirming.registrationId.slice(-8)}）的 {confirming.modelId} 模型，发起一次请求。</p>
            <p>只发送固定短句“连接测试”，要求模型仅回复 OK。不会发送练习内容、录音或历史报告。</p>
            <p>测试会使用套餐额度或积分。即使网络超时，也可能已计入用量。应用不会自动重试。</p>
          </div>
        ) : null}
      </Dialog>
    </div>
  );
}
