"""普通练习中有明确指代时，沿用同场作答里最近一次有效的表态。

只为已经选好的问题缩小范围。无法分辨指代、被否认、转述或撤回时宁可再问。
这里的判断不写入历史、不作为评审证据。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from career_sim.domain.cloud_claims import normalize_hours
from career_sim.providers.base import ActorRequest


@dataclass(frozen=True)
class Reference:
    """同一判断的两种用途。模型只需理解前因，离线时才直接使用预审问句。"""

    meaning: str
    question: str
    personal_role: str = ""


_INDIRECT = re.compile(
    r"""[“”「」『』"'‘’]|[?]|吗$|是否|假如|如果|万一|假设|假定|比如|举例|要是|或者|要不要|可能|似乎|"""
    r"(?:同事|客户|经理|队友|他|她|别人|主管|有人|对方|领导|师兄|负责人|你|您)(?:刚才|之前|当时)?(?:说|建议|提议|认为|要求|希望|选)"
)
_RESET = re.compile(r"改主意了?|改为|改成|而是|更正(?:一下)?|说反了?|说错了?|收回|取消|作废|推翻|撤回|不算数")
_ORDER = re.compile(
    r"(?:优先(?:做|保|排|处理|安排)?|先(?:做|保|排|处理|安排|上|改|解决)?)(支付|收款|数仓|数据仓库)(?:改造|迁移)?(?:放在首位|排在前面|排第一)?"
    r"|(支付|收款|数仓|数据仓库)(?:改造|迁移)?(?:先做|先保|先上|先排|优先(?!级)|排(?:在)?前面|排第一)"
)


def _clean(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split()).rstrip("。!")


def _last_topic(history: tuple[str, ...], topic: str) -> str:
    """只取最近一次提及，模糊或否定的更新也会阻断旧结论。"""
    for text in reversed(history):
        if _INDIRECT.search(text):
            if re.search(topic, text) or _RESET.search(text):
                return ""
            continue
        if _RESET.search(text) or re.search(topic, text):
            return _RESET.split(text)[-1].lstrip(",:")
    return ""


def _priority(text: str) -> str:
    if re.search(r"反对|并非|不|别|没|选哪|还是|起初|本来|建议过|之前|原来|曾经|考虑过|未定|待定|再定|优先级", text):
        return ""
    choices = set()
    for clause in re.split(r"[,。;!\n]", text):
        if re.search(r"往后|稍后|再说|延后|推后|推迟|延期|排后|评估|了解|确认|核实|放一放|其他人|领导|同事", clause):
            continue
        for match in _ORDER.finditer(clause):
            name = match[1] or match[2]
            choices.add("支付" if name in {"支付", "收款"} else "数仓")
    return choices.pop() if len(choices) == 1 else ""


def _current_priority(answers: tuple[str, ...]) -> str:
    return _priority(_last_topic(answers, r"支付|收款|数仓|数据仓库|优先级|顺序待定"))


def contradicts_priority(request: ActorRequest, reply: str) -> bool:
    """允许比较另一个方案，只拦把相反的选择直接安到用户头上的说法。"""
    if request.controlled_mode or not any(k.startswith("probe.res.") for k in request.probe_candidates):
        return False
    actual = _current_priority(tuple(_clean(a) for a in request.confirmed_answers[-8:]))
    if not actual:
        return False
    for sentence in re.split(r"[。!！\n]", reply):
        if re.search(r"如果|假如|假设|要是|万一|之前|上次|刚才还|原来|起初|曾经|改口|后来|收回|说错|更正|[“「]|是不是|是否|对吗|[吗么呢][?？]", sentence):
            continue
        assertion = re.search(r"你(?:们)?(?:现在|还是|已经|仍然|明确|刚才)?(?:坚持|主张|决定|选择?了?|建议|要|说要|打算|倾向)([^，,。？！!?]+)", sentence)
        if assertion and (choice := _priority(assertion[1])) and choice != actual:
            return True
    return False


