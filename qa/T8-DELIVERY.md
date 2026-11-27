# t8 测试补齐、部署演练与交付清单 — 交付记录

**执行人**：qa　**日期**：2026-11-22　**任务**：t8（测试补齐 / 部署演练 / 交付清单）
**结论**：四项交付全部完成；测试套件全绿（单元 226 passed、PG 集成 117 passed）；
空环境按文档可复现；交付清单逐项可勾验；已知限制如实写入根 README。

---

## 1. 自动化测试补齐（pytest）

新增 3 个测试文件、**21 个用例**，全部走真实 PostgreSQL + TestClient（不放水）：

| 文件 | 用例 | 覆盖的不变量 |
| --- | --- | --- |
| `services/platform/tests/test_invariants_pg.py` | 10 | 入场锁版本（快照记 release/rubric/prompt/policy 版本）、旧会话在新版本发布后仍按原快照走完、客户端不能传 `ownerId`/`principalId`（422）、**同键重放优先于旧版本检查**、**一次提交只生成一份报告**（换键 409 + 并发双提交）、同意撤回后不阻塞读/删、迁移两次 upgrade 为 no-op、seed 幂等 |
| `services/platform/tests/test_deletion_pg.py` | 4 | 删除会话立即隐藏 + 作业取消、账号删除留下**隐私请求水位**、**删除竞态**（迟到扮演结果写回被 `LeaseLostError` 拒绝）、租约过期写回被拒 |
| `services/platform/tests/test_validator_gates.py` | 7 | 两个校验器以子进程方式进门（与人工跑同一条代码路径）、负例自测必须报错、digest 一致、逐个 golden fixture 对照 Schema、fixtures 目录无孤儿 |

另外把 `contracts` marker 注册进 `services/platform/pyproject.toml`。

**实跑**：

```text
run-tests.py -m "not postgres"   → 226 passed / 7 skipped / 117 deselected
run-tests.py -m postgres         → 117 passed / 0 failed（8 分 31 秒，真实 PostgreSQL）
ruff check src tests research    → All checks passed
mypy                             → Success: no issues found in 62 source files
```

> PG 用的是**独立库** `career_sim_qatest`（`PLATFORM_TEST_DATABASE_URL`），
> 不碰 backend 正在用的 `career_sim_test`。
> 6 个 skipped 是 `jsonschema` 未安装时的 fixture↔Schema 校验（`importorskip` 优雅跳过，
> 装上是 7 个全跑）。

### 顺带发现并登记的 1 个契约↔实现缺口

`test_invariants_pg.py::test_existing_session_survives_new_release_version` 用
**`xfail(strict=True)`** 钉住：契约 docs/domain-and-api.md §4 要求「版本已换 → 409
`RELEASE_CHANGED`」，但 `usecases/training.create_session` 只校验 releaseId 存在、
stable_key 匹配且仍 published——同一 stable_key 的旧版本（仍 published）依旧能建会话。
前端总是用目录返回的最高版本 releaseId，故实际不可见。backend 补上校验后该例会变
XPASS 从而失败，提醒把断言翻成正向。**未越权改 backend 代码。**

## 2. 浏览器端到端（真实 Chrome + CDP，零第三方依赖）

新增 `qa/browser_keyboard_a11y.mjs`，**38/38 通过**（compose 同源路线 8080；该路线已随 Docker 停用退役，数字为历史记录）：

| 验收项（docs/delivery-and-study.md §3） | 结果 | 证据 |
| --- | --- | --- |
| 纯键盘（无鼠标）完成一次 C01 练习并提交 | 通过 | 全程只发 `Input.dispatchKeyEvent`；焦点顺序：`main#main → a«使用邀请码注册» → a«登录» → button«以访客身份开始»`；6 轮均「Tab 聚焦 `#answer` → 打字 → Ctrl+Enter 提交 → 终态」 |
| 键盘 | 通过 | 各页面关键按钮均可 Tab 到达并回车激活；码点计数器随输入更新（66 / 1500） |
| 颜色外提示 | 通过 | `mark.evidence-mark` 计算样式：`text-decoration: underline 2px` + `box-shadow 0 0 0 2px` + `::after content="证据"` |
| 图表等价文本 | 通过 | `<caption>维度得分表（雷达图等价数据，0–100）</caption>` + 5 列表头 + 6 行维度 |
| 拒权不断文字 | 通过 | 全流程 `getUserMedia` 调用次数 = **0**；语音入口为 `disabled + aria-disabled="true"` 的占位按钮 |
| 卫生 | 通过 | 无未捕获页面异常、同源 API 无 4xx/5xx |

