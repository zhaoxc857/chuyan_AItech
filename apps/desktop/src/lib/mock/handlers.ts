/**
 * Mock API 路由处理：按 contracts/openapi/v1.json 的语义逐端点实现
 * （状态码、错误码、Idempotency-Key / If-Match / CSRF / 同意校验 / 所有权 404）。
 *
 * 移植自参考项目（Vue 版学生端，已下线）的 mock/handlers.ts（1:1）。t14 起注册开放：
 * register 不再校验邀请码，账号名唯一约束即全部准入控制；邀请码相关状态与
 * 错误分支已全部移除。
 */
import type {
  ConsentPurpose,
  ConsentResponse,
  MeResponse,
  ProgressResponse,
  Report,
  TurnAccepted,
  TurnDetail,
} from "@/types/models";
import type { MockPrincipal, MockSession } from "./db";
import { NOTICE_VERSION, TEXT_MAX_CODEPOINTS } from "@/constants";
import {
  MAX_COMPLETED_TURNS,
  RELEASE_ID,
  SCENARIO_KEY,
  abandonSession,
  canSubmit,
  computeAllowedActions,
  consentSummary,
  createPrincipal,
  createSession,
  createTurn,
  csrfForSession,
  deleteSession,
  getState,
  hasScriptFallback,
  isCsrfValid,
  issueToken,
  nowIso,
  pendingTurnOf,
  principalFromToken,
  retryScore,
  revokeToken,
  saveState,
  scenarioDetail,
  scenarioSummaryList,
  setToken,
  submitSession,
  toSessionDetail,
  toSessionListItem,
  toTurnDetail,
} from "./db";

export class MockHttpError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: { field: string; issue: string }[],
    public headers: Record<string, string> = {},
  ) {
    super(message);
    this.name = "MockHttpError";
  }
}

const CONSENT_PURPOSES: ConsentPurpose[] = ["training_notice", "text_egress", "voice_asr_egress", "research_participation"];

export interface MockRequest {
  method: string;
  path: string;
  query: URLSearchParams;
  body: unknown;
  headers: Record<string, string>;
}

/* ---------------- 幂等 ---------------- */

function bodyHash(body: unknown): string {
  const stable = JSON.stringify(body, (_key, value) => {
    if (value && typeof value === "object" && !Array.isArray(value)) {
      return Object.fromEntries(Object.entries(value as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b)))
    }
    return value
  })
  let hash = 0;
  for (let i = 0; i < stable.length; i += 1) {
    hash = (hash * 31 + stable.charCodeAt(i)) | 0;
  }
  return `${stable.length}:${hash}`;
}

function checkIdempotency(req: MockRequest): { status: number; body: unknown; headers?: Record<string, string> } | null {
  const key = req.headers["idempotency-key"];
  if (!key) {
    throw new MockHttpError(400, "IDEMPOTENCY_KEY_REQUIRED", "该写操作需要 Idempotency-Key 头。");
  }
  const state = getState();
  const hash = bodyHash(req.body);
  const existing = state.idempotency[key];
  if (existing) {
    if (existing.bodyHash !== hash || existing.path !== req.path || existing.method !== req.method) {
      throw new MockHttpError(409, "IDEMPOTENCY_CONFLICT", "同一个 Idempotency-Key 已用于不同内容的请求。");
    }
    // 重放认证类请求时补回会话令牌，保证刷新/重复提交后仍是登录态
    const token = existing.token ? state.tokens[existing.token] : undefined;
    return { status: existing.status, body: existing.body, headers: token ? { "X-Mock-Session": token } : undefined };
  }
  return null;
}

function rememberIdempotency(req: MockRequest, status: number, body: unknown, principalId?: string): void {
  const key = req.headers["idempotency-key"];
  if (!key) return;
  const state = getState();
  state.idempotency[key] = { method: req.method, path: req.path, bodyHash: bodyHash(req.body), status, body, at: Date.now(), token: principalId };
  saveState();
}

/* ---------------- 并发与 CSRF ---------------- */