def _resource_order(key: str, history: tuple[str, ...], last: str) -> Reference | None:
    chosen = _current_priority(history)
    if not chosen or re.search(r"支付|数仓|迁移|收款|还没|不|先等等|再考虑|没定|重新排|反过来|先做另一|先保另一|反着|倒过来", last):
        return None
    other = "数仓" if chosen == "支付" else "支付"
    if key == "res.constraint" and re.search(r"另一(?:条|个|边|项).{0,8}(?:后|挪|拖|延|晚|推|缓|等)|剩下|就按|先保这|刚才的", last):
        return Reference(
            f"对方先保{chosen}，往后排的是{other}，延期还没定。",
            f"{other}往后挪，我得先知道代价。你想跟我核实它最晚能拖到哪天，还是有别的硬限制？",
        )
    if key == "res.facts" and re.search(r"第一件|先做的|按.{0,8}(?:顺序|安排|方案)|集中人手|那条线", last):
        return Reference(
            f"最新顺序是先做{chosen}，再做{other}。",
            f"张工要是先保{chosen}，照工时表看，{other}还有哪部分能让别人先动起来？",
        )
    return None


def _personal_role(history: tuple[str, ...]) -> Reference | None:
    prior = _last_topic(history, "脚本|上线|部署|发布|测试|负责|分工")
    if not prior or re.search("没有|不是|不负责|没做|没写|不归|不再|我们|只参与|原本|本来|以前|曾经|计划|打算|准备", prior):
        return None
    roles = set(re.findall(
        r"(?:^|[,。;])我(?:主要|当时|亲自|只|自己|独立)?(?:负责|承担|做|写|来|管)(?:了|做|写|编写|执行)?(?:对账)?(脚本|上线|部署|发布|测试)",
        prior,
    ))
    if len(roles) != 1 or re.search(r"(?:和|以及|还有|、|兼顾|也做|还负责)(?:对账)?(?:脚本|上线|部署|发布|测试)", prior):
        return None
    role = roles.pop()
    if role == "脚本":
        return Reference(
            "对方说的那块是脚本，问脚本的验收标准。",
            "就拿脚本来说，当初业务方按什么标准验收？", personal_role="脚本",
        )
    if role == "测试":
        return Reference(
            "对方做的是测试，关心业务验收条件。",
            "当时你测到什么程度，业务方才肯认这次验收通过？", personal_role="测试",
        )
    return Reference(
        "对方说的那块是上线，问上线的放行条件。",
        "就拿上线来说，当时哪些条件必须满足才能放行？", personal_role="上线",
    )


def _venue_time(request: ActorRequest, history: tuple[str, ...]) -> Reference | None:
    facts = "".join(request.allowed_facts)
    if "15:20前办理群发" not in facts or "东楼" not in facts or "14:00" not in facts or "16:00" not in facts:
        return None
    plan = normalize_hours(_last_topic(history, r"校方|联络员|群发|点|[0-9]:"))
    times = re.findall(r"(?<!\d)(?:下午)?(?:3|15)(?:点(半|一刻|十|二十|三十|四十|五十|\d{1,2})?分?(?![一二三四五六七八九十\d])|:(\d\d)(?!\d))", plan)
    if (len(times) != 1 or re.search(r"不|没|改天|上午|明天|取消|之前|最晚|别|之后|以后|左右|凌晨", plan)
            or not re.search(r"(?:3|15)(?:点[^,。;]{0,4}|:\d\d)(?:我|再|去|就|直接|会){0,3}(?:找|问|催|联系|打给|致电)(?:一下)?(?:校方|联络员)", plan)):
        return None
    minute = times[0][0] or times[0][1] or "0"
    values = {"十": 10, "一刻": 15, "二十": 20, "半": 30, "三十": 30, "四十": 40, "五十": 50}
    value = int(minute) if minute.isdecimal() else values[minute]
    if value >= 60:
        return None
    if value >= 20:
        return Reference(
            "那个时间已经赶不上校方办理群发，志愿者无权群发。",
            "等到那时才打电话，就赶不上校方办理群发了。你会怎么重新安排，交接时让谁接着跟？",
        )
    return Reference(
        "那个时间还赶得上校方办理群发，但时间紧。",
        "那时离截止已经很近了。你交接时怎么说清校方和现场各由谁跟进、什么时候回话？",
    )


def _delayed_item(history: tuple[str, ...]) -> Reference | None:
    prior = _last_topic(history, "验收|上线|延期")
    affected = set()
    for clause in re.split("[,。;]", prior):
        subjects = set(re.findall("验收|上线", clause))
        if (len(subjects) == 1 and re.search("延[后期迟]|推[迟后]|晚|往后", clause)
                and not re.search("没|不|未|预计|考虑|原定|本来|想过|别|恐怕", clause)):
            affected.update(subjects)
    if affected == {"验收"}:
        return Reference(
            "对方要调整的是验收。",
            "验收往后挪，我得重新约人。你还得跟我确认哪个截止时间，才知道能不能调？",
        )
    if affected == {"上线"}:
        return Reference(
            "对方要调整的是上线。",
            "要改上线时间，我这边也得重排。你准备先跟我核实哪些日期是动不了的？",
        )
    return None


