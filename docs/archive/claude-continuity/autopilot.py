#!/usr/bin/env python3
"""Document-driven unattended planner, isolated workers, reviewer and durable apply journal."""
from __future__ import annotations

import argparse
import concurrent.futures
import copy
import hashlib
import json
import os
import re
from pathlib import Path, PurePosixPath
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import urlparse
import uuid

import continuity as core

MASTER_PROMPT = """推进当前 AI 职业情景模拟与能力诊断平台项目。
依据最新计划书、进展报告、交接文档及真实源码决定下一步，不向用户反复询问任务。
优先完成既定计划中当前可验证的工程工作：收口现有链路、补齐关键缺口、修复失败验证。
保留现有技术架构与 BYOK 边界，不创建无关展示页面，不编造功能、实验、专家审核或研究数据。
本次授权是本地工程开发及验证；不对外发布、推送、提交申请、发消息、启动真人研究或擅用真实用户数据。
模型供应商密钥沿用用户已有 Claude/Magpie 配置，不将密钥写入源码或文档。
不修改原项目 Git 历史，不绕过供应商限制。遇限流让调度器等待，不能增加账号或规避额度。
允许在当前独立源码副本内读写代码和执行本地开发/验证命令；不得操作副本之外的业务数据库或文件。
不要自行再启动 Claude/agent、后台守护进程或长期服务；外部调度器负责并发和新会话。
结束时必须返回指定结构化结果，其中 plan/progress/handoff 是中文 Markdown。
进展须区分源码实现、本次实测、历史记录、尚未验证；测试失败或未运行必须如实记录。
无法自动完成的专家、研究、凭据、审批事项记录为人工阻塞；继续挑选其他可执行工程任务。
历史自动文档若出现“占位”等空内容，那是失效记录，不是阻塞证据；应重新核对计划书主文与真实源码。
禁止把 StructuredOutput 与 Read/Glob/Grep/Edit/Write/Bash 放在同一轮并行调用；必须先完成读取、编辑与验证，在最后一轮单独调用 StructuredOutput，且所有字段必须填写真实完整内容，严禁输出“占位”“待填”“TODO”。
"""
AUTO_DOCS = {
    "plan": "docs/AUTOPILOT_PLAN.md",
    "progress": "docs/AUTOPILOT_PROGRESS.md",
    "handoff": "docs/AUTOPILOT_HANDOFF.md",
}
START, END = "<!-- CLAUDE_AUTOPILOT_START -->", "<!-- CLAUDE_AUTOPILOT_END -->"
SKIP_PARTS = {".git", ".local", ".claude", ".codex", ".agents", ".aws", ".archify",
              ".agent-teams", "node_modules", ".venv", "venv", "__pycache__", "target",
              ".next", "out", "dist", "build", "coverage", ".deps", ".wheels", ".mypy_cache",
              ".ruff_cache", ".pytest_cache", ".pytest-scratch", ".vite", "tmpdir", ".pip-tmp"}
SECRET_SUFFIXES = {".db", ".sqlite", ".sqlite3", ".pem", ".key", ".pfx", ".p12", ".docx", ".log", ".pyc"}
PLAN_TASK = {"type": "object", "additionalProperties": False,
             "properties": {"id": {"type": "string"}, "goal": {"type": "string"},
                            "scopes": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                            "acceptance": {"type": "string"}},
             "required": ["id", "goal", "scopes", "acceptance"]}


def schema(extra):
    result = copy.deepcopy(core.SCHEMA)
    result["properties"].update(extra)
    result["required"] += list(extra)
    return result


def planner_schema(max_workers=2):
    return schema({"tasks": {"type": "array", "items": PLAN_TASK, "maxItems": max_workers},
                   "engineering_complete": {"type": "boolean"},
                   "manual_blockers": {"type": "array", "items": {"type": "string"}}})


PLANNER_SCHEMA = planner_schema(2)
REVIEW_SCHEMA = schema({"approved": {"type": "boolean"},
                       "checks": {"type": "array", "items": {
                           "type": "object", "additionalProperties": False,
                           "properties": {"command": {"type": "string"},
                                          "result": {"type": "string", "enum": ["passed", "failed", "not_run"]}},
                           "required": ["command", "result"]}}})


class Halt(RuntimeError):
    def __init__(self, message, kind="blocked"):
        super().__init__(message)
        self.kind = kind


