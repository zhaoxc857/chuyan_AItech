"""Tier 1 Feature Coverage: F15 (Built-in Zero-Config Local ASR & Local TTS)."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest

from fixtures.app_harness import ApiClient
from fixtures.audio_fixtures import make_spoken_zh_wav, verify_wav_bytes
from fixtures.pg_harness import IsolatedPostgres
from stubs.openai_stub import OpenAIStubServer
from tier1_feature_coverage import (
    SAMPLE_TEXT_ANSWERS,
    cleanup_byok_slots,
    configure_byok_slot,
    create_session,
    get_scenario_detail,
    grant_consents,
    play_text_turn,
    register_and_consent,
    submit_and_wait_report,
)

_LOCAL_BYOK_ENV: dict[str, str] = {"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"}


def _pick_field(mapping: dict[str, Any], camel: str, snake: str) -> Any:
    if camel in mapping:
        return mapping[camel]
    return mapping.get(snake)


def _extract_voice_capabilities(payload: dict[str, Any]) -> dict[str, Any]:
    vc = _pick_field(payload, "voiceCapabilities", "voice_capabilities")
    assert isinstance(vc, dict), f"Missing voiceCapabilities/voice_capabilities in {payload}"
    return vc


def _post_tts(
    client: ApiClient,
    session_id: str,
    *,
    source: str,
    turn_id: str | None = None,
) -> tuple[int, dict[str, str], bytes, dict[str, Any] | None]:
    body: dict[str, Any] = {"source": source}
    if turn_id is not None:
        body["turn_id"] = turn_id
    st, headers, raw = client.request_raw(
        "POST",
        f"/api/v1/sessions/{session_id}/tts",
        body=body,
        headers={
            "X-CSRF-Token": client.csrf(),
            "Accept": "audio/wav, application/json",
        },
    )
    if st == 422 and turn_id is not None and "turn_id" in body:
        # Support camelCase turnId if finalized OpenAPI uses camelCase
        raw_text = raw.decode("utf-8", errors="replace")
        if "turnId" in raw_text or "Field required" in raw_text:
            body_camel = {"source": source, "turnId": turn_id}
            st, headers, raw = client.request_raw(
                "POST",
                f"/api/v1/sessions/{session_id}/tts",
                body=body_camel,
                headers={
                    "X-CSRF-Token": client.csrf(),
                    "Accept": "audio/wav, application/json",
                },
            )
    parsed: dict[str, Any] | None = None
    if "application/json" in headers.get("content-type", "").lower():
        try:
            obj = json.loads(raw.decode("utf-8", errors="replace"))
            if isinstance(obj, dict):
                parsed = obj
        except Exception:
            parsed = None
    return st, headers, raw, parsed


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_local_asr")
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t1_f15_01_capabilities_and_auto_provider_without_byok(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F15-01: Zero-config mode='auto' exposes local ASR & local TTS capabilities without BYOK."""
    db_url = pg_instance.create_database(f"f15_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f15_01", "training_notice", "text_egress")

    st, _, caps = client.request("GET", "/api/v1/me/model-connection/capabilities")
    assert st == 200 and isinstance(caps, dict), f"GET capabilities -> {st}: {caps}"
    vc = _extract_voice_capabilities(caps)

    assert _pick_field(vc, "localAsrAvailable", "local_asr_available") is True
    assert _pick_field(vc, "localAsrReady", "local_asr_ready") is True
    assert _pick_field(vc, "activeAsrMode", "active_asr_mode") == "local"
    assert _pick_field(vc, "asrRequiresEgressConsent", "asr_requires_egress_consent") is False
    assert _pick_field(vc, "localTtsAvailable", "local_tts_available") is True
    assert _pick_field(vc, "localTtsProvider", "local_tts_provider") == "local-windows"


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t1_f15_02_zero_config_local_tts_opening_and_role_reply(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F15-02: Local TTS synthesizes valid non-silent PCM WAV for session opening and completed role reply."""
    db_url = pg_instance.create_database(f"f15_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f15_02", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"], modality="voice")
    sid = str(sess["sessionId"])

    st_open, hdr_open, wav_open, _ = _post_tts(client, sid, source="opening")
    assert st_open == 200, f"POST /tts opening -> {st_open}"
    assert hdr_open.get("content-type", "").lower().startswith("audio/wav")
    assert hdr_open.get("cache-control") == "no-store"
    assert hdr_open.get("x-tts-provider") in {"local-windows", "mock"}
    meta_open = verify_wav_bytes(wav_open, min_duration_sec=0.1, require_non_silent=True)
    assert meta_open["framerate"] >= 8000

    td, _next_rev = play_text_turn(client, sid, int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
    assert td["state"] == "COMPLETE"

    st_turn, hdr_turn, wav_turn, _ = _post_tts(client, sid, source="turn", turn_id=str(td["turnId"]))
    assert st_turn == 200, f"POST /tts turn -> {st_turn}"
    assert hdr_turn.get("content-type", "").lower().startswith("audio/wav")
    assert hdr_turn.get("cache-control") == "no-store"
    assert hdr_turn.get("x-tts-provider") in {"local-windows", "mock"}
    verify_wav_bytes(wav_turn, min_duration_sec=0.1, require_non_silent=True)


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_local_asr")
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t1_f15_03_zero_config_local_asr_voice_turn_without_egress_consent(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F15-03: Zero-config local ASR transcribes voice turn without voice_asr_egress consent."""
    db_url = pg_instance.create_database(f"f15_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
    )
    client: ApiClient = api_client_factory(srv.base_url)
    # Intentionally omit voice_asr_egress consent
    register_and_consent(client, "f15_03", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"], modality="voice")
    sid = str(sess["sessionId"])

    st_t, _, created = client.write(
        "POST",
        f"/api/v1/sessions/{sid}/turns",
        {"modality": "voice"},
        if_match=int(sess["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_t == 202, f"POST voice turn -> {st_t}: {created}"
    tid = str(created["turnId"])

    _, _, sd = client.request("GET", f"/api/v1/sessions/{sid}")
    spoken_wav = make_spoken_zh_wav()
    st_up, _, up_resp = client.upload_multipart(
        f"/api/v1/sessions/{sid}/turns/{tid}/audio",
        field_name="file",
        filename="spoken_zh.wav",
        content_type="audio/wav",
        data=spoken_wav,
        if_match=int(sd["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_up == 202, f"Local ASR upload blocked or failed ({st_up}): {up_resp}"

    td = ApiClient.poll_until(
        lambda: (
            r
            if (r := client.request("GET", f"/api/v1/sessions/{sid}/turns/{tid}")[2])
            and isinstance(r, dict)
            and r.get("state") in ("TRANSCRIPT_REVIEW", "FAILED")
            else None
        ),
        timeout=45.0,
        interval=0.25,
    )
    assert td["state"] == "TRANSCRIPT_REVIEW", f"Local ASR failed: {td}"
    draft_text = str((td.get("asrDraft") or {}).get("text") or "").strip()
    assert len(draft_text) > 0, f"Empty local ASR transcript: {td}"

    _, _, sd2 = client.request("GET", f"/api/v1/sessions/{sid}")
    confirmed_text = "王经理您好，核心流程本周五前先交付试用。"
    st_conf, _, _ = client.write(
        "PUT",
        f"/api/v1/sessions/{sid}/turns/{tid}/confirm",
        {"text": confirmed_text, "source": "corrected_asr"},
        if_match=int(sd2["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_conf == 202

    done = ApiClient.poll_until(
        lambda: (
            r
            if (r := client.request("GET", f"/api/v1/sessions/{sid}/turns/{tid}")[2])
            and isinstance(r, dict)
            and r.get("state") in ("COMPLETE", "FAILED")
            else None
        ),
        timeout=30.0,
        interval=0.25,
    )
    assert done["state"] == "COMPLETE", f"Turn confirm did not complete: {done}"

    _, _, sd3 = client.request("GET", f"/api/v1/sessions/{sid}")
    report = submit_and_wait_report(client, sid, int(sd3["revision"]))
    assert report["state"] == "REPORT_READY"
    acoustic = (report.get("auxiliaryMetrics") or {}).get("acoustic")
    assert isinstance(acoustic, dict) and acoustic["effectiveSpeechSec"] > 0


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_local_asr")
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t1_f15_04_byok_asr_override_re_enables_egress_consent_and_routes_to_byok(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F15-04: Configuring BYOK ASR in mode='auto' switches active_asr_mode to 'byok' and re-enables egress consent."""
    db_url = pg_instance.create_database(f"f15_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f15_04", "training_notice", "text_egress")

    openai_stub.set_asr_mode("healthy", model="asr-byok-f15", text="BYOK转写文本已生效。")
    try:
        st_put, _, slot_resp = configure_byok_slot(
            client,
            "asr",
            protocol="audio_transcriptions",
            base_url=openai_stub.base_url,
            model_id="asr-byok-f15",
            api_key="sk-asr-f15-secret",
        )
        assert st_put == 200, f"configure asr failed: {slot_resp}"

        st_cap, _, caps = client.request("GET", "/api/v1/me/model-connection/capabilities")
        assert st_cap == 200
        vc = _extract_voice_capabilities(caps)
        assert _pick_field(vc, "activeAsrMode", "active_asr_mode") == "byok"
        assert _pick_field(vc, "asrRequiresEgressConsent", "asr_requires_egress_consent") is True

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        sid = str(sess["sessionId"])
        spoken_wav = make_spoken_zh_wav()

        st_t, _, t_created = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns",
            {"modality": "voice"},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        if st_t == 403:
            assert t_created["code"] == "CONSENT_REQUIRED"
        else:
            assert st_t == 202
            _, _, sd = client.request("GET", f"/api/v1/sessions/{sid}")
            st_up, _, err_up = client.upload_multipart(
                f"/api/v1/sessions/{sid}/turns/{t_created['turnId']}/audio",
                field_name="file",
                filename="answer.wav",
                content_type="audio/wav",
                data=spoken_wav,
                if_match=int(sd["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_up == 403 and err_up["code"] == "CONSENT_REQUIRED"

        assert [r for r in openai_stub.requests if r.path.endswith("/audio/transcriptions")] == []

        # Grant voice_asr_egress and verify routing to BYOK OpenAI stub
        grant_consents(client, "voice_asr_egress")
        _, _, sd_cur = client.request("GET", f"/api/v1/sessions/{sid}")
        if st_t == 403:
            st_t2, _, t2 = client.write(
                "POST",
                f"/api/v1/sessions/{sid}/turns",
                {"modality": "voice"},
                if_match=int(sd_cur["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_t2 == 202
            tid = str(t2["turnId"])
            _, _, sd_cur = client.request("GET", f"/api/v1/sessions/{sid}")
        else:
            tid = str(t_created["turnId"])

        st_up2, _, up2 = client.upload_multipart(
            f"/api/v1/sessions/{sid}/turns/{tid}/audio",
            field_name="file",
            filename="answer.wav",
            content_type="audio/wav",
            data=spoken_wav,
            if_match=int(sd_cur["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_up2 == 202, f"POST /audio after consent -> {st_up2}: {up2}"

        td = ApiClient.poll_until(
            lambda: (
                r
                if (r := client.request("GET", f"/api/v1/sessions/{sid}/turns/{tid}")[2])
                and isinstance(r, dict)
                and r.get("state") in ("TRANSCRIPT_REVIEW", "FAILED")
                else None
            ),
            timeout=30.0,
            interval=0.25,
        )
        assert td["state"] == "TRANSCRIPT_REVIEW"
        assert td["asrDraft"]["text"] == "BYOK转写文本已生效。"
        asr_reqs = [r for r in openai_stub.requests if r.path.endswith("/audio/transcriptions")]
        assert asr_reqs and asr_reqs[-1].model == "asr-byok-f15"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F15")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t1_f15_05_tts_rejects_unvetted_text_and_handles_unavailable(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F15-05: POST /tts enforces vetted visible role lines only and returns structured 503 when unavailable."""
    db_url = pg_instance.create_database(f"f15_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f15_05", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"], modality="voice")
    sid = str(sess["sessionId"])

    # Invalid source
    st_bad_src, _, _, _ = _post_tts(client, sid, source="arbitrary_text")
    assert st_bad_src in (400, 422)

    # source="turn" without turn_id
    st_no_tid, _, _, _ = _post_tts(client, sid, source="turn", turn_id=None)
    assert st_no_tid in (400, 422)

    # Non-existent session/turn
    st_404_sess, _, _, _ = _post_tts(client, str(uuid.uuid4()), source="opening")
    assert st_404_sess == 404
    st_404_turn, _, _, _ = _post_tts(client, sid, source="turn", turn_id=str(uuid.uuid4()))
    assert st_404_turn == 404

    # Incomplete voice turn (ASR_PENDING) has no vetted role reply
    st_vt, _, vt = client.write(
        "POST",
        f"/api/v1/sessions/{sid}/turns",
        {"modality": "voice"},
        if_match=int(sess["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_vt == 202
    st_incomp, _, _, err_incomp = _post_tts(client, sid, source="turn", turn_id=str(vt["turnId"]))
    assert st_incomp in (400, 409, 422)
    if err_incomp:
        assert err_incomp.get("code") in {"TTS_TEXT_UNAVAILABLE", "VALIDATION_FAILED", "INVALID_STATE"}

    # Unavailable TTS provider returns structured 503 ApiError while preserving visible text
    srv_unavail = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="mock",
        extra_env={"PLATFORM_PROVIDER_TTS": "mock", "PLATFORM_MOCK_TTS_FAULT": "unavailable"},
    )
    client_u: ApiClient = api_client_factory(srv_unavail.base_url)
    register_and_consent(client_u, "f15_05u", "training_notice", "text_egress")
    sess_u = create_session(client_u, "c01", detail["releaseId"], modality="voice")
    sid_u = str(sess_u["sessionId"])
    st_503, _, _, err_503 = _post_tts(client_u, sid_u, source="opening")
    assert st_503 == 503, f"Expected 503 TTS_UNAVAILABLE when TTS disabled/faulted, got {st_503}: {err_503}"
    assert isinstance(err_503, dict) and err_503.get("code") == "TTS_UNAVAILABLE", f"Expected TTS_UNAVAILABLE, got {err_503}"
    st_sess, _, sd_u = client_u.request("GET", f"/api/v1/sessions/{sid_u}")
    assert st_sess == 200 and sd_u["opening"]["roleText"]
