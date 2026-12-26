"use client";

import { useCallback, useEffect, useId, useRef, useState } from "react";
import type { ReactNode, RefObject } from "react";
import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { IconBulb, IconMic } from "@/components/ui/icons";
import { ANSWER_CODE_POINT_LIMIT, countCodePoints, counterLevel } from "@/lib/answer-counter";
import { PRACTICE_TIPS } from "@/lib/practice-tips";
import { compareRewrite } from "@/lib/rewrite-diff";

const FOCUSABLE =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

export interface RoundRetryCoach {
  listener: string;
  checks: readonly { label: string; prompt: string }[];
}

export interface RoundRetryProps {
  ordinal: number;
  question: string;
  original: string;
  criterionCode: string;
  coach: RoundRetryCoach;
  onClose: () => void;
  renderVoice?: (onBack: () => void) => ReactNode;
}

type AttemptReview = {
  answer: string;
  checked: readonly boolean[];
  focus: number;
};

function RetryCheck({ coach, checked, previous, next, onCheck }: {
  coach: RoundRetryCoach;
  checked: readonly boolean[];
  previous: AttemptReview | null;
  next: number;
  onCheck: (index: number, value: boolean) => void;
}): React.JSX.Element {
  const { listener, checks } = coach;

  return (
    <fieldset className="min-w-0">
      <legend className="font-semibold text-ink">重答自检</legend>
      <p className="mt-1 mb-2">{listener}</p>
      {previous && (
        <p className="text-help">勾出这次能在回答中找到的要点。未勾选只表示尚未确认。</p>
      )}
      {checks.map(({ label }, i) => (
        <label
          key={`${i}:${label}`}
          className="flex min-h-9 cursor-pointer items-center gap-2 py-1 text-ink"
        >
          <input
            type="checkbox"
            className="size-4 shrink-0 accent-primary"
            checked={!!checked[i]}
            onChange={(e) => onCheck(i, e.target.checked)}
          />
          <span className="min-w-0">
            {label}
            {previous && (previous.checked[i] || checked[i]) && (
              <span className="ml-2 inline-block rounded bg-sunken px-1.5 text-help text-ink-soft">
                {previous.checked[i] ? (checked[i] ? "两次都勾选" : "上次勾选") : "这次新勾选"}
              </span>
            )}
          </span>
        </label>
      ))}
      <p role="status" className="mt-2 rounded-md bg-primary-tint px-3 py-2 text-primary-on-tint">
        {checks[next]?.prompt ?? "再看一遍问题，想想对方听完后还需要追问什么。"}
      </p>
    </fieldset>
  );
}

interface RoundRetryPanelProps {
  question: string;
  original: string;
  criterionCode: string;
  coach: RoundRetryCoach;
  renderVoice?: (onBack: () => void) => ReactNode;
  dialogMountedRef: RefObject<boolean>;
}

function visibleContent(value: string): string {
  // 变体选择符、组合字素连接符等零宽字符不属于 Cf，不能单独构成一次回答。
  return value.normalize().replace(/[\s\p{P}\p{Cf}\p{Default_Ignorable_Code_Point}]/gu, "");
}

