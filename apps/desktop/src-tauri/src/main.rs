//! AI 职业情境模拟与能力诊断平台 · Tauri 2 桌面外壳。
//!
//! 本 crate 只做「壳」，业务全部在随附的冻结后端里：
//!
//! ```text
//! Tauri 壳（本文件）
//!   └─ 隐藏启动 career-sim.exe supervisor（无控制台窗口）
//!        ├─ 内嵌 PostgreSQL（initdb + postgres，仅监听回环）
//!        ├─ FastAPI api（同源服务静态 UI 与 /api/v1）
//!        └─ Worker
//! ```
//!
//! 主窗口加载 `http://127.0.0.1:<port>/`，端口由 supervisor 自适应选择并写入
//! `<数据目录>/runtime.json`（字段见 services/platform/src/career_sim/desktop/
//! supervisor.py::write_runtime），因此前端**不硬编码端口**，cookie / CSRF
//! 同源原生可用，无需 http scope 与 CORS。
//!
//! 启动序列：加载窗口（「正在启动本地服务…」+ 取消）→ 起 supervisor →
//! 轮询 runtime.json 与 /healthz → 就绪后创建主窗口并注入 runtime →
//! 关闭加载窗口。关闭序列：stdin 写 `shutdown` → 等退出 → 超时则杀进程树。
//! 即使外壳被异常杀死，管道 EOF 也会让 supervisor 自行停机，不会留孤儿进程。
//!
//! 开发模式：设置 `CAREER_SIM_DEV_URL` 时跳过 supervisor，主窗口直接加载该地址
//! （见 package.json 的 `desktop:dev` 脚本）。

#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tauri::path::BaseDirectory;
use tauri::webview::WebviewWindowBuilder;
use tauri::{AppHandle, Manager, Url, WebviewUrl, WindowEvent};

// ---------------------------------------------------------------------------
// 常量
// ---------------------------------------------------------------------------

/// bundle resources 内随附后端的目录名（tauri.conf.json → bundle.resources）。
const BACKEND_DIR_NAME: &str = "career-sim";
/// 后端可执行文件名（PyInstaller onedir 产物，见 services/platform/packaging/）。
const BACKEND_EXE_NAME: &str = "career-sim.exe";
/// 主窗口标签。
const MAIN_WINDOW: &str = "main";
/// 启动加载窗口标签。
const LOADING_WINDOW: &str = "loading";
/// 应用标识（与 tauri.conf.json 的 identifier 一致，也是默认数据目录名）。
const APP_ID: &str = "com.career-sim.desktop";
/// supervisor 的端口偏好；被占用时它会顺序扫描，最终端口以 runtime.json 为准。
const API_PORT_PREF: u16 = 48080;
const PG_PORT_PREF: u16 = 55432;
/// 启动超时：首启要 initdb + 迁移 + seed，给足时间。
const STARTUP_TIMEOUT: Duration = Duration::from_secs(300);
/// 优雅停机等待上限（pg_ctl -m fast 通常一两秒内完成）。
const SHUTDOWN_GRACE: Duration = Duration::from_secs(45);
/// 就绪轮询间隔。
const POLL_INTERVAL: Duration = Duration::from_millis(400);
/// 主窗口初始尺寸与最小尺寸。
const MAIN_SIZE: (f64, f64) = (1280.0, 832.0);
const MAIN_MIN_SIZE: (f64, f64) = (960.0, 640.0);
/// Windows CREATE_NO_WINDOW：子进程不弹控制台窗口。
#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x0800_0000;

// ---------------------------------------------------------------------------
// runtime.json
// ---------------------------------------------------------------------------

/// `<数据目录>/runtime.json`：supervisor 就绪后写入（t13 交接契约）。
#[derive(Debug, Deserialize, Serialize)]
struct RuntimeInfo {
    port: u16,
    #[serde(rename = "pgPort")]
    pg_port: u16,
    #[serde(rename = "firstRun")]
    first_run: bool,
    version: String,
    #[serde(rename = "logPath")]
    log_path: String,
}

// ---------------------------------------------------------------------------
// 本地后端进程
// ---------------------------------------------------------------------------

/// supervisor 进程句柄 + 停机协议。
struct Backend {
    child: Option<Child>,
}

impl Backend {
    fn new(child: Child) -> Self {
        Self { child: Some(child) }
    }

