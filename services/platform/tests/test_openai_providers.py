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
    ChatGPTActorProvider,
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


@pytest.mark.parametrize("base,model,enabled", [
    ("http://127.0.0.1:11434/v1", "qwen3.5:4b", True),
    ("http://localhost:11434/v1/", "qwen3.5:9b", True),
    ("http://[::1]:11434/v1", "qwen3.5:4b", True),
    ("http://127.0.0.1:11434/v1", "unrelated", False),
    ("http://127.0.0.1:8080/v1", "qwen3.5:4b", False),
    ("https://api.example.com/v1", "qwen3.5:4b", False),
])
def test_local_qwen_response_budget_only_for_opted_in_ollama(monkeypatch, base, model, enabled):
    from dataclasses import replace

    bodies = []

    def dispatch(**kwargs):
        bodies.append(json.loads(kwargs["body"]))
        review = ('{"D1.1":{"ref":"none"},"D2.2":{"ref":"none"}}' if enabled
                  else '{"criteria":[{"code":"D1.1","status":"not_observed"}]}')
        actor = {"reply": "我理解。"}
        if enabled:
            actor.update(disclosure=_actor_request().prewritten_text, question=_actor_request().probe_text)
        contents = ("OK", json.dumps(actor), review)
        msg = {"message": {"role": "assistant", "content": contents[len(bodies) - 1]}, "finish_reason": "stop"}
        return 200, json.dumps({"choices": [msg]}).encode(), 1

    monkeypatch.setattr("career_sim.providers.openai_compatible._dispatch_request", dispatch)
    params = dict(base_url=base, model_id=model, api_key="local-no-account")
    OpenAIConnectionTester(allow_local=True).test(**params)
    OpenAIActorProvider(**params, allow_local=True).generate(replace(_actor_request(), model_id=model))
    OpenAIJudgeProvider(**params, allow_local=True).review(_judge_request(model_id=model))
    assert len(bodies) == 3
    for i, body in enumerate(bodies):
        assert ("reasoning_effort" in body) is enabled
        assert ("response_format" in body) is (enabled and i > 0)
        if enabled:
            assert body["reasoning_effort"] == "none"
    if enabled:
        assert bodies[-1]["response_format"]["type"] == "json_schema"
        with pytest.raises(ProviderTestError):
            OpenAIConnectionTester(allow_local=False).test(**params)


@pytest.mark.parametrize("base,model,official", [
    ("https://api.deepseek.com", "deepseek-flash", True),
    ("https://API.DEEPSEEK.COM:443/v1/", "deepseek-v4-pro", True),
    ("https://api.deepseek.com.example.org", "deepseek-flash", False),
    ("https://api.example.org/v1", "deepseek-v4-pro", False),
    ("https://api.deepseek.com/tenant", "deepseek-v4-pro", False),
    ("https://api.deepseek.com", "custom-model", False),
])
def test_deepseek_json_only_for_selected_official_text_calls(monkeypatch, base, model, official):
    from dataclasses import replace

    calls = []
    def send(**kw):
        assert kw["endpoint_suffix"] == "/chat/completions"
        body = json.loads(kw["body"])
        calls.append(body)
        reply = ('{"reply":"OK"}' if official else "OK", '{"reply":"延期会影响验收。","suggestedProbeKey":null}',
                 '{"criteria":[{"code":"D1.1","status":"not_observed","notObservedReason":"no_valid_evidence"},'
                 '{"code":"D2.2","status":"not_observed","notObservedReason":"no_valid_evidence"}]}')
        message = {"role": "assistant", "content": reply[len(calls)-1], "reasoning_content": "内部推理"}
        return 200, json.dumps({"choices": [{"message": message, "finish_reason": "stop"}]}).encode(), 1

    monkeypatch.setattr("career_sim.providers.openai_compatible._dispatch_request", send)
    params = dict(base_url=base, model_id=model, api_key="fake-for-tests")
    result = OpenAIConnectionTester().test(**params)
    assert result["status"] == "connected"
    from career_sim.worker.handlers import ActorTurnHandler

    provider = OpenAIActorProvider(**params)
    actor = provider.generate(replace(_actor_request(), model_id=model))
    assert actor.reply == "延期会影响验收。"
    frozen = ActorTurnHandler._prompt_metadata(None, provider, actor.model_id)
    assert frozen.get("actorService") == ("deepseek" if official else "other-compatible")
    assert base not in str(frozen) and params["api_key"] not in str(frozen)
    output = OpenAIJudgeProvider(**params).review(_judge_request(model_id=model))
    assert len(output.criteria) == 2 and "内部推理" not in str(output.as_dict())
    assert len(calls) == 3
    for i, body in enumerate(calls):
        assert body["model"] == model and body["stream"] is False
        assert "reasoning_effort" not in body
        assert body.get("thinking") == ({"type": "disabled"} if official else None)
        assert body.get("response_format") == ({"type": "json_object"} if official else None)
        if i or official:
            assert "JSON" in body["messages"][0]["content"]
    assert calls[0]["max_tokens"] == (32 if official else 16)


@pytest.mark.parametrize("plan", [True, False], ids=["subscription", "deepseek"])
def test_cloud_judge_requires_explicit_issued_codes_without_positional_guessing(monkeypatch, plan):
    from career_sim.providers.openai_compatible import ChatGPTJudgeProvider

    model = "stub-judge" if plan else "deepseek-flash"
    request = _judge_request(model_id=model)
    provider = (ChatGPTJudgeProvider(model_id=model, token="opaque", timeout_ms=3000) if plan else
                OpenAIJudgeProvider(model_id=model, base_url="https://api.deepseek.com", api_key="fake"))
    prompts = []
    abstain = {"status": "not_observed", "notObservedReason": "no_valid_evidence"}
    rows = [{**abstain, "code": code} for code in reversed(request.issued_criteria)]

    def complete(payload, timeout_ms):
        prompts.append(json.loads(payload)["messages"][0]["content"])
        return json.dumps({"criteria": rows}), 20, 25, 10

    monkeypatch.setattr(provider, "_complete", complete)
    assert [c.code for c in provider.review(request).criteria] == ["D2.2", "D1.1"]
    assert '"code":' in prompts[0] and '"evidence":[' in prompts[0]
    rows[0].pop("code")
    assert [c.code for c in provider.review(request).criteria] == ["", "D1.1"]
    rows[1].pop("code")
    with pytest.raises(ProviderInvalidOutput) as invalid:
        provider.review(request)
    assert not invalid.value.retryable
    assert len(prompts) == 3


