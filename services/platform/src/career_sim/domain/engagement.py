"""从同一场已确认原话重放对话信号。情绪只指导接话，不是评审证据。"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache

from career_sim.contracts_path import require_contracts_dir


@dataclass(frozen=True)
class TurnSignal:
    kind: str
    tension: int
    streak: int


@dataclass(frozen=True)
class Confrontation:
    """普通练习的关系状态。只记行为，不记原话，也不直接用于打分。"""

    role: str
    stage: str = "clear"
    strikes: int = 0
    kind: str = "neutral"
    apologized: bool = False
    actions: int = 0

    @property
    def active(self) -> bool:
        return self.stage != "clear"

    @property
    def ended(self) -> bool:
        return self.stage == "ended"

    @property
    def paused(self) -> bool:
        return self.stage == "guarded" and self.kind in (
            "deflection", "punctuation", "dismissal", "hostility",
        )

    @property
    def streak(self) -> int:
        return self.strikes if self.stage in ("warning", "ended") else 0


@lru_cache(maxsize=1)
def _rules() -> dict[str, re.Pattern[str]]:
    path = require_contracts_dir() / "engagement.json"
    return {key: re.compile(expr) for key, expr in json.loads(path.read_text("utf-8")).items()}


def _normalize(answer: str) -> tuple[str, str]:
    line = "".join(unicodedata.normalize("NFKC", answer).split())
    return line, _rules()["ending"].sub("", line)


def confrontation(answers: tuple[str, ...], role: str) -> Confrontation:
    """从本场作答重放。只累计明确的整句攻击，每轮最多一次，结束不可逆。"""
    name = "面试官" if "面试" in role else "项目经理" if "项目经理" in role else "客户"
    # 经理看是否重新接手，客户还要看到持续跟进，面试官更在意后续交流的一致性。
    needed = {"项目经理": 1, "客户": 2, "面试官": 3}[name]
    rules = _rules()
    state = Confrontation(name)
    for answer in answers:
        _, words = _normalize(answer)
        if rules["directAttack"].match(words):
            if state.strikes:
                return Confrontation(name, "ended", 2, "hostility")
            state = Confrontation(name, "warning", 1, "hostility")
        elif state.strikes:
            # 道歉和实际补救分开记录。说过抱歉不等于已经恢复信任。
            credible = not rules["excludePositive"].search(words)
            apology = credible and bool(rules["apologyOnly"].search(words))
            action = credible and bool(rules["followThrough"].search(words))
            apologized = state.apologized or apology
            actions = state.actions + int(apologized and action)
            stage = "rebuilding" if action else "apology" if apology else "guarded"
            # 达标这轮仍接住补救，下轮再恢复正常交流。
            state = Confrontation(
                name, stage, int(actions < needed), assess_dialogue((answer,))[0].kind, apologized, actions,
            )
        elif state.active:
            state = Confrontation(name)
    return state


def assess_dialogue(answers: tuple[str, ...]) -> tuple[TurnSignal, ...]:
    """只对高把握的整句作判定。短答、异议以及解释性拒绝都可以自然接话。"""
    rules = _rules()
    events = []
    tension = streak = 0
    for answer in answers:
        line, words = _normalize(answer)
        if rules["punctuation"].match(line):
            kind = "punctuation"
        elif rules["directAttack"].match(words) or rules["hostility"].match(words):
            kind = "hostility"
        elif rules["dismissal"].match(words):
            kind = "dismissal"
        elif rules["deflection"].match(words):
            kind = "deflection"
        else:
            kind = "neutral"
            # 拒绝整项请求时，单独核实后续替代行动，不能把“不能承诺”算成承诺。
            limit = rules["boundary"].search(line)
            alternative = line[limit.end():] if limit else ""
            if (limit and rules["action"].search(alternative)
                    and not rules["excludePositive"].search(line.replace("不能", ""))):
                kind = "repair" if tension else "boundary"
            elif not limit and rules["action"].search(line) and not rules["excludePositive"].search(line):
                if tension and (rules["apology"].search(line) or rules["concern"].search(line)):
                    kind = "repair"
                elif rules["concern"].search(line):
                    kind = "constructive"
            tension = max(0, tension - (2 if kind == "repair" else 1)) if line else 0
            streak = 0
            events.append(TurnSignal(kind, tension, streak))
            continue
        tension = min(3, tension + (2 if kind == "hostility" else 1))
        streak += 1
        events.append(TurnSignal(kind, tension, streak))
    return tuple(events)


def is_direct_attack(answer: str) -> bool:
    """只认完整原句，避免把转述、引用或反驳误作攻击。"""
    return bool(_rules()["directAttack"].match(_normalize(answer)[1]))


def only_avoidance(answers: tuple[str, ...], *, legacy: bool = False) -> bool:
    """独立核对原话。只有明确的推拒、攻击或多轮未回应才足以判断回避。"""
    if not answers:
        return False
    signals = assess_dialogue(answers)
    if legacy and any(
        s.kind == "hostility" and not _rules()["hostility"].match(_normalize(answer)[1])
        for answer, s in zip(answers, signals, strict=True)
    ):
        return False
    if len(signals) == 1:
        return signals[0].kind in ("dismissal", "hostility")
    return all(s.kind in ("dismissal", "deflection", "punctuation", "hostility") for s in signals)
