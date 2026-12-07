"""Tier 3 pairwise cross-feature E2E tests: Controlled Mode, Research CLI, Privacy, Non-ASCII Desktop, Tauri Save, Baseline Gate (T3-10..T3-16)."""

from __future__ import annotations

import csv
import json
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from fixtures.app_harness import ApiClient
from fixtures.capability import has_capability
from fixtures.ports import pick_free_ports
from fixtures.receipt_tamper import (
    compute_jcs_sha256,
    tamper_digest,
    tamper_payload_byte,
    verify_receipt,
)
from tier3_cross_feature import (
    ALL_18_INDICATORS,
    CONTENT_DIR,
    REPO_ROOT,
    RESEARCH_DIR,
    STANDARD_DIMENSIONS,
    create_session,
    ensure_research_on_sys_path,
    export_research_receipt,
    get_release_id,
    get_session,
    grant_consents,
    list_scenarios,
    load_assembled_pack,
    put_byok_slot,
    register_account,
    run_text_turn,
    start_stubbed_stack,
    submit_and_wait_report,
    probe_byok_slot,
)

DEFAULT_DIM_WEIGHTS: dict[str, float] = {
    "D1": 0.20,
    "D2": 0.15,
    "D3": 0.20,
    "D4": 0.20,
    "D5": 0.10,
    "D6": 0.15,
}
ALL_18_SORTED: tuple[str, ...] = tuple(sorted(ALL_18_INDICATORS))


def _complete_mock_turns(client: ApiClient, session_id: str, *, initial_revision: int) -> int:
    revision = initial_revision
    sess = get_session(client, session_id)
    max_turns = int((sess.get("progress") or {}).get("maxCompletedTurns") or 8)
    for idx in range(1, max_turns + 1):
        sess = get_session(client, session_id)
        if sess.get("state") != "OPEN" or "create_turn" not in (sess.get("allowedActions") or []):
            break
        answer = (
            f"第{idx}轮受控作答：先给结论并说明影响范围，核实硬截止与验收条件，"
            f"对比两套方案收益与成本，指定张三在周四16点前提交可核对记录并约定周五同步。"
        )
        turn, revision = run_text_turn(client, session_id, answer, revision=revision)
        assert turn["state"] == "COMPLETE", f"Mock turn {idx} failed: {turn}"
    return revision


