"""Validate and summarize locally exported pilot forms. Python 3.10+, standard library only."""
from __future__ import annotations

import argparse
from datetime import date
import hashlib
import json
from pathlib import Path
import re


LEGACY = "pilot-feedback/1"
PREVIOUS = "pilot-feedback/2"
PRACTICE = "pilot-feedback/3"
PATCH = "pilot-feedback/4"
COMPARISON = "pilot-feedback/5"
GROWTH = "pilot-feedback/6"
SCHEMA = "pilot-feedback/7"
BUILD_SCHEMA = {
    **dict.fromkeys(("0.4.0", "0.4.1", "0.4.2", "0.4.3"), PREVIOUS),
    "0.5.0": PRACTICE, "0.5.1": PATCH,
    **dict.fromkeys(("0.5.2", "0.5.3", "0.5.4", "0.5.5", "0.5.6", "0.5.7", "0.5.8", "0.5.9"), COMPARISON),
    **dict.fromkeys(("0.6.0", "0.6.1", "0.6.2", "0.6.3"), GROWTH),
    **dict.fromkeys(("0.6.4", "0.6.5", "0.6.6", "0.6.7", "0.6.8", "0.6.9", "0.7.0", "0.7.1", "0.7.2"), SCHEMA),
}
BUILDS = tuple(BUILD_SCHEMA)
# Keep these closed vocabularies in sync with the standalone HTML (checked by unittest).
OPTIONS = {
    "windows": ("win10-21h2", "win10-22h2", "win11-21h2", "win11-22h2", "win11-23h2", "win11-24h2", "win11-25h2", "win11-26h1", "other"),
    "username": ("latin", "han", "other"),
    "path": ("spaced", "plain"),
    "machine": ("independent", "other"),
    "actorSource": ("chatgpt-plan", "openai-compatible", "mock", "script", "unknown"),
    "judgeSource": ("chatgpt-plan", "openai-compatible", "mock", "unknown"),
    "mic": ("real", "synthetic"),
}
DEEPSEEK_MODELS = ("deepseek-flash", "deepseek-v4-pro", "deepseek-v4-flash")
MODELS = (
    "gpt-6.1-sol", "gpt-6.1", "gpt-6", "gpt-5.5", "gpt-5.4", "gpt-5.4-mini", "gpt-5.4-nano", "gpt-5.3-codex",
    "gpt-5.2", "gpt-5.2-codex", "gpt-5.1", "gpt-5", "gpt-5-mini", "gpt-5-nano", "gpt-4.1", "gpt-4.1-mini",
    "gpt-4o", "gpt-4o-mini", "o3", "o4-mini", *DEEPSEEK_MODELS, "deepseek-chat", "deepseek-reasoner", "qwen-plus", "qwen-max",
)
MODEL_FIELDS = ("selectedModel", "actorModel", "judgeModel")
EXTERNAL = ("chatgpt-plan", "openai-compatible")
REWRITE_SOURCE = {
    "chatgpt-plan": "真实 ChatGPT 订阅", "openai-compatible": "真实兼容 API",
    "local": "仅本地自检", "mock": "模拟接口", "unknown": "来源未核实",
}
CHECKS = {
    # 安装环境与恢复
    "checksum": "安装包摘要与随包清单一致",
    "wizard": "实际走完安装向导及权限确认",
    "shortcut": "通过快捷方式启动成功",
    "service": "组件准备、本地服务启动均正常",
    "upgrade": "旧版升级完成",
    "history": "升级后可打开原历史报告",
    "reinstall": "独立数据上卸载重装后可练习",
    "supervisor": "故障时另存已脱敏的 supervisor 日志",
    "postgres": "故障时另存已脱敏的 postgres 日志",
    # 官方授权与模型来源
    "login": "本人完成官方登录",
    "grant": "显示已获套餐授权",
    "enable": "主动启用所选套餐模型",
    "selftest": "自愿确认额度后，连接自检返回 OK",
    "actor": "首轮收到真实模型回复并核对型号",
    "judge": "同次报告使用真实评审并核对型号",
    "logout": "完成评估后退出授权并核实状态",
    # 追问、点评与成长
    "grounded": "追问承接首答，未捏造经历",
    "citation": "评语引用与对应轮次原文一致",
    "advice": "改写建议能对应实际问题",
    "recent": "训练中心能打开最近报告",
    "sameGroup": "同组两次外部评审可对照",
    "differentGroup": "不同组或模拟记录不混入对照",
    # 岗位材料与漏判
    "txt": "TXT 导入及依据正确",
    "md": "Markdown 导入及依据正确",
    "docx": "DOCX 导入及依据正确",
    "pdf": "文字版 PDF 导入及依据正确",
    "unmatched": "未匹配要求没有捏造简历依据",
    "jobs": "更换岗位后复核识别与漏判",
    # 真实语音与最终作答
    "quiet": "安静环境识别可用",
    "noise": "背景音下识别可用",
    "pause": "长停顿时停录符合开关设置",
    "accent": "不同口音样本可识别",
    "preview": "本机字幕随讲话更新，停录时清除",
    "playback": "录音试听完整",
    "edit": "转写后可修订文字",
    "sent": "最终发出的文字和确认稿一致",
}
START_CHECKS = ("checksum", "wizard", "shortcut", "service")
PRACTICE_CHECKS = {
    "rewriteLocal": "本地改写及取消确认均未外发，受控练习无复评入口",
    "rewriteConsent": "核对题面、接收方、型号和费用后主动确认，仅发送一次",
    "rewriteEvidence": "引文能在本轮新稿中定位，反馈只针对所选指标",
    "rewriteMissing": "证据不足时未编造引文或判为零分",
    "rewriteUnscored": "重写后反馈清除，原分和成长记录不变",
    "weakEvidence": "本地明确低表现有原话和建议，未观察到不计低分",
    "weakCorrection": "没有误判反问或转述，补充明确安排后采用新依据",
    "rotation": "同一指标优先未练日常题，完成后按练习记录轮换",
}
PATCH_CHECKS = {
    "summaryPrivacy": "启动失败摘要只含固定分类和版本，不含原文或路径",
    "openingEvidence": "首轮引文指向实际结论，后续追问不回填首轮表现",
    "personalAction": "仅旁观他人操作时不会认定本人执行",
    "teamAttribution": "本人直接操作优先于团队数字，团队成果会核对分工",
}
COMPARISON_FIELDS = {
    "quoteRelation": ("同一指标的两处引文", {"changed": "引文不同", "same": "引文相同", "missing": "缺少一侧引文"}),
    "fallbackAt": ("首次出现预设话术", {"none": "未遇到", "first": "首轮", "later": "后续轮次", "unknown": "来源不明"}),
    "judgeConflict": ("报告提示评审分歧", {"seen": "明确提示", "none": "未遇到", "unknown": "无法判断"}),
}
REPORT_FIELDS = {
    "reportRoute": ("同份报告的对话与评审来源", {
        "deepseek": "两处均明确标出 DeepSeek API", "chatgpt": "两处均明确标出 ChatGPT 订阅",
        "compatible": "仅显示兼容接口", "mixed": "来源不同或出现预设话术",
        "mock": "两处均为模拟", "unknown": "无法核对",
    }),
}
OBSERVATIONS = COMPARISON_FIELDS | REPORT_FIELDS
REPORT_CHECKS = {
    "routeVerified": "逐轮角色回复和最终报告的来源均能核对，未用设置页推断",
    "readAloud": "在 Windows 上听完一条角色回复，内容完整且没有读出格式标记",
}
COMPARISON_CHECKS = {
    "pairedQuotes": "原答和新稿对照同一指标，两边引文均能定位到各自的上下文",
    "fallbackIsolation": "预设话术标明来源，作答仍可回看，本次不计入正常成长对比",
    "disagreementAbstention": "评审分歧未解决时，该指标说明原因并保留未评分状态",
    "vagueContrast": "同题对照中，空泛回答显示证据不足，明确低表现能定位到具体行为",
}
GROWTH_CHECKS = {
    "pairedGrade": "两次所选指标及等级与各自的报告一致，未定级未当作零分",
    "pairedTurn": "引文、轮次、角色回应和评语逐一对应各自的记录",
    "pairedDraft": "可改写最近一次所选轮次，原报告和分数不变",
    "pairedReset": "切换对照或收起后原话与草稿未串到另一项",
}
ALL_CHECKS = CHECKS | PRACTICE_CHECKS | PATCH_CHECKS | COMPARISON_CHECKS | GROWTH_CHECKS | REPORT_CHECKS
REVIEW_CHECKS = ("rewriteConsent", "rewriteEvidence", "rewriteUnscored")
MODEL_CHECKS = ("login", "grant", "enable", "selftest", "actor", "judge", "logout")
MIC_CHECKS = ("quiet", "noise", "pause", "accent", "preview", "playback", "edit", "sent")
CONTEXT = {
    "latin": "独立首装 · 英文用户名", "han": "独立首装 · 含中文用户名",
    "spaced": "独立首装 · 带空格路径", "msiReopen": "Windows MSI 首装、首启并正常重开",
    "upgrade": "同次升级并保留历史报告", "subscription": "同次官方订阅全链路",
    "deepseek": "同次报告标明对话和评审均为 DeepSeek API",
    "dictation": "同次实麦转写、修订及发送", "growth": "同组外部评审成长对照",
    "rewrite": "同次真实新稿复评、主动确认及引文核验",
}
TASKS = {
    "first": ("安装后首次启动", {"exit1": "本地服务提前退出，退出码 1", "no-window": "没有出现主窗口", "crash": "打开后闪退", "no-catalog": "启动后无法进入任务库"}),
    "reopen": ("退出后重新打开", {"still-running": "退出后无法再次启动", "service": "再次提示服务失败", "lost": "原有记录不可见"}),
    "home": ("训练中心", {"missing-entry": "找不到任务入口", "resume": "无法继续原练习", "stale": "练习进度未更新"}),
    "career": ("岗位匹配", {"mismatch": "要求与依据不对应", "no-match": "示例未识别到要求", "switch": "切换要求后内容混淆"}),
    "drill": ("两轮岗位演练", {"fixed": "追问与首答无关", "feedback": "缺少逐项对照", "leak": "标准任务带入演练资料"}),
    "deep": ("面试深度追问", {"generic": "追问没有承接具体细节", "repeat": "同一问题反复出现", "source": "回答来源不清楚", "invented": "追问捏造了未提过的经历"}),
    "draft": ("保留草稿与结束", {"discarded": "草稿无提示丢失", "early": "回答未完成就交卷", "double": "回答或交卷重复"}),
    "assessment": ("评估报告", {"no-report": "报告未生成", "wrong-source": "评估来源不清楚", "no-evidence": "点评与原文不对应"}),
    "review": ("逐轮复盘与改写", {"wrong-turn": "切换轮次后问答错位", "no-diff": "未正确标注改动", "changed-score": "改写影响了原报告"}),
    "voice": ("录音与静音停录", {"no-meter": "音量没有变化", "stop": "停录时机不对", "auto-sent": "未经确认就上传或发送"}),
    "captions": ("本机实时字幕", {"no-caption": "有声但未出现字幕", "survived": "停录后仍显示字幕", "background": "切到后台仍在采集"}),
}
COMMON = {"unavailable": "缺少必要条件", "stuck": "卡住或无响应", "unclear": "提示难以理解", "other": "其他现象"}
INSTALL = {"msi-clean": "MSI 首装", "msi-upgrade": "MSI 升级", "exe-clean": "EXE 首装", "exe-upgrade": "EXE 升级",
           "exe": "旧表 EXE 安装", "existing": "已安装环境", "other": "其他或不确定"}
