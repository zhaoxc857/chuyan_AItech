[前文省略，请按需读取完整文件]
cted）；镜像作答的 MockJudge 等级均为默认 4。这些结果刻画当前责任边界，不是实际供应商错分或专家评分真值。
开发过程：首次复现因最小内存包缺 scenarioStableKey 报 KeyError；核对 ReleasePack 后补入两个业务键，复现和定向 21 项测试通过。这些开发期结果未列入终态 checks。
本次终态实测：全部文件定稿后，完整 content unittest 共 70 项通过（46.682 秒）；发布 CLI 的九组样例、24 条负例、golden fixture 和 digest 检查通过，digest 仍为 sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58。Windows 空白检查通过；最终 Git 状态仅上述三个 content 文件修改，无暂存内容。
保留边界：冻结部件、原九组样例、草稿 JSON、catalog、校验器、contracts 及生产 services 均未修改；未访问数据库或外部供应商，未使用真实用户作答，未启动子 agent 或长期服务，未暂存、提交、推送或改写 Git 历史。


## 2026-11-26T17:25:28+00:00 · [frontend-desktop] 已验证并写回

写回文件（3）：apps/desktop/README.md, apps/desktop/package.json, apps/desktop/scripts/tests/browser-report-evidence.test.mjs

## 源码实现
仅变更以下三个文件：
- `apps/desktop/scripts/tests/browser-report-evidence.test.mjs`：新增四个业务场景。
- `apps/desktop/package.json`：新增 `test:browser:evidence`，先重新构建再运行真实 Chrome 测试。
- `apps/desktop/README.md`：说明入口、覆盖范围、隔离清理和未验收边界。

覆盖内容：
1. 原文延迟时保留短引、显示加载态且不提供定位；加载后验证同一指标的多条重复引用、Unicode 双层非零码点偏移、高亮前后及完整原文、唯一 aria-controls 与 tabIndex=-1。鼠标和键盘激活前目标必须位于视口外，激活后正确 mark 必须进入视口并获得焦点；覆盖 Tab、Enter 和空格。
2. 短引码点或句段全局偏移失配时保留引用及准确原因，不生成错误定位入口，其他有效证据不受影响。
3. 旧回执缺少句段偏移且原文存在重复句段时拒绝猜测首次位置。
4. 引用轮次网络失败时保留报告与短引，不自动重试；明确点击重试后恢复原文及定位，不重新读取报告或触发导出、写操作。

## 调试经过
首轮构建成功，两个防护场景通过，但两个正向场景在键盘激活后等待焦点超时。补全测试发送的 CDP 字符按键事件后通过，并进一步加入激活前目标必须在视口外的断言。未替换生产定位回调、焦点或滚动 API，未修改生产组件，也不宣称修复了生产缺陷。中途失败不列入终态 checks。

## 本次终态实测
- 重新构建后的浏览器入口通过：四个业务场景，Node test 5/5（含一个父测试），无失败或跳过。
- 完整 verify 通过：lint、typecheck、95/95 离线测试、130 对浅深主题对比度及静态生产构建。
- 已检查已跟踪改动和新增测试的空白，均通过。
- 范围审计确认仅上述三个文件变更；新增测试仍未跟踪。无 report-browser-* 临时目录残留，浏览器退出与短时服务关闭由公共驱动清理钩子完成。
- 未暂存、提交、推送或对外发布；未启动额外 agent，未访问真实数据库、供应商或用户凭据。

## 历史与未验证边界
既有练习、报告导出和历史导出的浏览器套件本步未复跑，其历史记录不计作本次通过。当前证据仅限真实 Chrome 加合成 API；650ms 静默观察是有界检查，滚动使用真实减少动态效果偏好，不验收默认平滑动画。
未完成真实 API/Worker/PostgreSQL、完整训练—评分—报告—历史链路、真实 BYOK Actor/Judge、StrictMode、全部证据负例或完整无障碍审计，也未验收 Tauri 原生保存、当前安装包、异常退出恢复、升级及干净机器。专家审核、研究审批和量表有效性不由这些工程测试证明。


## 2026-11-26T17:30:09+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- `qa/e2e_joint_acceptance.py:803`：成长响应须为 HTTP 200 对象；新账号单次练习只能返回空数组趋势，游标可省略或严格为 null。
- 完整且无脚本降级时，基线绑定当前会话与当前报告；其他合法质量/降级组合要求基线字段存在且严格为 null。
- 不可比原因精确匹配当前 C01 练习的质量与降级状态，拒绝缺失、重复、错误原因和其他会话；双原因顺序不受限制。
- `qa/test_e2e_joint_harness.py:436`：新增 7 个测试方法，覆盖六类合法组合、仅末轮降级、错误 HTTP、畸形载荷、假值类型、错绑基线和伪造趋势；每例核对一次成长 GET、零连接残留及会话/账号两次删除。

## 本次实测
- 修复前最初 7 个方法产生 96 条失败记录、1 条错误记录，包含子测试及旧检查名称与新失败分类不一致的影响，不是 97 个独立缺陷；仅作为开发过程记录，不列入 checks。
- 定稿后入口 51 项、全部 QA 88 项通过，无失败、无跳过。
- 研究 pytest 与隔离 unittest 各通过同一套 121 项，不重复累计；α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过。
- Windows 兼容空白检查与范围审计通过：仅修改四个 qa/research 文件，无未跟踪文件、测试数据库、缓存或临时残留。

## 历史与边界
历史入口 44 项/QA 81 项已包含在本次回归中，不能相加；下载模块历史 111 项本次未重跑。本步未修改统计算法、后端、契约、架构或 BYOK，未使用真实数据库、真人数据或付费供应商，未启动服务或额外 agent，未提交、推送或对外发布。


## 2026-11-26T17:31:01+00:00 · [backend-byok] 已验证并写回

写回文件（4）：services/platform/src/career_sim/worker/handlers.py, services/platform/tests/test_async_writeback_pg.py, services/platform/tests/test_dispatch_consent.py, services/platform/tests/test_worker_handlers.py

## 已完成实现
- Judge 派发前比较提交快照与发布内容的完整 `provider_profile`。不一致时以不可重试的 `provider_profile_mismatch` 终止，不调用供应商、不自动切换模型。
- Judge 返回后，在证据处理及成功样本写入前，校验 snapshot、scenario、request key、完整 JudgeConfig 与 issued criteria。身份不匹配按不可重试的 `invalid_output` 处理，不写成功样本、不生成默认分或报告。
- 新增 21 项参数化回归，覆盖发布配置或快照配置漂移、缺失冻结配置、响应身份错误及正常独立 Judge 配置。
- 修正两处 PostgreSQL 测试快照构造，使其冻结完整发布配置；未执行 PostgreSQL 测试。

## 复现与终态验证
- 修复前新增回归为 20 项失败、1 项通过，证实原实现会派发漂移配置并接受身份错误的响应；这些复现失败不列入终态 checks。
- 修复后新增 21 项定向回归全部通过。
- mypy：71 个源文件检查通过。
- 非 PostgreSQL 后端全套：855 passed、181 deselected，耗时 230.97 秒；未选中的用例不计为通过。
- 四个变更文件的 Ruff 检查通过，Windows 兼容空白检查通过。
- 最后一次 Git 状态确认仅修改 `services/platform` 下四个文件，共 138 行新增、2 行删除。

## 验证边界
- 新增行为使用内存 SQLite、合成数据和离线供应商替身验证，没有读取真实密钥或发出真实模型请求。
- 未验证 PostgreSQL、Windows 原生凭据、真实供应商、安装包或研究效果。
- 内部响应元数据校验不等于真实供应商模型执行或回执验收；真实 BYOK 训练与评分链路仍未完成。


## 2026-11-26T17:34:39+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-report-evidence.test.mjs

## 源码实现
仅修改两个文件：
- `apps/desktop/scripts/tests/browser-report-evidence.test.mjs:261`：新增五个场景。两个正向场景分别仅保留确认标记或确认时间，在完整句段唯一、短引重复且句段无偏移时，验证正确高亮、鼠标及键盘激活、真实滚动和焦点。期望位置按合成文本构造顺序独立计算，不复制生产匹配算法。
- 三个拒绝场景覆盖已确认的非学生角色、学生明确未确认且无确认时间、学生两种确认信息均缺省。核对短引与报告保留、准确拒绝原因、无错误高亮或定位入口、其他证据仍可定位，且不自动重取。
- `apps/desktop/README.md:492`：更新九个业务场景的覆盖、计数与验收边界。
- 未复现生产缺陷，未修改业务组件、公共驱动、依赖或其他浏览器套件。

## 本次终态实测
- `test:browser:evidence` 重新构建后通过：九个业务场景，Node test 10/10（含一个父测试），无失败、无跳过。
- 完整 `verify` 通过：lint、TypeScript、95/95 离线测试、130 对浅深主题对比度与静态生产构建。
- Windows 兼容空白检查通过；范围审计确认仅上述两个文件变化，未残留 report-browser-* 临时目录。
- 本次各项验证首次运行均通过，没有中途失败需转述。

## 历史记录与未验证边界
原有四个证据场景本次已随扩展套件复跑；练习恢复、报告导出和历史导出的其他浏览器套件本次未复跑，不继承其历史结论。
本次仅验证真实 Chrome、生产 React/DOM 与合成 API，不代表真实 API/Worker/PostgreSQL、完整训练闭环、真实模型、StrictMode、全部证据负例或完整无障碍验收。Tauri 原生保存、安装包、异常退出恢复、升级与干净机器仍未验证。
未使用真实用户数据、数据库、供应商或凭据；未提交、推送、发布或启动额外 agent、后台守护进程或长期服务。


## 2026-11-26T17:38:22+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 实现与范围
- `content/tools/validate_content.py`：逐项建立 expected.criteria 索引，发现重复 code 即报错并返回；不按数组顺序选择结论，不继续候选 Schema、证据或维度复算，也不生成可消费成功说明。
- `content/tests/test_validate_content.py`：新增 5 个测试方法，覆盖全部绑定指标的相同项重复、等级和状态冲突的两种排列、候选拒收声明不能掩盖预期歧义，以及有无候选时单个唯一指标引用不同作答证据的合法结构。
- `content/negative/cases.json`：新增 3 条负例，总数为 27；通过整体替换首项避免既有 copy 变异共用对象影响冲突构造。
- `content/README.md` 与 `content/reviews/c01-source-review-2026-11-26.md`：同步记录唯一性边界、测试覆盖和 D1.1 专家待决事项。

## 定稿后实测
- 全部内容 unittest：75 项通过，耗时 45.919 秒。
- 发布 CLI：9 组冻结样例通过，27 条负例全部命中预期错误，组装发布包与 contracts golden 完全一致。
- 正式 digest 保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查通过。Git 状态及 Python 集合断言确认恰为上述 5 个 content/ 文件，合计新增 203 行、删除 8 行；无未跟踪文件、无暂存变更，冻结 C01、草稿 JSON、catalog、契约及生产源码均未改动。

## 开发期记录与结论限制
- 修改前已复现三类重复输入被末项覆盖并错误标记为可消费；旧函数敏感性核验产生 16 个预期失败断言或子例、0 个测试异常，合法多来源对照仍通过。
- 首次敏感性脚本因 mock 恢复 __code__ 报 TypeError；改用 try/finally 后核验成功。该中间脚本错误不列入终态 checks。
- 已核对来源中未定位到首轮与追问表现冲突时确定单个 D1.1 等级的明确规则。first_valid_primary 属于独立评审采样裁决，不能解释为学生首轮优先；本轮未制定首轮、末轮、最高或平均等级算法。
- 工程测试通过不等于专家语义评分审核、真人研究或跨版本等值证据。未提交、推送、发布，也未启动代理、长期服务或使用真实用户数据。


## 2026-11-26T17:46:53+00:00 · [frontend-desktop] 已验证并写回

写回文件（3）：apps/desktop/README.md, apps/desktop/package.json, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

源码交付仅涉及 apps/desktop 内三个文件：新增 scripts/tests/browser-byok-recovery.test.mjs，修改 package.json 和 README.md。覆盖 412 冲突后显式重读、使用最新 revision 和新幂等键再次保存且不重发 Key，以及网络失败后只读恢复、不猜测提交结果、不自动重复保存或测试。生产账号页、React 输入事件和 API 客户端真实执行，仅 API 响应为合成；未复现生产缺陷，因此未修改业务组件、公共驱动或依赖。首轮调试因测试误限定 role=alert 而超时，核对现有 Notice 的 role=status 后修正测试定位，此中间失败不列入 checks。最终重新构建后的浏览器回归 3/3 通过（两个业务场景及父测试，无跳过）；完整 verify 的 lint、类型检查、95/95 离线测试、130/130 对比度检查和 14 个静态页面构建全部通过。已分别检查已跟踪文件和新增文件空白；最终范围断言恰好为上述三个文件，account-browser-* 临时目录无残留。未提交、推送、发布，未访问真实 Key、供应商或业务数据库。


## 2026-11-26T17:49:19+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 本轮进展
- 新增导出投影比较：当前报告移除 snapshotId/releaseId 后，必须与导出移除 export 元数据后的内容一致；严格核对当前会话、报告关联、脱敏标志和固定培训用途声明。
- 保留字典键顺序无关、数组顺序有意义、同值整数与浮点数等价的语义，同时拒绝布尔/数值混同及非有限数值匹配。
- 消除诊断字符串对畸形声明字段的访问；新增 8 个测试方法，覆盖空壳、错绑、内容漂移、错误声明和异常形状，并核对后续重新登录、删除及连接释放。
- 开发期旧实现复现为 45 条 failures、13 条 errors，包含子用例和清理断言，不代表 58 个独立缺陷；未计入终态 checks。
- 文档定稿后实测：联合入口 59 项通过；包含该入口的全部 QA 96 项通过，两者不相加。研究 pytest 与隔离 unittest 分别通过同一套 121 项，不计为 242 项；metrics 内嵌算式自检通过。
- 最终审计通过：Windows 兼容空白、文件末尾换行、四文件修改范围、未跟踪文件及指定临时残留检查均无异常。


## 2026-11-26T17:53:22+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 实现
- `content/tools/validate_content.py:677`：将拒收声明字典推导改为逐项检查；同一 code 重复即报错并返回，即使原因和说明完全相同也拒绝。不选择首项或末项，不继续证据源索引、候选 Schema/证据检查、维度复算或成功说明生成。
- `content/tests/test_validate_content.py:222`：新增 5 个方法，覆盖两份冻结拒收样例的相同项重复、冲突原因两种顺序、无候选重复、不同 code 使用相同或不同原因的合法对照，以及拒收声明不能豁免其他指标证据的隔离检查。
- `content/negative/cases.json:146`：新增相同声明、正确原因在末项的冲突、错误原因在末项的冲突三条负例，负例总数由 27 增为 30。
- `content/README.md:238` 与 `content/reviews/c01-source-review-2026-11-26.md:323`：补充实现边界、开发证据与交接说明，当前校验器共 39 个测试方法，全部内容共 80 个。

## 开发期证据（不列入 checks）
修复前真实调用证明：相同声明、错误原因在前且正确原因在后的冲突声明、无候选重复均零错误放行；错误原因在末项时则报原有原因矛盾，未识别重复本身。新增回归在旧实现下产生 16 个重复声明子例失败、0 个测试异常，合法多指标与证据隔离对照仍通过。修复后开发期定向 5 项通过。

## 定稿后实测
- 全部 80 项内容测试通过，耗时 56.053 秒。
- 发布 CLI 通过：9 组冻结样例、30 条负例均符合预期，组装发布包与 contracts golden 完全一致。
- 发布摘要保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查通过；Git 集合断言确认恰好修改上述 5 个 content 文件，无暂存或未跟踪文件。冻结 C01、catalog、草稿、contracts 和生产服务目录均无差异。
- 未访问数据库、供应商或真实作答，未启动 agent/长期服务，未暂存、提交、推送或对外发布。


## 2026-11-26T17:54:59+00:00 · [backend-byok] 已验证并写回

写回文件（3）：services/platform/src/career_sim/usecases/evaluation.py, services/platform/src/career_sim/worker/handlers.py, services/platform/tests/test_dispatch_consent.py

## 实现
- `services/platform/src/career_sim/worker/handlers.py:490`：Judge 派发前深拷贝完整 provider profile；成功、超时、重试耗尽及异常输出的写回路径均重新比较当前快照、当前发布配置和派发副本。配置漂移返回不可重试的 `provider_profile_mismatch`，不写入晚到样本、不创建报告；Worker 按既有机制终结作业并将会话收口为 `SCORE_FAILED`。
- 同时修改快照和发布配置也无法绕过在途检查；授权、主体、会话及租约围栏仍先行执行。
- `services/platform/src/career_sim/usecases/evaluation.py:281`：在采样等待、裁决、追加复评和报告发布之前比较快照与发布 provider profile；不一致走既有永久失败路径。
- `services/platform/tests/test_dispatch_consent.py:540`：新增 81 项离线回归，覆盖五个 Judge 配置字段、三类在途漂移目标、四种供应商结果，以及采样未就绪/已就绪的报告阶段和正常发布对照。使用合成作答、SQLite 与离线供应商替身。

## 调试与验证边界
- 修复前，新回归中 80 项失败、正常发布对照通过，复现晚到结果仍入库、超时继续重试或报告继续发布的旧行为。
- 中途类型检查发现返回类型调整后的两处显式返回问题，已修复；最终 71 个源码文件类型检查通过。
- 从仓库根直接运行未限定路径的测试命令，额外收集了调度器测试，结果为 **7 failed、1261 passed、181 deselected**；7 项失败均在 `tools/claude-continuity`。未修改这些范围外文件，也未将该次结果计为后端验收通过。随后显式指定后端 pytest 配置和测试目录，后端非 PostgreSQL 全套通过。
- 最终 Git 状态仅包含上述 3 个允许目录内文件：200 行新增、4 行删除；未提交、推送或发布。


## 2026-11-26T18:03:15+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 变更
仅修改两个已有文件：
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs`
- `apps/desktop/README.md`

新增两个删除恢复业务场景：
1. 危险确认取消不发请求、焦点返回触发按钮；确认删除遇到 412 后不自动重试；手动读取遇到 503 后仍需再次明确读取；恢复最新配置后重新确认删除，使用最新 If-Match 和新的幂等键；只有收到 204 才显示删除成功。
2. 删除网络失败后不猜测结果；仅在用户明确读取后恢复空配置，不重复删除，也不把 GET 空配置冒充删除成功回执。

按场景限制 GET/PUT 或 GET/DELETE，检查删除无正文、等待期间禁止重复操作，并在每次 650ms 观察窗口内核对无自动写入或重读；拒绝连接测试、训练、评分等非授权 API。

## 最终验证
- BYOK 浏览器套件从最终源码重新构建后通过：四个业务场景，包含父节点共 5/5 测试通过，零失败、取消或跳过。
- 完整 verify 通过：ESLint、TypeScript、95/95 离线 UI 测试、130/130 对比度检查、深色声明一致性及 Next.js 静态构建；静态生成 14/14。
- 最终范围断言包含暂存、未暂存及未跟踪文件，确认只有上述两个文件变更；无 account-browser-* 临时目录残留。
- Windows CRLF 兼容空白检查通过。

## 调试记录与边界
首轮新增测试误检查原生 required 属性而失败；核对 Field 后改为断言现有 aria-required 语义。该问题是测试假设错误，不是删除恢复生产缺陷，也不证明原生必填约束已覆盖。未修改 ByokSettings、API 客户端、公共组件或公共驱动。

本次使用真实 Chrome/React 与合成 API，不涉及真实 Key、供应商、Windows 凭据管理器或业务数据库。其他浏览器套件本轮未复跑，不继承其历史通过结论。未提交、推送或发布。


## 2026-11-26T18:04:52+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 源码实现
- `content/tools/validate_content.py:684`：在拒收声明唯一性检查后、证据源索引前读取候选；存在拒收声明但 `judgeCandidate` 缺省或为 null 时立即报错返回，不建立证据索引、不检查候选 Schema、不复算维度、不生成可消费说明。保留既有重复声明检查的优先级。
- `content/tests/test_validate_content.py:316`：新增 5 个测试方法，覆盖候选缺省、显式 null、合成快照外证据拒收、无拒收声明时的可选候选兼容性，以及冻结候选继续走真实 Schema 和拒收核验。兼容性对照包含 7 组样例的 28 个子例。
- `content/negative/cases.json:178`：新增 3 条 CLI 负例，负例由 30 条增至 33 条。
- `content/README.md:248`、`content/reviews/c01-source-review-2026-11-26.md:359`：记录缺陷、修复、证据边界及后续入口；当前校验器 44 个测试方法，全部内容 85 个测试方法。

## 本次终态实测
以下结果均在代码与说明定稿后取得，此后未继续修改文件：
- 全部内容 unittest：85 项通过，耗时 54.881 秒，无失败或测试异常。
- 发布 CLI：Schema、digest、引用、阶段图、轮次上限、隐藏判据隔离、评分复算及角色计数通过；9 组冻结样例通过，33 条负例全部命中预期错误，组装发布包与 contracts golden 完全一致。
- 发布摘要保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查通过；Git 审计确认恰有上述 5 个 content/ 文件的未暂存修改，无暂存项或未跟踪文件。冻结部件、9 组原样例、catalog、草稿 JSON、contracts、生产代码及根交接文档均无差异。

## 开发期与历史证据区分
- 修复前，两份冻结拒收样例分别删除或置空候选，四种输入均零错误并生成可消费说明，已实际复现漏检。
- 新增测试先于修复运行，产生 6 个预期失败子例，正向对照仍通过；修复后新旧拒收声明测试类合跑 10 项通过。这些属于开发期验证，不列入终态 checks。
- 历史 80 项测试、30 条负例通过记录没有被当成本次终态证据。

## 授权与验收边界
仅在允许的 content/ 目录写入；未提交、推送、发布，未启动子 agent、后台守护进程或长期服务，未访问数据库、真实用户数据、外部供应商或密钥。没有修改 BYOK 边界、评分契约、原因枚举、候选裁决或 D1.1 多轮等级合并规则。
本次只验证缺少候选的引用语义，不代表完整声明结构、code/reason 合法性、全部拒收原因语义或真实评分质量已验收。


## 2026-11-26T18:06:31+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 实现
- export 元数据必须且只能包含 deidentified、notice、exportedAt、excludes，保留严格脱敏标志、固定培训用途声明及原有报告投影比较。
- excludes 必须完整包含四项唯一已知字符串，顺序无关；先检查形状再构造集合，畸形嵌套项不会因此中断后续清理。四项齐全要求依据当前后端固定政策，比通用 Schema 的 minItems: 3 更严格。
- 导出请求前后分别采样 UTC 时间，允许窗口两端各一秒容差，拒绝本机时钟倒退。检查真实日历、偏移和至多六位小数，不支持闰秒或超过微秒精度，不宣称完整 RFC3339 实现。
- 新增八个测试方法，覆盖缺失/多余字段、排除项错误、无效/陈旧/超前时间、等价时区、微秒边界、时钟倒退和三种报告质量；补强长度恰为四的嵌套 list/dict 负例，继续核对重登录、两次删除及零连接残留。

## 实测
- 联合入口：67 项通过，无失败、无跳过。
- 定稿后全部 QA：104 项通过，无失败、无跳过；已包含上述 67 项，不能相加。
- 研究 pytest：121 passed；隔离 unittest：同一套 121 项通过，不重复相加。
- α、ICC、简化 ANCOVA、覆盖率/拒收率四类内嵌算式自检通过，不是测量有效性证据。
- Windows 兼容空白检查通过。只读审计确认恰好修改两个 QA 源码文件、qa/README.md、research/HANDOFF.md；无未跟踪文件、QA/research 缓存或临时沙箱残留，也未创建根 .local/verification。

## 开发过程记录
修复前早期版本的八个新方法实际产生 70 条 failures、0 errors、0 skipped；计数包含 subTest，不是 70 个独立缺陷。之后又加强了同一组方法的负例，故该计数不是最终全部子用例的修复前总数。过程失败未列入终态 checks。

未改后端、契约、research/metrics.py、BYOK、CLI 目标护栏或 Worker 生命周期，未新增依赖。


## 2026-11-26T18:14:01+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码与文档
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:190`：新增首次读取恢复辅助断言，以及两个业务场景。连续 503 后，每次都需明确重新读取；成功前表单空白禁用，不误报安全存储不可用。网络失败后，通过显式读取区分安全存储不可用与可用空配置，并核对 Key 必填语义。
- 两个新增场景严格只读，禁止 CSRF 初始化、业务写入、连接测试和模型调用；核对错误替换/清除、无虚假成功及密码框空白。无自动请求采用 650ms 有界观察，不作无限期保证。
- `apps/desktop/README.md:545`：同步六场景说明、验证边界，并将先前删除恢复结果明确标为历史记录。
- 生产组件、API 客户端、公共浏览器驱动、依赖及脚本入口均未修改。

## 本次终态实测
- 文件定稿后 `pnpm --dir apps/desktop verify` 通过：ESLint、TypeScript、95/95 离线 UI 测试、130/130 对比度检查及静态构建全部成功。
- 随后重新构建并运行 BYOK 真实 Chrome 回归：六个业务场景全部通过，Node test 为 7/7（含一个父测试），无失败、取消或跳过，测试进程约 32.06 秒。
- Windows CRLF 空白检查通过。程序化核对暂存、未暂存及未跟踪文件：仅 README 与 BYOK 测试两个允许范围内文件有修改；无暂存或未跟踪文件；无 account-browser-* 临时目录残留。

## 历史与证据边界
- README 中其他套件及安装验收记录仍是历史记录；本次未复跑其他浏览器套件，不继承其通过结论。
- 本次使用合成响应与隔离 Chrome，未启动业务后端或数据库，未读取真实 Key、Windows 凭据或用户数据，未调用供应商或付费模型。
- 未启动子 agent、长期服务或后台守护进程，未提交、推送或对外发布。