复现：`node qa/browser_keyboard_a11y.mjs http://127.0.0.1:5173`（原 compose 同源 8080 路线已随 Docker 停用退役）

## 3. 部署演练

> **2026-11-23 注**：本节记录的 `infra/rehearse.sh` 与 compose 同源验证随 Docker 停用已退役
> （`infra/` 已删除）。现行「空库可复现」路径：`make -C services/platform bootstrap` +
> `python services/platform/scripts/smoke.py --migrate --seed`（SQLite 亦可）+
> `/healthz`、`/readyz` 探活。下列内容为 t8 当时的历史记录。

新增 `infra/rehearse.sh`（6 步断言，任一步失败即非零退出）与演练记录
`.local/verification/qa/deployment-rehearsal-t8.md`：

```text
down -v → up -d --build（含 web profile）→ 等 db/api/worker/web healthy
→ 第二次 bootstrap 必须幂等（created=0 existing=6）
→ 同源验证：8080/ 200、8080/api/v1/scenarios 200、8080/healthz 200、8000/healthz|readyz 200
→ 打印删除水位 SQL（恢复演练先回放）
```

备份/恢复：目标与当前落地状态逐条列在演练记录里（每日加密逻辑备份/滚动 7 天 = **未配置**；
「恢复先回放删除水位」= **已有可执行检查**；RPO/RTO = **未验证**，不宣称为已达成）。

`.env.example` 与运维说明已核对并在 `infra/README.md` 补齐（含 `rehearse.sh` 用法）；
两者随 Docker 停用已删除（2026-11-23），现行运维说明见 `services/platform/README.md`。

## 4. research/ 骨架（无数据文件）

- `research/metrics.py`：Cronbach's α、ICC(A,1)、ANCOVA 效应量 d、覆盖率/弃权率，
  **仅标准库**，`--self-test` 全过（含「两组平行 → d=0」「对照组不动/实验组 +2 →
  组效应恰为 2」两个解析解对照）。输入是已去标识的 CSV，不接平台数据库。
- `research/analysis_plan.md`：预注册分析口径（主结局、校正、缺失处理、偏离登记、
  可复算链）与数据边界。
- `research/README.md`：用法与边界声明（α 若被专家认定为形成式清单，必须**事前**
  约定替代验收，不得测后改口；不把相关系数当 ICC）。

## 5. 交付清单（逐项可勾验）

| 项 | 状态 | 证据 |
| --- | --- | --- |
| README 快速开始（一条命令起全栈） | ✅ | 根 `README.md`：`./infra/up.sh --with-web` + 5 条 curl 验证（该 compose 起法已退役；现行起法为 `pnpm --dir apps/desktop tauri dev`） |
| 版本清单 | ✅ | `VERSION.md`：组件版本 / 已交付能力 / 复现命令 / 变更登记 |
| 已知限制如实写入 README | ✅ | 根 `README.md`「已知限制」8 条（mock≠真实双模型、单题≠18 题、语音 415、拒收三分待 t14、版本已换未强制、无 HTTPS/备份/监控、~~环境侧两项~~→桌面分发说明、可选死代码；第 7 条已于 2026-11-23 改写，计数仍为 8 条） |
| 测试套件全绿 | ✅ | 单元 226 passed / PG 117 passed / ruff 0 / mypy 0 |
| 空环境按文档可复现 | ✅ | `./infra/rehearse.sh`（已退役；现行 `make -C services/platform bootstrap` + `scripts/smoke.py`）；演练记录见 `.local/verification/qa/deployment-rehearsal-t8.md` |
| 浏览器端到端（键盘/外提示/等价文本/拒权） | ✅ | `qa/browser_keyboard_a11y.mjs` 38/38 |
| research 骨架（无数据文件） | ✅ | `research/` 三个文件 + `--self-test` 通过 |

## 6. 已知问题与取舍（本次新增/更新）

| # | 问题 | 处置 |
| --- | --- | --- |
| N1 | 「版本已换」未强制（契约 409 vs 实现接受旧版本） | `xfail(strict=True)` 钉住 + 根 README 已知限制第 5 条；待 backend |
| N2 | `jsonschema` 未安装时 6 个 fixture↔Schema 用例 skip | `importorskip` 优雅跳过；装上 `.[dev]` 即全跑 |
| N3 | PG 全量套件 8 分 31 秒（t12 提速前量级） | 可接受；t12 落地后应进一步下降 |
| N4 | 完整备份/恢复演练未做（无备份设施） | 演练记录里如实标注「未验证」，不宣称为已达成 |
| N5 | `read_csrf_token` 可选死代码 | 根 README 已知限制第 8 条；清理由 backend 决定 |