STATUS = {"untested": "未测", "pass": "通过", "issue": "异常", "blocked": "阻塞"}
RETRY = {"not-retried": "未重试", "repeated": "重试仍出现", "recovered": "重试后恢复"}
RECORD = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


class Invalid(ValueError):
    """Messages are fixed labels. Never copy arbitrary submitted text into output."""


def require(ok: bool, message: str) -> None:
    if not ok:
        raise Invalid(message)


def unique_keys(pairs: list) -> dict:
    obj = dict(pairs)
    require(len(pairs) == len(obj), "JSON 含重复字段")
    return obj


def empty_evidence(build: str | None = None) -> dict:
    schema = BUILD_SCHEMA.get(build)
    practice = schema in (PRACTICE, PATCH, COMPARISON, GROWTH, SCHEMA)
    checks = CHECKS.copy()
    if practice:
        checks.update(PRACTICE_CHECKS)
    if schema in (PATCH, COMPARISON, GROWTH, SCHEMA):
        checks.update(PATCH_CHECKS)
    if schema in (COMPARISON, GROWTH, SCHEMA):
        checks.update(COMPARISON_CHECKS)
    if schema in (GROWTH, SCHEMA):
        checks.update(GROWTH_CHECKS)
    if schema == SCHEMA:
        checks.update(REPORT_CHECKS)
    return {
        "date": None, "catalogConfirmed": False,
        **dict.fromkeys((*OPTIONS, *MODEL_FIELDS), "untested"),
        **({"rewriteSource": "untested"} if practice else {}),
        **(dict.fromkeys(REPORT_FIELDS, "untested") if schema == SCHEMA else {}),
        **(dict.fromkeys(COMPARISON_FIELDS, "untested") if schema in (COMPARISON, GROWTH, SCHEMA) else {}),
        "checks": dict.fromkeys(checks, "untested"),
    }