## 2026-11-26T18:18:09+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 实现与开发期证据
- 修复前，删除 reason 或使用拼错字符串、null、数组、对象、布尔、数字，均可零错误通过并生成可消费说明。
- content/tools/validate_content.py:688 新增前置检查，通过现有 Schema 引擎直接引用 contracts/enums.json#/$defs/JudgeRejectionReason；不复制枚举、不自动纠正输入。非法原因立即返回，不进入证据索引、候选检查或维度复算，也不生成可消费说明。
- 新增 6 个测试方法，覆盖两份冻结拒收样例的非法值、原有门禁优先级，以及全部 9 个契约原因的值合法性。合法值对照在证据索引处主动停止，不将枚举合法等同于拒收语义成立。
- 新增 4 条 CLI 负例。校验器测试方法由 44 增至 50，全部内容测试由 85 增至 91，CLI 负例由 33 增至 37。
- 开发期先取得 41 个失败子例、0 个测试异常，再取得校验器 50 项通过；这些不是终态 checks。

## 定稿后的终态验证
- 全部内容 unittest：91 项通过，耗时 60.578 秒。
- 发布 CLI：37 条负例全部按预期报错，9 组原样例通过；Schema、digest、业务引用、阶段图、上限、可达性和隐藏判据隔离检查通过。
- 组装发布包与 contracts/fixtures/c01-release-pack.json 完全一致；实测 digest 为 sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58。
- Windows 空白检查通过。最终 Git 审计确认仅下述 5 个文件发生未暂存修改，无暂存项、无非忽略的未跟踪文件、无 content/ 外的跟踪文件修改。

## 修改文件
- content/tools/validate_content.py
- content/tests/test_validate_content.py
- content/negative/cases.json
- content/README.md
- content/reviews/c01-source-review-2026-11-26.md

冻结部件、9 组原样例、catalog、草稿 JSON、contracts 及生产代码未修改。本步没有访问数据库、供应商或真实用户数据，没有启动子 agent、长期服务，也没有提交、推送或对外发布。


## 2026-11-26T18:18:30+00:00 · [backend-byok] 已验证并写回

写回文件（4）：services/platform/src/career_sim/providers/profiles.py, services/platform/src/career_sim/usecases/evaluation.py, services/platform/src/career_sim/worker/handlers.py, services/platform/tests/test_dispatch_consent.py

## 实现
仅改动 `services/platform` 内 4 个文件：
1. 新增 `src/career_sim/providers/profiles.py`：对完整 profile 进行键排序的 JSON 序列化并计算 SHA-256；对象键顺序不影响指纹。
2. 修改 `src/career_sim/worker/handlers.py`：成功与失败采样均在 `AssessmentSample.parsed.providerProfileDigest` 保存服务端依据派发配置副本生成的指纹，不信任供应商返回值，也不改动供应商 raw_output 契约。
3. 修改 `src/career_sim/usecases/evaluation.py`：报告在等待、裁决、追加复评或发布前检查所有已终结样本的指纹。错配或外部样本缺指纹时永久失败，不混用旧样本、不因此自动追加付费复评。
4. 修改 `tests/test_dispatch_consent.py`：新增 46 项参数化回归，该文件现有 453 项测试；全部包含在最终通过的后端回归中。

## 兼容边界
仅当 profile 状态为 simulated、Actor/Judge/ASR 均为 mock、采样行 Judge 也是 mock，且指纹字段确实不存在时，允许历史样本继续消费。显式 null、空字符串或错误指纹均拒绝。复用既有 JSON 列，无新增迁移或依赖。

## 验证与中途修正
- 修复前新增的首批 19 项回归均失败，成功复现缺口。
- 中途完整定向测试出现 9 项旧断言失败：失败样本现在含服务端指纹，不再必为 parsed=None。已更新断言，同时保留不保存异常 raw_output、不接纳评分项的要求。
- Ruff 发现并修正测试文件的一处导入排序问题，随后重新执行最终质量门。
- 新增文件的空白检查曾遇到 Windows 子进程对 /dev/null 的路径解析问题；改由 Git Bash 调用后通过，未因此改动业务代码。
- 最终回归：982 passed，181 deselected；181 项为本次明确排除的 PostgreSQL 测试，不是已通过。
- 最终 mypy：72 个源文件无问题；4 个改动文件 Ruff 通过；已跟踪及新增文件空白检查通过。
- 最终范围核验：恰好 4 个预期文件，全部位于允许目录内。


## 2026-11-26T18:21:25+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/browser_e2e_downloads.mjs, qa/browser_e2e_downloads.test.mjs, research/HANDOFF.md

源码实现：qa/browser_e2e_downloads.mjs:169先验证原始日历、闰年、时分秒和时区偏移，再解析时间；保留四位年份、大写T/Z、带秒时区格式及任意位小数。窗口要求有序安全整数毫秒，保留前后各一秒闭区间，并检查亚毫秒非零尾数，防止上界外时间被截断后接受。qa/browser_e2e_downloads.test.mjs:404为两个公开校验器各增加8项测试。
开发过程：旧实现运行新增16项回归时，实测8项失败、8项通过；失败对应两类导出的非法日历、24:00:00、亚毫秒上界及非整数窗口漏检。非法时区偏移原本已拒绝，不称为新发现的漏洞；修复前失败不计入终态checks。
本次终态实测：两项Node语法检查通过；定向16项与完整下载模块127项通过，无失败、取消或跳过，16项已包含在127项中。全部QA Python 104项通过；research pytest与隔离unittest分别通过同一套121项，不重复相加；α、ICC、简化ANCOVA、覆盖率/拒收率内嵌算式自检通过。
文档与审计：已更新qa/README.md及research/HANDOFF.md，保留并明确标记历史结果。最终仅这两份文档和上述两个JS文件有改动；无暂存改动、未跟踪文件或所检查的临时目录/缓存残留，Windows兼容空白检查通过。未新增依赖、提交、推送、改写Git历史或启动额外agent/长期服务。


## 2026-11-26T18:30:04+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 源码实现
- `content/tools/validate_content.py:678` 在读取每条声明的 code 前检查对象类型；非对象报告零基项序号并立即返回，不进入证据索引、原因／候选 Schema 或维度复算，不生成成功说明。
- `content/tests/test_validate_content.py:222` 新增 5 个方法、62 个负向子例，覆盖全部非对象 JSON 类型、空／非空值、非法项位置及缺少候选的组合。
- 新增 5 条 CLI 负例；同步 README 和源码核对记录。共修改 content/ 下 5 个文件。

## 本轮实际验证
- 开发期：10 次真实入口复现均抛 AttributeError；新增回归在修复前产生 62 个异常子例，证实能捕获旧缺陷。这些预期红灯不列入终态 checks。
- 代码与文档定稿后：全部 96 个内容测试于 61.982 秒通过；42 条 CLI 负例均按预期拒收，9 组原样例通过，组装发布包与 contracts golden 完全一致。
- 冻结 digest 保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查通过；仅预期的 5 个 content/ 文件有未暂存修改，无暂存或未跟踪文件。冻结 C01、catalog、草稿 JSON、contracts、apps 和 services 均无差异。

## 历史与未验证边界
历史记录不代替本轮测试。此修复只验证单条声明的对象形状；未完成 code 类型／引用、完整样例结构、其他拒收原因语义、候选同码策略或 D1.1 多轮评分规则验收。


## 2026-11-26T18:32:08+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/browser_e2e_downloads.mjs, qa/browser_e2e_downloads.test.mjs, research/HANDOFF.md

## 源码实现
- `qa/browser_e2e_downloads.mjs:79`：三个事件订阅及后续异步调度增加局部 `try/catch`，同步异常交给既有 `fail()` / `finish()`，立即清除总超时并退订已经成功建立的订阅，保留原始 Error 对象。
- `qa/browser_e2e_downloads.test.mjs:189`：新增三个顶层回归，分别模拟第 1、2、3 个订阅失败；核对清理对象、次数、顺序、零命令、零点击及迟到回调后的幂等行为。
- 更新 `qa/README.md:395` 和 `research/HANDOFF.md:1`，记录本步结果，并将上一小步明确保留为历史。

## 开发过程
新增回归在旧实现上实测为 3 failed、0 passed：三个位置均残留计时器，第二、第三个位置分别残留一个、两个订阅。原实现已经不发送下载设置命令、不点击 UI，因此本步修复的是资源残留，不把禁止点击称为新发现的缺陷。修复前失败仅记录过程，不进入终态 checks。

## 本次终态实测
- 两项 Node 语法检查通过。
- 定向订阅回归 3 项、完整下载模块 130 项通过，均无失败、取消或跳过；3 项包含在 130 项中。
- 受限目录联合包装：QA unittest 104 项通过；研究 pytest 121 项通过；隔离标准库 unittest 同一套 121 项通过；α、ICC(A,1)、简化 ANCOVA d、覆盖率与拒收率的四类内嵌算式自检通过。
- 研究源码及研究测试本步未修改；两种运行方式不代表 242 个不同测试，更不代表真人研究结果。此前 127 项下载回归是历史计数，已包含在当前 130 项中。
- Windows 兼容空白检查通过。最终仅四个预期文件发生修改，均位于 qa/ 或 research/；暂存文件为零，未跟踪文件为零。两个允许目录下的下载沙箱、联合验证沙箱、Python 字节码及 pytest 缓存均无残留。

## 未验证及边界
未运行真实 API、Worker、PostgreSQL、Chrome/Tauri、完整后端、前端构建、Ruff/mypy、安装升级、系统凭据、真实供应商或真人研究。未连接业务数据库、使用真实用户数据或密钥、调用付费服务、启动额外 agent 或长期服务；未提交、推送或改写 Git 历史。架构、BYOK、仅 C01 和确定性 mock 训练边界不变。离线验证通过不等于完整产品或研究验收。


## 2026-11-26T18:32:27+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码改动
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:352`：新配置先读取完成后，旧首次读取成功不得覆盖新配置或新 Key 草稿。
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:366`：同源基址往返切换清除旧 Key 草稿，中间组件迟到的 503 不得污染当前表单。
- 测试通过真实输入、Backspace、Tab 触发生产失焦逻辑，并等待旧响应的 `Network.loadingFinished`，随后进行 650ms 有界观察；新增场景仅允许配置 GET。
- `apps/desktop/README.md:545`：更新覆盖范围、实测记录和限制。
- 未修改生产组件、API 客户端、公共浏览器驱动、依赖或脚本入口。

## 本次实测：文件定稿后
- `verify` 通过：ESLint、TypeScript、离线 UI 95/95、浅深色对比度 130/130及生产静态构建。
- BYOK 真实 Chrome 回归通过：八个业务场景，含父测试共 9/9；无失败、取消或跳过。
- Windows 空白检查通过。
- 最终修改范围断言通过：仅上述两个允许目录内文件；暂存文件 0、未跟踪文件 0。
- `apps/desktop/.next` 下 `account-browser-*` 临时目录数量为 0。

## 历史记录与尚未验证
- README 中其他浏览器套件的历史通过记录不作为本次验证结果；本次没有复跑其他浏览器套件、Rust 检查或安装包构建。
- 本次只覆盖默认基址与显式同源 `/api/v1` 设置之间的切换，不证明账号切换、实际不同后端或不同源隔离。
- 未验证真实 API／Worker／数据库、真实供应商、Actor／Judge 链路、开发 StrictMode、Windows 凭据存储或 Tauri 原生保存与安装升级。
- 全程使用合成账号、响应及非真实 Key；未调用真实模型、未提交或推送改动。


## 2026-11-26T18:34:24+00:00 · [backend-byok] 已验证并写回

写回文件（2）：services/platform/src/career_sim/usecases/evaluation.py, services/platform/tests/test_dispatch_consent.py

## 源码实现
- services/platform/src/career_sim/usecases/evaluation.py:568：报告读取先加载采样，核对 snapshot 与当前 release pack 的完整 provider_profile，并复用 _require_sample_profiles 核对采样配置指纹。
- 配置校验失败统一返回脱敏的 409 REPORT_NOT_READY，明确 retryable=false；不向响应透出具体 provider/model 配置，不改写报告、会话或任务状态。
- 导出沿用 report_payload，因此同样受保护；后续报告组装复用已加载的 samples，移除重复查询。
- services/platform/tests/test_dispatch_consent.py:926 起：新增两个辅助函数及 62 个参数化回归，覆盖 release 单边、snapshot 单边及同步漂移，完整 profile 字段绑定，采样指纹缺失/空值/错误值，历史 mock 例外，以及配置键顺序重排的正常对照。

## 本次实测
- 修复前确实复现了缺口：应拒绝的报告和导出请求仍返回 200；该中间失败只记录于此，不列入终态 checks。
- 修复后，新增 62 个定向用例全部通过。
- 完整 test_dispatch_consent.py：515 passed，耗时 64.24 秒。
- 全量非 PostgreSQL 回归：1044 passed、181 deselected，耗时 344.27 秒；退出码为 0。
- mypy：72 个源文件无问题；两个改动文件的 Ruff 检查通过；git -c core.whitespace=cr-at-eol diff --check 通过。
- 最终范围断言通过：恰好两个预期文件有改动，全部位于 services/platform；无暂存或未跟踪文件。本步生成的 services/platform/.tmp/backend-byok-step12 已清理，未清理其他历史目录。

## 验证边界与历史区分
- 本次新增 HTTP 回归使用 SQLite 内存数据库、合成作答和离线 MockJudgeProvider；仅替换认证主体依赖，实际路由、ORM 查询和报告组装均执行。这不是完整认证流程或真实供应商验收。
- 采样配置指纹的生成和报告构建阶段围栏属于此前已存在的源码，本次仅补读取与导出阶段；历史测试数字未作为本次结果使用。
- 未运行 PostgreSQL 集成测试，未验证真实供应商、Windows 原生凭据、安装包、浏览器完整链路、专家审批或研究。
- 未提交、推送、发布，未使用真实用户数据或付费供应商，未启动子 agent 或长期服务。


## 2026-11-26T18:42:05+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/browser_e2e_downloads.test.mjs, research/HANDOFF.md

仅修改 qa/browser_e2e_downloads.test.mjs、qa/README.md、research/HANDOFF.md，共203行新增、2行删除。新增测试验证设置命令仍未决时，总超时或断连可独立结束入口；迟到 resolve/reject 不触发点击、不覆盖最先错误、不重发设置命令，计时器和三个订阅均只清理一次。显式 --unhandled-rejections=strict 下定向4项、全模块134项全部通过，4项包含在134项内。QA unittest 104项通过；research pytest 121项及隔离 unittest 同一套121项通过，不能相加为242项；metrics 自检通过。此前文档中严格模式声明领先实测的证据缺口现已补齐。Windows兼容空白检查通过；包含未跟踪文件和暂存状态的审计确认只有上述三个允许文件改动、暂存区为空，qa/research 内相关测试沙箱和Python缓存无残留。没有提交、推送、调用供应商、连接真实数据库或启动真实浏览器与真人研究。


## 2026-11-26T18:43:32+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 修改与证据
- `content/tools/validate_content.py:683`：在将 code 用作字典键前检查非空字符串；错误包含零基字段路径，立即返回，不进行类型转换或 trim。
- `content/tests/test_validate_content.py:288`：新增 8 个方法、96 个子例，覆盖缺省、空串、全部非字符串 JSON 类型、非法项位置、候选缺省／null、非法原因及调用顺序。84 个负向子例断言只有一条明确错误、没有成功说明，且不调用证据索引、Schema 或维度复算；12 个字符串对照主动停止，不证明指标引用合法。
- `content/negative/cases.json:186`：新增 9 条最小变异，负例总数 42 → 51。
- `content/README.md:248` 与 `content/reviews/c01-source-review-2026-11-26.md:489`：同步范围、证据、计数和续接入口。

## 开发期验证（不计入 checks）
- 修复前重新进行 18 次真实入口内存探查：8 次数组／对象触发 TypeError；其余 10 次各有 2 条错误却仍生成 1 条成功说明。
- 新增回归先在旧实现运行：8 个方法产生 56 个断言失败、28 个异常子例；修复后定向 8 项通过。

## 定稿后的终态结果
- 全部内容 unittest：104 项通过，耗时 72.471 秒。
- CLI self-test 与 golden：51 条负例全部命中预期错误，9 组原样例通过，组装发布包与 golden 完全一致。
- 冻结 digest 保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查通过；Git 断言确认仅上述 5 个 content/ 文件修改，没有暂存或未跟踪文件。冻结 C01 部件、原样例、catalog、草稿及其他泳道未变。


## 2026-11-26T18:45:32+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 已完成与实测
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:439`：通过真实退出按钮、欢迎页访客按钮及账号导航链接完成切换，断言 `performance.timeOrigin` 不变，避免整页重载掩盖竞态。
- 两个新增场景分别释放旧账号的已连接配置和 503 错误；确认旧响应 `Network.loadingFinished` 后再观察 650ms。访客身份及提示保持正确，无 BYOK 表单、操作入口、旧配置、旧错误或假成功；没有新增模型配置请求。
- 核对完整身份及目录请求序列、分阶段 CSRF 和幂等头；创建访客不携带旧配置或 Key、不复用退出前 CSRF。拒绝外部请求、模型连接测试、训练、评分和未授权 API。
- `apps/desktop/README.md:545`：补充覆盖说明及本次实测记录，明确不证明真实后端会话或凭据隔离，也不覆盖身份切换中的 Key 草稿清除、在途写入或跨标签页同步。
- 定稿后 `verify` 通过：lint、类型检查、离线 UI 95/95、对比度 130/130、静态构建均通过。BYOK 浏览器套件 10 个业务场景全部通过，含父测试共 11/11，无失败、取消或跳过。
- 最终仅上述两个文件有未提交改动，无暂存或未跟踪文件；`account-browser-*` 临时目录已清理，Windows 空白检查通过。未修改生产组件、API 客户端、公共驱动、依赖或其他泳道文件。


## 2026-11-26T18:49:25+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/browser_e2e_downloads.test.mjs, research/HANDOFF.md

## 源码实现
- 仅修改 `qa/browser_e2e_downloads.test.mjs`、`qa/README.md`、`research/HANDOFF.md`，合计 226 行新增、3 行删除。
- 新增 7 项受控 CDP 测试：实际 GUID 文件与匹配下载完成事件先到时，入口仍等待点击结果，并保留总超时与三个订阅。
- 点击返回 true 才成功返回完整解析结果；false 必须失败；点击拒绝保留原始 Error。超时/断连能在点击未决时独立结束入口，迟到结果不改变最先终态、不重复点击或设置命令，计时器与三个订阅均恰好清理一次。
- 当前实现已满足新增场景，因此没有修改下载实现，也不宣称修复产品缺陷。统计源码与研究测试本步未改。

## 本次实测
- 文档定稿后两项 Node 语法检查通过。
- 显式 `--unhandled-rejections=strict`：新增定向 7 项、完整下载模块 141 项全部通过，无失败、取消或跳过；7 项包含在 141 项内。
- 受限目录联合验证：QA unittest 104 项通过；research pytest 121 项及隔离 unittest 同一套 121 项通过，不能相加为 242 项；metrics 四类内嵌算式自检通过。
- Windows 兼容空白检查通过。最终审计确认只有上述三个允许文件改动，暂存区为空、无未跟踪文件；相关临时沙箱、Python 缓存均无残留，UTF-8、尾部空白与文件结尾检查通过。
- 新增七项首次运行即通过，本次没有修复前或中途失败记录。

## 历史记录与尚未验证
- 原 134 项下载回归与此前订阅、时间和统计修复属于历史工作，已包含在当前回归覆盖中，不冒充本次新增功能或研究成果。
- 未运行真实 API/Worker/PostgreSQL、完整后端、Chrome/Tauri、原生保存、安装升级、系统凭据、前端构建、真实供应商或真人研究。离线替身通过不等于完整产品验收。
- 下载入口终结不等于强制取消底层点击求值或 CDP 命令；真实客户端自身 60 秒命令计时器不在本步替身零残留保证内。
- 未连接业务数据库、读取真实用户/研究数据、使用模型密钥或付费服务；未补装依赖、启动额外 agent/长期服务、提交、推送、发布或对外联系。


## 2026-11-26T18:56:20+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

源码实现：content/tools/validate_content.py:677 在遍历前检查 list 类型；新增 6 个回归方法、127 个子例（99 个负向、28 个合法对照），明确断言非法容器不会进入证据索引、Schema 或维度复算，也不生成成功说明；新增 9 条 CLI 最小变异。README 和源码核对记录已同步。
开发期证据：旧实现运行新增回归得到 72 个断言失败、27 个 TypeError；修复后定向回归全部通过。这些红灯不列入终态 checks。
本次定稿后实测：全部 content unittest 110 项通过，耗时 78.484 秒；CLI 验证 9 份原样例、60 条负例全部通过，组装发布包与 golden 完全一致；实算 digest 保持 sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58。空白检查及 Git 范围断言通过，确认仅预期 5 个文件有未暂存修改，无暂存或未跟踪文件；计数核对为 69 个校验器测试方法、110 个内容测试方法。历史 104 项／51 条结果未冒充本次实测。


## 2026-11-26T18:56:35+00:00 · [backend-byok] 已验证并写回

写回文件（3）：services/platform/src/career_sim/usecases/evaluation.py, services/platform/tests/test_dispatch_consent.py, services/platform/tests/test_progress_contract_pg.py

## 实现与验证
- `services/platform/src/career_sim/usecases/evaluation.py:569`：在报告读取共同入口比较 `digest_of(pack)` 与保存的发布摘要；不一致时返回脱敏 HTTP 409、`REPORT_NOT_READY`、`retryable=false`。导出复用该入口，不另造校验逻辑。
- `services/platform/tests/test_dispatch_consent.py:1131`：新增 32 个参数化实例，覆盖角色、情境、量规、提示及 scorer policy 内容漂移，异常摘要、JSON 对象键序、合法加权发布。内容漂移用例验证拒绝读取不改变已发布状态、不新增评分作业、不增加模型替身调用，恢复原内容后可正常读取。
- `services/platform/tests/test_progress_contract_pg.py:37`：加权 fixture 在内容入库后重新计算正确发布摘要，避免修改量规却沿用旧摘要。

## 终态结果
- 新增定向用例：32 passed，515 deselected。
- 完整授权围栏模块：547 passed。
- 全量非 PostgreSQL 回归：1076 passed，181 deselected。
- mypy：72 个源文件无问题；三个改动文件 Ruff 全部通过。
- Windows 空白检查通过；范围断言确认仅预期三个文件修改，无暂存和未跟踪文件。
- 本轮测试的 TMP/TEMP 指向允许目录内的 `services/platform/.tmp/backend-byok-step13`；该目录已检查并清理，未删除其他临时目录。

## 调试记录与未验证项
- 修复前首个内容漂移用例实测期待 409、实际 200；这是缺口复现，不计入终态 checks。
- 中途 Ruff 报告测试文件导入排序问题，已修正；最终重新验证全部通过。
- 未运行真实 PostgreSQL 契约；181 项为本轮非 PostgreSQL 测试选择排除的用例，不是通过或失败。
- 全程未调用真实模型供应商，未使用真实用户数据，未连接主项目业务数据库，未提交、推送或发布。


## 2026-11-26T18:56:46+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 实现与结果
- 仅修改 `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs` 和 `apps/desktop/README.md`，共 119 行新增、56 行删除，其中包含既有测试辅助逻辑的提取复用。
- 新场景在已有配置加载完成后，通过真实浏览器输入另一服务地址、模型及合成 Key，确认保存按钮可用、测试按钮禁用，但不点击保存或测试；随后使用生产按钮退出、创建访客并通过客户端导航返回账号页。
- 在欢迎页和访客账号页立即检查，并分别经过 650 毫秒有限观察窗口复查：旧配置与草稿未出现在当前 DOM、输入框/文本域值、URL、localStorage 或 sessionStorage 中；旧 BYOK 表单与未保存提示均已移除。
- 全程检查 `performance.timeOrigin` 不变，排除整页重载掩盖残留的情况；身份切换后未发起新的模型配置请求，未自动保存草稿或调用模型。既有两个旧 GET 迟到成功/失败场景仍保留并通过。
- 未复现生产缺陷，未修改生产组件、认证逻辑、API 客户端、公共浏览器驱动、依赖或其他泳道文件。

## 定稿后实际验证
- `pnpm --dir apps/desktop verify` 通过：ESLint、TypeScript、离线 UI 测试 95/95、对比度检查 130/130，以及生产静态构建全部通过；静态页面生成 14/14。
- `pnpm --dir apps/desktop test:browser:byok` 再次通过：11 个业务场景、含父测试共 12/12 个 Node 测试，无失败、取消或跳过。
- Windows 兼容空白检查通过。最终 Git 状态仅上述两个未暂存文件，无暂存或未跟踪文件；`.next` 下无遗留的 `account-browser-*` 临时目录。未提交、推送或修改 Git 历史。

## 证据边界
- 本轮使用合成 Key、`.invalid` 服务地址及受控 API 边界响应，没有使用真实用户数据、真实业务数据库、Windows 凭据或付费模型服务。
- 结论限于本轮生产导航路径、当前文档/浏览器存储与有限观察窗口，不证明 JavaScript 堆内存物理清零、垃圾回收完成或真实服务端会话及凭据隔离。
- 其他独立浏览器套件、Tauri 原生保存交互、异常终止恢复及安装升级验收未在本轮执行；历史结果不计入本轮通过。


## 2026-11-26T19:07:23+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 实现
- qa/e2e_joint_acceptance.py:1278：重试回执必须为对象、HTTP 202、绑定原sessionId且state为SUBMITTED；原snapshotId必须是非空白字符串，重试必须精确沿用。非对象重试回执记录验收失败，不再因.get()崩溃。
- qa/test_e2e_joint_harness.py:203：OfflineHttp回执使用SUBMITTED，与其内部同步推进到终态的状态分离。
- 新增8个测试方法、55次受控调用，覆盖合法序列、非202状态、错误或缺失会话、错误或缺失状态、非对象载荷、单边与双边无效快照、快照漂移。保留实际ApiClient序列化、cookie、CSRF、revision和幂等键路径。
- 核对提交与重试各一次、Worker start/stop mock调用各两次、两次引擎释放、零HTTP连接残留；正常分支另核对重试前读取原会话、空请求体、独立幂等键和仅六轮原作答。

## 开发过程
- 首次新增测试因断言名带章节前缀而筛选错误，出现49条失败及6条错误记录；修正的是测试选择逻辑，不是产品缺陷。
- 修正测试后、修复QA入口前，复现25条失败记录及6条AttributeError，分别涉及错误会话、错误状态、双边相同无效快照及非对象回执。上述均为开发阶段记录，不列入最终checks。

## 最终实测
- 两个修改的Python文件通过ast.parse语法检查。
- 定向回归：8项通过；联合验收脚本模块：75项通过；全部QA Python：112项通过，均无跳过。8项包含于75项，75项包含于112项，不相加。
- 研究pytest：121 passed；标准库隔离unittest：同一套121项通过，不计为242项。
- metrics自检通过：α、ICC(A,1)、简化ANCOVA d、覆盖率与拒收率；仅验证内嵌算式，不是研究数据或量表有效性证据。
- 联合验证临时文件限定在research沙箱，禁用字节码、pytest缓存和第三方插件自动加载，沙箱退出后清理成功。
- Windows兼容空白检查通过。最终恰有4个预期文件修改，235行新增、6行删除；无暂存或未跟踪文件，qa/research内无Python缓存、pytest缓存或.offline-checks沙箱残留。
- 四个修改文件为qa/e2e_joint_acceptance.py、qa/test_e2e_joint_harness.py、qa/README.md、research/HANDOFF.md。未提交、推送或修改Git历史。


## 2026-11-26T19:09:04+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 实现与开发期证据
- 对 good、misquote、duplicate_quote 三份样例进行 33 次非数组内存变异：15 次非法假值被当作空列表、下游报错后仍生成成功说明；另有 9 次 `TypeError` 和 9 次 `AttributeError`。
- 新增 6 个回归方法、93 个子场景。旧实现产生 26 个断言失败及 40 个异常，27 个兼容对照通过；这些开发期红灯未计入 checks。
- 在预期指标索引前加入 list 类型检查，显式非数组立即报告明确错误并返回，不继续拒收声明、证据索引、Schema 或维度复算，也不生成成功说明。缺省仍默认 `[]`，缺省与空数组仍因缺少绑定指标被既有校验拒绝；未顺带修改其他下游成功说明行为。
- 修复后定向 6 个方法、93 个子场景通过；新增 11 条整个 `/expected/criteria` 容器的 CLI 负例，负例总数 60→71，校验器方法数 69→75，全部内容方法数 110→116。

## 定稿后终态验证
- 全部内容 unittest：116 个测试通过，耗时 91.260 秒。
- CLI：9 份原样例、71 条负例、发布包 Schema/业务检查及 contracts golden 比对全部通过。
- 发布摘要保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`，组装发布包与 golden 无漂移。
- Windows 空白检查通过；Git 范围检查确认仅修改上述 5 个 content 文件，冻结目录及允许目录外均无改动。

