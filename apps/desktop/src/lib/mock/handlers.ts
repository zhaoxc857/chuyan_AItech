/**
 * Mock API 路由处理：按 contracts/openapi/v1.json 的语义逐端点实现
 * （状态码、错误码、Idempotency-Key / If-Match / CSRF / 同意校验 / 所有权 404）。
 *
 * 移植自参考项目（Vue 版学生端，已下线）的 mock/handlers.ts（1:1）。t14 起注册开放：
 * register 不再校验邀请码，账号名唯一约束即全部准入控制；邀请码相关状态与
 * 错误分支已全部移除。
 */
import type {
  ConfirmSource,
  ConsentPurpose,
  ConsentResponse,
  MeResponse,
  ProgressResponse,
  Report,
  StudyArm,
  StudyFormId,
  StudyTimepoint,
  TurnAccepted,
  TurnDetail,
} from "@/types/models";
import type { MockPrincipal, MockSession } from "./db";
import { latestTrainingSessions } from "@/lib/training-home";
import { AUDIO_MAX_BYTES, AUDIO_MAX_SECONDS, NOTICE_VERSION, TEXT_MAX_CODEPOINTS } from "@/constants";
import {
  MAX_COMPLETED_TURNS,
  RELEASE_ID,
  SCENARIO_KEY,
  abandonSession,
  attachVoiceAudio,
  buildMockResearchReceipt,
  canSubmit,
  canonicalJcs,
  computeAllowedActions,
  confirmVoiceTurn,
  consentSummary,
  createPrincipal,
  createSession,
  createTurn,
  createVoiceTurn,
  csrfForSession,
  deleteSession,
  discardVoiceTurn,
  getState,
  hasScriptFallback,
  isCsrfValid,
  isPiiOrCallerIdentity,
  issueToken,
  mockAsrRequiresEgress,
  mockBindsCriterion,
  mockTtsFault,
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
  let normalized: unknown = body;
  if (typeof FormData !== "undefined" && body instanceof FormData) {
    normalized = Array.from(body.entries())
      .map(([key, value]) => [
        key,
        typeof Blob !== "undefined" && value instanceof Blob
          ? {
              name: typeof File !== "undefined" && value instanceof File ? value.name : "blob",
              size: value.size,
              type: value.type,
            }
          : String(value),
      ])
      .sort(([a], [b]) => String(a).localeCompare(String(b)));
  }
  const stable = JSON.stringify(normalized, (_key, value) => {
    if (value && typeof value === "object" && !Array.isArray(value)) {
      return Object.fromEntries(Object.entries(value as Record<string, unknown>).sort(([a], [b]) => a.localeCompare(b)));
    }
    return value;
  });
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

// 浏览器演示只生成本机固定题库的模拟报告。旧报告未记录 judgeProvider，须另外核对冻结配置。
function comparableDemoSource(session: MockSession, report: Report): boolean {
  const source = report.generatedBy;
  const key = report.comparisonKey;
  return !!source && !!key && report.sessionId === session.sessionId &&
    report.scenarioStableKey === SCENARIO_KEY && session.scenarioStableKey === SCENARIO_KEY &&
    !!report.releaseId && report.releaseId === session.releaseId && key.modality === session.modality &&
    (source.judgeProvider === "mock" || (source.judgeProvider === undefined && /^mock(?:-|$)/.test(key.judgeModelId))) &&
    /^mock(?:-|$)/.test(key.providerProfileId) && key.providerProfileId === source.providerProfileId &&
    !!key.judgeModelId && key.judgeModelId === source.judgeModelId &&
    !!key.scorerPolicyVersion && key.scorerPolicyVersion === source.scorerPolicyVersion &&
    !!key.promptVersion && key.promptVersion === source.promptVersion &&
    !!key.comparisonGroup && !!key.language && !!key.inputContract && !!key.rubricVersion &&
    // 旧报告缺标记时，已完成轮次能证实脚本降级，不能据此再误报评审配置异常。
    (typeof key.scriptFallbackUsed === "boolean" || (key.scriptFallbackUsed === undefined && hasScriptFallback(session))) &&
    Number.isFinite(Date.parse(report.generatedAt));
}

function mockRecommendations(reports: Report[], single: boolean): ProgressResponse["recommendations"] {
  if (!reports.length) return single ? [] : [{
    reason: "完成一次有充分证据的练习后可查看专项建议。", scenarioStableKeys: [], status: "need_measurement",
  }];

  // 同一组内按维度分别平均，未观察到的项不参与分母。每维只选平均等级最低的指标。
  const byDimension = new Map<string, { scores: number[]; levels: Map<string, number[]> }>();
  for (const report of reports) {
    for (const d of report.dimensions) {
      if (d.status !== "observed" || d.score == null || !Number.isFinite(d.score) || d.score < 0 || d.score > 100) continue;
      const group = byDimension.get(d.code) ?? { scores: [] as number[], levels: new Map<string, number[]>() };
      group.scores.push(d.score);
      for (const c of report.criteria) {
        if (c.status !== "observed" || c.level == null || !Number.isInteger(c.level) || c.level < 1 || c.level > 5 ||
          !d.criteria.includes(c.code) || !mockBindsCriterion(d.code, c.code)) continue;
        const levels = group.levels.get(c.code) ?? [];
        levels.push(c.level);
        group.levels.set(c.code, levels);
      }
      byDimension.set(d.code, group);
    }
  }
  const average = (values: number[]) => values.reduce((sum, n) => sum + n, 0) / values.length;
  const ranked = [];
  for (const [dimensionCode, { scores, levels }] of byDimension) {
    const lowest = Array.from(levels, ([criterionCode, values]) => ({ criterionCode, level: average(values) }))
      .sort((a, b) => a.level - b.level || a.criterionCode.localeCompare(b.criterionCode))[0];
    const score = average(scores);
    if (lowest && (score < 75 || lowest.level <= 3)) {
      ranked.push({ dimensionCode, score, count: scores.length, ...lowest });
    }
  }
  return ranked.sort((a, b) => a.score - b.score || a.level - b.level || b.count - a.count ||
    a.dimensionCode.localeCompare(b.dimensionCode)).slice(0, 5).map(({ dimensionCode, criterionCode, score, level, count }) => {
    const origin = single ? "本次" : `${SCENARIO_KEY.toUpperCase()} 同组 ${count} 次平均`;
    return {
      dimensionCode, criterionCode,
      reason: `${origin}维度分 ${score.toFixed(1)}/100，指标 ${criterionCode} 为 ${level.toFixed(1)} 级。`,
      scenarioStableKeys: [SCENARIO_KEY],
      status: "available",
    };
  });
}

export function buildProgress(principalId: string, sessionId?: string, reportOnly = false): ProgressResponse {
  if (reportOnly && !sessionId) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "查看单份报告必须提供 sessionId。");
  }
  const sessions = Object.values(getState().sessions)
    .filter(s => !reportOnly || s.sessionId === sessionId)
    .filter((s): s is MockSession & { report: Report } =>
      s.principalId === principalId && s.state === "REPORT_READY" && !!s.report)
    .sort((a, b) => (Date.parse(a.report.generatedAt) || 0) - (Date.parse(b.report.generatedAt) || 0) ||
      a.report.reportId.localeCompare(b.report.reportId));

  const groups = new Map<string, { series: ProgressResponse["series"][number]; reports: Report[] }>();
  const incomparable: ProgressResponse["incomparable"] = [];
  let selected: Report[] = [];
  for (const s of sessions) {
    const report = s.report;
    const identity = { sessionId: s.sessionId, scenarioStableKey: s.scenarioStableKey, measuredAt: report.generatedAt };
    const fallback = hasScriptFallback(s) || report.comparisonKey?.scriptFallbackUsed;
    if (fallback) {
      incomparable.push({
        ...identity, reason: "script_fallback_affected",
        detail: "该练习使用了脚本降级，暂不与模型对话绘制同口径趋势。",
      });
    }
    if (report.quality !== "complete") {
      incomparable.push({
        ...identity, reason: "quality_not_complete",
        detail: "本次报告缺少评分依据，暂不参与成长趋势和专项推荐。",
      });
    }
    if (!comparableDemoSource(s, report)) {
      incomparable.push({
        ...identity, reason: "different_provider_profile",
        detail: "无法确认此报告的模拟评审配置和比较口径。",
      });
      continue;
    }
    if (fallback || report.quality !== "complete") continue;
    if (report.comparisonKey.comparable !== true) {
      incomparable.push({
        ...identity, reason: report.comparisonKey.incomparableReason ?? "different_task_version",
        detail: "比较键不一致，不能与当前口径拼接趋势。",
      });
      continue;
    }

    const key = canonicalJcs([s.scenarioStableKey, report.releaseId, report.comparisonKey]);
    let group = groups.get(key);
    if (!group) {
      group = {
        series: {
          seriesId: mockSeriesId(key), assessmentMode: "simulated", scenarioStableKey: s.scenarioStableKey,
          comparisonGroup: report.comparisonKey.comparisonGroup, points: [],
        },
        reports: [],
      };
      groups.set(key, group);
    }
    group.series.points.push({
      sessionId: s.sessionId, measuredAt: report.generatedAt, quality: report.quality,
      overallScore: report.overallScore ?? null, releaseId: report.releaseId,
      dimensionScores: Object.fromEntries(report.dimensions.map(d => [d.code, d.score])),
    });
    group.reports.push(report);
    // 模拟题库只有 C01。历史建议取最新合格组，指定会话不回退到其他记录。
    if (!sessionId) selected = group.reports;
    else if (sessionId === s.sessionId) selected = [report];
  }

  return {
    baseline: null,
    series: Array.from(groups.values(), group => group.series),
    incomparable,
    recommendations: mockRecommendations(selected, Boolean(sessionId)),
    notice: "模拟评分仅供演示，不作为个人成长基线。历史推荐按最近一次可比模拟练习所在组汇总。重复做同一题可能产生熟悉效应。",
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

route("GET", "/me/model-connection/capabilities", (req) => {
  requireAuth(req);
  const egress = mockAsrRequiresEgress();
  const ttsFault = mockTtsFault();
  return {
    status: 200,
    body: {
      storageAvailable: false,
      voice_capabilities: {
        local_asr_available: true,
        local_asr_ready: true,
        local_asr_provider: "mock",
        local_asr_error: null,
        active_asr_mode: egress ? "byok" : "mock",
        asr_requires_egress_consent: egress,
        local_tts_available: ttsFault !== "unavailable",
        local_tts_provider: "mock",
      },
    },
  };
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
  if (body.controlledMode !== undefined && typeof body.controlledMode !== "boolean") {
    throw new MockHttpError(422, "VALIDATION_FAILED", "受控施测开关格式无效。", [{ field: "controlledMode", issue: "invalid" }]);
  }
  const studyArm = parseOptionalStudyArm(body.studyArm);
  const timepoint = parseOptionalTimepoint(body.timepoint);
  const formId = parseOptionalFormId(body.formId);
  const consent = consentSummary(principal, modality);
  if ((consent?.missingPurposes.length ?? 0) > 0) {
    throw new MockHttpError(
      403,
      "CONSENT_REQUIRED",
      modality === "voice" && mockAsrRequiresEgress()
        ? "语音练习需要训练告知、文本外发与语音识别外发同意。"
        : "正式评分练习需要训练告知与文本外发同意；你也可以使用固定脚本演示。",
    );
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  const session = createSession(principal.id, modality, {
    controlledMode: Boolean(body.controlledMode),
    studyArm,
    timepoint,
    formId,
  });
  const response = { status: 201, body: toSessionDetail(session, principal.kind) };
  rememberIdempotency(req, 201, response.body);
  return response;
});

route("GET", "/sessions", (req) => {
  const principal = requireAuth(req);
  const items = Object.values(getState().sessions)
    .filter((s) => s.principalId === principal.id && s.state !== "DELETING")
    .map(toSessionListItem);
  if (req.query.get("view") === "training") {
    const { active, pending, report } = latestTrainingSessions(items);
    return { status: 200, body: { items: [active, pending, report].filter(Boolean), nextCursor: null } };
  }
  items.sort((a, b) => b.createdAt.localeCompare(a.createdAt) || (a.sessionId < b.sessionId ? 1 : -1));
  const rawLimit = Number(req.query.get("limit") ?? "20");
  const limit = Number.isFinite(rawLimit) && rawLimit > 0 ? Math.min(Math.floor(rawLimit), 100) : 20;
  const cursor = req.query.get("cursor");
  let startIndex = 0;
  if (cursor) {
    const idx = items.findIndex((item) => item.sessionId === cursor);
    if (idx >= 0) {
      startIndex = idx + 1;
    } else {
      const parsedOffset = Number(cursor);
      if (Number.isInteger(parsedOffset) && parsedOffset >= 0) startIndex = parsedOffset;
    }
  }
  const page = items.slice(startIndex, startIndex + limit);
  const hasMore = startIndex + page.length < items.length;
  const nextCursor = hasMore && page.length > 0 ? page[page.length - 1].sessionId : null;
  return { status: 200, body: { items: page, nextCursor } };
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
  if (modality !== "text" && modality !== "voice") {
    throw new MockHttpError(422, "VALIDATION_FAILED", "不支持的轮次模式。", [{ field: "modality", issue: "只能是 text 或 voice" }]);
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

  if (modality === "voice") {
    if (mockAsrRequiresEgress() && !principal.consents.voice_asr_egress?.granted) {
      throw new MockHttpError(403, "CONSENT_REQUIRED", "语音作答需要授予语音识别外发同意。");
    }
    const replay = checkIdempotency(req);
    if (replay) return replay;
    const turn = createVoiceTurn(session);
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
        uploadUrl: `/api/v1/sessions/${session.sessionId}/turns/${turn.turnId}/audio`,
      } satisfies TurnAccepted,
    };
    rememberIdempotency(req, 202, response.body);
    return response;
  }

  const text = typeof body.text === "string" ? body.text : "";
  const codepoints = Array.from(text).length;
  if (codepoints < 1 || codepoints > TEXT_MAX_CODEPOINTS) {
    throw new MockHttpError(422, "TEXT_TOO_LONG", "文字作答需为 1–1,500 码点。", [
      { field: "text", issue: `${codepoints} 码点，超出 1–1,500 范围` },
    ]);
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

route("POST", "/sessions/:sessionId/turns/:turnId/audio", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  ifMatchRevision(req, session);
  const turn = session.turns.find((t) => t.turnId === params.turnId);
  if (!turn) {
    throw new MockHttpError(404, "RESOURCE_NOT_FOUND", "未找到对应资源。");
  }
  if (turn.modality !== "voice" || turn.state !== "ASR_PENDING") {
    throw new MockHttpError(409, "TURN_NOT_CONFIRMABLE", "该轮次当前不接受音频上传。");
  }
  if (mockAsrRequiresEgress() && !principal.consents.voice_asr_egress?.granted) {
    throw new MockHttpError(403, "CONSENT_REQUIRED", "上传语音需要语音识别外发同意。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  if (typeof FormData === "undefined" || !(req.body instanceof FormData)) {
    throw new MockHttpError(415, "UNSUPPORTED_MEDIA_TYPE", "请使用 multipart/form-data 上传音频。");
  }
  const file = req.body.get("file");
  if (typeof Blob === "undefined" || !(file instanceof Blob) || file.size === 0) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "请附上非空音频文件。");
  }
  if (file.size > AUDIO_MAX_BYTES) {
    throw new MockHttpError(413, "AUDIO_TOO_LARGE", "音频超过 8 MiB 上限。");
  }
  const mime = (file.type || "").split(";")[0].trim().toLowerCase();
  const filename = typeof File !== "undefined" && file instanceof File ? file.name.toLowerCase() : "";
  const allowedMimes = new Set(["audio/wav", "audio/x-wav", "audio/wave", "audio/webm", "audio/ogg", "audio/mp4", "audio/x-m4a", "audio/m4a", "audio/mpeg", "audio/mp3"]);
  const allowedExts = [".wav", ".webm", ".ogg", ".m4a", ".mp4", ".mp3"];
  if (!allowedMimes.has(mime) && !allowedExts.some((ext) => filename.endsWith(ext))) {
    throw new MockHttpError(415, "AUDIO_FORMAT_UNSUPPORTED", "音频格式不受支持。");
  }
  const rawDuration = req.body.get("durationMs");
  let parsedDuration: number | undefined;
  if (typeof rawDuration === "string") {
    const trimmed = rawDuration.trim();
    if (trimmed.length > 0) {
      if (!/^-?\d+$/.test(trimmed)) {
        throw new MockHttpError(422, "VALIDATION_FAILED", "durationMs 必须为整数。");
      }
      parsedDuration = Number(trimmed);
      if (!Number.isFinite(parsedDuration) || parsedDuration <= 0) {
        throw new MockHttpError(422, "VALIDATION_FAILED", "录音时长必须大于 0。");
      }
      if (parsedDuration > AUDIO_MAX_SECONDS * 1000) {
        throw new MockHttpError(422, "AUDIO_TOO_LONG", "录音超过 120 秒上限。");
      }
    }
  } else if (rawDuration !== null) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "durationMs 必须为整数。");
  }
  attachVoiceAudio(session, turn, parsedDuration);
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
  const otherPending = session.turns.find(
    (t) => t.turnId !== turn.turnId && t.state !== "COMPLETE" && t.state !== "DISCARDED",
  );
  if (otherPending) {
    throw new MockHttpError(409, "TURN_PENDING", "其他轮次尚未结束，不能确认本轮。");
  }
  const body = (req.body ?? {}) as Record<string, unknown>;
  const source = body.source as ConfirmSource | undefined;
  const text = typeof body.text === "string" ? body.text : "";
  if (source !== "corrected_asr" && source !== "typed_recovery") {
    throw new MockHttpError(422, "VALIDATION_FAILED", "无效的确认来源。");
  }
  if (source === "corrected_asr" && turn.state !== "TRANSCRIPT_REVIEW") {
    throw new MockHttpError(409, "TURN_NOT_CONFIRMABLE", "该轮次已不能确认转写。");
  }
  if (source === "typed_recovery" && turn.state !== "FAILED") {
    throw new MockHttpError(409, "TURN_NOT_CONFIRMABLE", "仅失败轮次可使用文字补救。");
  }
  if (
    source === "typed_recovery" &&
    turn.utterances.some((u) => u.role === "student" && u.confirmed)
  ) {
    throw new MockHttpError(409, "TURN_NOT_CONFIRMABLE", "已确认作答不可覆盖，请放弃本轮后重新作答。");
  }
  const codepoints = Array.from(text).length;
  if (codepoints < 1 || codepoints > TEXT_MAX_CODEPOINTS) {
    throw new MockHttpError(422, "TEXT_TOO_LONG", "文字作答需为 1–1,500 码点。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  confirmVoiceTurn(session, turn, text, source);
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

route("POST", "/sessions/:sessionId/turns/:turnId/discard", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  ifMatchRevision(req, session);
  const turn = session.turns.find((t) => t.turnId === params.turnId);
  if (!turn) {
    throw new MockHttpError(404, "RESOURCE_NOT_FOUND", "未找到对应资源。");
  }
  if (turn.state !== "ASR_PENDING" && turn.state !== "TRANSCRIPT_REVIEW" && turn.state !== "FAILED") {
    throw new MockHttpError(409, "TURN_NOT_DISCARDABLE", "该轮次已不能放弃。");
  }
  const replay = checkIdempotency(req);
  if (replay) return replay;
  discardVoiceTurn(session, turn);
  rememberIdempotency(req, 204, null);
  return { status: 204 };
});

/* ----- tts ----- */

function buildMockTtsWavBlob(text: string): Blob {
  const sampleRate = 16000;
  const samplesCount = Math.min(sampleRate * 2, Math.max(4000, text.length * 400));
  const dataSize = samplesCount * 2;
  const buffer = new ArrayBuffer(44 + dataSize);
  const view = new DataView(buffer);
  const ascii = (offset: number, s: string) => {
    for (let i = 0; i < s.length; i += 1) view.setUint8(offset + i, s.charCodeAt(i));
  };
  ascii(0, "RIFF");
  view.setUint32(4, 36 + dataSize, true);
  ascii(8, "WAVE");
  ascii(12, "fmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, sampleRate, true);
  view.setUint32(28, sampleRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  ascii(36, "data");
  view.setUint32(40, dataSize, true);
  return new Blob([buffer], { type: "audio/wav" });
}

route("POST", "/sessions/:sessionId/tts", (req, params) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  const fault = mockTtsFault();
  if (fault === "unavailable" || fault === "timeout") {
    throw new MockHttpError(503, "TTS_UNAVAILABLE", "本地语音合成暂不可用，请直接阅读文字台词。");
  }
  const body = (req.body ?? {}) as Record<string, unknown>;
  const source = body.source;
  if (source !== "opening" && source !== "turn") {
    throw new MockHttpError(422, "VALIDATION_FAILED", "不支持的语音合成来源。", [
      { field: "source", issue: "只能是 opening 或 turn" },
    ]);
  }
  let text = "";
  if (source === "opening") {
    text = session.opening.roleText?.trim() ?? "";
    if (!text) {
      throw new MockHttpError(422, "TTS_TEXT_UNAVAILABLE", "当前开场暂无可朗读的角色台词。");
    }
  } else {
    const turnId = typeof body.turn_id === "string" ? body.turn_id.trim() : "";
    if (!turnId) {
      throw new MockHttpError(422, "VALIDATION_FAILED", "缺少轮次 ID。", [
        { field: "turn_id", issue: "source 为 turn 时必填" },
      ]);
    }
    const turn = session.turns.find((t) => t.turnId === turnId);
    if (!turn) {
      throw new MockHttpError(404, "RESOURCE_NOT_FOUND", "未找到对应轮次。");
    }
    if (turn.state !== "COMPLETE") {
      throw new MockHttpError(422, "TTS_TEXT_UNAVAILABLE", "当前轮次尚未完成角色回复，暂不可朗读。");
    }
    const roleUtterance = turn.utterances.find(
      (u) =>
        u.role === "role" &&
        (u.source === undefined || u.source === "role_model" || u.source === "role_script_fallback"),
    );
    text = (roleUtterance?.text ?? "").trim();
    if (!text) {
      throw new MockHttpError(422, "TTS_TEXT_UNAVAILABLE", "该轮次暂无可朗读的角色台词。");
    }
  }
  return {
    status: 200,
    body: buildMockTtsWavBlob(text),
    headers: {
      "Content-Type": "audio/wav",
      "Cache-Control": "no-store",
      "X-TTS-Provider": "mock",
    },
  };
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

/* ----- research receipts ----- */

const ALLOWED_ARMS = new Set<StudyArm>(["intervention", "control", "unspecified"]);
const ALLOWED_TIMEPOINTS = new Set<StudyTimepoint>(["T0", "T4", "practice"]);
const ALLOWED_FORMS = new Set<StudyFormId>(["form_a", "form_b"]);

function parseOptionalStudyArm(raw: unknown): StudyArm | null {
  if (raw === undefined || raw === null || raw === "") return null;
  if (typeof raw !== "string" || !ALLOWED_ARMS.has(raw as StudyArm)) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "studyArm 取值不合法。", [{ field: "studyArm", issue: "invalid" }]);
  }
  return raw as StudyArm;
}

function parseOptionalTimepoint(raw: unknown): StudyTimepoint | null {
  if (raw === undefined || raw === null || raw === "") return null;
  if (typeof raw !== "string" || !ALLOWED_TIMEPOINTS.has(raw as StudyTimepoint)) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "timepoint 取值不合法。", [{ field: "timepoint", issue: "invalid" }]);
  }
  return raw as StudyTimepoint;
}

function parseOptionalFormId(raw: unknown): StudyFormId | null {
  if (raw === undefined || raw === null || raw === "") return null;
  if (typeof raw !== "string" || !ALLOWED_FORMS.has(raw as StudyFormId)) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "formId 取值不合法。", [{ field: "formId", issue: "invalid" }]);
  }
  return raw as StudyFormId;
}

