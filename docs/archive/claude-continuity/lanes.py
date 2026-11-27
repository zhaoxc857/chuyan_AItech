#!/usr/bin/env python3
"""Multi-lane independent concurrent Claude CLI autopilot (zero global barrier)."""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import threading
import time
import uuid

import autopilot as auto
import continuity as core

DEFAULT_LANES = [
    {
        "id": "backend-byok",
        "name": "后端与 BYOK 真实模型链路",
        "enabled": True,
        "scopes": ["services/platform"],
        "goal": "完善 services/platform：验收并收口 BYOK 凭据与配置生命周期、接入真实 Actor/Judge 调用链路、外发同意校验与故障恢复，补充并运行后端单元测试与 mypy 类型检查。",
        "verify_hint": "python services/platform/scripts/typecheck.py && python services/platform/scripts/run-tests.py -m \"not postgres\" -q",
    },
    {
        "id": "frontend-desktop",
        "name": "前端界面与 Tauri 桌面交互",
        "enabled": True,
        "scopes": ["apps/desktop"],
        "goal": "完善 apps/desktop：推进训练/评分/报告/历史/BYOK 设置界面及 Tauri 原生保存/异常恢复代码与回归测试，确保 pnpm --dir apps/desktop verify 通过。",
        "verify_hint": "pnpm --dir apps/desktop verify",
    },
    {
        "id": "content-pipeline",
        "name": "情境任务包与评分量表内容",
        "enabled": True,
        "scopes": ["content"],
        "goal": "完善 content：核对并优化 C01 角色/脚本/量规/策略与合成样例/负例，推进多内容包结构与校验覆盖，确保 validate_content.py 全部通过。",
        "verify_hint": "python content/tools/validate_content.py --self-test --check-fixture",
    },
    {
        "id": "qa-research",
        "name": "联合验收护栏与研究分析工具",
        "enabled": True,
        "scopes": ["qa", "research"],
        "goal": "完善 qa 与 research：补齐自动化端到端验收脚本与离线回归用例，完善 research/metrics.py 统计计算与单元测试（不编造真人被试数据）。",
        "verify_hint": "python -m unittest discover -s qa -p \"test_*.py\" && python -m pytest research -q",
    },
]

LANE_SCHEMA = auto.schema({
    "checks": {
        "type": "array",
        "items": {
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "command": {"type": "string"},
                "result": {"type": "string", "enum": ["passed", "failed", "not_run"]},
            },
            "required": ["command", "result"],
        },
    }
})


def lanes_base(root: Path) -> Path:
    return core.runtime(root) / "lanes"


def lanes_config_path(root: Path) -> Path:
    return lanes_base(root) / "lanes.json"


def validate_lanes(lanes) -> list[dict]:
    if not isinstance(lanes, list) or not lanes:
        raise ValueError("泳道列表不能为空")
    seen_ids: set[str] = set()
    enabled_scopes: list[tuple[str, str]] = []
    cleaned: list[dict] = []
    enabled_count = 0
    for item in lanes:
        if not isinstance(item, dict):
            raise ValueError("每条泳道配置必须是对象")
        lid = core.safe_id(str(item.get("id", "")).strip())
        if lid in seen_ids:
            raise ValueError(f"泳道 ID 重复：{lid}")
        seen_ids.add(lid)
        name = str(item.get("name") or lid).strip()
        goal = str(item.get("goal") or "").strip()
        if not goal:
            raise ValueError(f"泳道 {lid} 缺少任务目标 goal")
        enabled = bool(item.get("enabled", True))
        raw_scopes = item.get("scopes")
        if not isinstance(raw_scopes, list) or not raw_scopes:
            raise ValueError(f"泳道 {lid} 缺少允许修改目录 scopes")
        norm_scopes: list[str] = []
        for s in raw_scopes:
            val = auto.relative(str(s).strip()).rstrip("/")
            if not auto.included(val) or auto.protected(val) or auto.protected(val + "/") or val in ("docs", "tools") or "*" in val:
                raise ValueError(f"泳道 {lid} 范围受保护或无效：{val}")
            norm_scopes.append(val)
        if enabled:
            enabled_count += 1
            for val in norm_scopes:
                pa = PurePosixPath(val.lower())
                for prior, owner in enabled_scopes:
                    pb = PurePosixPath(prior.lower())
                    if owner != lid and (pa.is_relative_to(pb) or pb.is_relative_to(pa)):
                        raise ValueError(f"启用中的泳道目录重叠：{lid} ({val}) 与 {owner} ({prior})")
                enabled_scopes.append((val, lid))
        cleaned.append({
            "id": lid,
            "name": name,
            "enabled": enabled,
            "scopes": norm_scopes,
            "goal": goal,
            "verify_hint": str(item.get("verify_hint") or "").strip(),
        })
    if not 1 <= enabled_count <= 6:
        raise ValueError(f"启用中的并发泳道数必须在 1–6 之间，当前为 {enabled_count}")
    return cleaned