以上仅为离线工程验证，不证明真实模型评分质量、专家审核完成或跨题等值。


## 2026-11-26T19:12:28+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码核对与本轮修改
- 生产保存函数原有 mounted 检查覆盖成功状态、成功播报、失败及 finally；退出按钮不受 BYOK 忙碌态限制。本次未复现生产缺陷，没有修改生产逻辑。
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:550` 新增真实保存按钮发出 PUT 后，正常退出、创建访客并返回账号页，再接收旧成功响应的场景。
- 原 PUT 在身份切换期间保持在途；确认访客界面后才返回合成成功 DTO，等待对应 Network.loadingFinished，再作 650ms 有界观察。核对 performance.timeOrigin 不变，避免整页重载掩盖竞态。
- 欢迎页和访客页检查旧配置、提交模型及合成 Key 不出现在 DOM（含隐藏节点）、input/textarea 当前值、URL、localStorage 或 sessionStorage；旧成功不能恢复 BYOK 表单、未保存提示、成功提示或成功 aria-live 播报。
- 测试夹具允许退出复用保存时已缓存的账号 CSRF，但创建访客必须重新初始化匿名 CSRF；仍严格核对身份请求序列、幂等头，以及模型配置仅有显式 GET/PUT，没有自动重读、保存或连接测试。
- `apps/desktop/README.md:545` 更新为 12 个业务场景、含父测试 13 个节点，并明确在途 PUT 成功隔离及剩余覆盖边界。

## 本次实测
- `pnpm --dir apps/desktop test:browser:byok`：重新构建成功，12 个业务场景全部通过，Node 13/13；无失败、取消或跳过。
- `pnpm --dir apps/desktop verify`：ESLint、TypeScript、离线 UI 95/95、浅深色对比度 130/130，以及静态构建 14/14 页面全部通过。
- `git -c core.whitespace=cr-at-eol diff --check`：通过。
- 最终 Git 状态仅上述两个 apps/desktop 文件有未提交修改；额外断言确认 `.next/account-browser-*` 无残留。测试自带的浏览器及短时回环静态服务已清理。

## 历史记录与验收边界
- 先前 11 个业务场景、Node 12/12 的草稿隔离结果已标记为历史；本轮通过数字来自本次实际运行。
- 其他独立浏览器套件本次未运行。未验证真实后端事务、供应商、Windows 凭据生命周期、Tauri 原生保存、异常退出恢复或安装包。
- 客户端不回显旧成功，不代表旧 PUT 在服务端已取消或回滚；DOM/存储检查也不证明 JavaScript 堆内存物理清零。
- 未访问真实供应商、凭据存储或业务数据库；未启动额外 agent、后端或长期服务，未提交、推送或对外发布。


## 2026-11-26T19:18:52+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码实现
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:550`：将原在途保存成功场景扩展为 200 与 503 两个独立业务场景，共用生产保存、退出、访客创建和账号导航入口。
- 新场景保持单一原 PUT 在途，确认访客账号页稳定后才返回带唯一错误文案、retryable=true 的合成 503；等待对应 Network.loadingFinished，再进行 650ms 有界观察。
- 检查旧错误、配置、提交模型、合成 Key、保存成功提示及成功播报不进入切换后的 DOM（含隐藏节点）、表单值、URL 或浏览器存储；BYOK 表单不恢复，也无自动重读、重存或连接测试。
- 保留 performance.timeOrigin 不变、完整身份请求序列、账号缓存 CSRF 与新匿名 CSRF 隔离断言。现有卸载防护未复现生产缺陷，生产组件、API 客户端、公共驱动和依赖均未修改。
- `apps/desktop/README.md:545`：更新为 13 个业务场景、含父测试 14 个节点，补充迟到 503 的覆盖及边界。

## 本次实测
- `pnpm --dir apps/desktop test:browser:byok`：重新静态构建成功，13 个业务场景全部通过，Node 14/14，无失败、取消或跳过。
- `pnpm --dir apps/desktop verify`：ESLint、TypeScript、离线 UI 95/95、主题对比度 130/130、静态页面生成 14/14 全部通过。
- `git -c core.whitespace=cr-at-eol diff --check`：通过。
- 最终范围断言通过：仅上述两个 apps/desktop 文件有未提交修改，无未跟踪文件，`.next/account-browser-*` 无残留；测试自带浏览器和短时回环静态服务已清理。

## 历史记录与尚未验证
- 先前 12 个业务场景、Node 13/13 已标为历史；本次通过数字来自本轮实际执行，不与历史数字累加。
- 其他独立浏览器套件本次未运行。未验证真实后端事务、供应商、Windows 凭据生命周期、完整训练链路、Tauri 原生保存、异常退出恢复或安装包。
- 客户端忽略旧回执不代表服务端写入已取消、未发生或回滚；DOM/存储断言不证明 JavaScript 堆内存物理清零。
- 未访问真实供应商、凭据存储或业务数据库；未启动额外 agent、后端或长期服务，未提交、推送或发布。


## 2026-11-26T19:20:27+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 源码实现
- `content/tools/validate_content.py:675`：使用 enumerate 保留零基序号；非对象指标项报告明确错误并立即返回，不再调用 get 引发异常，不进入后续拒收、证据、Schema 或评分检查。
- `content/tests/test_validate_content.py:248`：新增 6 个方法、142 个子场景，其中 133 个负向场景验证前置拒绝，9 个合法对照验证原有真实校验路径和输入不变。
- `content/negative/cases.json`：新增 5 条单项最小变异，覆盖 null、数组、字符串、布尔和数字，负例总数由 71 增至 76。
- 同步 `content/README.md` 和 `content/reviews/c01-source-review-2026-11-26.md`，明确检查边界，不宣称完整样例 Schema 或评分政策已验收。

## 开发期证据
- 修复前真实入口的 33 次非对象单项变异全部触发 AttributeError。
- 新回归在旧实现上产生 133 个预期异常，退出码为 1；修复后定向测试通过。上述开发期结果不列入终态 checks。

## 文件定稿后的本次实测
- 全部内容 unittest：122 个测试通过，耗时 102.338 秒。
- CLI：9 份发布样例及 76 条负例全部通过；Schema、业务引用、阶段图、可达性、隐藏判据隔离和分值复算检查通过。
- 组装发布包与 contracts golden 完全一致；本次实测 digest 为 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查通过。
- Git 状态及集合断言确认：恰好修改上述五个 content 文件，无暂存或未跟踪文件；冻结发布部件、原样例、catalog、草稿 JSON、contracts 和生产代码均未修改。

## 授权边界
未访问数据库、外部模型、密钥或真实用户数据；未启动子 agent、后台服务，未提交、推送或发布。工程校验通过不等于专家审定、真实模型评分质量合格或跨题等值。


## 2026-11-26T19:20:42+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- `qa/e2e_joint_acceptance.py`：重试进入 `REPORT_READY` 后实际GET最终报告，要求HTTP 200，且 `sessionId` 绑定原会话、`snapshotId` 绑定原提交快照、`releaseId` 绑定创建会话时选定的发布包。原快照和发布包锚点必须是非空白字符串，不使用重试回执重新定义原身份。
- 非对象报告归一化为空对象并记录验收失败，不因 `.get()` 异常跳过后续检查；保留原有报告/快照数量检查、引擎释放和健康Worker的finally清理。
- `qa/test_e2e_joint_harness.py`：新增7个测试方法、42次受控调用，覆盖正常报告1次、非200状态6次、非对象载荷6次、三个身份字段各9种缺失/错误值共27次，以及partial/insufficient无综合分2次。扩展已有回执helper，确认报告在终态轮询后读取一次，并检查原有资源释放行为。
- 仅修改上述两个Python文件及 `qa/README.md`、`research/HANDOFF.md`；未修改后端、契约、统计实现/研究测试、架构或BYOK。

## 文档定稿后实测
- timeout_retry定向：15项通过，无失败、无跳过；包含原有8项与新增7项。
- 全部QA Python：119项通过，无失败、无跳过。定向15项已包含其中，不重复相加。
- research pytest：121项通过；标准库隔离unittest通过同一套121项，无失败、无跳过，不计为242个不同研究测试。
- metrics自检：α、ICC(A,1)、简化ANCOVA d、覆盖率/拒收率四类内嵌算式通过；不是研究数据或测量有效性证据。
- 两个改动Python文件AST语法检查通过。联合验证临时文件限定在research沙箱，禁用字节码、pytest缓存及第三方插件自动加载，退出已清理。
- Windows兼容空白检查通过；Git审计确认恰好4个允许范围内文件有修改，无暂存、无未跟踪文件。qa/research中未发现所检查的缓存、沙箱、日志、临时文件或数据库文件残留。

## 开发过程与历史区分
- 加测试但未补QA入口时，报告绑定断言列表为空，定向验证失败，复现了验收缺口；输出截断，不声称精确失败总数。
- 实现后出现过两次测试预期错误：一次把events名称误当作RESULTS的带章节前缀名称；一次遗漏dispose之后原有数量check事件。均已修正并复跑通过，不归为产品缺陷。后一轮包装在QA失败后退出，当次未继续研究检查。
- 上一轮8方法/55调用、QA112项和历史Node下载结果不算本轮新增。中途失败仅记本文，不进入终态checks。

## 验证边界
本轮使用受控HTTP、数据库和Worker替身，保留真实ApiClient序列化、cookie及请求头行为；没有启动真实API、Worker或PostgreSQL，没有访问业务数据库、真实用户/研究数据或付费供应商。未运行完整后端、浏览器/Tauri、下载模块、原生保存、安装包、前端构建、Ruff/mypy或真人研究；未补装依赖、启动额外agent/长期服务、提交、推送、发布或对外发消息。


## 2026-11-26T19:24:05+00:00 · [backend-byok] 已验证并写回

写回文件（2）：services/platform/src/career_sim/usecases/evaluation.py, services/platform/tests/test_dispatch_consent.py

【源码实现】services/platform/src/career_sim/usecases/evaluation.py 新增 6 行：resolve_and_publish 在等待样本或发布报告前比较快照与当前发布包的评分策略版本，不一致时永久失败；report_payload 增加同一校验，报告和个人导出沿用脱敏 HTTP 409、REPORT_NOT_READY、retryable=false 响应，不自动重评。未新增迁移，未改变摘要算法、BYOK 边界或既有供应商配置指纹机制。
services/platform/tests/test_dispatch_consent.py 新增 117 行、36 项参数化回归，覆盖 mock/合成供应商配置、发布记录或快照单边漂移、空值和非空漂移、待采样与样本就绪、读取与导出，以及采样前版本一致的正常路径。验证拒绝不会新增采样或作业；读取拒绝不改写已发布报告、会话 revision 或原评分记录；恢复原版本后可重新读取，且不增加模型适配器调用。
【本次实测】修复前，版本漂移后的报告和导出仍返回 200，历史报告版本标签随之变化；新增测试首次复现报告作业仍为 pending、未按预期终止。修复后，新增用例 36 passed，授权围栏模块 583 passed。最终显式限定 services/platform/tests 的非 PostgreSQL 回归为 1112 passed、181 deselected，耗时 511.97 秒；mypy 检查 72 个源文件无问题；两个修改文件 Ruff 通过；Windows CRLF 兼容空白检查通过。测试集合重叠，数量不累加。
【验证过程异常】此前从仓库根目录省略测试路径的命令误收集了其他泳道测试，运行 10 分钟超时、退出码 143，没有终态汇总，不能记为通过。已改用显式后端路径完成上述终态验证，未为此修改测试脚本。该范围错误及超时保留在此过程记录，不冒充后端或全仓通过证据。
【清理与范围】检查并确认本轮临时目录仅含测试产物、无链接，核实遗留 pytest 锁对应进程已退出后，仅删除 services/platform/.tmp/backend-byok-step14。最终 Git 状态严格只有两个预期文件修改，共新增 123 行，无未跟踪文件。未提交、推送、发布，未启动长期服务或额外 agent。
【历史记录与证据边界】上轮 1076 项非 PostgreSQL 回归等属于历史记录，本轮未借用为验收证据。本轮新增业务回归使用合成数据、内存 SQLite 与 MockJudgeProvider；synthetic-test 是测试配置标签，不代表真实供应商调用。181 项 PostgreSQL 测试未运行；真实模型效果、凭据存储、安装包、专家审核和研究有效性均未据此得到验证。


## 2026-11-26T19:29:56+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 实现结果
- 仅修改 `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs` 和 `apps/desktop/README.md`，共 75 行新增、11 行删除；无未跟踪文件。
- 新场景通过真实删除确认、退出、创建访客和账号导航操作，保持同一文档及单一原 DELETE；访客页稳定前不释放旧响应。
- 检查 DELETE 带当前 If-Match、无正文、不提交合成 Key 草稿；验证账号缓存 CSRF 与退出后的新匿名 CSRF 隔离。
- 释放合成 204 后等待 Network.loadingFinished，并作 650ms 有界观察：未出现旧配置、Key、表单、确认框、保存/删除成功提示或成功 aria-live 播报；隐藏 DOM、表单当前值、URL、localStorage/sessionStorage 检查通过，未产生额外配置或模型请求。
- 本场景未复现生产缺陷，因此未修改生产组件、API 客户端、公共浏览器驱动或依赖。

## 本次终态实测
- BYOK 定向命令重新完成生产静态构建；14 个业务场景、15/15 个 Node 测试节点通过，失败、取消、跳过均为 0。
- 完整 verify 通过：ESLint、TypeScript、UI 测试 95/95、浅深主题对比度 130/130、生产构建及静态页面生成 14/14。
- Windows 兼容 diff 空白检查通过；最终工作树仅上述两个允许目录内文件有修改；account-browser 临时目录残留为 0。
- 其他独立浏览器套件未复跑，其历史结果不计入本次通过。

## 证据边界
本次使用合成 API 响应与非真实 Key，不证明真实服务端删除事务完成、取消或回滚，也不证明 Windows 凭据实际删除或 JavaScript 堆内存物理清零。650ms 检查仅证明该观察窗口。未访问真实供应商、业务数据库或真实用户数据；未启动额外 agent、后端或长期服务，未提交、推送或发布。


## 2026-11-26T19:33:17+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/test_e2e_joint_harness.py, research/HANDOFF.md

仅修改 qa/test_e2e_joint_harness.py、qa/README.md、research/HANDOFF.md。新增回归位于 qa/test_e2e_joint_harness.py:1175，保留真实 ApiClient 的序列化、Cookie、CSRF 和请求头行为；仅在重试进入 REPORT_READY 后的最终报告连接注入 ConnectionResetError，不影响此前的409报告。六次受控调用均确认：直接调用传播同一个异常对象；CLI返回1并隐藏原始异常与合成数据库凭据，不继续错引场景或验收汇总；两个独立 Worker 各 start/stop 一次，每个已建 HTTP 连接 close 恰好一次，最终报告连接先关闭、健康 Worker 再停止；仅故障阶段的一次数据库查询及引擎释放发生，异常后不进入最终计数，也不记录最终报告绑定或数量成功。新增测试首次执行即通过，没有复现产品缺陷或测试失败；两次无变化编辑请求被工具拒绝，未改变文件，未列入 checks。定稿后定向 timeout_retry 17项、全部 QA Python 121项通过，均无失败、无跳过；研究 pytest 和隔离 unittest 分别通过同一套121项，不重复相加，四类内嵌算式自检通过。最终审计确认仅三份允许文件变更，无暂存、未跟踪文件、测试临时目录或缓存残留。未改 QA 入口、产品、统计实现、架构或 BYOK。


## 2026-11-26T19:37:38+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 实现范围
仅修改以下五个文件：
- `content/tools/validate_content.py`：新增三行前置门。code 缺省、空串或非字符串时，记录带准确零基路径的错误并立即返回，避免不可哈希异常及继续处理。
- `content/tests/test_validate_content.py`：新增 9 个方法、183 个子例，其中 156 个负向子例、18 个仅形状对照和 9 份原样例全路径对照。覆盖首中末位置，并断言非法输入不进入证据、Schema 或评分流程、不生成说明且不改输入。
- `content/negative/cases.json`：新增 12 条最小变异，负例总数由 76 增至 88。
- `content/README.md`、`content/reviews/c01-source-review-2026-11-26.md`：同步规则、开发证据、计数及未验证边界。

## 开发期证据，不计入终态 checks
36 次真实入口内存变异中，12 次数组或对象 code 导致 TypeError；另 24 次虽已记录错误，仍继续后续处理并生成说明，并非全部静默通过。先加入回归后，旧实现出现 104 个断言失败、52 个异常；最小修复后，新增 9 个方法的开发期定向测试通过。以上为前序开发结果，与下述定稿后验收分开记录。

