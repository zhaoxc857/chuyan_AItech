# 雏雁计划 v0.6.7 内部评估与优化顺序

**综合 8.7 / 10，较 [v0.4.2 的 8.0 分](review-0.4.2.md)提高 0.7 分。** 沿用原有五项权重，评估学生能否独立完成训练、核对反馈、再练同一项能力。分数是产品和工程判断。外部验收不计分，练习得分和测试通过率均不折算成产品分。

| 维度 | v0.4.2 | v0.6.7 | 当前判断 |
|---|---:|---:|---|
| 训练流程与使用体验 | 1.8 | 1.9 / 2.0 | 能辨认角色和评审来源，能回看原话并改写。切换比较对象时新稿易丢。 |
| 评审与反馈质量 | 1.7 | 2.1 / 2.5 | 指标编号、引文定位、冲突检查和单项复评有帮助。跨版本比较和跨轮语义仍有风险。 |
| 岗位匹配与专项复练 | 1.3 | 1.6 / 2.0 | 能按具体指标选题、轮换和对照。岗位演练仍以两轮关键词提示为主，离开后无法延续。 |
| 稳定性与性能 | 1.3 | 1.3 / 1.5 | 首启和端口回退已有安装实测。动态端口影响偏好，双评等待较长。 |
| 数据保护与工程验证 | 1.9 | 1.8 / 2.0 | 有发送确认、历史快照和隔离回归。本次找到了统计临界值错误与几处集成测试缺口。 |

## 判断依据

[本版 Windows 和 ChatGPT 验收记录](releases/chatgpt-windows-check.md)第 9–19、29–45 行记录了同一套 MSI 的两个空目录启动，均一次就绪并加载 18 题。另用已授权隔离档案走完 4 轮真实订阅对话，无预设话术回退。两次评审各接收 12 项，最终 19 处引文均能定位原话。这个样例证明流程走通。引文存在不保证评语理解正确，也无法据此估计评分准确率。

本次对照 v0.6.6 与 v0.6.7 源码归档并做定向离线复核，未重新安装、请求云模型或改动原交付包。以下文件位置以 v0.6.7 源码包根目录为准。标注为目标的数字用于后续验收。

## 建议 v0.6.8 先修准确性与连续性

1. **让同一条成长曲线使用同一套评审规则。已确认版本标记缺口。** 以相同题目、模型与套餐配置对照两版，新版修改了评审提示词，且整批缺少有效指标编号时在适配器直接拒绝。旧版适配器可将空编号交给下游。两版比较键和推荐分组仍相同。已有题包版本及 `claims-v1` 标记没有区分这次变化，旧任务重试可能使用新版规则。实际分值受影响的程度尚未测量。
   - 在提交快照、两次评审、比较键和推荐分组中冻结云评审协议版本。无法确定旧协议时保留原报告，提示重新评审。不要追改旧分数。
   - 复验 v0.6.6 完成首次评审后升级，第二次沿用同一规则或明确停止。跨协议不计算涨跌，同协议仍可对照，旧报告可读。
   - 位置见 `services/platform/src/career_sim/providers/openai_compatible.py:1691–1722,1849–1851`、`services/platform/src/career_sim/providers/resolver.py:361–376,528–553`、`services/platform/src/career_sim/providers/profiles.py:54–63`、`services/platform/src/career_sim/worker/handlers.py:858–906`、`services/platform/src/career_sim/usecases/evaluation.py:253–276`、`services/platform/src/career_sim/usecases/growth.py:126–149`、`docs/chatgpt-and-feedback.md:83`。

2. **换端口后保留个人偏好。已在隔离浏览器复现。** 使用项目原有设置代码，同一浏览器上下文从 48080 换到 57879，深色变成跟随系统，自动朗读关闭，数据模式从 `mock` 变为 `live`。切回 48080 原设置恢复。桌面页面地址含端口，`localStorage` 随来源隔离。自定义接口地址也在同一存储中。此复现未涉及真实练习记录，模式变化本身不代表发生云端请求。
   - 按桌面档案保存非敏感偏好，迁移时校验接口地址，不迁移令牌。用同一档案在默认端口、动态端口、恢复默认端口间往返，校验设置、历史不丢，另一档案互不影响。
   - 位置见 `services/platform/src/career_sim/desktop/supervisor.py:311–324,902`、`apps/desktop/src-tauri/src/main.rs:1712`、`apps/desktop/src/lib/settings.ts:82–118,164–172`。

