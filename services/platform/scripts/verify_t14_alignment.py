#!/usr/bin/env python3
"""t14 验收辅助：打印 enums.py ↔ enums.json 比对结论与 misquote 实测拒收原因。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for extra in (ROOT / "src", ROOT / ".deps"):
    if extra.is_dir():
        sys.path.append(str(extra))

REPO = ROOT.parents[1]


def main() -> int:
    from career_sim.enums import ENUM_GROUPS, values

    enums_json = json.loads((REPO / "contracts" / "enums.json").read_text(encoding="utf-8"))
    defs = enums_json["$defs"]

    print("=" * 70)
    print("1) enums.py 与 contracts/enums.json 比对")
    print("=" * 70)
    print(f"schemaVersion (契约): {enums_json['properties']['schemaVersion']['const']}")
    print(f"枚举组数: 契约 {len(defs)} / Python {len(ENUM_GROUPS)}")
    mismatches = []
    for group in sorted(defs):
        expected = defs[group]["enum"]
        actual = list(values(ENUM_GROUPS[group]))
        mark = "OK " if actual == expected else "DIFF"
        if actual != expected:
            mismatches.append(group)
        print(f"  [{mark}] {group}: {len(actual)} 值")
        if actual != expected:
            print(f"        契约: {expected}")
            print(f"        Python: {actual}")

    jrr = "JudgeRejectionReason"
    print()
    print(f"  JudgeRejectionReason（契约 v{enums_json['properties']['schemaVersion']['const']}）:")
    for value in defs[jrr]["enum"]:
        print(f"    - {value}")
    print(f"  Python 侧逐值一致: {list(values(ENUM_GROUPS[jrr])) == defs[jrr]['enum']}")
    print(f"  结论: {'全部一致' if not mismatches else f'不一致组: {mismatches}'}")

    print()
    print("=" * 70)
    print("2) misquote 样例的实测拒收原因")
    print("=" * 70)
    from career_sim.domain.evidence import (
        AnswerSegments,
        verify_judge_criteria,
    )

    sample = json.loads(
        (REPO / "content" / "c01" / "samples" / "c01-misquote.json").read_text(
            encoding="utf-8"
        )
    )
    answers: dict[str, AnswerSegments] = {}
    for turn in sample["snapshot"]["turns"]:
        answer = turn["studentAnswer"]
        answers[answer["utteranceId"]] = AnswerSegments.build(
            answer["utteranceId"],
            answer["text"],
            {seg["segmentId"]: seg["text"] for seg in answer["segments"]},
        )

    judge = sample.get("judgeCandidate") or {}
    criteria = judge.get("criteria") or []
    verification = verify_judge_criteria(
        criteria,
        answers=answers,
        issued_criteria=tuple(item["code"] for item in sample["expected"]["criteria"]),
    )
    print(f"  样例声明的拒收: {json.dumps(sample['expected']['rejections'], ensure_ascii=False)}")
    print("  实测拒收:")
    for item in verification.rejected:
        print(f"    - {item.code}: {item.reason.value} — {item.detail}")
    actual = {item.code: item.reason.value for item in verification.rejected}
    expected = {
        item["code"]: item["reason"] for item in sample["expected"]["rejections"]
    }
    print(f"  逐字一致: {actual == expected}")

    # 三分各来一例，证明三类原因都能产生。
    # ≥2 次的样例句段取自 c01-duplicate-quote.json（「周五之前」出现两次）。
    dup = json.loads(
        (REPO / "content" / "c01" / "samples" / "c01-duplicate-quote.json").read_text(
            encoding="utf-8"
        )
    )
    dup_answers: dict[str, AnswerSegments] = {}
    for turn in dup["snapshot"]["turns"]:
        answer = turn["studentAnswer"]
        dup_answers[answer["utteranceId"]] = AnswerSegments.build(
            answer["utteranceId"],
            answer["text"],
            {seg["segmentId"]: seg["text"] for seg in answer["segments"]},
        )

    seg = answers["answer-01"].segments
    seg_id = next(iter(seg))
    dup_seg = dup_answers["answer-01"].segments
    dup_seg_id = "s2"  # 该句段含两个「周五之前」
    repeated = _repeated(dup_seg[dup_seg_id])
    cases = [
        ("解析不到句段", answers, {"utteranceId": "answer-01", "segmentId": "sX", "quote": seg[seg_id][:6]}),
        ("短引 0 次", answers, {"utteranceId": "answer-01", "segmentId": seg_id, "quote": "快照里没有这句话"}),
        (
            "短引 ≥2 次",
            dup_answers,
            {"utteranceId": "answer-01", "segmentId": dup_seg_id, "quote": repeated},
        ),
    ]
    for label, index, evidence in cases:
        result = verify_judge_criteria(
            [
                {
                    "code": "D1.1",
                    "status": "observed",
                    "level": 4,
                    "evidence": [evidence],
                    "finding": "f",
                    "action": "a",
                    "example": "e",
                }
            ],
            answers=index,
            issued_criteria=("D1.1",),
        )
        reason = result.rejected[0].reason.value if result.rejected else "(accepted)"
        print(f"    - {label:12s} → {reason}")

    return 0 if not mismatches and actual == expected else 1


def _repeated(text: str) -> str:
    """取 text 里出现次数 ≥2 的子串（找不到返回空串）。"""
    for size in range(2, min(8, len(text)) + 1):
        for start in range(len(text) - size + 1):
            piece = text[start : start + size]
            if text.count(piece) >= 2:
                return piece
    return ""


if __name__ == "__main__":
    raise SystemExit(main())
