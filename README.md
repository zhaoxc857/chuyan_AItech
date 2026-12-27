<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://cdn.jsdelivr.net/gh/zhaoxc857/chuyan_AItech@4458ab75c362283886bb4351555bba2da397ae3f/docs/assets/readme/cover-dark.webp">
    <img src="https://cdn.jsdelivr.net/gh/zhaoxc857/chuyan_AItech@4458ab75c362283886bb4351555bba2da397ae3f/docs/assets/readme/cover-light.webp" width="100%" alt="雏雁计划 CareerSim · 重要的对话，先在这里练一遍">
  </picture>
</h1>

<p align="center">
  <strong><a href="https://github.com/zhaoxc857/chuyan_AItech/releases/tag/v0.8.0">下载 Windows x64 · v0.8.0</a></strong><br>
  <a href="#开始练习">开始练习</a>
  &nbsp; · &nbsp; <a href="#本地开发">本地开发</a>
  &nbsp; · &nbsp; <a href="https://github.com/zhaoxc857/chuyan_AItech/blob/v0.8.0/docs/releases/0.8.0.md">版本说明</a>
</p>

**雏雁计划（CareerSim）** 是面向大学生的 AI 职业情境模拟与能力诊断平台。你可以用文字或语音回答面试官的追问，和客户商量交付范围，或向项目经理汇报风险。练完后，顺着报告里的点评找到自己的原话，挑一句重新说。

## 宣讲会临时换场，怎么办？

在面试题 [I07](content/i07/scenario.i07.v1.json) 里，你应聘的是招聘运营助理。

现在是 14:00，16:00 的宣讲会临时从东楼换到西楼。只有校方联络员能群发通知，15:20 后就不再办理。志愿者 15:30 才能到场。**从交文案到旧址有人引路，各由谁在几点前办妥什么？**

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://cdn.jsdelivr.net/gh/zhaoxc857/chuyan_AItech@4458ab75c362283886bb4351555bba2da397ae3f/docs/assets/readme/practice-dark.webp">
  <img src="https://cdn.jsdelivr.net/gh/zhaoxc857/chuyan_AItech@4458ab75c362283886bb4351555bba2da397ae3f/docs/assets/readme/practice-light.webp" width="100%" alt="宣讲会临时换场，第六轮。面试官追问通知和引路的安排，右侧显示练习进度。">
</picture>

> 我 14:30 前交文案，再请校方发，之后安排志愿者指路。

这句回答说清了交稿时间，面试官还有两个问题。你怎么确认校方已经发出通知？志愿者到场前，走到东楼的同学靠什么找到新会场？

在报告的 **逐轮复盘** 里选第 6 轮，点 **动手改写**。这次，把“请校方发”改成“请校方确认能否在 15:00 前群发并回传记录”，再补上“我在 15:25 前挂好路牌”。点 **查看改动** 对照两次回答。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="https://cdn.jsdelivr.net/gh/zhaoxc857/chuyan_AItech@4458ab75c362283886bb4351555bba2da397ae3f/docs/assets/readme/rewrite-dark.webp">
  <img src="https://cdn.jsdelivr.net/gh/zhaoxc857/chuyan_AItech@4458ab75c362283886bb4351555bba2da397ae3f/docs/assets/readme/rewrite-light.webp" width="100%" alt="改写前后对照。新稿请校方确认能否在 15:00 前群发并回传记录，由我在 15:25 前挂好路牌，志愿者 15:30 到东楼接岗。">
</picture>

<sub><a href="docs/assets/readme/">界面截图</a>来自 v0.8.0 的本地模拟练习。<a href="content/i07/samples/i07-medium.json">原答样例</a>和<a href="content/i07/samples/i07-good.json">改写样例</a>均为合成作答。</sub>

换到 [I08「版本提测遇到阻塞」](content/i08/scenario.i08.v1.json) 再试一次。导入 12 件商品却多出一条记录，主管 14:00 要决定是否发布。除了“我会跟进”，你能说清谁来排查、几点复测、来不及验证时怎么处理吗？

## 开始练习

