/**
 * 业务模型别名：从 api.ts（OpenAPI 生成结构）派生，供页面与组件直接引用。
 * 修改 api.ts 的结构后这里自动跟随；不要在这里手改字段。
 *
 * 重新生成：`pnpm gen:types`（openapi-typescript 7，源为 contracts/openapi/v1.json）。
 */
import type { components } from "./api";

export type ErrorEnvelope = components["schemas"]["ErrorEnvelope"];
export type ErrorCode = components["schemas"]["ErrorCode"];
export type SessionState = components["schemas"]["SessionState"];
export type TurnState = components["schemas"]["TurnState"];
export type RoleMode = components["schemas"]["RoleMode"];
export type Quality = components["schemas"]["Quality"];
export type CriterionStatus = components["schemas"]["CriterionStatus"];
export type DimensionStatus = components["schemas"]["DimensionStatus"];
export type Modality = components["schemas"]["Modality"];
export type ConfirmSource = components["schemas"]["ConfirmSource"];
export type ConsentPurpose = components["schemas"]["ConsentPurpose"];
export type PrincipalKind = components["schemas"]["PrincipalKind"];
export type AllowedAction = components["schemas"]["AllowedAction"];
export type NotObservedReason = components["schemas"]["NotObservedReason"];
export type TurnFailureCode = components["schemas"]["TurnFailureCode"];
export type IncomparableReason = components["schemas"]["ComparisonKey"]["incomparableReason"];

export type AuthSession = components["schemas"]["AuthSession"];
export type MeResponse = components["schemas"]["MeResponse"];
export type ConsentResponse = components["schemas"]["ConsentResponse"];
export type DeletionAccepted = components["schemas"]["DeletionAccepted"];
export type ModelConnection = components["schemas"]["ModelConnection"];
export type ModelConnectionSettings = components["schemas"]["ModelConnectionSettings"];
export type ModelConnectionUpdate = components["schemas"]["ModelConnectionUpdate"];
export type ModelConnectionTestResult = components["schemas"]["ModelConnectionTestResult"];
export type ModelConnectionCapabilities = components["schemas"]["ModelConnectionCapabilities"];
export type TextPlan = NonNullable<ModelConnectionCapabilities["textPlan"]>;
export type VoiceCapabilities = components["schemas"]["VoiceCapabilities"];
export type TtsSynthesizeRequest = components["schemas"]["TtsSynthesizeRequest"];
export type ByokSlot = components["schemas"]["ByokSlot"];
export type ByokProtocol = ModelConnection["protocol"];
export type ByokStatus = ModelConnection["testStatus"];
export type AcousticMetrics = components["schemas"]["AcousticMetrics"];
export type ScenarioSummary = components["schemas"]["ScenarioSummary"];
export type ScenarioDetail = components["schemas"]["ScenarioDetail"];
export type ScenarioPage = components["schemas"]["ScenarioPage"];
export type SessionCreateRequest = components["schemas"]["SessionCreateRequest"];
export type StudyArm = NonNullable<SessionCreateRequest["studyArm"]>;
export type StudyTimepoint = NonNullable<SessionCreateRequest["timepoint"]>;
export type StudyFormId = NonNullable<SessionCreateRequest["formId"]>;
export type ResearchReceipt = Omit<components["schemas"]["ResearchReceipt"], "$defs">;
export type ResearchReceiptBatchRequest = components["schemas"]["ResearchReceiptBatchRequest"];
export type SessionListItem = components["schemas"]["SessionListItem"];
export type SessionDetail = components["schemas"]["SessionDetail"];
export type SessionPage = components["schemas"]["SessionPage"];
export type TurnSummary = components["schemas"]["TurnSummary"];
export type TurnCreateTextRequest = components["schemas"]["TurnCreateTextRequest"];
export type TurnCreateVoiceInitRequest = components["schemas"]["TurnCreateVoiceInitRequest"];
export type TurnCreateRequest = TurnCreateTextRequest | TurnCreateVoiceInitRequest;
export type TurnConfirmRequest = components["schemas"]["TurnConfirmRequest"];
export type TurnDetail = components["schemas"]["TurnDetail"];
export type Utterance = components["schemas"]["Utterance"];
export type TurnAccepted = components["schemas"]["TurnAccepted"];
export type SubmitAccepted = components["schemas"]["SubmitAccepted"];
export type Report = components["schemas"]["Report"];
export type ReportExport = components["schemas"]["ReportExport"] & {
  export: NonNullable<components["schemas"]["ReportExport"]["export"]>;
};
export type DimensionResult = components["schemas"]["DimensionResult"];
export type CriterionReceipt = components["schemas"]["CriterionReceipt"];
export type EvidenceRef = components["schemas"]["EvidenceRef"];
export type Coverage = components["schemas"]["Coverage"];
export type ProgressResponse = components["schemas"]["ProgressResponse"];
export type ProgressPoint = ProgressResponse["series"][number]["points"][number];

/** 报告证据定位目标：定位到某次作答的某个句段（码点半开区间）。 */
export interface EvidenceTarget {
  utteranceId: string;
  segmentId: string;
  startCp?: number;
  endCp?: number;
  quote: string;
  turnOrdinal?: number;
}
