import { ApiError } from "@/api/client";
import { jsonSaveError } from "@/lib/download";
import { auth } from "@/stores/auth";
import type { MeResponse } from "@/types/models";
import { errorGuidance } from "@/utils/errors";

const message = "研究回执需要单独授权。请确认当前版本的研究采集同意，再手动导出。拒绝不影响练习和个人报告。";

export function hasResearchConsent(principal: MeResponse | null, error?: unknown): boolean {
  if (error instanceof ApiError && error.code === "CONSENT_REQUIRED") return false;
  const record = principal?.consents.find(c => c.purpose === "research_participation");
  return !!record?.granted && !!record.noticeVersion && record.noticeVersion === principal?.retention.noticeVersion;
}

// 发请求与交给本地文件保存之前，分别核对当前主体，避免沿用旧回调里的授权。
export function checkResearchConsent(owner: string | undefined, error?: unknown): void {
  const principal = auth.getPrincipal();
  if (!owner || !principal || principal.id !== owner || !hasResearchConsent(principal, error)) {
    throw new ApiError(403, "CONSENT_REQUIRED", message, "research-consent", false);
  }
}

export function receiptErrorMessage(error: unknown): string {
  if (!(error instanceof ApiError)) return jsonSaveError(error);
  return error.code === "CONSENT_REQUIRED" ? message : error.message + errorGuidance(error.code);
}