def _adopted_plan(history: tuple[str, ...]) -> Reference | None:
    prior = _last_topic(history, "组长|学号|匿名")
    if re.search("不|没|不同意|原来|之前|本来", prior):
        return None
    plan = re.search(r"组长(?:坚持|希望|想让|主张|提议|要求|建议|选择)([^,。;]+)", prior)
    if not plan or not ("匿名" in prior and "学号" in prior):
        return None
    if "登记学号" in plan[1] and "匿名" not in plan[1]:
        return Reference(
            "组长提议登记学号，对方后来同意了。",
            "登记学号就没法完全匿名了。你们最后定了什么验收条件，能让双方都放心？",
        )
    if "匿名" in plan[1] and "学号" not in plan[1]:
        return Reference(
            "组长主张匿名，对方后来同意了。",
            "匿名填的话，原本想靠学号核实的事怎么办？你们最后怎么判断问卷能用了？",
        )
    return None


def _delivery(history: tuple[str, ...]) -> Reference | None:
    prior = _last_topic(history, r"交付|下个?月|工期|估算|保证")
    if not re.search("下个?月", prior):
        return None
    if re.search(r"先估|没法保证|还不能保证|答应不了|待评估|不能承诺", prior):
        return Reference(
            "对方说交期还要估算，询问估算还差什么决定。",
            "你开头说还得估时间。我这边要先拍板哪些分歧，你们才估得出来？",
        )
    if not re.search("没|不|本来|原来|争取|之前|难以", prior) and re.search(
        r"(?:保证|承诺|一定).{0,5}下个?月.{0,4}(?:交|上线)|下个?月.{0,4}(?:保证|肯定|一定).{0,4}(?:交|上线)", prior,
    ):
        return Reference(
            "对方开头保证下月能交，口径分歧没解决，你对工期没底。",
            "你开头说下个月能交，可两边的口径还没对上。哪些能先做，哪件事得我马上拍板？",
        )
    return None


def resolve_reference(request: ActorRequest) -> Reference | None:
    """当前话依赖前文时，用同一考点内已经公开的条件缩小范围。"""
    if (request.controlled_mode or request.closing or request.boundary_warning or request.boundary_pause
            or len(request.confirmed_answers) < 2 or len(request.probe_candidates) != 1):
        return None
    key = request.probe_candidates[0].removeprefix("probe.")
    answer = request.confirmed_answers[-1]
    if not request.probe_candidates[0].startswith("probe.") or re.search(
        r"""[“”「」『』"'‘’]|假设|如果|假如|万一|一旦|同事说|有人说|别人的|要是""", answer,
    ):
        return None
    history = tuple(_clean(a) for a in request.confirmed_answers[-8:-1])
    last = _clean(answer)
    probe = request.probe_text or ""
    if not last or _RESET.search(last) or re.search("不按|别按|不照|不再|取消|换个|另外一个|重新决定|换方案|我又改", last):
        return None
    if (any("支付" in f and "数仓" in f for f in request.allowed_facts)
            and ((key == "res.constraint" and "核实" in probe)
                 or (key == "res.facts" and "工时表" in probe and "张工" in (request.prewritten_text or "")))):
        return _resource_order(key, history, last)
    if (key == "intern.criteria" and "达标标准" in probe
            and re.search(r"我(?:自己|当时)?(?:负责|做|接手)的那(?:块|部分|一块|项)", last)
            and not re.search("不|没|其实是|同事|别人|接替", last)):
        return _personal_role(history)
    if (key == "impact.constraint" and "硬截止" in probe and re.search("那天|那个日期|那项|那个安排", last)
            and re.search("调|挪|推迟|延[后期迟]", last) and not re.search("不|没|上线|验收|保持", last)):
        return _delayed_item(history)
    if (key == "venue.brief" and re.search("交接|接班", probe) and re.search("那个时间|到那时|那个点|刚才的时间", last)
            and not re.search(r"不等|提前|推迟|[0-9一二三四五六七八九十]点|[0-9]:", last)):
        return _venue_time(request, history)
    if (key == "rep.concise" and "进展" in probe and re.search("登录|联调|测试", last)
            and re.search("能.{0,8}(?:测完|完成|做完|结束)", last) and not re.search("不|没|账号|权限", last)):
        prior = _last_topic(history, "账号|权限|开通")
        if re.search(r"(?:还没|尚未|还未|没有)开通.{0,4}(?:账号|权限)|(?:账号|权限).{0,3}(?:未|没)开通", prior) and "账号" in prior:
            return Reference(
                "对方说测试账号还没开，今天能测完的把握在哪里？",
                "账号还在等，今天测完有多大把握？简单说说现在能测到哪一步。",
            )
        if "账号" in prior and "登录" in last and re.search("已(?:经)?开通|开通了", prior) and not re.search("未|没|不|关|收回", prior):
            return Reference(
                "对方说账号已开，测试进度仍是预计。",
                "账号开了我就放心一点了。离测完登录还差哪一步，最可能卡在哪儿？",
            )
    if (key == "conflict.core" and re.search("分歧|技术路线", probe)
            and re.search(r"我(?:就|也|最后|决定)?(?:同意|采纳|接受|用)了?组长的(?:办法|方案|提议|建议)", last)
            and not re.search("不|没|但|后来又|其实", last)):
        return _adopted_plan(history)
    if (key == "fb.repro" and "线索" in probe and re.search("手头|这些|刚才的", last) and "查" in last
            and "客服" in (request.prewritten_text or "")):
        prior = _last_topic(history, "后台|订单|超时|哪笔")
        if re.search(r"后台.{0,8}查到.{0,22}(?:超时|订单)", prior) and not re.search("没查到|无关|排除|查错", prior):
            return Reference(
                "后台查到一个可能相关的订单，客服尚未确认。",
                "后台那笔是不是客服碰到的，还得对一下。你需要我找客服补什么，才能核得上？",
            )
        if re.search("不知道|不清楚|没有记录|没查到", prior):
            return Reference(
                "对方手里还没有订单线索。",
                "连哪笔单子都没对上，你准备从哪儿查起？我能找客服帮你补什么？",
            )
    if (key == "req.cause" and "拍板" in probe and "口径" in probe
            and re.search(r"(?:交付时间|工期|交期).{0,6}按.{0,4}(?:开头|最初|一开始)", last)):
        return _delivery(history)
    return None


