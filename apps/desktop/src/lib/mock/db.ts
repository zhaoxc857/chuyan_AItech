/**
 * Mock API 数据层：浏览器内模拟服务端状态机（localStorage 持久化）。
 *
 * 目标：开发态不等后端即可跑通「注册→目录→练习→等待→报告→历史」；
 * 行为严格按 contracts/openapi/v1.json 与 docs/domain-and-api.md §2 的状态机：
 * - 单会话至多一个未决轮次；每次有意义的状态变更 revision+1；
 * - 按钮权限只由服务端 allowedActions 决定（computeAllowedActions）；
 * - 提交后异步评分（定时器模拟 Worker），刷新后按持久化的 readyAt 恢复；
 * - 报告按 25×(固定权重加权等级均值−1) 复算，未观察到的指标不渲染为 0。
 *
 * Mock 与真实后端的差异（README 已如实记录）：
 * - 口令明文存 localStorage（真实后端 Argon2id + 仅存哈希，永不明文）；
 * - 「会话 cookie」用 X-Mock-Session 头模拟（真实为 HttpOnly/Secure/SameSite=Lax）；
 * - 评分由脚本确定性生成：普通练习单独处理明确回避，其余等级取自 golden 报告样例；
 *   真实后端由独立 judge 流水线两次复采样产出。
 *
 * 移植自参考项目（Vue 版学生端，已下线）的 mock/db.ts（1:1）。t14 起注册开放，邀请码相关
 * 状态与常量已全部移除（账号名唯一约束即全部准入控制）。
 */
import type {
  AcousticMetrics,
  AllowedAction,
  ConfirmSource,
  ConsentPurpose,
  EvidenceRef,
  Modality,
  PrincipalKind,
  Quality,
  Report,
  ResearchReceipt,
  RoleMode,
  SessionDetail,
  SessionListItem,
  SessionState,
  StudyArm,
  StudyFormId,
  StudyTimepoint,
  TurnDetail,
  TurnState,
  TurnSummary,
} from "@/types/models";
import { NOTICE_VERSION, TEXT_MAX_CODEPOINTS } from "@/constants";
import { randomId } from "@/utils/uuid";
import { SIMULATED_ASR_NOTICE } from "@/lib/acoustic";
import { assessDialogue, mockClientBoundary } from "@/lib/engagement";
// 相对路径深度：本文件位于 apps/desktop/src/lib/mock/，上溯 5 层到仓库根，再进 contracts/fixtures。
import releasePack from "../../../../../contracts/fixtures/c01-release-pack.json";
import reportSampleRaw from "../../../../../contracts/fixtures/report-receipt-sample.json";

/** golden 报告样例按 Report 类型读取（JSON 推断为字面量联合，cast 后字段访问稳定）。 */
const reportSample = reportSampleRaw as unknown as Report;

/* ------------------------------------------------------------------ */
/* 类型                                                                */
/* ------------------------------------------------------------------ */

export interface MockSegment {
  segmentId: string;
  text: string;
  startCp: number;
  endCp: number;
}

export interface MockUtterance {
  utteranceId: string;
  role: "student" | "role";
  text: string;
  source?: "typed" | "corrected_asr" | "typed_recovery" | "role_model" | "role_script_fallback";
  segments?: MockSegment[];
  confirmed?: boolean;
  confirmedAt?: string;
  createdAt: string;
}

export interface MockTurn {
  turnId: string;
  sessionId: string;
  ordinal: number;
  state: TurnState;
  modality: Modality;
  roleMode: RoleMode;
  phaseCode: string;
  question: { probeKey?: string; text: string; source?: "model" | "script_fallback" };
  utterances: MockUtterance[];
  asrDraft: TurnDetail["asrDraft"];
  failure: TurnDetail["failure"];
  revision: number;
  createdAt: string;
  updatedAt: string;
  /** 定时器：到点后 ASR_PENDING → TRANSCRIPT_REVIEW（模拟 Worker 语音转写） */
  asrReadyAt?: number | null;
  /** 定时器：到点后 ROLE_PENDING → COMPLETE（模拟 Worker 扮演调用） */
  completeAt: number | null;
  /** 声学参考（供报告汇总展示，不计入主分） */
  acoustic?: AcousticMetrics | null;
}

export interface MockSession {
  sessionId: string;
  principalId: string;
  scenarioStableKey: string;
  scenarioTitle: string;
  releaseId: string;
  state: SessionState;
  revision: number;
  modality: Modality;
  phaseCode: string;
  opening: { roleText: string; phaseCode: string; studentHint: string };
  turns: MockTurn[];
  answeredProbes: string[];
  turnsInPhase: number;
  latestRoleMode: RoleMode;
  report: Report | null;
  conversationEnd?: SessionDetail["conversationEnd"];
  snapshotId: string | null;
  /** 定时器：到点后 SUBMITTED → REPORT_READY / SCORE_FAILED（模拟 Worker 评审） */
  scoreReadyAt: number | null;
  scoreFailNext: boolean;
  controlledMode?: boolean;
  studyArm?: StudyArm | null;
  timepoint?: StudyTimepoint | null;
  formId?: StudyFormId | null;
  createdAt: string;
  updatedAt: string;
  expiresAt: string;
}

export interface MockConsentRecord {
  purpose: ConsentPurpose;
  noticeVersion: string;
  granted: boolean;
  grantedAt: string | null;
  revokedAt: string | null;
}

export interface MockPrincipal {
  id: string;
  kind: PrincipalKind;
  handle: string;
  password: string | null;
  state: "active";
  revision: number;
  consents: Record<ConsentPurpose, MockConsentRecord>;
  createdAt: string;
  expiresAt: string | null;
  deletion: { requested: boolean; state: "DELETING" | "COMPLETED" | null; requestedAt: string | null };
}

export interface MockState {
  version: 1;
  principals: Record<string, MockPrincipal>;
  sessions: Record<string, MockSession>;
  /** principalId → 会话令牌（模拟 HttpOnly cookie 的服务端哈希记录） */
  tokens: Record<string, string>;
  handleIndex: string[];
  /** 未登录（注册前）的 CSRF token；真实服务端此时会先建临时浏览器会话 */
  anonCsrf: string;
  /** 会话令牌 → 绑定的 CSRF token（与 services/platform/security/sessions.py 同构） */
  csrfBySession: Record<string, string>;
  idempotency: Record<string, { method: string; path: string; bodyHash: string; status: number; body: unknown; at: number; token?: string }>;
}

/* ------------------------------------------------------------------ */
/* 脚本常量（来自 contracts/fixtures/c01-release-pack.json）              */
/* ------------------------------------------------------------------ */

const pack = releasePack;
const scenario = pack.content.scenario;
const rubric = pack.content.rubric;
const endRules = scenario.endRules;
const providerProfile = pack.providerProfile;

export const SCENARIO_KEY = scenario.stableKey;
export const RELEASE_ID = pack.releaseId;
export const MAX_COMPLETED_TURNS = endRules.maxCompletedTurns;
export const MIN_COMPLETED_TURNS = endRules.minCompletedTurns;
export const SESSION_MINUTES = endRules.timeLimitMinutes;
export { TEXT_MAX_CODEPOINTS };

interface PhaseDef { code: string; name: string; objective: string; order: number; probes: { probeKey: string; text: string }[] }

const PHASES: PhaseDef[] = scenario.phases
  .map((p) => ({
    code: p.code,
    name: p.name,
    objective: p.objective,
    order: p.order,
    probes: (p.probes ?? []).map((probe) => ({ probeKey: probe.probeKey, text: probe.text })),
  }))
  .sort((a, b) => a.order - b.order);

const FALLBACK_PROBES: Record<string, { probeKey: string; text: string }> = {};
for (const fb of scenario.fallbackProbes ?? []) {
  FALLBACK_PROBES[fb.phaseCode] = { probeKey: fb.probeKey, text: fb.text };
}

/** 确定性推进规则（与脚本 advance 一致；deadline_probe 的 fact_disclosed 由角色预审表达满足）。 */
const PHASE_ADVANCE: Record<string, { minTurns: number; requiredProbe?: string; fallbackAfterTurns: number }> = {
  impact_ack: { minTurns: 3, requiredProbe: "probe.impact.constraint", fallbackAfterTurns: 3 },
  deadline_probe: { minTurns: 1, fallbackAfterTurns: 1 },
  options_compare: { minTurns: 3, requiredProbe: "probe.options.evidence", fallbackAfterTurns: 3 },
};

const EARLY_SUBMIT_FROM_ORDER = PHASES.find((p) => p.code === endRules.earlySubmitFromPhase)?.order ?? PHASES.length;
const TERMINAL_PHASE = endRules.terminalPhase;

/* ------------------------------------------------------------------ */
/* 持久化                                                              */
/* ------------------------------------------------------------------ */

