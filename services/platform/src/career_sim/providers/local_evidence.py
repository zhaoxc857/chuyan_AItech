"""Candidate passages for local structured reviews only.

A cue permits the model to consider an excerpt. It never supplies a grade, a
quote, or a finding. Use masked student text, never the question or the private
rubric. Candidates can come from any turn, including a spontaneous answer.
"""

from __future__ import annotations

import re
from collections import Counter

from career_sim.domain.engagement import assess_dialogue
from career_sim.providers.base import JudgeRequest

# Only exclude a whole short reply if every clause is nonspecific. In particular
# "时间记不清，但我漏做了回归测试" still contains a substantive admission.
_VAGUE = re.compile(
    r"嗯+|好(?:的|吧)?|是的|行|收到|(?:不太|不)?清楚|都(?:行|可以)|明白了?|知道了|谢谢[您你]?|"
    r"(?:我)?(?:也|还)?(?:不太记得|记不得|想不起|记不(?:太)?清(?:楚)?|忘记了?)(?:具体的?)?(?:数值|指标|数据|时间|细节|经过)(?:了)?|"
    r"(?:我)?(?:也|还|实在|有点|真的)?(?:不太|不|没|没有)?(?:记得|记得清楚|记清|记起|记起来|记住)|"
    r"(?:我)?(?:还|也|已经)?(?:忘(?:记)?了?|记不(?:太)?清(?:楚)?|想不起来|记不得)(?:了)?|"
    r"(?:好像|似乎|可能|也许)(?:有过?|发生过?|遇到过?|晚过?|迟过?|做过?)(?:一两?|几)次(?:吧)?|"
    r"(?:我)?(?:试试|试试看|看看|再看看)(?:吧)?|(?:我)?不知道(?:怎么(?:算|才算)(?:好|行|对))?|"
    r"(?:就|都|全)?听(?:您|你|他|她|大家|运营|客户|领导|老板|上级|经理|对方)(?:的|安排)(?:吧)?|"
    r"随便(?:问问|看看|说说)?(?:都)?(?:行|可以|好)?(?:吧)?|(?:应该|大概)?差不多(?:就行|吧)?"
)


def vague_reply(text: str) -> bool:
    clauses = [c for c in re.split(r"[，,；;。！!、？?….\s]+", text) if c]
    return bool(clauses) and all(_VAGUE.fullmatch(c) for c in clauses)


