"""Tier 3 pairwise cross-feature E2E tests: BYOK, Resolver, OpenAI Providers, Voice/ASR, 18 Scenarios, Growth (T3-01..T3-09)."""

from __future__ import annotations

import pytest

from fixtures.app_harness import ApiClient
from fixtures.audio_fixtures import make_speech_wav, make_spoken_zh_wav, verify_wav_bytes
from fixtures.receipt_tamper import verify_receipt
from tier3_cross_feature import (
    ALL_18_INDICATORS,
    cleanup_byok_slots,
    create_session,
    export_research_receipt,
    get_byok_slots,
    get_release_id,
    get_scenario_detail,
    get_session,
    grant_consents,
    list_scenarios,
    register_account,
    run_text_turn,
    start_stubbed_stack,
    submit_and_wait_report,
    probe_byok_slot,
    put_byok_slot,
)

C01_EIGHT_TURN_ANSWERS: tuple[str, ...] = (
    "王经理您好，结论先行：本次试用交付预计延期两天，核心流程范围暂不受影响，其余未核实接口我们今天内确认。",
    "关于具体限制，请您协助确认周五前必须试用的核心流程清单，以及可容忍顺延至下周二的边缘模块范围。",
    "在制定补救方案前，需要向您核实最终上线的硬截止日期与验收通过标准，未确认前我们不越权承诺具体上线时间。",
    "考虑到周五试用需求，我建议方案A优先交付核心流程、方案B全量顺延两天；方案A能保住核心试用但需您配合分批验收。",
    "执行顺序为周三完成核心联调、周四张工输出确认单、周五王经理试用核心流程；涉及额外人力排期需待项目总监审批。",
    "我们评估可行性的依据是本周二已完成测试环境冒烟通过记录，尚未完成压测的部分已标注待核实，绝不虚构进度。",
    "再次向您确认核心模块与日志对账检查点，明天上午十点前我会把可核对的清单发到您邮箱。",
    "最终约定由李明在周四十六点前提交核心流程联调确认单，若周三晚出现阻塞立即由项目总监升级协调，周五上午十点再次同步。",
)


def _complete_scenario_turns(
    client,
    session_id: str,
    *,
    max_turns: int,
    initial_revision: int,
    answer_prefix: str = "T3作答",
) -> int:
    """Complete turns up to `max_turns` (or until `canSubmit` with all phases covered) and return final revision."""
    revision = initial_revision
    for idx in range(1, max_turns + 1):
        sess = get_session(client, session_id)
        if sess.get("state") != "OPEN":
            break
        if "create_turn" not in (sess.get("allowedActions") or []):
            break
        answer = (
            C01_EIGHT_TURN_ANSWERS[idx - 1]
            if idx <= len(C01_EIGHT_TURN_ANSWERS)
            else f"{answer_prefix}第{idx}轮：已明确目标、约束、责任人张三与周四16点检查点。"
        )
        turn, revision = run_text_turn(client, session_id, answer, revision=revision)
        assert turn["state"] == "COMPLETE", f"Turn {idx} failed: {turn}"
    return revision


