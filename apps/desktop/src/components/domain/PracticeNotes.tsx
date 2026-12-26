"use client";

import { useEffect, useRef, useState } from "react";
import { api, ApiError, canManageModelConnection } from "@/api/client";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { useSettings } from "@/lib/settings";
import { auth, useAuth } from "@/stores/auth";
import { noteEdit, noteLink, practiceDay, sameSource, type NoteInput, type NoteSource } from "@/lib/practice-notes";
import { DIMENSIONS, PRACTICE_TIPS } from "@/lib/practice-tips";
import { Button } from "@/components/ui/Button";
import { LinkButton } from "@/components/ui/LinkButton";
import { Card } from "@/components/ui/Card";
import { hasBehaviorMatch } from "@/lib/behavior-comparison";
import { BehaviorComparison } from "./BehaviorComparison";

const dateFormat = new Intl.DateTimeFormat("zh-CN", { month: "long", day: "numeric", hour: "2-digit", minute: "2-digit" });

function useLocalOwner() {
  const { principal } = useAuth();
  const { mode } = useSettings();
  if (principal?.kind !== "account" || mode !== "live" || !canManageModelConnection()) return null;
  return principal.id;
}

function useNotes(owner: string) {
  const { data, error, loading, reload } = useAsyncResource(async () => {
    const { items } = await api.listPracticeNotes(owner);
    const today = new Date();
    return { items: items.filter(note => Date.parse(note.expiresAt) > today.getTime()), today };
  }, [owner]);
  const [saving, setSaving] = useState(false);
  const [feedback, setFeedback] = useState("");
  const [stale, setStale] = useState(false);
  const sending = useRef<AbortController | null>(null);
  useEffect(() => () => sending.current?.abort(), []);
  useEffect(() => {
    if (!data?.items.length) return;
    // 日期或到期时间变化时重新读取，隐藏窗口恢复后也不展示已失效的记录。
    const tomorrow = new Date(data.today);
    tomorrow.setHours(24, 0, 0, 0);
    const stop = Math.min(tomorrow.getTime(), ...data.items.map(note => Date.parse(note.expiresAt)));
    const wake = () => { if (Date.now() >= stop) reload(); };
    const timer = setTimeout(reload, Math.max(0, stop - Date.now()) + 100);
    document.addEventListener("visibilitychange", wake);
    return () => { clearTimeout(timer); document.removeEventListener("visibilitychange", wake); };
  }, [data, reload]);

  async function save(input: NoteInput, message: string) {
    if (sending.current || auth.getPrincipal()?.id !== owner || loading || error) return;
    const controller = new AbortController();
    sending.current = controller;
    setSaving(true);
    setFeedback("");
    try {
      await api.savePracticeNote(input, owner, controller.signal);
      if (controller.signal.aborted || auth.getPrincipal()?.id !== owner) return;
      setFeedback(message);
      reload();
    } catch (err) {
      if (controller.signal.aborted) return;
      setStale(true);
      setFeedback(err instanceof ApiError && err.status === 412
        ? "本机记录已变化或过期，请重新读取后核对。" : "本机保存结果暂时无法确认，请重新读取后核对。");
    } finally {
      sending.current = null;
      if (!controller.signal.aborted) setSaving(false);
    }
  }
  const status = (
    <div role="status" className="text-help text-ink-soft">
      {error ? "暂时无法读取本机复练记录。" : loading ? "正在读取本机记录…" : saving ? "正在保存…" : feedback}
      {(!!error || stale) && <Button size="sm" variant="ghost"
        onClick={() => { setStale(false); setFeedback(""); reload(); }}>重新读取</Button>}
    </div>
  );
  return { data, save, reload, disabled: saving || loading || !!error || stale, status };
}

interface EditorProps {
  source: NoteSource;
  draft: string;
  over: boolean;
  onRestore: (text: string) => void;
}

