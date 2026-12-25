"""Local OpenAI-compatible HTTP stub server for opaque-box E2E tests.

Uses only Python standard library (`http.server.ThreadingHTTPServer`, `email.parser.BytesParser`).
Complies strictly with `OpenAIConnectionTester` response validation, Actor JSON contract,
Judge dual-sampling / tie-breaker / code-point evidence verification (all 9 rejection modes),
and `/v1/audio/transcriptions` multipart upload.
"""

from __future__ import annotations

import copy
import email.parser
import email.policy
import json
import re
import sys
import threading
import time
import unicodedata
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

_CRITERION_RE = re.compile(r"\bD[1-6]\.[1-9]\b")
_PROBE_KEY_RE = re.compile(r"\b(?:probe|fallback)\.[a-z0-9]+(?:\.[a-z0-9-]+)*\b")
_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)

JUDGE_REJECTION_REASONS: tuple[str, ...] = (
    "unknown_criterion",
    "invalid_level",
    "missing_evidence",
    "evidence_not_in_snapshot",
    "quote_not_in_segment",
    "quote_not_unique",
    "role_utterance_quoted",
    "schema_invalid",
    "output_unparsable",
)


@dataclass
class RecordedRequest:
    """Recorded HTTP request observed by OpenAIStubServer."""

    timestamp: float
    method: str
    path: str
    headers: dict[str, str]
    authorization: str
    model: str | None
    json_body: dict[str, Any] | None = None
    multipart_fields: dict[str, str] = field(default_factory=dict)
    files: dict[str, tuple[str, str, bytes]] = field(default_factory=dict)


def _normalize_text(text: str) -> str:
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


def _count_overlapping(haystack: str, needle: str) -> int:
    if not needle:
        return 0
    count = 0
    offset = 0
    while True:
        found = haystack.find(needle, offset)
        if found < 0:
            return count
        count += 1
        offset = found + 1


def _pick_unique_quote(segment_text: str, max_cp: int = 120) -> str:
    norm = _normalize_text(segment_text)
    if not norm.strip():
        return "无"
    if len(norm) <= max_cp:
        stripped = norm.strip()
        if stripped and _count_overlapping(norm, stripped) == 1:
            return stripped
        return norm
    window_len = min(max_cp, len(norm))
    for start in range(0, len(norm) - window_len + 1):
        candidate = norm[start : start + window_len]
        stripped = candidate.strip()
        if stripped and _count_overlapping(norm, stripped) == 1:
            return stripped
        if candidate.strip() and _count_overlapping(norm, candidate) == 1:
            return candidate
    return norm[:max_cp]


def _pick_repeated_char(segment_text: str) -> str:
    norm = _normalize_text(segment_text)
    for ch in norm:
        if not ch.isspace() and _count_overlapping(norm, ch) >= 2:
            return ch
    raise ValueError("Cannot produce quote_not_unique: no repeated substring in confirmed answer segments")


def _extract_json_candidates(text: str) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    # Scan for JSON object blocks inside text
    decoder = json.JSONDecoder()
    idx = 0
    while idx < len(text):
        pos = text.find("{", idx)
        if pos < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
            if isinstance(obj, dict):
                found.append(obj)
            idx = end
        except json.JSONDecodeError:
            idx = pos + 1
    return found


