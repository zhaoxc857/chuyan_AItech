# apps/desktop · 桌面端 UI

AI 职业情境模拟与能力诊断平台的**桌面端前端**：Next.js 16（App Router）+ React 19 +
TypeScript 5.7 + Tailwind CSS 4，**纯静态导出**，由本地后端以同源方式挂载
（`PLATFORM_UI_DIR`），Tauri 2 窗口加载 `http://127.0.0.1:<port>/`。

设计基准：[design.md](../../design.md)（「墨与纸 Ink & Paper」）。上位推导文档
`.local/design-foundation.md` 为本地工作区材料，不入版本库。

## 版本

| 依赖 | 版本 |
| --- | --- |
| next | 16.4.6 |
| react / react-dom | 19.3.1 |
| typescript | 5.7.3 |
| tailwindcss / @tailwindcss/postcss | 4.3.5 |
| eslint / eslint-config-next | 10.15.0 / 16.4.6 |
| echarts | 6.1.0（预留，图表尚未接入） |
| Node | ≥ 20.11（开发机实测 26.7.0） |

## 命令

```bash
pnpm install          # 安装依赖（生成 pnpm-lock.yaml）
pnpm dev              # 浏览器内开发（next dev）
pnpm lint             # ESLint（eslint-config-next 16 + TS 推荐集）
pnpm typecheck        # tsc --noEmit
pnpm test:ui          # 离线历史导航、导出、练习恢复与轮询生命周期回归（Node test）
pnpm test:browser:practice # 重新构建 + 真实 Chrome 评分版本冲突恢复（4 个场景，需本机 Chrome）
pnpm test:browser:history # 重新构建 + 真实 Chrome 历史 JSON 导出（4 个场景，需本机 Chrome）
pnpm test:browser:evidence # 重新构建 + 真实 Chrome 报告证据定位、身份/旧格式护栏与恢复（9 个场景，需本机 Chrome）
pnpm test:browser:byok # 重新构建 + 真实 Chrome BYOK 显式恢复、基址/身份与在途保存/删除隔离（35 个场景、4 组，需本机 Chrome）
pnpm check:contrast   # WCAG 对比度自检（130 对 + 深色声明一致性）
pnpm build            # next build --webpack → out/（纯静态导出）
pnpm verify           # lint + typecheck + test:ui + check:contrast + build

# Tauri 2 桌面外壳（src-tauri/）
pnpm desktop:dev          # 开发态：只加载 Next dev server，不起本地后端（跨进程调试 UI 最快）
pnpm desktop:dev:fullstack # 开发态：起完整本地后端 + 主窗口加载同源地址
pnpm desktop:build        # 构建安装包（msi + nsis）
```

生产构建显式使用 Webpack：独立源码副本可能通过目录链接复用依赖，依赖的真实路径位于
副本仓库根之外；此时默认 Turbopack 构建会因根边界无法解析 `next/package.json`。
不为此扩大 `turbopack.root` 或改写共享依赖。`pnpm build`、`pnpm verify` 和 Tauri 的
`beforeBuildCommand` 统一走 `next build --webpack`；开发命令 `pnpm dev` 保持不变。
此选择不改变 `output: 'export'`、静态页面、同源 API 或 BYOK 边界。
构建通过只说明源码能够静态导出，不替代浏览器流程、原生保存或安装包验收。

> **`pnpm lint` 的忽略范围**（eslint.config.js）：`node_modules` / `.next` / `out` /
> `src-tauri/target` / `src-tauri/gen` 一律不 lint——它们都是构建产物。其中
> `src-tauri/target` 是 Rust 侧构建目录，里面的 Tauri codegen 资产是生成物（体量巨大、
> 数千条规则命中），不属于本工程源码；没有这条忽略，任何一次 `tauri build` 之后
> `pnpm lint` 都会变红。后续若再出现生成物目录，按同一原则加入 ignores。

## 结构

```text
apps/desktop/
├── next.config.ts          output:'export' / images.unoptimized / trailingSlash
├── postcss.config.mjs      @tailwindcss/postcss
├── eslint.config.js        flat config
├── tsconfig.json           strict，@/* → src/*
├── src-tauri/              Tauri 2 外壳（Cargo.toml / build.rs / src/main.rs /
│                           capabilities/ / tauri.conf.json / icons/）
├── scripts/
│   └── check-contrast.mjs  对比度自检（改色回归门禁）
└── src/
    ├── app/                App Router 页面（全部静态）
    │   ├── layout.tsx      根布局 + 主题引导脚本（防闪白）
    │   ├── page.tsx        根路径直接渲染欢迎页
    │   ├── welcome/ register/ login/ guest/
    │   ├── catalog/ history/ progress/ account/
    │   ├── scenario/ practice/ report/    ← 动态页，一律用查询参数
    │   └── not-found.tsx
    ├── components/
    │   ├── ui/             Button Card Field(Input/Textarea/Select) Choice
    │   │                   Badge Notice Table Stepper Dialog Skeleton
    │   │                   EmptyState ErrorAlert LoadingBlock StatusBanner
    │   │                   SkipLink Spinner icons LinkButton
    │   ├── shell/          AppShell AppRail PageHeader AppFooter LiveRegion
    │   └── domain/         AnswerComposer AnswerWithHighlight CriterionCard
    │                       DimensionTable Evidence(EvidenceMark/Quote)
    │                       ChartContainer LevelDots
    │                       charts/(useEcharts ChartCanvas DimensionRadar TrendChart)
    ├── lib/
    │   ├── settings.ts       统一设置存储（唯一 localStorage 键）+ 桌面模式解析
    │   ├── desktop.ts        Tauri 壳探测（纯函数）
    │   ├── runtime-info.ts   本地服务信息（window.__CAREER_SIM_RUNTIME__）
    │   ├── announcer.ts      aria-live 播报总线
    │   ├── answer-counter.ts 码点计数器等级与文案
    │   ├── cn.ts             className 合并
    │   └── mock/             浏览器内模拟 API（db / handlers / index 三层）
    ├── api/client.ts         fetch 客户端（CSRF / 幂等 / If-Match / 错误体）
    ├── types/api.ts          OpenAPI 生成类型（pnpm gen:types）
    ├── types/models.ts       业务模型别名
    ├── constants.ts          契约常量（1500 码点、轮询节奏、告知版本）
    ├── stores/auth.ts        认证单例 + useAuth hook
    ├── hooks/                usePolling（退避轮询）/ useAsyncResource（三态）
    ├── utils/                errors / text（码点）/ time / uuid
    └── styles/globals.css    设计令牌 + Tailwind 主题层
```

> **没有本地样例数据目录。** mock 模式下目录 / 详情 / 报告 / 历史 / 进度全部来自
> `src/lib/mock/`，而 mock 又直读 `contracts/fixtures/`（单一事实来源，不复制内容）。
> 页面只依赖 `api` 对象，不依赖任何占位数据。

## Tauri 2 桌面外壳（`src-tauri/`）

### 架构

```text
career-sim-desktop.exe（Tauri 壳，windowed，无控制台窗口）
  │  启动时创建「正在启动本地服务…」加载窗口（含取消）
  ├─ 隐藏启动 career-sim.exe supervisor（CREATE_NO_WINDOW，stdin 管道）
  │    ├─ 内嵌 PostgreSQL 16.4（initdb 首启 → postgres，仅监听 127.0.0.1）
  │    ├─ alembic upgrade head + C01 seed（幂等，每次启动都跑）
  │    ├─ FastAPI api（同源端口同时服务静态 UI 与 /api/v1）
  │    └─ Worker（租约队列）
  ├─ 轮询 <数据目录>/runtime.json 与 http://127.0.0.1:<port>/healthz
  ├─ 就绪 → 创建主窗口加载 http://127.0.0.1:<port>/，注入 window.__CAREER_SIM_RUNTIME__
  └─ 关窗 → stdin 写 "shutdown" → 等退出 → 超时则 taskkill /T /F 进程树
```

**同源是关键**：UI 与 `/api/v1` 由同一个本地端口提供服务，因此 cookie 会话、CSRF
同源校验、`Origin` 校验全部原生成立——**不需要** Tauri 的 http scope，也不需要 CORS 放行。
前端因此一律用同源相对基址 `/api/v1`（`src/lib/settings.ts`），不硬编码端口。

**端口不硬编码**：supervisor 分别从 48080 / 55432 起尝试 50 个本机端口。若整段不可用，会在同一个 127.0.0.1 地址上申请系统分配的动态端口。最终端口写进
`runtime.json`（`{port, pgPort, firstRun, version, logPath}`）。外壳读到才创建主窗口，
前端只依赖同源相对路径。

**资源收编**（`tauri.conf.json → bundle.resources`）：

| 来源（相对 `src-tauri/`） | 安装后位置（相对安装目录） |
| --- | --- |
| `../../../services/platform/packaging/dist/career-sim` | `career-sim/`（exe + `_internal/` + `postgres/`） |
| `../out`（Next.js 静态导出） | `career-sim/ui/`（后端以 `PLATFORM_UI_DIR` 同源挂载） |

> `build.frontendDist` 仍指向 `../out`：Tauri 要求该路径存在并通过构建校验，但运行时
> **不使用**它——主窗口始终加载本地后端的同源地址。评估后保留原样：内嵌副本仅约
> 1.4 MiB（90 个文件），改成占位目录只能省下压缩后的几百 KB，却会多出一份需要同步的
> 「假前端」，不值得。

### 三种运行模式

| 模式 | 命令 | 行为 |
| --- | --- | --- |
| 全栈开发 | `pnpm desktop:dev:fullstack` | `beforeDevCommand` 起 Next dev server（:3000，仅用于 CLI 等待就绪），外壳起 supervisor，主窗口加载 `http://127.0.0.1:<port>/`（此时 UI 来自 `career-sim/ui/`，即 `out/` 静态导出） |
| 纯 UI 开发 | `pnpm desktop:dev` | 设 `CAREER_SIM_DEV_URL=http://127.0.0.1:3000`，**跳过 supervisor**，主窗口直接加载 Next dev server（HMR 最快；数据走浏览器 mock） |
| 生产 | 安装后从开始菜单启动 | supervisor 托管内嵌 PostgreSQL + API + Worker，全程无控制台窗口 |

### 数据目录与清理

| 项 | 位置 |
| --- | --- |
| 安装目录（NSIS 默认） | `%LOCALAPPDATA%\CareerSim\`（自定义模板固定为 ASCII；安装器里可改） |
| 安装目录（MSI 默认） | `%LOCALAPPDATA%\AI 职业情境模拟与能力诊断平台\`（中文名；靠 ASCII 兜底正常工作） |
| 数据目录 | `%LOCALAPPDATA%\com.career-sim.desktop\`（可用 `CAREER_SIM_DATA_DIR` 覆盖） |
| PostgreSQL 数据 | `<数据目录>\pgdata\` |
| ASCII junction（仅非 ASCII 安装路径时） | `<数据目录>\pgsql\` → PG 根目录 |
| 日志 | `<数据目录>\logs\`（`supervisor.log` / `postgres.log` / `api.log` / `worker.log` / `initdb.log`） |
| 运行时信息 | `<数据目录>\runtime.json` |

清理：卸载安装包**不会**删除数据目录（避免误删用户练习数据）。需要彻底重置时，先退出
应用，再手动删除 `%LOCALAPPDATA%\com.career-sim.desktop\`；下次启动会重新 initdb +
迁移 + seed（首次启动约 10 秒，之后 2–3 秒）。

> PostgreSQL 在 Windows 上**无法在非 ASCII 路径下初始化**（initdb 的编码 bug），
> supervisor 的 `_require_ascii_path()` 会提前挡下并给出明确原因。本工程对此做了**两层**
> 保证（t18）：
> 1. **默认安装目录即 ASCII**：自定义 NSIS 模板（`src-tauri/nsis/installer.nsi`）把默认
>    INSTDIR 固定为 `%LOCALAPPDATA%\CareerSim`（原实现取中文 productName，默认安装必失败）。
>    显示名（窗口标题 / 开始菜单快捷方式 / 卸载登记）仍用中文 productName，不受影响。
> 2. **ASCII 路径兜底**：`src/main.rs::resolve_ascii_pg_bin()` 在 pg_bin 路径含非 ASCII 时，
>    依次尝试 8.3 短路径、在数据目录下建 ASCII junction
>    （`<数据目录>/pgsql` → PG **根目录**，返回 `<数据目录>/pgsql/bin`）。
>    junction 不需要管理员权限（区别于 symlink），也不复制 120 MiB 二进制。
>    **注意** junction 必须指向 PG 根目录而非 `bin/`：initdb 用自身 exe 路径推导
>    `<bin>/../share`，只包住 `bin/` 会让 `..` 在 junction 之外结算而找不到 share。
>    这层兜底覆盖 MSI（默认目录同为中文名）与任意自定义安装路径。

从 v0.6.7 起，显式配置中文数据目录时，桌面壳会优先使用同一个目录的 ASCII 短路径，也可以在当前用户可用的 ASCII 本机应用目录下建立目录链接。每次启动都会核对实际目标，保留冲突路径和原数据库。无法安全取得别名时，显示路径诊断。直接运行后端需要提供有效的 ASCII 路径。

### 已知限制（如实记录）

- **模型来源**取决于当前账号设置。普通练习可启用 ChatGPT 订阅或配置 DeepSeek API。单独核对角色回复与报告中的评审来源，离线演示不能作为外部模型或研究验收结果。
- **依赖 WebView2 运行时**：Windows 11 与近期 Windows 10 已预装；未安装的应用会在
  首次启动时由系统提示安装（在线安装程序由微软分发）。
- **安装包体积较大**：随附 PostgreSQL 16.4 二进制（约 120 MiB）+ 冻结后端
  （约 70 MiB），未压缩资源树约 190 MiB；压缩后 msi 76.3 MiB / nsis 51.5 MiB
  （nsis 用 LZMA 固体压缩，对 PG 二进制压得更好）。这是「单机可跑、不依赖用户自装
  数据库」的代价。
- **未做代码签名与自动更新**：Windows 首启可能被 SmartScreen 拦截（需手动「仍要运行」）。
- **无 TLS**：本地服务只监听 `127.0.0.1`，明文 HTTP 仅限本机回环；远程试点所需的
  TLS 终止由运维层在反向代理侧补齐（见 docs/architecture.md ADR-02）。
- **卸载不删数据**：见上一节。
- **NSIS 安装器界面为简体中文**（t18 修复，原为英文）：Tauri 的语言名 `ChineseSimplified`
  映射不到 NSIS Contrib 的实际语言文件名（`SimpChinese.nlf`），导致构建直接失败；改用 NSIS
  自己的语言名 `SimpChinese`（+ `English`）后，NSIS 内置文案与 Tauri 自定义文案
  （`SimpChinese.nsh`，含「删除应用程序数据」「正在安装 WebView2…」等）均为中文。
  两个安装器现在都是中文界面（MSI 走 `wix.language = zh-CN`）。

### 构建产物与验证（t10，2026-11-23）

| 文件 | 大小 |
| --- | --- |
| `src-tauri/target/release/bundle/msi/AI 职业情境模拟与能力诊断平台_0.1.0_x64_zh-CN.msi` | 76.30 MiB |
| `src-tauri/target/release/bundle/nsis/AI 职业情境模拟与能力诊断平台_0.1.0_x64-setup.exe` | 51.50 MiB |

安装后布局（msi 与 nsis 一致，均已在生成的安装脚本里逐项断言）：

```text
<安装目录>/
├── career-sim-desktop.exe            # Tauri 壳
└── career-sim/
    ├── career-sim.exe                # PyInstaller 冻结后端（supervisor/api/worker）
    ├── _internal/                    # 依赖树 + alembic.ini / migrations / contracts
    ├── postgres/bin|share|lib        # PostgreSQL 16.4
    └── ui/                           # Next.js 静态导出（后端 PLATFORM_UI_DIR 同源挂载）
```

数据目录默认 `%LOCALAPPDATA%\com.career-sim.desktop\`（见上一节「数据目录与清理」）。

**工具链版本**：@tauri-apps/cli 2.12.6 / tauri crate 2.12.7 / rustc + cargo 1.97.1 /
WiX 3.14.1（msi）/ NSIS 3.13（nsis）/ Node 26.7.0 + pnpm 11.16.0 /
后端冻结 pyinstaller 6.22.3 + Python 3.12.10 + PostgreSQL 16.4（t13）。

**已完成的验证**：

| 项 | 结果 |
| --- | --- |
| `cargo check` | ✅ 退出码 0 |
| `pnpm desktop:build`（msi + nsis） | ✅ 两个安装包均产出，资源布局逐项断言齐全 |
| dev 模式（`CAREER_SIM_DEV_URL`） | ✅ 主窗口直接加载该 URL，**不产生任何 career-sim / postgres 进程**，不创建数据目录；关窗即退出 |
| 全栈模式（按安装后布局模拟） | ✅ 7 秒内 `runtime.json` 就绪；`/healthz` 200、`/` 200（标题「雏雁计划 · AI 职业情境模拟与能力诊断平台」）、`/api/v1/scenarios` 200；进程树 supervisor + api + worker + postgres 齐全 |
| 优雅停机 | ✅ 主窗口关闭 → stdin `shutdown` → worker → api → `pg_ctl -m fast` → supervisor 退出码 0，**无残留进程** |
| 启动失败可诊断 | ✅ supervisor 提前退出时加载窗口切换为错误态并给出日志目录（实测路径） |

**安装后实测**（final-integration / t12、默认安装路径修复 / t18）已完成，见下表；双击安装包
走查与真机（非本沙箱）验证仍建议在交付前补一次。

| 项 | 结果 |
| --- | --- |
| `cargo check` | ✅ 退出码 0 |
| `pnpm desktop:build`（msi + nsis） | ✅ 两个安装包均产出，资源布局逐项断言齐全 |
| dev 模式（`CAREER_SIM_DEV_URL`） | ✅ 主窗口直接加载该 URL，**不产生任何 career-sim / postgres 进程**，不创建数据目录；关窗即退出 |
| 全栈模式（按安装后布局模拟） | ✅ 7 秒内 `runtime.json` 就绪；`/healthz` 200、`/` 200（标题「雏雁计划 · AI 职业情境模拟与能力诊断平台」）、`/api/v1/scenarios` 200；进程树 supervisor + api + worker + postgres 齐全 |
| 优雅停机 | ✅ 主窗口关闭 → stdin `shutdown` → worker → api → `pg_ctl -m fast` → supervisor 退出码 0，**无残留进程** |
| 启动失败可诊断 | ✅ supervisor 提前退出时加载窗口切换为错误态并给出日志目录（实测路径） |
| **NSIS 按默认路径静默安装 → 首启**（t18） | ✅ 安装目录 `%LOCALAPPDATA%\CareerSim`（ASCII）；initdb → migrate → seed → api 就绪；`/healthz` 200；**无控制台窗口**（EnumWindows 仅 Tauri 主窗口） |
| **安装到含中文路径 → 首启**（t18，ASCII 兜底） | ✅ 安装到 `C:\chuyan\中文路径测试\CareerSim` 后首启成功：自动建 `<数据目录>/pgsql` junction，initdb / postgres 经 junction 运行 |
| QA 浏览器回归（t18，对**新安装的应用**实跑） | ✅ `browser_e2e.mjs` **44/44**；`browser_keyboard_a11y.mjs` **39/39** |

**三个踩过的坑（改这段代码前必读）**：

1. **`BaseDirectory::Resource` 解析出的路径带 `\\?\` 扩展长度前缀**（Tauri 的
   `current_exe()` 会 canonicalize）。PostgreSQL 的 initdb / pg_ctl 无法处理该前缀——
   它按自己的 exe 路径推导同级 `postgres.exe` 时会把 `\\?\C:\` 变成 `//?/C:/`，报
   「program "postgres" is needed by initdb but was not found in the same directory」。
   `strip_verbatim_prefix()` 就是为这个存在的，**不要去掉**。
2. **`bundle.resources` 的键必须是目录、不能带 glob**。带 `*` 的 glob 会把所有匹配文件
   **平铺**到目标目录（tauri-utils 的 `ResourcePathsIter` 对 glob 只保留文件名），
   `_internal/`、`postgres/bin/` 的层级会全部丢失。
3. **ASCII junction 必须指向 PG 根目录，不能只包住 `bin/`**：initdb 用自身 exe 路径推导
   `<bin>/../share/postgresql`，只 junction `bin/` 会让 `..` 在 junction 之外结算，
   报 `initdb: error: file "/share/postgres.bki" does not exist`。


## 路由形态

| 页面 | 路径 | 说明 |
| --- | --- | --- |
| 欢迎 | `/welcome`（`/` 同内容） | 入口 |
| 注册 / 登录 / 访客 | `/register` `/login` `/guest` | 窄栏 640px |
| 任务库 | `/catalog` | `auto-fill minmax(300px,1fr)` 防半张卡 |
| 历史 | `/history` | 表格 |
| 成长曲线 | `/progress` | 宽栏 1280px |
| 账号与模式 | `/account` | 主题 / 数据模式 / 授权 / 删除 |
| 情境详情 | `/scenario?id=<id>` | 查询参数 |
| 作答练习 | `/practice?session=<id>` | 作答区 760px 居中 |
| 诊断报告 | `/report?session=<id>` | 结论 → 证据 → 行动 |
| 404 | 任意未匹配路径 | `not-found.tsx` |

