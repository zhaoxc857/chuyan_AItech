"""内置本地语音合成（TTS）单元测试与 Windows 实机集成测试。"""

from __future__ import annotations

import base64
import io
import subprocess
import sys
import wave
from concurrent.futures import ThreadPoolExecutor

import pytest

from career_sim.providers.base import (
    ProviderInvalidOutput,
    ProviderTimeout,
    ProviderUnavailable,
    TtsProvider,
    TtsRequest,
    TtsResult,
)
from career_sim.providers.tts import (
    MockTtsProvider,
    UnavailableTtsProvider,
    WindowsLocalTtsProvider,
)


def _assert_valid_pcm_wav(wav_bytes: bytes) -> tuple[int, int, int]:
    assert wav_bytes[:4] == b"RIFF"
    assert wav_bytes[8:12] == b"WAVE"
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        rate = wf.getframerate()
        frames = wf.getnframes()
        comptype = wf.getcomptype()
        assert comptype == "NONE"
        assert channels >= 1
        assert sampwidth in {1, 2, 3, 4}
        assert rate >= 8000
        assert frames > 0
        return rate, frames, channels


def test_mock_tts_provider_generates_deterministic_wav_and_records_calls() -> None:
    provider = MockTtsProvider()
    assert isinstance(provider, TtsProvider)
    assert provider.provider_id == "mock"
    assert provider.egress is False

    req1 = TtsRequest(request_key="k1", text="您好，请说明核心流程的交付计划。")
    req2 = TtsRequest(request_key="k2", text="您好，请说明核心流程的交付计划。")
    res1 = provider.synthesize(req1)
    res2 = provider.synthesize(req2)

    assert res1.content_type == "audio/wav"
    assert res1.provider_id == "mock"
    assert res1.audio_bytes == res2.audio_bytes
    assert res1.duration_ms >= 200
    assert len(provider.calls) == 2
    _assert_valid_pcm_wav(res1.audio_bytes)


def test_mock_tts_provider_fault_injection() -> None:
    timeout_tts = MockTtsProvider(faults=["timeout"])
    with pytest.raises(ProviderTimeout):
        timeout_tts.synthesize(TtsRequest(request_key="t", text="测试超时"))

    unavail_tts = MockTtsProvider(faults=["unavailable"])
    with pytest.raises(ProviderUnavailable):
        unavail_tts.synthesize(TtsRequest(request_key="u", text="测试不可用"))

    invalid_tts = MockTtsProvider(faults=["invalid_output"])
    with pytest.raises(ProviderInvalidOutput):
        invalid_tts.synthesize(TtsRequest(request_key="i", text="测试无效输出"))

    exc_tts = MockTtsProvider(faults=["exception"])
    with pytest.raises(RuntimeError):
        exc_tts.synthesize(TtsRequest(request_key="e", text="测试异常"))


@pytest.mark.parametrize("bad_text", ["", "   \r\n\t  ", "\x00\x01\x02\x7f"])
def test_tts_rejects_empty_or_control_only_text(bad_text: str) -> None:
    mock_tts = MockTtsProvider()
    with pytest.raises(ProviderInvalidOutput) as exc_info:
        mock_tts.synthesize(TtsRequest(request_key="empty", text=bad_text))
    assert exc_info.value.detail == "empty_text"

    called = False

    def _never_called(req: TtsRequest) -> TtsResult:
        nonlocal called
        called = True
        return TtsResult(audio_bytes=b"RIFF")

    win_tts = WindowsLocalTtsProvider(synthesizer=_never_called)
    with pytest.raises(ProviderInvalidOutput) as exc_info2:
        win_tts.synthesize(TtsRequest(request_key="empty", text=bad_text))
    assert exc_info2.value.detail == "empty_text"
    assert called is False


def test_tts_rejects_oversized_text() -> None:
    long_text = "字" * 201
    win_tts = WindowsLocalTtsProvider(synthesizer=lambda req: TtsResult(audio_bytes=b"RIFF"))
    with pytest.raises(ProviderInvalidOutput) as exc_info:
        win_tts.synthesize(TtsRequest(request_key="long", text=long_text, max_chars=200))
    assert exc_info.value.detail == "text_too_long"


def test_windows_tts_di_synthesizer_and_control_char_cleanup() -> None:
    seen: list[TtsRequest] = []

    def _fake_synth(req: TtsRequest) -> TtsResult:
        seen.append(req)
        return MockTtsProvider().synthesize(req)

    provider = WindowsLocalTtsProvider(timeout_ms=5000, synthesizer=_fake_synth)
    assert isinstance(provider, TtsProvider)
    assert provider.is_available() is True
    assert provider.provider_id == "local-windows"
    assert provider.egress is False

    res = provider.synthesize(
        TtsRequest(request_key="clean", text="  你好\x00世界  ", language="zh-CN")
    )
    assert seen[0].text == "你好世界"
    assert seen[0].timeout_ms == 5000
    _assert_valid_pcm_wav(res.audio_bytes)


