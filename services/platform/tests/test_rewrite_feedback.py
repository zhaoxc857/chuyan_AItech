"""新稿单项反馈。仅在内存里传送合成的模型回复。"""

from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace

import pytest

from career_sim.errors import ApiError
from career_sim.providers.base import ConfirmedAnswer
from career_sim.providers.openai_compatible import OpenAIJudgeProvider
from career_sim.usecases.release_content import build_judge_request
from career_sim.usecases.rewrite import feedback

QUESTION = "我明天要验收，谁能确认范围？"
TEXT = "我会核对清单。电话回复范围。"
FINDING = "说明了由自己核对清单，对方知道找谁确认。"
ACTION = "在核对清单后补上回复范围的时间。"


def review(monkeypatch, pack, *, code="D6.2", observed=True, finding=FINDING, action=ACTION,
           quote="我会核对清单", second_quote=None, first_sentence="我会核对清单。", rewrite=True):
    answer = ConfirmedAnswer(
        "rewrite-01" if rewrite else "answer-01", 3, first_sentence + "电话回复范围。",
        (("s1", first_sentence), ("s2", "电话回复范围。")), question=QUESTION,
    )
    req = build_judge_request(
        pack, snapshot_id="snapshot", request_key="request", answers=[answer],
        judge_config={"provider": "openai-compatible", "modelId": "offline-test"},
    )
    req = replace(
        req, scenario_stable_key="rewrite" if rewrite else "c01", scenario_goal="", scenario_title="",
        public_constraints=(), issued_criteria=(code,), rubric={code: req.rubric[code]},
    )
    judge = OpenAIJudgeProvider(base_url="https://example.invalid", api_key="offline", model_id="offline-test")
    calls = []

    def complete(payload, timeout_ms):
        calls.append(json.loads(payload)["messages"])
        evidence = [{"utteranceId": answer.utterance_id, "segmentId": "s1", "quote": quote}]
        if second_quote is not None:
            evidence.append({"utteranceId": answer.utterance_id, "segmentId": "s2", "quote": second_quote})
        item = {
            "code": code, "status": "observed", "level": 3,
            "evidence": evidence,
            "finding": finding, "action": action, "example": "不展示的示例",
        } if observed else {
            "code": code, "status": "not_observed", "notObservedReason": "no_valid_evidence",
            "note": "未核验的外部解释", "action": "未核验的外部建议",
        }
        return json.dumps({"criteria": [item]}), 1, 1, 1

    monkeypatch.setattr(judge, "_complete", complete)
    result = feedback(req, judge.review(req))
    assert len(calls) == 1
    return result, calls[0]


def test_review_has_listener_and_edit_instructions_only_for_rewrite(monkeypatch, pack):
    result, messages = review(monkeypatch, pack)
    _, ordinary = review(monkeypatch, pack, rewrite=False)
    guidance = messages[0]["content"]
    assert "本轮提问" in guidance and "对方" in guidance and "一处" in guidance
    assert "原稿" in guidance and "进步" in guidance and "原稿" not in ordinary[0]["content"]
    assert "人名" in guidance and "将来" in guidance and "已完成" in guidance
    assert TEXT not in guidance and QUESTION not in guidance
    payload = json.loads(messages[1]["content"])
    assert set(payload) == set(json.loads(ordinary[1]["content"]))
    assert payload["issuedCriteria"] == list(payload["rubric"]) == ["D6.2"]
    assert payload["confirmedAnswers"][0]["question"] == QUESTION
    assert result == {
        "criterionCode": "D6.2", "provider": "openai-compatible", "modelId": "offline-test",
        "status": "observed", "quote": "我会核对清单", "finding": FINDING, "action": ACTION,
    }


@pytest.mark.parametrize("sentence,quote", [
    ("我不承诺交付清单。", "交付清单"),
    ("如果已经完成核对，我们再决定。", "已经完成核对"),
])
def test_review_supplies_full_scope_and_warns_against_misleading_excerpts(monkeypatch, pack, sentence, quote):
    _, messages = review(monkeypatch, pack, first_sentence=sentence, quote=quote)
    guidance = messages[0]["content"]
    assert "否定、条件、时态" in guidance and "设想" in guidance and "承诺" in guidance
    payload = json.loads(messages[1]["content"])
    assert payload["confirmedAnswers"][0]["segments"][0]["text"] == sentence