**动态页一律用查询参数**：`output:'export'` 下动态路径段无法静态生成、硬刷新会 404；
查询参数路由在静态托管与刷新下都稳定。qa 选择器的路径断言适配由 final-integration
收尾并记录差异。

### 历史会话恢复入口

历史页的 `HistorySessionNavigation` 以列表返回的会话状态为准，不只根据 `hasReport` 判断：

| 会话状态 | 入口 |
| --- | --- |
| `OPEN` | 继续练习 → 既有会话的 `/practice?session=<id>` |
| `SUBMITTED` | 查看评分进度 → 练习页继续查询服务端状态 |
| `SCORE_FAILED` | 查看评分失败 → 练习页按 `allowedActions` 提供手动重试 |
| `REPORT_READY` 且 `hasReport=true` | 看报告 → `/report?session=<id>` |
| `REPORT_READY` 且 `hasReport=false` | 查看评分状态 → 先在练习页重新查询详情 |
| `ABANDONED` / `DELETING` | 只显示终态文字，不提供继续或报告链接 |

入口不会创建会话、提交或自动重试评分；删除确认与已加载历史 JSON 导出仍独立保留。
链接的读屏名称包含任务标题，会话 ID 经过查询参数编码。未知状态不猜测可操作入口。

`pnpm test:ui` 显式运行历史导航、JSON 下载模块、页面导出回调、练习恢复和轮询生命周期
五组持久测试，不依赖 shell 展开通配符。使用已有 TypeScript 依赖在内存转译实际 TS/TSX；历史导航组件交给真实 React
静态渲染。不安装新依赖、不写编译文件、不启动服务、不调用数据库或供应商。
历史导航回归覆盖六种状态与 `hasReport` 两种取值的 12 种组合、查询参数编码、未知状态
安全退路、无业务动作护栏和历史页组件接入，共 16 项。
源码接入与无动作护栏使用 AST/文本断言，不是页面交互测试。

### JSON 导出与离线异常恢复回归

报告与历史共用 `src/lib/download.ts`。壳内等待 `save_json_file` 返回明确的布尔回执：
只有 `true` 报告保存成功，`false` 表示用户取消；非布尔回执明确报错，不按真假猜测结果。
接口缺失或写入异常不回退为浏览器下载，也不自动重试；用户可主动再次导出。
浏览器只提示“下载已开始”，不把触发下载当作文件已经保存。

`download.test.mjs` 加载真实下载模块，覆盖 21 项：等待成功回执、取消与主动重试、
Error/字符串/同步异常、桥接缺失、八种异常回执、序列化失败，以及浏览器 JSON Blob 内容、
下载节点清理和延后 URL 释放。测试使用合成内容、桥接/DOM/定时器替身和真实 Blob；
不写用户文件，也不打开系统对话框。

`export-pages.test.mjs` 新增 20 项页面回调回归，加载真实报告/历史页面、API 客户端、下载
模块、Button、ErrorAlert 和错误指引。覆盖 API/保存等待期间的忙碌属性和重复点击阻挡、
取消不报成功、Error/原生字符串/无效回执失败后的状态释放、主动重试清除旧提示、
再次导出移除旧成功提示，以及 API 业务错误/网络异常不触发保存。报告内容与文件日期来自
专用导出响应；历史只导出已加载记录的白名单字段，保留零分/空值和 `hasMore`，不追加分页
或触发创建、提交、重试评分、删除等业务请求。空历史和缺少会话参数也有护栏。
上述三组合计 57 项。

### 练习页评分重试与查询恢复

`SCORE_FAILED` 是会话轮询终态；重试评分只由用户主动触发，并服从服务端 `allowedActions`。
如果重试返回 `STALE_REVISION`，页面通过 `sessionPolling.pollNow()` 恢复只读会话查询，
不自动重发评分 POST。新详情到达后以最新状态、revision 和权限为准；网络错误、限流、
重试冷却或评分服务不可用均不自动重试评分。

`practice-recovery.test.mjs` 的 16 项回归加载真实练习页面、API 客户端、Button、ErrorAlert
和错误指引。覆盖失败态无写操作、用户重试携带编码会话 ID/If-Match/CSRF/幂等头、等待期间
忙碌属性及重算页面后的再次点击阻挡、成功回执重启会话查询与报告入口/单次播报、四类异常
释放忙碌态及显式再试、版本冲突触发只读刷新且下次重试使用最新 revision、服务端转为
`SUBMITTED`/`REPORT_READY` 或收回权限后的安全退路，以及首次查询/已有会话查询暂停后的
手动恢复、终态停止条件和缺少会话参数护栏。四组合计 73 项，均纳入 `pnpm verify`。

页面测试复用 `load-source.mjs` 的精确导入替身和 `page-driver.mjs` 的确定性 hook 替身：
手动重算真实 JSX，保留 state/ref，`useCallback` 按依赖以 `Object.is` 比较并保留引用；
导出页资源预加载，API 传输、原生桥接、导航、播报及无关 shell/图表/对话框组件使用合成替身。
导出回归仅允许目标报告导出 GET；练习恢复回归仅允许目标会话 GET、CSRF GET 与评分重试
POST，真实 fetch 均被禁止。练习页的两个轮询控制器是记录调用的替身：测试手工投递回调，
或显式执行页面提供的会话查询函数，不执行真实 `usePolling` 的 effect、定时器、退避、
可见性监听或在途请求生命周期，因此不证明真实轮询已自动运行。

驱动器不是 React renderer 或 DOM 挂载，不执行 React effect/调度、资源加载生命周期、
焦点或布局；合成响应只提供回调需要的字段，不替代完整 DTO 契约校验。这里验证的是调用方
回调与组件属性，不是浏览器交互验收。这些离线检查不能替代浏览器点击、完整训练与下载、
Tauri 原生保存/取消/覆盖/不可写路径或安装包验收，也不代表真实模型训练或评分接入。

### 轮询源码生命周期离线回归

`polling-lifecycle.test.mjs` 的 22 项回归直接加载生产 `usePolling.ts` 与 `ApiError`，
不替换轮询控制器或手工投递业务结果。测试通过可控时钟执行源码设置的计时器回调，查询由
合成 Promise 提供，可见性使用 Node `EventTarget`；真实 fetch、凭据、持久化及 mock 传输
均禁止访问。与上述四组共 95 项，显式纳入 `pnpm test:ui` 和 `pnpm verify`。

覆盖评分失败终态停止后 `pollNow()` 恢复至报告就绪、停止/恢复同批提交、连续错误上限与
恢复后的错误计数重置、成功清零连续错误、1.5 倍取整/封顶退避和生产默认值、真实
`ApiError` 的 `Retry-After`（可超过普通上限、正值至少 250ms、非正值回到普通退避），以及
非 API 异常的安全退路。多次刷新只保留一个计时器；同一循环的请求未结束时只登记一次刷新，
终态不执行多余刷新。手动停止/卸载清理计时器与监听；重启后旧请求无论成功或失败均不投递
回调，也不清除新控制器。隐藏时不查询，重新可见立即刷新，在途恢复不并行；普通 options
更新使用最新回调但保留既有计时器和控制器函数引用。

专用 `hook-driver.mjs` 保留 state/ref、排队 state/reducer 更新，显式提交并按依赖执行生产
hook 的 effect/cleanup，与不执行 effect 的页面驱动器分开。它不是 React renderer，
可控时钟也不是真实浏览器计时器；因此这里验证的是源码回调与资源生命周期，不是 React
并发调度、StrictMode、浏览器节流、页面 effect 装配或完整自动轮询流程。测试只保证同一
循环不并行查询；重启不取消已发送的旧请求，而是忽略旧结果。真实 React/浏览器生命周期、
完整训练与下载、Tauri 原生及安装包验收仍须单独执行，不继承这些离线测试的通过结论。

### API 客户端 CSRF 缓存代次离线回归

`client-csrf-lifecycle.test.mjs` 直接加载生产 `api/client.ts`，新增 20 项确定性离线回归，
显式纳入 `test:ui`；与原有五组 95 项合计 **115 项**，由 `pnpm verify` 执行。
生产客户端在发送请求时保留 CSRF 缓存代次，每次原有 `resetCsrf()` 都推进代次；解析错误体
后，仅当前代的 `UNAUTHENTICATED` / `CSRF_TOKEN_INVALID` 可使缓存失效。旧错误仍按原
`ApiError` 抛出，不自动重试、不吞掉错误，也不改变同源回环 BYOK 限制、认证流程或请求契约。

两种传输各 10 项：

- A 的 GET/401、PUT/401、PUT/403、DELETE/401、DELETE/403 保持在途；调用真实客户端退出和
  登录后，B 第一次主动写入建立自己的 CSRF，再释放 A 错误，最后 B 第二次主动写入必须复用
  B 缓存，不额外 GET CSRF。live 分支使用真实 BYOK GET/PUT/DELETE 客户端方法；mock 分支
  使用普通身份读取、同意更新及会话删除方法，不绕过 BYOK 禁止 mock 的安全边界。
- 当前代 401 和 403 仍使缓存失效，下次显式写入重新初始化；另覆盖两类错误的响应头已到达、
  错误体解析跨过身份切换才完成的异步边界，以及 503 不失效缓存。

测试使用排他请求队列核对账号 A、匿名、账号 B 的精确顺序、独立的合成 CSRF token/头名、
幂等键不复用、删除的带引号 `If-Match`、请求正文和无查询参数；live 的 `fetch` 与 mock
传输均为进程内合成替身，禁止真实后端、供应商及额外请求。各测试结束恢复全局替身。
无自动请求仅检查受控 Promise 完成后的下一个事件循环，不等同于浏览器 650ms 观察，也不
保证任意未来时刻。此套件不挂载 React、不驱动 DOM，不验证真实 Cookie、服务端权限或凭据。

既有 Chrome BYOK 四组 **7/16/6/6**、35 个业务场景及其 90 秒超时/650ms 观察完全不变；
其中 B 仍只允许一次配置 GET，不能将本离线测试算作 B 后续主动写入的浏览器交互验收。
本小步只约束旧错误对当前 CSRF 缓存的影响，不声称覆盖 CSRF 初始化请求本身跨身份切换、
同页身份刷新、跨标签页同步或取消服务端旧写入；原生保存、安装升级及研究验收仍须独立进行。

**本次独立副本实测（与下文历史记录分开）**：先修正测试对待发出异步写请求的等待，再在未改
客户端时运行 20 项，6 项通过、14 项因 B 后续写入出现非预期 CSRF GET 而失败。确认的是缓存
受旧错误干扰和额外初始化，不是权限失效、凭据泄漏或真实服务端故障。增加请求代次防护后，
定稿代码的专用回归 **20/20** 通过；随后实际运行 `pnpm --dir apps/desktop verify`，lint、
类型检查、**115/115** 离线测试、**130/130** 主题对比度及 **14/14** 静态页面生成全部通过。
再独立运行 `pnpm --dir apps/desktop test:browser:byok`，前置生产构建成功，既有四组
**7/16/6/6** 共 35 个业务场景及四个父测试全部通过，Node test **39/39**，无失败、取消或
跳过。四个父测试约 **19.01 / 74.16 / 25.45 / 31.15 秒**，Node test 总耗时约 **152.48 秒**
（不含前置构建，不作为性能改善证据）；各组清理钩子通过，未修改套件、公共浏览器驱动、
90 秒超时或 650ms 观察。验证后只补充本文实测说明，未再改生产或测试代码。

本次仅修改客户端、本独立测试、`test:ui` 文件列表及本文；未启动真实后端/数据库、额外
agent 或长期服务，未访问真实供应商、用户数据或 Windows 凭据，未提交、推送或发布。
其他 Chrome 套件、Rust、Tauri 原生保存/异常退出、安装升级及干净机器未复跑；B 已缓存 CSRF
后的主动保存仍待独立 Chrome 场景，不继承既有只读 B 矩阵的通过结论。整个泳道保持 `continue`。

### 真实 Chrome 的练习页恢复组合回归

`pnpm --dir apps/desktop test:browser:practice` 先从当前源码重新静态构建，再运行
`scripts/tests/browser-practice-recovery.test.mjs`。需要本机 Chrome，默认使用 Windows 的
`C:/Program Files/Google/Chrome/Application/chrome.exe`；可通过 `QA_CHROME` 指定可执行文件。
缺失浏览器或构建时明确失败，不跳过、不复用历史通过记录。该命令独立于 `verify`，避免给
无需浏览器的离线门禁增加机器依赖；`verify` 包含原有 95 项及新增 20 项 CSRF 回归，共 115 项离线测试。

测试在随机回环端口短时服务本次 `out/`，通过仅属于本次浏览器子进程的 CDP 管道控制页面，
不占调试端口、不连接已有浏览器。加载完整生产练习页面、认证守卫、真实 React、API 客户端
和生产 `usePolling`，不替换 hook、调度器、计时器或页面回调；只在请求边界合成认证、CSRF、
会话详情和评分重试响应。会话来自仓库合成契约 fixture，非报告终态不携带原 fixture 的
报告与质量结论。非预期 API、业务写操作或页面外部请求使测试失败；不启动后端或数据库，
不调用真实供应商，不读取用户凭据。

四个独立场景均从 `SCORE_FAILED` 开始，先确认不会自动重试、终态停止查询，再由 DOM 点击
发送首个评分重试并返回 412 `STALE_REVISION`，观察真实 effect 自动恢复 GET：

1. 最新详情仍为失败态且允许重试：不自动 POST；下一次明确点击携带新 revision 的
   `If-Match`，随后实际定时轮询经过 `SUBMITTED` 到 `REPORT_READY`，展示同一会话的报告链接。
2. 最新详情已为 `REPORT_READY`：展示报告入口，移除重试按钮，不重发评分。
3. 最新详情已为 `SUBMITTED`：继续自动只读查询至报告就绪，不重发评分。
4. 最新详情收回 `retry_score`：真实按钮禁用，点击不产生评分请求。

同时核对忙碌态/重复点击阻挡、CSRF 与幂等头、两次主动重试使用不同幂等键，以及重试不发送
新的作答。终态停止观察窗口为 5500ms，超过生产正常退避上限 5000ms；这是有界的浏览器
行为验收，不是对任意未来时刻的证明。整组设有 120 秒超时；成功和失败均进入清理钩子，
结束本次 Chrome 与短时静态服务、删除 `apps/desktop/.next/practice-browser-*` 下的隔离
profile/临时文件。仅在必要时终止本次创建的浏览器进程树，不操作已有用户浏览器。

**2026-11-26 本次实测**：重新构建后的四个场景全部通过；Node test 报告 5/5（含一个父测试），
不将其算作五个业务场景。调试中修正的是测试的文档加载等待、只读 HEAD 预取兼容和静态导出
链接断言；本步未修改业务源码，也不宣称修复了生产缺陷。本次证据仅覆盖上述 Chrome + 合成
API 的恢复组合，不替代完整训练/报告/下载链路、真实 API/Worker/PostgreSQL、真实模型、
开发模式 StrictMode、Tauri 系统保存成功/取消/覆盖/不可写路径或当前安装包/干净机器验收。
历史记录保持为历史记录，不继承为本次通过证据。

### 真实 Chrome 的报告导出组合回归

`pnpm --dir apps/desktop test:browser:report` 从当前源码重新静态构建，再运行
`scripts/tests/browser-report-export.test.mjs`。与练习页浏览器回归共用 `browser-driver.mjs`
的独享 CDP 管道、随机回环静态服务、隔离 profile、外部请求拦截与退出清理；同样需要本机
Chrome（可用 `QA_CHROME` 指定），缺失时失败而非跳过，独立于不依赖 Chrome 的 `verify`。
练习页原有四个场景和 API 路由保持不变，共用驱动不改变生产业务源码。

测试加载完整生产报告页、认证守卫、真实 React、API 客户端、Button、ErrorAlert 和
`downloadJsonFile`，不替换 hook、导出回调、Blob、Object URL、DOM 或浏览器下载机制。
仅在请求边界提供仓库合成报告/会话 fixture 及按合成会话构造的证据原文、账号和专用导出
响应；只允许这些 GET，不调用 CSRF、BYOK、其他会话或任何业务写操作。四个场景覆盖：

1. 挂载不导出；明确鼠标点击才请求专用导出 API，响应延迟期间显示真实忙碌属性，并阻挡
   再次 DOM 点击。响应成功后检查实际下载文件，而不只检查浏览器事件。
2. `REPORT_NOT_EXPORTABLE` 返回可见业务指引，不写文件、不自动重试；明确点击「重试」后恢复。
3. `UNAUTHENTICATED` 显示重新登录/访客指引，不写文件；测试仅在合成 API 恢复授权后验证
   用户显式重试，不把它当作真实登录恢复验收。
4. 网络连接失败释放忙碌态、显示错误，不写文件、不自动重试；显式重试后恢复。

每个场景使用单独的 `apps/desktop/.next/report-browser-*/downloads-*` 目录；允许 Chrome
在此自动下载，不打开系统保存对话框。核对完整中文文件名、实际文件字节数、JSON 与专用
导出响应深度一致、中文/引号/换行/Unicode、证据与版本字段保留，以及服务端已排除的内部
字段不会被页面报告重新带入。合成导出响应的摘要和生成时间有意与页面报告不同，以检测
误用页面数据；文件名使用报告 `generatedAt`，而不是 `exportedAt` 或系统日期。该合成数据
只验证前端传输与下载保真，不证明真实后端脱敏、评分或版本一致性正确。

页面仍只显示「下载已开始，请按浏览器提示保存文件。」，不能因自动化取得落盘证据就把
浏览器产品提示改成「文件已保存」。等待/失败后无自动请求采用 650ms 有界观察，不声明
任意未来时刻的保证。整组超时 90 秒，成功或失败均结束本次浏览器/短时服务并删除 profile
与下载文件，不保留个人报告或研究数据。Node 计数含一个父测试，四个业务场景对应 5 个
测试节点。以上不是完整训练—评分—报告—历史链路、真实 API/Worker/PostgreSQL、真实模型、
开发模式 StrictMode、Tauri 原生保存/取消/覆盖/不可写路径或当前安装包/干净机器验收。

### 真实 Chrome 的历史 JSON 导出组合回归

`pnpm --dir apps/desktop test:browser:history` 从当前源码重新静态构建，再运行
`scripts/tests/browser-history-export.test.mjs`，不复用旧 `out/` 作为本次验收。复用
`browser-driver.mjs` 的独享 CDP 管道、随机回环短时静态服务、隔离 profile 和退出清理，
不连接已有浏览器。需要本机 Chrome（可通过 `QA_CHROME` 指定），缺失时失败而非跳过；
该入口独立于 `verify`，不增加离线门禁的浏览器依赖。

测试运行完整生产历史页、认证守卫、真实 React、资源 hook、API 客户端和下载模块，
不替换导出回调、计时器、Blob、Object URL、DOM 或浏览器下载机制。仅在 CDP Fetch
请求边界合成同源 `/api/v1/me` 与无查询参数的 `/api/v1/sessions` GET 响应；拒绝其他
API、外部请求、分页查询及任何业务写操作，不启动后端/数据库，不调用供应商或读取凭据。
合成列表含完整列表 DTO 字段及用于检测泄漏的额外内部哨兵字段，不代表真实业务记录。
四个业务场景（Node 计数含父测试，共 5 个测试节点）覆盖：

1. 有下一游标：挂载和列表等待期间不下载；明确鼠标点击后只导出四条已加载记录，
   `scope=loaded_records`、`hasMore=true`，不读取下一页或调用专用导出 API。
2. 下一游标为空：导出顺序与列表一致，`hasMore=false`，不额外读取会话。
3. 空列表：显示真实空态，下载按钮禁用，DOM 点击也不创建文件或产生下载成功提示。
4. 列表网络失败：显示加载错误、保持下载禁用，不下载或自动重试；明确点击「重试」后
   才再次读取列表，恢复后仍需明确点击下载，实际文件与恢复后的已加载记录一致。

逐个核对实际落盘的中文文件名、本次 UTC 导出时间戳、UTF-8 字节数、JSON 格式和完整内容，
而不只看下载事件或 DOM 提示。白名单仅含任务名、原始开始时间、状态、质量及分数；保留
零分 `0`、未舍入的小数 `42.75`、显式/缺省分数转 `null`、缺省质量转 `null`，以及中文、
引号、换行和 Unicode。不带会话 ID、revision、原始 cursor 或内部哨兵字段，也不从表格
显示的 `42.8` 重建导出分值。分页标记不是分页加载实现，更不代表已导出全部历史。

每个场景下载到 `apps/desktop/.next/history-browser-*/downloads-*` 独立目录，成功/失败均
清理本次 Chrome、短时服务、profile 和下载文件。页面仍只显示「下载已开始，请按浏览器
提示保存文件。」，不能因自动化取得落盘证据而改称系统保存成功。无自动请求/下载采用
650ms 有界观察，整组超时 90 秒，不声明任意未来时刻的保证；浏览器同步下载分支不覆盖
可控延迟的原生保存忙碌态。以上不替代真实 API/Worker/PostgreSQL、完整训练—评分—报告—
历史链路、真实模型、开发模式 StrictMode、Tauri 原生保存成功/取消/覆盖/不可写路径，
或当前安装包/异常退出恢复/干净机器验收，也不构成专家审核或研究证据。

**2026-11-26 本步实测**：重新构建后的上述四个场景全部通过，Node test 报告 5/5
（含一个父测试），没有跳过。仅新增本套件、匹配脚本入口和本文说明；生产页面、下载模块、
公共浏览器驱动、依赖及既有报告/练习浏览器套件均未修改，不宣称修复了未复现的生产缺陷。

