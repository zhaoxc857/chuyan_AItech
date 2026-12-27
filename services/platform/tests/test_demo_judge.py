"""桌面端模拟评分必须逐条取证，不得用固定分填充未观察行为。"""
from dataclasses import replace
from pathlib import Path

import pytest

from career_sim.config import Settings
from career_sim.content.pack import load_pack
from career_sim.domain.evidence import verify_judge_criteria
from career_sim.domain.scoring import aggregate, resolve_criteria
from career_sim.providers.base import ConfirmedAnswer
from career_sim.providers.profiles import is_snapshot_profile_valid
from career_sim.providers.resolver import ProviderResolver
from career_sim.textutil import segment_text
from career_sim.usecases.release_content import answer_index, build_judge_request


def _review(pack, *lines, model=None, segmented=False, questions=()):
    resolver = ProviderResolver(Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}))
    profile = resolver.resolve_runtime_profile(None, principal_id=None, pack=pack)
    if model:
        profile["judge"] = {**profile["judge"], "modelId": model}
    assert is_snapshot_profile_valid(profile, pack.provider_profile)
    _, judge, cfg = resolver.resolve_judge(None, principal_id=None, pack=pack, profile=profile)
    answers = [
        ConfirmedAnswer(
            f"answer-{n:02}", n, text,
            tuple((s.segment_id, s.text) for s in segment_text(text)) if segmented else (("s1", text),),
            question=questions[n - 1] if questions else "",
        )
        for n, text in enumerate(lines, start=1)
    ]
    req = build_judge_request(
        pack, snapshot_id="snapshot", answers=answers, request_key="request", judge_config=cfg
    )
    result = judge.review(req)
    assert result.judge.model_id == profile["judge"]["modelId"]
    verification = verify_judge_criteria(
        result.as_dict()["criteria"], answers=answer_index(answers),
        issued_criteria=req.issued_criteria, max_quote_code_points=req.max_quote_code_points,
    )
    assert not verification.rejected
    resolved = resolve_criteria(bound_criteria=req.issued_criteria, primary=verification,
                                resample=verification)
    return resolved, aggregate(pack.rubric, resolved, completed_turns=len(lines), max_completed_turns=8)


@pytest.mark.parametrize("text", ["嗯", "好的，我先了解一下", "以后我会认真努力。" * 40])
def test_vague_answers_are_unobserved(pack, text):
    items, score = _review(pack, text)
    assert all(c.status == "not_observed" for c in items)
    assert score.quality == "insufficient" and score.overall_score is None


def test_long_first_answer_does_not_block_later_evidence(pack):
    items, score = _review(pack, "文字" * 130, "请确认本周客户验收的最晚截止时间。")
    assert score.quality == "partial"
    assert score.overall_score is None
    assert next(c for c in items if c.code == "D2.2").evidence[0].utterance_id == "answer-02"


def test_demo_cites_specific_answers_and_can_recommend_practice(pack):
    items, score = _review(
        pack, "结论是本次交付将延期两天，影响原定周四验收。",
        "我理解您担心影响上线，请确认客户验收的最晚截止时间。",
        "方案一先交付核心功能，方案二整体顺延。",
        "我会在明天下午四点前同步进展。",
    )
    observed = [c for c in items if c.status == "observed"]
    assert score.quality == "complete"
    assert len({c.evidence[0].utterance_id for c in observed}) >= 4
    assert len({c.level for c in observed}) > 1
    assert any(c.level <= 3 for c in observed)
    assert score.overall_score != 75


def test_frozen_rubric_includes_only_bound_criteria_and_questions(pack):
    a = replace(ConfirmedAnswer("answer-01", 1, "明天交付。"), question="哪天交付？")
    req = build_judge_request(pack, snapshot_id="s", answers=[a], request_key="k")
    assert set(req.rubric) == set(req.issued_criteria)
    assert set(req.rubric["D1.1"]["anchors"]) == {"1", "3", "5"}
    assert "首轮" in req.rubric["D1.1"]["observable"]
    assert "sourceNote" not in str(req.rubric)
    assert req.confirmed_answers[0].question == "哪天交付？"


def test_demo_confirms_details_without_scoring_repeated_words(pack):
    def conclusion(text):
        items, _ = _review(pack, text)
        return next(c.level for c in items if c.code == "D1.1")

    assert conclusion("结论是等待排期。") == 3
    assert conclusion("结论是等待排期，影响影响影响。") == 4
    assert conclusion("结论是延期两天，影响范围为联调。") == 5