const STORAGE_KEY = "career-sim.mock.v1";
const TOKEN_KEY = "career-sim.mock.session-token";
const SPEED_KEY = "career-sim.mock.speed";
const SCORE_FAIL_KEY = "career-sim.mock.scorefail";
const FALLBACK_KEY = "career-sim.mock.fallback";
const ASR_EGRESS_KEY = "career-sim.mock.asr_egress";
const TTS_FAULT_KEY = "career-sim.mock.tts_fault";

export function mockAsrRequiresEgress(): boolean {
  try {
    return globalThis.localStorage?.getItem(ASR_EGRESS_KEY) === "1";
  } catch {
    return false;
  }
}

export function mockTtsFault(): string | null {
  try {
    return globalThis.localStorage?.getItem(TTS_FAULT_KEY) ?? null;
  } catch {
    return null;
  }
}

/** 演示调速：localStorage career-sim.mock.speed=fast 时压缩等待时长。 */
export function speedFactor(): number {
  try {
    return globalThis.localStorage?.getItem(SPEED_KEY) === "fast" ? 0.2 : 1;
  } catch {
    return 1;
  }
}

export function scoreFailEnabled(): boolean {
  try {
    return globalThis.localStorage?.getItem(SCORE_FAIL_KEY) === "1";
  } catch {
    return false;
  }
}

export function clearScoreFailFlag(): void {
  try {
    globalThis.localStorage?.removeItem(SCORE_FAIL_KEY);
  } catch {
    /* 忽略：无存储环境 */
  }
}

/**
 * 演示开关：localStorage career-sim.mock.fallback=1 时，**下一轮**改用当前阶段的
 * 预审固定追问（fallbackProbes），并把该轮标记为 roleMode=script_fallback。
 *
 * 用途：mock 的确定性推进总是先用完阶段内的主探针，正常流程走不到故障降级分支；
 * 没有这个开关，练习页的「固定话术」徽标与 `script_fallback` 口径在 mock 模式无法
 * 走查（只能等真实后端）。一次性生效，用后即清，与 scorefail 开关同模式。
 */
export function fallbackEnabled(): boolean {
  try {
    return globalThis.localStorage?.getItem(FALLBACK_KEY) === "1";
  } catch {
    return false;
  }
}

export function clearFallbackFlag(): void {
  try {
    globalThis.localStorage?.removeItem(FALLBACK_KEY);
  } catch {
    /* 忽略：无存储环境 */
  }
}

function freshState(): MockState {
  return {
    version: 1,
    principals: {},
    sessions: {},
    tokens: {},
    handleIndex: [],
    anonCsrf: `mock-csrf-anon-${newId()}`,
    csrfBySession: {},
    idempotency: {},
  };
}

let cache: MockState | null = null;

export function getState(): MockState {
  if (cache) return cache;
  try {
    const raw = globalThis.localStorage?.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw) as MockState;
      if (parsed && parsed.version === 1) {
        cache = parsed;
        return cache;
      }
    }
  } catch {
    /* 忽略损坏的本地状态，重置为初始状态 */
  }
  cache = freshState();
  saveState();
  return cache;
}

export function saveState(): void {
  if (!cache) return;
  try {
    globalThis.localStorage?.setItem(STORAGE_KEY, JSON.stringify(cache));
  } catch {
    /* 忽略：隐私模式等无存储场景，状态仅保留在内存 */
  }
}

export function resetState(): void {
  cache = freshState();
  saveState();
  try {
    globalThis.localStorage?.removeItem(TOKEN_KEY);
  } catch {
    /* 忽略 */
  }
}

/* 令牌（模拟会话 cookie） */

export function getToken(): string | null {
  try {
    return globalThis.localStorage?.getItem(TOKEN_KEY) ?? null;
  } catch {
    return null;
  }
}

export function setToken(token: string | null): void {
  try {
    if (token) globalThis.localStorage?.setItem(TOKEN_KEY, token);
    else globalThis.localStorage?.removeItem(TOKEN_KEY);
  } catch {
    /* 忽略 */
  }
}

export function principalFromToken(token: string | null): MockPrincipal | null {
  if (!token) return null;
  const state = getState();
  for (const [principalId, stored] of Object.entries(state.tokens)) {
    if (stored === token) {
      const principal = state.principals[principalId];
      if (principal && principal.deletion.state !== "DELETING") return principal;
      return null;
    }
  }
  return null;
}

/* ------------------------------------------------------------------ */
/* 领域操作                                                            */
/* ------------------------------------------------------------------ */

export function nowIso(): string {
  return new Date().toISOString();
}

function newId(): string {
  return randomId();
}

function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

export function createPrincipal(kind: PrincipalKind, handle: string, password: string | null): MockPrincipal {
  const state = getState();
  const id = newId();
  const principal: MockPrincipal = {
    id,
    kind,
    handle,
    password,
    state: "active",
    revision: 1,
    consents: {
      training_notice: blankConsent("training_notice"),
      text_egress: blankConsent("text_egress"),
      voice_asr_egress: blankConsent("voice_asr_egress"),
      research_participation: blankConsent("research_participation"),
    },
    createdAt: nowIso(),
    expiresAt: kind === "guest" ? new Date(Date.now() + 24 * 3600 * 1000).toISOString() : new Date(Date.now() + 7 * 24 * 3600 * 1000).toISOString(),
    deletion: { requested: false, state: null, requestedAt: null },
  };
  state.principals[id] = principal;
  state.handleIndex.push(handle);
  saveState();
  return principal;
}

function blankConsent(purpose: ConsentPurpose): MockConsentRecord {
  return { purpose, noticeVersion: NOTICE_VERSION, granted: false, grantedAt: null, revokedAt: null };
}

/**
 * 签发会话令牌，并**轮换绑定到该会话的 CSRF token**（与真实服务端一致：
 * 注册/登录/访客都换新会话令牌，旧 CSRF 立刻失效）。
 * 这正是 live 联调踩过的坑——mock 必须复现该语义，否则前端回归在 mock 模式抓不到。
 */
export function issueToken(principalId: string): string {
  const state = getState();
  const token = `mock-session-${newId()}`;
  state.tokens[principalId] = token;
  state.csrfBySession[token] = `mock-csrf-${newId()}`;
  saveState();
  return token;
}

/** 取（按需签发）某个会话令牌绑定的 CSRF token。 */
export function csrfForSession(sessionToken: string | null): string {
  const state = getState();
  if (!sessionToken) {
    if (!state.anonCsrf) state.anonCsrf = `mock-csrf-anon-${newId()}`;
    return state.anonCsrf;
  }
  if (!state.csrfBySession[sessionToken]) state.csrfBySession[sessionToken] = `mock-csrf-${newId()}`;
  return state.csrfBySession[sessionToken];
}

/** 校验请求头里的 CSRF token 是否绑定当前会话（无会话则绑定匿名 token）。 */
export function isCsrfValid(supplied: string | undefined, sessionToken: string | null): boolean {
  if (!supplied) return false;
  return supplied === csrfForSession(sessionToken);
}

export function revokeToken(token: string | null): void {
  if (!token) return;
  const state = getState();
  for (const [principalId, stored] of Object.entries(state.tokens)) {
    if (stored === token) delete state.tokens[principalId];
  }
  saveState();
}

/* ---------------- 会话 ---------------- */

export function pendingTurnOf(session: MockSession): MockTurn | null {
  return session.turns.find((t) => t.state !== "COMPLETE" && t.state !== "DISCARDED") ?? null;
}

export function completedTurnsOf(session: MockSession): MockTurn[] {
  return session.turns.filter((t) => t.state === "COMPLETE");
}

export function hasScriptFallback(session: MockSession): boolean {
  return session.turns.some((turn) => turn.state === "COMPLETE" && turn.roleMode === "script_fallback");
}

function phaseOrder(code: string): number {
  return PHASES.find((p) => p.code === code)?.order ?? 0;
}

export function canSubmit(session: MockSession): boolean {
  if (pendingTurnOf(session)) return false;
  const completed = completedTurnsOf(session).length;
  if (completed < MIN_COMPLETED_TURNS) return false;
  if (completed >= MAX_COMPLETED_TURNS) return true;
  return phaseOrder(session.phaseCode) >= EARLY_SUBMIT_FROM_ORDER;
}

function completedAnswer(turn: MockTurn) {
  // 兼容只存已完成句段的旧演示样本。情绪判定另要求明确确认的原文。
  return turn.utterances.find((u) => u.role === "student" && u.confirmed !== false);
}

function dialogueAnswers(session: MockSession, turns: MockTurn[]) {
  if (session.controlledMode) return [];
  return turns.map(t => {
    const student = completedAnswer(t);
    return student?.confirmed ? student.text : "";
  });
}