## 本次定稿后终态实测
- 全部内容 unittest：**131 个测试方法通过，108.708 秒，OK**。131 是方法数，不是子例数。
- CLI：正式 C01 包 Schema、业务引用、阶段图、隐藏判据隔离及分值复算通过；9 份发布样例通过，88 条负例全部命中预期错误；组装发布包与 golden fixture 完全一致。
- 实测 digest：`sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查通过。
- Git 状态、diff 统计及断言脚本确认：仅预期五个 `content/` 文件改变，无未跟踪文件、无暂存改动；总差异为新增 327 行、删除 6 行。
- 冻结发布部件、九份样例、catalog、草稿 JSON、contracts 及其他泳道文件均无 Git 差异。

## 验证边界
上述终态结果均在代码与文档定稿后实际运行，不沿用历史 122 项测试或 76 条负例结果。非空字符串通过形状门不代表未知、空白、超长或非规范 code 具有合法指标引用语义。本次未改评分、覆盖率、同码唯一性或生产候选裁决政策。


## 2026-11-26T19:43:15+00:00 · [backend-byok] 已验证并写回

写回文件（2）：services/platform/src/career_sim/usecases/evaluation.py, services/platform/tests/test_dispatch_consent.py

## 源码实现
- `services/platform/src/career_sim/usecases/evaluation.py:680` 新增7行：将当前重建的评分身份摘要与报告发布时保存的 comparison_key 比较。不一致或原摘要缺失时，报告和个人导出返回脱敏 HTTP 409、REPORT_NOT_READY、retryable=false，不自动重评或补写历史身份。
- `services/platform/tests/test_dispatch_consent.py` 新增142行、28项参数化回归：16项覆盖策略版本同步漂移、量规版本、提示版本及主采样模型标识漂移；8项覆盖冻结摘要缺失或损坏；4项覆盖原始非默认版本正常读取。
- 拒绝路径验证了已发布状态、分数、发布时间、会话 revision、样本数及作业数不变；恢复原记录后可重新读取，报告内容恢复一致，没有新增模型适配器调用。
- 未新增迁移，未改变摘要算法、学生作答摘要含义、BYOK凭据边界或训练供应商选择。

## 本次实测
- 修复前首个新增用例明确失败：同步修改快照和发布记录策略版本、同步修改策略内容并重算发布摘要后，接口仍返回200，历史报告策略标签变成99.0.0。该开发期失败不列入终态 checks。
- 最终代码的限定后端回归：1139 passed、181 deselected，623.55秒；主动排除1项会写入 Windows 系统凭据库的集成测试。
- mypy：72个源文件无问题；两个修改文件的 Ruff 检查通过；Windows CRLF 兼容空白检查通过。
- 全量回归超过工具600秒等待窗口后由工具转为有限后台任务，随后取得正常结束、退出码0的完整汇总；未将中间进度当作通过结论，未启动守护进程或长期服务。

## 历史记录与尚未验证
- 交接中的1112项回归等属于历史证据，本轮未借用为验收结果；当前副本实际基线为8a322ef，并非历史交接所述提交。
- 本次业务回归使用合成作答、内存SQLite和离线适配器替身；synthetic-test只是测试配置标签，不代表真实供应商调用。
- 181项PostgreSQL用例及Windows系统凭据集成测试未运行。真实供应商、系统凭据生命周期、安装包、专家审核与研究有效性均未由本次结果验证。

## 清理与范围
- 已检查本轮临时目录只含测试和类型检查产物、无链接或重解析点，回归结束后删除 `services/platform/.tmp/backend-byok-step15`。
- 最终只有允许目录内两个文件修改，共新增149行，无未跟踪文件；未修改其他泳道、根脚本或自动推进文档，未提交、推送、发布或访问业务数据库。


## 2026-11-26T19:43:45+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

源码实现：仅修改 apps/desktop/scripts/tests/browser-byok-recovery.test.mjs 和 apps/desktop/README.md。测试保留原 204 场景，新增带唯一错误文案、retryable=true 的合成 503 SERVICE_UNAVAILABLE；原 DELETE 始终保持在途，经过真实确认删除、退出到欢迎页、创建访客、任务库及账号导航，确认访客页稳定后才释放旧响应。等待该请求的 Network.loadingFinished，再观察 650ms，核对同一文档 timeOrigin、访客身份与提示、完整身份/目录请求序列、账号缓存 CSRF 与新匿名 CSRF，以及隐藏 DOM、全部 input/textarea 当前值、URL、localStorage/sessionStorage；未出现旧错误、配置、Key、确认框、未保存提示、保存/删除成功提示或成功 aria-live 播报，也无额外模型配置或模型调用请求。DELETE 的当前带引号 If-Match、幂等键、无正文且不提交 Key 草稿等检查均保留。现有 remove() 防护有效，未复现生产缺陷，因此未改生产组件、API 客户端、公共浏览器驱动或依赖。README 已对齐十五个业务场景、16 个测试节点，将旧 204 实测标为历史，并记录本次 503 覆盖及边界。
本次终态实测：文件全部定稿后重新运行 test:browser:byok，十五个业务场景及父测试共 16/16 通过，无失败、取消或跳过；随后完整 verify 通过，包括 ESLint、TypeScript、95/95 UI 测试、130/130 对比度检查及 14/14 静态页面生成。Windows 兼容 diff --check 通过。最终 git diff/status 仅列出上述两个预期文件，无额外未跟踪文件；account-browser-* 临时目录数量为 0。测试使用本次独立 Chrome 和短时静态服务，清理钩子通过，未启动后端、数据库、额外 agent 或长期服务，未访问真实供应商或系统凭据，未提交、推送或发布。
证据区分：此前快照中的 204、其他浏览器套件及历史通过数未冒充本次验收。其他浏览器套件本次未复跑。当前仅证明合成 API 边界下的真实前端响应隔离，不证明服务端删除取消、回滚或完成，也不证明堆内存物理清零、真实系统凭据生命周期、真实 Actor/Judge 或 Tauri 原生交互。


## 2026-11-26T19:47:11+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/test_e2e_joint_harness.py, research/HANDOFF.md

已修改 qa/test_e2e_joint_harness.py、qa/README.md、research/HANDOFF.md，仅这三个文件。新增两项测试、两次受控入口调用：以受控单调时钟执行真实截止逻辑，核对两次 GET、两次 sleep(1.5)，恰到 deadline 后不再第三次查询。直接入口正常返回，唯一失败为“重试后 REPORT_READY / state=None”；随后报告绑定和一报告/一快照检查通过仍不能抹掉失败。CLI 继续受控错引入口，调用真实 summarize 返回 1，不走异常出口。两份独立 Worker 各启动/停止一次，所有已建 HTTP 连接各关闭一次，两次引擎释放。新增测试首次即通过，没有中途失败。代码及文档定稿后复跑：定向 19 项、全部 QA 123 项通过；研究 pytest 与隔离 unittest 分别通过同一套 121 项，不重复累计；四类统计内嵌自检通过。语法、Windows 兼容空白、修改范围、末尾换行和临时缓存残留审计通过；无暂存或未跟踪文件，HEAD 保持 90866d1。未改统计、产品、架构或 BYOK，未启动真实服务、额外 agent，未访问业务数据库、真实数据或付费供应商，未提交或推送。


## 2026-11-26T19:54:31+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 源码实现
- `content/tools/validate_content.py:686`：在同一预期项的对象、code 形状及重复 code 检查之后、索引赋值之前，检查既有三种状态 observed、not_observed、not_applicable。非法值报告准确的 expected.criteria[零基序号].status 并立即返回；删除原来后置的非法状态 continue 分支。
- 非法状态不再进入拒收声明检查、证据索引、原因／候选 Schema 或维度复算，也不生成可消费说明。不做类型转换、trim 或状态推断，不引入完整样例 Schema，不修改评分、覆盖率或状态适用政策。
- `content/tests/test_validate_content.py:483`：新增 ExpectedCriterionStatusTests，8 个方法、159 个子例。其中 141 个负向子例验证非法值、首中末位置、拒收／候选缺陷及歧义来源下的前置退出；9 个枚举门对照不认定完整业务语义合法；9 个冻结样例对照继续真实证据、Schema 和评分检查。变异均为深拷贝内存操作，并断言输入不变。
- `content/negative/cases.json:338`：新增 14 条 good 样例单字段负例，包含序号 0/5/10；负例总数由 88 增至 102。
- `content/README.md:272` 与 `content/reviews/c01-source-review-2026-11-26.md:778`：同步实现、计数、复现证据及验收边界，保留历史小步记录。

## 开发期复现与失败记录
- 修复前的 36 次非法状态探查全部已有状态错误，并非静默接受；但全部继续建立证据索引、复算维度并生成成功说明，其中 24 次还执行原因／候选 Schema。未发生状态类型异常。
- 新回归在旧实现上产生 141 个失败子例、0 个测试异常，18 个对照通过；修复后开发期全部 98 个校验器方法通过。以上不作为终态 checks。

## 定稿后本次实测
- 全部 content unittest：139 个方法通过，耗时 116.749 秒，无失败、异常或跳过。
- CLI：9 份冻结样例和全部 102 条负例通过；组装发布包与 contracts golden 完全一致。
- 发布 digest 保持 sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58。
- 额外终态内存断言确认新增状态回归实际执行 8 个方法、159 个子例并全部通过；102 个负例名称唯一，14 条新增负例均为单字段变异。
- Windows 空白检查通过。Git 范围断言及最终状态确认仅预期 5 个 content 文件修改，共 335 行新增、9 行删除，无暂存或未跟踪文件。
- 冻结 content/c01、catalog、草稿 JSON、contracts 及其他目录与 HEAD 无差异；未提交、推送、发布、访问数据库或调用外部供应商。

## 尚未验收
正式内容仍只有 C01。专家两轮审核、D1.1 多轮等级合并规则、Judge 语义消费链、真实模型质量、跨题等值及真人研究许可没有新增完成证据；机器测试不能替代这些验收，故泳道保持 continue。


## 2026-11-26T19:56:43+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

源码与文档：仅修改 apps/desktop/scripts/tests/browser-byok-recovery.test.mjs 和 apps/desktop/README.md。测试在原有 204/503 身份隔离场景基础上新增独立传输失败分支，并在套件内监听 Network.loadingFailed。保持单一原 DELETE 至访客账号页稳定，确认请求未提前完成或失败，再通过 Fetch.failRequest(ConnectionFailed) 合成失败；按原 networkId 等待失败事件，核对 net::ERR_CONNECTION_FAILED、非导航取消且没有 loadingFinished。失败后观察 650ms，核对同一 performance.timeOrigin、完整身份/目录请求序列、账号与新匿名 CSRF 隔离，以及隐藏 DOM、全部输入值、URL 和浏览器存储无旧配置、Key、统一网络错误、表单恢复、确认框、未保存提示、假成功或成功播报；没有额外配置或模型请求。
本次终态实测：重新构建后的十六个 BYOK 业务场景全部通过，含父测试共 17/17，无失败、取消或跳过。verify 的 ESLint、TypeScript、95 项离线 UI 回归、130 对对比度及静态构建全部通过，构建生成 14 个静态页面。Windows 适配空白检查通过；account-browser 临时目录残留为 0，测试清理钩子正常完成。
历史与未验证：README 已将上一轮 503 增量记录明确归为历史，本次未复跑其他浏览器套件。现有 remove() 的 catch/finally 卸载防护未复现缺陷，因此未修改组件、API 客户端、公共浏览器驱动或依赖。未启动真实后端、数据库、供应商调用或额外 agent，未读取真实 Key、使用真实用户数据、提交、推送或发布。


## 2026-11-26T20:02:30+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 本次完成与实测
- `qa/test_e2e_joint_harness.py:1306` 新增专用 helper 和两个测试方法，共两次受控入口调用；保留真实 ApiClient 和重试终态 poll_until。
- 验证直接入口传播同一个异常对象；CLI 返回 1，隐藏原始异常、合成凭据及 traceback，不调用后续错引场景或正常汇总。
- 验证每个已建 HTTP 连接关闭一次、两个独立 Worker 各启停一次，失败连接先关闭再停止健康 Worker；不执行最终报告、最终计数或终态成功检查。
- 文档定稿后实测：新增定向 2 项、timeout_retry 21 项、全部 QA 125 项通过；定向项包含在全部 QA 中。研究 pytest 与隔离 unittest 分别通过同一套 121 项，不重复累计；四类统计内嵌自检通过。
- 新增测试首次即通过，无产品缺陷或测试失败复现。一次无变化编辑被工具拒绝，未产生修改，不列为测试失败。
- 仅修改测试、qa/README.md、research/HANDOFF.md；未暂存或提交，无未跟踪文件、临时沙箱或缓存残留。


## 2026-11-26T20:06:59+00:00 · [backend-byok] 已验证并写回

写回文件（2）：services/platform/src/career_sim/usecases/evaluation.py, services/platform/tests/test_dispatch_consent.py

【源码实现】仅修改 services/platform/src/career_sim/usecases/evaluation.py 和 services/platform/tests/test_dispatch_consent.py。发布端将 digest_of(pack) 与原比较身份共同写入现有 SHA-256 哈希；读取端保留当前内容与 Release.digest 的一致性检查，并使用同一内容摘要核对发布时冻结值。公开 comparisonKey 结构、数据库结构及 AssessmentSnapshot.content_digest 的作答摘要语义均未改变。
【本次实测】修复前新增回归首例在改写角色内容并同步更新 Release.digest 后实际返回 200，而预期为 409，确认缺口；该失败仅为修复前证据，不列入 checks。修复后新增 32 项同版本内容漂移回归和 4 项旧格式哈希拒绝回归，覆盖 mock、synthetic-test 两种离线标签及普通读取、导出两条路径。定向 44 项回归通过；终态非 PostgreSQL 全量结果为 1175 passed、181 deselected，耗时 726.29 秒；mypy 对 72 个源文件检查通过。Ruff 初次从仓库根运行因源码目录识别报导入排序问题，改为平台目录运行后通过，未为此改动既有导入布局。新增回归确认拒绝时返回脱敏的 409/REPORT_NOT_READY/retryable=false，报告与会话状态、作答摘要、Job/Sample 集合保持不变，无新增模型调用；恢复原内容或冻结值后可正常读取。
【范围及收尾】实际 Git 基线为 f16a645，不沿用旧交接中的其他提交号或历史测试数量。本次临时测试文件和 mypy 缓存均限定于 services/platform/.tmp/backend-byok-step16，已清理。最终空白检查通过，工作树恰好只有上述两个文件修改，无未跟踪产物；未提交、推送或修改根文档及其他泳道。
【验证边界】本次使用合成数据、SQLite 和离线供应商替身，未运行真实 PostgreSQL、Windows 系统凭据集成测试、真实供应商调用、安装包或真人研究验收；历史通过数字不作为本次证据。


## 2026-11-26T20:08:17+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码与说明变更
- apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:552：将保存身份切换场景扩展为 200、503、network-error 三个独立分支。访客账号页稳定后，确认仍是同一原 PUT，且尚无完成或失败事件，再针对原 Fetch requestId 合成 ConnectionFailed。
- 按原 networkId 等待 Network.loadingFailed，核对 net::ERR_CONNECTION_FAILED、非导航取消且没有 Network.loadingFinished；随后作 650ms 有界观察，重验访客身份、完整身份/目录请求序列、账号与新匿名 CSRF 隔离。
- 复用真实保存、退出、创建访客和账号导航，确认 performance.timeOrigin 不变；隐藏 DOM、全部输入框当前值、URL、localStorage/sessionStorage 中均无旧配置、提交模型、Key、统一网络错误或成功播报，旧表单与未保存提示不恢复，也无额外配置或模型请求。
- apps/desktop/README.md：更新为 17 个业务场景、18 个测试节点；新增精确覆盖说明，将先前 DELETE 实测明确标记为历史，记录本次 PUT 实测并保留未验证边界。
- 现有 save() 卸载防护未复现缺陷，因此未修改生产组件、API 客户端、公共浏览器驱动或依赖。

## 2026-11-26 本次实测
- test:browser:byok：重新静态构建成功；真实 Chrome 中 17 个业务场景全部通过，Node test 18/18（含父测试），失败、取消、跳过均为 0。
- verify：ESLint、TypeScript、95/95 项离线 UI 测试、130/130 对主题对比度与静态构建全部通过；构建输出显示 14/14 静态页面生成完成。
- Windows 空白检查通过。最终差异仅限上述两个允许目录内文件；无 account-browser-* 临时目录残留，浏览器测试的进程和短时静态服务清理由既有测试钩子执行且未报错。
- 本轮没有中途测试失败或生产缺陷修复；未启动真实后端、数据库或供应商调用，未读取真实 Key，未执行安装包或原生保存验收。

历史 README 中较早的测试数字不作为本次证据；本次通过结果以上述实际命令输出为准。


## 2026-11-26T20:16:43+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

旧实现的 57 次等级内存变异均进入证据索引和评分，其中 21 次抛转换异常，36 次报错后仍生成可消费说明；另确认冻结等级 1 仅改为 true 可零错误通过。新增回归在旧实现上实际产生 92 个断言失败、41 个异常，作为开发期红灯证据，不计入 checks。现于 content/tools/validate_content.py:689 将 observed 的 level 校验前移至该项索引赋值之前：只接受非布尔的 1–5 整数，非法时报告准确路径并立即返回，不进入拒收、证据、Schema 或评分，也不生成成功说明；删除原后置重复检查，未改变评分公式或其他状态政策。新增 11 个测试方法，覆盖 133 个负向检查及 31 个对照；新增 18 条 CLI 单字段负例，并同步 README 与源码核对记录。定稿后全部 150 个内容测试方法通过（138.870 秒）；CLI 的九份冻结样例、120 条负例及 golden 比对全部通过，digest 保持 sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58。最终 diff 审查及 Git 检查确认仅修改 content/tools/validate_content.py、content/tests/test_validate_content.py、content/negative/cases.json、content/README.md、content/reviews/c01-source-review-2026-11-26.md；无暂存或未跟踪文件，冻结发布、样例、catalog、草稿、contracts、生产代码及其他目录不变。Windows 空白检查通过。本轮没有访问数据库或外部服务，没有提交、推送或发布。


## 2026-11-26T20:16:57+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/test_e2e_joint_harness.py, research/HANDOFF.md

### 源码与修改
- `qa/test_e2e_joint_harness.py:1439` 新增恢复 helper 及两个入口测试，保留真实 ApiClient 和该次 poll_until。
- 首次响应只改为 HTTP 503、保留合法就绪正文，确保测试能够固定 HTTP 状态护栏；这是受控对抗输入，不是真实服务行为声明。
- 验证恰好一次 sleep(1.5)、两次终态 GET，恢复后报告绑定原会话/快照/发布包，报告与快照计数均为一。
- 验证每个 HTTP 连接关闭一次、两份独立 Worker 各启动/停止一次、两次引擎释放；CLI 使用真实汇总返回 0，后续错引入口仅记录调用。
- 仅修改 qa/test_e2e_joint_harness.py、qa/README.md、research/HANDOFF.md。HEAD 保持 9a9d4ee，无暂存、提交或推送。

### 本次实测
- 新增恢复定向 2 项、timeout_retry 23 项、全部 QA 127 项通过，无失败、无跳过；子集不与总数相加。
- research pytest 与隔离 unittest 分别通过同一套 121 项，不重复累计；四类统计内嵌算式自检通过。
- 新增测试首次执行即通过；文档定稿后上述验证再次通过。AST、Windows 兼容空白、文件尾换行、修改范围及临时/缓存残留检查通过。

### 历史与未验证
历史结果已保留并明确区分。未修改 QA 入口、统计实现、架构或 BYOK；未运行真实 API/Worker/PostgreSQL、浏览器下载、真实供应商或真人研究，也未访问真实业务数据或启动额外 agent/长期服务。


## 2026-11-26T20:21:59+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码实现
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:552`：新增独立的迟到 `412 STALE_REVISION` 场景，使用唯一合成冲突文案及 `retryable=false`。保留原 PUT 的 200、503、传输失败和全部 DELETE 覆盖。
- 原 PUT 在真实退出、创建访客和返回账号页期间保持在途；访客页稳定后才释放原响应，等待原 `networkId` 的 `Network.loadingFinished`，再观察 650ms。
- 复用身份、完整请求序列、CSRF、同文档导航及残留断言；检查隐藏 DOM、input/textarea 当前值、URL、localStorage 和 sessionStorage，不放宽请求护栏。
- `apps/desktop/README.md:563`：更新为十八个业务场景、十九个测试节点，补充覆盖说明和本次实测，原传输失败结果明确保留为历史记录。
- 未修改生产组件、API 客户端、公共驱动或依赖；未复现需要修复的生产缺陷。

## 本次实测
- BYOK：18 个业务场景、19/19 节点通过，失败、取消、跳过均为 0。新增 412 未触发配置重读或其他额外业务请求，未恢复旧表单、配置或 Key，也未显示旧错误、保存成功或成功播报。
- verify：lint、类型检查、95/95 项离线 UI、130/130 对主题对比度及静态构建通过；构建报告生成 14/14 静态页面。
- Windows 空白检查通过；最终差异仅涉及允许目录内上述两个文件。
- 浏览器测试清理钩子无错误，最终 `apps/desktop/.next/account-browser-*` 残留为 0。
- 本轮无中途测试失败。其他浏览器套件未复跑，未计为本次通过。

## 执行边界
仅使用合成身份、配置及非真实 Key；未启动业务后端或数据库，未访问真实供应商或系统凭据，未提交、推送或对外发布。


## 2026-11-26T20:28:29+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/test_e2e_joint_harness.py, research/HANDOFF.md

修改仅限 qa/test_e2e_joint_harness.py、qa/README.md、research/HANDOFF.md，共新增 253 行、删除 1 行；未修改 QA 入口、产品实现、统计源码、架构或 BYOK。

新增测试验证：故障阶段零报告、授权重试、原快照复用、REPORT_READY 与最终报告身份绑定先通过，然后仅第二份引擎的 reports 计数 execute 抛出合成异常。直接入口传播同一异常对象；CLI 返回 1、隐藏原始异常与凭据，不调用后续错引场景或正常汇总。验证两份独立引擎/连接、两份独立 Worker 和全部 HTTP 连接的清理及事件顺序；异常后不执行快照计数，不记录最终数量检查成功。

文档定稿后的终态结果：新增定向 2 项通过，timeout_retry 25 项通过，全部 QA 129 项通过，均无失败、无跳过；2 项包含在 25 项中，25 项包含在 129 项中，不相加。研究 pytest 与隔离 unittest 分别通过同一套 121 项，不重复累计；metrics 四类内嵌算式自检通过。

最终审计通过：仅上述三文件改动，HEAD 仍为 5fc2466，无暂存或未跟踪文件；Python AST、文件尾换行和 Windows 兼容空白检查通过；无字节码、pytest 缓存、离线沙箱或根 verification 残留。开发期间无变化编辑被工具拒绝，未造成文件变更；本轮没有测试失败。

未连接真实 API、Worker、PostgreSQL 或供应商，未使用真实用户/研究数据，未启动额外 agent 或长期服务，未提交、推送或发布。


## 2026-11-26T20:35:15+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 源码实现
- 在 `content/tools/validate_content.py` 的 observed 等级门之后、指标索引赋值之前，要求 evidence 为非空数组；缺省、非数组或空数组均报告准确字段路径并立即返回。
- 移除后置的假值默认及只记错误分支；合法数组继续原有来源定位、短引唯一性和评分检查，不修改评分规则。
- 新增 9 个回归方法、131 个子例：111 个负向检查及 20 个对照，覆盖下游不调用、无成功说明、输入不变、合法多引用和非 observed 不新增必填证据。
- 原 status 枚举对照显式准备合法证据数组，保留受控停止与原有断言。新增 14 条 CLI 单字段负例，更新 README 与源码核对记录。

## 本轮实测
- 修复前真实入口的 36 次内存变异：9 次 TypeError、6 次 AttributeError，另 21 次报错后仍复算评分并生成成功说明；输入均未改变。
- 新增回归在旧实现上实测 85 个断言失败、26 个执行错误。此类开发期失败不计入终态 checks。
- 全部文件定稿后，159 个内容测试在 153.639 秒通过；CLI 全部 134 条负例按预期拒绝，九份冻结样例和黄金发布夹具通过。
- 发布 digest 保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查及五文件范围检查通过；Git 状态仅显示预期的五个 content 文件修改，无新增未跟踪文件。冻结部件、样例、catalog、草稿、contracts 和生产代码未改。

## 边界
历史小步记录保留原始数字，不冒充本轮结果。本次未访问数据库、供应商、真实用户数据或密钥，未启动其他 agent、后台服务或长期进程，未提交、推送或外发。


