/**
 * 契约常量（与 contracts/openapi/v1.json、contracts/enums.json 对齐）：
 * 前端与 mock 共用，避免页面直接依赖 mock 模块。
 */

/** 文字作答上限：1,500 Unicode 码点（TurnCreateTextRequest.text maxLength） */
export const TEXT_MAX_CODEPOINTS = 1500

/** 当前告知版本（MeResponse.retention.noticeVersion） */
export const NOTICE_VERSION = '1.0.0'

/** 录音上限（P0 占位说明用）：8 MiB / 解码后 120 秒 */
export const AUDIO_MAX_BYTES = 8 * 1024 * 1024
export const AUDIO_MAX_SECONDS = 120

/** 轮询约定：1–2 秒起步，慢任务退避到 5 秒（docs/domain-and-api.md §4） */
export const POLL_INITIAL_MS = 1500
export const POLL_MAX_MS = 5000

/** 码点计数器「接近上限」阈值比例（design.md §4.4：≥90% 变色 + 文字双通道） */
export const COUNTER_NEAR_RATIO = 0.9
