"use client";

import { Fragment, Suspense, useState } from "react";
import { useSearchParams } from "next/navigation";
import { announce } from "@/lib/announcer";
import { sessionEnding } from "@/lib/engagement";
import { roleProfile } from "@/components/domain/RolePortrait";
import { judgeSource, publicModelLabel, summarizeReplySources, usesLocalEvidenceFilter } from "@/lib/actor-source";
import { CRITERION_NAMES, PRACTICE_TIPS } from "@/lib/practice-tips";
import { findRetryTarget, isOrdinaryReport, selectFocusPlan, selectKeepableHighlight, type RetryTarget } from "@/lib/retry-target";
import { growthUse, studyForm, studyUse } from "@/lib/study-use";
import { apiMode, getApiBaseUrl } from "@/lib/settings";
import { coachFor } from "@/lib/training-coach";
import { downloadJsonFile, downloadJsonText, jsonSaveError, jsonSaveMessage, researchReceiptFilename } from "@/lib/download";
import { useAsyncResource } from "@/hooks/useAsyncResource";
import { ApiError, api } from "@/api/client";
import { errorGuidance, notObservedReasonText, reportNote } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { AcousticMetricsCard } from "@/components/domain/AcousticMetricsCard";
import { ChartContainer } from "@/components/domain/ChartContainer";
import { DimensionRadar } from "@/components/domain/charts/DimensionRadar";
import { ConsentGate } from "@/components/domain/ConsentGate";
import { useAuth } from "@/stores/auth";
import { checkResearchConsent, hasResearchConsent, receiptErrorMessage } from "@/lib/research-consent";
import { CriterionCard } from "@/components/domain/CriterionCard";
import { plainFeedback, ReportFinding } from "@/components/domain/ReportFinding";
import { ReportPracticeGoal } from "@/components/domain/ReportPracticeGoal";
import { RetryVoice } from "@/components/domain/RetryVoice";
import { RoundReview } from "@/components/domain/RoundReview";
import { RoundRetry } from "@/components/domain/RoundRetry";
import { DimensionTable, dimensionScoreText } from "@/components/domain/DimensionTable";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Dialog } from "@/components/ui/Dialog";
import { ErrorAlert } from "@/components/ui/ErrorAlert";
import { Input, Select } from "@/components/ui/Field";
import { Notice } from "@/components/ui/Notice";
import { Skeleton, SkeletonGroup } from "@/components/ui/Skeleton";
import { Table, type Column } from "@/components/ui/Table";
import { LinkButton } from "@/components/ui/LinkButton";
import type {
  CriterionReceipt,
  ProgressResponse,
  Report,
  StudyArm,
  StudyFormId,
  StudyTimepoint,
} from "@/types/models";

const RECEIPT_ARM_OPTIONS: Array<{ value: StudyArm | ""; label: string }> = [
  { value: "", label: "沿用原分组（默认未分组）" },
  { value: "intervention", label: "干预组" },
  { value: "control", label: "对照组" },
  { value: "unspecified", label: "未分组" },
];

const RECEIPT_TIMEPOINT_OPTIONS: Array<{ value: StudyTimepoint | ""; label: string }> = [
  { value: "", label: "沿用原时间点（默认日常练习）" },
  { value: "T0", label: "前测 T0" },
  { value: "T4", label: "后测 T4" },
  { value: "practice", label: "日常练习" },
];

const RECEIPT_FORM_OPTIONS: Array<{ value: StudyFormId | ""; label: string }> = [
  { value: "", label: "沿用原卷号（默认无卷号）" },
  { value: "form_a", label: "等值卷 A（I01 + C01）" },
  { value: "form_b", label: "等值卷 B（I02 + P01）" },
];

type PendingReason = CriterionReceipt["notObservedReason"] | "claim_conflict";

function pendingReason(item: { notObservedReason?: CriterionReceipt["notObservedReason"]; note?: string }): PendingReason {
  return item.notObservedReason === "no_valid_evidence" && item.note?.startsWith("评审与原话不符。")
    ? "claim_conflict" : item.notObservedReason;
}

function pendingLabel(reason: PendingReason): string {
  return reason === "claim_conflict" ? "评语待核对" : notObservedReasonText(reason);
}

function followUp(reason: PendingReason): string {
  switch (reason) {
    case "claim_conflict":
      return "评审对原话的理解有误，这项不计零分。请在逐轮复盘中核对当时的问答。";
    case "no_opportunity":
      return "再练一次，等角色提出追问后再提交，给自己机会展示这一项。";
    case "rater_disagreement":
      return "请在逐轮复盘中核对当时的问题和你的原话，再决定是否需要调整回答。";
    case "modality_unavailable":
      return "开始前检查这道题支持的作答方式，再用相应方式练习。";
    case "not_applicable":
      return "这道题不考察这一项，可在任务库换一道题。";
    default:
      return "下次先说明你的判断，再用题目中一条可核对的事实解释原因。";
  }
}

function ReportFallback(): React.JSX.Element {
  return (
    <div className="max-w-content">
      <SkeletonGroup>
        <Skeleton className="h-8 w-1/3" />
        <Skeleton className="h-4 w-full" />
        <Skeleton className="h-4 w-2/3" />
      </SkeletonGroup>
    </div>
  );
}