function requireCsrf(req: MockRequest): void {
  // 与真实服务端同构：token 必须绑定当前会话（无会话 = 匿名/注册前）。
  // 会话轮换（注册/登录/访客）后旧 token 立即失效 → 403，前端必须重新获取。
  if (!isCsrfValid(req.headers["x-csrf-token"], req.headers["x-mock-session"] || null)) {
    throw new MockHttpError(403, "CSRF_TOKEN_INVALID", "CSRF 校验失败，请重新获取 /auth/csrf。");
  }
}

function ifMatchRevision(req: MockRequest, session: MockSession): void {
  const header = req.headers["if-match"];
  if (!header) {
    throw new MockHttpError(428, "IF_MATCH_REQUIRED", "该写操作需要 If-Match 头。");
  }
  const expected = header.replace(/^"|"$/g, "");
  if (expected !== String(session.revision)) {
    throw new MockHttpError(412, "STALE_REVISION", "会话已被其他操作更新，请重新获取最新状态。");
  }
}

/* ---------------- 认证 ---------------- */

function requireAuth(req: MockRequest): MockPrincipal {
  // mock 用请求头模拟 HttpOnly 会话 cookie（真实后端由 cookie 解析主体）
  const principal = principalFromToken(req.headers["x-mock-session"] || null);
  if (!principal) {
    throw new MockHttpError(401, "UNAUTHENTICATED", "请先登录或使用访客会话。");
  }
  return principal;
}

function ownSession(principal: MockPrincipal, sessionId: string): MockSession {
  const session = getState().sessions[sessionId];
  // 非所有者返回 404，不暴露对象存在（docs/domain-and-api.md §4）
  if (!session || session.principalId !== principal.id || session.state === "DELETING") {
    throw new MockHttpError(404, "RESOURCE_NOT_FOUND", "未找到对应资源。");
  }
  return session;
}

function authSessionBody(principal: MockPrincipal) {
  return {
    id: principal.id,
    kind: principal.kind,
    handle: principal.handle,
    state: "active" as const,
    revision: principal.revision,
    statusUrl: "/api/v1/me",
    expiresAt: principal.expiresAt,
  };
}

function meBody(principal: MockPrincipal): MeResponse {
  const order: ConsentPurpose[] = ["training_notice", "text_egress", "voice_asr_egress", "research_participation"];
  return {
    id: principal.id,
    kind: principal.kind,
    handle: principal.handle,
    state: "active",
    revision: principal.revision,
    statusUrl: "/api/v1/me",
    consents: order.map((purpose) => {
      const c = principal.consents[purpose];
      const consent: ConsentResponse = {
        purpose,
        noticeVersion: c.noticeVersion,
        granted: c.granted,
        grantedAt: c.grantedAt,
        revokedAt: c.revokedAt,
        revision: principal.revision,
        statusUrl: "/api/v1/me",
      };
      return consent;
    }),
    retention: {
      profileDays: principal.kind === "guest" ? 1 : 180,
      guestHours: 24,
      noticeVersion: NOTICE_VERSION,
    },
    deletion: {
      requested: principal.deletion.requested,
      state: principal.deletion.state,
      requestedAt: principal.deletion.requestedAt,
    },
  };
}

/* ---------------- 进度 ---------------- */

/** 演示数据的稳定比较口径 ID；不因同名分组或列表顺序而合并。 */
function mockSeriesId(key: string): string {
  let hash = 2166136261;
  for (const character of key) hash = Math.imul(hash ^ character.codePointAt(0)!, 16777619) >>> 0;
  return `mock-${hash.toString(16)}`;
}

