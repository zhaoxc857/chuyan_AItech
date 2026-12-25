# 版本清单

**0.1.3 · Windows x64 · 中文 MSI / NSIS EXE · 2026-12-25**

应用源码基线 `b8c6b23`，迁移 head `0007`。本版包含 0.1.2 测试包的修复。见[发布与验收](docs/发布与验收-0.1.3.md)及[下载页](https://github.com/zhaoxc857/chuyan_AItech/releases/tag/v0.1.3)。

## 1. 组件与业务基线

| 组件 | 当前源码版本 / 标识 | 来源与边界 |
| --- | --- | --- |
| Python API / Worker | `career-sim-platform 0.1.3`，`__version__=0.1.3` | `services/platform/pyproject.toml`、`src/career_sim/__init__.py` |
| Web UI | `@career-sim/desktop 0.1.3` | `apps/desktop/package.json` |
| Tauri 壳 | `career-sim-desktop 0.1.3` | `Cargo.toml`、`Cargo.lock`、`tauri.conf.json` |
| 契约 | OpenAPI `1.2.0` | `contracts/openapi/v1.json` |
| 枚举基线 | `schemaVersion=1.2.0` | `contracts/enums.json` |
| 数据库结构 | 27 张模型表；迁移 head `0007`，链 `0001→0002→0003→0004→0005→0006→0007` | SQLAlchemy 模型及 `services/platform/migrations/versions/`；`0004` 增加 BYOK 连接元数据表，`0005` 增加 `assessment_snapshots.release_content_digest`，`0006` 支持 BYOK 多槽位与辅助指标，`0007` 增加受控施测字段（`controlled_mode`、`study_arm`、`timepoint`、`form_id`） |
| 内容目录 | 18 个发布任务（`I01–I06`、`C01-v4/C02–C06`、`P01–P06`，每角色 6 题；Form A: `I01+C01-v4`、Form B: `I02+P01` 各覆盖全部 18 项指标） | `content/catalog.json`；mock 基线，量规锚点待两轮专家审定 |
| C01 发布内容 | `c01 v4`，摘要 `sha256:2503658344f48cd574e26daccb19361fbdfafe218646773b3fc3817507938076` | `content/c01/release.c01.json` |
| 训练模型配置 | `mock-poc-01`（默认回落）+ 运行时 `ProviderResolver` | 桌面离线演示评审使用 `mock-judge-demo-v2`。运行时按 `PLATFORM_PROVIDER_MODE`（桌面默认 `auto`）解析 BYOK 槽位或回落 mock |
| BYOK | `actor / judge / asr` 多槽位配置、安全凭据管理与真实双模型/ASR 接入 | 已支持基于 `ProviderResolver` 与本地 OpenAI 兼容模拟桩的全链路验证；外部真实供应商密钥按需联调 |

内容、量规与数据库迁移版本沿用上次发布。会话、评审来源、成长和回执契约有增量调整，详见下表摘要。

## 2. 关键输入与依赖锁摘要

以下 SHA-256 仅绑定本次清单列出的关键输入文件，不是完整源码树哈希，也不代表已构建产物哈希。

| 文件 | SHA-256 |
| --- | --- |
| `apps/desktop/pnpm-lock.yaml` | `301cf8f94ab20d6ff1cf178764c239901e1bf073c4da4c08137e0d88b421691e` |
| `services/platform/uv.lock` | `dc577847196c8612bf6e6d1a8db450316624449dd9f4f9ec49755b757cf217e4` |
| `apps/desktop/src-tauri/Cargo.lock` | `e81b13d7ae72abda6e31d2fe93f6e9172ffd640ab4a583f2c0635e802ee62bb4` |
| `contracts/openapi/v1.json` | `ce1d7a29ebc7daf3f1da16130a875b5ff84fa4f841ff146458891c2b0bfa7235` |
| `contracts/enums.json` | `9ca8856b387963537da4bace32c69576881a01ff957dffdfc0136e4f036dfc2d` |
| `content/c01/release.c01.json` | `d327caedea7be671d74530dedfc38893f24415fa1d5652a106dde84b06457156` |

### 已构建桌面端产物摘要（`0.1.3`）

| 产物 | SHA-256 |
| --- | --- |
| `services/platform/packaging/dist/career-sim/career-sim.exe` | `f4fbd969c997673cd7b17954b68717083298c2c97774a5c18a99831bdf5f2085` |
| `apps/desktop/src-tauri/target/release/career-sim-desktop.exe` | `f6dac65109f3cd2a7e4f9debf16d131a16bae2f935e4171d1a50910bc966feac` |
| `apps/desktop/src-tauri/target/release/bundle/msi/AI 职业情境模拟与能力诊断平台_0.1.3_x64_zh-CN.msi` | `1233844e395f07306c5ce84350e2ffa5fa0c9106818d3bd3f5aed93c6994be7d` |
| `apps/desktop/src-tauri/target/release/bundle/nsis/AI 职业情境模拟与能力诊断平台_0.1.3_x64-setup.exe` | `0d88a006b003e9a47c35766efce823b1d6e56ef498158ba6b277f4c4a4fa1bd7` |

GitHub 上的安装包使用简短文件名。文件内容与上表对应的 MSI、NSIS 相同，下载后可对照同页的 `SHA256SUMS.txt`。桌面程序在制作不同安装包时会写入安装类型，因此独立可执行文件的摘要不用于验证安装包。

## 3. v0.1.1 文字稳定化源码范围

- 报告、成长与个人导出复用冻结量规的 0–100 行为加权公式；成长使用 `measuredAt`，以完整冻结身份摘要分组，排除 partial、脚本降级及已删除训练。
- 报告与已加载历史记录生成真实 JSON 下载；呈现保存中、取消、失败与成功，未实现的专项训练诚实禁用。
- 证据从实际作答取得，按句段局部 Unicode code-point 偏移校验并支持多条证据、定位与示范表达。
- 评分终态失败可重试原快照，重试恢复轮询；连续网络错误提供恢复入口。
- 手机导航断点、抽屉焦点、Tab 限制、Escape 与返回焦点已实现。
- Worker 在业务副作用事务内重新核验主体、会话、租约与 generation；评分终态失败撤销其余活跃评分作业。
- 账号/会话清除作业实际删除活跃数据库关联数据，完成回执与审计同事务提交。
- 经认证 API 的幂等作用域、TTL、冲突、重放与 revision 保护采用事务锁；业务、入队与回执原子提交。
- 契约校验器开始校验 `$ref` 响应示例；Windows 静态导出页面分段路径回退及精确小数 Schema 校验已修正。

### 后续增量（已有源码，尚未纳入 v0.1.1 稳定化记录）

- BYOK 多槽位配置（`actor / judge / asr`）、凭据管理、`ProviderResolver` 运行时解析及 OpenAI 兼容 Actor / Judge / ASR 适配器与声学辅助指标链路。
- 数据库迁移新增 `0004_byok_connections`、`0005_snapshot_release_content`、`0006_byok_multi_slot` 与 `0007_controlled_mode`；数据库迁移 head 因此为 `0007`。
- 多内容包加载及 18 题内容库（`I01–I06, C01-v4, C02–C06, P01–P06`）已入库发布并通过 Form A/B 18 指标覆盖门禁；仍使用模拟/待审定量规锚点，不能宣称专家审定或实证效度结论。

## 4. v0.1.1 历史验收记录

以下各项均来自旧基线。0.1.2 请查阅[测试包验收记录](docs/修复与验收-0.1.2.md)。

| 检查 / 证据 | 状态与范围 |
| --- | --- |
| v0.1.1 稳定化自动化记录 | 见 [稳定化验收记录](qa/STABILIZATION-v0.1.1.md)；记录的是该次源码基线的历史结果 |
| 当前清单关键输入 SHA-256 | 本次已计算表中 6 个 lock/契约/内容文件摘要 |
| 迁移与模型表数量 | 本次静态核对到迁移 head `0007`，模型声明 27 张表；已通过 C01-v4 与受控施测迁移门禁 |
| 当前源码静态质量门 | 契约 40 项检查通过；内容校验 18 题×9 组合成样例、Form A/B 18 指标覆盖与 230 条负例通过；前端 lint/TypeScript/130 对主题对比度/静态构建通过；后端 Ruff、mypy（71 个源文件）通过；Tauri `cargo check --locked --offline` 通过（仅源码检查） |
| 全量后端回归 | `qa/run_postgres_checks.py -ra` 使用临时 PostgreSQL，**706 passed、0 skipped、0 failed**，326.31 秒；临时数据库正常停止 |
| BYOK 与迁移定向回归 | `198 passed, 7 skipped`；用 `uv run --no-project --with 'jsonschema>=4.21'` 补齐可选 Schema 依赖；7 项 PG-only 用例因本机数据库不可用而跳过；全量临时 PG 回归另行覆盖完整套件 |
| 安装包 / 后端冻结产物 | 已执行 `build.py --clean` 重建 `dist/career-sim/`（195.1 MiB，含 `content/` 18 题、`contracts/`、`migrations/0001..0007` 与 PG 16.4），并通过 `verify_desktop_supervisor.py --exe` 与 `desktop:build` 生成 `0.1.1` `career-sim-desktop.exe`、`.msi`（78.56 MiB）及 `-setup.exe`（52.67 MiB） |
| 真实模型、语音、专家审核、研究 | 已通过本地 OpenAI 兼容模拟桩覆盖多槽位 Actor/Judge/ASR 与声学指标后端验证；外部真实供应商密钥联调、专家审核与 60 人实证研究不在本基线范围内 |

自动化测试通过不等同于完整浏览器、Tauri 原生交互或生产验收。活跃数据库清理不追回用户下载文件、备份或外部供应商副本；完整真实外发同意撤回生命周期仍未验收。

## 5. 变更登记

| 日期 | 版本 | 说明 |
| --- | --- | --- |
| 2026-12-25 | 0.1.2 | 桌面启动互斥与服务归属校验、先给题再作答、桌面演示按证据评分、成长与正式研究分组、语音任务隔离、依赖锁同步。已构建 Windows x64 MSI 测试包。 |
| 2026-12-01 | 0.1.1 | 完成 M7 Phase 2 Tier 5 白盒对抗性加固第 3 轮收口（`submit_session` 与 `_aggregate_session_acoustic` 严格限定 `Turn.state == COMPLETE`、`confirmed_answers` 排除 `DISCARDED`/`FAILED` 并仅对重试中的 `ActorTurnHandler` 自身轮次保留作答、`create_text_turn`/`create_voice_turn`/`submit_session` 与 `session_rules.allowed_actions`/Mock `db.ts` 均阻断未放弃的 `FAILED` 轮次并发或提前提交、解除 `_redact_pii_text`/`redactPiiText` 的 32 轮上限以完整脱敏任意链式路径，补充 `test_tier5_adversarial.py` 与前端/Mock 回归测试并重建冻结后端与 Windows `.exe`/`.msi`/`-setup.exe` 安装包）；迁移 head `0007` |
| 2026-12-01 | 0.1.1 | 完成 M7 Phase 2 Tier 5 白盒对抗性加固第 2 轮收口（过滤已放弃轮次的 `STUDENT_CONFIRMED` 作答与声学辅助指标并取消挂起 `training.actor_turn` 作业、对齐非授权失败轮次的 `allowedActions`/`VoiceTurnPanel` 恢复界面与授权重试预填、修复 `AsrTranscribeHandler` 缺失 `AudioStaging` 卡死在 `ASR_PENDING`、迭代脱敏嵌套 POSIX/Windows 用户路径，补充 `test_tier5_adversarial.py` 与前端/Mock 回归测试并重建冻结后端与 Windows `.exe`/`.msi`/`-setup.exe` 安装包）；迁移 head `0007` |
| 2026-12-01 | 0.1.1 | 完成 M7 Phase 2 Tier 5 白盒对抗性加固（修复废弃轮次计数/`recentTurns` 过滤、Worker `resolve_asr`/`resolve_actor`/`CONSENT_REJECTED` 终态处理与音频清理、回执导出的 PII 脱敏与 RFC 8785 JCS 规范化对齐、盲评必需指标空值处理、并发注册 `409 HANDLE_TAKEN` 及 `_encode_multipart` 头注入防护），集成 `test_tier5_adversarial.py` 回归测试并重建冻结后端与 Windows `.exe`/`.msi`/`-setup.exe` 安装包；迁移 head `0007` |
| 2026-11-30 | 0.1.1 | 完成 M6 非 ASCII `%LOCALAPPDATA%` 自动回退（`main.rs` + `supervisor.py` + `/account` 提示）、PG `icacls`/崩溃恢复、PyInstaller 18 题与 `0001..0007` 同步构建、`check-backend-freshness.mjs` 构建前新鲜度门禁及 Windows `0.1.1` `.msi`/`-setup.exe` 安装包构建；迁移 head `0007` |
| 2026-11-30 | 0.1.1 | 完成 M5.1 受控施测模式、迁移 `0007_controlled_mode`、`research-receipt.v1` 契约与单/批量脱敏研究回执导出端点；迁移 head `0007`，未重建安装包 |
| 2026-11-30 | 0.1.1 | 完成 M3.1「4 + 14」18 题内容库（`I01–I06, C01-v4, C02–C06, P01–P06`）及 162 组样例发布，新增 Form A/B 18 指标主路径覆盖校验与单测；当时迁移基线为 `0006`，未改应用行为、未重建安装包 |
| 2026-11-25 | 0.1.1 | 刷新源码输入基线；契约/内容/前后端静态质量门及 Tauri 源码检查通过；BYOK/SQLite 迁移定向回归 198 passed、7 项 PG-only 用例在本地库不可用时跳过；全量临时 PostgreSQL 后端回归 706 passed、0 skipped；未改应用行为、未重建安装包 |
| 2026-11-24 | 0.1.1 | 文字稳定化源码、真实 PG 竞态/清理与 HTTP 回归、契约/类型/构建收口；未发布安装包 |
| 2026-11-22～23 | 0.1.0 | P0 文字纵切；旧联调与部署记录保留于 qa/，不作为当前源码验收证明 |