// 只在展示时识别模拟评审的固定模板，原始报告仍用于下载与校验。
function reportForDisplay(report: Report): Report {
  const source = report.generatedBy;
  const browserSample = source?.providerProfileId === "mock-poc-01" && source.judgeModelId === "mock-judge-a-v1" &&
    (source.judgeProvider === undefined || source.judgeProvider === "mock");
  if (source?.judgeProvider !== "mock" && !browserSample) return report;
  const legacyDemo = /^mock-judge-demo-v[2-5]$/u.test(source.judgeModelId ?? "");
  const criteria = report.criteria.map(row => {
    if (browserSample && row.status === "observed" && row.evidence?.length &&
        Object.hasOwn(CRITERION_NAMES, row.code) && row.finding === `本项演示如何评价「${CRITERION_NAMES[row.code]}」。`) {
      return { ...row, finding: `本项演示使用固定等级。请对照原话，自行核对这项能力（${CRITERION_NAMES[row.code]}）。` };
    }
    if (source.judgeProvider !== "mock") return row;
    if (row.status === "not_observed" && row.note === "mock judge：未找到可核对的作应答证据。") {
      return { ...row, note: "模拟评审没有找到可用来判断这一项的原话。" };
    }
    if (row.status !== "observed" || !row.evidence?.length || !row.finding) return row;
    if (row.finding === `mock judge：${row.code} 在已确认作答中有可定位证据。`) {
      const name = Object.hasOwn(CRITERION_NAMES, row.code) ? CRITERION_NAMES[row.code] : "这项指标";
      const known = Object.hasOwn(PRACTICE_TIPS, row.code);
      return {
        ...row,
        finding: `模拟评审标出了相关原话。请对照当时的提问，看看自己是否做到了${name}。`,
        action: known && row.action === "把证据所在的句子再讲具体一点，便于对方核对。"
          ? PRACTICE_TIPS[row.code] : row.action,
        example: known && row.example === "示范：给出可核对的时间点、责任人或完成标志。"
          ? coachFor(row.code).checks[0].prompt : row.example,
      };
    }
    if (!legacyDemo) return row;
    const match = /^离线演示在第 ([1-8]) 轮匹配到「([\p{Script=Han}、]{1,64})」的文字线索。$/u.exec(row.finding);
    return match ? { ...row, finding: `第 ${match[1]} 轮的作答中可见与${match[2]}相关的表达。` } : row;
  });
  return { ...report, criteria };
}

const CRITERION_COLUMNS: Array<Column<CriterionReceipt>> = [
  { key: "code", header: "指标", render: (row) => <span className="cs-numeric">{row.code}</span> },
  {
    key: "status",
    header: "状态",
    render: (row) => (
      <span className="text-help text-ink-soft">
        {row.status === "observed"
          ? `已观察 · 等级 ${row.level ?? "—"}`
          : row.status === "not_applicable"
            ? "不适用"
            : pendingLabel(pendingReason(row))}
      </span>
    ),
  },
  {
    key: "finding",
    header: "本次表现",
    render: (row) => row.status === "observed" && row.finding
      ? <ReportFinding finding={row.finding} evidence={row.evidence} action={row.action} />
      : reportNote(row.note) ?? "—",
  },
  {
    key: "action",
    header: "下次可以这样做",
    render: (row) => row.status === "not_observed" ? followUp(pendingReason(row)) : plainFeedback(row.action ?? "—"),
  },
];

interface ReportBodyProps {
  sessionId: string | null;
  utterance?: string | null;
  criterion?: string | null;
  renderRetry?: (target: RetryTarget, onClose: () => void) => React.ReactNode;
  renderGoal?: (sessionId: string, scenarioStableKey: string) => React.ReactNode;
}

type RetrySelection = {
  scope: string;
  principalId: string;
  sessionId: string;
  utteranceId: string;
  criterionCode: string;
};

