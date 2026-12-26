"""Tier 4 real-world study, multi-slot BYOK/ASR, targeted growth, and blind reconciliation journeys (T4-01..T4-04)."""

from __future__ import annotations

import csv
import json
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from fixtures.app_harness import ApiClient
from fixtures.audio_fixtures import make_speech_wav
from fixtures.capability import has_capability
from fixtures.receipt_tamper import (
    tamper_digest,
    tamper_payload_byte,
    verify_receipt,
)
from tier4_real_world import (
    ALL_18_INDICATORS,
    C01_EIGHT_TURN_ANSWERS,
    RESEARCH_DIR,
    STANDARD_DIMENSIONS,
    cleanup_byok_slots,
    cleanup_new_cmdkey_targets,
    complete_scenario_turns,
    confirm_turn,
    create_session,
    ensure_research_on_sys_path,
    export_research_receipt,
    get_release_id,
    get_session,
    grant_consents,
    list_scenarios,
    probe_byok_slot,
    put_byok_slot,
    register_account,
    run_cli,
    run_voice_turn_to_review,
    snapshot_byok_cmdkey_targets,
    start_stubbed_stack,
    start_stubbed_stack_with_db,
    submit_and_wait_report,
    write_synthetic_rater_csvs,
)


def _export_form_receipts(
    client: Any,
    *,
    session_ids: list[str],
    study_pseudonym: str,
    study_arm: str,
    timepoint: str,
    form_id: str,
    out_dir: Path,
    forbidden_values: tuple[str, ...],
) -> list[Path]:
    """Export one batch receipt (or per-session receipts if single-session route only) and verify."""
    out_dir.mkdir(parents=True, exist_ok=True)
    receipt = export_research_receipt(
        client,
        session_ids=session_ids,
        study_pseudonym=study_pseudonym,
        study_arm=study_arm,
        timepoint=timepoint,
        form_id=form_id,
    )
    exported_sessions = (receipt.get("payload") or {}).get("sessions") or []
    written: list[Path] = []
    if len(exported_sessions) == len(session_ids):
        ok, errs = verify_receipt(receipt, forbidden_values=forbidden_values)
        assert ok, f"verify_receipt failed for {study_pseudonym}/{timepoint}: {errs}"
        p = out_dir / f"{study_pseudonym}_{timepoint}_{form_id}.career-sim-receipt.json"
        p.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(p)
        return written

    for idx, sid in enumerate(session_ids):
        single = export_research_receipt(
            client,
            session_ids=[sid],
            study_pseudonym=study_pseudonym,
            study_arm=study_arm,
            timepoint=timepoint,
            form_id=form_id,
        )
        ok, errs = verify_receipt(single, forbidden_values=forbidden_values)
        assert ok, f"verify_receipt failed for {study_pseudonym}/{timepoint}/{sid}: {errs}"
        p = out_dir / f"{study_pseudonym}_{timepoint}_{form_id}_{idx}.career-sim-receipt.json"
        p.write_text(json.dumps(single, ensure_ascii=False, indent=2), encoding="utf-8")
        written.append(p)
    return written


def _run_controlled_form_pair(
    client: Any,
    *,
    scenario_keys: tuple[str, str],
    study_arm: str,
    timepoint: str,
    form_id: str,
) -> list[str]:
    """Complete a controlled Form A/B pair and assert hint suppression + full 18-indicator coverage."""
    session_ids: list[str] = []
    observed_codes: set[str] = set()
    for stable_key in scenario_keys:
        rel_id = get_release_id(client, stable_key)
        sess = create_session(
            client,
            stable_key,
            rel_id,
            modality="text",
            controlled_mode=True,
            study_arm=study_arm,
            timepoint=timepoint,
            form_id=form_id,
        )
        assert sess.get("controlledMode") is True, f"Expected controlledMode=True: {sess}"
        opening = sess.get("opening") or {}
        assert not opening.get("studentHint"), f"Controlled mode leaked studentHint: {opening}"
        assert "hiddenReferences" not in json.dumps(sess, ensure_ascii=False)

        sid = str(sess["sessionId"])
        session_ids.append(sid)
        rev = complete_scenario_turns(
            client,
            sid,
            initial_revision=int(sess["revision"]),
            answer_prefix=f"T401_{timepoint}_{stable_key}",
        )
        report = submit_and_wait_report(client, sid, revision=rev)
        assert report["state"] == "REPORT_READY"
        assert report["quality"] == "complete", f"{stable_key} expected complete quality: {report}"
        assert report["overallScore"] is not None
        for crit in report.get("criteria") or []:
            if crit.get("status") == "observed":
                observed_codes.add(str(crit["code"]))

    assert observed_codes == ALL_18_INDICATORS, (
        f"{form_id} ({scenario_keys}) missing indicators: {ALL_18_INDICATORS - observed_codes}"
    )
    return session_ids


