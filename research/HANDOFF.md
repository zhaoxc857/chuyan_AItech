# qa-research 最新交接（2026-11-27，提交前会话 GET 断连后的资源清理小步）

## 本步计划与源码实现

1. 已完成：核对提交前 GET 的资源归属及既有覆盖，受控复现后确认缺口。
2. 已完成：只保护原 client 的这一处 GET，复用清理，保留主异常且不重试。
3. 收尾验证：更新 QA 说明及本交接；文档定稿后重跑匹配回归与范围/编码/残留审计。
   本小步完成即交接，不追加第二项开发；整体 **status=continue**。

- 本副本真实起点 HEAD **`0daf26f`**，开始时工作树干净。下方 `8484b69` 等起点、
  “本轮”、通过数及下一步属于历史副本，不继承为当前起点或本次实测。
- 确认的是 **QA 脚本资源交还前的异常收尾缺口**：注册回执为 201，sessionId 已知，
  六轮作答及独立客户端刷新恢复均成功；原 client 提交前读取会话异常时，run_full_chain
  尚未返回 tester，调用方没有该账号清理句柄。不是实际后端删除或数据库泄漏证据。
- 只给“提交”注释后的 `client.request("GET", f"/api/v1/sessions/{session_id}")`
  加普通异常保护。固定记录“提交前读取会话异常”与“原始异常已隐藏”；仅 registered
  为真时，用**原 client**及已知 sessionId 调用 cleanup_tester 一次。清理异常只另记
  “提交前会话读取失败后的清理异常”及固定脱敏证据，bare raise 保留原读取异常对象。
- 复用既有刷新 CSRF、读取最新 revision、DELETE 会话/确认 404、DELETE 账号/确认 401。
  keep_account=True 不跳过交还前补偿；不重试读取、不进入提交，不假造 tester 或报告。
  不改成功路径、刷新恢复保护、cleanup_tester、main()/双账号清理、产品或研究算法。
- 新增 **3 个 unittest 方法、18 个 subTest 子场景**，子场景不计为独立测试方法：
  - request/getresponse/read 三阶段 ×两种 keep_account：6。
  - 三阶段 ×会话/账号 DELETE 的 getresponse 伴随故障：6。
  - CLI 三阶段 ×正常/账号 DELETE 响应伴随故障：6。
  不重复刷新恢复故障矩阵，不宣称覆盖全部清理组合。
- 保留真实 ApiClient 构造/请求、JSON、Cookie、Origin、CSRF、非空独立幂等键与 If-Match。
  观察器调用原方法，只替换 HTTP/数据库/Worker 外部边界。核对刷新恢复由独立 cookie
  副本客户端成功完成，随后故障读取及全部清理由原 client 发起；清理只更新原 client
  的 CSRF，副本旧 token 不变。精确请求尝试/已处理序列证明没有重试或后续提交。
- 故障前六轮均 COMPLETE、会话 OPEN、revision **7**、六个 turn 幂等键；会话清理
  DELETE 使用最新 If-Match 7，账号 DELETE 没有 If-Match，清理幂等键独立非空。
- 核对 cleanup 一次、原异常身份、固定脱敏、故障连接先关闭再清理、每连接关闭一次。
  CLI 返回 1，健康 Worker 替身最后停止一次，stop 时活动异常仍为原读取异常；后续
  场景不运行，不构造真实数据库引擎。
- 仅修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  与本交接；不改 BYOK、依赖、架构、根计划或其他泳道。不暂存、提交、推送或修改
  Git 历史，实际终态以本轮范围审计为准。

## 开发过程（不列入终态 checks）

1. 先新增回归；修复前主方法实跑 **6 个 subTest 失败、0 errors、0 skips**，退出码 1。
   六项均为 cleanup_tester 应调用一次而实际零次；确认后才加局部保护。
2. 修复后定向 **5 项通过**；文档更新前全量 QA **178**、research 同一套 **139**、
   Node 离线 **192** 和 metrics 自检均通过。文档定稿后再执行下列终态验证，不以
   修改前失败或文档更新前通过替代最终 checks。
3. 本步没有修改研究计算或重新实施历史轮询/刷新保护；历史副本的枚举和断言调整
   不是本次调试问题。

## 本次实测与终态验证

定向五项含新增三个方法及既有正常全链路/CLI 两项，均包含在全量 QA 中，不另累计。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_pre_submit_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_pre_submit_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_pre_submit_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

| 检查 | 本次实跑口径（文档定稿后按同一命令重跑） |
| --- | --- |
| 上述定向回归 | **5 项通过**，新增 3 项含 18 个子场景 |
| 全量 QA unittest（下方受限目录联合验证包装） | **178 项通过**，原 175 加新增 3，无失败或跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 重复累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌算式自检通过 |
| `node --unhandled-rejections=strict --test-reporter=spec --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 既有离线 **192 项通过**，无失败或跳过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、Python
临时目录缓存与 PG 启动器 ROOT 限制在 `research/.offline-checks-*`，禁用字节码、pytest
缓存及第三方插件自动加载，退出自动清理。QA 使用受控 HTTP/数据库/Worker 外部边界，
不启动真实 PostgreSQL。文档定稿后重跑以上验证、允许目录 Python AST/MJS 语法及
Windows 空白 `git -c core.whitespace=cr-at-eol diff --check`；审计 HEAD、修改范围、
暂存/未跟踪/忽略文件、UTF-8/BOM/EOF 及临时残留。最终命令和结果见本轮结构化 checks；
修复前复现失败不列入其中，历史通过数不作本次验收。

## 边界、人工事项与下一会话

1. 本小步完成即交接，整体 **status=continue**。下一会话可先只读核对首次提交 POST
   的资源归属、请求可能已生效时的异常收尾及既有覆盖，再选一个受控场景复现后决定
   是否修复；该方向**尚非本步确认的新缺陷**。不重复本步 GET 矩阵，不扩展通用清理框架。
2. 仅保护提交前 GET 请求本身；普通 HTTP 错误、响应字段解析、后续提交/评分/报告/
   导出、第二账号本段故障与 A 清理组合、未确认注册本段专项、KeyboardInterrupt/
   进程终止未新增覆盖，不宣称完整生命周期已覆盖。
3. cleanup_tester 的 CSRF 在 try 外，失败不会继续删除；其余沿用既有 finally。
   伴随清理故障只选会话/账号 DELETE 的 getresponse；不补记未收到的删除回执或未
   执行的 404/401 确认。补偿不保证总成功。
4. 会话替身只设置 deleted，账号 DELETE 仅撤销登录态，accounts/sessions 记录仍
   保留。测试仅证明请求、API 可见性、异常优先及连接释放，**不证明数据库物理删除
   或级联清除**，不构成真实端到端、真实模型、生产或研究验收。
5. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究。未使用业务数据库、真实作答/评分/研究数据、真实
   密钥或付费服务；未启动额外 agent/后台守护/长期服务，未发布、申请或对外发消息，
   未联系专家或增加账号规避限流。
6. 专家测量结构、C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工证据。
   继续只改 qa/research，临时文件限允许目录并清理；不操作副本外业务数据库或文件，
   不改根 docs/AUTOPILOT_*、根 .bat 或 tools/claude-continuity；外部调度器负责并发与新会话。

---

以下为**历史交接**；起点、通过数及下一步只属于对应历史副本。

# qa-research 历史交接（2026-11-27，刷新恢复 GET 断连后的资源清理小步）

## 本步计划与源码实现

1. 已完成：只读核对刷新恢复 GET 的资源归属及既有覆盖，受控复现后再决定修复。
2. 已完成：只保护新客户端的一处恢复 GET，复用原 client 的清理，保留主异常且不重试。
3. 收尾验证：更新 QA 说明及本交接；文档定稿后重跑匹配回归与范围/编码/残留审计。
   本小步完成即交接，不追加第二项开发，整体 **status=continue**。

- 本副本真实起点 HEAD **`8484b69`**，开始时工作树干净。下方 `cdeff8e` 等起点、
  “本轮”、通过数及下一步属于历史副本，不继承为当前起点或本次实测。
- 确认的是 **QA 脚本资源交还前的异常收尾缺口**：注册回执为 201，sessionId 已知，
  六轮作答均已完成，但刷新恢复 GET 异常时 run_full_chain 尚未返回 tester，调用方
  没有本账号的清理句柄。不是实际后端删除失败、数据库泄漏或真实端到端证据。
- 只给 `refreshed.request("GET", f"/api/v1/sessions/{session_id}")` 加普通异常保护。
  固定记录“刷新恢复会话请求异常”与“原始异常已隐藏”；仅 registered 为真时，
  以**原 client**和已知 sessionId 调用 cleanup_tester 一次，而非使用 cookie 副本客户端。
  伴随清理异常只记录“刷新恢复会话请求失败后的清理异常”及固定脱敏证据；bare raise
  保留原刷新异常对象。不重试恢复、不重复作答、不继续提交或后续验收。
- 复用清理的刷新 CSRF、读取最新 revision、DELETE 会话/确认 404、DELETE 账号/确认
  401。keep_account=True 不让交还前资源跳过补偿；不假造完整 tester 或报告，不改
  成功路径、已有 GET/POST/轮询保护、cleanup_tester、main()/双账号清理或研究算法。
- 新增 **3 个 unittest 方法、18 个 subTest 子场景**，子场景不计为独立测试方法：
  - request/getresponse/read 三阶段 ×两种 keep_account：6。
  - 三阶段 ×会话/账号 DELETE 的 getresponse 伴随故障：6。
  - CLI 三阶段 ×正常/账号 DELETE 响应伴随故障：6。
  不重复上一小步首/末轮轮询矩阵，不宣称覆盖所有清理故障组合。
- 保留真实 ApiClient 构造、请求实现、JSON、Cookie、Origin、CSRF、独立非空幂等键和
  If-Match；构造/请求观察器调用原方法，只替换 HTTP/数据库/Worker 外部边界。精确
  请求序列验证：准备由原 client 执行，恢复 GET 由新客户端执行，清理全部由原 client
  执行；两个客户端及 cookie 字典不同，清理更新原 client 的 CSRF，不改副本旧 token。
- 三阶段恢复故障前六轮作答均已成功：会话 OPEN、revision **7**、六个 turn 全部
  COMPLETE、六个作答幂等键。清理会话 DELETE 用最新 If-Match 7，账号 DELETE 无
  If-Match；刷新 CSRF 后 Cookie 仍属于原注册账号，清理幂等键独立非空。
- 核对精确请求尝试/已处理序列、原异常身份、固定脱敏输出、cleanup 一次、故障连接
  先关闭再清理与每连接关闭一次。CLI 返回 1，健康 Worker 替身最后停止一次，stop
  时活动异常仍是原恢复异常；后续场景不调用，不构造真实数据库引擎。
- 只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  和本交接；不改产品、BYOK、依赖、架构、根计划或其他泳道。未暂存、提交、推送或
  修改 Git 历史，实际 HEAD/修改范围以终态审计为准。

## 开发过程（不列入终态 checks）

1. 先新增回归，修复前实测 **1 个方法、6 个 subTest 失败、0 errors、0 skips**，退出码
   1。全部失败均为 cleanup_tester 应调用一次而实际零次；确认后才加窄保护。
2. 修复后定向五项通过；文档更新前已实跑全量 QA **175**、research 同一套 **139**、
   Node **192** 和 metrics 自检，均通过。随后补强客户端身份/请求归属观察断言，仍
   调用真实 ApiClient 实现。文档定稿后重新执行下列终态验证，不沿用补强前结果。
3. 历史交接中 PENDING/ROLE_PENDING 校正、DELETE 响应断连断言纠正属于先前小步，
   本步没有重复实施或把它们列作本次调试问题。

## 本次实测与终态验证

定向五项包含新增三个方法及既有正常全链路/CLI 两项，全部包含在全量 QA，不另累计。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_refresh_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_refresh_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_refresh_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

| 检查 | 本次实跑口径（文档定稿后按同一命令重跑） |
| --- | --- |
| 上述定向回归 | **5 项通过**，新增 3 项含 18 个子场景 |
| 全量 QA unittest（下方受限目录联合验证包装） | **175 项通过**，原 172 加新增 3，无失败或跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 重复累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌算式自检通过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 既有离线 **192 项通过**，无失败或跳过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、Python
临时目录缓存及 PG 启动器 ROOT 均限制在 `research/.offline-checks-*`，禁用字节码、
pytest 缓存及第三方插件自动加载，退出自动清理。QA 使用受控 HTTP/数据库/Worker
外部边界，不启动真实 PostgreSQL。文档定稿后重跑上表、允许目录 Python AST/MJS
语法及 Windows 空白 `git -c core.whitespace=cr-at-eol diff --check`；审计 HEAD、修改
范围、暂存/未跟踪/忽略文件、UTF-8/BOM/EOF 和临时残留，最终命令及结果见本轮结构化
checks。历史通过数不是本次验收，修复前复现失败也不填入终态 checks。

## 边界、人工事项与下一会话

1. 本小步完成即交接，整体 **status=continue**。下一会话先只读核对提交前读取会话
   GET 的资源归属、传输异常与既有覆盖，再选一个受控场景复现后决定是否修复；
   该方向**尚非本步确认的新缺陷**。不重复本步刷新矩阵，不扩展通用清理框架。
2. 仅保护恢复请求本身；普通 HTTP 错误、恢复响应字段解析、提交/评分/报告/导出、
   退出/重新登录的其他异常、第二账号本段故障与 A 清理组合、未确认注册本段专项、
   KeyboardInterrupt/进程终止未新增覆盖，不宣称完整生命周期已覆盖。
3. cleanup_tester 的 CSRF 在 try 外，失败不会继续删除；会话读取/删除/确认失败后，
   仍按既有 finally 尝试账号删除。本步伴随清理故障只选会话/账号 DELETE 的
   getresponse；不补记未收到的回执或未执行的 404/401 确认为成功，补偿不保证总成功。
4. 会话替身仅设置 deleted 并让普通 GET 返回 404，账号 DELETE 只撤销登录态，
   accounts/sessions 记录仍保留。测试只证明请求、API 可见性、异常优先与连接释放，
   **不证明数据库物理删除或级联清除**，更不是研究统计、真实模型或生产验收。
5. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究。未用业务数据库、真实作答/评分/研究数据、真实
   密钥或外部付费服务，未启动额外 agent/后台守护/长期服务，未发布、申请或对外发
   消息，未联系专家或增加账号规避限流。
6. 专家测量结构、C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工证据。
   工程通过不能替代研究达标。继续只改 qa/research，临时文件限允许目录并清理；
   不操作副本外业务数据库或文件，不改根 docs/AUTOPILOT_*、根 .bat 或
   tools/claude-continuity，不读取/落盘供应商密钥；外部调度器负责并发与新会话。

---

以下为**历史交接**；起点、通过数及下一步只属于对应历史副本。

# qa-research 历史交接（2026-11-27，turn 轮询 GET 断连后的资源清理小步）

## 本步计划与源码实现

1. 已完成：只读核对 turn 轮询 GET 的资源归属和已有覆盖，先受控复现再决定修复。
2. 已完成：只保护 `_poll_turn()` 的 GET 请求，复用既有清理，保留主异常且不重试。
3. 收尾验证：更新 QA 说明及本交接；文档定稿后重跑匹配回归和范围/编码/残留审计。
   本小步完成即交接，不追加第二项开发，整体 status=continue。

- 本副本真实起点 HEAD **`cdeff8e`**，开始时工作树干净。下方 `7b6de26` 等起点、
  “本轮”、通过数及下一步均属历史副本，不继承为当前起点或本次实测。
- 确认的是 **QA 脚本资源交还前的异常收尾缺口**：注册回执为 201，sessionId 已知，
  作答 POST 已受理，但轮询 GET 断连时 `run_full_chain()` 尚未返回 tester，调用方
  没有该账号资源句柄。不是实际后端删除失败、数据库泄漏或真实端到端证据。
- 只给 `_poll_turn()` 内 `GET /api/v1/sessions/{id}/turns/{turnId}` 的 client.request
  加普通异常保护。固定记录“作答轮询请求异常”及“原始异常已隐藏”；仅 registered
  为真时，以当前 client 和 sessionId 调用既有 cleanup_tester 一次。伴随清理异常
  仅记录“作答轮询请求失败后的清理异常”及固定脱敏证据，bare raise 保留原异常对象。
- 清理刷新 CSRF，读取最新 revision，DELETE 会话/确认 404，DELETE 账号/确认 401。
  不重试已受理的作答或故障轮询，不继续后续验收。keep_account=True 不让交还前
  资源跳过清理；不假造报告或完整 tester，不改 poll_until、成功主路径、既有
  GET/POST 保护、main()/双账号清理、研究算法，不扩展通用清理框架。
- 新增 **3 个 unittest 方法、42 个 subTest 子场景**，不把子场景当独立测试方法：
  - 首轮/末轮 ×request/getresponse/read ×首次/先等待一次后轮询 ×两种 keep_account：24。
  - 首轮/末轮 ×三阶段 ×会话/账号 DELETE 的 getresponse 伴随故障（先等待一次）：12。
  - CLI 首轮 ×三阶段 ×正常/账号 DELETE 响应伴随故障（先等待一次）：6。
  不重复上一小步 POST 矩阵，也不宣称覆盖所有轮次与清理故障组合。
- 保留真实 ApiClient、JSON、Cookie、Origin、CSRF、独立非空幂等键及清理 If-Match。
  pending 场景只改响应副本为契约内 ROLE_PENDING，不改已处理 turn 的替身存储；
  虚拟 monotonic/sleep 保留真实 poll_until 循环，断言先等待一次 1 秒，无真实等待。
- 核对精确请求尝试/已处理序列、cleanup 一次、原异常身份、固定脱敏输出、不重试或
  继续作答/提交、每连接关闭一次且故障连接先关闭再清理。CLI 返回 1，健康 Worker
  替身最后停止一次，stop 时活动异常仍为原轮询异常；后续场景不执行，不构造数据库引擎。
- 三阶段轮询故障发生前 POST 都已成功，turn/幂等键数为 completed + 1，revision 为
  completed + 2；会话清理 DELETE 的 If-Match 必须用此最新 revision，不能用作答前
  旧版本。账号 DELETE 无 If-Match；刷新 CSRF 后 Cookie 仍属于原注册账号。
- 只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  和本交接；不改产品、BYOK、依赖、架构、根计划或其他泳道。未暂存、提交、推送或
  修改 Git 历史，实际 HEAD/修改范围以终态审计为准。

## 开发过程（不列入终态 checks）

1. 先新增主回归方法，修复前实测 **1 个方法、24 个 subTest 失败、0 errors、0 skips**，
   退出码 1。全部失败都是 cleanup_tester 应调用一次而实际零次；确认后才加窄保护。
2. 修复后定向五项曾通过；随后主动核对 `contracts/enums.json` 的 TurnState，将测试
   非终态由非契约值 PENDING 校正为 ROLE_PENDING。契约文件只读，未作修改；校正后
   重新运行定向五项通过，未沿用校正前结果。
3. 文档更新前已对定稿源码实跑全量 QA 172、research 同一套 139、Node 192 及 metrics
   自检，均通过。文档定稿后重跑下列终态验证，开发过程通过不替代最终 checks。

## 本次实测与终态验证

定向五项包含新增三个方法及既有正常全链路/CLI 两项，均包含在全量 QA 中，不另累计。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_turn_poll_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_turn_poll_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_turn_poll_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

| 检查 | 本次定稿验证口径 |
| --- | --- |
| 上述定向回归 | **5 项通过**，新增 3 项包含 42 个子场景 |
| 全量 QA unittest（下方受限目录联合验证包装） | **172 项通过**，原 169 加新增 3，无失败或跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 重复累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌算式自检通过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 既有离线 **192 项通过**，无失败或跳过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、Python
临时目录缓存和 PG 启动器 ROOT 限于 `research/.offline-checks-*`，禁用字节码、pytest
缓存及第三方插件自动加载，退出自动清理。QA 只使用受控 HTTP/数据库/Worker 等外部
边界，不启动真实 PostgreSQL。文档定稿后重跑上表、允许目录 Python AST/MJS 语法与
Windows 空白 `git -c core.whitespace=cr-at-eol diff --check`，审计修改范围、暂存/
未跟踪、UTF-8/BOM/EOF、临时残留及 HEAD；最终命令和结果见本轮结构化 checks。

## 边界、人工事项与下一会话

1. 本小步完成即交接，整体 **status=continue**。下一会话先只读核对刷新恢复会话 GET
   的资源归属、传输异常和已有覆盖，再选一个受控场景复现后决定是否修复。该方向
   **尚非本步确认的新缺陷**；不重复本步轮询矩阵，不扩展通用清理框架。
2. 仅保护轮询请求，不包裹回调 data_.get 或终态后的字段解析；普通 HTTP 错误、轮询
   超时、FAILED/DISCARDED 后续行为不变。刷新恢复、提交、评分轮询、报告/导出、
   退出/重新登录的其他异常、第二账号本段故障与 A 清理组合、未确认注册的本段专项
   组合、KeyboardInterrupt/进程终止未新增覆盖，不宣称完整生命周期已覆盖。
3. cleanup_tester 的 CSRF 在 try 外，失败不会继续删除；会话读取/删除/确认失败后，
   仍按既有 finally 尝试账号删除。伴随清理故障只选会话/账号 DELETE 的 getresponse；
   替身已处理不等于客户端收到回执，不补记未确认的删除/404/401 为成功。补偿不保证
   总成功，不扩展或重复清理六步骤故障矩阵。
4. 会话替身仅设置 deleted 并让普通 GET 返回 404，账号 DELETE 仅撤销登录态，
   accounts/sessions 记录仍保留。只证明请求、API 可见性、异常优先与连接释放，
   **不证明数据库物理删除或级联清除**，更不是研究统计或真实模型验收。
5. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究。未用业务数据库、真实作答/评分/研究数据、真实
   密钥或外部付费服务，未启动额外 agent/后台守护/长期服务，未发布、申请、对外发
   消息、联系专家或增加账号规避限流。
6. 专家测量结构、C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工证据，
   工程通过不能替代研究达标。继续只改 qa/research，临时文件限允许目录并清理，
   不操作副本外业务数据库或文件，不改根 docs/AUTOPILOT_*、根 .bat 或
   tools/claude-continuity，不读取/落盘供应商密钥；外部调度器负责并发与新会话。

---

以下为**历史交接**；起点、通过数及下一步只属于对应历史副本。

# qa-research 历史交接（2026-11-27，作答 POST 断连后的资源清理小步）

## 本步计划与源码实现

1. 已完成：只读核对作答 POST 的资源归属和现有覆盖，受控复现后才决定修复。
2. 已完成：只保护六轮循环中同一处作答 POST，复用既有清理，保留原异常，不重试作答。
3. 收尾：更新 QA 说明及本交接；文档定稿后重跑终态验证和范围/编码/残留审计。本小步
   完成即交接，不追加第二项开发，整体 status=continue。

- 当前副本起点 HEAD **`7b6de26`**，开始时工作树干净。下方 `c01a13c` 等 HEAD、
  “本轮”、通过数与下一步属于历史副本，不继承为本步起点或实测。
- 已核对原有测试覆盖作答前 GET 的异常，但没有作答 POST 专项覆盖。先用真实 ApiClient
  和 HTTPConnection 替身确认 **QA 脚本资源交还前的异常收尾缺口**：注册回执已为 201、
  sessionId 已知，而 POST 断连时 tester 尚未返回，调用方拿不到本账号资源句柄。
  不把此观察称为实际后端删除失败、数据库泄漏或真实端到端证据。
- `run_full_chain()` 仅给 `POST /api/v1/sessions/{id}/turns` 的 client.write 加普通
  异常保护。固定记录“作答请求异常”及“原始异常已隐藏”；仅本次注册回执为 201 时
  用当前 client 和已知 sessionId 调用既有 cleanup_tester 一次。伴随清理异常只另记
  “作答请求失败后的清理异常”及固定脱敏证据；bare raise 保留原始异常对象。
- 复用清理流程的刷新 CSRF、读取最新 revision、DELETE 会话/确认 404、DELETE 账号/
  确认 401。POST 可能已经生效，不用旧 revision 清理、不重试作答、不继续后续轮询。
  keep_account=True 不让交还前资源跳过清理；不假造报告或完整 tester，不改成功路径、
  原有 GET 保护、main()/双账号清理或研究算法，不重构通用生命周期框架。
- 新增 **3 个 unittest 方法、30 个 subTest 子场景**，子场景不计为独立测试方法：
  - 首轮/末轮 POST ×request/getresponse/read ×两种 keep_account：12。
  - 首轮/末轮 POST ×三阶段 ×会话/账号 DELETE 的 getresponse 伴随故障：12。
  - CLI 首轮 POST ×三阶段 ×正常/账号 DELETE 响应伴随故障：6。
  不重复上一小步六轮 GET 矩阵，也不宣称本步实测了全部六轮 POST 或全部清理故障组合。
- 保留真实 JSON、Cookie、Origin、CSRF、独立非空幂等键与 If-Match；核对精确尝试与
  已处理请求序列、作答载荷、cleanup 一次、原异常对象身份、输出脱敏、连接各关闭一次，
  且故障连接先关闭再清理。不重试、不追加轮询或提交/后续验收；CLI 返回 1，健康
  Worker 替身最后停止一次，stop 时活动异常仍为原 POST 异常，不构造数据库引擎。
- 主故障的 request 阶段在替身处理前，turn/幂等键数为 completed，revision 为
  `1 + completed`；getresponse/read 阶段在处理后，分别为 `completed + 1` 和
  `2 + completed`。清理会话 DELETE 的 If-Match 必须用后者对应的最新 revision；
  账号 DELETE 无 If-Match。清理刷新 token 后 Cookie 仍属于原注册账号。
- 只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  和本交接；不改产品、BYOK、模型、依赖、架构、根计划或其他泳道。未暂存、提交、
  推送或修改 Git 历史；实际 HEAD/范围以终态审计为准。

## 开发过程（不列入终态 checks）

1. 先新增回归再运行主方法，实测 **1 个方法、12 个 subTest 失败、0 errors、0 skips**，
   退出码 1。失败均为 cleanup_tester 应调用一次而实际零次；确认后才修改请求保护。
2. 修复后定向五项中，6 个伴随会话 DELETE 响应故障的断言误把响应丢失当成删除未处理，
   实际替身已设置 deleted。只修正测试状态断言，未为迎合错误断言改动正确实现；随后
   定向五项通过。以上属于开发复现/调试，不填入最终 checks，不是新增产品缺陷。
3. 文档更新前已运行受限目录联合回归，QA 169、研究同一套 139、Node 192 通过。
   文档定稿后再次运行下面终态检查；不把开发过程通过替代最终检查。

## 本次实测与终态验证

定向命令包含新增三项和既有正常全链路/CLI 两项；五项均包含在全量 QA 中，不另累计。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_answer_post_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_answer_post_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_answer_post_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

| 检查 | 本次定稿验证口径 |
| --- | --- |
| 上述定向回归 | **5 项通过**，新增 3 项含 30 个子场景 |
| 全量 QA unittest（下方受限目录联合验证包装） | **169 项通过**，原 166 加新增 3，无失败或跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 重复累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌算式自检通过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 既有离线 **192 项通过**，无失败或跳过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、Python
临时目录缓存和 PG 启动器 ROOT 均限制在 `research/.offline-checks-*`，禁用字节码、pytest
缓存及第三方插件自动加载，退出自动清理。只使用受控 HTTP/数据库/Worker 等外部边界，
不启动真实 PostgreSQL。文档定稿后重跑上表、允许目录 Python AST/MJS 语法及 Windows
空白 `git -c core.whitespace=cr-at-eol diff --check`；审计修改范围、暂存/未跟踪、
UTF-8/BOM/EOF、临时残留与 HEAD。最终命令和结果见本轮结构化 checks；未实测项不写通过。

## 边界、人工事项与下一会话

1. 本小步完成即交接，整体 **status=continue**。下一会话先只读核对 turn 轮询 GET
   的传输异常、资源归属和已有覆盖，再选一个受控场景复现后决定是否修复。该方向
   **尚非本步确认的新缺陷**，不重复本步 POST 矩阵或继续扩展清理框架。
2. 只保护该 POST 请求，不包裹普通 HTTP 错误、revision/phaseCode 或 turnId 等字段
   解析、轮询、提交、报告/导出、退出/重新登录的其他异常。注册未确认的资源不主动
   扩大归属，本步未新增其专项组合；第二账号本段故障与 A 清理的组合、
   KeyboardInterrupt、进程终止均未新增专项覆盖，不宣称完整资源生命周期已覆盖。
3. cleanup_tester 的 CSRF 在 try 外，失败时不会继续删除；会话读取/删除/确认失败后
   仍按既有 finally 尝试账号删除。伴随故障只选会话/账号 DELETE 的 getresponse；
   替身处理已生效不代表客户端收到回执，脚本不补记未确认的删除/404/401 为成功。
   补偿不保证总成功。本步不重复上一小步六个清理步骤的故障矩阵。
4. 会话替身只是设置 deleted 并让普通 GET 返回 404；账号 DELETE 只是撤销登录态，
   accounts/sessions 记录仍保留。只证明请求、API 可见性、异常优先与连接释放，
   **不证明数据库物理删除或级联清除**，更不是研究统计或真实模型验收。
5. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究。未读取业务库、真实作答/评分/研究数据或真实
   密钥，未用外部付费服务；未启动额外 agent、后台守护或长期服务，未发布、申请、
   对外发消息或联系专家，不增加账号规避供应商限流。
6. 专家测量结构、C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工证据，
   工程通过不能替代研究达标。继续只改 qa/research，临时文件限于允许目录并清理，
   不操作副本外业务数据库或文件，不改根 docs/AUTOPILOT_*、根 .bat 或
   tools/claude-continuity，不读取/落盘供应商密钥。外部调度器负责并发及新会话。

---

以下为**历史交接**；起点、通过数及下一步只属于对应历史副本。

# qa-research 历史交接（2026-11-27，作答前读取会话断连后的资源清理小步）

## 本步计划与源码实现

1. 已完成：核对已取得 sessionId 后的首次会话读取、资源归属及既有覆盖，先受控复现。
2. 已完成：仅保护六轮循环中同一处作答前会话 GET，复用既有清理，保留原始异常。
3. 收尾：更新 QA 说明与本交接，文档定稿后重跑相应验证及范围/编码/残留审计；最终
   命令与结果以本轮结构化 checks 为准。本小步完成即交接，不追加第二项开发。

- 当前副本起点 HEAD **`c01a13c`**，开始时工作树干净。下方 `65fef1a` 等 HEAD、
  “本轮”、通过数和下一步均属历史副本，不继承为本步起点或实测。
- 确认的是 **QA 脚本资源交还前的异常收尾缺口**：注册已收到 201、会话已创建且已有
  sessionId，但作答前 GET 断连时 tester 尚未返回，调用方拿不到清理句柄。不是实际
  后端删除失败、产品数据泄漏、真实端到端或研究结果。
- `run_full_chain()` 仅给六轮作答循环中的该处 `client.request()` 加 `except Exception`。
  固定记录“作答前读取会话异常”及“原始异常已隐藏”；只有本次注册回执为 201 才用
  当前 client 和 sessionId 调用既有 `cleanup_tester()` 一次。伴随清理异常只记录固定
  脱敏失败，外层 bare raise 保留原异常对象，不重试读取、不继续训练。
- 复用现有清理的刷新 CSRF、读取 revision、DELETE 会话及确认 404、DELETE 账号及
  确认 401；不假造完整 tester 或报告。`keep_account=True` 不让尚未交还资源跳过清理。
  成功主路径、原 main()/双账号 finally 不改，不新增通用清理框架。
- 新增 **3 个 unittest 方法、78 个 subTest 子场景**，不把子场景计为测试方法：
  - 六次作答前读取 ×request/getresponse/read 三阶段 ×两种 keep_account：36。
  - 首/末次读取 ×三阶段 ×六个清理步骤的 getresponse 伴随故障：36。
  - CLI 首次读取 ×三阶段 ×正常/账号 DELETE 响应伴随故障：6。
- 保留真实 `ApiClient` 的 JSON、Cookie、Origin、CSRF、独立非空幂等键和 If-Match，
  只在 HTTPConnection 层注入故障。分别核对精确尝试/已发送请求序列、清理一次、
  原异常身份、输出脱敏、连接各关闭一次且先关闭故障连接再清理、不追加轮次或后续
  场景。清理刷新 token 后同一 Cookie 归属不变；会话 DELETE 使用最新 revision，
  账号 DELETE 不带 If-Match。CLI 返回 1、健康 Worker 替身最后停止一次，stop 中
  活动异常仍为原异常，不构造真实数据库引擎。
- 本步主故障均发生于会话创建成功后的 GET；所有主矩阵场景已有一条 OPEN 会话，
  revision 为 `1 + completed`，已完成 turns/幂等键数量均为 completed。request 阶段
  故障在替身处理前，getresponse/read 阶段在处理后，不混淆尝试与已处理请求。
- 只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  与本交接，不改产品、BYOK、数据库模型、研究算法、依赖或架构。未暂存、提交、
  推送或修改 Git 历史；实际范围及 HEAD 以终态审计为准。

## 开发过程（不列入终态 checks）

先仅新增主矩阵方法并执行，退出码 1；可见子场景均在 `cleanup_tester` 一次调用断言
失败，实际零次。输出被截断，未据此声称已独立核验完整失败/错误汇总；36 是矩阵设计
的子场景数，不当作已核验失败总数。确认后才给该 GET 加窄范围保护，再补清理伴随
故障和 CLI 回归。此为开发复现，不进入终态 checks，不是实际产品或数据库故障。

## 本次实测与终态验证

定向命令包含新增三项和既有正常全链路/CLI 主路径；五项均包含于全量 QA，不另累计。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_answer_session_read_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_answer_session_read_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_answer_session_read_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

| 检查 | 本次源码定稿后实测 |
| --- | --- |
| 上述定向回归 | **5 项通过**，新增 3 项含 78 个子场景 |
| 全量 QA unittest（下方受限目录联合验证包装） | **166 项通过**，原 163 加新增 3 项，无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 重复累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌算式自检通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、Python
临时目录缓存和 PG 启动器 ROOT 均重定向到 `research/.offline-checks-*`，禁用字节码、
pytest 缓存和第三方插件自动加载，退出清理。HTTP/数据库/Worker 为受控替身，不启动
真实 PostgreSQL。文档定稿后重跑上述验证，并运行既有 Node 离线套件、Python AST /
MJS 语法和 Windows 空白 `git -c core.whitespace=cr-at-eol diff --check`，审计修改范围、
UTF-8/BOM/EOF、暂存/未跟踪、临时残留及 HEAD；最终结果见本轮结构化 checks，不能
把下方历史 Node 192 项等记录直接当成本次通过数。

## 边界、人工事项与下一会话

1. 本小步完成即交接，整体 **status=continue**。下一会话可只读核对作答 POST 传输
   故障时的资源归属及已有覆盖，先受控复现再决定是否修复；该方向本步未新增专项
   实测，**尚非已确认的新缺陷**。不重复本步读取矩阵，不扩成通用清理框架。
2. 本次只保护该 GET 请求，不包括 revision/phaseCode 解析、普通 HTTP 错误、缺失
   sessionId 等结构错误、作答 POST/轮询、报告/导出、退出及重新登录交接的其他异常。
   第二账号本段故障与已保留 A 清理的组合、KeyboardInterrupt、进程终止均未新增
   专项实测，不宣称完整资源生命周期已覆盖。
3. `cleanup_tester()` 的 CSRF 获取在其 try 外，失败不会继续 DELETE；读取清理
   revision 或会话删除/确认失败后，既有 finally 仍尝试账号删除。伴随故障注入在
   getresponse，DELETE 可能已由替身执行，不保证补偿总成功，不把未确认结果记成功。
4. 会话 DELETE 替身只是设置 deleted 标记并让普通 GET 返回 404；账号 DELETE
   只是撤销登录态，accounts/sessions 字典记录仍保留。只证明补偿尝试、API 可见性、
   连接释放和异常优先，**不证明数据库物理删除或级联删除**。
5. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究。未读取业务库、真实作答/评分/研究数据或真实
   密钥，未用付费服务，未启动额外 agent/后台守护/长期服务，未发布、申请或对外发消息。
6. 专家测量结构、C01/题库审核、研究许可、招募、盲评和真实供应商授权仍需人工证据；
   工程通过不能替代研究达标。继续只改 qa/research，临时文件限于允许目录并清理，
   不操作副本外业务数据库或文件，不改根 docs/AUTOPILOT_*、根 .bat 或
   tools/claude-continuity，不读取/落盘供应商密钥、不增账号或规避限流。外部调度器
   负责并发及新会话，不因人工证据缺失阻塞其他获准本地工程。

---

以下为**历史交接**；起点、通过数及下一步只属于对应历史副本。

# qa-research 历史交接（2026-11-27，会话创建请求断连后的账号补偿小步）

## 本步计划与源码实现

1. 已完成：只读核对最新交接与真实源码/已有覆盖，为会话创建请求断连添加受控复现。
2. 已完成：将该请求纳入既有账号补偿保护，保持原异常优先，补充必要离线回归。
3. 已完成：更新 QA 说明与本交接；文档定稿后重跑终态验证与范围/编码/残留审计。

- 当前副本起点 HEAD **`65fef1a`**，开始时工作树干净。下方 `85927a7` 等 HEAD、
  “本轮”、通过数与下一步均属历史副本，不继承为本步起点或实测。
- 先受控确认 **QA 脚本异常收尾缺口**：已收到注册 201，`POST /api/v1/sessions` 在
  request/getresponse/read 阶段断连时，tester 尚未交还调用方，原脚本没有尝试账号
  补偿。不是实际后端删除失败、数据泄漏、真实端到端或研究结果。
- `run_full_chain()` 只把现有会话创建 `client.write()` 移入注册后准备段的 try 中，
  `session["sessionId"]` 提取仍在保护段之外。固定失败名改为“注册后准备或会话创建
  请求异常”，证据只写“原始异常已隐藏”，与旧准备段测试精确断言同步。
- 仅本次注册回执明确为 201 才沿用既有刷新 CSRF、DELETE /me、GET /me 检查 401。
  沿用同一登录 Cookie、空 JSON 删除体与独立幂等键。补偿再次抛普通异常只另记固定
  失败，bare raise 保留原异常对象。`keep_account=True` 不让未交还资源跳过本段补偿。
- 未取得可用 sessionId，不假造 tester 或调用 `cleanup_tester()`，不重试会话创建或
  继续训练。正常路径、取得 sessionId 后的流程及既有 main()/隔离清理均不重构。
  不修改产品代码、BYOK、数据库模型、研究算法、依赖、架构或根计划。
- 新增 **3 个 unittest 方法、21 个 subTest 子场景**，不把子场景计为测试方法：
  - 会话创建三传输阶段 ×两种 keep_account：6。
  - 三阶段 ×清理 CSRF/DELETE/确认 GET 的 getresponse 伴随断连：9。
  - CLI 首个账号三阶段 ×正常/DELETE 响应故障清理：6。
- 复用真实 `ApiClient` JSON、Cookie、Origin、CSRF、幂等键逻辑，只在 HTTPConnection
  层注入故障。核对精确尝试/已发送请求、创建载荷、当前刷新 token、独立非空幂等键、
  无 If-Match、连接各关闭一次及故障连接先关闭，原异常对象身份与凭据/traceback 脱敏。
- helper 明确区分 request 前失败没有会话，getresponse/read 失败时替身已创建一个
  OPEN、revision=1、turns 为空、keys 为空的会话；不伪造资源不存在或删除成功。
  CLI 返回 1、健康 Worker 替身在补偿尝试后最后停止一次；在 stop 内核对活动异常
  仍是原异常，不进入后续场景/成功汇总，不构造数据库引擎，也不调用 cleanup_tester。
- 只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  与本交接，未暂存、提交、推送或修改历史。最终范围及 HEAD 以实际审计为准。

## 开发过程（不列入终态 checks）

先只新增首个创建请求断连测试方法，运行得到 **1 个方法、6 条 subTest 失败、0 errors**，
三个阶段和两种 keep_account 均缺少刷新 CSRF、DELETE /me、确认 GET 的请求。确认后
才移动原请求到既有保护段；没有扩大为通用资源框架。再补清理伴随异常与 CLI 顺序验证。
该复现失败不填终态 checks，不是实际产品/数据库故障；本步未发生其他测试调试失败。

## 本次实测与终态验证

定向入口如下；八个方法包含新增三项、既有四项准备段兼容回归与正常全链路，均包含在
全量 QA 数量中，不重复累计。CLI 正常主路径也由全量 QA 既有测试覆盖。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_pre_session_transport_errors_cleanup_registered_account test_e2e_joint_harness.HarnessTests.test_session_creation_transport_errors_cleanup_registered_account test_e2e_joint_harness.HarnessTests.test_pre_session_error_survives_account_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_first_pre_session_error_cleans_account_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_session_creation_error_survives_account_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_session_creation_error_cleans_account_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_pre_session_error_does_not_delete_unconfirmed_registration
```

