"""Tier 0 self-tests validating E2E-M0 runner, stubs, fixtures, and capability gates."""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import platform
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from fixtures.app_harness import ApiClient, PlatformProcessHarness
from fixtures.audio_fixtures import (
    MAX_AUDIO_BYTES,
    MAX_DURATION_SEC,
    make_corrupt_mp3,
    make_corrupt_wav,
    make_empty_audio,
    make_long_wav,
    make_oversized_wav,
    make_silence_wav,
    make_speech_wav,
    make_spoken_zh_wav,
    make_spoofed_audio,
    verify_wav_bytes,
    wav_metadata,
)
from fixtures.capability import (
    ProbeResult,
    check_git_baseline_cleanliness,
    clear_capability_cache,
    has_capability,
    probe_all,
    probe_capability,
    require_capability,
)
from fixtures.pg_harness import (
    IsolatedPostgres,
    _assemble_manifest_if_needed,
    _resolve_catalog_pack_paths,
    find_pg_binaries,
)
from fixtures.ports import is_port_open, pick_free_port, pick_free_ports, wait_port_open
from fixtures.receipt_tamper import (
    canonical_jcs,
    compute_jcs_sha256,
    scan_pii,
    tamper_digest,
    tamper_payload_byte,
    verify_receipt,
)
from stubs.openai_stub import JUDGE_REJECTION_REASONS, OpenAIStubServer, _pick_repeated_char

REPO_ROOT = Path(__file__).resolve().parents[3]
SUITE_DIR = Path(__file__).resolve().parents[1]
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _http_post_json(url: str, body: dict, headers: dict[str, str] | None = None, timeout: float = 5.0) -> tuple[int, dict[str, str], bytes]:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
            return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
    except urllib.error.HTTPError as err:
        return err.code, {k.lower(): v for k, v in err.headers.items()}, err.read()


@pytest.mark.tier0
@pytest.mark.baseline
def test_stdlib_platform_not_shadowed() -> None:
    """Ensure stdlib `platform` resolves to Python's standard library, never services/platform."""
    assert hasattr(platform, "system")
    assert hasattr(platform, "python_version")
    assert "services" not in str(Path(platform.__file__).resolve())


@pytest.mark.tier0
@pytest.mark.baseline
def test_ports_allocation_and_open_check() -> None:
    p1 = pick_free_port()
    assert 1024 <= p1 <= 65535
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", p1))

    ports = pick_free_ports(4)
    assert len(ports) == 4
    assert len(set(ports)) == 4

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        listen_port = srv.getsockname()[1]
        wait_port_open("127.0.0.1", listen_port, timeout=2.0)
        assert is_port_open("127.0.0.1", listen_port) is True

    closed_port = pick_free_port()
    with pytest.raises(TimeoutError):
        wait_port_open("127.0.0.1", closed_port, timeout=0.25, interval=0.05)


