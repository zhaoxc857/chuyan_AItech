#!/usr/bin/env python3
"""Localhost real-time web monitoring & control workbench for CLI Claude autopilot."""
from __future__ import annotations

import argparse
import atexit
import datetime as dt
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlparse
import webbrowser

import autopilot as auto
import continuity as core
import lanes as lane_mod

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT_DEFAULT = SCRIPT_DIR.parents[1]
UI_PATH = SCRIPT_DIR / "dashboard_ui.html"
ROUND_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9._:/\[\]-]{1,128}$")


def probe_runner_lock(root: Path) -> bool:
    """Non-blocking check whether another controller currently holds runner.lock."""
    lock_path = core.runtime(root) / "runner.lock"
    if not lock_path.is_file():
        return False
    try:
        with lock_path.open("r+b") as file:
            file.seek(0, os.SEEK_END)
            if file.tell() == 0:
                return False
            file.seek(0)
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                    file.seek(0)
                    msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(file, fcntl.LOCK_UN)
                return False
            except OSError:
                return True
    except OSError:
        return False


def is_port_in_use(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.15):
            return True
    except OSError:
        return False


def user_config_path(root: Path) -> Path:
    return auto.base(root) / "config.json"


def read_user_config(root: Path) -> dict:
    cfg = core.read_json(user_config_path(root), {}) or {}
    return cfg if isinstance(cfg, dict) else {}


def write_user_config(root: Path, cfg: dict):
    core.write_json(user_config_path(root), cfg)


def get_environment_health(root: Path | None = None) -> dict:
    """Check Python, Claude CLI, Git, Magpie proxy and model picker without exposing secrets."""
    claude_path = shutil.which("claude")
    git_path = shutil.which("git")
    settings = core.read_json(Path.home() / ".claude" / "settings.json", {})
    base_url = ""
    default_env_model = ""
    model_options: list[dict] = []
    proxy_kind = "unconfigured"
    proxy_online = False
    if isinstance(settings, dict):
        env = settings.get("env") or {}
        if isinstance(env, dict):
            raw_url = env.get("ANTHROPIC_BASE_URL", "")
            if isinstance(raw_url, str):
                base_url = raw_url.strip()
            raw_model = env.get("ANTHROPIC_DEFAULT_SONNET_MODEL") or settings.get("model") or ""
            if isinstance(raw_model, str):
                default_env_model = raw_model.strip()
        picker = settings.get("modelPicker") or {}
        if isinstance(picker, dict) and isinstance(picker.get("options"), list):
            for opt in picker["options"]:
                if isinstance(opt, dict) and isinstance(opt.get("model"), str) and opt["model"].strip():
                    model_options.append({
                        "label": str(opt.get("label") or opt["model"]).strip(),
                        "model": opt["model"].strip(),
                    })
    saved_model = str(read_user_config(root).get("model") or "").strip() if root else ""
    xingchi_model = next((o["model"] for o in model_options if o["model"].startswith("xingchiapi/")), "")
    recommended_model = saved_model or xingchi_model or default_env_model

    if base_url:
        parsed = urlparse(base_url)
        if parsed.hostname in ("127.0.0.1", "localhost") and parsed.port:
            proxy_kind = "local"
            try:
                with socket.create_connection((parsed.hostname, parsed.port), timeout=1.0):
                    proxy_online = True
            except OSError:
                proxy_online = False
        else:
            proxy_kind = "remote"
            proxy_online = True
    return {
        "python": sys.version.split()[0],
        "claude_found": bool(claude_path),
        "claude_path": claude_path or "",
        "git_found": bool(git_path),
        "git_path": git_path or "",
        "base_url": base_url,
        "model": recommended_model,
        "default_env_model": default_env_model,
        "recommended_model": recommended_model,
        "recommended_effort": auto.resolve_default_effort(root) if root else "max",
        "effort_levels": list(auto.EFFORT_LEVELS),
        "model_options": model_options,
        "proxy_kind": proxy_kind,
        "proxy_online": proxy_online,
    }


def summarize_tool_input(name: str, inp: object) -> str:
    if not isinstance(inp, dict):
        return ""
    for key in ("file_path", "path", "command", "pattern", "query", "url"):
        val = inp.get(key)
        if isinstance(val, str) and val.strip():
            compact = " ".join(val.strip().split())
            return compact if len(compact) <= 120 else compact[:117] + "..."
    if name == "StructuredOutput":
        status = inp.get("status", "")
        summary = str(inp.get("summary", ""))[:80]
        return f"status={status} {summary}".strip()
    raw = json.dumps(inp, ensure_ascii=False)
    return raw if len(raw) <= 120 else raw[:117] + "..."


