"""普通练习的接话重点，只从题库已选中的问题和可见作答提取，不参与评审。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from career_sim.providers.base import ActorRequest
from career_sim.providers.stance import needs_thinking_time

# 只在同一轮已带有完整预审披露时，省去追问里重复的背景。三项须全部匹配，
# 以免题包沿用旧键但更新了事实或考点时，误删新的条件。
_AFTER_DISCLOSURE = {
    (
        "probe.req.acceptance",
        "实话实说，其实销售部和运营部对同一批核心指标的口径要求并不一样，还没统一过。",
        "其实这事有点麻烦，我们内部不同部门要求并不一样。你们拿什么区分口头想要的「一目了然」和正式签字的验收标准？",
    ): "我说的「一目了然」只是个想法，真要签字，你们打算怎么定验收标准？",
    (
        "probe.chg.facts",
        "合同预算和本月上线日期都不能加，必须在这个固定框架里取舍。",
        "直接给你交底吧，合同预算和本月上线日期都不能加，必须在这个框里取舍。你拿什么已有工作量和排期依据来跟我谈怎么取舍？",
    ): "你手里有哪些工作量和排期数据，能帮我判断该先保哪一项？",
    (
        "probe.fb.repro",
        "其实客服只反馈「下午经常卡顿」，还没有提供报错截图、操作界面或精确发生时间点。",
        "不瞒你说，客服也只是口头反馈下午经常卡顿，还没截报错图或记时间。你具体需要我们补哪几条可核对的线索？",
    ): "你具体需要我们补哪几条可核对的线索？",
    (
        "probe.tech.limits",
        "方案一上线快但准确率上限约 85%，方案二更稳但成本翻倍且需多三周，我们不能把其中任何一套说成既快又便宜还百分百准。",
        "我听说方案一上线快但准确率上限也就 85% 左右，方案二更稳但成本翻倍还要多三周。这些局限你能不能实话实说，有实测数据支持吗？",
    ): "两套方案各有什么局限，你能拿实测数据给我讲明白吗？",
    (
        "probe.acc.facts",
        "实话讲内部有点矛盾：业务组口头说「能用就行」，但信息安全组明确要求必须补齐操作审计日志才能签字。",
        "其实业务组口头说「能用就行」，但信息安全组要求补齐审计日志才能签字。面对两头打架，你先核对哪些既定合同和可查记录？",
    ): "要判断哪条要求算数，你会先核对哪些合同条款和记录？",
    (
        "probe.intern.boundary",
        "其实这个项目团队共5人，而且指标统计口径曾统一调整过，请把个人产出和团队成果拆开说明。",
        "其实我了解过类似五人小组的项目，指标口径也常在中期统一调整过。请划清哪些改动是你亲自写的，哪些指标来自全组或口径调整？",
    ): "哪些改动是你亲自写的，哪些指标变化要算在全组或口径调整上？",
    (
        "probe.delay.cause",
        "当时上下游接口也晚了半天，我想听你自身可控的失误环节和判断盲区，而不是只谈外部拖累。",
        "我听说类似场景里上下游接口晚了半天很常见，但我更想听你自己可控的失误环节和当时估算上的判断盲区是什么。",
    ): "就拿当时的工期估算来说，你的盲区具体在哪儿？",
    (
        "probe.proj.choice",
        "面试组里有一位非技术背景的业务负责人，请确保他能听懂业务价值和方案边界，不要只丢技术名词。",
        "我们这组里有一位非技术背景的业务负责人，请让他听懂：当时你们在两个候选方案里为什么选了现在这套，放弃了什么代价？",
    ): "你们当时考虑过别的方案吗？为什么选了这套，又放弃了什么？",
    (
        "probe.conflict.criteria",
        "当时上线窗口只剩三天，双方方案各有利弊、没有完美解，你们怎么靠依据拍板而不是陷入争吵？",
        "如果上线窗口只剩三天且各有利弊，你们当时是用什么客观事实和可核对指标来判断先走哪一条，而不是靠谁嗓门大？",
    ): "具体说说，哪些客观事实和可核对的指标左右了当时的决定？",
    (
        "probe.prio.assumptions",
        "当前只能先补问最关键的两条信息，其余未知条件必须显式列出假设并保证首步行动可逆。",
        "现在规定只能先问最关键的两条信息，剩下条件都还不知道。你打算怎么把假设摆在明面上，靠什么去验证这些假设？",
    ): "你会列出哪些假设，准备用什么办法逐一验证？",
    (
        "probe.counter.reconcile",
        "复核发现新用户子集留存反而下降了 8%，并非全量提升。请结合这个反例修正原结论并说明验证思路。",
        "可我们后来复核分群数据发现并非全量提升，你会如何拿原有实验日志核对，目前还缺哪块证据解释这个反例？",
    ): "你会怎么核对原有实验日志，还缺什么证据才能解释这个反例？",
    (
        "probe.res.facts",
        "两位同学的硬依赖都在同一位后端主力张工身上，他本周有效工时最多只够先保一条主线。",
        "实话告诉你，两条线的硬依赖都在同一位后端主力张工身上，本周工时最多够先保一条主线。面对这个事实和现有工时表，你怎么排才不算自欺欺人？",
    ): "照现有工时表，你打算怎么排，才真能做得完？",
    (
        "probe.rep.verify",
        "今天汇报会上我需要决定是否追加联调人力或缩减非核心范围，请把状态证据拆清再提决策请求。",
        "我今天会上必须决定要不要追加联调人力或缩减非核心范围。请你把「已验证完成」「代码写完但待测」和「阻塞项」严格拆开，每类给一条可核查记录。",
    ): "「已验证完成」「代码写完但待测」和「阻塞项」，每类能给我一条可核查的记录吗？",
    (
        "probe.hand.unknowns",
        "原负责人已离岗，只留下半份配置清单，测试账号和对外接口权责归属目前都不明确。",
        "其实原负责人只留下半份配置清单，测试账号和接口权责归属都不清楚。哪些算已知可核对资产，哪些必须标为未知缺口？",
    ): "交接时，哪些资产能核对，哪些缺口得先标成未知？",
    (
        "probe.ment.boundary",
        "按目前进度，周五节点大概率完不成，但小李担心被批评所以不敢如实同步延期风险。",
        "实话讲按目前进度周五节点大概率完不成，小李是怕被批评才不敢在站会上如实同步。你向上汇报时怎么处理这个事实边界，不会帮他遮掩吧？",
    ): "你向上汇报时，会怎么把已确认的事实和延期风险都讲清楚？",
    (
        "probe.data.stoploss",
        "灰度首周核心转化不升反降 3%，而且样本量集中在夜间单渠道，并非全天候均匀流量。",
        "复核数据看到灰度首周核心转化不升反降 3%，不过样本量集中在夜间单渠道。面对这组情况，停损触发条件怎么设，验收达标线该看什么？",
    ): "什么情况下该停损，验收达标线又该怎么定？",
    (
        "probe.xteam.facts",
        "具体分歧是：研发按单接口可用作为交付标准，测试则按全链路压测达标作为放行标准，双方都卡在这个周五发版节点上。",
        "其实研发是按接口跑通算交付，测试则要求全链路压测达标才能放行，两边都卡在周五节点。你不站队的情况下，先核对哪些既定发布门禁和实测数据？",
    ): "先不站队，你会核对哪些既定发布门禁和实测数据？",
}


_BATCH = re.compile(r"(?:跑批|批处理)(?:的)?效率")
_FASTER = re.compile(r"(?:优化|提升|提高|改善)(?:了|过)?(?:跑批|批处理)(?:的)?效率"
                     r"|(?:跑批|批处理)(?:的)?效率.{0,5}(?:提升|提高|改善|优化)")
_QUERY = re.compile(r"查询(?:的)?(?:耗时|时间|时长)")
_RATE = re.compile(r"(?:[一二两三四五六七八九十\d]+成半?|\d+(?:\.\d+)?%)")
_THIRTY = re.compile(r"查询(?:的)?(?:耗时|时间|时长)(?:实际|确实|已经|已|只)?"
                     r"(?:降低?|下降|缩短|减少)了?(?:三成(?!半|[一二三四五六七八九])|30%)")
_HEARSAY = re.compile(
    r"""[“”「」『』"'‘’]|(?:同事|领导|经理|主管|导师|师兄|别人|他|她|有人)(?:刚才|之前|当时)?"""
    r"(?:说|表示|声称|提到|认为|告诉|反馈)|听说|据说|转述|引用"
)
_UNCONFIRMED = re.compile(r"如果|假如|假设|要是|目标|计划|打算|预计|希望|能否|是否|可能|尚待|不确定|没确认|待核实|\?|吗$")
_REVISE = re.compile(r"说(?:错|反)|记错|口误|报错了|收回|撤回|更正|纠正|改口|改[为成]|应为|不对|有误|作废")
_RETRACT = re.compile(r"(?:我)?(?:收回|撤回)(?:刚才|之前|前面)?(?:的)?(?:那(?:一?句)?话|说法|结论|数据|这句话|全部)?$")
_DENY = re.compile(r"没|不|未|并非|无变化|持平|反而|作废|有误|说错|口误|收回|撤回|是错的")
_CHECK_AGAIN = re.compile(r"(?:现在|后来|这次).{0,12}(?:还|仍|为准|不同|不一致)|到底以|哪个为准|哪[个种]说法")
_ABBREVIATION = re.compile(r"(?<![A-Za-z])[A-Z]{2,8}(?![A-Za-z])")


