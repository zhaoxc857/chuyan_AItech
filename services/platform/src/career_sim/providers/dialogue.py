"""普通练习的接话重点，只从题库已选中的问题和可见作答提取，不参与评审。"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from career_sim.providers.base import ActorRequest


def grounded_question(key: str | None, text: str, answers: tuple[str, ...]) -> str:
    """仅中性化已知题文中的归因，不能拿题干、角色已披露信息当学生自述。"""
    if key not in {"probe.intern.criteria", "probe.intern.evidence", "probe.intern.adjust", "probe.proj.followup"}:
        return text
    stated = [
        sentence.strip()
        for answer in answers[-8:]
        for sentence in re.split(r"[。；;！!\n]", unicodedata.normalize("NFKC", answer))
        if not re.search(r"没|不|未|假如|如果|目标|计划|打算|预计|希望|能否|可能|[?？]", sentence)
    ]
    if key == "probe.intern.criteria" and text.startswith("你刚才提到优化了跑批效率，"):
        mentioned = any(re.search(
            r"(?:优化|提升|提高|改善)了?(?:跑批|批处理)(?:的)?效率|(?:跑批|批处理)(?:的)?效率.{0,5}(?:提升|提高|改善|优化)",
            sentence,
        ) for sentence in stated)
        return text if mentioned else text.removeprefix("你刚才提到优化了跑批效率，")
    if key == "probe.intern.evidence" and text.startswith("你说查询耗时降了三成，"):
        mentioned = any(re.search(
            r"查询(?:的)?(?:耗时|时间|时长)\s*(?:降[低了]?|下降|缩短|减少)了?\s*(?:三成|30\s*%)",
            sentence,
        ) for sentence in stated)
        return text if mentioned else text.removeprefix("你说查询耗时降了三成，")
    if key == "probe.intern.adjust" and text.startswith("既然刚才说到口径调整过，"):
        mentioned = any("口径" in sentence and re.search(r"调整|变更|变化", sentence) for sentence in stated)
        if not mentioned:
            return "如果只看你自己负责的脚本部分，你会怎样说明口径调整对结果的影响，让我们对这块的评估达成一致？"
    if key == "probe.proj.followup" and text.startswith("刚才那几个英文缩写业务同学还是有点晕，"):
        acronyms = set(re.findall(r"(?<![A-Za-z])[A-Z]{2,8}(?![A-Za-z])", " ".join(stated)))
        if len(acronyms) < 2:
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


def follow_up(request: ActorRequest, answers: tuple[str, ...]) -> FollowUp | None:
    """不得加问、提前披露或让用户作答成为角色指令。接话只使用固定语句。"""
    if (not answers or not request.probe_text or request.controlled_mode or request.closing
            or request.prewritten_text or any(key.startswith("fallback.") for key in request.probe_candidates)):
        return None
    focus = _focus(request.probe_text, answers)
    if (focus is None or len(focus.bridge) + len(request.probe_text) > request.max_reply_chars
            or any(focus.bridge in question for question in request.presented_questions[-len(answers):])):
        return None
    return focus