    /// 空句柄（dev 模式不起本地服务）。
    fn empty() -> Self {
        Self { child: None }
    }

    fn has_child(&self) -> bool {
        self.child.is_some()
    }

    /// 子进程是否已退出（提前退出说明启动失败，用于快速失败而非等满超时）。
    fn exited(&mut self) -> Option<i32> {
        let child = self.child.as_mut()?;
        match child.try_wait() {
            Ok(Some(status)) => Some(status.code().unwrap_or(-1)),
            _ => None,
        }
    }

    /// 优雅停机：stdin 写 `shutdown\n` → 等退出码 → 超时则终止进程树。
    ///
    /// supervisor 自己会依次停 api → worker → postgres(fast)；只有它不响应时才
    /// 动用 taskkill，避免留下 postgres/api/worker 孤儿进程。
    fn shutdown(&mut self) {
        let Some(mut child) = self.child.take() else {
            return;
        };
        if let Some(stdin) = child.stdin.as_mut() {
            let _ = stdin.write_all(b"shutdown\n");
            let _ = stdin.flush();
        }
        let deadline = Instant::now() + SHUTDOWN_GRACE;
        while Instant::now() < deadline {
            match child.try_wait() {
                Ok(Some(status)) => {
                    eprintln!("[career-sim] 本地服务已退出（退出码 {:?}）", status.code());
                    return;
                }
                Ok(None) => std::thread::sleep(Duration::from_millis(200)),
                Err(_) => break,
            }
        }
        eprintln!(
            "[career-sim] 本地服务未在 {}s 内退出，强制结束进程树",
            SHUTDOWN_GRACE.as_secs()
        );
        kill_tree(child.id());
        let _ = child.kill();
        let _ = child.wait();
    }
}

// ---------------------------------------------------------------------------
// 平台小工具
// ---------------------------------------------------------------------------

/// Windows 上给子进程加 CREATE_NO_WINDOW，避免启动时闪一下控制台窗口。
fn no_window(command: &mut Command) -> &mut Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW)
    }
    #[cfg(not(windows))]
    {
        command
    }
}

/// 终止整个进程树（停机超时兜底；正常路径走 stdin shutdown）。
fn kill_tree(pid: u32) {
    #[cfg(windows)]
    {
        let mut command = Command::new("taskkill");
        let _ = no_window(&mut command)
            .args(["/T", "/F", "/PID", &pid.to_string()])
            .status();
    }
    #[cfg(not(windows))]
    {
        let _ = pid;
    }
}

/// 仓库根：本 crate 位于 `<repo>/apps/desktop/src-tauri`。
fn repo_root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .ancestors()
        .nth(3)
        .map(Path::to_path_buf)
        .unwrap_or_else(|| PathBuf::from("."))
}

// ---------------------------------------------------------------------------
// 资源解析
// ---------------------------------------------------------------------------

/// 剥掉 Windows 扩展长度路径前缀（`\\?\` / `\\?\UNC\`）。
///
/// Tauri 的 `current_exe()` 会 canonicalize，于是 `BaseDirectory::Resource` 解析出的是
/// `\\?\C:\...\career-sim` 这种形式。PostgreSQL 的 initdb / pg_ctl **无法处理该前缀**：
/// 它按自己的 exe 路径推导同级 `postgres.exe` 时会把 `\\?\C:\` 变成 `//?/C:/`，
/// 报「program "postgres" is needed by initdb but was not found in the same directory」。
/// 因此这里统一还原成普通路径，再交给 supervisor。
fn strip_verbatim_prefix(path: PathBuf) -> PathBuf {
    #[cfg(windows)]
    {
        let text = path.to_string_lossy().to_string();
        if let Some(rest) = text.strip_prefix(r"\\?\UNC\") {
            return PathBuf::from(format!(r"\\{rest}"));
        }
        if let Some(rest) = text.strip_prefix(r"\\?\") {
            return PathBuf::from(rest);
        }
    }
    path
}

