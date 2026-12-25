"""Tier 2 Boundary & Corner Cases: F04 (BYOK Multi-Slot), F05 (ProviderResolver), F06 (OpenAI Providers), F07 (Voice/ASR)."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psycopg
import pytest

from fixtures.app_harness import ApiClient
from fixtures.audio_fixtures import (
    make_corrupt_mp3,
    make_corrupt_wav,
    make_empty_audio,
    make_long_wav,
    make_oversized_wav,
    make_silence_wav,
    make_speech_wav,
    make_spoken_zh_wav,
    make_spoofed_audio,
)
from fixtures.pg_harness import IsolatedPostgres
from stubs.openai_stub import OpenAIStubServer
from tier2_boundary_corner import (
    SAMPLE_TEXT_ANSWERS,
    cleanup_byok_slots,
    create_session,
    get_scenario_detail,
    play_text_turn,
    poll_session_state,
    poll_turn_state,
    put_byok_slot,
    register_with_consents,
    submit_and_poll_report,
)

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _setup_actor_judge(
    client: ApiClient,
    openai_stub: OpenAIStubServer,
    *,
    actor_model: str = "actor-t2",
    judge_model: str = "judge-t2",
    api_key: str = "sk-t2-shared-123456",
    base_url: str | None = None,
) -> None:
    target_url = base_url or openai_stub.base_url
    st_a, _, data_a = put_byok_slot(
        client,
        "actor",
        base_url=target_url,
        model_id=actor_model,
        api_key=api_key,
    )
    assert st_a == 200, f"PUT actor failed ({st_a}): {data_a}"
    st_j, _, data_j = put_byok_slot(
        client,
        "judge",
        base_url=target_url,
        model_id=judge_model,
        copy_key_from_slot="actor",
    )
    assert st_j == 200, f"PUT judge failed ({st_j}): {data_j}"


class _GatedOpenAIProxy:
    """Deterministic HTTP gate proxy that pauses a matching model request in-flight before forwarding."""

    def __init__(self, stub_base_url: str, *, gate_model: str) -> None:
        self._upstream_origin = stub_base_url.removesuffix("/v1").rstrip("/")
        self._gate_model = gate_model
        self.arrived = threading.Event()
        self.release = threading.Event()
        self._gate_lock = threading.Lock()
        self._gated_once = False
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}/v1"

    def __enter__(self) -> _GatedOpenAIProxy:
        outer = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, format: str, *args: Any) -> None:
                return

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                try:
                    parsed = json.loads(raw.decode("utf-8")) if raw else {}
                except Exception:
                    parsed = {}

                should_gate = False
                if isinstance(parsed, dict) and parsed.get("model") == outer._gate_model:
                    with outer._gate_lock:
                        if not outer._gated_once:
                            outer._gated_once = True
                            should_gate = True
                if should_gate:
                    outer.arrived.set()
                    outer.release.wait(timeout=15.0)

                fwd_headers = {
                    k: v
                    for k, v in self.headers.items()
                    if k.lower() not in {"host", "content-length", "connection"}
                }
                req = urllib.request.Request(
                    f"{outer._upstream_origin}{self.path}",
                    data=raw,
                    headers=fwd_headers,
                    method="POST",
                )
                try:
                    with _NO_PROXY_OPENER.open(req, timeout=20.0) as resp:
                        resp_body = resp.read()
                        status = resp.status
                        ctype = resp.headers.get("Content-Type", "application/json")
                except urllib.error.HTTPError as exc:
                    resp_body = exc.read()
                    status = exc.code
                    ctype = exc.headers.get("Content-Type", "application/json")
                except urllib.error.URLError as exc:
                    resp_body = json.dumps(
                        {"error": {"message": f"Upstream unreachable: {exc.reason}"}},
                        ensure_ascii=False,
                    ).encode("utf-8")
                    status = 502
                    ctype = "application/json"

                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(resp_body)))
                self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(resp_body)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.release.set()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=3.0)


def _setup_voice_slots(
    client: ApiClient,
    openai_stub: OpenAIStubServer,
    *,
    actor_model: str = "actor-f07-t2",
    judge_model: str = "judge-f07-t2",
    asr_model: str = "asr-f07-t2",
) -> None:
    _setup_actor_judge(client, openai_stub, actor_model=actor_model, judge_model=judge_model)
    st_asr, _, data_asr = put_byok_slot(
        client,
        "asr",
        protocol="audio_transcriptions",
        base_url=openai_stub.base_url,
        model_id=asr_model,
        copy_key_from_slot="actor",
    )
    assert st_asr == 200, f"PUT asr failed ({st_asr}): {data_asr}"


# ---------------------------------------------------------------------------
# F04: Multi-Slot model_connections (actor / judge / asr) (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f04_01_ssrf_and_invalid_urls_rejected(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F04-01: Production SSRF guards reject http://, private/loopback IPs, .localhost, and /chat/completions suffix."""
    db_url = pg_instance.create_database(f"t2_f04_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    # stub_base_url=None and no PLATFORM_ALLOW_LOCAL_PROVIDER_URLS -> production SSRF rules enforced
    srv = app_server_factory().start_api_worker(database_url=db_url, stub_base_url=None, provider_mode="byok")
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0401")

    bad_urls = (
        "http://api.example.com/v1",
        "https://127.0.0.1/v1",
        "https://10.0.0.1/v1",
        "https://localhost/v1",
        "https://api.example.com/v1/chat/completions",
    )
    for bad_url in bad_urls:
        st, _, err = put_byok_slot(
            client,
            "actor",
            base_url=bad_url,
            model_id="gpt-4o",
            api_key="sk-test-12345678",
            revision=0,
        )
        assert st == 422 and isinstance(err, dict), f"URL {bad_url!r} returned {st}: {err}"
        assert err["code"] == "VALIDATION_FAILED"

    gst, _, settings = client.request("GET", "/api/v1/me/model-connections")
    assert gst == 200
    assert settings["slots"]["actor"] is None


@pytest.mark.tier2
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f04_02_baseurl_change_without_apikey_rejected(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F04-02: Changing baseUrl on an existing BYOK slot without re-entering apiKey fails 422 without outbound calls."""
    db_url = pg_instance.create_database(f"t2_f04_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0402")

    try:
        st1, _, saved = put_byok_slot(
            client,
            "actor",
            base_url="https://provider-a.example.com/v1",
            model_id="m1",
            api_key="sk-orig-12345678",
            revision=0,
        )
        assert st1 == 200 and saved["revision"] == 1

        st2, _, err2 = put_byok_slot(
            client,
            "actor",
            base_url="https://provider-b.example.com/v1",
            model_id="m1",
            api_key=None,
            revision=1,
        )
        assert st2 == 422 and isinstance(err2, dict)
        assert err2["code"] == "VALIDATION_FAILED"
        assert openai_stub.requests == []

        gst, _, settings = client.request("GET", "/api/v1/me/model-connections")
        assert gst == 200
        assert settings["slots"]["actor"]["baseUrl"] == "https://provider-a.example.com/v1"
        assert settings["slots"]["actor"]["revision"] == 1
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f04_03_guest_and_proxy_headers_rejected(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F04-03: Guest principals and requests carrying proxy forwarding headers are rejected 403 FORBIDDEN."""
    db_url = pg_instance.create_database(f"t2_f04_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(database_url=db_url, provider_mode="mock")

    guest_client: ApiClient = api_client_factory(srv.base_url)
    gst, _, _ = guest_client.guest()
    assert gst in (200, 201)
    s1, _, e1 = guest_client.request("GET", "/api/v1/me/model-connections")
    assert s1 == 403 and e1["code"] == "FORBIDDEN"
    s2, _, e2 = guest_client.write(
        "PUT",
        "/api/v1/me/model-connections/actor",
        {
            "protocol": "chat_completions",
            "baseUrl": "https://api.example.com/v1",
            "modelId": "m1",
            "apiKey": "sk-guest-12345678",
            "revision": 0,
        },
        idempotency_key=guest_client.new_key(),
        csrf_token=guest_client.csrf(),
    )
    assert s2 == 403 and e2["code"] == "FORBIDDEN"

    acct_client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(acct_client, "t2f0403")
    for hdr_name in ("X-Forwarded-For", "X-Real-IP"):
        s3, _, e3 = acct_client.request(
            "GET", "/api/v1/me/model-connections", headers={hdr_name: "1.2.3.4"}
        )
        assert s3 == 403 and e3["code"] == "FORBIDDEN"
        s4, _, e4 = acct_client.request(
            "PUT",
            "/api/v1/me/model-connections/actor",
            body={
                "protocol": "chat_completions",
                "baseUrl": "https://api.example.com/v1",
                "modelId": "m1",
                "apiKey": "sk-proxy-12345678",
                "revision": 0,
            },
            headers={
                hdr_name: "1.2.3.4",
                "X-CSRF-Token": acct_client.csrf(),
                "Idempotency-Key": acct_client.new_key(),
            },
        )
        assert s4 == 403 and e4["code"] == "FORBIDDEN"


@pytest.mark.tier2
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f04_04_test_confirm_cost_rate_limit_and_auth_failed(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F04-04: Connection test enforces confirmCost=true (422), reports auth_failed without leaking key, and rate-limits <30s (429)."""
    db_url = pg_instance.create_database(f"t2_f04_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0404")

    secret = "sk-bad-12345678"
    try:
        st, _, saved = put_byok_slot(
            client,
            "actor",
            base_url=openai_stub.base_url,
            model_id="actor-probe-t2",
            api_key=secret,
            revision=0,
        )
        assert st == 200
        rev = int(saved["revision"])

        s_nocost, _, e_nocost = client.write(
            "POST",
            "/api/v1/me/model-connections/actor/test",
            {"revision": rev, "confirmCost": False},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert s_nocost == 422 and e_nocost["code"] == "VALIDATION_FAILED"

        openai_stub.set_probe_mode("auth_failed")
        s_test, _, res_test = client.write(
            "POST",
            "/api/v1/me/model-connections/actor/test",
            {"revision": rev, "confirmCost": True},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert s_test in (200, 202) and isinstance(res_test, dict)
        if s_test == 200:
            assert res_test["status"] == "auth_failed"
            assert secret not in json.dumps(res_test, ensure_ascii=False)
        else:
            def _poll_actor_slot() -> dict[str, Any] | None:
                st_g, _h, d_g = client.request("GET", "/api/v1/me/model-connections")
                if st_g != 200 or not isinstance(d_g, dict):
                    return None
                slot_d = (d_g.get("slots") or {}).get("actor")
                if isinstance(slot_d, dict) and slot_d.get("testStatus") not in (None, "untested", "testing"):
                    return slot_d
                return None

            slot_obj = ApiClient.poll_until(_poll_actor_slot, timeout=20.0, interval=0.25)
            assert slot_obj["testStatus"] == "auth_failed"

        s_rl, _, e_rl = client.write(
            "POST",
            "/api/v1/me/model-connections/actor/test",
            {"revision": rev, "confirmCost": True},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert s_rl == 429 and isinstance(e_rl, dict)
        assert e_rl["code"] == "RATE_LIMITED"
        assert e_rl["retryable"] is True
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F04")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_pg_binaries")
def test_t2_f04_05_stale_revision_and_copy_key_baseurl_mismatch(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F04-05: Stale revision fails 412 STALE_REVISION and copyKeyFromSlot across mismatched baseUrls fails 422."""
    db_url = pg_instance.create_database(f"t2_f04_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0405")

    try:
        st, _, saved = put_byok_slot(
            client,
            "actor",
            base_url=openai_stub.base_url,
            model_id="actor-m1",
            api_key="sk-rev-12345678",
            revision=0,
        )
        assert st == 200 and saved["revision"] == 1

        st_stale, _, err_stale = put_byok_slot(
            client,
            "actor",
            base_url=openai_stub.base_url,
            model_id="actor-m2",
            api_key="sk-rev-12345678",
            revision=0,
            if_match=0,
        )
        assert st_stale == 412 and isinstance(err_stale, dict)
        assert err_stale["code"] == "STALE_REVISION"

        st_mis, _, err_mis = put_byok_slot(
            client,
            "judge",
            base_url="https://other.example.com/v1",
            model_id="judge-m1",
            copy_key_from_slot="actor",
            revision=0,
        )
        assert st_mis == 422 and isinstance(err_mis, dict)
        assert err_mis["code"] == "VALIDATION_FAILED"
    finally:
        cleanup_byok_slots(client)


# ---------------------------------------------------------------------------
# F05: Runtime ProviderResolver & Decouple mock-poc-01 (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f05_01_missing_text_egress_consent_blocks_real_provider(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F05-01: Missing or revoked text_egress consent blocks session creation (403) and worker stub dispatch."""
    db_url = pg_instance.create_database(f"t2_f05_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "1",
        },
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0501", "training_notice")

    try:
        _setup_actor_judge(client, openai_stub)
        detail = get_scenario_detail(client, "c01")

        s_blocked, _, e_blocked = client.write(
            "POST",
            "/api/v1/sessions",
            {"scenarioId": "c01", "releaseId": detail["releaseId"], "modality": "text"},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert s_blocked == 403 and isinstance(e_blocked, dict)
        assert e_blocked["code"] == "CONSENT_REQUIRED"

        # Now grant text_egress, create session, revoke text_egress, then post turn
        rst_g, _, _ = client.write(
            "PUT",
            "/api/v1/me/consents/text_egress",
            {"granted": True, "noticeVersion": "1.0.0"},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert rst_g == 200
        sess = create_session(client, "c01", detail["releaseId"])

        rst_rev, _, _ = client.write(
            "PUT",
            "/api/v1/me/consents/text_egress",
            {"granted": False, "noticeVersion": "1.0.0"},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert rst_rev == 200

        st_turn, _, _ = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/turns",
            {"modality": "text", "text": SAMPLE_TEXT_ANSWERS[0]},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        if st_turn == 202:
            time.sleep(1.5)
        else:
            assert st_turn == 403
        assert [r for r in openai_stub.requests if "/chat/completions" in r.path] == []
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f05_02_mid_session_consent_revocation_aborts_writeback(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F05-02: Revoking text_egress while judge I/O is in flight aborts writeback cleanly without publishing report."""
    db_url = pg_instance.create_database(f"t2_f05_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "1",
        },
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0502", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f0502")
    openai_stub.set_judge_mode("healthy", model="judge-f0502")
    conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")

    try:
        with _GatedOpenAIProxy(openai_stub.base_url, gate_model="judge-f0502") as proxy:
            _setup_actor_judge(
                client,
                openai_stub,
                actor_model="actor-f0502",
                judge_model="judge-f0502",
                base_url=proxy.base_url,
            )
            detail = get_scenario_detail(client, "c01")
            sess = create_session(client, "c01", detail["releaseId"])
            _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])

            st_sub, _, _ = client.write(
                "POST",
                f"/api/v1/sessions/{sess['sessionId']}/submit",
                {},
                if_match=rev,
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_sub == 202

            assert proxy.arrived.wait(timeout=15.0), "Judge HTTP call did not reach proxy"
            st_rev, _, _ = client.write(
                "PUT",
                "/api/v1/me/consents/text_egress",
                {"granted": False, "noticeVersion": "1.0.0"},
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_rev == 200
            proxy.release.set()

            def _judge_jobs_settled() -> list[tuple[Any, ...]] | None:
                with psycopg.connect(conn_url) as conn:
                    rows = conn.execute(
                        """
                        SELECT state, last_error_code
                        FROM jobs
                        WHERE target_id = %s AND job_type = 'assessment.judge_score'
                        """,
                        (sess["sessionId"],),
                    ).fetchall()
                if rows and all(r[0] not in ("queued", "running", "leased") for r in rows):
                    return rows
                return None

            settled_rows = ApiClient.poll_until(_judge_jobs_settled, timeout=15.0, interval=0.25)
            assert all(r[0] != "succeeded" for r in settled_rows), (
                f"Expected zero succeeded judge jobs after consent revocation, got: {settled_rows}"
            )
            assert any(r[0] == "dead" and r[1] == "consent_required" for r in settled_rows), (
                f"Expected at least one dead/consent_required judge job, got: {settled_rows}"
            )
            with psycopg.connect(conn_url) as conn:
                sample_count = int(
                    conn.execute(
                        """
                        SELECT count(*)
                        FROM assessment_samples s
                        JOIN assessment_snapshots sn ON s.snapshot_id = sn.id
                        WHERE sn.session_id = %s
                        """,
                        (sess["sessionId"],),
                    ).fetchone()[0]
                )
                report_count = int(
                    conn.execute(
                        "SELECT count(*) FROM reports WHERE session_id = %s",
                        (sess["sessionId"],),
                    ).fetchone()[0]
                )
            assert sample_count == 0, f"Writeback was not aborted; found {sample_count} assessment_samples"
            assert report_count == 0, f"Report unexpectedly written; found {report_count} reports"
            st_rep, _, err_rep = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")
            assert st_rep == 409 and err_rep["code"] == "REPORT_NOT_READY"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f05_03_incomplete_byok_slots_rejected_without_mock_fallback(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F05-03: Configuring only actor slot (missing judge slot) fails explicitly in BYOK mode and never silently uses mock scores."""
    db_url = pg_instance.create_database(f"t2_f05_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="byok",
        extra_env={
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "2",
            "PLATFORM_JOB_BACKOFF_BASE_SECONDS": "0.2",
        },
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0503", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-only")
    conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")

    try:
        st_a, _, _ = put_byok_slot(
            client, "actor", base_url=openai_stub.base_url, model_id="actor-only", api_key="sk-only-actor-123"
        )
        assert st_a == 200

        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        st_turn, _, created_turn = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/turns",
            {"modality": "text", "text": SAMPLE_TEXT_ANSWERS[0]},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_turn == 202
        turn_id = str(created_turn["turnId"])

        def _turn_or_job_terminal() -> dict[str, Any] | None:
            with psycopg.connect(conn_url) as conn:
                rows = conn.execute(
                    """
                    SELECT state, last_error_code, last_error_detail
                    FROM jobs
                    WHERE target_id = %s AND job_type = 'training.actor_turn'
                    """,
                    (sess["sessionId"],),
                ).fetchall()
            if rows and any(r[0] == "dead" for r in rows):
                return {"kind": "job_dead", "rows": rows}
            _ts, _th, td = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/turns/{turn_id}")
            if isinstance(td, dict) and td.get("state") == "COMPLETE":
                return {"kind": "turn", "turn": td}
            return None

        outcome = ApiClient.poll_until(_turn_or_job_terminal, timeout=20.0, interval=0.25)
        if outcome["kind"] == "job_dead":
            dead_rows = [r for r in outcome["rows"] if r[0] == "dead"]
            assert any(r[1] == "unavailable" and r[2] == "missing_byok_slot:judge" for r in dead_rows), dead_rows
        else:
            assert outcome["turn"]["state"] == "COMPLETE", f"Expected COMPLETE turn, got: {outcome['turn']}"
            _, _, sd_cur = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
            st_sub, _, sub_data = client.write(
                "POST",
                f"/api/v1/sessions/{sess['sessionId']}/submit",
                {},
                if_match=int(sd_cur["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            if st_sub == 202:
                sd = poll_session_state(
                    client, sess["sessionId"], ("SCORE_FAILED", "REPORT_READY"), timeout=30.0, interval=0.25
                )
                assert sd["state"] == "SCORE_FAILED", f"Silently fell back to mock report: {sd}"
            else:
                assert st_sub in (409, 422, 503), f"Unexpected submit status {st_sub}: {sub_data}"

        st_rep, _, _ = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")
        assert st_rep == 409
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f05_04_provider_profile_mismatch_only_on_frozen_snapshot_drift(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F05-04: Mutating frozen snapshot provider_profile mid-scoring triggers provider_profile_mismatch and blocks report publish."""
    db_url = pg_instance.create_database(f"t2_f05_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "1",
        },
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0504", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f0504")
    openai_stub.set_judge_mode("healthy", model="judge-f0504")
    conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")

    try:
        with _GatedOpenAIProxy(openai_stub.base_url, gate_model="judge-f0504") as proxy:
            _setup_actor_judge(
                client,
                openai_stub,
                actor_model="actor-f0504",
                judge_model="judge-f0504",
                base_url=proxy.base_url,
            )
            detail = get_scenario_detail(client, "c01")
            sess = create_session(client, "c01", detail["releaseId"])
            _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])

            st_sub, _, sub_data = client.write(
                "POST",
                f"/api/v1/sessions/{sess['sessionId']}/submit",
                {},
                if_match=rev,
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_sub == 202 and "snapshotId" in sub_data
            snapshot_id = str(sub_data["snapshotId"])

            assert proxy.arrived.wait(timeout=15.0), "Judge HTTP call did not reach proxy"
            with psycopg.connect(conn_url) as conn:
                conn.execute(
                    """
                    UPDATE assessment_snapshots
                    SET provider_profile = jsonb_set(provider_profile, '{profileId}', '"drifted-snapshot-profile"'::jsonb)
                    WHERE id = %s
                    """,
                    (snapshot_id,),
                )
                conn.commit()
            proxy.release.set()

            def _mismatch_recorded() -> bool:
                with psycopg.connect(conn_url) as conn:
                    rows = conn.execute(
                        """
                        SELECT state, last_error_code
                        FROM jobs
                        WHERE target_id = %s AND job_type = 'assessment.judge_score'
                        """,
                        (sess["sessionId"],),
                    ).fetchall()
                    return any(r[0] == "dead" and r[1] == "provider_profile_mismatch" for r in rows)

            assert ApiClient.poll_until(_mismatch_recorded, timeout=20.0, interval=0.25)
            st_rep, _, err_rep = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")
            assert st_rep == 409 and err_rep["code"] == "REPORT_NOT_READY"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F05")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f05_05_guest_cannot_use_account_byok_slots(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F05-05: Guest session cannot access BYOK endpoints (403) and never resolves Account A's BYOK slots."""
    db_url = pg_instance.create_database(f"t2_f05_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="auto",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client_a: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client_a, "t2f0505", "training_notice", "text_egress")

    try:
        st_a, _, _ = put_byok_slot(
            client_a,
            "actor",
            base_url=openai_stub.base_url,
            model_id="acct-a-actor",
            api_key="sk-account-a-secret",
        )
        assert st_a == 200
        st_j, _, _ = put_byok_slot(
            client_a,
            "judge",
            base_url=openai_stub.base_url,
            model_id="acct-a-judge",
            copy_key_from_slot="actor",
        )
        assert st_j == 200
        openai_stub.reset()

        guest: ApiClient = api_client_factory(srv.base_url)
        gst, _, _ = guest.guest()
        assert gst in (200, 201)
        s_byok, _, e_byok = guest.request("GET", "/api/v1/me/model-connections")
        assert s_byok == 403 and e_byok["code"] == "FORBIDDEN"

        from tier2_boundary_corner import grant_consents

        grant_consents(guest, "training_notice", "text_egress")
        detail = get_scenario_detail(guest, "c01")
        sess_g = create_session(guest, "c01", detail["releaseId"])
        # Guest uses auto fallback (or stub HTTP env without Account A's key/model)
        play_text_turn(guest, sess_g["sessionId"], int(sess_g["revision"]), SAMPLE_TEXT_ANSWERS[0])

        assert not any(
            r.authorization == "Bearer sk-account-a-secret" or r.model == "acct-a-actor"
            for r in openai_stub.requests
        )
    finally:
        cleanup_byok_slots(client_a)


# ---------------------------------------------------------------------------
# F06: Real OpenAI-Compatible ActorProvider & JudgeProvider (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f06_01_actor_invalid_json_over_length_leak_fallback(
    repo_root: Path,
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F06-01: consecutive actor faults advance through distinct reviewed prompts."""
    scen = json.loads((repo_root / "content" / "c01" / "scenario.c01.v4.json").read_text(encoding="utf-8"))
    hidden_summary = str(scen["hiddenReferences"][0]["summary"])
    fallback_impact = str(
        next(p["text"] for p in scen["fallbackProbes"] if p["phaseCode"] == "impact_ack")
    )
    expected_replies = [
        fallback_impact,
        next(p for p in scen["phases"] if p["code"] == "impact_ack")["probes"][0]["text"],
        next(p["text"] for p in scen["fallbackProbes"] if p["phaseCode"] == "deadline_probe"),
    ]
    assert len(set(expected_replies)) == 3

    db_url = pg_instance.create_database(f"t2_f06_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0601", "training_notice", "text_egress")

    openai_stub.set_actor_mode(
        "healthy",
        model="actor-f0601",
        queue=["invalid_json", "over_length", "leak_hidden_ref"],
        hidden_leak_text=hidden_summary,
    )
    openai_stub.set_judge_mode("healthy", model="judge-f0601")

    try:
        _setup_actor_judge(client, openai_stub, actor_model="actor-f0601", judge_model="judge-f0601")
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        rev = int(sess["revision"])
        for idx in range(3):
            td, rev = play_text_turn(client, sess["sessionId"], rev, SAMPLE_TEXT_ANSWERS[idx])
            assert td["state"] == "COMPLETE"
            assert td["roleMode"] == "script_fallback"
            role_utt = next(u for u in td["utterances"] if u["role"] == "role")
            assert role_utt["text"] == expected_replies[idx]
            if idx:
                assert td["question"]["text"] == expected_replies[idx - 1]
            serialized = json.dumps(td, ensure_ascii=False)
            assert "这是非JSON" not in serialized
            assert "测" * 350 not in serialized
            assert hidden_summary not in serialized
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f06_02_actor_timeout_and_500_exhaust_retries(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F06-02: Continuous HTTP 500 from actor transitions turn to FAILED while preserving student answer and session."""
    db_url = pg_instance.create_database(f"t2_f06_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "2",
            "PLATFORM_JOB_BACKOFF_BASE_SECONDS": "0.2",
        },
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0602", "training_notice", "text_egress")

    openai_stub.set_actor_mode("http_500", model="actor-f0602")
    openai_stub.set_judge_mode("healthy", model="judge-f0602")

    try:
        _setup_actor_judge(client, openai_stub, actor_model="actor-f0602", judge_model="judge-f0602")
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        unique_answer = "我方确认周五先交付核心链路并由张工每日十六点同步最新进度。"
        td_fail, rev = play_text_turn(
            client, sess["sessionId"], int(sess["revision"]), unique_answer, allow_failed=True
        )
        assert td_fail["state"] == "FAILED"
        assert (td_fail.get("failure") or {}).get("code") in {
            "PROVIDER_TIMEOUT",
            "PROVIDER_UNAVAILABLE",
            "PROVIDER_INVALID_OUTPUT",
        }
        student_utt = next(u for u in td_fail["utterances"] if u["role"] == "student")
        assert student_utt["text"] == unique_answer

        ss, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
        assert ss == 200 and sd["state"] == "OPEN"

        dst, _, _ = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/turns/{td_fail['turnId']}/discard",
            {},
            if_match=rev,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert dst == 204
        ss2, _, sd2 = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
        assert ss2 == 200

        openai_stub.set_actor_mode("healthy", model="actor-f0602")
        td_ok, _ = play_text_turn(
            client, sess["sessionId"], int(sd2["revision"]), SAMPLE_TEXT_ANSWERS[1]
        )
        assert td_ok["state"] == "COMPLETE"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f06_03_judge_all_7_rejection_classes_abstain_never_zero(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F06-03: All 7 JudgeRejectionReason modes abstain cleanly as not_observed (never 0) or drop unknown codes."""
    db_url = pg_instance.create_database(f"t2_f06_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0603", "training_notice", "text_egress")

    modes = (
        "unknown_criterion",
        "invalid_level",
        "missing_evidence",
        "evidence_not_in_snapshot",
        "quote_not_in_segment",
        "quote_not_unique",
        "role_utterance_quoted",
    )
    repeated_answer = "我方确认将在周五前先交付核心流程，完整验收顺延至下周三，方案A与方案A细节已核对。"

    try:
        _setup_actor_judge(client, openai_stub, actor_model="actor-f0603", judge_model="judge-f0603")
        detail = get_scenario_detail(client, "c01")

        for mode in modes:
            openai_stub.reset()
            openai_stub.set_actor_mode("healthy", model="actor-f0603")
            openai_stub.set_judge_mode(mode, model="judge-f0603", default_level=4)

            sess = create_session(client, "c01", detail["releaseId"])
            _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), repeated_answer)
            _, report = submit_and_poll_report(client, sess["sessionId"], rev)
            assert report is not None

            by_code = {c["code"]: c for c in report["criteria"]}
            if mode == "unknown_criterion":
                assert "D9.9" not in by_code
            else:
                d11 = by_code["D1.1"]
                assert d11["status"] == "not_observed", f"{mode}: D1.1 status={d11}"
                assert d11.get("level") is None, f"{mode}: D1.1 level must not be 0: {d11}"
                dims = {d["code"]: d for d in report["dimensions"]}
                assert dims["D1"]["status"] == "not_observed"
                assert dims["D1"]["score"] is None
                assert report["overallScore"] is None
                assert report["quality"] in {"partial", "insufficient"}
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f06_04_judge_persistent_disagreement_rater_disagreement(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F06-04: Persistent pairwise disagreement [5, 1, 3] abstains as rater_disagreement (not_observed, never 0)."""
    db_url = pg_instance.create_database(f"t2_f06_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0604", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f0604")
    # CRITICAL: [5, 1, 3] has all pairwise diffs >= 2 (unlike [5, 2, 1] where |2-1|=1 converges)
    openai_stub.set_judge_mode(
        "healthy",
        model="judge-f0604",
        queue=[
            {"mode": "healthy", "default_level": 5},
            {"mode": "healthy", "default_level": 1},
            {"mode": "healthy", "default_level": 3},
        ],
    )

    try:
        _setup_actor_judge(client, openai_stub, actor_model="actor-f0604", judge_model="judge-f0604")
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])
        _, report = submit_and_poll_report(client, sess["sessionId"], rev)
        assert report is not None

        for crit in report["criteria"]:
            assert crit["status"] == "not_observed"
            assert crit.get("level") is None
            assert crit.get("notObservedReason") == "rater_disagreement"
        for dim in report["dimensions"]:
            assert dim["status"] == "not_observed"
            assert dim["score"] is None
        assert report["quality"] == "insufficient"
        assert report["overallScore"] is None
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F06")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f06_05_judge_timeout_score_failed_retry_rate_limit_and_recovery(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F06-05: Judge 500 -> SCORE_FAILED -> immediate retry-score returns 429 (<60s) -> after 60s recovers REPORT_READY with same snapshotId."""
    db_url = pg_instance.create_database(f"t2_f06_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "2",
            "PLATFORM_JOB_BACKOFF_BASE_SECONDS": "0.2",
        },
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0605", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f0605")
    openai_stub.set_judge_mode("http_500", model="judge-f0605")

    try:
        _setup_actor_judge(client, openai_stub, actor_model="actor-f0605", judge_model="judge-f0605")
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"])
        _, rev = play_text_turn(client, sess["sessionId"], int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])

        st_sub, _, sub_data = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/submit",
            {},
            if_match=rev,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_sub == 202
        orig_snapshot_id = str(sub_data["snapshotId"])

        sd_fail = poll_session_state(
            client, sess["sessionId"], ("SCORE_FAILED",), timeout=45.0, interval=0.3
        )
        failed_at = time.monotonic()
        rep_fail_st, _, rep_fail = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")
        assert rep_fail_st == 409 and rep_fail["code"] == "REPORT_NOT_READY"

        # Immediate retry within RETRY_MIN_INTERVAL_SECONDS (60s) must return 429 SCORE_RETRY_TOO_SOON
        st_early, _, err_early = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/retry-score",
            {},
            if_match=int(sd_fail["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_early == 429 and isinstance(err_early, dict)
        assert err_early["code"] == "SCORE_RETRY_TOO_SOON"

        # Wait past RETRY_MIN_INTERVAL_SECONDS=60 before retrying cleanly
        remaining = 61.5 - (time.monotonic() - failed_at)
        if remaining > 0:
            time.sleep(remaining)

        openai_stub.set_judge_mode("healthy", model="judge-f0605", default_level=4)
        st_retry, _, retry_data = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/retry-score",
            {},
            if_match=int(sd_fail["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_retry == 202 and str(retry_data["snapshotId"]) == orig_snapshot_id

        poll_session_state(
            client, sess["sessionId"], ("REPORT_READY",), timeout=45.0, interval=0.3
        )
        st_rep, _, report = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}/report")
        assert st_rep == 200 and isinstance(report, dict)
        assert report["quality"] in {"complete", "partial"}
        if "snapshotId" in report:
            assert str(report["snapshotId"]) == orig_snapshot_id
    finally:
        cleanup_byok_slots(client)


# ---------------------------------------------------------------------------
# F07: /turns/{id}/audio, OpenAI ASR, Confirmation & Acoustic Metrics (5 tests)
# ---------------------------------------------------------------------------


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f07_01_audio_over_8mib_rejected(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F07-01: Audio upload exceeding 8 MiB is rejected with 413 AUDIO_TOO_LARGE without calling ASR."""
    db_url = pg_instance.create_database(f"t2_f07_01_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0701", "training_notice", "text_egress", "voice_asr_egress")

    try:
        _setup_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        st_t, _, t_created = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/turns",
            {"modality": "voice"},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_t == 202
        _, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")

        st_up, _, err_up = client.upload_multipart(
            f"/api/v1/sessions/{sess['sessionId']}/turns/{t_created['turnId']}/audio",
            field_name="file",
            filename="oversized.wav",
            content_type="audio/wav",
            data=make_oversized_wav(),
            if_match=int(sd["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_up == 413 and err_up["code"] == "AUDIO_TOO_LARGE"
        assert [r for r in openai_stub.requests if "/audio/transcriptions" in r.path] == []
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f07_02_audio_over_120s_rejected(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F07-02: Audio upload exceeding 120 seconds duration (<8 MiB) is rejected with 422 AUDIO_TOO_LONG."""
    db_url = pg_instance.create_database(f"t2_f07_02_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0702", "training_notice", "text_egress", "voice_asr_egress")

    try:
        _setup_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        st_t, _, t_created = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/turns",
            {"modality": "voice"},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_t == 202
        _, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")

        st_up, _, err_up = client.upload_multipart(
            f"/api/v1/sessions/{sess['sessionId']}/turns/{t_created['turnId']}/audio",
            field_name="file",
            filename="long.wav",
            content_type="audio/wav",
            data=make_long_wav(duration_sec=121.0),
            if_match=int(sd["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_up == 422 and err_up["code"] == "AUDIO_TOO_LONG"
        assert [r for r in openai_stub.requests if "/audio/transcriptions" in r.path] == []
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f07_03_unsupported_mime_and_spoofed_magic_bytes_rejected(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F07-03: Unsupported MIME types and spoofed MZ/exe bytes labeled audio/wav are rejected 415 AUDIO_FORMAT_UNSUPPORTED."""
    db_url = pg_instance.create_database(f"t2_f07_03_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0703", "training_notice", "text_egress", "voice_asr_egress")

    try:
        _setup_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        st_t, _, t_created = client.write(
            "POST",
            f"/api/v1/sessions/{sess['sessionId']}/turns",
            {"modality": "voice"},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_t == 202
        _, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")

        for fname, mime, payload in (
            ("doc.pdf", "application/pdf", make_spoofed_audio("pdf")),
            ("spoof.wav", "audio/wav", make_spoofed_audio("mz_exe")),
        ):
            st_up, _, err_up = client.upload_multipart(
                f"/api/v1/sessions/{sess['sessionId']}/turns/{t_created['turnId']}/audio",
                field_name="file",
                filename=fname,
                content_type=mime,
                data=payload,
                if_match=int(sd["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_up == 415 and err_up["code"] == "AUDIO_FORMAT_UNSUPPORTED"
        assert [r for r in openai_stub.requests if "/audio/transcriptions" in r.path] == []
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f07_04_missing_voice_asr_egress_blocks_voice_keeps_text(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F07-04: Missing voice_asr_egress consent blocks voice turns/uploads (403 CONSENT_REQUIRED) while text sessions continue normally."""
    db_url = pg_instance.create_database(f"t2_f07_04_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"},
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0704", "training_notice", "text_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f07-t2")
    openai_stub.set_judge_mode("healthy", model="judge-f07-t2")

    try:
        _setup_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")

        st_v, _, resp_v = client.write(
            "POST",
            "/api/v1/sessions",
            {"scenarioId": "c01", "releaseId": detail["releaseId"], "modality": "voice"},
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        if st_v == 403:
            assert resp_v["code"] == "CONSENT_REQUIRED"
        else:
            assert st_v == 201
            st_vt, _, resp_vt = client.write(
                "POST",
                f"/api/v1/sessions/{resp_v['sessionId']}/turns",
                {"modality": "voice"},
                if_match=int(resp_v["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            if st_vt == 403:
                assert resp_vt["code"] == "CONSENT_REQUIRED"
            else:
                assert st_vt == 202
                _, _, sd_v = client.request("GET", f"/api/v1/sessions/{resp_v['sessionId']}")
                st_up, _, resp_up = client.upload_multipart(
                    f"/api/v1/sessions/{resp_v['sessionId']}/turns/{resp_vt['turnId']}/audio",
                    field_name="file",
                    filename="voice.wav",
                    content_type="audio/wav",
                    data=make_speech_wav(speech_sec=2.0),
                    if_match=int(sd_v["revision"]),
                    idempotency_key=client.new_key(),
                    csrf_token=client.csrf(),
                )
                assert st_up == 403 and resp_up["code"] == "CONSENT_REQUIRED"

        assert [r for r in openai_stub.requests if "/audio/transcriptions" in r.path] == []

        # Text channel remains 100% usable
        sess_t = create_session(client, "c01", detail["releaseId"], modality="text")
        td_t, _ = play_text_turn(client, sess_t["sessionId"], int(sess_t["revision"]), SAMPLE_TEXT_ANSWERS[0])
        assert td_t["state"] == "COMPLETE"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_openai_providers")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f07_05_asr_timeout_and_empty_text_recover_via_typed_recovery(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F07-05: ASR 500/timeout and empty transcript transition turn to FAILED and recover cleanly via typed_recovery."""
    db_url = pg_instance.create_database(f"t2_f07_05_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "2",
            "PLATFORM_JOB_BACKOFF_BASE_SECONDS": "0.2",
        },
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0705", "training_notice", "text_egress", "voice_asr_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f07-t2")
    openai_stub.set_judge_mode("healthy", model="judge-f07-t2")

    try:
        _setup_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        rev = int(sess["revision"])

        for idx, asr_mode in enumerate(("http_500", "empty_text")):
            openai_stub.set_asr_mode(asr_mode, model="asr-f07-t2")
            st_t, _, t_created = client.write(
                "POST",
                f"/api/v1/sessions/{sess['sessionId']}/turns",
                {"modality": "voice"},
                if_match=rev,
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_t == 202
            _, _, sd = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
            st_up, _, _ = client.upload_multipart(
                f"/api/v1/sessions/{sess['sessionId']}/turns/{t_created['turnId']}/audio",
                field_name="file",
                filename=f"turn_{idx}.wav",
                content_type="audio/wav",
                data=make_speech_wav(speech_sec=2.0),
                if_match=int(sd["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_up == 202

            td_fail = poll_turn_state(
                client, sess["sessionId"], t_created["turnId"], ("FAILED",), timeout=30.0
            )
            assert (td_fail.get("failure") or {}).get("code") in {"ASR_TIMEOUT", "ASR_UNRECOGNIZED"}
            if asr_mode == "empty_text":
                assert td_fail["failure"]["code"] == "ASR_UNRECOGNIZED"

            _, _, sd_fail = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
            rec_text = SAMPLE_TEXT_ANSWERS[idx]
            st_conf, _, _ = client.write(
                "PUT",
                f"/api/v1/sessions/{sess['sessionId']}/turns/{t_created['turnId']}/confirm",
                {"text": rec_text, "source": "typed_recovery"},
                if_match=int(sd_fail["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_conf == 202

            td_done = poll_turn_state(
                client, sess["sessionId"], t_created["turnId"], ("COMPLETE",), timeout=30.0
            )
            student_utt = next(u for u in td_done["utterances"] if u["role"] == "student")
            assert student_utt["source"] == "typed_recovery"
            assert student_utt["text"] == rec_text
            _, _, sd_next = client.request("GET", f"/api/v1/sessions/{sess['sessionId']}")
            rev = int(sd_next["revision"])

        _, report = submit_and_poll_report(client, sess["sessionId"], rev)
        assert report is not None and report["state"] == "REPORT_READY"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_local_asr")
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f07_06_empty_corrupt_wav_and_spoofed_mp3_rejected(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F07-06: Empty, corrupt WAV, MIME-mismatched WAV-as-MP3, and corrupt MP3 are rejected without crashing worker."""
    db_url = pg_instance.create_database(f"t2_f07_06_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0706", "training_notice", "text_egress")

    detail = get_scenario_detail(client, "c01")
    sess = create_session(client, "c01", detail["releaseId"], modality="voice")
    sid = str(sess["sessionId"])
    rev = int(sess["revision"])

    st_t, _, t_created = client.write(
        "POST",
        f"/api/v1/sessions/{sid}/turns",
        {"modality": "voice"},
        if_match=rev,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_t == 202
    tid = str(t_created["turnId"])
    _, _, sd = client.request("GET", f"/api/v1/sessions/{sid}")
    cur_rev = int(sd["revision"])

    # 1. Empty 0-byte upload
    st_empty, _, _ = client.upload_multipart(
        f"/api/v1/sessions/{sid}/turns/{tid}/audio",
        field_name="file",
        filename="empty.wav",
        content_type="audio/wav",
        data=make_empty_audio(),
        if_match=cur_rev,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st_empty in (400, 415, 422)

    # 2. Corrupt WAV variants & WAV disguised as audio/mpeg
    for fname, mime, payload in (
        ("trunc.wav", "audio/wav", make_corrupt_wav("truncated_header")),
        ("zero.wav", "audio/wav", make_corrupt_wav("zero_frames")),
        ("badfmt.wav", "audio/wav", make_corrupt_wav("bad_fmt")),
        ("fake.mp3", "audio/mpeg", make_corrupt_mp3("wav_as_mp3")),
    ):
        st_bad, _, err_bad = client.upload_multipart(
            f"/api/v1/sessions/{sid}/turns/{tid}/audio",
            field_name="file",
            filename=fname,
            content_type=mime,
            data=payload,
            if_match=cur_rev,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_bad in (415, 422), f"{fname} -> {st_bad}: {err_bad}"

    # 3. Corrupt MP3 headers that pass container sniff must fail cleanly in worker (or 415 at upload)
    for idx, mp3_kind in enumerate(("id3_garbage", "mpeg_sync_garbage")):
        _, _, sd_cur = client.request("GET", f"/api/v1/sessions/{sid}")
        cur_rev = int(sd_cur["revision"])
        st_mp3, _, _ = client.upload_multipart(
            f"/api/v1/sessions/{sid}/turns/{tid}/audio",
            field_name="file",
            filename=f"corrupt_{idx}.mp3",
            content_type="audio/mpeg",
            data=make_corrupt_mp3(mp3_kind),  # type: ignore[arg-type]
            if_match=cur_rev,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_mp3 in (202, 415, 422)
        if st_mp3 == 202:
            td_fail = poll_turn_state(client, sid, tid, ("FAILED",), timeout=30.0)
            assert (td_fail.get("failure") or {}).get("code") in {
                "ASR_UNRECOGNIZED",
                "AUDIO_FORMAT_UNSUPPORTED",
                "ASR_FAILED",
            }
            _, _, sd_fail = client.request("GET", f"/api/v1/sessions/{sid}")
            st_disc, _, _ = client.write(
                "POST",
                f"/api/v1/sessions/{sid}/turns/{tid}/discard",
                {},
                if_match=int(sd_fail["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_disc == 204
            _, _, sd_next = client.request("GET", f"/api/v1/sessions/{sid}")
            st_t2, _, t2 = client.write(
                "POST",
                f"/api/v1/sessions/{sid}/turns",
                {"modality": "voice"},
                if_match=int(sd_next["revision"]),
                idempotency_key=client.new_key(),
                csrf_token=client.csrf(),
            )
            assert st_t2 == 202
            tid = str(t2["turnId"])

    # 4. Silence WAV fails recognition cleanly, and worker remains healthy for real spoken WAV
    _, _, sd_sil = client.request("GET", f"/api/v1/sessions/{sid}")
    st_sil, _, _ = client.upload_multipart(
        f"/api/v1/sessions/{sid}/turns/{tid}/audio",
        field_name="file",
        filename="silence.wav",
        content_type="audio/wav",
        data=make_silence_wav(duration_sec=1.2),
        if_match=int(sd_sil["revision"]),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    if st_sil == 202:
        td_sil = poll_turn_state(client, sid, tid, ("FAILED", "TRANSCRIPT_REVIEW"), timeout=30.0)
        assert td_sil["state"] == "FAILED", f"Pure silence WAV must transition to FAILED, got {td_sil}"
        assert (td_sil.get("failure") or {}).get("code") in {
            "ASR_UNRECOGNIZED",
            "AUDIO_EMPTY",
            "AUDIO_SILENT",
            "AUDIO_FORMAT_UNSUPPORTED",
            "VALIDATION_FAILED",
        }, f"Unexpected silence WAV failure code: {td_sil}"
        _, _, sd_after = client.request("GET", f"/api/v1/sessions/{sid}")
        st_disc_sil, _, _ = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns/{tid}/discard",
            {},
            if_match=int(sd_after["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_disc_sil == 204
        _, _, sd_rec = client.request("GET", f"/api/v1/sessions/{sid}")
        _, next_rev = play_text_turn(client, sid, int(sd_rec["revision"]), SAMPLE_TEXT_ANSWERS[0])
        assert next_rev > int(sd_rec["revision"])

        st_t_sp, _, t_sp = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns",
            {"modality": "voice"},
            if_match=next_rev,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_t_sp == 202
        sp_tid = str(t_sp["turnId"])
        _, _, sd_sp = client.request("GET", f"/api/v1/sessions/{sid}")
        st_sp, _, _ = client.upload_multipart(
            f"/api/v1/sessions/{sid}/turns/{sp_tid}/audio",
            field_name="file",
            filename="spoken.wav",
            content_type="audio/wav",
            data=make_spoken_zh_wav(),
            if_match=int(sd_sp["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_sp == 202
        td_sp = poll_turn_state(client, sid, sp_tid, ("TRANSCRIPT_REVIEW", "COMPLETE"), timeout=30.0)
        assert td_sp["state"] in ("TRANSCRIPT_REVIEW", "COMPLETE")
    else:
        assert st_sil in (415, 422)
        _, _, sd_rec = client.request("GET", f"/api/v1/sessions/{sid}")
        st_sp, _, _ = client.upload_multipart(
            f"/api/v1/sessions/{sid}/turns/{tid}/audio",
            field_name="file",
            filename="spoken.wav",
            content_type="audio/wav",
            data=make_spoken_zh_wav(),
            if_match=int(sd_rec["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_sp == 202


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.slow
@pytest.mark.requires_capability("has_local_asr")
@pytest.mark.requires_capability("has_voice_asr")
@pytest.mark.requires_capability("has_multislot_byok")
@pytest.mark.requires_capability("has_provider_resolver")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f07_07_asr_pending_discard_and_late_job_fencing(
    pg_instance: IsolatedPostgres,
    openai_stub: OpenAIStubServer,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F07-07: ASR_PENDING voice turns can be discarded pre-upload and mid-ASR with late job writeback fenced."""
    db_url = pg_instance.create_database(f"t2_f07_07_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode="byok",
        extra_env={
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_JOB_DEFAULT_MAX_ATTEMPTS": "1",
        },
    )
    client: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client, "t2f0707", "training_notice", "text_egress", "voice_asr_egress")

    openai_stub.set_actor_mode("healthy", model="actor-f07-t2")
    openai_stub.set_judge_mode("healthy", model="judge-f07-t2")

    try:
        _setup_voice_slots(client, openai_stub)
        detail = get_scenario_detail(client, "c01")
        sess = create_session(client, "c01", detail["releaseId"], modality="voice")
        sid = str(sess["sessionId"])

        # Part A: Discard unuploaded ASR_PENDING turn
        st_t1, _, t1 = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns",
            {"modality": "voice"},
            if_match=int(sess["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_t1 == 202
        t1_id = str(t1["turnId"])
        _, _, sd1 = client.request("GET", f"/api/v1/sessions/{sid}")
        st_d1, _, _ = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns/{t1_id}/discard",
            {},
            if_match=int(sd1["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_d1 == 204
        _, _, td1_after = client.request("GET", f"/api/v1/sessions/{sid}/turns/{t1_id}")
        assert td1_after["state"] == "DISCARDED"

        # Part B: Discard uploaded ASR_PENDING turn while ASR is in flight
        openai_stub.set_asr_mode("timeout", delay_sec=1.5)
        _, _, sd2 = client.request("GET", f"/api/v1/sessions/{sid}")
        st_t2, _, t2 = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns",
            {"modality": "voice"},
            if_match=int(sd2["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_t2 == 202
        t2_id = str(t2["turnId"])
        _, _, sd3 = client.request("GET", f"/api/v1/sessions/{sid}")
        st_up, _, _ = client.upload_multipart(
            f"/api/v1/sessions/{sid}/turns/{t2_id}/audio",
            field_name="file",
            filename="slow.wav",
            content_type="audio/wav",
            data=make_speech_wav(speech_sec=1.5),
            if_match=int(sd3["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_up == 202
        time.sleep(0.15)

        _, _, sd4 = client.request("GET", f"/api/v1/sessions/{sid}")
        st_d2, _, _ = client.write(
            "POST",
            f"/api/v1/sessions/{sid}/turns/{t2_id}/discard",
            {},
            if_match=int(sd4["revision"]),
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
        assert st_d2 == 204

        # Wait past stub delay and assert late job never revives DISCARDED turn
        time.sleep(1.8)
        _, _, td2_final = client.request("GET", f"/api/v1/sessions/{sid}/turns/{t2_id}")
        assert td2_final["state"] == "DISCARDED"

        conn_url = db_url.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(conn_url) as conn:
            job_rows = conn.execute(
                "SELECT state, last_error_code FROM jobs WHERE job_type = 'training.asr_transcribe' AND payload::text LIKE %s",
                (f"%{t2_id}%",),
            ).fetchall()
            assert job_rows, f"Expected training.asr_transcribe job row for {t2_id}"
            assert all(str(r[0]) in {"cancelled", "dead", "succeeded"} for r in job_rows)

        # Next turn completes normally
        _, _, sd5 = client.request("GET", f"/api/v1/sessions/{sid}")
        td3, _ = play_text_turn(client, sid, int(sd5["revision"]), SAMPLE_TEXT_ANSWERS[0])
        assert td3["state"] == "COMPLETE"
    finally:
        cleanup_byok_slots(client)


@pytest.mark.tier2
@pytest.mark.feature("F07")
@pytest.mark.postgres
@pytest.mark.requires_capability("has_local_tts")
@pytest.mark.requires_capability("has_pg_binaries")
@pytest.mark.requires_capability("has_c01_v4")
def test_t2_f07_08_tts_boundaries_and_unavailable_fallback(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    api_client_factory: Any,
) -> None:
    """T2-F07-08: POST /tts enforces ownership, vetted state boundaries, and structured 503 keeping text readable."""
    db_url = pg_instance.create_database(f"t2_f07_08_{uuid.uuid4().hex[:8]}", seed_mode="default")
    srv = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="auto",
    )
    client_a: ApiClient = api_client_factory(srv.base_url)
    client_b: ApiClient = api_client_factory(srv.base_url)
    register_with_consents(client_a, "t2f0708a", "training_notice", "text_egress")
    register_with_consents(client_b, "t2f0708b", "training_notice", "text_egress")

    detail = get_scenario_detail(client_a, "c01")
    sess = create_session(client_a, "c01", detail["releaseId"], modality="voice")
    sid = str(sess["sessionId"])
    td_done, rev = play_text_turn(client_a, sid, int(sess["revision"]), SAMPLE_TEXT_ANSWERS[0])

    # Create incomplete voice turn (ASR_PENDING)
    st_pending, _, t_pending = client_a.write(
        "POST",
        f"/api/v1/sessions/{sid}/turns",
        {"modality": "voice"},
        if_match=rev,
        idempotency_key=client_a.new_key(),
        csrf_token=client_a.csrf(),
    )
    assert st_pending == 202

    def _call_tts(c: ApiClient, target_sid: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any] | None]:
        st, hdrs, raw = c.request_raw(
            "POST",
            f"/api/v1/sessions/{target_sid}/tts",
            body=payload,
            headers={"X-CSRF-Token": c.csrf(), "Accept": "audio/wav, application/json"},
        )
        obj = None
        if "application/json" in hdrs.get("content-type", "").lower():
            try:
                obj = json.loads(raw.decode("utf-8", errors="replace"))
            except Exception:
                obj = None
        return st, obj if isinstance(obj, dict) else None

    # 1. Cross-user access -> 404
    st_cross, _ = _call_tts(client_b, sid, {"source": "opening"})
    assert st_cross == 404

    # 2. Invalid source & missing turn_id -> 400/422
    st_bad, _ = _call_tts(client_a, sid, {"source": "student_draft"})
    assert st_bad in (400, 422)
    st_missing, _ = _call_tts(client_a, sid, {"source": "turn"})
    assert st_missing in (400, 422)

    # 3. Uncompleted turn (ASR_PENDING) rejected
    st_inc, err_inc = _call_tts(client_a, sid, {"source": "turn", "turn_id": str(t_pending["turnId"])})
    if st_inc == 422 and err_inc and "turnId" in json.dumps(err_inc):
        st_inc, err_inc = _call_tts(client_a, sid, {"source": "turn", "turnId": str(t_pending["turnId"])})
    assert st_inc in (400, 409, 422)

    # 4. Unavailable TTS provider -> 503 while session & turn text remain intact
    srv_u = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=None,
        provider_mode="mock",
        extra_env={"PLATFORM_PROVIDER_TTS": "mock", "PLATFORM_MOCK_TTS_FAULT": "unavailable"},
    )
    client_a_u: ApiClient = api_client_factory(srv_u.base_url)
    client_a_u.cookies = dict(client_a.cookies)
    st_503, err_503 = _call_tts(client_a_u, sid, {"source": "turn", "turn_id": str(td_done["turnId"])})
    if st_503 == 422 and err_503 and "turnId" in json.dumps(err_503):
        st_503, err_503 = _call_tts(client_a_u, sid, {"source": "turn", "turnId": str(td_done["turnId"])})
    assert st_503 == 503, f"Expected 503 TTS_UNAVAILABLE, got {st_503}: {err_503}"
    assert isinstance(err_503, dict) and err_503.get("code") == "TTS_UNAVAILABLE", f"Expected TTS_UNAVAILABLE, got {err_503}"

    st_s, _, sd_final = client_a_u.request("GET", f"/api/v1/sessions/{sid}")
    assert st_s == 200 and sd_final["opening"]["roleText"]
    assert sd_final["recentTurns"][0]["question"]["text"]