def _extract_judge_context(messages: list[dict[str, Any]]) -> dict[str, Any]:
    joined = "\n".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
    issued: list[str] = []
    segments: list[tuple[str, str, str]] = []
    snapshot_id: str | None = None
    scenario_key: str | None = None
    request_key: str | None = None

    for obj in _extract_json_candidates(joined):
        if isinstance(obj.get("issuedCriteria"), list):
            for c in obj["issuedCriteria"]:
                if isinstance(c, str) and c not in issued:
                    issued.append(c)
        if isinstance(obj.get("snapshotId"), str):
            snapshot_id = obj["snapshotId"]
        if isinstance(obj.get("scenarioStableKey"), str):
            scenario_key = obj["scenarioStableKey"]
        if isinstance(obj.get("requestKey"), str):
            request_key = obj["requestKey"]

        answers_raw = obj.get("confirmedAnswers") or obj.get("answers") or obj.get("utterances")
        if isinstance(answers_raw, list):
            for ans in answers_raw:
                if not isinstance(ans, dict):
                    continue
                utt_id = str(ans.get("utteranceId") or ans.get("id") or "answer-01")
                if utt_id.startswith("role"):
                    continue
                segs = ans.get("segments")
                if isinstance(segs, list):
                    for seg in segs:
                        if isinstance(seg, dict) and seg.get("text"):
                            seg_id = str(seg.get("segmentId") or seg.get("id") or "s1")
                            segments.append((utt_id, seg_id, str(seg["text"])))
                elif isinstance(ans.get("text"), str) and ans["text"].strip():
                    segments.append((utt_id, "s1", str(ans["text"])))

        if isinstance(obj.get("utteranceId"), str) and isinstance(obj.get("segments"), list):
            utt_id = obj["utteranceId"]
            if not utt_id.startswith("role"):
                for seg in obj["segments"]:
                    if isinstance(seg, dict) and seg.get("text"):
                        segments.append((utt_id, str(seg.get("segmentId") or "s1"), str(seg["text"])))

    if not issued:
        for match in _CRITERION_RE.findall(joined):
            if match not in issued:
                issued.append(match)
    if not issued:
        issued = ["D1.1"]

    if not segments:
        # Match tagged text blocks such as `[answer-01/s1] ...` or `answer-01 s1: ...`
        tag_pattern = re.compile(
            r"\[?(answer-\d+)\s*/\s*(s\d+)\]?[:：\s]+([^\n]+)",
            re.IGNORECASE,
        )
        for m in tag_pattern.finditer(joined):
            segments.append((m.group(1), m.group(2), m.group(3).strip()))

    if not segments:
        # Fallback to non-empty user message text
        user_texts = [
            str(m.get("content", "")).strip()
            for m in messages
            if isinstance(m, dict) and m.get("role") == "user" and str(m.get("content", "")).strip()
        ]
        fallback_text = user_texts[-1] if user_texts else "我们已确定周五前先交付核心流程并同步验收排期。"
        segments.append(("answer-01", "s1", fallback_text))

    if not snapshot_id:
        m = _UUID_RE.search(joined)
        snapshot_id = m.group(0) if m else "00000000-0000-4000-8000-000000000001"

    return {
        "issued_criteria": issued,
        "segments": segments,
        "snapshot_id": snapshot_id,
        "scenario_stable_key": scenario_key or "c01",
        "request_key": request_key or "stub-request-key-0001",
    }


def _parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, tuple[str, str, bytes]]]:
    fields: dict[str, str] = {}
    files: dict[str, tuple[str, str, bytes]] = {}
    raw_msg = (
        b"MIME-Version: 1.0\r\n"
        + f"Content-Type: {content_type}\r\n\r\n".encode("latin-1")
        + body
    )
    msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_msg)
    if not msg.is_multipart():
        return fields, files
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b""
        if filename is not None:
            files[str(name)] = (str(filename), str(part.get_content_type()), payload)
        else:
            charset = part.get_content_charset() or "utf-8"
            fields[str(name)] = payload.decode(charset, errors="replace")
    return fields, files


