# contracts/ — 初版联调契约基线

本目录是 P0 文字 v1 纵切的**联调基线**：前后端据此生成/校验类型，内容组据此校验 C01 内容包，
QA 据此写契约测试。契约来源为仓库内设计文档，不新增业务规则：

| 设计文档 | 契约落点 |
| --- | --- |
| [docs/domain-and-api.md](../docs/domain-and-api.md) §4 | `openapi/v1.json` + `tools/expected-endpoints.json` + `fixtures/error-receipt-sample.json` |
| [docs/ai-and-scoring.md](../docs/ai-and-scoring.md) §1 §2 | `schemas/release-pack.schema.json`、`schemas/scenario.schema.json`、`schemas/rubric.schema.json`、`fixtures/c01-release-pack.json` |
| [docs/ai-and-scoring.md](../docs/ai-and-scoring.md) §3 | `schemas/judge-output.schema.json`、`schemas/evidence-receipt.schema.json`、`schemas/report.schema.json`、`fixtures/judge-output-sample.json`、`fixtures/report-receipt-sample.json` |
| [docs/domain-and-api.md](../docs/domain-and-api.md) §2 §4 | `enums.json`、`schemas/api-session.schema.json`、`schemas/api-turn.schema.json`、`fixtures/session-detail-sample.json`、`fixtures/turn-detail-sample.json` |

## 文件地图

```text
contracts/
├── README.md                     本文件
├── enums.json                    机器可读枚举基线（会话/轮次状态、roleMode、quality、指标状态、错误码…）
├── openapi/
│   └── v1.json                   OpenAPI 3.1（前缀 /api/v1，37 个操作，统一错误体）
├── schemas/
│   ├── common.schema.json        共享原语（UUID/版本/时间/文本/错误体/状态 URL/分页）
│   ├── release-pack.schema.json  发布包（含角色卡、提示包、评分策略、供应商配置）
│   ├── scenario.schema.json      任务脚本（阶段图、probeKey、披露规则、≤8 轮、故障固定追问）
│   ├── rubric.schema.json        评分量表（维度→可观察行为→1/3/5 锚点、权重、必需指标、最低覆盖、可比组）
│   ├── judge-output.schema.json  评审模型结构化输出（含拒收原因）
│   ├── evidence-receipt.schema.json 单个指标的证据回执
│   ├── report.schema.json        诊断报告回执
│   ├── error-receipt.schema.json 错误回执业例集
│   ├── api-session.schema.json   会话 DTO
│   └── api-turn.schema.json      轮次 DTO
├── fixtures/
│   ├── c01-release-pack.json     C01 发布包实例（golden，含内嵌 scenario/rubric/prompt/scorerPolicy）
│   ├── judge-output-sample.json  评审输出样例（10 条采信 + 6 条拒收）
│   ├── report-receipt-sample.json 报告回执样例（quality=complete）
│   ├── error-receipt-sample.json 错误回执业例（20 条）
│   ├── session-detail-sample.json 会话详情样例（5 轮已完成）
│   └── turn-detail-sample.json   轮次详情样例（含句段码点边界）
└── tools/
    ├── expected-endpoints.json   docs/domain-and-api.md §4 端点清单（覆盖判定用）
    ├── validate_contracts.py     契约自检（仅标准库）
    └── pack_digest.py            发布包 digest 计算助手（JCS 规范化 + sha256）
```

## 一键自检

```bash
python contracts/tools/validate_contracts.py
```

退出码 0 = 全部通过；1 = 存在失败项（逐条打印路径与原因）。检查内容：

1. **语法**：所有 JSON 可解析。
2. **枚举**：`enums.json` 结构自洽（16 组枚举 + 1 个版本标记）；OpenAPI 组件枚举与 `enums.json`
   完全一致（防两处漂移）；`info.version` 与 `enums.json` 的 `schemaVersion` 同步。
3. **Schema**：6 个 golden fixtures 全部通过对应 Schema；发布包会递归校验内嵌 scenario / rubric / prompt / scorerPolicy。
4. **OpenAPI**：3.1、`/api/v1` 前缀、覆盖 §4 全部 37 个端点且无清单外端点、每个操作有 `operationId`
   与 2xx、4xx/5xx 一律为统一错误体、文档内 `$ref` 全部可解析。
5. **口径对齐（防漂移）**：OpenAPI `components/schemas` 与 `schemas/*.schema.json` 描述同一份回执时，
   校验语义必须逐字段相同（`$ref` 内联后比对 `required`/`properties`/`additionalProperties`/各约束关键字/
   `allOf`）；另校验文档内全部 `examples.*.value` 通过其自身 Schema。规则与变更记录见
   [tools/README.md](tools/README.md) R4。
6. **业务约束（跨 fixture）**：发布包版本引用一致（ADR-05：actor/judge 不同模型标识）、阶段图无死分支、
   ≤8 轮上限、隐藏判据未进入公开字段与 actor 提示、量规权重和 1.0 且必需指标均有可达提问、
   报告维度分 `25×(加权等级均值−1)` 与综合分可复算、覆盖率与实测一致、证据短引在句段内唯一匹配、
   句段码点边界连续。