def _current_facts(answers: tuple[str, ...]) -> tuple[bool | None, bool | None, bool, set[str]]:
    """按发生顺序更新，不能先过滤掉否定句再查旧肯定。None 表示未确认，False 表示已否认。"""
    batch = query = None
    adjusted = False
    acronyms: set[str] = set()
    for answer in answers[-8:]:
        normalized = unicodedata.normalize("NFKC", answer).replace(" ", "")
        for sentence in re.split(r"[。;!\n]", normalized):
            revised = _REVISE.search(sentence)
            relayed = _HEARSAY.search(sentence) or re.search(r"(?:你们?|您)(?:刚才|之前|当时)?(?:说|提到)", sentence)
            if not sentence:
                continue
            if _UNCONFIRMED.search(sentence) or (relayed and not revised):
                # 重新说明只是预期或转述时，不再保留先前的肯定归因。
                if re.search(r"(?:只|原来|其实|那)?是(?:目标|计划|预期|转述|同事说)|没确认|待核实", sentence):
                    if _BATCH.search(sentence) and batch:
                        batch = None
                    if _QUERY.search(sentence) and query:
                        query = None
                continue
            if (revised and not _RATE.search(sentence) and not _BATCH.search(sentence)
                    and not _QUERY.search(sentence) and "口径" not in sentence and not _ABBREVIATION.search(sentence)):
                # 泛泛的更正只取消归因。明确撤回才视作否认。
                withdrawn = False if _RETRACT.fullmatch(sentence) else None
                if batch:
                    batch = withdrawn
                if query:
                    query = withdrawn
                adjusted = False
                acronyms.clear()
            for clause in re.split(r"[,:]|(?=而是)", sentence):
                denied = bool(_DENY.search(clause) or relayed)
                disowns_work = re.search(r"不是我|并非我|没(?:有)?参与|不负责|我没(?:有)?负责", clause)
                if _BATCH.search(clause):
                    if disowns_work:
                        batch = None
                    elif denied or re.search(r"下降|降低|变差", clause):
                        batch = False
                    elif _FASTER.search(clause):
                        batch = True
                if _QUERY.search(clause):
                    if disowns_work:
                        query = None
                    elif denied or re.search(r"增加|上升|变慢", clause):
                        query = False
                    elif _THIRTY.search(clause):
                        query = True
                    elif _RATE.search(clause) or revised:
                        query = False
                elif (query and _RATE.search(clause) and not _BATCH.search(clause)
                      and (revised or re.search(r"实际|其实|只降|不是|而是|应为", clause))):
                    query = False
                if re.fullmatch(r"(?:我)?(?:刚才)?(?:说错了|口误|撤回|收回|不对)", clause):
                    if _BATCH.search(sentence) and batch:
                        batch = False
                    if _QUERY.search(sentence) and query:
                        query = False
                if "口径" in clause and re.search(r"调整|变更|变化|没变|不变", clause):
                    adjusted = not denied
                names = _ABBREVIATION.findall(clause)
                if denied:
                    acronyms.difference_update(names)
                else:
                    acronyms.update(names)
    return batch, query, adjusted, acronyms