export function buildProgress(principalId: string): ProgressResponse {
  const sessions = Object.values(getState().sessions)
    .filter((s) => s.principalId === principalId && s.state !== "DELETING" && s.report)
    .sort((a, b) => a.createdAt.localeCompare(b.createdAt));

  const fallbackSessions = new Set(sessions
    .filter((s) => hasScriptFallback(s) || s.report?.comparisonKey.scriptFallbackUsed)
    .map((s) => s.sessionId));
  const completeReports = sessions.filter((s) => s.report?.quality === "complete" &&
    s.report.comparisonKey.comparable && !fallbackSessions.has(s.sessionId));
  const baselineSession = completeReports[0];
  const baseline = baselineSession?.report
    ? {
        sessionId: baselineSession.sessionId,
        reportId: baselineSession.report.reportId,
        measuredAt: baselineSession.report.generatedAt,
        quality: baselineSession.report.quality,
      }
    : null;

  const groups = new Map<string, ProgressResponse["series"][number]>();
  for (const s of completeReports) {
    const report = s.report as Report;
    const key = JSON.stringify([s.scenarioStableKey, report.releaseId, report.comparisonKey]);
    const dimensionScores: Record<string, number | null> = {};
    for (const d of report.dimensions) dimensionScores[d.code] = d.score;
    const group = groups.get(key) ?? {
      seriesId: mockSeriesId(key),
      scenarioStableKey: s.scenarioStableKey,
      comparisonGroup: report.comparisonKey.comparisonGroup,
      points: [],
    };
    group.points.push({
      sessionId: s.sessionId,
      measuredAt: report.generatedAt,
      quality: report.quality,
      overallScore: report.overallScore ?? null,
      dimensionScores,
      releaseId: report.releaseId,
    });
    groups.set(key, group);
  }
  const series = Array.from(groups.values()).map((g) => ({
    ...g,
    points: g.points.sort((a, b) => a.measuredAt.localeCompare(b.measuredAt)),
  }));

  const incomparable: ProgressResponse["incomparable"] = [];
  for (const s of sessions) {
    const report = s.report as Report;
    if (fallbackSessions.has(s.sessionId)) {
      incomparable.push({
        sessionId: s.sessionId,
        scenarioStableKey: s.scenarioStableKey,
        reason: "script_fallback_affected",
        detail: "该练习使用了脚本降级，暂不与模型对话绘制同口径趋势。",
      });
    }
    if (report.quality !== "complete") {
      incomparable.push({
        sessionId: s.sessionId,
        scenarioStableKey: s.scenarioStableKey,
        reason: "quality_not_complete",
        detail: `报告质量为 ${report.quality}，仅 complete 且可比的报告进入趋势。`,
      });
    } else if (!report.comparisonKey.comparable && !fallbackSessions.has(s.sessionId)) {
      incomparable.push({
        sessionId: s.sessionId,
        scenarioStableKey: s.scenarioStableKey,
        reason: report.comparisonKey.incomparableReason ?? "different_task_version",
        detail: "比较键不一致，不能与当前口径拼接趋势。",
      });
    }
  }

  const recommendations: ProgressResponse["recommendations"] = [];
  const latest = sessions[sessions.length - 1]?.report as Report | undefined;
  if (latest) {
    for (const c of latest.criteria) {
      const dimCode = c.code.slice(0, 2);
      if (c.status === "observed" && typeof c.level === "number" && c.level <= 3) {
        recommendations.push({
          dimensionCode: dimCode,
          criterionCode: c.code,
          reason: c.action ?? c.finding ?? "该指标为中等表现，建议专项练习。",
          scenarioStableKeys: [latest.scenarioStableKey],
          status: "available",
        });
      }
    }
    for (const d of latest.dimensions) {
      if (d.status === "not_observed") {
        recommendations.push({
          dimensionCode: d.code,
          reason: `「${d.name}」本次未观察到（${d.notObservedReason ?? "no_opportunity"}），建议补做测量而不是下结论。`,
          scenarioStableKeys: [latest.scenarioStableKey],
          status: "need_measurement",
        });
      }
    }
  }

  return {
    baseline,
    series,
    incomparable,
    recommendations,
    notice: "重复做同一题可能产生熟悉效应，曲线不能单独宣称真实岗位能力增长。",
  };
}

/* ---------------- 路由表 ---------------- */

type Handler = (req: MockRequest, params: Record<string, string>) => { status: number; body?: unknown; headers?: Record<string, string> };

const routes: { method: string; pattern: RegExp; keys: string[]; handler: Handler }[] = [];

