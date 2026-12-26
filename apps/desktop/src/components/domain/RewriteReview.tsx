"use client";

import { useEffect, useRef, useState } from "react";
import { api, ApiError } from "@/api/client";
import { ChatGPTUsage } from "@/components/domain/ChatGPTUsage";
import { Button } from "@/components/ui/Button";
import { isDeepSeekModel, isDisplayableByokModel, modelIssueMessage, publicModelLabel } from "@/lib/actor-source";
import { auth } from "@/stores/auth";
import { coachFor } from "@/lib/training-coach";
import { CRITERION_NAMES } from "@/lib/practice-tips";
import type { components } from "@/types/api";
import { codepointLength, sliceByCodepoints } from "@/utils/text";
import { EvidenceMark } from "./Evidence";
import { plainFeedback, ReportFinding } from "./ReportFinding";

type Citation = { quote: string; startCp?: number; endCp?: number };
export type ReviewContext = {
  sessionId: string; utteranceId: string; accountId: string; question: string;
  originalQuotes: Citation[];
};
type Plan = components["schemas"]["RewritePlan"];
type Result = components["schemas"]["RewriteReviewResult"];
type ReviewState =
  | { kind: "idle" | "loading" | "sending" }
  | { kind: "confirm"; plan: Plan }
  | { kind: "error"; message: string; usage?: boolean }
  | { kind: "done"; result: Result };

function providerLabel(source: Plan | Result) {
  if (source.provider === "chatgpt-plan") return "ChatGPT 订阅";
  return source.deepseek === true ? "DeepSeek API" : "OpenAI 兼容接口";
}

function validPlan(plan: Plan) {
  if (!/^[a-f0-9]{64}$/.test(plan.planId)) return false;
  if (plan.deepseek !== undefined && (plan.deepseek !== true || plan.provider !== "openai-compatible" ||
      plan.serviceOrigin !== "https://api.deepseek.com" || !isDeepSeekModel(plan.modelId))) return false;
  if (plan.provider === "chatgpt-plan") {
    return plan.serviceOrigin === undefined && publicModelLabel(plan.modelId) !== "型号未记录";
  }
  if (plan.provider !== "openai-compatible" || !isDisplayableByokModel(plan.modelId) || !plan.serviceOrigin) return false;
  try {
    const url = new URL(plan.serviceOrigin);
    // 仅显示规范化的来源，绝不回显用户信息、路径、查询或片段。
    if (url.origin !== plan.serviceOrigin || url.port === "0") return false;
    const loopback = ["localhost", "[::1]"].includes(url.hostname) || /^127(?:\.\d{1,3}){3}$/.test(url.hostname);
    return url.protocol === "https:" || (url.protocol === "http:" && loopback);
  } catch {
    return false;
  }
}

function reviewIssue(error: unknown, plan?: Plan) {
  if (!plan || !(error instanceof ApiError) || error.code !== "PROVIDER_UNAVAILABLE") return;
  const issue = error.details?.find(detail => detail.field === "provider")?.issue;
  if (typeof issue !== "string" || (issue === "deepseek_balance" && !plan.deepseek) ||
      (issue.startsWith("chatgpt_") && plan.provider !== "chatgpt-plan") ||
      (issue.startsWith("api_") && plan.provider !== "openai-compatible")) return;
  return issue;
}

function reviewError(error: unknown, sent: boolean) {
  if (error instanceof ApiError) {
    if (error.code === "CONSENT_REQUIRED") return sent
      ? "授权已变更，未显示复评结果。本次请求可能已产生用量。"
      : "请先在账号页核对外部模型使用授权。";
    if (!sent && error.status === 503 && !error.retryable) return "暂无可用的评审模型。请在账号页配置模型。";
    if (error.code === "STALE_REVISION") return "登录、授权或模型已发生变化，请重新确认。本次请求可能已产生用量。";
    if (error.code === "RATE_LIMITED") return "本场已有复评在进行，未重复发送。请稍后再确认。";
  }
  return sent ? "未取得复评结果。本次请求可能已产生用量，再试前请重新核对模型和费用。"
    : "暂时无法读取本机评审配置，未发送新稿。请检查本机连接和账号中的评审模型。";
}