## 2026-11-26T20:37:32+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码实现
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:699`：DELETE 参数化新增 `412 STALE_REVISION`，使用唯一旧冲突文案、独立 requestId 和 `retryable=false`；既有 204、503、传输失败与全部 PUT 覆盖保留，未放宽公共断言或超时。
- `apps/desktop/README.md:808`：新增本轮实测记录，更新为十九个业务场景、20 个 Node 测试节点，将上轮 PUT 412 结果明确保留为历史记录。
- 现有 `remove()` 成功、catch、finally 的卸载防护未复现缺陷，未修改生产组件、API 客户端、公共驱动、依赖或 package.json 脚本。

## 本轮终态实测
- 最终工作树重新运行 `test:browser:byok`：19 个业务场景及父测试全部通过，20/20，无失败、取消或跳过。新增 DELETE 412 场景通过；原 DELETE 204/503/传输失败及 PUT 200/503/412/传输失败均通过。
- 原 DELETE 保持在途至访客账号页稳定，按原 networkId 等到 Network.loadingFinished 后观察 650ms；身份请求序列、账号与新匿名 CSRF 隔离、同文档导航及隐藏 DOM/表单值/URL/存储检查通过，无旧配置、Key、旧错误、恢复表单、假成功、成功播报或额外业务请求。
- `verify` 全部通过：lint、类型检查、95/95 项离线 UI 回归、130/130 对主题对比度、14/14 静态页面生成。
- Windows 兼容空白检查通过；最终 Git 差异仅两个允许目录内文件，共 42 行新增、12 行删除。独立检查 `.next/account-browser-*` 残留为 0。

## 历史与边界
- 当前实际 Git 基线为 `ece8a7b`，不是旧交接所述的 `c24ef9c`；本轮未提交、推送或改写历史，未修改 docs/AUTOPILOT_* 或其他泳道。
- 上轮 19/19 等历史记录不充当本轮新增场景证据；本轮结论来自最终工作树重新执行的命令。
- 仅验证真实 Chrome 中生产前端与合成 API 回执的客户端隔离；未调用真实供应商、后端数据库或系统凭据。其他浏览器套件未复跑，不能据此认定真实训练评分、服务端删除取消/回滚/完成、凭据状态、JavaScript 堆物理清零、Tauri 原生保存/异常退出、安装验收、专家审核或研究验收已完成。


## 2026-11-26T20:39:49+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码与新增覆盖
仅修改 `qa/test_e2e_joint_harness.py`、`qa/README.md`、`research/HANDOFF.md`。

新增两个测试方法，覆盖 `(reports, snapshots)` 为 `(0,1)`、`(2,1)`、`(1,0)`、`(1,2)` 时的直接入口与 CLI，共八次受控入口调用。验证只有最终数量检查失败，保留精确计数证据；直接入口正常返回，CLI 执行真实汇总、显示 8/9 通过并返回 1，不误走异常出口。同步核对 SQL、原会话参数、scalar 调用、HTTP 连接关闭、独立数据库连接/引擎和 Worker 替身清理及顺序。

现有数量断言本来正确；本步只补回归，不声称修复产品缺陷，未修改 QA 入口、产品实现、统计源码、架构或 BYOK。

## 本次终态实测
- 新增专项：2 项通过，内部八次入口调用。
- timeout_retry 专项：27 项通过。
- QA 全量：131 项通过，无失败、无跳过；上述专项已包含其中，不相加。
- research：同一套 121 项分别通过 pytest 与隔离 unittest，不累计为 242 项。
- metrics：α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率四类内嵌算式自检通过。
- 11 个 QA/research Python 文件 AST 解析通过；三个变更文件 UTF-8、文件尾换行检查通过。
- Windows 兼容空白检查通过；精确确认仅三个允许文件变更，无暂存、无未跟踪文件，HEAD 仍为 `eef098b`。
- QA/research 内无字节码、pytest 缓存或临时沙箱残留，根验证/缓存目录无残留。

所有上述终态检查均在文档定稿后执行。本轮没有测试失败；执行前曾修正未运行版本中的汇总预期，不作为失败复现。历史查询异常等记录已明确标为历史，不计入本步新增。

## 未验证边界
网络、数据库、Worker 和轮询均使用受控替身。未运行真实 API/Worker/PostgreSQL、浏览器/桌面、前端构建、真实供应商、系统凭据或真人研究验收；离线通过不代表在线端到端、量表有效性或专家审核完成。


## 2026-11-26T20:46:30+00:00 · [backend-byok] 已验证并写回

写回文件（4）：services/platform/src/career_sim/usecases/evaluation.py, services/platform/src/career_sim/worker/handlers.py, services/platform/tests/test_dispatch_consent.py, services/platform/tests/test_evaluation_pipeline.py

## 源码实现
- 已核对并保留继承实现：Judge 派发前、成功与失败回写、报告发布及读取统一核验发布内容身份；内容与摘要同步改写后，也不能用旧样本继续评分或发布。
- 本次实际编辑位于 `services/platform/tests/test_dispatch_consent.py:1162`：将不存在的 `retry_wait` 断言改为队列真实使用的 `pending`，并补验首次尝试次数、超时错误码及退避期间零派发。没有为迎合测试修改生产队列。

## 本次实测
- 两个定向测试文件全部通过，覆盖内容漂移后停止后续派发、晚到成功与失败结果丢弃、缺失或错误样本指纹拒绝消费、报告读取和导出恢复原始指纹后的只读恢复。
- 完整非 PostgreSQL 回归：**1290 passed，181 deselected**，耗时 **824.63 秒**，命令退出码 0。
- mypy：**72 个源文件无问题**；四个变更文件 Ruff：**全部通过**。
- Windows 空白检查通过；最终范围核验确认仅四个平台文件变化，完整回归创建的副本内临时目录已清理。
- 验证使用合成数据、SQLite 和纯离线供应商替身；`synthetic-test` 标签不代表真实模型。

## 中间排查与历史区分
- 继承现场的首次定向运行因测试将技术重试状态写成 `retry_wait` 而失败；检查 `JobQueue.fail` 后确认真实约定为 `pending` 加延迟调度，现已修正并通过回归。该失败不列入最终 checks。
- 先前交接中的历史通过数没有作为本次验收证据；以上结果均来自本次最终代码定稿后的运行。

## 尚未验证
- 未运行 PostgreSQL 测试、真实供应商调用或系统凭据集成；没有据此宣告整个泳道完成。


## 2026-11-26T20:51:07+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 修改与证据
- `qa/e2e_joint_acceptance.py:433` 新增共享 `_report_score_matches()`，供完整链路与超时重试最终报告使用：complete 必须有 0–100（含端点）的有限 int/float，拒绝 bool；partial/insufficient 只允许分数缺失或 null；非法质量失败。不推导质量、不重算维度权重、不宣称完整 Schema 验收。
- `qa/test_e2e_joint_harness.py:1230` 起新增 5 个测试方法：两条路径各验证 8 个合法和 46 个非法输入，加 CLI 布尔分数负例，共 109 次受控入口调用，不是 109 个独立测试。覆盖缺失值、类型、端点、小数、越界及非有限数；NaN/±Infinity 仅为对抗输入。
- 修改前，新增 CLI 回归以 `AssertionError: 1 != 0` 失败，证明旧验收脚本对布尔分数错误返回成功；这是开发过程证据，不列入终态 checks，也不声称产品评分缺陷。
- 修复后 CLI 真实汇总为 8/9、返回 1，仍调用一次受控错引入口；该入口本身不执行。超时用例核对 Worker start/stop 各两次、两次引擎释放及零 HTTP 连接残留，均为 mock 证据。完整链路另检查两次删除和 CSRF，非法输入可同时触发其他一致性失败。

## 文档定稿后的终态验证
- report_score：6 项通过，包含新增 5 项和既有 1 项；timeout_retry：30 项通过；全部 QA：136 项通过，均无失败、无跳过。两个定向集合有交集，均包含于全部 QA，不累计。
- 研究 pytest 与隔离 unittest 分别通过同一套 121 项，不算 242 个不同测试；四类统计内嵌算式自检通过。
- 联合验证将临时环境变量、Python 临时目录缓存和 PG 启动器 ROOT 限于 research 沙箱，退出后清理；禁用字节码、pytest 缓存与第三方插件自动加载。
- AST/编译、UTF-8、尾部换行、Windows 兼容空白、修改范围及临时残留审计通过。只有 4 个预期文件改变，均在 qa/research；无暂存或未跟踪文件，无测试沙箱/缓存残留。
- 已更新 `qa/README.md` 与 `research/HANDOFF.md:1`，历史记录与本次结果已区分。未改产品后端、契约、统计源码、架构或 BYOK，未提交或推送。


## 2026-11-26T20:52:44+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

【源码与测试增量】修改 apps/desktop/scripts/tests/browser-byok-recovery.test.mjs：增加第二合成正式账号、独立连接及合成口令/Key；身份拦截仅为该场景放行严格的登录正文及 B 的独立只读 GET，访客原限制保持不变。新增场景通过真实退出按钮、欢迎页登录链接、生产登录表单及账号导航完成切换，不直接改认证 store，不重载页面。B 的独立响应先在浏览器网络栈完成，加载配置并输入模型/Key 草稿后，才释放 A 的单一原 GET；等待 A 原 networkId 的 Network.loadingFinished，再观察 650ms。检查 B 身份、配置和草稿、按钮与编辑状态不变，隐藏 DOM、表单当前值、URL、浏览器存储无 A 残留或旧成功播报；精确核对身份请求序列、退出及匿名登录 CSRF 隔离、不同请求网络身份和 performance.timeOrigin 不变，观察范围内无额外配置读取、自动写入或模型调用。
【本次实测】测试代码定稿后重新运行 test:browser:byok：二十个业务场景、含父测试共 21/21 节点通过，无失败、取消或跳过。verify 通过 lint、TypeScript、95/95 离线 UI 回归、130/130 对比度检查及 14/14 静态页面生成。Windows 空白检查通过；范围审计确认仅修改上述测试文件与 apps/desktop/README.md，共 183 行新增、25 行删除，无未跟踪文件；apps/desktop/.next/account-browser-* 目录无残留。
【历史与文档】README 已新增第二十场景和本轮结果，将既有 DELETE 412 的 20/20 节点结果标为先前记录，不作为本轮证据。实际 Git 基线为 a5c3e63；未提交、推送或改写历史。生产组件、API 客户端、公共浏览器驱动、依赖、package.json 脚本及超时均未修改。
【边界】本轮只验证合成 API 响应下的客户端隔离，未访问真实供应商、后端、数据库或 Windows 凭据管理器。其他浏览器套件未复跑；正式账号切换的旧 GET 失败、旧 PUT/DELETE、付费测试、同页身份刷新、跨标签页、真实凭据生命周期、Tauri 原生保存/异常退出及安装验收均不能据此视为通过。DOM/存储检查不证明 JavaScript 堆物理清零，也不证明服务端事务取消、回滚或完成；不构成专家审核或研究证据。


## 2026-11-26T20:54:33+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

## 源码实现
- `content/tools/validate_content.py:698` 增加四行检查：observed 的非空 evidence 数组中，每项必须为对象，否则报告指标／证据两个准确零基索引并立即返回。非法项不进入拒收声明、证据索引、Schema 或评分，不生成成功说明。
- `content/tests/test_validate_content.py:998` 新增 8 个方法、153 个子例：129 个非法单项检查及 24 个对照。对照包含 6 个无效来源拒收，未将它们统称为合法样例；合法对象继续原有来源和评分路径，输入保持不变。
- `content/negative/cases.json:1012` 新增 13 条单项最小变异，负例总数 134→147。README 与内容核对记录已同步，历史数字保留。

## 复现与开发期记录
- 修复前 33 次内存单项变异全部抛 AttributeError；证据索引调用 33 次，Schema 调用 44 次，评分调用 0 次，输入均未改变。未将异常描述为静默接受。
- 新回归在旧实现下产生 36 个断言失败、93 个执行错误；修复后开发期定向 8 个方法通过。这些过程结果不计入终态 checks。

## 定稿后实测
- 全量 unittest：167 个测试通过，耗时 167.628 秒，最终退出码 0。命令超过工具 120 秒前台等待窗口后自动托管至结束，已核对完成通知及日志中的 OK。
- CLI：147 条负例均按预期报错；9 份冻结样例、发布包 Schema、业务检查及 golden 比对全部通过。
- digest 保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查通过；最终工作区仅上述五个预期 content 文件有未提交修改，无新增文件。冻结发布、样例、catalog、草稿、contracts、生产代码及根交接文件均未改动。

## 未验收边界
本步只验单项是否为对象，不完整验收其字段集合、字段值／引用、数量上限或语义相关性，不改非 observed 附加字段政策及评分规则。专家审核、真实模型质量、跨题等值、D1.1 多轮等级合并及真人研究许可没有新增证明。


## 2026-11-26T21:04:18+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 修改内容
- 仅修改 `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs` 和 `apps/desktop/README.md`。
- 将既有正式账号 A→B 场景参数化为 200、503 两种迟到响应。新增 503 使用唯一错误文案及 `retryable: true`，未改变既有成功路径。
- 保持 A 原 GET 在途，先完成真实退出、生产表单登录 B、B 独立配置读取及模型/Key 草稿编辑，再释放 A 的旧响应。绑定原请求网络身份，等待其 `Network.loadingFinished` 后再观察 650ms。
- 验证 B 的身份、配置、草稿、编辑状态及按钮状态不受旧错误或旧 finally 影响；检查隐藏 DOM、表单值、URL、浏览器存储、精确请求序列及分阶段 CSRF，未发生额外重试、配置写入或模型调用。
- 新增场景未复现生产缺陷，因此未修改生产组件、API 客户端、公共浏览器驱动、依赖、package.json 脚本或测试超时。

## 本次终态验证
- `pnpm --dir apps/desktop test:browser:byok`：通过。21 个业务场景，含父测试共 22/22 节点通过，失败、取消、跳过均为 0。
- `pnpm --dir apps/desktop verify`：通过。包含 lint、TypeScript 检查、95/95 离线 UI 回归、130/130 对比度检查及 14/14 静态页面生成。
- README 记录完成后再次执行 Windows 空白检查，通过；最终 Git 状态仅上述两个修改文件，无未跟踪文件输出。差异为 143 行新增、107 行删除，测试文件的大部分行变动来自参数循环的缩进。

## 证据边界
- 本次是生产前端配合 CDP 合成 API 响应的客户端隔离回归，不证明真实服务端权限隔离、系统凭据生命周期或任意未来时刻均不会重试。
- 浏览器套件通过了其自带进程及临时目录清理断言；未另行审计所有历史临时目录。
- 未访问真实供应商、后端、数据库或 Windows 凭据管理器；未运行其他浏览器套件，未启动额外 agent 或长期服务，未提交、推送或发布。


## 2026-11-26T21:07:15+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- `qa/e2e_joint_acceptance.py:1322`：在 run_timeout() 既有最终报告复合检查中增加严格条件 `retry_report.get("state") == "REPORT_READY"`，并输出状态证据。检查名称、项数、HTTP/身份绑定/质量分数条件、最终数量检查、finally 和 CLI 汇总逻辑不变。
- `qa/test_e2e_joint_harness.py`：合法默认报告替身补入 state；新增3个测试方法。complete、partial、insufficient 正例各一次；18种缺失/非法状态分别走直接入口与 CLI，共39次受控调用，不是39个测试方法。只改最终报告状态，会话仍保持就绪。
- 非法状态只使最终报告复合检查失败；CLI 真实汇总显示8/9并返回1，stderr为空，同时核对提交/重试次数、CSRF、连接残留及共享替身清理计数。Worker启停各两次、引擎释放两次不是独立真实进程或数据库生命周期证据；轮询为单次谓词替身，后续错引入口仅记录调用。

## 本次终态实测
- state定向：3项通过；timeout_retry定向：33项通过；全部QA：139项通过，无失败、无跳过。三个集合依次包含，不相加。
- research pytest：121 passed；隔离unittest：同一套121项通过，不累计为242项。
- metrics.py自检：α、ICC(A,1)、简化ANCOVA d、覆盖率/拒收率四类内嵌算式通过，不是测量有效性或真人研究证据。
- 文档定稿后已重新执行上述验证。上一轮QA136等结果只保留为历史，不替代本次实测。

## 开发过程中的失败与处理
- 加护栏前，CLI定向1个测试方法内18个负例均以 `AssertionError: 1 != 0` 失败，证明旧QA入口对非法报告状态错误返回0；这是验收漏检，不是已复现的产品报告生成缺陷。
- 中途一次全树缓存审计因扫到 services/platform/.deps 下的 __pycache__ 而失败；git check-ignore确认该依赖缓存被忽略。未越界删除或改写，也不认定其由本步生成。最终残留审计明确限定为qa/research及仓库根层的测试沙箱、Python/pytest缓存，已通过，不声称全仓无依赖缓存。
- 上述修改前复现和中途审计失败仅记过程，未放入终态checks。

## 最终范围审计
真实基线HEAD为 `abf2e81`。最终仅4个文件改变：qa/e2e_joint_acceptance.py、qa/test_e2e_joint_harness.py、qa/README.md、research/HANDOFF.md；204行新增、12行删除。Windows兼容空白、Python AST、UTF-8和文件尾换行检查通过；无暂存或未跟踪文件，泳道目录和根层无所检查的测试残留。未改后端、契约、metrics.py、研究测试、架构或BYOK；未提交、推送、发布或启动额外agent/长期服务。


## 2026-11-26T21:13:44+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码实现
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:535`：正式账号切换参数由 200/503 扩展为 200/503/network-error。B 的独立 GET 完成且模型/Key 草稿稳定后，才对 A 的原 Fetch 请求注入 ConnectionFailed。
- 按 A 的原 networkId 等待 Network.loadingFailed，核对 net::ERR_CONNECTION_FAILED、非导航取消且没有 Network.loadingFinished；随后观察 650ms，复核 B 状态、严格请求序列、CSRF、同文档导航及敏感残留。
- `apps/desktop/README.md:565`：覆盖计数更新为 22 个业务场景、23 个测试节点；补充传输失败边界及本轮实测，将上一轮 503 结果明确保留为历史。

## 本次实测
- BYOK 浏览器回归：23/23（含父测试），0 失败、0 取消、0 跳过。原有 200/503 及其他场景均保留并通过。
- desktop verify：lint、类型检查、95/95 离线 UI 回归、130/130 对比度检查、14/14 静态页面生成通过。
- Windows 空白检查通过；最终 Git 状态仅有上述两个 apps/desktop 文件修改。
- 无中间测试失败；未修改生产组件、API 客户端、公共驱动、依赖、脚本或超时，未提交、推送或发布。

## 未验证范围
- 其他浏览器套件未复跑；未启动真实后端或数据库，未访问真实供应商或 Windows 凭据管理器。
- A→B 旧 PUT/DELETE、其他 HTTP 错误、同页身份刷新、跨标签页同步、真实凭据生命周期、Tauri 原生保存/异常恢复及安装验收仍缺本轮证据。
- 本轮只证明合成 API 边界下的客户端隔离，不证明真实断网、服务端会话/权限隔离、事务取消/回滚/完成、JavaScript 堆物理清零或模型质量。


## 2026-11-26T21:15:08+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

### 实现与回归
- `content/tools/validate_content.py:702` 新增四行防护：observed 证据的 utteranceId 缺省、空串或非字符串时，报告准确的指标／证据双零基字段路径并立即返回；不进入证据索引、原因／候选 Schema、维度复算或成功说明。
- 不做类型转换、trim 或嵌套身份提取；不套用完整候选 Schema，不改变非空未知来源的既有处理、评分规则或非 observed 政策。
- 新增 8 个测试方法；终态运行并实际计数为 140 个子例，其中 104 个负向、36 个对照，覆盖前置退出、真实下游调用及输入不变性。
- 新增 14 条独立 CLI 单字段负例；断言确认 case 名唯一，每条只变异 good 样例的一个 utteranceId，原有 147 条负例及元数据完整保留。
- README 和源码核对记录已同步实现、复现过程、计数及验收边界。

### 开发期证据（不计入终态 checks）
- 修复前 36 次真实入口变异：12 次不可哈希 TypeError，另 24 次已报来源错误但仍继续评分及说明；全部输入不变，并非全部静默接受。
- 新回归在旧实现上产生 81 个断言失败、23 个执行错误；修复后开发期定向 8 方法通过。

### 终态验收
- 全部 175 个内容测试通过，耗时 195.240 秒；AST 独立计数确认校验器 134 个、全部内容 175 个方法。
- CLI 的 161 条负例全部按预期报错；9 份冻结样例通过；组装包与 contracts golden 完全一致。
- 冻结 digest 保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`。
- Windows 空白检查通过。Git 范围断言确认相对 HEAD 仅五个预期文件变化：`content/README.md`、`content/negative/cases.json`、`content/reviews/c01-source-review-2026-11-26.md`、`content/tests/test_validate_content.py`、`content/tools/validate_content.py`。无暂存或未跟踪文件，其余受版本控制路径均未改变。
- 未修改冻结发布、九份样例、catalog、草稿、contracts、生产代码或根交接；未访问数据库、供应商、密钥或真实用户数据，未启动额外 agent 或长期服务，未提交、推送或外发。


## 2026-11-26T21:21:54+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- qa/e2e_joint_acceptance.py:1184 保存提交前 COMPLETE 轮次；最终报告要求六轮齐备，并复用原有证据 helper 核对已确认 student 句段。增加 criteria 类型防御，不重复实现证据算法。
- qa/test_e2e_joint_harness.py:1248 起新增辅助断言与 4 个测试方法，内部共 27 次受控调用，覆盖 Unicode 句段局部偏移、多证据、错引、畸形报告、不合法来源及未完成轮次。
- 保留既有报告绑定、state、质量/分数、最终数量、资源清理及 CLI 汇总结构；场景仍为 9 个验收检查项。

## 本次终态实测
- 新增证据定向：4 项通过；超时重试：37 项通过；全部 QA：143 项通过，均无失败、无跳过。三个集合依次包含，不相加。
- 研究 pytest 与隔离 unittest 分别通过同一套 121 项，不累计为 242；四类统计内嵌算式自检通过，未修改统计实现或新增研究结论。
- CLI 错引负例确认真实汇总显示 8/9，并返回 1，不被后续成功覆盖。HTTP、数据库、Worker 及本步轮询均为受控替身；清理计数不是真实资源生命周期证据。
- 最终审计确认仅修改 qa/research 内预期的四个文件，HEAD 仍为 b0929cc，无暂存或未跟踪文件。两份 Python 修改通过 AST；四文件 UTF-8、文件尾换行及 Windows 兼容空白检查通过。qa/research 与仓库根层无测试沙箱或 Python/pytest 缓存残留；未处理其他泳道依赖缓存。

## 开发过程与历史记录
- 修复前 CLI 错引回归曾以 AssertionError: 1 != 0 复现旧入口错误放行；这是 QA 漏检，不是产品生成错误报告的实证。该预期失败不列入终态 checks。
- 旧 HEAD 和测试数量保留为历史，不计作本次新增成果。未提交、推送或改写 Git 历史。


## 2026-11-26T21:26:26+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 已实现
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:535`：将正式账号切换参数最小扩展为原三个 GET 终态加一个 PUT/200 场景。
- A 通过真实表单提交保存并保留原 PUT；生产退出并登录 B，B 的独立 GET 完成、配置与模型/Key 草稿稳定后，才释放 A 的成功回执。
- 核对原请求未预先完成或失败、A/B 请求网络身份不同；等待原 PUT 的 Network.loadingFinished 后观察 650ms，再验 B 的身份、配置、草稿及编辑/按钮状态。
- 保留精确 GET/PUT/GET 序列、保存正文、CSRF、幂等头、退出后匿名 CSRF 重建、同文档导航及隐藏 DOM/表单值/URL/存储/成功播报检查。读取辅助函数的 CSRF 默认期望仍为 0，只有已明确保存的场景期望为 1。
- README 更新为 23 个业务场景、24 个测试节点；上轮 23/23 记录已标为历史。

## 本次终态验证
- BYOK：**24/24 节点通过**，0 失败、0 取消、0 跳过；父测试约 **86.64 秒**，保留原 90 秒超时和 650ms 观察窗口。
- verify：lint、类型检查、**95/95** 离线 UI 回归、**130/130** 对主题对比度、**14/14** 静态页面生成全部通过。
- Windows 空白检查通过；最终仅 README 和 BYOK 测试两个文件有改动，均在 apps/desktop 内；无遗留 account-browser-* 临时目录。
- 本次无测试失败。未修改生产组件、API 客户端、公共驱动、依赖或脚本入口；未提交、推送或发布。


## 2026-11-26T21:33:19+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/browser_e2e_downloads.test.mjs, research/HANDOFF.md

## 实际完成
- `qa/browser_e2e_downloads.test.mjs:628`：新增两项受控时序测试，确认响应体命令已调用且未决时，断连立即结束入口；随后迟到成功或失败不改变首个错误、不读取响应体、不重发请求或重试触发。四个订阅和一个总计时器各清理一次。
- 使用 deferred Promise、受控计时器和 setImmediate；严格未处理拒绝模式覆盖迟到失败。现有实现通过，未修改下载/API 观察实现，不声称发现产品缺陷。
- 更新 `qa/README.md:11`、`research/HANDOFF.md:1`，明确本步实测与历史记录边界。

## 终态结果
- 新增定向回归：2 项通过；完整 Node 离线套件：148 项通过，包含上述 2 项，不相加。
- QA Python：143 项通过，无失败或跳过。
- 研究 pytest 与隔离 unittest：分别通过同一套 121 项，不累计为 242；四类内嵌算式自检通过。
- Windows 兼容空白检查通过；恰好修改上述三个允许范围内文件，无暂存、未跟踪文件或受检测试残留，HEAD 保持 92b3b51。


## 2026-11-26T21:37:50+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

1. 真实入口的 36 次开发期变异中，12 次数组／对象触发 TypeError，其余 24 次虽报告来源错误，仍复算六个维度并生成说明；所有输入保持不变。新回归在旧实现上产生 81 个断言失败、23 个执行错误，48 个对照通过，证实回归有效；这些开发期结果不列入 checks。
2. content/tools/validate_content.py:706 仅新增四行：在既有 utteranceId 检查之后，要求 observed 证据的 segmentId 为非空字符串，否则报告准确双索引字段错误并立即返回，不进入来源索引、Schema、评分或成功说明。不转换类型、不 trim、不新增格式正则，也不改变非空未知来源的既有处理。
3. content/tests/test_validate_content.py:1383 新增 9 个方法；终态独立运行确认 152 个 subTest 全部通过且无跳过，其中 104 个 segmentId 负向子例、12 个 utteranceId 优先级对照、36 个其他对照。CLI 新增 14 条单字段变异，现有 175 条名称唯一，原 161 条、顺序及顶层元数据不变。
4. 全量 unittest 实测 184 个方法通过，耗时 210.310 秒；其中校验器方法为 143 个。CLI self-test/check-fixture 通过，九份冻结样例及 golden 一致，digest 仍为 sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58。
5. 补充内联检查首跑误用了 content/samples/c01-good.json 路径并报 FileNotFoundError；仅将检查命令改为真实路径 content/c01/samples/c01-good.json 后重跑通过，未因此修改源码。终态 AST、子例计数、负例完整性、冻结范围与 Windows 空白检查均通过。
6. 最终仅五个既有 content 文件有未暂存修改，合计新增 422 行、删除 6 行；无暂存或未跟踪文件。冻结发布、样例、catalog、草稿、contracts、生产代码及根交接均未改动。未提交、推送、外发、启动额外 agent 或长期服务，未访问数据库、供应商、密钥或真实用户数据。


## 2026-11-26T21:44:15+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 本次进展
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:37`：四组分别包含 7/4/6/6 个业务场景，每组独立创建和清理 Chrome、静态服务、请求状态及网络记录，各保留 90 秒超时。
- AST 对比通过：13 处场景定义的名称、回调正文，以及既有辅助函数和 CDP 事件处理器均未变化；未修改生产代码、公共驱动、依赖或脚本入口。
- 浏览器实测 **27/27**，无失败、取消或跳过。四组耗时分别为 **18.95 / 15.48 / 25.17 / 31.20 秒**，最慢组距上限余约 **58.80 秒**。Node 测试总耗时约 **93.56 秒**，不含构建，不宣称提速。
- 完整 verify 通过：lint、类型检查、**95/95** 离线 UI 测试、**130/130** 对比度检查、**14/14** 静态页面生成。
- `apps/desktop/README.md:565`：已同步分组、节点数及实测结果，将旧 24/24、86.64 秒标为历史记录。
- 最终仅上述测试文件及 README 两份改动；无未跟踪文件，无 account-browser-* 临时目录遗留。各组清理钩子及 Windows 空白检查均通过。


## 2026-11-26T21:46:44+00:00 · [qa-research] 已验证并写回

写回文件（5）：research/HANDOFF.md, research/README.md, research/metrics.py, research/test_metrics.py, research/test_metrics_cli.py

## 实际实现
- `research/metrics.py`：矩阵校验后，各列减去该列首个观测，再沿用原方差与 α 公式；使用既有有限性护栏检查差值，不裁剪统计结果，不修改调用方输入。
- `research/test_metrics.py`：新增偏移、行列排列及中心化差值溢出回归；两项旧溢出拒绝测试改为去偏移后的有限结果验收。数学函数测试由 90 项增至 93 项。
- `research/test_metrics_cli.py`：新增大条目偏移的 CLI 系数与输入文件只读回归，由 31 项增至 32 项。
- 更新 `research/README.md`、`research/HANDOFF.md`，区分本次结果、历史记录、数值边界和后续线索。未修改 QA 文件或其他目录。

## 缺陷与开发过程
矩阵 `[[2**53,0],[2**53+2,1],[2**53+4,2]]` 的独立精确 α 为 8/9；旧实现返回 1.1666666666666665。先新增的三项定向回归全部失败，修复后 CLI 输出 `alpha=0.8889 k=2 n=3`。这些修复前失败仅记开发过程，不进入 checks。另一个小数探索候选正确报总分恒定、α 无定义，不作为缺陷。

## 定稿后实测
- 受限目录沙箱内 QA unittest：143 项通过，无失败、无跳过。
- 研究 pytest：125 项通过；隔离 site-packages/PYTHONPATH 的 unittest：同一套 125 项通过，不累计为 250 项。
- 四类内嵌算式自检通过。
- Node 既有离线套件：148 项通过，失败、取消、跳过均为 0。
- Windows 兼容空白检查通过；仅预期的 5 个 research 文件变更，无未跟踪文件。3 个变更 Python 文件 AST 解析通过，5 个文件均为 UTF-8、保留文件尾换行且无尾部空白。
- qa/research 内所检查的临时沙箱、CLI、下载测试目录及字节码/pytest 缓存无残留；所检查的根缓存及 verification 路径不存在。

## 边界
实际起点 HEAD 为 b1ffde0；未暂存、提交、推送或改写历史。未启动额外 agent、长期服务或真实 API/Worker/PostgreSQL、Chrome/Tauri；未执行真实模型、原生保存、安装升级或真人研究验收，未使用真实业务/研究数据、密钥或付费服务。离线替身与数学用例不构成在线端到端或研究有效性证据。


## 2026-11-26T21:56:37+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

# 进展

## 已完成变更

仅修改：
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:39`：账号组场景数由 4 调整为 5。
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:547`：新增正式账号切换 PUT/503 参数；旧保存失败使用独立错误文案、`SERVICE_UNAVAILABLE` 和 `retryable=true`，不以成功配置 DTO 充当错误体。
- `apps/desktop/README.md`：同步 24 个业务场景、7/5/6/6 分组与 28 个测试节点，新增覆盖说明及本次验收记录，明确先前 27/27 是历史证据。

未修改生产组件、API 客户端、公共浏览器驱动、依赖或 package.json 脚本；未复现或声称修复生产缺陷。

## 实际验证

- `pnpm --dir apps/desktop test:browser:byok`：24 个业务场景及 4 个父测试全部通过，28/28；0 失败、0 取消、0 跳过。
- 新增场景约 4.65 秒；四组父测试约 19.19 / 20.25 / 25.49 / 31.02 秒；Node test 总耗时约 98.69 秒，不含前置构建，不作为性能提升证据。
- A 原 PUT 在 B 独立 GET 完成、模型及 Key 草稿稳定后才释放；确认原网络身份完成后再观察 650ms。B 身份、配置、草稿及按钮状态不变，无旧错误、成功提示或播报，无自动重读、重存、删除或模型调用；敏感残留、精确请求序列、CSRF/幂等头和同文档导航断言均通过。
- `pnpm --dir apps/desktop verify`：lint、TypeScript、95/95 离线 UI、130/130 对比度及 14/14 静态页面生成通过。
- 最终语法与 Windows 空白检查通过；范围断言确认只有上述两个文件变化，无未跟踪文件，账号占位符逐字不变，未残留 `account-browser-*` 隔离目录。四组清理钩子均通过。

本轮无验证失败，未提交、推送或发布。


## 2026-11-26T21:57:10+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_validate_content.py, content/tools/validate_content.py

### 实现与证据
- `content/tools/validate_content.py:710` 增加四行检查：quote 必须为 1–120 码点字符串，否则准确报告指标／证据双零基索引并立即返回；不建立证据索引、不调用原因／候选 Schema、不复算维度或生成成功说明。保留既有来源字段错误优先级及精确唯一匹配规则。
- 开发期新增回归在旧实现上产生 96 个断言失败、15 个 TypeError；另行证实来源中唯一匹配的 121 码点短引原先零错误通过。这些开发期结果不列入 checks。
- 定稿后新增类实测 10 个方法、158 个子例通过：111 个 quote 负向子例、24 个来源字段优先级对照、23 个其他对照；覆盖 1／120／121 码点及非 BMP 字符，确认输入不变。
- 全量实测 194 个测试方法通过，耗时 214.135 秒；校验器方法数为 153。CLI 的 191 条负例全部按预期报错，九份样例、Schema、digest 与 golden 比对通过。
- 新增 16 条单字段 quote 负例，原有 175 条及顺序、顶层元数据保持不变。同步更新 README 与工程核对记录。
- 定稿后独立断言确认：仅五个允许文件变化，其余 49 个受跟踪 content／contracts 文件逐字节不变；冻结发布、九份样例、catalog、草稿未修改，无暂存或新增未跟踪文件。
- 未访问数据库、供应商、密钥或真实用户数据；未启动额外 agent、后台服务，未提交、推送或外发。


## 2026-11-26T22:02:33+00:00 · [backend-byok] 已验证并写回

写回文件（2）：services/platform/src/career_sim/usecases/evaluation.py, services/platform/tests/test_dispatch_consent.py

## 源码实现
- 已核对并保留继承的生产修复：`services/platform/src/career_sim/usecases/evaluation.py:342` 在解析 `SamplingPolicy` 前，先加载采样、核验供应商指纹及发布内容身份，避免畸形策略解析异常抢先触发技术重试。
- 已核对并保留继承的 80 个参数化用例，覆盖 8 类畸形策略、两种离线供应商标签及五种采样阶段／摘要同步组合。`synthetic-test` 仍为纯离线替身，不是真实供应商。
- 本次实际补强 `services/platform/tests/test_dispatch_consent.py`：验证失败作业不产生结果；推进时钟一小时后，报告与 Judge 均无再次派发；相关评分作业全部处于终态且释放租约；无采样阶段的原 Judge 作业被取消，尝试次数仍为 0。
- 测试同时确认没有生成报告、追加作业或改写已有样本、发布策略、发布摘要、作答与作答摘要。未修改队列状态机或增加数据库迁移。

## 本次实测
- 畸形策略定向矩阵：80 个用例全部通过；这些用例也包含在下面的核心回归中，不重复累计。
- 核心离线回归：**1335 passed、215 deselected，168.67 秒**。命令排除了 PostgreSQL、契约／内容门及系统凭据写入测试。
- 单独运行的契约／内容门：**30 passed、4 deselected，384.76 秒**，包括真实校验器子进程、负例与 golden Schema 校验。
- 上述两个互斥批次合计 **1365 个不同用例通过**，不宣称完整非 PostgreSQL 套件已全部运行。
- mypy：**72 个源文件无问题**；两个变更文件 Ruff 全部通过；Windows 空白检查通过。
- 最终范围检查确认 Git 改动均在 `services/platform`；本次核心回归生成的临时目录已清理。

## 历史记录与尚未验证
- 上一会话超时批次与更早交接中的通过数字均未作为本次验收证据。本次记录的已执行命令均退出码为 0。
- 4 个双包 CLI 长耗时用例本次未运行；未运行 PostgreSQL 集成测试，主动排除了 Windows 系统凭据写入测试。
- 未调用真实供应商、读取真实密钥、访问真实业务数据库或使用真人研究数据。真实 Actor/Judge 供应商验收与完整凭据集成不在本次通过声明中。


## 2026-11-26T22:08:02+00:00 · [qa-research] 已验证并写回

写回文件（5）：research/HANDOFF.md, research/README.md, research/metrics.py, research/test_metrics.py, research/test_metrics_cli.py

本轮起点 HEAD 为 24ecb37，起点工作树干净。独立复现确认：前测乘 1e200、后测乘 1e-200 时，数学斜率非零但转为 float 为零；正确调整后组差约 3.0000000000000005e-200，旧函数却返回 4.9999999999999993e-200。
research/metrics.py:282 现检查 cross != 0 and slope == 0，成立即抛出脱敏 ValueError，不再用假零斜率继续计算组差。没有修改公式、组别方向、返回字段、依赖、架构或 BYOK。真正零斜率及可表示的正负次正规斜率仍受支持。
新增 5 项数学函数与 2 项 CLI 测试，研究回归由 125 增至 132 项（98 项函数、34 项 CLI）。修复前新增选择集为 4 failed、3 passed；这是开发复现，不列入终态 checks。
定稿后实测：QA unittest 143 项通过；研究 pytest 132 项通过；隔离标准库 unittest 同一套 132 项通过，不重复累计；统计自检通过；既有 Node 离线回归 148 项通过，无失败、取消或跳过。AST、UTF-8/EOF、测试计数、Windows 空白、修改范围与残留审计均通过。
最终只修改 research 下的 metrics.py、test_metrics.py、test_metrics_cli.py、README.md、HANDOFF.md 五个文件；没有暂存、提交、推送、未跟踪文件或测试临时残留。未启动额外 agent、长期服务或真实数据库，未使用真实研究数据、模型密钥或付费服务。


## 2026-11-26T22:13:35+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 实现与实测
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:552`：新增正式账号 A→B 的旧 PUT/412 场景，使用 `STALE_REVISION`、独立冲突文案及 requestId、`retryable=false`。B 的配置和模型/Key 草稿稳定后才释放 A 原请求，按原 networkId 确认完成，并观察 650ms；每组 90 秒超时不变。
- README 已更新当前覆盖与实测记录，先前 PUT/503 结果明确保留为历史证据。
- 浏览器四组为 7/6/6/6：25 个业务场景加 4 个父测试，29/29 通过，无失败、取消或跳过。
- verify 全部通过：lint、类型检查、95/95 离线 UI、130/130 对比度及 14/14 静态页面生成。

