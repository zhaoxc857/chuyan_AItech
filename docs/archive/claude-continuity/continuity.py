#!/usr/bin/env python3
"""Durable checkpoints and fresh Claude Code sessions; Python 3.10+, stdlib only."""
from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

SCRIPT = Path(__file__).resolve()
DOCS = ("PLAN.md", "PROGRESS.md", "HANDOFF.md")
STATUSES = ("continue", "done", "blocked")
SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {
        "status": {"type": "string", "enum": list(STATUSES)},
        **{k: {"type": "string", "minLength": 1} for k in
           ("summary", "plan", "progress", "handoff")},
    },
    "required": ["status", "summary", "plan", "progress", "handoff"],
}
DEFAULT_TOOLS = ["Read", "Glob", "Grep", "Edit", "Write"]


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def read_json(path, default=None):
    return json.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else default


def atomic(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path, data):
    atomic(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def read_text(path, limit=14000):
    if not path.exists():
        return ""
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    return text if len(text) <= limit else "[前文省略，请按需读取完整文件]\n" + text[-limit:]


def safe_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", value):
        raise ValueError("任务 ID 仅允许 1–64 个英文字母、数字、下划线和连字符")
    return value


@contextlib.contextmanager
def lock(path):
    """Kernel advisory lock; automatically released even after a crashed process."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as file:
        file.seek(0, os.SEEK_END)
        if file.tell() == 0:
            file.write(b"0")
            file.flush()
        file.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError(f"已有进程正在使用此状态目录：{path}") from exc
        try:
            yield
        finally:
            file.seek(0)
            if os.name == "nt":
                msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(file, fcntl.LOCK_UN)


def runtime(root):
    return root / ".local" / "claude-continuity"


def fingerprints(folder):
    return {name: hashlib.sha256((folder / name).read_bytes()).hexdigest()
            if (folder / name).exists() else None for name in DOCS}


def append_event(folder, data):
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "events.jsonl").open("a", encoding="utf-8") as file:
        file.write(json.dumps({"at": now(), **data}, ensure_ascii=False) + "\n")


def context(folder):
    return "\n\n".join(f"## {name}\n{read_text(folder / name)}" for name in DOCS)


def hook_settings():
    # Forward slashes and quotes work under both Git Bash and Windows shells.
    command = f'"{Path(sys.executable).as_posix()}" "{SCRIPT.as_posix()}" hook'
    return {"hooks": {event: [{"hooks": [{"type": "command", "command": command,
                                         "timeout": 10}]}]
                      for event in ("SessionStart", "UserPromptSubmit", "PostToolUse", "Stop", "SessionEnd")}}


def install(root):
    path = root / ".claude" / "settings.local.json"
    settings = read_json(path, {})
    hooks = settings.setdefault("hooks", {})
    additions = hook_settings()["hooks"]
    changed = False
    for event, groups in additions.items():
        existing = hooks.setdefault(event, [])
        command = groups[0]["hooks"][0]["command"]
        if not any(h.get("command") == command for group in existing
                   for h in group.get("hooks", [])):
            existing.extend(groups)
            changed = True
    if changed:
        if path.exists():
            backup = runtime(root) / "backups" / (uuid.uuid4().hex + ".settings.local.json")
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, backup)
        write_json(path, settings)
    print(f"项目钩子{'已安装' if changed else '已存在'}：{path}")


def handle_hook(data, root):
    event = data.get("hook_event_name", "")
    # The supervisor owns managed-session documents and validates structured results.
    if os.environ.get("CLAUDE_CONTINUITY_MANAGED") == "1":
        return {}
    from desktop_transport import managed_hook
    managed = managed_hook(data, SCRIPT.parents[2])
    if managed is not None:
        return managed
    if event == "PostToolUse":
        return {}
    session = safe_id(data.get("session_id", "unknown"))
    desktop = runtime(root) / "desktop"
    folder = desktop / session
    folder.mkdir(parents=True, exist_ok=True)
    with lock(folder / ".lock"):
        meta = read_json(folder / "session.json", {"session_id": session, "turns": 0})
        if event == "SessionStart":
            # A fresh UUID gets a copy of the last complete handoff, never shared files.
            previous = read_json(desktop / "latest.json", {})
            prior_id = previous.get("session_id", "")
            if prior_id and safe_id(prior_id) != session:
                for name in DOCS:
                    prior = desktop / prior_id / name
                    if prior.exists() and not (folder / name).exists():
                        atomic(folder / name, read_text(prior, 1000000))
            instructions = (
                f"交接目录：{folder.as_posix()}。先阅读目录内已有 PLAN.md、PROGRESS.md、HANDOFF.md；"
                "若尚不存在，先依据用户任务建立这三个文件。每完成一个可验收子任务，立即更新三份文件。"
                "计划须列出已完成/进行中/待做项；进展须写改动文件、实际运行的验证及结果；"
                "交接须写当前状态、未完成事项、阻塞、关键决策和下一步可执行命令。"
                "不能把未运行的测试写成已通过。结束回复前务必更新交接文件。"
                "如果读到的是其他任务的交接，须先核对本次用户目标，不能自行接管其他任务。"
                "手动界面的轮数仅作提醒；全自动切换使用 continuity.py run。\n" + context(folder)
            )
            write_json(folder / "session.json", meta)
            return {"hookSpecificOutput": {"hookEventName": "SessionStart",
                                           "additionalContext": instructions}}
        if event == "UserPromptSubmit":
            meta.update(turns=meta["turns"] + 1, before=fingerprints(folder),
                        blocked_once=False, checkpoint_ok=False)
            write_json(folder / "session.json", meta)
            message = f"本轮结束前更新 {folder.as_posix()} 中的三份交接文件。"
            if meta["turns"] >= 60:
                message += " 当前用户轮数已达 60；完成交接后请新建会话。不要靠压缩上下文当作换会话。"
            return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit",
                                           "additionalContext": message}}
        if event == "Stop":
            before = meta.get("before", {})
            current = fingerprints(folder)
            missing = [name for name in DOCS if not current[name]
                       or current[name] == before.get(name)
                       or (folder / name).stat().st_size < 20]
            if missing and not data.get("stop_hook_active") and not meta.get("blocked_once"):
                meta["blocked_once"] = True
                write_json(folder / "session.json", meta)
                return {"decision": "block", "reason":
                        f"请先更新交接目录 {folder.as_posix()} 中的 {', '.join(missing)}，"
                        "记录本轮任务、已完成项、验证结果、未完成项与下一步，然后再结束。"}
            meta["checkpoint_ok"] = not missing
            atomic(folder / "LAST_RESPONSE.md", data.get("last_assistant_message", ""))
            append_event(folder, {"event": event, "checkpoint_ok": not missing, "missing": missing})
            if not missing:
                # One pointer per project. Independent parallel tasks must use separate worktrees.
                write_json(desktop / "latest.json", {"session_id": session, "at": now()})
            write_json(folder / "session.json", meta)
        elif event == "SessionEnd":
            append_event(folder, {"event": event, "reason": data.get("reason"),
                                  "checkpoint_ok": meta.get("checkpoint_ok", False)})
    return {}


def validate_checkpoint(value):
    if not isinstance(value, dict) or value.get("status") not in STATUSES:
        raise ValueError("缺少合法的 checkpoint.status")
    for key in ("summary", "plan", "progress", "handoff"):
        if not isinstance(value.get(key), str) or not value[key].strip():
            raise ValueError(f"交接字段缺失或为空：{key}")
        normalized = re.sub(r"[\s#.*_`。！!：:]", "", value[key]).lower()
        if normalized in {"占位", "占位符", "待填", "待填写", "todo", "tbd", "placeholder", "na"}:
            raise ValueError(f"交接字段是占位内容，不能算有效进展：{key}")
    return value


def save_checkpoint(folder, state, checkpoint, session, verified=True):
    """Commit a complete snapshot first; state.json is the authoritative pointer."""
    validate_checkpoint(checkpoint)
    index = state.get("checkpoints", 0) + 1
    snapshot = folder / "checkpoints" / f"{index:06d}-{uuid.uuid4().hex[:8]}"
    snapshot.mkdir(parents=True, exist_ok=False)
    header = f"<!-- session={session}; at={now()}; structured={verified} -->\n\n"
    for name, key in zip(DOCS, ("plan", "progress", "handoff")):
        atomic(snapshot / name, header + checkpoint[key] + "\n")
    write_json(snapshot / "checkpoint.json", checkpoint)
    updated = {**state, "status": checkpoint["status"], "session_id": session,
               "summary": checkpoint["summary"], "checkpoints": index,
               "current_snapshot": str(snapshot.relative_to(folder)), "updated_at": now(),
               "checkpoint_verified": verified}
    write_json(folder / "state.json", updated)
    restore_documents(folder, updated)
    append_event(folder, {"event": "checkpoint", "session_id": session,
                          "status": checkpoint["status"], "verified": verified})
    return updated


def restore_documents(folder, state):
    if state.get("current_snapshot"):
        snapshot = (folder / state["current_snapshot"]).resolve()
        if not snapshot.is_relative_to((folder / "checkpoints").resolve()):
            raise ValueError("无效的交接快照路径")
        for name in DOCS:
            atomic(folder / name, (snapshot / name).read_text(encoding="utf-8"))


def initialize_task(folder, task):
    state = read_json(folder / "state.json")
    if state:
        if state["goal"] != task["goal"] or state["cwd"] != task["cwd"]:
            raise ValueError(f"{task['id']} 的目标或目录已改变；请使用新的任务 ID，避免串任务")
        restore_documents(folder, state)
        if state["status"] == "running":
            # A prior controller exited without committing a result. Never assume success.
            state.update(status="error", summary="上次控制进程中断；请检查实际改动后用 --retry-failed 续接")
            atomic(folder / "RECOVERY.md", "# 上次控制进程中断\n\n先检查 sessions 下的日志与实际源码；未保存的结果不能算完成。\n")
            write_json(folder / "state.json", state)
        return state
    state = {"task_id": task["id"], "goal": task["goal"], "cwd": task["cwd"],
             "status": "pending", "attempts": 0, "checkpoints": 0, "created_at": now()}
    folder.mkdir(parents=True, exist_ok=True)
    atomic(folder / "PLAN.md", f"# 任务计划\n\n目标：{task['goal']}\n\n- [ ] 读取现状并拆分可验证步骤\n")
    atomic(folder / "PROGRESS.md", "# 任务进展\n\n尚未开始；没有已验证的完成项。\n")
    atomic(folder / "HANDOFF.md", "# 交接\n\n先核对当前源码与既有项目文档，再执行最小可验证步骤。\n")
    write_json(folder / "state.json", state)
    return state


def load_tasks(root, args):
    if args.config:
        config = read_json(Path(args.config).resolve())
        if not isinstance(config, dict) or not isinstance(config.get("tasks"), list):
            raise ValueError("配置必须是包含 tasks 数组的 JSON 对象")
        tasks = config["tasks"]
    elif args.goal:
        tasks = [{"id": args.task, "goal": args.goal}]
    else:
        tasks = []
        for path in sorted((runtime(root) / "tasks").glob("*/state.json")):
            s = read_json(path)
            # Full launch options are kept separately for reliable restart.
            tasks.append(read_json(path.parent / "task.json",
                                   {"id": s["task_id"], "goal": s["goal"], "cwd": s["cwd"]}))
        if args.task != "main":
            tasks = [t for t in tasks if t["id"] == args.task]
    if not tasks:
        raise ValueError("请通过 --goal 指定任务，或通过 --config 指定任务文件")
    seen = set()
    for task in tasks:
        safe_id(task.get("id"))
        if task["id"] in seen:
            raise ValueError("任务 ID 重复")
        seen.add(task["id"])
        if not isinstance(task.get("goal"), str) or not task["goal"].strip():
            raise ValueError(f"{task['id']} 缺少目标")
        target = task.get("cwd", ".")
        task["cwd"] = str((root / target).resolve())
        task.setdefault("depends_on", [])
        task.setdefault("read_only", False)
        task.setdefault("allowed_tools", list(DEFAULT_TOOLS))
        if not isinstance(task["read_only"], bool):
            raise ValueError("read_only 必须是布尔值")
        if not isinstance(task["depends_on"], list) or not all(isinstance(x, str) for x in task["depends_on"]):
            raise ValueError("depends_on 必须是任务 ID 数组")
        if not isinstance(task["allowed_tools"], list) or not all(isinstance(x, str) for x in task["allowed_tools"]):
            raise ValueError("allowed_tools 必须是字符串数组")
    visited, visiting = set(), set()
    by_id = {t["id"]: t for t in tasks}
    def visit(task_id):
        if task_id in visiting:
            raise ValueError("任务依赖包含循环")
        if task_id in visited:
            return
        if task_id not in by_id:
            raise ValueError(f"依赖任务不存在：{task_id}")
        visiting.add(task_id)
        for dep in by_id[task_id]["depends_on"]:
            visit(dep)
        visiting.remove(task_id)
        visited.add(task_id)
    for task_id in by_id:
        visit(task_id)
    return tasks


def check_directories(tasks, workers):
    for task in tasks:
        if not Path(task["cwd"]).is_dir():
            raise ValueError(f"任务目录不存在：{task['cwd']}。需要 worktree 时先运行 worktrees 命令")
    if workers <= 1:
        return
    for index, a in enumerate(tasks):
        for b in tasks[index + 1:]:
            pa, pb = Path(a["cwd"]).resolve(), Path(b["cwd"]).resolve()
            overlap = pa.is_relative_to(pb) or pb.is_relative_to(pa)
            if overlap:
                raise ValueError(f"并发目录重叠：{a['id']} 与 {b['id']}；请使用独立 worktree")


def make_prompt(task, folder, state, root, max_turns=30):
    if task.get("prompt_template"):
        return (task["prompt_template"] + f"\n\n本次最多 {max_turns} 个 agent 轮次。"
                "完成一个可验收步骤后立即输出结构化计划、进展、交接。\n"
                "重要：不要把 StructuredOutput 和 Read/Glob/Grep/Edit/Write/Bash 放在同一轮并行调用"
                "（StructuredOutput 会立刻结束会话）；必须先完成读取、修改与验证，在最后一轮单独调用 StructuredOutput，"
                "且不得填入“占位”“待填”“TODO”等空内容。\n"
                + context(folder) + "\n" + read_text(folder / "RECOVERY.md", 12000))
    seeds = "\n\n".join(f"## 项目参考 {name}\n{read_text(root / name, 10000)}"
                          for name in task.get("context_files", []))
    recovery = read_text(folder / "RECOVERY.md", 10000)
    dependencies = "\n\n".join(
        f"## 已完成的依赖任务 {dep}\n{context(runtime(root) / 'tasks' / dep)}"
        for dep in task.get("depends_on", []))
    return f"""你在一个跨会话开发流程中。只执行本任务的一个小而可验收的步骤，然后交接。
任务 ID：{task['id']}
完整目标：{task['goal']}
本次工作目录：{task['cwd']}
这是全新会话，不应依赖上个会话的聊天记忆。以下文档是接续依据，先核对真实源码。
交接资料目录：{folder.as_posix()}
{context(folder)}
{seeds}
{recovery}
{dependencies}

执行要求：
1. 一次只推进一个明确子任务；预留轮数写交接，不要试图单会话做完整个项目。
2. 本次最多 {max_turns} 个 agent 轮次，请尽早完成一个小步骤。每完成子任务即返回结构化交接。
3. 尊重工作目录内 CLAUDE.md/AGENTS.md；保留用户改动，不提交、不推送、不发布、不合并其他分支。
4. {'本任务只读；仅分析和报告，不修改项目文件。' if task['read_only'] else '只修改本任务工作目录内与目标相关的文件；不要触及其他任务目录。'}
5. 不要另开 agent 或后台长任务；并发由外部调度器管理。不能获取权限时返回 blocked 并写明需要的具体命令。
6. 不得伪称测试已运行。写清文件路径、实际验证命令及结果、剩余风险和下一步。
7. 最后严格按指定 JSON Schema 返回：status/summary/plan/progress/handoff。
   plan 是更新后的完整任务计划（勾选完成项）；progress 是本步的事实与验证；
   handoff 须含未完成事项、关键决策、阻塞和下次可直接执行的步骤。
8. 全部目标已完成且有证据才返回 done；尚有可执行工作返回 continue；需要人工信息/权限时返回 blocked。
   三份交接正文都用中文 Markdown，不能省略。调度器会将它们原子保存，无需你直接编辑状态目录。
9. 绝对不要把 StructuredOutput 与其他工具（Read/Glob/Grep/Edit/Write/Bash）放在同一轮并行调用；必须先完成实际操作与验证，在最后一轮单独调用 StructuredOutput，且不得填入“占位”“待填”“TODO”等占位内容。
"""


def parse_stream(path):
    result, last_text = None, ""
    with path.open(encoding="utf-8", errors="replace") as file:
        for line in file:
            try:
                record = json.loads(line)
            except (ValueError, TypeError):
                continue
            if not isinstance(record, dict):
                continue
            if record.get("type") == "result":
                result = record
            if record.get("type") == "assistant":
                content = record.get("message", {}).get("content", [])
                last_text = "\n".join(x.get("text", "") for x in content if isinstance(x, dict)
                                      and x.get("type") == "text") or last_text
    return result, last_text


def terminate_child(process):
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        import signal
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        if os.name != "nt":
            os.killpg(process.pid, signal.SIGKILL)
        process.kill()
        process.wait()


class ChildJob:
    """Windows kills a managed process tree when the controller exits unexpectedly."""
    def __init__(self):
        self.handle = None
        if os.name != "nt":
            return
        import ctypes
        from ctypes import wintypes
        class Basic(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                        ("flags", wintypes.DWORD), ("min_working", ctypes.c_size_t),
                        ("max_working", ctypes.c_size_t), ("active_processes", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                        ("scheduling", wintypes.DWORD)]
        class IO(ctypes.Structure):
            _fields_ = [(name, ctypes.c_uint64) for name in
                        ("reads", "writes", "other", "read_bytes", "write_bytes", "other_bytes")]
        class Extended(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", IO), ("process_memory", ctypes.c_size_t),
                        ("job_memory", ctypes.c_size_t), ("peak_process", ctypes.c_size_t),
                        ("peak_job", ctypes.c_size_t)]
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int,
                                                       ctypes.c_void_p, wintypes.DWORD)
        self.kernel.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
        self.kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())
        info = Extended()
        info.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())

    def assign(self, process):
        if self.handle and not self.kernel.AssignProcessToJobObject(self.handle, int(process._handle)):
            import ctypes
            # Do not continue an untracked worker if job assignment failed.
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


def run_slice(task, folder, state, root, args, cancel, throttle):
    session = str(uuid.uuid4())
    attempt = state.get("attempts", 0) + 1
    run_dir = folder / "sessions" / f"{attempt:04d}-{session}"
    run_dir.mkdir(parents=True)
    prompt = make_prompt(task, folder, state, root, args.max_turns)
    atomic(run_dir / "prompt.md", prompt)
    state = {**state, "status": "running", "session_id": session, "attempts": attempt,
             "updated_at": now()}
    write_json(folder / "state.json", state)
    env = dict(os.environ, CLAUDE_CONTINUITY_MANAGED="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    env.update(task.get("env", {}))
    command = [args.claude, "-p", "--session-id", session, "--output-format", "stream-json",
               "--verbose", "--max-turns", str(args.max_turns), "--permission-mode", "dontAsk",
               "--json-schema", json.dumps(task.get("output_schema", SCHEMA), separators=(",", ":")),
               "--settings", json.dumps(hook_settings(), separators=(",", ":"))]
    if task.get("read_only"):
        command += ["--tools", "Read,Glob,Grep", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
    else:
        # Disable nested agents and non-workspace tools; concurrency and handoff belong to this runner.
        command += ["--disallowedTools", "Agent,Task,Skill,WebSearch,WebFetch,AskUserQuestion,EnterPlanMode,ExitPlanMode"]
        if task.get("strict_mcp"):
            command += ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
    if task["allowed_tools"]:
        command += ["--allowedTools", ",".join(task["allowed_tools"])]
    if args.model:
        command += ["--model", args.model]
    if getattr(args, "effort", None):
        command += ["--effort", args.effort]
    print(f"[{task['id']}] 新会话 {session}（第 {attempt} 步）", flush=True)
    process, job = None, None
    problem = None
    try:
        job = ChildJob()
        with (run_dir / "stream.jsonl").open("w", encoding="utf-8") as out, \
             (run_dir / "stderr.log").open("w", encoding="utf-8") as err:
            process = subprocess.Popen(command, cwd=task["cwd"], env=env, stdin=subprocess.PIPE,
                                       stdout=out, stderr=err, text=True, encoding="utf-8",
                                       start_new_session=os.name != "nt")
            job.assign(process)
            process.stdin.write(prompt)
            process.stdin.close()
            started = time.monotonic()
            while process.poll() is None:
                if cancel.is_set():
                    problem = "用户中断；已终止本调度器启动的子进程"
                    break
                if time.monotonic() - started > args.timeout:
                    problem = f"单步超时（{args.timeout} 秒）；保存现场并停止本任务"
                    break
                time.sleep(0.2)
            if problem:
                terminate_child(process)
    except (OSError, ValueError) as exc:
        problem = f"Claude 启动/输入失败：{exc}"
    finally:
        if process is not None and process.poll() is None:
            terminate_child(process)
        if job is not None:
            job.close()
    result, last_text = parse_stream(run_dir / "stream.jsonl") if (run_dir / "stream.jsonl").exists() else (None, "")
    if result and result.get("session_id") and result["session_id"] != session:
        problem = "Claude 返回了不同的 session_id，不能确认是全新会话"
    if not problem and result and not result.get("is_error") and process.returncode == 0:
        try:
            cp = validate_checkpoint(result.get("structured_output"))
            non_blocking = {"Skill", "WebSearch", "WebFetch", "TodoWrite", "AskUserQuestion"}
            blocking_denials = [
                d for d in (result.get("permission_denials") or [])
                if not isinstance(d, dict) or d.get("tool_name") not in non_blocking
            ]
            if blocking_denials:
                cp = {**cp, "status": "blocked", "summary": "存在未获许可的工具调用；请检查权限后续接",
                      "handoff": cp["handoff"] + "\n\n本次有工具权限被拒绝，请检查会话日志中的 permission_denials。"}
            state = save_checkpoint(folder, {**state, "unverified_streak": 0,
                                             "error_kind": "permission" if blocking_denials else None}, cp, session)
            (folder / "RECOVERY.md").unlink(missing_ok=True)
            print(f"[{task['id']}] {state['status']}: {state['summary']}", flush=True)
            return state
        except (ValueError, TypeError) as exc:
            problem = str(exc)
    subtype = result.get("subtype", "") if result else ""
    failure = problem or (json.dumps(result, ensure_ascii=False) if result else "未收到最终结果")
    # Save raw evidence without claiming it is a verified semantic handoff.
    recovery = (f"# 中断现场（未验收，不代表任务完成）\n\n会话：{session}\n日志：{run_dir}\n\n"
                f"原因：{failure}\n\n最后一条模型文本：\n{last_text[-14000:]}\n\n"
                "下一会话先检查工作目录中的实际改动和测试状态，避免重复执行有副作用的操作。\n")
    atomic(folder / "RECOVERY.md", recovery)
    atomic(run_dir / "RECOVERY.md", recovery)
    diagnostic = (failure + "\n" + json.dumps(result, ensure_ascii=False) + "\n"
                  + read_text(run_dir / "stderr.log", 6000)).lower()
    if re.search(r"(?:rate_limit|rate limit|限流|too many requests|(?<![0-9a-f-])429(?![0-9a-f-]))", diagnostic):
        throttle.set()
    if throttle.is_set():
        error_kind = "rate_limit"
    elif re.search(r"(?:authentication_failed|unauthorized|invalid api key|(?<![0-9a-f-])(?:401|403)(?![0-9a-f-]))", diagnostic):
        error_kind = "auth"
    elif re.search(r"(?:overloaded|server_error|connection|timed out|(?<![0-9a-f-])(?:502|503|504)(?![0-9a-f-]))", diagnostic):
        error_kind = "transient"
    elif subtype == "error_max_turns":
        error_kind = "max_turns"
    elif problem and "超时" in problem:
        error_kind = "timeout"
    else:
        error_kind = "invalid_result"
    streak = state.get("unverified_streak", 0) + 1
    # A turn cap is expected: start a fresh session with the verified checkpoint + raw evidence.
    recoverable = not problem and subtype == "error_max_turns" and streak < 3
    state.update(status="continue" if recoverable else "error", summary=str(failure)[:1000],
                 unverified_streak=streak, error_kind=error_kind, updated_at=now())
    write_json(folder / "state.json", state)
    append_event(folder, {"event": "interrupted", "session_id": session,
                          "status": state["status"], "subtype": subtype})
    print(f"[{task['id']}] {state['status']}；现场已保存：{folder / 'RECOVERY.md'}", flush=True)
    return state


def run(root, args):
    if not 1 <= args.workers <= 8 or not 1 <= args.max_turns <= 60:
        raise ValueError("workers 必须为 1–8；max-turns 必须为 1–60（预留交接余量）")
    if args.max_sessions < 1 or args.timeout < 1:
        raise ValueError("max-sessions 和 timeout 必须为正数")
    tasks = load_tasks(root, args)
    check_directories(tasks, args.workers)
    if args.dry_run:
        for task in tasks:
            print(json.dumps({"id": task["id"], "cwd": task["cwd"], "goal": task["goal"],
                              "depends_on": task["depends_on"], "read_only": task["read_only"]}, ensure_ascii=False))
        print(f"仅预览：并发 {args.workers}；每次使用新 UUID；每会话最多 {args.max_turns} agent 轮次。未调用模型。")
        return 0
    if shutil.which(args.claude) is None and not Path(args.claude).is_file():
        raise ValueError(f"找不到 Claude Code：{args.claude}")
    base = runtime(root)
    with lock(base / "runner.lock"):
        stop_file = base / "STOP"
        if stop_file.exists():
            if not args.resume:
                raise ValueError("检测到停止标记；确认继续时加 --resume")
            stop_file.unlink()
        states, launched = {}, {t["id"]: 0 for t in tasks}
        for task in tasks:
            folder = base / "tasks" / task["id"]
            states[task["id"]] = initialize_task(folder, task)
            write_json(folder / "task.json", task)
            if args.retry_failed and states[task["id"]]["status"] in ("error", "blocked"):
                states[task["id"]].update(status="continue", unverified_streak=0)
                write_json(folder / "state.json", states[task["id"]])
        cancel, throttle = threading.Event(), threading.Event()
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
            active = {}
            try:
                while True:
                    stopping = stop_file.exists() or throttle.is_set()
                    active_ids = set(active.values())
                    for task in tasks:
                        tid = task["id"]
                        if stopping or len(active) >= args.workers:
                            break
                        if tid in active_ids or states[tid]["status"] not in ("pending", "continue"):
                            continue
                        if launched[tid] >= args.max_sessions:
                            continue
                        if not all(states[dep]["status"] == "done" for dep in task["depends_on"]):
                            continue
                        launched[tid] += 1
                        future = pool.submit(run_slice, task, base / "tasks" / tid,
                                             states[tid], root, args, cancel, throttle)
                        active[future] = tid
                    if not active:
                        break
                    done, _ = concurrent.futures.wait(active, timeout=0.5,
                                                      return_when=concurrent.futures.FIRST_COMPLETED)
                    for future in done:
                        tid = active.pop(future)
                        try:
                            states[tid] = future.result()
                        except Exception as exc:
                            folder = base / "tasks" / tid
                            states[tid] = read_json(folder / "state.json", states[tid])
                            states[tid].update(status="error", summary=str(exc), updated_at=now())
                            write_json(folder / "state.json", states[tid])
                            print(f"[{tid}] 调度错误：{exc}", file=sys.stderr)
            except KeyboardInterrupt:
                cancel.set()
                atomic(stop_file, "用户中断\n")
                print("正在终止本调度器启动的会话并保存现场……", flush=True)
                for future, tid in active.items():
                    try:
                        states[tid] = future.result()
                    except Exception as exc:
                        print(f"[{tid}] {exc}", file=sys.stderr)
        status(root)
        return 0 if all(s["status"] == "done" for s in states.values()) else 2


def status(root):
    paths = sorted((runtime(root) / "tasks").glob("*/state.json"))
    if not paths:
        print("还没有后台任务状态。")
    for path in paths:
        state = read_json(path)
        print(f"{state['task_id']}: {state['status']} | 会话数 {state.get('attempts', 0)} | "
              f"交接数 {state.get('checkpoints', 0)} | {path.parent}")


def worktrees(root, args):
    tasks = load_tasks(root, args)
    def git(*values):
        return subprocess.run(["git", "-C", str(root), *values], check=True,
                              text=True, encoding="utf-8", capture_output=True).stdout.strip()
    try:
        git("rev-parse", "--verify", "HEAD")
    except subprocess.CalledProcessError as exc:
        raise ValueError("仓库还没有首次提交。请先由你确认源码基线并提交，再创建 worktree；脚本不会代为提交") from exc
    if git("status", "--porcelain"):
        raise ValueError("根目录有未提交或未跟踪源码。请先保存为确认过的基线提交，避免 worktree 漏掉现有工作")
    # Validate every target before performing any mutation.
    for task in tasks:
        destination = Path(task["cwd"])
        if not destination.is_relative_to((runtime(root) / "worktrees").resolve()):
            raise ValueError("worktrees 命令只创建 .local/claude-continuity/worktrees/<id> 下的目录")
        if destination.exists():
            raise ValueError(f"worktree 目录已存在：{destination}；不会覆盖")
    for task in tasks:
        Path(task["cwd"]).parent.mkdir(parents=True, exist_ok=True)
        git("worktree", "add", "-b", f"continuity/{task['id']}", task["cwd"], "HEAD")
        print(f"已建立独立工作目录：{task['cwd']}；分支 continuity/{task['id']}")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Claude Code 任务交接与新会话续接")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="项目根目录（放在子命令之前）")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("install", help="合并安装本项目的交接钩子，保留其他设置并备份")
    sub.add_parser("hook", help=argparse.SUPPRESS)
    sub.add_parser("status", help="查看后台任务状态")
    sub.add_parser("stop", help="不再调度新会话；当前会话完成交接后停止")
    for command in ("run", "worktrees"):
        p = sub.add_parser(command)
        p.add_argument("--config", help="JSON 任务配置")
        p.add_argument("--goal", help="单任务的完整目标")
        p.add_argument("--task", default="main", help="任务 ID；重新运行相同 ID 即从磁盘续接")
        if command == "run":
            p.add_argument("--claude", default="claude", help="Claude Code 可执行文件；也可填 claude-magpie")
            p.add_argument("--model", help="覆盖模型；不指定则沿用现有 Magpie/Claude 配置")
            p.add_argument("--effort", choices=("low", "medium", "high", "xhigh", "max"), default=None,
                           help="推理强度档位（low/medium/high/xhigh/max）")
            p.add_argument("--workers", type=int, default=1)
            p.add_argument("--max-turns", type=int, default=30, help="单个全新会话的 agent 轮次上限")
            p.add_argument("--max-sessions", type=int, default=12, help="本次运行每个任务最多启动多少会话")
            p.add_argument("--timeout", type=int, default=1800, help="单会话超时秒数")
            p.add_argument("--dry-run", action="store_true", help="预览，不调用模型、不创建状态")
            p.add_argument("--retry-failed", action="store_true", help="显式重试 blocked/error 任务")
            p.add_argument("--resume", action="store_true", help="清除先前 stop/Ctrl+C 的停止标记并继续")
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.command == "install":
            install(root)
        elif args.command == "hook":
            data = json.load(sys.stdin)
            # Hook cwd reflects the actual Desktop/CLI project, including worktrees.
            output = handle_hook(data, Path(data.get("cwd", root)).resolve())
            if output:
                print(json.dumps(output, ensure_ascii=False))
        elif args.command == "status":
            status(root)
        elif args.command == "stop":
            atomic(runtime(root) / "STOP", "用户请求在当前步骤交接后停止\n")
            print("停止标记已写入；正在进行的步骤结束后不再启动新会话。")
        elif args.command == "worktrees":
            worktrees(root, args)
        elif args.command == "run":
            return run(root, args)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    # Git Bash/Desktop may use a legacy code page on Windows.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
    raise SystemExit(main())