| 检查 | 源码定稿后本次结果 |
| --- | --- |
| 上述定向回归 | **8 项通过**，新增 3 项含 21 个子场景 |
| 全量 QA unittest（下方受限目录联合验证包装） | **163 项通过**，原 160 加新增 3 项 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 重复累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌自检通过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 既有离线 **192 项通过**，无失败或跳过 |
| Python AST / `node --check` | 允许目录顶层 Python **11 文件**、qa 顶层 MJS **7 文件**通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、Python
临时目录缓存与 PG 启动器 ROOT 均重定向到 `research/.offline-checks-*`，禁用字节码、
pytest 缓存及第三方插件自动加载，退出清理；HTTP/数据库/Worker 为受控替身，不启动
真实 PostgreSQL。文档定稿后重跑以上验证，以及 Windows 空白
`git -c core.whitespace=cr-at-eol diff --check`、修改范围、UTF-8/BOM/EOF、暂存/未跟踪、
临时残留及 HEAD 审计；最后一次实际命令及结果以本轮结构化 checks 为准。

## 边界、人工事项与下一会话

1. 本小步完成即交接，整体 **status=continue**，不追加第二项开发。下一会话可只读核对
   **已取得 sessionId 后首个会话读取请求**异常时的资源归属及现有覆盖，选一个受控场景
   复现后再决定是否修复；该方向本步未专项实测，**尚非已确认的新缺陷**。
2. 本步只新增会话创建请求的传输异常专项回归。注册请求自身断连、返回内容缺 sessionId
   等结构错误、取得 sessionId 后到 tester 返回前的其他异常、重新登录交接、
   KeyboardInterrupt 与进程终止均未新增专项实测；也未新增第二账号本段故障与已保留
   A 清理的组合 CLI 验证，不宣称完整资源生命周期已覆盖。
3. 清理 CSRF 也断连时不会继续 DELETE；DELETE 回执断连不证明服务端未执行，不保证
   补偿总能成功。账号 DELETE 替身只撤销登录态，accounts/sessions 记录仍保留；
   getresponse/read 故障后的 OPEN 会话也仍在替身字典中。只证明补偿尝试、登录态、
   连接释放与异常优先，**不证明会话/账号数据库物理删除或级联删除**。
4. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究。未读取业务库、真实作答/评分/研究数据或真实密钥，
   未用付费服务，未启动额外 agent/后台守护/长期服务，未发布、申请或对外发消息。
5. 专家测量结构、C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工证据，
   离线回归不能替代。继续只改 qa/research，临时文件限于允许目录并清理，不操作副本外
   业务数据库或文件；不改根 docs/AUTOPILOT_*、根 .bat、tools/claude-continuity，
   不读取/落盘供应商密钥、不增账号或规避限流。外部调度器负责并发及新会话。

---

以下为**历史交接**；起点、通过数及下一步仅属于对应历史副本。

# qa-research 历史交接（2026-11-26，注册成功后会话创建前异常清理小步）

## 本步计划与源码实现

1. 已完成：核对最新交接、计划书与真实源码，选择注册后、会话创建前准备阶段受控复现。
2. 已完成：只保护该准备段，尝试清理已确认创建的账号，保持原异常优先并增加离线回归。
3. 已完成：更新 QA 说明与本交接；文档定稿后重跑验证与审计，终态结果见结构化 checks。

- 当前副本起点 HEAD **`85927a7`**，开始时工作树干净。下方 `b815969` 等 HEAD、
  “本轮”、通过数和下一步均属历史副本，不继承为本步起点或实测。
- 已受控确认 **QA 脚本异常收尾缺口**：注册已收到 201，但后续准备请求在 request、
  getresponse 或 read 阶段断连，tester 尚未返回且调用方无法清理本次账号。此为离线
  脚本收尾缺口，不是实际后端删除失败、产品数据泄漏或真人研究结果。
- `run_full_chain()` 先保存 `registered = status == 201`，仅对之后刷新 CSRF、两项同意、
  GET /me、目录和详情这六处准备请求加 `except Exception`。异常时记固定脱敏失败，
  已确认注册才尝试同一登录态下刷新 CSRF、DELETE /me、GET /me 确认 401。
- 尚无 sessionId，不假造 tester，不调用要求 sessionId 的 `cleanup_tester()`。补偿失败
  另记固定脱敏失败，bare raise 保留同一个原准备异常；不重试准备请求或继续创建会话。
  409/500 注册回执不触发本段账号删除；`keep_account=True` 不妨碍未交还资源的收尾。
- 正常准备路径、会话创建及其后流程、既有 main()/隔离清理均不改；不改产品、BYOK、
  数据库模型、研究算法、依赖或架构，不扩成通用清理框架。
- 新增 **4 个测试方法、68 个子场景**：六处准备请求 ×三传输阶段 ×两种 keep_account
  共 36；首/末准备请求 ×三阶段 ×清理 CSRF/DELETE/GET 的 getresponse 伴随故障共
  18；首个账号准备失败的 CLI 首/末请求 ×三阶段 ×正常/DELETE 故障清理共 12；
  注册 409/500 后准备断连但不删除共 2。子场景不作为独立 unittest 方法累计。
- 保留真实 `ApiClient` JSON、Cookie、Origin、CSRF、幂等键处理，在 HTTPConnection 层
  注入故障，区分未发送和替身已处理后断连。核对精确尝试/已发送前缀、当前刷新 token、
  独立非空幂等键、空 JSON 删除体、无 If-Match、连接各关闭一次及失败连接先关闭。
- 检查不创建训练会话、未执行确认不记成功、输出不泄露合成凭据/原异常/traceback。
  CLI 返回 1、健康 Worker 替身最后停止一次，不进入后续场景或成功汇总；在 stop 内
  用 `sys.exc_info()` 检查原异常身份。不构造真实数据库引擎或启动服务。
- 仅修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  与本交接，未暂存、提交、推送或修改 Git 历史；最终范围与 HEAD 以实际审计为准。

## 开发过程（不列入终态 checks）

修改实现前运行首个新增方法：**1 个方法产生 36 条 subTest 失败、0 errors**，均缺少清理
CSRF、DELETE /me 与确认 GET 三步。加局部保护后，新矩阵曾有 66 个 subTest 断言失败，
根因为测试本身跨子场景未清空 accounts/logins/sessions，及事件顺序遗漏新增的固定失败
check；重置内存状态并修正事件断言，没有为适配错误断言修改正确实现。随后补充注册
未确认时不得删除的两例。上述开发失败均不进入终态 checks，也不是新产品故障。

## 本次实测与终态验证

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_pre_session_transport_errors_cleanup_registered_account test_e2e_joint_harness.HarnessTests.test_pre_session_error_survives_account_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_first_pre_session_error_cleans_account_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_pre_session_error_does_not_delete_unconfirmed_registration test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

| 检查 | 本次结果 |
| --- | --- |
| 上述定向回归 | **6 项通过**，新增 4 项含 68 个子场景；包含在全量 QA，不另累计 |
| 全量 QA unittest（下方受限目录联合验证包装） | **160 项通过**，原 156 加本步 4 项 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 重复累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌自检通过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 既有离线 **192 项通过**，无失败或跳过 |
| Python AST / `node --check` | 允许目录顶层 Python **11 文件**、qa 顶层 MJS **7 文件**通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：环境变量、Python 临时目录
缓存和 PG 启动器 ROOT 均重定向到 `research/.offline-checks-*`，禁用字节码、pytest 缓存
和第三方插件自动加载，退出清理。HTTP/数据库/Worker 均为受控替身，不启动 PostgreSQL。
文档定稿后重跑定向、联合包装、Node 离线套件、语法、Windows 空白
`git -c core.whitespace=cr-at-eol diff --check`，并审计修改范围、UTF-8/BOM/EOF、暂存、
未跟踪、临时残留及 HEAD；终态命令与结果以本轮结构化 checks 为准，不继承历史数字。

## 已知边界、人工事项与下一会话

1. 本小步完成即交接，整体 **status=continue**。下一会话可只读核对创建训练会话请求、
   已获得 sessionId 后至 tester 返回前的资源归属及已有覆盖，先选一个受控场景复现。
   **此方向本轮未实测，尚非已确认新缺陷**；本轮不再增加第二项功能。
2. 本步只保护注册回执 201 后、会话创建 POST 之前的准备段。注册请求/响应本身断连、
   会话创建请求及之后流程、重新登录交接、KeyboardInterrupt 与进程终止不在本步范围。
   第二账号在本段故障时与已保留 A 清理的组合，也未在本步新增专项 CLI 实测。
3. 清理 CSRF 本身断连时不会继续 DELETE；DELETE 响应断连也不证明服务端未执行。
   只验证补偿尝试、连接收尾和异常优先，不保证始终删除成功。替身账号 DELETE 只撤销
   登录态，accounts 记录仍保留，绝不作为账号/会话数据库物理删除证据。
4. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究。未读取业务库、真实作答/评分/研究数据或密钥，
   未用付费服务，未启动额外 agent/后台守护/长期服务，未发布、申请或对外发消息。
5. 专家测量结构、C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工证据，
   离线回归不能替代。只改 qa/research，临时文件限制于允许目录并清理，不操作副本外
   业务数据库或文件，不改根 docs/AUTOPILOT_*、根 .bat 或 tools/claude-continuity；
   供应商凭据沿用既有配置而不读取/落盘，限流交由调度器等待，不增账号或绕过额度。
   由外部调度器负责并发和新会话；无需为继续本地离线工程启动真人研究。

---

以下为**历史交接**；源码起点、通过数和下一步只属于对应历史副本。

# qa-research 历史交接（2026-11-26，第二账号准备失败后清理已保留账号小步）

## 本步计划与源码实现

1. 已完成：核对最新交接、`main()` 与全链路/清理资源归属及现有覆盖，先受控复现。
2. 已完成：仅为第二个准备调用的普通异常补一次 A 清理，保留原异常并增加离线回归。
3. 已完成：更新 QA 说明与本交接；定稿后的终态验证与审计见本轮结构化 checks。

- 当前副本起点 HEAD **`b815969`**，开始时工作树干净。下方 `cfdffad` 等 HEAD、
  “本轮”、通过数和下一步均属于历史副本，不能继承为本步起点或实测。
- 已受控确认 **QA 脚本异常收尾缺口**：A 的全链路已成功返回并保留账号/会话，B 在
  注册前首个 CSRF 请求的 request/getresponse/read 任一阶段断连，原 `main()` 仅停止
  Worker，未发出 A 的六步清理请求。不是实际后端删除失败或产品数据泄漏证据。
- 在第二次 `run_full_chain(..., keep_account=True)` 外加窄 `except Exception`，固定脱敏
  记录 B 准备失败，调用既有 `cleanup_tester(tester_a)` 一次，然后 bare raise 重抛原准备
  异常。A 清理也抛普通异常时单独记录、不覆盖主异常。健康 Worker 原 finally 不变。
- 正常路径仍由 `run_isolation()` 清理双账号，不双重清理、不重试、不运行失败后的隔离、
  单报告、护栏、超时/错引场景或成功汇总。不改产品代码、BYOK、研究算法或共享依赖。
- 新增 **2 个测试方法、12 个子场景**：B 首个 CSRF 的三传输阶段 ×A 正常清理共 3；
  三阶段 ×A 的 CSRF/会话 DELETE/账号 DELETE 响应 getresponse 伴随失败共 9。
  不重复已有会话、隔离观察及双账号清理的完整传输矩阵。
- A 由真实离线全链路准备，CLI 第一次准备返回该账号；第二次调用真实全链路，在底层
  HTTPConnection 注入故障。保留 JSON、Cookie、Origin、CSRF、幂等键及 If-Match，核对
  精确请求序列、A 当前刷新 token、独立非空幂等键、会话 revision、连接各关闭一次及
  失败连接先关闭；核对无新 B 账号/会话、A 清理一次、固定失败证据及未执行检查不记成功。
- CLI 返回 1、健康 Worker 替身最后停止一次，后续操作均未调用、不构造数据库引擎。
  在 Worker finally 的 stop 替身内用 `sys.exc_info()` 校验活动异常为同一个 B 异常对象；
  伴随清理失败也不覆盖它。stdout/stderr 无合成连接凭据、原异常文本或 traceback。
- 仅修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  与本交接，未暂存、提交或修改 Git 历史；初始/最终 HEAD 均需以实际审计为准。

## 开发过程（不列入终态 checks）

修复实现前运行首个新增方法：**1 个方法产生 3 条 subTest 失败记录、0 errors**。
三阶段均在精确请求序列断言失败，只观察到 B 的首个 CSRF 尝试，缺少全部六步 A 清理。
随后做最小异常保护，新增 2 项（12 子场景）及既有正常 CLI 定向共 3 项通过；受限目录
全量回归亦通过。未用真实 API/数据库复现；修改前失败不进入最终 checks。

## 本次实测与终态验证

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_cli_second_preparation_transport_errors_cleanup_retained_tester test_e2e_joint_harness.HarnessTests.test_cli_second_preparation_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

| 检查 | 本次结果 |
| --- | --- |
| 上述定向回归 | **3 项通过**，新增 2 项含 12 个子场景；均包含于全量 QA，不另累计 |
| 全量 QA unittest（下方受限目录联合验证包装） | **156 项通过**，原 154 加本步 2 项 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 重复累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌自检通过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 既有离线 **192 项通过**，无失败或跳过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：临时环境变量、Python
临时目录缓存和 PG 启动器 ROOT 指向 `research/.offline-checks-*`，禁用字节码、pytest
缓存与第三方插件自动加载，退出清理。所有 HTTP/数据库/Worker 均是受控替身，不启动
PostgreSQL。文档定稿后重跑定向、联合包装、Node 离线套件、Python AST、7 个 MJS 语法、
`git -c core.whitespace=cr-at-eol diff --check`，以及范围、UTF-8/BOM/EOF、暂存/未跟踪、
临时残留和 HEAD 审计；终态命令和结果以本轮结构化 checks 为准，不继承历史数字。

## 已知边界、人工事项与下一会话

1. 本小步完成即交接，整体 **status=continue**。下一会话可检查 `run_full_chain()` 在
   注册完成但尚未返回 tester 时的资源归属和已有覆盖，先选一个受控场景复现。
   **该方向本次未实测、尚非已确认新缺陷**；不重复本步准备异常或历史隔离清理矩阵。
2. 本步只为调用方已经取得的 A 资源补清理尝试。A 的清理 CSRF 响应也断连时，既有
   `cleanup_tester()` 无法继续，本测试明确保留该结果，仅验证异常被记录且不覆盖 B；
   没有宣称始终删除成功。会话 deleted 标志/账号登录失效均只是替身状态，不是物理删除。
3. B 的本轮注入点在注册前，未覆盖 B 已注册但未返回、A 自身准备失败、KeyboardInterrupt
   或进程终止，不将本步扩大为全部创建/清理生命周期证明，不做通用清理框架重构。
4. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、前端
   构建、真实供应商或真人研究；未读取业务库、真实作答/评分/研究数据或密钥，未用付费
   服务，未启动额外 agent/长期服务，未提交、推送、发布、申请或对外发消息。
5. 专家测量结构、C01/题库内容审核、研究许可、招募、盲评及真实供应商授权仍需人工证据，
   离线通过不替代这些事项，也不阻塞继续本地工程。只改 qa/research，临时文件限制于
   允许目录并清理，不操作副本外业务数据库或文件，由外部调度器启动后续会话。

---

以下为**历史交接**；源码起点、通过数和下一步只属于对应历史副本。

# qa-research 历史交接（2026-11-26，隔离观察断连后仍清理双账号小步）

## 本步计划与源码实现

1. 已完成：核对上次交接、`run_isolation()` 观察请求与现有离线覆盖，先复现再修复。
2. 已完成：仅为普通观察异常补收尾与原异常优先，增加对应离线回归，不扩成通用清理框架。
3. 已完成：更新本交接及 QA 说明；最终验证、范围与残留检查见本轮结构化 checks。

- 当前副本起点 HEAD **`cfdffad`**，开始时工作树干净。下方 `177effb` 等 HEAD、
  “本轮”、通过数及下一步均属历史副本，不能当作本轮源码起点或实测。
- 已确认 **QA 脚本异常收尾缺口**：首个跨账号观察请求在 request/getresponse/read
  任一阶段断连时，原实现直接传播异常，两个合成账号都未进入清理。这不证明真实后端
  删除失败或产品数据泄漏，未接触真实业务数据。
- `run_isolation()` 为观察阶段捕获普通异常，记录固定脱敏失败，然后执行既有逐账号
  清理。结束后优先重抛同一个观察异常对象；A/B 清理即使也断连，仍分别尝试和记录，
  不覆盖观察异常。无观察异常时继续沿用已有的首个清理异常优先规则。
- 未改正常观察与清理判断、重试策略或产品代码。观察失败不继续后续观察、不生成未执行
  检查的成功记录；不宣称 KeyboardInterrupt、进程终止或全部创建/清理生命周期已覆盖。
- 新增 **3 个测试方法、63 个子场景**：11 处观察 ×3 传输阶段共 33；首/末观察 ×3
  阶段 ×A/B/双方伴随清理故障共 18；CLI 首/末观察 ×3 阶段 ×正常/双方故障清理共 12。
  伴随清理故障固定在 DELETE 已由替身处理后的 getresponse 阶段，未重复穷举既有矩阵。
- 保留真实 ApiClient 的 JSON、Cookie、Origin、CSRF 和幂等头处理；核对精确请求前缀、
  原始异常身份、当前刷新 CSRF、独立非空幂等键、两账号各一次 DELETE、固定失败证据、
  失败连接先关闭与每条连接仅关闭一次；不构造数据库引擎或真实 Worker。
- CLI 以先经真实离线全链路准备的两个合成账号替换训练准备入口，真实执行目标校验、
  隔离与清理，确认清理后停止一次健康 Worker 替身、返回 1，不运行后续场景或成功汇总，
  连接凭据/原始异常/traceback 不回显。不将此称为真实服务 CLI 验收。
- 仅修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  与本交接；未改 research 算法、依赖、架构、BYOK、其他泳道或根 docs，未暂存/提交。

## 开发过程（不列入终态 checks）

实现修改前，只运行首观察专项：**1 个方法产生 3 条 subTest 失败记录、0 errors**；
三个传输阶段均在新增的清理 CSRF 刷新断言失败，两个账号清理没有进入。随后扩展至
全部 11 处观察并加最小保护，定向 3 项（63 子场景）及受限目录联合回归通过。
未用真实 API/数据库复现，也没有真人研究结果；修复前失败不混入最终 checks。

## 本次实测与终态验证

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_isolation_observation_transport_errors_still_cleanup_both_accounts test_e2e_joint_harness.HarnessTests.test_isolation_observation_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_isolation_observation_errors_fail_only_after_cleanup
```

| 检查 | 本次结果 |
| --- | --- |
| 上述定向回归 | **3 项通过、含 63 个子场景**；包含在全量 QA，不另累计 |
| 全量 QA unittest（下方受限目录联合验证包装） | **154 项通过**，原 151 加本步 3 项 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌自检通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：临时目录环境变量、
Python 临时缓存和 PG 启动器 ROOT 指向 `research/.offline-checks-*`，禁用字节码、
pytest 缓存及第三方插件自动加载，退出清理；QA 的 HTTP/数据库/Worker 均为受控替身，
不启动 PostgreSQL。文档定稿后重跑定向、联合包装、既有 Node 离线套件、语法与
`git -c core.whitespace=cr-at-eol diff --check`，并审计范围、UTF-8/EOF、暂存/未跟踪
与临时残留；实际终态命令和结果见本轮结构化 checks，不继承历史 Node 通过数。

## 下一会话与未验证边界

1. 本小步已完成即交接，整体 **status=continue**。可检查 `main()` 在账号准备阶段、
   进入 `run_isolation()` 之前的异常收尾与已有覆盖，例如第二个训练准备入口异常时
   第一个账号的生命周期。先选受控场景核对/复现，**本轮未实测，尚非已确认新缺陷**。
2. 不重复本步观察传输 11×3 矩阵、伴随清理异常优先级、CLI 组合或上一步末尾清理；
   不扩大成通用清理框架。不得把受控替身的登录失效当账号/会话物理删除证明。
3. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究；未读业务库、真实作答/评分/研究数据或密钥，未用
   付费服务，未启动额外 agent/长期服务，未提交、推送、发布、申请或对外发消息。
4. 专家测量结构和 C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工证据，
   离线测试不替代这些事项；这不阻塞继续安全本地工程。仍严格只改 qa/research，临时
   文件留在允许目录并清理，不操作副本外业务数据库或文件，由外部调度器续接。

---

以下为**历史交接**；源码起点、通过数和下一步仅属于对应历史副本。

# qa-research 历史交接（2026-11-26，双账号清理异常互不跳过小步）

## 本步计划、范围与结论

按上一轮方向，对照 `run_isolation()` 末尾双账号清理与现有测试，以离线替身先复现、
再最小修复、补回归；只完成这一个可验收小步，不扩大到产品或通用清理重构。

- 当前副本起点 HEAD **`177effb`**，开始时工作树干净。下方 `30bc988` 等 HEAD、
  “本轮”、通过数和下一步仅属历史副本，不能作为本轮基线或实测。
- 已确认 **QA 验收脚本缺口**：A 的账号 DELETE 在 request/getresponse/read 任一阶段
  断连，原顺序循环都会直接退出，未尝试 B 的清理。离线证据不代表真实后端删除失败。
- 只给末尾循环增加逐账号异常隔离：记录固定脱敏失败检查，继续另一账号，结束后按对象
  身份重抛首个异常；两次异常都记录，但第二次不覆盖首个。不重试、不补报异常步骤成功，
  正常 202/401 判断不变。循环之前的隔离检查保持原样，未承诺更早异常的 finally 清理。
- 新增 **5 个测试方法、45 个子场景**：三处请求（刷新 CSRF、DELETE 账号、GET 确认）
  ×三个传输阶段（request/getresponse/read）；分别让 A 或 B 单独失败共 18 场景，
  两个账号同处同时失败 9 场景，CLI 单账号失败 18 场景。子场景不当作独立测试方法累计。
- 保留真实 ApiClient 的 JSON、Cookie、Origin、CSRF、幂等键处理，HTTP/数据库/Worker
  均为受控替身。校验失败连接先关闭再尝试 B、所有连接各关闭一次、无引擎构造；删除
  请求使用各自本次刷新后的 CSRF、独立非空幂等键且无 If-Match，原异常对象仍传播。
- request 阶段在替身处理前失败，其他阶段在处理后失败；精确核对哪些账号登录态失效，
  不把替身登录失效当账号/会话物理删除，也不对未执行确认生成成功记录。
- CLI 的两个账号先由真实离线全链路准备，主流程训练准备入口返回这对账号；真实执行
  参数校验、隔离、清理和错误退出，确认返回 1、异常/凭据/traceback 不回显、Worker 替身
  在清理结束后停止一次、不进入单报告/护栏/后续故障场景/汇总。未执行真实 CLI 服务链路。
- 只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`
  与本交接；未改研究算法、依赖、产品、架构、BYOK、其他泳道或根 docs，未暂存/提交。

## 开发过程（不列入终态 checks）

1. 先增测试，未改实现时运行 DELETE 专项：**1 个方法、6 条 subTest 失败记录、0 errors**。
   A 三个阶段均让 B 保持登录且未被清理；B 三个阶段还拒绝缺失显式失败记录的旧行为。
   6 不是六个测试方法，也不是六次真实账号删除失败。
