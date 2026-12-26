"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, canManageModelConnection } from "@/api/client";
import { announce } from "@/lib/announcer";
import { cn } from "@/lib/cn";
import type { ByokProtocol, ByokSlot, ModelConnection, ModelConnectionTestResult } from "@/types/models";
import { Badge, type BadgeVariant } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dialog } from "@/components/ui/Dialog";
import { Input, Select } from "@/components/ui/Field";
import { Notice } from "@/components/ui/Notice";

const DEEPSEEK_BASE = "https://api.deepseek.com";
const DEEPSEEK_MODELS = [
  { name: "DeepSeek Flash", id: "deepseek-flash" },
  { name: "DeepSeek Pro", id: "deepseek-v4-pro" },
];

const SLOTS: ByokSlot[] = ["actor", "judge", "asr"];

const SLOT_META: Record<
  ByokSlot,
  { label: string; shortLabel: string; protocol: ByokProtocol; protocolLabel: string; description: string }
> = {
  actor: {
    label: "扮演角色 (Actor)",
    shortLabel: "Actor",
    protocol: "chat_completions",
    protocolLabel: "OpenAI 兼容 Chat Completions",
    description: "用于多轮职业情景对话中的角色扮演响应。",
  },
  judge: {
    label: "独立评审 (Judge)",
    shortLabel: "Judge",
    protocol: "chat_completions",
    protocolLabel: "OpenAI 兼容 Chat Completions",
    description: "用于提交后的双采样评分与证据锚定。",
  },
  asr: {
    label: "语音转写 (ASR)",
    shortLabel: "ASR",
    protocol: "audio_transcriptions",
    protocolLabel: "OpenAI 兼容 Audio Transcriptions",
    description: "用于把语音作答转写为可编辑的文字草稿。",
  },
};

const STATUS_LABELS: Record<string, string> = {
  untested: "尚未测试", testing: "测试已受理", interrupted: "测试结果未知", connected: "连接可用",
  auth_failed: "Key 无效或无权限", rate_limited: "额度不足或请求受限",
  timeout: "测试超时", network_error: "网络连接失败", provider_error: "供应商服务异常",
  unsupported: "参数或模型不兼容", invalid_response: "响应格式不兼容",
  refused: "模型拒绝响应", incomplete: "响应未完成", unsafe_endpoint: "服务地址不安全",
  superseded: "配置已变更",
};

interface SlotDraft {
  baseUrl: string;
  modelId: string;
  apiKey: string;
  copyKeyFromSlot: ByokSlot | "";
}

function emptyDraft(connection: ModelConnection | null = null): SlotDraft {
  return {
    baseUrl: connection?.baseUrl ?? "",
    modelId: connection?.modelId ?? "",
    apiKey: "",
    copyKeyFromSlot: "",
  };
}

function initialSlots(): Record<ByokSlot, ModelConnection | null> {
  return { actor: null, judge: null, asr: null };
}

function initialDrafts(): Record<ByokSlot, SlotDraft> {
  return { actor: emptyDraft(), judge: emptyDraft(), asr: emptyDraft() };
}

function initialResults(): Record<ByokSlot, ModelConnectionTestResult | null> {
  return { actor: null, judge: null, asr: null };
}

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : "本机服务请求失败，请重新读取配置；不会自动测试。";
}

function normalizeBaseUrl(raw: string): string {
  const trimmed = raw.trim();
  if (!trimmed) return "";
  try {
    const parsed = new URL(trimmed);
    if ((parsed.protocol === "http:" || parsed.protocol === "https:") && parsed.host) {
      const path = parsed.pathname.replace(/\/+$/, "");
      if (!parsed.username && !parsed.password && !parsed.search && !parsed.hash) {
        return `${parsed.protocol}//${parsed.host}${path}`;
      }
      const auth = parsed.username
        ? `${parsed.username}${parsed.password ? `:${parsed.password}` : ""}@`
        : "";
      return `${parsed.protocol}//${auth}${parsed.host}${path}${parsed.search}${parsed.hash}`;
    }
  } catch {
    // 非完整 URL 时退回仅去除末尾斜杠
  }
  return trimmed.replace(/\/+$/, "");
}

