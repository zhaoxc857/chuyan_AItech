# services/platform/ — FastAPI 模块化单体（API / Worker 同包两个入口）

技术栈：FastAPI + Pydantic v2、SQLAlchemy 2 + Alembic、PostgreSQL（ADR-02）。
应用形态：模块化单体，API 与 Worker 是**同一份代码的两种启动命令**（ADR-01/ADR-07）；
桌面端由 `career_sim.desktop.supervisor` 把两者连同内嵌 PostgreSQL 一起托管，
打成 Tauri 随附二进制（见 `packaging/README.md`）。

## 依赖方向

```text
HTTP / Worker  →  用例与事务边界  →  领域规则
 career_sim.api        career_sim.jobs        career_sim.domain.*
 career_sim.worker     career_sim.usecases    career_sim.content.*
                     career_sim.providers   career_sim.textutil
```

领域层不 import FastAPI 或任何供应商 SDK；供应商适配器只负责协议、预算与错误翻译。

## 目录

```text
services/platform/
├── pyproject.toml            依赖、lint/typecheck/pytest 配置与 console scripts
├── alembic.ini               Alembic 配置（URL 从环境变量读）
├── Makefile                  lint / typecheck / test / migrate / seed / bootstrap / api / worker
├── .env.example              环境变量样例（全部 PLATFORM_ 前缀）
├── scripts/                  lint.sh / typecheck.sh / test.sh / test-postgres.sh / bootstrap.sh
│                              + smoke.py（一条命令验证迁移/seed/队列/Worker/API）
│                              + run-tests.py / typecheck.py（沙箱内无 pip 时的入口）
│                              + prepare_offline_deps.py（离线准备依赖到 .deps）
│                              + freeze_initial_migration.py（把 0001 冻结成显式 DDL）
│                              + verify_desktop_supervisor.py（桌面 supervisor 本机验收）
├── packaging/                PyInstaller 冻结 + PostgreSQL 二进制（桌面随附物，见该目录 README）
├── migrations/               Alembic；0001_initial 覆盖 §3 全部 26 张表（冻结快照）
│                              + 0002_principal_revision + 0003_drop_invite_codes
├── src/career_sim/
│   ├── __main__.py           python -m career_sim <api|worker|seed|bootstrap|migrate|supervisor>
│   ├── cli.py                bootstrap：迁移 + seed
│   ├── config.py             环境变量 → Settings（无第三方依赖）
│   ├── db.py                 引擎 / 会话工厂 / 建表 helper
│   ├── enums.py              契约枚举的 Python 侧唯一来源（与 contracts/enums.json 对齐）
│   ├── errors.py             ApiError + ErrorCode → HTTP 状态映射
│   ├── clock.py              可注入时钟、租约令牌、抖动函数
│   ├── textutil.py           规范化、句段切分、码点定位、唯一短引匹配
│   ├── contracts_path.py     contracts/ 目录定位
│   ├── logging_setup.py      文本 / JSON 日志
│   ├── desktop/              supervisor：托管内嵌 PG + API + Worker（Tauri sidecar 入口）
│   ├── domain/               ORM 模型（schema 唯一真源）+ 领域规则
│   │                          （session_rules 状态机/allowedActions、actor_output、evidence）
│   ├── content/              发布包载入、紧凑 JSON Schema 校验器、业务不变量、seed
│   ├── providers/            适配器协议 + 离线 mock（actor/judge/asr）+ 故障注入
│   ├── jobs/                 租约队列、退避、写回判定、Worker 主循环
│   ├── usecases/             事务边界：identity / catalog / training / growth / evaluation
│   ├── security/             口令哈希（Argon2id）+ 会话/CSRF 令牌原语（无 HTTP 依赖）
│   ├── api/                  FastAPI 应用工厂、依赖、错误处理、路由
│   │   ├── schemas.py        请求体（Pydantic v2，与契约 additionalProperties:false 对齐）
│   │   ├── security.py       会话 cookie + CSRF 的 HTTP 侧读写
│   │   ├── deps.py           主体解析、CSRF/幂等/If-Match 护栏
│   │   └── routes/           auth / me / catalog / sessions / turns / reports / growth / health
│   └── worker/               Worker 入口与处理器（扮演/转写/评审/报告构建/音频清除/回显）
└── tests/                    单元 + PostgreSQL 集成测试
                        （test_api_contract.py 状态机/越权/幂等/版本；
                          test_scoring_pipeline.py 对照 9 组合成样例；
                          test_evaluation_pipeline.py 跑完整条评分流水线；
                          test_report_endpoints.py 覆盖报告两个端点）
```

