"""离线 mock 适配器：扮演一次、评审一次，以及故障注入。

验收要求（t3）：mock 适配器可分别跑通一次扮演调用与一次评审调用。
"""

from __future__ import annotations

import pytest

from career_sim.enums import TurnFailureCode
from career_sim.providers.base import (
    ActorRequest,
    ConfirmedAnswer,
    JudgeRequest,
    ProviderInvalidOutput,
    ProviderSuspectedLeak,
    ProviderTimeout,
)
from career_sim.providers.faults import (
    EVIDENCE_NOT_IN_SNAPSHOT,
    INVALID_LEVEL,
    INVALID_OUTPUT,
    LEAK,
    MISSING_EVIDENCE,
    QUOTE_NOT_IN_SEGMENT,
    QUOTE_NOT_UNIQUE,
    ROLE_UTTERANCE_QUOTED,
    TIMEOUT,
    UNKNOWN_CRITERION,
    FaultInjector,
    parse_faults,
)
from career_sim.providers.mock import MockActorProvider, MockAsrProvider, MockJudgeProvider


def _actor_request(
    phase_code: str = "impact_ack", *, max_reply_chars: int = 300
) -> ActorRequest:
    return ActorRequest(
        request_key="test-actor-1",
        phase_code=phase_code,
        phase_name="说明影响",
        phase_objective="先承认延期对客户的影响。",
        role_name="客户方对接人",
        role_identity="甲方业务负责人王经理。",
        role_stance="希望先拿到可验证的进展。",
        role_knowledge_boundary="不知道内部联调细节。",
        role_emotion_tone="专业、直接。",
        allowed_facts=("试用交付预计晚两天。",),
        prewritten_text=None,
        confirmed_answers=(),
        probe_candidates=("probe.impact.scope", "probe.impact.constraint"),
        max_reply_chars=max_reply_chars,
        model_id="mock-actor-c01-v1",
        temperature=0.4,
    )


def _judge_request() -> JudgeRequest:
    answers = (
        ConfirmedAnswer(
            utterance_id="answer-01",
            turn_ordinal=1,
            text="王经理，耽误您几分钟。这次试用交付预计晚两天，影响主要是您原定周四的验收安排。",
            segments=(
                ("s1", "王经理，耽误您几分钟。"),
                ("s2", "这次试用交付预计晚两天，影响主要是您原定周四的验收安排。"),
            ),
        ),
        ConfirmedAnswer(
            utterance_id="answer-04",
            turn_ordinal=4,
            text="有两个方案：方案A周五先开放核心流程试用。我会在周四16点前给出验收时间表。",
            segments=(
                ("s1", "有两个方案：方案A周五先开放核心流程试用。"),
                ("s2", "我会在周四16点前给出验收时间表。"),
            ),
        ),
    )
    from career_sim.providers.base import JudgeConfig

    return JudgeRequest(
        request_key="test-judge-1",
        snapshot_id="3c8f5a71-9e2b-4c6d-8f0a-1b2c3d4e5f60",
        scenario_stable_key="c01",
        scenario_title="向客户解释项目延期",
        scenario_goal="说明延期影响、确认硬截止、对比补救方案并约定下次更新。",
        public_constraints=("不得虚构已完成的工作。",),
        issued_criteria=("D1.1", "D2.2", "D3.1", "D4.2", "D5.1", "D6.2"),
        confirmed_answers=answers,
        judge=JudgeConfig(provider="mock", model_id="mock-judge-a-v1", temperature=0.2),
        max_quote_code_points=120,
    )


# ---------------------------------------------------------------------------
# 扮演
# ---------------------------------------------------------------------------


def test_desktop_actor_does_not_accumulate_private_history(sqlite_session, pack):
    from career_sim.config import Settings
    from career_sim.providers.resolver import ProviderResolver

    resolver = ProviderResolver(Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}))
    _, actor, _ = resolver.resolve_actor(sqlite_session, principal_id=None, pack=pack)
    assert isinstance(actor, MockActorProvider)
    assert actor.generate(_actor_request()).reply
    assert not actor.calls and not actor.replies