def base(root):
    return core.runtime(root) / "autopilot"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def write_bytes(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_bytes(data)
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def relative(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ValueError(f"无效的相对路径：{value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or any(p in ("..", ".") for p in value.split("/")):
        raise ValueError(f"无效的相对路径：{value}")
    return path.as_posix()


def inside(root, name):
    path = root / relative(name)
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()):
        raise ValueError(f"路径越过工作区边界：{name}")
    return path


def included(name):
    path = PurePosixPath(name)
    lower = path.name.lower()
    if any(p.lower() in SKIP_PARTS or p.lower().startswith(("pip-", "pytest-of-", "tmp")) for p in path.parts):
        return False
    if lower.startswith(".env") and lower != ".env.example":
        return False
    if lower in ("providers.json", "credentials.json", "auth.json", "debug.log"):
        return False
    if lower.startswith(".write-probe") or path.suffix.lower() in SECRET_SUFFIXES:
        return False
    return True


def source_manifest(root):
    # Git's ignore rules keep original private materials and local data out of copies.
    result = subprocess.run(["git", "-C", str(root), "ls-files", "--cached", "--others",
                             "--exclude-standard", "-z"], capture_output=True, check=True)
    names = sorted(set(result.stdout.decode("utf-8").split("\0")) - {""})
    manifest = {}
    for name in names:
        if not included(name):
            continue
        path = inside(root, name)
        if path.is_symlink() or not path.is_file():
            continue
        if path.stat().st_size > 20 * 1024 * 1024:
            raise Halt(f"源码文件过大，未自动复制：{name}")
        manifest[name] = digest(path)
    return manifest


def git(repo, *args):
    # This repository is a local snapshot, never the user's root repository.
    return subprocess.run(["git", "-c", "core.longpaths=true", "-c", "core.autocrlf=false",
                           "-c", "core.hooksPath=" + str(repo / ".git-no-hooks"),
                           "-C", str(repo), *args], check=True, capture_output=True,
                          text=True, encoding="utf-8").stdout.strip()


def document_sources(root):
    selected = ["README.md", "VERSION.md", *AUTO_DOCS.values()]
    directory = root / "docs"
    if directory.exists():
        selected += [p.relative_to(root).as_posix() for p in sorted(directory.glob("*.md"), reverse=True)
                     if any(k in p.stem.lower() for k in ("plan", "progress", "handoff", "交接", "计划", "进展"))]
    selected += [p.relative_to(root).as_posix() for p in sorted(root.glob("*.md"), reverse=True)
                 if any(k in p.stem.lower() for k in ("plan", "progress", "handoff", "交接", "计划", "进展"))]
    # Continue work started with the previous manual runner or an interactive Code session.
    for state_file in sorted((core.runtime(root) / "tasks").glob("*/state.json"))[-3:]:
        selected += [(state_file.parent / name).relative_to(root).as_posix() for name in core.DOCS]
    latest = core.read_json(core.runtime(root) / "desktop/latest.json", {})
    if latest.get("session_id"):
        session_id = core.safe_id(latest["session_id"])
        selected += [(core.runtime(root) / "desktop" / session_id / name).relative_to(root).as_posix()
                     for name in core.DOCS]
    return list(dict.fromkeys(name for name in selected if (root / name).is_file()))[:16]


def project_context(root):
    parts = [f"## 文档 {name}\n{core.read_text(root / name, 45000)}" for name in document_sources(root)]
    return "\n\n".join(parts)


def protected(name):
    name = name.lower()
    return (name in {x.lower() for x in AUTO_DOCS.values()}
            or name in ("start_claude.bat", "stop_claude.bat", "claude_dashboard.bat", "test_claude_desktop.bat")
            or name.startswith("tools/claude-continuity/")
            or name.startswith("docs/project-plan-") or name.startswith("docs/无人值守"))


def validate_tasks(tasks, workers):
    if not isinstance(tasks, list) or len(tasks) > workers:
        raise ValueError("规划任务数超过并发配置")
    ids, scopes = set(), []
    for task in tasks:
        core.safe_id(task["id"])
        if task["id"] in ids or not task.get("goal", "").strip() or not task.get("acceptance", "").strip():
            raise ValueError("规划任务重复或缺少目标/验收要求")
        ids.add(task["id"])
        if not isinstance(task.get("scopes"), list) or not task["scopes"]:
            raise ValueError("任务缺少明确文件范围")
        for scope in task["scopes"]:
            value = relative(scope).rstrip("/")
            if not included(value) or protected(value) or value in ("docs", "tools") or "*" in value:
                raise ValueError(f"任务范围过宽或涉及调度器/受保护文档：{value}")
            for prior, owner in scopes:
                a, b = PurePosixPath(value.lower()), PurePosixPath(prior.lower())
                if owner != task["id"] and (a.is_relative_to(b) or b.is_relative_to(a)):
                    raise ValueError(f"并发任务范围重叠：{value} / {prior}")
            scopes.append((value, task["id"]))
    return tasks


def validate_role_checkpoint(cp, role, workers=2):
    core.validate_checkpoint(cp)
    if role == "PLANNER":
        validate_tasks(cp.get("tasks"), workers)
        if not cp["tasks"] and cp.get("engineering_complete") is not True and not cp.get("manual_blockers"):
            raise ValueError("空任务必须给出具体人工阻塞，或提供工程阶段完成证据；不能用占位结束")
    elif role == "REVIEWER":
        checks = cp.get("checks")
        valid_checks = isinstance(checks, list) and all(
            isinstance(c, dict) and isinstance(c.get("command"), str) and c["command"].strip()
            and c.get("result") in ("passed", "failed", "not_run") for c in checks)
        if not isinstance(cp.get("approved"), bool) or not valid_checks:
            raise ValueError("审查结果缺少合法的 approved/checks")
    return cp


def check_magpie_proxy():
    settings = core.read_json(Path.home() / ".claude" / "settings.json", {})
    if not isinstance(settings, dict):
        return
    env = settings.get("env")
    if not isinstance(env, dict):
        return
    base_url = env.get("ANTHROPIC_BASE_URL", "")
    if not isinstance(base_url, str) or not base_url.strip():
        return
    parsed = urlparse(base_url.strip())
    if parsed.hostname in ("127.0.0.1", "localhost") and parsed.port:
        try:
            with socket.create_connection((parsed.hostname, parsed.port), timeout=1.5):
                return
        except OSError as exc:
            raise Halt(f"本地代理未启动（{base_url} 无法连接）；请先启动 Magpie 后重试", "proxy_offline") from exc


def resolve_default_model(root: Path) -> str | None:
    cfg = core.read_json(base(root) / "config.json", {})
    if isinstance(cfg, dict) and isinstance(cfg.get("model"), str) and cfg["model"].strip():
        return cfg["model"].strip()
    settings = core.read_json(Path.home() / ".claude" / "settings.json", {})
    if isinstance(settings, dict):
        picker = settings.get("modelPicker") or {}
        options = picker.get("options") if isinstance(picker, dict) else None
        if isinstance(options, list):
            for opt in options:
                if isinstance(opt, dict) and isinstance(opt.get("model"), str):
                    m = opt["model"].strip()
                    if m.startswith("xingchiapi/"):
                        return m
    return None


EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")


def resolve_default_effort(root: Path) -> str:
    cfg = core.read_json(base(root) / "config.json", {})
    if isinstance(cfg, dict):
        eff = str(cfg.get("effort") or "").strip().lower()
        if eff in EFFORT_LEVELS:
            return eff
    return "max"


def log_line(root: Path, text: str):
    print(text, flush=True)
    try:
        log_path = base(root) / "controller.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", errors="replace") as f:
            f.write(f"[{core.now()}] {text}\n")
    except OSError:
        pass


def snapshot(root, round_dir):
    repo = round_dir / "repo"
    manifest = source_manifest(root)
    if not manifest:
        raise Halt("没有发现可复制的项目源码")
    repo.mkdir(parents=True, exist_ok=False)
    for name, expected in manifest.items():
        data = inside(root, name).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise Halt(f"复制时文件发生变化：{name}", "conflict")
        write_bytes(inside(repo, name), data)
    git(repo, "init", "--quiet")
    git(repo, "config", "user.name", "Claude Local Autopilot")
    git(repo, "config", "user.email", "autopilot@localhost")
    # Only the inspected source allowlist is staged; no ignored files or credentials.
    for offset in range(0, len(manifest), 80):
        git(repo, "add", "--", *list(manifest)[offset:offset + 80])
    git(repo, "commit", "--quiet", "-m", "Local source snapshot")
    core.write_json(round_dir / "baseline.json", manifest)
    return repo, manifest


def share_dependencies(root, worktree):
    """Reuse installed tooling without copying node_modules or changing project Git state."""
    for name in ("apps/desktop/node_modules", "services/platform/.deps", ".venv"):
        source, target = root / name, worktree / name
        if not source.is_dir() or target.exists():
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            result = subprocess.run(["cmd.exe", "/d", "/c", "mklink", "/J", str(target), str(source)],
                                    capture_output=True)
            if result.returncode:
                print(f"[依赖] 无法映射 {name}；会话须如实记录相关验证是否可运行。", flush=True)
        else:
            target.symlink_to(source, target_is_directory=True)


def latest_checkpoint(folder):
    state = core.read_json(folder / "state.json", {})
    if not state.get("current_snapshot"):
        return None
    path = (folder / state["current_snapshot"]).resolve()
    if not path.is_relative_to((folder / "checkpoints").resolve()):
        raise ValueError("交接快照路径无效")
    return core.read_json(path / "checkpoint.json")


def wait_interruptible(seconds, root, cancel):
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        if cancel.is_set() or (core.runtime(root) / "STOP").exists():
            raise Halt("收到停止请求；已保存现场", "stopped")
        cancel.wait(min(0.5, max(0, until - time.monotonic())))


def execute_role(root, folder, cwd, role, prompt, output_schema, args, cancel, read_only=False):
    if getattr(args, "transport", "cli") == "desktop":
        import desktop_transport
        return desktop_transport.execute_role(root, folder, cwd, role, prompt, output_schema, args, cancel, read_only)
    task = {"id": folder.name, "goal": f"无人值守 {role}：{folder.name}", "cwd": str(cwd),
            "read_only": read_only, "strict_mcp": True,
            "allowed_tools": ["Read", "Glob", "Grep"] if read_only else [*core.DEFAULT_TOOLS, "Bash"],
            "prompt_template": f"ROLE={role}\n" + MASTER_PROMPT + "\n" + prompt,
            "output_schema": output_schema,
            "env": {"PYTHONPATH": os.pathsep.join((str(cwd / "services/platform/src"),
                                                   str(root / "services/platform/.deps"))),
                    "PLATFORM_DATABASE_URL": "sqlite:///" + (cwd / ".local/autopilot-tests.sqlite").as_posix(),
                    "PLATFORM_TEST_DATABASE_URL": "sqlite:///" + (cwd / ".local/autopilot-tests.sqlite").as_posix()}}
    state = core.initialize_task(folder, task)
    existing = latest_checkpoint(folder)
    if existing and state.get("checkpoint_verified") and state["status"] in ("done", "continue", "blocked"):
        artifact = core.read_json(folder / "reviewed-artifact.json", {})
        if role != "REVIEWER" or (artifact.get("checkpoints") == state.get("checkpoints")
                                  and artifact.get("manifest") == source_manifest(cwd)):
            return existing
    for attempt in range(args.retries + 1):
        if cancel.is_set() or (core.runtime(root) / "STOP").exists():
            raise Halt("收到停止请求；已保存现场", "stopped")
        state["status"] = "continue"
        serialized = getattr(args, "rate_serial", None)
        gate = getattr(args, "rate_gate", None)
        acquired = False
        try:
            if serialized is not None and serialized.is_set():
                while not gate.acquire(timeout=0.5):
                    if cancel.is_set() or (core.runtime(root) / "STOP").exists():
                        raise Halt("收到停止请求；已保存现场", "stopped")
                acquired = True
            result = core.run_slice(task, folder, state, root, args, cancel, threading.Event())
        finally:
            if acquired:
                gate.release()
        checkpoint = latest_checkpoint(folder)
        if (result.get("checkpoint_verified") and result["status"] in ("done", "continue", "blocked")
                and result.get("checkpoints", 0) > state.get("checkpoints", 0)):
            try:
                validate_role_checkpoint(checkpoint, role, args.workers)
            except (ValueError, TypeError, KeyError) as exc:
                state = {**result, "status": "error", "error_kind": "invalid_result",
                         "summary": f"{role} 结构化结果不合格：{exc}", "updated_at": core.now()}
                core.write_json(folder / "state.json", state)
                core.atomic(folder / "RECOVERY.md",
                            f"# {role} 结构化结果不合格\n\n原因：{exc}\n\n请重新读取项目文档与真实源码并输出有效结果。\n")
                if attempt >= args.retries:
                    raise Halt(f"{role} 未完成：{state['summary']}；现场：{folder}", "invalid_result")
                print(f"[{role}] invalid_result：{exc}；1 秒后使用新会话重试（{attempt + 1}/{args.retries}）", flush=True)
                wait_interruptible(1, root, cancel)
                continue
            if role == "REVIEWER":
                core.write_json(folder / "reviewed-artifact.json", {
                    "checkpoints": result["checkpoints"], "manifest": source_manifest(cwd)})
            return checkpoint
        state = result
        kind = result.get("error_kind", "invalid_result")
        if kind == "rate_limit" and serialized is not None and not serialized.is_set():
            serialized.set()
            print("[自动推进] 检测到限流；本次运行后续新会话自动降为串行，并继续退避等待。", flush=True)
        if kind in ("auth", "permission") or attempt >= args.retries:
            raise Halt(f"{role} 未完成：{result.get('summary', kind)}；现场：{folder}", kind)
        delay = min(args.retry_max, args.retry_base * (2 ** attempt)) if kind in ("rate_limit", "transient") else 1
        print(f"[{role}] {kind}；{delay} 秒后使用新会话重试（{attempt + 1}/{args.retries}）", flush=True)
        wait_interruptible(delay, root, cancel)
    raise Halt("重试次数耗尽")


def changed_files(worktree, baseline):
    current = source_manifest(worktree)
    return {name: current.get(name) for name in sorted(set(current) | set(baseline))
            if current.get(name) != baseline.get(name)}


def source_drift(root, baseline):
    current = source_manifest(root)
    return [name for name in set(current) | set(baseline)
            if current.get(name) != baseline.get(name) and name not in AUTO_DOCS.values()
            and not name.startswith("docs/project-plan-")]


def collect_worker(repo, worktree, baseline, task):
    changed = changed_files(worktree, baseline)
    for name in changed:
        if protected(name) or not any(name == s or name.startswith(s.rstrip("/") + "/") for s in task["scopes"]):
            raise Halt(f"任务 {task['id']} 改动越界：{name}", "scope_conflict")
    if len(changed) > 100:
        raise Halt("单个任务改动超过 100 个文件；保留现场供复核")
    for name, value in changed.items():
        if digest(inside(repo, name)) != baseline.get(name):
            raise Halt(f"任务之间存在改动冲突：{name}", "conflict")
        target = inside(repo, name)
        if value is None:
            target.unlink(missing_ok=True)
        else:
            data = inside(worktree, name).read_bytes()
            if len(data) > 4 * 1024 * 1024:
                raise Halt(f"生成的文件超过单步限制：{name}")
            write_bytes(target, data)
    return list(changed)


def document_payloads(root, report, stage):
    at = core.now()
    header = f"> 自动推进状态：{stage}；更新时间：{at}。源码改动是否写回以进展记录为准。\n\n"
    payload = {}
    payload[AUTO_DOCS["plan"]] = ("# 自动推进任务计划\n\n" + header + report["plan"] + "\n").encode("utf-8")
    previous = core.read_text(root / AUTO_DOCS["progress"], 100000)
    if not previous:
        previous = "# 自动推进进展报告\n"
    entry = f"\n\n## {at} · {stage}\n\n{report['progress']}\n"
    payload[AUTO_DOCS["progress"]] = (previous + entry).encode("utf-8")
    payload[AUTO_DOCS["handoff"]] = ("# 自动推进交接\n\n" + header + report["handoff"] + "\n").encode("utf-8")
    plans = sorted((root / "docs").glob("project-plan-*.md")) if (root / "docs").exists() else []
    if plans:
        plan = plans[-1]
        text = plan.read_text(encoding="utf-8-sig")
        if START in text:
            if END not in text or text.index(END) < text.index(START):
                raise Halt("原计划书中的自动更新区域标记不完整；未覆盖原文")
            left, rest = text.split(START, 1)
            _, right = rest.split(END, 1)
        else:
            left, right = text.rstrip() + "\n\n", "\n"
        section = (f"{START}\n## 自动推进记录\n\n更新时间：{at}；状态：{stage}。\n\n"
                   f"{report['summary']}\n\n"
                   "详细记录：[任务计划](AUTOPILOT_PLAN.md)、[进展报告](AUTOPILOT_PROGRESS.md)、"
                   f"[交接文档](AUTOPILOT_HANDOFF.md)。\n{END}")
        payload[plan.relative_to(root).as_posix()] = (left + section + right).encode("utf-8")
    return payload


def publish(root, report, stage):
    for name, data in document_payloads(root, report, stage).items():
        write_bytes(inside(root, name), data)
    core.append_event(base(root), {"event": "documents", "stage": stage, "summary": report["summary"]})


def prepare_transaction(root, directory, changes):
    entries = {}
    # Complete conflict preflight before writing any project file.
    for name, item in changes.items():
        target = inside(root, name)
        if target.exists() and not target.is_file():
            raise Halt(f"目标不是普通文件：{name}", "conflict")
        if digest(target) != item["expected"]:
            raise Halt(f"原文件已被其他程序修改：{name}", "conflict")
    for name, item in changes.items():
        target = inside(root, name)
        before = target.read_bytes() if target.exists() else None
        after = item["data"]
        if before is not None:
            write_bytes(inside(directory / "before", name), before)
        if after is not None:
            write_bytes(inside(directory / "after", name), after)
        entries[name] = {"before": item["expected"],
                         "after": hashlib.sha256(after).hexdigest() if after is not None else None}
    journal = {"status": "prepared", "entries": entries, "created_at": core.now()}
    core.write_json(directory / "journal.json", journal)
    return journal


def finish_transaction(root, directory):
    journal = core.read_json(directory / "journal.json")
    if journal["status"] == "committed":
        return
    if journal["status"] not in ("prepared", "applying"):
        raise Halt(f"写回事务需复核：{directory}", "conflict")
    # Supports restart after a crash between any two individual atomic file writes.
    for name, entry in journal["entries"].items():
        if digest(inside(root, name)) not in (entry["before"], entry["after"]):
            raise Halt(f"写回恢复时发现用户改动：{name}；备份保留在 {directory}", "conflict")
    journal["status"] = "applying"
    core.write_json(directory / "journal.json", journal)
    try:
        for name, entry in journal["entries"].items():
            target = inside(root, name)
            current = digest(target)
            if current == entry["after"]:
                continue
            if current != entry["before"]:
                raise Halt(f"写回过程中原文件变化：{name}", "conflict")
            if entry["after"] is None:
                target.unlink(missing_ok=True)
            else:
                data = inside(directory / "after", name).read_bytes()
                if hashlib.sha256(data).hexdigest() != entry["after"]:
                    raise Halt("事务保存的数据校验失败")
                write_bytes(target, data)
    except BaseException:
        # Only roll back bytes still equal to our own write; never revert later user edits.
        for name, entry in journal["entries"].items():
            target = inside(root, name)
            if digest(target) != entry["after"]:
                continue
            if entry["before"] is None:
                target.unlink(missing_ok=True)
            else:
                write_bytes(target, inside(directory / "before", name).read_bytes())
        journal["status"] = "rolled_back"
        core.write_json(directory / "journal.json", journal)
        raise
    journal.update(status="committed", completed_at=core.now())
    core.write_json(directory / "journal.json", journal)


def format_checks(repo, changed):
    results = []
    for name in changed:
        path = inside(repo, name)
        if not path.exists():
            continue
        if path.suffix == ".py":
            compile(path.read_bytes(), name, "exec")
            results.append(f"Python 语法通过：{name}")
        elif path.suffix == ".json":
            json.loads(path.read_text(encoding="utf-8-sig"))
            results.append(f"JSON 解析通过：{name}")
    return results


def _norm_cmd(cmd: str) -> str:
    return " ".join(cmd.strip().lower().split())


def _split_compound(cmd: str) -> list[str]:
    return [part.strip() for part in re.split(r"\s*(?:&&|;)\s*", _norm_cmd(cmd)) if part.strip()]


def _single_cmd_signature(part: str) -> tuple[str, str]:
    tokens = part.split()
    if not tokens:
        return "", ""
    if "git" in tokens[0] and "diff" in tokens and "--check" in tokens:
        return "git_diff_check", ""
    if "pnpm" in tokens[0] or "npm" in tokens[0]:
        script = next((t for t in reversed(tokens) if not t.startswith("-") and t not in ("pnpm", "npm", "run", "exec", "apps/desktop")), "")
        return f"node:{script}", ""
    if "cargo" in tokens[0]:
        sub = next((t for t in tokens[1:] if not t.startswith("-")), "")
        return f"cargo:{sub}", ""
    if any("validate_content.py" in t for t in tokens):
        return "validate_content", ""
    if any("validate_contracts.py" in t for t in tokens):
        return "validate_contracts", ""
    if any("typecheck.py" in t for t in tokens):
        return "typecheck", ""
    if any("mypy" in t for t in tokens):
        return "mypy", ""
    if any("ruff" in t for t in tokens):
        return "ruff", ""
    if any("pytest" in t or "run-tests.py" in t for t in tokens):
        paths = [t for t in tokens if ("/" in t or t.endswith(".py")) and not t.startswith("-") and "run-tests.py" not in t and "pytest" not in t]
        return "pytest", paths[0] if paths else ""
    if any("unittest" in t for t in tokens):
        return "unittest", ""
    return "", ""


def _supersedes(failed_cmd: str, passed_cmd: str) -> bool:
    nf, np = _norm_cmd(failed_cmd), _norm_cmd(passed_cmd)
    if nf == np or nf in np:
        return True
    f_parts = _split_compound(failed_cmd)
    p_parts = _split_compound(passed_cmd)
    for fp in f_parts:
        f_fam, f_scope = _single_cmd_signature(fp)
        if not f_fam:
            return False
        matched = False
        for pp in p_parts:
            p_fam, p_scope = _single_cmd_signature(pp)
            if p_fam != f_fam:
                continue
            if not p_scope or not f_scope or f_scope == p_scope or f_scope.startswith(p_scope.rstrip("/") + "/"):
                matched = True
                break
        if not matched:
            return False
    return True


def evaluate_checks(checks) -> tuple[bool, str]:
    if not isinstance(checks, list) or not any(isinstance(c, dict) and c.get("result") == "passed" for c in checks):
        return False, "自检未通过或缺少 passed 验证项，未写回主目录"
    for i, item in enumerate(checks):
        if not isinstance(item, dict) or item.get("result") != "failed":
            continue
        cmd_i = str(item.get("command") or "")
        later_passed = [
            str(later.get("command") or "")
            for later in checks[i + 1:]
            if isinstance(later, dict) and later.get("result") == "passed"
        ]
        if not any(_supersedes(cmd_i, cmd_j) for cmd_j in later_passed):
            return False, f"终态验证存在未修复失败：{cmd_i}"
    return True, ""


def report_checkpoint(summary, plan, progress, handoff, status="continue"):
    return {"status": status, "summary": summary, "plan": plan, "progress": progress, "handoff": handoff}


def run_round(root, directory, args, cancel):
    meta_path = directory / "round.json"
    meta = core.read_json(meta_path)
    if meta is None:
        repo, baseline = snapshot(root, directory)
        meta = {"phase": "planning", "repo": str(repo), "round": directory.name,
                "created_at": core.now(), "initial_context": project_context(root)}
        core.write_json(meta_path, meta)
    repo = Path(meta["repo"])
    baseline = core.read_json(directory / "baseline.json")
    if meta["phase"] == "applied":
        return "applied"
    transaction = directory / "transaction"
    if (transaction / "journal.json").exists():
        finish_transaction(root, transaction)
        meta["phase"] = "applied"
        core.write_json(meta_path, meta)
        return "applied"
    if meta["phase"] == "planning":
        log_line(root, f"[PLANNER] 启动规划会话（并发目标={args.workers}，模型={args.model or '默认'}，推理强度={getattr(args, 'effort', 'max')}）")
        prompt = ("你是本轮项目协调者。只读核对源码与以下真实项目文档。\n" + meta["initial_context"] +
                  f"\n选出最多 {args.workers} 项当前最高优先级、彼此无依赖且文件范围不重叠的小任务。"
                  "快速决策：尽量在 6–10 次工具调用内完成核对并单独调用 StructuredOutput，不要逐个读完整个仓库。"
                  "优先拆出互不依赖、文件范围不重叠的并行任务，让外部并发执行器立刻开跑。"
                  "任务要足够小，可在一个会话内完成并验证；不要重复已经有事实证据完成的工作。"
                  "tasks 中每项含短英文 id、goal、scopes（具体相对文件/目录）、acceptance。"
                  "不得将 tools/claude-continuity、Start_Claude.bat、AUTOPILOT 文档或原项目计划书列为改动范围；"
                  "这些由调度器管理。两个任务不得同时改 contracts 等公共接口。"
                  "需要依赖的工作留到下一轮，不把不独立的任务硬凑成并发。"
                  "计划必须关注整个当前工程阶段，不能只复述选中任务。"
                  "没有可自动完成的任务时 tasks=[]；只有可验证工程阶段收口才 engineering_complete=true；"
                  "真人、专家、审批、真实密钥阻塞列入 manual_blockers，不把这些记成完成。")
        planned = execute_role(root, directory / "planner", repo, "PLANNER", prompt,
                               planner_schema(args.workers), args, cancel, read_only=True)
        try:
            tasks = validate_tasks(planned.get("tasks"), args.workers)
            if not tasks and planned.get("engineering_complete") is not True and not planned.get("manual_blockers"):
                raise ValueError("空任务必须给出具体人工阻塞，或提供工程阶段完成证据；不能用占位结束")
        except (ValueError, TypeError, KeyError) as exc:
            planned["progress"] += f"\n\n调度器拒绝了无效任务拆分：{exc}。源码未改动；下一轮重新规划。"
            publish(root, planned, "任务拆分不合格，重新规划")
            meta.update(phase="rejected", report=planned)
            core.write_json(meta_path, meta)
            return "no_progress"
        if not tasks:
            if source_drift(root, baseline):
                raise Halt("规划期间原项目源码发生变化，重新读取现状后再判断阶段是否完成", "conflict")
            stage = "当前可自动执行的工程阶段收口" if planned.get("engineering_complete") else "待人工条件"
            planned["handoff"] += "\n\n人工事项：\n" + "\n".join(planned.get("manual_blockers", []))
            publish(root, planned, stage)
            meta.update(phase="complete" if planned.get("engineering_complete") else "blocked", report=planned)
            core.write_json(meta_path, meta)
            return meta["phase"]
        meta.update(phase="working", tasks=tasks, planned=planned)
        core.write_json(meta_path, meta)
        publish(root, planned, "任务已规划；改动尚未写回")
    if meta["phase"] == "working":
        task_specs = meta["tasks"]
        log_line(root, f"[WORKER] 并发启动 {len(task_specs)} 路任务：{[t['id'] for t in task_specs]}")
        for task in task_specs:
            worktree = directory / "workers" / task["id"]
            if not worktree.exists():
                worktree.parent.mkdir(parents=True, exist_ok=True)
                git(repo, "worktree", "add", "--quiet", "-b", "worker-" + task["id"], str(worktree), "HEAD")
            if not (worktree / ".git").is_file():
                raise Halt(f"工作目录创建未完成，保留现场并重新规划：{worktree}", "conflict")
            share_dependencies(root, worktree)
        def worker(task):
            worktree = directory / "workers" / task["id"]
            prompt = (f"你是独立工程执行者。TASK_SPEC={json.dumps(task, ensure_ascii=False)}\n"
                      f"只允许修改范围：{', '.join(task['scopes'])}。其他范围的需求写入交接，留下一轮。\n"
                      "执行目标和验收要求，运行与改动相符的本地验证；不要只给建议。"
                      "禁止修改 Git 提交、工作树管理、调度器及共享计划文档。"
                      "不得使用原项目目录的真实数据库、用户记录、凭据文件或外部付费调用。\n"
                      + meta["initial_context"])
            cp = execute_role(root, directory / "worker-state" / task["id"], worktree,
                              "WORKER", prompt, core.SCHEMA, args, cancel)
            return task, cp
        failures = []
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = {pool.submit(worker, t): t for t in task_specs}
            try:
                for future in concurrent.futures.as_completed(pending):
                    task = pending[future]
                    try:
                        _, cp = future.result()
                        meta.setdefault("worker_reports", {})[task["id"]] = cp
                        progress = (f"任务 {task['id']} 在独立目录完成本步交接，尚未写回主项目。\n\n" + cp["progress"])
                        report = report_checkpoint(cp["summary"], meta["planned"]["plan"], progress,
                                                   cp["handoff"] + f"\n\n工作目录：{directory / 'workers' / task['id']}")
                        publish(root, report, "并发执行中；等待汇总验证")
                        core.write_json(meta_path, meta)
                    except Halt as exc:
                        failures.append(exc)
                        meta.setdefault("worker_errors", {})[task["id"]] = str(exc)
                        core.write_json(meta_path, meta)
            except BaseException:
                cancel.set()
                raise
        if failures and not meta.get("worker_reports"):
            raise failures[0]
        # Rebuild staging from the immutable base after a previously interrupted collection.
        already = changed_files(repo, baseline)
        for name in already:
            if name in baseline:
                original = subprocess.run(["git", "-C", str(repo), "show", "HEAD:" + name],
                                          check=True, capture_output=True).stdout
                write_bytes(inside(repo, name), original)
            else:
                inside(repo, name).unlink(missing_ok=True)
        changed = []
        for task in task_specs:
            cp = meta.get("worker_reports", {}).get(task["id"])
            if cp and cp["status"] != "blocked":
                changed += collect_worker(repo, directory / "workers" / task["id"], baseline, task)
        meta.update(phase="reviewing", changed=sorted(set(changed)))
        core.write_json(meta_path, meta)
    if meta["phase"] == "reviewing":
        share_dependencies(root, repo)
        if not meta["changed"]:
            publish(root, report_checkpoint("本轮没有可写回的源码改动", meta["planned"]["plan"],
                    "执行者没有产出可整合改动；保留各会话交接和错误记录。", json.dumps(meta.get("worker_reports", {}), ensure_ascii=False)),
                    "未取得源码进展")
            meta["phase"] = "no_progress"
            core.write_json(meta_path, meta)
            return "no_progress"
        checks = format_checks(repo, meta["changed"])
        log_line(root, f"[REVIEWER] 启动集成审查，涉及 {len(meta['changed'])} 个文件")
        prompt = ("你是独立集成审查与验证者；必须读取当前源码实际差异并独立运行适当验证。"
                  "这些是并发任务汇总到当前副本的改动，尚未写回原项目。\n"
                  f"CHANGED_PATHS={json.dumps(meta['changed'], ensure_ascii=False)}\n"
                  f"执行者交接：{json.dumps(meta.get('worker_reports', {}), ensure_ascii=False)}\n"
                  f"机器格式检查：{json.dumps(checks, ensure_ascii=False)}\n"
                  f"可修复的路径范围：{json.dumps([s for t in meta['tasks'] for s in t['scopes']], ensure_ascii=False)}。"
                  "只在这些范围内修复集成缺陷；需要额外路径时不批准，留到下一轮规划。"
                  "必须实际运行与改动匹配的验证，不能只依赖执行者声称通过。"
                  "checks 每项写实际命令和 passed/failed/not_run；只记录定稿后的终态验证命令，修复前失败记录写在 progress 正文中。Windows 检查空白请用 git -c core.whitespace=cr-at-eol diff --check。"
                  "没有可运行的有效验证或终态关键验证失败则 approved=false，说明阻塞和下一轮修复要求。"
                  "approved=true 表示仅同意当前增量写回，不能宣称整个项目完成。"
                  "plan 为更新后的完整工程阶段计划；progress 描述本轮真实改动及验证证据；"
                  "handoff 写当前未完成任务、关键决策和下一轮可执行工作。\n" + meta["initial_context"])
        reviewed = execute_role(root, directory / "reviewer", repo, "REVIEWER", prompt,
                                REVIEW_SCHEMA, args, cancel)
        valid_checks = (isinstance(reviewed.get("checks"), list) and all(
            isinstance(c, dict) and isinstance(c.get("command"), str) and c["command"].strip()
            and c.get("result") in ("passed", "failed", "not_run") for c in reviewed["checks"]))
        checks_ok, _ = evaluate_checks(reviewed.get("checks")) if valid_checks else (False, "")
        if reviewed.get("approved") is not True or not valid_checks or not checks_ok:
            publish(root, reviewed, "集成验证未通过；源码尚未写回")
            meta.update(phase="rejected", report=reviewed)
            core.write_json(meta_path, meta)
            return "no_progress"
        changed = changed_files(repo, baseline)
        scopes = [s for t in meta["tasks"] for s in t["scopes"]]
        for name in changed:
            if protected(name) or not any(name == s or name.startswith(s.rstrip("/") + "/") for s in scopes):
                raise Halt(f"集成审查改动越界：{name}", "scope_conflict")
        format_checks(repo, changed)
        # Main-project changes made since the snapshot invalidate this round; preserve its work.
        drift = source_drift(root, baseline)
        if drift:
            raise Halt("检测到其他程序改动原项目，本轮补丁已保留；下一轮重新读取现状：" + ", ".join(sorted(drift)[:10]), "conflict")
        payload = {name: {"expected": baseline.get(name),
                          "data": inside(repo, name).read_bytes() if value is not None else None}
                   for name, value in changed.items()}
        reviewed["progress"] += "\n\n调度器将当前增量通过带备份的事务写回；不会创建原仓库提交。"
        for name, data in document_payloads(root, reviewed, "本轮增量已验证并写回").items():
            payload[name] = {"expected": digest(inside(root, name)), "data": data}
        prepare_transaction(root, transaction, payload)
        finish_transaction(root, transaction)
        meta.update(phase="applied", report=reviewed, applied_at=core.now())
        core.write_json(meta_path, meta)
        core.append_event(base(root), {"event": "applied", "round": directory.name, "files": list(changed)})
        return "applied"
    return meta["phase"]


def run(root, args):
    if (getattr(args, "transport", "cli") == "cli" and not shutil.which(args.claude)) or not shutil.which("git"):
        raise Halt("需要 PATH 中存在 Claude Code 和 Git；请检查安装")
    if not 1 <= args.workers <= 4 or not 1 <= args.max_turns <= 60 or args.retries < 0:
        raise ValueError("并发数为 1–4，单会话轮次为 1–60，重试次数不能为负")
    active_model = args.model or (resolve_default_model(root) if args.claude == "claude" else None)
    active_effort = getattr(args, "effort", None) or resolve_default_effort(root)
    if args.dry_run:
        print(f"无人值守预览：并发 {args.workers}；单会话 {args.max_turns} 轮；每阶段最多重试 {args.retries} 次。")
        print(f"模型：{active_model or '沿用 CLI 默认'}；推理强度：{active_effort}")
        print("文档：\n" + "\n".join(document_sources(root)))
        print("会话入口：" + ("Claude Desktop Code 的真实界面聊天" if getattr(args, "transport", "cli") == "desktop" else "Claude Code CLI"))
        print(f"可复制源码：{len(source_manifest(root))} 个文件；不需要原仓库有首次提交。")
        print("仅预览，没有调用模型、创建工作副本或写入业务文件。")
        return 0
    if active_model and not args.model:
        args.model = active_model
    args.effort = active_effort
    if getattr(args, "transport", "cli") == "cli" and args.claude == "claude":
        check_magpie_proxy()
    base(root).mkdir(parents=True, exist_ok=True)
    with core.lock(core.runtime(root) / "runner.lock"):
        if getattr(args, "transport", "cli") == "desktop":
            from desktop_transport import compile_bridge
            compile_bridge(root)
            core.install(root)
        stop = core.runtime(root) / "STOP"
        stop.unlink(missing_ok=True)  # Explicit double-click means start/continue.
        state_path = base(root) / "state.json"
        state = core.read_json(state_path, {"rounds": 0, "stagnant": 0})
        args.rate_serial, args.rate_gate = threading.Event(), threading.Lock()
        cancel = threading.Event()
        count = 0
        try:
            while not stop.exists() and (not args.max_cycles or count < args.max_cycles):
                if shutil.disk_usage(root).free < 1024 ** 3:
                    raise Halt("可用磁盘不足 1 GB，已保留进度并停止")
                active = state.get("active_round")
                if active:
                    directory = inside(base(root), active)
                    meta = core.read_json(directory / "round.json", {})
                    if meta.get("phase") in ("applied", "no_progress", "rejected", "conflict", "complete", "blocked"):
                        active = None
                    elif state.get("status") == "desktop_ui" and getattr(args, "transport", "cli") == "cli" and meta.get("phase") == "planning":
                        active = None
                    elif not meta and (directory / "repo").exists():
                        # Preserve an interrupted copy; start another snapshot rather than overwriting it.
                        active = None
                if not active:
                    state["rounds"] += 1
                    directory = base(root) / "rounds" / f"{state['rounds']:05d}-{uuid.uuid4().hex[:8]}"
                    directory.mkdir(parents=True)
                    state["active_round"] = directory.relative_to(base(root)).as_posix()
                state.update(status="running", transport=getattr(args, "transport", "cli"), updated_at=core.now())
                core.write_json(state_path, state)
                log_line(root, f"[自动推进] 第 {state['rounds']} 轮（模型：{args.model or '默认'}；推理强度：{args.effort}；并发：{args.workers}）：{directory}")
                try:
                    outcome = run_round(root, directory, args, cancel)
                except Halt as exc:
                    if exc.kind in ("conflict", "scope_conflict"):
                        meta = core.read_json(directory / "round.json", {})
                        meta.update(phase="conflict" if exc.kind == "conflict" else "rejected", error=str(exc))
                        core.write_json(directory / "round.json", meta)
                        publish(root, report_checkpoint(str(exc), core.read_text(root / AUTO_DOCS['plan']),
                                "未写回未经确认的改动；独立工作副本和补丁现场已保留。", str(directory)), "本轮改动未写回，重新规划")
                        outcome = "no_progress"
                    else:
                        raise
                count += 1
                if outcome in ("complete", "blocked"):
                    state.update(status="engineering_complete" if outcome == "complete" else "blocked")
                    break
                state["stagnant"] = 0 if outcome == "applied" else state.get("stagnant", 0) + 1
                state["active_round"] = None
                core.write_json(state_path, state)
                if state["stagnant"] >= 3:
                    raise Halt("连续三轮没有通过验证的源码进展；已记录全部现场，停止空转")
                wait_interruptible(args.cycle_delay, root, cancel)
            else:
                state["status"] = "stopped" if stop.exists() else "cycle_limit"
        except KeyboardInterrupt:
            cancel.set()
            core.atomic(stop, "用户中断自动推进\n")
            state.update(status="stopped", message="用户中断；新会话可从已保存阶段续接")
        except (Halt, OSError, ValueError, subprocess.SubprocessError) as exc:
            state.update(status=getattr(exc, "kind", "error"), message=str(exc))
            publish(root, report_checkpoint(str(exc), core.read_text(root / AUTO_DOCS['plan']) or "等待恢复当前工程阶段",
                    "自动推进暂停；未验证的改动未宣称完成。\n\n" + str(exc),
                    f"下次启动先恢复 {state.get('active_round')}；检查各阶段日志和交接。"), "已保存现场并暂停")
            print(f"[自动推进] {exc}", file=sys.stderr, flush=True)
        finally:
            cancel.set()
            state["updated_at"] = core.now()
            state["effective_workers"] = 1 if args.rate_serial.is_set() else args.workers
            core.write_json(state_path, state)
        print(f"[自动推进] 状态：{state['status']}；文档：{root / 'docs' / 'AUTOPILOT_HANDOFF.md'}", flush=True)
        return 0 if state["status"] == "engineering_complete" else 2


def main(argv=None, root=None):
    parser = argparse.ArgumentParser(description="按计划书、进展与交接进行无人值守并发开发")
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--max-turns", type=int, default=25)
    parser.add_argument("--max-cycles", type=int, default=0, help="0 表示持续到阶段完成或遇到无法自动处理的阻塞")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--retries", type=int, default=5)
    parser.add_argument("--retry-base", type=float, default=60)
    parser.add_argument("--retry-max", type=float, default=900)
    parser.add_argument("--cycle-delay", type=float, default=2)
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--model")
    parser.add_argument("--effort", choices=EFFORT_LEVELS, default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--transport", choices=("desktop", "cli"), default="cli")
    parser.add_argument("--desktop-test", action="store_true", help="仅在 Desktop 建立连接测试聊天，不改业务源码")
    args = parser.parse_args(argv)
    root = (root or Path(__file__).resolve().parents[2]).resolve()
    try:
        if args.desktop_test:
            from desktop_transport import execute_role as run_desktop
            with core.lock(core.runtime(root) / "runner.lock"):
                core.install(root)
                (core.runtime(root) / "STOP").unlink(missing_ok=True)
                tests = core.runtime(root) / "desktop-control/tests"
                unfinished = []
                for saved in tests.glob("*/state.json"):
                    old = core.read_json(saved, {})
                    token = old.get("desktop_job", old.get("session_id", ""))
                    if not re.fullmatch(r"[0-9a-f-]{36}", token):
                        continue
                    job = core.read_json(core.runtime(root) / "desktop-control/jobs" / (token + ".json"), {})
                    if job.get("acknowledged_at") and job.get("status") == "running":
                        unfinished.append(saved.parent)
                folder = unfinished[-1] if unfinished else tests / str(uuid.uuid4())
                cp = run_desktop(root, folder, root, "UI_TEST",
                    "这是 Desktop 界面连接测试。只验证你在真实 Code 界面收到此消息。"
                    "不要修改任何业务源码，不运行测试或服务，不推进项目。"
                    "仅按结尾要求在指定测试交接目录写三份中文文档和 result.json，status=done，"
                    "summary 含 DESKTOP_UI_OK。进展如实写已收到消息并完成本次连接测试交接，然后结束。",
                    core.SCHEMA, args, threading.Event())
                print(cp["summary"])
                return 0
        return run(root, args)
    except (Halt, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"无人值守启动失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
