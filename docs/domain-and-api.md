# 02｜领域模型与接口契约

**状态：** V0.1 设计契约，不是已实现 API。接口名、数据约束与状态转换作为首次联调基线；实施时由同一份 OpenAPI 生成前端类型，使用合成样例做契约测试。范围和架构决策见[总体架构](architecture.md)，评分规则见[任务与评分](ai-and-scoring.md)。

## 1. 业务不变量

1. **先发布、后进入、入场锁版本。** 会话创建时锁定任务、角色、量表、提示、扮演/评审模型和语音适配配置的发布清单 `releaseId`。线上下架只禁止新会话，已建立的会话仍使用旧快照；紧急撤停可中止旧会话，不能静默换模型或覆盖历史。
2. **所有数据对象以服务端主体归属。** 客户端不传可决定权限的 `ownerId` 或角色。写前校验会话/同意/对象归属以及当前状态；任务结束后一律不改已确认原文，只能另建练习或删除。
3. **单轮串行；慢调用不跨数据库事务。** 每会话至多一个未决轮次。有未决轮次不得提交；只能等待结果、在可处理的状态修正或放弃该轮。每次有意义的状态变更递增 `revision`。
4. **提交后评审唯一。** 提交快照与评分入队同事务；快照只含已完成轮次与对应可见问题。重试继续同一快照，不增加报告份数。供应商输出、问题草稿、内部日志不进入公开报告。
5. **缺失不是 0 或低分。** 得不到有效证据，生成有限诊断或「证据不足」报告；供应商不可用而无法完成评审，是操作失败，不能拿默认分冒充诊断。

## 2. 状态与交互

### 会话状态

```mermaid
stateDiagram-v2
    [*] --> OPEN: 创建并展示固定开场
    OPEN --> SUBMITTED: 提交已完成轮次并封存
    OPEN --> ABANDONED: 放弃或超过有效期
    SUBMITTED --> REPORT_READY: 评审并通过规则校验
    SUBMITTED --> SCORE_FAILED: 评审作业耗尽技术重试
    SCORE_FAILED --> SUBMITTED: 授权重试同一快照
    OPEN --> DELETING: 删除
    SUBMITTED --> DELETING: 删除
    REPORT_READY --> DELETING: 删除
    SCORE_FAILED --> DELETING: 删除
    ABANDONED --> DELETING: 删除或到期清除
    DELETING --> [*]: 主数据已清除
```

`REPORT_READY` 可携带 `quality=complete | partial | insufficient`，分别表示该任务全部预定维度有效、仅部分有效、没有可报告的维度；只有 `complete` 可提供任务综合分，还需通过可比性判断才允许进入趋势。`ABANDONED` 不生成报告。创建会话时展示目标和固定开场；目标练习 5–10 分钟，建议单会话开放最长 60 分钟（含等待和休息，试点后调整）。计时到期不替用户自动提交。

普通练习的角色可在明确提醒后，因再次受到人身攻击结束谈话。服务端在同一事务中写入最后一轮回复、封存已完成作答并进入 `SUBMITTED`。会话详情、复盘和导出包含可选的 `conversationEnd`，其中 `reason` 为 `repeated_hostility`，`turn` 是结束轮的实际序号，`message` 是角色已保存的原话。此时没有 `nextQuestion`，前端不再发送新作答或重复提交。旧记录不按新规则重判，受控施测沿用原流程。

### 轮次状态与降级

| 状态 | 进入条件 | 下一步 / 可恢复操作 |
| --- | --- | --- |
| `ASR_PENDING` | 录音授权有效，媒体通过大小和格式前置检查，音频与作业已登记 | 校验媒体内容/时长、转写，成功进 `TRANSCRIPT_REVIEW`；超限、不可识别或重试耗尽进 `FAILED` |
| `TRANSCRIPT_REVIEW` | 返回转写草稿；此时不交给扮演或评审 | 学生编辑确认进入 `ROLE_PENDING`；或放弃为 `DISCARDED`，再按文字输入；允许粘贴文字重作并标明来源 |
| `ROLE_PENDING` | 直接文字输入已校验，或转写经确认 | 校验本轮模型输出；在合法阶段接受呈现，或改用预审固定追问，进 `COMPLETE`，并标记 `roleMode=script_fallback` |
| `FAILED` | ASR 等技术失败，没有确认作答 | 在原轮补纯文本 → `ROLE_PENDING`，或 `DISCARDED`；音频重录为放弃后创建新轮；不得把缺失转写当作低能力 |
| `COMPLETE` / `DISCARDED` | 终态 | 只有 `COMPLETE` 所含规范化学生作答可进入提交快照；`DISCARDED` 释放轮次约束并触发暂存清除 |

