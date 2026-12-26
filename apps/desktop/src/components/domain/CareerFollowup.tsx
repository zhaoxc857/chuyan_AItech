"use client";

import { useEffect, useRef, useState } from "react";
import { api, ApiError, canManageModelConnection } from "@/api/client";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Input, Textarea } from "@/components/ui/Field";
import { isDeepSeekModel, publicModelLabel } from "@/lib/actor-source";
import { countCodePoints } from "@/lib/answer-counter";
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

const topics = ["个人贡献", "证据", "例外情形"];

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

function ModelBadge({ model }: { model: Model }) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <Badge variant="primary">{model.provider === "chatgpt-plan" ? "ChatGPT 订阅" : "DeepSeek API"}</Badge>
      <span className="min-w-0 text-help text-ink-soft">{model.modelId}</span>
    </div>
  );
}

// 只接收选中的技能名称，不接收简历、匹配引文、岗位全文或本地演练回答。
export function CareerFollowup({ skill }: { skill: string }) {
  const { principal } = useAuth();
  const { mode } = useSettings();
  const [open, setOpen] = useState(false);
  const local = mode === "live" && principal?.kind === "account" && canManageModelConnection();
  const enabled = local && authorized(principal);
  return (
    <section aria-label="AI 岗位追问" className="min-w-0 space-y-3 border-t border-line pt-4 text-help text-ink-soft [overflow-wrap:anywhere]">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-body font-semibold text-ink">AI 岗位追问</h3>
          <p className="mt-1">三轮面试 · 个人贡献、证据、例外情形</p>
        </div>
        {enabled && <Button size="sm" aria-expanded={open} onClick={() => setOpen(!open)}>
          {open ? "退出并清空追问" : "开启 AI 追问"}
        </Button>}
      </div>
      {!local ? <p>登录本机正式账号后可选用 ChatGPT 订阅或 DeepSeek API。</p>
        : !enabled ? <p>请先到<a className="text-primary underline" href="/account">账号设置</a>核对训练告知和文本外发授权。</p>
        : <>
          <p>每轮预览确认后才会外发，消耗套餐额度或产生 API 费用。不计入标准成绩和研究记录。</p>
          {open && <Interview accountId={principal.id} skill={skill} />}
        </>}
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
  const done = answers.length === topics.length;
  const last = current?.step === topics.length;
  const text = current ? draft : experience;
  const length = countCodePoints(text);
  const requirementLength = countCodePoints(requirement);
  const valid = requirement.trim() && requirementLength <= 240 && text.trim() && length <= 600;
  const editing = state.kind === "editing" || state.kind === "error";

  useEffect(() => () => active.current?.abort(), []);
  useEffect(() => {
    title.current?.focus({ preventScroll: true });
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
    if (active.current || !valid || done || last || !sameAccount()) return;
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
          typeof result.question !== "string" || !result.question.trim() || countCodePoints(result.question) > 400) {
        setState({ kind: "error", message: "无法核实问题、轮次或模型，已隐藏回复。本次可能已产生用量。" });
        return;
      }
      setAnswers(input.answers);
      setQuestions([...questions, result]);
      setDraft("");
      setState({ kind: "editing" });
    } catch (error) {
      if (!relevant()) return;
      const reason = error instanceof ApiError && error.code === "CONSENT_REQUIRED" ? "请核对训练告知和文本外发授权。"
        : error instanceof ApiError && error.code === "STALE_REVISION" ? "账号或模型已变更，请重新预览。"
        : "暂未取得追问，请核对模型连接。";
      setState({ kind: "error", message: confirmed ? reason + "本次可能已产生用量，未自动重发。"
        : "暂时无法读取对话模型，本轮尚未发送。" });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  return (
    <div className="min-w-0 space-y-3">
      <p>追问内容仅在本页临时显示。切换岗位要求或离开会清空追问。</p>
      <h4 tabIndex={-1} ref={title} className="text-body font-semibold text-ink">
        {done ? "三轮问答回顾" : state.kind === "preview" ? "发送预览 · " + topics[questions.length]
          : current ? "第 " + current.step + " 轮 · " + topics[answers.length] : "准备一段脱敏经历"}
      </h4>
      {done ? (
        <>
          <p>最后一轮回答只在本页回看。请核对分工是否清楚、证据能否验证，以及遇到例外时如何调整。</p>
          <ol className="divide-y divide-line rounded-lg border border-line">
            {questions.map((item, i) => (
              <li key={item.step} className="space-y-2 p-3">
                <strong className="text-ink">{item.step} · {topics[i]}</strong>
                <ModelBadge model={item} />
                <p className="whitespace-pre-wrap">{item.question}</p>
                <p className="whitespace-pre-wrap text-body text-ink">{answers[i]}</p>
              </li>
            ))}
          </ol>
        </>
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
              counter={requirementLength + "/240"} error={requirementLength > 240 ? "请精简到 240 字以内。" : undefined}
              onChange={e => setRequirement(e.target.value)} />
          )}
          <Textarea label={current ? "本轮回答" : "脱敏经历"} rows={4} value={text} autoComplete="off" spellCheck={false}
            placeholder={current ? "结合实际经历回答…" : "只写一个相关片段，例如你独立核对了哪些数据、发现了什么。"}
            help={last ? "最后一轮只在本页回顾，不再发送。" : "请移除姓名、联系方式、客户信息和机密内容。不会自动附上简历。"}
            counter={length + "/600"} error={length > 600 ? "请精简到 600 字以内。" : undefined}
            onChange={e => (current ? setDraft : setExperience)(e.target.value)} />
          {state.kind === "error" && <p role="alert">{state.message} <a className="text-primary underline" href="/account#model-connections">检查账号设置</a></p>}
          <Button size="sm" disabled={!valid} onClick={() => {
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

function SendPreview({ data, cancel, send }: { data: Preview; cancel: () => void; send: () => void }) {
  const [accepted, setAccepted] = useState(false);
  const chatgpt = data.provider === "chatgpt-plan";
  return (
    <div className="space-y-3">
      <ModelBadge model={data} />
      {!chatgpt && <p>接收服务 https://api.deepseek.com</p>}
      <dl className="space-y-3 rounded-lg bg-sunken p-3">
        {[["岗位要求", data.requirement], ["脱敏经历", data.experience],
          ...data.answers.map((answer, i) => ["第 " + (i + 1) + " 轮回答", answer])].map(([label, value]) => (
          <div key={label}>
            <dt className="font-medium">{label}</dt>
            <dd className="whitespace-pre-wrap text-body text-ink">{value}</dd>
          </div>
        ))}
      </dl>
      <label className="flex items-start gap-2 text-ink">
        <input type="checkbox" checked={accepted} autoComplete="off" className="mt-1 shrink-0"
          onChange={event => setAccepted(event.target.checked)} />
        <span>我已核对并脱敏，同意本次发送以上内容，{chatgpt ? "消耗 ChatGPT 套餐额度或积分。" : "支付 DeepSeek API 费用。"}</span>
      </label>
      <div className="flex flex-wrap gap-2">
        <Button size="sm" variant="primary" disabled={!accepted} onClick={send}>确认发送并追问</Button>
        <Button size="sm" variant="ghost" onClick={cancel}>返回修改</Button>
      </div>
    </div>
  );
}
