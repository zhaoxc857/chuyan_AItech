"""Isolated metadata tests. No database, network or model calls."""
import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from career_sim.content.pack import load_pack
from career_sim.domain.models import Turn
from career_sim.providers.base import ConfirmedAnswer
from career_sim.providers.openai_compatible import OpenAIJudgeProvider
from career_sim.usecases.release_content import build_judge_request, confirmed_answers

CONTENT = Path(__file__).resolve().parents[3] / "content"


def pack_for(key):
    return load_pack(str(CONTENT / key / f"release.{key}.json"), from_path=True)


def review_input(pack, answers):
    return build_judge_request(pack, snapshot_id="frozen", answers=answers, request_key="trial")


def answered(n, key):
    return ConfirmedAnswer(f"a{n}", n, "任意作答。", (("s1", "任意作答。"),), "请作答。", probe_key=key)


def test_missing_tags_are_unknown_and_old_calls_remain_usable():
    pack = pack_for("c01")
    plain = ConfirmedAnswer("old", 1, "旧答复。")
    req = review_input(pack, [plain])
    assert getattr(req, "opportunity_turns", None) == {}
    assert req.confirmed_answers == (plain,) and plain.probe_key is None
    assert review_input(pack, []).opportunity_turns == {}


def test_confirmed_turn_column_supplies_probe_key_without_exposing_it_to_provider():
    # Use the real SQL expression. Stub only the result rows, without creating an engine.
    row = SimpleNamespace(utterance_key="u", ordinal=3, text="核对记录。", segments=[])

    def execute(stmt):
        assert stmt.selected_columns.contains_column(Turn.__table__.c.probe_key)
        assert stmt.selected_columns.contains_column(Turn.__table__.c.question_text)
        return SimpleNamespace(all=lambda: [(row, "哪些记录？", "probe.options.evidence")])

    answers = confirmed_answers(SimpleNamespace(execute=execute), UUID(int=1))
    assert answers[0].probe_key == "probe.options.evidence"
    assert answers[0].question == "哪些记录？"
    request = review_input(pack_for("c01"), answers)
    assert request.opportunity_turns["D3.2"] == (3,)
    assert request.confirmed_answers[0].probe_key is None
    assert "probe.options.evidence" not in repr(request)
    assert "probe.options.evidence" not in repr(answers)
    assert answers[0].probe_key == "probe.options.evidence"


@pytest.mark.parametrize(("key", "kind", "expected"), [
    ("c01", "unobserved", {"D1.1": (1,), "D5.1": (1,), "D2.2": (2,)}),
    ("i02", "empty", {"D1.2": (1,), "D1.3": (2,), "D2.1": (1,), "D2.3": (2,)}),
])
def test_task_tags_only_indicate_matched_questions_not_answer_quality(key, kind, expected):
    turns = json.loads((CONTENT / key / "samples" / f"{key}-{kind}.json").read_text("utf8"))["snapshot"]["turns"]
    pack = pack_for(key)
    answers = [answered(n, t["question"]["probeKey"]) for n, t in enumerate(turns, 1)]
    req = review_input(pack, answers)
    assert req.opportunity_turns == {code: expected.get(code, ()) for code in pack.bound_criteria}
    assert req.issued_criteria == pack.bound_criteria
    assert set(req.rubric) == set(pack.bound_criteria)
    if key == "c01":
        assert req.opportunity_turns["D3.1"] == () and "D3.1" in req.issued_criteria


@pytest.mark.parametrize("missing", [None, "", "fallback.impact.scope", "probe.delay.steps"])
def test_unknown_opening_unknown_fallback_and_unrelated_tag_cannot_imply_absence(missing):
    pack = pack_for("c01")
    opening = replace(answered(1, missing), question=pack.opening["roleText"])
    request = review_input(pack, [opening, answered(4, "probe.options.compare")])
    assert request.opportunity_turns == {"D1.2": (4,), "D4.2": (4,)}


def test_repeated_probes_use_actual_ordinals_and_only_explicit_rubric_bindings():
    pack = pack_for("c01")
    answers = [answered(6, "probe.deadline.hard"), answered(4, "probe.impact.constraint"),
               answered(2, "probe.deadline.hard")]
    hints = review_input(pack, answers).opportunity_turns
    assert hints["D2.2"] == (2, 4, 6)
    assert hints["D3.1"] == (2, 6)
    assert hints["D4.2"] == ()
    assert review_input(pack, [answers[0], answered(6, "probe.options.compare")]).opportunity_turns == {}


def test_all_published_bindings_match_scenario_expectations_independently():
    catalog = json.loads((CONTENT / "catalog.json").read_text("utf8"))
    releases = [item for item in catalog["packs"] if item["status"] == "published"]
    probes = bindings = 0
    for item in releases:
        pack = load_pack(str(CONTENT / item["path"]), from_path=True)
        questions = [q for phase in pack.scenario["phases"] for q in phase["probes"]]
        request = review_input(pack, [answered(i, q["probeKey"]) for i, q in enumerate(questions, 1)])
        assert request.opportunity_turns == {
            code: tuple(i for i, q in enumerate(questions, 1) if code in q["expects"])
            for code in pack.bound_criteria
        }, item["stableKey"]
        assert all(answer.probe_key is None for answer in request.confirmed_answers)
        probes += len(questions)
        bindings += len(request.opportunity_turns)
    assert (len(releases), probes, bindings) == (18, 126, 204)


@pytest.mark.parametrize("local", [False, True])
def test_hint_does_not_change_request_bytes(monkeypatch, local):
    class StopBeforeTransport(Exception):
        pass

    payloads = []

    def capture(self, payload, timeout_ms):
        payloads.append(payload)
        raise StopBeforeTransport

    monkeypatch.setattr(OpenAIJudgeProvider, "_complete", capture)
    model = "qwen3.5:4b" if local else "judge-test"
    provider = OpenAIJudgeProvider(model_id=model, api_key="test-only", allow_local=local, local_review_format="ref-v3",
                                  base_url="http://127.0.0.1:11434/v1" if local else "https://example.com/v1")
    pack = pack_for("c01")
    a = answered(1, "probe.impact.scope")
    for answer in [a, replace(a, probe_key=None)]:
        req = review_input(pack, [answer])
        req = replace(req, judge=replace(req.judge, provider="openai-compatible", model_id=model))
        with pytest.raises(StopBeforeTransport):
            provider.review(req)
    assert payloads[0] == payloads[1]
    for word in (b"probe.impact.scope", b"probeKey", b"probe_key", b"opportunity", b"hiddenReferences"):
        assert word not in payloads[0]