## 评分流水线

```text
submit_session
  └─ 建快照（UNIQUE(session_id)，只含已完成轮次与对应可见问题）
  └─ 入队 assessment.judge_score × 2（primary + resample，两次独立低温复采样）
        └─ 每个槽位成功后：所需槽位全部就位才入队 assessment.report_build
              └─ 稳定性裁决 → 规则聚合 → 同一事务发布报告 + 会话转 REPORT_READY
```

- **稳定性**：两次差 ≤ 容忍度（1 级）→ 取首个有效主采样；超过 → 追加一次复评；
  仍不一致 → 弃权并标 `rater_disagreement`，**不渲染为 0**。
- **主采样权威**（`tieBreak=first_valid_primary`）：状态/等级/证据/文案一律取主采样，
  复采样只用于算稳定度差。主采样拒收（错引、跨快照、引用角色话轮）→ 该指标
  `not_observed`，绝不采信模型自报的等级。
- **证据锚定失败按定位结果三分**（contracts/enums.json v1.1.0）：

  | 定位结果 | 拒收原因 | 监测的缺陷 |
  | --- | --- | --- |
  | `utteranceId`/`segmentId` 在快照内解析不到 | `evidence_not_in_snapshot` | 引用了错的对象（跨快照/角色话轮） |
  | 句段可解析但短引出现 **0 次** | `quote_not_in_segment` | 引文根本不存在（错引） |
  | 句段可解析但短引出现 **≥2 次** | `quote_not_unique` | 引文无法唯一定位 |

  三类混成一个原因会让质量监测看不出区别；服务端一律**不自动模糊纠正**。
- **维度分**：`25 × (固定权重加权等级均值 − 1)`，只在**已观察到**的绑定行为上求均值。
- **维度状态**：任一必需绑定指标未观察 → `not_observed`（score=null）；
  一个绑定的都没有 → `not_applicable`。
- **综合分**：仅当全部维度 observed（`quality=complete`）才按冻结权重聚合；
  否则 null，不以默认分冒充诊断。
- **SCORE_FAILED**：技术重试耗尽或始终无法解析输出 → 会话转 `SCORE_FAILED`，
  可授权 `retry-score` 用**同一快照**重试（不产生第二份报告）。
- **报告作业不在 submit 时入队**：由评审处理器在所需槽位全部成功后入队，
  避免它在供应商技术重试期间空转消耗 attempts。

## 已接入的 HTTP 端点（/api/v1）

| 分组 | 端点 |
| --- | --- |
| auth | `GET /auth/csrf`、`POST /auth/register`、`POST /auth/login`、`POST /auth/guest`、`POST /auth/logout` |
| me | `GET /me`、`PUT /me/consents/{purpose}`、`DELETE /me` |
| catalog | `GET /scenarios`、`GET /scenarios/{id}` |
| sessions | `POST /sessions`、`GET /sessions`、`GET /sessions/{id}`、`POST .../submit`、`POST .../retry-score`、`POST .../abandon`、`DELETE /sessions/{id}` |
| turns | `POST .../turns`、`GET .../turns/{turnId}`、`PUT .../turns/{turnId}/confirm`、`POST .../turns/{turnId}/discard` |
| reports | `GET .../report`、`GET .../report/export` |
| growth | `GET /me/progress` |

语音 `/turns/{turnId}/audio` 按契约占位返回 `415 UNSUPPORTED_MEDIA_TYPE`——语音是 v2 范围。

