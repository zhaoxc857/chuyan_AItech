# services/platform/packaging — 桌面随附后端（Tauri sidecar）

把 FastAPI 后端与内嵌 PostgreSQL 打成**可被 Tauri 安装包收编**的随附物：

```text
packaging/
├── career-sim.spec        PyInstaller 声明（datas / hiddenimports / excludes）
├── build.py               构建入口：pyinstaller + 顶层资源同步 + 收编 PG + --check-freshness
├── fetch-postgres.py      下载 + sha256 校验 + 抽取 PostgreSQL 16.4 Windows 二进制
├── README.md              本文件
├── cache/                 下载的 zip（gitignore）
├── build/                 PyInstaller 工作目录（gitignore）
└── dist/
    ├── postgres/pgsql/    PG 16.4 二进制（bin/share/lib，无 doc/include）
    └── career-sim/        冻结产物（onedir，顶层同步 alembic.ini/migrations/contracts/content）
```

## 构建

```bash
# 1) PostgreSQL 二进制（固定 16.4 + sha256 校验）
python packaging/fetch-postgres.py

# 2) 冻结后端（默认 onedir）
python packaging/build.py

# 3) 本机验收：真的 initdb + 迁移 + seed + 起 api/worker 并发 HTTP 请求
python scripts/verify_desktop_supervisor.py
```

**构建环境**：`pyinstaller==6.22.3`（`pip install pyinstaller==6.22.3`），
运行时依赖用仓库既有的 `scripts/prepare_offline_deps.py` 解到
`services/platform/.deps`（spec 的 `pathex` 会带上它），口令哈希需要的
`argon2-cffi` 走 site-packages。构建过程**不强制联网**——除首次
`fetch-postgres.py` 要下一个 323 MiB 的 zip 之外，其余全部本地；
zip 会缓存在 `packaging/cache/`，重复构建不再下载。

## 产物与 argv 分派

`dist/career-sim/career-sim.exe`（windowed，无控制台窗口）按 argv 分派：

| argv | 行为 |
| --- | --- |
| `supervisor` | 桌面端唯一入口：托管 postgres + api + worker（见下） |
| `api` | 只起 API（uvicorn） |
| `worker` | 只起 Worker |
| `bootstrap` / `migrate` / `seed` | 迁移 + seed / 只迁移 / 只 seed |

`supervisor` 常用参数（都可省略，默认值即桌面布局）：

```text
--pg-bin   <dir>   PostgreSQL bin/ 目录；默认 <exe 同级>/postgres/bin
--data-dir <dir>   数据目录；默认 %LOCALAPPDATA%\com.career-sim.desktop
--ui-dir   <dir>   静态 UI 目录；默认 <exe 同级>/ui（不存在则不挂载）
--api-port <n>     默认 48080，优先顺序尝试 50 个端口，全部不可用时由系统分配
--pg-port  <n>     默认 55432，优先顺序尝试 50 个端口，全部不可用时由系统分配
```

环境变量覆盖：`CAREER_SIM_DATA_DIR`、`CAREER_SIM_PG_BIN`、`CAREER_SIM_PG_PORT`、
`PLATFORM_UI_DIR`、`PLATFORM_API_PORT`。Rust sidecar 用哪个都行，**建议用 argv**
（进程命令行在 tasklist / 事件查看器里可见，排查时省事）。

## 与 tauri-shell 的交接

Tauri 侧只需要做三件事：

1. **收编资源**：把 `packaging/dist/career-sim/` 整目录放进 bundle resources，
   把 Next.js 静态导出目录（`apps/desktop/out`）放到该目录下的 `ui/`。
   最终布局：

   ```text
   <bundle>/resources/
   ├── career-sim/career-sim.exe
   ├── career-sim/alembic.ini
   ├── career-sim/migrations/
   ├── career-sim/contracts/
   ├── career-sim/content/
   ├── career-sim/postgres/bin/
   └── career-sim/ui/index.html
   ```

2. **起停**：`Command::new(...).args(["supervisor", "--data-dir", <appdata>])`
   起 sidecar（**stdout/stderr 继承管道或忽略，不要弹控制台**）；
   关闭时往它的 stdin 写一行 `shutdown\n`，等退出码 0。supervisor 自己会依次停
   api → worker → postgres(fast)，不会留孤儿进程。

3. **等就绪 + 导航**：轮询 `<data-dir>/runtime.json`（字段
   `{port, pgPort, firstRun, version, logPath}`），出现后把 webview 导航到
   `http://127.0.0.1:<port>/`。**不要**用固定端口硬编码——端口可能被扫描调整过。
   `runtime.json` 里没有任何邀请码字段（注册已开放，见 t14）。

日志全部落在 `<data-dir>/logs/`：`supervisor.log`、`postgres.log`、`api.log`、
`worker.log`、`initdb.log`。**没有任何内容进控制台**——PyInstaller windowed 模式下
`sys.stdout`/`sys.stderr` 是 `None`，supervisor 启动第一件事就是把它们换成日志文件。

## 已知限制（如实记录）

- **PostgreSQL 在 Windows 上无法在非 ASCII 路径下初始化**。initdb 会把安装目录
  （`<bin>/../share/postgresql`）与数据目录按 GBK 取字节再按 UTF8 解释，报
  `FATAL: invalid byte sequence for encoding "UTF8": 0xc7 0xe9`。当未显式传入
  `--data-dir` / `CAREER_SIM_DATA_DIR` 且默认 `%LOCALAPPDATA%` 含非 ASCII 字符时，
  `supervisor` 与 Tauri 壳会按一致的确定性算法自动回退到纯 ASCII 目录（优先 8.3 短路径，
  否则 `%PUBLIC%\CareerSimDesktop\<sha256_8>` 等）并在 `runtime.json` 中记录回退元数据；
  从桌面程序启动时，v0.6.7 会为显式配置的非 ASCII 数据目录查找指向原目录的 ASCII 短路径或用户级目录链接。直接启动 supervisor 时仍须传入 ASCII 路径。
  **开发仓库如果在中文路径下**（本仓库就是
  `C:\chuyan\AI职业情境模拟与能力诊断平台\`），验收时用 `subst` 映射一个 ASCII
  盘符——`scripts/verify_desktop_supervisor.py` 已经自动这么做。
- **onedir 而非 onefile**：见 `build.py` docstring。onefile 每个子进程都会重新
  解压 `_internal`，慢且可能拿到不同快照；另外本机沙箱拒绝 `%TEMP%` 下的 chmod，
  onefile 的 initdb 直接失败，无法验收。
- `jsonschema` 被 spec 裁掉（包体）：seed 会自动降级到内置紧凑校验器，
  少一层权威交叉校验，其余行为不变。要带回就把 `jsonschema` 从
  `EXCLUDES` 移除并加进构建环境。

## PostgreSQL License

`packaging/dist/postgres/` 下是 EnterpriseDB 发布的 PostgreSQL 16.4 Windows
二进制，遵循 [PostgreSQL License](https://www.postgresql.org/about/licence/)
（类 BSD/MIT 的宽松许可，允许闭源商业再分发，要求保留版权声明）。
EDB 的 binaries zip **不发布独立 sha256 摘要**，因此 `fetch-postgres.py` 以首次
下载的摘要为准固化在 `SHA256` 常量里，之后每次构建都比对，防止上游静默换包；
升级小版本要显式改 `PG_VERSION` / `PG_BUILD` / `SHA256` 三个常量并重新记录。
