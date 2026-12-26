"""桌面端随附后端：进程内 supervisor（Tauri sidecar 的唯一入口）。

职责（与 ``packaging/`` 的 PyInstaller 产物配套）：

1. 解析数据目录（Rust 经环境变量/argv 传入，默认 ``%LOCALAPPDATA%\\com.career-sim.desktop``）；
2. 选 PG 端口（默认 55432，首选范围不可用时由系统动态分配）；
3. 首启 ``initdb``（此后检测到 ``PG_VERSION`` 即跳过）；
4. 以 ``CREATE_NO_WINDOW`` 启动 postgres 并等待就绪；
5. 进程内执行 bootstrap（``alembic upgrade head`` + C01 seed，幂等）；
6. 以 ``CREATE_NO_WINDOW`` 启动 api 与 worker 两个子进程；
7. 写 ``runtime.json``（``{port, pgPort, firstRun, version, logPath}``）；
8. 等 stdin 收到 ``shutdown``（或收到终止信号）后依次停 api/worker、postgres
   （fast 模式），退出 0。

**全程不往控制台写任何内容**：supervisor 与两个子进程的标准输出/标准错误都重定向
到数据目录下的日志文件。PyInstaller 以 windowed（``--noconsole``）模式冻结时
``sys.stdout``/``sys.stderr`` 为 ``None``，任何 ``print`` 都会直接崩，因此这里
第一件事就是把它们换成日志文件句柄。

注册已开放（自选账号名 + 口令，无邀请码，见 ``usecases/identity.register``），
``runtime.json`` 因此不含任何邀请码字段。
"""

from __future__ import annotations

#: 默认数据目录名（放在 %LOCALAPPDATA% 下）。
DEFAULT_APP_ID = "com.career-sim.desktop"
#: 默认 PG 端口；被占用时顺序向上扫描。
DEFAULT_PG_PORT = 55432
#: 默认 API 端口。
DEFAULT_API_PORT = 48080
#: 首选区间尝试次数，整段不可用时由系统动态分配。
PORT_SCAN_LIMIT = 50
#: Windows 上不弹控制台窗口的进程创建标志。
CREATE_NO_WINDOW = 0x08000000
#: 等待 postgres 就绪的最长秒数。
PG_READY_TIMEOUT = 60.0
#: 冻结程序冷启动时磁盘繁忙可能超过一分钟。为 /readyz 预留桌面壳 300 秒总预算的一半。
API_READY_TIMEOUT = 150.0
#: 子进程退出宽限秒数（超过就 kill）。
TERMINATE_GRACE = 15.0

__all__ = [
    "API_READY_TIMEOUT",
    "CREATE_NO_WINDOW",
    "DEFAULT_API_PORT",
    "DEFAULT_APP_ID",
    "DEFAULT_PG_PORT",
    "PG_READY_TIMEOUT",
    "Supervisor",
    "main",
]
