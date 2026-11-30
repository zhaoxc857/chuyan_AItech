"""Tier 2 Boundary & Corner Cases (T2-F01-01 through T2-F14-05) shared opaque-box helpers."""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from fixtures.app_harness import ApiClient
from fixtures.receipt_tamper import compute_jcs_sha256

BOUND_C01_CRITERIA: tuple[str, ...] = (
    "D1.1",
    "D1.2",
    "D2.2",
    "D3.1",
    "D3.2",
    "D4.2",
    "D4.3",
    "D5.1",
    "D6.1",
    "D6.2",
    "D6.3",
)

# Distinct >=25 code-point answers with repeated characters (safe for quote_not_unique).
SAMPLE_TEXT_ANSWERS: tuple[str, ...] = (
    "结论是试用交付将顺延两天，目前仅影响原定周四的全量验收环境与联调排期，核心流程本周五先核对方案与方案。",
    "需要向您核实核心流程的最晚可用期限、验收通过标准以及可接受的灰度范围，确认后再同步排期与排期。",
    "我方尚未对未完成测试的模块做口头承诺，待今日十六点压测复核后向您书面确认并核对清单。",
    "如果贵司必须在周五先验证核心流程，我们可将主链路与非核心报表拆分为两批交付并分别验收。",
    "方案一优先保障核心链路周五可用且成本可控，方案二整包顺延两天但回归风险更低，供您拍板决策。",
    "建议由交付负责人张工统筹联调、测试主管李工在周四十八点前出具可核对的检查单。",
    "当前依据来自昨晚自动化冒烟日志与接口返回码记录，待核实部分已单列为待确认清单。",
    "我方将在每日十六点同步进度，若压测超时两小时则由项目经理在半小时内升级协调。",
)


def unique_handle(prefix: str = "t2") -> str:
    clean = "".join(ch for ch in prefix.lower() if ch.isalnum() or ch in ("_", "-"))
    if not clean or not clean[0].isalpha():
        clean = "t2"
    return f"{clean[:16]}_{uuid.uuid4().hex[:10]}"


def grant_consents(
    client: ApiClient,
    *purposes: str,
    notice_version: str = "1.0.0",
) -> None:
    for purpose in purposes:
        token = client.csrf()
        st, _h, data = client.write(
            "PUT",
            f"/api/v1/me/consents/{purpose}",
            {"granted": True, "noticeVersion": notice_version},
            idempotency_key=client.new_key(),
            csrf_token=token,
        )
        assert st == 200, f"PUT /me/consents/{purpose} -> {st}: {data}"


def register_with_consents(
    client: ApiClient,
    prefix: str = "t2",
    *purposes: str,
    password: str = "StrongPass!2026",
) -> tuple[str, str]:
    handle = unique_handle(prefix)
    st, _h, data = client.register(handle, password)
    assert st in (200, 201), f"register({handle}) -> {st}: {data}"
    if purposes:
        grant_consents(client, *purposes)
    return handle, password


def get_scenario_detail(client: ApiClient, scenario_key: str) -> dict[str, Any]:
    st, _h, data = client.request("GET", f"/api/v1/scenarios/{scenario_key}")
    assert st == 200 and isinstance(data, dict), f"GET /scenarios/{scenario_key} -> {st}: {data}"
    return data


def get_release_id(client: ApiClient, scenario_key: str = "c01") -> str:
    return str(get_scenario_detail(client, scenario_key)["releaseId"])


