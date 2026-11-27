"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, canManageModelConnection } from "@/api/client";
import { announce } from "@/lib/announcer";
import type { ModelConnection, ModelConnectionTestResult } from "@/types/models";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dialog } from "@/components/ui/Dialog";
import { Input } from "@/components/ui/Field";
import { Notice } from "@/components/ui/Notice";

const STATUS_LABELS: Record<string, string> = {
  untested: "尚未测试", testing: "测试已受理", interrupted: "测试结果未知", connected: "连接可用",
  auth_failed: "Key 无效或无权限", rate_limited: "额度不足或请求受限",
  timeout: "测试超时", network_error: "网络连接失败", provider_error: "供应商服务异常",
  unsupported: "参数或模型不兼容", invalid_response: "响应格式不兼容",
  refused: "模型拒绝响应", incomplete: "响应未完成", unsafe_endpoint: "服务地址不安全",
  superseded: "配置已变更",
};

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "本机服务请求失败，请重新读取配置；不会自动测试。";
}

/** 明文 Key 仅保留在此表单内存；账号/后端切换时父组件重挂载。 */
export function ByokSettings({ guest }: { guest: boolean }): React.JSX.Element {
  const enabled = !guest && canManageModelConnection();
  const [connection, setConnection] = useState<ModelConnection | null>(null);
  const [baseUrl, setBaseUrl] = useState("");
  const [modelId, setModelId] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [storageAvailable, setStorageAvailable] = useState(false);
  const [loading, setLoading] = useState(enabled);
  const [busy, setBusy] = useState<"save" | "test" | "delete" | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [result, setResult] = useState<ModelConnectionTestResult | null>(null);
  const [dialog, setDialog] = useState<"test" | "delete" | null>(null);
  const generation = useRef(0);
  const mounted = useRef(true);

  const reload = useCallback(async (): Promise<void> => {
    const current = ++generation.current;
    setLoading(true);
    setError("");
    setApiKey("");
    try {
      const data = await api.modelConnection();
      if (!mounted.current || generation.current !== current) return;
      setStorageAvailable(data.storageAvailable);
      setConnection(data.connection);
      setBaseUrl(data.connection?.baseUrl ?? "");
      setModelId(data.connection?.modelId ?? "");
      setResult(null);
    } catch (cause) {
      if (mounted.current && generation.current === current) setError(messageOf(cause));
    } finally {
      if (mounted.current && generation.current === current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    mounted.current = true;
    if (enabled) queueMicrotask(() => { if (mounted.current) void reload(); });
    return () => { mounted.current = false; generation.current += 1; };
  }, [enabled, reload]);

  const dirty = baseUrl.trim() !== (connection?.baseUrl ?? "") ||
    modelId.trim() !== (connection?.modelId ?? "") || apiKey.length > 0;
  const addressChanged = connection !== null && baseUrl.trim().replace(/\/$/, "") !== connection.baseUrl;
  const editable = enabled && storageAvailable && !loading && busy === null;
  const status = result?.status ?? connection?.testStatus ?? "untested";
  const connectionId = connection?.id;
  const connectionRevision = connection?.revision;
  const connectionStatus = connection?.testStatus;

  useEffect(() => {
    if (!enabled || loading || busy !== null || connectionStatus !== "testing") return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const current = generation.current;
    const refresh = async (): Promise<void> => {
      try {
        // 只读已保存状态；刷新、重挂载和恢复均不得再次触发付费 POST。
        const data = await api.modelConnection();
        if (cancelled || !mounted.current || generation.current !== current) return;
        if (!data.connection || data.connection.id !== connectionId || data.connection.revision !== connectionRevision) {
          setError("模型配置已在其他页面更改或删除，请重新读取；不会自动发起测试。");
          return;
        }
        setStorageAvailable(data.storageAvailable);
        setConnection(data.connection);
        setResult(null);
        if (data.connection.testStatus === "testing") {
          timer = setTimeout(() => void refresh(), 2000);
        } else {
          announce(STATUS_LABELS[data.connection.testStatus] ?? "连接测试状态已更新");
        }
      } catch (cause) {
        if (!cancelled && mounted.current && generation.current === current) setError(messageOf(cause));
      }
    };
    timer = setTimeout(() => void refresh(), 2000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [enabled, loading, busy, connectionId, connectionRevision, connectionStatus]);

  async function save(): Promise<void> {
    setError(""); setNotice(""); setResult(null);
    if (addressChanged && !apiKey) {
      setError("更换服务地址后必须重新输入 Key，不会复用旧地址的凭据。");
      return;
    }
    setBusy("save");
    try {
      const saved = await api.saveModelConnection({
        protocol: "chat_completions", baseUrl: baseUrl.trim(), modelId: modelId.trim(),
        revision: connection?.revision ?? 0, ...(apiKey ? { apiKey } : {}),
      });
      if (!mounted.current) return;
      setConnection(saved); setBaseUrl(saved.baseUrl); setModelId(saved.modelId);
      setNotice("配置已保存。未调用模型，也未改变当前训练或评分方式。");
      announce("模型配置已保存，未发起模型调用");
    } catch (cause) {
      if (mounted.current) setError(messageOf(cause));
    } finally {
      if (mounted.current) { setApiKey(""); setBusy(null); }
    }
  }

  async function test(): Promise<void> {
    if (!connection) return;
    setDialog(null); setBusy("test"); setError(""); setNotice(""); setResult(null);
    try {
      const tested = await api.testModelConnection(connection.revision);
      if (!mounted.current) return;
      if (tested.status === "superseded") {
        await reload();
        if (!mounted.current) return;
        setResult(tested);
      } else {
        setResult(tested);
        setConnection((current) => current?.revision === connection.revision
          ? { ...current, testStatus: tested.status } : current);
      }
      announce(STATUS_LABELS[tested.status] ?? "连接测试已结束");
    } catch (cause) {
      if (mounted.current) setError(messageOf(cause));
    } finally {
      if (mounted.current) setBusy(null);
    }
  }

  async function remove(): Promise<void> {
    if (!connection) return;
    setDialog(null); setBusy("delete"); setError(""); setNotice("");
    try {
      await api.deleteModelConnection(connection.revision);
      if (!mounted.current) return;
      setConnection(null); setBaseUrl(""); setModelId(""); setApiKey(""); setResult(null);
      setNotice("模型配置与系统凭据已删除。供应商已经接收的数据不在本机删除范围内。");
      announce("模型配置与 Key 已删除");
    } catch (cause) {
      if (mounted.current) setError(messageOf(cause));
    } finally {
      if (mounted.current) setBusy(null);
    }
  }

  return (
    <Card title="模型连接 · 自备 Key" subtitle="开发者不提供密钥或调用额度；费用由你的模型服务账户承担。">
      {!enabled ? (
        <Notice variant="info" title={guest ? "正式账号可管理模型连接" : "请先连接同源本机服务"}>
          {guest ? "访客不保存 Key。登录正式账号后，可配置自己的 OpenAI 兼容服务。" :
            "本地模拟、远程后端和自定义代理模式不接收 Key。请在桌面应用中使用默认本机服务，或打开本机同源界面。"}
        </Notice>
      ) : (
        <div className="space-y-5">
          <Notice variant="info" title="本轮仅配置与连接验证">
            尚未接入训练对话、最终评分或逐轮分析。保存和启动不会调用模型，测试只发送合成短文本，不发送练习记录。
          </Notice>
          {status === "testing" ? (
            <Notice variant="info" title="正在等待已受理的测试结果">
              只会自动读取状态，不会再次调用模型或重复计费。若服务中断，30 秒后将显示结果未知；也可以重新读取配置。
            </Notice>
          ) : null}
          {status === "interrupted" ? (
            <Notice variant="warning" title="未取得测试的最终结果">
              可能因服务中断或结果写回失败，供应商仍可能已收取费用。不会自动重试，请先核对供应商用量，再决定是否重新测试。
            </Notice>
          ) : null}
          {loading ? <p role="status" className="text-help text-ink-soft">正在读取模型配置…</p> : null}
          {!loading && !storageAvailable && !error ? (
            <Notice variant="warning" title="安全存储不可用">
              需要 Windows 本机凭据管理器。不会退回明文文件、数据库或浏览器 localStorage 保存 Key。
            </Notice>
          ) : null}
          <div className="flex flex-wrap items-center gap-3">
            <Badge variant={status === "connected" ? "success" : "neutral"}>
              {STATUS_LABELS[status] ?? "尚未测试"}
            </Badge>
            <span className="text-help text-ink-soft">协议：OpenAI 兼容 Chat Completions</span>
            {connection ? <span className="text-help text-ink-soft">Key：{connection.hasKey ? "已安全保存，不回显" : "未找到，请重新输入"}</span> : null}
          </div>
          <form autoComplete="off" className="space-y-5" onSubmit={(event) => { event.preventDefault(); void save(); }}>
            <Input label="模型服务地址" type="url" required value={baseUrl} disabled={!editable}
              onChange={(event) => { setBaseUrl(event.target.value); setResult(null); }}
              placeholder="https://api.openai.com/v1"
              help="填写供应商公开的 HTTPS API 基址，可使用 OpenAI、DeepSeek 等兼容服务；不要包含 /chat/completions、Key 或查询参数。" />
            <Input label="模型标识" required value={modelId} disabled={!editable} maxLength={128}
              onChange={(event) => { setModelId(event.target.value); setResult(null); }}
              placeholder="填写供应商提供的模型标识"
              help="本轮只验证此模型的短文本调用，不代表所有参数、结构化输出或评分能力已兼容。" />
            <Input label={connection?.hasKey ? "替换 API Key（留空保留）" : "API Key"}
              type="password" value={apiKey} disabled={!editable} autoComplete="new-password" spellCheck={false}
              maxLength={2048} required={!connection?.hasKey || addressChanged}
              onChange={(event) => setApiKey(event.target.value)}
              help={addressChanged ? "服务地址已变化，必须重新输入 Key。" :
                "只在当前表单内存中暂存，提交后清空；保存到 Windows 凭据管理器并按账号隔离。"} />
            <div className="flex flex-wrap gap-3">
              <Button type="submit" variant="primary" loading={busy === "save"} disabled={!editable || !dirty}>保存配置</Button>
              <Button disabled={!editable || dirty || !connection?.hasKey || status === "testing"} loading={busy === "test"} onClick={() => setDialog("test")}>测试连接</Button>
              <Button variant="ghost" disabled={busy !== null || loading} onClick={() => void reload()}>重新读取</Button>
              {connection ? <Button variant="ghost" disabled={!editable} onClick={() => setDialog("delete")}>删除配置与 Key</Button> : null}
            </div>
          </form>
          {dirty && connection ? <p className="text-help text-ink-soft">有未保存的更改；保存后才能测试。</p> : null}
          {error ? <Notice variant="danger" title="操作未完成">{error} 如配置版本已变化，请重新读取后再操作。</Notice> : null}
          {notice ? <Notice variant="success" title="操作完成">{notice}</Notice> : null}
          {result ? (
            <Notice variant={result.status === "connected" ? "success" : "warning"} title={STATUS_LABELS[result.status] ?? "测试结果"}>
              {result.message}
              {result.latencyMs !== undefined ? <span className="block">耗时 {result.latencyMs} ms；输入用量 {result.inputTokens ?? "未知"}；输出用量 {result.outputTokens ?? "未知"} token。未估算价格。</span> : null}
            </Notice>
          ) : null}
          <p className="text-help text-ink-soft">Key 只由本机服务读取并发送到已保存的服务地址。请核对供应商域名，不要把真实 Key 发到聊天中。</p>
        </div>
      )}
      <Dialog open={dialog === "test"} onClose={() => setDialog(null)} title="确认发起连接测试"
        footer={<><Button onClick={() => setDialog(null)}>取消</Button><Button variant="primary" onClick={() => void test()}>确认测试</Button></>}>
        <p>将向 {connection?.baseUrl} 的 {connection?.modelId} 发送一次合成短文本，可能产生少量费用，由你的供应商账户承担。</p>
        <p className="mt-3">不发送练习记录，不自动重试；再次测试至少间隔 30 秒。连接可用不代表评分质量已验证。</p>
      </Dialog>
      <Dialog open={dialog === "delete"} onClose={() => setDialog(null)} title="删除模型配置与 Key" variant="danger" initialFocusSelector="[data-cancel-byok]"
        footer={<><Button data-cancel-byok onClick={() => setDialog(null)}>取消</Button><Button variant="danger" onClick={() => void remove()}>确认删除</Button></>}>
        将删除当前账号在本机保存的模型配置及对应凭据；不影响其他账号，也不会撤回供应商已经接收的数据。
      </Dialog>
    </Card>
  );
}
