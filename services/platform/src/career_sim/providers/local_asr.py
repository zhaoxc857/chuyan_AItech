"""内置零配置本地语音识别（ASR）适配器：sherpa-onnx SenseVoiceSmall int8。

完全离线推理（``egress=False``）；支持环境变量 / 随包携带 / 用户缓存目录自动发现，
以及带 SHA-256 校验的原子临时目录下载与 Windows 非 ASCII 短路径回退。
"""

from __future__ import annotations

import contextlib
import hashlib
import ipaddress
import logging
import os
import shutil
import sys
import tarfile
import threading
import time
import urllib.request
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from career_sim.audio import AudioDecodeError, decode_audio_to_pcm16k
from career_sim.providers.base import (
    AsrRequest,
    AsrResult,
    AsrUnrecognized,
    ProviderUnavailable,
    Usage,
)
from career_sim.textutil import count_code_points, normalize_text

logger = logging.getLogger("career_sim.providers.local_asr")

MODEL_SUBDIR = "sensevoice-small-int8"
MODEL_ID = "sensevoice-small-int8"
MODEL_FILENAME = "model.int8.onnx"
TOKENS_FILENAME = "tokens.txt"

DEFAULT_SENSEVOICE_ARCHIVE_URL = (
    "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/"
    "sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2"
)
DEFAULT_SENSEVOICE_ARCHIVE_SHA256 = (
    "7305f7905bfcf77fa0b39388a313f3da35c68d971661a65475b56fb2162c8e63"
)
DEFAULT_SENSEVOICE_FILE_MIRRORS: tuple[str, ...] = (
    "https://modelscope.cn/models/Mr7Cat/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09/resolve/master",
    "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09/resolve/main",
    "https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09/resolve/main",
)
DEFAULT_FILE_SHA256: dict[str, str] = {
    MODEL_FILENAME: "12ca1a2ae7ecf3e0019ef2822307ee0b5cadc9196569e379b4c4026f8205276d",
    TOKENS_FILENAME: "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
}

_DOWNLOAD_LOCK = threading.Lock()
_DOWNLOAD_TIMEOUT_SEC = 20
_DOWNLOAD_BUDGET_SEC = 90
_HASH_CACHE_LOCK = threading.Lock()
_VERIFIED_HASH_CACHE: dict[Path, tuple[int, int, str]] = {}
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_loopback_url(url: str) -> bool:
    try:
        raw_host = urlsplit(url).hostname or ""
    except ValueError:
        return False
    host = raw_host.strip().lower().removesuffix(".")
    if not host:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _to_ascii_or_short_path(path: Path) -> str:
    """将 Windows 非 ASCII 路径转为 8.3 短路径，避免 C++ std::string 打开模型失败。"""
    resolved = str(path.resolve())
    if sys.platform != "win32" or resolved.isascii():
        return resolved
    try:
        import ctypes

        buf_len = ctypes.windll.kernel32.GetShortPathNameW(resolved, None, 0)
        if buf_len > 0:
            buf = ctypes.create_unicode_buffer(buf_len)
            written = ctypes.windll.kernel32.GetShortPathNameW(resolved, buf, buf_len)
            if written > 0:
                return buf.value
    except Exception:  # noqa: BLE001
        pass
    return resolved


def _has_complete_model(directory: Path) -> bool:
    model_file = directory / MODEL_FILENAME
    tokens_file = directory / TOKENS_FILENAME
    return (
        model_file.is_file()
        and tokens_file.is_file()
        and model_file.stat().st_size > 0
        and tokens_file.stat().st_size > 0
    )


def _verify_model_files(
    directory: Path,
    hashes: dict[str, str],
    *,
    use_cache: bool = False,
) -> tuple[bool, str | None]:
    if not _has_complete_model(directory):
        return False, "missing"

    for fname in (TOKENS_FILENAME, MODEL_FILENAME):
        expected = (hashes.get(fname) or "").strip().lower()
        if not expected:
            continue
        fpath = directory / fname
        try:
            stat = fpath.stat()
        except OSError:
            return False, "missing"
        resolved = fpath.resolve()
        if use_cache:
            with _HASH_CACHE_LOCK:
                cached = _VERIFIED_HASH_CACHE.get(resolved)
            if cached == (stat.st_size, stat.st_mtime_ns, expected):
                continue
        actual = _sha256_file(fpath).lower()
        if actual != expected:
            with _HASH_CACHE_LOCK:
                _VERIFIED_HASH_CACHE.pop(resolved, None)
            return False, f"corrupt:{fname}"
        if use_cache:
            with _HASH_CACHE_LOCK:
                _VERIFIED_HASH_CACHE[resolved] = (stat.st_size, stat.st_mtime_ns, expected)
    return True, None