2. 最小修复后，曾发现新增测试自身对 Worker 显式 `judge="healthy"` 参数和跨 subTest
   调用计数的假设错误，以及两个账号均未到 DELETE 时仍要求存在写请求；这些测试问题
   均已纠正。中途调试失败只记开发过程，不记终态 checks，也不当产品故障。
3. 源码及全部 45 场景通过后，仅在内存编译两个 AST 倒退变体：“吞掉异常”被 DELETE
   专项 6 个子场景拒绝，“后一个异常覆盖首个”被双故障 9 个子场景拒绝，均无 errors/skip。
   没有把变体写回源码或改 Git 历史；这些预期失败不是当前代码验证失败或研究结果。

## 本轮实测与终态验证

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_isolation_cleanup_csrf_transport_errors_still_attempt_other_account test_e2e_joint_harness.HarnessTests.test_isolation_cleanup_delete_transport_errors_still_attempt_other_account test_e2e_joint_harness.HarnessTests.test_isolation_cleanup_confirmation_transport_errors_still_attempt_other_account test_e2e_joint_harness.HarnessTests.test_isolation_cleanup_two_failures_preserve_first_exception test_e2e_joint_harness.HarnessTests.test_cli_isolation_cleanup_transport_errors_fail_without_leaking_secrets
```

| 检查 | 本轮结果 |
| --- | --- |
| 上述定向回归 | **5 项通过，含 45 个子场景**；已包含于全量 QA |
| 全部 QA unittest（下方受限目录联合验证包装） | **151 项通过**，原 146 项加本步 5 项 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌自检通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、
Python 临时目录缓存和 PG 启动器 ROOT 都指向 `research/.offline-checks-*`，禁用字节码、
pytest 缓存与第三方插件自动加载，退出清理；QA 全为受控替身，不启动 PostgreSQL。
文档定稿后重跑定向、联合包装、既有 Node 离线套件、语法检查及
`git -c core.whitespace=cr-at-eol diff --check`，并审计修改范围、UTF-8/EOF、暂存/未跟踪
文件与临时残留；终态实际命令和结果见本轮结构化 checks，不继承历史 Node 通过数。

## 边界与下一会话

1. 本小步完成即交接，整体 **status=continue**。下一会话可核对 `run_isolation()` 清理
   循环之前观察请求断连时的现有覆盖和收尾行为，先选一个受控场景复现；本轮未对该方向
   实测，**不是已确认新缺陷**。不要重复本步末尾清理三个阶段、双账号错误优先级或 CLI。
2. 不扩大到通用清理框架，也不重复既有单报告数据库/Worker、文本/base64 编码、重复键
   或 CDP 时序回归；本轮未穷尽异步中断、更多异常组合或实际账号删除生命周期。
3. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究；未读取业务库、真实作答/评分/研究样本或密钥，未用
   付费服务，未启动额外 agent、守护进程或长期服务，未推送/发布/申请或对外发消息。
4. 专家测量结构和 C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工证据；
   离线通过不代替这些事项，也不阻止继续本地工程。仍只允许修改 qa/research，临时文件
   留在允许目录并清理，不操作副本之外的业务数据库或文件，由外部调度器开新会话续接。

---

以下为**历史交接**；源码起点、通过数和下一步仅属于对应历史副本。

# qa-research 历史交接（2026-11-26，会话清理断连后仍清理账号小步）

## 本步计划、范围与结论

对照联合验收实现与完整离线测试，选择尚无专项覆盖的 `cleanup_tester()` 会话清理断连
场景，以受控替身确认已有行为，再决定只补测试；本步没有实施第二项改造。

- 当前副本起点 HEAD **`30bc988`**，开始时工作树干净。下方 `3e0b653` 等 HEAD、
  “本轮”、通过数和下一步均属于各自历史副本，不能当作当前基线或本轮实测。
- 现有 `cleanup_tester()` 的 `finally` 在会话清理异常后继续删除账号，且保留原异常；
  **没有发现新缺陷，仅补回归，未修改 `qa/e2e_joint_acceptance.py`。**
- `qa/test_e2e_joint_harness.py` 新增 **3 个测试方法、9 个子场景**：读取 revision、
  DELETE 会话、GET 确认隐藏三个位置，分别在 `request` / `getresponse` / `read`
  注入同一个 `ConnectionResetError` 对象。继续使用真实 `ApiClient` 序列化、Cookie、
  当前 CSRF 和幂等请求头，HTTP 服务、数据库和 Worker 均为受控替身。
- 检查失败连接先关闭，再各执行一次账号 DELETE 与 `/me` 验证，原异常按身份传播；
  不重试，不继续后续会话请求，不生成未执行步骤的成功记录，所有连接各关闭一次。
  两项 DELETE 使用新刷新的 CSRF、不同非空幂等键，会话 DELETE 使用当前 revision，
  账号 DELETE 不带 If-Match；无数据库引擎或 Worker 构造。
- `request` 阶段在替身处理前抛错，后两个阶段在处理后抛错；对应检查会话删除标记，
  不把账号登录态失效说成会话已删除，也不把替身 202/401 视为真实后端删除证据。
- 只修改该测试、`qa/README.md` 与本交接；未改产品代码、研究算法、依赖、架构或
  BYOK，未修改其他泳道或根 docs，未暂存、提交、推送或改写 Git 历史。

## 开发过程（不列入终态 checks）

新增定向回归首次运行即 **3 项通过，含 9 个子场景**；现有实现无需修复，没有修改前
产品失败可报告。另仅在内存中编译两个 AST 变体：把 `try/finally` 展平为顺序语句、
吞掉 `ConnectionResetError` 而仍执行 finally。每个变体都被 9 个子场景拒绝，说明新增
断言能发现账号清理遗漏或原异常丢失；变体没有写回任何源码。其预期失败不列入终态
checks，也不是实际产品故障或研究结果。随后受限包装下 QA 146、研究同一套 139 项通过。

## 本轮实测与终态验证

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_cleanup_revision_transport_errors_still_delete_account test_e2e_joint_harness.HarnessTests.test_cleanup_session_delete_transport_errors_still_delete_account test_e2e_joint_harness.HarnessTests.test_cleanup_hidden_check_transport_errors_still_delete_account
```

| 检查 | 本轮结果 |
| --- | --- |
| 上述定向回归 | **3 项通过，含 9 个子场景**；包含于全量 QA，不另累计 |
| 全部 QA unittest（下方受限目录联合验证包装） | **146 项通过**，原 143 项加本步 3 项 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌自检通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、
Python 临时目录缓存及 PG 启动器 ROOT 转入 `research/.offline-checks-*`，禁用字节码、
pytest 缓存和第三方插件自动加载，退出清理。QA 的 HTTP/数据库/Worker/进程等为替身；
不执行真实联合 CLI。文档定稿后重跑上表、既有 Node 离线套件与语法检查，并执行
`git -c core.whitespace=cr-at-eol diff --check`，修改范围、UTF-8/EOF、暂存/未跟踪文件及
临时残留审计；终态实际命令与结果以本次结构化 checks 为准，不继承历史 Node 通过数。

## 边界与下一会话

1. 本小步完成即交接。下一会话可核对 `run_isolation()` 末尾两个账号清理的错误退出
   与现有测试，再选一个受控离线场景；**尚未确认新的具体缺陷**。先复现，再决定只补
   测试或最小修复，不把候选方向写成已发现问题。
2. 不重复本步会话清理断连、已有单报告数据库与 Worker 收尾、文本/base64 编码、
   重复键或 CDP 断连/迟到结果回归，不扩成通用审计；本步未覆盖账号清理本身也失败
   的双重故障或 CLI 组合，也不宣称清理覆盖已穷尽。
3. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究，未读取业务库、真实作答/评分/研究样本或密钥，
   未使用付费服务，未启动额外 agent、守护进程或长期服务，未发布、申请或对外发消息。
4. 专家测量结构与 C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工证据；
   离线工程通过不代替这些事项。泳道整体保持 **status=continue**，由外部调度器续接，
   仍只允许修改 qa/research，不操作副本之外的业务数据库或文件。

---

以下为**历史交接**；源码起点、通过数及下一步只属于当时副本。

# qa-research 历史交接（2026-11-26，API 非 base64 文本无损 UTF-8 编码小步）

## 本步计划、范围与结论

按上一轮留下的非 base64 字符串边界，核对真实调用路径，以合成输入和受控 CDP 先复现，
再最小修复并回归；未扩展成第二个解析或统计改造。

- 当前副本起点 HEAD **`3e0b653`**，开始时工作树干净。下方 `2b138d3` 等 HEAD、
  “本轮”、通过数及下一步均是历史记录，不能作为本轮实测。
- 已只读核对 `qa/browser_e2e.mjs`：Cdp 对外层消息 `JSON.parse` 后，原样返回
  `message.result`；报告导出及历史页共用 `captureApiJson()`。本轮未连接或启动 Chrome。
- 受控输入确认 **QA 观察器编码漏检**：非 base64 响应体内实际存在的孤立 UTF-16
  代理项，转 UTF-8 时被替换成 U+FFFD，随后严格字节解析仍成功，观察到的键或值已
  不等于原文。外层 CDP JSON 序列化/解析可保留该输入。没有真实用户数据、实际
  Chrome 异常、产品数据泄漏或研究发现的证据。
- `qa/browser_e2e_downloads.mjs` 只新增一条非 base64 UTF-8 往返断言与说明：
  `bytes.toString('utf8') === body.body`。失败使用固定错误，不回显响应体；既有
  base64、严格 UTF-8、顶层对象、重复键及等待响应/触发动作的生命周期逻辑不变。
- `qa/browser_e2e_downloads.test.mjs` 新增 **14 项**，其中 8 项拒绝值/键内孤立高低
  代理项、连续高/低、反序及合法代理对旁的孤立项。先证明旧路径可成功解析被替换
  的内容，再要求入口拒绝、固定消息、重复完成事件只读取一次、退订及原输入不变。
  6 项正例保留正常非 BMP/边界代理对、真实 U+FFFD、合法 JSON 孤立代理项转义、
  正常代理对转义、字面反斜杠序列及不同 Unicode 拼写，并保留触发返回值。
- 本步要求编码不改变响应原文，**不禁止合法 JSON 转义解码成含孤立代理项的值**，
  不归一化 Unicode，也不宣称可恢复 Chrome 已解码前的网络原始字节。
- 仅修改上述两个 QA 模块、`qa/README.md` 与本交接；未改研究算法、Python 测试、
  产品代码、数据契约、依赖、架构或 BYOK；未暂存、提交、推送或改写 Git 历史。

## 开发过程（不列入终态 checks）

先加入 14 项回归、尚未修改观察器时执行：

```bash
node --unhandled-rejections=strict --test --test-name-pattern='离线 API 文本无损编码' qa/browser_e2e_downloads.test.mjs
```

实测 **8 failed、6 passed、无跳过**，8 项均为 `Missing expected rejection`，且各项已
先证明 UTF-8 往返改变原文、旧严格解析器仍成功返回。6 项合法文本原本即通过；这不是
真实 API 故障。加入单条往返断言后定向 **14 项通过**，完整 Node **192 项通过**。

编写正常代理对转义正例时，三次相同文本替换被编辑工具拒绝，均未写入；最终使用
源码双反斜杠保留 JSON 原文转义，已包含在通过的正例与完整套件中。修改前复现失败和
编辑过程均不混入最终 checks。

## 本轮实测与终态验证

| 检查 | 本轮结果 |
| --- | --- |
| 上述文本无损编码定向命令 | **14 项通过**，包含于完整套件，不另累计 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | **192 项通过**，在既有测试基础上新增 14 项 |
| 全部 QA unittest（下方受限目录联合验证包装） | **143 项通过**，未新增 Python 测试 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌自检通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、
Python 临时目录缓存及 PG 启动器 ROOT 转入 `research/.offline-checks-*`，禁用字节码、
pytest 缓存和第三方插件自动加载，退出清理。Node 文件仅位于 qa 临时子目录并清理。
QA 的 HTTP、数据库、Worker、进程/socket/CDP 使用受控替身，不启动实际 PostgreSQL。
文档定稿后重跑上述终态回归、`node --check`、
`git -c core.whitespace=cr-at-eol diff --check`，以及修改范围、UTF-8/EOF、暂存/未跟踪
文件和 qa/research 临时残留审计；最终命令及结果以本次结构化 checks 为准。

## 边界与下一会话

1. 本小步已完成即交接，不继续新增第二项改造。下一会话可回到
   `qa/e2e_joint_acceptance.py` 与 `qa/test_e2e_joint_harness.py`，先比对真实源码和现有
   覆盖，再选择一个联合入口错误退出/临时资源收尾的受控离线故障缺口。
   **尚未确认新的具体缺陷**；先复现再决定只补测试或最小修复。
2. 不重复本步非 base64 文本、既有 base64、重复键或断连/迟到结果回归；本轮没有
   全面审计 CDP 返回对象类型、数值精度或资源限制，不把这些未检查范围说成已完成。
3. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究；未读取业务库、真实作答/评分/研究样本或密钥，
   未调用付费服务，未启动额外 agent、守护进程或长期服务，未发布、申请或对外发消息。
4. 专家测量结构与 C01/题库审核、研究许可、招募、盲评和真实供应商授权仍需人工证据。
   本地离线通过不代替这些事项。泳道整体保持 **status=continue**，由外部调度器启动
   新会话，仍仅允许修改 qa/research，不操作副本之外的业务数据库或文件。

---

以下为**历史交接**；源码起点、通过数及下一步只属于当时副本。

# qa-research 历史交接（2026-11-26，API base64 原文规范性拒绝小步）

## 本步计划、范围与结论

按上一轮明确留下的方向，核对实际 CDP 返回契约，以合成响应复现一个编码漏检，
再最小修复并补回归；不重复重复键、断连/迟到结果或统计数值护栏。

- 当前副本起点 HEAD **`2b138d3`**，开始时工作树干净；下方 `0b49a18` 等 HEAD、
  “本轮”、通过数及下一步均属于历史副本，不代表当前起点。
- 只读核对 `qa/browser_e2e.mjs` 的 Cdp：WebSocket 消息的 `message.result` 原样作为
  `send()` 结果；报告导出与历史导航均使用 `captureApiJson()`。没有连接或启动 Chrome。
- 受控 CDP 复现 **QA 观察器编码漏检**：插入非法字符、填充后追加编码及非零填充位的
  合成 base64 均能解码为合法 JSON，旧入口成功返回。没有真实用户数据或产品泄漏证据。
- `qa/browser_e2e_downloads.mjs` 仅在 base64 解码后、`parseJsonBytes()` 前增加标准
  base64 重新编码与原字符串相等的断言，采用固定错误且不回显响应体。这是严格 QA
  策略，不断言 Chrome 会产生这些异常，也不修改产品 API、数据契约、架构或 BYOK。
  非 base64 分支、严格 UTF-8、顶层对象、重复键与原有生命周期实现均保留。
- `qa/browser_e2e_downloads.test.mjs` 新增 **16 项**：10 个非规范编码负例，4 个合法
  编码正例，2 个规范 base64 内部非法/截断 UTF-8 负例。编码负例包括非法字符、空格、
  换行、缺少/多余填充、填充后追加数据、一/二字节尾组非零填充位、URL 安全 `-`/`_`。
  它们先证明宽松解码后可通过严格 JSON 解析，再要求入口拒绝、固定消息、只读一次及
  清空订阅；正例保留无需填充、单/双填充、标准 `+`/`/` 和触发返回值。
- 仅修改两个 QA 模块、`qa/README.md` 与本交接；未修改研究算法、Python 测试、
  产品代码、依赖、其他泳道或 docs；未暂存、提交、推送或改写 Git 历史。

## 开发过程（不列入终态 checks）

先加入 16 项回归、尚未修改观察器时执行：

```bash
node --unhandled-rejections=strict --test --test-name-pattern='离线 API base64' qa/browser_e2e_downloads.test.mjs
```

实测 **10 failed、6 passed、无跳过**：10 个非规范编码均未发生期望的拒绝；4 个规范
正例与 2 个严格 UTF-8 负例原本就通过。加入往返断言后定向 16 项通过。修改前失败仅
记录在此，不混入最终 checks，也不描述为真实 API 故障或研究结果。

另一次终态命令拼接时，Python 包装多写一个右括号，解析即报 `SyntaxError`，该次未执行
Python 套件；不涉及源码失败或文件写入。修正命令后重新执行完整包装，最终结果单独
记录；这次命令抄写错误同样不列入终态 checks。

## 本轮实测与终态验证

| 检查 | 本轮结果 |
| --- | --- |
| 上述 base64 定向命令 | **16 项通过**，包含于完整套件，不另累计 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | **178 项通过**，较既有 162 项新增 16 项 |
| 全部 QA unittest（下方受限目录联合验证包装） | **143 项通过**，未新增 Python 测试 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌自检通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、
Python 临时目录缓存及 PG 启动器 ROOT 转入 `research/.offline-checks-*`；禁用字节码、
pytest 缓存和第三方插件自动加载，退出清理。Node 文件只在 qa 临时子目录内并清理。
QA 的 HTTP、数据库、Worker、进程/socket/CDP 为受控替身；不启动真实 PostgreSQL。
文档定稿后重跑终态命令、`node --check`、Windows 兼容空白检查，以及修改范围、
UTF-8/EOF、未跟踪文件和临时残留审计；最终命令与结果以结构化 checks 为准。

## 边界与下一会话

1. 本步只检查浏览器 QA 观察器的 base64 原文规范性；既不是通用 CDP 返回对象校验，
   也不是全部 JSON/编码审计。未扩展数值精度、数字溢出、类型契约或资源大小策略。
   合法字节长度为 3 的倍数时自然不需要填充；不拒绝这种规范的无 `=` 编码。
2. 下一小步先核对 `captureApiJson()` 非 base64 分支的 JavaScript 字符串转 UTF-8
   行为，关注原始孤立代理项是否会被替换后接受。**尚未确认具体缺陷**；必须先核对
   返回契约并以合成体/受控 CDP 复现；合法 JSON 转义和正常非 BMP 字符不可误拒。
   不重复本步 base64、重复键或断连时序，不同时扩成多项解析改造。
3. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究；未读取业务库、真实作答/评分/研究样本或密钥，
   未调用付费服务，未启动额外 agent、守护进程或长期服务，未发布、申请或对外发消息。
4. 专家测量结构与 C01/题库审核、研究许可、招募、盲评和真实供应商授权仍需人工证据。
   离线通过不替代人工事项；本小步完成即交接，泳道整体 **status=continue**，
   由外部调度器启动新会话，仍仅允许修改 qa/research。

---

以下为**历史交接**；其源码起点、通过数和下一步只属于当时副本。

# qa-research 历史交接（2026-11-26，浏览器 JSON 重复键隐藏内容拒绝小步）

## 本步计划、范围与结论

按上一轮交接回到浏览器导出内容解析，先以合成内容确认一个独立漏检，再修复共享
解析器并补离线回归；未重复断连/迟到结果时序或统计数值护栏。

- 当前副本起点 HEAD **`0b49a18`**，开始时工作树干净；下方 `8f56f25` 等 HEAD、
  当时的“最新”和测试数均为历史，不是当前源码起点。
- 已确认 **QA 漏检**：原始 JSON 的前一个 `export`（报告）或 `records`（历史）值
  带有 `provider_raw_outputs` 合成标记，后一个同名键是正常导出值。原生
  `JSON.parse` 会覆盖前值，解析结果与正常 fixture 完全相同；现有报告/历史验证器
  均接受该结果，下载/API 观察也会成功。这里没有真实用户、模型输出或产品泄漏证据。
- 仅在 `qa/browser_e2e_downloads.mjs` 的 `parseJsonBytes()` 增加原文 token 扫描：
  原生 JSON 解析仍负责语法与数据，逐对象 Set 按解码后键名拒绝重复；数组和对象
  分开入栈、字符串整体跳过，非递归实现。拒绝相同值重复、转义后同名、非 BMP、
  空键、原型名重复；不限制不同对象复用键，不做 Unicode 归一化。错误消息固定，
  不回显键名或原始值。下载及 UTF-8/base64 API 观察共享此护栏，不改生命周期逻辑。
- `qa/browser_e2e_downloads.test.mjs` 新增 **14 项**：8 个重复键负例、2 个合法结构
  正例、报告/历史各 1 个副本内实际文件负例、UTF-8/base64 各 1 个 API 替身负例。
  文件负例先证明普通解析后仍能通过既有完整验证，随后要求实际下载入口拒绝；
  四项集成负例检查退订，API 还检查响应体只读取一次。
- 只修改上述两个 QA 模块、`qa/README.md` 和本交接；未改研究算法、Python 测试、
  产品代码、依赖、架构或 BYOK，未暂存、提交、推送或改写 Git 历史。

## 开发过程（不列入终态 checks）

先添加全部 14 项回归、尚未修改解析器时执行：

```bash
node --unhandled-rejections=strict --test --test-name-pattern='离线重复键' qa/browser_e2e_downloads.test.mjs
```

实际 **12 failed、2 passed、无跳过**：8 项未抛出期望异常、2 个文件下载和 2 个 API
观察未拒绝；两项合法结构原本就通过。加入原文检查后，完整 Node 套件通过。
这是合成输入揭示的验收脚本缺口，不是实际服务故障或真人研究结果。

## 本轮实测与终态验证

| 检查 | 本轮结果 |
| --- | --- |
| 重复键定向回归（下述 Node 命令添加 `--test-name-pattern='离线重复键'`） | 14 项；包含于完整套件，不单独累计 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | **162 项通过**，较既有 148 项增加 14 项 |
| 全部 QA unittest（下方受限目录联合验证包装） | **143 项通过**，本步未新增 Python 测试 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | **139 passed** |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 **139 项通过**，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌自检通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：TMPDIR/TEMP/TMP、
Python 临时目录缓存和 PG 启动器 ROOT 转入 `research/.offline-checks-*`；关闭字节码、
pytest 缓存与第三方插件自动加载，退出清理。数学 CLI 临时 CSV 在 research 内，
Node 文件在 `qa/.browser-download-test-*` 内并清理。QA 的 HTTP、数据库、Worker、
进程/socket/CDP 均为受控替身，不代表真实服务或浏览器。文档定稿后重跑全部终态
命令、Windows 兼容空白检查及范围/UTF-8/EOF/临时残留审计，最终以结构化 checks 为准。

## 边界与下一会话

1. 本步只收紧浏览器验收共享解析器，不宣称修改或证明产品序列化、Python API 客户端
   或其他脚本对重复键的处理；原生 JSON 语法允许的歧义输入在本 QA 入口被保守拒绝。
   尚未处理任意数值精度、JSON 数字溢出或 CDP base64 编码规范性，不能泛称完整解析审计。
2. 下一小步先核对 `captureApiJson()` 的 base64 响应体转换及对应测试，以合成体/
   受控 CDP 找一个未覆盖的编码错误拒绝边界；**尚未确认具体缺陷**。先复现并核对
   调用契约再改，勿重复重复键、断连或迟到结果，不同时扩成多项解析改造。
3. 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
   前端构建、真实供应商或真人研究；未读取业务库、真实作答/评分/研究样本或密钥，
   未调用付费服务，未启动额外 agent、守护进程或长期服务，未发布、申请或对外发消息。
4. 专家测量结构与 C01/题库审核、研究许可、招募、盲评和真实供应商授权仍需人工证据；
   离线通过不替代人工事项，也不阻塞继续本地工程。泳道整体 **status=continue**，
   只写 qa/research，完成本小步即交接，由外部调度器开新会话。

---

以下为**历史交接**；其源码起点、通过数和下一步只属于当时副本。

# qa-research 历史交接（2026-11-26，ANCOVA 非零效应量 d 下溢拒绝小步）

## 本步计划、实际修改与结论

独立核验上一轮明确留下的 `effect_d = group_effect / pre_sd` 边界。先用精确算术
确认可穿过既有斜率护栏的反例，再补回归与最小范围拒绝，不扩写统计模型或修改公式。

- 本副本起点 HEAD 为 `8f56f25`，开始时工作树干净；上一段交接的 `24ecb37`
  和测试数属于历史副本，不是本轮起点。本轮保留既有 α 平移修复及斜率下溢护栏。
- 内嵌数学设计：`pre=[v*2.0**700 for v in (-1,1,-1,1,0)]`、
  `group=[0,0,1,1,1]`。Fraction 三列设计矩阵高斯消元独立证明前测样本方差
  恰为 `2**1400`，所以 SD 恰为可表示的 `2**700`，无需先将巨大方差转为 float。
  两条修改前实际成功返回零 d 的反例为：
  1. `post=[v*2.0**-700 for v in (0,0,1,1,1)]`：斜率真零、组效应
     `2**-700` 可表示，精确 d 为非零的 `2**-1400`。
  2. `post=[v*2.0**-350 for v in (-1,1,-1+2.0**-48,1+2.0**-48,2.0**-48)]`：
     斜率 `2**-1050` 是可表示的非零次正规数，组效应 `2**-398` 可表示，
     精确 d 为非零的 `2**-1098`。实际斜率、组效应及 SD 均与独立算式一致，
     但旧函数最终 `d=0.0`；不能由已有斜率护栏拦截。
- `anova_effect_size()` 仅在 d 除法后检查 `group_effect != 0 and effect_d == 0`，
  成立则抛出不包含测量值的 `ValueError`。不强行制造非零结果，不裁剪、不改返回
  字段、标签方向或 SD 定义。CLI 沿用静态错误出口：退出码 2、空 stdout、脱敏 stderr。
- 新增 4 项函数与 3 项 CLI 回归，数学测试 **98 → 102**、CLI **34 → 37**、
  研究总计 **132 → 139**，ANCOVA 函数测试 **29 → 33**。覆盖正负号、组别互换、
  行排列、失败输入不变性、真零及合法非零斜率下的 d 下溢，以及 CSV 只读和隔离进程。
  另精确检查半个最小次正规数 `2**-1075` 舍入到零时拒绝、刚高于半值时合法舍入
  到最小次正规 d `2**-1074`、可表示的正负次正规 d 与极端单位下真正零 d 仍成功。
  不用固定绝对容差掩盖微小误差；CLI 四位小数显示零与函数实际下溢明确区分。
- 只改 `research/metrics.py`、`research/test_metrics.py`、
  `research/test_metrics_cli.py`、`research/README.md`、`research/HANDOFF.md`。
  未改 QA 文件、依赖、架构、BYOK 或分析草案，未暂存、提交、推送或改写 Git 历史。

## 开发过程（不列入终态 checks）