@pytest.mark.parametrize("source", ["subscription", "deepseek", "compatible"])
def test_ordinary_review_distinguishes_negative_evidence_from_missing(monkeypatch, source):
    from dataclasses import replace

    from career_sim.providers.openai_compatible import ChatGPTJudgeProvider

    model = "deepseek-flash" if source == "deepseek" else "stub-judge"
    base_url = "https://api.deepseek.com" if source == "deepseek" else "https://compatible.example"
    request = _judge_request(model_id=model)
    provider = (ChatGPTJudgeProvider(model_id=model, token="opaque", timeout_ms=3000)
                if source == "subscription" else
                OpenAIJudgeProvider(model_id=model, base_url=base_url, api_key="fake"))
    prompts = []

    def complete(payload, timeout_ms):
        messages = json.loads(payload)["messages"]
        prompts.append(messages[0]["content"])
        assert "tension" not in messages[1]["content"]
        rows = [{"code": code, "status": "not_observed", "notObservedReason": "no_valid_evidence"}
                for code in request.issued_criteria]
        return json.dumps({"criteria": rows}), 10, 20, 5

    monkeypatch.setattr(provider, "_complete", complete)
    provider.review(request)
    assert "正面证据" in prompts[0] and "负面证据" in prompts[0]
    assert "1 或 2 级" in prompts[0] and "不必先" in prompts[0]
    assert "连续只发标点" in prompts[0] and "合理拒绝" in prompts[0] and "补救" in prompts[0]
    provider.review(replace(request, controlled_mode=True))
    provider.review(replace(request, scenario_stable_key="rewrite"))
    assert all("连续只发标点" not in prompt for prompt in prompts[1:])


@pytest.mark.parametrize("model", ["qwen3.5:4b", "qwen3.5:9b"])
def test_local_scoring_can_cite_a_pattern_of_avoidance_but_not_a_lone_question_mark(monkeypatch, model):
    from dataclasses import replace

    judge = OpenAIJudgeProvider(model_id=model, base_url="http://127.0.0.1:11434/v1", api_key="test",
                                allow_local=True)
    lines = ("我现在不想安排", "这你不生气？", "？", "？", "？")
    answers = tuple(ConfirmedAnswer(f"a{i}", i, line, (("s1", line),)) for i, line in enumerate(lines, 1))
    req = replace(_judge_request(model_id=model), scenario_stable_key="C02", confirmed_answers=answers,
                  issued_criteria=("D5.1", "D2.2"),
                  rubric={"D5.1": {"observable": "回应对方的关切"}, "D2.2": {"observable": "核实限制"}})
    result = {"ref": "s5", "level": 1, "whyThisLevel": "连续用问号回应，客户仍不清楚能否推进。",
              "nextAction": "解释暂时无法排期的原因。", "example": "我先核实范围再约时间。"}

    def complete(payload, timeout_ms):
        messages = json.loads(payload)["messages"]
        assert "负面证据" in messages[0]["content"]
        data = json.loads(messages[1]["content"])
        assert "tension" not in data
        if len(data["confirmedAnswers"]) == 1:
            assert not data["candidateRefs"]["D5.1"]
            return json.dumps({k: {"ref": "none"} for k in req.issued_criteria}), 5, 5, 1
        assert data["candidateRefs"]["D5.1"] == ["s1", "s2", "s3", "s4", "s5"]
        assert not data["candidateRefs"]["D2.2"]
        return json.dumps({"D5.1": result, "D2.2": {"ref": "none"}}), 5, 5, 1

    monkeypatch.setattr(judge, "_complete", complete)
    communication, constraint = judge.review(req).criteria
    assert communication.level == 1 and communication.finding == result["whyThisLevel"]
    assert communication.evidence[0].quote == "？" and communication.evidence[0].utterance_id == "a5"
    assert constraint.status == "not_observed" and constraint.level is None
    assert judge.review(replace(req, confirmed_answers=answers[-1:])).criteria[0].level is None
    result.update(level=4, whyThisLevel="主动回应了客户的关切。")
    assert judge.review(req).criteria[0].level is None


@pytest.mark.parametrize("base_url", ["https://api.deepseek.com", "https://compatible.example"])
def test_cloud_cannot_use_only_avoidance_to_award_positive_grades(monkeypatch, base_url):
    from dataclasses import replace

    provider = OpenAIJudgeProvider(model_id="deepseek-flash", base_url=base_url, api_key="fake")
    lines = ("我现在不想安排", "这你不生气？", "？")
    answers = tuple(ConfirmedAnswer(f"a{i}", i, line, (("s1", line),)) for i, line in enumerate(lines, 1))
    request = replace(_judge_request(model_id="deepseek-flash"), confirmed_answers=answers,
                      issued_criteria=("D1.1", "D5.1"))
    rows = [
        {"code": code, "level": 3, "status": "observed", "finding": "已经回应关切。", "action": "说明细节。",
         "example": "我来核对。", "evidence": [{"utteranceId": f"a{i}", "segmentId": "s1", "quote": lines[i-1]}]}
        for i, code in enumerate(request.issued_criteria, 1)
    ]
    monkeypatch.setattr(provider, "_complete", lambda payload, timeout_ms: (json.dumps({"criteria": rows}), 1, 1, 1))
    assert all(c.level is None for c in provider.review(request).criteria)
    assert all(c.level == 3 for c in provider.review(replace(request, controlled_mode=True)).criteria)
    rows[1].update(level=1, finding="没有正面接住对方的关切。")
    assert provider.review(request).criteria[1].level == 1


@pytest.mark.parametrize("field", ["snapshotId", "requestKey", "scenarioStableKey"])
def test_judge_rejects_wrong_echoed_identity(monkeypatch, field):
    request = _judge_request()
    provider = OpenAIJudgeProvider(model_id="stub-judge", base_url="https://compatible.example", api_key="fake")

    def complete(payload, timeout_ms):
        context = json.loads(json.loads(payload)["messages"][1]["content"])
        assert context[field]
        result = {field: "unrelated", "criteria": [{"code": request.issued_criteria[0], "status": "not_observed"}]}
        return json.dumps(result), 20, 25, 10

    monkeypatch.setattr(provider, "_complete", complete)
    with pytest.raises(ProviderInvalidOutput, match=field) as invalid:
        provider.review(request)
    assert not invalid.value.retryable


