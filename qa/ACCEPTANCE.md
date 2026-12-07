# t7 联调与「首个联合验收」记录

> **现行说明（v0.1.1+）**：原 §7 `K4`（语音 `/turns/{id}/audio` 返回 `415` 占位）**已解决**——现已支持多格式语音上传、免配置内置本地 ASR（`LocalAsrProvider`）、免配置内置本地 TTS（`POST /api/v1/sessions/{sessionId}/tts`）及可选外部 BYOK ASR。现行 5 级自动化与 E2E 验收入口请直接运行 `python qa/e2e_suite/run_e2e.py`（详见 [README.md](README.md)）。
>
> 当前源码 v0.1.1 的新增验证及限制见 [稳定化验收记录](STABILIZATION-v0.1.1.md)。
> 本文的旧通过数不自动继承到当前版本。

**执行人**：qa（集成与质量工程师）　**日期**：2026-11-22　**任务**：t7 同源联调与首个联合验收
**结论**：**联合验收 6 个场景全部通过**；API 级 119/119、真实浏览器 41/41（dev 代理）与
42/42（compose 同源）全绿；期间发现并修复 **3 个 P0/P1 联调缺陷**（详见 §5）。

> **2026-11-23 注**：compose 同源路线随 Docker 停用已退役（`infra/`、
> `apps/web/Dockerfile`、`apps/web/nginx.conf`、根 `.dockerignore` 均已删除），Vue 版
> 学生端（`apps/web/`，含其 dev 代理 `5173` 路线）亦随桌面化迁移下线；**邀请码机制已移除**
> （t14，注册开放）。本文是 t7 当时的历史记录：数字与命令按实况保留，**不再作为现行复现路径**；
> 现行路径见 [README.md](README.md) 的桌面应用（默认端口 48080）路线。

---

## 1. 环境与拓扑

| 项 | 实际配置 |
| --- | --- |
| 数据库 | 本地 PostgreSQL 16.4（当时经 compose `postgres:16.4-alpine` 提供，宿主机 `127.0.0.1:5432` 可达；compose 路线已退役），联调库 `career_sim_qa`，测试库 `career_sim_qatest`（与 backend 的 `career_sim_test` 隔离，避免互相截断） |
| API | `python -m career_sim.api`，`127.0.0.1:8010`，`PLATFORM_PROVIDER_MODE=mock` |
| Worker | 由 `qa/e2e_joint_acceptance.py` 自行拉起/替换（故障注入用） |
| Web（路线 A） | vite dev，`VITE_API_MODE=live`，`/api` 代理到 `127.0.0.1:8010`，`http://127.0.0.1:5174` |
| Web（路线 B，已退役） | compose `--profile web`：nginx 静态产物 + `/api/v1` 同源反代到 `api:8000`，`http://127.0.0.1:8080`（compose 同源路线，随 Docker 停用退役） |
| 浏览器 | Chrome headless（`--headless=new`）+ CDP，Node 内置 WebSocket，无 playwright 依赖 |

两条同源路线当时都验证过（compose 路线已随 Docker 停用退役），**都不开放任意 CORS**：API 侧 `CORSMiddleware(allow_origins=[])`，
跨源 `Origin` 的写操作一律 `403 CSRF_TOKEN_INVALID` 且响应不带 `Access-Control-Allow-Origin`。

## 2. 质量门（全部实跑，退出码 0）

| 门 | 命令 | 结果 |
| --- | --- | --- |
| 契约 | `python contracts/tools/validate_contracts.py` | **0**（38 项检查 0 失败） |
| 内容 | `python content/tools/validate_content.py --self-test --check-fixture` | **0**（含 12 条负例自测、digest 一致） |
| 后端 lint | `ruff check src tests`（services/platform） | **0** |
| 后端类型 | `mypy`（services/platform） | **0**（62 文件） |
| 后端单元 | `python scripts/run-tests.py -m "not postgres"` | **218 passed / 1 skipped** |
| 后端 PG 集成 | `python scripts/run-tests.py -m postgres`（联调相关两个文件） | **36 + 7 passed**（真实 PostgreSQL） |
| 前端 lint | `pnpm --dir apps/web lint` | **0** |
| 前端类型 | `pnpm --dir apps/web typecheck` | **0** |
| 前端构建 | `pnpm --dir apps/web build` | **0**（5.80s，ECharts 按需分块） |
| compose 配置（已退役，不再适用） | `docker compose -f infra/docker-compose.yml config --quiet` | **0** |

## 3. 全链路（单测试者，API 级）

