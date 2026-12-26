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
//! 轮询 runtime.json 与 /readyz → 就绪后创建主窗口并注入 runtime →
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

/// `<数据目录>/runtime.json`：supervisor 就绪后写入（t13 交接契约 + 非 ASCII 回退元数据）。
#[derive(Debug, Deserialize, Serialize, PartialEq, Eq)]
struct RuntimeInfo {
    #[serde(default, rename = "instanceId", skip_serializing_if = "Option::is_none")]
    instance_id: Option<String>,
    port: u16,
    #[serde(rename = "pgPort")]
    pg_port: u16,
    #[serde(rename = "firstRun")]
    first_run: bool,
    version: String,
    #[serde(rename = "logPath")]
    log_path: String,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        rename = "dataDirFallback"
    )]
    data_dir_fallback: Option<bool>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    reason: Option<String>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        rename = "resolvedDataDir"
    )]
    resolved_data_dir: Option<String>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        rename = "originalLocalAppData"
    )]
    original_local_app_data: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
struct DataDirResolution {
    data_dir: PathBuf,
    fallback: bool,
    reason: Option<String>,
    original_local_appdata: Option<String>,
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

    #[cfg(test)]
    fn has_child(&self) -> bool {
        self.child.is_some()
    }

    fn take_child(&mut self) -> Option<Child> {
        self.child.take()
    }

    /// 子进程是否已退出（提前退出说明启动失败，用于快速失败而非等满超时）。
    fn exited(&mut self) -> Option<i32> {
        let child = self.child.as_mut()?;
        match child.try_wait() {
            Ok(Some(status)) => Some(status.code().unwrap_or(-1)),
            _ => None,
        }
    }
}