@pytest.mark.tier0
@pytest.mark.baseline
def test_openai_stub_connection_probe_modes(
    openai_stub: OpenAIStubServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from career_sim.providers.openai_compatible import ProviderTestError, _check_status, _parse_response

    probe_payload = {
        "model": "gpt-probe-test",
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "max_tokens": 16,
        "stream": False,
    }
    with monkeypatch.context() as mp:
        mp.setenv("HTTP_PROXY", "http://127.0.0.1:1")
        mp.setenv("http_proxy", "http://127.0.0.1:1")
        mp.delenv("NO_PROXY", raising=False)
        mp.delenv("no_proxy", raising=False)
        mp.setattr(urllib.request, "_opener", None)
        proxy_st, _, _ = _http_post_json(
            f"{openai_stub.base_url}/chat/completions",
            probe_payload,
            headers={"Authorization": "Bearer sk-test-proxy-bypass"},
        )
        assert proxy_st == 200
    openai_stub.reset()
    status, headers, raw = _http_post_json(
        f"{openai_stub.base_url}/chat/completions",
        probe_payload,
        headers={"Authorization": "Bearer sk-test-probe-123"},
    )
    assert status == 200
    assert headers.get("content-encoding") == "identity"
    assert int(headers["content-length"]) == len(raw)
    in_tok, out_tok = _parse_response(raw)
    assert in_tok is not None and out_tok is not None

    assert len(openai_stub.requests) == 1
    assert openai_stub.requests[0].authorization == "Bearer sk-test-probe-123"
    assert openai_stub.requests[0].model == "gpt-probe-test"

    mode_expected = {
        "auth_failed": (401, "auth_failed"),
        "rate_limited": (429, "rate_limited"),
        "server_error": (500, "provider_error"),
        "refused": (200, "refused"),
        "incomplete": (200, "incomplete"),
        "invalid_json": (200, "invalid_response"),
        "empty_content": (200, "invalid_response"),
    }
    for mode, (exp_status, exp_err_code) in mode_expected.items():
        openai_stub.set_probe_mode(mode)
        st, _h, body = _http_post_json(f"{openai_stub.base_url}/chat/completions", probe_payload)
        assert st == exp_status
        with pytest.raises(ProviderTestError) as exc_info:
            _check_status(st)
            _parse_response(body)
        assert exc_info.value.code == exp_err_code

    openai_stub.set_probe_mode("timeout", delay_sec=0.3)
    with pytest.raises((urllib.error.URLError, TimeoutError, socket.timeout)):
        _http_post_json(f"{openai_stub.base_url}/chat/completions", probe_payload, timeout=0.1)


@pytest.mark.tier0
@pytest.mark.baseline
def test_openai_stub_actor_modes_and_validation(openai_stub: OpenAIStubServer) -> None:
    from career_sim.domain.actor_output import validate_actor_output

    actor_req = {
        "model": "gpt-actor-test",
        "messages": [
            {
                "role": "user",
                "content": "phaseCode=P2 suggestedProbeKey probeCandidates=['probe.schedule.confirm']",
            }
        ],
        "max_tokens": 256,
    }
    status, _h, raw = _http_post_json(f"{openai_stub.base_url}/chat/completions", actor_req)
    assert status == 200
    msg_content = json.loads(raw)["choices"][0]["message"]["content"]
    parsed = json.loads(msg_content)
    check = validate_actor_output(
        parsed["reply"],
        parsed["suggestedProbeKey"],
        probe_candidates=("probe.schedule.confirm",),
        max_reply_chars=300,
    )
    assert check.ok is True

    # Test queue and fault modes
    openai_stub.set_actor_mode(
        queue=["leak_hidden_ref", "empty_reply", "over_length", "markdown_markup", "bad_probe_key", "invalid_json", "http_429", "http_500"],
        hidden_leak_text="SECRET_HIDDEN_CRITERION",
    )
    # 1. leak_hidden_ref
    _, _, r1 = _http_post_json(f"{openai_stub.base_url}/chat/completions", actor_req)
    p1 = json.loads(json.loads(r1)["choices"][0]["message"]["content"])
    chk1 = validate_actor_output(p1["reply"], p1["suggestedProbeKey"], hidden_texts=("SECRET_HIDDEN_CRITERION",))
    assert chk1.is_leak is True
    # 2. empty_reply
    _, _, r2 = _http_post_json(f"{openai_stub.base_url}/chat/completions", actor_req)
    p2 = json.loads(json.loads(r2)["choices"][0]["message"]["content"])
    assert validate_actor_output(p2["reply"], p2["suggestedProbeKey"]).reason == "empty_reply"
    # 3. over_length
    _, _, r3 = _http_post_json(f"{openai_stub.base_url}/chat/completions", actor_req)
    p3 = json.loads(json.loads(r3)["choices"][0]["message"]["content"])
    assert validate_actor_output(p3["reply"], p3["suggestedProbeKey"], max_reply_chars=300).reason == "reply_too_long"
    # 4. markdown_markup
    _, _, r4 = _http_post_json(f"{openai_stub.base_url}/chat/completions", actor_req)
    p4 = json.loads(json.loads(r4)["choices"][0]["message"]["content"])
    assert validate_actor_output(p4["reply"], p4["suggestedProbeKey"]).reason == "markup_not_allowed"
    # 5. bad_probe_key
    _, _, r5 = _http_post_json(f"{openai_stub.base_url}/chat/completions", actor_req)
    p5 = json.loads(json.loads(r5)["choices"][0]["message"]["content"])
    assert validate_actor_output(p5["reply"], p5["suggestedProbeKey"], probe_candidates=("probe.schedule.confirm",)).reason == "probe_key_not_allowed"
    # 6. invalid_json
    _, _, r6 = _http_post_json(f"{openai_stub.base_url}/chat/completions", actor_req)
    with pytest.raises(json.JSONDecodeError):
        json.loads(json.loads(r6)["choices"][0]["message"]["content"])
    # 7 & 8. HTTP 429 & 500
    st7, _, _ = _http_post_json(f"{openai_stub.base_url}/chat/completions", actor_req)
    assert st7 == 429
    st8, _, _ = _http_post_json(f"{openai_stub.base_url}/chat/completions", actor_req)
    assert st8 == 500


@pytest.mark.tier0
@pytest.mark.baseline
def test_openai_stub_judge_dual_sampling_and_all_9_rejections(openai_stub: OpenAIStubServer) -> None:
    from career_sim.domain.evidence import AnswerSegments, verify_judge_criteria

    seg_text = "王经理您好，由于核心接口联调存在点位延迟，我方计划周五前先交付核心流程版本。"
    judge_prompt = json.dumps(
        {
            "snapshotId": "11111111-1111-4111-8111-111111111111",
            "scenarioStableKey": "c01",
            "issuedCriteria": ["D1.1", "D2.2"],
            "confirmedAnswers": [
                {
                    "utteranceId": "answer-01",
                    "segments": [{"segmentId": "s1", "text": seg_text}],
                }
            ],
        },
        ensure_ascii=False,
    )
    judge_req = {
        "model": "gpt-judge-test",
        "messages": [{"role": "user", "content": judge_prompt}],
        "temperature": 0.1,
        "max_tokens": 1024,
    }

    # Sequential queue: primary=5, resample=2, adjudicate=5
    openai_stub.set_judge_mode(
        model="gpt-judge-test",
        queue=[
            {"mode": "healthy", "default_level": 5},
            {"mode": "healthy", "default_level": 2},
            {"mode": "healthy", "default_level": 5},
        ],
    )
    answers_map = {"answer-01": AnswerSegments.build("answer-01", seg_text, {"s1": seg_text})}

    levels: list[int] = []
    for _ in range(3):
        st, _h, raw = _http_post_json(f"{openai_stub.base_url}/chat/completions", judge_req)
        assert st == 200
        judge_out = json.loads(json.loads(raw)["choices"][0]["message"]["content"])
        ver = verify_judge_criteria(
            judge_out["criteria"],
            answers=answers_map,
            issued_criteria=("D1.1", "D2.2"),
        )
        assert len(ver.accepted) == 2
        assert len(ver.rejected) == 0
        levels.append(ver.accepted[0].level or 0)
    assert levels == [5, 2, 5]

    # Verify all 9 JudgeRejectionReason modes
    assert len(JUDGE_REJECTION_REASONS) == 9
    for reason in JUDGE_REJECTION_REASONS:
        openai_stub.set_judge_mode(reason, model="gpt-judge-test")
        st, _h, raw = _http_post_json(f"{openai_stub.base_url}/chat/completions", judge_req)
        assert st == 200
        content = json.loads(raw)["choices"][0]["message"]["content"]
        if reason == "output_unparsable":
            with pytest.raises(json.JSONDecodeError):
                json.loads(content)
            continue
        parsed = json.loads(content)
        if reason == "schema_invalid":
            ver = verify_judge_criteria(parsed["criteria"], answers=answers_map, issued_criteria=("D1.1", "D2.2"))
            assert any(r.reason.value == "schema_invalid" for r in ver.rejected)
            continue
        ver = verify_judge_criteria(parsed["criteria"], answers=answers_map, issued_criteria=("D1.1", "D2.2"))
        if reason == "role_utterance_quoted":
            assert parsed["criteria"][0]["evidence"][0]["utteranceId"].startswith("role-")
            assert any(r.reason.value in ("role_utterance_quoted", "evidence_not_in_snapshot") for r in ver.rejected)
        else:
            if reason == "evidence_not_in_snapshot":
                assert parsed["criteria"][0]["evidence"][0]["utteranceId"] == "answer-nonexistent-999"
            assert any(r.reason.value == reason for r in ver.rejected), f"Expected rejection {reason}, got {ver.rejected}"


@pytest.mark.tier0
@pytest.mark.baseline
def test_openai_stub_asr_multipart_and_reset(openai_stub: OpenAIStubServer) -> None:
    wav_bytes = make_speech_wav(speech_sec=1.2, pause_count=1, pause_sec=0.3)
    client = ApiClient(openai_stub.base_url.removesuffix("/v1"))

    openai_stub.set_asr_mode("healthy", text="周五先交付核心流程，下周三完成完整验收。")
    st, _h, data = client.upload_multipart(
        "/v1/audio/transcriptions",
        "file",
        "speech.wav",
        "audio/wav",
        wav_bytes,
        extra_fields={"model": "whisper-1", "language": "zh"},
    )
    assert st == 200
    assert data == {"text": "周五先交付核心流程，下周三完成完整验收。"}

    rec = openai_stub.requests[-1]
    assert rec.model == "whisper-1"
    assert rec.multipart_fields.get("language") == "zh"
    assert rec.files["file"][0] == "speech.wav"
    assert rec.files["file"][2] == wav_bytes

    openai_stub.set_asr_mode(queue=["empty_text", "http_401", "http_500"])
    st1, _, d1 = client.upload_multipart("/v1/audio/transcriptions", "file", "a.wav", "audio/wav", wav_bytes, extra_fields={"model": "whisper-1"})
    assert st1 == 200 and d1 == {"text": ""}
    st2, _, _ = client.upload_multipart("/v1/audio/transcriptions", "file", "a.wav", "audio/wav", wav_bytes, extra_fields={"model": "whisper-1"})
    assert st2 == 401
    st3, _, _ = client.upload_multipart("/v1/audio/transcriptions", "file", "a.wav", "audio/wav", wav_bytes, extra_fields={"model": "whisper-1"})
    assert st3 == 500

    openai_stub.reset()
    assert openai_stub.requests == []


@pytest.mark.tier0
@pytest.mark.baseline
def test_audio_fixtures_boundaries_and_waveforms() -> None:
    speech = make_speech_wav(speech_sec=3.0, pause_count=2, pause_sec=0.6)
    meta = wav_metadata(speech)
    assert meta["channels"] == 1
    assert meta["sampwidth"] == 2
    assert meta["framerate"] == 16000
    assert abs(float(meta["duration_sec"]) - 4.2) < 0.02

    oversized = make_oversized_wav()
    over_meta = wav_metadata(oversized)
    assert over_meta["size_bytes"] > MAX_AUDIO_BYTES
    assert over_meta["duration_sec"] <= MAX_DURATION_SEC

    too_long = make_long_wav(duration_sec=121.0)
    long_meta = wav_metadata(too_long)
    assert long_meta["duration_sec"] > MAX_DURATION_SEC
    assert long_meta["size_bytes"] < MAX_AUDIO_BYTES

    assert make_spoofed_audio("mz_exe").startswith(b"MZ")
    assert make_spoofed_audio("pdf").startswith(b"%PDF-")
    assert b"audio" in make_spoofed_audio("text")


@pytest.mark.tier0
@pytest.mark.baseline
def test_receipt_tamper_jcs_parity_and_pii_scan() -> None:
    pack_digest_path = REPO_ROOT / "contracts" / "tools" / "pack_digest.py"
    spec = importlib.util.spec_from_file_location("pack_digest", pack_digest_path)
    assert spec is not None and spec.loader is not None
    pack_digest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pack_digest)

    payload = {
        "packageId": "pkg-001",
        "studyPseudonym": "P-2026-001",
        "studyArm": "intervention",
        "timepoint": "T0",
        "formId": "form_a",
        "controlledMode": True,
        "sessions": [
            {
                "sessionDigest": "a" * 64,
                "scenarioStableKey": "c01",
                "taskCode": "C01-v4",
                "releaseVersion": 4,
                "roleStableKey": "customer-liaison",
                "completedAt": "2026-11-27T12:00:00Z",
                "providerProfileId": "stub-openai",
                "quality": "complete",
                "overallScore": 78.5,
                "dimensions": {"D1": 80.0, "D2": 75.0},
                "criteria": [{"code": "D1.1", "level": 4, "weight": 1.0, "status": "observed", "evidenceQuotes": ["周五前完成"]}],
                "auxiliaryAcoustic": {"speechRateCharsPerMin": 210.5, "pauseCount": 2, "fillerWordCount": 1},
                "transcriptTurns": [{"turnIndex": 1, "rolePrompt": "请说明情况", "userConfirmedText": "周五前完成"}],
            }
        ],
    }

    import receipt_importer  # type: ignore[import-not-found]

    expected_from_importer = receipt_importer.compute_jcs_sha256(payload)
    computed = compute_jcs_sha256(payload)
    assert computed == expected_from_importer
    assert computed == pack_digest.digest_of({"content": json.loads(canonical_jcs(payload))}).removeprefix("sha256:")

    receipt = {
        "schemaVersion": "research-receipt.v1",
        "exportedAt": "2026-11-27T12:00:01Z",
        "integrity": {"algorithm": "sha256-jcs", "payloadDigest": computed},
        "payload": payload,
    }
    ok, errs = verify_receipt(receipt, forbidden_values=("alice_secret_handle",))
    assert ok is True, errs

    ok_bad_payload, errs_payload = verify_receipt(tamper_payload_byte(receipt))
    assert ok_bad_payload is False and errs_payload

    ok_bad_digest, errs_digest = verify_receipt(tamper_digest(receipt))
    assert ok_bad_digest is False and errs_digest

    leaky = {
        "email": "alice@example.com",
        "rawAudio": "data:audio/wav;base64,AAAA",
        "note": r"C:\Users\alice\Desktop\file.wav",
        "other": "alice_secret_handle",
    }
    pii_hits = scan_pii(leaky, forbidden_values=("alice_secret_handle",))
    assert any("forbidden_key:email" in h for h in pii_hits)
    assert any("raw_audio_data_uri" in h for h in pii_hits)
    assert any("windows_user_path" in h for h in pii_hits)
    assert any("forbidden_value" in h for h in pii_hits)