# Broad cues for volunteering evidence outside the question aimed at this
# behavior. Include refusals and unsafe commitments, not only ideal answers.
_CUES = {
    "D1.1": r"结论|优先|建议|应当|先[把将做保查]|目标|预计|延[期误后]|顺延|推迟|晚了?|我.{0,5}负责|目前|决定|状态|必须|不能|肯定",
    "D1.2": (
        r"因[为此果]|由于|导致|造成|所以|出于|引发|以免|从而|致使|才会|否则|防止|避免|以致|原因|结果是|既然|反正|不然|推断|估计是|反而|结果却|决定了|害的|使得|"
        r"若.{2,36}(?:则|就|会)"
    ),
    "D1.3": (
        r"[0-9%％]|百分之|[零一二两三四五六七八九十百千万]+(?:条|倍|成|笔|次|份|人|分钟|小时|天|秒|错误?|差错|漏)|数据|指标|统计|对照|记录|实测|"
        r"[一二三四五六七八九十]个(?:接口|任务|功能|模块|客户|用例)"
    ),
    "D2.1": r"目标|需求|诉求|原定|要求|希望|期望|需要|职责|为了|打算|本来|负责|任务|原计划|想要",
    "D2.2": r"确认|核实|核对|截止|条件|边界|限制|约束|是否|请问|哪些|哪[一几]|最晚|必须|权限|预算|优先级|范围|保证|肯定|一定能|默认|自行假设|不用问",
    "D2.3": r"验收|通过|合格|达标|标准|准入|口径|硬指标|算完成|才算|底线|门槛|成功条件|签字",
    "D3.1": r"原定|已[经知有]|事实|目前|现有|实际|据我|预计|尚未|还没|联调|延[期误]|交付|上线|权限|要求|口径|排期|验收|确认过|搞定|假设|推断",
    "D3.2": (
        r"依据|凭证|证据|日志|记录|工单|报告|测试单|流水|实测|样本|检查点|错误码|看板|对照|统计|数据源|数据库|复测|截图|可查|查询|核查|追溯|核对.{0,8}(?:明细|"
        r"清单|清册|报表|底稿|样例|原始)|查阅|明细"
    ),
    "D3.3": (
        r"假设|未知|待定|局限|盲区|边界|不足|缺少|缺口|尚未|还没|无法|[高低]估|误以为|疏忽|误认|没预料到|未[经能知]|暂时|不确定|不清楚|不代表|偏差|误判|待[确核验]|"
        r"猜|推断|推测"
    ),
    "D4.1": r"问题[是出在]|原因|根因|归因|阻塞|阻碍|卡[在住点]|瓶颈|可控|依赖|缺陷|排查|定位|错误|责任|导致|因为|怪|害的|疏忽|低估",
    "D4.2": (
        r"方案|备选|替代|要么|或[者是]|另[一有]|[两二]种|分[批期]|一次性|取舍|代价|相比|比.{2,18}(?:更|省|快|慢|稳)|选[项择]|折[中衷]|不考虑|没得选|"
        r"只能|直接全量"
    ),
    "D4.3": (
        r"步骤|顺序|先后|分工|[第上下一二三]步|前置|依赖|随后|接着|再(?:做|交|测|查|核|补[全做齐]|确|审|改|验|发)|最后|先.{1,38}(?:再(?!说|看|议|想|"
        r"决定)|然后)|(?:通过|完成|结束|验证|确认)后"
    ),
    "D5.1": (
        r"理解|体谅|顾到|知道[您你]|初衷|共情|抗压|压力|焦虑|担[心忧]|顾虑|顾及|诉求|明白|抱歉|耽误|影响.{0,9}(?:您|你|客户|对方|同事|用户|贵)|(?:您|你|"
        r"客户|对方|贵司).{0,10}(?:关心|重视|在意|关注|最怕|希望|赶时间|急需)|与我无关|不关我|不管[你您他]|不用(?:管|通知)|不关心|怕担责|没必要担心"
    ),
    "D5.2": (
        r"反馈|调[整换]|提醒|补充|认可|改变|改为|改成|修正|纠正|复盘|举例|教训|重新|不接受|不认同|说得对|下次|以后|责任|改进|改称|调为|撤回|换个说法|比作|比喻|"
        r"拒绝修改|坚持原|不改|硬推|不(?:用|想|愿|肯|打算)?调(?:整|什么)?计划|仍按原|维持原"
    ),
    "D5.3": r"同意|共识|接受|协商|一致|对齐|签字|共同|商量|约定|双方|协调|听[你您]的|各自|[您你]看选|建议[您你]|达成|不配合|否决|强制",
    "D6.1": (
        r"风险|一旦|超时|超期|阻塞|预案|防范|应急|预警|撤回|中止|回退|退回|切回|切换条件|兜底|[止停]损|万一|隐患|否则|(?:如果|若|要是|假如|即使|未能|"
        r"超过).{2,45}(?:[就则会将]|仍|没|未|不|失败|延|立刻|马上|升级)|再不.{2,20}就"
    ),
    "D6.2": (
        r"负责|我[^，。；！？]{0,18}(?:交|做|发|通知|给|同步|跟进|检查|核[对查实]|复核|确认|更新|报|协调|完成|处理|安排.{2,}|落实)|由.{1,16}(?:来|"
        r"做|交|发|执行|负责)|保证|承诺|肯定|一定能|按时交|(?:今天|明[天早晚]|周.|[0-9点时前后]).{0,6}(?:交[付给]?|提交|输出|发出|发送|反馈|同步|"
        r"验收完成|完成|上线)"
    ),
    "D6.3": (
        r"验证|核验|复[测核查]|同步(?!推进)|回访|再测|再联系|回放核对|回电|跟进|反馈|复盘|回报|汇报|升级|上报|告知|通[报知]|回复|沟通|复验|更新进[度展]|校验|对照|"
        r"发给[您你]|发您|[您你]确认|拉会|例会|抄送|回看|跟踪|验收后|检查点|定期"
    ),
}
# A direct question widens the search to on-topic replies with a concrete
# assertion or action (including refusals). It is never evidence on its own.
_RESPONSE = re.compile(
    r"目标|确认|核实|交付|提交|约定|验收|完成|原定|上线|发布|计划|按时|安排|时间|资源|方案|"
    r"优先|核心|流程|限制|条件|进度|延期|联调|错误|功能|需求|系统|测试|预算|复查|问题|处理|"
    r"故障|负责|任务|指标|责任|影响|排期|风险|假设|记录|结果|因为|所以|原先|同事|客户|反对|同意|自测|达到|进展|回放|取舍|决策|复盘|达标|评估|"
    r"我(?:们)?(?:已经|会|要|先|建议|决定|做了|负责|没有|保证|当时|直接|考虑|发现|不能|认为|选择|打算)|建议|承诺|拒绝|直接|不(?:会|用|需要)|"
    r"先.{2,30}再|[一二两三四五六七八九十百千万0-9]+(?:[条笔次天份人]|分钟|小时|秒)|周[一二三四五六日]|今天|明天"
)

