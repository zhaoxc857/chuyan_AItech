"use client";

import { useEffect, useId, useRef, useState } from "react";
import { Button } from "@/components/ui/Button";
import { NoteEditor } from "./PracticeNotes";
import { RewriteReview, type ReviewContext } from "./RewriteReview";
import { IconCheck, IconDown } from "@/components/ui/icons";
import { ANSWER_CODE_POINT_LIMIT, countCodePoints, hasVisibleText } from "@/lib/answer-counter";
import { compareRewrite } from "@/lib/rewrite-diff";
import { CRITERION_NAMES } from "@/lib/practice-tips";
import { coachFor } from "@/lib/training-coach";

function splitSentences(draft: string) {
  const parts = typeof Intl.Segmenter === "function"
    ? Array.from(new Intl.Segmenter("zh", { granularity: "sentence" }).segment(draft), item => item.segment)
    : draft.split(/(?<=[。！？!?])|(?<=\.)(?=\s)|[\r\n]+/u);
  return parts.map(part => part.trim()).filter(part => /[^\s\p{P}\p{Cf}]/u.test(part));
}

function SentenceCheck({ sentences, targetId, selected, setSelected }: {
  sentences: string[]; targetId: string; selected: number | null; setSelected: (value: number | null) => void;
}) {
  return (
    <div role="group" aria-label="选择新稿中的支撑句" aria-describedby={targetId} className="min-w-0 space-y-2">
      <p className="font-semibold text-ink">新稿中哪一句回应了改写目标？</p>
      <p>选一句作为支撑句，再次点击可取消。由你本人核对，选择留在本页，不触发 AI 复评。</p>
      <div className="grid max-h-56 min-w-0 gap-2 overflow-y-auto p-1">
        {sentences.map((sentence, index) => (
          <button key={index} type="button" aria-pressed={selected === index}
            onClick={() => setSelected(selected === index ? null : index)}
            className="flex min-h-10 min-w-0 items-start justify-between gap-2 rounded-md border border-line-strong bg-surface px-3 py-2 text-left text-body text-ink hover:border-primary aria-pressed:border-primary aria-pressed:bg-primary-tint aria-pressed:text-primary-on-tint">
            <span className="min-w-0 whitespace-pre-wrap [overflow-wrap:anywhere]">{sentence}</span>
            {selected === index && <IconCheck size={18} className="mt-0.5 shrink-0" />}
          </button>
        ))}
      </div>
      <p role="status">{selected !== null && `已选第 ${selected + 1} 句。对照目标核对这句话，再做下方自检。`}</p>
    </div>
  );
}

interface RewritePracticeProps {
  original: string;
  target?: { code: string; action: string };
  review?: ReviewContext;
  source?: { sessionId: string; utteranceId: string };
  resume?: boolean;
  onDraftEditor?: (editor: { focus: () => void } | null) => void;
}

