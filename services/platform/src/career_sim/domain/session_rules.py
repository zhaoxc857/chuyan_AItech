"""会话/轮次状态机与确定性阶段推进（领域规则）。

docs/domain-and-api.md §1 不变量 3（单轮串行、每会话至多一个未决轮次、
每次有意义的状态变更递增 revision）与 docs/ai-and-scoring.md §1
（后端拥有任务阶段、隐藏信息释放条件、轮次上限与结束规则；
模型只组织表达、提出受限追问）都在这里落地。

本模块是**纯函数**：不碰数据库、不 import FastAPI，可无环境单测。
"""

from __future__ import annotations

from dataclasses import dataclass

from career_sim.content.pack import ReleasePack
from career_sim.domain.models import (
    PENDING_TURN_STATES,
    TrainingSession,
    Turn,
    TurnQuestionKind,
    TurnState,
)
from career_sim.enums import AllowedAction, SessionState


@dataclass(frozen=True)
class Question:
    """一轮的「角色提问」：固定开场、阶段追问或故障固定追问。"""

    kind: str  # opening | probe | fallback
    probe_key: str | None
    text: str


def is_pending(state: str) -> bool:
    return state in {item.value for item in PENDING_TURN_STATES}


def can_submit(
    *,
    session_state: str,
    completed_turns: int,
    min_completed_turns: int,
    has_pending_turn: bool,
) -> bool:
    """能否提交：OPEN、无未决轮、至少 minCompletedTurns 个已完成作答。

    阶段结束后保留提交按钮，不再接受新轮；提前提交至少需要 1 个已完成作答，
    报告明确标注覆盖不足（docs/domain-and-api.md §2）。
    """
    if session_state != SessionState.OPEN.value:
        return False
    if has_pending_turn:
        return False
    return completed_turns >= max(1, min_completed_turns)


def allowed_actions(
    *,
    state: str,
    completed_turns: int = 0,
    min_completed_turns: int = 1,
    max_completed_turns: int = 8,
    pending_turn: Turn | None = None,
    can_confirm_pending: bool = True,
) -> list[str]:
    """服务端允许动作；前端只按此渲染按钮，不从本地计数推断权限。

    与 contracts/fixtures/session-detail-sample.json 的 allowedActions 口径一致：
    OPEN（未提交）→ view_status/create_turn/abandon/delete_session；
    REPORT_READY → view_report/export_report/delete_session。
    """
    actions: list[str] = []
    if state == SessionState.OPEN.value:
        actions.append(AllowedAction.VIEW_STATUS.value)
        if pending_turn is None and completed_turns < max_completed_turns:
            actions.append(AllowedAction.CREATE_TURN.value)
        if can_submit(
            session_state=state,
            completed_turns=completed_turns,
            min_completed_turns=min_completed_turns,
            has_pending_turn=pending_turn is not None,
        ):
            actions.append(AllowedAction.SUBMIT.value)
        if pending_turn is not None and (
            pending_turn.state == TurnState.TRANSCRIPT_REVIEW.value
            or (pending_turn.state == TurnState.FAILED.value and can_confirm_pending)
        ):
            actions.append(AllowedAction.CONFIRM_TURN.value)
        if pending_turn is not None and pending_turn.state in {
            TurnState.ASR_PENDING.value,
            TurnState.TRANSCRIPT_REVIEW.value,
            TurnState.FAILED.value,
        }:
            actions.append(AllowedAction.DISCARD_TURN.value)
        actions.append(AllowedAction.ABANDON.value)
        actions.append(AllowedAction.DELETE_SESSION.value)
    elif state == SessionState.SUBMITTED.value:
        actions.extend([AllowedAction.VIEW_STATUS.value, AllowedAction.DELETE_SESSION.value])
    elif state == SessionState.SCORE_FAILED.value:
        actions.extend(
            [
                AllowedAction.VIEW_STATUS.value,
                AllowedAction.RETRY_SCORE.value,
                AllowedAction.DELETE_SESSION.value,
            ]
        )
    elif state == SessionState.REPORT_READY.value:
        actions.extend(
            [
                AllowedAction.VIEW_REPORT.value,
                AllowedAction.EXPORT_REPORT.value,
                AllowedAction.DELETE_SESSION.value,
            ]
        )
    elif state == SessionState.ABANDONED.value:
        actions.extend([AllowedAction.VIEW_STATUS.value, AllowedAction.DELETE_SESSION.value])
    else:  # DELETING 及未知状态：只允许查看状态
        actions.append(AllowedAction.VIEW_STATUS.value)
    return actions


def _phase_order(pack: ReleasePack) -> dict[str, int]:
    return {phase.code: phase.order for phase in pack.phases}


def _disclosed_facts(pack: ReleasePack, phase_code: str) -> set[str]:
    return {str(rule["factId"]) for rule in pack.allowed_facts(phase_code)}