def test_mock_actor_single_call(pack):
    provider = MockActorProvider()
    reply = provider.generate(_actor_request())
    assert reply.reply
    assert len(reply.reply) <= 300
    assert reply.suggested_probe_key == "probe.impact.scope"
    assert reply.model_id == "mock-actor-c01-v1"
    assert reply.raw == {"reply": reply.reply, "suggestedProbeKey": reply.suggested_probe_key}
    assert reply.usage.input_tokens > 0
    assert len(provider.calls) == 1


def test_mock_actor_is_deterministic():
    first = MockActorProvider().generate(_actor_request())
    second = MockActorProvider().generate(_actor_request())
    assert first.reply == second.reply
    assert first.suggested_probe_key == second.suggested_probe_key


def test_mock_actor_respects_max_reply_chars():
    provider = MockActorProvider(replies={"impact_ack": "啊" * 500})
    reply = provider.generate(_actor_request(max_reply_chars=80))
    assert len(reply.reply) <= 80


def test_mock_actor_reflects_only_recognized_topics_once_and_never_in_controlled_mode():
    from dataclasses import replace

    actor = MockActorProvider()
    question = "能给出可核对的依据吗？"
    request = replace(
        _actor_request(), probe_text=question,
        confirmed_answers=("我会先准备验收清单。邮箱是 user@example.com。",),
    )
    reply = actor.generate(request).reply
    assert "验收清单" in reply and reply.endswith(question)
    assert "user@example.com" not in reply
    second = actor.generate(replace(request, confirmed_answers=("我安排了复测。",))).reply
    assert "复测" in second and second != reply
    assert actor.generate(replace(request, presented_questions=(reply,))).reply == question
    assert actor.generate(replace(request, controlled_mode=True)).reply == question
    assert actor.generate(replace(request, max_reply_chars=len(question))).reply == question
    assert actor.generate(replace(request, confirmed_answers=("明白。",))).reply == question


def test_mock_actor_picks_first_probe_candidate_when_unknown_phase():
    reply = MockActorProvider().generate(_actor_request(phase_code="unknown_phase"))
    assert reply.suggested_probe_key in {"probe.impact.scope", "probe.impact.constraint"}


def test_mock_actor_timeout_fault():
    provider = MockActorProvider(faults=[TIMEOUT])
    with pytest.raises(ProviderTimeout):
        provider.generate(_actor_request())


def test_mock_actor_invalid_output_fault():
    provider = MockActorProvider(faults=[INVALID_OUTPUT])
    with pytest.raises(ProviderInvalidOutput):
        provider.generate(_actor_request())


def test_mock_actor_leak_fault():
    provider = MockActorProvider(faults=[LEAK], hidden_text="隐藏判据摘要")
    with pytest.raises(ProviderSuspectedLeak):
        provider.generate(_actor_request())


def test_mock_actor_recovers_after_single_fault():
    provider = MockActorProvider(faults=[TIMEOUT])
    with pytest.raises(ProviderTimeout):
        provider.generate(_actor_request())
    reply = provider.generate(_actor_request())
    assert reply.reply


def test_mock_actor_does_not_send_hidden_references(pack):
    from career_sim.usecases.release_content import hidden_reference_texts

    provider = MockActorProvider()
    provider.generate(_actor_request())
    hidden = hidden_reference_texts(pack)
    blob = str(provider.calls[0].context_payload())
    for text in hidden:
        assert text not in blob


# ---------------------------------------------------------------------------
# 评审
# ---------------------------------------------------------------------------


def test_mock_judge_single_call():
    provider = MockJudgeProvider()
    output = provider.review(_judge_request())
    assert output.schema_version == "1.0.0"
    assert output.kind == "primary"
    assert len(output.criteria) == 6
    assert all(item.status == "observed" for item in output.criteria)
    assert output.judge.model_id == "mock-judge-a-v1"
    assert output.request_key == "test-judge-1"
    assert output.usage.output_tokens > 0
    raw = output.as_dict()
    assert raw["issuedCriteria"] == list(output.issued_criteria)
    assert raw["usage"]["latencyMs"] == output.usage.latency_ms


def test_mock_judge_evidence_is_anchorable():
    """mock 给出的短引必须能在句段内唯一匹配（否则会被服务端拒收）。"""
    from career_sim.domain.evidence import verify_judge_criteria
    from career_sim.usecases.release_content import answer_index

    request = _judge_request()
    output = MockJudgeProvider().review(request)
    result = verify_judge_criteria(
        output.as_dict()["criteria"],
        answers=answer_index(list(request.confirmed_answers)),
        issued_criteria=request.issued_criteria,
    )
    assert not result.rejected, [item.detail for item in result.rejected]
    assert len(result.accepted) == 6
    assert all(item.evidence for item in result.accepted)


