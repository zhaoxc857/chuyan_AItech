# Claude Code 自动交接与新会话续接

适用于终端、VS Code，以及 Claude Desktop 的 **Code 页面**。Python 3.10+，仅用标准库，无需安装额外依赖；沿用当前 Claude Code/Magpie 的地址、密钥和模型配置。

**Windows 双击全自动启动：**在项目根目录双击 `Start_Claude.bat`，默认采用 **Claude Code CLI 无头新会话模式**（沿用当前 Magpie / xingchiAPI 地址、密钥和模型配置），支持锁屏无人值守运行、硬性轮次上限与真正的多路并发。目标提示词已固定，不需要手动输入任务。默认 2 路并发、单会话硬上限 25 轮（远低于公益站单会话 100 轮限制）；每次完成子任务后强制更新任务计划、进展报告与交接文档，随后自动退出当前会话并以全新 UUID 创建下一会话继续执行。
- `Claude_Dashboard.bat`：启动本地实时监测网页工作台（`http://127.0.0.1:18765`），可实时查看多路并发会话轮次（对比 100 轮红线）、`stream.jsonl` 工具/思考轨迹、调度器终端日志、三份交接文档，并支持在网页端直接配置 **1–4 路并发**、选择星驰公益站模型、启动、预览、优雅停止或终止。
- `Stop_Claude.bat`：请求在当前步骤保存交接后平滑停止。

下载或移动时，请保留根目录 `.bat` 与 `tools/claude-continuity/` 同仓结构；BAT 依赖同包 Python 文件。

## 无人值守模式（现在的默认入口）

### CLI 全自动并发入口（推荐 & 默认）

- 默认通过 `claude -p --session-id <全新UUID> --max-turns 25` 调度，直接走用户已配好的 Magpie 本地代理（如 `http://127.0.0.1:3425`）。
- 若需 3–4 路并发，可在 `Claude_Dashboard.bat` 网页端选择并发数，或运行 `Start_Claude.bat --workers 4 --max-turns 25`。
- **多泳道独立并发（提速推荐）**：在 `Claude_Dashboard.bat` 中选择「**多功能并发泳道**」模式（或命令行 `Start_Claude.bat --lanes`），同时开多个会话分别完善后端 BYOK、前端桌面、内容题库、QA/研究工具，各泳道互不等待全局审查、通过自检后立即异步写回并开新 UUID 会话继续。
- 遇 429 限流会自动退避等待（60s–900s）并自动降为串行，防止打爆并发配额。
- 显式保留 Desktop UI 界面入口：`Start_Claude.bat --transport desktop`；旧手动任务菜单：`Start_Claude.bat --menu`。

### Desktop 界面入口（可选 `--transport desktop`）

- 先打开 Claude Desktop 的 **Code** 标签，保留当前已配置的 Magpie 模型与权限。脚本不会修改登录、模型、权限或安全设置。
- 双击 `Test_Claude_Desktop.bat` 可单独验证：创建一条真实连接测试聊天，只写测试交接，不改业务源码。
- `Start_Claude.bat` 通过 Windows 辅助功能的按钮调用和输入框接口创建新聊天，分别选择规划/执行/审查的独立目录，然后发送固定提示词。聊天会保留在应用自己的会话列表里。
- 每条聊天带唯一 `[DESKTOP_AUTO:...]` 标记；项目钩子确认实际 Desktop 会话 ID，只有结果 JSON、计划、进展与交接均通过校验，并且 Stop 钩子确认完成后，调度器才认为本步完成。
- GUI 操作串行排队，创建后的两个模型任务可并发运行。不会用同一输入框同时发送两条任务，也不会自动归档或删除旧聊天。
- 首次用系统自带 .NET Framework 编译 `DesktopBridge.cs`，不需要 pip/npm 安装。辅助进程隐藏控制台窗口；所有实际聊天都在 Claude Desktop 内运行。
- 目录切换、按钮调用或消息可见性校验失败时明确报错并保留现场，不会偷偷改回 CLI，也不会反复向旧聊天发送相同任务。脚本不覆盖已有输入草稿。
- UI 版本变化可能影响控件名称。当前已观察的入口为 `New`、`Folder: ...`、`Prompt`、`Send`。辅助功能桥不使用固定屏幕坐标。
- Desktop 无 `--max-turns` 参数；界面模式每个会话只安排一个小步骤，固定提示词要求约 20 次工具调用内交接。30 agent 轮次硬上限仅适用于显式 CLI 模式；公益站的实际计数规则仍需按站点口径核对。
- 原隐藏 CLI 模式保留为显式选项：`Start_Claude.bat --transport cli`；旧的手动任务菜单仍为 `Start_Claude.bat --menu`。