/// 定位随附后端目录。
///
/// - 安装后：Windows 上 `BaseDirectory::Resource` 恒为可执行文件所在目录
///   （tauri-utils::platform::resource_dir），resources 映射把
///   `packaging/dist/career-sim` 铺到 `<安装目录>/career-sim/`。
/// - 直接运行 `target/{debug,release}/*.exe`（没过安装器）时资源不会被复制，
///   回退到源码树里的打包产物目录。
fn resolve_backend_dir(handle: &AppHandle) -> PathBuf {
    if let Ok(dir) = handle
        .path()
        .resolve(BACKEND_DIR_NAME, BaseDirectory::Resource)
    {
        let dir = strip_verbatim_prefix(dir);
        if dir.join(BACKEND_EXE_NAME).is_file() {
            return dir;
        }
    }
    repo_root().join("services/platform/packaging/dist/career-sim")
}

/// 静态 UI 目录：安装后在后端目录的 `ui/` 下（resources 映射 `../out` →
/// `career-sim/ui/`）；开发期回退到 Next.js 静态导出目录 `apps/desktop/out`。
fn resolve_ui_dir(backend_dir: &Path) -> Option<PathBuf> {
    let packaged = strip_verbatim_prefix(backend_dir.to_path_buf()).join("ui");
    if packaged.join("index.html").is_file() {
        return Some(packaged);
    }
    let exported = repo_root().join("apps/desktop/out");
    if exported.join("index.html").is_file() {
        return Some(exported);
    }
    None
}

/// 数据目录：默认 `%LOCALAPPDATA%\<identifier>`（ASCII，满足 PostgreSQL 的路径
/// 约束）；可用 `CAREER_SIM_DATA_DIR` 覆盖（测试用）。
fn resolve_data_dir() -> PathBuf {
    if let Some(value) = std::env::var_os("CAREER_SIM_DATA_DIR") {
        if !value.is_empty() {
            return PathBuf::from(value);
        }
    }
    if let Some(local) = std::env::var_os("LOCALAPPDATA") {
        return PathBuf::from(local).join(APP_ID);
    }
    PathBuf::from(".career-sim").join("data")
}

// ---------------------------------------------------------------------------
// ASCII 路径兜底（PostgreSQL 的 Windows 限制）
// ---------------------------------------------------------------------------

/// 路径是否全 ASCII。
fn is_ascii_path(path: &Path) -> bool {
    path.to_string_lossy().chars().all(|c| c.is_ascii())
}

/// `GetShortPathNameW`：取 8.3 短路径。
///
/// 注意：**短路径不保证全 ASCII**——非 ASCII 长名生成的 8.3 名可能仍含非 ASCII 字符
/// （本机实测 `AI职业情境模拟与能力诊断平台` → `AI<非 ASCII>~1`），所以调用方拿到
/// 结果后必须再校验一次。
#[cfg(windows)]
fn short_path(path: &Path) -> Option<PathBuf> {
    use std::iter::once;
    use std::os::windows::ffi::{OsStrExt, OsStringExt};

    #[link(name = "kernel32")]
    extern "system" {
        fn GetShortPathNameW(
            lpszLongPath: *const u16,
            lpszShortPath: *mut u16,
            cchBuffer: u32,
        ) -> u32;
    }

    let long: Vec<u16> = path.as_os_str().encode_wide().chain(once(0)).collect();
    let mut buffer = vec![0u16; 1024];
    let written =
        unsafe { GetShortPathNameW(long.as_ptr(), buffer.as_mut_ptr(), buffer.len() as u32) };
    if written == 0 || written as usize > buffer.len() {
        return None;
    }
    buffer.truncate(written as usize);
    Some(PathBuf::from(std::ffi::OsString::from_wide(&buffer)))
}

#[cfg(not(windows))]
fn short_path(_path: &Path) -> Option<PathBuf> {
    None
}

