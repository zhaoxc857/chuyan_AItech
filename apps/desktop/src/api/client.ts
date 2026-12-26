/**
 * API 客户端：mock / live 双模式，统一处理
 * - cookie 会话（live: credentials=include；mock: X-Mock-Session 头模拟 HttpOnly cookie）
 * - CSRF（GET /auth/csrf 取token，写操作回带 X-CSRF-Token）
 * - Idempotency-Key（所有写操作）
 * - If-Match（会话写操作，基于 revision）
 * - 统一错误体 ErrorEnvelope → ApiError（含 Retry-After）
 *
 * 移植自参考项目（Vue 版学生端，已下线）的 api/client.ts（1:1，按 t14 后的契约裁剪：
 * register 入参只有 handle + password，无邀请码）。
 */
import type { ErrorCode, ErrorEnvelope } from "@/types/models";
import type { components } from "@/types/api";
import { newIdempotencyKey } from "@/utils/uuid";
import { ANSWER_CODE_POINT_LIMIT, countCodePoints } from "@/lib/answer-counter";
import { getToken, setToken } from "@/lib/mock/db";
import { mockRequest } from "@/lib/mock";
import { apiMode, getApiBaseUrl, type ApiMode } from "@/lib/settings";

export type { ApiMode };
export type ChatGPTConnection = components["schemas"]["ChatGPTConnection"];
export type ChatGPTConnectionTestRequest = components["schemas"]["ChatGPTConnectionTestRequest"];
export type ChatGPTPlanConfiguration = components["schemas"]["ChatGPTPlanConfiguration"];
export type ChatGPTLoginOptions = { registrationId: string } | { newAccount: true };

/** 统一包装 fetch / mock 响应，并保留发出请求时的 CSRF 缓存代次。 */
interface MinimalResponse {
  csrfGeneration: number;
  status: number;
  ok: boolean;
  json(): Promise<unknown>;
  text?(): Promise<string>;
  blob?(): Promise<Blob>;
  header(name: string): string | null;
}

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: ErrorCode,
    message: string,
    public requestId: string,
    public retryable: boolean,
    public details?: { field: string; issue: string }[],
    public retryAfterSeconds?: number,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

let csrfToken: string | null = null;
let csrfHeaderName = "X-CSRF-Token";
let csrfGeneration = 0;

/**
 * 丢弃缓存的 CSRF token。
 *
 * **为什么必须这么做**：服务端的 CSRF token 是 `<seed>.<hmac(sessionTokenHash, seed)>`
 * （`career_sim/security/sessions.py`），与**当前会话令牌**绑定。而注册 / 登录 /
 * 访客 / 注销都会**轮换会话令牌**（`identity._issue_session`），旧 token 的签名
 * 立刻失效。若客户端继续缓存旧 token，之后所有 `/sessions/*` 写操作都会被服务端
 * 判 403 `CSRF_TOKEN_INVALID`——mock 模式不校验绑定关系，所以只有 live 联调才会暴露
 * （QA 在真实 Chrome + 真实 FastAPI 上复现：POST /api/v1/sessions → 403）。
 */
function resetCsrf(): void {
  csrfToken = null;
  csrfGeneration += 1;
}

async function ensureCsrf(): Promise<void> {
  if (csrfToken) return;
  const res = await rawRequest("GET", "/auth/csrf", {});
  const body = (await res.json()) as { csrfToken: string; headerName: string };
  csrfToken = body.csrfToken;
  csrfHeaderName = body.headerName;
}

interface RequestOptions {
  body?: unknown;
  /** 本机临时字幕专用，直接发送 WAV，不生成业务回执。 */
  previewWav?: Blob;
  query?: Record<string, string | number | undefined>;
  /** 写操作：自动生成并回带 Idempotency-Key */
  idempotencyScope?: string;
  /** 会话写操作：基于 revision 的乐观锁 */
  ifMatch?: number;
  /** 仅传回本人核对过的文本配置标识。 */
  textPlanId?: string;
  expectedPrincipal?: string;
  /** 是否需要 CSRF（默认：非 GET 即需要） */
  csrf?: boolean;
  /** 可选取消信号 */
  signal?: AbortSignal;
}