报告端点未就绪时返回 `409 REPORT_NOT_READY`，`retryable` 按会话状态定：
`SUBMITTED`/`SCORE_FAILED` 为 true（等待或授权重试可能成功），
`OPEN`/`ABANDONED`/`DELETING` 为 false（需要的是另一个动作，重试同一个 GET 无意义）。

### 护栏口径（按契约，不自行加码）

- **CSRF**：只有 ``/sessions/*`` 的写操作声明 ``CsrfHeader``；``/auth/*``、``/me``、
  ``/me/consents/{purpose}`` 只声明 ``Idempotency-Key``——它们或凭凭证、或只动本人数据。
- **Idempotency-Key**：所有写操作必需；认证后按「方法 + 规范路径」比对原始请求体摘要，
  24h 内同键同内容重放原回执、同键不同内容 409。
- **If-Match**：对已有训练资源的写操作必需；缺头 428、版本不符 412。
- **版本已换 / 下架**（`POST /sessions`）：只有该 `stable_key` **当前最高 published
  版本**可建会话；旧版本或已下架 → `409 RELEASE_CHANGED`（`retryable=false`）。
  判定规则与目录共用 `catalog.current_release_id`（同一套 `_latest_per_key`），
  避免「目录说 v4 最新、建会话却还收 v3」。只影响**新建**：已锁定旧 releaseId 的
  会话继续可用，快照与报告仍指向创建时的版本。
- **错误状态**：契约里没有任何操作声明 400，因此缺 Idempotency-Key 走 422、
  账号名冲突走 409；``test_api_contract.py`` 有一条断言守着这条。
  （注册已开放：自选账号名 + 口令即可，不再需要邀请码——t14 移除。）

## 快速开始

### 本地（不用 Docker，一条命令起服务）

```bash
cd services/platform
python -m pip install -e ".[dev]"
cp .env.example .env                 # 按需修改 PLATFORM_DATABASE_URL
make bootstrap                       # alembic upgrade head + seed C01 发布包
make api                             # 终端 1
make worker                          # 终端 2
```

`make api` / `make worker` 各占一个终端；也可以用
`python -m career_sim api` / `python -m career_sim worker` 直接起。
不接 PostgreSQL 也能先跑通装配：`python scripts/smoke.py --migrate --seed`
会用 SQLite 把迁移 / seed / 队列 / Worker / API 全走一遍。

### 桌面打包（Tauri 随附二进制）

```bash
cd services/platform
python -m pip install pyinstaller==6.22.3
python packaging/fetch-postgres.py   # 下载 + sha256 校验 + 抽取 PostgreSQL 16.4
python packaging/build.py            # 冻结出 packaging/dist/career-sim/career-sim.exe
python scripts/verify_desktop_supervisor.py --exe packaging/dist/career-sim
```

产物布局、与 Tauri 的交接方式（stdin `shutdown` 协议 / `runtime.json` 就绪信号）、
已知限制见 [packaging/README.md](packaging/README.md)。桌面端**只监听 127.0.0.1**，
日志全部写数据目录文件，不弹控制台窗口。

## 常用命令

| 命令 | 作用 |
| --- | --- |
| `make lint` / `./scripts/lint.sh` | ruff check |
| `make typecheck` / `./scripts/typecheck.sh` | mypy |
| `make test` | 单元测试（不需要数据库） |
| `make test-postgres` | PostgreSQL 集成测试（队列 / 迁移 / seed / 处理器 / HTTP 契约） |
| `make smoke` | 冒烟：迁移 + seed + 队列 + Worker + API（SQLite 也能跑） |
| `make migrate` | `alembic upgrade head`（可重复执行） |
| `make seed` | 从 contracts fixtures 载入 C01 发布包（幂等） |
| `make bootstrap` | migrate + seed |
| `make api` / `make worker` | 两个进程入口 |

本机实测（2026-11-22，Windows + Python 3.12 + SQLite 冒烟库 + 本地 PostgreSQL）：

```text
ruff check src tests migrations   → All checks passed
mypy                             → Success: no issues found in 62 source files
pytest（全量，含 PostgreSQL）     → 234 passed / 1 skipped
scripts/smoke.py --migrate --seed → 9/9 步通过（迁移 / seed / 队列 / Worker / API）
```

PostgreSQL 集成用例在没有 PG 实例时**自动 skip 并打印原因**，
不会假通过；有库时用
`PLATFORM_TEST_DATABASE_URL=postgresql+psycopg://… make test-postgres` 跑。

### 契约测试耗时（t12）

```bash
python scripts/time_contract_tests.py               # 计时 + 最慢用例
python scripts/time_contract_tests.py --durations 20
```

改造前后（同一台机器、真实 PostgreSQL + TestClient，没有退化成 mock）：

| | 改造前 | 改造后 |
| --- | --- | --- |
| 4 个契约/流水线文件总耗时 | **2056s**（34 分钟，且 6 个偶发失败） | **139s**（2 分 19 秒，exit 0） |
| 单用例量级 | 30–45s | <1s |

提速来自三处，都不涉及「少测」：

1. **schema 只在 session 级建一次**，用 ``create_all`` 而不是
   ``alembic upgrade head``。实测 ``drop_all`` 冷启动 21.2s + ``upgrade`` 21.1s，
   而 ``create_all`` 只要 0.65s，建的是同一套 26 张表。原先两个 HTTP 模块
   各自做一遍 drop+upgrade，白烧 ~149s。迁移路径仍由
   ``test_migrations`` / ``test_migration_fresh`` / ``test_cli`` 覆盖。
2. **18 张业务表合成一条 TRUNCATE**（原来每表一条，各做一次 CASCADE 依赖图解析，
   实测 ~2.2s → 几十毫秒）。
3. **app 在模块内共享、引擎不再每例新建销毁**；TestClient 仍每例新建以隔离 cookie。

``http_clean`` 每例都会幂等重灌发布包——``test_migrations`` 会 downgrade/upgrade
把内容表清空，而 session 级的 schema 夹具不会重跑，不兜这一下就会莫名其妙
RELEASE_CHANGED（t12 实测踩到）。

已知环境限制：``tests/test_contracts_path.py`` 里 3 个用 ``tmp_path`` 的用例
在受限沙箱下会 ``PermissionError``（``%TEMP%`` 不可 scandir），与本仓库代码无关，
正常环境（CI / 本机）下应全部通过。

### 在不能 `pip install` 的环境里跑

本仓库的 Python 包名是 `career_sim`，用 `PYTHONPATH=src` 启动是安全的
（不会遮蔽标准库）；但如果要用 `PYTHONPATH` 提供第三方依赖，注意
**PYTHONPATH 位于标准库之前**，别把名为 `platform` 的目录放进去。

受限沙箱里 pip 的临时目录不可写时：

```bash
python scripts/prepare_offline_deps.py   # 下载 + 解包到 .deps/
python scripts/run-tests.py -m "not postgres"
python scripts/typecheck.py
```

## 租约队列（ADR-03）

- **事务入队**：`JobQueue.enqueue(session, request)` 在调用方事务内执行；
- **小事务认领**：`claim()` 用 `FOR UPDATE SKIP LOCKED` 选取到期作业并置 `leased`，
  **提交后才执行 I/O**；
- **租约**：随机 `lease_token` + `lease_until` + `attempts` + `run_after`；
- **续租**：`heartbeat()` 只延长期限；Worker 用看门狗线程对长操作定期续租；
- **退避**：指数 + 抖动，达到 `max_attempts` 或不可重试错误进 `dead`（SCORE_FAILED）；
- **写回校验**：`complete()` / `fail()` 先核验租约令牌、状态与代次，
  **过期租约或旧代次一律 `LeaseLostError`**，不写回；
- **至少一次**：唯一键 + 状态检查使内部业务效果幂等。

## 供应商适配器

`PLATFORM_PROVIDER_MODE=mock`（默认）：离线可跑、可复现、可注入故障
（`timeout` / `exception` / `invalid_output` / `leak`，以及 6 类评审拒收）。
接入已批准供应商前**不得**传真实数据，且 `providerProfile.status` 必须从
`simulated` 改为 `approved` 并重算 digest。

## 内容 seed

```bash
python -m career_sim.content.seed --default          # 载入 C01 发布包
python -m career_sim.content.seed --check --default  # 只校验
python -m career_sim.content.seed --pack <path>      # 指定发布包
```

seed 会跑：内置紧凑 JSON Schema 校验（零依赖）+ 业务不变量 + digest 复算；
环境里装有 `jsonschema` 时额外做权威交叉校验。

## 已知边界（如实记录）

- **Python 包名是 `career_sim`，不是 `platform`**：顶层包名不能与标准库
  `platform` 同名——标准库在 `sys.path` 中位于 site-packages **之前**，
  装进 site-packages 后 `import platform` 会拿到标准库，本包永远不可导入。
  目录名保持 `services/platform/`（docs/architecture.md 仓库结构），
  入口写成 `python -m career_sim.api` / `python -m career_sim.worker`。
- **`alembic.ini` 与 `migrations/script.py.mako` 必须保持纯 ASCII**：
  Alembic 用「本地locale 编码」读 ini（中文 Windows 上是 GBK），
  出现非 ASCII 字节会让 `alembic upgrade` 直接崩。说明写在 ASCII 注释里，
  细节在 `migrations/README.md`。
- **契约目录按「逐级向上」搜索**（`contracts_path.py`）：以前把仓库根写死成
  `parents[3]`，而本文件实际在 `services/platform/src/career_sim/`（根 = `parents[4]`），
  导致只有 cwd 恰好是仓库根时才找得到 `contracts/`——`make test` / `make api` /
  `make worker` / `scripts/smoke.py` 全都会报「找不到 contracts/ 目录」。
  回归见 `tests/test_contracts_path.py`（覆盖仓库根与 services/platform 两种 cwd）。
- **评审拒收原因按「短引匹配次数」三分**：契约 v1.1.0 起把
  `quote_not_in_segment`（句段内 0 次）与 `quote_not_unique`（≥2 次）分开。
  Python 枚举已补齐；`domain/evidence.py` 目前两者都报 `QUOTE_NOT_UNIQUE`
  （`textutil.find_unique_quote` 只返回「能否唯一匹配」）。要按契约分流需要改
  `find_unique_quote` 的返回语义，属 backend 后续项。
- 契约端点（`/api/v1/**`）之外只有 `/healthz`、`/readyz`、`/version`；
  它们**不在** `/api/v1` 前缀内，不影响冻结契约。桌面端 supervisor 用
  `/healthz` 判断 API 就绪。
- 语音（ASR）只跑了 mock 链路与音频清除；真实转码/供应商未接入。
- 桌面端只监听 `127.0.0.1`，不配 HTTPS / 备份 / 监控（单机单用户场景，
  与 Web 试点部署的 Nginx/Caddy 同源 HTTPS 口径不同）。
- **PostgreSQL 在 Windows 上无法在非 ASCII 路径下初始化**：`initdb` 会把安装目录
  与数据目录按 GBK 取字节再按 UTF8 解释，报
  `FATAL: invalid byte sequence for encoding "UTF8": 0xc7 0xe9`。
  supervisor 的 `_require_ascii_path()` 会提前挡掉并说明原因；
  `scripts/verify_desktop_supervisor.py` 用 `subst` 映射 ASCII 盘符来验收。
  Tauri 安装目录（`%LOCALAPPDATA%\com.career-sim.desktop`）本身是 ASCII，不受影响。
- 测试需要真实 PostgreSQL 才能跑集成用例；库不可用时相关用例自动 skip
  （会打印原因），不会假通过。
- 本机若用 `PYTHONPATH=src` 跑（而不是 `pip install`），同样会被标准库遮蔽；
  请用 `python scripts/run-tests.py ...` 或正常安装。