/// 解析出一个**全 ASCII** 的 PostgreSQL bin/ 目录。
///
/// 背景：PostgreSQL 在 Windows 上无法在非 ASCII 路径下 initdb
/// （`career_sim/desktop/supervisor.py::_require_ascii_path()` 会挡下并给出明确原因）。
/// 而 NSIS / MSI 的默认安装目录**子目录名取自中文 productName**，用户按默认路径安装
/// 就会命中该限制——这就是「默认安装后无法启动」的根因。
///
/// 兜底顺序：
/// 1. 原路径本身即 ASCII → 直接用（绝大多数情况；NSIS 默认安装目录已固定为 ASCII）；
/// 2. `GetShortPathNameW` 的 8.3 短路径**且全 ASCII** → 采用（省掉 junction）；
/// 3. 在**数据目录**（默认 `%LOCALAPPDATA%\com.career-sim.desktop`，ASCII）下建
///    junction `<data_dir>/pgsql` 指向**PostgreSQL 根目录**，返回 `<data_dir>/pgsql/bin`；
///    已存在且可用则复用。junction 不需要管理员权限（区别于 symlink），且只建链接、
///    不复制 120 MiB 二进制。
///
/// 为什么 junction 必须指向 PG **根目录**而不是 `bin/`：initdb 用自己的 exe 路径推导
/// `<bin>/../share/postgresql`。若 junction 只包住 `bin/`，`..` 会在 junction 之外结算，
/// share 目录就找不到（实测报 `initdb: error: file "/share/postgres.bki" does not exist`）。
///
/// 兜底失败时返回原路径，由 supervisor 给出明确错误（不静默）。
fn resolve_ascii_pg_bin(backend_dir: &Path, data_dir: &Path) -> PathBuf {
    let raw = backend_dir.join("postgres").join("bin");
    if is_ascii_path(&raw) {
        return raw;
    }
    if let Some(short) = short_path(&raw) {
        if is_ascii_path(&short) && short.is_dir() {
            eprintln!(
                "[career-sim] PostgreSQL 目录含非 ASCII 字符，改用 8.3 短路径 {}",
                short.display()
            );
            return short;
        }
    }
    let link = data_dir.join("pgsql");
    let target = backend_dir.join("postgres");
    if !link.join("bin").join("initdb.exe").is_file() {
        if link.exists() {
            // 清理失效/过期 junction（只删链接，不碰目标）
            let _ = std::fs::remove_dir(&link);
        }
        if let Some(parent) = link.parent() {
            let _ = std::fs::create_dir_all(parent);
        }
        if let Err(error) = junction::create(&target, &link) {
            eprintln!(
                "[career-sim] 建立 ASCII junction 失败（{error}）；仍使用原路径，supervisor 将给出明确原因"
            );
            return raw;
        }
        eprintln!(
            "[career-sim] PostgreSQL 目录含非 ASCII 字符，已在 {} 建立 ASCII junction → {}",
            link.display(),
            target.display()
        );
    }
    link.join("bin")
}

// ---------------------------------------------------------------------------
// 进程启动 / 就绪探测
// ---------------------------------------------------------------------------

/// 启动 supervisor（隐藏进程，stdin 保持管道用于优雅停机）。
fn spawn_supervisor(
    backend_dir: &Path,
    data_dir: &Path,
    ui_dir: Option<&Path>,
) -> Result<Child, String> {
    let exe = backend_dir.join(BACKEND_EXE_NAME);
    if !exe.is_file() {
        return Err(format!(
            "找不到随附后端可执行文件：{}\n请先构建桌面随附后端：python services/platform/packaging/build.py",
            exe.display()
        ));
    }
    let pg_bin = resolve_ascii_pg_bin(&backend_dir, data_dir);
    let mut command = Command::new(&exe);
    command
        .arg("supervisor")
        .arg("--data-dir")
        .arg(data_dir)
        .arg("--pg-bin")
        .arg(&pg_bin)
        .arg("--api-port")
        .arg(API_PORT_PREF.to_string())
        .arg("--pg-port")
        .arg(PG_PORT_PREF.to_string())
        // 日志由 supervisor 自己写数据目录，stdout/stderr 直接丢弃。
        .stdin(Stdio::piped())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        // 环境变量同步一份：子子进程会继承，排障时也更直观。
        .env("CAREER_SIM_DATA_DIR", data_dir)
        .env("CAREER_SIM_PG_BIN", &pg_bin);
    if let Some(ui) = ui_dir {
        command.arg("--ui-dir").arg(ui).env("PLATFORM_UI_DIR", ui);
    }
    no_window(&mut command)
        .spawn()
        .map_err(|error| format!("启动本地服务进程失败：{error}"))
}

/// 读取 `<数据目录>/runtime.json`（写一半时解析失败，下一轮再试）。
fn read_runtime(data_dir: &Path) -> Option<RuntimeInfo> {
    let text = std::fs::read_to_string(data_dir.join("runtime.json")).ok()?;
    serde_json::from_str(&text).ok()
}