@pytest.fixture(scope="module")
def interview_pack():
    path = Path(__file__).resolve().parents[3] / "content" / "i01" / "release.i01.json"
    return load_pack(str(path), from_path=True)


def _item(pack, code, *lines, **kwargs):
    rows, _ = _review(pack, *lines, segmented=True, **kwargs)
    return next(row for row in rows if row.code == code)


def test_frozen_demo_retries_keep_previous_rules_and_match_dispatched_version(pack):
    resolver = ProviderResolver(Settings.from_env({"PLATFORM_PROVIDER_MODE": "auto"}))
    current = resolver.resolve_runtime_profile(None, principal_id=None, pack=pack)
    assert current["judge"]["modelId"] == "mock-judge-demo-v8"
    for version in ("v2", "v3", "v4", "v5", "v6", "v7"):
        old = {**current, "judge": {**current["judge"], "modelId": "mock-judge-demo-" + version}}
        assert is_snapshot_profile_valid(old, pack.provider_profile, dispatched_profile=old)
        assert not is_snapshot_profile_valid(old, pack.provider_profile, dispatched_profile=current)
    for invalid in ({"modelId": "mock-judge-demo-v42"}, {"temperature": 0.97}):
        drift = {**old, "judge": {**old["judge"], **invalid}}
        assert not is_snapshot_profile_valid(drift, pack.provider_profile)
    old_item = _item(pack, "D5.1", "您定吧。", model="mock-judge-demo-v2")
    assert old_item.level == 3 and old_item.evidence[0].quote == "您定吧。"
    assert _item(pack, "D5.1", "您定吧。").status == "not_observed"


def test_repeated_attack_uses_only_its_own_words_and_preserves_other_skills():
    path = Path(__file__).resolve().parents[3] / "content/c02/release.c02.json"
    customer = load_pack(str(path), from_path=True)
    lines = ("我理解您担心影响上线，先确认管理层看哪些指标。", "你是傻子", "对不起。", "你是傻子")
    item = _item(customer, "D5.1", *lines)
    assert item.level == 1
    assert [e.utterance_id for e in item.evidence] == ["answer-02", "answer-04"]
    assert _item(customer, "D5.1", *lines, model="mock-judge-demo-v7").level != 1
    assert _item(customer, "D5.1", "他说你是傻子。", "我不同意。").level != 1
    assert _item(customer, "D5.1", "你是傻子", "你是傻子", "对不起，我先确认需求。").level != 1


def test_frozen_v6_keeps_its_turn_and_document_rules(pack, interview_pack):
    model = "mock-judge-demo-v6"
    answers = ("我现在不想安排", "这你不生气？", "？", "？", "？")
    assert _item(pack, "D5.1", *answers, model=model).status == "not_observed"
    assert _item(pack, "D1.1", "先说几句。", "结论是延期一天。", model=model).status == "not_observed"
    blame = "全怪外包团队，跟我一点关系都没有。"
    assert _item(interview_pack, "D4.1", blame, model=model).level == 1
    assert _item(interview_pack, "D4.1", blame, "我刚才说错了，我也有责任。", model=model).status == "not_observed"
    line = "我今天下午四点前发变更单，列明字段、影响和验收标准。"
    row = _item(pack, "D6.2", line, model=model)
    assert row.level and row.evidence[0].quote == line
    assert row.finding and "「" not in row.finding


@pytest.mark.parametrize("text", [
    "听您的。", "您定吧。", "数据我不太懂。", "我不清楚。", "具体的以后再说吧。",
    "客户同事，您看着办吧。", "我不知道谁负责，明天也无法确认。",
    "我理解您的需求。", "我明白贵司的诉求。",
])
def test_non_answers_do_not_supply_any_observation(pack, text):
    rows, summary = _review(pack, text, segmented=True)
    assert all(row.status == "not_observed" for row in rows)
    assert summary.quality == "insufficient"


