# research/ — 研究设施骨架（无任何数据文件）

**这个目录只有代码、测试与口径定义，不保存任何真实或合成的作答/评分数据文件。**
单元测试仅内嵌用于校验算式的数学矩阵，不代表被试、专家评分或研究样本。
CSV/CLI 测试会把内嵌数学矩阵写入本副本 `research/.metrics-cli-*` 临时目录，
每个用例结束自动清理；不持久保存数学 CSV，也不读取真实研究文件。
研究样本按 docs/domain-and-api.md §5 与 docs/delivery-and-study.md §4.3 单独受控存放
（独立假名映射、受控导出批次），不进入版本库。

## 文件

| 文件 | 作用 |
| --- | --- |
| `metrics.py` | 指标定义与统计计算（纯标准库）：Cronbach's α（含 Feldt 95% CI）、ICC(A,1)（含 McGraw & Wong 95% CI）、ANCOVA 效应量 d 与完整推断（精确双侧 p 值、95% CI、协变量/分层）、Holm-Bonferroni 校正、覆盖率/采样拒收率 |
| `receipt_importer.py` | 离线研究回执包（`research-receipt.v1`）RFC 8785 JCS SHA-256 完整性校验、递归 PII/原始音频泄露扫描、`.json`/目录/`.zip` 安全导入及 `sessions.csv`/`criteria.csv`/`paired_study.csv` 导出 |
| `blind_rating.py`、`blind_rating.html` | 将发放内容和匹配的已发布量表合成离线评分页。仅在生成时加载题库，评委端只需浏览器。 |
| `blind_packet.py` | 双盲专家评分包生成器（剥离受试者假名、分组、时间点、题组、AI 评分与声学辅助指标并乱序编号）及 2+ 评委评分表回收对账（`1–5` 级量表校验、仲裁前人评均分、评委间与人机 `ICC(A,1)` 矩阵） |
| `study_summary.py` | 端到端离线研究汇总管线：串联回执校验、可选双盲对账、逐维 α+CI、ICC+CI、主结局/分维度 ANCOVA 与 Holm 校正，输出严格无 `NaN`/`Inf` 的 `study-summary.v1` JSON 与文本摘要 |
| `test_metrics.py` | 102 项基础统计回归：α、ICC(A,1)、简化 ANCOVA d、覆盖率/拒收率与精确 Fraction 对照 |
| `test_metrics_cli.py` | 37 项 CSV/CLI 离线回归：文件与表格契约、脱敏错误及隔离子进程 |
| `test_metrics_inference.py` | 纯标准库分布函数（`betainc`/`f_cdf`/`f_sf`/`f_ppf`/`t_cdf`/`t_ppf`）、α/ICC 置信区间、完整 ANCOVA 推断、Holm 校正与新增 CLI 子命令回归 |
| `test_receipt_importer.py` | JCS 摘要一致性、1 字节防篡改、PII 泄露拦截、ZIP 路径穿越/符号链接护栏与结构化 CSV 导出回归 |
| `test_blind_packet.py` | 双盲字段剥离、随机打乱、`1–5` 量表评分计算（`25 * (weightedMeanLevel - 1)`）与多评委对账回归 |
| `test_study_summary.py` | 60 人模拟 RCT（Form A/B + 18 指标 + 双盲专家评分）端到端统计复算与退化维度降级回归 |
| `analysis_plan.md` | 预登记分析口径草案（主结局、校正、缺失处理、偏离记录）与可复算链，未经审批 |
| `HANDOFF.md` | 历史交接记录 |

## 用法

```bash
# 只依赖 Python 3.12 标准库；输入是「已经去标识的测量表」或脱敏研究回执包
python -B -I -S -X utf8 research/metrics.py --self-test
python research/metrics.py alpha --csv measurements.csv --items D1.1,D1.2,D1.3
python research/metrics.py alpha-ci --csv measurements.csv --items D1.1,D1.2,D1.3 --confidence 0.95
python research/metrics.py icc --csv measurements.csv --target overall --raters r1,r2
python research/metrics.py icc-ci --csv measurements.csv --raters r1,r2 --confidence 0.95
python research/metrics.py ancova --csv measurements.csv --post post --pre pre --group arm
python research/metrics.py ancova-full --csv measurements.csv --post post --pre pre --group arm --strata formId
python research/metrics.py holm --p-values 0.005,0.02,0.04,0.50 --alpha 0.05

# 离线研究回执包校验与批量汇总导出
python research/receipt_importer.py verify --input receipts_dir_or_zip
python research/receipt_importer.py import --input receipts_dir_or_zip --out-dir exported_csvs

# 双盲专家评分包生成与多评委回收对账（强制 1–5 整数等级契约）
python research/blind_packet.py generate --input receipts_dir_or_zip --out-dir blind_pkt --key-map private_key_map.json --rating-page
python research/blind_packet.py collect --key-map private_key_map.json --raters rater1.csv rater2.csv --out reconciled.json

# 端到端研究统计汇总
python research/study_summary.py --receipts receipts_dir_or_zip --key-map private_key_map.json --raters rater1.csv rater2.csv --out summary.json
```

