"""Tier 1 Feature Coverage: F10 (Research Receipt & Blind Packets), F11 (Metrics), F12 (Controlled Mode)."""

from __future__ import annotations

import csv
import json
import os
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest

import metrics
import receipt_importer
from fixtures.app_harness import ApiClient
from fixtures.pg_harness import IsolatedPostgres
from fixtures.receipt_tamper import compute_jcs_sha256, scan_pii, verify_receipt
from tier1_feature_coverage import (
    SAMPLE_TEXT_ANSWERS,
    create_session,
    get_scenario_detail,
    play_text_turn,
    register_and_consent,
    submit_and_wait_report,
)

_ALL_18_CODES: tuple[str, ...] = tuple(f"D{d}.{i}" for d in range(1, 7) for i in range(1, 4))


def _build_valid_receipt(
    *,
    package_id: str | None = None,
    pseudonym: str = "SUBJ-01",
    arm: str = "intervention",
    timepoint: str = "T0",
    form_id: str | None = "form_a",
    controlled: bool = True,
    overall_score: float = 75.0,
    dim_scores: dict[str, float] | None = None,
    criteria: list[dict[str, Any]] | None = None,
    task_code: str = "C01-v4",
    scenario_key: str = "c01",
    role_key: str = "customer-liaison",
    transcript_turns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    dims = dim_scores or {f"D{d}": overall_score for d in range(1, 7)}
    if criteria is None:
        criteria = [
            {
                "code": code,
                "level": 4,
                "weight": 1.0,
                "status": "observed",
                "evidenceQuotes": [f"证据片段_{code}"],
            }
            for code in ("D1.1", "D1.2", "D2.2", "D3.1", "D3.2", "D4.2", "D4.3", "D5.1", "D6.1", "D6.2", "D6.3")
        ]
    turns = transcript_turns or [
        {
            "turnIndex": 1,
            "rolePrompt": "请说明本次交付延期影响的验收和上线事项。",
            "userConfirmedText": "核心流程周三完成联调，周五提供可用核心版本，完整验收顺延两天。",
        }
    ]
    payload: dict[str, Any] = {
        "packageId": package_id or str(uuid.uuid4()),
        "studyPseudonym": pseudonym,
        "studyArm": arm,
        "timepoint": timepoint,
        "formId": form_id,
        "controlledMode": controlled,
        "sessions": [
            {
                "sessionDigest": uuid.uuid4().hex * 2,
                "scenarioStableKey": scenario_key,
                "taskCode": task_code,
                "releaseVersion": 4,
                "roleStableKey": role_key,
                "completedAt": "2026-11-27T10:00:00Z",
                "providerProfileId": "stub-real-01",
                "quality": "complete",
                "overallScore": overall_score,
                "dimensions": dims,
                "criteria": criteria,
                "transcriptTurns": turns,
            }
        ],
    }
    return {
        "schemaVersion": "research-receipt.v1",
        "exportedAt": "2026-11-27T10:05:00Z",
        "integrity": {
            "algorithm": "sha256-jcs",
            "payloadDigest": compute_jcs_sha256(payload),
        },
        "payload": payload,
    }


def _find_blind_packet_tool(repo_root: Path) -> Path:
    """Discover double-blind packet CLI in research/ or skip cleanly if absent."""
    research_dir = repo_root / "research"
    candidates = [
        research_dir / "blind_packet.py",
        *sorted(p for p in research_dir.glob("*blind*.py") if "test_" not in p.name),
        *sorted(p for p in research_dir.glob("*packet*.py") if "test_" not in p.name),
    ]
    for cand in candidates:
        if cand.is_file():
            text = cand.read_text(encoding="utf-8", errors="replace")
            if "generate" in text and "collect" in text:
                return cand
    pytest.skip("[capability:has_research_blind_packet] Double-blind packet generator/collector not yet implemented in research/")


def _discover_receipt_export_route(client: ApiClient, session_id: str) -> tuple[str, str]:
    """Inspect live /openapi.json to locate the M5 research-receipt export method and path."""
    st, _h, openapi = client.request("GET", "/openapi.json")
    assert st == 200 and isinstance(openapi, dict), f"GET /openapi.json -> {st}"
    paths = openapi.get("paths") or {}
    for path_tmpl, methods in paths.items():
        if "research-receipt" in path_tmpl:
            for method_name in ("get", "post"):
                if method_name in methods:
                    return method_name.upper(), path_tmpl.replace("{sessionId}", session_id).replace("{id}", session_id)
    raise AssertionError(f"No research-receipt route found in OpenAPI paths: {list(paths.keys())}")


# ---------------------------------------------------------------------------
# F10: Offline Research Package Verification, Batch Import & Blind Packets
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t1_f10_01_verify_valid_research_receipt_cli(repo_root: Path, tmp_path: Path) -> None:
    """T1-F10-01: research/receipt_importer.py verify validates a valid research-receipt.v1 JSON bundle and exits 0."""
    receipt = _build_valid_receipt(pseudonym="SUBJ-VERIFY-01")
    ok, errs = verify_receipt(receipt)
    assert ok is True and errs == []

    receipt_path = tmp_path / "p01.career-sim-receipt.json"
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")

    proc = subprocess.run(
        [sys.executable, str(repo_root / "research" / "receipt_importer.py"), "verify", "--input", str(receipt_path)],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"verify failed:\n{proc.stdout}\n{proc.stderr}"
    assert "verified packages=1 sessions=1" in proc.stdout
    assert proc.stderr == ""


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t1_f10_02_batch_import_multiple_receipts_to_csv(repo_root: Path, tmp_path: Path) -> None:
    """T1-F10-02: Batch import of 4 participant receipts (T0 Form A, T4 Form B across 2 arms) produces unified sessions.csv and paired_study.csv."""
    in_dir = tmp_path / "receipts_in"
    out_dir = tmp_path / "csv_out"
    in_dir.mkdir(parents=True, exist_ok=True)

    specs = [
        ("P-01", "intervention", "T0", "form_a", 70.0),
        ("P-01", "intervention", "T4", "form_b", 84.0),
        ("P-02", "control", "T0", "form_a", 68.0),
        ("P-02", "control", "T4", "form_b", 71.0),
    ]
    for idx, (pseudo, arm, tp, fid, score) in enumerate(specs, start=1):
        rec = _build_valid_receipt(
            pseudonym=pseudo,
            arm=arm,
            timepoint=tp,
            form_id=fid,
            overall_score=score,
            task_code="I01" if fid == "form_a" else "P01",
            scenario_key="i01" if fid == "form_a" else "p01",
        )
        (in_dir / f"r{idx:02d}.career-sim-receipt.json").write_text(
            json.dumps(rec, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    proc = subprocess.run(
        [
            sys.executable,
            str(repo_root / "research" / "receipt_importer.py"),
            "import",
            "--demo",  # 单题模拟回执仅用于导入流程演示
            "--input",
            str(in_dir),
            "--out-dir",
            str(out_dir),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"import failed:\n{proc.stdout}\n{proc.stderr}"
    assert "imported packages=4 sessions=4 paired=2" in proc.stdout
    assert "mode=demo" in proc.stdout

    with (out_dir / "sessions.csv").open("r", encoding="utf-8", newline="") as fh:
        sess_rows = list(csv.DictReader(fh))
    assert len(sess_rows) == 4
    assert {r["studyPseudonym"] for r in sess_rows} == {"P-01", "P-02"}

    with (out_dir / "paired_study.csv").open("r", encoding="utf-8", newline="") as fh:
        paired_rows = list(csv.DictReader(fh))
    assert len(paired_rows) == 2
    assert all(row["analysisMode"] == "demo" for row in paired_rows)
    by_p = {r["studyPseudonym"]: r for r in paired_rows}
    assert by_p["P-01"]["groupCode"] == "1"
    assert by_p["P-02"]["groupCode"] == "0"
    assert by_p["P-01"]["preFormId"] == "form_a" and by_p["P-01"]["postFormId"] == "form_b"
    assert float(by_p["P-01"]["pre_D1"]) == pytest.approx(70.0)
    assert float(by_p["P-01"]["post_D6"]) == pytest.approx(84.0)


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t1_f10_03_generate_double_blind_expert_rating_packet(repo_root: Path, tmp_path: Path) -> None:
    """T1-F10-03: Double-blind packet generator strips studyPseudonym, handle, studyArm, timepoint, and AI scores."""
    blind_tool = _find_blind_packet_tool(repo_root)
    in_dir = tmp_path / "blind_in"
    out_dir = tmp_path / "blind_out"
    in_dir.mkdir(parents=True, exist_ok=True)

    r1 = _build_valid_receipt(
        pseudonym="SUBJ-BLIND-01",
        arm="intervention",
        timepoint="T0",
        form_id="form_a",
        overall_score=88.5,
        transcript_turns=[{"turnIndex": 1, "rolePrompt": "请说明延期影响。", "userConfirmedText": "核心功能周五交付，完整验收顺延两天。"}],
    )
    r2 = _build_valid_receipt(
        pseudonym="SUBJ-BLIND-02",
        arm="control",
        timepoint="T4",
        form_id="form_b",
        overall_score=63.25,
        transcript_turns=[{"turnIndex": 1, "rolePrompt": "请说明协同风险。", "userConfirmedText": "接口联调风险待明日十六点前复核确认。"}],
    )
    (in_dir / "b1.json").write_text(json.dumps(r1, ensure_ascii=False), encoding="utf-8")
    (in_dir / "b2.json").write_text(json.dumps(r2, ensure_ascii=False), encoding="utf-8")

    proc = subprocess.run(
        [
            sys.executable,
            str(blind_tool),
            "generate",
            "--input",
            str(in_dir),
            "--out-dir",
            str(out_dir),
            "--seed",
            "42",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"blind generate failed:\n{proc.stdout}\n{proc.stderr}"
    assert "generated blind_items=2" in proc.stdout

    packet_json = out_dir / "blind_packet.json"
    packet_md = out_dir / "blind_packet.md"
    template_csv = out_dir / "rater_sheet_template.csv"
    assert packet_json.is_file() and packet_md.is_file() and template_csv.is_file()

    packet_obj = json.loads(packet_json.read_text(encoding="utf-8"))
    assert len(packet_obj["items"]) == 2
    for item in packet_obj["items"]:
        assert item["blindId"].startswith("BLIND-")
        assert item["transcriptTurns"][0]["rolePrompt"]
        assert item["transcriptTurns"][0]["userConfirmedText"]

    for artifact in (packet_json, packet_md, template_csv):
        raw_txt = artifact.read_text(encoding="utf-8")
        for forbidden in ("SUBJ-BLIND-01", "SUBJ-BLIND-02", "intervention", "control", "T0", "T4", "88.5", "63.25", "overallScore", "dimensions"):
            assert forbidden not in raw_txt, f"Leaked {forbidden!r} into {artifact.name}"


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t1_f10_04_collect_and_reconcile_double_blind_ratings_with_ai(repo_root: Path, tmp_path: Path) -> None:
    """T1-F10-04: Double-blind rating collector reconciles 2 expert rater CSVs with AI scores for ICC(A,1) and ANCOVA."""
    blind_tool = _find_blind_packet_tool(repo_root)
    in_dir = tmp_path / "rec_in"
    out_dir = tmp_path / "rec_out"
    in_dir.mkdir(parents=True, exist_ok=True)

    items_spec = [
        ("SUBJ-R01", "intervention", "T0", "form_a", 40.0, 2),
        ("SUBJ-R01", "intervention", "T4", "form_b", 85.0, 4),
        ("SUBJ-R02", "control", "T0", "form_a", 50.0, 3),
        ("SUBJ-R02", "control", "T4", "form_b", 75.0, 4),
    ]
    for idx, (pseudo, arm, tp, fid, score, lvl) in enumerate(items_spec, start=1):
        criteria = [
            {"code": c, "level": lvl, "weight": 1.0, "status": "observed", "evidenceQuotes": [f"证据_{c}"]}
            for c in ("D1.1", "D1.2", "D2.2", "D3.1", "D3.2", "D4.2", "D4.3", "D5.1", "D6.1", "D6.2", "D6.3")
        ]
        rec = _build_valid_receipt(
            pseudonym=pseudo,
            arm=arm,
            timepoint=tp,
            form_id=fid,
            overall_score=score,
            criteria=criteria,
        )
        (in_dir / f"s{idx}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")

    gen_proc = subprocess.run(
        [sys.executable, str(blind_tool), "generate", "--input", str(in_dir), "--out-dir", str(out_dir), "--seed", "7"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert gen_proc.returncode == 0, gen_proc.stderr

    template_path = out_dir / "rater_sheet_template.csv"
    with template_path.open("r", encoding="utf-8", newline="") as fh:
        template_rows = list(csv.DictReader(fh))
    assert len(template_rows) == 4

    rater1_csv = tmp_path / "rater1.csv"
    rater2_csv = tmp_path / "rater2.csv"
    fieldnames = ["raterId", "blindId", "taskCode", *_ALL_18_CODES, "notes"]

    for rater_name, path, offset in (("expert_1", rater1_csv, 0), ("expert_2", rater2_csv, 1)):
        with path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for r_idx, row in enumerate(template_rows):
                base_lvl = min(5, max(2, 2 + (r_idx % 4)))
                out_row = {"raterId": rater_name, "blindId": row["blindId"], "taskCode": row["taskCode"], "notes": ""}
                for code in _ALL_18_CODES:
                    if row[code] == "not_applicable":
                        out_row[code] = "not_applicable"
                    else:
                        val = min(5, max(1, base_lvl + (offset if code == "D1.1" else 0)))
                        out_row[code] = str(val)
                writer.writerow(out_row)

    reconciled_path = tmp_path / "reconciled.json"
    col_proc = subprocess.run(
        [
            sys.executable,
            str(blind_tool),
            "collect",
            "--key-map",
            str(out_dir.with_name(out_dir.name + "-private") / "blind_key_map.json"),
            "--raters",
            str(rater1_csv),
            str(rater2_csv),
            "--out",
            str(reconciled_path),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert col_proc.returncode == 0, f"blind collect failed:\n{col_proc.stdout}\n{col_proc.stderr}"
    assert "collected raters=2 items=4 paired=2" in col_proc.stdout

    rec_obj = json.loads(reconciled_path.read_text(encoding="utf-8"))
    sessions = rec_obj["reconciledSessions"]
    assert len(sessions) == 4
    icc_csv = tmp_path / "ai_vs_human.csv"
    with icc_csv.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["blindId", "aiScore", "humanMean"])
        for item in sessions:
            assert item["blindId"] and item["studyPseudonym"]
            assert isinstance(item["aiOverallScore"], (int, float))
            assert isinstance(item["humanOverallScore"], (int, float))
            assert set(item["perRater"].keys()) == {"expert_1", "expert_2"}
            writer.writerow([item["blindId"], item["aiOverallScore"], item["humanOverallScore"]])

    icc_proc = subprocess.run(
        [sys.executable, str(repo_root / "research" / "metrics.py"), "icc", "--csv", str(icc_csv), "--raters", "aiScore,humanMean"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert icc_proc.returncode == 0, icc_proc.stderr
    assert "icc_a1=" in icc_proc.stdout


@pytest.mark.tier1
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t1_f10_05_coverage_and_rejection_rate_from_receipt_metadata(tmp_path: Path) -> None:
    """T1-F10-05: Receipt import criteria metadata feeds coverage_and_abstention without conflating denominators."""
    bound_codes = ["D1.1", "D1.2", "D2.2", "D3.1", "D3.2", "D4.2", "D4.3", "D5.1", "D6.1", "D6.2", "D6.3"]
    required_codes = {"D1.1", "D2.2", "D3.1", "D4.2", "D5.1", "D6.2"}
    observed_codes = set(bound_codes[:8])  # 5 of 6 required (missing D6.2)

    criteria = [
        {
            "code": c,
            "level": 4 if c in observed_codes else None,
            "weight": 1.0,
            "status": "observed" if c in observed_codes else "not_observed",
            "evidenceQuotes": [f"q_{c}"] if c in observed_codes else [],
        }
        for c in bound_codes
    ]
    rec = _build_valid_receipt(pseudonym="SUBJ-COV-01", criteria=criteria)
    rec["payload"]["sessions"][0]["quality"] = "partial"
    rec["payload"]["sessions"][0]["overallScore"] = None
    rec["payload"]["sessions"][0]["dimensions"]["D6"] = None
    rec["integrity"]["payloadDigest"] = compute_jcs_sha256(rec["payload"])

    rp = tmp_path / "cov.json"
    rp.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")

    imported = receipt_importer.import_receipts(rp)
    bound = sum(1 for r in imported.criteria_rows if r["status"] != "not_applicable")
    observed = sum(1 for r in imported.criteria_rows if r["status"] == "observed")
    required = sum(1 for r in imported.criteria_rows if r["code"] in required_codes)
    required_observed = sum(1 for r in imported.criteria_rows if r["code"] in required_codes and r["status"] == "observed")

    assert bound == 11 and observed == 8 and required == 6 and required_observed == 5
    summary = metrics.coverage_and_abstention(
        bound=bound,
        observed=observed,
        required=required,
        required_observed=required_observed,
        rejected=2,
        sampled=22,
    )
    assert summary["coverage_ratio"] == pytest.approx(8 / 11)
    assert summary["required_coverage_ratio"] == pytest.approx(5 / 6)
    assert summary["rejection_rate"] == pytest.approx(2 / 22)


# ---------------------------------------------------------------------------
# F11: Complete Statistical Metrics (research/metrics.py)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.baseline
def test_t1_f11_01_metrics_self_test_and_pytest_research(repo_root: Path, tmp_path: Path) -> None:
    """T1-F11-01: research/metrics.py --self-test and pytest research pass with exit code 0."""
    st_proc = subprocess.run(
        [sys.executable, str(repo_root / "research" / "metrics.py"), "--self-test"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert st_proc.returncode == 0, st_proc.stderr
    assert "自检通过" in st_proc.stdout

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONPATH"] = os.pathsep.join(
        [str(repo_root / "services" / "platform" / ".deps"), str(repo_root / "research")]
    )
    pt_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            str(repo_root / "research"),
            "-p",
            "no:cacheprovider",
            "--basetemp",
            str(tmp_path / "research_bt"),
            "-q",
        ],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=45,
        check=False,
    )
    assert pt_proc.returncode == 0, f"pytest research failed:\n{pt_proc.stdout}\n{pt_proc.stderr}"


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.baseline
@pytest.mark.requires_capability("has_full_metrics_ci_holm")
def test_t1_f11_02_cronbach_alpha_and_95_ci(repo_root: Path, tmp_path: Path) -> None:
    """T1-F11-02: cronbach_alpha_ci and CLI alpha-ci compute exact alpha and valid Feldt 95% CI on n=30, k=3 matrix."""
    matrix = [
        [
            1.0 + (i % 5) * 0.8 + ((i * 7) % 3) * 0.15,
            1.1 + (i % 5) * 0.78 + ((i * 5) % 4) * 0.12,
            0.9 + (i % 5) * 0.82 + ((i * 3) % 3) * 0.14,
        ]
        for i in range(30)
    ]
    res = metrics.cronbach_alpha_ci(matrix, confidence=0.95)
    assert res["n"] == 30.0 and res["k"] == 3.0
    assert res["ci_low"] <= res["alpha"] <= res["ci_high"]
    assert res["alpha"] == pytest.approx(metrics.cronbach_alpha(matrix), rel=1e-12)

    csv_path = tmp_path / "alpha.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["c1", "c2", "c3"])
        writer.writerows(matrix)

    proc = subprocess.run(
        [sys.executable, str(repo_root / "research" / "metrics.py"), "alpha-ci", "--csv", str(csv_path), "--items", "c1,c2,c3"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    m = re.search(r"alpha=([0-9.\-]+)\s+ci_low=([0-9.\-]+)\s+ci_high=([0-9.\-]+)", proc.stdout)
    assert m is not None, proc.stdout
    assert float(m.group(1)) == pytest.approx(res["alpha"], abs=1e-4)
    assert float(m.group(2)) == pytest.approx(res["ci_low"], abs=1e-4)
    assert float(m.group(3)) == pytest.approx(res["ci_high"], abs=1e-4)


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.baseline
@pytest.mark.requires_capability("has_full_metrics_ci_holm")
def test_t1_f11_03_icc_a1_and_95_ci(repo_root: Path, tmp_path: Path) -> None:
    """T1-F11-03: icc_a1_ci and CLI icc-ci compute exact ICC(A,1), mean squares, and 95% CI on n=30, k=2 raters."""
    matrix = [
        [20.0 + i * 2.2 + ((i % 3) - 1) * 1.5, 20.5 + i * 2.15 + (((i + 1) % 3) - 1) * 1.8]
        for i in range(30)
    ]
    res = metrics.icc_a1_ci(matrix, confidence=0.95)
    assert res["n"] == 30.0 and res["k"] == 2.0
    assert 0.0 < res["ci_low"] <= res["icc_a1"] <= res["ci_high"] <= 1.0
    assert res["ms_rows"] > 0.0 and res["ms_cols"] >= 0.0 and res["ms_error"] >= 0.0

    csv_path = tmp_path / "icc.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["ai", "human"])
        writer.writerows(matrix)

    proc = subprocess.run(
        [sys.executable, str(repo_root / "research" / "metrics.py"), "icc-ci", "--csv", str(csv_path), "--target", "overall", "--raters", "ai,human"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    m = re.search(r"icc_a1=([0-9.\-]+)\s+ci_low=([0-9.\-]+)\s+ci_high=([0-9.\-]+)", proc.stdout)
    assert m is not None, proc.stdout
    assert float(m.group(1)) == pytest.approx(res["icc_a1"], abs=1e-4)
    assert float(m.group(2)) == pytest.approx(res["ci_low"], abs=1e-4)
    assert float(m.group(3)) == pytest.approx(res["ci_high"], abs=1e-4)


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.baseline
@pytest.mark.requires_capability("has_full_metrics_ci_holm")
def test_t1_f11_04_ancova_p_value_cohens_d_and_95_ci(repo_root: Path, tmp_path: Path) -> None:
    """T1-F11-04: ancova_analysis and CLI ancova-full compute group_effect, d = group_effect/sd(pre), two-sided p_value, and 95% CI on n=60."""
    pre = [45.0 + (i % 15) * 1.8 for i in range(60)]
    group = [0 if i < 30 else 1 for i in range(60)]
    post = [
        pre[i] + (2.0 if group[i] == 0 else 12.0) + ((i % 5) - 2) * 0.9
        for i in range(60)
    ]

    res = metrics.ancova_analysis(pre, post, group, confidence=0.95)
    assert res["n"] == 60
    assert res["df"] == 57
    assert res["d"] == pytest.approx(res["group_effect"] / res["pooled_pre_sd"], rel=1e-12)
    assert 0.0 <= res["p_value"] < 0.05
    assert res["ci_low_d"] < res["d"] < res["ci_high_d"]

    csv_path = tmp_path / "ancova.csv"
    with csv_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["pre", "post", "arm"])
        for p0, p1, g in zip(pre, post, group):
            writer.writerow([p0, p1, g])

    proc = subprocess.run(
        [sys.executable, str(repo_root / "research" / "metrics.py"), "ancova-full", "--csv", str(csv_path), "--pre", "pre", "--post", "post", "--group", "arm"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    for token in ("d=", "ci_low_d=", "ci_high_d=", "p=", "df=57"):
        assert token in proc.stdout, proc.stdout


@pytest.mark.tier1
@pytest.mark.feature("F11")
@pytest.mark.baseline
@pytest.mark.requires_capability("has_full_metrics_ci_holm")
def test_t1_f11_05_holm_bonferroni_across_6_dimensions(repo_root: Path) -> None:
    """T1-F11-05: holm_bonferroni and CLI holm compute exact step-down adjusted p-values and rejection flags across 6 dimensions."""
    raw_p = [0.004, 0.012, 0.03, 0.04, 0.20, 0.50]
    res = metrics.holm_bonferroni(raw_p, alpha=0.05)
    assert res["adjusted_p_values"] == pytest.approx([0.024, 0.060, 0.120, 0.120, 0.400, 0.500], abs=1e-12)
    assert res["rejected"] == [True, False, False, False, False, False]

    proc = subprocess.run(
        [sys.executable, str(repo_root / "research" / "metrics.py"), "holm", "--p-values", "0.004,0.012,0.03,0.04,0.20,0.50", "--alpha", "0.05"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    cli_obj = json.loads(proc.stdout)
    assert cli_obj["adjusted_p_values"] == pytest.approx(res["adjusted_p_values"], abs=1e-12)
    assert cli_obj["rejected"] == res["rejected"]


# ---------------------------------------------------------------------------
# F12: Controlled Testing Mode & Verifiable De-identified Receipt Export
# ---------------------------------------------------------------------------


def _start_controlled_session_and_finish(
    client: ApiClient,
    *,
    scenario_key: str = "c01",
    arm: str = "intervention",
    timepoint: str = "T0",
    form_id: str = "form_a",
) -> tuple[dict[str, Any], dict[str, Any]]:
    detail = get_scenario_detail(client, scenario_key)
    sess = create_session(
        client,
        scenario_key,
        detail["releaseId"],
        controlledMode=True,
        studyArm=arm,
        timepoint=timepoint,
        formId=form_id,
    )
    _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
    report = submit_and_wait_report(client, sess["sessionId"], rev)
    return sess, report


def _fetch_exported_receipt(client: ApiClient, session_id: str) -> dict[str, Any]:
    method, route = _discover_receipt_export_route(client, session_id)
    if method == "POST":
        st, _h, receipt = client.write(
            "POST",
            route,
            {"sessionIds": [session_id]},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
    else:
        st, _h, receipt = client.request("GET", route)
    assert st == 200 and isinstance(receipt, dict), f"{method} {route} -> {st}: {receipt}"
    return receipt


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f12_01_controlled_mode_session_suppresses_realtime_hints(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F12-01: Creating and running a Form A session in controlledMode=true suppresses real-time hints and rubric leaks."""
    db_url = pg_instance.create_database(f"f12_01_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f12_01", "training_notice", "text_egress", "research_participation")

    st_cat, _, cat = client.request("GET", "/api/v1/scenarios?limit=50")
    assert st_cat == 200
    keys = {item["scenarioStableKey"] for item in cat["items"]}
    target_key = "i01" if "i01" in keys else "c01"

    detail = get_scenario_detail(client, target_key)
    sess = create_session(
        client,
        target_key,
        detail["releaseId"],
        controlledMode=True,
        studyArm="intervention",
        timepoint="T0",
        formId="form_a",
    )
    assert sess.get("controlledMode") is True
    assert not (sess.get("opening") or {}).get("studentHint")
    assert "hiddenReferences" not in json.dumps(sess, ensure_ascii=False)

    _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
    report = submit_and_wait_report(client, sess["sessionId"], rev)
    assert report["state"] == "REPORT_READY"


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f12_02_export_research_receipt_v1_for_completed_session(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F12-02: Exporting research receipt for completed controlled session returns valid research-receipt.v1 JSON."""
    db_url = pg_instance.create_database(f"f12_02_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f12_02", "training_notice", "text_egress", "research_participation")

    sess, _ = _start_controlled_session_and_finish(client)
    receipt = _fetch_exported_receipt(client, sess["sessionId"])
    assert receipt["schemaVersion"] == "research-receipt.v1"
    assert receipt["integrity"]["algorithm"] == "sha256-jcs"
    assert receipt["payload"]["controlledMode"] is True
    assert len(receipt["payload"]["sessions"]) >= 1
    assert receipt["payload"]["sessions"][0]["judgeProvider"] == "mock"
    status, _, error = client.write(
        "POST", "/api/v1/research-receipts",
        {"sessionIds": [sess["sessionId"]], "studyArm": "control"},
        idempotency_key=client.new_key(), csrf_token=client.csrf(),
    )
    assert status == 422 and error["code"] == "VALIDATION_FAILED"


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f12_03_exported_receipt_jcs_sha256_matches(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F12-03: Exported receipt integrity.payloadDigest matches independent RFC 8785 JCS SHA-256 of payload."""
    db_url = pg_instance.create_database(f"f12_03_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f12_03", "training_notice", "text_egress", "research_participation")

    sess, _ = _start_controlled_session_and_finish(client)
    receipt = _fetch_exported_receipt(client, sess["sessionId"])
    expected_digest = compute_jcs_sha256(receipt["payload"])
    assert receipt["integrity"]["payloadDigest"] == expected_digest
    assert verify_receipt(receipt) == (True, [])


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f12_04_exported_receipt_deidentification_and_zero_pii(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F12-04: Exported research receipt contains zero handle, password, email, phone, or raw audio paths/bytes."""
    db_url = pg_instance.create_database(f"f12_04_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    handle, password = register_and_consent(
        client,
        "alice_pii_sentinel_99",
        "training_notice",
        "text_egress",
        "research_participation",
        password="Secret-PII-Pass-2026!",
    )

    sess, _ = _start_controlled_session_and_finish(client)
    receipt = _fetch_exported_receipt(client, sess["sessionId"])
    findings = scan_pii(receipt, forbidden_values=(handle, password))
    assert findings == [], f"PII findings in exported receipt: {findings}"
    assert receipt["payload"]["studyPseudonym"] != handle


@pytest.mark.tier1
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_research_receipt_cli")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f12_05_round_trip_platform_export_to_research_importer(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F12-05: Platform-exported research-receipt.v1 passes research/receipt_importer.py verify and import with exact metric parity."""
    db_url = pg_instance.create_database(f"f12_05_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f12_05", "training_notice", "text_egress", "research_participation")

    sess, report = _start_controlled_session_and_finish(client)
    receipt = _fetch_exported_receipt(client, sess["sessionId"])
    receipt_path = tmp_path / "exported.career-sim-receipt.json"
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")

    out_dir = tmp_path / "importer_out"
    proc = subprocess.run(
        [
            sys.executable,
            str(repo_root / "research" / "receipt_importer.py"),
            "import",
            "--input",
            str(receipt_path),
            "--out-dir",
            str(out_dir),
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )
    assert proc.returncode == 0, f"round-trip import failed:\n{proc.stdout}\n{proc.stderr}"

    with (out_dir / "sessions.csv").open("r", encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 1
    row = rows[0]
    assert float(row["overallScore"]) == pytest.approx(float(report["overallScore"]))
    assert int(row["observedCriteriaCount"]) == int(report["coverage"]["observedCriteria"])
    dims_by_code = {d["code"]: d["score"] for d in report["dimensions"]}
    for d_code, d_score in dims_by_code.items():
        if d_score is not None:
            assert float(row[d_code]) == pytest.approx(float(d_score))