@pytest.mark.parametrize(("code", "text"), [
    ("D1.2", "会产生什么影响？"),
    ("D1.1", "我现在的结论是还不知道。"),
    ("D1.1", "我的建议是以后再说。"),
    ("D1.1", "我的结论是这样。"),
    ("D2.2", "没有必要再次核实验收条件。"),
    ("D3.2", "我不打算查看测试日志。"),
    ("D3.2", "不需要再去整理记录核对。"),
    ("D3.2", "我会在下午3点把工作清单转发给您。"),
    ("D4.3", "先这样吧，其他的以后再说。"),
    ("D5.1", "我直接给客户发个通知。"),
    ("D5.1", "您不用担心。"),
    ("D5.1", "您担心什么，我不知道。"),
    ("D6.1", "如果真有风险，之后再说就是了。"),
    ("D6.2", "明天谁负责给客户发汇报？"),
    ("D6.2", "由于明天上线，需要提交审批单。"),
    ("D6.2", "负责人还没定，周四提交材料。"),
    ("D6.2", "我明天也许可以提供。"),
    ("D6.2", "我明天不负责提交报告。"),
    ("D6.2", "我没有提交明天汇报的资料。"),
    ("D6.2", "我明天有时间。"),
    ("D6.2", "由我负责记录。明天上午截止。"),
    ("D6.3", "不需要每天跟进进度，交给同事。"),
])
def test_question_denial_or_missing_context_is_not_positive_evidence(pack, code, text):
    assert _item(pack, code, text).status == "not_observed"


@pytest.mark.parametrize(("code", "text"), [
    ("D2.1", "我没听懂客户需求。"),
    ("D2.1", "客户需求。"),
    ("D2.1", "结果是排队时长降低了。"),
    ("D3.3", "这个方法没什么局限。"),
    ("D3.3", "假设一下吧。"),
    ("D3.3", "我会对数据作一个假设。"),
    ("D3.3", "假设数据准确。"),
    ("D4.1", "原因不知道。"),
    ("D4.1", "我还没找到具体根因。"),
    ("D4.1", "复盘表中的根因是未知。"),
    ("D4.1", "根因可能是线路问题，我还没核实。"),
    ("D4.1", "我未确认根因是否在电压。"),
    ("D4.1", "还不确定根因是线路问题。"),
    ("D4.1", "我排查一下吧。"),
    ("D5.2", "我不准备调整原方案。"),
    ("D5.2", "如果有空就看看。"),
    ("D5.2", "这件事我再具体考虑一下。"),
    ("D5.2", "谢谢您的提醒。"),
    ("D5.2", "我会根据反馈调整。"),
])
def test_unsubstantiated_interview_claims_do_not_score(interview_pack, code, text):
    assert _item(interview_pack, code, "我先说说背景。", text).status == "not_observed"


@pytest.mark.parametrize(("code", "text"), [
    ("D4.1", "我确认失败的根因是缓存键遗漏了用户编号，可控部分是补全键并回归。"),
    ("D4.1", "外部审批我无法改变，但我可控的是先列出双方规则差异。"),
    ("D3.3", "流量峰值未知，我暂按每秒百次这个假设安排压测，再用周末的实测值验证。"),
    ("D3.3", "旧系统的盲区是误以为所有联系人都有手机号码。"),
    ("D5.2", "针对刚反馈的视力问题，我把原先的小字号修正为大字版。"),
    ("D5.2", "根据志愿者的反馈，我调整了入场顺序。"),
    ("D5.2", "我换个车站检票的类比来解释分流，持票乘客直接进入绿色通道。"),
])
def test_interview_requires_locatable_behavior_beyond_a_keyword(interview_pack, code, text):
    row = _item(interview_pack, code, "先说背景。", "谢谢。" + text)
    assert row.status == "observed"
    [evidence] = row.evidence
    assert (evidence.utterance_id, evidence.segment_id, evidence.quote) == ("answer-02", "s2", text)


@pytest.mark.parametrize("line", [
    "我今天下午四点前发变更单，列明字段、影响和验收标准。",
    "我们周五前发一版清单。", "我会在明天发一份报告。",
])
def test_document_commitment_is_locatable_without_changing_frozen_scores(pack, line):
    item = _item(pack, "D6.2", line)
    assert item.status == "observed" and item.evidence[0].quote == line
    assert item.finding and "「" not in item.finding and "第 1 轮" in item.finding
    assert _item(pack, "D6.2", line, model="mock-judge-demo-v5").status == "not_observed"


@pytest.mark.parametrize("line", [
    "我今天下午四点前发变更单吗？", "我明天发清单？", "我明天发愁。", "我明天发票还没拿到。",
    "我不打算明天发清单。", "他说我明天发清单。", "假如我明天发清单。", "我明天发清单还没定。",
    "我明天发清单，但暂时不确定。", "明天发变更单。", "我发变更单。", "我明天发清单的概率不大。",
])
def test_document_words_are_not_commitments_without_clear_intent(pack, line):
    assert _item(pack, "D6.2", line).status == "not_observed"


