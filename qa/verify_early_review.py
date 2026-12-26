"""本机提前交卷对照。使用 I02 空泛作答与 C01 未完成样例，每场只提交两轮。

python -B -X utf8 qa/verify_early_review.py
python -B -X utf8 qa/verify_early_review.py --source --model qwen3.5:9b
python -B -X utf8 qa/test_verify_early_review.py  # 仅离线自测

默认使用已构建的 Windows 服务与本机已安装的 qwen3.5:4b。只向回环地址发送
固定的合成回答。实际问句由平台生成，可能与样例不同。随题标签用于对照，
不能代表专家结论。退出 0 表示未出总分、报告质量类型与观察项集合相符，
2 表示对照有差异，1 表示运行、来源或报告完整性核验未通过。
等级差异单列。引文定位成功不证明该等级合理。标准输出为一份脱敏 JSON。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import sys
import time

if __package__:
    from . import verify_local_model as qa
else:
    import verify_local_model as qa


CONTROLS = (("i02", "empty"), ("c01", "unobserved"))
MODELS = ("qwen3.5:4b", "qwen3.5:9b")


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # 不回显未知选项、路径或可能误传的密钥。
        raise qa.CheckFailed("invalid_arguments")


def failure(exc):
    if isinstance(exc, qa.CheckFailed) and re.fullmatch(r"[a-z][a-z0-9_]{0,55}", str(exc)):
        return str(exc)
    return "interrupted" if isinstance(exc, KeyboardInterrupt) else "operation_failed"


def fixture(row):
    task, kind = row["scenario"], row["sample"]
    qa.check((task, kind) in CONTROLS, "unsupported_fixture")
    raw = (qa.ROOT / "content" / task / "samples" / f"{task}-{kind}.json").read_bytes()
    data = json.loads(raw)
    turns, expected = data["snapshot"]["turns"], data["expected"]
    qa.check(data["scenarioStableKey"] == task and data["kind"] == kind and len(turns) == 2
             and expected["overallScore"] is None and expected["quality"] in ("partial", "insufficient"),
             "fixture_mismatch")
    labels = {c["code"]: c.get("level") for c in expected["criteria"]}
    qa.check(len(labels) == len(expected["criteria"]) and labels and
             all(re.fullmatch(r"D[1-6]\.[1-3]", code) and
                 (level is None or (type(level) is int and 1 <= level <= 5)) for code, level in labels.items()),
             "invalid_labels")
    levels = {code: v for code, v in labels.items() if v is not None}
    row.update(turns=len(turns), fixtureSha256=hashlib.sha256(raw).hexdigest(),
               expectedQuality=expected["quality"], expectedObserved=sorted(levels), expectedLevels=levels)
    return turns, set(labels)


def compare(report, answers, codes, row):
    quality, score = report["quality"], report["overallScore"]
    qa.check(quality in ("complete", "partial", "insufficient"), "unknown_quality")
    qa.check(score is None or (type(score) in (int, float) and 0 <= score <= 100), "score_invalid")
    criteria = report["criteria"]
    qa.check(len(criteria) == len(codes) and {c["code"] for c in criteria} == codes, "criteria_mismatch")
    levels = {}
    for item in criteria:
        level = item.get("level")
        if item["status"] == "observed":
            qa.check(type(level) is int and 1 <= level <= 5, "observed_level_missing_or_invalid")
            levels[item["code"]] = level
        else:
            qa.check(item["status"] in ("not_observed", "not_applicable") and level is None
                     and not item.get("evidence"), "unexpected_level_or_evidence")
    expected = row["expectedLevels"]
    row.update(quality=quality, overallScore=score, observedLevels=levels,
               missing=sorted(expected.keys() - levels.keys()), extra=sorted(levels.keys() - expected.keys()),
               levelDifferences={code: {"fixture": expected[code], "actual": level}
                                 for code, level in levels.items() if code in expected and expected[code] != level},
               noOverallScore=score is None, sameObservedSet=levels.keys() == expected.keys(),
               sameQuality=quality == row["expectedQuality"])
    qa.explain_score(report, row)
    if levels:
        qa.verify_evidence(report, answers, row)
    else:
        row.update(observedCriteria=0, verifiedCitations=0, citedTurns=0)


def replay(client, inspect, row, model):
    turns, codes = fixture(row)
    task = row["scenario"]
    catalog = qa.read(client, "/api/v1/scenarios?limit=50")["items"]
    release = next(x["releaseId"] for x in catalog if x["scenarioStableKey"] == task)
    state = qa.create_session(client, task, release, controlled_mode=False)
    sid = state["sessionId"]
    path = f"/api/v1/sessions/{sid}"
    try:
        answers = {}
        for i, turn in enumerate(turns, 1):
            question = state["nextQuestion"]["text"]
            text = turn["studentAnswer"]["text"]
            detail, revision = qa.run_text_turn(client, sid, text, revision=state["revision"], timeout=240)
            state = qa.get_session(client, sid)
            saved = state["recentTurns"][-1]
            qa.check(detail["state"] == "COMPLETE" and state["sessionId"] == sid and saved["ordinal"] == i
                     and state["revision"] == revision and question
                     and question == detail["question"]["text"] == saved["question"]["text"], "wrong_turn")
            answer = saved["studentAnswer"]
            qa.check(answer["text"] == text and answer["confirmedAt"] and answer["source"] == "typed"
                     and answer["utteranceId"] not in answers, "answer_mismatch")
            answers[answer["utteranceId"]] = answer
            reply = saved.get("roleReply") or {}
            qa.check((reply.get("text") or "").strip(), "empty_reply")
            row["actorVerified"].append(saved.get("actorSource") == qa.PROVIDER
                                        and saved.get("actorModelId") == model and reply.get("source") == "role_model")
            row["actualQuestionHashes"].append(hashlib.sha256(question.encode()).hexdigest())
            row["matchesFixtureQuestion"].append(question == turn["question"]["text"])
        row["sameQuestions"] = all(row["matchesFixtureQuestion"])
        report = qa.published_report(client, path, state["revision"])
        row["originalReportUnchanged"] = qa.read(client, path + "/report") == report
        qa.check(row["originalReportUnchanged"], "report_changed")
        by = report["generatedBy"]
        qa.check(by["judgeProvider"] == qa.PROVIDER and by["judgeModelId"] == model, "judge_mismatch")
        qa.check(by["providerProfileId"] == "byok-openai-compatible-ref-v6", "review_profile_mismatch")
        compare(report, answers, codes, row)
        qa.check(all(row["actorVerified"]) and by["actorProvider"] == qa.PROVIDER
                 and by["actorModelId"] == model and report["comparisonKey"]["scriptFallbackUsed"] is False,
                 "actor_fallback_or_mismatch")
        row["checked"] = True
        row["controlMatched"] = row["noOverallScore"] and row["sameQuality"] and row["sameObservedSet"]
    finally:
        qa.capture_diagnostics(inspect, sid, row)


def run(args, result):
    with qa.timed(result, "preflight"):
        qa.check(__debug__, "assertions_required")
        qa.check(sys.platform == "win32", "windows_required")
        qa.check(qa.BASE == "http://127.0.0.1:11434/v1" and args.model in MODELS, "expected_loopback")
        result["version"] = qa.project_version()
        qa.require_local_model(args.model)
    with qa.isolated_platform(not args.source, result) as (client, inspect):
        with qa.timed(result, "newAccount"):
            qa.check(result.get("freshIsolatedPlatform") is True, "isolation_mismatch")
            qa.register_account(client, prefix="qa_early", password="Qa!" + secrets.token_hex(12))
            qa.grant_consents(client, "training_notice", "text_egress")
            qa.check(not any(qa.read(client, qa.SLOTS)["slots"].values()), "unexpected_existing_slot")
        try:
            with qa.timed(result, "modelSettings"):
                for slot in ("actor", "judge"):
                    info = qa.put_byok_slot(client, slot, protocol="chat_completions", base_url=qa.BASE,
                                            model_id=args.model, api_key="local-only-placeholder")
                    qa.check(info["slot"] == slot and info["hasKey"] and info["baseUrl"] == qa.BASE
                             and info["modelId"] == args.model, "model_settings_mismatch")
            for task, kind in CONTROLS:
                row = dict(scenario=task, sample=kind, checked=False, actorVerified=[], actualQuestionHashes=[],
                           matchesFixtureQuestion=[], samples=[], diagnostics="not_run")
                result["cases"].append(row)
                try:
                    with qa.timed(result, task):
                        replay(client, inspect, row, args.model)
                except Exception as exc:
                    row["failure"] = failure(exc)
        finally:
            with qa.timed(result, "cleanup"):
                qa.cleanup(client, args.model)
                result["slotsRemoved"] = True
    qa.check(len(result["cases"]) == len(CONTROLS) and all(c["checked"] for c in result["cases"]),
             "case_incomplete")
    result["passed"] = all(c["controlMatched"] for c in result["cases"])


def main(argv=None):
    start = time.perf_counter()
    parser = Parser(add_help=False, allow_abbrev=False)
    parser.add_argument("-h", "--help", action="store_true")
    parser.add_argument("--source", action="store_true")
    parser.add_argument("--model", choices=MODELS, default=MODELS[0])
    result = dict(synthetic=True, localOnly=True, seconds={}, slotsRemoved=False, cases=[], passed=False,
                  comparison="fixture_reference_only", expertValidated=False,
                  note="实际问句可能不同。多认、漏认和等级差异均相对随题标签计算，不能据此认定评审对错。")
    try:
        args = parser.parse_args(argv)
        if args.help:
            print(json.dumps({"help": __doc__}, ensure_ascii=False))
            return 0
        result.update(mode="source" if args.source else "frozen", model=args.model)
        run(args, result)
    except (Exception, KeyboardInterrupt) as exc:
        result["failure"] = failure(exc)
    result["seconds"]["total"] = qa.elapsed(start)
    code = 1 if "failure" in result else 0 if result["passed"] else 2
    result["exitCode"] = code
    print(json.dumps(result, indent=2, ensure_ascii=False, allow_nan=False), flush=True)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