def test_windows_tts_non_windows_platform_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    import career_sim.providers.tts as tts_mod

    monkeypatch.setattr(tts_mod.sys, "platform", "linux")
    provider = WindowsLocalTtsProvider()
    assert provider.is_available() is False
    with pytest.raises(ProviderUnavailable) as exc_info:
        provider.synthesize(TtsRequest(request_key="linux", text="测试非 Windows"))
    assert exc_info.value.retryable is False
    assert exc_info.value.detail == "unsupported_platform"


def test_windows_tts_falls_back_to_winrt_powershell_when_sapi5_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import career_sim.providers.tts as tts_mod

    monkeypatch.setattr(tts_mod.sys, "platform", "win32")
    provider = WindowsLocalTtsProvider(allow_powershell_fallback=True)

    def _fail_sapi(req: TtsRequest) -> TtsResult:
        raise ProviderUnavailable("sapi failed", detail="sapi5_missing")

    sample_wav = MockTtsProvider().synthesize(TtsRequest(request_key="s", text="回退成功")).audio_bytes

    def _fake_run(cmd, **kwargs):  # noqa: ANN001, ANN003
        assert cmd[0] == "powershell.exe"
        assert "-EncodedCommand" in cmd
        assert kwargs["input"] == "测试回退".encode()
        payload = f"VOICE:Microsoft Yaoyao\n{base64.b64encode(sample_wav).decode('ascii')}"
        return subprocess.CompletedProcess(cmd, 0, stdout=payload.encode("utf-8"), stderr=b"")

    monkeypatch.setattr(provider, "_synthesize_sapi5", _fail_sapi)
    monkeypatch.setattr(tts_mod.subprocess, "run", _fake_run)

    result = provider.synthesize(TtsRequest(request_key="fb", text="测试回退", language="zh-CN"))
    assert result.provider_id == "local-windows"
    assert result.voice_name == "Microsoft Yaoyao"
    _assert_valid_pcm_wav(result.audio_bytes)


def test_windows_tts_winrt_powershell_timeout_raises_provider_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import career_sim.providers.tts as tts_mod

    monkeypatch.setattr(tts_mod.sys, "platform", "win32")
    provider = WindowsLocalTtsProvider(allow_powershell_fallback=True)

    monkeypatch.setattr(
        provider,
        "_synthesize_sapi5",
        lambda _req: (_ for _ in ()).throw(ProviderUnavailable("no sapi", detail="no_sapi")),
    )

    def _timeout_run(cmd, **kwargs):  # noqa: ANN001, ANN003
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=1.0)

    monkeypatch.setattr(tts_mod.subprocess, "run", _timeout_run)
    with pytest.raises(ProviderTimeout):
        provider.synthesize(TtsRequest(request_key="to", text="超时测试", timeout_ms=1000))


def test_sapi_reads_literal_text_without_enabling_xml(monkeypatch: pytest.MonkeyPatch) -> None:
    """Windows SDK sapi.h: SVSFlagsAsync = 1, SVSFIsXML = 8, SVSFIsNotXML = 16."""
    from types import SimpleNamespace

    from career_sim.providers import tts

    calls = []
    voice = SimpleNamespace(
        Speak=lambda text, flags: calls.append((text, flags)),
        WaitUntilDone=lambda ms: ms > 0,
    )
    objects = {
        "SAPI.SpVoice": voice,
        "SAPI.SpMemoryStream": SimpleNamespace(GetData=lambda: bytes(4410)),
        "SAPI.SpAudioFormat": SimpleNamespace(),
    }
    client = SimpleNamespace(Dispatch=objects.__getitem__)
    com = SimpleNamespace(COINIT_APARTMENTTHREADED=2, CoInitializeEx=lambda mode: None, CoUninitialize=lambda: None)
    monkeypatch.setitem(sys.modules, "win32com", SimpleNamespace(client=client))
    monkeypatch.setitem(sys.modules, "win32com.client", client)
    monkeypatch.setitem(sys.modules, "pythoncom", com)
    monkeypatch.setattr(tts, "_bootstrap_pywin32", lambda: None)
    monkeypatch.setattr(tts, "_match_sapi_voice", lambda *args, **kwargs: "test")
    provider = WindowsLocalTtsProvider(allow_powershell_fallback=False)
    text = "<说明>预计 2 < 3 天，A & B 同时验收。</说明>"
    result = provider._synthesize_sapi5(TtsRequest(request_key="literal", text=text))
    assert calls == [(text, 1 | 16)]
    assert _assert_valid_pcm_wav(result.audio_bytes) == (22050, 2205, 1)


