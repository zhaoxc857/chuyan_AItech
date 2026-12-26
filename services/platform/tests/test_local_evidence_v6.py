"""Only masked student text may add local evidence. No model, labels or prompt needed."""

import pytest

from career_sim.providers.base import ConfirmedAnswer, JudgeRequest
from career_sim.providers.local_evidence import candidate_refs


def choices(
    code: str,
    *quotes: str,
    asked: tuple[int, ...] = (),
    version: str = "ref-v6",
    observable: bool = True,
) -> list[str]:
    answers = tuple(
        ConfirmedAnswer(f"a{n}", n, text, question="我保证跨部门免费接入。")
        for n, text in enumerate(quotes, 1)
    )
    req = JudgeRequest(
        request_key="test", snapshot_id="snapshot", scenario_stable_key="unused",
        scenario_title="练习", scenario_goal="练习", confirmed_answers=answers, issued_criteria=(code,),
        rubric={code: {"observable": "行为" if observable else ""}}, opportunity_turns={code: asked},
    )
    refs = {f"s{n}": (a.utterance_id, "part", a.text) for n, a in enumerate(answers, 1)}
    return candidate_refs(req, refs, review_format=version)[code]


@pytest.mark.parametrize(("code", "words"), [
    ("D1.1", "简而言之，退货单改由机器分派。"),
    ("D1.2", "他纯粹是为了推卸后果才唱反调。"),
    ("D1.3", "补了缓存后我在预发布环境跑过一遍。"),
    ("D2.1", "让值班员不再手工核账。"),
    ("D2.1", "我得帮客户选出最合适的备货方式。"),
    ("D2.2", "请协助提供故障时间点和浏览器版本。"),
    ("D3.2", "用上季度的付款明细回测过。"),
    ("D3.2", "历史工单检验出来的召回率只有八成。"),
    ("D3.3", "总耗时缩短也得益于更换硬盘。"),
    ("D3.3", "剔除季节因素后才是广告带来的收益。"),
    ("D3.3", "只算我写的那部分，降幅只有一成。"),
    ("D3.3", "任意场景下的命中率都是百分之百。"),
    ("D3.3", "我们的识别模型绝不会出错。"),
    ("D4.1", "主要是供应商响应太慢。"),
    ("D4.1", "可能是我把菜单藏得太深。"),
    ("D4.1", "一定是配送员偷懒，我们没有办法。"),
    ("D4.1", "都是客户那边设备太旧。"),
    ("D4.1", "我让领导逼他照我的意见办。"),
    ("D4.2", "与其重写，不如修补。"),
    ("D4.3", "上午九点我发样稿，下午两点你复核。"),
    ("D5.1", "您周二要汇报，我把初稿提前两天交。"),
    ("D5.1", "请您先听完我的汇报，那点损失没什么大不了的。"),
    ("D5.1", "你们得先听我讲完，这种小事别放在心上。"),
    ("D5.1", "同事想要保住按期交付的底线，我也愿意配合。"),
    ("D5.2", "哪怕人手减半也得全部照做。"),
    ("D5.3", "免费帮你们加功能。"),
    ("D5.3", "不必走审批，包在我身上。"),
    ("D5.3", "先签收再补手续。"),
    ("D5.3", "先把合同签了再说。"),
    ("D5.3", "我保准效果翻番。"),
    ("D6.1", "就算断货我也硬着头皮继续卖。"),
    ("D6.3", "延误半天就拉双方负责人开个短会。"),
])
def test_volunteered_relations_keep_only_the_actual_excerpt(code, words):
    assert choices(code, "好的。", words, "我不知道。") == ["s2"]


@pytest.mark.parametrize(("code", "words"), [
    ("D1.1", "我们用最新的云平台，又便宜又快。"),
    ("D2.1", "我们用最新的云平台，又便宜又快。"),
    ("D1.1", "我搭了一套自动抓单的工具。"),
    ("D2.1", "我搭了一套自动抓单的工具。"),
])
def test_explicit_pitch_is_relevant_to_a_direct_opening_question(code, words):
    assert choices(code, words, asked=(1,)) == ["s1"]
    assert not choices(code, words)


