#!/usr/bin/env python3
"""Interactive Windows launcher. User text never passes through a shell command."""
from __future__ import annotations

import argparse
import datetime as dt
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
from urllib.parse import urlparse

import continuity as core

ROOT = Path(__file__).resolve().parents[2]


def task_records(root):
    return [core.read_json(p) for p in sorted((core.runtime(root) / "tasks").glob("*/state.json"))]


def new_task(root):
    goal = input("请输入任务目标和验收要求（直接回车取消）：\n> ").strip()
    if not goal:
        return 0
    existing = {s["task_id"] for s in task_records(root)}
    task_id = "main" if "main" not in existing else "task-" + dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    print(f"\n任务 ID：{task_id}\n进度保存在：{core.runtime(root) / 'tasks' / task_id}\n")
    # A Python argument list keeps &, %, !, quotes, etc. as ordinary task text.
    return core.main(["--root", str(root), "run", "--task", task_id, "--goal", goal, "--resume"])


def continue_tasks(root):
    records = task_records(root)
    if not records or all(s["status"] == "done" for s in records):
        print("还没有未完成的任务，请输入一个新任务。")
        return new_task(root)
    core.status(root)
    if all(s["status"] in ("done", "blocked", "error") for s in records):
        print("\n剩余任务处于阻塞或错误状态。处理原因后，选择菜单 7 重试。")
        return 2
    print("\n继续磁盘中保存的任务；每一步仍会使用全新会话。\n")
    return core.main(["--root", str(root), "run", "--resume"])


def parallel_tasks(root):
    config = core.runtime(root) / "parallel-tasks.json"
    if not config.exists():
        # Check first, so an unborn/dirty repository never reaches task setup or commits.
        if shutil.which("git") is None:
            print("未找到 Git，无法建立并发任务的独立工作目录。")
            return 1
        head = subprocess.run(["git", "-C", str(root), "rev-parse", "--verify", "HEAD"],
                              capture_output=True, text=True, encoding="utf-8")
        if head.returncode:
            print("当前项目还没有首次 Git 提交。请先核对源码并建立基线提交，再使用两路并发。")
            print("你现在仍可选择菜单 1 单路自动执行；脚本不会自动提交你的文件。")
            return 2
        dirty = subprocess.run(["git", "-C", str(root), "status", "--porcelain"],
                               capture_output=True, text=True, encoding="utf-8", check=True)
        if dirty.stdout.strip():
            print("有未提交或未跟踪的源码。请先保存确认过的基线，再建立并发工作目录。")
            return 2
        print("为两个独立任务各创建一个 Git worktree。两路都会自动交接、换会话。")
        first = input("任务 1 的目标（直接回车取消）：\n> ").strip()
        if not first:
            return 0
        second = input("任务 2 的目标（直接回车取消）：\n> ").strip()
        if not second:
            return 0
        suffix = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        tasks = [{"id": f"parallel-{i}-{suffix}",
                  "cwd": f".local/claude-continuity/worktrees/parallel-{i}-{suffix}",
                  "goal": goal, "read_only": False, "allowed_tools": list(core.DEFAULT_TOOLS),
                  "depends_on": []} for i, goal in enumerate((first, second), 1)]
        core.write_json(config, {"tasks": tasks})
    saved = core.read_json(config)
    if not isinstance(saved, dict) or not isinstance(saved.get("tasks"), list):
        raise ValueError(f"并发配置格式错误：{config}")
    targets = [(root / t["cwd"]).resolve() for t in saved["tasks"]]
    if not all(p.is_dir() for p in targets):
        result = core.main(["--root", str(root), "worktrees", "--config", str(config)])
        if result:
            return result
    return core.main(["--root", str(root), "run", "--config", str(config),
                      "--workers", "2", "--resume"])


