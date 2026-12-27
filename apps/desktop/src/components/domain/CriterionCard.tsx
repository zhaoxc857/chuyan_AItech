"use client";

import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { LevelDots } from "./LevelDots";
import { AnswerWithHighlight } from "./AnswerWithHighlight";
import { EvidenceQuote } from "./Evidence";
import { plainFeedback, ReportFinding } from "./ReportFinding";
import { notObservedReasonText, reportNote } from "@/utils/errors";
import { resolveSource } from "@/lib/answer-evidence";
import type { CriterionReceipt, TurnSummary, Utterance } from "@/types/models";

export interface CriterionCardProps {
  criterion: CriterionReceipt;
  dimensionName?: string;
  externalJudge?: boolean;
  utterances?: Utterance[];
  turns?: TurnSummary[];
  sourcesLoading?: boolean;
  className?: string;
}

/** 指标卡展示全部证据；无法校验时保留短引和错误说明，不提供错误定位。 */
export function CriterionCard({
  criterion,
  dimensionName,
  externalJudge = false,
  utterances = [],
  turns,
  sourcesLoading = false,
  className,
}: CriterionCardProps): React.JSX.Element {
  const observed = criterion.status === "observed";
  const disputed = criterion.notObservedReason === "rater_disagreement";
  const note = reportNote(criterion.note);
  const sample = criterion.stability;
  // 历史报告的 exact 只描述当时采纳的一对。保留当时的结果和全部记录。
  const levels = sample ? [sample.primaryLevel, sample.resampleLevel, sample.adjudicationLevel] : [];
  const extreme = levels.includes(1) && levels.includes(5);

  return (
    <Card
      className={className}
      title={criterion.code}
      subtitle={dimensionName}
      actions={
        <LevelDots
          level={criterion.level ?? null}
          state={observed ? "observed" : criterion.status === "not_applicable" ? "not_applicable" : "not_observed"}
        />
      }
    >
      {observed ? (
        <div className="space-y-5">
          {criterion.finding || note ? (
            <div className="text-body text-ink-soft">
              <ReportFinding finding={criterion.finding || note || ""} evidence={criterion.evidence}
                turns={turns} showOriginal
                action={criterion.action} label={externalJudge && criterion.finding ? "AI 评语" : "观察结果"} />
            </div>
          ) : null}
          {(criterion.evidence ?? []).map((evidence, index) => {
            const source = resolveSource(evidence, utterances);
            const verified = !sourcesLoading && "highlight" in source;
            return (
              <div key={`${evidence.utteranceId}-${evidence.segmentId}-${index}`}>
                <p className="mb-2 text-help font-medium text-ink-soft">
                  证据 {index + 1} · {verified ? "已确认作答" : "原文待核对"}
                </p>
                {sourcesLoading ? (
                  <p className="text-help text-ink-soft" role="status">正在加载作答原文…</p>
                ) : "error" in source ? (
                  <p className="text-help text-ink-soft" role="status">{source.error}</p>
                ) : (
                  <AnswerWithHighlight text={source.text} evidence={source.highlight} />
                )}
                <div className="mt-3">
                  <EvidenceQuote sourceId={verified ? "你的原话" : "报告所引文字"}>
                    {evidence.quote}
                  </EvidenceQuote>
                </div>
                <details className="mt-2 break-words text-help text-ink-soft">
                  <summary className="cursor-pointer">查看引用位置</summary>
                  <p className="mt-1 cs-numeric">作答 {evidence.utteranceId} · 句段 {evidence.segmentId}</p>
                  {evidence.startCp != null && evidence.endCp != null ? (
                    <p>句段中的字符范围 [{evidence.startCp}, {evidence.endCp})，从 0 开始计数。</p>
                  ) : null}
                </details>
              </div>
            );
          })}
          {criterion.stability ? (
            <details className="text-help text-ink-soft">
              <summary className="cursor-pointer">
                {criterion.stability.samples === 3 ? "查看三次评分" : "查看记录的两次评分"} ·{" "}
                {extreme ? "曾同时出现 1 级和 5 级，保留原报告等级，请核对原话"
                  : criterion.stability.agreement === "exact" ? "采纳的两次等级相同"
                  : criterion.stability.agreement === "within_tolerance" ? "采纳的两次评分差异在允许范围内"
                    : "评分存在分歧"}
              </summary>
              <p className="mt-2 cs-numeric">
                {criterion.stability.primaryLevel == null ? "首次未给出有效等级" : `首次 ${criterion.stability.primaryLevel} 级`} ·{" "}
                {criterion.stability.resampleLevel == null ? "第二次未给出有效等级" : `第二次 ${criterion.stability.resampleLevel} 级`}
                {criterion.stability.samples === 3 && criterion.stability.adjudicationLevel != null
                  ? ` · 追加复评 ${criterion.stability.adjudicationLevel} 级` : ""}
              </p>
            </details>
          ) : null}
        </div>
      ) : (
        <div className="space-y-3">
          <Badge variant={criterion.status === "not_applicable" ? "neutral" : "warning"}>
            {criterion.status === "not_applicable" ? "不适用" : disputed ? "暂未定级" : "未观察到"}
          </Badge>
          <p className="text-body text-ink-soft">
            {criterion.status === "not_applicable"
              ? "这道题不考察这一项。"
              : notObservedReasonText(criterion.notObservedReason)}
          </p>
          {note ? <p className="text-help text-ink-soft">{note}</p> : null}
          {criterion.status === "not_observed" ? (
            <p className="text-help text-ink-soft">这一项不计零分。</p>
          ) : null}
        </div>
      )}
      {observed && (criterion.action || criterion.example) ? (
        <div className="mt-4 space-y-2 rounded-md bg-sunken p-4">
          {criterion.action ? (
            <div>
              <p className="text-help font-semibold text-ink">下次试试</p>
              <p className="mt-1 text-body text-ink-soft">{plainFeedback(criterion.action)}</p>
            </div>
          ) : null}
          {criterion.example ? (
            <div>
              <p className="text-help font-semibold text-ink">改写参考</p>
              <p className="mt-1 text-body text-ink-soft">{plainFeedback(criterion.example)}</p>
            </div>
          ) : null}
        </div>
      ) : null}
    </Card>
  );
}