def parse_stream(stream_path: Path, limit: int = 120, include_events: bool = False) -> tuple[dict, list[dict]]:
    """Parse Claude CLI stream.jsonl tolerantly even while a session is actively writing."""
    summary = {
        "session_id": "",
        "model": "",
        "claude_code_version": "",
        "turns": 0,
        "tool_calls": 0,
        "latest_tool": "",
        "thinking_tokens": 0,
        "usage": {"input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0},
        "cost_usd": None,
        "finished": False,
        "is_error": False,
        "subtype": "",
        "duration_ms": None,
    }
    events: list[dict] = []
    if not stream_path.is_file():
        return summary, events

    seen_msg_ids: set[str] = set()
    seq = 0
    try:
        text = stream_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return summary, events

    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict):
            continue
        rtype = rec.get("type")
        subtype = rec.get("subtype", "")
        ts = rec.get("timestamp", "")

        if rtype == "system":
            if subtype == "init":
                summary["session_id"] = rec.get("session_id") or summary["session_id"]
                summary["model"] = rec.get("model") or summary["model"]
                summary["claude_code_version"] = rec.get("claude_code_version") or ""
                if include_events:
                    seq += 1
                    events.append({
                        "seq": seq, "kind": "init",
                        "title": f"会话初始化 ({summary['model'] or 'default'})",
                        "detail": f"cwd={rec.get('cwd', '')} | permissionMode={rec.get('permissionMode', '')}",
                        "timestamp": ts,
                    })
            elif subtype == "thinking_tokens":
                est = rec.get("estimated_tokens")
                if isinstance(est, int):
                    summary["thinking_tokens"] = est

        elif rtype == "assistant":
            msg = rec.get("message") or {}
            if isinstance(msg, dict):
                mid = msg.get("id")
                if isinstance(mid, str) and mid:
                    if mid not in seen_msg_ids:
                        seen_msg_ids.add(mid)
                        summary["turns"] = len(seen_msg_ids)
                else:
                    summary["turns"] += 1
                if msg.get("model") and not summary["model"]:
                    summary["model"] = str(msg["model"])
                usage = msg.get("usage")
                if isinstance(usage, dict):
                    for k in ("input_tokens", "cache_read_input_tokens", "output_tokens"):
                        v = usage.get(k)
                        if isinstance(v, int):
                            summary["usage"][k] = max(summary["usage"][k], v)
                for item in msg.get("content") or []:
                    if not isinstance(item, dict):
                        continue
                    itype = item.get("type")
                    if itype == "tool_use":
                        tname = str(item.get("name", "tool"))
                        tdetail = summarize_tool_input(tname, item.get("input"))
                        summary["tool_calls"] += 1
                        summary["latest_tool"] = f"{tname}: {tdetail}" if tdetail else tname
                        if include_events:
                            seq += 1
                            events.append({
                                "seq": seq, "kind": "tool",
                                "title": f"调用工具 {tname}",
                                "detail": tdetail[:800],
                                "timestamp": ts,
                            })
                    elif itype == "thinking" and include_events:
                        th = str(item.get("thinking", "")).strip()
                        if th:
                            seq += 1
                            events.append({
                                "seq": seq, "kind": "thinking",
                                "title": "模型思考",
                                "detail": th[:800],
                                "timestamp": ts,
                            })
                    elif itype == "text" and include_events:
                        txt = str(item.get("text", "")).strip()
                        if txt:
                            seq += 1
                            events.append({
                                "seq": seq, "kind": "text",
                                "title": "助手输出",
                                "detail": txt[:800],
                                "timestamp": ts,
                            })

        elif rtype == "result":
            summary["finished"] = True
            summary["is_error"] = bool(rec.get("is_error"))
            summary["subtype"] = str(subtype)
            if isinstance(rec.get("num_turns"), int):
                summary["turns"] = rec["num_turns"]
            if isinstance(rec.get("duration_ms"), int):
                summary["duration_ms"] = rec["duration_ms"]
            if isinstance(rec.get("total_cost_usd"), (int, float)):
                summary["cost_usd"] = round(float(rec["total_cost_usd"]), 6)
            usage = rec.get("usage")
            if isinstance(usage, dict):
                for k in ("input_tokens", "cache_read_input_tokens", "output_tokens"):
                    v = usage.get(k)
                    if isinstance(v, int):
                        summary["usage"][k] = v
            if include_events:
                seq += 1
                err = rec.get("errors")
                detail = json.dumps(err, ensure_ascii=False) if err else str(rec.get("result", ""))[:800]
                events.append({
                    "seq": seq, "kind": "result",
                    "title": f"会话结束 ({'错误' if summary['is_error'] else '成功'}: {subtype or 'done'})",
                    "detail": detail[:800],
                    "timestamp": ts,
                })

    if include_events and limit > 0 and len(events) > limit:
        events = events[-limit:]
    return summary, events


