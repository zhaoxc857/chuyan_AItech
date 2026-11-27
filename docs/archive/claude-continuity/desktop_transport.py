"""Create real Claude Desktop Code chats via Windows accessibility, not hidden CLI calls."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

import continuity as core

UI_LOCK = threading.Lock()
TOKEN = re.compile(r"\[DESKTOP_AUTO:([0-9a-f-]{36})\]")


def control(root):
    return core.runtime(root) / "desktop-control"


def compile_bridge(root):
    source = Path(__file__).with_name("DesktopBridge.cs")
    directory = control(root) / "bridge"
    directory.mkdir(parents=True, exist_ok=True)
    executable = directory / "DesktopBridge.exe"
    from hashlib import sha256
    stamp = sha256(source.read_bytes()).hexdigest()
    if executable.exists() and core.read_text(directory / "source.sha256") == stamp:
        return executable
    windir = Path(os.environ.get("WINDIR", r"C:\Windows"))
    frameworks = [windir / "Microsoft.NET" / name / "v4.0.30319" for name in ("Framework64", "Framework")]
    framework = next((p for p in frameworks if (p / "csc.exe").is_file()), None)
    if framework is None:
        raise RuntimeError("缺少 Windows .NET Framework C# 编译器，无法构建 Desktop 辅助功能桥")
    references = [framework / "WPF" / name for name in
                  ("UIAutomationClient.dll", "UIAutomationTypes.dll", "WindowsBase.dll")]
    command = [str(framework / "csc.exe"), "/nologo", "/target:exe", "/out:" + str(executable),
               "/r:System.Web.Extensions.dll", *["/r:" + str(p) for p in references], str(source)]
    result = subprocess.run(command, capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode:
        raise RuntimeError("Desktop 桥编译失败：" + result.stdout.decode("utf-8", errors="replace")[-3000:])
    core.atomic(directory / "source.sha256", stamp)
    return executable


class DesktopUI:
    def __init__(self, root):
        self.root = root
        self.executable = compile_bridge(root)
        self.hwnd = None

    def call(self, action, **fields):
        request = {"action": action, **fields}
        if self.hwnd and "hwnd" not in request:
            request["hwnd"] = self.hwnd
        result = subprocess.run([str(self.executable)], input=json.dumps(request, ensure_ascii=False).encode("utf-8"),
                                capture_output=True, timeout=35,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            value = json.loads(result.stdout.decode("utf-8-sig"))
        except ValueError as exc:
            raise RuntimeError("Desktop 辅助功能接口没有返回有效结果") from exc
        if not value.get("ok"):
            raise RuntimeError(value.get("error", "Desktop UI 操作失败"))
        return value.get("value")

    def snapshot(self):
        value = self.call("snapshot")
        self.hwnd = value["hwnd"]
        return value["nodes"]

    def invoke(self, node, hwnd=None):
        return self.call("invoke", runtime_id=node["runtime_id"], **({"hwnd": hwnd} if hwnd else {}))

    def set_value(self, node, text, hwnd=None):
        return self.call("set_value", runtime_id=node["runtime_id"], value=text,
                         **({"hwnd": hwnd} if hwnd else {}))

    @staticmethod
    def unique(nodes, predicate, label):
        choices = [n for n in nodes if n.get("enabled", True) and predicate(n)]
        if len(choices) != 1:
            raise RuntimeError(f"找不到唯一的 {label} 控件（匹配 {len(choices)} 个）；未盲点坐标")
        return choices[0]

    def prompt(self, nodes):
        return self.unique(nodes, lambda n: n["type"] == "Edit" and n["name"] == "Prompt", "Code 输入框")

    @staticmethod
    def folder(nodes):
        return [n for n in nodes if n["type"] == "Button" and n["name"].startswith(("Folder:", "文件夹:"))]

    def choose_folder(self, target):
        nodes = self.snapshot()
        folder = self.unique(self.folder(nodes), lambda n: True, "新会话文件夹")
        selected = folder["name"].split(":", 1)[1].strip()
        if os.path.normcase(os.path.abspath(selected)) == os.path.normcase(str(target.resolve())):
            return
        self.invoke(folder)
        for _ in range(3):
            dialogs = self.call("dialogs")
            candidates = [d for d in dialogs if any(n["type"] == "Edit" for n in d["nodes"])]
            if len(candidates) == 1:
                dialog = candidates[0]
                edits = [n for n in dialog["nodes"] if n["type"] == "Edit" and n.get("enabled", True)]
                expected = [n for n in edits if n.get("automation_id") == "1148"]
                if not expected:
                    expected = [n for n in edits if any(k in n["name"].lower() for k in
                                ("folder", "file name", "文件夹", "文件名", "地址", "address"))]
                edit = self.unique(expected, lambda n: True, "文件夹路径输入框")
                self.set_value(edit, str(target), hwnd=dialog["hwnd"])
                refreshed = self.call("snapshot", hwnd=dialog["hwnd"])["nodes"]
                names = ("Select Folder", "选择文件夹", "选择文件夹(S)", "Open", "打开", "选择")
                confirm = [n for n in refreshed if n["type"] == "Button" and n.get("enabled", True)
                           and (n.get("automation_id") == "1" or n["name"] in names)]
                self.invoke(self.unique(confirm, lambda n: True, "确认文件夹按钮"), hwnd=dialog["hwnd"])
                break
            nodes = self.snapshot()
            recent = [n for n in nodes if n["type"] in ("Button", "MenuItem") and
                      str(target).lower() in n["name"].lower()]
            if len(recent) == 1:
                self.invoke(recent[0])
                break
            browse = [n for n in nodes if n["type"] in ("Button", "MenuItem") and any(
                k in n["name"].lower() for k in ("choose a folder", "choose folder", "select folder", "browse",
                                                "other folder", "different folder", "select directory",
                                                "选择文件夹", "选择目录", "其他文件夹", "打开文件夹", "浏览"))]
            self.invoke(self.unique(browse, lambda n: True, "浏览文件夹入口"))
        folder = self.unique(self.folder(self.snapshot()), lambda n: True, "选中的文件夹")
        selected = folder["name"].split(":", 1)[1].strip()
        if os.path.normcase(os.path.abspath(selected)) != os.path.normcase(str(target.resolve())):
            raise RuntimeError(f"工作目录未成功切换；没有发送任务。当前：{selected}")

    def create_chat(self, cwd, text):
        nodes = self.snapshot()
        # Refuse normal Chat/Cowork; only the observed Code UI has this route and Prompt field.
        code_url = any(n["type"] == "Document" and "app://localhost/epitaxy" in n.get("value", "") for n in nodes)
        code_controls = (any(n["type"] == "Button" and n["name"] == "Code" for n in nodes)
                         and any(n["type"] == "Button" and n["name"] in ("Terminal", "终端") for n in nodes))
        if not code_url and not code_controls:
            raise RuntimeError("当前不是 Claude Desktop 的 Code 页面，请先打开 Code 标签")
        blank = self.folder(nodes) and not any(n["name"] == "Chat messages" for n in nodes)
        if not blank:
            new = self.unique(nodes, lambda n: n["type"] == "Button" and n["name"] in ("New", "新建"), "New")
            self.invoke(new)
            nodes = self.snapshot()
        prompt = self.prompt(nodes)
        if prompt.get("value", "").strip():
            raise RuntimeError("新会话输入框里有用户草稿，未覆盖；请保留草稿后重新启动")
        if any(n["name"] == "Chat messages" for n in nodes) or not self.folder(nodes):
            raise RuntimeError("未验证为新会话页面；没有向旧会话发送消息")
        self.choose_folder(cwd)
        nodes = self.snapshot()
        self.set_value(self.prompt(nodes), text)
        nodes = self.snapshot()
        if self.prompt(nodes).get("value", "") != text:
            raise RuntimeError("Desktop 输入框内容校验失败；未发送")
        send = self.unique(nodes, lambda n: n["type"] == "Button" and n["name"] in ("Send", "发送"), "Send")
        self.invoke(send)
        # Invoke success isn't proof of chat creation: require the Code page to show our user message.
        for _ in range(10):
            nodes = self.snapshot()
            marker = TOKEN.search(text).group(0)
            acknowledged = core.read_json(control(self.root) / "jobs" / (TOKEN.search(text).group(1) + ".json"), {})
            visible_text = (any(n.get("name") == "Chat messages" for n in nodes)
                            and any(marker in n.get("name", "") for n in nodes))
            # Claude renders underscores as Markdown emphasis in heading labels; match raw message text
            # or the actual session hook, rather than requiring the heading's transformed label.
            if visible_text or acknowledged.get("acknowledged_at"):
                urls = [n["value"] for n in nodes if n["type"] == "Document"
                        and "app://localhost/epitaxy/" in n.get("value", "")]
                return {"window": self.hwnd, "url": urls[-1] if urls else "", "verified_message": True,
                        "verification": "Desktop hook" if acknowledged.get("acknowledged_at") else "visible message"}
            time.sleep(0.3)
        raise RuntimeError("发送后没有观察到新会话中的任务标记，结果未知；未重复发送")


def validate_result(cp, role, workers=2):
    core.validate_checkpoint(cp)
    if role == "PLANNER":
        import autopilot
        autopilot.validate_tasks(cp.get("tasks"), workers)
        if not cp["tasks"] and cp.get("engineering_complete") is not True and not cp.get("manual_blockers"):
            raise ValueError("空任务没有完成证据或具体阻塞原因，不能当作有效规划")
    if role == "REVIEWER" and (not isinstance(cp.get("approved"), bool) or not isinstance(cp.get("checks"), list)):
        raise ValueError("审查结果缺少 approved/checks")
    return cp


def managed_hook(data, root):
    """File handshake binds a real Desktop session to one controller-owned job token."""
    event = data.get("hook_event_name")
    session = data.get("session_id", "")
    if not session or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", session):
        return None
    jobs = control(root) / "jobs"
    match = TOKEN.search(data.get("prompt", "")) if event == "UserPromptSubmit" else None
    mapping = jobs / ("session-" + session + ".json")
    if match:
        token = match.group(1)
        job_path = jobs / (token + ".json")
        job = core.read_json(job_path)
        if not job or Path(job["cwd"]).resolve() != Path(data.get("cwd", "")).resolve():
            return None
        core.write_json(mapping, {"token": token})
        job.update(session_id=session, transcript_path=data.get("transcript_path"), status="running",
                   acknowledged_at=core.now())
        core.write_json(job_path, job)
        return {"hookSpecificOutput": {"hookEventName": event, "additionalContext":
                f"这是受托管的真实 Desktop 会话。本会话交接仅保存到 {job['folder']} 和 {job['result_path']}；"
                "业务任务仍按提示词限定的独立工作目录和授权范围执行。"
                "不要返回占位内容，不要更新其他会话的默认交接目录。完成一步后写 result.json 并结束，外部控制器会创建新会话。"}}
    link = core.read_json(mapping)
    if not link:
        return None
    job_path = jobs / (link["token"] + ".json")
    job = core.read_json(job_path)
    if not job:
        return None
    if event == "PostToolUse":
        # Remind after state-changing tools without racing shared counters from parallel tool hooks.
        if data.get("tool_name") not in ("Read", "Glob", "Grep"):
            return {"hookSpecificOutput": {"hookEventName": event, "additionalContext":
                    "每完成一个小步骤就写计划、进展、交接和 result.json 并结束；不要把整个项目塞进本会话。"}}
        return {}
    if event == "Stop":
        try:
            result = Path(job["result_path"]).resolve()
            if not result.is_relative_to(Path(job["folder"]).resolve()):
                raise ValueError("结果文件路径越界")
            cp = validate_result(core.read_json(result), job["role"], job.get("workers", 2))
            for name, key in zip(core.DOCS, ("plan", "progress", "handoff")):
                core.atomic(Path(job["folder"]) / name, cp[key] + "\n")
            job.update(status="completed", completed_at=core.now(), stop_verified=True)
            core.write_json(job_path, job)
            return {}
        except (OSError, ValueError, TypeError, KeyError) as exc:
            if not data.get("stop_hook_active") and not job.get("blocked_once"):
                job["blocked_once"] = True
                core.write_json(job_path, job)
                return {"decision": "block", "reason": f"交接尚未通过校验：{exc}。请修复 {job['result_path']}，不能用占位内容结束。"}
            job.update(status="error", error=str(exc), error_kind="invalid_result")
            core.write_json(job_path, job)
            return {}
    if event == "SessionEnd" and job.get("status") != "completed":
        job.update(status="error", error="Desktop 会话在完整交接前结束", error_kind="interrupted")
        core.write_json(job_path, job)
    return {}


def await_registered(root, folder, state, token, args, cancel, visible=None):
    """Resume a sent Desktop job without opening another chat or sending duplicate work."""
    import autopilot as auto
    job_path = control(root) / "jobs" / (token + ".json")
    job = core.read_json(job_path)
    if not job or Path(job["cwd"]).resolve() != Path(state["cwd"]).resolve():
        raise auto.Halt("Desktop 任务关联无效，未重新发送", "desktop_hook")
    run_dir = Path(job["folder"])
    if not run_dir.resolve().is_relative_to(folder.resolve()):
        raise auto.Halt("Desktop 任务记录路径越界", "desktop_hook")
    visible = visible or core.read_json(run_dir / "visible.json", {
        "verified_message": bool(job.get("acknowledged_at")), "verification": "Desktop hook"})
    start = time.monotonic()
    while not cancel.is_set() and time.monotonic() - start < args.timeout:
        job = core.read_json(job_path)
        if job.get("status") == "completed" and job.get("stop_verified"):
            cp = validate_result(core.read_json(Path(job["result_path"])), job["role"], args.workers)
            state = core.save_checkpoint(folder, state, cp, job.get("session_id", token))
            state.update(transport="desktop", desktop_job=token, visible=visible, error_kind=None)
            core.write_json(folder / "state.json", state)
            (folder / "RECOVERY.md").unlink(missing_ok=True)
            if job["role"] == "REVIEWER":
                core.write_json(folder / "reviewed-artifact.json", {
                    "checkpoints": state["checkpoints"], "manifest": auto.source_manifest(Path(state["cwd"]))})
            return cp
        if job.get("status") == "error":
            raise auto.Halt(job.get("error", "Desktop 会话失败"), job.get("error_kind", "invalid_result"))
        if not job.get("acknowledged_at") and time.monotonic() - start > 60:
            raise auto.Halt("Desktop 聊天已发送，但未收到项目钩子确认；检查 Code 是否加载了项目钩子", "desktop_hook")
        cancel.wait(0.5)
    raise auto.Halt("Desktop 会话未在超时前完成有效交接；保留真实聊天和现场，不创建重复任务", "desktop_timeout")


def execute_role(root, folder, cwd, role, prompt, output_schema, args, cancel, read_only=False):
    import autopilot as auto
    task = {"id": folder.name, "goal": f"无人值守 {role}：{folder.name}", "cwd": str(cwd)}
    state = core.initialize_task(folder, task)
    cp = auto.latest_checkpoint(folder)
    if cp and state.get("checkpoint_verified") and state["status"] in ("continue", "done", "blocked"):
        validate_result(cp, role, args.workers)
        artifact = core.read_json(folder / "reviewed-artifact.json", {})
        if role != "REVIEWER" or artifact.get("manifest") == auto.source_manifest(cwd):
            return cp
    prior_token = state.get("desktop_job", state.get("session_id", ""))
    prior_job = core.read_json(control(root) / "jobs" / (prior_token + ".json"), {}) if re.fullmatch(r"[0-9a-f-]{36}", prior_token) else {}
    if prior_job.get("acknowledged_at") and prior_job.get("status") in ("running", "completed"):
        state.update(status="running", transport="desktop", error_kind=None, summary="续接已发送的 Desktop 聊天")
        core.write_json(folder / "state.json", state)
        print(f"[{role}] 续接已发送的 Desktop 聊天，不重复创建：{prior_token}", flush=True)
        return await_registered(root, folder, state, prior_token, args, cancel)
    core.install(cwd)
    for attempt in range(args.retries + 1):
        if cancel.is_set() or (core.runtime(root) / "STOP").exists():
            raise auto.Halt("已请求停止，不再创建新 Desktop 聊天", "stopped")
        token = str(uuid.uuid4())
        run_dir = folder / "desktop-sessions" / token
        run_dir.mkdir(parents=True)
        result_path = run_dir / "result.json"
        job_path = control(root) / "jobs" / (token + ".json")
        job = {"token": token, "role": role, "cwd": str(cwd), "folder": str(run_dir),
               "result_path": str(result_path), "status": "registered", "workers": args.workers,
               "created_at": core.now()}
        core.write_json(job_path, job)
        text = (f"【自动推进·{role}】[DESKTOP_AUTO:{token}]\n" + auto.MASTER_PROMPT + "\n" + prompt +
                f"\n\n真实工作目录必须是：{cwd}\n本会话只做一个可验收小步骤，尽量在 20 次工具调用内交接。"
                "必须实际读取源码并完成工作，不得输出占位、示例或假报告。\n"
                "验证命令必须显式使用当前副本内的临时测试数据库；不要继承或操作原项目的真实数据库地址。\n"
                f"任务交接目录：{run_dir}\n" + core.context(folder) +
                f"\n结束前用 Write 工具将完整 JSON 写到：{result_path}\n"
                f"JSON 必须符合此 Schema：{json.dumps(output_schema, ensure_ascii=False)}\n"
                "同时将 plan/progress/handoff 正文分别写为该交接目录的 PLAN.md、PROGRESS.md、HANDOFF.md。"
                "结果 JSON 必须包含真实完整内容，写完后结束回复，让调度器新建下一会话。"
                + ("\n本会话只读分析，不得修改业务源码。" if read_only else ""))
        core.atomic(run_dir / "prompt.md", text)
        state.update(status="running", session_id=token, attempts=state.get("attempts", 0) + 1,
                     desktop_job=token, transport="desktop", updated_at=core.now())
        core.write_json(folder / "state.json", state)
        print(f"[{role}] 正在 Desktop 中创建可见聊天：{token}", flush=True)
        try:
            with UI_LOCK:
                ui = DesktopUI(root)
                visible = ui.create_chat(cwd, text)
                core.write_json(run_dir / "visible.json", visible)
            return await_registered(root, folder, state, token, args, cancel, visible)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            kind = getattr(exc, "kind", "desktop_ui")
            state.update(status="error", error_kind=kind, summary=str(exc), updated_at=core.now())
            core.write_json(folder / "state.json", state)
            core.atomic(folder / "RECOVERY.md", f"# Desktop 现场\n\n{exc}\n\n任务标记：{token}\n目录：{run_dir}\n")
            if kind.startswith("desktop") or kind in ("auth", "stopped") or attempt >= args.retries:
                raise auto.Halt(str(exc), kind)
            delay = min(args.retry_max, args.retry_base * 2 ** attempt)
            auto.wait_interruptible(delay, root, cancel)
    raise auto.Halt("Desktop 重试次数已耗尽")
