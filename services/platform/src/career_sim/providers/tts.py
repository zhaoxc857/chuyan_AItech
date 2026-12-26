"""本地语音合成（TTS）适配器：Windows SAPI5 COM 主路径 + PowerShell WinRT 回退 + Mock。

默认 0 MB 额外模型下载；输出标准 16-bit PCM ``audio/wav``，全链路离线运行（``egress=False``）。
"""

from __future__ import annotations

import base64
import contextlib
import gc
import hashlib
import io
import logging
import math
import os
import struct
import subprocess
import sys
import threading
import unicodedata
import wave
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from career_sim.providers.base import (
    ProviderInvalidOutput,
    ProviderTimeout,
    ProviderUnavailable,
    TtsRequest,
    TtsResult,
    Usage,
)
from career_sim.providers.faults import (
    EXCEPTION,
    INVALID_OUTPUT,
    TIMEOUT,
    UNAVAILABLE,
    FaultInjector,
    FaultSpec,
)
from career_sim.textutil import count_code_points, normalize_text

logger = logging.getLogger("career_sim.providers.tts")

_RPC_E_CHANGED_MODE = -2147417850
_SAFT_22KHZ_16BIT_MONO = 22
_SVS_FLAGS_ASYNC = 1
# Windows SDK sapi.h: SPF_IS_NOT_XML is bit 4. Bit 3 forces XML parsing.
_SVS_F_IS_NOT_XML = 1 << 4
_MAX_TTS_TIMEOUT_MS = 60_000
_MIN_TTS_TIMEOUT_MS = 200
_DEFAULT_SAMPLE_RATE = 22050
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_ZH_VOICE_HINTS = ("804", "404", "chinese", "huihui", "yaoyao", "kangkang", "zh-cn", "zh_cn")
_EN_VOICE_HINTS = ("409", "809", "english", "zira", "david", "mark", "en-us", "en_us")
_SAPI5_LOCK = threading.RLock()
_PYWIN32_BOOTSTRAPPED = False
_PERSISTENT_ENV_FAULT_TIMES = 1_000_000


class _NoMatchingSapiVoice(RuntimeError):
    """当前 SAPI5 缺少目标语种声音（触发 WinRT OneCore 回退）。"""


def _prepare_tts_text(text: str, max_chars: int) -> str:
    normalized = normalize_text(text)
    cleaned = "".join(
        ch for ch in normalized if (ord(ch) >= 32 or ch in "\r\n\t") and ord(ch) != 127
    ).strip()
    if not cleaned:
        raise ProviderInvalidOutput("朗读文本不能为空", detail="empty_text")
    if not any(unicodedata.category(ch)[0] in {"L", "N"} for ch in cleaned):
        raise ProviderInvalidOutput("当前文本无可朗读内容", detail="empty_text")
    if count_code_points(cleaned) > max(1, int(max_chars)):
        raise ProviderInvalidOutput("朗读文本超过长度上限", detail="text_too_long")
    return cleaned


def _wrap_pcm_wav(pcm_bytes: bytes, *, sample_rate: int, channels: int = 1, sampwidth: int = 2) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def _inspect_wav_duration_and_rate(wav_bytes: bytes) -> tuple[int, int]:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            rate = int(wf.getframerate())
            frames = int(wf.getnframes())
            channels = int(wf.getnchannels())
            sampwidth = int(wf.getsampwidth())
    except (wave.Error, EOFError, ValueError) as exc:
        raise ProviderUnavailable("本地语音合成返回了无效的 WAV 数据", detail=f"invalid_wav:{exc}") from None
    if rate <= 0 or frames <= 0 or channels < 1 or sampwidth not in {1, 2, 3, 4}:
        raise ProviderUnavailable("本地语音合成返回了空音频", detail="empty_tts_audio")
    duration_ms = max(1, int(round((frames / rate) * 1000.0)))
    return rate, duration_ms