建议保持 Desktop 运行和桌面解锁，避免手动切换正在创建中的新聊天。若出现登录或权限提示，脚本会停止并保留现场，不会代为改变这些设置。

固定提示词在 `autopilot.py` 的 `MASTER_PROMPT` 中。它要求根据最新计划、交接和进展推进当前可本地验证的工程任务，保留现有架构和 BYOK 约束，明确区分源码实现、实测与待验收事项，不把专家审核、真人研究和成果审批编造成完成。

每一轮按以下流程自动执行：

1. 扫描 `docs/` 中的计划、进展、交接 Markdown，以及 README、VERSION 和之前生成的三份持续文档。
2. 在 `.local/claude-continuity/autopilot/rounds/` 创建只含允许源码的本地 Git 副本；**原项目没有首次提交或存在未提交文件也能使用**。不改动原仓库提交历史。
3. 全新规划会话核对源码，选出最多两项互不依赖、文件范围不重叠的小任务。有依赖的事项留到下一轮。
4. 两个独立 worktree 中启动全新执行会话。每个会话完成一步就输出计划、进展和交接，由脚本保存并汇总。
5. 新的审查会话检查合并后的实际改动，运行对应验证并处理同任务范围内的集成缺陷。调度器另做 Python 语法和 JSON 格式检查。
6. 只有审查批准、存在明确通过的检查、没有报告失败检查，且改动未越界时，才通过带备份的事务写回项目。写回前检查原文件哈希，其他程序的源码改动会触发重新规划。
7. 更新持续文档和原计划书的自动推进区域，然后重新读取项目现状，进入下一轮。所有模型调用都用新 UUID，不延用旧聊天历史。

默认并发为 **2**；没有原先的“12 会话后回菜单”限制。界面模式每个小步骤创建新聊天；CLI 模式每个新会话最多 30 agent 轮次。循环持续到当前可自动执行的工程阶段收口、用户停止、连续三轮未取得可写回进展，或遇到无法自动处理的阻塞。

文档维护位置：

| 文档 | 用途 |
| --- | --- |
| `docs/AUTOPILOT_PLAN.md` | 当前工程阶段计划及下一步 |
| `docs/AUTOPILOT_PROGRESS.md` | 追加的逐步进展，区分副本交接、未通过验证和已写回增量 |
| `docs/AUTOPILOT_HANDOFF.md` | 最新状态、阻塞、决策及恢复位置 |
| 最新 `docs/project-plan-*.md` | 保留原文，仅更新明确标记的自动推进区域，并链接上述三份文档 |

每个规划者、执行者和审查者仍有独立的三份交接及历史快照，位于对应轮次目录。中断后再次双击会恢复未完成阶段；已保存完整交接的执行步骤不会因为审查阶段重启而重新执行。未通过验证的工作副本会保留，下一轮可通过进展记录识别原因。

限流和临时网络/服务错误会退避等待，默认从 60 秒逐次增加，最多 900 秒；每个阶段最多重试 5 次，每次都是新会话。检测到限流后，本次运行后续新会话还会自动降为串行，减少并发冲突。鉴权失败不反复重试。不同任务独立保存现场；已完成的另一任务可继续审查。重试仍受原账号配额和站点允许并发约束。

源码副本排除 Git 忽略文件、环境密钥、数据库、原始 Word 材料、日志、缓存和构建产物。已有 `node_modules`、`.deps`、`.venv` 可映射供副本使用，避免重装；共享依赖不应被会话安装或更新。CLI 模式给验证进程设置副本临时数据库地址；Desktop 模式要求执行者在验证命令中显式指定临时数据库，不向现有 Desktop 进程注入环境。需要真实 PostgreSQL 的检查仍须如实标注是否实际完成。

CLI 自动模式允许副本内的 `Read/Glob/Grep/Edit/Write/Bash`，使用 `dontAsk`，不启用跳过全部权限检查，并禁用额外 MCP 与嵌套 agent。Desktop 模式沿用应用当前的权限、模型和连接器，不自动改变这些设置；提示词要求由外部调度器管理并发，不能自行另开 agent。工作目录隔离、提示词和写回路径校验不是操作系统权限沙箱。审查结果仍属于模型辅助工程证据，不能替代正式发布、原生交互验收或研究认证。

