"""离线重放 C01 六份合成等级记录，检查相反意见能否进入得分。

python -B -X utf8 qa/verify_grade_stability.py
python -B -X utf8 qa/verify_grade_stability.py --input .local/roadmap/054-repeatability.json
python -B -X utf8 qa/verify_grade_stability.py --input .local/roadmap/055-repeatability.json
python -B -X utf8 qa/test_verify_grade_stability.py

默认构造合成压力案例。--input 只接收已标明同一请求的六次本机合成记录。
文件中的同请求声明和摘要无法替代原始采样时的核验。本工具仅重放等级裁决，
不调用模型，不复验引文，也不评估评分准确率。每种策略按 6×5×4 排列，
onDemand 依据整场分歧决定是否复评，未复评的有序二元组被等权重复四次。
allThree 假设已取得第三次采样。120 个排列都来自六份记录，并非独立试验。
extremeOnlyIfThirdUsed 单列假如追加复评才看得到的冲突，不用于评分。
退出 0 表示新策略未漏拦已看到的极端冲突，guardExercised 指是否遇到冲突。
退出 1 表示输入或回放失败，2 表示极端冲突未按分歧弃评处理。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from collections import Counter
from dataclasses import replace
from itertools import combinations, permutations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLATFORM = ROOT / "services/platform"
sys.path[:0] = [str(PLATFORM / "src"), str(PLATFORM / ".deps")]
try:
    from career_sim.content.pack import digest_of, load_pack
    from career_sim.domain.evidence import AcceptedCriterion, EvidenceVerification
    from career_sim.domain.scoring import SamplingPolicy, aggregate, resolve_criteria
    from career_sim.usecases.evaluation import _needs_adjudication
finally:
    del sys.path[:2]


def require(valid):
    if not valid:
        raise ValueError("invalid replay input")


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs))
    return result


def read_record(raw, pack):
    require(len(raw) <= 65536)
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_object)
    require(isinstance(data, dict) and set(data) == {
        "mode", "version", "model", "synthetic", "localOnly", "sameWireRequest",
        "scenario", "singleSamples", "requestHash", "temperature",
    })
    require(all(data[k] is True for k in ("synthetic", "localOnly", "sameWireRequest")))
    require(data["scenario"] == "C01" and data["mode"] == "direct")
    require(data["model"] in ("qwen3.5:4b", "qwen3.5:9b"))
    require(isinstance(data["version"], str) and re.fullmatch(r"[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}", data["version"]))
    require(isinstance(data["requestHash"], str) and re.fullmatch("[0-9a-f]{64}", data["requestHash"]))
    require(type(data["temperature"]) in (int, float) and 0 <= data["temperature"] <= 2)
    samples = data["singleSamples"]
    require(isinstance(samples, list) and len(samples) == 6)
    for n, row in enumerate(samples, 1):
        require(isinstance(row, dict) and set(row) == {
            "sample", "observed", "rejected", "levels", "copiedFindings", "findingAvailable",
        })
        require(all(type(row[k]) is int for k in row.keys() - {"levels"}))
        require(row["sample"] == n and row["rejected"] == 0)
        levels = row["levels"]
        require(isinstance(levels, dict) and set(levels) == set(pack.bound_criteria))
        require(all(v is None or (type(v) is int and 1 <= v <= 5) for v in levels.values()))
        require(row["observed"] == sum(v is not None for v in levels.values()))
        require(0 <= row["copiedFindings"] <= row["findingAvailable"] <= row["observed"])
    return [row["levels"] for row in samples], dict(
        source="synthetic_repetition", fileSha256=hashlib.sha256(raw).hexdigest(),
        version=data["version"], model=data["model"], temperature=data["temperature"],
    )


def stress_cases(pack):
    # 除 D3.1 外，最后一次的 D2.2 也有分歧，可独立触发整场复评。
    base = {code: 3 if code in pack.required_criteria else None for code in pack.bound_criteria}
    return [{**base, "D3.1": level, "D2.2": 3 if n == 6 else 1}
            for n, level in enumerate((1, 1, 1, 1, 5, 5), 1)]


def pairwise(rows):
    result = dict(bothMissing=0, availabilityChanged=0, bothObserved=0, observedEqual=0, extremes=0)
    for a, b in combinations(rows, 2):
        for code, left in a.items():
            right = b[code]
            if left is None and right is None:
                result["bothMissing"] += 1
            elif left is None or right is None:
                result["availabilityChanged"] += 1
            else:
                result["bothObserved"] += 1
                result["observedEqual"] += left == right
                result["extremes"] += {left, right} == {1, 5}
    return result


def accepted_levels(row):
    # 从已通过引文校验后的等级层开始。归档中没有引文，不能伪造引文或生成报告。
    return EvidenceVerification(accepted=[
        AcceptedCriterion(code, "observed" if grade is not None else "not_observed", grade)
        for code, grade in row.items()
    ])


def score_range(scores):
    present = [score for score in scores if score is not None]
    return dict(scored=len(present), min=min(present, default=None), max=max(present, default=None))


def summarize(pack, rows, policy, *, all_three):
    samples = [accepted_levels(row) for row in rows]
    criteria = {code: dict(levels=Counter(), disagreements=0, withoutEvidence=0, extremeSeen=0,
                           extremeScored=0, extremeAbstained=0, extremeOnlyIfThirdUsed=0)
                for code in pack.bound_criteria}
    dimensions = {dim["code"]: [] for dim in pack.rubric["dimensions"]}
    overall = []
    with_third = 0
    for a, b, c in permutations(range(len(rows)), 3):
        args = dict(bound_criteria=pack.bound_criteria, primary=samples[a], resample=samples[b], policy=policy)
        resolved = resolve_criteria(**args)
        take_third = all_three or _needs_adjudication(resolved, policy)
        if take_third:
            with_third += 1
            resolved = resolve_criteria(**args, adjudicate=samples[c])
        used = (a, b, c) if take_third else (a, b)
        for item in resolved:
            counts = criteria[item.code]
            levels = {rows[i][item.code] for i in used}
            extreme = {1, 5} <= levels
            counts["extremeSeen"] += extreme
            if not take_third and not extreme and {1, 5} <= levels | {rows[c][item.code]}:
                counts["extremeOnlyIfThirdUsed"] += 1
            if item.level is not None:
                counts["levels"][str(item.level)] += 1
                counts["extremeScored"] += extreme
            elif item.not_observed_reason == "rater_disagreement":
                counts["disagreements"] += 1
                counts["extremeAbstained"] += extreme
            else:
                counts["withoutEvidence"] += 1
        report = aggregate(pack.rubric, resolved, completed_turns=3, max_completed_turns=pack.max_completed_turns)
        for dim in report.dimensions:
            dimensions[dim.code].append(dim.score)
        overall.append(report.overall_score)
    return dict(orders=len(overall), withThird=with_third, criteria=criteria, overall=score_range(overall),
                dimensions={code: score_range(scores) for code, scores in dimensions.items()})


def replay(path):
    pack = load_pack(str(ROOT / "content/c01/release.c01.json"))
    require(digest_of(pack) == pack.digest)
    if path is None:
        rows, metadata = stress_cases(pack), dict(source="synthetic_stress")
    else:
        rows, metadata = read_record(path.read_bytes(), pack)
    baseline = SamplingPolicy.from_pack(pack.sampling_policy)
    require(baseline.resamples == 1 and baseline.max_additional_reviews == 1)
    result = dict(**metadata, scenario="C01", packDigest=pack.digest, synthetic=True,
                  modelCalls=0, quotesVerified=False, expertValidated=False, pairwise=pairwise(rows))
    for name, guarded in (("legacy", False), ("guarded", True)):
        policy = replace(baseline, abstain_on_extremes=guarded)
        result[name] = dict(onDemand=summarize(pack, rows, policy, all_three=False),
                            allThree=summarize(pack, rows, policy, all_three=True))
    checks = [counts for path in result["guarded"].values() for counts in path["criteria"].values()]
    result["guardExercised"] = any(c["extremeSeen"] for c in checks)
    result["exitCode"] = 2 if any(c["extremeSeen"] != c["extremeAbstained"] for c in checks) else 0
    return result


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError("invalid arguments")


def main(argv=None):
    parser = Parser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--input", type=Path, help="本机合成重复采样 JSON，省略时运行内置压力案例")
    try:
        result = replay(parser.parse_args(argv).input)
    except (ValueError, OSError, RecursionError):
        result = dict(exitCode=1, failure="invalid_replay_input")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result["exitCode"]


if __name__ == "__main__":
    sys.exit(main())