def _bootstrap_pywin32() -> None:
    """确保解包在 ``.deps/`` 的 ``pywin32`` DLL 与子模块目录可被导入（进程内幂等）。"""
    global _PYWIN32_BOOTSTRAPPED
    with _SAPI5_LOCK:
        if _PYWIN32_BOOTSTRAPPED:
            return
        candidate_roots: list[Path] = []
        deps_dir = Path(__file__).resolve().parents[3] / ".deps"
        if deps_dir.is_dir():
            candidate_roots.append(deps_dir)
        for entry in sys.path:
            if entry:
                p = Path(entry)
                if (p / "pywin32_system32").is_dir() or (p / "win32").is_dir():
                    candidate_roots.append(p)

        seen_roots: set[Path] = set()
        for root in candidate_roots:
            resolved_root = root.resolve()
            if resolved_root in seen_roots:
                continue
            seen_roots.add(resolved_root)
            for sub in ("win32", "win32/lib", "Pythonwin"):
                sub_dir = resolved_root / sub
                if sub_dir.is_dir():
                    sub_str = str(sub_dir)
                    if sub_str not in sys.path:
                        sys.path.append(sub_str)
            dll_dir = resolved_root / "pywin32_system32"
            if sys.platform == "win32" and dll_dir.is_dir():
                os.add_dll_directory(str(dll_dir))
                path_env = os.environ.get("PATH", "")
                dll_str = str(dll_dir)
                if dll_str not in path_env:
                    os.environ["PATH"] = f"{dll_str};{path_env}" if path_env else dll_str
        _PYWIN32_BOOTSTRAPPED = True


def _language_family(language: str | None) -> str:
    lang = (language or "zh-CN").strip().lower()
    if lang.startswith("en"):
        return "en"
    return "zh"


def _match_sapi_voice(voice_obj: Any, *, language: str, requested_voice: str | None) -> str:
    tokens = voice_obj.GetVoices()
    count = int(tokens.Count)
    if count <= 0:
        raise _NoMatchingSapiVoice("no SAPI5 voices installed")

    candidates: list[tuple[Any, str, str]] = []
    for idx in range(count):
        token = tokens.Item(idx)
        desc = str(token.GetDescription() or "")
        try:
            lang_attr = str(token.GetAttribute("Language") or "")
        except Exception:  # noqa: BLE001
            lang_attr = ""
        candidates.append((token, desc, f"{desc} {lang_attr}".lower()))

    if requested_voice and requested_voice.strip():
        needle = requested_voice.strip().lower()
        for token, desc, meta in candidates:
            if needle in meta:
                voice_obj.Voice = token
                return desc

    family = _language_family(language)
    hints = _EN_VOICE_HINTS if family == "en" else _ZH_VOICE_HINTS
    for token, desc, meta in candidates:
        if any(hint in meta for hint in hints):
            voice_obj.Voice = token
            return desc

    if family == "zh":
        raise _NoMatchingSapiVoice("no zh-CN SAPI5 voice found")

    token, desc, _ = candidates[0]
    voice_obj.Voice = token
    return desc


def _build_winrt_powershell_script() -> str:
    return r"""
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$text = [Console]::In.ReadToEnd()
if ([string]::IsNullOrWhiteSpace($text)) {
    throw 'empty_text'
}
$null = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType=WindowsRuntime]
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [System.WindowsRuntimeSystemExtensions]

function Await-WinRT($op, [Type]$resultType) {
    $asTask = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation*'
    })[0].MakeGenericMethod($resultType)
    $task = $asTask.Invoke($null, @($op))
    $task.Wait()
    return $task.Result
}

$synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
$targetLang = ($env:CS_TTS_LANG + '').ToLowerInvariant()
$targetVoice = ($env:CS_TTS_VOICE + '').Trim().ToLowerInvariant()
$rateVal = 1.0
if ([double]::TryParse(($env:CS_TTS_RATE + ''), [ref]$rateVal)) {
    if ($rateVal -lt 0.5) { $rateVal = 0.5 }
    if ($rateVal -gt 2.0) { $rateVal = 2.0 }
    try { $synth.Options.SpeakingRate = $rateVal } catch {}
}
$voices = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices
$chosen = $null
if ($targetVoice) {
    $chosen = $voices | Where-Object { $_.DisplayName.ToLowerInvariant().Contains($targetVoice) } | Select-Object -First 1
}
if (-not $chosen -and $targetLang) {
    $chosen = $voices | Where-Object { $_.Language.ToLowerInvariant().StartsWith($targetLang) } | Select-Object -First 1
}
if ($chosen) {
    $synth.Voice = $chosen
}
$stream = Await-WinRT ($synth.SynthesizeTextToStreamAsync($text)) ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
$size = [uint32]$stream.Size
$reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
$loadMethod = ([System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation*'
})[0].MakeGenericMethod([uint32])
$loadTask = $loadMethod.Invoke($null, @($reader.LoadAsync($size)))
$loadTask.Wait()
$bytes = New-Object byte[] $size
$reader.ReadBytes($bytes)
$reader.Dispose()
$stream.Dispose()
$synth.Dispose()
$voiceName = if ($chosen) { $chosen.DisplayName } else { $synth.Voice.DisplayName }
[Console]::Out.WriteLine("VOICE:" + $voiceName)
[Console]::Out.Write([Convert]::ToBase64String($bytes))
""".strip()


