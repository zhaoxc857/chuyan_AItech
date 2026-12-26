"""音频暂存、格式魔数校验、WAV PCM 语音活动检测与声学辅助指标。

所有声学指标仅作独立辅助展示，严禁混入 6 维主分或综合分。
仅使用 Python 标准库（wave / struct / array / hashlib / unicodedata / re）。
"""

from __future__ import annotations

import io
import logging
import math
import os
import re
import struct
import sys
import tempfile
import unicodedata
import uuid
import wave
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from career_sim.errors import ApiError
from career_sim.errors import ErrorCode as E
from career_sim.textutil import normalize_text

if TYPE_CHECKING:
    from career_sim.config import Settings

logger = logging.getLogger("career_sim.audio")

MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_AUDIO_BODY_BYTES = MAX_AUDIO_BYTES + 256 * 1024
MAX_PREVIEW_BYTES = 44 + 6 * 16000 * 2
MAX_AUDIO_DURATION_MS = 120_000
PAUSE_MIN_SEC = 0.250
FRAME_WINDOW_SEC = 0.020
MOCK_ASR_NOTICE = "本次使用模拟转写，声学数据仅供演示。"

_MIME_INFO: dict[str, tuple[str, str, str]] = {
    "audio/wav": ("audio/wav", "wav", "wav"),
    "audio/x-wav": ("audio/wav", "wav", "wav"),
    "audio/wave": ("audio/wav", "wav", "wav"),
    "audio/webm": ("audio/webm", "webm", "webm"),
    "audio/ogg": ("audio/ogg", "ogg", "ogg"),
    "audio/mp4": ("audio/mp4", "mp4", "m4a"),
    "audio/x-m4a": ("audio/mp4", "mp4", "m4a"),
    "audio/m4a": ("audio/mp4", "mp4", "m4a"),
    "audio/mpeg": ("audio/mpeg", "mpeg", "mp3"),
    "audio/mp3": ("audio/mpeg", "mpeg", "mp3"),
}

_FILLER_RE = re.compile(
    r"(?:怎么说呢|就是说|其实吧|嗯+|呃+|啊+|哦+|唉+|哎+|那个|这个|就是|然后|对吧)"
    r"|\b(?:um+|uh+|er+|like|you\s+know)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AudioFeatures:
    """从音频波形（或压缩容器回退）提取的时序声学特征。"""

    pause_count: int
    total_pause_sec: float
    mean_pause_sec: float
    effective_speech_sec: float
    notice: str | None = None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "pauseCount": int(self.pause_count),
            "totalPauseSec": round(self.total_pause_sec, 3),
            "meanPauseSec": round(self.mean_pause_sec, 3),
            "effectiveSpeechSec": round(self.effective_speech_sec, 3),
        }
        if self.notice:
            payload["notice"] = self.notice[:300]
        return payload


@dataclass(frozen=True)
class InspectedAudio:
    """上传校验后的音频元数据与特征。"""

    mime: str
    fmt: str
    ext: str
    size_bytes: int
    duration_ms: int
    known_duration_ms: int | None
    audio_features: AudioFeatures


@dataclass(frozen=True)
class DecodedPcmAudio:
    """统一解码后的 16 kHz 单声道 float32 PCM 波形（归一化至 [-1.0, 1.0]）。"""

    samples: list[float]
    sample_rate: int
    duration_ms: int
    fmt: str
    rms: float
    peak: float