def load_lanes(root: Path) -> list[dict]:
    path = lanes_config_path(root)
    if path.is_file():
        data = core.read_json(path, {})
        if isinstance(data, dict) and isinstance(data.get("lanes"), list):
            return validate_lanes(data["lanes"])
    seeded = validate_lanes(DEFAULT_LANES)
    save_lanes(root, seeded)
    return seeded


def save_lanes(root: Path, lanes: list[dict]) -> list[dict]:
    cleaned = validate_lanes(lanes)
    core.write_json(lanes_config_path(root), {"lanes": cleaned, "updated_at": core.now()})
    return cleaned


def lane_context(root: Path) -> str:
    docs = ["README.md", "VERSION.md"]
    plans = sorted((root / "docs").glob("project-plan-*.md")) if (root / "docs").exists() else []
    if plans:
        docs.append(plans[-1].relative_to(root).as_posix())
    parts = []
    for rel in docs:
        p = root / rel
        if p.is_file():
            parts.append(f"## 项目参考 {rel}\n{core.read_text(p, 16000)}")
    return "\n\n".join(parts)


def validate_lane_result(cp) -> dict:
    core.validate_checkpoint(cp)
    checks = cp.get("checks")
    valid = isinstance(checks, list) and all(
        isinstance(c, dict) and isinstance(c.get("command"), str) and c["command"].strip()
        and c.get("result") in ("passed", "failed", "not_run")
        for c in checks
    )
    if not valid:
        raise ValueError("缺少合法的 checks 验证记录列表")
    return cp


def publish_lanes_summary(root: Path, trigger_lane: dict, cp: dict, changed: list[str], stage: str):
    """Aggregate all lane states into docs/AUTOPILOT_*.md under apply_lock."""
    all_lanes = load_lanes(root)
    states = []
    for item in all_lanes:
        st = core.read_json(lanes_base(root) / item["id"] / "state.json", {}) or {}
        states.append((item, st))

    plan_lines = [
        "# 自动推进任务计划（多泳道并发模式）\n",
        f"> 更新时间：{core.now()}；最新推进泳道：`{trigger_lane['id']}`（{stage}）\n",
        "| 泳道 ID | 负责模块 | 允许目录 | 状态 | 已写回步数 | 最新摘要 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    handoff_lines = [
        "# 自动推进交接（多泳道并发模式）\n",
        f"> 更新时间：{core.now()}；各泳道独立推进、独立验收集成、互不阻塞。\n",
    ]
    for item, st in states:
        lid = item["id"]
        status = st.get("status") or ("enabled" if item["enabled"] else "disabled")
        applied = st.get("applied_steps", 0)
        summary = (st.get("summary") or "尚未开始").replace("\n", " ")[:120]
        plan_lines.append(f"| `{lid}` | {item['name']} | `{', '.join(item['scopes'])}` | {status} | {applied} | {summary} |")
        lane_handoff = core.read_text(lanes_base(root) / lid / "HANDOFF.md", 3500)
        handoff_lines.append(f"## 泳道 `{lid}` · {item['name']}\n\n{lane_handoff or '尚未产生交接。'}\n")

    plan_text = "\n".join(plan_lines) + "\n"
    handoff_text = "\n".join(handoff_lines) + "\n"

    progress_path = root / auto.AUTO_DOCS["progress"]
    prev = core.read_text(progress_path, 120000) or "# 自动推进进展报告\n"
    files_note = f"写回文件（{len(changed)}）：{', '.join(changed[:15])}" if changed else "本步未修改源码文件"
    entry = f"\n\n## {core.now()} · [{trigger_lane['id']}] {stage}\n\n{files_note}\n\n{cp['progress']}\n"
    progress_text = prev + entry

    auto.write_bytes(auto.inside(root, auto.AUTO_DOCS["plan"]), plan_text.encode("utf-8"))
    auto.write_bytes(auto.inside(root, auto.AUTO_DOCS["progress"]), progress_text.encode("utf-8"))
    auto.write_bytes(auto.inside(root, auto.AUTO_DOCS["handoff"]), handoff_text.encode("utf-8"))

    plans = sorted((root / "docs").glob("project-plan-*.md")) if (root / "docs").exists() else []
    if plans:
        plan_file = plans[-1]
        text = plan_file.read_text(encoding="utf-8-sig")
        if auto.START in text and auto.END in text and text.index(auto.END) > text.index(auto.START):
            left, rest = text.split(auto.START, 1)
            _, right = rest.split(auto.END, 1)
        else:
            left, right = text.rstrip() + "\n\n", "\n"
        sec = (f"{auto.START}\n## 自动推进记录\n\n更新时间：{core.now()}；泳道 `{trigger_lane['id']}`：{stage}。\n\n"
               f"{cp['summary']}\n\n详细记录：[任务计划](AUTOPILOT_PLAN.md)、[进展报告](AUTOPILOT_PROGRESS.md)、"
               f"[交接文档](AUTOPILOT_HANDOFF.md)。\n{auto.END}")
        auto.write_bytes(plan_file, (left + sec + right).encode("utf-8"))