/// `GET /healthz`：确认 API 真的在服务（用裸 TCP + 手写 HTTP，不引第三方依赖）。
fn healthz_ok(port: u16) -> bool {
    let mut addresses = match ("127.0.0.1", port).to_socket_addrs() {
        Ok(addresses) => addresses,
        Err(_) => return false,
    };
    let Some(address) = addresses.next() else {
        return false;
    };
    let Ok(mut stream) = TcpStream::connect_timeout(&address, Duration::from_secs(2)) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(Duration::from_secs(3)));
    let request =
        format!("GET /healthz HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut buffer = [0u8; 256];
    let read = stream.read(&mut buffer).unwrap_or(0);
    let head = String::from_utf8_lossy(&buffer[..read]);
    head.starts_with("HTTP/") && head.contains(" 200")
}

// ---------------------------------------------------------------------------
// 加载窗口 UI（Rust 壳绘制，取值与 design.md §1 令牌一致）
// ---------------------------------------------------------------------------

/// 注入加载窗口内容（窗口以 `about:blank` 创建，避免 data: URL 被 Tauri 拒绝）。
fn loading_bootstrap_script() -> String {
    r#"(function () {
  try {
    var style = document.createElement('style');
    style.textContent =
      'html,body{margin:0;height:100%}' +
      'body{background:#EDF0F6;color:#131A26;font-family:system-ui,sans-serif;font-size:15px;line-height:1.7;display:flex;align-items:center;justify-content:center}' +
      '.wrap{width:420px;max-width:calc(100% - 48px)}' +
      '.title{margin:0 0 8px;font-size:18px;font-weight:600}' +
      '.hint{margin:0 0 20px;color:#4B586D}' +
      '.bar{height:4px;background:#E3E9F2;border-radius:2px;overflow:hidden}' +
      '.bar span{display:block;width:40%;height:100%;background:#2C4E92;border-radius:2px;animation:cs-slide 1.2s ease-in-out infinite}' +
      '@keyframes cs-slide{0%{transform:translateX(-100%)}100%{transform:translateX(250%)}}' +
      '@media (prefers-reduced-motion: reduce){.bar span{animation:none;width:100%}}' +
      'button{margin-top:20px;padding:8px 20px;font:inherit;font-size:13px;color:#131A26;background:#FFFFFF;border:1px solid #68748A;border-radius:6px;cursor:pointer}' +
      'button:hover{background:#E3E9F2}' +
      'button:focus-visible{outline:2px solid #2C4E92;outline-offset:2px}' +
      '@media (prefers-color-scheme: dark){' +
      'body{background:#131A26;color:#EDF0F6}' +
      '.hint{color:#A9B4C7}' +
      '.bar{background:#2A3444}' +
      '.bar span{background:#7FA0E8}' +
      'button{background:#1B2432;color:#EDF0F6;border-color:#8A94A6}' +
      'button:hover{background:#26303F}}';
    document.head.appendChild(style);
    document.body.innerHTML =
      '<main class="wrap"><p class="title" id="cs-title"></p><p class="hint" id="cs-hint"></p>' +
      '<div class="bar" id="cs-bar"><span></span></div>' +
      '<button id="cs-cancel" type="button"></button></main>';
    document.getElementById('cs-title').textContent = '正在启动本地服务…';
    document.getElementById('cs-hint').textContent = '首次启动需要初始化本地数据库，可能需要一两分钟；之后启动会快很多。';
    document.getElementById('cs-cancel').textContent = '取消启动';
    document.getElementById('cs-cancel').addEventListener('click', function () {
      try { window.__TAURI__.core.invoke('cancel_startup'); } catch (error) { window.close(); }
    });
  } catch (error) { /* 注入失败不阻塞启动流程 */ }
})();"#
        .to_string()
}

/// 把加载窗口切换成错误态（明确原因 + 日志目录 + 退出按钮）。
fn loading_error_script(message: &str) -> String {
    format!(
        r#"(function () {{
  try {{
    var title = document.getElementById('cs-title');
    var hint = document.getElementById('cs-hint');
    var bar = document.getElementById('cs-bar');
    var cancel = document.getElementById('cs-cancel');
    if (title) title.textContent = '本地服务启动失败';
    if (hint) hint.textContent = {message};
    if (bar) bar.style.display = 'none';
    if (cancel) cancel.textContent = '退出';
  }} catch (error) {{}}
}})();"#,
        message = serde_json::to_string(message).unwrap_or_else(|_| "\"未知错误\"".to_string())
    )
}