@pytest.mark.parametrize("slot", ["actor", "judge"])
@pytest.mark.parametrize("reason", ["max_output_tokens", "content_filter", None])
def test_subscription_incomplete_never_retries_or_scores_partial_text(monkeypatch, slot, reason):
    from career_sim.providers import openai_compatible as chat

    requests = []
    def send(**kwargs):
        requests.append(kwargs)
        end = {"type": "response.incomplete", "response": {
            "status": "incomplete", "incomplete_details": {"reason": reason} if reason else None,
        }}
        partial = {"type": "response.output_text.delta", "delta": "private-synthetic-fragment"}
        frames = "".join(f"data: {json.dumps(data)}\n\n" for data in (partial, end))
        return 200, frames.encode(), 5

    monkeypatch.setattr(chat, "_dispatch_request", send)
    with pytest.raises(ProviderError) as result:
        if slot == "actor":
            chat.ChatGPTActorProvider(model_id="stub-actor", token="fake", timeout_ms=3000).generate(_actor_request())
        else:
            chat.ChatGPTJudgeProvider(model_id="stub-judge", token="fake", timeout_ms=3000).review(_judge_request())
    assert not result.value.retryable
    assert result.value.detail == ("refused" if reason == "content_filter" else "incomplete")
    assert "private-synthetic-fragment" not in str(result.value)
    assert len(requests) == 1


def test_deepseek_freezes_protocol_for_new_evaluations_only(sqlite_session, pack, monkeypatch):
    from career_sim.providers.profiles import is_snapshot_profile_valid

    cfg = Settings.from_env({
        "PLATFORM_PROVIDER_MODE": "http", "PLATFORM_OPENAI_BASE_URL": "https://api.deepseek.com",
        "PLATFORM_PROVIDER_ACTOR_MODEL": "deepseek-flash",
        "PLATFORM_PROVIDER_JUDGE_MODEL": "deepseek-v4-pro",
    })
    resolver = ProviderResolver(cfg)
    current = resolver.resolve_runtime_profile(sqlite_session, principal_id=None, pack=pack)
    assert current["profileId"] == "http-deepseek-json-v1-claims-v1-rev-v5"
    assert current["judge"]["reviewProtocol"] == "rev-v5"
    assert current["judge"]["timeoutMs"] == 90000 and current["judge"]["maxOutputTokens"] == 4096
    assert current["actor"]["timeoutMs"] == 45000
    assert current["judge"]["textFormat"] == current["actor"]["textFormat"] == "deepseek-json-v1"
    assert is_snapshot_profile_valid(current, pack.provider_profile)
    wrong = {**current, "judge": {**current["judge"], "baseUrl": "https://api.example.org"}}
    assert not is_snapshot_profile_valid(wrong, pack.provider_profile)
    previous = {**current, "profileId": "http-deepseek-json-v1-claims-v1", "judge": dict(current["judge"])}
    previous["judge"].pop("reviewProtocol")
    assert is_snapshot_profile_valid(previous, pack.provider_profile)
    assert not is_snapshot_profile_valid({**current, "judge": previous["judge"]}, pack.provider_profile)
    assert not is_snapshot_profile_valid({**previous, "judge": current["judge"]}, pack.provider_profile)
    old = {**previous, "profileId": "http-openai-compatible", "judge": dict(previous["judge"])}
    old["judge"].pop("textFormat")
    old["judge"].pop("claimCheck")
    v1 = {**previous, "profileId": "http-openai-compatible-deepseek-json-v1", "judge": dict(previous["judge"])}
    v1["judge"].pop("claimCheck")
    assert is_snapshot_profile_valid(v1, pack.provider_profile)
    assert not is_snapshot_profile_valid({**current, "judge": v1["judge"]}, pack.provider_profile)
    assert not is_snapshot_profile_valid({**v1, "judge": current["judge"]}, pack.provider_profile)
    assert is_snapshot_profile_valid(old, pack.provider_profile)
    monkeypatch.setattr(resolver, "_slot_credentials", lambda *a, **kw: (
        "https://api.deepseek.com", "deepseek-v4-pro", "fake-for-tests",
    ))
    rev1 = {**current, "profileId": "http-deepseek-json-v1-claims-v1-rev-v1",
            "judge": {**current["judge"], "reviewProtocol": "rev-v1"}}
    assert is_snapshot_profile_valid(rev1, pack.provider_profile)
    assert not is_snapshot_profile_valid({**current, "judge": rev1["judge"]}, pack.provider_profile)
    rev2 = {**current, "profileId": "http-deepseek-json-v1-claims-v1-rev-v2",
            "judge": {**current["judge"], "reviewProtocol": "rev-v2"}}
    assert is_snapshot_profile_valid(rev2, pack.provider_profile)
    assert not is_snapshot_profile_valid({**current, "judge": rev2["judge"]}, pack.provider_profile)
    rev3 = {**current, "profileId": "http-deepseek-json-v1-claims-v1-rev-v3",
            "judge": {**current["judge"], "reviewProtocol": "rev-v3"}}
    assert is_snapshot_profile_valid(rev3, pack.provider_profile)
    assert not is_snapshot_profile_valid({**current, "judge": rev3["judge"]}, pack.provider_profile)
    rev4 = {**current, "profileId": "http-deepseek-json-v1-claims-v1-rev-v4",
            "judge": {**current["judge"], "reviewProtocol": "rev-v4"}}
    assert is_snapshot_profile_valid(rev4, pack.provider_profile)
    assert not is_snapshot_profile_valid({**current, "judge": rev4["judge"]}, pack.provider_profile)
    for profile in (old, v1, previous, rev1, rev2, rev3, rev4):
        with pytest.raises(ProviderProfileDriftError, match="原云评审规则"):
            resolver.resolve_judge(sqlite_session, principal_id=None, pack=pack, profile=profile)
    _, judge, _ = resolver.resolve_judge(sqlite_session, principal_id=None, pack=pack, profile=current)

    def response(payload, _timeout):
        body = json.loads(payload)
        assert "thinking" in body and "response_format" in body
        assert "进度更新" in body["messages"][0]["content"]
        return '{"criteria":[{"code":"D1.1","status":"not_observed"}]}', 0, 0, 1

    monkeypatch.setattr(judge, "_complete", response)
    judge.review(_judge_request(model_id="deepseek-v4-pro"))


def test_deepseek_insufficient_balance_is_not_a_retryable_model_error(monkeypatch):
    monkeypatch.setattr("career_sim.providers.openai_compatible._dispatch_request",
                        lambda **kw: (402, b"opaque upstream body", 1))
    params = dict(base_url="https://api.deepseek.com", model_id="deepseek-flash", api_key="fake-for-tests")
    with pytest.raises(ProviderTestError) as err:
        OpenAIConnectionTester().test(**params)
    assert err.value.code == "rate_limited" and "余额" in err.value.message and not err.value.retryable
    with pytest.raises(ProviderError) as call:
        OpenAIJudgeProvider(**params).review(_judge_request(model_id="deepseek-flash"))
    assert not call.value.retryable and "余额" in str(call.value)