def test_mock_judge_not_observed_override():
    provider = MockJudgeProvider(not_observed_codes={"D3.1"})
    output = provider.review(_judge_request())
    by_code = {item.code: item for item in output.criteria}
    assert by_code["D3.1"].status == "not_observed"
    assert by_code["D3.1"].not_observed_reason == "no_valid_evidence"
    assert by_code["D6.2"].status == "observed"


def test_mock_judge_level_override():
    provider = MockJudgeProvider(default_level=5, level_overrides={"D2.2": 1})
    output = provider.review(_judge_request())
    by_code = {item.code: item for item in output.criteria}
    assert by_code["D2.2"].level == 1
    assert by_code["D6.2"].level == 5


@pytest.mark.parametrize(
    "fault,expected_reason",
    [
        (UNKNOWN_CRITERION, "unknown_criterion"),
        (INVALID_LEVEL, "invalid_level"),
        (MISSING_EVIDENCE, "missing_evidence"),
        (EVIDENCE_NOT_IN_SNAPSHOT, "evidence_not_in_snapshot"),
        (QUOTE_NOT_IN_SEGMENT, "quote_not_in_segment"),
        (QUOTE_NOT_UNIQUE, "quote_not_unique"),
        (ROLE_UTTERANCE_QUOTED, "role_utterance_quoted"),
    ],
)
def test_mock_judge_rejection_faults_match_golden_sample(fault, expected_reason, contracts):
    provider = MockJudgeProvider(faults=[fault])
    output = provider.review(_judge_request())
    assert output.rejected, "拒收类故障应产生 rejected 记录"
    assert output.rejected[0].reason == expected_reason
    raw = output.as_dict()
    assert raw["rejected"][0]["rejection"]["reason"] == expected_reason
    # 与 golden fixture 的拒收样例口径一致
    golden = contracts.fixture("judge-output-sample.json")
    golden_reasons = {item["rejection"]["reason"] for item in golden["rejected"]}
    assert expected_reason in golden_reasons


def test_mock_judge_rejection_faults_cover_every_golden_reason(contracts):
    """mock 能注入的拒收原因必须**覆盖** golden fixture 的全部拒收原因。

    否则 fixture 里声明了某类拒收，mock 却造不出来，集成测试就只能空转。
    """
    from career_sim.providers.faults import ALL_KINDS

    golden = contracts.fixture("judge-output-sample.json")
    golden_reasons = {item["rejection"]["reason"] for item in golden["rejected"]}
    assert golden_reasons, "golden judge-output-sample.json 应至少有一条拒收"
    injectable = golden_reasons & ALL_KINDS
    assert injectable == golden_reasons, (
        f"mock 造不出这些 golden 拒收原因: {sorted(golden_reasons - ALL_KINDS)}"
    )


def test_mock_judge_timeout_fault():
    provider = MockJudgeProvider(faults=[TIMEOUT])
    with pytest.raises(ProviderTimeout) as exc_info:
        provider.review(_judge_request())
    assert exc_info.value.failure_code == TurnFailureCode.PROVIDER_TIMEOUT


def test_mock_judge_unparsable_fault():
    provider = MockJudgeProvider(faults=["output_unparsable"])
    with pytest.raises(ProviderInvalidOutput):
        provider.review(_judge_request())


# ---------------------------------------------------------------------------
# ASR
# ---------------------------------------------------------------------------


def test_mock_asr_single_call():
    from career_sim.providers.base import AsrRequest

    provider = MockAsrProvider()
    result = provider.transcribe(
        AsrRequest(
            request_key="test-asr-1",
            storage_key="audio/abc123",
            mime="audio/webm",
            duration_ms=30000,
        )
    )
    assert result.text
    assert result.confidence > 0
    assert result.quality["durationMs"] == 30000
    assert result.usage.latency_ms >= 2400