/// 每次页面加载前注入 `window.__CAREER_SIM_RUNTIME__`（供账号页展示本地服务信息）。
///
/// 用 `initialization_script` 而不是一次性 `eval`：静态导出是多页应用，每次导航
/// 都会重新加载文档，一次性注入会被冲掉。
fn runtime_injection_script(info: &RuntimeInfo) -> String {
    let payload = serde_json::to_string(info).unwrap_or_else(|_| "null".to_string());
    format!(
        r#"(function () {{
  try {{
    var runtime = {payload};
    window.__CAREER_SIM_RUNTIME__ = runtime;
    window.dispatchEvent(new CustomEvent('career-sim:runtime', {{ detail: runtime }}));
  }} catch (error) {{ /* 注入失败不影响应用运行 */ }}
}})();"#
    )
}

fn window_title() -> &'static str {
    "AI 职业情境模拟与能力诊断平台"
}

// ---------------------------------------------------------------------------
// Tauri 命令
// ---------------------------------------------------------------------------

/// 加载窗口的「取消启动」：关掉加载窗口即可，窗口事件里会兜底停机并退出。
#[tauri::command]
fn cancel_startup(app: AppHandle) {
    if let Some(window) = app.get_webview_window(LOADING_WINDOW) {
        let _ = window.close();
    }
}

/// 只写入用户在系统保存对话框中选择的文件；取消不算成功，也不算错误。
#[tauri::command]
async fn save_json_file(
    window: tauri::WebviewWindow,
    filename: String,
    contents: String,
) -> Result<bool, String> {
    if window.label() != MAIN_WINDOW {
        return Err("只能从主窗口保存文件。".into());
    }
    if filename.is_empty() || filename.contains(['/', '\\', ':', '\0']) {
        return Err("文件名无效，请重新导出。".into());
    }
    serde_json::from_str::<serde_json::Value>(&contents)
        .map_err(|_| "导出内容不是有效的 JSON。".to_string())?;

    #[cfg(windows)]
    {
        let owner = window.hwnd().map_err(|error| error.to_string())?.0 as isize;
        tauri::async_runtime::spawn_blocking(move || save_json_dialog(owner, &filename, &contents))
            .await
            .map_err(|error| format!("保存任务失败：{error}"))?
    }
    #[cfg(not(windows))]
    {
        Err("当前桌面平台尚不支持原生保存。".into())
    }
}

#[cfg(windows)]
fn save_json_dialog(owner: isize, filename: &str, contents: &str) -> Result<bool, String> {
    use std::os::windows::ffi::OsStringExt;
    use windows_sys::Win32::UI::Controls::Dialogs::{
        CommDlgExtendedError, GetSaveFileNameW, OFN_EXPLORER, OFN_NOCHANGEDIR, OFN_OVERWRITEPROMPT,
        OFN_PATHMUSTEXIST, OPENFILENAMEW,
    };

    let mut path = vec![0u16; 32768];
    let suggested: Vec<u16> = filename.encode_utf16().collect();
    if suggested.len() >= path.len() {
        return Err("文件名过长，请重新导出。".into());
    }
    path[..suggested.len()].copy_from_slice(&suggested);
    let filter: Vec<u16> = "JSON 文件 (*.json)\0*.json\0\0".encode_utf16().collect();
    let extension: Vec<u16> = "json\0".encode_utf16().collect();
    let title: Vec<u16> = "保存导出文件\0".encode_utf16().collect();
    let mut dialog = OPENFILENAMEW {
        lStructSize: std::mem::size_of::<OPENFILENAMEW>() as u32,
        hwndOwner: owner as _,
        lpstrFilter: filter.as_ptr(),
        nFilterIndex: 1,
        lpstrFile: path.as_mut_ptr(),
        nMaxFile: path.len() as u32,
        lpstrDefExt: extension.as_ptr(),
        lpstrTitle: title.as_ptr(),
        Flags: OFN_EXPLORER | OFN_NOCHANGEDIR | OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST,
        ..Default::default()
    };
    // 所有字符串和可写缓冲区在同步系统调用结束前保持有效。
    if unsafe { GetSaveFileNameW(&mut dialog) } == 0 {
        let code = unsafe { CommDlgExtendedError() };
        return if code == 0 {
            Ok(false)
        } else {
            Err(format!("无法打开保存对话框（{code}）。"))
        };
    }
    let length = path
        .iter()
        .position(|value| *value == 0)
        .unwrap_or(path.len());
    let target = PathBuf::from(std::ffi::OsString::from_wide(&path[..length]));
    std::fs::write(target, contents.as_bytes())
        .map_err(|error| format!("文件写入失败，请检查目录权限和可用空间：{error}"))?;
    Ok(true)
}

