# qa/ — 联调、联合验收与质量门（QA 工作线）

本目录放联调、回归与验收脚本。当前试用版见[分版验收记录](../docs/releases/roadmap-068-072.md)。[0.1.3 发布与验收](../docs/发布与验收-0.1.3.md)保留原版操作说明。
[0.1.1 稳定化](STABILIZATION-v0.1.1.md) 和 [t7 联调](ACCEPTANCE.md) 保留原版本的历史结果。

## 0.7.2 试用与评审

用本版安装包和对应试用表复查异常提示。余额、限额和权限错误使用隔离测试响应复现。`services/platform/tests/cloud_http_peer.py` 只替换 DNS 和 HTTPS 连接，用标准库解析合成 HTTP 响应，覆盖普通和分块正文。套餐返回 403 或 503 时分别核对接口、权限、用量查询和服务故障。查看用量、查看旧报告、切换复盘轮次均不应重新发出模型请求。

[核对两次 AI 反馈](../docs/releases/cloud-review.md)说明试用者、组织者的分工和离线回归方法。[两轮匿名内容审阅](../docs/releases/expert-review.md)附逐人生成页面和两轮对照命令。本版沿用 0.6.2 的第 2 版验收方式，支持按同一指标检查两稿反馈和按回收编号复核专家两轮意见。请将演练与真实记录分开。0.6.4 的[试用表](pilot-feedback.html)新增同份报告的来源核验和系统朗读记录，旧表保留原字段。

组织者材料第 4 版更新[作答盲评与复算](../docs/releases/study-check.md)。对照前后测回执与人评人数，核对缺项不会被其他题的分数掩盖。试用者材料和安装包均标注实际版本。打开组织者目录中的「盲评演练.html」可用两份虚构作答试填。批次、题目版本和原回执的对应关系由组织者核对。不要把题库或私有映射发给评委。

在项目根目录或组织者包的「增补源码」下可执行以下回归。浏览器测试需要 Node.js 能找到 `playwright-core`，可通过 `NODE_PATH` 指定其父目录。Chrome 安装在其他位置时用 `CHROME_PATH` 指向可执行文件。

```powershell
python -B -I -S -X utf8 -m unittest discover -s research -p "test_*.py"
python -B -X utf8 qa/verify_blind_ratings.py
```

浏览器脚本在临时目录生成两个合成批次，检查离线显示、窄屏导航、进度恢复与错批拒收。两位模拟评委分别导出 CSV，再由 Python 核对等级、缺失项和综合分。该测试不会读取真实研究回执。

## Windows 打包与 MSI 回归

在项目根目录的 PowerShell 中构建并复测。每次构建先确认目标版本和源码一致。

```powershell
uv lock --project services/platform --check
python services/platform/packaging/build.py
pnpm --dir apps/desktop desktop:build
$version = (Get-Content apps/desktop/package.json -Raw -Encoding utf8 | ConvertFrom-Json).version
$package = Get-Item -LiteralPath "apps/desktop/src-tauri/target/release/bundle/msi/AI 职业情境模拟与能力诊断平台_${version}_x64_zh-CN.msi"
Get-FileHash -LiteralPath $package.FullName -Algorithm SHA256
python qa/verify_msi_startup.py $package.FullName --version $version
```

脚本通过 Windows Installer 的 `/a` 解包，使用独立的临时数据目录并保留测试日志。请使用可写的 ASCII 临时目录。
脚本先检查包内后端与静态首页，再检查首次初始化和就绪后两次重复打开、并行数据目录的服务身份及端口、与安装包版本匹配的目录（v0.7.2 共 22 题）、连续关窗、缺失数据库版本文件时的可见错误提示、数据保护和恢复重开。也可用 `python qa/verify_msi_startup.py --image <已完整解包的目录> --version $version` 复用镜像。
正式分发前还要在干净的 Windows 虚拟机中走完安装向导，验证完成页启动、快捷方式、WebView2 依赖与旧版升级。

### 中文档案与两段端口同时占满

在 Windows 测试机上执行这一组独立回归。运行期间测试脚本会临时占用回环地址的空闲端口 48080–48129 和 55432–55481，已有进程和系统预留端口保持原状。请与其他 MSI 回归分开执行。

```powershell
python -B -u qa/verify_msi_practice.py $package.FullName --version $version
```

脚本用临时中文用户目录和数据目录启动 v0.7.2，提供单独的 ASCII 别名目录，检查两个服务均改用其他端口。虚构用户完成 I07 的八轮作答和两次模拟评审，保存 D6.2 改写并核对 I08 推荐。释放端口后重开同一档案，复核数据库标识、账号、原话、引文、报告、目标和草稿。练习输入取自仓库内的 I07 样例，请保留对应的 `content` 目录。

### 跨版数据保留

以下三种回归只在临时目录内操作。需要 Windows、两个版本的 MSI 与联测依赖，使用虚构账号与本地模拟评审。若 MSI 同目录存在 SHA256SUMS.txt，脚本会先核对版本文件名和摘要。

```powershell
$old = ".local/release-0.6.7/CareerSim-0.6.7-windows-x64-zh-CN.msi"
$new = ".local/release-0.7.2/CareerSim-0.7.2-windows-x64-zh-CN.msi"
python -u qa/verify_msi_upgrade.py $old $new
python -u qa/verify_msi_upgrade.py $old $new --same-path
python -u qa/verify_msi_upgrade.py $old $new --retired-path
```

三条命令应逐条执行。默认变更中文安装路径，第二条沿用安装路径，第三条在临时目录移走旧版安装镜像，保留原目录联接并验证新安装可以接管旧数据。脚本要求服务从当前镜像启动、数据库未重建、旧账号可登录、八轮对话和报告可复核、未提交的练习还能继续。角色来源与型号单独核验，允许有逐轮依据的模拟、混合或未知标记修正，拒绝把模拟记录改为真实模型。保留首轮结果，失败重开不计为首启通过。

## 现行自动化测试与 5 级 E2E 总入口（v0.1.1+）

### 1. 静态校验、单元测试与全量 PostgreSQL 回归

```bash
python contracts/tools/validate_contracts.py
python content/tools/validate_content.py --self-test --check-fixture
python -m pytest research -p no:cacheprovider -q
python services/platform/scripts/lint.py
python services/platform/scripts/typecheck.py
node --test qa/*.test.mjs
pnpm --dir apps/desktop verify
cargo test --manifest-path apps/desktop/src-tauri/Cargo.toml --locked --offline
python qa/run_postgres_checks.py -ra
```

### 备份恢复与撤回演练

在项目根目录执行 `python -u qa/e2e_suite/run_e2e.py --tier 4 -k test_t4_10 --require-ready -v`。使用项目 PostgreSQL 中的 pg_dump、pg_restore 和 Python 的 cryptography 包。入口仅创建独立的临时测试集群及两个新库，不接收用户数据目录、数据库地址或外部备份。

在源库注册两名模拟用户。通过回环 API 生成含证据的报告并授权研究导出，逻辑备份后撤回文本外发和研究授权、删除一场练习。单独保存同意事件顺序与已完成删除回执标识。备份和回放清单分别加密，临时密钥仅用于当前测试进程，音频目录不参与逻辑备份。

恢复到空库后，先在事务中核对备份摘要、对象归属和事件顺序，回放撤回与删除请求，再启动恢复库的服务。重新登录核对两位使用者各自的历史列表、保留报告的所有原文片段、个人脱敏报告、已删除练习的状态、撤回后新练习与研究回执的限制，并等待后台物理清除回执。演练只覆盖这组固定事件，不提供任意生产备份的恢复接口，也未证明生产环境的数据恢复时间。

### 2. 5 级不透明盒端到端测试套件（`qa/e2e_suite/`）

主入口：`python qa/e2e_suite/run_e2e.py`（支持 `--tier {0,1,2,3,4,all}`、`--baseline-only`、`--require-ready`、`-k <expr>`、`-v`、`--json-report`、`--junit-xml`）。

| Tier | 目录 | 用例数 | 覆盖重点 |
| --- | --- | --- | --- |
| Tier 0 | `tier0_harness_self_test/` | 23 | 夹具/端口/`OpenAIStubServer`/音频夹具/`capability` 探针/PG 生命周期/CDP 冒烟 |
| Tier 1 | `tier1_feature_coverage/` | 75 | F01–F15 单特性覆盖（含 `t1_f15_*` 免配置本地 ASR/TTS 与条件授权） |
| Tier 2 | `tier2_boundary_corner/` | 77 | F01–F15 边界与 R2 UI/状态/分页回归（空/损坏音频、`ASR_PENDING` 丢弃、TTS 503、文本 `FAILED` 路由、`/history` 分页、`/report` 独立推荐、TTS/麦克风互斥） |
| Tier 3 | `tier3_cross_feature/` | 18 | 成对跨特性交互（含 `t3_17` 本地↔BYOK ASR 切换、`t3_18` 本地语音+TTS+受控回执导出） |
| Tier 4 | `tier4_real_world/` | 10 | 端到端真实应用闭环（研究管线、多槽 BYOK、桌面冷启动/崩恢复、`t4_09` 零配置本地语音+TTS+声学卡浏览器全链路、`t4_10` 隔离数据库备份恢复与删除撤回回放） |
| **合计** | `qa/e2e_suite/` | **203** | 零外部商业 API 依赖（`LocalAsrProvider` + `WindowsLocalTtsProvider` + `Mock*` + `OpenAIStubServer`） |

常用命令：

```bash
python qa/e2e_suite/run_e2e.py --tier 0 -v
python qa/e2e_suite/run_e2e.py --baseline-only -v
python qa/e2e_suite/run_e2e.py --tier all --require-ready -v
```

### 3. 本地 ASR / TTS 能力与条件化 `voice_asr_egress` 授权规则

- **零配置内置语音**：在未配置 BYOK `asr` 槽与外部 `PLATFORM_PROVIDER_HTTP_BASE_URL` 时，`ProviderResolver`（`mode="auto"`）默认将 ASR 路由到内置 `LocalAsrProvider`（`sherpa-onnx` SenseVoiceSmall），将 TTS 路由到 `WindowsLocalTtsProvider`（`POST /api/v1/sessions/{sessionId}/tts`，仅合成经审核的开场白与已完成角色回复，返回 PCM `audio/wav`、`Cache-Control: no-store`）。
- **条件化 `voice_asr_egress` 授权**：当激活的 ASR 为内置本地模型（`active_asr_mode="local"`）或测试 `mock` 时，音频不外发第三方，**豁免 `voice_asr_egress` 阻塞**；当用户配置外部 BYOK `asr`（`active_asr_mode="byok"`）或外部 HTTP ASR 时，重新强制要求 `voice_asr_egress` 授权，未授权返回 `403 CONSENT_REQUIRED`。

### 4. `--require-ready` 与 `has_git_baseline` 基线语义

- `--require-ready`：若任意测试因 `@pytest.mark.requires_capability(...)`（如 `has_pg_binaries`、`has_chrome_cdp`、`has_tauri_bundle`、`has_local_asr`、`has_local_tts`、`has_git_baseline`）跳过，则 `run_e2e.py` 以退出码 `1` 失败，确保全量验收无静默跳过。
- `has_git_baseline`（`capability.py`、`t1_f01_01`、`t3_16`、`t4_08`）：通过 `git status --porcelain --untracked-files=no` 严格校验所有**已跟踪文件**无未提交改动，并拦截 `.agents/`、`*.tmp`/`*.bak`、根目录临时文件等禁留产物；常规未跟踪文档（如 `docs/manual-test-plan-4p-v0.1.1.md`）默认放行。发布签收需强制拦截一切未跟踪文件时，可设置 `CAREER_SIM_E2E_STRICT_UNTRACKED=1`。

---

API 联合验收入口已按现行开放注册、会话 CSRF 与错引拒收枚举修复，并收紧目标选择、
可丢弃 QA 人工确认与连接秘密输出保护；这些行为有离线回归；
这不代表真实 API/PostgreSQL/Worker 联合验收已重新通过。浏览器脚本仍需按现行
Next/Tauri 入口重新联调，不能继承旧通过数，也不能把 DOM `.click()` 说成纯键盘验收。

## 最新离线小步（2026-11-27）：提交前会话 GET 断连后的资源清理

本副本真实起点 HEAD **`0daf26f`**，开始时工作树干净；下方 `8484b69` 等起点、通过数
及下一步均属历史副本。本步按最新交接只读核对并受控复现：注册已收到 201、六轮作答
及独立客户端刷新恢复均成功，但原 client 提交前读取会话断连时，`run_full_chain()`
尚未返回 tester，调用方没有该账号的清理句柄。这是 **QA 脚本资源交还前的异常收尾
缺口**，不是实际后端删除失败或数据库泄漏证据。

只给提交前的这一处 `client.request("GET", session_path)` 加普通异常保护。固定记录
“提交前读取会话异常”与“原始异常已隐藏”；仅本次注册回执为 201 时，用**原 client**
和已知 sessionId 调用既有 `cleanup_tester()` 一次。清理刷新 CSRF、读取最新 revision，
再删除会话/确认 404、删除账号/确认 401。伴随清理异常只另记固定脱敏失败，bare raise
保留原读取异常对象。`keep_account=True` 不跳过交还前补偿；不重试读取、不提交作答，
不改成功路径、刷新恢复保护、清理函数、main()/双账号清理或研究算法。

新增 **3 个 unittest 方法、18 个 subTest 子场景**，子场景不计为独立测试方法：

- request/getresponse/read 三阶段 ×两种 keep_account：6。
- 三阶段 ×会话/账号 DELETE 的 getresponse 伴随故障：6。
- CLI 三阶段 ×正常/账号 DELETE 响应伴随故障：6。

保留真实 `ApiClient` 构造/请求实现及 JSON、Cookie、Origin、CSRF、独立非空幂等键、
If-Match；观察器仍调用原实现，只替换 HTTP/数据库/Worker 外部边界。核对刷新恢复由
独立 cookie 副本客户端成功完成，而故障读取及补偿都由原 client 执行；精确请求尝试/
已处理序列证明没有重试或后续 POST submit。六轮全部 COMPLETE、会话仍为 OPEN、
revision 为 **7**，清理 DELETE 使用最新版本和新 CSRF。核对异常身份、固定脱敏、
cleanup 一次、故障连接先关闭再清理、全部连接各关闭一次。CLI 返回 1，健康 Worker
替身最后停止一次，停止时活动异常仍为原读取异常；后续场景不运行，不构造真实数据库。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_pre_submit_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_pre_submit_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_pre_submit_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