def latest_session_dir(role_dir: Path) -> Path | None:
    sessions_dir = role_dir / "sessions"
    if not sessions_dir.is_dir():
        return None
    dirs = sorted((p for p in sessions_dir.iterdir() if p.is_dir()), key=lambda p: p.name)
    return dirs[-1] if dirs else None


def parse_iso_elapsed(iso_str: str | None) -> int | None:
    if not iso_str:
        return None
    try:
        parsed = dt.datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        delta = (dt.datetime.now(dt.timezone.utc) - parsed).total_seconds()
        return max(0, int(delta))
    except ValueError:
        return None


def collect_role_status(role_dir: Path, role_key: str, role_label: str, task_spec: dict | None = None) -> dict:
    state = core.read_json(role_dir / "state.json", {}) if (role_dir / "state.json").is_file() else {}
    sess_dir = latest_session_dir(role_dir)
    stream_summary, _ = parse_stream(sess_dir / "stream.jsonl") if sess_dir else (parse_stream(Path("__missing__"))[0], [])
    stderr_tail = ""
    if sess_dir and (sess_dir / "stderr.log").is_file():
        stderr_tail = core.read_text(sess_dir / "stderr.log", 2000)

    session_id = state.get("session_id") or stream_summary.get("session_id") or ""
    if not session_id and sess_dir and "-" in sess_dir.name:
        session_id = sess_dir.name.split("-", 1)[1]

    elapsed = None
    if state.get("status") == "running":
        elapsed = parse_iso_elapsed(state.get("updated_at"))
        if elapsed is None and sess_dir:
            elapsed = max(0, int(time.time() - sess_dir.stat().st_mtime))

    return {
        "role_key": role_key,
        "role": role_label,
        "task_id": task_spec.get("id") if task_spec else role_label.lower(),
        "goal": task_spec.get("goal", "") if task_spec else state.get("goal", ""),
        "scopes": task_spec.get("scopes", []) if task_spec else [],
        "status": state.get("status", "pending"),
        "error_kind": state.get("error_kind"),
        "summary": state.get("summary", ""),
        "attempts": state.get("attempts", 0),
        "checkpoints": state.get("checkpoints", 0),
        "session_id": session_id,
        "session_folder": sess_dir.name if sess_dir else "",
        "updated_at": state.get("updated_at", ""),
        "elapsed_sec": elapsed,
        "has_recovery": (role_dir / "RECOVERY.md").is_file(),
        "has_docs": all((role_dir / d).is_file() for d in core.DOCS),
        "stderr_tail": stderr_tail,
        "stream": stream_summary,
    }


def collect_round_summary(round_dir: Path) -> dict:
    meta = core.read_json(round_dir / "round.json", {}) or {}
    journal = core.read_json(round_dir / "transaction/journal.json", {}) or {}
    report = meta.get("report") or {}
    changed = meta.get("changed") or []
    return {
        "name": round_dir.name,
        "phase": meta.get("phase", "initializing"),
        "created_at": meta.get("created_at", ""),
        "applied_at": meta.get("applied_at", ""),
        "changed_count": len(changed),
        "changed": changed[:30],
        "tasks_count": len(meta.get("tasks") or []),
        "journal_status": journal.get("status", ""),
        "summary": report.get("summary", "") or meta.get("error", ""),
    }