def run_lane_loop(root: Path, lane: dict, args, cancel: threading.Event, apply_lock: threading.Lock, state_lock: threading.Lock) -> dict:
    lid = lane["id"]
    lane_dir = lanes_base(root) / lid
    lane_dir.mkdir(parents=True, exist_ok=True)
    state_path = lane_dir / "state.json"
    state = core.read_json(state_path, {
        "lane_id": lid,
        "name": lane["name"],
        "scopes": lane["scopes"],
        "status": "pending",
        "step": 0,
        "applied_steps": 0,
        "stagnant": 0,
        "changed_files_total": 0,
    }) or {}
    state.update(name=lane["name"], scopes=lane["scopes"], stagnant=0, error_kind=None)
    if not (lane_dir / "PLAN.md").is_file():
        core.atomic(lane_dir / "PLAN.md", f"# 泳道 {lid} 计划\n\n目标：{lane['goal']}\n\n- [ ] 检查允许目录源码并推进首个可验收增量\n")
    if not (lane_dir / "PROGRESS.md").is_file():
        core.atomic(lane_dir / "PROGRESS.md", "# 泳道进展\n\n尚未开始。\n")
    if not (lane_dir / "HANDOFF.md").is_file():
        core.atomic(lane_dir / "HANDOFF.md", f"# 泳道交接\n\n允许目录：{', '.join(lane['scopes'])}\n建议验证：{lane.get('verify_hint') or '运行对应测试'}\n")

    stop_file = core.runtime(root) / "STOP"
    steps_done = 0
    ctx_text = lane_context(root)

    while not stop_file.exists() and not cancel.is_set() and (not args.max_steps or steps_done < args.max_steps):
        if shutil.disk_usage(root).free < 1024 ** 3:
            state.update(status="error", error_kind="disk", summary="可用磁盘不足 1 GB", updated_at=core.now())
            core.write_json(state_path, state)
            return state

        state["step"] = state.get("step", 0) + 1
        step_num = state["step"]
        step_dir = lane_dir / "steps" / f"{step_num:05d}-{uuid.uuid4().hex[:8]}"
        step_dir.mkdir(parents=True, exist_ok=True)

        with apply_lock:
            repo, baseline = auto.snapshot(root, step_dir)
        auto.share_dependencies(root, repo)

        session_folder = step_dir / "session"
        prompt_template = (
            f"ROLE=LANE_WORKER ({lid})\n"
            + auto.MASTER_PROMPT
            + f"\n你是【{lane['name']}】并发泳道的独立工程师（本步完全自主实施、自我验证并交接，无需等待其他泳道）。\n"
            + f"泳道目标：{lane['goal']}\n"
            + f"严格允许修改目录：{', '.join(lane['scopes'])}。\n"
            + f"建议验证命令：{lane.get('verify_hint') or '根据改动运行对应测试或静态检查'}\n"
            + "要求：\n"
            + "1. 只修改允许目录内的文件，严禁修改其他泳道目录、tools/claude-continuity、根 .bat 或 docs/AUTOPILOT_*。\n"
            + "2. 完成一个明确可验收的小步开发后，必须实际运行匹配的本地验证命令；checks 数组只记录最终代码定稿后的终态验证命令及结果（passed/failed/not_run），修改前复现失败或中途调试失败只写在 progress 正文中，不要填入 checks。Windows 下检查空白请用 git -c core.whitespace=cr-at-eol diff --check。\n"
            + "3. 使用副本内临时测试数据库，不得操作主项目真实数据库或外部付费服务。\n"
            + "4. 若当前泳道目标全部完成且有实测证据才设 status=done；否则设 status=continue 让调度器立刻开全新会话续接下一步。\n"
            + "5. 最后一轮单独调用 StructuredOutput，输出完整中文 plan/progress/handoff 与 checks，严禁占位。\n\n"
            + ctx_text
        )
        task = {
            "id": f"lane-{lid}",
            "goal": lane["goal"],
            "cwd": str(repo),
            "read_only": False,
            "strict_mcp": True,
            "allowed_tools": [*core.DEFAULT_TOOLS, "Bash"],
            "prompt_template": prompt_template,
            "output_schema": LANE_SCHEMA,
            "env": {
                "PYTHONPATH": os.pathsep.join((str(repo / "services/platform/src"), str(root / "services/platform/.deps"))),
                "PLATFORM_DATABASE_URL": "sqlite:///" + (repo / ".local/lane-tests.sqlite").as_posix(),
                "PLATFORM_TEST_DATABASE_URL": "sqlite:///" + (repo / ".local/lane-tests.sqlite").as_posix(),
            },
        }
        sess_state = core.initialize_task(session_folder, task)
        for doc_name in (*core.DOCS, "RECOVERY.md"):
            src_doc = lane_dir / doc_name
            if src_doc.is_file():
                core.atomic(session_folder / doc_name, core.read_text(src_doc, 40000))

        state.update(
            status="running",
            active_step=step_dir.relative_to(lane_dir).as_posix(),
            updated_at=core.now(),
            error_kind=None,
        )
        core.write_json(state_path, state)
        auto.log_line(root, f"[泳道:{lid}] 启动第 {step_num} 步（模型={args.model or '默认'}，强度={args.effort}）")

        cp = None
        throttle = threading.Event()
        for attempt in range(args.retries + 1):
            if stop_file.exists() or cancel.is_set():
                state.update(status="stopped", updated_at=core.now(), summary="收到停止请求")
                core.write_json(state_path, state)
                return state
            sess_state["status"] = "continue"
            result = core.run_slice(task, session_folder, sess_state, root, args, cancel, throttle)
            state.update(session_id=result.get("session_id", ""), updated_at=core.now())
            core.write_json(state_path, state)

            if result.get("checkpoint_verified") and result["status"] in ("done", "continue", "blocked"):
                candidate = auto.latest_checkpoint(session_folder)
                try:
                    cp = validate_lane_result(candidate)
                    break
                except (ValueError, TypeError, KeyError) as exc:
                    result = {**result, "status": "error", "error_kind": "invalid_result", "summary": str(exc)}
            sess_state = result
            kind = result.get("error_kind", "invalid_result")
            if kind in ("auth", "permission") or attempt >= args.retries:
                state.update(status="error", error_kind=kind, summary=result.get("summary", kind), updated_at=core.now())
                core.write_json(state_path, state)
                if (session_folder / "RECOVERY.md").is_file():
                    core.atomic(lane_dir / "RECOVERY.md", core.read_text(session_folder / "RECOVERY.md", 20000))
                auto.log_line(root, f"[泳道:{lid}] 停止（{kind}）：{state['summary']}")
                return state
            delay = min(600, 30 * (2 ** attempt)) if kind in ("rate_limit", "transient") else 2
            throttle.clear()
            auto.log_line(root, f"[泳道:{lid}] 遇到 {kind}，{delay} 秒后自动换新 UUID 重试（{attempt + 1}/{args.retries}）")
            auto.wait_interruptible(delay, root, cancel)

        steps_done += 1
        changed = auto.changed_files(repo, baseline)
        if not changed:
            for name, key in zip(core.DOCS, ("plan", "progress", "handoff")):
                core.atomic(lane_dir / name, cp[key] + "\n")
            if cp["status"] in ("done", "blocked"):
                with apply_lock:
                    publish_lanes_summary(root, lane, cp, [], "已完成本阶段目标" if cp["status"] == "done" else "遇到人工阻塞")
                state.update(status=cp["status"], summary=cp["summary"], stagnant=0, updated_at=core.now())
                core.write_json(state_path, state)
                auto.log_line(root, f"[泳道:{lid}] {cp['status']}：{cp['summary']}")
                return state
            state["stagnant"] = state.get("stagnant", 0) + 1
            state.update(status="continue", summary=cp["summary"], updated_at=core.now())
            core.write_json(state_path, state)
            if state["stagnant"] >= 3:
                state.update(status="stagnant", summary="连续 3 步无源码改动，停止本泳道空转", updated_at=core.now())
                core.write_json(state_path, state)
                auto.log_line(root, f"[泳道:{lid}] 连续 3 步无源码改动，停止空转")
                return state
            continue

        # Validate scope, syntax, and self-checks before acquiring apply_lock
        scope_err = None
        for fname in changed:
            if auto.protected(fname) or not any(fname == s or fname.startswith(s.rstrip("/") + "/") for s in lane["scopes"]):
                scope_err = f"改动越界：{fname}（仅允许 {lane['scopes']}）"
                break
        check_err = None
        if not scope_err:
            try:
                auto.format_checks(repo, changed)
            except (SyntaxError, ValueError, OSError) as exc:
                check_err = f"语法/格式检查失败：{exc}"
            if not check_err:
                checks_ok, reason = auto.evaluate_checks(cp["checks"])
                if not checks_ok:
                    check_err = reason

        if scope_err or check_err:
            reason = scope_err or check_err
            core.atomic(lane_dir / "RECOVERY.md", f"# 第 {step_num} 步未写回\n\n原因：{reason}\n\n{cp['progress']}\n")
            state["stagnant"] = state.get("stagnant", 0) + 1
            state.update(status="continue", error_kind="rejected", summary=reason, updated_at=core.now())
            core.write_json(state_path, state)
            auto.log_line(root, f"[泳道:{lid}] 拒绝写回：{reason}")
            if state["stagnant"] >= 3:
                state.update(status="error", summary=f"连续 3 步验证未通过：{reason}", updated_at=core.now())
                core.write_json(state_path, state)
                return state
            continue

        # Per-file non-blocking transactional apply
        with apply_lock:
            drift = [name for name in changed if auto.digest(auto.inside(root, name)) != baseline.get(name)]
            if drift:
                reason = f"目标文件在并发期间被其他程序修改：{', '.join(drift[:8])}"
                core.atomic(lane_dir / "RECOVERY.md", f"# 写回冲突\n\n{reason}\n")
                state.update(status="continue", error_kind="conflict", summary=reason, updated_at=core.now())
                core.write_json(state_path, state)
                auto.log_line(root, f"[泳道:{lid}] {reason}，下一新会话重新读取后继续")
                continue

            payload = {
                name: {
                    "expected": baseline.get(name),
                    "data": auto.inside(repo, name).read_bytes() if val is not None else None,
                }
                for name, val in changed.items()
            }
            tx_dir = step_dir / "transaction"
            auto.prepare_transaction(root, tx_dir, payload)
            auto.finish_transaction(root, tx_dir)
            for name, key in zip(core.DOCS, ("plan", "progress", "handoff")):
                core.atomic(lane_dir / name, cp[key] + "\n")
            (lane_dir / "RECOVERY.md").unlink(missing_ok=True)
            state.update(
                status=cp["status"],
                applied_steps=state.get("applied_steps", 0) + 1,
                stagnant=0,
                changed_files_total=state.get("changed_files_total", 0) + len(changed),
                summary=cp["summary"],
                error_kind=None,
                updated_at=core.now(),
            )
            core.write_json(state_path, state)
            publish_lanes_summary(root, lane, cp, list(changed), "已验证并写回")
            core.append_event(auto.base(root), {"event": "lane_applied", "lane": lid, "step": step_num, "files": list(changed)})
        auto.log_line(root, f"[泳道:{lid}] 第 {step_num} 步已写回 {len(changed)} 个文件：{cp['summary']}")

        if cp["status"] in ("done", "blocked"):
            return state
        auto.wait_interruptible(1.5, root, cancel)

    if stop_file.exists() or cancel.is_set():
        state.update(status="stopped", updated_at=core.now(), summary="收到停止请求，已保存交接")
    else:
        state.update(status="step_limit", updated_at=core.now(), summary=f"已达到单次最大步数 {args.max_steps}")
    core.write_json(state_path, state)
    return state