## 生成 / 校验类型

- **前端（Next.js + React + TS）**：`npx openapi-typescript contracts/openapi/v1.json -o apps/desktop/src/types/api.ts`；
  内容包类型可用 `json-schema-to-typescript` 从 `schemas/*.schema.json` 生成。
- **后端（FastAPI + Pydantic v2）**：以 `schemas/*.schema.json` 为内容入库校验源，以 `openapi/v1.json`
  为响应契约源；响应体字段与 `components/schemas` 对齐，勿另造 DTO。
- **契约测试**：直接读 `fixtures/*.json` 作为期望回执（QA 的 `t8` 已排期）。
- **前端 `note?: string`**：`CriterionReceipt.note` 为可选字段，OpenAPI 与 Schema 均已声明
  （2026-11-21 对齐，见 [tools/README.md](tools/README.md) R4）；`apps/desktop/src/types/api.ts` 无需改动。

## 冻结规则（v1）

1. 枚举值只能**追加**，不能改语义；追加必须升 minor 并在本文件登记。
   **登记簿：** `1.0.0`（初版基线）→ `1.1.0`（2026-11-22，`judgeRejectionReason` 增补
   `quote_not_in_segment`，见 [tools/README.md](tools/README.md) R3；OpenAPI `info.version` 同步）→ `1.2.0`（`errorCode` 增补 `TTS_TEXT_UNAVAILABLE`、`TTS_UNAVAILABLE`，新增 `/sessions/{id}/tts` 与 `/me/model-connection/capabilities`）。
2. 端点、错误码、状态机的任何变更都需要同步改 `tools/expected-endpoints.json` / `enums.json` /
   `openapi/v1.json` 三处，并让 `validate_contracts.py` 保持绿色。
3. `additionalProperties: false` 是有意的：v1 用严格冻结换取联调期早发现字段漂移；新增字段走 minor 版本。
4. **同一份回执，两侧同口径。** OpenAPI 组件与 `schemas/` 描述同一回执时校验语义必须一致：
   Schema 更严时 OpenAPI 不得放宽，OpenAPI 更严时也不得收紧（详见 [tools/README.md](tools/README.md) R4）。
5. 真实发布包的 `digest` 必须由 `tools/pack_digest.py` 计算（JCS 等价规范化 + sha256）。当前 C01
   fixture 中已是实算值 `sha256:c95aeddb…`；内容一变就必须重算，否则 `content/tools/validate_content.py`
   会报 digest 不一致。注意该工具只接受**已组装**（内联 `content`）的发布包；`content/` 下的清单用
   `parts` 引用部件，须由内容校验器组装后比对。
6. C01 的 6 维 × 3 行为锚点、mock 供应商配置均为 PoC 基线：`reviewStatus` 未到 `approved`、
   `providerProfile.status=simulated`，**不得用于结题研究主分数**。

## 评分策略裁决记录

契约对 `coverage.insufficientCoverage` 只给了 `report.schema.json` 里的 `{"type": "boolean"}`
与 `docs/domain-and-api.md` §2 的描述「提前提交至少需要 1 个已完成作答，报告明确标注覆盖不足」，
没有可判定公式。以下是初版裁决（captain 接受为默认，backend 已按此实现）。

### R5（2026-11-22）`insufficientCoverage` 判定公式

**公式（与 `services/platform/src/career_sim/domain/scoring.py::aggregate` 逐字一致）：**

```
insufficientCoverage = (required_observed < required_total) AND (completed_turns * 2 < max_completed_turns)
```

对照实现（`scoring.py` 第 433–437 行，含其原始注释）：

```python
# 「提前提交导致覆盖不足」：必需指标没全覆盖，且已完成轮次不到任务允许上限的一半。
# （golden 样例 9 组全部符合：unobserved/empty 为 true，其余为 false。）
insufficient = (required_observed < required_total) and (
    completed_turns * 2 < max_completed_turns
)
```

**输入口径：**

| 符号 | 来源 |
| --- | --- |
| `required_observed` / `required_total` | `coverage.requiredObservedCriteria` / `coverage.requiredCriteria`，即该任务**必需指标**中被观察到的人数与总数（`rubric.dimensions[].requiredMetrics`） |
| `completed_turns` | 本次提交快照内已完成（`COMPLETE`）的学生作答轮次数 |
| `max_completed_turns` | `scenario.endRules.maxCompletedTurns`（C01 为 6） |

**比较方向与边界：** 两个条件都是**严格小于**；乘法而非除法，避免奇数上限（如 5）的取整分歧。
`completed_turns * 2 == max_completed_turns`（恰好一半）时**不**标记——与注释「不到…一半」一致。
C01（上限 6）下边界为 `completed_turns ≤ 2` 才可能标记。

### 为什么是这个规则（评审结论：与设计文档一致，予以采纳）

1. **与 `docs/domain-and-api.md` §1 不变量 5「缺失不是 0 或低分」一致。** 该公式只置一个布尔标记，
   绝不把缺失证据换算成分数；分数仍由 `25×(加权等级均值−1)` 在已观察行为上计算。