@pytest.mark.tier0
@pytest.mark.baseline
def test_capability_probes_all_and_skip_gate(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_capability_cache()
    results = probe_all()
    expected_keys = {
        "has_git_baseline",
        "has_root_cleanup",
        "has_c01_v4",
        "has_multislot_byok",
        "has_provider_resolver",
        "has_openai_providers",
        "has_voice_asr",
        "has_local_asr",
        "has_local_tts",
        "has_desktop_out",
        "has_18_scenarios",
        "has_weak_point_linkage",
        "has_research_receipt_cli",
        "has_full_metrics_ci_holm",
        "has_controlled_mode",
        "has_non_ascii_fallback",
        "has_tauri_bundle",
        "has_pg_binaries",
        "has_chrome_cdp",
    }
    assert expected_keys.issubset(results.keys())
    for name, res in results.items():
        assert isinstance(res, ProbeResult)
        assert res.name == name
        assert isinstance(res.available, bool)
        assert bool(res.reason.strip())

    monkeypatch.setattr("fixtures.capability.probe_capability", lambda n: ProbeResult(n, False, "simulated missing"))
    with pytest.raises(pytest.skip.Exception) as exc_info:
        require_capability("has_multislot_byok")
    assert "[capability:has_multislot_byok]" in str(exc_info.value)


@pytest.mark.tier0
@pytest.mark.baseline
def test_api_client_multi_cookie_and_headers() -> None:
    class _CookieHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Set-Cookie", "session=s123; Path=/; HttpOnly")
            self.send_header("Set-Cookie", "career_sim_session=cs456; Path=/")
            self.send_header("Set-Cookie", "csrf_token=tok789; Path=/")
            self.send_header("Content-Type", "application/json")
            body = b'{"csrfToken":"tok789"}'
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            payload = {
                "cookie": self.headers.get("Cookie", ""),
                "csrf": self.headers.get("X-CSRF-Token", ""),
                "idem": self.headers.get("Idempotency-Key", ""),
                "ifMatch": self.headers.get("If-Match", ""),
                "origin": self.headers.get("Origin", ""),
            }
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), _CookieHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        client = ApiClient(f"http://127.0.0.1:{port}")
        token = client.csrf()
        assert token == "tok789"
        assert client.cookies == {"session": "s123", "career_sim_session": "cs456", "csrf_token": "tok789"}

        st, _h, echo = client.write(
            "POST",
            "/api/v1/sessions",
            {"scenario": "c01"},
            if_match=3,
            idempotency_key="idem-12345678",
            csrf_token=token,
        )
        assert st == 200
        assert "session=s123" in echo["cookie"]
        assert "career_sim_session=cs456" in echo["cookie"]
        assert echo["csrf"] == "tok789"
        assert echo["idem"] == "idem-12345678"
        assert echo["ifMatch"] == "3"
        assert echo["origin"] == f"http://127.0.0.1:{port}"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.tier0