def parse_env_tts_faults(raw: str | None) -> list[FaultSpec]:
    """解析 ``PLATFORM_MOCK_TTS_FAULT``（支持逗号分隔；无 ``:times`` 时持续生效）。"""
    text = (raw or "").strip()
    if not text:
        return []
    specs: list[FaultSpec] = []
    for part in text.split(","):
        token = part.strip()
        if not token:
            continue
        if ":" in token:
            kind_raw, _, times_raw = token.partition(":")
            kind = kind_raw.strip().lower()
            times_str = times_raw.strip()
            if not times_str:
                times = _PERSISTENT_ENV_FAULT_TIMES
            else:
                try:
                    times = int(times_str)
                except ValueError:
                    logger.warning("忽略无效的 TTS 故障次数配置: %s", token)
                    continue
                if times < 1:
                    logger.warning("忽略非正数的 TTS 故障次数配置: %s", token)
                    continue
        else:
            kind = token.lower()
            times = _PERSISTENT_ENV_FAULT_TIMES
        try:
            specs.append(FaultSpec(kind=kind, times=times))
        except ValueError:
            logger.warning("忽略未知的 TTS 故障配置: %s", token)
            continue
    return specs


class UnavailableTtsProvider:
    """不可用 TTS 占位适配器（显式配置 ``PLATFORM_PROVIDER_TTS=unavailable`` 时返回 503）。"""

    provider_id: str = "unavailable"
    egress: bool = False

    def is_available(self) -> bool:
        return False

    def synthesize(self, request: TtsRequest) -> TtsResult:
        _prepare_tts_text(request.text, request.max_chars)
        raise ProviderUnavailable(
            "本地语音合成暂不可用",
            detail="tts_unavailable",
        )


class MockTtsProvider:
    """确定性离线 mock TTS：按文本 SHA-256 生成可播放的 16-bit PCM WAV，支持故障注入。"""

    provider_id: str = "mock"
    egress: bool = False

    def __init__(
        self,
        *,
        faults: Iterable[FaultSpec | str] | None = None,
        sample_rate: int = 16000,
    ) -> None:
        self._faults = FaultInjector(faults)
        self.sample_rate = max(8000, int(sample_rate))
        self.calls: list[TtsRequest] = []

    def synthesize(self, request: TtsRequest) -> TtsResult:
        clean_text = _prepare_tts_text(request.text, request.max_chars)
        self.calls.append(request)

        fault = self._faults.next_fault()
        if fault is not None:
            if fault.kind == TIMEOUT:
                raise ProviderTimeout(
                    "mock tts 超时",
                    detail=fault.detail or f"timeoutMs={request.timeout_ms}",
                )
            if fault.kind == UNAVAILABLE:
                raise ProviderUnavailable(
                    "mock tts 暂不可用",
                    detail=fault.detail or "mock_tts_unavailable",
                )
            if fault.kind == INVALID_OUTPUT:
                raise ProviderInvalidOutput(
                    "mock tts 返回无效结果",
                    detail=fault.detail or "mock_tts_invalid_output",
                )
            if fault.kind == EXCEPTION:
                raise RuntimeError(f"mock tts injected exception: {fault.detail or fault.kind}")
            raise ProviderUnavailable(f"mock tts 未实现的故障类型: {fault.kind}")

        digest = hashlib.sha256(clean_text.encode("utf-8")).digest()
        duration_ms = min(600, max(200, 200 + (digest[0] % 401)))
        total_frames = max(1, int(self.sample_rate * duration_ms / 1000))
        freq_hz = 220.0 + float(digest[1] % 220)
        pcm = bytearray()
        amplitude = 6000
        for idx in range(total_frames):
            sample = int(amplitude * math.sin(2.0 * math.pi * freq_hz * idx / self.sample_rate))
            pcm.extend(struct.pack("<h", sample))

        wav_bytes = _wrap_pcm_wav(bytes(pcm), sample_rate=self.sample_rate, channels=1, sampwidth=2)
        return TtsResult(
            audio_bytes=wav_bytes,
            content_type="audio/wav",
            provider_id=self.provider_id,
            voice_name="mock-voice-zh",
            sample_rate=self.sample_rate,
            duration_ms=duration_ms,
            usage=Usage(output_tokens=count_code_points(clean_text), latency_ms=5),
        )