`注册 → 同意×2 → GET /me → 目录 → 详情 → 建会话 → 6 轮文字作答 → 提交 → 异步评分 →
报告 → 脱敏导出 → 历史 → 进度 → 注销 → 再登录 → 删除会话 → 删除账号`

实测关键回执：

- 阶段推进：`impact_ack, impact_ack, deadline_probe, options_compare, next_update, next_update`
  （与 scenario.c01.v3.json 的确定性 advance 规则一致；第 6 轮后 `ordinal=7 > maxCompletedTurns=6`，
  服务端拒绝新轮并保留提交按钮）。
- 报告：`quality=complete`，11 条绑定指标全部 `observed`，每条都带
  `utteranceId/segmentId/quote/startCp/endCp`；维度分 D1–D6 均为 75.0，综合分 75.0；
  覆盖率 `required 6/6`，`insufficientCoverage=false`。
- 刷新恢复：整页重载后 `phaseCode=next_update`、`completedTurns=6`、
  `allowedActions=[view_status, create_turn, submit, abandon, delete_session]`（服务端口径）。
- 删除：会话删除后 `GET /sessions/{id}` → 404；账号删除后 `GET /me` → 401。

## 4. 「首个联合验收」逐条结论

| # | 契约要求（docs/delivery-and-study.md §1） | 结果 | 证据 |
| --- | --- | --- | --- |
| 1 | 两名测试者分别完成 C01 | **通过** | 两名合成账号各自跑完 6 轮 + 提交 + 报告 |
| 2 | 各自只能打开自己的证据，无法访问对方报告 | **通过** | A 访 B 的会话/报告/导出均 **404**（不暴露对象存在）；B 访 A 报告 **404**；两人报告引文集合**无交集**（`quotes_a ∩ quotes_b = ∅`）；报告与导出中不出现对方账号名 |
| 3 | 同一提交重试不产生重复报告 | **通过** | 同 `Idempotency-Key` 重放 → 逐字节相同回执；换键再提交 → `409 SUBMIT_NOT_ALLOWED`；查库 `reports=1, snapshots=1, samples=2`（`UNIQUE(snapshot_id)` 兜底） |
| 4 | 模拟模型超时后状态可见 | **通过** | 注入 `judge=timeout:99`：会话进入 **`SCORE_FAILED`**；`GET /report` → `409 REPORT_NOT_READY` 且 `retryable=true`；期间库中 `reports=0`（**不误报成功、不用假分冒充**）；恢复健康 Worker 后 `retry-score` → 202 且 `snapshotId` 与原快照**相同**，最终仍只有 1 份报告 |
| 5 | 用一条错引证明它不能成为报告证据 | **通过** | QA 替身评审把 D4.3 的短引换成句段内不存在的错引 → 服务端 `verify_judge_criteria` 拒收（`quote_not_unique`）→ D4.3 `not_observed`、**无任何证据锚点**、库中 `evidence_spans=0`；D4 维度分只用已观察到的绑定行为（`observedCriteria` 由 2 降为 1）；拒收记录留档于 `assessment_samples.parsed.rejected`（可审计） |
| 6 | 刷新恢复当前阶段 | **通过** | API 级：新客户端（仅 cookie）重开会话，阶段/进度/`allowedActions` 与服务端一致；**浏览器级**：第 3 轮后 `location.reload()`，恢复到「已完成 3 / 6」且当前阶段为「提问确认截止」 |

## 5. 联调缺陷（发现 → 修复）

### D1（P0，前端）live 模式下**任何会话都创建不了**：CSRF token 缓存不随会话轮换失效

- **现象**：真实 Chrome + 真实 FastAPI，访客登录后点「开始文字练习」→
  `POST /api/v1/sessions` → **403 `CSRF_TOKEN_INVALID`「请求来源不受信任」**，页面报错，
  live 模式全流程中断。
- **根因**：`apps/web/src/api/client.ts` 把 CSRF token 缓存在模块级变量里，而注册/登录/访客/注销
  都会**轮换会话令牌**；服务端 token 是 `<seed>.<hmac(sessionTokenHash, seed)>`，与当前会话绑定，
  旧 token 立即失效。mock 模式不校验绑定关系，所以此前从未暴露。
- **修复**：`register/login/guest/logout` 后调用 `resetCsrf()`，下次写操作重新
  `GET /auth/csrf`（与浏览器读 `csrf_token` cookie 的语义一致）。
- **回归**：`qa/browser_e2e.mjs`（两条同源路线各跑一遍，43 项断言）。

### D2（P0，前端 dev 代理）vite 代理改写 Host，导致 API 同源校验永远失败

