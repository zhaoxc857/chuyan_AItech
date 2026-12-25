"use client";

import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { LevelDots } from "./LevelDots";
import { AnswerWithHighlight } from "./AnswerWithHighlight";
import { EvidenceQuote } from "./Evidence";
import { notObservedReasonText } from "@/utils/errors";
import { codepointLength, isExactCodepointRange } from "@/utils/text";
import type { CriterionReceipt, EvidenceRef, Utterance } from "@/types/models";

export interface CriterionCardProps {
  criterion: CriterionReceipt;
  utterances?: Utterance[];
  sourcesLoading?: boolean;
  className?: string;
}

/** 证据区间相对于句段；校验后换算为已确认作答的码点区间。 */
function resolveSource(evidence: EvidenceRef, utterances: Utterance[]):
  { text: string; highlight: EvidenceRef } | { error: string } {
  const source = utterances.find((item) => item.utteranceId === evidence.utteranceId);
  if (!source) return { error: "暂时无法取得这条证据对应的作答原文。" };
  if (source.role !== "student" || (!source.confirmed && !source.confirmedAt)) {
    return { error: "这条引用未对应到已确认的学生作答，无法定位。" };
  }
  const segment = source.segments?.find((item) => item.segmentId === evidence.segmentId);
  if (!segment) return { error: "作答中没有对应句段，无法定位这条引用。" };
  if (!isExactCodepointRange(segment.text, evidence.startCp, evidence.endCp, evidence.quote)) {
    return { error: "证据短引与句段码点位置不一致，暂时无法定位。" };
  }

  let segmentStart = segment.startCp;
  if (segmentStart === undefined && segment.endCp === undefined) {
    // 旧回执没有句段偏移时，只接受在作答中唯一出现的完整句段。
    const index = source.text.indexOf(segment.text);
    if (index < 0 || source.text.indexOf(segment.text, index + 1) >= 0) {
      return { error: "句段在作答中无法唯一定位，请重新加载原文。" };
    }
    segmentStart = codepointLength(source.text.slice(0, index));
  }
  const segmentEnd = segment.endCp ?? (segmentStart === undefined ? undefined : segmentStart + codepointLength(segment.text));
  if (!isExactCodepointRange(source.text, segmentStart, segmentEnd, segment.text)) {
    return { error: "句段与完整作答的位置不一致，暂时无法定位。" };
  }
  return {
    text: source.text,
    highlight: {
      ...evidence,
      startCp: segmentStart! + evidence.startCp!,
      endCp: segmentStart! + evidence.endCp!,
    },
  };
}

/** 指标卡展示全部证据；无法校验时保留短引和错误说明，不提供错误定位。 */
export function CriterionCard({
  criterion,
  utterances = [],
  sourcesLoading = false,
  className,
}: CriterionCardProps): React.JSX.Element {
  const observed = criterion.status === "observed";

  return (
    <Card
      className={className}
      title={criterion.code}
      subtitle={criterion.finding ?? criterion.note ?? undefined}
      actions={
        <LevelDots
          level={criterion.level ?? null}
          state={observed ? "observed" : criterion.status === "not_applicable" ? "not_applicable" : "not_observed"}
        />
      }
    >
      {observed ? (
        <div className="space-y-5">
          {(criterion.evidence ?? []).map((evidence, index) => {
            const source = resolveSource(evidence, utterances);
            return (
              <div key={`${evidence.utteranceId}-${evidence.segmentId}-${index}`}>
                <p className="mb-2 text-help font-medium text-ink-soft">证据 {index + 1} · 已确认作答</p>
                {sourcesLoading ? (
                  <p className="text-help text-ink-soft" role="status">正在加载作答原文…</p>
                ) : "error" in source ? (
                  <p className="text-help text-ink-soft" role="status">{source.error}</p>
                ) : (
                  <AnswerWithHighlight text={source.text} evidence={source.highlight} />
                )}
                <div className="mt-3">
                  <EvidenceQuote sourceId={`${evidence.utteranceId} · ${evidence.segmentId}`}>
                    {evidence.quote}
                  </EvidenceQuote>
                </div>
                <p className="mt-2 text-micro font-mono text-ink-faint">
                  句段 {evidence.segmentId} · 句段内码点区间 [{evidence.startCp ?? "—"}, {evidence.endCp ?? "—"})
                </p>
              </div>
            );
          })}
          {criterion.stability ? (
            <p className="text-help text-ink-soft">
              主评 <span className="cs-numeric">{criterion.stability.primaryLevel}</span> / 复采{" "}
              <span className="cs-numeric">{criterion.stability.resampleLevel ?? "—"}</span>
              {criterion.stability.samples === 3 && (
                <> / 复评 <span className="cs-numeric">{criterion.stability.adjudicationLevel}</span> · 采信的两次评分</>
              )} ·{" "}
              {criterion.stability.agreement === "exact" ? "一致" : criterion.stability.agreement === "within_tolerance" ? "在容差内" : "不一致（已按规则处理）"}
            </p>
          ) : null}
        </div>
      ) : (
        <div className="space-y-3">
          <Badge variant={criterion.status === "not_applicable" ? "neutral" : "warning"}>
            {criterion.status === "not_applicable" ? "不适用" : "未观察到"}
          </Badge>
          <p className="text-body text-ink-soft">
            {notObservedReasonText(criterion.notObservedReason)}
            {criterion.note ? `——${criterion.note}` : ""}
          </p>
          <p className="text-help text-ink-faint">未观察到不计入低分，也不会把该维度算成 0 分；补做测量比下结论更可靠。</p>
        </div>
      )}
      {criterion.action ? (
        <p className="mt-4 text-body text-ink-soft"><strong className="font-semibold text-ink">下一步：</strong>{criterion.action}</p>
      ) : null}
      {criterion.example ? (
        <p className="mt-3 text-body text-ink-soft"><strong className="font-semibold text-ink">示范表达：</strong>{criterion.example}</p>
      ) : null}
    </Card>
  );
}