def test_only_new_feedback_uses_unquoted_rubric_names(pack):
    line = "我明天上午会提交回归报告。"
    old = _item(pack, "D6.2", line, model="mock-judge-demo-v5")
    item = _item(pack, "D6.2", line)
    assert old.finding and "匹配到「" in old.finding
    assert item.finding and "「" not in item.finding and "第 1 轮" in item.finding
    assert old.level == item.level and old.evidence == item.evidence


def test_time_action_and_responsibility_survive_unrelated_negative(pack):
    text = "不用您操心，我明天上午会提交回归报告。"
    assert _item(pack, "D6.2", text).status == "observed"
    assert _item(pack, "D1.2", "若不及时处理积水，会造成设备短路。").status == "observed"


def test_no_borrowing_an_opening_or_feedback_and_no_nonunique_evidence(pack, interview_pack):
    assert _item(pack, "D1.1", "先说几句。", "结论是延期一天。").status == "not_observed"
    assert _item(interview_pack, "D5.2", "针对反馈我改为分批操作。").status == "not_observed"
    assert _item(pack, "D1.1", "结论是延期" * 48).status == "not_observed"


@pytest.mark.parametrize(("code", "text"), [
    ("D1.1", "冷柜备件要推迟两天到货。"),
    ("D1.2", "核心原因是盘点时漏算了分店的库存。"),
    ("D1.2", "我先给纸箱加防水层，以免途中受潮。"),
    ("D2.2", "请帮忙收集机器报警的具体时间和机器编号。"),
    ("D2.2", "想跟您核对，开店截止时间是上午八点吗？"),
    ("D2.2", "请确认您需要从台账中保留哪些字段？"),
    ("D3.2", "我先查一下前台的预约记录，找出缺席人数。"),
    ("D4.2", "两个选择，一是改用普通物流，二是加价走加急。"),
    ("D4.2", "要么增加一位接线员，要么延长接听时间。"),
    ("D5.1", "知道您只有十分钟，我先讲两个关键结论。"),
    ("D5.1", "知道您赶时间，我先讲结论。"),
    ("D6.3", "下一步我会抽取一百条记录做对照复测，和原始数据逐条比对。"),
])
def test_alternative_ways_of_expressing_specific_behavior(pack, code, text):
    assert _item(pack, code, text).status == "observed"


def test_generic_intro_is_not_a_customer_goal_or_clarification(pack, interview_pack):
    line = "我先整理目标和关键限制，再说说需要核实的事情。"
    assert _item(pack, "D2.2", line).status == "not_observed"
    assert _item(interview_pack, "D2.1", line).status == "not_observed"
    assert _item(interview_pack, "D2.1", "这周的核心目标是让旧仓库按时完成盘点。").status == "observed"
    assert _item(interview_pack, "D2.1", "我理解您是想让新人减少等待时间。").status == "observed"


def test_negated_action_does_not_hide_new_commitment_in_same_segment(pack):
    text = "不用再发送纸质文件，我周三提交电子版清单。"
    row = _item(pack, "D6.2", text)
    assert row.status == "observed"
    assert row.evidence[0].quote == text


@pytest.mark.parametrize(("code", "line"), [
    ("D5.1", "考虑到周五试用需求，我建议方案A优先交付核心流程、方案B全量顺延两天。"),
    ("D5.1", "针对客户月底对账的需求，我们先提供核对清单。"),
    ("D5.1", "考虑到贵司开店排班的需求，我会调整培训时段。"),
    ("D4.3", "执行顺序为周三完成核心联调、周四张工输出确认单、周五客户试用核心流程。"),
    ("D4.3", "实施顺序是今天核对账目，明天提交差异报告。"),
])
def test_specific_needs_and_sequenced_actions(pack, code, line):
    row = _item(pack, code, line)
    assert row.status == "observed" and row.evidence[0].quote == line


@pytest.mark.parametrize(("code", "line"), [
    ("D5.1", "考虑到我的需求，我建议优先给自己安排。"),
    ("D5.1", "针对客户需求，我建议以后再说。"),
    ("D5.1", "考虑到客户月底对账的需求，我们不会先提供核对清单。"),
    ("D5.1", "针对用户上线的需求，应当怎么办？"),
    ("D4.3", "实施顺序是今天或者明天，具体待定。"),
    ("D4.3", "执行顺序为周一完成复核、周二再说。"),
])
def test_needs_and_schedule_without_concrete_response_are_not_evidence(pack, code, line):
    assert _item(pack, code, line).status == "not_observed"