def contradicts_revision(answers: tuple[str, ...], reply: str) -> bool:
    """仅拒绝重新断言已被明确否认的成果，保留引用、核对和更正。"""
    if not answers or not re.search(r"跑批|批处理|查询", reply):
        return False
    batch, query, _, _ = _current_facts(answers)
    if batch is not False and query is not False:
        return False
    for sentence in re.split(r"[。;!\n]", unicodedata.normalize("NFKC", reply).replace(" ", "")):
        if _HEARSAY.search(sentence) or _REVISE.search(sentence):
            continue
        if "?" in sentence and _CHECK_AGAIN.search(sentence):
            continue
        for clause in sentence.split(","):
            if _DENY.search(clause) or _UNCONFIRMED.search(clause):
                continue
            if (batch is False and _FASTER.search(clause)) or (query is False and _THIRTY.search(clause)):
                return True
    return False


def grounded_question(
    key: str | None, text: str, answers: tuple[str, ...], *, disclosure: str | None = None,
    allowed_facts: tuple[str, ...] = (),
) -> str:
    """仅处理已知题文中的重复与归因，不能拿题干、角色已披露信息当学生自述。"""
    if key and disclosure:
        reduced = _AFTER_DISCLOSURE.get((key, disclosure, text))
        if reduced:
            return reduced
    # 某些开场追问本身带有推断。把未确认的结论改成核实，保留本题要问的事。
    if len(answers) == 1 and not disclosure:
        answer = answers[0].strip()
        if (key == "probe.req.restate"
                and text == "好，那按你目前的了解，我们要做这个看板究竟先帮谁解决什么问题？有哪些信息必须现在定下来不能靠猜？"
                and "客户想在下个月新加一个给管理层看的经营数据看板。" in allowed_facts):
            if re.fullmatch(r"(?:请问)?(?:这个看板|看板)?(?:主要)?(?:是)?(?:给)?谁(?:来)?看(?:的|呢|啊)?[？?。]*", answer):
                return "给管理层看，下个月就要用。要弄清他们最想解决什么问题，你还需要我确认哪些信息？"
            return "这个看板首先要帮谁解决什么问题？哪些信息得由我来确认？"
        if key == "probe.chg.conclusion" and text.startswith("你的意思是加这个自定义导出就会拖慢原定交付吗？"):
            return "加上自定义导出，会不会影响原定交付？还得先核实哪些范围和时间限制？"
        if key == "probe.acc.summary" and text.startswith("你的意思是还不能直接签字？"):
            return "周五到底能不能签，要先核实哪些审批条件？"
        if key == "probe.tech.plain" and text.startswith("请别讲算法名词，"):
            return "赶着上线又不想出错，按我们的业务目标，你觉得哪一点最难保证？"
        if key == "probe.rep.conclusion" and text.startswith("先给我一句总判断："):
            status = re.match(r"^(?:目前|现在|我认为|我判断)?(?:应该是|算是|是)?([黄红绿]灯)[。，,！!]", answer)
            if status:
                return f"{status[1]}我听到了，最影响我今天做决定的那件事是什么？"
        if key == "probe.intern.summary" and text.startswith("请先用一句话给结论：") and needs_thinking_time(answer):
            return "就拿一个具体问题来说，哪一步是你亲手做的，其他人接了哪一段？"
        if key == "probe.proj.layman" and text.startswith("先别急着讲架构名词，"):
            if re.search(r"消息队列|幂等|缓存|置信度|NLP|异步|技术栈", answer):
                return "先放下技术细节，能拿业务同事每天遇到的一件麻烦，讲讲改造前后的区别吗？"
            return "能举个具体例子，说说用上这个项目以后，业务同事的工作有什么变化吗？"
        if key == "probe.store.target" and text.startswith("店长说") and re.search(r"几台|多少台|能用什么设备", answer):
            # 只接住已经提出的练法。设备数和排班要等后面的正式披露。
            plan = unicodedata.normalize("NFKC", answer).partition("。")[0]
            if (not _STORE_UNCERTAIN.search(plan) and not re.search(r"[“”「」]|(?:同事|他|她)说", plan)
                    and re.search(r"(?<![十百\d])[四4][个位名]?(?:人|新人|新?店员)(?:各|分别).{0,10}模拟单", plan)):
                return "设备数我还没确认。四个人各做一张模拟单，做到哪一步才算能独立收货？"
            if re.search(r"离岗|排班|脱岗|换班", answer):
                return "设备和排班我都得再确认。先说说看，练完以后每位新人要能独立做什么？"
            return "能用几台我现在还没把握。练完以后，每位新人要能独立做什么？"
        if key == "probe.kiosk.inference" and text.startswith("有人据此断定机器难用。") and "预约" in answer:
            return "如果排队的人里有来取预约书的，光凭队伍长短能说机器难用吗？为什么？"
    if key == "probe.counter.adapt" and text == "面对这个反例，你原先「改版全量有效」的结论应该怎么修正，免得误导下一步全量放量？":
        return "看到这个反例，你会怎么修正原先的结论？接下来的放量建议有什么变化？"
    # 题干给的是项目背景。对账脚本、性能瓶颈及分片方案未必是本人的工作。
    if key == "probe.intern.cause" and text.startswith("当时对账慢的根因里，"):
        return "就你遇到的这个问题，怎么区分上游原因和自己能处理的部分？"
    if key == "probe.intern.verify" and text.startswith("大促单量翻倍时你这套批量分片"):
        return "如果大促单量翻倍，你会在什么情况下启动降级或复核？"
    if key not in {"probe.intern.criteria", "probe.intern.evidence", "probe.intern.adjust", "probe.proj.followup"}:
        return text
    batch, query, adjusted, acronyms = _current_facts(answers)
    if key == "probe.intern.criteria" and text.startswith("你刚才提到优化了跑批效率，"):
        return text if batch else text.removeprefix("你刚才提到优化了跑批效率，")
    if key == "probe.intern.evidence" and text.startswith("你说查询耗时降了三成，"):
        return text if query else text.removeprefix("你说查询耗时降了三成，")
    if key == "probe.intern.adjust" and text.startswith("既然刚才说到口径调整过，"):
        if adjusted:
            return text.replace("你自己负责的脚本部分", "你实际负责的工作")
        return "如果统计口径变了，你会怎样说明它对你负责的那部分结果有什么影响？"
    if key == "probe.proj.followup" and text.startswith("刚才那几个英文缩写业务同学还是有点晕，") and len(acronyms) < 2:
        return text.replace("刚才那几个英文缩写业务同学还是有点晕，", "为了让业务同学听懂，", 1)
    return text