先新增 7 项回归、未加实现护栏时执行：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m pytest research -q -p no:cacheprovider --tb=short -k 'd_underflow or subnormal_d or true_zero_d or representable_tiny'
```

实际 **4 failed、3 passed、132 deselected，0.29 秒**：两项函数未抛出 ValueError，
两项 CLI 错以 0 成功退出。加入护栏后同一选择 **7 passed、132 deselected，0.17 秒**；
随后全研究套件 **139 passed**。这些开发记录不与终态套件或历史结果累计。

## 本轮实测与终态验证

| 检查 | 本轮结果 |
| --- | --- |
| 全部 QA unittest（下方受限目录联合验证包装） | 143 项通过，无失败、无跳过；未新增 QA 测试 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | 139 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 139 项通过，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌算式自检通过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 148 项通过，无失败、取消或跳过；既有离线套件 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：将 TMPDIR/TEMP/TMP、
Python 临时目录缓存及 PG 启动器 ROOT 重定向至 `research/.offline-checks-*`，
关闭字节码、pytest 缓存与第三方插件自动加载，退出时自动清理。数学 CSV 在
`research/.metrics-cli-*` 创建后清理；Node 下载测试临时目录在 `qa/` 内。
QA 的 HTTP、数据库、Worker、进程和 socket 均为受控替身，不代表真实服务或浏览器。
文档定稿后再次执行联合验证、Windows 兼容空白检查及 AST、UTF-8/EOF、测试计数、
修改范围、未跟踪文件和临时残留审计；终态命令与结果以本轮结构化 checks 为准。

## 边界、人工事项与下一会话

- 本步只拒绝已经计算为非零的组效应除以 SD 后下溢为零的路径。不保证发现此前已在
  中心化、缩放点积或组差相减中丢失的非零量，不是所有中间量下溢检测或任意精度
  回归，也不保证病态设计的精度。未新增分层/题组因素、p 值、区间或模型假设检验。
- 下一小步转回 `qa/`：先核对 `browser_e2e_downloads.mjs` 与对应测试的导出内容
  解析及错误拒绝分支，选择一个现有回归未覆盖的单一故障。先以内嵌内容/受控替身
  复现并核对契约；尚未确认具体缺陷，不得预称已存在问题。不重复已经覆盖的未决
  断连、迟到结果等时序，也不重复本轮 d 或上一轮斜率护栏。
- 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
  前端构建、真实模型或真人研究；未访问业务库、真实作答/评分、研究文件、模型密钥
  或付费服务。未启动额外 agent、守护进程或长期服务，未发消息、申请、发布或招募。
- 专家测量结构确认、C01/题库审核、研究许可、招募、盲评及真实供应商授权仍需人工
  证据；离线通过不能替代这些事项，也不阻塞继续本地工程。
- 本可验收小步完成即交接；泳道整体仍为 **status=continue**。继续只写 `qa/`、
  `research/`，临时文件留在允许目录并清理，由外部调度器开启新会话。

---

以下为**历史交接**；其“最新”“当前”“本步”、HEAD、测试数和下一步建议只属于
当时副本，不代表本轮新增、重新执行或当前状态。

# qa-research 历史交接（2026-11-26，ANCOVA 非零斜率下溢拒绝小步）

## 本步计划、实际修改与结论

独立核验上一轮的 ANCOVA 极端单位缩放线索，仅对确认的假零斜率路径增加保守
范围护栏，不扩写统计模型，不将不可表示的斜率强行补成非零浮点数。

- 本副本起点 HEAD 为 `24ecb37`，开始时工作树干净；历史交接的 HEAD 和测试数
  不是本轮状态。当前 α 已有逐列去偏移修复，本轮没有重复修改。
- 以现有 `exact_ancova()` 的 Fraction 三列设计矩阵高斯消元独立复现：
  `pre=[v*1e200 for v in (1,2,4,2,3,5)]`、
  `post=[v*1e-200 for v in (5,7,11,10,12,16)]`、`group=[0,0,0,1,1,1]`。
  数学斜率非零但转为 float 为零；独立组效应可表示为约
  `3.0000000000000005e-200`，旧函数却以假零斜率返回
  `4.9999999999999993e-200`，约为正确值的 5/3。此为本轮实测数学反例，
  不是真人数据或研究结果；四位小数字符串显示零本身不是缺陷依据。
- `anova_effect_size()` 在恢复斜率后、计算组差前检查
  `cross != 0 and slope == 0`，成立则抛出不含测量值的 `ValueError`。
  同时覆盖缩放比值先下溢和非零比值乘系数后下溢两条路径。CLI 沿用已有静态错误
  出口：退出码 2、空 stdout、脱敏 stderr；不返回看似有效但丢失校正项的组差。
- 新增 5 项函数与 2 项 CLI 回归：正负斜率、行排列、组别互换、失败输入不变性、
  非零比值乘积下溢、可表示的正负次正规斜率、极端单位下真正零斜率（含非恒定
  后测）、前后测安全异尺度 Fraction 对照，以及 CSV 只读与隔离子进程失败契约。
  数学测试 **93 → 98**，CLI **32 → 34**，研究总计 **125 → 132**。
- 只改 `research/metrics.py`、`research/test_metrics.py`、
  `research/test_metrics_cli.py`、`research/README.md`、`research/HANDOFF.md`。
  未改 QA 文件、依赖、统计公式、标签方向、返回字段、架构或 BYOK，未暂存、提交、
  推送或改写 Git 历史。研究 README 已同步机制、计数和保守拒绝边界。

## 开发过程（不列入终态 checks）

新增 7 项回归后、修改实现前执行：

```bash
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m pytest research -q -p no:cacheprovider --tb=short -k 'slope_scale_underflow or slope_product_underflow or subnormal_slope or true_zero_slope or extreme_representable_separate_scales or ancova_slope_underflow'
```

实际 **4 failed、3 passed、125 deselected，0.32 秒**：两项函数未拒绝假零斜率，
两项 CLI 错以 0 成功退出。加入护栏后同一选择为 **7 passed、125 deselected，
0.16 秒**。这些开发过程不与终态套件或历史结果相加。

## 本轮实测终态验证

| 检查 | 本轮结果 |
| --- | --- |
| 全部 QA unittest（下方受限目录联合验证包装） | 143 项通过，无失败、无跳过；未新增 QA 测试 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | 132 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 132 项通过，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌算式自检通过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 148 项通过，无失败、取消或跳过；既有离线套件 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：将 TMPDIR/TEMP/TMP、
Python 临时目录缓存和 PG 启动器 ROOT 重定向至 `research/.offline-checks-*`，
关闭字节码、pytest 缓存和第三方插件自动加载，退出时自动清理。Node 下载测试临时
目录位于 `qa/.browser-download-test-*`。QA 的 HTTP、数据库、Worker、进程和 socket
均为受控替身，不代表真实后端或浏览器验收。Windows 空白检查、AST、UTF-8/EOF、
测试计数、改动范围与临时残留审计以本轮最终结构化 checks 为准。

## 边界、人工事项与下一会话

- 本步仅对已经计算为非零的缩放交叉积恢复出零斜率这一可复现路径作保守范围拒绝；
  不承诺所有中间量/效应量下溢、极端量级或病态设计均已检测或准确求解。不是任意
  精度回归，也没有新增分层/题组因素、p 值、置信区间或模型假设检验。
- 下一小步先独立核验 `effect_d = group_effect / pre_sd` 的边界：在斜率合法或确为零、
  组效应非零时，是否仍有非零 d 下溢为零而成功返回的反例。本轮未为该路径新增
  复现、回归或修复，不能作为已确认缺陷；先用独立算式及当前契约验证再决定是否改。
  不继续扩展本步斜率护栏，也不重复 α 或已有下载时序覆盖。
- 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
  前端构建、真实模型或真人研究；未访问业务库、真实作答/评分、研究文件、模型密钥
  或付费服务。未启动额外 agent、守护进程或长期服务，未发消息、申请、发布或招募。
- 专家测量结构确认、C01/题库审核、研究许可、招募、盲评和真实供应商授权仍需人工
  证据；本轮离线通过不能替代这些事项，也不阻塞继续本地可执行工程。
- 本小步完成即交接，泳道整体仍为 **status=continue**。继续只写 `qa/`、`research/`，
  临时文件留在允许目录并清理；由外部调度器开启新会话，不自行启动 agent/长期服务。

---

以下为**历史交接**；其“最新”“当前”“本步”、HEAD、测试数和下一步建议只属于
当时副本，不代表本轮新增、重新执行或当前状态。

# qa-research 历史交接（2026-11-26，α 条目常数偏移数值修复小步）

## 本步计划、实际修改与结论

只读检查 `research/metrics.py` 与现有数学/CLI 回归后，以独立 Fraction 算式确认
Cronbach's α 对条目大常数偏移不稳定：内嵌矩阵
`[[2**53, 0], [2**53 + 2, 1], [2**53 + 4, 2]]` 的精确结果是 **8/9**，
旧函数却返回 `1.1666666666666665`，CLI 输出 `alpha=1.1667 k=2 n=3`。
这不是研究样本或研究发现，而是可独立复算的数值缺陷。本步先加回归，再用逐列
去偏移做最小修复；修复后 CLI 为 `alpha=0.8889 k=2 n=3`。

- `cronbach_alpha()` 在既有完整有限矩阵校验后，各列减去该列首个观测，再沿用原
  样本方差和 α 公式。逐列平移不改变数学方差或 α；差值本身的非有限结果仍由
  `_reliability_finite()` 拒绝。不裁剪负 α，也不把大于 1 的错误值截成 1 来掩盖问题。
- 新增 4 个测试方法：独立正负/公共条目偏移的 Fraction 对照及输入不变性、行列
  排列、去偏移差值溢出拒绝、CLI 系数与只读输入。另将两项旧均值/总分溢出拒绝
  测试改为去偏移后有限结果验收；数学测试 **90 → 93**、CLI **31 → 32**，
  研究总计 **121 → 125**。未更改 ICC、ANCOVA、覆盖率或 CLI 的接口/输出字段。
- 更新研究 README 的机制、计数和保守数值边界；不承诺任意量级或所有病态矩阵的
  精度，也不将有限输出视为研究设计适用性证明。
- 当前副本实际起点 HEAD 为 `b1ffde0`，开始时工作树干净。本步只修改
  `research/metrics.py`、`research/test_metrics.py`、`research/test_metrics_cli.py`、
  `research/README.md`、`research/HANDOFF.md`；无 QA 文件改动，未改架构、BYOK、
  依赖或其他泳道，未暂存、提交、推送或改写 Git 历史。

## 开发过程（不列入终态 checks）

先新增偏移、排列与 CLI 三项回归，再执行
`PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m pytest research -k 'item_offsets or permutations_preserve_shifted_alpha' -q -p no:cacheprovider --tb=short`，
实际 **3 failed、121 deselected**，与独立反例一致；修复并完成范围回归后研究全量
通过 125 项。修复前失败只属于开发证据，不进入最终 checks，也不与最终测试数相加。

更早探索的小数矩阵 `[[0.1, 0.2, 0.3], [0.3, 0.2, 0.1]]` 在本机两行总分
均为 0.6，函数正确抛出“总分为常数，α 无定义”；探索脚本未捕获该异常而退出 1，
不能将它记为已确认缺陷或终态套件失败。

## 本步实测终态验证

| 检查 | 本步结果 |
| --- | --- |
| 全部 QA unittest（下方受限目录联合验证包装） | 143 项通过，无失败、无跳过；未新增 QA 测试 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（包装内） | 125 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（包装内） | 同一套 125 项通过，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率内嵌算式自检通过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 148 项通过，无失败、取消或跳过；既有离线套件 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：将 TMPDIR/TEMP/TMP、
Python 临时目录缓存和 PG 启动器 ROOT 重定向到 `research/.offline-checks-*`，禁用
字节码、pytest 缓存和第三方插件自动加载，退出自动清理。Node 下载测试临时目录在
`qa/.browser-download-test-*`。QA 的 HTTP、数据库、Worker、进程和 socket 为受控
替身，未启动真实 PostgreSQL。最终 Windows 兼容空白、AST、UTF-8/EOF、修改范围及
临时残留审计，以本步结构化 checks 为准；重复运行、双运行器和历史通过数均不累计。

## 尚未验证、人工事项与下一会话

- 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、
  前端构建、真实模型或真人研究；未访问业务库、真实作答/研究数据、模型密钥或付费
  服务。未启动额外 agent、守护进程或长期服务，未发消息、提交申请、发布或招募。
- 专家测量结构确认、C01/题库审核、研究许可、招募、盲评和真实供应商授权仍需人工
  证据；离线算式和测试不能替代这些验收，也不阻塞其他可执行的本地工程。
- 下一会话可先独立复现一个**尚未修复的 ANCOVA 极端单位缩放线索**：
  `pre=[v*1e200 for v in (1,2,4,2,3,5)]`、
  `post=[v*1e-200 for v in (5,7,11,10,12,16)]`、`group=[0,0,0,1,1,1]`。
  本步探索中，Fraction 高斯消元的 `group_effect` 约为 `3.0000000000000005e-200`，
  当前函数却给出 `4.9999999999999993e-200`，并返回 `slope=0.0`。
  缩放路径中的 `y_scale / x_scale` 可能先下溢；数学非零斜率本身也可能小到不能用
  float 表示，因此不能简单要求返回非零浮点斜率，须先核对返回契约和独立算式，再
  选择保守拒绝或其他最小安全处理。本步没有为它新增测试、修改实现或宣称修复；
  四位小数字符串/`d` 显示零本身也不能单独证明缺陷。
- 不继续扩展本次 α 小步或穷举历史下载时序。下一步只在独立可复现反例或具体覆盖
  缺口成立后修改，已有同等覆盖则不改；不能把源码或离线测试称为在线/研究验收。
- 本小步完成即交接，泳道整体仍为 **status=continue**。继续只写 qa/research，
  临时文件限于允许目录并清理；不接真实库/模型，不自行启动 agent/长期服务，由
  外部调度器开启新会话。

---

以下为**历史交接**；其“最新”“当前”“本步”、HEAD、测试数和下一步建议仅属于
当时副本，不代表本步新增、重新执行或当前状态。

# qa-research 历史交接（2026-11-26，API 响应体未决断连回归小步）

## 计划、实际修改与结论

只读核对 `qa/browser_e2e_downloads.mjs`、离线测试及 `qa/browser_e2e.mjs` 真实调用方后，
确认已有响应体完成后断连、响应体超时后迟到拒绝，以及下载设置/点击未决的覆盖，
不重复这些排列。本步新增两个独立时序用例：触发动作先完成、响应体读取命令已调用
且 Promise 未决时断连，随后响应体分别迟到 resolve/reject。**现有实现通过，只有
覆盖补齐，没有实现修复或产品缺陷实证**；未修改 `browser_e2e_downloads.mjs`。

- 断连前确认只触发一次、只请求一次 `Network.getResponseBody`，四个订阅和一个
  总计时器仍在，入口未完成；断连后先确认入口已拒绝，再解除响应体，不靠解除未决
  Promise 才完成入口。使用 `setImmediate` 推进 Promise 链，不依赖短时睡眠。
- 确认首个断连 Error 对象不变、四个订阅和一个计时器各清理一次。迟到成功使用
  getter 观察响应体是否被读取；迟到失败在 `--unhandled-rejections=strict` 下验证。
  再回放计时器和网络/断连事件，不恢复订阅、不重发请求、不重试触发、不重复清理。
- 当前副本真实起点 HEAD `92b3b51`，开始时工作树干净。只修改
  `qa/browser_e2e_downloads.test.mjs`、`qa/README.md`、`research/HANDOFF.md`；
  未改产品、统计实现或研究测试、架构、BYOK 或依赖，未暂存、提交、推送。

## 本步实测终态验证

| 检查 | 结果 |
| --- | --- |
| `node --unhandled-rejections=strict --test --test-name-pattern='离线 API 响应体等待' qa/browser_e2e_downloads.test.mjs` | 新增 2 项通过，无失败、无跳过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs` | 合计 148 项通过，无失败、无跳过；包含上述 2 项，不相加 |
| 全部 QA unittest（下方受限目录联合验证包装） | 143 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α / ICC(A,1) / 简化 ANCOVA d / 覆盖率与拒收率的内嵌算式自检通过 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)：临时环境变量、Python
临时目录缓存及 PG 启动器 ROOT 均限于 `research/.offline-checks-*`，关闭字节码、pytest
缓存及第三方插件自动加载，退出自动清理。完整 QA 里的 HTTP、数据库、进程和 socket
为受控替身，未执行真实 PG 启动器或访问业务库。最终 Windows 兼容空白、修改范围与
残留审计以本步结构化 checks 为准；下方同日及更早通过数、HEAD 均仅属历史。

## 边界、人工事项与下一会话

- 本步没有运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、
  系统凭据、前端构建、真实模型或真人研究；未访问业务数据库、真实作答/研究数据、
  模型密钥或付费服务。未启动额外 agent、后台服务或守护进程，未发消息、申请或发布。
- 专家测量结构确认、C01/题库审核、研究许可、招募、盲评和真实供应商授权仍需人工
  证据，不以合成样例、离线通过或源码存在替代，不阻塞其他可执行本地工程。
- 下一会话不要继续穷举本步断连/迟到结果或重复报告 state、分数、数量、证据矩阵。
  可先只读核对 `research/metrics.py` 与已有测试的输入/输出契约；仅有独立可复现
  反例或具体覆盖缺口才选一小步，已有同等覆盖则保持不变，不为制造活动修改实现。
- 本离线小步完成即交接，整体仍为 **status=continue**。继续只写 qa/research，临时
  文件留在允许目录并清理；不接真实库/模型，不自行启动 agent/长期服务，由外部
  调度器开启新会话。

---

以下为**历史交接**；其“最新”“当前”“本步”、HEAD 和测试数仅对应当时副本，
不代表本步新增、重新执行或本副本的当前状态。

# qa-research 历史交接（2026-11-26，超时重试原作答证据护栏小步）

## 本步计划、结论与修改范围

只读比对 `run_timeout()` 与 `run_full_chain()`：完整链路已保存完成轮次并核对报告证据，
超时重试却丢弃轮询结果，最终只检查报告绑定、state、质量/分数及数量。先以不存在于
原作答的引文复现 CLI 错误放行，再让超时重试复用既有证据校验；**这是 QA 验收漏检，
不是产品生成错引报告的实证**。产品评分源码只读，未修改或重复实现证据算法。

新增 **4 个测试方法、27 次受控入口调用**；evidence 定向 **4 项**、timeout_retry
**37 项**、全部 QA Python **143 项**通过，无失败、无跳过。三个集合依次包含，不相加。
研究 pytest 与隔离 unittest 分别通过**同一套 121 项**，不累计为 242；α、ICC(A,1)、
简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过。本离线小步完成即交接，泳道整体
仍为 **continue**，不等于在线端到端、真实模型或研究验收。

当前副本真实起点 HEAD 为 `b0929cc`，开始时工作树干净；下方 `abf2e81`、`7632dd0`
等仅属于历史副本。本步只改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、
`qa/README.md`、`research/HANDOFF.md`。未改产品评分、契约、统计实现/研究测试、架构
或 BYOK，未增加依赖、暂存、提交、推送或改写 Git 历史。

## 源码修改与新增覆盖

- `run_timeout()` 收集提交前轮询返回的 `COMPLETE` 轮次，要求数量等于 `len(ANSWERS)`
  （当前六轮）。FAILED、DISCARDED 或非完成结果不计入；不改变原轮询和提交策略。
- 在原最终报告复合检查中增加 criteria 列表/元素类型防御及
  `_report_evidence_matches(retry_criteria, completed_turns)`，扩展检查名称和
  `completedTurns` 证据。仍为九个验收检查项，原身份、state、质量/分数、计数、
  Worker finally、引擎释放与 CLI 汇总结构不变；失败记入 RESULTS，不提前抛异常。
- 共享证据 helper 保持不变：observed 证据必须引用本会话已确认 student 的有效句段，
  使用句段局部 Unicode code-point 区间，排除布尔偏移，并检查区间、引文精确匹配及
  唯一性。它不是完整报告 Schema，也不是发送文本、返回全文、分段及快照的全链等价审计。
- 一个正例覆盖两条证据、首末轮来源、多句段、非 BMP/ZWJ 字符及非零句段局部偏移。
  十五个报告负例覆盖 criteria 缺失/空/畸形、无 observed、无证据、非法 span、跨轮
  错绑/外部来源或句段、引文不匹配、布尔/越界偏移及最后指标的后续 span 错误。
- 十个来源负例覆盖非 student、未确认/伪真值确认、缺失 utterances/segments、重复
  句段/作答、空句段以及 FAILED/DISCARDED；后两者精确断言 `completedTurns=5`，其他
  来源负例为 6。各次仅报告复合检查失败，其余检查保持通过。
- 一个 CLI 错引负例只改最终报告最后指标的 quote，不改绑定、就绪、分数或计数。
  真实 main/summarize 显示 `8/9`、列出失败并返回 1，stderr 为空，不泄漏合成凭据；
  后续错引场景入口只记录一次调用，不代表该场景在此用例中执行。总计
  1 + 15 + 10 + 1 = 27 次调用，不是 27 个独立测试方法。
- 核对六轮作答/读取均在 submit 之前，submit 在 retry-score 之前，重试后只 GET 原
  会话及报告；同时核对 submit/retry 各一次、CSRF、零 HTTP 连接残留、Worker
  start/stop 各两次及引擎 dispose 两次。清理次数来自共享 MagicMock，不是两份独立
  真实资源证据。保留真实 ApiClient 的 JSON、Cookie、Origin、CSRF、幂等与 If-Match；
  HTTP 传输、数据库、Worker 及本步轮询为受控替身，不证明真实异步等待或进程退出。

## 开发过程与终态验证

先加 CLI 错引回归、未加证据护栏时执行 `-k cli_timeout_retry_evidence -v`：一个测试
以 `AssertionError: 1 != 0` 失败，旧 CLI 错误返回 0。此修改前预期失败只记开发过程，
不进入终态 checks。两次短文本替换因有两个匹配而安全拒绝，扩大独有上下文后只改
`run_timeout()`，没有批量替换其他场景。实现后定向及联合离线验证通过；文档定稿后
复跑终态命令，不累计重复运行或历史测试数。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry_evidence -v` | 新增 4 项通过，内部共 27 次调用，无失败、无跳过 |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 37 项通过，无失败、无跳过；包含上述 4 项 |
| 全部 QA unittest（下方受限目录联合验证包装） | 143 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | 四类内嵌算式自检通过，不是测量有效性或真人研究证据 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将 TMPDIR/TEMP/TMP、
Python 临时目录缓存及 PG 启动器 ROOT 限于 `research/.offline-checks-*`，禁用字节码、
pytest 缓存及第三方插件自动加载，退出清理沙箱，不启动真实 PostgreSQL。最终 AST、
Windows 兼容空白、UTF-8/文件尾换行、修改范围与临时残留审计以结构化 checks 为准；
残留检查限于 qa/research 及仓库根层，不扫描后擅自处理其他泳道的依赖缓存。

## 尚未验证、人工事项与下一会话

- 本步没有完整报告/回执 Schema、质量推导、维度权重重算、全部冻结字段、重试导出
  一致性或账号物理清理验收；证据来源是提交前 GET 返回的已确认学生句段，不是完整
  独立的原始发送文本/全文/分段/快照一致性证明。未修改 metrics.py 或新增研究结论。
- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、浏览器下载模块、原生
  保存、安装升级、系统凭据、前端构建、真实供应商或真人研究；未访问业务库、真实
  账号/作答/研究数据、模型密钥或付费服务。未启动额外 agent、守护进程或长期服务，
  未对外发消息、提交申请、发布或招募。专家测量结构确认、C01/题库审核、研究许可、
  招募、盲评及真实供应商授权仍需人工证据，不能以合成回归替代，不阻塞离线工程。
- 下一会话不重复 state、质量/分数、数量或本步证据排列；可先只读检查
  `qa/browser_e2e_downloads.mjs` 及其离线测试的异常分支。仅发现具体独立缺口且能受控
  复现时选择一个可验收小步；已有同等覆盖则不改，不预认产品缺陷或启动真实浏览器。
- 继续只写 qa/research，临时文件限于允许目录并清理，不接真实库/模型，不自行启动
  额外 agent/服务。每个明确小步实测后立即交接，整体目标与证据齐备前保持
  `status=continue`，由外部调度器开启新会话。

---

以下为**历史交接**；其“本次”“本步”、HEAD、测试数与续接方向仅对应当时小步，
不得替代上方最新状态或计作本步新增成果。

# 历史交接（2026-11-26，超时重试最终报告 state 护栏小步）

## 本步计划、结论与修改范围

只读核对 `run_timeout()`、报告契约及真实报告生成源码：会话就绪已受检查，但最终
报告对象自身的 state 未受检查。`contracts/schemas/report.schema.json` 要求 state
存在且恒为 `REPORT_READY`，`domain/scoring.py` 也实际生成该值。先用离线 CLI 负例
复现错误放行，再做最小修复；**这是 QA 验收漏检，不是产品报告生成缺陷**。

新增 **3 个测试方法、39 次受控入口调用**；state 定向 **3 项**、timeout_retry
**33 项**、全部 QA Python **139 项**通过，无失败、无跳过。三个测试集合依次包含，
不相加。研究 pytest 与隔离 unittest 分别通过**同一套 121 项**，不重复累计；α、
ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过。本离线小步完成即
交接，泳道整体仍为 **continue**，不是在线端到端或研究验收。

当前副本真实起点 HEAD 为 `abf2e81`，开始时工作树干净；下方 `7632dd0` 等属于
历史副本，不能沿用为本次基线。只修改 `qa/e2e_joint_acceptance.py`、
`qa/test_e2e_joint_harness.py`、`qa/README.md`、`research/HANDOFF.md`。未改后端、
契约、统计实现/研究测试、架构或 BYOK，未增加依赖、暂存、提交、推送或改写历史。

## 源码修改与新增覆盖

- `run_timeout()` 在既有最终报告复合检查中仅增加
  `retry_report.get("state") == "REPORT_READY"`，并在证据中输出 state。检查名称、
  检查项数、HTTP/身份绑定/质量分数条件、最终计数、两层 Worker finally、引擎释放
  及 CLI 汇总结构均保持不变。失败只记入 RESULTS，不提前抛异常或被后续成功覆盖。
- 合法默认 HTTP 报告替身补入 `state="REPORT_READY"`；这是修正合成响应，不是修改
  产品报告实现。保留真实 ApiClient 的 JSON、Cookie、Origin、CSRF、幂等与 If-Match
  处理；HTTP 传输、数据库、Worker 和本步轮询均为受控替身。
- 正例为 complete、partial、insufficient 各一次，状态均为 REPORT_READY；complete
  综合分 80，另两类为 null。不将 REPORT_READY 误限为 complete，也不推导质量。
- 负例为 state 缺失，以及 null、空串、纯空白、OPEN、SUBMITTED、SCORE_FAILED、
  ABANDONED、DELETING、小写、尾部空格、两个布尔值、整数、空列表、空字典、
  含合法字符串的列表、嵌套状态字典，共 **18 种**，各走一次直接入口和 CLI。
  总计 3 + 18 + 18 = 39 次调用，不是 39 个独立测试方法。只改最终 HTTP 200 报告，
  会话仍为 REPORT_READY；每次只失败报告复合检查，证据携带实际 state。
- 每次 CLI 使用真实 summarize，显示 `8/9`、列出报告失败并返回 1，stderr 为空，
  不泄漏合成凭据；后续错引入口仅断言调用一次，不代表该场景在这些子用例执行。
  检查 submit/retry 各一次、CSRF、零 HTTP 连接残留、Worker start/stop 各两次及
  引擎 dispose 两次。后两者是共享 MagicMock 的增量计数，不是两份独立真实资源。
  本步 poll_until 为单次谓词替身，不证明异步等待、进程退出或真实数据库生命周期。

## 开发过程与终态验证

新增测试后、加状态条件前，执行 `-k cli_timeout_retry_report_state -v`：1 个测试
方法内 18 个负例均失败（`AssertionError: 1 != 0`），旧 CLI 对非法状态返回 0。
这次预期复现只记过程、不进入终态 checks。加入状态条件后，定向 3 项及包含它们的
超时重试 33 项均通过；再执行受限目录联合验证，得到本次 QA 139、研究 121 的实测
结果，不沿用上一轮 136/121 的历史结论。更新文档后复跑终态命令，重复运行不累计。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry_report_state -v` | 新增 3 项通过，内部共 39 次调用，无失败、无跳过 |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 33 项通过，无失败、无跳过；包含上述 3 项 |
| 全部 QA unittest（下方受限目录联合验证包装） | 139 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | 四类内嵌算式自检通过，不是测量有效性或真人研究证据 |

沿用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将 TMPDIR/TEMP/TMP、
Python 临时目录缓存及 PG 启动器 ROOT 限于 `research/.offline-checks-*`，禁用字节码、
pytest 缓存及第三方插件自动加载，退出清理沙箱；不启动真实 PostgreSQL。最终 AST、
Windows 兼容空白、范围、UTF-8/文件尾换行及临时残留审计以结构化 checks 为准。

中途一次全树缓存审计因扫到 `services/platform/.deps` 下的 `__pycache__` 而失败；
`git check-ignore` 确认该依赖缓存被忽略。该目录不属允许修改范围，未删除或改写，
也不据此认定缓存由本步生成。最终残留审计明确检查 qa/research 及仓库根层的
`.offline-checks-*`、`__pycache__`、`.pytest_cache`，不声称全仓无依赖缓存。这次
审计口径修正只记开发过程，不将中途失败填入终态 checks。

## 尚未验证、人工事项与下一会话

- 本步不做完整报告/回执 Schema、质量推导、维度加权重算、证据与当前原作答匹配、
  导出一致性、全部冻结字段或超时场景账号物理清理。完整链路的既有检查不能自动
  证明超时重试具备同样覆盖；未运行浏览器下载模块或其他未列入上表的测试。
- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、原生保存、安装升级、
  系统凭据、前端构建、真实供应商或真人研究；未访问业务库、真实账号/作答/研究
  数据、模型密钥或付费服务。未自行启动 agent、守护进程或长期服务，未对外发消息、
  提交申请、发布或招募。专家测量结构确认、内容两轮审核、研究许可、招募、盲评及
  真实供应商授权仍需人工证据；离线通过不能替代这些事项，也不阻塞后续离线工程。
- 下一会话不重复 state、质量/分数、最终数量或查询异常排列。先只读比对
  `run_timeout()` 与 `run_full_chain()` 对证据/当前原作答一致性的已有检查；仅在
  找到具体独立缺口并可离线复现时，选择一个小护栏。有同等覆盖则保持不变，不预认
  产品缺陷，不扩张为完整 Schema、真实异步或真实研究验收。
- 继续只写 qa/research，临时文件限于允许目录并清理，不接真实库/模型，不自行启动
  额外 agent/服务。每个明确小步实测后立即交接，整体目标与证据齐备前保持
  `status=continue`，由外部调度器开启新会话。

---

以下为**历史交接**；其“本次”“本步”、HEAD、测试数与续接方向仅对应当时小步，
不得替代上方最新状态或计作本步新增成果。

# 历史交接（2026-11-26，报告质量/综合分共享护栏小步）

## 本步计划、结论与修改范围

按上一轮交接，只读对照 `run_timeout()` 最终报告、`run_full_chain()` 的质量/证据
检查与 `contracts/schemas/report.schema.json`。确认验收脚本存在实际漏检：超时重试
原先不校验质量/综合分，完整链路只比较综合分是否非空。先以布尔综合分复现 CLI
错误放行，再接入共享护栏，**只修 QA 验收口径，不声称产品评分缺陷或完整 Schema 验收**。

新增 **5 个测试方法、109 次受控入口调用**；report_score 定向 **6 项**、timeout_retry
**30 项**、全部 QA Python **136 项**通过，无失败、无跳过。report_score 包含 1 项
既有历史一致性测试，不是新增 6 项；两个定向集合有交集且均包含于全部 QA，不相加。
研究 pytest 与隔离 unittest 分别通过**同一套 121 项**，不重复累计；α、ICC(A,1)、
简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过。本离线小步完成即交接，泳道整体
仍为 **continue**，不是在线端到端、真实模型或研究验收。

仅修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`、
`research/HANDOFF.md`。当前副本本轮实测起点 HEAD 为 `7632dd0`、工作树干净；历史
交接的其他 HEAD 只属于历史副本。未改后端、契约、内容、统计实现/研究测试、架构或
BYOK，未增加依赖、暂存、提交、推送、发布或改写 Git 历史。

## 源码修改与新增覆盖

- 新共享 `_report_score_matches()`：complete 必须有 0–100（含端点）的有限数值，
  使用精确 int/float 类型排除 Python bool；范围比较同时拒绝 NaN 和正负无穷。
  partial/insufficient 只接受综合分缺失或 null；质量缺失、未知或错误类型均失败。
  非完整报告允许省略分数字段，与当前契约未将 overallScore 列入 required 一致。
  这只校验质量/综合分口径，不推导质量、不重算维度聚合、不验证全部报告结构。
- 完整链路以共享护栏替换“非空当且仅当 complete”的弱检查；超时重试在既有 HTTP/
  身份绑定复合检查中附加同一护栏，扩展检查名称与质量/分数证据，不新增验收检查项。
  原报告绑定、最终计数、资源 finally 及 CLI 汇总结构保持不变，既有事件断言同步更新。
- 两条路径各接受 8 个输入（complete 的 0、1、80.5、100，以及两类非完整质量的省略/
  null 分数），各拒绝 46 个输入（非法质量、缺失 complete 分数、布尔/字符串/容器、
  越界及非有限数）。加 CLI 布尔分数负例一次，共 109 次调用，不是 109 个独立测试。
  NaN/±Infinity 是对抗输入，不声称它们属于合法 JSON 或真实服务正常响应。
- 完整链路同步调整合成历史/导出分数和非完整质量的成长基线，使合法质量分支一致；
  每次核对综合分检查结果、零 HTTP 连接残留、两次删除及 CSRF，合法输入要求全部
  检查通过。非法输入可同时触发其他既有一致性失败，不声称只失败一项。
- 超时路径复用既有回执/报告 helper，核对 submit/retry 各一次、Worker start/stop
  各两次、两次引擎释放及零 HTTP 连接残留，并要求其他检查保持通过。此处为共享
  mock 计数，不是两份独立进程或数据库生命周期证据；轮询为单次谓词替身。
- CLI 对 complete 布尔分数记录一项失败，真实汇总显示 `8/9`、返回 1，stderr 为空，
  无合成凭据泄漏；仍调用一次受控错引入口。错引入口只记录调用，并未在该用例执行。
  资源释放计数与 CSRF 同时检查；不冒充真实异步超时、恢复或操作系统进程退出。
- 保留真实 ApiClient 的 JSON、Cookie、Origin、CSRF、幂等及 If-Match 处理；HTTP
  传输、数据库、Worker 和轮询为受控替身，不接真实 API、业务库或供应商。

## 开发过程与终态验证

先加入 CLI 布尔综合分回归，旧入口返回 0，单测以 `AssertionError: 1 != 0` 失败，
确认的是验收脚本漏检，不是产品评分故障。随后加入共享护栏，report_score 定向通过。
该修改前失败只记过程，不进入终态 checks。先执行定向与联合验证，再更新文档；
文档定稿后复跑终态命令，不累计重复运行、历史结果或不同 runner 的同套研究测试。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k report_score -v` | 6 项通过，含新增 5 方法/109 调用与既有 1 方法，无失败、无跳过 |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 30 项通过，含本步新增的超时/CLI 3 方法，无失败、无跳过 |
| 全部 QA unittest（下方受限目录联合验证包装） | 136 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | 四类内嵌算式自检通过，不是测量有效性或真人研究证据 |

使用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将 TMPDIR/TEMP/TMP、
Python 临时目录缓存及 PG 启动器 ROOT 限制于 `research/.offline-checks-*`，禁用
字节码、pytest 缓存及第三方插件自动加载，退出清理沙箱。最终 AST、Windows 兼容
空白、变更范围、UTF-8/文件尾换行及临时残留审计以结构化 checks 为准。

## 未验证边界、人工事项与下一步

- 未补齐完整回执/报告 Schema、质量推导、维度加权重算、证据与当前原作答匹配、
  导出一致性、全部冻结字段或本超时场景账号清理；完整链路已有的证据/导出检查不能
  自动代表超时重试也有同样覆盖。报告其余字段不在本步验收范围。
- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、浏览器下载模块、
  原生保存、安装升级、系统凭据、前端构建、真实供应商或真人研究。未访问业务库、
  真实账号/作答/研究数据、模型密钥或付费服务；未启动额外 agent、守护进程或长期
  服务，未对外发消息、提交申请、发布或招募。专家测量结构确认、内容两轮审核、
  研究许可、招募、盲评及真实供应商授权仍需人工证据，不能以离线通过替代。
- 下一会话不重复质量/分数排列、最终数量或查询异常排列。先只读核对超时重试最终
  报告自身的 `state=REPORT_READY` 是否与会话终态、当前契约及既有测试一致；仅在
  确认实际漏检或独立负例缺失后，选一个可离线验收的小护栏。已有覆盖则保持不变，
  再检查其他报告一致性缺口；不先声称缺陷，不扩张为完整 Schema 或真实异步验收。
- 继续只写 qa/research，临时文件留在允许目录并清理，不接真实库/模型、不自行
  启动额外 agent/服务。完成一个明确小步即交接；整体目标与实测齐备前保持
  `status=continue`，由外部调度器开新会话续接。

---

以下为**历史交接**；其“本次”“本步”和续接方向只对应当时小步，最新状态以上方为准。

# 历史交接（2026-11-26，评分超时—重试最终数量负例小步）

## 本步计划、结论与修改范围

按上一轮交接，只读核对 `run_timeout()` 最终 reports / assessment_snapshots 数量断言、
既有合法 `(1,1)` 正例、查询异常回归及 CLI 汇总。确认数量断言本身已正确，但缺少计数值
负例。本步只补 **2 个测试方法、8 次受控入口调用**：四种计数组合分别走直接入口和 CLI。
**不修改 QA 入口、产品实现或统计源码，不声称修复产品缺陷。**