## 最终审计
- 仅上述测试文件和 README 两个文件有改动，合计新增 62 行、删除 20 行；无暂存或未跟踪文件。
- 三处账号标识逐一与 HEAD 比较，确认原样保留；所有字面占位符集合不变。
- `account-browser-*` 隔离目录残留为 0。四组测试内清理钩子均已通过，未据此声称做过额外进程审计。
- 首次审计因预设基线含三个字面占位符而失败；改为逐项定位、直接比较 HEAD 后通过，未修改账号值或测试代码。


## 2026-11-26T22:20:47+00:00 · [qa-research] 已验证并写回

写回文件（5）：research/HANDOFF.md, research/README.md, research/metrics.py, research/test_metrics.py, research/test_metrics_cli.py

独立精确算术确认：当前测 SD 恰为 2**700 时，真零斜率、组效应 2**-700 对应非零 d=2**-1400；可表示非零斜率 2**-1050、组效应 2**-398 对应非零 d=2**-1098。旧函数两种情况均成功返回 d=0.0。先新增测试，修复前选择集实际为 4 failed、3 passed、132 deselected；这些开发失败未列入 checks。修复仅在除法后检查 group_effect != 0 and effect_d == 0，并抛出脱敏 ValueError，不改公式、方向或返回字段。新增 4 项函数与 3 项 CLI 测试，覆盖正负号、组别互换、行排列、输入不变性、半最小次正规数舍入到零、合法次正规 d、真零 d、脱敏失败、CSV 只读及隔离进程。终态 QA unittest 143 项通过；研究 pytest 139 项通过，隔离标准库 unittest 同一套 139 项通过，不重复累计；统计自检通过；既有 Node 离线回归 148 项通过，无失败或跳过。范围审计确认仅 research/metrics.py、test_metrics.py、test_metrics_cli.py、README.md、HANDOFF.md 改动，无未跟踪文件；AST、UTF-8、EOF、尾部空白、测试计数与临时残留检查通过。QA 临时根目录已按交接包装重定向，未留下根验证输出、缓存或字节码。


## 2026-11-26T22:32:34+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 实施结果
- 在既有正式账号切换参数中新增 `PUT/network-error`，账号组由 6 个增至 7 个业务场景，四组现为 **7/7/6/6**。
- A 的原 PUT 持续在途，直到正常退出、登录 B，且 B 的独立配置读取与模型/Key 草稿稳定后，才对原请求执行 `Fetch.failRequest(ConnectionFailed)`。
- 按原网络身份确认 `Network.loadingFailed`、`net::ERR_CONNECTION_FAILED`、非导航取消且没有 `Network.loadingFinished`，随后保留 650ms 观察，检查 B 的身份、配置、草稿、编辑状态、按钮、提示和存储不受影响，也不自动重读、写入或调用模型。
- 测试文件仅四处预期变化：场景数、新参数、方法相关等待说明和总数注释。README 已同步当前覆盖、历史证据、本次实测及剩余边界；生产组件、API 客户端、公共浏览器驱动、依赖和脚本入口均未修改。

## 终态验证
- `test:browser:byok`：**30/30** Node test 节点通过，即 26 个业务场景及 4 个父测试，0 失败、取消或跳过。新增场景约 **4.51 秒**，测试总耗时约 **107.44 秒**，不含前置构建；不作为性能提升证据。各组 90 秒超时与 650ms 观察窗口未调整。
- `verify`：lint、类型检查、**95/95** 离线 UI 测试、**130/130** 对比度检查及 **14/14** 静态页面生成通过。
- 上述命令均在测试代码定稿后运行；此后只补充 README 实测记录，未再修改测试或生产代码。
- Windows CRLF 兼容空白检查通过。最终范围审计确认仅两个预期文件修改；与 HEAD 比较确认测试文件除四处预期变化外完全保留，包括既有账号标识、全部断言和时限。
- 四组清理钩子均通过，另行目录审计确认 `apps/desktop/.next` 下无 `account-browser-*` 残留；未执行额外进程审计。

## 安全与范围
本次未启动真实后端或数据库，未访问真实用户数据、供应商或系统凭据，未启动额外 agent、守护进程或长期服务，未提交、推送或发布。没有复现或声称修复生产缺陷，也未以客户端测试替代服务端或原生凭据验收。


## 2026-11-26T22:32:48+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/browser_e2e_downloads.mjs, qa/browser_e2e_downloads.test.mjs, research/HANDOFF.md

源码实现：起点 HEAD 为 0b49a18，开始时工作树干净。确认普通 JSON.parse 会覆盖重复键前值，使含合成禁止导出内容的报告、历史文件通过原有解析后对象检查。parseJsonBytes 现保留原生语法检查，并用非递归 token 扫描和逐对象 Set 比较解码后的键名；拒绝重复键但允许不同对象复用键，不归一化 Unicode，错误消息不回显原始内容。下载及 UTF-8/base64 API 观察入口共用该护栏。该发现属于 QA 漏检，不是真实产品泄漏证据。
开发过程：先添加 14 项回归，修改前定向运行实际为 12 failed、2 passed；失败分别是 8 项解析未抛错、2 项下载及 2 项 API 观察未拒绝。此预期失败仅记录开发过程，不列入 checks。
本次终态实测：文档定稿后，新增定向 14 项及完整 Node 162 项全部通过，无失败、取消或跳过，定向包含于完整套件；受限目录包装内 QA unittest 143 项通过，研究 pytest 和隔离 unittest 分别通过同一套 139 项，不重复累计，四类内嵌算式自检通过。两份修改的 JS 文件语法检查通过。
范围审计：仅修改 qa/browser_e2e_downloads.mjs、qa/browser_e2e_downloads.test.mjs、qa/README.md、research/HANDOFF.md。Windows 兼容空白检查、Python AST、UTF-8/EOF、修改范围及临时残留审计均通过；无未跟踪文件、无暂存修改，HEAD 未变，未提交或推送。临时文件仅位于 qa/research 并已清理。
尚未验证：真实 API/Worker/PostgreSQL、Chrome/Tauri 下载、原生保存、安装升级、系统凭据、前端构建、真实供应商及真人研究。本轮均使用合成内容和受控替身；未接触真实业务库、研究样本或密钥，未调用付费服务，未启动额外 agent、守护进程或长期服务。历史交接的 HEAD 和测试数已明确标为历史，不作为本轮证据。


## 2026-11-26T22:40:50+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_expected_evidence_fields.py, content/tools/validate_content.py

### 源码实现
恢复时，中断步骤的实现已经保留在工作区；本会话未新增源码改动，而是完成独立审计和终态复验。当前变更恰为五个文件：`content/tools/validate_content.py`、`content/tests/test_expected_evidence_fields.py`、`content/negative/cases.json`、`content/README.md`、`content/reviews/c01-source-review-2026-11-26.md`。

校验器相对HEAD仅增加五行：在observed证据的必需字段与quote校验之后，拒绝五字段允许集合之外的未知键，稳定排序并报告指标／证据双零基索引，随后立即返回。允许集合为utteranceId、segmentId、quote、startCp、endCp；不把模型候选的三字段限制机械套用于expected。不改变来源错误后的既有政策、候选路径、权重、聚合、覆盖率或D1.1合并规则。

### 本次实测
- 全量content unittest实际运行通过，共205个测试方法。
- 对新增测试独立计数并执行：11个方法、151个子例通过，0失败、0异常、0跳过；其中115个未知字段负向子例，另有必需字段优先级、合法可选坐标、原有来源错误行为及九份冻结样例对照。
- CLI的九份合成样例、199条负例、Schema、digest、业务规则及contracts golden比对全部通过；正式目录仍只有C01，providerProfile仍为simulated。
- 独立断言确认原有191条负例的内容与相对顺序不变，顶层元数据不变；新增8条均为完整合法基线上的单字段set变异。
- 其余50个受跟踪content／contracts文件与HEAD逐字节一致；冻结发布部件、九份样例、catalog及草稿未修改。
- Windows空白检查及新测试文件白字符断言通过；最终仅上述五个content路径变化，无暂存改动、无测试临时目录残留。新增测试文件保持未跟踪，尚未提交。

### 调试过程与历史记录
本会话一次审计脚本误用了样例路径，产生FileNotFoundError；修正为content/c01/samples/c01-good.json后审计通过。另一次追加的--no-index检查返回1，使串联范围断言未执行；随后使用set -e及显式新文件空白断言，完整成功执行最终检查。这些过程问题未修改源码，也未列入checks。

中断文档中的旧实现115个断言失败、先前全量回归耗时等属于历史记录；本次没有重跑旧实现，也没有把历史数字充作本次验证。

### 尚未验证与授权边界
本门不校验可选坐标值的类型、范围或与真实短引位置的一致性，不代表完整EvidenceRef验收。未运行后端全套、浏览器或桌面安装验收，未调用真实模型、访问凭据、数据库或真实用户数据；未启动额外agent、后台服务，未提交、推送、发布或外发。专家审定、评分有效性、多题正式交付及真人研究均无本次新增验收证据。


## 2026-11-26T22:45:24+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/browser_e2e_downloads.mjs, qa/browser_e2e_downloads.test.mjs, research/HANDOFF.md

起点 HEAD 为 2b138d3，开始时工作树干净。qa/browser_e2e_downloads.mjs:169 仅新增注释及一条断言：base64 解码字节重新编码后必须与原字符串完全一致，固定错误消息不回显响应体。保留非 base64 分支、严格 UTF-8、重复键检查和生命周期逻辑。qa/browser_e2e_downloads.test.mjs:579 新增 10 个非规范编码负例、4 个规范编码正例、2 个规范 base64 包裹非法/截断 UTF-8 的负例。修改前定向实测 10 failed、6 passed，确认宽松解码会放行合成异常；这是 QA 漏检，不是真实产品泄漏证据。中途一次 Python 验证包装抄写多余右括号，解析时报 SyntaxError，未执行该次 Python 套件；修正命令后完整重跑通过。上述开发过程失败均不计入 checks。文档定稿后的实测：定向 16 项、完整 Node 178 项通过，无失败或跳过；QA Python 143 项通过；研究 pytest 与隔离 unittest 分别通过同一套 139 项，不重复累计；四类统计内嵌自检通过。最终只改 qa/README.md、qa/browser_e2e_downloads.mjs、qa/browser_e2e_downloads.test.mjs、research/HANDOFF.md，共 188 行新增、2 行删除；空白、UTF-8、文件末尾换行、修改范围与临时残留审计通过，无暂存或未跟踪文件。


## 2026-11-26T22:49:39+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

测试保留 A 的原 Fetch.requestId 与 networkId，经生产退出、登录 B 和账号导航，待 B 的配置及模型/Key 草稿稳定后才释放无正文 204；等待原请求 loadingFinished，再观察 650ms，复验 B 的身份、草稿、编辑及按钮状态、提示、aria-live、敏感残留和精确请求序列均不受旧回执影响。本轮浏览器 27 个业务场景加 4 个父测试，31/31 通过，0 失败、取消或跳过；四组约 18.87/34.61/25.15/31.02 秒，新增场景约 5.24 秒，Node 总约 112.38 秒，不含构建，不作为性能提升证据。完整 verify 的 lint、类型检查、95/95 UI、130/130 对比度及 14/14 静态页面生成通过。README 已记录本次结果，前轮 30/30 明确保留为历史。最终仅两个未暂存修改文件：apps/desktop/README.md 和 apps/desktop/scripts/tests/browser-byok-recovery.test.mjs，共 99 行新增、35 行删除；无暂存改动、无未跟踪文件。与 HEAD 比较确认原七个 GET/PUT 参数、原有断言操作数及顺序保留，账号循环外除计数和注释外未变；公用辅助函数、其他三组、90 秒超时和 650ms 观察均保留。未修改生产代码、依赖、脚本、根文档或其他泳道。四组清理钩子通过，独立目录检查无 .next/account-browser-* 残留；未另做系统级进程残留审计。未提交、推送、发布或启动额外 agent。


## 2026-11-26T22:56:50+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/browser_e2e_downloads.mjs, qa/browser_e2e_downloads.test.mjs, research/HANDOFF.md

## 源码实现
- 起点 HEAD 为 `3e0b653`，开始时工作树干净。
- `qa/browser_e2e_downloads.mjs:172` 新增非 base64 UTF-8 往返断言，拒绝编码改变原文的响应体；固定错误不回显内容。base64、严格字节解析、重复键及生命周期逻辑保持不变。
- `qa/browser_e2e_downloads.test.mjs:648` 新增 14 项回归：8 项孤立代理项负例、6 项合法文本正例，同时检查只读取一次、退订、输入不变及触发返回值。合法 JSON 转义、正常非 BMP、原有 U+FFFD 均保留。
- 更新 `qa/README.md:11` 和 `research/HANDOFF.md:1`；历史正文保留，并明确区分历史与本轮证据。未修改研究算法、Python 测试、产品代码、依赖或 BYOK。

## 开发复现（不计入 checks）
- 修复前定向实测 **8 failed、6 passed**，8 项均为 `Missing expected rejection`，确认旧路径接受了被替换后的内容。
- 转义正例编写期间，三次相同文本替换被工具拒绝，未写入；最终样例已通过终态测试。
- 这是受控合成输入确认的 **QA 观察器漏检**，不是实际 Chrome 异常、产品泄漏或研究发现。

## 定稿后实测
- JS 语法检查通过；新增定向 **14 项通过**；完整 Node 套件 **192 项通过**，无失败或跳过。定向包含于完整套件，不另累计。
- 受限目录包装：QA Python **143 项通过**；研究 pytest **139 项通过**，隔离 unittest 通过同一套 **139 项**，不重复累计；四类内嵌算式自检通过。
- Windows 兼容空白检查通过。审计确认恰好四个允许文件变更，UTF-8/EOF 正常、历史正文保留，无暂存或未跟踪文件，无 qa/research 测试临时目录、字节码及 pytest 缓存残留。未提交或推送。


## 2026-11-26T23:00:54+00:00 · [backend-byok] 已验证并写回

写回文件（43）：services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/prompt.c01-prompts.v1.0.0.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/release.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/role.customer-liaison.v2.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/rubric.c01-rubric.v3.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/samples/c01-bad.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/samples/c01-duplicate-quote.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/samples/c01-empty.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/samples/c01-good.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/samples/c01-medium.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/samples/c01-misquote.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/samples/c01-prompt-injection.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/samples/c01-synonymous-correct.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/samples/c01-unobserved.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/scenario.c01.v3.json, services/platform/.verification-tmp/freeze-recovery/pytest-offline-final/test_content_cli_isolates_pack0/c01/scorer-policy.v1.0.0.json

## 实现与本轮改动
- 接续并验收继承修复：AssessmentSnapshot 新增 release_content_digest；原 content_digest 继续表示作答摘要。submit_session 在提交时冻结发布内容身份，Judge 派发、写回、报告构建及读取校验该身份。
- 内容与发布摘要同时变化仍不能绕过提交快照；身份缺失或不一致时停止派发/报告处理，不从当前发布记录倒填历史身份，也不自动追加复评。
- 迁移 0005 新增可空列，旧快照保持 NULL；SQLite 测试覆盖保留历史作答摘要、重复升级、降级及再次升级。
- 本轮新修改集中于 tests/test_dispatch_consent.py：增加 prepare_release 回调，在冻结前准备正常权重和非默认版本；正常读取/导出测试同时确认作答摘要、发布内容摘要及报告比较身份保持不变。没有放宽生产门禁。

## 最终验证证据
- 后端离线核心回归：1388 passed、215 deselected，耗时 176.46 秒。明确排除 postgres、contracts 标记和 test_byok_windows.py；不能称为全部测试通过。
- mypy：72 个源文件无问题。
- Ruff：仅对本次 9 个修改/新增源文件、测试和迁移文件检查，全部通过。
- 最终 Windows 空白检查通过；tracked 与 untracked 路径核查均未发现 services/platform 之外的变更。

## 中途问题及处理
- 首次未限定 pytest 根目录，误收集工具目录：共 13 项失败，其中 6 项是后端正常测试在快照之后修改内容，7 项来自范围外工具测试。已修正后端测试时序并显式限定测试目录及配置；未修改工具代码。这些中途失败不列入终态 checks。
- 首次从仓库根运行 Ruff 时项目定位不正确，触发既有 Enum 和导入分类告警；改为从后端项目目录运行后通过，未为消除告警修改无关代码或规则。

## 范围与安全
- 实际 HEAD 为 3576141，未提交、推送或修改 Git 历史。
- 最终保留 8 个 tracked 修改文件及新增迁移 0005，均位于 services/platform。
- 已删除本轮创建的 .verification-tmp/freeze-closure，保留继承的 freeze-recovery。
- 全部验证使用离线替身及副本内临时测试数据；未调用真实供应商、未使用真实用户数据、未操作外部业务数据库。


## 2026-11-26T23:03:44+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码实现
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:556` 新增正式账号切换的 `DELETE/503` 参数；账号组由 8 增至 9，总业务场景由 27 增至 28。
- 合成错误体沿用独立旧删除错误文案及 `retryable=true`，补充删除专用 requestId；原 GET/PUT 输出保持不变。
- 复用真实确认删除、退出、登录 B 和账号导航。B 的独立读取、配置及模型/Key 草稿稳定后才释放 A 的单一原 DELETE；按原 networkId 等到 HTTP 响应完成，再观察 650ms。
- README 更新覆盖清单、计数、验收边界和本次实测；上一小步的 31/31 明确保留为历史记录。
- 未修改生产组件、API 客户端、公共驱动、依赖或脚本入口，未复现或声称修复生产缺陷。

## 本次实测
- `test:browser:byok`：32/32 测试节点通过，即 28 个业务场景加 4 个父测试；0 失败、0 取消、0 跳过。四组场景数为 7/9/6/6。
- 新增场景约 5.40 秒；四组约 19.32/40.03/25.03/30.94 秒，Node 总耗时约 118.06 秒，不含前置构建，不作为性能提升证据。
- B 身份、配置、草稿、编辑和按钮状态保持不变；旧错误、成功提示及播报未出现。敏感残留、完整请求序列、CSRF 隔离、同文档导航和无自动重试检查均通过。
- 完整 verify：lint、TypeScript、95/95 离线 UI、130/130 主题对比度和 14/14 静态页面生成全部通过。
- 测试代码通过验证后仅补充 README，未再改测试代码；本次无中途验证失败。

## 最终审计
- 仅两个预期文件变更，共 60 行新增、17 行删除；HEAD 保持 `12d07a9`，无暂存或意外未跟踪文件。
- 对照 HEAD 的精确文本审计通过：测试文件仅含四处预期改动，原八个账号参数、所有既有断言及顺序、其他三组、辅助函数、90 秒超时和 650ms 观察均保留。
- 语法及 Windows CRLF 空白检查通过；四组清理钩子通过，未发现 `.next/account-browser-*` 残留。未做系统级进程残留审计。
- 未修改允许目录之外文件，未提交、推送、发布、启动额外 agent 或长期服务。

## 证据边界与尚未验证
本次仅证明真实 Chrome、生产静态页面和合成 API 边界下的客户端隔离，不证明服务端删除取消、回滚或完成、真实权限或系统凭据隔离，也不证明 JavaScript 堆物理清零。
其他浏览器套件、Rust、Tauri 原生保存/异常退出、当前安装包、安装升级和干净机器验收本次未运行。未启动真实后端或数据库，未访问真实用户数据、供应商或 Windows 凭据管理器；完整训练评分、真实凭据生命周期、专家审核及真人研究没有新增证据。


## 2026-11-26T23:08:45+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_expected_evidence_positions.py, content/tools/validate_content.py

## 源码实现
- `content/tools/validate_content.py:719` 增加七行前置检查：startCp 若提供必须为不小于 0 的整数，endCp 若提供必须为不小于 1 的整数；显式拒绝布尔值，不自动转换浮点数或字符串。
- 保留坐标分别可省略的用法。没有增加配对、上限、字段间区间关系或真实位置一致性要求，也未修改候选证据、生产位置派生、评分和既有来源错误处理政策。
- 新增 `content/tests/test_expected_evidence_positions.py`：11 个方法、236 个子例，覆盖非法类型与下界、错误位置和优先级、下游短路、合法单坐标、Unicode 句段局部码点、来源检查及九份冻结样例。
- `content/negative/cases.json` 追加 14 条完整合法基线上的单字段负例；更新 `content/README.md` 和 `content/reviews/c01-source-review-2026-11-26.md`。

## 开发期与历史证据
- 新回归在旧实现上实际得到 164 个失败子例、0 个异常，其余 72 个子例通过；该红灯属于修复前复现，不列入 checks。
- 更早已完成的 75 次先验探针是历史证据，本轮没有宣称重新执行。

## 定稿后实测
- 全部 content 测试：216 个通过，耗时 251.087 秒；其中校验器相关方法数为 175。
- CLI `--self-test --check-fixture` 全部通过：213 条负例、九份冻结样例、catalog 与正式发布包检查通过，golden 无漂移。
- 发布包 digest 保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`，providerProfile.status 保持 simulated。
- 最终独立重跑专项回归：11 个方法、236 个子例，0 失败、0 异常。
- 独立比对 HEAD：原 199 条负例内容及相对顺序、顶层元数据全部保留；总计 213 个唯一 case。新增 14 条均只有一个 set mutation，全部针对 good 样例的可选坐标；逐条确认仅一条预期错误、无来源／Schema／评分调用、无 NOTES、输入不变。