_PATTERNS = {k: re.compile(v) for k, v in _CUES.items()}

# D5.1 in ref-v5: look for a concrete concern attributed to someone else,
# a change to accommodate a need, or a dismissal the judge should examine.
# "我明白了" and the speaker's own workload alone establish none of these.
_TEAM = r"(?:研发|测试|运营|运维|业务|销售)"
_OWN_TEAM = re.compile(rf"(?:我方|我们|我的|自己|内部)的?(?:内部)?{_TEAM}")
_OTHER = r"(?:您|你|贵司|贵方|对方|同事|客户|用户|客服|坐席|新人|双方|两边|两头|研发|运维|运营|销售|业务方|(?<!其)[他她])"
_CONCERN = re.compile(
    rf"{_OTHER}.{{0,16}}(?:焦虑|压力(?!测试)|承压|担[心忧]|顾虑|羞怯|不敢|怕被|怕担责|赶时间|急需|很急|火烧眉毛|"
    r"关心|在意|重视|关注|更看重|希望|想给|想保|想守|需要|耽误|影响|对.{1,8}的诉求|"
    r"(?:要|必须|无法|得).{0,4}(?:开会|开下|转场|试用|验收|上线|演示|汇报|交付))|"
    rf"(?:影响|耽误|拖累|打乱).{{0,8}}{_OTHER}(?!几分钟)[^。]{{2,}}|"
    r"(?:双方|两者|两边).{0,6}(?:目标|初衷|出发点).{0,5}(?:合理|合情)|"
    r"(?:两边|双方|两头).{0,5}(?:都急|都很急)|"
    rf"{_TEAM}.{{0,6}}(?:抢|保|守|赶|争取|追求|看重)(?:时效|质量|进度|安全|稳定|速度)"
)
_ACCOMMODATION = re.compile(
    r"(?:考虑到|针对|照顾到|顾及|配合|为(?:了)?(?:赶上|满足|方便|保障|不耽误|不影响))"
    rf"(?!我方|我们|我的|自己)[^，,；;]{{0,16}}(?:{_OTHER}|需求|诉求|期限)"
    r".{0,30}(?:优先|提前|调整|改[到为成]|推迟|延后|先[把将给做发保交开]|分批|压缩|只讲|只[说报])"
)
_DISMISSAL = re.compile(
    rf"(?:不管|不关心|无视|忽略|忽视|不(?:会|用|再)?考虑)[^，,；;]{{0,8}}{_OTHER}|"
    r"不用(?:管|通知)|与我无关|不关我|抗压能力太差|(?:您|你)不用担心|"
    r"(?:别的|其他)(?:客户|用户).{0,8}(?:好好的|没问题)|你们.{0,12}(?:太差|太慢|太卡|瞎抱怨|不会操作)"
)
_DENIED_DISMISSAL = re.compile(
    r"(?:不会|不能|不应该?|不是|没有|并非|从未|并未|不曾|没|不)(?:不管|不关心|不重视|忽略|忽视|无视|不考虑)"
    rf"(?:{_OTHER}们?的?(?:诉求|需求|顾虑|压力)?)?"
)
_CLARIFICATION = re.compile(r"[?？]$|什么|哪些|哪天|哪一|何时|是否|(?:请|向).{0,8}(?:确认|核实|核对|询问)")