function RoundRetryPanel({
  question,
  original,
  criterionCode,
  coach,
  renderVoice,
  dialogMountedRef,
}: RoundRetryPanelProps): React.JSX.Element {
  const id = useId();
  const editor = useRef<HTMLTextAreaElement>(null);
  const comparisonTitle = useRef<HTMLHeadingElement>(null);
  const voiceRegion = useRef<HTMLDivElement>(null);
  const composingRef = useRef(false);

  const [draft, setDraft] = useState("");
  const [hint, setHint] = useState(false);
  const [comparison, setComparison] = useState<ReturnType<typeof compareRewrite> | null>(null);
  const [checked, setChecked] = useState<boolean[]>([]);
  const [previous, setPrevious] = useState<AttemptReview | null>(null);
  const [voice, setVoice] = useState(false);
  const [attempt, setAttempt] = useState(0);

  const hasVoice = typeof renderVoice === "function";
  if (voice && !hasVoice) {
    setVoice(false);
  }
  const showVoice = voice && hasVoice;

  const count = countCodePoints(draft);
  const over = count > ANSWER_CODE_POINT_LIMIT;
  const level = counterLevel(count, ANSWER_CODE_POINT_LIMIT);
  const content = visibleContent(draft);
  const hasAnswer = content.length > 0;
  const view = showVoice ? "voice" : comparison ? "compare" : "edit";
  const focus = previous?.focus ?? -1;
  const next = focus >= 0 && !checked[focus] ? focus : coach.checks.findIndex((_, i) => !checked[i]);

  const handleVoiceBack = useCallback(() => {
    setVoice(false);
  }, []);

  function submitComparison(): void {
    if (composingRef.current || over || !hasAnswer) return;
    const result = compareRewrite(original, draft);
    if (result.kind === "empty") return;
    setComparison(
      result.kind === "changed" && visibleContent(original) === content
        ? { kind: "format" }
        : result,
    );
  }

  function resetAttempt(): void {
    composingRef.current = false;
    // 只在有自检的相邻两次重答间对照。跳过时清掉先前记录，避免误认成上一遍。
    setPrevious(comparison?.kind === "changed" && checked.some(Boolean)
      ? { answer: draft, checked, focus: next }
      : null);
    setChecked([]);
    setDraft("");
    setHint(false);
    setComparison(null);
    setVoice(false);
    setAttempt((n) => n + 1);
  }

  useEffect(() => {
    // Dialog 在 document 捕获 Escape，先在 window 留给当前输入法取消组字。
    // 不调用 preventDefault，保留系统输入法的默认行为。
    function handleCompositionEscape(event: KeyboardEvent): void {
      if (
        event.key === "Escape" && event.target === editor.current &&
        (composingRef.current || event.isComposing || event.keyCode === 229)
      ) {
        event.stopPropagation();
      }
    }
    window.addEventListener("keydown", handleCompositionEscape, { capture: true });
    return () => window.removeEventListener("keydown", handleCompositionEscape, { capture: true });
  }, []);

  useEffect(() => {
    // 首次随 RoundRetry 一起挂载时，交由 Dialog 的 initialFocusSelector 接管初始焦点，
    // 避免子组件 effect 先于父组件捕获触发元素而改写 document.activeElement。
    if (!dialogMountedRef.current) return;
    if (view === "compare") {
      comparisonTitle.current?.focus();
    } else if (view === "voice") {
      const target =
        voiceRegion.current?.querySelector<HTMLElement>(FOCUSABLE) ??
        voiceRegion.current;
      target?.focus();
    } else {
      editor.current?.focus();
    }
  }, [view, attempt, dialogMountedRef]);

  return (
    <div className="min-w-0 space-y-4 [overflow-wrap:anywhere]">
      <p id={`${id}-question`} className="whitespace-pre-wrap text-body leading-relaxed text-ink">
        {question}
      </p>
      {!comparison && previous && (
        <p id={`${id}-goal`} className="rounded-md bg-primary-tint px-3 py-2 text-help text-primary-on-tint">
          <strong>这次先练 · </strong>
          {coach.checks[focus]?.prompt ?? "保留上次勾选的要点，试着用更简短的话回应。"}
        </p>
      )}
      {showVoice ? (
        <div key={attempt} ref={voiceRegion} tabIndex={-1} className="min-w-0">
          {renderVoice(handleVoiceBack)}
        </div>
      ) : !comparison ? (
        <>
          <div>
            <div className="mb-1.5 flex flex-wrap items-center justify-between gap-1 text-help">
              <label htmlFor={id} className="font-semibold text-ink">
                这次的回答
              </label>
              <span
                id={`${id}-count`}
                className={
                  over
                    ? "cs-numeric text-danger"
                    : level === "near" || count === ANSWER_CODE_POINT_LIMIT
                      ? "cs-numeric text-warning"
                      : "cs-numeric"
                }
              >
                {count}/{ANSWER_CODE_POINT_LIMIT}
                {over
                  ? " · 超出上限"
                  : count === ANSWER_CODE_POINT_LIMIT
                    ? " · 已达上限"
                    : level === "near"
                      ? " · 接近上限"
                      : ""}
              </span>
            </div>
            <textarea
              id={id}
              ref={editor}
              rows={5}
              value={draft}
              autoComplete="off"
              spellCheck={false}
              aria-invalid={over || undefined}
              aria-describedby={`${id}-question ${previous ? id + "-goal " : ""}${id}-count ${id}-status`}
              onChange={(e) => setDraft(e.target.value)}
              onCompositionStart={() => {
                composingRef.current = true;
              }}
              onCompositionEnd={() => {
                composingRef.current = false;
              }}
              onBlur={() => {
                composingRef.current = false;
              }}
              onKeyDown={(event) => {
                if (
                  composingRef.current ||
                  event.nativeEvent?.isComposing ||
                  event.keyCode === 229 ||
                  event.repeat
                ) {
                  return;
                }
                if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
                  event.preventDefault();
                  submitComparison();
                }
              }}
              placeholder="先用自己的话答一遍，写好后再对照原回答。"
              className="block min-h-32 w-full resize-y rounded-md border border-line-strong bg-surface px-3 py-2 text-body leading-relaxed text-ink placeholder:text-ink-faint focus-visible:border-primary"
            />
            <p
              id={`${id}-status`}
              role="status"
              className={
                over || (draft.trim() && !hasAnswer)
                  ? "mt-1 text-help text-danger"
                  : "mt-1 text-help text-ink-soft"
              }
            >
              {over
                ? `请精简 ${count - ANSWER_CODE_POINT_LIMIT} 个字后再对照。`
                : draft.trim() && !hasAnswer
                  ? "请写一句具体的回答。"
                  : hasAnswer
                    ? "Ctrl + Enter 对照原回答"
                    : ""}
            </p>
          </div>
          {hint && (
            <div id={`${id}-hint`} className="rounded-md bg-primary-tint px-3 py-2 text-primary-on-tint">
              <p className="font-semibold">{coach.listener}</p>
              {Object.hasOwn(PRACTICE_TIPS, criterionCode) && (
                <p className="mt-1">{PRACTICE_TIPS[criterionCode]}</p>
              )}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary" disabled={over || !hasAnswer} onClick={submitComparison}>
              对照原回答
            </Button>
            <Button
              variant="ghost"
              icon={<IconBulb size={16} />}
              aria-expanded={hint}
              aria-controls={hint ? `${id}-hint` : undefined}
              onClick={() => setHint((value) => !value)}
            >
              {hint ? "收起提示" : "给我提示"}
            </Button>
            {renderVoice && (
              <Button
                variant="ghost"
                icon={<IconMic size={16} />}
                onClick={() => {
                  composingRef.current = false;
                  setVoice(true);
                }}
              >
                口述练习
              </Button>
            )}
          </div>
        </>
      ) : (
        <>
          <div className="grid min-w-0 gap-3 sm:grid-cols-2">
            <div className="min-w-0">
              <h3 ref={comparisonTitle} tabIndex={-1} className="mb-1.5 font-semibold text-ink">
                原回答
              </h3>
              <blockquote className="max-h-48 overflow-y-auto whitespace-pre-wrap rounded-md bg-sunken px-3 py-2 leading-relaxed text-ink">
                {original}
              </blockquote>
            </div>
            <div className="min-w-0">
              <h3 className="mb-1.5 font-semibold text-ink">这次的回答</h3>
              <blockquote className="max-h-48 overflow-y-auto whitespace-pre-wrap rounded-md bg-primary-tint px-3 py-2 leading-relaxed text-primary-on-tint">
                {comparison.kind === "changed"
                  ? comparison.parts.map((part, i) =>
                      part.op === "remove" ? null : part.op === "keep" ? (
                        part.text
                      ) : (
                        <ins key={i} className="underline underline-offset-4">
                          {part.text}
                        </ins>
                      ),
                    )
                  : draft}
              </blockquote>
            </div>
          </div>
          <p role="status" className="text-help">
            {comparison.kind === "unchanged" && "两次回答相同。试着补充一个具体细节。"}
            {comparison.kind === "format" && "只改了空格、标点等格式。试着换个说法。"}
            {comparison.kind === "long" && "原回答较长，请直接对照两份文字。"}
            {comparison.kind === "changed" && "下划线标出相对原回答新增的文字。"}
          </p>
          {comparison.kind === "changed" && (
            <>
              {previous && (
                <details className="text-help">
                  <summary className="cursor-pointer font-medium text-primary">
                    查看上次重答
                    {visibleContent(previous.answer) === content && " · 忽略空格和标点后，两版文字相同"}
                  </summary>
                  <blockquote className="mt-2 max-h-48 overflow-y-auto whitespace-pre-wrap rounded-md bg-sunken px-3 py-2 text-body text-ink">
                    {previous.answer}
                  </blockquote>
                </details>
              )}
              <RetryCheck
                coach={coach}
                checked={checked}
                previous={previous}
                next={next}
                onCheck={(index, value) => setChecked(current =>
                  coach.checks.map((_, n) => n === index ? value : !!current[n]))}
              />
              {checked.some(Boolean) && (
                <p className="text-help">选“再答一次”后，写完才能对照这版回答和勾选项。</p>
              )}
            </>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <Button onClick={() => { setChecked([]); setComparison(null); }}>继续编辑</Button>
            <Button variant="ghost" onClick={resetAttempt}>
              再答一次
            </Button>
          </div>
        </>
      )}
      <p className="text-help">仅在本机练习，不上传，不影响原成绩。关闭后清空。</p>
    </div>
  );
}

export function RoundRetry({
  ordinal,
  question,
  original,
  criterionCode,
  coach,
  onClose,
  renderVoice,
}: RoundRetryProps): React.JSX.Element {
  const dialogMountedRef = useRef(false);
  const targetKey = JSON.stringify([ordinal, criterionCode, question, original, coach.checks]);

  // 这里关闭即卸载，Dialog 没有 open=false 的一帧来恢复焦点。
  useEffect(() => {
    dialogMountedRef.current = true;
    const trigger =
      typeof document !== "undefined"
        ? (document.activeElement as HTMLElement | null)
        : null;
    return () => {
      dialogMountedRef.current = false;
      if (
        trigger &&
        typeof trigger.focus === "function" &&
        trigger.isConnected !== false
      ) {
        trigger.focus();
      }
    };
  }, []);

  return (
    <div className="print:hidden [&_.cs-dialog-scrim]:bg-canvas">
      <Dialog
        open
        title={`重答第 ${ordinal} 轮`}
        onClose={onClose}
        initialFocusSelector="textarea"
        className="max-h-[calc(100dvh-2rem)] max-w-[680px]! overflow-y-auto overscroll-contain"
      >
        <RoundRetryPanel
          key={targetKey}
          question={question}
          original={original}
          criterionCode={criterionCode}
          coach={coach}
          renderVoice={renderVoice}
          dialogMountedRef={dialogMountedRef}
        />
      </Dialog>
    </div>
  );
}