## 发放与回收

- 每批使用新的空目录。省略 `--key-map` 时，示例中的私有映射默认写到 `blind_pkt-private/blind_key_map.json`，回收和汇总命令应同时改用该路径。工具拒绝将映射放入发放目录，也不会覆盖已有映射。
- `--rating-page` 根据本批的题号、版本、角色和适用指标核对发布题库，需要每轮题文与确认作答。人工检查身份线索后，单独发放生成的 `blind_rating.html`。源码目录下的同名文件只是模板。若只能使用旧版量表，省略此选项并另行核实量表，按[盲评说明](../docs/releases/study-check.md)走 CSV 流程。
- 新映射为 `blind-key-map.v2`。每次生成都会使用新批号，`--seed` 只固定题序。请向同批所有评委发放同一份材料。回收时保留盲号，禁止将上次的评分按行号复制到新批次。最终汇总会按原回执复核题文和作答。旧映射 v1 仍可配原表读取，无法凭旧盲号追溯批次或核实发放时的文本。

## 正式准入与演示

`receipt_importer.py import` 和 `study_summary.py` 默认按正式口径筛选。每位受试者须有受控、完整的 T0 和 T4，分别完成 A 卷（I01、C01）和 B 卷（I02、P01），允许交换卷序。任务编码与发布版本须相符。实际评审须来自外部服务，评审配置标识（`providerProfileId`）、模型、评分策略和各题版本在同一分析批次内保持一致。同一受试者前后测使用不同评审配置时标记 `inconsistent_judge`，即使模型名称相同也需排除。模拟评审、脚本降级、来源或降级状态不明的旧回执、缺题和部分覆盖均列入排除清单。同一对中任一场不合格时，整对退出统计。出现 `mixed_protocol` 时，请按冻结方案分别汇总。

四道核心题各自要求 D1–D6 均有分数和已观察指标，且所有标记为必需的指标都已观察。允许可选指标弃权。缺少必要观测时会标记 `incomplete_measurement`。每场完成时间须含时区，按实际时间比较，全部 T0 须早于任一 T4。无效时间与前后顺序错误分别记为 `invalid_completion_time` 和 `timepoint_order_mismatch`。

每项已观察指标（包括可选项）须至少有一条非空引文可在本场某一轮的脱敏学生原话中找到。只出现在角色提问中、跨轮拼接或仅剩脱敏占位符的引文不能作为依据。缺少可核对的引文或学生原话时，正式准入标记 `unverified_evidence`。旧回执仍可校验、查阅和演练。引文能定位只说明原话出现过，是否支持该指标和等级仍需复核。

受控会话按施测时的分组、时间点和卷号分别导出。标签缺失时不能从其他会话补填。若仅需整理记录，可以显式指定 `unspecified` 退出分组，或指定 `practice` 按练习导出，这两种回执均不纳入正式分析。

`sessions.csv` 与 `criteria.csv` 保留全部通过文件校验的记录。`sessions.csv` 的 `analysisMode`、`exclusionReasons` 标出分析模式和排除原因，可按 `sessionDigest` 与汇总 JSON 中的 `admission.includedDigests`、`admission.exclusions` 对账，回查受试者假名、时间点、题目和评审配置。`paired_study.csv` 只列当次模式下可配对的 AI 评分。

正式汇总的 α、ICC 和主结局从同一准入集合开始，分别检查所需的完整观测。`blind_packet.py collect` 单独执行时用于核对全量评分表。正式主结局采用盲评专家均分，未提供双盲评分表时标为 `missing_human_ratings`，保留入选数量和可计算的一致性信息。

### 复算第 2 版

`study-summary.v1` 中的 `calculationRevision: 2` 对应组织者材料第 4 版。重复观察的同一行为按同一人、同一时点的有效等级求均值。每维保留预定的三项。每个维度的 ICC 只使用双方都给出结果的场次。α 和 ICC 有重复记录时按受试者整组重抽，`participants` 是有效人数，`n` 是测量次数或场次。遇到不可计算的维度，Holm 仍按六个比较处理。

