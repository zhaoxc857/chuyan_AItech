"use client";

import { useEffect, useId, useMemo, useRef, useState } from "react";
import { api, ApiError, canManageModelConnection } from "@/api/client";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input, Textarea } from "@/components/ui/Field";
import { isDeepSeekModel, publicModelLabel } from "@/lib/actor-source";
import { countCodePoints } from "@/lib/answer-counter";
import {
  analyzeFollowupReview,
  analyzeFollowupRound,
  FOLLOWUP_TOPICS,
} from "@/lib/career-drill";
import { compareRewrite } from "@/lib/rewrite-diff";
import { useSettings } from "@/lib/settings";
import { auth, useAuth } from "@/stores/auth";
import type { components } from "@/types/api";
import type { MeResponse, TextPlan } from "@/types/models";

type Question = components["schemas"]["CareerFollowupResult"];
type Model = Pick<Question, "provider" | "modelId">;
type Preview = Model & Omit<components["schemas"]["CareerFollowupRequest"], "confirmCost">;
type State =
  | { kind: "editing" | "checking" | "sending" }
  | { kind: "preview"; data: Preview }
  | { kind: "error"; message: string };

const REQUIREMENT_LIMIT = 240;
const ANSWER_LIMIT = 600;

function authorized(user: MeResponse) {
  return ["training_notice", "text_egress"].every(purpose =>
    user.consents.some(item => item.purpose === purpose && item.granted === true));
}

function recipient(plan?: TextPlan): (Model & { planId: string }) | null {
  if (!plan?.careerFollowupPlanId || !/^[a-f0-9]{64}$/.test(plan.careerFollowupPlanId) || !plan.actor) return null;
  const { provider, modelId, serviceOrigin, deepseek } = plan.actor;
  if (!modelId || publicModelLabel(modelId) === "型号未记录") return null;
  if (provider === "chatgpt-plan" && serviceOrigin === undefined && deepseek === undefined) {
    return { provider, modelId, planId: plan.careerFollowupPlanId };
  }
  if (provider === "openai-compatible" && deepseek === true &&
      serviceOrigin === "https://api.deepseek.com" && isDeepSeekModel(modelId)) {
    return { provider, modelId, planId: plan.careerFollowupPlanId };
  }
  return null;
}

function isTimeoutError(error: unknown): boolean {
  if (error instanceof DOMException && error.name === "TimeoutError") return true;
  if (error instanceof ApiError) {
    return error.status === 408 || error.status === 504 ||
      (typeof error.code === "string" && /TIMEOUT/i.test(error.code)) ||
      (error.code === "PROVIDER_UNAVAILABLE" && Array.isArray(error.details) &&
        error.details.some(detail => detail?.field === "provider" && detail.issue === "timeout"));
  }
  return false;
}

function ModelBadge({ model }: { model: Model }) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <Badge variant="primary">{model.provider === "chatgpt-plan" ? "ChatGPT 订阅" : "DeepSeek API"}</Badge>
      <span className="min-w-0 break-all text-help text-ink-soft">{model.modelId}</span>
    </div>
  );
}

// 只接收选中的技能名称，不接收简历、匹配引文、岗位全文或本地演练回答。
export function CareerFollowup({ skill }: { skill: string }) {
  const { principal } = useAuth();
  const { mode } = useSettings();
  const local = mode === "live" && principal?.kind === "account" && canManageModelConnection();
  const enabled = local && authorized(principal);
  if (!enabled) {
    return (
      <section aria-label="AI 岗位追问" className="min-w-0 space-y-3 border-t border-line pt-4 text-help text-ink-soft [overflow-wrap:anywhere]">
        <div>
          <h3 className="text-body font-semibold text-ink">AI 岗位追问</h3>
          <p className="mt-1">三轮面试 · 个人贡献、证据、例外情形</p>
        </div>
        {!local
          ? <p>登录本机正式账号后可选用 ChatGPT 订阅或 DeepSeek API。</p>
          : <p>请先到<a className="text-primary underline" href="/account">账号设置</a>核对训练告知和文本外发授权。</p>}
      </section>
    );
  }
  // 以账号与技能作为实例边界：换账号、换要求或撤回授权均会卸载并清空追问及未完成请求。
  return <CareerFollowupPanel key={`${principal.id}\0${skill}`} accountId={principal.id} skill={skill} />;
}

