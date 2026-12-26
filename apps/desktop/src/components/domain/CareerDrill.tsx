"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { Button } from "@/components/ui/Button";
import { LinkButton } from "@/components/ui/LinkButton";
import { IconPractice } from "@/components/ui/icons";
import { ANSWER_CODE_POINT_LIMIT, countCodePoints } from "@/lib/answer-counter";
import { analyzeDrill } from "@/lib/career-drill";
import type { CareerFocus } from "@/lib/career-match";

/** 练习仅存在于组件状态中，不创建正式会话。 */
export function CareerDrill({ focus }: { focus: CareerFocus }): React.JSX.Element {
  const id = useId();
  const title = useRef<HTMLHeadingElement>(null);
  const [open, setOpen] = useState(false);
  const [answers, setAnswers] = useState<string[]>([]);
  const [draft, setDraft] = useState("");
  const [resetting, setResetting] = useState(false);
  const step = answers.length;
  const done = step === 2;
  const started = step > 0 || draft.length > 0;
  const count = countCodePoints(draft);
  const over = count > ANSWER_CODE_POINT_LIMIT;
  const valid = !over && /[\p{L}\p{N}]/u.test(draft);
  const guide = useMemo(() => analyzeDrill(answers[0] ?? ""), [answers]);

  useEffect(() => {
    if (open) title.current?.focus();
  }, [open, step]);

  function advance(): void {
    if (done || !valid || resetting) return;
    setAnswers([...answers, draft.trim()]);
    setDraft("");
  }

  return (
    <section aria-labelledby={`${id}-title`} className="mt-4 min-w-0 border-t border-line pt-4 [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 id={`${id}-title`} className="font-semibold text-ink">两轮专项演练</h3>
          <p className="mt-1 text-help text-ink-soft">本地规则 · 非 AI · 不评分</p>
        </div>
        <Button variant={open ? "ghost" : "primary"} size="sm" icon={<IconPractice size={17} />}
          aria-expanded={open} aria-controls={id}
          onClick={() => { setOpen(!open); setResetting(false); }}>
          {open ? "收起演练" : started ? "继续演练" : "开始专项演练"}
        </Button>
      </div>
      <p className="mt-2 text-help text-ink-soft">回答仅在当前页面保留，不上传、不保存，也不计入正式记录。</p>
      <div id={id} hidden={!open}>
        {open && (
          <div className="mt-4 space-y-3">
            <h4 ref={title} tabIndex={-1} className="text-body font-semibold text-ink">
              {done ? "两轮对照" : `第 ${step + 1} 轮 · ${step ? "追问" : focus.label}`}
            </h4>
            {done ? (
              <DrillReview focus={focus} first={answers[0]} second={answers[1]} prompt={guide.prompt} />
            ) : (
              <>
                <div id={`${id}-question`} className="space-y-2 rounded-lg bg-primary-tint p-4 text-primary-on-tint">
                  <p className="whitespace-pre-wrap text-body font-medium">{step ? focus.followUp : focus.question}</p>
                  {step === 1 && <p className="text-help"><strong>结合首轮回答</strong>　{guide.prompt}</p>}
                  {!step && !focus.evidence && (
                    <p className="text-help">可以举相似经历。如果用设想作答，请说清这是你准备采用的做法。</p>
                  )}
                </div>
                {step === 1 && (
                  <details className="text-help text-ink-soft">
                    <summary className="cursor-pointer font-medium text-primary">回看首轮问答</summary>
                    <p className="mt-2">{focus.question}</p>
                    <p className="mt-1 whitespace-pre-wrap text-ink">{answers[0]}</p>
                  </details>
                )}
                <div>
                  <div className="mb-1.5 flex flex-wrap items-baseline justify-between gap-2">
                    <label htmlFor={`${id}-draft`} className="text-help font-medium text-ink">我的回答</label>
                    <span id={`${id}-counter`} className="cs-numeric text-help text-ink-soft">{count}/{ANSWER_CODE_POINT_LIMIT}</span>
                  </div>
                  <textarea id={`${id}-draft`} rows={4} value={draft} autoComplete="off" spellCheck={false}
                    aria-describedby={`${id}-question ${id}-counter ${id}-help`} aria-invalid={over || undefined}
                    placeholder={step ? "针对追问补充细节…" : "用自己的话讲一个具体例子…"}
                    className="block w-full resize-y rounded-md border border-line-strong bg-surface px-3 py-2 text-body leading-relaxed text-ink placeholder:text-ink-faint focus-visible:border-primary"
                    onChange={e => { setDraft(e.target.value); setResetting(false); }}
                    onKeyDown={event => {
                      if (event.nativeEvent.isComposing || event.keyCode === 229 || event.repeat) return;
                      if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
                        event.preventDefault();
                        advance();
                      }
                    }}
                  />
                  <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
                    <p id={`${id}-help`} role="status" className="text-help text-ink-soft">
                      {over ? `请精简 ${count - ANSWER_CODE_POINT_LIMIT} 个字。` : draft && !valid
                        ? "请写一句具体回答。" : "Ctrl + Enter 确认回答"}
                    </p>
                    <Button variant="primary" disabled={!valid || resetting} onClick={advance}>
                      {step ? "查看练习反馈" : "回答第 1 轮"}
                    </Button>
                  </div>
                </div>
              </>
            )}
            {started && (
              <div className="flex flex-wrap items-center gap-2 border-t border-line pt-3">
                <Button variant="ghost" size="sm" onClick={() => setResetting(!resetting)}>
                  {resetting ? "保留回答" : "重新练习"}
                </Button>
                {resetting && (
                  <>
                    <span role="status" className="text-help text-ink-soft">重练会清空本项回答和草稿，无法恢复。</span>
                    <Button variant="danger" size="sm" onClick={() => {
                      // 只有首轮草稿时，重练不会改变轮次，确认按钮卸载前先交还焦点。
                      if (step === 0) title.current?.focus();
                      setAnswers([]);
                      setDraft("");
                      setResetting(false);
                    }}>确认重练</Button>
                  </>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </section>
  );
}

function DrillReview({ focus, first, second, prompt }: {
  focus: CareerFocus; first: string; second: string; prompt: string;
}): React.JSX.Element {
  const { rows, exercise, repeated } = analyzeDrill(first, second);
  return (
    <div className="space-y-3 text-help text-ink-soft">
      <p>按关键词摘录原话，未匹配到线索不代表没有这项能力。请对照实际经历核实。</p>
      {repeated && <p className="rounded-md bg-sunken p-3 font-medium text-ink">两轮回答内容重复。请针对追问补一个不同的细节。</p>}
      <ul className="divide-y divide-line rounded-lg border border-line">
        {rows.map(row => (
          <li key={row.key} className="space-y-1.5 p-3">
            <h5 className="font-semibold text-ink">{row.label}</h5>
            <div className="grid min-w-0 gap-2 sm:grid-cols-2">
              {[row.first, row.second].map((quote, i) => (
                <p key={i} className="min-w-0">
                  <span className="mr-2 font-medium">第 {i + 1} 轮</span>
                  {quote ? <q className="text-ink">{quote}</q> : "未匹配到线索"}
                </p>
              ))}
            </div>
            <p>{row.hint}</p>
          </li>
        ))}
      </ul>
      <details>
        <summary className="cursor-pointer font-medium text-primary">查看两轮问答原文</summary>
        <p className="mt-2">{focus.question}</p>
        <p className="mt-1 whitespace-pre-wrap text-ink">{first}</p>
        <p className="mt-3">{focus.followUp} {prompt}</p>
        <p className="mt-1 whitespace-pre-wrap text-ink">{second}</p>
      </details>
      <div className="rounded-lg bg-primary-tint p-4 text-primary-on-tint">
        <h5 className="font-semibold">下一步练习</h5>
        <p className="mt-1">围绕「{focus.label}」，{exercise}</p>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 flex-1 basis-56">标准任务「{focus.scenarioTitle}」独立进行，不带入简历、岗位描述或本次回答。</p>
        <LinkButton href={`/scenario?id=${encodeURIComponent(focus.scenarioKey)}`} size="sm">查看标准任务</LinkButton>
      </div>
    </div>
  );
}
