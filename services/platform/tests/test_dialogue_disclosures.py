"""普通练习中，角色刚披露过的事实不应在同一条追问里再说一次。"""

from dataclasses import replace

import pytest

from career_sim.content.loader import load_and_validate_pack
from career_sim.content_path import default_content_dir
from career_sim.domain.models import Turn
from career_sim.domain.session_rules import Question
from career_sim.providers.base import ConfirmedAnswer
from career_sim.providers.mock import MockActorProvider
from career_sim.usecases.release_content import build_actor_request


def _disclosure(contracts, scenario):
    root = default_content_dir()
    assert root is not None
    pack, validation = load_and_validate_pack(root / scenario / f"release.{scenario}.json", contracts)
    assert validation.ok
    rule = next(rule for rule in pack.disclosure_rules if rule["channel"] == "prewritten")
    phase = pack.phase(rule["visibleFromPhase"])
    key = phase.probe_keys[0]
    return pack, rule, Question("probe", key, pack.probe(key)["text"])


def _request(pack, rule, question, *, controlled=False, entering=True):
    phase = rule["visibleFromPhase"]
    text = "我会先梳理一下手头的信息。"
    return build_actor_request(
        pack, turn=Turn(phase_code=pack.phases[0].code if entering else phase),
        answers=[ConfirmedAnswer("u1", 1, text, (("s1", text),), question=pack.opening["roleText"])],
        request_key="disclosure", next_question=(phase, question), controlled_mode=controlled,
    )


@pytest.mark.parametrize(("scenario", "repeated", "topics"), [
    ("c02", "不同部门", ("一目了然", "验收标准")),
    ("c03", "合同预算", ("工作量", "排期")),
    ("c04", "下午经常卡顿", ("补", "线索")),
    ("c05", "85%", ("实测数据",)),
    ("c06", "审计日志", ("合同", "记录")),
    ("i01", "五人小组", ("亲自", "全组", "口径调整")),
    ("i02", "晚了半天", ("估算", "盲区")),
    ("i03", "业务负责人", ("考虑过别的方案吗", "放弃")),
    ("i04", "只剩三天", ("客观事实", "指标")),
    ("i05", "两条信息", ("假设", "验证")),
    ("i06", "并非全量提升", ("实验日志", "证据")),
    ("p01", "张工", ("工时表", "排")),
    ("p02", "追加联调人力", ("已验证完成", "待测", "阻塞项", "记录")),
    ("p03", "半份配置清单", ("资产", "未知")),
    ("p04", "被批评", ("汇报", "事实")),
    ("p05", "夜间单渠道", ("停损", "验收")),
    ("p06", "全链路压测", ("门禁", "实测数据")),
])
def test_new_phase_states_fact_once_and_keeps_probe_focus(contracts, scenario, repeated, topics):
    pack, rule, question = _disclosure(contracts, scenario)
    statement = rule["prewrittenText"]
    request = _request(pack, rule, question)
    assert request.prewritten_text == statement
    assert request.probe_candidates == (question.probe_key,)
    assert repeated not in request.probe_text
    assert all(topic in request.probe_text for topic in topics)
    reply = MockActorProvider().generate(request)
    assert reply.reply.count(statement) == 1 and reply.reply.endswith(request.probe_text)
    assert reply.suggested_probe_key == question.probe_key
    controlled = _request(pack, rule, question, controlled=True)
    assert controlled.prewritten_text == statement and controlled.probe_text == question.text
    assert pack.probe(question.probe_key)["text"] == question.text


def test_only_trim_a_known_pair_on_phase_entry(contracts):
    pack, rule, question = _disclosure(contracts, "c02")
    same_phase = _request(pack, rule, question, entering=False)
    assert same_phase.prewritten_text is None and same_phase.probe_text == question.text
    for modified in (
        replace(question, text=question.text + "请给出一个例子。"),
        replace(question, probe_key="probe.new.version"),
        replace(question, kind="fallback"),
    ):
        assert _request(pack, rule, modified).probe_text == modified.text
    rule["prewrittenText"] = "销售部和运营部这周已统一了口径。"
    assert _request(pack, rule, question).probe_text == question.text