@pytest.mark.tier4
@pytest.mark.feature("F08")
@pytest.mark.feature("F10")
@pytest.mark.feature("F11")
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_22_scenarios")
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_research_receipt_cli")
@pytest.mark.requires_capability("has_full_metrics_ci_holm")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
def test_t4_01_form_ab_pre_post_controlled_and_research_pipeline(
    pg_instance, app_server_factory, openai_stub, tmp_path: Path
) -> None:
    """T4-01: Form A/B pre-post controlled testing across 6 participants -> offline receipt/blind/stats pipeline."""
    ensure_research_on_sys_path()
    import metrics  # type: ignore[import-not-found]

    _harness, base_client = start_stubbed_stack(
        pg_instance,
        app_server_factory,
        openai_stub,
        db_name="t4_01",
        seed_mode="all",
        provider_mode="http",
        set_stub_base_url=True,
    )
    openai_stub.set_actor_mode("healthy")

    # 6 participants (3 control, 3 intervention) with non-constant pre/item profiles for alpha & ANCOVA
    study_plan: list[dict[str, Any]] = [
        {
            "pseudo": "P-T401-C01",
            "arm": "control",
            "t0_default": 2,
            "t0_overrides": {"D1.2": 3, "D3.1": 3, "D5.2": 3},
            "t4_default": 2,
            "t4_overrides": {"D2.1": 3, "D4.2": 3, "D6.1": 3},
        },
        {
            "pseudo": "P-T401-C02",
            "arm": "control",
            "t0_default": 3,
            "t0_overrides": {"D2.2": 2, "D4.1": 2, "D6.3": 2},
            "t4_default": 3,
            "t4_overrides": {"D1.1": 2, "D3.2": 2, "D5.1": 2},
        },
        {
            "pseudo": "P-T401-C03",
            "arm": "control",
            "t0_default": 2,
            "t0_overrides": {"D1.1": 3, "D2.3": 3, "D4.2": 3, "D6.1": 3},
            "t4_default": 3,
            "t4_overrides": {"D1.3": 2, "D3.3": 2, "D5.3": 2},
        },
        {
            "pseudo": "P-T401-I01",
            "arm": "intervention",
            "t0_default": 2,
            "t0_overrides": {"D1.2": 3, "D3.1": 3, "D5.2": 3},
            "t4_default": 4,
            "t4_overrides": {"D1.1": 5, "D3.2": 5, "D5.1": 5},
        },
        {
            "pseudo": "P-T401-I02",
            "arm": "intervention",
            "t0_default": 3,
            "t0_overrides": {"D2.2": 2, "D4.1": 2, "D6.3": 2},
            "t4_default": 5,
            "t4_overrides": {"D2.1": 4, "D4.2": 4, "D6.1": 4},
        },
        {
            "pseudo": "P-T401-I03",
            "arm": "intervention",
            "t0_default": 2,
            "t0_overrides": {"D1.1": 3, "D2.3": 3, "D4.2": 3, "D6.1": 3},
            "t4_default": 4,
            "t4_overrides": {"D2.2": 5, "D4.1": 5, "D6.3": 5},
        },
    ]

    receipts_dir = tmp_path / "receipts"
    receipts_dir.mkdir(parents=True, exist_ok=True)
    forbidden_tokens: list[str] = []

    for spec in study_plan:
        client = type(base_client)(base_client.base_url)
        handle, password = register_account(client, prefix=f"t401_{spec['arm'][:4]}")
        grant_consents(client, "training_notice", "text_egress", "research_participation")
        spec["client"] = client
        spec["handle"] = handle
        spec["password"] = password
        forbidden_tokens.extend([handle, password, spec["pseudo"]])

        # T0 Controlled Form A (I01 + C01-v4)
        openai_stub.set_judge_mode(
            "healthy",
            default_level=spec["t0_default"],
            level_overrides=spec["t0_overrides"],
        )
        t0_sids = _run_controlled_form_pair(
            client,
            scenario_keys=("i01", "c01"),
            study_arm=spec["arm"],
            timepoint="T0",
            form_id="form_a",
        )
        _export_form_receipts(
            client,
            session_ids=t0_sids,
            study_pseudonym=spec["pseudo"],
            study_arm=spec["arm"],
            timepoint="T0",
            form_id="form_a",
            out_dir=receipts_dir,
            forbidden_values=(handle, password),
        )

    # Intervention-only daily practice (I03, C02, P02)
    openai_stub.set_judge_mode("healthy", default_level=4)
    for spec in study_plan:
        if spec["arm"] != "intervention":
            continue
        client = spec["client"]
        for practice_key in ("i03", "c02", "p02"):
            rel_id = get_release_id(client, practice_key)
            sess = create_session(client, practice_key, rel_id, modality="text", controlled_mode=False)
            rev = complete_scenario_turns(
                client,
                str(sess["sessionId"]),
                initial_revision=int(sess["revision"]),
                max_turns=2,
                answer_prefix=f"Daily_{practice_key}",
            )
            rep = submit_and_wait_report(client, str(sess["sessionId"]), revision=rev)
            assert rep["state"] == "REPORT_READY"

    # T4 Controlled Form B (I02 + P01)
    for spec in study_plan:
        client = spec["client"]
        openai_stub.set_judge_mode(
            "healthy",
            default_level=spec["t4_default"],
            level_overrides=spec["t4_overrides"],
        )
        t4_sids = _run_controlled_form_pair(
            client,
            scenario_keys=("i02", "p01"),
            study_arm=spec["arm"],
            timepoint="T4",
            form_id="form_b",
        )
        _export_form_receipts(
            client,
            session_ids=t4_sids,
            study_pseudonym=spec["pseudo"],
            study_arm=spec["arm"],
            timepoint="T4",
            form_id="form_b",
            out_dir=receipts_dir,
            forbidden_values=(spec["handle"], spec["password"]),
        )

    # Offline research/ verification, import, double-blind packet, rating collection, and full summary
    ver_res = run_cli([sys.executable, str(RESEARCH_DIR / "receipt_importer.py"), "verify", "--input", str(receipts_dir)])
    assert ver_res.returncode == 0, f"receipt_importer verify failed: {ver_res.stderr}"

    imported_dir = tmp_path / "imported"
    imp_res = run_cli(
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
    assert "paired=6" in imp_res.stdout
    assert (imported_dir / "sessions.csv").is_file()
    assert (imported_dir / "criteria.csv").is_file()
    assert (imported_dir / "paired_study.csv").is_file()

    blind_dir = tmp_path / "blind"
    key_map_path = tmp_path / "blind_key_map.json"
    gen_res = run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "blind_packet.py"),
            "generate",
            "--input",
            str(receipts_dir),
            "--out-dir",
            str(blind_dir),
            "--rating-page",
            "--key-map",
            str(key_map_path),
            "--seed",
            "42",
        ]
    )
    assert gen_res.returncode == 0, f"blind_packet generate failed: {gen_res.stderr}"

    rating_html = (blind_dir / "blind_rating.html").read_text(encoding="utf-8")
    data = json.loads(rating_html.split('<script type="application/json" id="dataset">')[1].split("</script>")[0])
    assert set(data["rubrics"]) == {"C01-v4", "I01", "I02", "P01"}
    assert data["demo"] is False
    packet_json_txt = (blind_dir / "blind_packet.json").read_text(encoding="utf-8")
    assert data["items"] == json.loads(packet_json_txt)["items"]
    packet_md_txt = (blind_dir / "blind_packet.md").read_text(encoding="utf-8")
    template_csv = blind_dir / "rater_sheet_template.csv"
    template_txt = template_csv.read_text(encoding="utf-8")
    for secret in (
        *forbidden_tokens,
        "intervention",
        "control",
        "T0",
        "T4",
        "form_a",
        "form_b",
        "aiOverallScore",
        "overallScore",
        "studyArm",
        "studyPseudonym",
    ):
        assert secret not in packet_json_txt, f"blind_packet.json leaked {secret!r}"
        assert secret not in packet_md_txt, f"blind_packet.md leaked {secret!r}"
        assert secret not in template_txt, f"rater_sheet_template.csv leaked {secret!r}"
        assert secret not in json.dumps(data, ensure_ascii=False), "Blind rating page contains private metadata"

    rater1_csv, rater2_csv = write_synthetic_rater_csvs(template_csv, key_map_path, tmp_path / "raters")
    reconciled_path = tmp_path / "reconciled.json"
    col_res = run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "blind_packet.py"),
            "collect",
            "--key-map",
            str(key_map_path),
            "--raters",
            str(rater1_csv),
            str(rater2_csv),
            "--out",
            str(reconciled_path),
        ]
    )
    assert col_res.returncode == 0, f"blind_packet collect failed: {col_res.stderr}"

    summary_path = tmp_path / "study_summary.json"
    sum_res = run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "study_summary.py"),
            "--receipts",
            str(receipts_dir),
            "--key-map",
            str(key_map_path),
            "--raters",
            str(rater1_csv),
            str(rater2_csv),
            "--out",
            str(summary_path),
        ]
    )
    assert sum_res.returncode == 0, f"study_summary failed: {sum_res.stderr}"
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    assert summary["admission"]["mode"] == "formal"
    assert summary["admission"]["includedSessions"] == 24
    assert summary["admission"]["exclusions"] == []
    assert summary["primaryOutcomeSource"] == "human_blind_mean"
    assert summary["counts"]["pairedParticipants"] == 6
    assert summary["counts"]["receiptPairs"] == summary["counts"]["humanPairs"] == 6
    coverage = summary["coverage"]["admitted"]
    assert coverage == summary["coverage"]["imported"]
    assert coverage["ai"]["boundCriteria"] == (11 + 12 + 12 + 12) * 6
    assert coverage["human"]["criterionRatings"] == 2 * coverage["ai"]["boundCriteria"]
    assert coverage["human"]["pairsMissingOverall"] == 0
    assert coverage["ai"]["requiredCoverageRatio"] == 1
    assert sum(item["repeatedItemCells"] for item in summary["perDimensionCronbachAlpha"].values()) == 66

    for dim in STANDARD_DIMENSIONS:
        alpha_entry = summary["perDimensionCronbachAlpha"][dim]
        assert alpha_entry["status"] == "ok", f"{dim} Cronbach alpha undefined: {alpha_entry}"
        assert alpha_entry["ci_low"] <= alpha_entry["alpha"] <= alpha_entry["ci_high"]
        assert alpha_entry["participants"] == 6 and alpha_entry["n"] == 12
        assert alpha_entry["intervalMethod"] == "participant_bootstrap"

    inter = summary["interRaterIcc"]["overall"]
    ai_hum = summary["aiVsHumanIcc"]["overall"]
    for agreement in (inter, ai_hum):
        assert agreement["n"] == 24 and agreement["participants"] == 6
        assert agreement["intervalMethod"] == "participant_bootstrap"
    assert inter["status"] == "ok" and inter["ci_low"] <= inter["icc_a1"] <= inter["ci_high"]
    assert ai_hum["status"] == "ok" and ai_hum["ci_low"] <= ai_hum["icc_a1"] <= ai_hum["ci_high"]

    anc = summary["ancovaPrimary"]
    assert anc["status"] == "ok"
    assert anc["d"] > 0.0
    assert anc["ci_low_d"] < anc["d"] < anc["ci_high_d"]
    assert 0.0 <= anc["p_value"] <= 1.0

    holm = summary["holmCorrection"]
    assert holm["m"] == 6
    raw_dim_ps = [float(summary["ancovaDimensions"][d]["p_value"]) for d in holm["dimensions"]]
    expected_holm = metrics.holm_bonferroni(raw_dim_ps, alpha=0.05)
    assert holm["adjusted_p_values"] == pytest.approx(expected_holm["adjusted_p_values"], abs=1e-9)
    assert holm["rejected"] == expected_holm["rejected"]

    # Same authorized receipts, one synthetic rater unable to observe a required P01 item.
    # Only the affected participant loses the primary pair. Other sessions remain in agreement counts.
    with rater2_csv.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    partial_path = tmp_path / "one-unobserved.csv"
    mapping = json.loads(key_map_path.read_text(encoding="utf-8"))["mapping"]
    row = next(r for r in rows if r["taskCode"] == "P01")
    meta = mapping[row["blindId"]]
    assert meta["aiCriteria"]["D1.1"]["required"] is True
    row["D1.1"] = "not_observed"
    with partial_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(row))
        writer.writeheader()
        writer.writerows(rows)
    check_path = tmp_path / "partial-summary.json"
    check = run_cli([
        sys.executable, str(RESEARCH_DIR / "study_summary.py"), "--receipts", str(receipts_dir),
        "--key-map", str(key_map_path), "--raters", str(rater1_csv), str(partial_path),
        "--out", str(check_path),
    ])
    assert check.returncode == 0, check.stderr
    partial = json.loads(check_path.read_text(encoding="utf-8"))
    assert partial["counts"]["receiptPairs"] == 6
    assert partial["counts"]["humanPairs"] == partial["ancovaPrimary"]["n"] == 5
    assert partial["aiVsHumanIcc"]["overall"]["n"] == 23
    assert partial["aiVsHumanIcc"]["dimensions"]["D2"]["n"] == 24
    human = partial["coverage"]["admitted"]["human"]
    assert human["notObserved"] == human["pairsMissingOverall"] == 1
    assert human["missingOverallByTimepoint"] == {"T0": 0, "T4": 1}
    assert meta["studyPseudonym"] not in check.stdout + check_path.read_text(encoding="utf-8")