function validateStudyPseudonym(principal: MockPrincipal, raw: unknown): string | null {
  if (raw === undefined || raw === null) return null;
  if (typeof raw !== "string") {
    throw new MockHttpError(422, "VALIDATION_FAILED", "studyPseudonym 必须为字符串。", [{ field: "studyPseudonym", issue: "invalid" }]);
  }
  const cleaned = raw.trim();
  if (cleaned.length < 1 || cleaned.length > 64) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "studyPseudonym 必须为 1–64 个字符。", [{ field: "studyPseudonym", issue: "invalid" }]);
  }
  if (isPiiOrCallerIdentity(principal, cleaned)) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "studyPseudonym 不能包含账号标识或直接个人隐私信息。", [
      { field: "studyPseudonym", issue: "pii_forbidden" },
    ]);
  }
  return cleaned;
}

function resolveBatchField<T extends string>(
  fieldName: string,
  override: T | null,
  sessionValues: Array<T | null | undefined>,
  defaultValue: T,
): T;
function resolveBatchField<T extends string>(
  fieldName: string,
  override: T | null,
  sessionValues: Array<T | null | undefined>,
  defaultValue: null,
): T | null;
function resolveBatchField<T extends string>(
  fieldName: string,
  override: T | null,
  sessionValues: Array<T | null | undefined>,
  defaultValue: T | null,
): T | null {
  if (override !== null) return override;
  const distinct = new Set(sessionValues.filter((v): v is T => v !== undefined && v !== null));
  if (distinct.size > 1) {
    throw new MockHttpError(
      422,
      "VALIDATION_FAILED",
      `批次内会话的 ${fieldName} 不一致，请显式指定 ${fieldName}。`,
      [{ field: fieldName, issue: "conflicting_values" }],
    );
  }
  return distinct.values().next().value ?? defaultValue;
}