function badgeLabel(conn: ModelConnection | null): string {
  if (!conn) return "未配置";
  if (conn.testStatus === "connected") return "已连接";
  if (conn.testStatus === "testing") return "测试中";
  if (conn.testStatus === "untested") return "已保存";
  return STATUS_LABELS[conn.testStatus] ?? "已保存";
}

function statusBadgeVariant(status: string | undefined | null): BadgeVariant {
  if (!status || status === "untested") return "neutral";
  if (status === "connected") return "success";
  if (status === "testing") return "info";
  if (
    status === "rate_limited" ||
    status === "timeout" ||
    status === "interrupted" ||
    status === "superseded"
  ) {
    return "warning";
  }
  return "danger";
}

/** 明文 Key 仅保留在此表单内存；账号/后端切换时父组件重挂载。 */
export function ByokSettings({ guest, onAsrChange, planEnabled }: {
  guest: boolean; onAsrChange?: () => void; planEnabled?: boolean | null;
}): React.JSX.Element {
  const enabled = !guest && canManageModelConnection();
  const [activeSlot, setActiveSlot] = useState<ByokSlot>("actor");
  const [slots, setSlots] = useState<Record<ByokSlot, ModelConnection | null>>(initialSlots);
  const [drafts, setDrafts] = useState<Record<ByokSlot, SlotDraft>>(initialDrafts);
  const [storageAvailable, setStorageAvailable] = useState(false);
  const [loading, setLoading] = useState(enabled);
  const [busy, setBusy] = useState<"save" | "test" | "delete" | null>(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [results, setResults] = useState<Record<ByokSlot, ModelConnectionTestResult | null>>(initialResults);
  const [dialog, setDialog] = useState<"test" | "delete" | null>(null);
  const generation = useRef(0);
  const mounted = useRef(true);

  const reload = useCallback(async (): Promise<void> => {
    const current = ++generation.current;
    setLoading(true);
    setError("");
    setDrafts((prev) => ({
      actor: { ...prev.actor, apiKey: "", copyKeyFromSlot: "" },
      judge: { ...prev.judge, apiKey: "", copyKeyFromSlot: "" },
      asr: { ...prev.asr, apiKey: "", copyKeyFromSlot: "" },
    }));
    try {
      const data = await api.modelConnections();
      if (!mounted.current || generation.current !== current) return;
      const nextSlots: Record<ByokSlot, ModelConnection | null> = data.slots
        ? {
            actor: data.slots.actor ?? null,
            judge: data.slots.judge ?? null,
            asr: data.slots.asr ?? null,
          }
        : {
            actor: data.connection ?? null,
            judge: null,
            asr: null,
          };
      setStorageAvailable(data.storageAvailable);
      setSlots(nextSlots);
      setDrafts({
        actor: emptyDraft(nextSlots.actor),
        judge: emptyDraft(nextSlots.judge),
        asr: emptyDraft(nextSlots.asr),
      });
      setResults(initialResults());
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

  const connection = slots[activeSlot];
  const draft = drafts[activeSlot];
  const result = results[activeSlot];
  const meta = SLOT_META[activeSlot];
  const normalizedBase = normalizeBaseUrl(draft.baseUrl);
  const addressChanged = connection !== null && normalizedBase !== normalizeBaseUrl(connection.baseUrl);
  const dirty =
    draft.baseUrl.trim() !== (connection?.baseUrl ?? "") ||
    draft.modelId.trim() !== (connection?.modelId ?? "") ||
    draft.apiKey.length > 0 ||
    draft.copyKeyFromSlot !== "";
  const editable = enabled && storageAvailable && !loading && busy === null;
  const status = result?.status ?? connection?.testStatus ?? "untested";

  const eligibleCopySlots = SLOTS.filter(
    (slot) =>
      slot !== activeSlot &&
      slots[slot] !== null &&
      slots[slot]!.hasKey &&
      normalizedBase.length > 0 &&
      normalizeBaseUrl(slots[slot]!.baseUrl) === normalizedBase,
  );

  const testingSnapshot = SLOTS
    .map((slot) => {
      const conn = slots[slot];
      return conn && conn.testStatus === "testing" ? `${slot}:${conn.id}:${conn.revision}` : null;
    })
    .filter((entry): entry is string => entry !== null)
    .join("|");

  useEffect(() => {
    if (!enabled || loading || busy !== null || !testingSnapshot) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const current = generation.current;
    const expected = testingSnapshot.split("|").map((item) => {
      const [slot, id, rev] = item.split(":");
      return { slot: slot as ByokSlot, id, revision: Number(rev) };
    });

    const refresh = async (): Promise<void> => {
      try {
        // 只读已保存状态；刷新、重挂载和恢复均不得再次触发付费 POST。
        const data = await api.modelConnections();
        if (cancelled || !mounted.current || generation.current !== current) return;
        const nextSlots: Record<ByokSlot, ModelConnection | null> = data.slots
          ? {
              actor: data.slots.actor ?? null,
              judge: data.slots.judge ?? null,
              asr: data.slots.asr ?? null,
            }
          : {
              actor: data.connection ?? null,
              judge: null,
              asr: null,
            };

        for (const item of expected) {
          const nextConn = nextSlots[item.slot];
          if (!nextConn || nextConn.id !== item.id || nextConn.revision !== item.revision) {
            setError("模型配置已在其他页面更改或删除，请重新读取；不会自动发起测试。");
            return;
          }
        }

        setStorageAvailable(data.storageAvailable);
        setSlots(nextSlots);
        setResults((prev) => {
          const updated = { ...prev };
          for (const item of expected) updated[item.slot] = null;
          return updated;
        });

        let stillTesting = false;
        for (const item of expected) {
          const nextConn = nextSlots[item.slot];
          if (nextConn?.testStatus === "testing") {
            stillTesting = true;
          } else if (nextConn) {
            announce(STATUS_LABELS[nextConn.testStatus] ?? "连接测试状态已更新");
          }
        }
        if (stillTesting) {
          timer = setTimeout(() => void refresh(), 2000);
        }
      } catch (cause) {
        if (!cancelled && mounted.current && generation.current === current) setError(messageOf(cause));
      }
    };
    timer = setTimeout(() => void refresh(), 2000);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [enabled, loading, busy, testingSnapshot]);

  function updateActiveDraft(patch: Partial<SlotDraft>): void {
    setDrafts((prev) => ({
      ...prev,
      [activeSlot]: { ...prev[activeSlot], ...patch },
    }));
  }

  function chooseDeepSeek(modelId: string): void {
    if (!editable || activeSlot === "asr") return;
    const changed = normalizedBase !== DEEPSEEK_BASE;
    updateActiveDraft({
      baseUrl: DEEPSEEK_BASE, modelId,
      ...(changed ? { apiKey: "", copyKeyFromSlot: "" as const } : {}),
    });
    setResults(prev => ({ ...prev, [activeSlot]: null }));
    setError("");
    setNotice(changed && (draft.apiKey || draft.copyKeyFromSlot)
      ? "已清空原地址的 Key 草稿和复用选项。请核对后保存。"
      : "已填入 DeepSeek 的地址和型号。请核对后保存。");
  }

  async function save(): Promise<void> {
    const targetSlot = activeSlot;
    const targetConn = slots[targetSlot];
    const targetDraft = drafts[targetSlot];
    const targetNormBase = normalizeBaseUrl(targetDraft.baseUrl);
    const targetAddressChanged = targetConn !== null && targetNormBase !== normalizeBaseUrl(targetConn.baseUrl);

    setError("");
    setNotice("");
    setResults((prev) => ({ ...prev, [targetSlot]: null }));

    if (!targetDraft.baseUrl.trim() || !targetDraft.modelId.trim()) {
      setError("请填写模型服务地址与模型标识。");
      return;
    }
    if (targetConn === null && !targetDraft.apiKey && !targetDraft.copyKeyFromSlot) {
      setError("首次保存需要输入 API Key，或从同地址已配置槽位复用 Key。");
      return;
    }
    if (targetAddressChanged && !targetDraft.apiKey && !targetDraft.copyKeyFromSlot) {
      setError("更换服务地址后必须重新输入 Key，或从同地址已配置槽位复用 Key。");
      return;
    }

    setBusy("save");
    try {
      const saved = await api.saveModelConnectionSlot(targetSlot, {
        protocol: SLOT_META[targetSlot].protocol,
        baseUrl: targetDraft.baseUrl.trim(),
        modelId: targetDraft.modelId.trim(),
        revision: targetConn?.revision ?? 0,
        ...(targetDraft.copyKeyFromSlot
          ? { copyKeyFromSlot: targetDraft.copyKeyFromSlot }
          : targetDraft.apiKey
            ? { apiKey: targetDraft.apiKey }
            : {}),
      });
      if (!mounted.current) return;
      if (targetSlot === "asr") onAsrChange?.();
      setSlots((prev) => ({ ...prev, [targetSlot]: saved }));
      setDrafts((prev) => ({
        ...prev,
        [targetSlot]: {
          baseUrl: saved.baseUrl,
          modelId: saved.modelId,
          apiKey: "",
          copyKeyFromSlot: "",
        },
      }));
      setNotice("配置已保存，未调用模型。请在新练习开始前核对对话和评审来源。");
      announce("模型配置已保存，未发起模型调用");
    } catch (cause) {
      if (mounted.current) setError(messageOf(cause));
    } finally {
      if (mounted.current) {
        setDrafts((prev) => ({
          ...prev,
          [targetSlot]: { ...prev[targetSlot], apiKey: "", copyKeyFromSlot: "" },
        }));
        setBusy(null);
      }
    }
  }

  async function test(): Promise<void> {
    const targetSlot = activeSlot;
    const targetConn = slots[targetSlot];
    if (!targetConn) return;
    setDialog(null);
    setBusy("test");
    setError("");
    setNotice("");
    setResults((prev) => ({ ...prev, [targetSlot]: null }));
    try {
      const tested = await api.testModelConnectionSlot(targetSlot, targetConn.revision);
      if (!mounted.current) return;
      if (tested.status === "superseded") {
        await reload();
        if (!mounted.current) return;
        setResults((prev) => ({ ...prev, [targetSlot]: tested }));
      } else {
        setResults((prev) => ({ ...prev, [targetSlot]: tested }));
        setSlots((prev) => {
          const cur = prev[targetSlot];
          if (!cur || cur.revision !== targetConn.revision) return prev;
          return { ...prev, [targetSlot]: { ...cur, testStatus: tested.status } };
        });
      }
      announce(STATUS_LABELS[tested.status] ?? "连接测试已结束");
    } catch (cause) {
      if (mounted.current) setError(messageOf(cause));
    } finally {
      if (mounted.current) setBusy(null);
    }
  }

  async function remove(): Promise<void> {
    const targetSlot = activeSlot;
    const targetConn = slots[targetSlot];
    if (!targetConn) return;
    setDialog(null);
    setBusy("delete");
    setError("");
    setNotice("");
    try {
      await api.deleteModelConnectionSlot(targetSlot, targetConn.revision);
      if (!mounted.current) return;
      if (targetSlot === "asr") onAsrChange?.();
      setSlots((prev) => ({ ...prev, [targetSlot]: null }));
      setDrafts((prev) => {
        const next: Record<ByokSlot, SlotDraft> = { ...prev, [targetSlot]: emptyDraft(null) };
        for (const s of SLOTS) {
          if (next[s].copyKeyFromSlot === targetSlot) {
            next[s] = { ...next[s], copyKeyFromSlot: "" };
          }
        }
        return next;
      });
      setResults((prev) => ({ ...prev, [targetSlot]: null }));
      setNotice("模型配置与系统凭据已删除。供应商已经接收的数据不在本机删除范围内。");
      announce("模型配置与 Key 已删除");
    } catch (cause) {
      if (mounted.current) setError(messageOf(cause));
    } finally {
      if (mounted.current) setBusy(null);
    }
  }

  return (
    <Card title="模型连接 · 自备 Key（可选）" subtitle="本机语音识别首次使用可能需要联网下载模型。自备 Key 为可选配置，费用由你的模型服务账户承担。">
      {!enabled ? (
        <Notice variant="info" title={guest ? "正式账号可管理模型连接" : "请先连接同源本机服务"}>
          {guest ? "访客不保存 Key。登录正式账号后，可配置自己的 OpenAI 兼容服务。" :
            "本地模拟、远程后端和自定义代理模式不接收 Key。请在桌面应用中使用默认本机服务，或打开本机同源界面。"}
        </Notice>
      ) : (
        <div className="space-y-5">
          <Notice variant="info" title="多槽位自备 Key 配置">
            可分别为扮演角色（Actor）、独立评审（Judge）与可选外部语音转写（ASR）配置模型服务；同地址槽位可复用已保存 Key。未配置外部 ASR 时默认使用内置本机离线语音识别（免外发授权）；配置外部 ASR 后需授予「语音识别外发」授权。保存和启动不会调用模型，连接测试仅发送合成短文本或极短静音合成音频，不发送练习记录。
          </Notice>

          <div role="tablist" aria-label="模型角色槽位" className="flex flex-wrap gap-2">
            {SLOTS.map((slot) => {
              const selected = activeSlot === slot;
              const conn = slots[slot];
              const slotMeta = SLOT_META[slot];
              return (
                <button
                  key={slot}
                  type="button"
                  role="tab"
                  aria-selected={selected}
                  disabled={busy !== null}
                  onClick={() => {
                    setActiveSlot(slot);
                    setError("");
                    setNotice("");
                  }}
                  className={cn(
                    "inline-flex items-center gap-2 rounded-md border px-3 py-2 text-help font-medium transition-colors duration-120 ease-out",
                    selected
                      ? "border-primary bg-primary-tint text-primary-on-tint"
                      : "border-line bg-surface text-ink-soft hover:border-line-strong hover:text-ink",
                    busy !== null && "cursor-not-allowed opacity-60",
                  )}
                >
                  <span>{slotMeta.label}</span>
                  <Badge variant={statusBadgeVariant(conn?.testStatus)}>
                    {badgeLabel(conn)}
                  </Badge>
                </button>
              );
            })}
          </div>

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

          <div role="tabpanel" aria-label={meta.label} className="space-y-5">
            <p className="text-help text-ink-soft">{meta.description}</p>
            {activeSlot !== "asr" && (
              <section aria-label="DeepSeek API 快速配置" className="space-y-2 rounded-lg border border-line bg-canvas p-4">
                <div className="flex flex-wrap items-center gap-2">
                  <strong className="text-body text-ink">DeepSeek API</strong>
                  {DEEPSEEK_MODELS.map(({ name, id }) => (
                    <Button key={id} type="button" size="sm" disabled={!editable}
                      aria-pressed={normalizedBase === DEEPSEEK_BASE && draft.modelId === id}
                      variant={normalizedBase === DEEPSEEK_BASE && draft.modelId === id ? "primary" : "secondary"}
                      onClick={() => chooseDeepSeek(id)}>{name}</Button>
                  ))}
                </div>
                <p className="text-help text-ink-soft">
                  选择型号只填入当前栏。对话和评分都用 DeepSeek 时，请分别保存角色和评审配置。同地址可复用已保存的 Key。
                  API 用量由 DeepSeek 账户支付。
                </p>
                <p className="text-help font-medium text-ink">
                  {planEnabled === true
                    ? "已启用 ChatGPT 套餐。保存 API 配置不会切换模型。若要改用 DeepSeek，请在上方停用套餐。"
                    : planEnabled === false
                      ? "ChatGPT 套餐未启用。请在新练习前核对角色和评审是否都已配置。"
                      : "ChatGPT 套餐启用时优先用于对话和评审。请在上方核对套餐状态。"}
                </p>
              </section>
            )}
            <div className="flex flex-wrap items-center gap-3">
              <Badge variant={dirty ? "neutral" : statusBadgeVariant(status)}>
                {dirty ? "未保存的修改" : STATUS_LABELS[status] ?? "尚未测试"}
              </Badge>
              <span className="text-help text-ink-soft">协议：{meta.protocolLabel}</span>
              {connection ? (
                <span className="text-help text-ink-soft">
                  Key：{connection.hasKey ? "已安全保存，不回显" : "未找到，请重新输入"}
                </span>
              ) : null}
            </div>

            <form autoComplete="off" noValidate className="space-y-5" onSubmit={(event) => { event.preventDefault(); void save(); }}>
              <Input
                label="模型服务地址"
                type="url"
                required
                value={draft.baseUrl}
                disabled={!editable}
                onChange={(event) => {
                  const nextUrl = event.target.value;
                  const nextNorm = normalizeBaseUrl(nextUrl);
                  const copyValid =
                    draft.copyKeyFromSlot !== "" &&
                    slots[draft.copyKeyFromSlot] !== null &&
                    normalizeBaseUrl(slots[draft.copyKeyFromSlot]!.baseUrl) === nextNorm &&
                    nextNorm.length > 0;
                  updateActiveDraft({
                    baseUrl: nextUrl,
                    ...(normalizedBase !== nextNorm && draft.apiKey ? { apiKey: "" } : {}),
                    ...(copyValid ? {} : { copyKeyFromSlot: "" }),
                  });
                  setResults((prev) => ({ ...prev, [activeSlot]: null }));
                }}
                placeholder={activeSlot === "asr" ? "https://api.openai.com/v1" : DEEPSEEK_BASE}
                help="填写供应商公开的 HTTPS API 基址，可使用 OpenAI、DeepSeek 等兼容服务；不要包含 /chat/completions、/audio/transcriptions、Key 或查询参数。"
              />
              <Input
                label="模型标识"
                required
                value={draft.modelId}
                disabled={!editable}
                maxLength={128}
                onChange={(event) => {
                  updateActiveDraft({ modelId: event.target.value });
                  setResults((prev) => ({ ...prev, [activeSlot]: null }));
                }}
                placeholder={activeSlot === "asr" ? "例如 whisper-1 / funasr" : "填写供应商提供的模型标识"}
                help={
                  activeSlot === "asr"
                    ? "用于调用 /audio/transcriptions 进行语音转写。"
                    : "仅保存并验证当前槽位的模型标识，可与其他槽位分别指定。"
                }
              />
              {eligibleCopySlots.length > 0 ? (
                <Select
                  label="复用同地址槽位 Key（可选）"
                  value={draft.copyKeyFromSlot}
                  disabled={!editable}
                  onChange={(event) => {
                    const source = event.target.value as ByokSlot | "";
                    updateActiveDraft({
                      copyKeyFromSlot: source,
                      ...(source ? { apiKey: "" } : {}),
                    });
                  }}
                  options={[
                    { value: "", label: "不复用（直接输入或保留当前 Key）" },
                    ...eligibleCopySlots.map((slot) => ({
                      value: slot,
                      label: `复用 ${SLOT_META[slot].label} 的 Key`,
                    })),
                  ]}
                  help="仅当目标槽位与当前服务地址完全一致且已保存 Key 时可复用；复用时无需再次输入明文 Key。"
                />
              ) : null}
              <Input
                label={connection?.hasKey ? "替换 API Key（留空保留）" : "API Key"}
                type="password"
                value={draft.apiKey}
                disabled={!editable || draft.copyKeyFromSlot !== ""}
                autoComplete="new-password"
                spellCheck={false}
                maxLength={2048}
                required={!draft.copyKeyFromSlot && (!connection?.hasKey || addressChanged)}
                onChange={(event) =>
                  updateActiveDraft({
                    apiKey: event.target.value,
                    copyKeyFromSlot: "",
                  })
                }
                help={
                  draft.copyKeyFromSlot
                    ? `保存时将从「${SLOT_META[draft.copyKeyFromSlot].label}」复用已保存凭据。`
                    : addressChanged
                      ? "服务地址已变化，必须重新输入 Key 或从同地址已配置槽位复用 Key。"
                      : "只在当前表单内存中暂存，提交后清空；保存到 Windows 凭据管理器并按账号与槽位隔离。"
                }
              />
              <div className="flex flex-wrap gap-3">
                <Button type="submit" variant="primary" loading={busy === "save"} disabled={!editable || !dirty}>
                  保存配置
                </Button>
                <Button
                  disabled={!editable || dirty || !connection?.hasKey || status === "testing"}
                  loading={busy === "test"}
                  onClick={() => setDialog("test")}
                >
                  测试连接
                </Button>
                <Button variant="ghost" disabled={busy !== null || loading} onClick={() => void reload()}>
                  重新读取
                </Button>
                {connection ? (
                  <Button variant="ghost" disabled={!editable} onClick={() => setDialog("delete")}>
                    删除配置与 Key
                  </Button>
                ) : null}
              </div>
            </form>

            {dirty && connection ? <p className="text-help text-ink-soft">有未保存的更改；保存后才能测试。</p> : null}
            {error ? <Notice variant="danger" assertive title="操作未完成">{error} 如配置版本已变化，请重新读取后再操作。</Notice> : null}
            {notice ? <Notice variant="success" title="操作完成">{notice}</Notice> : null}
            {result ? (
              <Notice variant={result.status === "connected" ? "success" : "warning"} title={STATUS_LABELS[result.status] ?? "测试结果"}>
                {result.message}
                {result.latencyMs !== undefined ? (
                  <span className="block">
                    耗时 {result.latencyMs} ms；输入用量 {result.inputTokens ?? "未知"}；输出用量 {result.outputTokens ?? "未知"} token。未估算价格。
                  </span>
                ) : null}
              </Notice>
            ) : null}
            <p className="text-help text-ink-soft">Key 只由本机服务读取并发送到已保存的服务地址。请核对供应商域名，不要把真实 Key 发到聊天中。</p>
          </div>
        </div>
      )}
      <Dialog
        open={dialog === "test"}
        onClose={() => setDialog(null)}
        title="确认发起连接测试"
        footer={
          <>
            <Button onClick={() => setDialog(null)}>取消</Button>
            <Button variant="primary" onClick={() => void test()}>确认测试</Button>
          </>
        }
      >
        <p>
          {activeSlot === "asr"
            ? `将向 ${connection?.baseUrl} 的 ${connection?.modelId} 发送一次极短静音合成音频，可能产生少量费用，由你的供应商账户承担。`
            : `将向 ${connection?.baseUrl} 的 ${connection?.modelId} 发送一次合成短文本，可能产生少量费用，由你的供应商账户承担。`}
        </p>
        <p className="mt-3">不发送练习记录，不自动重试；再次测试至少间隔 30 秒。连接可用不代表评分质量已验证。</p>
      </Dialog>
      <Dialog
        open={dialog === "delete"}
        onClose={() => setDialog(null)}
        title="删除模型配置与 Key"
        variant="danger"
        initialFocusSelector="[data-cancel-byok]"
        footer={
          <>
            <Button data-cancel-byok onClick={() => setDialog(null)}>取消</Button>
            <Button variant="danger" onClick={() => void remove()}>确认删除</Button>
          </>
        }
      >
        将删除当前账号「{meta.label}」在本机保存的模型配置及对应凭据；不影响其他槽位或其他账号，也不会撤回供应商已经接收的数据。
      </Dialog>
    </Card>
  );
}
