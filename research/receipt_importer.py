"""离线研究回执包校验、脱敏扫描与批量导入工具（仅 Python 标准库）。

对应 PROJECT.md § 接口契约 #4（research-receipt.v1）与 docs/delivery-and-study.md §4.3。
职责边界：
- 只校验与解包桌面端受控导出的脱敏研究回执（`.json` / 目录 / `.zip`），不连接平台数据库；
- 严格执行 RFC 8785 JCS 子集规范化与 SHA-256 摘要校验（任何 1 字节篡改均拒绝导入）；
- 递归扫描并拒绝直接 PII、原始音频字节/URI、本地用户路径与内部标识泄露；
- 导出结构化测量表（`sessions.csv`、`criteria.csv`、`paired_study.csv`），缺失/未观察保持为空，绝不记为 0。
"""

from __future__ import annotations

import argparse
import copy
import csv
import hashlib
import json
import math
import re
import sys
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from numbers import Integral, Real
from pathlib import Path
from typing import Any

STANDARD_DIMENSIONS: tuple[str, ...] = ("D1", "D2", "D3", "D4", "D5", "D6")
ACOUSTIC_FIELDS: tuple[str, ...] = (
    "speechRateCharsPerMin",
    "pauseCount",
    "totalPauseSec",
    "meanPauseSec",
    "fillerWordCount",
    "fillerRate",
    "effectiveSpeechSec",
)

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_WIN_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\/\s\"']+", re.IGNORECASE)
_POSIX_USER_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])/(?:Users|home)/[^/\s\"']+")
_CN_MOBILE_RE = re.compile(r"(?<![0-9A-Za-z])(?:\+?86[-\s]?)?1[3-9]\d{9}(?![0-9A-Za-z])")
_LANDLINE_RE = re.compile(r"(?<![0-9A-Za-z])0\d{2,3}-\d{7,8}(?![0-9A-Za-z])")

_FORBIDDEN_KEYS: frozenset[str] = frozenset(
    {
        "email",
        "emailaddress",
        "phone",
        "phonenumber",
        "mobile",
        "telephone",
        "username",
        "handle",
        "handlenorm",
        "handledisplay",
        "realname",
        "fullname",
        "studentid",
        "password",
        "apikey",
        "secret",
        "token",
        "rawaudio",
        "audiobytes",
        "audiopath",
        "localpath",
        "filepath",
        "snapshotid",
        "releaseid",
        "principalid",
        "accountid",
        "sessionid",
    }
)

_ALLOWED_ARMS = frozenset({"intervention", "control", "unspecified"})
_ALLOWED_TIMEPOINTS = frozenset({"T0", "T4", "practice"})
_ALLOWED_FORMS = frozenset({"form_a", "form_b"})
_ALLOWED_QUALITIES = frozenset({"complete", "partial", "insufficient"})
_ALLOWED_CRITERION_STATUSES = frozenset({"observed", "not_observed", "not_applicable"})

_MAX_ZIP_ENTRIES = 500
_MAX_ZIP_ENTRY_BYTES = 10 * 1024 * 1024
_MAX_ZIP_TOTAL_BYTES = 50 * 1024 * 1024
_MAX_JSON_BYTES = 10 * 1024 * 1024


class ReceiptVerificationError(ValueError):
    """回执包校验、反篡改、PII 扫描或归档安全检查失败。"""


def _format_jcs_float(value: float) -> str:
    """按 RFC 8785 §3.2.2.3（ECMAScript Number::toString）规范化有限浮点数。"""
    if not math.isfinite(value):
        raise ReceiptVerificationError("回执包含非有限浮点数，无法进行 JCS 规范化")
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
    """RFC 8785 JCS 规范化序列化（与后端及 JS JSON.stringify 一致）。"""
    if value is None:
        return "null"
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
                raise ReceiptVerificationError("JSON 对象键必须为字符串")
            parts.append(json.dumps(key, ensure_ascii=False) + ":" + canonical_jcs(value[key]))
        return "{" + ",".join(parts) + "}"
    raise ReceiptVerificationError(f"不支持的 JCS 类型: {type(value).__name__}")


