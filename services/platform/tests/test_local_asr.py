"""内置零配置本地 ASR 单元测试（含进程内 HTTP 校验下载与 Windows 端到端闭环验证）。"""

from __future__ import annotations

import functools
import hashlib
import http.server
import io
import math
import shutil
import struct
import sys
import tarfile
import tempfile
import threading
import urllib.request
import uuid
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from career_sim.providers.base import (
    AsrProvider,
    AsrRequest,
    AsrUnrecognized,
    ProviderUnavailable,
    TtsRequest,
)
from career_sim.providers.local_asr import (
    MODEL_FILENAME,
    TOKENS_FILENAME,
    LocalAsrProvider,
    _is_loopback_url,
    ensure_model_files,
    resolve_asr_model_dir,
)
from career_sim.providers.tts import WindowsLocalTtsProvider


def _make_scratch_dir(prefix: str) -> Path:
    base = Path(tempfile.gettempdir()) / "career-sim-tests" / f"{prefix}-{uuid.uuid4().hex}"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _make_tone_wav(*, duration_sec: float = 0.6, sample_rate: int = 16000) -> bytes:
    nframes = int(duration_sec * sample_rate)
    pcm = bytearray()
    for i in range(nframes):
        sample = int(8000 * math.sin(2.0 * math.pi * 440.0 * i / sample_rate))
        pcm.extend(struct.pack("<h", sample))
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(pcm))
    return buf.getvalue()


def _make_silent_wav(*, duration_sec: float = 0.6, sample_rate: int = 16000) -> bytes:
    nframes = int(duration_sec * sample_rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x00\x00" * nframes)
    return buf.getvalue()


def _write_dummy_model_files(directory: Path) -> tuple[str, str]:
    directory.mkdir(parents=True, exist_ok=True)
    model_bytes = b"dummy-onnx-model-bytes"
    tokens_bytes = b"dummy-tokens-bytes"
    (directory / MODEL_FILENAME).write_bytes(model_bytes)
    (directory / TOKENS_FILENAME).write_bytes(tokens_bytes)
    return (
        hashlib.sha256(model_bytes).hexdigest(),
        hashlib.sha256(tokens_bytes).hexdigest(),
    )


def _create_tar_bz2(dest: Path, files: dict[str, bytes]) -> str:
    with tarfile.open(dest, "w:bz2") as tf:
        for arcname, content in files.items():
            info = tarfile.TarInfo(name=arcname)
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))
    return hashlib.sha256(dest.read_bytes()).hexdigest()


class _FakeStream:
    def __init__(self, text: str, lang: str = "zh") -> None:
        self.samples: list[float] = []
        self.sample_rate: int = 0
        self.result = type("Res", (), {"text": text, "lang": lang})()

    def accept_waveform(self, sample_rate: int, samples: list[float]) -> None:
        self.sample_rate = sample_rate
        self.samples = list(samples)


class _FakeRecognizer:
    def __init__(self, transcript: str, lang: str = "zh") -> None:
        self._transcript = transcript
        self._lang = lang
        self.streams: list[_FakeStream] = []

    def create_stream(self) -> _FakeStream:
        return _FakeStream(self._transcript, self._lang)

    def decode_stream(self, stream: _FakeStream) -> None:
        self.streams.append(stream)