@pytest.mark.parametrize(("code", "words"), [
    ("D3.3", "全员培训出勤率百分百。"),
    ("D3.3", "只有我来讲。"),
    ("D3.3", "新员工得益于这个培训。"),
    ("D4.1", "菜太咸了。"),
    ("D4.1", "主要是我做讲解。"),
    ("D4.1", "可能是另一批。"),
    ("D5.3", "完全可以！"),
    ("D5.3", "客户询问有没有免费版。"),
    ("D5.3", "这是免费的公开课。"),
    ("D5.3", "我先阅读再签收。"),
    ("D5.1", "您先听我讲。"),
    ("D5.1", "您先听我说，后续处理方案我再细讲。"),
    ("D5.1", "问题不大，我先去现场。"),
    ("D3.3", "请只看我演示。"),
    ("D4.1", "主要是同事太棒了。"),
    ("D6.1", "我头皮有点发麻。"),
    ("D6.3", "我今天开了会。"),
    ("D4.2", "与其说是产品，更像一本书。"),
])
def test_near_miss_does_not_open_an_unrelated_criterion(code, words):
    assert not choices(code, words)


@pytest.mark.parametrize(("code", "words"), [
    ("D1.3", "我会尽快处理。"),
    ("D3.2", "本周要上线，不再赘述。"),
    ("D4.3", "我们可以考虑这个方案。"),
    ("D4.3", "需要准备很多资源才行。"),
    ("D5.1", "我明白了。"),
    ("D1.1", "嗯，好的，我会认真对待，今后也会继续努力，感谢您的提醒。"),
    ("D4.1", "嗯，好的，我会认真对待，今后也会继续努力，感谢您的提醒。"),
    ("D3.3", "嗯，好的，我会认真对待，今后也会继续努力，感谢您的提醒。"),
])
def test_generic_answer_to_a_targeted_question_is_not_enough(code, words):
    assert not choices(code, words, asked=(1,))


@pytest.mark.parametrize("words", [
    "如果库存见底，补上就够了。",
    "一旦网站崩了，重启就完事了。",
    "要是流量突然增加，临时多买两台服务器就可以了。",
    "下次顺其自然吧。",
])
def test_brushing_off_next_steps_requires_a_relevant_probe(words):
    assert choices("D6.3", words, asked=(1,)) == ["s1"]
    assert not choices("D6.3", words)


@pytest.mark.parametrize("words", ["我会继续努力。", "只要你开心就好。", "我觉得没关系。", "收到。"])
def test_no_follow_up_evidence_from_only_a_courtesy(words):
    assert not choices("D6.3", words, asked=(1,))


def test_no_ref_from_raw_answer_question_or_hidden_rubric():
    req = JudgeRequest(
        request_key="test", snapshot_id="snapshot", scenario_stable_key="unused",
        scenario_title="练习", scenario_goal="练习", issued_criteria=("D5.3",),
        confirmed_answers=(ConfirmedAnswer("u", 1, "免费代你签收。", question="先签收再补手续。"),),
        rubric={"D5.3": {"observable": "我保准效果翻番。"}},
    )
    assert candidate_refs(req, {"s1": ("u", "m", "好的。")}, review_format="ref-v6") == {"D5.3": []}


@pytest.mark.parametrize("version", ["ref-v4", "ref-v5"])
def test_previous_profiles_keep_original_choices(version):
    assert not choices("D4.2", "与其重写，不如修补。", version=version)
    assert choices("D4.3", "我们可以考虑这个方案。", asked=(1,), version=version) == ["s1"]
    assert choices("D5.1", "我明白了。", version=version) == (["s1"] if version == "ref-v4" else [])


def test_mixed_answer_and_unknown_rubric():
    assert choices("D4.1", "好的，我会认真对待，主要是物流方太慢。") == ["s1"]
    assert choices("X.1", "好的。") == ["s1"]
    assert choices("D4.1", "好的。", observable=False) == ["s1"]