### 真实 Chrome 的报告证据定位与原文恢复回归

`pnpm --dir apps/desktop test:browser:evidence` 从当前源码重新静态构建，再运行
`scripts/tests/browser-report-evidence.test.mjs`。复用未修改的 `browser-driver.mjs`，以独享
CDP 管道、随机回环短时静态服务和隔离 profile 加载完整生产报告页。需要本机 Chrome
（可用 `QA_CHROME` 指定）；缺失时失败，不跳过。该入口独立于 `verify`，不改变其离线边界。

测试运行真实 React、认证守卫、资源 hook、API 客户端、`CriterionCard`、
`AnswerWithHighlight` 和原生 `mark.evidence-mark`；不替换定位回调、DOM、焦点或滚动 API。
仅在 CDP Fetch 请求边界提供仓库 fixture 派生的合成报告、会话和作答，含有意构造的身份及
确认信息异常；只允许对应的同源只读 GET，拒绝导出、CSRF/BYOK、其他会话、外部请求和
任何业务写操作。不启动后端或数据库，不读取用户凭据，不调用真实供应商。九个业务场景覆盖：

1. 原文响应延迟时保留短引、显示加载态且不提供定位。返回后，同一指标的两条证据引用
   完整原文中重复的句段；句段前、短引前和短引内部均含 Unicode 非 BMP 字符，句段偏移与
   句段内短引偏移均非零。逐条核对高亮前后文本和完整原文，防止误用 UTF-16 下标或首次匹配。
   核对唯一 `aria-controls` 与 `tabIndex=-1`，通过真实鼠标点击、Tab 及 Enter/空格激活。
   合成长原文确保每次激活前目标在视口外，再验证对应 mark 获得焦点并进入视口，
   不把测试准备时滚动按钮当作产品定位，也不只检查按钮存在。
2. 短引码点不符或句段全局偏移不符时保留短引及准确错误原因，不生成错误定位入口；
   其他有效指标不受影响。
3. 旧回执缺少句段偏移且完整句段在原文中重复时，明确提示无法唯一定位，不猜测首次位置。
4. 两个旧格式正向场景：完整句段各自唯一、短引仍重复且不携带句段偏移时，分别仅保留
   `confirmed=true` 或仅保留 `confirmedAt`，均能按各自句段定位。期望码点位置由合成文本的
   构造顺序独立计算，不复用生产唯一匹配算法；逐条复验高亮全文、鼠标、Tab、Enter/空格、
   视口外目标的滚动及焦点，避免只检验按钮存在。
5. 三个身份拒绝场景：`role=role` 即使带完整确认信息、学生 `confirmed=false` 且无确认时间、
   学生两种确认信息均缺省。会话摘要仍保留已确认作答信息，确保以详细轮次原文为准；拒绝时
   保留报告、短引和准确原因，不生成高亮或定位按钮，其他有效证据仍可定位，不自动重取。
6. 引用轮次网络失败时保留报告结论与短引，显示原文恢复入口而不自动重试。明确点击
   「重试」后才重新读取会话及引用轮次，等待时不提供定位，成功后恢复上述定位交互；
   原文重试不重新读取报告，也不触发导出或写操作。

通过浏览器减少动态效果偏好使生产代码走即时滚动，不替换 `matchMedia` 或
`scrollIntoView`；本套件不验收默认平滑滚动动画。无自动请求检查使用 650ms 有界观察，
不声明任意未来时刻的保证。整组超时 90 秒，成功或失败均关闭本次 Chrome/短时服务、删除
`apps/desktop/.next/report-browser-*` 中的隔离 profile 与临时文件；浏览器下载保持禁用。
九个业务场景在 Node test 中计为 10 个测试节点（含父测试），不算作十个业务场景。

以上不替代真实 API/Worker/PostgreSQL、完整训练—评分—报告—历史业务链路、真实模型或
开发模式 StrictMode；不覆盖全部证据负例、剪贴板、完整无障碍审计、
Tauri 原生保存成功/取消/覆盖/不可写路径、当前安装包/异常退出恢复/干净机器，也不构成
评分语义、专家审核、研究审批或量表有效性证据。

**2026-11-26 先前记录**：初版四个业务场景记录为 Node test 5/5（含父测试），当时新增
本套件、独立脚本入口与文档。该历史状态不当作本次增量验收结论。

**2026-11-26 本次增量实测**：补充上述两个旧格式正向、三个身份拒绝场景后，重新构建并运行
本套件，九个业务场景全部通过，Node test 报告 10/10（含父测试），无失败或跳过。本次仅修改
证据浏览器套件与本文说明；未修改生产业务源码、公共驱动、依赖或其他浏览器套件，不宣称
修复了未复现的生产缺陷。练习、报告导出和历史导出套件本次未复跑，其记录不计为本次通过。

### 真实 Chrome 的 BYOK 失败恢复、同源基址与账号/访客切换隔离回归

`pnpm --dir apps/desktop test:browser:byok` 从当前源码重新静态构建，再运行
`scripts/tests/browser-byok-recovery.test.mjs`。复用未修改的公共 `browser-driver.mjs`，
加载完整生产账号页、认证守卫、真实 React 表单、API 客户端、Button 和删除确认 Dialog。
通过浏览器输入事件填写模型及专用合成 Key，以真实鼠标点击保存、删除确认和重新读取；
通过真实输入、Backspace 和 Tab 失焦使账号页 API 基址生效，不直接调用设置或组件回调。
身份切换则点击生产退出按钮、欢迎页访客按钮或登录链接及账号导航链接，走真实客户端路由；
正式账号切换通过生产登录表单的输入事件与登录按钮完成。
不替换业务回调、hook、焦点或计时器。需要本机 Chrome（可用 `QA_CHROME` 指定），
缺失时失败而非跳过；独立于 `verify`。

仅在 CDP Fetch 边界提供同源 `/api/v1/me`、CSRF 和模型配置 GET/PUT/DELETE 合成响应。
首次读取恢复与基址切换场景只允许 GET，连 CSRF 初始化也禁止；保存场景只允许 GET/PUT，
删除场景只允许 GET/DELETE，禁止借恢复发送其他写操作。身份切换场景仅额外放行明确点击
产生的退出、创建访客或登录及必要身份/任务目录读取；退出可复用账号保存或删除时已缓存的
CSRF，退出后的匿名会话必须重新初始化 CSRF。访客拒绝新发起的模型配置请求；第二正式账号
只允许一次独立配置 GET，禁止自动写入或测试，登录正文仅允许该合成账号及口令。
模型服务地址为 `.invalid` 合成域名，Key 和登录口令均为明确的非真实测试字符串；拒绝外部
请求、连接测试、训练、评分及其他 API。不启动后端或数据库，不访问供应商或 Windows 凭据管理器。
三十五个业务场景按职责串行分为四个独立顶层父测试（Node test 含四个父测试，共 39 个节点）：

| 组 | 业务场景数 | 覆盖范围 |
| --- | --- | --- |
| `read` | 7 | 首次读取恢复、同源基址切换、退出转访客后的旧读取及未保存草稿隔离 |
| `account` | 16 | 正式账号 A→B 后旧 GET 的成功/503/401/传输失败、旧 PUT 的成功/503/401/403 CSRF_TOKEN_INVALID/412/传输失败及旧 DELETE 的 204/503/401/403 CSRF_TOKEN_INVALID/412/传输失败隔离 |
| `save` | 6 | 保存冲突/网络失败恢复，以及退出转访客后的旧 PUT 200/503/412/传输失败隔离 |
| `delete` | 6 | 删除冲突/网络失败恢复，以及退出转访客后的旧 DELETE 204/503/412/传输失败隔离 |

每组独立创建 Chrome、短时静态服务、请求状态和网络记录，并在本组结束后清理；
执行前校验四组分别完整注册 7/16/6/6 个场景，组内逐个等待子测试完成。
下列编号是覆盖清单，不表示跨组执行顺序。

具体覆盖：

1. 首次读取及下一次显式重读连续返回可重试的 `503`：表单保持空白禁用，不猜测已有配置、
   不自动重试、不将读取失败误报为安全存储不可用，也不显示保存或删除成功。每次明确点击
   「重新读取」才再次 GET；第三次取得已有配置后才开放编辑，已有 Key 不回显且无需重填，
   测试与删除仅恢复为可用入口，不自动执行。新错误替换旧错误，成功后清除读取错误。
2. 首次读取网络失败：保留明确重读入口。下一次显式读取返回 `storageAvailable=false` 时，
   清除网络错误、显示安全存储不可用及不退回明文存储的边界，空表单仍禁用；再次显式读取
   返回安全存储可用的空配置后才开放空表单、要求输入自备 Key。空表单保存/测试仍禁用，
   无旧配置删除入口，不猜测凭据或写入。两类首次读取场景全程不请求 CSRF。
3. 保存返回 `412 STALE_REVISION`：显示真实错误，不显示假成功，不自动覆盖或重读；Key 清空，
   非敏感模型草稿保留。用户明确重新读取后才恢复最新配置；下一次明确保存携带最新
   revision、新幂等键，且不重发已清空的 Key。仅在成功回执后展示保存成功，仍不调用模型。
4. 保存发生网络失败：不猜测提交是否成功，不自动重复 PUT 或发起连接测试；用户明确重新
   读取，取得合成的“已提交但回执丢失”配置后恢复干净表单，不再次写入。
5. 删除返回 `412 STALE_REVISION`，随后首次手动重读返回可重试的 `503`：危险确认默认聚焦
   「取消」，取消返回触发按钮焦点，不初始化 CSRF 或发 DELETE。再次确认才删除；冲突及
   读取失败均显示准确错误、保留旧配置，不自动重删或重读。第二次手动读取取得最新配置后，
   仍需重新打开并确认删除，携带最新带引号的 `If-Match` 和新幂等键；仅在 `204` 回执后
   清空表单、移除删除入口并显示删除成功及供应商数据边界。
6. 删除发生网络失败：保留旧配置，不猜测已删除，不显示删除成功；手动读取合成的
   “删除已提交但回执丢失”空配置后，清空模型/地址、移除删除入口、恢复 Key 必填语义，
   禁用测试和未更改时的保存。只读空配置不显示删除成功回执，不重复 DELETE 或调用模型。

7. 默认 API 基址的首次 GET 保持在途，通过账号页改为显式同源基址后，新组件独立 GET。
   新读取先成功，再在新组件输入模型及 Key 草稿；最后才返回旧的已连接配置。核对旧成功
   回执不能覆盖新地址、模型、Key 草稿、编辑/按钮状态，不能显示旧的连接成功状态。
8. 在旧组件输入模型及 Key 草稿后，改为显式同源基址；新组件加载时表单空白、Key 已清空。
   保持此次 GET 在途，通过真实键盘清空基址返回默认同源路径，再独立 GET 成功；最后才
   返回中间组件的 `503`。旧错误不污染当前表单，不恢复旧草稿、不触发重试或付费测试。
   两个基址切换场景均通过 CDP `Network.loadingFinished` 确认旧响应已在浏览器网络栈完成后，
   再作有界观察及状态断言，避免只在旧响应尚未到达时断言隔离成功。
9. 旧账号首次配置 GET 保持在途，点击退出到欢迎页，创建访客到任务库，再点击导航返回
   账号页；最后返回旧账号的已连接配置。访客身份与提示保持不变，不渲染 BYOK 表单或
   保存/测试/重读/删除入口，不显示旧配置、连接状态或假成功，不新增模型配置请求。
10. 同一生产身份切换路径中，旧账号 GET 迟到返回 `503`：访客页面没有旧错误、对话框或
    加载状态，不自动读取、重登或触发写入。两个身份场景均断言 `performance.timeOrigin`
    不变，防止整页重载掩盖竞态；核对退出和创建访客分别初始化 CSRF、写请求携带幂等头，
    创建访客不复用旧 CSRF、不携带旧配置或 Key。核对完整身份/目录请求序列，配置全程仅
    旧账号的一个 GET；旧响应 `Network.loadingFinished` 后再观察 650ms 并重验访客状态，
    合成模型地址、模型标识及 Key 均不进入 localStorage/sessionStorage。
11. 读取已有配置后，通过真实输入填写另一合成服务地址、模型及 Key；确认表单有未保存
    更改、保存可用而测试禁用，但不点击保存。退出到欢迎页时，旧 BYOK 表单、配置与草稿
    已不在当前文档；创建访客再返回账号页后仍不恢复。欢迎页和访客账号页分别检查即时
    状态及 650ms 有界观察后的 DOM（含隐藏节点）、所有 input/textarea 的当前值、URL、
    localStorage/sessionStorage，均无旧配置或草稿；`performance.timeOrigin` 始终不变。
    退出前也检查草稿未持久化；全程模型配置只有最初一个 GET，没有自动保存、重读或测试，
    身份请求及 CSRF/幂等头按上述真实切换路径核对。
12. 读取已有配置并通过真实保存按钮提交模型及合成 Key，使 PUT 保持在途；BYOK 表单忙碌时
    仍通过生产退出按钮到欢迎页，再创建访客并返回账号页。欢迎页和访客页均检查旧配置、
    提交内容及 Key 不在 DOM（含隐藏节点）、全部 input/textarea 当前值、URL 或浏览器存储中，
    且没有 BYOK 表单、未保存提示、保存成功提示或成功 aria-live 播报。确认原 PUT 尚未完成，
    才返回合成保存成功 DTO；等待该请求的 `Network.loadingFinished` 后再观察 650ms 并重验
    访客状态、完整身份请求序列和上述残留检查。`performance.timeOrigin` 始终不变，配置
    请求只有显式 GET/PUT；退出复用保存时的账号 CSRF，创建访客使用新初始化的匿名 CSRF，
    不自动重读、保存或调用模型。旧成功只验证客户端响应隔离，不代表服务端写入已撤销。
13. 沿用上述真实保存与身份切换路径，单一原 PUT 保持在途至访客账号页稳定，再返回带唯一
    错误文案且 `retryable=true` 的合成 `503 SERVICE_UNAVAILABLE`。等待对应请求的
    `Network.loadingFinished` 后观察 650ms，再核对访客身份与提示、完整身份/目录请求序列、
    CSRF 隔离，以及 DOM（含隐藏节点）/表单值/URL/存储中均无旧错误、配置、Key、保存成功
    提示或成功 aria-live 播报；欢迎页也核对无旧错误和保存残留。表单不恢复，没有自动重读、
    重存、连接测试或其他业务请求，`performance.timeOrigin` 不变。不把可重试错误自动重发，
    也不把客户端忽略失败响应当作服务端写入未发生或已回滚的证据。
14. 读取已有配置后输入合成 Key 草稿，打开真实删除确认框；打开确认框不请求 CSRF，明确
    「确认删除」才发送无正文、带当前 `If-Match` 的 DELETE，且不提交 Key 草稿。保持单一原
    DELETE 在途，通过生产退出、访客创建和账号导航，检查欢迎页与访客页无旧配置、Key、
    BYOK 表单、确认框、未保存提示或保存/删除成功提示及 aria-live 播报；检查范围含隐藏 DOM、
    input/textarea 当前值、URL 和 localStorage/sessionStorage。确认访客页稳定且原 DELETE
    尚未完成，才返回合成 `204`；等待其 `Network.loadingFinished` 后观察 650ms，再验访客
    状态与残留。`performance.timeOrigin` 不变，配置请求仅原 GET/DELETE；退出复用账号删除时
    已缓存的 CSRF，访客使用新匿名 CSRF，无自动重读、保存、重删或连接测试。此处仅验证旧
    成功回执的客户端隔离，不证明真实服务端或 Windows 凭据的删除结果。
15. 沿用上述真实删除确认与身份切换路径，原 DELETE 保持在途至访客账号页稳定，再返回
    带唯一旧删除错误文案及 `retryable=true` 的合成 `503 SERVICE_UNAVAILABLE`。等待对应
    `Network.loadingFinished` 后观察 650ms，再验访客身份与提示、完整身份/目录请求序列及
    CSRF 隔离。欢迎页和访客页均不残留旧配置、Key、错误、BYOK 表单、确认框、未保存提示、
    保存/删除成功提示或 aria-live 成功播报；检查包含隐藏 DOM、全部 input/textarea 当前值、
    URL 和浏览器存储。配置请求仅原 GET/DELETE，没有自动重读、重删、保存或连接测试，
    `performance.timeOrigin` 不变。客户端忽略旧失败不证明服务端未删除、已回滚或已完成删除。
16. 沿用上述真实删除确认、退出、访客创建及账号导航，单一原 DELETE 保持在途至访客账号页
    稳定；同时确认原请求没有完成或预先失败，再对其 `Fetch.requestId` 执行
    `Fetch.failRequest(ConnectionFailed)`。按原 `networkId` 等待 `Network.loadingFailed`，核对
    `net::ERR_CONNECTION_FAILED`、非导航取消且没有 `Network.loadingFinished`，不把 HTTP
    响应完成当作传输失败的完成依据。失败后观察 650ms，再验访客身份、完整身份/目录请求序列、
    账号及新匿名 CSRF 隔离；检查隐藏 DOM、全部 input/textarea 当前值、URL 和浏览器存储，
    无旧配置、Key、统一网络失败文案、BYOK 表单、确认框、未保存提示、保存/删除成功提示或
    aria-live 成功播报。欢迎页也检查无残留；`performance.timeOrigin` 不变，配置请求仅原
    GET/DELETE，不自动重读、重删、保存或测试。仅验证合成传输失败的客户端隔离，不证明真实
    断网、服务端取消/回滚/完成删除或系统凭据状态。
17. 沿用上述真实保存、退出、访客创建及账号导航，单一原 PUT 保持在途至访客账号页稳定；
    同时确认原请求没有完成或预先失败，再对其原 `Fetch.requestId` 执行
    `Fetch.failRequest(ConnectionFailed)`。按原 `networkId` 等待 `Network.loadingFailed`，核对
    `net::ERR_CONNECTION_FAILED`、非导航取消且没有 `Network.loadingFinished`。传输失败后
    观察 650ms，再验访客身份与提示、完整身份/目录请求序列、账号及新匿名 CSRF 隔离；隐藏
    DOM、全部 input/textarea 当前值、URL 和浏览器存储均无旧配置、提交模型、Key、统一网络
    失败文案、BYOK 表单、未保存提示、保存成功提示或成功 aria-live 播报。欢迎页也检查无残留，
    `performance.timeOrigin` 始终不变，配置请求仅原 GET/PUT，无自动重读、重存、连接测试或
    其他业务请求。仅验证合成传输失败的客户端隔离，不证明真实断网或服务端写入取消、回滚
    或已经完成，也不证明真实凭据状态。
18. 沿用上述真实保存、退出、访客创建及账号导航，原 PUT 一直保持在途，确认访客账号页稳定、
    原请求未完成或失败后，才返回带唯一旧冲突文案、`retryable=false` 的合成
    `412 STALE_REVISION`。等待原 `networkId` 的 `Network.loadingFinished` 后观察 650ms，
    再验访客身份与提示、完整身份/目录请求序列、账号及新匿名 CSRF 隔离；隐藏 DOM、全部
    input/textarea 当前值、URL 和浏览器存储均无旧配置、提交模型、Key、旧冲突错误、BYOK 表单、
    未保存提示、保存成功提示或成功 aria-live 播报。欢迎页也检查无残留，`performance.timeOrigin`
    不变，配置请求仅原 GET/PUT，不因旧冲突自动重读、重存、连接测试或发起其他业务请求。
    此处只验证身份切换后的客户端冲突响应隔离，不证明真实服务端冲突处理、写入或凭据状态。
19. 沿用上述真实删除确认、退出、访客创建及账号导航，原 DELETE 保持在途至访客账号页稳定；
    确认原请求尚未完成或失败后，才返回带唯一旧删除冲突文案、`retryable=false` 的合成
    `412 STALE_REVISION`。等待原 `networkId` 的 `Network.loadingFinished` 后观察 650ms，
    再验访客身份与提示、完整身份/目录请求序列、账号及新匿名 CSRF 隔离；隐藏 DOM、全部
    input/textarea 当前值、URL 和浏览器存储均无旧配置、Key、旧冲突错误、BYOK 表单、确认框、
    未保存提示、保存/删除成功提示或成功 aria-live 播报。欢迎页也检查无残留，同文档导航保持
    `performance.timeOrigin` 不变；配置请求只有原 GET/DELETE，无正文 DELETE 携带当前
    `If-Match` 且不提交合成 Key 草稿。不因旧冲突自动重读、重删、保存、连接测试或发起其他
    业务请求。此处只验证客户端旧删除冲突隔离，不证明服务端删除取消、回滚、完成或凭据状态。
20. 合成正式账号 A 的首次配置 GET 保持在途，通过生产退出、欢迎页登录链接和登录表单进入
    合成正式账号 B，再从任务库导航到账号页。B 的独立 GET 先完成，确认加载时空白禁用、
    恢复 B 的配置及已有 Key 的非必填语义，再输入 B 的模型及合成 Key 草稿，不保存或测试。
    两个 GET 的 Fetch 请求及网络身份必须不同；确认 B 的配置和草稿稳定且 A 原请求未完成或
    失败后，才返回 A 的已连接配置。等待 A 原 `networkId` 的 `Network.loadingFinished` 后
    观察 650ms，再验 B 的身份、地址、模型/Key 草稿、编辑和按钮状态均不变，无旧连接成功、
    错误、保存/删除提示或播报。欢迎页、登录页及 B 账号页检查含隐藏节点的 DOM、全部表单
    当前值、URL 和浏览器存储不暴露 A 的配置、Key 或账号名；B 的配置、草稿、Key 及登录口令
    不持久化，离开登录页后不残留口令。`performance.timeOrigin` 始终不变，精确核对退出、
    B 登录及必要身份/目录/配置读取序列，账号 CSRF 与退出后的匿名 CSRF 隔离；配置请求只有
    A/B 各一次 GET，不创建访客、不自动重读、保存或调用模型。只覆盖此单一旧 GET 成功边界，
    不证明真实服务端账号、权限或凭据隔离。
