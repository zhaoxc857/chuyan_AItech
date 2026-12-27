"""零配置 ProviderResolver 路由、能力元数据与 BYOK/HTTP/Mock 优先级测试。"""

from __future__ import annotations

import uuid

import pytest

from career_sim.config import Settings
from career_sim.domain.models import ModelConnection, Principal, PrincipalKind
from career_sim.providers.base import ProviderTimeout, ProviderUnavailable, TtsRequest
from career_sim.providers.credentials import CredentialError
from career_sim.providers.local_asr import LocalAsrProvider
from career_sim.providers.mock import MockAsrProvider
from career_sim.providers.openai_compatible import OpenAIAsrProvider
from career_sim.providers.profiles import is_snapshot_profile_valid
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderResolver
from career_sim.providers.tts import (
    MockTtsProvider,
    UnavailableTtsProvider,
    WindowsLocalTtsProvider,
)


class _InMemoryCredentialStore:
    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._data = dict(initial or {})

    def write(self, target: str, secret: str) -> None:
        self._data[target] = secret

    def read(self, target: str) -> str | None:
        return self._data.get(target)

    def delete(self, target: str) -> None:
        self._data.pop(target, None)


def test_settings_defaults_keep_mock_mode_and_auto_voice_slots() -> None:
    defaults = Settings.from_env({})
    assert defaults.provider_mode == "mock"
    assert defaults.provider_asr == "auto"
    assert defaults.provider_tts == "auto"
    assert defaults.asr_auto_download is True
    assert defaults.asr_num_threads == 2
    assert defaults.tts_timeout_ms == 10000


def test_resolver_mock_mode_routes_to_mock_asr_and_tts(sqlite_session, pack) -> None:
    resolver = ProviderResolver(Settings.from_env({"PLATFORM_PROVIDER_MODE": "mock"}))
    asr_name, asr_prov, _ = resolver.resolve_asr(sqlite_session, principal_id=None, pack=pack)
    tts_name, tts_prov = resolver.resolve_tts()
    caps = resolver.voice_capabilities(sqlite_session, principal_id=None)

    assert asr_name == "mock"
    assert isinstance(asr_prov, MockAsrProvider)
    assert tts_name == "mock"
    assert isinstance(tts_prov, MockTtsProvider)
    assert resolver.asr_requires_egress_consent(sqlite_session, principal_id=None) is False
    assert caps["active_asr_mode"] == "mock"
    assert caps["asr_requires_egress_consent"] is False
    assert caps["local_asr_provider"] == "mock"
    assert caps["local_tts_provider"] == "mock"


def test_resolver_auto_mode_zero_config_selects_local_asr_and_tts(sqlite_session, pack) -> None:
    resolver = ProviderResolver(Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}))
    frozen = resolver.resolve_runtime_profile(sqlite_session, principal_id=None, pack=pack)
    assert frozen["asr"]["provider"] == "local-sherpa"
    assert frozen["judge"]["modelId"] == "mock-judge-demo-v8"
    assert is_snapshot_profile_valid(frozen, pack.provider_profile)
    for version in ("v2", "v3"):
        previous = {**frozen, "judge": {**frozen["judge"], "modelId": "mock-judge-demo-" + version}}
        assert is_snapshot_profile_valid(previous, pack.provider_profile)
        _, _, cfg = resolver.resolve_judge(sqlite_session, principal_id=None, pack=pack, profile=previous)
        assert cfg["modelId"] == previous["judge"]["modelId"]
    unknown = {**frozen, "judge": {**frozen["judge"], "modelId": "mock-judge-demo-v999"}}
    assert not is_snapshot_profile_valid(unknown, pack.provider_profile)

    asr_name, asr_prov, asr_cfg = resolver.resolve_asr(sqlite_session, principal_id=None, pack=pack)
    tts_name, tts_prov = resolver.resolve_tts()
    caps = resolver.voice_capabilities(sqlite_session, principal_id=None)

    assert asr_name == "local-sherpa"
    assert isinstance(asr_prov, LocalAsrProvider)
    assert asr_prov.egress is False
    assert asr_cfg["provider"] == "local-sherpa"
    assert tts_name == "local-windows"
    assert isinstance(tts_prov, WindowsLocalTtsProvider)
    assert resolver.asr_requires_egress_consent(sqlite_session, principal_id=None) is False
    assert caps["active_asr_mode"] == "local"
    assert caps["asr_requires_egress_consent"] is False
    assert caps["local_asr_provider"] == "local-sherpa"
    assert caps["local_tts_provider"] == "local-windows"