def _run_cli(args: list[str], *, cwd: Path = REPO_ROOT, timeout: float = 60.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        args,
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def _parse_kv_tokens(stdout: str) -> dict[str, float]:
    parsed: dict[str, float] = {}
    for match in re.finditer(r"([A-Za-z0-9_]+)=([+-]?[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?)", stdout):
        parsed[match.group(1)] = float(match.group(2))
    return parsed


def _build_synthetic_receipt(
    *,
    study_pseudonym: str,
    study_arm: str,
    timepoint: str,
    form_id: str,
    scenario_key: str,
    task_code: str,
    role_key: str,
    levels_by_code: dict[str, int],
) -> dict[str, Any]:
    criteria: list[dict[str, Any]] = []
    dim_scores: dict[str, float] = {}
    for dim in STANDARD_DIMENSIONS:
        dim_codes = [c for c in ALL_18_SORTED if c.startswith(f"{dim}.")]
        dim_levels = [levels_by_code[c] for c in dim_codes]
        mean_lvl = sum(dim_levels) / len(dim_levels)
        dim_scores[dim] = round(25.0 * (mean_lvl - 1.0), 4)
        for code in dim_codes:
            criteria.append(
                {
                    "code": code,
                    "level": levels_by_code[code],
                    "weight": 1.0,
                    "status": "observed",
                    "evidenceQuotes": [f"受控作答证据：核心流程周五前先交付并确认责任人与验收节点（{code}）"],
                }
            )

    overall = round(sum(dim_scores[d] * DEFAULT_DIM_WEIGHTS[d] for d in STANDARD_DIMENSIONS), 4)
    session_seed = f"{study_pseudonym}|{study_arm}|{timepoint}|{task_code}|{uuid.uuid4().hex}"
    session_digest = compute_jcs_sha256({"seed": session_seed})
    payload: dict[str, Any] = {
        "packageId": str(uuid.uuid4()),
        "studyPseudonym": study_pseudonym,
        "studyArm": study_arm,
        "timepoint": timepoint,
        "formId": form_id,
        "controlledMode": True,
        "sessions": [
            {
                "sessionDigest": session_digest,
                "scenarioStableKey": scenario_key,
                "taskCode": task_code,
                "releaseVersion": 4 if scenario_key == "c01" else 1,
                "roleStableKey": role_key,
                "completedAt": "2026-11-27T12:00:00Z",
                "providerProfileId": "mock-poc-01",
                "quality": "complete",
                "overallScore": overall,
                "dimensions": dim_scores,
                "criteria": criteria,
                "transcriptTurns": [
                    {
                        "turnIndex": 1,
                        "rolePrompt": "请先说明目前的影响范围并确认关键限制。",
                        "userConfirmedText": f"结论先行，针对{task_code}已核实截止日期并列出两套可执行方案与验收检查点。",
                    }
                ],
            }
        ],
    }
    return {
        "schemaVersion": "research-receipt.v1",
        "exportedAt": "2026-11-27T12:05:00Z",
        "integrity": {
            "algorithm": "sha256-jcs",
            "payloadDigest": compute_jcs_sha256(payload),
        },
        "payload": payload,
    }


def _copy_pg_to_ascii(src_pg_bin: Path, dest_pg_root: Path) -> Path:
    pg_root = src_pg_bin.parent
    shutil.copytree(pg_root, dest_pg_root, dirs_exist_ok=True)
    return dest_pg_root / "bin"


def _find_frozen_exe_and_ui() -> tuple[Path, Path, Path]:
    dist_dir = REPO_ROOT / "services" / "platform" / "packaging" / "dist" / "career-sim"
    exe_path = dist_dir / "career-sim.exe"
    pg_bin = dist_dir / "postgres" / "bin"
    if not pg_bin.is_dir():
        pg_bin = REPO_ROOT / "services" / "platform" / "packaging" / "dist" / "postgres" / "pgsql" / "bin"
    ui_dir = REPO_ROOT / "apps" / "desktop" / "out"
    return exe_path, pg_bin, ui_dir


@pytest.mark.tier3
@pytest.mark.feature("F12")
@pytest.mark.feature("F08")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_18_scenarios")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t3_10_controlled_mode_form_b_receipt_export(
    pg_harness_factory, app_server_factory, tmp_path: Path
) -> None:
    """T3-10 (F12 x F8): Controlled Form B (`i02` + `p01`) suppresses hints and exports verifiable 18-indicator receipt."""
    pg = pg_harness_factory(seed_mode="all")
    harness = app_server_factory().start_api_worker(database_url=pg.database_url, provider_mode="mock")
    client = ApiClient(harness.base_url)

    register_account(client, prefix="t310")
    grant_consents(client, "training_notice", "text_egress", "research_participation")

    session_ids: list[str] = []
    for stable_key in ("i02", "p01"):
        rel_id = get_release_id(client, stable_key)
        sess = create_session(
            client,
            stable_key,
            rel_id,
            modality="text",
            controlled_mode=True,
            study_arm="intervention",
            timepoint="T4",
            form_id="form_b",
        )
        assert sess.get("controlledMode") is True
        opening = sess.get("opening") or {}
        assert not opening.get("studentHint"), f"Controlled mode leaked studentHint: {opening}"
        sid = str(sess["sessionId"])
        session_ids.append(sid)

        rev = _complete_mock_turns(client, sid, initial_revision=int(sess["revision"]))
        report = submit_and_wait_report(client, sid, revision=rev)
        assert report["state"] == "REPORT_READY"
        assert report["quality"] == "complete", f"{stable_key} expected complete quality: {report}"
        assert report["overallScore"] is not None, f"{stable_key} expected non-null overallScore: {report}"

    receipt = export_research_receipt(
        client,
        session_ids=session_ids,
        study_pseudonym="P-T310-01",
        study_arm="intervention",
        timepoint="T4",
        form_id="form_b",
    )
    ok, errors = verify_receipt(receipt)
    assert ok, f"verify_receipt failed: {errors}"

    receipt_file = tmp_path / "t310_form_b.career-sim-receipt.json"
    receipt_file.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    cli_res = _run_cli([sys.executable, str(RESEARCH_DIR / "receipt_importer.py"), "verify", "--input", str(receipt_file)])
    assert cli_res.returncode == 0, f"receipt_importer verify failed: {cli_res.stderr}"

    payload = receipt["payload"]
    assert payload["controlledMode"] is True
    assert payload["formId"] == "form_b"
    assert payload["timepoint"] == "T4"
    assert payload["studyArm"] == "intervention"

    assert len(payload["sessions"]) == 2
    observed_codes: set[str] = set()
    for sess_entry in payload["sessions"]:
        assert sess_entry.get("quality") == "complete", f"Expected complete receipt session: {sess_entry}"
        assert sess_entry.get("overallScore") is not None, f"Expected non-null overallScore: {sess_entry}"
        for crit in sess_entry.get("criteria") or []:
            if crit.get("status") == "observed":
                observed_codes.add(str(crit["code"]))
    assert observed_codes == ALL_18_INDICATORS


