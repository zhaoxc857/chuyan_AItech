"""用例层：把发布包、会话与轮次组装成供应商请求。

依赖方向：``HTTP / Worker → 用例与事务边界 → 领域规则``。本包读 ORM、
调用 ``career_sim.content.pack`` 的只读视图与 ``career_sim.domain`` 的规则，
**不** import FastAPI。
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from typing import Any

from sqlalchemy import ColumnElement, and_, or_, select
from sqlalchemy.orm import Session

from career_sim.content.pack import ReleasePack
from career_sim.domain.engagement import assess_dialogue, confrontation, is_direct_attack
from career_sim.domain.models import (
    PromptVersion,
    Release,
    RoleVersion,
    RubricVersion,
    ScenarioVersion,
    TrainingSession,
    Turn,
    TurnState,
    Utterance,
    UtteranceKind,
    UtteranceSpeaker,
)
from career_sim.domain.session_rules import Question
from career_sim.providers.base import ActorRequest, ConfirmedAnswer, JudgeRequest
from career_sim.providers.dialogue import grounded_question


class ContentLookupError(LookupError):
    """发布内容缺失或状态不允许。"""


def release_pack_from_db(session: Session, release_id: uuid.UUID) -> ReleasePack:
    """从内容表重建发布包（与 contracts fixtures 同一份只读视图）。"""
    release = session.get(Release, release_id)
    if release is None:
        raise ContentLookupError(f"release 不存在: {release_id}")

    role_version = session.get(RoleVersion, release.role_version_id)
    scenario_version = session.get(ScenarioVersion, release.scenario_version_id)
    rubric_version = session.get(RubricVersion, release.rubric_version_id)
    prompt_version = session.get(PromptVersion, release.prompt_version_id)
    # 逐个判空：既给出可定位的错误，也让类型检查收敛到非 None。
    if role_version is None:
        raise ContentLookupError(f"release {release_id} 的 role 版本内容缺失")
    if scenario_version is None:
        raise ContentLookupError(f"release {release_id} 的 scenario 版本内容缺失")
    if rubric_version is None:
        raise ContentLookupError(f"release {release_id} 的 rubric 版本内容缺失")
    if prompt_version is None:
        raise ContentLookupError(f"release {release_id} 的 prompt 版本内容缺失")

    role = {
        "stableKey": role_version.stable_key,
        "version": role_version.version,
        "name": role_version.name,
        "identity": role_version.identity,
        "stance": role_version.stance,
        "knowledgeBoundary": role_version.knowledge_boundary,
        "emotionTone": role_version.emotion_tone,
        "probeStrategy": role_version.probe_strategy,
        "disclosableFactIds": list(role_version.disclosable_fact_ids or []),
    }
    scenario = {
        "schemaVersion": "1.0.0",
        "stableKey": scenario_version.stable_key,
        "version": scenario_version.version,
        "title": scenario_version.title,
        "summary": scenario_version.summary,
        "goal": scenario_version.goal,
        "roleStableKey": scenario_version.role_stable_key,
        "roleVersion": scenario_version.role_version,
        "publicConstraints": list(scenario_version.public_constraints or []),
        "modalitySupport": dict(scenario_version.modality_support or {}),
        "estimatedMinutes": scenario_version.estimated_minutes,
        "opening": dict(scenario_version.opening or {}),
        "phases": list(scenario_version.phases or []),
        "disclosureRules": list(scenario_version.disclosure_rules or []),
        "hiddenReferences": list(scenario_version.hidden_references or []),
        "fallbackProbes": list(scenario_version.fallback_probes or []),
        "endRules": dict(scenario_version.end_rules or {}),
        "expectedMainTurns": scenario_version.expected_main_turns,
        "criterionCandidates": list(scenario_version.criterion_candidates or []),
        "reviewStatus": scenario_version.review_status,
        "audit": dict(scenario_version.audit or {}),
    }
    rubric = {
        "schemaVersion": "1.0.0",
        "stableKey": rubric_version.stable_key,
        "version": rubric_version.version,
        "title": rubric_version.title,
        "appliesToScenarioStableKeys": list(rubric_version.applies_to_scenario_keys or []),
        "levelScale": dict(rubric_version.level_scale or {}),
        "dimensions": list(rubric_version.dimensions or []),
        "aggregation": dict(rubric_version.aggregation or {}),
        "language": rubric_version.language,
        "inputContract": rubric_version.input_contract,
        "reviewStatus": rubric_version.review_status,
        "notes": rubric_version.notes,
    }
    prompt = {
        "promptId": prompt_version.stable_key,
        "version": prompt_version.version,
        "language": prompt_version.language,
        "actor": dict(prompt_version.actor or {}),
        "judge": dict(prompt_version.judge or {}),
        "separation": dict(prompt_version.separation or {}),
    }
    published_at = release.published_at
    return ReleasePack(
        raw={
            "schemaVersion": release.schema_version,
            "releaseId": str(release.id),
            "stableKey": release.stable_key,
            "scenarioStableKey": release.scenario_stable_key,
            "roleVersion": role_version.version,
            "scenarioVersion": scenario_version.version,
            "rubricVersion": rubric_version.version,
            "promptVersion": prompt_version.version,
            "scorerPolicyVersion": release.scorer_policy_version,
            "providerProfile": dict(release.provider_profile or {}),
            "digest": release.digest,
            "content": {
                "role": role,
                "scenario": scenario,
                "rubric": rubric,
                "prompt": prompt,
                "scorerPolicy": dict(release.scorer_policy or {}),
            },
            "contentRefs": [
                {"kind": "role", "stableKey": role_version.stable_key, "version": role_version.version},
                {
                    "kind": "scenario",
                    "stableKey": scenario_version.stable_key,
                    "version": scenario_version.version,
                },
                {
                    "kind": "rubric",
                    "stableKey": rubric_version.stable_key,
                    "version": rubric_version.version,
                },
                {"kind": "prompt", "stableKey": prompt_version.stable_key, "version": prompt_version.version},
                {
                    "kind": "scorerPolicy",
                    "stableKey": f"{release.stable_key}-scorer-policy",
                    "version": release.scorer_policy_version,
                },
            ],
            "releaseStatus": release.release_status,
            "publishedAt": published_at.isoformat().replace("+00:00", "Z"),
            "review": dict(release.review or {}),
            "notice": release.notice,
        }
    )


def load_session(session: Session, session_id: uuid.UUID) -> TrainingSession:
    training = session.get(TrainingSession, session_id)
    if training is None:
        raise ContentLookupError(f"训练会话不存在: {session_id}")
    return training


def load_turn(session: Session, turn_id: uuid.UUID) -> Turn:
    turn = session.get(Turn, turn_id)
    if turn is None:
        raise ContentLookupError(f"轮次不存在: {turn_id}")
    return turn


def confirmed_answers(
    session: Session,
    training_session_id: uuid.UUID,
    *,
    include_turn_id: uuid.UUID | None = None,
) -> list[ConfirmedAnswer]:
    """按 ordinal 升序返回已确认学生作答（含服务端句段）。"""
    state_filter: ColumnElement[bool] = Turn.state.in_(
        (TurnState.COMPLETE.value, TurnState.ROLE_PENDING.value)
    )
    if include_turn_id is not None:
        state_filter = or_(
            state_filter,
            and_(
                Turn.id == include_turn_id,
                Turn.state == TurnState.FAILED.value,
            ),
        )
    rows = list(
        session.execute(
            select(Utterance, Turn.question_text, Turn.probe_key)
            .join(Turn, Utterance.turn_id == Turn.id)
            .where(
                Utterance.session_id == training_session_id,
                Utterance.kind == UtteranceKind.STUDENT_CONFIRMED.value,
                Utterance.speaker == UtteranceSpeaker.STUDENT.value,
                state_filter,
            )
            .order_by(Utterance.ordinal, Utterance.utterance_key)
        )
        .all()
    )
    answers: list[ConfirmedAnswer] = []
    for row, question, probe_key in rows:
        segments = tuple(
            (str(item.get("segmentId")), str(item.get("text")))
            for item in (row.segments or [])
            if item.get("segmentId") is not None
        )
        answers.append(
            ConfirmedAnswer(
                utterance_id=row.utterance_key,
                turn_ordinal=row.ordinal,
                text=row.text,
                segments=segments,
                question=question,
                probe_key=probe_key,
            )
        )
    return answers


def answer_index(answers: list[ConfirmedAnswer]) -> dict[str, Any]:
    from career_sim.domain.evidence import AnswerSegments

    return {
        answer.utterance_id: AnswerSegments.build(
            answer.utterance_id,
            answer.text,
            {segment_id: text for segment_id, text in answer.segments},
        )
        for answer in answers
    }


def last_warning_index(session: Session, training_id: uuid.UUID, answers: list[ConfirmedAnswer]) -> int:
    """旧版 OPEN 会话无实际提醒时，只从本轮开始设限。弃轮造成的 ordinal 空洞不能当下标。"""
    candidates = {a.turn_ordinal: i for i, a in enumerate(answers[:-1]) if is_direct_attack(a.text)}
    if candidates:
        rows = session.execute(
            select(Utterance.ordinal, Utterance.quality).where(
                Utterance.session_id == training_id, Utterance.kind == UtteranceKind.ROLE_REPLY,
                Utterance.speaker == UtteranceSpeaker.ROLE, Utterance.ordinal.in_(candidates.keys()),
            ).order_by(Utterance.ordinal.desc())
        )
        for ordinal, quality in rows:
            if isinstance(quality, dict) and quality.get("boundaryWarning") is True:
                return candidates[ordinal]
    return max(0, len(answers) - 1)


def build_actor_request(
    pack: ReleasePack,
    *,
    turn: Turn,
    answers: list[ConfirmedAnswer],
    request_key: str,
    actor_config: dict[str, Any] | None = None,
    next_question: tuple[str, Question] | None = None,
    controlled_mode: bool = False,
    boundary_start: int = 0,
) -> ActorRequest:
    """组装一次扮演调用（docs/ai-and-scoring.md §3.1 的上下文口径）。"""
    confirmed = tuple(answer.text for answer in answers)
    role = pack.role
    conflict = None if controlled_mode else confrontation(confirmed[boundary_start:], str(role.get("name", "")))
    warning = conflict is not None and conflict.stage == "warning"
    ended = conflict is not None and conflict.ended
    pause = conflict is not None and (conflict.paused or conflict.stage == "apology")
    if confirmed and conflict is not None and not conflict.active:
        # 只暂停本轮明确的整句回避。语气、短答或有理由的拒绝不阻止恢复业务。
        # 与人身攻击区分，不记警告，也不触发提前结束。
        pause = bool(assess_dialogue(confirmed[-1:])[0].streak)
    hold = warning or ended or pause
    if hold:
        # 对话暂停时不释放下一阶段的材料，也不把没问过的业务追问记为已问。
        next_question = None
    phase = pack.phase(next_question[0] if next_question else turn.phase_code)
    prompt = next_question[1] if next_question else None
    allowed = pack.allowed_facts(phase.code)
    prewritten: str | None = None
    for rule in allowed:
        if hold or rule.get("visibleFromPhase") != phase.code or (
            next_question is not None and phase.code == turn.phase_code
        ):
            continue  # 仅在进入披露阶段的那次追问使用预审话术。
        if str(rule.get("channel")) == "prewritten" and rule.get("prewrittenText"):
            prewritten = str(rule["prewrittenText"])
            break
    allowed_facts = tuple(str(rule.get("fact", "")) for rule in allowed)
    probe_text = prompt.text if prompt else None
    if prompt and prompt.kind == "probe" and not controlled_mode:
        probe_text = grounded_question(
            prompt.probe_key, prompt.text, confirmed, disclosure=prewritten, allowed_facts=allowed_facts,
        )
    effective_cfg = actor_config if actor_config is not None else pack.actor_config
    return ActorRequest(
        request_key=request_key,
        phase_code=phase.code,
        phase_name=phase.name,
        phase_objective=phase.objective,
        role_name=str(role.get("name", "")),
        role_identity=str(role.get("identity", "")),
        role_stance=str(role.get("stance", "")),
        role_knowledge_boundary=str(role.get("knowledgeBoundary", "")),
        role_emotion_tone=str(role.get("emotionTone", "")),
        allowed_facts=allowed_facts,
        prewritten_text=prewritten,
        confirmed_answers=confirmed,
        presented_questions=tuple(answer.question for answer in answers),
        controlled_mode=controlled_mode,
        probe_candidates=() if hold else (
            (prompt.probe_key,) if prompt and prompt.probe_key else phase.probe_keys
        ),
        probe_text=probe_text,
        closing=ended or len(answers) >= pack.max_completed_turns,
        end_reason="repeated_hostility" if ended else None,
        boundary_warning=warning,
        boundary_pause=pause,
        boundary_start=boundary_start,
        max_reply_chars=pack.max_reply_chars,
        model_id=str(effective_cfg.get("modelId", "")),
        temperature=float(effective_cfg.get("temperature", 0.4)),
        max_output_tokens=int(effective_cfg.get("maxOutputTokens", 400)),
        timeout_ms=int(effective_cfg.get("timeoutMs", 8000)),
    )


def presented_plan(
    request: ActorRequest, planned: tuple[str, Question] | None,
) -> tuple[str, Question] | None:
    """冻结实际出示的阶段和提问。角色生成、故障降级与离线回放共用。"""
    if request.closing:
        return None
    if request.boundary_warning or request.boundary_pause:
        return request.phase_code, Question("probe", None, "我们先把刚才那句话说清楚。")
    if planned and request.probe_text and request.probe_text != planned[1].text:
        return planned[0], replace(planned[1], text=request.probe_text)
    return planned


def _opportunity_turns(
    pack: ReleasePack, answers: list[ConfirmedAnswer],
) -> dict[str, tuple[int, ...]]:
    """用本次发布包的显式绑定定位追问，既不判定行为，也不改变下发范围。"""
    if not answers:
        return {}
    declared = {key for phase in pack.phases for key in phase.probe_keys}
    seen: set[int] = set()
    known: dict[int, str] = {}
    for answer in answers:
        turn = answer.turn_ordinal
        if type(turn) is not int or turn < 1 or turn in seen:
            return {}
        seen.add(turn)
        key = answer.probe_key
        # 开场通常没有追问编号。降级题与正式追问没有可推定的对应关系。
        if key and key in declared:
            known[turn] = key
    if not known:
        return {}

    result: dict[str, tuple[int, ...]] = {}
    for code in pack.bound_criteria:
        keys = (pack.behavior(code) or {}).get("probeKeys")
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) and k in declared for k in keys):
            continue
        turns = tuple(sorted(n for n, key in known.items() if key in keys))
        if turns or len(known) == len(seen):
            result[code] = turns
    return result


def build_judge_request(
    pack: ReleasePack,
    *,
    snapshot_id: str,
    answers: list[ConfirmedAnswer],
    request_key: str,
    approved_reference_facts: tuple[str, ...] = (),
    judge_config: dict[str, Any] | None = None,
    controlled_mode: bool = False,
) -> JudgeRequest:
    """组装一次评审调用（docs/ai-and-scoring.md §3.2 的隔离输入口径）。"""
    from career_sim.providers.base import JudgeConfig

    effective_cfg = judge_config if judge_config is not None else pack.judge_config
    return JudgeRequest(
        request_key=request_key,
        snapshot_id=snapshot_id,
        controlled_mode=controlled_mode,
        scenario_stable_key=pack.scenario_stable_key,
        scenario_title=pack.title,
        scenario_goal=str(pack.scenario.get("goal", "")),
        public_constraints=tuple(str(item) for item in pack.scenario.get("publicConstraints", [])),
        issued_criteria=pack.bound_criteria,
        rubric={
            behavior["code"]: {
                "description": behavior["description"],
                "observable": behavior["observable"],
                "anchors": dict(behavior["anchors"]),
            }
            for dimension in pack.rubric["dimensions"]
            for behavior in dimension["behaviors"]
            if behavior["code"] in pack.bound_criteria
        },
        approved_reference_facts=approved_reference_facts,
        opportunity_turns=_opportunity_turns(pack, answers),
        confirmed_answers=tuple(
            replace(answer, probe_key=None) if answer.probe_key is not None else answer
            for answer in answers
        ),
        judge=JudgeConfig(
            provider=str(effective_cfg.get("provider", "mock")),
            model_id=str(effective_cfg.get("modelId", "")),
            temperature=float(effective_cfg.get("temperature", 0.2)),
            max_output_tokens=int(effective_cfg.get("maxOutputTokens", 2048)),
            timeout_ms=int(effective_cfg.get("timeoutMs", 20000)),
        ),
        max_quote_code_points=int(pack.evidence_policy.get("maxQuoteCodePoints", 120)),
    )


def hidden_reference_texts(pack: ReleasePack) -> tuple[str, ...]:
    """隐藏判据摘要：不得出现在任何面向学生/扮演的输出中。"""
    return tuple(str(item.get("summary", "")) for item in pack.hidden_references)


__all__ = [
    "ContentLookupError",
    "answer_index",
    "build_actor_request",
    "build_judge_request",
    "confirmed_answers",
    "hidden_reference_texts",
    "last_warning_index",
    "load_session",
    "load_turn",
    "presented_plan",
    "release_pack_from_db",
]
