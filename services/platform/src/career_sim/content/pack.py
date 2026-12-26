"""发布包内容对象。

提供对 ``contracts/fixtures/c01-release-pack.json`` 结构的只读访问，
供 seed、扮演/评审请求组装与内容校验使用。**不**复制业务规则：
阶段推进、结束规则、证据锚定与聚合都在各自的领域模块实现。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from career_sim.textutil import normalize_text


class PackError(ValueError):
    """发布包结构或内容不合法。"""


def canonical(value: Any) -> str:
    """JCS 等价规范化（键排序 + 紧凑分隔符 + 不转义非 ASCII）。

    与 contracts/tools/pack_digest.py 的算法保持一致，用于复算 digest。
    """
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, list):
        return "[" + ",".join(canonical(item) for item in value) + "]"
    if isinstance(value, dict):
        parts = []
        for key in sorted(value.keys()):
            parts.append(json.dumps(key, ensure_ascii=False) + ":" + canonical(value[key]))
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"不支持的类型: {type(value).__name__}")


def digest_of(pack: dict[str, Any] | ReleasePack) -> str:
    """发布包 digest；接受原始 dict 或 ``ReleasePack``。"""
    content = pack.get("content") if isinstance(pack, dict) else pack.content
    return "sha256:" + hashlib.sha256(canonical(content).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class Phase:
    code: str
    order: int
    name: str
    objective: str
    min_turns: int
    max_turns: int
    probes: tuple[dict[str, Any], ...]
    advance: dict[str, Any]
    terminal: bool

    @property
    def probe_keys(self) -> tuple[str, ...]:
        return tuple(str(p.get("probeKey")) for p in self.probes if p.get("probeKey"))


@dataclass(frozen=True)
class ReleasePack:
    """一个冻结的发布包（不可变）。"""

    raw: dict[str, Any]

    # ---- 顶层 ---------------------------------------------------------
    @property
    def schema_version(self) -> str:
        return str(self.raw["schemaVersion"])

    @property
    def release_id(self) -> str:
        return str(self.raw["releaseId"])

    @property
    def stable_key(self) -> str:
        return str(self.raw["stableKey"])

    @property
    def scenario_stable_key(self) -> str:
        return str(self.raw["scenarioStableKey"])

    @property
    def role_version(self) -> int:
        return int(self.raw["roleVersion"])

    @property
    def scenario_version(self) -> int:
        return int(self.raw["scenarioVersion"])

    @property
    def rubric_version(self) -> int:
        return int(self.raw["rubricVersion"])

    @property
    def prompt_version(self) -> str:
        return str(self.raw["promptVersion"])

    @property
    def scorer_policy_version(self) -> str:
        return str(self.raw["scorerPolicyVersion"])

    @property
    def provider_profile(self) -> dict[str, Any]:
        return dict(self.raw["providerProfile"])

    @property
    def digest(self) -> str:
        return str(self.raw["digest"])

    @property
    def release_status(self) -> str:
        return str(self.raw["releaseStatus"])

    @property
    def published_at(self) -> str:
        return str(self.raw["publishedAt"])

    @property
    def notice(self) -> str | None:
        notice = self.raw.get("notice")
        return str(notice) if notice else None

    @property
    def content(self) -> dict[str, Any]:
        return dict(self.raw["content"])

    # ---- 内容 ---------------------------------------------------------
    @property
    def role(self) -> dict[str, Any]:
        return dict(self.raw["content"]["role"])

    @property
    def scenario(self) -> dict[str, Any]:
        return dict(self.raw["content"]["scenario"])

    @property
    def rubric(self) -> dict[str, Any]:
        return dict(self.raw["content"]["rubric"])

    @property
    def prompt(self) -> dict[str, Any]:
        return dict(self.raw["content"]["prompt"])

    @property
    def scorer_policy(self) -> dict[str, Any]:
        return dict(self.raw["content"]["scorerPolicy"])

    # ---- 角色 ---------------------------------------------------------
    @property
    def role_stable_key(self) -> str:
        return str(self.role["stableKey"])

    @property
    def role_name(self) -> str:
        return str(self.role["name"])

    # ---- 阶段 ---------------------------------------------------------
    @property
    def phases(self) -> tuple[Phase, ...]:
        raw_phases = list(self.scenario.get("phases", []))
        result = [
            Phase(
                code=str(item["code"]),
                order=int(item["order"]),
                name=str(item["name"]),
                objective=str(item["objective"]),
                min_turns=int(item.get("minTurns", 1)),
                max_turns=int(item.get("maxTurns", 1)),
                probes=tuple(item.get("probes", [])),
                advance=dict(item.get("advance", {})),
                terminal=bool(item.get("terminal", False)),
            )
            for item in raw_phases
        ]
        result.sort(key=lambda phase: phase.order)
        return tuple(result)

    def phase(self, code: str) -> Phase:
        for phase in self.phases:
            if phase.code == code:
                return phase
        raise PackError(f"阶段不存在: {code}")

    @property
    def opening(self) -> dict[str, Any]:
        return dict(self.scenario.get("opening", {}))

    @property
    def opening_phase_code(self) -> str:
        return str(self.opening["phaseCode"])

    # ---- 披露规则 -----------------------------------------------------
    @property
    def disclosure_rules(self) -> tuple[dict[str, Any], ...]:
        return tuple(self.scenario.get("disclosureRules", []))

    def allowed_facts(self, phase_code: str) -> tuple[dict[str, Any], ...]:
        """当前阶段允许披露的参考事实（按 visibleFromPhase 判定）。"""
        order = {phase.code: phase.order for phase in self.phases}
        current = order.get(phase_code)
        if current is None:
            raise PackError(f"阶段不存在: {phase_code}")
        allowed = []
        for rule in self.disclosure_rules:
            visible_from = str(rule.get("visibleFromPhase", ""))
            if visible_from in order and order[visible_from] <= current:
                allowed.append(rule)
        return tuple(allowed)

    @property
    def hidden_references(self) -> tuple[dict[str, Any], ...]:
        return tuple(self.scenario.get("hiddenReferences", []))

    # ---- 追问 ---------------------------------------------------------
    @property
    def fallback_probes(self) -> tuple[dict[str, Any], ...]:
        return tuple(self.scenario.get("fallbackProbes", []))

    def fallback_probe(self, phase_code: str) -> dict[str, Any] | None:
        for probe in self.fallback_probes:
            if str(probe.get("phaseCode")) == phase_code:
                return dict(probe)
        return None

    def probe(self, probe_key: str) -> dict[str, Any] | None:
        for phase in self.phases:
            for probe in phase.probes:
                if str(probe.get("probeKey")) == probe_key:
                    return dict(probe)
        return None

    # ---- 结束规则 -----------------------------------------------------
    @property
    def end_rules(self) -> dict[str, Any]:
        return dict(self.scenario.get("endRules", {}))

    @property
    def max_completed_turns(self) -> int:
        return int(self.end_rules.get("maxCompletedTurns", 8))

    @property
    def min_completed_turns(self) -> int:
        return int(self.end_rules.get("minCompletedTurns", 1))

    @property
    def terminal_phase(self) -> str:
        return str(self.end_rules.get("terminalPhase", self.phases[-1].code))

    @property
    def time_limit_minutes(self) -> int:
        return int(self.end_rules.get("timeLimitMinutes", 60))

    @property
    def allow_early_submit(self) -> bool:
        return bool(self.end_rules.get("allowEarlySubmit", True))

    @property
    def early_submit_from_phase(self) -> str | None:
        value = self.end_rules.get("earlySubmitFromPhase")
        return str(value) if value else None

    # ---- 量规 ---------------------------------------------------------
    @property
    def dimensions(self) -> tuple[dict[str, Any], ...]:
        return tuple(self.rubric.get("dimensions", []))

    def dimension(self, code: str) -> dict[str, Any] | None:
        for dimension in self.dimensions:
            if str(dimension.get("code")) == code:
                return dict(dimension)
        return None

    def behavior(self, code: str) -> dict[str, Any] | None:
        for dimension in self.dimensions:
            for behavior in dimension.get("behaviors", []):
                if str(behavior.get("code")) == code:
                    return dict(behavior)
        return None

    @property
    def bound_criteria(self) -> tuple[str, ...]:
        """本任务绑定的指标（bound=true），评审只对这些 code 输出。"""
        codes: list[str] = []
        for dimension in self.dimensions:
            for behavior in dimension.get("behaviors", []):
                if behavior.get("bound") is True:
                    codes.append(str(behavior["code"]))
        return tuple(codes)

    @property
    def required_criteria(self) -> tuple[str, ...]:
        codes: list[str] = []
        for dimension in self.dimensions:
            for behavior in dimension.get("behaviors", []):
                if behavior.get("required") is True:
                    codes.append(str(behavior["code"]))
        return tuple(codes)

    @property
    def comparison_group(self) -> str:
        for dimension in self.dimensions:
            group = dimension.get("comparisonGroup")
            if group:
                return str(group)
        return ""

    # ---- 提示与策略 ---------------------------------------------------
    @property
    def actor_prompt(self) -> dict[str, Any]:
        return dict(self.prompt.get("actor", {}))

    @property
    def judge_prompt(self) -> dict[str, Any]:
        return dict(self.prompt.get("judge", {}))

    @property
    def max_reply_chars(self) -> int:
        return int(self.actor_prompt.get("maxReplyChars", 300))

    @property
    def sampling_policy(self) -> dict[str, Any]:
        return dict(self.scorer_policy.get("sampling", {}))

    @property
    def evidence_policy(self) -> dict[str, Any]:
        return dict(self.scorer_policy.get("evidence", {}))

    @property
    def aggregation_policy(self) -> dict[str, Any]:
        return dict(self.scorer_policy.get("aggregation", {}))

    @property
    def retry_policy(self) -> dict[str, Any]:
        return dict(self.scorer_policy.get("retry", {}))

    # ---- 供应商 -------------------------------------------------------
    @property
    def actor_config(self) -> dict[str, Any]:
        return dict(self.provider_profile.get("actor", {}))

    @property
    def judge_config(self) -> dict[str, Any]:
        return dict(self.provider_profile.get("judge", {}))

    @property
    def asr_config(self) -> dict[str, Any]:
        return dict(self.provider_profile.get("asr", {}))

    @property
    def provider_status(self) -> str:
        return str(self.provider_profile.get("status", ""))

    @property
    def is_simulated(self) -> bool:
        return self.provider_status == "simulated"

    # ---- 派生 ---------------------------------------------------------
    @property
    def title(self) -> str:
        return str(self.scenario.get("title", self.stable_key))

    @property
    def estimated_minutes(self) -> int:
        return int(self.scenario.get("estimatedMinutes", 8))

    @property
    def modality_support(self) -> dict[str, bool]:
        return {
            "text": bool(self.scenario.get("modalitySupport", {}).get("text", True)),
            "voice": bool(self.scenario.get("modalitySupport", {}).get("voice", False)),
        }

    def iteration(self) -> Iterator[dict[str, Any]]:
        """遍历发布包内嵌内容对象（role/scenario/rubric/prompt/scorerPolicy）。"""
        yield from self.raw["content"].values()


def load_pack(path_or_text: str, *, from_path: bool = True) -> ReleasePack:
    """从文件或 JSON 文本载入发布包（不做 schema 校验）。"""
    if from_path:
        try:
            with open(path_or_text, encoding="utf-8") as handle:
                raw = json.load(handle)
        except OSError as exc:
            raise PackError(f"无法读取发布包文件: {path_or_text}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise PackError(f"发布包不是合法 JSON: {path_or_text}: {exc}") from exc
    else:
        try:
            raw = json.loads(path_or_text)
        except json.JSONDecodeError as exc:
            raise PackError(f"发布包不是合法 JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise PackError("发布包顶层必须是 JSON 对象")
    if "parts" in raw and "content" not in raw:
        if not from_path:
            raise PackError("含 parts 的分部发布包必须从文件路径载入")
        parts_map = raw.get("parts")
        if not isinstance(parts_map, dict) or not parts_map:
            raise PackError(f"发布包 parts 字段必须是非空对象: {path_or_text}")
        base_dir = Path(path_or_text).resolve().parent
        ordered_keys = ("role", "scenario", "rubric", "prompt", "scorerPolicy")
        remaining = [key for key in parts_map if key not in ordered_keys]
        content_obj: dict[str, Any] = {}
        for key in (*ordered_keys, *remaining):
            if key not in parts_map:
                continue
            rel = parts_map[key]
            if not isinstance(rel, str) or not rel.strip():
                raise PackError(f"发布包 parts[{key!r}] 必须是文件路径: {path_or_text}")
            part_path = (base_dir / rel).resolve()
            try:
                content_obj[key] = json.loads(part_path.read_text(encoding="utf-8"))
            except OSError as exc:
                raise PackError(f"无法读取发布包分部文件 {key} ({part_path}): {exc}") from exc
            except json.JSONDecodeError as exc:
                raise PackError(f"发布包分部文件不是合法 JSON {key} ({part_path}): {exc}") from exc
        raw = {key: value for key, value in raw.items() if key != "parts"}
        raw["content"] = content_obj
    return ReleasePack(raw=raw)


def pack_public_summary(pack: ReleasePack) -> dict[str, Any]:
    """目录/详情只暴露可见字段（docs/domain-and-api.md §4 GET /scenarios）。"""
    return {
        "stableKey": pack.stable_key,
        "title": pack.title,
        "summary": normalize_text(str(pack.scenario.get("summary", ""))),
        "goal": normalize_text(str(pack.scenario.get("goal", ""))),
        "estimatedMinutes": pack.estimated_minutes,
        "modalitySupport": pack.modality_support,
        "releaseId": pack.release_id,
    }


__all__ = [
    "PackError",
    "Phase",
    "ReleasePack",
    "canonical",
    "digest_of",
    "load_pack",
    "pack_public_summary",
]