def collect_round_detail(round_dir: Path) -> dict:
    meta = core.read_json(round_dir / "round.json", {}) or {}
    journal = core.read_json(round_dir / "transaction/journal.json", {}) or {}
    roles: list[dict] = []

    planner_dir = round_dir / "planner"
    if planner_dir.is_dir():
        roles.append(collect_role_status(planner_dir, "planner", "PLANNER"))

    tasks = meta.get("tasks") or []
    task_map = {t.get("id"): t for t in tasks if isinstance(t, dict) and t.get("id")}
    worker_root = round_dir / "worker-state"
    seen_workers: set[str] = set()
    for t in tasks:
        tid = t.get("id")
        if tid and (worker_root / tid).is_dir():
            seen_workers.add(tid)
            roles.append(collect_role_status(worker_root / tid, f"worker:{tid}", f"WORKER · {tid}", t))
    if worker_root.is_dir():
        for wdir in sorted(p for p in worker_root.iterdir() if p.is_dir() and p.name not in seen_workers):
            roles.append(collect_role_status(wdir, f"worker:{wdir.name}", f"WORKER · {wdir.name}", task_map.get(wdir.name)))

    reviewer_dir = round_dir / "reviewer"
    if reviewer_dir.is_dir():
        roles.append(collect_role_status(reviewer_dir, "reviewer", "REVIEWER"))

    max_turns_seen = max((r["stream"]["turns"] for r in roles), default=0)
    total_tools = sum(r["stream"]["tool_calls"] for r in roles)
    total_usage = {"input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}
    for r in roles:
        for k in total_usage:
            total_usage[k] += r["stream"]["usage"].get(k, 0)

    return {
        **collect_round_summary(round_dir),
        "tasks": tasks,
        "worker_errors": meta.get("worker_errors", {}),
        "journal": journal,
        "roles": roles,
        "max_turns_seen": max_turns_seen,
        "total_tool_calls": total_tools,
        "total_usage": total_usage,
    }


def safe_round_dir(root: Path, round_name: str) -> Path:
    if not ROUND_NAME_RE.fullmatch(round_name):
        raise ValueError("非法的轮次名称")
    rounds_root = (auto.base(root) / "rounds").resolve()
    target = (rounds_root / round_name).resolve()
    if not target.is_relative_to(rounds_root) or not target.is_dir():
        raise ValueError(f"轮次目录不存在：{round_name}")
    return target


def resolve_role_dir(round_dir: Path, role_key: str) -> Path:
    if role_key == "planner":
        target = round_dir / "planner"
    elif role_key == "reviewer":
        target = round_dir / "reviewer"
    elif role_key.startswith("worker:"):
        tid = core.safe_id(role_key.split(":", 1)[1])
        target = round_dir / "worker-state" / tid
    else:
        raise ValueError(f"非法的角色标识：{role_key}")
    resolved = target.resolve()
    if not resolved.is_relative_to(round_dir.resolve()) or not resolved.is_dir():
        raise ValueError(f"角色目录不存在：{role_key}")
    return resolved


def read_tail_lines(path: Path, count: int = 120, max_bytes: int = 120000) -> list[str]:
    if not path.is_file():
        return []
    try:
        with path.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - max_bytes))
            raw = f.read().decode("utf-8", errors="replace")
        return raw.splitlines()[-count:]
    except OSError:
        return []


def collect_overview(root: Path, manager: "RunnerManager", selected_round: str | None = None) -> dict:
    ap_base = auto.base(root)
    ap_state = core.read_json(ap_base / "state.json", {}) or {}
    rounds_root = ap_base / "rounds"
    round_dirs = sorted((p for p in rounds_root.iterdir() if p.is_dir()), key=lambda p: p.name, reverse=True) if rounds_root.is_dir() else []
    rounds_list = [collect_round_summary(p) for p in round_dirs[:20]]

    target_round: Path | None = None
    if selected_round:
        try:
            target_round = safe_round_dir(root, selected_round)
        except ValueError:
            target_round = None
    if target_round is None and ap_state.get("active_round"):
        rel = str(ap_state["active_round"])
        if rel.startswith("rounds/"):
            candidate = (ap_base / rel).resolve()
            if candidate.is_relative_to(rounds_root.resolve()) and candidate.is_dir():
                target_round = candidate
    if target_round is None and round_dirs:
        target_round = round_dirs[0]

    events: list[dict] = []
    for line in read_tail_lines(ap_base / "events.jsonl", count=40):
        try:
            obj = json.loads(line)
            if isinstance(obj, dict):
                events.append(obj)
        except ValueError:
            continue
    events.reverse()

    docs = {}
    for key, rel in auto.AUTO_DOCS.items():
        docs[key] = core.read_text(root / rel, 50000)

    runner_info = manager.status()
    runner_info["running"] = runner_info["managed_alive"] or probe_runner_lock(root)
    runner_info["stop_requested"] = (core.runtime(root) / "STOP").is_file()

    return {
        "server_time": core.now(),
        "root": str(root),
        "env": get_environment_health(root),
        "saved_config": read_user_config(root),
        "runner": runner_info,
        "autopilot": ap_state,
        "rounds": rounds_list,
        "active_round": collect_round_detail(target_round) if target_round else None,
        "lanes_overview": collect_lanes_overview(root),
        "docs": docs,
        "events": events,
        "controller_log": read_tail_lines(ap_base / "controller.log", count=140),
    }