脚本自动写回的是本地开发增量，不推送、不部署、不发送申请、不开展真人研究。遇到需要额外凭据、人工专家或审批的事项，写入交接并优先选择其他可执行任务；没有其他可做事项时保存现场退出。

仅预览、不调用模型：

```powershell
Start_Claude.bat --dry-run
```

可选参数（不填即可全自动）：

```powershell
Start_Claude.bat --workers 1 --max-turns 20
Start_Claude.bat --max-cycles 3
```

`--max-cycles 0` 为持续执行；`--max-cycles 3` 只执行至多三轮。再次双击代表明确重新开始/续接，会清除先前的停止标记。若只需看状态，请打开 `Claude_Dashboard.bat` 或运行 `Start_Claude.bat --status`。需要旧的手动任务菜单时运行 `Start_Claude.bat --menu`。

以下章节记录旧版单任务接口及交互式钩子；它们仍可用，但不是 BAT 的默认行为。

本工具提供两个入口：

| 用法 | 每次任务结束 | 新会话 | 并发 |
| --- | --- | --- | --- |
| `Start_Claude.bat` 默认 Desktop 模式 | 钩子校验结果和三份交接，控制器归档 | **在 Desktop Code 界面新建真实聊天并发送任务** | 两个独立目录分别创建聊天，模型任务并发 |
| Desktop / VS Code / 交互式终端 | 项目钩子要求更新三份文档，检查并保存最后回复 | 由你在界面中创建；钩子注入上次完整交接 | 独立 worktree 中分别打开 |
| `continuity.py run` 后台自动执行 | 每完成一个子任务，外部脚本校验并保存三份文档 | **脚本自动启动全新 Claude 进程和 UUID**，读取磁盘交接继续 | `--workers 2` 等参数控制；每个任务使用独立目录 |

要在应用里看见自动创建的聊天，使用 **`Start_Claude.bat` 默认 Desktop 模式**。单独运行 `continuity.py run` 是保留的 CLI 接口，不会在应用中创建聊天。仅安装交接钩子也不会自动点击新建。

## 1. 当前项目直接使用

以下命令均在项目根目录运行。

安装项目钩子（首次安装后新开一个 Claude Code 会话）：

```powershell
python tools/claude-continuity/continuity.py install
```

只预览启动参数，不调用模型：

```powershell
python tools/claude-continuity/continuity.py run --goal "你的具体开发任务和验收标准" --dry-run
```

自动执行一个任务：

```powershell
python tools/claude-continuity/continuity.py run --goal "你的具体开发任务和验收标准"
```

每个会话只做一个可验收的小步骤，输出计划、进展和交接，然后退出。调度器以新 UUID 启动下一会话，重新读取交接，不使用 `--resume`、`--continue` 或压缩历史来冒充新会话。

默认一次运行每个任务最多启动 **12 个新会话**，并发 **1**，每会话最多 **30 个 agent 轮次**，单会话超时 **1800 秒**。未完成时保留现场，再运行继续：

```powershell
python tools/claude-continuity/continuity.py run
```

这里不需要重新输入目标。`run` 不带目标时读取保存的任务配置；若已有多个任务，会恢复这些任务，默认仍串行执行。已有 `done` 任务会跳过；同一 ID 不允许换目标，以免串任务。新任务用新的 ID：

```powershell
python tools/claude-continuity/continuity.py run --task another-task --goal "另一个独立任务"
```

查看状态、在当前步骤交接后停止、确认继续：

```powershell
python tools/claude-continuity/continuity.py status
python tools/claude-continuity/continuity.py stop
python tools/claude-continuity/continuity.py run --resume
```

`--resume` 在这里是**本调度器的解除停止标记选项**，不会传给 Claude；每次仍创建全新会话。Ctrl+C 会终止本调度器启动的进程树并保存中断现场；不会查杀其他 Claude 会话。Windows 使用 Job Object，控制进程意外退出时也会清理所管理的子进程树。

### 关于公益站的 100 轮

目前只能确认用户提供的“单会话 100 轮”信息，尚未实测该站的计数口径。用户发言轮数、Claude 的 agent 轮次、工具调用次数和网关请求次数可能不同。