默认每任务 ≤8 个已完成作答轮次，脚本可设更小上限。阶段结束后保留提交按钮，不再接受新轮；提前提交至少需要 1 个已完成作答，报告明确标注覆盖不足。会话页面用服务端返回的 `allowedActions` 控制按钮，不从本地计数猜测授予权限。

```mermaid
sequenceDiagram
    actor Student as 学生
    participant Web as 浏览器
    participant API as API
    participant DB as PostgreSQL
    participant W as Worker
    participant AI as 已批准供应商
    Student->>Web: 选择任务并作答
    Web->>API: 创建轮次（文字或录音）
    API->>DB: 保存轮次与入队（单事务）
    API-->>Web: 202 + 轮次 ID
    opt 语音轮次
        W->>DB: 认领转写作业
        W->>AI: 送授权音频转写
        W->>DB: 写入草稿，触发音频清除
        Web->>API: 轮询并确认或修订文字
        API->>DB: 保存确认作答与扮演作业
    end
    W->>AI: 用固定阶段上下文请求扮演
    W->>DB: 校验通过或固定脚本，提交轮次结果
    Web->>API: 查看下一句或提交结束
    API->>DB: 封存快照与评分入队
    W->>AI: 独立评审冻结作答
    W->>DB: 验证引用，规则聚合，原子发布报告
    Web->>API: 读取并展示个人报告
```

## 3. 数据布局（PostgreSQL）

ID 对外用 UUID；时间用 UTC `timestamptz`，展示按客户端时区。可查询、连接、权限和状态用关系列；不可变角色/脚本、审定配置和少量非结构化字段用 `jsonb` 并经版本化 Schema 校验。图表不另复制整份作答；从报告和能力项建立查询。

| 表 / 聚合 | 核心字段及约束 | 关键索引或一致性 |
| --- | --- | --- |
| `principals`, `accounts`, `login_sessions` | 主体类型 `account/guest`；账号 `handle_norm` + Argon2id 口令哈希；会话令牌只存哈希和有效期 | `UNIQUE(accounts.handle_norm)`；临时主体与账户共享授权逻辑，不以 ID 代替凭证 |
| `consent_events`, `privacy_requests` | 同意事项/告知版本、授予或撤回时间、主体键；删除请求有最少状态和处理时限 | 最新授权按 `(principal_id, purpose, event_seq)` 查；审计不能用来恢复用户内容 |
| `scenarios`, `role_versions`, `scenario_versions`, `rubric_versions`, `prompt_versions`, `releases` | 稳定业务键 + 递增版本；审校清单含配置、脚本与权重；活动发布指针与内容分开 | `UNIQUE(stable_key, version)`；只允许发布审查通过的不可变清单；保存内容摘要和依赖 ID |
| `training_sessions` | `id, principal_id, release_id, phase_code, state, revision, created_at, expires_at`；引用固定开场；按过程记录模态、降级 | `(principal_id, created_at, id)` 支持游标历史；创建重试同一键只产生一个会话 |
| `turns`, `utterances`, `audio_staging` | `turns(session_id, ordinal, state, modality, role_mode)`；`utterances` 分 `student/role`、规范化原文与元数据；`audio_staging` 只存随机存储键、检测格式、时长、TTL | `UNIQUE(session_id, ordinal)`；对未决轮次做部分唯一索引；语音草稿与 `student confirmed` 物理/逻辑分开，后者不可覆盖 |
| `assessment_snapshots`, `assessment_samples` | 作答有序 ID/内容摘要、发行版与确切配置；原评分样本含候选分、引用、校验结论和真实模型标识，按留存和用途受限 | `UNIQUE(snapshot.session_id)`；每个采样槽位唯一；申诉/后续重评不得默默改原样本 |
| `reports`, `criterion_results`, `evidence_spans` | 报告状态、质量、任务综合分或 `NULL`、可比键；指标等级/弃权原因；证据指向 `utterance_id`、句段 ID、首尾码点及文本摘要 | `UNIQUE(report.snapshot_id)`；所有证据须从该快照内已确认学生作答取得；所有权策略覆盖证据 API |
| `jobs`, `idempotency_records`, `audit_events` | 作业类型/对象键/代次、执行时限、租约与令牌、下次重试时间、错误分类；幂等键保存摘要和资源回执；审计仅记事件和主体/资源类型等元数据 | `UNIQUE(job_type, logical_key, generation)`，同类型/对象最多一个活跃作业；`(state, run_after)` 支持认领；幂等键按主体、HTTP 方法、规范路径隔离 |
| `study_enrollments`, `study_slots`, `export_batches` | 研究假名 ID、协议/同意版本、测量时间点和可授权快照；导出批次审批、撤回/吊销与摘要 | 研究范围受独立授权；主分析取数走受控导出，不跨角色 JOIN 返回业务身份；招募实名映射留在单独的受控研究位置 |

