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
 * - 评分由脚本确定性生成：等级取自 golden 报告样例，证据锚定到当次作答句段；
 *   真实后端由独立 judge 流水线两次复采样产出。
 *
 * 移植自参考项目（Vue 版学生端，已下线）的 mock/db.ts（1:1）。t14 起注册开放，邀请码相关
 * 状态与常量已全部移除（账号名唯一约束即全部准入控制）。
 */
import type {
  AllowedAction,
  ConsentPurpose,
  Modality,
  PrincipalKind,
  Quality,
  Report,
  RoleMode,
  SessionDetail,
  SessionListItem,
  SessionState,
  TurnDetail,
  TurnState,
  TurnSummary,
} from "@/types/models";
import { NOTICE_VERSION, TEXT_MAX_CODEPOINTS } from "@/constants";
import { randomId } from "@/utils/uuid";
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
  asrDraft: null;
  failure: null;
  revision: number;
  createdAt: string;
  updatedAt: string;
  /** 定时器：到点后 ROLE_PENDING → COMPLETE（模拟 Worker 扮演调用） */
  completeAt: number | null;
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
  snapshotId: string | null;
  /** 定时器：到点后 SUBMITTED → REPORT_READY / SCORE_FAILED（模拟 Worker 评审） */
  scoreReadyAt: number | null;
  scoreFailNext: boolean;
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
  return session.turns.find((t) => t.state !== "COMPLETE" && t.state !== "DISCARDED" && t.state !== "FAILED") ?? null;
}

export function completedTurnsOf(session: MockSession): MockTurn[] {
  return session.turns.filter((t) => t.state === "COMPLETE");
}

export function hasScriptFallback(session: MockSession): boolean {
  return session.turns.some((turn) => turn.roleMode === "script_fallback");
}

function phaseOrder(code: string): number {
  return PHASES.find((p) => p.code === code)?.order ?? 0;
}

export function canSubmit(session: MockSession): boolean {
  const completed = completedTurnsOf(session).length;
  if (completed < MIN_COMPLETED_TURNS) return false;
  if (completed >= MAX_COMPLETED_TURNS) return true;
  return phaseOrder(session.phaseCode) >= EARLY_SUBMIT_FROM_ORDER;
}