- **现象**：同一 403，但错误信息是「请求来源不受信任」——来自 `is_same_origin()`，
  不是 token 验签。
- **根因**：`vite.config.ts` 的 proxy 用了 `changeOrigin: true`，把 `Host` 改写成目标
  （`127.0.0.1:8010`），而浏览器带来的 `Origin` 是 `http://127.0.0.1:5174`，两边永不相等。
  生产/桌面同源入口本来就转发原始 `Host`，所以只有 dev 代理路线会踩到。
- **判定实验**：同一会话下 `Origin=127.0.0.1:5174 + Host=127.0.0.1:8010` → 403；
  `Origin=127.0.0.1:5174 + Host=127.0.0.1:5174` → 201。
- **修复**：`changeOrigin: false`（并在配置里写明理由）。

### D3（P1，后端）`contracts_path` 仓库根下标写错，只有 cwd 恰为仓库根时才找得到契约

- **现象**：`cd services/platform && python scripts/run-tests.py` → 4 个 `test_cli.py` 用例失败：
  「找不到 contracts/ 目录」。而 `make test` / `make api` / `make worker` / `scripts/smoke.py`
  都在该目录下跑。
- **根因**：`contracts_path.py` 把仓库根写死成 `parents[3]`，实际本文件在
  `services/platform/src/career_sim/`，仓库根是 `parents[4]`。
- **修复**：改为**逐级向上**搜索（对源码树与安装布局都成立），并新增
  `services/platform/tests/test_contracts_path.py`（5 个用例）守住两种 cwd。

### D4（P1，契约/后端）枚举漂移使后端单测套件红掉

- **现象**：`test_enums_contract.py` 两条失败：`JudgeRejectionReason` 少一个值；
  `schemaVersion` 断言写死 `1.0.0` 而契约已升 `1.1.0`。
- **根因**：`contracts/enums.json` v1.1.0 新增 `quote_not_in_segment`（把「短引在句段内
  出现 0 次」与「出现 ≥2 次」分成两类拒收原因），`career_sim/enums.py` 与测试没跟上。
- **已修**：`enums.py` 补齐该值（顺序与契约一致）；测试改为校验语义化版本而非写死版本号。
- **留给 backend 的后续**（本次未做，避免越权改评分语义）：`domain/evidence.py` 目前把
  「0 次」和「≥2 次」都映射成 `QUOTE_NOT_UNIQUE`；要按契约三分，需要
  `textutil.find_unique_quote` 返回匹配次数并分流，见 §7 已知问题 K3。

### 附带修复（部署面；compose 路线已随 Docker 停用退役）

compose 声明了 `web` 服务但仓库里**没有 `apps/web/Dockerfile`**，`./infra/up.sh --with-web`
必然构建失败。已补 `apps/web/Dockerfile`（node 构建 → nginx 同源反代）+ `apps/web/nginx.conf`，
并把 web 的构建上下文改为仓库根（mock 数据要读 `contracts/fixtures`），`.dockerignore`
不再排除 `apps`。实测 `--profile web up -d --build` 成功，`http://127.0.0.1:8080/` 与
`/api/v1/scenarios`、`/healthz` 均 200。

## 6. 本机实跑明细

```text
python contracts/tools/validate_contracts.py                              → 0（38 项 0 失败）
python content/tools/validate_content.py --self-test --check-fixture      → 0
ruff check src tests                                                      → 0
mypy                                                                      → 0（62 文件）
run-tests.py -m "not postgres"                                            → 218 passed / 1 skipped
run-tests.py -m postgres services/platform/tests/test_api_contract.py     → 36 passed（真实 PostgreSQL）
run-tests.py -m postgres tests/test_scoring_pipeline.py test_report_endpoints.py → 7 passed
pnpm --dir apps/web lint / typecheck / build                              → 0 / 0 / 0
python qa/e2e_joint_acceptance.py --base http://127.0.0.1:8010            → 119/119
node qa/browser_e2e.mjs http://127.0.0.1:5174                             → 41/41（dev 代理）
node qa/browser_e2e.mjs http://127.0.0.1:8080 --shots …/shots-compose     → 42/42（compose 同源，路线已退役）
```

> PG 集成测试用的是**独立库** `career_sim_qatest`（`PLATFORM_TEST_DATABASE_URL`），
> 避免与 backend 并行的 `career_sim_test` 互相截断。全量 PG 套件（89 例）由 backend
> 在 t12 中复跑，本文只跑与联调最相关的两个文件（HTTP 契约 36 例 + 评分/报告 7 例）。

