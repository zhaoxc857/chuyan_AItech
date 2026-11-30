"""Deterministic stdlib audio fixtures for voice/ASR E2E boundary testing."""

from __future__ import annotations

import io
import math
import struct
import wave
from typing import Literal

DEFAULT_SAMPLE_RATE = 16000
MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_DURATION_SEC = 120.0


def _write_pcm_wav(samples: list[int], *, channels: int = 1, sampwidth: int = 2, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        packed = struct.pack(f"<{len(samples)}h", *samples)
        wf.writeframes(packed)
    return buf.getvalue()


def make_speech_wav(
    *,
    speech_sec: float = 3.0,
    pause_count: int = 2,
    pause_sec: float = 0.6,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    freq_hz: float = 440.0,
    amplitude: int = 12000,
) -> bytes:
    """Generate a 16-bit mono PCM WAV with alternating 440Hz bursts and 0-amplitude pauses."""
    if speech_sec <= 0 or pause_count < 0 or pause_sec < 0:
        raise ValueError("Invalid speech/pause parameters")
    bursts = pause_count + 1
    frames_per_burst = max(1, int(round((speech_sec / bursts) * sample_rate)))
    frames_per_pause = int(round(pause_sec * sample_rate))
    samples: list[int] = []
    phase_step = 2.0 * math.pi * freq_hz / sample_rate
    for b in range(bursts):
        for i in range(frames_per_burst):
            samples.append(int(amplitude * math.sin(phase_step * i)))
        if b < pause_count and frames_per_pause > 0:
            samples.extend([0] * frames_per_pause)
    return _write_pcm_wav(samples, channels=1, sampwidth=2, sample_rate=sample_rate)


def make_oversized_wav(*, min_bytes: int = MAX_AUDIO_BYTES + 1) -> bytes:
    """Generate a WAV > 8 MiB while keeping duration <= 120s (48kHz stereo 16-bit)."""
    sample_rate = 48000
    channels = 2
    sampwidth = 2
    bytes_per_sec = sample_rate * channels * sampwidth
    target_sec = max(45.0, (min_bytes - 44 + bytes_per_sec - 1) / bytes_per_sec)
    if target_sec > MAX_DURATION_SEC:
        raise ValueError("Target size exceeds 120s even at 48kHz stereo")
    total_frames = int(math.ceil(target_sec * sample_rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        # Write repeating 1-second silent/low-tone block efficiently
        one_sec = b"\x00\x00" * (sample_rate * channels)
        remaining = total_frames
        while remaining >= sample_rate:
            wf.writeframes(one_sec)
            remaining -= sample_rate
        if remaining > 0:
            wf.writeframes(b"\x00\x00" * (remaining * channels))
    data = buf.getvalue()
    assert len(data) >= min_bytes
    return data


def make_long_wav(*, duration_sec: float = 121.0, sample_rate: int = DEFAULT_SAMPLE_RATE) -> bytes:
    """Generate a 16kHz mono WAV > 120s while staying < 8 MiB (~3.69 MiB for 121s)."""
    total_frames = int(math.ceil(duration_sec * sample_rate))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        one_sec = b"\x00\x00" * sample_rate
        remaining = total_frames
        while remaining >= sample_rate:
            wf.writeframes(one_sec)
            remaining -= sample_rate
        if remaining > 0:
            wf.writeframes(b"\x00\x00" * remaining)
    return buf.getvalue()


def make_spoofed_audio(kind: Literal["mz_exe", "pdf", "text"] = "mz_exe") -> bytes:
    """Generate non-audio spoofed payloads for MIME/magic rejection tests."""
    if kind == "mz_exe":
        return b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff\x00\x00" + b"\x00" * 1008
    if kind == "pdf":
        return b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
    if kind == "text":
        return b"This is plain text disguised as audio.\n"
    raise ValueError(f"Unsupported spoofed audio kind: {kind!r}")


def wav_metadata(data: bytes) -> dict[str, int | float]:
    """Parse WAV header/frames and return structural metadata."""
    with wave.open(io.BytesIO(data), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
    duration_sec = nframes / float(framerate) if framerate > 0 else 0.0
    return {
        "channels": channels,
        "sampwidth": sampwidth,
        "framerate": framerate,
        "nframes": nframes,
        "duration_sec": duration_sec,
        "size_bytes": len(data),
    }


__all__ = [
    "DEFAULT_SAMPLE_RATE",
    "MAX_AUDIO_BYTES",
    "MAX_DURATION_SEC",
    "make_long_wav",
    "make_oversized_wav",
    "make_speech_wav",
    "make_spoofed_audio",
    "wav_metadata",
]