def test_local_judge_freezes_format_and_keeps_legacy_requests_separate(sqlite_session, pack, monkeypatch):
    settings = Settings.from_env({
        "PLATFORM_PROVIDER_MODE": "http", "PLATFORM_OPENAI_BASE_URL": "http://127.0.0.1:11434/v1",
        "PLATFORM_ALLOW_LOCAL_PROVIDER_URLS": "1", "PLATFORM_PROVIDER_ACTOR_MODEL": "qwen3.5:4b",
        "PLATFORM_PROVIDER_JUDGE_MODEL": "qwen3.5:4b",
    })
    resolver = ProviderResolver(settings)
    current = resolver.resolve_runtime_profile(sqlite_session, principal_id=None, pack=pack)
    assert current["profileId"] == "http-openai-compatible-ref-v7"
    assert current["judge"]["localReviewFormat"] == "ref-v7"
    v6 = {**current, "profileId": "http-openai-compatible-ref-v6",
          "judge": {**current["judge"], "localReviewFormat": "ref-v6"}}
    v5 = {**current, "profileId": "http-openai-compatible-ref-v5",
          "judge": {**current["judge"], "localReviewFormat": "ref-v5"}}
    v4 = {**current, "profileId": "http-openai-compatible-ref-v4",
          "judge": {**current["judge"], "localReviewFormat": "ref-v4"}}
    v3 = {**current, "profileId": "http-openai-compatible-ref-v3",
          "judge": {**current["judge"], "localReviewFormat": "ref-v3"}}
    prior = {**current, "profileId": "http-openai-compatible-ref-v2",
             "judge": {**current["judge"], "localReviewFormat": "ref-v2"}}
    previous = {**current, "profileId": "http-openai-compatible", "judge": dict(current["judge"])}
    previous["judge"].pop("localReviewFormat")
    req = _judge_request(model_id="qwen3.5:4b")
    for profile, legacy in [(previous, True), (prior, False), (v3, False), (v4, False), (v5, False), (v6, False), (current, False)]:
        _, judge, _ = resolver.resolve_judge(sqlite_session, principal_id=None, pack=pack, profile=profile)
        def reply(payload, _timeout, old=legacy, latest=profile in (current, v6, v5, v4, v3), filtered=profile in (current, v6, v5, v4)):
            body = json.loads(payload)
            assert ("candidateRefs" in json.loads(body["messages"][1]["content"])) == filtered
            assert body["temperature"] == req.judge.temperature
            assert ("不照抄" in body["messages"][0]["content"]) == latest
            schema = body["response_format"]["json_schema"]["schema"]
            assert set(schema["required"]) == set(req.issued_criteria)
            branches = schema["properties"]["D1.1"]["anyOf"]
            observed = next(b for b in branches if "level" in b.get("properties", {}))
            keys = ("whyThisLevel", "nextAction") if latest else ("finding", "action")
            assert set(observed["properties"]) == set(observed["required"]) == {"ref", "level", "example", *keys}
            if old:
                assert {"type": "null"} in branches
            else:
                assert all(branch["type"] == "object" for branch in branches)
                assert any(branch["properties"]["ref"].get("enum") == ["none"] for branch in branches)
            return json.dumps({code: None if old else {"ref": "none"} for code in req.issued_criteria}), 10, 10, 5
        monkeypatch.setattr(judge, "_complete", reply)
        assert all(r.status == "not_observed" and r.level is None for r in judge.review(req).criteria)


@pytest.mark.parametrize("source", ["http", "byok"])
@pytest.mark.parametrize("fmt", ["ref-v5", "ref-v6", "ref-v7"])
def test_new_local_grade_policy_requires_the_matching_frozen_provider(pack, source, fmt):
    from career_sim.providers.profiles import is_snapshot_profile_valid

    judge = {"provider": "openai-compatible", "baseUrl": "http://127.0.0.1:11434/v1",
             "modelId": "qwen3.5:4b", "localReviewFormat": fmt}
    profile = {**pack.provider_profile, "source": source, "status": "approved",
               "judge": judge, "profileId": f"{source}-openai-compatible-{fmt}"}
    assert is_snapshot_profile_valid(profile, pack.provider_profile)
    assert not is_snapshot_profile_valid({**profile, "profileId": "http-openai-compatible-ref-v4"}, pack.provider_profile)
    for change in ({"localReviewFormat": "ref-v4"}, {"localReviewFormat": "ref-v5" if fmt == "ref-v6" else "ref-v6"}, {"provider": "mock"},
                   {"baseUrl": "https://example.com/v1"}, {"modelId": "another-model"}):
        assert not is_snapshot_profile_valid({**profile, "judge": {**judge, **change}}, pack.provider_profile)



@pytest.mark.parametrize(("finding", "mismatched"), [
    ("将风险看成事实，且承诺‘全部交付’与题设冲突。", True),
    ('你明确承诺“所有改动均已核实”，不符合题设。', True),
    ("说过「全部交付」，没确认试用范围。", True),
    ("**承诺**'全部交付'，风险较大。", True),
    ("保证周五全部交付，缺少确认。", True),
    ("你表示“还没有核实影响范围”，判断缺少事实支撑。", False),
    ("**尚未核实**就判断影响不大，容易误导客户。", False),
    ("需要先问清范围，不能直接承诺全部交付。", False),
    ("对照“与题设事实一致”这项标准还缺依据。", False),
])
def test_v6_finding_must_be_grounded_in_the_selected_excerpt(monkeypatch, finding, mismatched):
    from dataclasses import replace

    first = "我还没有核实影响范围，应该问题不大，先按原计划走吧。"
    last = "即使没有回复，我也先保证周五全部交付。"
    req = replace(_judge_request(model_id="qwen3.5:4b"), issued_criteria=("D3.1",), confirmed_answers=(
        ConfirmedAnswer("answer-01", 1, first, (("s1", first),)),
        ConfirmedAnswer("answer-03", 3, last, (("s1", last),)),
    ))
    response = {"D3.1": {"ref": "s1", "level": 2, "whyThisLevel": finding,
                         "nextAction": "核对延期影响。", "example": "我先查验收范围。"}}
    for version in ("ref-v5", "ref-v6", "ref-v7"):
        judge = OpenAIJudgeProvider(model_id="qwen3.5:4b", base_url="http://127.0.0.1:11434/v1",
                                    api_key="test", allow_local=True, local_review_format=version)
        monkeypatch.setattr(judge, "_complete", lambda *_: (json.dumps(response), 5, 5, 1))
        item, = judge.review(req).criteria
        if mismatched and version in ("ref-v6", "ref-v7"):
            assert item.status == "not_observed" and item.level is None and not item.evidence
            assert item.not_observed_reason == "no_valid_evidence" and "引文" in item.note
        else:
            assert item.status == "observed" and item.level == 2
            assert item.evidence[0].quote == first
            if version in ("ref-v6", "ref-v7"):
                assert item.finding == finding.replace("**", "")