21. 沿用上述生产退出、登录 B 与账号导航路径，A 的原 GET 一直保持在途至 B 的独立 GET 完成、
    配置及模型/Key 草稿稳定；确认 A 原请求未完成或失败后，才释放带唯一旧账号错误文案和
    `retryable=true` 的 `503 SERVICE_UNAVAILABLE`。按 A 原 `networkId` 等待
    `Network.loadingFinished` 后观察 650ms，再验 B 身份、配置、草稿、Key、编辑及按钮状态不变。
    欢迎页、登录页和 B 账号页检查隐藏 DOM、全部 input/textarea 当前值、URL 和浏览器存储，
    均无 A 的配置、Key、账号名、旧错误、连接成功状态或保存/删除成功播报；无错误对话框或
    操作失败提示。精确核对身份/目录/配置请求序列、账号与新匿名 CSRF 隔离和同文档导航；
    只发生 A/B 各一次配置 GET，不因可重试错误自动重读、登录、保存、删除或调用模型。
    只覆盖此单一旧读取 HTTP 失败的客户端隔离，不证明真实服务端会话、权限或凭据隔离。
22. 沿用上述生产退出、登录 B 与账号导航路径，A 的原 GET 保持在途至 B 的独立 GET 完成、
    配置及模型/Key 草稿稳定。确认 A 原请求未完成或预先失败后，对其原 `Fetch.requestId`
    执行 `Fetch.failRequest(ConnectionFailed)`；按原 `networkId` 等待 `Network.loadingFailed`，
    核对 `net::ERR_CONNECTION_FAILED`、非导航取消且没有 `Network.loadingFinished`。再观察
    650ms，重验 B 的身份、配置、模型/Key 草稿、编辑和按钮状态；欢迎页、登录页和 B 账号页
    的隐藏 DOM、全部 input/textarea 当前值、URL 和浏览器存储均无 A 的配置、Key、账号名、
    统一网络失败文案、旧连接状态或保存/删除成功播报。保留精确身份/目录/配置请求序列、
    CSRF 隔离及同文档导航检查，配置请求仍仅 A/B 各一次 GET，不自动重读、认证写入、保存、
    删除或调用模型；B 的配置、草稿、Key 和登录口令不持久化。只验证合成传输失败的客户端
    隔离，不证明真实断网、服务端会话/权限隔离、请求取消/回滚/完成或凭据状态。
23. A 先读取已有配置，通过真实表单提交模型及合成 Key，保持原 PUT 在途；再通过生产退出、
    欢迎页登录链接、登录表单和账号导航进入 B。B 的独立 GET 先完成，配置与模型/Key 草稿
    稳定后，确认 A 原 PUT 尚未完成或失败，才返回合成保存成功 DTO。按原 `networkId` 等待
    `Network.loadingFinished` 后观察 650ms，再验 B 身份、地址、模型/Key 草稿、编辑及按钮
    状态不变；旧成功、错误或连接状态不进入 B 页面或 aria-live 播报。欢迎页、登录页及 B
    账号页检查隐藏 DOM、全部 input/textarea 当前值、URL 和浏览器存储无 A 账号名、旧配置、
    提交模型或 Key；B 的配置、草稿、Key 与登录口令不持久化，离开登录页后无口令残留。
    配置请求精确为 A 的 GET/PUT 加 B 的一次 GET；保存正文、CSRF、幂等头及完整身份请求
    序列均受检查，退出复用 A 保存时缓存的 CSRF，登录 B 重新初始化匿名 CSRF。全程同文档
    导航，无自动重读、重存、删除或模型调用。只验证旧 PUT 成功的客户端隔离，不证明服务端
    写入已取消、回滚或完成，也不证明真实会话、权限或系统凭据隔离。
24. 沿用上述真实保存、退出、登录 B 与账号导航路径，A 的原 PUT 保持在途至 B 的独立 GET
    完成、配置及模型/Key 草稿稳定；确认 A 原请求未完成或失败后，才返回带唯一旧保存错误
    文案及 `retryable=true` 的合成 `503 SERVICE_UNAVAILABLE`，不使用成功配置 DTO 充作错误体。
    按原 `networkId` 等待 `Network.loadingFinished` 后观察 650ms，再验 B 的身份、配置、模型
    与 Key 草稿、编辑及按钮状态不变。欢迎页、登录页与 B 账号页的隐藏 DOM、全部表单当前值、
    URL 和浏览器存储均无 A 的配置、提交模型、Key、账号名、旧错误或保存/删除成功播报；B 的
    配置、草稿、Key 及登录口令不持久化。配置请求仍精确为 A 的 GET/PUT 和 B 的一次 GET，
    保留保存正文、CSRF、幂等头、完整身份请求序列与同文档导航检查，不因可重试错误自动重读、
    重存、删除或调用模型。仅验证旧保存 HTTP 失败的客户端隔离，不证明服务端写入未发生、
    已取消、回滚或完成，也不证明真实会话、权限或系统凭据隔离。
25. 沿用上述真实保存、退出、登录 B 与账号导航路径，A 的原 PUT 保持在途至 B 的独立 GET
    完成、配置及模型/Key 草稿稳定；确认原请求未完成或失败后，才返回带独立旧保存冲突文案、
    唯一合成 requestId 及 `retryable=false` 的 `412 STALE_REVISION`，不复用 `503` 错误体。
    按 A 原 `networkId` 等待 `Network.loadingFinished` 后观察 650ms，再验 B 身份、配置、模型
    与 Key 草稿、编辑及按钮状态不变，无旧冲突错误、成功提示或 aria-live 成功播报。欢迎页、
    登录页与 B 账号页检查隐藏 DOM、全部 input/textarea 当前值、URL 和浏览器存储，无 A 的
    账号名、配置、提交模型或 Key；B 的配置、草稿、Key 和登录口令不持久化，离开登录页后无
    口令残留。配置请求仍仅 A 的 GET/PUT 与 B 的一次 GET；保存正文、CSRF、幂等头、完整身份
    请求序列及同文档导航断言保留，不因旧冲突自动重读、重存、删除或调用模型。仅验证合成旧
    保存冲突的客户端隔离，不证明服务端写入未发生、已取消、回滚或完成，亦不证明真实会话、
    权限或系统凭据隔离。
26. 沿用上述真实保存、退出、登录 B 与账号导航路径，A 的原 PUT 保持在途至 B 的独立 GET
    完成、配置及模型/Key 草稿稳定；确认原 PUT 未完成或预先失败后，对其原 `Fetch.requestId`
    执行 `Fetch.failRequest(ConnectionFailed)`。按原 `networkId` 等待 `Network.loadingFailed`，
    核对 `net::ERR_CONNECTION_FAILED`、非导航取消且没有 `Network.loadingFinished`，再观察
    650ms 并重验 B 身份、配置、模型/Key 草稿、编辑与按钮状态。欢迎页、登录页及 B 账号页
    检查隐藏 DOM、全部 input/textarea 当前值、URL 和浏览器存储，无 A 的账号名、配置、提交
    模型、Key、统一网络失败文案或保存/删除成功播报；B 的配置、草稿、Key 与登录口令不持久化。
    配置请求仍精确为 A 的 GET/PUT 和 B 的一次 GET，保留保存正文、CSRF/幂等头、完整身份请求
    序列和同文档导航检查，不自动重读、重存、删除或调用模型。只验证旧 PUT 合成传输失败的
    客户端隔离，不证明真实断网、服务端写入未发生、已取消、回滚或完成，亦不证明真实会话、
    权限或系统凭据隔离。

27. A 读取已有配置并输入合成 Key 草稿，真实打开删除确认框；打开确认不初始化 CSRF，默认
    聚焦取消，明确确认后才发送无正文、无 Content-Type、带当前带引号 `If-Match`、CSRF 和
    幂等头的 DELETE，不提交 Key 草稿。原 DELETE 保持在途，通过生产退出、登录 B 与账号
    导航，待 B 的独立 GET 完成、配置及模型/Key 草稿稳定，确认原请求未完成或失败后，才向
    A 的原 `Fetch.requestId` 返回无正文 `204`；按原 `networkId` 等待 `Network.loadingFinished`，
    再观察 650ms。复验 B 身份、地址、模型/Key 草稿、编辑与按钮状态不变，无 A 的配置、Key、
    错误、保存/删除成功提示或 aria-live 播报；欢迎页、登录页及 B 账号页检查隐藏 DOM、全部
    表单当前值、URL 与浏览器存储，B 的配置、草稿、Key 和登录口令也不持久化。精确请求序列
    仅 A 的 GET/DELETE 加 B 的一次 GET；退出复用 A 删除时的 CSRF，登录 B 重新初始化匿名
    CSRF，同文档导航不变，不自动重读、保存、重删或调用模型。只验证旧删除成功的客户端
    隔离，不证明服务端删除未发生、已取消、回滚或完成，也不证明真实系统凭据或权限隔离。
28. 沿用上述真实确认删除、退出、登录 B 与账号导航路径，A 的单一原 DELETE 保持在途，直到
    B 的独立 GET 完成、配置及模型/Key 草稿稳定；确认原请求未完成或预先失败后，才向原
    `Fetch.requestId` 返回带独立旧删除错误文案、唯一合成 requestId 及 `retryable=true` 的
    `503 SERVICE_UNAVAILABLE`，不以成功 DTO 充当错误体。按原 `networkId` 确认
    `Network.loadingFinished` 且无失败，再观察 650ms。重验 B 身份、地址、模型/Key 草稿、编辑
    与按钮状态不变，旧错误、确认框、保存/删除成功提示或 aria-live 播报均不出现；欢迎页、
    登录页及 B 账号页的隐藏 DOM、全部表单当前值、URL 与存储无 A 的账号名、配置、Key 或旧
    错误残留，B 的配置、草稿、Key 和登录口令不持久化。配置请求精确为 A 的 GET/DELETE 加 B
    的一次 GET；保留无正文删除、If-Match、CSRF/幂等头、完整身份请求序列及同文档导航检查，
    不因可重试错误自动重读、重删、保存或调用模型。只验证旧删除 HTTP 失败的客户端隔离，
    不证明服务端未删除、已取消、回滚或完成，也不证明真实权限或系统凭据隔离。
29. 沿用上述真实确认删除、退出、登录 B 与账号导航路径，A 的单一原 DELETE 保持在途，直到
    B 的独立 GET 完成、配置及模型/Key 草稿稳定；确认原请求未完成或预先失败后，才向原
    `Fetch.requestId` 返回带删除专用冲突文案、唯一合成 requestId 及 `retryable=false` 的
    `412 STALE_REVISION`，不复用保存冲突或 `503` 错误体。按原 `networkId` 确认
    `Network.loadingFinished` 且无失败，再观察 650ms。重验 B 身份、地址、模型/Key 草稿、编辑
    与按钮状态不变，无旧冲突错误、确认框、保存/删除成功提示或 aria-live 播报；欢迎页、登录页
    及 B 账号页的隐藏 DOM、全部表单当前值、URL 与存储无 A 的账号名、配置、Key 或旧冲突残留。
    B 的配置、草稿、Key 与登录口令不持久化；配置请求仅 A 的 GET/DELETE 加 B 的一次 GET，
    无正文删除、带引号 If-Match、CSRF/幂等头、完整身份请求序列及同文档导航检查均保留，不因
    旧冲突自动重读、重删、保存或调用模型。只验证合成旧删除冲突的客户端隔离，不证明真实
    服务端冲突处理、删除未发生、已取消、回滚或完成，亦不证明真实权限或系统凭据隔离。
30. 沿用上述真实确认删除、退出、登录 B 与账号导航路径，A 的单一原 DELETE 保持在途，直到
    B 的独立 GET 完成、配置及模型/Key 草稿稳定；确认 A 原请求未完成或预先失败后，对其原
    `Fetch.requestId` 执行 `Fetch.failRequest(ConnectionFailed)`。按原 `networkId` 等待
    `Network.loadingFailed`，核对 `net::ERR_CONNECTION_FAILED`、非导航取消且没有
    `Network.loadingFinished`，再观察 650ms。重验 B 身份、地址、模型/Key 草稿、编辑及按钮
    状态不变，无统一网络失败文案、确认框、保存/删除成功提示或 aria-live 播报；欢迎页、登录页
    及 B 账号页检查隐藏 DOM、全部表单当前值、URL 与存储，无 A 的账号名、配置、Key 或旧错误。
    B 的配置、草稿、Key 与登录口令不持久化；配置请求仅 A 的 GET/DELETE 加 B 的一次 GET，
    无正文删除、带引号 If-Match、CSRF/幂等头、完整身份请求序列及同文档导航检查均保留，不自动
    重读、重删、保存或调用模型。只验证旧 DELETE 合成传输失败的客户端隔离，不证明真实断网、
    服务端删除未发生、已取消、回滚或完成，亦不证明真实会话、权限或系统凭据隔离。
31. 沿用上述生产退出、登录 B 与账号导航路径，A 的原 GET 保持在途至 B 的独立 GET 完成、
    配置及模型/Key 草稿稳定；确认 A 原请求未完成或预先失败后，才向原 `Fetch.requestId`
    返回带专用旧读取认证失效文案、唯一合成 requestId 及 `retryable=false` 的
    `401 UNAUTHENTICATED`，不复用 `503` 错误体。按原 `networkId` 等待
    `Network.loadingFinished` 且无失败，再观察 650ms。复验 B 的身份、配置、模型/Key 草稿、
    编辑与按钮状态不变，无旧认证错误、确认框、保存/删除成功提示或 aria-live 播报；欢迎页、
    登录页及 B 账号页检查隐藏 DOM、全部表单当前值、URL 与存储，无 A 的账号名、配置、Key
    或旧错误。B 的配置、草稿、Key 与登录口令不持久化；配置请求仅 A/B 各一次 GET，完整身份
    请求序列、账号与退出后匿名 CSRF 隔离及同文档导航检查保留，不自动重读、认证写入、保存、
    删除或调用模型。本场景中 B 登录后未初始化新的写操作 CSRF 缓存，不证明旧 `401` 对 B 的
    已缓存 CSRF 或后续写操作没有影响；也不证明真实服务端会话、权限或系统凭据隔离。
32. A 的显式原保存 PUT 保持在途，经生产退出、真实表单登录 B 与账号导航，直到 B 的独立 GET
    完成、配置及模型/Key 草稿稳定；确认 A 原请求未完成或预先失败后，才向原 `Fetch.requestId`
    返回 `401 UNAUTHENTICATED`，使用专用保存认证失效文案、
    `requestId=synthetic-obsolete-formal-account-save-unauthenticated` 及 `retryable=false`，
    不复用旧读取认证文案或 `503` 错误体。按原 `networkId` 等待 `Network.loadingFinished`
    且无失败，再观察 650ms，复验 B 身份、地址、模型/Key 草稿、编辑与按钮状态不变，无旧认证
    错误、确认框、保存/删除成功提示或 aria-live 成功播报。隐藏 DOM、表单值、URL 与存储无 A
    配置或草稿残留，B 的配置、草稿、Key 与登录口令不持久化；配置请求仅 A 的 GET/PUT 加 B 的
    一次 GET，保留完整身份请求、CSRF/幂等头及同文档导航检查，不自动重读、认证写入、保存、
    删除或调用模型。退出复用 A 显式保存已缓存的 CSRF，登录重新初始化匿名 CSRF；B 登录后未
    初始化自己的写操作 CSRF，不证明 B 的已缓存 CSRF 或后续写操作隔离，也不证明 A 的真实
    服务端保存已取消、回滚、未发生或完成，亦不证明真实会话、权限或系统凭据隔离。
33. A 读取已有配置并输入合成 Key 草稿，打开真实删除确认框；默认聚焦取消，打开确认不初始化
    CSRF，明确确认才发送无正文、无 Content-Type、带当前带引号 `If-Match`、CSRF 和幂等头的
    DELETE，不提交 Key 草稿。原 DELETE 保持在途，经生产退出、真实表单登录 B 与账号导航，
    直到 B 的独立 GET 完成、配置及模型/Key 草稿稳定；确认原请求未完成或预先失败后，才向原
    `Fetch.requestId` 返回 `401 UNAUTHENTICATED`，使用删除专用认证失效文案、
    `requestId=synthetic-obsolete-formal-account-delete-unauthenticated` 及 `retryable=false`，
    不复用读取/保存认证文案或 `503` 错误体。按原 `networkId` 等待 `Network.loadingFinished`
    且无失败，再观察 650ms，复验 B 身份、地址、模型/Key 草稿、编辑与按钮状态不变，无旧认证
    错误、确认框、保存/删除成功提示或 aria-live 播报。欢迎页、登录页和 B 账号页的隐藏 DOM、
    全部表单值、URL 与存储无 A 账号名、配置、Key 或旧错误，B 的配置、草稿、Key 和口令不持久化。
    配置请求仅 A 的 GET/DELETE 加 B 的一次 GET；完整身份请求、CSRF/幂等头及同文档导航检查
    保留，不自动重读、认证写入、保存、重删或调用模型。退出复用 A 删除时缓存的 CSRF，登录
    重新初始化匿名 CSRF；B 未初始化自己的写操作 CSRF，不证明 B 的已缓存 CSRF 或后续写操作
    隔离，也不证明 A 的真实删除已取消、回滚、未发生或完成，亦不证明真实会话、权限或系统凭据隔离。
34. A 的显式原保存 PUT 保持在途，经生产退出、真实表单登录 B 与账号导航，直到 B 的独立 GET
    完成、配置及模型/Key 草稿稳定；确认原请求未完成或预先失败后，才向原 `Fetch.requestId`
    返回 `403 CSRF_TOKEN_INVALID`，使用保存专用 CSRF 失效文案、
    `requestId=synthetic-obsolete-formal-account-save-csrf-invalid` 及 `retryable=false`，不复用
    `401` 或 `503` 错误体。按原 `networkId` 等待 `Network.loadingFinished` 且无失败，再观察
    650ms，复验 B 身份、地址、模型/Key 草稿、编辑与按钮状态不变，无旧 CSRF 错误、确认框、
    保存/删除成功提示或 aria-live 成功播报。隐藏 DOM、表单值、URL 和浏览器存储无 A 配置、
    Key 或旧错误，B 的配置、草稿、Key 和口令不持久化。配置请求仅 A 的 GET/PUT 加 B 的一次
    GET，保留完整身份请求、保存 CSRF/幂等头及同文档导航检查，不自动重读、认证写入、保存、
    删除或调用模型。退出复用 A 保存时的 CSRF，登录前重新初始化匿名 CSRF；B 未初始化自己的
    写操作 CSRF，不证明 B 已缓存 CSRF 或后续写操作隔离，不证明 A 的真实保存结果、真实会话、
    权限或系统凭据隔离。
35. A 读取配置并输入合成 Key 草稿，真实确认删除后，保持原 DELETE 在途；经生产退出、登录 B
    与账号导航，直到 B 的独立 GET 完成、配置及模型/Key 草稿稳定，确认原请求既未完成也未预先
    失败后，才向原 `Fetch.requestId` 返回 `403 CSRF_TOKEN_INVALID`。使用删除专用文案“合成旧正式
    账号 A 删除 CSRF 失效，不应影响 B。”、
    `requestId=synthetic-obsolete-formal-account-delete-csrf-invalid` 与 `retryable=false`，不复用
    保存错误体。按原 `networkId` 等待 `Network.loadingFinished` 且无失败，再观察 650ms；复验 B
    身份、配置、模型/Key 草稿、编辑及按钮状态不变，无旧错误、确认框、假成功或 aria-live 播报。
    配置请求仅 A 的 GET/DELETE 加 B 的一次 GET，完整身份请求、无正文删除、带引号 If-Match、
    CSRF/幂等头、同文档导航及 DOM/表单/URL/存储检查保留，不自动重读、重删、保存或调用模型。
    B 未初始化自己的写操作 CSRF，不证明 B 已缓存 CSRF 或后续写操作隔离，也不证明 A 的真实
    删除结果、真实会话、权限或系统凭据隔离。

配置响应均在 API 边界受控；加载时检查空白或保留中的表单及相应按钮禁用，恢复场景还核对
再次 DOM 点击不能重复请求，保存时核对真实忙碌属性。保存场景在失败及重新读取后检查
密码框清空，合成 Key 不进入可见文本、localStorage 或 sessionStorage；首次读取恢复时
密码框始终空白，基址切换时旧草稿清空而新组件的草稿不受旧响应影响；删除不发送请求
正文、Key 或模型。核对真实 API 客户端的 CSRF、幂等头及删除 `If-Match`，恢复期间只有
明确请求的 GET，不触发 `/model-connection/test`。无自动请求采用 650ms 有界观察，不声明
任意未来时刻的保证。四组各自保持 90 秒超时，不由全部 35 个业务场景共享单一预算；
未放宽超时或缩短观察窗口，也不承诺总运行时间缩短。每组结束时清理本组 Chrome、短时
静态服务及 `apps/desktop/.next/account-browser-*` 中的隔离 profile/临时文件，再进入下一组；
浏览器下载保持禁用。

