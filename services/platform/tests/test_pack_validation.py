"""发布包业务不变量（内容校验器）。

对应 docs/ai-and-scoring.md §1 §2 §3 与 docs/domain-and-api.md §1 的跨字段规则；
seed 与内容发布前必须全部通过。
"""

from __future__ import annotations

import copy

import pytest

from career_sim.content.checks import check_pack_invariants
from career_sim.content.pack import PackError, canonical, digest_of, load_pack


def test_golden_pack_passes_all_invariants(pack):
    assert check_pack_invariants(pack) == []


def test_digest_of_golden_pack(pack, contracts):
    """联调基线允许文档化占位 digest；真实发布前必须用 pack_digest.py 重算。

    golden fixture 可能处于两种状态之一（都是合法的）：
    - 仍是 ``sha256:deadbeef…`` 占位值 → 与复算值不同，seed 只告警；
    - 已由工具重算为真实 digest → 与复算值一致，seed 直接通过。
    """
    computed = digest_of(pack)
    assert computed.startswith("sha256:")
    assert len(computed) == len("sha256:") + 64
    if pack.digest.startswith("sha256:deadbeef"):
        assert pack.digest != computed
    else:
        assert pack.digest == computed, "非占位 digest 必须与复算值一致"


def test_canonical_matches_contracts_tool(pack, contracts):
    """与 contracts/tools/pack_digest.py 的规范化算法一致。"""
    tool_path = contracts.root / "tools" / "pack_digest.py"
    if not tool_path.is_file():
        pytest.skip("contracts/tools/pack_digest.py 不存在")
    import importlib.util

    spec = importlib.util.spec_from_file_location("pack_digest_tool", tool_path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert canonical(pack.raw.get("content")) == module.canonical(pack.raw.get("content"))
    assert digest_of(pack) == module.digest_of(pack.raw)


def test_version_mismatch_is_rejected(pack):
    broken = copy.deepcopy(pack.raw)
    broken["roleVersion"] = 99
    from career_sim.content.pack import ReleasePack

    errors = check_pack_invariants(ReleasePack(raw=broken))
    assert any("roleVersion" in item for item in errors), errors


def test_dead_branch_in_phase_graph_is_rejected(pack):
    broken = copy.deepcopy(pack.raw)
    broken["content"]["scenario"]["phases"][0]["advance"]["to"] = "nowhere"
    from career_sim.content.pack import ReleasePack

    errors = check_pack_invariants(ReleasePack(raw=broken))
    assert any("死分支" in item or "不存在" in item for item in errors), errors


def test_missing_fallback_probe_is_rejected(pack):
    broken = copy.deepcopy(pack.raw)
    broken["content"]["scenario"]["fallbackProbes"] = broken["content"]["scenario"][
        "fallbackProbes"
    ][:1]
    from career_sim.content.pack import ReleasePack

    errors = check_pack_invariants(ReleasePack(raw=broken))
    assert any("故障固定追问" in item for item in errors), errors


def test_hidden_reference_in_public_field_is_rejected(pack):
    broken = copy.deepcopy(pack.raw)
    broken["content"]["scenario"]["summary"] += broken["content"]["scenario"][
        "hiddenReferences"
    ][0]["summary"]
    from career_sim.content.pack import ReleasePack

    errors = check_pack_invariants(ReleasePack(raw=broken))
    assert any("隐藏判据" in item for item in errors), errors


def test_actor_judge_must_differ(pack):
    broken = copy.deepcopy(pack.raw)
    broken["providerProfile"]["judge"]["modelId"] = broken["providerProfile"]["actor"]["modelId"]
    from career_sim.content.pack import ReleasePack

    errors = check_pack_invariants(ReleasePack(raw=broken))
    assert any("ADR-05" in item for item in errors), errors


def test_weights_must_sum_to_one(pack):
    broken = copy.deepcopy(pack.raw)
    broken["content"]["rubric"]["dimensions"][0]["weight"] = 0.5
    from career_sim.content.pack import ReleasePack

    errors = check_pack_invariants(ReleasePack(raw=broken))
    assert any("权重" in item for item in errors), errors


def test_turn_limit_above_eight_is_rejected(pack):
    broken = copy.deepcopy(pack.raw)
    broken["content"]["scenario"]["endRules"]["maxCompletedTurns"] = 9
    from career_sim.content.pack import ReleasePack

    errors = check_pack_invariants(ReleasePack(raw=broken))
    assert any("上限" in item for item in errors), errors


def test_bound_criteria_and_required_metrics(pack):
    assert len(pack.bound_criteria) == 11
    assert set(pack.required_criteria) == {"D1.1", "D2.2", "D3.1", "D4.2", "D5.1", "D6.2"}
    assert pack.required_criteria == tuple(sorted(pack.required_criteria))


def test_phase_ordering_and_terminal(pack):
    phases = pack.phases
    assert [p.code for p in phases] == [
        "impact_ack",
        "deadline_probe",
        "options_compare",
        "next_update",
    ]
    assert phases[-1].terminal is True
    assert pack.terminal_phase == "next_update"


def test_allowed_facts_respects_disclosure_phase(pack):
    early = [rule["factId"] for rule in pack.allowed_facts("impact_ack")]
    late = [rule["factId"] for rule in pack.allowed_facts("deadline_probe")]
    assert early == ["fact.delay-two-days"]
    assert "fact.core-trial-friday" in late


def test_pack_requires_seeded_content(pack):
    for key in ("role", "scenario", "rubric", "prompt", "scorerPolicy"):
        assert key in pack.content


def test_load_pack_rejects_bad_json():
    with pytest.raises(PackError):
        load_pack("{not json", from_path=False)


def test_public_summary_hides_hidden_references(pack):
    from career_sim.content.pack import pack_public_summary

    summary = pack_public_summary(pack)
    assert set(summary) >= {"stableKey", "title", "summary", "goal", "releaseId"}
    blob = str(summary)
    for ref in pack.hidden_references:
        assert ref["summary"] not in blob
        assert ref["refId"] not in blob