// C01 的短追问仍沿用原考察点，不预设学员已给出方案或分工。
const SHORT_PROBES: Record<string, string> = {
  "probe.impact.scope": "延期两天，我的验收要跟着往后挪吗？",
  "probe.impact.constraint": "您需要我确认哪个时间节点，才能判断影响？",
  "probe.deadline.hard": "是截止时间没说清楚，还是试用范围需要确认？",
  "probe.options.compare": "周五要试核心流程，还有哪些补救办法？",
  "probe.options.owner": "至少告诉我，这件事谁来跟进？",
  "probe.options.evidence": "现在有什么进度是我能核实的？",
  "probe.update.cadence": "您最晚什么时候能给我个准信？",
};

function clientReply(session: MockSession, turns: MockTurn[], probe?: { probeKey: string; text: string }): string {
  const answers = dialogueAnswers(session, turns);
  const signals = assessDialogue(answers);
  const {stage} = mockClientBoundary(answers);
  const last = signals.at(-1);
  const previous = signals.at(-2);
  if (!probe) return last?.streak ? "我还没等到明确答复，今天先谈到这里。" : "谢谢您的说明，本次交流到此结束。";
  if (!last) return probe.text;
  const question = SHORT_PROBES[probe.probeKey] ?? probe.text;
  if (stage === "warning") return "我来问的是延期怎么处理。您再这样骂人，我就不谈了。";
  if (stage === "apology") return "您的道歉我听到了。刚才那句话我还是有点介意，您接着说吧。";
  if (stage === "rebuilding") return "好，那我先等您落实。" + question;
  if (stage === "guarded") {
    if (last.kind === "deflection") return "我当然生气。您刚才那样说我，还指望我笑着跟您聊吗？";
    if (last.kind === "punctuation") return previous?.kind === "punctuation"
      ? "又一个问号。我需要的是一句解释，您刚才到底什么意思？"
      : "我没看懂这个问号。您对刚才那句话就没什么要解释的吗？";
    if (last.kind === "dismissal") return "您刚才那样说我，现在连谈都不愿意谈了？";
    if (last.kind === "hostility") return "您这语气，我实在没法接。咱们能好好说话吗？";
    return "刚才那句话让我挺难受的。我还是想听个准信。" + question;
  }
  if (!last.streak) {
    if (last.kind === "boundary") return "我理解您的难处，咱们把能做的部分先说清楚。" + probe.text;
    if (last.kind === "constructive") return "听您这么说，我放心了一些。" + probe.text;
    if (previous?.tension && last.kind === "repair") {
      return "好，谢谢您愿意继续谈。" + probe.text;
    }
    return probe.text;
  }
  if (last.kind === "hostility") return "这话让我很不舒服。请尊重彼此，我们就事论事。" + question;
  if (last.kind === "dismissal") {
    return (last.tension >= 3 ? "您一再推脱，我确实很失望。" : "听您这么说，我更着急了。") + question;
  }
  if (last.kind === "deflection") {
    return (last.tension >= 2 ? "我确实有些生气，但我更担心上线。" : "我当然着急，我这边也得给团队一个交代。") + question;
  }
  if (previous?.kind !== "punctuation") return "我只看到了标点，没懂您的意思。" + question;
  if (last.streak >= 5) {
    if (probe.probeKey === "probe.update.cadence") return "我不能再这么等下去了。" + question;
    return probe.probeKey === "probe.options.owner" ? question : "我还是没法向团队交代。" + question;
  }
  return "又只有标点，我有点失望。" + question;
}

/** 下一句角色发言（固定开场或下一个未答追问；故障固定追问在主线用尽后兜底）。 */
export function nextQuestion(session: MockSession): { probeKey?: string; text: string } | null {
  if (session.conversationEnd) return null;
  const completed = completedTurnsOf(session);
  if (!completed.length) {
    return { text: session.opening.roleText };
  }
  // 演示开关：强制本轮走故障降级分支（预审固定追问），见 fallbackEnabled 注释。
  const forced = FALLBACK_PROBES[session.phaseCode];
  if (fallbackEnabled() && forced && !session.answeredProbes.includes(forced.probeKey)) {
    return forced;
  }
  const phase = PHASES.find((p) => p.code === session.phaseCode);
  if (!phase) return null;
  const nextProbe = phase.probes.find((p) => !session.answeredProbes.includes(p.probeKey));
  if (nextProbe) return { probeKey: nextProbe.probeKey, text: clientReply(session, completed, nextProbe) };
  const advance = PHASE_ADVANCE[session.phaseCode];
  const fallback = FALLBACK_PROBES[session.phaseCode];
  if (fallback && !session.answeredProbes.includes(fallback.probeKey) && session.turnsInPhase < (advance?.fallbackAfterTurns ?? 2)) {
    return { probeKey: fallback.probeKey, text: fallback.text };
  }
  return null;
}

/** 服务端 allowedActions：前端只按此渲染按钮，不从本地计数推断权限。 */
export function computeAllowedActions(session: MockSession): AllowedAction[] {
  switch (session.state) {
    case "OPEN": {
      const actions: AllowedAction[] = ["view_status"];
      const pending = pendingTurnOf(session);
      const completed = completedTurnsOf(session).length;
      if (!pending && completed < MAX_COMPLETED_TURNS && nextQuestion(session)) actions.push("create_turn");
      if (canSubmit(session)) actions.push("submit");
      actions.push("abandon", "delete_session");
      return actions;
    }
    case "SUBMITTED":
      return ["view_status", "delete_session"];
    case "SCORE_FAILED":
      return ["view_status", "retry_score", "delete_session"];
    case "REPORT_READY":
      return ["view_status", "view_report", "export_report", "delete_session"];
    default:
      return ["view_status", "delete_session"];
  }
}

export function sessionProgress(session: MockSession): SessionDetail["progress"] {
  const completed = completedTurnsOf(session).length;
  const pending = pendingTurnOf(session);
  const open = session.state === "OPEN";
  return {
    completedTurns: completed,
    maxCompletedTurns: MAX_COMPLETED_TURNS,
    minCompletedTurns: MIN_COMPLETED_TURNS,
    currentPhaseCode: session.phaseCode,
    phases: PHASES.map((p) => ({
      code: p.code,
      name: p.name,
      status: open ? (p.order < phaseOrder(session.phaseCode) ? "completed" : p.code === session.phaseCode ? "active" : "upcoming") : "completed",
    })),
    canSubmit: open && canSubmit(session),
    pendingTurn: pending ? { turnId: pending.turnId, state: pending.state } : null,
  };
}

export function createSession(
  principalId: string,
  modality: Modality,
  options?: {
    controlledMode?: boolean;
    studyArm?: StudyArm | null;
    timepoint?: StudyTimepoint | null;
    formId?: StudyFormId | null;
  },
): MockSession {
  const state = getState();
  const sessionId = newId();
  const now = Date.now();
  const session: MockSession = {
    sessionId,
    principalId,
    scenarioStableKey: SCENARIO_KEY,
    scenarioTitle: scenario.title,
    releaseId: RELEASE_ID,
    state: "OPEN",
    revision: 1,
    modality,
    phaseCode: scenario.opening.phaseCode,
    opening: {
      roleText: scenario.opening.roleText,
      phaseCode: scenario.opening.phaseCode,
      studentHint: scenario.opening.studentHint,
    },
    turns: [],
    answeredProbes: [],
    turnsInPhase: 0,
    latestRoleMode: "model",
    report: null,
    snapshotId: null,
    scoreReadyAt: null,
    scoreFailNext: false,
    controlledMode: Boolean(options?.controlledMode),
    studyArm: options?.studyArm ?? null,
    timepoint: options?.timepoint ?? null,
    formId: options?.formId ?? null,
    createdAt: new Date(now).toISOString(),
    updatedAt: new Date(now).toISOString(),
    expiresAt: new Date(now + SESSION_MINUTES * 60 * 1000).toISOString(),
  };
  state.sessions[sessionId] = session;
  saveState();
  return session;
}

/* ---------------- 轮次 ---------------- */

/** 句段切分：按句末标点切，码点边界连续（契约校验要求）。 */
export function segmentAnswer(text: string): MockSegment[] {
  const points = Array.from(text);
  const segments: MockSegment[] = [];
  let start = 0;
  const flush = (end: number) => {
    if (end > start) {
      const slice = points.slice(start, end).join("");
      segments.push({ segmentId: `s${segments.length + 1}`, text: slice, startCp: start, endCp: end });
      start = end;
    }
  };
  for (let i = 0; i < points.length; i += 1) {
    if ("。！？；!?;".includes(points[i])) flush(i + 1);
  }
  flush(points.length);
  if (segments.length === 0) {
    segments.push({ segmentId: "s1", text, startCp: 0, endCp: points.length });
  }
  // 单句段超过 500 码点时按 500 硬切（schema maxItems 8 / 单段 500）
  const out: MockSegment[] = [];
  for (const seg of segments) {
    if (Array.from(seg.text).length <= 500) {
      out.push(seg);
      continue;
    }
    const segPoints = Array.from(seg.text);
    for (let i = 0; i < segPoints.length; i += 500) {
      const part = segPoints.slice(i, i + 500).join("");
      out.push({ segmentId: `s${out.length + 1}`, text: part, startCp: seg.startCp + i, endCp: seg.startCp + i + Array.from(part).length });
    }
  }
  return out.slice(0, 8).map((seg, idx) => ({ ...seg, segmentId: `s${idx + 1}` }));
}

