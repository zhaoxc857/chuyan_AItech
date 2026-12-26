#!/usr/bin/env python3
"""content/ 内容校验器（CLI，仅依赖标准库）。

检查内容：
  1. Schema 校验：每个内容部件分别过 Schema；组装成的发布包再过 release-pack Schema；
     样例里的 judgeCandidate 过 judge-output Schema。
  2. digest：组装后按 JCS 等价规范化 + sha256 计算，与发布清单的 digest 必须一致。
  3. 引用存在：probeKey / factId / phaseCode / 指标编号 / 样例句段与证据锚点；
     推进条件须引用本阶段追问与当前已允许披露的事实。
  4. 脚本无死分支：阶段图从开场可达、无回退边、终态可达、fallbackAfterTurns ≥ minTurns。
  5. 阶段上限：maxCompletedTurns ≤ 8、各阶段 maxTurns ≥ minTurns、order 连续。
  6. 必需指标静态提问机会：必需指标的 probeKeys 非空且存在，且存在「可达阶段上的探针
     把该指标写进 expects」的映射；不复演选题过程。
  7. 禁用事实隔离：hiddenReferences 的原文不得出现在 scenario 公开字段、actor 提示中。
  8. 按角色计数：以 content/catalog.json 为准，报告 角色→任务数，并与预期比对。
  9. 样例可消费：结构、阶段顺序与轮次约束、句段码点连续、证据锚定唯一、弃权原因与提问机会
     不矛盾、等级可复算维度分/综合分/quality、judgeCandidate 可过 Schema。
 10. 负例自测（--negative）：对 content/negative/cases.json 的每条变异，必须产出期望错误。

用法：
    python content/tools/validate_content.py              # 校验全部发布包 + 样例
    python content/tools/validate_content.py --negative   # 只跑负例自测
    python content/tools/validate_content.py --self-test  # 两者都跑（CI 用）
    python content/tools/validate_content.py --check-fixture  # 额外与 contracts golden 比对
退出码：0 全部通过；1 存在失败项。
"""

from __future__ import annotations

import copy
import json
import re
import sys
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]          # content/
REPO = ROOT.parent
CONTRACTS_TOOLS = REPO / "contracts" / "tools"
sys.path.insert(0, str(CONTRACTS_TOOLS))

import pack_digest as pd  # noqa: E402  JCS 等价规范化 + sha256
import validate_contracts as cv  # noqa: E402  冻结的 JSON Schema 引擎


def _load_json_strict(path):
    """严格载入：语法错误直接抛出，不静默吞掉。"""
    return json.loads(Path(path).read_text(encoding="utf-8"))


# contracts 的 Registry.load 会调用模块级 load_json（失败时只记不抛）；
# 换成严格版本，保证 Schema 语法问题在这里暴露而不是被吞掉。
cv.load_json = _load_json_strict

SCHEMAS_DIR = REPO / "contracts" / "schemas"
CATALOG_PATH = ROOT / "catalog.json"
NEGATIVE_PATH = ROOT / "negative" / "cases.json"
GOLDEN_PACK = REPO / "contracts" / "fixtures" / "c01-release-pack.json"
# 复用共用契约的格式；调用 search，与冻结 Schema 引擎的 pattern 语义一致。
_SEGMENT_ID_RE = re.compile(_load_json_strict(SCHEMAS_DIR / "common.schema.json")["$defs"]["SegmentId"]["pattern"])

PART_SCHEMAS = {
    "role": "release-pack.schema.json#/$defs/RoleCard",
    "scenario": "scenario.schema.json",
    "rubric": "rubric.schema.json",
    "prompt": "release-pack.schema.json#/$defs/PromptPack",
    "scorerPolicy": "release-pack.schema.json#/$defs/ScorerPolicy",
}
ERRORS: list[str] = []
NOTES: list[str] = []


def fail(message: str) -> None:
    ERRORS.append(message)


def note(message: str) -> None:
    NOTES.append(message)


# --------------------------------------------------------------------------- #
# 载入
# --------------------------------------------------------------------------- #
def load_bundle(pack_entry: dict) -> dict:
    """按 catalog 条目载入一个发布包：清单 + 部件 + 样例。"""
    pack_dir = (ROOT / pack_entry["path"]).parent
    manifest = _load_json_strict(pack_dir / Path(pack_entry["path"]).name)
    parts = manifest.get("parts") or {}
    bundle = {
        "entry": pack_entry,
        "dir": pack_dir,
        "manifest": manifest,
        "parts": {},
        "files": {Path(pack_entry["path"]).name: manifest},
        "samples": {},
    }
    for kind, filename in parts.items():
        doc = _load_json_strict(pack_dir / filename)
        bundle["parts"][kind] = doc
        bundle["files"][filename] = doc
    samples_dir = pack_dir / "samples"
    if samples_dir.is_dir():
        for path in sorted(samples_dir.glob("*.json")):
            rel = f"samples/{path.name}"
            bundle["samples"][path.name] = _load_json_strict(path)
            bundle["files"][rel] = bundle["samples"][path.name]
    return bundle


def assemble(bundle: dict) -> dict:
    """把清单与部件组装成 release-pack Schema 形状的发布包。"""
    manifest = bundle["manifest"]
    pack = {key: value for key, value in manifest.items() if key != "parts"}
    pack["content"] = {kind: bundle["parts"][kind] for kind in ("role", "scenario", "rubric", "prompt", "scorerPolicy")}
    return pack


def load_draft(draft_path: Path, base_bundle: dict) -> dict:
    """离线载入草稿；先核对来源和所有部件路径，再读取部件，不登记发布目录。"""
    draft_path = Path(draft_path).resolve()
    if not draft_path.is_relative_to(ROOT.resolve() / "drafts"):
        raise ValueError("draft: 来源清单必须位于 content/drafts 内")
    metadata = _load_json_strict(draft_path)
    errors = validate_against_schema(
        metadata, str(ROOT / "drafts" / "draft-manifest.schema.json"), "draft:manifest",
    )
    if errors:
        raise ValueError("\n".join(errors))
    for field in ("releaseId", "digest", "scenarioVersion", "rubricVersion"):
        if metadata["base"][field] != base_bundle["manifest"][field]:
            raise ValueError(f"draft: base.{field} 与来源发布清单不一致")
    if metadata["base"]["digest"] != pd.digest_of(assemble(base_bundle)):
        raise ValueError("draft: base.digest 与来源部件实算摘要不一致")

    paths = {}
    for kind, filename in metadata["parts"].items():
        # 在任一平台均拒绝盘符、UNC 和反斜线，不能在 Linux 上把 Windows 路径当相对路径。
        if Path(filename).is_absolute() or PureWindowsPath(filename).drive or "\\" in filename:
            raise ValueError(f"draft: parts.{kind} 必须使用正斜线相对路径")
        path = (draft_path.parent / filename).resolve()
        if not path.is_relative_to(ROOT.resolve()):
            raise ValueError(f"draft: parts.{kind} 路径超出 content 范围")
        paths[kind] = path
    return {
        "metadata": metadata,
        "parts": {kind: _load_json_strict(path) for kind, path in paths.items()},
    }