新增数量定向 **2 项**、timeout_retry **27 项**、全部 QA Python **131 项**通过，无失败、
无跳过；2 项包含在 27 项中，27 项包含在 131 项中，不相加。研究 pytest 与隔离 unittest
分别通过**同一套 121 项**，不重复累计；四类统计内嵌算式自检通过。
本离线小步完成即交接，泳道整体仍为 **continue**，不是在线端到端或研究验收。

只修改 `qa/test_e2e_joint_harness.py`、`qa/README.md`、`research/HANDOFF.md`。
本副本本轮实测起点 HEAD 为 `eef098b`、工作树干净；历史交接中的其他 HEAD 不适用于
当前副本。未改后端、契约、内容、统计实现/研究测试、架构或 BYOK，未增加依赖、暂存、
提交、推送、发布或改写 Git 历史。

## 源码实现与新增覆盖

- 现有实现先在故障阶段确认零报告，再恢复健康 Worker、授权同一快照重试、核对就绪
  状态及最终报告绑定，最后要求报告和快照均恰好一份。`check()` 记录失败但不抛异常，
  CLI 继续下一场景并由真实 `summarize()` 返回 1；本步只验证原有行为。
- 新 helper `run_timeout_retry_counts_case()` 分别注入 `(reports, snapshots)` 为
  `(0,1)`、`(2,1)`、`(1,0)`、`(1,2)`；每次只让最终数量检查失败并保留精确计数证据。
  故障阶段零报告、授权重试、原快照复用、REPORT_READY 和报告身份绑定均保持通过。
  这与历史查询 execute 抛错不同：查询成功返回整数，只让数量断言为假。
- 直接入口正常返回 None，失败记录不丢失；CLI stderr 为空，继续一次受控错引入口，
  调用真实汇总显示 `8/9` 通过、列出数量失败及具体值，返回 1，不走隐藏异常出口，
  输出不泄露合成凭据。错引入口只记录调用，不冒充该场景在这里已执行。
- 每次使用两份独立引擎/连接，精确核对故障 reports 与最终 reports、snapshots 三次
  查询的 SQL 和原 session 参数，各 scalar 恰好调用一次；连接均正常退出，两个引擎
  各释放一次。两份独立 Worker 各 start/stop 一次，每个 HTTP 连接 close 一次且零残留。
- 验证六轮原作答、submit/retry-score 各一次，重试后只有同会话 GET 和最终报告 GET；
  最终两次查询、连接退出、引擎释放、数量失败检查、健康 Worker 停止依次完成，CLI
  后续错引入口在停止后调用。故障 Worker 停止早于健康 Worker 启动。
- HTTP 保留真实 ApiClient 的 JSON、Cookie、Origin、CSRF、幂等及 If-Match 处理；
  网络、数据库、Worker 和轮询均为受控替身，不证明真实数据库或进程生命周期行为。

## 本次实测、历史记录与终态验证

新增两项首次执行即通过，本轮没有测试失败或产品缺陷复现。先完成定向与受限目录
联合验证，再更新文档；文档定稿后复跑终态命令，不累计多次运行。上一小步的查询异常
及更早传输/deadline/503 恢复记录保留于下方，均不计本步新增。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry_counts -v` | 新增 2 项通过，内部共 8 次入口调用，无失败、无跳过 |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 27 项通过，无失败、无跳过；含新增 2 项 |
| 全部 QA unittest（下方受限目录联合验证包装） | 131 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，不与 pytest 累计 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过 |

使用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将临时环境变量、Python
临时目录缓存及 PG 启动器 ROOT 限制在 `research/.offline-checks-*`，关闭字节码、pytest
缓存和第三方插件自动加载，退出清理沙箱。最终 AST、Windows 兼容空白、变更范围、
文件尾换行及临时残留审计以结构化 checks 为准。

## 尚未验证、人工事项与下一步

- 本步只补四种整数计数组合，不覆盖驱动故障、类型转换、连接清理复合异常、实际
  数据库损坏或真实异步竞态；合法 `(1,1)` 仍使用原有正例，不重写实现。
- 完整回执/报告 Schema、全部冻结字段、质量/评分/证据/导出一致性及本场景账号清理
  尚未补齐。未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、浏览器下载
  模块、原生保存、安装升级、系统凭据、前端构建、真实供应商或真人研究。
- 未访问业务库、真实账号/作答/研究数据、模型密钥或付费服务；未启动额外 agent、
  守护进程或长期服务，未对外发消息、提交申请、发布或招募。专家测量结构确认、内容
  两轮审核、研究许可、招募、盲评与真实供应商授权仍需人工证据，不以离线通过替代。
- 下一会话不再重复最终数量或查询异常排列。优先只读对照 `run_timeout()` 最终报告
  与 `run_full_chain()` 已有质量/证据校验及当前契约，选择一个确有缺口、可离线验收的
  报告一致性护栏；若已有覆盖则保持不变，不先声称缺陷，也不宣称完整 Schema 验收。
- 继续只写 qa/research，临时数据留在允许目录内并清理，不接真实库/模型、不自行
  启动额外 agent/服务。完成下一明确小步即交接；整体目标与实测齐备前保持
  `status=continue`，由外部调度器开新会话续接。

---

以下为**历史交接**；其“本次”“本步”和续接方向只对应当时小步，最新状态以上方为准。

# 历史交接（2026-11-26，评分超时—重试最终报告计数查询异常小步）

## 本步计划、结论与修改范围

按上一轮交接，核对 `run_timeout()` 重试后的最终 `reports` / `assessment_snapshots`
计数、连接上下文、两层 finally、CLI 异常出口及已有专项回归。单报告清理和数据库工厂
异常已有覆盖，但不能替代该阶段的 `execute` 异常。本步只选**最终 reports 计数查询
抛错**，已有实现正确，**只补回归，不修改 QA 入口或产品实现，不声称修复产品缺陷**。

新增 **2 个测试方法、2 次受控入口调用**：直接 `run_timeout()` 一次，CLI 一次。
新增定向 **2 项**、timeout_retry **25 项**、全部 QA Python **129 项**通过，无失败、
无跳过；2 项包含在 25 项中，25 项包含在 129 项中，不相加。研究 pytest 与隔离
unittest 分别通过**同一套 121 项**，不重复累计；四类统计内嵌算式自检通过。
本离线小步完成即交接，泳道整体仍为 **continue**，不是完整在线端到端或研究验收。

只修改 `qa/test_e2e_joint_harness.py`、`qa/README.md`、`research/HANDOFF.md`。
本副本本轮实测起点 HEAD 为 `5fc2466`、工作树干净；没有沿用历史交接的其他 HEAD。
未改后端、契约、统计源码/研究测试、浏览器下载模块、架构或 BYOK，未增加依赖、暂存、
提交、推送、发布或改写 Git 历史。

## 源码依据与新增覆盖

- `run_timeout()` 的最终报告与快照计数共用第二个连接上下文，外层 finally 释放
  引擎，再由健康阶段 finally 停止 Worker；CLI 原有 `except Exception` 隐藏原始
  异常并返回 1。本步没有发现需要修改实现的缺陷。
- 新 helper `run_timeout_retry_count_query_error_case()` 保留真实 `ApiClient` 的 JSON、
  Cookie、Origin、CSRF、幂等与 If-Match；HTTP、数据库和 Worker 为受控替身。六轮
  作答及故障/恢复轮询均用单次谓词替身，不重复本步以前的真实轮询/传输故障注入。
- 使用两份独立引擎/连接。第一份正常完成 SCORE_FAILED 零报告查询；第二份只在最终
  reports 计数的 `execute` 抛出同一个合成 RuntimeError。两次查询均精确检查 SQL 与
  原 session 参数，第二份只执行一次，不执行其后的快照查询，不记录最终数量成功。
- 直接入口传播同一个异常对象；CLI 返回 1，stderr 含“原始异常已隐藏”，输出不含
  原始异常、合成查询秘密、原始/URL 编码凭据或 traceback。两入口均不调用后续
  `run_misquote()` 或正常 `summarize()`，不输出验收汇总。
- 故障阶段零报告、重试回执、沿用原快照、REPORT_READY 和最终报告身份绑定均先通过；
  这些通过项不能代替整个场景的终态成功。submit/retry-score 各一次；重试后只有同
  会话 GET 与最终报告 GET，报告 GET 总共两次（先 409、后 200）。
- 每个已建 HTTP 连接 close 恰好一次、零连接残留；两份独立 Worker 各 start/stop
  恰好一次，故障 Worker 停止早于健康 Worker 启动。两份独立数据库引擎各 connect、
  进入上下文、execute、dispose 一次；第一连接正常退出，第二连接退出参数中的异常
  类型、对象及非空 traceback 与注入相符。
- 精确验证“最终报告 GET → 报告 HTTP 连接关闭 → 报告绑定检查 → reports 查询抛错
  → 数据库连接退出 → 引擎释放 → 健康 Worker 停止”的顺序。数据库/进程均为替身，
  不是实际驱动异常或真实资源生命周期证据。

## 本次实测与开发过程

新增两项首次执行即通过，没有本轮测试失败或产品缺陷复现。开发期间一次无变化编辑
被工具拒绝，未改文件；随后移除重复的脱敏断言，复用现有检查。先完成定向与联合
验证，再更新文档；文档定稿后复跑终态命令，不累计多次运行。以前的 503 恢复、读取
异常、deadline 与报告传输记录均保留为历史，不是本步新增。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry_count_query_error -v` | 新增 2 项通过，无失败、无跳过 |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 25 项通过，无失败、无跳过；含新增 2 方法/2 调用 |
| 全部 QA unittest（下方受限目录联合验证包装） | 129 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过 |

使用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将临时文件及 PG 启动器
ROOT 限制在 `research/.offline-checks-*`，禁用字节码、pytest 缓存和第三方插件自动加载，
退出清理沙箱。AST、Windows 兼容空白、暂存/未跟踪范围、尾部换行与临时残留审计以
最终结构化 checks 为准。未独立重跑整个入口模块或 Node 下载测试；前者包含在全部 QA 中。

## 未验证边界、人工事项与下一步

- 本步只覆盖最终 reports 计数 `execute` 的单一异常；不覆盖 scalar 转换、快照查询、
  连接创建/进入/退出失败、dispose/stop 复合异常或真实数据库故障。不将本步失败位置
  扩写成整个查询链已验收，也不重复已有传输、deadline 与 503 恢复场景。
- 完整回执/报告 Schema、冻结字段、质量/评分/证据/导出一致性及该场景账号清理仍未
  补齐。未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、浏览器下载模块、
  原生保存、安装升级、系统凭据、前端构建、真实供应商或真人研究。
- 未访问业务库、真实账号/作答/研究数据、模型密钥或付费服务；未启动额外 agent、
  守护进程或长期服务，未对外发消息、提交申请、发布或招募。专家测量结构确认、内容
  两轮审核、研究许可、招募、盲评及真实供应商授权仍需人工证据，不以离线回归替代。
- 下一会话先只读核对 `run_timeout()` 最终数量断言是否有独立负例。当前报告绑定及
  查询抛错回归不等于计数值负例；若确缺，优先补 reports/snapshots 为 `(0,1)`、
  `(2,1)`、`(1,0)`、`(1,2)` 时数量检查失败，以及 CLI 真实汇总返回 1 但仍完成
  清理的回归。合法 `(1,1)` 已有正例，不重写实现或重复本步故障排列。
- 继续仅写 qa/research，临时文件留在副本允许目录并清理，不接真实库/模型、不自行
  启动额外 agent/服务。完成一个明确小步即交接；整体目标与实测齐备前保持
  `status=continue`，由外部调度器开新会话续接。

---

以下为**历史交接**；其“本次”“本步”和续接方向只对应当时小步，最新状态以上方为准。

# 历史交接（2026-11-26，评分超时—重试终态会话 503 后恢复小步）

## 本步计划、结论与修改范围

按上一轮交接，只读核对 retry-score 后的终态会话 GET、真实 `ApiClient.request()`、
`poll_until()`、报告绑定/计数和已有回归。现有 `_poll_ready()` 对非 200 返回 None，
真实轮询等待后继续；读取异常与 deadline 已有定点回归，但缺少短暂非 200 后恢复。
本步只选 HTTP 503→200，**只新增回归，不修改实现，不声称修复产品缺陷**。

新增 **2 个测试方法、2 次受控入口调用**：直接 `run_timeout()` 一次，CLI 一次。
恢复定向 **2 项**、timeout_retry **23 项**、全部 QA Python **127 项**通过，无失败、
无跳过。2 项包含在 23 项中，23 项包含在 127 项中，不相加。研究 pytest 与隔离
unittest 分别通过**同一套 121 项**，不是 242 个不同测试；四类统计内嵌算式自检通过。
本离线小步完成即交接，泳道整体仍为 **continue**，不是完整在线端到端或研究验收。

只修改 `qa/test_e2e_joint_harness.py`、`qa/README.md`、`research/HANDOFF.md`。
本副本本轮实测起点 HEAD 为 `9a9d4ee`、工作树干净；没有沿用历史交接的其他 HEAD。
未改 QA 入口、产品后端、契约、统计源码/研究测试、浏览器下载模块、架构或 BYOK；
未增加依赖、提交、暂存、推送、发布或改写 Git 历史。

## 源码依据与新增覆盖

- `run_timeout()` 的 `_poll_ready()` 先检查 HTTP 200，再检查 `REPORT_READY`；
  `poll_until()` 对假值 sleep 后继续。已有实现可完成本步恢复，不需要产品或入口改动。
- 新 helper `run_timeout_retry_poll_recovery_case()` 保留真实 `ApiClient` 的 JSON、
  Cookie、Origin、CSRF、幂等及 If-Match 路径。仅在成功 retry-score 后匹配原会话 GET，
  第一次状态设为 503，第二次保持 200；两次正文均为合法 REPORT_READY 合成视图。
  首次故意只改 HTTP 状态，避免非终态正文掩盖缺失的状态检查。这是受控对抗输入，
  不声称真实服务会对 503 返回就绪会话。重试前 revision GET、六轮作答、SCORE_FAILED
  和首次 409 报告均不受影响，不向 `/report` 注入故障。
- 仅 timeout=180、interval=1.5 的终态调用运行真实 `poll_until()`；六轮和故障终态
  仍为单次谓词替身。受控单调时钟实际读取 1000、1000、1001.5，恰好一次 sleep(1.5)，
  第二次 GET 成功后返回第二份正文，不消耗备用 1180 截止值；不等待真实 180 秒或 1.5 秒。
- 精确检查“503 会话连接关闭 → sleep → 第二次 GET/200 → 连接关闭 → 轮询恢复 →
  REPORT_READY 检查 → 最终报告读取/绑定”。恢复后原 session、原提交 snapshot、创建时
  release 绑定通过，一报告/一快照计数通过；submit、retry-score 各一次，重试后请求
  恰好为两次会话 GET 和一次报告 GET，报告总共两次（首次 409、最终 200）。
- 直接入口正常返回 None；CLI 返回 0、stderr 为空，调用一次受控错引入口和一次真实
  `summarize()`，输出包含正常汇总且不泄露合成凭据。错引入口此处只记录调用，不冒充
  该场景实际执行；直接入口不调用错引或汇总。
- 每次两份独立 Worker 各 start/stop 恰好一次，每个已建 HTTP 连接 close 恰好一次、
  零连接残留；故障 Worker 停止早于健康 Worker 启动。两次引擎创建/释放、三次计数查询，
  最终连接/引擎释放及数量检查后才停止健康 Worker，CLI 后续错引入口在停止之后。
  数据库和进程均为受控替身，不是真实资源生命周期证据。

## 本次实测与开发过程

新增两项回归首次执行即通过，没有本轮测试失败或产品缺陷复现。先执行新增恢复定向、
timeout_retry 集合及联合验证，再完成文档；文档定稿后复跑终态命令，不累计多次运行。
上一小步的读取异常、deadline、报告传输注入及其开发记录保留为历史，不算本次新增。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry_poll_recovery -v` | 新增 2 项通过，无失败、无跳过 |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 23 项通过，无失败、无跳过；含新增 2 方法/2 调用 |
| 全部 QA unittest（下方受限目录联合验证包装） | 127 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过 |

使用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将临时文件及 PG 启动器
ROOT 限制在 `research/.offline-checks-*`，禁用字节码、pytest 缓存和第三方插件自动加载，
退出清理沙箱。AST、Windows 兼容空白、暂存/未跟踪范围、尾部换行及临时残留审计以
最终结构化 checks 为准。未独立重跑整个入口模块或 Node 下载测试；前者包含在全部 QA 中。

## 未验证边界、人工事项与下一步

- 本步仅覆盖 503 一次后恢复，不扩展其他非 200、多次失败、最后一轮成功、畸形 200
  正文、真实网络等待或复合清理异常；已有 read 异常/deadline/报告传输回归不重复新增。
  完整回执/报告 Schema、冻结字段、质量/评分/证据/导出一致性及该场景账号清理未补齐。
- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、下载模块、原生保存、
  安装升级、系统凭据、前端构建、真实供应商或真人研究。未访问业务数据库、真实账号/
  作答/研究数据、模型密钥或付费服务，未启动额外 agent、守护进程或长期服务，未对外
  发消息、提交申请、发布或招募。专家测量结构确认、内容两轮审核、研究许可、招募、
  盲评和真实供应商授权仍需人工证据，不以离线回归替代。
- 下一会话先只读核对重试恢复后的最终计数查询抛错是否已有定点回归。当前源码的
  查询外层有 engine.dispose() 与 healthy.stop() 的 finally；已有单报告清理测试及
  CLI 数据库工厂异常不等于该阶段 execute 异常覆盖。若确有缺口，只选最终 reports
  计数的 execute 抛错，验证直接入口同异常传播、CLI 脱敏退出、引擎/连接及两份独立
  Worker 清理；不接真实数据库，不扩展其他查询阶段或重复本步 503 恢复。
- 继续仅写 qa/research，临时数据留在副本允许目录并清理，不接真实库/模型、不自行
  启动额外 agent/服务。完成一个明确小步即交接；整体目标与实测证据齐备前保持
  `status=continue`，由外部调度器开新会话续接。

---

以下为**历史交接**；其“本次”“本步”和续接方向只对应当时小步，最新状态以上方为准。

# 历史交接（2026-11-26，评分超时—重试终态会话读取异常小步）

## 本步计划、结论与修改范围

按上一轮交接，只读核对 retry-score 后的终态会话 GET、真实 `ApiClient.request()`、
`poll_until()`、健康 Worker 的 finally、CLI 异常出口及已有专项/通用回归。已有最终
报告三阶段传输和终态 deadline 回归，未覆盖本次会话 GET 读取异常。本步只选响应体
`read` 抛错，**只新增回归，不修改实现，不声称修复产品缺陷**。

新增 **2 个测试方法、2 次受控入口调用**：直接 `run_timeout()` 一次，CLI 一次。
定向 timeout_retry **21 项**、全部 QA Python **125 项**通过，无失败、无跳过；
21 项已包含在 125 项中，不能相加。研究 pytest 与隔离 unittest 分别通过**同一套
121 项**，不是 242 个不同测试；四类统计内嵌算式自检通过。本离线小步完成即交接，
泳道整体仍为 **continue**，不是完整在线端到端、产品或研究验收。

只修改 `qa/test_e2e_joint_harness.py`、`qa/README.md`、`research/HANDOFF.md`。
本副本本轮实测起点 HEAD 为 `4b4e167`、工作树干净；没有沿用旧交接的其他 HEAD。
未改 QA 入口、产品后端、契约、统计源码/研究测试、浏览器下载模块、架构或 BYOK；
未增加依赖、提交、暂存、推送、发布或改写 Git 历史。

## 源码依据与新增覆盖

- `ApiClient.request()` 的 finally 已关闭创建的连接；真实 `poll_until()` 不捕获
  谓词传输异常，`run_timeout()` 的健康阶段 finally 仍停止 Worker。异常早于
  REPORT_READY 检查、最终报告读取及最终计数；CLI 进入受控异常出口而非正常汇总。
- 新 helper `run_timeout_retry_poll_transport_case()` 保留真实 `ApiClient` 的 JSON、
  Cookie、Origin、CSRF、幂等及 If-Match 路径。只在成功 retry-score 后精确匹配原
  session GET，将其响应体 `read` 换为抛出同一个 `ConnectionResetError` 的替身。
  注入前该受控响应为 HTTP 200；不破坏重试前 revision GET、六轮作答、故障终态轮询
  或首次 409 报告，不把异常注入到 `/report`。
- 六轮及 SCORE_FAILED 轮询仍使用单次谓词替身；仅 timeout=180、interval=1.5 的
  重试终态调用运行真实 `poll_until()`。受控时钟实际读取 1000、1000 两次，响应体
  抛错后不 sleep、不读第三次时钟、不发第二次终态 GET。备用 1180 截止值仅防止回归
  变成无限等待，本例不耗尽 deadline，不重复上一小步。
- 直接调用传播同一个异常对象；CLI 返回 1、stderr 含“原始异常已隐藏”，输出不含
  原始异常、合成查询秘密、原始/URL 编码凭据或 traceback。两种入口均不调用
  `run_misquote()` / `summarize()`；不是普通断言失败后继续汇总的路径。
- 每次创建两份独立 Worker，故障和健康 Worker 各 start/stop 恰好一次；每个已建 HTTP
  连接 close 恰好一次、零连接残留。精确核对“原快照通过检查 → 终态会话 GET → read
  抛错 → 会话连接关闭 → 健康 Worker 停止”，以及故障 Worker 停止早于健康 Worker 启动。
- 只完成故障阶段一次引擎创建、一次报告计数查询、一次释放。重试回执与原快照检查均
  已通过；REPORT_READY、最终报告绑定和最终报告/快照数量检查均不得出现。已有检查
  通过不代表整段验收成功。submit/retry-score 各一次，重试后仅一次会话 GET，报告
  GET 仅此前的 409 一次，不执行最终报告或第二次引擎创建。

## 本次实测与开发过程

新增两项回归首次执行即通过，没有产品缺陷或测试失败复现。先运行新增定向与联合
验证，再完成文档；文档定稿后复跑终态命令，不累计多次运行数量。期间一次无变化
编辑被工具拒绝，未改文件，不是测试失败；临时增加的重复脱敏断言已移除，复用现有
`assert_no_cli_secrets()` 覆盖查询秘密、凭据与 traceback。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry_poll_transport -v` | 新增 2 项通过，无失败、无跳过 |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 21 项通过，无失败、无跳过；含新增 2 方法/2 调用 |
| 改动测试文件 `ast.parse` | 不生成字节码；最终结果见结构化 checks |
| 全部 QA unittest（下方受限目录联合验证包装） | 125 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过 |

使用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将临时文件及 PG 启动器
ROOT 限制在 `research/.offline-checks-*`，禁用字节码、pytest 缓存和第三方插件自动加载，
退出清理沙箱。Windows 兼容空白、暂存/未跟踪范围、尾部换行及临时残留审计以最终
结构化 checks 为准。未独立重跑整个入口模块或 Node 下载测试；前者包含在全部 QA 中。

## 未验证边界、人工事项与下一步

- 本步仅覆盖重试终态会话 GET 响应体 `read` 的单一异常。未新增同目标 `request` /
  `getresponse`、连接构造/关闭、复合清理异常、非 200 后恢复、最后一轮才成功或真实
  网络等待测试；不预设未覆盖分支有实现缺陷，已有报告三阶段回归不是会话 GET 全阶段验证。
- 完整回执/报告 Schema、冻结字段、质量/评分/证据/导出一致性和该超时场景账号清理
  未在本步补齐。未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、下载模块、
  原生保存、安装升级、系统凭据、前端构建、真实供应商或真人研究。
- 未访问业务数据库、真实账号/作答/研究数据、模型密钥或付费服务，未启动额外 agent、
  守护进程或长期服务，未对外发消息、提交申请、发布或招募。专家测量结构确认、内容
  两轮审核、研究许可、招募、盲评和真实供应商授权仍需人工证据，不以离线回归替代。
- 下一会话先只读核对重试终态会话 GET 的非 200 后恢复是否已有定点回归；若确有缺口，
  只选一个非 200 状态，验证真实轮询按间隔继续、恢复 REPORT_READY 后报告绑定及计数
  正常完成。实现正确就只补测试，不再扩展本次 read 异常或重复 deadline/报告传输注入。
- 继续仅写 qa/research，临时数据留在副本允许目录并清理，不接真实库/模型、不自行
  启动额外 agent/服务。完成一个明确小步即交接；整体目标与实测证据齐备前保持
  `status=continue`，由外部调度器开新会话续接。

---

以下为**历史交接**；其“本次”“本步”和续接方向只对应当时小步，最新状态以上方为准。

# 历史交接（2026-11-26，评分超时—重试终态轮询截止小步）

## 本步计划、结论与修改范围

按上一轮交接，先只读核对真实 `poll_until()`、`run_timeout()`、CLI 汇总与匹配测试。
既有重试回执、报告绑定和最终报告传输 helper 都将轮询替换为一次谓词调用，尚未覆盖
重试终态真实截止路径。本步只选“HTTP 200 会话视图一直为 SUBMITTED，耗尽 deadline”
这一个分支，**只新增回归，不修改实现，不声称修复产品缺陷**。

新增 **2 个测试方法、2 次受控入口调用**：直接 `run_timeout()` 一次，CLI 一次。
定向 timeout_retry **19 项**、全部 QA Python **123 项**通过，无失败、无跳过；
19 项已包含在 123 项中，不能相加。研究 pytest 与隔离 unittest 分别通过**同一套
121 项**，不是 242 个不同测试；四类统计内嵌算式自检通过。本离线小步完成即交接，
泳道整体仍为 **continue**，不是完整在线端到端、产品或研究验收。

只修改 `qa/test_e2e_joint_harness.py`、`qa/README.md`、`research/HANDOFF.md`。
未改 QA 入口、产品后端、契约、统计源码/研究测试、浏览器下载模块、架构或 BYOK；
未增加依赖、提交、推送、发布或改写 Git 历史。

## 源码依据与新增覆盖

- `poll_until()` 用 `time.monotonic()` 计算绝对 deadline，严格小于 deadline 才调用
  谓词；假值后 sleep，截止时返回最后的假值而不抛异常。`_poll_ready()` 对非终态
  HTTP 200 会话返回 None，因此此场景属于验收断言失败，不是传输异常。
- `run_timeout()` 已将“重试后 REPORT_READY”失败累积到 RESULTS，继续读取报告和
  查询报告/快照数量，最后停止健康 Worker。CLI 正常继续 `run_misquote()`，由真实
  `summarize()` 根据所有失败返回 1；不套用上一小步异常路径“不运行后续场景/汇总”的预期。
- 新 helper 保留真实 `ApiClient` 的 JSON、Cookie、Origin、CSRF、幂等及 If-Match 路径。
  只在 retry-score 之后将两次会话 GET 的 HTTP 200 对象视图改为 SUBMITTED；替身内部
  状态仍有合法报告，故随后报告绑定及一报告/一快照检查成功，刻意验证后续成功不能
  掩盖前面的终态超时。不是模拟真实后端异步状态传播。
- 六轮作答及 SCORE_FAILED 轮询仍以单次谓词运行；仅 timeout=180、interval=1.5
  的重试终态调用执行真实 `poll_until()`。单调时钟序列为 1000、1000、1178.5、1180，
  核对四次读时钟、两次 sleep(1.5)、两次终态 GET，恰到 deadline 不再第三次 GET；
  不等待真实 180 秒，也不声称全部 120 个轮询间隔或真实时钟精度已验证。
- 直接入口正常返回 None；唯一失败为“重试后 REPORT_READY / state=None”，最终报告
  绑定及数量均通过。CLI 仍调用一次受控错引入口和一次真实汇总、返回 1、stderr 为空，
  输出不泄露合成数据库凭据或 traceback。错引入口此处只记录调用，不冒充其场景执行。
- 每次独立创建故障与健康 Worker，各 start/stop 恰好一次；每个已建立 HTTP 连接
  close 恰好一次、零连接残留。核对两次引擎创建/释放、三次数量查询、原会话 submit
  和 retry-score 各一次，以及“轮询截止 → 终态失败 → 最终报告 → 最终计数/释放 →
  健康 Worker 停止 → CLI 后续错引入口”的调用顺序。进程及数据库均为替身。

## 本次实测与开发过程

新增两项回归首次执行即通过，没有测试失败或产品缺陷复现。先执行定向和联合验证，
补齐文档后再复跑终态验证；不累计中途运行次数，也不沿用上一轮 17/121 的 QA 通过数。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 19 项通过，无失败、无跳过；含新增 2 方法/2 调用 |
| 改动测试文件 `ast.parse` | 通过，不生成字节码 |
| 全部 QA unittest（下方受限目录联合验证包装） | 123 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过 |

使用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将临时文件及 PG 启动器
ROOT 限制在 `research/.offline-checks-*`，禁用字节码、pytest 缓存和第三方插件自动加载，
退出清理沙箱。Windows 兼容空白、暂存/未跟踪范围、尾部换行及临时残留审计以最终
结构化 checks 为准。未独立重跑整个入口模块或 Node 下载测试；前者包含在全部 QA 中。

## 未验证边界、人工事项与下一步

- 本步只证明 HTTP 200 / 非终态直到恰好 deadline 的受控路径。未新增重试终态会话
  GET 的非 200、传输抛错、最后一次才成功、初始即截止、真实等待或复合清理异常测试；
  不预设这些未新增分支有实现缺陷。已有最终报告三阶段传输回归不是会话 GET 专项回归。
- 完整回执/报告 Schema、冻结字段、质量/评分/证据/导出一致性和该超时场景的账号清理
  未在本步补齐。未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、下载模块、
  原生保存、安装升级、系统凭据、前端构建、真实供应商或真人研究。
- 未访问业务数据库、真实账号/作答/研究数据、模型密钥或付费服务，未启动额外 agent、
  守护进程或长期服务，未对外发消息、提交申请、发布或招募。专家测量结构确认、内容
  两轮审核、研究许可、招募、盲评和真实供应商授权仍需人工证据，不阻塞可执行工程。
- 下一会话先只读核对 retry-score 后的终态会话 GET 传输失败是否已有定点回归；若
  确有缺口，只选一个传输阶段验证直接异常传播、CLI 脱敏及健康 Worker finally 清理，
  实现正确就只补测试。不要重复本步真实 deadline 或上一小步最终报告六次传输注入，
  不将普通断言失败的“继续汇总”预期套用到异常路径，也不预设异常后必须继续数据库查询。
- 继续仅写 qa/research，临时数据留在副本允许目录并清理，不接真实库/模型、不自行
  启动额外 agent/服务。完成一个明确小步即交接；整体目标与实测证据齐备前保持
  `status=continue`，由外部调度器开新会话续接。

---

以下为**历史交接**；其“本次”“本步”和续接方向只对应当时小步，最新状态以上方为准。

# 历史交接（2026-11-26，评分超时—最终报告传输异常小步）

## 本步计划、结论与修改范围

按上一轮交接，先只读核对 `run_timeout()` 最终报告 GET、真实 `ApiClient.request()`、
CLI 异常出口及既有 Worker 生命周期回归，再补一个确实未覆盖的分支。现有连接和
健康 Worker 的 `finally` 已满足本次场景，**只新增回归，不修改实现，不声称修复产品缺陷**。
新增 **2 个测试方法、6 次受控入口调用**，覆盖最终报告的 `request`、`getresponse`、
响应体 `read` 三阶段抛错，各经直接调用及 CLI 运行一次。

定向 timeout_retry **17 项**、全部 QA Python **121 项**通过，无失败、无跳过；17 项
已包含在全部 QA 中，不能相加。研究 pytest 与隔离 unittest 分别通过**同一套 121 项**，
不是 242 个不同研究测试；四类统计内嵌算式自检通过。完成这一离线回归小步后即交接，
泳道整体仍为 **continue**，不是完整在线端到端、产品或研究验收。

本步只修改 `qa/test_e2e_joint_harness.py`、`qa/README.md`、`research/HANDOFF.md`。
未改 QA 入口、产品后端、契约、统计源码/研究测试、浏览器下载模块、架构或 BYOK；
未增加依赖、提交、推送、发布或改写 Git 历史。

## 源码依据与新增覆盖