@dataclass(frozen=True)
class FollowUp:
    focus: str
    bridge: str
    # 对应本次发给角色的 confirmedAnswers，从 1 开始，不是数据库序号。
    answer_numbers: tuple[int, ...]


_WHEN_ASKED = re.compile(r"何时|几时|几点|时间|最晚|什么时候|期限|截止|节点|多久")
_WEEKDAY = re.compile(r"(?:周|星期)[一二三四五六日天]")
_EVENT = re.compile(r"交付|提交|上线|验收|同步|回复|反馈|复核|排查|完成|更新|跟进|发送|交接")
_NONCOMMITMENT = re.compile(r"如果|假如|倘若|一旦|可能|预计|假设|原定|之前|改到|改为|调整|待确认|不|未|取消|能否|是否")
_SOURCE = re.compile(r"日志|工单|截图|报告|报表|台账|记录|清单|监控|编号|样本")

_STORE_FOUR = re.compile(r"(?<![\d一二两三四五六七八九十百千])[4四][位名个]?(?:新?店员|新人)")
_STORE_ONE_MACHINE = re.compile(r"(?:只有|仅有?)[1一]台训练机")
_STORE_TEN_MIN = re.compile(r"(?:只给|只有|仅有?|限[定用]?|(?:压缩|缩短|缩)[为到]?)(?:10|十)分钟")
_STORE_MACHINE = r"(?:上机|(?:在|使用|用|操作)?训练机上?|独立操作|实操)"
_STORE_THREE_MIN = re.compile(
    r"(?:每(?:个人|人|(?:位|名)(?:新?店员|新人)?|个(?:新?店员|新人))"
    r"|(?:[4四][位名个]?(?:新?店员|新人|人)|大家|全员|新人|店员)(?:各自?|分别))"
    rf"(?:{_STORE_MACHINE}|轮流|依次|逐一|分别|独立|独自|单独|亲手|操作|练习?|试用?|做|用|给|留|安排|分配|预留|占|花){{0,6}}"
    rf"[3三]分钟(?:的时间|的?{_STORE_MACHINE}(?:练习|操作)?)?(?=$|,)"
)
_STORE_MACHINE_USE = re.compile(_STORE_MACHINE)
_STORE_PRECEDING_USE = re.compile(r"(?:上机|(?:使用|用|操作)训练机|独立操作|实操)[,:]?$")
_STORE_FOLLOWING_USE = re.compile(r",(?:[4四][位名个]?(?:新人|人))?(?:轮流|依次|逐一)上机(?=$|,)")
_STORE_UNCERTAIN = re.compile(
    r"\?|吗$|呢$|能否|是否|可否|行不行|可不可以|(?:可以|行|好|成|能|对)(?:吗|么)|"
    r"如果|假如|假设|假定|若|要是|万一|一旦|除非|比如|例如|待确认|不确定|可能|也许|或许|"
    r"没法|无法|不能|不可|不会|不应|不要|不用|不必|不打算|不准备|不计划|不想|不考虑|不采用|不按|不给|不留|"
    r"不让|不安排|不选|不再|不是|并非|没(?:有|必要|安排|让|给)|(?<!分)别(?:安排|排|按|用|给|留|每人|让|这么|这样)|勿|避免|"
    r"取消|删掉|放弃|不行|不够|超时|超了|来不及|排不下|放不下|行不通|太长|太多|超支|超出|压缩掉|去掉|"
    r"原计划|原定|原先|原本|原来|本来|之前|此前|早先|起初|最初|刚才|上一版|旧方案|"
    r"不超过|最多|至多|不到|少于|低于|小于|以内|以下|封顶|上限|控制(?:在|到)|大约|大概|约|左右|"
    r"(?:把|将|从).{0,8}(?:3|三)分钟.{0,6}(?:改|缩|压|调|减|降)|"
    r"有人(?:说|提议|建议)|别人(?:说|提议)|店长说"
)
_STORE_HARD_CORRECTION = re.compile(r"更正|纠正|说错|口误|改口|举例|只是例子")
_STORE_LATER_OVERRIDE = re.compile(
    r"不是|是说|(?:每人|每个人|各)[^,。;!]{0,8}(?:[12一两二](?:\.\d+)?|半)分钟|"
    r"(?:含|其中|包括).{0,8}(?:分钟|观摩|演示)|"
    r"改为|改成|改按|改用|改排|改定|换[成按为]|调整(?:为|成|到)|缩短(?:为|成|到)|压缩(?:为|成|到)|"
    r"降为|降到|缩到|减(?:为|到|成)|现在(?:按|用|改|是|每人|[12一两二])|"
    r"(?:只能|其实|实际上?|还是|但|但是|不过|可是|然而).{0,10}(?:[12一两二](?:\.\d+)?|半)分钟|"
    r"(?:[12一两二](?:\.\d+)?|半)分钟(?:就够|就行|就好|即可|足够|吧)|"
    r"(?:只能|其实|实际上?|最终|最后)(?:还是|改|按|定|只|给|留|排|用|是|每人|每个人|每位|每名|各)|"
    r"算了|不对|错了|取消|删掉|放弃|不打算|不准备|(?<!分)别(?:安排|排|按|用|给|留|每人|让)|"
    r"没法|无法|不能|不可|不会|不行|不够|超时|超了|来不及|排不下|放不下|行不通"
)
_STORE_NON_EXCLUSIVE = re.compile(
    r"同时|一起|并行|同步练|分组|分[两二2]组|两两|结对|两台|多台|手机|电脑|"
    r"纸上|纸面|书面|口头|不上机|不用训练机|"
    r"(?:[01235-9零一二两三五六七八九十]|[\d零一二两三四五六七八九十]{2,4})[位名个]?(?:新?店员|新人|人)|"
    r"(?:先练|只练|只有|仅|先安排|只安排)[123一二两三][位名个]|"
    r"(?:只|仅)(?:安排|让|派)(?![4四]|每|所有|全部|全体).{1,8}上机|"
    r"只(?:让|派|练|安排|上机|留|有)(?:部分|少数|一半|半数|个别|几(?:位|名|个)?(?:新?店员|新人|人))|"
    r"部分(?:人|新人|店员)|少数(?:人|新人|店员)|先让[123一二两三]|一半|半数|"
    r"其余.{0,4}(?:看|观摩|补练|下次|不练)|剩下.{0,4}(?:看|观摩|补练|下次|不练)"
)

