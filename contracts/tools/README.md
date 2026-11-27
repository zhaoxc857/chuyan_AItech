# contracts/tools/ — 契约自检工具与冻结规则

本目录放契约的**可执行**部分：端点清单、校验器、digest 计算助手。契约本身在
`contracts/openapi/`、`contracts/schemas/`、`contracts/enums.json`，golden fixtures 在
`contracts/fixtures/`；总说明见 [contracts/README.md](../README.md)。

## 工具

| 文件 | 作用 | 用法 |
| --- | --- | --- |
| `expected-endpoints.json` | `docs/domain-and-api.md` §4 的端点清单（24 条，含成功状态码），供覆盖判定 | 被校验器读取，不单独运行 |
| `validate_contracts.py` | 契约自检：JSON 语法、Schema 校验、OpenAPI 覆盖/枚举/`$ref`、**组件口径对齐（防漂移）**、跨 fixture 业务复算 | `python contracts/tools/validate_contracts.py` |
| `pack_digest.py` | 发布包 digest 计算（JCS 等价规范化 + sha256）；只接受已组装（内联 `content`）的发布包 | `python contracts/tools/pack_digest.py <pack.json>`；加 `--write` 回写 |

退出码：`0` 全部通过；`1` 存在失败项（逐条打印路径与原因）。仅依赖 Python 标准库（3.9+）。

`validate_contracts.py` 的检查分六组：`[A]` 语法、`[B]` 枚举基线、`[C]` fixtures 对 Schema、
`[D]` OpenAPI、`[F]` OpenAPI 组件与 `schemas/` 的口径对齐 + 示例回执自校验、
`[E]` 跨 fixture 业务约束。内容侧的自检在 `content/tools/validate_content.py`
（复用本文件的 JSON Schema 引擎，不复制实现）。

## 冻结规则（v1）

1. **枚举只能追加，不能改语义。** 追加必须升 minor 版本并在 `contracts/README.md` 登记。
2. **三处同步。** 端点、错误码、状态机的任何变更都要同时改 `expected-endpoints.json` /
   `enums.json` / `openapi/v1.json`，并保持本校验器绿色。
3. **`additionalProperties: false` 是有意的。** v1 用严格冻结换取联调期早发现字段漂移；
   新增字段走 minor 版本，不在原地加。
4. **同一份回执，两侧同口径。** OpenAPI `components/schemas` 与 `schemas/*.schema.json` 描述同一
   回执时，校验语义必须逐字段相同（见 R4）：Schema 更严时 OpenAPI 不得放宽，OpenAPI 更严时也不得
   收紧。`validate_contracts.py` 的 `[F]` 组会强制比对，改动任一侧都要重跑至退出码 0。
4. **digest 必须由工具计算。** `contracts/fixtures/c01-release-pack.json` 与
   `content/c01/release.c01.json` 中当前都是实算值 `sha256:c95aeddb…`（2026-11-21 由
   `pack_digest.py` 计算）；内容一变就必须重算，`content/tools/validate_content.py` 会校验
   组装后的 digest 与清单一致，不一致即失败。早期联调曾使用文档化占位值 `deadbeef…`，现已替换为实算值。
5. **内容契约不承载评分结论。** C01 的 6 维 × 3 行为锚点、mock 供应商配置均为 PoC 基线
   （`reviewStatus` 未到 `approved`、`providerProfile.status=simulated`），不得用于结题研究主分数。

### 规则变更记录

#### R1（2026-11-21）`enums.json` 的 `schemaVersion` 按「版本标记」校验，不要求指向 `$defs`

- **背景：** `enums.json` 的根对象本身是一份 JSON Schema，`required` 里除 16 组枚举外还登记了
  `schemaVersion`。它以 `properties.schemaVersion.const` 的形式内联定义，不指向 `$defs`。
- **原规则（过严）：** 要求 `required` 中每一项都经 `properties` 以 `$ref` 指向 `$defs`，
  并在文档顶层读取 `schemaVersion` 字段。