function requireResearchConsent(principal: MockPrincipal): void {
  const consent = principal.consents.research_participation;
  if (!consent?.granted || consent.noticeVersion !== NOTICE_VERSION) {
    throw new MockHttpError(403, "CONSENT_REQUIRED", "导出研究回执前，请先确认当前版本的研究参与同意。");
  }
}

route("GET", "/sessions/:sessionId/research-receipt", (req, params) => {
  const principal = requireAuth(req);
  const session = ownSession(principal, params.sessionId);
  reportOrThrow(session);
  requireResearchConsent(principal);
  const rawPseudonym = req.query.get("studyPseudonym");
  const studyPseudonym = rawPseudonym !== null ? validateStudyPseudonym(principal, rawPseudonym) : null;
  const studyArm = resolveBatchField(
    "studyArm",
    parseOptionalStudyArm(req.query.get("studyArm")),
    [session.studyArm],
    "unspecified",
  );
  const timepoint = resolveBatchField(
    "timepoint",
    parseOptionalTimepoint(req.query.get("timepoint")),
    [session.timepoint],
    "practice",
  );
  const formId = resolveBatchField(
    "formId",
    parseOptionalFormId(req.query.get("formId")),
    [session.formId],
    null,
  );
  return {
    status: 200,
    body: buildMockResearchReceipt(principal, [session], { studyPseudonym, studyArm, timepoint, formId }),
  };
});