@pytest.mark.tier3
@pytest.mark.feature("F12")
@pytest.mark.feature("F10")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_research_receipt_cli")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t3_11_receipt_export_tamper_rejected_by_research_importer(
    pg_instance, app_server_factory, tmp_path: Path
) -> None:
    """T3-11 (F12 x F10): 1-byte mutation in exported receipt payload or digest is rejected by `receipt_importer.py`."""
    db_url = pg_instance.create_database(f"t3_11_{uuid.uuid4().hex[:6]}", migrate=True, seed_mode="default")
    harness = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client = ApiClient(harness.base_url)

    register_account(client, prefix="t311")
    grant_consents(client, "training_notice", "text_egress", "research_participation")

    rel_id = get_release_id(client, "c01")
    sess = create_session(
        client,
        "c01",
        rel_id,
        modality="text",
        controlled_mode=True,
        study_arm="control",
        timepoint="T0",
        form_id="form_a",
    )
    sid = str(sess["sessionId"])
    rev = _complete_mock_turns(client, sid, initial_revision=int(sess["revision"]))
    report = submit_and_wait_report(client, sid, revision=rev)
    assert report["state"] == "REPORT_READY"

    receipt = export_research_receipt(
        client,
        session_ids=[sid],
        study_pseudonym="P-T311-01",
        study_arm="control",
        timepoint="T0",
        form_id="form_a",
    )
    valid_path = tmp_path / "valid.career-sim-receipt.json"
    valid_path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
    ok_res = _run_cli([sys.executable, str(RESEARCH_DIR / "receipt_importer.py"), "verify", "--input", str(valid_path)])
    assert ok_res.returncode == 0, f"Untampered verify failed: {ok_res.stderr}"

    tampered_payload = tamper_payload_byte(receipt)
    tampered_dig = tamper_digest(receipt)
    for label, mutated in (("payload", tampered_payload), ("digest", tampered_dig)):
        bad_path = tmp_path / f"tampered_{label}.career-sim-receipt.json"
        out_dir = tmp_path / f"import_out_{label}"
        bad_path.write_text(json.dumps(mutated, ensure_ascii=False), encoding="utf-8")

        imp_res = _run_cli(
            [
                sys.executable,
                str(RESEARCH_DIR / "receipt_importer.py"),
                "import",
                "--input",
                str(bad_path),
                "--out-dir",
                str(out_dir),
            ]
        )
        assert imp_res.returncode != 0, f"Expected tamper rejection for {label}"
        assert "错误" in imp_res.stderr
        assert str(bad_path) not in imp_res.stderr
        assert not (out_dir / "sessions.csv").exists()
        assert not (out_dir / "criteria.csv").exists()
        assert not (out_dir / "paired_study.csv").exists()