_INTERN_TEAM = re.compile(
    r"(?:我们(?:的?(?:小组|团队|组)|几个|大家)?|团队|全组|小组)(?:一起|共同|已经|已|最终|成功){0,3}"
)
_INTERN_OUTCOME = re.compile(
    r"(?:(?:完成|做好|做完)了?|(?:实现|开发|改造|优化|重构|搭建|上线|交付|落地|解决|推进|做|编写|设计|研发|提升|提高|降低|减少|缩短|提速)了)"
    r".{0,12}(?:改造|优化|重构|开发|任务|系统|脚本|模块|服务|功能|接口|项目|流程|工具|对账|查询|核对|跑批|耗时|时长|性能|效率|延迟|差错率|错误率|成本|吞吐|上线|交付|%|成|倍)"
    r"|(?:把|将).{1,12}(?:降|降低|减少|缩短|提升|提高|优化|压缩|提速|改造|重构|解决|完成)(?:了|到|至|(?=[\d一二两三四五六七八九十]))"
    r"|对.{1,12}进行了(?:改造|优化|重构)"
)
_INTERN_PERSONAL = re.compile(
    r"(?:我(?!们)|本人|个人|自己)"
    r"(?:在[^,。;!?\n]{0,6})?(?:主要|独立|单独|亲自|独自|自己|本人|个人|具体|专门|只|仅|偏重|重点|来){0,2}"
    r"(?:负责|承担|主导|做|写|开发|编写|实现|优化|改造|重构|测试|验收|核对|排查|修复|维护|搭建|设计|处理|完成|跟进|梳理|参与)"
    r"|(?:由|归|交给|分给)我(?!们)"
    r"|我(?:是|担任)[^,。;!?]{0,8}(?:负责人|开发|测试|设计|主力)"
    r"|我的(?:分工|职责|工作|部分|任务|模块|贡献|角色)"
)
_INTERN_OTHER_SPLIT = re.compile(
    r"(?:另一组|其他组|别的组|兄弟团队|其他团队|别的团队|外部团队|对方团队|"
    r"其余(?:同事|同学|人|成员|几人|几位)|其他(?:同事|同学|人|成员)|同事|队友|组员|上游|下游|测试组|前端|后端同学|别人)"
    r".{0,4}(?:负责|承担|主导|独立|开发|编写|测试|验收|处理|维护|完成|做)"
    r"|是(?:同事|队友|组员|别人|另一组|其他组|其他团队)"
)
_INTERN_NON_FACT = re.compile(
    r"\?|[吗呢](?:$|[,。;!\n])|能否|是否|可否|"
    r"如果|假如|假设|假定|倘若|若是|若能|要是|万一|一旦|除非|比如|例如|可能|也许|或许|大概|估计|应该|似乎|好像|"
    r"没(?:有|能|法|把|做|写|降|提|改|优|完|上|达|成)|未(?:能|曾|把|做|写|降|提|改|优|完|上|达|果)|"
    r"还没|尚未|并未|并非|不是|无法|不能|不会|不可|不应|不要|不用|不必|不打算|不准备|不计划|不想|不愿|不曾|不做|不再|"
    r"放弃|取消|终止|暂停|搁置|失败|难以|很难|"
    r"想(?:把|将|要|做|去|优化|改造|重构|降低|提升|提高|减少|缩短|完成|实现|开发|搭建|上线|交付|解决|推进)|"
    r"将(?:会|要|于|去|在|把|完成|实现|开发|改造|优化|重构|搭建|上线|交付|落地|解决|推进|提升|提高|降低|减少|缩短|编写|设计|研发|做)|"
    r"(?:^|[,。;!\n]|我们|团队|全组|小组)(?:要|会)(?:把|将|完成|实现|开发|改造|优化|重构|搭建|上线|交付|落地|解决|推进|提升|提高|降低|减少|缩短)|"
    r"计划|打算|准备|希望|想要|预计|目标|拟|即将|将来|后续|接下来|下一步|正在|还在|有待|"
    r"本来|原本|原计划|原定|曾想|本想|"
    r"更正|纠正|说错|口误|改口"
)