function CareerFollowupPanel({ accountId, skill }: { accountId: string; skill: string }) {
  const [open, setOpen] = useState(false);
  return (
    <section aria-label="AI 岗位追问" className="min-w-0 space-y-3 border-t border-line pt-4 text-help text-ink-soft [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-body font-semibold text-ink">AI 岗位追问</h3>
          <p className="mt-1">三轮面试 · 个人贡献、证据、例外情形</p>
        </div>
        <Button size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "退出并清空追问" : "开启 AI 追问"}
        </Button>
      </div>
      <p>每轮预览确认后才会外发，消耗套餐额度或产生 API 费用。不计入标准成绩和研究记录。</p>
      {open && <Interview accountId={accountId} skill={skill} />}
    </section>
  );
}

function Interview({ accountId, skill }: { accountId: string; skill: string }) {
  const [requirement, setRequirement] = useState(skill);
  const [experience, setExperience] = useState("");
  const [questions, setQuestions] = useState<Question[]>([]);
  const [answers, setAnswers] = useState<string[]>([]);
  const [draft, setDraft] = useState("");
  const [state, setState] = useState<State>({ kind: "editing" });
  const active = useRef<AbortController | null>(null);
  const title = useRef<HTMLHeadingElement>(null);
  const current = questions[answers.length];
  const done = answers.length === FOLLOWUP_TOPICS.length;
  const last = current?.step === FOLLOWUP_TOPICS.length;
  const text = current ? draft : experience;
  const length = countCodePoints(text);
  const requirementLength = countCodePoints(requirement);
  const hasVisibleText = (value: string) => value.replace(/[\s\p{Cf}]/gu, "").length > 0;
  const valid = hasVisibleText(requirement) && requirementLength <= REQUIREMENT_LIMIT &&
    hasVisibleText(text) && length <= ANSWER_LIMIT;
  const editing = state.kind === "editing" || state.kind === "error";

  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    title.current?.focus();
  }, [questions.length, done, state.kind]);

  function sameAccount() {
    const user = auth.getPrincipal();
    return user?.id === accountId && user.kind === "account" && authorized(user) && canManageModelConnection();
  }

  function cancel() {
    active.current?.abort();
    active.current = null;
    setState({ kind: "editing" });
  }

  async function request(confirmed?: Preview) {
    if (active.current || !valid || done || last || questions.length >= FOLLOWUP_TOPICS.length || !sameAccount()) return;
    if (confirmed && confirmed.answers.length !== questions.length) return;
    const controller = new AbortController();
    active.current = controller;
    const relevant = () => !controller.signal.aborted && sameAccount();
    setState({ kind: confirmed ? "sending" : "checking" });
    try {
      if (!confirmed) {
        const model = recipient((await api.modelConnectionCapabilities(accountId)).textPlan);
        if (!relevant()) return;
        setState(model ? { kind: "preview", data: {
          ...model, requirement: requirement.trim(), experience: experience.trim(),
          answers: current ? [...answers, draft.trim()] : [],
        } } : { kind: "error", message: "请将对话模型设为 ChatGPT 订阅或官方 DeepSeek API。本轮尚未发送。" });
        return;
      }
      const { provider, modelId, ...input } = confirmed;
      const result = await api.careerFollowup({ ...input, confirmCost: true }, controller.signal, accountId);
      if (!relevant()) return;
      if (result.provider !== provider || result.modelId !== modelId || result.step !== input.answers.length + 1 ||
          typeof result.question !== "string" || !hasVisibleText(result.question) || countCodePoints(result.question) > 400) {
        setState({ kind: "error", message: "无法核实问题、轮次或模型，已隐藏回复。本次可能已产生用量。" });
        return;
      }
      setAnswers(input.answers);
      setQuestions([...questions, result]);
      setDraft("");
      setState({ kind: "editing" });
    } catch (error) {
      if (!relevant()) return;
      const timeout = isTimeoutError(error);
      const reason = error instanceof ApiError && error.code === "CONSENT_REQUIRED" ? "请核对训练告知和文本外发授权。"
        : error instanceof ApiError && (error.code === "STALE_REVISION" || error.code === "UNAUTHENTICATED") ? "账号或模型已变更，请重新预览。"
        : timeout ? "请求超时。"
        : "暂未取得追问，请核对模型连接。";
      setState({ kind: "error", message: confirmed ? reason + "本次可能已产生用量，未自动重发。"
        : timeout ? "读取对话模型超时，本轮尚未发送。"
        : "暂时无法读取对话模型，本轮尚未发送。" });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  return (
    <div className="min-w-0 space-y-3">
      <p>追问内容仅在本页临时显示。切换岗位要求、编辑资料、换账号或离开会清空追问。</p>
      <h4 tabIndex={-1} ref={title} className="text-body font-semibold text-ink">
        {done ? "三轮问答回顾" : state.kind === "preview" ? "发送预览 · " + FOLLOWUP_TOPICS[questions.length]
          : current ? "第 " + current.step + " 轮 · " + FOLLOWUP_TOPICS[answers.length] : "准备一段脱敏经历"}
      </h4>
      {done ? (
        <FollowupReview questions={questions} answers={answers} />
      ) : editing ? (
        <>
          {current ? (
            <div role="status" className="space-y-2 rounded-lg bg-sunken p-3">
              <ModelBadge model={current} />
              <p className="whitespace-pre-wrap text-body text-ink">{current.question}</p>
            </div>
          ) : (
            <Input label="岗位要求" value={requirement} autoComplete="off" spellCheck={false}
              help="只填入了选中的技能。可补充这项要求的具体工作内容。"
              counter={requirementLength + "/" + REQUIREMENT_LIMIT}
              error={requirementLength > REQUIREMENT_LIMIT ? "请精简到 240 字以内。" : undefined}
              onChange={e => setRequirement(e.target.value)} />
          )}
          <Textarea label={current ? "本轮回答" : "脱敏经历"} rows={4} value={text} autoComplete="off" spellCheck={false}
            placeholder={current ? "结合实际经历回答…" : "只写一个相关片段，例如你独立核对了哪些数据、发现了什么。"}
            help={last ? "最后一轮只在本页回顾，不再发送。" : "请移除姓名、联系方式、客户信息和机密内容。不会自动附上简历。"}
            counter={length + "/" + ANSWER_LIMIT}
            error={length > ANSWER_LIMIT ? "请精简到 600 字以内。" : undefined}
            onChange={e => (current ? setDraft : setExperience)(e.target.value)} />
          {state.kind === "error" && (
            <p role="alert">
              {state.message}{" "}
              <a className="text-primary underline" href="/account#model-connections">检查账号设置</a>
            </p>
          )}
          <Button size="sm" variant="primary" disabled={!valid} onClick={() => {
            if (!valid) return;
            if (last) setAnswers([...answers, draft.trim()]);
            else void request();
          }}>{last ? "完成并回顾" : "预览发送内容"}</Button>
        </>
      ) : state.kind === "preview" ? (
        <SendPreview data={state.data} cancel={cancel} send={() => void request(state.data)} />
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          <p role="status">{state.kind === "sending" ? "正在生成追问。停止等待仍可能产生用量。" : "正在读取本机对话模型配置…"}</p>
          <Button variant="ghost" size="sm" onClick={cancel}>停止等待</Button>
        </div>
      )}
    </div>
  );
}

/** 仅接收只读历史，不持有 API 或写回回调；局部重练与对照只存于本页独立状态。 */
function FollowupReview({
  questions,
  answers,
}: {
  questions: readonly Question[];
  answers: readonly string[];
}) {
  const practiceId = useId();
  const checks = useMemo(() => analyzeFollowupReview(answers), [answers]);
  const [selected, setSelected] = useState<number | null>(null);
  const [editingPractice, setEditingPractice] = useState(false);
  // 每轮只读原答、完成的对照和未提交修改分别保留。整个回顾随追问一起卸载。
  const [drafts, setDrafts] = useState<Partial<Record<number, string>>>({});
  const draft = selected === null ? "" : drafts[selected] ?? "";
  function setDraft(value?: string) {
    if (selected !== null) setDrafts(previous => ({ ...previous, [selected]: value }));
  }
  const [practiced, setPracticed] = useState<Partial<Record<number, string>>>({});
  const practiceHeading = useRef<HTMLHeadingElement>(null);
  const triggerRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const focusReturn = useRef<number | null>(null);

  useEffect(() => {
    if (selected !== null) {
      practiceHeading.current?.focus();
    } else if (focusReturn.current !== null) {
      triggerRefs.current[focusReturn.current]?.focus();
      focusReturn.current = null;
    }
  }, [selected, editingPractice]);

  const practiceCount = countCodePoints(draft);
  const practiceOver = practiceCount > ANSWER_LIMIT;
  const practiceValid = !practiceOver && /[\p{L}\p{N}]/u.test(draft);

  const activeQuestion = selected !== null ? questions[selected] : undefined;
  const activeOriginal = selected !== null ? answers[selected] ?? "" : "";
  const activeCheck = selected !== null ? checks[selected] : undefined;
  const activeSaved = selected !== null ? practiced[selected] : undefined;
  const comparison = useMemo(
    () => (activeSaved ? compareRewrite(activeOriginal, activeSaved) : null),
    [activeOriginal, activeSaved],
  );
  const updatedCheck = useMemo(
    () => (activeQuestion && activeSaved ? analyzeFollowupRound(activeQuestion.step, activeSaved) : null),
    [activeQuestion, activeSaved],
  );

  function selectRound(index: number) {
    const existing = practiced[index];
    focusReturn.current = null;
    setSelected(index);
    setEditingPractice(drafts[index] !== undefined || !existing);
  }

  function submitPractice() {
    if (selected === null || !practiceValid) return;
    const cleaned = draft.trim();
    setPracticed(prev => ({ ...prev, [selected]: cleaned }));
    setDraft();
    setEditingPractice(false);
  }

  function closePractice() {
    if (selected === null) return;
    focusReturn.current = selected;
    setDraft();
    setEditingPractice(false);
    setSelected(null);
  }

  function abandonEdit() {
    if (selected === null) return;
    if (practiced[selected]) {
      setDraft();
      setEditingPractice(false);
      return;
    }
    closePractice();
  }

  function revisePractice() {
    if (selected === null) return;
    setDraft(practiced[selected] ?? "");
    setEditingPractice(true);
  }

  function discardPractice() {
    if (selected === null) return;
    const closing = selected;
    focusReturn.current = closing;
    setPracticed(prev => {
      const next = { ...prev };
      delete next[closing];
      return next;
    });
    setDraft();
    setEditingPractice(false);
    setSelected(null);
  }

  return (
    <div className="min-w-0 space-y-4">
      <div className="space-y-1.5">
        <div className="flex flex-wrap items-center gap-2">
          <Badge variant="neutral">本地规则自检 · 非 AI · 不评分</Badge>
        </div>
        <p>
          最后一轮回答和本页补练仅留在本页，不再发给模型。以下自检提示来自本地文本规则，只帮助核对表达细节，不作能力定级、真实性背书或录用判断。
        </p>
      </div>

      <ol className="divide-y divide-line rounded-lg border border-line">
        {questions.map((item, i) => {
          const check = checks[i];
          const isCurrent = selected === i;
          const hasPractice = Boolean(practiced[i]);
          return (
            <li key={item.step} className="space-y-2.5 p-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex min-w-0 flex-wrap items-center gap-2">
                  <strong className="text-ink">{item.step} · {check.topic}</strong>
                  <ModelBadge model={item} />
                  {hasPractice && <Badge variant="success">已本页补练</Badge>}
                  {!isCurrent && drafts[i] !== undefined && <Badge variant="neutral">有未完成的补充</Badge>}
                </div>
                <Button
                  ref={node => { triggerRefs.current[i] = node; }}
                  size="sm"
                  variant={isCurrent ? "ghost" : "secondary"}
                  aria-pressed={isCurrent}
                  aria-label={`第 ${item.step} 轮 ${check.topic}：${isCurrent ? "正在补练" : hasPractice ? "查看补充对照" : "还想补充"}`}
                  onClick={() => {
                    if (isCurrent) practiceHeading.current?.focus();
                    else selectRound(i);
                  }}
                >
                  {isCurrent ? "正在补练" : hasPractice ? "查看补充对照" : "还想补充"}
                </Button>
              </div>
              <p className="whitespace-pre-wrap text-ink">{item.question}</p>
              <div className="rounded-md bg-sunken px-3 py-2">
                <p className="text-micro font-medium text-ink-soft">原回答（只读）</p>
                <p className="mt-1 whitespace-pre-wrap text-body text-ink">{answers[i]}</p>
              </div>
              <div className="space-y-1 rounded-md border border-line bg-surface px-3 py-2">
                <p className="font-medium text-ink">本地自检提示 · {check.question}</p>
                {check.duplicateOf !== null && (
                  <p className="rounded bg-warning-tint px-2 py-1 text-warning-on-tint">
                    本轮与第 {check.duplicateOf} 轮原回答内容重复，可以针对「{check.topic}」补充不同细节。
                  </p>
                )}
                <p>
                  {check.excerpt
                    ? <>线索摘录：<q className="text-ink">{check.excerpt}</q>（{check.status}）</>
                    : check.status}
                </p>
                <p>{check.hint}</p>
              </div>
            </li>
          );
        })}
      </ol>

      {selected !== null && activeQuestion && activeCheck && (
        <section
          aria-labelledby={`${practiceId}-heading`}
          className="min-w-0 space-y-3 rounded-lg border border-line-strong bg-surface p-4 [overflow-wrap:anywhere]"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h5 id={`${practiceId}-heading`} tabIndex={-1} ref={practiceHeading} className="text-body font-semibold text-ink">
              {editingPractice
                ? `局部重练 · 第 ${activeQuestion.step} 轮 · ${activeCheck.topic}`
                : `局部重练对照 · 第 ${activeQuestion.step} 轮 · ${activeCheck.topic}`}
            </h5>
            <Badge variant="neutral">本地自检 · 非 AI · 不再外发</Badge>
          </div>
          <p>
            切换轮次会保留各轮草稿，退出追问即清空。原回答保持只读，补练内容仅留在本页，不会发起第 4 轮请求。
          </p>

          {editingPractice ? (
            <>
              <div className="space-y-1.5 rounded-lg bg-primary-tint p-3 text-primary-on-tint">
                <p className="text-micro font-medium">沿用本轮问题</p>
                <p className="whitespace-pre-wrap text-body font-medium">{activeQuestion.question}</p>
                <p className="text-help">
                  <strong>本地自检引导</strong>　{activeCheck.question} {activeCheck.hint}
                </p>
              </div>
              <div className="rounded-md bg-sunken px-3 py-2">
                <p className="text-micro font-medium text-ink-soft">原回答（只读）</p>
                <p className="mt-1 whitespace-pre-wrap text-body text-ink">{activeOriginal}</p>
              </div>
              <Textarea
                id={`${practiceId}-draft`}
                label="补充重写（仅本页对照）"
                rows={4}
                value={draft}
                autoComplete="off"
                spellCheck={false}
                placeholder={`围绕「${activeCheck.topic}」重写这一段…`}
                counter={practiceCount + "/" + ANSWER_LIMIT}
                error={practiceOver ? "请精简到 600 字以内。" : undefined}
                help={draft && !practiceValid ? "请写一句具体补充。" : "空白不能提交，仅在本页对照。Ctrl + Enter 完成并对照。"}
                onChange={e => setDraft(e.target.value)}
                onKeyDown={event => {
                  if (event.nativeEvent.isComposing || event.keyCode === 229 || event.repeat) return;
                  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") {
                    event.preventDefault();
                    submitPractice();
                  }
                }}
              />
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="primary" disabled={!practiceValid} onClick={submitPractice}>
                  完成并对照
                </Button>
                <Button size="sm" variant="ghost" onClick={abandonEdit}>
                  {activeSaved ? "放弃本次修改" : "放弃补充"}
                </Button>
              </div>
            </>
          ) : activeSaved && (
            <>
              <div className="rounded-md bg-sunken px-3 py-2">
                <p className="text-micro font-medium text-ink-soft">
                  本轮问题（第 {activeQuestion.step} 轮 · {activeCheck.topic}）
                </p>
                <p className="mt-1 whitespace-pre-wrap text-ink">{activeQuestion.question}</p>
              </div>
              <div className="grid min-w-0 gap-3 sm:grid-cols-2">
                <div className="min-w-0 rounded-lg bg-sunken p-3">
                  <p className="text-micro font-medium text-ink-soft">原回答（只读）</p>
                  <p className="mt-1 whitespace-pre-wrap text-body text-ink">{activeOriginal}</p>
                </div>
                <div className="min-w-0 rounded-lg border border-primary bg-surface p-3">
                  <p className="text-micro font-medium text-primary">本次补练（仅本页）</p>
                  <p className="mt-1 whitespace-pre-wrap text-body text-ink">{activeSaved}</p>
                </div>
              </div>
              {comparison?.kind === "unchanged" ? (
                <p className="rounded-md bg-sunken p-3 text-ink">新旧两段文字完全相同，可以继续修改以补充新细节。</p>
              ) : comparison?.kind === "format" ? (
                <p className="rounded-md bg-sunken p-3 text-ink">仅调整了空格或标点，正文内容未变。</p>
              ) : comparison?.kind === "changed" ? (
                <div className="space-y-1 rounded-md bg-sunken p-3">
                  <p className="text-micro font-medium text-ink-soft">文字变化对照（仅标示增删，不评分）</p>
                  <p className="whitespace-pre-wrap text-body text-ink">
                    {comparison.parts.map((part, idx) =>
                      part.op === "keep" ? <span key={idx}>{part.text}</span>
                        : part.op === "remove"
                          ? <del key={idx} className="rounded-sm bg-danger-tint px-0.5 text-danger-on-tint line-through">{part.text}</del>
                          : <ins key={idx} className="rounded-sm bg-success-tint px-0.5 text-success-on-tint underline decoration-success decoration-2 underline-offset-2">{part.text}</ins>,
                    )}
                  </p>
                </div>
              ) : null}
              {updatedCheck && (
                <div className="space-y-1 rounded-md border border-line p-3">
                  <p className="font-medium text-ink">本次补练本地自检线索</p>
                  <p>
                    {updatedCheck.excerpt
                      ? <>线索摘录：<q className="text-ink">{updatedCheck.excerpt}</q>（{updatedCheck.status}）</>
                      : updatedCheck.status}
                  </p>
                  <p>{updatedCheck.hint}</p>
                </div>
              )}
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="primary" onClick={revisePractice}>继续修改</Button>
                <Button size="sm" variant="secondary" onClick={closePractice}>返回回顾</Button>
                <Button size="sm" variant="ghost" onClick={discardPractice}>放弃本轮补练</Button>
              </div>
            </>
          )}
        </section>
      )}
    </div>
  );
}