3. **修正研究统计的临界值。已用实际函数复现。** 6 人各两行，编号从 0 开始，第 0、1、5 人的两行均为 [0,0]，其余为 [0,0] 和 [1,1]。按人重抽 1,000 次，种子 20261226，95% 置信水平，恰有 25 次 ICC 无定义。按项目规则达到 2.5% 应隐藏区间。浮点运算把阈值算为 0.025000000000000022，实际得到 `ok` 和 [1,1] 区间。影响研究汇总，未涉及学生个人训练分。
   - 用十进制置信度与抽样次数判定。新增 24、25、26 次边界用例，仅 24 次保留区间，三组均保留可算的点估计。
   - 位置见 `research/analysis_plan.md:60–61`、`research/metrics.py:709–750`、`research/test_study_summary.py:293–318,336–343`。

4. **补齐中文路径和端口组合。代码边界。** 显式指定中文数据目录、没有可用的 ASCII 短路径、且本机应用目录也含中文时，桌面端可能无法创建别名，后端随后拒绝该路径。应核验别名指向原目录，无法建立时给出安全可操作的提示，禁止静默创建空档案。
   - 另测同档案同时占满 API 48080–48129、数据库 55432–55481 两段端口，校验两个动态端口均在占用集合之外，重开后历史可查，健康检查和退出清理正常。已有实测仅填满 API 段。
   - 位置见 `apps/desktop/src-tauri/src/main.rs:604–625`、`services/platform/src/career_sim/desktop/supervisor.py:617,894–902`、`services/platform/tests/test_desktop_supervisor.py:21–47`、`qa/e2e_suite/tier2_boundary_corner/test_t2_f13_f14_desktop_packaging.py:510–533`。

## 建议 v0.6.9 降低等待，补齐失败场景

5. **先让下一场对话不必等上一份报告。排队风险，尚未计时复现。** 当前已有等待时长、完成次数与历史入口，桌面语音转写也已单独处理。角色回复和评审仍由同一主循环逐个执行。上一场评审较慢时，另一场追问可能排在后面。
   - 先分开交互与评审队列，报告完成时提供直达该场次的入口。用固定延迟模拟两次各 50 秒评审，目标是新对话的本地排队时间第 95 百分位不超过 2 秒，不含供应商响应。
   - 上次订阅实测两次评审为 48.672 秒和 48.421 秒，提交到报告约 98 秒。仅在通道允许时并发这两次独立评审，先验证同时完成时只生成一份报告。在允许并发且不限流的上述模拟条件下，目标为 65 秒内完成。限流时退回串行和退避，断网与重开不得重复提交已完成的采样。不承诺实际云端耗时。
   - 位置见 `services/platform/src/career_sim/desktop/supervisor.py:788–806`、`services/platform/src/career_sim/worker/__init__.py:60–92`、`services/platform/src/career_sim/worker/handlers.py:1463–1469`、`services/platform/src/career_sim/jobs/worker.py:181–201`、`services/platform/src/career_sim/jobs/queue.py:228–237`、`services/platform/src/career_sim/usecases/training.py:1450–1477`、`apps/desktop/src/components/domain/ScoringWait.tsx:39–55`。

6. **首启按阶段计时，错误分类用稳定编号。** 空目录两次分别耗时 36.2 秒和 16.4 秒，路径和端口条件不同，不能当成提速对照。建议分开记录桌面准备、数据库初始化、迁移、题库导入、本地服务就绪和首屏可操作时间。每种条件重复测量，再判断是否值得优化每次启动的迁移和题库核验。当前桌面端靠中文前缀识别部分错误，改文案可能使分类失效。让服务返回固定错误码，同时兼容旧文本。
   - 位置见 `docs/releases/chatgpt-windows-check.md:12–19`、`services/platform/src/career_sim/desktop/supervisor.py:324,747–779`、`apps/desktop/src-tauri/src/main.rs:1383–1396,2130`。

7. **补两组无需账号的全流程回归。** 第一组分别在 ChatGPT 和 DeepSeek 的第一次、第二次评审注入整批缺编号或全是陌生编号的响应，验证错误采样只发一次、失败可查且不发布错误报告。第二组模拟代理 CONNECT 成功、TLS、分块流式响应再切回直连，检查请求主机名、授权发送时机、无重复请求、连接释放。已有单元测试覆盖部分缺码、代理失败与虚拟网卡模拟成功。
   - 位置见 `services/platform/tests/test_openai_providers.py:230–254`、`services/platform/tests/test_chatgpt_pipeline.py:65–103,217–242,448–474`、`services/platform/tests/test_dispatch_consent.py:515–553`、`services/platform/tests/test_chatgpt_network.py:50–136,144–185`。

