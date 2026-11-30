"""Tier 1 Feature Coverage: F04 (BYOK 3-Slot), F05 (ProviderResolver), F06 (OpenAI Actor/Judge), F07 (Voice/ASR)."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

import psycopg
import pytest

from fixtures.app_harness import ApiClient
from fixtures.audio_fixtures import make_speech_wav
from fixtures.pg_harness import IsolatedPostgres
from stubs.openai_stub import OpenAIStubServer
from tier1_feature_coverage import (
    SAMPLE_TEXT_ANSWERS,
    cleanup_byok_slots,
    configure_byok_slot,
    create_session,
    get_scenario_detail,
    play_text_turn,
    register_and_consent,
    submit_and_wait_report,
)


_LOCAL_BYOK_ENV: dict[str, str] = {"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"}


def _setup_byok_actor_judge(
    client: ApiClient,
    openai_stub: OpenAIStubServer,
    *,
    actor_model: str = "actor-m2",
    judge_model: str = "judge-m2",
    actor_key: str = "sk-actor-key-111",
    judge_key: str | None = None,
) -> None:
    st_a, _, data_a = configure_byok_slot(
        client,
        "actor",
        base_url=openai_stub.base_url,
        model_id=actor_model,
        api_key=actor_key,
    )
    assert st_a == 200, f"configure actor failed ({st_a}): {data_a}"

    st_j, _, data_j = configure_byok_slot(
        client,
        "judge",
        base_url=openai_stub.base_url,
        model_id=judge_model,
        api_key=judge_key,
        copy_key_from_slot=None if judge_key is not None else "actor",
    )
    assert st_j == 200, f"configure judge failed ({st_j}): {data_j}"


def _run_connection_test(client: ApiClient, slot: str, revision: int) -> dict[str, Any]:
    st, _h, data = client.write(
        "POST",
        f"/api/v1/me/model-connections/{slot}/test",
        {"revision": revision, "confirmCost": True},
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st in (200, 202) and isinstance(data, dict), f"POST /{slot}/test -> {st}: {data}"
    if st == 200:
        return data

    def _finished() -> dict[str, Any] | None:
        gs, _, gdata = client.request("GET", "/api/v1/me/model-connections")
        if gs == 200 and isinstance(gdata, dict):
            slot_obj = (gdata.get("slots") or {}).get(slot)
            if isinstance(slot_obj, dict) and slot_obj.get("testStatus") not in (None, "untested", "testing"):
                return slot_obj
        return None

    slot_obj = ApiClient.poll_until(_finished, timeout=20.0, interval=0.25)
    return {"status": slot_obj["testStatus"], "modelId": slot_obj["modelId"], "latencyMs": 0}


# ---------------------------------------------------------------------------
# F04: Multi-Slot model_connections (actor / judge / asr)
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f04_01_read_initial_3_slot_settings(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F04-01: GET /api/v1/me/model-connections returns empty 3-slot structure for new account."""
    db_url = pg_instance.create_database(f"f04_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f04_01")

    st, _h, data = client.request("GET", "/api/v1/me/model-connections")
    assert st == 200 and isinstance(data, dict)
    assert data["storageAvailable"] is True
    assert data["slots"] == {"actor": None, "judge": None, "asr": None}


