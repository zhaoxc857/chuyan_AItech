"""Shared helpers, OpenAPI adapters, credential cleanup, and research utilities for Tier 4 real-world E2E tests."""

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
from urllib.parse import quote

from fixtures.app_harness import ApiClient, PlatformProcessHarness
from fixtures.pg_harness import IsolatedPostgres
from stubs.openai_stub import OpenAIStubServer

REPO_ROOT = Path(__file__).resolve().parents[3]
RESEARCH_DIR = REPO_ROOT / "research"
CONTENT_DIR = REPO_ROOT / "content"
CONTRACTS_DIR = REPO_ROOT / "contracts"

STANDARD_DIMENSIONS: tuple[str, ...] = ("D1", "D2", "D3", "D4", "D5", "D6")
ALL_18_INDICATORS: frozenset[str] = frozenset(
    f"D{dim}.{idx}" for dim in range(1, 7) for idx in range(1, 4)
)
ALL_18_SORTED: tuple[str, ...] = tuple(sorted(ALL_18_INDICATORS))

DEFAULT_NOTICE_VERSION = "1.0.0"
DEFAULT_TEST_PASSWORD = "Qa-T4-Pass-2026!"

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

_BYOK_TARGET_RE = re.compile(r"career-sim/byok/[A-Za-z0-9._-]+")


def register_account(
    client: ApiClient,
    prefix: str = "t4u",
    password: str = DEFAULT_TEST_PASSWORD,
) -> tuple[str, str]:
    """Register a unique local account matching `^[a-z][a-z0-9_-]{2,31}$`."""
    clean_prefix = "".join(ch for ch in prefix.lower() if ch.isalnum() or ch in ("_", "-"))
    if not clean_prefix or not clean_prefix[0].isalpha():
        clean_prefix = "t4u"
    handle = f"{clean_prefix[:18]}_{uuid.uuid4().hex[:8]}"
    status, _headers, body = client.register(handle, password)
    assert status == 201, f"register failed ({status}): {body}"
    return handle, password


def grant_consents(
    client: ApiClient,
    *purposes: str,
    notice_version: str = DEFAULT_NOTICE_VERSION,
) -> None:
    """Grant one or more consent purposes explicitly including required `noticeVersion`."""
    for purpose in purposes:
        token = client.csrf()
        status, _headers, body = client.write(
            "PUT",
            f"/api/v1/me/consents/{purpose}",
            {"granted": True, "noticeVersion": notice_version},
            idempotency_key=client.new_key(),
            csrf_token=token,
        )
        assert status == 200, f"grant_consent({purpose}) -> {status}: {body}"


def start_stubbed_stack_with_db(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    openai_stub: OpenAIStubServer | None = None,
    *,
    db_name: str,
    seed_mode: str = "default",
    provider_mode: str = "byok",
    set_stub_base_url: bool = True,
    ui_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[PlatformProcessHarness, ApiClient, str]:
    """Create an isolated DB and start API + Worker, returning `(harness, client, db_url)`."""
    unique_db = f"{db_name}_{uuid.uuid4().hex[:6]}"
    db_url = pg_instance.create_database(unique_db, migrate=True, seed_mode=seed_mode)
    merged_env = {"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"}
    if extra_env:
        merged_env.update(extra_env)
    stub_url = openai_stub.base_url if (openai_stub is not None and set_stub_base_url) else None
    harness: PlatformProcessHarness = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=stub_url,
        ui_dir=ui_dir,
        provider_mode=provider_mode,
        extra_env=merged_env,
    )
    return harness, ApiClient(harness.base_url), db_url


