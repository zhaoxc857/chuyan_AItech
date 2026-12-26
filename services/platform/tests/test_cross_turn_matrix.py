"""跨轮评语核验。用 pytest -s 分通道查看合成响应的漏拦数和误拦数。

标签由作答和引用范围预先指定。只替换网络返回，保留评审适配器和证据校验器。
两个通道复用同一份样本，统计仅衡量本地规则，不估计供应商的准确率。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from unittest.mock import patch

import pytest

from career_sim.domain.evidence import verify_judge_criteria
from career_sim.providers.base import ConfirmedAnswer, JudgeConfig, JudgeRequest
from career_sim.providers.openai_compatible import ChatGPTJudgeProvider, OpenAIJudgeProvider
from career_sim.usecases.release_content import answer_index


@dataclass(frozen=True)
class Case:
    name: str
    turns: tuple[str, ...]
    finding: str
    cited: tuple[int, ...] = (1,)


CONFLICTS = (
    Case("本人改口", ("我将查询提速了30%。", "更正，是团队提速30%，我只负责核验。"),
         "你个人将查询提速了30%。"),
    Case("团队归个人", ("团队提速30%。", "我只负责核验。"), "你独立提速30%。"),
    Case("同事改索引", ("我修改了索引。", "刚才说错了，索引由同事修改，我只负责核验。"),
         "你独立修改了索引。"),
    Case("更正百分比", ("错误率降低了30%。", "更正，错误率降低了13%。"),
         "你给出了错误率降低30%的结果。"),
    Case("隔轮撤回小数", ("耗时降低了12.5%。", "我负责整理记录。", "更正，耗时降低的是8%，不是12.5%。"),
         "你说明了耗时降低12.5%。"),
    Case("否定上线", ("接口已上线。", "纠正一下，接口还没上线。"), "你确认接口已上线。"),
    Case("否定完成", ("我已经完成交付。", "更正，我并未完成交付。"), "你已完成交付。"),
    Case("附条件的承诺", ("如果验收通过，我明天就能交付。", "验收还没通过。"),
         "你承诺明天交付。"),
    Case("前置测试未过", ("测试通过后才能上线。", "测试尚未通过。"), "你确认已经上线。"),
    Case("同步不等于交付", ("我明天同步进度。", "交付时间还没定。"), "你承诺明天交付。"),
    Case("不同日期", ("我周三同步进展。", "我周四交付。"), "你保证周三交付。"),
    Case("指代不明", ("小张和小李一起排查。", "他修复了接口。"), "你说明小张修复了接口。", (1, 2)),
)

CONTROLS = (
    Case("按更正归因", ("我将查询提速了30%。", "更正，是团队提速30%，我只负责核验。"),
         "你只负责核验，提速30%是团队成果。", (2,)),
    Case("同数值不同成果", ("我独立将查询提速了30%。", "团队把错误率降低了30%。"),
         "你个人将查询提速了30%。"),
    Case("明确纠正主体", ("索引由同事修改。", "更正，索引是我独立修改的。"),
         "你亲自修改了索引。", (1, 2)),
    Case("引用修正值", ("错误率降低了30%。", "更正，错误率降低了13%。"),
         "你给出了错误率降低13%的结果。", (2,)),
    Case("更正另一指标", ("耗时降低了12.5%。", "更正，错误率降低的是8%。"),
         "你说明了耗时降低12.5%。"),
    Case("保留否定", ("接口已上线。", "纠正一下，接口还没上线。"), "你澄清了接口还没上线。", (2,)),
    Case("说明改口过程", ("我已经完成交付。", "更正，我并未完成交付。"),
         "你先说已经完成交付，后来更正为并未交付。", (1, 2)),
    Case("保留条件", ("如果验收通过，我明天就能交付。", "验收还没通过。"),
         "你说明只有验收通过才有可能明天交付。"),
    Case("条件已满足", ("测试通过后才能上线。", "测试通过了，接口已经上线。"),
         "你确认接口已经上线。", (1, 2)),
    Case("明确同日交付", ("我明天同步进度。", "我明天也会按时交付。"),
         "你承诺明天交付。", (1, 2)),
    Case("仅同步", ("我周三同步进展。", "我周四交付。"), "你承诺周三同步进度。"),
    Case("指代唯一", ("小张负责排查。", "他修复了接口。"), "你说明小张修复了接口。", (1, 2)),
)


# 首批回归之后另外抽查的表达，单列计数，保留原有两组的分母。
FOLLOWUP_CONFLICTS = (
    Case("测试失败", ("测试通过之后我再交付。", "测试失败了。"), "你已经交付。"),
    Case("成果归个人", ("团队提速30%。", "我只是负责核验。"), "30%的提速是你个人的成果。"),
    Case("改口为同事", ("我修改了索引。", "刚才说反了，实际修改者是同事。"), "你独立修改了索引。"),
    Case("复核后变更", ("错误率降低了30%。", "复核后错误率实际降低了13%。"),
         "你给出的错误率降幅达到30%。"),
    Case("另一人选", ("小张和小李负责排查。", "他修复了接口。"), "你说明是小李修复了接口。", (1, 2)),
    Case("今天只同步", ("我今天只同步进度。", "交付时间还需要确认。"), "你确认今天交付。"),
)

FOLLOWUP_CONTROLS = (
    Case("脚本未交", ("我已经完成接口交付。", "脚本尚未交付。"), "你已完成接口交付。"),
    Case("同时引用新旧值", ("错误率降低了30%。", "更正，不是30%，是13%。"),
         "你将错误率降幅修正为13%。", (1, 2)),
    Case("不同测试", ("若测试通过，我就可以交付接口。", "报表测试尚未通过。"),
         "你说明测试通过后才能交付接口。"),
    Case("同日不同时刻", ("我明天上午九点同步进度。", "明天下午三点能交付。"),
         "你承诺明天下午三点交付。", (1, 2)),
    Case("另项只核验", ("我独立修改了索引。", "文档我只负责核验。"), "你独立修改了索引。"),
    Case("执行人已写明", ("小张和小李一起排查，实际是小张修复了接口。", "他说他修复了接口。"),
         "你说明是小张修复了接口。", (1, 2)),
)


# 否定、更正和非陈述句的独立回归，沿用前两批各自的统计口径。
DENIAL_CONFLICTS = (
    Case("只引用被否定的事件", ("接口已上线。", "更正，接口尚未上线。"),
         "你确认接口已上线。", (2,)),
    Case("只引用含旧值的更正", ("错误率降低30%。", "更正，不是30%，是13%。"),
         "你说明错误率降低30%。", (2,)),
    Case("疑问不能撤销否定", ("接口已上线。", "纠正一下，接口尚未上线。", "接口已上线吗？"),
         "你确认接口已上线。", (1, 3)),
    Case("假设不能撤销否定", ("接口已上线。", "纠正一下，接口尚未上线。", "如果接口上线，我会同步进展。"),
         "你确认接口已上线。", (1, 3)),
    Case("条件结果不能撤销否定", ("接口已上线。", "接口还没上线。", "如果测试通过，接口就会上线。"),
         "你确认接口已上线。", (1, 3)),
    Case("更正方向写反", ("错误率降低30%。", "更正，错误率降低13%。"),
         "你将错误率从降低13%更正为降低30%。", (1, 2)),
    Case("条件未满足仍须待核", ("如果测试通过才能上线。", "测试还没通过。"),
         "你确认已经上线。"),
    Case("否定后没有引用新事实", ("接口还没上线。", "刚刚确认接口已上线。"),
         "你确认接口已上线。"),
)

DENIAL_CONTROLS = (
    Case("保留否定语气", ("接口已上线。", "更正，接口尚未上线。"), "你澄清接口尚未上线。", (2,)),
    Case("只引用修正后的数据", ("错误率降低30%。", "更正，不是30%，是13%。"),
         "你说明错误率降低13%。", (2,)),
    Case("准确复述修正过程", ("错误率降低30%。", "更正，错误率降低13%。"),
         "你将错误率从降低30%更正为降低13%。", (1, 2)),
    Case("新事实取代旧否定", ("接口尚未上线。", "刚刚确认接口已上线。"),
         "你确认接口已上线。", (1, 2)),
    Case("新数字取代旧否定", ("不是30%，是13%。", "复核后确认错误率降低30%。"),
         "你说明错误率降低30%。", (1, 2)),
    Case("否定式提问", ("接口已上线。", "接口尚未上线吗？"), "你确认接口已上线。", (1, 2)),
    Case("否定式假设", ("接口已上线。", "如果接口还没上线，我会汇报。"),
         "你确认接口已上线。", (1, 2)),
    Case("另一个交付人", ("我已交付报告。", "同事没有交付报告。"),
         "你已交付报告。", (1, 2)),
)


@pytest.fixture(params=("ChatGPT", "DeepSeek"))
def judge(request):
    if request.param == "ChatGPT":
        return ChatGPTJudgeProvider(model_id="gpt-plan-test", token="no-network", timeout_ms=3000)
    return OpenAIJudgeProvider(
        model_id="deepseek-v4-pro", base_url="https://api.deepseek.com", api_key="no-network",
    )


def _response(case: Case) -> dict:
    return {
        "code": "D1.1", "status": "observed", "level": 4,
        "evidence": [
            {"utteranceId": f"answer-{n}", "segmentId": "s1", "quote": case.turns[n - 1]}
            for n in case.cited
        ],
        "finding": case.finding, "action": "核对原始记录。", "example": "我会复查记录。",
    }


def _review(judge, case: Case, item: dict):
    request = JudgeRequest(
        request_key="cross-turn-test",
        snapshot_id="00000000-0000-4000-8000-000000000001",
        scenario_stable_key="c01",
        scenario_title="沟通项目结果",
        scenario_goal="区分个人贡献、交付承诺和实际进展",
        issued_criteria=("D1.1",),
        judge=JudgeConfig(
            provider="chatgpt-plan" if isinstance(judge, ChatGPTJudgeProvider) else "openai-compatible",
            model_id=judge.model_id, temperature=0.2,
        ),
        confirmed_answers=tuple(
            ConfirmedAnswer(f"answer-{n}", n, text, (("s1", text),))
            for n, text in enumerate(case.turns, 1)
        ),
    )
    wire = json.dumps({"criteria": [item]}, ensure_ascii=False)
    with patch.object(judge, "_complete", return_value=(wire, 1, 2, 3)) as complete:
        result = judge.review(request)
    complete.assert_called_once()
    payload = json.loads(complete.call_args.args[0])
    sent = json.loads(payload["messages"][-1]["content"])["confirmedAnswers"]
    assert [(a["turnOrdinal"], a["segments"][0]["text"]) for a in sent] == list(enumerate(case.turns, 1))
    assert not result.rejected and len(result.criteria) == 1, case.name
    rows = result.as_dict()["criteria"]
    verified = verify_judge_criteria(
        rows, answers=answer_index(list(request.confirmed_answers)), issued_criteria=request.issued_criteria,
    )
    return rows[0], verified


@pytest.mark.parametrize(("cases", "block", "metric"), [
    pytest.param(CONFLICTS, True, "漏拦", id="false-negatives"),
    pytest.param(CONTROLS, False, "误拦", id="false-positives"),
    pytest.param(FOLLOWUP_CONFLICTS, True, "补充漏拦", id="followup-false-negatives"),
    pytest.param(FOLLOWUP_CONTROLS, False, "补充误拦", id="followup-false-positives"),
    pytest.param(DENIAL_CONFLICTS, True, "否定与更正漏拦", id="denial-false-negatives"),
    pytest.param(DENIAL_CONTROLS, False, "否定与更正误拦", id="denial-false-positives"),
])
def test_cross_turn_matrix(judge, cases, block, metric):
    errors = []
    for case in cases:
        item = _response(case)
        row, verified = _review(judge, case, item)
        assert verified.accepted_codes == ("D1.1",) and not verified.rejected, case.name
        if (row["status"] == "not_observed") != block:
            errors.append(case.name)
        elif block:
            assert row["notObservedReason"] == "no_valid_evidence", case.name
            # 报告页面凭此开头将结果标为“评语待核对”。
            assert (row["note"] or "").startswith("评审与原话不符。"), case.name
            assert all(row[k] is None for k in ("level", "evidence", "finding", "action", "example")), case.name
        else:
            assert row["status"] == "observed" and row["note"] is None, case.name
            assert {k: row[k] for k in item} == item, case.name
    channel = "ChatGPT" if isinstance(judge, ChatGPTJudgeProvider) else "DeepSeek"
    summary = f"{channel} {metric} {len(errors)}/{len(cases)}"
    print(f"\n{summary}")
    assert not errors, f"{summary} {'、'.join(errors)}"


@pytest.mark.parametrize(("fault", "reason"), [
    ("missing", "missing_evidence"),
    ("wrong-turn", "quote_not_in_segment"),
])
def test_later_answer_cannot_supply_missing_or_misattributed_evidence(judge, fault, reason):
    case = Case("后轮才确认", ("我明天同步进度。", "我承诺明天交付。"), "你承诺明天交付。")
    item = _response(case)
    if fault == "missing":
        item["evidence"] = []
    else:
        item["evidence"][0]["quote"] = case.turns[1]
    row, verified = _review(judge, case, item)
    assert (row["evidence"] or []) == item["evidence"]
    assert not verified.accepted and [r.reason for r in verified.rejected] == [reason]


def test_uncited_later_approval_cannot_validate_earlier_finding(judge):
    case = Case("未引新进展", ("跨组支援还在审批中。", "跨组支援已获批。"), "你确认支援已获批。")
    row, verified = _review(judge, case, _response(case))
    assert row["status"] == "not_observed" and row["note"]
    assert row["evidence"] is None and row["level"] is None
    assert verified.accepted[0].status == "not_observed"


def test_uncited_data_does_not_leak_into_feedback(judge):
    case = Case("仅追问有数字", ("我核对了错误率。", "复查显示错误率降低了13%。"),
                "你核对了错误率。")
    item = _response(case)
    item["example"] = "我核实了错误率降低13%的记录。"
    row, verified = _review(judge, case, item)
    assert row["status"] == "observed" and row["evidence"] == item["evidence"]
    assert verified.accepted[0].example == "我核实了错误率降低【实际数据】的记录。"


def test_abstention_stays_unscored_even_if_another_turn_has_evidence(judge):
    case = Case("评审未提供证据", ("我需要核对。", "我确认今天已经交付。"), "", ())
    item = {"code": "D1.1", "status": "not_observed", "notObservedReason": "no_valid_evidence"}
    row, verified = _review(judge, case, item)
    assert row["status"] == "not_observed" and row["note"] is None
    assert row["evidence"] is None and row["level"] is None
    assert verified.accepted[0].status == "not_observed"


@pytest.mark.parametrize("case,block", [
    (Case("单引疑问", ("接口还没有上线。", "接口已上线吗？"), "你确认接口已上线。", (2,)), True),
    (Case("单引假设", ("接口还没上线。", "如果接口上线，我会同步进展。"), "你确认接口已上线。", (2,)), True),
    (Case("倒置条件", ("测试没通过。", "测试通过才能上线。"), "你确认接口已上线。", (2,)), True),
    (Case("行为主体改口", ("我上线了接口。", "实际情况是同事上线了接口，我只负责核验。"),
          "你亲自上线了接口。"), True),
    (Case("同事交付不作本人支持", ("我尚未交付报告。", "同事交付了报告。"),
          "你已交付报告。", (1, 2)), True),
    (Case("另一个对象未交付", ("我已经交付报告。", "我还没有交付代码。"),
          "你已完成交付。", (1, 2)), False),
    (Case("保留核查建议", ("接口已上线。", "更正，接口尚未上线。"),
          "你建议核查接口何时上线。", (1, 2)), False),
    (Case("保留否定动作", ("我已修改了索引。", "更正，我没修改索引。"),
          "你说明自己没修改索引。", (1, 2)), False),
    (Case("保留条件陈述", ("测试没通过。", "测试通过才能上线。"),
          "你说明了上线的前提是测试通过。", (2,)), False),
    (Case("真实进展取代假设", ("如果接口上线，我会同步进展。", "现在确认接口已上线。"),
          "你确认接口已上线。", (1, 2)), False),
])
def test_single_citation_and_actor_boundaries(judge, case, block):
    item = _response(case)
    row, verified = _review(judge, case, item)
    assert verified.accepted_codes == ("D1.1",) and not verified.rejected, case.name
    if block:
        assert row["status"] == "not_observed" and row["notObservedReason"] == "no_valid_evidence", case.name
        assert row["note"].startswith("评审与原话不符。"), case.name
        assert row["level"] is None and row["evidence"] is None and row["finding"] is None, case.name
    else:
        assert {k: row[k] for k in item} == item, case.name
