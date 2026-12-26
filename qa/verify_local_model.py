"""Windows 本机 C01 复验。需要已构建的 PostgreSQL 资源和已安装且已启动的本机 Ollama。

python -B qa/verify_local_model.py             # 默认验证构建的 supervisor，合成三轮
python -B qa/verify_local_model.py --turns 2   # 合成两轮
python -B qa/verify_local_model.py --source --full  # 以当前 Python 运行源码，合成八轮
python -B qa/verify_local_model.py --model qwen3.5:9b  # 仅选已安装的 9b
python -B qa/test_verify_local_model.py        # 离线自测

仅使用已在 127.0.0.1:11434/v1 列出的 qwen3.5:4b 或 9b，默认 4b，不下载模型。
只读统计本轮临时库的评审采样和角色回退。采样观察数不含已接收但未观察到的指标。
临时账号的占位字符串通过产品接口保存，结束时删除。输出脱敏 JSON，退出 0 表示全部通过，
1 表示失败，2 表示有可核验原话但无可复评的弱项，不计为复评通过。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib
from contextlib import contextmanager
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "services/platform"
BUNDLE = PLATFORM / "packaging/dist/career-sim"
BASE = "http://127.0.0.1:11434/v1"
MODEL = "qwen3.5:4b"
MODELS = (MODEL, "qwen3.5:9b")
PROVIDER = "openai-compatible"
SLOTS = "/api/v1/me/model-connections"
sys.path.insert(0, str(ROOT / "qa/e2e_suite"))
from fixtures.ports import pick_free_ports  # noqa: E402
from tier4_real_world import (  # noqa: E402
    ApiClient, C01_EIGHT_TURN_ANSWERS, create_session, get_session, grant_consents,
    put_byok_slot, register_account, run_text_turn,
)
sys.path.pop(0)

SHORT = (
    "王经理您好，核心接口联调延误两天。我还没有核实影响范围，应该问题不大，先按原计划走吧。",
    "周五试用必须保留的核心流程有哪些？其他模块我觉得都能延期，具体时间以后再说。",
    "我会请同事今天确认接口清单，验收标准还没问。即使没有回复，我也先保证周五全部交付。",
)
DRAFT = (
    "王经理，已知核心接口联调延误两天，影响范围尚未核实。请您确认周五试用必需的流程和验收标准。"
    "建议先试用已验证的核心流程，其余模块待联调通过再交付；若必须一次验收，则需评估整体顺延。"
    "我负责今天十六点前发出逐项验证清单，未通过的项目不承诺上线，并立即请项目负责人协调，明早十点同步进展。"
)


class CheckFailed(Exception):
    """只允许固定分类和 HTTP 状态码。对外不输出响应正文和异常详情。"""


def check(condition, category):
    if not condition:
        raise CheckFailed(category)


def elapsed(start):
    return round(time.perf_counter() - start, 3)


@contextmanager
def timed(result, stage):
    start = time.perf_counter()
    try:
        yield
    except BaseException:
        result.setdefault("failedStage", stage)
        raise
    finally:
        result["seconds"][stage] = elapsed(start)


def read(c, path):
    status, _, data = c.request("GET", path)
    check(status == 200 and isinstance(data, dict), f"read_http_{status}")
    return data


@contextmanager
def isolated_platform(frozen, result):
    with tempfile.TemporaryDirectory(prefix="cs-local-qa-") as temp:
        data = Path(temp).resolve()
        with timed(result, "startup"):
            check(str(data).isascii(), "temporary_path_non_ascii")
            pg = data / "postgres"
            shutil.copytree(BUNDLE / "postgres", pg)
            env = {k: v for k, v in os.environ.items() if k.upper() in {
                "SYSTEMROOT", "WINDIR", "PATH", "PATHEXT", "COMSPEC", "PROGRAMFILES",
                "PROGRAMFILES(X86)", "PROGRAMDATA", "SYSTEMDRIVE", "NUMBER_OF_PROCESSORS",
                "PROCESSOR_ARCHITECTURE", "USERNAME", "USERDOMAIN", "COMPUTERNAME",
            }}
            for key in ("TEMP", "TMP", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA"):
                env[key] = str(data / "profile")
            (data / "profile").mkdir()
            instance = secrets.token_hex(16)
            env.update(
                CAREER_SIM_INSTANCE=instance, CAREER_SIM_DATA_DIR=str(data),
                PLATFORM_ENVIRONMENT="local", PLATFORM_PROVIDER_MODE="byok",
                PLATFORM_ALLOW_LOCAL_PROVIDER_URLS="true", PLATFORM_ASR_AUTO_DOWNLOAD="false",
                PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1", NO_PROXY="127.0.0.1,localhost",
            )
            api_port, pg_port = pick_free_ports(2)
            if frozen:
                cmd = [str(BUNDLE / "career-sim.exe")]
            else:
                env["PYTHONPATH"] = os.pathsep.join(str(PLATFORM / p) for p in ("src", ".deps"))
                cmd = [sys.executable, "-m", "career_sim"]
            cmd += ["supervisor", "--data-dir", str(data), "--pg-bin", str(pg / "bin"),
                    "--api-port", str(api_port), "--pg-port", str(pg_port)]
            proc = subprocess.Popen(
                cmd, cwd=BUNDLE if frozen else PLATFORM, env=env, stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW,
            )
        try:
            with timed(result, "ready"):
                deadline = time.monotonic() + 240
                runtime = data / "runtime.json"
                while not runtime.is_file():
                    code = proc.poll()
                    check(code is None, {81: "log_permission", 82: "log_busy",
                                         83: "log_unavailable"}.get(code, "supervisor_exited"))
                    check(time.monotonic() < deadline, "startup_timeout")
                    time.sleep(0.25)
                meta = json.loads(runtime.read_text("utf-8-sig"))
                check(meta["version"] == result["version"], "stale_platform")
                check(meta["instanceId"] == instance and meta["firstRun"] is True
                      and Path(meta["resolvedDataDir"]).resolve() == data
                      and meta["port"] == api_port and meta["pgPort"] == pg_port, "isolation_mismatch")
                c = ApiClient(f"http://127.0.0.1:{api_port}")
                code, headers, _ = c.request("GET", "/readyz")
                check(code == 200 and headers.get("x-career-instance") == instance, "instance_mismatch")
                result["freshIsolatedPlatform"] = True
            yield c, lambda sid: inspect_database(data, pg_port, sid, env)
        finally:
            with timed(result, "shutdown"):
                if proc.poll() is None:
                    try:
                        proc.stdin.write(b"shutdown\n")
                        proc.stdin.close()
                    except BrokenPipeError:
                        pass
                try:
                    exit_status = proc.wait(timeout=75)
                    if exit_status and not result.get("failedStage"):
                        raise CheckFailed("supervisor_shutdown")
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=15)
                    raise CheckFailed("shutdown_timeout") from None


def inspect_database(data: Path, port: int, sid: str, env: dict):
    """只允许此次已核验的 PostgreSQL。用副本内的 psql，不依赖系统数据库配置。"""
    check(re.fullmatch(r"cs-local-qa-[a-z0-9_-]+", data.name), "invalid_sandbox")
    # stdin 只传已校验的临时目录短名和 UUID。psql 不在命令行显示它们，亦不加载用户脚本。
    query = f"\\set sid {UUID(sid)}\n\\set folder {data.name}\n" + r"""