function route(method: string, path: string, handler: Handler): void {
  const keys: string[] = [];
  const pattern = new RegExp(
    `^${path.replace(/:([A-Za-z]+)/g, (_m, key: string) => {
      keys.push(key);
      return "([^/]+)";
    })}$`,
  );
  routes.push({ method, pattern, keys, handler });
}

/* ----- auth ----- */

route("GET", "/auth/csrf", (req) => ({
  status: 200,
  body: {
    csrfToken: csrfForSession(req.headers["x-mock-session"] || null),
    headerName: "X-CSRF-Token",
    expiresAt: new Date(Date.now() + 3600 * 1000).toISOString(),
  },
}));

route("POST", "/auth/register", (req) => {
  const body = (req.body ?? {}) as Record<string, unknown>;
  const handle = typeof body.handle === "string" ? body.handle.trim() : "";
  const password = typeof body.password === "string" ? body.password : "";
  if (!/^[a-z][a-z0-9_-]{2,31}$/.test(handle)) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "账号名需为 4–32 位小写字母、数字、下划线或连字符，且以小写字母开头。", [
      { field: "handle", issue: "不符合账号名规则" },
    ]);
  }
  if (password.length < 12 || password.length > 128) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "口令至少 12 位。", [{ field: "password", issue: "长度不足 12 位" }]);
  }
  const state = getState();
  // 注册开放（t14）：账号名唯一约束即全部准入控制，不再校验邀请码。
  if (state.handleIndex.includes(handle)) {
    throw new MockHttpError(409, "HANDLE_TAKEN", "该账号名已被使用，请换一个。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  const principal = createPrincipal("account", handle, password);
  const token = issueToken(principal.id);
  const response = { status: 201, body: authSessionBody(principal), headers: { "X-Mock-Session": token } };
  rememberIdempotency(req, 201, response.body, principal.id);
  return response;
});

route("POST", "/auth/login", (req) => {
  const body = (req.body ?? {}) as Record<string, unknown>;
  const handle = typeof body.handle === "string" ? body.handle.trim() : "";
  const password = typeof body.password === "string" ? body.password : "";
  const principal = Object.values(getState().principals).find((p) => p.handle === handle && p.kind === "account");
  // 统一错误，不区分账号是否存在（docs/domain-and-api.md §4）
  if (!principal || principal.password !== password || principal.deletion.state === "DELETING") {
    throw new MockHttpError(401, "INVALID_CREDENTIALS", "账号名或口令不正确。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  const token = issueToken(principal.id);
  const response = { status: 200, body: authSessionBody(principal), headers: { "X-Mock-Session": token } };
  rememberIdempotency(req, 200, response.body, principal.id);
  return response;
});

route("POST", "/auth/guest", (req) => {
  const body = (req.body ?? {}) as Record<string, unknown>;
  const alias = typeof body.displayAlias === "string" && body.displayAlias.trim().length >= 2 ? body.displayAlias.trim() : `访客-${Math.random().toString(36).slice(2, 6)}`;
  const replay = checkIdempotency(req);
  if (replay) return replay;
  const principal = createPrincipal("guest", alias, null);
  const token = issueToken(principal.id);
  const response = { status: 201, body: authSessionBody(principal), headers: { "X-Mock-Session": token } };
  rememberIdempotency(req, 201, response.body, principal.id);
  return response;
});

route("POST", "/auth/logout", (req) => {
  const replay = checkIdempotency(req);
  if (replay) return replay;
  revokeToken(req.headers["x-mock-session"] || null);
  setToken(null);
  return { status: 204 };
});

/* ----- me ----- */

route("GET", "/me", (req) => {
  const principal = requireAuth(req);
  return { status: 200, body: meBody(principal) };
});

route("PUT", "/me/consents/:purpose", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const purpose = params.purpose as ConsentPurpose;
  if (!CONSENT_PURPOSES.includes(purpose)) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "未知的同意事项。", [{ field: "purpose", issue: "不属于同意事项枚举" }]);
  }
  const body = (req.body ?? {}) as Record<string, unknown>;
  const granted = body.granted === true;
  const noticeVersion = typeof body.noticeVersion === "string" ? body.noticeVersion : NOTICE_VERSION;
  const replay = checkIdempotency(req);
  if (replay) return replay;
  const record = principal.consents[purpose];
  record.granted = granted;
  record.noticeVersion = noticeVersion;
  record.grantedAt = granted ? nowIso() : record.grantedAt;
  record.revokedAt = granted ? null : nowIso();
  principal.revision += 1;
  saveState();
  const response = {
    status: 200,
    body: {
      purpose,
      noticeVersion,
      granted,
      grantedAt: record.grantedAt,
      revokedAt: record.revokedAt,
      revision: principal.revision,
      statusUrl: "/api/v1/me",
    } satisfies ConsentResponse,
  };
  rememberIdempotency(req, 200, response.body);
  return response;
});