def collect_lanes_overview(root: Path) -> dict:
    lanes_list = lane_mod.load_lanes(root)
    lbase = lane_mod.lanes_base(root)
    run_state = core.read_json(lbase / "run_state.json", {}) or {}
    cards: list[dict] = []
    total_usage = {"input_tokens": 0, "cache_read_input_tokens": 0, "output_tokens": 0}
    max_turns_seen = 0
    total_applied = 0
    active_count = 0

    for item in lanes_list:
        lid = item["id"]
        ldir = lbase / lid
        st = core.read_json(ldir / "state.json", {}) if (ldir / "state.json").is_file() else {}
        steps_dir = ldir / "steps"
        latest_step = sorted((p for p in steps_dir.iterdir() if p.is_dir()), key=lambda p: p.name)[-1] if steps_dir.is_dir() and any(steps_dir.iterdir()) else None
        sess_dir = latest_session_dir(latest_step / "session") if latest_step else None
        stream_summary, _ = parse_stream(sess_dir / "stream.jsonl") if sess_dir else (parse_stream(Path("__missing__"))[0], [])
        stderr_tail = core.read_text(sess_dir / "stderr.log", 2000) if sess_dir and (sess_dir / "stderr.log").is_file() else ""
        status = st.get("status") or ("pending" if item["enabled"] else "disabled")
        if status == "running":
            active_count += 1
        elapsed = parse_iso_elapsed(st.get("updated_at")) if status == "running" else None
        max_turns_seen = max(max_turns_seen, stream_summary.get("turns", 0))
        total_applied += st.get("applied_steps", 0)
        for k in total_usage:
            total_usage[k] += stream_summary["usage"].get(k, 0)
        cards.append({
            "lane_id": lid,
            "name": item["name"],
            "enabled": item["enabled"],
            "scopes": item["scopes"],
            "goal": item["goal"],
            "verify_hint": item.get("verify_hint", ""),
            "status": status,
            "step": st.get("step", 0),
            "applied_steps": st.get("applied_steps", 0),
            "stagnant": st.get("stagnant", 0),
            "changed_files_total": st.get("changed_files_total", 0),
            "session_id": st.get("session_id") or stream_summary.get("session_id") or "",
            "summary": st.get("summary", ""),
            "error_kind": st.get("error_kind"),
            "updated_at": st.get("updated_at", ""),
            "elapsed_sec": elapsed,
            "stream": stream_summary,
            "stderr_tail": stderr_tail,
        })

    return {
        "run_state": run_state,
        "lanes": cards,
        "active_count": active_count,
        "enabled_count": sum(1 for item in lanes_list if item["enabled"]),
        "max_turns_seen": max_turns_seen,
        "total_applied_steps": total_applied,
        "total_usage": total_usage,
    }


def collect_lane_trace(root: Path, lane_id: str, limit: int = 120) -> dict:
    lid = core.safe_id(lane_id)
    lbase = lane_mod.lanes_base(root).resolve()
    ldir = (lbase / lid).resolve()
    if not ldir.is_relative_to(lbase):
        raise ValueError("非法的泳道路径")
    steps_dir = ldir / "steps"
    latest_step = sorted((p for p in steps_dir.iterdir() if p.is_dir()), key=lambda p: p.name)[-1] if steps_dir.is_dir() and any(steps_dir.iterdir()) else None
    sess_dir = latest_session_dir(latest_step / "session") if latest_step else None
    summary, events = parse_stream(sess_dir / "stream.jsonl", limit=limit, include_events=True) if sess_dir else (parse_stream(Path("__missing__"))[0], [])
    stderr_tail = core.read_text(sess_dir / "stderr.log", 8000) if sess_dir and (sess_dir / "stderr.log").is_file() else ""
    docs = {name: core.read_text(ldir / name, 30000) for name in (*core.DOCS, "RECOVERY.md") if (ldir / name).is_file()}
    return {
        "lane_id": lid,
        "step_folder": latest_step.name if latest_step else "",
        "session_folder": sess_dir.name if sess_dir else "",
        "summary": summary,
        "events": events,
        "stderr": stderr_tail,
        "docs": docs,
    }


