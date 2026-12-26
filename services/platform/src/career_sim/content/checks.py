"""发布包业务不变量校验（内容校验器的一部分）。

Schema 校验之外，这些**跨字段**规则来自 docs/ai-and-scoring.md §1 §2 §3 与
docs/domain-and-api.md §1 的业务不变量；seed 与内容发布前都必须通过。
"""

from __future__ import annotations

from career_sim.content.pack import ReleasePack

MAX_COMPLETED_TURNS = 8
MAX_PHASES = 8
REQUIRED_CHECKLIST_ITEMS: tuple[str, ...] = (
    "no_pii",
    "probe_reachability",
    "exit_condition",
    "evidence_coverage",
    "hidden_answer_not_visible",
    "scoring_observability",
)


def _public_texts(pack: ReleasePack) -> list[str]:
    """所有可能对学生/页面/扮演提示公开的文本。"""
    scenario = pack.scenario
    texts: list[str] = [
        str(scenario.get("title", "")),
        str(scenario.get("summary", "")),
        str(scenario.get("goal", "")),
    ]
    texts.extend(str(item) for item in scenario.get("publicConstraints", []))
    opening = scenario.get("opening", {})
    texts.extend(str(opening.get(key, "")) for key in ("roleText", "studentHint"))
    for phase in scenario.get("phases", []):
        texts.extend(
            [
                str(phase.get("name", "")),
                str(phase.get("objective", "")),
            ]
        )
        for probe in phase.get("probes", []):
            texts.extend(
                [
                    str(probe.get("text", "")),
                    str(probe.get("purpose", "")),
                    *[str(item) for item in probe.get("expects", [])],
                ]
            )
    for rule in scenario.get("disclosureRules", []):
        texts.extend(
            [
                str(rule.get("fact", "")),
                str(rule.get("prewrittenText", "")),
                str(rule.get("note", "")),
            ]
        )
    for probe in scenario.get("fallbackProbes", []):
        texts.append(str(probe.get("text", "")))
    prompt = pack.prompt
    actor = prompt.get("actor", {})
    texts.extend(
        [
            str(actor.get("system", "")),
            str(actor.get("stageContextTemplate", "")),
            *[str(item) for item in actor.get("forbidden", [])],
        ]
    )
    return [text for text in texts if text]


def check_pack_invariants(pack: ReleasePack) -> list[str]:
    """返回不变量违例列表；空列表表示通过。"""
    errors: list[str] = []

    errors.extend(_check_versions(pack))
    errors.extend(_check_phase_graph(pack))
    errors.extend(_check_end_rules(pack))
    errors.extend(_check_disclosure(pack))
    errors.extend(_check_hidden_references(pack))
    errors.extend(_check_rubric(pack))
    errors.extend(_check_probe_reachability(pack))
    errors.extend(_check_provider_separation(pack))
    errors.extend(_check_review(pack))

    if not _public_texts(pack):
        errors.append("公开文本为空")
    return errors


def _check_versions(pack: ReleasePack) -> list[str]:
    errors: list[str] = []
    content = pack.content
    role = content.get("role", {})
    scenario = content.get("scenario", {})
    rubric = content.get("rubric", {})
    prompt = content.get("prompt", {})
    policy = content.get("scorerPolicy", {})

    if pack.role_version != int(role.get("version", -1)):
        errors.append(
            f"roleVersion={pack.role_version} 与 content.role.version={role.get('version')} 不一致"
        )
    if pack.scenario_version != int(scenario.get("version", -1)):
        errors.append(
            f"scenarioVersion={pack.scenario_version} 与 content.scenario.version={scenario.get('version')} 不一致"
        )
    if pack.rubric_version != int(rubric.get("version", -1)):
        errors.append(
            f"rubricVersion={pack.rubric_version} 与 content.rubric.version={rubric.get('version')} 不一致"
        )
    if pack.prompt_version != str(prompt.get("version", "")):
        errors.append(
            f"promptVersion={pack.prompt_version} 与 content.prompt.version={prompt.get('version')} 不一致"
        )
    if pack.scorer_policy_version != str(policy.get("policyVersion", "")):
        errors.append(
            f"scorerPolicyVersion={pack.scorer_policy_version} 与 "
            f"content.scorerPolicy.policyVersion={policy.get('policyVersion')} 不一致"
        )
    if pack.scenario_stable_key != str(scenario.get("stableKey", "")):
        errors.append("scenarioStableKey 与 content.scenario.stableKey 不一致")

    refs = pack.raw.get("contentRefs", [])
    expected_kinds = {"role", "scenario", "rubric", "prompt", "scorerPolicy"}
    if {str(ref.get("kind")) for ref in refs} != expected_kinds:
        errors.append(f"contentRefs 必须恰好包含 {sorted(expected_kinds)}")
    for ref in refs:
        kind = str(ref.get("kind"))
        version = str(ref.get("version"))
        if kind == "role":
            actual = str(role.get("version"))
        elif kind == "scenario":
            actual = str(scenario.get("version"))
        elif kind == "rubric":
            actual = str(rubric.get("version"))
        elif kind == "prompt":
            actual = str(prompt.get("version"))
        elif kind == "scorerPolicy":
            actual = str(policy.get("policyVersion"))
        else:
            continue
        if version != actual:
            errors.append(f"contentRefs[{kind}].version={version} 与内容版本 {actual} 不一致")
    return errors