export function createTurn(session: MockSession, text: string): MockTurn {
  const question = nextQuestion(session);
  if (!question) throw new Error("NO_QUESTION");
  // 降级判定：固定追问（fallback.*）即 docs/domain-and-api.md 的 script_fallback 口径，
  // 必须如实标记 roleMode，报告侧才会记录 scriptFallbackUsed（不伪造模型答复）。
  const degraded = question.probeKey?.startsWith("fallback.") ?? false;
  if (degraded) clearFallbackFlag();
  const roleMode: RoleMode = degraded ? "script_fallback" : "model";
  const ordinal = session.turns.length + 1;
  const now = nowIso();
  const segments = segmentAnswer(text);
  const turn: MockTurn = {
    turnId: newId(),
    sessionId: session.sessionId,
    ordinal,
    state: "ROLE_PENDING",
    modality: "text",
    roleMode,
    phaseCode: session.phaseCode,
    question: { ...question, source: degraded ? "script_fallback" : "model" },
    utterances: [
      {
        utteranceId: `role-${pad2(ordinal)}`,
        role: "role",
        text: question.text,
        source: degraded ? "role_script_fallback" : "role_model",
        createdAt: now,
      },
      {
        utteranceId: `answer-${pad2(ordinal)}`,
        role: "student",
        text,
        source: "typed",
        segments,
        confirmed: true,
        confirmedAt: now,
        createdAt: now,
      },
    ],
    asrDraft: null,
    failure: null,
    revision: session.revision + 1,
    createdAt: now,
    updatedAt: now,
    completeAt: Date.now() + Math.round(1500 * speedFactor()),
  };
  session.turns.push(turn);
  session.revision += 1;
  session.latestRoleMode = roleMode;
  session.updatedAt = nowIso();
  saveState();
  return turn;
}

export function createVoiceTurn(session: MockSession): MockTurn {
  const question = nextQuestion(session);
  if (!question) throw new Error("NO_QUESTION");
  const degraded = question.probeKey?.startsWith("fallback.") ?? false;
  if (degraded) clearFallbackFlag();
  const roleMode: RoleMode = degraded ? "script_fallback" : "model";
  const ordinal = session.turns.length + 1;
  const now = nowIso();
  const turn: MockTurn = {
    turnId: newId(),
    sessionId: session.sessionId,
    ordinal,
    state: "ASR_PENDING",
    modality: "voice",
    roleMode,
    phaseCode: session.phaseCode,
    question: { ...question, source: degraded ? "script_fallback" : "model" },
    utterances: [
      {
        utteranceId: `role-${pad2(ordinal)}`,
        role: "role",
        text: question.text,
        source: degraded ? "role_script_fallback" : "role_model",
        createdAt: now,
      },
    ],
    asrDraft: null,
    failure: null,
    revision: session.revision + 1,
    createdAt: now,
    updatedAt: now,
    asrReadyAt: null,
    completeAt: null,
    acoustic: null,
  };
  session.turns.push(turn);
  session.revision += 1;
  session.latestRoleMode = roleMode;
  session.updatedAt = nowIso();
  saveState();
  return turn;
}

function buildSyntheticAcoustic(text: string, durationMs?: number): AcousticMetrics {
  const effectiveSpeechSec = durationMs && durationMs > 0 ? Math.max(1.5, Math.round((durationMs / 1000) * 10) / 10) : 10.5;
  const chars = Array.from(text.replace(/[\s，。！？；：、,.!?;:]/g, "")).length;
  const speechRateCharsPerMin = Math.round(((chars / effectiveSpeechSec) * 60) * 10) / 10;
  return {
    speechRateCharsPerMin,
    pauseCount: 2,
    totalPauseSec: 1.4,
    meanPauseSec: 0.7,
    fillerWordCount: 1,
    fillerRate: 0.03,
    effectiveSpeechSec,
    sampleCount: 1,
    notice: SIMULATED_ASR_NOTICE,
  };
}

export function attachVoiceAudio(session: MockSession, turn: MockTurn, durationMs?: number): void {
  const sampleText = "我理解您对项目交付节奏的担忧。我会先对齐当前阻塞原因和关键里程碑，再给出可落地的替代推进方案与风险缓冲措施。";
  turn.acoustic = buildSyntheticAcoustic(sampleText, durationMs);
  turn.asrReadyAt = Date.now() + Math.round(900 * speedFactor());
  turn.updatedAt = nowIso();
  session.revision += 1;
  turn.revision = session.revision;
  session.updatedAt = nowIso();
  saveState();
}

export function completeAsrTurn(sessionId: string, turnId: string): void {
  const state = getState();
  const session = state.sessions[sessionId];
  if (!session) return;
  const turn = session.turns.find((t) => t.turnId === turnId);
  if (!turn || turn.state !== "ASR_PENDING") return;
  const draftText = "我理解您对项目交付节奏的担忧。我会先对齐当前阻塞原因和关键里程碑，再给出可落地的替代推进方案与风险缓冲措施。";
  turn.state = "TRANSCRIPT_REVIEW";
  turn.asrReadyAt = null;
  turn.asrDraft = {
    text: draftText,
    editable: true,
    quality: "complete",
    acoustic: turn.acoustic ?? buildSyntheticAcoustic(draftText),
    expiresAt: new Date(Date.now() + 24 * 3600 * 1000).toISOString(),
  };
  turn.updatedAt = nowIso();
  session.revision += 1;
  turn.revision = session.revision;
  session.updatedAt = nowIso();
  saveState();
}

export function confirmVoiceTurn(session: MockSession, turn: MockTurn, text: string, source: ConfirmSource): void {
  const now = nowIso();
  const segments = segmentAnswer(text);
  const existingIdx = turn.utterances.findIndex((u) => u.role === "student");
  const studentUtterance: MockUtterance = {
    utteranceId: `answer-${pad2(turn.ordinal)}`,
    role: "student",
    text,
    source,
    segments,
    confirmed: true,
    confirmedAt: now,
    createdAt: now,
  };
  if (existingIdx >= 0) turn.utterances[existingIdx] = studentUtterance;
  else turn.utterances.push(studentUtterance);
  turn.asrDraft = null;
  turn.failure = null;
  turn.asrReadyAt = null;
  turn.state = "ROLE_PENDING";
  turn.completeAt = Date.now() + Math.round(1500 * speedFactor());
  turn.updatedAt = now;
  session.revision += 1;
  turn.revision = session.revision;
  session.updatedAt = now;
  saveState();
}

export function discardVoiceTurn(session: MockSession, turn: MockTurn): void {
  const now = nowIso();
  turn.asrDraft = null;
  turn.failure = null;
  turn.asrReadyAt = null;
  turn.completeAt = null;
  turn.acoustic = null;
  turn.state = "DISCARDED";
  turn.updatedAt = now;
  session.revision += 1;
  turn.revision = session.revision;
  session.updatedAt = now;
  saveState();
}

/** Worker：完成本轮并推进阶段，回复使用学生下一轮实际要回答的问题。 */
export function completeTurn(sessionId: string, turnId: string): void {
  const state = getState();
  const session = state.sessions[sessionId];
  if (!session) return;
  const turn = session.turns.find((t) => t.turnId === turnId);
  if (!turn || turn.state === "COMPLETE") return;
  const now = nowIso();
  turn.state = "COMPLETE";
  turn.updatedAt = now;
  turn.completeAt = null;
  if (turn.question.probeKey && !session.answeredProbes.includes(turn.question.probeKey)) {
    session.answeredProbes.push(turn.question.probeKey);
  }
  session.turnsInPhase += 1;
  const advance = PHASE_ADVANCE[session.phaseCode];
  if (advance) {
    const ready =
      session.turnsInPhase >= advance.fallbackAfterTurns ||
      (session.turnsInPhase >= advance.minTurns && (!advance.requiredProbe || session.answeredProbes.includes(advance.requiredProbe)));
    if (ready) {
      const nextPhase = PHASES.find((p) => p.order === phaseOrder(session.phaseCode) + 1);
      if (nextPhase) {
        session.phaseCode = nextPhase.code;
        session.turnsInPhase = 0;
      }
    }
  }
  const completed = completedTurnsOf(session);
  const boundary = mockClientBoundary(dialogueAnswers(session, completed));
  if (boundary.stage === "ended") {
    session.conversationEnd = {
      reason: "repeated_hostility", turn: turn.ordinal,
      message: "我已经说过了，别再骂人。今天就谈到这儿，延期的事我会另找人对接。",
    };
  }
  const next = computeAllowedActions(session).includes("create_turn") ? nextQuestion(session) : null;
  const existingRoleIdx = turn.utterances.findIndex((u) => u.role === "role");
  const roleUtterance: MockUtterance = {
    utteranceId: `role-${pad2(turn.ordinal)}`,
    role: "role",
    text: session.conversationEnd?.message ?? next?.text ?? clientReply(session, completed),
    source: turn.roleMode === "script_fallback" ? "role_script_fallback" : "role_model",
    createdAt: now,
  };
  if (existingRoleIdx >= 0) turn.utterances[existingRoleIdx] = roleUtterance;
  else turn.utterances.unshift(roleUtterance);
  if (session.conversationEnd) {
    submitSession(session);
    return;
  }
  session.revision += 1;
  session.updatedAt = nowIso();
  saveState();
}

