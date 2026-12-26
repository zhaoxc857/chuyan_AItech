# 两轮匿名内容审阅

按 [研究方案 §4.1](../delivery-and-study.md) 邀请 3–5 位专家独立审阅。随附的 5 份首轮表均为空白，未登记判据，仅供演练，尚无专家投票或内容效度结论。正式发放前，先登记人数、相关性和可观察性判据、共识阈值、缺失处理及修订规则，留存带时间的原件。用登记后的规则新建批次，勿在空白包上补写判据。

## 发放首轮

在项目根目录使用 Python 3.10 或更高版本，无需安装第三方包。以下示例按 3 位专家组织。将已批准且可分享的规则保存为 UTF-8 纯文本 protocol.txt。请为每次运行指定新目录。

~~~powershell
python research/expert_review.py prepare --experts 3 --protocol protocol.txt --out .local/review/r1
~~~

工具核对 content/catalog.json、各发布包摘要、清单版本和部件引用，按清单读取角色、题文、追问和量规。v0.7.2 为 22 道整题与 248 个题目与行为的绑定，共 270 个评审项，其中 C01 使用第 4 版题文和量规。另有 148 个未绑定位置，仅在阅读材料列出，不统计缺失。扩题后请重新开始第一轮，原 18 题批次使用当时的源码和回收目录复核，禁止跨范围合并。

每位专家只收同批次的 **review.html 和本人一份 E01.csv 等编号表**。材料含保留测量题，限受邀专家使用。请只填最后四列，按材料中的 1–4 分评价条目设计，再填表决及建议。无法评价留空，保留原行，用带 BOM 的 UTF-8 CSV 保存。学生表现的 1、3、5 级锚点供参照。

组织者保管 kit.json、发放时的源码和材料原件。permissions.csv 单独记录署名授权状态与凭据编号。真实身份映射、签署凭据与匿名回收表分开保管，留空不代表授权。原始资料和结果均放在受控目录，不提交到版本库。

## 回收及第二轮

~~~powershell
python research/expert_review.py collect --kit .local/review/r1 --out .local/review/s1 .local/review/return1/E01.csv .local/review/return1/E02.csv .local/review/return1/E03.csv
~~~

每轮用发放时的源码回收，至少提交 3 份不同编号的有效表。4 或 5 人时把其余回收文件也列入命令。错版、重复、删行或越界值均会报错。**每份表至少有一项明确表决**，可选保留、修订、删除或暂缓。只给分或只写建议的整表会被拒收。单项可不投票，该项已有的评分仍计入统计。

summary.csv 分别列出两种评分的有效人数、按 1 至 4 分顺序的人数分布、均值和极差，以及各选项票数。缺失按计划人数计算，含未回收者。均值只用有效评分，少于两份有效评分不算极差。分歧表示至少两人给了不同值。三份有效回收表不保证每个条目都有三票。请逐项核对缺失和分歧，不把无人投票当成一致通过。

组织者参考内部 comments.csv，只填写 changes.csv 最后一列，逐项说明修订内容或维持理由，发放前去除身份线索。若题文或锚点有改动，先按项目流程发布修订版，更新对应部件、版本、引用和发布包摘要，再从新版源码生成第二轮。即使标题已改，changes.csv 中的首轮名称仍须保留。第二轮按条目编号衔接。新增、撤销或改号会改变审阅范围，须重新登记并启动首轮。

~~~powershell
python research/expert_review.py prepare --previous .local/review/s1/summary.json --changes .local/review/s1/changes.csv --out .local/review/r2
python research/expert_review.py collect --kit .local/review/r2 --out .local/review/s2 .local/review/return2/E01.csv .local/review/return2/E02.csv .local/review/return2/E03.csv
~~~

第二轮沿用原编号与规则，材料呈现首轮匿名分布和修订说明，表内不预填投票。发放前核对 HTML 与 CSV 的批次编号。回收后对照两轮 summary.json 的 returned 编号，记录中途缺席情况。工具不会强制两轮实收名单完全相同，也不自动判定共识。负责人按事前规则复核并归档原表、分歧、版本、修订理由、授权凭据及结论。摘要可核对内容变化，不能证明专家真实身份或独立性。