def _check_phase_graph(pack: ReleasePack) -> list[str]:
    errors: list[str] = []
    phases = pack.phases
    if not phases:
        errors.append("阶段图为空")
        return errors
    if len(phases) > MAX_PHASES:
        errors.append(f"阶段数 {len(phases)} 超过上限 {MAX_PHASES}")
    orders = [phase.order for phase in phases]
    if orders != sorted(orders) or len(set(orders)) != len(orders):
        errors.append(f"阶段 order 必须严格递增: {orders}")
    codes = {phase.code for phase in phases}
    if pack.opening_phase_code not in codes:
        errors.append(f"开场阶段 {pack.opening_phase_code} 不在阶段图中")

    terminal_codes = [phase.code for phase in phases if phase.terminal]
    if len(terminal_codes) != 1:
        errors.append(f"必须恰好一个终态阶段，实际 {terminal_codes}")
    for phase in phases:
        advance = phase.advance
        advance_type = str(advance.get("type", ""))
        if phase.terminal:
            if advance_type != "end":
                errors.append(f"终态阶段 {phase.code} 的 advance 必须是 end")
            continue
        if advance_type != "on_condition":
            errors.append(f"非终态阶段 {phase.code} 的 advance 必须是 on_condition")
            continue
        target = str(advance.get("to", ""))
        if target not in codes:
            errors.append(f"阶段 {phase.code} 的 advance.to={target} 不存在（死分支）")
        elif target in codes and phase.order >= pack.phase(target).order:
            errors.append(f"阶段 {phase.code} 的 advance.to={target} 必须指向更晚阶段")
        if "fallbackAfterTurns" not in advance:
            errors.append(f"阶段 {phase.code} 缺少 fallbackAfterTurns（无兜底会死分支）")
        conditions = advance.get("conditions", [])
        if not conditions:
            errors.append(f"阶段 {phase.code} 的 on_condition 缺少 conditions")
        for condition in conditions:
            kind = str(condition.get("kind", ""))
            if kind not in {
                "min_completed_turns_in_phase",
                "probe_answered",
                "fact_disclosed",
            }:
                errors.append(f"阶段 {phase.code} 的条件类型未知: {kind}")
            if kind == "probe_answered":
                key = str(condition.get("value", ""))
                if key not in {probe_key for phase_ in phases for probe_key in phase_.probe_keys}:
                    errors.append(f"阶段 {phase.code} 引用了不存在的 probeKey: {key}")
            if kind == "fact_disclosed":
                fact_id = str(condition.get("value", ""))
                known = {str(rule.get("factId")) for rule in pack.disclosure_rules}
                if fact_id not in known:
                    errors.append(f"阶段 {phase.code} 引用了未声明的 factId: {fact_id}")
    return errors


def _check_end_rules(pack: ReleasePack) -> list[str]:
    errors: list[str] = []
    rules = pack.end_rules
    if pack.max_completed_turns > MAX_COMPLETED_TURNS:
        errors.append(
            f"maxCompletedTurns={pack.max_completed_turns} 超过每任务上限 {MAX_COMPLETED_TURNS}"
        )
    if pack.max_completed_turns < pack.min_completed_turns:
        errors.append("maxCompletedTurns 小于 minCompletedTurns")
    if pack.min_completed_turns < 1:
        errors.append("minCompletedTurns 至少为 1")
    total_phase_turns = sum(phase.max_turns for phase in pack.phases)
    if pack.max_completed_turns > total_phase_turns:
        errors.append(
            f"maxCompletedTurns={pack.max_completed_turns} 超过各阶段 maxTurns 之和 {total_phase_turns}"
        )
    terminal = [phase.code for phase in pack.phases if phase.terminal]
    if terminal and pack.terminal_phase != terminal[0]:
        errors.append(f"endRules.terminalPhase={pack.terminal_phase} 与终态阶段 {terminal[0]} 不一致")
    if not rules.get("observableEndEvents"):
        errors.append("endRules.observableEndEvents 为空（结束事件不可验证）")
    if pack.allow_early_submit:
        early_from = pack.early_submit_from_phase
        if early_from and early_from not in {phase.code for phase in pack.phases}:
            errors.append(f"earlySubmitFromPhase={early_from} 不在阶段图中")
    if int(rules.get("timeLimitMinutes", 0)) <= 0:
        errors.append("timeLimitMinutes 必须为正")
    return errors