因此默认用较保守的 **30 agent 轮次/新会话**，并要求更早做完小步骤就交接。这个值不是对公益站计数器的精确测量，也不保证网关一定按 CLI UUID 重置自己的计数。可根据站点规则和实际日志调小：

```powershell
python tools/claude-continuity/continuity.py run --max-turns 20 --max-sessions 20
```

允许的 `--max-turns` 范围是 1–60。新开会话不会增加账号总额度、请求速率或站点允许的并发数。

## 2. 两路并发

可以并发跑，但需要站点允许相应并发。建议先用两路；如果网关或站点串行处理请求，增加进程数未必提高速度。

当前项目尚无首次 Git 提交，源码多数仍是未跟踪文件。**脚本不会自动把整个目录提交到 Git。** 先自行核对文件与忽略规则，建立经过确认的源码基线提交；不要把原始申请材料、密钥、数据库或缓存一起提交。

准备配置：

```powershell
Copy-Item tools/claude-continuity/tasks.example.json tools/claude-continuity/tasks.local.json
```

编辑 `tasks.local.json` 中的实际任务目标。示例只有两个只读审查任务，不会自动启动开发。然后创建两个独立工作目录并预览：

```powershell
python tools/claude-continuity/continuity.py worktrees --config tools/claude-continuity/tasks.local.json
python tools/claude-continuity/continuity.py run --config tools/claude-continuity/tasks.local.json --workers 2 --dry-run
```

正式运行：

```powershell
python tools/claude-continuity/continuity.py run --config tools/claude-continuity/tasks.local.json --workers 2
```

`worktrees` 只从干净的 HEAD 基线创建目录和 `continuity/<任务ID>` 分支；不会创建提交、合并分支、推送或删除已有工作目录。已有独立工作副本也可直接填写为 `cwd`，无需使用 `worktrees` 命令。脚本拒绝在并发任务之间使用相同或互相嵌套的工作目录。

各 worktree 需要各自能运行项目工具。依赖安装、环境文件以及不同端口的服务不会自动复制或启动。任务目录隔离是协作约定和冲突检查，不是操作系统文件访问沙箱。

任务 JSON 示例：

```json
{
  "tasks": [
    {
      "id": "backend",
      "cwd": ".local/claude-continuity/worktrees/backend",
      "goal": "你的后端任务和验收要求",
      "read_only": false,
      "allowed_tools": ["Read", "Glob", "Grep", "Edit", "Write"],
      "depends_on": []
    },
    {
      "id": "frontend",
      "cwd": ".local/claude-continuity/worktrees/frontend",
      "goal": "你的前端任务和验收要求",
      "read_only": false,
      "allowed_tools": ["Read", "Glob", "Grep", "Edit", "Write"],
      "depends_on": []
    }
  ]
}
```

需要先后执行的任务可以用 `depends_on` 指定其他任务 ID。依赖全部 `done` 后才启动，且会读入依赖任务的交接文件；不会自动把依赖分支合并进当前目录。代码集成需另外定义明确任务，由你审阅合并。任务 ID 不得重复，依赖不得缺失或成环。

## 3. 文档与恢复机制

后台每个任务有独立目录：`.local/claude-continuity/tasks/<任务ID>/`。

| 文件/目录 | 内容 |
| --- | --- |
| `PLAN.md` | 更新后的完整计划，包含完成项和待办 |
| `PROGRESS.md` | 最近一步的实际改动、验证命令及结果 |
| `HANDOFF.md` | 决策、未完成事项、阻塞和下一步 |
| `checkpoints/` | 每次完整交接的历史快照，包含三份正文及结构化结果 |
| `state.json` | 权威快照指针、任务状态、会话 ID、尝试次数 |
| `task.json` | 可重新启动的任务配置，不保存 API Key |
| `sessions/` | 每会话提示词、原始流式日志及错误日志 |
| `RECOVERY.md` | 出错/轮数耗尽/超时的未验收现场；下次优先核对 |
| `events.jsonl` | 交接与中断记录 |

调度器要求 Claude 返回包含三份文档正文的结构化结果；校验后先写完整历史快照，再原子替换 `state.json`，最后更新便于阅读的三份文档。写入中断时，下次启动按权威快照修复，不会把半份文档当成完整交接。

`PROGRESS.md` 是最近一步的进展，完整历史保留在 `checkpoints/`。以上运行数据位于现有 Git 忽略的 `.local/` 下，仍然是本机文件，重要进度请自行备份。