def validate_evidence(data: dict) -> None:
    ev = data["evidence"]
    expected = empty_evidence(data["build"])
    require(isinstance(ev, dict) and ev.keys() == expected.keys(), "分项字段不符")
    day = ev["date"]
    if day is not None:
        require(isinstance(day, str) and bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", day)), "日期格式不符")
        try:
            date.fromisoformat(day)
        except ValueError:
            raise Invalid("检查日期不存在") from None
    first = data["tasks"]["first"]["status"]
    require(ev["catalogConfirmed"] is (first == "pass"), "首启通过须确认首次即可进入任务库")
    require(first != "pass" or data["install"] != "existing", "已安装环境不能验证首次启动")
    for key, choices in OPTIONS.items():
        if key == "machine" and ev[key] == "original":  # 兼容旧表，保留原值用于核验摘要。
            continue
        require(ev[key] in ("untested", *choices), "环境或来源选项不符")
    if "rewriteSource" in ev:
        require(ev["rewriteSource"] in ("untested", *REWRITE_SOURCE), "复评来源不符")
    for key, (_, choices) in OBSERVATIONS.items():
        if key in ev:
            require(ev[key] in ("untested", *choices), "来源、引文、话术或分歧选项不符")
    for key in MODEL_FIELDS:
        require(ev[key] in ("untested", "other", *MODELS), "型号选项不符")
    checks = ev["checks"]
    require(isinstance(checks, dict) and checks.keys() == expected["checks"].keys(), "验收分项缺失或多余")
    require(all(isinstance(s, str) and s in STATUS for s in checks.values()), "分项状态不符")
    for role in ("actor", "judge"):
        external = ev[role + "Source"] in EXTERNAL
        model = ev[role + "Model"]
        require(external or model == "untested", "模拟或未知来源不能指定外部型号")
        require(checks[role] != "pass" or (external and model in MODELS), "真实联调缺少已核实的外部来源或型号")


def load(path: Path) -> dict:
    require(path.is_file(), "找不到文件")
    with path.open("rb") as stream:
        raw = stream.read(65537)
    require(len(raw) <= 65536, "文件超过 64 KiB")
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys)
    fields = {"schema", "record", "build", "purpose", "install", "tasks", "ease", "sha256"}
    require(isinstance(data, dict), "表单字段不符")
    if data.get("schema") in (PREVIOUS, PRACTICE, PATCH, COMPARISON, GROWTH, SCHEMA):
        fields.add("evidence")
    require(set(data) == fields, "表单字段不符")
    require(isinstance(data["build"], str) and data["build"] in BUILD_SCHEMA and
            ((data["schema"] == LEGACY and data["build"] == "0.4.0") or
             data["schema"] == BUILD_SCHEMA[data["build"]]), "表单或候选版本不符")
    require(isinstance(data["record"], str) and bool(RECORD.fullmatch(data["record"])), "记录号不符")
    require(data["purpose"] in ("trial", "rehearsal"), "记录性质不符")
    require(isinstance(data["install"], str) and data["install"] in INSTALL, "安装方式不符")
    if data["schema"] != LEGACY:
        require(data["install"] != "exe", "新版表单需区分 EXE 首装或升级")
    else:
        require(data["install"] not in ("exe-clean", "exe-upgrade"), "旧表安装方式不符")
    ease = data["ease"]
    require(ease is None or (type(ease) is int and 1 <= ease <= 5), "易用性选项不符")
    tasks = data["tasks"]
    require(isinstance(tasks, dict) and tasks.keys() == TASKS.keys(), "检查项缺失或多余")
    for key, row in tasks.items():
        require(isinstance(row, dict) and set(row) == {"status", "problem", "retry"}, "检查项字段不符")
        status, problem, retry = row["status"], row["problem"], row["retry"]
        require(isinstance(status, str) and status in STATUS, "检查状态不符")
        if status in ("issue", "blocked"):
            require(isinstance(problem, str) and (problem in COMMON or problem in TASKS[key][1]), "问题选项不符")
            require(data["schema"] != LEGACY or problem not in ("no-catalog", "invented"), "旧表问题选项不符")
            require(isinstance(retry, str) and retry in RETRY, "重试选项不符")
        else:
            require(problem is None and retry is None, "未测或通过项含问题描述")
    if data["schema"] != LEGACY:
        validate_evidence(data)
    detailed = data.get("evidence", {}).get("checks", {})
    require(any(row["status"] != "untested" for row in tasks.values()) or
            any(s != "untested" for s in detailed.values()), "没有记录任何检查项")
    digest = data.pop("sha256")
    body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")
    require(digest == hashlib.sha256(body).hexdigest(), "内容摘要不匹配")
    return {**data, "sha256": digest}