def resolve_asr_model_dir(explicit_dir: Path | None = None) -> tuple[Path, list[Path]]:
    """按优先级返回 ``(首选写入/读取目录, 候选目录列表)``。

    优先级：
    1. 显式参数 ``explicit_dir`` / 环境变量 ``PLATFORM_ASR_MODEL_DIR``（设置时严格隔离，不回退全局缓存）；
    2. 随包携带目录（PyInstaller ``_MEIPASS`` / 可执行文件同级 / ``services/platform/models``）；
    3. 用户缓存目录（``CAREER_SIM_DATA_DIR`` 或 ``%LOCALAPPDATA%/career-sim`` 或 ``~/.cache/career-sim``）。
    """
    if explicit_dir is not None:
        target = explicit_dir.expanduser()
        return target, [target]

    env_dir = os.environ.get("PLATFORM_ASR_MODEL_DIR", "").strip()
    if env_dir:
        target = Path(env_dir).expanduser()
        return target, [target]

    candidates: list[Path] = []
    seen: set[Path] = set()

    def _add(path: Path) -> None:
        expanded = path.expanduser()
        if expanded not in seen:
            seen.add(expanded)
            candidates.append(expanded)

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        _add(Path(str(meipass)) / "models" / MODEL_SUBDIR)
    if getattr(sys, "frozen", False):
        _add(Path(sys.executable).resolve().parent / "models" / MODEL_SUBDIR)
    _add(Path(__file__).resolve().parents[3] / "models" / MODEL_SUBDIR)

    data_dir = os.environ.get("CAREER_SIM_DATA_DIR", "").strip()
    if data_dir:
        _add(Path(data_dir) / "models" / MODEL_SUBDIR)
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            _add(Path(local_app) / "career-sim" / "models" / MODEL_SUBDIR)
    _add(Path.home() / ".cache" / "career-sim" / "models" / MODEL_SUBDIR)

    for candidate in candidates:
        if _has_complete_model(candidate):
            return candidate, candidates

    if data_dir:
        return Path(data_dir).expanduser() / "models" / MODEL_SUBDIR, candidates
    if sys.platform == "win32" and os.environ.get("LOCALAPPDATA", "").strip():
        return Path(os.environ["LOCALAPPDATA"].strip()) / "career-sim" / "models" / MODEL_SUBDIR, candidates
    return candidates[-1], candidates


def _sha256_file(path: Path) -> str:
    with open(path, "rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _download_to_file(
    url: str, dest: Path, *, expected_sha256: str | None = None, deadline: float | None = None
) -> None:
    remaining = deadline - time.monotonic() if deadline else _DOWNLOAD_TIMEOUT_SEC
    if remaining <= 0:
        raise TimeoutError("本地语音模型下载超时")
    timeout = min(remaining, _DOWNLOAD_TIMEOUT_SEC)
    req = urllib.request.Request(url, headers={"User-Agent": "career-sim-asr/1.0"})
    digest = hashlib.sha256()
    opener_cm = (
        _NO_PROXY_OPENER.open(req, timeout=timeout)
        if _is_loopback_url(url)
        else urllib.request.urlopen(req, timeout=timeout)
    )
    with opener_cm as resp, open(dest, "wb") as out:
        while True:
            if deadline and time.monotonic() >= deadline:
                raise TimeoutError("本地语音模型下载超时")
            chunk = resp.read1(1 << 20)
            if not chunk:
                break
            out.write(chunk)
            digest.update(chunk)
    actual = digest.hexdigest()
    if expected_sha256 and actual.lower() != expected_sha256.lower():
        raise ValueError(f"SHA-256 校验失败: expected={expected_sha256}, actual={actual}")