/* ---------------- 提交与评分 ---------------- */

export function submitSession(session: MockSession): string {
  const snapshotId = newId();
  session.snapshotId = snapshotId;
  session.state = "SUBMITTED";
  session.revision += 1;
  session.updatedAt = nowIso();
  session.scoreFailNext = scoreFailEnabled();
  session.scoreReadyAt = Date.now() + Math.round(4500 * speedFactor());
  saveState();
  return snapshotId;
}

export function retryScore(session: MockSession): void {
  session.state = "SUBMITTED";
  session.scoreFailNext = scoreFailEnabled();
  session.scoreReadyAt = Date.now() + Math.round(4500 * speedFactor());
  session.revision += 1;
  session.updatedAt = nowIso();
  saveState();
}

export function abandonSession(session: MockSession): void {
  session.state = "ABANDONED";
  session.revision += 1;
  session.updatedAt = nowIso();
  saveState();
}

export function deleteSession(session: MockSession): void {
  session.state = "DELETING";
  session.revision += 1;
  session.updatedAt = nowIso();
  saveState();
}

/** Worker：评分完成 → REPORT_READY（确定性生成，见文件头说明）。 */
export function finishScore(sessionId: string): void {
  const state = getState();
  const session = state.sessions[sessionId];
  if (!session || session.state !== "SUBMITTED") return;
  if (session.scoreFailNext) {
    session.state = "SCORE_FAILED";
    session.scoreFailNext = false;
    clearScoreFailFlag();
    session.scoreReadyAt = null;
    session.revision += 1;
    session.updatedAt = nowIso();
    saveState();
    return;
  }
  session.report = buildReport(session);
  session.state = "REPORT_READY";
  session.scoreReadyAt = null;
  session.revision += 1;
  session.updatedAt = nowIso();
  saveState();
}

/* ---------------- 报告生成（25×(加权等级均值−1) 复算） ---------------- */

const GOLDEN_LEVELS: Record<string, number | null> = {};
const GOLDEN_STABILITY: Record<string, { resampleLevel: number | null; agreement: "exact" | "within_tolerance" | "disagreement" }> = {};
for (const c of reportSample.criteria) {
  GOLDEN_LEVELS[c.code] = c.level ?? null;
  if (c.stability) {
    GOLDEN_STABILITY[c.code] = { resampleLevel: c.stability.resampleLevel, agreement: c.stability.agreement };
  }
}

const GOLDEN_TEXT: Record<string, { example: string; note?: string }> = {};
for (const c of reportSample.criteria) {
  GOLDEN_TEXT[c.code] = { example: c.example ?? "", note: c.note };
}

interface BoundBehavior {
  code: string;
  dimensionCode: string;
  description: string;
  observable: string;
  required: boolean;
  probeKeys: string[];
}

const BOUND_BEHAVIORS: BoundBehavior[] = [];
for (const dim of rubric.dimensions) {
  for (const beh of dim.behaviors) {
    if (!beh.bound) continue;
    BOUND_BEHAVIORS.push({
      code: beh.code, dimensionCode: dim.code, description: beh.description, observable: beh.observable,
      required: beh.required === true, probeKeys: beh.probeKeys ?? [],
    });
  }
}

export function mockBindsCriterion(dimensionCode: string, criterionCode: string): boolean {
  return BOUND_BEHAVIORS.some(item => item.dimensionCode === dimensionCode && item.code === criterionCode);
}

function evidenceFor(turn: MockTurn): EvidenceRef[] {
  const student = completedAnswer(turn);
  const segment = student?.segments?.[0];
  if (!student || !segment?.text) return [];
  const points = Array.from(segment.text).slice(0, 120);
  return [{
    utteranceId: student.utteranceId, segmentId: segment.segmentId,
    quote: points.join(""), startCp: 0, endCp: points.length,
  }];
}