def create_session(
    client: ApiClient,
    scenario_id: str,
    release_id: str,
    *,
    modality: str = "text",
    **extra: Any,
) -> dict[str, Any]:
    body: dict[str, Any] = {
        "scenarioId": scenario_id,
        "releaseId": release_id,
        "modality": modality,
        **extra,
    }
    st, _h, data = client.write(
        "POST",
        "/api/v1/sessions",
        body,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st == 201 and isinstance(data, dict), f"POST /sessions -> {st}: {data}"
    return data


def play_text_turn(
    client: ApiClient,
    session_id: str,
    revision: int,
    text: str,
    *,
    timeout: float = 45.0,
    allow_failed: bool = False,
) -> tuple[dict[str, Any], int]:
    st, _h, created = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/turns",
        {"modality": "text", "text": text},
        if_match=revision,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st == 202 and isinstance(created, dict), f"POST /turns -> {st}: {created}"
    turn_id = str(created["turnId"])

    def _done() -> dict[str, Any] | None:
        gs, _gh, td = client.request("GET", f"/api/v1/sessions/{session_id}/turns/{turn_id}")
        if gs == 200 and isinstance(td, dict) and td.get("state") in ("COMPLETE", "FAILED"):
            return td
        return None

    turn_detail = ApiClient.poll_until(_done, timeout=timeout, interval=0.25)
    if not allow_failed:
        assert turn_detail["state"] == "COMPLETE", f"Turn {turn_id} failed: {turn_detail}"

    ss, _sh, sess_detail = client.request("GET", f"/api/v1/sessions/{session_id}")
    assert ss == 200 and isinstance(sess_detail, dict)
    return turn_detail, int(sess_detail["revision"])


def submit_and_poll_report(
    client: ApiClient,
    session_id: str,
    revision: int,
    *,
    timeout: float = 60.0,
    expect_ready: bool = True,
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    st, _h, sub = client.write(
        "POST",
        f"/api/v1/sessions/{session_id}/submit",
        {},
        if_match=revision,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )
    assert st == 202 and isinstance(sub, dict), f"POST /submit -> {st}: {sub}"

    def _terminal() -> dict[str, Any] | None:
        gs, _gh, sd = client.request("GET", f"/api/v1/sessions/{session_id}")
        if gs == 200 and isinstance(sd, dict) and sd.get("state") in ("REPORT_READY", "SCORE_FAILED"):
            return sd
        return None

    sess_detail = ApiClient.poll_until(_terminal, timeout=timeout, interval=0.3)
    if expect_ready:
        assert sess_detail["state"] == "REPORT_READY", f"Expected REPORT_READY, got: {sess_detail}"
        rs, _rh, report = client.request("GET", f"/api/v1/sessions/{session_id}/report")
        assert rs == 200 and isinstance(report, dict), f"GET /report -> {rs}: {report}"
        return sess_detail, report
    rs, _rh, report = client.request("GET", f"/api/v1/sessions/{session_id}/report")
    return sess_detail, report if rs == 200 and isinstance(report, dict) else None


def poll_session_state(
    client: ApiClient,
    session_id: str,
    target_states: tuple[str, ...] | set[str] | str,
    *,
    timeout: float = 45.0,
    interval: float = 0.3,
) -> dict[str, Any]:
    if isinstance(target_states, str):
        target_states = (target_states,)
    last_status: int | None = None
    last_data: Any = None
    last_exc: Exception | None = None

    def _check() -> dict[str, Any] | None:
        nonlocal last_status, last_data, last_exc
        try:
            st, _h, data = client.request("GET", f"/api/v1/sessions/{session_id}")
            last_status = st
            last_data = data
            last_exc = None
            if st == 200 and isinstance(data, dict) and data.get("state") in target_states:
                return data
        except Exception as exc:
            last_exc = exc
        return None

    try:
        return ApiClient.poll_until(_check, timeout=timeout, interval=interval)
    except TimeoutError as exc:
        raise TimeoutError(
            f"poll_session_state({session_id}, targets={tuple(target_states)!r}) timed out after {timeout:.1f}s "
            f"(last_status={last_status!r}, last_data={last_data!r}, last_exc={last_exc!r})"
        ) from exc


def poll_turn_state(
    client: ApiClient,
    session_id: str,
    turn_id: str,
    target_states: tuple[str, ...] | set[str] | str,
    *,
    timeout: float = 30.0,
    interval: float = 0.25,
) -> dict[str, Any]:
    if isinstance(target_states, str):
        target_states = (target_states,)
    last_status: int | None = None
    last_data: Any = None
    last_exc: Exception | None = None

    def _check() -> dict[str, Any] | None:
        nonlocal last_status, last_data, last_exc
        try:
            st, _h, data = client.request("GET", f"/api/v1/sessions/{session_id}/turns/{turn_id}")
            last_status = st
            last_data = data
            last_exc = None
            if st == 200 and isinstance(data, dict) and data.get("state") in target_states:
                return data
        except Exception as exc:
            last_exc = exc
        return None

    try:
        return ApiClient.poll_until(_check, timeout=timeout, interval=interval)
    except TimeoutError as exc:
        raise TimeoutError(
            f"poll_turn_state({session_id}, {turn_id}, targets={tuple(target_states)!r}) timed out after {timeout:.1f}s "
            f"(last_status={last_status!r}, last_data={last_data!r}, last_exc={last_exc!r})"
        ) from exc


def put_byok_slot(
    client: ApiClient,
    slot: str,
    *,
    base_url: str,
    model_id: str,
    protocol: str | None = None,
    api_key: str | None = None,
    copy_key_from_slot: str | None = None,
    revision: int = 0,
    if_match: int | None = None,
) -> tuple[int, dict[str, str], Any]:
    proto = protocol or ("audio_transcriptions" if slot == "asr" else "chat_completions")
    body: dict[str, Any] = {
        "protocol": proto,
        "baseUrl": base_url,
        "modelId": model_id,
        "revision": revision,
    }
    if api_key is not None:
        body["apiKey"] = api_key
    if copy_key_from_slot is not None:
        body["copyKeyFromSlot"] = copy_key_from_slot
    return client.write(
        "PUT",
        f"/api/v1/me/model-connections/{slot}",
        body,
        if_match=if_match,
        idempotency_key=client.new_key(),
        csrf_token=client.csrf(),
    )


def cleanup_byok_slots(
    client: ApiClient,
    slots: tuple[str, ...] = ("actor", "judge", "asr"),
) -> None:
    """Best-effort cleanup so Windows Credential Manager does not accumulate stale entries."""
    try:
        st, _h, data = client.request("GET", "/api/v1/me/model-connections")
        if st != 200 or not isinstance(data, dict):
            return
        slot_map = data.get("slots") or {}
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


def build_valid_receipt(
    *,
    package_id: str | None = None,
    session_digest: str | None = None,
    pseudonym: str = "SUBJ-T2-01",
    arm: str = "intervention",
    timepoint: str = "T0",
    form_id: str | None = "form_a",
    controlled: bool = True,
    quality: str = "complete",
    overall_score: float | None = 75.0,
    dim_scores: dict[str, float | None] | None = None,
    criteria: list[dict[str, Any]] | None = None,
    task_code: str = "C01-v4",
    scenario_key: str = "c01",
    role_key: str = "customer-liaison",
    auxiliary_acoustic: dict[str, Any] | None = None,
    transcript_turns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    dims = dim_scores if dim_scores is not None else {f"D{d}": (overall_score if overall_score is not None else 75.0) for d in range(1, 7)}
    if criteria is None:
        criteria = [
            {
                "code": code,
                "level": 4,
                "weight": 1.0,
                "status": "observed",
                "evidenceQuotes": [f"证据片段_{code}"],
            }
            for code in BOUND_C01_CRITERIA
        ]
    turns = transcript_turns or [
        {
            "turnIndex": 1,
            "rolePrompt": "请说明本次交付延期对验收的影响。",
            "userConfirmedText": "核心流程周三完成联调，周五提供可用核心版本，完整验收顺延两天。",
        }
    ]
    sess_entry: dict[str, Any] = {
        "sessionDigest": session_digest or (uuid.uuid4().hex * 2),
        "scenarioStableKey": scenario_key,
        "taskCode": task_code,
        "releaseVersion": 4,
        "roleStableKey": role_key,
        "completedAt": "2026-11-27T10:00:00Z",
        "providerProfileId": "stub-real-01",
        "quality": quality,
        "overallScore": overall_score,
        "dimensions": dims,
        "criteria": criteria,
        "transcriptTurns": turns,
    }
    if auxiliary_acoustic is not None:
        sess_entry["auxiliaryAcoustic"] = auxiliary_acoustic

    payload: dict[str, Any] = {
        "packageId": package_id or str(uuid.uuid4()),
        "studyPseudonym": pseudonym,
        "studyArm": arm,
        "timepoint": timepoint,
        "formId": form_id,
        "controlledMode": controlled,
        "sessions": [sess_entry],
    }
    return {
        "schemaVersion": "research-receipt.v1",
        "exportedAt": "2026-11-27T10:05:00Z",
        "integrity": {
            "algorithm": "sha256-jcs",
            "payloadDigest": compute_jcs_sha256(payload),
        },
        "payload": payload,
    }


def assemble_pack_content(manifest_path: Path) -> dict[str, Any]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    parts = raw.get("parts") or {}
    return {
        kind: json.loads((manifest_path.parent / rel).read_text(encoding="utf-8"))
        for kind, rel in parts.items()
    }


def discover_receipt_export_route(client: ApiClient, session_id: str) -> tuple[str, str]:
    st, _h, openapi = client.request("GET", "/openapi.json")
    assert st == 200 and isinstance(openapi, dict), f"GET /openapi.json -> {st}"
    paths = openapi.get("paths") or {}
    for path_tmpl, methods in paths.items():
        if "research-receipt" in path_tmpl:
            for method_name in ("get", "post"):
                if method_name in methods:
                    return method_name.upper(), path_tmpl.replace("{sessionId}", session_id).replace("{id}", session_id)
    raise AssertionError(f"No research-receipt route found in OpenAPI paths: {list(paths.keys())}")