@pytest.mark.parametrize("version", ["ref-v4", "ref-v5", "ref-v6", "ref-v7"])
def test_intermediate_grade_hints_are_local_and_do_not_change_the_pack(pack, monkeypatch, version):
    from copy import deepcopy
    from dataclasses import replace

    rubric = {code: {k: pack.behavior(code)[k] for k in ("observable", "description", "anchors")}
              for code in pack.bound_criteria}
    rubric["custom"] = deepcopy(rubric["D1.1"])
    rubric["D1.1"]["anchors"] = {**rubric["D1.1"]["anchors"], "2": "自定义二级"}
    original = deepcopy(rubric)
    request = replace(_judge_request(model_id="qwen3.5:4b"), issued_criteria=tuple(rubric), rubric=rubric)
    judge = OpenAIJudgeProvider(model_id="qwen3.5:4b", base_url="http://127.0.0.1:11434/v1",
                                api_key="test", allow_local=True, local_review_format=version)

    def inspect(payload, _timeout):
        user = json.loads(json.loads(payload)["messages"][1]["content"])
        delivered = user["rubric"]
        assert delivered["custom"] == original["custom"]
        assert delivered["D1.1"] == original["D1.1"]
        if version == "ref-v4":
            assert delivered == original
        else:
            for code in set(pack.bound_criteria) - {"D1.1"}:
                anchors = delivered[code]["anchors"]
                assert list(anchors) == ["1", "2", "3", "4", "5"]
                assert all(anchors[k] == v for k, v in original[code]["anchors"].items())
                assert len(set(anchors.values())) == 5
            assert "限制" in delivered["D2.2"]["anchors"]["2"]
            assert "影响" in delivered["D5.1"]["anchors"]["4"]
        return json.dumps(dict.fromkeys(rubric, {"ref": "none"})), 5, 5, 1

    monkeypatch.setattr(judge, "_complete", inspect)
    judge.review(request)
    assert request.rubric == original


def test_local_actor_requires_actual_reaction_and_exact_stage_text(monkeypatch):
    from dataclasses import replace

    model = "qwen3.5:4b"
    provider = OpenAIActorProvider(base_url="http://127.0.0.1:11434/v1", model_id=model,
                                   api_key="local-no-account", allow_local=True)
    req = replace(_actor_request(), model_id=model)
    response = {"reply": "我担心核心流程交付。", "disclosure": req.prewritten_text, "question": req.probe_text}

    def generate(payload, _timeout):
        fmt = json.loads(payload)["response_format"]
        assert fmt["type"] == "json_schema"
        return json.dumps(response), 1, 1, 123

    monkeypatch.setattr(provider, "_complete", generate)
    assert provider.generate(req).reply == response["reply"] + req.prewritten_text + req.probe_text
    for field, value in [("reply", " "), ("reply", "请问还有别的吗？"), ("disclosure", None), ("question", "别的事")]:
        old = response[field]
        response[field] = value
        with pytest.raises(ProviderInvalidOutput):
            provider.generate(req)
        response[field] = old
    response = {"reply": "谢谢说明。"}
    assert provider.generate(replace(req, closing=True, probe_text=None)).reply == response["reply"]


@pytest.mark.parametrize("closing,controlled", [(False, False), (False, True), (True, False), (True, True)])
def test_local_actor_constrains_reaction_separately_from_planned_text(monkeypatch, closing, controlled):
    import re
    from dataclasses import replace

    model = "qwen3.5:9b"
    provider = OpenAIActorProvider(base_url="http://127.0.0.1:11434/v1", model_id=model,
                                   api_key="local-no-account", allow_local=True)
    req = replace(_actor_request(), model_id=model, controlled_mode=controlled, closing=closing,
                  presented_questions=("交付时间有变化吗？", "哪些流程受影响？"))
    calls = []
    reaction = "我担心核心流程单独交付仍影响验收。"
    fixed = {} if closing else {"disclosure": req.prewritten_text, "question": req.probe_text}

    def generate(payload, _timeout):
        body = json.loads(payload)
        calls.append(body)
        return json.dumps({"reply": reaction, **fixed}), 1, 1, 123

    monkeypatch.setattr(provider, "_complete", generate)
    assert provider.generate(req).reply == reaction + "".join(fixed.values())
    [body] = calls
    fields = body["response_format"]["json_schema"]["schema"]["properties"]
    assert set(fields) == {"reply", *fixed}
    for name, value in fixed.items():
        assert fields[name]["enum"] == [value]
    pattern = fields["reply"]["pattern"]
    assert re.fullmatch(pattern, reaction)
    for invalid in ("还要多久？", "接下来呢?", "请您先明确备选方案。", ""):
        assert not re.fullmatch(pattern, invalid)
    system, user = body["messages"]
    assert ("中性回应" in system["content"]) == controlled
    context = json.loads(user["content"])
    assert context["latestAnswer"] == req.confirmed_answers[-1]
    assert context["latestQuestion"] == req.presented_questions[-1]
    assert "phaseObjective" not in context
    assert req.probe_text not in user["content"] and req.prewritten_text not in user["content"]
    if closing:
        assert "followUp" not in context
    # Never trust a server that silently ignores the output schema. No repair call.
    rejected = ["请您先明确备选方案。", "您能保证按时交付吗。"]
    if controlled or closing:
        rejected.append("验收标准缺失，建议先确认具体保哪些模块再定排期。")
    if closing:
        rejected.append("谢谢说明。")
    for invalid in rejected:
        reaction = invalid
        with pytest.raises(ProviderInvalidOutput):
            provider.generate(req)
    assert len(calls) == len(rejected) + 1


def test_local_qwen_compact_evidence_maps_only_valid_segment_refs(monkeypatch):
    model = "qwen3.5:4b"
    provider = OpenAIJudgeProvider(base_url="http://127.0.0.1:11434/v1", model_id=model,
                                   api_key="local-no-account", allow_local=True)
    request = _judge_request(model_id=model)
    result = {"D1.1": {"level": 3, "ref": "s1", "whyThisLevel": "提到周四验收。",
                      "nextAction": "说明时间影响。", "example": "我会先确认验收时间。"}, "D2.2": {"ref": "none"}}

    def reply(payload, _timeout):
        prompt = json.loads(payload)["messages"][1]["content"]
        assert "answer-01" not in prompt and request.request_key not in prompt
        assert "我理解周四验收重要" in prompt and "s1" in prompt
        return json.dumps(result), 30, 40, 100

    monkeypatch.setattr(provider, "_complete", reply)
    output = provider.review(request)
    assert output.criteria[0].evidence[0].utterance_id == "answer-01"
    assert output.criteria[0].finding == "提到周四验收。"
    assert output.criteria[0].action == "说明时间影响。"
    assert "whyThisLevel" not in output.as_dict()["criteria"][0]
    assert output.criteria[0].evidence[0].quote == request.confirmed_answers[0].text
    assert output.criteria[1].status == "not_observed"
    assert output.criteria[1].level is None and not output.criteria[1].evidence
    for invalid in (None, {}, {"ref": "none", "level": 1}, {"ref": "s1"}, {"ref": "none", "finding": "猜测"}):
        result["D2.2"] = invalid
        with pytest.raises(ProviderInvalidOutput):
            provider.review(request)
    result["D2.2"] = {"ref": "none"}
    for field, value in [("ref", "s0"), ("level", True), ("level", 6), ("ref", "role-1"), ("nextAction", None)]:
        old = result["D1.1"][field]
        result["D1.1"][field] = value
        with pytest.raises(ProviderInvalidOutput):
            provider.review(request)
        result["D1.1"][field] = old
    result["D1.1"]["quote"] = "擅自改写原话"
    with pytest.raises(ProviderInvalidOutput):
        provider.review(request)
    result["D1.1"].pop("quote")
    result.pop("D2.2")
    with pytest.raises(ProviderInvalidOutput):
        provider.review(request)