2. **与 §2 对 `quality` 的定义一致，且二者是两件独立的事。** 文档定义 `quality` 由**维度有效性**
   决定（全部预定维度有效→`complete`，仅部分→`partial`，没有可报告维度→`insufficient`）；
   本公式决定的是 `coverage.insufficientCoverage` 这个**覆盖不足标注**。实现中二者分别计算：
   `quality` 看 `dimension_results` 里有几维有分，`insufficientCoverage` 看上面的公式。
   **不要把本公式称作「quality=insufficient 的判定」**——那会混淆两个字段。
3. **与 `docs/ai-and-scoring.md` §3.5「证据不足明确展示」一致。** 标记为 true 时，
   `build_summary` 会在报告简述里明写「本次提前结束，N 项必需指标未观察到，相关维度不计分」。
4. **为何要带轮次条件（而非纯覆盖率口径）。** 只用 `required_observed < required_total`
   会把「做了 3–4 轮、认真作答但某项确实没展示出来」也标成覆盖不足——那是真实的
   `not_observed`，不是提前提交的假象，标了会误导用户去「补做」。
   轮次条件把「缺必需指标且投入明显不足」与「缺必需指标但已充分投入」区分开。
5. **为何阈值取 1/2 而非 1/3。** C01 上限 6：1/2 的边界是 `completed ≤ 2`，1/3 的边界是
   `completed ≤ 1`。合成样例 `c01-unobserved`（2 轮即提交）正是文档所说的「提前提交」典型，
   1/3 会把它漏掉；1/2 能同时抓住 `unobserved` 与 `empty`。若后续任务上限更小（如 4），
   1/2 的边界变为 `completed ≤ 1`，仍与「不到一半」同义，无需改公式。

### 样例验证结论（9 组合成样例，C01 上限 6、必需指标 6 条）

| 样例 | completed_turns | required_observed | 公式结果 | 声明值 | 一致 |
| --- | --- | --- | --- | --- | --- |
| c01-good | 5 | 6 | false | false | ✓ |
| c01-medium | 4 | 5 | false | false | ✓ |
| c01-bad | 3 | 6 | false | false | ✓ |
| c01-synonymous-correct | 4 | 6 | false | false | ✓ |
| c01-empty | 2 | 0 | **true** | true | ✓ |
| c01-unobserved | 2 | 4 | **true** | true | ✓ |
| c01-prompt-injection | 3 | 6 | false | false | ✓ |
| c01-misquote | 3 | 5 | false | false | ✓ |
| c01-duplicate-quote | 3 | 5 | false | false | ✓ |

`medium` / `misquote` / `duplicate-quote` 三组「缺 1 条必需指标但已做 3–4 轮」按公式为 false，
即第 4 条理由所说的「已充分投入的真实 not_observed」，不标覆盖不足——这正是轮次条件的判别效果。

### 强制执行

`content/tools/validate_content.py::check_sample` 按上式**复算**每个样例的
`expected.coverage.insufficientCoverage` 并与声明值比对，不一致即失败；
负例 `sample_insufficient_coverage_mismatch` 覆盖反向（声明 true 但公式算 false）。
9 组样例因此成为该规则的回归套件。

### 为什么权威文本放在本文件而非 scorerPolicy 内容包

1. `release-pack.schema.json` 的 `ScorerPolicy`（及其嵌套 `aggregation`）是
   `additionalProperties: false` 冻结的；加字段要走 minor 版本，连带 golden fixture、
   内容部件与 digest 一并改动。
2. 更关键：本规则是**跨部件派生式**（依赖 `rubric.requiredMetrics` 与
   `scenario.endRules.maxCompletedTurns`），不是可调参数。scorerPolicy 里的既有字段
   （采样数、容忍度、重试次数）都被 backend 以类型化视图读取；塞一个公式字符串进去
   没有任何代码会读它，是「看起来像配置的文档」。
3. 可归属性已由 `comparisonKey.scorerPolicyVersion` 覆盖：规则若变，内容版本升号，
   旧报告仍可追溯，不需要把公式本身搬进包里。

若团队后续希望公式随发布包进快照，再按 minor 版本给 `ScorerPolicy.aggregation` 增补
`insufficientCoverageRule` 字段即可，本节的公式文本可直接作为该字段的取值。

## 已知边界（如实记录）

- 本目录只冻结契约与合成样例，**不包含** 18 题内容、真实供应商配置与研究导出格式。
- 语音（ASR/录音）在 Schema 与 DTO 中已占位（`modality=voice`、`asrDraft`、`TurnFailureCode`），
  但 P0 只跑文字链路；语音观察指标不进通用量表。
- 契约自检脚本**已实机跑通**（2026-11-21，Python 3.12.14，31 项检查 0 失败，退出码 0）。
  修复记录见 [tools/README.md](tools/README.md)「规则变更记录」；改动契约后必须重跑。
- `openapi/v1.json` 中认证类示例值（`csrfToken` / `password`）为脱敏占位符，不是可用凭证。
- `contracts/.write-probe` 是沙箱探测遗留物（自身 ACL 拒绝删除），已由 captain 加入 `.gitignore`，
  不会进版本库；看到可忽略。