- **新规则：** `VERSION_MARKERS = ("schemaVersion",)` 中的条目只校验
  `properties.<name>.const == "1.0.0"`，不参与枚举组链路；其余条目仍要求
  「required → properties → `$ref` → `$defs` → 非空且去重」。
- **理由：** 判定为校验器规则过严而非文件错误——enums.json 同时是「Schema」和「自描述文档」，
  顶层没有 `schemaVersion` 字段是设计使然；把版本标记和枚举组分开校验后，两种角色都成立，
  且新增枚举组仍会被强制走 `$defs`（防静默扩充）。若未来要把 `schemaVersion` 提为真正的顶层
  字段，需同步删除本例外并在本文件登记。

#### R2（2026-11-21）`criterionCandidates` 覆盖全部 11 条绑定行为，而非仅 6 条必需指标

- **背景：** `docs/ai-and-scoring.md` §1 只点名 C01 的 6 个评分点候选
  （`D1.1 / D2.2 / D3.1 / D4.2 / D5.1 / D6.2`），但量规实际绑定 11 条行为（6 必需 + 5 可选），
  多个探针的 `expects` 指向这些非必需行为（如 `probe.options.compare → D1.2`）。
- **决策：** 取「(b) 探针可覆盖非必需行为」——`criterionCandidates` 扩展为全部 11 条绑定行为，
  与 `rubric.dimensions[].behaviors[].bound == true` 完全一致；文档点名的 6 条即其中的必需子集
  （`requiredMetrics`）。
- **理由：** 探针的 `expects` 是「该提问为哪些指标提供可达机会」的声明，收敛到 6 条会丢失
  `D1.2 / D3.2 / D4.3 / D6.1 / D6.3` 的可达性信息，导致这些绑定行为永远无法被提问触及、
  只能弃权；而它们已有 1/3/5 锚点与权重，本应参与评分。校验规则（`expects ⊆ criterionCandidates`、
  `criterionCandidates ⊆ bound`）保持不变，两侧数据对齐后即通过。
- **影响面：** `contracts/fixtures/c01-release-pack.json` 与 `content/c01/scenario.c01.v3.json`
  同步更新；报告/样例的 criteria 集合本就等于这 11 条，无需改动。

#### R3（2026-11-22）`judgeRejectionReason` 增补 `quote_not_in_segment`，枚举基线升 minor 1.1.0

- **背景：** t2 交付时发现 `content/c01/samples/c01-misquote.json` 用 `evidence_not_in_snapshot`
  表达「短引与句段不匹配」，而 frozen 枚举里没有更精确的值。核查 t5 实现
  （`services/platform/src/career_sim/domain/evidence.py`）后确认：服务端校验
  `utteranceId/segmentId/quote` 时，`find_unique_quote()` 返回 `None` 一概映射到
  `QUOTE_NOT_UNIQUE`——而这个条件其实覆盖两种不同缺陷。
- **原规则（过粗）：** 证据锚定失败只有两个值——`evidence_not_in_snapshot`（utteranceId/segmentId
  解析不到）与 `quote_not_unique`（短引无法唯一匹配，含「一次都没出现」和「出现多次」两种）。
- **新规则：** 按定位结果**三分**，互不重叠且合起来覆盖全部情况：

  | 缺陷 | 原因值 | 状态 |
  | --- | --- | --- |
  | `utteranceId` 或 `segmentId` 在快照内解析不到 | `evidence_not_in_snapshot` | 既有，语义不变 |
  | 句段能解析到，但短引在该句段内出现 **0 次**（错引） | `quote_not_in_segment` | **新增** |
  | 句段能解析到，但短引在该句段内出现 **≥2 次** | `quote_not_unique` | 既有，语义不变 |

- **理由：** 只新增值、不改既有值语义（冻结规则第 1 条）。「短引根本不在句段里」与「短引在句段里
  但重复」的修法不同：前者说明模型在编造或张冠李戴，后者说明短引取得不够长——分开统计才能
  在质量监测里区分「幻觉」与「定位不精确」。`docs/ai-and-scoring.md` §3.3「匹配失败不自动模糊纠正」
  对两者都成立，故都需要独立原因值。