@pytest.mark.tier3
@pytest.mark.feature("F04")
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
def test_t3_01_byok_3slot_copy_key_and_resolver(pg_instance, app_server_factory, openai_stub) -> None:
    """T3-01 (F4 x F5): Shared-key `copyKeyFromSlot` + runtime ProviderResolver executes c01 v4 without mismatch."""
    _harness, client = start_stubbed_stack(
        pg_instance, app_server_factory, openai_stub, db_name="t3_01", seed_mode="default"
    )
    register_account(client, prefix="t301")
    grant_consents(client, "training_notice", "text_egress")

    try:
        shared_key = "sk-shared-t301-123456"
        actor_slot = put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t301",
            api_key=shared_key,
            revision=0,
        )
        judge_slot = put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t301",
            copy_key_from_slot="actor",
            revision=0,
        )
        assert actor_slot["hasKey"] is True and actor_slot["modelId"] == "gpt-actor-t301"
        assert judge_slot["hasKey"] is True and judge_slot["modelId"] == "gpt-judge-t301"

        slots_payload = get_byok_slots(client)
        assert "apiKey" not in str(slots_payload) and shared_key not in str(slots_payload)

        probe_byok_slot(client, "actor", revision=int(actor_slot["revision"]))
        probe_byok_slot(client, "judge", revision=int(judge_slot["revision"]))

        openai_stub.set_actor_mode("healthy", model="gpt-actor-t301")
        openai_stub.set_judge_mode("healthy", model="gpt-judge-t301", default_level=4)

        release_id = get_release_id(client, "c01")
        sess = create_session(client, "c01", release_id, modality="text")
        revision = _complete_scenario_turns(
            client,
            sess["sessionId"],
            max_turns=2,
            initial_revision=int(sess["revision"]),
        )
        report = submit_and_wait_report(client, sess["sessionId"], revision=revision)

        assert report["state"] == "REPORT_READY"
        assert report["generatedBy"]["actorModelId"] == "gpt-actor-t301"
        assert report["generatedBy"]["judgeModelId"] == "gpt-judge-t301"

        chat_reqs = [r for r in openai_stub.requests if r.path.endswith("/chat/completions")]
        actor_reqs = [r for r in chat_reqs if r.model == "gpt-actor-t301"]
        judge_reqs = [r for r in chat_reqs if r.model == "gpt-judge-t301"]
        assert actor_reqs and judge_reqs
        assert all(r.authorization == f"Bearer {shared_key}" for r in actor_reqs + judge_reqs)
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier3
@pytest.mark.feature("F04")
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_voice_asr")
def test_t3_02_byok_asr_slot_and_voice_transcription(pg_instance, app_server_factory, openai_stub) -> None:
    """T3-02 (F4 x F7): BYOK `asr` slot resolves `/v1/audio/transcriptions` and transitions turn to `TRANSCRIPT_REVIEW`."""
    _harness, client = start_stubbed_stack(
        pg_instance, app_server_factory, openai_stub, db_name="t3_02", seed_mode="default"
    )
    register_account(client, prefix="t302")
    grant_consents(client, "training_notice", "text_egress", "voice_asr_egress")

    try:
        shared_key = "sk-shared-t302-123456"
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t302",
            api_key=shared_key,
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t302",
            copy_key_from_slot="actor",
        )
        asr_slot = put_byok_slot(
            client,
            "asr",
            protocol="audio_transcriptions",
            base_url=openai_stub.base_url,
            model_id="whisper-asr-t302",
            copy_key_from_slot="actor",
        )
        assert asr_slot["protocol"] == "audio_transcriptions"
        assert asr_slot["modelId"] == "whisper-asr-t302"

        expected_transcript = "王经理您好，核心流程本周五前先上线，完整验收顺延至下周三。"
        openai_stub.set_actor_mode("healthy", model="gpt-actor-t302")
        openai_stub.set_judge_mode("healthy", model="gpt-judge-t302", default_level=4)
        openai_stub.set_asr_mode("healthy", model="whisper-asr-t302", text=expected_transcript)

        release_id = get_release_id(client, "c01")
        sess = create_session(client, "c01", release_id, modality="voice")
        session_id = sess["sessionId"]

        status, _h, created_turn = client.write(
            "POST",
            f"/api/v1/sessions/{session_id}/turns",
            {"modality": "voice"},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert status == 202 and isinstance(created_turn, dict), f"POST voice turn -> {status}: {created_turn}"
        turn_id = str(created_turn["turnId"])
        upload_url = str(created_turn.get("uploadUrl") or f"/api/v1/sessions/{session_id}/turns/{turn_id}/audio")

        wav_bytes = make_speech_wav(speech_sec=6.0, pause_count=2, pause_sec=1.0)
        up_status, _uh, up_body = client.upload_multipart(
            upload_url,
            "file",
            "speech.wav",
            "audio/wav",
            wav_bytes,
            if_match=int(created_turn.get("revision", sess["revision"])),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert up_status == 202, f"POST audio -> {up_status}: {up_body}"

        def _poll_review() -> dict | None:
            s, _h, d = client.request("GET", f"/api/v1/sessions/{session_id}/turns/{turn_id}")
            if s == 200 and isinstance(d, dict) and d.get("state") in ("TRANSCRIPT_REVIEW", "FAILED"):
                return d
            return None

        turn_detail = client.poll_until(_poll_review, timeout=60.0, interval=0.3)
        assert turn_detail["state"] == "TRANSCRIPT_REVIEW", f"Expected TRANSCRIPT_REVIEW, got {turn_detail}"
        asr_draft = turn_detail.get("asrDraft") or {}
        assert asr_draft.get("text") == expected_transcript
        assert asr_draft.get("editable", True) is True

        asr_reqs = [r for r in openai_stub.requests if r.path.endswith("/audio/transcriptions")]
        assert asr_reqs, "Expected /v1/audio/transcriptions call on OpenAI stub"
        assert asr_reqs[-1].model == "whisper-asr-t302"
        assert asr_reqs[-1].authorization == f"Bearer {shared_key}"
        assert "file" in asr_reqs[-1].files and len(asr_reqs[-1].files["file"][2]) == len(wav_bytes)
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier3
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
def test_t3_03_openai_judge_and_acoustic_separation(pg_instance, app_server_factory, openai_stub) -> None:
    """T3-03 (F6 x F7): Voice acoustic auxiliary metrics never alter 6-dim or overallScore vs identical confirmed text."""
    _harness, client = start_stubbed_stack(
        pg_instance, app_server_factory, openai_stub, db_name="t3_03", seed_mode="default"
    )
    register_account(client, prefix="t303")
    grant_consents(client, "training_notice", "text_egress", "voice_asr_egress")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t303",
            api_key="sk-t303-12345678",
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t303",
            copy_key_from_slot="actor",
        )
        put_byok_slot(
            client,
            "asr",
            protocol="audio_transcriptions",
            base_url=openai_stub.base_url,
            model_id="whisper-asr-t303",
            copy_key_from_slot="actor",
        )

        confirmed_text = "王经理您好，嗯，目前联调确实遇到那个接口阻塞，核心流程周五前可先试用，完整交付顺延两天。"
        openai_stub.set_actor_mode("healthy", model="gpt-actor-t303")
        openai_stub.set_judge_mode(
            "healthy",
            model="gpt-judge-t303",
            default_level=4,
            level_overrides={"D1.1": 5, "D4.2": 3},
        )
        openai_stub.set_asr_mode("healthy", model="whisper-asr-t303", text=confirmed_text)

        release_id = get_release_id(client, "c01")

        # Session A: Voice with WAV pauses + filler words
        sess_v = create_session(client, "c01", release_id, modality="voice")
        sid_v = sess_v["sessionId"]
        s, _h, turn_created = client.write(
            "POST",
            f"/api/v1/sessions/{sid_v}/turns",
            {"modality": "voice"},
            if_match=int(sess_v["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert s == 202
        tid_v = str(turn_created["turnId"])
        upload_url = str(turn_created.get("uploadUrl") or f"/api/v1/sessions/{sid_v}/turns/{tid_v}/audio")

        wav_bytes = make_speech_wav(speech_sec=8.0, pause_count=3, pause_sec=0.8)
        s_up, _h, body_up = client.upload_multipart(
            upload_url,
            "file",
            "voice_t303.wav",
            "audio/wav",
            wav_bytes,
            if_match=int(turn_created.get("revision", sess_v["revision"])),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert s_up == 202, f"Audio upload failed: {body_up}"

        review_turn = client.poll_until(
            lambda: (
                d
                if (d := client.request("GET", f"/api/v1/sessions/{sid_v}/turns/{tid_v}")[2])
                and isinstance(d, dict)
                and d.get("state") in ("TRANSCRIPT_REVIEW", "FAILED")
                else None
            ),
            timeout=60.0,
            interval=0.3,
        )
        assert review_turn["state"] == "TRANSCRIPT_REVIEW"

        s_conf, _h, conf_body = client.write(
            "PUT",
            f"/api/v1/sessions/{sid_v}/turns/{tid_v}/confirm",
            {"text": confirmed_text, "source": "corrected_asr"},
            if_match=int(review_turn["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert s_conf == 202, f"Confirm failed: {conf_body}"
        done_turn = client.poll_until(
            lambda: (
                d
                if (d := client.request("GET", f"/api/v1/sessions/{sid_v}/turns/{tid_v}")[2])
                and isinstance(d, dict)
                and d.get("state") == "COMPLETE"
                else None
            ),
            timeout=60.0,
            interval=0.3,
        )
        assert done_turn["state"] == "COMPLETE"
        rev_v = int(get_session(client, sid_v)["revision"])
        report_voice = submit_and_wait_report(client, sid_v, revision=rev_v)

        # Session B: Text with identical confirmed_text
        sess_t = create_session(client, "c01", release_id, modality="text")
        sid_t = sess_t["sessionId"]
        _turn_t, rev_t = run_text_turn(client, sid_t, confirmed_text, revision=int(sess_t["revision"]))
        report_text = submit_and_wait_report(client, sid_t, revision=rev_t)

        acoustic = (report_voice.get("auxiliaryMetrics") or {}).get("acoustic")
        assert isinstance(acoustic, dict), f"Missing auxiliaryMetrics.acoustic: {report_voice.get('auxiliaryMetrics')}"
        assert float(acoustic.get("speechRateCharsPerMin", 0)) > 0.0
        assert int(acoustic.get("pauseCount", 0)) >= 1
        assert int(acoustic.get("fillerWordCount", 0)) >= 1

        assert report_voice["quality"] == "complete"
        assert report_voice["overallScore"] is not None
        assert report_voice["quality"] == report_text["quality"]
        assert report_voice["overallScore"] == report_text["overallScore"]
        voice_dims = {d["code"]: d["score"] for d in report_voice["dimensions"]}
        text_dims = {d["code"]: d["score"] for d in report_text["dimensions"]}
        assert voice_dims == text_dims
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier3
@pytest.mark.feature("F05")
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_voice_asr")
def test_t3_04_consent_guard_blocks_voice_allows_text(pg_instance, app_server_factory, openai_stub) -> None:
    """T3-04 (F5 x F7): Missing `voice_asr_egress` blocks voice with `403 CONSENT_REQUIRED` while text succeeds."""
    _harness, client = start_stubbed_stack(
        pg_instance, app_server_factory, openai_stub, db_name="t3_04", seed_mode="default"
    )
    register_account(client, prefix="t304")
    grant_consents(client, "training_notice", "text_egress")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t304",
            api_key="sk-t304-12345678",
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t304",
            copy_key_from_slot="actor",
        )
        put_byok_slot(
            client,
            "asr",
            protocol="audio_transcriptions",
            base_url=openai_stub.base_url,
            model_id="whisper-asr-t304",
            copy_key_from_slot="actor",
        )

        openai_stub.set_actor_mode("healthy", model="gpt-actor-t304")
        openai_stub.set_judge_mode("healthy", model="gpt-judge-t304", default_level=4)

        release_id = get_release_id(client, "c01")

        # Attempt voice flow without voice_asr_egress
        s_sess, _h, body_sess = client.write(
            "POST",
            "/api/v1/sessions",
            {"scenarioId": "c01", "releaseId": release_id, "modality": "voice"},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        blocked_code = None
        if s_sess == 403:
            blocked_code = body_sess.get("code")
        else:
            assert s_sess == 201 and isinstance(body_sess, dict)
            sid_v = body_sess["sessionId"]
            s_turn, _h, body_turn = client.write(
                "POST",
                f"/api/v1/sessions/{sid_v}/turns",
                {"modality": "voice"},
                if_match=int(body_sess["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            if s_turn == 403:
                blocked_code = body_turn.get("code")
            else:
                assert s_turn == 202 and isinstance(body_turn, dict)
                tid_v = str(body_turn["turnId"])
                upload_url = str(body_turn.get("uploadUrl") or f"/api/v1/sessions/{sid_v}/turns/{tid_v}/audio")
                s_audio, _h, body_audio = client.upload_multipart(
                    upload_url,
                    "file",
                    "blocked.wav",
                    "audio/wav",
                    make_speech_wav(speech_sec=2.0),
                    if_match=int(body_turn.get("revision", body_sess["revision"])),
                    idempotency_key=client.new_key(),
                    csrf_token=client.csrf(),
                )
                assert s_audio == 403, f"Expected 403 CONSENT_REQUIRED on audio upload, got {s_audio}: {body_audio}"
                blocked_code = body_audio.get("code")

        assert blocked_code == "CONSENT_REQUIRED", f"Expected CONSENT_REQUIRED, got {blocked_code!r}"
        assert not [r for r in openai_stub.requests if r.path.endswith("/audio/transcriptions")]

        # Text channel remains 100% functional
        sess_t = create_session(client, "c01", release_id, modality="text")
        rev_t = _complete_scenario_turns(
            client, sess_t["sessionId"], max_turns=2, initial_revision=int(sess_t["revision"])
        )
        report_t = submit_and_wait_report(client, sess_t["sessionId"], revision=rev_t)
        assert report_t["state"] == "REPORT_READY"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier3
@pytest.mark.feature("F03")
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
def test_t3_05_judge_dual_sampling_rejection_c01_v4_8turn(pg_instance, app_server_factory, openai_stub) -> None:
    """T3-05 (F6 x F3): Full 8-turn `c01` v4 with `quote_not_in_segment` produces `partial` + `not_observed` + 5 scored dims."""
    _harness, client = start_stubbed_stack(
        pg_instance, app_server_factory, openai_stub, db_name="t3_05", seed_mode="default"
    )
    register_account(client, prefix="t305")
    grant_consents(client, "training_notice", "text_egress")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t305",
            api_key="sk-t305-12345678",
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t305",
            copy_key_from_slot="actor",
        )

        openai_stub.set_actor_mode("healthy", model="gpt-actor-t305")
        openai_stub.set_judge_mode("quote_not_in_segment", model="gpt-judge-t305", default_level=4)

        release_id = get_release_id(client, "c01")
        sess = create_session(client, "c01", release_id, modality="text")
        sid = sess["sessionId"]
        revision = int(sess["revision"])
        observed_phases: list[str] = [sess["phaseCode"]]

        for idx, answer in enumerate(C01_EIGHT_TURN_ANSWERS, start=1):
            turn, revision = run_text_turn(client, sid, answer, revision=revision)
            assert turn["state"] == "COMPLETE", f"c01 turn {idx} failed: {turn}"
            current_sess = get_session(client, sid)
            if current_sess["phaseCode"] not in observed_phases:
                observed_phases.append(current_sess["phaseCode"])

        assert observed_phases == ["impact_ack", "deadline_probe", "options_compare", "next_update"]
        report = submit_and_wait_report(client, sid, revision=revision)

        assert report["quality"] == "partial"
        assert report["overallScore"] is None
        assert report["coverage"]["completedTurns"] == 8

        rejected_criteria = [
            c
            for c in report["criteria"]
            if c.get("status") == "not_observed" and c.get("notObservedReason") == "no_valid_evidence"
        ]
        assert rejected_criteria, f"Expected no_valid_evidence for rejected criterion in criteria: {report['criteria']}"
        rejected_dim_codes = {c["code"].split(".", 1)[0] for c in rejected_criteria}

        scored_dims = 0
        for dim in report["dimensions"]:
            if dim["code"] in rejected_dim_codes:
                assert dim["status"] == "not_observed"
                assert dim["score"] is None
            else:
                assert dim["status"] == "observed"
                assert dim["score"] == pytest.approx(75.0)
                scored_dims += 1
        assert scored_dims == 5
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier3
@pytest.mark.feature("F06")
@pytest.mark.feature("F08")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_18_scenarios")
def test_t3_06_form_a_i01_c01_v4_18_indicators_with_openai_judge(
    pg_instance, app_server_factory, openai_stub
) -> None:
    """T3-06 (F8 x F6): Form A (`i01` + `c01` v4) scored via OpenAI Judge covers all 18 indicators `D1.1..D6.3`."""
    _harness, client = start_stubbed_stack(
        pg_instance, app_server_factory, openai_stub, db_name="t3_06", seed_mode="all"
    )
    register_account(client, prefix="t306")
    grant_consents(client, "training_notice", "text_egress")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t306",
            api_key="sk-t306-12345678",
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t306",
            copy_key_from_slot="actor",
        )
        openai_stub.set_actor_mode("healthy", model="gpt-actor-t306")
        openai_stub.set_judge_mode("healthy", model="gpt-judge-t306", default_level=4)

        observed_codes: set[str] = set()
        for stable_key in ("i01", "c01"):
            rel_id = get_release_id(client, stable_key)
            sess = create_session(client, stable_key, rel_id, modality="text")
            max_turns = int(sess["progress"]["maxCompletedTurns"])
            rev = _complete_scenario_turns(
                client,
                sess["sessionId"],
                max_turns=max_turns,
                initial_revision=int(sess["revision"]),
                answer_prefix=f"FormA_{stable_key}",
            )
            report = submit_and_wait_report(client, sess["sessionId"], revision=rev)
            assert report["quality"] == "complete"
            assert report["overallScore"] is not None
            for crit in report["criteria"]:
                if crit.get("status") == "observed":
                    observed_codes.add(str(crit["code"]))

        assert observed_codes == ALL_18_INDICATORS
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier3
@pytest.mark.feature("F08")
@pytest.mark.feature("F09")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_18_scenarios")
@pytest.mark.requires_capability("has_weak_point_linkage")
def test_t3_07_18_scenarios_weak_point_targeted_practice_linkage(
    pg_instance, app_server_factory, openai_stub
) -> None:
    """T3-07 (F8 x F9): Weak observed dimension (<75) recommends published catalog scenarios and starts target session."""
    _harness, client = start_stubbed_stack(
        pg_instance, app_server_factory, openai_stub, db_name="t3_07", seed_mode="all"
    )
    register_account(client, prefix="t307")
    grant_consents(client, "training_notice", "text_egress")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t307",
            api_key="sk-t307-12345678",
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t307",
            copy_key_from_slot="actor",
        )

        catalog_items = list_scenarios(client, limit=50)
        assert len(catalog_items) == 18
        i01_item = next(item for item in catalog_items if item["scenarioStableKey"] == "i01")
        i01_dims = list(i01_item.get("dimensionCodes") or ["D6"])
        weak_dim = "D6" if "D6" in i01_dims else i01_dims[-1]

        # level 2 => score 25.0 < 75.0 threshold in growth.py; level 4 => 75.0 >= 75
        overrides = {f"{weak_dim}.{idx}": 2 for idx in range(1, 4)}
        openai_stub.set_actor_mode("healthy", model="gpt-actor-t307")
        openai_stub.set_judge_mode("healthy", model="gpt-judge-t307", default_level=4, level_overrides=overrides)

        sess = create_session(client, "i01", str(i01_item["releaseId"]), modality="text")
        rev = _complete_scenario_turns(
            client,
            sess["sessionId"],
            max_turns=int(sess["progress"]["maxCompletedTurns"]),
            initial_revision=int(sess["revision"]),
            answer_prefix="WeakDimI01",
        )
        report = submit_and_wait_report(client, sess["sessionId"], revision=rev)
        assert report["quality"] == "complete"

        p_status, _h, progress = client.request("GET", "/api/v1/me/progress")
        assert p_status == 200 and isinstance(progress, dict)
        recs = progress.get("recommendations") or []
        weak_rec = next(
            (r for r in recs if r.get("status") == "available" and r.get("dimensionCode") == weak_dim),
            None,
        )
        assert weak_rec is not None, f"Expected available recommendation for {weak_dim}, got {recs}"
        rec_keys = list(weak_rec.get("scenarioStableKeys") or [])
        other_catalog_keys = [k for k in rec_keys if k != "i01"]
        assert other_catalog_keys, (
            f"Expected published catalog scenarios other than i01 covering {weak_dim}, got {rec_keys}"
        )

        target_key = other_catalog_keys[0]
        target_detail = get_scenario_detail(client, target_key)
        target_sess = create_session(client, target_key, str(target_detail["releaseId"]), modality="text")
        assert target_sess["state"] == "OPEN"
        assert target_sess["scenarioStableKey"] == target_key
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier3
@pytest.mark.feature("F05")
@pytest.mark.feature("F06")
@pytest.mark.feature("F09")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
def test_t3_08_comparability_split_on_judge_model_switch(pg_instance, app_server_factory, openai_stub) -> None:
    """T3-08 (F9 x F5/F6): Switching BYOK `judgeModelId` splits comparability into separate `insufficient_points` buckets."""
    _harness, client = start_stubbed_stack(
        pg_instance, app_server_factory, openai_stub, db_name="t3_08", seed_mode="default"
    )
    register_account(client, prefix="t308")
    grant_consents(client, "training_notice", "text_egress")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t308",
            api_key="sk-t308-12345678",
        )
        judge_v1 = put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-stub-1",
            copy_key_from_slot="actor",
        )
        probe_byok_slot(client, "judge", revision=int(judge_v1["revision"]))

        openai_stub.set_actor_mode("healthy", model="gpt-actor-t308")
        openai_stub.set_judge_mode("healthy", model="gpt-stub-1", default_level=4)

        release_id = get_release_id(client, "c01")
        s1 = create_session(client, "c01", release_id, modality="text")
        sid1 = s1["sessionId"]
        rev1 = _complete_scenario_turns(client, sid1, max_turns=2, initial_revision=int(s1["revision"]))
        r1 = submit_and_wait_report(client, sid1, revision=rev1)
        assert r1["generatedBy"]["judgeModelId"] == "gpt-stub-1"

        # Switch Judge slot to gpt-stub-2 (skip re-probe to respect 30s BYOK probe cooldown on the same slot)
        latest_judge = (get_byok_slots(client).get("slots") or {}).get("judge") or judge_v1
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-stub-2",
            copy_key_from_slot="actor",
            revision=int(latest_judge["revision"]),
        )
        openai_stub.set_judge_mode("healthy", model="gpt-stub-2", default_level=4)

        s2 = create_session(client, "c01", release_id, modality="text")
        sid2 = s2["sessionId"]
        rev2 = _complete_scenario_turns(client, sid2, max_turns=2, initial_revision=int(s2["revision"]))
        r2 = submit_and_wait_report(client, sid2, revision=rev2)
        assert r2["generatedBy"]["judgeModelId"] == "gpt-stub-2"

        p_status, _h, progress = client.request("GET", "/api/v1/me/progress")
        assert p_status == 200 and isinstance(progress, dict)
        assert progress["series"] == []
        incomp_reasons = {item["sessionId"]: item["reason"] for item in progress["incomparable"]}
        assert incomp_reasons.get(sid1) == "insufficient_points"
        assert incomp_reasons.get(sid2) == "insufficient_points"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier3
@pytest.mark.feature("F06")
@pytest.mark.feature("F09")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
def test_t3_09_comparability_excludes_actor_script_fallback(
    pg_instance, app_server_factory, openai_stub
) -> None:
    """T3-09 (F9 x F6): Actor `invalid_json` -> `script_fallback` excludes session from trend with `script_fallback_affected`."""
    _harness, client = start_stubbed_stack(
        pg_instance, app_server_factory, openai_stub, db_name="t3_09", seed_mode="default"
    )
    register_account(client, prefix="t309")
    grant_consents(client, "training_notice", "text_egress")

    try:
        put_byok_slot(
            client,
            "actor",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-actor-t309",
            api_key="sk-t309-12345678",
        )
        put_byok_slot(
            client,
            "judge",
            protocol="chat_completions",
            base_url=openai_stub.base_url,
            model_id="gpt-judge-t309",
            copy_key_from_slot="actor",
        )

        openai_stub.set_actor_mode("healthy", model="gpt-actor-t309")
        openai_stub.set_judge_mode("healthy", model="gpt-judge-t309", default_level=4)

        release_id = get_release_id(client, "c01")

        # Session 1: healthy model turns
        s1 = create_session(client, "c01", release_id, modality="text")
        sid1 = s1["sessionId"]
        rev1 = _complete_scenario_turns(client, sid1, max_turns=2, initial_revision=int(s1["revision"]))
        r1 = submit_and_wait_report(client, sid1, revision=rev1)
        assert r1["comparisonKey"]["scriptFallbackUsed"] is False

        # Session 2: Turn 1 invalid JSON -> script_fallback, Turn 2 healthy
        openai_stub.set_actor_mode(
            "healthy",
            model="gpt-actor-t309",
            queue=["invalid_json", "invalid_json", "invalid_json"],
        )
        s2 = create_session(client, "c01", release_id, modality="text")
        sid2 = s2["sessionId"]
        turn1, rev2 = run_text_turn(client, sid2, C01_EIGHT_TURN_ANSWERS[0], revision=int(s2["revision"]))
        assert turn1["state"] == "COMPLETE"
        assert turn1["roleMode"] == "script_fallback", f"Expected script_fallback on turn 1, got {turn1}"

        openai_stub.set_actor_mode("healthy", model="gpt-actor-t309")
        turn2, rev2 = run_text_turn(client, sid2, C01_EIGHT_TURN_ANSWERS[1], revision=rev2)
        assert turn2["state"] == "COMPLETE"

        r2 = submit_and_wait_report(client, sid2, revision=rev2)
        assert r2["comparisonKey"]["scriptFallbackUsed"] is True

        p_status, _h, progress = client.request("GET", "/api/v1/me/progress")
        assert p_status == 200 and isinstance(progress, dict)
        assert progress["series"] == []
        incomp_by_sid = [item for item in progress["incomparable"] if item["sessionId"] == sid2]
        assert any(item["reason"] == "script_fallback_affected" for item in incomp_by_sid), (
            f"Expected script_fallback_affected for {sid2}, got {progress['incomparable']}"
        )
        assert any(
            item["sessionId"] == sid1 and item["reason"] == "insufficient_points"
            for item in progress["incomparable"]
        )
    finally:
        cleanup_byok_slots(client)


def _t3_pick(mapping: dict, camel: str, snake: str):
    return mapping[camel] if camel in mapping else mapping.get(snake)


def _t3_vc(caps: dict) -> dict:
    vc = _t3_pick(caps, "voiceCapabilities", "voice_capabilities")
    assert isinstance(vc, dict), f"Missing voiceCapabilities in {caps}"
    return vc


@pytest.mark.tier3
@pytest.mark.feature("F05")
@pytest.mark.feature("F07")
@pytest.mark.feature("F15")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_local_asr")
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t3_17_local_asr_to_byok_asr_switch_and_consent_gating(
    pg_instance, app_server_factory, openai_stub
) -> None:
    """T3-17 (F5 x F7 x F15): Live toggle between zero-config local ASR and BYOK ASR flips voice_asr_egress gating."""
    import uuid

    db_url = pg_instance.create_database(f"t3_17_{uuid.uuid4().hex[:6]}", migrate=True, seed_mode="default")
    harness = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client = ApiClient(harness.base_url, diag_fn=harness.diagnostics, abort_fn=harness.check_alive)
    register_account(client, prefix="t317")
    grant_consents(client, "training_notice", "text_egress")

    spoken_wav = make_spoken_zh_wav()
    openai_stub.set_asr_mode("healthy", model="gpt-asr-t317", text="T317外部BYOK语音转写。")

    try:
        # 1. Unconfigured -> local ASR, no voice_asr_egress required
        st_c1, _, cap1 = client.request("GET", "/api/v1/me/model-connection/capabilities")
        assert st_c1 == 200
        vc1 = _t3_vc(cap1)
        assert _t3_pick(vc1, "activeAsrMode", "active_asr_mode") == "local"
        assert _t3_pick(vc1, "asrRequiresEgressConsent", "asr_requires_egress_consent") is False

        release_id = get_release_id(client, "c01")
        sess = create_session(client, "c01", release_id, modality="voice")
        sid = str(sess["sessionId"])

        st_t1, _, t1 = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns",
            {"modality": "voice"},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_t1 == 202
        sd1 = get_session(client, sid)
        st_up1, _, _ = client.upload_multipart(
            f"/api/v1/sessions/{sid}/turns/{t1['turnId']}/audio",
            field_name="file",
            filename="local1.wav",
            content_type="audio/wav",
            data=spoken_wav,
            if_match=int(sd1["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_up1 == 202
        td1 = ApiClient.poll_until(
            lambda: (
                d
                if (d := client.request("GET", f"/api/v1/sessions/{sid}/turns/{t1['turnId']}")[2])
                and isinstance(d, dict)
                and d.get("state") in ("TRANSCRIPT_REVIEW", "FAILED")
                else None
            ),
            timeout=45.0,
            interval=0.25,
        )
        assert td1["state"] == "TRANSCRIPT_REVIEW"
        sd1b = get_session(client, sid)
        st_cf1, _, _ = client.write(
            "PUT",
            f"/api/v1/sessions/{sid}/turns/{t1['turnId']}/confirm",
            {"text": "王经理您好，核心流程本周五前先交付试用。", "source": "corrected_asr"},
            if_match=int(sd1b["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_cf1 == 202
        ApiClient.poll_until(
            lambda: client.request("GET", f"/api/v1/sessions/{sid}/turns/{t1['turnId']}")[2].get("state") == "COMPLETE",
            timeout=30.0,
            interval=0.25,
        )

        # 2. Configure BYOK ASR -> activeAsrMode == "byok", consent required
        slot_asr = put_byok_slot(
            client,
            "asr",
            protocol="audio_transcriptions",
            base_url=openai_stub.base_url,
            model_id="gpt-asr-t317",
            api_key="sk-t317-secret",
        )
        st_c2, _, cap2 = client.request("GET", "/api/v1/me/model-connection/capabilities")
        assert st_c2 == 200
        vc2 = _t3_vc(cap2)
        assert _t3_pick(vc2, "activeAsrMode", "active_asr_mode") == "byok"
        assert _t3_pick(vc2, "asrRequiresEgressConsent", "asr_requires_egress_consent") is True

        sd2 = get_session(client, sid)
        st_t2, _, t2 = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns",
            {"modality": "voice"},
            if_match=int(sd2["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        if st_t2 == 403:
            assert t2["code"] == "CONSENT_REQUIRED"
        else:
            assert st_t2 == 202
            sd2b = get_session(client, sid)
            st_up2, _, err_up2 = client.upload_multipart(
                f"/api/v1/sessions/{sid}/turns/{t2['turnId']}/audio",
                field_name="file",
                filename="byok_blocked.wav",
                content_type="audio/wav",
                data=spoken_wav,
                if_match=int(sd2b["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_up2 == 403 and err_up2["code"] == "CONSENT_REQUIRED"
        assert [r for r in openai_stub.requests if "/audio/transcriptions" in r.path] == []

        # 3. Grant voice_asr_egress -> BYOK ASR runs
        grant_consents(client, "voice_asr_egress")
        sd3 = get_session(client, sid)
        if st_t2 == 403:
            st_t3, _, t3 = client.write(
                "POST",
                f"/api/v1/sessions/{sid}/turns",
                {"modality": "voice"},
                if_match=int(sd3["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_t3 == 202
            t_byok_id = str(t3["turnId"])
            sd3 = get_session(client, sid)
        else:
            t_byok_id = str(t2["turnId"])

        st_up3, _, _ = client.upload_multipart(
            f"/api/v1/sessions/{sid}/turns/{t_byok_id}/audio",
            field_name="file",
            filename="byok_ok.wav",
            content_type="audio/wav",
            data=spoken_wav,
            if_match=int(sd3["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_up3 == 202
        td_byok = ApiClient.poll_until(
            lambda: (
                d
                if (d := client.request("GET", f"/api/v1/sessions/{sid}/turns/{t_byok_id}")[2])
                and isinstance(d, dict)
                and d.get("state") in ("TRANSCRIPT_REVIEW", "FAILED")
                else None
            ),
            timeout=30.0,
            interval=0.25,
        )
        assert td_byok["state"] == "TRANSCRIPT_REVIEW"
        assert td_byok["asrDraft"]["text"] == "T317外部BYOK语音转写。"

        # 4. Delete BYOK ASR slot + revoke voice_asr_egress -> reverts to local ASR cleanly
        sd_del = get_session(client, sid)
        client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns/{t_byok_id}/discard",
            {},
            if_match=int(sd_del["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        st_del_asr, _, _ = client.write(
            "DELETE",
            "/api/v1/me/model-connections/asr",
            if_match=int(slot_asr["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_del_asr == 204
        client.write(
            "PUT",
            "/api/v1/me/consents/voice_asr_egress",
            {"granted": False, "noticeVersion": "1.0.0"},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        st_c3, _, cap3 = client.request("GET", "/api/v1/me/model-connection/capabilities")
        assert st_c3 == 200
        vc3 = _t3_vc(cap3)
        assert _t3_pick(vc3, "activeAsrMode", "active_asr_mode") == "local"
        assert _t3_pick(vc3, "asrRequiresEgressConsent", "asr_requires_egress_consent") is False

        sd4 = get_session(client, sid)
        st_t4, _, t4 = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns",
            {"modality": "voice"},
            if_match=int(sd4["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_t4 == 202
        sd4b = get_session(client, sid)
        st_up4, _, _ = client.upload_multipart(
            f"/api/v1/sessions/{sid}/turns/{t4['turnId']}/audio",
            field_name="file",
            filename="local2.wav",
            content_type="audio/wav",
            data=spoken_wav,
            if_match=int(sd4b["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_up4 == 202
        td_local2 = ApiClient.poll_until(
            lambda: (
                d
                if (d := client.request("GET", f"/api/v1/sessions/{sid}/turns/{t4['turnId']}")[2])
                and isinstance(d, dict)
                and d.get("state") in ("TRANSCRIPT_REVIEW", "FAILED")
                else None
            ),
            timeout=45.0,
            interval=0.25,
        )
        assert td_local2["state"] == "TRANSCRIPT_REVIEW"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier3
@pytest.mark.feature("F07")
@pytest.mark.feature("F12")
@pytest.mark.feature("F15")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_local_asr")
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_controlled_mode")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t3_18_local_asr_tts_role_reply_report_and_controlled_receipt(
    pg_instance, app_server_factory
) -> None:
    """T3-18 (F7 x F12 x F15): Zero-config local ASR + local TTS opening/reply + acoustic report + controlled receipt."""
    import uuid

    db_url = pg_instance.create_database(f"t3_18_{uuid.uuid4().hex[:6]}", migrate=True, seed_mode="default")
    harness = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
    )
    client = ApiClient(harness.base_url, diag_fn=harness.diagnostics, abort_fn=harness.check_alive)
    handle, _ = register_account(client, prefix="t318")
    grant_consents(client, "training_notice", "text_egress")

    release_id = get_release_id(client, "c01")
    sess = create_session(
        client,
        "c01",
        release_id,
        modality="voice",
        controlled_mode=True,
        study_arm="intervention",
        timepoint="T0",
        form_id="form_a",
    )
    sid = str(sess["sessionId"])

    # Opening TTS
    st_tts_open, hdr_open, wav_open = client.request_raw(
        "POST",
        f"/api/v1/sessions/{sid}/tts",
        body={"source": "opening"},
        headers={"X-CSRF-Token": client.csrf(), "Accept": "audio/wav, application/json"},
    )
    assert st_tts_open == 200
    assert hdr_open.get("x-tts-provider") in {"local-windows", "mock"}
    verify_wav_bytes(wav_open, min_duration_sec=0.1, require_non_silent=True)

    # Voice turn via LocalAsrProvider
    spoken_wav = make_spoken_zh_wav()
    st_t, _, t_created = client.write(
        "POST",
        f"/api/v1/sessions/{sid}/turns",
        {"modality": "voice"},
        if_match=int(sess["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_t == 202
    tid = str(t_created["turnId"])
    sd1 = get_session(client, sid)
    st_up, _, _ = client.upload_multipart(
        f"/api/v1/sessions/{sid}/turns/{tid}/audio",
        field_name="file",
        filename="voice.wav",
        content_type="audio/wav",
        data=spoken_wav,
        if_match=int(sd1["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_up == 202
    td_rev = ApiClient.poll_until(
        lambda: (
            d
            if (d := client.request("GET", f"/api/v1/sessions/{sid}/turns/{tid}")[2])
            and isinstance(d, dict)
            and d.get("state") in ("TRANSCRIPT_REVIEW", "FAILED")
            else None
        ),
        timeout=45.0,
        interval=0.25,
    )
    assert td_rev["state"] == "TRANSCRIPT_REVIEW"

    sd2 = get_session(client, sid)
    st_cf, _, _ = client.write(
        "PUT",
        f"/api/v1/sessions/{sid}/turns/{tid}/confirm",
        {"text": C01_EIGHT_TURN_ANSWERS[0], "source": "corrected_asr"},
        if_match=int(sd2["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_cf == 202
    td_done = ApiClient.poll_until(
        lambda: (
            d
            if (d := client.request("GET", f"/api/v1/sessions/{sid}/turns/{tid}")[2])
            and isinstance(d, dict)
            and d.get("state") in ("COMPLETE", "FAILED")
            else None
        ),
        timeout=30.0,
        interval=0.25,
    )
    assert td_done["state"] == "COMPLETE"

    # Role reply TTS
    st_tts_turn, hdr_turn, wav_turn = client.request_raw(
        "POST",
        f"/api/v1/sessions/{sid}/tts",
        body={"source": "turn", "turn_id": tid},
        headers={"X-CSRF-Token": client.csrf(), "Accept": "audio/wav, application/json"},
    )
    if st_tts_turn == 422:
        st_tts_turn, hdr_turn, wav_turn = client.request_raw(
            "POST",
            f"/api/v1/sessions/{sid}/tts",
            body={"source": "turn", "turnId": tid},
            headers={"X-CSRF-Token": client.csrf(), "Accept": "audio/wav, application/json"},
        )
    assert st_tts_turn == 200
    assert hdr_turn.get("x-tts-provider") in {"local-windows", "mock"}
    verify_wav_bytes(wav_turn, min_duration_sec=0.1, require_non_silent=True)

    sd3 = get_session(client, sid)
    report = submit_and_wait_report(client, sid, revision=int(sd3["revision"]))
    assert report["state"] == "REPORT_READY"
    acoustic = (report.get("auxiliaryMetrics") or {}).get("acoustic")
    assert isinstance(acoustic, dict) and acoustic["effectiveSpeechSec"] > 0

    receipt = export_research_receipt(
        client,
        session_ids=[sid],
        study_pseudonym="P-T318-001",
        study_arm="intervention",
        timepoint="T0",
        form_id="form_a",
    )
    ok, errs = verify_receipt(receipt, forbidden_values=(handle,))
    assert ok is True, f"Controlled voice+TTS receipt verification failed: {errs}"