def _check_disclosure(pack: ReleasePack) -> list[str]:
    errors: list[str] = []
    declared = {str(rule.get("factId")) for rule in pack.disclosure_rules}
    role_facts = {str(item) for item in pack.role.get("disclosableFactIds", [])}
    if not declared:
        errors.append("disclosureRules 为空")
    for fact_id in sorted(declared - role_facts):
        errors.append(f"披露规则 {fact_id} 未在 role.disclosableFactIds 中声明")
    for fact_id in sorted(role_facts - declared):
        errors.append(f"role.disclosableFactIds 的 {fact_id} 没有对应披露规则")
    for rule in pack.disclosure_rules:
        if str(rule.get("channel")) == "prewritten" and not rule.get("prewrittenText"):
            errors.append(f"披露规则 {rule.get('factId')} 为 prewritten 但缺少 prewrittenText")
        audience = rule.get("audience", [])
        if "student" in audience:
            errors.append(f"披露规则 {rule.get('factId')} 不得直接面向学生披露")
    return errors


def _check_hidden_references(pack: ReleasePack) -> list[str]:
    errors: list[str] = []
    hidden = pack.hidden_references
    if not hidden:
        errors.append("hiddenReferences 为空（无评审参考就无法判定越权/虚构）")
    public_blob = "\n".join(_public_texts(pack))
    for ref in hidden:
        ref_id = str(ref.get("refId", ""))
        summary = str(ref.get("summary", ""))
        if ref.get("neverDisclose") is not True:
            errors.append(f"隐藏判据 {ref_id} 必须标记 neverDisclose=true")
        if ref_id and ref_id in public_blob:
            errors.append(f"隐藏判据 {ref_id} 出现在公开字段或 actor 提示中")
        if summary and summary in public_blob:
            errors.append(f"隐藏判据 {ref_id} 的摘要出现在公开字段或 actor 提示中")
        used_by = ref.get("usedBy", [])
        if used_by != ["judge"]:
            errors.append(f"隐藏判据 {ref_id} 只能被 judge 使用，实际 {used_by}")
    separation = pack.prompt.get("separation", {})
    expected = {
        "judgeSeesApprovedReferenceFacts": True,
        "judgeSeesActorInternals": False,
        "actorSeesHiddenReferences": False,
        "actorSeesJudgeOutput": False,
        "pageShowsHiddenReferences": False,
    }
    for key, value in expected.items():
        if separation.get(key) is not value:
            errors.append(f"prompt.separation.{key} 必须为 {value}")
    return errors


def _check_rubric(pack: ReleasePack) -> list[str]:
    errors: list[str] = []
    dimensions = pack.dimensions
    if not dimensions:
        errors.append("量规 dimensions 为空")
    total_weight = 0.0
    for dimension in dimensions:
        code = str(dimension.get("code"))
        weight = float(dimension.get("weight", 0))
        total_weight += weight
        if not (0 < weight <= 1):
            errors.append(f"维度 {code} 权重 {weight} 不在 (0, 1]")
        behaviors = dimension.get("behaviors", [])
        if not behaviors:
            errors.append(f"维度 {code} 没有可观察行为")
        bound = [b for b in behaviors if b.get("bound") is True]
        if not bound:
            errors.append(f"维度 {code} 没有绑定行为（该维度对本任务不可诊断）")
        for behavior in behaviors:
            behavior_code = str(behavior.get("code"))
            if not behavior_code.startswith(f"{code}."):
                errors.append(f"行为 {behavior_code} 不属于维度 {code}")
            if not behavior.get("anchors"):
                errors.append(f"行为 {behavior_code} 缺少 1/3/5 锚点")
            for anchor in ("1", "3", "5"):
                if str(anchor) not in (behavior.get("anchors") or {}):
                    errors.append(f"行为 {behavior_code} 缺少 {anchor} 分锚点")
        required = [str(item) for item in dimension.get("requiredMetrics", [])]
        bound_codes = {str(item.get("code")) for item in bound}
        for code_ in required:
            if code_ not in bound_codes:
                errors.append(f"维度 {code} 的必需指标 {code_} 未绑定")
        if not required:
            errors.append(f"维度 {code} 未声明必需指标（无法判定维度分）")
    if abs(total_weight - 1.0) > 1e-9:
        errors.append(f"维度权重之和为 {total_weight}，必须为 1.0")
    aggregation = pack.aggregation_policy
    if str(aggregation.get("dimensionFormula")) != "25 * (weightedMeanLevel - 1)":
        errors.append("aggregation.dimensionFormula 与冻结公式不一致")
    return errors