8. **核对模型真正收到的上下文与参数。** 评审用户消息把每次变化的快照编号放在量表之前。合成 8 轮、每轮 1,500 字的 C01 样例中，用户 JSON 长 16,911 个字符，替换编号首字符后公共前缀只剩 16 个字符，另发的系统提示词不在这个统计内。试验将不变的题目和量表前置，保留动态编号与校验。用相同样例测量实际收益，不能由字符数推算缓存、速度或费用。
   - 通用请求设置了输出长度，订阅通道重新构造请求时未传递同一参数。按通道标出实际生效项，在本机模拟服务核验最终请求体，区分输出限制和响应字节保护。
   - 位置见 `services/platform/src/career_sim/providers/openai_compatible.py:1192–1200,1724–1747,1813–1832`。

## 建议 v0.7.0 让学生能持续练同一项能力

9. **把报告中的一句建议变成下次练习。** 已有逐句对照、单项改写复评和按指标推荐。成长页收起对照或换轮会清稿，报告页也需自行复制。可让学生主动保存一个目标和本地草稿，支持恢复、清除、过期及账号隔离。发送新稿仍需单独确认。
   - 以实测报告中“风险与闭环”的不足为例，今天改写一句话，补上验证标准、下次同步时间、受阻多久向谁升级。次日进入绑定 D6.3 的 P04《新人进度出现风险》，检查在新场景能否主动说明这三点。跨题展示行为证据，同题同口径复测再显示分数变化，单纯换措辞不判进步。
   - 位置见 `apps/desktop/src/components/domain/RewritePractice.tsx:81–86`、`apps/desktop/src/components/domain/GrowthReview.tsx:104–112`、`content/p04/rubric.p04-rubric.v1.json:408–421`、`docs/releases/chatgpt-windows-check.md:40`。

10. **增加自愿开启的岗位追问。** 现有岗位演练只有两轮，按关键词摘录，只在当前页面保留。保留这种轻量模式。可让学生选择一条岗位要求和一段脱敏经历，预览确认后再由 ChatGPT 订阅或 DeepSeek 追问，重点核实个人贡献、证据与例外情形。默认不上传整份简历，个性化训练与标准成绩、研究记录分开。
    - 位置见 `apps/desktop/src/app/career/page.tsx:138–161`、`apps/desktop/src/components/domain/CareerDrill.tsx:11–25,41–50,129–166`。

11. **按角色缺口补题。** 从归档发布清单逐题读取实际绑定的行为，排除 4 道保留题后，14 道日常题有 157 个题目与指标的绑定，18 项指标各有 7 至 13 道题。分角色后，6 道面试题均未绑定 D6.2“明确行动者与时间”。日常面试题中 D5.1“理解对方视角”只有 I04，日常客户题中 D5.2“回应追问并调适”只有 C04。
    - 先为适合的岗位增加两道含责任人和时限的面试情境，再各补一道可换题复练的视角理解、追问调适题。需有自然追问和可判定的等级依据，保留原题版本和保留卷。覆盖数只表示量表可评，不代表学生一定展示该行为。
    - 位置见 `content/catalog.json:3–6`、`services/platform/src/career_sim/usecases/growth.py:49–50`、`content/i01/rubric.i01-rubric.v1.json:395–401`、`content/i04/rubric.i04-rubric.v1.json:308–315`、`content/c04/rubric.c04-rubric.v1.json:326–333`。

12. **从逐字引用扩展到跨轮纠正。** 在现有主体、时间和状态冲突检查上，加入前后轮改口、数字变更、否定、条件未满足和代词歧义。比如先说“团队提速 30%”，再说明“我只负责核验”，反馈不应归为个人提速。把“明天同步进度”写成“明天交付”也应拦下。冲突时标记待核，不能凭其他轮次自动补齐缺失证据。同步保留正常表述对照，分别统计误拦与漏拦。
    - 位置见 `docs/roadmap-acceptance.md:681–684`、`docs/chatgpt-and-feedback.md:82–84`、`services/platform/src/career_sim/providers/openai_compatible.py:1704–1722`。

## 持续改进发布流程

13. **让每项修复都能单独复查和回退。** 对比两个归档，从 826 个文件到 830 个文件，共 53 个受影响文件，增加 1,334 行、移除 252 行，含文档、测试与版本元数据。后续分别提交端口回退、路径处理、云端评审、研究统计和验收工具。端口改动先用选端口函数、两处启动调用、诊断映射和回归测试独立验收。
    - 位置见 `services/platform/src/career_sim/desktop/__init__.py:6,29–33`、`services/platform/src/career_sim/desktop/supervisor.py:311–324,617,902`、`services/platform/tests/test_desktop_supervisor.py:21–47`、`apps/desktop/src-tauri/src/main.rs:1387,2130`。