@pytest.mark.tier4
@pytest.mark.feature("F04")
@pytest.mark.feature("F05")
@pytest.mark.feature("F06")
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_voice_asr")
def test_t4_02_multislot_byok_voice_asr_fallback_tiebreaker_and_acoustic_separation(
    pg_instance, app_server_factory, openai_stub, tmp_path: Path
) -> None:
    """T4-02: 3-slot BYOK (copyKeyFromSlot), voice/ASR + timeout recovery, actor fallback, tie-breaker judge, acoustic separation."""
    from sqlalchemy import create_engine, text

    staging_dir = tmp_path / "audio_staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    before_targets = snapshot_byok_cmdkey_targets()

    _harness, client, db_url = start_stubbed_stack_with_db(
        pg_instance,
        app_server_factory,
        openai_stub,
        db_name="t4_02",
        seed_mode="default",
        provider_mode="byok",
        set_stub_base_url=True,
        extra_env={
            "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir),
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "4",
            "PLATFORM_JOB_BACKOFF_BASE_SECONDS": "0.2",
        },
    )
    register_account(client, prefix="t402")
    grant_consents(client, "training_notice", "text_egress", "voice_asr_egress")

    try:
        shared_key = "sk-t402-shared-key-98765"
        actor_slot = put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="actor-t402",
            api_key=shared_key,
        )
        judge_slot = put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="judge-t402",
            copy_key_from_slot="actor",
        )
        asr_slot = put_byok_slot(
            client,
            "asr",
            protocol="audio_transcriptions",
            base_url=openai_stub.base_url,
            model_id="asr-t402",
            copy_key_from_slot="actor",
        )
        probe_byok_slot(client, "actor", revision=int(actor_slot["revision"]))
        probe_byok_slot(client, "judge", revision=int(judge_slot["revision"]))
        probe_byok_slot(client, "asr", revision=int(asr_slot["revision"]))

        release_id = get_release_id(client, "c01")
        confirmed_answers = [
            f"{C01_EIGHT_TURN_ANSWERS[0]} 嗯，那个补充说明一下。",
            *C01_EIGHT_TURN_ANSWERS[1:],
        ]

        # Voice session across all 8 C01-v4 turns
        sess_v = create_session(client, "c01", release_id, modality="voice")
        sid_v = str(sess_v["sessionId"])
        rev_v = int(sess_v["revision"])

        # Turn 1: WAV with pauses + corrected_asr with filler words
        openai_stub.set_actor_mode("healthy", model="actor-t402")
        openai_stub.set_asr_mode("healthy", model="asr-t402", text="王经理您好，核心流程预计延期两天。")
        wav_1 = make_speech_wav(speech_sec=8.0, pause_count=2, pause_sec=0.8)
        t1, rev_v = run_voice_turn_to_review(client, sid_v, rev_v, wav_1, filename="turn1.wav")
        t1_done, rev_v = confirm_turn(
            client,
            sid_v,
            str(t1["turnId"]),
            text=confirmed_answers[0],
            source="corrected_asr",
            revision=int(t1["revision"]),
        )
        assert t1_done["state"] == "COMPLETE"
        t1_student = next(
            (u for u in (t1_done.get("utterances") or []) if u.get("role") == "student"),
            None,
        )
        assert t1_student is not None and t1_student.get("confirmed") is True
        assert t1_student.get("source") == "corrected_asr"
        t1_summary = next(
            (t for t in (get_session(client, sid_v).get("recentTurns") or []) if t.get("turnId") == t1_done["turnId"]),
            None,
        )
        assert t1_summary is not None and (t1_summary.get("studentAnswer") or {}).get("source") == "corrected_asr"

        # Turn 2: ASR timeout -> FAILED (ASR_TIMEOUT or PROVIDER_TIMEOUT) -> wait terminal job -> typed_recovery
        openai_stub.set_asr_mode("healthy", model="asr-t402", queue=[{"mode": "timeout", "delay_sec": 0.05}] * 5)
        wav_2 = make_speech_wav(speech_sec=4.0, pause_count=1, pause_sec=0.5)
        t2_fail, rev_v = run_voice_turn_to_review(
            client, sid_v, rev_v, wav_2, filename="turn2.wav", expect_state="FAILED"
        )
        assert (t2_fail.get("failure") or {}).get("code") in ("ASR_TIMEOUT", "PROVIDER_TIMEOUT")

        # Ensure training.asr_transcribe reaches terminal state before typed_recovery so a pending retry cannot overwrite COMPLETE
        engine = create_engine(db_url)
        try:
            def _asr_job_terminal() -> bool:
                with engine.connect() as conn:
                    active_count = conn.execute(
                        text(
                            "SELECT count(*) FROM jobs "
                            "WHERE job_type = 'training.asr_transcribe' "
                            "AND logical_key = :lk "
                            "AND state IN ('pending', 'leased')"
                        ),
                        {"lk": f"turn:{t2_fail['turnId']}"},
                    ).scalar_one()
                    return int(active_count) == 0

            ApiClient.poll_until(_asr_job_terminal, timeout=15.0, interval=0.1)
        finally:
            engine.dispose()

        t2_done, rev_v = confirm_turn(
            client,
            sid_v,
            str(t2_fail["turnId"]),
            text=confirmed_answers[1],
            source="typed_recovery",
            revision=int(t2_fail["revision"]),
        )
        assert t2_done["state"] == "COMPLETE"
        t2_student = next(
            (u for u in (t2_done.get("utterances") or []) if u.get("role") == "student"),
            None,
        )
        assert t2_student is not None and t2_student.get("confirmed") is True
        assert t2_student.get("source") == "typed_recovery"
        t2_summary = next(
            (t for t in (get_session(client, sid_v).get("recentTurns") or []) if t.get("turnId") == t2_done["turnId"]),
            None,
        )
        assert t2_summary is not None and (t2_summary.get("studentAnswer") or {}).get("source") == "typed_recovery"

        # Turn 3: Reset ASR healthy; inject actor invalid_json -> script_fallback
        openai_stub.set_asr_mode("healthy", model="asr-t402", text=confirmed_answers[2])
        openai_stub.set_actor_mode("healthy", model="actor-t402", queue=["invalid_json"] * 3)
        wav_3 = make_speech_wav(speech_sec=4.0, pause_count=1, pause_sec=0.5)
        t3, rev_v = run_voice_turn_to_review(client, sid_v, rev_v, wav_3, filename="turn3.wav")
        t3_done, rev_v = confirm_turn(
            client,
            sid_v,
            str(t3["turnId"]),
            text=confirmed_answers[2],
            source="corrected_asr",
            revision=int(t3["revision"]),
        )
        assert t3_done["state"] == "COMPLETE"
        assert t3_done["roleMode"] == "script_fallback"

        # Turns 4..8: Reset actor healthy and complete remaining 5 voice turns
        openai_stub.set_actor_mode("healthy", model="actor-t402")
        for idx in range(4, 9):
            openai_stub.set_asr_mode("healthy", model="asr-t402", text=confirmed_answers[idx - 1])
            wav_n = make_speech_wav(speech_sec=4.0, pause_count=1, pause_sec=0.4)
            tn, rev_v = run_voice_turn_to_review(client, sid_v, rev_v, wav_n, filename=f"turn{idx}.wav")
            tn_done, rev_v = confirm_turn(
                client,
                sid_v,
                str(tn["turnId"]),
                text=confirmed_answers[idx - 1],
                source="corrected_asr",
                revision=int(tn["revision"]),
            )
            assert tn_done["state"] == "COMPLETE"

        # Tie-breaker Judge queue: Primary=5, Resample=2 (delta=3 > 1), Adjudicate=4 -> winning (4,5) -> 5 (100.0)
        tie_queue: list[dict[str, Any]] = [{"default_level": 5}, {"default_level": 2}, {"default_level": 4}]
        openai_stub.set_judge_mode("healthy", model="judge-t402", default_level=5, queue=tie_queue)
        report_voice = submit_and_wait_report(client, sid_v, revision=rev_v)

        assert report_voice["state"] == "REPORT_READY"
        assert report_voice["quality"] == "complete"
        # 本轮次集合同时包含外部模型与预审话术。核实实际调用的型号和整场标识。
        turns = get_session(client, sid_v)["recentTurns"]
        assert any(turn.get("actorModelId") == "actor-t402" for turn in turns)
        assert any(turn["turnId"] == t3_done["turnId"] and turn["actorSource"] == "script_fallback" for turn in turns)
        assert report_voice["generatedBy"]["actorProvider"] == "mixed"
        assert report_voice["generatedBy"]["actorModelId"] == "mixed"
        assert report_voice["generatedBy"]["judgeModelId"] == "judge-t402"
        assert int(report_voice["generatedBy"].get("samples") or 0) == 3
        assert report_voice["overallScore"] == pytest.approx(100.0)

        acoustic = (report_voice.get("auxiliaryMetrics") or {}).get("acoustic")
        assert isinstance(acoustic, dict), f"Missing auxiliaryMetrics.acoustic: {report_voice}"
        assert float(acoustic.get("speechRateCharsPerMin") or 0.0) > 0.0
        assert int(acoustic.get("pauseCount") or 0) >= 2
        assert int(acoustic.get("fillerWordCount") or 0) >= 2
        assert float(acoustic.get("effectiveSpeechSec") or 0.0) > 0.0

        # Verify shared Bearer key routed to chat & audio endpoints and staging audio is purged
        chat_reqs = [r for r in openai_stub.requests if r.path.endswith("/chat/completions")]
        asr_reqs = [r for r in openai_stub.requests if r.path.endswith("/audio/transcriptions")]
        assert chat_reqs and asr_reqs
        assert all(r.authorization == f"Bearer {shared_key}" for r in chat_reqs + asr_reqs)

        deadline = time.monotonic() + 10.0
        leftover: list[Path] = []
        while time.monotonic() < deadline:
            leftover = [p for p in staging_dir.rglob("*") if p.is_file()]
            if not leftover:
                break
            time.sleep(0.25)
        assert not leftover, f"Audio staging files were not purged: {leftover}"

        # Identical confirmed-text comparison session (modality=text)
        openai_stub.set_actor_mode("healthy", model="actor-t402")
        openai_stub.set_judge_mode("healthy", model="judge-t402", default_level=5, queue=list(tie_queue))
        sess_t = create_session(client, "c01", release_id, modality="text")
        rev_t = complete_scenario_turns(
            client,
            str(sess_t["sessionId"]),
            initial_revision=int(sess_t["revision"]),
            answers=tuple(confirmed_answers),
        )
        report_text = submit_and_wait_report(client, str(sess_t["sessionId"]), revision=rev_t)

        assert report_text["quality"] == "complete"
        assert report_voice["overallScore"] == pytest.approx(float(report_text["overallScore"]))
        voice_dims = {d["code"]: d["score"] for d in report_voice["dimensions"]}
        text_dims = {d["code"]: d["score"] for d in report_text["dimensions"]}
        assert voice_dims == text_dims
    finally:
        cleanup_byok_slots(client)
        cleanup_new_cmdkey_targets(before_targets)