def test_resolver_auto_mode_respects_explicit_slot_mock_overrides(sqlite_session, pack) -> None:
    resolver = ProviderResolver(
        Settings.from_env(
            {
                "PLATFORM_PROVIDER_MODE": "auto",
                "PLATFORM_PROVIDER_ASR": "mock",
                "PLATFORM_PROVIDER_TTS": "mock",
            }
        )
    )
    asr_name, asr_prov, _ = resolver.resolve_asr(sqlite_session, principal_id=None, pack=pack)
    tts_name, tts_prov = resolver.resolve_tts()
    assert asr_name == "mock"
    assert isinstance(asr_prov, MockAsrProvider)
    assert tts_name == "mock"
    assert isinstance(tts_prov, MockTtsProvider)
    assert resolver.asr_requires_egress_consent(sqlite_session, principal_id=None) is False


def test_resolver_auto_mode_prefers_byok_asr_with_egress_consent(sqlite_session, pack) -> None:
    principal = Principal(id=uuid.uuid4(), kind=PrincipalKind.ACCOUNT.value)
    sqlite_session.add(principal)
    sqlite_session.flush()

    cred_ref = "career-sim:test:asr"
    store = _InMemoryCredentialStore({cred_ref: "sk-byok-secret-123456"})
    sqlite_session.add(
        ModelConnection(
            principal_id=principal.id,
            slot="asr",
            protocol="audio_transcriptions",
            base_url="https://api.example.com/v1",
            model_id="whisper-1",
            credential_ref=cred_ref,
            revision=1,
            test_status="connected",
        )
    )
    sqlite_session.flush()

    resolver = ProviderResolver(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}),
        credential_store=store,
    )
    asr_name, asr_prov, asr_cfg = resolver.resolve_asr(
        sqlite_session, principal_id=principal.id, pack=pack
    )
    caps = resolver.voice_capabilities(sqlite_session, principal_id=principal.id)

    assert asr_name == "openai-compatible"
    assert isinstance(asr_prov, OpenAIAsrProvider)
    assert asr_prov.egress is True
    assert asr_cfg["modelId"] == "whisper-1"
    frozen = resolver.resolve_runtime_profile(sqlite_session, principal_id=principal.id, pack=pack)
    assert frozen["status"] == "simulated"
    assert frozen["profileId"] == "mock-poc-01"
    assert resolver.asr_requires_egress_consent(sqlite_session, principal_id=principal.id) is True
    assert caps["active_asr_mode"] == "byok"
    assert caps["asr_requires_egress_consent"] is True


def test_resolver_auto_mode_uses_http_asr_when_configured(sqlite_session, pack) -> None:
    resolver = ProviderResolver(
        Settings.from_env(
            {
                "PLATFORM_PROVIDER_MODE": "auto",
                "PLATFORM_PROVIDER_HTTP_BASE_URL": "http://127.0.0.1:9900/v1",
                "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
                "PLATFORM_PROVIDER_ASR_MODEL": "whisper-http",
            }
        )
    )
    asr_name, asr_prov, asr_cfg = resolver.resolve_asr(sqlite_session, principal_id=None, pack=pack)
    caps = resolver.voice_capabilities(sqlite_session, principal_id=None)

    assert asr_name == "openai-compatible"
    assert isinstance(asr_prov, OpenAIAsrProvider)
    assert asr_cfg["modelId"] == "whisper-http"
    assert resolver.asr_requires_egress_consent(sqlite_session, principal_id=None) is True
    assert caps["active_asr_mode"] == "http"


def test_resolver_byok_mode_without_asr_slot_raises(sqlite_session, pack) -> None:
    resolver = ProviderResolver(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "byok"}),
        credential_store=_InMemoryCredentialStore(),
    )
    with pytest.raises(ProviderUnavailable) as exc_info:
        resolver.resolve_asr(sqlite_session, principal_id=None, pack=pack)
    assert exc_info.value.detail == "missing_byok_slot:asr"


def test_build_providers_wires_local_asr_and_tts_in_auto_mode() -> None:
    auto_bundle = build_providers(Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}))
    assert isinstance(auto_bundle.asr, LocalAsrProvider)
    assert isinstance(auto_bundle.tts, WindowsLocalTtsProvider)

    mock_bundle = build_providers(Settings.from_env({"PLATFORM_PROVIDER_MODE": "mock"}))
    assert isinstance(mock_bundle.asr, MockAsrProvider)
    assert isinstance(mock_bundle.tts, MockTtsProvider)


@pytest.mark.parametrize("mode", ["auto", "mock"])
def test_resolver_and_registry_tts_unavailable_overrides_mode(sqlite_session, mode: str) -> None:
    settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": mode,
            "PLATFORM_PROVIDER_TTS": "unavailable",
        }
    )
    resolver = ProviderResolver(settings)
    tts_name, tts_prov = resolver.resolve_tts()
    caps = resolver.voice_capabilities(sqlite_session, principal_id=None)

    assert tts_name == "unavailable"
    assert isinstance(tts_prov, UnavailableTtsProvider)
    assert caps["local_tts_available"] is False
    assert caps["local_tts_provider"] == "local-windows"

    with pytest.raises(ProviderUnavailable) as exc_info:
        tts_prov.synthesize(TtsRequest(request_key="u1", text="测试不可用"))
    assert exc_info.value.detail == "tts_unavailable"

    bundle = build_providers(settings)
    assert isinstance(bundle.tts, UnavailableTtsProvider)


