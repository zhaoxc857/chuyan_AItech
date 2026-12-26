"""端到端离线研究统计汇总脚本（仅 Python 标准库）。

串联：
1. 研究回执包完整性校验、脱敏扫描与配对（receipt_importer.py）
2. 可选双盲专家评分表回收、人评均分与一致性矩阵（blind_packet.py）
3. 逐维 Cronbach's α、ICC(A,1)、按受试者估计区间、ANCOVA 推断与六维 Holm 校正
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from collections.abc import Sequence
from numbers import Real
from pathlib import Path
from typing import Any

try:
    from .blind_packet import BlindMappingError, BlindPacketError, collect_rater_sheets
    from .metrics import ancova_analysis, cronbach_alpha_ci, holm_bonferroni, icc_a1_ci, participant_bootstrap
    from .receipt_importer import (
        ReceiptVerificationError,
        STANDARD_DIMENSIONS,
        import_receipts,
    )
except ImportError:
    _RESEARCH_DIR = str(Path(__file__).resolve().parent)
    if _RESEARCH_DIR not in sys.path:
        sys.path.insert(0, _RESEARCH_DIR)
    from blind_packet import BlindMappingError, BlindPacketError, collect_rater_sheets
    from metrics import ancova_analysis, cronbach_alpha_ci, holm_bonferroni, icc_a1_ci, participant_bootstrap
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


def _reliability_interval(
    matrix: Sequence[Sequence[float]], people: Sequence[str], *, confidence: float, is_icc: bool,
) -> dict[str, Any]:
    """每人一行时复用解析区间。重复测量按受试者整组重抽，不拆散同人的作答或评委列。"""
    groups: dict[str, list[Sequence[float]]] = {}
    for person, row in zip(people, matrix, strict=True):
        groups.setdefault(person, []).append(row)
    # 按假名、同人行内容排序，文件顺序、发放盲号和重复运行不改变抽样。
    clusters = [sorted(groups[person]) for person in sorted(groups)]
    rows = [row for cluster in clusters for row in cluster]
    result: dict[str, Any] = {
        "status": "undefined", "participants": len(clusters),
        "n": len(rows), "k": len(rows[0]) if rows else 0, "confidence": confidence,
    }
    if len(clusters) < 2:
        return {**result, "reason": "有完整观测的受试者少于 2 人"}
    repeated = len(clusters) != len(rows)
    if not repeated:
        analytic = icc_a1_ci if is_icc else cronbach_alpha_ci
        result["intervalMethod"] = "mcgraw_wong" if is_icc else "feldt"
        try:
            return {**result, **analytic(rows, confidence=confidence), "status": "ok"}
        except ValueError as exc:
            return {**result, "reason": str(exc)}

    try:
        return {**result, **participant_bootstrap(clusters, confidence=confidence, is_icc=is_icc)}
    except ValueError as exc:
        return {**result, "reason": str(exc)}


def _compute_per_dimension_alpha(
    sessions: Sequence[dict[str, Any]], *, confidence: float,
) -> dict[str, dict[str, Any]]:
    # 一人、一次测量、一个指标只能形成一个条目。同卷两题均观察到时取等级均值。
    units: dict[tuple[str, ...], dict[str, list[int]]] = {}
    for sess in sessions:
        tp = str(sess.get("timepoint", ""))
        key = (str(sess["studyPseudonym"]), tp)
        if tp not in ("T0", "T4"):
            key += (str(sess["sessionDigest"]),)
        bucket = units.setdefault(key, {})
        for crit in sess["criteria"]:
            if crit["status"] == "observed":
                bucket.setdefault(crit["code"], []).append(crit["level"])

    results = {}
    for dim in STANDARD_DIMENSIONS:
        codes = [f"{dim}.{item}" for item in (1, 2, 3)]
        rows, people = [], []
        repeated_cells = 0
        for key, bucket in units.items():
            repeated_cells += sum(len(bucket.get(code, ())) > 1 for code in codes)
            if all(code in bucket for code in codes):
                rows.append([sum(bucket[code]) / len(bucket[code]) for code in codes])
                people.append(key[0])
        results[dim] = {
            **_reliability_interval(rows, people, confidence=confidence, is_icc=False),
            "items": codes, "k": len(codes), "incompleteUnits": len(units) - len(rows),
            "repeatedItemCells": repeated_cells,
        }
    return results


def _safe_icc_ci(
    matrix: Sequence[Sequence[float]], people: Sequence[str], *, confidence: float,
) -> dict[str, Any]:
    return _reliability_interval(matrix, people, confidence=confidence, is_icc=True)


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


def _adjust_dimensions(
    dimensions: dict[str, dict[str, Any]], *, alpha: float,
) -> dict[str, Any] | None:
    valid = [d for d in STANDARD_DIMENSIONS if dimensions[d]["status"] == "ok"]
    missing = [d for d in STANDARD_DIMENSIONS if d not in valid]
    if not valid:
        return None
    # 预定六次比较。空位排在有效 p 值之后，仅保留校正次数，不输出虚构的检验值。
    raw = [float(dimensions[d]["p_value"]) for d in valid]
    adjusted = holm_bonferroni(raw + [1.0] * len(missing), alpha=alpha)
    for name in ("raw_p_values", "adjusted_p_values", "rejected"):
        adjusted[name] = adjusted[name][:len(valid)]
    for i, dim in enumerate(valid):
        dimensions[dim].update(
            p_adjusted_holm=adjusted["adjusted_p_values"][i], rejected_holm=adjusted["rejected"][i],
        )
    return {"dimensions": valid, "undefinedDimensions": missing, **adjusted}


def _coverage(
    sessions: Sequence[dict[str, Any]], ratings: Sequence[dict[str, Any]] | None,
) -> dict[str, Any]:
    """按最终报告的适用项与人评表单元格分别计数。回执不含逐次模型候选或失败作业。"""
    criteria = [item for s in sessions for item in s["criteria"] if item["status"] != "not_applicable"]
    observed = sum(item["status"] == "observed" for item in criteria)
    required = [item for item in criteria if item.get("required") is True]
    unknown = sum(item.get("required") is None for item in criteria)
    required_observed = sum(item["status"] == "observed" for item in required)
    bound = len(criteria)
    summary: dict[str, Any] = {
        "sessions": len(sessions),
        "participants": len({s["studyPseudonym"] for s in sessions}),
        "ai": {
            "boundCriteria": bound, "observedCriteria": observed, "notObserved": bound - observed,
            "coverageRatio": observed / bound if bound else None,
            "notObservedRatio": (bound - observed) / bound if bound else None,
            "requiredCriteria": len(required), "requiredObservedCriteria": required_observed,
            "unknownRequirement": unknown,
            "requiredCoverageRatio": required_observed / len(required) if required and not unknown else None,
            "completeReports": sum(s["quality"] == "complete" for s in sessions),
            "partialReports": sum(s["quality"] == "partial" for s in sessions),
            "insufficientReports": sum(s["quality"] == "insufficient" for s in sessions),
        },
        "human": None,
    }
    if ratings is not None:
        scope = {s["sessionDigest"] for s in sessions}
        selected = [r for r in ratings if r["sessionDigest"] in scope]
        unscored = [r for r in selected if r["humanOverallScore"] is None]
        levels = [level for r in selected for score in r["perRater"].values()
                  for level in score["levels"].values()]
        missing = levels.count(None)
        pre, post = (
            {r["studyPseudonym"] for r in selected if r["timepoint"] == tp}
            for tp in ("T0", "T4")
        )
        affected = {r["studyPseudonym"] for r in unscored if r["timepoint"] in ("T0", "T4")}
        summary["human"] = {
            "criterionRatings": len(levels), "notObserved": missing,
            "notObservedRatio": missing / len(levels) if levels else None,
            "scoredSessions": len(selected) - len(unscored),
            "missingOverallSessions": len(unscored),
            "missingOverallByTimepoint": {
                tp: sum(r["timepoint"] == tp for r in unscored) for tp in ("T0", "T4")
            },
            "pairsMissingOverall": len(pre & post & affected),
        }
    return summary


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
    ratings = None
    if has_key_map and has_raters:
        assert key_map_path is not None
        try:
            reconciled = collect_rater_sheets(
                rater_sheets, key_map_path, eligible_digests=eligible, source_sessions=imported.sessions,
            )
        except BlindMappingError as exc:
            raise StudySummaryError(str(exc)) from exc
        ratings = reconciled.reconciled_sessions
        inter_rater_icc = {
            "raters": reconciled.raters,
            "overall": _safe_icc_ci(
                reconciled.inter_rater_overall_matrix, reconciled.inter_rater_subjects["overall"],
                confidence=conf_val,
            ),
            "dimensions": {
                dim: _safe_icc_ci(
                    reconciled.inter_rater_dim_matrices[dim], reconciled.inter_rater_subjects[dim],
                    confidence=conf_val,
                )
                for dim in STANDARD_DIMENSIONS
            },
        }
        ai_vs_human_icc = {
            "overall": _safe_icc_ci(
                reconciled.ai_vs_human_overall_matrix, reconciled.ai_vs_human_subjects["overall"],
                confidence=conf_val,
            ),
            "dimensions": {
                dim: _safe_icc_ci(
                    reconciled.ai_vs_human_dim_matrices[dim], reconciled.ai_vs_human_subjects[dim],
                    confidence=conf_val,
                )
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

    summary: dict[str, Any] = {
        "schemaVersion": "study-summary.v1",
        "calculationRevision": 2,
        "admission": imported.admission,
        "coverage": {
            "imported": _coverage(imported.sessions, ratings),
            "admitted": _coverage(selected, ratings),
        },
        "counts": {
            "packages": len(imported.packages),
            "sessions": len(imported.sessions),
            "receiptPairs": len(imported.paired_rows),
            "humanPairs": len(paired_rows) if ratings is not None else None,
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
        "holmCorrection": _adjust_dimensions(ancova_dimensions, alpha=alpha_val),
    }
    # 强制确认零 NaN/Infinity 泄漏
    json.dumps(summary, ensure_ascii=False, allow_nan=False)
    return summary


def format_study_summary_text(summary: dict[str, Any]) -> str:
    counts = summary["counts"]
    interval = f"{100 * summary['confidence']:g}% CI"
    lines = [
        f"研究汇总报告 ({summary['schemaVersion']})",
        "演示数据，仅用于流程验证" if summary["admission"]["mode"] == "demo" else "按正式准入规则筛选，数据来源和研究授权须另行核实",
        f"纳入 {summary['admission']['includedSessions']} 场，排除 {summary['admission']['excludedSessions']} 场",
        (
            f"样本统计: packages={counts['packages']}, sessions={counts['sessions']}, "
            f"paired={counts['pairedParticipants']} "
            f"(control={counts['controlParticipants']}, intervention={counts['interventionParticipants']})"
        ),
        f"主结局来源: {summary['primaryOutcomeSource']}",
    ]
    if "coverage" in summary:
        for key, label in (("imported", "全部导入"), ("admitted", "当次纳入")):
            scope = summary["coverage"][key]
            ai = scope["ai"]
            ratio = f"{ai['notObservedRatio']:.1%}" if ai["boundCriteria"] else "无适用项"
            lines.append(
                f"{label} {scope['participants']} 人、{scope['sessions']} 场，"
                f"AI 报告未观察到 {ai['notObserved']}/{ai['boundCriteria']} 项（{ratio}）"
            )
        human = summary["coverage"]["admitted"]["human"]
        if human is None:
            lines.append("未提供盲评。可配对的回执数不代表人评样本数。")
        else:
            missing = human["missingOverallByTimepoint"]
            lines.append(
                f"回执配对 {counts['receiptPairs']} 人，盲评配对 {counts['humanPairs']} 人。"
                f"缺少人评综合分的场次为前测 {missing['T0']}、后测 {missing['T4']}，"
                f"影响 {human['pairsMissingOverall']} 人。"
            )
            lines.append(f"评委未观察到 {human['notObserved']}/{human['criterionRatings']} 个适用评分项。")
        lines.append("同人多条观测按人整组重抽估计区间。样本少时请谨慎解释。")
    prim = summary["ancovaPrimary"]
    if prim.get("status") == "ok":
        lines.append(
            f"主比较 ANCOVA: d={prim['d']:.4f} ({interval} [{prim['ci_low_d']:.4f}, {prim['ci_high_d']:.4f}]), "
            f"p={prim['p_value']:.6g}, t={prim['t_stat']:.4f}, df={prim['df']}"
        )
    else:
        lines.append(f"主比较 ANCOVA: undefined ({prim.get('reason')})")

    if summary.get("aiVsHumanIcc"):
        ov = summary["aiVsHumanIcc"]["overall"]
        if ov.get("status") == "ok":
            lines.append(
                f"AI 对人一致性 ICC(A,1): {ov['icc_a1']:.4f} "
                f"({interval} [{ov['ci_low']:.4f}, {ov['ci_high']:.4f}], n={int(ov['n'])} 场，{ov.get('participants', '未知')} 人)"
            )
        else:
            lines.append(f"AI 对人一致性 ICC(A,1): undefined ({ov.get('reason')})")

    lines.append("逐维 Cronbach's α:")
    for dim in STANDARD_DIMENSIONS:
        entry = summary["perDimensionCronbachAlpha"][dim]
        if entry.get("status") == "ok":
            lines.append(
                f"  {dim}: α={entry['alpha']:.4f} "
                f"({interval} [{entry['ci_low']:.4f}, {entry['ci_high']:.4f}], n={int(entry['n'])} 次测量，{entry.get('participants', '未知')} 人, k={int(entry['k'])})"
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