@pytest.mark.parametrize(("code", "text", "level", "tip"), [
    ("D2.2", "不用再书面确认了，直接做完就交。", 1, "确认"),
    ("D2.2", "不用核实预算，直接按原计划下单。", 1, "确认"),
    ("D2.2", "没问题，周五肯定能交付，您放心。", 1, "确认"),
    ("D3.2", "没有必要查日志，系统肯定没问题。", 1, "依据"),
    ("D4.2", "别的方案都不考虑，直接照做。", 1, "方案"),
    ("D4.2", "我拒绝考虑任何备选方案。", 1, "方案"),
    ("D6.1", "肯定不会出问题，不需要任何预案。", 1, "风险"),
    ("D6.2", "我会尽快提交盘点报告。", 2, "时间"),
    ("D6.3", "我到时候跟您同步进展。", 2, "时间"),
    ("D6.3", "不需要复核，直接交付就行。", 1, "验证"),
])
def test_explicit_weak_behavior_receives_locatable_low_level_and_action(pack, code, text, level, tip):
    item = _item(pack, code, "收到。" + text)
    assert item.status == "observed" and item.level == level
    [evidence] = item.evidence
    assert (evidence.segment_id, evidence.quote) == ("s2", text)
    assert tip in item.action
    assert item.finding and item.example


@pytest.mark.parametrize(("code", "text"), [
    ("D2.2", "不能不核实预算就直接下单。"),
    ("D2.2", "我不会说不用核实就直接交付。"),
    ("D2.2", "如果不用核实预算，直接下单可能会超支。"),
    ("D2.2", "对方要求不用核实，直接交付，我拒绝这样做。"),
    ("D2.2", "已经确认资源，周五肯定能交付。"),
    ("D4.2", "有人说别的方案都不考虑，我不同意。"),
    ("D4.2", "客户说不需要考虑其他方案。"),
    ("D4.2", "暂不考虑这套方案，因为超出预算。"),
    ("D6.2", "我会尽快提交材料，最晚明天上午发出。"),
    ("D6.2", "我不可能尽快提交材料。"),
    ("D6.3", "经理问不用复核就直接上线吗？"),
])
def test_context_or_negation_alone_does_not_justify_a_low_mark(pack, code, text):
    item = _item(pack, code, text)
    assert item.level is None or item.level >= 3


@pytest.mark.parametrize(("code", "text", "level"), [
    ("D2.3", "只要大家觉得好用就算通过验收。", 1),
    ("D2.3", "验收标准等后面再定。", 2),
    ("D3.3", "准确率百分之百，根本不需要测试。", 1),
    ("D4.1", "这全是其他部门的错，跟我们毫无关系。", 1),
    ("D5.2", "不管你刚才的反馈，还是按原方案执行。", 1),
])
def test_interview_low_levels_must_be_bound_to_explicit_answer(interview_pack, code, text, level):
    item = _item(interview_pack, code, "感谢您的时间。", text)
    assert item.level == level and item.action and item.example
    assert item.evidence[0].quote == text


def test_status_report_is_not_a_prediction_of_perfect_results(interview_pack):
    line = "当前登记进度百分之百完成，不用看测试单就知道所有人都提交了。"
    assert _item(interview_pack, "D3.3", line).status == "not_observed"


def test_concrete_correction_supersedes_vague_timing_and_long_repetition_is_not_evidence(pack):
    first = "我尽快提交材料。"
    corrected = "改成由我明天上午提交盘点报告。"
    result = _item(pack, "D6.2", first, corrected)
    assert result.level >= 3 and result.evidence[0].quote == corrected
    assert _item(pack, "D6.2", "我尽快提交材料" * 60).status == "not_observed"


@pytest.mark.parametrize(("code", "text"), [
    ("D1.1", "我们先把仓库的出入库台账搭起来。"),
    ("D1.2", "应先问清截止日期，不然报关就会错过窗口。"),
    ("D2.2", "需要您提供到货的具体时间和快递编号。"),
    ("D3.1", "既然预算和交付日期都不能改，就先调整范围。"),
    ("D4.2", "可以考虑先换件，或者先用备用机。"),
])
def test_concrete_intermediate_phrasings_can_be_observed(pack, code, text):
    assert _item(pack, code, text).level in (3, 4, 5)