- **影响面：**
  - `contracts/enums.json`：`$defs.JudgeRejectionReason` 增补 `quote_not_in_segment`（置于
    `quote_not_unique` 之前，与「0 次 → ≥2 次」的顺序一致），description 补充分头规则；
    `properties.schemaVersion.const` 由 `1.0.0` 升到 `1.1.0`。
  - `contracts/openapi/v1.json`：`info.version` 同步升到 `1.1.0`（enums.json 的 description
    声明两者同步）；OpenAPI 无 `JudgeRejectionReason` 组件（评审输出不是 API DTO），故无组件改动。
  - `contracts/schemas/judge-output.schema.json`：无需改动——`RejectedCriterion.rejection.reason`
    已 `$ref` 到 `enums.json#/$defs/JudgeRejectionReason`，新增值自动生效。
  - `contracts/schemas/error-receipt.schema.json`：无需改动——它只 `$ref` `ErrorCode`，
    与评审拒收原因不同组；本次也不新增 HTTP 错误码。
  - `contracts/fixtures/judge-output-sample.json`：新增第 7 条拒收样例
    （`D2.2`，证据 `(answer-02, s1)`，短引「周五之前必须完成核心流程」在该句段内 0 次出现），
    拒收条数 6 → 7；既有 6 条结论不变。
  - `contracts/fixtures/report-receipt-sample.json`：**无需改动**——报告 criteria 来自被采信的
    评审候选，不含拒收项；`D3.2` 的 `no_opportunity` 属 `notObservedReason`，与本任务新增的
    `judgeRejectionReason` 不同组。
  - `content/c01/samples/c01-misquote.json`：`expected.rejections[0].reason` 由
    `evidence_not_in_snapshot` 改为 `quote_not_in_segment`，detail 改写为「句段能解析到但短引
    一次都没出现」。
  - 两个校验器：`validate_contracts.py` 的 `check_rejected` 增补 `quote_not_in_segment` 分支
    （句段解析不到 → 应归 `evidence_not_in_snapshot`；短引其实在句段内 → 原因存疑）；
    `validate_content.py` 的 `check_sample` 增补同义分支；`content/negative/cases.json` 新增
    `sample_rejection_reason_mismatch` 负例。
  - **digest 未变**：样例不属于发布包的 `content`（digest 只覆盖 role/scenario/rubric/prompt/
    scorerPolicy），故 `content/c01/release.c01.json` 的 digest 仍为 `sha256:c95aeddb…`，
    无需重算；`--check-fixture` 实机确认与 contracts golden 无漂移。
- **已知契约↔实现缺口（需 backend 跟进，不在本次范围）：** t5 的 `domain/evidence.py` 目前把
  `find_unique_quote() is None`（0 次与 ≥2 次的并集）一律映射为 `QUOTE_NOT_UNIQUE`，
  尚不产出 `quote_not_in_segment`。契约已按三分法定义；建议 backend 在该处按
  `segment.count(quote)` 的取值分流（0 → `quote_not_in_segment`，≥2 → `quote_not_unique`），
  并同步 `providers/faults.py` 的故障类型与 mock 注入。`services/platform/` 不在本任务范围内，
  故未改动，仅在此登记。

#### R4（2026-11-21）OpenAPI 组件必须与 `schemas/` 同口径，并新增 `[F]` 组强制校验

- **背景：** frontend 完成 t6 时发现 `contracts/openapi/v1.json` 的 `components/schemas/CriterionReceipt`
  没有声明 `note`，而 `contracts/schemas/evidence-receipt.schema.json` 与
  `contracts/fixtures/report-receipt-sample.json` 都允许 `note`（前端类型按 Schema/fixture 口径保留了
  `note?: string`）。同一份回执在 HTTP 层与内容层各有一份定义，此前没有任何机制保证两者一致。
