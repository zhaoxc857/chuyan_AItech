# AI 职业情境模拟与能力诊断平台

> 面向在校大学生的**纯桌面端、无服务器**职业情境训练与能力诊断原型（`v0.8.0`）。平台以「角色卡 + 任务脚本 + 行为量表 + 原文证据锚定」为核心架构，将开放式模拟对话约束为可重复、可量化、可追溯的职业能力训练闭环。平台定位为**训练与教学辅助工具**，不用于招聘筛选、心理测评、人员排名或自动淘汰决策。

---

**[下载 v0.8.0 · Windows x64](https://github.com/zhaoxc857/chuyan_AItech/releases/tag/v0.8.0)**

在普通练习里，客户、项目经理和面试官会根据前文回应质疑、更正和道歉。连续人身攻击可能导致角色提前结束谈话，已确认的回答会自动提交评分，之后可查看复盘。评审会引用正面和负面证据，区分未观察到的能力与已有依据的低分。复练时可以带着一个目标重答，再对照两次原话。

下载中文 MSI 或 EXE，任选其一。安装包未签名，请先在[版本清单](VERSION.md)核对 SHA-256。升级前请等待云评审完成，退出旧版并备份练习数据。仍在使用旧规则的未完成云评审可能停止，届时需按提示重新练习。使用外部模型需自行配置并确认发送，可能产生费用。未配置时可以使用离线演示。

[本版更新与验证范围](docs/releases/0.8.0.md) · [v0.6.8 至 v0.7.2 验收记录](docs/releases/roadmap-068-072.md) · [历史 ChatGPT 订阅测试](docs/releases/chatgpt-windows-check.md)

本地服务的首选端口都不可用时，程序会在本机申请空闲端口。显式指定中文数据目录时，桌面端会验证英文路径与原目录指向同一位置。ChatGPT 订阅支持本机回环代理，适配了虚拟网卡的地址解析。AI 评审要求逐项返回指标编号，缺失全部有效编号时会报告无效输出。详见 [Windows 安装与 ChatGPT 验收](docs/releases/chatgpt-windows-check.md)。

v0.6.6 修正 ChatGPT 套餐在 HTTP 错误时的提示和重试。用量查询暂时中断时，保留授权并提示稍后再试。服务明确表示接口不支持时，提示核对配置。真实账号联调的范围见[模型说明](docs/chatgpt-and-feedback.md)。

v0.6.6 也修复了提前交卷时雷达图把缺测画在中心的问题。已计分的维度显示分数，缺少依据的维度留空。若所选能力覆盖全部任务，任务库会解释题目数量没有变化的原因。

v0.6.6 的组织者材料第 4 版更新了[独立盲评与缺评核对](docs/releases/study-check.md)。每次测量有两道题，漏掉一道题的人评综合分会单独列出。汇总可对照回执人数、完整人评人数、作答场次与未观察项。旧批次可以用原始文件重新计算。桌面端和试用者包保持不变。

v0.6.5 在练习和逐轮复盘中说明 AI 回复改用预设话术的原因。评分或改写复评失败时，可以分别核对 DeepSeek API 余额、ChatGPT 套餐用量与授权。重试仍沿用本次提交的评审连接，可能再次使用额度。详见[连接与评审说明](docs/chatgpt-and-feedback.md#模型没有回复或评分失败时)。

v0.6.4 修复模拟报告把量规名误作学生引文的问题，增加了对“我今天下午四点前发变更单”这类明确承诺的识别。旧报告保留原分和原始记录。试用时请对照每轮回复和本次评审的实际来源，区分 DeepSeek API、ChatGPT 订阅和模拟练习。

v0.6.3 修正 Windows 系统朗读的纯文本设置。语音合成与 DeepSeek API、ChatGPT 订阅对话分开配置。[验收工具](docs/releases/cloud-review.md)可对照同一指标的引文与评语，并为组织者提供[两轮专家对照](docs/releases/expert-review.md)。

本版在新稿复评确认页并排展示本轮问题和即将发送的文字，复评结果按本次确认的服务标明来源。只有实际选择直连地址和支持型号时才标注 DeepSeek API。角色每轮回复和逐轮复盘也会注明服务。直连 DeepSeek 的新回复单独显示，缺少来源的旧记录不重新标注。DeepSeek 连接测试会核对结构化输出，ChatGPT 明确返回未完成时不会自动重发该请求。详见[连接与评审说明](docs/chatgpt-and-feedback.md)和[两次反馈核对方法](docs/releases/cloud-review.md)。

在「成长曲线」选择同一比较组的两次普通练习，点「对照原话和 AI 评语」，可逐项回看两次原话、角色回应和评语。只在本人展开后读取，支持改写最近一次的回答，不会重新调用模型或修改报告。需要同一组内两份完整、可比的外部评审记录。

交卷后可查看等待时间、已完成的评审次数和重试状态。保持应用运行，离开练习页后可从历史记录返回。报告会分别说明对话与评审来源。对于引号内文字与本项引文不一致的评语，可结合原文核对。

文本模型首选 DeepSeek API 或 ChatGPT 官方订阅。DeepSeek 可分别为角色和评审设置 Flash 或 Pro。授权并启用 ChatGPT 套餐后，角色与评审优先使用套餐。新稿复评需再次确认。未配置外部服务时保留离线演示，显示模拟或预设话术的内容不计入真实模型验收。语音识别与朗读另行设置。

打开左侧「训练中心」继续练习，或从「岗位训练」开始。使用[DeepSeek API 与 ChatGPT 订阅连接说明](docs/chatgpt-and-feedback.md)可按账号授权选择套餐模型。完整的普通练习可在报告里逐轮核对证据，按已核验的点评改写，再选出新稿中回应建议的句子。本地自检不上传。使用单项 AI 复评时，先查看本轮问题、接收服务与可能的费用，单独确认后才发送新稿。反馈不写入原报告或成绩。训练数据与正式研究分开核验。参见[分版验收记录](docs/roadmap-acceptance.md)。专家校准、真实用户试用和正式签署还未完成。

**历史发布 [下载 v0.1.3](https://github.com/zhaoxc857/chuyan_AItech/releases/tag/v0.1.3)**　选择 MSI 或 EXE 其中一种安装。首次打开需要初始化本地数据库，等主窗口出现后再开始训练。已有用户请先关闭旧版并导出重要报告。详见[发布与验收](docs/发布与验收-0.1.3.md)和[安装包回归](qa/README.md)。

文字演示支持离线使用。首次使用本地语音识别时，如无缓存，需联网下载模型。离线演示分数不进入正式基线或正式研究分析。

专项练习会按已完成记录轮换同一指标的日常题。单项复评后可并排核对原答和新稿的引文，查看待补信息。离线演示增加了对推责、拒绝比较备选等表现的识别，仍会漏判。DeepSeek API 与 ChatGPT 订阅按实际使用的服务分别验收。历史基线和改进建议见 [v0.4.2 内部评估](docs/review-0.4.2.md)。

## 核心特性

- **纯桌面端、无服务器同源架构**
  - 前端采用 `Next.js 16 + React 19 + Tailwind CSS 4 + ECharts 6` 静态导出，通过 `Tauri 2` Windows 桌面壳承载；
  - 后端为 `FastAPI + SQLAlchemy 2 + Alembic + 内嵌 PostgreSQL 16` 模块化单体（API / Worker 同包双进程、PostgreSQL `FOR UPDATE SKIP LOCKED` 事务租约队列），同源挂载静态界面与 `/api/v1`；
  - 内置 **中文 / 非 ASCII Windows `%LOCALAPPDATA%` 自动回退纯 ASCII 安全目录** 机制与 **Windows Job Object 进程树托管**，解决内嵌 PostgreSQL 初始化编码报错与异常强杀残留 `postgres.exe` 问题。
- **BYOK 多槽位双模型分离与语音双通道**
  - 支持用户自备 OpenAI 兼容接口密钥（通过 Windows 系统凭据管理器加密存储，不落明文、不进仓库），按 **`actor`（扮演）/ `judge`（评审）/ `asr`（语音转写）** 三槽位独立配置（支持共享同一供应商 Key 搭配不同独立 `model_id`）；
  - 运行时通过 `ProviderResolver` 按 `PLATFORM_PROVIDER_MODE`（桌面默认 `auto`）动态解析 BYOK 或确定性离线 Mock，彻底解耦内容包与模型供应商；
  - **扮演与评审分离**：Actor 受控于服务端阶段状态机与白名单追问，越界/超时自动降级至预审固定话术；Judge 低温双采样独立评审，服务端按 Unicode 码点校验原文短引并按冻结权重聚合 0–100 分，「未观察到」显式弃权不计 0 分；
  - **语音与声学辅助观察**：支持浏览器逐轮录音上传（`/api/v1/sessions/{id}/turns` + `/v1/audio/transcriptions` 转写）、学生核对确认草稿、转写后自动清除临时音频；语速、停顿、填充词密度作为独立声学观察展示，**不混入 6 维主分数**。
- **「4 + 18」22 题结构化情境库与薄弱项专项复练**
  - 完整覆盖 **面试官（`I01–I09`）、客户（`C01-v4, C02–C07`）、项目经理（`P01–P06`）** 3 类角色，共 **22 个发布任务包**（含 198 组合成校验样例与 230 条负例）；
  - **前后测保留等值卷（4 题）**：Form A（`I01 + C01-v4`）与 Form B（`I02 + P01`）各自完整覆盖全部 **6 维 × 3 行为 = 18 项指标**，直接满足逐维 Cronbach's α 与人机 ICC(A,1) 的测量结构前提；
  - **日常与专项训练库（18 题）**：按角色、维度和行为筛选。报告和成长页可保存草稿和复练目标，同指标可换题练习，跨题仅核对作答证据。
- **无服务器受控施测与离线研究统计闭环（`research/`）**
  - 支持受控施测模式（`controlled_mode`、`study_arm`、`timepoint`、`form_id`），一键导出脱敏的 `research-receipt.v1` 研究回执包（附严格 RFC 8785 JCS SHA-256 完整性摘要，自动递归脱敏/拦截 PII）；
  - 纯 Python 标准库离线工具链支持：批量防篡改校验与 CSV 汇总（`receipt_importer.py`）、双盲专家评分包生成与多评委对账（`blind_packet.py`）、以及端到端统计复算（`metrics.py` / `study_summary.py`：逐维 Cronbach's α + Feldt 95% CI、双向混合绝对一致 ICC(A,1) + 95% CI、含协变量/分层的 ANCOVA p 值与效应量 d、Holm-Bonferroni 多重校正）。

---

## 快速开始

### 环境要求

- **Windows 10/11 (x64)**（桌面打包与 Windows 系统凭据库）
- **Node.js ≥ 20.11** + **pnpm**
- **Python ≥ 3.11**（推荐 `uv`）
- **Rust 工具链**（仅构建 Tauri 桌面端时需要）

### 1. 本地开发态运行（桌面端 + 同源后端）

```bash
# 安装前端依赖
pnpm install --dir apps/desktop

# 启动 Tauri 窗口 + Next.js dev（由桌面壳自动代理 /api 至本地后端）
pnpm --dir apps/desktop tauri dev
```

或在普通浏览器中进行纯前端开发（默认使用契约驱动内置 Mock，可在「账号设置」切至本地 live 后端）：

```bash
pnpm --dir apps/desktop dev
```

### 2. 单独启动后端（无桌面壳，本地 PostgreSQL）

```bash
# 初始化迁移（0001 -> 0008）并导入全部 22 套发布任务包（幂等）
cd services/platform
PLATFORM_DATABASE_URL="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/career_sim" \
  PLATFORM_CONTRACTS_DIR="$PWD/../../contracts" \
  PYTHONPATH=src python -m career_sim.cli bootstrap

# 启动 API 与 Worker 两个进程
PLATFORM_DATABASE_URL="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/career_sim" \
  PYTHONPATH=src python -m career_sim.api

PLATFORM_DATABASE_URL="postgresql+psycopg://postgres:postgres@127.0.0.1:5432/career_sim" \
  PYTHONPATH=src python -m career_sim.worker
```

> **快速隔离冒烟（SQLite，不接触应用库）**：
> ```bash
> python services/platform/scripts/smoke.py --migrate --seed --database-url sqlite:///./tmp_smoke.db
> ```

### 3. 构建 Windows 完整桌面安装包（冻结后端 + 内嵌 PostgreSQL + Tauri）

```bash
# 第一步：构建冻结 Python 后端（内嵌 PostgreSQL 16.4、22 套内容包、契约与 0001..0008 迁移）
python services/platform/packaging/build.py --clean

# 第二步：校验后端新鲜度并打包 Windows 安装包（.exe / .msi / -setup.exe）
pnpm --dir apps/desktop desktop:build
```

打包产物位于 `apps/desktop/src-tauri/target/release/bundle/{msi,nsis}/`（默认不纳入 Git 版本库）。`tauri.conf.json` 的 `beforeBuildCommand` 会自动执行 `apps/desktop/scripts/check-backend-freshness.mjs`，防止将新版前端与过期后端混包。

**数据目录说明**：
- 默认存放于 `%LOCALAPPDATA%\com.career-sim.desktop\`（含内嵌 PostgreSQL 数据、日志与 `runtime.json`）；
- 若当前 Windows 用户名含中文或非 ASCII 字符，应用会自动回退至纯 ASCII 本地隔离目录并配置用户权限，同时在「账号设置」页明确提示当前数据目录位置；
- 卸载安装包不会自动删除数据目录，换机或彻底重置前请先在应用内导出个人报告或研究回执包。

### 4. 配置真实双模型与语音转写（BYOK）

1. 启动桌面应用并注册正式账号（开放注册，无需邀请码）；
2. 打开左侧导航 **「账号设置 → 模型连接（BYOK）」**；
3. 分别配置 **`actor`（角色扮演）**、**`judge`（独立评审）** 与 **`asr`（语音转写，可选）** 三个槽位的 OpenAI 兼容 `Base URL`、`Model ID` 与 `API Key`（同一供应商的 Key 可复用，建议为 `actor` 与 `judge` 指定不同模型标识以保持生成与评审独立）；
4. 点击「测试连接」验证连通性后，即可在目录页选择情境任务开始练习。文字服务和语音能力取决于已确认的连接。

---

## 目录结构

| 目录 | 说明 |
| :--- | :--- |
| [`apps/desktop/`](apps/desktop/) | Next.js 16 + React 19 + Tailwind CSS 4 前端与 Tauri 2 Windows 桌面壳（含 3 槽位 BYOK、录音/转写确认、声学观察卡、受控施测与离线回执导出） |
| [`services/platform/`](services/platform/) | FastAPI 模块化单体（API / Worker 同包双入口）、28 张表、Alembic 迁移 `0001→0008`、`ProviderResolver`、OpenAI 兼容 Actor/Judge/ASR 适配器、桌面监督器与 PyInstaller 打包脚本 |
| [`contracts/`](contracts/) | OpenAPI 3.1 规范（`openapi/v1.json`）、12 份 JSON Schema、枚举基线、golden fixtures 与契约校验器（43 项检查） |
| [`content/`](content/) | 「4 + 18」22 套结构化情境任务发布包（`I01–I09, C01-v4, C02–C07, P01–P06`）、198 组合成样例、230 条负例与秒级校验器 |
| [`research/`](research/) | 纯标准库离线研究工具链：回执防篡改校验与导入（`receipt_importer.py`）、双盲评分包生成与对账（`blind_packet.py`）、完整统计推断与汇总（`metrics.py` / `study_summary.py`）及 196 项回归测试（**不含任何真人研究数据**） |
| [`qa/`](qa/) | 全量 PostgreSQL 回归运行器（`run_postgres_checks.py`）、四层黑盒端到端测试套件（`qa/e2e_suite/`）、浏览器无障碍/联调脚本与验收记录 |
| [`docs/`](docs/) | 总体架构、领域与接口契约、任务与评分设计、交付与实证计划及历史归档文档 |
| [`design.md`](design.md) | 全站视觉与无障碍设计规范（砚蓝 / 青瓷 / 暖赭色系、浅深双主题、WCAG 2.2 AA 130 对对比度约束） |
| [`VERSION.md`](VERSION.md) | 源码组件版本、依赖锁、契约/内容及已构建 `0.8.0` Windows 安装包的 SHA-256 校验清单 |

---

## 「4 + 18」22 题情境任务目录

| 分组 | 题号 | 角色 | 场景主题 | 用途 |
| :--- | :--- | :--- | :--- | :--- |
| **Form A（保留等值卷）** | `I01`, `C01-v4` | 面试官 / 客户 | 实习经历深挖；向客户解释项目延期 | 前后测等值卷 A（双题合覆全部 6 维 18 指标） |
| **Form B（保留等值卷）** | `I02`, `P01` | 面试官 / 项目经理 | 复盘进度失误；资源冲突排优先级 | 前后测等值卷 B（双题合覆全部 6 维 18 指标） |
| **日常与专项训练（面试官）** | `I03–I09` | 面试官 | 专业项目科普、团队冲突处理、信息不全排优、数据反例答疑、宣讲会换场、版本提测阻塞、自助机闲置调查 | 日常训练与薄弱项专项复练 |
| **日常与专项训练（客户）** | `C02–C07` | 客户 | 模糊需求澄清、范围变更协商、不满意反馈回应、技术取舍解释、试用验收核对、门店培训临时改版 | 日常训练与薄弱项专项复练 |
| **日常与专项训练（项目经理）** | `P02–P06` | 项目经理 | 阶段进展汇报、残缺交接承接、新人风险支持、数据证伪停损、跨团队标准对齐 | 日常训练与薄弱项专项复练 |

---

## 离线研究导出与统计工具（`research/`）

所有研究脚本仅依赖 Python 3.12 标准库，不存储也不向仓库提交任何真人数据：

```bash
# 1. 校验桌面端导出的脱敏研究回执包（RFC 8785 JCS SHA-256 防篡改 + PII 泄露拦截）
python research/receipt_importer.py verify --input <receipts_dir_or_zip>
python research/receipt_importer.py import --input <receipts_dir_or_zip> --out-dir <exported_csvs>

# 2. 生成双盲专家评分包（剥离身份/分组/时间点/AI 分数并乱序）与多评委评分回收对账
python research/blind_packet.py generate --input <receipts_dir_or_zip> --out-dir <blind_pkt> --key-map <private_key_map.json> --rating-page
python research/blind_packet.py collect --key-map <private_key_map.json> --raters rater1.csv rater2.csv --out reconciled.json

# 3. 端到端离线研究汇总（逐维 Cronbach's α + CI、ICC(A,1) + CI、ANCOVA p 值/d/CI、Holm 校正）
python research/study_summary.py --receipts <receipts_dir_or_zip> --key-map <private_key_map.json> --raters rater1.csv rater2.csv --out summary.json
```

更多统计口径与 CLI 参数说明见 [`research/README.md`](research/README.md) 与 [`research/analysis_plan.md`](research/analysis_plan.md)。

---

## 质量门与测试验证

以下全部门禁命令均在仓库根目录执行，退出码 `0` 为通过：

```bash
# 1. 契约校验（OpenAPI 3.1 + 12 份 Schema + 枚举 + 响应示例，43 项检查）
python contracts/tools/validate_contracts.py

# 2. 内容校验（22 题发布包 + Form A/B 18 指标覆盖 + 198 组样例 + 230 条负例，约 0.6s）
python content/tools/validate_content.py --self-test --check-fixture
python -m unittest discover -s content/tests -p "test_*.py" -v

# 3. 离线研究与统计回归（196 项纯标准库测试）
python -B -I -S -X utf8 -m unittest discover -s research -p "test_*.py" -v

# 4. 后端静态检查与完整临时 PostgreSQL 回归（自动启停隔离临时实例，不触碰业务库）
python services/platform/scripts/typecheck.py
python qa/run_postgres_checks.py -ra

# 5. 前端静态构建、无障碍对比度（130 对）与 UI 回归
pnpm --dir apps/desktop verify

# 6. Tauri Rust 编译与单元测试
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline

# 7. 冻结后端与桌面包新鲜度检查
python services/platform/packaging/build.py --check-freshness
node apps/desktop/scripts/check-backend-freshness.mjs

# 8. 四层黑盒端到端测试套件（Tier 0 自检 + Tiers 1–4 全链路，含本地 OpenAI 模拟桩）
python qa/e2e_suite/run_e2e.py --tier 0 -v
python qa/e2e_suite/run_e2e.py --tier all --require-ready -v
```

---

## 设计文档入口

| 文档 | 内容说明 |
| :--- | :--- |
| [`design.md`](design.md) | 视觉令牌、组件规范、布局与 WCAG 2.2 AA 无障碍验收基准 |
| [`VERSION.md`](VERSION.md) | 版本基线、迁移链、关键输入与 `0.8.0` 安装包 SHA-256 清单 |
| [`docs/architecture.md`](docs/architecture.md) | 总体系统边界、模块化单体架构决策与组件职责 |
| [`docs/domain-and-api.md`](docs/domain-and-api.md) | 会话/轮次状态机、PostgreSQL 数据模型、HTTP 契约与隐私留存边界 |
| [`docs/ai-and-scoring.md`](docs/ai-and-scoring.md) | 22 题建模、双模型隔离编排、原文证据锚定、规则计分与声学观察口径 |
| [`docs/delivery-and-study.md`](docs/delivery-and-study.md) | 交付里程碑、验收分层与四周前后测实证研究设计 |

---

## 已知边界与如实披露

1. **验证范围**　本版使用合成作答和真实 DeepSeek API 检查对话与评审。语音转写等链路另有模拟服务测试。专家审定与真人训练效果研究尚未完成，自动化测试结果不能说明量表信效度或学习效果。
2. **隐私清除边界**：应用已实现活跃本地数据库的账号/会话物理清理、作业租约吊销与审计回执；用户已主动导出到本地磁盘的文件、系统备份及已发送至第三方模型供应商的数据副本不在本机数据库清理追回范围内。
3. **Windows 桌面分发提示**：当前安装包未附加商业代码签名证书与在线自动更新服务，Windows 首次运行可能触发 SmartScreen 提示（需手动选择「仍要运行」）。
4. **个人材料隔离**：原始立项申请书及可能含个人信息的工作材料均通过 `.gitignore` 排除在 Git 仓库之外，仓库内仅保留去标识的代码、设计文档与合成样例。