关系主轴：`principal 1→N training_session → 1 release`；`training_session 1→N turn → N utterance`；`session 1→0..1 snapshot 1→0..1 report`；`report 1→N criterion_result 1→N evidence_span → 1 confirmed_utterance`。发布版本之间通过清单引用，不复制真实练习数据到内容仓库或种子数据。删除可能清除共享的历史引用时，以个人数据清除优先。

### 队列与并发约定

- API 入队与相关业务数据写入同事务；`FOR UPDATE SKIP LOCKED` 小事务认领到期作业，提交后才执行 I/O。认领设置随机 `leaseToken`、`leaseUntil`、执行次数；长操作定期续租，执行时间有上限，不长期持锁。
- Worker 完成时在短事务核验租约令牌、目标状态与快照，同步持久化结果/下一作业。租约过期、对象已删除或旧代次的结果不得写回。异常回收带退避、抖动和最大次数；永久输入错误直接终止。用户重试 `SCORE_FAILED` 可新建一代作业，但沿用原快照及已持久化有效的采样槽位。
- 队列保证**至少一次执行**，依靠唯一键和状态检查使内部业务效果幂等；外部供应商可能已经计费但未返回。支持对方幂等键时传递稳定请求键；否则记未知结果并受配额限制，不宣称外部恰好调用一次。研究冻结时不得在失败后改用其他评分配置来补分。
- 媒体卷与 DB 不是单事务。服务端写隔离临时文件并验证元数据后登记，失败清理；后台按 TTL 回收未登记孤儿和处理后文件。读取只因当前合法作业，不允许路径、URL 或文件名由用户决定。删除撤销租约可阻止晚到结果发布，但不能声称撤回已交给供应商的字节。

## 4. HTTP 契约骨架

公共前缀 `/api/v1`；普通请求 JSON，录音轮次 `multipart/form-data`（`audio` + 文字元数据，不支持任意附件）。成功体包含资源 `id`/`state`/`revision`（适用时）与可取状态 URL；错误统一为 `{ "code": "TURN_PENDING", "message": "当前轮次尚未结束", "requestId": "…", "retryable": false }`。API 不透传供应商错误、内部堆栈、录音路径和内部评分字段。