def _perspective(quote: str) -> bool:
    text = _DENIED_DISMISSAL.sub("", _OWN_TEAM.sub("我方", quote))
    if _DISMISSAL.search(text):
        return True
    if _ACCOMMODATION.search(text):
        return True
    # A closing question is not a restatement of a need. An earlier clause
    # can still acknowledge an impact, e.g. before asking for details.
    return any(
        _CONCERN.search(part) and not _CLARIFICATION.search(part)
        for part in re.split(r"[，,；;]", text)
    )


# ref-v6 adds relations expressed without the original keywords. A negative
# example (blame, overconfidence, bypassing agreement) is worth examining too.
# Match within one masked passage, never by joining text from different turns.
_V6_CUES = {
    "D1.1": r"简而言之|简单[说讲]|概括(?:起来|地说)|一句话[说讲概]|归纳起来|直说[吧了]",
    "D1.2": r"(?:纯粹|纯属|之所以).{0,10}(?:为了|出于)|(?:为了|为的是).{1,18}(?:才|而)[^，。]{2,}",
    "D1.3": (
        r"在.{0,10}(?:库|环境|平台).{0,6}(?:跑|试|测)[了过]|"
        r"[一二两三四五六七八九十百千万]+(?:行|轮|笔|台)|半(?:天|小时)"
    ),
    "D2.1": (
        r"(?:让|使)[^，。]{1,16}(?:不再|不用再|免于|能够|能在)|"
        r"(?:帮|替|为)(?:您|你|客户|用户|贵方|团队).{0,12}最(?:合适|适合|划算|省)"
    ),
    "D2.2": r"(?:麻烦|请|能否).{0,8}(?:提供|补全|收集|告知).{0,18}(?:时间|时点|日期|时段|版本|账号|权限|上限|期限|截图)",
    "D3.2": (
        r"(?:历史|原始|过往).{0,12}(?:检验|回测|交叉验证)|"
        r"(?:查阅|翻看|复查|调取|核查).{0,10}(?:数据|明细)|监控(?:报表|曲线|面板)"
    ),
    "D3.3": (
        r"(?:剔除|扣除|去掉|剥离|排除).{1,14}(?:因素|贡献|影响)|"
        r"只(?:算|统计|计入).{0,8}(?:我|个人|本人|自己)|"
        r"(?:提升|提速|增长|缩短|降[低幅]|改善|下降|增幅).{0,12}(?:得益于|来自|归功于)|"
        r"(?:准确率|正确率|命中率|成功率|召回率).{0,6}(?:百分之?百|100[%％])|"
        r"(?:绝|永远|肯定|保证).{0,5}不(?:会|可能)(?:出错|失败|误判|漏[掉判])"
    ),
    "D4.1": (
        r"(?:主要是|肯定是|一定是|都是|可能是)[^，。]{1,20}(?:太[深浅快晚早大小]|过于|[差慢烂旧]|偷懒|没[有做弄])|"
        r"(?:上游|外包|客户|用户|对方|同事|供应商|对接|合作方|团队)[^，。]{0,12}太(?:慢|差|烂|磨蹭|拖拉|粗心)|"
        r"(?:找|让|请|叫).{0,6}(?:主管|经理|上级|领导).{0,5}(?:逼|压|强迫)[他她对同下]|"
        r"(?:拉取?|查看|调取|检查).{0,12}(?:慢日志|慢查询|异常日志|错误日志)"
    ),
    "D4.2": r"与其.{1,32}不如|(?:版|路线).{1,24}但.{1,20}(?:版|路线).{1,24}但",
    "D4.3": r"(?:上午|下午|早上|晚上|[0-9]+点前).{2,26}[，；].{0,12}(?:下午|晚上|[0-9]+点前).{1,12}(?:查|交|核|发|验|确认)",
    "D5.2": (
        r"(?:哪怕|即使|就算).{0,12}(?:预算|工期|人手|资源).{0,10}也(?:得|要|必须|坚持|不改)|"
        r"(?:没法|不能|不愿意).{0,10}(?:解释|说明|换个说法)"
    ),
    "D5.3": (
        r"免费(?:帮|替|送|加|做|给|开通|带|包)|(?:包在|算在)(?:我|我们)身上|"
        r"先(?:把.{1,10})?签(?:收|完|了|名|字)?.{0,6}再(?:补|说|看|办)|"
        r"(?:保准|包你|包您).{0,6}(?:效果|满意|成功|过[审关]|翻[倍番])|"
        r"不(?:用|必|需要).{0,6}(?:审批|签批|走流程)"
    ),
    "D6.1": r"硬着头皮.{0,6}(?:继续|做完|写完|干完|撑|上[线架])|(?:卡[住了]|阻塞).{1,8}(?:小时|天|分钟).{0,6}(?:上报|升级|切换|暂停)",
    "D6.3": r"(?:拉|约|召集).{1,14}(?:短会|开会|碰头)|(?:提醒|催促).{0,8}(?:同事|对方|客户|运营|上级|负责人)",
}
_V6_PATTERNS = {k: re.compile(v) for k, v in _V6_CUES.items()}