修复前主方法 **6 个子场景失败、0 errors、0 skips**，均为 cleanup 应调用一次而实际
零次；只记开发复现，不列最终 checks。修复后已实跑定向 **5 项通过**，全部包含在
全量 QA 中，不另累计；[受限目录联合验证](../research/HANDOFF.md#可复现的受限目录联合验证)
QA **178 项通过**（原 175 加新增 3），research pytest 与隔离 unittest 分别通过
**同一套 139 项**，不重复累计；metrics 内嵌算式自检、既有 Node 离线 **192 项**通过。
文档定稿后重跑上述验证、允许目录 Python AST/MJS 语法、Windows 空白与范围/编码/
残留审计；最终命令和结果见本轮结构化 checks，不继承历史通过数。

会话替身只设置 deleted，账号 DELETE 只撤销登录态，accounts/sessions 记录仍保留，
**不证明数据库物理删除或级联清除**。DELETE 响应断连时不补记未收到的删除回执或未
执行的确认；补偿不保证总成功，清理 CSRF 失败不会继续删除。普通 HTTP 错误、响应
字段解析、后续提交/评分/报告/导出、第二账号组合、未确认注册本段专项、进程终止
均未新增覆盖。

只改入口、测试、本说明与 `research/HANDOFF.md`；临时文件限允许目录并清理。未运行
真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、真实供应商或真人研究；
未用业务数据、真实凭据或付费服务，未启动额外 agent/长期服务，未提交、推送或发布。
专家测量结构、题库审核、研究许可、招募、盲评及供应商授权仍需人工证据。本小步
完成即交接，整体 **status=continue**。下一会话可先只读核对首次提交 POST 的资源归属、
请求可能已生效时的收尾与既有覆盖，再选一个受控场景复现后决定是否修复；该方向
尚非本步确认的新缺陷。不重复本步 GET 矩阵，不扩展通用清理框架。

## 历史离线小步（2026-11-27）：刷新恢复 GET 断连后的资源清理

本副本真实起点 HEAD **`8484b69`**，开始时工作树干净；下方 `cdeff8e` 等起点、通过数
及下一步均属历史副本。本步先受控复现：注册已收到 201、六轮作答完成，但刷新恢复
GET 断连时 `run_full_chain()` 尚未返回 tester，调用方拿不到本账号的清理句柄。
这是 **QA 脚本资源交还前的异常收尾缺口**，不是实际后端删除失败或数据库泄漏证据。

仅给新客户端 `refreshed.request("GET", session_path)` 加普通异常保护。固定记录
“刷新恢复会话请求异常”与“原始异常已隐藏”；仅本次注册回执为 201 时，用**原 client**
和已知 sessionId 调用既有 `cleanup_tester()` 一次。清理刷新 CSRF、读取最新 revision，
再删除会话/确认 404、删除账号/确认 401。伴随清理异常只另记固定脱敏失败，bare raise
保留原刷新异常对象。`keep_account=True` 不跳过交还前补偿；不重试恢复、不重复作答或
继续提交，不改成功路径、既有轮询/清理函数、main()/双账号清理和研究算法。

新增 **3 个 unittest 方法、18 个 subTest 子场景**，子场景不计为独立测试方法：

- request/getresponse/read 三阶段 ×两种 keep_account：6。
- 三阶段 ×会话/账号 DELETE 的 getresponse 伴随故障：6。
- CLI 三阶段 ×正常/账号 DELETE 响应伴随故障：6。

保留真实 `ApiClient` 请求实现及 JSON、Cookie、Origin、CSRF、独立非空幂等键、If-Match，
只替换 HTTP/数据库/Worker 外部边界；客户端构造/请求观察器仍调用原实现。核对恢复请求
确由独立 cookie 副本客户端发起，而准备和补偿由原 client 执行；精确请求尝试/已处理
序列保证无重试或后续提交。清理使用新 CSRF 与 revision **7**，会话仍为 OPEN、六个
turn 均 COMPLETE。检查原异常身份、固定脱敏、cleanup 一次、故障连接先关闭再清理和
所有连接各关闭一次。CLI 返回 1，健康 Worker 替身最后停止一次，后续场景不运行，
不构造真实数据库引擎。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_refresh_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_refresh_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_refresh_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

修复前主方法 **6 个子场景失败、0 errors、0 skips**，均为 cleanup 应调用一次而实际
零次；仅属开发复现，不列最终 checks。修复后已实跑定向 **5 项通过**，全部包含在
全量 QA 中，不另累计；[受限目录联合验证](../research/HANDOFF.md#可复现的受限目录联合验证)
QA **175 项通过**（原 172 加新增 3），research pytest 与隔离 unittest 分别通过
**同一套 139 项**，不重复累计；metrics 内嵌算式自检、既有 Node 离线 **192 项**均通过。
文档定稿后重新执行上述验证、允许目录 Python AST/MJS 语法、Windows 空白与范围/
编码/残留审计，最终命令和结果见本轮结构化 checks，不继承历史通过数。

会话替身只设置 deleted，账号 DELETE 只撤销登录态，accounts/sessions 记录仍保留，
**不证明数据库物理删除或级联清除**。DELETE 响应断连时替身已处理，但不补记未收到的
回执或未执行的 404/401 确认；补偿不保证总成功。清理 CSRF 在 try 外，失败不会继续
删除，其余步骤沿用既有 finally。普通 HTTP 错误、响应字段错误、后续提交/评分/报告、
第二账号组合、未确认注册的本段专项、KeyboardInterrupt/进程终止未新增覆盖。

只改本入口、测试、本说明与 `research/HANDOFF.md`；临时文件限允许目录并清理。未运行
真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、真实供应商或真人研究；
未用业务数据、真实凭据或付费服务，未启动额外 agent/长期服务，未提交、推送或发布。
专家审核、研究许可、招募、盲评及真实供应商授权仍需人工证据。完成本小步即交接，
整体 **status=continue**。下一会话先只读核对提交前读取会话 GET 的资源归属和既有覆盖，
再选一个受控场景复现后决定是否修复；该方向尚非确认的新缺陷，不重复本步刷新矩阵，
不扩展通用清理框架。

## 历史离线小步（2026-11-27）：turn 轮询 GET 断连后的资源清理

本副本起点 HEAD **`cdeff8e`**，开始时工作树干净；下方 `7b6de26` 等起点、通过数及
下一步均属历史副本。先只读核对并受控复现：本次注册已收到 201，sessionId 已知，
作答 POST 已受理，但 turn 轮询 GET 异常时 `run_full_chain()` 尚未返回 tester，
调用方没有本账号的清理句柄。这是 **QA 脚本异常收尾缺口**，不是实际后端删除失败
或数据库泄漏证据。

只在 `_poll_turn()` 的 `GET /sessions/{id}/turns/{turnId}` 请求周围增加普通异常保护。
固定脱敏记录“作答轮询请求异常”；仅本次注册回执为 201 时，用当前 client 和已知
sessionId 调用既有 `cleanup_tester()` 一次。它刷新 CSRF、读取最新 revision 后删除
会话及账号。伴随清理异常只另记固定脱敏失败，bare raise 保留原轮询异常对象；
`keep_account=True` 不让交还前资源跳过清理。不重试已受理的作答或故障轮询，不改成功
路径、`poll_until()`、既有 GET/POST 保护、main()/双账号清理或研究算法，不扩展清理框架。

新增 **3 个 unittest 方法、42 个 subTest 子场景**，不把子场景当独立测试方法：

- 首轮/末轮 ×request/getresponse/read ×首次/先等待一次后轮询 ×两种 keep_account：24。
- 首轮/末轮 ×三阶段 ×会话/账号 DELETE 的 getresponse 伴随故障（先等待一次）：12。
- CLI 首轮 ×三阶段 ×正常/账号 DELETE 响应伴随故障（先等待一次）：6。

保留真实 `ApiClient` 序列化、Cookie、Origin、CSRF、独立非空幂等键及清理 If-Match，
只替换外部 HTTP/数据库/Worker 边界。真实 `poll_until()` 使用虚拟时钟；先返回一次
契约内 `ROLE_PENDING` 的场景精确等待 1 次 1 秒，无真实等待。各阶段故障前作答都已
受理，turn/幂等键数为 `completed + 1`、revision 为 `completed + 2`，会话清理 DELETE
必须使用该最新 revision。核对精确尝试/已处理序列、原异常身份、cleanup 一次、故障
连接先关闭再清理、所有连接各关闭一次、输出脱敏及不继续作答/提交。CLI 返回 1，
健康 Worker 替身最后停止一次，后续场景不执行，不构造真实数据库引擎。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_turn_poll_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_turn_poll_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_turn_poll_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

修复前主方法 **24 个子场景失败、0 errors、0 skips**，均为 cleanup 应调用一次而实际
零次。开发中核对枚举后，将测试非终态由非契约值 `PENDING` 校正为 `ROLE_PENDING`，
再重跑验证；上述开发过程不列终态 checks。源码定稿后上述定向 **5 项通过**；
[受限目录联合验证](../research/HANDOFF.md#可复现的受限目录联合验证)全量 QA
**172 项通过**（原 169 加新增 3）；research pytest 与隔离 unittest 分别通过
**同一套 139 项**，不重复累计；metrics 内嵌算式自检通过；既有 Node 离线 **192 项通过**。
文档定稿后重跑以上验证、Python AST/MJS 语法及 Windows 空白/范围/编码/残留审计，
最终命令和结果见本轮结构化 checks，不继承历史通过数。

会话替身仅设置 deleted，账号 DELETE 仅撤销登录态，accounts/sessions 记录仍保留，
**不证明数据库物理删除或级联清除**。DELETE 响应断连时替身已处理，但不补记未收到的
删除回执或未执行的确认。补偿不保证总成功；清理 CSRF 失败不会继续删除，其余清理
仍沿用既有 finally。普通 HTTP 错误、回调响应字段解析、轮询超时及 FAILED/DISCARDED
后续行为不变；未新增第二账号本段故障与 A 清理、未确认注册、本段后续流程、进程终止
等专项组合。

只改本入口、测试、本说明与 `research/HANDOFF.md`，临时文件限于允许目录并清理。
未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、真实供应商或
真人研究；未用业务数据、真实凭据或付费服务，未启动额外 agent/长期服务，未提交、
推送或发布。专家审核、研究许可、招募、盲评及真实供应商授权仍需人工证据。完成本
小步即交接，整体 **status=continue**。下一会话先只读核对刷新恢复会话 GET 的资源归属
与既有覆盖，再选一个受控场景复现后决定是否修复；该方向尚非确认的新缺陷，不重复
本步轮询矩阵或扩展通用清理框架。

## 历史离线小步（2026-11-27）：作答 POST 断连后的资源清理

本副本起点 HEAD **`7b6de26`**，开始时工作树干净；下方 `c01a13c` 等起点、通过数及
下一步均属历史副本。按交接先只读核对：注册已收到 201、sessionId 已知，但作答 POST
异常时 `run_full_chain()` 尚未返回 tester，调用方没有本账号的清理句柄。受控复现确认
该 **QA 脚本异常收尾缺口**；不是实际后端删除失败或数据库泄漏证据。

只给六轮循环中同一处 `POST /sessions/{id}/turns` 请求加普通异常保护，不包裹响应解析、
轮询或后续流程。固定脱敏记录“作答请求异常”；仅本次注册回执为 201 时，以当前 client
及已知 sessionId 调用既有 `cleanup_tester()` 一次。它刷新 CSRF、读取最新 revision 后
删除会话及账号。清理异常仅另记固定失败，bare raise 保留原异常对象；不重试可能已生效
的作答。`keep_account=True` 不让交还前的资源跳过清理。成功路径、既有 GET 保护、CLI
与双账号清理不改，不扩展通用清理框架。

新增 **3 个测试方法、30 个 subTest 子场景**，不重复六轮 GET 矩阵，不把子场景计为方法：

- 首轮/末轮 POST ×request/getresponse/read 三阶段 ×两种 keep_account：12。
- 首轮/末轮 POST ×三阶段 ×会话/账号 DELETE 的 getresponse 伴随故障：12。
- CLI 首轮 POST ×三阶段 ×正常/账号 DELETE 响应伴随故障：6。

保留真实 `ApiClient` JSON、Cookie、Origin、CSRF、独立非空幂等键及 If-Match，只替换
HTTPConnection/数据库/Worker 边界。核对精确尝试/已处理请求序列、载荷、原异常身份、
不重试/不继续轮询或提交、连接各关闭一次且先关闭故障连接再清理。request 故障发生在
替身处理前，turn 数为 completed、revision 为 `1 + completed`；getresponse/read 故障
发生在处理后，分别为 `completed + 1` 和 `2 + completed`，清理 DELETE 用更新后的
revision，而非作答前旧值。CLI 返回 1，健康 Worker 替身最后停止一次，后续场景不执行，
原始异常/连接秘密不输出，不构造真实数据库引擎。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_answer_post_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_answer_post_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_answer_post_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

修复前主方法 **12 个子场景失败、0 errors**，cleanup 实际零调用。修复后有 6 个测试
断言错误地把 DELETE 响应断连当成删除未处理，已修正断言而非修改正确实现；开发过程
不列终态 checks。定稿验证：上述定向 **5 项通过**；[受限目录联合验证](../research/HANDOFF.md#可复现的受限目录联合验证)
全量 QA **169 项通过**（原 166 加新增 3）；research pytest 与隔离 unittest 分别通过
**同一套 139 项**，不重复累计；metrics 内嵌算式自检通过；既有 Node 离线 **192 项通过**。
研究算法未改。文档定稿后重跑上述验证、Python AST/MJS 语法、Windows 空白、范围、编码
与残留审计，最终命令及结果见本轮结构化 checks。

会话 DELETE 替身只是设置 deleted，账号 DELETE 只是撤销登录态，accounts/sessions
记录仍保留，**不证明数据库物理删除或级联清除**。DELETE 响应断连时替身已处理删除，
但脚本不把未收到的回执或未执行的确认记为成功；补偿不保证总能成功。清理 CSRF 失败
不会继续删除；其余清理步骤仍沿用既有 finally。普通 HTTP 错误、响应字段错误、轮询及
后续流程、第二账号本段故障与 A 清理的组合、KeyboardInterrupt/进程终止未新增专项覆盖。

只改本入口、测试、本说明和 `research/HANDOFF.md`；临时文件限于允许目录并清理。未运行
真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、真实供应商或真人研究；
未使用业务数据、真实凭据或付费服务，未启动额外 agent/长期服务，未提交、推送或发布。
专家审核、研究许可、招募、盲评与真实供应商授权仍需人工证据。完成本小步即交接，整体
**status=continue**。下一会话先只读核对 turn 轮询 GET 的传输异常与既有覆盖，再选择一个
受控场景复现；该方向尚非确认的新缺陷，不重复本步 POST 矩阵或扩展清理框架。

## 历史离线小步（2026-11-27）：作答前读取会话断连后的资源清理

本副本起点 HEAD **`c01a13c`**，开始时工作树干净；下方 `65fef1a` 等 HEAD、通过数及
下一步均属历史副本。按最新交接先核对已取得 sessionId 后的首次读取：账号和会话已创建，
但 `run_full_chain()` 尚未返回 tester，读取断连时调用方没有资源句柄可清理。以真实
`ApiClient` 加 HTTPConnection 替身确认此 **QA 脚本异常收尾缺口**；不是实际后端删除失败。

仅为六轮循环中同一处作答前 `GET /sessions/{id}` 请求加普通异常保护；不包裹响应字段
解析、作答 POST、轮询、报告或重新登录。记录固定脱敏失败后，仅注册回执为 201 时，
用当前 client 与已知 sessionId 调用既有 `cleanup_tester()` 一次：刷新 CSRF、读取清理
revision、删除会话并确认 404、删除账号并确认 401。伴随清理异常只另记固定失败，bare
raise 保留原始异常对象；不重试训练读取或继续作答。`keep_account=True` 不让尚未交还
调用方的资源跳过此次清理。成功流程及既有 main()/双账号清理不改，不新增通用清理框架。

新增 **3 个测试方法、78 个 subTest 子场景**，子场景不计为独立 unittest 方法：

- 六次作答前读取 ×request/getresponse/read 三阶段 ×两种 keep_account：36。
- 首/末次读取 ×三阶段 ×六个清理步骤的 getresponse 伴随故障：36。
- CLI 首次读取 ×三阶段 ×正常/账号 DELETE 响应伴随故障：6。

保留真实 JSON、Cookie、Origin、CSRF、独立非空幂等键及清理时的 If-Match；核对精确
尝试/已发送序列、不追加作答与后续场景、cleanup 一次、原异常身份、输出脱敏、连接各
关闭一次及先关故障连接再补偿。CLI 返回 1，健康 Worker 替身最后停止一次，不建数据库
引擎。清理六步骤响应任一断连时，不把未确认的删除/404/401 记为成功。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_answer_session_read_transport_errors_cleanup_owned_resources test_e2e_joint_harness.HarnessTests.test_answer_session_read_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_answer_session_read_error_cleans_resources_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

修复前首个新增方法在各子场景的 `cleanup_tester` 一次调用断言失败（实际零调用）；这是
开发复现，不列终态 checks。定稿后上述定向 **5 项通过**（含新增 3 项），[受限目录联合
验证](../research/HANDOFF.md#可复现的受限目录联合验证)中全量 QA **166 项通过**；
research pytest 与隔离 unittest 各通过**同一套 139 项**，不重复累计；metrics 内嵌算式
自检通过。本步未修改研究算法。文档定稿后重跑以上验证、既有 Node 离线套件、语法和
Windows 空白/范围/编码/残留审计；终态命令及结果见本轮结构化 checks，不继承旧通过数。

会话替身只是设置 deleted 标记，账号 DELETE 只是撤销登录态，accounts/sessions 记录仍
保留，**不证明数据库物理删除或级联清除**。清理 CSRF 失败不会继续删除；清理 revision
读取或会话删除/确认失败后仍按既有 finally 尝试账号删除；DELETE 响应断连不证明服务端
未执行，也不保证补偿总能成功。普通 HTTP 错误、响应结构错误、作答 POST/轮询及其后
流程异常、第二账号本段故障与 A 清理的组合、KeyboardInterrupt/进程终止未新增专项实测。

只修改本入口、测试、本说明与 `research/HANDOFF.md`；临时文件限于允许目录并清理。
未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、真实供应商或真人
研究；未用业务数据、真实凭据或付费服务，未启动额外 agent/长期服务，未提交或发布。
专家审定、研究许可、招募、盲评和真实供应商授权仍需人工证据。完成本小步即交接，整体
**status=continue**；下一会话先核对作答 POST 的传输故障与资源归属，受控复现后再决定
是否修复，不假定该方向已确认新缺陷，不重复本步读取矩阵。

## 历史离线小步（2026-11-27）：创建会话请求断连后的账号补偿

本副本起点 HEAD **`65fef1a`**，开始时工作树干净；下方 `85927a7` 等 HEAD 与旧通过数
均属历史副本。按最新交接只读核对资源归属后，先以真实 `ApiClient` 和离线 HTTP 替身复现：
注册已收到 201，`POST /api/v1/sessions` 断连时，tester 尚未返回，原脚本未尝试清理本次账号。
这是 **QA 脚本异常收尾缺口**，不是实际后端删除失败或产品数据泄漏证据。

只将该次会话创建请求移入既有注册后准备段的普通异常保护，不重构训练或清理框架。异常时
记固定脱敏失败，只有注册回执为 201 才沿用同一 Cookie 刷新 CSRF、DELETE /me、GET /me
检查 401；伴随清理异常另记固定失败，bare raise 保留原始异常。未取得可用 sessionId 时不
假造 tester 或调用 `cleanup_tester()`；不重试会话创建、不进入训练，`keep_account=True`
也不跳过此次补偿。成功路径、取得 sessionId 后的流程与既有 main()/隔离清理不变。

新增 **3 个测试方法、21 个 subTest 子场景**：创建请求 request/getresponse/read 三阶段
×两种 keep_account 共 6；三阶段 ×清理 CSRF、DELETE、确认 GET 的 getresponse 伴随
故障共 9；CLI 首个账号三阶段 ×正常/DELETE 响应故障清理共 6。复用既有 helper，保留
真实 JSON、Cookie、Origin、CSRF 和独立非空幂等键，核对创建载荷、无 If-Match、精确
尝试/发送序列、原异常对象身份、输出脱敏、连接各关闭一次及先关闭故障连接后再补偿。
CLI 返回 1、健康 Worker 替身最后停止一次，不继续后续场景或成功汇总，不构造数据库引擎。

特别区分：request 阶段在替身处理前失败，没有创建会话；getresponse/read 阶段替身已创建
一个 OPEN、revision=1、无训练轮次的会话，但客户端未得到回执。账号 DELETE 替身只撤销
登录态，accounts 和 sessions 记录仍保留，**不能称为会话/账号数据库物理删除或级联删除验证**。
清理 CSRF 也断连时无法继续删除；DELETE 回执断连不证明服务端未执行，也不保证补偿成功。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_pre_session_transport_errors_cleanup_registered_account test_e2e_joint_harness.HarnessTests.test_session_creation_transport_errors_cleanup_registered_account test_e2e_joint_harness.HarnessTests.test_pre_session_error_survives_account_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_first_pre_session_error_cleans_account_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_session_creation_error_survives_account_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_session_creation_error_cleans_account_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_pre_session_error_does_not_delete_unconfirmed_registration
```

修复前运行首个新增方法，**1 个方法产生 6 条 subTest 失败、0 errors**，均缺少三步账号
补偿；仅为开发复现，不列终态 checks。源码定稿后上述定向 **8 项通过**（含新增 3 项），
[受限目录联合验证](../research/HANDOFF.md#可复现的受限目录联合验证)中全量 QA
**163 项通过**；research pytest 与隔离 unittest 分别通过**同一套 139 项**，不重复累计；
metrics 内嵌自检通过。既有 Node 离线 **192 项通过**，Python AST 11 文件、MJS 语法
7 文件通过。本步未改研究算法。文档定稿后重跑上述验证及 Windows 空白/范围/编码/残留
审计，终态命令及结果以本轮结构化 checks 为准，不继承历史数字。

仅修改本入口、对应测试、本说明与 `research/HANDOFF.md`，临时文件限制在允许目录并清理。
没有对注册请求自身断连、响应缺 sessionId 等结构错误、已取得 sessionId 后至 tester 返回前
的异常、重新登录交接、KeyboardInterrupt 或进程终止增加专项实测；也未新增第二账号本段
故障与已保留 A 清理的组合验证。不宣称已覆盖完整资源生命周期。

未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、真实供应商或真人
研究；未使用业务数据、真实凭据或付费服务，未启动额外 agent/长期服务，未提交、推送或
发布。专家审核、研究许可、招募、盲评与真实供应商授权仍需人工证据。本小步完成即交接，
整体 **status=continue**。下一会话可核对已取得 sessionId 后的首个会话读取请求异常及现有
覆盖，先受控复现再决定修复；该方向本步未实测，尚非已确认的新缺陷。

## 历史离线小步（2026-11-26）：注册成功后的会话创建前异常清理

本副本起点 HEAD **`85927a7`**，开始时工作树干净；下方其他 HEAD 与通过数均属历史副本。
按计划书的异常恢复验收要求及最新交接，核对 `run_full_chain()` 的资源归属：注册回执已为
201，但还未发起创建训练会话时，准备请求断连会直接退出，调用方拿不到 tester，也无法清理
该账号。以真实 `ApiClient` 和离线 HTTP 替身确认这个 **QA 脚本收尾缺口**，不是实际后端
删除失败、产品数据泄漏或真人研究证据。

仅为注册后、创建会话前的准备段增加普通异常保护，覆盖刷新 CSRF、两项同意、GET /me、
任务目录与详情六处请求。异常时记录固定脱敏失败；只有本次注册回执明确为 201，才用同一
登录 Cookie 刷新清理 CSRF、DELETE /me 并检查 401。清理也失败则另记固定失败，不覆盖
原始准备异常；不重试准备请求，不创建会话或继续训练。无 sessionId 时不调用
`cleanup_tester()`，成功路径及既有会话清理不变；`keep_account=True` 只在正常返回后转移
资源归属，不能让本段异常跳过清理。未确认注册成功时不删除账号。

新增 **4 个测试方法、68 个子场景**：六处请求 ×三个传输阶段 ×两种 keep_account 共 36；
首/末准备请求 ×三个阶段 ×清理 CSRF、DELETE、确认 GET 的 getresponse 伴随断连共 18；
首个测试者的 CLI 入口组合共 12；注册返回 409/500 后准备异常但不删除共 2。
保留真实 JSON、Cookie、Origin、CSRF、幂等键处理，核对精确请求前缀、当前刷新 token、
独立非空幂等键、无 If-Match、连接各关闭一次、失败连接先关闭和原异常对象身份。
CLI 在清理后停止一次健康 Worker 替身、返回 1，不进入其他场景或成功汇总；输出不包含
合成连接凭据、异常文本或 traceback。不构造真实数据库引擎。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_pre_session_transport_errors_cleanup_registered_account test_e2e_joint_harness.HarnessTests.test_pre_session_error_survives_account_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_first_pre_session_error_cleans_account_before_stopping_worker test_e2e_joint_harness.HarnessTests.test_pre_session_error_does_not_delete_unconfirmed_registration test_e2e_joint_harness.HarnessTests.test_full_chain_open_registration_and_rotated_csrf test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

修改实现前首个新增方法产生 **36 条 subTest 失败、0 errors**，都缺少三步账号清理。
修复后曾纠正新测试的跨 subTest 内存状态未重置、遗漏固定失败 check 事件的两处断言假设；
这些开发失败不记入终态 checks，也不是新产品故障。上述定向 **6 项通过**（含新增 4 项），
[受限目录联合验证](../research/HANDOFF.md#可复现的受限目录联合验证)的全量 QA 为
**160 项通过**，research pytest 与隔离 unittest 分别通过**同一套 139 项**，不重复累计；
metrics 四类内嵌算式自检通过。既有 Node 离线 **192 项通过**，Python AST 11 文件、
MJS 语法 7 文件通过。文档定稿后重跑上述验证与空白/范围/编码/残留审计，最终命令和结果
以结构化 checks 为准；本步未改研究算法。

仅修改本入口、对应测试、本说明与 `research/HANDOFF.md`。清理 CSRF 也失败时不会继续
DELETE；DELETE 响应断连也不等于删除未执行。只证明受控请求与替身登录态，不证明物理
删除。注册请求自身断连、创建会话请求及其后、重新登录交接、KeyboardInterrupt 与进程
终止不在本步覆盖内；第二个测试者本段故障与 A 补偿清理的组合也未在本步新增专项实测。
未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、真实
供应商或真人研究；未使用业务数据、密钥或付费服务，未启动额外 agent/长期服务，未暂存、
提交、推送或发布。本小步完成即交接，整体保持 `status=continue`。下一会话可先核对
创建训练会话的请求失败与成功回执之后、tester 返回之前的资源归属；先复现再修复，不把
这一候选方向当作本次确认的新缺陷。专家审核、研究许可、招募、盲评和真实供应商授权仍需
人工证据，不以离线回归替代。

## 历史离线小步（2026-11-26）：第二个账号准备失败后清理已保留账号

本副本起点 HEAD `b815969`，开始时工作树干净。先以真实 `ApiClient` 和离线 HTTP
替身复现：A 已完成全链路并保留，B 在注册前首个 CSRF 请求的 request/getresponse/read
任一阶段断连，原 `main()` 均只停止健康 Worker 替身，跳过 A 的六步会话/账号清理请求。
这是 **QA 联合脚本的异常收尾缺口**，不是实际后端删除失败或产品数据泄漏证据。

仅包围第二次 `run_full_chain(..., keep_account=True)` 捕获普通异常，记录固定脱敏失败，
尝试一次既有 `cleanup_tester(tester_a)`，然后重抛 B 的原始准备异常。A 清理也失败时单独
记录，不覆盖 B 异常、不重试；健康 Worker 仍在原 finally 中停止。正常路径仍由
`run_isolation()` 清理双账号，不增加成功路径重复清理，不继续后续场景或成功汇总。

新增 **2 个测试方法、12 个子场景**：B 首个 CSRF 的三个传输阶段断连后正常清理 A 共
3 场景；三个阶段分别伴随 A 的 CSRF、会话 DELETE、账号 DELETE 响应 getresponse
断连共 9 场景。A 先通过真实离线全链路准备；CLI 第一次准备返回该账号，第二次调用
真实全链路入口并在底层连接注入故障。保留 JSON、Cookie、Origin、CSRF、幂等键与
If-Match 的真实处理，核对精确请求序列、当前 CSRF、独立非空幂等键、每条连接关闭一次、
失败连接先关闭、Worker 最后停止一次、CLI 返回 1、后续操作未调用及凭据/traceback 脱敏。
在 Worker 的 finally 收尾替身内检查活动异常身份，确认伴随清理失败未覆盖 B 原始异常。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_cli_second_preparation_transport_errors_cleanup_retained_tester test_e2e_joint_harness.HarnessTests.test_cli_second_preparation_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_full_chain_uses_selected_database_with_controlled_workers
```

实现修改前仅运行首个新增方法：**1 个方法、3 条 subTest 失败记录、0 errors**，三阶段均
缺少全部 A 清理请求；仅记开发复现，不列终态 checks。最小修复后上述定向 **3 项通过**，
其中新增 2 项含 12 子场景；沿用
[受限目录联合验证](../research/HANDOFF.md#可复现的受限目录联合验证)，全量 QA Python
**156 项通过**（原 154 加新增 2），研究 pytest 与隔离 unittest 分别通过**同一套 139 项**，
不重复累计；metrics 四类内嵌自检通过。既有 Node 离线 **192 项通过**，未改其实现或
研究算法。文档定稿后重跑定向、联合包装、Node、语法及空白/范围/编码/残留审计；
终态命令与结果见本轮结构化 checks，下方数字为历史记录。

仅改本入口、对应离线测试、本说明与 `research/HANDOFF.md`；临时沙箱限于允许目录
并清理，不构造真实数据库引擎或启动服务。A 的 CSRF 响应也断连时既有清理入口无法继续，
本步只验证失败被记录且不覆盖主异常，不宣称保证删除成功。替身的 deleted 标志和登录
失效不等于物理删除；B 本轮在注册前失败，**不覆盖已注册但尚未返回的 B 资源**，也不覆盖
A 自身准备失败、KeyboardInterrupt 或进程终止的完整生命周期。

未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、真实
供应商或真人研究；未使用业务数据、密钥或付费服务，未启动额外 agent/长期服务，未暂存、
提交、推送或发布。本小步完成，泳道仍为 `status=continue`。下一会话可核对
`run_full_chain()` 在注册完成但尚未返回 tester 时的资源归属与现有回归，先选一个受控
场景复现；该方向**尚未复现，不是本次确认的新缺陷**，不重复本步准备阶段补偿清理矩阵。

## 历史离线小步（2026-11-26）：隔离观察断连后仍清理双账号

本副本起点 HEAD `cfdffad`，开始时工作树干净。按交接先核对源码与现有测试，再以
真实 `ApiClient` 和离线 HTTP 替身复现：首个隔离观察请求在 request/getresponse/read
任一阶段断连，原实现都直接退出，未刷新清理 CSRF、未删除两个合成账号。
这是 **QA 联合脚本的异常收尾缺口**，不是实际后端删除失败、泄漏或真人研究证据。

`run_isolation()` 仅为观察阶段增加普通异常捕获及固定脱敏失败记录，随后仍逐账号清理；
结束时优先重抛原始观察异常对象。清理也失败则分别记录，不覆盖观察异常；没有观察异常时
仍沿用原有首个清理异常优先规则。正常观察、202/401 判断、当前 CSRF 和独立幂等键不变；
不重试、不执行剩余观察、不将未完成的检查记为成功，不扩展到进程中断或通用清理框架。

新增 **3 个测试方法、63 个子场景**：全部 11 个观察请求分别在三个传输阶段断连共 33 场景；
首/末观察请求与 A、B 或双方 DELETE 响应断连组合共 18 场景；CLI 首/末观察与正常清理或
双方清理失败组合共 12 场景。保留真实 JSON/header/Cookie 序列化，校验请求精确前缀、
两账号各清理一次、刷新 CSRF、独立非空幂等键、Origin、失败连接先关闭、所有连接各关闭
一次、原始观察异常身份及固定脱敏失败记录。CLI 在清理后停止健康 Worker 替身、返回 1，
不进入后续场景或成功汇总；异常、连接凭据与 traceback 不回显。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_isolation_observation_transport_errors_still_cleanup_both_accounts test_e2e_joint_harness.HarnessTests.test_isolation_observation_error_survives_cleanup_transport_errors test_e2e_joint_harness.HarnessTests.test_cli_isolation_observation_errors_fail_only_after_cleanup
```

实现修改前仅运行首观察专项：**1 个方法、3 条 subTest 失败记录**，三个阶段的 CSRF
均未刷新，表明清理尚未进入；这是开发复现，不列入终态 checks。扩展覆盖并最小修复后，
上面定向 **3 项通过，含 63 个子场景**。沿用
[受限目录联合验证](../research/HANDOFF.md#可复现的受限目录联合验证)，全量 QA Python
**154 项通过**，新增 3 项包含其中；研究 pytest 与隔离 unittest 分别通过**同一套 139 项**，
不重复累计；四类内嵌算式自检通过。研究算法未改动。文档定稿后重跑定向、联合包装、既有
Node 离线套件、语法与 Windows 兼容空白/范围/UTF-8/EOF/临时残留检查，实际终态命令和
结果以本轮结构化 checks 为准，不继承下方历史数字。

只修改 `e2e_joint_acceptance.py`、对应测试、本说明与 `research/HANDOFF.md`。
临时沙箱仅位于允许目录并清理；HTTP、数据库与 Worker 均为受控替身，不构造数据库引擎。
替身账号登录失效不等于账号/会话物理清理，离线通过不等于全栈验收。未运行真实 API、
Worker、PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、真实供应商或真人研究；
未用业务数据/密钥、付费服务、额外 agent 或长期服务，未暂存、提交、推送或发布。

本小步完成，泳道整体仍为 `status=continue`。下一会话可核对 `main()` 在两个账号准备
完成、进入 `run_isolation()` **之前**的异常收尾与现有覆盖，例如第二个训练准备入口失败时
第一个账号的生命周期；先选受控场景复现，**尚未确认为新缺陷**。不重复本步观察传输矩阵、
末尾清理优先级或 CLI 组合，不将本步扩大为全部账号创建/中断生命周期已覆盖。

## 历史离线小步（2026-11-26）：双账号清理异常互不跳过

本副本起点 HEAD `177effb`，开始时工作树干净。以真实 `ApiClient` 和离线 HTTP 替身
确认 **QA 联合入口清理缺口**：`run_isolation()` 末尾 A 的账号 DELETE 断连会直接退出，
跳过 B 的清理。这不是实际后端删除失败或产品数据泄漏证据。

仅把末尾循环改为逐账号捕获普通异常：为失败账号记录固定脱敏的失败检查，继续尝试另一个
账号，循环结束后重抛首个异常对象；两个账号均失败也不让后一个覆盖首个。不重试，不把
异常步骤标成成功，不改变正常的 202/401 判断；不改变循环之前的隔离检查或产品实现。

新增 **5 个测试方法、45 个子场景**：CSRF 刷新、账号 DELETE、GET `/me` 确认三个位置，
各注入 `request` / `getresponse` / `read` 故障；单账号两种方向共 18 场景、双账号同时失败
9 场景、CLI 18 场景。请求阶段在替身处理前失败，其余在处理后失败，严格区分登录失效
与未执行删除。保留真实 JSON/header/Cookie 序列化，核对每个账号当前 CSRF、独立非空
幂等键、Origin、连接各关闭一次、无数据库引擎构造与原异常身份；失败连接先关闭再进入
B 的清理。CLI 用预先经真实离线全链路构造的两个合成账号，训练准备入口返回该账号对，
核对非零退出、秘密不回显、健康 Worker 替身最后停止且不进入后续场景/成功汇总。

修改实现前，定向 DELETE 回归 **1 个方法产生 6 条 subTest 失败记录**：A 的三个阶段均
跳过 B；B 的三个阶段还验证新增的显式失败记录契约。开发中纠正了测试自身对 Worker
参数/跨子场景调用计数及无 DELETE 场景的假设，不作为产品失败。最终定向 **5 项通过，
含 45 个子场景**；内存“吞异常”和“后错覆盖首错”变体分别被 6、9 个子场景拒绝，未写回源码。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_isolation_cleanup_csrf_transport_errors_still_attempt_other_account test_e2e_joint_harness.HarnessTests.test_isolation_cleanup_delete_transport_errors_still_attempt_other_account test_e2e_joint_harness.HarnessTests.test_isolation_cleanup_confirmation_transport_errors_still_attempt_other_account test_e2e_joint_harness.HarnessTests.test_isolation_cleanup_two_failures_preserve_first_exception test_e2e_joint_harness.HarnessTests.test_cli_isolation_cleanup_transport_errors_fail_without_leaking_secrets
```

沿用 [research/HANDOFF.md](../research/HANDOFF.md#可复现的受限目录联合验证) 包装，
全量 QA Python **151 项通过**，包含新增 5 项；研究 pytest 与隔离 unittest 分别通过
**同一套 139 项**，不重复累计；四类内嵌算式自检通过。文档定稿后重跑定向、上述包装、
既有 Node 离线套件、语法及 Windows 兼容空白/修改范围/UTF-8/EOF/临时残留检查；
终态命令及结果见本轮结构化 checks，不继承历史 Node 通过数。

只修改 `e2e_joint_acceptance.py`、对应测试、本说明与 `research/HANDOFF.md`。
临时测试文件仅在允许目录并清理；未修改研究算法、架构、BYOK 或其他泳道，未连接真实
API/Worker/PostgreSQL、Chrome/Tauri、原生保存、系统凭据、真实供应商或真人研究，
未使用业务数据/密钥，未启动额外 agent/长期服务，未暂存、提交、推送或发布。

本步保证**已经进入末尾清理循环**时账号之间的异常隔离，不宣称更早观察请求异常、账号
物理删除或全栈清理已获验证。下一会话可核对 `run_isolation()` 循环之前的观察请求断连
与现有清理覆盖，先受控复现；尚无该方向新实测，不记为已确认缺陷。不重复本步末尾清理
传输组合或既有数据库/Worker、编码和 CDP 回归。泳道整体仍为 `status=continue`。

## 历史离线小步（2026-11-26）：会话清理断连后仍清理账号

本副本起点 HEAD `30bc988`，开始时工作树干净。核对联合入口与全部现有离线测试后，
只为 `cleanup_tester()` 补专项回归：**现有 `finally` 实现正确，未发现新缺陷，不修改
`e2e_joint_acceptance.py`、产品代码、研究算法、架构或 BYOK。**

`test_e2e_joint_harness.py` 新增 **3 个测试方法、9 个子场景**：在读取会话 revision、
DELETE 会话、GET 确认会话隐藏三个位置，分别注入 `request` / `getresponse` / `read`
的同一个 `ConnectionResetError` 对象。保留真实 `ApiClient` 的序列化、Cookie 和请求头；
HTTP/数据库/Worker 为受控替身，不连接任何真实服务。

回归要求失败连接先关闭，再恰好执行一次账号 DELETE 和一次 `/me` 验证，原异常仍按
对象身份传播；不得重试或继续会话清理后续步骤。每条连接只关闭一次，使用本次刷新而非
旧 CSRF；会话 DELETE 带当前 revision，两项 DELETE 使用不同的非空幂等键。`request`
故障在替身处理前抛出，另两个阶段在处理后抛出，分别核对会话删除标记，不把账号会话
失效或清理断言通过冒充会话删除成功；检查结果不补报未执行步骤成功，也不创建数据库
引擎或 Worker。

新增定向 **3 项通过（含 9 个子场景）**。开发阶段另以内存 AST 构造“移除 finally”及
“吞掉传输异常”两个倒退版本，各被 9 个子场景拒绝；没有写回实现源码，也不是实际产品
测试失败。沿用 [research/HANDOFF.md](../research/HANDOFF.md#可复现的受限目录联合验证)
包装，全量 QA Python **146 项通过**，新增 3 项已包含其中；研究 pytest 与隔离 unittest
分别通过**同一套 139 项**，不重复累计；四类内嵌算式自检通过。

```bash
PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=qa python -B -X utf8 -m unittest -v test_e2e_joint_harness.HarnessTests.test_cleanup_revision_transport_errors_still_delete_account test_e2e_joint_harness.HarnessTests.test_cleanup_session_delete_transport_errors_still_delete_account test_e2e_joint_harness.HarnessTests.test_cleanup_hidden_check_transport_errors_still_delete_account
```

文档定稿后重跑定向、受限目录联合验证、既有 Node 离线套件、语法、Windows 兼容空白、
修改范围、UTF-8/EOF、暂存/未跟踪文件与临时残留审计；终态命令和结果见本次结构化
checks。只修改上述测试、本说明与 research 交接，临时文件仅在 qa/research 内并清理。
未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、真实
供应商或真人研究；未读取业务数据或密钥，未启动额外 agent/长期服务，未暂存、提交、
推送或发布。离线替身通过不是实际后端账号删除或全栈验收证据。

下一会话可核对 `run_isolation()` 末尾两个账号清理的错误退出及现有测试，再选一个受控
离线小步；**尚未确认新的具体缺陷**，先复现再决定只补测试或最小修复。不重复本步会话
清理断连、已有数据库/Worker 收尾、编码、重复键或 CDP 时序回归，不扩成通用审计。
下方 HEAD、通过数和“本轮”均属各自历史记录；泳道整体仍为 `status=continue`。

## 历史离线小步（2026-11-26）：API 非 base64 文本无损 UTF-8 编码

本副本起点 HEAD `3e0b653`，开始时工作树干净。本步以合成响应和受控 CDP 确认并修复
**QA 观察器编码漏检**：非 base64 响应字符串内实际存在的孤立 UTF-16 代理项会被
`Buffer.from(..., 'utf8')` 替换成 U+FFFD，原有入口仍能成功解析被改变的键或值。
外层 CDP 消息的 JSON 往返不消除该边界；没有真实 Chrome 异常或产品泄漏证据。

`browser_e2e_downloads.mjs` 仅在非 base64 分支增加 UTF-8 字节往返与原字符串相等的
断言，再进入既有严格解析器。固定错误不回显响应体；base64、严格 UTF-8 字节解析、
顶层对象、重复键及响应/触发动作生命周期逻辑保持不变。不修改产品 API、架构或 BYOK。

新增 **14 项**回归：8 项拒绝值/键中的孤立高低代理项、连续同类、反序及合法代理对旁
的孤立项；6 项正例保留正常非 BMP 与边界代理对、原有 U+FFFD、合法 JSON 孤立代理项
转义、正常代理对转义、字面反斜杠序列及不同 Unicode 拼写。原文中的 ASCII JSON
转义与实际孤立代理项不同，本步不禁止 `JSON.parse()` 生成含孤立代理项的字符串。
负例还核对重复完成事件仅读取一次、固定消息、退订和输入不变；正例保留触发返回值。

修改前定向实测 **8 failed、6 passed**，8 项均为未发生预期拒绝，只记开发复现；修复后
定向 **14 项通过**，完整 Node 离线套件实测 **192 项通过**，新增 14 项包含其中，不另累计。

```bash
node --unhandled-rejections=strict --test --test-name-pattern='离线 API 文本无损编码' qa/browser_e2e_downloads.test.mjs
node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs
```

沿用 [research/HANDOFF.md](../research/HANDOFF.md#可复现的受限目录联合验证) 包装，
本轮实测 QA Python **143 项通过**，研究 pytest 与隔离 unittest 分别通过**同一套 139 项**，
不重复累计；四类内嵌算式自检通过。未改研究算法、Python 测试或产品代码。文档定稿后
重跑终态回归、语法、Windows 兼容空白、修改范围、UTF-8/EOF 与临时残留检查；最终
命令和结果见本次结构化 checks。

只修改两个 QA 模块、本说明与 research 交接；测试临时文件限于 qa/research 并清理。
未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、前端
构建、真实供应商或真人研究；未启动额外 agent/长期服务，未暂存、提交、推送或发布。
下一会话可回到 `e2e_joint_acceptance.py` 与 `test_e2e_joint_harness.py`，先对照源码及
现有覆盖选择一个受控离线故障缺口；**尚未确认新的具体缺陷**。不重复本步文本编码、
既有 base64、重复键或断连时序，也不扩成通用 CDP/JSON 审计。下方 HEAD、通过数及
“下一步”属于各自历史记录，泳道整体仍为 `status=continue`。

## 历史离线小步（2026-11-26）：API base64 原文规范性拒绝

本副本起点 HEAD `2b138d3`，开始时工作树干净。本步确认并修复的是 **QA 观察器编码
漏检**，不是产品故障或真实数据泄漏：受控 CDP 返回的畸形 base64 可被 `Buffer.from`
宽松解码为正常 JSON，原有 `captureApiJson()` 会成功返回。已核对 `browser_e2e.mjs`
的 Cdp 将 `message.result` 原样返回，以及报告导出、历史页两个调用方；未连接真实浏览器。

`browser_e2e_downloads.mjs` 仅在 base64 分支解码后、严格 JSON 解析前增加原文往返
比较，要求字节重新编码的标准 base64 与原字符串完全相同。QA 保守拒绝非法字符、
空白、缺失或多余的必要填充、填充后的数据、非零填充位及 URL 安全字母替代；这是一项
观察器严格验收策略，不宣称修改产品契约，也不宣称这些合成异常由 Chrome 实际产生。
错误固定且不回显响应体；UTF-8、重复键、触发动作等待、只读一次及退订逻辑保持不变。

新增 **16 项**回归：10 项非规范编码负例、4 项规范编码正例（无需填充、单/双填充、
标准 `+`/`/` 字母），以及 2 项规范 base64 包裹非法/截断 UTF-8 的拒绝。负例先证明
宽松解码后确为合法 JSON，再验证入口拒绝、只读一次及事件退订。修改前定向实测
**10 failed、6 passed**，均为开发复现，不列入终态 checks；修复后定向 **16 项通过**，
完整 Node 离线套件 **162 → 178 项通过**，定向包含于完整套件，不另行相加。

```bash
node --unhandled-rejections=strict --test --test-name-pattern='离线 API base64' qa/browser_e2e_downloads.test.mjs
node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs
```

沿用 [research/HANDOFF.md](../research/HANDOFF.md#可复现的受限目录联合验证) 受限目录
包装：QA Python **143 项通过**，研究 pytest 与隔离 unittest 分别通过**同一套 139 项**，
四类内嵌算式自检通过；未改研究算法或 Python 测试。文档定稿后重跑终态验证，并检查
空白、修改范围、UTF-8/EOF 和临时残留，最终命令与结果见结构化 checks。

仅修改本说明、两个 QA 模块及 research 交接；临时文件仅在 qa/research 内并清理。
未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装升级、系统凭据、前端
构建、真实供应商或真人研究；未启动额外 agent/长期服务，未暂存、提交、推送或发布。
下一步可独立核对非 base64 响应字符串转 UTF-8 时的孤立代理项边界，先核对契约并合成
复现，**尚未确认缺陷**；不重复本步 base64、重复键或既有时序回归。下方 HEAD、通过数
和“本轮”均为各自历史记录，泳道整体仍为 `status=continue`。

## 历史离线小步（2026-11-26）：JSON 重复键隐藏内容拒绝

本副本起点 HEAD `0b49a18`，开始时工作树干净。本步确认并修复的是 **QA 解析漏检**，
不是已发现真实产品导出泄漏：合成 JSON 在前一个 `export` 或 `records` 值中包含
禁止导出内容，随后用同名键的正常值覆盖。原有 `JSON.parse` 仅保留后值，报告/历史
对象核对仍会通过，因此不能据此证明原始下载文件已脱敏。

`browser_e2e_downloads.mjs` 的共享 `parseJsonBytes()` 保留 UTF-8、原生 JSON 语法及
顶层对象检查，再对原文执行非递归 token 扫描，以独立对象键集合拒绝重复键，包括
转义后同名、非 BMP、空键、`__proto__` 及相同值重复。字符串整体跳过，数组独立入栈；
不同对象可以复用键，不对 Unicode 名称归一化，拒绝消息不回显键名或原始值。
下载和 UTF-8/base64 API 观察入口共用此护栏，不改产品导出、数据契约或 BYOK。

新增 **14 项**回归：8 项重复键负例、2 项合法结构正例、报告/历史各 1 项实际副本内
文件回归、UTF-8/base64 API 替身各 1 项；集成负例也检查失败后退订。修改前定向
实测 **12 failed、2 passed**；加入护栏后完整 Node 离线套件 **148 → 162 项通过**。
开发过程的预期失败不列入最终 checks。

```bash
node --unhandled-rejections=strict --test --test-name-pattern='离线重复键' qa/browser_e2e_downloads.test.mjs
node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs
```

同时沿用 [research/HANDOFF.md](../research/HANDOFF.md#可复现的受限目录联合验证)
受限目录包装：全部 QA Python **143 项**通过，研究 pytest 与隔离 unittest 分别通过
**同一套 139 项**，不重复累计；四类内嵌算式自检通过。本步未改研究算法及 Python 测试。
文档定稿后重跑终态验证并检查空白、修改范围和临时残留，最终命令与结果见结构化 checks。

临时文件仅位于 qa/research 并清理；HTTP、数据库、Worker、CDP 等均为受控替身。
未运行真实 API/PostgreSQL/Worker、Chrome/Tauri、原生保存、安装升级、系统凭据、真实
模型或真人研究，未启动额外 agent/长期服务，未提交、推送或发布。下一步可独立核对
CDP base64 响应体的编码错误拒绝，尚未确认具体缺陷；不重复本步重复键或既有时序回归。
下方 HEAD、通过数和“本轮”均为各自历史记录，不能替代本节；泳道仍为 `status=continue`。

## 历史离线小步（2026-11-26）：API 响应体未决期间断连

只补 `browser_e2e_downloads.test.mjs` 的两项时序回归，**未修改下载/API 观察实现，
也未发现产品缺陷**。已有“响应体完成后断连”和“响应体超时后迟到拒绝”不能替代本步：
触发动作已完成，`Network.getResponseBody` 已调用但 Promise 未决，此时断连须立即拒绝。
随后响应体分别迟到 resolve/reject，均不得改写首个断连错误、读取响应体、重发命令或
重试触发；四个订阅和一个总计时器须各清理一次。使用受控计时器、deferred Promise
与 `setImmediate`，不依赖短时睡眠；严格未处理拒绝模式同时覆盖迟到失败。

本副本起点 HEAD `92b3b51`，开始时工作树干净。本步实测：

```bash
node --unhandled-rejections=strict --test --test-name-pattern='离线 API 响应体等待' qa/browser_e2e_downloads.test.mjs
node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs qa/ui_copy_regression.test.mjs
```

定向 **2 项**、完整 Node 离线套件 **148 项**通过，无失败或跳过；定向包含于完整套件，
不相加。沿用 [research/HANDOFF.md](../research/HANDOFF.md#可复现的受限目录联合验证)
受限包装，QA Python **143 项**通过；研究 pytest 与隔离 unittest 分别通过**同一套
121 项**，不累计为 242，四类内嵌算式自检通过。临时文件只在 qa/research，退出清理；
不运行默认 PG 启动器，不把上述替身回归当作实际 API/Worker/PostgreSQL、Chrome/Tauri
下载、真实供应商或研究验收。下方其他小步的 HEAD、通过数和“本轮”均为各自历史记录，
不替代本节。泳道整体保持 `status=continue`。

## 文件

| 文件 | 作用 |
| --- | --- |
| `e2e_joint_acceptance.py` | API 级全链路与联合验收；HTTP 用标准库，在线查库与故障注入需平台运行依赖 |
| `test_e2e_joint_harness.py` | 入口离线回归；真实 `ApiClient` 与 `RegisterRequest`，HTTP/数据库/Worker 为受控替身 |
| `browser_e2e.mjs` | 真实 Chrome（headless + CDP）跑学生端 live 模式全流程 |
| `browser_e2e_downloads.mjs` | 下载文件、真实 API 响应观察及报告/历史脱敏核对工具；不替换网络响应 |
| `browser_e2e_downloads.test.mjs` | 下载模块离线回归；受控 CDP 替身与副本内临时文件，不构成 live 验收 |
| `browser_keyboard_a11y.mjs` | 历史键盘/可访问性脚本；包含 DOM 点击，不视为已通过的纯键盘或读屏验收 |
| `qa_providers.py` | QA 专用评审替身：把某条指标的证据短引换成**错引**，用于验证服务端证据锚定真的会拒收 |
| `ACCEPTANCE.md` | 联合验收记录：步骤、结果、缺陷、已知问题与取舍 |
| `T8-DELIVERY.md` | t8 交付记录：测试补齐 / 部署演练 / research 骨架 / 交付清单 |
| `run_postgres_checks.py` | 启动独立临时 PostgreSQL，强制 PG 不可用即失败；支持副本内安全模式与有界清理，不连接应用库 |
| `test_run_postgres_checks.py` | PG 启动器离线回归；进程/socket 为受控替身，覆盖路径、环境、部分启动失败及清理边界 |
| `browser_stabilization.mjs` | v0.1.1 确定性 API 拦截回归；真实 Chrome，但原生桥为替身，不替代真实全栈/原生验收 |
| `STABILIZATION-v0.1.1.md` | 当前稳定化结果、失败修复与未验证边界 |

## 当前稳定化门

从仓库根运行完整后端（默认模式会写系统临时目录，并包含 Windows 系统凭据往返测试；
仅在这些操作均获授权时使用，不适用于仅允许副本内操作的本轮）：

```bash
python qa/run_postgres_checks.py -ra
```

脚本优先使用 `services/platform/packaging/dist/postgres/pgsql/bin` 或
`services/platform/packaging/dist/career-sim/postgres/bin`，其次查找 PATH 中的 `pg_ctl`。
测试使用全新临时实例与随机 loopback 端口，设置 `PLATFORM_REQUIRE_POSTGRES=1`；
退出时停止实例但保留临时目录用于诊断，不接触应用数据库。Windows 需可运行相应 PG 工具。
缺少可选 `jsonschema` 开发依赖时，交叉校验会明确跳过，不能冒充全覆盖。
精确小数倍数及 Windows 引用校验的历史修复、补依赖结果和早期失败见稳定化记录；
这些历史数字不代表本次入口离线回归结果。
可用已声明的依赖复现完整校验环境：

```bash
uv run --no-project --with 'jsonschema>=4.21' python qa/run_postgres_checks.py -ra
```

### 仅允许副本内操作时的 PG 模式（本轮未启动真实 PG）

获得启动短期独立测试实例的授权且工具/路径条件满足后，使用：

```bash
python -B qa/run_postgres_checks.py --safe-copy -ra
# 可选：指定副本内尚不存在的目录；相对路径按仓库根解析，不能复用历史运行目录。
python -B qa/run_postgres_checks.py --safe-copy --runtime-dir .local/postgres-checks/review-new -ra
```

- 默认运行目录为副本内 `.local/postgres-checks/<随机标识>/`。校验 `..`、符号链接和
  junction 的解析结果；拒绝越界及已有目录，不隐式创建副本外 ASCII 副本或链接。
- 子进程清除继承的数据库目标、平台与 pytest 配置，显式设置随机 loopback 测试库及
  mock 供应商；临时、home 与缓存路径转入本次运行目录，禁止自动加载第三方 pytest 插件。
- 固定平台配置/测试目录，始终排除 `tests/test_byok_windows.py`；只接受选择/报告参数
  （如 `-k`、`-m`、`-q`、`-v`、`-x`、`-r`、`--maxfail`），拒绝测试路径、插件、配置、
  `--ignore` 和 `--basetemp` 等覆盖。安全模式不是完整后端全部通过，也不是操作系统沙箱。
- Windows 下运行目录或工具路径非 ASCII 时在启动前失败；本轮中文副本不能靠副本外目录、
  链接或复制绕过。缺少 PG 工具或 PG 不可用也必须失败，不降级 SQLite。
- 初始化、启动、测试与停止均有限时；尝试启动后即承担清理责任，先 fast、再按需 immediate
  stop/status。无法确认停止时报告人工检查；不会把清理失败记为成功，也不覆盖已有失败码。
  运行目录保留供诊断，不自动删除。

启动器自身的标准库离线回归无需 PG；进程和 socket 均为替身，文件系统仅使用副本内
`.local/verification/` 下本测试创建的数据，不替代真实 PG 验收：

```bash
python -B -I -S -X utf8 -m unittest discover -s qa -p test_run_postgres_checks.py -v
python -B -I -S -X utf8 qa/run_postgres_checks.py --help
```

前端规范、类型、令牌对比度与生产构建：

```bash
pnpm --dir apps/desktop verify
```

以下命令均从仓库根运行；在线流程需另行准备隔离环境，历史通过数不自动继承。

## 在线联合验收前置条件（本次未执行）

1. 使用已安装平台包及运行依赖的 Python 环境（如隔离虚拟环境内执行
   `python -m pip install -e services/platform`）。HTTP 客户端用标准库不等于整个入口零依赖。
2. 由调用方在**专用、可丢弃的 QA PostgreSQL 实例/库**中提前创建空库，完成迁移与 C01 seed；
   禁止使用桌面应用库、真实账号库或已有用户数据。脚本不会创建数据库、迁移或 seed。
3. 契约与内容校验器先过（见下）。下列 Bash 示例需另行授权后执行；连接串仅为示例，
   按专用 QA 实例的端口与认证方式调整，不要把真实凭据写入文档或日志。

   ```bash
   # 先在专用 QA 实例创建 career_sim_qa 空库，再准备 schema 与内容。
   export PLATFORM_DATABASE_URL='postgresql+psycopg://localhost:5432/career_sim_qa'
   export PLATFORM_CONTRACTS_DIR="$PWD/contracts"
   export PLATFORM_PROVIDER_MODE=mock
   export PLATFORM_API_HOST=127.0.0.1
   export PLATFORM_API_PORT=8010
   python -m career_sim.cli bootstrap --database-url "$PLATFORM_DATABASE_URL"
   python -m career_sim.api
   ```

4. 保持该 API 运行，在另一终端以同一个 Python 环境和**同一 QA 库**运行第 4 节命令。
   API 端口必须与 `--base` 一致（示例为 8010；API 自身默认值是 8000）。
   `e2e_joint_acceptance.py` 会**自行拉起、停止并替换 Worker**，不需要也不得另起 Worker，
   否则作业会被抢走，故障场景可能失效。注册已开放，不再准备邀请码。
   上面的 `PLATFORM_DATABASE_URL` 供 API 和 bootstrap 使用；验收 CLI 不从该变量选择
   数据库，仍须显式传 `--database-url` 和 `--confirm-disposable-qa`。

## 1) 契约与内容门（PR 必跑）

```bash
python contracts/tools/validate_contracts.py                      # 38 项检查，退出码 0
python content/tools/validate_content.py --self-test --check-fixture
```

## 2) 后端门

从仓库根显式限定平台配置和测试目录，避免误收集其他工具测试或丢失 marker 配置：

```bash
python services/platform/scripts/run-tests.py \
  -c services/platform/pyproject.toml services/platform/tests \
  -m "not postgres" -k "not windows_credentials_are_cross_process_and_removed" -ra
```

非 PG 回归仍使用内存/临时 SQLite 和受控替身，不等于所有测试都不用数据库。
上述命令另行排除 Windows 系统凭据往返集成测试，以遵守仅在源码副本内操作的边界；
该项需另行授权后单独运行，不能计作通过。缺少 `jsonschema` 时交叉校验会跳过，须保留原因。
Worker 单元测试的短命线程会自行停止，不是启动真实 API/Worker 服务。

以下 PG 集成测试会清空测试表，只能用于另行授权的专用可丢弃测试库，不可指向应用库：

```bash
PLATFORM_TEST_DATABASE_URL='postgresql+psycopg://localhost:5432/career_sim_test' \
  python services/platform/scripts/run-tests.py \
    -c services/platform/pyproject.toml services/platform/tests -m postgres -ra
python services/platform/scripts/typecheck.py      # mypy，独立检查
```

## 3) 前端门

```bash
pnpm install --dir apps/desktop
pnpm --dir apps/desktop lint
pnpm --dir apps/desktop typecheck
pnpm --dir apps/desktop build
pnpm --dir apps/desktop check:contrast
```

## 4) API 级全链路 + 联合验收

### 离线入口回归（不启动真实服务）

```bash
python -m unittest discover -s qa -p test_e2e_joint_harness.py -v
python qa/e2e_joint_acceptance.py --help
python -I -S -X utf8 qa/e2e_joint_acceptance.py --help
```

`unittest` 需要平台运行依赖，以真实 `RegisterRequest` 校验四条注册入口的序列化载荷，
仅接受 `handle` / `password`；HTTP 传输、数据库和 Worker 使用受控替身。
它保留真实 `ApiClient` 的 JSON、cookie 和请求头行为，覆盖：

- 正常同意、注销和删除显式传当前会话 CSRF，重新登录后立即刷新；底层不自动补头，
  缺 CSRF 与跨源 `Origin` 负例保持原样。
- 单报告检查先保留账号/会话并查库断言，再释放引擎和清理；严格要求报告数和不同快照数
  **都等于 1**。包含重复/缺失报告、引擎创建、连接、查询、断言及释放异常路径。
- 全链路保留本会话 COMPLETE 轮次中的已确认学生句段，逐条核对每个 observed 指标的
  所有证据：话语/句段标识、非空精确且唯一的引文、严格整数的句段内 Unicode 码点区间。
  重叠重复引文也拒绝；非学生/未确认来源、重复源标识与畸形 evidence/segments 不被采信。
  这些证据错误只记验收失败，不因原先的首项抽查抛错而跳过正常会话/账号清理。
  这不是完整报告 Schema、句段与整条作答一致性或语义评分审计。
- 全链路个人导出须为 HTTP 200 对象，除移除 `snapshotId` / `releaseId` 和新增 `export`
  元数据外，完整保留当前会话报告的标识、质量、分数、维度、指标、证据及其他内容；不得
  缺项、多项或漂移。递归比较忽略对象键顺序，允许同值 int/float，但不混同 bool/数值，
  不接受非有限数值。`export.deidentified is True`，培训用途声明须精确匹配契约文字。
  元数据必须且只能包含 `deidentified`、`notice`、`exportedAt`、`excludes`；排除声明为
  四项唯一字符串：`internal_job_ids`、`provider_raw_outputs`、`assessment_samples`、
  `other_party_authorized_data`，顺序无关，不得缺项、重复或混入未知项。这检查当前后端
  固定导出政策，比通用 Schema 的 `minItems: 3` 更严格，不是全部隐私字段审计。
  导出请求前后分别采样 UTC 时间，`exportedAt` 须落在该窗口前后各一秒以内；本机时钟
  倒退也失败。支持带秒的 `T`/`t`、`Z`/`z` 或 `±HH:MM` 时区及至多六位小数，检查真实
  日历与偏移范围；不支持闰秒或超过微秒精度，不宣称完整 RFC3339 实现。
  HTTP 失败、空壳、非对象/畸形元数据、错绑、内容变化、内部标识即使为空也被拒绝；
  畸形排除项、无效/过旧/超前时间只记失败，不因此中断后续正常清理。每例核对导出
  请求与重新登录各一次、零连接残留及会话/账号两次删除。
  这是相对当前报告的一致性与当前导出元数据检查，不是完整 Schema 或报告本身合法性验证。
- 全链路历史页必须为 HTTP 200，`items` 为对象数组，且当前会话在本页恰好出现一次；
  其任务必须为 C01、状态为 `REPORT_READY`、`hasReport is True`，质量和综合分与报告一致。
  有分数时只接受非布尔的数值，报告分数须在 0–100 内；合法零分不能当作缺失，
  不接受字符串、NaN/Infinity 或不一致分数。报告无分数时，历史仅可省略分数或显式 null。
  HTTP 失败、重复/缺失会话、畸形页及字段冲突均有负例，并核对零连接残留与会话/账号清理。
  新账号单会话场景只检查当前页，不是完整历史 Schema、分页、时间字段或全部隐私审计。
- 新账号单次练习的成长响应须为 HTTP 200 对象，`series` 为真正的空数组，`nextCursor`
  可省略或严格为 null，不能伪造单点趋势。完整且无脚本降级时，基线绑定当前会话与报告；
  partial/insufficient 或脚本降级时基线严格为 null。不可比原因须仅关联当前 C01 练习，
  按质量与降级状态精确匹配 `insufficient_points`、`quality_not_complete` 及
  `script_fallback_affected`，不得缺项、重复或混入其他会话。覆盖六类合法质量/降级组合、
  仅末轮降级、畸形载荷与字段类型，异常响应仍核对零连接残留和两次删除。
  不是完整成长 Schema、多次练习趋势数值、分页、基线时间或推荐质量验收。
- 超时恢复的 `retry-score` 回执须为 HTTP 202 对象，`sessionId` 绑定原会话、`state`
  为 `SUBMITTED`；原提交 `snapshotId` 须为非空白字符串，重试须逐值沿用，不能因两边
  同样缺失、null、空值或错误类型而通过。非对象回执记失败而非 `.get()` 崩溃，仍检查
  原有报告/快照计数并停止健康 Worker。新增八个测试方法包含 55 次受控调用，覆盖合法
  序列、错误状态/会话、畸形回执、单边及双边无效快照和快照漂移。每次均核对提交/重试
  各一次、两个 Worker 停止、两次引擎释放和零 HTTP 连接残留；正例另核对当前 revision、
  独立幂等键、空重试请求体及只有六轮原作答。替身内部同步进入终态以免真实等待，回执
  状态按真实路由单独保持 `SUBMITTED`；响应负例不模拟真实服务状态转换或供应商故障。
  这不是完整回执 Schema、冻结字段不可变性或真实异步链路验收。
- 超时重试进入 `REPORT_READY` 后实际 GET 最终报告，须为 HTTP 200 对象，`sessionId`
  绑定原会话、`snapshotId` 绑定原提交快照、`releaseId` 绑定创建会话时选定的发布包；
  原快照及发布包锚点须为非空白字符串，不能以重试回执覆盖原提交快照来重新定义绑定。
  新增七个测试方法包含 42 次受控调用：正常报告、6 种非 200 状态、6 种非对象载荷、
  三个身份字段各 9 种缺失/错误值，以及 partial/insufficient 无综合分的合法绑定。
  异常响应记验收失败，仍检查报告/快照计数、两个 Worker 停止、两次引擎释放和零连接残留；
  正例另核对终态轮询、报告读取与最终计数的顺序。两次停止均为 mock 调用，非真实进程证据。
  上述七个方法只覆盖三个身份字段；本轮另以共享护栏补质量/综合分规则，见下文。
  两者均不是完整报告 Schema、证据/导出一致性、全部冻结字段或真实异步验收。
- 完整链路与超时重试最终报告共用 `_report_score_matches()`：`quality=complete` 时
  `overallScore` 须为 0–100（含端点）的有限 int/float，明确拒绝 bool；partial/insufficient
  只能无综合分（字段省略或 null），质量缺失、未知或错误类型均失败。新增五个测试方法：
  两条路径各跑 8 个合法与 46 个非法输入，加一个 CLI 布尔分数负例，共 109 次受控入口
  调用，不是 109 个独立测试。覆盖 0/100、小数、空/缺失值、字符串、容器、布尔值、
  越界及 NaN/±Infinity；非有限数仅为对抗输入，不代表合法 JSON 或真实服务产物。
  保留真实 ApiClient，网络、数据库、Worker 与轮询为替身。完整链路每次检查零连接残留、
  两次删除和 CSRF，合法输入要求全部检查通过；非法输入可同时触发其他一致性失败。
  超时路径复用既有资源断言，核对 start/stop 各两次、两次引擎释放和零连接残留；此处为
  共享 mock 计数，不是两个真实进程。CLI 真实汇总显示 `8/9` 并返回 1，仍调用一次受控
  错引入口且不泄露合成凭据；错引入口本身在该用例中不执行。只补质量/综合分口径，
  不重算维度权重、不校验质量推导或全部报告 Schema，也不修改产品评分实现。
- 最终报告传输异常另有两个测试方法、六次受控调用：保留真实 `ApiClient`，仅对重试进入
  `REPORT_READY` 后的报告连接，在 `request`、`getresponse`、响应体 `read` 三处分别抛错；
  前面的 409 报告不受影响。直接调用传播同一个异常对象，CLI 返回 1、隐藏原始异常和
  URL 凭据，不继续错引场景或输出验收汇总。每次检查两份独立 Worker 的 start/stop
  各一次、每个已建 HTTP 连接 close 恰好一次，以及报告连接关闭后才停止健康 Worker。
  仅故障阶段的一次数据库查询/引擎释放已完成；最终报告抛错后不进入第二轮计数，
  不记录报告绑定或数量成功。这与上方可正常返回的 HTTP/载荷负例不同，不要求异常后
  继续查询。注入发生在连接替身中，不模拟真实断网、进程退出或复合清理异常。
- 重试终态轮询截止另有两个测试方法、两次受控调用：直接入口与 CLI 均保留真实
  `poll_until()` 的截止逻辑，仅让重试后的两次会话 GET 返回 HTTP 200 / `SUBMITTED`；
  受控单调时钟依次为 1000、1000、1178.5、1180，核对两次 sleep(1.5)，恰到 180 秒
  deadline 后不再发起第三次 GET。前面的六轮及故障终态轮询仍用单次谓词替身，不真实等待。
  轮询返回 None 后仅“重试后 REPORT_READY”记失败；随后合法报告和报告/快照数量通过
  不能抹掉失败。正常返回的直接入口不抛异常，CLI 继续受控错引场景并调用真实汇总返回 1，
  不走隐藏异常出口。每个已建连接 close 恰好一次、两份独立 Worker 各 start/stop 一次、
  两次引擎释放；健康 Worker 停止早于后续错引入口。后者为调用记录替身，不代表错引场景
  本身在此用例运行。合成服务内部仍有合法报告，只延迟会话视图；不是实际异步超时或计时精度证据。
- 重试终态会话 GET 的传输异常另有两个测试方法、两次受控入口调用，仅覆盖响应体
  `read` 抛出 `ConnectionResetError`，不扩展到其他传输阶段。注入严格位于成功 retry-score
  之后的同会话 GET；重试前 revision GET、六轮作答、SCORE_FAILED 和首次 409 报告不受影响。
  保留真实 `ApiClient` 与该次真实 `poll_until()`，异常后不 sleep、不发第二次终态 GET；
  直接入口传播同一个异常对象，CLI 返回 1 且隐藏合成凭据、原始异常和 traceback，
  不继续错引场景或正常汇总。每个已建连接 close 恰好一次，故障与健康 Worker 各独立
  start/stop 一次，失败会话连接关闭早于健康 Worker 停止；只执行故障阶段的一次查库/释放。
  REPORT_READY、最终报告绑定和最终数量检查均不出现，不把异常前通过项当作终态成功。
  这是受控响应体读取故障，不是真实断网、进程退出、连接构造/关闭或复合异常验收。
- 重试终态会话 GET 的短暂非 200 恢复另有两个测试方法、两次受控入口调用：成功
  retry-score 后第一次 GET 为 HTTP 503，第二次为 HTTP 200 / `REPORT_READY`。首次只改
  HTTP 状态、保留合法就绪正文，防止非终态正文掩盖缺失的状态检查；这是对抗输入，
  不声称真实服务会对 503 返回就绪会话。保留真实 `ApiClient` 与该次 `poll_until()`，
  用受控时钟核对恰好一次 sleep(1.5)，503 连接关闭后才等待，第二次连接关闭后才继续
  终态检查、最终报告绑定和一报告/一快照计数。直接入口正常返回，CLI 调用一次受控
  错引入口和真实汇总、返回 0；stderr 为空且不泄露合成凭据。每个已建连接 close
  恰好一次、两份独立 Worker 各 start/stop 一次，两次引擎创建/释放及三次计数查询。
  六轮及故障终态轮询仍为单次谓词替身，不是真实 1.5 秒等待、503 服务故障或异步恢复验收。
- 重试成功后的最终报告计数查询异常另有两个测试方法、两次受控入口调用：六轮作答、
  SCORE_FAILED 零报告、授权重试、REPORT_READY 与最终报告身份绑定均先通过，仅第二份
  引擎的 `reports` 计数 `execute` 抛出合成异常；不向故障阶段查询或快照查询注入故障。
  直接入口传播同一个异常对象，CLI 返回 1 并隐藏原始异常、查询秘密、URL 原文/编码
  凭据及 traceback，不调用后续错引场景或正常汇总；已有通过项不能充当整段验收成功。
  两份独立引擎及连接分别验证一次退出/释放，异常连接的退出参数携带同一异常；不执行
  最终快照计数，也不记录一报告/一快照数量检查。最终报告连接关闭、报告绑定检查、
  查询抛错、数据库连接退出、引擎释放和健康 Worker 停止的顺序固定；每个 HTTP 连接
  close 一次，两份独立 Worker 各 start/stop 一次。轮询用单次谓词替身，不连接真实库，
  不是实际驱动故障、查询超时、复合清理异常或账号清除验收；本步不修改实现。
- 最终报告/快照数量另有两个测试方法、八次受控入口调用：分别令 `(reports, snapshots)`
  为 `(0,1)`、`(2,1)`、`(1,0)`、`(1,2)`，每次只让“重试后仍只有一份报告与一个快照”
  检查失败，保留精确计数证据；故障阶段零报告、重试回执、原快照复用、REPORT_READY 与
  最终报告绑定仍通过。直接入口正常返回并保留失败，CLI 继续一次受控错引入口、调用
  真实汇总显示 `8/9` 通过并返回 1，stderr 为空，不走异常脱敏出口、不泄露合成凭据。
  每次使用两份独立引擎/连接和 Worker，检查一次故障报告查询与两次最终计数查询的 SQL、
  原会话参数及 scalar 各执行一次，两个连接正常退出、引擎各释放一次、Worker 各停止一次，
  每个 HTTP 连接 close 一次且零残留。最终两次查询、连接退出、引擎释放、数量失败和
  健康 Worker 停止依次完成，CLI 后续场景在停止后调用；轮询为单次谓词替身。
  只补计数值负例，不修改实现；不代表真实数据库损坏、进程退出、完整报告或在线验收。
- 错引审计只接受**同一条** `D4.3` 拒收记录中的 `quote_not_in_segment`；
  `quote_not_unique`、任意其他原因或跨指标拼接不能通过。
- 双测试者隔离实际读取双方本人导出，并双向检查跨账号导出为 404；本人导出须为 HTTP 200
  对象、`sessionId` 属于本人、`reportId` 与本人报告一致、`export.deidentified is True`，
  且完整 JSON 不含对方合成账号名。本人报告与身份读取的 HTTP 状态分别检查；错误状态、
  畸形导出、缺失/错绑标识和嵌套身份泄漏均有离线负例，负例仍核对连接关闭及两次账号删除。
  这些是关联与合成账号名检查，不是完整报告 JSON Schema 或全部隐私字段审计。
- CLI 缺目标/确认、重复/缩写参数、空值、非本机、多主机、歧义 URL、查询参数及
  libpq 目标覆盖环境均拒绝；带或不带 `--skip-full-chain` 都检查 HTTP(S) 连接构造、
  DNS/socket、数据库工厂、Worker 构造、进程、目录和日志文件没有调用。
- 正例覆盖默认 API、`localhost` 数字化、IPv4/IPv6、PostgreSQL 协议规范化，并以
  受控 HTTP/数据库/Worker 走完整入口；含保留字符的合成密码不出现在输出中。
  网络/数据库/进程异常不回显原文；受控 `Popen` 检查连接串只在环境中传递、
  不在子进程命令行或日志中，原始子进程 stdout/stderr 不保存。
- 超时、恢复健康及错引 Worker 的启动与启动提示均在 `try/finally` 内；启动失败或
  提示输出失败仍执行停止。CLI 的进程创建、日志 write/flush 失败也覆盖资源清理。
- 停止 Worker 时先 terminate 并最多等待 10 秒，超时则 kill 后再最多等待 10 秒；
  只在确认退出后清除进程引用。清理异常向上传播、保留进程引用供再次清理，日志始终关闭；
  未启动、已退出及成功停止后重复清理也有离线回归。这不证明操作系统层实际退出行为。

两种 `--help` 均不加载平台运行依赖、不访问 API/数据库、不启动进程；隔离模式用
`-I -S` 排除 `PYTHONPATH` 与 site-packages，离线测试还显式阻止相关依赖导入。

2026-11-26 超时重试原作答证据护栏小步：`run_timeout()` 原先丢弃完成轮次，未像完整
链路一样核对报告证据。现收集提交前 `COMPLETE` 结果，要求六轮齐备，在既有报告
复合检查中防御畸形 criteria，并复用 `_report_evidence_matches()`；证据须来自原会话
已确认 student 句段，按句段局部 Unicode code-point 区间精确匹配。共享证据算法、
检查项数、原身份/state/质量分数/数量护栏、资源 finally 及 CLI 汇总结构保持不变。
新增 **4 个测试方法、27 次受控入口调用**：1 个多证据/多句段/Unicode 正例、15 个
畸形报告或错引负例、10 个来源/完成状态负例及 1 个 CLI 错引负例。还覆盖最后指标的
后续 span；FAILED/DISCARDED 不计为完成轮次，精确核对 `completedTurns=5`。
修改前 CLI 错引测试以 `AssertionError: 1 != 0` 复现错误放行；这是 QA 漏检，不是产品
生成错报告的实证，该预期失败只记过程。修复后只失败原报告复合检查，真实 CLI 汇总
显示 `8/9` 并返回 1，不被后续成功覆盖；后续错引入口仅记录调用，不冒充执行该场景。
核对六轮作答/读取在提交前、重试后只读取原会话及报告，submit/retry 各一次、CSRF、
零连接残留及替身清理计数；Worker start/stop 各两次和引擎释放两次来自共享 MagicMock，
不是真实资源证据。本步 HTTP、数据库、Worker 和轮询均受控，ApiClient 保留真实处理。
evidence 定向 **4 项**、timeout_retry **37 项**、全部 QA Python **143 项通过**，均无
失败、无跳过；三个集合依次包含，不相加。研究 pytest 与隔离 unittest 分别通过
**同一套 121 项**，不重复累计；四类统计内嵌算式自检通过。使用
[受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，临时环境、
Python 临时目录缓存及 PG 启动器 ROOT 限于 research 沙箱，禁用字节码、pytest 缓存及
插件自动加载，文档定稿后复跑并清理。当前副本起点 `b0929cc`；只改 qa/research，
不改产品评分、契约、统计实现、架构或 BYOK。本步不是完整 Schema、原始发送文本/
返回全文/分段/快照全链等价或重试导出一致性验收；未运行真实服务、浏览器下载、
真实模型或真人研究。泳道整体保持 `continue`，详见[最新交接](../research/HANDOFF.md)。

**以下为历史小步记录，旧 HEAD、测试数与“本步”只对应当时，不作为本次新增成果。**

2026-11-26 超时重试最终报告 state 护栏小步：会话 `REPORT_READY` 不能替代报告自身状态。
依据现有报告契约与生成源码，在 `run_timeout()` 既有最终报告复合检查中增加
`state == "REPORT_READY"` 并输出状态证据，不改检查名称、项数、身份绑定、质量/分数、
计数、finally 或 CLI 汇总逻辑；合法默认 HTTP 报告替身同步补入 state。
新增 **3 个测试方法、39 次受控入口调用**：三类质量合法状态各一次，18 种缺失/非法
状态分别走直接入口与 CLI。仅改最终报告状态、会话仍就绪；负例只使报告复合检查失败，
CLI 真实汇总显示 `8/9` 并返回 1，仍核对 submit/retry、CSRF、连接与替身清理计数。
Worker start/stop 各两次、引擎释放两次是共享替身计数，不是独立真实进程或数据库证据；
轮询为单次谓词替身，后续错引入口仅记录调用。
修改前 CLI 定向 1 个测试方法内 18 个负例均因旧入口返回 0 而失败；这是 QA 漏检，
不是产品报告生成缺陷，预期复现失败只记过程、不计终态 checks。
state 定向 **3 项**、timeout_retry **33 项**、全部 QA Python **139 项通过**，无失败、
无跳过；三个集合依次包含，不相加。研究 pytest 与隔离 unittest 分别通过**同一套
121 项**，不重复累计；四类统计内嵌算式自检通过。使用
[受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，临时环境、
Python 临时目录缓存及 PG 启动器 ROOT 限于 research 沙箱，禁用字节码、pytest 缓存及
插件自动加载，文档定稿后复跑并清理。残留检查限于 qa/research 及仓库根层的沙箱和
Python/pytest 缓存；全树扫描发现的 `services/platform/.deps` 忽略缓存不属本泳道，
保留不动，不声称全仓无缓存。当前基线 `abf2e81`；只改 qa/research，不改产品评分、
统计实现、契约、架构或 BYOK。未验证完整报告 Schema、证据/原作答/导出一致性，
未运行真实服务、浏览器下载或真人研究；泳道整体保持 `continue`，详见
[最新交接](../research/HANDOFF.md)。

**以下为历史小步记录，不作为本步新增测试或本次在线验收证据。**

2026-11-26 报告质量/综合分共享护栏小步：先以布尔分数负例复现旧超时 CLI 错误返回 0，
再给完整链路与超时重试接入同一校验，新增 **5 个测试方法、109 次受控入口调用**。
当时 report_score 定向 **6 项**（含 1 项既有历史一致性测试）、timeout_retry **30 项**、
全部 QA Python **136 项通过**，无失败、无跳过；两个定向集合有交集，均包含于全部 QA，
不相加。研究 pytest 与隔离 unittest 分别通过**同一套 121 项**，不重复累计；四类统计
内嵌算式自检通过。只改 qa/research，不改产品评分、统计源码、契约、架构或 BYOK；
临时沙箱限于 research 并清理，未运行真实服务、浏览器下载或真人研究；属于此前小步
的历史证据。

2026-11-26 评分超时—重试最终数量负例小步：确认最终数量断言原已正确，只补
**2 个测试方法、8 次受控入口调用**，覆盖报告/快照计数四种缺失或重复组合的直接入口
与 CLI 失败汇总，不修改 QA 入口、产品/统计实现、架构或 BYOK。当时数量定向 **2 项**、
timeout_retry **27 项**、全部 QA Python **131 项通过**，无失败、无跳过；定向集合已包含
在全部 QA 中，不相加。研究 pytest 与隔离 unittest 分别通过**同一套 121 项**，不重复
累计；四类统计内嵌算式自检通过。临时文件限于 research 并清理，未运行真实服务、
浏览器下载或真人研究；属于此前小步的历史证据。

2026-11-26 评分超时—重试最终报告计数查询异常小步：现有清理与 CLI 异常出口正确，
只补 **2 个测试方法、2 次受控入口调用**，未修改 QA 入口、统计实现、架构或 BYOK。
当时计数异常定向 **2 项**、timeout_retry **25 项**、全部 QA Python **129 项通过**，
无失败、无跳过；定向集合已包含在全部 QA 中，不相加。研究 pytest 与隔离 unittest
分别通过**同一套 121 项**，不重复累计；四类统计内嵌算式自检通过。临时文件限于
research 并清理，未运行真实服务、浏览器下载或真人研究；属于此前小步的历史证据。

2026-11-26 评分超时—重试终态会话 503 后恢复小步：现有非 200 护栏正确，只补回归，
不修改 QA 入口或产品实现。新增 **2 个测试方法、2 次受控入口调用**，验证真实轮询在
503 后等待一个间隔，再由 200 / `REPORT_READY` 正常完成报告绑定、数量检查及 CLI
成功汇总。新增恢复定向 **2 项**、timeout_retry **23 项**、全部 QA Python **127 项通过**，
两个定向集合均已包含在全部 QA 中，不相加；研究 pytest 与隔离 unittest 分别通过同一套
**121 项**，不累计为 242 项；四类统计内嵌算式自检通过。使用
[受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，临时沙箱
仅在 research 内并清理，文档定稿后复跑。只改入口离线测试、本 README 与研究交接；
未改统计、架构或 BYOK，未运行真实服务、浏览器下载模块或真人研究。具体边界与下一小步
见[最新交接](../research/HANDOFF.md)，泳道整体保持 `continue`。

以下为历史小步记录，其中“本步”和测试数只对应各自当时的源码，不是本轮新增成果。

2026-11-26 评分超时—重试终态会话读取异常小步：只补回归，不修改 QA 入口或产品实现。
新增 **2 个测试方法、2 次受控入口调用**，只注入重试终态会话 GET 响应体 `read` 异常，
验证真实轮询传播、直接异常身份、CLI 脱敏及独立 Worker/HTTP 连接清理，不继续最终报告、
计数或正常汇总。定向 timeout_retry **21 项**、全部 QA Python **125 项通过**，定向项
已包含在全部 QA 中；研究 pytest 与隔离 unittest 分别通过同一套 **121 项**，不累计为
242 项；四类统计内嵌算式自检通过。使用
[受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，临时沙箱
仅在 research 内并清理，文档定稿后复跑。只改入口离线测试、本 README 与研究交接；
未改统计、架构或 BYOK，未运行真实服务、浏览器下载模块或真人研究。具体边界与下一小步
见[最新交接](../research/HANDOFF.md)，泳道整体保持 `continue`。

2026-11-26 评分超时—重试终态轮询截止小步：只补回归，不修改 QA 入口或产品实现。
新增 **2 个测试方法、2 次受控入口调用**，覆盖真实 `poll_until()` 耗尽 deadline 后
验收失败的保留、正常资源清理及 CLI 真实汇总返回 1。定向 timeout_retry **19 项**、
全部 QA Python **123 项通过**，定向项已包含在全部 QA 中；研究 pytest 与隔离 unittest
分别通过同一套 **121 项**，四类统计内嵌算式自检通过。使用
[受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，临时沙箱
仅在 research 内并清理，文档定稿后复跑。仅改入口离线测试、本 README 与研究交接；
未改统计、架构或 BYOK，未运行真实服务、浏览器下载模块或真人研究。具体边界与下一小步
见[最新交接](../research/HANDOFF.md)，泳道整体保持 `continue`。

2026-11-26 评分超时—最终报告传输异常小步：只补回归，不修改 QA 入口或产品实现。
新增 **2 个测试方法、6 次受控调用**，覆盖最终报告三个传输阶段的异常传播、独立 Worker
清理及 CLI 脱敏退出；异常后不继续计数、不生成最终报告或数量成功记录。定向 timeout_retry **17 项**、
全部 QA Python **121 项通过**，定向项已包含在全部 QA 中；研究 pytest 与隔离 unittest
分别通过同一套 **121 项**，四类统计内嵌算式自检通过。使用
[受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，临时沙箱
仅在 research 内并清理，文档定稿后复跑。仅改入口离线测试、本 README 与研究交接；
未改统计、架构或 BYOK，未运行真实服务、浏览器下载模块或真人研究。具体边界与下一小步
见[最新交接](../research/HANDOFF.md)，泳道整体保持 `continue`。

2026-11-26 评分超时—重试后报告绑定小步：补齐 `run_timeout()` 在恢复终态后实际
读取报告及绑定原会话、原提交快照、所选发布包的 QA 缺口，不把会话状态或报告计数
当作完整报告正确。新增 **7 个测试方法、42 次受控调用**；定向 timeout_retry **15 项**、
全部 QA Python **119 项通过**，15 项包含原有 8 项及新增 7 项，不与 119 项相加。
研究 pytest 与隔离 unittest 各通过同一套 **121 项**，不重复相加；四类统计内嵌算式
自检通过。仅改 QA 入口、其离线测试与 qa/research 交接文档，不改产品评分、统计实现
或 BYOK。使用 [受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，
文档定稿后复跑；开发阶段失败、最终命令和未验证项见 [最新交接](../research/HANDOFF.md)。
这是受控替身回归，不是在线 API/Worker/PostgreSQL、完整浏览器或研究验收；本步未重跑下载模块。

2026-11-26 评分超时—重试回执小步：修复缺失快照互相相等的假通过，以及重试回执
未核对原会话和 `SUBMITTED` 状态的缺口；畸形回执不再导致 `.get()` 异常。当时新增
8 个测试方法、55 次受控调用，全部 QA Python 112 项通过，研究两种运行方式通过
同一套 121 项，统计内嵌算式自检通过。这些已包含在当前回归中，不是本轮新增成果。

2026-11-26 个人导出元数据护栏小步：新增 8 个测试方法，入口离线回归 **67 项通过**、
全部 QA Python **104 项通过**，均无失败、无跳过；研究 pytest 和标准库隔离 unittest
各重新通过同一套 **121 项**，不重复相加，四类统计内嵌算式自检通过。
新用例覆盖元数据字段白名单、四项排除声明、等长嵌套不可哈希项、时间语法/日历/偏移、
过期/超前、微秒边界和时钟倒退，并在三种报告质量下接受等价时区及排除声明重排。
全部 QA 使用 [受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，
临时文件限定在 research 内并自动清理；实现、修复前复现和未验证边界见
[最新交接](../research/HANDOFF.md)。这些结果不代表在线端到端或研究验收。
上一小步导出报告一致性的入口 59 项/全部 QA 96 项，以及更早成长语义的 51 项/88 项、
历史摘要的 44 项/81 项、证据锚定的 36 项/73 项，均为历史实测，已包含在上述回归中，不能相加。
本步未改统计源码、后端、契约、CLI 或 BYOK，也未重跑下方历史下载模块 111 项。

### 在线运行（本次未执行）

满足前置条件并**人工核对** API 与数据库对应、二者都只承载可丢弃 QA 数据后，
清除可能覆盖 libpq 目标的环境项，再显式传入目标及确认开关：

```bash
unset PGHOST PGHOSTADDR PGPORT PGDATABASE PGSERVICE PGSERVICEFILE \
  PGSYSCONFDIR PGOPTIONS PGLOADBALANCEHOSTS PGTARGETSESSIONATTRS
python qa/e2e_joint_acceptance.py --base http://127.0.0.1:8010 \
  --database-url 'postgresql+psycopg://127.0.0.1:5432/career_sim_qa' \
  --confirm-disposable-qa
```

实际 CLI 为 `-h` / `--help`、`--base`、`--database-url`、
`--confirm-disposable-qa`、`--skip-full-chain`，不接受参数缩写或重复目标：

- `--base` 未传时默认为 `http://127.0.0.1:8010`；显式空值不回退。
  只接受带明确端口的 HTTP(S) origin，不能含凭据或路径前缀（根路径 `/` 可省略）。
- `--database-url` **必须显式提供**，没有内置数据库默认值，也不从
  `PLATFORM_DATABASE_URL` 继承应用库。只接受 `postgresql://` 或
  `postgresql+psycopg://`，统一为 psycopg3；须含明确端口及单一非空库名，
  库名以 ASCII 字母、数字或下划线开头，其后仅可含字母、数字、下划线、点、连字符。
- 两个目标均只接受数字 loopback（IPv4 `127.0.0.0/8` 或 IPv6 `[::1]`）及
  `localhost`，端口范围 1–65535；`localhost` 直接规范化为 `127.0.0.1`，不查 DNS。
  拒绝其他主机名、非本机地址、多主机、Unix socket、conninfo、歧义/编码主机及
  空白、反斜线、分号、fragment。**所有查询参数均拒绝**，包括空 `?`、
  `host`、`hostaddr`、`service`、`options` 和认证参数；数据库凭据中的保留字符须百分号编码。
  上述 `unset` 列出的任一环境项非空时也拒绝，不允许 libpq 补入其他连接目的地。
- `--confirm-disposable-qa` **必须由调用方显式给出**，声明 API 与所选库对应且均为
  专用、可丢弃、无真实用户数据的 QA 环境。loopback 检查和该开关**不自动证明**
  对应关系、环境隔离或数据可删除；本机端口也可能经隧道/代理指向其他环境，调用方须核对。
- 全部参数与环境校验在 HTTP/数据库访问、Worker 构造、进程启动及日志目录/文件创建前完成；
  拒绝退出码为 2。`--skip-full-chain` 不能绕过校验，只跳过健康全链路、双人隔离、
  单报告和护栏；仍访问 API/数据库并启动超时及错引故障 Worker，**不是离线模式**。
- 输出仅展示已验证的协议、主机、端口、库名，省略全部数据库 userinfo；参数错误不回显
  原始参数，运行错误隐藏原始异常/traceback 并返回 1，避免驱动诊断泄漏连接秘密。
- 无 `--invite-codes` 或 `--spawn-worker`；Worker 始终由脚本管理，日志位于
  当前副本的 `.local/verification/qa/worker-*.log`。为避免子进程驱动异常泄漏凭据，
  原始 stdout/stderr 均丢弃，日志只写受控启动事件，不再提供原始 Worker 诊断。
  入口脱敏不清理 shell 历史、调用进程参数、API 自有日志或既存日志，仍须由调用方管理凭据。

拟在线覆盖：开放注册（账号名 + 口令，无邀请码）→ 同意 → 目录（不泄露隐藏判据）→
C01 六轮文字练习 → 阶段推进 → **刷新恢复** → 提交 → 异步 mock 双模型评分 →
带证据锚定的报告 → 脱敏导出 → 历史 → 进度 → 注销（401）→ 再登录 →
删除会话（404）→ 删除账号（401）；双测试者隔离（互访 404、引文不串台）；
同提交重试不产生重复报告；judge 持续超时 → `SCORE_FAILED` 且不误报成功 →
授权重试沿用原快照；一条错引不能成为报告证据；同源/CSRF/幂等/If-Match 护栏。
这些 mock/故障替身场景不构成真实外部 Actor/Judge/BYOK ASR 供应商训练接入验收；内置免配置本地 ASR/TTS 与可选 BYOK ASR 全链路验收见顶部 `qa/e2e_suite/run_e2e.py`。

### 本次实测记录（2026-11-26）

以下是接手前保留的历史验收记录，数字原样保留，不是目标护栏改动后的完整后端复跑结果。

- 上述入口 `unittest`：8 项通过，无失败、无跳过。
- 普通及 `-I -S -X utf8` CLI help：退出码均为 0，仅显示现行参数。
- 第 2 节限定平台的非 PG 命令：**504 passed、20 skipped、182 deselected**，退出码 0。
  20 项均因缺少 `jsonschema` 跳过（BYOK 契约 2、minischema 12、validator gates 6）；
  182 项未选中包含 181 项 PG 用例与 1 项主动排除的 Windows 系统凭据用例。
- `git diff --check` 通过；新测试文件另作空白检查，最终变更范围仅限本任务的三个 QA 文件。
- 本次未启动真实 API/Worker/PostgreSQL，未运行在线联合验收、浏览器/原生流程或付费调用；
  未运行 Ruff/mypy，也未补装依赖。离线通过不能记作在线通过。

### 本轮目标护栏实测（2026-11-26，guard-joint-targets）

| 实际执行命令 | 本轮结果 | 退出码 |
| --- | --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 python -B -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 14 项通过，无失败、无跳过；含原有 8 项及新增目标/脱敏/进程替身覆盖 | 0 |
| `PYTHONDONTWRITEBYTECODE=1 python qa/e2e_joint_acceptance.py --help` | 展示显式目标及确认参数，无在线执行 | 0 |
| `python -I -S -X utf8 qa/e2e_joint_acceptance.py --help` | 不依赖平台运行依赖；另有离线导入拦截测试 | 0 |

本轮只验证源码入口与受控替身，不启动真实 API/Worker/PostgreSQL，不访问真实账号、
系统凭据或供应商；没有重跑上述完整后端、PG、浏览器、原生、Ruff 或 mypy。
人工隔离声明及 API/数据库对应关系仍需另行授权的在线环境核对，不能记作已自动证明或在线通过。

### 集成审查者独立复验（2026-11-26）

以下命令由集成审查者在当前副本重新执行，不沿用上述执行者或历史通过数：

| 实际执行命令 | 本轮结果 | 退出码 |
| --- | --- | --- |
| `python -B -I -S -X utf8 -m unittest discover -s qa -p 'test_*harness.py' -v` | 14 项通过，无失败、无跳过；最终复跑 0.512 秒 | 0 |
| `python -B -I -S -X utf8 -m unittest discover -s qa -p test_run_postgres_checks.py -v` | 37 项通过，无失败、无跳过；最终复跑 1.069 秒 | 0 |
| `python -B -X utf8 qa/e2e_joint_acceptance.py --help` | 仅帮助输出 | 0 |
| `python -B -I -S -X utf8 qa/e2e_joint_acceptance.py --help` | 无 site-packages 的隔离帮助入口通过 | 0 |
| `python -B -X utf8 qa/run_postgres_checks.py --help` | 仅帮助输出，包含安全模式参数 | 0 |
| `python -B -I -S -X utf8 qa/run_postgres_checks.py --help` | 标准库隔离帮助入口通过 | 0 |

本轮仅补齐本 README 的 PG 安全模式、默认模式授权边界及验证记录，未追加业务源码改动。
已只读核对后端测试的临时目录、数据库创建及凭据替身调用边界；这不代替真实 PG 运行。
本轮未运行真实 PG/API/Worker、浏览器/原生/安装包、系统凭据或真实供应商调用，也未重跑
完整后端、Ruff/mypy。该次复验记录的副本当时未包含 `browser_e2e_downloads.mjs` 和
`browser_e2e_downloads.test.mjs`，其交接中的 88 项通过未计入该次结果。
当前两文件均已存在；本次实际回归见下节，不能将上述历史缺失说明视为当前状态。

### Worker 生命周期离线实测（2026-11-26）

本步只修复 `WorkerProcess.stop()` 及三个故障/恢复 Worker 调用点，新增 8 个测试方法，
入口回归从历史 14 项增至 **22 项**；子测试数量不另计作独立测试。HTTP、数据库、
Worker/Popen、目录和日志使用受控替身或内存对象，没有启动真实 Worker。

| 实际执行检查 | 本步结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 22 项通过，无失败、无跳过 |
| 全部 QA unittest（`research/HANDOFF.md` 保留的受限目录包装） | 59 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，不与 pytest 相加 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | 四类内嵌算式自检通过 |

修复前新增 8 项定向回归实际产生 19 条子测试/测试失败记录、0 errors；失败复现不计入
最终 checks。最终覆盖正常停止、已退出、未启动、幂等清理、kill 后有界等待、清理各阶段
异常及第二次等待超时，并验证清理失败时不丢失进程引用、仍关闭日志。
联合检查将 PG 启动器 ROOT 和临时目录指向 `research/.offline-checks-*`，结束自动清理，
关闭字节码、pytest 根缓存和第三方插件自动加载，未写入根 `.local/verification/`。

本步未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、完整后端、安装包、系统凭据、
真实供应商或真人研究；未重跑下节下载模块，111 项为上一小步实测，不是本步新增证据。
没有改变 CLI 目标护栏、技术架构、BYOK 边界或统计算法，也未提交、推送或发布。

### 双测试者导出隔离离线实测（2026-11-26）

本步修复 `run_isolation()` 的导出验收漏检：原来的“报告与导出”检查只读取报告，
跨账号导出也只有 A→B。现补齐双方本人导出与 B→A 导出，并独立检查双方本人报告、
`/me` 的 HTTP 状态；导出核对本人会话、非空报告标识、严格布尔脱敏标记及对方账号名。
导出关联要求已对照真实 `evaluation.export_payload()`；离线替身现在返回报告内容加
`export` 元数据，而非只有元数据，但仍是精简替身，不代表完整 Schema 验证。

新增 6 个测试方法，入口从历史 22 项增至 **28 项**。新增负例涵盖双向越权成功、
嵌套 summary/evidence 身份泄漏、401/404/500、非对象/空对象/错误对象、缺失或错绑
`sessionId`/`reportId`、畸形/缺失 `export` 及错误脱敏标记，以及本人报告/身份读取 500。
所有响应注入只发生在隔离阶段；仍验证两次账号删除与零连接残留，不访问真实 API 或数据库。

| 实际执行检查 | 本步结果 |
| --- | --- |
| `PYTHONDONTWRITEBYTECODE=1 python -B -X utf8 -m unittest discover -s qa -p test_e2e_joint_harness.py -v` | 28 项通过，无失败、无跳过 |
| 全部 QA unittest（`research/HANDOFF.md` 的受限目录联合验证包装） | 65 项通过，无失败、无跳过 |
| `python -B -X utf8 -m pytest research -q -p no:cacheprovider` | 121 passed |
| `python -B -X utf8 -I -S -m unittest discover -s research -p 'test_*.py'` | 同一套 121 项通过，不与 pytest 相加 |
| `python -B -X utf8 -I -S research/metrics.py --self-test` | 四类内嵌算式自检通过 |

修复实现前定向执行 7 个隔离测试，实际产生 **45 条测试/subTest 失败记录、0 errors**，
不是 45 个测试方法。首次运行还发现新测试按完整 Cookie 统计请求会受清理时 CSRF 轮换
影响；改按登录会话 Cookie 识别后，得到上述 45 条复现记录。失败只记开发过程，
不列入最终 checks。文档定稿后的复验、空白和修改范围审计以最终结构化交接为准。

联合验证只在 `research/.offline-checks-*` 创建临时沙箱并自动清理，关闭字节码、
pytest 根缓存及第三方插件自动加载。未改统计算法、后端业务、CLI 目标护栏或 BYOK 边界；
未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、安装包、系统凭据、真实供应商或真人研究，
未重跑浏览器下载模块；浏览器生命周期小步的 111 项属于历史记录。未提交、推送、发布或启动额外 agent/服务。

## 5) 浏览器级联调（真实 Chrome）

### 下载模块离线回归（2026-11-26，点击未决与完成事件先到）

```bash
node --check qa/browser_e2e_downloads.mjs
node --check qa/browser_e2e_downloads.test.mjs
node --unhandled-rejections=strict --test --test-name-pattern='离线下载点击等待' qa/browser_e2e_downloads.test.mjs
node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs
```

本步新增 **7 项**受控 CDP 回归，补齐已有“点击返回后完成事件到达”的相反顺序：
实际 GUID 文件与匹配完成事件先到达，`click()` 的 Promise 仍未决。定向 **7 项**与
完整下载模块 **141 项**通过，均无失败、无取消、无跳过；7 项及历史 134 项已包含在
141 项中，不重复相加。严格未处理拒绝模式通过，未启动 Chrome 或服务。

- 三项分别解除点击为 `true`、`false` 或拒绝：完成事件不能使入口提前成功，仍保留
  总超时与三个订阅；仅 `true` 返回实际解析结果，`false` 失败，拒绝保留原始 Error。
- 四项覆盖总超时/断连 × 点击迟到成功/失败。保持点击未决就确认入口独立拒绝、
  错误原因正确、总超时与三个订阅恰好各清理一次，再处理迟到点击与迟到下载事件。
  核对最先终态不变、零重复点击/设置命令、零重复清理，并跨事件循环检查未处理拒绝。
- 现有 `completed` / `clicked` / `settled` 护栏与 `.catch(fail)` 已满足这些场景，
  新用例首次实跑即通过；本步**只补回归，不修改实现，不声称修复产品缺陷**。
  下载入口结束不强制取消底层点击求值或 CDP 命令；真实客户端自带的 60 秒命令
  计时器不在本步替身零残留保证内。
- 经 [受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，
  全部 QA Python **104 项**、研究 pytest **121 项**、隔离 unittest **同一套 121 项**
  及四类内嵌算式自检通过；研究源码与测试本步未改，研究两种运行方式不相加。
  临时目录仅为 `qa/.browser-download-test-*`、`research/.offline-checks-*`，自动清理；
  关闭 Python 字节码、pytest 根缓存与第三方插件自动加载。
- 仅修改下载测试、本 README 与 `research/HANDOFF.md`；未改后端、契约、架构或 BYOK。
  未验证真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装包、系统凭据、
  真实供应商或真人研究；离线通过不替代这些验收，泳道整体保持 `continue`。

### 历史：下载模块离线回归（2026-11-26，下载设置未决终态）

以下“本步”仅指此前设置等待小步；134 项为历史计数，已包含在当前 141 项中，不相加。

```bash
node --check qa/browser_e2e_downloads.mjs
node --check qa/browser_e2e_downloads.test.mjs
node --unhandled-rejections=strict --test --test-name-pattern='离线下载设置等待' qa/browser_e2e_downloads.test.mjs
node --unhandled-rejections=strict --test qa/browser_e2e_downloads.test.mjs
```

本步只补 **4 项**受控 CDP 回归，覆盖 `Browser.setDownloadBehavior` 尚未返回时，
总超时/断连 × 命令迟到成功/失败。定向 **4 项**与完整下载模块 **134 项**通过，
均无失败、无取消、无跳过；4 项及历史 130 项已包含在 134 项中，不重复相加。
两项 Node 语法检查通过，严格未处理拒绝模式下的回归通过，未启动 Chrome 或服务。

- 用未决 Promise 保证故障发生在下载设置命令已发出但尚未返回的阶段；先断言零点击、
  总超时和三个订阅仍有效、入口未结束，再触发受控总超时或 `Disconnected`。
- 不解除设置命令就检查入口已经失败、错误类型与原因正确、计时器和三个订阅已清理；
  随后分别迟到成功/失败，跨过事件循环检查点，并主动投递迟到超时/断连/下载事件。
  固定零点击、仅一次设置命令、原始终态错误不被覆盖、零资源残留及清理幂等。
- 现有实现的 `settled` 检查与 `.catch(fail)` 已满足这些场景；本步**不修改实现，
  不声称发现或修复产品缺陷**。未决命令的底层操作不会被本函数强制取消，替身退订
  与总超时清理也不等于取消真实 CDP 客户端内部的命令等待。
- 经 [受限目录联合验证包装](../research/HANDOFF.md#可复现的受限目录联合验证)，
  全部 QA Python **104 项**、研究 pytest **121 项**、隔离 unittest **同一套 121 项**
  及四类内嵌算式自检通过。研究源码/测试本步未改，研究两种运行方式不重复相加。
  临时数据只在 `qa/.browser-download-test-*`、`research/.offline-checks-*` 内创建并清理，
  关闭 Python 字节码、pytest 根缓存与第三方插件自动加载。
- 本步仅修改本 README、下载测试及 `research/HANDOFF.md`；未改后端、统计、契约、
  架构或 BYOK。未验证真实 API/Worker/PostgreSQL、Chrome/Tauri、原生保存、安装包、
  系统凭据、真实供应商或真人研究；离线通过不替代这些验收。泳道保持 `continue`，
  下一小步见 [最新交接](../research/HANDOFF.md)。

### 历史：下载模块离线回归（2026-11-26，订阅初始化清理）

以下“本步”仅指此前订阅清理小步；130 项为历史计数，已包含在设置等待小步的 134 项中，不相加。

```bash
node --check qa/browser_e2e_downloads.mjs
node --check qa/browser_e2e_downloads.test.mjs
node --test --test-name-pattern='离线下载订阅' qa/browser_e2e_downloads.test.mjs
node --test qa/browser_e2e_downloads.test.mjs
```

本步新增 **3 项**受控 CDP 回归，逐一注入三个 `cdp.on()` 的同步失败；定向 **3 项**与
完整下载模块 **130 项**通过，均无失败、无取消、无跳过。3 项及历史时间回归 16 项
均已包含在 130 项中，不重复相加。两项 Node 语法检查通过，未启动 Chrome 或服务。

- `downloadJson()` 的订阅初始化与后续调度置于局部 `try/catch`，同步异常走原有
  `fail()` / `finish()`，立即清除总超时并依次退订已经成功返回句柄的订阅。
  保留原始 Error 对象；失败后不再注册后续事件，不发送下载设置命令，也不点击 UI。
- 回归使用受控计时器，断言建立且恰好清除本次计时器、已建订阅各退订一次、零残留
  处理器、零 CDP 命令及零点击；失败后主动投递迟到超时/断连/下载事件，不重复清理。
  原实现已不点击 UI，本步修复的是资源残留，不把禁止点击称为新发现的缺陷。
- 开发时先运行新增 3 项，旧实现实测 **3 failed、0 passed**：三个位置均残留计时器，
  第二、第三个位置分别残留一个、两个订阅；修复前失败只记过程，不列入终态 checks。
- 经 `research/HANDOFF.md` 的受限目录联合包装，全部 QA Python **104 项**、研究 pytest
  **121 项**、隔离 unittest **同一套 121 项**及四类内嵌算式自检通过，研究计数不相加。
  临时数据仅在 `qa/.browser-download-test-*`、`research/.offline-checks-*` 内创建并清理；
  关闭 Python 字节码、pytest 根缓存与第三方插件自动加载。
- 本步不改 `captureApiJson()`、时间校验器、浏览器业务接线、Python 入口、统计源码、
  后端、契约或 BYOK。未验证退订函数自身抛错、注册后抛错且未返回句柄等非当前客户端
  契约；不将本步扩大为任意 CDP 客户端异常的全面清理保证。
- 未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、安装包、真实供应商或真人研究；
  离线替身通过不能替代这些验收。泳道整体保持 `continue`，下一小步见
  [最新交接](../research/HANDOFF.md)。

### 历史：下载模块离线回归（2026-11-26，时间严格性）

以下“本步”仅指此前时间严格性小步；127 项为历史计数，已包含在当前 130 项中，不相加。

```bash
node --check qa/browser_e2e_downloads.mjs
node --check qa/browser_e2e_downloads.test.mjs
node --test --test-name-pattern='离线(报告|历史)时间' qa/browser_e2e_downloads.test.mjs
node --test qa/browser_e2e_downloads.test.mjs
```

本步实测新增时间回归 **16 项通过**，完整下载模块 **127 项通过**，均无失败、无取消、
无跳过；16 项已包含在 127 项中，不重复相加。两项语法检查通过，未启动 Chrome 或服务。

- 报告与历史下载共用的 `timestamp()` 先核对原始本地年月日、Gregorian 闰年、时分秒
  和时区偏移，再解析瞬间；拒绝非法日期自动归一化、`24:00:00`、闰秒及越界偏移。
- 保留既有四位年份（含 `0000`）、大写 `T`/`Z`、带秒、`Z` 或 `±HH:MM` 时区和
  任意位小数；不扩大为其他 ISO 格式，也不声称完整 RFC3339 实现。必须整串匹配，
  不接受尾随换行或前导空白。合法等价偏移、跨日/跨年时区换算仍通过。
- 下载窗口要求有序安全整数毫秒，与真实调用方的 `Date.now()` 一致。继续允许开始前
  一秒至结束后一秒的闭区间；解析仅取前三位小数，另查剩余非零尾数，防止上界外
  不足一毫秒被 `Date.parse` 截断后误接受。前 Unix epoch 的边界也有回归。
- 报告时间变异同步真实响应替身，非法日历/时钟使用宽窗口，避免仅被其他一致性或
  旧文件检查挡住；正例保留合法闰年、长小数、零尾数及两端边界。全部数据均为合成输入。
- 开发过程先以旧实现运行新增回归，实测 **8 项失败、8 项通过**，确认日历、时钟、
  亚毫秒上界和窗口类型漏检。非法时区偏移原本已拒绝，不将其称为新发现的漏检；
  修复前失败仅记过程，不列入最终 checks。
- 经 `research/HANDOFF.md` 的受限目录联合包装，全部 QA Python **104 项**、研究 pytest
  **121 项**、隔离 unittest **同一套 121 项**及四类内嵌算式自检通过。临时数据只在
  `qa/.browser-download-test-*`、`research/.offline-checks-*` 内创建并自动清理，关闭
  Python 字节码、pytest 根缓存及第三方插件自动加载。
- 本步不改 CDP 生命周期、浏览器业务接线、Python 入口、统计算法、后端或契约；
  未运行真实 API/Worker/PostgreSQL、Chrome/Tauri、真实供应商或真人研究。
  离线替身通过不能替代在线、产品或研究验收，泳道整体保持 `continue`。

### 历史：下载模块离线回归（2026-11-26，API 观察生命周期）

以下“本次”仅指此前生命周期小步；111 项是历史计数，已包含在当前 127 项中，不相加。

```bash
node --check qa/browser_e2e_downloads.mjs
node --check qa/browser_e2e_downloads.test.mjs
node --test qa/browser_e2e_downloads.test.mjs
```

本次最终源码实测 **111 项通过，无失败、无取消、无跳过**，两项语法检查通过。
原有 101 项之外新增 10 项生命周期回归，使用受控 CDP 替身，不启动 Chrome 或服务。

- `captureApiJson` 只观察真实页面网络事件，不启用 Fetch 拦截，不替换请求或响应。
  必须等响应体解析和触发动作均完成，才返回原有 `{ json, triggerResult }`。
- 总超时与事件订阅覆盖整个等待过程，响应体先完成后仍拒绝断连或第二个匹配响应；
  触发动作卡住时不会因响应体成功而失去超时保护，重复完成事件不重复读取响应体。
- 成功或失败后统一清理计时器和订阅，消费迟到的触发动作/响应体拒绝；部分订阅失败时
  清理已建订阅且不触发 UI。超时仅结束本函数的观察与等待，不强制取消底层操作。
- 临时下载文件仅在本副本 `qa/.browser-download-test-*` 创建并自动清理。
  本次另经 `research/HANDOFF.md` 的受限目录包装重新通过 QA Python 51 项、研究 pytest
  121 项、隔离 unittest 同一套 121 项及四类内嵌算式自检；研究通过数不重复相加。
- 本次未执行真实 API/Worker/PostgreSQL、Chrome 下载、Tauri 原生保存、安装包、真实
  供应商或真人研究验收；离线通过不代表这些流程通过。

### 在线运行（本次未执行）

```bash
# 终端 1：桌面应用已启动（Tauri 壳 → supervisor 同源服务 UI 与 /api/v1），
#         或开发期用 `pnpm --dir apps/desktop tauri dev` 的全栈模式
# 终端 2（QA 用普通 Chrome 驱动，脚本会自带 live 模式覆盖，见脚本头注释）
node qa/browser_e2e.mjs http://127.0.0.1:48080           # 鼠标驱动全流程
node qa/browser_keyboard_a11y.mjs http://127.0.0.1:48080 # 键盘为主，含 DOM 点击；非完整纯键盘证明
```

> 浏览器联调现跑在**桌面应用**上（Tauri 壳 → supervisor 同源服务 UI 与 `/api/v1`，
> 默认端口 48080，实际端口以 `<数据目录>/runtime.json` 为准）。QA 用普通 Chrome 驱动，
> 因此两个脚本都会用 init 脚本补上壳内标记（`window.__TAURI_INTERNAL__`）并写入 live
> 设置覆盖——否则受保护页的 GuardFallback 会让 `bootstrapSettings()` 来不及跑，
> `auth.init()` 按 mock 默认值发请求而被弹回登录页。
> 旧的 compose 同源路线（nginx 反代、`8080`）随 Docker 停用已退役；Vue 版 dev 代理
> （`5173`）亦随 apps/web 下线停用。

需要本机有 Chrome（默认取 `C:\Program Files\Google\Chrome\Application\chrome.exe`，
可用 `QA_CHROME` 覆盖）与空闲的 CDP 端口（`QA_CDP_PORT`；两个脚本默认用不同端口
9333 / 9444，可同时跑）。脚本用 Node 内置 `WebSocket` 直连 CDP，
**不依赖 playwright/puppeteer**。

`browser_keyboard_a11y.mjs` 以 `Input.dispatchKeyEvent`（Tab / Enter / Ctrl+Enter / char）
为主，但仍有通过 DOM `.click()` 完成的步骤，因此不是完整纯键盘证明。
`navigator.mediaDevices.getUserMedia` 在页面加载前默认被替换成计数桩（`--mic-mode deny`，用于验证无麦克风权限下的降级与上传路径；需要验证本地录音与 TTS/麦克风互斥时可传 `--mic-mode fake`），这不替代真实硬件声卡或读屏验收。

## 注意事项

- **Worker 必须唯一**：故障注入（超时/错引）靠替换 Worker 实现，若同时有别的
  Worker 在跑，作业会被它抢走，故障场景就会「假通过」。脚本会自行管理 Worker
  生命周期；手工跑的时候先确认没有其他 `python -m career_sim.worker`。
- **邀请码机制已移除**（t14）：注册开放，账号名唯一约束即全部准入控制；脚本经
  `POST /api/v1/auth/register` 自建账号。
- 本次不新增第三方依赖；入口 HTTP 与 CLI help 使用标准库。离线入口测试及在线查库/
  故障注入仍依赖已有平台包（如 Pydantic、SQLAlchemy），浏览器脚本另需 Node 与 Chrome。