基址切换覆盖仅限默认与显式同源 `/api/v1` 之间的设置变更及组件重挂载，不证明真正更换
后端服务。身份切换仅覆盖单标签页中账号正常退出、创建访客并返回账号页时旧初始 GET 的
迟到成功/失败、未保存的地址/模型/Key 草稿隔离、显式 PUT 在途时旧保存成功、`503` 失败、
`412 STALE_REVISION` 冲突迟到或合成传输失败，以及显式确认 DELETE 在途时旧 `204`、`503`、
`412 STALE_REVISION` 迟到或合成传输失败；另覆盖正常退出 A、登录合成正式账号 B 后，B 的
独立 GET 及草稿先稳定、A 的旧初始 GET 才迟到成功、`503` 失败、`401 UNAUTHENTICATED` 或合成
传输失败，以及 A 的显式保存 PUT 才迟到成功、`503` 失败、`401 UNAUTHENTICATED`、
`403 CSRF_TOKEN_INVALID`、`412 STALE_REVISION` 冲突或合成传输失败，以及显式确认 DELETE
才迟到 `204`、`503`、`401 UNAUTHENTICATED`、`403 CSRF_TOKEN_INVALID`、`412 STALE_REVISION` 或
合成传输失败的十六种正式账号切换边界。旧 `401` 与 PUT/DELETE 的 `403` 场景只验证界面与草稿
隔离；B 登录后没有初始化新的
写操作 CSRF 缓存，不证明 B 的已缓存 CSRF 或后续写操作隔离。
DOM/表单及浏览器持久化存储检查不证明 JavaScript 堆内存已被物理清零或垃圾回收；已覆盖场景中
旧 PUT/DELETE 未污染当前界面，也不证明服务端已取消、回滚或完成写入。未覆盖 PUT/DELETE
其他 HTTP 错误、付费测试、正式账号 A→B 时旧 GET/PUT/DELETE 的其他 HTTP 错误、同页身份
刷新或跨标签页同步，也不证明真实服务端会话、权限或凭据存储隔离。
本套件不覆盖数据模式或不同源基址切换、付费连接测试或其轮询，也不替代真实
API/Worker/PostgreSQL、真实供应商、Windows 凭据保存/替换/删除、完整训练链路、StrictMode、
Tauri 原生保存/异常退出恢复、安装升级或干净机器验收。合成的提交后回执丢失只验证前端
行为，不证明真实后端事务或凭据生命周期；本套件也不是专家审核、研究或模型质量证据。

**2026-11-26 先前记录**：初版两个保存场景记录为 Node test 3/3（含父测试），当时新增
套件、脚本入口与本文说明，并修正测试对 Notice 语义角色的定位；这属于历史记录。

**2026-11-26 先前删除恢复记录**：补充两个删除场景后，本套件四个场景全部通过，
Node test 为 5/5（含父测试），无失败或跳过。首轮新增测试错误地断言原生 `required` 属性，
而现有 Field 使用 `aria-required`；核对源码后按实际必填语义修正断言，不改公共输入组件。
当时仅修改本套件和本文说明，不宣称修复了未复现的删除恢复缺陷；该结果不当作本次验收。

**2026-11-26 先前首次读取恢复记录**：补充两个首次读取场景后，当时六个业务场景全部通过，
Node test 为 7/7（含父测试），无失败或跳过。仅修改本套件和本文说明，未改生产逻辑；
该六场景历史状态不当作本次新增隔离场景的通过证据。

**2026-11-26 先前基址切换隔离记录**：补充上述两个同源基址切换场景后，当时八个业务场景
全部通过，Node test 为 9/9（含父测试），无失败、取消或跳过。仅修改本套件和本文说明；
核对现有账号页重挂载与组件卸载防护后未复现生产缺陷。该结果不当作本次身份隔离验收。

**2026-11-26 先前账号/访客读取隔离记录**：补充上述两个生产身份切换场景后，当时重新构建
并运行本套件，十个业务场景全部通过，Node test 为 11/11（含父测试），无失败、取消或跳过。
当时仅修改本套件和本文说明；正常退出会卸载旧账号页，现有 mounted/generation 防护未复现
生产缺陷，因此未改生产逻辑。该历史结果不当作后续隔离增量的通过证据。

**2026-11-26 先前账号/访客草稿隔离记录**：当时新增一个已有配置下的未保存草稿场景，复用
测试内的生产退出/访客导航及访客界面断言；重新构建后，十一个业务场景全部通过，Node test
为 12/12（含父测试），无失败、取消或跳过。当时未复现草稿残留、持久化或自动提交，因此
仅修改本套件和本文说明，未修改生产组件、API 客户端、公共驱动或依赖。该历史结果不当作
本次在途保存隔离增量的通过证据。

**2026-11-26 先前在途保存成功/访客隔离记录**：当时新增上述 PUT 在途、正常退出、创建
访客后旧保存成功迟到的单一场景；只在本套件中适配账号 CSRF 已缓存时的身份请求断言，
保留退出后必须重新初始化匿名 CSRF 的检查。重新构建后，十二个业务场景全部通过，Node test
为 13/13（含父测试），无失败、取消或跳过。旧成功在真实浏览器网络栈完成后，访客
界面、DOM/表单/URL/存储及成功播报检查均通过，未复现生产缺陷，因此仅修改本套件和本文
说明，未改生产组件、API 客户端、公共驱动或依赖。该历史结果不当作本次失败隔离增量证据。

**2026-11-26 先前在途保存 503/访客隔离记录**：当时将原在途保存成功场景扩展为 `200` 与
`503` 两个独立业务场景，共用保存、退出、访客创建、导航及残留断言；保留账号缓存 CSRF
与新匿名 CSRF 隔离、单一原 PUT、网络完成和同文档导航检查。重新静态构建并运行本套件，
十三个业务场景全部通过，Node test 为 14/14（含父测试），无失败、取消或跳过。唯一旧错误
文案未进入访客界面、DOM/表单/URL/存储，未产生额外配置或模型请求，也未恢复旧表单、
未保存提示或成功播报。当时未复现生产缺陷，仅修改本套件和本文说明；生产组件、API
客户端、公共驱动和依赖均未改。该历史结果不当作本次在途删除隔离增量的通过证据；
客户端隔离不代表服务端撤销保存，真实凭据及原生保存等未验证边界仍保持上述范围。

**2026-11-26 先前在途删除 204/访客隔离记录**：当时新增上述单一 DELETE 在途场景，复用
生产删除确认、退出、访客创建及账号导航，不重载页面。合成 Key 草稿不随 DELETE 提交；
确认访客页稳定后才返回旧 `204`，等待其网络完成再作有界观察，未出现旧配置、Key、
保存/删除成功提示、成功播报或额外配置/模型请求，身份请求与 CSRF 隔离检查通过。
当时重新静态构建后，十四个业务场景全部通过，Node test 为 15/15（含父测试），无失败、取消
或跳过。未复现生产缺陷，仅修改本套件及本文说明，未改生产组件、API 客户端、公共驱动
或依赖。该历史结果不当作本次旧删除失败迟到的通过证据；当时未验证失败迟到、真实服务端
及系统凭据删除、原生保存或异常退出。

**2026-11-26 先前在途删除 503/访客隔离记录**：当时将既有在途删除场景参数化为 `204` 与
`503` 两个独立业务场景，共用真实确认删除、退出、访客创建、导航和残留断言。保持原 DELETE
在途至访客账号页稳定，再释放带唯一错误文案及 `retryable=true` 的旧 `503`，等待对应网络完成
后观察 650ms；访客身份、完整身份请求序列、CSRF 隔离以及 DOM/表单/URL/存储检查均通过，
未出现旧错误、配置、Key、保存/删除成功提示、成功播报或额外配置/模型请求。当时重新静态构建
后，十五个业务场景全部通过，Node test 为 16/16（含父测试），无失败、取消或跳过。核对现有
`remove()` 的成功、catch 和 finally 卸载防护后未复现生产缺陷，仅修改本套件和本文说明；
生产组件、API 客户端、公共驱动与依赖未改。该历史结果不当作本次 DELETE 传输失败隔离的
通过证据；当时未验证在途网络失败，不把客户端忽略旧失败当作服务端删除取消、回滚或完成的证据。

**2026-11-26 先前在途删除传输失败/访客隔离记录**：当时仅新增上述 DELETE 身份切换后传输
失败场景，复用既有真实确认、单一原 DELETE、退出/访客导航及残留断言，保留原 `204`/`503`
覆盖。访客账号页稳定且原请求未完成、未失败后，才合成 `ConnectionFailed`；按原 `networkId`
等到 `Network.loadingFailed`，核对 `net::ERR_CONNECTION_FAILED`、非导航取消且没有 HTTP
完成事件，再作 650ms 有界观察。访客身份、完整身份请求序列、CSRF 隔离及隐藏 DOM/表单值/
URL/存储检查均通过，无旧配置、Key、统一网络错误、表单恢复、假成功、成功播报或额外请求。
当时重新静态构建后，十六个业务场景全部通过，Node test 为 17/17（含父测试），无失败、取消
或跳过。现有 `remove()` 异常及 finally 卸载防护未复现缺陷，只修改本套件和本文说明，未改生产
组件、API 客户端、公共驱动或依赖。当时其他浏览器套件未复跑，在途 PUT 身份切换后网络失败
等边界尚未验证。该历史结果不当作本次 PUT 传输失败增量的通过证据；客户端隔离不代表请求
被服务端取消、回滚或已完成删除，也不作为真实供应商、专家审核或研究证据。

**2026-11-26 先前在途保存传输失败/访客隔离记录**：当时将既有在途保存隔离参数化扩展为
`200`、`503` 与传输失败三个独立场景，仅新增最后一个边界，保留已有成功/HTTP 失败及全部
DELETE 覆盖。真实保存的原 PUT 在退出、创建访客和返回账号页期间保持在途，确认访客页稳定
且原请求尚未完成或失败后才合成 `ConnectionFailed`。按原 `networkId` 等到 `Network.loadingFailed`，
核对 `net::ERR_CONNECTION_FAILED`、非导航取消且没有 HTTP 完成事件；再观察 650ms，访客身份、
完整身份/目录请求序列、CSRF 隔离及隐藏 DOM/表单值/URL/存储检查均通过，无旧配置、提交内容、
Key、统一网络错误、表单恢复、未保存提示、假成功、成功播报或额外请求，同文档导航检查通过。
当时重新静态构建并运行本套件后，十七个业务场景全部通过，Node test 为 18/18（含父测试），
无失败、取消或跳过。现有 `save()` 的异常与 finally 卸载防护未复现缺陷，当时仅修改本套件
和本文说明，未改生产组件、API 客户端、公共驱动或依赖。该历史结果不当作本次旧保存 `412`
冲突隔离的通过证据；当时其他浏览器套件未复跑，其他 HTTP 错误、另一正式账号登录、真实
服务端/系统凭据、原生保存、异常退出及安装验收仍未验证。客户端隔离不证明服务端取消、回滚
或已完成保存，不作为真实供应商、专家审核或研究证据。

**2026-11-26 先前在途保存 412/访客隔离记录**：当时仅将上述 PUT 身份隔离参数化增加一个
`412 STALE_REVISION` 场景，保留原 `200`、`503`、传输失败及全部 DELETE 覆盖。原 PUT 在
真实退出、创建访客和返回账号页期间一直在途；确认访客页稳定且原请求未完成或失败后，才对
原请求返回唯一旧冲突文案及 `retryable=false`。按原 `networkId` 等到 `Network.loadingFinished`
后观察 650ms，访客身份与提示、完整身份/目录请求序列、CSRF 隔离及同文档导航检查均通过；
隐藏 DOM、全部表单当前值、URL 和浏览器存储无旧配置、提交模型、Key、旧错误、表单恢复、
未保存提示、保存成功提示或成功 aria-live 播报，没有额外配置重读、写入、连接测试或业务请求。
重新静态构建并运行 `pnpm --dir apps/desktop test:browser:byok`，十八个业务场景全部通过，
Node test 为 19/19（含父测试），无失败、取消或跳过；`pnpm --dir apps/desktop verify` 通过
lint、类型检查、95/95 项离线 UI 回归、130/130 对主题对比度及 14/14 静态页面生成。
核对现有账号页重挂载、`save()` 卸载防护及 API 错误处理后未复现生产缺陷，仅修改本套件及
本文说明，未改生产组件、API 客户端、公共驱动或依赖。该历史结果不当作本次旧删除 `412`
冲突隔离的通过证据；当时其他浏览器套件未复跑，旧 DELETE 迟到 `412`、其他 HTTP 错误、
另一正式账号登录、同页身份刷新、跨标签页同步、真实服务端/系统凭据、Tauri 原生保存/异常退出
及安装验收仍未取得当时实测证据。客户端忽略旧冲突不证明服务端取消、回滚或已完成写入，
也不构成真实供应商、专家审核或研究证据。

**2026-11-26 先前在途删除 412/访客隔离记录**：当时仅将既有 DELETE 身份隔离参数化增加一个
`412 STALE_REVISION` 场景，保留原 `204`、`503`、传输失败及全部 PUT 覆盖。真实确认删除后，
原 DELETE 在退出、创建访客和返回账号页期间保持在途；访客页稳定且原请求未完成或失败后，
才返回唯一旧删除冲突文案及 `retryable=false`。按原 `networkId` 等到 `Network.loadingFinished`
后观察 650ms，访客身份与提示、完整身份/目录请求序列、账号及新匿名 CSRF 隔离检查均通过；
隐藏 DOM、全部表单当前值、URL 和浏览器存储无旧配置、Key、旧错误、表单、确认框、未保存
提示、保存/删除成功提示或成功 aria-live 播报，没有额外配置重读、删除、保存、连接测试或
其他业务请求，同文档导航检查通过。当时重新静态构建并运行本套件，十九个业务场景全部通过，
Node test 为 20/20（含父测试），无失败、取消或跳过；当时运行 `pnpm --dir apps/desktop verify`，
lint、类型检查、95/95 项离线 UI 回归、130/130 对主题对比度及 14/14 静态页面生成均通过。
现有 `remove()` 卸载防护未复现缺陷，仅修改本套件和本文说明，未改生产组件、API 客户端、
公共驱动、依赖或 package.json 脚本。该历史结果不当作本次 A→B 正式账号读取隔离的证据；
当时其他浏览器套件未复跑，其他 HTTP 错误、另一正式账号登录、同页身份刷新、跨标签页同步、
真实服务端/系统凭据、Tauri 原生保存/异常退出及安装验收仍未取得当时实测证据。客户端忽略旧
冲突不证明服务端删除取消、回滚、完成或凭据状态，不证明 JavaScript 堆物理清零，也不构成
真实供应商、专家审核或研究证据。

**2026-11-26 先前正式账号 A→B 读取成功隔离记录**：当时只新增正常退出、通过生产表单
登录另一合成正式账号后，旧初始 GET 迟到成功的场景；保留原十九场景及其访客、PUT/DELETE
断言。测试内仅对该场景放行严格的登录正文和 B 的独立只读请求，不放宽访客边界。B 的响应
先完成、配置与模型/Key 草稿稳定后，A 原 GET 才成功；按原网络身份确认完成，再观察 650ms，
B 身份、草稿、编辑及按钮状态未被覆盖，隐藏 DOM/表单/URL/存储、CSRF 隔离及完整请求序列
检查通过，同文档导航保持不变，无额外配置读取、自动写入或模型调用。当时定稿测试代码重新运行
`pnpm --dir apps/desktop test:browser:byok`，二十个业务场景全部通过，Node test 为 21/21
（含父测试），无失败、取消或跳过；`pnpm --dir apps/desktop verify` 的 lint、类型检查、95/95 项
离线 UI 回归、130/130 对主题对比度及 14/14 静态页面生成均通过。未复现生产缺陷，仅修改
本套件与本文说明，未改生产组件、API 客户端、公共驱动、依赖、package.json 脚本或超时。上述
21/21 节点及 DELETE 412 的 20/20 节点均保留为历史，不充作本次旧 GET 503 的新增证据。
当时其他浏览器套件未复跑；A→B 的旧 GET 失败、旧 PUT/DELETE、付费连接测试、同页身份刷新、
跨标签页同步、真实服务端/系统凭据、Tauri 原生保存/异常退出及安装验收均未取得当时实测证据。
此处只验证合成 API 边界下的客户端隔离，不证明服务端会话或权限隔离、事务取消/回滚/完成、
凭据生命周期或 JavaScript 堆物理清零，也不构成真实供应商、专家审核或研究证据。

**2026-11-26 先前正式账号 A→B 读取 503 隔离记录**：当时仅将既有正式账号切换场景参数化为
`200` 和 `503` 两个独立业务场景，新增后者，保留原二十场景。沿用严格登录正文、独立 GET、
真实退出/登录/导航及既有访客边界，未改生产组件、API 客户端、公共浏览器驱动、依赖、package.json 脚本或超时。
B 的独立响应完成且配置与模型/Key 草稿稳定后，A 的单一原 GET 才返回唯一错误文案及
`retryable=true`；等待原 `networkId` 的 `Network.loadingFinished`，再观察 650ms。B 的身份、
配置、草稿、编辑及按钮状态不变，旧错误及假成功未进入隐藏 DOM、表单当前值、URL 或存储；
精确身份/目录/配置请求序列、CSRF 隔离与同文档导航检查均通过，无额外重读、认证写入、
配置写入或模型调用，未复现生产缺陷。

当时测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，二十一个业务场景
全部通过，Node test 为 **22/22**（含父测试），0 失败、0 取消、0 跳过；随后实际运行
`pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 项离线 UI 回归、**130/130** 对主题
对比度检查与 **14/14** 静态页面生成全部通过。上述结果及 A→B 成功场景的 21/21 节点结果
均保留为历史，不充作本次旧 GET 传输失败增量的证据。

当时只验证合成 API 边界下的客户端隔离，未启动后端或数据库，也未调用供应商或 Windows
凭据管理器；其他浏览器套件未复跑。A→B 旧 GET 其他 HTTP/传输失败、旧 PUT/DELETE、付费
连接测试、同页身份刷新、跨标签页同步、真实凭据生命周期、Tauri 原生保存/异常退出及安装
验收均未在当时验证。客户端隔离不证明服务端会话/权限隔离、事务取消/回滚/完成或 JavaScript
堆物理清零，不构成专家审核、模型质量或真人研究证据。

**2026-11-26 先前正式账号 A→B 读取传输失败隔离记录**：当时只在既有正式账号切换参数中
新增 `network-error`，保留原 `200`、`503` 及其余全部场景。沿用真实退出、生产登录表单、
账号导航、严格请求拦截、身份/CSRF 检查及敏感残留断言，未改生产组件、API 客户端、公共
浏览器驱动、依赖、package.json 脚本或超时，未复现生产缺陷。

B 的独立 GET 完成、配置与模型/Key 草稿稳定后，才对 A 的单一原 GET 合成 `ConnectionFailed`；
按原 `networkId` 确认 `Network.loadingFailed`、`net::ERR_CONNECTION_FAILED`、非导航取消且
没有 HTTP 完成事件，再观察 650ms。B 身份、配置、草稿及编辑/按钮状态保持不变，隐藏 DOM、
全部表单当前值、URL 和浏览器存储无旧配置、Key、统一网络错误、连接状态或假成功播报；
精确身份/目录/配置请求序列、CSRF 隔离与 `performance.timeOrigin` 检查均通过，配置请求仅
A/B 各一次 GET，无自动重读、认证写入、配置写入或模型调用。

当时测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，二十二个业务场景
全部通过，Node test 为 **23/23**（含父测试），0 失败、0 取消、0 跳过；随后实际运行
`pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 项离线 UI 回归、**130/130** 对主题
对比度检查与 **14/14** 静态页面生成全部通过。仅修改本套件和本文说明；该 23/23 结果
保留为历史，不充作本次 PUT 成功隔离增量的证据。

当时未启动真实后端或数据库，未访问供应商或 Windows 凭据管理器，其他浏览器套件未复跑。
A→B 旧 GET 其他 HTTP 错误、旧 PUT/DELETE、付费连接测试、同页身份刷新、跨标签页同步、
真实凭据生命周期、Tauri 原生保存/异常退出及安装验收均未在当时验证；客户端隔离不证明
真实断网、服务端会话/权限隔离、事务取消/回滚/完成或 JavaScript 堆物理清零，也不构成
专家审核、模型质量或真人研究证据。

**2026-11-26 先前正式账号 A→B 在途保存成功隔离增量实测**：当时仅在既有正式账号切换参数中
新增 `PUT/200`，保留原 GET 的 `200`、`503`、传输失败以及其余全部场景。复用真实保存、
退出、登录 B 和账号导航，不预设生产缺陷。B 的独立 GET 完成、配置及模型/Key 草稿稳定后，
才释放 A 的原 PUT；按其原网络身份确认 HTTP 响应完成，再观察 650ms。B 的身份、配置、草稿、
编辑和按钮状态不变，旧保存成功及播报未出现，隐藏 DOM/表单/URL/存储的敏感残留、精确请求
序列、账号缓存 CSRF 与新匿名 CSRF 隔离及同文档导航检查均通过，无自动重读、写入或模型调用。