def test_multiple_verified_quotes_cannot_be_reduced_to_the_first_one(monkeypatch, pack):
    result, _ = review(monkeypatch, pack, second_quote="电话回复范围", finding="对方知道会收到电话。")
    assert result["status"] == "not_observed" and "quote" not in result
    assert "多段" in result["finding"] and "电话" not in result["finding"]
    assert "本地" in result["action"] and ACTION not in result["action"]


def test_multiple_quotes_still_require_verification_of_every_quote(monkeypatch, pack):
    with pytest.raises(ApiError) as error:
        review(monkeypatch, pack, second_quote="原话中没有这一句")
    assert error.value.retryable is False


@pytest.mark.parametrize("code,terms", [
    ("D1.1", ("开头", "结论")), ("D1.2", ("原因", "结果")), ("D1.3", ("查证", "事实")),
    ("D2.1", ("目标", "确认")), ("D2.2", ("问", "期限")), ("D2.3", ("验收", "问")),
    ("D3.1", ("事实", "推测")), ("D3.2", ("记录", "核对")), ("D3.3", ("确认", "核实")),
    ("D4.1", ("卡住", "解决")), ("D4.2", ("方案", "比较")), ("D4.3", ("下一步", "完成标志")),
    ("D5.1", ("担心", "调整")), ("D5.2", ("追问", "调整")), ("D5.3", ("已同意", "仍需确认")),
    ("D6.1", ("风险", "触发条件")), ("D6.2", ("谁", "时间")), ("D6.3", ("下次", "核对")),
])
def test_missing_evidence_gives_one_local_edit_for_the_selected_behavior(monkeypatch, pack, code, terms):
    # 单题只绑定部分指标。仅在内存副本中把本用例的指标设为唯一目标。
    pack = deepcopy(pack)
    for dimension in pack.dimensions:
        for behavior in dimension["behaviors"]:
            behavior["bound"] = behavior["code"] == code
    result, _ = review(monkeypatch, pack, code=code, observed=False)
    assert result["status"] == "not_observed" and "quote" not in result
    assert "未核验" not in str(result)
    assert all(term in result["action"] for term in terms)
    assert "本地" in result["action"]


@pytest.mark.parametrize("finding,action", [
    ("比原稿进步明显，责任人更清楚了。", ACTION),
    ("你比上次表达更具体了。", ACTION),
    ("你已达到第4级。", ACTION),
    ("本次评分为4分，表现良好。", ACTION),
    ("你已从三级提升到四级。", ACTION),
    ("你这一次明显比上一次说得更具体。", ACTION),
    ("比上一版更清楚了。", ACTION),
    ("这次进步很明显。", ACTION),
    ("你这次得了四分。", ACTION),
    ("你在「电话回复」里提到了沟通方式。", ACTION),
    ("做得很好。", ACTION),
    (FINDING, "相比上次有明显提升，继续保持。"),
    (FINDING, "再具体一点。"),
    (FINDING, "把“已交付”放在开头。"),
    (FINDING, "你写道“确定交付”，这句话要调整。"),
])
def test_unsupported_comparison_or_ungrounded_edit_keeps_the_verified_part(monkeypatch, pack, finding, action):
    result, _ = review(monkeypatch, pack, finding=finding, action=action)
    assert result["quote"] == "我会核对清单"
    if finding != FINDING:
        assert "无法" in result["finding"] and result["action"] == ACTION
    else:
        assert action not in result["action"] and result["finding"] == FINDING
        assert "谁" in result["action"] and "时间" in result["action"]


def test_question_still_cannot_supply_a_quote_or_trigger_another_review(monkeypatch, pack):
    with pytest.raises(ApiError) as error:
        review(monkeypatch, pack, quote="谁能确认范围")
    assert error.value.retryable is False


@pytest.mark.parametrize("action", [
    "在核对清单后说明要比较上次和本次的验收范围。",
    "对照上一版验收清单，说明新增了哪些项目。",
    "补上响应时间比上次更短的核验依据。",
    "说明故障从三级提升到四级的依据。",
])
def test_edit_may_reference_verified_words_and_a_business_comparison(monkeypatch, pack, action):
    finding = "“我会核对清单”明确了负责人，对方知道可以找谁。"
    result, _ = review(monkeypatch, pack, finding=finding, action=action)
    assert result["finding"] == finding and result["action"] == action
