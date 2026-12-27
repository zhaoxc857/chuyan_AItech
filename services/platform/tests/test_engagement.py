"""普通练习的回应与评分边界。"""
from pathlib import Path

import pytest

from career_sim.content.pack import load_pack
from test_demo_judge import _review

FIVE = ("我现在不想安排", "这你不生气？", "？", "?", "？？？")


@pytest.fixture(scope="module")
def c02():
    return load_pack(Path(__file__).resolve().parents[3] / "content/c02/release.c02.json")


def test_c02_persistent_avoidance_scores_the_behavior_not_missing_skills(c02):
    items, score = _review(c02, *FIVE, segmented=True)
    perspective = next(c for c in items if c.code == "D5.1")
    assert perspective.level == 1
    assert [span.utterance_id for span in perspective.evidence] == ["answer-01", "answer-02", "answer-05"]
    assert [span.quote for span in perspective.evidence] == ["我现在不想安排", "这你不生气？", "？"]
    assert next(d.score for d in score.dimensions if d.code == "D5") == 0
    assert score.overall_score is None
    assert all(c.level is None for c in items if c.code != "D5.1")


def test_speaking_firmly_and_personal_attacks_are_distinct(c02):
    from career_sim.domain.engagement import assess_dialogue

    boundary = "我没法承诺月底交付，因为排期已满。我可以先整理可选方案。"
    signals = assess_dialogue((boundary, "滚开！", "你有病吧？", boundary))
    assert [signal.kind for signal in signals] == ["boundary", "hostility", "hostility", "repair"]
    assert [signal.tension for signal in signals] == [0, 2, 3, 1]
    assert assess_dialogue(("客户说“滚开”，我先听他说完。",))[0].kind == "neutral"
    scored, _ = _review(c02, "滚开！", segmented=True)
    assert next(item.level for item in scored if item.code == "D5.1") == 1


def test_signal_escalates_and_repairs_without_carrying_between_sessions():
    from career_sim.domain.engagement import assess_dialogue

    events = assess_dialogue(FIVE + ("抱歉，我刚才说得太直接。我先确认给谁看，再给您一份清单。",))
    assert [s.kind for s in events] == ["dismissal", "deflection", "punctuation", "punctuation", "punctuation", "repair"]
    assert [s.streak for s in events] == [1, 2, 3, 4, 5, 0]
    assert 0 < events[0].tension < events[1].tension <= events[2].tension == 3
    assert events[-1].tension < events[-2].tension
    assert assess_dialogue(("？",))[0].tension == 1
    assert not assess_dialogue(())


@pytest.mark.parametrize("line", [
    "行。", "周五。", "谁看？", "？您能再解释一下吗？", "我不同意。", "您生气了吗？",
    "您是担心来不及吗？", "我不想安排加班，因为工时已满。我可以明早交。",
    "我现在不想安排，先确认范围再定。", "我不是不想安排。", "他说“我现在不想安排”。",
    "如果对方说随便你，我会问清具体要求。", "您别生气，我先核对权限。", "好，我来。", "",
])
def test_short_answers_boundaries_and_quotes_are_not_hostile(line):
    from career_sim.domain.engagement import assess_dialogue

    event, = assess_dialogue((line,))
    assert event.streak == event.tension == 0
    assert event.kind in ("neutral", "constructive")


@pytest.mark.parametrize(("line", "kind"), [
    ("您着急我理解，我今天先把口径表发给您。", "constructive"),
    ("我理解您担心错过汇报，我会先核对数据。", "constructive"),
    ("算了，你自己搞定吧！", "dismissal"), ("关我什么事？", "dismissal"),
    ("不想干。", "dismissal"), ("这是你们自己的事", "dismissal"),
    ("这你都不生气啊？", "deflection"), ("？ ？", "punctuation"), ("……", "punctuation"),
])
def test_events_use_whole_reply(line, kind):
    from career_sim.domain.engagement import assess_dialogue

    assert assess_dialogue((line,))[0].kind == kind


def test_punctuation_requires_repetition_to_affect_rubric_and_later_repair_counts(c02):
    for lines, expected in [(("？",), None), (("？", "？"), 1), (("这你不生气？",), None),
                            (("关我什么事？",), 1), (("谁看？", "周五。"), None)]:
        items, _ = _review(c02, *lines, segmented=True)
        assert next(c.level for c in items if c.code == "D5.1") == expected
    repaired, _ = _review(c02, *FIVE, "我理解您担心下个月汇报来不及，我先确认看板使用者。", segmented=True)
    item = next(c for c in repaired if c.code == "D5.1")
    assert item.level and item.level >= 3
    assert all(span.utterance_id == "answer-06" for span in item.evidence)
    legacy, _ = _review(c02, *FIVE, model="mock-judge-demo-v6", segmented=True)
    assert next(c.level for c in legacy if c.code == "D5.1") is None