def compute_jcs_sha256(payload: Any) -> str:
    """计算规范化 JCS UTF-8 字节的 64 位小写十六进制 SHA-256 摘要。"""
    serialized = canonical_jcs(payload)
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def parse_strict_json(raw_text: str) -> Any:
    """严格解析 JSON：拒绝 NaN/Infinity/-Infinity 与重复对象键。"""
    def _reject_constant(token: str) -> Any:
        raise ReceiptVerificationError(f"JSON 包含非法非有限常量: {token}")

    def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        for key, val in pairs:
            if key in obj:
                raise ReceiptVerificationError("JSON 对象包含重复键")
            obj[key] = val
        return obj

    try:
        return json.loads(
            raw_text,
            parse_constant=_reject_constant,
            object_pairs_hook=_reject_duplicate_keys,
        )
    except ReceiptVerificationError:
        raise
    except (json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise ReceiptVerificationError("JSON 格式无效") from exc


def scan_pii(obj: Any, *, forbidden_values: Sequence[str] = ()) -> list[str]:
    """递归检查禁用字段、直接 PII、原始音频字节/URI 与本地路径。

    返回的告警只包含规则名与字段路径，绝不回显命中的原始 PII 字符串。
    """
    findings: list[str] = []
    needles = [v for v in forbidden_values if isinstance(v, str) and v]

    def _scan_text(text: str, target_path: str) -> list[str]:
        hits: list[str] = []
        lower = text.lower()
        if "data:audio/" in lower:
            hits.append(f"raw_audio_data_uri:{target_path}")
        if (text.startswith("RIFF") and "WAVE" in text[:16]) or text.startswith(("OggS", "fLaC", "ID3")):
            hits.append(f"raw_audio_header:{target_path}")
        if len(text) >= 16 and text.startswith(("UklGR", "T2dnUw", "SUQz", "GkXfo")):
            hits.append(f"raw_audio_base64:{target_path}")
        if "file://" in lower:
            hits.append(f"file_uri:{target_path}")
        if _WIN_USER_PATH_RE.search(text):
            hits.append(f"windows_user_path:{target_path}")
        if _POSIX_USER_PATH_RE.search(text):
            hits.append(f"posix_user_path:{target_path}")
        if _EMAIL_RE.search(text):
            hits.append(f"email_pattern:{target_path}")
        if _CN_MOBILE_RE.search(text) or _LANDLINE_RE.search(text):
            hits.append(f"phone_pattern:{target_path}")
        for needle in needles:
            if needle in text:
                hits.append(f"forbidden_value:{target_path}")
        return hits

    def _walk(node: Any, path: str) -> None:
        if isinstance(node, dict):
            for key, val in node.items():
                key_str = str(key)
                redacted_path = f"{path}.<key>" if path else "<key>"
                key_hits = _scan_text(key_str, redacted_path)
                findings.extend(key_hits)
                safe_child_path = redacted_path if key_hits else (f"{path}.{key_str}" if path else key_str)
                norm_key = re.sub(r"[-_]", "", key_str.lower())
                if key_str.lower() in _FORBIDDEN_KEYS or norm_key in _FORBIDDEN_KEYS:
                    findings.append(f"forbidden_key:{safe_child_path}")
                _walk(val, safe_child_path)
        elif isinstance(node, list):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]")
        elif isinstance(node, str):
            findings.extend(_scan_text(node, path))

    _walk(obj, "")
    return findings


def _is_nonempty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def _is_finite_real(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, Real):
        return False
    try:
        return math.isfinite(float(val))
    except (OverflowError, TypeError, ValueError):
        return False


def _validate_session(session: Any, idx: int) -> list[str]:
    errors: list[str] = []
    prefix = f"payload.sessions[{idx}]"
    if not isinstance(session, dict):
        return [f"{prefix} must be an object"]

    digest = session.get("sessionDigest")
    if not _is_nonempty_str(digest) or any(ch.isspace() for ch in digest):
        errors.append(f"{prefix}.sessionDigest must be a non-empty string")
    for field in ("scenarioStableKey", "taskCode", "roleStableKey", "completedAt"):
        if not _is_nonempty_str(session.get(field)):
            errors.append(f"{prefix}.{field} missing or empty")

    rel_ver = session.get("releaseVersion")
    if rel_ver is not None and (isinstance(rel_ver, bool) or not isinstance(rel_ver, Integral) or int(rel_ver) < 1):
        errors.append(f"{prefix}.releaseVersion must be integer >= 1")

    prof = session.get("providerProfileId")
    if prof is not None and not _is_nonempty_str(prof):
        errors.append(f"{prefix}.providerProfileId must be non-empty string or null")
    for name, max_length in (("judgeProvider", 32), ("judgeModelId", 128), ("scorerPolicyVersion", 16)):
        if name in session and (not _is_nonempty_str(session[name]) or len(session[name]) > max_length):
            errors.append(f"{prefix}.{name} invalid")
    if "scriptFallbackUsed" in session and not isinstance(session["scriptFallbackUsed"], bool):
        errors.append(f"{prefix}.scriptFallbackUsed must be boolean")

    quality = session.get("quality")
    if quality not in _ALLOWED_QUALITIES:
        errors.append(f"{prefix}.quality invalid")

    overall = session.get("overallScore")
    if quality == "complete":
        if overall is None or not _is_finite_real(overall) or not (0.0 <= float(overall) <= 100.0):
            errors.append(f"{prefix}.overallScore must be finite number in [0, 100] when quality=complete")
    else:
        if overall is not None and (not _is_finite_real(overall) or not (0.0 <= float(overall) <= 100.0)):
            errors.append(f"{prefix}.overallScore must be null or finite number in [0, 100]")

    dims = session.get("dimensions")
    if not isinstance(dims, dict) or not dims:
        errors.append(f"{prefix}.dimensions must be a non-empty object")
    else:
        for dim_code, score in dims.items():
            if not _is_nonempty_str(dim_code):
                errors.append(f"{prefix}.dimensions key invalid")
                continue
            if dim_code in ACOUSTIC_FIELDS or "acoustic" in dim_code.lower():
                errors.append(f"{prefix}.dimensions must not contain acoustic field")
                continue
            if score is not None and (not _is_finite_real(score) or not (0.0 <= float(score) <= 100.0)):
                errors.append(f"{prefix}.dimensions.{dim_code} must be null or in [0, 100]")

    criteria = session.get("criteria")
    if not isinstance(criteria, list):
        errors.append(f"{prefix}.criteria must be a list")
    else:
        seen_codes: set[str] = set()
        for c_idx, item in enumerate(criteria):
            c_prefix = f"{prefix}.criteria[{c_idx}]"
            if not isinstance(item, dict):
                errors.append(f"{c_prefix} must be an object")
                continue
            code = item.get("code")
            if not _is_nonempty_str(code):
                errors.append(f"{c_prefix}.code missing")
            elif code in seen_codes:
                errors.append(f"{c_prefix}.code duplicate")
            else:
                seen_codes.add(code)

            status = item.get("status")
            if status not in _ALLOWED_CRITERION_STATUSES:
                errors.append(f"{c_prefix}.status invalid")
            level = item.get("level")
            if status == "observed":
                if isinstance(level, bool) or not isinstance(level, Integral) or not (1 <= int(level) <= 5):
                    errors.append(f"{c_prefix}.level must be integer 1..5 when status=observed")
            elif status in ("not_observed", "not_applicable"):
                if level is not None:
                    errors.append(f"{c_prefix}.level must be null when status={status}")

            weight = item.get("weight", 1.0)
            if not _is_finite_real(weight) or float(weight) <= 0.0:
                errors.append(f"{c_prefix}.weight must be > 0")

            quotes = item.get("evidenceQuotes")
            if quotes is not None and (
                not isinstance(quotes, list) or not all(isinstance(q, str) for q in quotes)
            ):
                errors.append(f"{c_prefix}.evidenceQuotes must be list of strings")

            req = item.get("required")
            if req is not None and not isinstance(req, bool):
                errors.append(f"{c_prefix}.required must be boolean")

    acoustic = session.get("auxiliaryAcoustic")
    if acoustic is not None:
        if not isinstance(acoustic, dict):
            errors.append(f"{prefix}.auxiliaryAcoustic must be object or null")
        else:
            for a_key, a_val in acoustic.items():
                if not _is_nonempty_str(a_key):
                    errors.append(f"{prefix}.auxiliaryAcoustic key invalid")
                elif a_val is not None and not _is_finite_real(a_val):
                    errors.append(f"{prefix}.auxiliaryAcoustic.{a_key} must be finite real or null")

    turns = session.get("transcriptTurns")
    if turns is not None:
        if not isinstance(turns, list):
            errors.append(f"{prefix}.transcriptTurns must be a list")
        else:
            for t_idx, turn in enumerate(turns):
                t_prefix = f"{prefix}.transcriptTurns[{t_idx}]"
                if not isinstance(turn, dict):
                    errors.append(f"{t_prefix} must be an object")
                    continue
                turn_idx = turn.get("turnIndex")
                if isinstance(turn_idx, bool) or not isinstance(turn_idx, Integral) or int(turn_idx) < 1:
                    errors.append(f"{t_prefix}.turnIndex must be integer >= 1")
                if not isinstance(turn.get("rolePrompt"), str):
                    errors.append(f"{t_prefix}.rolePrompt must be str")
                if not isinstance(turn.get("userConfirmedText"), str):
                    errors.append(f"{t_prefix}.userConfirmedText must be str")

    return errors