def empty_group(build: str | None) -> dict:
    evidence = empty_evidence(build)
    return {
        "records": 0, "install": dict.fromkeys(INSTALL, 0),
        "ease": dict.fromkeys(("1", "2", "3", "4", "5", "unrated"), 0),
        "tasks": {key: {**dict.fromkeys(STATUS, 0), "problems": {}} for key in TASKS},
        "checks": {key: dict.fromkeys(STATUS, 0) for key in evidence["checks"]},
        "legacyRecords": 0, "legacyFirstPass": 0, "undated": 0,
        "profiles": {key: {} for key in evidence if key not in ("date", "catalogConfirmed", "checks")},
        "startup": {key: dict.fromkeys(STATUS, 0) for key in INSTALL},
        "startupProfiles": {}, "modelPairs": {},
    }


def add_record(group: dict, data: dict) -> None:
    group["records"] += 1
    group["install"][data["install"]] += 1
    group["ease"][str(data["ease"] or "unrated")] += 1
    legacy = data["schema"] == LEGACY
    ev = data.get("evidence") or empty_evidence()
    if ev["machine"] == "original":
        ev = {**ev, "machine": "other"}
    group["legacyRecords"] += int(legacy)
    group["undated"] += int(not ev["date"])
    for key, counts in group["profiles"].items():
        counts[ev[key]] = counts.get(ev[key], 0) + 1
    for key, status in ev["checks"].items():
        group["checks"][key][status] += 1
    pair = " / ".join(ev[k] for k in ("actorSource", "actorModel", "judgeSource", "judgeModel"))
    group["modelPairs"][pair] = group["modelPairs"].get(pair, 0) + 1
    for key, item in data["tasks"].items():
        row = group["tasks"][key]
        status = item["status"]
        if key == "first":
            if legacy and status == "pass":
                group["legacyFirstPass"] += 1
                status = "untested"
            group["startup"][data["install"]][status] += 1
            profile = " / ".join((data["install"], ev["windows"], ev["username"], ev["path"], ev["machine"]))
            group["startupProfiles"].setdefault(profile, dict.fromkeys(STATUS, 0))[status] += 1
        row[status] += 1
        if item["problem"]:
            issue = row["problems"].setdefault(item["problem"], dict.fromkeys(RETRY, 0))
            issue[item["retry"]] += 1