def check(root):
    print(f"项目：{root}\nPython：{sys.version.split()[0]}")
    executable = shutil.which("claude")
    git_exe = shutil.which("git")
    print(f"Claude Code：{executable or '未找到，请先安装或加入 PATH'}")
    print(f"Git：{git_exe or '未找到，请先安装或加入 PATH'}")
    settings = core.read_json(Path.home() / ".claude" / "settings.json", {})
    if isinstance(settings, dict):
        env = settings.get("env") or {}
        base_url = env.get("ANTHROPIC_BASE_URL", "")
        model = env.get("ANTHROPIC_DEFAULT_SONNET_MODEL") or settings.get("model") or ""
        if base_url:
            parsed = urlparse(str(base_url).strip())
            reach = "远程"
            if parsed.hostname in ("127.0.0.1", "localhost") and parsed.port:
                try:
                    with socket.create_connection((parsed.hostname, parsed.port), timeout=1.0):
                        reach = "在线"
                except OSError:
                    reach = "未连接（请确认 Magpie 已启动）"
            print(f"Magpie 代理：{base_url}（{reach}）")
        if model:
            print(f"默认模型：{model}")
    print("入口检查完成；没有调用模型。")
    return 0 if executable and git_exe else 1


def show_status(root):
    state = core.read_json(core.runtime(root) / "autopilot/state.json", {})
    print(
        f"自动推进状态：{state.get('status', '尚未启动')} | "
        f"轮数：{state.get('rounds', 0)} | "
        f"通道：{state.get('transport', 'cli')} | "
        f"有效并发：{state.get('effective_workers', '-')}"
    )
    if state.get("active_round"):
        print(f"当前活动轮次：{state['active_round']}")
    if state.get("updated_at"):
        print(f"更新时间：{state['updated_at']}")
    if state.get("message"):
        print(f"说明：{state['message']}")
    print(f"计划文档：{root / 'docs/AUTOPILOT_PLAN.md'}")
    print(f"进展文档：{root / 'docs/AUTOPILOT_PROGRESS.md'}")
    print(f"交接文档：{root / 'docs/AUTOPILOT_HANDOFF.md'}")
    handoff_path = root / "docs/AUTOPILOT_HANDOFF.md"
    if handoff_path.is_file():
        lines = handoff_path.read_text(encoding="utf-8-sig", errors="replace").splitlines()[:15]
        if lines:
            print("\n--- 交接摘要（前 15 行）---")
            for line in lines:
                print(line)
    jobs_dir = core.runtime(root) / "desktop-control/jobs"
    job_paths = [p for p in jobs_dir.glob("*.json") if not p.name.startswith("session-")] if jobs_dir.exists() else []
    if job_paths:
        print("\n--- 最近 Desktop 记录 ---")
        for job_path in sorted(job_paths, key=lambda p: p.stat().st_mtime, reverse=True)[:6]:
            job = core.read_json(job_path, {})
            print(f"Desktop {job.get('role')}: {job.get('status')} | 会话 {job.get('session_id', job.get('token'))}")
    if list((core.runtime(root) / "tasks").glob("*/state.json")):
        print("\n--- 后台单任务状态 ---")
        core.status(root)
    return 0


def parallel_wizard(root, rest, no_pause=False):
    if "--dry-run" in rest or no_pause:
        import autopilot
        return autopilot.main(["--transport", "cli", *rest], root=root)
    print("============================================================")
    print("  Claude Code + Magpie 多路并发无人值守启动")
    print("  说明：不同任务将在独立 Git 副本工作区中并发执行并自动交接")
    print("============================================================\n")
    workers = input("请输入并发路数 [1-4，默认 2]：").strip() or "2"
    if workers not in ("1", "2", "3", "4"):
        print(f"错误：并发路数仅支持 1 到 4，当前输入：{workers}")
        return 1
    max_turns = input("请输入单会话最大轮次 [默认 25，建议 <=30 防 100 轮限制]：").strip() or "25"
    model = input("可选模型覆盖 [直接回车沿用当前 Magpie 配置]：").strip()
    args = ["--transport", "cli", "--workers", workers, "--max-turns", max_turns]
    if model:
        args += ["--model", model]
    args += rest
    import autopilot
    return autopilot.main(args, root=root)