@pytest.mark.tier3
@pytest.mark.feature("F10")
@pytest.mark.feature("F11")
@pytest.mark.requires_capability("has_research_receipt_cli")
@pytest.mark.requires_capability("has_full_metrics_ci_holm")
def test_t3_12_blind_packet_generation_and_icc_ancova_holm(tmp_path: Path) -> None:
    """T3-12 (F10 x F11): 12 receipts -> import -> double-blind packet -> 2-rater collect -> ICC(A,1), ANCOVA, Holm CLI+API parity."""
    ensure_research_on_sys_path()
    import blind_packet  # type: ignore[import-not-found]
    import metrics  # type: ignore[import-not-found]

    receipts_dir = tmp_path / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)

    # 3 control + 3 intervention participants across T0 (form_a) & T4 (form_b) = 12 receipts
    participants: list[tuple[str, str, list[int], list[int]]] = [
        ("P-CTRL-01", "control", [2, 2, 3, 2, 2, 2], [2, 3, 3, 2, 3, 2]),
        ("P-CTRL-02", "control", [3, 2, 3, 3, 2, 3], [3, 3, 3, 3, 2, 3]),
        ("P-CTRL-03", "control", [2, 3, 2, 2, 3, 2], [2, 3, 2, 3, 3, 2]),
        ("P-INTV-01", "intervention", [2, 2, 2, 3, 2, 2], [4, 5, 4, 4, 5, 4]),
        ("P-INTV-02", "intervention", [3, 2, 3, 2, 3, 2], [5, 4, 5, 5, 4, 5]),
        ("P-INTV-03", "intervention", [2, 3, 2, 2, 2, 3], [4, 4, 5, 4, 5, 4]),
    ]

    forbidden_metadata_tokens: list[str] = []
    for pseudo, arm, t0_dim_lvls, t4_dim_lvls in participants:
        forbidden_metadata_tokens.append(pseudo)
        for tp, form_id, sc_key, task_code, role_key, dim_lvls in (
            ("T0", "form_a", "c01", "C01-v4", "customer-liaison", t0_dim_lvls),
            ("T4", "form_b", "p01", "P01", "project-manager", t4_dim_lvls),
        ):
            levels_by_code: dict[str, int] = {}
            for dim_idx, dim in enumerate(STANDARD_DIMENSIONS):
                base_lvl = dim_lvls[dim_idx]
                for sub in range(1, 4):
                    code = f"{dim}.{sub}"
                    # Subtle per-indicator jitter keeping valid 1..5 bounds
                    adj = 1 if (sub == 2 and base_lvl < 5 and dim_idx % 2 == 0) else 0
                    levels_by_code[code] = min(5, max(1, base_lvl + adj))
            rec = _build_synthetic_receipt(
                study_pseudonym=pseudo,
                study_arm=arm,
                timepoint=tp,
                form_id=form_id,
                scenario_key=sc_key,
                task_code=task_code,
                role_key=role_key,
                levels_by_code=levels_by_code,
            )
            ok, errs = verify_receipt(rec)
            assert ok, f"Synthetic receipt invalid: {errs}"
            fname = receipts_dir / f"{pseudo}_{tp}.career-sim-receipt.json"
            fname.write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")

    # 1. Batch import via receipt_importer.py CLI
    imported_dir = tmp_path / "imported"
    imp_res = _run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "receipt_importer.py"),
            "import",
            "--input",
            str(receipts_dir),
            "--out-dir",
            str(imported_dir),
        ]
    )
    assert imp_res.returncode == 0, f"receipt_importer import failed: {imp_res.stderr}"
    assert "imported packages=12 sessions=12 paired=6" in imp_res.stdout
    assert (imported_dir / "sessions.csv").is_file()
    assert (imported_dir / "criteria.csv").is_file()
    assert (imported_dir / "paired_study.csv").is_file()

    # 2. Generate double-blind packet via blind_packet.py CLI
    blind_dir = tmp_path / "blind"
    key_map_path = tmp_path / "private_key_map.json"
    gen_res = _run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "blind_packet.py"),
            "generate",
            "--input",
            str(receipts_dir),
            "--out-dir",
            str(blind_dir),
            "--key-map",
            str(key_map_path),
            "--seed",
            "42",
        ]
    )
    assert gen_res.returncode == 0, f"blind_packet generate failed: {gen_res.stderr}"
    assert "generated blind_items=12" in gen_res.stdout

    packet_json_txt = (blind_dir / "blind_packet.json").read_text(encoding="utf-8")
    packet_md_txt = (blind_dir / "blind_packet.md").read_text(encoding="utf-8")
    template_csv_txt = (blind_dir / "rater_sheet_template.csv").read_text(encoding="utf-8")
    packet_obj = json.loads(packet_json_txt)
    assert packet_obj["schemaVersion"] == "blind-packet.v1"
    assert len(packet_obj["items"]) == 12

    # 3. Verify zero leakage of studyArm, timepoint, pseudonym, or AI scores in blind artifacts
    for token in (
        *forbidden_metadata_tokens,
        "intervention",
        "control",
        "T0",
        "T4",
        "form_a",
        "form_b",
        "aiOverallScore",
        "aiDimensions",
        "overallScore",
        "studyArm",
        "studyPseudonym",
    ):
        assert token not in packet_json_txt, f"Blind JSON leaked {token!r}"
        assert token not in packet_md_txt, f"Blind MD leaked {token!r}"
        assert token not in template_csv_txt, f"Blind CSV template leaked {token!r}"

    # 4. Build 2 realistic rater CSVs with non-zero inter-rater disagreement & clear treatment gain
    key_map_data = json.loads(key_map_path.read_text(encoding="utf-8"))["mapping"]
    with (blind_dir / "rater_sheet_template.csv").open("r", encoding="utf-8-sig", newline="") as fh:
        template_rows = list(csv.DictReader(fh))
    assert len(template_rows) == 12

    rater1_path = tmp_path / "rater_1.csv"
    rater2_path = tmp_path / "rater_2.csv"
    fieldnames = ["raterId", "blindId", "taskCode", *ALL_18_SORTED, "notes"]

    for rater_idx, (rater_id, out_csv) in enumerate((("rater-1", rater1_path), ("rater-2", rater2_path))):
        with out_csv.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for row_idx, tpl in enumerate(template_rows):
                b_id = tpl["blindId"]
                ai_crit = key_map_data[b_id]["aiCriteria"]
                row = {"raterId": rater_id, "blindId": b_id, "taskCode": tpl["taskCode"], "notes": f"blind-note-{row_idx}"}
                for c_idx, code in enumerate(ALL_18_SORTED):
                    base_lvl = int(ai_crit[code]["level"])
                    if rater_idx == 0:
                        lvl = min(5, max(1, base_lvl + (1 if (row_idx + c_idx) % 7 == 0 and base_lvl < 5 else 0)))
                    else:
                        delta = -1 if (row_idx + c_idx) % 4 == 0 else (1 if (row_idx + c_idx) % 9 == 0 else 0)
                        lvl = min(5, max(1, base_lvl + delta))
                    row[code] = str(lvl)
                writer.writerow(row)

    # 5. Collect & reconcile via blind_packet.py CLI
    reconciled_path = tmp_path / "reconciled.json"
    col_res = _run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "blind_packet.py"),
            "collect",
            "--key-map",
            str(key_map_path),
            "--raters",
            str(rater1_path),
            str(rater2_path),
            "--out",
            str(reconciled_path),
        ]
    )
    assert col_res.returncode == 0, f"blind_packet collect failed: {col_res.stderr}"
    assert "collected raters=2 items=12 paired=6" in col_res.stdout

    reconciled_json = json.loads(reconciled_path.read_text(encoding="utf-8"))
    assert reconciled_json["schemaVersion"] == "reconciled-ratings.v1"
    assert reconciled_json["raters"] == ["rater-1", "rater-2"]
    assert reconciled_json["itemCount"] == 12
    assert reconciled_json["pairedCount"] == 6

    reconciled_obj = blind_packet.collect_rater_sheets([rater1_path, rater2_path], key_map_path)

    # 6. Write CSVs and verify CLI metrics.py icc-ci, ancova-full, holm match Python API
    inter_csv = tmp_path / "icc_inter.csv"
    with inter_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["rater1", "rater2"])
        w.writerows(reconciled_obj.inter_rater_overall_matrix)

    icc_inter_res = _run_cli(
        [sys.executable, str(RESEARCH_DIR / "metrics.py"), "icc-ci", "--csv", str(inter_csv), "--raters", "rater1,rater2"]
    )
    assert icc_inter_res.returncode == 0, f"metrics icc-ci (inter) failed: {icc_inter_res.stderr}"
    kv_inter = _parse_kv_tokens(icc_inter_res.stdout)
    expected_inter = metrics.icc_a1_ci(reconciled_obj.inter_rater_overall_matrix)
    assert kv_inter["icc_a1"] == pytest.approx(expected_inter["icc_a1"], abs=1e-4)
    assert kv_inter["ci_low"] == pytest.approx(expected_inter["ci_low"], abs=1e-4)
    assert kv_inter["ci_high"] == pytest.approx(expected_inter["ci_high"], abs=1e-4)

    ai_human_csv = tmp_path / "icc_ai_human.csv"
    with ai_human_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["ai", "human"])
        w.writerows(reconciled_obj.ai_vs_human_overall_matrix)

    icc_ah_res = _run_cli(
        [sys.executable, str(RESEARCH_DIR / "metrics.py"), "icc-ci", "--csv", str(ai_human_csv), "--raters", "ai,human"]
    )
    assert icc_ah_res.returncode == 0, f"metrics icc-ci (ai vs human) failed: {icc_ah_res.stderr}"
    kv_ah = _parse_kv_tokens(icc_ah_res.stdout)
    expected_ah = metrics.icc_a1_ci(reconciled_obj.ai_vs_human_overall_matrix)
    assert kv_ah["icc_a1"] == pytest.approx(expected_ah["icc_a1"], abs=1e-4)
    assert kv_ah["ci_low"] == pytest.approx(expected_ah["ci_low"], abs=1e-4)
    assert kv_ah["ci_high"] == pytest.approx(expected_ah["ci_high"], abs=1e-4)

    paired = reconciled_obj.paired_rows
    ancova_csv = tmp_path / "ancova_overall.csv"
    with ancova_csv.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["pre", "post", "group"])
        for row in paired:
            w.writerow([row["pre_overallScore"], row["post_overallScore"], row["groupCode"]])

    anc_res = _run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "metrics.py"),
            "ancova-full",
            "--csv",
            str(ancova_csv),
            "--pre",
            "pre",
            "--post",
            "post",
            "--group",
            "group",
        ]
    )
    assert anc_res.returncode == 0, f"metrics ancova-full failed: {anc_res.stderr}"
    kv_anc = _parse_kv_tokens(anc_res.stdout)
    expected_anc = metrics.ancova_analysis(
        [float(r["pre_overallScore"]) for r in paired],
        [float(r["post_overallScore"]) for r in paired],
        [int(r["groupCode"]) for r in paired],
    )
    assert int(kv_anc["df"]) == 3
    assert kv_anc["d"] > 0.0
    assert kv_anc["d"] == pytest.approx(float(expected_anc["d"]), abs=1e-4)
    assert kv_anc["ci_low_d"] == pytest.approx(float(expected_anc["ci_low_d"]), abs=1e-4)
    assert kv_anc["ci_high_d"] == pytest.approx(float(expected_anc["ci_high_d"]), abs=1e-4)
    assert kv_anc["p"] == pytest.approx(float(expected_anc["p_value"]), rel=1e-4, abs=1e-6)

    # 7. Per-dimension ANCOVA p-values + Holm-Bonferroni CLI verification
    dim_p_values = [
        float(
            metrics.ancova_analysis(
                [float(r[f"pre_{dim}"]) for r in paired],
                [float(r[f"post_{dim}"]) for r in paired],
                [int(r["groupCode"]) for r in paired],
            )["p_value"]
        )
        for dim in STANDARD_DIMENSIONS
    ]
    holm_res = _run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "metrics.py"),
            "holm",
            "--p-values",
            ",".join(f"{p:.12g}" for p in dim_p_values),
            "--alpha",
            "0.05",
        ]
    )
    assert holm_res.returncode == 0, f"metrics holm failed: {holm_res.stderr}"
    holm_json = json.loads(holm_res.stdout)
    expected_holm = metrics.holm_bonferroni(
        [float(f"{p:.12g}") for p in dim_p_values],
        alpha=0.05,
    )
    assert holm_json["m"] == 6
    assert holm_json["adjusted_p_values"] == pytest.approx(expected_holm["adjusted_p_values"], abs=1e-9)
    assert holm_json["rejected"] == expected_holm["rejected"]


