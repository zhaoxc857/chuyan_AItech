"""双盲专家评分包生成、回收校验与人机一致性矩阵对齐工具（仅 Python 标准库）。

对应 docs/delivery-and-study.md §4.1（独立双盲人评、仲裁前人评均分）与
contracts/schemas/rubric.schema.json（1–5 级量表，1/3/5 锚点，2/4 中间表现，
维度分 = 25 * (weightedMeanLevel - 1)）。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import random
import re
import secrets
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from numbers import Integral, Real
from pathlib import Path
from typing import Any

try:
    from .receipt_importer import (
        ImportedStudyData,
        ReceiptVerificationError,
        STANDARD_DIMENSIONS,
        import_receipts,
        parse_strict_json,
    )
except ImportError:
    _RESEARCH_DIR = str(Path(__file__).resolve().parent)
    if _RESEARCH_DIR not in sys.path:
        sys.path.insert(0, _RESEARCH_DIR)
    from receipt_importer import (
        ImportedStudyData,
        ReceiptVerificationError,
        STANDARD_DIMENSIONS,
        import_receipts,
        parse_strict_json,
    )

DEFAULT_DIMENSION_WEIGHTS: dict[str, float] = {
    "D1": 0.20,
    "D2": 0.15,
    "D3": 0.20,
    "D4": 0.20,
    "D5": 0.10,
    "D6": 0.15,
}

STANDARD_CRITERIA: tuple[str, ...] = tuple(
    f"D{d}.{i}" for d in range(1, 7) for i in range(1, 4)
)

_LEVEL_CELL_RE = re.compile(r"^[1-5]$")


class BlindPacketError(ValueError):
    """双盲评分包生成、评分表校验或对账失败。"""


@dataclass(frozen=True)
class ReconciledRatings:
    raters: list[str]
    reconciled_sessions: list[dict[str, Any]]
    inter_rater_overall_matrix: list[list[float]]
    inter_rater_dim_matrices: dict[str, list[list[float]]]
    ai_vs_human_overall_matrix: list[list[float]]
    ai_vs_human_dim_matrices: dict[str, list[list[float]]]
    paired_rows: list[dict[str, Any]]


def _extract_sessions(imported_or_sessions: ImportedStudyData | Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    if isinstance(imported_or_sessions, ImportedStudyData) or hasattr(imported_or_sessions, "sessions"):
        sessions = list(imported_or_sessions.sessions)  # type: ignore[union-attr]
    elif isinstance(imported_or_sessions, Sequence) and not isinstance(imported_or_sessions, (str, bytes, bytearray)):
        sessions = []
        for item in imported_or_sessions:
            if not isinstance(item, dict):
                raise BlindPacketError("会话列表元素必须为字典")
            if "payload" in item and isinstance(item["payload"], dict):
                payload = item["payload"]
                for sess in payload.get("sessions", []):
                    sessions.append(
                        {
                            "packageId": payload.get("packageId"),
                            "studyPseudonym": payload.get("studyPseudonym"),
                            "studyArm": payload.get("studyArm"),
                            "timepoint": payload.get("timepoint"),
                            "formId": payload.get("formId"),
                            "controlledMode": payload.get("controlledMode"),
                            **sess,
                        }
                    )
            else:
                sessions.append(item)
    else:
        raise BlindPacketError("输入必须为 ImportedStudyData 或会话列表")
    if not sessions:
        raise BlindPacketError("至少需要 1 个已校验会话才能生成双盲评分包")
    return sessions


def _active_criteria_for_session(session: Mapping[str, Any]) -> list[dict[str, Any]]:
    raw_criteria = session.get("criteria") or []
    active: list[dict[str, Any]] = []
    for crit in raw_criteria:
        if not isinstance(crit, Mapping):
            continue
        if crit.get("status") == "not_applicable":
            continue
        code = str(crit.get("code", "")).strip()
        if not code:
            continue
        weight_raw = crit.get("weight", 1.0)
        weight = float(weight_raw) if isinstance(weight_raw, Real) and not isinstance(weight_raw, bool) else 1.0
        active.append(
            {
                "code": code,
                "status": crit.get("status"),
                "level": crit.get("level"),
                "weight": weight,
                "required": bool(crit["required"]) if isinstance(crit.get("required"), bool) else True,
            }
        )
    if not active:
        return [
            {"code": code, "status": None, "level": None, "weight": 1.0, "required": True}
            for code in STANDARD_CRITERIA
        ]
    return active


def generate_blind_packets(
    imported_or_sessions: ImportedStudyData | Sequence[dict[str, Any]],
    *,
    out_dir: str | Path,
    key_map_path: str | Path | None = None,
    seed: int | None = None,
) -> dict[str, Path]:
    """生成双盲专家评分包（脱除受试者假名、分组、时间点、题组、AI 分数与声学特征）及独立私钥映射。"""
    sessions = _extract_sessions(imported_or_sessions)
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)
    key_map_file = Path(key_map_path) if key_map_path is not None else dest / "blind_key_map.json"
    key_map_file.parent.mkdir(parents=True, exist_ok=True)

    indices = list(range(len(sessions)))
    rng = random.Random(seed) if seed is not None else secrets.SystemRandom()
    rng.shuffle(indices)

    blind_items: list[dict[str, Any]] = []
    key_mapping: dict[str, dict[str, Any]] = {}
    csv_rows: list[list[str]] = []
    md_lines: list[str] = [
        "# 双盲专家评分包（1–5 级量表）",
        "",
        "说明：每项指标按 **1 / 3 / 5 锚点、2 / 4 中间表现** 评分（整数 `1..5`；确实未观察到可填 `not_observed`）。",
        "所有受试者假名、研究分组、施测时间点、AI 评分与声学辅助指标均已剥离。",
        "",
    ]

    for pos, src_idx in enumerate(indices, start=1):
        sess = sessions[src_idx]
        blind_id = f"BLIND-{pos:04d}"
        active_criteria = _active_criteria_for_session(sess)
        active_codes = [c["code"] for c in active_criteria]
        active_code_set = set(active_codes)

        raw_turns = sess.get("transcriptTurns") or []
        clean_turns = [
            {
                "turnIndex": int(turn["turnIndex"]),
                "rolePrompt": str(turn["rolePrompt"]),
                "userConfirmedText": str(turn["userConfirmedText"]),
            }
            for turn in raw_turns
        ]

        blind_items.append(
            {
                "blindId": blind_id,
                "scenarioStableKey": str(sess["scenarioStableKey"]),
                "taskCode": str(sess["taskCode"]),
                "roleStableKey": str(sess["roleStableKey"]),
                "criteriaCodes": active_codes,
                "transcriptTurns": clean_turns,
            }
        )

        key_mapping[blind_id] = {
            "packageId": sess.get("packageId"),
            "studyPseudonym": sess.get("studyPseudonym"),
            "studyArm": sess.get("studyArm"),
            "timepoint": sess.get("timepoint"),
            "formId": sess.get("formId"),
            "controlledMode": sess.get("controlledMode"),
            "sessionDigest": sess.get("sessionDigest"),
            "scenarioStableKey": sess.get("scenarioStableKey"),
            "taskCode": sess.get("taskCode"),
            "releaseVersion": sess.get("releaseVersion"),
            "roleStableKey": sess.get("roleStableKey"),
            "quality": sess.get("quality"),
            "aiOverallScore": sess.get("overallScore"),
            "aiDimensions": dict(sess.get("dimensions") or {}),
            "aiCriteria": {
                c["code"]: {
                    "status": c["status"],
                    "level": c["level"],
                    "weight": c["weight"],
                    "required": bool(c.get("required", True)),
                }
                for c in active_criteria
            },
        }

        csv_rows.append(
            [
                "",
                blind_id,
                str(sess["taskCode"]),
                *["" if code in active_code_set else "not_applicable" for code in STANDARD_CRITERIA],
                "",
            ]
        )

        md_lines.extend(
            [
                f"## {blind_id}（任务：{sess['taskCode']} | 角色：{sess['roleStableKey']}）",
                "",
                f"- 待评指标：{', '.join(active_codes)}",
                "",
            ]
        )
        for turn in clean_turns:
            md_lines.append(f"**第 {turn['turnIndex']} 轮角色提示**：{turn['rolePrompt']}")
            md_lines.append("")
            md_lines.append(f"**受试者确认作答**：{turn['userConfirmedText']}")
            md_lines.append("")
        md_lines.append("---")
        md_lines.append("")

    packet_obj = {
        "schemaVersion": "blind-packet.v1",
        "scale": {"min": 1, "max": 5, "anchors": [1, 3, 5]},
        "items": blind_items,
    }
    key_map_obj = {
        "schemaVersion": "blind-key-map.v1",
        "mapping": key_mapping,
    }

    packet_json_path = dest / "blind_packet.json"
    packet_md_path = dest / "blind_packet.md"
    template_csv_path = dest / "rater_sheet_template.csv"

    packet_json_path.write_text(
        json.dumps(packet_obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    packet_md_path.write_text("\n".join(md_lines), encoding="utf-8")
    key_map_file.write_text(
        json.dumps(key_map_obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )

    with template_csv_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["raterId", "blindId", "taskCode", *STANDARD_CRITERIA, "notes"])
        writer.writerows(csv_rows)

    return {
        "blind_packet_json": packet_json_path,
        "blind_packet_md": packet_md_path,
        "rater_sheet_template_csv": template_csv_path,
        "blind_key_map_json": key_map_file,
    }


def _load_key_map(path: str | Path) -> dict[str, dict[str, Any]]:
    kp = Path(path)
    try:
        raw = kp.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise BlindPacketError("无法读取盲评映射文件") from exc
    try:
        obj = parse_strict_json(raw)
    except ReceiptVerificationError as exc:
        raise BlindPacketError("盲评映射文件 JSON 格式无效") from exc
    if not isinstance(obj, dict) or obj.get("schemaVersion") != "blind-key-map.v1":
        raise BlindPacketError("盲评映射文件 schemaVersion 无效")
    mapping = obj.get("mapping")
    if not isinstance(mapping, dict) or not mapping or not all(isinstance(v, dict) for v in mapping.values()):
        raise BlindPacketError("盲评映射文件 mapping 必须为非空对象字典")
    return mapping


def _read_rater_csv(path: str | Path) -> list[dict[str, str]]:
    rp = Path(path)
    try:
        with rp.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle, strict=True)
            header = next(reader, [])
            if (
                not header
                or any(not h or h != h.strip() for h in header)
                or len(set(header)) != len(header)
            ):
                raise BlindPacketError("专家评分表表头必须非空、唯一且无首尾空白")
            if "raterId" not in header or "blindId" not in header:
                raise BlindPacketError("专家评分表缺少 raterId 或 blindId 列")
            rows: list[dict[str, str]] = []
            for row in reader:
                if len(row) != len(header):
                    raise BlindPacketError("专家评分表包含空行或列数不一致行")
                rows.append(dict(zip(header, row)))
            if not rows:
                raise BlindPacketError("专家评分表至少需要一行评分记录")
            return rows
    except BlindPacketError:
        raise
    except (OSError, UnicodeError, csv.Error) as exc:
        raise BlindPacketError("无法读取专家评分 CSV 文件") from exc


def _criterion_dimension(code: str) -> str:
    return code.split(".", 1)[0]


def _score_rater_row(
    row: Mapping[str, str],
    meta: Mapping[str, Any],
    dim_weights: Mapping[str, float],
    *,
    allow_not_observed: bool,
) -> dict[str, Any]:
    ai_criteria = meta.get("aiCriteria") or {}
    if not isinstance(ai_criteria, Mapping) or not ai_criteria:
        raise BlindPacketError("盲评映射缺少 aiCriteria 定义")

    levels_by_code: dict[str, int | None] = {}
    for code, spec in ai_criteria.items():
        if code not in row:
            raise BlindPacketError("专家评分表缺少待评指标列")
        raw_cell = row[code].strip()
        if raw_cell == "not_observed":
            if not allow_not_observed:
                raise BlindPacketError("当前配置不允许 not_observed")
            levels_by_code[code] = None
            continue
        if _LEVEL_CELL_RE.match(raw_cell) is None:
            raise BlindPacketError("专家指标等级必须为 1–5 之间的整数")
        levels_by_code[code] = int(raw_cell)

    for code in STANDARD_CRITERIA:
        if code in row and code not in ai_criteria:
            extra_cell = row[code].strip()
            if extra_cell not in ("", "not_applicable"):
                raise BlindPacketError("非适用指标列禁止填写等级分值")

    dim_scores: dict[str, float | None] = {}
    active_dims: list[str] = []
    for dim in STANDARD_DIMENSIONS:
        dim_codes = [c for c in ai_criteria if _criterion_dimension(c) == dim]
        if not dim_codes:
            dim_scores[dim] = None
            continue
        active_dims.append(dim)
        missing_required = any(
            levels_by_code.get(code) is None
            and bool((ai_criteria[code] or {}).get("required", True))
            for code in dim_codes
        )
        if missing_required:
            dim_scores[dim] = None
            continue
        num = 0.0
        den = 0.0
        for code in dim_codes:
            lvl = levels_by_code.get(code)
            if lvl is None:
                continue
            weight_val = float((ai_criteria[code] or {}).get("weight", 1.0))
            num += weight_val * float(lvl)
            den += weight_val
        dim_scores[dim] = 25.0 * (num / den - 1.0) if den > 0.0 else None

    overall: float | None = None
    if active_dims and all(dim_scores[d] is not None for d in active_dims):
        w_num = 0.0
        w_den = 0.0
        for dim in active_dims:
            w = float(dim_weights.get(dim, 0.0))
            if w > 0.0:
                w_num += w * float(dim_scores[dim])  # type: ignore[arg-type]
                w_den += w
        if w_den > 0.0:
            overall = w_num / w_den

    return {
        "levels": levels_by_code,
        "dimensions": dim_scores,
        "overall": overall,
    }


def _build_reconciled_paired(reconciled_sessions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    by_participant: dict[str, dict[str, list[Mapping[str, Any]]]] = {}
    arms: dict[str, str] = {}
    for item in reconciled_sessions:
        tp = item.get("timepoint")
        if tp not in ("T0", "T4"):
            continue
        pseudo = item.get("studyPseudonym")
        arm = item.get("studyArm")
        if not isinstance(pseudo, str) or arm not in ("control", "intervention"):
            continue
        if pseudo in arms and arms[pseudo] != arm:
            raise BlindPacketError("同一受试者在不同盲评记录中的分组不一致")
        arms[pseudo] = arm
        by_participant.setdefault(pseudo, {"T0": [], "T4": []})[tp].append(item)

    paired: list[dict[str, Any]] = []
    for pseudo in sorted(by_participant.keys()):
        t0_items = [s for s in by_participant[pseudo]["T0"] if s.get("humanOverallScore") is not None]
        t4_items = [s for s in by_participant[pseudo]["T4"] if s.get("humanOverallScore") is not None]
        if not t0_items or not t4_items:
            continue

        def _agg(items: list[Mapping[str, Any]], prefix: str) -> dict[str, Any]:
            forms = sorted({str(s["formId"]) for s in items if s.get("formId")})
            form_val = forms[0] if len(forms) == 1 else ("+".join(forms) if forms else "")
            overalls = [float(s["humanOverallScore"]) for s in items if s.get("humanOverallScore") is not None]
            res: dict[str, Any] = {
                f"{prefix}FormId": form_val,
                f"{prefix}_overallScore": sum(overalls) / len(overalls) if overalls else None,
            }
            for dim in STANDARD_DIMENSIONS:
                vals = [
                    float(s["humanDimensions"][dim])
                    for s in items
                    if (s.get("humanDimensions") or {}).get(dim) is not None
                ]
                res[f"{prefix}_{dim}"] = sum(vals) / len(vals) if vals else None
            return res

        arm = arms[pseudo]
        paired.append(
            {
                "studyPseudonym": pseudo,
                "studyArm": arm,
                "groupCode": 0 if arm == "control" else 1,
                **_agg(t0_items, "pre"),
                **_agg(t4_items, "post"),
            }
        )
    return paired


def collect_rater_sheets(
    sheet_paths: str | Path | Sequence[str | Path],
    key_map_path: str | Path,
    *,
    dimension_weights: Mapping[str, float] | None = None,
    allow_not_observed: bool = True,
    eligible_digests: set[str] | None = None,
) -> ReconciledRatings:
    """回收并校验 2+ 位双盲专家评分表，按私钥映射表对账并计算人评均分与一致性矩阵。"""
    if isinstance(sheet_paths, (str, Path)):
        paths = [sheet_paths]
    else:
        paths = list(sheet_paths)
    if not paths:
        raise BlindPacketError("至少需要提供一个专家评分 CSV 文件")

    weights = dict(DEFAULT_DIMENSION_WEIGHTS)
    if dimension_weights is not None:
        for k, v in dimension_weights.items():
            if isinstance(v, bool) or not isinstance(v, Real) or not math.isfinite(float(v)) or float(v) < 0.0:
                raise BlindPacketError("维度权重必须为非负有限实数")
            weights[str(k)] = float(v)

    key_map = _load_key_map(key_map_path)
    expected_blind_ids = set(key_map.keys())

    ratings_by_rater: dict[str, dict[str, dict[str, Any]]] = {}
    for sp in paths:
        for row in _read_rater_csv(sp):
            rater_id = row["raterId"].strip()
            blind_id = row["blindId"].strip()
            if not rater_id:
                raise BlindPacketError("专家评分表存在空 raterId")
            if blind_id not in expected_blind_ids:
                raise BlindPacketError("专家评分表包含未知 blindId")
            meta = key_map[blind_id]
            if "taskCode" in row and row["taskCode"].strip() and row["taskCode"].strip() != str(meta.get("taskCode", "")):
                raise BlindPacketError("专家评分表 taskCode 与盲评映射不一致")

            rater_bucket = ratings_by_rater.setdefault(rater_id, {})
            if blind_id in rater_bucket:
                raise BlindPacketError("存在重复的 (raterId, blindId) 评分记录")
            rater_bucket[blind_id] = _score_rater_row(
                row, meta, weights, allow_not_observed=allow_not_observed
            )

    raters = sorted(ratings_by_rater.keys())
    if len(raters) < 2:
        raise BlindPacketError("双盲评分对账至少需要 2 位独立专家评分者")

    for rater_id in raters:
        if set(ratings_by_rater[rater_id].keys()) != expected_blind_ids:
            raise BlindPacketError("存在专家漏评部分 blindId，无法进行完整对账")

    reconciled_sessions: list[dict[str, Any]] = []
    inter_overall: list[list[float]] = []
    inter_dims: dict[str, list[list[float]]] = {d: [] for d in STANDARD_DIMENSIONS}
    ai_vs_human_overall: list[list[float]] = []
    ai_vs_human_dims: dict[str, list[list[float]]] = {d: [] for d in STANDARD_DIMENSIONS}

    for blind_id in sorted(expected_blind_ids):
        meta = key_map[blind_id]
        eligible = eligible_digests is None or meta["sessionDigest"] in eligible_digests
        per_rater_scores = {r: ratings_by_rater[r][blind_id] for r in raters}

        rater_overalls = [per_rater_scores[r]["overall"] for r in raters]
        if all(val is not None for val in rater_overalls):
            float_overalls = [float(val) for val in rater_overalls]
            human_overall: float | None = sum(float_overalls) / len(float_overalls)
            if eligible:
                inter_overall.append(float_overalls)
        else:
            human_overall = None

        human_dims: dict[str, float | None] = {}
        ai_dims = meta.get("aiDimensions") or {}
        for dim in STANDARD_DIMENSIONS:
            dim_vals = [per_rater_scores[r]["dimensions"].get(dim) for r in raters]
            if all(val is not None for val in dim_vals):
                float_dims = [float(val) for val in dim_vals]
                h_dim = sum(float_dims) / len(float_dims)
                human_dims[dim] = h_dim
                if eligible:
                    inter_dims[dim].append(float_dims)
                ai_dim_score = ai_dims.get(dim)
                if eligible and ai_dim_score is not None:
                    ai_vs_human_dims[dim].append([float(ai_dim_score), h_dim])
            else:
                human_dims[dim] = None

        ai_overall = meta.get("aiOverallScore")
        if eligible and ai_overall is not None and human_overall is not None:
            ai_vs_human_overall.append([float(ai_overall), human_overall])

        reconciled_sessions.append(
            {
                "blindId": blind_id,
                "packageId": meta.get("packageId"),
                "studyPseudonym": meta.get("studyPseudonym"),
                "studyArm": meta.get("studyArm"),
                "timepoint": meta.get("timepoint"),
                "formId": meta.get("formId"),
                "controlledMode": meta.get("controlledMode"),
                "sessionDigest": meta.get("sessionDigest"),
                "scenarioStableKey": meta.get("scenarioStableKey"),
                "taskCode": meta.get("taskCode"),
                "releaseVersion": meta.get("releaseVersion"),
                "roleStableKey": meta.get("roleStableKey"),
                "aiOverallScore": ai_overall,
                "aiDimensions": dict(ai_dims),
                "humanOverallScore": human_overall,
                "humanDimensions": human_dims,
                "perRater": per_rater_scores,
            }
        )

    # 保留全体对账记录以核对映射表，统计矩阵和配对只使用同一批准集合。
    paired_rows = _build_reconciled_paired([
        row for row in reconciled_sessions
        if eligible_digests is None or row["sessionDigest"] in eligible_digests
    ])
    return ReconciledRatings(
        raters=raters,
        reconciled_sessions=reconciled_sessions,
        inter_rater_overall_matrix=inter_overall,
        inter_rater_dim_matrices=inter_dims,
        ai_vs_human_overall_matrix=ai_vs_human_overall,
        ai_vs_human_dim_matrices=ai_vs_human_dims,
        paired_rows=paired_rows,
    )


reconcile_rater_sheets = collect_rater_sheets


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "错误：命令行参数无效；请使用 --help 查看用法。\n")


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(
        prog="blind_packet.py",
        description="双盲专家评分包生成与多评委回收对账工具",
        allow_abbrev=False,
    )
    parser.add_argument("command", choices=("generate", "collect"))
    parser.add_argument("--input", nargs="+", help="已校验研究回执路径（generate 使用）")
    parser.add_argument("--out-dir", help="盲评包输出目录（generate 使用）")
    parser.add_argument("--key-map", help="盲评私钥映射表 JSON 路径")
    parser.add_argument("--seed", type=int, help="可选随机打乱种子（generate 使用）")
    parser.add_argument("--raters", nargs="+", help="专家评分 CSV 路径（collect 使用）")
    parser.add_argument("--out", help="可选对账结果 JSON 输出路径（collect 使用）")
    args = parser.parse_args(argv)

    try:
        if args.command == "generate":
            if not args.input or not args.out_dir or not args.out_dir.strip():
                raise BlindPacketError("generate 需要指定 --input 与 --out-dir")
            if args.raters is not None or args.out is not None:
                raise BlindPacketError("generate 不接受 collect 专属选项")
            imported = import_receipts(args.input)
            paths = generate_blind_packets(
                imported,
                out_dir=args.out_dir,
                key_map_path=args.key_map,
                seed=args.seed,
            )
            print(f"generated blind_items={len(imported.sessions)} packet={paths['blind_packet_json'].name}")
        else:
            if not args.key_map or not args.raters:
                raise BlindPacketError("collect 需要指定 --key-map 与 --raters")
            if args.input is not None or args.out_dir is not None or args.seed is not None:
                raise BlindPacketError("collect 不接受 generate 专属选项")
            reconciled = collect_rater_sheets(args.raters, args.key_map)
            payload = {
                "schemaVersion": "reconciled-ratings.v1",
                "raters": reconciled.raters,
                "itemCount": len(reconciled.reconciled_sessions),
                "pairedCount": len(reconciled.paired_rows),
                "reconciledSessions": reconciled.reconciled_sessions,
            }
            if args.out:
                out_path = Path(args.out)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                    encoding="utf-8",
                )
            print(
                f"collected raters={len(reconciled.raters)} "
                f"items={len(reconciled.reconciled_sessions)} paired={len(reconciled.paired_rows)}"
            )
    except (BlindPacketError, ReceiptVerificationError, ValueError, TypeError):
        print("错误：双盲评分包生成或回收对账失败；请核对输入回执、映射表与评分等级。", file=sys.stderr)
        return 2
    except OSError:
        print("错误：无法读写指定文件或目录。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
