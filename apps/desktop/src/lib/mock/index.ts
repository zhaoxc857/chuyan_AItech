/**
 * Mock 调度器：把 mockRequest 路由到 handlers，并模拟 Worker 的异步推进
 * （轮次完成、评分完成）。定时器以持久化的 readyAt 为准，刷新页面后重新武装，
 * 因此「刷新恢复当前阶段」与真实后端一样以服务端状态为准。
 */
import { MockHttpError, handleMockRequest, type MockRequest } from "./handlers";
import { completeAsrTurn, completeTurn, finishScore, getState, saveState, speedFactor } from "./db";

export class MockResponse {
  readonly ok: boolean;
  constructor(
    readonly status: number,
    readonly body: unknown = null,
    readonly headers: Record<string, string> = {},
  ) {
    this.ok = status >= 200 && status < 300;
  }

  json(): Promise<unknown> {
    return Promise.resolve(this.body);
  }

  text(): Promise<string> {
    if (this.body instanceof Blob) return this.body.text();
    return Promise.resolve(typeof this.body === "string" ? this.body : JSON.stringify(this.body ?? null));
  }

  blob(): Promise<Blob> {
    if (this.body instanceof Blob) return Promise.resolve(this.body);
    if (this.body instanceof Uint8Array) {
      const copy = new Uint8Array(this.body.byteLength);
      copy.set(this.body);
      return Promise.resolve(
        new Blob([copy], { type: this.header("Content-Type") ?? "application/octet-stream" }),
      );
    }
    return Promise.resolve(
      new Blob([typeof this.body === "string" ? this.body : JSON.stringify(this.body ?? null)], {
        type: this.header("Content-Type") ?? "application/json",
      }),
    );
  }

  header(name: string): string | null {
    return this.headers[name] ?? this.headers[name.toLowerCase()] ?? null;
  }
}

/* ---------------- Worker 定时器 ---------------- */

const timers = new Map<string, ReturnType<typeof setTimeout>>();

function schedule(key: string, delay: number, fn: () => void): void {
  if (timers.has(key)) return;
  const timer = setTimeout(() => {
    timers.delete(key);
    fn();
    saveState();
  }, Math.max(0, delay));
  timers.set(key, timer);
}

/** 按持久化状态重新武装所有未决的 Worker 任务（幂等）。 */
export function armScheduler(): void {
  const state = getState();
  for (const session of Object.values(state.sessions)) {
    for (const turn of session.turns) {
      if (turn.state === "ASR_PENDING" && turn.asrReadyAt !== null && turn.asrReadyAt !== undefined) {
        schedule(`asr:${turn.turnId}`, turn.asrReadyAt - Date.now(), () => completeAsrTurn(session.sessionId, turn.turnId));
      }
      if (turn.completeAt !== null && turn.state === "ROLE_PENDING") {
        schedule(`turn:${turn.turnId}`, turn.completeAt - Date.now(), () => completeTurn(session.sessionId, turn.turnId));
      }
    }
    if (session.state === "SUBMITTED" && session.scoreReadyAt !== null) {
      schedule(`score:${session.sessionId}`, session.scoreReadyAt - Date.now(), () => finishScore(session.sessionId));
    }
  }
}

/* ---------------- 分发 ---------------- */

const LATENCY_MS = 220;

function mockRequestId(): string {
  return `req_mock_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
}

function latency(): number {
  return Math.round(LATENCY_MS * speedFactor());
}

export async function mockRequest(req: MockRequest): Promise<MockResponse> {
  armScheduler();
  if (latency() > 0) {
    await new Promise((resolve) => setTimeout(resolve, latency()));
  }
  try {
    const result = handleMockRequest(req);
    return new MockResponse(result.status, result.body ?? null, result.headers);
  } catch (error) {
    if (error instanceof MockHttpError) {
      return new MockResponse(
        error.status,
        {
          code: error.code,
          message: error.message,
          requestId: mockRequestId(),
          retryable: error.status === 429 || error.status === 503,
          ...(error.details ? { details: error.details } : {}),
        },
        error.headers,
      );
    }
    return new MockResponse(500, {
      code: "INTERNAL_ERROR",
      message: "服务暂时出错，请稍后重试。",
      requestId: mockRequestId(),
      retryable: true,
    });
  }
}
