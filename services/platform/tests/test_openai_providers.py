"""OpenAI 兼容适配器与 ProviderResolver 离线/本地桩服务测试。"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import uuid
import wave
from pathlib import Path

import pytest

from career_sim.config import Settings
from career_sim.domain.actor_output import validate_actor_output
from career_sim.domain.evidence import verify_judge_criteria
from career_sim.domain.models import ModelConnection, Principal, PrincipalKind
from career_sim.enums import TurnFailureCode
from career_sim.providers.base import (
    ActorRequest,
    AsrRequest,
    AsrUnrecognized,
    ConfirmedAnswer,
    JudgeConfig,
    JudgeRequest,
    ProviderError,
    ProviderInvalidOutput,
    ProviderTimeout,
    ProviderUnavailable,
)
from career_sim.providers.credentials import CredentialError
from career_sim.providers.openai_compatible import (
    OpenAIActorProvider,
    OpenAIAsrProvider,
    OpenAIConnectionTester,
    OpenAIJudgeProvider,
    ProviderTestError,
    normalize_base_url,
)
from career_sim.providers.registry import build_providers
from career_sim.providers.resolver import ProviderProfileDriftError, ProviderResolver
from career_sim.usecases.release_content import answer_index

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_stub_server():
    stub_path = REPO_ROOT / "qa" / "e2e_suite" / "stubs" / "openai_stub.py"
    spec = importlib.util.spec_from_file_location("qa_openai_stub", stub_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.OpenAIStubServer


OpenAIStubServer = _load_stub_server()


class MemoryCredentials:
    available = True

    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def write(self, reference: str, secret: str) -> None:
        self.values[reference] = secret

    def read(self, reference: str) -> str | None:
        return self.values.get(reference)

    def delete(self, reference: str) -> None:
        self.values.pop(reference, None)


def _silent_wav() -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 3200)
    return buf.getvalue()


def _actor_request(*, probe_candidates: tuple[str, ...] = ("probe.schedule.confirm",)) -> ActorRequest:
    return ActorRequest(
        request_key="req-actor-001",
        phase_code="impact_ack",
        phase_name="告知影响",
        phase_objective="确认交付延迟影响",
        role_name="王经理",
        role_identity="甲方采购负责人",
        role_stance="关注本周四验收节点",
        role_knowledge_boundary="仅了解合同约定时间",
        role_emotion_tone="谨慎",
        allowed_facts=("预计晚两天交付",),
        prewritten_text="请说明具体影响与备选方案。",
        confirmed_answers=("王经理，预计晚两天。", "核心流程可以先交付。"),
        probe_candidates=probe_candidates,
        probe_text="请确认核心流程最晚何时可以交付？" if probe_candidates else None,
        closing=not probe_candidates,
        max_reply_chars=300,
        model_id="stub-actor",
        temperature=0.4,
        max_output_tokens=400,
        timeout_ms=3000,
    )


def _judge_request(*, model_id: str = "stub-judge") -> JudgeRequest:
    text = "我理解周四验收重要，因此核心流程周四前先交付，其余接口周五补齐并由我每天同步进度。"
    return JudgeRequest(
        request_key="req-judge-001",
        snapshot_id=str(uuid.uuid4()),
        scenario_stable_key="c01",
        scenario_title="交付延迟沟通",
        scenario_goal="说明延迟并给出补救方案",
        public_constraints=("不得隐瞒真实风险",),
        issued_criteria=("D1.1", "D2.2"),
        approved_reference_facts=("核心流程需先确认截止时间",),
        confirmed_answers=(
            ConfirmedAnswer(
                utterance_id="answer-01",
                turn_ordinal=1,
                text=text,
                segments=(("s1", text),),
            ),
        ),
        judge=JudgeConfig(
            provider="openai-compatible",
            model_id=model_id,
            temperature=0.2,
            max_output_tokens=2048,
            timeout_ms=3000,
        ),
    )


def test_normalize_base_url_allow_local_and_ssrf_boundaries():
    assert normalize_base_url("http://127.0.0.1:8080/v1/", allow_local=True) == "http://127.0.0.1:8080/v1"
    assert normalize_base_url("http://localhost:9000/v1", allow_local=True) == "http://localhost:9000/v1"
    assert normalize_base_url("http://[::1]:8000/v1", allow_local=True) == "http://[::1]:8000/v1"

    with pytest.raises(ProviderTestError):
        normalize_base_url("http://127.0.0.1:8080/v1", allow_local=False)

    for blocked in (
        "http://10.0.0.1/v1",
        "http://169.254.169.254/v1",
        "http://192.168.1.1/v1",
        "http://evil.com/v1",
        "https://10.0.0.1/v1",
        "http://127.0.0.1:8080/v1/chat/completions",
    ):
        with pytest.raises(ProviderTestError):
            normalize_base_url(blocked, allow_local=True)


def test_connection_tester_against_local_stub():
    with OpenAIStubServer() as stub:
        tester = OpenAIConnectionTester(allow_local=True)
        chat_res = tester.test(
            base_url=stub.base_url,
            model_id="stub-actor",
            api_key="sk-test-local-stub",
            protocol="chat_completions",
        )
        assert chat_res["status"] == "connected"
        assert chat_res["modelId"] == "stub-actor"

        asr_res = tester.test(
            base_url=stub.base_url,
            model_id="stub-asr",
            api_key="sk-test-local-stub",
            protocol="audio_transcriptions",
        )
        assert asr_res["status"] == "connected"
        assert asr_res["modelId"] == "stub-asr"

        stub.set_probe_mode("auth_failed")
        with pytest.raises(ProviderTestError) as exc:
            tester.test(base_url=stub.base_url, model_id="stub-actor", api_key="sk-bad")
        assert exc.value.code == "auth_failed"


def test_openai_actor_provider_happy_and_fault_paths():
    with OpenAIStubServer() as stub:
        provider = OpenAIActorProvider(
            base_url=stub.base_url,
            model_id="stub-actor",
            api_key="sk-stub-actor",
            allow_local=True,
            timeout_ms=500,
        )
        req = _actor_request()
        reply = provider.generate(req)
        assert req.probe_text and req.probe_text in reply.reply
        assert reply.suggested_probe_key == "probe.schedule.confirm"
        closing = provider.generate(_actor_request(probe_candidates=()))
        assert closing.suggested_probe_key is None
        assert closing.reply and req.probe_text not in closing.reply
        check = validate_actor_output(
            reply.reply,
            reply.suggested_probe_key,
            probe_candidates=req.probe_candidates,
            max_reply_chars=req.max_reply_chars,
            hidden_texts=("ref.remedy-completeness",),
            forbidden=(),
        )
        assert check.ok

        # 上下文裁剪：max_history_turns=2 只保留最近两条作答
        bounded_provider = OpenAIActorProvider(
            base_url=stub.base_url,
            model_id="stub-actor",
            api_key="sk-stub-actor",
            allow_local=True,
            max_history_turns=2,
        )
        long_req = ActorRequest(
            **{
                **req.__dict__,
                "confirmed_answers": ("old-answer-0", "recent-1", "recent-2"),
            }
        )
        bounded_provider.generate(long_req)
        last_user = json.loads(stub.requests[-1].json_body["messages"][1]["content"])
        assert last_user["confirmedAnswers"] == ["recent-1", "recent-2"]

        stub.set_actor_mode("invalid_json")
        with pytest.raises(ProviderInvalidOutput):
            provider.generate(req)

        stub.set_actor_mode("timeout", delay_sec=1.0)
        with pytest.raises(ProviderTimeout) as actor_timeout:
            provider.generate(req)
        assert actor_timeout.value.failure_code == TurnFailureCode.PROVIDER_TIMEOUT

        for http_err in ("http_429", "http_500"):
            stub.set_actor_mode(http_err)
            with pytest.raises(ProviderUnavailable):
                provider.generate(req)

        for domain_fault in (
            "empty_reply",
            "over_length",
            "markdown_markup",
            "bad_probe_key",
            "leak_hidden_ref",
        ):
            stub.set_actor_mode(domain_fault)
            bad_reply = provider.generate(req)
            bad_check = validate_actor_output(
                bad_reply.reply,
                bad_reply.suggested_probe_key,
                probe_candidates=req.probe_candidates,
                max_reply_chars=req.max_reply_chars,
                hidden_texts=("ref.remedy-completeness",),
                forbidden=(),
            )
            assert not bad_check.ok


def test_external_actor_and_judge_mask_contacts_without_breaking_evidence():
    from dataclasses import replace

    text = "我将发送确认单至 test@example.org，并致电 13812345678 核实。"
    with OpenAIStubServer() as stub:
        actor = OpenAIActorProvider(
            base_url=stub.base_url, model_id="stub-actor", api_key="sk-stub-actor",
            allow_local=True, timeout_ms=1500,
        )
        actor.generate(replace(_actor_request(), confirmed_answers=(text,)))
        judge = OpenAIJudgeProvider(
            base_url=stub.base_url, model_id="stub-judge", api_key="sk-stub-judge",
            allow_local=True, timeout_ms=1500,
        )
        answer = ConfirmedAnswer(
            utterance_id="answer-01", turn_ordinal=1, text=text, segments=(("s1", text),),
            question="请问打算如何跟进？",
        )
        req = replace(_judge_request(), confirmed_answers=(answer,), rubric={"D1.1": {"description": "先给结论"}})
        output = judge.review(req)
        for request in stub.requests:
            sent = request.json_body["messages"][1]["content"]
            assert "test@example.org" not in sent and "13812345678" not in sent
        payload = json.loads(stub.requests[-1].json_body["messages"][1]["content"])
        assert payload["rubric"] == req.rubric
        assert payload["confirmedAnswers"][0]["question"] == answer.question
        verified = verify_judge_criteria(
            output.as_dict()["criteria"], answers=answer_index([answer]), issued_criteria=req.issued_criteria
        )
        assert verified.accepted and not verified.rejected
        assert verified.accepted[0].evidence[0].quote in text


def test_openai_judge_provider_single_call_and_all_rejections():
    with OpenAIStubServer() as stub:
        provider = OpenAIJudgeProvider(
            base_url=stub.base_url,
            model_id="stub-judge",
            api_key="sk-stub-judge",
            allow_local=True,
            timeout_ms=500,
        )
        req = _judge_request()
        output = provider.review(req)
        assert len(stub.requests) == 1
        assert output.snapshot_id == req.snapshot_id
        assert output.request_key == req.request_key
        assert output.issued_criteria == req.issued_criteria
        verified = verify_judge_criteria(
            output.as_dict()["criteria"],
            answers=answer_index(list(req.confirmed_answers)),
            issued_criteria=req.issued_criteria,
        )
        assert len(verified.accepted) == 2
        assert verified.rejected == []

        stub.set_judge_mode("output_unparsable")
        with pytest.raises(ProviderInvalidOutput):
            provider.review(req)

        stub.set_judge_mode("timeout", delay_sec=1.0)
        with pytest.raises(ProviderTimeout) as judge_timeout:
            provider.review(req)
        assert judge_timeout.value.failure_code == TurnFailureCode.PROVIDER_TIMEOUT

        for http_err in ("http_429", "http_500"):
            stub.set_judge_mode(http_err)
            with pytest.raises(ProviderUnavailable):
                provider.review(req)

        for reason in (
            "schema_invalid",
            "unknown_criterion",
            "invalid_level",
            "missing_evidence",
            "evidence_not_in_snapshot",
            "quote_not_in_segment",
            "quote_not_unique",
        ):
            stub.set_judge_mode(reason)
            out = provider.review(req)
            res = verify_judge_criteria(
                out.as_dict()["criteria"],
                answers=answer_index(list(req.confirmed_answers)),
                issued_criteria=req.issued_criteria,
            )
            assert any(item.reason == reason for item in res.rejected), (reason, res.rejected)

        stub.set_judge_mode("role_utterance_quoted")
        role_out = provider.review(req)
        assert any(item.reason == "role_utterance_quoted" for item in role_out.rejected)


def test_openai_asr_provider_against_local_stub():
    with OpenAIStubServer() as stub:
        audio_bytes = _silent_wav()
        provider = OpenAIAsrProvider(
            base_url=stub.base_url,
            model_id="stub-asr",
            api_key="sk-stub-asr",
            audio_loader=lambda _key: audio_bytes,
            allow_local=True,
            timeout_ms=500,
        )
        req = AsrRequest(
            request_key="req-asr-001",
            storage_key="staging/turn-1.wav",
            mime="audio/wav",
            duration_ms=200,
            model_id="stub-asr",
            timeout_ms=500,
        )
        result = provider.transcribe(req)
        assert result.text
        assert result.model_id == "stub-asr"

        stub.set_asr_mode("empty_text")
        with pytest.raises(AsrUnrecognized):
            provider.transcribe(req)

        stub.set_asr_mode("timeout", delay_sec=1.0)
        with pytest.raises(ProviderTimeout) as asr_timeout:
            provider.transcribe(req)
        assert asr_timeout.value.failure_code == TurnFailureCode.ASR_TIMEOUT

        stub.set_asr_mode("http_401")
        with pytest.raises(ProviderError) as auth_exc:
            provider.transcribe(req)
        assert auth_exc.value.retryable is False


def test_provider_resolver_modes_and_drift(sqlite_session, pack):
    # 未配置 URL 时 http 模式保持 RuntimeError
    with pytest.raises(RuntimeError):
        build_providers(Settings.from_env({"PLATFORM_PROVIDER_MODE": "http"}))

    # mock 模式返回发布包配置
    mock_resolver = ProviderResolver(Settings.from_env({"PLATFORM_PROVIDER_MODE": "mock"}))
    assert mock_resolver.resolve_runtime_profile(sqlite_session, principal_id=None, pack=pack) == pack.provider_profile

    # http 模式支持 PLATFORM_OPENAI_BASE_URL 回退
    http_settings = Settings.from_env(
        {
            "PLATFORM_PROVIDER_MODE": "http",
            "PLATFORM_OPENAI_BASE_URL": "http://127.0.0.1:9000/v1",
            "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            "PLATFORM_PROVIDER_ACTOR_MODEL": "actor-http",
            "PLATFORM_PROVIDER_JUDGE_MODEL": "judge-http",
        }
    )
    http_resolver = ProviderResolver(http_settings)
    http_profile = http_resolver.resolve_runtime_profile(sqlite_session, principal_id=None, pack=pack)
    assert http_profile["profileId"] == "http-openai-compatible"
    assert http_profile["source"] == "http"
    assert http_profile["actor"]["modelId"] == "actor-http"
    assert http_profile["judge"]["modelId"] == "judge-http"

    # byok 模式：未配置则抛 ProviderUnavailable；配置后解析三槽位并检测中途漂移
    principal = Principal(kind=PrincipalKind.ACCOUNT)
    sqlite_session.add(principal)
    sqlite_session.flush()
    store = MemoryCredentials()
    byok_resolver = ProviderResolver(
        Settings.from_env(
            {
                "PLATFORM_PROVIDER_MODE": "byok",
                "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
            }
        ),
        credential_store=store,
    )
    with pytest.raises(ProviderUnavailable):
        byok_resolver.resolve_runtime_profile(
            sqlite_session, principal_id=principal.id, pack=pack
        )

    for slot, proto, model in (
        ("actor", "chat_completions", "byok-actor-1"),
        ("judge", "chat_completions", "byok-judge-1"),
        ("asr", "audio_transcriptions", "byok-asr-1"),
    ):
        ref = str(uuid.uuid4())
        store.write(ref, "sk-byok-" + slot)
        sqlite_session.add(
            ModelConnection(
                principal_id=principal.id,
                slot=slot,
                protocol=proto,
                base_url="http://127.0.0.1:9001/v1",
                model_id=model,
                credential_ref=ref,
                retired_refs=[],
                revision=1,
                test_status="connected",
            )
        )
    sqlite_session.flush()

    frozen = byok_resolver.resolve_runtime_profile(
        sqlite_session, principal_id=principal.id, pack=pack, require_asr=True
    )
    assert frozen["profileId"] == "byok-openai-compatible"
    assert frozen["source"] == "byok"
    assert frozen["judge"]["modelId"] == "byok-judge-1"

    pname, judge_prov, _ = byok_resolver.resolve_judge(
        sqlite_session, principal_id=principal.id, pack=pack, profile=frozen
    )
    assert pname == "openai-compatible"
    assert isinstance(judge_prov, OpenAIJudgeProvider)

    # 凭据或模型变更触发 ProviderProfileDriftError
    judge_row = sqlite_session.query(ModelConnection).filter_by(
        principal_id=principal.id, slot="judge"
    ).one()
    judge_row.model_id = "byok-judge-mutated"
    sqlite_session.flush()
    with pytest.raises(ProviderProfileDriftError):
        byok_resolver.resolve_judge(
            sqlite_session, principal_id=principal.id, pack=pack, profile=frozen
        )

    # auto 模式在无 BYOK / 无 HTTP 时冻结离线演示评审和实际本机 ASR。
    auto_resolver = ProviderResolver(Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}))
    demo = auto_resolver.resolve_runtime_profile(sqlite_session, principal_id=None, pack=pack)
    assert demo["status"] == "simulated"
    assert demo["profileId"] == "mock-poc-01"
    assert demo["asr"]["provider"] == "local-sherpa"
    assert demo["judge"]["modelId"] == "mock-judge-demo-v2"

    # auto 模式混合：actor 走 BYOK，judge 回退到环境 HTTP 时不得误报漂移
    mixed_resolver = ProviderResolver(
        Settings.from_env(
            {
                "PLATFORM_PROVIDER_MODE": "auto",
                "PLATFORM_OPENAI_BASE_URL": "http://127.0.0.1:9002/v1",
                "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1",
                "PLATFORM_PROVIDER_JUDGE_MODEL": "judge-http-fallback",
            }
        ),
        credential_store=store,
    )
    sqlite_session.delete(judge_row)
    sqlite_session.flush()
    actor_only = ProviderResolver(
        Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto", "PLATFORM_PROVIDER_ASR": "local"}),
        credential_store=store,
    ).resolve_runtime_profile(sqlite_session, principal_id=principal.id, pack=pack)
    assert actor_only["actor"]["provider"] == "openai-compatible"
    assert actor_only["judge"]["provider"] == "mock"
    assert actor_only["profileId"] == "mock-poc-01"
    assert actor_only["status"] == "simulated"
    mixed_profile = mixed_resolver.resolve_runtime_profile(
        sqlite_session, principal_id=principal.id, pack=pack
    )
    assert mixed_profile["source"] == "byok"
    assert mixed_profile["actor"]["connectionId"]
    assert "connectionId" not in mixed_profile["judge"]
    _, mixed_judge_prov, mixed_judge_cfg = mixed_resolver.resolve_judge(
        sqlite_session, principal_id=principal.id, pack=pack, profile=mixed_profile
    )
    assert isinstance(mixed_judge_prov, OpenAIJudgeProvider)
    assert mixed_judge_cfg["modelId"] == "judge-http-fallback"

    # CredentialError 也导出覆盖验证
    assert issubclass(CredentialError, Exception)


def test_public_https_dispatch_uses_provider_max_response_bytes(monkeypatch):
    from career_sim.providers import openai_compatible as oc

    seen_limits: list[int] = []
    monkeypatch.setattr(oc, "_resolve_public_address", lambda host, timeout=15.0: "93.184.216.34")

    def fake_send(**kwargs):
        seen_limits.append(kwargs.get("max_response_bytes", -1))
        body = json.dumps(
            {
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps({"reply": "收到，请继续说明。", "suggestedProbeKey": None}),
                        },
                        "finish_reason": "stop",
                    }
                ]
            }
        ).encode("utf-8")
        return 200, body

    monkeypatch.setattr(oc, "_send", fake_send)
    actor = OpenAIActorProvider(
        base_url="https://api.example.com/v1",
        model_id="gpt-4o-mini",
        api_key="sk-public-test-key",
        allow_local=False,
    )
    reply = actor.generate(_actor_request())
    assert reply.reply == "收到，请继续说明。"
    assert seen_limits == [oc._PROVIDER_MAX_RESPONSE_BYTES]
