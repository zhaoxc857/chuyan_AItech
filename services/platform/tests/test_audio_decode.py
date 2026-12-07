"""多格式音频解码与异常音频边界检查单元测试。"""

from __future__ import annotations

import io
import math
import struct
import wave
from array import array

import av
import pytest

from career_sim.audio import (
    AudioDecodeError,
    decode_audio_to_pcm16k,
    extract_audio_features,
    validate_and_inspect_audio,
)
from career_sim.enums import ErrorCode as E
from career_sim.errors import ApiError


def _make_pcm_wav(
    *,
    duration_sec: float = 0.6,
    sample_rate: int = 16000,
    channels: int = 1,
    sampwidth: int = 2,
    amp: float = 0.35,
    freq_hz: float = 440.0,
) -> bytes:
    nframes = max(1, int(round(duration_sec * sample_rate)))
    raw = bytearray()
    for i in range(nframes):
        val = amp * math.sin(2.0 * math.pi * freq_hz * i / sample_rate)
        for ch in range(channels):
            sample = val if ch == 0 else val * 0.5
            if sampwidth == 1:
                raw.append(max(0, min(255, int(round(sample * 127.0 + 128.0)))))
            elif sampwidth == 2:
                raw.extend(struct.pack("<h", max(-32768, min(32767, int(round(sample * 32767.0))))))
            elif sampwidth == 3:
                ival = max(-8388608, min(8388607, int(round(sample * 8388607.0))))
                raw.extend(ival.to_bytes(3, "little", signed=True))
            elif sampwidth == 4:
                raw.extend(
                    struct.pack("<i", max(-2147483648, min(2147483647, int(round(sample * 2147483647.0)))))
                )
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(raw))
    return buf.getvalue()


def _encode_compressed_audio(container_fmt: str, codec_name: str, *, duration_sec: float = 0.8) -> bytes:
    src_rate = 48000 if codec_name == "libopus" else 44100
    total_samples = int(src_rate * duration_sec)
    buf = io.BytesIO()
    with av.open(buf, mode="w", format=container_fmt) as container:
        stream = container.add_stream(codec_name, rate=src_rate)
        stream.layout = "mono"
        chunk_size = 960
        for start in range(0, total_samples, chunk_size):
            count = min(chunk_size, total_samples - start)
            samples = array(
                "f",
                [
                    0.35 * math.sin(2.0 * math.pi * 440.0 * (start + idx) / src_rate)
                    for idx in range(count)
                ],
            )
            frame = av.AudioFrame(format="flt", layout="mono", samples=count)
            frame.sample_rate = src_rate
            frame.planes[0].update(samples.tobytes())
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode(None):
            container.mux(pkt)
    return buf.getvalue()


@pytest.mark.parametrize("sampwidth", [1, 2, 3, 4])
@pytest.mark.parametrize("channels", [1, 2])
@pytest.mark.parametrize("sample_rate", [8000, 22050, 44100])
def test_decode_wav_all_pcm_widths_channels_and_rates(
    sampwidth: int, channels: int, sample_rate: int
) -> None:
    wav_bytes = _make_pcm_wav(
        duration_sec=0.5,
        sample_rate=sample_rate,
        channels=channels,
        sampwidth=sampwidth,
        amp=0.35,
    )
    decoded = decode_audio_to_pcm16k(wav_bytes, declared_mime="audio/wav")
    assert decoded.sample_rate == 16000
    assert decoded.fmt == "wav"
    assert 450 <= decoded.duration_ms <= 550
    assert abs(len(decoded.samples) - 8000) <= 50
    assert decoded.rms > 0.05
    assert 0.05 <= decoded.peak <= 1.0


def test_decode_compressed_containers_via_pyav() -> None:
    codecs = av.codecs_available
    candidates: list[tuple[str, str, str]] = []
    if "libopus" in codecs:
        candidates.append(("ogg", "libopus", "audio/ogg"))
        candidates.append(("webm", "libopus", "audio/webm"))
    elif "vorbis" in codecs:
        candidates.append(("ogg", "vorbis", "audio/ogg"))
    if "aac" in codecs:
        candidates.append(("mp4", "aac", "audio/mp4"))
    if "libmp3lame" in codecs:
        candidates.append(("mp3", "libmp3lame", "audio/mpeg"))

    assert candidates, "PyAV 未找到可用的压缩音频编码器用于合成测试音频"

    for container_fmt, codec_name, mime in candidates:
        encoded = _encode_compressed_audio(container_fmt, codec_name, duration_sec=0.8)
        decoded = decode_audio_to_pcm16k(encoded, declared_mime=mime)
        assert decoded.sample_rate == 16000
        assert 650 <= decoded.duration_ms <= 950
        assert decoded.rms > 0.05

        features = extract_audio_features(encoded, decoded.fmt, known_duration_ms=decoded.duration_ms)
        assert features.effective_speech_sec > 0.5
        assert features.notice is None