class WindowsLocalTtsProvider:
    """内置 Windows 本地语音合成器（SAPI5 COM 主路径 + PowerShell WinRT 回退）。"""

    provider_id: str = "local-windows"
    egress: bool = False

    def __init__(
        self,
        *,
        timeout_ms: int = 10000,
        synthesizer: Callable[[TtsRequest], TtsResult] | None = None,
        allow_powershell_fallback: bool = True,
    ) -> None:
        self.timeout_ms = max(_MIN_TTS_TIMEOUT_MS, min(_MAX_TTS_TIMEOUT_MS, int(timeout_ms)))
        self._synthesizer = synthesizer
        self.allow_powershell_fallback = allow_powershell_fallback

    def is_available(self) -> bool:
        return self._synthesizer is not None or sys.platform == "win32"

    def synthesize(self, request: TtsRequest) -> TtsResult:
        clean_text = _prepare_tts_text(request.text, request.max_chars)
        raw_timeout = (
            min(self.timeout_ms, int(request.timeout_ms))
            if request.timeout_ms > 0
            else self.timeout_ms
        )
        effective_timeout_ms = max(_MIN_TTS_TIMEOUT_MS, min(_MAX_TTS_TIMEOUT_MS, raw_timeout))
        sanitized = TtsRequest(
            request_key=request.request_key,
            text=clean_text,
            language=request.language,
            voice=request.voice,
            rate=request.rate,
            timeout_ms=effective_timeout_ms,
            max_chars=request.max_chars,
        )

        if self._synthesizer is not None:
            return self._synthesizer(sanitized)

        if sys.platform != "win32":
            raise ProviderUnavailable(
                "当前系统不支持内置 Windows 本地语音合成",
                retryable=False,
                detail="unsupported_platform",
            )

        try:
            return self._synthesize_sapi5(sanitized)
        except ProviderTimeout:
            raise
        except ProviderInvalidOutput:
            raise
        except (_NoMatchingSapiVoice, ProviderUnavailable, ImportError, OSError) as exc:
            if not self.allow_powershell_fallback:
                if isinstance(exc, ProviderUnavailable):
                    raise
                raise ProviderUnavailable(
                    "本地语音合成引擎不可用",
                    detail=f"sapi5_unavailable:{type(exc).__name__}",
                ) from None
            logger.info("SAPI5 回退至 WinRT PowerShell 语音合成: %s", type(exc).__name__)
            return self._synthesize_winrt_powershell(sanitized)

    def _synthesize_sapi5(self, request: TtsRequest) -> TtsResult:
        acquired = _SAPI5_LOCK.acquire(timeout=max(0.2, request.timeout_ms / 1000.0))
        if not acquired:
            raise ProviderTimeout("本地语音合成超时", detail="tts_lock_timeout")
        try:
            return self._synthesize_sapi5_locked(request)
        finally:
            _SAPI5_LOCK.release()

    def _synthesize_sapi5_locked(self, request: TtsRequest) -> TtsResult:
        _bootstrap_pywin32()
        try:
            import pythoncom
            import win32com.client
        except ImportError as exc:
            raise ProviderUnavailable(
                "缺少 pywin32 COM 组件",
                detail=f"pywin32_missing:{exc}",
            ) from None

        initialized_by_us = False
        voice_obj: Any = None
        stream_obj: Any = None
        fmt_obj: Any = None
        try:
            try:
                pythoncom.CoInitializeEx(pythoncom.COINIT_APARTMENTTHREADED)
                initialized_by_us = True
            except pythoncom.com_error as exc:
                hresult = getattr(exc, "hresult", exc.args[0] if exc.args else None)
                if hresult == _RPC_E_CHANGED_MODE:
                    initialized_by_us = False
                else:
                    raise ProviderUnavailable(
                        "初始化 Windows COM 语音组件失败",
                        detail=f"com_init_error:{hresult}",
                    ) from None

            voice_obj = win32com.client.Dispatch("SAPI.SpVoice")
            stream_obj = win32com.client.Dispatch("SAPI.SpMemoryStream")
            fmt_obj = win32com.client.Dispatch("SAPI.SpAudioFormat")

            voice_name = _match_sapi_voice(
                voice_obj,
                language=request.language,
                requested_voice=request.voice,
            )

            clamped_rate = max(0.5, min(2.0, float(request.rate)))
            sapi_rate = max(-10, min(10, int(round((clamped_rate - 1.0) * 10.0))))
            voice_obj.Rate = sapi_rate

            fmt_obj.Type = _SAFT_22KHZ_16BIT_MONO
            stream_obj.Format = fmt_obj
            voice_obj.AudioOutputStream = stream_obj

            flags = _SVS_FLAGS_ASYNC | _SVS_F_IS_NOT_XML
            voice_obj.Speak(request.text, flags)
            done = bool(voice_obj.WaitUntilDone(int(request.timeout_ms)))
            if not done:
                with contextlib.suppress(Exception):
                    voice_obj.Skip("Sentence", 1_000_000)
                raise ProviderTimeout("本地语音合成超时", detail="tts_timeout")

            pcm_data = bytes(stream_obj.GetData())
            if not pcm_data:
                raise ProviderUnavailable("本地语音合成返回了空音频", detail="empty_tts_audio")

            wav_bytes = _wrap_pcm_wav(
                pcm_data,
                sample_rate=_DEFAULT_SAMPLE_RATE,
                channels=1,
                sampwidth=2,
            )
            duration_ms = max(1, int(round((len(pcm_data) / (2 * _DEFAULT_SAMPLE_RATE)) * 1000.0)))
            return TtsResult(
                audio_bytes=wav_bytes,
                content_type="audio/wav",
                provider_id=self.provider_id,
                voice_name=voice_name,
                sample_rate=_DEFAULT_SAMPLE_RATE,
                duration_ms=duration_ms,
                usage=Usage(output_tokens=count_code_points(request.text)),
            )
        except (ProviderTimeout, ProviderInvalidOutput, ProviderUnavailable, _NoMatchingSapiVoice):
            raise
        except Exception as exc:  # noqa: BLE001
            raise ProviderUnavailable(
                "本地 SAPI5 语音合成失败",
                detail=f"sapi5_error:{type(exc).__name__}",
            ) from None
        finally:
            voice_obj = None
            stream_obj = None
            fmt_obj = None
            gc.collect()
            if initialized_by_us:
                with contextlib.suppress(Exception):
                    pythoncom.CoUninitialize()

    def _synthesize_winrt_powershell(self, request: TtsRequest) -> TtsResult:
        script = _build_winrt_powershell_script()
        encoded_cmd = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        env = dict(os.environ)
        env["CS_TTS_LANG"] = _language_family(request.language)
        env["CS_TTS_VOICE"] = (request.voice or "").strip()
        env["CS_TTS_RATE"] = f"{max(0.5, min(2.0, float(request.rate))):.2f}"

        try:
            proc = subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-EncodedCommand",
                    encoded_cmd,
                ],
                input=request.text.encode("utf-8"),
                capture_output=True,
                timeout=max(0.5, request.timeout_ms / 1000.0),
                env=env,
                creationflags=_CREATE_NO_WINDOW,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ProviderTimeout("本地语音合成超时", detail="tts_timeout") from None
        except OSError as exc:
            raise ProviderUnavailable(
                "无法启动本地 PowerShell 语音合成",
                detail=f"powershell_exec_error:{type(exc).__name__}",
            ) from None

        if proc.returncode != 0:
            stderr_preview = proc.stderr.decode("utf-8", errors="replace").strip()[:200]
            raise ProviderUnavailable(
                "本地 WinRT 语音合成不可用",
                detail=f"winrt_exit_{proc.returncode}:{stderr_preview}",
            )

        stdout_text = proc.stdout.decode("utf-8", errors="replace").lstrip("\r\n")
        if "\n" not in stdout_text:
            raise ProviderUnavailable("本地 WinRT 语音合成输出异常", detail="winrt_bad_stdout")
        voice_line, b64_audio = stdout_text.split("\n", 1)
        voice_name = voice_line.strip()
        if voice_name.startswith("VOICE:"):
            voice_name = voice_name[len("VOICE:") :].strip()
        try:
            wav_bytes = base64.b64decode(b64_audio.strip(), validate=True)
        except Exception as exc:  # noqa: BLE001
            raise ProviderUnavailable(
                "本地 WinRT 语音合成音频解码失败",
                detail=f"winrt_b64_error:{type(exc).__name__}",
            ) from None

        sample_rate, duration_ms = _inspect_wav_duration_and_rate(wav_bytes)
        return TtsResult(
            audio_bytes=wav_bytes,
            content_type="audio/wav",
            provider_id=self.provider_id,
            voice_name=voice_name.strip(),
            sample_rate=sample_rate,
            duration_ms=duration_ms,
            usage=Usage(output_tokens=count_code_points(request.text)),
        )


__all__ = [
    "MockTtsProvider",
    "UnavailableTtsProvider",
    "WindowsLocalTtsProvider",
    "parse_env_tts_faults",
]