/// 优雅停机：stdin 写 `shutdown\n` → 等退出码 → 超时则终止进程树。
///
/// supervisor 自己会依次停 api → worker → postgres(fast)；只有它不响应时才
/// 动用 taskkill，避免留下 postgres/api/worker 孤儿进程。
fn shutdown_child(mut child: Child) {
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

/// 从互斥锁中取出子进程后立刻释放锁，再执行最长 45 秒的优雅停机等待，避免阻塞主线程窗口事件。
fn shutdown_backend(backend: &Mutex<Backend>, has_service: &AtomicBool) {
    let child = backend.lock().ok().and_then(|mut guard| guard.take_child());
    if let Some(child) = child {
        shutdown_child(child);
    }
    // 移走句柄并不代表服务已退出。等待期间仍须拦截二次关窗，保持桌面独占锁。
    has_service.store(false, Ordering::SeqCst);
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

/// 纯 Rust SHA-256（FIPS 180-4），不引入新 crate，保持 Cargo.lock 与 --locked --offline 兼容。
fn sha256_hex(data: &[u8]) -> String {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4,
        0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe,
        0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f,
        0x4a7484aa, 0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7,
        0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85, 0x2e1b2138, 0x4d2c6dfc,
        0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b,
        0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116,
        0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
        0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7,
        0xc67178f2,
    ];
    let mut state: [u32; 8] = [
        0x6a09e667, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab,
        0x5be0cd19,
    ];

    let bit_len = (data.len() as u64).wrapping_mul(8);
    let mut padded = Vec::with_capacity(data.len() + 72);
    padded.extend_from_slice(data);
    padded.push(0x80);
    while padded.len() % 64 != 56 {
        padded.push(0x00);
    }
    padded.extend_from_slice(&bit_len.to_be_bytes());

    for block in padded.chunks_exact(64) {
        let mut w = [0u32; 64];
        for (i, word) in w.iter_mut().take(16).enumerate() {
            let off = i * 4;
            *word = u32::from_be_bytes([
                block[off],
                block[off + 1],
                block[off + 2],
                block[off + 3],
            ]);
        }
        for i in 16..64 {
            let s0 = w[i - 15].rotate_right(7) ^ w[i - 15].rotate_right(18) ^ (w[i - 15] >> 3);
            let s1 = w[i - 2].rotate_right(17) ^ w[i - 2].rotate_right(19) ^ (w[i - 2] >> 10);
            w[i] = w[i - 16]
                .wrapping_add(s0)
                .wrapping_add(w[i - 7])
                .wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = state;
        for i in 0..64 {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let ch = (e & f) ^ ((!e) & g);
            let temp1 = h
                .wrapping_add(s1)
                .wrapping_add(ch)
                .wrapping_add(K[i])
                .wrapping_add(w[i]);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let maj = (a & b) ^ (a & c) ^ (b & c);
            let temp2 = s0.wrapping_add(maj);

            h = g;
            g = f;
            f = e;
            e = d.wrapping_add(temp1);
            d = c;
            c = b;
            b = a;
            a = temp1.wrapping_add(temp2);
        }
        state[0] = state[0].wrapping_add(a);
        state[1] = state[1].wrapping_add(b);
        state[2] = state[2].wrapping_add(c);
        state[3] = state[3].wrapping_add(d);
        state[4] = state[4].wrapping_add(e);
        state[5] = state[5].wrapping_add(f);
        state[6] = state[6].wrapping_add(g);
        state[7] = state[7].wrapping_add(h);
    }

    let mut out = String::with_capacity(64);
    for word in state {
        use std::fmt::Write;
        let _ = write!(&mut out, "{word:08x}");
    }
    out
}

/// 与 `supervisor.py::_user_hash_8` 完全一致的确定性 8 位十六进制摘要。
fn user_hash_8(local_appdata: &str) -> String {
    let trimmed = local_appdata.trim_end_matches(['\\', '/']);
    sha256_hex(trimmed.as_bytes())[..8].to_string()
}

fn is_dir_writable(path: &Path) -> bool {
    if !is_ascii_path(path) {
        return false;
    }
    if std::fs::create_dir_all(path).is_err() || !path.is_dir() {
        return false;
    }
    let probe = path.join(format!(".cs-write-probe-{}", std::process::id()));
    match std::fs::write(&probe, b"ok") {
        Ok(()) => {
            let _ = std::fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

fn normalize_drive_root(raw: &str) -> PathBuf {
    let trimmed = raw.trim();
    if trimmed.len() == 2 && trimmed.as_bytes()[1] == b':' {
        PathBuf::from(format!("{trimmed}\\"))
    } else {
        PathBuf::from(trimmed)
    }
}

struct FallbackEnvInputs {
    explicit_data_dir: Option<String>,
    local_appdata: Option<String>,
    public_dir: Option<String>,
    program_data: Option<String>,
    system_drive: Option<String>,
    user_profile: Option<String>,
    home_dir: Option<String>,
}

fn non_empty_env(name: &str) -> Option<String> {
    std::env::var(name)
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
}

fn resolve_data_dir_with_inputs<FShort, FWritable>(
    inputs: &FallbackEnvInputs,
    short_path_fn: FShort,
    writable_fn: FWritable,
) -> Result<DataDirResolution, String>
where
    FShort: Fn(&Path) -> Option<PathBuf>,
    FWritable: Fn(&Path) -> bool,
{
    if let Some(explicit) = inputs.explicit_data_dir.as_deref() {
        return Ok(DataDirResolution {
            data_dir: PathBuf::from(explicit),
            fallback: false,
            reason: None,
            original_local_appdata: None,
        });
    }

    let Some(orig_local) = inputs.local_appdata.as_deref() else {
        if let Some(home) = inputs.home_dir.as_deref().or(inputs.user_profile.as_deref()) {
            let standard = PathBuf::from(home).join(".career-sim").join("data");
            if is_ascii_path(&standard) {
                return Ok(DataDirResolution {
                    data_dir: standard,
                    fallback: false,
                    reason: None,
                    original_local_appdata: None,
                });
            }
        }
        return Ok(DataDirResolution {
            data_dir: PathBuf::from(".career-sim").join("data"),
            fallback: false,
            reason: None,
            original_local_appdata: None,
        });
    };

    let standard = PathBuf::from(orig_local).join(APP_ID);
    if is_ascii_path(&standard) {
        return Ok(DataDirResolution {
            data_dir: standard,
            fallback: false,
            reason: None,
            original_local_appdata: None,
        });
    }

    if let Some(short) = short_path_fn(Path::new(orig_local)) {
        let short_cand = short.join(APP_ID);
        if is_ascii_path(&short_cand) && short.is_dir() && writable_fn(&short_cand) {
            return Ok(DataDirResolution {
                data_dir: short_cand,
                fallback: true,
                reason: Some("non_ascii_localappdata".to_string()),
                original_local_appdata: Some(orig_local.to_string()),
            });
        }
    }

    let hash8 = user_hash_8(orig_local);
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Some(pub_dir) = inputs.public_dir.as_deref() {
        candidates.push(PathBuf::from(pub_dir).join("CareerSimDesktop").join(&hash8));
    }
    if let Some(prog_data) = inputs.program_data.as_deref() {
        candidates.push(
            PathBuf::from(prog_data)
                .join("CareerSimDesktop")
                .join(&hash8),
        );
    }
    if let Some(sys_drive) = inputs.system_drive.as_deref() {
        candidates.push(
            normalize_drive_root(sys_drive)
                .join("CareerSimData")
                .join(&hash8),
        );
    }
    if let Some(user_profile) = inputs.user_profile.as_deref() {
        candidates.push(
            PathBuf::from(user_profile)
                .join(".career-sim")
                .join("data")
                .join(&hash8),
        );
    }
    if let Some(home_dir) = inputs.home_dir.as_deref() {
        candidates.push(
            PathBuf::from(home_dir)
                .join(".career-sim")
                .join("data")
                .join(&hash8),
        );
    }

    for cand in candidates {
        if is_ascii_path(&cand) && writable_fn(&cand) {
            return Ok(DataDirResolution {
                data_dir: cand,
                fallback: true,
                reason: Some("non_ascii_localappdata".to_string()),
                original_local_appdata: Some(orig_local.to_string()),
            });
        }
    }

    Err(format!(
        "LOCALAPPDATA 含非 ASCII 字符（{orig_local}），且所有 ASCII 回退数据目录均不可写或无权限。"
    ))
}

/// 数据目录：显式 `CAREER_SIM_DATA_DIR` 不自动回退；默认 `%LOCALAPPDATA%\\<identifier>`
/// 含非 ASCII 字符时，与 `supervisor.py` 按完全一致的顺序自动回退至纯 ASCII 路径。
fn resolve_data_dir_with_fallback() -> Result<DataDirResolution, String> {
    let inputs = FallbackEnvInputs {
        explicit_data_dir: non_empty_env("CAREER_SIM_DATA_DIR"),
        local_appdata: non_empty_env("LOCALAPPDATA").or_else(|| non_empty_env("APPDATA")),
        public_dir: non_empty_env("PUBLIC"),
        program_data: non_empty_env("ProgramData").or_else(|| non_empty_env("PROGRAMDATA")),
        system_drive: non_empty_env("SystemDrive").or_else(|| non_empty_env("SYSTEMDRIVE")),
        user_profile: non_empty_env("USERPROFILE"),
        home_dir: non_empty_env("HOME"),
    };
    resolve_data_dir_with_inputs(&inputs, short_path, is_dir_writable)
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

/// 显式指定的目录不能换成空白档案。桌面锁、日志和 WebView 仍用原路径，
/// supervisor 与 PostgreSQL 只接受指向同一目录的 ASCII 别名。
fn supervisor_data_path(
    data: &Path,
    bases: impl IntoIterator<Item = PathBuf>,
    short_path_fn: impl FnOnce(&Path) -> Option<PathBuf>,
) -> Option<PathBuf> {
    if is_ascii_path(data) {
        return Some(data.to_path_buf());
    }
    let root = data.canonicalize().ok()?;
    let same_dir = |path: &Path| matches!(path.canonicalize(), Ok(p) if p == root);
    if let Some(short) = short_path_fn(data) {
        if is_ascii_path(&short) && same_dir(&short) {
            return Some(short);
        }
    }
    // 只在现有的个人目录下创建链接，不借用公共目录，不覆盖同名目录或断链。
    let tag = sha256_hex(root.to_string_lossy().as_bytes());
    for base in bases {
        if !base.is_absolute() || !is_ascii_path(&base) {
            continue;
        }
        let Ok(base_root) = base.canonicalize() else {
            continue;
        };
        let aliases = base.join("CareerSimDesktop-Paths");
        let expected = base_root.join("CareerSimDesktop-Paths");
        if expected.starts_with(&root)
            || std::fs::create_dir_all(&aliases).is_err()
            || !matches!(aliases.canonicalize(), Ok(p) if p == expected)
        {
            continue;
        }
        for len in [16, 24, 32] {
            let link = aliases.join(&tag[..len]);
            if matches!(link.symlink_metadata(), Err(e) if e.kind() == std::io::ErrorKind::NotFound) {
                let _ = junction::create(data, &link);
            }
            if junction::exists(&link).unwrap_or(false) && same_dir(&link) {
                return Some(link);
            }
        }
    }
    None
}

fn prepare_supervisor_data_path(data: &Path) -> Result<PathBuf, StartupSummary> {
    let bases = ["LOCALAPPDATA", "USERPROFILE", "CAREER_SIM_ALIAS_DIR"]
        .into_iter()
        .filter_map(non_empty_env)
        .map(PathBuf::from);
    supervisor_data_path(data, bases, short_path).ok_or(StartupSummary::DATA_ALIAS)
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
///    旧别名被占用时尝试带安装路径摘要的候选名，核验后复用。junction 不需要管理员权限（区别于 symlink），且只建链接、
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
    let target = backend_dir.join("postgres");
    let Ok(actual_root) = target.canonicalize() else {
        return raw;
    };
    // junction::delete 只移除重解析点，会遗留同名空目录。跨目录升级、断链或用户
    // 自建目录都不应覆盖或删除。先兼容旧别名，再使用与安装路径绑定的独立别名。
    let tag = sha256_hex(actual_root.to_string_lossy().as_bytes());
    let candidates = [
        data_dir.join("pgsql"),
        data_dir.join(format!("pgsql-{}", &tag[..12])),
        data_dir.join(format!("pgsql-{}", &tag[..16])),
    ];
    if let Err(err) = std::fs::create_dir_all(data_dir) {
        eprintln!("[career-sim] 数据目录不可用：{err}");
        return raw;
    }
    for link in candidates {
        let bin = link.join("bin");
        if matches!(link.symlink_metadata(), Err(e) if e.kind() == std::io::ErrorKind::NotFound) {
            if let Err(err) = junction::create(&target, &link) {
                eprintln!("[career-sim] 建立 PostgreSQL 目录链接失败（{err}），检查实际目标");
            }
        }
        // 既有、刚创建、并发创建的路径都必须指向本次随包发布的 PostgreSQL。
        if junction::exists(&link).unwrap_or(false)
            && matches!(link.canonicalize(), Ok(root) if root == actual_root)
            && bin.is_dir()
        {
            return bin;
        }
    }
    eprintln!("[career-sim] 未取得可用的 PostgreSQL ASCII 路径，保留已有目录");
    raw
}

// ---------------------------------------------------------------------------
// 进程启动 / 就绪探测
// ---------------------------------------------------------------------------

/// 启动 supervisor（隐藏进程，stdin 保持管道用于优雅停机）。
fn spawn_supervisor(
    backend_dir: &Path,
    resolution: &DataDirResolution,
    data_dir: &Path,
    ui_dir: Option<&Path>,
    instance: &str,
) -> Result<Child, String> {
    let exe = backend_dir.join(BACKEND_EXE_NAME);
    if !exe.is_file() {
        return Err(format!(
            "找不到随附后端可执行文件：{}\n请先构建桌面随附后端：python services/platform/packaging/build.py",
            exe.display()
        ));
    }
    let pg_bin = resolve_ascii_pg_bin(backend_dir, data_dir);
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
        .env("CAREER_SIM_INSTANCE", instance)
        .env("CAREER_SIM_DATA_DIR", data_dir)
        .env("CAREER_SIM_PG_BIN", &pg_bin);
    if resolution.fallback {
        command.env("CAREER_SIM_DATA_DIR_FALLBACK", "1");
        if let Some(reason) = &resolution.reason {
            command.env("CAREER_SIM_DATA_DIR_REASON", reason);
        }
        if let Some(original) = &resolution.original_local_appdata {
            command.env("CAREER_SIM_ORIGINAL_LOCALAPPDATA", original);
        }
    }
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

/// `GET /readyz`：确认 API 真的在服务（用裸 TCP + 手写 HTTP，不引第三方依赖）。
fn ready_for_instance(port: u16, instance: &str) -> bool {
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
        format!("GET /readyz HTTP/1.0\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n");
    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }
    let mut head = String::new();
    if stream.take(8192).read_to_string(&mut head).is_err() {
        return false;
    }
    let mut fields = head.lines();
    let ok = fields.next().and_then(|line| line.split_whitespace().nth(1)) == Some("200");
    ok && fields.take_while(|line| !line.is_empty()).any(|line| {
        line.split_once(':').is_some_and(|(key, value)| {
            key.eq_ignore_ascii_case("X-Career-Instance") && value.trim() == instance
        })
    })
}

// ---------------------------------------------------------------------------
// 加载窗口 UI（Rust 壳绘制，取值与 design.md §1 令牌一致）
// ---------------------------------------------------------------------------

/// 注入加载窗口内容（窗口以 `about:blank` 创建，避免 data: URL 被 Tauri 拒绝）。
fn loading_bootstrap_script() -> String {
    format!("({})();", include_str!("loading.js"))
}

/// 本机错误与可复制摘要分开传递。原始错误只用于 textContent 展示。
fn loading_error_script(message: &str, summary: &StartupSummary) -> String {
    let failure = serde_json::json!({ "localMessage": message, "summary": summary.text() });
    format!("({})({failure});", include_str!("loading.js"))
}

fn format_main_window_error_message(error: &str, logs_dir: &Path) -> String {
    format!("无法打开应用主窗口：{error}\n日志目录：{}", logs_dir.display())
}

fn format_supervisor_crash_message(code: i32, logs_dir: &Path) -> String {
    format!(
        "本地服务意外退出（退出码 {code}），当前服务已停止。请重启应用或查看日志：\n{}",
        logs_dir.display()
    )
}

fn loading_closing_script() -> String {
    r#"(function () {
  window.__CS_LOADING_CLOSING__ = true;
  function applyClosing() {
    try {
      var title = document.getElementById('cs-title');
      var hint = document.getElementById('cs-hint');
      var cancel = document.getElementById('cs-cancel');
      var diagnostic = document.getElementById('cs-diagnostic');
      var copy = document.getElementById('cs-copy');
      if (diagnostic) diagnostic.hidden = true;
      if (copy) copy.hidden = true;
      if (title) title.textContent = '正在停止本地服务…';
      if (hint) hint.textContent = '正在安全关闭本地数据库与后台进程，请稍候…';
      if (cancel) {
        cancel.disabled = true;
        cancel.textContent = '正在关闭…';
      }
    } catch (error) {}
  }
  if (document.readyState === 'loading' || !document.body) {
    document.addEventListener('DOMContentLoaded', applyClosing, { once: true });
  } else {
    applyClosing();
  }
})();"#
        .to_string()
}

fn main_closing_script() -> String {
    r#"(function () {
  function mountClosing() {
    try {
      if (!document.body) return;
      if (document.getElementById('cs-closing-overlay')) return;
      var overlay = document.createElement('div');
      overlay.id = 'cs-closing-overlay';
      overlay.setAttribute('role', 'status');
      overlay.setAttribute('aria-live', 'polite');
      overlay.style.cssText =
        'position:fixed;inset:0;z-index:2147483647;background:rgba(19,26,38,0.72);' +
        'display:flex;align-items:center;justify-content:center;padding:24px;';
      var card = document.createElement('div');
      card.style.cssText =
        'max-width:420px;width:100%;background:#FFFFFF;color:#131A26;border-radius:10px;' +
        'padding:24px;box-shadow:0 16px 40px rgba(0,0,0,0.28);font-family:system-ui,sans-serif;';
      var heading = document.createElement('p');
      heading.style.cssText = 'margin:0 0 8px;font-size:18px;font-weight:600;';
      heading.textContent = '正在安全关闭本地服务，请稍候…';
      var detail = document.createElement('p');
      detail.style.cssText = 'margin:0;font-size:14px;color:#4B586D;line-height:1.6;';
      detail.textContent = '正在保存并关闭本地数据库与后台进程，完成后将自动退出。';
      card.appendChild(heading);
      card.appendChild(detail);
      overlay.appendChild(card);
      document.body.appendChild(overlay);
    } catch (error) {}
  }
  if (document.readyState === 'loading' || !document.body) {
    document.addEventListener('DOMContentLoaded', mountClosing, { once: true });
  } else {
    mountClosing();
  }
})();"#
        .to_string()
}

fn main_crash_notice_script(message: &str) -> String {
    let message_json = serde_json::to_string(message).unwrap_or_else(|_| "\"本地服务已意外停止\"".to_string());
    format!(
        r#"(function () {{
  function mountCrash() {{
    try {{
      if (!document.body) return;
      var existing = document.getElementById('cs-crash-overlay');
      if (existing) {{
        var bodyEl = document.getElementById('cs-crash-message');
        if (bodyEl) bodyEl.textContent = {message_json};
        return;
      }}
      var overlay = document.createElement('div');
      overlay.id = 'cs-crash-overlay';
      overlay.setAttribute('role', 'alertdialog');
      overlay.setAttribute('aria-modal', 'true');
      overlay.setAttribute('aria-labelledby', 'cs-crash-title');
      overlay.style.cssText =
        'position:fixed;inset:0;z-index:2147483647;background:rgba(19,26,38,0.82);' +
        'display:flex;align-items:center;justify-content:center;padding:24px;';
      var card = document.createElement('div');
      card.style.cssText =
        'max-width:480px;width:100%;background:#FFFFFF;color:#131A26;border-radius:10px;' +
        'padding:24px;box-shadow:0 16px 40px rgba(0,0,0,0.32);font-family:system-ui,sans-serif;';
      var heading = document.createElement('h2');
      heading.id = 'cs-crash-title';
      heading.style.cssText = 'margin:0 0 12px;font-size:18px;font-weight:600;color:#9E1C28;';
      heading.textContent = '本地服务已意外停止';
      var body = document.createElement('p');
      body.id = 'cs-crash-message';
      body.style.cssText = 'margin:0 0 20px;font-size:14px;color:#2E3A4D;line-height:1.6;white-space:pre-line;word-break:break-word;';
      body.textContent = {message_json};
      var btn = document.createElement('button');
      btn.id = 'cs-crash-exit';
      btn.type = 'button';
      btn.textContent = '退出应用';
      btn.style.cssText =
        'padding:8px 20px;font:inherit;font-size:14px;font-weight:600;color:#FFFFFF;' +
        'background:#2C4E92;border:none;border-radius:6px;cursor:pointer;';
      btn.addEventListener('click', function () {{ window.close(); }});
      card.appendChild(heading);
      card.appendChild(body);
      card.appendChild(btn);
      overlay.appendChild(card);
      document.body.appendChild(overlay);
      btn.focus();
    }} catch (error) {{}}
  }}
  if (document.readyState === 'loading' || !document.body) {{
    document.addEventListener('DOMContentLoaded', mountCrash, {{ once: true }});
  }} else {{
    mountCrash();
  }}
}})();"#,
        message_json = message_json,
    )
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum CloseAction {
    AllowClose,
    PreventAndShowClosingOnly,
    PreventAndShutdown,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum WatchdogExitAction {
    Ignore,
    WaitForMain,
    SurfaceOnMain,
    SurfaceOnLoadingOrMain,
}

fn decide_watchdog_exit_action(
    shutting_down: bool,
    startup_failed: bool,
    main_created: bool,
    waited_for_main: bool,
) -> WatchdogExitAction {
    if shutting_down || startup_failed {
        return WatchdogExitAction::Ignore;
    }
    if main_created {
        return WatchdogExitAction::SurfaceOnMain;
    }
    if waited_for_main {
        WatchdogExitAction::SurfaceOnLoadingOrMain
    } else {
        WatchdogExitAction::WaitForMain
    }
}

fn decide_window_close_action(
    label: &str,
    main_created: bool,
    has_service: bool,
    already_shutting_down: bool,
) -> CloseAction {
    let target_close = label == MAIN_WINDOW || (label == LOADING_WINDOW && !main_created);
    if !target_close {
        return CloseAction::AllowClose;
    }
    if !has_service {
        return CloseAction::AllowClose;
    }
    if already_shutting_down {
        CloseAction::PreventAndShowClosingOnly
    } else {
        CloseAction::PreventAndShutdown
    }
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

fn is_windows_reserved_stem(filename: &str) -> bool {
    let stem = filename.split('.').next().unwrap_or("");
    let upper = stem.to_ascii_uppercase();
    if matches!(upper.as_str(), "CON" | "PRN" | "AUX" | "NUL") {
        return true;
    }
    let bytes = upper.as_bytes();
    bytes.len() == 4
        && (bytes.starts_with(b"COM") || bytes.starts_with(b"LPT"))
        && (b'1'..=b'9').contains(&bytes[3])
}

fn validate_save_filename(filename: &str) -> Result<(), String> {
    let trimmed = filename.trim();
    if trimmed.is_empty()
        || filename != trimmed
        || trimmed == "."
        || trimmed == ".."
        || trimmed.ends_with('.')
        || filename.contains("..")
        || filename.contains(['/', '\\', ':', '\0', '<', '>', '"', '|', '?', '*'])
        || filename.chars().any(|ch| ch.is_control())
        || is_windows_reserved_stem(trimmed)
    {
        return Err("文件名无效，请重新导出。".into());
    }
    Ok(())
}

fn validate_save_json(contents: &str) -> Result<(), String> {
    serde_json::from_str::<serde_json::Value>(contents)
        .map(|_| ())
        .map_err(|_| "导出内容不是有效的 JSON。".to_string())
}

fn write_save_json_to_path(target: &Path, contents: &str) -> Result<bool, String> {
    std::fs::write(target, contents.as_bytes())
        .map(|_| true)
        .map_err(|error| format!("文件写入失败，请检查目录权限和可用空间：{error}"))
}

/// 只写入用户在系统保存对话框中选择的文件；取消不算成功，也不算错误。
/// 当测试环境设置 `CAREER_SIM_TEST_SAVE_PATH` 时，在校验文件名与 JSON 后直写该路径。
#[tauri::command]
async fn save_json_file(
    window: tauri::WebviewWindow,
    filename: String,
    contents: String,
) -> Result<bool, String> {
    if window.label() != MAIN_WINDOW {
        return Err("只能从主窗口保存文件。".into());
    }
    validate_save_filename(&filename)?;
    validate_save_json(&contents)?;

    if let Some(test_path) = std::env::var_os("CAREER_SIM_TEST_SAVE_PATH") {
        if !test_path.is_empty() {
            let target = PathBuf::from(test_path);
            return tauri::async_runtime::spawn_blocking(move || {
                write_save_json_to_path(&target, &contents)
            })
            .await
            .map_err(|error| format!("保存任务失败：{error}"))?;
        }
    }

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
    let filter: Vec<u16> =
        "研究回执与 JSON 文件 (*.career-sim-receipt.json;*.json)\0*.career-sim-receipt.json;*.json\0\0"
            .encode_utf16()
            .collect();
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

fn cdp_remote_debugging_enabled() -> bool {
    std::env::var("WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS")
        .map(|val| val.contains("--remote-debugging-port"))
        .unwrap_or(false)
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

fn ensure_webview_userprofile_appdata() {
    #[cfg(windows)]
    if let Some(user_profile) = non_empty_env("USERPROFILE") {
        let appdata = PathBuf::from(user_profile).join("AppData");
        for sub in ["Local", "LocalLow", "Roaming"] {
            let _ = std::fs::create_dir_all(appdata.join(sub));
        }
    }
}

fn build_main_window(
    handle: &AppHandle,
    url: Url,
    data_dir: &Path,
    initialization_script: Option<String>,
) -> Result<tauri::webview::WebviewWindow, String> {
    ensure_webview_userprofile_appdata();
    let webview_dir = data_dir.join("webview");
    let _ = std::fs::create_dir_all(&webview_dir);
    let mut builder = WebviewWindowBuilder::new(handle, MAIN_WINDOW, WebviewUrl::External(url))
        .title(window_title())
        .data_directory(webview_dir)
        .inner_size(MAIN_SIZE.0, MAIN_SIZE.1)
        .min_inner_size(MAIN_MIN_SIZE.0, MAIN_MIN_SIZE.1)
        .center();
    if let Some(script) = initialization_script {
        builder = builder.initialization_script(script);
    }
    builder.build().map_err(|error| error.to_string())
}

// 只持有文件句柄。崩溃或退出后 Windows 自动释放独占权，旧文件无需清理。
fn claim_desktop(dir: &Path) -> std::io::Result<std::fs::File> {
    std::fs::create_dir_all(dir)?;
    let mut options = std::fs::OpenOptions::new();
    options.create(true).truncate(false).write(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        options.share_mode(0);
    }
    options.open(dir.join("desktop.lock"))
}

fn activate_if_requested(handle: &AppHandle, dir: &Path) {
    let request = dir.join("activate.request");
    if request.exists() {
        if let Some(win) = handle.get_webview_window(MAIN_WINDOW)
            .or_else(|| handle.get_webview_window(LOADING_WINDOW))
        {
            let _ = std::fs::remove_file(request);
            let _ = win.unminimize();
            let _ = win.show();
            let _ = win.set_focus();
        }
    }
}

// supervisor 只写两行。兼容 Windows CRLF，忽略其他实例、未完整写入或附有额外行的记录。
fn launch_record<'a>(record: &'a str, instance: &str) -> Option<&'a str> {
    let mut lines = record.lines();
    if instance.is_empty() || lines.next()? != instance {
        return None;
    }
    let body = lines.next()?;
    (!body.is_empty() && !body.contains('\r') && lines.next().is_none()).then_some(body)
}

// 只从静态白名单返回阶段名，不把记录中的字符串拼进可分享摘要。
fn known_phase(phase: &str) -> Option<&'static str> {
    [
        "检查安装和数据路径",
        "检查数据库目录",
        "初始化本地数据库",
        "启动数据库",
        "数据库迁移与题库导入",
        "启动 API 和后台任务",
        "写入服务运行信息",
    ]
    .into_iter()
    .find(|&name| name == phase)
}

fn launch_phase(record: &str, instance: &str) -> Option<&'static str> {
    known_phase(launch_record(record, instance)?)
}