SELECT right(lower(replace(current_setting('data_directory'), chr(92), '/')),
             length(:'folder') + 8) = '/' || :'folder' || '/pgdata'
       AND current_database() = 'career_sim'
       AND current_setting('transaction_read_only') = 'on' AS isolated
\gset
\if :isolated
SELECT json_build_object(
    'samples', COALESCE((
        SELECT json_agg(json_build_array(a.slot, a.status, a.accepted_count,
                   (SELECT count(*) FROM jsonb_array_elements(a.parsed::jsonb->'accepted') AS entry
                    WHERE entry->>'status' = 'observed'), a.rejected_count)
                   ORDER BY CASE a.slot WHEN 'primary' THEN 1 WHEN 'resample' THEN 2 ELSE 3 END)
        FROM assessment_samples a JOIN assessment_snapshots s ON s.id = a.snapshot_id
        WHERE s.session_id = :'sid'::uuid
    ), '[]'::json),
    'fallbacks', COALESCE((
        SELECT json_agg(json_build_array(t.ordinal, t.phase_code, split_part(j.result->>'reason', ':', 1))
                        ORDER BY t.ordinal)
        FROM turns t JOIN jobs j ON j.target_id = t.session_id AND j.logical_key = 'turn:' || t.id::text
        WHERE t.session_id = :'sid'::uuid AND j.target_kind = 'training_session'
          AND j.job_type = 'training.actor_turn' AND j.result->>'degraded' = 'true'
    ), '[]'::json)
);
\endif
"""
    proc = subprocess.run(
        [str(data / "postgres/bin/psql.exe"), "--no-password", "--no-psqlrc", "--quiet",
         "--tuples-only", "--no-align", "--set", "ON_ERROR_STOP=1", "--host", "127.0.0.1",
         "--port", str(port), "--username", "postgres", "--dbname", "career_sim"],
        cwd=data, input=query, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, encoding="utf-8",
        timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={**env, "PGOPTIONS": "-c default_transaction_read_only=on -c statement_timeout=3000",
             "PGCONNECT_TIMEOUT": "3", "PGCLIENTENCODING": "UTF8", "PGSSLMODE": "disable",
             "PGGSSENCMODE": "disable", "PGPASSFILE": str(data / "profile/no-passfile")},
    )
    check(proc.returncode == 0 and proc.stdout.strip(), "diagnostics_unavailable")
    return json.loads(proc.stdout)


FALLBACK_REASONS = {
    "repeated_question", "unprovided_detail", "missing_disclosure", "controlled_question_changed",
    "question_after_limit", "empty_reply", "reply_too_long", "suspected_leak", "forbidden_content",
    "markup_not_allowed", "impersonation", "probe_key_malformed", "probe_key_not_allowed",
    "provider_error", "PROVIDER_TIMEOUT", "PROVIDER_INVALID_OUTPUT", "PROVIDER_SUSPECTED_LEAK",
}


def capture_diagnostics(inspect, sid, result):
    """诊断是附加信息，失败时绝不重派评审、改变业务判断或打印错误原文。"""
    try:
        raw = inspect(sid)
        samples, fallbacks = [], []
        for slot, status, accepted, observed, rejected in raw["samples"]:
            check(all(type(n) is int and n >= 0 for n in (accepted, observed, rejected))
                  and observed <= accepted, "invalid_counts")
            samples.append({
                "slot": slot if slot in ("primary", "resample", "adjudicate") else "unknown",
                "status": status if status in ("pending", "failed", "rejected", "succeeded") else "unknown",
                "accepted": accepted, "observed": observed, "rejected": rejected,
            })
        for turn, phase, reason in raw["fallbacks"]:
            check(type(turn) is int and 1 <= turn <= result["turns"], "invalid_ordinal")
            fallbacks.append({
                "turn": turn,
                "phase": phase if phase in ("impact_ack", "deadline_probe", "options_compare", "next_update") else "unknown",
                "reason": reason if reason in FALLBACK_REASONS else "other",
            })
        result.update(samples=samples, actorFallbacks=fallbacks, diagnostics="available")
    except (CheckFailed, OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        result["diagnostics"] = "unavailable"


def explain_score(report, result):
    """按已发布报告解释综合分缺失。提前提交标志仅供对照，不独立决定是否计分。"""
    coverage = report.get("coverage", {})
    dimensions = report.get("dimensions", [])
    scored = sum(d.get("score") is not None for d in dimensions)
    reasons = {}
    for criterion in report["criteria"]:
        if criterion.get("status") != "not_observed":
            continue
        reason = criterion.get("notObservedReason")
        if reason not in ("no_opportunity", "no_valid_evidence", "rater_disagreement",
                          "not_applicable", "modality_unavailable"):
            reason = "other"
        reasons[reason] = reasons.get(reason, 0) + 1
    if result["overallScore"] is not None:
        reason = "scored"
    elif result["quality"] == "insufficient":
        reason = "no_scored_dimensions"
    elif result["quality"] == "partial":
        reason = "incomplete_dimensions"
    else:
        reason = "unknown"
    result.update(scoreReason=reason, scoredDimensions=scored, totalDimensions=len(dimensions),
                  unobservedReasons=reasons, earlyCoverageGap=coverage.get("insufficientCoverage") is True)
    required, seen = coverage.get("requiredCriteria"), coverage.get("requiredObservedCriteria")
    if type(required) is int and type(seen) is int and 0 <= seen <= required:
        result["requiredMissing"] = required - seen


def cleanup(c, model):
    # 只移除新账号中本轮配置的占位槽位。若网络中断，先回读现状，不盲目重复删除。
    for attempt in range(3):
        if attempt:
            time.sleep(0.4)
        try:
            slots = read(c, SLOTS)["slots"]
            for slot in ("judge", "actor"):
                obj = slots[slot]
                if obj is None:
                    continue
                check(obj["baseUrl"] == BASE and obj["modelId"] == model, "unexpected_slot")
                c.write("DELETE", f"{SLOTS}/{slot}", if_match=obj["revision"],
                        idempotency_key=c.new_key(), csrf_token=c.csrf())
            if not any(read(c, SLOTS)["slots"].values()):
                return
        except (OSError, RuntimeError):
            continue
    raise CheckFailed("slot_cleanup")


def published_report(c, path, revision):
    status, _, _ = c.write("POST", f"{path}/submit", if_match=revision,
                           idempotency_key=c.new_key(), csrf_token=c.csrf())
    check(status == 202, f"submit_http_{status}")
    deadline = time.monotonic() + 600
    while time.monotonic() < deadline:
        status, _, body = c.request("GET", f"{path}/report")
        if status == 200:
            return body
        check(status == 409, f"report_http_{status}")
        issues = {i.get("issue") for i in body.get("details", [])}
        check("SCORE_FAILED" not in issues and body.get("retryable") is True, "score_failed")
        time.sleep(0.5)
    raise CheckFailed("score_timeout")


def verify_evidence(report, answers, result):
    observed = refs = 0
    cited = set()
    targets = []
    for criterion in report["criteria"]:
        evidence = criterion.get("evidence") or []
        if criterion["status"] != "observed":
            check(not evidence, "unexpected_evidence")
            continue
        observed += 1
        check(bool(evidence), "missing_evidence")
        for ref in evidence:
            answer = answers.get(ref["utteranceId"])
            check(answer is not None, "wrong_utterance")
            segments = [s["text"] for s in answer["segments"] if s["segmentId"] == ref["segmentId"]]
            check(len(segments) == 1 and segments[0] in answer["text"], "wrong_segment")
            quote, start, end = ref["quote"], ref["startCp"], ref["endCp"]
            check(quote and 0 <= start < end <= len(segments[0]) and segments[0][start:end] == quote
                  and segments[0].find(quote) == segments[0].rfind(quote), "unverified_quote")
            refs += 1
            cited.add(ref["utteranceId"])
            if criterion.get("level") in (1, 2, 3) and (criterion.get("action") or "").strip():
                targets.append((criterion["level"], criterion["code"], ref["utteranceId"]))
    result.update(observedCriteria=observed, verifiedCitations=refs, citedTurns=len(cited))
    check(refs > 0, "no_verified_quotes")
    # 同级保持报告顺序，与后端对同一轮次的目标选择一致。
    return min(targets, key=lambda row: row[0], default=None)


def rewrite(c, report_path, target, result, model):
    _, code, utterance = target
    path = report_path + "/rewrite-review"
    plan = read(c, path)
    check(plan["provider"] == PROVIDER and plan["modelId"] == model
          and plan["serviceOrigin"] == BASE.removesuffix("/v1")
          and re.fullmatch(r"[a-f0-9]{64}", plan["planId"]), "rewrite_plan_mismatch")
    payload = {"planId": plan["planId"], "utteranceId": utterance, "criterionCode": code,
               "draft": DRAFT, "confirmCost": True}
    status, _, feedback = c.write("POST", path, payload, idempotency_key=c.new_key(),
                                  csrf_token=c.csrf(), timeout=210)
    result["rewriteHttp"] = status
    check(status == 200, f"rewrite_http_{status}")
    check(feedback["provider"] == PROVIDER and feedback["modelId"] == model
          and feedback["criterionCode"] == code and feedback["finding"].strip()
          and feedback["action"].strip() and "level" not in feedback and "overallScore" not in feedback,
          "rewrite_feedback_mismatch")
    if feedback["status"] == "not_observed":
        result["rewrite"] = "not_observed"
        raise CheckFailed("rewrite_no_verified_quote")
    quote = feedback.get("quote")
    check(feedback["status"] == "observed" and quote and quote in DRAFT, "rewrite_unverified_quote")
    result.update(rewrite="verified", rewriteModelMatched=True, rewriteDraftQuoteVerified=True)


def journey(c, texts, result, model, inspect):
    with timed(result, "scenario"):
        release = next(x["releaseId"] for x in read(c, "/api/v1/scenarios?limit=50")["items"]
                       if x["scenarioStableKey"] == "c01")
        state = create_session(c, "c01", release, controlled_mode=False)
        sid = state["sessionId"]
        path = f"/api/v1/sessions/{sid}"
    try:
        exercise(c, texts, state, path, result, model)
    except CheckFailed as exc:
        if str(exc) in ("score_failed", "score_timeout"):
            result["scoreReason"] = str(exc)
        raise
    finally:
        with timed(result, "inspect"):
            capture_diagnostics(inspect, sid, result)


def exercise(c, texts, state, path, result, model):
    sid = state["sessionId"]
    answers = {}
    for i, text in enumerate(texts, 1):
        with timed(result, f"turn{i}"):
            question = state["nextQuestion"]["text"]
            detail, revision = run_text_turn(c, sid, text, revision=state["revision"], timeout=240)
            check(detail["state"] == "COMPLETE", "turn_failed")
            state = get_session(c, sid)
            turn = state["recentTurns"][-1]
            check(turn["ordinal"] == i and state["revision"] == revision and question
                  and question == detail["question"]["text"] == turn["question"]["text"], "wrong_turn")
            answer = turn["studentAnswer"]
            check(answer["text"] == text and answer["confirmedAt"] and answer["source"] == "typed",
                  "answer_mismatch")
            answers[answer["utteranceId"]] = answer
            reply = turn.get("roleReply") or {}
            check((reply.get("text") or "").strip(), "empty_reply")
            source = turn.get("actorSource")
            real = source == PROVIDER and turn.get("actorModelId") == model and reply.get("source") == "role_model"
            fallback = source if source in {"mock", "script_fallback"} else "mismatch"
            result["actors"].append("verified" if real else fallback)
    with timed(result, "report"):
        report = published_report(c, path, state["revision"])
        generated = report["generatedBy"]

        def generated_ok(slot):
            return (generated.get(slot + "Provider") == PROVIDER
                    and generated.get(slot + "ModelId") == model)

        result.update(reportActorMatched=generated_ok("actor"), reportJudgeMatched=generated_ok("judge"),
                      noScriptFallback=report["comparisonKey"]["scriptFallbackUsed"] is False)
        quality = report["quality"]
        check(quality in {"complete", "partial", "insufficient"}, "unknown_quality")
        score = report.get("overallScore")
        check(score is None or (type(score) in {int, float} and 0 <= score <= 100), "score_invalid")
        result.update(quality=quality, overallScore=score)
        explain_score(report, result)
        check(result["reportJudgeMatched"], "judge_mismatch")
        target = verify_evidence(report, answers, result)
    if target:
        try:
            with timed(result, "rewrite"):
                rewrite(c, path + "/report", target, result, model)
        finally:
            with timed(result, "recheck"):
                after = read(c, path + "/report")
                result.update(originalScoreUnchanged=after.get("overallScore") == score,
                              originalReportUnchanged=after == report)
                check(after == report, "report_changed")
    else:
        result["rewrite"] = "no_eligible_target"
    check(result["actors"] == ["verified"] * len(texts) and result["reportActorMatched"]
          and result["noScriptFallback"], "actor_fallback_or_mismatch")


def project_version():
    with (PLATFORM / "pyproject.toml").open("rb") as source:
        version = tomllib.load(source)["project"]["version"]
    check(isinstance(version, str) and re.fullmatch(r"\d+\.\d+\.\d+", version), "invalid_version")
    return version


def require_local_model(model):
    # 直连回环地址，不跟随重定向，不读取环境代理。
    client = ApiClient(BASE.removesuffix("/v1"))
    status, _, payload = client.request("GET", "/v1/models", timeout=5)
    check(status == 200 and isinstance(payload, dict), "model_list_unavailable")
    check(any(isinstance(row, dict) and row.get("id") == model for row in payload.get("data", [])),
          "model_not_installed")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", action="store_true", help="用当前 Python 运行源码，默认使用构建产物")
    parser.add_argument("--model", choices=MODELS, default=MODEL, help="选择已有的本地模型，默认 qwen3.5:4b")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--turns", type=int, choices=(2, 3), default=3)
    group.add_argument("--full", action="store_true")
    args = parser.parse_args(argv)
    texts = C01_EIGHT_TURN_ANSWERS if args.full else SHORT[:args.turns]
    mode = "source" if args.source else "frozen"
    result = dict(mode=mode, synthetic=True, localOnly=True, turns=len(texts), rewrite="not_run",
                  actors=[], seconds={}, passed=False, slotsRemoved=False, diagnostics="not_run",
                  modelSize=args.model.split(":")[1], scoreReason="report_not_available")
    start = time.perf_counter()
    try:
        check(__debug__, "assertions_required")
        with timed(result, "preflight"):
            check(sys.platform == "win32", "windows_required")
            result["version"] = project_version()
            require_local_model(args.model)
        with isolated_platform(not args.source, result) as (c, inspect):
            with timed(result, "newAccount"):
                register_account(c, prefix="qa_local", password="Qa!" + secrets.token_hex(12))
                grant_consents(c, "training_notice", "text_egress")
                check(not any(read(c, SLOTS)["slots"].values()), "unexpected_existing_slot")
            try:
                with timed(result, "modelSettings"):
                    for slot in ("actor", "judge"):
                        info = put_byok_slot(c, slot, protocol="chat_completions", base_url=BASE,
                                             model_id=args.model, api_key="local-only-placeholder")
                        check(info["slot"] == slot and info["hasKey"] and info["baseUrl"] == BASE
                              and info["modelId"] == args.model, "model_settings_mismatch")
                journey(c, texts, result, args.model, inspect)
            finally:
                with timed(result, "cleanup"):
                    cleanup(c, args.model)
                    result["slotsRemoved"] = True
        result["passed"] = result["rewrite"] == "verified"
    except CheckFailed as exc:
        result["failure"] = str(exc)
    except (Exception, KeyboardInterrupt) as exc:
        result["failure"] = type(exc).__name__
    finally:
        result["seconds"]["total"] = elapsed(start)
        safe = json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False)
        print(safe, flush=True)
    if result["passed"]:
        return 0
    return 2 if "failure" not in result and result["rewrite"] == "no_eligible_target" else 1


if __name__ == "__main__":
    raise SystemExit(main())