route("DELETE", "/me", (req) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const replay = checkIdempotency(req);
  if (replay) return replay;
  principal.deletion = { requested: true, state: "DELETING", requestedAt: nowIso() };
  for (const session of Object.values(getState().sessions)) {
    if (session.principalId === principal.id) deleteSession(session);
  }
  revokeToken(req.headers["x-mock-session"] || null);
  setToken(null);
  saveState();
  const response = {
    status: 202,
    body: { id: principal.id, state: "DELETING" as const, revision: principal.revision + 1, statusUrl: "/api/v1/me" },
  };
  rememberIdempotency(req, 202, response.body);
  return response;
});

/* ----- catalog ----- */

route("GET", "/scenarios", (req) => {
  requireAuth(req);
  return { status: 200, body: { items: scenarioSummaryList(), nextCursor: null } };
});

route("GET", "/scenarios/:id", (req, params) => {
  requireAuth(req);
  if (params.id !== SCENARIO_KEY) {
    throw new MockHttpError(404, "RESOURCE_NOT_FOUND", "未找到对应资源。");
  }
  return { status: 200, body: scenarioDetail() };
});

/* ----- sessions ----- */

route("POST", "/sessions", (req) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const body = (req.body ?? {}) as Record<string, unknown>;
  const scenarioId = typeof body.scenarioId === "string" ? body.scenarioId : "";
  const releaseId = typeof body.releaseId === "string" ? body.releaseId : "";
  const modality = body.modality;
  if (scenarioId !== SCENARIO_KEY) {
    throw new MockHttpError(409, "SCENARIO_UNAVAILABLE", "该任务当前不可用，请返回目录查看其他任务。");
  }
  if (releaseId !== RELEASE_ID) {
    throw new MockHttpError(409, "RELEASE_CHANGED", "该任务的发布版本已更换或已下架，请重新选择。");
  }
  if (modality !== "text" && modality !== "voice") {
    throw new MockHttpError(422, "VALIDATION_FAILED", "不支持的输入方式。", [{ field: "modality", issue: "只能是 text 或 voice" }]);
  }
  if (modality !== "text") {
    throw new MockHttpError(422, "VALIDATION_FAILED", "P0 文字纵切暂未开放语音入口，请使用文字作答。", [
      { field: "modality", issue: "voice 尚未开放" },
    ]);
  }
  const consent = consentSummary(principal);
  if ((consent?.missingPurposes.length ?? 0) > 0) {
    throw new MockHttpError(403, "CONSENT_REQUIRED", "正式评分练习需要训练告知与文本外发同意；你也可以使用固定脚本演示。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  const session = createSession(principal.id, "text");
  const response = { status: 201, body: toSessionDetail(session, principal.kind) };
  rememberIdempotency(req, 201, response.body);
  return response;
});

route("GET", "/sessions", (req) => {
  const principal = requireAuth(req);
  const items = Object.values(getState().sessions)
    .filter((s) => s.principalId === principal.id && s.state !== "DELETING")
    .sort((a, b) => b.createdAt.localeCompare(a.createdAt) || (a.sessionId < b.sessionId ? 1 : -1))
    .map(toSessionListItem);
  const limit = Number(req.query.get("limit") ?? "20");
  const page = Number.isFinite(limit) && limit > 0 ? items.slice(0, Math.min(limit, 100)) : items.slice(0, 20);
  return { status: 200, body: { items: page, nextCursor: null } };
});

route("GET", "/sessions/:sessionId", (req, params) => {
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  return { status: 200, body: toSessionDetail(session, principal.kind) };
});

route("DELETE", "/sessions/:sessionId", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  ifMatchRevision(req, session);
  const replay = checkIdempotency(req);
  if (replay) return replay;
  deleteSession(session);
  const response = {
    status: 202,
    body: { id: session.sessionId, state: "DELETING" as const, revision: session.revision, statusUrl: `/api/v1/sessions/${session.sessionId}` },
  };
  rememberIdempotency(req, 202, response.body);
  return response;
});