fn startup_detail(dir: &Path, instance: &str) -> String {
    let record = std::fs::read_to_string(dir.join("logs/startup-error.txt")).unwrap_or_default();
    launch_record(&record, instance)
        .map(|detail| format!("\n{detail}"))
        .unwrap_or_default()
}

struct StartupSummary {
    phase: &'static str,
    kind: &'static str,
    advice: &'static str,
}

impl StartupSummary {
    const LOG_PERMISSION: Self = Self {
        phase: "准备启动日志",
        kind: "日志写入权限不足",
        advice: "请检查当前账号能否在数据目录创建日志目录并追加日志。请保留原数据。",
    };
    const LOG_UNAVAILABLE: Self = Self {
        phase: "准备启动日志",
        kind: "日志位置不可用",
        advice: "请检查可用磁盘空间及日志位置是否被同名文件或目录占用。请保留原数据。",
    };
    const DATA_ALIAS: Self = Self {
        phase: "检查安装和数据路径",
        kind: "无法验证原数据目录的英文路径别名",
        advice: "未切换档案。请保留原数据目录，在本机新建仅自己可写的纯英文目录，将 CAREER_SIM_ALIAS_DIR 设为该目录的绝对路径后重试。",
    };
    const SPAWN: Self = Self {
        phase: "启动本地服务进程",
        kind: "进程未能启动",
        advice: "请核对安装是否完整，以及当前账号能否运行随附的本地服务。",
    };
    const MAIN_WINDOW: Self = Self {
        phase: "打开主窗口",
        kind: "主窗口创建失败",
        advice: "请检查 WebView2 运行时和可用磁盘空间。",
    };

    fn timeout(phase: &str) -> Self {
        Self {
            phase: known_phase(phase).unwrap_or("阶段未知"),
            kind: "本地服务启动超时",
            advice: "请先退出，等服务停止后重试。如仍超时，请在本机核对同一时段的日志。",
        }
    }

    fn exited(last_phase: Option<&'static str>, local_detail: &str, code: Option<&str>) -> Self {
        // 进程可能在下轮阶段轮询前就退出。优先使用本次失败标记中的确切阶段。
        let failure = local_detail.strip_prefix('\n').and_then(|line| line.split_once("失败："));
        let (phase, reason) = failure
            .and_then(|(stage, reason)| {
                let stage = match stage {
                    "获取数据目录独占权" => "获取数据目录独占权",
                    "监测本地服务" => "监测本地服务",
                    _ => known_phase(stage)?,
                };
                Some((stage, reason))
            })
            .unwrap_or((last_phase.and_then(known_phase).unwrap_or("阶段未知"), ""));
        // 新版只依赖稳定错误码。无本次记录时才兼容旧版的中文文案。
        let (kind, advice) = startup_advice(code.unwrap_or_else(|| legacy_error_code(phase, reason)));
        Self { phase, kind, advice }
    }

    fn text(&self) -> String {
        format!(
            "雏雁计划 v{} · 启动失败\n阶段：{}\n类型：{}\n建议：{}",
            env!("CARGO_PKG_VERSION"), self.phase, self.kind, self.advice
        )
    }
}

// 只匹配 supervisor.record_failure 写入的已知前缀。不能靠退出码、文件路径或历史日志猜测原因。
fn legacy_error_code(phase: &str, reason: &str) -> &'static str {
    let prefix = |value: &str| reason.starts_with(value);
    let timed_out = |name: &str| {
        reason.strip_prefix(name)
            .and_then(|s| s.split_once("s 内未就绪"))
            .is_some_and(|(seconds, _)| seconds.trim_end_matches(".0").parse::<u32>().is_ok())
    };
    let ports_busy = || {
        reason.split_once(" 全部被占用，无法启动本地服务")
            .and_then(|(range, _)| range.split_once('–'))
            .is_some_and(|(first, last)| first.parse::<u16>().is_ok() && last.parse::<u16>().is_ok())
    };
    match phase {
        "获取数据目录独占权" if prefix("此目录的本地服务已在运行") => "SERVICE_ACTIVE",
        _ if prefix("文件持续被占用") => "FILE_BUSY",
        _ if prefix("当前账号无权操作该目录") || reason == "PermissionError" => "ACCESS_DENIED",
        "检查安装和数据路径" if prefix("数据目录 含非 ASCII 字符") || prefix("PostgreSQL bin/ 目录 含非 ASCII 字符") => "PATH_UNSUPPORTED",
        "检查数据库目录" if prefix("数据库目录非空但缺少 PG_VERSION") => "PGDATA_INCOMPLETE",
        "初始化本地数据库" if prefix("initdb 退出码 ") || prefix("初始化未生成 PG_VERSION") => "INITDB_FAILED",
        "启动数据库" if prefix("数据库仍在运行") => "POSTGRES_ACTIVE",
        "启动数据库" | "启动 API 和后台任务" if ports_busy() || prefix("系统未能分配本地端口") => "PORT_UNAVAILABLE",
        "启动数据库" if prefix("postgres 提前退出") => "POSTGRES_EXITED",
        "启动数据库" if timed_out("postgres 在 ") => "POSTGRES_TIMEOUT",
        "数据库迁移与题库导入" if prefix("alembic upgrade head 退出码 ") => "MIGRATION_FAILED",
        "数据库迁移与题库导入" if prefix("seed 退出码 ") => "SEED_FAILED",
        "启动 API 和后台任务" if timed_out("api 在 ") => "API_TIMEOUT",
        "启动 API 和后台任务" if prefix("api 提前退出") => "API_EXITED",
        "启动 API 和后台任务" if prefix("worker 提前退出") => "WORKER_EXITED",
        _ => "UNKNOWN",
    }
}

