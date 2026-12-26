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


def follow_up(request: ActorRequest, answers: tuple[str, ...]) -> FollowUp | None:
    """不得加问、提前披露或让用户作答成为角色指令。接话只使用固定语句。"""
    if (not answers or not request.probe_text or request.controlled_mode or request.closing
            or request.prewritten_text or any(key.startswith("fallback.") for key in request.probe_candidates)):
        return None
    visible_questions = request.presented_questions[-len(answers):]
    focus = (
        _store_time_conflict(request, answers, visible_questions)
        or _intern_team_outcome(request, answers, visible_questions)
        or _focus(request.probe_text, answers)
    )
    if (focus is None or len(focus.bridge) + len(request.probe_text) > request.max_reply_chars
            or any(focus.bridge in question for question in visible_questions)):
        return None
    return focus