def _check_t403_rewrite(
    repo_root: Path, calls: list[Any], original_report: dict, turn: dict, draft: str,
) -> None:
    """Inspect the loopback provider's actual wire payload, not the UI's request object."""
    assert len(calls) == 1, f"Expected exactly one provider call for one confirmation, got {len(calls)}"
    call = calls[0]
    assert call.method == "POST" and call.path.endswith("/chat/completions")
    assert call.model == "gpt-judge-t403"
    body = call.json_body
    assert [message["role"] for message in body["messages"]] == ["system", "user"]
    payload = json.loads(body["messages"][1]["content"])
    assert payload["scenarioStableKey"] == "rewrite"
    assert payload["scenarioTitle"] == payload["scenarioGoal"] == ""
    assert payload["publicConstraints"] == payload["approvedReferenceFacts"] == []
    assert payload["issuedCriteria"] == ["D4.2"]
    rubric_path = repo_root / "content" / "c01" / "rubric.c01-rubric.v4.json"
    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    metric = next(b for dim in rubric["dimensions"] for b in dim["behaviors"] if b["code"] == "D4.2")
    assert payload["rubric"] == {
        "D4.2": {key: metric[key] for key in ("description", "observable", "anchors")},
    }
    assert payload["confirmedAnswers"] == [{
        "utteranceId": "rewrite-01", "turnOrdinal": turn["ordinal"],
        "question": turn["question"]["text"],
        "segments": [{"segmentId": "s1", "text": draft}],
    }]
    outgoing = json.dumps(body, ensure_ascii=False)
    for forbidden in (*C01_EIGHT_TURN_ANSWERS, original_report["summary"],
                      original_report["sessionId"], original_report["reportId"]):
        assert forbidden not in outgoing