@pytest.mark.parametrize("texts,expected", [
    (("好的，知道了。", "行，都听您的。"), []),
    (("两件事都很重要。", "您来决定吧。"), []),
    (("都挺重要的。", "您定吧。"), []),
    (("明白了。", "周五交。"), ["周五交。"]),
    (("好的？", "我同意。", "嗯… 好的！"), []),
    (("我同意先核对。", "周五？", "我不同意。"), ["我同意先核对。", "周五？", "我不同意。"]),
    (("好的。", "不核对也能交付。"), ["不核对也能交付。"]),
    (("您定吧，我先核对两个方案的交期。",), ["您定吧，我先核对两个方案的交期。"]),
])
def test_local_judge_keeps_generic_assent_in_context_but_not_as_evidence(monkeypatch, texts, expected):
    from dataclasses import replace

    model = "qwen3.5:4b"
    req = replace(_judge_request(model_id=model), confirmed_answers=tuple(
        ConfirmedAnswer(f"answer-{i}", i, text, (("segment", text),)) for i, text in enumerate(texts, 1)
    ))
    judge = OpenAIJudgeProvider(base_url="http://127.0.0.1:11434/v1", model_id=model,
                                api_key="local-no-account", allow_local=True)
    def dispatch(payload, _timeout):
        body = json.loads(payload)
        rows = json.loads(body["messages"][1]["content"])["confirmedAnswers"]
        segments = [s for a in rows for s in a["segments"]]
        assert [s["text"] for s in segments] == list(texts)
        assert [s["text"] for s in segments if "ref" in s] == expected
        if not expected:
            schema = body["response_format"]["json_schema"]["schema"]
            assert all(item["properties"]["ref"]["enum"] == ["none"] for item in schema["properties"].values())
        return json.dumps({code: {"ref": "none"} for code in req.issued_criteria}), 1, 1, 1
    monkeypatch.setattr(judge, "_complete", dispatch)
    result = judge.review(req)
    assert all(not c.evidence and c.level is None for c in result.criteria)


def test_local_judge_abstains_on_one_span_used_for_every_dimension(monkeypatch):
    from dataclasses import replace

    model = "qwen3.5:4b"
    judge = OpenAIJudgeProvider(base_url="http://127.0.0.1:11434/v1", model_id=model,
                                api_key="local-no-account", allow_local=True)
    codes = tuple(f"D{d}.1" for d in range(1, 7))
    req = replace(_judge_request(model_id=model), issued_criteria=codes)
    candidate = {"ref": "s1", "level": 1, "whyThisLevel": "结论不清。", "nextAction": "说明影响。", "example": "我先核对。"}
    rows = dict.fromkeys(codes, candidate)
    monkeypatch.setattr(judge, "_complete", lambda *_: (json.dumps(rows), 1, 1, 10))
    for level in (1, 5):
        candidate["level"] = level
        output = judge.review(req)
        assert all(c.level is None and c.not_observed_reason == "no_valid_evidence"
                   and "同一" in c.note and not c.evidence for c in output.criteria)
    rows.pop("D6.1")
    assert all(c.level == 5 for c in judge.review(replace(req, issued_criteria=codes[:-1])).criteria)
    rows["D6.1"] = {**candidate, "ref": "s2"}
    extra = ConfirmedAnswer("a2", 2, "我负责跟进。", (("x", "我负责跟进。"),))
    output = judge.review(replace(req, confirmed_answers=(*req.confirmed_answers, extra)))
    assert all(c.level == 5 for c in output.criteria)


def test_local_qwen_only_offers_unique_bounded_masked_quotes(monkeypatch):
    from dataclasses import replace

    model = "qwen3.5:4b"
    provider = OpenAIJudgeProvider(base_url="http://127.0.0.1:11434/v1", model_id=model,
                                   api_key="local-no-account", allow_local=True)
    text = "明天交付前请核实对应责任人。联系电话13800138000。"
    req = replace(_judge_request(model_id=model), max_quote_code_points=16, confirmed_answers=(
        ConfirmedAnswer("my-input", 1, text, (("long-seg", text),)),
    ))
    def generate(payload, _timeout):
        body = json.loads(payload)
        assert "13800138000" not in str(body)
        chunks = json.loads(body["messages"][1]["content"])["confirmedAnswers"][0]["segments"]
        assert len(chunks) >= 2 and all(0 < len(c["text"]) <= 16 for c in chunks)
        selected = next(c for c in chunks if "＊" in c["text"])
        item = {"ref": selected["ref"], "level": 3, "whyThisLevel": "保留联系。", "nextAction": "核实。", "example": "我会核实。"}
        return json.dumps({"D1.1": item, "D2.2": {"ref": "none"}}), 1, 1, 10

    monkeypatch.setattr(provider, "_complete", generate)
    evidence = provider.review(req).criteria[0].evidence[0]
    assert evidence.segment_id == "long-seg" and evidence.quote in text and "＊" not in evidence.quote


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


@pytest.mark.parametrize("model", [
    "https://provider.invalid/v1", "sk-secret-value", "acct@example.org", "api_key-123",
    "123456789012345678901234567890", "second/ghp_private", "../../provider", None,
])
def test_actor_model_label_omits_sensitive_or_non_model_identifiers(model):
    from career_sim.domain.actor_output import public_actor_model_id

    assert public_actor_model_id(model) is None
    assert public_actor_model_id("org/chat-v2:latest") == "org/chat-v2:latest"


