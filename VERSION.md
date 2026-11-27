# 版本清单

**源码版本：`0.1.1`（M1 工程基线与 C01-v4 正式发布基线；未发布新安装包）**　更新日期：2026-11-27

本清单描述当前源码输入基线（Git `main` 分支已建立初始基线提交），不代表已发布或已重新验收的安装包。不要把此版本号当作安装包版本证明。

## 1. 组件与业务基线

| 组件 | 当前源码版本 / 标识 | 来源与边界 |
| --- | --- | --- |
| Python API / Worker | `career-sim-platform 0.1.1`，`__version__=0.1.1` | `services/platform/pyproject.toml`、`src/career_sim/__init__.py` |
| Web UI | `@career-sim/desktop 0.1.1` | `apps/desktop/package.json` |
| Tauri 壳 | `career-sim-desktop 0.1.1` | `Cargo.toml`、`Cargo.lock`、`tauri.conf.json` |
| 契约 | OpenAPI `1.1.0` | `contracts/openapi/v1.json` |
| 枚举基线 | `schemaVersion=1.1.0` | `contracts/enums.json` |
| 数据库结构 | 27 张模型表；迁移 head `0005`，链 `0001→0002→0003→0004→0005` | SQLAlchemy 模型及 `services/platform/migrations/versions/`；`0004` 增加 BYOK 连接元数据表，`0005` 增加 `assessment_snapshots.release_content_digest` |
| 内容目录 | 1 个发布任务：C01；目录总数为 1 | `content/catalog.json`；不代表 18 题题库 |
| C01 发布内容 | `c01 v4`，摘要 `sha256:2503658344f48cd574e26daccb19361fbdfafe218646773b3fc3817507938076` | `content/c01/release.c01.json` |
| 训练模型配置 | `mock-poc-01`，`status=simulated` | C01 发布包；Actor/Judge/ASR 仍为 mock，不得作为研究主分数 |
| BYOK | 账号配置、安全凭据管理与独立连接测试代码已存在 | 连接测试与训练/评分隔离；本基线未确认真实供应商实测成功 |

平台补丁号不改变内容、量规、契约或等值校准版本；这些版本各有独立语义。

## 2. 关键输入与依赖锁摘要

以下 SHA-256 仅绑定本次清单列出的关键输入文件，不是完整源码树哈希，也不代表已构建产物哈希。

| 文件 | SHA-256 |
| --- | --- |
| `apps/desktop/pnpm-lock.yaml` | `301cf8f94ab20d6ff1cf178764c239901e1bf073c4da4c08137e0d88b421691e` |
| `services/platform/uv.lock` | `a25d87d143e6163415d9d75acbe890f007b7888c62d7b78d0d41f372f55f1fec` |
| `apps/desktop/src-tauri/Cargo.lock` | `cd74bd2fce6cd65b1bf688d3d9e735ac0c24c29acbc37f6bf35a9c4d18b61395` |
| `contracts/openapi/v1.json` | `a508bdf048b1170a907cbdc2c3306f1ac121898f3b55b71ff939f57c19fc4853` |
| `contracts/enums.json` | `51ec86bae2cd21031e5b5e2e027adf0fe422a159c2fede6a4d5f1ff14d0f7102` |
| `content/c01/release.c01.json` | `d327caedea7be671d74530dedfc38893f24415fa1d5652a106dde84b06457156` |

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

- BYOK 账号配置、凭据管理和 OpenAI 兼容 Chat Completions 独立短文本连接测试；没有证据表明训练或评分已切换到真实供应商。
- 数据库迁移新增 `0004_byok_connections` 与 `0005_snapshot_release_content`；数据库迁移 head 因此为 `0005`。
- 多内容包加载及按任务隔离校验代码已存在；当前发布目录仍只有 C01，不能称为多题交付或专家审定。

## 4. 验收证据与当前未验证项

| 检查 / 证据 | 状态与范围 |
| --- | --- |
| v0.1.1 稳定化自动化记录 | 见 [稳定化验收记录](qa/STABILIZATION-v0.1.1.md)；记录的是该次源码基线的历史结果 |
| 当前清单关键输入 SHA-256 | 本次已计算表中 6 个 lock/契约/内容文件摘要 |
| 迁移与模型表数量 | 本次静态核对到迁移 head `0005`，模型声明 27 张表；已通过 C01-v4 迁移与内容门禁 |
| 当前源码静态质量门 | 契约 39 项检查/135 个响应示例通过；内容校验、9 组合成样例与 230 条负例通过；前端 lint/TypeScript/130 对主题对比度/静态构建通过；后端 Ruff、mypy（71 个源文件）通过；Tauri `cargo check --locked --offline` 通过（仅源码检查） |
| 全量后端回归 | `qa/run_postgres_checks.py -ra` 使用临时 PostgreSQL，**706 passed、0 skipped、0 failed**，326.31 秒；临时数据库正常停止 |
| BYOK 与迁移定向回归 | `198 passed, 7 skipped`；用 `uv run --no-project --with 'jsonschema>=4.21'` 补齐可选 Schema 依赖；7 项 PG-only 用例因本机数据库不可用而跳过；全量临时 PG 回归另行覆盖完整套件 |
| 安装包 / 后端冻结产物 | 本清单未重建，产物哈希、安装升级与干净机器验收均未生成 |
| 真实模型、语音、专家审核、研究 | 未在本清单验证；Actor/Judge 训练仍是 mock，研究结果不在范围内 |

自动化测试通过不等同于完整浏览器、Tauri 原生交互或生产验收。活跃数据库清理不追回用户下载文件、备份或外部供应商副本；完整真实外发同意撤回生命周期仍未验收。

## 5. 变更登记

| 日期 | 版本 | 说明 |
| --- | --- | --- |
| 2026-11-25 | 0.1.1 | 刷新源码输入基线；契约/内容/前后端静态质量门及 Tauri 源码检查通过；BYOK/SQLite 迁移定向回归 198 passed、7 项 PG-only 用例在本地库不可用时跳过；全量临时 PostgreSQL 后端回归 706 passed、0 skipped；未改应用行为、未重建安装包 |
| 2026-11-24 | 0.1.1 | 文字稳定化源码、真实 PG 竞态/清理与 HTTP 回归、契约/类型/构建收口；未发布安装包 |
| 2026-11-22～23 | 0.1.0 | P0 文字纵切；旧联调与部署记录保留于 qa/，不作为当前源码验收证明 |