def verify_receipt(
    receipt: dict[str, Any],
    *,
    forbidden_values: Sequence[str] = (),
) -> tuple[bool, list[str]]:
    """校验 research-receipt.v1 完整性摘要、Schema 契约与脱敏规则。"""
    errors: list[str] = []
    if not isinstance(receipt, dict):
        return False, ["receipt must be a JSON object"]

    if receipt.get("schemaVersion") != "research-receipt.v1":
        errors.append("unexpected schemaVersion")
    if not _is_nonempty_str(receipt.get("exportedAt")):
        errors.append("missing exportedAt")

    integrity = receipt.get("integrity")
    payload = receipt.get("payload")
    if not isinstance(integrity, dict):
        errors.append("missing integrity object")
    else:
        if integrity.get("algorithm") != "sha256-jcs":
            errors.append("unexpected integrity.algorithm")
        digest = integrity.get("payloadDigest")
        if not isinstance(digest, str) or not _HEX64_RE.match(digest):
            errors.append("invalid integrity.payloadDigest format")
        elif payload is not None:
            try:
                expected = compute_jcs_sha256(payload)
            except ReceiptVerificationError as exc:
                errors.append(f"canonicalization failed: {exc}")
            else:
                if digest != expected:
                    errors.append("payloadDigest mismatch")

    if not isinstance(payload, dict):
        errors.append("missing payload object")
    else:
        if not _is_nonempty_str(payload.get("packageId")):
            errors.append("missing payload.packageId")
        if not _is_nonempty_str(payload.get("studyPseudonym")):
            errors.append("missing payload.studyPseudonym")
        if payload.get("studyArm") not in _ALLOWED_ARMS:
            errors.append("invalid payload.studyArm")
        if payload.get("timepoint") not in _ALLOWED_TIMEPOINTS:
            errors.append("invalid payload.timepoint")
        form_id = payload.get("formId")
        if form_id is not None and form_id not in _ALLOWED_FORMS:
            errors.append("invalid payload.formId")
        if not isinstance(payload.get("controlledMode"), bool):
            errors.append("payload.controlledMode must be boolean")

        sessions = payload.get("sessions")
        if not isinstance(sessions, list) or not sessions:
            errors.append("payload.sessions must be a non-empty list")
        else:
            for idx, session in enumerate(sessions):
                errors.extend(_validate_session(session, idx))

    for item in scan_pii(receipt, forbidden_values=forbidden_values):
        errors.append(f"pii:{item}")

    return len(errors) == 0, errors