## 两轮逐项对照

v0.6.2 验收材料第 2 版起，组织者可以用两轮回收目录中的 `summary.json` 核对条目。先确认第二轮沿用了首轮登记判据、专家席位与条目编号。两轮题包可以不同，保留每轮发放和回收时的版本。按首轮、第二轮顺序提供文件，结果另存至新目录。

~~~powershell
python -B research/expert_review.py compare --first .local/review/s1/summary.json --second .local/review/s2/summary.json --out .local/review/overview
~~~

打开 `overview/comparison.html`，按条目编号、名称或修订记录查找，筛选第二轮有分歧、缺项、无人表决和题包有变化的条目。题包有变化表示对应整题发布编号或内容摘要不同，不能据此断定该指标的量规发生了变化。两轮均交只表示同一编号提交过两份表。仅有两份汇总时，逐项配对人数和变化人数留空。

### 核对同一匿名编号的变化

若两轮均使用第 2 版工具回收，可同时提供两轮汇总时的全部 CSV。以下示例要求两个回收文件夹内只放该轮实际收到的回收表。文件名和顺序可以不同，编号以表内为准。不要将空白表、修订记录、授权表或额外副本混入回收目录。

~~~powershell
$first = @(Get-ChildItem -LiteralPath .local/review/return1 -Filter '*.csv' -File | Select-Object -ExpandProperty FullName)
$second = @(Get-ChildItem -LiteralPath .local/review/return2 -Filter '*.csv' -File | Select-Object -ExpandProperty FullName)
python -B research/expert_review.py compare --first .local/review/s1/summary.json --second .local/review/s2/summary.json --first-files $first --second-files $second --out .local/review/paired
~~~

工具检查批次、前后关系、回收编号、分布及逐份评分与表决的摘要。旧版汇总没有逐份评分摘要，可用第一条命令核对分布。摘要仅用于发现记录不一致，不是身份证明或数字签名，也不验证修改建议原文是否变化。

- 相关性、可观察性、表决分别计算分母。同一条目的同一字段两轮都填，才算两轮均填。只填一轮、两轮空缺、整份未回收等情况不计为相同或改变。
- 例子中若第一轮收回 E01、E02、E03，第二轮收回 E02、E03、E04，两轮均交为 2。若其中一位没有在第二轮为某一项表决，这一项可对照的表决只有 1 份。少于两份的轮内分布不足以判断共识。
- `comparison.csv` 可在表格软件中筛选。评分分布从左至右对应 1、2、3、4 分。逐项变化人数只描述选择不同，不能据此推断修订有效。`comparison.json` 保留两轮汇总编号及统计，`releaseAuthorized` 始终为 `false`。
- 三种对照文件含题包和修订信息，供组织者在受控目录内核对。文件不复制席位名单、专家原始建议或逐人选项。去标识修订说明仍需由组织者检查。演练、正式审阅和独立盲评应分开归档。

## 可选的逐人离线页面

有了上述空白批次后，可在项目根目录或组织者包的“增补源码”目录，按所在轮次生成独立页面。首轮发放前运行第一条。收完首轮、登记修订说明并生成第二轮原件后，才运行第二条。

~~~powershell
python research/expert_forms.py --kit .local/review/r1 --out .local/review/forms1
python research/expert_forms.py --kit .local/review/r2 --previous .local/review/s1/summary.json --out .local/review/forms2
~~~

程序核对题库、原阅读材料、各席位空白表和轮次关系。只将与授权对应的 E01.html 等单份页面交给本人。第二轮公开首轮匿名统计和经核对的修订说明，请先去除身份信息。不得把其他专家的意见原文、草稿、组织者包或保留测量题交给试用者。授权和独立性由组织者另行核实。

专家用 Edge 或 Chrome 打开页面，按题打分和表决。关闭前可下载草稿，继续填写时只在同一批次、轮次和编号的页面恢复。最终仅交“导出回收表 CSV”所得文件。请保留全部行和原编码，按编号存入对应回收目录，沿用本页的 collect 命令。没有登记规则的页面标明“演练专用”，随附演练页和任何模拟回收都不得计入正式结果。