当时测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，二十三个业务场景
全部通过，Node test 为 **24/24**（含一个父测试），0 失败、0 取消、0 跳过；父测试耗时约
**86.64 秒**，未调整原 **90 秒**超时或 **650ms** 有界观察。当时单父测试仅余约 3.36 秒预算，
因此下一步先处理套件组织，不以放宽超时或削弱断言掩盖问题。未复现生产缺陷，仅修改本套件
和本文说明，未改生产组件、API 客户端、公共驱动、依赖或 package.json 脚本。
当时随后实际运行 `pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 项离线 UI 回归、
**130/130** 对主题对比度检查及 **14/14** 静态页面生成全部通过。上述 24/24 与 86.64 秒
保留为单父测试的历史记录，不充作四组组织调整的实测证据。

当时未启动真实后端或数据库，未访问供应商或 Windows 凭据管理器；其他浏览器套件未复跑。
A→B 旧 PUT 的 HTTP/传输失败、旧 DELETE、其他未列明响应、付费连接测试、同页身份刷新、
跨标签页同步、真实凭据生命周期、Tauri 原生保存/异常退出及安装验收均未在当时验证。
客户端隔离不证明服务端会话/权限隔离、保存取消/回滚/完成或 JavaScript 堆物理清零，也不构成
专家审核、模型质量或真人研究证据。

**2026-11-26 先前 BYOK 测试组织与预算调整实测（历史记录）**：当时将既有 23 个业务场景分为
`read`、`account`、`save`、`delete` 四个串行顶层父测试，分别独立初始化浏览器、请求状态、
网络记录及清理生命周期。每组仍为 **90 秒**，全部 **650ms** 有界观察不变；不新增业务场景，
不修改生产逻辑、公共浏览器驱动、依赖或 package.json 脚本。语法检查及与 HEAD 的 TypeScript
AST 对比通过：13 处场景定义的名称和回调正文、全部既有辅助函数及 CDP 事件处理器逐字不变。
四组执行前的 7/4/6/6 场景数量校验均通过；正式账号切换仍保持真实保存、生产身份切换、
B 独立读取及草稿先稳定、最后释放 A 原请求的顺序。

测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，23 个业务场景及四个
父测试全部通过，Node test 为 **27/27**，0 失败、0 取消、0 跳过。各父测试报告如下
（秒，四舍五入；余量仅为本次耗时与 90 秒上限之差，不保证其他机器或后续运行的耗时）：

| 组 | 本次父测试耗时 | 距 90 秒上限余量 |
| --- | --- | --- |
| `read` | 18.95 | 71.05 |
| `account` | 15.48 | 74.52 |
| `save` | 25.17 | 64.83 |
| `delete` | 31.20 | 58.80 |

Node test 总耗时约 **93.56 秒**，不含前置静态构建。本小步解除单一父测试的累计预算压力，
不将独立浏览器启动/清理后的总耗时宣称为性能提升。四组清理钩子全部通过，逐组确认本次
Chrome 退出、短时静态服务关闭及隔离 profile/临时目录删除；没有以跳过场景替代验证。
随后实际运行 `pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 项离线 UI 回归、
**130/130** 对主题对比度检查及 **14/14** 静态页面生成全部通过。仅修改本套件及本文说明，
未复现或声称修复生产缺陷。

本次未启动真实后端或数据库，未访问供应商、Windows 凭据管理器或真实用户数据；未启动
额外 agent 或长期服务，未提交、推送或发布。其他浏览器套件未复跑。正式账号 A→B 的旧 PUT
503/412/传输失败、旧 DELETE 隔离仍未独立覆盖；付费测试、同页身份刷新、跨标签页同步、
真实凭据生命周期、Tauri 原生保存/异常退出、安装升级及完整训练评分仍无本次验收证据。
客户端隔离不证明服务端写入取消、回滚或完成、真实会话/权限隔离或 JavaScript 堆物理清零，
也不替代真实模型、专家审核或研究验收。当时分组小步已验收，整个 frontend-desktop 泳道
仍为 `continue`；上述 27/27、7/4/6/6 及耗时仅保留为组织调整时的历史证据。

**2026-11-26 先前正式账号 A→B 旧 PUT/503 隔离增量实测（历史记录）**：当时仅新增正式账号切换参数
`PUT/503`，账号组由 4 个增至 5 个业务场景，其余三组及既有场景保留。错误回执使用
`SERVICE_UNAVAILABLE`、独立的旧保存错误文案和 `retryable=true`，不以成功 DTO 充当错误体。
A 的原 PUT 在 B 独立 GET 完成、配置与模型/Key 草稿稳定后才释放；按原网络身份确认
`Network.loadingFinished`，再观察 650ms。B 身份、配置、模型/Key 草稿、编辑及按钮状态不变，
未出现 A 的旧错误、成功提示或播报；隐藏 DOM/表单/URL/存储残留、精确请求序列、CSRF/幂等头
与同文档导航检查均通过，没有自动重读、重存、删除或模型调用。未复现或声称修复生产缺陷，
未修改生产组件、API 客户端、公共浏览器驱动、依赖或 package.json 脚本。

测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，四组分别为 **7/5/6/6**
个业务场景，24 个业务场景加四个父测试全部通过，Node test 为 **28/28**，0 失败、0 取消、
0 跳过。四个父测试耗时约 **19.19 / 20.25 / 25.49 / 31.02 秒**，新增场景约 **4.65 秒**；
Node test 总耗时约 **98.69 秒**，不含前置构建，不将这些耗时作为性能提升证据。
每组 **90 秒**超时与 **650ms** 观察窗口不变，四组浏览器/短时服务/隔离目录清理钩子均通过。
随后实际运行 `pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 离线 UI 回归、
**130/130** 主题对比度检查及 **14/14** 静态页面生成全部通过。

当时仅修改本套件与本文说明，未启动真实后端、数据库、额外 agent 或长期服务，未访问真实
用户数据、供应商或 Windows 凭据管理器，未提交、推送或发布。其他浏览器套件当时未复跑。
当时正式账号 A→B 的旧 PUT `412`/其他 HTTP 错误或传输失败、旧 DELETE 隔离仍未独立覆盖；
真实训练评分、系统凭据生命周期、Tauri 原生保存/异常退出、安装升级及专家/研究验收无当时
新增证据。客户端隔离不证明服务端写入取消、回滚或完成、真实会话/权限隔离或 JS 堆物理清零。
当时增量小步已验收，整个泳道仍为 `continue`；建议下一步核对最新计划及源码，选择旧
PUT `412 STALE_REVISION` 的正式账号隔离，不预设生产缺陷。上述 28/28、7/5/6/6 及耗时仅为历史证据。

**2026-11-26 先前正式账号 A→B 旧 PUT/412 隔离增量实测（历史记录）**：当时仅新增正式账号切换参数
`PUT/412`，账号组由 5 个增至 6 个业务场景，其余三组及既有场景保留。合成回执使用
`STALE_REVISION`、独立旧保存冲突文案、唯一 requestId 和 `retryable=false`，不复用 `503`
错误体。A 的原 PUT 在 B 的独立 GET 完成、配置及模型/Key 草稿稳定后才释放；按原
`networkId` 等待 `Network.loadingFinished` 后再观察 650ms。B 身份、配置、草稿、Key、编辑
及按钮状态不变，无旧冲突错误、成功提示或 aria-live 成功播报；隐藏 DOM/表单值/URL/存储
残留、精确请求序列、保存正文、CSRF/幂等头和同文档导航断言全部通过，没有自动重读、重存、
删除或模型调用。未复现或声称修复生产缺陷，未修改生产组件、API 客户端、公共浏览器驱动、
依赖或 package.json 脚本。

测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，四组分别为 **7/6/6/6**
个业务场景，25 个业务场景加四个父测试全部通过，Node test 为 **29/29**，0 失败、0 取消、
0 跳过。四个父测试耗时约 **18.99 / 24.71 / 25.09 / 30.66 秒**，新增场景约 **4.65 秒**；
Node test 总耗时约 **102.22 秒**，不含前置构建，不作为性能提升证据。每组 **90 秒**超时
和 **650ms** 观察窗口不变，四组浏览器/短时服务/隔离目录清理钩子全部通过。随后实际运行
`pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 离线 UI、**130/130** 主题对比度
及 **14/14** 静态页面生成全部通过。

当时仅修改本套件及本文说明，未启动真实后端、数据库、额外 agent 或长期服务，未访问真实
用户数据、供应商或 Windows 凭据管理器，未提交、推送或发布。其他浏览器套件当时未复跑。
当时正式账号 A→B 的旧 PUT 传输失败/其他 HTTP 错误及旧 DELETE 隔离仍未独立覆盖；同页身份刷新、
跨标签页同步、付费测试、真实训练评分、系统凭据生命周期、Tauri 原生保存/异常退出、安装
升级及专家/研究验收无当时新增证据。客户端隔离不证明服务端写入未发生、已取消、回滚或完成，
亦不证明真实会话/权限隔离或 JavaScript 堆物理清零。当时小步已验收，整个泳道仍为 `continue`；
当时建议下一步核对最新计划及源码，选择旧 PUT 传输失败的正式账号隔离，不预设生产缺陷。
上述 29/29、7/6/6/6 及耗时仅为历史证据，不充作本次旧 PUT 传输失败增量的通过证明。

**2026-11-26 先前正式账号 A→B 旧 PUT 传输失败隔离增量实测（历史记录）**：当时仅在既有正式账号切换参数中
新增 `PUT/network-error`，账号组由 6 个增至 7 个业务场景，其余三组及既有场景保留。A 通过
生产表单提交模型与合成 Key，原 PUT 保持在途；正常退出、登录 B、B 的独立 GET 完成且模型/Key
草稿稳定后，确认原 PUT 未完成或预先失败，才对原 `Fetch.requestId` 执行
`Fetch.failRequest(ConnectionFailed)`。按原 `networkId` 确认 `Network.loadingFailed`、
`net::ERR_CONNECTION_FAILED`、非导航取消且没有 `Network.loadingFinished`，再观察 650ms。
B 身份、地址、模型/Key 草稿、编辑与按钮状态不变；欢迎页、登录页及 B 账号页的隐藏 DOM、
表单当前值、URL 和存储无 A 的账号名、配置、提交模型、Key、统一网络失败文案、旧成功提示或
aria-live 成功播报。B 的配置、草稿、Key 与合成登录口令不持久化；请求精确为 A 的 GET/PUT
加 B 的一次 GET，保存正文、CSRF/幂等头、完整身份序列与同文档导航断言均通过，不自动重读、
重存、删除或调用模型。未复现或声称修复生产缺陷，生产组件、API 客户端、公共浏览器驱动、
依赖与 package.json 脚本均未修改。

测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，四组分别为 **7/7/6/6**
个业务场景，26 个业务场景加四个父测试全部通过，Node test 为 **30/30**，0 失败、0 取消、
0 跳过。四个父测试耗时约 **18.81 / 29.33 / 25.64 / 30.93 秒**，新增场景约 **4.51 秒**；
Node test 总耗时约 **107.44 秒**，不含前置构建，不作为性能提升证据。每组 **90 秒**超时与
**650ms** 观察窗口不变，四组浏览器/短时静态服务/隔离目录清理钩子均通过。随后实际运行
`pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 离线 UI、**130/130** 主题对比度
及 **14/14** 静态页面生成全部通过。

本次仅修改本套件及本文说明，未启动真实后端、数据库、额外 agent 或长期服务，未访问真实
用户数据、供应商或 Windows 凭据管理器，未提交、推送或发布。其他浏览器套件未复跑。
当时正式账号 A→B 的旧 DELETE 隔离及旧 GET/PUT 的其他 HTTP 错误仍未独立覆盖；同页身份刷新、
跨标签页同步、付费测试、真实训练评分、系统凭据生命周期、Tauri 原生保存/异常退出、安装
升级及专家/研究验收无当时新增证据。客户端隔离不证明真实断网、服务端写入未发生、已取消、
回滚或完成，亦不证明真实会话/权限隔离或 JavaScript 堆物理清零。当时小步已验收，整个泳道
仍为 `continue`；当时建议下一会话核对最新计划及源码，选择正式账号 A→B 的旧 DELETE/204
隔离作为独立小步。上述 30/30、7/7/6/6 及耗时仅为历史证据，不充作以下新增场景的通过证明。

**2026-11-26 先前正式账号 A→B 旧 DELETE/204 隔离增量实测（历史记录）**：当时仅在既有正式账号切换参数中
新增 `DELETE/204`，账号组由 7 个增至 8 个业务场景，其余三组及既有 GET/PUT 场景保留。A 读取
配置并输入合成 Key 草稿，经真实危险确认提交删除；默认聚焦取消，打开确认不初始化 CSRF，
明确确认才发送带当前带引号 `If-Match`、CSRF 和幂等头的 DELETE，无正文、无 Content-Type，
不提交 Key 草稿。A 的原 DELETE 保持在途，经生产退出、登录 B 及账号导航，待 B 的独立 GET
完成、配置及模型/Key 草稿稳定，确认原请求没有完成或预先失败后，才向原 `Fetch.requestId`
返回无正文 `204`。按原 `networkId` 确认 `Network.loadingFinished` 且无失败，再观察 650ms；
B 身份、配置、模型/Key 草稿、编辑和按钮状态不变，无旧删除成功提示或 aria-live 播报。
欢迎页、登录页及 B 账号页的隐藏 DOM、全部表单当前值、URL 与存储均无 A 的账号名、配置、
Key、旧错误或保存/删除成功残留；B 的配置、草稿、Key 与合成登录口令不持久化。配置请求
精确为 A 的 GET/DELETE 加 B 的一次 GET；退出复用 A 删除时的 CSRF，B 登录重新初始化匿名
CSRF，同文档导航及完整身份序列检查通过，无自动重读、保存、重删或模型调用。未复现或
声称修复生产缺陷，未修改生产组件、API 客户端、公共驱动、依赖或 package.json 脚本。

测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，四组分别为 **7/8/6/6**
个业务场景，27 个业务场景与四个父测试全部通过，Node test 为 **31/31**，0 失败、0 取消、
0 跳过。四个父测试耗时约 **18.87 / 34.61 / 25.15 / 31.02 秒**，新增场景约 **5.24 秒**；
Node test 总耗时约 **112.38 秒**，不含前置构建，不作为性能提升证据。每组 **90 秒**超时与
**650ms** 观察窗口不变，四组浏览器/短时静态服务/隔离目录清理钩子均通过。随后实际运行
`pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 离线 UI、**130/130** 主题对比度
及 **14/14** 静态页面生成全部通过。

当时仅修改本套件及本文说明，未启动真实后端、数据库、额外 agent 或长期服务，未访问真实
用户数据、供应商或 Windows 凭据管理器，未提交、推送或发布。其他浏览器套件、Rust 检查、
安装包、Tauri 原生保存/异常退出及安装升级当时未复跑；真实训练评分、系统凭据生命周期、
真实供应商及专家/真人研究无当时新增证据。正式账号 A→B 的旧 DELETE `503`/`412`/其他 HTTP
错误或传输失败、旧 GET/PUT 的其他 HTTP 错误、同页身份刷新及跨标签页同步当时仍未覆盖。
客户端隔离不证明服务端删除未发生、已取消、回滚或完成，也不证明真实会话、权限、系统
凭据隔离或 JavaScript 堆物理清零。当时小步已验收，整个泳道仍为 `continue`；当时建议下一
会话先核对最新计划及源码，选择旧 DELETE/503 作为独立小步，不预设生产缺陷。上述 31/31、
7/8/6/6 及耗时仅保留为历史证据，不充作以下新增场景的通过证明。

**2026-11-26 先前正式账号 A→B 旧 DELETE/503 隔离增量实测（历史记录）**：当时仅在既有正式账号切换矩阵中
新增 `DELETE/503`，账号组由 8 个增至 9 个业务场景，其余三组、原八个参数及全部既有断言保留。
合成错误体使用 `SERVICE_UNAVAILABLE`、独立旧删除错误文案、删除专用 requestId 和
`retryable=true`；只扩展错误 requestId 的删除分支，原 GET/PUT 输出不变。A 读取配置并输入
合成 Key 草稿，经真实确认发送无正文、无 Content-Type、带当前带引号 `If-Match`、CSRF 和
幂等头的 DELETE，不提交 Key 草稿。经生产退出、登录 B 与账号导航，B 的独立 GET 完成、配置
及模型/Key 草稿稳定后，确认 A 的单一原 DELETE 未完成或预先失败，才释放旧 `503`。按原
`networkId` 确认 `Network.loadingFinished` 且无失败，再观察 650ms；B 的身份、配置、草稿、
编辑和按钮状态不变，旧错误、确认框、假成功或 aria-live 成功播报未出现。隐藏 DOM/全部表单
当前值/URL/存储残留、完整身份序列、账号缓存与新匿名 CSRF 隔离及同文档导航检查均通过，
配置请求精确为 A 的 GET/DELETE 加 B 的一次 GET，无自动重读、保存、重删或模型调用。
未复现或声称修复生产缺陷，未改生产组件、API 客户端、公共驱动、依赖或 package.json 脚本。

当时测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，四组分别为 **7/9/6/6**
个业务场景，28 个业务场景与四个父测试全部通过，Node test 为 **32/32**，0 失败、0 取消、
0 跳过。四个父测试耗时约 **19.32 / 40.03 / 25.03 / 30.94 秒**，新增场景约 **5.40 秒**；
Node test 总耗时约 **118.06 秒**，不含前置构建，不作为性能提升证据。每组 **90 秒**超时与
**650ms** 观察窗口不变，四组清理钩子均通过。随后实际运行 `pnpm --dir apps/desktop verify`，
lint、类型检查、**95/95** 离线 UI、**130/130** 主题对比度及 **14/14** 静态页面生成全部通过。
当时测试代码通过验证后仅补充本文实测记录，未再改测试代码。

当时仅修改本套件及本文说明，未启动真实后端、数据库、额外 agent 或长期服务，未访问真实
用户数据、供应商或 Windows 凭据管理器，未暂存、提交、推送或发布。其他浏览器套件、Rust、
Tauri 原生保存/异常退出、当前安装包、安装升级和干净机器验收当时未运行；真实训练评分、
系统凭据生命周期、真实供应商及专家/真人研究无当时新增证据。客户端隔离不证明服务端删除
未发生、已取消、回滚或完成，也不证明真实会话、权限、系统凭据隔离或 JavaScript 堆物理清零。
当时正式账号 A→B 的旧 DELETE `412`/其他 HTTP 错误或传输失败、旧 GET/PUT 的其他 HTTP 错误、
同页身份刷新及跨标签页同步仍待覆盖；涉及凭据、付费调用、审批和研究须独立授权及人工验收。
当时小步已验收，整个泳道保持 `continue`；当时建议下一会话先核对最新计划和源码，选择
旧 DELETE/412 冲突隔离作为单独小步，不预设生产缺陷、不放宽时限或削弱断言。上述 32/32、
7/9/6/6 及耗时仅保留为历史证据，不充作本次旧 DELETE/412 增量的通过证明。

**2026-11-26 先前正式账号 A→B 旧 DELETE/412 冲突隔离增量实测**：当时仅在既有正式账号切换矩阵中
新增 `DELETE/412`，账号组由 9 个增至 10 个业务场景，其余三组、原九个参数及全部既有断言保留。
合成错误体使用 `STALE_REVISION`、删除专用文案“合成旧正式账号 A 删除版本冲突，不应影响 B。”、
`requestId=synthetic-obsolete-formal-account-delete-conflict` 和 `retryable=false`；原 PUT/412
保存冲突文案及 requestId、其他 GET/PUT 输出均不变。A 经真实确认发出无正文、无 Content-Type、
带当前带引号 `If-Match`、CSRF 和幂等头的单一原 DELETE；经生产退出和真实表单登录 B，直到
B 的独立 GET 完成、配置及模型/Key 草稿稳定，确认 A 原请求未完成或预先失败后，才向原
`Fetch.requestId` 返回上述冲突。按原 `networkId` 确认 `Network.loadingFinished` 且无失败，
再观察 650ms；B 身份、配置、模型/Key 草稿、编辑及按钮状态不变，无旧冲突、确认框、假成功
或 aria-live 播报。隐藏 DOM、全部表单当前值、URL、存储残留、完整身份与 CSRF 请求序列及
同文档导航检查均通过；配置请求仅 A 的 GET/DELETE 加 B 的一次 GET，无自动重读、重删、
保存、连接测试或模型调用。当时未复现或声称修复生产缺陷，未改生产组件、API 客户端、公共驱动、
依赖或 package.json 脚本。

当时测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，前置生产构建成功，
四组分别为 **7/10/6/6** 个业务场景，29 个业务场景与四个父测试全部通过，Node test 为
**33/33**，0 失败、0 取消、0 跳过。四个父测试耗时约 **18.99 / 45.34 / 24.97 / 31.05 秒**，
新增场景约 **5.32 秒**；Node test 总耗时约 **123.07 秒**，不含前置构建，不作为性能提升证据。
每组 **90 秒**超时与 **650ms** 观察窗口不变。随后独立运行 `pnpm --dir apps/desktop verify`，
lint、类型检查、**95/95** 离线 UI、**130/130** 主题对比度及 **14/14** 静态页面生成全部通过；
`verify` 不包含上述真实 Chrome 套件，两者分别运行。当时测试代码通过验证后仅补充本文实测记录，
未再改测试代码；`node --check` 通过，检查 `.next/account-browser-*` 无残留目录，但未做系统级
进程残留审计。