def count_evidence(result: dict, data: dict) -> None:
    # Never combine identity, model sources, settings or device conditions from separate attempts.
    if data["purpose"] != "trial":
        return
    ev = data.get("evidence") or empty_evidence()
    checks = ev["checks"]
    tasks = data["tasks"]
    if any(tasks[k]["status"] in ("issue", "blocked") for k in ("first", "reopen")):
        result["missingFaultLogs"] += int(checks["supervisor"] != "pass" or checks["postgres"] != "pass")
    if not ev["date"]:
        return
    real_mic = ev["mic"] == "real"
    external_judge = ev["judgeSource"] in EXTERNAL and checks["judge"] == "pass"
    # 复评可以选用与原报告不同的模型。不得从首轮、原报告或另一份记录推算。
    external_review = ev.get("rewriteSource") in EXTERNAL and checks.get("rewriteConsent") == "pass"
    known_judge = external_judge or ev["judgeSource"] == "mock"
    fallback = "fallbackAt" in ev and (
        ev["fallbackAt"] in ("first", "later") or ev["actorSource"] == "script"
    )
    first_script = ev.get("fallbackAt") == "first" and ev["actorSource"] == "script"
    later_script = ev.get("fallbackAt") == "later" and ev["actorSource"] in EXTERNAL and checks["actor"] == "pass"
    for key, status in checks.items():
        if key == "routeVerified" and ev.get("reportRoute") in ("untested", "unknown"):
            continue
        if key == "pairedQuotes" and not (
            known_judge and external_review and ev["quoteRelation"] in ("same", "changed")
            and all(checks[k] == "pass" for k in REVIEW_CHECKS)
        ):
            continue
        if key == "fallbackIsolation" and not (first_script or later_script):
            continue
        if key == "disagreementAbstention" and not (external_judge and ev["judgeConflict"] == "seen"):
            continue
        if key == "vagueContrast" and not known_judge:
            continue
        if key in (*REVIEW_CHECKS, "rewriteMissing") and not external_review:
            continue
        if key in ("weakEvidence", "weakCorrection", "openingEvidence") and ev["judgeSource"] != "mock":
            continue
        if key == "rotation" and ev["judgeSource"] not in ("mock", *EXTERNAL):
            continue
        if key in MIC_CHECKS and not real_mic:
            continue
        if key in GROWTH_CHECKS and not (
            external_judge and not fallback and ev["fallbackAt"] == "none" and checks["sameGroup"] == "pass"
        ):
            continue
        if key == "sameGroup" and (not external_judge or fallback):
            continue
        if key == "grounded" and checks["actor"] != "pass":
            continue
        if key in ("citation", "advice") and not external_judge:
            continue
        result["qualifyingChecks"][key] += int(status == "pass")
    env = ev["windows"] not in ("untested", "other") and ev["username"] != "untested" and ev["path"] != "untested"
    started = env and ev["catalogConfirmed"] and all(checks[k] == "pass" for k in START_CHECKS)
    installed = started and ev["machine"] == "independent" and data["install"] in ("msi-clean", "exe-clean")
    counts = result["coverage"]
    for kind in ("latin", "han"):
        counts[kind] += int(installed and ev["username"] == kind)
    counts["spaced"] += int(installed and ev["path"] == "spaced")
    counts["msiReopen"] += int(started and data["install"] == "msi-clean" and tasks["reopen"]["status"] == "pass")
    counts["upgrade"] += int(env and data["install"] in ("msi-upgrade", "exe-upgrade") and
                             checks["upgrade"] == checks["history"] == "pass")
    # 同一份试用记录中核对界面来源，兼容接口的型号本身不能证明直连。
    verified_report = (
        checks.get("routeVerified") == "pass" and ev.get("fallbackAt") == "none"
        and tasks["assessment"]["status"] == "pass"
    )
    counts["subscription"] += int(
        ("reportRoute" not in ev or (verified_report and ev["reportRoute"] == "chatgpt")) and
        not fallback and all(checks[key] == "pass" for key in MODEL_CHECKS) and
        ev["actorSource"] == ev["judgeSource"] == "chatgpt-plan" and
        ev["selectedModel"] == ev["actorModel"] == ev["judgeModel"] in MODELS
        and not ev["selectedModel"].startswith(("deepseek-", "qwen-"))
    )
    deepseek_models = (
        not fallback and ev["actorSource"] == ev["judgeSource"] == "openai-compatible"
        and ev["actorModel"] in DEEPSEEK_MODELS and ev["judgeModel"] in DEEPSEEK_MODELS
        and checks["actor"] == checks["judge"] == "pass"
    )
    result["deepseekApiReports"] += int(deepseek_models)
    if "deepseek" in counts:
        counts["deepseek"] += int(deepseek_models and verified_report and ev["reportRoute"] == "deepseek")
    counts["dictation"] += int(real_mic and checks["playback"] == checks["edit"] == checks["sent"] == "pass")
    counts["growth"] += int(external_judge and not fallback and checks["sameGroup"] == "pass")
    if "rewrite" in counts:
        counts["rewrite"] += int(external_review and all(checks[k] == "pass" for k in REVIEW_CHECKS))