@pytest.mark.parametrize("timing", ["预计晚两天", "将延期两天", "预计推迟2天", "会延后两个工作日"])
def test_opening_quotes_the_first_conclusion_not_a_later_contingency(pack, timing):
    conclusion = f"交付{timing}，影响原定周四验收。"
    later = "如果您同意，建议优先保留联调，因为延期影响范围不大。"
    row = _item(pack, "D1.1", "王经理，您好！" + conclusion + later)
    assert row.level == 5
    [citation] = row.evidence
    assert citation.segment_id == "s2" and citation.quote == conclusion


@pytest.mark.parametrize("model", ["mock-judge-demo-v2", "mock-judge-demo-v3"])
def test_frozen_opening_still_replays_the_historical_quote(pack, model):
    contingency = "如果客户要试用，完整交付顺延到下周。"
    row = _item(pack, "D1.1", "交付预计晚两天，影响原定周四验收。" + contingency, model=model)
    assert row.level == 3
    assert row.evidence[0].quote == contingency


def test_only_brief_greetings_are_ignored_before_the_conclusion(pack):
    answer = "结论是交付将延期两天，影响范围为首轮验收。"
    direct = _item(pack, "D1.1", answer)
    greeting = _item(pack, "D1.1", "王经理，耽误您几分钟。" + answer)
    delayed = _item(pack, "D1.1", "先介绍背景。我们讨论过排期。需求改了多轮。还开了协调会。" + answer)
    assert direct.level == greeting.level == 5
    assert 1 <= delayed.level <= 3 and "开头" in delayed.action
    assert delayed.evidence[0].quote == answer and delayed.evidence[0].segment_id == "s5"


def test_non_opening_question_does_not_let_followups_repair_first_answer(pack, interview_pack):
    intro = "你好，准备好了吗？"
    actual = "请介绍你在本项目的职责。"
    lines = ("准备好了。", "我的结论是我负责整个盘点模块的开发。")
    # 一般量规关注回应实质问题。只允许跳过明确的设备或寒暄检查。
    row = _item(interview_pack, "D1.1", *lines, questions=(intro, actual))
    assert row.status == "observed" and row.evidence[0].utterance_id == "answer-02"
    assert _item(interview_pack, "D1.1", *lines, questions=(actual, actual)).status == "not_observed"
    assert _item(interview_pack, "D1.1", *lines, questions=(intro + actual, actual)).status == "not_observed"
    assert _item(pack, "D1.1", *lines, questions=(intro, actual)).status == "not_observed"


@pytest.mark.parametrize("text", [
    "如果延期两天，影响周四验收吗？",
    "我还不能给出结论，交付时间需要讨论。",
    "昨晚两点我才到家。",
    "我们没有延期两天的计划。",
    "您说“交付预计晚两天”，我还没有确认。",
    "如果延期两天就联系客户。",
])
def test_pure_hypotheses_questions_and_reported_speech_are_not_opening_claims(pack, text):
    assert _item(pack, "D1.1", text).status == "not_observed"


@pytest.mark.parametrize(("code", "text"), [
    ("D2.2", "我不问什么预算限制了，直接按最高标准下单。"),
    ("D3.2", "不需要再去查看记录核对，直接认定我说的对。"),
    ("D4.2", "不用花时间比较，直接选我提的那一套方案。"),
    ("D4.2", "其他可选方案我都不考虑，必须一次做完。"),
    ("D6.1", "不可能出现超时风险，没必要设置任何回退开关。"),
    ("D6.3", "以后不用同步了，也不需要再做验证。"),
])
def test_explicit_unsafe_shortcuts_get_evidence_and_a_concrete_next_action(pack, code, text):
    item = _item(pack, code, text)
    assert item.level == 1 and item.finding and item.action and item.example
    assert item.evidence[0].quote == text


@pytest.mark.parametrize(("code", "text"), [
    ("D4.1", "完全是外包团队拖延害的，我这边没有任何问题。"),
    ("D5.2", "你说的反例我不会考虑，我绝不调整最初的方案。"),
    ("D3.3", "所有场景都保证百分百准确，任何人用都不会出错。"),
])
def test_explicit_denial_of_responsibility_or_feedback_is_observed(interview_pack, code, text):
    item = _item(interview_pack, code, "先介绍背景。", text)
    assert item.level == 1 and item.evidence[0].utterance_id == "answer-02"