def test_resolver_and_registry_honor_mock_tts_fault_persistently() -> None:
    unavail_settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "mock",
            "PLATFORM_PROVIDER_TTS": "mock",
            "PLATFORM_MOCK_TTS_FAULT": "unavailable",
        }
    )
    assert unavail_settings.mock_tts_fault == "unavailable"

    resolver = ProviderResolver(unavail_settings)
    tts_name, tts_prov = resolver.resolve_tts()
    assert tts_name == "mock"
    assert isinstance(tts_prov, MockTtsProvider)
    for idx in range(3):
        with pytest.raises(ProviderUnavailable):
            tts_prov.synthesize(TtsRequest(request_key=f"u-{idx}", text="测试故障注入"))

    bundle = build_providers(unavail_settings)
    assert isinstance(bundle.tts, MockTtsProvider)
    for idx in range(2):
        with pytest.raises(ProviderUnavailable):
            bundle.tts.synthesize(TtsRequest(request_key=f"b-{idx}", text="测试注册表故障"))

    timeout_settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "auto",
            "PLATFORM_PROVIDER_TTS": "mock",
            "PLATFORM_MOCK_TTS_FAULT": "timeout",
        }
    )
    timeout_resolver = ProviderResolver(timeout_settings)
    _, timeout_prov = timeout_resolver.resolve_tts()
    with pytest.raises(ProviderTimeout):
        timeout_prov.synthesize(TtsRequest(request_key="to-1", text="测试超时"))
    with pytest.raises(ProviderTimeout):
        timeout_prov.synthesize(TtsRequest(request_key="to-2", text="测试持续超时"))


def test_active_asr_mode_preserves_byok_on_credential_store_error(sqlite_session, pack) -> None:
    principal = Principal(id=uuid.uuid4(), kind=PrincipalKind.ACCOUNT.value)
    sqlite_session.add(principal)
    sqlite_session.flush()

    sqlite_session.add(
        ModelConnection(
            principal_id=principal.id,
            slot="asr",
            protocol="audio_transcriptions",
            base_url="https://api.example.com/v1",
            model_id="whisper-1",
            credential_ref="career-sim:test:broken-asr",
            revision=1,
            test_status="connected",
        )
    )
    sqlite_session.flush()

    class _BrokenCredStore:
        available = True

        def write(self, _target: str, _secret: str) -> None:
            raise CredentialError()

        def read(self, _target: str) -> str | None:
            raise CredentialError()

        def delete(self, _target: str) -> None:
            raise CredentialError()

    resolver = ProviderResolver(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}),
        credential_store=_BrokenCredStore(),
    )
    caps = resolver.voice_capabilities(sqlite_session, principal_id=principal.id)
    assert caps["active_asr_mode"] == "byok"
    assert caps["asr_requires_egress_consent"] is True
    assert resolver.asr_requires_egress_consent(sqlite_session, principal_id=principal.id) is True
    with pytest.raises(ProviderUnavailable) as exc_info:
        resolver.resolve_asr(sqlite_session, principal_id=principal.id, pack=pack)
    assert exc_info.value.detail == "credential_store_error"