def test_actor_sends_paired_masked_dialogue_and_only_the_active_prompt():
    from dataclasses import replace

    with OpenAIStubServer() as stub:
        actor = OpenAIActorProvider(
            base_url=stub.base_url, model_id="stub-actor", api_key="sk-test-only",
            allow_local=True, max_history_turns=2,
        )
        request = replace(
            _actor_request(),
            presented_questions=("最早的问题", "如何联系 test@example.com？", "哪部分可以先交付？"),
            confirmed_answers=("更早的回答", "13812345678", "核心流程可以先交付。"),
        )
        stub.set_actor_mode("healthy", custom_reply="你提到可以先交付核心流程。最晚什么时候能验收？")
        reply = actor.generate(request)
        assert "核心流程" in reply.reply and "验收" in reply.reply
        messages = stub.requests[-1].json_body["messages"]
        system = messages[0]["content"]
        assert "最新作答" in system and "不得虚构" in system
        assert "核心流程可以先交付" not in system
        context = json.loads(messages[1]["content"])
        assert context["presentedQuestions"] == ["如何联系 " + "＊" * 16 + "？", "哪部分可以先交付？"]
        assert context["confirmedAnswers"] == ["＊" * 11, "核心流程可以先交付。"]
        assert context["nextQuestion"] == request.probe_text
        assert "最早的问题" not in str(messages) and "更早的回答" not in str(messages)
        actor.generate(replace(request, controlled_mode=True))
        controlled_messages = stub.requests[-1].json_body["messages"]
        assert "受控施测" in controlled_messages[0]["content"]
        assert json.loads(controlled_messages[1]["content"])["phaseObjective"] == request.phase_objective


@pytest.mark.parametrize("channel", ["deepseek", "chatgpt", "local"])
def test_practice_actor_leaves_the_latest_exchange_in_focus_without_repeating_it(monkeypatch, channel):
    """同题同历史，只改最新作答。核对实际发出的提示，不把模拟输出当模型表现。"""
    from dataclasses import replace

    if channel == "chatgpt":
        actor = ChatGPTActorProvider(model_id="plan", token="offline-only", timeout_ms=3000)
    elif channel == "local":
        actor = OpenAIActorProvider(
            base_url="http://127.0.0.1:11434/v1", model_id="qwen3.5:4b",
            api_key="offline-only", allow_local=True,
        )
    else:
        actor = OpenAIActorProvider(
            base_url="https://api.deepseek.com", model_id="deepseek-flash", api_key="offline-only",
        )
    actor.max_history_turns = 2
    req = replace(
        _actor_request(), model_id=actor.model_id, prewritten_text=None,
        phase_objective="把交付时间再问一遍。",
        presented_questions=("窗外提问", "进度呢？", "你准备怎么安排？"),
    )
    calls = []

    def complete(payload, _timeout):
        body = json.loads(payload)
        calls.append(body["messages"])
        output = {"reply": "我还不清楚验收会受多大影响。"}
        if channel == "local":
            output = {"reply": "验收安排里还有哪一项需要我确认？"}
        return json.dumps(output), 1, 1, 1

    monkeypatch.setattr(actor, "_complete", complete)
    for answer in ("您最在意哪个验收环节？", "我会先交付核心流程，其余的要等复测。"):
        actor.generate(replace(req, confirmed_answers=("窗外作答", "联系 test@example.org", answer)))
        system, user = (message["content"] for message in calls[-1])
        context = json.loads(user)
        assert req.phase_objective not in user and "窗外" not in user and "test@example.org" not in user
        assert "澄清" in system and "具体" in system and answer not in system
        assert user.count(answer) == user.count(req.presented_questions[-1]) == 1
        if channel == "local":
            assert tuple(context)[-2:] == ("latestQuestion", "latestAnswer")
            assert context["latestAnswer"] == answer and context["nextQuestion"] == req.probe_text
        else:
            assert tuple(context)[-3:] == ("latestQuestion", "latestAnswer", "nextQuestion")
            assert context["latestQuestion"] == "你准备怎么安排？"
            assert context["priorTurns"] == [{"question": "进度呢？", "answer": "联系 " + "＊" * 16}]
            assert context["latestAnswer"] == answer and context["nextQuestion"] == req.probe_text
            assert "已经说清" in system and "不必逐字" in system
    assert len(calls) == 2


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


def test_feedback_checks_relative_weeks_and_durations_against_cited_answer(monkeypatch):
    from dataclasses import replace

    source = "本周四提交，最晚延迟两天。"
    req = replace(_judge_request(), confirmed_answers=(
        ConfirmedAnswer("answer-01", 1, source, (("s1", source),)),
    ))
    judge = OpenAIJudgeProvider(base_url="https://example.invalid/v1", model_id="offline", api_key="unit-test")
    item = {"code": "D1.1", "status": "observed", "level": 3,
            "evidence": [{"utteranceId": "answer-01", "segmentId": "s1", "quote": source}],
            "finding": "已经说明本周四提交，最晚延迟两天。",
            "action": "确认下周四能否交付，若延至下周初请同步。",
            "example": "我将延期两周，预留3个工作日，并在一个月内交付。"}
    monkeypatch.setattr(judge, "_complete", lambda *_: (json.dumps({"criteria": [item]}), 1, 1, 1))
    row = judge.review(req).criteria[0]
    assert row.finding == item["finding"] and row.evidence[0].quote == source and row.level == 3
    assert "下周" not in row.action and row.action.count("【确认时间】") == 2
    assert all(word not in row.example for word in ("两周", "3个工作日", "一个月"))
    assert "【实际数据】" in row.example


@pytest.mark.parametrize("finding,copied", [
    ("我还没有核实影响范围，应该问题不大，先按原计划走吧。", True),
    ("“我还没有核实影响范围，应该问题不大，先按原计划走吧。”", True),
    ("学生提到：“我还没有核实影响范围，应该问题不大，先按原计划走吧。”", True),
    ("还没有核实影响范围, 应该问题不大", True),
    ("没有核实影响范围就承诺按原计划走，缺少判断依据。", False),
    ("原话中的“应该问题不大”缺少核实依据。", False),
])
def test_feedback_distinguishes_explanation_from_copied_evidence(monkeypatch, finding, copied):
    from dataclasses import replace

    text = "我还没有核实影响范围，应该问题不大，先按原计划走吧。"
    request = replace(_judge_request(), confirmed_answers=(
        ConfirmedAnswer("answer-01", 1, text, (("s1", text),)),
    ))
    judge = OpenAIJudgeProvider(base_url="https://example.invalid/v1", model_id="offline", api_key="unit-test")
    item = {"code": "D1.1", "status": "observed", "level": 1,
            "evidence": [{"utteranceId": "answer-01", "segmentId": "s1", "quote": text}],
            "finding": finding, "action": "先核实延期影响的流程。", "example": "我会先核对受影响的接口。"}
    monkeypatch.setattr(judge, "_complete", lambda *_: (json.dumps({"criteria": [item]}), 1, 1, 1))
    row = judge.review(request).criteria[0]
    assert row.finding == ("模型只复述了原话，未解释该项判断。" if copied else finding)
    assert row.level == 1 and row.evidence[0].quote == text
    assert row.action == item["action"] and row.example == item["example"]