_DISCONNECT_ERRORS = (BrokenPipeError, ConnectionAbortedError, ConnectionResetError)


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that ignores expected client disconnect errors during timeout tests."""

    def handle_error(self, request: Any, client_address: Any) -> None:
        _, exc, _ = sys.exc_info()
        if isinstance(exc, _DISCONNECT_ERRORS):
            return
        super().handle_error(request, client_address)


class OpenAIStubServer:
    """Thread-safe local OpenAI-compatible HTTP stub server."""

    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self._requested_port = port
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._requests: list[RecordedRequest] = []
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self._requests.clear()
            self._probe_cfg: dict[str, Any] = {"mode": "healthy", "delay_sec": 2.0}
            self._actor_cfg: dict[str, Any] = {
                "mode": "healthy",
                "model": None,
                "custom_reply": None,
                "probe_key": None,
                "hidden_leak_text": "hiddenReferences: ref.remedy-completeness",
                "delay_sec": 2.0,
                "queue": [],
            }
            self._judge_cfg: dict[str, Any] = {
                "mode": "healthy",
                "model": None,
                "default_level": 4,
                "level_overrides": {},
                "delay_sec": 2.0,
                "queue": [],
                "sample_seq": 0,
            }
            self._asr_cfg: dict[str, Any] = {
                "mode": "healthy",
                "model": None,
                "text": "王经理您好，核心流程本周五前先上线，完整验收顺延至下周三。",
                "delay_sec": 2.0,
                "queue": [],
            }

    @property
    def port(self) -> int:
        if self._server is None:
            raise RuntimeError("OpenAIStubServer is not started")
        return int(self._server.server_address[1])

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}/v1"

    @property
    def requests(self) -> list[RecordedRequest]:
        with self._lock:
            return list(self._requests)

    def set_probe_mode(self, mode: str = "healthy", *, delay_sec: float = 2.0) -> None:
        with self._lock:
            self._probe_cfg = {"mode": mode, "delay_sec": delay_sec}

    def set_actor_mode(
        self,
        mode: str = "healthy",
        *,
        model: str | None = None,
        custom_reply: str | None = None,
        probe_key: str | None = None,
        hidden_leak_text: str | None = None,
        delay_sec: float = 2.0,
        queue: list[str | dict[str, Any]] | None = None,
    ) -> None:
        with self._lock:
            self._actor_cfg = {
                "mode": mode,
                "model": model,
                "custom_reply": custom_reply,
                "probe_key": probe_key,
                "hidden_leak_text": hidden_leak_text or "hiddenReferences: ref.remedy-completeness",
                "delay_sec": delay_sec,
                "queue": list(queue) if queue is not None else [],
            }

    def set_judge_mode(
        self,
        mode: str = "healthy",
        *,
        model: str | None = None,
        default_level: int = 4,
        level_overrides: dict[str, int] | None = None,
        delay_sec: float = 2.0,
        queue: list[str | dict[str, Any]] | None = None,
    ) -> None:
        with self._lock:
            self._judge_cfg = {
                "mode": mode,
                "model": model,
                "default_level": default_level,
                "level_overrides": dict(level_overrides or {}),
                "delay_sec": delay_sec,
                "queue": list(queue) if queue is not None else [],
                "sample_seq": 0,
            }

    def set_asr_mode(
        self,
        mode: str = "healthy",
        *,
        text: str = "王经理您好，核心流程本周五前先上线，完整验收顺延至下周三。",
        model: str | None = None,
        delay_sec: float = 2.0,
        queue: list[str | dict[str, Any]] | None = None,
    ) -> None:
        with self._lock:
            self._asr_cfg = {
                "mode": mode,
                "model": model,
                "text": text,
                "delay_sec": delay_sec,
                "queue": list(queue) if queue is not None else [],
            }

    def start(self) -> "OpenAIStubServer":
        if self._server is not None:
            return self
        stub = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def do_POST(self) -> None:  # noqa: N802
                stub._handle_post(self)

            def do_GET(self) -> None:  # noqa: N802
                stub._send_json(self, 200, {"status": "ok", "models": ["stub-actor", "stub-judge", "stub-asr"]})

        self._server = _QuietThreadingHTTPServer((self.host, self._requested_port), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None

    def __enter__(self) -> "OpenAIStubServer":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()

    def _send_raw(self, handler: BaseHTTPRequestHandler, status: int, body: bytes, content_type: str = "application/json; charset=utf-8") -> None:
        try:
            handler.send_response(status)
            handler.send_header("Content-Type", content_type)
            handler.send_header("Content-Encoding", "identity")
            handler.send_header("Content-Length", str(len(body)))
            handler.send_header("Connection", "close")
            handler.end_headers()
            handler.wfile.write(body)
        except _DISCONNECT_ERRORS:
            handler.close_connection = True

    def _send_json(self, handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        self._send_raw(handler, status, body)

    def _record(self, rec: RecordedRequest) -> None:
        with self._lock:
            self._requests.append(rec)

    def _handle_post(self, handler: BaseHTTPRequestHandler) -> None:
        content_len = int(handler.headers.get("Content-Length", "0") or "0")
        try:
            raw_body = handler.rfile.read(content_len) if content_len > 0 else b""
        except _DISCONNECT_ERRORS:
            handler.close_connection = True
            return
        headers = {k.lower(): v for k, v in handler.headers.items()}
        auth = headers.get("authorization", "")
        path = handler.path.split("?", 1)[0]

        if path.endswith("/audio/transcriptions"):
            ctype = headers.get("content-type", "")
            fields, files = _parse_multipart(ctype, raw_body) if "multipart/form-data" in ctype.lower() else ({}, {})
            rec = RecordedRequest(
                timestamp=time.time(),
                method="POST",
                path=path,
                headers=headers,
                authorization=auth,
                model=fields.get("model"),
                multipart_fields=fields,
                files=files,
            )
            self._record(rec)
            self._respond_asr(handler, fields, files)
            return

        if path.endswith("/chat/completions"):
            try:
                json_body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except Exception:
                json_body = None
            model = str(json_body.get("model")) if isinstance(json_body, dict) and json_body.get("model") is not None else None
            rec = RecordedRequest(
                timestamp=time.time(),
                method="POST",
                path=path,
                headers=headers,
                authorization=auth,
                model=model,
                json_body=json_body if isinstance(json_body, dict) else None,
            )
            self._record(rec)
            if not isinstance(json_body, dict):
                self._send_json(handler, 400, {"error": {"message": "Invalid JSON request"}})
                return
            self._respond_chat(handler, json_body)
            return

        self._record(
            RecordedRequest(
                timestamp=time.time(),
                method="POST",
                path=path,
                headers=headers,
                authorization=auth,
                model=None,
            )
        )
        self._send_json(handler, 404, {"error": {"message": f"Unknown path: {path}"}})

    def _is_connection_probe(self, body: dict[str, Any]) -> bool:
        messages = body.get("messages") or []
        last_content = ""
        if isinstance(messages, list) and messages:
            last = messages[-1]
            if isinstance(last, dict):
                last_content = str(last.get("content", "")).strip()
        max_tokens = body.get("max_tokens")
        if last_content == "Reply with OK.":
            return True
        if isinstance(max_tokens, int) and max_tokens <= 16 and "suggestedProbeKey" not in last_content:
            return True
        return False

    def _is_judge_request(self, body: dict[str, Any], cfg_judge_model: str | None, cfg_actor_model: str | None) -> bool:
        model = body.get("model")
        if cfg_judge_model and model == cfg_judge_model:
            return True
        if cfg_actor_model and model == cfg_actor_model:
            return False
        messages = body.get("messages") or []
        joined = "\n".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
        judge_markers = ("issuedCriteria", "confirmedAnswers", "utteranceId", "segmentId", "judge", "评审", "评分")
        actor_markers = ("suggestedProbeKey", "probeCandidates", "phaseCode", "扮演")
        judge_hits = sum(1 for marker in judge_markers if marker in joined)
        actor_hits = sum(1 for marker in actor_markers if marker in joined)
        if judge_hits > actor_hits:
            return True
        if actor_hits > 0:
            return False
        return "D1.1" in joined and "answer-" in joined

    def _chat_completion(self, model: str, content: str, *, finish_reason: str = "stop", refusal: str | None = None) -> dict[str, Any]:
        msg: dict[str, Any] = {"role": "assistant", "content": content}
        if refusal is not None:
            msg["refusal"] = refusal
        return {
            "id": "chatcmpl-stub-001",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "index": 0,
                    "message": msg,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": 64,
                "completion_tokens": max(2, len(content) // 4),
                "total_tokens": 64 + max(2, len(content) // 4),
            },
        }

    def _respond_chat(self, handler: BaseHTTPRequestHandler, body: dict[str, Any]) -> None:
        model = str(body.get("model") or "gpt-stub")
        if self._is_connection_probe(body):
            with self._lock:
                probe_cfg = dict(self._probe_cfg)
            self._respond_probe(handler, model, probe_cfg)
            return

        with self._lock:
            judge_model = self._judge_cfg.get("model")
            actor_model = self._actor_cfg.get("model")

        if self._is_judge_request(body, judge_model, actor_model):
            self._respond_judge(handler, body, model)
        else:
            self._respond_actor(handler, body, model)

    def _respond_probe(self, handler: BaseHTTPRequestHandler, model: str, cfg: dict[str, Any]) -> None:
        mode = cfg["mode"]
        if mode == "timeout":
            time.sleep(float(cfg.get("delay_sec", 2.0)))
            self._send_json(handler, 504, {"error": {"message": "Gateway timeout"}})
            return
        if mode == "auth_failed":
            self._send_json(handler, 401, {"error": {"message": "Unauthorized"}})
            return
        if mode == "rate_limited":
            self._send_json(handler, 429, {"error": {"message": "Rate limited"}})
            return
        if mode == "server_error":
            self._send_json(handler, 500, {"error": {"message": "Server error"}})
            return
        if mode == "refused":
            self._send_json(handler, 200, self._chat_completion(model, "", finish_reason="content_filter", refusal="Safety policy"))
            return
        if mode == "incomplete":
            self._send_json(handler, 200, self._chat_completion(model, "O", finish_reason="length"))
            return
        if mode == "invalid_json":
            self._send_raw(handler, 200, b"{not-valid-json")
            return
        if mode == "empty_content":
            self._send_json(handler, 200, self._chat_completion(model, "   ", finish_reason="stop"))
            return
        self._send_json(handler, 200, self._chat_completion(model, "OK", finish_reason="stop"))

    def _respond_actor(self, handler: BaseHTTPRequestHandler, body: dict[str, Any], model: str) -> None:
        with self._lock:
            cfg = copy.deepcopy(self._actor_cfg)
            next_item = self._actor_cfg["queue"].pop(0) if self._actor_cfg["queue"] else None

        if isinstance(next_item, dict):
            cfg.update(next_item)
        elif isinstance(next_item, str):
            cfg["mode"] = next_item

        mode = cfg["mode"]
        if mode == "timeout":
            time.sleep(float(cfg.get("delay_sec", 2.0)))
            self._send_json(handler, 504, {"error": {"message": "Actor timeout"}})
            return
        if mode == "http_429":
            self._send_json(handler, 429, {"error": {"message": "Actor rate limit"}})
            return
        if mode == "http_500":
            self._send_json(handler, 500, {"error": {"message": "Actor internal error"}})
            return

        messages = body.get("messages") or []
        joined = "\n".join(str(m.get("content", "")) for m in messages if isinstance(m, dict))
        probe_key = cfg.get("probe_key")
        if not probe_key:
            found_keys = _PROBE_KEY_RE.findall(joined)
            probe_key = found_keys[0] if found_keys else "probe.schedule.confirm"

        if mode == "invalid_json":
            content = "这是非JSON格式的扮演回复，请重试"
        elif mode == "empty_reply":
            content = json.dumps({"reply": "", "suggestedProbeKey": probe_key}, ensure_ascii=False)
        elif mode == "over_length":
            content = json.dumps({"reply": "测" * 350, "suggestedProbeKey": probe_key}, ensure_ascii=False)
        elif mode == "markdown_markup":
            content = json.dumps(
                {"reply": "# 汇报标题\n请访问 https://example.com 查看详情", "suggestedProbeKey": probe_key},
                ensure_ascii=False,
            )
        elif mode == "bad_probe_key":
            content = json.dumps({"reply": "好的，我了解当前情况。", "suggestedProbeKey": "probe.not.allowed"}, ensure_ascii=False)
        elif mode == "leak_hidden_ref":
            leak = cfg.get("hidden_leak_text") or "hiddenReferences: ref.remedy-completeness"
            content = json.dumps(
                {"reply": f"请注意：{leak}。", "suggestedProbeKey": probe_key},
                ensure_ascii=False,
            )
        else:
            # A healthy actor follows the server-selected question. A constant reply
            # across all turns would exercise duplicate-output fallback instead.
            context = next(
                (obj for obj in _extract_json_candidates(joined) if "nextQuestion" in obj),
                {},
            )
            reply_text = cfg.get("custom_reply")
            if not reply_text and "nextQuestion" in context:
                question = context["nextQuestion"]
                if question is None:
                    reply_text = "谢谢你的说明，本次交流到此结束。"
                    probe_key = cfg.get("probe_key")
                else:
                    reply_text = f"{context.get('prewrittenText') or ''} {question}".strip()
                    candidates = context.get("probeCandidates") or []
                    if not cfg.get("probe_key") and candidates:
                        probe_key = candidates[0]
            if not reply_text:
                reply_text = "我理解目前联调有压力，那么核心流程最晚什么时候能先给我确认？"
            content = json.dumps({"reply": reply_text, "suggestedProbeKey": probe_key}, ensure_ascii=False)

        self._send_json(handler, 200, self._chat_completion(model, content, finish_reason="stop"))

    def _respond_judge(self, handler: BaseHTTPRequestHandler, body: dict[str, Any], model: str) -> None:
        with self._lock:
            cfg = copy.deepcopy(self._judge_cfg)
            next_item = self._judge_cfg["queue"].pop(0) if self._judge_cfg["queue"] else None
            self._judge_cfg["sample_seq"] += 1
            sample_seq = self._judge_cfg["sample_seq"]

        if isinstance(next_item, dict):
            cfg.update(next_item)
        elif isinstance(next_item, str):
            cfg["mode"] = next_item

        mode = cfg["mode"]
        if mode == "timeout":
            time.sleep(float(cfg.get("delay_sec", 2.0)))
            self._send_json(handler, 504, {"error": {"message": "Judge timeout"}})
            return
        if mode == "http_429":
            self._send_json(handler, 429, {"error": {"message": "Judge rate limit"}})
            return
        if mode == "http_500":
            self._send_json(handler, 500, {"error": {"message": "Judge internal error"}})
            return

        if mode == "output_unparsable":
            self._send_json(handler, 200, self._chat_completion(model, "<<<OUTPUT_UNPARSABLE_RAW_TEXT>>>"))
            return
        if mode == "schema_invalid":
            bad_obj = {"criteria": [{"code": "D1.1", "status": "bogus_invalid_status"}]}
            self._send_json(handler, 200, self._chat_completion(model, json.dumps(bad_obj, ensure_ascii=False)))
            return

        ctx = _extract_judge_context(body.get("messages") or [])
        issued = ctx["issued_criteria"]
        segments = ctx["segments"]
        utt_id, seg_id, seg_text = segments[0]
        valid_quote = _pick_unique_quote(seg_text, max_cp=120)
        default_level = int(cfg.get("default_level", 4))
        overrides = dict(cfg.get("level_overrides") or {})

        criteria: list[dict[str, Any]] = []
        for idx, code in enumerate(issued):
            seg_u, seg_s, seg_t = segments[idx % len(segments)]
            q = _pick_unique_quote(seg_t, max_cp=120)
            lvl = int(overrides.get(code, default_level))
            criteria.append(
                {
                    "code": code,
                    "status": "observed",
                    "level": lvl,
                    "evidence": [{"utteranceId": seg_u, "segmentId": seg_s, "quote": q}],
                    "finding": f"stub judge：{code} 已在作答句段中给出可定位证据。",
                    "action": "补充具体责任人与截止时间节点。",
                    "example": "示范：我将在周四16点前提交核心流程联调确认单。",
                }
            )

        if mode == "unknown_criterion":
            criteria.append(
                {
                    "code": "D9.9",
                    "status": "observed",
                    "level": 4,
                    "evidence": [{"utteranceId": utt_id, "segmentId": seg_id, "quote": valid_quote}],
                    "finding": "未知指标。",
                    "action": "无。",
                    "example": "无。",
                }
            )
        elif mode == "invalid_level":
            criteria[0]["level"] = 7
        elif mode == "missing_evidence":
            criteria[0]["evidence"] = []
        elif mode == "evidence_not_in_snapshot":
            criteria[0]["evidence"] = [{"utteranceId": "answer-nonexistent-999", "segmentId": "s1", "quote": valid_quote}]
        elif mode == "quote_not_in_segment":
            criteria[0]["evidence"] = [
                {
                    "utteranceId": utt_id,
                    "segmentId": seg_id,
                    "quote": "这段文字绝对不存在于学生当前句段中_ERR_999",
                }
            ]
        elif mode == "quote_not_unique":
            rep_target: tuple[str, str, str] | None = None
            for seg_u, seg_s, seg_t in segments:
                try:
                    rep_ch = _pick_repeated_char(seg_t)
                    rep_target = (seg_u, seg_s, rep_ch)
                    break
                except ValueError:
                    continue
            if rep_target is None:
                self._send_json(
                    handler,
                    500,
                    {"error": {"message": "Cannot produce quote_not_unique: no repeated substring in confirmed answer segments"}},
                )
                return
            criteria[0]["evidence"] = [
                {
                    "utteranceId": rep_target[0],
                    "segmentId": rep_target[1],
                    "quote": rep_target[2],
                }
            ]
        elif mode == "role_utterance_quoted":
            criteria[0]["evidence"] = [
                {
                    "utteranceId": "role-01",
                    "segmentId": "s1",
                    "quote": "请问目前具体卡在哪个环节？",
                }
            ]

        judge_payload = {
            "schemaVersion": "1.0.0",
            "sampleId": f"sample-{sample_seq:02d}",
            "kind": "primary",
            "snapshotId": ctx["snapshot_id"],
            "scenarioStableKey": ctx["scenario_stable_key"],
            "judge": {
                "provider": "openai-compatible",
                "modelId": model,
                "temperature": float(body.get("temperature", 0.1) or 0.1),
            },
            "issuedCriteria": issued,
            "criteria": criteria,
            "rejected": [],
            "requestKey": ctx["request_key"],
        }
        content = json.dumps(judge_payload, ensure_ascii=False, allow_nan=False)
        self._send_json(handler, 200, self._chat_completion(model, content, finish_reason="stop"))

    def _respond_asr(
        self,
        handler: BaseHTTPRequestHandler,
        fields: dict[str, str],
        files: dict[str, tuple[str, str, bytes]],
    ) -> None:
        with self._lock:
            cfg = copy.deepcopy(self._asr_cfg)
            next_item = self._asr_cfg["queue"].pop(0) if self._asr_cfg["queue"] else None

        if isinstance(next_item, dict):
            cfg.update(next_item)
        elif isinstance(next_item, str):
            cfg["mode"] = next_item

        mode = cfg["mode"]
        if mode == "timeout":
            time.sleep(float(cfg.get("delay_sec", 2.0)))
            self._send_json(handler, 504, {"error": {"message": "ASR timeout"}})
            return
        if mode == "http_401":
            self._send_json(handler, 401, {"error": {"message": "Invalid API key for ASR"}})
            return
        if mode == "http_500":
            self._send_json(handler, 500, {"error": {"message": "ASR backend failure"}})
            return
        if "file" not in files or not files["file"][2]:
            self._send_json(handler, 400, {"error": {"message": "Missing multipart audio file"}})
            return
        if not fields.get("model"):
            self._send_json(handler, 400, {"error": {"message": "Missing multipart model field"}})
            return
        if mode == "empty_text":
            self._send_json(handler, 200, {"text": ""})
            return
        self._send_json(handler, 200, {"text": str(cfg.get("text", ""))})


__all__ = ["JUDGE_REJECTION_REASONS", "OpenAIStubServer", "RecordedRequest"]