def next_phase_code(
    pack: ReleasePack,
    current_phase_code: str,
    *,
    completed_in_phase: int,
    used_probe_keys: set[str],
) -> str:
    """按阶段图的确定性 advance 规则计算下一阶段。

    ``on_condition`` 的三个条件类型：
    - ``min_completed_turns_in_phase``：本阶段已完成轮次下限；
    - ``probe_answered``：该 probeKey 已在本阶段被问过（用过的 probe 视为已答入口）；
    - ``fact_disclosed``：对应 factId 已随阶段推进变为可披露。

    任一条不满足且本阶段轮次未到 ``fallbackAfterTurns`` 时留在本阶段；
    到 ``fallbackAfterTurns`` 仍不满足也推进（保证无死分支）。
    """
    order = _phase_order(pack)
    if current_phase_code not in order:
        return current_phase_code
    phase = pack.phase(current_phase_code)
    advance = phase.advance
    if str(advance.get("type")) != "on_condition":
        return current_phase_code
    target = str(advance.get("to") or "")
    if target not in order or order[target] <= phase.order:
        return current_phase_code

    conditions = advance.get("conditions") or []
    satisfied = True
    for condition in conditions:
        kind = str(condition.get("kind"))
        value = condition.get("value")
        if kind == "min_completed_turns_in_phase" and completed_in_phase < int(value) or kind == "probe_answered" and str(value) not in used_probe_keys or (
            kind == "fact_disclosed"
            and str(value) not in _disclosed_facts(pack, current_phase_code)
        ):
            satisfied = False
    fallback_after = advance.get("fallbackAfterTurns")
    if (
        not satisfied
        and fallback_after is not None
        and completed_in_phase >= int(fallback_after)
    ):
        # 到兜底轮次仍不满足也推进：保证阶段图无死分支。
        satisfied = True
    return target if satisfied else current_phase_code


def choose_question(
    pack: ReleasePack,
    phase_code: str,
    *,
    ordinal: int,
    used_probe_keys: set[str],
    prefer_fallback: bool = False,
) -> Question:
    """为第 ``ordinal`` 轮选择角色的提问。

    - 第 1 轮：发布包的固定开场（``opening.roleText``）；
    - 之后：当前阶段第一个**还没问过**的 probe；
      全部问过则回到第一个 probe（阶段内轮次上限由 endRules 兜底）；
    - ``prefer_fallback``：供应商故障降级时用当前阶段的预审固定追问。
    """
    if ordinal <= 1:
        opening = pack.opening
        return Question(
            kind="opening",
            probe_key=None,
            text=str(opening.get("roleText") or ""),
        )

    phase = pack.phase(phase_code)
    if prefer_fallback:
        fallback = pack.fallback_probe(phase_code)
        if fallback:
            return Question(
                kind="fallback",
                probe_key=str(fallback.get("probeKey")),
                text=str(fallback.get("text") or ""),
            )

    probes = list(phase.probes)
    if not probes:
        fallback = pack.fallback_probe(phase_code)
        if fallback:
            return Question(
                kind="fallback",
                probe_key=str(fallback.get("probeKey")),
                text=str(fallback.get("text") or ""),
            )
        return Question(kind="probe", probe_key=None, text=phase.objective)

    for probe in probes:
        key = str(probe.get("probeKey"))
        if key not in used_probe_keys:
            return Question(kind="probe", probe_key=key, text=str(probe.get("text") or ""))
    first = probes[0]
    return Question(
        kind="probe",
        probe_key=str(first.get("probeKey")),
        text=str(first.get("text") or ""),
    )


def plan_question(pack: ReleasePack, answered: list[Turn]) -> tuple[str, Question] | None:
    """按有效作答数选题。调用时包含本轮待写回的作答，排除全部弃轮。"""
    if len(answered) >= pack.max_completed_turns:
        return None
    phase_code = pack.opening_phase_code
    if answered:
        current = answered[-1].phase_code
        # 角色设限或接住道歉的回应没有业务追问键。它占用一轮，但不提前触发新阶段披露。
        same_phase = [
            turn for turn in answered if turn.phase_code == current
            and not (turn.question_kind == TurnQuestionKind.PROBE and turn.probe_key is None)
        ]
        phase_code = next_phase_code(
            pack,
            current,
            completed_in_phase=len(same_phase),
            used_probe_keys={turn.probe_key for turn in same_phase if turn.probe_key},
        )
    question = choose_question(
        pack,
        phase_code,
        ordinal=len(answered) + 1,
        used_probe_keys={
            turn.probe_key for turn in answered if turn.phase_code == phase_code and turn.probe_key
        },
    )
    return phase_code, question


def phase_progress(
    pack: ReleasePack, current_phase_code: str, *, finished: bool
) -> list[dict[str, str]]:
    """阶段进度：仅公开阶段名与状态，不返回未来阶段目标细节。"""
    order = _phase_order(pack)
    current_order = order.get(current_phase_code, 0)
    result: list[dict[str, str]] = []
    for phase in pack.phases:
        if phase.order < current_order or (finished and phase.code == current_phase_code):
            status = "completed"
        elif phase.code == current_phase_code:
            status = "active"
        else:
            status = "upcoming"
        result.append({"code": phase.code, "name": phase.name, "status": status})
    return result


def turn_revision_bumped(session: TrainingSession) -> int:
    """轮次级操作后的会话 revision。"""
    return int(session.revision) + 1


__all__ = [
    "Question",
    "allowed_actions",
    "can_submit",
    "choose_question",
    "is_pending",
    "next_phase_code",
    "phase_progress",
    "plan_question",
    "turn_revision_bumped",
]