/* ----- turns ----- */

route("POST", "/sessions/:sessionId/turns", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  ifMatchRevision(req, session);
  const body = (req.body ?? {}) as Record<string, unknown>;
  const modality = body.modality;
  const text = typeof body.text === "string" ? body.text : "";
  if (modality !== "text") {
    throw new MockHttpError(422, "VALIDATION_FAILED", "P0 文字纵切仅支持 modality=text。", [{ field: "modality", issue: "只能是 text" }]);
  }
  const codepoints = Array.from(text).length;
  if (codepoints < 1 || codepoints > TEXT_MAX_CODEPOINTS) {
    throw new MockHttpError(422, "TEXT_TOO_LONG", "文字作答需为 1–1,500 码点。", [
      { field: "text", issue: `${codepoints} 码点，超出 1–1,500 范围` },
    ]);
  }
  if (session.state !== "OPEN") {
    throw new MockHttpError(409, "SESSION_NOT_OPEN", "会话已不在开放状态。");
  }
  if (pendingTurnOf(session)) {
    throw new MockHttpError(409, "TURN_PENDING", "当前轮次尚未结束。");
  }
  if (completedTurnsCount(session) >= MAX_COMPLETED_TURNS) {
    throw new MockHttpError(409, "SUBMIT_NOT_ALLOWED", "已达到本轮次数上限，请提交或放弃会话。");
  }
  if (!computeAllowedActions(session).includes("create_turn")) {
    throw new MockHttpError(409, "SESSION_NOT_OPEN", "当前阶段不接受新轮次。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  const turn = createTurn(session, text);
  const response = {
    status: 202,
    body: {
      id: turn.turnId,
      state: turn.state,
      turnId: turn.turnId,
      sessionId: session.sessionId,
      ordinal: turn.ordinal,
      modality: turn.modality,
      revision: session.revision,
      statusUrl: `/api/v1/sessions/${session.sessionId}/turns/${turn.turnId}`,
    } satisfies TurnAccepted,
  };
  rememberIdempotency(req, 202, response.body);
  return response;
});

route("GET", "/sessions/:sessionId/turns/:turnId", (req, params) => {
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  const turn = session.turns.find((t) => t.turnId === params.turnId);
  if (!turn) {
    throw new MockHttpError(404, "RESOURCE_NOT_FOUND", "未找到对应资源。");
  }
  return { status: 200, body: toTurnDetail(session, turn) as TurnDetail };
});

route("PUT", "/sessions/:sessionId/turns/:turnId/confirm", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  ifMatchRevision(req, session);
  const turn = session.turns.find((t) => t.turnId === params.turnId);
  if (!turn) {
    throw new MockHttpError(404, "RESOURCE_NOT_FOUND", "未找到对应资源。");
  }
  if (turn.state !== "TRANSCRIPT_REVIEW" && turn.state !== "FAILED") {
    throw new MockHttpError(409, "TURN_NOT_CONFIRMABLE", "该轮次已不能确认。");
  }
  throw new MockHttpError(409, "TURN_NOT_CONFIRMABLE", "P0 文字链路无需转写确认。");
});

route("POST", "/sessions/:sessionId/turns/:turnId/discard", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  ifMatchRevision(req, session);
  const turn = session.turns.find((t) => t.turnId === params.turnId);
  if (!turn) {
    throw new MockHttpError(404, "RESOURCE_NOT_FOUND", "未找到对应资源。");
  }
  if (turn.state !== "TRANSCRIPT_REVIEW" && turn.state !== "FAILED") {
    throw new MockHttpError(409, "TURN_NOT_DISCARDABLE", "该轮次已不能放弃。");
  }
  return { status: 204 };
});