def start_stubbed_stack(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    openai_stub: OpenAIStubServer | None = None,
    *,
    db_name: str,
    seed_mode: str = "default",
    provider_mode: str = "byok",
    set_stub_base_url: bool = True,
    ui_dir: Path | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[PlatformProcessHarness, ApiClient]:
    """Create an isolated DB and start API + Worker with optional `openai_stub` base URL."""
    harness, client, _db_url = start_stubbed_stack_with_db(
        pg_instance,
        app_server_factory,
        openai_stub,
        db_name=db_name,
        seed_mode=seed_mode,
        provider_mode=provider_mode,
        set_stub_base_url=set_stub_base_url,
        ui_dir=ui_dir,
        extra_env=extra_env,
    )
    return harness, client


def fetch_openapi(client: ApiClient) -> dict[str, Any]:
    """Fetch live OpenAPI specification from running FastAPI instance."""
    status, _headers, body = client.request("GET", "/openapi.json")
    assert status == 200 and isinstance(body, dict), f"GET /openapi.json -> {status}: {body}"
    return body


def _resolve_schema_ref(openapi: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    if "$ref" not in schema:
        return schema
    ref = str(schema["$ref"])
    if not ref.startswith("#/"):
        return schema
    node: Any = openapi
    for part in ref[2:].split("/"):
        if isinstance(node, dict) and part in node:
            node = node[part]
        else:
            return schema
    return node if isinstance(node, dict) else schema


def _detect_byok_revision_field(client: ApiClient) -> str:
    """Inspect live OpenAPI for whether PUT /me/model-connections/{slot} uses expectedRevision or revision."""
    try:
        openapi = fetch_openapi(client)
        op = (
            openapi.get("paths", {})
            .get("/api/v1/me/model-connections/{slot}", {})
            .get("put", {})
        )
        req_schema = (
            op.get("requestBody", {})
            .get("content", {})
            .get("application/json", {})
            .get("schema", {})
        )
        resolved = _resolve_schema_ref(openapi, req_schema)
        props = resolved.get("properties", {})
        if "expectedRevision" in props and "revision" not in props:
            return "expectedRevision"
        if "revision" in props and "expectedRevision" not in props:
            return "revision"
        if "expectedRevision" in props:
            return "expectedRevision"
    except Exception:
        pass
    return "expectedRevision"


def get_byok_slots(client: ApiClient) -> dict[str, Any]:
    status, _headers, body = client.request("GET", "/api/v1/me/model-connections")
    assert status == 200 and isinstance(body, dict), f"GET /me/model-connections -> {status}: {body}"
    return body


def put_byok_slot(
    client: ApiClient,
    slot: str,
    *,
    protocol: str,
    base_url: str,
    model_id: str,
    api_key: str | None = None,
    copy_key_from_slot: str | None = None,
    revision: int = 0,
) -> dict[str, Any]:
    """Configure a single BYOK slot (`actor`, `judge`, `asr`)."""
    rev_field = _detect_byok_revision_field(client)
    payload: dict[str, Any] = {
        "protocol": protocol,
        "baseUrl": base_url,
        "modelId": model_id,
        rev_field: revision,
    }
    if api_key is not None:
        payload["apiKey"] = api_key
    if copy_key_from_slot is not None:
        payload["copyKeyFromSlot"] = copy_key_from_slot

    token = client.csrf()
    status, _headers, body = client.write(
        "PUT",
        f"/api/v1/me/model-connections/{slot}",
        payload,
        idempotency_key=client.new_key(),
        csrf_token=token,
    )
    if status == 422 and rev_field == "expectedRevision":
        payload.pop("expectedRevision", None)
        payload["revision"] = revision
        status, _headers, body = client.write(
            "PUT",
            f"/api/v1/me/model-connections/{slot}",
            payload,
            idempotency_key=client.new_key(),
            csrf_token=client.csrf(),
        )
    assert status == 200 and isinstance(body, dict), f"PUT /me/model-connections/{slot} -> {status}: {body}"
    return body


def probe_byok_slot(client: ApiClient, slot: str, *, revision: int) -> dict[str, Any]:
    """Run active connection probe for a configured BYOK slot."""
    token = client.csrf()
    status, _headers, body = client.write(
        "POST",
        f"/api/v1/me/model-connections/{slot}/test",
        {"revision": revision, "confirmCost": True},
        idempotency_key=client.new_key(),
        csrf_token=token,
    )
    assert status in (200, 202) and isinstance(body, dict), (
        f"POST /me/model-connections/{slot}/test -> {status}: {body}"
    )
    if status == 202 or body.get("status") == "testing":
        def _poll_connected() -> dict[str, Any] | None:
            slots_resp = get_byok_slots(client)
            slot_view = (slots_resp.get("slots") or {}).get(slot)
            if isinstance(slot_view, dict) and slot_view.get("testStatus") != "testing":
                return slot_view
            return None

        slot_view = ApiClient.poll_until(_poll_connected, timeout=30.0, interval=0.3)
        assert slot_view.get("testStatus") == "connected", f"BYOK slot {slot} test failed: {slot_view}"
        return slot_view
    assert body.get("status") == "connected", f"BYOK slot {slot} test failed: {body}"
    return body


def cleanup_byok_slots(
    client: ApiClient,
    slots: tuple[str, ...] = ("actor", "judge", "asr"),
) -> None:
    """Best-effort cleanup of BYOK slots via HTTP API so Windows Credential Manager stays clean."""
    try:
        status, _headers, body = client.request("GET", "/api/v1/me/model-connections")
        if status != 200 or not isinstance(body, dict):
            return
        slot_map = body.get("slots") or {}
        for slot in slots:
            entry = slot_map.get(slot)
            if isinstance(entry, dict) and entry.get("revision") is not None:
                try:
                    client.write(
                        "DELETE",
                        f"/api/v1/me/model-connections/{slot}",
                        if_match=int(entry["revision"]),
                        idempotency_key=client.new_key(),
                        csrf_token=client.csrf(),
                    )
                except Exception:
                    pass
    except Exception:
        pass


def snapshot_byok_cmdkey_targets() -> set[str]:
    """Return currently stored `career-sim/byok/*` Windows Credential Manager target names."""
    if sys.platform != "win32":
        return set()
    res = subprocess.run(
        ["cmdkey", "/list:career-sim/byok/*"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        check=False,
    )
    combined = f"{res.stdout}\n{res.stderr}"
    return set(_BYOK_TARGET_RE.findall(combined))


def cleanup_new_cmdkey_targets(before_targets: set[str]) -> None:
    """Delete ONLY `career-sim/byok/*` credential targets added after `before_targets` snapshot."""
    if sys.platform != "win32":
        return
    after_targets = snapshot_byok_cmdkey_targets()
    added = sorted(after_targets - before_targets)
    if not added:
        return
    store = None
    try:
        from career_sim.providers.credentials import WindowsCredentialStore

        candidate = WindowsCredentialStore()
        if candidate.available:
            store = candidate
    except Exception:
        store = None

    for ref in added:
        deleted = False
        if store is not None:
            try:
                store.delete(ref)
                deleted = True
            except Exception:
                deleted = False
        if not deleted:
            subprocess.run(
                ["cmdkey", f"/delete:{ref}"],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )


def list_scenarios(client: ApiClient, *, limit: int = 50) -> list[dict[str, Any]]:
    status, _headers, body = client.request("GET", f"/api/v1/scenarios?limit={limit}")
    assert status == 200 and isinstance(body, dict), f"GET /scenarios -> {status}: {body}"
    items = body.get("items")
    assert isinstance(items, list)
    return items


def get_release_id(client: ApiClient, stable_key: str) -> str:
    items = list_scenarios(client, limit=50)
    match = next((item for item in items if item.get("scenarioStableKey") == stable_key), None)
    assert match is not None, f"Scenario {stable_key!r} not found in catalog: {[i.get('scenarioStableKey') for i in items]}"
    return str(match["releaseId"])


def get_scenario_detail(client: ApiClient, scenario_id: str) -> dict[str, Any]:
    status, _headers, body = client.request("GET", f"/api/v1/scenarios/{scenario_id}")
    assert status == 200 and isinstance(body, dict), f"GET /scenarios/{scenario_id} -> {status}: {body}"
    return body


def create_session(
    client: ApiClient,
    scenario_id: str,
    release_id: str,
    *,
    modality: str = "text",
    controlled_mode: bool | None = None,
    study_arm: str | None = None,
    timepoint: str | None = None,
    form_id: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "scenarioId": scenario_id,
        "releaseId": release_id,
        "modality": modality,
    }
    if controlled_mode is not None:
        payload["controlledMode"] = controlled_mode
    if study_arm is not None:
        payload["studyArm"] = study_arm
    if timepoint is not None:
        payload["timepoint"] = timepoint
    if form_id is not None:
        payload["formId"] = form_id

    token = client.csrf()
    status, _headers, body = client.write(
        "POST",
        "/api/v1/sessions",
        payload,
        idempotency_key=client.new_key(),
        csrf_token=token,
    )
    assert status == 201 and isinstance(body, dict), f"POST /sessions -> {status}: {body}"
    return body


def get_session(client: ApiClient, session_id: str) -> dict[str, Any]:
    status, _headers, body = client.request("GET", f"/api/v1/sessions/{session_id}")
    assert status == 200 and isinstance(body, dict), f"GET /sessions/{session_id} -> {status}: {body}"
    return body


def run_text_turn(
    client: ApiClient,
    session_id: str,
    text: str,
    *,
    revision: int,
    timeout: float = 60.0,
) -> tuple[dict[str, Any], int]:
    """Post a text turn, poll until COMPLETE/FAILED, and return `(turn_detail, next_revision)`."""
    token = client.csrf()
    status, _headers, created = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": text},
        if_match=revision,
        idempotency_key=client.new_key(),
        csrf_token=token,
    )
    assert status == 202 and isinstance(created, dict), f"POST /turns -> {status}: {created}"
    turn_id = str(created["turnId"])

    def _poll_turn() -> dict[str, Any] | None:
        s, _h, d = client.request("GET", f"/api/v1/sessions/{session_id}/turns/{turn_id}")
        if s == 200 and isinstance(d, dict) and d.get("state") in ("COMPLETE", "FAILED"):
            # A failed generation can still have an active retry. Mirror the
            # desktop's actorRetryPending rule without re-posting the answer.
            if (d["state"] == "FAILED" and (d.get("failure") or {}).get("retryable") is True
                    and any(u.get("role") == "student" and u.get("confirmed") is True
                            for u in (d.get("utterances") or []))):
                return None
            return d
        return None

    detail = ApiClient.poll_until(_poll_turn, timeout=timeout, interval=0.25)
    session_obj = get_session(client, session_id)
    return detail, int(session_obj["revision"])


def run_voice_turn_to_review(
    client: ApiClient,
    session_id: str,
    revision: int,
    wav_bytes: bytes,
    *,
    filename: str = "speech.wav",
    expect_state: str = "TRANSCRIPT_REVIEW",
    timeout: float = 60.0,
) -> tuple[dict[str, Any], int]:
    """Create a voice turn, upload WAV multipart audio, and poll until `TRANSCRIPT_REVIEW` or `FAILED`."""
    status, _h, created_turn = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "voice"},
        if_match=revision,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert status == 202 and isinstance(created_turn, dict), f"POST voice turn -> {status}: {created_turn}"
    turn_id = str(created_turn["turnId"])
    upload_url = str(created_turn.get("uploadUrl") or f"/api/v1/sessions/{session_id}/turns/{turn_id}/audio")

    up_status, _uh, up_body = client.upload_multipart(
        upload_url,
        "file",
        filename,
        "audio/wav",
        wav_bytes,
        if_match=int(created_turn.get("revision", revision)),
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert up_status == 202, f"POST audio -> {up_status}: {up_body}"

    def _poll_review() -> dict[str, Any] | None:
        s, _h, d = client.request("GET", f"/api/v1/sessions/{session_id}/turns/{turn_id}")
        if s == 200 and isinstance(d, dict) and d.get("state") in ("TRANSCRIPT_REVIEW", "FAILED"):
            return d
        return None

    detail = ApiClient.poll_until(_poll_review, timeout=timeout, interval=0.25)
    assert detail["state"] == expect_state, f"Expected voice turn state {expect_state}, got {detail}"
    session_obj = get_session(client, session_id)
    return detail, int(session_obj["revision"])


def confirm_turn(
    client: ApiClient,
    session_id: str,
    turn_id: str,
    *,
    text: str,
    source: str,
    revision: int,
    timeout: float = 60.0,
) -> tuple[dict[str, Any], int]:
    """Confirm `TRANSCRIPT_REVIEW` or recover `FAILED` turn via `PUT .../confirm` and poll to terminal."""
    conf_status, _ch, conf_body = client.write(
        "PUT",
        f"/api/v1/sessions/{session_id}/turns/{turn_id}/confirm",
        {"text": text, "source": source},
        if_match=revision,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert conf_status == 202, f"PUT confirm -> {conf_status}: {conf_body}"

    def _poll_done() -> dict[str, Any] | None:
        s, _h, d = client.request("GET", f"/api/v1/sessions/{session_id}/turns/{turn_id}")
        if s == 200 and isinstance(d, dict) and d.get("state") in ("COMPLETE", "FAILED"):
            return d
        return None

    detail = ApiClient.poll_until(_poll_done, timeout=timeout, interval=0.25)
    session_obj = get_session(client, session_id)
    return detail, int(session_obj["revision"])


def complete_scenario_turns(
    client: ApiClient,
    session_id: str,
    *,
    initial_revision: int,
    max_turns: int | None = None,
    answers: tuple[str, ...] = C01_EIGHT_TURN_ANSWERS,
    answer_prefix: str = "T4作答",
) -> int:
    """Complete turns up to `max_turns` (or session `maxCompletedTurns`) and return latest revision."""
    revision = initial_revision
    sess = get_session(client, session_id)
    target_turns = max_turns if max_turns is not None else int((sess.get("progress") or {}).get("maxCompletedTurns") or 8)
    for idx in range(1, target_turns + 1):
        sess = get_session(client, session_id)
        if sess.get("state") != "OPEN" or "create_turn" not in (sess.get("allowedActions") or []):
            break
        answer = (
            answers[idx - 1]
            if idx <= len(answers)
            else f"{answer_prefix}第{idx}轮：结论先行，明确风险、方案对比、责任人张三与周四16点检查点。"
        )
        turn, revision = run_text_turn(client, session_id, answer, revision=revision)
        assert turn["state"] == "COMPLETE", f"Turn {idx} failed: {turn}"
    return revision


def submit_and_wait_report(
    client: ApiClient,
    session_id: str,
    *,
    revision: int,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Submit session and poll `GET /sessions/{id}/report` until 200."""
    token = client.csrf()
    status, _headers, body = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/submit",
        None,
        if_match=revision,
        idempotency_key=client.new_key(),
        csrf_token=token,
    )
    assert status == 202 and isinstance(body, dict), f"POST /submit -> {status}: {body}"

    def _poll_report() -> dict[str, Any] | None:
        s, _h, d = client.request("GET", f"/api/v1/sessions/{session_id}/report")
        if s == 200 and isinstance(d, dict):
            return d
        if s == 409 and isinstance(d, dict) and d.get("retryable") is False:
            raise AssertionError(f"Scoring failed / non-retryable 409: {d}")
        return None

    return ApiClient.poll_until(_poll_report, timeout=timeout, interval=0.3)


def discover_receipt_export_route(client: ApiClient) -> tuple[str, str, dict[str, Any]]:
    """Discover M5 research-receipt export route from live OpenAPI schema."""
    openapi = fetch_openapi(client)
    paths = openapi.get("paths") or {}
    candidates = [p for p in sorted(paths.keys()) if "research-receipt" in p]
    assert candidates, f"No research-receipt route found in OpenAPI paths: {list(paths.keys())}"
    chosen_path = candidates[0]
    path_item = paths[chosen_path]
    for method in ("post", "get"):
        if method in path_item:
            return chosen_path, method.upper(), path_item[method]
    raise AssertionError(f"No GET/POST operation on {chosen_path}: {list(path_item.keys())}")


def export_research_receipt(
    client: ApiClient,
    *,
    session_ids: list[str],
    study_pseudonym: str,
    study_arm: str,
    timepoint: str,
    form_id: str | None = None,
) -> dict[str, Any]:
    """Invoke M5 research-receipt export endpoint discovered from OpenAPI."""
    openapi = fetch_openapi(client)
    paths = openapi.get("paths") or {}
    candidates = [p for p in sorted(paths.keys()) if "research-receipt" in p]
    assert candidates, f"No research-receipt route found in OpenAPI paths: {list(paths.keys())}"

    batch_path = next((p for p in candidates if "{sessionId}" not in p), None)
    single_path = next((p for p in candidates if "{sessionId}" in p), None)

    if len(session_ids) > 1 and batch_path is not None:
        route_path = batch_path
    elif len(session_ids) == 1 and single_path is not None:
        route_path = single_path
    else:
        route_path = batch_path or single_path or candidates[0]

    path_item = paths[route_path]
    method = "POST" if "post" in path_item else "GET"
    resolved_path = route_path.replace("{sessionId}", session_ids[0])

    meta: dict[str, Any] = {
        "studyPseudonym": study_pseudonym,
        "studyArm": study_arm,
        "timepoint": timepoint,
    }
    if form_id is not None:
        meta["formId"] = form_id
    if "{sessionId}" not in route_path:
        meta["sessionIds"] = session_ids

    if method == "POST":
        token = client.csrf()
        status, _headers, body = client.write(
            "POST",
            resolved_path,
            meta,
            idempotency_key=client.new_key(),
            csrf_token=token,
        )
    else:
        qs = "&".join(f"{k}={quote(str(v))}" for k, v in meta.items() if not isinstance(v, list))
        full_url = f"{resolved_path}?{qs}" if qs else resolved_path
        status, _headers, body = client.request("GET", full_url)

    assert status == 200 and isinstance(body, dict), (
        f"{method} {resolved_path} -> {status}: {body}"
    )
    return body


def run_cli(
    args: list[str],
    *,
    cwd: Path = REPO_ROOT,
    env: dict[str, str] | None = None,
    timeout: float = 60.0,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env is not None:
        merged_env.update(env)
    return subprocess.run(
        args,
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )


def ensure_research_on_sys_path() -> None:
    r_str = str(RESEARCH_DIR)
    if r_str not in sys.path:
        sys.path.append(r_str)


def write_synthetic_rater_csvs(
    template_csv: Path,
    key_map_path: Path,
    out_dir: Path,
    *,
    raters: tuple[str, str] = ("rater-1", "rater-2"),
) -> tuple[Path, Path]:
    """Generate two independent double-blind expert rating CSVs preserving `not_applicable` cells."""
    out_dir.mkdir(parents=True, exist_ok=True)
    key_map_data = json.loads(key_map_path.read_text(encoding="utf-8"))["mapping"]
    with template_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        template_rows = list(csv.DictReader(fh))
    assert template_rows, f"Empty rater template CSV: {template_csv}"

    fieldnames = ["raterId", "blindId", "taskCode", *ALL_18_SORTED, "notes"]
    out_paths: list[Path] = []
    for rater_idx, rater_id in enumerate(raters):
        csv_path = out_dir / f"{rater_id}.csv"
        with csv_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            for row_idx, tpl in enumerate(template_rows):
                b_id = tpl["blindId"]
                ai_crit = key_map_data[b_id]["aiCriteria"]
                row: dict[str, str] = {
                    "raterId": rater_id,
                    "blindId": b_id,
                    "taskCode": tpl["taskCode"],
                    "notes": f"t4-blind-note-{row_idx}",
                }
                for c_idx, code in enumerate(ALL_18_SORTED):
                    if code not in ai_crit:
                        row[code] = "not_applicable"
                        continue
                    raw_lvl = ai_crit[code].get("level")
                    base_lvl = int(raw_lvl) if raw_lvl is not None else 3
                    if rater_idx == 0:
                        adj = 1 if (row_idx + c_idx) % 5 == 0 and base_lvl < 5 else 0
                    else:
                        adj = -1 if (row_idx + c_idx) % 4 == 0 and base_lvl > 1 else (
                            1 if (row_idx + c_idx) % 7 == 0 and base_lvl < 5 else 0
                        )
                    row[code] = str(min(5, max(1, base_lvl + adj)))
                writer.writerow(row)
        out_paths.append(csv_path)
    return out_paths[0], out_paths[1]