async function rawRequest(
  method: string,
  path: string,
  options: RequestOptions,
): Promise<MinimalResponse> {
  const needsCsrf = options.csrf ?? method !== "GET";
  const headers: Record<string, string> = {};

  if (options.idempotencyScope) {
    headers["Idempotency-Key"] = newIdempotencyKey(options.idempotencyScope);
  }
  if (options.expectedPrincipal !== undefined) headers["X-Expected-Principal"] = options.expectedPrincipal;
  if (options.textPlanId !== undefined) {
    headers["X-Text-Plan"] = options.textPlanId;
  }
  if (options.ifMatch !== undefined) {
    headers["If-Match"] = `"${options.ifMatch}"`;
  }
  if (needsCsrf) {
    if (options.previewWav) requireLocalVoicePreview();
    await ensureCsrf();
    headers[csrfHeaderName] = csrfToken as string;
  }

  // CSRF 初始化是异步的，等待期间后端设置可能已变；发送凭据前再次检查。
  if (options.previewWav) requireLocalVoicePreview();
  const privatePractice = options.expectedPrincipal !== undefined || path.endsWith("/report/rewrite-review") || path === "/me/practice-notes" || path === "/me/career-followup";
  if (privatePractice || path.startsWith("/me/chatgpt") ||
    (path.startsWith("/me/model-connection") && path !== "/me/model-connection/capabilities")) {
    requireLocalModelBackend();
  }
  const requestCsrfGeneration = csrfGeneration;

  if (apiMode() === "mock") {
    if (options.signal?.aborted) {
      throw new DOMException("The operation was aborted.", "AbortError");
    }
    const query = new URLSearchParams();
    if (options.query) {
      for (const [key, value] of Object.entries(options.query)) {
        if (value !== undefined && value !== "") query.set(key, String(value));
      }
    }
    const mockHeaders: Record<string, string> = { ...headers };
    for (const [key, value] of Object.entries(headers)) {
      mockHeaders[key.toLowerCase()] = value;
    }
    mockHeaders["x-mock-session"] = getToken() ?? "";
    const response = await (options.signal
      ? new Promise<Awaited<ReturnType<typeof mockRequest>>>((resolve, reject) => {
          const onAbort = () => reject(new DOMException("The operation was aborted.", "AbortError"));
          options.signal!.addEventListener("abort", onAbort, { once: true });
          mockRequest({ method, path, query, body: options.body ?? null, headers: mockHeaders }).then(
            (res) => {
              options.signal?.removeEventListener("abort", onAbort);
              resolve(res);
            },
            (err) => {
              options.signal?.removeEventListener("abort", onAbort);
              reject(err);
            },
          );
        })
      : mockRequest({ method, path, query, body: options.body ?? null, headers: mockHeaders }));
    return {
      csrfGeneration: requestCsrfGeneration,
      status: response.status,
      ok: response.ok,
      json: () => response.json(),
      text: typeof response.text === "function" ? () => response.text() : undefined,
      blob: typeof response.blob === "function" ? () => response.blob() : undefined,
      header: (name: string) => response.header(name),
    };
  }

  // live：基址来自设置（默认同源相对 /api/v1，可覆盖为 dev 代理 / 直连地址）。
  const base = getApiBaseUrl() || "/api/v1";
  const url = new URL(`${base}${path}`, globalThis.location?.origin ?? "http://localhost");
  if (options.query) {
    for (const [key, value] of Object.entries(options.query)) {
      if (value !== undefined && value !== "") url.searchParams.set(key, String(value));
    }
  }
  const fetchHeaders: Record<string, string> = { ...headers };
  let body: BodyInit | undefined;
  if (options.previewWav) {
    body = options.previewWav;
    fetchHeaders["Content-Type"] = "audio/wav";
  } else if (options.body !== undefined) {
    if (typeof FormData !== "undefined" && options.body instanceof FormData) {
      body = options.body;
    } else {
      body = JSON.stringify(options.body);
      fetchHeaders["Content-Type"] = "application/json";
    }
  }
  const response = await fetch(url.toString(), {
    method,
    credentials: "include",
    ...(options.previewWav || privatePractice ? { mode: "same-origin" as const, redirect: "error" as const, cache: "no-store" as const } : {}),
    headers: fetchHeaders,
    body,
    signal: options.signal,
  });
  return {
    csrfGeneration: requestCsrfGeneration,
    status: response.status,
    ok: response.ok,
    json: () => response.json(),
    text: typeof response.text === "function" ? () => response.text() : undefined,
    blob: typeof response.blob === "function" ? () => response.blob() : undefined,
    header: (name: string) => response.headers.get(name),
  };
}