@pytest.mark.baseline
def test_run_e2e_cli_and_require_ready_gate() -> None:
    child_env = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    with tempfile.TemporaryDirectory(
        prefix=f"cs_e2e_cli_t0_{os.getpid()}_",
        ignore_cleanup_errors=True,
    ) as tmp:
        tmp_dir = Path(tmp)
        json_out = tmp_dir / "t0-report.json"
        xml_out = tmp_dir / "t0-junit.xml"
        proc = subprocess.run(
            [
                sys.executable,
                str(SUITE_DIR / "run_e2e.py"),
                "--tier",
                "0",
                "-k",
                "test_ports_allocation_and_open_check",
                "--json-report",
                str(json_out),
                "--junit-xml",
                str(xml_out),
            ],
            cwd=REPO_ROOT,
            env=child_env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        assert json_out.is_file()
        assert xml_out.is_file()

        summary = json.loads(json_out.read_text(encoding="utf-8"))
        assert summary["exitCode"] == 0
        assert summary["counts"]["passed"] == 1
        assert summary["capabilitySkips"] == []
        ET.parse(xml_out)

        # Verify --require-ready fails with non-zero exit code when any capability skips
        probe_dir = tmp_dir / f"fake_tier_{os.getpid()}_{uuid.uuid4().hex[:6]}"
        probe_dir.mkdir()
        (probe_dir / "conftest.py").write_text(
            "import importlib.util\n"
            f"_spec = importlib.util.spec_from_file_location('e2e_root_conftest', r'{SUITE_DIR / 'conftest.py'}')\n"
            "_mod = importlib.util.module_from_spec(_spec)\n"
            "_spec.loader.exec_module(_mod)\n"
            "pytest_addoption = _mod.pytest_addoption\n"
            "pytest_configure = _mod.pytest_configure\n"
            "pytest_runtest_setup = _mod.pytest_runtest_setup\n"
            "pytest_runtest_makereport = _mod.pytest_runtest_makereport\n"
            "pytest_sessionfinish = _mod.pytest_sessionfinish\n",
            encoding="utf-8",
        )
        probe_file = probe_dir / f"test_cap_skip_{os.getpid()}_{uuid.uuid4().hex[:6]}.py"
        probe_file.write_text(
            "import pytest\n"
            "@pytest.mark.requires_capability('has_multislot_byok')\n"
            "def test_gated():\n"
            "    assert True\n",
            encoding="utf-8",
        )
        gate_json = tmp_dir / "gate.json"
        gate_env = dict(child_env)
        gate_env["CAREER_SIM_E2E_NO_PROBE_CACHE"] = "1"
        gate_script = (
            "import os, sys; "
            "os.environ['PYTHONDONTWRITEBYTECODE'] = '1'; "
            "os.environ['CAREER_SIM_E2E_NO_PROBE_CACHE'] = '1'; "
            "sys.path.append(r'" + str(SUITE_DIR) + "'); "
            "import fixtures.capability as cap, run_e2e; "
            "cap._PROBES['has_multislot_byok'] = lambda: cap.ProbeResult('has_multislot_byok', False, 'forced missing'); "
            "run_e2e.TIER_DIRS['1'] = r'" + str(probe_dir) + "'; "
            "raise SystemExit(run_e2e.main(['--tier', '1', '--require-ready', '--json-report', r'" + str(gate_json) + "']))"
        )
        gate_proc = subprocess.run(
            [sys.executable, "-c", gate_script],
            cwd=REPO_ROOT,
            env=gate_env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        assert gate_proc.returncode != 0, f"stdout:\n{gate_proc.stdout}\nstderr:\n{gate_proc.stderr}"
        gate_data = json.loads(gate_json.read_text(encoding="utf-8"))
        assert gate_data["exitCode"] != 0, f"gate_data={gate_data}\nstdout:\n{gate_proc.stdout}\nstderr:\n{gate_proc.stderr}"
        assert len(gate_data["capabilitySkips"]) == 1, f"gate_data={gate_data}\nstdout:\n{gate_proc.stdout}\nstderr:\n{gate_proc.stderr}"
        assert gate_data["capabilitySkips"][0]["capability"] == "has_multislot_byok"


@pytest.mark.tier0
@pytest.mark.baseline
@pytest.mark.postgres
@pytest.mark.slow
def test_pg_harness_lifecycle() -> None:
    require_capability("has_pg_binaries")
    import psycopg

    runtime_dir: Path
    port: int
    with IsolatedPostgres() as pg:
        runtime_dir = pg.runtime_dir
        port = pg.port
        assert str(runtime_dir).isascii()
        assert pg.is_listening() is True

        conninfo = f"host=127.0.0.1 port={pg.port} user=postgres dbname={pg.database}"
        with psycopg.connect(conninfo) as conn:
            val = conn.execute("SELECT 1").scalar_one() if hasattr(conn.execute("SELECT 1"), "scalar_one") else conn.execute("SELECT 1").fetchone()[0]
            assert val == 1
            alembic_row = conn.execute("SELECT version_num FROM alembic_version").fetchone()
            assert alembic_row is not None and alembic_row[0]
            rel_count = conn.execute("SELECT count(*) FROM releases").fetchone()[0]
            assert rel_count >= 1

        sub_url = pg.create_database("career_sim_e2e_sub", migrate=True, seed_mode=None)
        assert sub_url.endswith("/career_sim_e2e_sub")

        all_url = pg.create_database("career_sim_e2e_all", migrate=True, seed_mode="all")
        assert all_url.endswith("/career_sim_e2e_all")
        all_conninfo = f"host=127.0.0.1 port={pg.port} user=postgres dbname=career_sim_e2e_all"
        with psycopg.connect(all_conninfo) as conn:
            rel_all_count = conn.execute("SELECT count(*) FROM releases").fetchone()[0]
            assert rel_all_count >= 1
        leftover_assembled = list((runtime_dir / "tmp").glob("assembled_*.json"))
        assert leftover_assembled == []

    assert not runtime_dir.exists()
    assert is_port_open("127.0.0.1", port) is False


@pytest.mark.tier0
@pytest.mark.baseline
def test_receipt_tamper_zero_floats_and_snake_case_pii() -> None:
    pack_digest_path = REPO_ROOT / "contracts" / "tools" / "pack_digest.py"
    spec = importlib.util.spec_from_file_location("pack_digest_edge", pack_digest_path)
    assert spec is not None and spec.loader is not None
    pack_digest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pack_digest)

    import receipt_importer  # type: ignore[import-not-found]

    edge_payload = {
        "zero": 0.0,
        "negZero": -0.0,
        "wholeFloat": 80.0,
        "zeroInt": 0,
        "flagTrue": True,
        "flagFalse": False,
        "nested": {"cjk": "中文测试", "emoji": "😀", "totalPauseSec": 0.0},
    }
    expected_rfc8785 = (
        '{"flagFalse":false,"flagTrue":true,"negZero":0,'
        '"nested":{"cjk":"中文测试","emoji":"😀","totalPauseSec":0},'
        '"wholeFloat":80,"zero":0,"zeroInt":0}'
    )
    actual_jcs = canonical_jcs(edge_payload)
    assert actual_jcs == expected_rfc8785
    assert actual_jcs == receipt_importer.canonical_jcs(edge_payload)
    assert pack_digest.canonical({"negZero": -0.0}) == '{"negZero":0}'

    for bad_float in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(ValueError):
            canonical_jcs({"bad": bad_float})
        with pytest.raises(ValueError):
            pack_digest.canonical({"bad": bad_float})

    snake_pii = {
        "user_name": "alice",
        "real_name": "Alice Zhang",
        "local_path": "/data/local",
        "phone_number": "13800000000",
        "email_address": "alice@example.com",
        "file_path": "/tmp/a.wav",
    }
    hits = scan_pii(snake_pii)
    for k in snake_pii:
        assert f"forbidden_key:{k}" in hits


@pytest.mark.tier0
@pytest.mark.baseline
def test_openai_stub_overlapping_unique_quote_and_cross_segment_repeat(openai_stub: OpenAIStubServer) -> None:
    from career_sim.domain.evidence import AnswerSegments, verify_judge_criteria

    long_rep = "哈哈" * 62 + "唯一收尾"
    judge_prompt = json.dumps(
        {
            "snapshotId": "22222222-2222-4222-8222-222222222222",
            "scenarioStableKey": "c01",
            "issuedCriteria": ["D1.1"],
            "confirmedAnswers": [
                {"utteranceId": "answer-01", "segments": [{"segmentId": "s1", "text": long_rep}]},
            ],
        },
        ensure_ascii=False,
    )
    req = {"model": "gpt-judge-test", "messages": [{"role": "user", "content": judge_prompt}], "temperature": 0.1}
    openai_stub.set_judge_mode("healthy", model="gpt-judge-test")
    st, _h, raw = _http_post_json(f"{openai_stub.base_url}/chat/completions", req)
    assert st == 200
    parsed = json.loads(json.loads(raw)["choices"][0]["message"]["content"])
    answers_map = {"answer-01": AnswerSegments.build("answer-01", long_rep, {"s1": long_rep})}
    ver = verify_judge_criteria(parsed["criteria"], answers=answers_map, issued_criteria=("D1.1",))
    assert len(ver.accepted) == 1 and len(ver.rejected) == 0

    # Cross-segment repeat lookup: segment 1 has no repeated chars, segment 2 has repeated "方"
    seg1_unique = "我周五前完成。"
    seg2_repeat = "方案A与方案B确认。"
    cross_prompt = json.dumps(
        {
            "snapshotId": "33333333-3333-4333-8333-333333333333",
            "scenarioStableKey": "c01",
            "issuedCriteria": ["D1.1"],
            "confirmedAnswers": [
                {"utteranceId": "answer-01", "segments": [{"segmentId": "s1", "text": seg1_unique}]},
                {"utteranceId": "answer-02", "segments": [{"segmentId": "s1", "text": seg2_repeat}]},
            ],
        },
        ensure_ascii=False,
    )
    openai_stub.set_judge_mode("quote_not_unique", model="gpt-judge-test")
    st2, _h2, raw2 = _http_post_json(
        f"{openai_stub.base_url}/chat/completions",
        {"model": "gpt-judge-test", "messages": [{"role": "user", "content": cross_prompt}], "temperature": 0.1},
    )
    assert st2 == 200
    parsed2 = json.loads(json.loads(raw2)["choices"][0]["message"]["content"])
    cross_answers = {
        "answer-01": AnswerSegments.build("answer-01", seg1_unique, {"s1": seg1_unique}),
        "answer-02": AnswerSegments.build("answer-02", seg2_repeat, {"s1": seg2_repeat}),
    }
    ver2 = verify_judge_criteria(parsed2["criteria"], answers=cross_answers, issued_criteria=("D1.1",))
    assert any(r.reason.value == "quote_not_unique" for r in ver2.rejected)

    # No repeated character at all must raise ValueError / return 500 instead of silently emitting "的"
    with pytest.raises(ValueError):
        _pick_repeated_char(seg1_unique)
    no_rep_prompt = json.dumps(
        {
            "snapshotId": "44444444-4444-4444-8444-444444444444",
            "scenarioStableKey": "c01",
            "issuedCriteria": ["D1.1"],
            "confirmedAnswers": [
                {"utteranceId": "answer-01", "segments": [{"segmentId": "s1", "text": seg1_unique}]},
            ],
        },
        ensure_ascii=False,
    )
    openai_stub.set_judge_mode("quote_not_unique", model="gpt-judge-test")
    st3, _h3, _raw3 = _http_post_json(
        f"{openai_stub.base_url}/chat/completions",
        {"model": "gpt-judge-test", "messages": [{"role": "user", "content": no_rep_prompt}], "temperature": 0.1},
    )
    assert st3 == 500


@pytest.mark.tier0
@pytest.mark.baseline
def test_api_client_cookie_deletion() -> None:
    class _CookieDeleteHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(200)
            if self.path == "/logout":
                self.send_header("Set-Cookie", "session=; Max-Age=0; Path=/; HttpOnly")
                self.send_header("Set-Cookie", "csrf_token=; Path=/")
            else:
                self.send_header("Set-Cookie", "session=s_init; Path=/; HttpOnly")
                self.send_header("Set-Cookie", "csrf_token=tok_init; Path=/")
            body = b'{"ok":true}'
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = HTTPServer(("127.0.0.1", 0), _CookieDeleteHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        client = ApiClient(f"http://127.0.0.1:{srv.server_address[1]}")
        client.request("GET", "/login")
        assert client.cookies == {"session": "s_init", "csrf_token": "tok_init"}
        client.request("GET", "/logout")
        assert "session" not in client.cookies
        assert "csrf_token" not in client.cookies
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.tier0
@pytest.mark.baseline
def test_supervisor_discovers_runtime_json_without_data_dir() -> None:
    with tempfile.TemporaryDirectory(prefix="cs_e2e_sup_disc_") as tmp:
        tmp_dir = Path(tmp)
        fake_pkg = tmp_dir / "fake_pkg" / "career_sim"
        fake_pkg.mkdir(parents=True)
        fallback_root = tmp_dir / "fallback_root"
        fallback_root.mkdir()
        (fake_pkg / "__init__.py").write_text("", encoding="utf-8")
        (fake_pkg / "__main__.py").write_text(
            "import json, sys, threading\n"
            "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
            "from pathlib import Path\n"
            "class H(BaseHTTPRequestHandler):\n"
            "    def log_message(self, *a): return\n"
            "    def do_GET(self):\n"
            "        b = b'{\"status\":\"ok\"}'\n"
            "        self.send_response(200)\n"
            "        self.send_header('Content-Type', 'application/json')\n"
            "        self.send_header('Content-Length', str(len(b)))\n"
            "        self.end_headers()\n"
            "        self.wfile.write(b)\n"
            "srv = HTTPServer(('127.0.0.1', 0), H)\n"
            "t = threading.Thread(target=srv.serve_forever, daemon=True)\n"
            "t.start()\n"
            "target = Path(r'" + str(fallback_root) + "') / 'hash1234'\n"
            "target.mkdir(parents=True, exist_ok=True)\n"
            "(target / 'runtime.json').write_text(json.dumps({'port': srv.server_address[1], 'pgPort': 55432, 'resolvedDataDir': str(target)}), encoding='utf-8')\n"
            "for line in sys.stdin:\n"
            "    if line.strip() == 'shutdown':\n"
            "        break\n"
            "srv.shutdown()\n"
            "srv.server_close()\n",
            encoding="utf-8",
        )
        pg_bin = tmp_dir / "pg_bin"
        pg_bin.mkdir()

        with PlatformProcessHarness() as harness:
            handle = harness.start_supervisor(
                data_dir=None,
                pg_bin=pg_bin,
                runtime_search_dirs=[fallback_root],
                extra_env={"PYTHONPATH": str(tmp_dir / "fake_pkg")},
                timeout=15.0,
            )
            assert handle.data_dir == fallback_root / "hash1234"
            assert handle.runtime_info["port"] == handle.api_port
            rc = handle.shutdown_graceful(timeout=10.0)
            assert rc == 0


@pytest.mark.tier0
@pytest.mark.baseline
def test_pg_harness_catalog_resolution_and_parts_assembly() -> None:
    catalog_path = REPO_ROOT / "content" / "catalog.json"
    paths = _resolve_catalog_pack_paths(catalog_path)
    assert len(paths) >= 1
    assert any(p.name == "release.c01.json" for p in paths)

    with tempfile.TemporaryDirectory(prefix="cs_e2e_assemble_") as tmp:
        tmp_dir = Path(tmp)
        assembled_path, is_ephemeral = _assemble_manifest_if_needed(paths[0], tmp_dir)
        assert is_ephemeral is True
        assert assembled_path.is_file()
        assembled = json.loads(assembled_path.read_text(encoding="utf-8"))
        assert "parts" not in assembled
        assert set(assembled["content"].keys()) >= {"role", "scenario", "rubric", "prompt", "scorerPolicy"}

        bad_catalog = tmp_dir / "bad_catalog.json"
        bad_catalog.write_text(
            json.dumps({"packs": [{"stableKey": "missing", "path": "missing/release.missing.json", "status": "published"}]}),
            encoding="utf-8",
        )
        with pytest.raises(FileNotFoundError):
            _resolve_catalog_pack_paths(bad_catalog)


@pytest.mark.tier0
@pytest.mark.baseline
def test_browser_cdp_help_and_optional_smoke() -> None:
    cdp_script = SUITE_DIR / "fixtures" / "browser_cdp.mjs"
    help_proc = subprocess.run(
        ["node", str(cdp_script), "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert help_proc.returncode == 0
    assert "smoke_shell" in help_proc.stdout
    assert "--runtime-json" in help_proc.stdout
    assert "--handle" in help_proc.stdout
    assert "--password" in help_proc.stdout
    assert "--mic-mode" in help_proc.stdout
    assert "--audio-file" in help_proc.stdout

    if not has_capability("has_chrome_cdp"):
        return

    class _SmokeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            html = b"<!doctype html><html><body><main id='main'><h1>Career Sim Smoke</h1></main></body></html>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)

    srv = HTTPServer(("127.0.0.1", 0), _SmokeHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        port = srv.server_address[1]
        proc = subprocess.run(
            ["node", str(cdp_script), "--url", f"http://127.0.0.1:{port}", "--scenario", "smoke_shell"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        result = json.loads(proc.stdout)
        assert result["ok"] is True
        assert result["scenario"] == "smoke_shell"
    finally:
        srv.shutdown()
        srv.server_close()


@pytest.mark.tier0
@pytest.mark.baseline
def test_poll_until_diagnostics_and_fail_fast() -> None:
    calls = {"count": 0}

    def _refused() -> None:
        calls["count"] += 1
        raise ConnectionRefusedError(10061, "Connection refused")

    with pytest.raises(ConnectionRefusedError) as exc_info:
        ApiClient.poll_until(
            _refused,
            timeout=10.0,
            interval=0.01,
            diag_fn=lambda: "supervisor_poll=1 api.log tail",
            max_connection_refused=3,
        )
    assert calls["count"] == 3
    assert "supervisor_poll=1 api.log tail" in str(exc_info.value)

    with pytest.raises(RuntimeError, match="Supervisor process exited unexpectedly"):
        ApiClient.poll_until(
            lambda: None,
            timeout=10.0,
            interval=0.01,
            abort_fn=lambda: "Supervisor process exited unexpectedly with returncode=1",
        )


@pytest.mark.tier0
@pytest.mark.baseline
def test_audio_fixtures_extended_r1_boundaries() -> None:
    assert make_empty_audio() == b""

    silence = make_silence_wav(duration_sec=0.5)
    sil_meta = verify_wav_bytes(silence, min_duration_sec=0.4, require_non_silent=False)
    assert sil_meta["rms"] == 0.0 and sil_meta["peak"] == 0
    with pytest.raises(ValueError, match="silent"):
        verify_wav_bytes(silence, require_non_silent=True)

    assert make_corrupt_wav("truncated_header").startswith(b"RIFF")
    zero_frames = make_corrupt_wav("zero_frames")
    assert wav_metadata(zero_frames)["nframes"] == 0
    with pytest.raises(ValueError):
        verify_wav_bytes(zero_frames)
    bad_fmt = make_corrupt_wav("bad_fmt")
    assert bad_fmt.startswith(b"RIFF")
    with pytest.raises(Exception):
        verify_wav_bytes(bad_fmt)

    assert make_corrupt_mp3("id3_garbage").startswith(b"ID3")
    assert make_corrupt_mp3("mpeg_sync_garbage").startswith(b"\xff\xfb")
    assert make_corrupt_mp3("wav_as_mp3").startswith(b"RIFF")

    speech_meta = verify_wav_bytes(make_speech_wav(speech_sec=0.5, pause_count=0), min_duration_sec=0.4)
    assert speech_meta["framerate"] == 16000 and speech_meta["rms"] > 0

    spoken = make_spoken_zh_wav()
    spoken_meta = verify_wav_bytes(spoken, min_duration_sec=0.2, require_non_silent=True)
    assert spoken_meta["channels"] == 1 and spoken_meta["sampwidth"] == 2 and spoken_meta["framerate"] == 16000
    assert make_spoken_zh_wav() == spoken


@pytest.mark.tier0
@pytest.mark.baseline
def test_has_git_baseline_probe_and_strict_untracked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = tmp_path / "mini_repo"
    repo.mkdir()
    for cmd in (
        ["git", "init"],
        ["git", "config", "user.email", "qa@example.com"],
        ["git", "config", "user.name", "QA Tester"],
    ):
        r = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, check=False)
        assert r.returncode == 0, r.stderr

    (repo / "README.md").write_text("init\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    monkeypatch.delenv("CAREER_SIM_E2E_STRICT_UNTRACKED", raising=False)
    ok, _reason, untracked = check_git_baseline_cleanliness(repo)
    assert ok is True and untracked == []

    # Untracked docs file is benign by default, rejected under strict mode
    docs_dir = repo / "docs"
    docs_dir.mkdir()
    (docs_dir / "manual-test-plan.md").write_text("# plan\n", encoding="utf-8")
    ok_doc, _r_doc, u_doc = check_git_baseline_cleanliness(repo)
    assert ok_doc is True and u_doc == ["docs/manual-test-plan.md"]

    monkeypatch.setenv("CAREER_SIM_E2E_STRICT_UNTRACKED", "1")
    ok_strict, r_strict, _ = check_git_baseline_cleanliness(repo)
    assert ok_strict is False and "CAREER_SIM_E2E_STRICT_UNTRACKED=1" in r_strict
    monkeypatch.delenv("CAREER_SIM_E2E_STRICT_UNTRACKED", raising=False)

    # Non-ASCII docs file is allowed when not strict, while non-ASCII root file is rejected
    (docs_dir / "测试文档.md").write_text("# 中文文档\n", encoding="utf-8")
    ok_zh_doc, _r_zh_doc, u_zh_doc = check_git_baseline_cleanliness(repo)
    assert ok_zh_doc is True and "docs/测试文档.md" in u_zh_doc
    (docs_dir / "测试文档.md").unlink()

    (repo / "测试根目录.txt").write_text("root stray\n", encoding="utf-8")
    ok_zh_root, r_zh_root, u_zh_root = check_git_baseline_cleanliness(repo)
    assert ok_zh_root is False and "Forbidden" in r_zh_root
    assert "测试根目录.txt" in u_zh_root
    (repo / "测试根目录.txt").unlink()

    # Untracked top-level scratch directory at repo root is rejected even without strict mode
    stray_dir = repo / "测试子目录"
    stray_dir.mkdir()
    (stray_dir / "inner.txt").write_text("nested stray\n", encoding="utf-8")
    ok_stray_dir, r_stray_dir, u_stray_dir = check_git_baseline_cleanliness(repo)
    assert ok_stray_dir is False and "Forbidden" in r_stray_dir
    assert "测试子目录/inner.txt" in u_stray_dir
    (stray_dir / "inner.txt").unlink()
    stray_dir.rmdir()

    # Forbidden temp/stray artifacts fail even without strict mode
    (docs_dir / "scratch.tmp").write_text("x", encoding="utf-8")
    ok_tmp, r_tmp, _ = check_git_baseline_cleanliness(repo)
    assert ok_tmp is False and "Forbidden" in r_tmp
    (docs_dir / "scratch.tmp").unlink()

    agents_dir = repo / ".agents"
    agents_dir.mkdir()
    (agents_dir / "note.md").write_text("x", encoding="utf-8")
    ok_agents, r_agents, _ = check_git_baseline_cleanliness(repo)
    assert ok_agents is False and "Forbidden" in r_agents
    (agents_dir / "note.md").unlink()
    agents_dir.rmdir()

    # Tracked modification always fails
    (repo / "README.md").write_text("dirty\n", encoding="utf-8")
    ok_dirty, r_dirty, _ = check_git_baseline_cleanliness(repo)
    assert ok_dirty is False and "Tracked files" in r_dirty

    # Real repo probe runs without throwing
    clear_capability_cache()
    res = probe_capability("has_git_baseline")
    assert isinstance(res, ProbeResult)


@pytest.mark.tier0
@pytest.mark.baseline
def test_openai_stub_timeout_disconnect_clean_stderr(
    openai_stub: OpenAIStubServer, capsys: pytest.CaptureFixture[str]
) -> None:
    import time

    probe_payload = {
        "model": "gpt-probe-timeout",
        "messages": [{"role": "user", "content": "Reply with OK."}],
        "max_tokens": 16,
        "stream": False,
    }
    openai_stub.set_probe_mode("timeout", delay_sec=0.35)
    with pytest.raises((urllib.error.URLError, TimeoutError, socket.timeout)):
        _http_post_json(f"{openai_stub.base_url}/chat/completions", probe_payload, timeout=0.05)

    openai_stub.set_asr_mode("timeout", delay_sec=0.35)
    client = ApiClient(openai_stub.base_url.removesuffix("/v1"))
    wav = make_speech_wav(speech_sec=0.5, pause_count=0)
    with pytest.raises((urllib.error.URLError, TimeoutError, socket.timeout, OSError)):
        req = urllib.request.Request(
            f"{openai_stub.base_url}/audio/transcriptions",
            data=wav,
            headers={"Content-Type": "audio/wav"},
            method="POST",
        )
        _NO_PROXY_OPENER.open(req, timeout=0.05)

    time.sleep(0.5)
    captured = capsys.readouterr()
    assert "WinError 10053" not in captured.err
    assert "ConnectionAbortedError" not in captured.err
    assert "Traceback" not in captured.err


@pytest.mark.tier0
@pytest.mark.baseline
def test_capability_local_asr_tts_and_desktop_out_probes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import types
    import fixtures.capability as cap

    # 1. has_desktop_out checks apps/desktop/out/index.html + practice/(index.html|.html)
    fake_desktop = tmp_path / "desktop"
    monkeypatch.setattr(cap, "DESKTOP_ROOT", fake_desktop)
    clear_capability_cache()
    assert cap._probe_has_desktop_out().available is False

    out_dir = fake_desktop / "out"
    out_dir.mkdir(parents=True)
    (out_dir / "index.html").write_text("<html></html>", encoding="utf-8")
    assert cap._probe_has_desktop_out().available is False

    (out_dir / "practice").mkdir()
    (out_dir / "practice" / "index.html").write_text("<html></html>", encoding="utf-8")
    assert cap._probe_has_desktop_out().available is True
    (out_dir / "practice" / "index.html").unlink()
    (out_dir / "practice.html").write_text("<html></html>", encoding="utf-8")
    assert cap._probe_has_desktop_out().available is True

    # 2. _probe_has_local_tts (instantiates WindowsLocalTtsProvider and checks OpenAPI + voice_capabilities)
    class _FakeTtsBase:
        pass

    class _FakeWinTtsReady:
        def is_available(self) -> bool:
            return True

    class _FakeWinTtsUnavailable:
        def is_available(self) -> bool:
            return False

    class _FakeLocalAsrReady:
        def is_model_ready(self) -> tuple[bool, str | None]:
            return (True, None)

    class _FakeLocalAsrNotReady:
        def is_model_ready(self) -> tuple[bool, str | None]:
            return (False, "model_not_cached:missing")

    def _make_resolver_cls(caps_payload: dict[str, object]) -> type:
        class _FakeResolver:
            def __init__(self, settings: object) -> None:
                self.settings = settings

            def voice_capabilities(self, session: object, *, principal_id: object = None) -> dict[str, object]:
                return dict(caps_payload)

        return _FakeResolver

    fake_config = types.SimpleNamespace(Settings=lambda **kw: types.SimpleNamespace(**kw))

    def _patch_modules(
        *,
        openapi_paths: dict[str, object],
        win_tts_cls: type,
        local_asr_cls: type,
        caps_payload: dict[str, object],
    ) -> None:
        resolver_cls = _make_resolver_cls(caps_payload)
        fake_providers = types.SimpleNamespace(
            TtsProvider=_FakeTtsBase,
            WindowsLocalTtsProvider=win_tts_cls,
            LocalAsrProvider=local_asr_cls,
            ProviderResolver=resolver_cls,
        )
        fake_map = {
            "career_sim.providers": fake_providers,
            "career_sim.config": fake_config,
        }
        monkeypatch.setattr(cap, "_get_openapi", lambda: {"paths": openapi_paths})
        monkeypatch.setattr(cap.importlib, "import_module", lambda name: fake_map[name])

    # TTS False: missing OpenAPI path
    _patch_modules(
        openapi_paths={},
        win_tts_cls=_FakeWinTtsReady,
        local_asr_cls=_FakeLocalAsrReady,
        caps_payload={"local_tts_available": True, "active_asr_mode": "local", "local_asr_available": True, "local_asr_ready": True},
    )
    assert cap._probe_has_local_tts().available is False

    # TTS False: instance.is_available() returns False
    _patch_modules(
        openapi_paths={"/api/v1/sessions/{sessionId}/tts": {"post": {}}},
        win_tts_cls=_FakeWinTtsUnavailable,
        local_asr_cls=_FakeLocalAsrReady,
        caps_payload={"local_tts_available": True, "active_asr_mode": "local", "local_asr_available": True, "local_asr_ready": True},
    )
    assert cap._probe_has_local_tts().available is False

    # TTS False: ProviderResolver.voice_capabilities reports local_tts_available=False
    _patch_modules(
        openapi_paths={"/api/v1/sessions/{sessionId}/tts": {"post": {}}},
        win_tts_cls=_FakeWinTtsReady,
        local_asr_cls=_FakeLocalAsrReady,
        caps_payload={"local_tts_available": False, "active_asr_mode": "local", "local_asr_available": True, "local_asr_ready": True},
    )
    assert cap._probe_has_local_tts().available is False

    # TTS True
    _patch_modules(
        openapi_paths={"/api/v1/sessions/{sessionId}/tts": {"post": {}}},
        win_tts_cls=_FakeWinTtsReady,
        local_asr_cls=_FakeLocalAsrReady,
        caps_payload={"local_tts_available": True, "active_asr_mode": "local", "local_asr_available": True, "local_asr_ready": True},
    )
    assert cap._probe_has_local_tts().available is True

    # 3. _probe_has_local_asr (True and False branches including tuple (False, err) handling)
    assert cap._probe_has_local_asr().available is True

    _patch_modules(
        openapi_paths={},
        win_tts_cls=_FakeWinTtsReady,
        local_asr_cls=_FakeLocalAsrNotReady,
        caps_payload={"active_asr_mode": "local", "local_asr_available": True, "local_asr_ready": True},
    )
    res_not_ready = cap._probe_has_local_asr()
    assert res_not_ready.available is False and "model_not_cached" in res_not_ready.reason

    _patch_modules(
        openapi_paths={},
        win_tts_cls=_FakeWinTtsReady,
        local_asr_cls=_FakeLocalAsrReady,
        caps_payload={"active_asr_mode": "mock", "local_asr_available": True, "local_asr_ready": True},
    )
    assert cap._probe_has_local_asr().available is False

    _patch_modules(
        openapi_paths={},
        win_tts_cls=_FakeWinTtsReady,
        local_asr_cls=_FakeLocalAsrReady,
        caps_payload={"active_asr_mode": "local", "local_asr_available": True, "local_asr_ready": False},
    )
    assert cap._probe_has_local_asr().available is False