状态：`pending` 待开始；`running` 执行中；`continue` 可自动续接；`done` 本任务完成；`blocked` 缺少权限或信息；`error` 本步失败。完成状态来自模型的结构化报告，脚本不替代独立代码审查或项目验收。

遇到限流，当前错误现场保存后，调度器不再启动其他新会话；已运行的步骤允许完成交接。鉴权失败、缺失结构化结果等错误不会自动换会话反复试。达到 agent 轮次上限时可带着未验收现场自动续接，连续三次没有完整交接则停止，防止空转。

处理阻塞原因后，显式重试：

```powershell
python tools/claude-continuity/continuity.py run --retry-failed
```

用户中断过则再加 `--resume`。上次控制进程中断、但没有保存结果的 `running` 状态会转为 `error`，要求先核对现场再重试。

## 4. 工具权限与 Magpie

后台使用 `dontAsk`，不会弹出无人可答的权限问题，也不会自动切换成跳过权限检查的模式。默认预批准 `Read/Glob/Grep/Edit/Write`；有工具调用被拒绝时，任务即使声称完成也会记录成 `blocked`。

需要命令行验证时，在任务配置的 `allowed_tools` 中加入你已核对的具体命令规则，例如：

```json
"allowed_tools": ["Read", "Glob", "Grep", "Edit", "Write", "Bash(python contracts/tools/validate_contracts.py)"]
```

现有用户/项目权限设置仍参与 Claude Code 的最终权限判断。实际命令与规则不匹配时会阻塞，先检查日志中的 `permission_denials` 再调整。`read_only: true` 则限制为读取/文件检索工具，并停用额外 MCP 服务。

默认执行 PATH 中的 `claude`，继承现有用户配置和环境变量。本机已有 Magpie 的 `ANTHROPIC_BASE_URL` 等配置，因此不需要复制密钥。脚本不会修改这些字段。

如果你的 Magpie 设置只通过专用启动器临时注入，可指定启动器：

```powershell
python tools/claude-continuity/continuity.py run --claude claude-magpie --goal "你的任务"
```

结构化结果依赖 CLI 的 `--json-schema` 支持以及实际供应商的兼容性。本机检查到 Claude Code 2.1.223；完成了离线流程测试，尚未对公益站进行真实调用或验证并发配额。

## 5. 交互会话的钩子行为

`install` 合并写入当前项目 `.claude/settings.local.json`，保留现有权限与其他钩子；首次修改前将原文件备份到 `.local/claude-continuity/backups/`。重复安装不会重复添加相同钩子。

- `SessionStart`：注入上个完整交接的副本和本次文档路径。
- `UserPromptSubmit`：记录三份文档的指纹，提醒本轮更新。
- `Stop`：若本轮没有更新全部文档，阻止结束一次，让 Claude 补写；仍不成功时记录失败，避免无限钩子循环。不会把失败记录成完整交接。
- `SessionEnd`：记录退出原因与最近交接是否完整，不在退出时发起模型请求。

交互式会话记录在 `.local/claude-continuity/desktop/<会话ID>/`，与后台任务状态分开。交互式新会话只继承同一项目最后一份完整交接；新任务须核对目标，不能直接接管其他任务。并行使用不同 worktree 时各自安装钩子，避免同一项目的最后交接指针混用。

要移除钩子，在项目设置里删除 command 末尾为本脚本 `continuity.py hook` 的四个钩子项，保留其他设置；或对照备份恢复相应字段。不要直接覆盖安装后你又修改过的全部设置。

## 6. 离线自测

```powershell
python -m unittest discover -s tools/claude-continuity -p 'test_*.py' -v
```

测试通过真实 Python 子进程模拟 Claude 输出，并实际创建本地 Git 副本和并发 worktree，覆盖新 UUID 轮换、自动规划与审查、文档更新、跨运行恢复、并发区间重叠、权限拒绝、限流退避、超时清理、写回事务恢复和外部改动保护。不会调用模型或访问网络。

官方接口依据：[Claude Code 程序化运行](https://code.claude.com/docs/en/headless)、[CLI 参数](https://code.claude.com/docs/en/cli-reference)、[钩子](https://code.claude.com/docs/en/hooks)、[Desktop 并行会话](https://code.claude.com/docs/en/desktop)、[Magpie 接入与启动器](https://usemagpie.ai/docs/zh/start)。
