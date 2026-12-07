"""Deterministic stdlib audio fixtures for voice/ASR E2E boundary testing."""

from __future__ import annotations

import base64
import io
import math
import os
import struct
import subprocess
import tempfile
import wave
from typing import Any, Literal

DEFAULT_SAMPLE_RATE = 16000
MAX_AUDIO_BYTES = 8 * 1024 * 1024
MAX_DURATION_SEC = 120.0
_SPOKEN_ZH_CACHE: dict[str, bytes] = {}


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


def make_empty_audio() -> bytes:
    """Return an empty 0-byte audio payload."""
    return b""


def make_silence_wav(
    *,
    duration_sec: float = 1.5,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
) -> bytes:
    """Generate a valid 16-bit mono PCM WAV containing only silence (0-amplitude frames)."""
    if duration_sec <= 0:
        raise ValueError("duration_sec must be positive")
    nframes = max(1, int(round(duration_sec * sample_rate)))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * nframes)
    return buf.getvalue()


def make_corrupt_wav(
    kind: Literal["truncated_header", "zero_frames", "bad_fmt"] = "truncated_header",
) -> bytes:
    """Generate deterministic malformed WAV payloads for upload/decoder rejection testing."""
    if kind == "truncated_header":
        return b"RIFF\x24\x00\x00\x00WAVEfmt "
    if kind == "zero_frames":
        return _write_pcm_wav([], channels=1, sampwidth=2, sample_rate=DEFAULT_SAMPLE_RATE)
    if kind == "bad_fmt":
        return struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            36,
            b"WAVE",
            b"fmt ",
            16,
            0x9999,
            1,
            DEFAULT_SAMPLE_RATE,
            DEFAULT_SAMPLE_RATE * 2,
            2,
            16,
            b"data",
            0,
        )
    raise ValueError(f"Unsupported corrupt WAV kind: {kind!r}")


def make_corrupt_mp3(
    kind: Literal["id3_garbage", "mpeg_sync_garbage", "wav_as_mp3"] = "id3_garbage",
) -> bytes:
    """Generate corrupt/spoofed MP3 payloads to test container sniff and worker decode failure."""
    if kind == "id3_garbage":
        return b"ID3\x03\x00\x00\x00\x00\x01\x00" + (b"\xaa\x55\x00\xff" * 64)
    if kind == "mpeg_sync_garbage":
        return b"\xff\xfb\x90\x00" + (b"\x00\x11\x22\x33" * 64)
    if kind == "wav_as_mp3":
        return make_speech_wav(speech_sec=1.0, pause_count=0, pause_sec=0.0)
    raise ValueError(f"Unsupported corrupt MP3 kind: {kind!r}")


def verify_wav_bytes(
    data: bytes,
    *,
    min_duration_sec: float = 0.05,
    require_non_silent: bool = True,
) -> dict[str, Any]:
    """Validate RIFF/WAVE PCM structure, duration, and non-silent RMS energy."""
    if len(data) < 44 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise ValueError("Payload is not a valid RIFF/WAVE header")
    with wave.open(io.BytesIO(data), "rb") as wf:
        comptype = wf.getcomptype()
        if comptype != "NONE":
            raise ValueError(f"Expected uncompressed PCM WAV (NONE), got {comptype!r}")
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
        raw_frames = wf.readframes(nframes)
    if channels < 1 or sampwidth not in (1, 2, 4) or framerate < 8000 or nframes <= 0:
        raise ValueError(
            f"Invalid WAV geometry: channels={channels}, sampwidth={sampwidth}, rate={framerate}, frames={nframes}"
        )
    duration_sec = nframes / float(framerate)
    if duration_sec < min_duration_sec:
        raise ValueError(f"WAV duration {duration_sec:.3f}s < min_duration_sec {min_duration_sec:.3f}s")

    total_samples = nframes * channels
    if sampwidth == 2:
        samples = struct.unpack(f"<{total_samples}h", raw_frames[: total_samples * 2])
    elif sampwidth == 1:
        samples = [b - 128 for b in raw_frames[:total_samples]]
    else:
        samples = struct.unpack(f"<{total_samples}i", raw_frames[: total_samples * 4])

    peak = max((abs(s) for s in samples), default=0)
    rms = math.sqrt(sum(s * s for s in samples) / len(samples)) if samples else 0.0
    if require_non_silent and (rms <= 0.0 or peak <= 0):
        raise ValueError(f"WAV audio is silent (rms={rms}, peak={peak})")

    return {
        "channels": channels,
        "sampwidth": sampwidth,
        "framerate": framerate,
        "nframes": nframes,
        "duration_sec": duration_sec,
        "size_bytes": len(data),
        "rms": rms,
        "peak": peak,
    }