def collect_trace(root: Path, round_name: str, role_key: str, limit: int = 120) -> dict:
    rdir = safe_round_dir(root, round_name)
    role_dir = resolve_role_dir(rdir, role_key)
    sess_dir = latest_session_dir(role_dir)
    summary, events = parse_stream(sess_dir / "stream.jsonl", limit=limit, include_events=True) if sess_dir else (parse_stream(Path("__missing__"))[0], [])
    stderr_tail = core.read_text(sess_dir / "stderr.log", 8000) if sess_dir and (sess_dir / "stderr.log").is_file() else ""
    docs = {name: core.read_text(role_dir / name, 30000) for name in (*core.DOCS, "RECOVERY.md") if (role_dir / name).is_file()}
    return {
        "round": round_name,
        "role_key": role_key,
        "session_folder": sess_dir.name if sess_dir else "",
        "summary": summary,
        "events": events,
        "stderr": stderr_tail,
        "docs": docs,
    }


class RunnerManager:
    """Thread-safe subprocess lifecycle manager for CLI autopilot from the workbench."""

    def __init__(self, root: Path):
        self.root = root
        self._lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._log_file = None
        self._started_at = ""
        self._config: dict = {"mode": "lanes", "workers": 4, "max_turns": 25, "max_cycles": 0, "model": "", "effort": "max", "dry_run": False}

    def _refresh_locked(self):
        if self._proc is not None and self._proc.poll() is not None:
            self._proc = None
            if self._log_file is not None:
                try:
                    self._log_file.close()
                except OSError:
                    pass
                self._log_file = None

    def status(self) -> dict:
        with self._lock:
            self._refresh_locked()
            return {
                "managed_alive": self._proc is not None,
                "pid": self._proc.pid if self._proc is not None else None,
                "started_at": self._started_at,
                "config": dict(self._config),
            }

    def start(self, params: dict) -> tuple[int, dict]:
        mode = str(params.get("mode") or "lanes").strip().lower()
        workers = params.get("workers", 2)
        max_turns = params.get("max_turns", 25)
        max_cycles = params.get("max_cycles", 0)
        model = str(params.get("model") or "").strip()
        effort = str(params.get("effort") or auto.resolve_default_effort(self.root)).strip().lower()
        dry_run = bool(params.get("dry_run", False))

        if mode not in ("lanes", "rounds"):
            return 400, {"ok": False, "error": "运行模式 mode 必须是 lanes 或 rounds"}
        if not isinstance(workers, int) or isinstance(workers, bool) or not 1 <= workers <= 6:
            return 400, {"ok": False, "error": "并发数 workers 必须是 1 到 6 的整数"}
        if mode == "rounds" and workers > 4:
            return 400, {"ok": False, "error": "经典轮次模式并发数最多为 4"}
        if not isinstance(max_turns, int) or isinstance(max_turns, bool) or not 1 <= max_turns <= 60:
            return 400, {"ok": False, "error": "单会话轮次 max_turns 必须是 1 到 60 的整数"}
        if not isinstance(max_cycles, int) or isinstance(max_cycles, bool) or not 0 <= max_cycles <= 1000:
            return 400, {"ok": False, "error": "最大轮/步数 max_cycles 必须是 0 到 1000 的整数"}
        if effort not in auto.EFFORT_LEVELS:
            return 400, {"ok": False, "error": "推理强度 effort 必须是 low/medium/high/xhigh/max"}
        if not model:
            model = str(get_environment_health(self.root).get("recommended_model") or "").strip()
        if model and not MODEL_NAME_RE.fullmatch(model):
            return 400, {"ok": False, "error": "模型名称包含不支持的字符"}

        with self._lock:
            self._refresh_locked()
            if self._proc is not None or probe_runner_lock(self.root):
                return 409, {"ok": False, "error": "已有自动推进进程正在运行中，请先等待或停止后再启动"}

            ap_base = auto.base(self.root)
            ap_base.mkdir(parents=True, exist_ok=True)
            if not dry_run:
                write_user_config(self.root, {
                    "mode": mode,
                    "workers": workers,
                    "max_turns": max_turns,
                    "max_cycles": max_cycles,
                    "model": model,
                    "effort": effort,
                })
            log_path = ap_base / "controller.log"
            if mode == "lanes":
                cmd = [
                    sys.executable,
                    str(SCRIPT_DIR / "lanes.py"),
                    "--max-turns", str(max_turns),
                    "--max-steps", str(max_cycles),
                    "--effort", effort,
                ]
            else:
                cmd = [
                    sys.executable,
                    str(SCRIPT_DIR / "autopilot.py"),
                    "--transport", "cli",
                    "--workers", str(workers),
                    "--max-turns", str(max_turns),
                    "--max-cycles", str(max_cycles),
                    "--effort", effort,
                ]
            if model:
                cmd += ["--model", model]
            if dry_run:
                cmd.append("--dry-run")

            env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
            log_handle = log_path.open("a", encoding="utf-8", errors="replace")
            log_handle.write(f"\n=== [{core.now()}] Workbench 启动 {mode.upper()} (workers={workers}, max_turns={max_turns}, max_cycles={max_cycles}, effort={effort}, dry_run={dry_run}) ===\n")
            log_handle.flush()

            try:
                proc = subprocess.Popen(
                    cmd,
                    cwd=str(self.root),
                    env=env,
                    stdin=subprocess.DEVNULL,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    start_new_session=os.name != "nt",
                )
            except OSError as exc:
                log_handle.close()
                return 500, {"ok": False, "error": f"启动失败：{exc}"}

            self._proc = proc
            self._log_file = log_handle
            self._started_at = core.now()
            self._config = {
                "mode": mode,
                "workers": workers,
                "max_turns": max_turns,
                "max_cycles": max_cycles,
                "model": model,
                "effort": effort,
                "dry_run": dry_run,
            }
            return 200, {"ok": True, "pid": proc.pid, "message": f"{'多泳道并发' if mode == 'lanes' else '经典轮次'}模式已启动"}

    def graceful_stop(self) -> tuple[int, dict]:
        core.atomic(core.runtime(self.root) / "STOP", "用户在 Web 工作台请求在当前步骤交接后停止\n")
        return 200, {"ok": True, "message": "已写入 STOP 标记：当前正在进行的会话交接保存后将自动停止"}

    def force_stop(self) -> tuple[int, dict]:
        core.atomic(core.runtime(self.root) / "STOP", "用户在 Web 工作台强制终止\n")
        with self._lock:
            self._refresh_locked()
            if self._proc is None:
                if probe_runner_lock(self.root):
                    return 400, {"ok": False, "error": "检测到外部终端启动的进程，无法由工作台强制终止；已写入优雅停止标记，也可在原终端按 Ctrl+C"}
                return 200, {"ok": True, "message": "当前没有运行中的工作台子进程；已写入 STOP 标记"}
            proc = self._proc
            core.terminate_child(proc)
            self._refresh_locked()
            return 200, {"ok": True, "message": "已强制终止由工作台启动的自动推进进程树"}

    def shutdown(self):
        with self._lock:
            self._refresh_locked()
            if self._proc is not None:
                core.atomic(core.runtime(self.root) / "STOP", "工作台退出，终止托管子进程\n")
                core.terminate_child(self._proc)
                self._refresh_locked()