- **裁决原则（对齐边界）：** OpenAPI 与 Schema 描述**同一份回执**时，校验语义必须逐字段相同。
  Schema 更严（`const` / `enum` / 条件 `allOf`）时，OpenAPI 不得放宽——否则 API 会宣传内容契约
  禁止的值；OpenAPI 更严（`maxLength` 更小）时，也不得收紧——否则合法回执会被 API 契约拒绝。
  不为迁就实现删减 Schema 已允许的字段。`docs/domain-and-api.md` §4 与 `docs/ai-and-scoring.md` §3.3
  是最终依据（如「评审不输出权威总分」「observed 必须有证据」→ 条件 `allOf` 必须保留）。
- **本次修复的漂移（全部在 `contracts/openapi/v1.json`）：**
  1. `CriterionReceipt` 补 `note` 与 `schemaVersion` 两个可选字段（`note` 即 frontend 报告项）。
  2. `CriterionReceipt` 补条件 `allOf`：`observed` ⇒ 必填 `level/evidence/finding/action/example`；
     `not_observed` ⇒ 必填 `notObservedReason` 且不得带 `level/evidence`；`not_applicable` ⇒ 不得带
     `level/evidence`。此前 OpenAPI 完全没表达这组约束，等于允许「无证据的 observed」。
  3. `stability.samples` 由 `1–4` 收紧为 `const 2`（与 ScorerPolicy 的 `primarySamples+resamples` 一致）。
  4. `ComparisonKey.language`、`GeneratedBy.pipeline`、`Report.notice`、`Report.export.notice`、
     `Report.export.deidentified`、`TurnDetail.asrDraft.editable` 由自由取值改为 Schema 的 `const`
     （v1 设计口径：中文、扮演/评审分离、报告与导出的固定用途声明、ASR 草稿可编辑）。
  5. `Report.export.excludes` 由「任意 1–60 字符、至少 1 项」改为 Schema 的四值枚举、至少 3 项。
  6. 长度口径拉平到 Schema 的共享原语：`finding/action/example/note`、`Utterance.text`、
     句段 `text`、`question.text`、`failure.message`、`opening.roleText/studentHint`、
     阶段 `name`、`scenarioTitle`、`Report.summary` 一律按 `NonEmptyText`（1–2000）而非此前更严的
     300/500/120/60；`studentAnswer.text` 保持 `StudentAnswerText`（1–1500）不变。
  7. `TurnDetail.question.source` 补 `type: "string"`，与 Schema 内联枚举逐字段一致。
- **新增 `[F]` 检查组（防止再次漂移）：**
  - `DRIFT_PAIRS` 列出 12 组「OpenAPI 组件 ↔ schemas/ 定义」的对应关系
    （`CriterionReceipt/EvidenceRef/DimensionResult/Coverage/ComparisonKey/GeneratedBy/ErrorEnvelope/
    SessionDetail/TurnDetail/TurnSummary/Utterance/Report`）。
  - 比对前先把两侧 `$ref` **内联**（带环保护），因此「OpenAPI 内联、Schema 走 `$ref`」不误报；
    只认约束，不认 `title/description/example/$defs` 等注解；`format: "uuid"` 与显式 UUID pattern
    归一为同一约束。
  - 比对 `required` 集合、`properties` 存在性与逐字段定义、`additionalProperties`、
    `type/const/enum/pattern/minLength/maxLength/minimum/maximum/minItems/maxItems` 与 `allOf`。
  - 附带校验 OpenAPI 文档内全部 `examples.*.value` 必须通过其自身 Schema（当前 102 个示例全过）。
- **理由：** 前端按 OpenAPI 生成类型、后端按 Schema 校验内容，两份定义必然同时存在；没有强制比对，
  任何一侧改动都会静默产生口径差，而这类问题只在联调端到端才暴露（本次就是这样发现的）。
- **影响面：** 仅 `contracts/openapi/v1.json` 与 `contracts/tools/validate_contracts.py`；
  `content/` 与 golden fixtures 未改动（digest 不变）。前端 `apps/desktop/src/types/api.ts` 无需改动——
  它本就按 Schema/fixture 口径保留了 `note?: string`，本次是把 OpenAPI 补齐到同一口径。