async function request<T>(method: string, path: string, options: RequestOptions = {}): Promise<T> {
  const res = await rawRequest(method, path, options);
  if (!res.ok) await throwFromResponse(res);
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

async function requestRawText<T>(
  method: string,
  path: string,
  options: RequestOptions = {},
): Promise<{ data: T; rawText: string }> {
  const res = await rawRequest(method, path, options);
  if (!res.ok) await throwFromResponse(res);
  if (typeof res.text === "function") {
    const rawText = await res.text();
    return { data: JSON.parse(rawText) as T, rawText };
  }
  const data = (await res.json()) as T;
  return { data, rawText: JSON.stringify(data, null, 2) };
}

async function throwFromResponse(res: MinimalResponse): Promise<never> {
  let envelope: ErrorEnvelope | null = null;
  try {
    envelope = (await res.json()) as ErrorEnvelope;
  } catch {
    envelope = null;
  }
  // 仅当前代的会话/CSRF 失效错误可丢弃缓存，下一次显式写入再初始化。
  // 请求或错误体可能跨过身份切换才到达；旧错误仍抛出，但不能清除新会话缓存。
  if (
    res.csrfGeneration === csrfGeneration &&
    (envelope?.code === "UNAUTHENTICATED" || envelope?.code === "CSRF_TOKEN_INVALID")
  ) {
    resetCsrf();
  }
  const retryAfter = res.header("Retry-After");
  throw new ApiError(
    res.status,
    envelope?.code ?? "INTERNAL_ERROR",
    envelope?.message ?? "请求失败，请稍后重试。",
    envelope?.requestId ?? "—",
    envelope?.retryable ?? res.status >= 500,
    envelope?.details,
    retryAfter ? Number(retryAfter) : undefined,
  );
}

/** 网络层失败（断网、DNS、CORS）——不应当成提交失败，仅提示重试。 */
export function isNetworkError(error: unknown): boolean {
  return error instanceof TypeError;
}

/** 认证成功后由 mock 回带的会话令牌落盘（live 模式由 Set-Cookie 完成）。 */
function captureSessionToken(res: MinimalResponse): void {
  const token = res.header("X-Mock-Session");
  if (token) setToken(token);
}

/* ------------------------------------------------------------------ */
/* 类型化 API（端点与 contracts/openapi/v1.json 一一对应）                 */
/* ------------------------------------------------------------------ */

import type {
  AuthSession,
  ByokSlot,
  ConsentResponse,
  DeletionAccepted,
  MeResponse,
  ModelConnection,
  ModelConnectionCapabilities,
  ModelConnectionSettings,
  ModelConnectionUpdate,
  ModelConnectionTestResult,
  ProgressResponse,
  Report,
  ReportExport,
  ResearchReceipt,
  ResearchReceiptBatchRequest,
  ScenarioDetail,
  ScenarioPage,
  SessionCreateRequest,
  SessionDetail,
  SessionPage,
  StudyArm,
  StudyFormId,
  StudyTimepoint,
  SubmitAccepted,
  TtsSynthesizeRequest,
  TurnAccepted,
  TurnConfirmRequest,
  TurnCreateRequest,
  TurnDetail,
} from "@/types/models";

/** Key 只能发往同源回环本机服务，绝不交给 mock、远程 API 或自定义代理。 */
export function canManageModelConnection(): boolean {
  if (apiMode() !== "live" || typeof window === "undefined") return false;
  try {
    const url = new URL(getApiBaseUrl(), window.location.origin);
    return url.origin === window.location.origin &&
      ["127.0.0.1", "localhost", "[::1]"].includes(url.hostname) &&
      url.pathname.replace(/\/$/, "") === "/api/v1" &&
      !url.username && !url.password && !url.search && !url.hash;
  } catch {
    return false;
  }
}

function requireLocalModelBackend(): void {
  if (!canManageModelConnection()) {
    throw new ApiError(403, "FORBIDDEN", "请连接同源本机服务后管理模型连接。", "byok-local-only", false);
  }
}

function requireLocalVoicePreview(): void {
  if (!canManageModelConnection()) {
    throw new ApiError(403, "FORBIDDEN", "临时字幕仅在本机同源服务中可用。", "voice-preview-local-only", false);
  }
}

function chatgptAction(
  action: "login" | "cancel" | "refresh" | "logout" | "configure" | "usage",
  body: ChatGPTPlanConfiguration | ChatGPTLoginOptions | Record<string, never> = {},
): Promise<ChatGPTConnection> {
  requireLocalModelBackend();
  return request("POST", `/me/chatgpt/${action}`, {
    body,
    idempotencyScope: `chatgpt-${action}`,
  });
}

export interface ConsentUpdate {
  granted: boolean;
  noticeVersion: string;
}

export const api = {
  /* auth */
  async csrf(): Promise<{ csrfToken: string; headerName: string; expiresAt: string }> {
    return request("GET", "/auth/csrf");
  },
  /** 注册（t14 起开放注册，无邀请码）：账号名唯一约束即全部准入控制。 */
  async register(input: { handle: string; password: string }): Promise<AuthSession> {
    const res = await rawRequest("POST", "/auth/register", { body: input, idempotencyScope: "register" });
    captureSessionToken(res);
    resetCsrf(); // 注册轮换会话令牌 → 旧 CSRF token 立即失效
    return readJsonOrThrow<AuthSession>(res);
  },
  async login(input: { handle: string; password: string }): Promise<AuthSession> {
    const res = await rawRequest("POST", "/auth/login", { body: input, idempotencyScope: "login" });
    captureSessionToken(res);
    resetCsrf();
    return readJsonOrThrow<AuthSession>(res);
  },
  async guest(input: { displayAlias?: string } = {}): Promise<AuthSession> {
    const res = await rawRequest("POST", "/auth/guest", { body: input, idempotencyScope: "guest" });
    captureSessionToken(res);
    resetCsrf();
    return readJsonOrThrow<AuthSession>(res);
  },
  async logout(): Promise<void> {
    await request<void>("POST", "/auth/logout", { idempotencyScope: "logout" });
    setToken(null);
    resetCsrf();
  },

  /* me */
  me(): Promise<MeResponse> {
    return request("GET", "/me");
  },
  putConsent(purpose: string, input: ConsentUpdate): Promise<ConsentResponse> {
    return request("PUT", `/me/consents/${encodeURIComponent(purpose)}`, { body: input, idempotencyScope: "consent" });
  },
  deleteMe(): Promise<DeletionAccepted> {
    return request("DELETE", "/me", { idempotencyScope: "delete-me" });
  },

  /* BYOK & 本机能力：保存与启动不调用模型，capabilities 可在访客/模拟模式读取。 */
  modelConnectionCapabilities(expectedPrincipal?: string): Promise<ModelConnectionCapabilities> {
    return request("GET", "/me/model-connection/capabilities", { expectedPrincipal });
  },
  chatgptStatus(signal?: AbortSignal): Promise<ChatGPTConnection> {
    requireLocalModelBackend();
    return request("GET", "/me/chatgpt", { signal });
  },
  chatgptLogin(input?: ChatGPTLoginOptions): Promise<ChatGPTConnection> {
    if (!input) return chatgptAction("login");
    return chatgptAction("login", "registrationId" in input ? { registrationId: input.registrationId } : { newAccount: true });
  },
  chatgptCancel: () => chatgptAction("cancel"),
  chatgptRefresh: () => chatgptAction("refresh"),
  chatgptLogout: () => chatgptAction("logout"),
  chatgptUsage: () => chatgptAction("usage"),
  chatgptConfigure: ({ modelId, enabled }: ChatGPTPlanConfiguration) => chatgptAction("configure", { modelId, enabled }),
  chatgptTest({ registrationId, connectionId, modelId, confirmCost }: ChatGPTConnectionTestRequest): Promise<ModelConnectionTestResult> {
    requireLocalModelBackend();
    if (confirmCost !== true) {
      throw new ApiError(422, "VALIDATION_FAILED", "请先确认测试会使用套餐额度。", "chatgpt-confirm-cost", false);
    }
    return request("POST", "/me/chatgpt/test", {
      body: { registrationId, connectionId, modelId, confirmCost },
      idempotencyScope: "chatgpt-test",
    });
  },
  modelConnection(): Promise<ModelConnectionSettings> {
    requireLocalModelBackend();
    return request("GET", "/me/model-connection");
  },
  saveModelConnection(input: ModelConnectionUpdate): Promise<ModelConnection> {
    requireLocalModelBackend();
    return request("PUT", "/me/model-connection", { body: input, idempotencyScope: "byok-save" });
  },
  deleteModelConnection(revision: number): Promise<void> {
    requireLocalModelBackend();
    return request("DELETE", "/me/model-connection", { ifMatch: revision, idempotencyScope: "byok-delete" });
  },
  testModelConnection(revision: number): Promise<ModelConnectionTestResult> {
    requireLocalModelBackend();
    return request("POST", "/me/model-connection/test", {
      body: { revision, confirmCost: true }, idempotencyScope: "byok-test",
    });
  },
  modelConnections(): Promise<ModelConnectionSettings> {
    requireLocalModelBackend();
    return request("GET", "/me/model-connections");
  },
  saveModelConnectionSlot(slot: ByokSlot, input: ModelConnectionUpdate): Promise<ModelConnection> {
    requireLocalModelBackend();
    return request("PUT", `/me/model-connections/${encodeURIComponent(slot)}`, {
      body: input,
      idempotencyScope: `byok-save-${slot}`,
    });
  },
  deleteModelConnectionSlot(slot: ByokSlot, revision: number): Promise<void> {
    requireLocalModelBackend();
    return request("DELETE", `/me/model-connections/${encodeURIComponent(slot)}`, {
      ifMatch: revision,
      idempotencyScope: `byok-delete-${slot}`,
    });
  },
  testModelConnectionSlot(slot: ByokSlot, revision: number): Promise<ModelConnectionTestResult> {
    requireLocalModelBackend();
    return request("POST", `/me/model-connections/${encodeURIComponent(slot)}/test`, {
      body: { revision, confirmCost: true },
      idempotencyScope: `byok-test-${slot}`,
    });
  },

  /* catalog */
  scenarios(query?: { cursor?: string; limit?: number }): Promise<ScenarioPage> {
    return request("GET", "/scenarios", query ? { query } : {});
  },
  scenario(id: string): Promise<ScenarioDetail> {
    return request("GET", `/scenarios/${encodeURIComponent(id)}`);
  },

  /* sessions */
  createSession(
    input: Omit<SessionCreateRequest, "controlledMode"> & { controlledMode?: boolean },
  ): Promise<SessionDetail> {
    return request("POST", "/sessions", { body: input, idempotencyScope: "create-session" });
  },
  sessions(query: { cursor?: string; limit?: number; view?: "training" } = {}): Promise<SessionPage> {
    return request("GET", "/sessions", { query });
  },
  session(sessionId: string, options?: { expectedPrincipal: string; signal?: AbortSignal }): Promise<SessionDetail> {
    return request("GET", `/sessions/${encodeURIComponent(sessionId)}`, options);
  },
  deleteSession(sessionId: string, revision: number): Promise<DeletionAccepted> {
    return request("DELETE", `/sessions/${encodeURIComponent(sessionId)}`, { ifMatch: revision, idempotencyScope: "delete-session" });
  },

  /* turns */
  createTurn(sessionId: string, revision: number, input: TurnCreateRequest, textPlanId?: string): Promise<TurnAccepted> {
    return request("POST", `/sessions/${encodeURIComponent(sessionId)}/turns`, { body: input, ifMatch: revision, textPlanId, idempotencyScope: "create-turn" });
  },
  uploadTurnAudio(
    sessionId: string,
    turnId: string,
    revision: number,
    file: File | Blob,
    durationMs?: number,
  ): Promise<TurnAccepted> {
    const form = new FormData();
    const filename = typeof File !== "undefined" && file instanceof File && file.name ? file.name : "recording.wav";
    form.append("file", file, filename);
    if (typeof durationMs === "number" && Number.isFinite(durationMs) && Math.round(durationMs) > 0) {
      form.append("durationMs", String(Math.round(durationMs)));
    }
    return request("POST", `/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/audio`, {
      body: form,
      ifMatch: revision,
      idempotencyScope: "upload-turn-audio",
    });
  },
  turn(sessionId: string, turnId: string, options?: { expectedPrincipal: string; signal?: AbortSignal }): Promise<TurnDetail> {
    return request("GET", `/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}`, options);
  },
  confirmTurn(sessionId: string, turnId: string, revision: number, input: TurnConfirmRequest, textPlanId?: string): Promise<TurnAccepted> {
    return request("PUT", `/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/confirm`, {
      body: input,
      ifMatch: revision,
      textPlanId,
      idempotencyScope: "confirm-turn",
    });
  },
  discardTurn(sessionId: string, turnId: string, revision: number): Promise<void> {
    return request("POST", `/sessions/${encodeURIComponent(sessionId)}/turns/${encodeURIComponent(turnId)}/discard`, {
      ifMatch: revision,
      idempotencyScope: "discard-turn",
    });
  },
  previewVoice(sessionId: string, wav: Blob, signal?: AbortSignal): Promise<{ text: string }> {
    return request("POST", `/sessions/${encodeURIComponent(sessionId)}/voice-preview`, { previewWav: wav, signal });
  },
  async synthesizeSessionTts(
    sessionId: string,
    input: TtsSynthesizeRequest,
    options: { signal?: AbortSignal } = {},
  ): Promise<{ audio: Blob; provider: string | null }> {
    const res = await rawRequest("POST", `/sessions/${encodeURIComponent(sessionId)}/tts`, {
      body: input,
      signal: options.signal,
    });
    if (!res.ok) await throwFromResponse(res);
    if (typeof res.blob !== "function") {
      throw new ApiError(500, "INTERNAL_ERROR", "音频响应解析不可用。", "tts-blob-missing", false);
    }
    const audio = await res.blob();
    return { audio, provider: res.header("X-TTS-Provider") };
  },

  /* submit / retry / abandon */
  submit(sessionId: string, revision: number, textPlanId?: string): Promise<SubmitAccepted> {
    return request("POST", `/sessions/${encodeURIComponent(sessionId)}/submit`, { ifMatch: revision, textPlanId, idempotencyScope: "submit" });
  },
  retryScore(sessionId: string, revision: number): Promise<SubmitAccepted> {
    return request("POST", `/sessions/${encodeURIComponent(sessionId)}/retry-score`, { ifMatch: revision, idempotencyScope: "retry-score" });
  },
  abandon(sessionId: string, revision: number): Promise<void> {
    return request("POST", `/sessions/${encodeURIComponent(sessionId)}/abandon`, { ifMatch: revision, idempotencyScope: "abandon" });
  },

  careerFollowup(
    input: components["schemas"]["CareerFollowupRequest"], signal: AbortSignal, expectedPrincipal: string,
  ): Promise<components["schemas"]["CareerFollowupResult"]> {
    requireLocalModelBackend();
    const { planId, requirement, experience, answers, confirmCost } = input;
    if (confirmCost !== true) {
      throw new ApiError(422, "VALIDATION_FAILED", "请先确认本轮发送内容和用量。", "followup-confirm", false);
    }
    return request("POST", "/me/career-followup", {
      body: { planId, requirement, experience, answers: [...answers], confirmCost },
      idempotencyScope: "career-followup", expectedPrincipal, signal,
    });
  },

  listPracticeNotes(expectedPrincipal: string, signal?: AbortSignal): Promise<components["schemas"]["PracticeNoteList"]> {
    requireLocalModelBackend();
    return request("GET", "/me/practice-notes", { expectedPrincipal, signal });
  },
  savePracticeNote(input: components["schemas"]["PracticeNoteInput"], expectedPrincipal: string, signal?: AbortSignal): Promise<void> {
    requireLocalModelBackend();
    const { sessionId, utteranceId, criterionCode, draft, planned, expectedUpdatedAt } = input;
    return request("PUT", "/me/practice-notes", {
      body: { sessionId, utteranceId, criterionCode, draft, planned, expectedUpdatedAt }, idempotencyScope: "practice-note", expectedPrincipal, signal,
    });
  },

  /* reports */
  report(sessionId: string, options?: { expectedPrincipal: string; signal?: AbortSignal }): Promise<Report> {
    return request("GET", `/sessions/${encodeURIComponent(sessionId)}/report`, options);
  },
  rewritePlan(sessionId: string, signal?: AbortSignal): Promise<components["schemas"]["RewritePlan"]> {
    requireLocalModelBackend();
    return request("GET", `/sessions/${encodeURIComponent(sessionId)}/report/rewrite-review`, { signal });
  },
  reviewRewrite(
    sessionId: string, input: components["schemas"]["RewriteReviewRequest"], signal?: AbortSignal,
  ): Promise<components["schemas"]["RewriteReviewResult"]> {
    requireLocalModelBackend();
    const { planId, utteranceId, criterionCode, draft, confirmCost } = input;
    if (confirmCost !== true) {
      throw new ApiError(422, "VALIDATION_FAILED", "请先确认复评用量和费用。", "rewrite-confirm-cost", false);
    }
    if (countCodePoints(draft) > ANSWER_CODE_POINT_LIMIT) {
      throw new ApiError(422, "TEXT_TOO_LONG", "请先精简新稿后再复评。", "rewrite-length", false);
    }
    return request("POST", `/sessions/${encodeURIComponent(sessionId)}/report/rewrite-review`, {
      body: { planId, utteranceId, criterionCode, draft, confirmCost },
      idempotencyScope: "rewrite-review", signal,
    });
  },
  reportExport(sessionId: string): Promise<ReportExport> {
    return request("GET", `/sessions/${encodeURIComponent(sessionId)}/report/export`);
  },
  exportResearchReceipt(
    sessionId: string,
    query?: {
      studyPseudonym?: string;
      studyArm?: StudyArm;
      timepoint?: StudyTimepoint;
      formId?: StudyFormId;
    },
  ): Promise<ResearchReceipt> {
    return request("GET", `/sessions/${encodeURIComponent(sessionId)}/research-receipt`, query ? { query } : {});
  },
  exportResearchReceiptFile(
    sessionId: string,
    query?: {
      studyPseudonym?: string;
      studyArm?: StudyArm;
      timepoint?: StudyTimepoint;
      formId?: StudyFormId;
    },
  ): Promise<{ receipt: ResearchReceipt; rawText: string }> {
    return requestRawText<ResearchReceipt>(
      "GET",
      `/sessions/${encodeURIComponent(sessionId)}/research-receipt`,
      query ? { query } : {},
    ).then(({ data, rawText }) => ({ receipt: data, rawText }));
  },
  exportResearchReceiptsBatch(input: ResearchReceiptBatchRequest): Promise<ResearchReceipt> {
    return request("POST", "/research-receipts", {
      body: input,
      idempotencyScope: "export-research-receipts",
    });
  },
  exportResearchReceiptsBatchFile(
    input: ResearchReceiptBatchRequest,
  ): Promise<{ receipt: ResearchReceipt; rawText: string }> {
    return requestRawText<ResearchReceipt>("POST", "/research-receipts", {
      body: input,
      idempotencyScope: "export-research-receipts",
    }).then(({ data, rawText }) => ({ receipt: data, rawText }));
  },

  /* growth */
  async progress(sessionId?: string): Promise<ProgressResponse> {
    const first = await request<ProgressResponse>("GET", "/me/progress", {
      query: sessionId ? { sessionId, reportOnly: "true" } : {},
    });
    if (sessionId || !first.nextCursor) return first;
    const seen = new Set<string>();
    const series = [...first.series];
    let cursor: string | null | undefined = first.nextCursor;
    while (cursor) {
      if (seen.has(cursor)) throw new Error("成长记录分页游标重复，请刷新重试。");
      seen.add(cursor);
      const page: ProgressResponse = await request("GET", "/me/progress", { query: { cursor } });
      series.push(...page.series);
      cursor = page.nextCursor;
    }
    return { ...first, series, nextCursor: null };
  },
};

async function readJsonOrThrow<T>(res: MinimalResponse): Promise<T> {
  if (!res.ok) await throwFromResponse(res);
  return (await res.json()) as T;
}