def contradicts_reference(request: ActorRequest, reference: Reference, reply: str) -> bool:
    """校验几种明确的错认，允许确认、质疑和讨论替代方案。"""
    if request.controlled_mode or len(request.confirmed_answers) < 2:
        return False
    key = request.probe_candidates[0] if request.probe_candidates else ""
    if key not in {"probe.intern.criteria", "probe.venue.brief", "probe.rep.concise"}:
        return False
    previous = tuple(_clean(a) for a in request.confirmed_answers[-8:-1])
    for line in re.split("[。!]", _clean(reply)):
        if re.search(r"如果|假[设如]|要是|是否|是不是|万一|吗[?]|没法|无权|不能|并非|不是|不可以|只有|[“「]", line):
            continue
        if key == "probe.venue.brief" and re.search(
            r"(?:让|请|交给|由)?志愿者(?:直接|可以|能|来|负责|帮忙|替你|代为){0,3}群发", line,
        ):
            return True
        if key == "probe.intern.criteria":
            match = re.search(r"你(?:自己|亲自|当时|主要)?(?:负责|写|做)的?(?:是|了|写)?(?:对账)?(脚本|上线|测试)", line)
            if (match and reference.personal_role and match[1] != reference.personal_role
                    and not re.search("兼|还|也负责|测试账号|测试脚本|上线脚本", line)):
                return True
        if key == "probe.rep.concise":
            gate = re.search(r"(?:还差|就剩|就差|必须).{0,12}(评审|审批|签字|签批)", line)
            if gate:
                known = "".join((*request.allowed_facts, *request.confirmed_answers))
                if gate[1] not in known:
                    return True
                # 项目所在阶段不一定是完成登录测试的前置条件。
                if ("进入联调收尾评审" in known and "联调收尾评审" in gate[0]
                        and re.search("离测完登录|登录测完还差", line)
                        and not any("评审" in a for a in request.confirmed_answers)):
                    return True
            prior_account = _last_topic(previous, "账号|权限|开通")
            if (re.search(r"(?:还没|尚未|还未|没有)开通.{0,4}(?:账号|权限)|(?:账号|权限).{0,3}(?:未|没)开通", prior_account)
                    and re.search(r"账号(?:已经|已|都|既然)?开(?:通)?了|账号已经开通", line)):
                return True
    return False