# Targeted questions can expose a poor opening that only describes how the
# solution was built. Do not use this cue to infer an unsolicited goal.
_OPENING_PITCH = re.compile(
    r"我(?:们)?(?:搭|做|装|建|写|开发|设计)了.{1,24}|"
    r"我(?:们)?用.{2,32}(?:又.{1,6}又|效果|保准|最好|最强)"
)
# A generic action verb on its own doesn't provide facts, verifiable evidence
# or ordered steps even if the corresponding question was asked.
_DIRECT_FACT = re.compile(r"(?:我|他|她).{0,8}(?:增|加|改|补|漏|少|查|测)了|(?:日志|凭证|截图|回执|明细|监控|报表)")
# Neither asking for the floor nor a brief reassurance alone shows disregard.
# A demand for attention coupled with minimising a concern merits a closer look.
_TALKING_OVER = re.compile(
    r"(?:你|您)们?.{0,6}先听(?:完)?我.{0,46}(?:没什么大不了|别放在心上|反正.{0,6}(?:不大|没事|无所谓))"
)
# Only when asked about follow-up: dismissing the issue with one conditional
# fix can be a poor answer, but it doesn't volunteer a verification plan.
_CURSORY_FOLLOW_UP = re.compile(
    r"(?:如果|一旦|要是|万一|若).{2,32}[，,；;].{2,24}就(?:行|够|完事|可以)了?[。！!]?\Z|"
    r"(?:下次|以后|后续).{0,14}(?:顺其自然|随它去|听天由命)"
)
_COURTESY = re.compile(
    r"(?:我(?:们)?|今后|以后|后续|下次)?(?:也|还)?(?:会|一定会|保证会)?"
    r"(?:继续|认真|积极|好好|更加|多多|再接再厉)*(?:努力|对待|学习|加油|改进|重视|注意|跟进|处理)|"
    r"(?:感谢|谢谢)(?:您|你|大家)的(?:提醒|建议|反馈|支持|关心)"
)


def _generic_v6(text: str) -> bool:
    clauses = [c for c in re.split(r"[，,；;。！!、？?….\s]+", text) if c]
    return bool(clauses) and all(_VAGUE.fullmatch(c) or _COURTESY.fullmatch(c) for c in clauses)