1. **安装桌面版。** 在 [Windows 发布页](https://github.com/zhaoxc857/chuyan_AItech/releases/tag/v0.8.0) 任选中文 MSI 或 EXE。两种安装包均未签名，请先用发布页的 `SHA256SUMS.txt` 核对文件。首次打开会初始化本地数据库。
2. **选一道题。** 点「以访客身份开始」，在「任务库」按角色、维度或行为筛选。想复现上面的例子，选面试官的「宣讲会临时换场」。在「情境详情」查看模型来源和授权说明，确认后点「开始文字练习」。离线文字演示无需 API Key。
3. **看报告。** 点「结束并评分」，等报告就绪后选择「查看诊断报告」。访客会话 24 小时有效，需要留存时请点「下载脱敏报告」。想跨天复练，可以先注册并登录，再开始练习。

<details>
<summary><strong>校验安装包与升级旧版</strong></summary>

在下载目录打开 PowerShell，按文件名选一条命令，将输出与校验清单中同名文件的 SHA-256 比对。

```powershell
Get-FileHash -Algorithm SHA256 -LiteralPath .\CareerSim-0.8.0-windows-x64-zh-CN.msi
Get-FileHash -Algorithm SHA256 -LiteralPath .\CareerSim-0.8.0-windows-x64-setup.exe
```

升级前请等待云评审完成，退出旧版并备份练习数据。v0.8.0 调整了评审规则，旧规则下未完成的云评审可能停止。已生成的报告仍可查看，保留的作答可按提示重新练习。

</details>

## 选择练习方式

| 想练什么 | 从哪里开始 | 练完看什么 |
| --- | --- | --- |
| 面试时说清个人贡献 | 「岗位训练」里点「试用示例」，或对照简历与岗位要求 | 哪些要求有经历支撑，哪些只提到了团队成果 |
| 和客户确认交付范围 | 「任务库」里选「处理交付范围变更」 | 有没有说清新增需求对交期的影响，约好如何确认变更 |
| 向项目经理汇报进展 | 「任务库」里选「提交阶段汇报」 | 哪些已经完成，哪些还待验证，下一步需要谁做决定 |
| 让下一次回答更具体 | 在普通练习报告中选一个目标，登录用户可点「加入明日复练」 | 从「训练中心」继续，换题对照同一行为的原话。要保留新稿，另点「保存到本机」 |

[完整题库](content/README.md)含 **18 道日常训练题和 4 道前后测保留题**。评分量表覆盖六个维度，共 18 项可观察行为。六个维度分别是表达结构、理解需求、专业准确、方案解决、沟通协作、风险与闭环。每道题只看其中相关的几项。

### 怎么读报告

- **从点评找回原话。** 角色对话和评审分开进行，报告会标明各自的来源。点开引文，回到对应轮次核对上下文和后续更正。
- **先看评分依据。** 整场练习中证据不足的项目会标为「未观察到」，不计零分。明确推责等行为则可能成为低分依据。语速和停顿等语音观察也不计入六维分数。
- **选一个目标再答一次。** 本机改写和自检不上传，也不改变原报告或分数。跨题时对照同一行为的原话，分数趋势只在可比组内查看。

### 模型与数据

桌面版在本机运行，内置数据库。离线模拟可体验文字对话和报告，模拟分数不进入正式成长基线或研究分析。

- **外部模型**　登录后在「账号与模式」配置 [DeepSeek API 或 ChatGPT 订阅](docs/chatgpt-and-feedback.md)。对话和评审可以分别配置，授权发送后可能消耗额度或产生费用。新稿 AI 复评需要单独确认。
- **语音练习**　录音转写后先核对，再发送。首次启用本机转写可能需要联网下载模型。外部转写和朗读需另行设置。
- **个人材料**　简历与岗位要求在本机匹配，离开页面即清空。AI 追问需另填经历并逐次确认。请先去掉姓名、联系方式和机密信息。删除本机记录无法撤回已导出的文件、备份或已发送给第三方的内容。

> **使用范围**　报告只分析本次作答，供练习和教学参考。请勿用于招聘筛选、心理测评或人员排名。v0.8.0 用合成作答测试了真实 DeepSeek 对话与评审，专家审定和真人训练效果研究尚未完成。

## 本地开发

前端用 **Next.js 16、React 19、TypeScript** 开发，静态导出后由 **Tauri 2** 桌面窗口加载。桌面版在本机启动 **FastAPI、Worker 和 PostgreSQL 16**。界面和 API 共用一个本机地址，后台任务负责角色回复、转写和评分。

### 浏览器预览

准备 Node.js（推荐 24 或 26）和 pnpm，在仓库根目录运行以下命令。

```powershell
pnpm --dir apps/desktop install --frozen-lockfile
pnpm --dir apps/desktop dev
```

打开终端显示的地址，默认是 `http://localhost:3000`。浏览器默认使用模拟数据，只有 C01「向客户解释项目延期」，无需 Python、数据库或密钥。预览时请用访客或虚构账号。要体验上面的 I07 和完整题库，请使用桌面版。

<details>
<summary><strong>后端开发与独立冒烟测试</strong></summary>

以下示例使用 Windows PowerShell 和 Python 3.12。SQLite 测试库放在新建的虚拟环境中。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e "./services/platform[dev]"
.\.venv\Scripts\python.exe services/platform/scripts/smoke.py --migrate --seed --database-url sqlite:///./.venv/smoke.db
```

完整联调使用独立的 PostgreSQL 开发库。请在每个终端设置指向该库的 `PLATFORM_DATABASE_URL`。先运行 `.\.venv\Scripts\python.exe -m career_sim bootstrap` 完成迁移和题库导入，再分别运行下面两条命令。

```powershell
.\.venv\Scripts\python.exe -m career_sim api
.\.venv\Scripts\python.exe -m career_sim worker
```

详见[后端开发说明](services/platform/README.md)和[环境变量示例](services/platform/.env.example)。

</details>

<details>
<summary><strong>运行检查与构建 Windows 安装包</strong></summary>

从仓库根目录校验契约、题库和前端。前两项只需 Python，最后一项需先安装前端依赖。

```powershell
python contracts/tools/validate_contracts.py
python content/tools/validate_content.py --self-test --check-fixture
pnpm --dir apps/desktop verify
```

在 Windows x64 上准备 Rust、MSVC 构建工具和 WebView2，完成上面的前后端依赖安装后，按[桌面打包说明](services/platform/packaging/README.md)构建。依赖准备脚本会将固定版本的 Python 包解压到 `services/platform/.deps`，首次构建后端还需要下载 PostgreSQL 二进制文件。

```powershell
.\.venv\Scripts\python.exe -m pip install pyinstaller==6.22.3
.\.venv\Scripts\python.exe services/platform/scripts/prepare_offline_deps.py
.\.venv\Scripts\python.exe services/platform/packaging/build.py
pnpm --dir apps/desktop desktop:build
```

安装包输出到 `apps/desktop/src-tauri/target/release/bundle/` 下的 `msi` 和 `nsis` 目录。

</details>

## 项目文档

| 方向 | 入口 |
| --- | --- |
| 桌面交互 | [前端与 Tauri](apps/desktop/README.md) · [视觉与无障碍规范](design.md) |
| 系统实现 | [架构设计](docs/architecture.md) · [领域模型与 API](docs/domain-and-api.md) · [接口契约](contracts/README.md) |
| 内容与评审 | [题库维护](content/README.md) · [角色、量表与评分](docs/ai-and-scoring.md) · [模型连接](docs/chatgpt-and-feedback.md) |
| 教学与研究 | [研究设计](docs/delivery-and-study.md) · [受控施测](docs/releases/study-check.md) · [回执与盲评工具](research/README.md) · [统计分析计划](research/analysis_plan.md) |
| 测试与发布 | [回归与验收](qa/README.md) · [版本清单](VERSION.md) · [历史验收记录](docs/releases/roadmap-068-072.md) · [ChatGPT 联调](docs/releases/chatgpt-windows-check.md) |