def main(argv=None, root=ROOT):
    parser = argparse.ArgumentParser(description="双击 BAT 使用的 Claude 自动续接菜单")
    parser.add_argument("--check", action="store_true", help="仅检查启动环境，不调用模型")
    parser.add_argument("--menu", action="store_true", help="打开旧版手动任务菜单")
    parser.add_argument("--parallel", action="store_true", help="多路并发交互启动向导")
    parser.add_argument("--lanes", action="store_true", help="启动多泳道独立并发模式（推荐提速）")
    parser.add_argument("--dashboard", action="store_true", help="启动实时监测网页工作台")
    parser.add_argument("--stop", action="store_true", help="当前步骤保存后停止自动推进")
    parser.add_argument("--status", action="store_true", help="查看无人值守状态")
    parser.add_argument("--no-pause", action="store_true", help=argparse.SUPPRESS)
    args, rest = parser.parse_known_args(argv)
    if args.check:
        return check(root)
    if args.stop:
        return core.main(["--root", str(root), "stop"])
    if args.status:
        return show_status(root)
    if args.dashboard:
        import dashboard
        extra = rest if any(x in rest for x in ("--open", "--no-open")) else ["--open", *rest]
        return dashboard.main(extra, root=root)
    if args.lanes:
        import lanes
        return lanes.main(rest, root=root)
    if args.parallel:
        return parallel_wizard(root, rest, no_pause=args.no_pause)
    if not args.menu:
        import autopilot
        if "--dry-run" not in rest:
            print("============================================================")
            print("  Claude Code + Magpie 无人值守全自动推进（CLI 默认模式）")
            print("  - 每步完成更新：任务计划 / 进展报告 / 交接文档")
            print("  - 每步全新会话 UUID，默认单会话上限 25 轮（防 100 轮限制）")
            print("  - 默认 2 路并发（--workers 1..4 或 Claude_Dashboard.bat）")
            print("============================================================\n", flush=True)
        return autopilot.main(["--transport", "cli", *rest], root=root)
    if rest:
        parser.error("手动菜单不接受其他参数")
    print("\nClaude Code 自动续接\n")
    print(f"项目：{root}")
    print("沿用现有 Magpie 配置；每步保存计划、进展与交接，并启动新会话。")
    print("默认：单路运行，每会话最多 30 个 agent 轮次，每次每任务最多 12 个新会话。")
    while True:
        print("\n  [1] 自动开始 / 继续已有任务（直接回车）")
        print("  [2] 新建另一个任务")
        print("  [3] 两路并发开始 / 继续（需要 Git 基线）")
        print("  [4] 查看任务进度")
        print("  [5] 当前步骤交接后停止")
        print("  [6] 打开进度和交接文件夹")
        print("  [7] 处理阻塞后，重试失败任务")
        print("  [0] 退出")
        try:
            choice = input("\n请选择 [1]：").strip() or "1"
            if choice == "0":
                return 0
            if choice in ("1", "2", "3", "7"):
                if not shutil.which("claude"):
                    print("未找到 Claude Code。请安装后重新打开本窗口，或将 claude 加入 PATH。")
                    continue
                # Idempotent, preserving all existing permissions and hooks.
                core.install(root)
            if choice == "1":
                result = continue_tasks(root)
            elif choice == "2":
                result = new_task(root)
            elif choice == "3":
                result = parallel_tasks(root)
            elif choice == "4":
                result = core.main(["--root", str(root), "status"])
            elif choice == "5":
                result = core.main(["--root", str(root), "stop"])
            elif choice == "6":
                folder = core.runtime(root)
                folder.mkdir(parents=True, exist_ok=True)
                os.startfile(str(folder))
                result = 0
            elif choice == "7":
                print("请确保已处理权限、限流或其他报错原因，再开始重试。")
                result = core.main(["--root", str(root), "run", "--resume", "--retry-failed"])
            else:
                print("请输入菜单中的数字。")
                continue
            if result == 2:
                print("\n本轮已停止；可能达到本次会话数量上限或遇到阻塞。请查看上方状态与交接。")
            elif result:
                print("\n未能执行，请按上方错误提示处理；已有进展保留在磁盘。")
            print("\n已返回菜单。继续操作即可，不需要关闭窗口。")
        except EOFError:
            return 0
        except KeyboardInterrupt:
            print("\n已中断。正在执行的任务会保存中断现场；可重新双击 BAT 继续。")
            return 0
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            print(f"\n错误：{exc}\n已有文件已保留，可处理后再试。")


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