def _compact(text: str) -> str:
    # 换行是已确认作答的句段边界；仅移除行内空白。
    return re.sub(r"[^\S\n]+", "", unicodedata.normalize("NFKC", text))


def resumed_question(request: ActorRequest) -> str | None:
    """本机暂停后可能仍是开场。沿用原追问和事实范围，只挑还需要说明的部分。"""
    text = request.probe_text
    if (not text or request.controlled_mode or request.closing or request.prewritten_text
            or not request.confirmed_answers or len(request.probe_candidates) != 1):
        return text
    key, = request.probe_candidates
    if key.startswith("fallback."):
        return text
    latest = _compact(request.confirmed_answers[-1])
    # 仅重用开场改写。后续问题的归因必须继续参考完整的作答历史。
    if key in {
        "probe.req.restate", "probe.chg.conclusion", "probe.acc.summary", "probe.tech.plain",
        "probe.rep.conclusion", "probe.intern.summary", "probe.proj.layman", "probe.store.target",
        "probe.kiosk.inference",
    }:
        text = grounded_question(key, text, request.confirmed_answers[-1:], allowed_facts=request.allowed_facts)
    # 只裁剪已知的复合问题。引用、假设、转述不作为已经交代分工或提出建议的依据。
    if re.search(r"""[“”「」『』"'‘’]|(?:同事|他|她|客户|主管|有人|经理|别人)说|如果|假如|假设|比如|并非|不是""", latest):
        return text
    if key == "probe.intern.summary" and text.endswith("你个人独立承担了哪一块，团队其他人分别负责什么？"):
        question = text.removeprefix("请先用一句话给结论：")
        if not _INTERN_NON_FACT.search(latest):
            parts = question.rstrip("？").split("，")
            if len(parts) == 3:
                if _INTERN_PERSONAL.search(latest):
                    if _INTERN_OTHER_SPLIT.search(latest):
                        return parts[0] + "？"
                    return parts[2] + "？"
                if _INTERN_OTHER_SPLIT.search(latest):
                    return parts[1] + "？"
        return question
    if (key == "probe.delay.summary" and text.startswith("当时具体延误了几天，原定交付目标是什么，")
            and re.search(r"(?:^|[,。;!])[^,。;!?不没未]*(?:延误|延期|推迟|晚)了?[\d一二两三四五六七八九十半.]+(?:天|小时)", latest)):
        return text.split("，")[1] + "？"
    if (key == "probe.prio.questions" and "补问哪两条信息？为什么" in text
            and re.search(r"(?:确认|问)[^,。;]{0,15}(?:哪|什么|谁|多少|多久)[^,。;]{0,15}[、,和][^,。;]{0,15}(?:哪|什么|谁|多少|多久)", latest)):
        return text.partition("？")[2]
    if (key == "probe.counter.claim" and text.endswith("哪两群人、各自样本量多大，结论成立的前提是什么？")
            and re.search(r"(?:新老用户|新用户和老用户).{0,8}(?:各自|分别|分开)", latest)):
        return "这两组" + text.rpartition("、")[2]
    if (key == "probe.req.restate" and text == "这个看板首先要帮谁解决什么问题？哪些信息得由我来确认？"
            and re.search(r"管理层.{0,15}(?:趋势|决策|指标|看板)", latest)):
        return text.partition("？")[2]
    if (key == "probe.store.target" and text.endswith("这次最重要的是让谁学会什么？")
            and re.search(r"[四4][位名个]?(?:人|新人|新?店员).{0,8}(?:上手|练|实操|上机)", latest)):
        return "练完以后，每位新人要能独立做什么？"
    if key == "probe.rep.conclusion" and text.startswith("先给我一句总判断：这个里程碑"):
        return text.partition("：")[2].partition("？")[0] + "？"
    if (key == "probe.data.conclusion" and text.endswith("还是先停下来核查数据依据？")
            and re.search(r"(?:^|[,。;!])(?:我)?(?:建议|主张|决定|倾向)(?:先|暂时|暂|别|不|暂停|继续|直接)*(?:扩大流量|全量|放量|停)", latest)):
        return "你提这个建议，最有分量的数据依据是什么？"
    # 去掉书面答题要求，保留题包里的实际问题。
    text = re.sub(r"^.{0,20}(?:请先给结论|请用事实简洁总结你的原结论|你先给个明确态度)：", "", text)
    return re.sub(r"？(?:请先给结论|先给你的接手原则|请依据客观情况|先说结论).*。$", "？", text)


