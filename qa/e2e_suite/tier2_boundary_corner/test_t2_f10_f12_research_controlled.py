"""Tier 2 Boundary & Corner Cases: F10 (Research Receipt & Blind Packets), F11 (Metrics), F12 (Controlled Mode)."""

from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest

import metrics
from fixtures.app_harness import ApiClient
from fixtures.audio_fixtures import make_speech_wav
from fixtures.pg_harness import IsolatedPostgres
from fixtures.receipt_tamper import (
    compute_jcs_sha256,
    scan_pii,
    tamper_digest,
    tamper_payload_byte,
    verify_receipt,
)
from stubs.openai_stub import OpenAIStubServer
from tier2_boundary_corner import (
    SAMPLE_TEXT_ANSWERS,
    build_valid_receipt,
    cleanup_byok_slots,
    create_session,
    discover_receipt_export_route,
    get_scenario_detail,
    play_text_turn,
    poll_turn_state,
    put_byok_slot,
    register_with_consents,
    submit_and_poll_report,
)

_ALL_18_CODES: tuple[str, ...] = tuple(f"D{d}.{i}" for d in range(1, 7) for i in range(1, 4))


def _run_receipt_cli(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo_root / "research" / "receipt_importer.py"), *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )


def _run_blind_cli(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(repo_root / "research" / "blind_packet.py"), *args],
        cwd=repo_root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )


def _run_metrics_cli(repo_root: Path, tmp_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["TMPDIR"] = str(tmp_path)
    env["TEMP"] = str(tmp_path)
    env["TMP"] = str(tmp_path)
    return subprocess.run(
        [sys.executable, str(repo_root / "research" / "metrics.py"), *args],
        cwd=repo_root,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
        check=False,
    )


def _export_receipt(client: ApiClient, session_id: str) -> tuple[int, dict[str, Any]]:
    method, route = discover_receipt_export_route(client, session_id)
    if method == "POST":
        st, _h, body = client.write(
            "POST",
            route,
            {"sessionIds": [session_id]},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
    else:
        st, _h, body = client.request("GET", route)
    return st, body


# ---------------------------------------------------------------------------
# F10: Offline Research Package Verification, Batch Import & Blind Packets (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t2_f10_01_tampered_payload_byte_rejected(repo_root: Path, tmp_path: Path) -> None:
    """T2-F10-01: Flipping 1 byte inside receipt payload is rejected by receipt_importer.py with zero rows imported."""
    valid = build_valid_receipt(pseudonym="SUBJ-T10-01")
    tampered = tamper_payload_byte(valid)

    valid_path = tmp_path / "valid.career-sim-receipt.json"
    tampered_path = tmp_path / "tampered.career-sim-receipt.json"
    out_dir = tmp_path / "out"
    valid_path.write_text(json.dumps(valid, ensure_ascii=False, indent=2), encoding="utf-8")
    tampered_path.write_text(json.dumps(tampered, ensure_ascii=False, indent=2), encoding="utf-8")

    ok_proc = _run_receipt_cli(repo_root, "verify", "--input", str(valid_path))
    assert ok_proc.returncode == 0, ok_proc.stderr

    bad_proc = _run_receipt_cli(repo_root, "import", "--input", str(tampered_path), "--out-dir", str(out_dir))
    assert bad_proc.returncode != 0
    assert "错误" in bad_proc.stderr
    assert not (out_dir / "sessions.csv").exists()


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t2_f10_02_tampered_digest_and_unknown_schema_rejected(repo_root: Path, tmp_path: Path) -> None:
    """T2-F10-02: Altered integrity.payloadDigest or unknown schemaVersion is rejected cleanly with 0 rows emitted."""
    base = build_valid_receipt(pseudonym="SUBJ-T10-02")

    bad_digest = tamper_digest(base)
    bad_digest_path = tmp_path / "bad_digest.career-sim-receipt.json"
    bad_digest_path.write_text(json.dumps(bad_digest, ensure_ascii=False), encoding="utf-8")

    bad_schema = json.loads(json.dumps(base))
    bad_schema["schemaVersion"] = "research-receipt.v99"
    bad_schema_path = tmp_path / "bad_schema.career-sim-receipt.json"
    bad_schema_path.write_text(json.dumps(bad_schema, ensure_ascii=False), encoding="utf-8")

    for idx, p in enumerate((bad_digest_path, bad_schema_path)):
        out_dir = tmp_path / f"out_{idx}"
        proc = _run_receipt_cli(repo_root, "import", "--input", str(p), "--out-dir", str(out_dir))
        assert proc.returncode == 2
        assert "错误：研究回执校验或导入失败" in proc.stderr
        assert not (out_dir / "sessions.csv").exists()


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t2_f10_03_direct_pii_in_receipt_payload_rejected(repo_root: Path, tmp_path: Path) -> None:
    """T2-F10-03: Direct PII or raw audio data URI inside payload is rejected even with a valid JCS SHA-256 signature."""
    rec = build_valid_receipt(pseudonym="SUBJ-T10-03")
    rec["payload"]["email"] = "a@b.com"
    rec["payload"]["handle"] = "realname"
    rec["payload"]["rawAudio"] = "data:audio/wav;base64,AAAA"
    rec["integrity"]["payloadDigest"] = compute_jcs_sha256(rec["payload"])

    pii_path = tmp_path / "pii.career-sim-receipt.json"
    pii_path.write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    out_dir = tmp_path / "out_pii"

    proc = _run_receipt_cli(repo_root, "import", "--input", str(pii_path), "--out-dir", str(out_dir))
    assert proc.returncode != 0
    assert "错误" in proc.stderr
    assert not (out_dir / "sessions.csv").exists()


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t2_f10_04_blind_packet_hides_metadata_and_rejects_duplicate_ratings(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F10-04: Blind packet leaks zero metadata/AI scores and collector rejects duplicate or missing blindIds."""
    in_dir = tmp_path / "in"
    blind_dir = tmp_path / "blind"
    in_dir.mkdir(parents=True, exist_ok=True)

    r1 = build_valid_receipt(pseudonym="SUBJ-B-01", arm="intervention", timepoint="T0", overall_score=84.0)
    r2 = build_valid_receipt(pseudonym="SUBJ-B-02", arm="control", timepoint="T4", overall_score=61.5)
    (in_dir / "r1.json").write_text(json.dumps(r1, ensure_ascii=False), encoding="utf-8")
    (in_dir / "r2.json").write_text(json.dumps(r2, ensure_ascii=False), encoding="utf-8")

    gen = _run_blind_cli(repo_root, "generate", "--input", str(in_dir), "--out-dir", str(blind_dir), "--seed", "11")
    assert gen.returncode == 0, gen.stderr

    assert not (blind_dir / "blind_key_map.json").exists()
    assert (tmp_path / "blind-private" / "blind_key_map.json").is_file()
    for fname in ("blind_packet.json", "blind_packet.md", "rater_sheet_template.csv"):
        txt = (blind_dir / fname).read_text(encoding="utf-8")
        for forbidden in ("SUBJ-B-01", "SUBJ-B-02", "intervention", "control", "T0", "T4", "84.0", "61.5", "overallScore", "dimensions"):
            assert forbidden not in txt, f"Metadata {forbidden!r} leaked into {fname}"

    with (blind_dir / "rater_sheet_template.csv").open("r", encoding="utf-8", newline="") as fh:
        tmpl_rows = list(csv.DictReader(fh))
    assert len(tmpl_rows) == 2

    fieldnames = ["raterId", "blindId", "taskCode", *_ALL_18_CODES, "notes"]

    def _make_row(rater: str, tmpl: dict[str, str], lvl: str = "4") -> dict[str, str]:
        row = {"raterId": rater, "blindId": tmpl["blindId"], "taskCode": tmpl["taskCode"], "notes": ""}
        for code in _ALL_18_CODES:
            row[code] = "not_applicable" if tmpl[code] == "not_applicable" else lvl
        return row

    # Case (a): duplicate blindId within rater1
    dup_r1 = tmp_path / "dup_r1.csv"
    good_r2 = tmp_path / "good_r2.csv"
    with dup_r1.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        w.writerow(_make_row("rater_1", tmpl_rows[0]))
        w.writerow(_make_row("rater_1", tmpl_rows[0]))  # duplicate!
    with good_r2.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        for t in tmpl_rows:
            w.writerow(_make_row("rater_2", t))

    col_dup = _run_blind_cli(
        repo_root,
        "collect",
        "--key-map",
        str(blind_dir.with_name(blind_dir.name + "-private") / "blind_key_map.json"),
        "--raters",
        str(dup_r1),
        str(good_r2),
    )
    assert col_dup.returncode == 2
    assert "错误：双盲评分包生成或回收对账失败" in col_dup.stderr

    # Case (b): missing blindId in rater1
    miss_r1 = tmp_path / "miss_r1.csv"
    with miss_r1.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fieldnames)
        w.writeheader()
        w.writerow(_make_row("rater_1", tmpl_rows[0]))  # missing tmpl_rows[1]!

    col_miss = _run_blind_cli(
        repo_root,
        "collect",
        "--key-map",
        str(blind_dir.with_name(blind_dir.name + "-private") / "blind_key_map.json"),
        "--raters",
        str(miss_r1),
        str(good_r2),
    )
    assert col_miss.returncode == 2
    assert "错误：双盲评分包生成或回收对账失败" in col_miss.stderr
    for result, reason in ((col_dup, "重复"), (col_miss, "漏评")):
        assert reason in result.stderr
        assert result.stdout == ""
        for private in (str(tmp_path), "rater_1", "rater_2", *(row["blindId"] for row in tmpl_rows)):
            assert private not in result.stderr


@pytest.mark.tier2
@pytest.mark.feature("F10")
@pytest.mark.requires_capability("has_research_receipt_cli")
def test_t2_f10_05_batch_import_rejects_duplicate_package_or_session_digest(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F10-05: Batch import rejects duplicate packageId and conflicting receipts sharing the same sessionDigest."""
    shared_pkg = str(uuid.uuid4())
    shared_sess_digest = uuid.uuid4().hex * 2
    base = build_valid_receipt(
        package_id=shared_pkg,
        session_digest=shared_sess_digest,
        pseudonym="SUBJ-DUP-01",
        overall_score=75.0,
    )

    # (a) Exact duplicate packageId
    dir_a = tmp_path / "dup_pkg"
    dir_a.mkdir(parents=True, exist_ok=True)
    (dir_a / "a1.json").write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    (dir_a / "a2.json").write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    out_a = tmp_path / "out_a"
    proc_a = _run_receipt_cli(repo_root, "import", "--input", str(dir_a), "--out-dir", str(out_a))
    assert proc_a.returncode == 2
    assert "错误：研究回执校验或导入失败" in proc_a.stderr
    assert not (out_a / "sessions.csv").exists()

    # (b) Distinct packageId & altered score, but colliding sessionDigest
    dir_b = tmp_path / "dup_sess"
    dir_b.mkdir(parents=True, exist_ok=True)
    conflict = build_valid_receipt(
        package_id=str(uuid.uuid4()),
        session_digest=shared_sess_digest,
        pseudonym="SUBJ-DUP-02",
        overall_score=90.0,
    )
    (dir_b / "b1.json").write_text(json.dumps(base, ensure_ascii=False), encoding="utf-8")
    (dir_b / "b2.json").write_text(json.dumps(conflict, ensure_ascii=False), encoding="utf-8")
    out_b = tmp_path / "out_b"
    proc_b = _run_receipt_cli(repo_root, "import", "--input", str(dir_b), "--out-dir", str(out_b))
    assert proc_b.returncode == 2
    assert "错误：研究回执校验或导入失败" in proc_b.stderr
    assert not (out_b / "sessions.csv").exists()


# ---------------------------------------------------------------------------
# F11: Complete Statistical Metrics (research/metrics.py) (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.baseline
def test_t2_f11_01_degenerate_alpha_and_icc_rejected_sanitized(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F11-01: Constant-total alpha and zero-denominator ICC raise ValueError / CLI exit 2 with sanitized Chinese stderr."""
    const_sum = [[1.0, 3.0], [2.0, 2.0], [3.0, 1.0]]
    all_equal = [[3.0, 3.0], [3.0, 3.0]]

    with pytest.raises(ValueError):
        metrics.cronbach_alpha(const_sum)
    with pytest.raises(ValueError):
        metrics.cronbach_alpha_ci(const_sum)
    with pytest.raises(ValueError):
        metrics.icc_a1(all_equal)
    with pytest.raises(ValueError):
        metrics.icc_a1_ci(all_equal)

    alpha_csv = tmp_path / "ALPHA_CONST_SENTINEL.csv"
    with alpha_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["i1", "i2"])
        w.writerows(const_sum)

    icc_csv = tmp_path / "ICC_ZERO_SENTINEL.csv"
    with icc_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["r1", "r2"])
        w.writerows(all_equal)

    for cmd, args in (
        ("alpha", ["--csv", str(alpha_csv), "--items", "i1,i2"]),
        ("alpha-ci", ["--csv", str(alpha_csv), "--items", "i1,i2"]),
        ("icc", ["--csv", str(icc_csv), "--raters", "r1,r2"]),
        ("icc-ci", ["--csv", str(icc_csv), "--raters", "r1,r2"]),
    ):
        proc = _run_metrics_cli(repo_root, tmp_path, cmd, *args)
        assert proc.returncode == 2
        assert proc.stdout == ""
        assert "错误" in proc.stderr
        for leak in ("SENTINEL", "Traceback", "i1", "r1"):
            assert leak not in proc.stderr


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.baseline
def test_t2_f11_02_missing_nan_inf_bool_string_cells_rejected(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F11-02: Missing, NaN, Inf, boolean, and string cells are strictly rejected without imputation or echo."""
    bad_scalars: tuple[Any, ...] = (None, float("nan"), float("inf"), float("-inf"), True, "3.0")
    for bad in bad_scalars:
        with pytest.raises(ValueError):
            metrics.cronbach_alpha([[1.0, 2.0], [2.0, bad]])  # type: ignore[list-item]
        with pytest.raises(ValueError):
            metrics.cronbach_alpha_ci([[1.0, 2.0], [2.0, bad]])  # type: ignore[list-item]
        with pytest.raises(ValueError):
            metrics.icc_a1([[1.0, 2.0], [2.0, bad]])  # type: ignore[list-item]
        with pytest.raises(ValueError):
            metrics.icc_a1_ci([[1.0, 2.0], [2.0, bad]])  # type: ignore[list-item]
        with pytest.raises(ValueError):
            metrics.anova_effect_size([1.0, 2.0, 3.0, bad], [2.0, 3.0, 4.0, 5.0], [0, 0, 1, 1])  # type: ignore[list-item]
        with pytest.raises(ValueError):
            metrics.ancova_analysis([1.0, 2.0, 3.0, bad], [2.0, 3.0, 4.0, 5.0], [0, 0, 1, 1])  # type: ignore[list-item]

    for idx, cell in enumerate(("", "NaN", "-Infinity", "True", "1e9999", "sentinel_cell_val")):
        c_mat = tmp_path / f"bad_mat_{idx}.csv"
        with c_mat.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["c1", "c2"])
            w.writerow(["1.0", "2.0"])
            w.writerow(["2.0", cell])
        for cmd, opt in (("alpha", "--items"), ("alpha-ci", "--items"), ("icc", "--raters"), ("icc-ci", "--raters")):
            p = _run_metrics_cli(repo_root, tmp_path, cmd, "--csv", str(c_mat), opt, "c1,c2")
            assert p.returncode == 2 and p.stdout == "" and "错误" in p.stderr
            assert "sentinel_cell_val" not in p.stderr and "Traceback" not in p.stderr

        c_anc = tmp_path / f"bad_anc_{idx}.csv"
        with c_anc.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["pre", "post", "grp"])
            w.writerow(["1.0", "2.0", "0"])
            w.writerow(["2.0", "3.0", "0"])
            w.writerow(["3.0", "5.0", "1"])
            w.writerow([cell, "6.0", "1"])
        for cmd in ("ancova", "ancova-full"):
            p = _run_metrics_cli(
                repo_root, tmp_path, cmd, "--csv", str(c_anc), "--pre", "pre", "--post", "post", "--group", "grp"
            )
            assert p.returncode == 2 and p.stdout == "" and "错误" in p.stderr
            assert "sentinel_cell_val" not in p.stderr and "Traceback" not in p.stderr


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.baseline
def test_t2_f11_03_ancova_degenerate_designs_and_invalid_groups_rejected(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F11-03: Degenerate ANCOVA designs (n<4, !=2 groups, constant pre, collinearity, zero residual variance, bad labels) fail cleanly."""
    cases = [
        ([1.0, 2.0, 3.0], [2.0, 3.0, 5.0], [0, 0, 1]),  # n=3
        ([1.0, 2.0, 3.0, 4.0], [2.0, 3.0, 4.0, 5.0], [0, 0, 0, 0]),  # single group
        ([1.0, 2.0, 3.0, 4.0], [2.0, 3.0, 4.0, 5.0], [0, 1, 2, 0]),  # 3 groups
        ([5.0, 5.0, 5.0, 5.0], [5.0, 6.0, 7.0, 8.0], [0, 0, 1, 1]),  # constant pre
        ([0.0, 0.0, 1.0, 1.0], [1.0, 2.0, 3.0, 4.0], [0, 0, 1, 1]),  # pre == group collinear
    ]
    for pre, post, grp in cases:
        with pytest.raises(ValueError):
            metrics.anova_effect_size(pre, post, grp)
        with pytest.raises(ValueError):
            metrics.ancova_analysis(pre, post, grp)

    # Zero residual variance (post = 2*pre + 3*group) has undefined inference in ancova_analysis
    with pytest.raises(ValueError):
        metrics.ancova_analysis([1.0, 2.0, 3.0, 4.0], [2.0, 4.0, 9.0, 11.0], [0, 0, 1, 1])
    z_csv = tmp_path / "zero_res.csv"
    with z_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["pre", "post", "grp"])
        for pv, qv, gv in zip((1.0, 2.0, 3.0, 4.0), (2.0, 4.0, 9.0, 11.0), (0, 0, 1, 1)):
            w.writerow([pv, qv, gv])
    p_zero = _run_metrics_cli(
        repo_root, tmp_path, "ancova-full", "--csv", str(z_csv), "--pre", "pre", "--post", "post", "--group", "grp"
    )
    assert p_zero.returncode == 2 and p_zero.stdout == "" and "错误" in p_zero.stderr

    for bad_grp in ([True, False, True, False], [1.0, 1.0, 0.0, 0.0], ["arm_a", "arm_a", "arm_b", "arm_b"]):
        with pytest.raises(ValueError):
            metrics.ancova_analysis([1.0, 2.0, 3.0, 4.0], [2.0, 3.0, 4.0, 5.0], bad_grp)  # type: ignore[arg-type]

    for idx, grp_cells in enumerate((["1.0", "1.0", "0.0", "0.0"], ["True", "True", "False", "False"], ["arm_a", "arm_a", "arm_b", "arm_b"])):
        p_csv = tmp_path / f"bad_grp_{idx}.csv"
        with p_csv.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["pre", "post", "grp"])
            for pv, qv, gv in zip(("1.0", "2.0", "3.0", "4.0"), ("2.0", "3.0", "5.0", "6.0"), grp_cells):
                w.writerow([pv, qv, gv])
        for cmd in ("ancova", "ancova-full"):
            proc = _run_metrics_cli(
                repo_root, tmp_path, cmd, "--csv", str(p_csv), "--pre", "pre", "--post", "post", "--group", "grp"
            )
            assert proc.returncode == 2 and proc.stdout == "" and "错误" in proc.stderr
            assert "arm_a" not in proc.stderr


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.baseline
def test_t2_f11_04_overflow_and_nonzero_d_underflow_rejected(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F11-04: Floating-point overflow and underflow of non-zero slope/effect size d are rejected (never return fake 0.0)."""
    pre_uf = [v * 1e200 for v in (1.0, 2.0, 4.0, 2.0, 3.0, 5.0)]
    post_uf = [v * 1e-200 for v in (5.0, 7.0, 11.0, 10.0, 12.0, 16.0)]
    grp_uf = [0, 0, 0, 1, 1, 1]
    with pytest.raises(ValueError):
        metrics.ancova_analysis(pre_uf, post_uf, grp_uf)

    pre_d = [v * (2.0**700) for v in (-1.0, 1.0, -1.0, 1.0, 0.0)]
    post_d = [v * (2.0**-700) for v in (0.0, 0.0, 1.0, 1.0, 1.0)]
    grp_d = [0, 0, 1, 1, 1]
    with pytest.raises(ValueError):
        metrics.anova_effect_size(pre_d, post_d, grp_d)
    with pytest.raises(ValueError):
        metrics.ancova_analysis(pre_d, post_d, grp_d)

    with pytest.raises(ValueError):
        metrics.cronbach_alpha([[1e308, 1e308], [-1e308, -1e308], [1e308, -1e308]])
    with pytest.raises(ValueError):
        metrics.icc_a1([[1e308, -1e308], [-1e308, 1e308]])

    uf_csv = tmp_path / "underflow.csv"
    with uf_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["pre", "post", "grp"])
        for pv, qv, gv in zip(pre_d, post_d, grp_d):
            w.writerow([repr(pv), repr(qv), str(gv)])
    proc = _run_metrics_cli(
        repo_root, tmp_path, "ancova-full", "--csv", str(uf_csv), "--pre", "pre", "--post", "post", "--group", "grp"
    )
    assert proc.returncode == 2 and proc.stdout == "" and "错误" in proc.stderr


@pytest.mark.tier2
@pytest.mark.feature("F11")
@pytest.mark.baseline
def test_t2_f11_05_cli_malformed_csv_and_error_sanitization(
    repo_root: Path, tmp_path: Path
) -> None:
    """T2-F11-05: Malformed CSVs, unknown flags, and out-of-range parameters exit 2 without echoing paths, columns, or tracebacks."""
    sentinel_path = tmp_path / "SECRET_PATH_SENTINEL.csv"

    # (a) CRLF + BOM short row
    raw_a = "\ufeffcol_a,col_b\r\n1.0,2.0\r\n3.0\r\n".encode("utf-8")
    sentinel_path.write_bytes(raw_a)
    p_a = _run_metrics_cli(repo_root, tmp_path, "alpha", "--csv", str(sentinel_path), "--items", "col_a,col_b")
    assert sentinel_path.read_bytes() == raw_a

    # (b) duplicate header
    raw_b = b"dup_col,dup_col\n1.0,2.0\n3.0,4.0\n"
    sentinel_path.write_bytes(raw_b)
    p_b = _run_metrics_cli(repo_root, tmp_path, "alpha", "--csv", str(sentinel_path), "--items", "dup_col,dup_col")

    # (c) invalid UTF-8
    raw_c = b"\xff\xfe\x00\x00invalid_utf8"
    sentinel_path.write_bytes(raw_c)
    p_c = _run_metrics_cli(repo_root, tmp_path, "alpha", "--csv", str(sentinel_path), "--items", "a,b")

    # (d) unknown flag
    p_d = _run_metrics_cli(repo_root, tmp_path, "alpha", "--bad-sentinel-flag")

    # (e) out-of-range p-value & confidence=1.0
    p_e1 = _run_metrics_cli(repo_root, tmp_path, "holm", "--p-values", "0.1,1.5")
    p_e2 = _run_metrics_cli(repo_root, tmp_path, "alpha-ci", "--csv", str(sentinel_path), "--items", "a,b", "--confidence", "1.0")

    for proc in (p_a, p_b, p_c, p_d, p_e1, p_e2):
        assert proc.returncode == 2
        assert proc.stdout == ""
        assert "错误" in proc.stderr
        for forbidden in ("SECRET_PATH_SENTINEL", "bad-sentinel-flag", "col_a", "dup_col", "Traceback"):
            assert forbidden not in proc.stderr


# ---------------------------------------------------------------------------
# F12: Controlled Testing Mode & Verifiable De-identified Receipt Export (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f12_01_controlled_mode_suppresses_hints_and_rubric_cues(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F12-01: Controlled testing mode suppresses studentHint, hiddenReferences, and mid-session rubric scores."""
    db_url = pg_instance.create_database(f"t2_f12_01_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f1201", "training_notice", "text_egress", "research_participation")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(
        client,
        "c01",
        detail["releaseId"],
        controlledMode=True,
        studyArm="intervention",
        timepoint="T0",
        formId="form_a",
    )
    assert sess.get("controlledMode") is True
    assert not (sess.get("opening") or {}).get("studentHint")
    assert "hiddenReferences" not in json.dumps(sess, ensure_ascii=False)

    gs, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
    assert gs == 200
    assert not (sd.get("opening") or {}).get("studentHint")

    td, _ = play_text_turn(client, sess["sessionId"], int(sd["revision"]), SAMPLE_TEXT_ANSWERS[0])
    td_blob = json.dumps(td, ensure_ascii=False)
    assert "hiddenReferences" not in td_blob
    assert "overallScore" not in td_blob


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f12_02_incomplete_sessions_cannot_export_receipt(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F12-02: OPEN, ABANDONED, and SUBMITTED/SCORE_FAILED sessions reject research-receipt export with 409."""
    db_url = pg_instance.create_database(f"t2_f12_02_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f1202", "training_notice", "text_egress", "research_participation")
    detail = get_scenario_detail(client, "c01")

    # 1) OPEN
    s_open = create_session(client, "c01", detail["releaseId"], controlledMode=True, studyArm="control", timepoint="T0", formId="form_a")
    st1, b1 = _export_receipt(client, s_open["sessionId"])
    assert st1 == 409 and b1["code"] in {"REPORT_NOT_READY", "REPORT_NOT_EXPORTABLE"}

    # 2) ABANDONED
    s_ab = create_session(client, "c01", detail["releaseId"], controlledMode=True, studyArm="control", timepoint="T0", formId="form_a")
    ast, _, _ = client.write(
        "POST",
        f"/api/v1/sessions/{s_ab['sessionId']}/abandon",
        {},
        if_match=int(s_ab["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert ast == 204
    st2, b2 = _export_receipt(client, s_ab["sessionId"])
    assert st2 == 409 and b2["code"] in {"REPORT_NOT_READY", "REPORT_NOT_EXPORTABLE"}

    # 3) SCORE_FAILED via DB mark after submit
    s_sf = create_session(client, "c01", detail["releaseId"], controlledMode=True, studyArm="control", timepoint="T0", formId="form_a")
    _, rev_sf = play_text_turn(client, s_sf["sessionId"], int(s_sf["revision"]), SAMPLE_TEXT_ANSWERS[0])
    conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")
    with psycopg.connect(conn_url) as conn:
        conn.execute("UPDATE training_sessions SET state = 'SCORE_FAILED' WHERE id = %s", (s_sf["sessionId"],))
        conn.commit()
    st3, b3 = _export_receipt(client, s_sf["sessionId"])
    assert st3 == 409 and b3["code"] in {"REPORT_NOT_READY", "REPORT_NOT_EXPORTABLE"}
    _ = rev_sf


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f12_03_cross_user_receipt_and_report_access_returns_404(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F12-03: Account B requesting Account A's report, report/export, or research-receipt gets 404 RESOURCE_NOT_FOUND."""
    db_url = pg_instance.create_database(f"t2_f12_03_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client_a: ApiClient = api_client_factory(srv.base_url)
    client_b: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client_a, "t2f1203a", "training_notice", "text_egress", "research_participation")
    register_with_consents(client_b, "t2f1203b", "training_notice", "text_egress", "research_participation")

    detail = get_scenario_detail(client_a, "c01")
    sess_a = create_session(
        client_a,
        "c01",
        detail["releaseId"],
        controlledMode=True,
        studyArm="intervention",
        timepoint="T0",
        formId="form_a",
    )
    _, rev_a = play_text_turn(client_a, sess_a["sessionId"], int(sess_a["revision"]), SAMPLE_TEXT_ANSWERS[0])
    submit_and_poll_report(client_a, sess_a["sessionId"], rev_a)

    for path in (
        f"/api/v1/sessions/{sess_a['sessionId']}/report",
        f"/api/v1/sessions/{sess_a['sessionId']}/report/export",
    ):
        st, _, body = client_b.request("GET", path)
        assert st == 404 and body["code"] == "RESOURCE_NOT_FOUND"

    st_r, body_r = _export_receipt(client_b, sess_a["sessionId"])
    assert st_r == 404 and body_r["code"] == "RESOURCE_NOT_FOUND"


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f12_04_voice_controlled_receipt_excludes_raw_audio_and_paths(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F12-04: Voice controlled receipt exports numeric auxiliaryAcoustic & transcriptTurns with zero raw audio/PII/paths."""
    db_url = pg_instance.create_database(f"t2_f12_04_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    handle, password = register_with_consents(
        client,
        "alice_secret_handle",
        "training_notice",
        "text_egress",
        "voice_asr_egress",
        "research_participation",
    )

    openai_stub.set_actor_mode("healthy", model="actor-f1204")
    openai_stub.set_judge_mode("healthy", model="judge-f1204")
    openai_stub.set_asr_mode("healthy", model="asr-f1204", text=SAMPLE_TEXT_ANSWERS[0])

    try:
        put_byok_slot(client, "actor", base_url=openai_stub.base_url, model_id="actor-f1204", api_key="sk-f12-444")
        put_byok_slot(client, "judge", base_url=openai_stub.base_url, model_id="judge-f1204", copy_key_from_slot="actor")
        put_byok_slot(client, "asr", protocol="audio_transcriptions", base_url=openai_stub.base_url, model_id="asr-f1204", copy_key_from_slot="actor")

        detail = get_scenario_detail(client, "c01")
        sess = create_session(
            client,
            "c01",
            detail["releaseId"],
            modality="voice",
            controlledMode=True,
            studyArm="intervention",
            timepoint="T0",
            formId="form_a",
        )
        st_vt, _, t_v = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/turns",
            {"modality": "voice"},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_vt == 202
        _, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
        st_up, _, _ = client.upload_multipart(
            f"/api/v1/sessions/{sess['sessionId']}/turns/{t_v['turnId']}/audio",
            field_name="file",
            filename="voice.wav",
            content_type="audio/wav",
            data=make_speech_wav(speech_sec=3.0, pause_count=2, pause_sec=0.5),
            if_match=int(sd["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_up == 202
        poll_turn_state(client, sess["sessionId"], t_v["turnId"], ("TRANSCRIPT_REVIEW",), timeout=30.0)
        _, _, sd_rev = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
        st_conf, _, _ = client.write(
            "PUT",
            f"/api/v1/sessions/{sess['sessionId']}/turns/{t_v['turnId']}/confirm",
            {"text": SAMPLE_TEXT_ANSWERS[0], "source": "corrected_asr"},
            if_match=int(sd_rev["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_conf == 202
        poll_turn_state(client, sess["sessionId"], t_v["turnId"], ("COMPLETE",), timeout=30.0)
        _, _, sd_done = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
        submit_and_poll_report(client, sess["sessionId"], int(sd_done["revision"]))

        st_exp, receipt = _export_receipt(client, sess["sessionId"])
        assert st_exp == 200
        ok, errs = verify_receipt(receipt, forbidden_values=(handle, password))
        assert ok is True and errs == [], errs
        assert scan_pii(receipt, forbidden_values=(handle, password)) == []
        s_entry = receipt["payload"]["sessions"][0]
        assert isinstance(s_entry.get("auxiliaryAcoustic"), dict)
        assert len(s_entry.get("transcriptTurns") or []) >= 1
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f12_05_idempotency_conflict_and_stale_revision_on_controlled_session(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F12-05: Reusing Idempotency-Key with altered studyArm returns 409 IDEMPOTENCY_CONFLICT and stale If-Match returns 412."""
    db_url = pg_instance.create_database(f"t2_f12_05_{uuid.uuid4().hex[:8]}", seed_mode="all")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f1205", "training_notice", "text_egress", "research_participation")
    detail = get_scenario_detail(client, "c01")

    idem_k = client.new_key()
    st1, _, sess = client.write(
        "POST",
        "/api/v1/sessions",
        {
            "scenarioId": "c01",
            "releaseId": detail["releaseId"],
            "modality": "text",
            "controlledMode": True,
            "studyArm": "intervention",
            "timepoint": "T0",
            "formId": "form_a",
        },
        idempotency_key=idem_k,
        csrf_token=client.csrf(),
    )
    assert st1 == 201

    st_conflict, _, err_conflict = client.write(
        "POST",
        "/api/v1/sessions",
        {
            "scenarioId": "c01",
            "releaseId": detail["releaseId"],
            "modality": "text",
            "controlledMode": True,
            "studyArm": "control",
            "timepoint": "T0",
            "formId": "form_a",
        },
        idempotency_key=idem_k,
        csrf_token=client.csrf(),
    )
    assert st_conflict == 409 and err_conflict["code"] == "IDEMPOTENCY_CONFLICT"

    _, _rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
    st_stale, _, err_stale = client.write(
        "POST",
        f"/api/v1/sessions/{sess['sessionId']}/submit",
        {},
        if_match=0,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_stale == 412 and err_stale["code"] == "STALE_REVISION"

    _, _, sd_after = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
    assert sd_after["state"] == "OPEN"