fn startup_advice(code: &str) -> (&'static str, &'static str) {
    match code {
        "SERVICE_ACTIVE" => ("已有实例", "请确认上一个窗口已正常关闭，稍后再试。不要删除锁文件。"),
        "FILE_BUSY" => ("文件占用", "请关闭其他安装或升级窗口，稍后再试。保留原数据目录。"),
        "ACCESS_DENIED" => ("目录或文件权限", "请检查当前账号对安装目录和数据目录的读写权限。"),
        "PATH_UNSUPPORTED" => ("路径兼容性", "请保留原数据，由维护人员核对安装路径和数据目录。"),
        "PGDATA_INCOMPLETE" => ("数据库目录不完整", "请保留原目录和备份，由维护人员检查。不要删除或重新初始化数据库。"),
        "INITDB_FAILED" => ("数据库初始化", "请保留原数据，由维护人员在本机核对初始化日志。"),
        "POSTGRES_ACTIVE" => ("已有实例", "请等待上一个实例关闭后重试。不要删除数据库锁文件。"),
        "PORT_UNAVAILABLE" => ("端口不可用", "请确认是否存在重复启动的窗口，稍后再试。"),
        "POSTGRES_EXITED" => ("数据库进程提前退出", "请在本机核对同一时段的数据库日志，保留原数据。"),
        "POSTGRES_TIMEOUT" => ("数据库等待超时", "请检查磁盘空间，并在本机核对数据库日志。"),
        "MIGRATION_FAILED" => ("数据库迁移", "请保留原库和备份，由维护人员核对升级前后的版本。"),
        "SEED_FAILED" => ("题库导入", "请保留原库，核对安装包和题库是否完整。"),
        "API_TIMEOUT" => ("接口等待超时", "请在本机核对同一时段的接口日志。"),
        "API_EXITED" => ("接口进程提前退出", "请在本机核对同一时段的接口日志。"),
        "WORKER_EXITED" => ("后台任务提前退出", "请在本机核对同一时段的后台任务日志。"),
        "POSTGRES_OWNER_UNKNOWN" => ("数据库进程状态未知", "请保留数据库锁文件，核对上一实例是否已正常关闭。"),
        "POSTGRES_FAILED" => ("启动数据库失败", "请保留原库，在本机核对数据库日志。"),
        "DATABASE_FAILED" => ("创建或检查数据库失败", "请保留原库，在本机核对数据库日志和磁盘空间。"),
        "SERVICE_FAILED" => ("本地进程启动失败", "请核对安装和本机的接口、后台任务日志。"),
        _ => ("原因待确认", "仅凭退出码无法确定原因。请保留数据，核对本次启动时的本机日志。"),
    }
}

// supervisor.py 在写入任何日志之前失败，只有本次子进程专用的退出值可以表明原因。
fn log_startup_failure(code: i32) -> Option<StartupSummary> {
    match code {
        81 => Some(StartupSummary::LOG_PERMISSION),
        82 => Some(StartupSummary {
            phase: "准备启动日志",
            kind: "日志文件被占用",
            advice: "请关闭其他安装或升级窗口，稍后再试。请保留原数据。",
        }),
        83 => Some(StartupSummary::LOG_UNAVAILABLE),
        _ => None,
    }
}

fn log_access_error(error: &std::io::Error) -> Option<StartupSummary> {
    // 短暂的 Windows 共享冲突交给 supervisor 有界重试，不在 WebView 线程等待。
    #[cfg(windows)]
    if matches!(error.raw_os_error(), Some(32 | 33)) {
        return None;
    }
    Some(if error.kind() == std::io::ErrorKind::PermissionDenied {
        StartupSummary::LOG_PERMISSION
    } else {
        StartupSummary::LOG_UNAVAILABLE
    })
}

fn prepare_supervisor_log(dir: &Path) -> Result<(), StartupSummary> {
    let logs = dir.join("logs");
    let path = logs.join("supervisor.log");
    if path.is_dir() {
        return Err(StartupSummary::LOG_UNAVAILABLE);
    }
    // 在桌面独占锁内验证追加权限，不读取、截短或删除已有日志，启动子进程前释放句柄。
    let check = std::fs::create_dir_all(&logs).and_then(|_| {
        std::fs::OpenOptions::new().append(true).create(true).open(path)
    });
    match check.err().as_ref().and_then(log_access_error) {
        Some(failure) => Err(failure),
        None => Ok(()),
    }
}

fn startup_exit_diagnostic(dir: &Path, instance: &str) -> (String, StartupSummary) {
    let phase = std::fs::read_to_string(dir.join("logs/startup-stage.txt"))
        .ok()
        .and_then(|record| launch_phase(&record, instance));
    let local = startup_detail(dir, instance);
    let record = std::fs::read_to_string(dir.join("logs/startup-code.txt")).unwrap_or_default();
    let summary = StartupSummary::exited(phase, &local, launch_record(&record, instance));
    (local, summary)
}

/// 数据目录或 WebView2 本身不可用时，不能依赖网页或隐藏的控制台给出错误。
fn report_window_error(message: &str) {
    eprintln!("[career-sim] {message}");
    #[cfg(windows)]
    if !cdp_remote_debugging_enabled() {
        #[link(name = "user32")]
        extern "system" {
            fn MessageBoxW(owner: isize, text: *const u16, title: *const u16, flags: u32) -> i32;
        }
        let text: Vec<u16> = message.encode_utf16().chain([0]).collect();
        let title: Vec<u16> = "职业情境模拟平台 · 本地服务异常\0".encode_utf16().collect();
        // 两个以 NUL 结尾的缓冲区在同步对话框关闭前保持有效。MB_OK | MB_ICONERROR。
        unsafe { MessageBoxW(0, text.as_ptr(), title.as_ptr(), 0x10) };
    }
}

// 首次导航可能比进程退出更晚完成。仅在本次应用进程内保留首个失败画面，供加载页重放。
#[derive(Default)]
struct LoadingFailure(std::sync::OnceLock<String>);

fn show_startup_error(window: &tauri::WebviewWindow, message: &str, summary: &StartupSummary) {
    let failure = window.state::<LoadingFailure>();
    let script = failure.0.get_or_init(|| loading_error_script(message, summary));
    let _ = window.set_title("本地服务启动失败");
    let _ = window.set_size(tauri::LogicalSize::new(540.0, 430.0));
    let _ = window.center();
    if let Err(error) = window.eval(script) {
        report_window_error(&format!("{message}\n无法更新启动窗口：{error}"));
    }
}

// 与 supervisor 共用按实例追加的本地时间线。桌面只用本进程的单调钟，
// service_ready 包含后端所有子步骤，不能与它们相加。
fn log_startup_time(
    dir: &Path, instance: &str, phase: &str, started: Instant, previous: Instant, now: Instant,
) {
    let event = serde_json::json!({
        "instanceId": instance,
        "phase": phase,
        "status": "ok",
        "durationMs": now.duration_since(previous).as_millis(),
        "elapsedMs": now.duration_since(started).as_millis(),
    });
    if let Ok(mut file) = std::fs::OpenOptions::new()
        .create(true).append(true).open(dir.join("logs/startup-timing.jsonl"))
    {
        let _ = writeln!(file, "{event}");
    }
}

struct StartupClock {
    dir: PathBuf,
    instance: String,
    port: u16,
    started: Instant,
    ready: Instant,
    reported: AtomicBool,
}

impl StartupClock {
    fn interactive(&self, label: &str, url: &Url, instance: &str) {
        if label != MAIN_WINDOW || self.instance != instance || url.scheme() != "http"
            || url.host_str() != Some("127.0.0.1") || url.port_or_known_default() != Some(self.port)
            || self.reported.swap(true, Ordering::Relaxed)
        {
            return;
        }
        log_startup_time(&self.dir, &self.instance, "first_interactive",
                         self.started, self.ready, Instant::now());
    }
}

// 页面只发信号。日志路径、时间和端口均来自壳，刷新或重复导航不会重复计时。
#[tauri::command]
async fn first_interactive(window: tauri::WebviewWindow, instance_id: String) {
    if let (Some(clock), Ok(url)) = (window.try_state::<StartupClock>(), window.url()) {
        clock.interactive(window.label(), &url, &instance_id);
    }
}