| 方法与路径 | 成功 / 权限 / 状态 |
| --- | --- |
| `GET /auth/csrf`; `POST /auth/register`, `/auth/login`, `/auth/guest`, `/auth/logout` | 初始化 CSRF；注册以不含个人信息的自选账号名/口令，设置应用会话；登录/访客建立独立会话；注销撤销令牌。首次试点不要求邮箱、真实姓名、学号；如需求变更重新审查 |
| `GET /me`; `PUT /me/consents/{purpose}`; `DELETE /me` | 自己的身份用途、带告知版本的单项授权/撤回、账号级异步删除并撤销令牌（`202`）；拒绝研究不阻碍练习，拒绝语音保留文字，拒绝文本外发不得静默调用模型，可限为本地固定脚本演示 |
| `GET /scenarios`; `GET /scenarios/{id}` | 已发布目录/详情，默认每页 20 题，客户端跟随 `nextCursor`。列表中日常题按发布量规返回 `boundCriterionCodes`，保留卷不返回该字段。仅提供公开内容及发布编号 |
| `GET /me/practice-notes`、`PUT /me/practice-notes` | 仅本人普通练习，目标与草稿可分别保存和清除。保存后 30 天到期，写入须核对账号和 `expectedUpdatedAt`。跨题仅展示目标设立之后另一场的同指标已核验原话 |
| `POST /me/career-followup` | 自愿开启的岗位演练。逐轮核对 `careerFollowupPlanId`、本人账号和外发同意，仅发送选中的岗位要求、脱敏经历及已确认的前轮回答，独立于标准评分 |
| `POST /sessions` | `201`；`scenarioId, releaseId`；正式评分练习要求训练告知与文本外发同意有效；拒绝外发仅可使用隔离的固定脚本演示，不发布能力分。Worker 每次外发前重新检查对应同意；锁定发布版本；版本已换或下架返回 `409 RELEASE_CHANGED` |
| `GET /sessions`; `GET /sessions/{id}` | 列表 `cursor/limit`，按时间与 ID 固定排序；详情含公开阶段、最近轮次、开场和 `allowedActions`。仅所有者；访客只见短期会话，无跨设备历史 |
| `POST /sessions/{id}/turns` | `202`；文字 `modality=text, text`；音频 `modality=voice, audio`；要求 `OPEN`、无未决轮、有对应同意；字数 ≤1,500 Unicode 码点，录音 ≤8 MiB、解码后 ≤120 秒（建议默认值） |
| `GET /sessions/{id}/turns/{turnId}` | `200`；轮次进展、ASR 草稿（本人且仍可确认）、当轮公开消息或类型化失败；不会返回外部模型原始对象 |
| `PUT /sessions/{id}/turns/{turnId}/confirm` | `202`；`text, source=corrected_asr | typed_recovery`；确认有效转写或文字恢复；此处固化唯一的学生作答。编辑只改变待确认作答，不覆盖已经确认的轮次 |
| `POST /sessions/{id}/turns/{turnId}/discard` | `204`；确认前的 `TRANSCRIPT_REVIEW` / `FAILED` 可放弃；等待中的语音可选择放弃整个练习或待该轮状态可操作，不开始并行轮次 |
| `POST /sessions/{id}/submit`; `POST /sessions/{id}/retry-score`; `POST /sessions/{id}/abandon` | 提交/评分失败重试 `202`；放弃开放会话 `204`。提交后 GET 状态与报告；重试保留快照并限制频率，不强迫学生重新作答 |
| `GET /sessions/{id}/report`; `GET /sessions/{id}/report/export` | 报告就绪 `200`；未就绪 `409 REPORT_NOT_READY`，用会话状态决定后续操作。导出本人的脱敏副本，不带系统内部标识和被其他方授权的数据；注明仅培训用途 |
| `GET /sessions/{id}/report/rewrite-review` | 本机正式账号预览当次单项复评的模型、服务来源和确认标识。仅限已发布的普通练习。需当前训练告知和文本外发授权。 |
| `POST /sessions/{id}/report/rewrite-review` | 核对 CSRF、确认标识、费用确认、本轮原文和改写目标，单次返回不计分反馈。受理后仅存摘要和空回执，同键重放返回 `409`，并发重复确认返回 `429`，授权或配置变更时停止处理。 |
| `GET /me/progress`; `DELETE /sessions/{id}` | 返回可比序列、不可比理由及专项推荐；删除异步 `202`，立即从普通 API 隐藏并取消未发布作业；不保证用户已下载的文件能被远程追回 |

约定：