def _normalize_to_16k_mono_pcm(wav_bytes: bytes) -> bytes:
    """Convert a valid PCM WAV into 16kHz 16-bit mono PCM WAV if needed."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        if wf.getcomptype() != "NONE":
            raise ValueError(f"Unsupported compressed WAV: {wf.getcomptype()!r}")
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        framerate = wf.getframerate()
        nframes = wf.getnframes()
        raw_frames = wf.readframes(nframes)
    if channels == 1 and sampwidth == 2 and framerate == DEFAULT_SAMPLE_RATE:
        return wav_bytes
    if channels < 1 or sampwidth not in (1, 2, 4) or framerate <= 0 or nframes <= 0:
        raise ValueError(f"Invalid WAV geometry: channels={channels}, sampwidth={sampwidth}, rate={framerate}, frames={nframes}")
    total_samples = nframes * channels
    if sampwidth == 2:
        unpacked = struct.unpack(f"<{total_samples}h", raw_frames[: total_samples * 2])
    elif sampwidth == 1:
        unpacked = tuple((b - 128) * 256 for b in raw_frames[:total_samples])
    else:
        unpacked = tuple(v >> 16 for v in struct.unpack(f"<{total_samples}i", raw_frames[: total_samples * 4]))
    if channels > 1:
        mono = [
            int(round(sum(unpacked[i * channels : (i + 1) * channels]) / channels))
            for i in range(nframes)
        ]
    else:
        mono = list(unpacked)
    if framerate != DEFAULT_SAMPLE_RATE and len(mono) > 1:
        out_len = max(1, int(round(len(mono) * DEFAULT_SAMPLE_RATE / framerate)))
        if out_len == 1:
            resampled = [mono[0]]
        else:
            scale = (len(mono) - 1) / (out_len - 1)
            max_idx = len(mono) - 1
            resampled = []
            for idx in range(out_len):
                pos = idx * scale
                lo = int(pos)
                hi = min(max_idx, lo + 1)
                frac = pos - lo
                val = int(round(mono[lo] * (1.0 - frac) + mono[hi] * frac))
                resampled.append(max(-32768, min(32767, val)))
    else:
        resampled = [max(-32768, min(32767, s)) for s in mono]
    return _write_pcm_wav(resampled, channels=1, sampwidth=2, sample_rate=DEFAULT_SAMPLE_RATE)


def make_spoken_zh_wav(
    text: str = "王经理您好，核心流程本周五前先交付试用。",
) -> bytes:
    """Synthesize a real 16kHz mono 16-bit PCM Chinese speech WAV offline and cache in memory."""
    cached = _SPOKEN_ZH_CACHE.get(text)
    if cached is not None:
        return cached

    # Prefer WindowsLocalTtsProvider if available in M1+
    try:
        import career_sim.providers as providers_pkg  # type: ignore[import-not-found]
        from career_sim.providers.tts import TtsRequest  # type: ignore[import-not-found]

        win_cls = getattr(providers_pkg, "WindowsLocalTtsProvider", None)
        if win_cls is None:
            from career_sim.providers.tts import WindowsLocalTtsProvider as win_cls  # type: ignore[import-not-found]
        if win_cls is not None:
            provider = win_cls()
            synth_fn = getattr(provider, "synthesize", None)
            if callable(synth_fn):
                res = synth_fn(TtsRequest(request_key="e2e-spoken-zh", text=text))
                wav_bytes = getattr(res, "wav_bytes", None)
                if wav_bytes is None:
                    wav_bytes = getattr(res, "audio_bytes", res)
                if isinstance(wav_bytes, (bytes, bytearray)) and len(wav_bytes) >= 44:
                    raw = _normalize_to_16k_mono_pcm(bytes(wav_bytes))
                    verify_wav_bytes(raw, min_duration_sec=0.1, require_non_silent=True)
                    _SPOKEN_ZH_CACHE[text] = raw
                    return raw
    except Exception:
        pass

    if os.name != "nt":
        raise RuntimeError("Offline SAPI5 speech synthesis requires Windows or WindowsLocalTtsProvider")

    fd, wav_path = tempfile.mkstemp(prefix="cs_e2e_tts_", suffix=".wav")
    os.close(fd)
    try:
        escaped_path = wav_path.replace("'", "''")
        escaped_text = text.replace("'", "''")
        ps_script = "\n".join(
            [
                "Add-Type -AssemblyName System.Speech",
                "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer",
                "$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo("
                "16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, "
                "[System.Speech.AudioFormat.AudioChannel]::Mono)",
                f"$s.SetOutputToWaveFile('{escaped_path}', $fmt)",
                f"$s.Speak('{escaped_text}')",
                "$s.Dispose()",
            ]
        )
        encoded = base64.b64encode(ps_script.encode("utf-16le")).decode("ascii")
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"PowerShell System.Speech failed ({proc.returncode}): {proc.stderr}")
        with open(wav_path, "rb") as fh:
            data = fh.read()
        verify_wav_bytes(data, min_duration_sec=0.1, require_non_silent=True)
        _SPOKEN_ZH_CACHE[text] = data
        return data
    finally:
        try:
            os.remove(wav_path)
        except OSError:
            pass


__all__ = [
    "DEFAULT_SAMPLE_RATE",
    "MAX_AUDIO_BYTES",
    "MAX_DURATION_SEC",
    "make_corrupt_mp3",
    "make_corrupt_wav",
    "make_empty_audio",
    "make_long_wav",
    "make_oversized_wav",
    "make_silence_wav",
    "make_speech_wav",
    "make_spoken_zh_wav",
    "make_spoofed_audio",
    "verify_wav_bytes",
    "wav_metadata",
]