function ReportBody({ sessionId, utterance, criterion, renderRetry, renderGoal }: ReportBodyProps): React.JSX.Element {
  const { data, loading, error, reload } = useAsyncResource(
    async () => {
      if (!sessionId) return null;
      const report = await api.report(sessionId);
      if (report.sessionId !== sessionId) throw new Error("报告与当前练习不匹配");
      return report;
    },
    [sessionId],
  );
  const progressResource = useAsyncResource(
    () => (sessionId ? api.progress(sessionId) : Promise.resolve(null)),
    ["progress", sessionId],
  );

  const sources = useAsyncResource(async () => {
    // 报告刚就绪时，来源请求可能还没进入 loading。
    if (!data) return undefined;
    const referenced = new Set(data.criteria.flatMap((criterion) =>
      (criterion.evidence ?? []).map((item) => item.utteranceId),
    ));
    const session = await api.session(data.sessionId);
    if (session.sessionId !== data.sessionId) throw new Error("练习与报告不匹配");
    const meta = {
      sessionId: data.sessionId,
      controlledMode: session.controlledMode,
      studyArm: session.studyArm ?? null,
      timepoint: session.timepoint ?? null,
      formId: session.formId ?? null,
    };
    const sessionMeta = {
      sessionId: session.sessionId,
      conversationEnd: sessionEnding(session, data.conversationEnd),
      state: session.state,
      scenarioStableKey: session.scenarioStableKey,
      releaseId: session.releaseId,
      report: session.report,
      controlledMode: session.controlledMode,
      studyArm: session.studyArm ?? null,
      timepoint: session.timepoint ?? null,
      formId: session.formId ?? null,
    };
    const completed = session.recentTurns.filter((turn) => turn.state === "COMPLETE")
      .sort((left, right) => left.ordinal - right.ordinal);
    const turnIds = session.recentTurns
      .filter((turn) => turn.studentAnswer && referenced.has(turn.studentAnswer.utteranceId))
      .map((turn) => turn.turnId);
    // 原文未完整加载时保留施测设置，仍须整组校验后才能定位引用。
    const turns = await Promise.all([...new Set(turnIds)].map(async (turnId) => {
      const turn = await api.turn(data.sessionId, turnId);
      return turn?.turnId === turnId ? turn : null;
    })).catch(() => null);
    const details = (turns ?? []).filter(turn => turn !== null).filter((turn) => turn.sessionId === data.sessionId &&
      completed.some((summary) => summary.turnId === turn.turnId && summary.ordinal === turn.ordinal &&
        turn.state === "COMPLETE" && turn.utterances.some((item) => item.utteranceId === summary.studentAnswer?.utteranceId)));
    const utterances = details.flatMap((turn) => {
      const answer = completed.find(summary => summary.turnId === turn.turnId)?.studentAnswer;
      if (!answer?.confirmedAt) return [];
      return turn.utterances.filter(item => item.utteranceId === answer.utteranceId && item.text === answer.text);
    });
    return { meta, session: sessionMeta, completed, details, missingTurns: !turns, utterances };
  }, [data]);
  const sourceData = sources.data?.meta?.sessionId === data?.sessionId ? sources.data : null;
  const meta = sourceData?.meta ?? null;
  const [exporting, setExporting] = useState(false);
  const [exportError, setExportError] = useState<string | null>(null);
  const [exportStatus, setExportStatus] = useState<string | null>(null);
  const [receiptDialogOpen, setReceiptDialogOpen] = useState(false);
  const [receiptExporting, setReceiptExporting] = useState(false);
  const [receiptError, setReceiptError] = useState<unknown>(null);
  const { principal } = useAuth();
  const principalKey = principal?.id ?? "";
  const retryScope = JSON.stringify([principalKey, sessionId, data?.reportId, utterance, criterion]);
  const [retrySelection, setRetrySelection] = useState<RetrySelection | null>(null);
  const [rewrite, setRewrite] = useState<(RetrySelection & { request: number }) | null>(null);
  const [draftEditor, setDraftEditor] = useState<{ focus: () => void } | null>(null);
  if (rewrite && rewrite.scope !== retryScope) setRewrite(null);
  if (retrySelection && retrySelection.scope !== retryScope) {
    setRetrySelection(null);
  }
  const researchGranted = hasResearchConsent(principal, receiptError);
  const [receiptStatus, setReceiptStatus] = useState<string | null>(null);
  const [studyPseudonym, setStudyPseudonym] = useState("");
  const [studyArm, setStudyArm] = useState<StudyArm | "">("");
  const [timepoint, setTimepoint] = useState<StudyTimepoint | "">("");
  const [formId, setFormId] = useState<StudyFormId | "">("");

  async function onExport(): Promise<void> {
    if (!sessionId || exporting) return;
    setExporting(true);
    setExportError(null);
    setExportStatus(null);
    try {
      const payload = await api.reportExport(sessionId);
      const result = await downloadJsonFile(payload, `职业情境练习报告-${payload.generatedAt.slice(0, 10)}.json`);
      const message = jsonSaveMessage(result);
      setExportStatus(message);
      announce(message);
    } catch (cause) {
      const message = cause instanceof ApiError ? `${cause.message}${errorGuidance(cause.code)}` : jsonSaveError(cause);
      setExportError(message);
      announce(`报告导出失败。${message}`, "assertive");
    } finally {
      setExporting(false);
    }
  }

  function openReceiptDialog(): void {
    if (!data) return;
    setReceiptError(null);
    setReceiptStatus(null);
    setStudyPseudonym("");
    setStudyArm(meta?.studyArm ?? "");
    setTimepoint(meta?.timepoint ?? "");
    setFormId(meta?.formId ?? (meta?.controlledMode ? "" : studyForm(data.scenarioStableKey)));
    setReceiptDialogOpen(true);
  }

  async function onExportReceipt(): Promise<void> {
    if (!sessionId || !data || receiptExporting) return;
    setReceiptExporting(true);
    setReceiptError(null);
    setReceiptStatus(null);
    try {
      checkResearchConsent(principal?.id, receiptError);
      const cleanedPseudonym = studyPseudonym.trim();
      const { rawText } = await api.exportResearchReceiptFile(sessionId, {
        ...(cleanedPseudonym ? { studyPseudonym: cleanedPseudonym } : {}),
        ...(studyArm ? { studyArm } : {}),
        ...(timepoint ? { timepoint } : {}),
        ...(formId ? { formId } : {}),
      });
      const reportData = data as Report;
      checkResearchConsent(principal?.id);
      const filename = researchReceiptFilename(
        cleanedPseudonym || reportData.scenarioStableKey,
        sessionId.slice(0, 8) || "research-receipt",
      );
      const result = await downloadJsonText(rawText, filename);
      const message = jsonSaveMessage(result);
      setReceiptStatus(message);
      announce(message);
      setReceiptDialogOpen(false);
    } catch (cause) {
      setReceiptError(cause);
      const message = receiptErrorMessage(cause);
      announce(`研究回执导出失败。${message}`, "assertive");
    } finally {
      setReceiptExporting(false);
    }
  }

  if (loading) return <ReportFallback />;

  if (error || !data) {
    const notReady = error instanceof ApiError && error.code === "REPORT_NOT_READY";
    return (
      <div className="mx-auto max-w-content-narrow">
        <Card padded="roomy">
          <h2 className="text-h2 font-semibold text-ink">
            {!sessionId ? "请选择一份练习报告" : notReady ? "报告暂时无法查看" : "读不到这份报告"}
          </h2>
          <p className="mt-2 text-body text-ink-soft">
            {!sessionId
              ? "这个链接没有指定练习。请在历史记录中找到对应任务，再打开报告。"
              : notReady
                ? "请到历史记录查看评分进度。如果评分已完成，请核对下方提示。"
                : "报告可能已被删除，或不属于当前账号。"}
          </p>
          {error ? (
            <ErrorAlert className="mt-4" onRetry={reload}>
              {error instanceof ApiError
                ? notReady ? error.message : `${error.message}${errorGuidance(error.code)}`
                : "请稍后重试。如果仍无法打开，请记下任务名称和练习时间，方便排查。"}
            </ErrorAlert>
          ) : null}
          <div className="mt-5 flex flex-wrap items-center gap-3">
            <LinkButton href="/history" variant="primary">
              去看历史记录
            </LinkButton>
            <LinkButton href="/catalog" variant="ghost">
              回到任务库
            </LinkButton>
          </div>
        </Card>
      </div>
    );
  }

  const report = reportForDisplay(data as Report);
  const observed = report.criteria.filter((c) => c.status === "observed");
  const withEvidence = observed.filter((c) => c.evidence && c.evidence.length > 0);
  const notObserved = report.criteria.filter((c) => c.status === "not_observed");
  const nullDimensions = report.dimensions.filter((d) => d.score === null);

  const rawProgress = progressResource.data as unknown;
  const progressData =
    rawProgress &&
    typeof rawProgress === "object" &&
    !Array.isArray(rawProgress) &&
    Array.isArray((rawProgress as ProgressResponse).recommendations)
      ? (rawProgress as ProgressResponse)
      : null;

  const currentReportMatch = Boolean(sessionId && report.sessionId === sessionId);
  const trainingSources = currentReportMatch && !sources.loading && !sources.error ? sourceData : null;
  const focusPlan = selectFocusPlan(report, progressData, trainingSources);
  const {
    ordinaryReport,
    verifiedByCode,
    retryTargets,
    weakDimensions,
    weakCriteria,
    targetKey,
    fallbackDim,
    focusDimension,
    focusCriterion,
    focusTargets,
    focusRounds,
  } = focusPlan;
  // 收场回执只依赖关联会话。个别评分引用未加载时仍可说明原因，重答与评分沿用完整核验。
  const conversationEnd = trainingSources?.session?.conversationEnd &&
    isOrdinaryReport(report, {session: trainingSources.session}) ? trainingSources.session.conversationEnd : undefined;
  const notObservedDimensions = report.dimensions.filter(
    (dimension) => dimension.status === "not_observed",
  );
  const hasWeak = weakDimensions.length > 0 || weakCriteria.length > 0;
  const hasNotObserved = notObservedDimensions.length > 0 || notObserved.length > 0;
  const requestedRewrite = rewrite?.scope === retryScope ? findRetryTarget(retryTargets, rewrite) : null;
  const resumeTarget = requestedRewrite ?? (utterance && criterion
    ? findRetryTarget(retryTargets, { sessionId: report.sessionId, utteranceId: utterance, criterionCode: criterion })
    : null);

  const activeRetryTarget = renderRetry && retrySelection &&
    retrySelection.scope === retryScope &&
    retrySelection.principalId === principalKey &&
    retrySelection.sessionId === report.sessionId
    ? findRetryTarget(retryTargets, retrySelection)
    : null;
  if (retrySelection && !activeRetryTarget) {
    setRetrySelection(null);
  }

  function openRetry(target: RetryTarget): void {
    if (!renderRetry) return;
    const verified = findRetryTarget(retryTargets, target);
    if (!verified) return;
    setRetrySelection({
      scope: retryScope,
      principalId: principalKey,
      sessionId: verified.sessionId,
      utteranceId: verified.utteranceId,
      criterionCode: verified.criterionCode,
    });
  }

  function closeRetry(): void {
    setRetrySelection(null);
  }
  // 分歧、证据不足和没有考察机会可能同时发生，不能用第一条原因解释整份报告。
  const pending = new Map<PendingReason, string[]>();
  for (const item of notObserved.length ? notObserved : notObservedDimensions) {
    const reason = pendingReason(item);
    const labels = pending.get(reason) ?? [];
    const name = "name" in item ? item.name : report.dimensions.find(d => d.criteria.includes(item.code))?.name;
    labels.push([item.code, name].filter(Boolean).join(" "));
    pending.set(reason, labels);
  }
  const disputes = pending.get("rater_disagreement");
  const conflicts = pending.get("claim_conflict");
  const missingReason = disputes ? "rater_disagreement" : conflicts ? "claim_conflict" : pending.keys().next().value;
  // 早期服务对未计分状态一律提示缺少作答依据。仅在显示时避开与逐项记录冲突的兜底文案。
  const outdatedSummary = report.quality !== "complete" && (
    (observed.length > 0 || disputes || conflicts) && report.summary?.includes("暂未找到足以评分的作答依据") ||
    (disputes || conflicts) && report.summary?.includes("部分维度因缺少可采信证据未计分")
  );
  const simulated = report.generatedBy?.judgeProvider === "mock" ||
    report.generatedBy?.providerProfileId?.startsWith("mock") ||
    report.comparisonKey.providerProfileId?.startsWith("mock");
  const growthNote = growthUse(report, progressData);
  const researchNote = studyUse(report.scenarioStableKey, simulated ? "mock" : report.generatedBy?.judgeProvider, meta, report);
  const chatgptJudge = report.generatedBy?.judgeProvider === "chatgpt-plan";
  const externalJudge = !simulated && (chatgptJudge || report.generatedBy?.judgeProvider === "openai-compatible");
  const filteredReview = usesLocalEvidenceFilter(report);
  const judgeModel = publicModelLabel(report.generatedBy?.judgeModelId);
  const actorSource = sources.loading ? "正在核对逐轮来源…"
    : sources.error ? "练习详情加载失败，无法核对对话来源。"
    : summarizeReplySources(sourceData?.completed ?? [], sourceData?.details ?? [], report.coverage.completedTurns);
  // 只引用当前指标本身的评语和证据。没有薄弱项时展示一项有依据的表现。
  const candidate = focusCriterion ?? (hasWeak || hasNotObserved ? undefined :
    withEvidence.find(row => verifiedByCode.has(row.code)) ?? withEvidence[0]);
  // 来源加载中或无法核实整项时，只保留原报告供核对，不能取第一句代替整项。
  const checkingSources = sources.loading || sources.data === undefined;
  const unverifiedFocus = candidate && candidate.evidence?.length && (checkingSources || sources.error || trainingSources?.session) &&
    !verifiedByCode.has(candidate.code);
  const featured = unverifiedFocus ? undefined : candidate;
  const featuredDimension = featured
    ? report.dimensions.find((d) => d.code === featured.code.split(".")[0])
    : undefined;
  const featuredName = featured && Object.hasOwn(CRITERION_NAMES, featured.code)
    ? CRITERION_NAMES[featured.code]
    : null;
  const featuredRounds = featured
    ? (featured === focusCriterion ? focusRounds : (verifiedByCode.get(featured.code) ?? []))
    : [];
  const featuredMultiTurn = featuredRounds.length > 1;
  const consolidationTargets = !hasWeak && !hasNotObserved && observed.every(row => row.level === 4 || row.level === 5)
    ? retryTargets.filter(target => featuredRounds.some(round =>
      round.target.criterionCode === target.criterionCode && round.target.utteranceId === target.utteranceId &&
      round.target.ordinal === target.ordinal))
    : [];
  const featuredTargets = consolidationTargets.length ? consolidationTargets : focusTargets;
  const focusCoach = featured && featured === focusCriterion && focusTargets.length > 0
    ? coachFor(featured.code)
    : null;
  const featuredAction = featured?.action?.trim()
    ? plainFeedback(featured.action)
    : featured && Object.hasOwn(PRACTICE_TIPS, featured.code)
      ? PRACTICE_TIPS[featured.code]
      : null;
  const keepable = selectKeepableHighlight(report, trainingSources, featured?.code, verifiedByCode);

  return (
    <div className="max-w-content space-y-section">
      {/* 结论 */}
      <section aria-labelledby="report-conclusion">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <h2 id="report-conclusion" className="text-h2 font-semibold text-ink">
            {externalJudge ? "AI 评估" : simulated ? "离线模拟评估" : "本次评估"}
          </h2>
          <span className="text-body text-ink-soft">{report.scenarioTitle}</span>
        </div>
        {conversationEnd && (
          <Notice className="mt-4" variant="warning"
            title={`第 ${conversationEnd.turn} 轮，${roleProfile(report.scenarioStableKey).label}提前结束了对话`}>
            对方提醒后再次受到人身攻击，双方没能继续讨论原来的问题。评分只看已确认的作答，未进行的轮次不扣分。
            <a href="#report-rounds" className="ml-2 font-medium underline">回看当时的原话，练习如何挽回</a>
          </Notice>
        )}
        <div className="mt-4 grid gap-6 xl:grid-cols-[minmax(0,2fr)_minmax(0,1fr)]">
          <Card padded="roomy" className="min-w-0 break-words">
            {externalJudge ? (
              <div className="space-y-2">
                <div className="flex flex-wrap items-center gap-2">
                  <Badge variant="primary">{judgeSource(report)}</Badge>
                  <span className="font-semibold text-ink">{judgeModel}</span>
                </div>
                <p className="text-help text-ink-soft">
                  {filteredReview
                    ? "本地文字规则按指标筛选候选短引，再由模型判断。优点和不足都能作为评分依据。规则可能漏掉同义表达，模型也可能误解原意。请核对原话，结果仅供练习，不能用于正式评定。"
                    : "AI 根据已确认的作答逐项评审。原话中体现的优点和不足都能作为评分依据，缺少依据的指标不打分。"}
                </p>
              </div>
            ) : (
              <Notice variant={simulated ? "warning" : "info"} title={simulated ? "模拟评分，仅供演示" : "未记录评审来源"}>
                {simulated
                  ? "本次未使用外部 AI 评估。离线规则只能识别部分表达线索，无法核实判断是否正确。模拟分数不计入个人成长基线。"
                  : "这份报告缺少评审来源信息，无法确认是否使用了外部 AI。"}
                <div className="mt-2 flex flex-wrap items-center gap-2">
                  <LinkButton href="/account#model-connections" variant="secondary" size="sm">设置 AI 评审模型</LinkButton>
                  <span className="text-help">新设置用于后续练习，不会重评这份报告。</span>
                </div>
              </Notice>
            )}
            <div className="mt-5 flex flex-wrap items-end gap-4">
              <div>
                <p className="text-help text-ink-soft">{simulated ? "模拟综合分" : "任务综合分"}</p>
                {report.overallScoreDisplay != null ? (
                  <p className="text-display font-bold text-ink">
                    {report.overallScoreDisplay}<span className="ml-1 text-body font-normal text-ink-soft">/ 100</span>
                  </p>
                ) : (
                  <p className="mt-1 text-h2 font-semibold text-ink">
                    {report.quality === "partial" ? "仅显示部分维度分" :
                      observed.length ? "已评单项，未生成综合分" :
                      conversationEnd ? "证据不足，未生成综合分" : "暂不评分"}
                  </p>
                )}
              </div>
              <Badge variant="accent">
                观察到 {report.coverage.observedCriteria}/{report.coverage.boundCriteria} 个指标
              </Badge>
            </div>
            {report.summary && !outdatedSummary && <p className="mt-4 text-body text-ink-soft">{plainFeedback(report.summary)}</p>}
            {conflicts && (
              <p className="mt-3 text-body text-ink-soft">
                <strong className="mr-2 text-ink">评语待核对</strong>
                <a href="#report-evidence" className="text-primary underline">{conflicts.join("、")} · 查看未采纳的原因</a>
              </p>
            )}
            {disputes && (
              <p className="mt-3 text-body text-ink-soft">
                <strong className="mr-2 text-ink">评分分歧</strong>
                <a href="#report-evidence" className="text-primary underline">{disputes.join("、")} · 查看未定级原因</a>
              </p>
            )}
            <div className="mt-5 space-y-3 rounded-md border border-line bg-sunken p-4">
              <div className="flex flex-wrap items-center gap-2">
                <h3 className="text-h3 font-semibold text-ink">
                  {conversationEnd && !observed.length ? "先练习修复对话" :
                    hasWeak ? `先练「${focusDimension?.name ?? fallbackDim}」` :
                    disputes || conflicts ? "先核对原话" :
                    hasNotObserved || !observed.length ? "先补充作答" :
                      featuredDimension ? `回看「${featuredDimension.name}」` : "换个情境再试试"}
                </h3>
                {featured?.level != null ? (
                  <Badge variant="accent">{featured.code} · {featured.level} 级</Badge>
                ) : null}
                {featuredName ? (
                  <span className="text-help font-medium text-ink">{featuredName}</span>
                ) : null}
                {featuredRounds.length > 0 ? (
                  <span className="text-help text-ink-soft">
                    {featuredMultiTurn
                      ? `涉及多轮（第 ${featuredRounds.map((round) => round.target.ordinal).join("、")} 轮）`
                      : `第 ${featuredRounds[0].target.ordinal} 轮`}
                  </span>
                ) : null}
              </div>
              {featuredRounds.length > 0 ? (
                <div className="space-y-2">
                  {featuredRounds.map((round) => (
                    <div key={`${round.target.utteranceId}:${round.target.ordinal}`} className="space-y-1.5">
                      {round.target.question.length > 150 ? (
                        <details className="text-help text-ink-soft">
                          <summary className="cursor-pointer font-medium text-primary">当时对方问 · 展开第 {round.target.ordinal} 轮提问</summary>
                          <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">{round.target.question}</p>
                        </details>
                      ) : (
                        <p className="whitespace-pre-wrap text-help text-ink-soft [overflow-wrap:anywhere]">
                          <strong className="mr-2 font-medium">当时对方问</strong>{round.target.question}
                        </p>
                      )}
                      {round.quotes.map((ref, index) => (
                        <blockquote
                          key={`${ref.startCp}:${ref.endCp}:${index}`}
                          className="whitespace-pre-wrap border-l-2 border-primary pl-3 text-body text-ink [overflow-wrap:anywhere]"
                        >
                          <span className="mb-1 block text-help text-ink-soft">第 {round.target.ordinal} 轮原话</span>
                          {ref.quote}
                        </blockquote>
                      ))}
                    </div>
                  ))}
                </div>
              ) : featured?.evidence?.[0]?.quote ? (
                <blockquote className="whitespace-pre-wrap border-l-2 border-primary pl-3 text-body text-ink [overflow-wrap:anywhere]">
                  <span className="mb-1 block text-help text-ink-soft">报告中的引文</span>
                  {featured.evidence[0].quote}
                </blockquote>
              ) : null}
              {focusCoach ? (
                <p className="text-body text-ink">
                  <strong className="mr-2 font-semibold text-ink">从对方的角度想</strong>
                  {focusCoach.listener}
                </p>
              ) : null}
              {featured?.finding ? (
                <p className="text-body text-ink-soft">
                  <ReportFinding finding={featured.finding} evidence={featured.evidence} action={featured.action} turns={sourceData?.completed}
                    label={featuredMultiTurn ? (externalJudge ? "整场 AI 评语" : "整场观察结果") : (externalJudge ? "AI 评语" : "观察结果")} />
                </p>
              ) : null}
              {unverifiedFocus && checkingSources ? (
                <p className="text-body text-ink-soft">正在核对作答原文…</p>
              ) : unverifiedFocus ? (
                <p className="text-body text-ink-soft">
                  <strong className="mr-2 font-semibold text-ink">评语待核对</strong>
                  这项点评的依据未能完整核验。请在逐轮复盘中核对原话。
                </p>
              ) : <p className="text-body text-ink-soft">
                <strong className="mr-2 font-semibold text-ink">{(disputes || conflicts) && !hasWeak ? "回看建议" : "下次试试"}</strong>
                {conversationEnd && !observed.length ? "先为伤人的话道歉，再讲清你具体不同意哪一点，以及接下来愿意做什么。" :
                  featuredAction ?? (hasWeak
                  ? "重读这一项的作答，补上一句具体做法，再说明你为什么这样选。"
                  : hasNotObserved || !observed.length
                    ? followUp(missingReason)
                    : "挑一道不同角色的任务，试着用同样的思路回应新的问题。")}
              </p>}
              {featured?.example ? (
                <p className="text-body text-ink-soft">
                  <strong className="mr-2 font-semibold text-ink">{featuredMultiTurn ? "整场改写参考" : "改写参考"}</strong>{plainFeedback(featured.example)}
                </p>
              ) : null}
              {renderRetry && featuredTargets.length > 0 ? (
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  {consolidationTargets.length > 0 && (
                    <span className="text-help text-ink-soft">巩固练习 · 不看原答，试着用自己的话再说一次。</span>
                  )}
                  {featuredTargets.map((target, index) => (
                    <div key={`${target.utteranceId}:${target.criterionCode}`} className="flex flex-wrap gap-2">
                      <Button size="sm" variant={index === 0 ? "primary" : "secondary"} onClick={() => openRetry(target)}>
                        重答第 {target.ordinal} 轮
                      </Button>
                      {!draftEditor && (
                        <Button size="sm" onClick={() => setRewrite({
                          scope: retryScope, request: (rewrite?.request ?? 0) + 1, principalId: principalKey,
                          sessionId: target.sessionId, utteranceId: target.utteranceId, criterionCode: target.criterionCode,
                        })}>
                          改写第 {target.ordinal} 轮
                        </Button>
                      )}
                    </div>
                  ))}
                  {draftEditor && <Button size="sm" onClick={draftEditor.focus}>继续编辑当前新稿</Button>}
                </div>
              ) : null}
              <div className="flex flex-wrap gap-4 text-help font-medium text-primary underline">
                <a href="#report-rounds">逐轮复盘</a>
                <a href="#report-evidence">逐项查看评分依据</a>
                <a href="#report-action">查看下一步建议</a>
              </div>
            </div>
            {keepable ? (
              <div className="mt-4 space-y-2 rounded-md border border-line bg-surface p-4">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-help font-semibold text-ink">值得保留</h3>
                  <Badge variant="success">{keepable.code} · {keepable.level} 级</Badge>
                  <span className="text-help font-medium text-ink">{keepable.name}</span>
                  <span className="text-help text-ink-soft">
                    {keepable.multiTurn
                      ? `涉及多轮（第 ${keepable.ordinals.join("、")} 轮）`
                      : `第 ${keepable.ordinals[0]} 轮`}
                  </span>
                </div>
                {keepable.quotes.map((item, index) => (
                  <blockquote
                    key={`${item.ordinal}:${item.startCp}:${item.endCp}:${index}`}
                    className="whitespace-pre-wrap border-l-2 border-success pl-3 text-body text-ink [overflow-wrap:anywhere]"
                  >
                    {keepable.multiTurn ? <span className="mr-2 text-help text-ink-soft">第 {item.ordinal} 轮</span> : null}
                    “{item.quote}”
                  </blockquote>
                ))}
              </div>
            ) : null}
            {growthNote && <p className="mt-3 text-help text-ink-soft">{growthNote}</p>}
            {meta?.controlledMode ? (
              <p className="mt-3 text-help text-ink-soft"><strong>研究用途</strong>　{researchNote}</p>
            ) : null}
            <p className="mt-3 text-help text-ink-soft">{report.notice}</p>
            <details className="mt-4 break-words text-help text-ink-soft">
              <summary className="cursor-pointer font-medium text-primary">评分来源与报告编号</summary>
              <p className="mt-2">对话角色 · {actorSource}</p>
              {report.generatedBy && <p>评审模型 {judgeModel}</p>}
              {(filteredReview || sourceData?.completed?.some(turn => turn.actorSource === "openai-compatible")) && (
                <p>本机、远程只表示应用直接连接的接口，无法判断服务是否转发。缺少连接范围时只标明兼容接口。</p>
              )}
              <p>评分规则版本 {report.comparisonKey.scorerPolicyVersion}</p>
              <p className="cs-numeric">任务版本 {report.releaseId}</p>
              <p className="cs-numeric">报告编号 {report.reportId}</p>
            </details>
          </Card>

          <ChartContainer
            title="六维雷达"
            summary={`本次各维度得分为${report.dimensions
              .map((d) => `${d.name} ${dimensionScoreText(d)}`)
              .join("，")}。${nullDimensions.length > 0 ? "图中留空的维度不计零分。" : ""}`}
            minHeight="radar"
            legend={
              <span className="flex items-center gap-1.5">
                <span aria-hidden="true" className="size-2.5 rounded-sm bg-chart-1" />
                本次报告
              </span>
            }
            table={
              <DimensionTable
                dimensions={report.dimensions}
                caption="雷达图等价数据：维度 × 维度分（0–100，一位小数）"
              />
            }
          >
            <DimensionRadar dimensions={report.dimensions} scenarioTitle={report.scenarioTitle} />
          </ChartContainer>
        </div>
      </section>

      {ordinaryReport && renderGoal ? (
        <Fragment key={JSON.stringify([principalKey, report.sessionId, report.scenarioStableKey])}>
          {renderGoal(report.sessionId, report.scenarioStableKey)}
        </Fragment>
      ) : null}

      <RoundReview
        key={JSON.stringify([principalKey, report.sessionId, utterance, criterion, rewrite?.request])}
        focusRewrite={!!requestedRewrite} onDraftEditor={setDraftEditor}
        resumeUtterance={resumeTarget?.utteranceId} resumeCriterion={resumeTarget?.criterionCode}
        report={{ ...report, conversationEnd }}
        turns={sourceData?.completed ?? []}
        details={sourceData?.details ?? []}
        loading={sources.loading}
        allowRewrite={meta?.controlledMode === false}
        simulated={Boolean(simulated)}
        retryTargets={retryTargets}
        consolidationTarget={consolidationTargets[0]}
        onRetry={renderRetry ? openRetry : undefined}
      />

      {/* 证据 */}
      <section aria-labelledby="report-evidence">
        <h2 id="report-evidence" className="text-h2 font-semibold text-ink">
          {externalJudge ? "AI 逐项评语与作答依据" : "回看作答与评分依据"}
        </h2>
        <p className="mt-2 text-help text-ink-soft">
          先看表中的建议，再找到对应的指标编号。点击「定位证据」可以回到当时的原话，检查这句话有没有说清楚。
        </p>

        <Card className="mt-4" title="维度明细" subtitle="指标按 1 至 5 级记录。各维度按指标权重换算为百分制，缺少必需指标时该维度暂不评分。">
          <Table
            caption="维度明细等价数据表"
            rows={report.criteria}
            rowKey={(row) => row.code}
            columns={CRITERION_COLUMNS}
          />
        </Card>

        {sources.error || sourceData?.missingTurns ? (
          <ErrorAlert className="mt-4" title={sources.error ? "练习详情加载失败" : "作答原文加载失败"} onRetry={sources.reload}>
            {sources.error
              ? "本次报告仍可查看。请重试以核对施测设置和作答原文。"
              : "证据短引仍可查看；重新加载原文后才能校验位置并定位。"}
          </ErrorAlert>
        ) : null}
        {withEvidence.length > 0 ? (
          <div className="mt-6 space-y-6">
            {withEvidence.map((criterion) => (
              <CriterionCard
                key={criterion.code}
                criterion={criterion}
                dimensionName={report.dimensions.find((d) => d.code === criterion.code.split(".")[0])?.name}
                externalJudge={externalJudge}
                utterances={sourceData?.utterances ?? []}
                turns={sourceData?.completed}
                sourcesLoading={sources.loading}
              />
            ))}
          </div>
        ) : (
          <Notice variant="warning" title="本次没有可查看的原文引用" className="mt-4">
            {observed.length
              ? "这份报告未附对应的原文片段。你可以从历史记录打开练习，核对当时的作答。"
              : "各项暂未定级，具体原因见下方说明。未定级的指标不计零分。"}
          </Notice>
        )}

        {notObserved.length > 0 ? (
          <Notice variant="info" title="暂未定级的指标" className="mt-6">
            <ul className="mt-1 list-disc space-y-1 pl-5">
              {notObserved.map((c) => (
                <li key={c.code}>
                  <span className="cs-numeric">{c.code}</span> ·{" "}
                  {pendingLabel(pendingReason(c))}
                  {reportNote(c.note) ? <p className="mt-1 text-help">{reportNote(c.note)}</p> : null}
                </li>
              ))}
            </ul>
          </Notice>
        ) : null}
      </section>

      {report.auxiliaryMetrics?.acoustic ? (
        <AcousticMetricsCard acoustic={report.auxiliaryMetrics.acoustic} />
      ) : null}

      {/* 行动 */}
      <section aria-labelledby="report-action">
        <h2 id="report-action" className="text-h2 font-semibold text-ink">
          下一步练什么
        </h2>
        <Card className="mt-4">
          {hasWeak ? (
            <p className="mb-3 text-body font-medium text-ink">
              这次只选一项练。照下面的建议改写一句原话，再试着不看提示说一遍。
            </p>
          ) : null}
          <ul className="space-y-3 text-body text-ink-soft">
            {weakCriteria.map((criterion) => (
              <li key={criterion.code}>
                <span className="mr-2 font-medium text-ink">
                  {report.dimensions.find((d) => d.criteria.includes(criterion.code))?.name}{" "}
                  <span className="cs-numeric">{criterion.code} · {criterion.level} 级</span>
                </span>
                {criterion.action ? plainFeedback(criterion.action) : "为这一点补充一个具体例子，说明你的做法和理由。"}
              </li>
            ))}
            {weakDimensions.filter((d) => !weakCriteria.some((c) => d.criteria.includes(c.code))).map((dimension) => (
              <li key={dimension.code}>
                「{dimension.name}」本次得分 {dimension.score?.toFixed(1)}。回看该维度的原话，找一处可以补充判断依据的地方。
              </li>
            ))}
            {[...pending].map(([reason, labels]) => (
              <li key={reason ?? "unknown"}>
                <span className="mr-2 font-medium text-ink">{labels.join("、")} · {pendingLabel(reason)}</span>
                {followUp(reason)}
              </li>
            ))}
            {!hasWeak && !hasNotObserved ? (
              <li>{observed.length
                ? "本次已观察到的指标暂无明显薄弱项。换一道题，看看能否在不同约束下同样说清理由和行动。"
                : "本次没有可评分的指标，请在任务库选择一项练习。"}</li>
            ) : null}
          </ul>
          {hasWeak && progressResource.error ? (
            <p className="mt-3 text-help text-ink-soft">暂时无法匹配练习题。可以先到任务库，按本次建议的维度选题。</p>
          ) : null}
          <div className="mt-5 flex flex-wrap items-center gap-3">
            {hasWeak ? (
              progressResource.loading ? (
                <Button variant="primary" disabled loading loadingLabel="正在匹配专项训练">
                  正在匹配专项训练
                </Button>
              ) : targetKey ? (
                <LinkButton href={`/scenario?id=${encodeURIComponent(targetKey)}`} variant="primary">
                  专项复练 · {focusDimension?.name ?? fallbackDim}（{targetKey.toUpperCase()}）
                </LinkButton>
              ) : (
                <LinkButton
                  href={fallbackDim ? `/catalog?dimension=${encodeURIComponent(fallbackDim)}` : "/catalog"}
                  variant="primary"
                >
                  去任务库专项练习
                </LinkButton>
              )
            ) : (disputes || conflicts) && pending.size === Number(!!disputes) + Number(!!conflicts) ? (
              <LinkButton href="#report-rounds" variant="primary">核对逐轮作答</LinkButton>
            ) : hasNotObserved ? (
              <LinkButton
                href={
                  report.scenarioStableKey
                    ? `/scenario?id=${encodeURIComponent(report.scenarioStableKey)}`
                    : "/catalog"
                }
                variant="primary"
              >
                补做本任务测量
              </LinkButton>
            ) : (
              <LinkButton href="/catalog" variant="primary">
                查看全部任务
              </LinkButton>
            )}
            {report.scenarioStableKey && targetKey !== report.scenarioStableKey && (hasWeak || !hasNotObserved) ? (
              <LinkButton href={`/scenario?id=${encodeURIComponent(report.scenarioStableKey)}`} variant="secondary">
                再练本题
              </LinkButton>
            ) : null}
          </div>
          <div className="mt-5 flex flex-wrap items-center gap-3 border-t border-line pt-4">
            <Button
              variant="secondary"
              disabled={!sessionId}
              loading={exporting}
              loadingLabel="正在导出"
              onClick={() => void onExport()}
            >
              下载脱敏报告
            </Button>
            <Button
              variant="secondary"
              disabled={!sessionId}
              onClick={openReceiptDialog}
            >
              导出研究回执包
            </Button>
          </div>
          {exportStatus ? <p className="mt-3 text-help text-ink-soft" role="status">{exportStatus}</p> : null}
          {exportError ? <ErrorAlert className="mt-3" title="报告导出失败" onRetry={() => void onExport()}>{exportError}</ErrorAlert> : null}
          {receiptStatus ? <p className="mt-3 text-help text-ink-soft" role="status">{receiptStatus}</p> : null}
        </Card>
      </section>

      <Dialog
        open={receiptDialogOpen}
        onClose={() => {
          if (receiptExporting) return;
          setReceiptDialogOpen(false);
          setReceiptError(null);
        }}
        title="导出研究回执包"
        footer={
          <>
            <Button
              variant="ghost"
              disabled={receiptExporting}
              onClick={() => {
                setReceiptDialogOpen(false);
                setReceiptError(null);
              }}
            >
              取消
            </Button>
            <Button
              variant="primary"
              disabled={!researchGranted}
              loading={receiptExporting}
              loadingLabel="正在导出回执"
              onClick={() => void onExportReceipt()}
            >
              确认导出回执包
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <p className="text-help text-ink-soft">
            回执包含脱敏后的作答、引用和评分。分享前请检查内容，确认没有能识别个人身份的信息。
            受控练习请沿用原分组、时间点和卷号。
          </p>
          <Notice variant="info" title="研究用途">{researchNote}</Notice>
          <Input
            label="受试者编号（可选）"
            placeholder="例如：P-001"
            help="留空会使用已登记的研究编号或自动生成的代号。请勿填写姓名、账号或联系方式。"
            value={studyPseudonym}
            onChange={(event) => setStudyPseudonym(event.target.value)}
          />
          <Select
            label="研究分组"
            value={studyArm}
            onChange={(event) => setStudyArm(event.target.value as StudyArm | "")}
            options={RECEIPT_ARM_OPTIONS}
          />
          <Select
            label="施测时间点"
            value={timepoint}
            onChange={(event) => setTimepoint(event.target.value as StudyTimepoint | "")}
            options={RECEIPT_TIMEPOINT_OPTIONS}
          />
          <Select
            label="等值卷别"
            value={formId}
            onChange={(event) => setFormId(event.target.value as StudyFormId | "")}
            options={RECEIPT_FORM_OPTIONS}
          />
          {receiptError ? (
            <ErrorAlert title="研究回执导出失败" onRetry={researchGranted ? () => void onExportReceipt() : undefined}>
              {receiptErrorMessage(receiptError)}
            </ErrorAlert>
          ) : null}
          {!researchGranted ? (
            <ConsentGate
              reconfirmResearch
              className="mt-4"
              purposes={["research_participation"]}
              onGranted={() => setReceiptError(null)}
            />
          ) : null}
        </div>
      </Dialog>

      {activeRetryTarget && renderRetry ? (
        <Fragment key={JSON.stringify([principalKey, activeRetryTarget.sessionId, activeRetryTarget.utteranceId, activeRetryTarget.criterionCode])}>
          {renderRetry(activeRetryTarget, closeRetry)}
        </Fragment>
      ) : null}
    </div>
  );
}

export default function ReportPage(): React.JSX.Element {
  return (
    <AppShell
      header={
        <PageHeader
          title="诊断报告"
          subtitle="回看本次作答，挑一句话试着换个说法。"
          breadcrumb={[{ label: "历史记录", href: "/history" }, { label: "诊断报告" }]}
        />
      }
    >
      <Suspense fallback={<ReportFallback />}>
        <ReportContent />
      </Suspense>
    </AppShell>
  );
}

function ReportContent(): React.JSX.Element {
  const params = useSearchParams();
  const { principal, initialized } = useAuth();
  if (initialized && !principal) return <ReportFallback />;
  const service = apiMode() === "live" ? getApiBaseUrl() : null;
  return (
    <ReportBody
      key={JSON.stringify([service, principal?.kind, principal?.id, params.get("session")])}
      sessionId={params.get("session")}
      utterance={params.get("utterance")}
      criterion={params.get("criterion")}
      renderRetry={(target, onClose) => (
        <RoundRetry
          ordinal={target.ordinal}
          question={target.question}
          original={target.original}
          criterionCode={target.criterionCode}
          coach={coachFor(target.criterionCode)}
          onClose={onClose}
          renderVoice={(onBack) => <RetryVoice onBack={onBack} />}
        />
      )}
      renderGoal={(sessionId, scenarioStableKey) => (
        <ReportPracticeGoal sessionId={sessionId} scenarioStableKey={scenarioStableKey} />
      )}
    />
  );
}