// ---------------------------------------------------------------------------
// 启动流程
// ---------------------------------------------------------------------------

/// 开发模式：设置了 `CAREER_SIM_DEV_URL` 时跳过本地后端，主窗口直接加载该地址。
fn dev_url() -> Option<Url> {
    let raw = std::env::var("CAREER_SIM_DEV_URL").ok()?;
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }
    match trimmed.parse::<Url>() {
        Ok(url) => Some(url),
        Err(error) => {
            eprintln!("[career-sim] CAREER_SIM_DEV_URL 不是合法 URL（{trimmed}）：{error}");
            None
        }
    }
}

fn build_main_window(
    handle: &AppHandle,
    url: Url,
    initialization_script: Option<String>,
) -> Result<tauri::webview::WebviewWindow, String> {
    let mut builder = WebviewWindowBuilder::new(handle, MAIN_WINDOW, WebviewUrl::External(url))
        .title(window_title())
        .inner_size(MAIN_SIZE.0, MAIN_SIZE.1)
        .min_inner_size(MAIN_MIN_SIZE.0, MAIN_MIN_SIZE.1)
        .center();
    if let Some(script) = initialization_script {
        builder = builder.initialization_script(script);
    }
    builder.build().map_err(|error| error.to_string())
}

fn main() {
    // —— 跨阶段共享句柄：setup 里填入子进程，窗口事件里用来优雅停机 ——
    let backend: Arc<Mutex<Backend>> = Arc::new(Mutex::new(Backend::empty()));
    let main_created = Arc::new(AtomicBool::new(false));

    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![cancel_startup, save_json_file])
        .setup({
            let backend = Arc::clone(&backend);
            let main_created = Arc::clone(&main_created);
            move |app| {
                let handle = app.handle().clone();

                // ---- dev 模式：直接加载 Next dev server，跳过 supervisor -----
                if let Some(url) = dev_url() {
                    if let Err(error) = build_main_window(&handle, url, None) {
                        eprintln!("[career-sim] 创建主窗口失败：{error}");
                    }
                    return Ok(());
                }

                // ---- 全栈模式：加载窗口 → supervisor → 就绪后主窗口 ----------
                let loading = match WebviewWindowBuilder::new(
                    &handle,
                    LOADING_WINDOW,
                    WebviewUrl::External("about:blank".parse().expect("about:blank 可解析")),
                )
                .title("正在启动本地服务…")
                .inner_size(520.0, 260.0)
                .resizable(false)
                .always_on_top(true)
                .center()
                .build()
                {
                    Ok(window) => window,
                    Err(error) => {
                        eprintln!("[career-sim] 创建加载窗口失败：{error}");
                        return Ok(());
                    }
                };
                let _ = loading.eval(loading_bootstrap_script());

                let backend_dir = resolve_backend_dir(&handle);
                let ui_dir = resolve_ui_dir(&backend_dir);
                let data_dir = resolve_data_dir();

                let child = match spawn_supervisor(&backend_dir, &data_dir, ui_dir.as_deref()) {
                    Ok(child) => child,
                    Err(message) => {
                        let _ = loading.eval(loading_error_script(&message));
                        return Ok(());
                    }
                };
                {
                    let mut guard = backend.lock().expect("backend 锁未中毒");
                    *guard = Backend::new(child);
                }

                // ---- 就绪轮询 + 看门狗（独立线程，不阻塞事件循环） -----------
                let backend_for_thread = Arc::clone(&backend);
                let main_created_for_thread = Arc::clone(&main_created);
                let handle_for_thread = handle.clone();
                std::thread::spawn(move || {
                    let started = Instant::now();
                    loop {
                        if let Some(code) = backend_for_thread.lock().expect("锁未中毒").exited()
                        {
                            let message = format!(
                                "本地服务进程提前退出（退出码 {code}）。\n日志目录：{}",
                                data_dir.join("logs").display()
                            );
                            let _ = loading.eval(loading_error_script(&message));
                            eprintln!("[career-sim] {message}");
                            return;
                        }
                        if let Some(info) = read_runtime(&data_dir) {
                            if healthz_ok(info.port) {
                                let script = runtime_injection_script(&info);
                                let handle_for_main = handle_for_thread.clone();
                                let main_created_for_main = Arc::clone(&main_created_for_thread);
                                let _ = handle_for_thread.run_on_main_thread(move || {
                                    let url = match format!("http://127.0.0.1:{}/", info.port)
                                        .parse()
                                    {
                                        Ok(url) => url,
                                        Err(error) => {
                                            eprintln!("[career-sim] 构造主窗口 URL 失败：{error}");
                                            return;
                                        }
                                    };
                                    match build_main_window(
                                        &handle_for_main,
                                        url,
                                        Some(script.clone()),
                                    ) {
                                        Ok(window) => {
                                            // 任务要求的注入方式：就绪后再补一次 eval。
                                            let _ = window.eval(&script);
                                        }
                                        Err(error) => {
                                            eprintln!("[career-sim] 创建主窗口失败：{error}");
                                        }
                                    }
                                    main_created_for_main.store(true, Ordering::SeqCst);
                                    if let Some(window) =
                                        handle_for_main.get_webview_window(LOADING_WINDOW)
                                    {
                                        let _ = window.close();
                                    }
                                });
                                break;
                            }
                        }
                        if started.elapsed() > STARTUP_TIMEOUT {
                            let message = format!(
                                "本地服务在 {} 秒内未就绪。\n日志目录：{}",
                                STARTUP_TIMEOUT.as_secs(),
                                data_dir.join("logs").display()
                            );
                            let _ = loading.eval(loading_error_script(&message));
                            eprintln!("[career-sim] {message}");
                            return;
                        }
                        std::thread::sleep(POLL_INTERVAL);
                    }

                    // ---- 看门狗：supervisor 意外退出时关掉主窗口（触发优雅停机）
                    loop {
                        std::thread::sleep(Duration::from_secs(2));
                        let exited = backend_for_thread
                            .lock()
                            .expect("锁未中毒")
                            .exited()
                            .is_some();
                        if exited {
                            if main_created_for_thread.load(Ordering::SeqCst) {
                                if let Some(window) =
                                    handle_for_thread.get_webview_window(MAIN_WINDOW)
                                {
                                    let _ = window.close();
                                }
                            }
                            return;
                        }
                    }
                });

                Ok(())
            }
        })
        .on_window_event({
            let backend = Arc::clone(&backend);
            let main_created = Arc::clone(&main_created);
            move |window, event| {
                let has_service = backend
                    .lock()
                    .map(|guard| guard.has_child())
                    .unwrap_or(false);
                match event {
                    WindowEvent::CloseRequested { api, .. } => {
                        let label = window.label();
                        // 主窗口关闭，或启动过程中用户取消（加载窗口被关）。
                        let is_cancel =
                            label == LOADING_WINDOW && !main_created.load(Ordering::SeqCst);
                        if has_service && (label == MAIN_WINDOW || is_cancel) {
                            // 先优雅停机再退出，确保不残留 postgres/api/worker。
                            api.prevent_close();
                            let backend = Arc::clone(&backend);
                            std::thread::spawn(move || {
                                backend.lock().expect("锁未中毒").shutdown();
                                std::process::exit(0);
                            });
                        }
                    }
                    WindowEvent::Destroyed => {
                        // 加载窗口被外部销毁（快捷键等）且主窗口还没起来：兜底停机。
                        if window.label() == LOADING_WINDOW
                            && !main_created.load(Ordering::SeqCst)
                            && has_service
                        {
                            let backend = Arc::clone(&backend);
                            std::thread::spawn(move || {
                                backend.lock().expect("锁未中毒").shutdown();
                                std::process::exit(0);
                            });
                        }
                    }
                    _ => {}
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("运行 Tauri 应用失败");
}