截图（`.local/verification/qa/`）：`shots/`（dev 代理）与 `shots-compose/`（compose 同源，路线已退役）各 7 张
（详情页、练习页、刷新后、报告就绪、报告证据高亮、历史页）。

## 7. 已知问题与取舍（如实记录）

| # | 问题 | 影响 | 处置 |
| --- | --- | --- | --- |
| K1 | `insufficientCoverage` 判定公式（`required_observed < required and completed_turns*2 < max_completed_turns`）契约未给公式，由 backend 实现并待 expert 归档 | 只影响 `quality=insufficient` 的标注口径，不影响本次验收（本轮覆盖率 6/6，为 `complete`） | 已由 t13 跟进归档；本次不重复 |
| K2 | mock 评审默认把**所有**指标的证据都指向第一条作答的第一个句段 | 合成数据的局限，不影响真实性验证 | 已由 content 的 9 组样例覆盖更多形态；真实供应商接入后自然消解 |
| K3 | `domain/evidence.py` 未按契约区分 `quote_not_in_segment`（0 次）与 `quote_not_unique`（≥2 次） | 监测粒度：两类不同缺陷被归成一类 | 本次只补齐枚举值；分流实现留给 backend（需改 `textutil.find_unique_quote` 语义） |
| K4 | 语音 `/turns/{id}/audio` 返回 `415` 占位（P0 文字纵切范围外） | 语音入口不可用（t7 历史状态） | **已解决（v0.1.1+）**：已支持音频上传、内置免配置本地 ASR/TTS 与可选 BYOK ASR，回归由 `qa/e2e_suite/run_e2e.py` 覆盖 |
| K5 | 首次 `/readyz` 耗时约 21s（`localhost` 解析 + 连接池首次建立），后续 2–4ms | 冷启动探测可能被判不健康 | 建议联调库连接串直接用 `127.0.0.1`；不改变产品默认值 |
| K6 | 容器内拉 `nginx` 需经镜像源（本机 Docker Hub DNS 被污染） | 只影响本机复现 | 已记录：`docker pull dockerproxy.com/library/nginx:1.27-alpine && docker tag … nginx:1.27-alpine`（compose 路线已随 Docker 停用退役，此问题不再适用） |
| K7 | vite dev server 在编辑器写配置文件的瞬间可能因 Windows 文件锁崩溃（`EBUSY` watcher） | 开发体验 | 环境问题，非产品缺陷；重启即可 |
| K8 | `career_sim_qa` / `career_sim_qatest` / `career_sim_test` 等联调库与 `.local/verification/qa/` 日志、临时 Chrome profile 未清理 | 本机卫生 | 已在交付清单中列出清理命令 |

## 9. 清理命令（本机卫生，按需执行）

```bash
# 临时 Chrome profile（浏览器联调产物）
rm -rf "$TEMP"/qa-chrome-*            # Windows: Remove-Item $env:TEMP\qa-chrome-* -Recurse -Force

# 联调库（本地 PostgreSQL）
psql -U postgres -c 'DROP DATABASE IF EXISTS career_sim_qa'
psql -U postgres -c 'DROP DATABASE IF EXISTS career_sim_qatest'
```

## 8. 复现方式

见 [README.md](README.md)。最短路径：
```bash
# 1. 起库 + API（联调库）
python -c "import sys; sys.path.insert(0,'services/platform/.deps'); \
import psycopg; psycopg.connect('host=127.0.0.1 port=5432 user=postgres password=postgres', autocommit=True).cursor().execute('CREATE DATABASE career_sim_qa')"
PLATFORM_DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/career_sim_qa \
PLATFORM_CONTRACTS_DIR=$PWD/contracts PYTHONPATH=services/platform/src python -m career_sim.cli bootstrap
PLATFORM_DATABASE_URL=postgresql+psycopg://postgres:postgres@localhost:5432/career_sim_qa \
PLATFORM_CONTRACTS_DIR=$PWD/contracts PYTHONPATH=services/platform/src \
  python -m career_sim.api &          # 127.0.0.1:8010

# 2. 联合验收（脚本自建邀请码、自拉 Worker）
PYTHONPATH=services/platform/src python qa/e2e_joint_acceptance.py --base http://127.0.0.1:8010

# 3. 浏览器
VITE_API_MODE=live VITE_API_PROXY_TARGET=http://127.0.0.1:8010 pnpm --dir apps/web dev &
# ↑ 历史命令：Vue 版 apps/web 已下线；现行做法是启动桌面应用
# （Tauri 壳 → supervisor 同源服务 UI 与 /api/v1，端口见 runtime.json）
node qa/browser_e2e.mjs http://127.0.0.1:5173
```
