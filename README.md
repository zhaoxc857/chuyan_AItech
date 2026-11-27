# AI 职业情境模拟与能力诊断平台

**v0.1.1 文字稳定化源码**：用 C01「向客户解释项目延期」单任务，贯通桌面端
（apps/desktop：Next.js + Tauri 2 外壳）+ FastAPI 模块化单体（API / Worker 两进程）+
PostgreSQL 全链路。平台面向大学生，以有明确目标的职业情境任务组织练习，再用可回看的
作答证据给出诊断和下一步训练建议。它不是招聘筛选、心理测评或自动考核系统。

## 一条命令起全栈（桌面应用）

```bash
pnpm install --dir apps/desktop     # 安装前端依赖（首次）

# 开发态：Tauri 窗口 + Next.js dev（/api 由桌面壳代理到随附后端 127.0.0.1:8000）
pnpm --dir apps/desktop tauri dev

curl http://127.0.0.1:8000/healthz             # 随附后端（api 直连）
curl http://127.0.0.1:8000/readyz
curl http://127.0.0.1:8000/api/v1/scenarios    # 桌面壳同源边界内的 API
```

构建与安装：

```bash
pnpm --dir apps/desktop tauri build    # 前端静态导出 → Rust 编译 → bundle（msi / nsis）
# 产物：apps/desktop/src-tauri/target/release/bundle/{msi,nsis}/
# 安装：双击 nsis/*.exe（或 msi/*.msi）后从开始菜单启动；
#       冻结后端与内嵌 PostgreSQL 随应用一起分发，无需单独起库。
```

**模式说明**：Tauri 壳内默认连本地同源后端（UI 与 `/api/v1` 同端口，cookie / CSRF
原生可用）；普通浏览器里打开 dev server 则默认走内置 mock（不等后端），可在账号页
覆盖为 live 并填自定义基址。**注册已开放**（无需邀请码）：账号名唯一约束即全部准入控制。

**数据目录**：`%LOCALAPPDATA%\com.career-sim.desktop\`（PostgreSQL 数据 / 日志 /
runtime.json）。卸载安装包**不会**删除它；彻底重置需手动删除该目录。

只起后端（不带桌面壳）：`python -m career_sim.api` 与 `python -m career_sim.worker`
两个进程，写法见「本地运行（无容器）」；停止即结束对应终端里的进程。

**从空环境复现 + 断言**（推荐首次使用）：`make -C services/platform bootstrap`
（迁移 + seed，幂等）后跑 `python services/platform/scripts/smoke.py --migrate --seed`。
该命令默认使用配置的数据库；做隔离 SQLite 冒烟时，必须用 `--database-url` 显式指定
一个全新的 SQLite 文件路径，避免误迁移应用库。任一步失败即非零退出。

启动应用 → 「访客体验」→ 目录 → C01 → 文字练习 → 提交 → 等待评分 → 带证据的报告。
注册已开放（无需邀请码）：填写账号名与口令即可创建账号。

v0.1.1 修正报告/成长的冻结权重口径、真实 JSON 下载、原文证据定位、评分重试与轮询、
手机导航、异步写回围栏、活跃数据库物理清理及经认证 API 的事务幂等。
当前验收与未验证边界见 [v0.1.1 稳定化记录](qa/STABILIZATION-v0.1.1.md)。
**已有冻结后端和安装包不随源码变更自动更新；本轮未重新生成或验收安装包。**

### 本地运行（无容器）

```bash
# 终端 1：库（本地 PostgreSQL；或先用 SQLite 冒烟：services/platform/scripts/smoke.py）

# 终端 2：迁移 + seed
cd services/platform && PLATFORM_DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/career_sim \
  PLATFORM_CONTRACTS_DIR=$PWD/../../contracts PYTHONPATH=src python -m career_sim.cli bootstrap

# 终端 3/4：两个进程
cd services/platform && PLATFORM_DATABASE_URL=… PYTHONPATH=src python -m career_sim.api
cd services/platform && PLATFORM_DATABASE_URL=… PYTHONPATH=src python -m career_sim.worker