@pytest.mark.tier1
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f04_02_configure_distinct_actor_judge_asr_slots(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F04-02: PUT /me/model-connections/{slot} configures independent actor, judge, and asr slots without echoing apiKey."""
    db_url = pg_instance.create_database(f"f04_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f04_02")

    specs = [
        ("actor", "chat_completions", "actor-m2", "sk-actor-secret-123"),
        ("judge", "chat_completions", "judge-m2", "sk-judge-secret-456"),
        ("asr", "audio_transcriptions", "asr-m2", "sk-asr-secret-789"),
    ]
    try:
        for slot, protocol, model_id, secret in specs:
            st, _h, body = configure_byok_slot(
                client,
                slot,
                protocol=protocol,
                base_url=openai_stub.base_url,
                model_id=model_id,
                api_key=secret,
                revision=0,
            )
            assert st == 200 and isinstance(body, dict), f"PUT /{slot} -> {st}: {body}"
            assert body["slot"] == slot
            assert body["protocol"] == protocol
            assert body["modelId"] == model_id
            assert body["hasKey"] is True
            assert body["testStatus"] == "untested"
            assert body["revision"] == 1
            raw = json.dumps(body, ensure_ascii=False)
            assert secret not in raw

        gst, _gh, settings = client.request("GET", "/api/v1/me/model-connections")
        assert gst == 200 and isinstance(settings, dict)
        slots = settings["slots"]
        assert slots["actor"]["modelId"] == "actor-m2"
        assert slots["judge"]["modelId"] == "judge-m2"
        assert slots["asr"]["modelId"] == "asr-m2"
        settings_raw = json.dumps(settings, ensure_ascii=False)
        for _slot, _proto, _mid, secret in specs:
            assert secret not in settings_raw
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f04_03_share_api_key_via_copy_key_from_slot(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F04-03: PUT .../judge with copyKeyFromSlot='actor' shares the API key on matching baseUrl."""
    db_url = pg_instance.create_database(f"f04_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f04_03")
    openai_stub.set_probe_mode("healthy")

    try:
        st_a, _, _ = configure_byok_slot(
            client,
            "actor",
            base_url=openai_stub.base_url,
            model_id="actor-m2",
            api_key="sk-shared-key-999",
            revision=0,
        )
        assert st_a == 200

        st_j, _, judge_conn = configure_byok_slot(
            client,
            "judge",
            base_url=openai_stub.base_url,
            model_id="judge-m2",
            copy_key_from_slot="actor",
            revision=0,
        )
        assert st_j == 200 and isinstance(judge_conn, dict)
        assert judge_conn["hasKey"] is True
        assert judge_conn["modelId"] == "judge-m2"
        assert judge_conn["revision"] == 1
        assert "sk-shared-key-999" not in json.dumps(judge_conn, ensure_ascii=False)

        res = _run_connection_test(client, "judge", int(judge_conn["revision"]))
        assert res["status"] == "connected"
        assert openai_stub.requests[-1].authorization == "Bearer sk-shared-key-999"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f04_04_active_connection_test_against_stub(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F04-04: POST /me/model-connections/actor/test succeeds against local OpenAI stub and updates testStatus."""
    db_url = pg_instance.create_database(f"f04_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f04_04")
    openai_stub.set_probe_mode("healthy")

    try:
        st, _, conn = configure_byok_slot(
            client,
            "actor",
            base_url=openai_stub.base_url,
            model_id="actor-m2",
            api_key="sk-probe-123",
            revision=0,
        )
        assert st == 200
        test_res = _run_connection_test(client, "actor", int(conn["revision"]))
        assert test_res["status"] == "connected"
        assert test_res["modelId"] == "actor-m2"
        assert int(test_res.get("latencyMs", 0)) >= 0
        assert any(req.authorization == "Bearer sk-probe-123" for req in openai_stub.requests)

        gst, _, settings = client.request("GET", "/api/v1/me/model-connections")
        assert gst == 200
        assert settings["slots"]["actor"]["testStatus"] == "connected"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f04_05_delete_single_slot_preserves_others(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F04-05: DELETE /me/model-connections/asr removes only the asr slot while preserving actor and judge."""
    db_url = pg_instance.create_database(f"f04_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f04_05")

    try:
        configure_byok_slot(client, "actor", base_url=openai_stub.base_url, model_id="actor-m2", api_key="sk-actor-111")
        configure_byok_slot(client, "judge", base_url=openai_stub.base_url, model_id="judge-m2", copy_key_from_slot="actor")
        st_asr, _, asr_conn = configure_byok_slot(
            client,
            "asr",
            protocol="audio_transcriptions",
            base_url=openai_stub.base_url,
            model_id="asr-m2",
            api_key="sk-asr-222",
        )
        assert st_asr == 200

        dst, _, _ = client.write(
            "DELETE",
            "/api/v1/me/model-connections/asr",
            if_match=int(asr_conn["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert dst == 204

        gst, _, settings = client.request("GET", "/api/v1/me/model-connections")
        assert gst == 200
        assert settings["slots"]["asr"] is None
        assert settings["slots"]["actor"] is not None and settings["slots"]["actor"]["hasKey"] is True
        assert settings["slots"]["judge"] is not None and settings["slots"]["judge"]["hasKey"] is True
    finally:
        cleanup_byok_slots(client)


# ---------------------------------------------------------------------------
# F05: Runtime ProviderResolver & Decouple mock-poc-01
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f05_01_non_mock_provider_mode_boots_cleanly(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F05-01: API and Worker boot cleanly without RuntimeError when PLATFORM_PROVIDER_MODE='http'."""
    db_url = pg_instance.create_database(f"f05_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="http",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    s1, _, _ = client.request("GET", "/healthz")
    s2, _, _ = client.request("GET", "/readyz")
    assert s1 == 200 and s2 == 200
    logs = srv.read_logs()
    assert "RuntimeError" not in logs
    assert "尚未实现" not in logs


@pytest.mark.tier1
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f05_02_mock_poc_01_pack_dispatches_to_byok_runtime_provider(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F05-02: Session on mock-poc-01 pack dispatches Actor and Judge to runtime BYOK stub without provider_profile_mismatch."""
    db_url = pg_instance.create_database(f"f05_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f05_02", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-runtime-m2")
    openai_stub.set_judge_mode("healthy", model="judge-runtime-m2", default_level=4)

    try:
        _setup_byok_actor_judge(
            client,
            openai_stub,
            actor_model="actor-runtime-m2",
            judge_model="judge-runtime-m2",
            actor_key="sk-runtime-key-111",
        )
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        report = submit_and_wait_report(client, sess["sessionId"], rev)

        assert report["state"] == "REPORT_READY"
        assert any(r.model == "actor-runtime-m2" for r in openai_stub.requests)
        assert any(r.model == "judge-runtime-m2" for r in openai_stub.requests)
        assert report["generatedBy"]["actorModelId"] == "actor-runtime-m2"
        assert report["generatedBy"]["judgeModelId"] == "judge-runtime-m2"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f05_03_account_without_byok_falls_back_to_mock_when_mock_mode(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F05-03: Account without BYOK slots runs text practice in local mock mode cleanly."""
    db_url = pg_instance.create_database(f"f05_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="mock",
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f05_03", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"])
    turn_detail, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
    assert turn_detail["roleMode"] == "model"

    report = submit_and_wait_report(client, sess["sessionId"], rev)
    assert report["state"] == "REPORT_READY"
    assert report["comparisonKey"]["providerProfileId"] == "mock-poc-01"
    assert openai_stub.requests == []


@pytest.mark.tier1
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f05_04_byok_mutation_after_submit_preserves_frozen_snapshot(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F05-04: Changing judge BYOK slot after submit does not corrupt or mix in-flight snapshot identity."""
    db_url = pg_instance.create_database(f"f05_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f05_04", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-v1", delay_sec=0.0)
    openai_stub.set_judge_mode(
        "healthy",
        model="judge-v1",
        queue=[
            {"mode": "healthy", "default_level": 4, "delay_sec": 2.0},
            {"mode": "healthy", "default_level": 4, "delay_sec": 0.0},
        ],
    )

    try:
        _setup_byok_actor_judge(
            client,
            openai_stub,
            actor_model="actor-v1",
            judge_model="judge-v1",
            actor_key="sk-freeze-key-111",
        )
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])

        st, _, _ = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/submit",
            {},
            if_match=rev,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st == 202

        ApiClient.poll_until(
            lambda: any(r.model == "judge-v1" for r in openai_stub.requests),
            timeout=20.0,
            interval=0.1,
        )
        # Mutate actor slot while judge scoring is in-flight: frozen snapshot retains actor-v1
        ust_a, _, _ = configure_byok_slot(
            client,
            "actor",
            base_url=openai_stub.base_url,
            model_id="actor-v2",
            api_key="sk-freeze-key-111",
            revision=1,
        )
        assert ust_a == 200

        ApiClient.poll_until(
            lambda: (
                client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")[2].get("state") == "REPORT_READY"
            ),
            timeout=45.0,
            interval=0.25,
        )
        # Mutate judge slot after report publication: frozen snapshot report retains judge-v1
        ust_j, _, _ = configure_byok_slot(
            client,
            "judge",
            base_url=openai_stub.base_url,
            model_id="judge-v2",
            copy_key_from_slot="actor",
            revision=1,
        )
        assert ust_j == 200

        rs, _, report = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")
        assert rs == 200
        assert report["generatedBy"]["actorModelId"] == "actor-v1"
        assert report["generatedBy"]["judgeModelId"] == "judge-v1"
        assert not any(r.model == "judge-v2" for r in openai_stub.requests)
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f05_05_multi_account_provider_isolation(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F05-05: Concurrent accounts with distinct BYOK modelIds and API keys remain strictly isolated."""
    db_url = pg_instance.create_database(f"f05_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client_a: ApiClient = api_client_factory(srv.base_url)
    client_b: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client_a, "f05_05a", "training_notice", "text_egress")
    register_and_consent(client_b, "f05_05b", "training_notice", "text_egress")

    try:
        _setup_byok_actor_judge(
            client_a,
            openai_stub,
            actor_model="actor-a",
            judge_model="judge-a",
            actor_key="sk-acct-a-111",
        )
        _setup_byok_actor_judge(
            client_b,
            openai_stub,
            actor_model="actor-b",
            judge_model="judge-b",
            actor_key="sk-acct-b-222",
        )
        detail = get_scenario_detail(client_a, "c01")

        sess_a = create_session(client_a, "c01", detail["releaseId"])
        sess_b = create_session(client_b, "c01", detail["releaseId"])

        _, rev_a = play_text_turn(client_a, sess_a["sessionId"], int(sess_a["revision"]), SAMPLE_TEXT_ANSWERS[0])
        _, rev_b = play_text_turn(client_b, sess_b["sessionId"], int(sess_b["revision"]), SAMPLE_TEXT_ANSWERS[1])

        report_a = submit_and_wait_report(client_a, sess_a["sessionId"], rev_a)
        report_b = submit_and_wait_report(client_b, sess_b["sessionId"], rev_b)

        assert report_a["generatedBy"]["actorModelId"] == "actor-a"
        assert report_a["generatedBy"]["judgeModelId"] == "judge-a"
        assert report_b["generatedBy"]["actorModelId"] == "actor-b"
        assert report_b["generatedBy"]["judgeModelId"] == "judge-b"

        judge_a_reqs = [r for r in openai_stub.requests if r.model == "judge-a"]
        judge_b_reqs = [r for r in openai_stub.requests if r.model == "judge-b"]
        assert judge_a_reqs and all(r.authorization == "Bearer sk-acct-a-111" for r in judge_a_reqs)
        assert judge_b_reqs and all(r.authorization == "Bearer sk-acct-b-222" for r in judge_b_reqs)
    finally:
        cleanup_byok_slots(client_a)
        cleanup_byok_slots(client_b)


# ---------------------------------------------------------------------------
# F06: Real OpenAI-Compatible ActorProvider & JudgeProvider
# ---------------------------------------------------------------------------


@pytest.mark.tier1
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f06_01_openai_stub_actor_conversation_and_isolation(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F06-01: OpenAIActorProvider completes turn from stub JSON reply without sending hiddenReferences."""
    db_url = pg_instance.create_database(f"f06_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f06_01", "training_notice", "text_egress")

    custom_reply = "请具体说明您目前核实到哪些环节影响了验收？"
    openai_stub.set_actor_mode(
        "healthy",
        model="actor-f06",
        custom_reply=custom_reply,
        probe_key="probe.impact.scope",
    )

    try:
        _setup_byok_actor_judge(client, openai_stub, actor_model="actor-f06", judge_model="judge-f06")
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        turn_detail, _ = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])

        assert turn_detail["state"] == "COMPLETE"
        assert turn_detail["roleMode"] == "model"
        role_utt = next(u for u in turn_detail["utterances"] if u["role"] == "role")
        assert role_utt["text"] == custom_reply

        actor_reqs = [r for r in openai_stub.requests if r.model == "actor-f06"]
        assert actor_reqs
        actor_payload = json.dumps(actor_reqs[-1].json_body, ensure_ascii=False)
        for leak_token in ("hiddenReferences", "ref.remedy-completeness", "D6.2 的 5 分锚点"):
            assert leak_token not in actor_payload
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f06_02_openai_judge_dual_sampling_within_tolerance(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F06-02: OpenAIJudgeProvider dual sampling with delta=1 takes primary level and reports within_tolerance."""
    db_url = pg_instance.create_database(f"f06_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f06_02", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f06")
    openai_stub.set_judge_mode(
        "healthy",
        model="judge-f06",
        queue=[{"mode": "healthy", "default_level": 4}, {"mode": "healthy", "default_level": 3}],
    )

    try:
        _setup_byok_actor_judge(client, openai_stub, actor_model="actor-f06", judge_model="judge-f06")
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        report = submit_and_wait_report(client, sess["sessionId"], rev)

        judge_reqs = [r for r in openai_stub.requests if r.model == "judge-f06"]
        assert len(judge_reqs) == 2
        assert report["quality"] == "complete"
        assert report["generatedBy"]["samples"] == 2
        for crit in report["criteria"]:
            assert crit["status"] == "observed"
            assert crit["level"] == 4
            if "stability" in crit:
                assert crit["stability"]["primaryLevel"] == 4
                assert crit["stability"]["resampleLevel"] == 3
                assert crit["stability"]["delta"] == 1
                assert crit["stability"]["agreement"] == "within_tolerance"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f06_03_openai_judge_tie_breaker_adjudication(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F06-03: Primary=5, Resample=2 (delta=3) triggers third adjudication sample=4 and resolves deterministically."""
    db_url = pg_instance.create_database(f"f06_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f06_03", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f06")
    openai_stub.set_judge_mode(
        "healthy",
        model="judge-f06",
        queue=[
            {"mode": "healthy", "default_level": 5},
            {"mode": "healthy", "default_level": 2},
            {"mode": "healthy", "default_level": 4},
        ],
    )

    try:
        _setup_byok_actor_judge(client, openai_stub, actor_model="actor-f06", judge_model="judge-f06")
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        report = submit_and_wait_report(client, sess["sessionId"], rev)

        judge_reqs = [r for r in openai_stub.requests if r.model == "judge-f06"]
        assert len(judge_reqs) == 3
        assert report["quality"] == "complete"
        assert report["generatedBy"]["samples"] == 3
        for crit in report["criteria"]:
            assert crit["status"] == "observed"
            assert crit["level"] == 5
            if "stability" in crit:
                assert crit["stability"]["agreement"] == "within_tolerance"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f06_04_unicode_code_point_evidence_offsets(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F06-04: Evidence verification computes exact Unicode code-point [startCp, endCp) offsets for CJK + emoji text."""
    db_url = pg_instance.create_database(f"f06_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f06_04", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f06")
    openai_stub.set_judge_mode("healthy", model="judge-f06", default_level=4)

    emoji_answer = "⚠️ 核心接口联调延期两天，预计周五交付可用核心流程🚀，周三前每日十六点同步进展。"
    try:
        _setup_byok_actor_judge(client, openai_stub, actor_model="actor-f06", judge_model="judge-f06")
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        turn_detail, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), emoji_answer)
        report = submit_and_wait_report(client, sess["sessionId"], rev)

        seg_lookup: dict[tuple[str, str], str] = {}
        for utt in turn_detail["utterances"]:
            for seg in utt.get("segments") or []:
                seg_lookup[(utt["utteranceId"], seg["segmentId"])] = seg["text"]

        for crit in report["criteria"]:
            ev = crit["evidence"][0]
            seg_text = seg_lookup[(ev["utteranceId"], ev["segmentId"])]
            assert 0 <= ev["startCp"] < ev["endCp"] <= len(seg_text)
            assert seg_text[ev["startCp"] : ev["endCp"]] == ev["quote"]
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f06_05_deterministic_rule_aggregation_formula(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F06-05: Rule aggregation matches 25 * (weighted_mean - 1) for mixed levels and weighted overallScore."""
    db_url = pg_instance.create_database(f"f06_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f06_05", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f06")
    openai_stub.set_judge_mode(
        "healthy",
        model="judge-f06",
        default_level=4,
        level_overrides={
            "D1.1": 5,
            "D1.2": 3,
            "D2.2": 4,
            "D3.1": 4,
            "D3.2": 4,
            "D4.2": 4,
            "D4.3": 4,
            "D5.1": 4,
            "D6.1": 4,
            "D6.2": 4,
            "D6.3": 4,
        },
    )

    try:
        _setup_byok_actor_judge(client, openai_stub, actor_model="actor-f06", judge_model="judge-f06")
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        report = submit_and_wait_report(client, sess["sessionId"], rev)

        dims = {d["code"]: d for d in report["dimensions"]}
        assert dims["D1"]["score"] == pytest.approx(75.0)
        for code in ("D2", "D3", "D4", "D5", "D6"):
            assert dims[code]["score"] == pytest.approx(75.0)
        assert report["overallScore"] == pytest.approx(75.0)
        assert report["overallScoreDisplay"] == "75.0"
    finally:
        cleanup_byok_slots(client)


# ---------------------------------------------------------------------------
# F07: /turns/{id}/audio, OpenAI ASR, Confirmation & Acoustic Metrics
# ---------------------------------------------------------------------------


def _setup_byok_voice_slots(
    client: ApiClient,
    openai_stub: OpenAIStubServer,
    *,
    actor_model: str = "actor-f07",
    judge_model: str = "judge-f07",
    asr_model: str = "asr-f07",
) -> None:
    _setup_byok_actor_judge(client, openai_stub, actor_model=actor_model, judge_model=judge_model)
    st_asr, _, data_asr = configure_byok_slot(
        client,
        "asr",
        protocol="audio_transcriptions",
        base_url=openai_stub.base_url,
        model_id=asr_model,
        copy_key_from_slot="actor",
    )
    assert st_asr == 200, f"configure asr failed ({st_asr}): {data_asr}"


def _create_voice_turn_and_upload(
    client: ApiClient,
    session_id: str,
    revision: int,
    wav_bytes: bytes,
) -> tuple[dict[str, Any], int]:
    st, _, created = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "voice"},
        if_match=revision,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st == 202 and isinstance(created, dict), f"POST voice turn -> {st}: {created}"
    turn_id = str(created["turnId"])

    ss, _, sd = client.request("GET", f"/api/v1/sessions/{session_id}")
    assert ss == 200
    cur_rev = int(sd["revision"])

    ast, _, aud = client.upload_multipart(
        f"/api/v1/sessions/{session_id}/turns/{turn_id}/audio",
        field_name="file",
        filename="answer.wav",
        content_type="audio/wav",
        data=wav_bytes,
        if_match=cur_rev,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert ast == 202, f"POST /audio -> {ast}: {aud}"

    def _review_ready() -> dict[str, Any] | None:
        gs, _, td = client.request("GET", f"/api/v1/sessions/{session_id}/turns/{turn_id}")
        if gs == 200 and isinstance(td, dict) and td.get("state") in ("TRANSCRIPT_REVIEW", "FAILED"):
            return td
        return None

    td = ApiClient.poll_until(_review_ready, timeout=30.0, interval=0.25)
    assert td["state"] == "TRANSCRIPT_REVIEW", f"Expected TRANSCRIPT_REVIEW, got {td}"

    ss2, _, sd2 = client.request("GET", f"/api/v1/sessions/{session_id}")
    assert ss2 == 200
    return td, int(sd2["revision"])


@pytest.mark.tier1
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f07_01_voice_turn_audio_upload_to_transcript_review(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F07-01: Voice turn creation + WAV upload calls /v1/audio/transcriptions and transitions to TRANSCRIPT_REVIEW."""
    db_url = pg_instance.create_database(f"f07_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f07_01", "training_notice", "text_egress", "voice_asr_egress")

    transcript = "王经理您好，周五前先交付核心流程，完整验收下周三完成。"
    openai_stub.set_actor_mode("healthy", model="actor-f07")
    openai_stub.set_judge_mode("healthy", model="judge-f07")
    openai_stub.set_asr_mode("healthy", model="asr-f07", text=transcript)

    try:
        _setup_byok_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        wav = make_speech_wav(speech_sec=3.0, pause_count=2, pause_sec=0.6)
        turn_detail, _ = _create_voice_turn_and_upload(client, sess["sessionId"], int(sess["revision"]), wav)

        assert turn_detail["state"] == "TRANSCRIPT_REVIEW"
        assert turn_detail["asrDraft"]["text"] == transcript
        assert turn_detail["asrDraft"]["editable"] is True
        asr_reqs = [r for r in openai_stub.requests if r.path.endswith("/audio/transcriptions")]
        assert asr_reqs and asr_reqs[-1].model == "asr-f07"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f07_02_confirm_asr_draft_corrected_asr_triggers_actor(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F07-02: Confirming ASR draft with corrected_asr transitions turn to COMPLETE with edited text."""
    db_url = pg_instance.create_database(f"f07_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f07_02", "training_notice", "text_egress", "voice_asr_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f07")
    openai_stub.set_judge_mode("healthy", model="judge-f07")
    openai_stub.set_asr_mode("healthy", model="asr-f07", text="王经理您好，周五前先交付核心流程。")

    edited_text = "王经理您好，已核实周五前先上线核心流程，完整试用顺延至下周三验收。"
    try:
        _setup_byok_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        wav = make_speech_wav(speech_sec=3.0, pause_count=1, pause_sec=0.5)
        td, rev = _create_voice_turn_and_upload(client, sess["sessionId"], int(sess["revision"]), wav)

        cst, _, _ = client.write(
            "PUT",
            f"/api/v1/sessions/{sess['sessionId']}/turns/{td['turnId']}/confirm",
            {"text": edited_text, "source": "corrected_asr"},
            if_match=rev,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert cst == 202

        def _turn_complete() -> dict[str, Any] | None:
            gs, _, r = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/turns/{td['turnId']}")
            if gs == 200 and isinstance(r, dict) and r.get("state") == "COMPLETE":
                return r
            return None

        done = ApiClient.poll_until(_turn_complete, timeout=30.0, interval=0.25)
        student_utt = next(u for u in done["utterances"] if u["role"] == "student")
        assert student_utt["confirmed"] is True
        assert student_utt["source"] == "corrected_asr"
        assert student_utt["text"] == edited_text
        assert any(u["role"] == "role" for u in done["utterances"])
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f07_03_acoustic_metrics_computed_and_separated_from_6dim(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F07-03: Acoustic metrics populate auxiliaryMetrics.acoustic without altering 6-dim or overallScore."""
    db_url = pg_instance.create_database(f"f07_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f07_03", "training_notice", "text_egress", "voice_asr_egress")

    confirmed_text = "嗯，那个，王经理您好，核心接口延期两天，预计周五前先交付核心流程，下周三完整验收。"
    openai_stub.set_actor_mode("healthy", model="actor-f07")
    openai_stub.set_judge_mode("healthy", model="judge-f07", default_level=4)
    openai_stub.set_asr_mode("healthy", model="asr-f07", text=confirmed_text)

    try:
        _setup_byok_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")

        # Session A: voice
        sess_v = create_session(client, "c01", detail["releaseId"], modality="voice")
        wav = make_speech_wav(speech_sec=8.0, pause_count=2, pause_sec=0.8)
        td_v, rev_v = _create_voice_turn_and_upload(client, sess_v["sessionId"], int(sess_v["revision"]), wav)
        cst, _, _ = client.write(
            "PUT",
            f"/api/v1/sessions/{sess_v['sessionId']}/turns/{td_v['turnId']}/confirm",
            {"text": confirmed_text, "source": "corrected_asr"},
            if_match=rev_v,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert cst == 202
        ApiClient.poll_until(
            lambda: client.request("GET", f"/api/v1/sessions/{sess_v['sessionId']}/turns/{td_v['turnId']}")[2].get("state") == "COMPLETE",
            timeout=30.0,
            interval=0.25,
        )
        sv, _, sd_v = client.request("GET", f"/api/v1/sessions/{sess_v['sessionId']}")
        assert sv == 200
        report_voice = submit_and_wait_report(client, sess_v["sessionId"], int(sd_v["revision"]))

        # Session B: text with identical confirmed text
        sess_t = create_session(client, "c01", detail["releaseId"], modality="text")
        _, rev_t = play_text_turn(client, sess_t["sessionId"], int(sess_t["revision"]), confirmed_text)
        report_text = submit_and_wait_report(client, sess_t["sessionId"], rev_t)

        acoustic = (report_voice.get("auxiliaryMetrics") or {}).get("acoustic")
        assert isinstance(acoustic, dict)
        assert acoustic["speechRateCharsPerMin"] > 0
        assert acoustic["pauseCount"] >= 2
        assert acoustic["fillerWordCount"] >= 2
        assert acoustic["effectiveSpeechSec"] > 0

        assert report_voice["overallScore"] == report_text["overallScore"]
        assert [d["score"] for d in report_voice["dimensions"]] == [d["score"] for d in report_text["dimensions"]]
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f07_04_discard_transcript_review_and_continue_text(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T1-F07-04: Discarding a TRANSCRIPT_REVIEW voice turn releases pending lock and lets text turn succeed."""
    db_url = pg_instance.create_database(f"f07_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env=_LOCAL_BYOK_ENV,
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f07_04", "training_notice", "text_egress", "voice_asr_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f07")
    openai_stub.set_judge_mode("healthy", model="judge-f07")
    openai_stub.set_asr_mode("healthy", model="asr-f07", text="临时草稿文本")

    try:
        _setup_byok_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        wav = make_speech_wav(speech_sec=2.0, pause_count=1, pause_sec=0.4)
        td, rev = _create_voice_turn_and_upload(client, sess["sessionId"], int(sess["revision"]), wav)

        dst, _, _ = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/turns/{td['turnId']}/discard",
            {},
            if_match=rev,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert dst == 204
        gs, _, discarded_td = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/turns/{td['turnId']}")
        assert gs == 200 and discarded_td["state"] == "DISCARDED"

        ss, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
        assert ss == 200
        _, next_rev = play_text_turn(client, sess["sessionId"], int(sd["revision"]), SAMPLE_TEXT_ANSWERS[0])
        report = submit_and_wait_report(client, sess["sessionId"], next_rev)
        assert report["state"] == "REPORT_READY"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier1
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t1_f07_05_audio_staging_purged_after_asr_processing(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
    tmp_path: Path,
) -> None:
    """T1-F07-05: Raw uploaded audio staging bytes are purged after ASR transcription and purge job execution."""
    staging_dir = tmp_path / "audio_staging"
    staging_dir.mkdir(parents=True, exist_ok=True)
    db_url = pg_instance.create_database(f"f07_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={**_LOCAL_BYOK_ENV, "PLATFORM_AUDIO_STAGING_DIR": str(staging_dir)},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_and_consent(client, "f07_05", "training_notice", "text_egress", "voice_asr_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f07")
    openai_stub.set_judge_mode("healthy", model="judge-f07")
    openai_stub.set_asr_mode("healthy", model="asr-f07", text="王经理您好，周五前先交付核心流程。")

    try:
        _setup_byok_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        wav = make_speech_wav(speech_sec=2.0, pause_count=1, pause_sec=0.4)
        td, _ = _create_voice_turn_and_upload(client, sess["sessionId"], int(sess["revision"]), wav)
        assert td["state"] == "TRANSCRIPT_REVIEW"

        conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")

        def _audio_purged() -> bool:
            with psycopg.connect(conn_url) as conn:
                row = conn.execute(
                    "SELECT status, storage_key FROM audio_staging WHERE turn_id = %s",
                    (td["turnId"],),
                ).fetchone()
                if row is None:
                    return False
                status_val, storage_key = str(row[0]), str(row[1] or "")
                disk_files = [p for p in staging_dir.rglob("*") if p.is_file()]
                key_path = Path(storage_key) if storage_key else None
                key_missing = True if key_path is None else not key_path.exists()
                return status_val in ("purged", "processed") and not disk_files and key_missing

        assert ApiClient.poll_until(_audio_purged, timeout=30.0, interval=0.25)
    finally:
        cleanup_byok_slots(client)