当时仅修改本套件及本文说明，未启动真实后端、数据库、额外 agent 或长期服务，未访问真实
用户数据、供应商或 Windows 凭据管理器，未暂存、提交、推送或发布。其他浏览器套件、Rust、
Tauri 原生保存/异常退出、当前安装包、安装升级及干净机器验收当时未运行；真实训练评分、
系统凭据生命周期、真实供应商及专家/真人研究无当时新增证据。合成客户端隔离不证明真实
服务端冲突处理、删除未发生、已取消、回滚或完成，也不证明真实会话、权限、系统凭据隔离
或 JavaScript 堆物理清零。当时正式账号 A→B 的旧 DELETE 传输失败/其他 HTTP 错误、旧 GET/PUT
其他 HTTP 错误、同页身份刷新及跨标签页同步仍待覆盖；涉及凭据、付费调用、审批和研究须
独立授权及人工验收。当时小步已验收，整个泳道保持 `continue`；当时建议下一会话先核对最新
计划和源码，选择旧 DELETE 传输失败隔离作为独立小步，不预设生产缺陷，不放宽时限或削弱断言。
上述 33/33、7/10/6/6 及耗时仅保留为历史证据，不充作本次旧 DELETE 传输失败增量的通过证明。

**2026-11-26 先前正式账号 A→B 旧 DELETE 传输失败隔离增量实测**：仅在既有正式账号切换矩阵中
新增 `DELETE/network-error`，账号组由 10 个增至 11 个业务场景，其余三组、原十个参数及全部
既有断言保留。复用现有传输失败分支，不改生产组件、API 客户端、公共浏览器驱动、依赖或
package.json 脚本；未复现或声称修复新的生产缺陷。

A 经真实删除确认发出无正文、无 Content-Type、带当前带引号 `If-Match`、CSRF 和幂等头的
单一原 DELETE，不提交内存 Key 草稿；经生产退出、真实表单登录 B 及账号导航，直到 B 的独立
GET 完成、配置及模型/Key 草稿稳定，确认 A 原请求未完成或预先失败后，才对其原
`Fetch.requestId` 执行 `Fetch.failRequest(ConnectionFailed)`。按原 `networkId` 等待
`Network.loadingFailed`，核对 `net::ERR_CONNECTION_FAILED`、非导航取消且没有
`Network.loadingFinished`，再观察 650ms；B 身份、地址、模型/Key 草稿、编辑及按钮状态保持
不变，无旧网络错误、确认框、假成功或 aria-live 播报。欢迎页、登录页及 B 账号页的隐藏 DOM、
全部表单当前值、URL 和存储残留检查，以及 B 配置/草稿/Key/登录口令不持久化、完整身份与
CSRF 请求序列、同文档导航检查均通过。配置请求仅 A 的 GET/DELETE 加 B 的一次 GET，不用
重发、替代请求、整页重载或导航取消伪造隔离，不自动重读、重删、保存或调用模型。

本次测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，前置生产构建成功，
四组分别为 **7/11/6/6** 个业务场景，30 个业务场景与四个父测试全部通过，Node test 为
**34/34**，0 失败、0 取消、0 跳过。四个父测试耗时约 **19.01 / 50.55 / 25.10 / 30.65 秒**，
新增场景约 **5.39 秒**；Node test 总耗时约 **128.06 秒**，不含前置构建，不作为性能提升证据。
每组 **90 秒**超时与 **650ms** 观察窗口不变，四组清理钩子均通过。随后独立运行
`pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 离线 UI、**130/130** 主题对比度及
**14/14** 静态页面生成全部通过；`verify` 不包含上述真实 Chrome 套件，两者分别运行。
测试代码通过验证后仅补充本文实测记录，未再改测试代码；`node --check` 通过，检查
`.next/account-browser-*` 无残留目录，但未做系统级进程残留审计。前述旧 DELETE/412 的
33/33 与 7/10/6/6 等记录仅为历史证据，不替代本次结果。

本次仅修改本套件及本文说明，未启动真实后端、数据库、额外 agent 或长期服务，未访问真实
用户数据、供应商或 Windows 凭据管理器，未暂存、提交、推送或发布。其他浏览器套件、Rust、
Tauri 原生保存/异常退出、当前安装包、安装升级及干净机器验收本次未运行；真实训练评分、
系统凭据生命周期、真实供应商及专家/真人研究无本次新增证据。合成传输失败不证明真实断网、
服务端删除未发生、已取消、回滚或完成，也不证明真实会话、权限、系统凭据隔离或 JavaScript
堆物理清零。正式账号 A→B 的旧 GET/PUT/DELETE 其他 HTTP 错误、同页身份刷新及跨标签页同步
仍待覆盖；涉及凭据、付费调用、审批和研究须独立授权及人工验收。本小步已验收，整个泳道
保持 `continue`；下一会话先核对最新计划、交接及真实源码，可从尚未覆盖的正式账号旧请求
其他 HTTP 错误中选择单一边界，不重复本次及 DELETE/204、503、412，不预设生产缺陷，
不放宽时限或削弱断言。本会话不继续新增场景。
上述旧 DELETE 传输失败的 34/34、7/11/6/6 及耗时仅保留为历史证据，不替代下面的旧 GET/401 实测。

**2026-11-26 先前正式账号 A→B 旧 GET/401 认证失效隔离增量实测**：仅在既有正式账号切换矩阵中
新增 `GET/401`，账号组由 11 个增至 12 个业务场景，其余三组、原十一个参数及全部既有断言保留。
合成错误体使用 `UNAUTHENTICATED`、专用文案“合成旧正式账号 A 读取认证失效，不应影响 B。”、
`requestId=synthetic-obsolete-formal-account-read-unauthenticated` 和 `retryable=false`，不复用
`503` 错误体。未改生产组件、API 客户端、公共浏览器驱动、依赖或 package.json 脚本；未复现或
声称修复新的生产缺陷。

A 的单一原 GET 保持在途，经生产退出、真实表单登录 B 及账号导航，直到 B 的独立 GET 完成、
配置及模型/Key 草稿稳定，确认 A 原请求未完成或预先失败后，才向其原 `Fetch.requestId`
返回上述 `401`。按原 `networkId` 等待 `Network.loadingFinished` 且无失败，再观察 650ms；
B 身份、地址、模型/Key 草稿、编辑及按钮状态保持不变，无旧认证错误、确认框、假成功或
aria-live 成功播报。隐藏 DOM、全部表单当前值、URL 与存储残留、B 配置/草稿/Key/登录口令
不持久化、完整身份及 CSRF 请求序列和同文档导航检查均通过；配置请求仅 A/B 各一次 GET，
无自动重读、认证写入、保存、删除、连接测试或模型调用，不用重发、替代请求或整页重载伪造迟到。

本次测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，前置生产构建成功，
四组分别为 **7/12/6/6** 个业务场景，31 个业务场景与四个父测试全部通过，Node test 为
**35/35**，0 失败、0 取消、0 跳过。四个父测试耗时约 **19.05 / 54.05 / 25.33 / 30.64 秒**，
新增场景约 **3.19 秒**；Node test 总耗时约 **131.80 秒**，不含前置构建，不作为性能提升证据。
每组 **90 秒**超时与 **650ms** 观察窗口不变。随后独立运行 `pnpm --dir apps/desktop verify`，
lint、类型检查、**95/95** 离线 UI、**130/130** 主题对比度及 **14/14** 静态页面生成全部通过；
`verify` 不包含上述真实 Chrome 套件，两者分别运行。测试代码通过验证后仅补充本文实测记录，
未再改测试代码；`node --check` 通过，检查 `.next/account-browser-*` 无残留目录，但未做系统级
进程残留审计。

本次仅修改本套件及本文说明，未启动真实后端、数据库、额外 agent 或长期服务，未访问真实
用户数据、供应商或 Windows 凭据管理器，未暂存、提交、推送或发布。旧 `401` 会经过现有客户端
的 `UNAUTHENTICATED` 清理 CSRF 分支，但本场景中 B 登录后未初始化新的写操作 CSRF 缓存，
因此只证明合成 API 边界下的页面与草稿隔离，不证明 B 的已缓存 CSRF 或后续写操作隔离，也不
证明真实服务端会话、权限、系统凭据隔离或 JavaScript 堆物理清零。其他浏览器套件、Rust、
Tauri 原生保存/异常退出、安装升级及干净机器验收本次未运行；真实训练评分、供应商、系统凭据
生命周期及专家/真人研究无本次新增证据，涉及凭据、付费调用、审批或研究须独立授权及人工验收。
本小步已验收，整个泳道保持 `continue`；下一会话先核对最新计划、交接与源码，再从旧 PUT/DELETE
尚未覆盖的认证或 CSRF HTTP 错误中选一个独立边界，不重复本次 GET/401 及既有成功、503、412、
传输失败场景，不预设生产缺陷。如扩展到 B 后续写操作或已缓存 CSRF，须另立场景并独立实测，
不能继承本次隔离结论。本会话不继续新增场景。
上述 GET/401 的 35/35、7/12/6/6 及耗时为历史记录，不替代下面的 PUT/401 历史实测或 DELETE/401 历史实测。

**2026-11-26 先前正式账号 A→B 旧 PUT/401 认证失效隔离增量实测**：仅在既有矩阵中新增
`PUT/401`，账号组由 12 个增至 13 个业务场景，其余三组、原十二个参数及全部既有断言保留。
旧保存错误体使用 `UNAUTHENTICATED`、专用文案“合成旧正式账号 A 保存认证失效，不应影响 B。”、
`requestId=synthetic-obsolete-formal-account-save-unauthenticated` 和 `retryable=false`；既有
GET/401 的读取文案及 requestId 保持不变，不复用 `503` 错误体。同步当前覆盖清单与分组计数，
修正命令表过期的 30 场景数字，历史实测数字保留。未改生产组件、API 客户端、公共驱动、依赖
或脚本入口；本步补充回归证据，未复现或声称修复生产缺陷。

A 的显式原 PUT 在途，经生产退出、真实表单登录 B 及账号导航，直到 B 的独立 GET 完成、配置
与模型/Key 草稿稳定；确认 A 原请求未完成或预先失败，才返回旧保存 `401`。按原 `networkId`
等待 `Network.loadingFinished` 且无失败，再观察 650ms。B 身份、地址、模型/Key 草稿、编辑与
按钮状态不变，无旧认证错误、确认框、假成功或 aria-live 成功播报；隐藏 DOM、表单、URL、
存储残留、B 配置/草稿/Key/口令不持久化及同文档导航检查均通过。配置请求仅 A 的 GET/PUT 加
B 的一次 GET，完整身份请求序列、保存 CSRF/幂等头、退出复用 A 缓存及登录前重新初始化匿名
CSRF 均受检查，无自动重读、认证写入、保存、删除、连接测试或模型调用。

测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，前置生产构建成功，
四组 **7/13/6/6** 共 32 个业务场景及四个父测试全部通过，Node test **36/36**，0 失败、0 取消、
0 跳过。四个父测试约 **18.91 / 58.40 / 24.92 / 30.81 秒**，新增 PUT/401 约 **4.70 秒**，
Node test 总耗时约 **135.74 秒**（不含构建），不作为性能提升证据。每组 **90 秒**上限与
**650ms** 观察不变。随后独立运行 `pnpm --dir apps/desktop verify`，lint、类型检查、
**95/95** 离线 UI、**130/130** 对比度与 **14/14** 静态页面生成全部通过；`verify` 不含浏览器套件。
以上通过后只补充本文记录，未再改测试代码。`node --check` 与 Windows CRLF 空白检查通过；
检查 `.next/account-browser-*` 无残留目录，未做系统级进程残留审计。本步无中途测试失败。

本次只修改本文与 BYOK 浏览器测试，未暂存、提交、推送或发布，未启动真实后端、数据库、额外
agent 或长期服务，未访问真实用户数据、供应商或系统凭据。旧 `401` 会经过客户端清理 CSRF
分支，但 B 登录后未初始化自己的写操作 CSRF，因此不证明 B 已缓存 CSRF 或后续写操作隔离；
也不证明 A 的真实保存已取消、回滚、未发生或完成，或真实会话、权限、系统凭据隔离及 JavaScript
堆物理清零。其他浏览器套件、Rust、Tauri 原生保存/异常退出、安装升级及干净机器未重跑；
真实 Actor/Judge、供应商、凭据生命周期及专家/真人研究无新增验收证据。

本小步完成，整体泳道仍为 `continue`，不再扩展。下一会话核对最新计划、交接及源码后，可从
旧 DELETE 尚未覆盖的认证错误或旧 PUT/DELETE 的 CSRF HTTP 错误中选择一个独立边界，不重复
既有 GET/401、PUT/401、成功、503、412 或传输失败，不预设生产缺陷。若验证 B 自己的已缓存
CSRF 或后续写操作，须另立场景并独立实测；真实凭据、付费调用、审批与研究仍需独立授权及
人工证据，不能继承本步结论。

上述 PUT/401 的 36/36、7/13/6/6 及耗时保留为历史证据，不替代下面的 DELETE/401 历史实测。

**先前正式账号 A→B 旧 DELETE/401 认证失效隔离增量实测（历史记录）**：仅在既有矩阵中新增
`DELETE/401`，账号组由 13 个增至 14 个业务场景，其余三组、原十三个参数及全部既有断言保留。
旧删除错误体使用 `UNAUTHENTICATED`、专用文案“合成旧正式账号 A 删除认证失效，不应影响 B。”、
`requestId=synthetic-obsolete-formal-account-delete-unauthenticated` 与 `retryable=false`；
既有 GET/401 和 PUT/401 的文案及 requestId 不变，不复用 `503` 错误体。同步当前覆盖清单、
命令表与分组计数，保留历史实测数字。仅修改本文及 BYOK 浏览器测试，未改生产组件、API 客户端、
公共驱动、依赖或脚本入口；补充回归证据，不声称复现或修复新的生产缺陷。

A 读取已有配置并输入合成 Key 草稿，真实打开删除确认框；默认聚焦取消，打开确认不初始化
CSRF，明确确认才发送无正文、无 Content-Type、带当前带引号 If-Match、CSRF 和幂等头的
DELETE，不提交 Key 草稿。保留 A 的单一原 DELETE，经生产退出、真实表单登录 B 与账号导航，
直到 B 的独立 GET 完成、配置与模型/Key 草稿稳定，确认原请求未完成或预先失败后，才向原
`Fetch.requestId` 返回上述 `401`；按原 `networkId` 等待 `Network.loadingFinished` 且无失败，
再观察 650ms。B 身份、地址、模型/Key 草稿、编辑及按钮状态不变，无旧认证错误、确认框、
假成功或 aria-live 播报；欢迎页、登录页及 B 页的隐藏 DOM、表单当前值、URL、浏览器存储
残留和 B 配置/草稿/Key/口令不持久化检查均通过。同文档导航的 `performance.timeOrigin`
不变，完整身份请求序列、退出复用 A 的 CSRF 及登录前重新初始化匿名 CSRF 均受检查；配置
请求精确为 A 的 GET/DELETE 加 B 的一次 GET，无自动重读、认证写入、保存、重删或模型调用。

测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，前置生产构建成功，
四组 **7/14/6/6** 共 33 个业务场景及四个父测试全部通过，Node test **37/37**，0 失败、
0 取消、0 跳过。四个父测试约 **18.76 / 63.83 / 25.24 / 30.70 秒**，新增 DELETE/401 约
**5.27 秒**，Node test 总耗时约 **141.28 秒**（不含构建），不作为性能提升证据。每组
**90 秒**上限及 **650ms** 观察不变。随后独立运行 `pnpm --dir apps/desktop verify`，lint、
类型检查、**95/95** 离线 UI、**130/130** 对比度及 **14/14** 静态页面生成全部通过；
`verify` 不含浏览器套件。以上通过后只补充本文记录，未再改测试代码。本轮无中途测试失败。
验证命令的 TEMP/TMP/TMPDIR 均指向 `apps/desktop/.next/` 下各自新建的专用临时目录，命令
结束后已清理；浏览器各组仍沿用公共驱动自己的隔离目录及关闭/清理断言。

本轮未启动真实后端、数据库、额外 agent 或长期服务，未访问真实用户数据、供应商或系统凭据，
未暂存、提交、推送或发布。旧 `401` 经过现有客户端清理 CSRF 分支，但 B 登录后没有初始化
自己的写操作 CSRF，因此只证明 Chrome/CDP 合成 API 下的页面与草稿隔离，不证明 B 已缓存
CSRF 或后续写操作隔离；也不证明 A 的真实删除已取消、回滚、未发生或完成，或真实服务端
会话、权限、系统凭据隔离及 JavaScript 堆物理清零。其他浏览器套件、Rust、Tauri 原生保存/
异常退出、安装升级及干净机器未重跑；真实 Actor/Judge、供应商、凭据生命周期及专家/真人
研究没有本次新增验收证据，涉及凭据、付费调用、审批和研究仍需独立授权或人工证据。

本小步已验收，整体泳道保持 `continue`，本会话不再扩展。下一会话核对最新计划、交接和真实
源码后，可从旧 PUT/DELETE 尚未覆盖的 `CSRF_TOKEN_INVALID` HTTP 错误中选择一个独立边界，
先核实实际契约，不重复 GET/401、PUT/401、DELETE/401、成功、503、412 或传输失败，不预设
生产缺陷，不放宽超时或削弱断言。若涉及 B 自己的已缓存 CSRF 或后续写操作，须另立场景并
独立实测，不得继承本轮界面和草稿隔离结论。

上述 DELETE/401 的 37/37、7/14/6/6 及耗时保留为历史证据，不替代下面的 PUT/403 历史实测。

**先前正式账号 A→B 旧 PUT/403 CSRF 失效隔离增量实测（历史记录）**：只新增一个 `PUT/403` 参数，账号组
由 14 增至 15 个业务场景，其余三组、原十四个参数及全部既有断言保留。先核对 OpenAPI 的
PUT/403 契约、后端 `CSRF_TOKEN_INVALID → 403` 映射及现有客户端清理 CSRF 分支；旧保存错误体
使用 `CSRF_TOKEN_INVALID`、专用文案“合成旧正式账号 A 保存 CSRF 失效，不应影响 B。”、
`requestId=synthetic-obsolete-formal-account-save-csrf-invalid` 与 `retryable=false`，不复用
401、412 或 503 错误体。仅修改本套件及本文，未改生产组件、API 客户端、公共驱动、依赖或入口；
未复现或声称修复新的生产缺陷。

保留 A 的原 PUT 在途，经生产退出、登录 B 与账号导航，B 的独立 GET、配置及模型/Key 草稿先
稳定，再释放旧保存 403；按原 `networkId` 等待 `Network.loadingFinished`，确认无失败并观察
650ms 后复验。B 身份、地址、模型/Key 草稿、编辑与按钮状态不变，无旧错误、确认框、假成功或
成功播报；同文档导航、完整身份请求、CSRF/幂等头、DOM/表单/URL/存储残留与不持久化检查均通过。
配置请求严格为 A 的 GET/PUT 加 B 的一次 GET，无自动重读、认证写入、保存、删除或连接测试。

测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，前置生产构建通过；四组
**7/15/6/6** 共 34 个业务场景加四个父测试 **38/38** 通过，0 失败、0 取消、0 跳过。四个父测试
约 **18.84 / 69.28 / 25.27 / 31.03 秒**，新增 PUT/403 约 **4.71 秒**，Node test 总耗时约
**147.16 秒**（不含构建）；不作为性能改进证据。每组 **90 秒**上限与 **650ms** 观察不变。
随后独立运行 `pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 离线 UI、**130/130**
对比度及 **14/14** 静态页面生成全部通过；`verify` 不包含浏览器套件。通过后仅更新本文，未再
改测试代码，本步无中途测试失败。验证命令的 TEMP/TMP/TMPDIR 指向 `apps/desktop/.next/` 内
各自新建的专用临时目录，命令退出时清理；各浏览器组保留原有关闭与清理断言。

旧 403 经过现有客户端清理 CSRF 分支，但 B 登录后没有初始化自己的写操作 CSRF；本步只证明
Chrome/CDP 合成 API 下的页面与草稿隔离，不证明 B 已缓存 CSRF 或后续写操作隔离，也不证明
A 的真实保存结果、真实会话、权限、系统凭据隔离或 JavaScript 堆物理清零。其他浏览器套件、
Rust、Tauri 原生保存/异常退出、安装升级和干净机器未重跑；真实 Actor/Judge、供应商、凭据
生命周期及专家/真人研究仍需独立授权、验收或人工证据。未访问真实用户数据、后端、业务数据库、
供应商或系统凭据，未启动额外 agent 或长期服务，未暂存、提交、推送、发布或对外发送消息。

本小步完成，整体泳道仍为 `continue`，本会话不再扩展。下一会话先核对最新计划、交接及源码，
可优先核对旧 DELETE 的 `403 CSRF_TOKEN_INVALID` 独立边界；该场景本步未新增或实测，不预设
生产缺陷。须使用删除专用文案及 requestId，不能复用本次保存错误；保留全部断言、90 秒预算和
650ms 观察，不重复已覆盖参数。B 已缓存 CSRF 或后续写操作须另立场景，不得继承本步结论。

上述 PUT/403 的 38/38、7/15/6/6 及耗时保留为历史证据，不替代下面的 DELETE/403 本轮实测。