def run(root: Path, args) -> int:
    if not shutil.which(args.claude) or not shutil.which("git"):
        raise auto.Halt("需要 PATH 中存在 Claude Code 和 Git；请检查安装")
    if not 1 <= args.max_turns <= 60 or args.retries < 0:
        raise ValueError("单会话轮次必须在 1–60 之间，重试次数不能为负")
    all_lanes = load_lanes(root)
    selected_ids = {x.strip() for x in args.lanes.split(",") if x.strip()} if getattr(args, "lanes", "") else None
    active_lanes = [l for l in all_lanes if l["enabled"] and (selected_ids is None or l["id"] in selected_ids)]
    if not active_lanes:
        raise ValueError("没有可运行的启用泳道")
    validate_lanes(active_lanes)

    active_model = args.model or (auto.resolve_default_model(root) if args.claude == "claude" else None)
    active_effort = getattr(args, "effort", None) or auto.resolve_default_effort(root)
    if args.dry_run:
        print(f"多泳道并发预览：同时开启 {len(active_lanes)} 条独立开发泳道（单会话 {args.max_turns} 轮上限，每次完成即换新 UUID）")
        print(f"模型：{active_model or '沿用 CLI 默认'}；推理强度：{active_effort}")
        for l in active_lanes:
            print(f"  - [{l['id']}] {l['name']} | 目录：{', '.join(l['scopes'])}")
        print("仅预览，没有调用模型或写入业务文件。")
        return 0

    if active_model and not args.model:
        args.model = active_model
    args.effort = active_effort
    if args.claude == "claude":
        auto.check_magpie_proxy()

    lanes_base(root).mkdir(parents=True, exist_ok=True)
    with core.lock(core.runtime(root) / "runner.lock"):
        stop = core.runtime(root) / "STOP"
        stop.unlink(missing_ok=True)
        run_state_path = lanes_base(root) / "run_state.json"
        run_state = {"status": "running", "workers": len(active_lanes), "model": args.model or "", "effort": args.effort, "updated_at": core.now()}
        core.write_json(run_state_path, run_state)
        auto.log_line(root, f"[多泳道并发] 启动 {len(active_lanes)} 条独立功能泳道：{[l['id'] for l in active_lanes]}（模型={args.model or '默认'}，强度={args.effort}）")

        cancel = threading.Event()
        apply_lock = threading.Lock()
        state_lock = threading.Lock()
        results: dict[str, dict] = {}
        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=len(active_lanes)) as pool:
                futs = {pool.submit(run_lane_loop, root, l, args, cancel, apply_lock, state_lock): l["id"] for l in active_lanes}
                try:
                    for fut in concurrent.futures.as_completed(futs):
                        lid = futs[fut]
                        try:
                            results[lid] = fut.result()
                        except Exception as exc:
                            auto.log_line(root, f"[泳道:{lid}] 异常退出：{exc}")
                            results[lid] = {"lane_id": lid, "status": "error", "summary": str(exc)}
                except KeyboardInterrupt:
                    cancel.set()
                    core.atomic(stop, "用户中断多泳道并发\n")
                    raise
        except KeyboardInterrupt:
            run_state.update(status="stopped", updated_at=core.now())
            core.write_json(run_state_path, run_state)
            return 2

        all_done = bool(results) and all(r.get("status") == "done" for r in results.values())
        final_status = "done" if all_done else ("stopped" if stop.exists() else "finished")
        run_state.update(status=final_status, updated_at=core.now())
        core.write_json(run_state_path, run_state)
        auto.log_line(root, f"[多泳道并发] 运行结束：{final_status}")
        return 0 if all_done else 2


def main(argv=None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description="多泳道独立并发 Claude CLI 全自动开发")
    parser.add_argument("--max-turns", type=int, default=30)
    parser.add_argument("--max-steps", type=int, default=0, help="每条泳道最大连续步数（0=持续推进）")
    parser.add_argument("--timeout", type=int, default=1800)
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--claude", default="claude")
    parser.add_argument("--model")
    parser.add_argument("--effort", choices=auto.EFFORT_LEVELS, default=None)
    parser.add_argument("--lanes", default="", help="可选，逗号分隔指定要运行的泳道 ID")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    resolved = (root or Path(__file__).resolve().parents[2]).resolve()
    try:
        return run(resolved, args)
    except (auto.Halt, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"多泳道并发启动失败：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    raise SystemExit(main())
