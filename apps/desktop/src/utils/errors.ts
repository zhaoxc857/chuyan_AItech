import type { ErrorCode } from '@/types/models'

/**
 * 错误码 → 用户可执行提示。统一错误体 {code,message,requestId,retryable}，
 * 页面展示服务端 message 为主，这里补充「下一步做什么」，不透传供应商错误。
 * 错误码清单与 contracts/enums.json ErrorCode 对齐（t14 已移除邀请码相关项）。
 */
const GUIDANCE: Partial<Record<ErrorCode, string>> = {
  UNAUTHENTICATED: '请重新登录，或使用访客会话继续。',
  CSRF_TOKEN_INVALID: '页面已打开较久，请刷新后重试。',
  FORBIDDEN: '当前账号没有该操作的权限。',
  RESOURCE_NOT_FOUND: '该资源可能已被删除，或不属于当前账号。',
  CONSENT_REQUIRED: '请先完成所需的授权同意；文字通道需「训练告知」与「文本外发」，使用外部语音识别时另需「语音识别外发」。',
  VALIDATION_FAILED: '请检查输入内容后重试。',
  TEXT_TOO_LONG: '请把作答压缩到 1,500 码点以内，可分多轮表达。',
  AUDIO_TOO_LARGE: '请缩短录音，或改用文字作答。',
  AUDIO_TOO_LONG: '录音超过 120 秒上限，请缩短后重录，或改用文字作答。',
  AUDIO_FORMAT_UNSUPPORTED: '当前浏览器录音格式不受支持，请改用文字作答。',
  UNSUPPORTED_MEDIA_TYPE: '提交的格式不受支持，请改用文字作答。',
  IDEMPOTENCY_KEY_REQUIRED: '请重试；系统会为每次提交自动生成唯一键。',
  IDEMPOTENCY_CONFLICT: '同一提交键已用于不同内容，请勿重复提交，刷新页面查看最新状态。',
  IF_MATCH_REQUIRED: '请刷新页面获取最新状态后重试。',
  STALE_REVISION: '会话已被其他操作更新，正在为你刷新最新状态。',
  RELEASE_CHANGED: '该任务的发布版本已更换或下架，请返回目录重新选择。',
  SCENARIO_UNAVAILABLE: '该任务当前不可用，请返回目录查看其他任务。',
  SESSION_NOT_OPEN: '会话已不在开放状态，刷新后可查看最新进度。',
  TURN_PENDING: '当前轮次尚未结束，请等待本轮完成后再试。',
  TURN_NOT_CONFIRMABLE: '该轮次已不能确认，请刷新查看最新状态。',
  TURN_NOT_DISCARDABLE: '该轮次已不能放弃，请刷新查看最新状态。',
  SUBMIT_NOT_ALLOWED: '当前状态不允许提交，请刷新查看最新进度。',
  SCORE_RETRY_TOO_SOON: '评分重试过于频繁，请稍后再试。',
  REPORT_NOT_READY: '报告仍在生成中，稍后自动刷新。',
  REPORT_NOT_EXPORTABLE: '报告当前不可导出，请稍后重试。',
  HANDLE_TAKEN: '该账号名已被使用，请换一个。',
  INVALID_CREDENTIALS: '账号名或口令不正确。',
  RATE_LIMITED: '操作过于频繁，请稍后再试。',
  PROVIDER_UNAVAILABLE: '评分服务暂不可用，你的作答已保留，可稍后重试。',
  TTS_TEXT_UNAVAILABLE: '当前仅支持朗读已完成的角色台词，请等待角色回复后再试。',
  TTS_UNAVAILABLE: '本地语音合成暂不可用，角色台词文字仍可正常阅读。',
  INTERNAL_ERROR: '服务暂时出错，你的作答已保留，请稍后重试。',
}

export function errorGuidance(code: ErrorCode | undefined): string {
  if (code && GUIDANCE[code]) return GUIDANCE[code] as string
  return '请稍后重试；若持续失败，请保留页面信息联系平台管理员。'
}

/** 不可比原因 → 中文说明（contracts/enums.json IncomparableReason）。 */
const INCOMPARABLE: Record<string, string> = {
  different_task_version: '任务版本不同，口径可能已变化',
  different_rubric_version: '评分量表版本不同',
  different_scorer_policy: '评分策略版本不同',
  different_provider_profile: '供应商配置不同',
  different_language: '施测语言不同',
  different_input_contract: '输入协定不同（文字/语音）',
  script_fallback_affected: '触发过脚本降级，影响了测量口径',
  insufficient_points: '有效数据点不足（最少两点才画线）',
  quality_not_complete: '报告质量不是 complete，不进趋势',
}

export function incomparableReasonText(reason: string): string {
  return INCOMPARABLE[reason] ?? reason
}

/** 轮次失败码 → 中文说明（contracts/enums.json TurnFailureCode）。 */
const TURN_FAILURE: Record<string, string> = {
  ASR_TIMEOUT: '转写超时',
  ASR_UNRECOGNIZED: '未能识别语音内容',
  AUDIO_TOO_LARGE: '录音超过大小上限',
  AUDIO_TOO_LONG: '录音超过时长上限',
  AUDIO_FORMAT_UNSUPPORTED: '录音格式不受支持',
  PROVIDER_TIMEOUT: '扮演服务超时',
  PROVIDER_INVALID_OUTPUT: '扮演服务返回了不合规内容',
  PROVIDER_SUSPECTED_LEAK: '扮演服务疑似越权输出',
}

export function turnFailureText(code: string): string {
  return TURN_FAILURE[code] ?? code
}

/** 弃权原因 → 中文说明（contracts/enums.json NotObservedReason）。 */
const NOT_OBSERVED: Record<string, string> = {
  no_opportunity: '本次练习没有出现考察该指标的机会',
  no_valid_evidence: '未找到足够的作答证据',
  rater_disagreement: '评分分歧，暂不定级',
  not_applicable: '该任务未配置此指标',
  modality_unavailable: '所需输入方式本次不可用',
}

export function notObservedReasonText(reason: string | undefined): string {
  return reason && Object.hasOwn(NOT_OBSERVED, reason) ? NOT_OBSERVED[reason] : '未观察到'
}

/** 旧回执的备注有时直接引用内部题号，界面已单独列明未定级原因。 */
export function reportNote(note: string | undefined): string | undefined {
  return note && !/\bprobe\.[a-z0-9_.-]+/i.test(note) ? note : undefined
}