**本轮正式账号 A→B 旧 DELETE/403 CSRF 失效隔离增量实测**：只新增一个 `DELETE/403` 参数，账号组
由 15 增至 16 个业务场景；其余三组、原十五个参数及全部既有断言保留。先核对 OpenAPI 的
DELETE/403 契约、后端 `CSRF_TOKEN_INVALID → 403` 映射及客户端清理 CSRF 分支。旧删除错误体
使用 `CSRF_TOKEN_INVALID`、专用文案“合成旧正式账号 A 删除 CSRF 失效，不应影响 B。”、
`requestId=synthetic-obsolete-formal-account-delete-csrf-invalid` 与 `retryable=false`；原 PUT/403
的文案和 requestId 不变。未改生产组件、API 客户端、公共浏览器驱动、依赖或脚本入口；本步补充
回归证据，不声称复现或修复新的生产缺陷。

A 输入合成 Key 草稿后真实打开删除确认框，明确确认才发送无正文、无 Content-Type、带当前
带引号 If-Match、CSRF 和幂等头的原 DELETE。经生产退出、真实表单登录 B 与账号导航，直到 B 的
独立 GET 完成、配置及模型/Key 草稿稳定，确认 A 原请求既未完成也未预先失败后，才释放旧删除
403；按原 networkId 等待 Network.loadingFinished 且无失败，再观察 650ms。B 身份、配置、模型/Key
草稿、编辑和按钮状态不变，无旧错误、确认框、假成功或 aria-live 播报；完整身份请求、同文档
导航及 DOM/表单/URL/存储检查均通过。配置请求精确为 A 的 GET/DELETE 加 B 的一次 GET；释放迟到
响应后无自动重读、重删、认证写入、保存、连接测试或模型调用。

测试代码定稿后实际运行 `pnpm --dir apps/desktop test:browser:byok`，前置生产构建通过；四组
**7/16/6/6** 共 35 个业务场景加四个父测试 **39/39** 通过，0 失败、0 取消、0 跳过。四个父测试
约 **19.23 / 74.32 / 25.40 / 31.22 秒**，新增 DELETE/403 约 **5.28 秒**，Node test 总耗时约
**152.90 秒**（不含构建），不作为性能改进证据。每组 **90 秒**上限与 **650ms** 观察不变。
随后独立运行 `pnpm --dir apps/desktop verify`，lint、类型检查、**95/95** 离线 UI、**130/130**
对比度及 **14/14** 静态页面生成全部通过；`verify` 不包含浏览器套件。通过后仅更新本文，未再
改测试代码，本步无中途测试失败。验证命令的 TEMP/TMP/TMPDIR 指向 `apps/desktop/.next/` 内各自
新建的专用临时目录，命令退出时清理；各浏览器组保留原有关闭与清理断言。

旧 403 经过客户端清理 CSRF 分支，但 B 登录后未初始化自己的写操作 CSRF；本步只证明 Chrome/CDP
合成 API 下的页面与草稿隔离，不证明 B 已缓存 CSRF 或后续写操作隔离，也不证明 A 的真实删除
结果、真实会话、权限、系统凭据隔离或 JavaScript 堆物理清零。其他浏览器套件、Rust、Tauri 原生
保存/异常退出、安装升级及干净机器未重跑；真实 Actor/Judge、供应商、凭据生命周期和专家/真人
研究仍须独立授权、验收或人工证据。未访问真实用户数据、后端、业务数据库、供应商或系统凭据，
未启动额外 agent 或长期服务，未暂存、提交、推送、发布或对外发送消息。

本小步完成，整体泳道保持 `continue`，本会话不再扩展。下一会话先核对最新计划、交接与源码；
现有只读 B 的迟到 401 和 PUT/DELETE 403 已有覆盖，不要重复增加相同参数。可优先另立一个 B
明确初始化自己的 CSRF 后旧错误才迟到、随后 B 主动写入的场景，检查客户端缓存恢复与请求序列；
须独立设计 B 的合成 CSRF/写操作边界，不能直接放宽现有只允许 B 读取的断言，也不能继承本步
对后续写操作的结论。若转向 Tauri 原生保存或异常恢复，先核对现有源码与本地可用验证条件，
未经真实操作不得记为原生验收；凭据、付费调用、审批及研究事项继续记录为人工阻塞。

## 设计令牌落地

`src/styles/globals.css` 分两层（design.md §7）：

1. **运行时语义层 `--cs-*`**（`:root` 浅色 / `:root[data-theme="dark"]` 深色 /
   `@media (prefers-color-scheme: dark)` 跟随系统）——唯一事实来源；
2. **Tailwind 主题层**：`@theme inline` 承接随主题变化的颜色与阴影（工具类直接指向
   `var(--cs-*)`，主题切换即时生效），`@theme` 承接静态的字体 / 字号 / 字重 / 行高 /
   间距 / 圆角 / 布局尺寸 / 断点。

相对 design.md §7.1 的唯一增量：新增 `--cs-border-strong-hover`
（浅 `#5F6B80` / 深 `#6E819E`），取值来自 design.md §4.4「控件 hover 边框加深至」一行，
单独成令牌是为了满足「组件样式不得硬编码任何色值」。

## 认证流与路由守卫

| 页面 | 路径 | 来源 |
| --- | --- | --- |
| 欢迎 | `/welcome`（`/` 同内容） | `WelcomeView.vue`（注册入口文案改「注册」） |
| 注册 | `/register` | `RegisterView.vue`（**无邀请码字段、无演示邀请码填充按钮**） |
| 登录 | `/login` | `LoginView.vue`（注册链接文案改「注册」） |
| 访客 | `/guest` | `GuestView.vue`（创建后接 ConsentGate） |
| 404 | 任意未匹配路径 | `NotFoundView.vue` |

- **路由守卫**：`src/components/shell/AuthGuard.tsx`（布局级）。`output:'export'` 下没有
  服务端中间件，因此守卫在客户端 hydration 后执行，语义与参考项目的
  `router.beforeEach` 一致：未登录访问受保护页 → `/login?redirect=<原路径>`；
  已登录访问认证页 → `/catalog`。受保护页在会话解析完成前显示加载态，公开页直接渲染
  （静态 HTML 一定含真实内容，qa 可直接断言锚点）。
- **同意门**：`src/components/domain/ConsentGate.tsx`，按钮文案以「同意「…」」开头
  （qa 依赖的流程顺序）。
- **路由 meta 标题**：各页目录下的 `layout.tsx` 导出 `metadata.title`
  （对应参考项目 `router/index.ts` 的 `meta.title`；注册页标题为「注册」而非「邀请注册」）。
- 登录页的 `redirect` 查询参数在提交时从 `window.location.search` 读取，刻意不用
  `useSearchParams()`——那会迫使整页包进 Suspense，静态 HTML 里只剩 fallback。

## 数据层（api-layer）

移植自参考项目（Vue 版学生端，已下线）的纯 TS 数据层，1:1 保留契约行为；按 t14 更新后的
`contracts/` 裁剪（注册入参只有 `handle` + `password`，无邀请码；`ErrorCode` 已无
`INVITE_CODE_INVALID`）。

| 模块 | 职责 |
| --- | --- |
| `api/client.ts` | fetch 客户端：cookie 会话、CSRF（写操作回带 `X-CSRF-Token`）、`Idempotency-Key`、`If-Match`、`Retry-After`、统一错误体 → `ApiError` |
| `lib/mock/db.ts` | 浏览器内状态机（localStorage 持久化）；**直读** `contracts/fixtures/c01-release-pack.json` 与 `report-receipt-sample.json` |
| `lib/mock/handlers.ts` | 按 OpenAPI 语义逐端点实现（状态码 / 错误码 / 幂等 / CSRF / 同意校验 / 所有权 404） |
| `lib/mock/index.ts` | 调度器 + Worker 定时器（轮次完成、评分完成；按持久化 `readyAt` 重新武装） |
| `stores/auth.ts` | 认证单例 + `useAuth()`；`register(handle, password)` |
| `hooks/usePolling.ts` | 1–2s 起步退避到 5s；尊重 `Retry-After`；隐藏标签页暂停；终态即停 |
| `utils/` | 错误码指引、码点切分（证据高亮定位）、时间展示、幂等键 |

**CSRF 语义与服务端同构**：token 绑定当前会话令牌，注册 / 登录 / 访客 / 注销都会轮换
会话令牌，客户端在四个认证动作后 `resetCsrf()`；`UNAUTHENTICATED` /
`CSRF_TOKEN_INVALID` 兜底自愈。因此「忘重置 CSRF」这类回归在 mock 模式也能被抓到。

**mock 演示开关**（localStorage，均为一次性生效、用后即清；只影响 mock，不进产品逻辑）：

| 键 | 值 | 效果 |
| --- | --- | --- |
| `career-sim.mock.speed` | `fast` | 等待时长压到 0.2 倍（轮次 300ms / 评分 900ms），走查提速 |
| `career-sim.mock.scorefail` | `1` | 下一次评分走 `SCORE_FAILED`，用于走查重试评分分支 |
| `career-sim.mock.fallback` | `1` | 下一轮改用当前阶段的预审固定追问，并如实标记 `roleMode=script_fallback`（练习页「固定话术」徽标的数据来源） |

> 终态阶段主线探针用尽后，mock 会**自然**降级到固定追问，因此「固定话术」徽标在正常
> 6 轮走查里也会出现；演示开关只是为了让降级发生在指定轮次。

**mock 与真实后端的差异（如实记录）**：口令明文存 localStorage（真实后端 Argon2id
只存哈希）；「会话 cookie」用 `X-Mock-Session` 头模拟（真实为 HttpOnly / Secure /
SameSite=Lax）；评分由脚本确定性生成（等级取自 golden 样例，证据锚定到当次作答第一个
句段），真实后端由独立 judge 流水线两次复采样产出；语音链路未实现（`modality=voice`
返回 422）。

### 桌面模式解析

`src/lib/settings.ts` 是全应用**唯一**的设置存储（localStorage 键
`career-sim.desktop.settings`，含版本号；t4 的旧结构因缺版本号被自动丢弃，不会留下
两套并行键）。它同时是 `api/client.ts` 读取模式与基址的唯一入口。

| 场景 | 模式 | 基址 |
| --- | --- | --- |
| Tauri 壳内（`isTauriShell()`） | `live`（默认） | 同源相对 `/api/v1`——后端在同源端口同时服务 UI 与 API，cookie / CSRF 原生可用 |
| 浏览器开发 | `mock`（默认） | 空（不发网络请求，走 `src/lib/mock/`） |
| 任意场景下用户在设置中覆盖 | 覆盖值 | `live` 可填自定义基址（dev 代理 / 直连） |

导出的调用面与 t4 的 `app-settings.ts` 完全一致（`useSettings` / `getSettings` /
`updateSettings` / `subscribeSettings` / `bootstrapSettings` / `applyTheme` /
`ThemePreference`），因此 `AppShell` 与账号页无需改动即切换到统一存储。

### 生成 / 重新生成类型

```bash
pnpm gen:types   # npx openapi-typescript 7 → src/types/api.ts（源：contracts/openapi/v1.json）
```

`tsconfig.json` 的 `include` 覆盖 `../../contracts/fixtures/*.json`（composite 项目要求
被导入的文件出现在 include 中）；`next.config.ts` 的 `turbopack.root` 指向仓库根，
让 mock 的 fixture 相对导入能越过 `apps/desktop` 边界。

## 无障碍与语义锚点（qa 回归依赖）

| 锚点 | 位置 |
| --- | --- |
| `main#main` 地标 | `AppShell` |
| `textarea#answer` / `#answer-counter` | `AnswerComposer`（码点计数，≥90% 变色 + 文字双通道） |
| `mark.evidence-mark` | `EvidenceMark`（暖底 + 深赭字 + 2px 下划线 + 「证据」pill） |
| `figure` + `figcaption` + `details` 等价表 | `ChartContainer`（caption 含「等价数据」） |
| 关键按钮文案 | 「开始文字练习」「提交封存并评分」「同意「训练告知与文本外发说明」」 |
| skip-link | shell 第一个可聚焦元素，`href="#main"` |
| aria-live | 全局 polite + assertive 容器，只播终态与阶段变化 |
| 服务端 `allowedActions` | 练习页按钮权限的唯一来源，不从本地计数推断 |

## 图表（echarts）

`echarts` 6.1 已接入，**运行时动态 `import("echarts")`**（不用 `next/dynamic` 的
`ssr:false`，静态导出更稳）：首屏不加载，bundle 单独拆包（实测 1.09 MB 独立 chunk，
各页静态 HTML 均不预载它），组件卸载时 `dispose()`。

| 模块 | 职责 |
| --- | --- |
| `charts/useEcharts.ts` | 挂载 / 重建 / 销毁；**颜色运行时读 `--cs-chart-*`**（主题切换后重建，源码零十六进制）；reduced-motion 下关动画 |
| `charts/ChartCanvas.tsx` | 画布区 + 加载骨架（含可见「正在加载图表」文字）与失败兜底（「图表没能加载出来」+ 引导去等价表） |
| `charts/DimensionRadar.tsx` | 报告页六维雷达：序列色 18% 填充 + 2px 描边；**未观察到的维度给 null 留缺口，不画成 0**；单序列，不虚构基线 |
| `charts/TrendChart.tsx` | 成长页综合分折线：多序列按 `--cs-chart-1..4` 取色 + 图例文字；null 值不连线 |

成长图画的是**综合分**：6 个维度只有 4 个序列色（design.md §1.8），6 条线必然重复色相，
维度级数据全部进等价数据表（`维度 × 各测量点`），不靠颜色区分。

每个图都在 `ChartContainer` 里：`<figure>` + `role="img"` + `aria-label`（一句中文结论）
+ `<figcaption>` + `<details>`「查看等价数据表」（A13）。**图表加载失败不影响阅读**——
等价表始终提供完整同源数据。

## 本地服务信息（桌面壳）

`lib/runtime-info.ts` 读取 Tauri 注入的 `window.__CAREER_SIM_RUNTIME__`
（`{ port, pgPort, firstRun, version, logPath }`，来自 `<数据目录>/runtime.json`），
并订阅 `career-sim:runtime` 事件——静态导出每次导航都重新加载文档，注入可能晚于挂载。
账号页据此展示端口 / 数据库端口 / 版本 / 日志目录；浏览器开发环境没有该全局，卡片不渲染。

## 验证状态

| 门 | 结果 |
| --- | --- |
| `pnpm lint` | ✅ 0 error / 0 warning |
| `pnpm typecheck` | ✅ 通过 |
| `pnpm check:contrast` | ✅ 浅 65 + 深 65 = 130 对，0 失败 |
| `pnpm build` | ✅ `out/` 产物，13 路由全静态 |
| `pnpm verify` | ✅ 退出码 0 |

对比度自检：浅色 65 对 + 深色 65 对 = 130 对全部达标，0 失败；同时断言深色两处声明
零分歧、浅深变量名集合一致。

**t5 一次性自检（TEMP 内运行，未入仓）**：`tsc` 把 `src/` 编译到 TEMP 后跑三层无头
断言，**111/111 通过**：

- **A · mock 域层 79 项**：注册（开放、无邀请码、重复 handle 409、幂等重放 / 冲突）→
  登录 / 访客 / 登出 → 同意（四项、retention）→ 目录 / 详情（无隐藏字段、不泄露判据）
  → 建会话（同意门 / 版本锁 / modality 校验）→ 6 轮作答（428 / 412 / 422 / TURN_PENDING /
  上限收回 create_turn / 阶段推进 / 句段码点一致）→ 提交 → 异步评分 → 报告
  （quality=complete、综合分与维度分复算、未观察不给 0、证据码点锚定、导出脱敏）→
  历史 / 进度（只收 complete、推荐、熟悉效应 notice）→ 跨主体 404 → 放弃 → 删除 →
  评分失败与重试。含「会话轮换后旧 CSRF 立即 403」负面对照。
- **B · 客户端层 12 项**：经真实 `api` 对象驱动 mock——注册后直接写操作成功
  （`resetCsrf` 生效）、失效 CSRF 负面对照 403、提交封存、登录轮换后 CSRF 自愈、
  访客、登出 401、重复 handle 409。
- **C · 模式解析 15 项**：壳内 live + 同源 `/api/v1`、浏览器 mock + 空基址、
  设置覆盖与持久化、重新加载后仍生效、主题落到 `data-theme`、全应用只有一个存储键。

**t6 认证页人工走查（`pnpm dev`，mock 模式，127.0.0.1:5310）**：

| 路径 | HTTP | 走查结果 |
| --- | --- | --- |
| `/welcome` | 200 | 三入口齐全（注册 / 登录 / 以访客身份开始）；「开始前你需要知道」五条边界说明；`main#main` 与 skip-link 均在 SSR HTML 中；无邀请码字样 |
| `/register` | 200 | 标题「注册 · 雏雁计划」；仅 `handle` + `password` 两个字段；**无邀请码字段、无「填入演示邀请码」按钮**；「注册并进入目录」+「已有账号，去登录」 |
| `/login` | 200 | `login-handle` / `login-password`；注册链接文案「注册」；「不想登录？」访客引导 |
| `/guest` | 200 | `guest-alias` 化名字段；24 小时边界说明；「创建访客会话并开始」 |
| `/catalog`（未登录） | 200 | 守卫加载态「正在读取登录状态…」， hydration 后跳 `/login?redirect=%2Fcatalog` |
| `/not-a-page` | 404 | `not-found.tsx` 渲染「回到任务目录」+「返回上一页」 |

`ConsentGate` 的「同意「…」」文案已确认在客户端产物中（创建访客会话后才挂载）。
`aria-invalid` / `aria-describedby` 由 `Field.tsx` 在 `error` prop 非空时自动挂上
（注册页校验失败与 `HANDLE_TAKEN` / `VALIDATION_FAILED` 错误码映射均走该路径）。

**t7 练习主流程三页无头走查（TEMP 内运行，未入仓）**：把 `src/` 编译成 CommonJS 后用
**真实 `api` 客户端对象**驱动 mock，**50/50 通过**：

- **A · 目录 / 详情 8 项**：注册开放 → 同意 → 目录四要素（角色 / 目标 / 预计时间 /
  输入方式）→ 详情**不含** `hiddenReferences` / `fallbackProbes` / `endRules` / `probes`
  （隐藏判据与标准答案不进详情响应），含角色 / 目标 / 阶段 / 公开约束。
- **B · 建会话 → 6 轮 15 项**：每轮 202 → 轮询到 `COMPLETE` → 阶段推进
  `impact_ack → deadline_probe → options_compare → next_update`；第 3 轮经演示开关走
  预审固定追问并标记 `script_fallback`；第 6 轮主线探针用尽后**自然**降级；
  6 轮后服务端收回 `create_turn`，再建轮次 409 `SUBMIT_NOT_ALLOWED`。
- **C · 提交 → 等待 → 报告 7 项**：提交 202 → `SUBMITTED` 且 `report.available=false`
  （评分等待态）→ 轮询到 `REPORT_READY` → 终态 `allowedActions` 只读 → 报告
  quality=complete / 综合分 80 / 未观察不给 0 / 证据按码点锚定。
- **E · 契约错误体 8 项**：403 `CONSENT_REQUIRED`、404 `RESOURCE_NOT_FOUND`、
  409 `RELEASE_CHANGED` / `SCENARIO_UNAVAILABLE` / `TURN_PENDING` / `SUBMIT_NOT_ALLOWED`、
  412 `STALE_REVISION`、428 `IF_MATCH_REQUIRED`、422 `TEXT_TOO_LONG`。
- **F · 纯函数 8 项**：码点计数器阈值（1349 normal / 1350 near / 1500 over / 1501 over）、
  代理对按 1 码点计、关键错误码均有中文指引。
- **G · 刷新恢复 4 项**：清空 require 缓存重新加载客户端后，会话令牌仍在、读到同一会话
  终态、阶段以服务端为准、6/6 轮且不再接受新轮次。

> 练习页 DOM 层锚点（`textarea#answer` / `#answer-counter` / 「开始文字练习」 /
> 「提交封存并评分」）已由 `pnpm build` 产物 grep 确认在客户端包中；页面本身是
> Suspense + 客户端渲染，静态 HTML 只含 shell 与骨架（与 t4/t5 一致）。

**t8 报告/历史/成长/账号无头走查（TEMP 内运行，未入仓）**：同样以真实 `api` 客户端
驱动 mock，**32/32 通过**：

- **R · 报告证据定位 6 项**：10 条带证据的指标全部能按 `[startCp, endCp)` **切回当次会话
  的作答原文**（`quote === sliceByCodepoints(原文)`），片段 ≤120 码点，utteranceId 只引用
  本次作答；未观察到的指标不渲染等级、not_observed 维度 `score === null`；维度分不为 0；
  脱敏导出带 `deidentified` 与 excludes。
- **P · 成长曲线 8 项**：两轮同口径 complete 报告 → 1 条序列 2 个测量点、比较键一致、
  有基线、推荐/不可比在场、维度分 null 不补 0、维度明细表列数与维度数一致。
- **H · 历史删除确认流 7 项**：删除返回 202 进入 `DELETING` → 立即从列表消失 → 再读 404；
  跨主体删除同样 404（不暴露存在性）且没有真删掉别人的会话。
- **S · 模式切换覆盖与持久化 7 项**：覆盖 live + 自定义基址立即生效、默认基址为同源
  `/api/v1`、写入唯一存储键（`version:2`）、重启后仍按覆盖值连接、切回 mock 基址为空、
  全应用只有一个设置键、跑完还原初始模式。
- **T · 本地服务信息 4 项**：无注入返回 null；注入 `__CAREER_SIM_RUNTIME__` 后读到
  端口/版本/日志路径；订阅在注入晚到时补一次回调；退订后不再回调。
