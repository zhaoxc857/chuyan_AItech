"""运行时供应商解析器（按主体 BYOK 多槽位配置 / 环境 HTTP / Mock 回退解析）。"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from career_sim.config import Settings
from career_sim.content.pack import ReleasePack
from career_sim.domain.actor_output import public_actor_model_id
from career_sim.domain.cloud_claims import CLAIM_CHECK
from career_sim.domain.models import ModelConnection
from career_sim.providers import chatgpt_login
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
    CLOUD_REVIEW_PROTOCOL,
    DEEPSEEK_JSON,
    LOCAL_REVIEW_FORMAT,
    ChatGPTActorProvider,
    ChatGPTJudgeProvider,
    OpenAIActorProvider,
    OpenAIAsrProvider,
    OpenAIJudgeProvider,
    ProviderTestError,
    deepseek_chat,
    local_qwen35,
    normalize_base_url,
)
from career_sim.providers.profiles import (
    REVIEW_PROTOCOL_CHANGED,
    provider_profile_digest,
    review_protocol_supported,
    uses_cloud_review,
)
from career_sim.providers.tts import (
    MockTtsProvider,
    UnavailableTtsProvider,
    WindowsLocalTtsProvider,
    parse_env_tts_faults,
)
from career_sim.usecases.byok import connection_test_status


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
            if slot in ("actor", "judge"):
                raise ProviderUnavailable("已保存的模型密钥不可用，请在账号页重新保存。", retryable=False)
            return None
        return row, secret

    def _plan(
        self, principal_id: uuid.UUID | None, *, include_registration: bool = False,
    ) -> dict[str, str] | None:
        if (principal_id is None or not self.settings.is_local
                or self.settings.provider_mode.lower() not in {"auto", "byok"}):
            return None
        state = chatgpt_login.status(principal_id)
        if not state["available"] and state.get("error"):
            raise ProviderUnavailable("无法读取 ChatGPT 连接，请检查账号设置。")
        if state.get("pending"):
            raise ProviderUnavailable("ChatGPT 账号正在切换，请登录完成后重新确认。", retryable=False)
        if not state["enabled"]:
            return None
        if not (state["available"] and state["connected"] and state["sharing"]
                and state["modelId"] and state["connectionId"]
                and ("models" not in state or any(
                    item.get("id") == state["modelId"] for item in state["models"]
                ))):
            raise ProviderUnavailable("ChatGPT 授权已失效，请重新登录并选择模型。")
        selected = {"provider": "chatgpt-plan", "modelId": state["modelId"],
                    "connectionId": state["connectionId"]}
        if include_registration and state.get("activeRegistrationId") and state.get("models"):
            selected["registrationId"] = state["activeRegistrationId"]
        return selected

    def _plan_token(self, principal_id: uuid.UUID | None, cfg: dict[str, Any]) -> str:
        active = self._plan(principal_id)
        if (not principal_id or not active
                or any(cfg.get(key) != value for key, value in active.items())):
            raise ProviderProfileDriftError("ChatGPT 连接或模型已变更，请检查账号设置。")
        try:
            return chatgpt_login.access_token(principal_id, active["connectionId"])
        except chatgpt_login.ChatGPTError:
            raise ProviderProfileDriftError("ChatGPT 连接不可用，请检查订阅授权。") from None

    def _text_slot(
        self, session: Session | None, principal_id: uuid.UUID | None, slot: str,
        plan: dict[str, str] | None,
    ) -> tuple[dict[str, Any], str | None]:
        """开练预览与实际派发共用选择规则。测试结果仅用于展示。"""
        mode = self.settings.provider_mode.lower()
        if plan:
            return {**plan, "timeoutMs": 45000 if slot == "actor" else 90000}, None
        if mode in {"auto", "byok"} and session is not None and principal_id is not None:
            selection = self._byok_slot(session, principal_id, slot)
            if selection is not None:
                row, _ = selection
                return {
                    "provider": "openai-compatible", "modelId": row.model_id,
                    "baseUrl": row.base_url, "connectionId": str(row.id), "revision": row.revision,
                }, connection_test_status(row)
        if mode in {"auto", "http"} and self.settings.provider_http_base_url:
            cfg = {"provider": "openai-compatible", "baseUrl": self.settings.provider_http_base_url}
            model = getattr(self.settings, f"provider_{slot}_model", "")
            if model:
                cfg["modelId"] = model
            return cfg, None
        if mode in {"auto", "mock"}:
            return {"provider": "mock"}, None
        raise ProviderUnavailable(
            f"请先在账号设置中配置 {slot} 模型连接与 API Key。", detail=f"missing_byok_slot:{slot}",
        )

    def text_plan_id(self, principal_id: uuid.UUID, profile: dict[str, Any]) -> str:
        """仅绑定文本接收方和配置版本。不要将密钥、测试结果或语音设置写入。"""
        identity: dict[str, Any] = {"principal": str(principal_id)}
        for slot in ("actor", "judge"):
            cfg = profile[slot]
            route = {"provider": cfg["provider"]}
            if cfg["provider"] in {"chatgpt-plan", "openai-compatible"}:
                route.update({k: cfg[k] for k in ("baseUrl", "modelId", "connectionId", "revision") if k in cfg})
                # 环境接口未指定模型时沿用发布包，任务库没有任务特定的默认型号。
                if not cfg.get("connectionId") and not getattr(self.settings, f"provider_{slot}_model", ""):
                    route.pop("modelId", None)
            identity[slot] = route
        return provider_profile_digest(identity).removeprefix("sha256:")

    def text_plan(self, session: Session, *, principal_id: uuid.UUID) -> dict[str, Any]:
        """只检查本机选择。不会登录、刷新令牌、请求模型或返回账号标识。"""
        preview, _ = self._text_plan(session, principal_id)
        return preview

    def _text_plan(
        self, session: Session, principal_id: uuid.UUID,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """预览与派发配置取自同一次选择，避免跨两次读取拼接不同接收方。"""
        unavailable = {"provider": "unavailable"}
        try:
            plan = self._plan(principal_id, include_registration=True)
        except ProviderUnavailable:
            return {"actor": unavailable, "judge": unavailable}, {}
        profile: dict[str, Any] = {}
        result: dict[str, Any] = {}
        for slot in ("actor", "judge"):
            try:
                cfg, tested = self._text_slot(session, principal_id, slot, plan)
                detail = {"provider": cfg["provider"]}
                if model := public_actor_model_id(cfg.get("modelId")):
                    detail["modelId"] = model
                if cfg.get("baseUrl"):
                    url = normalize_base_url(cfg["baseUrl"], allow_local=self.allow_local)
                    parts = urlsplit(url)
                    detail["serviceOrigin"] = f"{parts.scheme}://{parts.netloc}"
                    if deepseek_chat(url, cfg.get("modelId", "")):
                        detail["deepseek"] = True
                if tested:
                    detail["testStatus"] = tested
                result[slot] = detail
                profile[slot] = cfg
            except (ProviderUnavailable, ProviderTestError):
                result[slot] = unavailable
        if len(profile) == 2:
            result["planId"] = self.text_plan_id(principal_id, profile)
        return result, profile

    def text_plan_with_followup(
        self, session: Session, principal_id: uuid.UUID,
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        """同时返回公开预览与仅供内部使用的追问配置。无合格连接仍保留普通训练预览。"""
        preview, profile = self._text_plan(session, principal_id)
        actor = profile.get("actor", {})
        if (self.settings.is_local and "planId" in preview and actor.get("connectionId")
                and preview["actor"].get("modelId")):
            if actor["provider"] == "chatgpt-plan" and actor.get("registrationId"):
                return preview, actor
            if actor["provider"] == "openai-compatible" and preview["actor"].get("deepseek"):
                return preview, {**actor, "timeoutMs": 45000, "textFormat": DEEPSEEK_JSON}
        return preview, None

    def text_providers(self, session: Session, *, principal_id: uuid.UUID) -> dict[str, str]:
        preview = self.text_plan(session, principal_id=principal_id)
        return {slot: preview[slot]["provider"] for slot in ("actor", "judge")}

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
        plan = self._plan(principal_id) if session is not None else None

        for slot in ("actor", "judge", "asr"):
            base_cfg = pack_slots[slot]
            if slot in {"actor", "judge"}:
                selection, _ = self._text_slot(session, principal_id, slot, plan)
                if selection["provider"] == "openai-compatible":
                    if selection.get("connectionId"):
                        any_byok = True
                    else:
                        any_http = True
                resolved_slots[slot] = {**base_cfg, **selection}
                continue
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
            elif mode == "byok" and require_asr:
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

        for name in ("actor", "judge"):
            cfg = resolved_slots[name]
            if cfg.get("provider") != "openai-compatible":
                continue
            base_url, model_id = str(cfg.get("baseUrl", "")), str(cfg["modelId"])
            if deepseek_chat(base_url, model_id):
                cfg.update(textFormat=DEEPSEEK_JSON, timeoutMs=45000 if name == "actor" else 90000)
                if name == "judge":
                    cfg["maxOutputTokens"] = 4096
            elif local_qwen35(base_url, model_id, allow_local=self.allow_local):
                # Freeze the local inference deadline with this session, including cold model loads.
                cfg["timeoutMs"] = 45000 if name == "actor" else 90000
                if name == "judge":
                    cfg["localReviewFormat"] = LOCAL_REVIEW_FORMAT
        simulated = resolved_slots["judge"].get("provider") == "mock"
        if simulated and mode == "auto":
            resolved_slots["judge"] = {**resolved_slots["judge"], "modelId": DEMO_MODEL}
        if not any_byok and not any_http and not plan:
            profile = dict(pack.provider_profile)
            profile.update(resolved_slots)
            return profile

        source = "chatgpt-plan" if plan else ("byok" if any_byok else "http")
        profile_id = source if plan else ("mock-poc-01" if simulated else f"{source}-openai-compatible")
        if resolved_slots["judge"].get("localReviewFormat") == LOCAL_REVIEW_FORMAT:
            profile_id += f"-{LOCAL_REVIEW_FORMAT}"
        elif resolved_slots["judge"].get("textFormat") == DEEPSEEK_JSON:
            profile_id = f"{source}-{DEEPSEEK_JSON}"
        if plan or resolved_slots["judge"].get("textFormat") == DEEPSEEK_JSON:
            resolved_slots["judge"]["claimCheck"] = CLAIM_CHECK
            profile_id += f"-{CLAIM_CHECK}"
        if uses_cloud_review(resolved_slots["judge"]):
            resolved_slots["judge"]["reviewProtocol"] = CLOUD_REVIEW_PROTOCOL
            profile_id += f"-{CLOUD_REVIEW_PROTOCOL}"
        return {
            "profileId": profile_id,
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
                or ("connectionId" in slot_cfg and str(row.id) != slot_cfg["connectionId"])
                or ("revision" in slot_cfg and row.revision != slot_cfg["revision"])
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
        provider = self.connected_actor(
            session, principal_id=principal_id, actor_cfg=actor_cfg, source=effective.get("source"),
            strict_frozen=profile is not None,
        )
        return provider_name, provider, actor_cfg

    def connected_actor(
        self, session: Session | None, *, principal_id: uuid.UUID | None,
        actor_cfg: dict[str, Any], source: str | None = None, strict_frozen: bool = True,
    ) -> OpenAIActorProvider:
        if actor_cfg["provider"] == "chatgpt-plan":
            return ChatGPTActorProvider(
                model_id=actor_cfg["modelId"],
                token=self._plan_token(principal_id, actor_cfg),
                timeout_ms=int(actor_cfg["timeoutMs"]),
            )
        base_url, model_id, api_key = self._slot_credentials(
            session,
            principal_id=principal_id,
            slot="actor",
            slot_cfg=actor_cfg,
            source=source,
            strict_frozen=strict_frozen,
        )
        return OpenAIActorProvider(
            base_url=base_url,
            model_id=model_id,
            api_key=api_key,
            allow_local=self.allow_local,
            timeout_ms=int(actor_cfg.get("timeoutMs", 8000)),
            deepseek_json=actor_cfg.get("textFormat") == DEEPSEEK_JSON,
        )

    def rewrite_config(
        self, session: Session, *, principal_id: uuid.UUID, pack: ReleasePack,
    ) -> dict[str, Any]:
        """只读取本人选择的套餐或评审槽位。预览不刷新令牌，不触发其他槽位或环境回退。"""
        if self.settings.is_local and self.settings.provider_mode.lower() in {"auto", "byok"}:
            plan = self._plan(principal_id)
            if plan:
                state = chatgpt_login.status(principal_id)
                if (
                    state.get("pending") or not state.get("enabled")
                    or not state.get("activeRegistrationId")
                    or state.get("connectionId") != plan["connectionId"]
                    or state.get("modelId") != plan["modelId"]
                    or not any(m.get("id") == plan["modelId"] for m in state.get("models", []))
                ):
                    raise ProviderUnavailable("请确认当前 ChatGPT 账号和模型。")
                return {
                    **pack.judge_config, **plan, "timeoutMs": 90000,
                    "registrationId": state["activeRegistrationId"], "claimCheck": CLAIM_CHECK,
                    "reviewProtocol": CLOUD_REVIEW_PROTOCOL,
                }
            selected = self._byok_slot(session, principal_id, "judge")
            if selected:
                row, _secret = selected
                try:
                    base_url = normalize_base_url(row.base_url, allow_local=self.allow_local)
                except ProviderTestError:
                    raise ProviderUnavailable("请检查当前评审模型的服务地址。") from None
                return {
                    **pack.judge_config, "provider": "openai-compatible", "modelId": row.model_id,
                    "baseUrl": base_url, "connectionId": str(row.id), "revision": row.revision,
                    **({"timeoutMs": 90000, "textFormat": DEEPSEEK_JSON, "maxOutputTokens": 4096, "claimCheck": CLAIM_CHECK}
                       if deepseek_chat(base_url, row.model_id) else {}),
                    **({"timeoutMs": 90000, "localReviewFormat": LOCAL_REVIEW_FORMAT}
                       if local_qwen35(base_url, row.model_id, allow_local=self.allow_local)
                       else {"reviewProtocol": CLOUD_REVIEW_PROTOCOL}),
                }
        raise ProviderUnavailable("请先选择个人评审模型。")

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
        if not review_protocol_supported(effective):
            raise ProviderProfileDriftError(REVIEW_PROTOCOL_CHANGED)
        provider_name = str(judge_cfg.get("provider", "mock"))
        if "judge" in self._overrides:
            return provider_name, self._overrides["judge"], judge_cfg
        if provider_name == "mock":
            return "mock", self._mock_judge, judge_cfg
        if provider_name == "chatgpt-plan":
            return provider_name, ChatGPTJudgeProvider(
                model_id=judge_cfg["modelId"],
                token=self._plan_token(principal_id, judge_cfg),
                timeout_ms=int(judge_cfg["timeoutMs"]),
                check_claims=judge_cfg.get("claimCheck") == CLAIM_CHECK,
            ), judge_cfg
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
            local_review_format=judge_cfg.get("localReviewFormat"),
            deepseek_json=judge_cfg.get("textFormat") == DEEPSEEK_JSON,
            check_claims=judge_cfg.get("claimCheck") == CLAIM_CHECK,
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

    def local_preview_provider(
        self, session: Session, *, principal_id: uuid.UUID
    ) -> LocalAsrProvider:
        """预览仅复用内置的本机实例，不构造外部识别器，也不使用测试或演示替代。"""
        if "asr" in self._overrides or self.active_asr_mode(session, principal_id=principal_id) != "local":
            raise ProviderUnavailable("当前未启用本机语音识别。", retryable=False)
        return self._local_asr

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
