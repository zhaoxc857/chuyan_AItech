"""运行时供应商解析器（按主体 BYOK 多槽位配置 / 环境 HTTP / Mock 回退解析）。"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from career_sim.config import Settings
from career_sim.content.pack import ReleasePack
from career_sim.domain.models import ModelConnection
from career_sim.providers.base import (
    ActorProvider,
    AsrProvider,
    JudgeProvider,
    ProviderError,
    ProviderErrorKind,
    ProviderUnavailable,
    TtsProvider,
)
from career_sim.providers.credentials import (
    CredentialError,
    CredentialStore,
    WindowsCredentialStore,
)
from career_sim.providers.demo import DEMO_MODEL
from career_sim.providers.faults import FaultSpec
from career_sim.providers.local_asr import LocalAsrProvider
from career_sim.providers.mock import MockActorProvider, MockAsrProvider, MockJudgeProvider
from career_sim.providers.openai_compatible import (
    OpenAIActorProvider,
    OpenAIAsrProvider,
    OpenAIJudgeProvider,
)
from career_sim.providers.tts import (
    MockTtsProvider,
    UnavailableTtsProvider,
    WindowsLocalTtsProvider,
    parse_env_tts_faults,
)


class ProviderProfileDriftError(ProviderError):
    """冻结快照对应的运行时 BYOK 配置已变更或凭据不可读，拒绝继续评分/写回。"""

    def __init__(self, message: str = "供应商配置已变化，已停止当前任务。") -> None:
        super().__init__(
            message,
            kind=ProviderErrorKind.UNAVAILABLE,
            retryable=False,
            detail="provider_profile_mismatch",
        )


class ProviderResolver:
    """按 ``(settings, principal_id, frozen_profile)`` 动态解析 Actor / Judge / ASR 适配器。"""

    def __init__(
        self,
        settings: Settings,
        *,
        credential_store: CredentialStore | None = None,
        audio_loader: Callable[[str], bytes] | None = None,
        faults: Iterable[FaultSpec | str] | None = None,
        overrides: dict[str, Any] | None = None,
    ) -> None:
        self.settings = settings
        self.credential_store: CredentialStore = credential_store or WindowsCredentialStore()
        self.audio_loader = audio_loader
        self._overrides = dict(overrides or {})
        fault_list = list(faults or [])
        self._mock_actor: ActorProvider = self._overrides.get("actor") or MockActorProvider(
            faults=fault_list, record_calls=(settings.provider_mode == "mock")
        )
        self._mock_judge: JudgeProvider = self._overrides.get("judge") or MockJudgeProvider(
            faults=fault_list
        )
        self._mock_asr: AsrProvider = self._overrides.get("asr") or MockAsrProvider(
            faults=fault_list
        )
        self._local_asr: LocalAsrProvider = LocalAsrProvider(
            audio_loader=self.audio_loader,
            model_dir=settings.asr_model_dir,
            auto_download=settings.asr_auto_download,
            num_threads=settings.asr_num_threads,
            language=settings.asr_language,
        )
        tts_faults: list[FaultSpec | str] = [
            *parse_env_tts_faults(settings.mock_tts_fault),
            *fault_list,
        ]
        self._mock_tts: TtsProvider = self._overrides.get("tts") or MockTtsProvider(
            faults=tts_faults
        )
        self._local_tts: WindowsLocalTtsProvider = WindowsLocalTtsProvider(
            timeout_ms=settings.tts_timeout_ms
        )
        self._unavailable_tts: UnavailableTtsProvider = UnavailableTtsProvider()

    @property
    def allow_local(self) -> bool:
        return bool(self.settings.is_local and self.settings.allow_local_provider_urls)

    def _byok_slot(
        self, session: Session, principal_id: uuid.UUID, slot: str
    ) -> tuple[ModelConnection, str] | None:
        row = session.execute(
            select(ModelConnection).where(
                ModelConnection.principal_id == principal_id,
                ModelConnection.slot == slot,
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        try:
            secret = self.credential_store.read(row.credential_ref)
        except CredentialError:
            raise ProviderUnavailable("系统凭据存储不可用", detail="credential_store_error") from None
        if not secret:
            return None
        return row, secret

    def resolve_runtime_profile(
        self,
        session: Session | None,
        *,
        principal_id: uuid.UUID | None,
        pack: ReleasePack,
        require_asr: bool = False,
    ) -> dict[str, Any]:
        mode = (self.settings.provider_mode or "mock").lower()
        if mode == "mock":
            return dict(pack.provider_profile)
        if mode == "http" and not self.settings.provider_http_base_url:
            raise RuntimeError(
                "PLATFORM_PROVIDER_MODE=http 未配置 PLATFORM_PROVIDER_HTTP_BASE_URL 或 PLATFORM_OPENAI_BASE_URL。"
            )
        if mode not in {"mock", "byok", "http", "auto"}:
            raise RuntimeError(f"不支持的 PLATFORM_PROVIDER_MODE={mode}")

        pack_slots = {
            "actor": dict(pack.actor_config),
            "judge": dict(pack.judge_config),
            "asr": dict(pack.asr_config),
        }
        asr_pref = (self.settings.provider_asr or "auto").lower()
        resolved_slots: dict[str, dict[str, Any]] = {}
        any_byok = False
        any_http = False

        for slot in ("actor", "judge", "asr"):
            base_cfg = pack_slots[slot]
            if slot == "asr" and asr_pref == "mock":
                resolved_slots[slot] = {**base_cfg, "provider": "mock"}
                continue
            if slot == "asr" and asr_pref == "local":
                resolved_slots[slot] = {
                    **base_cfg,
                    "provider": "local-sherpa",
                    "modelId": self._local_asr.model_id,
                    "timeoutMs": int(base_cfg.get("timeoutMs", 15000)),
                }
                continue
            byok = (
                self._byok_slot(session, principal_id, slot)
                if mode in {"byok", "auto"} and session is not None and principal_id is not None
                else None
            )
            if byok is not None:
                row, _secret = byok
                any_byok = True
                resolved_slots[slot] = {
                    **base_cfg,
                    "provider": "openai-compatible",
                    "modelId": row.model_id,
                    "baseUrl": row.base_url,
                    "connectionId": str(row.id),
                }
            elif mode in {"http", "auto"} and self.settings.provider_http_base_url:
                any_http = True
                model_override = getattr(self.settings, f"provider_{slot}_model", "") or ""
                resolved_slots[slot] = {
                    **base_cfg,
                    "provider": "openai-compatible",
                    "modelId": model_override or str(base_cfg.get("modelId", "")),
                    "baseUrl": self.settings.provider_http_base_url,
                }
            elif mode == "byok" and (slot in {"actor", "judge"} or require_asr):
                raise ProviderUnavailable(
                    f"请先在账号设置中配置 {slot} 模型连接与 API Key。",
                    detail=f"missing_byok_slot:{slot}",
                )
            elif slot == "asr" and mode == "auto":
                resolved_slots[slot] = {
                    **base_cfg,
                    "provider": "local-sherpa",
                    "modelId": self._local_asr.model_id,
                    "timeoutMs": int(base_cfg.get("timeoutMs", 15000)),
                }
            else:
                resolved_slots[slot] = base_cfg

        simulated = resolved_slots["judge"].get("provider") == "mock"
        if simulated and mode == "auto":
            resolved_slots["judge"] = {**resolved_slots["judge"], "modelId": DEMO_MODEL}
        if not any_byok and not any_http:
            profile = dict(pack.provider_profile)
            profile.update(resolved_slots)
            return profile

        source = "byok" if any_byok else "http"
        return {
            "profileId": "mock-poc-01" if simulated else f"{source}-openai-compatible",
            "status": "simulated" if simulated else "approved",
            "source": source,
            "actor": resolved_slots["actor"],
            "judge": resolved_slots["judge"],
            "asr": resolved_slots["asr"],
        }

    def _slot_credentials(
        self,
        session: Session | None,
        *,
        principal_id: uuid.UUID | None,
        slot: str,
        slot_cfg: dict[str, Any],
        source: str | None,
        strict_frozen: bool,
    ) -> tuple[str, str, str]:
        is_byok_slot = bool(slot_cfg.get("connectionId")) or (
            source == "byok"
            and not (
                (self.settings.provider_mode or "").lower() == "auto"
                and self.settings.provider_http_base_url
                and slot_cfg.get("baseUrl") == self.settings.provider_http_base_url
            )
        )
        if is_byok_slot:
            if session is None or principal_id is None:
                raise ProviderProfileDriftError("缺少主体会话，无法校验 BYOK 配置。")
            row = session.execute(
                select(ModelConnection).where(
                    ModelConnection.principal_id == principal_id,
                    ModelConnection.slot == slot,
                )
            ).scalar_one_or_none()
            if row is None:
                if strict_frozen:
                    raise ProviderProfileDriftError(f"BYOK {slot} 连接已删除。")
                raise ProviderUnavailable(f"请先配置 {slot} 模型连接。", detail=f"missing_byok_slot:{slot}")
            if strict_frozen and (
                row.base_url != slot_cfg.get("baseUrl") or row.model_id != slot_cfg.get("modelId")
            ):
                raise ProviderProfileDriftError(f"BYOK {slot} 连接配置已在提交后发生变化。")
            try:
                secret = self.credential_store.read(row.credential_ref)
            except CredentialError:
                raise ProviderUnavailable("系统凭据存储不可用", detail="credential_store_error") from None
            if not secret:
                if strict_frozen:
                    raise ProviderProfileDriftError(f"BYOK {slot} 凭据已被移除。")
                raise ProviderUnavailable(f"请重新保存 {slot} API Key。", detail=f"missing_byok_key:{slot}")
            return row.base_url, row.model_id, secret

        base_url = str(slot_cfg.get("baseUrl") or self.settings.provider_http_base_url or "")
        model_id = str(slot_cfg.get("modelId") or getattr(self.settings, f"provider_{slot}_model") or "")
        api_key = self.settings.provider_http_api_key or "sk-local-stub"
        if not base_url:
            raise ProviderUnavailable(f"未配置 {slot} 服务地址", detail=f"missing_base_url:{slot}")
        return base_url, model_id, api_key

    def resolve_actor(
        self,
        session: Session | None,
        *,
        principal_id: uuid.UUID | None,
        pack: ReleasePack,
        profile: dict[str, Any] | None = None,
    ) -> tuple[str, ActorProvider, dict[str, Any]]:
        effective = profile if profile is not None else self.resolve_runtime_profile(
            session, principal_id=principal_id, pack=pack
        )
        actor_cfg = dict(effective.get("actor") or pack.actor_config)
        provider_name = str(actor_cfg.get("provider", "mock"))
        if "actor" in self._overrides:
            return provider_name, self._overrides["actor"], actor_cfg
        if provider_name == "mock":
            return "mock", self._mock_actor, actor_cfg
        base_url, model_id, api_key = self._slot_credentials(
            session,
            principal_id=principal_id,
            slot="actor",
            slot_cfg=actor_cfg,
            source=effective.get("source"),
            strict_frozen=False,
        )
        provider = OpenAIActorProvider(
            base_url=base_url,
            model_id=model_id,
            api_key=api_key,
            allow_local=self.allow_local,
            timeout_ms=int(actor_cfg.get("timeoutMs", 8000)),
        )
        return provider_name, provider, actor_cfg

    def resolve_judge(
        self,
        session: Session | None,
        *,
        principal_id: uuid.UUID | None,
        pack: ReleasePack,
        profile: dict[str, Any] | None = None,
    ) -> tuple[str, JudgeProvider, dict[str, Any]]:
        effective = profile if profile is not None else self.resolve_runtime_profile(
            session, principal_id=principal_id, pack=pack
        )
        judge_cfg = dict(effective.get("judge") or pack.judge_config)
        provider_name = str(judge_cfg.get("provider", "mock"))
        if "judge" in self._overrides:
            return provider_name, self._overrides["judge"], judge_cfg
        if provider_name == "mock":
            return "mock", self._mock_judge, judge_cfg
        base_url, model_id, api_key = self._slot_credentials(
            session,
            principal_id=principal_id,
            slot="judge",
            slot_cfg=judge_cfg,
            source=effective.get("source"),
            strict_frozen=profile is not None,
        )
        provider = OpenAIJudgeProvider(
            base_url=base_url,
            model_id=model_id,
            api_key=api_key,
            allow_local=self.allow_local,
            timeout_ms=int(judge_cfg.get("timeoutMs", 20000)),
        )
        return provider_name, provider, judge_cfg

    def resolve_asr(
        self,
        session: Session | None,
        *,
        principal_id: uuid.UUID | None,
        pack: ReleasePack,
        profile: dict[str, Any] | None = None,
    ) -> tuple[str, AsrProvider, dict[str, Any]]:
        mode = (self.settings.provider_mode or "mock").lower()
        asr_pref = (self.settings.provider_asr or "auto").lower()
        if profile is not None:
            asr_cfg = dict(profile.get("asr") or pack.asr_config)
            provider_name = str(asr_cfg.get("provider", "mock"))
            if "asr" in self._overrides:
                return provider_name, self._overrides["asr"], asr_cfg
            if provider_name == "mock":
                return "mock", self._mock_asr, asr_cfg
            if provider_name == "local-sherpa":
                return "local-sherpa", self._local_asr, asr_cfg
            base_url, model_id, api_key = self._slot_credentials(
                session,
                principal_id=principal_id,
                slot="asr",
                slot_cfg=asr_cfg,
                source=profile.get("source"),
                strict_frozen=False,
            )
            provider = OpenAIAsrProvider(
                base_url=base_url,
                model_id=model_id,
                api_key=api_key,
                audio_loader=self.audio_loader,
                allow_local=self.allow_local,
                timeout_ms=int(asr_cfg.get("timeoutMs", 15000)),
            )
            return provider_name, provider, asr_cfg

        if mode == "http" and not self.settings.provider_http_base_url:
            raise RuntimeError(
                "PLATFORM_PROVIDER_MODE=http 未配置 PLATFORM_PROVIDER_HTTP_BASE_URL 或 PLATFORM_OPENAI_BASE_URL。"
            )
        if mode not in {"mock", "byok", "http", "auto"}:
            raise RuntimeError(f"不支持的 PLATFORM_PROVIDER_MODE={mode}")

        base_cfg = dict(pack.asr_config)
        override = self._overrides.get("asr")

        if mode == "mock" or asr_pref == "mock":
            return "mock", override or self._mock_asr, base_cfg

        if asr_pref == "local":
            local_cfg = {
                **base_cfg,
                "provider": "local-sherpa",
                "modelId": self._local_asr.model_id,
                "timeoutMs": int(base_cfg.get("timeoutMs", 15000)),
            }
            return "local-sherpa", override or self._local_asr, local_cfg

        byok = (
            self._byok_slot(session, principal_id, "asr")
            if mode in {"byok", "auto"} and session is not None and principal_id is not None
            else None
        )
        if byok is not None:
            row, secret = byok
            byok_cfg = {
                **base_cfg,
                "provider": "openai-compatible",
                "modelId": row.model_id,
                "baseUrl": row.base_url,
                "connectionId": str(row.id),
            }
            if override is not None:
                return "openai-compatible", override, byok_cfg
            provider = OpenAIAsrProvider(
                base_url=row.base_url,
                model_id=row.model_id,
                api_key=secret,
                audio_loader=self.audio_loader,
                allow_local=self.allow_local,
                timeout_ms=int(byok_cfg.get("timeoutMs", 15000)),
            )
            return "openai-compatible", provider, byok_cfg

        if mode in {"http", "auto"} and self.settings.provider_http_base_url:
            http_cfg = {
                **base_cfg,
                "provider": "openai-compatible",
                "modelId": self.settings.provider_asr_model or str(base_cfg.get("modelId", "")),
                "baseUrl": self.settings.provider_http_base_url,
            }
            if override is not None:
                return "openai-compatible", override, http_cfg
            provider = OpenAIAsrProvider(
                base_url=self.settings.provider_http_base_url,
                model_id=str(http_cfg["modelId"]),
                api_key=self.settings.provider_http_api_key or "sk-local-stub",
                audio_loader=self.audio_loader,
                allow_local=self.allow_local,
                timeout_ms=int(http_cfg.get("timeoutMs", 15000)),
            )
            return "openai-compatible", provider, http_cfg

        if mode == "byok":
            if override is not None:
                return "openai-compatible", override, base_cfg
            raise ProviderUnavailable(
                "请先在账号设置中配置 asr 模型连接与 API Key。",
                detail="missing_byok_slot:asr",
            )

        local_cfg = {
            **base_cfg,
            "provider": "local-sherpa",
            "modelId": self._local_asr.model_id,
            "timeoutMs": int(base_cfg.get("timeoutMs", 15000)),
        }
        return "local-sherpa", override or self._local_asr, local_cfg

    def resolve_tts(self) -> tuple[str, TtsProvider]:
        if "tts" in self._overrides:
            override = self._overrides["tts"]
            return str(getattr(override, "provider_id", "override")), override
        mode = (self.settings.provider_mode or "mock").lower()
        tts_pref = (self.settings.provider_tts or "auto").lower()
        if tts_pref == "unavailable":
            return "unavailable", self._unavailable_tts
        if mode == "mock" or tts_pref == "mock":
            return "mock", self._mock_tts
        return "local-windows", self._local_tts

    def active_asr_mode(
        self, session: Session | None, *, principal_id: uuid.UUID | None
    ) -> str:
        mode = (self.settings.provider_mode or "mock").lower()
        asr_pref = (self.settings.provider_asr or "auto").lower()
        if mode == "mock" or asr_pref == "mock":
            return "mock"
        if asr_pref == "local":
            return "local"
        if mode in {"byok", "auto"} and session is not None and principal_id is not None:
            try:
                if self._byok_slot(session, principal_id, "asr") is not None:
                    return "byok"
            except ProviderUnavailable:
                row = session.execute(
                    select(ModelConnection).where(
                        ModelConnection.principal_id == principal_id,
                        ModelConnection.slot == "asr",
                    )
                ).scalar_one_or_none()
                if row is not None:
                    return "byok"
        if mode in {"http", "auto"} and self.settings.provider_http_base_url:
            return "http"
        if mode == "byok":
            return "byok"
        return "local"

    def asr_requires_egress_consent(
        self, session: Session | None, *, principal_id: uuid.UUID | None
    ) -> bool:
        return self.active_asr_mode(session, principal_id=principal_id) in {"byok", "http"}

    def voice_capabilities(
        self, session: Session | None, *, principal_id: uuid.UUID | None
    ) -> dict[str, Any]:
        ready, err = self._local_asr.is_model_ready()
        active_mode = self.active_asr_mode(session, principal_id=principal_id)
        tts_name, _ = self.resolve_tts()
        local_tts_name = "mock" if tts_name == "mock" else "local-windows"
        if tts_name == "unavailable":
            local_tts_available = False
        elif local_tts_name == "mock":
            local_tts_available = True
        else:
            local_tts_available = self._local_tts.is_available()
        return {
            "local_asr_available": not (err or "").startswith("sherpa_onnx_missing"),
            "local_asr_ready": ready,
            "local_asr_provider": "mock" if active_mode == "mock" else self._local_asr.provider_id,
            "local_asr_error": err,
            "active_asr_mode": active_mode,
            "asr_requires_egress_consent": active_mode in {"byok", "http"},
            "local_tts_available": local_tts_available,
            "local_tts_provider": local_tts_name,
        }


__all__ = ["ProviderProfileDriftError", "ProviderResolver"]