def test_resolve_asr_model_dir_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    root = _make_scratch_dir("asr-precedence")
    try:
        explicit = root / "explicit"
        env_dir = root / "env"
        _write_dummy_model_files(explicit)
        _write_dummy_model_files(env_dir)

        monkeypatch.setenv("PLATFORM_ASR_MODEL_DIR", str(env_dir))
        chosen, candidates = resolve_asr_model_dir(explicit)
        assert chosen == explicit
        assert candidates == [explicit]

        chosen_env, env_candidates = resolve_asr_model_dir(None)
        assert chosen_env == env_dir
        assert env_candidates == [env_dir]
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_is_model_ready_never_downloads(monkeypatch: pytest.MonkeyPatch) -> None:
    root = _make_scratch_dir("asr-ready")
    try:
        missing_dir = root / "missing"
        monkeypatch.setenv("PLATFORM_ASR_MODEL_DIR", str(missing_dir))
        monkeypatch.delenv("CAREER_SIM_DATA_DIR", raising=False)

        provider = LocalAsrProvider(
            model_dir=missing_dir,
            auto_download=True,
            recognizer_factory=lambda _d: _FakeRecognizer("unused"),
            expected_file_hashes={},
        )
        ready, err = provider.is_model_ready()
        assert ready is False
        assert err is not None

        _write_dummy_model_files(missing_dir)
        ready_after, err_after = provider.is_model_ready()
        assert ready_after is True
        assert err_after is None
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_ensure_model_files_offline_disabled_raises_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import career_sim.providers.local_asr as local_asr_mod

    root = _make_scratch_dir("asr-offline")
    try:
        isolated = root / "isolated"
        monkeypatch.setattr(
            local_asr_mod,
            "resolve_asr_model_dir",
            lambda _explicit=None: (isolated, [isolated]),
        )
        with pytest.raises(ProviderUnavailable) as exc_info:
            ensure_model_files(isolated, auto_download=False)
        assert exc_info.value.retryable is False
        assert exc_info.value.detail == "local_asr_model_missing"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_atomic_archive_download_and_sha256_verification(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import career_sim.providers.local_asr as local_asr_mod

    root = _make_scratch_dir("asr-http")
    try:
        serve_dir = root / "serve"
        serve_dir.mkdir()
        target_dir = root / "target"
        monkeypatch.setattr(
            local_asr_mod,
            "resolve_asr_model_dir",
            lambda _explicit=None: (target_dir, [target_dir]),
        )

        model_bytes = b"fake-sensevoice-int8-model"
        tokens_bytes = b"fake-tokens-txt"
        model_sha = hashlib.sha256(model_bytes).hexdigest()
        tokens_sha = hashlib.sha256(tokens_bytes).hexdigest()
        archive_path = serve_dir / "model.tar.bz2"
        archive_sha = _create_tar_bz2(
            archive_path,
            {
                f"nested-dir/{MODEL_FILENAME}": model_bytes,
                f"nested-dir/{TOKENS_FILENAME}": tokens_bytes,
            },
        )

        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(serve_dir))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            url = f"http://127.0.0.1:{port}/model.tar.bz2"

            # 校验失败必须清理临时目录且不写入目标目录
            with pytest.raises(ProviderUnavailable):
                ensure_model_files(
                    target_dir,
                    auto_download=True,
                    archive_url=url,
                    archive_sha256="0" * 64,
                    file_mirrors=(),
                    expected_file_hashes={MODEL_FILENAME: model_sha, TOKENS_FILENAME: tokens_sha},
                )
            assert not (target_dir / MODEL_FILENAME).exists()
            assert not list(root.glob(".tmp-*"))

            # 正确 SHA-256 原子下载并解压到 target_dir
            resolved = ensure_model_files(
                target_dir,
                auto_download=True,
                archive_url=url,
                archive_sha256=archive_sha,
                file_mirrors=(),
                expected_file_hashes={MODEL_FILENAME: model_sha, TOKENS_FILENAME: tokens_sha},
            )
            assert resolved == target_dir
            assert (target_dir / MODEL_FILENAME).read_bytes() == model_bytes
            assert (target_dir / TOKENS_FILENAME).read_bytes() == tokens_bytes
            assert not list(root.glob(".tmp-*"))
        finally:
            server.shutdown()
            server.server_close()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_local_asr_provider_di_happy_path_concurrency_and_boundaries() -> None:
    root = _make_scratch_dir("asr-di")
    try:
        model_dir = root / "model"
        _write_dummy_model_files(model_dir)
        factory_calls = 0
        fake_rec = _FakeRecognizer("  我会在周四前同步交付排期。 ", lang="zh")

        def _factory(path: Path) -> _FakeRecognizer:
            nonlocal factory_calls
            factory_calls += 1
            assert path == model_dir
            return fake_rec

        wav_bytes = _make_tone_wav()
        silent_bytes = _make_silent_wav()
        store = {
            "ok.wav": wav_bytes,
            "silent.wav": silent_bytes,
            "corrupt.ogg": b"OggS" + b"\x00" * 40,
        }
        provider = LocalAsrProvider(
            audio_loader=lambda key: store.get(key, b""),
            model_dir=model_dir,
            auto_download=False,
            recognizer_factory=_factory,
            expected_file_hashes={},
        )
        assert isinstance(provider, AsrProvider)
        assert provider.provider_id == "local-sherpa"
        assert provider.egress is False

        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(
                pool.map(
                    lambda idx: provider.transcribe(
                        AsrRequest(
                            request_key=f"rk-{idx}",
                            storage_key="ok.wav",
                            mime="audio/wav",
                            duration_ms=600,
                        )
                    ),
                    range(4),
                )
            )
        assert factory_calls == 1
        assert all(r.text == "我会在周四前同步交付排期。" for r in results)
        assert all(r.quality["provider"] == "local-sherpa" for r in results)

        with pytest.raises(ProviderUnavailable) as e_missing:
            provider.transcribe(
                AsrRequest(request_key="m", storage_key="nope.wav", mime="audio/wav", duration_ms=600)
            )
        assert e_missing.value.retryable is False
        assert e_missing.value.detail == "audio_missing"

        with pytest.raises(AsrUnrecognized):
            provider.transcribe(
                AsrRequest(request_key="s", storage_key="silent.wav", mime="audio/wav", duration_ms=600)
            )

        with pytest.raises(AsrUnrecognized):
            provider.transcribe(
                AsrRequest(request_key="c", storage_key="corrupt.ogg", mime="audio/ogg", duration_ms=600)
            )

        empty_provider = LocalAsrProvider(
            audio_loader=lambda key: store.get(key, b""),
            model_dir=model_dir,
            auto_download=False,
            recognizer_factory=lambda _d: _FakeRecognizer("   "),
            expected_file_hashes={},
        )
        with pytest.raises(AsrUnrecognized) as e_empty_text:
            empty_provider.transcribe(
                AsrRequest(request_key="e", storage_key="ok.wav", mime="audio/wav", duration_ms=600)
            )
        assert e_empty_text.value.detail == "empty_text"
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 本地 TTS + SenseVoiceSmall 端到端集成测试")
def test_real_windows_tts_to_local_asr_end_to_end() -> None:
    tts = WindowsLocalTtsProvider(timeout_ms=15000)
    tts_res = tts.synthesize(
        TtsRequest(
            request_key="e2e-tts",
            text="您好，我是项目经理，周五前我们会完成核心流程交付。",
            language="zh-CN",
        )
    )
    assert tts_res.audio_bytes[:4] == b"RIFF"

    asr = LocalAsrProvider(
        audio_loader=lambda key: tts_res.audio_bytes if key == "tts.wav" else b"",
        auto_download=True,
        num_threads=2,
        language="zh",
    )
    ready, err = asr.is_model_ready()
    assert ready is True, f"真实 SenseVoiceSmall 模型未就绪: {err}"

    asr_res = asr.transcribe(
        AsrRequest(
            request_key="e2e-asr",
            storage_key="tts.wav",
            mime="audio/wav",
            duration_ms=tts_res.duration_ms,
            language="zh-CN",
        )
    )
    assert asr_res.text
    assert len(asr_res.text) >= 6
    assert any(token in asr_res.text for token in ("项目", "交付", "核心", "流程"))