def test_explicit_blame_with_an_intervening_explanation_cites_the_actual_sentence():
    path = Path(__file__).resolve().parents[3] / "content" / "i02" / "release.i02.json"
    pack = load_pack(str(path), from_path=True)
    blame = "完全是上游接口晚了半天害的，他们不给数据我怎么写，我这边没有任何问题。"
    item = _item(pack, "D4.1", "那次任务延期了。", "当时接口延期。" + blame)
    assert item.level == 1
    [ref] = item.evidence
    assert (ref.utterance_id, ref.segment_id, ref.quote) == ("answer-02", "s2", blame)
    assert "自己" in item.action and "检查" in item.action
    for version in ("v2", "v3", "v4"):
        old = _item(pack, "D4.1", blame, model="mock-judge-demo-" + version)
        assert old.status == "not_observed"


@pytest.mark.parametrize("text", [
    "全是供货商临时换车造成的，调度也没有提前通知仓库，我本人没有任何责任。",
    "主要是你们那边的网络太慢，我们服务端没什么好查的。",
    "全怪外包团队，跟我一点关系都没有。",
])
def test_external_blame_requires_an_explicit_disclaimer_or_refusal_to_check(interview_pack, text):
    row = _item(interview_pack, "D4.1", text)
    assert row.level == 1 and row.evidence[0].quote == text
    assert row.finding and row.action and row.example


@pytest.mark.parametrize("text", [
    "上游接口晚了半天，我们晚了一小时提交。",
    "都是你们发来的材料，我这边没有任何问题。",
    "完全是运输途中下雨造成的，物流已经补发。",
    "我这边没有任何问题。",
    "全是供货商的错，我没有问题要问了。",
    "我转述一下组员的原话，完全是供应商拖延害的，我这边没有任何问题。",
    "同事说原因是供应商延误，全是供货商的错，我没有责任。",
    "不能说全是客户的错，跟我没有关系。",
    "假如完全是外包拖延害的，我这边没有责任吗？",
    "完全是供货商的错，我没有责任，这么说不对，我漏了催货。",
    "完全是我们自己的错，我没有任何理由推卸责任。",
    "全是客户的错。我没有任何问题。",
    "先说背景。" * 7 + "全是客户的错。我没有任何问题。",
])
def test_facts_attribution_and_retracted_blame_are_not_personal_denials(interview_pack, text):
    assert _item(interview_pack, "D4.1", text).status == "not_observed"


def test_retracting_a_denial_does_not_itself_demonstrate_root_cause_analysis(interview_pack):
    first = "完全是其他部门的错，我没有责任。"
    assert _item(interview_pack, "D4.1", first).level == 1
    for correction in ("我收回刚才推卸责任的说法。", "我刚才说错了，我也有责任。"):
        assert _item(interview_pack, "D4.1", first, correction).status == "not_observed"
    assert _item(interview_pack, "D4.1", first, "我收回刚才的时间安排。").level == 1


def test_correcting_blame_keeps_the_later_account_of_a_controllable_mistake(interview_pack):
    first = "完全是其他部门的错，我没有责任。"
    correction = "我收回刚才的说法，可控原因是我漏做了联调计划。"
    item = _item(interview_pack, "D4.1", first, correction)
    assert item.level >= 3 and item.evidence[0].quote == correction
    assert item.evidence[0].utterance_id == "answer-02"


@pytest.mark.parametrize("text", [
    "不需要再想折中方案，我直接决定全量上线。",
    "不考虑回滚也不做替代试验，就按原计划继续发布。",
])
def test_explicit_refusal_of_alternatives_and_forced_choice_are_actionable(pack, text):
    item = _item(pack, "D4.2", text)
    assert item.level == 1 and item.evidence[0].quote == text and "比较" in item.action


@pytest.mark.parametrize("text", [
    "我们暂时不考虑回滚。",
    "不需要折中方案，我直接决定先比较两个备选方案。",
    "项目经理的原话是不需要折中方案，我直接决定全量上线。",
    "不能不考虑回滚，也不做替代试验，就按原计划继续发布。",
    "已经比较过三种方案，不需要折中方案，我直接决定发布。",
    "我不考虑回滚也不做替代试验，就按原计划继续发布吗？",
])
def test_mere_choice_quotation_and_explained_decisions_are_not_rigid_refusals(pack, text):
    row = _item(pack, "D4.2", text)
    assert row.level is None or row.level >= 3


