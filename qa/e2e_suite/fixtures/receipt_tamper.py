"""RFC 8785 JCS SHA-256 verification, tampering, and PII scanning for research receipts."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import re
from collections.abc import Sequence
from typing import Any

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_WIN_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\/\s\"']+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

_FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "email",
        "phone",
        "mobile",
        "password",
        "apikey",
        "api_key",
        "secret",
        "token",
        "handle",
        "username",
        "realname",
        "rawaudio",
        "raw_audio",
        "audiobytes",
        "audio_bytes",
        "audiopath",
        "audio_path",
        "localpath",
        "local_path",
        "user_name",
        "real_name",
        "phone_number",
        "email_address",
        "file_path",
        "filepath",
        "snapshotid",
        "releaseid",
    }
)


def _format_jcs_float(value: float) -> str:
    """Serialize finite float per RFC 8785 §3.2.2.3 (ECMAScript Number::toString)."""
    if not math.isfinite(value):
        raise ValueError(f"Non-finite float is not valid in JCS: {value!r}")
    if value == 0.0:
        return "0"
    sign = "-" if value < 0 else ""
    raw = repr(abs(value))
    if "e" in raw:
        mant, exp = raw.split("e")
        digits = mant.replace(".", "").rstrip("0")
        n = int(exp) + 1
    else:
        int_p, frac_p = raw.split(".")
        if int_p == "0":
            stripped = frac_p.lstrip("0")
            n = -(len(frac_p) - len(stripped))
            digits = stripped.rstrip("0")
        else:
            n = len(int_p)
            digits = (int_p + ("" if frac_p == "0" else frac_p)).rstrip("0")
    k = len(digits)
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = digits[:n] + "." + digits[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    elif k == 1:
        body = f"{digits}e{n - 1:+d}"
    else:
        body = f"{digits[0]}.{digits[1:]}e{n - 1:+d}"
    return sign + body


def canonical_jcs(value: Any) -> str:
    """Strict RFC 8785 JCS canonical serialization matching backend and research importer."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _format_jcs_float(value)
    if isinstance(value, list):
        return "[" + ",".join(canonical_jcs(item) for item in value) + "]"
    if isinstance(value, dict):
        parts: list[str] = []
        for key in sorted(value.keys()):
            if not isinstance(key, str):
                raise TypeError(f"Object keys must be str: {key!r}")
            parts.append(json.dumps(key, ensure_ascii=False) + ":" + canonical_jcs(value[key]))
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"Unsupported JCS type: {type(value).__name__}")


def compute_jcs_sha256(payload: Any) -> str:
    """Compute lowercase 64-char hex SHA-256 over canonical JCS UTF-8 bytes."""
    serialized = canonical_jcs(payload)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def scan_pii(receipt: Any, *, forbidden_values: Sequence[str] = ()) -> list[str]:
    """Recursively scan receipt for forbidden keys, audio leaks, user paths, emails, and secrets."""
    findings: list[str] = []
    needles = [str(v) for v in forbidden_values if isinstance(v, str) and v]

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, val in node.items():
                key_str = str(key)
                child_path = f"{path}.{key_str}" if path else key_str
                if key_str.lower() in _FORBIDDEN_KEYS:
                    findings.append(f"forbidden_key:{child_path}")
                _walk(val, child_path)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")
        elif isinstance(node, str):
            if "data:audio/" in node.lower():
                findings.append(f"raw_audio_data_uri:{path}")
            if node.startswith("RIFF") and "WAVE" in node[:16]:
                findings.append(f"raw_wav_header:{path}")
            if _WIN_USER_PATH_RE.search(node):
                findings.append(f"windows_user_path:{path}")
            if _EMAIL_RE.search(node):
                findings.append(f"email_pattern:{path}")
            for needle in needles:
                if needle in node:
                    findings.append(f"forbidden_value:{path}")

    _walk(receipt, "")
    return findings


def verify_receipt(
    receipt: dict[str, Any],
    *,
    forbidden_values: Sequence[str] = (),
) -> tuple[bool, list[str]]:
    """Verify `research-receipt.v1` structure, JCS SHA-256 digest, and PII absence."""
    errors: list[str] = []
    if not isinstance(receipt, dict):
        return False, ["receipt must be a JSON object"]

    if receipt.get("schemaVersion") != "research-receipt.v1":
        errors.append(f"unexpected schemaVersion: {receipt.get('schemaVersion')!r}")

    integrity = receipt.get("integrity")
    payload = receipt.get("payload")
    if not isinstance(integrity, dict):
        errors.append("missing integrity object")
    else:
        if integrity.get("algorithm") != "sha256-jcs":
            errors.append(f"unexpected algorithm: {integrity.get('algorithm')!r}")
        digest = integrity.get("payloadDigest")
        if not isinstance(digest, str) or not _HEX64_RE.match(digest):
            errors.append(f"invalid payloadDigest format: {digest!r}")
        elif payload is not None:
            expected = compute_jcs_sha256(payload)
            if digest != expected:
                errors.append(f"payloadDigest mismatch: got {digest}, expected {expected}")

    if not isinstance(payload, dict):
        errors.append("missing payload object")
    else:
        if not isinstance(payload.get("packageId"), str) or not payload["packageId"].strip():
            errors.append("missing payload.packageId")
        if not isinstance(payload.get("studyPseudonym"), str) or not payload["studyPseudonym"].strip():
            errors.append("missing payload.studyPseudonym")
        if not isinstance(payload.get("sessions"), list):
            errors.append("missing payload.sessions list")

    pii = scan_pii(receipt, forbidden_values=forbidden_values)
    for item in pii:
        errors.append(f"pii:{item}")

    return len(errors) == 0, errors


def tamper_payload_byte(receipt: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy with a 1-byte/1-char mutation inside `payload` without updating digest."""
    mutated = copy.deepcopy(receipt)
    payload = mutated.get("payload")
    if isinstance(payload, dict):
        sessions = payload.get("sessions")
        if isinstance(sessions, list) and sessions and isinstance(sessions[0], dict):
            score = sessions[0].get("overallScore")
            if isinstance(score, (int, float)) and not isinstance(score, bool):
                sessions[0]["overallScore"] = round(float(score) + 0.1, 4)
                return mutated
        pseudonym = str(payload.get("studyPseudonym", "anon"))
        payload["studyPseudonym"] = pseudonym[:-1] + ("Z" if not pseudonym.endswith("Z") else "Y")
    return mutated


def tamper_digest(receipt: dict[str, Any]) -> dict[str, Any]:
    """Return a deep copy with the first hex nibble of `integrity.payloadDigest` flipped."""
    mutated = copy.deepcopy(receipt)
    integrity = mutated.get("integrity")
    if isinstance(integrity, dict) and isinstance(integrity.get("payloadDigest"), str):
        digest = integrity["payloadDigest"]
        if digest:
            first = "1" if digest[0] == "0" else "0"
            integrity["payloadDigest"] = first + digest[1:]
    return mutated


__all__ = [
    "canonical_jcs",
    "compute_jcs_sha256",
    "scan_pii",
    "tamper_digest",
    "tamper_payload_byte",
    "verify_receipt",
]