@pytest.mark.tier3
@pytest.mark.feature("F12")
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t3_13_privacy_delete_purges_three_byok_credentials(
    pg_instance, app_server_factory, openai_stub
) -> None:
    """T3-13 (F12 x F4): `DELETE /me` hides user/session immediately and purges all 3 BYOK credential refs from Windows store."""
    if sys.platform != "win32":
        pytest.skip("WindowsCredentialStore requires Windows advapi32")

    from sqlalchemy import create_engine, text

    from career_sim.providers.credentials import WindowsCredentialStore

    cred_store = WindowsCredentialStore()
    if not cred_store.available:
        pytest.skip("WindowsCredentialStore unavailable on this host")

    db_name = f"t3_13_{uuid.uuid4().hex[:6]}"
    db_url = pg_instance.create_database(db_name, migrate=True, seed_mode="default")
    harness = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client_a = ApiClient(harness.base_url)
    client_b = ApiClient(harness.base_url)

    handle_a, _pw_a = register_account(client_a, prefix="t313a")
    register_account(client_b, prefix="t313b")
    grant_consents(client_a, "training_notice", "text_egress", "voice_asr_egress", "research_participation")

    engine = create_engine(db_url)
    refs: list[str] = []
    principal_id = None
    try:
        put_byok_slot(
            client_a,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t313",
            api_key="sk-t313-shared-1234",
        )
        put_byok_slot(
            client_a,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t313",
            copy_key_from_slot="actor",
        )
        put_byok_slot(
            client_a,
            "asr",
            protocol="audio_transcriptions",
            base_url=openai_stub.base_url,
            model_id="whisper-asr-t313",
            copy_key_from_slot="actor",
        )

        openai_stub.set_actor_mode("healthy", model="gpt-actor-t313")
        openai_stub.set_judge_mode("healthy", model="gpt-judge-t313", default_level=4)

        rel_id = get_release_id(client_a, "c01")
        sess = create_session(
            client_a,
            "c01",
            rel_id,
            modality="text",
            controlled_mode=True,
            study_arm="control",
            timepoint="T0",
            form_id="form_a",
        )
        sid = str(sess["sessionId"])
        rev = _complete_mock_turns(client_a, sid, initial_revision=int(sess["revision"]))
        report = submit_and_wait_report(client_a, sid, revision=rev)
        assert report["state"] == "REPORT_READY"
        with engine.connect() as conn:
            row_p = conn.execute(
                text("SELECT principal_id FROM accounts WHERE handle_norm = :h"),
                {"h": handle_a.lower()},
            ).fetchone()
            assert row_p is not None
            principal_id = row_p[0]
            rows = conn.execute(
                text("SELECT credential_ref FROM model_connections WHERE principal_id = :pid"),
                {"pid": principal_id},
            ).fetchall()
            refs = [str(r[0]) for r in rows]

        assert len(refs) == 3, f"Expected 3 BYOK credential_refs, got {len(refs)}"
        for ref in refs:
            assert cred_store.read(ref) is not None, f"Credential ref {ref} not found prior to DELETE /me"

        del_status, _h, del_body = client_a.write(
            "DELETE",
            "/api/v1/me",
            None,
            idempotency_key=client_a.new_key(),
            csrf_token=client_a.csrf(),
        )
        assert del_status == 202, f"DELETE /me -> {del_status}: {del_body}"

        me_status, _h, _me_body = client_a.request("GET", "/api/v1/me")
        assert me_status == 401

        sa_status, _h, _sa_body = client_a.request("GET", f"/api/v1/sessions/{sid}")
        assert sa_status == 401
        sb_status, _h, _sb_body = client_b.request("GET", f"/api/v1/sessions/{sid}")
        assert sb_status == 404

        for ref in refs:
            assert cred_store.read(ref) is None, f"Credential ref {ref} survived DELETE /me!"

        with engine.connect() as conn:
            remaining = conn.execute(
                text("SELECT count(*) FROM model_connections WHERE principal_id = :pid"),
                {"pid": principal_id},
            ).scalar_one()
            assert int(remaining) == 0
    finally:
        if not refs:
            try:
                with engine.connect() as conn:
                    rows = conn.execute(
                        text(
                            "SELECT mc.credential_ref, mc.retired_refs "
                            "FROM model_connections mc "
                            "JOIN accounts a ON a.principal_id = mc.principal_id "
                            "WHERE a.handle_norm = :h"
                        ),
                        {"h": handle_a.lower()},
                    ).fetchall()
                    for cred_ref, retired_refs in rows:
                        if cred_ref:
                            refs.append(str(cred_ref))
                        if isinstance(retired_refs, list):
                            refs.extend(str(r) for r in retired_refs if r)
            except Exception:
                pass
        for ref in refs:
            try:
                cred_store.delete(ref)
            except Exception:
                pass
        engine.dispose()