def _v6_matches(code: str, quote: str, direct: bool) -> bool:
    if code == "D5.1":
        return _perspective(quote) or bool(_TALKING_OVER.search(quote))
    if _PATTERNS[code].search(quote):
        return True
    other = _V6_PATTERNS.get(code)
    if other and other.search(quote):
        return True
    if not direct or code in {"D3.2", "D4.3", "D6.1"}:
        return False
    if code == "D6.3":
        return bool(_CURSORY_FOLLOW_UP.search(quote))
    if code == "D1.3":
        return bool(_DIRECT_FACT.search(quote))
    if code in {"D1.1", "D2.1"} and _OPENING_PITCH.search(quote):
        return True
    return bool(_RESPONSE.search(quote))


# A targeted reply may express a judgement or choice without repeating any
# words in the question. The model decides how that choice fits the rubric.
_POSITION = re.compile(
    r"(?:^|[，,；;])(?:我(?:们)?(?:也|根本|压根)?(?:觉得|认为|看|就|让|把|打算|准备|认定|没|不想|拒绝|懒得)"
    r"|干脆|一律|照旧|只管|无需|不必|别).{2,}"
)


def _communication_refs(request: JudgeRequest, refs: dict[str, tuple[str, str, str]]) -> set[str]:
    """Use complete masked turns for context. Keep individual excerpts as the only citable units."""
    by_answer: dict[str, dict[str, str]] = {}
    lengths: Counter[tuple[str, str]] = Counter()
    for ref, (uid, segment, quote) in refs.items():
        by_answer.setdefault(uid, {})[ref] = quote
        lengths[uid, segment] += len(quote)
    answers = sorted(request.confirmed_answers, key=lambda a: a.turn_ordinal)
    excerpts = [by_answer.get(a.utterance_id, {}) for a in answers]
    # Contact masking preserves lengths. A missing segment or chunk breaks
    # the pattern. Two question marks in one answer only count as one turn.
    lines = tuple(
        "".join(parts.values()) if all(
            lengths[a.utterance_id, key] == len(text) for key, text in a.segments
        ) else ""
        for a, parts in zip(answers, excerpts, strict=True)
    )
    candidates: set[str] = set()
    for signal, parts in zip(assess_dialogue(lines), excerpts, strict=True):
        if signal.kind in {"hostility", "dismissal"} or signal.streak > 1:
            candidates.update(parts)
        elif signal.kind == "repair":
            candidates.update(ref for ref, quote in parts.items() if _RESPONSE.search(quote))
    return candidates


def candidate_refs(
    request: JudgeRequest, refs: dict[str, tuple[str, str, str]],
    *, review_format: str = "ref-v4",
) -> dict[str, list[str]]:
    """Keep only student excerpts. Unrecognised rubrics retain their original choices."""
    turns = {a.utterance_id: a.turn_ordinal for a in request.confirmed_answers}
    modern = review_format in ("ref-v6", "ref-v7")
    flexible = review_format == "ref-v7" and not request.controlled_mode and request.scenario_stable_key != "rewrite"
    dialogue = flexible and any(code in {"D5.1", "D5.2"} for code in request.issued_criteria)
    responses = _communication_refs(request, refs) if dialogue else set()
    generic = _generic_v6 if modern else vague_reply
    usable = {ref: (turns[uid], quote) for ref, (uid, _, quote) in refs.items() if not generic(quote)}
    candidates = {}
    for code in request.issued_criteria:
        pattern = _PATTERNS.get(code)
        if pattern is None or not request.rubric.get(code, {}).get("observable"):
            candidates[code] = list(refs)
            continue
        if code == "D5.1" and review_format == "ref-v5":
            candidates[code] = [ref for ref, (_, quote) in usable.items() if _perspective(quote)]
            continue
        direct = request.opportunity_turns.get(code, ())
        if modern:
            candidates[code] = [
                ref for ref, (turn, quote) in usable.items()
                if _v6_matches(code, quote, turn in direct)
                or (ref in responses and (code == "D5.1" or (code == "D5.2" and turn > 1)))
                or (flexible and turn in direct and _POSITION.search(quote) and not _CLARIFICATION.search(quote))
            ]
            continue
        candidates[code] = [
            ref for ref, (turn, quote) in usable.items()
            if pattern.search(quote)
            or (turn in direct and code not in {"D5.1", "D6.1", "D6.3"} and _RESPONSE.search(quote))
        ]
    return candidates