function draftText(draft: string) {
  return draft.replace(/\r\n?/g, "\n").normalize("NFC").trim();
}

function validResult(result: Result, plan: Plan, code: string, draft: string) {
  if (result.provider !== plan.provider || result.deepseek !== plan.deepseek ||
      result.modelId !== plan.modelId || result.criterionCode !== code ||
      typeof result.finding !== "string" || !result.finding.trim() ||
      typeof result.action !== "string" || !result.action.trim()) return false;
  if (result.status === "not_observed") return !result.quote;
  return result.status === "observed" && typeof result.quote === "string" &&
    result.quote.trim().length > 0 && draftText(draft).includes(result.quote);
}

// 复评只返回短引。新稿中重复出现时可以核对文字，却不能推断模型指向哪一处。
function draftCitation(text: string, quote: string): Citation {
  const index = text.indexOf(quote);
  if (index < 0 || index !== text.lastIndexOf(quote)) return { quote };
  const startCp = codepointLength(text.slice(0, index));
  return { quote, startCp, endCp: startCp + codepointLength(quote) };
}

function Quote({ text, citation, expanded }: { text: string; citation: Citation; expanded?: boolean }) {
  const { quote, startCp, endCp } = citation;
  const { before, target, after } = sliceByCodepoints(text, startCp, endCp);
  const left = Array.from(before);
  const right = Array.from(after);
  return (
    <div className="min-w-0 space-y-1">
      <blockquote className="whitespace-pre-wrap border-l-2 border-primary pl-3 text-body text-ink">“{quote}”</blockquote>
      {startCp === undefined ? (
        <p>这段话在新稿中多次出现，无法确认具体位置。</p>
      ) : target === quote && (before || after) ? (
        <details open={expanded}>
          <summary className="cursor-pointer py-1 font-medium text-primary">查看上下文</summary>
          <p className="whitespace-pre-wrap leading-relaxed">
            {left.length > 32 && "…"}{left.slice(-32).join("")}
            <EvidenceMark>{target}</EvidenceMark>
            {right.slice(0, 32).join("")}{right.length > 32 && "…"}
          </p>
        </details>
      ) : null}
    </div>
  );
}

function EvidenceComparison({ original, originalQuotes, draft, result }: {
  original: string; originalQuotes: Citation[]; draft: string; result: Result;
}) {
  const text = draftText(draft);
  const quote = result.status === "observed" ? result.quote : undefined;
  const same = quote && originalQuotes.some(ref => ref.quote === quote);
  return (
    <>
      <div role="group" aria-label="同一指标的证据对照" className="grid min-w-0 gap-2 sm:grid-cols-2">
        <section aria-label="原答引文" className="min-w-0 space-y-2 rounded-md bg-surface p-3">
          <h5 className="font-semibold text-ink">原答引文</h5>
          {originalQuotes.map(ref => <Quote key={`${ref.startCp}:${ref.endCp}`} text={original} citation={ref} />)}
        </section>
        <section aria-label="新稿引文" className="min-w-0 space-y-2 rounded-md bg-surface p-3">
          <h5 className="font-semibold text-ink">新稿引文</h5>
          {quote
            ? <Quote text={text} citation={draftCitation(text, quote)} expanded />
            : <p className="font-medium text-ink">本次没有可单独核对的新稿引文。</p>}
        </section>
      </div>
      <p>{same ? "两稿有一处引文相同，请核对新稿是否补充了具体信息。" : "原答引文来自本轮报告。模型只评新稿，请对照同一指标自行核对。"}</p>
    </>
  );
}

type Support = { sentences: string[]; selected: number };

