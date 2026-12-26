"""双盲专家评分包生成、回收校验与人机一致性矩阵对齐工具（仅 Python 标准库）。

对应 docs/delivery-and-study.md §4.1（独立双盲人评、仲裁前人评均分）与
contracts/schemas/rubric.schema.json（1–5 级量表，1/3/5 锚点，2/4 中间表现，
维度分 = 25 * (weightedMeanLevel - 1)）。
"""

from __future__ import annotations

import argparse
import csv
import hashlib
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


class BlindMappingError(BlindPacketError):
    """盲评映射数据与本批导入回执不一致。"""


@dataclass(frozen=True)
class ReconciledRatings:
    raters: list[str]
    reconciled_sessions: list[dict[str, Any]]
    inter_rater_overall_matrix: list[list[float]]
    inter_rater_dim_matrices: dict[str, list[list[float]]]
    ai_vs_human_overall_matrix: list[list[float]]
    ai_vs_human_dim_matrices: dict[str, list[list[float]]]
    paired_rows: list[dict[str, Any]]
    # 各矩阵的缺失模式可以不同。仅在内存中对齐行号与受试者，不把假名写入统计报告。
    inter_rater_subjects: dict[str, list[str]]
    ai_vs_human_subjects: dict[str, list[str]]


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


def _mapping_entry(
    sess: Mapping[str, Any], active_criteria: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """生成私有映射，汇总时由原回执重建同一组字段核对。"""
    return {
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


def _blind_item(sess: Mapping[str, Any], blind_id: str, codes: list[str]) -> dict[str, Any]:
    """评委材料只取本次题号、适用指标和实际确认的逐轮文本。"""
    for field in ("scenarioStableKey", "roleStableKey", "taskCode"):
        if not re.fullmatch(r"\w[\w.:-]*", str(sess[field])):
            raise BlindPacketError("盲评条目编号格式错误")
    if not set(codes) <= set(STANDARD_CRITERIA) or len(codes) != len(set(codes)):
        raise BlindPacketError("盲评指标必须存在于评分模板且不重复")
    return {
        "blindId": blind_id,
        "scenarioStableKey": str(sess["scenarioStableKey"]),
        "taskCode": str(sess["taskCode"]),
        "roleStableKey": str(sess["roleStableKey"]),
        "criteriaCodes": codes,
        "transcriptTurns": [
            {
                "turnIndex": int(turn["turnIndex"]),
                "rolePrompt": str(turn["rolePrompt"]),
                "userConfirmedText": str(turn["userConfirmedText"]),
            }
            for turn in sess.get("transcriptTurns") or []
        ],
    }


def _item_digest(session_digest: str, item: Mapping[str, Any]) -> str:
    # sessionDigest 只标识会话及报告，独立核对发放时的盲号、题文和作答。
    text = json.dumps([session_digest, item], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _literal_text(text: str) -> str:
    """将多行作答作为缩进代码块展示，避免标题、图像及链接改变阅读材料。"""
    return "\n".join("    " + line for line in text.splitlines()) if text else "    （空）"


def _packet_paths(dest: Path, requested: str | Path | None) -> Path:
    public = dest.resolve()
    if not public.name or (public.exists() and (not public.is_dir() or any(public.iterdir()))):
        raise BlindPacketError("请为本批盲评指定新目录或空目录")
    private = Path(requested) if requested is not None else (
        public.with_name(public.name + "-private") / "blind_key_map.json"
    )
    if private.resolve().is_relative_to(public) or private.exists() or private.is_symlink():
        raise BlindPacketError("请在发放目录以外指定新的私有映射文件")
    return private


def generate_blind_packets(
    imported_or_sessions: ImportedStudyData | Sequence[dict[str, Any]],
    *,
    out_dir: str | Path,
    key_map_path: str | Path | None = None,
    seed: int | None = None,
    rating_page: bool = False,
) -> dict[str, Path]:
    """生成双盲专家评分包（脱除受试者假名、分组、时间点、题组、AI 分数与声学特征）及独立私钥映射。"""
    sessions = _extract_sessions(imported_or_sessions)
    dest = Path(out_dir)
    key_map_file = _packet_paths(dest, key_map_path)
    # seed 只控制题序。即使同批重新发放也不可沿用上一批的评分表。
    batch_id = secrets.token_hex(8)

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
        f"发放批次 {batch_id}。请仅使用随本批提供的评分表。",
        "请独立评分，不在评分表内填写真实姓名或复制作答原文。",
        "",
    ]

    for pos, src_idx in enumerate(indices, start=1):
        sess = sessions[src_idx]
        blind_id = f"BLIND-{batch_id}-{pos:04d}"
        active_criteria = _active_criteria_for_session(sess)
        active_codes = [c["code"] for c in active_criteria]
        active_code_set = set(active_codes)

        item = _blind_item(sess, blind_id, active_codes)
        blind_items.append(item)
        key_mapping[blind_id] = {
            **_mapping_entry(sess, active_criteria),
            "itemDigest": _item_digest(sess["sessionDigest"], item),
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
        for turn in item["transcriptTurns"]:
            md_lines.extend([
                f"**第 {turn['turnIndex']} 轮角色提示**", "", _literal_text(turn["rolePrompt"]), "",
                "**受试者确认作答**", "", _literal_text(turn["userConfirmedText"]), "",
            ])
        md_lines.append("---")
        md_lines.append("")

    packet_obj = {
        "schemaVersion": "blind-packet.v1",
        "scale": {"min": 1, "max": 5, "anchors": [1, 3, 5]},
        "items": blind_items,
    }
    key_map_obj = {
        "schemaVersion": "blind-key-map.v2",
        "batchId": batch_id,
        "mapping": key_mapping,
    }

    packet_json_path = dest / "blind_packet.json"
    packet_md_path = dest / "blind_packet.md"
    template_csv_path = dest / "rater_sheet_template.csv"

    html = None
    if rating_page:
        if __package__:
            from . import blind_rating
        else:
            import blind_rating
        for sess in sessions:
            version = sess.get("releaseVersion")
            if type(version) is not int or version < 1:
                raise BlindPacketError("评分页需有明确的发布版本")
            code = sess["scenarioStableKey"].upper() + (f"-v{version}" if version > 1 else "")
            if code != sess["taskCode"]:
                raise BlindPacketError("评分页的任务编号和发布版本不一致")
        try:
            html = blind_rating.rating_page(blind_items, batch_id, STANDARD_CRITERIA)
        except (ValueError, KeyError, TypeError) as exc:
            raise BlindPacketError("请核对本批发布题库和逐轮文本") from exc

    packet = json.dumps(packet_obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    private = json.dumps(key_map_obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    dest.mkdir(parents=True, exist_ok=True)
    key_map_file.parent.mkdir(parents=True, exist_ok=True)
    with key_map_file.open("x", encoding="utf-8") as handle:
        handle.write(private)
    with packet_json_path.open("x", encoding="utf-8") as handle:
        handle.write(packet)
    with packet_md_path.open("x", encoding="utf-8") as handle:
        handle.write("\n".join(md_lines))
    with template_csv_path.open("x", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["raterId", "blindId", "taskCode", *STANDARD_CRITERIA, "notes"])
        writer.writerows(csv_rows)

    paths = {
        "blind_packet_json": packet_json_path,
        "blind_packet_md": packet_md_path,
        "rater_sheet_template_csv": template_csv_path,
        "blind_key_map_json": key_map_file,
    }
    if html is not None:
        paths["rating_page"] = dest / "blind_rating.html"
        with paths["rating_page"].open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(html)
    return paths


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
    if not isinstance(obj, dict) or obj.get("schemaVersion") not in ("blind-key-map.v1", "blind-key-map.v2"):
        raise BlindPacketError("盲评映射文件 schemaVersion 无效")
    mapping = obj.get("mapping")
    if not isinstance(mapping, dict) or not mapping or not all(isinstance(v, dict) for v in mapping.values()):
        raise BlindPacketError("盲评映射文件 mapping 必须为非空对象字典")
    if obj["schemaVersion"] == "blind-key-map.v2":
        batch = obj.get("batchId")
        if not isinstance(batch, str) or not re.fullmatch("[0-9a-f]{16}", batch):
            raise BlindMappingError("盲评映射缺少有效的发放批次")
        if set(mapping) != {f"BLIND-{batch}-{pos:04d}" for pos in range(1, len(mapping) + 1)}:
            raise BlindMappingError("盲评编号与本批发放范围不一致")
        if any(not re.fullmatch("[0-9a-f]{64}", str(entry.get("itemDigest"))) for entry in mapping.values()):
            raise BlindMappingError("盲评映射缺少发放内容摘要")
    elif any(not re.fullmatch("BLIND-[0-9]{4,}", bid) or "itemDigest" in entry
             for bid, entry in mapping.items()):
        raise BlindMappingError("旧版映射只能核对原版流水号评分表")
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
        t0_items = by_participant[pseudo]["T0"]
        t4_items = by_participant[pseudo]["T4"]
        # 先检查整卷。缺一场人评综合分时，不能用另一题的成绩代替整卷。
        if not t0_items or not t4_items or any(
            item.get("humanOverallScore") is None for item in t0_items + t4_items
        ):
            continue

        def _agg(items: list[Mapping[str, Any]], prefix: str) -> dict[str, Any]:
            forms = sorted({str(s["formId"]) for s in items if s.get("formId")})
            form_val = forms[0] if len(forms) == 1 else ("+".join(forms) if forms else "")
            overalls = [float(s["humanOverallScore"]) for s in items]
            res: dict[str, Any] = {
                f"{prefix}FormId": form_val,
                f"{prefix}_overallScore": math.fsum(overalls) / len(items),
            }
            for dim in STANDARD_DIMENSIONS:
                vals = [
                    float(s["humanDimensions"][dim])
                    for s in items
                    if (s.get("humanDimensions") or {}).get(dim) is not None
                ]
                # 已逐场校验综合分。旧卷可能根本未绑定某维度，只在适用题间平均。
                res[f"{prefix}_{dim}"] = math.fsum(vals) / len(vals) if vals else None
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
    source_sessions: Sequence[Mapping[str, Any]] | None = None,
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
    if source_sessions is not None:
        # 检查整批映射，再使用其中的 AI 评分、指标权重及分组计算统计量。
        remaining = {s["sessionDigest"]: s for s in source_sessions}
        for blind_id, entry in key_map.items():
            digest = entry.get("sessionDigest")
            source = remaining.pop(digest, None) if isinstance(digest, str) else None
            if source is None:
                raise BlindMappingError("盲评映射中的会话重复或不属于本批回执")
            criteria = _active_criteria_for_session(source)
            expected = _mapping_entry(source, criteria)
            if "itemDigest" in entry:
                item = _blind_item(source, blind_id, [c["code"] for c in criteria])
                expected["itemDigest"] = _item_digest(digest, item)
            if entry != expected:
                raise BlindMappingError("盲评映射中的施测信息、发放内容或评分与原回执不一致")
        if remaining:
            raise BlindMappingError("盲评映射未覆盖本批全部会话")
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
            task_code = row.get("taskCode", "").strip()
            if ("itemDigest" in meta or task_code) and task_code != str(meta.get("taskCode", "")):
                raise BlindPacketError("专家评分表 taskCode 与盲评映射不一致")

            rater_bucket = ratings_by_rater.setdefault(rater_id, {})
            if blind_id in rater_bucket:
                raise BlindPacketError("同一评委对同一份作答重复评分，请检查是否多次导入同一张表")
            rater_bucket[blind_id] = _score_rater_row(
                row, meta, weights, allow_not_observed=allow_not_observed
            )

    raters = sorted(ratings_by_rater.keys())
    if len(raters) < 2:
        raise BlindPacketError("双盲评分对账至少需要 2 位独立专家评分者")

    for rater_id in raters:
        if set(ratings_by_rater[rater_id].keys()) != expected_blind_ids:
            raise BlindPacketError("存在漏评，请核对每位评委是否交回了本批全部作答的评分行")

    reconciled_sessions: list[dict[str, Any]] = []
    inter_overall: list[list[float]] = []
    inter_dims: dict[str, list[list[float]]] = {d: [] for d in STANDARD_DIMENSIONS}
    ai_vs_human_overall: list[list[float]] = []
    ai_vs_human_dims: dict[str, list[list[float]]] = {d: [] for d in STANDARD_DIMENSIONS}

    inter_subjects: dict[str, list[str]] = {key: [] for key in ("overall", *STANDARD_DIMENSIONS)}
    ai_subjects: dict[str, list[str]] = {key: [] for key in ("overall", *STANDARD_DIMENSIONS)}
    for blind_id in sorted(expected_blind_ids):
        meta = key_map[blind_id]
        eligible = eligible_digests is None or meta["sessionDigest"] in eligible_digests
        subject = str(meta.get("studyPseudonym") or "")
        per_rater_scores = {r: ratings_by_rater[r][blind_id] for r in raters}

        rater_overalls = [per_rater_scores[r]["overall"] for r in raters]
        if all(val is not None for val in rater_overalls):
            float_overalls = [float(val) for val in rater_overalls]
            human_overall: float | None = sum(float_overalls) / len(float_overalls)
            if eligible:
                inter_overall.append(float_overalls)
                inter_subjects["overall"].append(subject)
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
                    inter_subjects[dim].append(subject)
                ai_dim_score = ai_dims.get(dim)
                if eligible and ai_dim_score is not None:
                    ai_vs_human_dims[dim].append([float(ai_dim_score), h_dim])
                    ai_subjects[dim].append(subject)
            else:
                human_dims[dim] = None

        ai_overall = meta.get("aiOverallScore")
        if eligible and ai_overall is not None and human_overall is not None:
            ai_vs_human_overall.append([float(ai_overall), human_overall])
            ai_subjects["overall"].append(subject)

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
        inter_rater_subjects=inter_subjects,
        ai_vs_human_subjects=ai_subjects,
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
    parser.add_argument("--key-map", help="盲评私有映射 JSON。默认生成在输出目录旁的 <目录名>-private 文件夹")
    parser.add_argument("--rating-page", action="store_true", help="核对已发布题库并生成离线盲评填写页")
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
                rating_page=args.rating_page,
            )
            print(f"generated blind_items={len(imported.sessions)} packet={paths['blind_packet_json'].name}")
            if args.key_map is None:
                print("私有映射已单独保存在输出目录同级的 <目录名>-private/blind_key_map.json，请勿随评委材料发放。")
        else:
            if not args.key_map or not args.raters:
                raise BlindPacketError("collect 需要指定 --key-map 与 --raters")
            if args.input is not None or args.out_dir is not None or args.seed is not None or args.rating_page:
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
    except BlindPacketError as exc:
        print(f"错误：双盲评分包生成或回收对账失败。{exc}。", file=sys.stderr)
        return 2
    except (ReceiptVerificationError, ValueError, TypeError):
        print("错误：双盲评分包生成或回收对账失败；请核对输入回执、映射表与评分等级。", file=sys.stderr)
        return 2
    except OSError:
        print("错误：无法读写指定文件或目录。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
