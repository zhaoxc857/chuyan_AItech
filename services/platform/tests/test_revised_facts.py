"""面试追问以当前仍成立的自述为准。"""

import pytest

from career_sim.providers.dialogue import contradicts_revision, grounded_question
from test_dialogue_focus import _journey, _sent

_FIRST = "我们优化了跑批效率，查询耗时降了三成。"
_CORRECT = "我说错了，跑批效率没有优化，查询耗时没有下降。"
_BATCH = "你刚才提到优化了跑批效率，请提供依据。"
_RATE = "你说查询耗时降了三成，请提供依据。"


def test_real_intern_probes_respect_retraction(contracts):
    _, criteria, _, evidence = _journey(contracts, "i01", _FIRST, _CORRECT, "以我更正的为准。", "没有。")
    assert criteria.probe_text.startswith("请问业务方")
    assert evidence.probe_text.startswith("如果现在让我核对")
    for request in (criteria, evidence):
        key = request.probe_candidates[0]
        assert grounded_question(key, request.probe_text, request.confirmed_answers[-1:]) == request.probe_text


@pytest.mark.parametrize("correction", [
    "更正一下，查询耗时只降了两成。",
    "查询耗时实际降低了20%。",
    "刚才的三成是口误，实际只有两成。",
    "我收回“查询耗时降了三成”这句话。",
    "我刚才说错了，更正为 20％。",
    "我刚才说错了，是两成。",
    "其实只降了两成。",
    "查询耗时降了三成，说错了，实际只降了两成。",
    "并没有降低查询耗时。",
])
def test_only_the_revised_metric_is_removed(correction):
    answers = (_FIRST, correction)
    assert grounded_question("probe.intern.evidence", _RATE, answers) == "请提供依据。"
    assert grounded_question("probe.intern.criteria", _BATCH, answers) == _BATCH
    assert contradicts_revision(answers, _RATE)
    assert not contradicts_revision(answers, _BATCH)


@pytest.mark.parametrize("answer", [
    "同事说，查询耗时下降了三成。", "我转述一下：查询耗时降了三成。", "你刚才说查询耗时降低了30%。",
    "我希望查询耗时降低30%。", "查询耗时下降了三成吗？", "如果查询耗时降了三成就好了。",
    "查询耗时降了三成半。", "查询耗时降低了30个百分点。",
])
def test_other_people_hypotheses_and_different_rates_are_not_confirmations(answer):
    assert grounded_question("probe.intern.evidence", _RATE, (answer,)) == "请提供依据。"


@pytest.mark.parametrize("revision", [
    "查询耗时下降三成只是目标。", "查询耗时下降30%是同事说的，我没确认。", "查询耗时降低了30%，我说错了。",
])
def test_later_clarification_displaces_old_attribution(revision):
    assert grounded_question("probe.intern.evidence", _RATE, (_FIRST, revision)) == "请提供依据。"


def test_narrow_prompt_cannot_restore_an_out_of_window_metric(contracts, monkeypatch):
    request = _journey(contracts, "i01", _FIRST, "我做了测试。", "我可以展示记录。", "只负责测试。")[-1]
    assert request.probe_text.startswith("你说查询耗时降了三成，")
    _, context = _sent(monkeypatch, request, window=1)
    assert context["confirmedAnswers"] == ["只负责测试。"]
    assert "三成" not in str(context)


@pytest.mark.parametrize("reply", [
    "你刚才提到优化了跑批效率，依据是什么？", "跑批效率确实提升了。",
    "既然查询耗时降了三成，能给我看日志吗？", "你说查询耗时降低了30%。",
])
def test_contradicting_a_denial_is_rejected(reply):
    assert contradicts_revision((_FIRST, _CORRECT, "以更正的为准。"), reply)


@pytest.mark.parametrize("reply", [
    "你撤回了“查询耗时降了三成”的说法。", "你没有优化跑批效率，具体做了什么？",
    "你刚才说查询耗时降了三成，后来更正为两成。", "查询耗时降低了30%吗？",
    "你之前说查询耗时降了三成，现在还这么认为吗？",
    "如果跑批效率提升了，怎样验证？", "同事说查询耗时降了三成，你怎么看？",
    "你优化了查询逻辑。", "查询耗时实际下降两成。",
])
def test_reference_or_verification_is_allowed(reply):
    assert not contradicts_revision((_FIRST, _CORRECT), reply)


def test_withdrawal_and_disclaiming_ownership_have_different_meanings():
    assert contradicts_revision((_FIRST, "我撤回刚才的说法。"), _RATE)
    assert not contradicts_revision((_FIRST, "跑批效率不是我优化的。"), "团队提高了跑批效率。")


def test_latest_confirmation_can_restore_a_fact_and_cutting_the_window_only_removes_it():
    key = "probe.intern.evidence"
    answers = (_FIRST, _CORRECT, "复测后确认查询耗时下降了 30％。", "我有记录。")
    assert not contradicts_revision(answers, _RATE)
    assert grounded_question(key, _RATE, answers) == _RATE
    clipped = grounded_question(key, _RATE, answers[-1:])
    assert clipped == "请提供依据。"
    assert grounded_question(key, clipped, answers) == clipped


@pytest.mark.parametrize(("key", "text", "first", "second"), [
    ("probe.intern.adjust", "既然刚才说到口径调整过，影响多大？", "统计口径调整过。", "口径没有调整。"),
    ("probe.proj.followup", "刚才那几个英文缩写业务同学还是有点晕，再讲一次？", "用了 API 和 SQL。", "没有使用 SQL。"),
])
def test_other_attributions_also_respect_revisions(key, text, first, second):
    assert grounded_question(key, text, (first,)) == text
    neutral = grounded_question(key, text, (first, second))
    assert neutral != text and grounded_question(key, neutral, (first,)) == neutral
