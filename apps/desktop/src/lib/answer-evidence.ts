import { codepointLength, isExactCodepointRange } from "@/utils/text";
import type { EvidenceRef, Utterance } from "@/types/models";

/** 证据区间相对于句段；校验后换算为已确认作答的码点区间。 */
export function resolveSource(evidence: EvidenceRef, utterances: Utterance[]):
  { text: string; highlight: EvidenceRef } | { error: string } {
  const matches = utterances.filter((item) => item.utteranceId === evidence.utteranceId);
  if (matches.length !== 1) return { error: "暂时无法取得这条证据对应的作答原文。" };
  const source = matches[0];
  if (source.role !== "student" || source.confirmed === false || (!source.confirmed && !source.confirmedAt)) {
    return { error: "这条引用未对应到已确认的学生作答，无法定位。" };
  }
  const segments = source.segments?.filter((item) => item.segmentId === evidence.segmentId);
  if (!segments?.length) return { error: "作答中没有对应句段，无法定位这条引用。" };
  if (segments.length > 1) return { error: "作答中存在重复的句段编号，无法定位这条引用。" };
  const segment = segments[0];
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