# 终端 5：桌面壳开发态（Tauri 窗口 + Next.js dev）
pnpm --dir apps/desktop tauri dev
```

## 目录

| 目录 | 内容 |
| --- | --- |
| `apps/desktop/` | Next.js 16 + React 19 + Tailwind 4 前端 + Tauri 2 桌面外壳（开发 / 构建 / 安装） |
| `services/platform/` | FastAPI 模块化单体（API / Worker 同包两个入口）、27 张表、迁移 0001→0002→0003→0004→0005、租约队列与训练 mock；BYOK 配置/独立连接测试不驱动训练评分 |
| `contracts/` | OpenAPI 3.1 + 11 个 JSON Schema + 枚举基线 + golden fixtures + 校验器 |
| `content/` | C01 内容包（角色/脚本/量规/提示/策略）+ 9 组合成样例 + 负例 + 校验器 |
| `qa/` | 联调与联合验收脚本（API 级 + 真实 Chrome）+ 验收记录 |
| `research/` | 研究指标定义与统计桩（**不含任何数据文件**） |
| `docs/` | 四份设计文档（架构 / 领域与接口 / 任务与评分 / 交付与实证） |

## 质量门（PR 必跑，全部退出码 0）

契约（38 项检查，包含组件引用的响应示例）：

```bash
python contracts/tools/validate_contracts.py
```

内容（含 9 组合成样例、230 条负例）：

```bash
python content/tools/validate_content.py --self-test --check-fixture
```

完整后端：使用独立临时 PostgreSQL，退出时自动停止，不接触应用数据库。
缺少 PostgreSQL 工具或 PG 不可用会失败；本机工具来源见 [QA 说明](qa/README.md)。

```bash
python qa/run_postgres_checks.py -ra
```

完整交叉校验还需要 `services/platform/pyproject.toml` 已声明的开发依赖 `jsonschema`；
缺少它时相关测试会明确跳过，不能计入通过。本轮完整依赖路径可这样复现：

```bash
uv run --no-project --with 'jsonschema>=4.21' python qa/run_postgres_checks.py -ra
```

后端类型与前端质量门：

```bash
python services/platform/scripts/typecheck.py
```

```bash
pnpm --dir apps/desktop verify
```

Tauri 源码检查（不是安装包验收）：

```bash
cargo check --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline
```

联合验收（docs/delivery-and-study.md §1）与浏览器端到端见 [qa/README.md](qa/README.md)；
验收结论见 [qa/ACCEPTANCE.md](qa/ACCEPTANCE.md)。

## 设计入口

| 交付物 | 回答的问题 |
| --- | --- |
| [总体架构与范围](docs/architecture.md) | 结题交付什么、怎么拆系统、为什么采用这套架构？ |
| [领域模型与接口契约](docs/domain-and-api.md) | 一次练习如何流转、数据怎样存、API 与失败如何处理？ |
| [任务内容、AI 与评分](docs/ai-and-scoring.md) | 18 个任务如何编写，双模型、证据、报告与趋势如何工作？ |
| [交付、运维与实证](docs/delivery-and-study.md) | 团队按什么顺序开发，如何部署、测试和验证研究指标？ |
| [交互式目标架构图](.archify/architecture-career-simulation-20261121-091417/career-simulation.html) | Web、模块化后端、异步任务、业务数据与外部模型怎样连接？ |

## 已知限制（如实披露，不是缺陷清单）

1. **mock 适配器 ≠ 真实双模型**：`providerProfile.status=simulated`，扮演/评审/ASR 全是
   离线确定性 mock。契约校验器每次都会提醒这条——**不得用于结题研究主分数**。
2. **单题纵切 ≠ 18 题审定**：只做了 C01 一个发布包；其余 17 题的脚本、锚点与专家
   两轮审核尚未开始。
3. **语音未接入**：`/turns/{id}/audio` 按契约返回 `415` 占位；文字通道不依赖录音权限。
4. **隐私清除有边界**：已实现活跃数据库的账号/会话物理清理，并保留最小主体墓碑、
   删除回执与审计元数据；用户已下载文件、备份和外部供应商副本不在此完成声明内。
   备份恢复及删除水位回放尚未实现/验收，真实外发同意撤回的完整生命周期也尚未验收。
5. **验收不是生产认证**：本轮仍使用合成数据与 mock；原生保存对话框的保存/取消/覆盖/
   不可写路径、纯键盘/读屏完整流程、安装升级与干净机器未验收。匿名注册/登录/访客
   请求不在本轮经认证 API 幂等范围内。
6. **未配置 TLS 终止、备份任务与监控**；试点前按 docs/architecture.md ADR-02 补齐。
7. **桌面分发侧**：安装包未做代码签名与自动更新，Windows 首启可能被 SmartScreen
   拦截（需手动「仍要运行」）；内嵌 PostgreSQL 的数据目录不随应用卸载自动清除，
   换机或重装前需自行导出。均为分发/环境说明，不是项目缺陷。

## 版本控制

当前工作目录已初始化为 Git 仓库（`main`），但当前源码尚无 Git 提交基线。源码输入、迁移 head、锁文件/契约/内容摘要及未验证边界见 [VERSION.md](VERSION.md)；该清单不代表安装包已重建或验收。原始立项申请书可能包含参与人员身份与联系方式，保留在本机且被 Git 忽略；只将去标识的设计、合成样例与必要代码纳入版本控制。设计中的技术栈、预算和服务目标是建议，不代表已采购、已部署或已验证。