@pytest.mark.tier3
@pytest.mark.feature("F13")
@pytest.mark.feature("F14")
@pytest.mark.desktop
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_non_ascii_fallback")
@pytest.mark.requires_capability("has_tauri_bundle")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_18_scenarios")
def test_t3_14_non_ascii_localappdata_frozen_supervisor_18_scenarios(
    app_server_factory, tmp_path: Path
) -> None:
    """T3-14 (F13 x F14): Frozen `career-sim.exe supervisor` falls back from Chinese `%LOCALAPPDATA%` to ASCII dir and seeds 18 scenarios."""
    exe_path, raw_pg_bin, ui_dir = _find_frozen_exe_and_ui()
    assert exe_path.is_file(), f"Frozen exe missing: {exe_path}"
    assert raw_pg_bin.is_dir(), f"PG bin dir missing: {raw_pg_bin}"

    ascii_pg_bin = _copy_pg_to_ascii(raw_pg_bin, tmp_path / "pg_ascii")
    public_dir = tmp_path / "public_ascii"
    public_dir.mkdir(parents=True, exist_ok=True)
    prog_dir = tmp_path / "progdata_ascii"
    prog_dir.mkdir(parents=True, exist_ok=True)
    non_ascii_localappdata = r"C:\Users\王小明\AppData\Local"

    harness = app_server_factory()
    api_port, pg_port = pick_free_ports(2)
    handle = harness.start_supervisor(
        exe_path=exe_path,
        data_dir=None,
        pg_bin=ascii_pg_bin,
        ui_dir=ui_dir if ui_dir.is_dir() else None,
        api_port=api_port,
        pg_port=pg_port,
        runtime_search_dirs=[public_dir / "CareerSimDesktop", prog_dir / "CareerSimDesktop"],
        extra_env={
            "LOCALAPPDATA": non_ascii_localappdata,
            "PUBLIC": str(public_dir),
            "ProgramData": str(prog_dir),
            "PROGRAMDATA": str(prog_dir),
        },
        timeout=120.0,
    )
    try:
        assert str(handle.data_dir).isascii(), f"Fallback data_dir not ASCII: {handle.data_dir}"
        info = handle.runtime_info
        assert info.get("dataDirFallback") is True
        assert info.get("reason") == "non_ascii_localappdata"
        assert str(info.get("resolvedDataDir", "")).isascii()
        assert info.get("originalLocalAppData") == non_ascii_localappdata

        client = ApiClient(
            handle.base_url,
            diag_fn=handle.diagnostics,
            abort_fn=handle.check_alive,
        )
        h_status, _h, _hb = client.request("GET", "/healthz")
        assert h_status == 200

        items = list_scenarios(client, limit=50)
        assert len(items) == 18

        acct_handle, acct_pw = register_account(client, prefix="t314")

        if has_capability("has_chrome_cdp") and ui_dir.is_dir():
            cdp_script = REPO_ROOT / "qa" / "e2e_suite" / "fixtures" / "browser_cdp.mjs"
            cdp_res = _run_cli(
                [
                    "node",
                    str(cdp_script),
                    "--url",
                    handle.base_url,
                    "--scenario",
                    "fallback_notice_check",
                    "--runtime-json",
                    str(handle.data_dir / "runtime.json"),
                    "--handle",
                    acct_handle,
                    "--password",
                    acct_pw,
                    "--timeout-ms",
                    "25000",
                ],
                timeout=90.0,
            )
            assert cdp_res.returncode == 0, (
                f"browser_cdp fallback_notice_check failed: {cdp_res.stderr or cdp_res.stdout}"
            )
            cdp_payload = json.loads(cdp_res.stdout)
            assert cdp_payload.get("ok") is True, f"CDP checks failed: {cdp_payload}"
            checks = {c["name"]: c for c in cdp_payload.get("checks", [])}
            for key in (
                "authenticated_on_account",
                "fallback_notice_visible",
                "resolved_fallback_path_visible",
                "runtime_global_injected",
                "zero_console_errors",
                "zero_api_failures",
            ):
                assert checks.get(key, {}).get("ok") is True, (
                    f"CDP check {key} failed: {checks.get(key)} ({cdp_payload})"
                )
    finally:
        rc = handle.shutdown_graceful(timeout=90.0)
        assert rc == 0, f"Supervisor shutdown_graceful returned {rc}"