- `ApiClient.request()` 已在 `try/finally` 中关闭已创建的 HTTP 连接，传输异常向上传播；
  `run_timeout()` 的最终报告读取位于健康 Worker 的 `try/finally` 内。最终报告抛错后，
  其后的报告绑定检查、第二次引擎创建和报告/快照计数自然不执行；无需强制继续计数。
- CLI 的 `except Exception` 原已隐藏原始异常并返回 1；早期连接构造失败和 Worker
  启动/停止单元回归原已存在，但没有这条重试终态后的最终报告传输专门回归。
- 新 helper 保留真实 `ApiClient` 的 JSON、cookie、CSRF 和请求头路径，只在受控
  `HTTPConnection` 上注入 `ConnectionResetError`。初次报告仍为 409；仅重试进入
  `REPORT_READY` 后的 200 报告连接被选中。`request` 注入在替身记录请求并构造响应后
  抛出，表示该方法向调用方报错，不声称模拟真实套接字发送进度。
- 三阶段各有直接调用与 CLI 子用例，共六次受控调用，不是六个测试方法。直接调用
  必须传播同一个异常对象；CLI 必须返回 1，stdout/stderr 不含原始异常、原始/URL
  编码的合成数据库凭据或 traceback，不继续 `run_misquote()` 或 `summarize()`。
- 每次都独立创建故障与健康两个 Worker 替身，核对各自 start/stop 恰好一次、故障
  Worker 先停再启健康 Worker；不只累计一个 mock 的调用次数。每个已建 HTTP 连接
  close 恰好一次、零连接残留，并精确核对“终态会话 GET → REPORT_READY 检查 → 最终
  报告 GET → 传输抛错 → 报告连接关闭 → 健康 Worker 停止”的尾部事件顺序。
- 仅故障阶段的一次引擎创建、一次报告计数查询、一次释放已完成；最终报告抛错后
  不创建第二次引擎、不继续最终数量查询。已执行的检查均通过，但最终报告绑定和
  报告/快照数量检查均不得出现，避免把异常前的成功记录误当整段验收成功。
- 核对原会话只有一次 submit 和一次 retry-score、两次 report（先 409、后抛错），
  重试后的请求只有一次终态会话 GET 与一次最终报告 GET，正常写请求 CSRF 均匹配当前会话。

## 本次实测与开发过程

新增两项回归首次执行即通过，没有复现产品缺陷或测试失败。期间两次相同文本的
无变化编辑请求被工具拒绝，未产生文件变化，不是代码或测试失败，不列最终 checks。
代码与文档定稿后复跑以下检查；不沿用上一轮的 119/15 项，也不累计中途运行次数。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 17 项通过，无失败、无跳过；含新增 2 方法/6 调用 |
| 改动测试文件 `ast.parse` | 通过，不生成字节码 |
| 全部 QA unittest（下方受限目录联合验证包装） | 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过 |

使用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将临时文件及 PG 启动器
ROOT 限制在 `research/.offline-checks-*`，禁用字节码、pytest 缓存和第三方插件自动加载，
退出清理沙箱。Windows 兼容空白、暂存/未跟踪范围、尾部换行及临时残留审计以最终
结构化 checks 为准。未独立重跑整个入口模块或 Node 下载测试；前者包含在全部 QA 中。
上一轮 7 方法/42 调用的报告身份绑定、8 方法/55 调用的回执检查均已存在，不是本轮新增。

## 未验证边界、人工事项与下一步

- 本次只证明三个受控阶段的 `ConnectionResetError` 路径；未模拟真实断网、HTTP 解析
  异常全集、HTTPS/TLS、连接构造失败与报告失败的组合、连接 close 或健康 Worker.stop
  同时抛错的异常优先级，也不证明操作系统级进程已退出。已有生命周期单测不等于这些
  组合已验收；不因此预设实现有缺陷。
- 完整回执/报告 Schema、UUID、冻结字段、评分/证据/质量/导出一致性、该超时场景的
  账号/会话清理和真实异步竞态仍未齐备。未运行真实 API/Worker/PostgreSQL、完整后端、
  Chrome/Tauri、下载模块、原生保存、安装升级、系统凭据、前端构建、Ruff/mypy、真实
  供应商或真人研究；离线测试和内嵌算式不是测量有效性或真实研究数据。
- 未访问业务数据库、真实账号/作答/研究数据、模型密钥或付费服务，未补装依赖、
  启动额外 agent/后台守护进程/长期服务，未对外发消息、提交申请、发布或招募。
- 专家测量结构确认、内容两轮审核、研究许可、招募、盲评与真实供应商授权仍需人工
  证据，不能用离线通过数替代；不阻塞其他可执行工程。
- 下一会话建议先只读核对重试后的终态轮询：会话 GET 传输失败或轮询超时时，现有
  `poll_until()`、`run_timeout()` 与 CLI 已覆盖什么。只选一个确实未覆盖的小分支补回归，
  实现已正确就不改实现；不要重复本轮最终报告三阶段，也不预设必须继续查询或清理账号。
- 继续仅写 qa/research，临时数据留在副本允许目录并清理，不接真实库/模型、不自行
  启动额外 agent/服务。完成一个明确小步即交接；整体目标与实测证据齐备前保持
  `status=continue`，由外部调度器开新会话续接。

---

以下为**历史交接**；其“本次”“本步”和续接方向只对应当时小步，最新状态以上方为准。

# 历史交接（2026-11-26，评分超时—重试后报告绑定小步）

## 本步结论与修改范围

完成一个可离线验收的小步：`run_timeout()` 在重试后实际读取最终报告，并校验 HTTP
200 及原会话、原提交快照、所选发布包三项身份绑定。新增 **7 个测试方法、42 次受控
调用**；定向 timeout_retry **15 项**、全部 QA Python **119 项**通过，无失败、无跳过。
15 项包含原有 8 项和新增 7 项，且已包含在 119 项中，不能相加。研究 pytest 与隔离
unittest 分别通过**同一套 121 项**，不是 242 个不同研究测试；四类统计内嵌算式自检
通过。泳道整体仍为 **continue**，不是完整产品、在线端到端或研究验收。

本步仅修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`、
`research/HANDOFF.md`。这是 QA 验收缺口修复，不是产品评分缺陷；未改后端、契约、
统计源码/研究测试、浏览器下载模块、架构或 BYOK，未增加依赖、提交、推送或改写 Git 历史。

## 源码依据与本轮实现

- 依据计划阶段 A/P0 的评分失败恢复与报告一致性目标、上一轮交接，只读核对真实
  `api/routes/reports.py`、`usecases/evaluation.py` 的报告查询/投影、`run_full_chain()`
  与现有离线测试。真实 GET 路由要求报告已发布；报告投影从会话、快照和快照发布包
  取得 sessionId/snapshotId/releaseId，并有内容摘要、provider profile、采样配置的一致性
  检查。这是源码证据，不能作为真实 API、数据库或供应商运行证据。
- `run_full_chain()` 原已读取报告，但 `run_timeout()` 重试后只查 `REPORT_READY` 和数据库
  报告/快照数量。该路径未读取最终报告，无法发现可读性或身份错绑；本轮不预设产品缺陷。
- 在重试终态检查后、最终数据库数量检查前新增 GET 原会话的 report。只接受 HTTP 200；
  原提交快照和所选发布包均须为非空白字符串，报告三项标识分别绑定原会话、原提交
  snapshotId、创建会话时选定的 releaseId。不用重试回执或终态响应改写原身份锚点。
- 非对象报告安全归一化为空对象，按验收失败处理而非 `.get()` 崩溃；响应状态或字段
  不匹配仍继续原有报告/快照计数与资源释放，健康 Worker 保留 finally 清理。
- 新增 7 个测试方法共 42 次调用：正常报告 1、非 200 状态 6、非对象载荷 6、三个
  身份字段各 9 种缺失/空白/错值/错误类型共 27、partial/insufficient 无综合分 2。
  后两种合成报告只证明身份检查不会额外要求 overallScore，不是完整质量语义验收。
- 扩展原回执测试 helper，仅变换重试后的正常报告响应，不修改前面超时阶段的 409。
  原提交快照无效时，最终关联也必须失败；仅重试回执快照被篡改而原提交有效时，正常
  最终报告仍按原快照通过，避免用重试回执重定义绑定目标。
- 每次受控调用均核对报告读取一次且在终态轮询后、提交和重试各一次、CSRF、零 HTTP
  连接残留、两个 Worker 的 start/stop 调用及两次引擎释放；正常事件序列另确认报告
  检查后继续两条计数查询、关闭连接、释放引擎和原有数量断言。数据库和 Worker 均为
  mock，保留真实 ApiClient 的 JSON/cookie/请求头行为，未启动真实服务或进程。

## 开发阶段失败与本次终态验证

- 先加定向报告测试、未改 QA 入口时，最终报告绑定断言列表为空，定向运行退出 1；
  复现的是 QA 缺少读取/检查，不是产品评分失败。输出有截断，不声称精确失败总数。
- 实现后首次跑 15 项定向回归，有 1 项事件顺序测试失败：把 events 中不带章节前缀
  的 check 名称误当作 RESULTS 的带前缀名称。修正为精确比较原事件名称，这是测试错误。
- 首次完整 QA 119 项有 1 项失败：新增测试误以为最后事件是 dispose，遗漏其后原有
  数量 check；已改为核对 close → dispose → 数量 check。该次包装在 QA 失败后退出，
  未继续研究检查。这同样是测试尾部预期错误，不是产品缺陷。
- 修正后代码检查全通过；文档定稿后再次运行下表及最终审计。中途失败仅记本节，
  最终结构化 checks 只记录代码定稿后的终态命令与实际结果。

| 终态检查 | 本轮结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry -v` | 15 项通过，无失败、无跳过；含新增 7 项 |
| 两个改动 Python 文件 `ast.parse` | 通过，不生成字节码 |
| 全部 QA unittest（下方受限目录联合验证包装） | 119 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过 |

