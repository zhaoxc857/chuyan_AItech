"""统一进程调度：``python -m career_sim <api|worker|seed|bootstrap|migrate|supervisor>``。

同包两个入口（docs/architecture.md §4 仓库结构）：API 与 Worker 复用代码和数据库。
``supervisor`` 是桌面端（Tauri sidecar）专用：托管内嵌 PostgreSQL + API + Worker，
见 ``career_sim/desktop/supervisor.py``；PyInstaller 冻结的 exe 也用同一套 argv。
"""

from __future__ import annotations

import sys


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print(
            "用法: python -m career_sim <api|worker|seed|bootstrap|migrate|supervisor> [args...]\n"
            "  api        启动 API 进程（uvicorn）\n"
            "  worker     启动 Worker 进程（租约队列消费者）\n"
            "  seed       从 contracts fixtures 载入发布包\n"
            "  bootstrap  alembic upgrade head + seed（一条命令起服务前准备）\n"
            "  migrate    只执行迁移\n"
            "  supervisor 桌面端：托管内嵌 PostgreSQL + API + Worker（Tauri sidecar）",
            file=sys.stderr,
        )
        return 2
    command_name, rest = args[0], args[1:]
    if command_name == "api":
        from career_sim.api import main as api_main

        return api_main(rest)
    if command_name == "worker":
        from career_sim.worker import main as worker_main

        return worker_main(rest)
    if command_name == "seed":
        from career_sim.content.seed import main as seed_main

        return seed_main(rest)
    if command_name in {"bootstrap", "migrate"}:
        from career_sim.cli import main as cli_main

        return cli_main([command_name, *rest])
    if command_name == "supervisor":
        from career_sim.desktop.supervisor import main as supervisor_main

        return supervisor_main(rest)
    print(f"未知命令: {command_name}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