function LocalEditor({ owner, source, draft, over, onRestore }: EditorProps & { owner: string }) {
  const { data, save, disabled, status } = useNotes(owner);
  const [confirm, setConfirm] = useState<"restore" | "erase" | "save" | null>(null);
  const note = data?.items.find(item => sameSource(item, source));
  const stored = note?.draft;
  const write = (action: "plan" | "save" | "erase", message: string) => {
    setConfirm(null);
    void save(noteEdit(source, note, action, draft), message);
  };
  const ready = !!draft.trim() && !over && draft !== stored;
  return (
    <div aria-label="本机草稿与复练计划" role="group" className="space-y-2 rounded-lg border border-line p-3">
      <p>仅当前账号可见，最后一次保存后保留 30 天。加入计划只记目标，不会保存正在编辑的文字。</p>
      {note && <p>本机{stored ? "有草稿" : "仅存目标"} · {note.planned && "已加入复练 · "}
        {dateFormat.format(new Date(note.expiresAt))} 到期</p>}
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="secondary" disabled={disabled || !ready} onClick={() => stored ?
          setConfirm("save") : write("save", "草稿已保存到本机。")}>{stored ? "更新本机草稿" : "保存到本机"}</Button>
        <Button size="sm" variant="secondary" disabled={disabled} onClick={() => write("plan",
          note?.planned ? "已移出复练计划。" : "已加入复练计划，可从训练中心继续。")}>
          {note?.planned ? "移出复练计划" : "加入明日复练"}
        </Button>
        {stored && <>
          <Button size="sm" variant="ghost" disabled={disabled} onClick={() => setConfirm("restore")}>预览并恢复</Button>
          <Button size="sm" variant="ghost" disabled={disabled} onClick={() => setConfirm("erase")}>删除本机草稿</Button>
        </>}
      </div>
      {stored && confirm && !disabled && <div className="space-y-2">
        <blockquote className="max-h-40 overflow-auto whitespace-pre-wrap rounded-md bg-sunken p-3 text-ink [overflow-wrap:anywhere]">{stored}</blockquote>
        <p>{confirm === "restore" ? "将替换编辑框中的新稿，不会发送给 AI。" : confirm === "save"
          ? "用当前新稿覆盖上面的本机草稿？" : "删除上面的草稿，保留编辑框和已有计划？"}</p>
        <div className="flex gap-2">
          <Button size="sm" variant={confirm === "erase" ? "danger" : "primary"}
            disabled={confirm === "save" && !ready} onClick={() => {
              if (Date.parse(note.expiresAt) <= Date.now() || auth.getPrincipal()?.id !== owner) return;
              if (confirm === "restore") { onRestore(stored); setConfirm(null); }
              else write(confirm, confirm === "save" ? "已更新本机草稿。" : "已删除本机草稿。");
            }}>{confirm === "restore" ? "确认恢复" : confirm === "save" ? "确认覆盖" : "确认删除草稿"}</Button>
          <Button size="sm" variant="ghost" onClick={() => setConfirm(null)}>取消</Button>
        </div>
      </div>}
      {status}
    </div>
  );
}

export function NoteEditor(props: EditorProps) {
  const owner = useLocalOwner();
  const [open, setOpen] = useState(false);
  if (!owner) return null;
  return <>
    <Button size="sm" variant="secondary" aria-expanded={open} onClick={() => setOpen(!open)}>本机草稿与复练</Button>
    {open && <LocalEditor key={JSON.stringify([owner, props.source])} owner={owner} {...props} />}
  </>;
}

function PracticeList({ owner }: { owner: string }) {
  const { data, status, save, disabled, reload } = useNotes(owner);
  const [remove, setRemove] = useState("");
  if (data && !data.items.length) return <>{status}</>;
  return <Card className="space-y-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-h3 font-semibold text-ink">我的复练计划与草稿</h2>
      <Button size="sm" variant="ghost" disabled={disabled} onClick={() => {
        setRemove(""); reload();
      }}>刷新复练记录</Button>
    </div>
    {data?.items.map(item => {
      const href = noteLink(item);
      const target = item.nextScenarioKey;
      return <section key={href} className="space-y-2 border-t border-line pt-3 text-body text-ink">
        <h3 className="font-semibold">{item.planned ? practiceDay(item.updatedAt, data.today) : "本机草稿"} · {item.criterionCode} {DIMENSIONS[item.criterionCode.slice(0, 2)]}</h3>
        <p>{PRACTICE_TIPS[item.criterionCode]}</p>
        <p className="text-help text-ink-soft">{item.scenarioStableKey.toUpperCase()} 第 {Number(item.utteranceId.slice(-2))} 轮
          {item.draft && " · 已存草稿"} · {dateFormat.format(new Date(item.expiresAt))} 到期</p>
        <div className="flex flex-wrap items-center gap-2">
          {item.planned && target && <LinkButton size="sm" href={"/scenario?id=" + encodeURIComponent(target)}>
            换题练习 · {target.toUpperCase()}{target.toLowerCase() === "p04" && " 新人进度出现风险"}</LinkButton>}
          <LinkButton size="sm" variant="secondary" href={href}>回到原话{item.draft && "与草稿"}</LinkButton>
          {item.planned && <Button size="sm" variant="secondary" disabled={disabled}
            onClick={() => void save(noteEdit(item, item, "plan", ""), "已移出计划，已有草稿会保留。")}>完成复练</Button>}
          {remove !== href ? <Button size="sm" variant="ghost" onClick={() => setRemove(href)}>移除记录</Button> :
            <><Button size="sm" variant="danger" disabled={disabled} onClick={() => {
              setRemove(""); void save(noteEdit(item, item, "clear", ""), "已清除此条复练记录。");
            }}>确认移除目标和草稿</Button>
            <Button size="sm" variant="ghost" onClick={() => setRemove("")}>取消</Button></>}
        </div>
        {!disabled && hasBehaviorMatch(item) && <BehaviorComparison
          key={JSON.stringify([item.updatedAt, item.comparisonSessionId])} note={item} owner={owner} />}
      </section>;
    })}
    {status}
  </Card>;
}

export function PracticeNotebook() {
  const owner = useLocalOwner();
  return owner ? <PracticeList key={owner} owner={owner} /> : null;
}