使用[可复现的受限目录联合验证](#可复现的受限目录联合验证)，将临时文件及 PG 启动器
ROOT 限制在 `research/.offline-checks-*`，禁用字节码、pytest 缓存和第三方插件自动加载，
退出清理沙箱。Windows 兼容空白、暂存/未跟踪范围及临时残留审计以最终结构化 checks 为准。
上一轮新增 8 方法/55 调用、QA 112 项与更早的 Node 下载记录均为历史，不冒充本轮新增。
本轮未独立重跑整个入口测试模块，不给它另报推算数量；该模块包含在全部 QA 中。

## 未验证边界、人工事项与下一步

- 本步只检查三个报告身份字段，不是完整回执/报告 Schema、UUID、全部冻结内容/量规/
  模型字段审计，也不验证重试报告分数、证据、质量或导出一致性。未新增最终报告 HTTP
  传输抛异常的专门回归；原提交非对象时更早的调用链、该超时场景的账号/会话清理也未补齐。
- 未运行真实 API/Worker/PostgreSQL、真实异步竞态、完整后端、Chrome/Tauri、下载模块、
  原生保存、安装升级、系统凭据、前端构建、Ruff/mypy、真实供应商或真人研究；历史通过
  数不继承。本次研究 121 项和统计内嵌自检不是研究数据或测量有效性证据。
- 未使用业务数据库、真实账号/研究数据、模型密钥或付费服务，未补装依赖、启动额外
  agent/守护进程/长期服务，未提交、推送、发布、对外发消息、申请或招募。
- 专家测量结构确认、内容两轮审核、研究许可、招募、盲评与真实供应商授权仍需人工
  证据，不能以离线通过数替代；不阻塞其他可执行工程。
- 下一会话建议先只读核对 `run_timeout()` 最终报告 GET 抛出传输异常时的失败传播和
  健康 Worker 清理，以及现有 ApiClient、CLI 异常与 Worker 清理测试，再选择一个确实
  未覆盖的小分支。实现已正确就只补回归，不预设产品缺陷，也不要求异常后必须继续
  数据库计数。该分支本步未实现，不重复三项身份的 42 次调用或上一轮回执覆盖。
- 继续仅写 qa/research，临时数据留在副本允许目录并清理，不接真实库/模型、不启动额外
  agent/长期服务。完成一个明确小步即交接；完整端到端与研究工具验收证据未齐，保持
  `status=continue`，由外部调度器开新会话续接。

---

以下为**历史交接**；其“本次”“本步”和续接方向仅对应当时的小步，最新状态以上方为准。

# 历史交接（2026-11-26，评分超时—重试回执小步）

## 本步结论与修改范围

完成一个可离线验收的小步：收紧 `run_timeout()` 的重试回执与原快照身份检查，新增
**8 个测试方法、55 次受控调用**。定向 8 项、全部 QA Python **112 项**通过；研究
pytest 与隔离 unittest 分别通过**同一套 121 项**，不是 242 个不同研究测试；四类
统计内嵌算式自检通过。8 项包含在 112 项内，不能相加。泳道整体仍为 **continue**。

只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`、
`research/HANDOFF.md`。这是 QA 验收护栏修复，不是产品评分逻辑修复；未修改统计源码、
浏览器下载模块、后端、契约、架构或 BYOK，未增加依赖或改写 Git 历史。

## 源码依据与实现

- 依据计划书阶段 A/P0 的评分失败恢复目标及上一步交接，只读核对真实
  `services/platform/src/career_sim/api/routes/sessions.py` 的提交/重试路由和
  `usecases/training.py` 的 `submit_session()` / `retry_score()`：两种回执均为 202，
  有原会话、`SUBMITTED`、revision 与 snapshotId；重试沿用已有快照并增加 revision。
  这仅是源码证据，不是真实 API 或供应商运行证据。
- 原 QA 只检查重试 HTTP 202、比较两个 `.get('snapshotId')`，未绑定回执的原会话和
  状态；双方缺少快照或同为错误值会假通过，非对象回执会 `.get()` 崩溃。
- 现在要求 HTTP 202、对象回执、`sessionId` 与原会话一致且 `state == 'SUBMITTED'`；
  原提交快照须为非空白字符串，重试精确沿用。畸形重试回执按验收失败处理，不中断
  原有终态轮询、报告/快照计数和健康 Worker 的 finally 清理。
- OfflineHttp 的提交/重试回执对齐真实路由字段，内部仍同步推进到失败/成功终态；
  不用替身内部终态冒充回执 `SUBMITTED`。保留真实 ApiClient JSON/cookie/CSRF/请求头，
  HTTP、数据库、Worker 为受控替身，轮询每次只调用一次谓词以免负例真实等待。
- 八个测试方法覆盖合法回执、6 种非 202 状态、8 种会话缺失/错绑、9 种状态缺失/错误、
  6 种非对象载荷、提交/重试两阶段各 8 种无效快照、8 种双边相同无效快照及快照漂移。
  合计 55 次调用，不作为 55 个 unittest 方法计数。
- 每次均确认仅一次提交与重试、Worker start/stop 调用各两次、两次引擎释放及零连接
  残留；正例核对重试前 GET 原会话、最新 revision、独立幂等键、空请求体及原六轮作答。
  此处 start/stop 均为 mock 调用，未启动真实进程；不声明账号/会话清理已补齐。

## 开发过程与本次实测

- 最初定向运行：8 个方法产生 49 条失败记录、6 条错误记录；其中正常分支也失败，
  原因是新测试用 startswith 筛断言时漏掉 RESULTS 的章节前缀。这是测试开发错误，
  不计为产品缺陷或最终检查结果。
- 修正测试筛选后，在未改 QA 入口实现时再次运行：8 个方法产生 **25 条失败记录、
  6 条 AttributeError**，无跳过。25 条对应错误会话 8、错误状态 9、双边相同无效
  快照 8；6 条对应非对象回执。合法序列、既有非 202 拒绝及快照漂移分支正常。
  这些是含 subTest 的记录数，不是 31 个测试方法。
- 最小修复后，定向 8 项和受限目录联合验证全部通过。文档定稿后再次执行：
  `python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -k timeout_retry_receipt -v`；
  [受限目录联合验证包装](#可复现的受限目录联合验证)覆盖 QA 112 项、研究 pytest
  121 项、隔离 unittest 同一套 121 项及 metrics 四类内嵌算式自检。临时文件只在
  research 沙箱，关闭字节码和 pytest 缓存，退出自动清理。
- 最终语法、Windows 兼容空白、范围/暂存/未跟踪和临时残留审计结果见本轮结构化
  checks；中途失败只保留在本节，不写入最终 checks。

## 边界、人工事项与下一步

- 本步不验证完整回执 Schema（别名 id、statusUrl、revision 响应字段等）、UUID 格式、
  冻结内容/量规/模型字段是否保持不变、重试后报告的会话/快照/发布包绑定；不验证
  原提交非对象时更早的调用链。响应负例不模拟真实服务端状态转换或失败竞态。
- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、下载模块、原生保存、
  安装升级、系统凭据、前端构建、Ruff/mypy、真实供应商或真人研究；历史通过数不继承。
- 未使用业务数据库、真实账号/研究数据、模型密钥或付费服务；未补装依赖、启动额外
  agent/守护进程/长期服务，未提交、推送、发布、对外发消息、申请或招募。
- 专家测量结构确认、内容两轮审核、研究许可、招募、盲评与真实供应商授权仍需人工
  证据，不能用离线测试数量替代，不阻塞其他可执行工程。
- 下一会话优先检查 `run_timeout()` 重试后的 REPORT_READY 是否确实读取并绑定最终
  报告：先读真实 report 路由及冻结身份投影，核对已有 run_full_chain 与离线测试，
  再选择一个未覆盖的终态/报告关联分支；不能把会话状态或报告计数当作完整报告正确。
  本步未实现该检查，不预先宣称产品缺陷。
- 不重复本步回执分支或历史下载时序工作。继续仅写 qa/research，临时数据留在副本内
  允许目录并清理，不接真实库/模型、不启动额外 agent 或长期服务。完成一个小步即交接；
  本泳道完整端到端与研究工具验收证据尚未齐，由调度器以 continue 开启新会话续接。

---

以下为**历史交接**；其“本次”“本步”和续接方向仅对应当时的小步。

# 历史交接（2026-11-26，下载点击未决小步）

## 本步结论与范围

已完成一个可离线验收的小步：为 `downloadJson()` 新增 **7 项**点击 Promise 未决回归，
固定实际文件与下载完成事件先到时仍须等待点击结果。定向 **7 项**与完整下载模块
**141 项**通过，均无失败、无取消、无跳过；7 项及历史 134 项已包含在 141 项中，
不重复相加。严格未处理拒绝模式和两项 Node 语法检查通过。全部 QA Python **104 项**
通过；研究 pytest 与隔离 unittest 分别通过**同一套 121 项**，四类内嵌算式自检通过。
研究两种运行方式不是 242 个不同研究测试，也不是研究结果。泳道整体仍为 **continue**。

本步只修改 `qa/browser_e2e_downloads.test.mjs`、`qa/README.md`、`research/HANDOFF.md`。
下载实现本来正确，本步不修改实现、不声称发现或修复产品缺陷；未改统计源码/测试、
Python 联合入口、浏览器业务接线、后端、契约、架构或 BYOK，未新增依赖或修改 Git 历史。

## 真实源码依据与新增覆盖

- 已只读核对计划 P0 的下载/失败恢复目标、最新交接、下载模块及真实浏览器调用方。
  报告与历史按钮都以 `evaluate()` 的 Promise 作为 `click()` 结果；该 Promise 依赖
  `Runtime.evaluate` 命令响应。Browser 域下载事件与页面求值响应不属于同一个等待条件。
- 既有“点击返回后异步到达的完成事件仍须等待”用例只覆盖另一顺序，不替代本步测试。
  当前实现的 `maybeFinish()` 同时检查 `completed` 与 `clicked`，总超时和断连独立于
  点击 Promise；异步链的 `.catch(fail)` 会处理迟到拒绝。这是源码依据，不是真实
  Chrome 时序或故障发生证据。
- 新用例均先等下载设置完成且恰好调用一次点击，再用副本内合成 GUID 文件发出匹配
  开始/完成事件。跨事件循环确认入口仍未结束、总超时有效、三个订阅未清理。
- 三项点击结果覆盖：`true` 才返回实际解析的完整下载对象；`false` 必须失败，不能
  被已经完成的下载遮蔽；拒绝须保留点击 Error 对象。各终态均清除同一个计时器并
  将三个订阅按注册顺序恰好退订一次。
- 四项覆盖总超时/断连 × 点击迟到成功/失败：在点击仍未决时先断言入口已拒绝、
  正确错误类型/原因及资源清理，再解除点击。随后投递迟到超时、断连与下载事件，
  跨事件循环确认最先终态不变、不重复点击或重发设置命令、不恢复订阅或重复清理。
  先断言终态再等待已处理的观察 Promise，避免故障实现使测试无限等待点击。
- 使用受控计时器，无真实超时等待；Node 显式 `--unhandled-rejections=strict`，
  未添加吞掉拒绝的全局监听器。入口结束不等于取消底层点击求值或 CDP 命令，真实
  客户端自身 60 秒命令计时器不属于本步替身的零残留保证，不扩大清理声明。

## 本步实测与历史区分

| 检查 | 本步结果 |
| --- | --- |
| `node --check qa/browser_e2e_downloads.mjs` | 通过；实现本步未改 |
| `node --check qa/browser_e2e_downloads.test.mjs` | 通过 |
| `node --unhandled-rejections=strict --test --test-name-pattern='离线下载点击等待' qa/browser_e2e_downloads.test.mjs` | 7 项通过，无失败、无取消、无跳过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs` | 141 项通过，无失败、无取消、无跳过 |
| 全部 QA unittest（下方“可复现的受限目录联合验证”包装） | 104 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过 |

新增七项首次实跑即通过，没有修复前或中途失败记录。历史 134 项与此前订阅修复、
时间/统计修复仅属于对应小步，不冒充本步新增缺陷或新增研究成果。文档定稿后复跑
上述验证；Windows 兼容空白、含暂存和未跟踪状态的范围审计、允许目录临时残留检查，
以本次最终结构化输出 checks 为准。

## 尚未验证、人工事项与下一步

- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、原生保存、安装升级、
  系统凭据、前端构建、Ruff/mypy、真实供应商或真人研究；未补装依赖。
- 未连接业务数据库、读取真实用户数据/研究样本、使用模型密钥或付费服务；未启动
  agent、守护进程或长期服务，未提交、推送、发布、对外发消息、申请或招募。
- 专家测量结构确认、内容两轮审核、研究许可、招募、盲评及真实供应商授权仍需人工
  证据，不能用离线通过数替代。保留现有 C01 文字 mock 与 BYOK 边界，不阻塞其他
  可执行的离线工程工作。
- 下载设置/点击未决两个已交接缺口本步均已有实测，不继续预设并扩展生命周期缺陷。
  下一会话建议转向 Python 联合入口的评分超时—重试验收：先完整阅读 `run_timeout()`、
  `OfflineHttp`、已有注册/Worker 清理测试与真实 `retry-score` 路由，只读核对是否已有
  对重试 HTTP 状态、原会话/冻结身份及报告终态的充分断言；选择一个真实未覆盖分支，
  再用受控替身补回归。实现正确就不改实现，不能仅依据测试名推断缺陷。
- 继续只修改 `qa/`、`research/`，临时数据留在本副本允许目录并清理，不接真实库/
  模型、不启动额外 agent/长期服务、不改其他泳道或根自动文档。完成一个明确小步
  即交接；全泳道目标与实测证据未齐前保持 `status=continue`，由调度器开新会话续接。

---

以下为**历史交接**。其“本次”“本步”和续接方向仅指对应小步；最新状态以上方为准。

# 历史交接（2026-11-26，下载设置未决终态小步）

## 本步结论与范围

已完成一个可离线验收的小步：为 `downloadJson()` 的下载设置未决阶段新增 **4 项**回归，
覆盖总超时/断连 × 设置命令迟到成功/失败。定向 **4 项**和完整下载模块 **134 项**
通过，均无失败、无取消、无跳过；4 项与历史 130 项均包含在 134 项中，不重复相加。
两项 Node 语法检查、严格未处理拒绝模式通过。现有实现已经正确，本步不改实现，
不声称发现或修复产品缺陷。全部 QA Python **104 项**通过，研究 pytest 与隔离
unittest 分别通过**同一套 121 项**，四类内嵌算式自检通过；不是 242 个不同研究
测试，不是研究结果。泳道整体仍为 **continue**，离线回归不等于完整产品验收。

本步仅修改 `qa/browser_e2e_downloads.test.mjs`、`qa/README.md`、`research/HANDOFF.md`。
未改下载实现、API 观察器、时间校验器、浏览器业务接线、Python 联合入口、统计源码/
研究测试、后端、契约、架构或 BYOK，未新增依赖、提交、推送或改写 Git 历史。

## 实现依据与回归范围

- 已只读核对当前计划、进展、交接及真实 `qa/browser_e2e.mjs` CDP 客户端：`send()`
  返回独立 Promise，自带命令超时；断连先拒绝 pending 命令，再同步通知订阅者。
  `downloadJson()` 的总超时与订阅独立于该命令，设置完成后已有 `settled` 检查，
  异步链已有 `.catch(fail)`。这些是源码依据，不是本步真实 Chrome 运行证据。
- 原有下载失败用例的断连发生在 `click()` 内，设置命令已返回；立即设置失败用例
  也不覆盖未决阶段。原有迟到 Promise 回归属于 API 观察器，不能替代下载设置回归。
- 四项新测试复用 `FakeCdp`、`deferred()` 和副本内下载沙箱，使用受控计时器，不等待
  真实超时。先核对唯一 `Browser.setDownloadBehavior` 调用及其完整参数、设置未决
  时零点击、入口尚未结束、三个订阅及一个 1379 毫秒总超时仍有效。
- 再触发总超时或 `Disconnected`，保持设置 Promise 未决，跨事件循环确认入口已
  拒绝且错误为对应 Error，计时器清除、三个订阅按顺序各退订一次、处理器集合为空。
  先断言终态再读取已处理的观察 Promise，测试不会因故障实现等待设置而无限挂住。
- 终态后分别解除/拒绝设置 Promise，再跨事件循环检查点，并主动投递迟到超时、断连、
  开始及完成事件；断言零点击、仅一次设置命令、最先终态错误不变、不恢复处理器或
  重复清理。Node 使用 `--unhandled-rejections=strict`，未增加吞掉拒绝的全局监听器。
- 这不证明真实 Chrome 曾发生这些故障，也不保证取消底层命令、供应商请求或任意
  第三方 CDP 客户端资源。真实客户端的 60 秒命令计时器不属于本函数清理范围，
  本步不把受控替身的零残留扩大成真实客户端全部资源即时取消。

## 本步实测与历史区分

| 检查 | 本步结果 |
| --- | --- |
| `node --check qa/browser_e2e_downloads.mjs` | 通过；实现本步未改 |
| `node --check qa/browser_e2e_downloads.test.mjs` | 通过 |
| `node --unhandled-rejections=strict --test --test-name-pattern='离线下载设置等待' qa/browser_e2e_downloads.test.mjs` | 4 项通过，无失败、无取消、无跳过 |
| `node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs` | 134 项通过，无失败、无取消、无跳过 |
| 全部 QA unittest（下方“可复现的受限目录联合验证”包装） | 104 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过 |

新增四项在未修改的实现上首次运行即通过，没有修复前失败记录。历史 130 项、订阅
清理三项失败及此前统计修复记录仅属于相应小步，不冒充本步新增测试或缺陷。
文档定稿后复跑上述检查；Windows 兼容空白、含暂存/未跟踪状态的修改范围审计及
允许目录内临时残留检查，以本次最终结构化输出 checks 为准。

## 尚未验证与下一小步

- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、原生保存、安装升级、
  系统凭据、前端构建、Ruff/mypy、真实供应商或真人研究；未补装依赖。
- 未连接业务数据库、使用真实用户数据、研究样本、模型密钥或付费服务；未启动额外
  agent、守护进程或长期服务，未发布、推送、对外发消息、提交申请或启动招募。
- 保持仅 C01、文字通道、确定性 mock 训练及既有 BYOK 边界。专家测量结构确认、
  内容两轮审核、研究许可、招募、盲评与真实供应商授权验收仍需人工证据，不编造结果。
- 下一会话可仅核对 `downloadJson()` 的点击 Promise 未决阶段：下载完成事件先到达
  时是否仍等待点击结果，总超时/断连能否独立结束，点击迟到成功/失败是否维持最先
  终态和清理。先读已有“点击返回后异步完成”用例，避免重复；本步未测该分支，
  不预先宣称有缺陷。实现正确就只补必要回归，不为修改而修改。
- 不重复本步下载设置等待、订阅初始化、历史时间护栏或统计修复。继续只写 `qa/`、
  `research/`；临时文件留在当前副本允许目录并清理，不接真实库或模型、不启动 agent/
  长期服务、不改其他泳道、根计划或 Git 历史。完成一个可验收小步即交接；全泳道目标
  及实测证据未齐前保持 `status=continue`，由外部调度器续接。

---

以下为**历史交接**。其“本次”“本步”和续接方向仅指对应小步；最新状态以上方为准。

# 历史交接（2026-11-26，下载订阅初始化清理小步）

## 本步结论与范围

已完成一个可离线验收的小步：修复 `downloadJson()` 事件订阅同步失败时的资源残留，
新增 **3 项**回归，逐一覆盖三个订阅失败位置。定向 **3 项**与完整下载模块 **130 项**
通过，均无失败、无取消、无跳过；两项 Node 语法检查通过。3 项及历史时间回归 16 项
均已包含在 130 项中，不重复相加。全部 QA Python **104 项**通过，研究 pytest 与
隔离 unittest 分别通过**同一套 121 项**，四类内嵌算式自检通过；研究两种运行方式
不是 242 个不同测试，也不是新增研究用例或真人研究结果。泳道整体保持 **continue**。

本步只修改 `qa/browser_e2e_downloads.mjs`、`qa/browser_e2e_downloads.test.mjs`、
`qa/README.md`、`research/HANDOFF.md`。不改 API 观察器、时间校验器、浏览器业务
接线、Python 联合入口、统计源码、后端、契约、架构或 BYOK；未新增依赖、提交、推送
或改写 Git 历史。离线受控替身通过不等于真实浏览器、后端、完整产品或研究验收。

## 实现与真实源码依据

- 只读核对 `qa/browser_e2e.mjs` 的 CDP 客户端：`on()` 同步返回 Map/Set 退订函数，
  不主动重放事件；退订移除处理器，空集合从 Map 删除。故障注入不证明真实 Chrome
  曾发生订阅失败，也不扩称覆盖任意第三方 CDP 客户端契约。
- 旧实现的 `cdp.on()` 同步抛错使 Promise 自动拒绝，却绕过 `fail()` / `finish()`。
  本步只将三个订阅及后续异步调度置于局部 `try/catch`，捕获后走原有 `fail(error)`，
  立即清除总超时、依次清理已经成功返回句柄的订阅，并保留原始 Error 对象。
- 三项回归分别在第 1、2、3 个订阅处抛出指定错误：核对失败后不继续注册，已建订阅
  恰好退订一次，处理器集合为空；恰好建立一个 1379 毫秒计时器并清除同一对象。
  使用受控计时器，不等待真实超时；同时断言零下载设置命令、零 UI 点击。
- 失败后主动投递迟到超时、断连与下载事件，验证不会重复清理、发送命令或点击。
  原实现本已不设置下载行为或点击；新增回归固定这些行为，不把它们称为新修复缺陷。
- 未扩展为退订函数自身抛错，或注册后抛错且未返回句柄等非当前客户端契约的全面
  清理保证。不重写既有 `finish()`，不改变 GUID 文件读取、下载内容或报告/历史校验。

## 本步实测与历史区分

| 检查 | 本步结果 |
| --- | --- |
| `node --check qa/browser_e2e_downloads.mjs` | 通过 |
| `node --check qa/browser_e2e_downloads.test.mjs` | 通过 |
| `node --test --test-name-pattern='离线下载订阅' qa/browser_e2e_downloads.test.mjs` | 3 项通过，无失败、无取消、无跳过 |
| `node --test qa/browser_e2e_downloads.test.mjs` | 130 项通过，无失败、无取消、无跳过 |
| 全部 QA unittest（下方“可复现的受限目录联合验证”包装） | 104 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

联合包装将 PG 启动器 ROOT 与 TMPDIR/TEMP/TMP 限制到
`research/.offline-checks-*`，关闭字节码、pytest 根缓存与第三方插件自动加载；
Node 临时下载目录为 `qa/.browser-download-test-*`。退出均自动清理，不写根
`.local/verification/`。文档定稿后复跑上述验证；终态 Windows 兼容空白、含未跟踪
及暂存状态的范围审计与临时残留检查，以最终结构化输出 checks 为准。

### 修复前复现（开发过程，不列入最终 checks）

新增三个订阅回归后、修改实现前，定向实测 **3 failed、0 passed**。三个失败位置
均残留一个计时器，第二、第三个位置分别残留一个、两个订阅；预期立即清除但未发生。
当时零 CDP 调用、零点击已经成立。修复后相同三个回归与完整 130 项通过；旧失败
只记录开发过程，不作为终态失败，也不把三个位置解释成三个独立产品漏洞。

## 尚未验证与下一小步

- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装升级、
  系统凭据、前端构建、Ruff/mypy、真实供应商或真人研究；未补装依赖。
- 未连接业务数据库、使用真人作答/研究数据或模型密钥/付费服务；未启动额外 agent、
  守护进程或长期服务，未发布、推送、对外发消息、提交申请、招募或联系专家。
- 保持仅 C01、文字通道、确定性 mock 训练边界。BYOK 账号配置与连接测试不等于真实
  Actor/Judge 已接入训练评分；测量结构确认、专家审核、许可、招募与盲评仍需真实
  人工证据，工程测试数不能代替这些证据。
- 下一会话可核对 `downloadJson()` 等待 `Browser.setDownloadBehavior` 返回期间的
  总超时/断连：先读既有用例，再用受控未决 Promise 检查终态后设置命令迟到成功或
  失败是否仍禁止点击、维持清理且不产生未处理拒绝。本步未执行该分支，不预先宣称
  缺陷；实现正确则仅补必要回归，不为修改而修改。
- 不重复本步订阅初始化、历史时间护栏、个人导出元数据、API 观察生命周期或统计
  修复。继续只写 `qa/`、`research/`，临时数据留在允许目录并清理，不接真实库或
  模型，不自行启动 agent/服务，不改其他泳道、根计划或 Git 历史。完成一个明确小步
  即交接；全泳道目标及实测证据未齐前保持 `status=continue`，由外部调度器续接。

---

以下为**历史交接**。其“本次”“本步”和续接方向仅指对应小步；最新状态以上方为准。

# 历史交接（2026-11-26，浏览器下载时间严格性小步）

## 本步结论与范围

已完成一个可离线验收的小步：修复报告与历史下载共用的 `timestamp()`，新增 **16 项**
时间回归；定向 16 项与完整下载模块 **127 项**通过，均无失败、无取消、无跳过。
16 项已包含在 127 项中，历史生命周期的 111 项也已包含，不重复相加。两项 Node
语法检查通过。全部 QA Python **104 项**通过，研究 pytest 与隔离 unittest 分别通过
同一套 **121 项**，四类内嵌算式自检通过；研究两种运行方式不是 242 个不同测试。
泳道整体保持 **continue**，离线替身通过不等于真实浏览器、后端、完整产品或研究验收。

本步只修改 `qa/browser_e2e_downloads.mjs`、`qa/browser_e2e_downloads.test.mjs`、
`qa/README.md`、`research/HANDOFF.md`。未改 CDP 生命周期、浏览器业务接线、Python
联合入口、统计源码、后端、契约、架构或 BYOK；未新增依赖、提交、推送或改写 Git 历史。

## 实现与真实源码依据

- 只读核对 `qa/browser_e2e.mjs`：两个导出均在下载前后以 `Date.now()` 提供窗口；
  `evaluation.py::_iso_z()` 当前输出整秒 UTC，历史页 `new Date().toISOString()`
  输出毫秒。不更改实际调用方，也不因后端精度较低而删除校验器原有长小数支持。
- 旧实现先按受限语法检查，再直接用 `Date.parse`。合成输入经公开历史校验器实测：
  `2026-02-30`、`1900-02-29`、`24:00:00` 被自动归一化后接受；`+24:00` 与
  `+00:60` 原已拒绝。后者只是新增显式护栏与回归，不是新发现的漏检。
- 当前先捕获原始本地年月日、时分秒、小数和偏移，按 Gregorian 规则验证闰年及月长，
  明确限制小时不超过 23、分秒不超过 59、偏移小时/分钟分别不超过 23/59。拒绝闰秒；
  不使用解析后的 UTC 日期代替原始日历核对。
- 保留四位年份（含 `0000`）、大写 `T`/`Z`、必需秒数、`Z` 或 `±HH:MM` 和任意位
  小数的既有语法。匹配结果必须覆盖整串，防止 `$` 锚点允许的尾随换行；不声称实现
  全部 ISO8601 或 RFC3339，也不照搬 Python 入口的大小写/至多六位精度契约。
- 仅将小数前三位右补零后交给 `Date.parse`，不把完整长小数累加成浮点 epoch；
  剩余小数是否含非零尾数单独判断。在有序安全整数毫秒窗口上，保留开始前一秒与
  结束后一秒的闭区间；毫秒恰在上界但仍有非零尾数则拒绝，包括前 Unix epoch 情况。
  不需要新增高精度依赖，也不对任意长度输入构造大整数。
- 窗口要求 `Number.isSafeInteger` 且结束不早于开始；拒绝缺失、字符串、非有限值、
  非整数、非安全整数和反向窗口。容差仍不是远端服务时钟同步的证明。
- 两个公开校验器各新增 8 项顶层测试，共 16 项。报告时间变异同步导出响应替身，
  非法日历/时钟/偏移使用覆盖归一化结果的宽窗口，避免由陈旧时间或报告不一致掩盖。
  正例覆盖四位极端年份、合法世纪闰年、等价偏移、跨日/跨年、长小数、全零尾数及
  闭区间；负例含上界外一微秒、极小非零尾数和 1970 前后边界。全部为合成数据。
- 这只是导出时间的验收护栏，不是下载、报告语义、脱敏政策或浏览器安全的完整审计。
  既有 CDP 观察、文件读取、六轮原文证据和报告投影逻辑保持不变并经完整模块回归。

## 本步实测与历史区分

| 检查 | 本步结果 |
| --- | --- |
| `node --check qa/browser_e2e_downloads.mjs` | 通过 |
| `node --check qa/browser_e2e_downloads.test.mjs` | 通过 |
| `node --test --test-name-pattern='离线(报告\|历史)时间' qa/browser_e2e_downloads.test.mjs` | 16 项通过，无失败、无取消、无跳过 |
| `node --test qa/browser_e2e_downloads.test.mjs` | 127 项通过，无失败、无取消、无跳过 |
| 全部 QA unittest（下方“可复现的受限目录联合验证”包装） | 104 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider`（联合包装内） | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'`（联合包装内） | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test`（联合包装内） | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

联合包装将 PG 启动器 ROOT 与 TMPDIR/TEMP/TMP 限制到
`research/.offline-checks-*`，关闭字节码、pytest 根缓存与第三方插件自动加载；
Node 临时下载目录为 `qa/.browser-download-test-*`。退出均自动清理，不写根
`.local/verification/`。文档定稿后复跑相同验证，终态空白、范围和残留检查以最终
结构化输出 checks 为准；下方各历史交接的测试计数不能冒充本步结果。

### 修复前复现（开发过程，不列入最终 checks）

在新增 16 项时间回归后、修改共享实现前执行定向命令，实测 **8 failed、8 passed**。
报告与历史各有 4 项失败，分别确认非法日历、`24:00:00`、上界外亚毫秒尾数和
非整数窗口漏检。其余 8 项已通过，不把这些合法行为/已有拒绝项声称为新修复。
修复后相同定向 16 项和完整模块 127 项均通过，修复前失败只记开发过程。

## 尚未验证与下一小步

- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装升级、
  系统凭据、前端构建、Ruff/mypy、真实供应商或真人研究；未补装依赖。
- 未连接业务数据库、使用真人作答/研究数据或模型密钥/付费服务；未启动额外 agent、
  守护进程或长期服务，未发布、推送、对外发消息、提交申请、招募或联系专家。
- 保持仅 C01、文字通道、确定性 mock 训练边界。BYOK 账号配置与连接测试不等于真实
  Actor/Judge 已接入训练评分。测量结构确认、内容专家审核、许可、招募与盲评仍需
  真实人工证据，工程测试数不能替代这些证据。
- 下一会话可核对 `downloadJson()` 的事件订阅异常分支：部分 `cdp.on()` 失败时，
  是否清理已经建立的订阅/计时器并禁止点击。先查看现有回归，再用受控 CDP 替身
  实际复现；本步未执行该分支，不能预先宣称缺陷或直接套用 API 观察的修复。
- 不重复本步时间护栏、上一小步个人导出元数据、既有 API 观察生命周期或统计修复。
  继续只写 `qa/`、`research/`，临时数据留在允许目录并清理，不接真实库或模型、
  不自行启动 agent/服务、不改其他泳道、根计划或 Git 历史。完成一个明确小步即交接；
  全泳道目标与实测证据未齐前保持 `status=continue`，由外部调度器开启下一会话。

---

以下为**历史交接**。其“本次”“本步”和续接方向仅指对应小步；最新状态以上方为准。

# 历史交接（2026-11-26，个人导出元数据护栏小步）

## 本步结论与范围

已完成一个可离线验收的小步：补齐 `run_full_chain()` 的个人报告导出元数据检查，
新增 8 个测试方法。入口 **67 项通过**、全部 QA Python **104 项通过**，均无失败、
无跳过；研究 pytest 与标准库隔离 unittest 分别重新通过同一套 **121 项**，不重复相加。
入口 67 项已包含在全部 QA 104 项中，也不重复相加。泳道整体保持 **continue**；
受控替身通过不是在线端到端、完整产品、真实供应商或真人研究验收。

本步只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、
`qa/README.md`、`research/HANDOFF.md`。未改后端、契约、统计源码、架构、BYOK、
CLI 目标护栏或 Worker 生命周期；未新增依赖、提交、推送或改写 Git 历史。

## 实现与真实源码依据

- 只读核对 `services/platform/src/career_sim/usecases/evaluation.py::export_payload()`、
  `_iso_z()` 与 `domain/scoring.py`：真实后端固定生成四字段元数据、四项排除声明，
  时间为带 UTC 时区的整秒。预期值独立写在 QA 中，未调用被测后端函数生成 oracle。
- 核对 `contracts/openapi/v1.json`：export 四字段必需，`additionalProperties: false`；
  当前通用 Schema 对 excludes 的下限为 `minItems: 3`。本步要求四项齐全且唯一，是
  检查真实后端当前固定导出政策，比该 Schema 下限严格，不是更改契约。
- 旧辅助函数只校验脱敏布尔值、固定声明和报告投影，仍会放过导出时间错误、排除项
  缺失/重复/未知及多余元数据。本步要求键集合恰为 `deidentified`、`notice`、
  `exportedAt`、`excludes`，并保留原投影比较和固定培训用途声明。
- excludes 必须为四项字符串组成的列表，集合恰为 `internal_job_ids`、
  `provider_raw_outputs`、`assessment_samples`、`other_party_authorized_data`；
  顺序无关，先校验类型与长度，再进行集合比较，避免嵌套列表/对象触发不可哈希异常。
- 在真实导出 GET 前后分别采样 UTC aware datetime；导出时间须在请求开始前一秒至
  结束后一秒之间，两个边界均包含。请求结束早于开始则失败，不静默接受本机时钟倒退。
- 先用受限格式检查，再由 `datetime.fromisoformat()` 验证真实日历：支持带秒的
  `T`/`t`、`Z`/`z` 或 `±HH:MM` 时区及至多六位小数；拒绝日期/周日期/基本格式、
  无时区、宽松偏移归一化、非法日历和精度截断。不支持闰秒或超过微秒精度，不能
  宣称完整 RFC3339 实现。时间差用 datetime 相减，不依赖平台对极端年份的 timestamp 支持。
- 只读核对现有 `qa/browser_e2e_downloads.mjs` 的请求窗口检查，沿用前后各一秒容差；
  未改下载模块。该容差不证明远程服务时钟同步，当前实际测试均为离线受控替身。
- 八个新方法覆盖字段缺失/多余、排除项类型/缺失/重复/未知、时间语法、非法日历/
  偏移/七位精度、过旧/超前、极端年份、微秒临界值、两个请求边界及反向时钟。
  畸形日历/偏移测试使用宽时间窗口，避免只因陈旧而失败；还补了长度恰为四的嵌套
  list/dict，确认不会仅由长度检查挡住不可哈希负例。三种质量下验证等价时区、
  大小写时间标记、六位小数、闭区间边界和 excludes 反序仍通过。
- 仅冻结 harness 模块内的 datetime.now，保留真实 fromisoformat；测试不依赖运行当天。
  保留真实 ApiClient JSON/cookie/header 序列化，每个变异继续核对一次导出、一次重登录、
  两次 DELETE、零 HTTP 连接残留、会话已删除及登录态撤销。错误载荷记为验收失败，
  不因本步字段校验异常跳过后续正常清理；HTTP、数据库和 Worker 均使用受控替身。
- 这不是完整 Schema、全部隐私字段、报告自身正确性或评分语义审计；报告与导出共有
  的内容错误仍依赖其他检查。未扩大为所有入口运行异常的全局自动清理保证。

## 本步实测与历史区分

| 检查 | 本步结果 |
| --- | --- |
| `python -B -I -S -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 67 项通过，无失败、无跳过 |
| 全部 QA unittest（下方“可复现的受限目录联合验证”包装） | 104 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed，无失败、无跳过 |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

联合包装将 PG 启动器 ROOT 与 TMPDIR/TEMP/TMP 指向 `research/.offline-checks-*`，
关闭字节码、pytest 根缓存和第三方插件自动加载，退出自动清理，不写根
`.local/verification/`。文档定稿后复跑相同验证；终态结果、Windows 兼容空白、
修改范围及临时残留检查以最终结构化输出 checks 为准。

### 修复前复现（开发过程，不列入最终 checks）

先补八个元数据测试方法并运行旧断言，实际得到 **8 个测试方法、70 条 failures、
0 errors、0 skipped**；计数包含 subTest，不是 70 个独立缺陷。负例实际出现
“未检测到验收失败”。这是早期测试版本的基线；随后在相同八个方法内加强宽时间
窗口、七位精度和等长嵌套项，不能把 70 当成最终全部子用例的修复前计数。
修复后的入口与全 QA、研究回归通过，修复前失败仅记录过程，不填终态 checks。

上一小步导出报告一致性的入口 59 项/全部 QA 96 项，以及更早成长的 51 项/88 项、
历史摘要的 44 项/81 项、证据锚定的 36 项/73 项均为历史，已包含在本步回归中，不能
相加；浏览器下载模块历史 111 项本步未重跑，不能写成本次通过。

## 尚未验证与下一小步

- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装升级、
  系统凭据、真实供应商或真人研究；未运行前端、Ruff/mypy，未补装依赖。
- 未连接业务数据库、使用真人作答/研究数据或供应商密钥/付费服务；未启动额外 agent、
  守护进程或长期服务，未发布、推送、发消息、提交申请或招募。
- 继续保留仅 C01 内容和确定性 mock 训练边界。BYOK 配置及连接测试不等于真实训练/
  评分模型已接通；专家测量结构确认、内容审核、许可与招募盲评均须真实人工证据。
- 下一会话可从下载模块时间解析严格性选一个有真实源码依据的分支：先查看现有时间
  负例，再验证语法匹配和 Date.parse 是否足以拒绝非法日历/偏移；未复现前不宣称
  缺陷，不因本步 Python 更严格而直接扩大为格式重构。若现有检查已正确则不改。
- 不重复本步元数据与上一小步报告投影，也不重复既有成长/历史/证据/隔离、Worker、
  CLI 或统计修复。继续只写 `qa/`、`research/`，临时数据留在允许目录并清理；不接
  真实库或模型、不自行启动 agent/服务、不改其他泳道、根计划或 Git 历史。
  一个可验收小步完成即交接；整体目标与实测证据未齐备前保持 status=continue，由
  外部调度器开启下一会话。

---

以下为**历史交接**。其“本次”“本步”和续接方向仅指对应小步；最新状态以上方为准。

# 历史交接（2026-11-26，个人导出报告一致性小步）

## 本步结论与范围

已完成一个可离线验收的小步：收紧 `run_full_chain()` 的个人报告导出检查，新增
8 个测试方法。入口 **59 项通过**、全部 QA Python **96 项通过**，均无失败、无跳过；
研究 pytest 与标准库隔离 unittest 分别重新通过同一套 **121 项**，不重复相加。
泳道整体保持 **continue**；离线受控替身通过不代表真实服务、完整产品或研究验收。

本步只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、
`qa/README.md`、`research/HANDOFF.md`。没有改后端、契约、统计源码、架构、BYOK、
CLI 目标护栏或 Worker 生命周期，没有新增依赖、提交、推送或改写 Git 历史。

## 实现与真实源码依据

- 只读核对 `services/platform/src/career_sim/usecases/evaluation.py::export_payload()`：
  从同一 `report_payload()` 生成个人副本，移除顶层 `snapshotId`、`releaseId`，再附加
  `export` 元数据。已发布的质量和综合分使用固化值，不是导出时重新评分。
- 另核对 `contracts/openapi/v1.json` 中 Report/ReportExport 及 export.notice：导出必须
  有脱敏声明、禁止内部快照和发布标识，培训用途声明为固定文字。
- 旧断言只检查 HTTP 200、两个内部键缺失和 deidentified 标志；仅带该标志的空壳、
  错绑标识、内容漂移及错误声明可能通过。证据字符串直接访问并切片 notice，非对象
  或畸形元数据还可能中止正常注销、重新登录和删除流程。
- 新增标准库辅助函数 `_report_export_matches()`，先验证导出与元数据为对象、当前报告
  绑定当前会话且 reportId 为非空字符串，再递归比较“报告移除两个内部键”和“导出
  移除 export”的全部内容。拒绝缺项、多项、错绑及任意嵌套内容漂移；内部键即使为
  null、空串或 False 也不允许。对象键顺序无关，数组顺序保留；同值 int/float 可匹配，
  bool 与数值不混同，NaN/Infinity 不匹配。
- 元数据要求 `deidentified is True`、notice 精确等于契约中的培训用途文字。验收证据
  只输出 HTTP 状态，不再读取/切片未经验证的 notice。畸形导出记为检查失败，不因这些
  响应跳过后续正常注销、重新登录与会话/账号清理。
- 合成 HTTP 替身补齐普通报告的两个内部键、导出时删除这两个键，元数据采用固定合成
  时间和四项排除声明。历史、成长及证据变异 helper 同步合法导出内容，避免无关失败；
  没有调用后端导出函数生成预期，仍是精简调用替身，不是完整 Schema fixture。
- 8 个新增方法覆盖 401/404/500 携合法响应体、空壳、非对象和畸形元数据、缺失/错绑
  标识、内容缺失/增加/改变、末项证据变化、布尔数值混淆、非有限分数、内部键、错误
  声明等负例；正例覆盖 complete/partial/insufficient、严格 null 分数、同值 int/float
  和对象键重排。保留真实 ApiClient 的 JSON/cookie/header 序列化。
- 每例核对导出 GET 与重新登录 POST 各一次、零 HTTP 连接残留、会话与账号两次 DELETE，
  且替身会话均已删除、登录态均已撤销。HTTP、数据库、Worker 都是受控替身；没有
  真实账号、真人作答、研究参与者数据或真实数据库。
- 本步是相对当前报告的导出一致性与固定声明检查，不是报告自身完整 Schema/评分语义、
  所有隐私字段或 JSON 解析器深度限制审计；`exportedAt` 时间格式/新鲜度与 `excludes`
  的内容正确性未新增验证。报告与导出共同拥有的错误仍需其他报告检查发现；其他入口
  异常的全局自动清理亦不在本步保证内。

## 本步实测与历史区分

| 检查 | 本步结果 |
| --- | --- |
| `python -B -I -S -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 59 项通过，无失败、无跳过 |
| 全部 QA unittest（下方“可复现的受限目录联合验证”包装） | 96 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed，无失败、无跳过 |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

联合包装将 PG 启动器 ROOT 与 TMPDIR/TEMP/TMP 指向 `research/.offline-checks-*`，
关闭字节码、pytest 根缓存和第三方插件自动加载，退出自动清理，不写根
`.local/verification/`。文档定稿后再执行相同验证；终态结果、Windows 兼容空白、
修改范围及临时残留检查以最终结构化输出 checks 为准。

### 修复前复现（开发过程，不列入最终 checks）

先补正确合成导出和 8 个新方法，运行尚未修复的导出断言，实际为 **8 个测试方法、
45 条 failures、13 条 errors**。计数包含 subTest，以及旧实现提前中止导致的 helper
清理断言失败，不是 58 个独立缺陷；空壳、错绑及内容变化等负例实际漏检，畸形载荷
出现运行错误。随后最小修复断言与诊断输出，并同步既有变异 helper，入口 59 项、
全部 QA 96 项与研究回归通过。修复前失败只记录过程，不填入终态 checks。

上一小步成长语义的入口 51 项/全部 QA 88 项，以及更早历史摘要的 44 项/81 项、证据
锚定的 36 项/73 项均为历史，已包含在本步回归内，不能相加；历史下载模块 111 项本步未重跑。

## 尚未验证与下一小步

- 本步未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装升级、
  系统凭据、真实供应商或真人研究，也未运行前端、Ruff/mypy。
- 未接业务数据库、使用真人研究数据或供应商密钥/付费服务；未启动额外 agent、守护
  进程或长期服务，未对外发布、推送、发消息、提交申请或招募。
- 专家测量结构确认、内容专家审核、研究许可、招募盲评与真实供应商授权仍为人工事项，
  离线通过不替代证据；保留仅 C01 内容及确定性 mock 训练边界，不宣称真实训练已接通。
- 下一会话从 QA 联合入口或下载模块另选有真实源码依据的异常分支；可先检查本步未覆盖
  的导出元数据语义，但先核对现有下载回归避免重复，再复现、最小修复并验证。
  不重复本步报告投影/固定声明、既有成长/历史/证据/隔离、Worker 或统计/CLI 修复。
- 继续只写 `qa/`、`research/`，临时数据留在允许目录并清理，不接真实库或模型、
  不自行启动 agent/服务、不改其他泳道、根计划或 Git 历史。一个可验收小步完成即交接；
  整体目标与实测证据未全部齐备前保持 status=continue，由外部调度器续接。

---

以下为**历史交接**。其“本次”“本步”和续接方向仅指对应小步；最新状态以上方为准。

# 历史交接（2026-11-26，单次练习成长语义小步）

## 本步结论与范围

已完成一个可离线验收的小步：收紧 `run_full_chain()` 对新账号单次练习成长响应的
检查，新增 7 个测试方法。入口 **51 项通过**、全部 QA Python **88 项通过**，均无
失败、无跳过；研究 pytest 与标准库隔离 unittest 分别重新通过同一套 **121 项**，
不重复相加。泳道整体保持 **continue**，离线通过不代表真实服务、完整产品或研究验收。

本步只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、
`qa/README.md`、`research/HANDOFF.md`。没有改后端、契约、架构、BYOK、CLI 目标护栏、
Worker 生命周期或统计源码，没有新增依赖、提交、推送或改写 Git 历史。

## 实现与真实源码依据

- 原成长检查只验证 HTTP 200 且响应含 `series`，未检查数组类型、趋势点数、基线或
  不可比原因；空壳与伪造单点趋势可能通过，畸形载荷可能抛错并跳过后续正常清理。
- 只读核对 `services/platform/src/career_sim/usecases/growth.py::progress()`、
  `MIN_SERIES_POINTS = 2` 与 `contracts/openapi/v1.json` 的 ProgressResponse：完整且
  无脚本降级的报告才能作为基线；同口径不足两点不生成趋势；质量不足和脚本降级原因
  可同时存在。`nextCursor` 为契约可选字段，省略或 null 均可。
- 现要求成长响应为 HTTP 200 对象，`series` 必须为真正的空数组；新账号只有一个完成
  会话，因此不能返回任何趋势或非 null 游标，不把 False、0、空串/字典当作空数组或 null。
- 完整且无脚本降级时，基线必须绑定当前 `sessionId`、当前报告的非空字符串 `reportId`，
  且 `quality == "complete"`；partial/insufficient 或任一已完成轮次发生脚本降级时，
  `baseline` 字段必须存在且严格为 null。降级状态来自已保留的 COMPLETE 轮次。
- `incomparable` 必须为对象数组，所有项均绑定当前会话与 C01。完整无降级仅接受
  `insufficient_points`；质量不足须有 `quality_not_complete`；脚本降级须有
  `script_fallback_affected`。数量与原因集合同时核对，拒绝缺项、重复、错误原因及
  其他会话，双原因不约束顺序。畸形字段只记验收失败，不因此抛错跳过后续正常清理。
- 离线 HTTP 替身补齐合成成长载荷，历史质量变异用例同步相应基线与原因。新增 7 个测试
  方法覆盖六类质量/降级组合、仅末轮降级、401/404/500 携合法载荷、非对象/缺字段、
  错误数组/游标类型、伪造趋势、缺失/错绑/不合格基线，以及畸形、缺失、重复、错误原因。
  逐字段负例从正确载荷变异，双原因同长度重复项也有回归。
- 新用例保留真实 ApiClient 的 JSON/cookie/header 序列化，每例核对成长 GET 恰好一次、
  零 HTTP 连接残留及会话/账号两次 DELETE。HTTP、数据库和 Worker 为受控替身；
  未调用后端成长函数生成预期，没有真实账号、真人作答、研究数据或真实数据库。
- 本步仅验证新账号单会话语义，不是完整成长 Schema、多次练习趋势分数/维度分计算、
  分组身份、分页、基线 measuredAt 时间语义、推荐内容或 notice 校验。其他入口异常的
  自动清理不在本步保证内，也未将 BYOK 配置或连接测试视为真实训练链路接通。

## 本步实测与历史区分

| 检查 | 本步结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 51 项通过，无失败、无跳过 |
| 全部 QA unittest（下方“可复现的受限目录联合验证”包装） | 88 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed，无失败、无跳过 |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

联合包装将 PG 启动器 ROOT 与 TMPDIR/TEMP/TMP 指向 `research/.offline-checks-*`，
关闭字节码、pytest 根缓存和第三方插件自动加载，退出自动清理，不写根
`.local/verification/`。文档定稿后再执行同样验证；终态结果、Windows 兼容空白、
修改范围及临时残留检查以最终结构化输出 checks 为准。

### 修复前复现（开发过程，不列入最终 checks）

先补齐成长替身和 7 个新增测试方法，运行尚未修复的成长检查，实际得到 **7 个测试方法、
96 条 failures、1 条 error、0 skipped**。此计数包含 subTest，且部分失败来自旧检查名
与新 helper 的“成长”失败分类不一致，不能解释为 97 个独立缺陷。空壳载荷和伪造趋势等
负例实际出现“未检测到失败”，另有一条运行错误。随后局部修复成长检查，入口 51 项通过；
又补强仅末轮降级和单字段假值变异，全部 QA 88 项及研究回归通过。上述修复前失败不
填入最终 checks，也不作为真实服务或研究结果。

上一小步历史摘要一致性的 44 项/81 项，以及更早证据锚定的 36 项/73 项，均为历史
记录，现已包含在本步入口与 QA 回归内，不能重复相加；下方历史下载模块 111 项本步未重跑。

## 尚未验证与下一小步

- 本步未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装升级、
  系统凭据、真实供应商或真人研究，也未运行前端、Ruff/mypy。
- 未接业务数据库、使用真人研究数据或供应商密钥/付费服务；未启动额外 agent、守护
  进程或长期服务，未对外发布、推送、发消息、提交申请或招募。
- 专家测量结构确认、内容专家审核、研究许可、招募盲评及真实供应商授权仍为人工事项；
  离线通过不替代这些证据，继续挑选其他可执行的本地工程任务。
- 下一会话选择 QA 联合入口或下载模块另一个有真实源码依据、可离线复现的验收异常
  分支，先核对契约再复现、最小修复并验证；源码已正确就不改。不要重复本步单会话
  成长语义、已有历史/证据/导出隔离、Worker/API 生命周期或统计/CLI 修复。
- 继续只写 `qa/`、`research/`，临时数据留在允许目录并清理，不接真实库或模型、
  不自行启动 agent/服务，不改其他泳道、根计划或 Git 历史。完成一个可验收小步即
  验证交接；整体目标与实测证据未全部齐备前保持 status=continue，由外部调度器续接。

---

以下为**历史交接**。其“本次”“本步”和续接方向仅指对应历史小步；最新状态以上方为准。

# 历史交接（2026-11-26，历史摘要一致性小步）

## 本步结论与范围

已完成一个可离线验收的小步：收紧 `run_full_chain()` 的历史列表断言，新增 8 个测试
方法。入口 **44 项通过**、全部 QA Python **81 项通过**，均无失败、无跳过；研究
pytest 与标准库隔离 unittest 分别通过同一套 **121 项**，不重复相加。泳道整体保持
**continue**；离线受控替身不代表真实服务、完整产品或研究验收。

本步只修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、
`qa/README.md`、`research/HANDOFF.md`。没有改后端、契约、架构、BYOK、CLI 目标护栏、
Worker 清理或统计源码，没有新增依赖、提交、推送或改写 Git 历史。

## 实现与真实契约依据

- 原历史检查只用 `any()` 查当前 `sessionId`，未检查 HTTP 状态、重复记录、任务、
  报告就绪状态、质量和分数；畸形历史页还可能抛错，跳过后续正常注销与资源清理。
- 现要求历史为 HTTP 200、`items` 为对象数组，目标会话在当前页恰好一条；该记录须为
  `scenarioStableKey == "c01"`、`state == "REPORT_READY"`、`hasReport is True`，
  `quality` 与报告一致且属于 complete/partial/insufficient。
- 有综合分时，报告与历史都须为严格的 int/float（不接受 bool），报告分数在 0–100
  内并与历史精确相等，拒绝字符串、NaN/Infinity 及冲突值，不用类型转换或容差掩盖差异。
  0 是有效分数；报告无分数时，历史可省略 `overallScore` 或显式 null，但不能是
  0、False、空串或其他有值结果。
- 只读核对 `services/platform/src/career_sim/usecases/training.py::list_sessions()`
  与 `contracts/openapi/v1.json` 的 SessionPage/SessionListItem/Quality：真实摘要包含
  任务、状态、hasReport、quality，有报告且综合分非空时才写入数值分数。
  没有调用后端被测函数生成测试预期值。离线 HTTP 替身补齐本步使用的摘要字段与
  `nextCursor`，仍是精简调用替身，不是完整 Schema fixture。
- 8 个新增测试方法覆盖：401/404/500 携合法响应体、非对象页/畸形 items、缺失/其他会话、
  相同及冲突重复项、畸形相邻项、错误任务/状态/hasReport、质量缺失或冲突，以及
  分数缺失、错误类型、布尔数值混淆、NaN/Infinity 和分数不一致。正例覆盖合法 0/80/100、
  int/float 同值、前后无关会话及 partial/insufficient 报告无综合分。
- 响应变异发生在真实 ApiClient 的受控 HTTP 传输层，保留 JSON/cookie/header 序列化。
  每例确认历史 GET 恰好一次、零 HTTP 连接残留及会话/账号两次 DELETE；历史错误记为
  验收失败而不因这些响应跳过清理。这不是所有入口异常均能自动清理的保证。
- 当前账号为新建且只有一个完成会话，只验证当前页，不新增分页遍历；其他记录仅要求为
  对象，不审计其全部字段。不是完整历史/报告 Schema、时间、revision、全部隐私字段、
  导出一致性或评分语义审计，也不要求每种 partial 报告必须有或没有综合分。

## 本步实测与历史区分

| 检查 | 本步结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 44 项通过，无失败、无跳过 |
| 全部 QA unittest（下方“可复现的受限目录联合验证”包装） | 81 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed，无失败、无跳过 |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

联合包装将 PG 启动器 ROOT 和 TMPDIR/TEMP/TMP 指向 `research/.offline-checks-*`，
关闭字节码、pytest 根缓存与第三方插件自动加载，退出自动清理，不写根
`.local/verification/`。文档定稿后再执行相同验证；终态结果、Windows 兼容空白、
修改范围与临时残留检查以最终结构化输出 checks 为准。

### 修复前复现（开发过程，不列入最终 checks）

先补齐摘要替身和 8 个新增历史测试方法，再运行尚未修复的 `run_full_chain()`，实际
得到 **8 个测试方法、37 条 failures、9 条 errors、0 skipped**。失败/错误计数包含
subTest，不是 46 个独立测试方法：旧逻辑漏检状态和摘要冲突，畸形响应会抛错。
随后局部替换历史检查，修复后入口 44 项和联合回归全部通过。此修复前预期失败只记录
开发过程，不混入最终 checks，不视为真实 API/数据库或研究结果。

上一小步证据锚定的入口 36 项/QA 73 项，以及更早下载模块 111 项，均为下方历史记录；
本步实际入口与 QA 计数以上表为准。证据、隔离、Worker、CLI 既有测试包含在本步回归内，
不能把历史计数重复相加；本步未重跑下载模块。

## 尚未验证与下一小步

- 本步未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装升级、
  系统凭据、真实供应商或真人研究，也未运行前端、Ruff/mypy。
- 未连接业务数据库，未使用真人作答、评分、研究数据或供应商密钥/付费服务；未启动
  额外 agent、守护进程或长期服务，未对外发布、推送、发消息、提交申请或招募。
- 专家测量结构确认、内容专家审核、研究许可、招募盲评和真实供应商授权仍为人工事项；
  离线通过不替代这些证据，也不阻碍继续执行其他获授权的本地工程任务。
- 下一会话选择 QA 联合入口或下载模块另一个有源码依据、可离线复现的验收异常分支，
  先核对真实契约，再复现、最小修复并匹配验证。不要重复本步历史一致性、已有证据锚定、
  导出隔离、Worker/API 观察生命周期或既有统计与 CLI 修复；源码已正确就不改。
- 继续只写 `qa/`、`research/`，临时数据留在允许目录并清理；不接真实库或模型、
  不自行启动 agent/服务、不改其他泳道、根计划或 Git 历史。完成一个可验收小步后立即
  验证交接，整体目标与实测证据齐备前保持 status=continue，由外部调度器安排后续会话。

---

以下为**历史交接**。其“本次”“本步”和续接方向仅指对应历史小步；最新状态以上方为准。

# 历史交接（2026-11-26，报告证据锚定小步中断续接）

## 本步结论与范围

已接续并核验中断现场的报告证据锚定修复与 8 个新增离线测试方法，没有另起新功能。
入口 **36 项通过**，全部 QA Python **73 项通过**；研究 pytest 与标准库隔离
unittest 分别重新通过同一套 **121 项**，不重复相加。泳道整体仍为 **continue**，
离线受控替身不代表真实服务、完整产品或研究验收。

本步最终改动限定为 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、
`qa/README.md`、`research/HANDOFF.md`。其中前三个文件的证据修复在中断前已经存在，
本次先检查并保留，再完成独立验证与交接。没有改动统计源码、后端、契约、架构或
BYOK 边界，没有新增依赖、提交、推送或改写 Git 历史。

## 源码实现与核查依据

- 原全链路只核对 observed 指标的 evidence 真值，并抽查第一个 observed 指标的
  第一条证据是否包含字段；并未对照原始学生句段，畸形首项还可能抛错并跳过正常清理。
- 现保留本会话 COMPLETE 轮次，建立已确认学生话语与句段索引，逐条检查每个 observed
  指标的所有 evidence：话语和句段存在、引文非空且精确、句段内唯一匹配，以及严格
  整数的 Unicode 码点 `[startCp, endCp)` 区间。唯一匹配检查包含重叠出现的短引。
- 未确认或非学生话语不作为证据来源；重复话语/句段标识、缺失或畸形 segments、
  空句段、畸形 evidence、错引及错误范围返回验收失败。新增负例均检查零 HTTP
  连接残留与会话/账号两次 DELETE；这不是所有入口异常均能自动清理的保证。
- 新增 8 个测试方法覆盖错绑引用、来源身份/确认状态、负数/越界/错位/布尔/浮点/字符串
  偏移、空引文/不存在引文/重叠引文、后续指标和后续证据、畸形证据及重复来源；
  正例验证多句段、多条证据、后轮合法引用及 emoji/ZWJ/重音字符的句段内码点偏移。
- 本次只读核对 `services/platform/src/career_sim/usecases/training.py` 的
  `turn_detail()` 与 `services/platform/src/career_sim/domain/evidence.py` 的
  `verify_judge_criteria()`：真实轮次提供学生确认状态与句段，证据偏移相对句段，
  引文必须唯一精确匹配。没有以直接调用被测后端校验器代替独立 QA 断言。
- 仍不是完整报告 JSON Schema、重复指标码、句段与整条作答一致性、快照摘要、
  全部隐私字段或评分语义审计。HTTP、数据库和 Worker 均为受控替身，不启动真实服务。

## 本次实测与历史区分

| 检查 | 本次结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 36 项通过，无失败、无跳过 |
| 全部 QA unittest（下方保留的“可复现的受限目录联合验证”包装） | 73 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed，无失败、无跳过 |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

联合包装将 `run_postgres_checks.ROOT` 和 TMPDIR/TEMP/TMP 指向
`research/.offline-checks-*`，关闭字节码、pytest 根缓存及第三方插件自动加载，
退出自动清理，不让 QA 默认写根 `.local/verification/`。文档定稿后再执行相同验证，
终态结果、Windows 兼容空白、变更范围及临时残留检查以最终结构化输出 checks 为准。

### 基线复现与内存变异（开发验证，不列入最终 checks）

本次通过只读 `git show HEAD:qa/e2e_joint_acceptance.py` 提取旧 `run_full_chain()`，
只在内存中替换函数后运行全部 8 个新增证据测试方法，实际得到 **34 条失败记录、
5 条错误记录、0 skipped**。这些计数包含 subTest，不是 39 个独立测试方法；旧行为
漏检证据或在畸形证据上抛错。没有把源码回退或写回基线，也未改 Git 历史。

随后分别在内存中移除重叠唯一性检查、允许 bool 作为 int 偏移，各运行匹配的一个
回归方法，两种变异都被新测试捕获，各 **1 条失败记录、0 errors**。变异结束后恢复
当前函数，实际工作区源码未受影响。中断记录中的旧通过数不是本次证据；以上仅记录
复现和测试敏感性，不将预期失败列入终态 checks 或冒称研究结果。

## 尚未验证与下一小步

- 本次未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装包、
  系统凭据、真实供应商或真人研究，也未运行前端、Ruff/mypy。下载模块 111 项为下方
  历史实测，本次没有重跑，不能计作本次通过。
- 未接业务数据库、使用真人作答/评分或研究数据，未使用供应商密钥/付费服务；
  未启动额外 agent、守护进程或长期服务，未对外发布、推送、发消息、提交申请或招募。
- 专家测量结构确认、内容专家审核、研究许可、招募盲评及真实供应商授权仍为人工事项，
  离线通过不替代这些证据；继续挑选其他可执行本地工程任务。
- 下一会话只选 QA 联合入口或下载模块中另一个有源码依据的离线异常分支，先核对真实
  调用契约，用受控替身复现，再最小修复。不要重复本步证据锚定、上一小步导出隔离、
  历史 Worker/API 观察生命周期或既有 α/ICC/CLI 修复；若源码已正确就不改。
- 继续只写 `qa/`、`research/`，临时测试数据留在允许目录并自动清理，不连接真实库或
  模型、不启动额外 agent/服务、不改其他泳道/根计划/Git 历史。完成下一个可验收小步
  后立即验证交接；整体目标和实测证据未全部齐备前保持 status=continue。

---

以下为**历史交接**。其“本次”“本步”和续接方向仅指对应历史小步；最新状态以上方为准。

# 历史交接（2026-11-26，双测试者导出隔离小步）

## 本步结论与范围

已完成一个明确可验收的小步：补齐 `qa/e2e_joint_acceptance.py` 的双测试者导出
隔离验收，新增 6 个测试方法。入口 **28 项通过**，全部 QA Python **65 项通过**；
研究 pytest 与隔离 unittest 分别重新通过同一套 **121 项**，不重复相加。
泳道整体保持 **continue**；离线受控替身不代表真实服务、完整产品或研究验收。

本步仅修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、
`qa/README.md`、`research/HANDOFF.md`。没有改变架构、BYOK、后端导出实现、契约、
CLI 目标护栏、Worker 清理或统计源码；没有新增依赖，也没有提交或改写 Git 历史。

## 源码实现与覆盖边界

- 原 `run_isolation()` 的“报告与导出不出现对方账号名”只检查报告，从未读取本人导出；
  跨账号导出只有 A→B，A 本人报告的 HTTP 状态还会被 B 覆盖，两个 `/me` 状态未参与断言。
- 现实际读取双方本人导出各一次，双向检查跨账号导出为 404；独立保存双方本人报告状态，
  身份读取要求 HTTP 200 且账号名为非空字符串，再执行报告与导出中的对方身份检查。
- 本人导出要求 HTTP 200、对象载荷、`sessionId` 等于本人会话、`reportId` 与本人报告
  的非空字符串标识一致、`export` 为对象且 `deidentified is True`，完整 JSON 不含对方账号名。
  非对象、缺字段或错误状态只记验收失败，不因这些导出载荷跳过后续两名账号的清理。
- 已只读核对真实报告路由、`evaluation.export_payload()` 和报告契约：导出以报告载荷为基础，
  保留 `reportId`/`sessionId` 并增加 `export`。离线 HTTP 替身据此从“仅导出元数据”改为
  “报告内容加导出元数据”，但仍是有意精简的调用替身，不是完整报告 Schema 验证。
- 新增测试覆盖四个导出请求确实发生、任一方向越权成功、双方导出的嵌套 summary/evidence
  身份泄漏、401/404/500、null/数组/空对象/字符串/错误对象、缺失/错绑关联字段、
  缺失/畸形导出元数据及非布尔 True 标记，以及双方本人报告或 `/me` 携正常形状载荷返回 500。
- 响应注入限定在隔离阶段，保留真实 ApiClient JSON/header/cookie 序列化；每个场景仍核对
  零 HTTP 连接残留及两次账号 DELETE。HTTP、数据库和 Worker 全为受控替身，不启动真实服务。
  这里只验证关联与对方合成账号名，不是全部隐私字段、证据语义或完整脱敏审计。

## 本步实测（不沿用历史通过数）

| 检查 | 本步结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 28 项通过，无失败、无跳过 |
| 全部 QA unittest（下方保留的“可复现的受限目录联合验证”包装） | 65 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed，无失败、无跳过 |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

联合包装将 `run_postgres_checks.ROOT` 和 TMPDIR/TEMP/TMP 指向
`research/.offline-checks-*`，关闭字节码、pytest 根缓存与第三方插件自动加载，退出自动清理，
不让 QA 默认写根 `.local/verification/`。文档定稿后的终态复验、Windows 兼容空白、
变更范围和临时残留检查以最终结构化输出 checks 为准。

### 修复前复现与中途情况（不列入最终 checks）

先新增 6 个测试方法。首次定向运行还发现新测试按完整 Cookie 统计请求，会被清理阶段
CSRF Cookie 的正常轮换干扰；改为按登录会话 Cookie 识别请求后，在未改实现时实际
执行 7 个隔离测试，得到 **45 条测试/subTest 失败记录、0 errors**。45 不是独立测试方法数：
导出请求缺失 3 条、错误状态/畸形导出 16 条、嵌套身份泄漏 4 条、B→A 越权成功 1 条、
导出绑定/标记 18 条、本人报告/身份错误状态 3 条。随后最小修复实现，入口 28 项及
联合回归全部通过。修复前失败与中途通过仅记录开发过程，不当作终态检查或研究结果。

## 尚未验证与下一小步

- 本步未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装升级、
  系统凭据、真实供应商或真人研究；也未运行前端、Ruff/mypy。下方浏览器下载 111 项是
  历史实测，本步未重跑，不能计作本步证据。
- 未接真实业务数据库、使用真人作答/评分、研究样本或供应商密钥；未启动额外 agent、
  守护进程或长期服务，未提交、推送、发布、对外发消息、申请审批或启动真人研究。
- 专家测量结构确认、内容专家审核、研究许可、招募盲评和真实供应商授权仍需人工完成；
  离线通过不替代这些事项，也不据此停止其他可执行本地工程。
- 下一会话只选 QA 联合入口或下载模块另一个经源码确认的离线异常分支，先核对真实调用
  契约、以受控替身复现，再最小修复。不要重复本步导出隔离、历史 Worker 清理、API 观察
  生命周期或既有 α/ICC/CLI 修复；若源码已正确，不为制造改动而重写。
- 每小步只写 `qa/`、`research/`，测试沙箱留在允许目录并清理；不接真实库或模型，
  不自行启动 agent/服务，不改其他泳道、根计划或 Git 历史。完成匹配的终态验证后立即
  交接；整体目标与实测证据齐备前保持 status=continue，由外部调度器开新会话续接。

---

以下为**历史交接**，保留 Worker、API 观察生命周期、α/ICC 契约及受限目录联合验证包装。
下方“本次”“本步”和续接方向仅指对应历史小步；最新状态以上方为准。

# 历史交接（2026-11-26，联合入口 Worker 资源清理小步）

## 本步结论与范围

已完成一个明确可验收的小步：修复 `qa/e2e_joint_acceptance.py` 的 Worker 生命周期
清理缺口，新增 8 个离线测试方法。入口最终 **22 项通过**，全部 QA Python
**59 项通过**；研究 pytest 与隔离 unittest 分别重新通过同一套 **121 项**。
泳道整体保持 **continue**，离线替身不代表真实进程、在线产品或研究验收。

本步仅修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、
`qa/README.md`、`research/HANDOFF.md`。没有改变架构、BYOK 边界、CLI 目标护栏、
统计源码、供应商或数据库业务，也没有新增依赖、提交或改写 Git 历史。

## 源码实现与回归边界

- `run_timeout()` 的超时 Worker、恢复健康 Worker，以及 `run_misquote()` 的错引
  Worker，均将 `start()` 与启动提示放入已有 `try/finally`，确保启动或提示异常后仍停止。
  `main()` 原有健康 Worker 的启动已在保护内，未为此重写入口。
- `WorkerProcess.stop()` 以 terminate → wait(timeout=10) 请求退出；等待超时则
  kill → wait(timeout=10)，补上强制终止后的有界等待。只有确认已退出或等待完成才
  清除进程引用；poll/terminate/wait/kill 或第二次等待异常仍向上传播，并保留引用。
- stop 的 `finally` 关闭日志，覆盖未启动、已退出、正常退出与清理异常；成功停止后
  重复清理不重复发送进程信号。未新增重启、重复启动或进程树管理能力。
- 新增回归覆盖三个 Worker 的 start/启动提示失败，CLI 的 Popen/日志 write/flush
  失败，未启动/已退出/正常停止/幂等清理，超时 kill 后再次等待，以及各清理阶段异常
  与第二次等待超时。测试核对资源所有权及生命周期方法顺序，不依赖 MagicMock 真值调用。
- HTTP、数据库、Worker/Popen 均为受控替身；日志为内存对象或 mock，不启动真实服务。
  这些测试只能证明脚本调用契约与清理分支，不能证明 Windows 操作系统层实际退出行为。

## 本步实测（不沿用历史通过数）

| 检查 | 本步结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 22 项通过，无失败、无跳过 |
| 全部 QA unittest（下方保留的“可复现的受限目录联合验证”包装） | 59 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed，无失败、无跳过 |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

上述研究 pytest/unittest 不重复相加。联合包装将 `run_postgres_checks.ROOT` 和
TMPDIR/TEMP/TMP 指向 `research/.offline-checks-*`，关闭字节码、pytest 根缓存和
第三方插件自动加载，退出自动清理，不让 QA 默认写根 `.local/verification/`。
文档定稿后的终态复验、Windows 兼容空白、变更范围与临时残留检查以结构化输出 checks 为准。

### 修复前复现与中途结果（不列入最终 checks）

先新增 8 个测试方法，在未改实现时实际定向运行，得到 **8 tests、19 条失败记录、
0 errors、0 skipped**；19 包含 subTest 失败，不是 19 个独立测试方法。
原实现遗漏日志 close、三个调用点的启动失败清理，以及 kill 后第二次等待。
最初顺序断言曾计入 MagicMock 的 `__bool__()`；改用 `method_calls` 排除测试噪声后
再次复现，仍为上述 19 条实际失败。随后最小修改实现，入口 22 项及联合回归通过。
修复前失败和中途验证只记录开发过程，不当作最终检查或研究结果。

## 尚未验证与下一小步

- 本步未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装升级、
  系统凭据、真实供应商或真人研究；也未运行前端、Ruff/mypy。下方下载模块 111 项属于
  上一小步历史实测，本步没有重跑，不能计作本步证据。
- 未使用真实业务数据库、研究样本、真人作答/评分或供应商密钥；未启动额外 agent、
  守护进程或长期服务，未提交、推送、发布、对外发消息、申请审批或启动真人研究。
- 专家测量结构确认、内容专家审核、研究许可、招募盲评与真实供应商授权仍需人工完成；
  不用离线通过代替，也不因此停止其他可执行的本地 QA/研究工程。
- 下一会话只选 QA 联合入口或下载模块中另一个经源码确认的离线异常分支，先核对真实
  调用契约，以受控替身复现再最小修复。不要重复本步 Worker 清理、上一小步 API 观察
  生命周期，或既有 α/ICC 与 CLI 修复；若源码已正确，不为制造改动而重写。
- 每小步只写 `qa/`、`research/`，测试沙箱留在允许目录并清理；不接真实库或模型，
  不自行启动 agent/服务，不改其他泳道、根计划或 Git 历史。运行终态验证后立即交接，
  整体目标和实测证据齐备前保持 status=continue，由外部调度器新会话续接。

---

以下为**历史交接**，保留 API 观察生命周期、α/ICC 契约与联合验证包装。
下方“本次”“本步”和续接方向仅指对应历史小步；最新状态以上方为准。

# 历史交接（2026-11-26，API 观察完整生命周期小步）

## 本步结论与范围

已完成一个明确可验收的小步：修复 `qa/browser_e2e_downloads.mjs` 中
`captureApiJson` 在响应体先完成时提前清除总超时、退订网络观察的问题。
新增 10 项受控 CDP 离线回归，下载模块最终 **111 项通过**。泳道整体保持
**continue**，不把离线替身验证扩称为真实浏览器、完整后端或研究验收。

本步只修改 `qa/browser_e2e_downloads.mjs`、`qa/browser_e2e_downloads.test.mjs`、
`qa/README.md`、`research/HANDOFF.md`。没有改变技术架构、BYOK 边界、统计源码、
浏览器业务接线或其他泳道；没有新增依赖，也没有提交或改写 Git 历史。

## 实现与回归边界

- 单个 Promise 统管响应体和触发动作；两者均完成才返回既有
  `{ json, triggerResult }`，公共签名不变。
- 总超时与断连、重复匹配响应观察延续到整个操作终态，修复响应体成功后触发动作
  卡住仍永久等待、或后续断连/歧义响应被忽略的问题。重复 `loadingFinished`
  不重复读取响应体。
- 成功和失败统一清理计时器、订阅；处理迟到的 resolve/reject 与响应体失败。
  部分订阅创建失败会清理已建订阅，且不触发 UI。超时只结束本函数的观察与等待，
  并不强制取消底层触发动作或 CDP 命令。
- 仍仅观察页面真实网络响应，不启用 Fetch 拦截或替换请求、返回值。
  `downloadJson`、报告/历史校验器与浏览器调用方没有修改。
- 新增 10 项覆盖：响应体先完成、断连、重复匹配、触发失败、卡住触发的总超时、
  触发迟到 resolve/reject、触发先完成、响应体迟到失败、部分订阅失败。
  首项还验证重复完成事件只读取一次响应体；既有 101 项保持通过。

## 本步实测（不沿用历史通过数）

| 检查 | 本步结果 |
| --- | --- |
| `node --check qa/browser_e2e_downloads.mjs` | 通过 |
| `node --check qa/browser_e2e_downloads.test.mjs` | 通过 |
| `node --test qa/browser_e2e_downloads.test.mjs` | 111 项通过，无失败、无取消、无跳过 |
| 全部 QA unittest（下方历史区保留的受限目录包装） | 51 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed，无失败、无跳过 |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，无失败、无跳过 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过 |

QA Python 与研究检查均重新执行，不将 pytest/unittest 的同一套 121 项相加。
临时下载数据在 `qa/.browser-download-test-*`，Python 联合检查将
`run_postgres_checks.ROOT` 与 TMPDIR/TEMP/TMP 指向 `research/.offline-checks-*`，
关闭字节码、pytest 根缓存与第三方插件自动加载，结束自动清理。
文档定稿后的终态验证、空白、变更范围和残留检查以本步结构化输出 checks 为准。

### 修复前复现与中途结果（不列入最终 checks）

先新增最初 9 项生命周期回归，未改实现时执行
`node --test --test-name-pattern='离线 API 生命周期' qa/browser_e2e_downloads.test.mjs`，
实际 **5 passed、4 failed**。四项失败分别为提前退订、漏掉后续断连、漏掉重复匹配响应、
卡住触发动作失去自身总超时；外部 watchdog 仅防止回归测试挂死，不替代被测超时。
实现修复后曾有 110 项通过；之后补齐部分订阅失败及重复完成事件断言，最终为 111 项。
这些中途数字只记录复现过程，不是终态检查或研究结果。

## 未验证事项与下一小步

- 本步未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、真实下载、安装升级、
  系统凭据或真实供应商验证，也未执行 UI 文案回归、完整前端或 Ruff/mypy。
- 未使用真实业务数据库、真人作答/评分、研究数据或供应商密钥；没有启动额外 agent、
  守护进程或长期服务，没有推送、发布、对外发消息、申请审批或启动真人研究。
- 专家测量结构确认、研究许可、招募盲评与真实供应商授权仍需人工完成；不能因本步
  离线通过而标记完成，也不据此阻塞其他可执行的本地 QA/研究工程。
- 下一会话只选择 QA 联合入口或下载模块中另一个已核实的离线异常分支，先读源码与
  真实调用契约，用受控替身复现再最小修复；不要重复本次生命周期修复或先假定存在缺陷。
- 每小步仅写 `qa/`、`research/`，测试沙箱留在允许目录并清理；不接真实库或模型，
  不自行启动 agent/服务，不改根计划、其他泳道或 Git 历史。运行对应终态检查后立即交接，
  整体目标和实测证据齐备前保持 status=continue。

---

以下为**上一小步历史交接**，原有 α/ICC 契约、历史实测和可复现联合验证包装保留。
以下区段的“本次”“本步”和续接方向仅指上一小步；最新状态与下一步以上方为准。

# 历史交接（2026-11-26，α/ICC 函数级数值范围小步）

## 计划与结论

已完成一个可验收增量：为 `research/metrics.py` 中 α/ICC 的直接函数调用补齐
关键中间量的保守数值范围护栏，明确返回有限结果或不回显测量原值的受控
`ValueError`，新增 17 项离线回归。泳道整体仍为 **continue**：QA 联合入口与
浏览器下载模块的离线故障覆盖尚可继续完善，本步不是完整研究或在线产品验收。

本步只修改 `research/metrics.py`、`research/test_metrics.py`、`research/README.md`、
`research/HANDOFF.md`。未修改 `qa/`、既有 `test_metrics_cli.py`、`analysis_plan.md`、
其他泳道、根计划、`docs/AUTOPILOT_*` 或 Git 历史；未新增依赖。

## 源码实现

- 新增私有有限值检查与均方计算助手，逐项检查非零偏差的平方、平方和、加权平方和
  及除自由度后的结果。以乘法求平方并检查有限性，避免原来的浮点幂直接抛出
  `OverflowError`；错误只含静态说明，不带测量原值。
- α 保留原公式与样本方差口径，检查列均值、条目方差、行总分、总分方差、方差和、
  比值及最终结果。非零平方项或方差等已检查量下溢为零时明确拒绝，不静默丢弃小项，
  也不把数值下溢误当真正的总分恒定。有定义的负 α 原样保留。
- ICC 保留先去公共偏移、直接计算残差平方和的路径，以及与原公式等价的非负分母
  三项表示；检查中心化值、均值、均方、分母各项、分母和最终比值。非零分母项
  下溢时报告数值范围错误，不混同真正的零分母设计，不把分母溢出造成的假零当结果。
- `ms_rows`、`ms_cols`、`ms_error` 保持原始计分单位的平方；不静默改成归一化分量。
  有定义的负 ICC 不裁剪，包括原有可小于 -1 的情形。α 总分真正恒定、ICC 分母真正
  为零时，保留无定义统计量的明确 `ValueError`。
- 这是保守范围拒绝，不是任意量级的归一化算法。数学上有定义、但当前计算路径
  中间量不可表示时也允许拒绝；并非保证所有病态矩阵或浮点舍入路径的计算精度。
  可表示的次正规均方不一律拒绝，新增专门的成功回归与独立算式核对。
- 未改变公共 `mean`、`variance`、`covariance`、ANCOVA、覆盖率函数或 CSV/CLI 选项。
  既有 CLI 的退出码、脱敏错误与成功输出契约继续保留，并随全量回归重新验证。

## 离线回归与临时文件

- `test_metrics.py` 新增 `ReliabilityRangeTests` 的 17 项回归；数学函数从 73 项增至
  90 项，加上既有 CSV/CLI 31 项，研究回归共 **121 项**。测试只内嵌数学矩阵，
  不代表研究样本、专家评分、真人结果或可靠性达标证据。
- 新增覆盖有限输入产生的均值/总分/偏移溢出，平方、加权平方和、方差和、比值与
  ICC 分母溢出，以及平方项、除自由度后的方差/均方、ICC 分母项下溢为零。
  同时验证异常类型、静态错误说明和调用方矩阵不被修改。
- 以独立 Fraction 公式确认有定义的极端设计、合法次正规均方，以及两种基准矩阵在
  正负 `2**-500`、`2**500` 缩放下的 α/ICC 与均方单位；预期值不由被测函数产生。
- 原有独立对照均保留：729 个三行两列矩阵的 α/ICC、81 个两行两列矩阵的 ICC、
  486 组小整数 ANCOVA 设计的 Fraction 高斯消元、440 组集合交集计数表。
  这些数字是数学枚举用例数量，不是人数或研究样本量。
- 既有 CLI 回归只在本副本 `research/.metrics-cli-*` 创建数学 CSV，结束自动清理。
  联合验证还将 QA 的 `run_postgres_checks.ROOT` 和 TMPDIR/TEMP/TMP 指向
  `research/.offline-checks-*` 临时沙箱；不让 QA 默认写入根 `.local/verification/`。
  QA 的 HTTP/数据库/Worker/子进程行为使用受控替身，不启动真实数据库或服务。

## 本次实测

以下在计算源码与测试定稿后实际执行，不沿用上一轮通过数，也不把 pytest 与
unittest 对同一套测试的通过数相加。Python 版本为 3.12.10。

| 检查 | 本次结果 |
| --- | --- |
| 全部 QA unittest（下述沙箱包装中的 discover） | 51 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed，无失败、无跳过 |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 121 项通过，无失败、无跳过；隔离 site-packages/PYTHONPATH |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | 四类内嵌算式自检通过 |

文档定稿后的终态验证、Windows 兼容空白检查，以及覆盖未跟踪文件的范围、
尾部空白、EOF 与临时残留检查，以本轮结构化输出的 checks 为准。

### 可复现的受限目录联合验证

在本副本根目录执行以下 Git Bash 命令。临时沙箱只在 research 内，关闭字节码、
pytest 根缓存和第三方 pytest 插件自动加载，退出时自动清理。QA 使用真实现有测试，
其中 HTTP/数据库/Worker 等为受控替身，不代表实际后端或浏览器验收。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -B -X utf8 - <<'PY'
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

root = Path.cwd().resolve()
sys.path.insert(0, str(root / 'qa'))
import run_postgres_checks as runner

with tempfile.TemporaryDirectory(prefix='.offline-checks-', dir=root / 'research') as directory:
    environment = {'TMPDIR': directory, 'TEMP': directory, 'TMP': directory,
                   'PYTHONDONTWRITEBYTECODE': '1', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1'}
    with patch.dict(os.environ, environment), patch.object(tempfile, 'tempdir', directory), patch.object(runner, 'ROOT', Path(directory)):
        suite = unittest.defaultTestLoader.discover('qa', pattern='test_*.py')
        result = unittest.TextTestRunner(verbosity=1).run(suite)
    if not result.wasSuccessful() or result.skipped:
        raise SystemExit(1)
    commands = [
        ['-m', 'pytest', 'research', '-q', '-p', 'no:cacheprovider'],
        ['-I', '-S', '-m', 'unittest', 'discover', '-s', 'research', '-p', 'test_*.py'],
        ['-I', '-S', 'research/metrics.py', '--self-test'],
    ]
    for arguments in commands:
        command = [sys.executable, '-B', '-X', 'utf8', *arguments]
        print('CHECK:', ' '.join(command), flush=True)
        code = subprocess.run(command, env={**os.environ, **environment}, timeout=120, check=False).returncode
        if code:
            raise SystemExit(code)
print('Offline checks passed; temporary sandbox cleaned.')
PY
```

### 修复前复现与中途情况（不列入最终 checks）

- 先新增最初 13 项范围回归，再执行 `python -B -X utf8 -m pytest
  research/test_metrics.py -k ReliabilityRangeTests -q -p no:cacheprovider --tb=short`，
  实际为 **12 failed、1 passed、73 deselected，0.30 秒**。失败包括原生溢出、
  非有限中间量未拒绝、分母溢出后返回假零和非零平方项下溢被静默丢弃。
- 初版护栏与 13 项回归完成后，全量研究 pytest 为 **117 passed，0.83 秒**。
  随后细化总分溢出测试，新增除自由度下溢、分母项下溢和合法次正规均方回归，
  再执行上表的最终 121 项验证。117 不是最终代码通过数。
- 上述失败与中途通过只记录开发过程，不填入最终 checks，也不作为研究统计结果。

## 历史记录与尚未验证

- 上一小步已完成 CSV/CLI 文件、表格、列选项、有限值、整数组别方向与脱敏错误契约，
  新增 31 项 CLI 回归；当时研究总计 104 项、QA 51 项通过，属于历史记录。
  更早的覆盖率/拒收率分母与集合约束修复也未重复实施，既有测试本轮均重新通过。
- 函数范围护栏不提高任意极端输入的统计精度，也不将有限输出视为研究设计适用性证明。
  ANCOVA 仍仅是单一前测协变量、两组共同斜率的点估计，没有分层/题组因素、p 值、
  置信区间、缺失分析或模型假设检验，不是完整获准研究分析。
- 本步未新增 QA 故障测试；联合入口与浏览器下载脚本的离线故障覆盖仍可继续完善。
  未运行完整后端、在线 E2E、Chrome 下载、Tauri 原生保存、安装升级或真实供应商验证。
- 未读取业务数据库、真实作答/评分或研究样本，未使用真实模型凭据或付费服务。
  未启动 API、Worker、PostgreSQL、Chrome/Tauri、额外 agent、守护进程或长期服务；
  未提交 Git、推送、发布、对外发消息、联系专家或启动真人研究。
- 专家测量结构确认、研究许可、招募与盲评、真实供应商授权仍是人工事项，无本步
  完成证据；不据此阻塞继续本地统计与离线 QA 工程。

## 下一会话直接执行

1. 选 `qa/` 联合入口或浏览器下载模块的一个明确离线故障缺口。先读真实源码与测试，
   用受控替身复现，再做最小修复与回归，不把替身通过当真实 Chrome/Tauri 或
   API/Worker 验收。可优先检查 `test_e2e_joint_harness.py` 与
   `browser_e2e_downloads.test.mjs` 的异常分支。
2. α/ICC 本步范围契约已落地并实测，不要重复上一轮 CLI 修复或把本轮护栏扩称为
   任意精度算法。若后续发现具体未覆盖数值反例，先以内嵌数学矩阵及独立算式复现。
3. 每步只改 `qa/`、`research/`。临时数学 CSV/测试沙箱留在允许目录并自动清理；
   不接真实库或模型、不自行启动 agent/服务、不越界修改根计划或其他泳道。
4. 每个可验收小步运行匹配的终态验证、标准库隔离与
   `git -c core.whitespace=cr-at-eol diff --check`，同时检查未跟踪文件和临时残留。
   整体目标与实测证据齐备前保持 status=continue，由外部调度器开新会话续接。