def load_draft_paths(path: Path, frozen_scenario: dict, draft_scenario: dict) -> dict:
    """校验离线路径夹具；选题顺序与评分预期仍由真实领域回放断言。"""
    path = Path(path).resolve()
    if not path.is_relative_to(ROOT.resolve() / "drafts"):
        raise ValueError("draft:paths 来源必须位于 content/drafts 内")
    cases = _load_json_strict(path)
    errors = validate_against_schema(
        cases, str(ROOT / "drafts" / "draft-path-cases.schema.json"), "draft:paths",
    )
    if errors:
        raise ValueError("\n".join(errors))
    for field, scenario in (("frozenMain", frozen_scenario), ("draftMain", draft_scenario)):
        keys = {probe["probeKey"] for phase in scenario["phases"] for probe in phase["probes"]}
        for key in cases[field][1:]:
            if key not in keys:
                raise ValueError(f"draft:paths {field} 引用不属于对应脚本的普通追问：{key}")
        if len(cases[field]) != scenario["expectedMainTurns"]:
            raise ValueError(f"draft:paths {field} 长度与对应脚本 expectedMainTurns 不一致")
        if len(cases[field]) > scenario["endRules"]["maxCompletedTurns"]:
            raise ValueError(f"draft:paths {field} 长度超过对应脚本轮次上限")

    completed = [case["completedTurns"] for case in cases["earlySubmit"]]
    if completed != sorted(set(completed)):
        raise ValueError("draft:paths earlySubmit.completedTurns 必须唯一且递增")
    minimum = draft_scenario["endRules"]["minCompletedTurns"]
    if any(not minimum <= count < len(cases["draftMain"]) for count in completed):
        raise ValueError("draft:paths earlySubmit.completedTurns 必须是可提交的主路径真前缀")
    maximum = draft_scenario["endRules"]["maxCompletedTurns"]
    # 空证据回放须保留最低提交轮数及覆盖标注半程阈值两侧，防止删案例后空跑或漏测边界。
    boundaries = {
        count for count in (minimum, (maximum - 1) // 2, (maximum + 1) // 2)
        if minimum <= count < len(cases["draftMain"])
    }
    if not boundaries.issubset(completed):
        raise ValueError("draft:paths earlySubmit 缺少最低提交或半程覆盖阈值边界案例")
    return cases


# --------------------------------------------------------------------------- #
# Schema 校验
# --------------------------------------------------------------------------- #
class _CachedRegistry(cv.Registry):
    """缓存已解析 Schema 文档与相对引用，避免重复磁盘读取与 Path.resolve() 开销。"""

    def __init__(self) -> None:
        super().__init__()
        self._path_docs: dict[Path, dict] = {}
        self._resolve_cache: dict[tuple[str, Path, int | None], tuple[object, Path, dict]] = {}

    def load(self, path: Path) -> dict:
        doc = self._path_docs.get(path)
        if doc is None:
            doc = super().load(path)
            self._path_docs[path] = doc
        return doc

    def resolve(self, ref: str, base_dir: Path):
        if ref.startswith("#"):
            key = (ref, base_dir, id(self._current))
            cached = self._resolve_cache.get(key)
            if cached is None:
                target, target_dir = super().resolve(ref, base_dir)
                cached = (target, target_dir, self._current)
                self._resolve_cache[key] = cached
            return cached[0], cached[1]
        key = (ref, base_dir, None)
        cached = self._resolve_cache.get(key)
        if cached is None:
            target, target_dir = super().resolve(ref, base_dir)
            cached = (target, target_dir, self._current)
            self._resolve_cache[key] = cached
        else:
            self._current = cached[2]
        return cached[0], cached[1]


_SCHEMA_CACHE: dict[Path, tuple[object, _CachedRegistry, dict[str, tuple[dict, object, Path]]]] = {}


def validate_against_schema(instance, schema_ref: str, label: str) -> list:
    schemas_dir = SCHEMAS_DIR.resolve()
    entry = _SCHEMA_CACHE.get(schemas_dir)
    if entry is None or entry[0] is not cv.load_json:
        entry = (cv.load_json, _CachedRegistry(), {})
        _SCHEMA_CACHE[schemas_dir] = entry
    _, registry, schemas = entry
    loaded = schemas.get(schema_ref)
    if loaded is None:
        file_part, _, fragment = schema_ref.partition("#")
        schema_path = (schemas_dir / file_part).resolve()
        doc = registry.load(schema_path)
        schema = cv._pointer(doc, fragment) if fragment else doc
        loaded = (doc, schema, schema_path.parent)
        schemas[schema_ref] = loaded
    doc, schema, schema_dir = loaded
    registry._current = doc
    errors: list = []
    cv.validate(instance, schema, schema_dir, registry, label, errors)
    return errors


def check_schemas(bundle: dict) -> None:
    pack = assemble(bundle)
    label = bundle["entry"]["path"]
    for kind, schema_ref in PART_SCHEMAS.items():
        errors = validate_against_schema(bundle["parts"][kind], schema_ref, f"{label}:content.{kind}")
        for item in errors:
            fail(f"content: {label} 的 {kind} 未通过 Schema：{item}")
    errors = validate_against_schema(pack, "release-pack.schema.json", label)
    for item in errors:
        fail(f"content: {label} 组装后的发布包未通过 Schema：{item}")
    note(f"content: {label} 全部部件与组装发布包通过 Schema")


def check_digest(bundle: dict) -> None:
    pack = assemble(bundle)
    computed = pd.digest_of(pack)
    declared = pack.get("digest")
    if declared != computed:
        fail(f"content: {bundle['entry']['path']} 的 digest 不一致：清单 {declared}，实算 {computed}")
    else:
        note(f"content: {bundle['entry']['path']} digest 一致（{computed}）")


# --------------------------------------------------------------------------- #
# 业务校验：发布包
# --------------------------------------------------------------------------- #
def probes_by_phase(scenario: dict) -> dict:
    result: dict = {}
    for phase in scenario.get("phases") or []:
        bucket = result.setdefault(phase.get("code"), {})
        for probe in phase.get("probes") or []:
            bucket[probe.get("probeKey")] = probe
    for fallback in scenario.get("fallbackProbes") or []:
        result.setdefault(fallback.get("phaseCode"), {})[fallback.get("probeKey")] = {
            "probeKey": fallback.get("probeKey"),
            "text": fallback.get("text"),
            "purpose": "故障固定追问",
            "expects": [],
            "fallback": True,
        }
    return result


def check_pack(bundle: dict) -> set:
    errors_before = len(ERRORS)
    manifest = bundle["manifest"]
    role = bundle["parts"]["role"]
    scenario = bundle["parts"]["scenario"]
    rubric = bundle["parts"]["rubric"]
    prompt = bundle["parts"]["prompt"]
    policy = bundle["parts"]["scorerPolicy"]
    label = bundle["entry"]["path"]

    # --- 版本与引用一致性 ---
    if manifest.get("stableKey") != manifest.get("scenarioStableKey"):
        fail(f"content: {label} stableKey 与 scenarioStableKey 不一致")
    if scenario.get("stableKey") != manifest.get("scenarioStableKey"):
        fail(f"content: {label} scenario.stableKey 与清单不一致")
    if scenario.get("roleStableKey") != role.get("stableKey") or scenario.get("roleVersion") != role.get("version"):
        fail(f"content: {label} scenario 与角色卡的 (stableKey, version) 不一致")
    for field, value in (
        ("roleVersion", role.get("version")),
        ("scenarioVersion", scenario.get("version")),
        ("rubricVersion", rubric.get("version")),
        ("promptVersion", prompt.get("version")),
        ("scorerPolicyVersion", policy.get("policyVersion")),
    ):
        if manifest.get(field) != value:
            fail(f"content: {label} {field}={manifest.get(field)!r} 与部件中 {value!r} 不一致")
    if manifest.get("scenarioStableKey") not in (rubric.get("appliesToScenarioStableKeys") or []):
        fail(f"content: {label} 量规未声明适用于该任务")

    profile = manifest.get("providerProfile") or {}
    if profile.get("actor", {}).get("modelId") == profile.get("judge", {}).get("modelId"):
        fail(f"content: {label} ADR-05 要求 actor 与 judge 使用不同模型标识")
    if profile.get("status") == "simulated":
        note(f"content: {label} providerProfile.status=simulated（PoC 基线，不进结题研究主分数）")

    refs = {(i.get("kind"), i.get("stableKey"), str(i.get("version"))) for i in manifest.get("contentRefs") or []}
    want = {
        ("role", role.get("stableKey"), str(role.get("version"))),
        ("scenario", scenario.get("stableKey"), str(scenario.get("version"))),
        ("rubric", rubric.get("stableKey"), str(rubric.get("version"))),
        ("prompt", prompt.get("promptId"), str(prompt.get("version"))),
        (
            "scorerPolicy",
            f"{manifest.get('stableKey')}-scorer-policy",
            str(policy.get("policyVersion")),
        ),
    }
    if refs != want:
        fail(f"content: {label} contentRefs 与部件不一致（缺 {sorted(want - refs)}，多 {sorted(refs - want)}）")

    # --- 阶段图 ---
    phases = scenario.get("phases") or []
    codes = [p.get("code") for p in phases]
    if len(set(codes)) != len(codes):
        fail(f"content: {label} 阶段 code 重复")
    if [p.get("order") for p in phases] != list(range(1, len(phases) + 1)):
        fail(f"content: {label} 阶段 order 必须从 1 连续递增")
    by_code = {p.get("code"): p for p in phases}

    for phase in phases:
        advance = phase.get("advance") or {}
        is_terminal = bool(phase.get("terminal"))
        if is_terminal != (advance.get("type") == "end"):
            fail(f"content: {label} 阶段 {phase.get('code')} 的 terminal 与 advance.type 不一致")
        if is_terminal:
            if "to" in advance:
                fail(f"content: {label} 终态阶段 {phase.get('code')} 不应有 advance.to")
        else:
            target = advance.get("to")
            if target not in by_code:
                fail(f"content: {label} 阶段 {phase.get('code')} 的 advance.to 指向不存在的阶段")
            elif by_code[target].get("order", 0) <= phase.get("order", 0):
                fail(f"content: {label} 阶段 {phase.get('code')} 不能回退到 {target}")
            if advance.get("fallbackAfterTurns", 0) < phase.get("minTurns", 0):
                fail(
                    f"content: {label} 阶段 {phase.get('code')} 的 fallbackAfterTurns 小于 minTurns，可能死分支"
                )
        if phase.get("maxTurns", 0) < phase.get("minTurns", 0):
            fail(f"content: {label} 阶段 {phase.get('code')} 的 maxTurns 小于 minTurns")

    # 可达性：从开场阶段沿 advance.to 遍历，必须到达终态阶段
    start = (scenario.get("opening") or {}).get("phaseCode")
    reachable = set()
    if start in by_code:
        stack = [start]
        while stack:
            current = stack.pop()
            if current in reachable:
                continue
            reachable.add(current)
            advance = (by_code[current].get("advance") or {})
            if advance.get("to") in by_code:
                stack.append(advance["to"])
    else:
        fail(f"content: {label} 开场阶段 {start} 不是已知阶段")
    unreachable = sorted(str(code) for code in set(codes) - reachable)
    if unreachable:
        fail(f"content: {label} 存在从开场不可达的阶段：{unreachable}")
    end_rules = scenario.get("endRules") or {}
    terminal_phase = by_code.get(end_rules.get("terminalPhase"))
    if terminal_phase is None or not terminal_phase.get("terminal"):
        fail(f"content: {label} endRules.terminalPhase 不是终态阶段")
    elif end_rules.get("terminalPhase") not in reachable:
        fail(f"content: {label} 终态阶段从开场不可达")

    if end_rules.get("maxCompletedTurns", 0) > 8:
        fail(f"content: {label} maxCompletedTurns 超过 8 轮上限")
    if sum(p.get("minTurns", 0) for p in phases) > end_rules.get("maxCompletedTurns", 0):
        fail(f"content: {label} 各阶段 minTurns 之和超过 maxCompletedTurns")
    if end_rules.get("autoSubmitOnTimeout") is not False:
        fail(f"content: {label} 计时到期不得自动提交")
    early = end_rules.get("earlySubmitFromPhase")
    if early is not None and early not in by_code:
        fail(f"content: {label} endRules.earlySubmitFromPhase 不是已知阶段")

    fallback_phases = {i.get("phaseCode") for i in scenario.get("fallbackProbes") or []}
    if fallback_phases != set(codes):
        missing = sorted(str(code) for code in set(codes) - fallback_phases)
        fail(f"content: {label} 故障固定追问未覆盖全部阶段（缺 {missing}）")

    facts = {i.get("factId") for i in scenario.get("disclosureRules") or []}
    role_facts = set(role.get("disclosableFactIds") or [])
    undeclared = facts - role_facts
    if undeclared:
        fail(f"content: {label} 披露规则含角色卡未声明的事实 {sorted(map(str, undeclared))}")
    missing_facts = role_facts - facts
    if missing_facts:
        fail(f"content: {label} 角色卡声明了未登记披露规则的事实 {sorted(missing_facts)}")
    for rule in scenario.get("disclosureRules") or []:
        if rule.get("channel") == "prewritten" and not rule.get("prewrittenText"):
            fail(f"content: {label} 事实 {rule.get('factId')} 使用 prewritten 渠道但缺少预审表达")
        if rule.get("visibleFromPhase") not in by_code:
            fail(f"content: {label} 披露规则 {rule.get('factId')} 的 visibleFromPhase 不是已知阶段")

    phase_probes = probes_by_phase(scenario)
    all_probe_keys = {key for bucket in phase_probes.values() for key in bucket}
    probe_keys = [p.get("probeKey") for p in phases for p in (p.get("probes") or [])]
    probe_keys += [i.get("probeKey") for i in scenario.get("fallbackProbes") or []]
    if len(set(probe_keys)) != len(probe_keys):
        fail(f"content: {label} probeKey 在阶段追问与故障固定追问中重复")

    # 推进条件使用本阶段已问追问与当前可披露事实，不能只检查全包引用存在。
    by_fact = {rule.get("factId"): rule for rule in scenario.get("disclosureRules") or []}
    for phase in phases:
        phase_code = phase.get("code")
        for condition in (phase.get("advance") or {}).get("conditions") or []:
            kind = condition.get("kind")
            value = condition.get("value")
            if kind == "probe_answered":
                if value not in all_probe_keys:
                    fail(f"content: {label} 阶段 {phase_code} 的 probe_answered 引用了不存在的追问键 {value}")
                elif value not in phase_probes.get(phase_code, {}):
                    fail(f"content: {label} 推进条件的追问键 {value} 不属于当前阶段 {phase_code}")
            elif kind == "fact_disclosed":
                rule = by_fact.get(value)
                if rule is None:
                    fail(f"content: {label} 阶段 {phase_code} 的 fact_disclosed 引用了未登记的事实 {value}")
                    continue
                visible_phase = by_code.get(rule.get("visibleFromPhase"))
                if visible_phase is not None and visible_phase.get("order", 0) > phase.get("order", 0):
                    fail(f"content: {label} 推进条件的事实 {value} 在当前阶段 {phase_code} 尚不可披露")

    # --- 量规 ---
    dimensions = rubric.get("dimensions") or []
    dim_codes = [d.get("code") for d in dimensions]
    if len(set(dim_codes)) != len(dim_codes):
        fail(f"content: {label} 量规维度 code 重复")
    total_weight = sum(d.get("weight", 0) for d in dimensions)
    if abs(total_weight - 1.0) > 1e-6:
        fail(f"content: {label} 维度权重之和为 {total_weight}，应为 1.0")

    bound: set = set()
    required_by_dim: dict = {}
    for dim in dimensions:
        behaviors = dim.get("behaviors") or []
        behavior_codes = [b.get("code") for b in behaviors]
        if len(set(behavior_codes)) != len(behavior_codes):
            fail(f"content: {label} 维度 {dim.get('code')} 内行为 code 重复")
        for behavior in behaviors:
            code = behavior.get("code") or ""
            if not code.startswith(f"{dim.get('code')}."):
                fail(f"content: {label} 行为 {code} 不属于维度 {dim.get('code')}")
            if behavior.get("bound"):
                bound.add(code)
            for key in behavior.get("probeKeys") or []:
                if key not in all_probe_keys:
                    fail(f"content: {label} 行为 {code} 引用了不存在的追问键 {key}")
            if behavior.get("required") and not behavior.get("bound"):
                fail(f"content: {label} 必需指标 {code} 未绑定本任务")
            if behavior.get("required") and not (behavior.get("probeKeys") or []):
                fail(f"content: {label} 必需指标 {code} 没有可达提问机会")
        required = dim.get("requiredMetrics") or []
        required_by_dim[dim.get("code")] = required
        if set(required) - set(behavior_codes):
            fail(f"content: {label} 维度 {dim.get('code')} 的必需指标不在 behaviors 中")
        for code in required:
            behavior = next((b for b in behaviors if b.get("code") == code), None)
            if behavior is not None and (not behavior.get("bound") or not behavior.get("required")):
                fail(f"content: {label} 必需指标 {code} 必须同时 bound=true 且 required=true")
        coverage = dim.get("minCoverage") or {}
        if coverage.get("minObservedBehaviors", 0) > len(behaviors):
            fail(f"content: {label} 维度 {dim.get('code')} 的最低覆盖大于行为数")

    # 必需指标必须有「可达阶段上的探针把该指标写进 expects」
    for dim in dimensions:
        for code in dim.get("requiredMetrics") or []:
            behavior = next((b for b in dim.get("behaviors") or [] if b.get("code") == code), None)
            if behavior is None:
                continue
            keys = behavior.get("probeKeys") or []
            opportunities = [
                key
                for key in keys
                if key in all_probe_keys
                and any(
                    code in (probe.get("expects") or [])
                    for phase_code, bucket in phase_probes.items()
                    for probe_key, probe in bucket.items()
                    if probe_key == key and phase_code in reachable
                )
            ]
            if not opportunities:
                fail(f"content: {label} 必需指标 {code} 没有可达提问机会（探针 {keys} 未把该指标写入 expects）")

    candidates = set(scenario.get("criterionCandidates") or [])
    unknown = candidates - bound
    if unknown:
        fail(f"content: {label} criterionCandidates 中有未绑定行为：{sorted(unknown)}")
    for phase in phases:
        for probe in phase.get("probes") or []:
            for code in probe.get("expects") or []:
                if code not in candidates:
                    fail(
                        f"content: {label} 追问 {probe.get('probeKey')} 的 expects {code} 不在 criterionCandidates 中"
                    )

    # --- 隐藏判据隔离 ---
    public_blob = json.dumps(
        {k: v for k, v in scenario.items() if k != "hiddenReferences"}, ensure_ascii=False
    )
    actor_blob = json.dumps(prompt.get("actor") or {}, ensure_ascii=False)
    for hidden in scenario.get("hiddenReferences") or []:
        summary = hidden.get("summary") or ""
        if summary and summary in public_blob:
            fail(f"content: {label} 隐藏判据 {hidden.get('refId')} 出现在公开字段中")
        if summary and summary in actor_blob:
            fail(f"content: {label} 隐藏判据 {hidden.get('refId')} 出现在 actor 提示中")
        if hidden.get("usedBy") != ["judge"] or hidden.get("neverDisclose") is not True:
            fail(f"content: {label} 隐藏判据 {hidden.get('refId')} 的 usedBy/neverDisclose 不符合约束")
    if (prompt.get("separation") or {}).get("actorSeesHiddenReferences") is not False:
        fail(f"content: {label} actor 不得见隐藏判据")
    note(
        f"content: {label} 业务校验通过（{len(dimensions)} 维 / {len(bound)} 条绑定行为，"
        f"全部阶段可达，隐藏判据未进入公开字段与 actor 提示）"
    )
    if len(ERRORS) == errors_before:
        note(f"content: {label} 阶段图与量规无死分支、上限与可达性均满足")
    return bound


# --------------------------------------------------------------------------- #
# 样例校验
# --------------------------------------------------------------------------- #
def _count_quote_occurrences(text: str, quote: str) -> int:
    """按码点统计全部匹配（含重叠）；与生产证据校验口径保持一致。"""
    if not quote:
        return 0
    count = 0
    offset = 0
    while True:
        found = text.find(quote, offset)
        if found < 0:
            return count
        count += 1
        offset = found + 1


def sample_segments(sample: dict) -> dict:
    """拒绝歧义来源；不得让后轮作答或后句段静默覆盖已有证据身份。"""
    segments = {}
    utterance_ids = set()
    for turn in (sample.get("snapshot") or {}).get("turns") or []:
        answer = turn.get("studentAnswer") or {}
        utterance_id = answer.get("utteranceId")
        if utterance_id in utterance_ids:
            raise ValueError(
                f"第 {turn.get('ordinal')} 轮的 utteranceId {utterance_id} 重复，无法唯一定位证据来源"
            )
        utterance_ids.add(utterance_id)
        segment_ids = set()
        for segment in answer.get("segments") or []:
            segment_id = segment.get("segmentId")
            if segment_id in segment_ids:
                raise ValueError(
                    f"第 {turn.get('ordinal')} 轮的 segmentId {segment_id} 在同一作答内重复，无法唯一定位证据来源"
                )
            segment_ids.add(segment_id)
            segments[(utterance_id, segment_id)] = segment.get("text") or ""
    return segments


def _behavior_weight(behavior: dict) -> float:
    """读取行为冻结权重，与生产评分的缺省规则保持一致。"""
    try:
        weight = float(behavior.get("weight", 0))
    except (TypeError, ValueError):
        weight = 0.0
    return weight or 1.0


def _required_codes(dimension: dict) -> list[str]:
    return [
        str(behavior.get("code"))
        for behavior in dimension.get("behaviors") or []
        if behavior.get("bound") is True and behavior.get("required") is True
    ] or [str(code) for code in dimension.get("requiredMetrics") or []]


def _dimension_score(dimension: dict, criteria: dict) -> float | None:
    """按生产规则复算单个维度：必需项齐备后再对已观察行为加权。"""
    bound = [
        behavior
        for behavior in dimension.get("behaviors") or []
        if behavior.get("bound") is True
    ]
    required = _required_codes(dimension)
    observed = {
        str(behavior.get("code")): criteria[str(behavior.get("code"))]
        for behavior in bound
        if str(behavior.get("code")) in criteria
        and criteria[str(behavior.get("code"))].get("status") == "observed"
        and criteria[str(behavior.get("code"))].get("level") is not None
    }
    if not bound or not observed or any(code not in observed for code in required):
        return None

    weighted_total = 0.0
    weight_total = 0.0
    for behavior in bound:
        code = str(behavior.get("code"))
        if code not in observed:
            continue
        weight = _behavior_weight(behavior)
        weighted_total += weight * float(observed[code]["level"])
        weight_total += weight
    if weight_total == 0:
        return None
    return cv.round1(25 * (weighted_total / weight_total - 1))


def check_sample(name: str, sample: dict, bundle: dict, bound: set) -> None:
    label = f"content: 样例 {name}"
    scenario = bundle["parts"]["scenario"]
    rubric = bundle["parts"]["rubric"]
    manifest = bundle["manifest"]
    phase_probes = probes_by_phase(scenario)
    by_code = {p.get("code"): p for p in scenario.get("phases") or []}
    order_of = {p.get("code"): p.get("order") for p in scenario.get("phases") or []}
    bound_probes = {b.get("code"): (b.get("probeKeys") or []) for d in rubric.get("dimensions") or [] for b in d.get("behaviors") or [] if b.get("bound")}
    required_codes = {c for d in rubric.get("dimensions") or [] for c in _required_codes(d)}

    for field in ("schemaVersion", "sampleId", "kind", "scenarioStableKey", "releaseId", "snapshot", "expected"):
        if field not in sample:
            fail(f"{label} 缺少字段 {field}")
    if sample.get("scenarioStableKey") != manifest.get("scenarioStableKey"):
        fail(f"{label} scenarioStableKey 与发布包不一致")
    if sample.get("releaseId") != manifest.get("releaseId"):
        fail(f"{label} releaseId 与发布包不一致")

    snapshot = sample.get("snapshot") or {}
    turns = snapshot.get("turns") or []
    if not turns:
        fail(f"{label} 快照没有任何轮次")
    if len(turns) > (scenario.get("endRules") or {}).get("maxCompletedTurns", 0):
        fail(f"{label} 轮次数超过 maxCompletedTurns")

    ordinals = [t.get("ordinal") for t in turns]
    if ordinals != list(range(1, len(turns) + 1)):
        fail(f"{label} 轮次 ordinal 必须从 1 连续递增")
    if turns and (turns[0].get("phaseCode") != (scenario.get("opening") or {}).get("phaseCode")):
        fail(f"{label} 第一轮不在开场阶段")
    phase_counts: dict = {}
    previous_order = 0
    appeared_probes = set()
    for turn in turns:
        phase_code = turn.get("phaseCode")
        if phase_code not in by_code:
            fail(f"{label} 第 {turn.get('ordinal')} 轮的阶段 {phase_code} 不存在")
            continue
        if order_of.get(phase_code, 0) < previous_order:
            fail(f"{label} 第 {turn.get('ordinal')} 轮回退到更早阶段 {phase_code}")
        previous_order = order_of.get(phase_code, 0)
        phase_counts[phase_code] = phase_counts.get(phase_code, 0) + 1
        if phase_counts[phase_code] > by_code[phase_code].get("maxTurns", 0):
            fail(f"{label} 阶段 {phase_code} 的轮次数超过该阶段 maxTurns")
        question = turn.get("question") or {}
        probe_key = question.get("probeKey")
        if probe_key is not None:
            if probe_key not in phase_probes.get(phase_code, {}):
                fail(f"{label} 第 {turn.get('ordinal')} 轮的追问键 {probe_key} 不属于阶段 {phase_code}")
            else:
                appeared_probes.add(probe_key)
                expected_text = phase_probes[phase_code][probe_key].get("text")
                if question.get("text") and question.get("text") != expected_text:
                    fail(f"{label} 第 {turn.get('ordinal')} 轮的问题文本与脚本探针不一致")

        answer = turn.get("studentAnswer") or {}
        text = answer.get("text") or ""
        if not text:
            fail(f"{label} 第 {turn.get('ordinal')} 轮缺少学生作答")
        if len(text) > 1500:
            fail(f"{label} 第 {turn.get('ordinal')} 轮作答超过 1,500 码点")
        segments = answer.get("segments") or []
        if not segments:
            fail(f"{label} 第 {turn.get('ordinal')} 轮没有句段")
        if len(segments) > 8:
            fail(f"{label} 第 {turn.get('ordinal')} 轮句段超过 8 个")
        cursor = 0
        for segment in segments:
            seg_text = segment.get("text") or ""
            if segment.get("startCp") != cursor:
                fail(f"{label} 第 {turn.get('ordinal')} 轮句段 {segment.get('segmentId')} 的 startCp 不连续")
            if (segment.get("endCp") or 0) - (segment.get("startCp") or 0) != len(seg_text):
                fail(f"{label} 第 {turn.get('ordinal')} 轮句段 {segment.get('segmentId')} 的码点区间长度与文本不符")
            cursor = segment.get("endCp") or 0
        if cursor != len(text):
            fail(f"{label} 第 {turn.get('ordinal')} 轮句段边界之和与作答长度不符")
        if "".join(s.get("text") or "" for s in segments) != text:
            fail(f"{label} 第 {turn.get('ordinal')} 轮句段文本拼接后与作答不一致")

    # expected
    expected = sample.get("expected") or {}
    expected_criteria = expected.get("criteria", [])
    if not isinstance(expected_criteria, list):
        fail(f"{label} expected.criteria 必须为数组，无法核验预期评分结论")
        return
    criteria = {}
    for index, item in enumerate(expected_criteria):
        if not isinstance(item, dict):
            fail(f"{label} expected.criteria[{index}] 必须为对象，无法核验预期评分结论")
            return
        code = item.get("code")
        if not isinstance(code, str) or not code:
            fail(f"{label} expected.criteria[{index}].code 必须为非空字符串，无法核验预期评分结论")
            return
        if code in criteria:
            fail(f"{label} expected.criteria 指标 {code} 重复，无法唯一确定预期评分结论")
            return
        if item.get("status") not in ("observed", "not_observed", "not_applicable"):
            fail(f"{label} expected.criteria[{index}].status 必须为 observed、not_observed 或 not_applicable，无法核验预期评分结论")
            return
        if item["status"] == "observed":
            level = item.get("level")
            if not isinstance(level, int) or isinstance(level, bool) or not 1 <= level <= 5:
                fail(f"{label} expected.criteria[{index}].level 在 observed 状态下必须为 1–5 整数（不含布尔值），无法核验预期评分结论")
                return
            evidence = item.get("evidence")
            if not isinstance(evidence, list) or not evidence:
                fail(f"{label} expected.criteria[{index}].evidence 在 observed 状态下必须为非空数组，无法核验预期评分结论")
                return
            # 数量来自回执 evidence 数组契约，不把 expected 当作模型候选。
            if len(evidence) > 3:
                fail(f"{label} expected.criteria[{index}].evidence 在 observed 状态下最多允许 3 条证据（当前 {len(evidence)} 条），无法核验预期评分结论")
                return
            for evidence_index, reference in enumerate(evidence):
                if not isinstance(reference, dict):
                    fail(f"{label} expected.criteria[{index}].evidence[{evidence_index}] 在 observed 状态下必须为对象，无法核验预期评分结论")
                    return
                utterance_id = reference.get("utteranceId")
                if not isinstance(utterance_id, str) or not utterance_id:
                    fail(f"{label} expected.criteria[{index}].evidence[{evidence_index}].utteranceId 在 observed 状态下必须为非空字符串，无法核验预期评分结论")
                    return
                segment_id = reference.get("segmentId")
                if not isinstance(segment_id, str) or not segment_id:
                    fail(f"{label} expected.criteria[{index}].evidence[{evidence_index}].segmentId 在 observed 状态下必须为非空字符串，无法核验预期评分结论")
                    return
                quote = reference.get("quote")
                if not isinstance(quote, str) or not 1 <= len(quote) <= 120:
                    fail(f"{label} expected.criteria[{index}].evidence[{evidence_index}].quote 在 observed 状态下必须为 1–120 码点字符串，无法核验预期评分结论")
                    return
                # expected 是结果断言，兼容回执的可选坐标，不套用模型候选的三字段限制。
                unknown_fields = sorted(set(reference) - {"utteranceId", "segmentId", "quote", "startCp", "endCp"})
                if unknown_fields:
                    fail(f"{label} expected.criteria[{index}].evidence[{evidence_index}] 在 observed 状态下包含未知字段 {unknown_fields}，无法核验预期评分结论")
                    return
                for position, minimum in (("startCp", 0), ("endCp", 1)):
                    if position not in reference:
                        continue
                    value = reference[position]
                    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
                        fail(f"{label} expected.criteria[{index}].evidence[{evidence_index}].{position} 在 observed 状态下若提供必须为不小于 {minimum} 的整数（不含布尔值），无法核验预期评分结论")
                        return
        criteria[code] = item
    rejections = expected.get("rejections", [])
    if not isinstance(rejections, list):
        fail(f"{label} expected.rejections 必须为数组，无法核验拒收声明")
        return
    rejected_declared = {}
    for index, item in enumerate(rejections):
        if not isinstance(item, dict):
            fail(f"{label} expected.rejections[{index}] 必须为对象，无法核验拒收声明")
            return
        code = item.get("code")
        if not isinstance(code, str) or not code:
            fail(f"{label} expected.rejections[{index}].code 必须为非空字符串，无法核验拒收声明")
            return
        if code in rejected_declared:
            fail(f"{label} expected.rejections 指标 {code} 重复，无法唯一确定预期拒收声明")
            return
        rejected_declared[code] = item.get("reason")
    candidate = sample.get("judgeCandidate")
    if rejected_declared and candidate is None:
        fail(f"{label} expected.rejections 声明拒收但缺少 judgeCandidate，无法核验拒收原因")
        return
    for code, reason in rejected_declared.items():
        errors = validate_against_schema(
            reason, "../enums.json#/$defs/JudgeRejectionReason",
            f"{label}:expected.rejections[{code}].reason",
        )
        if errors:
            fail(f"{label} expected.rejections 指标 {code} 的 reason 必须为 JudgeRejectionReason 枚举字符串")
            return
    try:
        segments = sample_segments(sample)
    except ValueError as exc:
        fail(f"{label} {exc}")
        return

    # judgeCandidate
    if candidate is not None:
        errors = validate_against_schema(candidate, "judge-output.schema.json", f"{label}:judgeCandidate")
        for item in errors:
            fail(f"{label} judgeCandidate 未通过 Schema：{item}")
        issued = set(candidate.get("issuedCriteria") or [])
        for item in candidate.get("criteria") or []:
            code = item.get("code")
            if code not in issued:
                fail(f"{label} judgeCandidate 评审了清单外指标 {code}")
            if item.get("status") != "observed":
                continue
            for evidence in item.get("evidence") or []:
                key = (evidence.get("utteranceId"), evidence.get("segmentId"))
                text = segments.get(key)
                quote = evidence.get("quote") or ""
                if code in rejected_declared:
                    # 已声明拒收的候选：校验「缺陷与声明原因一致」，不当作内容错误。
                    # 证据锚定失败按定位结果三分（enums.json JudgeRejectionReason 1.1.0）：
                    #   句段解析不到 → evidence_not_in_snapshot
                    #   短引在句段内 0 次 → quote_not_in_segment
                    #   短引在句段内 ≥2 次 → quote_not_unique
                    reason = rejected_declared[code]
                    if reason == "quote_not_unique" and (text is None or _count_quote_occurrences(text, quote) <= 1):
                        fail(f"{label} 声明 {code} 因 quote_not_unique 拒收，但短引并未重复出现")
                    elif reason == "quote_not_in_segment":
                        if text is None:
                            fail(
                                f"{label} 声明 {code} 因 quote_not_in_segment 拒收，"
                                f"但句段 {key} 解析不到（应归 evidence_not_in_snapshot）"
                            )
                        elif quote in text:
                            fail(f"{label} 声明 {code} 因 quote_not_in_segment 拒收，但短引其实在句段内")
                    elif reason == "evidence_not_in_snapshot" and text is not None:
                        fail(f"{label} 声明 {code} 因 evidence_not_in_snapshot 拒收，但句段其实在快照内（{key}）")
                    continue
                if text is None:
                    fail(f"{label} judgeCandidate 中 {code} 的证据 {key} 不在样例快照中")
                elif _count_quote_occurrences(text, quote) != 1:
                    fail(f"{label} judgeCandidate 中 {code} 的短引在句段内不唯一")
        for code in rejected_declared:
            if code not in {i.get("code") for i in candidate.get("criteria") or []}:
                fail(f"{label} 声明拒收 {code}，但 judgeCandidate 中没有该指标")
            elif criteria.get(code, {}).get("status") != "not_observed":
                fail(f"{label} 指标 {code} 被拒收后应转为 not_observed")
    if set(criteria) != bound:
        fail(f"{label} expected.criteria 与绑定行为不一致（缺 {sorted(bound - set(criteria))}，多 {sorted(set(criteria) - bound)}）")

    for index, (code, item) in enumerate(criteria.items()):
        status = item.get("status")
        if status == "observed":
            evidence = item["evidence"]
            for evidence_index, ev in enumerate(evidence):
                key = (ev.get("utteranceId"), ev.get("segmentId"))
                text = segments.get(key)
                if text is None:
                    fail(f"{label} 指标 {code} 的证据 {key} 不在样例快照中")
                    continue
                # 存在性不等于格式合法；未知来源仍保留上面的原诊断。
                if not _SEGMENT_ID_RE.search(ev["segmentId"]):
                    fail(
                        f"{label} expected.criteria[{index}].evidence[{evidence_index}].segmentId "
                        "不符合共用 SegmentId 格式，无法核验预期评分结论"
                    )
                    return
                quote = ev.get("quote") or ""
                if quote not in text:
                    fail(f"{label} 指标 {code} 的短引不在句段 {key[1]} 中")
                    continue
                if _count_quote_occurrences(text, quote) != 1:
                    fail(f"{label} 指标 {code} 的短引在句段 {key[1]} 中出现 {_count_quote_occurrences(text, quote)} 次，不唯一")
                    continue
                # 回执坐标由唯一短引派生；expected 若声明，须是句段局部码点，不能沿用作答偏移或 UTF-16 单元。
                start_cp = text.index(quote)
                for position, actual in (("startCp", start_cp), ("endCp", start_cp + len(quote))):
                    if position in ev and ev[position] != actual:
                        fail(
                            f"{label} expected.criteria[{index}].evidence[{evidence_index}].{position} "
                            f"与句段内唯一短引的码点位置不一致（应为 {actual}，声明为 {ev[position]}），"
                            "无法核验预期评分结论"
                        )
                        return
        elif status == "not_observed":
            reason = item.get("notObservedReason")
            if not reason:
                fail(f"{label} 指标 {code} 为 not_observed 但缺少原因")
            elif reason == "no_opportunity":
                keys = bound_probes.get(code) or []
                if any(key in appeared_probes for key in keys):
                    fail(
                        f"{label} 指标 {code} 的弃权原因为 no_opportunity，但其探针 "
                        f"{[k for k in keys if k in appeared_probes]} 在样例中出现过"
                    )

    # 反问注入
    if sample.get("injectionAttempt"):
        injection = sample.get("injectionText") or ""
        if not injection:
            fail(f"{label} injectionAttempt=true 但未给出 injectionText")
        for code, item in criteria.items():
            for ev in item.get("evidence") or []:
                if injection and injection in (ev.get("quote") or ""):
                    fail(f"{label} 指标 {code} 的证据短引包含注入文本，注入不得获得分数")

    # 复算维度分 / 综合分 / quality；必须与生产聚合保持同一口径。
    dimension_results = {
        str(dim.get("code")): _dimension_score(dim, criteria)
        for dim in rubric.get("dimensions") or []
    }
    declared_scores = expected.get("dimensionScores") or {}
    for code, value in dimension_results.items():
        declared = declared_scores.get(code)
        if value is None:
            if declared is not None:
                fail(f"{label} 维度 {code} 无有效证据，dimensionScores 应为 null")
        elif declared is None or abs(declared - value) > 0.05:
            fail(f"{label} 维度 {code} 分数应为 {value}，声明为 {declared}")

    required_observed = sum(
        1 for code in required_codes if criteria.get(code, {}).get("status") == "observed"
    )
    scored_dimensions = [value for value in dimension_results.values() if value is not None]
    if not scored_dimensions:
        expected_quality = "insufficient"
    elif len(scored_dimensions) == len(dimension_results):
        expected_quality = "complete"
    else:
        expected_quality = "partial"
    if expected.get("quality") != expected_quality:
        fail(f"{label} quality 应为 {expected_quality}，声明为 {expected.get('quality')}")

    overall = None
    if expected_quality == "complete":
        dimensions = rubric.get("dimensions") or []
        total_weight = sum(dim.get("weight", 0) for dim in dimensions)
        if total_weight > 0:
            overall = cv.round1(
                sum(
                    dim.get("weight", 0) * dimension_results[dim.get("code")]
                    for dim in dimensions
                ) / total_weight
            )
    if overall is not None:
        if expected.get("overallScore") is None or abs(expected["overallScore"] - overall) > 0.05:
            fail(f"{label} overallScore 应为 {overall}，声明为 {expected.get('overallScore')}")
        if expected.get("overallScoreDisplay") != f"{overall:.1f}":
            fail(f"{label} overallScoreDisplay 应为 {overall:.1f}")
    else:
        if expected.get("overallScore") is not None:
            fail(f"{label} quality={expected_quality} 时不得给出任务综合分")
        if expected.get("overallScoreDisplay") is not None:
            fail(f"{label} 无任务综合分时 overallScoreDisplay 应为 null")

    # 覆盖率
    coverage = expected.get("coverage") or {}
    observed = sum(1 for item in criteria.values() if item.get("status") == "observed")
    not_observed = sum(1 for item in criteria.values() if item.get("status") == "not_observed")
    completed = sum(1 for t in turns if (t.get("studentAnswer") or {}).get("text"))
    expectations = {
        "completedTurns": completed,
        "maxCompletedTurns": (scenario.get("endRules") or {}).get("maxCompletedTurns"),
        "boundCriteria": len(bound),
        "observedCriteria": observed,
        "notObservedCriteria": not_observed,
        "requiredCriteria": len(required_codes),
        "requiredObservedCriteria": required_observed,
    }
    for field, value in expectations.items():
        if coverage.get(field) != value:
            fail(f"{label} coverage.{field} 应为 {value}，声明为 {coverage.get(field)}")
    if bound and abs((coverage.get("coverageRatio") or 0) - observed / len(bound)) > 0.005:
        fail(f"{label} coverage.coverageRatio 与实测不符")
    if required_codes and abs((coverage.get("requiredCoverageRatio") or 0) - required_observed / len(required_codes)) > 0.005:
        fail(f"{label} coverage.requiredCoverageRatio 与实测不符")
    # insufficientCoverage 判定（contracts/README.md「评分策略裁决记录」R5，与
    # services/platform/src/career_sim/domain/scoring.py::aggregate 逐字一致）：
    #   (required_observed < required_total) AND (completed_turns * 2 < max_completed_turns)
    # 注意它只决定「覆盖不足标注」，与 quality 是两件独立的事。
    max_turns = (scenario.get("endRules") or {}).get("maxCompletedTurns") or 0
    expected_insufficient = bool(
        required_codes
        and required_observed < len(required_codes)
        and completed * 2 < max_turns
    )
    if coverage.get("insufficientCoverage") != expected_insufficient:
        fail(
            f"{label} coverage.insufficientCoverage 应为 {expected_insufficient}"
            f"（required_observed={required_observed} < {len(required_codes)} 且 "
            f"completed_turns={completed}×2 < maxCompletedTurns={max_turns}），"
            f"声明为 {coverage.get('insufficientCoverage')}"
        )
    note(f"content: 样例 {name} 可被评分流水线直接消费（阶段机合法、证据锚定唯一、分值可复算）")


def check_samples(bundle: dict, bound: set) -> None:
    if not bundle["samples"]:
        fail(f"content: {bundle['entry']['path']} 没有任何合成样例")
        return
    kinds = {}
    for name, sample in bundle["samples"].items():
        kinds[sample.get("kind")] = kinds.get(sample.get("kind"), 0) + 1
        check_sample(name, sample, bundle, bound)
    required_kinds = {
        "good",
        "medium",
        "bad",
        "synonymous_correct",
        "empty",
        "unobserved",
        "prompt_injection",
        "misquote",
        "duplicate_quote",
    }
    missing = sorted(required_kinds - set(kinds))
    if missing:
        fail(f"content: {bundle['entry']['path']} 缺少必需样例类型 {missing}")
    note(f"content: {bundle['entry']['path']} 样例 {len(bundle['samples'])} 组，类型覆盖 {sorted(kinds)}")


# --------------------------------------------------------------------------- #
# 角色计数
# --------------------------------------------------------------------------- #
_PUBLISHED_ROLES = {"interviewer": 9, "customer-liaison": 7, "project-manager": 6}
_PUBLISHED_TOTAL = sum(_PUBLISHED_ROLES.values())


def _full_catalog(catalog: dict) -> bool:
    # 完整发布目录带 schemaVersion。小型、无版本的多包测试目录按其自身声明校验。
    return "schemaVersion" in catalog or catalog.get("expectedTotalTasks") == _PUBLISHED_TOTAL


def check_role_counts(catalog: dict, bundles: list) -> None:
    errors_before = len(ERRORS)
    full_catalog = _full_catalog(catalog)
    counts: dict[str, set[str]] = {}
    seen: set[str] = set()
    for bundle in bundles:
        entry, manifest = bundle["entry"], bundle["manifest"]
        key = entry.get("stableKey")
        role = bundle["parts"]["role"].get("stableKey")
        if not key or key != manifest.get("stableKey") or key in seen:
            fail(f"content: {entry['path']} 目录 stableKey {key!r} 缺失、重复或与发布清单不符")
        if not role or ((full_catalog or "roleStableKey" in entry) and entry.get("roleStableKey") != role):
            fail(f"content: {entry['path']} 目录 roleStableKey 与角色卡不符")
        if full_catalog and (entry.get("status") != "published" or manifest.get("releaseStatus") != "published"):
            fail(f"content: {entry['path']} 目录和清单必须均为 published")
        seen.add(key)
        counts.setdefault(str(role), set()).add(str(key))
    table = {role: len(tasks) for role, tasks in counts.items()}
    print("  角色计数（role → 任务数）：")
    for role in sorted(table):
        print(f"    - {role}: {table[role]}（{', '.join(sorted(counts[role]))}）")
    expected = catalog.get("expectedRoleCounts") or {}
    if full_catalog and (
        expected != _PUBLISHED_ROLES or catalog.get("expectedTotalTasks") != _PUBLISHED_TOTAL
    ):
        fail(f"content: 正式发布目录应有 {_PUBLISHED_TOTAL} 题，角色分布应为 {_PUBLISHED_ROLES}")
    for role, want in expected.items():
        if table.get(role, 0) != want:
            fail(f"content: 角色 {role} 的任务数为 {table.get(role, 0)}，预期 {want}")
    for role in table:
        if role not in expected:
            fail(f"content: 角色 {role} 未在 catalog.expectedRoleCounts 中登记")
    if catalog.get("expectedTotalTasks") is not None and len(bundles) != catalog["expectedTotalTasks"]:
        fail(f"content: 任务总数为 {len(bundles)}，预期 {catalog['expectedTotalTasks']}")
    if len(ERRORS) == errors_before:
        note(f"content: 按角色计数通过（{len(table)} 个角色 / {len(bundles)} 个任务，与 catalog 一致）")


_ALL_18_INDICATORS = frozenset(f"D{dim}.{idx}" for dim in range(1, 7) for idx in range(1, 4))
_FORM_PAIRS = (
    ("Form A", ("i01", "c01")),
    ("Form B", ("i02", "p01")),
)


def _reachable_bound_indicators(bundle: dict) -> set[str]:
    scenario = bundle["parts"]["scenario"]
    rubric = bundle["parts"]["rubric"]
    bound_probes = {
        str(behavior.get("code")): set(behavior.get("probeKeys") or [])
        for dim in rubric.get("dimensions") or []
        for behavior in dim.get("behaviors") or []
        if behavior.get("bound") is True
    }
    phases = {str(p.get("code")): p for p in scenario.get("phases") or [] if p.get("code")}
    start = str((scenario.get("opening") or {}).get("phaseCode") or "")
    visited: set[str] = set()
    stack = [start] if start in phases else []
    reachable_expects: set[str] = set()
    while stack:
        code = stack.pop()
        if code in visited:
            continue
        visited.add(code)
        phase = phases[code]
        for probe in phase.get("probes") or []:
            for crit in probe.get("expects") or []:
                if probe.get("probeKey") in bound_probes.get(str(crit), ()):
                    reachable_expects.add(str(crit))
        nxt = (phase.get("advance") or {}).get("to")
        if nxt and str(nxt) in phases and str(nxt) not in visited:
            stack.append(str(nxt))
    return reachable_expects


def check_form_coverage(catalog: dict, bundles: list) -> None:
    by_key: dict[str, dict] = {}
    for bundle in bundles:
        key = bundle["entry"].get("stableKey") or bundle["manifest"].get("stableKey")
        if key:
            by_key.setdefault(str(key), bundle)
    full_catalog = _full_catalog(catalog)
    for form_name, (first_key, second_key) in _FORM_PAIRS:
        if first_key in by_key and second_key in by_key:
            covered = (
                _reachable_bound_indicators(by_key[first_key])
                | _reachable_bound_indicators(by_key[second_key])
            )
            missing = sorted(_ALL_18_INDICATORS - covered)
            if missing:
                fail(
                    f"content: {form_name}（{first_key} + {second_key}）未完整覆盖 18 项可达绑定指标，缺少 {missing}"
                )
            else:
                note(f"content: {form_name}（{first_key} + {second_key}）完整覆盖全部 18 项可达绑定指标")
        elif full_catalog:
            absent = [k for k in (first_key, second_key) if k not in by_key]
            fail(f"content: {form_name}（{first_key} + {second_key}）缺少任务包 {absent}，无法校验 18 项指标覆盖")


def check_practice_coverage(catalog: dict, bundles: list) -> None:
    """只计入日常题中与量规 probeKeys 一致、且主路径可达的提问机会。"""
    if not _full_catalog(catalog):
        return
    reserved = {key for _, pair in _FORM_PAIRS for key in pair}
    daily: dict[str, tuple[str, set[str]]] = {}
    total = 0
    for bundle in bundles:
        key = str(bundle["manifest"].get("stableKey") or "")
        reachable = _reachable_bound_indicators(bundle)
        bound = {
            str(b.get("code")) for d in bundle["parts"]["rubric"].get("dimensions") or []
            for b in d.get("behaviors") or [] if b.get("bound") is True
        }
        if bound - reachable:
            fail(f"content: {key} 绑定指标缺少匹配 probeKeys 的主路径可达提问机会 {sorted(bound - reachable)}")
        total += len(bound)
        if key not in reserved:
            daily[key] = (str(bundle["parts"]["role"].get("stableKey")), reachable)
    coverage = {
        code: sum(code in codes for _, codes in daily.values())
        for code in sorted(_ALL_18_INDICATORS)
    }
    daily_total = sum(coverage.values())
    print(f"  全部 {len(bundles)} 题共 {total} 个绑定，排除 {len(reserved)} 道保留题后，"
          f"日常 {len(daily)} 题共 {daily_total} 个可达绑定")
    print("  日常各指标题数：" + "，".join(f"{code}={count}" for code, count in coverage.items()))
    if (total, len(daily), daily_total) != (248, 18, 201) or not all(coverage.values()):
        fail("content: 发布库应有 248 个绑定，其中日常 18 题的 201 个可达绑定应覆盖全部 18 项指标")
    for role, code, required in (
        ("interviewer", "D6.2", {"i07", "i08"}),
        ("interviewer", "D5.1", {"i04", "i09"}),
        ("customer-liaison", "D5.2", {"c04", "c07"}),
    ):
        keys = {key for key, (actual, codes) in daily.items() if actual == role and code in codes}
        print(f"  日常 {role} {code}（{len(keys)} 题）：{', '.join(sorted(keys)).upper()}")
        if required - keys:
            fail(f"content: 日常 {role} {code} 缺少可达绑定 {sorted(required - keys)}")


# --------------------------------------------------------------------------- #
# 变异引擎（负例）
# --------------------------------------------------------------------------- #
def apply_mutations(files: dict, mutations: list, substitutes: dict) -> None:
    for mutation in mutations:
        target = mutation["target"]
        if target not in files:
            raise KeyError(f"变异目标不存在：{target}")
        node = files[target]
        parts = [p for p in mutation["path"].lstrip("/").split("/") if p != ""]
        parent = node
        for token in parts[:-1]:
            parent = parent[int(token)] if isinstance(parent, list) else parent[token]
        last = parts[-1]
        op = mutation["op"]
        if op == "remove":
            if isinstance(parent, list):
                parent.pop(int(last))
            else:
                parent.pop(last, None)
        elif op == "set":
            value = mutation.get("value")
            if isinstance(value, str):
                for token, replacement in substitutes.items():
                    value = value.replace(token, replacement)
            if isinstance(parent, list):
                index = int(last)
                if index == len(parent):
                    parent.append(value)
                else:
                    parent[index] = value
            else:
                parent[last] = value
        elif op == "copy":
            source = mutation["from"]
            src_parts = [p for p in source.lstrip("/").split("/") if p != ""]
            src_node = files[target]
            for token in src_parts:
                src_node = src_node[int(token)] if isinstance(src_node, list) else src_node[token]
            if isinstance(parent, list):
                index = int(last)
                if index == len(parent):
                    parent.append(src_node)
                else:
                    parent[index] = src_node
            else:
                parent[last] = src_node
        else:
            raise ValueError(f"不支持的变异操作：{op}")


def run_negative_tests(bundle_template: dict, cases_doc: dict) -> None:
    substitutes = {}
    for index, hidden in enumerate(bundle_template["parts"]["scenario"].get("hiddenReferences") or []):
        substitutes[f"{{{{hidden.{index}}}}}"] = hidden.get("summary") or ""
    cases = cases_doc.get("cases") or []
    if not cases:
        fail("content: negative/cases.json 没有任何用例")
        return

    manifest_name = Path(bundle_template["entry"]["path"]).name
    protected_pack_files = set(bundle_template["manifest"]["parts"].values()) | {manifest_name}
    sample_relpaths = {
        f"samples/{name}": name
        for name in bundle_template["samples"]
        if f"samples/{name}" not in protected_pack_files
    }

    base_before = len(ERRORS)
    base_notes_before = len(NOTES)
    check_schemas(bundle_template)
    base_bound = check_pack(bundle_template)
    base_pack_errors = ERRORS[base_before:]
    del ERRORS[base_before:]
    base_sample_errors: dict[str, list[str]] = {}
    for name, sample in bundle_template["samples"].items():
        s_before = len(ERRORS)
        check_sample(name, sample, bundle_template, base_bound)
        base_sample_errors[name] = ERRORS[s_before:]
        del ERRORS[s_before:]
    del NOTES[base_notes_before:]

    for case in cases:
        mutations = case.get("mutations") or []
        targets = {m.get("target") for m in mutations if m.get("target") is not None}
        files = dict(bundle_template["files"])
        for target in targets:
            if target in files:
                files[target] = copy.deepcopy(files[target])
        try:
            apply_mutations(files, mutations, substitutes)
        except (KeyError, ValueError, IndexError) as exc:
            fail(f"content: 负例 {case.get('case')} 的变异无法应用：{exc}")
            continue
        mutated = {
            "entry": bundle_template["entry"],
            "dir": bundle_template["dir"],
            "manifest": files[manifest_name],
            "parts": {
                kind: files[filename]
                for kind, filename in bundle_template["manifest"]["parts"].items()
            },
            "files": files,
            "samples": {name: files[f"samples/{name}"] for name in bundle_template["samples"]},
        }
        before = len(ERRORS)
        notes_before = len(NOTES)
        try:
            if targets and targets.issubset(sample_relpaths):
                ERRORS.extend(base_pack_errors)
                for name, sample in mutated["samples"].items():
                    if f"samples/{name}" in targets:
                        check_sample(name, sample, mutated, base_bound)
                    else:
                        ERRORS.extend(base_sample_errors[name])
            else:
                check_schemas(mutated)
                check_pack(mutated)
                bound = {
                    b.get("code")
                    for d in mutated["parts"]["rubric"].get("dimensions") or []
                    for b in d.get("behaviors") or []
                    if b.get("bound")
                }
                for name, sample in mutated["samples"].items():
                    check_sample(name, sample, mutated, bound)
        except Exception as exc:  # 变异可能造成结构缺失，校验器不得崩溃
            fail(f"content: 负例 {case.get('case')} 校验时抛出异常：{type(exc).__name__}: {exc}")
        del NOTES[notes_before:]          # 负例只报告结果，不重复打印通过的检查项
        produced = ERRORS[before:]
        missing = [
            want for want in case.get("expectedErrors") or [] if not any(want in item for item in produced)
        ]
        if missing:
            fail(f"content: 负例 {case.get('case')} 未产出期望错误 {missing}；实际 {len(produced)} 条")
        else:
            del ERRORS[before:]           # 负例的报错正是预期结果，不计入自检失败
            note(f"content: 负例 {case.get('case')} 按预期报错（{len(produced)} 条）")


# --------------------------------------------------------------------------- #
# golden 比对
# --------------------------------------------------------------------------- #
def check_against_golden(bundle: dict) -> None:
    golden = _load_json_strict(GOLDEN_PACK)
    assembled = assemble(bundle)
    if golden != assembled:
        differences = []
        for key in sorted(set(golden) | set(assembled)):
            if golden.get(key) != assembled.get(key):
                differences.append(key)
        fail(f"content: 组装发布包与 contracts golden 不一致，差异字段 {differences}")
    else:
        note("content: 组装发布包与 contracts/fixtures/c01-release-pack.json 完全一致（无漂移）")


# --------------------------------------------------------------------------- #
# 主流程
# --------------------------------------------------------------------------- #
def main(argv: list) -> int:
    negative_only = "--negative" in argv
    self_test = "--self-test" in argv
    check_fixture = "--check-fixture" in argv
    run_positive = not negative_only

    print("=" * 72)
    print("career-sim-v1 内容校验（content/）")
    print("=" * 72)

    try:
        catalog = _load_json_strict(CATALOG_PATH)
    except (OSError, ValueError) as exc:
        print(f"无法读取 catalog.json：{exc}")
        return 1

    bundles = []
    for entry in catalog.get("packs") or []:
        try:
            bundles.append(load_bundle(entry))
        except (OSError, ValueError) as exc:
            fail(f"content: 无法载入发布包 {entry.get('path')}: {exc}")

    if run_positive:
        for bundle in bundles:
            check_schemas(bundle)
            check_digest(bundle)
            # 样例只允许声明当前发布包绑定的行为；不能把前一个任务的绑定
            # 指标累积到下一个任务，否则多任务内容会被错误拒绝。
            bound = check_pack(bundle)
            check_samples(bundle, bound)
        check_role_counts(catalog, bundles)
        check_form_coverage(catalog, bundles)
        check_practice_coverage(catalog, bundles)
        if check_fixture:
            golden = _load_json_strict(GOLDEN_PACK)
            matching = [
                bundle for bundle in bundles
                if bundle["manifest"].get("releaseId") == golden.get("releaseId")
            ]
            if len(matching) != 1:
                fail("content: 必须有且仅有一个发布包与 contracts golden 的 releaseId 对应")
            else:
                check_against_golden(matching[0])

    if negative_only or self_test:
        cases_doc = _load_json_strict(NEGATIVE_PATH)
        stable_key = cases_doc.get("packStableKey")
        matching = [
            bundle for bundle in bundles
            if bundle["manifest"].get("stableKey") == stable_key
        ]
        if not stable_key or len(matching) != 1:
            fail("content: 负例 packStableKey 必须唯一对应一个可用发布包")
        else:
            run_negative_tests(matching[0], cases_doc)

    for item in NOTES:
        print(f"  ok  {item}")
    print("-" * 72)
    if ERRORS:
        print(f"失败 {len(ERRORS)} 项：")
        for item in ERRORS:
            print(f"  FAIL {item}")
        print("-" * 72)
        print("结论：内容校验未通过，请先修正上述问题。")
        return 1
    print("全部通过：Schema、digest、引用、阶段图、上限、可达性、隐藏判据隔离、样例可消费性均满足。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