function ReviewFollowUp({ draft, result, support, onEdit }: {
  draft: string; result: Result; support?: Support; onEdit: (cursor?: number) => void;
}) {
  const quote = result.status === "observed" ? result.quote : undefined;
  const text = draftText(draft);
  const unique = quote && text.indexOf(quote) === text.lastIndexOf(quote);
  // 编辑器用原文的 UTF-16 下标。归一化前后无法唯一对应时，只回到编辑器。
  const raw = draft.replace(/\r\n?/g, "\n");
  const cursor = unique && raw.trim() === text ? raw.indexOf(quote) + quote.length : undefined;
  const sentence = unique && support
    ? support.sentences.findIndex(value => draftText(value).includes(quote)) : -1;
  return (
    <>
      <div role="status" className="space-y-1 rounded-md bg-surface p-3">
        {support && (
          <>
            <p className="font-semibold text-ink">
              {!quote ? `回到你选的第 ${support.selected + 1} 句，自己核对这项做法。`
                : sentence < 0 ? "这段引文无法对应到唯一的一句，请结合上下文核对。"
                : sentence === support.selected ? `你和 AI 都选中了第 ${sentence + 1} 句。再看看它说得够不够具体。`
                : `你选了第 ${support.selected + 1} 句，AI 引用了第 ${sentence + 1} 句。哪句更能回应对方？`}
            </p>
            {sentence !== support.selected && <blockquote className="max-h-32 overflow-auto whitespace-pre-wrap">你选的原话 “{support.sentences[support.selected]}”</blockquote>}
          </>
        )}
        <p><strong className="mr-2 text-ink">对方可能想问</strong>{coachFor(result.criterionCode).listener}</p>
      </div>
      <p>返回编辑框会保留反馈。修改新稿、切换指标或收起改写区会清空这次反馈。</p>
      <Button size="sm" onClick={() => onEdit(cursor)}>
        {cursor === undefined ? "继续修改新稿" : "定位到新稿引文末尾"}
      </Button>
    </>
  );
}