@pytest.mark.tier4
@pytest.mark.feature("F03")
@pytest.mark.feature("F08")
@pytest.mark.feature("F09")
@pytest.mark.browser
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_22_scenarios")
@pytest.mark.requires_capability("has_weak_point_linkage")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_chrome_cdp")
def test_t4_03_weak_point_diagnosis_targeted_practice_comparable_growth(
    repo_root: Path, pg_instance, app_server_factory, openai_stub, tmp_path: Path
) -> None:
    """T4-03: Weak D4/D6 on C01-v4 -> /report CTA -> targeted scenario -> improved C01-v4 -> /progress growth."""
    ui_dir = repo_root / "apps" / "desktop" / "out"
    if not (ui_dir / "index.html").is_file():
        pytest.skip("[capability:has_desktop_out] apps/desktop/out/index.html missing")

    harness, client, db_url = start_stubbed_stack_with_db(
        pg_instance,
        app_server_factory,
        openai_stub,
        db_name="t4_03",
        seed_mode="all",
        provider_mode="byok",
        set_stub_base_url=True,
        ui_dir=ui_dir,
    )
    handle, password = register_account(client, prefix="t403")
    grant_consents(client, "training_notice", "text_egress")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t403",
            api_key="sk-t403-12345678",
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t403",
            copy_key_from_slot="actor",
        )

        # Run 1: C01-v4 with weak D4 & D6 (level 2 => score 25.0 < 75.0)
        openai_stub.set_actor_mode("healthy", model="gpt-actor-t403")
        openai_stub.set_judge_mode(
            "healthy",
            model="gpt-judge-t403",
            default_level=4,
            level_overrides={"D4.2": 2, "D4.3": 2, "D6.1": 2, "D6.2": 2, "D6.3": 2},
        )
        c01_rel = get_release_id(client, "c01")
        s1 = create_session(client, "c01", c01_rel, modality="text")
        sid1 = str(s1["sessionId"])
        rev1 = complete_scenario_turns(client, sid1, initial_revision=int(s1["revision"]))
        r1 = submit_and_wait_report(client, sid1, revision=rev1)
        assert r1["quality"] == "complete"
        r1_dims = {d["code"]: d["score"] for d in r1["dimensions"]}
        assert r1_dims["D4"] == pytest.approx(25.0)
        assert r1_dims["D6"] == pytest.approx(25.0)

        # Verify catalog-backed recommendations
        published_keys = {item["scenarioStableKey"] for item in list_scenarios(client, limit=50)}
        assert len(published_keys) == 22
        p_status, _h, progress_1 = client.request("GET", "/api/v1/me/progress")
        assert p_status == 200 and isinstance(progress_1, dict)
        recs = progress_1.get("recommendations") or []
        d4_rec = next((r for r in recs if r.get("status") == "available" and r.get("dimensionCode") == "D4"), None)
        d6_rec = next((r for r in recs if r.get("status") == "available" and r.get("dimensionCode") == "D6"), None)
        assert d4_rec is not None and d6_rec is not None
        rec_keys = set(d4_rec.get("scenarioStableKeys") or []) | set(d6_rec.get("scenarioStableKeys") or [])
        assert rec_keys.issubset(published_keys)
        assert any(k != "c01" for k in rec_keys), f"Expected non-c01 recommendations: {rec_keys}"

        # Browser CDP: /report -> one explicitly confirmed rewrite -> targeted practice.
        target = next(item for item in r1["criteria"] if item["code"] == "D4.2")
        utterance_id = target["evidence"][0]["utteranceId"]
        original = get_session(client, sid1)
        turn = next(t for t in original["recentTurns"] if t["studentAnswer"]["utteranceId"] == utterance_id)
        draft = "我建议分批验收以保住核心试用，但需要额外安排一次联测并请负责人确认。"
        rewrite_file = tmp_path / "rewrite_t403.json"
        rewrite_file.write_text(json.dumps([{"ordinal": turn["ordinal"], "draft": draft}]), encoding="utf-8")
        before_rewrite = len(openai_stub.requests)
        cdp_script = Path(__file__).resolve().parent / "cdp_accessibility_journey.mjs"
        cta_res = run_cli(
            [
                "node",
                str(cdp_script),
                "--scenario",
                "t4_03_report_cta_to_practice",
                "--answers-json",
                str(rewrite_file),
                "--url",
                f"{harness.base_url}/report?session={sid1}",
                "--handle",
                handle,
                "--password",
                password,
                "--user-data-dir",
                str(tmp_path / "chrome_t403_cta"),
            ],
            timeout=120.0,
        )
        assert cta_res.returncode == 0, f"t4_03_report_cta failed:\n{cta_res.stdout}\n{cta_res.stderr}"
        cta_json = json.loads(cta_res.stdout.strip().splitlines()[-1])
        assert cta_json.get("ok") is True, f"CDP CTA checks failed: {cta_json}"
        target_sid = str((cta_json.get("extra") or {}).get("targetSessionId") or "")
        assert target_sid, f"Missing targetSessionId in CDP output: {cta_json}"
        l_status, _h, _lb = client.login(handle, password)
        assert l_status == 200
        _check_t403_rewrite(repo_root, openai_stub.requests[before_rewrite:], r1, turn, draft)
        status, _, after = client.request("GET", f"/api/v1/sessions/{sid1}/report")
        assert status == 200 and after == r1, "Practice feedback must not change any original report field"
        assert get_session(client, sid1) == original
        status, _, unchanged = client.request("GET", "/api/v1/me/progress")
        assert status == 200 and unchanged == progress_1, "Practice feedback must not affect growth"
        target_sess = get_session(client, target_sid)
        target_key = str(target_sess["scenarioStableKey"])
        assert target_key in rec_keys and target_key != "c01"

        # Complete targeted practice session
        openai_stub.set_judge_mode("healthy", model="gpt-judge-t403", default_level=4)
        rev_t = complete_scenario_turns(
            client,
            target_sid,
            initial_revision=int(target_sess["revision"]),
            answer_prefix=f"Target_{target_key}",
        )
        r_target = submit_and_wait_report(client, target_sid, revision=rev_t)
        assert r_target["quality"] == "complete"

        # Run 2: C01-v4 with improved D4 & D6 (level 5 => 100.0) on same judgeModelId
        openai_stub.set_judge_mode(
            "healthy",
            model="gpt-judge-t403",
            default_level=4,
            level_overrides={"D4.2": 5, "D4.3": 5, "D6.1": 5, "D6.2": 5, "D6.3": 5},
        )
        s2 = create_session(client, "c01", c01_rel, modality="text")
        sid2 = str(s2["sessionId"])
        rev2 = complete_scenario_turns(client, sid2, initial_revision=int(s2["revision"]))
        r2 = submit_and_wait_report(client, sid2, revision=rev2)
        assert r2["quality"] == "complete"
        r2_dims = {d["code"]: d["score"] for d in r2["dimensions"]}
        assert r2_dims["D4"] == pytest.approx(100.0)
        assert r2_dims["D6"] == pytest.approx(100.0)

        # Verify comparable series API + Browser /progress
        p2_status, _h, progress_2 = client.request("GET", "/api/v1/me/progress")
        assert p2_status == 200 and isinstance(progress_2, dict)
        assert (progress_2.get("baseline") or {}).get("sessionId") == sid1
        assert len(progress_2.get("series") or []) == 2
        c01_series = next(s for s in progress_2["series"] if s["scenarioStableKey"] == "c01")
        assert [pt["sessionId"] for pt in c01_series["points"]] == [sid1, sid2]
        incomp = {item["sessionId"]: item["reason"] for item in (progress_2.get("incomparable") or [])}
        assert target_sid not in incomp
        target_series = next(s for s in progress_2["series"] if s["scenarioStableKey"] != "c01")
        assert [pt["sessionId"] for pt in target_series["points"]] == [target_sid]

        prog_res = run_cli(
            [
                "node",
                str(cdp_script),
                "--scenario",
                "t4_03_progress_check",
                "--url",
                f"{harness.base_url}/progress",
                "--handle",
                handle,
                "--password",
                password,
                "--user-data-dir",
                str(tmp_path / "chrome_t403_prog"),
            ],
            timeout=120.0,
        )
        assert prog_res.returncode == 0, f"t4_03_progress_check failed:\n{prog_res.stdout}\n{prog_res.stderr}"
        prog_json = json.loads(prog_res.stdout.strip().splitlines()[-1])
        assert prog_json.get("ok") is True, f"CDP /progress checks failed: {prog_json}"
        summary = prog_json["extra"]["progressSummary"]
        assert sorted(summary["excluded"]) == sorted(row["sessionId"] for row in progress_2["incomparable"])
        assert summary["trendRows"] == sum(len(row["points"]) for row in progress_2["series"])
    finally:
        try:
            client.login(handle, password)
        except Exception:
            pass
        cleanup_byok_slots(client)
        # If normal API cleanup failed, restrict the fallback to this synthetic account's
        # two slots in the isolated database. Never diff global credential targets.
        if sys.platform == "win32":
            from sqlalchemy import create_engine, text
            from career_sim.providers.credentials import WindowsCredentialStore

            engine = create_engine(db_url)
            try:
                with engine.connect() as conn:
                    refs = conn.scalars(text(
                        "SELECT m.credential_ref FROM model_connections m "
                        "JOIN accounts a ON a.principal_id = m.principal_id WHERE a.handle_norm = :handle"
                    ), {"handle": handle}).all()
                for ref in refs:
                    WindowsCredentialStore().delete(ref)
            finally:
                engine.dispose()