- 所有创建、提交、重试、确认与删除等会改变资源的请求（包括登记同意）采用 `Idempotency-Key`。在主体认证和权限检查后，按方法/规范路径比对请求摘要（规范化 JSON/音频摘要）；同键同内容在建议 24 小时内返回原资源回执，同键不同内容 `409 IDEMPOTENCY_CONFLICT`，不再执行。认证引导端点单独限流，注册靠账号名唯一约束。
- 对已有训练资源的写请求携带基于会话 `revision` 的 `If-Match`；同键重放优先于检查旧版本（不得绕过撤销授权），新请求版本不符 `412 STALE_REVISION`、缺头 `428`，最新状态不允许动作 `409`。客户端先 GET 再决定是否下一轮，不无条件盲重试。关键防重复还有 DB 状态/唯一性，不只依赖 24 小时缓存。
- `401` 未登录、`403` 无相应用途/授权、`404` 无该资源或非所有者（不暴露对象存在）、`413` 超大小、`415` 不支持格式、`422` 输入错误、`429` 限流、`503` 暂不可用。浏览器轮询 1–2 秒起步并在慢任务退避到 5 秒，`Retry-After` 优先，隐藏标签页暂停；终态即停止。不把短时断网当提交失败。
- 采用同源 HTTPS 和 `HttpOnly / Secure / SameSite=Lax` 的不透明会话 cookie；服务端哈希令牌、登录时轮换、注销/删除即撤销；建议账户绝对 7 天、空闲 24 小时，访客 24 小时。写操作要求同源 `Origin` 与绑定临时浏览器会话或登录会话的 CSRF token；不开放任意 CORS。限登录、录音、模型次数及并发，错误不泄露账号是否已注册。

合成回执示例（`POST /sessions/{id}/submit`，HTTP `202`）：

```json
{
  "sessionId": "d3779f2d-9388-4d00-a874-aa419578ea0a",
  "state": "SUBMITTED",
  "revision": 7,
  "statusUrl": "/api/v1/sessions/d3779f2d-9388-4d00-a874-aa419578ea0a"
}
```

## 5. 数据保护、留存与删除

| 资产 | 使用与访问 | 建议默认留存（校方确认后生效） |
| --- | --- | --- |
| 身份 / 会话 / 同意 | 身份较少化，不收真实姓名、学号及联系方式作为默认字段；权限与同意事件只留必要字段 | 账户有效期内；会话按独立 TTL；必要法定/伦理证明另行审批，不保留完整练习来证明同意 |
| 录音及转写草稿 | 用户点击录音并单独授权外发；私有加密卷不备份；上传按实测 MIME/魔数、受约束解码、大小/时长、并发校验，禁网络解码；转写草稿短期可更改 | 转写及声学观察完成即排队清除原音，失败也回收，最迟 24 小时；草稿在确认/放弃后清除，超时最多 24 小时 |
| 已确认作答、诊断、评分样本 | 服务端提示勿输入真实敏感信息；规范化并尽可能脱敏后才外发，复杂身份信息不能保证自动移除。页面禁止可执行 HTML，私有 API `Cache-Control: no-store` | 账户档案默认 180 天（按会话创建，提前告知）；访客最多 24 小时，仅显式下载到本地，不默认写浏览器持久存储；供应商条款未批准时不接真实数据 |
| 审计、监测、备份 | TLS、磁盘与备份加密；日志不含对话、录音、凭证、原供应商错误体。运维权限与内容/研究分离 | 基础元数据建议 30 天；备份建议滚动 7 天、不含音频，恢复先回放删除水位再开放访问；校方额外要求须更新告知 |
| 研究导出 | 独立同意与最小数据集、审批、独立研究 ID、隔离实名映射；外发片段加密且人工复核，公开只发布获准汇总 | 按研究方案设截止日及销毁责任；同意撤回后停止新导出并处理仍可识别的既有副本，已不可逆匿名统计不承诺反向删除 |

删除流程：隐藏对象并拒绝所有后续读取 → 标记 `DELETING`、取消/吊销作业租约 → 清理 DB 内容、研究侧可识别派生和暂存卷 → 记录最小清除回执。活跃存储清除目标 ≤24 小时，备份随保留期轮转；将相关撤回/删除标记登记在受保护的恢复清单，恢复时先应用再打开用户流量。用户撤回训练/外发授权，停止后续相应处理，允许读取/删除自己的既有记录；供应商已接收数据按审批合同和删除通道处理。所有阈值都是拟定方案，不把化名数据宣称为匿名数据。