先检查 `coverage.imported` 和 `coverage.admitted`。两者按适用项汇总最终报告和人评的未观察比例，未纳入的场次仍在前一组显示。人评总分缺失时，完整配对主比较排除该生，其他有效的单场人评仍能用于计算一致性。`counts.receiptPairs` 和 `counts.humanPairs` 各自列出回执及完整人评人数。未提供人评时后者为 `null`。详见[操作说明](../docs/releases/study-check.md)和[分析草案](analysis_plan.md)。

演示旧包及模拟数据时显式加 `--demo`。该开关保留文件完整性和敏感信息检查，放宽研究准入，结果仅用于验证流程。

```bash
python research/receipt_importer.py import --demo --input demo_receipts --out-dir demo_export
python research/study_summary.py --demo --receipts demo_receipts --out demo_summary.json
```

## 关键契约说明（1–5 量表与零插补边界）

- **1–5 级量表契约**：依据冻结的 `contracts/schemas/rubric.schema.json`、`contracts/schemas/evidence-receipt.schema.json` 与 `services/platform/src/career_sim/domain/scoring.py`，所有行为指标等级严格为整数 **`1..5`**（`1/3/5` 为锚点、`2/4` 为中间表现），维度分计算公式为 `25 * (weightedMeanLevel - 1)`（映射至 `0..100`）；未观察到证据（`not_observed`）记为 `null`/空，**绝不记为 `0`**。
- **独立双盲对账**：`blind_packet.py` 剥离受试者假名、研究分组、时间点、题组、AI 分数/证据以及声学辅助指标，并将至少 2 名专家评分的**仲裁前人评均分**作为主结局及 AI-对-人 `ICC(A,1)` 的参考基准。
- **纯标准库可执行性**：`research/` 下所有脚本与单元测试均仅使用 Python 3.12 标准库，可在 `python -B -I -S -X utf8` 隔离模式下运行。

## CSV/CLI 输入与错误契约

- CSV 按 UTF-8（允许 BOM）读取，使用标准库严格引号解析；支持 CRLF、正确引用的
  逗号与多行文本。表头必须非空、唯一、无首尾空白；至少一行数据，所有记录列数
  与表头一致。空记录和长短行均拒绝，不静默删行、补值或覆盖重复列。
- `alpha --items` 与 `icc --raters` 必须选至少两列，逗号两侧空白可省略，但不允许
  空列名、重复列或缺列。ANCOVA 的 `--pre`、`--post`、`--group` 须非空且互不相同。
  最小观测数和设计可识别性仍由统计函数校验，不因 CSV 读取成功而放宽。
- 只将所选测量列转为有限浮点数；允许空白包围的数值和科学计数法，拒绝空值、非法
  数值与 NaN/Inf（含溢出为无穷的文本）。未选的文本列不参与数值转换，但仍校验行宽。
- CLI 分组列按去除首尾空白后的 `[+-]?[0-9]+` 解析为整数；允许符号和前导零，不
  接受小数、科学计数法、下划线或 Unicode 数字。受当前 Python 整数解析长度限制。
  **较小整数为对照组、较大整数为实验组**，按数值而非字典序排序，且不经过 float；
  相邻的超出 `2**53` 的整数标签不会合并。交换组别归属会反转效应方向。
- 不再静默忽略其他命令的选项；无分析参数时才允许默认自检或 `--self-test`。
  禁用长选项缩写。`icc --target` 仅保留历史兼容标签，不要求同名列、不选列或筛行；
  真正的测量列由 `--raters` 指定，本步未新增覆盖率 CLI 子命令。
- 成功、帮助与自检退出码为 0。参数、文件访问、编码、CSV 结构、数值、无定义统计量
  及已检查的计算溢出/下溢错误统一退出码 2，只向 stderr 输出静态中文说明，stdout 不留部分结果；
  不回显路径、用户列名、单元格原值、未知参数或 traceback。成功输出字段保持不变，
  输入文件只读。此错误边界不等于任意极端量级的统计计算已获精度保证。

## 离线回归（不需要研究数据或运行中的服务）