## 最终范围与清洁度审计
- 当前 HEAD 为 f6bfff8。恰有四个已跟踪文件修改及一个新增未跟踪测试文件，均位于 content；没有暂存变更。
- 除上述五个文件外无工作区变更；正式 C01、九份样例、catalog、草稿、contracts、services 和 docs 保持不变。
- Windows tracked diff 空白检查通过；新增测试文件单独通过尾随空白及文件结尾检查。
- 根目录无 `.test-targets-*` 残留，content 内无 `__pycache__` 残留。全部有限测试任务已结束。
- 未提交、推送或发布，未访问业务数据库、外部付费服务、真实用户数据或密钥，未启动额外 agent、工作流、守护进程或长期服务。

## 尚未验证与人工边界
坐标与实际短引位置的一致性尚未实现或验收。专家两轮评审、研究许可和正式研究组织仍需人工安排及可核验材料；真实 Actor／Judge 质量与跨题等值仍缺独立证据。本次离线工程测试不替代这些验收。


## 2026-11-26T23:13:11+00:00 · [qa-research] 已验证并写回

写回文件（3）：qa/README.md, qa/test_e2e_joint_harness.py, research/HANDOFF.md

基线为 30bc988。qa/test_e2e_joint_harness.py:2371 新增3个测试方法、9个子场景，覆盖读取revision、删除会话、确认隐藏时的request/getresponse/read异常，检查账号清理、连接关闭、新CSRF、幂等键及原异常传播。两个仅在内存中构造的倒退版本均被回归识别，不属于产品测试失败，未写回源码。定稿后实测：定向3项通过；全量QA 146项通过；研究pytest与隔离unittest通过同一套139项，不重复累计；四类内嵌算式自检通过；Node离线192项通过。仅修改测试、qa/README.md、research/HANDOFF.md；AST、UTF-8/EOF、空白、修改范围及临时残留审计通过，无暂存或未跟踪文件。未修改联合验收实现、产品代码或研究算法，未提交、推送或发布。


## 2026-11-26T23:20:54+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 实现
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:557`：新增正式账号旧 DELETE/412 参数，账号组增至 10 场景；删除冲突与保存冲突分别使用对应文案及 requestId。
- `apps/desktop/README.md:1217`：补充本次实测、覆盖边界与交接说明，当前统计统一为 29 个业务场景、四组 7/10/6/6；先前 DELETE/503 的 32/32 保留为历史证据。
- 未复现或声称修复生产缺陷；生产组件、API 客户端、公共驱动、依赖及脚本配置均未修改。

## 本次实测
- 独立运行 `test:browser:byok`：前置构建成功，33/33 测试节点通过，0 失败、取消或跳过；新增 DELETE/412 场景约 5.32 秒。
- 独立运行 `verify`：lint、类型检查、95/95 离线 UI、130/130 对比度及 14/14 静态页面生成全部通过。verify 不包含浏览器套件。
- 测试代码通过后仅补 README，未再修改测试代码；语法检查及指定 Windows 空白检查通过。
- 最终差异仅上述两个文件，68 行新增、20 行删除，无暂存；HEAD 仍为 d327162。`.next/account-browser-*` 检查无残留目录，未做系统级进程残留审计。
- 未启动真实后端、数据库、额外 agent 或长期服务，未访问真实用户数据或供应商，未提交、推送或发布。


## 2026-11-26T23:27:21+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- `qa/e2e_joint_acceptance.py:1091`：两个账号分别尝试清理；异常时记录固定脱敏失败，继续另一账号，循环结束后重抛首个异常对象。两次异常不会相互覆盖；不重试，不把异常步骤报告为成功。
- `qa/test_e2e_joint_harness.py:2485`：新增 5 个测试方法、45 个子场景，覆盖 CSRF 刷新、账号 DELETE、GET 确认三个位置的 request/getresponse/read 故障，包括双方单独失败、同时失败及 CLI 退出。
- 回归核对当前 CSRF、Cookie、Origin、独立幂等键、连接各关闭一次、失败连接关闭后再进入 B 清理、CLI 脱敏退出及 Worker 替身最后停止。
- 已更新 `qa/README.md:11`、`research/HANDOFF.md:1`，保留历史记录并明确本副本基线为 `177effb`。

## 本次终态实测
- 新增定向：**5 个方法通过，含 45 个子场景**，已包含于全量 QA。
- QA Python：**151 项通过**。
- 研究 pytest、隔离 unittest：分别通过**同一套 139 项**，不重复累计；四类内嵌算式自检通过。
- Node 离线回归：**192 项通过，0 失败、0 跳过**。
- 两个修改后 Python 文件 AST 语法、全部 7 个 QA `.mjs` 语法及 Windows 兼容空白检查通过。
- 最终审计通过：只修改允许目录内 4 个预期文件；UTF-8/EOF 保持正常，无暂存、未跟踪或临时缓存残留，HEAD 未变。

## 开发过程与历史区分
修改实现前，DELETE 专项 1 个方法产生 6 条 subTest 失败记录：A 的三个传输阶段均跳过 B；B 的三个场景另验证显式失败记录契约。开发中纠正了新增测试自身的 Worker 参数、跨子场景计数和无写请求假设。内存“吞异常”“后错覆盖首错”变体分别被 6、9 个子场景拒绝，未写回源码。以上只记录开发过程，不填入终态 checks；历史通过数不作为本次证据。


## 2026-11-26T23:35:09+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_expected_evidence_locations.py, content/tools/validate_content.py

## 源码实现
- `content/tools/validate_content.py`：对来源存在、短引精确且唯一的 observed 引用，使用 Python 字符串位置及长度派生句段局部码点坐标，只比较实际提供的 startCp／endCp。位置不一致报告准确的指标／引用／字段路径，立即停止，不进入维度评分或成功 NOTES，也不改写输入。
- 保留省略坐标、仅 startCp、仅 endCp及双坐标的原有可用性；不新增配对要求。来源不存在、短引不存在及重叠短引不唯一仍保持原有错误职责与处理政策。
- 新增 `content/tests/test_expected_evidence_locations.py`，含九个测试方法，覆盖索引定位、越界／超大值、等长错位、半开终点、反向区间、全作答偏移、非 BMP 字符与 UTF-16 单元差异、冻结样例正向对照及既有错误优先级。
- `content/negative/cases.json` 追加八条完整合法基线上的单字段负例；同步更新 `content/README.md` 与 `content/reviews/c01-source-review-2026-11-26.md`。

## 本次终态实测
- 全部 content 单元测试：**225 个通过**，377.832 秒，退出码 0。
- 新位置专项：**九个通过**，5.890 秒。
- CLI `--self-test --check-fixture`：**221 条负例、九份冻结样例及 golden fixture 检查通过**，其余内容结构校验通过。
- 正式发布 digest 保持 `sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58`，没有新增正式任务或改变 simulated／mock 发布性质。
- Windows 适配的 `git diff --check` 通过。
- 最后只读审计已成功执行：确认恰好四个已跟踪修改加一个未跟踪新测试，全部位于 content/；原 213 条负例、顶层元数据及原文前缀保留；221 个 case 名唯一；八条新增负例逐条通过回执单项 Schema 后，被真实位置检查以单条目标错误拒绝，且不评分、不生成成功 NOTES、不修改输入。
- AST 独立计数确认全部测试方法 225 个、校验器相关 184 个；新测试文件无 BOM、末尾换行及尾随空白检查通过，content/ 下无字节码产物。

## 开发过程与历史记录
- 修复前的独立探针显示，18 次形状合法但位置错误的断言被旧实现接受；新专项在旧实现产生 80 条失败记录、零个异常。以上为修复前证据，不计入终态 checks。
- 最后审计曾因内联脚本反斜杠转义导致 SyntaxError，首次审计逻辑没有执行；改用 `.as_posix()` 后，完整审计通过。该恢复仅调整执行命令，未再修改已定稿的五个文件。
- 历史审核与测试记录不等于本次新增验收；上述终态结果均有实际输出支持。

## 尚未验证与人工边界
- 未新增专家审核、真实 Actor／Judge、真人研究或跨题等值验收；合成测试不替代这些证据。
- 未调用外部付费服务、使用真实用户数据或操作业务数据库；未启动子代理或长期服务，未提交、推送或发布。


## 2026-11-26T23:36:54+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码实现
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:547` 新增 DELETE/network-error 参数；账号组由 10 增至 11，总计 30 个业务场景。测试文件仅变更参数、注册计数及累计场景注释，最终自动比对确认原执行逻辑和断言未变。
- `apps/desktop/README.md:565` 同步 7/11/6/6 分组、34 个测试节点、覆盖清单及边界；另补入本次实测记录，将先前 DELETE/412 的 33/33 明确保留为历史证据。
- 未修改生产组件、API 客户端、公共浏览器驱动、依赖或脚本入口，未复现或声称修复新的生产缺陷。

## 本次实测
- BYOK 真实 Chrome 套件：30 个业务场景及四个父测试，34/34 通过，0 失败、0 取消、0 跳过。四组约 19.01/50.55/25.10/30.65 秒，新增场景约 5.39 秒；Node test 总耗时约 128.06 秒，不含构建。
- A 的单一原 DELETE 保持在途至 B 独立配置与模型/Key 草稿稳定，再对原 Fetch 请求注入 ConnectionFailed；按原 networkId 确认 loadingFailed、ERR_CONNECTION_FAILED、非导航取消且无 loadingFinished。650ms 后 B 配置、草稿、编辑和按钮状态不变，无旧错误或假成功；身份请求、CSRF、存储残留及同文档导航检查通过。
- 独立 verify：lint、类型检查、95/95 离线 UI、130/130 对比度及 14/14 静态页面生成全部通过。verify 不包含上述浏览器套件。
- 每组 90 秒超时与 650ms 观察窗口不变。验证后仅补 README，未再修改测试代码。

## 最终审计
- 语法检查及指定 Windows 空白检查通过；仅上述两个允许文件有变更，无暂存或未跟踪文件，未修改其他泳道或 docs/AUTOPILOT_*。
- 四组清理钩子通过，检查 .next/account-browser-* 无残留目录；未做系统级进程残留审计。
- 未启动真实后端、数据库、额外 agent 或长期服务；未访问真实用户数据、供应商或系统凭据；未提交、推送或发布。


## 2026-11-26T23:40:48+00:00 · [backend-byok] 已验证并写回

写回文件（129）：services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/prompt.c01-prompts.v1.0.0.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/release.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/role.customer-liaison.v2.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/rubric.c01-rubric.v3.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/samples/c01-bad.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/samples/c01-duplicate-quote.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/samples/c01-empty.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/samples/c01-good.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/samples/c01-medium.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/samples/c01-misquote.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/samples/c01-prompt-injection.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/samples/c01-synonymous-correct.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/samples/c01-unobserved.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/scenario.c01.v3.json, services/platform/.verification-tmp/byok-receipt-fence/final-pytest/test_content_cli_isolates_pack0/c01/scorer-policy.v1.0.0.json

## 源码实现
- `services/platform/src/career_sim/api/routes/byok.py:288` 保留并验收继承修复：迟到结果写回前先锁定并核验原始回执；回执缺失或主体不匹配时，不更新配置。回执已成为终态时，直接返回已保存的状态码和响应体，不覆盖恢复结果、配置状态或完成时间。
- `services/platform/tests/test_byok_api.py:514` 的新增参数化覆盖共 **16 项**：其中 12 项继承自中断现场，本轮扩充 4 项。覆盖 interrupted、superseded、回执删除，以及保存配置、删除配置、新测试等交错操作；成功和认证失败结果均受围栏约束。
- 本轮额外核验 superseded 回执的数据库持久化内容；没有放宽生产门禁或引入自动重试、共享 Key、付费兜底。

## 本次实测：最终代码
- BYOK API 与基础设施定向回归：**208 passed**，10.38 秒。
- 离线核心回归：**1404 passed、215 deselected**，184.43 秒；明确排除 postgres、contracts 标记及 `test_byok_windows.py`。
- 上述两组测试存在重叠，**不累加计数**。
- mypy：**72 个源文件无问题**。
- Ruff：仅检查两个变更文件，通过。
- `git -c core.whitespace=cr-at-eol diff --check` 通过；最终范围检查未发现 `services/platform` 之外的变更。

## 历史记录
- 上次全套验证因超时未获得终态，本次不继承其通过结论；交接中的历史测试数量也不作为本轮实测。
- 当前仍只有两个 tracked 修改文件；未提交、推送或改写 Git 历史。

## 尚未验证与安全边界
- 本次没有运行 PostgreSQL、contracts 标记专项、真实 Windows 凭据、真实供应商 Actor/Judge、桌面安装包或研究验收。
- 全部测试使用离线替身、内存 SQLite 或副本内临时文件；未读取真实密钥、未使用真实用户数据、未调用付费服务、未操作外部业务数据库。
- 未启动额外 agent、守护进程或长期服务。本轮专用 `byok-receipt-closure` 临时目录已删除，继承的 `byok-receipt-fence` 保持原样。


## 2026-11-26T23:41:02+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

修改仅涉及 qa/e2e_joint_acceptance.py、qa/test_e2e_joint_harness.py、qa/README.md、research/HANDOFF.md。修复前，首个观察请求在 request/getresponse/read 三阶段断连均触发预期复现失败：1 个测试方法中的 3 个子场景失败，原因是未进入账号清理；该复现不列入终态 checks。修复后捕获并保存普通 Exception，记录固定脱敏失败信息，继续分别尝试 A/B 账号清理，最后优先重抛同一个观察异常对象，清理异常不能覆盖它；没有改为通用 finally，也不声称覆盖 KeyboardInterrupt 或整个账号创建生命周期。新增专项覆盖全部 11 个观察请求的 33 个传输异常场景、18 个伴随清理失败场景及 12 个 CLI 场景，共 63 个子场景、3 个测试方法。定稿后专项 3 项通过；全量 QA 154 项通过且无跳过，已包含新增专项；research pytest 与隔离 unittest 均通过同一套 139 项，不重复累计；metrics 算式自检通过；Node 192 项通过且无失败或跳过；两个修改的 Python 文件 AST 和 7 个 MJS 文件语法检查通过。最终空白检查通过；恰好四个允许文件有未暂存修改，无暂存改动、无非忽略未跟踪文件，qa/research 内无未跟踪或忽略残留；四文件 UTF-8、无 BOM、单个末尾换行检查通过；HEAD 仍为 cfdffad。AST 对照确认原有观察语句只是移入异常边界，未改变其内部逻辑。未提交、推送、发布，未调用真实模型或业务数据库，未使用真人研究数据。


## 2026-11-26T23:50:54+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

### 本步实现
- apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:550 新增 GET/401；使用专用 UNAUTHENTICATED 错误体、独立错误文案、唯一 requestId 和 retryable=false，没有复用 503 错误体。
- 保持 A 的单一原 GET 在途，经生产退出和真实登录进入 B，直到 B 的独立配置读取与模型/Key 草稿稳定后，才返回 A 的旧 401。按原 networkId 等待 Network.loadingFinished，保留无失败、650ms 观察、同文档导航、完整请求序列及全部既有隔离断言。
- apps/desktop/README.md 已同步为 31 个业务场景、四个父测试，共 35 个节点；分组为 7/12/6/6。未修改生产组件、API 客户端、公共浏览器驱动、依赖或脚本入口，未复现或声称修复生产缺陷。

### 本次终态验证
- BYOK 浏览器套件 35/35，通过；0 失败、0 取消、0 跳过。新增场景约 3.19 秒，四父测试约 19.05/54.05/25.33/30.64 秒；每组 90 秒超时及 650ms 观察窗口不变。
- verify 的 lint、类型检查、95/95 离线 UI、130/130 对比度及 14/14 静态页面生成全部通过。浏览器套件独立运行，不计入 verify。
- 语法及 Windows CRLF 空白检查通过。最终仅上述测试文件和 README 有改动，无未跟踪文件；.next/account-browser-* 临时条目为 0，未做系统级进程残留审计。
- 本次没有中途验证失败。测试代码通过验证后仅补充 README 实测记录，未再修改测试代码。


## 2026-11-26T23:55:59+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码与覆盖
- 当前副本起点及最终 HEAD 均为 `b815969`；开始时工作树干净。
- `qa/e2e_joint_acceptance.py:1757`：仅在第二次 `run_full_chain(..., keep_account=True)` 外增加普通异常保护。B 准备失败时记录固定脱敏失败，调用一次 `cleanup_tester(tester_a)`；A 清理也失败则单独记录，随后重抛 B 的原始异常。健康 Worker 的既有 finally 不变，成功路径不增加重复清理。
- `qa/test_e2e_joint_harness.py:3149`：新增 2 个测试方法、12 个子场景。B 注册前首个 CSRF 请求分别在 request/getresponse/read 阶段断连，验证 A 正常清理；另组合 A 清理 CSRF、会话 DELETE、账号 DELETE 的 getresponse 断连，验证异常优先级。
- A 由真实离线全链路准备；CLI 第一次准备返回该账号，第二次调用真实入口并在底层 HTTPConnection 注入故障。保留真实 JSON、Cookie、Origin、CSRF、幂等键与 If-Match，检查精确请求序列、清理一次、各连接关闭一次、失败连接先关闭、无 B 账号/会话创建，以及后续场景和成功汇总均未调用。
- 在 Worker stop 替身中检查活动异常身份，确认始终为同一个 B 准备异常；CLI 返回 1，原异常文本、合成凭据与 traceback 不回显。
- 已更新 `qa/README.md:11` 与 `research/HANDOFF.md:1`，区分本步实测、历史记录和未验证边界。

## 开发复现（不进入 checks）
实现修改前执行首个新增测试方法，得到 3 条 subTest 失败记录、0 errors：三阶段都只出现 B 的首个 CSRF 尝试，缺少 A 全部六步清理请求。该失败属于受控复现，不是终态验证，也不是实际后端删除失败证据。

## 定稿后的实测
- 定向回归 3 项通过：新增 2 项含 12 个子场景，加既有正常 CLI 测试。
- 完整 QA unittest：156 项通过，新增 2 项包含其中。
- research pytest：139 passed；隔离 unittest 对同一套 139 项再次通过，不重复累计；metrics 四类内嵌算式自检通过。未修改研究算法。
- 既有 Node 离线套件：192 项通过，无失败、取消或跳过。
- Python AST 11 个文件、MJS 语法 7 个文件通过。
- Windows 兼容 diff --check、四文件修改范围、UTF-8/无 BOM/单个末尾换行、暂存区、未跟踪文件、允许目录临时残留与 HEAD 审计全部通过。
- 仅修改 `qa/e2e_joint_acceptance.py`、`qa/test_e2e_joint_harness.py`、`qa/README.md`、`research/HANDOFF.md`。无暂存、提交、推送或发布。


## 2026-11-26T23:58:32+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_expected_evidence_counts.py, content/tools/validate_content.py

源码实现：content/tools/validate_content.py:698 仅新增四行，在 observed 非空数组门后拒绝超过三条证据，报告指标序号及实际数量并立即返回；不进入来源索引、候选／原因 Schema、维度复算或成功 NOTES。保留原有错误优先级、可选坐标兼容及评分规则，不新增去重政策。新增 content/tests/test_expected_evidence_counts.py 的八个测试方法，并追加三条单数组 set 负例；旧 221 条负例、顺序及元数据不变，当前共 224 条。README 与源码核对记录已同步。
本次独立复现：good、misquote、duplicate_quote 三份合法基线的实际 observed 首／中／末指标，各改为四／五条不同来源且短引唯一定位的证据，共 18 次。真实回执数组 Schema 均因 maxItems=3 拒绝，旧内容校验器却全部零错误接受，并执行 108 次维度复算、生成 18 条 NOTES；输入未变。测试开发曾错误假设所有样例有足够不同短句段，已改正测试前提，未修改冻结样例。校正后的专项在旧实现上有 39 条失败记录、零异常；这些属于修改前红灯，不计入终态 checks。
定稿实测：专项 8 tests，1.057 秒，OK；全部 content 233 tests，270.224 秒，OK；CLI 的九份样例、224 条负例、Schema、digest 与 golden 比对全部通过。发布 digest 仍为 sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58。最终审计确认只有预期五个 content 文件变化，新测试文件白字符合格；正式包、九份冻结样例、catalog、草稿、contracts、services 及其他泳道均无 Git 改动。
验收边界：生产函数仅做只读局部核对，未实测完整生产链，不能宣称生产链接受超量证据。合成测试不证明证据语义相关、专家评分真值或真实模型质量；专家审核、跨题等值、研究许可与真人研究无本次新增证据。未使用真实凭据或供应商、未启动额外 agent 或长期服务、未提交、推送或对外发布。


## 2026-11-27T00:02:08+00:00 · [backend-byok] 已验证并写回

写回文件（1）：services/platform/tests/test_byok_api.py

## 源码实现
- 仅修改 `services/platform/tests/test_byok_api.py:408`，新增 93 行、一个参数化测试，共四种组合；生产代码、供应商配置、迁移及其他泳道文件均未修改。
- 供应商结果覆盖 `connected`、`auth_failed`；故障阶段覆盖最终写回重新获取主体锁，以及配置和回执实际 flush 后、提交完成前。
- 测试确认故障请求返回 HTTP 500，响应不暴露密钥或注入异常原文；独立数据库会话观察到回执仍为 `202/testing`，配置仍为 `testing`，完成时间为空。
- 测试确认即时同键重放不再次调用供应商；30 秒后恢复为 `interrupted` 并提示费用边界；未确认费用的新请求被拒绝，明确确认的新幂等键才能重新调用，旧回执不会借用新测试结果。
- 未复现需要修改生产逻辑的缺陷，本步交付为故障恢复边界的可执行验收覆盖。

## 本次实测：最终代码
- BYOK API 与基础设施：**212 passed**，11.83 秒。
- 离线核心回归：**1408 passed、215 deselected**，184.41 秒；排除 `postgres`、`contracts` 标记及 `test_byok_windows.py`，不代表完整后端全部通过。
- 两组测试存在重叠，**不累加计数**。
- mypy：**72 个源文件无问题**。
- Ruff：在 `services/platform` 工作目录检查变更文件，通过。
- `git -c core.whitespace=cr-at-eol diff --check` 通过；最终范围检查通过，仅一个 tracked 测试文件变更，无未跟踪文件。

## 中途验证与历史记录
- 首次从仓库根指定 Ruff 配置时出现 I001 导入分组检查失败；改在后端项目根目录按原配置执行后通过，未改写导入来消除该提示。
- 首次范围审计发现本轮 pytest 产生的三份未跟踪契约样例，均位于专用临时目录内；清理该目录后，范围复检通过。
- 上一步记录的 Ruff 缺失和历史测试数量不作为本次通过证据；本环境已实际运行 Ruff。

## 安全与尚未验证
- 测试使用合成供应商、内存凭据替身和 SQLite；TEMP、TMP、TMPDIR、pytest 临时空间及 mypy 缓存均指向允许目录内的本轮专用目录。数据库环境变量明确指向副本内 SQLite 路径，禁用第三方 pytest 插件自动加载及 Python 字节码写入。
- 本轮 `services/platform/.verification-tmp/byok-writeback-step22/` 已清理，未清理其他会话目录。
- 未运行 PostgreSQL、contracts 标记专项、真实 Windows 凭据、真实供应商、安装包或研究验收；SQLite 通过不能证明 PostgreSQL 行锁及并发语义，也不能证明真实 Actor/Judge 已接通。
- 未读取真实密钥或用户数据，未调用付费服务，未操作副本外业务数据库，未启动额外 agent、后台守护进程或长期服务，未提交、推送、发布或对外发送消息。


## 2026-11-27T00:09:41+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 源码与文档
- apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:554 新增 PUT/401，account 组由 12 增至 13；四组现为 7/13/6/6，共 32 个业务场景及四个父测试。
- 合成错误使用 UNAUTHENTICATED、专用保存认证失效文案、synthetic-obsolete-formal-account-save-unauthenticated 和 retryable=false；既有 GET/401 文案及 requestId 不变。
- A 的原 PUT 保持在途，经真实退出、登录 B、账号导航，直到 B 独立 GET 和模型/Key 草稿稳定才释放旧 401。保留原网络身份、完成/失败事件、同文档导航、完整请求序列、CSRF/幂等头、DOM/表单/URL/存储及播报检查；90 秒分组上限和 650ms 观察窗口不变。
- apps/desktop/README.md:1365 记录本次实测，更新当前覆盖清单、分组与过期命令表计数；保留并明确区分历史实测数字。未改生产组件、API 客户端、公共驱动、依赖或脚本入口，未声称修复生产缺陷。

## 本次终态实测
- test:browser:byok 前置生产构建成功，36/36 节点通过，0 失败、取消或跳过。四个父测试约 18.91/58.40/24.92/30.81 秒，新增 PUT/401 约 4.70 秒；Node test 总计约 135.74 秒，不含构建。
- verify 全部通过：lint、类型检查、95/95 离线 UI、130/130 对比度、14/14 静态页面生成。verify 不包含浏览器套件，两者分别执行。
- 测试代码通过后只补写 README 实测记录，未再改测试代码。最终 node --check、Windows CRLF 空白检查及程序化范围审计通过，无中途测试失败。
- 当前 HEAD 为 242ca59，仅 README 与 BYOK 测试两个未暂存修改，66 行增加、13 行删除；无暂存或未跟踪文件。account-browser-* 临时目录为零，未做系统级进程残留审计。