def _check_probe_reachability(pack: ReleasePack) -> list[str]:
    errors: list[str] = []
    all_probes = {key for phase in pack.phases for key in phase.probe_keys}
    fallback = {str(item.get("probeKey")) for item in pack.fallback_probes}
    for behavior_code in pack.bound_criteria:
        behavior = pack.behavior(behavior_code)
        if behavior is None:
            errors.append(f"绑定指标 {behavior_code} 在量规中不存在")
            continue
        keys = [str(item) for item in behavior.get("probeKeys", [])]
        if not keys:
            errors.append(f"绑定指标 {behavior_code} 没有可达提问机会（probeKeys 为空）")
        for key in keys:
            if key not in all_probes:
                errors.append(f"绑定指标 {behavior_code} 引用的 {key} 不是任何阶段的 probe")
    for phase in pack.phases:
        if phase.terminal:
            continue
        if str(phase.code) not in {str(item.get("phaseCode")) for item in pack.fallback_probes}:
            errors.append(f"阶段 {phase.code} 缺少故障固定追问（fallbackProbes）")
    for key in sorted(fallback):
        if key in all_probes:
            errors.append(f"fallback 追问 {key} 与阶段 probe 重名")
    # 每个 probe 的 expects 必须指向已绑定行为
    bound = set(pack.bound_criteria)
    known = {str(b.get("code")) for d in pack.dimensions for b in d.get("behaviors", [])}
    for phase in pack.phases:
        for probe in phase.probes:
            for expect in probe.get("expects", []):
                code = str(expect)
                if code not in known:
                    errors.append(f"probe {probe.get('probeKey')} 的 expects 引用未知指标 {code}")
                elif code not in bound:
                    errors.append(f"probe {probe.get('probeKey')} 的 expects 引用未绑定指标 {code}")
    for code in pack.scenario.get("criterionCandidates", []):
        if str(code) not in bound:
            errors.append(f"criterionCandidates 的 {code} 未绑定")
    return errors


def _check_provider_separation(pack: ReleasePack) -> list[str]:
    errors: list[str] = []
    actor = pack.actor_config
    judge = pack.judge_config
    if not actor:
        errors.append("providerProfile.actor 缺失")
    if not judge:
        errors.append("providerProfile.judge 缺失")
    if str(actor.get("modelId")) == str(judge.get("modelId")):
        errors.append("ADR-05：actor 与 judge 必须是不同模型标识")
    if str(actor.get("provider")) != str(judge.get("provider")):
        errors.append("actor 与 judge 供应商应一致（同一部署面不同模型）")
    judge_temp = float(judge.get("temperature", 0))
    if judge_temp > 0.5:
        errors.append(f"评审温度 {judge_temp} 超过 0.5")
    return errors


def _check_review(pack: ReleasePack) -> list[str]:
    errors: list[str] = []
    if pack.release_status not in {"published", "retired"}:
        errors.append(f"releaseStatus={pack.release_status} 不在 published/retired")
    review = pack.raw.get("review", {})
    roles = review.get("reviewerRoles", [])
    if len(roles) != 2 or set(roles) != {"author", "reviewer"}:
        errors.append("review.reviewerRoles 必须是 [author, reviewer]（异人审核）")
    checklist = {str(item.get("item")): bool(item.get("passed")) for item in review.get("checklist", [])}
    for item in REQUIRED_CHECKLIST_ITEMS:
        if item not in checklist:
            errors.append(f"review.checklist 缺少 {item}")
        elif not checklist[item]:
            errors.append(f"review.checklist 的 {item} 未通过")
    return errors


__all__ = [
    "MAX_COMPLETED_TURNS",
    "MAX_PHASES",
    "REQUIRED_CHECKLIST_ITEMS",
    "check_pack_invariants",
]
