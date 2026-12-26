# 研究回执与盲评复算验收

2026-12-25 在 Windows 本机完成离线演练。使用合成作答和程序生成的评分表，全程无需真实账号、外部模型或个人资料。

## 复现演练

在项目根目录或组织者包的「增补源码」下运行以下 PowerShell 命令。需 Python 3.12，跨语言格式校验还需要 Node.js。下文用同一个 `$python`。

```powershell
$python = "python"
& $python -B -I -S -X utf8 research/metrics.py --self-test
& $python -B -I -S -X utf8 -m unittest discover -s research -p "test_*.py"
```

2026-12-26 第 4 版组织者材料的研究工具 **204 项通过**，涵盖盲评批次、缺评处理、重复观测和统计复算。只复现 60 人模拟流程时可运行下列用例。该用例在临时目录生成数据，结束后自动清理。

```powershell
& $python -B -I -S -X utf8 -m unittest discover -s research -p "test_study_summary.py" -k end_to_end_60_participant
```

另用同一批合成数据逐项执行了回执校验、导入、生成盲评包、回收评分表和统计汇总。演练使用数据种子 20261127，盲评顺序种子 99，两张模拟评分表的种子分别为 101 和 202。

| 核对项 | 实测结果 |
| --- | --- |
| 文件与盲评材料 | 120 个回执包、240 场作答通过校验，生成 240 条盲评记录，两张表均可对账 |
| 演示模式 | 60 人完成前后测配对，两组各 30 人。六维 α、评委间 ICC、AI 与评分均值的 ICC、主比较 ANCOVA 和六维 Holm 校正均可计算 |
| 同一批数据按默认正式规则汇总 | 排除全部 240 场，配对人数为 0，主比较和一致性指标均无定义 |
| 错配与报告显示 | 映射表中的评分、权重、卷号或发布版本与原回执不一致时拒绝汇总。指定 `--confidence 0.9` 时，八处区间均标为 90% |

## 复用命令处理一批回执

使用项目根目录或「增补源码」作为工作目录。在本机受控位置使用全新的 `study` 文件夹。将本批去标识回执单独放入 `study/receipts`，其他文件放在该目录之外。以下命令采用默认准入规则。演示旧包或模拟数据时，在 `import` 和 `study_summary.py` 两条命令末尾分别加 `--demo`，并单独保存演示结果。

```powershell
& $python -X utf8 research/receipt_importer.py verify --input study/receipts
& $python -X utf8 research/receipt_importer.py import --input study/receipts --out-dir study/tables
& $python -B -I -S -X utf8 research/blind_packet.py generate --input study/receipts --out-dir study/blind --key-map study/private/map.json --rating-page
```

### 组织者发放一批材料

1. 先核对授权、入组和脱敏情况。生成工具使用输入目录内的全部有效会话，正式分析另行筛选。逐轮检查提问与确认作答中是否残留身份或分组线索，发现问题先停止发放。不要直接修改已生成的网页或 CSV 来修补文本。
2. 保管好原回执和 `study/private/map.json`。省略 `--key-map` 时，默认位置为 `study/blind-private/blind_key_map.json`，后续两条命令也要改用该文件。发放目录须为空或不存在，私有映射须在发放目录外且不能重名。请单独设置保管目录的访问权限。
3. 只生成一次，给至少两位独立评委各发同一份 `study/blind/blind_rating.html` 和各自的匿名编号。请勿发送整个工作目录、题库、私有映射、原回执或他人的评分结果。组织者包根目录中的「盲评演练.html」只有两份虚构作答，不能用于正式回收。

### 评委独立填写

- 在本机用 Edge 或 Chrome 打开评分页。填入分配的编号，例如 `R01`。编号长 2 至 16 个字符，首位用英文字母，其余可用英文字母、数字、短横线或下划线。请勿填姓名、学号或邮箱。
- 对照每轮作答和当前指标的 1、3、5 级表现说明，独立选择 1 到 5 的整数。资料不足选「未观察到」。选「定位未评」检查遗漏。小屏可在作答和评分区之间跳转。
- 中途离开前点「下载进度」，确认文件已保存。继续时重新打开同一文件，点「导入进度」选择本人的 JSON。页面不会自动保存或上传。完成后点「导出评分表」，只交回本人的 CSV。进度 JSON、题目内容审阅表和试用反馈单分别保管。