route("POST", "/research-receipts", (req) => {
  requireCsrf(req);
  const principal = requireAuth(req);
  const body = (req.body ?? {}) as Record<string, unknown>;
  const sessionIdsRaw = body.sessionIds;
  if (
    !Array.isArray(sessionIdsRaw) ||
    sessionIdsRaw.length < 1 ||
    sessionIdsRaw.length > 20 ||
    sessionIdsRaw.some((id) => typeof id !== "string" || !id.trim())
  ) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "sessionIds 必须包含 1–20 个有效会话 ID。", [
      { field: "sessionIds", issue: "invalid" },
    ]);
  }
  const sessions = sessionIdsRaw.map((sid) => ownSession(principal, sid));
  if (new Set(sessions.map((s) => s.sessionId)).size !== sessions.length) {
    throw new MockHttpError(422, "VALIDATION_FAILED", "sessionIds 不能包含重复会话。", [
      { field: "sessionIds", issue: "duplicate" },
    ]);
  }
  for (const s of sessions) {
    reportOrThrow(s);
  }
  requireResearchConsent(principal);
  const replay = checkIdempotency(req);
  if (replay) return replay;

  const studyPseudonym = validateStudyPseudonym(principal, body.studyPseudonym);
  const studyArm = resolveBatchField(
    "studyArm",
    parseOptionalStudyArm(body.studyArm),
    sessions.map((s) => s.studyArm),
    "unspecified",
  );
  const timepoint = resolveBatchField(
    "timepoint",
    parseOptionalTimepoint(body.timepoint),
    sessions.map((s) => s.timepoint),
    "practice",
  );
  const formId = resolveBatchField(
    "formId",
    parseOptionalFormId(body.formId),
    sessions.map((s) => s.formId),
    null,
  );
  const receipt = buildMockResearchReceipt(principal, sessions, {
    studyPseudonym,
    studyArm,
    timepoint,
    formId,
  });
  rememberIdempotency(req, 200, receipt);
  return { status: 200, body: receipt };
});

/* ----- growth ----- */

route("GET", "/me/progress", (req) => {
  const principal = requireAuth(req);
  const reportOnly = req.query.get("reportOnly") === "true";
  return { status: 200, body: buildProgress(principal.id, req.query.get("sessionId") ?? undefined, reportOnly) };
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
