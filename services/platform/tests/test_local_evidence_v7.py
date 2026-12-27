"""The local model sees relevant student choices, without a preassigned grade."""

from dataclasses import replace

import pytest

from career_sim.providers.base import ConfirmedAnswer, JudgeRequest
from career_sim.providers.local_evidence import candidate_refs
from career_sim.textutil import segment_text


def _request(*words: str, asked: str = "D5.1"):
    codes = ("D5.1", "D5.2", "D5.3", "D3.2", "D4.3", "D6.1")
    answers = tuple(
        ConfirmedAnswer(f"a{n}", n, word, (("m", word),), question="你说不必审批？")
        for n, word in enumerate(words, 1)
    )
    request = JudgeRequest(
        request_key="test", snapshot_id="snapshot", scenario_stable_key="C02",
        scenario_title="练习", scenario_goal="练习", issued_criteria=codes,
        confirmed_answers=answers, rubric={code: {"observable": "行为"} for code in codes},
        opportunity_turns={asked: (1,)},
    )
    refs = {f"s{a.turn_ordinal}": (a.utterance_id, "m", a.text) for a in answers}
    return request, refs


def test_local_communication_keeps_refusals_and_later_avoidance_in_context():
    request, refs = _request("我现在不想安排", "这你不生气？", "？", "？", "？")
    actual = candidate_refs(request, refs, review_format="ref-v7")
    assert actual["D5.1"] == ["s1", "s2", "s3", "s4", "s5"]
    assert actual["D5.2"] == ["s2", "s3", "s4", "s5"]
    assert not any(actual[k] for k in ("D5.3", "D3.2", "D4.3", "D6.1"))


def test_turns_include_both_attack_and_concrete_repair():
    request, refs = _request("你是傻子", "抱歉，刚才我没说清楚。我会先梳理两边的差异。")
    actual = candidate_refs(request, refs, review_format="ref-v7")
    assert actual["D5.1"] == ["s1", "s2"]
    assert actual["D5.2"] == ["s2"]
    assert all("s1" not in actual[k] for k in ("D5.3", "D3.2", "D4.3", "D6.1"))


@pytest.mark.parametrize(("code", "answer"), [
    ("D3.2", "我觉得八成是这样。"),
    ("D3.2", "我压根没看过。"),
    ("D4.3", "我就临场发挥吧。"),
    ("D4.3", "我懒得细想。"),
    ("D6.1", "干脆赌一把。"),
    ("D5.3", "一律照我的意思办。"),
    ("D3.2", "我把每一笔都比了一遍。"),
])
def test_direct_answer_without_topic_keyword_is_a_choice_only_for_asked_criterion(code, answer):
    request, refs = _request(answer, asked=code)
    assert candidate_refs(request, refs, review_format="ref-v7")[code] == ["s1"]
    assert not candidate_refs(replace(request, opportunity_turns={}), refs, review_format="ref-v7")[code]


@pytest.mark.parametrize("answer", [
    "你好。", "好的。", "我会认真对待。", "？", "你是指上周吗？", "我不能越权。",
    "他刚才说「你是傻子」。", "我不是说你是傻子。", "你是傻子的意思吗？",
])
def test_no_communication_shortcut_from_single_ambiguous_answer(answer):
    request, refs = _request(answer)
    assert not candidate_refs(request, refs, review_format="ref-v7")["D5.1"]


def test_gap_or_unrelated_reply_breaks_the_pattern():
    request, refs = _request("？", "好的。", "？")
    assert not candidate_refs(request, refs, review_format="ref-v7")["D5.1"]
    refs.pop("s2")
    assert not candidate_refs(request, refs, review_format="ref-v7")["D5.1"]


def test_do_not_take_one_excerpt_of_a_longer_answer_as_a_whole_turn():
    request, _ = _request("你是傻子。这样说很不尊重人。")
    refs = {"s1": ("a1", "m", "你是傻子。"), "s2": ("a1", "m", "这样说很不尊重人。")}
    assert not candidate_refs(request, refs, review_format="ref-v7")["D5.1"]


def test_each_turn_counts_once_and_repair_can_use_a_separate_action_segment():
    request, _ = _request("？？", "你是傻子", "抱歉，刚才我说重了。我会先梳理两边的差异。")
    answers = tuple(
        replace(a, segments=tuple((s.segment_id, s.text) for s in segment_text(a.text)))
        for a in request.confirmed_answers
    )
    refs = {
        f"{a.utterance_id}-{key}": (a.utterance_id, key, text)
        for a in answers for key, text in a.segments
    }
    actual = candidate_refs(replace(request, confirmed_answers=answers), refs, review_format="ref-v7")
    assert actual["D5.1"] == ["a2-s1", "a3-s2"]


def test_multiple_chunks_do_not_compensate_for_a_missing_segment():
    request, _ = _request("你是傻子。这样说不合适。")
    answer = request.confirmed_answers[0]
    split = replace(answer, segments=(("s1", "你是傻子。"), ("s2", "这样说不合适。")))
    refs = {"a": ("a1", "s1", "你是"), "b": ("a1", "s1", "傻子。")}
    request = replace(request, confirmed_answers=(split,))
    assert not candidate_refs(request, refs, review_format="ref-v7")["D5.1"]


def test_masked_excerpts_only_and_frozen_legacy_choices():
    request, refs = _request("你是傻子", "？", "？")
    assert not candidate_refs(request, {"s": ("a1", "m", "不清楚")}, review_format="ref-v7")["D5.1"]
    old = candidate_refs(request, refs, review_format="ref-v6")
    assert not old["D5.1"]
    assert candidate_refs(replace(request, controlled_mode=True), refs, review_format="ref-v7") == old
    assert candidate_refs(replace(request, scenario_stable_key="rewrite"), refs, review_format="ref-v7") == old
