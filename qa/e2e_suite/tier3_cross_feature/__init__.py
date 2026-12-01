"""Shared helpers and OpenAPI adapters for Tier 3 cross-feature E2E tests."""

from __future__ import annotations

import json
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

DEFAULT_NOTICE_VERSION = "1.0.0"
DEFAULT_TEST_PASSWORD = "Qa-T3-Pass-2026!"


def register_account(client: ApiClient, prefix: str = "t3u") -> tuple[str, str]:
    """Register a unique local account matching `^[a-z][a-z0-9_-]{2,31}$`."""
    clean_prefix = "".join(ch for ch in prefix.lower() if ch.isalnum() or ch in ("_", "-"))
    if not clean_prefix or not clean_prefix[0].isalpha():
        clean_prefix = "t3u"
    handle = f"{clean_prefix[:18]}_{uuid.uuid4().hex[:8]}"
    status, _headers, body = client.register(handle, DEFAULT_TEST_PASSWORD)
    assert status == 201, f"register failed ({status}): {body}"
    return handle, DEFAULT_TEST_PASSWORD


def grant_consents(
    client: ApiClient,
    *purposes: str,
    notice_version: str = DEFAULT_NOTICE_VERSION,
) -> None:
    """Grant one or more consent purposes including required `noticeVersion`."""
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


def start_stubbed_stack(
    pg_instance: IsolatedPostgres,
    app_server_factory: Any,
    openai_stub: OpenAIStubServer,
    *,
    db_name: str,
    seed_mode: str = "default",
    provider_mode: str = "byok",
    extra_env: dict[str, str] | None = None,
) -> tuple[PlatformProcessHarness, ApiClient]:
    """Create an isolated DB and start API + Worker pointing at `openai_stub`."""
    unique_db = f"{db_name}_{uuid.uuid4().hex[:6]}"
    db_url = pg_instance.create_database(unique_db, migrate=True, seed_mode=seed_mode)
    merged_env = {"PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1"}
    if extra_env:
        merged_env.update(extra_env)
    harness: PlatformProcessHarness = app_server_factory().start_api_worker(
        database_url=db_url,
        stub_base_url=openai_stub.base_url,
        provider_mode=provider_mode,
        extra_env=merged_env,
    )
    return harness, ApiClient(
        harness.base_url,
        diag_fn=harness.diagnostics,
        abort_fn=harness.check_alive,
    )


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
        # Fallback if endpoint expects `revision` instead of `expectedRevision`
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

        slot_view = ApiClient.poll_until(
            _poll_connected,
            timeout=30.0,
            interval=0.3,
            diag_fn=client.diagnostics,
            abort_fn=client.check_alive,
            max_connection_refused=12,
        )
        assert slot_view.get("testStatus") == "connected", f"BYOK slot {slot} test failed: {slot_view}"
        return slot_view
    assert body.get("status") == "connected", f"BYOK slot {slot} test failed: {body}"
    return body


def cleanup_byok_slots(
    client: ApiClient,
    slots: tuple[str, ...] = ("actor", "judge", "asr"),
) -> None:
    """Best-effort cleanup of BYOK slots so Windows Credential Manager stays clean."""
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
            return d
        return None

    detail = ApiClient.poll_until(
        _poll_turn,
        timeout=timeout,
        interval=0.25,
        diag_fn=client.diagnostics,
        abort_fn=client.check_alive,
        max_connection_refused=12,
    )
    session_obj = get_session(client, session_id)
    return detail, int(session_obj["revision"])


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

    return ApiClient.poll_until(
        _poll_report,
        timeout=timeout,
        interval=0.3,
        diag_fn=client.diagnostics,
        abort_fn=client.check_alive,
        max_connection_refused=12,
    )


def discover_receipt_export_route(client: ApiClient) -> tuple[str, str, dict[str, Any]]:
    """Discover M5 research-receipt export route from live OpenAPI schema."""
    openapi = fetch_openapi(client)
    paths = openapi.get("paths") or {}
    candidates = [p for p in sorted(paths.keys()) if "research-receipt" in p]
    assert candidates, f"No research-receipt route found in OpenAPI paths: {list(paths.keys())}"
    # Prefer batch export if available when exporting multiple sessions, else single-session route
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

    # Prefer batch route when >1 sessionId if one exists, otherwise use single-session route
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


def load_assembled_pack(pack_dir: Path) -> dict[str, Any]:
    """Load a scenario release pack directory (handling `"parts"` manifest assembly if present)."""
    release_files = sorted(pack_dir.glob("release.*.json"))
    assert release_files, f"No release.*.json found in {pack_dir}"
    raw = json.loads(release_files[0].read_text(encoding="utf-8"))
    parts = raw.get("parts")
    if isinstance(parts, dict):
        merged = dict(raw)
        for key, rel in parts.items():
            target = (pack_dir / str(rel)).resolve()
            merged[key] = json.loads(target.read_text(encoding="utf-8"))
        return merged
    return raw


def ensure_research_on_sys_path() -> None:
    r_str = str(RESEARCH_DIR)
    if r_str not in sys.path:
        sys.path.append(r_str)