export function buildReport(session: MockSession): Report {
  const completed = completedTurnsOf(session);
  const withAnswers = completed.filter(completedAnswer);
  const answers = dialogueAnswers(session, withAnswers);
  const signals = assessDialogue(answers);
  const boundary = mockClientBoundary(answers);
  const negative = new Set(withAnswers.filter((_, i) => signals[i]?.streak));
  // 一次反问或单发标点还不足以判低分。补救或正常作答也会解除整场回避判定。
  const onlyAvoidance = negative.size === withAnswers.length &&
    (negative.size >= 2 || signals[0]?.kind === "dismissal" || signals[0]?.kind === "hostility");

  const criteria: Report["criteria"] = BOUND_BEHAVIORS.map((beh) => {
    if (beh.code === "D5.1" && session.conversationEnd && boundary.stage === "ended") {
      const evidence = withAnswers.filter((turn, i) => i === boundary.warnedAt || turn.ordinal === session.conversationEnd?.turn)
        .flatMap(evidenceFor);
      if (evidence.length === 2) return {
        code: beh.code, status: "observed" as const, level: 1, evidence,
        finding: "客户已经提醒过你，随后再次受到人身攻击。沟通中断，双方没能继续商量延期安排。",
        action: "先为刚才的话道歉，说明分歧在哪里，再提出自己能负责的一步。",
        example: "抱歉，我刚才不该骂人。验收时间我还不敢答应，我先核对进度，下午给您准信。",
      };
    }
    if (beh.code === "D5.1" && onlyAvoidance) {
      const evidence = withAnswers.filter((_, i) => i < 2 || i === withAnswers.length - 1).flatMap(evidenceFor);
      if (evidence.length) return {
        code: beh.code, status: "observed" as const, level: 1, evidence,
        finding: withAnswers.length > 1
          ? "连续几轮都没有回应客户对延期的担心，对方仍不知道验收该怎么安排。"
          : "直接拒绝了客户的请求，没有回应延期对验收的影响。",
        action: "先回应对方最担心的事，再确认一个会影响安排的时间点。",
        example: "我理解您担心延期会耽误验收。您最晚哪天需要试用？我先核实哪些流程能按时交付。",
      };
    }
    const level = GOLDEN_LEVELS[beh.code];
    const probeTurns = withAnswers.filter((t) => t.question.probeKey && beh.probeKeys.includes(t.question.probeKey));
    // 仅当推进到终态阶段后，才允许把终局作答作为兜底证据（对应 golden 中 D4.3 引用
    // answer-05 的口径）；提前提交不兜底，未问到的指标按「未观察到」处理。
    const lastTurn = withAnswers[withAnswers.length - 1];
    const fallbackTurn = lastTurn && lastTurn.phaseCode === TERMINAL_PHASE ? lastTurn : undefined;
    if (!probeTurns.length && !fallbackTurn) {
      return {
        code: beh.code,
        status: "not_observed" as const,
        notObservedReason: "no_opportunity" as const,
        note: "本次练习未出现考察该指标的提问或作答机会。",
      };
    }
    const turn = probeTurns.find(t => !negative.has(t)) ?? fallbackTurn;
    const evidence = turn && !negative.has(turn) ? evidenceFor(turn) : [];
    if (!evidence.length || level === null || level === undefined) {
      return {
        code: beh.code,
        status: "not_observed" as const,
        notObservedReason: "no_valid_evidence" as const,
        note: (evidence.length ? GOLDEN_TEXT[beh.code]?.note : undefined) ?? "作答中没有可采纳的有效证据，这不计入低分。",
      };
    }
    const stability = GOLDEN_STABILITY[beh.code];
    return {
      code: beh.code,
      status: "observed" as const,
      level,
      evidence,
      // 浏览器演示只借用样例等级。样例人物的表现不能当作当前用户的评语。
      finding: `本项演示如何评价「${beh.description}」。`,
      action: `对照原话自查。${beh.observable}`,
      example: GOLDEN_TEXT[beh.code]?.example ?? "",
      stability: {
        samples: 2,
        primaryLevel: level,
        resampleLevel: stability?.resampleLevel ?? level,
        delta: Math.abs(level - (stability?.resampleLevel ?? level)),
        agreement: stability?.agreement ?? "exact",
      },
    };
  });

  const dimensions: Report["dimensions"] = rubric.dimensions.map((dim) => {
    const bound = BOUND_BEHAVIORS.filter((b) => b.dimensionCode === dim.code);
    const receipts = criteria.filter((c) => bound.some((b) => b.code === c.code));
    const observed = receipts.filter((r) => r.status === "observed" && typeof r.level === "number");
    const missingRequired = receipts.find((r) => r.status !== "observed" && bound.find((b) => b.code === r.code)?.required);
    if (missingRequired) {
      return {
        code: dim.code,
        name: dim.name,
        status: "not_observed" as const,
        score: null,
        weight: dim.weight,
        criteria: bound.map((b) => b.code),
        observedCriteria: observed.length,
        notObservedReason: missingRequired.notObservedReason ?? "no_opportunity",
      };
    }
    const mean = observed.reduce((sum, r) => sum + (r.level ?? 0), 0) / Math.max(observed.length, 1);
    const score = Math.round((25 * (mean - 1)) * 10) / 10;
    return {
      code: dim.code,
      name: dim.name,
      status: "observed" as const,
      score,
      weight: dim.weight,
      criteria: bound.map((b) => b.code),
      observedCriteria: observed.length,
    };
  });

  const observedDims = dimensions.filter((d) => d.status === "observed" && d.score !== null);
  const allObserved = observedDims.length === dimensions.length;
  const overallRaw = allObserved ? dimensions.reduce((sum, d) => sum + d.weight * (d.score ?? 0), 0) : null;
  const overallScore = overallRaw === null ? null : Math.round(overallRaw * 10) / 10;
  const quality: Quality = allObserved ? "complete" : observedDims.length > 0 ? "partial" : "insufficient";

  const observedCount = criteria.filter((c) => c.status === "observed").length;
  const requiredCodes = BOUND_BEHAVIORS.filter((b) => b.required).map((b) => b.code);
  const requiredObserved = criteria.filter((c) => c.status === "observed" && requiredCodes.includes(c.code)).length;

  const summary =
    quality === "complete"
      ? "本次浏览器演示使用固定样例的等级和改写示例。请对照自己的作答，逐项核对练习重点。"
      : quality === "partial"
        ? `本次完成 ${completed.length} 轮作答，观察到 ${observedCount}/${BOUND_BEHAVIORS.length} 个指标。未覆盖的指标显示为「未观察到」，不计入低分；必需指标未覆盖的维度不计维度分，因此不给出任务综合分。`
        : "本次作答没有覆盖到可评分指标，未生成维度分与任务综合分。建议完成更多轮次、回应角色追问后再提交。";

  const acousticSamples = withAnswers
    .map((t) => t.acoustic)
    .filter((item): item is AcousticMetrics => Boolean(item));
  const auxiliaryAcoustic: AcousticMetrics | undefined =
    acousticSamples.length > 0
      ? {
          speechRateCharsPerMin:
            Math.round(
              (acousticSamples.reduce((sum, item) => sum + item.speechRateCharsPerMin, 0) / acousticSamples.length) * 10,
            ) / 10,
          pauseCount: acousticSamples.reduce((sum, item) => sum + item.pauseCount, 0),
          totalPauseSec: Math.round(acousticSamples.reduce((sum, item) => sum + item.totalPauseSec, 0) * 10) / 10,
          meanPauseSec:
            Math.round(
              (acousticSamples.reduce((sum, item) => sum + item.meanPauseSec, 0) / acousticSamples.length) * 100,
            ) / 100,
          fillerWordCount: acousticSamples.reduce((sum, item) => sum + item.fillerWordCount, 0),
          fillerRate:
            Math.round((acousticSamples.reduce((sum, item) => sum + item.fillerRate, 0) / acousticSamples.length) * 1000) /
            1000,
          effectiveSpeechSec:
            Math.round(acousticSamples.reduce((sum, item) => sum + item.effectiveSpeechSec, 0) * 10) / 10,
          sampleCount: acousticSamples.length,
          notice: SIMULATED_ASR_NOTICE,
        }
      : undefined;

  return {
    schemaVersion: "1.0.0",
    reportId: newId(),
    sessionId: session.sessionId,
    snapshotId: session.snapshotId ?? newId(),
    scenarioStableKey: SCENARIO_KEY,
    scenarioTitle: scenario.title,
    releaseId: RELEASE_ID,
    state: "REPORT_READY",
    ...(session.conversationEnd && {conversationEnd: session.conversationEnd}),
    quality,
    overallScore,
    overallScoreDisplay: overallScore === null ? null : overallScore.toFixed(1),
    summary,
    dimensions,
    criteria,
    coverage: {
      completedTurns: completed.length,
      maxCompletedTurns: MAX_COMPLETED_TURNS,
      boundCriteria: BOUND_BEHAVIORS.length,
      observedCriteria: observedCount,
      notObservedCriteria: criteria.length - observedCount,
      notApplicableCriteria: 0,
      requiredCriteria: requiredCodes.length,
      requiredObservedCriteria: requiredObserved,
      coverageRatio: Math.round((observedCount / BOUND_BEHAVIORS.length) * 100) / 100,
      requiredCoverageRatio: requiredObserved / requiredCodes.length,
      insufficientCoverage: requiredObserved < requiredCodes.length,
    },
    comparisonKey: {
      comparisonGroup: "comm.explain-delay/v1",
      equivalenceCalibrationVersion: "0.1.0",
      scorerPolicyVersion: pack.scorerPolicyVersion,
      rubricVersion: pack.rubricVersion,
      promptVersion: pack.promptVersion,
      providerProfileId: providerProfile.profileId,
      judgeModelId: providerProfile.judge.modelId,
      language: rubric.language as "zh-CN",
      // fixture 的 inputContract 推断为 string，这里按契约枚举收窄（c01 为 text_only）
      inputContract: rubric.inputContract === "text_or_voice" ? "text_or_voice" : "text_only",
      modality: session.modality,
      scriptFallbackUsed: hasScriptFallback(session),
      comparable: true,
    },
    generatedBy: {
      providerProfileId: providerProfile.profileId,
      actorModelId: providerProfile.actor.modelId,
      judgeModelId: providerProfile.judge.modelId,
      scorerPolicyVersion: pack.scorerPolicyVersion,
      promptVersion: pack.promptVersion,
      samples: 2,
      pipeline: "actor_judge_separated",
    },
    generatedAt: nowIso(),
    notice: "本报告仅描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。",
    ...(auxiliaryAcoustic ? { auxiliaryMetrics: { acoustic: auxiliaryAcoustic } } : {}),
  };
}

/* ---------------- DTO 映射 ---------------- */

export function consentSummary(principal: MockPrincipal, modality: Modality = "text"): SessionDetail["consent"] {
  const needsVoiceEgress = modality === "voice" && mockAsrRequiresEgress();
  const purposes: ConsentPurpose[] = needsVoiceEgress
    ? ["training_notice", "text_egress", "voice_asr_egress"]
    : ["training_notice", "text_egress"];
  const required = purposes;
  const granted = required.filter((p) => principal.consents[p]?.granted);
  return {
    requiredPurposes: required,
    grantedPurposes: granted,
    missingPurposes: required.filter((p) => !granted.includes(p)),
    noticeVersion: NOTICE_VERSION,
  };
}

export function toTurnSummary(turn: MockTurn): TurnSummary {
  const student = turn.utterances.find((u) => u.role === "student");
  const role = turn.utterances.find(
    (u) =>
      u.role === "role" &&
      (u.source === undefined || u.source === "role_model" || u.source === "role_script_fallback"),
  );
  return {
    turnId: turn.turnId,
    ordinal: turn.ordinal,
    state: turn.state,
    modality: turn.modality,
    roleMode: turn.roleMode,
    actorSource: turn.roleMode === "script_fallback" ? "script_fallback" : "mock",
    phaseCode: turn.phaseCode,
    question: { probeKey: turn.question.probeKey, text: turn.question.text },
    roleReply:
      turn.state === "COMPLETE" && role && role.text.trim()
        ? {
            utteranceId: role.utteranceId,
            text: role.text,
            source: (role.source === "role_script_fallback" ? "role_script_fallback" : "role_model") as
              | "role_model"
              | "role_script_fallback",
          }
        : null,
    studentAnswer:
      turn.state === "COMPLETE" && student
        ? {
            utteranceId: student.utteranceId,
            text: student.text,
            source: (student.source ?? "typed") as "typed" | "corrected_asr" | "typed_recovery",
            confirmedAt: student.confirmedAt ?? turn.updatedAt,
            segments: (student.segments ?? []).map((s) => ({ segmentId: s.segmentId, text: s.text })),
          }
        : null,
    createdAt: turn.createdAt,
  };
}