def test_explicit_empty_model_dir_isolated_from_env_and_global_cache(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _make_scratch_dir("asr-explicit-iso")
    try:
        populated = root / "populated"
        empty_explicit = root / "empty-explicit"
        empty_env = root / "empty-env"
        empty_explicit.mkdir()
        empty_env.mkdir()
        _write_dummy_model_files(populated)

        monkeypatch.setenv("CAREER_SIM_DATA_DIR", str(populated))
        monkeypatch.setenv("PLATFORM_ASR_MODEL_DIR", str(populated))

        with pytest.raises(ProviderUnavailable) as exc_info:
            ensure_model_files(empty_explicit, auto_download=False)
        assert exc_info.value.retryable is False
        assert exc_info.value.detail == "local_asr_model_missing"

        provider = LocalAsrProvider(model_dir=empty_explicit, auto_download=False)
        ready, err = provider.is_model_ready()
        assert ready is False
        assert err is not None and "model_not_cached" in err

        monkeypatch.setenv("PLATFORM_ASR_MODEL_DIR", str(empty_env))
        with pytest.raises(ProviderUnavailable) as exc_env:
            ensure_model_files(None, auto_download=False)
        assert exc_env.value.detail == "local_asr_model_missing"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_tampered_cached_model_files_rejected_and_repaired(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _make_scratch_dir("asr-tamper")
    try:
        tampered_dir = root / "tampered"
        tampered_dir.mkdir()
        (tampered_dir / MODEL_FILENAME).write_bytes(b"TAMPERED_ONNX_BYTES" * 10)
        (tampered_dir / TOKENS_FILENAME).write_bytes(b"0 <blank>\n1 bad\n")

        provider = LocalAsrProvider(
            audio_loader=lambda _k: _make_tone_wav(),
            model_dir=tampered_dir,
            auto_download=False,
        )
        ready, err = provider.is_model_ready()
        assert ready is False
        assert err is not None and "model_corrupt" in err

        with pytest.raises(ProviderUnavailable) as exc_corrupt:
            ensure_model_files(tampered_dir, auto_download=False)
        assert exc_corrupt.value.retryable is False
        assert exc_corrupt.value.detail == "local_asr_model_corrupt"

        with pytest.raises(ProviderUnavailable) as exc_transcribe:
            provider.transcribe(
                AsrRequest(request_key="t1", storage_key="k.wav", mime="audio/wav", duration_ms=500)
            )
        assert exc_transcribe.value.retryable is False
        assert exc_transcribe.value.detail == "local_asr_model_corrupt"

        # auto_download=True 应清理损坏缓存并从镜像/归档重新下载修复
        serve_dir = root / "serve"
        serve_dir.mkdir()
        good_model = b"valid-sensevoice-int8-model"
        good_tokens = b"valid-tokens-txt"
        good_hashes = {
            MODEL_FILENAME: hashlib.sha256(good_model).hexdigest(),
            TOKENS_FILENAME: hashlib.sha256(good_tokens).hexdigest(),
        }
        archive_path = serve_dir / "model.tar.bz2"
        archive_sha = _create_tar_bz2(
            archive_path,
            {MODEL_FILENAME: good_model, TOKENS_FILENAME: good_tokens},
        )

        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(serve_dir))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/model.tar.bz2"
            repaired_dir = ensure_model_files(
                tampered_dir,
                auto_download=True,
                archive_url=url,
                archive_sha256=archive_sha,
                file_mirrors=(),
                expected_file_hashes=good_hashes,
            )
            assert repaired_dir == tampered_dir
            assert (tampered_dir / MODEL_FILENAME).read_bytes() == good_model
            assert (tampered_dir / TOKENS_FILENAME).read_bytes() == good_tokens
        finally:
            server.shutdown()
            server.server_close()

        # 再次篡改 tokens.txt 且无可用镜像时，应清除损坏文件并抛出 ProviderUnavailable
        (tampered_dir / TOKENS_FILENAME).write_bytes(b"corrupted-again")
        with pytest.raises(ProviderUnavailable):
            ensure_model_files(
                tampered_dir,
                auto_download=True,
                archive_url=None,
                file_mirrors=(),
                expected_file_hashes=good_hashes,
            )
        assert not (tampered_dir / TOKENS_FILENAME).exists()
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_from_sense_voice_error_wrapped_as_provider_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = _make_scratch_dir("asr-init-fail")
    try:
        model_dir = root / "model"
        _write_dummy_model_files(model_dir)

        class _BoomOfflineRecognizer:
            @staticmethod
            def from_sense_voice(**_kwargs: object) -> object:
                raise RuntimeError("Protobuf parsing failed.")

        fake_sherpa = type(sys)("sherpa_onnx")
        fake_sherpa.OfflineRecognizer = _BoomOfflineRecognizer  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "sherpa_onnx", fake_sherpa)

        provider = LocalAsrProvider(
            audio_loader=lambda _k: _make_tone_wav(),
            model_dir=model_dir,
            auto_download=False,
            expected_file_hashes={},
        )
        with pytest.raises(ProviderUnavailable) as exc_info:
            provider.transcribe(
                AsrRequest(request_key="boom", storage_key="k.wav", mime="audio/wav", duration_ms=500)
            )
        assert exc_info.value.retryable is False
        assert exc_info.value.detail is not None
        assert exc_info.value.detail.startswith("local_asr_init_failed:")
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_non_ascii_model_dir_and_leftover_tmp_dir_coexistence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import career_sim.providers.local_asr as local_asr_mod

    root = _make_scratch_dir("asr-non-ascii")
    try:
        # 1) 预置残留 .tmp-sensevoice-small-int8-* 目录时，ensure_model_files 到非 ASCII 目录仍能正常完成
        serve_dir = root / "serve"
        serve_dir.mkdir()
        target_dir = root / "中文模型目录" / "sensevoice"
        leftover_tmp = target_dir.parent / ".tmp-sensevoice-small-int8-leftover"
        leftover_tmp.mkdir(parents=True, exist_ok=True)
        (leftover_tmp / "stale.bin").write_bytes(b"stale")

        model_bytes = b"non-ascii-onnx-bytes"
        tokens_bytes = b"non-ascii-tokens-bytes"
        hashes = {
            MODEL_FILENAME: hashlib.sha256(model_bytes).hexdigest(),
            TOKENS_FILENAME: hashlib.sha256(tokens_bytes).hexdigest(),
        }
        archive_path = serve_dir / "model.tar.bz2"
        archive_sha = _create_tar_bz2(
            archive_path,
            {MODEL_FILENAME: model_bytes, TOKENS_FILENAME: tokens_bytes},
        )
        monkeypatch.setattr(
            local_asr_mod,
            "resolve_asr_model_dir",
            lambda explicit=None: (explicit or target_dir, [explicit or target_dir]),
        )

        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(serve_dir))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_address[1]}/model.tar.bz2"
            resolved = ensure_model_files(
                target_dir,
                auto_download=True,
                archive_url=url,
                archive_sha256=archive_sha,
                file_mirrors=(),
                expected_file_hashes=hashes,
            )
            assert resolved == target_dir
            assert (target_dir / MODEL_FILENAME).read_bytes() == model_bytes
            assert (target_dir / TOKENS_FILENAME).read_bytes() == tokens_bytes
            assert leftover_tmp.is_dir()
        finally:
            server.shutdown()
            server.server_close()

        # 2) 若本机已缓存真实 SenseVoiceSmall 模型，则复制到非 ASCII 目录验证真实 sherpa-onnx 8.3 短路径加载与推理
        monkeypatch.undo()
        real_provider = LocalAsrProvider(auto_download=False)
        real_ready, _ = real_provider.is_model_ready()
        if real_ready:
            real_dir, candidates = resolve_asr_model_dir(None)
            src_dir = next((c for c in candidates if (c / MODEL_FILENAME).is_file() and (c / TOKENS_FILENAME).is_file()), real_dir)
            real_non_ascii = root / "中文真实模型目录"
            real_non_ascii.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_dir / MODEL_FILENAME, real_non_ascii / MODEL_FILENAME)
            shutil.copy2(src_dir / TOKENS_FILENAME, real_non_ascii / TOKENS_FILENAME)

            asr = LocalAsrProvider(
                audio_loader=lambda key: _make_tone_wav() if key == "tone.wav" else b"",
                model_dir=real_non_ascii,
                auto_download=False,
                num_threads=1,
            )
            ready, err = asr.is_model_ready()
            assert ready is True and err is None
            if sys.platform == "win32":
                tts = WindowsLocalTtsProvider(timeout_ms=15000)
                tts_res = tts.synthesize(
                    TtsRequest(
                        request_key="na-tts",
                        text="您好，我是项目经理。",
                        language="zh-CN",
                    )
                )
                asr_tts = LocalAsrProvider(
                    audio_loader=lambda key: tts_res.audio_bytes if key == "tts.wav" else b"",
                    model_dir=real_non_ascii,
                    auto_download=False,
                    num_threads=1,
                    language="zh",
                )
                res = asr_tts.transcribe(
                    AsrRequest(
                        request_key="na-1",
                        storage_key="tts.wav",
                        mime="audio/wav",
                        duration_ms=tts_res.duration_ms,
                        language="zh-CN",
                    )
                )
                assert res.text
            else:
                # 非 Windows 仅验证真实模型可初始化与推理（纯音可能识别为空或短词）
                try:
                    res = asr.transcribe(
                        AsrRequest(request_key="na-1", storage_key="tone.wav", mime="audio/wav", duration_ms=600)
                    )
                    assert bool(res.text)
                except AsrUnrecognized as exc:
                    assert exc.detail == "empty_text"
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_loopback_download_bypasses_http_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import career_sim.providers.local_asr as local_asr_mod

    assert _is_loopback_url("http://127.0.0.1:8000/model.tar.bz2") is True
    assert _is_loopback_url("http://localhost:8000/model.tar.bz2") is True
    assert _is_loopback_url("http://LOCALHOST:8000/a") is True
    assert _is_loopback_url("http://localhost.:8000/a") is True
    assert _is_loopback_url("http://[::1]:8000/model.tar.bz2") is True
    assert _is_loopback_url("") is False
    assert _is_loopback_url("not-a-url") is False
    assert _is_loopback_url("http://[invalid") is False
    assert _is_loopback_url("https://github.com/a") is False
    assert _is_loopback_url("https://github.com./a") is False
    assert _is_loopback_url("https://github.com/k2-fsa/sherpa-onnx/releases/download/a.tar.bz2") is False
    assert _is_loopback_url("https://modelscope.cn/models/a") is False

    root = _make_scratch_dir("asr-loopback-proxy")
    try:
        serve_dir = root / "serve"
        serve_dir.mkdir()
        target_dir = root / "target"
        monkeypatch.setattr(
            local_asr_mod,
            "resolve_asr_model_dir",
            lambda _explicit=None: (target_dir, [target_dir]),
        )

        model_bytes = b"loopback-proxy-bypass-model"
        tokens_bytes = b"loopback-proxy-bypass-tokens"
        hashes = {
            MODEL_FILENAME: hashlib.sha256(model_bytes).hexdigest(),
            TOKENS_FILENAME: hashlib.sha256(tokens_bytes).hexdigest(),
        }
        archive_path = serve_dir / "model.tar.bz2"
        archive_sha = _create_tar_bz2(
            archive_path,
            {MODEL_FILENAME: model_bytes, TOKENS_FILENAME: tokens_bytes},
        )

        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(serve_dir))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
            monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
            monkeypatch.delenv("NO_PROXY", raising=False)
            monkeypatch.delenv("no_proxy", raising=False)
            monkeypatch.setattr(urllib.request, "_opener", None)

            url = f"http://127.0.0.1:{server.server_address[1]}/model.tar.bz2"
            resolved = ensure_model_files(
                target_dir,
                auto_download=True,
                archive_url=url,
                archive_sha256=archive_sha,
                file_mirrors=(),
                expected_file_hashes=hashes,
            )
            assert resolved == target_dir
            assert (target_dir / MODEL_FILENAME).read_bytes() == model_bytes
            assert (target_dir / TOKENS_FILENAME).read_bytes() == tokens_bytes
        finally:
            server.shutdown()
            server.server_close()
    finally:
        shutil.rmtree(root, ignore_errors=True)