export function RewritePractice({ original, target, review, source, resume, onDraftEditor }: RewritePracticeProps): React.JSX.Element {
  const id = useId();
  const editor = useRef<HTMLTextAreaElement>(null);
  const feedback = useRef<HTMLDivElement>(null);
  const [open, setOpen] = useState(!!resume);
  const [draft, setDraft] = useState("");
  const [confirmClear, setConfirmClear] = useState(false);
  const [comparison, setComparison] = useState<ReturnType<typeof compareRewrite> | null>(null);
  const checkScope = target?.code ?? "";
  const scope = JSON.stringify([checkScope, target?.action]);
  const [selfCheck, setSelfCheck] = useState<{ scope: string; selected: number | null; checked: boolean[] }>({
    scope, selected: null, checked: [],
  });
  const current = selfCheck.scope === scope ? selfCheck : { scope, selected: null, checked: [] };
  if (current !== selfCheck) setSelfCheck(current);
  const { selected, checked } = current;
  const sentences = target && comparison?.kind === "changed" ? splitSentences(draft) : [];
  const { checks } = coachFor(checkScope);
  const next = checks.find((_, i) => !checked[i]);
  const count = countCodePoints(draft);
  const over = count > ANSWER_CODE_POINT_LIMIT;
  const visibleDraft = hasVisibleText(draft);
  const hasDraft = !!draft;

  // 只把回到编辑器的方法交给报告页，不传递新稿内容。收起后仍能回到原稿。
  useEffect(() => {
    if (!hasDraft || !onDraftEditor) return;
    onDraftEditor({ focus: () => {
      setOpen(true);
      requestAnimationFrame(() => {
        editor.current?.focus({ preventScroll: true });
        editor.current?.scrollIntoView({ block: "center", behavior: "instant" });
      });
    } });
    return () => onDraftEditor(null);
  }, [hasDraft, onDraftEditor]);

  useEffect(() => {
    if (!comparison || !feedback.current) return;
    feedback.current.focus({ preventScroll: true });
    feedback.current.scrollIntoView({ block: "start", behavior: "instant" });
  }, [comparison]);

  function edit(text: string): void {
    setDraft(text);
    setConfirmClear(false);
    setComparison(null);
    setSelfCheck({ scope, selected: null, checked: [] });
  }

  function replaceDraft(text: string): void {
    edit(text);
    editor.current?.focus();
  }

  function returnToDraft(cursor?: number): void {
    const area = editor.current;
    if (!area) return;
    if (cursor !== undefined && area.value === draft.replace(/\r\n?/g, "\n")) area.setSelectionRange(cursor, cursor);
    area.focus({ preventScroll: true });
    area.scrollIntoView({ block: "center", behavior: "instant" });
  }

  return (
    <div className="mt-3 min-w-0 border-t border-line pt-3 print:hidden">
      <div className="flex flex-wrap items-center gap-2">
        <Button size="sm" aria-expanded={open} aria-controls={id}
          icon={<IconDown size={16} className={open ? "rotate-180" : undefined} />} onClick={() => {
          setOpen(!open);
          setSelfCheck(previous => ({ ...previous, selected: null }));
          setConfirmClear(false);
        }}>
          动手改写
        </Button>
        {!open && draft && <span className="text-help text-ink-soft">有新稿，离开前请确认是否已保存</span>}
      </div>
      <div id={id} hidden={!open}>
        {open && (
          <div className="mt-3 space-y-3 text-help text-ink-soft">
            <p id={`${id}-hint`}>默认编辑不上传、不保存，也不改变原报告和得分。{review && "仅单独确认 AI 复评后才发送新稿。"}切换前请保存或复制新稿。</p>
            {target && (
              <div id={`${id}-target`} className="rounded-md bg-primary-tint px-3 py-2 text-primary-on-tint [overflow-wrap:anywhere]">
                <h4 className="font-semibold">本轮改写目标 · {target.code} {Object.hasOwn(CRITERION_NAMES, target.code) && CRITERION_NAMES[target.code]}</h4>
                <p className="mt-1 whitespace-pre-wrap text-body">{target.action}</p>
              </div>
            )}
            <div className="grid min-w-0 gap-3 sm:grid-cols-2">
              <div className="min-w-0">
                <p className="mb-1.5 font-medium text-ink">我的原话</p>
                <blockquote className="max-h-56 min-h-32 overflow-auto whitespace-pre-wrap rounded-md bg-sunken px-3 py-2 text-body leading-relaxed text-ink [overflow-wrap:anywhere]">
                  {original}
                </blockquote>
              </div>
              <div className="min-w-0">
                <div className="mb-1.5 flex flex-wrap justify-between gap-1">
                  <label htmlFor={`${id}-draft`} className="font-medium text-ink">我的新稿</label>
                  <span className="cs-numeric" id={`${id}-count`}>{count}/{ANSWER_CODE_POINT_LIMIT}</span>
                </div>
                <textarea
                  id={`${id}-draft`} ref={editor} rows={5} value={draft}
                  autoComplete="off" spellCheck={false}
                  aria-invalid={over || (count > 0 && !visibleDraft) || undefined}
                  aria-describedby={`${id}-hint ${id}-count ${id}-feedback` + (target ? ` ${id}-target` : "")}
                  onChange={e => edit(e.target.value)}
                  placeholder={target ? "对照本轮目标，试着换一种说法…" : "挑一句改写，补上具体做法和理由…"}
                  className="block min-h-32 w-full resize-y rounded-md border border-line-strong bg-surface px-3 py-2 text-body leading-relaxed text-ink placeholder:text-ink-faint focus-visible:border-primary"
                />
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Button size="sm" variant="primary" disabled={!visibleDraft || over} onClick={() => {
                setConfirmClear(false);
                setComparison(compareRewrite(original, draft));
              }}>
                查看改动
              </Button>
              {!draft ? (
                <Button size="sm" variant="ghost" onClick={() => replaceDraft(original)}>从原话开始</Button>
              ) : (
                <Button size="sm" variant="ghost" onClick={() => setConfirmClear(!confirmClear)}>
                  {confirmClear ? "保留新稿" : "清空新稿"}
                </Button>
              )}
              {confirmClear && (
                <>
                  <span role="status">清空后无法恢复未保存的内容，已存本机草稿会保留。</span>
                  <Button size="sm" variant="danger" onClick={() => replaceDraft("")}>确认清空</Button>
                </>
              )}
            </div>
            {source && target && <NoteEditor source={{...source, criterionCode: target.code}} draft={draft}
              over={over} onRestore={replaceDraft} />}
            <div ref={feedback} id={`${id}-feedback`} role="status" aria-atomic="true" tabIndex={-1} className="scroll-mt-24">
              {over && <span className="text-danger">请精简 {count - ANSWER_CODE_POINT_LIMIT} 个字后再对照，新稿未被截断。</span>}
              {!over && count > 0 && !visibleDraft && <span className="text-danger">请输入可见的改写内容。</span>}
              {comparison?.kind === "long" && "原话超过对照长度上限，可以直接对照两份文字。"}
              {comparison?.kind === "empty" && "先写一句具体的回答。"}
              {comparison?.kind === "unchanged" && "新稿与原话相同。试着把一句笼统的表述改成具体做法。"}
              {comparison?.kind === "format" && "目前只调整了空格或标点等格式。试着补充你这样做的原因。"}
              {comparison?.kind === "changed" && (
                <p><strong className="mr-2 font-semibold text-ink">改动对照</strong>删除线表示删去，下划线表示新增。</p>
              )}
            </div>
            {comparison?.kind === "changed" && (
              <>
                <p className="whitespace-pre-wrap rounded-md bg-sunken px-3 py-2 text-body leading-relaxed text-ink [overflow-wrap:anywhere]">
                  {comparison.parts.map((part, i) => part.op === "keep" ? part.text : (
                    <span key={i}>
                      <span className="sr-only">{part.op === "remove" ? "删去“" : "新增“"}</span>
                      {part.op === "remove" ? (
                        <del className="text-ink-soft line-through">{part.text}</del>
                      ) : (
                        <ins className="font-medium text-primary underline underline-offset-4">{part.text}</ins>
                      )}
                      <span className="sr-only">”</span>
                    </span>
                  ))}
                </p>
                {target && <SentenceCheck sentences={sentences} targetId={`${id}-target`} selected={selected}
                  setSelected={index => setSelfCheck(previous => ({ ...previous, selected: index }))} />}
                <fieldset className="min-w-0">
                  <legend className="mb-1 font-semibold text-ink">改写自检</legend>
                  {checks.map((item, i) => (
                    <label key={`${checkScope}:${item.label}`} className="flex min-h-9 cursor-pointer items-center gap-2 py-1">
                      <input type="checkbox" checked={!!checked[i]} className="size-4 shrink-0 accent-primary"
                        onChange={e => {
                          const value = e.target.checked;
                          setSelfCheck(previous => ({
                            ...previous, checked: checks.map((_, index) => index === i ? value : !!previous.checked[index]),
                          }));
                        }} />
                      {item.label}
                    </label>
                  ))}
                  <p role="status" className="mt-2 rounded-md bg-primary-tint px-3 py-2 text-primary-on-tint">
                    {next?.prompt ?? "收起改写区，不看稿，用自己的话再说一遍。"}
                  </p>
                </fieldset>
                {target && review && (
                  <RewriteReview key={JSON.stringify([target.code, target.action, review.question, review.originalQuotes])}
                    context={review} criterionCode={target.code} original={original} draft={draft}
                    support={selected === null ? undefined : { sentences, selected }} onEdit={returnToDraft} />
                )}
              </>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