def test_validate_and_inspect_audio_keeps_magic_stub_compatibility() -> None:
    magic_webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 32
    inspected = validate_and_inspect_audio(
        magic_webm, declared_mime="audio/webm;codecs=opus", duration_ms=5000
    )
    assert inspected.fmt == "webm"
    assert inspected.duration_ms == 5000
    assert inspected.audio_features.effective_speech_sec == 5.0


def test_decode_rejects_empty_oversize_unsupported_and_mime_mismatch() -> None:
    with pytest.raises(AudioDecodeError) as e_empty:
        decode_audio_to_pcm16k(b"")
    assert e_empty.value.code == "empty_audio"

    wav_bytes = _make_pcm_wav(duration_sec=0.3)
    with pytest.raises(AudioDecodeError) as e_big:
        decode_audio_to_pcm16k(wav_bytes, max_bytes=128)
    assert e_big.value.code == "audio_too_large"

    with pytest.raises(AudioDecodeError) as e_fmt:
        decode_audio_to_pcm16k(b"NOT_AN_AUDIO_FILE" * 10)
    assert e_fmt.value.code == "unsupported_format"

    with pytest.raises(AudioDecodeError) as e_mime:
        decode_audio_to_pcm16k(wav_bytes, declared_mime="audio/ogg")
    assert e_mime.value.code == "mime_mismatch"


def test_decode_rejects_silence_too_short_too_long_and_corrupt() -> None:
    silent_wav = _make_pcm_wav(duration_sec=0.5, amp=0.0)
    with pytest.raises(AudioDecodeError) as e_silent:
        decode_audio_to_pcm16k(silent_wav, reject_silence=True)
    assert e_silent.value.code == "silent_audio"

    allowed_silent = decode_audio_to_pcm16k(silent_wav, reject_silence=False)
    assert allowed_silent.rms == 0.0

    short_wav = _make_pcm_wav(duration_sec=0.01, amp=0.3)
    with pytest.raises(AudioDecodeError) as e_short:
        decode_audio_to_pcm16k(short_wav, min_duration_ms=50)
    assert e_short.value.code == "audio_too_short"

    long_wav = _make_pcm_wav(duration_sec=0.8, amp=0.3)
    with pytest.raises(AudioDecodeError) as e_long:
        decode_audio_to_pcm16k(long_wav, max_duration_ms=500)
    assert e_long.value.code == "audio_too_long"

    with pytest.raises(AudioDecodeError) as e_corrupt_wav:
        decode_audio_to_pcm16k(b"RIFF\x24\x00\x00\x00WAVEfmt \x10\x00\x00\x00")
    assert e_corrupt_wav.value.code == "corrupt_audio"

    with pytest.raises(AudioDecodeError) as e_corrupt_ogg:
        decode_audio_to_pcm16k(b"OggS" + b"\x00" * 64, declared_mime="audio/ogg")
    assert e_corrupt_ogg.value.code == "corrupt_audio"


def _make_ieee_float32_wav(*, duration_sec: float = 0.5, sample_rate: int = 16000) -> bytes:
    nframes = int(duration_sec * sample_rate)
    samples = b"".join(
        struct.pack("<f", 0.35 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
        for i in range(nframes)
    )
    data_size = len(samples)
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 3, 1, sample_rate, sample_rate * 4, 4, 32)
    data_chunk = struct.pack("<4sI", b"data", data_size) + samples
    riff_size = 4 + len(fmt_chunk) + len(data_chunk)
    return struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE") + fmt_chunk + data_chunk


def test_decode_ieee_float32_wav_falls_back_to_pyav() -> None:
    float_wav = _make_ieee_float32_wav(duration_sec=0.5, sample_rate=16000)
    with pytest.raises(wave.Error), wave.open(io.BytesIO(float_wav), "rb"):
        pass

    decoded = decode_audio_to_pcm16k(float_wav, declared_mime="audio/wav")
    assert decoded.sample_rate == 16000
    assert decoded.fmt == "wav"
    assert 450 <= decoded.duration_ms <= 550
    assert decoded.rms > 0.05

    features = extract_audio_features(float_wav, "wav", known_duration_ms=decoded.duration_ms)
    assert features.effective_speech_sec > 0.3
    assert features.notice is None


