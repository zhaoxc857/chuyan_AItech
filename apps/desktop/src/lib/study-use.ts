import type { ProgressResponse, Report, SessionDetail, StudyFormId } from "@/types/models";

export type StudyContext = Pick<SessionDetail, "controlledMode" | "studyArm" | "timepoint" | "formId">;

/** 对应 research/receipt_importer.py 的两套核心卷。最终准入只能由导入端核对整组回执。 */
export function studyForm(stableKey?: string | null): StudyFormId | "" {
  const key = stableKey?.toLowerCase();
  if (key === "i01" || key === "c01") return "form_a";
  if (key === "i02" || key === "p01") return "form_b";
  return "";
}

/** 仅在受控设置、受控报告或用户打开研究导出时显示。 */
export function studyUse(
  key: string,
  judge: string | undefined,
  context: StudyContext | null,
  report?: Report,
): string {
  const reasons: string[] = [];
  if (judge === "mock") reasons.push("模拟评分仅供演示");
  if (judge === "chatgpt-plan") reasons.push("当前研究流程不接受 ChatGPT 套餐评审");
  if (report?.comparisonKey.scriptFallbackUsed) reasons.push("部分追问使用了预设话术");
  if (report && report.quality !== "complete") reasons.push("报告未覆盖全部必需维度");
  if (context?.controlledMode === false) reasons.push("本次未开启受控施测");
  if (context?.controlledMode) {
    if (context.timepoint !== "T0" && context.timepoint !== "T4") reasons.push("本次为日常施测");
    if (context.studyArm !== "control" && context.studyArm !== "intervention") reasons.push("尚未指定研究分组");
    const form = studyForm(key);
    if (!form) reasons.push("该任务不属于前后测等值卷");
    else if (context.formId !== form) reasons.push(`该任务属于等值卷 ${form === "form_a" ? "A" : "B"}，当前卷别不匹配`);
  }
  if (reasons.length) {
    return `${reasons.join("，")}。${report ? "导出回执也不能纳入正式研究。" : "仍可练习，但按当前设置不能纳入正式研究。"}`;
  }
  if (judge !== "openai-compatible") {
    return "尚未确认评审来源。正式研究只接受符合要求的 API 评审，请核对模型连接。";
  }
  if (report && (!context?.controlledMode || report.comparisonKey.scriptFallbackUsed !== false ||
      [report.generatedBy?.judgeModelId, report.generatedBy?.providerProfileId, report.generatedBy?.scorerPolicyVersion]
        .some(value => !value?.trim() || /^(unknown|\[redacted\])$/i.test(value.trim())))) {
    return "施测或评审信息不足，暂不能确认研究资格。导出回执后仍需核验。";
  }
  return "正式研究仍需核验前后测两套卷、完整评分和一致的评审配置。使用预设话术补救的记录不能纳入。";
}

/** 成长曲线按服务端返回的实际分组标注，不能用来源、总分或研究资格推断是否已纳入。 */
export function growthUse(report: Report, progress: ProgressResponse | null): string {
  const excluded = progress?.incomparable?.filter(item => item.sessionId === report.sessionId) ?? [];
  if (report.comparisonKey.scriptFallbackUsed || excluded.some(item => item.reason === "script_fallback_affected")) {
    return "有些追问使用了预设话术，本次分数不纳入成长曲线。";
  }
  if (report.quality !== "complete") return "本次评分不完整，可以回看评语，暂不纳入成长曲线。";
  if (excluded.length) return "本次未纳入成长曲线。可在成长页查看原因。";
  const source = progress?.series?.find(group =>
    group.points.some(point => point.sessionId === report.sessionId),
  )?.assessmentMode;
  if (source === "simulated") return "本次仅在模拟曲线中展示。";
  if (source === "external") return progress?.baseline?.sessionId === report.sessionId
    ? "本次是你的个人成长基线，可与同组后续练习比较。"
    : "本次已纳入个人成长曲线，可与同组练习比较。";
  return "";
}