/** 下一句角色发言（固定开场或下一个未答追问；故障固定追问在主线用尽后兜底）。 */
export function nextQuestion(session: MockSession): { probeKey?: string; text: string } | null {
  if (session.turns.length === 0) {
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
  if (nextProbe) return { probeKey: nextProbe.probeKey, text: nextProbe.text };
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

export function createSession(principalId: string, modality: Modality): MockSession {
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

/** Worker：轮次完成 → 固化学生作答、推进阶段。 */
export function completeTurn(sessionId: string, turnId: string): void {
  const state = getState();
  const session = state.sessions[sessionId];
  if (!session) return;
  const turn = session.turns.find((t) => t.turnId === turnId);
  if (!turn || turn.state === "COMPLETE") return;
  turn.state = "COMPLETE";
  turn.updatedAt = nowIso();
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

const GOLDEN_TEXT: Record<string, { finding: string; action: string; example: string; note?: string }> = {};
for (const c of reportSample.criteria) {
  GOLDEN_TEXT[c.code] = { finding: c.finding ?? "", action: c.action ?? "", example: c.example ?? "", note: c.note };
}

interface BoundBehavior {
  code: string;
  dimensionCode: string;
  required: boolean;
  probeKeys: string[];
}

const BOUND_BEHAVIORS: BoundBehavior[] = [];
for (const dim of rubric.dimensions) {
  for (const beh of dim.behaviors) {
    if (!beh.bound) continue;
    BOUND_BEHAVIORS.push({ code: beh.code, dimensionCode: dim.code, required: beh.required === true, probeKeys: beh.probeKeys ?? [] });
  }
}

export function buildReport(session: MockSession): Report {
  const completed = completedTurnsOf(session);
  const withAnswers = completed.filter((t) => t.utterances.some((u) => u.role === "student"));

  const criteria: Report["criteria"] = BOUND_BEHAVIORS.map((beh) => {
    const level = GOLDEN_LEVELS[beh.code];
    const probeTurn = withAnswers.find((t) => t.question.probeKey && beh.probeKeys.includes(t.question.probeKey));
    // 仅当推进到终态阶段后，才允许把终局作答作为兜底证据（对应 golden 中 D4.3 引用
    // answer-05 的口径）；提前提交不兜底，未问到的指标按「未观察到」处理。
    const lastTurn = withAnswers[withAnswers.length - 1];
    const fallbackTurn = lastTurn && lastTurn.phaseCode === TERMINAL_PHASE ? lastTurn : undefined;
    const turn = probeTurn ?? fallbackTurn;
    const student = turn?.utterances.find((u) => u.role === "student");
    const segment = student?.segments?.[0];

    if (!turn || !student || !segment) {
      return {
        code: beh.code,
        status: "not_observed" as const,
        notObservedReason: "no_opportunity" as const,
        note: "本次练习未出现考察该指标的提问或作答机会。",
      };
    }
    if (level === null || level === undefined) {
      return {
        code: beh.code,
        status: "not_observed" as const,
        notObservedReason: "no_valid_evidence" as const,
        note: GOLDEN_TEXT[beh.code]?.note ?? "作答中没有可采纳的有效证据，这不计入低分。",
      };
    }
    const segmentPoints = Array.from(segment.text);
    const quote = segmentPoints.slice(0, 120).join("");
    // 短引必须是原文精确子串，省略号不属于证据正文。
    const quoteEndCp = Math.min(segmentPoints.length, 120);
    const stability = GOLDEN_STABILITY[beh.code];
    return {
      code: beh.code,
      status: "observed" as const,
      level,
      evidence: [
        {
          utteranceId: student.utteranceId,
          segmentId: segment.segmentId,
          quote,
          startCp: 0,
          endCp: quoteEndCp,
        },
      ],
      finding: GOLDEN_TEXT[beh.code]?.finding ?? "本次观察到了对应行为。",
      action: GOLDEN_TEXT[beh.code]?.action ?? "下次可以继续强化该行为。",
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
      ? reportSample.summary
      : quality === "partial"
        ? `本次完成 ${completed.length} 轮作答，观察到 ${observedCount}/${BOUND_BEHAVIORS.length} 个指标。未覆盖的指标显示为「未观察到」，不计入低分；必需指标未覆盖的维度不计维度分，因此不给出任务综合分。`
        : "本次作答没有覆盖到可评分指标，未生成维度分与任务综合分。建议完成更多轮次、回应角色追问后再提交。";

  return {
    schemaVersion: "1.0.0",
    reportId: newId(),
    sessionId: session.sessionId,
    snapshotId: session.snapshotId ?? newId(),
    scenarioStableKey: SCENARIO_KEY,
    scenarioTitle: scenario.title,
    releaseId: RELEASE_ID,
    state: "REPORT_READY",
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
  };
}

/* ---------------- DTO 映射 ---------------- */

export function consentSummary(principal: MockPrincipal): SessionDetail["consent"] {
  const purposes: ConsentPurpose[] = ["training_notice", "text_egress"];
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
  return {
    turnId: turn.turnId,
    ordinal: turn.ordinal,
    state: turn.state,
    modality: turn.modality,
    roleMode: turn.roleMode,
    phaseCode: turn.phaseCode,
    question: { probeKey: turn.question.probeKey, text: turn.question.text },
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
  return {
    schemaVersion: "1.0.0",
    sessionId: session.sessionId,
    principalKind,
    scenarioStableKey: session.scenarioStableKey,
    scenarioTitle: session.scenarioTitle,
    releaseId: session.releaseId,
    state: session.state,
    revision: session.revision,
    modality: session.modality,
    phaseCode: session.phaseCode,
    quality: session.report?.quality,
    opening: session.opening,
    allowedActions: computeAllowedActions(session),
    progress: sessionProgress(session),
    recentTurns: session.turns.map(toTurnSummary),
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
  };
}

function consentSummaryFromSession(session: MockSession): SessionDetail["consent"] {
  const principal = getState().principals[session.principalId];
  if (!principal) {
    return { requiredPurposes: ["training_notice", "text_egress"], grantedPurposes: [], missingPurposes: ["training_notice", "text_egress"], noticeVersion: NOTICE_VERSION };
  }
  return consentSummary(principal);
}

export function toTurnDetail(session: MockSession, turn: MockTurn): TurnDetail {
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
    asrDraft: null,
    failure: null,
    allowedActions: computeAllowedActions(session),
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
      modalitySupport: { text: scenario.modalitySupport.text, voice: false },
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
    modalitySupport: { text: scenario.modalitySupport.text, voice: false },
    estimatedMinutes: scenario.estimatedMinutes,
    maxCompletedTurns: MAX_COMPLETED_TURNS,
    minCompletedTurns: MIN_COMPLETED_TURNS,
    rubricSummary: {
      dimensions: rubric.dimensions.map((d) => ({ code: d.code, name: d.name, requiredMetrics: d.requiredMetrics })),
    },
    consentRequirements: [
      { purpose: "training_notice" as ConsentPurpose, noticeVersion: NOTICE_VERSION },
      { purpose: "text_egress" as ConsentPurpose, noticeVersion: NOTICE_VERSION },
    ],
    publishedAt: pack.publishedAt,
  };
}

export function publicPhaseNames(): Record<string, string> {
  return Object.fromEntries(PHASES.map((p) => [p.code, p.name]));
}