@pytest.mark.skipif(sys.platform != "win32", reason="需要真实 Windows SAPI5/WinRT 语音引擎")
def test_windows_tts_real_zh_en_ssml_unsafe_and_concurrent() -> None:
    provider = WindowsLocalTtsProvider(timeout_ms=10000)
    assert provider.is_available() is True

    zh_res = provider.synthesize(
        TtsRequest(
            request_key="real-zh",
            text="您好，我是王经理，请问周五核心流程能按期交付吗？",
            language="zh-CN",
        )
    )
    assert zh_res.provider_id == "local-windows"
    assert zh_res.duration_ms > 200
    _assert_valid_pcm_wav(zh_res.audio_bytes)

    en_res = provider.synthesize(
        TtsRequest(
            request_key="real-en",
            text="Hello, can we deliver the core workflow by Friday?",
            language="en-US",
        )
    )
    assert en_res.duration_ms > 200
    _assert_valid_pcm_wav(en_res.audio_bytes)

    xml_res = provider.synthesize(
        TtsRequest(
            request_key="real-xml",
            text="<speak><voice>test & 1 < 2</voice></speak>",
            language="en-US",
        )
    )
    _assert_valid_pcm_wav(xml_res.audio_bytes)

    def _worker(idx: int) -> int:
        r = provider.synthesize(
            TtsRequest(
                request_key=f"conc-{idx}",
                text=f"第{idx}轮沟通测试，请确认排期。",
                language="zh-CN",
            )
        )
        _assert_valid_pcm_wav(r.audio_bytes)
        return len(r.audio_bytes)

    with ThreadPoolExecutor(max_workers=4) as pool:
        sizes = list(pool.map(_worker, range(4)))
    assert all(size > 1000 for size in sizes)


def test_unavailable_tts_provider_contract() -> None:
    provider = UnavailableTtsProvider()
    assert isinstance(provider, TtsProvider)
    assert provider.provider_id == "unavailable"
    assert provider.egress is False
    assert provider.is_available() is False

    with pytest.raises(ProviderInvalidOutput) as exc_empty:
        provider.synthesize(TtsRequest(request_key="e", text="   "))
    assert exc_empty.value.detail == "empty_text"

    with pytest.raises(ProviderUnavailable) as exc_unavail:
        provider.synthesize(TtsRequest(request_key="u", text="您好，测试不可用状态。"))
    assert exc_unavail.value.detail == "tts_unavailable"