@pytest.mark.tier4
@pytest.mark.feature("F10")
@pytest.mark.feature("F11")
@pytest.mark.feature("F12")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_22_scenarios")
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_research_receipt_cli")
@pytest.mark.requires_capability("has_full_metrics_ci_holm")
def test_t4_04_controlled_export_tamper_rejection_and_double_blind_reconciliation(
    pg_instance, app_server_factory, openai_stub, tmp_path: Path
) -> None:
    """T4-04: Controlled Form A/B export -> 1-byte tamper rejection -> double-blind packet -> ICC(A,1) reconciliation."""
    ensure_research_on_sys_path()
    import blind_packet  # type: ignore[import-not-found]
    import metrics  # type: ignore[import-not-found]

    use_http_stub = has_capability("has_provider_resolver") and has_capability("has_openai_providers")
    _harness, base_client = start_stubbed_stack(
        pg_instance,
        app_server_factory,
        openai_stub if use_http_stub else None,
        db_name="t4_04",
        seed_mode="all",
        provider_mode="http" if use_http_stub else "mock",
        set_stub_base_url=use_http_stub,
    )
    if use_http_stub:
        openai_stub.set_actor_mode("healthy")

    valid_dir = tmp_path / "valid_receipts"
    valid_dir.mkdir(parents=True, exist_ok=True)
    handles: list[str] = []
    exported_files: list[Path] = []

    participant_profiles = [
        ("P-T404-01", "control", 2, {"D1.1": 3, "D4.2": 3}),
        ("P-T404-02", "control", 3, {"D2.1": 4, "D5.2": 2}),
        ("P-T404-03", "intervention", 4, {"D3.1": 5, "D6.2": 5}),
        ("P-T404-04", "intervention", 5, {"D1.2": 4, "D4.1": 4}),
    ]

    for pseudo, arm, lvl, overrides in participant_profiles:
        client = type(base_client)(base_client.base_url)
        handle, password = register_account(client, prefix="t404")
        grant_consents(client, "training_notice", "text_egress", "research_participation")
        handles.extend([handle, password, pseudo])

        if use_http_stub:
            openai_stub.set_judge_mode("healthy", default_level=lvl, level_overrides=overrides)
        t0_sids = _run_controlled_form_pair(
            client,
            scenario_keys=("i01", "c01"),
            study_arm=arm,
            timepoint="T0",
            form_id="form_a",
        )
        exported_files.extend(
            _export_form_receipts(
                client,
                session_ids=t0_sids,
                study_pseudonym=pseudo,
                study_arm=arm,
                timepoint="T0",
                form_id="form_a",
                out_dir=valid_dir,
                forbidden_values=(handle, password),
            )
        )

        if use_http_stub:
            openai_stub.set_judge_mode("healthy", default_level=min(5, lvl + 1), level_overrides=overrides)
        t4_sids = _run_controlled_form_pair(
            client,
            scenario_keys=("i02", "p01"),
            study_arm=arm,
            timepoint="T4",
            form_id="form_b",
        )
        exported_files.extend(
            _export_form_receipts(
                client,
                session_ids=t4_sids,
                study_pseudonym=pseudo,
                study_arm=arm,
                timepoint="T4",
                form_id="form_b",
                out_dir=valid_dir,
                forbidden_values=(handle, password),
            )
        )

    # Tamper rejection: 1-byte payload mutation and digest mutation must import 0 rows
    sample_receipt = json.loads(exported_files[0].read_text(encoding="utf-8"))
    for label, mutated in (
        ("payload", tamper_payload_byte(sample_receipt)),
        ("digest", tamper_digest(sample_receipt)),
    ):
        bad_file = tmp_path / f"tampered_{label}.career-sim-receipt.json"
        bad_out = tmp_path / f"tampered_out_{label}"
        bad_file.write_text(json.dumps(mutated, ensure_ascii=False), encoding="utf-8")

        ver_bad = run_cli([sys.executable, str(RESEARCH_DIR / "receipt_importer.py"), "verify", "--input", str(bad_file)])
        assert ver_bad.returncode != 0
        assert "错误" in ver_bad.stderr
        assert str(bad_file) not in ver_bad.stderr

        imp_bad = run_cli(
            [
                sys.executable,
                str(RESEARCH_DIR / "receipt_importer.py"),
                "import",
                "--input",
                str(bad_file),
                "--out-dir",
                str(bad_out),
            ]
        )
        assert imp_bad.returncode != 0
        assert "错误" in imp_bad.stderr
        assert str(bad_file) not in imp_bad.stderr
        assert not (bad_out / "sessions.csv").exists()
        assert not (bad_out / "criteria.csv").exists()

    # Untampered batch import -> double-blind packet -> 2 rater reconciliation -> ICC(A,1) parity
    imported_dir = tmp_path / "imported"
    imp_ok = run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "receipt_importer.py"),
            "import",
            "--input",
            str(valid_dir),
            "--out-dir",
            str(imported_dir),
        ]
    )
    assert imp_ok.returncode == 0, f"receipt_importer import failed: {imp_ok.stderr}"
    assert "paired=4" in imp_ok.stdout

    blind_dir = tmp_path / "blind"
    key_map_path = tmp_path / "key_map.json"
    gen_ok = run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "blind_packet.py"),
            "generate",
            "--input",
            str(valid_dir),
            "--out-dir",
            str(blind_dir),
            "--key-map",
            str(key_map_path),
            "--seed",
            "99",
        ]
    )
    assert gen_ok.returncode == 0, f"blind_packet generate failed: {gen_ok.stderr}"

    packet_txt = (blind_dir / "blind_packet.json").read_text(encoding="utf-8")
    for forbidden in (*handles, "intervention", "control", "T0", "T4", "overallScore", "aiOverallScore"):
        assert forbidden not in packet_txt, f"Blind packet leaked {forbidden!r}"

    r1_csv, r2_csv = write_synthetic_rater_csvs(
        blind_dir / "rater_sheet_template.csv", key_map_path, tmp_path / "raters"
    )
    reconciled_path = tmp_path / "reconciled.json"
    col_ok = run_cli(
        [
            sys.executable,
            str(RESEARCH_DIR / "blind_packet.py"),
            "collect",
            "--key-map",
            str(key_map_path),
            "--raters",
            str(r1_csv),
            str(r2_csv),
            "--out",
            str(reconciled_path),
        ]
    )
    assert col_ok.returncode == 0, f"blind_packet collect failed: {col_ok.stderr}"

    reconciled_obj = blind_packet.collect_rater_sheets([r1_csv, r2_csv], key_map_path)

    for label, matrix, cols in (
        ("inter", reconciled_obj.inter_rater_overall_matrix, ("rater1", "rater2")),
        ("ai_human", reconciled_obj.ai_vs_human_overall_matrix, ("ai", "human")),
    ):
        csv_path = tmp_path / f"icc_{label}.csv"
        csv_lines = [",".join(cols)] + [",".join(str(v) for v in row) for row in matrix]
        csv_path.write_text("\n".join(csv_lines) + "\n", encoding="utf-8")
        cli_res = run_cli(
            [
                sys.executable,
                str(RESEARCH_DIR / "metrics.py"),
                "icc-ci",
                "--csv",
                str(csv_path),
                "--raters",
                ",".join(cols),
            ]
        )
        assert cli_res.returncode == 0, f"metrics.py icc-ci ({label}) failed: {cli_res.stderr}"
        expected = metrics.icc_a1_ci(matrix)
        assert f"icc_a1={expected['icc_a1']:.4f}" in cli_res.stdout
        assert f"ci_low={expected['ci_low']:.4f}" in cli_res.stdout
        assert f"ci_high={expected['ci_high']:.4f}" in cli_res.stdout