class DashboardServer(ThreadingHTTPServer):
    # Never allow Windows SO_REUSEADDR port-stealing over another active local server.
    allow_reuse_address = os.name != "nt"
    daemon_threads = True


def make_handler(root: Path, manager: RunnerManager, auth_token: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def _send_bytes(self, status: int, body: bytes, content_type: str):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _send_json(self, status: int, data: dict):
            self._send_bytes(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def _check_control_auth(self) -> bool:
            origin = self.headers.get("Origin", "").strip()
            if origin:
                host = urlparse(origin).hostname
                if host not in ("127.0.0.1", "localhost"):
                    self._send_json(403, {"ok": False, "error": "非法请求来源 Origin"})
                    return False
            token = self.headers.get("X-Dashboard-Token", "")
            if not token or not secrets.compare_digest(token, auth_token):
                self._send_json(403, {"ok": False, "error": "工作台认证令牌无效或缺失"})
                return False
            return True

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path == "/":
                if not UI_PATH.is_file():
                    self._send_json(500, {"ok": False, "error": "缺少 dashboard_ui.html"})
                    return
                html = UI_PATH.read_text(encoding="utf-8").replace("__DASHBOARD_TOKEN__", auth_token)
                self._send_bytes(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return

            qs = parse_qs(parsed.query)
            if parsed.path == "/api/overview":
                selected = qs.get("round", [None])[0]
                self._send_json(200, collect_overview(root, manager, selected))
                return

            if parsed.path == "/api/lane-trace":
                lid = qs.get("lane", [""])[0]
                raw_limit = qs.get("limit", ["120"])[0]
                try:
                    limit = max(10, min(500, int(raw_limit)))
                    data = collect_lane_trace(root, lid, limit=limit)
                    self._send_json(200, data)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            if parsed.path == "/api/trace":
                round_name = qs.get("round", [""])[0]
                role_key = qs.get("role", [""])[0]
                raw_limit = qs.get("limit", ["120"])[0]
                try:
                    limit = max(10, min(500, int(raw_limit)))
                    data = collect_trace(root, round_name, role_key, limit=limit)
                    self._send_json(200, data)
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return

            self._send_json(404, {"ok": False, "error": "Not found"})

        def do_POST(self):
            if not self._check_control_auth():
                return
            parsed = urlparse(self.path)
            length = min(65536, max(0, int(self.headers.get("Content-Length") or "0")))
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8")) if raw.strip() else {}
                if not isinstance(body, dict):
                    raise ValueError("JSON body must be an object")
            except ValueError:
                self._send_json(400, {"ok": False, "error": "请求体必须是合法 JSON 对象"})
                return

            if parsed.path == "/api/lanes/config":
                try:
                    saved = lane_mod.save_lanes(root, body.get("lanes"))
                    self._send_json(200, {"ok": True, "lanes": saved, "message": f"已保存 {len(saved)} 条功能泳道配置"})
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": str(exc)})
                return
            if parsed.path == "/api/control/start":
                code, resp = manager.start(body)
                self._send_json(code, resp)
                return
            if parsed.path == "/api/control/stop":
                code, resp = manager.graceful_stop()
                self._send_json(code, resp)
                return
            if parsed.path == "/api/control/kill":
                code, resp = manager.force_stop()
                self._send_json(code, resp)
                return

            self._send_json(404, {"ok": False, "error": "Not found"})

    return Handler


def create_server(root: Path, host: str = "127.0.0.1", port: int = 18765, strict_port: bool = False):
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("出于本地安全考虑，监测工作台仅允许绑定 127.0.0.1 或 localhost")
    manager = RunnerManager(root)
    auth_token = secrets.token_urlsafe(24)
    handler = make_handler(root, manager, auth_token)
    attempts = [port] if (port == 0 or strict_port) else list(range(port, port + 21))
    last_err: Exception | None = None
    for candidate in attempts:
        if candidate != 0 and is_port_in_use(host, candidate):
            last_err = OSError(f"端口 {candidate} 已被其他本地进程占用")
            continue
        try:
            server = DashboardServer((host, candidate), handler)
            return server, manager, auth_token
        except OSError as exc:
            last_err = exc
    raise RuntimeError(f"无法绑定本地端口 {port}：{last_err}")


def main(argv=None, root: Path | None = None):
    parser = argparse.ArgumentParser(description="CLI Claude + Magpie 实时监测网页工作台")
    parser.add_argument("--root", type=Path, default=root or ROOT_DEFAULT)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--strict-port", action="store_true")
    parser.add_argument("--open", dest="open_browser", action="store_true", default=False)
    parser.add_argument("--no-open", dest="open_browser", action="store_false")
    args = parser.parse_args(argv)

    resolved_root = args.root.resolve()
    server, manager, _ = create_server(resolved_root, args.host, args.port, args.strict_port)
    atexit.register(manager.shutdown)
    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    print("============================================================", flush=True)
    print("  Claude Code CLI + Magpie 实时监测网页工作台", flush=True)
    print(f"  访问地址：{url}", flush=True)
    print(f"  项目目录：{resolved_root}", flush=True)
    print("  按 Ctrl+C 可退出工作台服务。", flush=True)
    print("============================================================", flush=True)
    if args.open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        print("\n正在关闭工作台服务……", flush=True)
    finally:
        manager.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