/* ----- submit / retry / abandon ----- */

route("POST", "/sessions/:sessionId/submit", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  ifMatchRevision(req, session);
  if (session.state !== "OPEN") {
    throw new MockHttpError(409, "SUBMIT_NOT_ALLOWED", "当前状态不允许提交。");
  }
  if (pendingTurnOf(session)) {
    throw new MockHttpError(409, "TURN_PENDING", "当前轮次尚未结束。");
  }
  if (!canSubmit(session)) {
    throw new MockHttpError(409, "SUBMIT_NOT_ALLOWED", "至少需要完成 1 个作答轮次，且到达可提交阶段。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  const snapshotId = submitSession(session);
  const response = {
    status: 202,
    body: {
      sessionId: session.sessionId,
      id: session.sessionId,
      state: session.state,
      revision: session.revision,
      statusUrl: `/api/v1/sessions/${session.sessionId}`,
      snapshotId,
    },
  };
  rememberIdempotency(req, 202, response.body);
  return response;
});

route("POST", "/sessions/:sessionId/retry-score", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  ifMatchRevision(req, session);
  if (session.state !== "SCORE_FAILED") {
    throw new MockHttpError(409, "SUBMIT_NOT_ALLOWED", "仅评分失败的会话可以重试。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  retryScore(session);
  const response = {
    status: 202,
    body: {
      sessionId: session.sessionId,
      id: session.sessionId,
      state: session.state,
      revision: session.revision,
      statusUrl: `/api/v1/sessions/${session.sessionId}`,
      snapshotId: session.snapshotId ?? undefined,
    },
  };
  rememberIdempotency(req, 202, response.body);
  return response;
});

route("POST", "/sessions/:sessionId/abandon", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  ifMatchRevision(req, session);
  if (session.state !== "OPEN") {
    throw new MockHttpError(409, "SESSION_NOT_OPEN", "仅开放中的会话可以放弃。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  abandonSession(session);
  return { status: 204 };
});

/* ----- report ----- */

function reportOrThrow(session: MockSession): Report {
  if (session.state !== "REPORT_READY" || !session.report) {
    throw new MockHttpError(409, "REPORT_NOT_READY", "报告尚未就绪，请稍后重试。", undefined, {});
  }
  return session.report;
}

route("GET", "/sessions/:sessionId/report", (req, params) => {
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  return { status: 200, body: reportOrThrow(session) };
});

route("GET", "/sessions/:sessionId/report/export", (req, params) => {
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  const report = { ...reportOrThrow(session) };
  delete report.snapshotId;
  delete report.releaseId;
  return {
    status: 200,
    body: {
      ...report,
      export: {
        deidentified: true,
        notice: "本导出为个人脱敏副本，仅用于培训用途自查。",
        exportedAt: nowIso(),
        excludes: ["snapshotId", "releaseId", "internal_job_ids", "provider_raw_outputs", "assessment_samples", "other_party_authorized_data"],
      },
    },
  };
});

/* ----- growth ----- */

route("GET", "/me/progress", (req) => {
  const principal = requireAuth(req);
  return { status: 200, body: buildProgress(principal.id) };
});

/* ---------------- 分发 ---------------- */

function completedTurnsCount(session: MockSession): number {
  return session.turns.filter((t) => t.state === "COMPLETE").length;
}

export function handleMockRequest(req: MockRequest): { status: number; body?: unknown; headers: Record<string, string> } {
  for (const r of routes) {
    const match = r.pattern.exec(req.path);
    if (!match || r.method !== req.method) continue;
    const params: Record<string, string> = {};
    r.keys.forEach((key, i) => {
      params[key] = decodeURIComponent(match[i + 1]);
    });
    const result = r.handler(req, params);
    return { status: result.status, body: result.body, headers: result.headers ?? {} };
  }
  throw new MockHttpError(404, "RESOURCE_NOT_FOUND", "未找到对应资源。");
}