function SendPreview({ data, cancel, send }: { data: Preview; cancel: () => void; send: () => void }) {
  const [accepted, setAccepted] = useState(false);
  // 每次勾选只对本次预览有效。发送前同步消费，不能用旧按钮回调再次触发计费请求。
  const consent = useRef<Preview | null>(null);
  useEffect(() => () => { consent.current = null; }, []);
  function confirmOnce() {
    if (!accepted || consent.current !== data) return;
    consent.current = null;
    send();
  }
  const chatgpt = data.provider === "chatgpt-plan";
  return (
    <div className="min-w-0 space-y-3">
      <ModelBadge model={data} />
      {!chatgpt && <p>接收服务 https://api.deepseek.com</p>}
      <dl className="min-w-0 space-y-3 rounded-lg bg-sunken p-3 [overflow-wrap:anywhere]">
        {[["岗位要求", data.requirement], ["脱敏经历", data.experience],
          ...data.answers.map((answer, i) => ["第 " + (i + 1) + " 轮回答", answer])].map(([label, value]) => (
          <div key={label} className="min-w-0">
            <dt className="font-medium">{label}</dt>
            <dd className="whitespace-pre-wrap text-body text-ink [overflow-wrap:anywhere]">{value}</dd>
          </div>
        ))}
      </dl>
      <label className="flex items-start gap-2 text-ink">
        <input type="checkbox" checked={accepted} autoComplete="off" className="mt-1 shrink-0"
          onChange={event => {
            consent.current = event.target.checked ? data : null;
            setAccepted(event.target.checked);
          }} />
        <span>我已核对并脱敏，同意本次发送以上内容，{chatgpt ? "消耗 ChatGPT 套餐额度或积分。" : "支付 DeepSeek API 费用。"}</span>
      </label>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="primary" disabled={!accepted} onClick={confirmOnce}>确认发送并追问</Button>
        <Button size="sm" variant="ghost" onClick={() => { consent.current = null; cancel(); }}>返回修改</Button>
      </div>
    </div>
  );
}