在保留全部 **139 项**既有基础统计与 CSV/CLI 回归（数学函数 102 项，CSV/CLI 37 项）的基础上，
本目录新增纯标准库分布/置信区间/ANCOVA/Holm 推断测试（`test_metrics_inference.py`）、
回执包 JCS 校验与安全导入测试（`test_receipt_importer.py`）、双盲评分包与对账测试
（`test_blind_packet.py`、`test_blind_rating.py`）以及 60 人 RCT 端到端统计复算测试（`test_study_summary.py`）。
`pytest`（通过 `services/platform/scripts/run-tests.py research -q`）与隔离 `unittest` 运行同一套回归测试，不累计为两倍。

```bash
# 标准库路径：隔离 site-packages / PYTHONPATH，禁止生成字节码
python -B -I -S -X utf8 -m unittest discover -s research -p 'test_*.py' -v

# 研究 pytest（注入本地 .deps 且禁用缓存目录）
python -B -X utf8 services/platform/scripts/run-tests.py research -q

# 自检
python -B -I -S -X utf8 research/metrics.py --self-test
```

α 与 ICC 共用输入契约：至少 2 行、2 列的规则矩阵，单元格为可表示为有限浮点数的
实数（如 int、float、Fraction），拒绝缺失、布尔值、数值字符串、复数与 NaN/Inf。
非法输入统一以不包含单元格原值的 `ValueError` 拒绝，不隐式插补、删行或更改输入。
总分恒定时 α 无定义；ICC 分母为零时无定义，均明确报错；有定义的负 α/ICC 原样保留。
α 在方差和总分计算前逐列减去该列首个观测；每列允许不同常数偏移，不改变计分尺度
或公式，不裁剪大于 1 的错误结果来掩盖数值问题。回归用精确 Fraction 对照逐列/公共
大偏移、行列排列、输入不变性及 CLI 输出；修复了一个旧路径错误输出 1.1667、正确
结果为 0.8889 的内嵌数学反例。另验收两例原始均值/总分会溢出、去偏移后可计算的
矩阵；去偏移后的差值若非有限仍明确拒绝。ICC 仍先去除公共偏移，再直接求残差平方和，
避免平方和相减抹掉小残差或制造负误差。
函数直接调用也检查中间均值、平方项、平方和、方差/均方、分母项、比值与结果的
有限性；溢出或已检查的非零量下溢为零时，以不含测量原值的 `ValueError` 拒绝，
不把 NaN/Inf 或下溢制造的零当作有效统计量，也不静默丢弃非零的小平方项。
这是保守范围拒绝，而非任意量级归一化算法：数学上有定义、但当前路径的中间量
不可表示时也可能拒绝。可表示的次正规均方仍受支持；ICC 的 `ms_rows`、`ms_cols`、
`ms_error` 保持原始计分单位的平方，不静默改成归一化分量。既有范围与条目
平移回归覆盖极端中间量、合法次正规均方及正负宽尺度下的独立 Fraction 对照；不
据此承诺任意量级或所有病态矩阵的计算精度。

精确算术对照覆盖 729 个三行两列矩阵的 α/ICC、81 个两行两列矩阵的 ICC，以及
非方阵与分数矩阵；这些是数学用例数量，不是测试人数或研究样本量。

### ANCOVA 简化计算的输入与方向

- 三个等长序列、至少 4 行；前后测为完整有限实数，不插补或删行，不更改调用方输入。
  分组恰含两个非布尔整数标签，**较小标签为对照组，较大标签为实验组**。调用方必须
  按研究方案事先编码，函数不从标签名称或间距推断组别；不接受浮点数或字符串组标签。
- `group_effect` 是实验组减对照组的调整后后测差，`d` 的分母仍为全体前测样本 SD
  （ddof=1），不是组内合并 SD。`adjusted_group_means` 保持对照组/实验组的四位小数
  字符串，均在总体前测均值处调整。改变标签间距不改变效应，交换组别会反转效应方向。
- 通过组内中心化与缩放点积解共同斜率，避免固定行列式阈值随计分单位改变识别结论，
  并保留可表示的组内小差异。前测恒定、完全共线及计算超出有限浮点范围时明确报错。
  已计算的缩放交叉积非零、恢复斜率却下溢为零时也保守拒绝，避免以假零斜率丢失组差
  校正项；已计算的组效应非零、除以前测 SD 后 d 下溢为零时同样拒绝，不把假零当有效
  效应量。真正零斜率/零效应量、可表示的次正规斜率/d 仍受支持，不改公式、方向或字段。
  这些护栏只针对已复现路径；不保证检测此前已在中心化、点积或组差计算中丢失的非零量，
  不是所有中间量下溢的完整检测、任意精度算法或病态设计的精度与研究适用性保证。