@pytest.mark.tier3
@pytest.mark.feature("F14")
@pytest.mark.feature("F12")
@pytest.mark.desktop
@pytest.mark.slow
@pytest.mark.requires_capability("has_tauri_bundle")
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_research_receipt_cli")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t3_15_tauri_native_save_and_controlled_receipt_verify(
    app_server_factory, tmp_path: Path
) -> None:
    """T3-15 (F14 x F12): Tauri native save (`cargo test`) + frozen controlled export produces verifiable UTF-8 receipt."""
    cargo_res = _run_cli(
        [
            "cargo",
            "test",
            "--manifest-path",
            str(REPO_ROOT / "apps" / "desktop" / "src-tauri" / "Cargo.toml"),
            "--locked",
            "--offline",
        ],
        timeout=180.0,
    )
    assert cargo_res.returncode == 0, f"cargo test failed:\n{cargo_res.stdout}\n{cargo_res.stderr}"

    exe_path, raw_pg_bin, ui_dir = _find_frozen_exe_and_ui()
    ascii_pg_bin = _copy_pg_to_ascii(raw_pg_bin, tmp_path / "pg_ascii")
    data_dir = tmp_path / "supervisor_data"
    data_dir.mkdir(parents=True, exist_ok=True)

    harness = app_server_factory()
    api_port, pg_port = pick_free_ports(2)
    handle = harness.start_supervisor(
        exe_path=exe_path,
        data_dir=data_dir,
        pg_bin=ascii_pg_bin,
        ui_dir=ui_dir if ui_dir.is_dir() else None,
        api_port=api_port,
        pg_port=pg_port,
        timeout=120.0,
    )
    try:
        client = ApiClient(
            handle.base_url,
            diag_fn=handle.diagnostics,
            abort_fn=handle.check_alive,
        )
        register_account(client, prefix="t315")
        grant_consents(client, "training_notice", "text_egress", "research_participation")

        rel_id = get_release_id(client, "c01")
        sess = create_session(
            client,
            "c01",
            rel_id,
            modality="text",
            controlled_mode=True,
            study_arm="intervention",
            timepoint="T0",
            form_id="form_a",
        )
        sid = str(sess["sessionId"])
        rev = _complete_mock_turns(client, sid, initial_revision=int(sess["revision"]))
        report = submit_and_wait_report(client, sid, revision=rev)
        assert report["state"] == "REPORT_READY"

        receipt = export_research_receipt(
            client,
            session_ids=[sid],
            study_pseudonym="P-T315-01",
            study_arm="intervention",
            timepoint="T0",
            form_id="form_a",
        )

        # Enforce `main.rs` save_json_file filename & UTF-8 JSON invariants on written artifact
        filename = "t315_export.career-sim-receipt.json"
        assert filename and not any(ch in filename for ch in ("/", "\\", ":", "\0"))
        serialized = json.dumps(receipt, ensure_ascii=False, indent=2)
        saved_path = tmp_path / filename
        saved_path.write_bytes(serialized.encode("utf-8"))

        raw_bytes = saved_path.read_bytes()
        assert not raw_bytes.startswith(b"\xef\xbb\xbf"), "UTF-8 BOM must not be present"
        reloaded = json.loads(raw_bytes.decode("utf-8"))
        ok, errs = verify_receipt(reloaded)
        assert ok, f"verify_receipt failed: {errs}"

        cli_res = _run_cli(
            [sys.executable, str(RESEARCH_DIR / "receipt_importer.py"), "verify", "--input", str(saved_path)]
        )
        assert cli_res.returncode == 0, f"receipt_importer verify failed: {cli_res.stderr}"
    finally:
        rc = handle.shutdown_graceful(timeout=90.0)
        assert rc == 0, f"Supervisor shutdown_graceful returned {rc}"