export function toSessionDetail(session: MockSession, principalKind: PrincipalKind): SessionDetail {
  const controlledMode = Boolean(session.controlledMode);
  const allowedActions = computeAllowedActions(session);
  return {
    schemaVersion: "1.0.0",
    sessionId: session.sessionId,
    principalKind,
    scenarioStableKey: session.scenarioStableKey,
    scenarioTitle: session.scenarioTitle,
    releaseId: session.releaseId,
    state: session.state,
    ...(session.conversationEnd && {conversationEnd: session.conversationEnd}),
    revision: session.revision,
    modality: session.modality,
    phaseCode: session.phaseCode,
    quality: session.report?.quality,
    opening: {
      ...session.opening,
      studentHint: controlledMode ? "" : session.opening.studentHint,
    },
    allowedActions,
    nextQuestion: allowedActions.includes("create_turn") ? nextQuestion(session) ?? undefined : undefined,
    progress: sessionProgress(session),
    recentTurns: session.turns.filter((t) => t.state !== "DISCARDED").slice(-8).map(toTurnSummary),
    latestRoleMode: session.latestRoleMode,
    consent: consentSummaryFromSession(session),
    report: session.report
      ? { available: true, quality: session.report.quality, reportId: session.report.reportId }
      : { available: false, quality: "insufficient" },
    createdAt: session.createdAt,
    updatedAt: session.updatedAt,
    expiresAt: session.expiresAt,
    links: {
      statusUrl: `/api/v1/sessions/${session.sessionId}`,
      reportUrl: session.state === "REPORT_READY" ? `/api/v1/sessions/${session.sessionId}/report` : undefined,
    },
    controlledMode,
    studyArm: session.studyArm ?? null,
    timepoint: session.timepoint ?? null,
    formId: session.formId ?? null,
  };
}

function consentSummaryFromSession(session: MockSession): SessionDetail["consent"] {
  const principal = getState().principals[session.principalId];
  if (!principal) {
    const req: ConsentPurpose[] =
      session.modality === "voice" && mockAsrRequiresEgress()
        ? ["training_notice", "text_egress", "voice_asr_egress"]
        : ["training_notice", "text_egress"];
    return { requiredPurposes: req, grantedPurposes: [], missingPurposes: req, noticeVersion: NOTICE_VERSION };
  }
  return consentSummary(principal, session.modality);
}

export function toTurnDetail(session: MockSession, turn: MockTurn): TurnDetail {
  const hasConfirmedStudent = turn.utterances.some((u) => u.role === "student" && u.confirmed);
  const canConfirmTurn =
    turn.state === "TRANSCRIPT_REVIEW" || (turn.state === "FAILED" && !hasConfirmedStudent);
  return {
    schemaVersion: "1.0.0",
    turnId: turn.turnId,
    sessionId: session.sessionId,
    ordinal: turn.ordinal,
    state: turn.state,
    modality: turn.modality,
    roleMode: turn.roleMode,
    phaseCode: turn.phaseCode,
    question: { probeKey: turn.question.probeKey, text: turn.question.text, source: turn.question.source },
    utterances: turn.utterances.map((u) => ({
      utteranceId: u.utteranceId,
      role: u.role,
      text: u.text,
      source: u.source,
      segments: u.segments?.map((s) => ({ segmentId: s.segmentId, text: s.text, startCp: s.startCp, endCp: s.endCp })),
      confirmed: u.confirmed,
      confirmedAt: u.confirmedAt,
      createdAt: u.createdAt,
    })),
    asrDraft: turn.state === "TRANSCRIPT_REVIEW" ? turn.asrDraft : null,
    failure: turn.state === "FAILED" ? turn.failure : null,
    allowedActions: canConfirmTurn
      ? ["confirm_turn", "discard_turn", "view_status"]
      : turn.state === "FAILED" || turn.state === "ASR_PENDING"
        ? ["discard_turn", "view_status"]
        : ["view_status"],
    revision: session.revision,
    statusUrl: `/api/v1/sessions/${session.sessionId}/turns/${turn.turnId}`,
    createdAt: turn.createdAt,
    updatedAt: turn.updatedAt,
  };
}

export function toSessionListItem(session: MockSession): SessionListItem {
  return {
    sessionId: session.sessionId,
    scenarioStableKey: session.scenarioStableKey,
    scenarioTitle: session.scenarioTitle,
    state: session.state,
    revision: session.revision,
    quality: session.report?.quality,
    overallScore: session.report?.overallScore ?? null,
    createdAt: session.createdAt,
    updatedAt: session.updatedAt,
    hasReport: session.state === "REPORT_READY" && Boolean(session.report),
  };
}

/* ---------------- 目录 ---------------- */

export function scenarioSummaryList() {
  return [
    {
      scenarioStableKey: scenario.stableKey,
      scenarioTitle: scenario.title,
      releaseId: pack.releaseId,
      roleName: pack.content.role.name,
      summary: scenario.summary,
      goal: scenario.goal,
      estimatedMinutes: scenario.estimatedMinutes,
      modalitySupport: { text: scenario.modalitySupport.text, voice: Boolean(scenario.modalitySupport.voice) },
      dimensionCodes: rubric.dimensions.map((d) => d.code),
      publishedAt: pack.publishedAt,
    },
  ];
}

export function scenarioDetail() {
  return {
    scenarioStableKey: scenario.stableKey,
    scenarioTitle: scenario.title,
    releaseId: pack.releaseId,
    summary: scenario.summary,
    goal: scenario.goal,
    publicConstraints: scenario.publicConstraints,
    role: { name: pack.content.role.name, summary: pack.content.role.stance },
    opening: {
      roleText: scenario.opening.roleText,
      phaseCode: scenario.opening.phaseCode,
      studentHint: scenario.opening.studentHint,
    },
    phases: PHASES.map((p) => ({ code: p.code, name: p.name, objective: p.objective })),
    modalitySupport: { text: scenario.modalitySupport.text, voice: Boolean(scenario.modalitySupport.voice) },
    estimatedMinutes: scenario.estimatedMinutes,
    maxCompletedTurns: MAX_COMPLETED_TURNS,
    minCompletedTurns: MIN_COMPLETED_TURNS,
    rubricSummary: {
      dimensions: rubric.dimensions.map((d) => ({ code: d.code, name: d.name, requiredMetrics: d.requiredMetrics })),
    },
    consentRequirements: [
      { purpose: "training_notice" as ConsentPurpose, noticeVersion: NOTICE_VERSION },
      { purpose: "text_egress" as ConsentPurpose, noticeVersion: NOTICE_VERSION },
      ...(scenario.modalitySupport.voice && mockAsrRequiresEgress()
        ? [{ purpose: "voice_asr_egress" as ConsentPurpose, noticeVersion: NOTICE_VERSION }]
        : []),
    ],
    publishedAt: pack.publishedAt,
  };
}

export function publicPhaseNames(): Record<string, string> {
  return Object.fromEntries(PHASES.map((p) => [p.code, p.name]));
}

/* ---------------- 研究回执（RFC 8785 JCS + SHA-256） ---------------- */

const SHA256_K = new Uint32Array([
  0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
  0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
  0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
  0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
  0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
  0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
  0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
  0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);

export function sha256Hex(input: string): string {
  const bytes = new TextEncoder().encode(input);
  const bitLen = bytes.length * 8;
  const paddedLen = Math.ceil((bytes.length + 9) / 64) * 64;
  const buf = new Uint8Array(paddedLen);
  buf.set(bytes);
  buf[bytes.length] = 0x80;
  const view = new DataView(buf.buffer);
  view.setUint32(paddedLen - 8, Math.floor(bitLen / 0x100000000), false);
  view.setUint32(paddedLen - 4, bitLen >>> 0, false);

  const h = new Uint32Array([
    0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a,
    0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19,
  ]);
  const w = new Uint32Array(64);
  const rotr = (x: number, n: number): number => (x >>> n) | (x << (32 - n));

  for (let offset = 0; offset < paddedLen; offset += 64) {
    for (let i = 0; i < 16; i += 1) {
      w[i] = view.getUint32(offset + i * 4, false);
    }
    for (let i = 16; i < 64; i += 1) {
      const s0 = rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3);
      const s1 = rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10);
      w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
    }
    let [a, b, c, d, e, f, g, hh] = h;
    for (let i = 0; i < 64; i += 1) {
      const S1 = rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25);
      const ch = (e & f) ^ (~e & g);
      const temp1 = (hh + S1 + ch + SHA256_K[i] + w[i]) >>> 0;
      const S0 = rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22);
      const maj = (a & b) ^ (a & c) ^ (b & c);
      const temp2 = (S0 + maj) >>> 0;
      hh = g;
      g = f;
      f = e;
      e = (d + temp1) >>> 0;
      d = c;
      c = b;
      b = a;
      a = (temp1 + temp2) >>> 0;
    }
    h[0] = (h[0] + a) >>> 0;
    h[1] = (h[1] + b) >>> 0;
    h[2] = (h[2] + c) >>> 0;
    h[3] = (h[3] + d) >>> 0;
    h[4] = (h[4] + e) >>> 0;
    h[5] = (h[5] + f) >>> 0;
    h[6] = (h[6] + g) >>> 0;
    h[7] = (h[7] + hh) >>> 0;
  }

  return Array.from(h)
    .map((word) => word.toString(16).padStart(8, "0"))
    .join("");
}