如需使用传统表格，可发放 `blind_packet.md` 或 `blind_packet.json`、空白 `rater_sheet_template.csv` 和经核实的对应量表。每行保留盲号及题号，填写同一 `raterId`，适用项填 1 到 5 的整数或 `not_observed`，保留预填的 `not_applicable`。旧题库和当前量表不匹配时，先核对原版量表，再省略 `--rating-page` 生成表格。

### 组织者回收与汇总

按已登记编号核对来源。以下示例将两份完整的原始评分表分别存为 `study/r1.csv` 和 `study/r2.csv`，不要改动内容。

```powershell
& $python -X utf8 research/blind_packet.py collect --key-map study/private/map.json --raters study/r1.csv study/r2.csv --out study/private/reconciled.json
& $python -X utf8 research/study_summary.py --receipts study/receipts --key-map study/private/map.json --raters study/r1.csv study/r2.csv --out study/private/summary.json
```

`collect` 核对整批评分表。每次重新生成都会产生新批号，即便题序和种子相同，也必须配套使用原批次的材料。新版映射 v2 在 `study_summary.py` 汇总时还会核对原回执中的题文、确认作答和盲号对应关系。旧版 v1 可配原表读取，无法通过旧编号排除跨批误用。核对机制不能证明评委身份，也不能证明实际收到的页面未经修改。

### 第 4 版如何核对缺评

旧批次保留原回执、原始评分表及对应映射。用第 4 版工具复算时，将命令中的输出文件改成新文件名，保留旧版结果。无需重新给评委发卷。新版汇总的 `calculationRevision` 为 2。

若收表时提示重复，核对是否把同一评委的表导入了两次。若提示漏评，核对本批盲号是否逐一交回。请让评委独立补齐缺行，不代填“未观察到”。评委确认依据不足并选择“未观察到”属于有效填写，可以进入下列缺失检查。

1. 先检查 `admission.exclusions`。再对照 `coverage.imported`（通过文件校验的全部场次）和 `coverage.admitted`（当次筛选后）。各自统计最终 AI 报告和独立人评的未观察项。空白分母保留为空。
2. 对照 `counts.receiptPairs` 与 `counts.humanPairs`。前者指回执可配对人数，后者指取得完整盲评综合分的人数。未提供盲评表时后者为空，正式主结局为 `missing_human_ratings`。单独运行 `collect` 只核对收到的批次，正式准入以 `study_summary.py` 为准。
3. 若两个人数不同，查看 `coverage.admitted.human.missingOverallByTimepoint` 和 `pairsMissingOverall`。一人前后测各有两题，任意一场缺少必需人评时，该人退出完整配对的主比较。不能把另一道满分题当成整卷 100 分。可选项未观察到且仍能算出完整综合分时，可继续参加比较。零分有效。
4. 逐维查看 `n` 和 `participants`。同一人可能贡献多场，可靠性区间按人处理重复记录。完整的单场和单维评分可以继续用于一致性核对。某个维度不能比较时，六维校正保留原定次数。

例如两位评委给 6 位模拟学生的 24 场作答打分。若一人在后测一题的必需项上选择“未观察到”，原始回执仍有 6 人，完整盲评配对剩 5 人。综合分可核对 23 场，其余维度可能仍有 24 场。各自的计算规则见[分析草案](../../research/analysis_plan.md)。

## 真实研究边界

本次演练预设了实验组提升，模拟评分也由合成等级加扰动生成。由此算出的效应量和一致性无法证明真实训练效果或专家认可度。

正式施测前应完成方案与伦理审批，冻结题目、模型、评分规则和缺失处理。每人受控完成 T0、T4 两次测量，分别使用 A 卷（I01、C01）和 B 卷（I02、P01），可交换卷序。当前导入规则要求完整评分且评审来源为 `openai-compatible`，排除模拟、ChatGPT 套餐评审和预设话术降级记录。仍需独立核实采集来源、盲态和评分者身份。现有完整配对汇总无法替代对全部随机分配者的分析。详见[分析方案草案](../../research/analysis_plan.md)和[研究工具说明](../../research/README.md)。