def verify_receipt_dict(
    receipt: dict[str, Any],
    *,
    forbidden_values: Sequence[str] = (),
) -> dict[str, Any]:
    """校验研究回执字典；失败时抛出 ReceiptVerificationError。"""
    ok, errors = verify_receipt(receipt, forbidden_values=forbidden_values)
    if not ok:
        raise ReceiptVerificationError("; ".join(errors[:5]))
    return copy.deepcopy(receipt)


def _validate_zip_member_name(name: str) -> str:
    if "\x00" in name:
        raise ReceiptVerificationError("压缩包成员名包含非法 NUL 字节")
    if name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name):
        raise ReceiptVerificationError("压缩包禁止绝对路径或盘符路径")
    normalized = name.replace("\\", "/")
    parts = [part for part in normalized.split("/") if part]
    if any(part in (".", "..") for part in parts):
        raise ReceiptVerificationError("压缩包禁止目录穿越路径")
    return "/".join(parts)


def _read_zip_receipts(zip_path: Path) -> list[dict[str, Any]]:
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                raise ReceiptVerificationError("压缩包文件数量超出安全上限")

            total_size = 0
            json_entries: list[tuple[str, bytes]] = []
            for info in infos:
                if info.flag_bits & 0x1:
                    raise ReceiptVerificationError("压缩包禁止加密条目")
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise ReceiptVerificationError("压缩包禁止符号链接条目")
                clean_name = _validate_zip_member_name(info.filename)
                if info.is_dir():
                    continue
                if info.file_size > _MAX_ZIP_ENTRY_BYTES:
                    raise ReceiptVerificationError("压缩包单文件超出安全上限")
                if clean_name.lower().endswith(".json"):
                    chunks: list[bytes] = []
                    read_len = 0
                    with zf.open(info, "r") as member:
                        while True:
                            chunk = member.read(65536)
                            if not chunk:
                                break
                            read_len += len(chunk)
                            if read_len > _MAX_ZIP_ENTRY_BYTES:
                                raise ReceiptVerificationError("压缩包单文件实际解压大小超出上限")
                            chunks.append(chunk)
                    raw_bytes = b"".join(chunks)
                    total_size += len(raw_bytes)
                    if total_size > _MAX_ZIP_TOTAL_BYTES:
                        raise ReceiptVerificationError("压缩包解压总体积超出安全上限")
                    json_entries.append((clean_name, raw_bytes))
                else:
                    total_size += info.file_size
                    if total_size > _MAX_ZIP_TOTAL_BYTES:
                        raise ReceiptVerificationError("压缩包解压总体积超出安全上限")
    except ReceiptVerificationError:
        raise
    except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
        raise ReceiptVerificationError("无法读取研究回执压缩包") from exc

    if not json_entries:
        raise ReceiptVerificationError("压缩包中未发现 JSON 研究回执")

    by_basename: dict[str, list[tuple[str, bytes]]] = {}
    for clean_name, raw_bytes in json_entries:
        base = clean_name.rsplit("/", 1)[-1].lower()
        by_basename.setdefault(base, []).append((clean_name, raw_bytes))

    # 支持拆分式 manifest.json + payload.json 归档布局
    if "manifest.json" in by_basename and "payload.json" in by_basename:
        if len(json_entries) != 2:
            raise ReceiptVerificationError("拆分式研究压缩包只能包含 manifest.json 与 payload.json")
        try:
            manifest_text = by_basename["manifest.json"][0][1].decode("utf-8")
            payload_text = by_basename["payload.json"][0][1].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ReceiptVerificationError("研究回执 JSON 必须为有效 UTF-8 编码") from exc
        manifest_obj = parse_strict_json(manifest_text)
        payload_obj = parse_strict_json(payload_text)
        if not isinstance(manifest_obj, dict) or not isinstance(payload_obj, dict):
            raise ReceiptVerificationError("拆分式回执 manifest.json 与 payload.json 必须为 JSON 对象")
        if "payload" in manifest_obj:
            raise ReceiptVerificationError("拆分式回执 manifest.json 不得重复包含 payload")
        combined = dict(manifest_obj)
        combined["payload"] = payload_obj
        return [combined]

    parsed: list[dict[str, Any]] = []
    for _name, raw_bytes in sorted(json_entries, key=lambda item: item[0]):
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ReceiptVerificationError("研究回执 JSON 必须为有效 UTF-8 编码") from exc
        obj = parse_strict_json(text)
        if not isinstance(obj, dict):
            raise ReceiptVerificationError("研究回执顶层必须为 JSON 对象")
        parsed.append(obj)
    return parsed