// 只在点击时访问服务。新稿、轮次、账号或目标变化时，父组件会卸载这份确认和反馈。
export function RewriteReview({ context, criterionCode, original, draft, support, onEdit }: {
  context: ReviewContext; criterionCode: string; original: string; draft: string;
  support?: Support; onEdit: (cursor?: number) => void;
}) {
  const [state, setState] = useState<ReviewState>({ kind: "idle" });
  const active = useRef<AbortController | null>(null);
  useEffect(() => () => active.current?.abort(), []);

  function cancel() {
    active.current?.abort();
    active.current = null;
    setState({ kind: "idle" });
  }

  async function request(plan?: Plan) {
    if (active.current || auth.getPrincipal()?.id !== context.accountId) return;
    const controller = new AbortController();
    active.current = controller;
    const current = () => !controller.signal.aborted && auth.getPrincipal()?.id === context.accountId;
    setState({ kind: plan ? "sending" : "loading" });
    try {
      if (!plan) {
        const config = await api.rewritePlan(context.sessionId, controller.signal);
        if (!current()) return;
        if (!validPlan(config)) {
          setState({ kind: "error", message: "无法核实评审模型，未发送新稿。请检查账号中的模型设置。" });
          return;
        }
        setState({ kind: "confirm", plan: config });
        return;
      }
      const result = await api.reviewRewrite(context.sessionId, {
        planId: plan.planId, utteranceId: context.utteranceId, criterionCode, draft, confirmCost: true,
      }, controller.signal);
      if (!current()) return;
      setState(validResult(result, plan, criterionCode, draft)
        ? { kind: "done", result }
        : { kind: "error", message: "复评来源、指标或新稿引文无法核验，已隐藏反馈。本次请求可能已产生用量。" });
    } catch (error) {
      if (!current()) return;
      const issue = reviewIssue(error, plan);
      const reason = modelIssueMessage(issue);
      setState(reason
        ? { kind: "error", message: reason + "本次可能已产生用量，未自动重发。", usage: issue === "chatgpt_usage_limit" }
        : { kind: "error", message: reviewError(error, !!plan) });
    } finally {
      if (active.current === controller) active.current = null;
    }
  }

  return (
    <section aria-label="AI 复评新稿" className="min-w-0 space-y-2 border-t border-line pt-3 [overflow-wrap:anywhere]">
      {state.kind === "error" && (
        <p role="alert">{state.message} {state.usage ? <ChatGPTUsage /> :
          <a className="font-medium text-primary underline" href="/account#model-connections">设置 AI 评审模型</a>}</p>
      )}
      {(state.kind === "idle" || state.kind === "error") && (
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" onClick={() => void request()}>AI 复评新稿</Button>
          <span>先核对评审模型和费用，确认后才发送新稿。</span>
        </div>
      )}
      {(state.kind === "loading" || state.kind === "sending") && (
        <div className="flex flex-wrap items-center gap-2">
          <p role="status">{state.kind === "loading" ? "正在读取评审模型配置…" : "正在复评新稿。停止等待仍可能产生用量。"}</p>
          <Button size="sm" variant="ghost" onClick={cancel}>停止等待</Button>
        </div>
      )}
      {state.kind === "confirm" && (
        <>
          <p role="status" className="text-body font-semibold text-ink">{providerLabel(state.plan)} · {state.plan.modelId}</p>
          {state.plan.provider === "chatgpt-plan" && <ChatGPTUsage />}
          {state.plan.serviceOrigin && <p>接收服务 <strong className="text-ink">{state.plan.serviceOrigin}</strong></p>}
          <p>确认后将向上述模型发送本轮问题、新稿和 {criterionCode} 单项评分标准，
            {state.plan.provider === "chatgpt-plan" ? "会消耗套餐额度。" : "会产生 API 费用。"}</p>
          <div className="grid min-w-0 gap-2 sm:grid-cols-2">
            {([["本轮问题", context.question], ["待发送的新稿", draftText(draft)]] as const).map(([label, text]) => (
              <div key={label} className="min-w-0 rounded-md bg-surface p-3">
                <p className="mb-1 font-semibold text-ink">{label}</p>
                <blockquote aria-label={label} className="max-h-40 overflow-auto whitespace-pre-wrap border-l-2 border-primary pl-3 text-ink">{text}</blockquote>
              </div>
            ))}
          </div>
          <p>个性化追问可能含简历片段。请核对题面和新稿，含敏感信息时请取消复评。</p>
          <p>不另附原答、其他轮次、音频、简历文件或完整报告。本平台不保存新稿和复评结果，不改变原分。</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="primary" onClick={() => void request(state.plan)}>确认发送并复评</Button>
            <Button size="sm" variant="ghost" onClick={cancel}>取消复评</Button>
          </div>
        </>
      )}
      {state.kind === "done" && (
        <div className="min-w-0 space-y-3 rounded-md bg-sunken p-3">
          <div role="status">
            <h4 className="text-body font-semibold text-ink">单项练习反馈 · {criterionCode} {CRITERION_NAMES[criterionCode]}</h4>
            <p>{providerLabel(state.result)} · {state.result.modelId} · 本次练习不计分</p>
          </div>
          <EvidenceComparison original={original} originalQuotes={context.originalQuotes} draft={draft} result={state.result} />
          <div>
            <ReportFinding finding={state.result.finding} action={state.result.action} label="新稿点评" showOriginal
              evidence={state.result.quote ? [{ quote: state.result.quote }] : []} />
          </div>
          <p><strong className="mr-2 text-ink">待补信息与建议</strong>{plainFeedback(state.result.action)}</p>
          <ReviewFollowUp draft={draft} result={state.result} support={support} onEdit={onEdit} />
        </div>
      )}
    </section>
  );
}