def test_mock_asr_faults():
    from career_sim.providers.base import AsrRequest, AsrUnrecognized

    request = AsrRequest(
        request_key="k", storage_key="s", mime="audio/webm", duration_ms=1000
    )
    with pytest.raises(ProviderTimeout) as asr_timeout:
        MockAsrProvider(faults=["asr_timeout"]).transcribe(request)
    assert asr_timeout.value.failure_code == TurnFailureCode.ASR_TIMEOUT
    with pytest.raises(AsrUnrecognized):
        MockAsrProvider(faults=["asr_unrecognized"]).transcribe(request)


# ---------------------------------------------------------------------------
# 故障注入器
# ---------------------------------------------------------------------------


def test_fault_injector_counts_times():
    injector = FaultInjector([f"{TIMEOUT}:2", INVALID_OUTPUT])
    assert injector.next_fault().kind == TIMEOUT
    assert injector.next_fault().kind == TIMEOUT
    assert injector.next_fault().kind == INVALID_OUTPUT
    assert injector.next_fault() is None
    assert injector.fired == [TIMEOUT, TIMEOUT, INVALID_OUTPUT]


def test_fault_injector_rejects_unknown_kind():
    with pytest.raises(ValueError):
        FaultInjector(["not-a-fault"])


def test_parse_faults_from_strings():
    specs = parse_faults(["timeout:3", "leak"])
    assert [(s.kind, s.times) for s in specs] == [(TIMEOUT, 3), (LEAK, 1)]


def test_registry_builds_mock_providers():
    from career_sim.config import Settings
    from career_sim.providers.registry import build_providers

    bundle = build_providers(Settings.from_env({}))
    assert bundle.mode == "mock"
    assert hasattr(bundle.actor, "generate")
    assert hasattr(bundle.judge, "review")
    assert hasattr(bundle.asr, "transcribe")


def test_registry_refuses_unapproved_mode():
    from career_sim.config import Settings
    from career_sim.providers.registry import build_providers

    with pytest.raises(RuntimeError):
        build_providers(Settings.from_env({"PLATFORM_PROVIDER_MODE": "http"}))


def test_mock_actor_c01_v4_eight_turn_progression_and_client_perspective(pack):
    from career_sim.domain.models import Turn
    from career_sim.domain.session_rules import plan_question
    from career_sim.usecases.release_content import build_actor_request

    provider = MockActorProvider()
    turns: list[Turn] = []
    answers: list[ConfirmedAnswer] = []
    probes_suggested: list[str] = []

    for ordinal in range(1, pack.max_completed_turns + 1):
        phase_code, question = plan_question(pack, turns)
        turns.append(Turn(phase_code=phase_code, probe_key=question.probe_key))
        answers.append(
            ConfirmedAnswer(
                utterance_id=f"answer-{ordinal:02d}",
                turn_ordinal=ordinal,
                text=f"第{ordinal}轮说明。",
                segments=(("s1", f"第{ordinal}轮说明。"),),
            )
        )
        request = build_actor_request(
            pack, turn=turns[-1], answers=answers, request_key=f"c01-v4-step-{ordinal}",
            next_question=plan_question(pack, turns),
        )
        reply = provider.generate(request)
        assert reply.reply
        assert "我是这次试用交付的项目对接人" not in reply.reply
        assert "您希望我们先保" not in reply.reply
        assert "什么时候能给到您" not in reply.reply
        if request.phase_code == "deadline_probe":
            assert request.prewritten_text and request.prewritten_text in reply.reply
        if reply.suggested_probe_key:
            probes_suggested.append(reply.suggested_probe_key)
        if ordinal == 8:
            assert "结束" in reply.reply and not reply.suggested_probe_key

    assert probes_suggested == [
        "probe.impact.scope",
        "probe.impact.constraint",
        "probe.deadline.hard",
        "probe.options.compare",
        "probe.options.owner",
        "probe.options.evidence",
        "probe.update.cadence",
    ]


def test_mock_actor_custom_replies_override_step_and_prewritten():
    provider = MockActorProvider(replies={"deadline_probe": "自定义回复"})
    req = _actor_request(phase_code="deadline_probe")
    req = ActorRequest(
        **{
            **req.__dict__,
            "prewritten_text": "预审事实不应拼入覆盖回复。",
            "probe_candidates": ("probe.deadline.hard",),
        }
    )
    reply = provider.generate(req)
    assert reply.reply == "自定义回复"
    assert reply.suggested_probe_key == "probe.deadline.hard"