def _load_source_objects(source: str | Path) -> list[dict[str, Any]]:
    path = Path(source)
    if not path.exists():
        raise ReceiptVerificationError("研究回执路径不存在")
    if path.is_symlink():
        raise ReceiptVerificationError("研究回执路径禁止符号链接")

    if path.is_dir():
        files = sorted(
            (p for p in path.rglob("*.json") if p.is_file() and not p.is_symlink()),
            key=lambda p: p.as_posix(),
        )
        if not files:
            raise ReceiptVerificationError("研究回执目录中未找到 JSON 文件")
        objects: list[dict[str, Any]] = []
        for fp in files:
            objects.extend(_load_source_objects(fp))
        return objects

    suffix = path.suffix.lower()
    if suffix == ".zip":
        return _read_zip_receipts(path)
    if suffix == ".json":
        try:
            if path.stat().st_size > _MAX_JSON_BYTES:
                raise ReceiptVerificationError("单个回执 JSON 超出大小上限")
            raw_bytes = path.read_bytes()
            if len(raw_bytes) > _MAX_JSON_BYTES:
                raise ReceiptVerificationError("单个回执 JSON 超出大小上限")
            text = raw_bytes.decode("utf-8")
        except ReceiptVerificationError:
            raise
        except (OSError, UnicodeDecodeError) as exc:
            raise ReceiptVerificationError("无法按 UTF-8 读取研究回执文件") from exc
        obj = parse_strict_json(text)
        if not isinstance(obj, dict):
            raise ReceiptVerificationError("研究回执顶层必须为 JSON 对象")
        return [obj]

    raise ReceiptVerificationError("不支持的研究回执文件格式；仅支持 .json、目录或 .zip")


@dataclass(frozen=True)
class ImportedStudyData:
    packages: list[dict[str, Any]]
    sessions: list[dict[str, Any]]
    criteria_rows: list[dict[str, Any]]
    paired_rows: list[dict[str, Any]]
    admission: dict[str, Any]


_FORM_TASKS = {"form_a": {"i01", "c01"}, "form_b": {"i02", "p01"}}


def _complete_measurement(session: dict[str, Any]) -> bool:
    """两套核心卷的每道题均绑定 D1–D6，允许非必需指标弃权。"""
    observed = set()
    for item in session["criteria"]:
        if item["status"] == "observed" and re.fullmatch(r"D[1-8]\.[1-9]", item["code"]):
            observed.add(item["code"].split(".")[0])
        elif item.get("required"):
            return False
    return all(
        dim in observed and session["dimensions"].get(dim) is not None
        for dim in STANDARD_DIMENSIONS
    )


def _has_confirmed_evidence(session: dict[str, Any]) -> bool:
    """每项已观察行为至少要有一条可在单轮脱敏学生原话中核对的短引。"""
    answers = [turn["userConfirmedText"] for turn in session["transcriptTurns"]]
    for item in session["criteria"]:
        if item["status"] != "observed":
            continue
        # 角色提示、跨轮拼接和只有脱敏占位符的短引不能证明学生作答。
        if not any(
            re.sub(r"\[REDACTED(?:_[A-Z_]+)?\]", "", quote).strip()
            and any(quote in answer for answer in answers)
            for quote in item.get("evidenceQuotes") or []
        ):
            return False
    return True


def _judge_protocol(session: dict[str, Any]) -> tuple[str | None, ...]:
    # 同一型号与评分策略可能采用不同版本的评审提示及引文格式。
    return tuple(session[key] for key in ("judgeProvider", "providerProfileId", "judgeModelId", "scorerPolicyVersion"))


def _completion_time(value: str) -> datetime | None:
    """只比较带有明确时区的完成时间，避免受研究者电脑所在时区影响。"""
    if not re.fullmatch(r"\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(?:\.\d+)?(?:[Zz]|[+-]\d\d:[0-5]\d)", value):
        return None
    try:
        return datetime.fromisoformat(value.upper())
    except ValueError:
        return None