def summarize_build(build: str | None, records: list[dict]) -> dict:
    schema = BUILD_SCHEMA.get(build)
    contexts = [k for k in CONTEXT if (k != "deepseek" or schema == SCHEMA)
                and (k != "rewrite" or schema in (PRACTICE, PATCH, COMPARISON, GROWTH, SCHEMA))]
    result = {
        "build": build, "inputs": len(records), "duplicates": [], "conflicts": [], "errors": [],
        "trial": empty_group(build), "rehearsal": empty_group(build),
        "releaseAuthorized": False, "deepseekApiReports": 0,
        "coverage": dict.fromkeys(contexts, 0),
        "qualifyingChecks": dict.fromkeys(empty_evidence(build)["checks"], 0), "missingFaultLogs": 0,
    }
    for data in records:
        add_record(result[data["purpose"]], data)
        count_evidence(result, data)
    trial = result["trial"]
    result["missingTasks"] = [k for k, counts in trial["tasks"].items() if not counts["pass"]]
    optional = {"supervisor", "postgres", "summaryPrivacy"}
    if not any(trial["profiles"].get("fallbackAt", {}).get(k) for k in ("first", "later")):
        optional.add("fallbackIsolation")
    if not trial["profiles"].get("judgeConflict", {}).get("seen"):
        optional.add("disagreementAbstention")
    result["missingChecks"] = [k for k, count in result["qualifyingChecks"].items()
                               if not count and k not in optional]
    result["missingContexts"] = [k for k, count in result["coverage"].items() if not count]
    result["flagged"] = [k for k, row in {**trial["tasks"], **trial["checks"]}.items()
                         if row["issue"] or row["blocked"]]
    return result