## 授权与证据边界
未启动真实后端、数据库、额外 agent 或长期服务，未访问真实用户数据、供应商或系统凭据；未提交、推送或发布。其他浏览器套件、Rust、Tauri 原生交互及安装验收未重跑。


## 2026-11-27T00:12:30+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

源码起点与最终 HEAD 均为85927a7。run_full_chain() 保存注册回执是否为201，仅在之后六处准备请求发生普通异常时，尝试刷新CSRF、删除账号并确认401；未确认注册成功不删除，清理也失败时固定脱敏记录并重抛同一个原准备异常。正常流程和既有会话清理不变。修改前首个新增方法的36条subTest均因缺少补偿请求而失败；开发中修正了新增测试跨子场景状态未重置、事件断言遗漏固定check的两处测试问题，这些中途失败未列入checks。文档定稿后实测：定向6项通过；QA全量160项通过；research pytest及隔离unittest分别通过同一套139项，不重复累计；metrics内嵌自检通过；Node离线192项通过、无失败或跳过；Python AST 11文件及MJS语法7文件通过。Windows空白检查通过，恰好修改qa/research内预期四文件，UTF-8、无BOM、结尾换行通过，无暂存、未跟踪文件或已检查的临时残留。未提交、推送、发布、外发消息，未启动额外agent或长期服务，未访问真实业务数据、密钥或付费供应商。


## 2026-11-27T00:25:45+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- 基线与最终HEAD均为`65fef1a`，开始时工作树干净，未暂存或提交。
- `qa/e2e_joint_acceptance.py:641`：把原有POST /api/v1/sessions移入注册后准备段的try；仅本次注册回执为201才尝试刷新CSRF、DELETE /me、GET /me确认401。
- 伴随清理异常只记固定脱敏失败，bare raise保留原异常对象；不重试创建、不继续训练，也不在缺少可用sessionId时假造tester或调用cleanup_tester。成功路径与取得sessionId后的流程不重构。
- `qa/test_e2e_joint_harness.py:484`起新增3个方法、21个subTest：三传输阶段×两种keep_account共6；伴随三处清理响应故障共9；CLI正常/伴随DELETE响应故障共6。
- 已更新两份交接说明，旧HEAD、通过数和下一步明确标为历史。

## 开发复现，不计入checks
修改实现前，首个新增方法产生6条subTest失败、0 errors，均缺少三步账号补偿请求；确认后才实施局部修复。

## 文档定稿后的本次实测
- 定向8个测试方法通过，包含新增3项；不与全量QA重复累计。
- 全量QA unittest：163项通过，无跳过。
- research pytest：139 passed；隔离unittest：同一套139项通过，不重复累计。
- metrics内嵌算式自检通过；本步未修改研究算法。
- 既有Node离线回归：192项通过，无失败或跳过。
- Python AST 11文件、MJS语法7文件通过。
- Windows空白检查通过；恰好修改4个允许文件，UTF-8/BOM/EOF保持基线约定，无暂存、未跟踪文件或受检临时/缓存残留。

## 证据边界
request故障在替身处理前发生；getresponse/read故障时替身已创建一个OPEN、revision=1、无训练轮次的会话。账号DELETE替身只撤销登录态，accounts/sessions记录仍保留，不能据此宣称数据库物理删除或级联删除通过。


## 2026-11-27T00:29:21+00:00 · [backend-byok] 已验证并写回

写回文件（3）：services/platform/src/career_sim/providers/openai_compatible.py, services/platform/tests/test_byok_api.py, services/platform/tests/test_byok_infrastructure.py

## 源码实现
- 仅修改 `services/platform` 内三个文件，共 **122 行新增、1 行删除**；未修改迁移、配置、其他泳道文件或 Git 历史。
- `src/career_sim/providers/openai_compatible.py:261` 新增 `_unique_json_object`，通过 `json.loads` 的 `object_pairs_hook` 检查各层 JSON 对象。重复键统一映射为既有 `invalid_response`，不返回字段值、供应商正文或底层异常；转义后相同的键也被拒绝，不同对象中的同名键仍允许。
- `tests/test_byok_infrastructure.py:547` 新增 10 项重复键负例及 1 项跨对象同名键正例，覆盖顶层、消息、结束原因、用量、Unicode 转义键及数组中的嵌套对象。
- `tests/test_byok_api.py:353` 新增真实解析器配合替身传输的回归，验证错误写入配置和幂等回执、响应及回执不泄露测试秘密和供应商文本、同键重放不重复发送、新键受冷却限制，且凭据不被改动。

## 本次实测：最终代码
- BYOK API 与基础设施：**224 passed**，12.62 秒。
- 离线核心回归：**1420 passed、215 deselected**，190.31 秒；明确排除 `postgres`、`contracts` 标记及 `test_byok_windows.py`。
- 两组测试存在重叠，**不累加计数**；排除项不计为通过。
- mypy：**72 个源文件无问题**。
- 在后端项目目录执行定向 Ruff，通过；`git -c core.whitespace=cr-at-eol diff --check` 通过。
- 清理后范围断言通过：恰有三个预期未暂存文件，无未跟踪文件，HEAD 未改变。

## 修复前复现与历史记录
- 修复前，新增的 10 项重复键负例全部因未抛出预期异常而失败，跨对象同名键正例通过。这些复现失败不列入终态 checks。
- 历史第 23 步记录了 Ruff 缺失并未写回；本轮实际检测并运行 Ruff 成功，没有沿用历史通过结论。

## 安全与尚未验证
- 验证使用合成供应商传输、内存凭据替身和隔离 SQLite；新增 API 测试显式禁止真实 DNS 与套接字连接。
- TEMP、TMP、TMPDIR、pytest 临时空间、mypy 缓存及数据库环境变量均指向允许目录内本轮专用空间；禁用第三方 pytest 插件自动加载及 Python 字节码写入。
- 清理前检查本轮临时目录不存在 Git 跟踪文件、符号链接或重解析点，随后仅删除 `services/platform/.verification-tmp/byok-step24/`。
- 未运行 PostgreSQL、contracts 专项、真实 Windows 凭据、真实供应商、冻结后端或安装包验收；SQLite 结果不能证明 PostgreSQL 行锁与并发事务语义，也不证明真实 Actor/Judge 或完整外发同意生命周期已完成。
- 未操作副本外业务数据库或文件，未启动额外 agent、后台守护进程或长期服务，未提交、推送、发布或发送外部消息；未开展真人研究。


## 2026-11-27T00:30:31+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

实现：在既有账号切换矩阵新增 DELETE/401 参数，并补充删除专用认证失效文案和 requestId；保留既有断言、650ms 观察窗口与每组 90 秒上限。账号组由 13 增至 14，四组为 7/14/6/6。A 的原 DELETE 保持在途，待 B 独立配置读取完成且模型/Key 草稿稳定后才返回认证错误，再按原 networkId 等待响应完成并复验隔离。
本轮实测：BYOK 浏览器套件 33 个业务场景加 4 个父测试，共 37/37 通过，0 失败、取消或跳过；独立 verify 的 lint、类型检查、95/95 离线 UI、130/130 对比度及 14/14 静态页面生成全部通过。本轮无中途测试失败。测试代码定稿并通过验证后，仅补充 README，历史 36/36 等数字已明确保留为历史证据。
最终检查：语法和 Windows CRLF 空白检查通过；仅 apps/desktop/README.md 与 apps/desktop/scripts/tests/browser-byok-recovery.test.mjs 两个未暂存修改，合计 71 行新增、11 行删除；account-browser-*、lane-byok-validation-*、lane-desktop-validation-* 目录残留为 0。未暂存、提交、推送或发布。


## 2026-11-27T00:39:55+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 进展
- 在 qa/e2e_joint_acceptance.py:674 添加局部异常保护。仅本次注册回执明确为 201 时，用当前 client 和 sessionId 尝试既有清理；伴随清理异常不会覆盖原始读取异常。keep_account 不跳过资源交还前的异常收尾，成功主路径不变。
- qa/test_e2e_joint_harness.py:517 起新增 helper 和 3 个测试方法，包含 78 个 subTest 子场景；覆盖六轮读取、request/getresponse/read 三阶段、清理伴随故障及 CLI Worker 停止顺序。子场景不作为独立测试方法累计。
- 修改前受控复现中，可见断言显示 cleanup_tester 实际零调用；该开发失败不列入终态 checks，也不将截断输出推算为完整失败汇总。
- 文档定稿后实测：定向 5 项、全量 QA 166 项通过；research pytest 与隔离 unittest 各通过同一套 139 项，不重复累计；metrics 内嵌算式自检通过；Node 离线 192 项通过且无失败、取消或跳过；Python AST 11 文件、MJS 语法 7 文件通过。
- 最终仅修改 qa/e2e_joint_acceptance.py、qa/test_e2e_joint_harness.py、qa/README.md、research/HANDOFF.md。HEAD 仍为 c01a13c，未暂存、提交或推送；无未跟踪文件，允许目录内无临时、缓存或忽略产物。Windows 空白检查及四文件 UTF-8/BOM/NUL/EOF 审计通过。


## 2026-11-27T00:50:08+00:00 · [content-pipeline] 已验证并写回

写回文件（5）：content/README.md, content/negative/cases.json, content/reviews/c01-source-review-2026-11-26.md, content/tests/test_expected_segment_ids.py, content/tools/validate_content.py

【源码实现】收口中断现场保留的实现：从共用 SegmentId 契约读取并编译 pattern，使用与冻结 Schema 引擎一致的 search 语义；仅拒绝已解析来源中的非法 expected.segmentId，报告准确双零基索引后退出，不评分、不生成成功 NOTES、不修改输入。未知来源、既有错误优先级、合法格式边界和可选坐标兼容性保持不变。未新增 utteranceId、去重、评分或 D1.1 多轮合并政策。
【本次独立复现】从实际 HEAD 0e194db 仅在内存加载旧 check_sample：三份合法基线的六类同步改名共 18 次，均被共用 Schema 拒绝，却被旧函数接受；来源索引 18 次、维度复算 108 次、NOTES 18 条。新专项在旧函数上产生 29 条失败记录、零执行异常，属于预期敏感性验证，不列入终态 checks，也未写回旧源码。
【定稿后实测】九方法专项通过；全部 content unittest 为 242 项通过；CLI 正向检查、九份冻结样例、230 条负例及 golden 比对全部通过。发布摘要重新核验为 sha256:c95aeddb1ece0eed7887bee044182cb34256450350abb18988504d344da90e58。校验器相关方法数为 201，全部 content 为 242。
【范围与保留审计】原 224 条负例的内容、顺序及顶层元数据完整保留，只追加六条唯一的双 set 负例。最终仅四个已跟踪 content 文件及一个新测试文件有改动；测试临时目录已清理。正式 C01、九份样例、catalog、草稿、contracts、services 及其他泳道相对 HEAD 均未改动。
【检查纠正】新增文件空白检查的 Python 包装曾因未转换 /dev/null 路径失败；随后改用 Git Bash 原生命令，已跟踪文件及新文件均无空白诊断。该中途命令问题不填入终态 checks。
【未验证边界】生产证据定位段只做局部源码核对，未实测生产全链、真实 Actor/Judge 质量、专家语义真值、跨题等值或真人研究；历史记录不替代本次实测。未访问数据库、真实用户数据、供应商或凭据，未启动额外 agent 或长期服务，未提交、推送、发布或外发。


## 2026-11-27T00:50:56+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

## 实现与实测
- `apps/desktop/scripts/tests/browser-byok-recovery.test.mjs:555` 新增一个 PUT/403 参数，使用 `CSRF_TOKEN_INVALID`、保存专用文案、唯一 requestId 和 `retryable=false`；未改生产组件、API 客户端或公共驱动，未声称修复生产缺陷。
- A 的原 PUT 保持在途，B 独立读取及模型/Key 草稿稳定后才释放旧响应；等待原网络请求完成，再复验 B 页面、草稿、按钮、错误、播报、存储和请求序列。
- 浏览器套件四组为 **7/15/6/6**，34 个业务场景加四个父测试 **38/38** 通过，零失败、取消或跳过。新增场景约 4.71 秒，账号组约 69.28 秒，全部节点约 147.16 秒（不含构建）。
- 独立 verify 通过：lint、类型检查、**95/95** 离线 UI、**130/130** 对比度及 **14/14** 静态页面生成。通过后仅更新 README，未再改测试代码；本步无中途测试失败。
- README 已同步覆盖计数、证据边界和本轮实测，旧 DELETE/401 记录明确保留为历史。
- 最终确认仅上述测试文件与 `apps/desktop/README.md` 有修改，无未跟踪文件；本轮浏览器及命令专用临时目录无残留，未做系统级进程残留审计。未暂存、提交、推送或发布。


## 2026-11-27T00:52:46+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- `qa/e2e_joint_acceptance.py:687`：为作答 POST 添加窄范围异常保护。仅注册回执为 201 时清理本次资源；清理读取最新 revision，清理异常不覆盖原 POST 异常，keep_account 不跳过交还前收尾。
- `qa/test_e2e_joint_harness.py:712`：新增专用 helper 和 3 个测试方法，共 30 个 subTest：首/末轮三阶段与两种 keep_account 12 个；伴随会话/账号 DELETE 响应故障 12 个；CLI 6 个。不重复六轮 GET 矩阵。
- 更新 `qa/README.md:11` 和 `research/HANDOFF.md:1`，旧交接明确保留为历史记录。

## 开发过程，不计入 checks
修复前主方法实测 12 个子场景失败、0 errors，cleanup 实际零调用。修复后有 6 个断言误把 DELETE 响应丢失当成删除未处理；只修正错误测试断言，没有改动正确实现。

## 文档定稿后的本次实测
- 定向 5 项通过，含新增 3 项、30 个子场景。
- 全量 QA 169 项通过，无失败或跳过；定向集合包含其中，不另累计。
- research pytest 与隔离 unittest 分别通过同一套 139 项，不重复累计；metrics 内嵌算式自检通过，研究算法未改。
- Node 离线 192 项通过，无失败或跳过。
- Python AST 11 文件、MJS 语法 7 文件通过。
- Windows 空白、UTF-8/BOM/EOF、修改范围与残留审计通过：只改四个允许文件，无暂存或未跟踪文件，qa/research 内无指定测试沙箱或 Python/pytest 缓存残留；HEAD 仍为 7b6de26。


## 2026-11-27T01:07:17+00:00 · [frontend-desktop] 已验证并写回

写回文件（2）：apps/desktop/README.md, apps/desktop/scripts/tests/browser-byok-recovery.test.mjs

源码实现：仅修改 apps/desktop/scripts/tests/browser-byok-recovery.test.mjs 和 apps/desktop/README.md。账号组由 15 增至 16，新增旧 DELETE/403 参数，使用删除专用错误文案及 requestId，保留原 PUT/403 语义。未修改生产组件、API 客户端、公共驱动、依赖、脚本入口或其他目录；未削弱断言，650ms 观察窗口和每组 90 秒上限不变。
本次实测：BYOK 四组 7/16/6/6，共 35 个业务场景，加四个父测试后 39/39 通过，0 失败、取消或跳过。新增场景约 5.28 秒，账号组约 74.32 秒，Node test 总耗时约 152.90 秒，不含构建，不作为性能改善证据。独立 verify 的 lint、类型检查、95/95 离线 UI、130/130 对比度及 14/14 静态页面生成均通过；verify 不包含浏览器套件。
文档与终态检查：README 已区分此前 PUT/403 历史记录与本次 DELETE/403 实测。测试通过后仅调整 README，未再修改测试源码。最终语法及 CRLF 空白检查通过；Git 状态断言确认只有上述两个未暂存文件，无额外修改或未跟踪文件。副本内本步 browser/verify 专用临时目录及 account-browser-* 目录均无残留。未暂存、提交、推送或对外发布。
证据边界：本次验证的是 Chrome/CDP 合成 API 下的页面与草稿隔离，不证明真实服务端删除结果、权限或凭据隔离，也不覆盖 B 已缓存 CSRF 或后续写操作。其他浏览器套件、Rust、Tauri 原生保存与异常恢复、安装升级和干净机器未重跑；未调用真实后端、数据库、供应商或系统凭据，未开展专家审核或真人研究。


## 2026-11-27T01:07:32+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- qa/e2e_joint_acceptance.py:710：为 `_poll_turn()` 的 GET 请求增加异常保护。仅本次注册回执为 201 时调用既有 cleanup_tester 一次；清理异常只记录固定脱敏失败，bare raise 保留原轮询异常。keep_account=True 不跳过交还前清理。
- qa/test_e2e_joint_harness.py:907：新增 3 个 unittest 方法、42 个 subTest，覆盖首轮/末轮、request/getresponse/read、首次/先返回 ROLE_PENDING 等待一次后故障、两种 keep_account、会话/账号 DELETE 响应伴随故障以及 CLI。核对最新 revision、真实 ApiClient 请求头和序列、原异常身份、连接释放、脱敏及 Worker 停止顺序。
- 未改成功路径、poll_until、cleanup_tester、main、研究算法或 BYOK 边界。更新 qa/README.md:11、research/HANDOFF.md:1，保留旧交接为历史。

## 开发复现与纠正（不计入 checks）
- 修复前主回归方法的 24 个子场景全部失败，0 errors、0 skips；均为 cleanup 应调用一次而实际零次，确认 QA 脚本的异常收尾缺口后才修复。
- 主动核对 TurnState 契约，将测试非终态 PENDING 校正为 ROLE_PENDING；校正后重新验证，没有沿用校正前通过结果。

## 文档定稿后的本次实测
- 定向 5 项通过，其中新增三个方法包含 42 个子场景；五项已包含在全量 QA 内，不另累计。
- 全量 QA unittest：172 项通过，无失败或跳过。
- research：pytest 与隔离 unittest 各通过同一套 139 项，不重复累计；metrics 内嵌算式自检通过。
- Node 离线回归：192 项通过，无失败、取消或跳过。
- 11 个 Python 文件 AST、7 个 MJS 文件语法检查通过；Windows 空白检查通过。
- 实际 HEAD 保持 cdeff8e，仅四个允许文件修改；UTF-8、无 BOM、EOF 换行检查通过，无暂存、未跟踪文件或允许目录内忽略文件、测试缓存、临时沙箱残留。未提交、推送或发布。

## 历史与未验证边界
旧 QA 169 等数字已标为历史，不充当本次结果。当前证据来自受控 HTTP/数据库/Worker 替身；会话删除仅设置 deleted，账号删除仅撤销登录态，不证明数据库物理删除或级联清除。未运行真实 API、Worker、PostgreSQL、Chrome、Tauri、安装升级、原生保存、真实供应商或真人研究。未使用业务数据、真实凭据或付费服务，未启动额外 agent 或长期服务。


## 2026-11-27T01:26:47+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- `qa/e2e_joint_acceptance.py:781`：刷新恢复请求异常时，固定脱敏记录失败；仅本次注册回执为 201 时，用原 client 和已知 sessionId 调用既有 `cleanup_tester()` 一次。清理异常不覆盖原异常，bare raise 保留原异常对象。
- 不重试恢复、不重复作答、不继续提交；`keep_account=True` 不跳过资源交还前的补偿。未改成功路径、既有清理函数、main()/双账号清理或研究算法。
- `qa/test_e2e_joint_harness.py:1127`：新增 3 个测试方法、18 个 subTest 子场景，覆盖三阶段传输异常、两种 keep_account、伴随 DELETE 响应异常及 CLI 收尾。观察器调用真实 ApiClient 实现，并核对恢复使用独立 cookie 副本客户端、清理使用原 client。
- `qa/README.md:11`、`research/HANDOFF.md:1`：新增本步记录，将上一小步明确保留为历史；真实起点为 `8484b69`。

## 开发复现——不列入终态 checks
修复前主测试方法的 6 个子场景均失败，0 errors、0 skips；均因 cleanup_tester 应调用一次而实际零调用。确认后才添加局部保护。历史小步中的枚举校正、DELETE 响应断言纠正不是本次调试问题。

## 定稿后的本次实测
- 定向 5 项通过，其中新增 3 个方法含 18 个子场景；这些方法全部包含在全量 QA 中，不另累计。
- 全量 QA：175 项通过，无失败或跳过。
- research pytest：139 passed；隔离 unittest：同一套 139 项通过，不累计为 278 项。
- metrics 内嵌算式自检通过；Node 离线回归：192 项通过，0 失败、0 取消、0 跳过。
- 允许目录全部 11 个 Python 文件 AST、7 个 MJS 文件语法检查通过；Windows CRLF 兼容空白检查通过。
- 最终仅四个允许目录文件修改；HEAD 仍为 `8484b69`。无暂存、未跟踪文件，qa/research 内无忽略文件或测试缓存残留；四文件 UTF-8、无 BOM、单一文件末尾换行。既有测试及历史文档正文保留。未提交、推送或发布。

## 证据边界
HTTP、数据库、Worker 外部边界均为替身。会话删除只设置 deleted，账号删除只撤销登录态，accounts/sessions 记录仍保留；不证明真实数据库物理删除或级联清理。响应丢失不补记未收到的删除回执或未执行的确认，补偿也不保证总成功。


## 2026-11-27T01:29:15+00:00 · [frontend-desktop] 已验证并写回

写回文件（4）：apps/desktop/README.md, apps/desktop/package.json, apps/desktop/scripts/tests/client-csrf-lifecycle.test.mjs, apps/desktop/src/api/client.ts

源码实现：仅修改 apps/desktop 内四个文件：src/api/client.ts、scripts/tests/client-csrf-lifecycle.test.mjs、package.json、README.md。客户端在发出请求时记录 CSRF 缓存代次，并在错误体解析完成后检查代次；旧 401/403 仍抛出原 ApiError，但不能清除新身份缓存。当前代错误仍正常使缓存失效，不新增自动重试，不改变 BYOK 同源回环限制或服务端契约。
复现与调试：首先修正测试对已主动调用但尚未发出的异步写请求的等待；随后原客户端 20 项中 6 通过、14 失败，失败表现为 B 后续主动写入前多发一次 CSRF GET。该结果属于客户端缓存干扰证据，不代表已证实权限失效或凭据泄漏；中途失败未计入 checks。
本次定稿实测：专用回归 20/20；verify 的 lint、typecheck、115/115 离线测试、130/130 对比度检查及 14/14 静态页面构建通过；既有 BYOK Chrome 回归 39/39 测试节点通过，覆盖四组 7/16/6/6 共 35 个业务场景。原浏览器矩阵、90 秒组超时和 650ms 观察窗口均未修改。验证后仅补充 README 说明，未再修改生产或测试代码。
最终收尾：CRLF 适配 diff --check 通过；包含未跟踪文件的只读断言确认仅上述四文件有改动，浏览器套件及公共驱动未变；apps/desktop/.next 下无 account-browser-* 残留。定向核对公共驱动，确认已有测试结束时关闭本次 Chrome、关闭短时服务并删除隔离目录的断言；未另做系统级进程残留审计。
验收边界：B 建立缓存后的后续主动写入目前只有离线客户端证据，不能以既有浏览器 B 只读矩阵代替新增交互验收。未运行其他浏览器套件、Rust/Tauri、安装升级或干净机器验收；未验证真实 Cookie/权限、系统凭据生命周期或研究有效性。本步未使用真实供应商、业务数据库或用户数据，未启动额外 agent 或长期服务，未暂存、提交、推送或发布。


## 2026-11-27T01:36:12+00:00 · [qa-research] 已验证并写回

写回文件（4）：qa/README.md, qa/e2e_joint_acceptance.py, qa/test_e2e_joint_harness.py, research/HANDOFF.md

## 源码实现
- `qa/e2e_joint_acceptance.py:803`：提交前读取会话请求异常时，固定脱敏记录失败；仅本次注册回执为 201 时，以原 client 和已知 sessionId 调用既有 `cleanup_tester()` 一次。清理异常不覆盖原异常，bare raise 保留原异常对象。
- 不重试读取、不继续提交；`keep_account=True` 不跳过资源交还前补偿。未改成功路径、刷新恢复保护、既有清理函数、main()/双账号清理、产品代码或研究算法。
- `qa/test_e2e_joint_harness.py`：新增 3 个方法、18 个 subTest 子场景，覆盖三阶段传输异常、两种保留选项、伴随 DELETE 响应异常及 CLI 收尾。观察器调用真实 ApiClient 实现，核对刷新恢复使用独立 cookie 副本客户端，故障读取与清理使用原 client。
- `qa/README.md:11`、`research/HANDOFF.md:1`：新增本步实现、验收及后续建议，保留历史正文并明确其证据归属。

## 开发复现——不列入终态 checks
修复前主方法的 6 个子场景均失败，0 errors、0 skips；全部由于 cleanup_tester 应调用一次而实际零调用。确认后才添加局部保护，无其他中途失败。

## 定稿后的本次实测
- 定向 5 项通过；新增 3 个方法含 18 个子场景，全部包含在全量 QA 中，不另累计。
- 全量 QA：178 项通过，无失败或跳过。
- research pytest：139 passed；隔离 unittest：同一套 139 项通过，不累计为 278 项。
- metrics 内嵌算式自检通过；Node 离线回归：192 项通过，0 失败、0 取消、0 跳过。
- 允许目录全部 11 个 Python 文件 AST、7 个 MJS 文件语法检查通过；Windows CRLF 兼容空白检查通过。
- 终态仅四个允许目录文件修改，HEAD 仍为 `0daf26f`。无暂存、未跟踪文件，qa/research 内无忽略文件、测试缓存或临时沙箱残留；四文件 UTF-8、无 BOM、单一文件末尾换行。未提交、推送或发布。

## 历史记录与证据边界
旧交接中的 `8484b69` 等起点及通过数属于历史副本，不作为本次实测。HTTP、数据库、Worker 外部边界均为替身；会话删除仅设置 deleted，账号删除仅撤销登录态，记录仍保留。不证明真实数据库物理删除、级联清理或真实 E2E。清理补偿不保证总成功，响应丢失不补记未收到的删除回执或未执行的确认。