def _admission(sessions: Sequence[dict[str, Any]], *, demo: bool) -> dict[str, Any]:
    """按完整前后测准入。保留所有导入行，正式统计只能使用核准的集合。"""
    reasons: dict[str, set[str]] = {s["sessionDigest"]: set() for s in sessions}
    participants: dict[str, list[dict[str, Any]]] = {}
    for s in sessions:
        why = reasons[s["sessionDigest"]]
        if demo:
            continue
        if s["timepoint"] not in ("T0", "T4"):
            why.add("not_pre_or_post")
            continue
        participants.setdefault(s["studyPseudonym"], []).append(s)
        if s["studyArm"] not in ("control", "intervention"):
            why.add("unknown_arm")
        if not s["controlledMode"]:
            why.add("not_controlled")
        if s["quality"] != "complete":
            why.add("quality_not_complete")
        elif not _complete_measurement(s):
            why.add("incomplete_measurement")
        elif not _has_confirmed_evidence(s):
            why.add("unverified_evidence")
        version = s["releaseVersion"]
        expected_code = s["scenarioStableKey"].upper()
        if version and version > 1:
            expected_code += f"-v{version}"
        if not version or s["taskCode"] != expected_code:
            why.add("task_version_mismatch")
        if s["scriptFallbackUsed"] is None:
            why.add("unknown_fallback")
        elif s["scriptFallbackUsed"]:
            why.add("script_fallback")
        if s["judgeProvider"] == "mock" or (s["providerProfileId"] or "").startswith("mock"):
            why.add("simulated_judge")
        elif s["judgeProvider"] != "openai-compatible" or any(
            (s[key] or "").strip().lower() in ("", "unknown", "[redacted]")
            for key in ("judgeModelId", "scorerPolicyVersion", "providerProfileId")
        ):
            why.add("unknown_judge")

    for rows in participants.values():
        if len({s["studyArm"] for s in rows}) > 1:
            raise ReceiptVerificationError("同一受试者在不同回执中的分组标签冲突")
        pair_errors: set[str] = set()
        forms = set()
        times: dict[str, list[datetime]] = {"T0": [], "T4": []}
        for tp in ("T0", "T4"):
            group = [s for s in rows if s["timepoint"] == tp]
            for s in group:
                completed = _completion_time(s["completedAt"])
                if completed is None:
                    reasons[s["sessionDigest"]].add("invalid_completion_time")
                else:
                    times[tp].append(completed)
            form = group[0]["formId"] if group else None
            forms.add(form)
            if (
                len(group) != 2 or any(s["formId"] != form for s in group)
                or {s["scenarioStableKey"] for s in group} != _FORM_TASKS.get(form)
            ):
                pair_errors.add("incomplete_form")
        if forms != set(_FORM_TASKS):
            pair_errors.add("form_order_mismatch")
        if times["T0"] and times["T4"] and min(times["T4"]) <= max(times["T0"]):
            pair_errors.add("timepoint_order_mismatch")
        if len({_judge_protocol(s) for s in rows}) != 1:
            pair_errors.add("inconsistent_judge")
        if any(reasons[s["sessionDigest"]] for s in rows):
            pair_errors.add("ineligible_pair")
        for s in rows:
            reasons[s["sessionDigest"]].update(pair_errors)

    if not demo:
        # 没有指定基准版本时不能按导入顺序挑选某批模型，提示按方案拆分后重跑。
        comparable = [s for s in sessions if not reasons[s["sessionDigest"]]]
        protocols = {_judge_protocol(s) for s in comparable}
        task_versions = {(s["scenarioStableKey"], s["releaseVersion"]) for s in comparable}
        if len(protocols) > 1 or len(task_versions) > sum(map(len, _FORM_TASKS.values())):
            for s in comparable:
                reasons[s["sessionDigest"]].add("mixed_protocol")

    included = sorted(digest for digest, why in reasons.items() if not why)
    excluded = [
        {"sessionDigest": s["sessionDigest"], "timepoint": s["timepoint"], "taskCode": s["taskCode"],
         "reasons": sorted(reasons[s["sessionDigest"]])}
        for s in sessions if reasons[s["sessionDigest"]]
    ]
    return {"mode": "demo" if demo else "formal", "includedSessions": len(included),
            "excludedSessions": len(excluded), "includedDigests": included, "exclusions": excluded}


def _transcript_summary(turns: Sequence[dict[str, Any]] | None) -> str:
    if not turns:
        return ""
    total_chars = sum(len(str(t.get("userConfirmedText", ""))) for t in turns)
    return f"turns={len(turns)};chars={total_chars}"