def summarize(paths: list[Path]) -> dict:
    result = {"inputs": 0, "duplicates": [], "conflicts": [], "errors": [], "releaseAuthorized": False}
    groups: dict[str, list] = {}
    for entry in paths:
        try:
            files = [entry] if not entry.is_dir() else sorted(
                (f for f in entry.iterdir() if f.suffix.lower() == ".json"),
                key=lambda f: (f.name.casefold(), f.name),
            )
        except OSError:
            result["errors"].append({"input": None, "reason": "目录无法读取"})
            continue
        if not files:
            result["errors"].append({"input": None, "reason": "目录中没有 JSON"})
        for file in files:
            result["inputs"] += 1
            index = result["inputs"]
            try:
                data = load(file)
            except (OSError, ValueError, RecursionError) as exc:
                message = str(exc) if isinstance(exc, Invalid) else "读取或解析失败"
                result["errors"].append({"input": index, "reason": message})
                continue
            groups.setdefault(data["record"], []).append((index, data))
    builds: dict[str, list] = {}
    for copies in groups.values():
        if len({data["sha256"] for _, data in copies}) != 1:
            result["conflicts"].append([i for i, _ in copies])
            continue
        first, data = copies[0]
        result["duplicates"].extend({"input": i, "kept": first} for i, _ in copies[1:])
        builds.setdefault(data["build"], []).append(data)
    if len(builds) < 2:
        build, records = next(iter(builds.items()), (None, []))
        return {**summarize_build(build, records), **result}
    result["versions"] = {key: summarize_build(key, builds[key]) for key in sorted(builds)}
    return result


def exit_code(result: dict) -> int:
    if result["errors"] or result["conflicts"]:
        return 2
    if "versions" in result:
        return max(exit_code(version) for version in result["versions"].values())
    if any(result[key] for key in ("missingTasks", "missingChecks", "missingContexts", "missingFaultLogs", "flagged")):
        return 3
    return 0  # 可交人工复核，任何情况下都不授权发布。