def _has_store_context(texts: tuple[str, ...]) -> bool:
    # 各轮独立核对，不能拼接相邻问题的片段，也不能把反问或假设当作已经披露的事实。
    statements = [
        part for text in texts for part in re.split(r"[。;!\n]", _compact(text))
        if part and not re.search(r"如果|假如|假设|若|并非|不是|\?", part)
    ]
    return all(
        any(pattern.search(part) for part in statements)
        for pattern in (_STORE_FOUR, _STORE_ONE_MACHINE, _STORE_TEN_MIN)
    )


def _store_time_conflict(
    request: ActorRequest, answers: tuple[str, ...], visible_questions: tuple[str, ...],
) -> FollowUp | None:
    """C07 已公开 4 人、1 台训练机和 10 分钟限制后，仅核对当前答中明确排出的每人三分钟。"""
    if request.probe_candidates != ("probe.store.followup",):
        return None
    if not (_has_store_context(request.allowed_facts) and _has_store_context(visible_questions)):
        return None
    latest = _compact(answers[-1])
    if _STORE_HARD_CORRECTION.search(latest) or _STORE_NON_EXCLUSIVE.search(latest):
        return None
    sentences = [part for part in re.split(r"[。;!\n]+", latest) if part]
    for idx, sentence in enumerate(sentences):
        match = _STORE_THREE_MIN.search(sentence)
        if not match or _STORE_UNCERTAIN.search(sentence):
            continue
        # “每人三分钟”可能指看讲义等非占机活动，需要与本句中的上机安排直接相连。
        if not (
            _STORE_MACHINE_USE.search(match[0])
            or _STORE_PRECEDING_USE.search(sentence[:match.start()])
            or _STORE_FOLLOWING_USE.match(sentence, match.end())
        ):
            continue
        trailing = "。".join((sentence[match.end():], *sentences[idx + 1:]))
        if _STORE_LATER_OVERRIDE.search(trailing):
            return None
        return FollowUp(
            "核对训练时长",
            "四位新人共用一台训练机，每人三分钟就会超过十分钟。",
            (len(answers),),
        )
    return None


def _intern_team_outcome(
    request: ActorRequest, answers: tuple[str, ...], visible_questions: tuple[str, ...],
) -> FollowUp | None:
    """I01 首答只汇报团队成果而未交代个人分工时，把话题带回个人职责边界。"""
    probe_text = request.probe_text or ""
    # 首轮降级会让选题器在下一轮再次选中 summary；仅凭候选 key 不能确认是首答。
    if (request.probe_candidates != ("probe.intern.summary",)
            or len(request.presented_questions) != 1 or len(answers) != 1
            or not visible_questions[0].strip()
            or "个人" not in probe_text
            or "团队" not in probe_text):
        return None
    latest = _compact(answers[-1])
    if _INTERN_PERSONAL.search(latest) or _INTERN_NON_FACT.search(latest) or _INTERN_OTHER_SPLIT.search(latest):
        return None
    clauses = [part for part in re.split(r"[,。;!\n]+", latest) if part]
    for clause in clauses:
        # 主语与谓语必须衔接。“我们发现合作方完成了改造”不能归为本团队的成果。
        team = _INTERN_TEAM.match(clause)
        if team and _INTERN_OUTCOME.match(clause, team.end()):
            return FollowUp(
                "区分个人分工",
                "你刚才提到的是团队整体成果，我想先分清你在其中的具体分工。",
                (len(answers),),
            )
    return None