def test_decode_rejects_nan_and_inf_float32_wav_and_handles_polyglot_wav() -> None:
    sr = 16000
    bad_samples = [float("nan"), float("inf"), float("-inf"), 0.25] * 400
    raw = b"".join(struct.pack("<f", s) for s in bad_samples)
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 3, 1, sr, sr * 4, 4, 32)
    data_chunk = struct.pack("<4sI", b"data", len(raw)) + raw
    riff_size = 4 + len(fmt_chunk) + len(data_chunk)
    nan_wav = struct.pack("<4sI4s", b"RIFF", riff_size, b"WAVE") + fmt_chunk + data_chunk
    with pytest.raises(AudioDecodeError) as exc_info:
        decode_audio_to_pcm16k(nan_wav, declared_mime="audio/wav")
    assert exc_info.value.code == "corrupt_audio"

    polyglot = _make_pcm_wav(duration_sec=0.2) + b"PK\x03\x04" + b"\x00" * 64
    decoded = decode_audio_to_pcm16k(polyglot, declared_mime="audio/wav")
    assert decoded.fmt == "wav"
    assert 150 <= decoded.duration_ms <= 250


def test_validate_and_inspect_audio_webm_omitted_vs_zero_duration() -> None:
    magic_webm = b"\x1a\x45\xdf\xa3" + b"\x00" * 64
    inspected = validate_and_inspect_audio(
        magic_webm,
        declared_mime="audio/webm;codecs=opus",
        duration_ms=None,
    )
    assert inspected.fmt == "webm"
    assert inspected.known_duration_ms is None
    assert inspected.duration_ms >= 1

    with pytest.raises(ApiError) as exc_info:
        validate_and_inspect_audio(
            magic_webm,
            declared_mime="audio/webm;codecs=opus",
            duration_ms=0,
        )
    assert exc_info.value.code == E.VALIDATION_FAILED


def test_validate_and_decode_accepts_m4a_x_m4a_and_audio_mp3_aliases() -> None:
    m4a_magic = b"\x00\x00\x00\x18ftypM4A \x00\x00\x00\x00M4A isom" + b"\x00" * 32
    for alias in ("audio/x-m4a", "audio/m4a"):
        inspected_m4a = validate_and_inspect_audio(
            m4a_magic, declared_mime=alias, duration_ms=2000
        )
        assert inspected_m4a.mime == "audio/mp4"
        assert inspected_m4a.fmt == "mp4"
        assert inspected_m4a.ext == "m4a"

    mp3_magic = b"ID3\x03\x00\x00\x00\x00\x00\x00" + b"\x00" * 32
    inspected_mp3 = validate_and_inspect_audio(
        mp3_magic, declared_mime="audio/mp3", duration_ms=2000
    )
    assert inspected_mp3.mime == "audio/mpeg"
    assert inspected_mp3.fmt == "mpeg"
    assert inspected_mp3.ext == "mp3"

    codecs = av.codecs_available
    if "aac" in codecs:
        encoded_m4a = _encode_compressed_audio("mp4", "aac", duration_sec=0.6)
        for alias in ("audio/x-m4a", "audio/m4a"):
            decoded_m4a = decode_audio_to_pcm16k(encoded_m4a, declared_mime=alias)
            assert decoded_m4a.fmt == "mp4"
            assert decoded_m4a.sample_rate == 16000
    if "libmp3lame" in codecs:
        encoded_mp3 = _encode_compressed_audio("mp3", "libmp3lame", duration_sec=0.6)
        decoded_mp3 = decode_audio_to_pcm16k(encoded_mp3, declared_mime="audio/mp3")
        assert decoded_mp3.fmt == "mpeg"
        assert decoded_mp3.sample_rate == 16000

    wav_bytes = _make_pcm_wav(duration_sec=0.3)
    for bad_alias in ("audio/x-m4a", "audio/m4a", "audio/mp3"):
        with pytest.raises(ApiError) as api_err:
            validate_and_inspect_audio(wav_bytes, declared_mime=bad_alias, duration_ms=300)
        assert api_err.value.code == E.AUDIO_FORMAT_UNSUPPORTED
        with pytest.raises(AudioDecodeError) as dec_err:
            decode_audio_to_pcm16k(wav_bytes, declared_mime=bad_alias)
        assert dec_err.value.code == "mime_mismatch"