def print_summary(result: dict) -> None:
    title = "分版汇总" if "versions" in result else "候选 v" + result["build"] if result["build"] else "无有效版本"
    print(f"{title}　读取 {result['inputs']} 份，重复 {len(result['duplicates'])} 份，"
          f"冲突 {len(result['conflicts'])} 组，错误 {len(result['errors'])} 项")
    for dup in result["duplicates"]:
        print(f"  重复　输入 {dup['input']} 已跳过，保留输入 {dup['kept']}")
    for conflict in result["conflicts"]:
        print("  同号内容冲突，整组排除　输入", ", ".join(map(str, conflict)))
    for item in result["errors"]:
        print("  错误　输入", item["input"] or "目录", item["reason"])
    if "versions" in result:
        for version in result["versions"].values():
            print_summary(version)
        return
    for code, name in (("trial", "真实试用（填报者自述）"), ("rehearsal", "演练（单独列示）")):
        group = result[code]
        print(f"\n{name}　{group['records']} 份")
        if not group["records"]:
            print("  无可汇总记录")
            continue
        print("  " + "　".join(f"{label} {group['install'][key]}" for key, label in INSTALL.items()))
        print(f"  旧表 {group['legacyRecords']} 份，旧首启通过按未测列示 {group['legacyFirstPass']} 份，"
              f"无日期 {group['undated']} 份")
        print("  首次启动（安装方式 / 系统 / 用户名类型 / 路径 / 测试环境）")
        for profile, counts in group["startupProfiles"].items():
            print(f"    {profile}　" + "　".join(f"{label} {counts[k]}" for k, label in STATUS.items()))
        print("  同一份填报的角色来源 / 型号 / 评审来源 / 型号")
        for pair, quantity in group["modelPairs"].items():
            print(f"    {pair}　{quantity} 份")
        if "rewriteSource" in group["profiles"]:
            print("  新稿复评来源（独立于原报告）")
            for source, count in group["profiles"]["rewriteSource"].items():
                print(f"    {REWRITE_SOURCE.get(source, '未核对')}　{count} 份")
        for key, (label, options) in OBSERVATIONS.items():
            if key in group["profiles"]:
                print(f"  {label}　" + "　".join(
                    f"{options.get(value, '未核对')} {count} 份" for value, count in group["profiles"][key].items()
                ))
        for key, (label, problems) in TASKS.items():
            row = group["tasks"][key]
            print(f"  {label}　" + "　".join(f"{text} {row[status]}" for status, text in STATUS.items()))
            for problem, counts in row["problems"].items():
                print(f"    {(COMMON | problems)[problem]}　" +
                      "　".join(f"{RETRY[k]} {n}" for k, n in counts.items() if n))
        print("  易用性（1 很难，5 很容易）　" +
              "　".join(f"{k if k != 'unrated' else '未评价'}×{v}" for k, v in group["ease"].items()))
        print("  详细分项（填表自述，含模拟输入）")
        for key, row in group["checks"].items():
            print(f"    {ALL_CHECKS[key]}　" + "　".join(f"{text} {row[status]}" for status, text in STATUS.items()))
    print("\n真实试用覆盖（仅统计符合对应条件的同次填报，未经独立验证）")
    print(f"  同次对话与评审均填报使用 DeepSeek 型号的兼容 API　{result['deepseekApiReports']} 份")
    for k, v in result["coverage"].items():
        print(f"  {CONTEXT[k]}　{v} 份")
    print("缺少通过记录的快速项　" + ("、".join(TASKS[k][0] for k in result["missingTasks"]) or "无"))
    print("缺少符合条件的分项　" + ("、".join(ALL_CHECKS[k] for k in result["missingChecks"]) or "无"))
    if result["missingFaultLogs"]:
        print("  缺少同次双日志留存确认", result["missingFaultLogs"], "份")
    print({2: "存在记录错误或冲突", 3: "证据待补或异常待核", 0: "可交人工复核"}[exit_code(result)])
    print("\n单位为有效记录，不能据此确认人数或身份。试用反馈不构成专家评审、研究结果或发布结论。")


def main() -> int:
    parser = argparse.ArgumentParser(description="离线核对试用记录，分别汇总真实试用和演练。")
    parser.add_argument("paths", type=Path, nargs="+", help="JSON 文件或只含记录的目录，不递归")
    parser.add_argument("--json", action="store_true", help="输出机器可读的汇总结果")
    args = parser.parse_args()
    result = summarize(args.paths)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print_summary(result)
    return exit_code(result)


if __name__ == "__main__":
    raise SystemExit(main())
