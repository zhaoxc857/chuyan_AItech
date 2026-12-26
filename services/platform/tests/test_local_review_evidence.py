"""Local Qwen evidence admissibility, independent of the grade assigned by the model."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from career_sim.content.pack import load_pack
from career_sim.providers.base import ConfirmedAnswer
from career_sim.providers.openai_compatible import OpenAIJudgeProvider
from career_sim.textutil import segment_text
from career_sim.usecases.release_content import build_judge_request

CONTENT = Path(__file__).resolve().parents[3] / "content"
MODEL = "qwen3.5:4b"


def review(monkeypatch, turns, *, task="c01", version="ref-v4", force=None, only=None):
    pack = load_pack(str(CONTENT / task / f"release.{task}.json"), from_path=True)
    answers = []
    for n, (probe, text) in enumerate(turns, 1):
        spans = tuple((s.segment_id, s.text) for s in segment_text(text))
        answers.append(ConfirmedAnswer(f"a{n}", n, text, spans, question="请说明何时交付、选项、风险和验证。", probe_key=probe))
    req = build_judge_request(pack, snapshot_id="test", request_key="qa", answers=answers,
                              judge_config={**pack.judge_config, "provider": "openai-compatible", "modelId": MODEL})
    if only:
        req = replace(req, issued_criteria=(only,), rubric={only: req.rubric[only]})
    judge = OpenAIJudgeProvider(model_id=MODEL, api_key="placeholder", allow_local=True,
                                base_url="http://127.0.0.1:11434/v1", local_review_format=version)
    offered = {}

    def complete(payload, _timeout):
        assert b'"probeKey"' not in payload and b'probe.' not in payload
        body = json.loads(payload)
        data = json.loads(body["messages"][1]["content"])
        filtered = version in {"ref-v4", "ref-v5"}
        assert ("candidateRefs" in data) == filtered
        if filtered:
            assert set(data["candidateRefs"]) == set(req.issued_criteria)
        schema = body["response_format"]["json_schema"]["schema"]
        assert set(schema["properties"]) == set(req.issued_criteria)
        rows = {}
        for code, item in schema["properties"].items():
            branches = item.get("anyOf", [item])
            props = [b["properties"] for b in branches]
            assert any(p["ref"]["enum"] == ["none"] for p in props)
            refs = [ref for p in props if "level" in p for ref in p["ref"]["enum"]]
            if filtered:
                assert refs == data["candidateRefs"][code]
            if refs:
                offered[code] = refs
            ref = (force or {}).get(code) or next(iter(refs), None)
            rows[code] = {"ref": ref, "level": 2, "whyThisLevel": "解释不够清楚。",
                          "nextAction": "核对说法。", "example": "我先核对。"} if ref else {"ref": "none"}
        return json.dumps(rows), 1, 1, 1

    monkeypatch.setattr(judge, "_complete", complete)
    return {c.code: c for c in judge.review(req).criteria}, offered


@pytest.mark.parametrize("with_tags", [True, False])
def test_early_submission_cannot_award_every_dimension(monkeypatch, with_tags):
    sample = json.loads((CONTENT / "c01/samples/c01-unobserved.json").read_text("utf8"))
    turns = [(t["question"]["probeKey"] if with_tags else None, t["studentAnswer"]["text"])
             for t in sample["snapshot"]["turns"]]
    rows, offers = review(monkeypatch, turns)
    expected = {c["code"] for c in sample["expected"]["criteria"] if c.get("level")}
    assert set(offers) == expected
    assert rows["D3.1"].evidence[0].utterance_id == "a1"
    assert all(c.level is None and not c.evidence for code, c in rows.items() if code not in expected)
    _, previous = review(monkeypatch, turns, version="ref-v3")
    assert set(previous) == set(rows)


@pytest.mark.parametrize(("task", "words"), [
    ("i02", ["忘了，好像晚过一次。", "不太清楚。"]),
    ("i05", ["随便问问都行。", "听运营的吧。"]),
    ("p03", ["好吧，我试试。", "不知道怎么算好。"]),
    ("c01", ["我记不太清楚了。", "听您的。"]),
    ("i03", ["只是做了个小东西。", "我记不清具体的指标了。"]),
    ("c01", ["我不知道。", "先看看吧。"]),
])
def test_vague_answer_does_not_prove_a_mistake(monkeypatch, task, words):
    pack = load_pack(str(CONTENT / task / f"release.{task}.json"), from_path=True)
    rows, offers = review(monkeypatch, list(zip(pack.phases[0].probe_keys, words, strict=True)), task=task)
    assert not offers and all(c.not_observed_reason == "no_valid_evidence" for c in rows.values())


@pytest.mark.parametrize(("text", "must_include"), [
    ("周五中午我把清单发给您。", {"D6.2"}),
    ("先核对日志，再复测接口，全部通过后上线。", {"D4.3"}),
    ("若明天仍未通过验收，就回退版本并上报主管。", {"D6.1", "D6.3"}),
    ("错误日志里有十二条超时记录。", {"D3.2"}),
    ("不用看日志，反正我保证今天一定按时交付。", {"D6.2"}),
    ("具体哪天忘了，但我漏做了回归测试，导致接口出错。", {"D1.2"}),
    ("要么先开放核心功能，要么全量推迟，后者少验收一次。", {"D4.2"}),
    ("我不同意，分两批比全部顺延的代价更大。", {"D4.2"}),
    ("不走审批肯定有风险，出错就切回旧版。", {"D6.1"}),
    ("本周四我负责整理问题清单，下周一由主管复查。", {"D6.2", "D6.3"}),
    ("日志暂缺，目前不能直接定因。", {"D3.2"}),
])
def test_concrete_spontaneous_and_negative_behavior_stays_eligible(monkeypatch, text, must_include):
    rows, offers = review(monkeypatch, [("probe.impact.scope", text)])
    assert must_include <= offers.keys()
    assert all(rows[code].level == 2 for code in must_include)


def test_provider_rechecks_candidate_scope_on_return_per_criterion(monkeypatch):
    turns = [(None, "今天下午我会交付故障清单。"), (None, "客户希望延后验收。")]
    rows, offers = review(monkeypatch, turns, force={"D6.2": "s2", "D4.2": "s1"})
    assert offers["D6.2"] == ["s1"] and "D4.2" not in offers
    for code in ("D6.2", "D4.2"):
        assert rows[code].status == "not_observed" and rows[code].level is None
        assert not rows[code].evidence and not rows[code].action
    assert any(c.status == "observed" for c in rows.values())


def test_single_rewrite_cannot_borrow_evidence_from_its_question(monkeypatch):
    rows, refs = review(monkeypatch, [(None, "我理解您对停机的担忧。")], only="D6.3")
    assert not refs and rows["D6.3"].level is None
    rows, refs = review(monkeypatch, [(None, "下午三点我会向您同步验收情况。")], only="D6.3")
    assert rows["D6.3"].level == 2


def test_direct_probe_does_not_replace_answer_evidence(monkeypatch):
    rows, refs = review(monkeypatch, [("probe.options.owner", "我是来找人的。")])
    assert not refs and not any(row.evidence for row in rows.values())


def test_unverified_boundary_and_explicitly_rejecting_feedback(monkeypatch):
    turns = [(None, "我当初低估了对账难度，没有考虑历史数据缺口。"),
             (None, "尽管新增了限制，我依然拒绝调整原先的计划。")]
    _, refs = review(monkeypatch, turns, task="i02")
    assert "s1" in refs.get("D3.3", [])
    assert "s2" in refs.get("D5.2", [])


@pytest.mark.parametrize("answer", [
    "考虑到周五试用需求，我建议先交付核心流程，其他部分下周验收。",
    "考虑到贵司需要在周五先试用核心流程，我把核心联调提前到周三，并请您周四分批验收。",
    "为赶上您下周一的演示，我把讲稿改到周五交。",
    "您周四要验收，我们先开放重要模块。",
    "客户周五要试用，我们先把登录模块交给他们。",
    "您这周必须试用，我把联调提前到周三。",
    "为方便您周五测试，我们先交稳定版本。",
    "即使客户下月无法验收，我也不会改期。",
    "因为客户下个月需要报账，我会先给他们开具证明。",
    "这会影响您周四的验收。",
    "我理解您对停机的担忧。",
    "我理解了您对排期的诉求。",
    "理解一线客服系统出错耽误了接单，能否发一下当时的截图？",
    "运维担心新增组件影响上线，我把这部分延到下个版本。",
    "体谅新同事刚来不敢问，我们每天留出半小时一起看问题。",
    "同事想保上线安全，不愿加新组件。",
    "业务追求速度、运维更看重稳定，双方的目标都合理。",
    "您不用担心，反正一切都会搞定。",
    "别的客户都用得好好的，肯定是你们自己不会操作。",
    "我不管你们的安排，按我原定的计划来。",
    "直接忽略客户的需求，延期不用通知任何人。",
    "我明白了，但我不会考虑您的上线计划。",
])
def test_concrete_perspective_or_dismissal_is_reviewable(monkeypatch, answer):
    rows, refs = review(monkeypatch, [(None, answer)], version="ref-v5", only="D5.1")
    assert refs.get("D5.1") and rows["D5.1"].evidence[0].quote == answer


@pytest.mark.parametrize("answer", [
    "我明白了。",
    "我已经理解了，谢谢您。",
    "您说的我完全明白。",
    "我不是不重视您的顾虑。",
    "我并没有忽视您的压力。",
    "我知道您说的意思了。",
    "我不会不管客户的。",
    "我不是不关心您。",
    "我不应该忽视客户的需求。",
    "你们自己安排时间就好。",
    "不管我多忙，我会帮助客户。",
    "我怕担责所以不想答复。",
    "没有忽视您的诉求。",
    "考虑到我们的排期需求，我们优先做内部演示。",
    "我担心自己的工作没做完，最近压力很大。",
    "我们需要先做压力测试，再决定是否交付。",
    "我们研发团队需要培训，今天先听课。",
    "考虑到内部研发需要，我优先排测试。",
    "我们内部测试要保质量。",
    "您提供的压力测试结果已经收到。",
    "我替您调整了测试环境，今天抓紧验证。",
    "考虑到昨天测试失败，我想先核实数据。",
    "我明白了，我们今天先写接口。",
    "王经理，耽误您几分钟。",
    "请您确认周五需要上线哪些模块？",
    "关于具体限制，请您协助确认周五前必须试用的核心流程清单，以及可容忍顺延至下周二的边缘模块范围。",
    "向客户核实周五需要哪些模块，稍后再确定时间。",
    "您需要我做什么呢",
])
def test_acknowledgement_or_own_plan_is_not_perspective(monkeypatch, answer):
    rows, refs = review(monkeypatch, [("probe.impact.scope", answer)], version="ref-v5", only="D5.1")
    assert not refs and rows["D5.1"].status == "not_observed"


def test_new_perspective_filter_does_not_reinterpret_existing_reviews(monkeypatch):
    turns = [
        ("probe.impact.scope", "我明白了。"),
        (None, "考虑到周五试用需求，我建议方案A优先交付核心流程、方案B全量顺延两天。"),
    ]
    previous, old = review(monkeypatch, turns, version="ref-v4")
    latest, new = review(monkeypatch, turns, version="ref-v5")
    assert old.pop("D5.1") == ["s1"] and new.pop("D5.1") == ["s2"]
    assert new == old
    assert previous["D5.1"].evidence[0].utterance_id == "a1"
    assert latest["D5.1"].evidence[0].utterance_id == "a2"
    invalid, _ = review(monkeypatch, turns, version="ref-v5", force={"D5.1": "s1"})
    assert invalid["D5.1"].status == "not_observed"
    assert not invalid["D5.1"].evidence