def _extract_model_from_tar_bz2(
    archive_path: Path,
    staging_dir: Path,
    *,
    expected_file_hashes: dict[str, str] | None,
) -> None:
    wanted = {MODEL_FILENAME, TOKENS_FILENAME}
    extracted: set[str] = set()
    with tarfile.open(archive_path, "r:bz2") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            leaf = Path(member.name).name
            if leaf not in wanted:
                continue
            src = tf.extractfile(member)
            if src is None:
                continue
            dest = staging_dir / leaf
            with src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out)
            extracted.add(leaf)

    if extracted != wanted:
        missing = sorted(wanted - extracted)
        raise ValueError(f"模型压缩包缺少必要文件: {', '.join(missing)}")

    if expected_file_hashes:
        for filename, expected_hash in expected_file_hashes.items():
            if expected_hash:
                actual = _sha256_file(staging_dir / filename)
                if actual.lower() != expected_hash.lower():
                    raise ValueError(
                        f"{filename} SHA-256 校验失败: expected={expected_hash}, actual={actual}"
                    )


def ensure_model_files(
    explicit_dir: Path | None = None,
    *,
    auto_download: bool = True,
    archive_url: str | None = DEFAULT_SENSEVOICE_ARCHIVE_URL,
    archive_sha256: str | None = DEFAULT_SENSEVOICE_ARCHIVE_SHA256,
    file_mirrors: Sequence[str] = DEFAULT_SENSEVOICE_FILE_MIRRORS,
    expected_file_hashes: dict[str, str] | None = None,
) -> Path:
    """确保本地 SenseVoice 模型文件存在，必要时原子下载并校验 SHA-256。"""
    hashes = DEFAULT_FILE_SHA256 if expected_file_hashes is None else expected_file_hashes
    target_dir, candidates = resolve_asr_model_dir(explicit_dir)
    saw_corrupt = False
    for candidate in candidates:
        ok, reason = _verify_model_files(candidate, hashes, use_cache=False)
        if ok:
            return candidate
        if reason and reason.startswith("corrupt:"):
            saw_corrupt = True

    if not auto_download:
        if saw_corrupt:
            raise ProviderUnavailable(
                "本地语音识别模型文件损坏，请重新下载或修复缓存",
                retryable=False,
                detail="local_asr_model_corrupt",
            )
        raise ProviderUnavailable(
            "本地语音识别模型尚未就绪，且已禁用自动下载。",
            retryable=False,
            detail="local_asr_model_missing",
        )

    with _DOWNLOAD_LOCK:
        target_dir, candidates = resolve_asr_model_dir(explicit_dir)
        for candidate in candidates:
            ok, _reason = _verify_model_files(candidate, hashes, use_cache=False)
            if ok:
                return candidate

        for fname in (MODEL_FILENAME, TOKENS_FILENAME):
            existing = target_dir / fname
            if existing.is_file():
                expected_hash = (hashes.get(fname) or "").strip().lower()
                corrupted = existing.stat().st_size <= 0 or (
                    bool(expected_hash) and _sha256_file(existing).lower() != expected_hash
                )
                if corrupted:
                    with contextlib.suppress(OSError):
                        with _HASH_CACHE_LOCK:
                            _VERIFIED_HASH_CACHE.pop(existing.resolve(), None)
                        existing.unlink(missing_ok=True)

        target_dir.mkdir(parents=True, exist_ok=True)
        staging_dir = target_dir.parent / f".tmp-{MODEL_SUBDIR}-{uuid.uuid4().hex}"
        staging_dir.mkdir(parents=True, exist_ok=True)
        errors: list[str] = []
        try:
            deadline = time.monotonic() + _DOWNLOAD_BUDGET_SEC
            downloaded = False
            if file_mirrors:
                for base_url in file_mirrors:
                    clean_base = base_url.rstrip("/")
                    try:
                        for fname in (MODEL_FILENAME, TOKENS_FILENAME):
                            _download_to_file(
                                f"{clean_base}/{fname}",
                                staging_dir / fname,
                                expected_sha256=hashes.get(fname), deadline=deadline,
                            )
                        downloaded = True
                        break
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"mirror({clean_base}): {exc}")
                        for fname in (MODEL_FILENAME, TOKENS_FILENAME):
                            (staging_dir / fname).unlink(missing_ok=True)

            if not downloaded and archive_url:
                archive_path = staging_dir / "model.tar.bz2"
                try:
                    _download_to_file(archive_url, archive_path, expected_sha256=archive_sha256, deadline=deadline)
                    _extract_model_from_tar_bz2(
                        archive_path,
                        staging_dir,
                        expected_file_hashes=hashes,
                    )
                    downloaded = True
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"archive({archive_url}): {exc}")
                    archive_path.unlink(missing_ok=True)

            if not downloaded or not _verify_model_files(staging_dir, hashes, use_cache=False)[0]:
                raise ProviderUnavailable(
                    "无法下载或校验本地语音识别模型，请检查网络或配置外接语音模型。",
                    retryable=True,
                    detail="; ".join(errors) or "model_download_failed",
                )

            for fname in (MODEL_FILENAME, TOKENS_FILENAME):
                os.replace(staging_dir / fname, target_dir / fname)
            return target_dir
        finally:
            shutil.rmtree(staging_dir, ignore_errors=True)