- ANCOVA 有 33 项函数回归；以独立 Fraction 高斯消元对照 486 组小整数设计（包含
  不可识别设计），另覆盖不平衡组、单组仅一个观测时的可识别计算、重编码、负效应、
  公共偏移、尺度、输入和溢出边界。本步新增 4 项函数测试：真零/可表示非零斜率下的
  d 下溢拒绝、正负号/组别互换/行排列与输入不变性、恰为最小次正规数一半的舍入到零、
  最小次正规 d 及刚高于半值的合法舍入、极端单位下真零 d；用精确可开方的前测方差
  与 Fraction 对照，不用绝对容差掩盖微小系数误差。另增 3 项 CLI 测试：脱敏失败、
  文件只读、隔离进程，以及合法微小 d 虽四位小数显示零仍成功。这些均是算式用例，
  不代表研究样本或测量结果，也不表示研究允许每组一个样本。
- 这里只实现前测一个协变量的两组点估计，**没有实现**分析草案要求的分层/题组因素、
  p 值、置信区间、缺失数据分析或模型假设检验，不能据此宣称预注册主分析完整可用。
  CLI 的整数文本解析与脱敏失败契约见上文；不改变函数层只接受整数标签的约定。

### 覆盖率与采样拒收率：不同计数单位

```python
coverage_and_abstention(
    bound=11, observed=11, required=6, required_observed=6,
    rejected=22, sampled=33,
)
# coverage_ratio=1.0, required_coverage_ratio=1.0, rejection_rate=22/33
```

- `bound`、`observed`、`required`、`required_observed` 是同一报告或同口径报告汇总的
  **指标计数**。必需指标是绑定指标的子集，必需已观察指标是两个集合的交集。因此
  `0 <= observed <= bound`、`0 <= required <= bound`，交集须同时满足
  `max(0, observed + required - bound) <= required_observed <= min(observed, required)`。
- `rejected`、新增必填关键字参数 `sampled` 是所选成功采样槽位中的**候选条目计数**。
  全量时分别累加 `assessment_samples.rejected_count` 和
  `accepted_count + rejected_count`，同一指标跨槽位出现时不去重，包含供应商自报拒收。
  分析者须事先固定首采样/复采样/追加复评与筛选范围，分子分母范围一致；函数不从
  报告覆盖率推断采样总数，也不读取数据库。旧五参数调用必须补上 `sampled=...`，
  **不再将拒收条目除以绑定指标数**。
- `rejection_rate = rejected / sampled`；`rejected` 可以大于 `bound`，最终已观察到的
  指标也可能在其他槽位被拒收。不能约束 `observed + rejected <= bound`，也不能把
  候选条目拒收率、模型未观察到、报告未观察到或采样作业失败率混称为同一弃权率。
  历史函数名保留，但当前不单独估计弃权率，不据此宣称评分质量或研究指标达标。
- 六个计数均须为非布尔整数且非负，`bound`、`sampled` 须为正，`rejected <= sampled`。
  空采样以 `ValueError` 拒绝，不将缺少分母写成 0%。`required=0` 时仅允许
  `required_observed=0`，返回 `required_coverage_ratio=0.0`，与后端聚合函数约定一致，
  **不是 100% 覆盖**；该工具边界不放宽当前报告 Schema 的 `requiredCriteria >= 1`。
- 覆盖率/拒收率有 20 项回归，包含于当前 102 项数学函数测试；独立构造绑定指标全集的所有子集，
  核对 bound 为 1–5 时全部 440 组计数表的可行性，另用 Fraction 对照拒收分数，
  覆盖跨槽位重复拒收、已观察/拒收重叠、计数汇总、不合法输入与超大整数计数。
  这些是内嵌数学用例，不包含研究数据文件或真人样本。

## 边界（如实声明）

- 立项承诺 **Cronbach's α ≥ 0.70**（docs/delivery-and-study.md §4.1）。若专家确认这些条目是
  **形成式行为清单**而不能用 α，必须**事前**与指导教师约定替代验收，不得测后改口。
- 人机一致性用 **双向混合、绝对一致、单次测量 ICC(A,1)**，点估计目标 ≥0.70；
  **不把相关系数当 ICC**，也不混合不同能力维度凑总 α。
- 60 人不足以稳健验证完整 6–8 因子结构；样本量与功效按计划预先报告。
- 本研究骨架不接平台数据库：分析输入是受控导出去标识副本，由人工复核后交付。