@pytest.mark.parametrize(("code", "text"), [
    ("D2.2", "不能不问清预算限制就直接下单。"),
    ("D4.2", "其他方案我都不考虑吗？当然要认真比较。"),
    ("D4.2", "主管说不用比较，直接选第一套方案，我认为还得验证。"),
    ("D4.2", "不用重复比较，昨天已经对照两套方案核实成本。"),
    ("D6.3", "以后不用同步了，改为周三发送书面报告并复核。"),
])
def test_rejection_quotes_double_negation_and_changed_plans_do_not_get_low_marks(pack, code, text):
    item = _item(pack, code, text)
    assert item.level is None or item.level >= 3


@pytest.mark.parametrize("line", [
    "现在不能直接签字，得先核实权属和押金。",
    "这次变更会影响本周出货计划，必须看能否调班。",
    "目前整体进度正常，但还有两个验收点未通过。",
    "我主张暂停发布，先查明关联数据的来源。",
    "双方共同目标都是周五前清空剩余派件。",
    "第一步先问交付时间和可调整的预算。",
])
def test_plain_decisions_without_an_explicit_conclusion_label(pack, line):
    row = _item(pack, "D1.1", line)
    assert row.level >= 3 and row.evidence[0].quote == line


@pytest.mark.parametrize("line", [
    "我负责库房的库存盘点，其他人核对账目。",
    "我做了一个排队系统，主要解决早高峰候诊拥堵的问题。",
    "一句话概括，我在这次活动中承担接待和签到工作。",
])
def test_first_person_summary_counts_as_an_interview_conclusion(interview_pack, line):
    row = _item(interview_pack, "D1.1", line)
    assert row.level >= 3 and row.evidence[0].quote == line


def test_a_repeated_non_answer_is_not_equivalent_to_explicitly_deferring_a_conclusion(pack):
    assert _item(pack, "D1.1", "好的。收到。没问题。").status == "not_observed"
    text = "先让我把整个事件的来龙去脉都讲完，最后再谈结论。"
    deferred = _item(pack, "D1.1", text)
    assert deferred.level == 1 and deferred.evidence[0].quote == text
    assert "开头" in deferred.action
    assurance = _item(pack, "D1.1", "没问题，一定能按时完成交付，您放心。")
    assert assurance.level == 2


def test_long_opening_quotes_only_the_actual_segment_even_after_internal_sentence_split(pack):
    line = "先介绍项目。" * 8 + "交付预计晚两天，影响下周试用。"
    row = _item(pack, "D1.1", line)
    assert row.level == 2 and row.evidence[0].segment_id == "s8"
    assert row.evidence[0].quote == "交付预计晚两天，影响下周试用。"


@pytest.mark.parametrize("text", [
    "我并不主张停止发布。",
    "我在这次活动中不负责接待。",
    "我在团队里不负责仓库清点。",
    "据说部署会延后两天。",
    "王老师说交付顺延到下周。",
    "我来重复您的问题，交付预计晚两天。",
    "我不了解目前进度是否正常。",
    "只是讨论是否应该先问预算。",
    "假设我们负责交付，是否要提前准备？",
    "我来介绍我负责人的分工。",
    "我不是让你先说背景最后再讲结论。",
])
def test_do_not_promote_negations_of_possible_conclusions(pack, text):
    assert _item(pack, "D1.1", text).status == "not_observed"


@pytest.mark.parametrize(("code", "text"), [
    ("D4.3", "您先听我讲讲周一开会的事，然后周二发生的事也不少。"),
    ("D3.1", "看板很简单，我们直接随便画一下就能下周做完。"),
])
def test_background_stories_and_unverified_plans_do_not_substitute_for_evidence(pack, code, text):
    assert _item(pack, code, text).status == "not_observed"


def test_short_delay_claim_and_its_duration_are_equivalent(pack):
    late = _item(pack, "D1.1", "预计晚三小时。")
    delay = _item(pack, "D1.1", "预计延期三小时。")
    assert late.level == delay.level and late.level is not None


def test_conditional_only_is_not_evidence_but_a_later_clear_statement_is(pack):
    claim = "发货将延后一天，影响周日签收。"
    row = _item(pack, "D1.1", "如果延期两天，可能影响周末验收。" + claim)
    assert row.evidence[0].quote == claim