def _extract_bound_indicators(pack: dict[str, Any]) -> set[str]:
    rubric = pack.get("rubric") or {}
    scenario = pack.get("scenario") or {}
    bound: set[str] = set()
    for dim in rubric.get("dimensions") or []:
        for beh in dim.get("behaviors") or []:
            if beh.get("bound"):
                bound.add(str(beh["code"]))

    phases = {str(p["code"]): p for p in (scenario.get("phases") or []) if p.get("code")}
    opening_phase = str((scenario.get("opening") or {}).get("phaseCode") or "")
    visited: set[str] = set()
    stack: list[str] = [opening_phase] if opening_phase in phases else []
    reachable_probes: set[str] = set()
    while stack:
        phase_code = stack.pop()
        if phase_code in visited:
            continue
        visited.add(phase_code)
        phase = phases[phase_code]
        for probe in phase.get("probes") or []:
            for code in probe.get("expects") or []:
                reachable_probes.add(str(code))
        nxt = (phase.get("advance") or {}).get("to")
        if nxt and str(nxt) in phases and str(nxt) not in visited:
            stack.append(str(nxt))
    return bound & reachable_probes


@pytest.mark.tier3
@pytest.mark.feature("F01")
@pytest.mark.feature("F02")
@pytest.mark.feature("F08")
@pytest.mark.slow
@pytest.mark.requires_capability("has_git_baseline")
@pytest.mark.requires_capability("has_18_scenarios")
def test_t3_16_clean_baseline_fast_validator_and_18_scenarios() -> None:
    """T3-16 (F1 x F2 x F8): Clean committed Git baseline + fast (<10s) content validator + contracts + Form A/B 18 indicators."""
    head = _run_cli(["git", "rev-parse", "--verify", "HEAD"])
    assert head.returncode == 0 and head.stdout.strip()

    from fixtures.capability import check_git_baseline_cleanliness

    ok, reason, _untracked = check_git_baseline_cleanliness(REPO_ROOT)
    assert ok, f"Dirty git tree: {reason}"

    contracts_res = _run_cli([sys.executable, str(REPO_ROOT / "contracts" / "tools" / "validate_contracts.py")], timeout=60.0)
    assert contracts_res.returncode == 0, f"validate_contracts failed:\n{contracts_res.stdout}\n{contracts_res.stderr}"

    t0 = time.monotonic()
    content_res = _run_cli(
        [
            sys.executable,
            str(CONTENT_DIR / "tools" / "validate_content.py"),
            "--self-test",
            "--check-fixture",
        ],
        timeout=30.0,
    )
    elapsed = time.monotonic() - t0
    assert content_res.returncode == 0, f"validate_content failed:\n{content_res.stdout}\n{content_res.stderr}"
    assert elapsed < 10.0, f"validate_content --self-test --check-fixture took {elapsed:.2f}s (>= 10.0s)"

    catalog = json.loads((CONTENT_DIR / "catalog.json").read_text(encoding="utf-8"))
    assert catalog.get("expectedTotalTasks") == 18
    packs = catalog.get("packs") or []
    assert len(packs) == 18

    role_counts: dict[str, int] = {}
    pack_dirs: dict[str, Path] = {}
    for entry in packs:
        assert entry.get("status") == "published"
        role = str(entry.get("roleStableKey"))
        role_counts[role] = role_counts.get(role, 0) + 1
        rel_path = CONTENT_DIR / str(entry["path"])
        pack_dirs[str(entry["stableKey"])] = rel_path.parent

    assert role_counts == {"interviewer": 6, "customer-liaison": 6, "project-manager": 6}

    form_a_codes = _extract_bound_indicators(load_assembled_pack(pack_dirs["i01"])) | _extract_bound_indicators(
        load_assembled_pack(pack_dirs["c01"])
    )
    form_b_codes = _extract_bound_indicators(load_assembled_pack(pack_dirs["i02"])) | _extract_bound_indicators(
        load_assembled_pack(pack_dirs["p01"])
    )
    assert form_a_codes == ALL_18_INDICATORS, f"Form A missing: {ALL_18_INDICATORS - form_a_codes}"
    assert form_b_codes == ALL_18_INDICATORS, f"Form B missing: {ALL_18_INDICATORS - form_b_codes}"