fn main() {
    let desktop_started = Instant::now();
    // —— 跨阶段共享句柄：setup 里填入子进程，窗口事件里用来优雅停机 ——
    let backend: Arc<Mutex<Backend>> = Arc::new(Mutex::new(Backend::empty()));
    let main_created = Arc::new(AtomicBool::new(false));
    let startup_failed = Arc::new(AtomicBool::new(false));
    let shutting_down = Arc::new(AtomicBool::new(false));
    let has_service = Arc::new(AtomicBool::new(false));

    tauri::Builder::default()
        .manage(LoadingFailure::default())
        .invoke_handler(tauri::generate_handler![cancel_startup, save_json_file, first_interactive])
        .setup({
            let backend = Arc::clone(&backend);
            let main_created = Arc::clone(&main_created);
            let startup_failed = Arc::clone(&startup_failed);
            let shutting_down = Arc::clone(&shutting_down);
            let has_service = Arc::clone(&has_service);
            move |app| {
                let handle = app.handle().clone();

                // ---- dev 模式：直接加载 Next dev server，跳过 supervisor -----
                if let Some(url) = dev_url() {
                    let dev_data = resolve_data_dir_with_fallback()
                        .map(|r| r.data_dir)
                        .unwrap_or_else(|_| PathBuf::from(".career-sim").join("data"));
                    if let Err(error) = build_main_window(&handle, url, &dev_data, None) {
                        eprintln!("[career-sim] 创建主窗口失败：{error}");
                    } else {
                        main_created.store(true, Ordering::SeqCst);
                    }
                    return Ok(());
                }

                // ---- 全栈模式：先解析纯 ASCII 数据目录（也用于 WebView2 数据目录） ----
                let resolution = match resolve_data_dir_with_fallback() {
                    Ok(res) => res,
                    Err(message) => {
                        report_window_error(&message);
                        std::process::exit(1);
                    }
                };
                let data_dir = resolution.data_dir.clone();
                match claim_desktop(&data_dir) {
                    Ok(lock) => { app.manage(lock); }
                    Err(err) if err.raw_os_error() == Some(32) => {
                        let _ = std::fs::OpenOptions::new().create_new(true).write(true)
                            .open(data_dir.join("activate.request"));
                        std::process::exit(0);
                    }
                    Err(err) => {
                        report_window_error(&format!("无法锁定数据目录 {}：{err}", data_dir.display()));
                        std::process::exit(1);
                    }
                }
                let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)
                    .unwrap_or_default().as_nanos();
                let instance = format!("{}-{stamp}", std::process::id());
                let backend_dir = resolve_backend_dir(&handle);
                let ui_dir = resolve_ui_dir(&backend_dir);

                // 若启用了 WebView2 CDP 远程调试（自动化 E2E），跳过创建 about:blank 加载窗口，
                // 避免 CDP `/json/list` 抢先连接到不具备 `save-json` 权限的加载窗口。
                let loading = if cdp_remote_debugging_enabled() {
                    None
                } else {
                    ensure_webview_userprofile_appdata();
                    let webview_dir = data_dir.join("webview");
                    let _ = std::fs::create_dir_all(&webview_dir);
                    match WebviewWindowBuilder::new(
                        &handle,
                        LOADING_WINDOW,
                        WebviewUrl::External("about:blank".parse().expect("about:blank 可解析")),
                    )
                    .title("正在启动本地服务…")
                    .data_directory(webview_dir)
                    .inner_size(520.0, 260.0)
                    .on_page_load(|window, page| {
                        if matches!(page.event(), tauri::webview::PageLoadEvent::Finished)
                            && page.url().as_str() == "about:blank"
                        {
                            let failure = window.state::<LoadingFailure>();
                            let _ = match failure.0.get() {
                                Some(script) => window.eval(script),
                                None => window.eval(loading_bootstrap_script()),
                            };
                        }
                    })
                    .resizable(false)
                    .always_on_top(true)
                    .center()
                    .build()
                    {
                        Ok(window) => {
                            let _ = window.eval(loading_bootstrap_script());
                            Some(window)
                        }
                        Err(error) => {
                            report_window_error(&format!("无法创建启动窗口，请检查 WebView2 运行时：{error}"));
                            std::process::exit(1);
                        }
                    }
                };

                let launch = prepare_supervisor_log(&data_dir)
                    .and_then(|_| prepare_supervisor_data_path(&data_dir))
                    .map_err(|summary| (format!("{}失败：{}。", summary.phase, summary.kind), summary))
                    .and_then(|alias| {
                        spawn_supervisor(&backend_dir, &resolution, &alias, ui_dir.as_deref(), &instance)
                            .map_err(|message| (message, StartupSummary::SPAWN))
                    });
                let child = match launch {
                    Ok(child) => child,
                    Err((message, summary)) => {
                        startup_failed.store(true, Ordering::SeqCst);
                        let message = format!("{message}\n日志目录：{}", data_dir.join("logs").display());
                        eprintln!("[career-sim] {message}");
                        if let Some(win) = &loading {
                            show_startup_error(win, &message, &summary);
                        } else {
                            std::process::exit(1);
                        }
                        return Ok(());
                    }
                };
                let spawned = Instant::now();
                log_startup_time(&data_dir, &instance, "desktop_prepare", desktop_started, desktop_started, spawned);
                if let Ok(mut guard) = backend.lock() {
                    *guard = Backend::new(child);
                    has_service.store(true, Ordering::SeqCst);
                }

                // ---- 就绪轮询 + 看门狗（独立线程，不阻塞事件循环） -----------
                let backend_for_thread = Arc::clone(&backend);
                let main_created_for_thread = Arc::clone(&main_created);
                let startup_failed_for_thread = Arc::clone(&startup_failed);
                let shutting_down_for_thread = Arc::clone(&shutting_down);
                let has_service_for_thread = Arc::clone(&has_service);
                let handle_for_thread = handle.clone();
                std::thread::spawn(move || {
                    let started = Instant::now();
                    let mut shown_phase = String::new();
                    loop {
                        if shutting_down_for_thread.load(Ordering::SeqCst) {
                            return;
                        }
                        activate_if_requested(&handle_for_thread, &data_dir);
                        let early_exit = backend_for_thread
                            .lock()
                            .ok()
                            .and_then(|mut guard| guard.exited());
                        if let Some(code) = early_exit {
                            has_service_for_thread.store(false, Ordering::SeqCst);
                            startup_failed_for_thread.store(true, Ordering::SeqCst);
                            let (detail, summary) = match log_startup_failure(code) {
                                Some(summary) => (format!("\n{}失败：{}。", summary.phase, summary.kind), summary),
                                None => startup_exit_diagnostic(&data_dir, &instance),
                            };
                            let message = format!(
                                "本地服务进程提前退出（退出码 {code}）。{detail}\n日志目录：{}",
                                data_dir.join("logs").display()
                            );
                            eprintln!("[career-sim] {message}");
                            if let Some(win) = &loading {
                                show_startup_error(win, &message, &summary);
                            } else {
                                std::process::exit(1);
                            }
                            return;
                        }
                        if let (Some(win), Ok(record)) = (
                            &loading,
                            std::fs::read_to_string(data_dir.join("logs/startup-stage.txt")),
                        ) {
                            if let Some(stage) = launch_phase(&record, &instance) {
                                if stage != shown_phase {
                                    let label = serde_json::json!(format!("正在{}…", stage));
                                    let js = format!(
                                        "const el = document.getElementById('cs-title'); if(el && !window.__CS_LOADING_ERROR__ && !window.__CS_LOADING_CLOSING__) el.textContent = {label};"
                                    );
                                    if win.eval(format!("(() => {{ {js} }})()")).is_ok() {
                                        shown_phase = stage.to_owned();
                                    }
                                }
                            }
                        }
                        if let Some(info) = read_runtime(&data_dir) {
                            if info.instance_id.as_deref() == Some(instance.as_str())
                                && ready_for_instance(info.port, &instance) {
                                let ready = Instant::now();
                                log_startup_time(&data_dir, &instance, "service_ready", desktop_started, spawned, ready);
                                handle_for_thread.manage(StartupClock {
                                    dir: data_dir.clone(),
                                    instance: instance.clone(),
                                    port: info.port,
                                    started: desktop_started,
                                    ready,
                                    reported: AtomicBool::new(false),
                                });
                                let script = runtime_injection_script(&info);
                                let handle_for_main = handle_for_thread.clone();
                                let main_created_for_main = Arc::clone(&main_created_for_thread);
                                let startup_failed_for_main = Arc::clone(&startup_failed_for_thread);
                                let shutting_down_for_main = Arc::clone(&shutting_down_for_thread);
                                let has_service_for_main = Arc::clone(&has_service_for_thread);
                                let backend_for_main = Arc::clone(&backend_for_thread);
                                let data_dir_for_main = data_dir.clone();
                                let dispatch = handle_for_thread.run_on_main_thread(move || {
                                    // 从就绪探测到 UI 队列执行之间，用户仍可能取消启动。
                                    if shutting_down_for_main.load(Ordering::SeqCst)
                                        || startup_failed_for_main.load(Ordering::SeqCst)
                                    {
                                        return;
                                    }
                                    let handle_main_window_failure = |err_text: String| {
                                        startup_failed_for_main.store(true, Ordering::SeqCst);
                                        let message = format_main_window_error_message(
                                            &err_text,
                                            &data_dir_for_main.join("logs"),
                                        );
                                        eprintln!("[career-sim] {message}");
                                        if let Some(loading_win) =
                                            handle_for_main.get_webview_window(LOADING_WINDOW)
                                        {
                                            show_startup_error(&loading_win, &message, &StartupSummary::MAIN_WINDOW);
                                        } else {
                                            shutting_down_for_main.store(true, Ordering::SeqCst);
                                            std::thread::spawn(move || {
                                                shutdown_backend(
                                                    &backend_for_main,
                                                    &has_service_for_main,
                                                );
                                                std::process::exit(1);
                                            });
                                        }
                                    };
                                    let url = match format!("http://127.0.0.1:{}/", info.port)
                                        .parse()
                                    {
                                        Ok(url) => url,
                                        Err(error) => {
                                            handle_main_window_failure(format!(
                                                "构造主窗口 URL 失败：{error}"
                                            ));
                                            return;
                                        }
                                    };
                                    match build_main_window(
                                        &handle_for_main,
                                        url,
                                        &data_dir_for_main,
                                        Some(script.clone()),
                                    ) {
                                        Ok(window) => {
                                            // 任务要求的注入方式：就绪后再补一次 eval。
                                            let _ = window.eval(&script);
                                            main_created_for_main.store(true, Ordering::SeqCst);
                                            if let Some(loading_win) =
                                                handle_for_main.get_webview_window(LOADING_WINDOW)
                                            {
                                                let _ = loading_win.close();
                                            }
                                        }
                                        Err(error) => {
                                            handle_main_window_failure(error);
                                        }
                                    }
                                });
                                if let Err(error) = dispatch {
                                    if shutting_down_for_thread.swap(true, Ordering::SeqCst) {
                                        return;
                                    }
                                    let message = format_main_window_error_message(
                                        &error.to_string(), &data_dir.join("logs"),
                                    );
                                    shutdown_backend(&backend_for_thread, &has_service_for_thread);
                                    report_window_error(&message);
                                    std::process::exit(1);
                                }
                                break;
                            }
                        }
                        if started.elapsed() > STARTUP_TIMEOUT {
                            startup_failed_for_thread.store(true, Ordering::SeqCst);
                            let message = format!(
                                "本地服务在 {} 秒内未就绪。\n当前阶段：{}\n日志目录：{}",
                                STARTUP_TIMEOUT.as_secs(),
                                if shown_phase.is_empty() { "准备本地服务" } else { &shown_phase },
                                data_dir.join("logs").display()
                            );
                            eprintln!("[career-sim] {message}");
                            if let Some(win) = &loading {
                                show_startup_error(win, &message, &StartupSummary::timeout(&shown_phase));
                            } else {
                                shutting_down_for_thread.store(true, Ordering::SeqCst);
                                shutdown_backend(&backend_for_thread, &has_service_for_thread);
                                std::process::exit(1);
                            }
                            return;
                        }
                        std::thread::sleep(POLL_INTERVAL);
                    }

                    // ---- 看门狗：supervisor 意外退出时向主窗口展示可见错误提示 ----
                    loop {
                        std::thread::sleep(Duration::from_secs(2));
                        if shutting_down_for_thread.load(Ordering::SeqCst)
                            || startup_failed_for_thread.load(Ordering::SeqCst)
                        {
                            return;
                        }
                        activate_if_requested(&handle_for_thread, &data_dir);
                        let exit_code = backend_for_thread
                            .lock()
                            .ok()
                            .and_then(|mut guard| guard.exited());
                        if let Some(code) = exit_code {
                            let mut action = decide_watchdog_exit_action(
                                shutting_down_for_thread.load(Ordering::SeqCst),
                                startup_failed_for_thread.load(Ordering::SeqCst),
                                main_created_for_thread.load(Ordering::SeqCst),
                                false,
                            );
                            if action == WatchdogExitAction::WaitForMain {
                                for _ in 0..50 {
                                    std::thread::sleep(Duration::from_millis(100));
                                    action = decide_watchdog_exit_action(
                                        shutting_down_for_thread.load(Ordering::SeqCst),
                                        startup_failed_for_thread.load(Ordering::SeqCst),
                                        main_created_for_thread.load(Ordering::SeqCst),
                                        false,
                                    );
                                    if action != WatchdogExitAction::WaitForMain {
                                        break;
                                    }
                                }
                                if action == WatchdogExitAction::WaitForMain {
                                    action = decide_watchdog_exit_action(
                                        shutting_down_for_thread.load(Ordering::SeqCst),
                                        startup_failed_for_thread.load(Ordering::SeqCst),
                                        main_created_for_thread.load(Ordering::SeqCst),
                                        true,
                                    );
                                }
                            }
                            if action == WatchdogExitAction::Ignore {
                                return;
                            }
                            has_service_for_thread.store(false, Ordering::SeqCst);
                            if action == WatchdogExitAction::SurfaceOnMain {
                                shutting_down_for_thread.store(true, Ordering::SeqCst);
                            } else {
                                startup_failed_for_thread.store(true, Ordering::SeqCst);
                            }
                            let (detail, summary) = startup_exit_diagnostic(&data_dir, &instance);
                            let message = format!("{}{detail}",
                                format_supervisor_crash_message(code, &data_dir.join("logs")));
                            eprintln!("[career-sim] {message}");
                            let handle_for_crash = handle_for_thread.clone();
                            let _ = handle_for_thread.run_on_main_thread(move || {
                                if let Some(win) = handle_for_crash.get_webview_window(MAIN_WINDOW)
                                {
                                    let _ = win.set_title("本地服务已意外停止 - 职业情境模拟平台");
                                    if win.eval(main_crash_notice_script(&message)).is_err() {
                                        report_window_error(&message);
                                        let _ = win.close();
                                    }
                                } else if let Some(loading_win) =
                                    handle_for_crash.get_webview_window(LOADING_WINDOW)
                                {
                                    show_startup_error(&loading_win, &message, &summary);
                                } else {
                                    std::process::exit(1);
                                }
                            });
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
            let shutting_down = Arc::clone(&shutting_down);
            let has_service = Arc::clone(&has_service);
            move |window, event| {
                if !matches!(
                    event,
                    WindowEvent::CloseRequested { .. } | WindowEvent::Destroyed
                ) {
                    return;
                }
                match event {
                    WindowEvent::CloseRequested { api, .. } => {
                        let label = window.label();
                        let action = decide_window_close_action(
                            label,
                            main_created.load(Ordering::SeqCst),
                            has_service.load(Ordering::SeqCst),
                            shutting_down.load(Ordering::SeqCst),
                        );
                        match action {
                            CloseAction::AllowClose => {}
                            CloseAction::PreventAndShowClosingOnly => {
                                api.prevent_close();
                                if label == LOADING_WINDOW {
                                    let _ = window.set_title("正在停止本地服务…");
                                    if let Some(webview) =
                                        window.app_handle().get_webview_window(LOADING_WINDOW)
                                    {
                                        let _ = webview.eval(loading_closing_script());
                                    }
                                } else if label == MAIN_WINDOW {
                                    let _ = window.set_title("正在关闭本地服务…");
                                    if let Some(webview) =
                                        window.app_handle().get_webview_window(MAIN_WINDOW)
                                    {
                                        let _ = webview.eval(main_closing_script());
                                    }
                                }
                            }
                            CloseAction::PreventAndShutdown => {
                                // 先优雅停机再退出，确保不残留 postgres/api/worker。
                                api.prevent_close();
                                if label == LOADING_WINDOW {
                                    let _ = window.set_title("正在停止本地服务…");
                                    if let Some(webview) =
                                        window.app_handle().get_webview_window(LOADING_WINDOW)
                                    {
                                        let _ = webview.eval(loading_closing_script());
                                    }
                                } else if label == MAIN_WINDOW {
                                    let _ = window.set_title("正在关闭本地服务…");
                                    if let Some(webview) =
                                        window.app_handle().get_webview_window(MAIN_WINDOW)
                                    {
                                        let _ = webview.eval(main_closing_script());
                                    }
                                }
                                if !shutting_down.swap(true, Ordering::SeqCst) {
                                    let backend = Arc::clone(&backend);
                                    let has_service = Arc::clone(&has_service);
                                    std::thread::spawn(move || {
                                        shutdown_backend(&backend, &has_service);
                                        std::process::exit(0);
                                    });
                                }
                            }
                        }
                    }
                    WindowEvent::Destroyed => {
                        // 加载窗口被外部销毁（快捷键等）且主窗口还没起来：兜底停机。
                        if window.label() == LOADING_WINDOW
                            && !main_created.load(Ordering::SeqCst)
                            && has_service.load(Ordering::SeqCst)
                            && !shutting_down.swap(true, Ordering::SeqCst)
                        {
                            let backend = Arc::clone(&backend);
                            let has_service = Arc::clone(&has_service);
                            std::thread::spawn(move || {
                                shutdown_backend(&backend, &has_service);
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

#[cfg(test)]
mod tests {
    use super::{
        decide_watchdog_exit_action, decide_window_close_action, format_main_window_error_message,
        format_supervisor_crash_message, loading_bootstrap_script, loading_closing_script,
        loading_error_script, main_closing_script, main_crash_notice_script,
        resolve_data_dir_with_inputs, sha256_hex, user_hash_8, validate_save_filename,
        validate_save_json, write_save_json_to_path, Backend, CloseAction, FallbackEnvInputs,
        RuntimeInfo, APP_ID, LOADING_WINDOW, MAIN_WINDOW,
    };
    use std::path::{Path, PathBuf};
    use std::process::Command;
    use std::sync::Mutex;

    #[cfg(windows)]
    fn alias_test_root() -> PathBuf {
        let mut candidates = vec![std::env::temp_dir(), PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("target")];
        candidates.extend(super::non_empty_env("CAREER_SIM_ALIAS_DIR").map(PathBuf::from));
        candidates.into_iter().find_map(|path| {
            let root = if super::is_ascii_path(&path) { path } else { super::short_path(&path)? };
            (root.is_absolute() && super::is_ascii_path(&root) && super::is_dir_writable(&root)).then_some(root)
        }).expect("别名测试需要可写的 ASCII 临时目录，可设置 CAREER_SIM_ALIAS_DIR")
    }

    #[cfg(windows)]
    #[test]
    fn supervisor_data_alias_preserves_explicit_profile_and_occupied_paths() {
        use std::fs;
        let base = alias_test_root().join(format!(
            "career-data-alias-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let target = base.join("首次启动 测试");
        fs::create_dir_all(target.join("pgdata")).unwrap();
        fs::write(target.join("pgdata/marker"), b"original").unwrap();
        let root = target.canonicalize().unwrap();
        let tag = sha256_hex(root.to_string_lossy().as_bytes());
        let occupied = base.join("CareerSimDesktop-Paths").join(&tag[..16]);
        fs::create_dir_all(&occupied).unwrap();
        fs::write(occupied.join("marker"), b"other").unwrap();
        let resolve = || super::supervisor_data_path(&target, [base.clone()], |_| None).unwrap();
        let alias = resolve();
        assert!(super::is_ascii_path(&alias), "{}", alias.display());
        assert_eq!(alias.canonicalize().unwrap(), root);
        assert_eq!(fs::read(alias.join("pgdata/marker")).unwrap(), b"original");
        assert_eq!(resolve(), alias);
        assert_eq!(fs::read(occupied.join("marker")).unwrap(), b"other");
        assert_eq!(super::supervisor_data_path(&base, [], |_| None), Some(base.clone()));
        if junction::exists(&alias).unwrap_or(false) {
            junction::delete(&alias).unwrap();
        }
        fs::remove_dir_all(base).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn chinese_profile_and_local_without_short_path_require_verified_alias() {
        use std::fs;
        let base = alias_test_root().join(format!(
            "career-alias-fallback-{}-{}",
            std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()
        ));
        let target = base.join("我的练习");
        let local = base.join("中文用户").join("AppData").join("Local");
        let redirected = base.join("redirected");
        let other = base.join("other");
        let private = base.join("private");
        for dir in [&target, &local, &redirected, &other, &private] {
            fs::create_dir_all(dir).unwrap();
        }
        fs::write(target.join("history"), b"original").unwrap();
        fs::write(other.join("history"), b"unrelated").unwrap();
        junction::create(&other, redirected.join("CareerSimDesktop-Paths")).unwrap();
        let inaccessible = || [local.clone(), redirected.clone(), base.join("missing")];
        assert_eq!(super::supervisor_data_path(&target, inaccessible(), |_| None), None);
        assert_eq!(super::supervisor_data_path(&target, inaccessible(), |_| Some(other.clone())), None);
        assert!(!base.join("missing").exists());
        assert!(!local.join("CareerSimDesktop-Paths").exists());
        assert_eq!(fs::read_dir(&other).unwrap().count(), 1);
        let hint = super::StartupSummary::DATA_ALIAS.text();
        assert!(hint.contains("CAREER_SIM_ALIAS_DIR") && hint.contains("保留原数据目录"));
        assert!(!hint.contains("我的练习"));

        let root = target.canonicalize().unwrap();
        let tag = sha256_hex(root.to_string_lossy().as_bytes());
        let aliases = private.join("CareerSimDesktop-Paths");
        fs::create_dir(&aliases).unwrap();
        let wrong = aliases.join(&tag[..16]);
        junction::create(&other, &wrong).unwrap();
        let resolve = || {
            super::supervisor_data_path(&target, [local.clone(), private.clone()], |_| None).unwrap()
        };
        let alias = resolve();
        assert!(super::is_ascii_path(&alias));
        assert_eq!(alias.canonicalize().unwrap(), root);
        assert_eq!(fs::read(alias.join("history")).unwrap(), b"original");
        assert_eq!(resolve(), alias);
        assert_eq!(fs::read(wrong.join("history")).unwrap(), b"unrelated");
        assert!(!aliases.join("pgdata").exists());
        fs::remove_dir_all(base).unwrap();
    }

    #[cfg(windows)]
    #[test]
    fn postgres_alias_survives_moved_install_and_legacy_directory() {
        use std::fs;
        let base = std::env::temp_dir().join(format!("career-pg-alias-{}-{}", std::process::id(),
            std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap().as_nanos()));
        let old = base.join("旧安装");
        let new = base.join("新安装");
        let pg = |root: &Path| root.join("postgres").join("bin");
        fs::create_dir_all(pg(&old)).unwrap();
        fs::create_dir_all(pg(&new)).unwrap();

        for state in ["old", "empty", "user", "dangling"] {
            let data = base.join(state);
            fs::create_dir(&data).unwrap();
            let first = data.join("pgsql");
            match state {
                "old" => junction::create(old.join("postgres"), &first).unwrap(),
                "dangling" => {
                    let stale = base.join("removed");
                    fs::create_dir(&stale).unwrap();
                    junction::create(&stale, &first).unwrap();
                    fs::remove_dir(stale).unwrap();
                }
                _ => {
                    fs::create_dir(&first).unwrap();
                    if state == "user" {
                        fs::write(first.join("keep.txt"), b"user").unwrap();
                    }
                }
            }
            let bin = super::resolve_ascii_pg_bin(&new, &data);
            assert_ne!(bin, pg(&new), "中文原始路径不能用于启动，场景 {state}");
            assert_eq!(bin.canonicalize().unwrap(), pg(&new).canonicalize().unwrap());
            assert_eq!(super::resolve_ascii_pg_bin(&new, &data), bin);
            assert!(first.symlink_metadata().is_ok());
            if state == "old" {
                assert_eq!(first.canonicalize().unwrap(), old.join("postgres").canonicalize().unwrap());
            } else if state == "user" {
                assert_eq!(fs::read(first.join("keep.txt")).unwrap(), b"user");
            }
        }
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn launch_stage_belongs_to_current_boot_and_only_shows_known_phases() {
        assert_eq!(super::launch_phase("id-2\r\n启动数据库", "id-2"), Some("启动数据库"));
        assert_eq!(super::launch_phase("id-1\n启动数据库", "id-2"), None);
        assert_eq!(super::launch_phase("id-2\n其他信息", "id-2"), None);
        assert_eq!(super::launch_phase("id-2", "id-2"), None);
    }

    #[test]
    fn startup_log_preflight_preserves_history_and_drops_the_handle() {
        let dir = std::env::temp_dir().join(format!("career-log-check-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let logs = dir.join("logs");
        let log = logs.join("supervisor.log");
        assert!(super::prepare_supervisor_log(&dir).is_ok());
        std::fs::write(&log, "private sample").unwrap();
        assert!(super::prepare_supervisor_log(&dir).is_ok());
        assert_eq!(std::fs::read_to_string(&log).unwrap(), "private sample");
        std::fs::remove_file(log).unwrap();
        std::fs::remove_dir(&logs).unwrap();
        std::fs::write(&logs, "private sample").unwrap();
        let summary = super::prepare_supervisor_log(&dir).unwrap_err();
        assert_eq!(summary.kind, "日志位置不可用");
        assert_eq!(std::fs::read_to_string(&logs).unwrap(), "private sample");
        assert!(!summary.text().contains("private"));
        std::fs::remove_file(logs).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn startup_log_diagnostics_require_a_dedicated_supervisor_exit() {
        for (exit, kind) in [(81, "日志写入权限不足"), (82, "日志文件被占用"), (83, "日志位置不可用")] {
            let summary = super::log_startup_failure(exit).unwrap();
            assert_eq!(summary.phase, "准备启动日志");
            assert_eq!(summary.kind, kind);
            assert!(!summary.text().contains("supervisor.log"));
        }
        for code in [0, 1, 2, 5, 32, 33, -1] {
            assert!(super::log_startup_failure(code).is_none());
        }
        let err = std::io::Error::new(std::io::ErrorKind::PermissionDenied, "private sample");
        let denied = super::log_access_error(&err).unwrap();
        assert_eq!(denied.kind, "日志写入权限不足");
        assert!(!denied.text().contains("private"));
        #[cfg(windows)]
        {
            assert_eq!(super::log_access_error(&std::io::Error::from_raw_os_error(5)).unwrap().kind, denied.kind);
            assert!(super::log_access_error(&std::io::Error::from_raw_os_error(32)).is_none());
        }
    }

    #[test]
    fn startup_summary_handles_terminal_crlf_without_accepting_extra_lines() {
        assert_eq!(super::launch_phase("id-2\r\n启动数据库\r\n", "id-2"), Some("启动数据库"));
        assert_eq!(super::launch_phase("id-2\n启动数据库\n其他信息", "id-2"), None);
        assert_eq!(super::launch_phase("\n启动数据库", ""), None);
    }

    #[test]
    fn startup_summary_can_be_copied_or_selected_without_clipboard_permission() {
        let script = loading_error_script(
            r"本地服务进程提前退出（退出码 1）。日志目录：C:\private",
            &super::StartupSummary::timeout("启动数据库"),
        );
        assert!(script.contains("复制排查摘要"));
        assert!(script.contains("navigator.clipboard.writeText"));
        assert!(script.contains("Ctrl+C"));
        assert!(script.contains("cancel_startup"));
    }

    #[test]
    fn startup_summary_recognizes_supervisor_errors_without_echoing_details() {
        let private = r"C:\Users\private-user\db?token=sample-secret 作答内容 <img>";
        for (stage, detail, kind) in [
            ("获取数据目录独占权", "此目录的本地服务已在运行，请稍后重试", "已有实例"),
            ("检查安装和数据路径", "文件持续被占用。请关闭其他安装或升级窗口", "文件占用"),
            ("检查数据库目录", "当前账号无权操作该目录，请检查安装目录", "目录或文件权限"),
            ("检查安装和数据路径", "PostgreSQL bin/ 目录 含非 ASCII 字符", "路径兼容性"),
            ("检查数据库目录", "数据库目录非空但缺少 PG_VERSION，已保留原数据", "数据库目录不完整"),
            ("初始化本地数据库", "initdb 退出码 1，日志", "数据库初始化"),
            ("启动数据库", "数据库仍在运行（PID 111）", "已有实例"),
            ("启动数据库", "postgres 提前退出（码 1），见", "数据库进程提前退出"),
            ("启动数据库", "postgres 在 60.0s 内未就绪：", "数据库等待超时"),
            ("数据库迁移与题库导入", "alembic upgrade head 退出码 1", "数据库迁移"),
            ("数据库迁移与题库导入", "seed 退出码 1", "题库导入"),
            ("启动 API 和后台任务", "48100–48199 全部被占用，无法启动本地服务", "端口不可用"),
            ("启动数据库", "系统未能分配本地端口，无法启动本地服务", "端口不可用"),
            ("启动 API 和后台任务", "api 提前退出（码 1）", "接口进程提前退出"),
            ("启动 API 和后台任务", "api 在 150.0s 内未就绪：", "接口等待超时"),
            ("启动 API 和后台任务", "worker 提前退出（码 1）", "后台任务提前退出"),
            ("启动数据库", "退出码 1", "原因待确认"),
            ("启动数据库", "未知错误，路径包含 postgres 提前退出", "原因待确认"),
            ("启动数据库", "seed 退出码 1", "原因待确认"),
        ] {
            let full = format!("\n{stage}失败：{detail} {private}");
            let summary = super::StartupSummary::exited(None, &full, None);
            assert_eq!(summary.phase, stage);
            assert_eq!(summary.kind, kind, "{stage} {detail}");
            let text = summary.text();
            assert!(text.contains(env!("CARGO_PKG_VERSION")));
            assert_eq!(text.lines().count(), 4);
            for raw in ["private-user", "C:\\", "sample-secret", "作答内容", "<img>", "111", "48199"] {
                assert!(!text.contains(raw), "{text}");
            }
        }
    }

    #[test]
    fn startup_code_overrides_changed_copy_only_for_current_launch() {
        let dir = std::env::temp_dir().join(format!("career-code-{}", std::process::id()));
        let logs = dir.join("logs");
        std::fs::create_dir_all(&logs).unwrap();
        let error = logs.join("startup-error.txt");
        let code = logs.join("startup-code.txt");
        std::fs::write(&error, "id\n数据库迁移与题库导入失败：seed 退出码 1").unwrap();
        for (record, expected) in [
            ("id\r\nMIGRATION_FAILED\r\n", "数据库迁移"),
            ("id-old\nMIGRATION_FAILED", "题库导入"),
            ("id\nMIGRATION_FAILED\nprivate-user", "题库导入"),
            ("id\nprivate-user", "原因待确认"),
        ] {
            std::fs::write(&code, record).unwrap();
            let (_, summary) = super::startup_exit_diagnostic(&dir, "id");
            assert_eq!(summary.kind, expected);
            assert!(!summary.text().contains("private-user"));
        }
        std::fs::write(&error, "id\nreworded private-user").unwrap();
        std::fs::write(&code, "id\nPORT_UNAVAILABLE").unwrap();
        let (_, summary) = super::startup_exit_diagnostic(&dir, "id");
        assert_eq!(summary.kind, "端口不可用");
        assert!(!summary.text().contains("private-user"));
        std::fs::remove_file(error).unwrap();
        std::fs::remove_file(code).unwrap();
        std::fs::remove_dir(logs).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn startup_timing_accepts_only_one_interactive_signal_from_live_main() {
        let dir = std::env::temp_dir().join(format!("career-clock-{}", std::process::id()));
        let logs = dir.join("logs");
        std::fs::create_dir_all(&logs).unwrap();
        let path = logs.join("startup-timing.jsonl");
        let ready = std::time::Instant::now();
        let spawned = ready - std::time::Duration::from_millis(80);
        let started = spawned - std::time::Duration::from_millis(30);
        let clock = super::StartupClock {
            dir: dir.clone(), instance: "new".into(), port: 58121, started, ready,
            reported: std::sync::atomic::AtomicBool::new(false),
        };
        let url = super::Url::parse("http://127.0.0.1:58121/?private-user").unwrap();
        clock.interactive("loading", &url, "new");
        clock.interactive("main", &url, "old");
        for invalid in ["http://127.0.0.1:48080/", "http://localhost:58121/", "https://127.0.0.1:58121/"] {
            clock.interactive("main", &super::Url::parse(invalid).unwrap(), "new");
        }
        assert!(!path.exists());
        super::log_startup_time(&dir, "new", "desktop_prepare", started, started, spawned);
        super::log_startup_time(&dir, "new", "service_ready", started, spawned, ready);
        clock.interactive("main", &url, "new");
        clock.interactive("main", &url, "new");
        let text = std::fs::read_to_string(&path).unwrap();
        assert!(!text.contains("private-user"));
        let rows: Vec<serde_json::Value> = text.lines().map(|s| serde_json::from_str(s).unwrap()).collect();
        assert_eq!(rows.len(), 3);
        assert_eq!(rows[0]["durationMs"], 30);
        assert_eq!(rows[1]["durationMs"], 80);
        assert_eq!(rows[1]["elapsedMs"], 110);
        assert_eq!(rows[2]["phase"], "first_interactive");
        assert_eq!(rows[2]["instanceId"], "new");
        assert_eq!(rows[2]["elapsedMs"].as_u64().unwrap(), rows[2]["durationMs"].as_u64().unwrap() + 110);
        std::fs::remove_file(path).unwrap();
        std::fs::remove_dir(logs).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn startup_summary_never_reuses_other_boot_data_or_guesses_from_exit_code() {
        let dir = std::env::temp_dir().join(format!("career-summary-{}", std::process::id()));
        let logs = dir.join("logs");
        std::fs::create_dir_all(&logs).unwrap();
        let stage = logs.join("startup-stage.txt");
        let error = logs.join("startup-error.txt");
        std::fs::write(&stage, "instance-10\r\n启动数据库\r\n").unwrap();
        std::fs::write(&error, "instance-10\r\n启动数据库失败：postgres 提前退出（码 1）").unwrap();
        let (local, unknown) = super::startup_exit_diagnostic(&dir, "instance-1");
        assert_eq!(local, "");
        assert_eq!(unknown.phase, "阶段未知");
        assert_eq!(unknown.kind, "原因待确认");
        assert!(unknown.text().contains("仅凭退出码"));
        std::fs::write(&stage, "instance-1\r\n检查数据库目录\r\n").unwrap();
        for malformed in [
            "instance-1\nprivate-user失败：seed 退出码 1",
            "instance-1\n启动数据库失败：postgres 提前退出（码 1）\nprivate-user",
            "instance-1\n退出码 1",
        ] {
            std::fs::write(&error, malformed).unwrap();
            let (_, summary) = super::startup_exit_diagnostic(&dir, "instance-1");
            assert_eq!(summary.phase, "检查数据库目录");
            assert_eq!(summary.kind, "原因待确认");
            assert!(!summary.text().contains("private-user"));
        }
        std::fs::write(&error, "instance-1\r\n启动数据库失败：postgres 提前退出（码 1），见 private-user\r\n").unwrap();
        let (local, fresh) = super::startup_exit_diagnostic(&dir, "instance-1");
        assert!(local.contains("private-user"));
        assert_eq!(fresh.phase, "启动数据库");
        assert_eq!(fresh.kind, "数据库进程提前退出");
        assert!(!fresh.text().contains("private-user"));
        assert_eq!(super::StartupSummary::timeout("private-user").phase, "阶段未知");
        std::fs::remove_file(error).unwrap();
        std::fs::remove_file(stage).unwrap();
        std::fs::remove_dir(logs).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn startup_detail_reads_windows_and_unix_lines_for_this_instance_only() {
        let dir = std::env::temp_dir().join(format!("career-failure-{}", std::process::id()));
        let logs = dir.join("logs");
        let record = logs.join("startup-error.txt");
        std::fs::create_dir_all(&logs).unwrap();
        for separator in ["\n", "\r\n"] {
            std::fs::write(&record, format!("instance-1{separator}启动数据库失败：端口冲突")).unwrap();
            assert_eq!(super::startup_detail(&dir, "instance-1"), "\n启动数据库失败：端口冲突");
            assert_eq!(super::startup_detail(&dir, "instance-10"), "");
        }
        std::fs::remove_file(record).unwrap();
        std::fs::remove_dir(logs).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    #[cfg(windows)]
    fn shutdown_blocks_repeat_close_and_duplicate_launch_until_child_exits() {
        use std::io::{BufRead, BufReader, Write};
        use std::os::windows::io::AsHandle;
        use std::process::Stdio;
        use std::sync::atomic::{AtomicBool, Ordering};

        let dir = std::env::temp_dir().join(format!("career-shutdown-{}", std::process::id()));
        let lock = super::claim_desktop(&dir).unwrap();
        // First read receives shutdown. Hold the child on its second read while
        // a second close and launch arrive, without relying on a fixed sleep.
        let mut child = super::no_window(Command::new("cmd")
            .args(["/D", "/Q", "/C", "set /p stop= & echo stopping & set /p done="])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped()))
            .spawn().unwrap();
        let mut release = std::fs::File::from(
            child.stdin.as_ref().unwrap().as_handle().try_clone_to_owned().unwrap()
        );
        let mut output = BufReader::new(child.stdout.take().unwrap());
        let backend = Mutex::new(Backend::new(child));
        let active = AtomicBool::new(true);
        let during_shutdown = std::thread::scope(|scope| {
            scope.spawn(|| super::shutdown_backend(&backend, &active));
            let mut marker = String::new();
            output.read_line(&mut marker).unwrap();
            let in_progress = active.load(Ordering::SeqCst);
            let duplicate = super::claim_desktop(&dir);
            release.write_all(b"done\n").unwrap();
            assert_eq!(marker.trim(), "stopping");
            assert_eq!(duplicate.unwrap_err().raw_os_error(), Some(32));
            in_progress
        });
        drop(lock);
        drop(super::claim_desktop(&dir).unwrap());
        std::fs::remove_file(dir.join("desktop.lock")).unwrap();
        std::fs::remove_dir(dir).unwrap();
        assert!(!active.load(Ordering::SeqCst));
        for label in [MAIN_WINDOW, LOADING_WINDOW] {
            assert_eq!(
                decide_window_close_action(label, label == MAIN_WINDOW, during_shutdown, true),
                CloseAction::PreventAndShowClosingOnly
            );
        }
    }

    #[test]
    #[cfg(windows)]
    fn duplicate_launch_cannot_claim_the_same_directory() {
        let dir = std::env::temp_dir().join(format!("career-claim-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let first = super::claim_desktop(&dir).unwrap();
        assert!(super::claim_desktop(&dir.join(".")).is_err());
        drop(first);
        drop(super::claim_desktop(&dir).unwrap());
        std::fs::remove_file(dir.join("desktop.lock")).unwrap();
        std::fs::remove_dir(dir).unwrap();
    }

    #[test]
    fn validate_save_filename_rejects_traversal_and_invalid_chars() {
        for bad in [
            "",
            "   ",
            " foo.json",
            "foo.json ",
            "foo.json.",
            ".",
            "..",
            "../evil.json",
            "foo/../bar.json",
            "foo..bar.json",
            "a/b.json",
            "a\\b.json",
            "a:b.json",
            "a\0b.json",
            "a\nb.json",
            "a?b.json",
            "a*b.json",
            "a<b.json",
            "a>b.json",
            "a\"b.json",
            "a|b.json",
            "CON",
            "CON.json",
            "prn.json",
            "aux.career-sim-receipt.json",
            "NUL.career-sim-receipt.json",
            "COM1.json",
            "lpt9.json",
        ] {
            let err = validate_save_filename(bad).expect_err(&format!("expected reject for {bad:?}"));
            assert!(err.contains("文件名无效"));
        }
    }

    #[test]
    fn validate_save_filename_accepts_expected_export_names() {
        for ok in [
            "ok.json",
            "职业情境练习报告-2026-11-25.json",
            "session-1.career-sim-receipt.json",
            "P-001.career-sim-receipt.json",
        ] {
            validate_save_filename(ok).expect(&format!("expected accept for {ok:?}"));
        }
    }

    #[test]
    fn validate_save_json_validates_utf8_json_payload() {
        assert!(validate_save_json("").is_err());
        assert!(validate_save_json("{bad json").is_err());
        assert!(validate_save_json("{}").is_ok());
        assert!(validate_save_json(
            r#"{"schemaVersion":"research-receipt.v1","payload":{"studyPseudonym":"P-001","note":"中文回执"}}"#
        ).is_ok());
    }

    #[test]
    fn sha256_and_user_hash_8_match_standard_and_strip_trailing_slashes() {
        assert_eq!(
            sha256_hex(b""),
            "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
        );
        assert_eq!(
            sha256_hex(b"abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
        );
        let h1 = user_hash_8(r"C:\Users\测试用户\AppData\Local");
        let h2 = user_hash_8(r"C:\Users\测试用户\AppData\Local\");
        let h3 = user_hash_8(r"C:\Users\另一用户\AppData\Local");
        assert_eq!(h1.len(), 8);
        assert_eq!(h1, h2);
        assert_ne!(h1, h3);
    }

    #[test]
    fn resolve_data_dir_respects_explicit_and_non_ascii_fallback_order() {
        // Explicit CAREER_SIM_DATA_DIR never auto-falls back even when non-ASCII
        let explicit = resolve_data_dir_with_inputs(
            &FallbackEnvInputs {
                explicit_data_dir: Some(r"C:\中文显式目录".to_string()),
                local_appdata: Some(r"C:\Users\测试\AppData\Local".to_string()),
                public_dir: Some(r"C:\Users\Public".to_string()),
                program_data: Some(r"C:\ProgramData".to_string()),
                system_drive: Some("C:".to_string()),
                user_profile: None,
                home_dir: None,
            },
            |_| None,
            |_| true,
        )
        .expect("explicit returns path directly");
        assert_eq!(explicit.data_dir, PathBuf::from(r"C:\中文显式目录"));
        assert!(!explicit.fallback);

        // ASCII LOCALAPPDATA uses standard path without fallback
        let ascii = resolve_data_dir_with_inputs(
            &FallbackEnvInputs {
                explicit_data_dir: None,
                local_appdata: Some(r"C:\Users\alice\AppData\Local".to_string()),
                public_dir: Some(r"C:\Users\Public".to_string()),
                program_data: Some(r"C:\ProgramData".to_string()),
                system_drive: Some("C:".to_string()),
                user_profile: None,
                home_dir: None,
            },
            |_| None,
            |_| true,
        )
        .expect("ascii path succeeds");
        assert_eq!(
            ascii.data_dir,
            PathBuf::from(r"C:\Users\alice\AppData\Local").join(APP_ID)
        );
        assert!(!ascii.fallback);

        // Non-ASCII LOCALAPPDATA falls back to PUBLIC -> ProgramData -> SystemDrive
        let orig = r"C:\Users\测试用户\AppData\Local";
        let h8 = user_hash_8(orig);
        let fb_pub = resolve_data_dir_with_inputs(
            &FallbackEnvInputs {
                explicit_data_dir: None,
                local_appdata: Some(orig.to_string()),
                public_dir: Some(r"C:\Users\Public".to_string()),
                program_data: Some(r"C:\ProgramData".to_string()),
                system_drive: Some("C:".to_string()),
                user_profile: None,
                home_dir: None,
            },
            |_| None,
            |_| true,
        )
        .expect("fallback to PUBLIC");
        assert!(fb_pub.fallback);
        assert_eq!(fb_pub.reason.as_deref(), Some("non_ascii_localappdata"));
        assert_eq!(fb_pub.original_local_appdata.as_deref(), Some(orig));
        assert_eq!(
            fb_pub.data_dir,
            PathBuf::from(r"C:\Users\Public")
                .join("CareerSimDesktop")
                .join(&h8)
        );

        // Blocked PUBLIC skips to ProgramData
        let fb_prog = resolve_data_dir_with_inputs(
            &FallbackEnvInputs {
                explicit_data_dir: None,
                local_appdata: Some(orig.to_string()),
                public_dir: Some(r"C:\BlockedPublic".to_string()),
                program_data: Some(r"C:\ProgramData".to_string()),
                system_drive: Some("C:".to_string()),
                user_profile: None,
                home_dir: None,
            },
            |_| None,
            |p| !p.to_string_lossy().contains("BlockedPublic"),
        )
        .expect("skip blocked PUBLIC to ProgramData");
        assert_eq!(
            fb_prog.data_dir,
            PathBuf::from(r"C:\ProgramData")
                .join("CareerSimDesktop")
                .join(&h8)
        );

        // All blocked -> Err with ASCII/fallback diagnostic
        let all_err = resolve_data_dir_with_inputs(
            &FallbackEnvInputs {
                explicit_data_dir: None,
                local_appdata: Some(orig.to_string()),
                public_dir: Some(r"C:\BlockedPublic".to_string()),
                program_data: Some(r"C:\BlockedProg".to_string()),
                system_drive: Some("C:".to_string()),
                user_profile: None,
                home_dir: None,
            },
            |_| None,
            |_| false,
        )
        .expect_err("all blocked must fail cleanly");
        assert!(all_err.contains("ASCII") && all_err.contains("回退"));
    }

    #[test]
    fn runtime_info_roundtrips_fallback_metadata() {
        let json = r#"{
            "port": 48080,
            "pgPort": 55432,
            "firstRun": true,
            "version": "0.1.1",
            "logPath": "C:\\Users\\Public\\CareerSimDesktop\\12345678\\logs",
            "dataDirFallback": true,
            "reason": "non_ascii_localappdata",
            "resolvedDataDir": "C:\\Users\\Public\\CareerSimDesktop\\12345678",
            "originalLocalAppData": "C:\\Users\\测试\\AppData\\Local"
        }"#;
        let info: RuntimeInfo = serde_json::from_str(json).expect("deserialize RuntimeInfo");
        assert_eq!(info.data_dir_fallback, Some(true));
        assert_eq!(info.reason.as_deref(), Some("non_ascii_localappdata"));
        let serialized = serde_json::to_string(&info).expect("serialize RuntimeInfo");
        assert!(serialized.contains("\"dataDirFallback\":true"));
        assert!(serialized.contains("\"resolvedDataDir\""));
        assert!(serialized.contains("\"originalLocalAppData\""));

        // Minimal runtime.json without fallback omits optional fields
        let min_info: RuntimeInfo = serde_json::from_str(
            r#"{"port":48080,"pgPort":55432,"firstRun":false,"version":"0.1.1","logPath":"C:\\data\\logs"}"#,
        )
        .expect("deserialize minimal RuntimeInfo");
        let min_ser = serde_json::to_string(&min_info).expect("serialize minimal");
        assert!(!min_ser.contains("dataDirFallback"));
    }

    #[test]
    fn write_save_json_to_path_writes_utf8_without_bom() {
        let dir = std::env::temp_dir().join(format!("cs-rust-test-{}", std::process::id()));
        let _ = std::fs::create_dir_all(&dir);
        let target = dir.join("receipt.json");
        let payload = r#"{"note":"中文"}"#;
        let ok = write_save_json_to_path(&target, payload).expect("write ok");
        assert!(ok);
        let bytes = std::fs::read(&target).expect("read back");
        assert!(!bytes.starts_with(b"\xef\xbb\xbf"));
        assert_eq!(bytes, payload.as_bytes());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn decide_window_close_action_guards_duplicate_shutdown_and_non_target_windows() {
        assert_eq!(
            decide_window_close_action(MAIN_WINDOW, true, true, false),
            CloseAction::PreventAndShutdown
        );
        assert_eq!(
            decide_window_close_action(MAIN_WINDOW, true, true, true),
            CloseAction::PreventAndShowClosingOnly
        );
        assert_eq!(
            decide_window_close_action(MAIN_WINDOW, true, false, false),
            CloseAction::AllowClose
        );
        assert_eq!(
            decide_window_close_action(MAIN_WINDOW, true, false, true),
            CloseAction::AllowClose
        );
        assert_eq!(
            decide_window_close_action(LOADING_WINDOW, false, true, false),
            CloseAction::PreventAndShutdown
        );
        assert_eq!(
            decide_window_close_action(LOADING_WINDOW, false, true, true),
            CloseAction::PreventAndShowClosingOnly
        );
        assert_eq!(
            decide_window_close_action(LOADING_WINDOW, true, true, false),
            CloseAction::AllowClose
        );
        assert_eq!(
            decide_window_close_action("other", true, true, false),
            CloseAction::AllowClose
        );
    }

    #[test]
    fn loading_scripts_include_dom_content_loaded_and_error_race_guards() {
        let bootstrap = loading_bootstrap_script();
        assert!(bootstrap.contains("DOMContentLoaded"));
        assert!(bootstrap.contains("window.__CS_LOADING_ERROR__"));
        assert!(bootstrap.contains("document.head || document.documentElement"));

        let err_script = loading_error_script(
            "port conflict \"quoted\"\nline2",
            &super::StartupSummary::timeout("启动数据库"),
        );
        assert!(err_script.contains("DOMContentLoaded"));
        assert!(err_script.contains("window.__CS_LOADING_ERROR__"));
        assert!(err_script.contains("本地服务启动失败"));
        assert!(err_script.contains(r#"\"quoted\""#));

        let closing = loading_closing_script();
        assert!(closing.contains("DOMContentLoaded"));
        assert!(closing.contains("正在停止本地服务"));
    }

    #[test]
    fn main_crash_and_closing_scripts_escape_messages_and_surface_log_path() {
        let logs_dir = Path::new(r"C:\CareerSim\logs");
        let crash_msg = format_supervisor_crash_message(42, logs_dir);
        assert!(crash_msg.contains("42"));
        assert!(crash_msg.contains(r"C:\CareerSim\logs"));

        let main_win_msg = format_main_window_error_message("WebView2 missing", logs_dir);
        assert!(main_win_msg.contains("WebView2 missing"));
        assert!(main_win_msg.contains(r"C:\CareerSim\logs"));

        let crash_script = main_crash_notice_script(&format!("{crash_msg} </script>"));
        assert!(crash_script.contains("cs-crash-overlay"));
        assert!(crash_script.contains("alertdialog"));
        assert!(crash_script.contains("cs-crash-exit"));
        assert!(crash_script.contains("退出应用"));
        assert!(crash_script.contains("textContent ="));

        let closing_script = main_closing_script();
        assert!(closing_script.contains("cs-closing-overlay"));
        assert!(closing_script.contains("正在安全关闭本地服务"));
    }

    #[test]
    fn decide_watchdog_exit_action_surfaces_crash_even_before_main_created() {
        use super::WatchdogExitAction;

        assert_eq!(
            decide_watchdog_exit_action(true, false, false, false),
            WatchdogExitAction::Ignore
        );
        assert_eq!(
            decide_watchdog_exit_action(false, true, false, false),
            WatchdogExitAction::Ignore
        );
        assert_eq!(
            decide_watchdog_exit_action(false, false, true, false),
            WatchdogExitAction::SurfaceOnMain
        );
        assert_eq!(
            decide_watchdog_exit_action(false, false, false, false),
            WatchdogExitAction::WaitForMain
        );
        assert_eq!(
            decide_watchdog_exit_action(false, false, false, true),
            WatchdogExitAction::SurfaceOnLoadingOrMain
        );
    }

    #[test]
    fn backend_take_child_releases_lock_before_shutdown_wait() {
        #[cfg(windows)]
        let child = Command::new("cmd")
            .args(["/C", "exit", "0"])
            .spawn()
            .expect("spawn noop cmd");
        #[cfg(not(windows))]
        let child = Command::new("true").spawn().expect("spawn true");

        let backend = Mutex::new(Backend::new(child));
        let taken = {
            let mut guard = backend.lock().expect("lock backend");
            assert!(guard.has_child());
            guard.take_child()
        };
        assert!(taken.is_some());

        // Lock must be immediately re-acquirable while caller owns taken Child.
        let reacquired = backend.try_lock().expect("mutex should be unlocked after take_child");
        assert!(!reacquired.has_child());
        drop(reacquired);

        if let Some(mut child) = taken {
            let _ = child.wait();
        }
    }
}