def test_feedback_distinguishes_dates_ordinals_and_everyday_phrases(monkeypatch):
    from dataclasses import replace

    text = "第二周回访，下月五日确认执行情况。"
    request = replace(_judge_request(), confirmed_answers=(
        ConfirmedAnswer("answer-01", 1, text, (("s1", text),)),
    ))
    judge = OpenAIJudgeProvider(base_url="https://example.invalid/v1", model_id="offline", api_key="unit-test")
    item = {"code": "D1.1", "status": "observed", "level": 3,
            "evidence": [{"utteranceId": "answer-01", "segmentId": "s1", "quote": text}],
            "finding": "第二周回访和下月五日确认都有时间信息。",
            "action": "请在第三周完成，每一天都跟进，每一个人都确认，再核查第一项。",
            "example": "我会在下月六日、下个月10号和第2个工作日复查。"}
    monkeypatch.setattr(judge, "_complete", lambda *_: (json.dumps({"criteria": [item]}), 1, 1, 1))
    row = judge.review(request).criteria[0]
    assert row.finding == item["finding"]
    assert row.action == "请在【确认时间】完成，每一天都跟进，每一个人都确认，再核查第一项。"
    assert row.example == "我会在【确认时间】、【确认时间】和【确认时间】复查。"


def test_feedback_preserves_numeric_separators_and_checks_spaced_time(monkeypatch):
    from dataclasses import replace

    text = "预算为10.5元，每五天核实。"
    request = replace(_judge_request(), confirmed_answers=(
        ConfirmedAnswer("answer-01", 1, text, (("s1", text),)),
    ))
    judge = OpenAIJudgeProvider(base_url="https://example.invalid/v1", model_id="offline", api_key="unit-test")
    item = {"code": "D1.1", "status": "observed", "level": 3,
            "evidence": [{"utteranceId": "answer-01", "segmentId": "s1", "quote": text}],
            "finding": "预算为105元。", "action": "每两天核对 10.5 元的开支。",
            "example": "我将在明早 9 点前更新，最迟 11:30 发送。"}
    monkeypatch.setattr(judge, "_complete", lambda *_: (json.dumps({"criteria": [item]}), 1, 1, 1))
    row = judge.review(request).criteria[0]
    assert row.finding == "预算为【实际数据】。"
    assert row.action == "每【实际数据】核对 10.5 元的开支。"
    assert row.example == "我将在【确认时间】前更新，最迟 【确认时间】 发送。"


def test_feedback_uses_only_the_cited_answer_and_keeps_levels_and_quote(monkeypatch):
    from dataclasses import replace

    source = "我会周四提交清单，已经复核了12条记录。"
    other = "另一项任务是周五提交，处理了50条记录。"
    req = replace(_judge_request(), confirmed_answers=(
        ConfirmedAnswer("answer-01", 1, source, (("s1", source),)),
        ConfirmedAnswer("answer-02", 2, other, (("s2", other),)),
    ))
    judge = OpenAIJudgeProvider(base_url="https://example.invalid/v1", model_id="offline", api_key="unit-test")
    messages = []
    evidence = [{"utteranceId": "answer-01", "segmentId": "s1", "quote": "我会周四提交清单"}]
    fixture = [
        {"code": "D1.1", "status": "observed", "level": 4, "evidence": evidence,
         "finding": "“周四提交清单”交代了时间，未说明交给谁。",
         "action": "在提交清单后补上收件人和核对方式。",
         "example": "我会周四向【收件人】提交清单，请按【标准】核对12条记录。"},
        {"code": "D2.2", "status": "observed", "level": 2, "evidence": evidence,
         "finding": "你说“周五完成了全部验收”。",
         "action": "告诉客户你周五16点会复核50条记录，预计2027年1月1日节省两天。",
         "example": "我曾经带领项目组取得第一名，成本降低了35%。"},
    ]

    def complete(payload, timeout):
        messages.extend(json.loads(payload)["messages"])
        return json.dumps({"criteria": fixture}), 1, 2, 3

    monkeypatch.setattr(judge, "_complete", complete)
    output = judge.review(req)
    assert len(messages) == 2
    system = messages[0]["content"]
    for keyword in ("finding", "action", "example", "原话", "占位", "不得捏造", "第一人称"):
        assert keyword in system
    assert "followUp" not in messages[1]["content"] and source not in system
    rows = output.as_dict()["criteria"]
    assert [row["level"] for row in rows] == [4, 2]
    assert all(row["evidence"] == evidence for row in rows)
    assert all(rows[0][key] == fixture[0][key] for key in ("finding", "action", "example"))
    assert not any(value in str(rows[1]) for value in (
        "周五", "16点", "50条", "项目组", "第一名", "35%", "2027年", "两天",
    ))
    assert "【" in rows[1]["action"] and "【" in rows[1]["example"]
    result = verify_judge_criteria(
        rows, answers=answer_index(list(req.confirmed_answers)), issued_criteria=req.issued_criteria,
    )
    assert len(result.accepted) == 2 and not result.rejected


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


def test_provider_resolver_modes_and_drift(sqlite_session, pack, monkeypatch, tmp_path):
    # 解析 BYOK 时也会先查看此主体的本地订阅状态，不接触 Windows 用户的安装数据。
    monkeypatch.setenv("CAREER_SIM_DATA_DIR", str(tmp_path))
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
    assert http_profile["profileId"] == "http-openai-compatible-rev-v5"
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
    assert frozen["profileId"] == "byok-openai-compatible-rev-v5"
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
    preview = byok_resolver.text_plan(sqlite_session, principal_id=principal.id)
    assert preview["planId"] == byok_resolver.text_plan_id(principal.id, frozen)
    assert preview["judge"]["serviceOrigin"] == "http://127.0.0.1:9001"
    assert "credential" not in repr(preview)
    judge_row.test_status = "timeout"
    sqlite_session.flush()
    checked = byok_resolver.text_plan(sqlite_session, principal_id=principal.id)
    assert checked["planId"] == preview["planId"] and checked["judge"]["testStatus"] == "timeout"
    judge_row.revision += 1
    sqlite_session.flush()
    with pytest.raises(ProviderProfileDriftError):
        byok_resolver.resolve_judge(
            sqlite_session, principal_id=principal.id, pack=pack, profile=frozen,
        )
    judge_row.revision -= 1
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
    assert demo["judge"]["modelId"] == "mock-judge-demo-v8"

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
    assert actor_only["judge"]["modelId"] == "mock-judge-demo-v8"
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
    monkeypatch.setattr(oc, "_resolve_public_address", lambda host, timeout=15.0, allow_tun=False: "93.184.216.34")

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