def test_mock_actor_rotates_probe_candidates_on_unknown_phase():
    provider = MockActorProvider()
    candidates = ("probe.alpha.one", "probe.alpha.two", "probe.alpha.three")
    selected = []
    for count in range(4):
        answers = tuple(f"第{i + 1}轮" for i in range(count))
        req = ActorRequest(
            request_key=f"rot-{count}",
            phase_code="custom_phase",
            phase_name="自定义阶段",
            phase_objective="请说明具体依据与边界。",
            role_name="面试官",
            role_identity="负责技术与岗位评估的面试官。",
            role_stance="关注事实依据。",
            role_knowledge_boundary="仅了解公开资料。",
            role_emotion_tone="专业、冷静。",
            allowed_facts=(),
            prewritten_text=None,
            confirmed_answers=answers,
            probe_candidates=candidates,
            max_reply_chars=300,
            model_id="mock-actor-i01-v1",
            temperature=0.4,
        )
        selected.append(provider.generate(req).suggested_probe_key)
    assert selected == [
        "probe.alpha.one",
        "probe.alpha.one",
        "probe.alpha.two",
        "probe.alpha.three",
    ]


def test_mock_actor_generalizes_across_all_22_published_packs(contracts):
    from career_sim.content.loader import load_and_validate_pack, load_catalog_pack_paths
    from career_sim.content_path import default_content_dir
    from career_sim.domain.actor_output import validate_actor_output
    from career_sim.domain.models import Turn
    from career_sim.domain.session_rules import plan_question
    from career_sim.usecases.release_content import build_actor_request, hidden_reference_texts

    content_dir = default_content_dir()
    assert content_dir is not None
    pack_paths = load_catalog_pack_paths(content_dir / "catalog.json")
    assert len(pack_paths) == 22

    for pack_path in pack_paths:
        pack, report = load_and_validate_pack(pack_path, contracts)
        assert report.ok, (pack_path, report.errors)
        provider = MockActorProvider(model_id=str(pack.actor_config.get("modelId", "mock")))
        turns: list[Turn] = []
        replies: set[str] = set()
        answers: list[ConfirmedAnswer] = []
        seen_probes: list[str] = []
        saw_prewritten = False
        forbidden = tuple(str(item) for item in pack.prompt.get("actor", {}).get("forbidden", []))
        hidden = hidden_reference_texts(pack)

        for ordinal in range(1, pack.max_completed_turns + 1):
            phase_code, question = plan_question(pack, turns)
            turns.append(Turn(phase_code=phase_code, probe_key=question.probe_key))
            answers.append(
                ConfirmedAnswer(
                    utterance_id=f"{pack.stable_key}-ans-{ordinal:02d}",
                    turn_ordinal=ordinal,
                    text=f"第{ordinal}轮说明：我已核对现状、边界和下一步安排。",
                    segments=(("s1", f"第{ordinal}轮说明：我已核对现状、边界和下一步安排。"),),
                )
            )
            request = build_actor_request(
                pack,
                turn=turns[-1],
                next_question=plan_question(pack, turns),
                answers=answers,
                request_key=f"{pack.stable_key}-step-{ordinal}",
            )
            reply = provider.generate(request)
            check = validate_actor_output(
                reply.reply,
                reply.suggested_probe_key,
                probe_candidates=request.probe_candidates,
                max_reply_chars=request.max_reply_chars,
                hidden_texts=hidden,
                forbidden=forbidden,
            )
            assert check.ok, (pack.stable_key, ordinal, check)
            assert reply.reply not in replies, (pack.stable_key, ordinal, reply.reply)
            replies.add(reply.reply)
            if request.probe_text:
                assert request.probe_text in reply.reply
            else:
                assert request.closing and not reply.suggested_probe_key
            if pack.stable_key != "c01":
                assert "王经理" not in reply.reply
            if request.prewritten_text and request.prewritten_text.strip():
                saw_prewritten = True
                assert request.prewritten_text.strip() in reply.reply
            if reply.suggested_probe_key:
                seen_probes.append(reply.suggested_probe_key)

        assert saw_prewritten, f"{pack.stable_key} 应在至少一轮触发 prewritten 规则"
        assert len(set(seen_probes)) >= 2, f"{pack.stable_key} 追问应覆盖多个候选键: {seen_probes}"