export function canonicalJcs(value: unknown): string {
  if (value === null) return "null";
  if (typeof value === "boolean") return value ? "true" : "false";
  if (typeof value === "string") return JSON.stringify(value);
  if (typeof value === "number") {
    if (!Number.isFinite(value)) throw new Error("Non-finite number in JCS");
    return Object.is(value, -0) ? "0" : JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJcs(item)).join(",")}]`;
  }
  if (typeof value === "object") {
    const record = value as Record<string, unknown>;
    const keys = Object.keys(record)
      .filter((k) => record[k] !== undefined)
      .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
    return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJcs(record[k])}`).join(",")}}`;
  }
  throw new Error(`Unsupported JCS type: ${typeof value}`);
}

const EMAIL_RE = /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/;
const WIN_USER_PATH_RE = /[A-Za-z]:\\Users\\[^\\/\s"']+/i;
const POSIX_USER_PATH_RE = /(?:^|[^A-Za-z0-9_])\/(?:Users|home)\/[^/\s"']+/;
const CN_MOBILE_RE = /(?:^|[^0-9A-Za-z])(?:\+?86[-\s]?)?1[3-9]\d{9}(?![0-9A-Za-z])/;
const LANDLINE_RE = /(?:^|[^0-9A-Za-z])0\d{2,3}-\d{7,8}(?![0-9A-Za-z])/;

export function redactPiiText(value: string): string {
  if (!value) return value;
  if (
    (value.startsWith("RIFF") && value.slice(0, 16).includes("WAVE")) ||
    value.startsWith("OggS") ||
    value.startsWith("fLaC") ||
    value.startsWith("ID3") ||
    (value.length >= 16 && ["UklGR", "T2dnUw", "SUQz", "GkXfo"].some((prefix) => value.startsWith(prefix)))
  ) {
    return "[REDACTED_AUDIO]";
  }
  let cleaned = value;
  const maxPasses = Math.max(32, value.length + 1);
  for (let pass = 0; pass < maxPasses; pass += 1) {
    const next = cleaned
      .replace(/data:audio\/[^\s"']*/gi, "[REDACTED_AUDIO_URI]")
      .replace(/file:\/\/[^\s"']*/gi, "[REDACTED_FILE_URI]")
      .replace(/[A-Za-z]:\\Users\\[^\\/\s"']+/gi, "[REDACTED_PATH]")
      .replace(/(^|[^A-Za-z0-9_])\/(?:Users|home)\/[^/\s"']+/g, "$1[REDACTED_PATH]")
      .replace(/[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g, "[REDACTED_EMAIL]")
      .replace(/(^|[^0-9A-Za-z])(?:\+?86[-\s]?)?1[3-9]\d{9}(?![0-9A-Za-z])/g, "$1[REDACTED_PHONE]")
      .replace(/(^|[^0-9A-Za-z])0\d{2,3}-\d{7,8}(?![0-9A-Za-z])/g, "$1[REDACTED_PHONE]");
    if (next === cleaned) break;
    cleaned = next;
  }
  return cleaned;
}

export function isPiiOrCallerIdentity(principal: MockPrincipal, value: string): boolean {
  const lower = value.toLowerCase();
  if (lower.includes("data:audio/") || lower.includes("file://")) return true;
  if ((value.startsWith("RIFF") && value.slice(0, 16).includes("WAVE")) ||
      value.startsWith("OggS") || value.startsWith("fLaC") || value.startsWith("ID3")) {
    return true;
  }
  if (value.length >= 16 && ["UklGR", "T2dnUw", "SUQz", "GkXfo"].some((prefix) => value.startsWith(prefix))) {
    return true;
  }
  if (
    EMAIL_RE.test(value) ||
    WIN_USER_PATH_RE.test(value) ||
    POSIX_USER_PATH_RE.test(value) ||
    CN_MOBILE_RE.test(value) ||
    LANDLINE_RE.test(value)
  ) {
    return true;
  }
  const handle = principal.handle.trim().toLowerCase();
  if (handle && (lower === handle || (handle.length >= 3 && lower.includes(handle)))) {
    return true;
  }
  return false;
}

const ACOUSTIC_NUMERIC_KEYS = [
  "speechRateCharsPerMin",
  "pauseCount",
  "totalPauseSec",
  "meanPauseSec",
  "fillerWordCount",
  "fillerRate",
  "effectiveSpeechSec",
  "sampleCount",
] as const;

export function buildMockResearchReceipt(
  principal: MockPrincipal,
  sessions: MockSession[],
  overrides: {
    studyPseudonym?: string | null;
    studyArm: StudyArm;
    timepoint: StudyTimepoint;
    formId: StudyFormId | null;
  },
): ResearchReceipt {
  const pseudonym = overrides.studyPseudonym?.trim()
    ? overrides.studyPseudonym.trim()
    : `SUBJ-${sha256Hex(principal.id).slice(0, 12).toUpperCase()}`;

  const roleStableKey =
    pack.contentRefs?.find((ref) => ref.kind === "role")?.stableKey ?? "customer-liaison";
  const releaseVersion = Number(pack.scenarioVersion ?? 1);

  const sessionEntries = sessions.map((s) => {
    const report = s.report!;
    const taskCode =
      releaseVersion > 1
        ? `${s.scenarioStableKey.toUpperCase()}-v${releaseVersion}`
        : s.scenarioStableKey.toUpperCase();
    const dimensions: Record<string, number | null> = Object.fromEntries(
      report.dimensions.map((d) => [d.code, typeof d.score === "number" ? d.score : null]),
    );
    const weightByCode = Object.fromEntries(
      rubric.dimensions.flatMap((dim) =>
        dim.behaviors.map((b) => [
          b.code,
          typeof b.weight === "number" && Number.isFinite(b.weight) && b.weight > 0 ? b.weight : 1,
        ]),
      ),
    );
    const requiredByCode = Object.fromEntries(
      rubric.dimensions.flatMap((dim) => {
        const dimReqMetrics = new Set((dim as { requiredMetrics?: string[] }).requiredMetrics ?? []);
        const explicitReq = new Set(
          dim.behaviors.filter((b) => b.bound === true && b.required === true).map((b) => b.code),
        );
        const reqSet = explicitReq.size > 0 ? explicitReq : dimReqMetrics;
        return dim.behaviors.map((b) => [b.code, reqSet.has(b.code)]);
      }),
    );
    const criteria = report.criteria.map((c) => ({
      code: c.code,
      status: c.status,
      level: c.status === "observed" && typeof c.level === "number" ? c.level : null,
      weight: weightByCode[c.code] ?? 1,
      required: requiredByCode[c.code] ?? true,
      evidenceQuotes:
        c.status === "observed"
          ? (c.evidence ?? [])
              .map((ev) => ev.quote)
              .filter((q): q is string => typeof q === "string")
              .map((q) => redactPiiText(q))
          : [],
    }));
    const transcriptTurns = s.turns
      .filter((t) => t.state === "COMPLETE")
      .map((t, idx) => ({
        turnIndex: idx + 1,
        rolePrompt: redactPiiText(t.question.text),
        userConfirmedText: redactPiiText(t.utterances.find((u) => u.role === "student")?.text ?? ""),
      }));

    let auxiliaryAcoustic: Record<string, number> | undefined;
    const rawAcoustic = report.auxiliaryMetrics?.acoustic;
    if (rawAcoustic && typeof rawAcoustic === "object") {
      const cleaned: Record<string, number> = {};
      for (const key of ACOUSTIC_NUMERIC_KEYS) {
        const val = rawAcoustic[key];
        if (typeof val === "number" && Number.isFinite(val) && val >= 0) {
          cleaned[key] = val;
        }
      }
      if (Object.keys(cleaned).length > 0) {
        auxiliaryAcoustic = cleaned;
      }
    }

    return {
      sessionDigest: sha256Hex(`career-sim:session:${s.sessionId}:report:${report.reportId}`),
      scenarioStableKey: s.scenarioStableKey,
      taskCode,
      releaseVersion,
      roleStableKey,
      completedAt: report.generatedAt || s.updatedAt,
      providerProfileId: report.generatedBy?.providerProfileId ?? null,
      quality: report.quality,
      overallScore: typeof report.overallScore === "number" ? report.overallScore : null,
      dimensions,
      criteria,
      transcriptTurns,
      ...(auxiliaryAcoustic ? { auxiliaryAcoustic } : {}),
    };
  });

  const payload: ResearchReceipt["payload"] = {
    packageId: newId(),
    studyPseudonym: pseudonym,
    studyArm: overrides.studyArm,
    timepoint: overrides.timepoint,
    formId: overrides.formId,
    controlledMode: sessions.every((s) => Boolean(s.controlledMode)),
    sessions: sessionEntries,
  };

  return {
    schemaVersion: "research-receipt.v1",
    exportedAt: nowIso(),
    integrity: {
      algorithm: "sha256-jcs",
      payloadDigest: sha256Hex(canonicalJcs(payload)),
    },
    payload,
  };
}
