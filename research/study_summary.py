"""端到端离线研究统计汇总脚本（仅 Python 标准库）。

串联：
1. 研究回执包完整性校验、脱敏扫描与配对（receipt_importer.py）
2. 可选双盲专家评分表回收、人评均分与一致性矩阵（blind_packet.py）
3. 逐维 Cronbach's α + Feldt 95% CI、ICC(A,1) + 95% CI、ANCOVA 推断 + Holm 校正（metrics.py）
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Mapping, Sequence
from numbers import Real
from pathlib import Path
from typing import Any

try:
    from .blind_packet import BlindPacketError, collect_rater_sheets
    from .metrics import ancova_analysis, cronbach_alpha_ci, holm_bonferroni, icc_a1_ci
    from .receipt_importer import (
        ReceiptVerificationError,
        STANDARD_DIMENSIONS,
        import_receipts,
    )
except ImportError:
    _RESEARCH_DIR = str(Path(__file__).resolve().parent)
    if _RESEARCH_DIR not in sys.path:
        sys.path.insert(0, _RESEARCH_DIR)
    from blind_packet import BlindPacketError, collect_rater_sheets
    from metrics import ancova_analysis, cronbach_alpha_ci, holm_bonferroni, icc_a1_ci
    from receipt_importer import (
        ReceiptVerificationError,
        STANDARD_DIMENSIONS,
        import_receipts,
    )


class StudySummaryError(ValueError):
    """研究汇总管线参数、配对或统计计算错误。"""


def _validate_unit_float(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise StudySummaryError(f"{name} 必须为 (0, 1) 区间内的有限实数")
    num = float(value)
    if not math.isfinite(num) or not (0.0 < num < 1.0):
        raise StudySummaryError(f"{name} 必须为 (0, 1) 区间内的有限实数")
    return num


def _compute_per_dimension_alpha(
    sessions: Sequence[dict[str, Any]],
    *,
    confidence: float,
) -> dict[str, dict[str, Any]]:
    # 对 T0/T4 按 (studyPseudonym, timepoint) 聚合等值题组（如 Form A = I01 + C01-v4），
    # 对 practice 按单个会话聚合，以获取每维完整的行为指标矩阵。
    units: dict[tuple[str, ...], dict[str, int]] = {}
    for sess in sessions:
        tp = str(sess.get("timepoint", ""))
        pseudo = str(sess.get("studyPseudonym", ""))
        if tp in ("T0", "T4"):
            unit_key = (pseudo, tp)
        else:
            unit_key = (pseudo, tp, str(sess.get("sessionDigest", "")))
        bucket = units.setdefault(unit_key, {})
        for crit in sess.get("criteria") or []:
            if crit.get("status") == "observed" and crit.get("level") is not None:
                bucket[str(crit["code"])] = int(crit["level"])

    results: dict[str, dict[str, Any]] = {}
    for dim in STANDARD_DIMENSIONS:
        prefix = f"{dim}."
        all_codes = sorted({code for unit in units.values() for code in unit if code.startswith(prefix)})
        if len(all_codes) < 2:
            results[dim] = {
                "status": "undefined",
                "reason": "可用指标条目数少于 2（k < 2）",
                "n": 0,
                "k": len(all_codes),
            }
            continue

        # 优先取包含全部维度条目的完整观测单元；若不足 2 条，则退化为覆盖 >=2 个单元的公共条目子集。
        complete_rows = [
            [float(unit[code]) for code in all_codes]
            for unit in units.values()
            if all(code in unit for code in all_codes)
        ]
        used_codes = all_codes
        if len(complete_rows) < 2:
            common_codes = [
                code for code in all_codes
                if sum(1 for unit in units.values() if code in unit) >= 2
            ]
            if len(common_codes) >= 2:
                candidate_rows = [
                    [float(unit[code]) for code in common_codes]
                    for unit in units.values()
                    if all(code in unit for code in common_codes)
                ]
                if len(candidate_rows) >= 2:
                    complete_rows = candidate_rows
                    used_codes = common_codes

        if len(complete_rows) < 2:
            results[dim] = {
                "status": "undefined",
                "reason": "完整观测单元少于 2（n < 2）",
                "n": len(complete_rows),
                "k": len(used_codes),
            }
            continue

        try:
            alpha_res = cronbach_alpha_ci(complete_rows, confidence=confidence)
        except ValueError as exc:
            results[dim] = {
                "status": "undefined",
                "reason": str(exc),
                "n": len(complete_rows),
                "k": len(used_codes),
            }
        else:
            results[dim] = {
                "status": "ok",
                "items": used_codes,
                **alpha_res,
            }
    return results


def _safe_icc_ci(matrix: Sequence[Sequence[float]], *, confidence: float) -> dict[str, Any]:
    if len(matrix) < 2 or not matrix[0] or len(matrix[0]) < 2:
        return {
            "status": "undefined",
            "reason": "有效配对目标数或评委数不足（需 n >= 2 且 k >= 2）",
            "n": len(matrix),
            "k": len(matrix[0]) if matrix else 0,
        }
    try:
        res = icc_a1_ci(matrix, confidence=confidence)
    except ValueError as exc:
        return {
            "status": "undefined",
            "reason": str(exc),
            "n": len(matrix),
            "k": len(matrix[0]),
        }
    return {"status": "ok", **res}


def _safe_ancova(
    paired_rows: Sequence[dict[str, Any]],
    pre_key: str,
    post_key: str,
    *,
    include_form_covariate: bool,
    confidence: float,
) -> dict[str, Any]:
    complete = [
        row for row in paired_rows
        if row.get(pre_key) is not None and row.get(post_key) is not None
    ]
    if len(complete) < 4:
        return {
            "status": "undefined",
            "reason": "完整前后测配对样本不足 4 人",
            "n": len(complete),
        }

    pre = [float(row[pre_key]) for row in complete]
    post = [float(row[post_key]) for row in complete]
    group = [int(row["groupCode"]) for row in complete]
    forms = [str(row.get("preFormId") or "") for row in complete]

    use_strata = include_form_covariate and all(forms) and len(set(forms)) >= 2
    strata = [forms] if use_strata else None
    try:
        res = ancova_analysis(
            pre,
            post,
            group,
            strata=strata,
            confidence=confidence,
        )
    except ValueError as exc:
        return {
            "status": "undefined",
            "reason": str(exc),
            "n": len(complete),
            "form_covariate_used": use_strata,
        }
    return {
        "status": "ok",
        "form_covariate_used": use_strata,
        **res,
    }


def _validate_reconciled_consistency(
    imported_sessions: Sequence[Mapping[str, Any]],
    reconciled_sessions: Sequence[Mapping[str, Any]],
) -> None:
    imported_by_digest: dict[str, Mapping[str, Any]] = {}
    for sess in imported_sessions:
        digest = sess.get("sessionDigest")
        if not isinstance(digest, str) or not digest:
            raise StudySummaryError("导入回执缺少有效的 sessionDigest")
        imported_by_digest[digest] = sess

    reconciled_digests: set[str] = set()
    for rec_sess in reconciled_sessions:
        digest = rec_sess.get("sessionDigest")
        if not isinstance(digest, str) or not digest or digest not in imported_by_digest:
            raise StudySummaryError("双盲映射表中的 sessionDigest 与导入研究回执不匹配")
        if digest in reconciled_digests:
            raise StudySummaryError("双盲映射表中存在重复的 sessionDigest")
        reconciled_digests.add(digest)

        imp_sess = imported_by_digest[digest]
        for field in ("studyPseudonym", "timepoint", "taskCode", "studyArm"):
            if rec_sess.get(field) != imp_sess.get(field):
                raise StudySummaryError("双盲映射表与导入研究回执的受试者或任务元数据不一致")
        if rec_sess.get("packageId") is not None and rec_sess.get("packageId") != imp_sess.get("packageId"):
            raise StudySummaryError("双盲映射表与导入研究回执的回执包标识不一致")

    if reconciled_digests != set(imported_by_digest.keys()):
        raise StudySummaryError("导入研究回执与双盲映射表包含的会话集合不一致")


def summarize_study(
    receipt_sources: str | Path | Sequence[str | Path],
    *,
    key_map_path: str | Path | None = None,
    rater_sheets: Sequence[str | Path] = (),
    include_form_covariate: bool = True,
    alpha: float = 0.05,
    confidence: float = 0.95,
    demo: bool = False,
) -> dict[str, Any]:
    """执行端到端离线研究统计复算，返回符合 study-summary.v1 结构的有限实数报告。"""
    alpha_val = _validate_unit_float(alpha, "alpha")
    conf_val = _validate_unit_float(confidence, "confidence")

    has_key_map = key_map_path is not None
    has_raters = bool(rater_sheets)
    if has_key_map != has_raters:
        raise StudySummaryError("key_map_path 与 rater_sheets 必须同时提供或同时省略")

    imported = import_receipts(receipt_sources, demo=demo)
    eligible = set(imported.admission["includedDigests"])
    selected = [s for s in imported.sessions if s["sessionDigest"] in eligible]
    per_dim_alpha = _compute_per_dimension_alpha(selected, confidence=conf_val)

    inter_rater_icc: dict[str, Any] | None = None
    ai_vs_human_icc: dict[str, Any] | None = None
    if has_key_map and has_raters:
        assert key_map_path is not None
        reconciled = collect_rater_sheets(rater_sheets, key_map_path, eligible_digests=eligible)
        _validate_reconciled_consistency(imported.sessions, reconciled.reconciled_sessions)
        inter_rater_icc = {
            "raters": reconciled.raters,
            "overall": _safe_icc_ci(reconciled.inter_rater_overall_matrix, confidence=conf_val),
            "dimensions": {
                dim: _safe_icc_ci(reconciled.inter_rater_dim_matrices[dim], confidence=conf_val)
                for dim in STANDARD_DIMENSIONS
            },
        }
        ai_vs_human_icc = {
            "overall": _safe_icc_ci(reconciled.ai_vs_human_overall_matrix, confidence=conf_val),
            "dimensions": {
                dim: _safe_icc_ci(reconciled.ai_vs_human_dim_matrices[dim], confidence=conf_val)
                for dim in STANDARD_DIMENSIONS
            },
        }
        paired_rows = reconciled.paired_rows
        primary_source = "human_blind_mean"
    else:
        paired_rows = imported.paired_rows
        primary_source = "ai_score" if demo else "missing_human_ratings"

    def compare(score: str) -> dict[str, Any]:
        if primary_source == "missing_human_ratings":
            return {"status": "undefined", "reason": "正式主结局需要双盲专家评分"}
        return _safe_ancova(
            paired_rows,
            f"pre_{score}",
            f"post_{score}",
            include_form_covariate=include_form_covariate,
            confidence=conf_val,
        )

    ancova_primary = compare("overallScore")
    ancova_dimensions = {dim: compare(dim) for dim in STANDARD_DIMENSIONS}

    valid_dims = [dim for dim in STANDARD_DIMENSIONS if ancova_dimensions[dim].get("status") == "ok"]
    holm_summary: dict[str, Any] | None = None
    if valid_dims:
        raw_ps = [float(ancova_dimensions[dim]["p_value"]) for dim in valid_dims]
        holm_res = holm_bonferroni(raw_ps, alpha=alpha_val)
        for idx, dim in enumerate(valid_dims):
            ancova_dimensions[dim]["p_adjusted_holm"] = holm_res["adjusted_p_values"][idx]
            ancova_dimensions[dim]["rejected_holm"] = holm_res["rejected"][idx]
        holm_summary = {
            "dimensions": valid_dims,
            **holm_res,
        }

    summary: dict[str, Any] = {
        "schemaVersion": "study-summary.v1",
        "admission": imported.admission,
        "counts": {
            "packages": len(imported.packages),
            "sessions": len(imported.sessions),
            "pairedParticipants": len(paired_rows),
            "controlParticipants": sum(1 for row in paired_rows if row.get("groupCode") == 0),
            "interventionParticipants": sum(1 for row in paired_rows if row.get("groupCode") == 1),
        },
        "alpha": alpha_val,
        "confidence": conf_val,
        "primaryOutcomeSource": primary_source,
        "perDimensionCronbachAlpha": per_dim_alpha,
        "interRaterIcc": inter_rater_icc,
        "aiVsHumanIcc": ai_vs_human_icc,
        "ancovaPrimary": ancova_primary,
        "ancovaDimensions": ancova_dimensions,
        "holmCorrection": holm_summary,
    }
    # 强制确认零 NaN/Infinity 泄漏
    json.dumps(summary, ensure_ascii=False, allow_nan=False)
    return summary


def format_study_summary_text(summary: dict[str, Any]) -> str:
    counts = summary["counts"]
    lines = [
        f"研究汇总报告 ({summary['schemaVersion']})",
        "演示数据，仅用于流程验证" if summary["admission"]["mode"] == "demo" else "正式分析",
        f"纳入 {summary['admission']['includedSessions']} 场，排除 {summary['admission']['excludedSessions']} 场",
        (
            f"样本统计: packages={counts['packages']}, sessions={counts['sessions']}, "
            f"paired={counts['pairedParticipants']} "
            f"(control={counts['controlParticipants']}, intervention={counts['interventionParticipants']})"
        ),
        f"主结局来源: {summary['primaryOutcomeSource']}",
    ]
    prim = summary["ancovaPrimary"]
    if prim.get("status") == "ok":
        lines.append(
            f"主比较 ANCOVA: d={prim['d']:.4f} (95% CI [{prim['ci_low_d']:.4f}, {prim['ci_high_d']:.4f}]), "
            f"p={prim['p_value']:.6g}, t={prim['t_stat']:.4f}, df={prim['df']}"
        )
    else:
        lines.append(f"主比较 ANCOVA: undefined ({prim.get('reason')})")

    if summary.get("aiVsHumanIcc"):
        ov = summary["aiVsHumanIcc"]["overall"]
        if ov.get("status") == "ok":
            lines.append(
                f"AI 对人一致性 ICC(A,1): {ov['icc_a1']:.4f} "
                f"(95% CI [{ov['ci_low']:.4f}, {ov['ci_high']:.4f}], n={int(ov['n'])})"
            )
        else:
            lines.append(f"AI 对人一致性 ICC(A,1): undefined ({ov.get('reason')})")

    lines.append("逐维 Cronbach's α:")
    for dim in STANDARD_DIMENSIONS:
        entry = summary["perDimensionCronbachAlpha"][dim]
        if entry.get("status") == "ok":
            lines.append(
                f"  {dim}: α={entry['alpha']:.4f} "
                f"(95% CI [{entry['ci_low']:.4f}, {entry['ci_high']:.4f}], n={int(entry['n'])}, k={int(entry['k'])})"
            )
        else:
            lines.append(f"  {dim}: undefined ({entry.get('reason')})")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "错误：命令行参数无效；请使用 --help 查看用法。\n")


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(
        prog="study_summary.py",
        description="端到端研究回执校验、双盲评分对账与统计汇总工具",
        allow_abbrev=False,
    )
    parser.add_argument("--receipts", nargs="+", required=True, help="研究回执 JSON、目录或 ZIP 路径")
    parser.add_argument("--key-map", help="可选盲评私钥映射表 JSON 路径")
    parser.add_argument("--raters", nargs="+", help="可选专家评分 CSV 路径列表")
    parser.add_argument("--out", help="可选 JSON 报告输出路径")
    parser.add_argument("--demo", action="store_true", help="仅演示未筛选回执，结果不得用于正式研究")
    parser.add_argument("--no-form-covariate", action="store_true", help="不在 ANCOVA 中纳入题组协变量")
    parser.add_argument("--alpha", type=float, default=0.05, help="Holm 校正显著性阈值（默认 0.05）")
    parser.add_argument("--confidence", type=float, default=0.95, help="置信区间水平（默认 0.95）")
    args = parser.parse_args(argv)

    try:
        summary = summarize_study(
            args.receipts,
            key_map_path=args.key_map,
            rater_sheets=args.raters or (),
            include_form_covariate=not args.no_form_covariate,
            alpha=args.alpha,
            confidence=args.confidence,
            demo=args.demo,
        )
        if args.out:
            out_path = Path(args.out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(
                json.dumps(summary, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
        print(format_study_summary_text(summary))
    except (StudySummaryError, ReceiptVerificationError, BlindPacketError, ValueError):
        print("错误：研究汇总失败；请检查回执完整性、双盲映射与统计样本条件。", file=sys.stderr)
        return 2
    except OSError:
        print("错误：无法读取输入或写入汇总输出文件。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