class AudioDecodeError(ValueError):
    """音频解码或异常音频边界检查失败。"""

    def __init__(self, code: str, message: str, *, detail: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.detail = detail or code


# ---------------------------------------------------------------------------
# 暂存路径限制与读写清理
# ---------------------------------------------------------------------------


def resolve_audio_staging_dir(
    settings_or_dir: Settings | Path | str | None = None,
) -> Path:
    """解析音频暂存目录；未配置时回落到系统临时目录或环境变量。"""
    if isinstance(settings_or_dir, Path):
        return settings_or_dir.expanduser()
    if isinstance(settings_or_dir, str) and settings_or_dir.strip():
        return Path(settings_or_dir.strip()).expanduser()
    if settings_or_dir is not None:
        configured = getattr(settings_or_dir, "audio_staging_dir", None)
        if configured is not None:
            return Path(configured).expanduser()
    env_dir = os.environ.get("PLATFORM_AUDIO_STAGING_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser()
    return Path(tempfile.gettempdir()) / "career-sim-audio-staging"


def _confined_path(staging_dir: Path, storage_key: str) -> Path:
    if not isinstance(storage_key, str) or not storage_key.strip() or "\x00" in storage_key:
        raise ValueError("无效的音频存储键")
    candidate = Path(storage_key)
    if candidate.is_absolute():
        raise ValueError("音频存储键不允许为绝对路径")
    base = staging_dir.resolve()
    target = (base / candidate).resolve()
    if target == base or not target.is_relative_to(base):
        raise ValueError("音频存储键越界")
    return target


def save_audio(
    settings_or_dir: Settings | Path | str | None,
    data: bytes,
    *,
    ext: str,
) -> str:
    """将校验后的音频原子写入暂存目录，返回随机 storage_key。"""
    clean_ext = ext.lstrip(".").lower()
    if not clean_ext or not clean_ext.isalnum():
        raise ValueError("无效的音频扩展名")
    staging_dir = resolve_audio_staging_dir(settings_or_dir)
    staging_dir.mkdir(parents=True, exist_ok=True)
    storage_key = f"{uuid.uuid4().hex}.{clean_ext}"
    target = _confined_path(staging_dir, storage_key)
    tmp_path = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
    try:
        tmp_path.write_bytes(data)
        tmp_path.replace(target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return storage_key


def load_audio(
    settings_or_dir: Settings | Path | str | None,
    storage_key: str,
) -> bytes:
    """读取受限暂存目录下的音频字节；文件缺失返回空字节。"""
    staging_dir = resolve_audio_staging_dir(settings_or_dir)
    target = _confined_path(staging_dir, storage_key)
    if not target.is_file():
        return b""
    return target.read_bytes()


def delete_audio(
    settings_or_dir: Settings | Path | str | None,
    storage_key: str,
) -> bool:
    """删除受限暂存目录下的物理音频文件；缺失或越界键不抛错。"""
    try:
        staging_dir = resolve_audio_staging_dir(settings_or_dir)
        target = _confined_path(staging_dir, storage_key)
        if target.is_file():
            target.unlink(missing_ok=True)
            return True
        return False
    except (ValueError, OSError) as exc:
        logger.warning("清理音频暂存文件跳过 (%s): %s", storage_key, exc)
        return False


# ---------------------------------------------------------------------------
# 格式魔数检测与上传校验
# ---------------------------------------------------------------------------


def _normalize_mime(declared_mime: str | None) -> str:
    if not declared_mime:
        return ""
    return declared_mime.split(";", 1)[0].strip().lower()


def _detect_container(data: bytes) -> tuple[str, str, str] | None:
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return ("audio/wav", "wav", "wav")
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return ("audio/webm", "webm", "webm")
    if data.startswith(b"OggS"):
        return ("audio/ogg", "ogg", "ogg")
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return ("audio/mp4", "mp4", "m4a")
    if data.startswith(b"ID3") or (
        len(data) >= 3
        and data[0] == 0xFF
        and (data[1] & 0xE0) == 0xE0
        and (data[1] & 0x06) != 0x00
        and (data[2] & 0xF0) != 0xF0
    ):
        return ("audio/mpeg", "mpeg", "mp3")
    return None


def validate_and_inspect_audio(
    data: bytes,
    *,
    declared_mime: str | None = None,
    duration_ms: int | None = None,
) -> InspectedAudio:
    """校验音频大小、魔数容器、声明 MIME、时长并提取声学时序特征。"""
    if len(data) == 0:
        raise ApiError(E.VALIDATION_FAILED, "录音文件不能为空。", retryable=False)
    if len(data) > MAX_AUDIO_BYTES:
        raise ApiError(
            E.AUDIO_TOO_LARGE,
            "录音超过 8 MiB 上限，请缩短录制或改用文字作答。",
            retryable=False,
        )

    detected = _detect_container(data)
    if detected is None:
        raise ApiError(
            E.AUDIO_FORMAT_UNSUPPORTED,
            "不支持的音频格式或文件头无效，请改用文字作答。",
            retryable=False,
        )
    canon_mime, fmt, ext = detected

    norm_declared = _normalize_mime(declared_mime)
    if norm_declared and norm_declared != "application/octet-stream":
        declared_info = _MIME_INFO.get(norm_declared)
        if declared_info is None or declared_info[1] != fmt:
            raise ApiError(
                E.AUDIO_FORMAT_UNSUPPORTED,
                "不支持的音频格式或文件头与声明类型不匹配。",
                retryable=False,
            )

    if duration_ms is not None:
        if duration_ms <= 0:
            raise ApiError(E.VALIDATION_FAILED, "录音时长必须大于 0。", retryable=False)
        if duration_ms > MAX_AUDIO_DURATION_MS:
            raise ApiError(
                E.AUDIO_TOO_LONG,
                "单段录音最长 120 秒，请分段录制或改用文字作答。",
                retryable=False,
            )

    known_duration_ms: int | None = None
    if fmt == "wav":
        wav_parsed = False
        try:
            with wave.open(io.BytesIO(data), "rb") as wf:
                nchannels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                framerate = wf.getframerate()
                nframes = wf.getnframes()
                comptype = wf.getcomptype()
                raw_frames = wf.readframes(nframes)
            wav_parsed = True
        except wave.Error:
            wav_parsed = False
        except (EOFError, ValueError):
            raise ApiError(
                E.AUDIO_FORMAT_UNSUPPORTED,
                "无效的 WAV 音频文件。",
                retryable=False,
            ) from None

        if not wav_parsed:
            try:
                decoded = decode_audio_to_pcm16k(
                    data,
                    declared_mime=declared_mime,
                    reject_silence=False,
                    min_duration_ms=1,
                )
            except AudioDecodeError as exc:
                if exc.code == "audio_too_long":
                    raise ApiError(
                        E.AUDIO_TOO_LONG,
                        exc.message,
                        retryable=False,
                    ) from None
                raise ApiError(
                    E.AUDIO_FORMAT_UNSUPPORTED,
                    "无效的 WAV 音频文件。",
                    retryable=False,
                ) from None
            measured_ms = max(1, min(MAX_AUDIO_DURATION_MS, decoded.duration_ms))
            known_duration_ms = measured_ms
            staging_duration_ms = measured_ms
            features = _extract_mono_pcm_features(decoded.samples, decoded.sample_rate)
        else:
            if (
                nchannels < 1
                or sampwidth not in {1, 2, 3, 4}
                or framerate <= 0
                or nframes <= 0
                or len(raw_frames) < nchannels * sampwidth
            ):
                raise ApiError(
                    E.AUDIO_FORMAT_UNSUPPORTED,
                    "WAV 音频参数不支持或内容损坏。",
                    retryable=False,
                )

            actual_frames = min(nframes, len(raw_frames) // (nchannels * sampwidth))
            if actual_frames <= 0:
                raise ApiError(
                    E.AUDIO_FORMAT_UNSUPPORTED,
                    "WAV 音频帧数据为空。",
                    retryable=False,
                )
            if actual_frames > framerate * 120:
                raise ApiError(
                    E.AUDIO_TOO_LONG,
                    "单段录音最长 120 秒，请分段录制或改用文字作答。",
                    retryable=False,
                )
            measured_ms = max(1, min(MAX_AUDIO_DURATION_MS, int(round((actual_frames / framerate) * 1000.0))))
            known_duration_ms = measured_ms
            staging_duration_ms = measured_ms
            if comptype == "NONE":
                features = _extract_wav_pcm_features(
                    raw_frames=raw_frames,
                    nchannels=nchannels,
                    sampwidth=sampwidth,
                    framerate=framerate,
                    actual_frames=actual_frames,
                )
            else:
                features = audio_features_from_duration(known_duration_ms, fmt)
    else:
        known_duration_ms = duration_ms if duration_ms is not None else None
        staging_duration_ms = duration_ms if duration_ms is not None else 1
        features = audio_features_from_duration(known_duration_ms, fmt)

    return InspectedAudio(
        mime=canon_mime,
        fmt=fmt,
        ext=ext,
        size_bytes=len(data),
        duration_ms=staging_duration_ms,
        known_duration_ms=known_duration_ms,
        audio_features=features,
    )


# ---------------------------------------------------------------------------
# WAV PCM VAD & 声学指标计算
# ---------------------------------------------------------------------------


def audio_features_from_duration(duration_ms: int | None, fmt: str) -> AudioFeatures:
    """压缩容器或无本地 WAV 波形时的特征回退。"""
    if fmt == "wav" and duration_ms is not None and duration_ms > 0:
        return AudioFeatures(
            pause_count=0,
            total_pause_sec=0.0,
            mean_pause_sec=0.0,
            effective_speech_sec=round(duration_ms / 1000.0, 3),
            notice="当前音频未执行本地 PCM 停顿检测，语速基于录音时长估算。",
        )
    if duration_ms is not None and duration_ms > 0:
        return AudioFeatures(
            pause_count=0,
            total_pause_sec=0.0,
            mean_pause_sec=0.0,
            effective_speech_sec=round(duration_ms / 1000.0, 3),
            notice="当前音频为压缩格式，未执行本地 PCM 停顿检测，语速基于录音总时长估算。",
        )
    return AudioFeatures(
        pause_count=0,
        total_pause_sec=0.0,
        mean_pause_sec=0.0,
        effective_speech_sec=0.0,
        notice="当前音频为压缩格式且未提供时长，停顿与语速指标不可用，仅统计填充词。",
    )


def preview_samples(data: bytes) -> list[float]:
    """预览只接受录音器输出的标准 44 字节头、16 kHz 单声道 PCM16 WAV。"""
    if len(data) > MAX_PREVIEW_BYTES:
        raise ApiError(E.AUDIO_TOO_LARGE, "字幕片段不能超过 6 秒。")
    size = len(data) - 44
    if size <= 0 or size % 2 or data[:44] != struct.pack(
        "<4sI8sIHHIIHH4sI", b"RIFF", size + 36, b"WAVEfmt ", 16, 1, 1,
        16000, 32000, 2, 16, b"data", size,
    ):
        raise ApiError(E.AUDIO_FORMAT_UNSUPPORTED, "字幕预览需要 16 kHz 单声道 PCM16 WAV 短音频。")
    return _decode_pcm_samples(data[44:], nchannels=1, sampwidth=2, actual_frames=size // 2)


def _decode_pcm_samples(
    raw_frames: bytes,
    *,
    nchannels: int,
    sampwidth: int,
    actual_frames: int,
) -> list[float]:
    total_samples = actual_frames * nchannels
    byte_len = total_samples * sampwidth
    view = raw_frames[:byte_len]
    if sampwidth == 1:
        return [(b - 128) / 128.0 for b in view]
    if sampwidth == 2:
        arr2 = array("h")
        arr2.frombytes(view)
        if sys.byteorder == "big":
            arr2.byteswap()
        return [v / 32768.0 for v in arr2]
    if sampwidth == 3:
        return [
            int.from_bytes(view[offset : offset + 3], "little", signed=True) / 8388608.0
            for offset in range(0, byte_len, 3)
        ]
    arr4 = array("i")
    arr4.frombytes(view)
    if sys.byteorder == "big":
        arr4.byteswap()
    return [v / 2147483648.0 for v in arr4]


def _extract_wav_pcm_features(
    *,
    raw_frames: bytes,
    nchannels: int,
    sampwidth: int,
    framerate: int,
    actual_frames: int,
) -> AudioFeatures:
    samples = _decode_pcm_samples(
        raw_frames,
        nchannels=nchannels,
        sampwidth=sampwidth,
        actual_frames=actual_frames,
    )
    frame_samples = max(1, int(round(framerate * FRAME_WINDOW_SEC)))
    frame_rms: list[float] = []
    frame_durs: list[float] = []
    for start in range(0, actual_frames, frame_samples):
        end = min(actual_frames, start + frame_samples)
        chunk = samples[start * nchannels : end * nchannels]
        rms = math.sqrt(sum(sample * sample for sample in chunk) / len(chunk))
        frame_rms.append(rms)
        frame_durs.append((end - start) / framerate)

    if not frame_rms:
        return AudioFeatures(
            pause_count=0,
            total_pause_sec=0.0,
            mean_pause_sec=0.0,
            effective_speech_sec=0.0,
            notice="录音中未检测到有效语音能量。",
        )

    sorted_rms = sorted(frame_rms)
    p95_index = min(len(sorted_rms) - 1, int(0.95 * (len(sorted_rms) - 1)))
    p95_rms = sorted_rms[p95_index]
    threshold = max(0.003, min(0.015, 0.15 * p95_rms))

    is_active = [rms >= threshold for rms in frame_rms]
    active_indices = [idx for idx, active in enumerate(is_active) if active]
    if not active_indices:
        return AudioFeatures(
            pause_count=0,
            total_pause_sec=0.0,
            mean_pause_sec=0.0,
            effective_speech_sec=0.0,
            notice="录音中未检测到有效语音能量。",
        )

    first = active_indices[0]
    last = active_indices[-1]
    span_sec = sum(frame_durs[first : last + 1])

    pauses: list[float] = []
    silent_run_sec = 0.0
    for idx in range(first + 1, last):
        if not is_active[idx]:
            silent_run_sec += frame_durs[idx]
        elif silent_run_sec > 0.0:
            if silent_run_sec >= PAUSE_MIN_SEC:
                pauses.append(silent_run_sec)
            silent_run_sec = 0.0
    if silent_run_sec >= PAUSE_MIN_SEC:
        pauses.append(silent_run_sec)

    pause_count = len(pauses)
    total_pause_sec = sum(pauses)
    mean_pause_sec = (total_pause_sec / pause_count) if pause_count > 0 else 0.0
    effective_speech_sec = max(0.0, span_sec - total_pause_sec)
    return AudioFeatures(
        pause_count=pause_count,
        total_pause_sec=round(total_pause_sec, 3),
        mean_pause_sec=round(mean_pause_sec, 3),
        effective_speech_sec=round(effective_speech_sec, 3),
        notice=None,
    )


def _downmix_to_mono(samples: list[float], nchannels: int) -> list[float]:
    if nchannels <= 1:
        return samples
    frame_count = len(samples) // nchannels
    mono: list[float] = []
    for idx in range(frame_count):
        base = idx * nchannels
        mono.append(sum(samples[base : base + nchannels]) / nchannels)
    return mono


def _resample_linear(samples: list[float], src_rate: int, dst_rate: int = 16000) -> list[float]:
    if src_rate == dst_rate or not samples:
        return samples
    if len(samples) == 1:
        return list(samples)
    out_len = max(1, int(round(len(samples) * dst_rate / src_rate)))
    if out_len == 1:
        return [samples[0]]
    scale = (len(samples) - 1) / (out_len - 1)
    out: list[float] = []
    max_idx = len(samples) - 1
    for i in range(out_len):
        pos = i * scale
        lo = int(pos)
        hi = min(max_idx, lo + 1)
        frac = pos - lo
        out.append(samples[lo] * (1.0 - frac) + samples[hi] * frac)
    return out


def decode_audio_to_pcm16k(
    data: bytes,
    *,
    declared_mime: str | None = None,
    max_bytes: int = MAX_AUDIO_BYTES,
    max_duration_ms: int = MAX_AUDIO_DURATION_MS,
    min_duration_ms: int = 50,
    reject_silence: bool = True,
) -> DecodedPcmAudio:
    """严格解码 WAV / WebM / OGG / MP4 / MP3 至 16 kHz 单声道 float32 PCM。"""
    if len(data) == 0:
        raise AudioDecodeError("empty_audio", "录音文件不能为空。")
    if len(data) > max_bytes:
        raise AudioDecodeError("audio_too_large", "录音超过 8 MiB 上限，请缩短录制或改用文字作答。")

    detected = _detect_container(data)
    if detected is None:
        raise AudioDecodeError("unsupported_format", "不支持的音频格式或文件头无效，请改用文字作答。")
    _, fmt, _ = detected

    norm_declared = _normalize_mime(declared_mime)
    if norm_declared and norm_declared != "application/octet-stream":
        declared_info = _MIME_INFO.get(norm_declared)
        if declared_info is None or declared_info[1] != fmt:
            raise AudioDecodeError(
                "mime_mismatch",
                "不支持的音频格式或文件头与声明类型不匹配。",
            )

    samples: list[float] = []
    decoded_via_wav = False

    if fmt == "wav":
        wav_parsed = False
        try:
            with wave.open(io.BytesIO(data), "rb") as wf:
                nchannels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                framerate = wf.getframerate()
                nframes = wf.getnframes()
                comptype = wf.getcomptype()
                raw_frames = wf.readframes(nframes)
            wav_parsed = True
        except wave.Error:
            wav_parsed = False
        except (EOFError, ValueError):
            raise AudioDecodeError("corrupt_audio", "无效的 WAV 音频文件。") from None

        if wav_parsed and comptype == "NONE":
            actual_frames = min(nframes, len(raw_frames) // max(1, nchannels * sampwidth))
            if (
                nchannels < 1
                or sampwidth not in {1, 2, 3, 4}
                or framerate <= 0
                or nframes <= 0
                or actual_frames <= 0
            ):
                raise AudioDecodeError("corrupt_audio", "WAV 音频参数不支持或帧数据为空。")
            if (actual_frames / framerate) * 1000.0 > max_duration_ms:
                raise AudioDecodeError(
                    "audio_too_long",
                    "单段录音最长 120 秒，请分段录制或改用文字作答。",
                )
            pcm = _decode_pcm_samples(
                raw_frames,
                nchannels=nchannels,
                sampwidth=sampwidth,
                actual_frames=actual_frames,
            )
            mono = _downmix_to_mono(pcm, nchannels)
            samples = _resample_linear(mono, framerate, 16000)
            decoded_via_wav = True

    if not decoded_via_wav:
        try:
            import av
        except ImportError as exc:
            raise AudioDecodeError(
                "decoder_unavailable",
                "缺少音频解码组件 PyAV",
                detail=f"av_missing:{exc}",
            ) from None

        max_samples = int(16000 * (max_duration_ms / 1000.0)) + 1600
        try:
            with av.open(io.BytesIO(data), mode="r") as container:
                audio_stream = next((s for s in container.streams if s.type == "audio"), None)
                if audio_stream is None:
                    raise AudioDecodeError("corrupt_audio", "音频文件中未找到有效音频流。")
                resampler = av.AudioResampler(format="flt", layout="mono", rate=16000)

                def _append_resampled(resampled_frames: list[Any]) -> None:
                    for out_frame in resampled_frames:
                        expected_bytes = int(out_frame.samples) * 4
                        raw_plane = bytes(out_frame.planes[0])[:expected_bytes]
                        if not raw_plane:
                            continue
                        arr = array("f")
                        arr.frombytes(raw_plane)
                        if sys.byteorder == "big":
                            arr.byteswap()
                        samples.extend(arr)
                        if len(samples) > max_samples:
                            raise AudioDecodeError(
                                "audio_too_long",
                                "单段录音最长 120 秒，请分段录制或改用文字作答。",
                            )

                for frame in container.decode(audio_stream):
                    if not isinstance(frame, av.AudioFrame):
                        continue
                    _append_resampled(resampler.resample(frame))
                _append_resampled(resampler.resample(None))
        except AudioDecodeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise AudioDecodeError(
                "corrupt_audio",
                "音频文件损坏或无法解码",
                detail=f"corrupt_audio:{type(exc).__name__}",
            ) from None

    if not samples:
        raise AudioDecodeError("corrupt_audio", "音频解码结果为空。")

    if not all(math.isfinite(sample) for sample in samples):
        raise AudioDecodeError("corrupt_audio", "音频包含无效采样数据。")

    duration_ms = max(1, int(round((len(samples) / 16000.0) * 1000.0)))
    if duration_ms < min_duration_ms:
        raise AudioDecodeError("audio_too_short", "录音时长过短，请重试或改用文字作答。")
    if duration_ms > max_duration_ms:
        raise AudioDecodeError("audio_too_long", "单段录音最长 120 秒，请分段录制或改用文字作答。")

    peak = max(abs(sample) for sample in samples)
    rms = math.sqrt(sum(sample * sample for sample in samples) / len(samples))
    if not math.isfinite(peak) or not math.isfinite(rms):
        raise AudioDecodeError("corrupt_audio", "音频包含无效采样数据。")
    if reject_silence and (peak < 1e-4 or rms < 1e-4):
        raise AudioDecodeError("silent_audio", "未检测到有效语音，请重试或改用文字作答。")

    return DecodedPcmAudio(
        samples=samples,
        sample_rate=16000,
        duration_ms=duration_ms,
        fmt=fmt,
        rms=rms,
        peak=peak,
    )


def _extract_mono_pcm_features(samples: list[float], framerate: int) -> AudioFeatures:
    frame_samples = max(1, int(round(framerate * FRAME_WINDOW_SEC)))
    frame_rms: list[float] = []
    frame_durs: list[float] = []
    for start in range(0, len(samples), frame_samples):
        end = min(len(samples), start + frame_samples)
        chunk = samples[start:end]
        rms = math.sqrt(sum(sample * sample for sample in chunk) / len(chunk))
        frame_rms.append(rms)
        frame_durs.append((end - start) / framerate)

    if not frame_rms:
        return AudioFeatures(
            pause_count=0,
            total_pause_sec=0.0,
            mean_pause_sec=0.0,
            effective_speech_sec=0.0,
            notice="录音中未检测到有效语音能量。",
        )

    sorted_rms = sorted(frame_rms)
    p95_index = min(len(sorted_rms) - 1, int(0.95 * (len(sorted_rms) - 1)))
    p95_rms = sorted_rms[p95_index]
    threshold = max(0.003, min(0.015, 0.15 * p95_rms))

    is_active = [rms >= threshold for rms in frame_rms]
    active_indices = [idx for idx, active in enumerate(is_active) if active]
    if not active_indices:
        return AudioFeatures(
            pause_count=0,
            total_pause_sec=0.0,
            mean_pause_sec=0.0,
            effective_speech_sec=0.0,
            notice="录音中未检测到有效语音能量。",
        )

    first = active_indices[0]
    last = active_indices[-1]
    span_sec = sum(frame_durs[first : last + 1])

    pauses: list[float] = []
    silent_run_sec = 0.0
    for idx in range(first + 1, last):
        if not is_active[idx]:
            silent_run_sec += frame_durs[idx]
        elif silent_run_sec > 0.0:
            if silent_run_sec >= PAUSE_MIN_SEC:
                pauses.append(silent_run_sec)
            silent_run_sec = 0.0
    if silent_run_sec >= PAUSE_MIN_SEC:
        pauses.append(silent_run_sec)

    pause_count = len(pauses)
    total_pause_sec = sum(pauses)
    mean_pause_sec = (total_pause_sec / pause_count) if pause_count > 0 else 0.0
    effective_speech_sec = max(0.0, span_sec - total_pause_sec)
    return AudioFeatures(
        pause_count=pause_count,
        total_pause_sec=round(total_pause_sec, 3),
        mean_pause_sec=round(mean_pause_sec, 3),
        effective_speech_sec=round(effective_speech_sec, 3),
        notice=None,
    )


def extract_audio_features(
    data: bytes,
    fmt: str,
    known_duration_ms: int | None = None,
) -> AudioFeatures:
    """从已知格式的音频字节提取声学时序特征（供 Worker 回退使用）。"""
    if fmt == "wav" and data:
        try:
            with wave.open(io.BytesIO(data), "rb") as wf:
                nchannels = wf.getnchannels()
                sampwidth = wf.getsampwidth()
                framerate = wf.getframerate()
                nframes = wf.getnframes()
                comptype = wf.getcomptype()
                raw_frames = wf.readframes(nframes)
            actual_frames = min(nframes, len(raw_frames) // max(1, nchannels * sampwidth))
            if (
                comptype == "NONE"
                and nchannels >= 1
                and sampwidth in {1, 2, 3, 4}
                and framerate > 0
                and actual_frames > 0
            ):
                return _extract_wav_pcm_features(
                    raw_frames=raw_frames,
                    nchannels=nchannels,
                    sampwidth=sampwidth,
                    framerate=framerate,
                    actual_frames=actual_frames,
                )
        except (wave.Error, EOFError, ValueError):
            pass
    if data:
        try:
            decoded = decode_audio_to_pcm16k(
                data,
                reject_silence=False,
                min_duration_ms=1,
            )
            return _extract_mono_pcm_features(decoded.samples, decoded.sample_rate)
        except (AudioDecodeError, ImportError):
            pass
    return audio_features_from_duration(known_duration_ms, fmt)


def count_spoken_chars(text: str) -> int:
    """统计口语有效字符数（排除空白、标点及控制符）。"""
    normalized = normalize_text(text)
    return sum(
        1
        for ch in normalized
        if not ch.isspace() and unicodedata.category(ch)[0] not in {"P", "Z", "C"}
    )


def merge_acoustic_notices(*notices: str) -> str:
    """多轮音频提示去重，来源提示始终放在最前，避免被长度上限截掉。"""
    prefix = MOCK_ASR_NOTICE if any(n.startswith(MOCK_ASR_NOTICE) for n in notices) else ""
    details = dict.fromkeys(n.removeprefix(MOCK_ASR_NOTICE).strip() for n in notices)
    return (prefix + "；".join(filter(None, details)))[:300]


def compute_acoustic_metrics(
    audio_features: AudioFeatures | dict[str, Any],
    text: str,
) -> dict[str, Any]:
    """根据时序特征与转写/确认文本组装严格符合 AcousticMetrics Schema 的字典。"""
    if isinstance(audio_features, AudioFeatures):
        pause_count = audio_features.pause_count
        total_pause_sec = audio_features.total_pause_sec
        mean_pause_sec = audio_features.mean_pause_sec
        effective_speech_sec = audio_features.effective_speech_sec
        notice = audio_features.notice
    else:
        pause_count = int(audio_features.get("pauseCount", audio_features.get("pause_count", 0)) or 0)
        total_pause_sec = float(
            audio_features.get("totalPauseSec", audio_features.get("total_pause_sec", 0.0)) or 0.0
        )
        mean_pause_sec = float(
            audio_features.get("meanPauseSec", audio_features.get("mean_pause_sec", 0.0)) or 0.0
        )
        effective_speech_sec = float(
            audio_features.get(
                "effectiveSpeechSec", audio_features.get("effective_speech_sec", 0.0)
            )
            or 0.0
        )
        raw_notice = audio_features.get("notice")
        notice = str(raw_notice).strip() if isinstance(raw_notice, str) and raw_notice.strip() else None

    normalized = normalize_text(text)
    char_count = count_spoken_chars(normalized)
    filler_count = len(_FILLER_RE.findall(normalized)) if char_count > 0 else 0
    filler_rate = (
        round(min(1.0, max(0.0, filler_count / max(1, char_count))), 4)
        if char_count > 0
        else 0.0
    )
    speech_rate = (
        round(char_count / (effective_speech_sec / 60.0), 1)
        if (char_count > 0 and effective_speech_sec > 0.0)
        else 0.0
    )

    payload: dict[str, Any] = {
        "speechRateCharsPerMin": speech_rate,
        "pauseCount": max(0, int(pause_count)),
        "totalPauseSec": round(max(0.0, total_pause_sec), 3),
        "meanPauseSec": round(max(0.0, mean_pause_sec), 3),
        "fillerWordCount": max(0, int(filler_count)),
        "fillerRate": filler_rate,
        "effectiveSpeechSec": round(max(0.0, effective_speech_sec), 3),
    }
    if notice:
        payload["notice"] = notice[:300]
    return payload


__all__ = [
    "MAX_AUDIO_BODY_BYTES",
    "MAX_AUDIO_BYTES",
    "MAX_AUDIO_DURATION_MS",
    "MOCK_ASR_NOTICE",
    "PAUSE_MIN_SEC",
    "AudioDecodeError",
    "AudioFeatures",
    "DecodedPcmAudio",
    "InspectedAudio",
    "audio_features_from_duration",
    "compute_acoustic_metrics",
    "count_spoken_chars",
    "decode_audio_to_pcm16k",
    "delete_audio",
    "extract_audio_features",
    "load_audio",
    "merge_acoustic_notices",
    "resolve_audio_staging_dir",
    "save_audio",
    "validate_and_inspect_audio",
]