def _build_paired_rows(sessions: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    by_participant: dict[str, dict[str, list[dict[str, Any]]]] = {}
    arm_by_participant: dict[str, str] = {}

    for sess in sessions:
        tp = sess["timepoint"]
        if tp not in ("T0", "T4"):
            continue
        pseudo = sess["studyPseudonym"]
        arm = sess["studyArm"]
        if pseudo in arm_by_participant and arm_by_participant[pseudo] != arm:
            raise ReceiptVerificationError("同一受试者在不同回执中的分组标签冲突")
        arm_by_participant[pseudo] = arm
        by_participant.setdefault(pseudo, {"T0": [], "T4": []})[tp].append(sess)

    paired: list[dict[str, Any]] = []
    for pseudo in sorted(by_participant.keys()):
        arm = arm_by_participant[pseudo]
        if arm not in ("control", "intervention"):
            continue
        t0_list = [s for s in by_participant[pseudo]["T0"] if s["quality"] == "complete"]
        t4_list = [s for s in by_participant[pseudo]["T4"] if s["quality"] == "complete"]
        if not t0_list or not t4_list:
            continue

        def _agg(sess_list: list[dict[str, Any]], prefix: str) -> dict[str, Any]:
            forms = sorted({s["formId"] for s in sess_list if s.get("formId")})
            form_val = forms[0] if len(forms) == 1 else ("+".join(forms) if forms else "")
            overalls = [float(s["overallScore"]) for s in sess_list if s["overallScore"] is not None]
            row: dict[str, Any] = {
                f"{prefix}FormId": form_val,
                f"{prefix}_overallScore": sum(overalls) / len(overalls) if overalls else None,
            }
            for dim in STANDARD_DIMENSIONS:
                vals = [
                    float(s["dimensions"][dim])
                    for s in sess_list
                    if s["dimensions"].get(dim) is not None
                ]
                row[f"{prefix}_{dim}"] = sum(vals) / len(vals) if vals else None
            for ac_key in ACOUSTIC_FIELDS:
                vals = [
                    float(s["auxiliaryAcoustic"][ac_key])
                    for s in sess_list
                    if isinstance(s.get("auxiliaryAcoustic"), dict)
                    and s["auxiliaryAcoustic"].get(ac_key) is not None
                ]
                row[f"{prefix}_{ac_key}"] = sum(vals) / len(vals) if vals else None
            return row

        t0_agg = _agg(t0_list, "pre")
        t4_agg = _agg(t4_list, "post")
        paired.append(
            {
                "studyPseudonym": pseudo,
                "studyArm": arm,
                "groupCode": 0 if arm == "control" else 1,
                **t0_agg,
                **t4_agg,
            }
        )
    return paired


def import_receipts(
    sources: str | Path | Sequence[str | Path],
    *,
    forbidden_values: Sequence[str] = (),
    demo: bool = False,
) -> ImportedStudyData:
    """批量校验并导入一个或多个研究回执文件、目录或压缩包。"""
    if isinstance(sources, (str, Path)):
        source_list: list[str | Path] = [sources]
    else:
        source_list = list(sources)
    if not source_list:
        raise ReceiptVerificationError("至少需要提供一个研究回执输入路径")

    verified_packages: list[dict[str, Any]] = []
    seen_package_ids: set[str] = set()
    seen_session_digests: set[str] = set()
    seen_timepoint_tasks: set[tuple[str, str, str]] = set()

    flat_sessions: list[dict[str, Any]] = []
    criteria_rows: list[dict[str, Any]] = []

    for src in source_list:
        for raw_obj in _load_source_objects(src):
            verified = verify_receipt_dict(raw_obj, forbidden_values=forbidden_values)
            payload = verified["payload"]
            pkg_id = payload["packageId"]
            if pkg_id in seen_package_ids:
                raise ReceiptVerificationError("检测到重复的 packageId，拒绝重复导入")
            seen_package_ids.add(pkg_id)
            verified_packages.append(verified)

            pseudo = payload["studyPseudonym"]
            arm = payload["studyArm"]
            tp = payload["timepoint"]
            form_id = payload.get("formId")
            controlled = payload["controlledMode"]
            exported_at = verified["exportedAt"]

            for sess in payload["sessions"]:
                s_digest = sess["sessionDigest"]
                if s_digest in seen_session_digests:
                    raise ReceiptVerificationError("检测到重复的 sessionDigest，拒绝重复导入")
                seen_session_digests.add(s_digest)

                task_code = sess["taskCode"]
                if tp in ("T0", "T4"):
                    tp_key = (pseudo, tp, task_code)
                    if tp_key in seen_timepoint_tasks:
                        raise ReceiptVerificationError("同一受试者在相同时间点与任务下存在重复回执")
                    seen_timepoint_tasks.add(tp_key)

                criteria = sess.get("criteria", [])
                observed_count = sum(1 for c in criteria if c.get("status") == "observed")
                bound_count = sum(1 for c in criteria if c.get("status") != "not_applicable")
                turns = sess.get("transcriptTurns") or []
                acoustic = sess.get("auxiliaryAcoustic") or {}

                flat_sessions.append(
                    {
                        "packageId": pkg_id,
                        "studyPseudonym": pseudo,
                        "studyArm": arm,
                        "timepoint": tp,
                        "formId": form_id,
                        "controlledMode": controlled,
                        "exportedAt": exported_at,
                        "sessionDigest": s_digest,
                        "scenarioStableKey": sess["scenarioStableKey"],
                        "taskCode": task_code,
                        "releaseVersion": sess.get("releaseVersion"),
                        "roleStableKey": sess["roleStableKey"],
                        "completedAt": sess["completedAt"],
                        "providerProfileId": sess.get("providerProfileId"),
                        "judgeProvider": sess.get("judgeProvider"),
                        "judgeModelId": sess.get("judgeModelId"),
                        "scorerPolicyVersion": sess.get("scorerPolicyVersion"),
                        "scriptFallbackUsed": sess.get("scriptFallbackUsed"),
                        "quality": sess["quality"],
                        "overallScore": sess.get("overallScore"),
                        "dimensions": copy.deepcopy(sess.get("dimensions", {})),
                        "criteria": copy.deepcopy(criteria),
                        "observedCriteriaCount": observed_count,
                        "boundCriteriaCount": bound_count,
                        "auxiliaryAcoustic": copy.deepcopy(acoustic) if sess.get("auxiliaryAcoustic") is not None else None,
                        "transcriptTurns": copy.deepcopy(turns),
                        "transcriptTurnCount": len(turns),
                        "transcriptSummary": _transcript_summary(turns),
                    }
                )

                for crit in criteria:
                    criteria_rows.append(
                        {
                            "packageId": pkg_id,
                            "studyPseudonym": pseudo,
                            "studyArm": arm,
                            "timepoint": tp,
                            "formId": form_id or "",
                            "sessionDigest": s_digest,
                            "taskCode": task_code,
                            "code": crit["code"],
                            "status": crit["status"],
                            "level": crit.get("level"),
                            "weight": crit.get("weight", 1.0),
                            "evidenceQuoteCount": len(crit.get("evidenceQuotes") or []),
                        }
                    )

    admission = _admission(flat_sessions, demo=demo)
    included = set(admission["includedDigests"])
    paired_rows = _build_paired_rows([s for s in flat_sessions if s["sessionDigest"] in included])
    return ImportedStudyData(
        packages=verified_packages,
        sessions=flat_sessions,
        criteria_rows=criteria_rows,
        paired_rows=paired_rows,
        admission=admission,
    )


def _csv_cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def export_tabular_csvs(imported: ImportedStudyData, out_dir: str | Path) -> dict[str, Path]:
    """将已校验导入的数据导出为 sessions.csv、criteria.csv 与 paired_study.csv。"""
    dest = Path(out_dir)
    dest.mkdir(parents=True, exist_ok=True)

    sessions_path = dest / "sessions.csv"
    exclusions = {r["sessionDigest"]: r["reasons"] for r in imported.admission["exclusions"]}
    session_headers = [
        "packageId", "studyPseudonym", "studyArm", "timepoint", "formId", "controlledMode",
        "sessionDigest", "scenarioStableKey", "taskCode", "releaseVersion", "roleStableKey",
        "completedAt", "providerProfileId", "quality", "overallScore",
        "judgeProvider", "judgeModelId", "scorerPolicyVersion", "scriptFallbackUsed",
        "analysisMode", "exclusionReasons",
        *STANDARD_DIMENSIONS,
        "observedCriteriaCount", "boundCriteriaCount",
        *ACOUSTIC_FIELDS,
        "transcriptTurnCount", "transcriptSummary",
    ]
    with sessions_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(session_headers)
        for sess in imported.sessions:
            dims = sess["dimensions"]
            ac = sess["auxiliaryAcoustic"] or {}
            writer.writerow(
                [
                    _csv_cell(sess["packageId"]),
                    _csv_cell(sess["studyPseudonym"]),
                    _csv_cell(sess["studyArm"]),
                    _csv_cell(sess["timepoint"]),
                    _csv_cell(sess["formId"]),
                    _csv_cell(sess["controlledMode"]),
                    _csv_cell(sess["sessionDigest"]),
                    _csv_cell(sess["scenarioStableKey"]),
                    _csv_cell(sess["taskCode"]),
                    _csv_cell(sess["releaseVersion"]),
                    _csv_cell(sess["roleStableKey"]),
                    _csv_cell(sess["completedAt"]),
                    _csv_cell(sess["providerProfileId"]),
                    _csv_cell(sess["quality"]),
                    _csv_cell(sess["overallScore"]),
                    *(_csv_cell(sess.get(k)) for k in ("judgeProvider", "judgeModelId", "scorerPolicyVersion", "scriptFallbackUsed")),
                    imported.admission["mode"],
                    "|".join(exclusions.get(sess["sessionDigest"], [])),
                    *(_csv_cell(dims.get(d)) for d in STANDARD_DIMENSIONS),
                    _csv_cell(sess["observedCriteriaCount"]),
                    _csv_cell(sess["boundCriteriaCount"]),
                    *(_csv_cell(ac.get(k)) for k in ACOUSTIC_FIELDS),
                    _csv_cell(sess["transcriptTurnCount"]),
                    _csv_cell(sess["transcriptSummary"]),
                ]
            )

    criteria_path = dest / "criteria.csv"
    criteria_headers = [
        "packageId", "studyPseudonym", "studyArm", "timepoint", "formId",
        "sessionDigest", "taskCode", "code", "status", "level", "weight", "evidenceQuoteCount",
    ]
    with criteria_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(criteria_headers)
        for row in imported.criteria_rows:
            writer.writerow([_csv_cell(row.get(h)) for h in criteria_headers])

    paired_path = dest / "paired_study.csv"
    paired_headers = [
        "studyPseudonym", "studyArm", "groupCode", "preFormId", "postFormId", "analysisMode",
        "pre_overallScore", "post_overallScore",
        *(f"pre_{d}" for d in STANDARD_DIMENSIONS),
        *(f"post_{d}" for d in STANDARD_DIMENSIONS),
        *(f"pre_{k}" for k in ACOUSTIC_FIELDS),
        *(f"post_{k}" for k in ACOUSTIC_FIELDS),
    ]
    with paired_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(paired_headers)
        for row in imported.paired_rows:
            writer.writerow([imported.admission["mode"] if h == "analysisMode" else _csv_cell(row.get(h)) for h in paired_headers])

    return {
        "sessions_csv": sessions_path,
        "criteria_csv": criteria_path,
        "paired_study_csv": paired_path,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.exit(2, "错误：命令行参数无效；请使用 --help 查看用法。\n")


def main(argv: list[str] | None = None) -> int:
    parser = _ArgumentParser(
        prog="receipt_importer.py",
        description="离线研究回执包（research-receipt.v1）校验与汇总导出工具",
        allow_abbrev=False,
    )
    parser.add_argument("command", choices=("verify", "import"))
    parser.add_argument("--input", nargs="+", required=True, help="回执 JSON、目录或 ZIP 路径")
    parser.add_argument("--out-dir", help="import 命令输出 CSV 的目标目录")
    parser.add_argument("--demo", action="store_true", help="仅用于演示旧回执和模拟评分，结果不得用于正式研究")
    args = parser.parse_args(argv)

    try:
        if args.command == "verify" and args.out_dir is not None:
            raise ReceiptVerificationError("verify 命令不接受 --out-dir")
        imported = import_receipts(args.input, demo=args.demo)
        if args.command == "import":
            if not args.out_dir or not args.out_dir.strip():
                raise ReceiptVerificationError("import 命令需要指定 --out-dir")
            export_tabular_csvs(imported, args.out_dir)
            print(
                f"imported packages={len(imported.packages)} "
                f"sessions={len(imported.sessions)} paired={len(imported.paired_rows)} "
                f"mode={imported.admission['mode']} excluded={imported.admission['excludedSessions']}"
            )
        else:
            print(f"verified packages={len(imported.packages)} sessions={len(imported.sessions)}")
    except ReceiptVerificationError:
        print("错误：研究回执校验或导入失败（可能存在篡改、格式错误或敏感信息泄露）。", file=sys.stderr)
        return 2
    except OSError:
        print("错误：无法读取输入或写入导出目录。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