def test_bootstrap_pywin32_is_idempotent(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    import career_sim.providers.tts as tts_mod

    dll_dir = tmp_path / "pywin32_system32"
    dll_dir.mkdir()
    calls: list[str] = []

    monkeypatch.setattr(tts_mod, "_PYWIN32_BOOTSTRAPPED", False)
    monkeypatch.setattr(tts_mod.sys, "platform", "win32")
    monkeypatch.setattr(tts_mod.sys, "path", [str(tmp_path)])
    monkeypatch.setattr(
        tts_mod.os,
        "add_dll_directory",
        lambda path: calls.append(path),
        raising=False,
    )

    tts_mod._bootstrap_pywin32()
    first_calls = list(calls)
    assert str(dll_dir.resolve()) in first_calls
    assert len(first_calls) == len(set(first_calls))

    tts_mod._bootstrap_pywin32()
    tts_mod._bootstrap_pywin32()
    assert calls == first_calls


def test_providers_package_lazy_exports() -> None:
    import career_sim.providers as providers_pkg

    assert providers_pkg.LocalAsrProvider.__name__ == "LocalAsrProvider"
    assert providers_pkg.TtsProvider is TtsProvider
    assert providers_pkg.WindowsLocalTtsProvider is WindowsLocalTtsProvider
    assert providers_pkg.MockTtsProvider is MockTtsProvider
    assert providers_pkg.UnavailableTtsProvider is UnavailableTtsProvider
    assert providers_pkg.local_asr.LocalAsrProvider is providers_pkg.LocalAsrProvider
    assert providers_pkg.tts.WindowsLocalTtsProvider is WindowsLocalTtsProvider


def test_windows_tts_winrt_script_sets_utf8_console_encoding_before_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import career_sim.providers.tts as tts_mod

    monkeypatch.setattr(tts_mod.sys, "platform", "win32")
    provider = WindowsLocalTtsProvider(allow_powershell_fallback=True)
    monkeypatch.setattr(
        provider,
        "_synthesize_sapi5",
        lambda _req: (_ for _ in ()).throw(ProviderUnavailable("no sapi", detail="no_sapi")),
    )
    sample_wav = MockTtsProvider().synthesize(TtsRequest(request_key="s", text="UTF8测试")).audio_bytes
    captured_scripts: list[str] = []

    def _fake_run(cmd, **kwargs):  # noqa: ANN001, ANN003
        idx = cmd.index("-EncodedCommand") + 1
        decoded_script = base64.b64decode(cmd[idx]).decode("utf-16-le")
        captured_scripts.append(decoded_script)
        assert kwargs["input"] == "你好，请问项目何时交付？".encode()
        payload = f"VOICE:Microsoft Huihui\n{base64.b64encode(sample_wav).decode('ascii')}"
        return subprocess.CompletedProcess(cmd, 0, stdout=payload.encode("utf-8"), stderr=b"")

    monkeypatch.setattr(tts_mod.subprocess, "run", _fake_run)
    result = provider.synthesize(
        TtsRequest(request_key="winrt-utf8", text="你好，请问项目何时交付？", language="zh-CN")
    )
    _assert_valid_pcm_wav(result.audio_bytes)
    assert len(captured_scripts) == 1
    script = captured_scripts[0]
    in_enc = "[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)"
    out_enc = "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)"
    assert in_enc in script
    assert out_enc in script
    assert script.index(in_enc) < script.index("[Console]::In.ReadToEnd()")
    assert script.index(out_enc) < script.index("[Console]::Out.Write")


@pytest.mark.skipif(sys.platform != "win32", reason="需要真实 Windows PowerShell / WinRT 语音引擎")
def test_windows_tts_winrt_powershell_utf8_chinese_roundtrip_and_synth() -> None:
    from career_sim.providers.local_asr import LocalAsrProvider
    from career_sim.providers.tts import _build_winrt_powershell_script

    sample_text = "你好，请问项目何时交付？"
    script_header = "\n".join(_build_winrt_powershell_script().splitlines()[:5])
    roundtrip_script = f"{script_header}\n[Console]::Out.Write($text)"
    encoded_cmd = base64.b64encode(roundtrip_script.encode("utf-16-le")).decode("ascii")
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
        input=sample_text.encode("utf-8"),
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", errors="replace")
    assert proc.stdout.decode("utf-8") == sample_text

    provider = WindowsLocalTtsProvider(timeout_ms=15000, allow_powershell_fallback=True)
    res = provider._synthesize_winrt_powershell(
        TtsRequest(request_key="live-winrt-zh", text=sample_text, language="zh-CN")
    )
    assert res.duration_ms > 200
    _assert_valid_pcm_wav(res.audio_bytes)

    asr = LocalAsrProvider(audio_loader=lambda _k: res.audio_bytes, auto_download=False)
    ready, _reason = asr.is_model_ready()
    if ready:
        from career_sim.providers.base import AsrRequest

        asr_res = asr.transcribe(
            AsrRequest(
                request_key="winrt-asr-check",
                storage_key="in-memory.wav",
                mime="audio/wav",
                duration_ms=res.duration_ms,
            )
        )
        assert "浣" not in asr_res.text
        assert any(kw in asr_res.text for kw in ("你好", "项目", "交付"))


def test_parse_env_tts_faults_handles_malformed_times_and_unknown_kinds() -> None:
    from career_sim.config import Settings
    from career_sim.providers.faults import FaultSpec
    from career_sim.providers.resolver import ProviderResolver
    from career_sim.providers.tts import _PERSISTENT_ENV_FAULT_TIMES, parse_env_tts_faults

    assert parse_env_tts_faults("unavailable:abc") == []
    assert parse_env_tts_faults("unavailable:0") == []
    assert parse_env_tts_faults("unavailable:-1") == []
    assert parse_env_tts_faults("unknown_kind:2") == []
    assert parse_env_tts_faults("unavailable:abc,timeout:2,unavailable:") == [
        FaultSpec(kind="timeout", times=2),
        FaultSpec(kind="unavailable", times=_PERSISTENT_ENV_FAULT_TIMES),
    ]

    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "mock",
            "PLATFORM_MOCK_TTS_FAULT": "unavailable:abc",
        }
    )
    resolver = ProviderResolver(settings)
    res = resolver.resolve_tts()[1].synthesize(TtsRequest(request_key="ok", text="容错测试"))
    _assert_valid_pcm_wav(res.audio_bytes)