def test_resolve_runtime_profile_honors_asr_local_override_before_http_and_byok(
    sqlite_session, pack
) -> None:
    """GAP-14 回归：PLATFORM_PROVIDER_MODE=auto + PLATFORM_PROVIDER_ASR=local 时，
    即使存在 HTTP 基址或 BYOK asr 连接，resolve_runtime_profile()['asr'] 也必须为 local-sherpa。
    """
    http_override_resolver = ProviderResolver(
        Settings.from_env(
            {
                "PLATFORM_PROVIDER_MODE": "auto",
                "PLATFORM_PROVIDER_ASR": "local",
                "PLATFORM_PROVIDER_HTTP_BASE_URL": "http://127.0.0.1:9999/v1",
                "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            }
        )
    )
    http_profile = http_override_resolver.resolve_runtime_profile(
        sqlite_session, principal_id=None, pack=pack
    )
    assert http_override_resolver.active_asr_mode(sqlite_session, principal_id=None) == "local"
    assert http_override_resolver.resolve_asr(sqlite_session, principal_id=None, pack=pack)[0] == "local-sherpa"
    assert http_profile["asr"]["provider"] == "local-sherpa"
    assert http_profile["actor"]["provider"] == "openai-compatible"

    principal = Principal(id=uuid.uuid4(), kind=PrincipalKind.ACCOUNT.value)
    sqlite_session.add(principal)
    sqlite_session.flush()
    cred_ref = "career-sim:test:gap14-asr"
    store = _InMemoryCredentialStore({cred_ref: "sk-gap14-byok-asr"})
    sqlite_session.add(
        ModelConnection(
            principal_id=principal.id,
            slot="asr",
            protocol="audio_transcriptions",
            base_url="https://api.example.com/v1",
            model_id="whisper-1",
            credential_ref=cred_ref,
            revision=1,
            test_status="connected",
        )
    )
    sqlite_session.flush()

    byok_override_resolver = ProviderResolver(
        Settings.from_env(
            {
                "PLATFORM_PROVIDER_MODE": "auto",
                "PLATFORM_PROVIDER_ASR": "local",
            }
        ),
        credential_store=store,
    )
    byok_profile = byok_override_resolver.resolve_runtime_profile(
        sqlite_session, principal_id=principal.id, pack=pack
    )
    assert byok_override_resolver.active_asr_mode(sqlite_session, principal_id=principal.id) == "local"
    assert (
        byok_override_resolver.resolve_asr(sqlite_session, principal_id=principal.id, pack=pack)[0]
        == "local-sherpa"
    )
    assert byok_profile["asr"]["provider"] == "local-sherpa"


def test_is_snapshot_profile_valid_accepts_auto_local_and_mock_asr_overrides(
    sqlite_session, pack
) -> None:
    """GAP-16 回归：mode=auto + asr=local/mock（无 BYOK/HTTP）产出的 profile 必须通过校验。"""
    local_resolver = ProviderResolver(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto", "PLATFORM_PROVIDER_ASR": "local"})
    )
    local_profile = local_resolver.resolve_runtime_profile(
        sqlite_session, principal_id=None, pack=pack
    )
    assert local_profile["asr"]["provider"] == "local-sherpa"
    assert "source" not in local_profile
    assert is_snapshot_profile_valid(local_profile, pack.provider_profile) is True

    mock_resolver = ProviderResolver(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto", "PLATFORM_PROVIDER_ASR": "mock"})
    )
    mock_profile = mock_resolver.resolve_runtime_profile(
        sqlite_session, principal_id=None, pack=pack
    )
    assert mock_profile["asr"]["provider"] == "mock"
    assert is_snapshot_profile_valid(mock_profile, pack.provider_profile) is True

    # 若发布包原本配置了非 mock ASR，显式 PLATFORM_PROVIDER_ASR=mock 也应输出 mock 并通过校验。
    custom_pack_profile = {
        **pack.provider_profile,
        "asr": {**pack.provider_profile["asr"], "provider": "local-sherpa"},
    }
    mock_override_profile = {
        **custom_pack_profile,
        "asr": {**custom_pack_profile["asr"], "provider": "mock"},
    }
    assert is_snapshot_profile_valid(mock_override_profile, custom_pack_profile) is True


def test_is_snapshot_profile_valid_rejects_drift_and_invalid_structures(pack) -> None:
    """GAP-16 负向校验：judge/actor/元数据漂移或结构缺失时仍必须拒绝。"""
    pack_profile = dict(pack.provider_profile)
    local_asr_profile = {
        **pack_profile,
        "asr": {**pack_profile["asr"], "provider": "local-sherpa", "modelId": "sensevoice-small"},
    }

    assert is_snapshot_profile_valid({}, pack_profile) is False
    assert is_snapshot_profile_valid(local_asr_profile, {}) is False

    mutated_judge = {
        **local_asr_profile,
        "judge": {**local_asr_profile["judge"], "modelId": "tampered-judge"},
    }
    assert is_snapshot_profile_valid(mutated_judge, pack_profile) is False

    mutated_actor = {
        **local_asr_profile,
        "actor": {**local_asr_profile["actor"], "modelId": "tampered-actor"},
    }
    assert is_snapshot_profile_valid(mutated_actor, pack_profile) is False

    mutated_status = {**local_asr_profile, "status": "validated"}
    assert is_snapshot_profile_valid(mutated_status, pack_profile) is False

    disallowed_asr = {
        **pack_profile,
        "asr": {**pack_profile["asr"], "provider": "openai-compatible"},
    }
    assert is_snapshot_profile_valid(disallowed_asr, pack_profile) is False

    # dispatched_profile 发生任何漂移（包括 asr）都必须拒绝
    assert (
        is_snapshot_profile_valid(
            local_asr_profile,
            pack_profile,
            dispatched_profile=pack_profile,
        )
        is False
    )

    # 缺少预期 actor/judge 结构的 pack_profile 不接受 ASR 覆盖，仍要求严格相等
    malformed_pack = {"profileId": "broken", "status": "simulated"}
    assert is_snapshot_profile_valid(local_asr_profile, malformed_pack) is False