class LocalAsrProvider:
    """内置零配置本地 ASR（SenseVoiceSmall int8 via sherpa-onnx）。"""

    provider_id: str = "local-sherpa"
    egress: bool = False
    model_id: str = MODEL_ID

    def __init__(
        self,
        *,
        audio_loader: Callable[[str], bytes] | None = None,
        model_dir: Path | None = None,
        auto_download: bool = True,
        num_threads: int = 2,
        language: str = "auto",
        recognizer_factory: Callable[[Path], Any] | None = None,
        archive_url: str | None = DEFAULT_SENSEVOICE_ARCHIVE_URL,
        archive_sha256: str | None = DEFAULT_SENSEVOICE_ARCHIVE_SHA256,
        file_mirrors: Sequence[str] = DEFAULT_SENSEVOICE_FILE_MIRRORS,
        expected_file_hashes: dict[str, str] | None = None,
    ) -> None:
        self._audio_loader = audio_loader
        self._model_dir = model_dir
        self._auto_download = auto_download
        self._num_threads = max(1, int(num_threads))
        self._language = (language or "auto").strip() or "auto"
        self._recognizer_factory = recognizer_factory
        self._archive_url = archive_url
        self._archive_sha256 = archive_sha256
        self._file_mirrors = tuple(file_mirrors)
        self._expected_file_hashes = expected_file_hashes
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._recognizer: Any | None = None

    def is_model_ready(self) -> tuple[bool, str | None]:
        """非阻塞检查本地模型与推理运行时是否就绪（不触发下载）。"""
        if self._recognizer_factory is None:
            try:
                import sherpa_onnx  # noqa: F401
            except ImportError as exc:
                return False, f"sherpa_onnx_missing:{exc}"
        hashes = DEFAULT_FILE_SHA256 if self._expected_file_hashes is None else self._expected_file_hashes
        resolved, candidates = resolve_asr_model_dir(self._model_dir)
        corrupt_err: str | None = None
        for candidate in candidates:
            ok, reason = _verify_model_files(candidate, hashes, use_cache=True)
            if ok:
                return True, None
            if reason and reason.startswith("corrupt:") and corrupt_err is None:
                corrupt_err = f"model_corrupt:{candidate}:{reason}"
        return False, corrupt_err or f"model_not_cached:{resolved}"

    def _get_recognizer(self, *, allow_download: bool = True) -> Any:
        if self._recognizer is not None:
            return self._recognizer
        with self._lock:
            if self._recognizer is not None:
                return self._recognizer
            model_dir = ensure_model_files(
                self._model_dir,
                auto_download=allow_download and self._auto_download,
                archive_url=self._archive_url,
                archive_sha256=self._archive_sha256,
                file_mirrors=self._file_mirrors,
                expected_file_hashes=self._expected_file_hashes,
            )
            if self._recognizer_factory is not None:
                self._recognizer = self._recognizer_factory(model_dir)
                return self._recognizer

            try:
                import sherpa_onnx
            except ImportError as exc:
                raise ProviderUnavailable(
                    "缺少本地语音识别运行库 sherpa-onnx",
                    retryable=False,
                    detail=f"sherpa_onnx_missing:{exc}",
                ) from None

            model_path = _to_ascii_or_short_path(model_dir / MODEL_FILENAME)
            tokens_path = _to_ascii_or_short_path(model_dir / TOKENS_FILENAME)
            lang = _normalize_sensevoice_language(self._language)
            try:
                self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                    model=model_path,
                    tokens=tokens_path,
                    num_threads=self._num_threads,
                    sample_rate=16000,
                    feature_dim=80,
                    decoding_method="greedy_search",
                    debug=False,
                    provider="cpu",
                    language=lang,
                    use_itn=True,
                )
            except ProviderUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001
                raise ProviderUnavailable(
                    "本地语音识别引擎初始化失败",
                    retryable=False,
                    detail=f"local_asr_init_failed:{exc}",
                ) from None
            return self._recognizer

    def _infer(self, samples: list[float], *, preview: bool = False) -> tuple[str, str]:
        # 正式转写可等待，临时字幕遇忙直接跳过。不排队积压过期音频。
        if not self._infer_lock.acquire(blocking=not preview):
            raise ProviderUnavailable("本机语音识别正忙。", detail="local_asr_busy", retryable=True)
        try:
            if preview and not self.is_model_ready()[0]:
                raise ProviderUnavailable("本机语音识别模型尚未就绪。", retryable=False)
            recognizer = self._get_recognizer(allow_download=not preview)
            if preview and not any(samples):
                return "", ""
            stream = recognizer.create_stream()
            stream.accept_waveform(16000, samples)
            recognizer.decode_stream(stream)
            result = stream.result
            return normalize_text(str(result.text or "")).strip(), str(getattr(result, "lang", "") or "")
        except ProviderUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderUnavailable(
                "本地语音识别推理失败",
                retryable=False,
                detail=f"local_asr_infer_failed:{type(exc).__name__}",
            ) from None
        finally:
            self._infer_lock.release()

    def preview(self, samples: list[float]) -> str:
        """内存中的临时字幕，不经过录音暂存、作业队列或自动下载。"""
        return self._infer(samples, preview=True)[0]

    def transcribe(self, request: AsrRequest) -> AsrResult:
        if self._audio_loader is None:
            raise ProviderUnavailable(
                "ASR 音频读取器未配置",
                retryable=False,
                detail="audio_loader_missing",
            )
        try:
            audio_bytes = self._audio_loader(request.storage_key)
        except (OSError, ValueError) as exc:
            raise ProviderUnavailable(
                "音频暂存内容为空或不存在",
                retryable=False,
                detail=f"audio_load_failed:{type(exc).__name__}",
            ) from None
        if not audio_bytes:
            raise ProviderUnavailable(
                "音频暂存内容为空或不存在",
                retryable=False,
                detail="audio_missing",
            )

        try:
            decoded = decode_audio_to_pcm16k(audio_bytes, declared_mime=request.mime)
        except AudioDecodeError as exc:
            if exc.code == "decoder_unavailable":
                raise ProviderUnavailable(
                    exc.message,
                    retryable=False,
                    detail=exc.detail or exc.code,
                ) from None
            raise AsrUnrecognized(
                exc.message,
                detail=exc.detail or exc.code,
            ) from None

        t0 = time.perf_counter()
        text, detected_lang = self._infer(decoded.samples)

        elapsed_ms = max(1, int(round((time.perf_counter() - t0) * 1000.0)))
        if not text:
            raise AsrUnrecognized("语音未识别出有效文本", detail="empty_text")

        return AsrResult(
            text=text,
            confidence=0.92,
            model_id=self.model_id,
            usage=Usage(
                input_tokens=0,
                output_tokens=count_code_points(text),
                latency_ms=elapsed_ms,
            ),
            quality={
                "provider": self.provider_id,
                "language": detected_lang or self._language,
                "durationMs": decoded.duration_ms,
            },
        )


def _normalize_sensevoice_language(language: str) -> str:
    lower = (language or "").strip().lower()
    if not lower or lower == "auto":
        return "auto"
    if lower.startswith("zh"):
        return "zh"
    if lower.startswith("en"):
        return "en"
    if lower.startswith("ja"):
        return "ja"
    if lower.startswith("ko"):
        return "ko"
    if lower in {"yue", "cantonese"}:
        return "yue"
    return lower


__all__ = [
    "DEFAULT_FILE_SHA256",
    "DEFAULT_SENSEVOICE_ARCHIVE_SHA256",
    "DEFAULT_SENSEVOICE_ARCHIVE_URL",
    "DEFAULT_SENSEVOICE_FILE_MIRRORS",
    "MODEL_FILENAME",
    "MODEL_ID",
    "MODEL_SUBDIR",
    "TOKENS_FILENAME",
    "LocalAsrProvider",
    "ensure_model_files",
    "resolve_asr_model_dir",
]