def _dated_event(answer: str) -> tuple[str, str] | None:
    """保守识别单项、明确的星期承诺。对象或限定词不同就不视为同一事项。"""
    matches: list[tuple[str, str]] = []
    for clause in re.split(r"[。；;！!\n]", answer):
        if "？" in clause or "?" in clause or _NONCOMMITMENT.search(clause):
            continue
        days = _WEEKDAY.findall(clause)
        if len(days) == 1 and len(_EVENT.findall(clause)) == 1:
            matches.append((_WEEKDAY.sub("", clause).strip(), days[0][-1].replace("天", "日")))
    return matches[0] if len(matches) == 1 else None


def _focus(question: str, answers: tuple[str, ...]) -> FollowUp | None:
    latest = answers[-1]
    n = len(answers)
    timing = _WHEN_ASKED.search(question)
    if timing:
        event = _dated_event(latest)
        if event and (not _EVENT.search(question) or set(_EVENT.findall(question)) & set(_EVENT.findall(event[0]))):
            for i in range(n - 2, max(-1, n - 5), -1):
                earlier = _dated_event(answers[i])
                if earlier and event[0] == earlier[0]:
                    if event[1] != earlier[1]:
                        return FollowUp(
                            "核对时间变化", "前后提到的时间不一样，我想核对一下现在的安排。", (i + 1, n),
                        )
                    break

    referenced = re.search(r"上面|上述|据此|前面|刚才|之前提到", latest) and any(
        _SOURCE.search(text) for text in answers[-4:-1]
    )
    if (not referenced and re.search(r"依据|证据|证明|记录|可核对|复核|验证", question)
            and re.search(r"提升|下降|降低|提高|减少|缩短|已完成|已解决|已通过|达标|成功|有效", latest)
            and not _SOURCE.search(latest)):
        return FollowUp("核实依据", "我想核实这个判断的依据。", (n,))

    if (re.search(r"取舍|为什么|选择|比较|对比|收益|代价|成本|优先", question)
            and re.search(r"首选|优先|我选|建议|倾向|决定|先做|先保|先选", latest)):
        if not re.search(r"因为|由于|考虑到|原因|基于|所以|因此|为了|风险更|成本更|收益更", latest):
            return FollowUp("选择理由", "我想了解你做这个选择时看重的是什么。", (n,))
        if (re.search(r"取舍|比较|对比|成本|代价", question)
                and not re.search(r"成本|代价|损失|牺牲|缺点|弊端|不利|相比|但是|不过|风险是", latest)):
            return FollowUp("取舍代价", "我还在意这个选择可能带来的代价。", (n,))

    if _EVENT.search(latest) and re.search(r"会|将|保证|尽快|安排|承诺|准备|打算|计划|负责", latest):
        if "谁" in question and not re.search(r"我(?!们)|由[^，。；]{1,10}(?:负责|跟进|提交|交付)|负责人|主管|经理|组长", latest):
            return FollowUp("落实责任", "我还想确认这件事具体由谁跟进。", (n,))
        if timing and not re.search(
            r"今天|明天|后天|今日|明日|每天|每周|周[一二三四五六日天末]|星期[一二三四五六日天]|"
            r"[0-9一二三四五六七八九十]+(?:分钟|小时|天|点|日|号)|\d{1,2}:\d{2}", latest,
        ):
            return FollowUp("核实时间", "我需要一个能据此安排后续工作的时间点。", (n,))

    if (re.search(r"范围|影响.*哪些|哪些.*影响", question)
            and re.search(r"不大|没影响|没什么|还好|有些影响|影响有限|有点影响|有一定影响", latest)
            and not re.search(r"验收|上线|接口|流程|环节|模块|客户|报表|排期", latest)):
        return FollowUp("明确范围", "只知道影响大小，我还没法判断哪些安排要变。", (n,))
    return None


def follow_up(request: ActorRequest, answers: tuple[str, ...], *, first_visible: bool = True) -> FollowUp | None:
    """不得加问、提前披露或让用户作答成为角色指令。接话只使用固定语句。"""
    if (not answers or not request.probe_text or request.controlled_mode or request.closing
            or request.prewritten_text or any(key.startswith("fallback.") for key in request.probe_candidates)):
        return None
    visible_questions = request.presented_questions[-len(answers):]
    focus = (
        _store_time_conflict(request, answers, visible_questions)
        or (first_visible and _intern_team_outcome(request, answers, visible_questions))
        or _focus(request.probe_text, answers)
    )
    if (focus is None or len(focus.bridge) + len(request.probe_text) > request.max_reply_chars
            or any(focus.bridge in question for question in visible_questions)):
        return None
    return focus
