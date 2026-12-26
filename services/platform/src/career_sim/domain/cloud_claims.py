"""云端文本里可直接对照作答的事实冲突。只识别明确陈述，不推断能力等级。"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass

CLAIM_CHECK = "claims-v1"
CLAIM_INSTRUCTION = (
    "区分进度更新与承诺交付、个人工作与团队或同事的成果、已申请与已经获批的支援。"
    "不要把更新时间写成交付期限，也不要把申请中的人手写成已经到位。"
)


@dataclass(frozen=True)
class Conflict:
    note: str
    action: str
    example: str


_UPDATE = Conflict(
    "评审与原话不符。进度更新被当成交付承诺，本项暂不定级。",
    "请核对原话中约定的是同步进展还是交付结果，分别说清时间。",
    "原示例改变了时间承诺，已省略。可以写“我会在【约定时间】同步进度，交付时间以【确认依据】为准”。",
)
_OWNER = Conflict(
    "评审与原话不符。同事或团队的工作被归为个人成果，本项暂不定级。",
    "请核对原话，分别说明自己做了什么、同事做了什么，以及团队数据的来源。",
    "原示例改变了成果归属，已省略。可以写“我负责【个人行动】，团队结果由【数据来源】核实”。",
)
_APPROVAL = Conflict(
    "评审与原话不符。尚待审批的支援被当成可用人手，本项暂不定级。",
    "请核对原话中的审批状态，分开说明现有排期和获批后的备选方案。",
    "原示例把申请写成了获批，已省略。可以写“我先按【现有人手】排期，获批后再调整”。",
)
_NUMBER = Conflict(
    "评审与原话不符。数字与后续更正冲突，本项暂不定级。",
    "请核对原话中的数字、单位及统计口径，说明以哪次核验为准。",
    "原示例沿用了有争议的数字，已省略。可以写“按【核验依据】，结果为【实际数据】”。",
)
_DENIAL = Conflict(
    "评审与原话不符。后续更正或否定了这项陈述，本项暂不定级。",
    "请核对前后两次原话，说明实际发生了什么，哪些仍待确认。",
    "原示例忽略了后续澄清，已省略。可以写“我确认的情况是【实际状态】”。",
)
_CONDITION = Conflict(
    "评审与原话不符。尚未满足的条件被忽略，本项暂不定级。",
    "请核对原话中的前提是否已经满足，区分当前状态和条件成立后的行动。",
    "原示例把有条件的计划写成了事实，已省略。可以写“只有【前提】满足后，我才会【下一步行动】”。",
)
_UNCONFIRMED = Conflict(
    "评审与原话不符。原话没有确认评审所述的当前状态，本项暂不定级。",
    "请核对原话，分别写清尚待确认的事项和已经发生的行动。",
    "原示例将未确认的行动写成了事实，已省略。可以写“我会先核实【当前状态】”。",
)
_PRONOUN = Conflict(
    "评审与原话不符。代词指代不明，无法确认实际执行者，本项暂不定级。",
    "请回看原话，把代词换成具体角色，说明每个人的分工。",
    "原示例推测了执行者，已省略。可以写“【实际执行者】负责【具体任务】”。",
)
CONFLICT_NOTES = frozenset(item.note for item in (
    _UPDATE, _OWNER, _APPROVAL, _NUMBER, _DENIAL, _CONDITION, _UNCONFIRMED, _PRONOUN,
))

# 不从疑问、否定、假设或纠错建议中抽取肯定的归因。
_NON_ASSERTION = re.compile(
    r"如果|假设|假如|倘若|若是|若能|^若|要是|一旦|万一|例如|假定|比如|即使|即便|除非|希望|期待|要求|"
    r"不要|不能|不应|不可|并不|未曾|没有|并未|并非|并无|而非|不是|尚未|还没|避免|勿将|"
    r"还未|没能|未能|并没|未完成|未交付|未上线|切勿|不宜|不把|未承诺|从未|不承诺|不保证|"
    r"(?:没|不)(?:交付|上线|提交|承诺|保证)|有待|能否|是否|可否|有没有|请确认|请问|待确认|不等于|缺少|无法|尚无|未必|"
    r"区分|分清|辨别|误以为|误解为|误写|误认为|错把|不代表|不意味着|[?]|吗$|呢$"
)
_SPLIT = re.compile(r"[^,。;!?\n]+\??")
_CLOCK = re.compile(r"(?<![\d:])(?:\d{1,2}:\d{2}|(?:\d{1,2}|[一二两三四五六七八九十]{1,3})点(?:半|\d{1,2}分)?)")
_UPDATE_VERB = re.compile(r"(?:更新|同步|通报|汇报|反馈|告知|报告|回复|回报|回传|通知|提供).{0,9}(?:进度|情况|消息|进展|状态|排期|时间表)")
_DELIVERY = re.compile(
    r"(?:交付|交货|修好|修复|解决|上线|完工|完成验收|完成开发|完成联调|完成修复)"
    r"(?!时间|日期|安排|计划|进度|窗口|情况|风险|状态|进展|预估|排期|时限)"
)
_COMMIT = re.compile(r"承诺|保证|答应|确保|一定|肯定|决定|将于|准时|如期|(?:你|您|学生)(?:说|表示|提到).{0,10}(?:就能|可以|能在|会)")
_PERSON = r"(?:你|您|我(?!们)|本人|学生|候选人|应聘者)(?:已|曾|已经|曾经|自己|亲自|独自|个人|独立|亲手|负责|成功|直接|主导|完成了?){0,5}"
_EDIT = r"(?:修改|改写|重构|调整|更改|改动|优化|改造|设计|开发|编写|修复|实现)"
_OBJECT = r"(?:索引|接口|脚本|代码|查询|报表|模块|方案|程序|算法|数据库|表结构|系统|功能)"
_OWN_EDIT = re.compile(_PERSON + _EDIT + r"了?(?:数据库|查询|对账|订单|回归)?(" + _OBJECT + ")")
_OWN_REVERSED = re.compile(r"(" + _OBJECT + r")(?:是由|是|由)" + _PERSON + _EDIT)
_OTHER_EDIT = re.compile(
    r"(?:同事|团队|队友|其他人|组员)(?:负责|独立|完成|已|来){0,3}" + _EDIT + r"了?(?:数据库|查询|对账|订单|回归)?(" + _OBJECT + ")"
    r"|(?:同事|团队|队友|其他人|组员)(?:完成了?|负责)(" + _OBJECT + r")" + _EDIT
    + r"|(" + _OBJECT + r")(?:是|由|是由|交给)(?:其他)?(?:同事|团队|队友|其他人|组员)(?:负责|独立|完成|来){0,3}" + _EDIT
)
_PERCENT = r"(?<![\d.])\d+(?:\.\d+)?%"
_STATS = re.compile(r"耗时|时长|提速|性能|延迟|效率|差错率|错误率|准确率|成功率|成本|响应时间|吞吐量|转化率|漏单率")
_RATE = re.compile(_PERCENT)
_PERSONAL_RATE = re.compile(_PERSON + r"(?:把|将|使|让|带来|优化|提速|提升|降低|减少|缩短|提高|完成|实现|个人的?成果|的个人成果)")
_TEAM = re.compile(r"团队|同事|全组|小组|队友")
_RESOURCE = re.compile(r"支援|增援|借调|调人|增派|援助|增员")
_PENDING = re.compile(r"申请|待批|等批|批复前|获批前|尚未获批|未批准|未获批|还没批|待审批|审批中|等待批复")
_APPROVED = re.compile(
    r"(?:已|已经|现已|确认|确已)(?:经|正式|获得|得到|通过|安排|确认|有){0,3}"
    r"(?:获批|批准|到位|通过审批|审批通过|批复|支援|增援|跨组支援|跨组增援|第二人到位|第二名开发到位)"
    r"|(?:支援|增援|借调)(?:已经|已)?(?:获批|到位|通过审批|审批通过|得到批准)"
)


_DAY = re.compile(r"(?:本|上|下)?(?:周|星期)[一二三四五六日天]|今天|明天|后天|今日|明日")
_PERIOD = re.compile(r"上午|下午|凌晨|晚上|中午|傍晚|早上")
_CHINESE_HOUR = re.compile(
    r"(?P<day>(?:周|星期)[一二三四五六日天])?(?P<hour>[一二两三四五六七八九十]{1,3})(?=点)"
)


def non_time_point(text: str, start: int, end: int) -> bool:
    """“想确认一点”“第二点”与“下午一点前”的‘点’含义不同。"""
    number = text[start:end].replace(" ", "").removesuffix("点")
    before = text[max(0, start - 4):start].rstrip()
    if before.endswith(("第", "这", "那", "以下", "上述", "有", "分", "说", "列出", "提到的")):
        return True
    return (number == "一" and not _DAY.search(before) and not _PERIOD.search(before)
            and not before.endswith(("今晚", "明晚", "今早", "明早", "到", "在", "于", "至"))
            and not re.match(r"点(?:前|后|半|整|钟|\d+分|左右|之前|之后)", text[end:].lstrip()))


def normalize_hours(text: str) -> str:
    """仅对可辨认的 1 至 24 点作字面换算，保留日期、时段和分钟。"""
    digits = "零一二三四五六七八九"

    def hour(match: re.Match[str]) -> str:
        day = match["day"] or ""
        if non_time_point(text, match.start("hour"), match.end()):
            return match[0]
        raw = match["hour"].replace("两", "二")
        tens, sep, units = raw.partition("十")
        if sep and len(tens) <= 1 and len(units) <= 1 and units != "十":
            value = (digits.index(tens) if tens else 1) * 10 + (digits.index(units) if units else 0)
            if value <= 24:
                return day + str(value)
        if len(raw) == 1 and raw in digits:
            return day + str(digits.index(raw))
        return match[0]

    return _CHINESE_HOUR.sub(hour, text)


def _clauses(text: str) -> list[str]:
    compact = "".join(unicodedata.normalize("NFKC", text).split()).replace("**", "")
    return [m[0] for m in _SPLIT.finditer(normalize_hours(compact))]


def _times(text: str, event: re.Pattern[str]) -> set[str]:
    """只关联同一分句的时点与动作，不把不同的两次报时拼为同一时点。"""
    times = list(_CLOCK.finditer(text))
    if not times:
        times = list(_DAY.finditer(text))
    if len(times) != 1 or not event.search(text):
        return set()
    return {times[0][0]}


def _same_period(left: str, right: str) -> bool:
    for pattern in (_DAY, _PERIOD):
        a, b = pattern.search(left), pattern.search(right)
        if a and b and a[0] != b[0]:
            return False
    return True


def claim_conflict(text: str, evidence: Sequence[str]) -> Conflict | None:
    """只按所引原句核对。若原句中也有明确的本人行动或获批信息，则放行。"""
    claims = [s for s in _clauses(text) if not _NON_ASSERTION.search(s)]
    if not claims or not evidence:
        return None
    parts = [clause for source in evidence for clause in _clauses(source)]
    stated = [s for s in parts if not _NON_ASSERTION.search(s)]
    updates = [(s, _times(s, _UPDATE_VERB)) for s in stated if _UPDATE_VERB.search(s)]
    deliveries = [(s, _times(s, _DELIVERY)) for s in stated if _DELIVERY.search(s)]
    others = {m[1] or m[2] or m[3] for s in stated for m in _OTHER_EDIT.finditer(s)}
    own = {obj for s in stated for obj in _own_edits(s)}
    awaiting = any(_RESOURCE.search(s) and _PENDING.search(s) for s in parts)
    approved = any(_APPROVED.search(s) for s in stated if not re.search(r"未获批|待批|获批前|之前|未批准", s))
    for claim in claims:
        if updates and (_COMMIT.search(claim) or _DAY.search(claim)) and not _UPDATE_VERB.search(claim):
            target = _times(claim, _DELIVERY)
            if (any(t & target and _same_period(s, claim) for s, t in updates)
                    and not any(t & target and _same_period(s, claim) for s, t in deliveries)):
                return _UPDATE
        if _own_edits(claim) & (others - own):
            return _OWNER
        if _PERSONAL_RATE.search(claim) and not _TEAM.search(claim):
            for rate in _RATE.findall(claim):
                metrics = set(_STATS.findall(claim))
                hits = [s for s in stated if rate in _RATE.findall(s) and metrics.intersection(_STATS.findall(s))]
                if any(_TEAM.search(s) for s in hits) and not any(_PERSONAL_RATE.search(s) for s in hits):
                    return _OWNER
        if (awaiting and not approved and _APPROVED.search(claim)
                and (_RESOURCE.search(claim) or "第二人" in claim or "第二名开发" in claim)
                and not re.search(r"(?:获批|批准|到位|审批通过)(?:之?[前后]|时)|之前", claim)):
            return _APPROVAL
    return None


# 反证与支持证据分开。这里只识别已引用的动作、数据和可能的先决条件。
_CORRECTION = re.compile(r"更正|纠正|说错|说反|口误|改口|改为|改成|修正|实际(?!工作|经验)|应为|应该是|复核后|核实后")
_NEGATIVE = re.compile(r"并非|不是|没有|并没|还没|没能|没|未曾|并未|尚未|还未|从未|并不|未(?!来)|不再")
_ONLY_UPDATE = re.compile(r"(?<!不)(?:只|仅)(?:是|会|能|负责|承诺|做)?(?:更新|同步|汇报|反馈|通报|告知)")
_LIMITED_ROLE = re.compile(r"我(?:本人)?(?:只|仅)(?:是|仅)?(?:负责|做了?|参与)?(?:核验|核实|验证|复核|核对|检查|汇总|整理|记录|测试)")
_AMOUNT = re.compile(r"(?<![\d.])(\d{1,12}(?:\.\d{1,8})?)(%|万元|元|倍|小时|分钟|秒|天|条|份|项|次|人|名|家|个)")
_SUBJECT = re.compile(_OBJECT + r"|文档|报告|清单|原型|样品|需求|日志|合同|材料|数据|产品|订单|项目")
_ACTION = r"交付|交货|上线|发布|部署|验收|提交|修复|修改|改造|优化|解决|批准|获批|到位"
_EVENT = re.compile(r"(?:" + _ACTION + r")(?!时间|日期|安排|计划|进度|窗口|情况|风险|状态|进展|预估|排期|时限)")
_PERSONAL_EVENT = re.compile(_PERSON + "(" + _EVENT.pattern + ")")
_ASSERTS_EVENT = re.compile(r"已|确定|确认|承诺|保证|明确|完成|亲自|独立|实际|成功|上线了|交付了|提交了|修复了")
_DENIED_EVENT = re.compile(
    r"(?:" + _NEGATIVE.pattern + r"|不)"
    r"(?:能|完成|真正|已经|实际|成功|按时|正式|独立|由我|由本人|对外){0,3}(" + _EVENT.pattern + ")"
)
_DENIED_AMOUNT = re.compile(
    r"(?:不是|并非|而非|没有|并未|尚未|未)(?:达到|达|降低|提升|提高|减少|增加|缩短|下降|提速|了){0,3}"
    + _AMOUNT.pattern
)
_REVISED_TO = re.compile(r"(?:更正|修正|纠正|改)(?:为|成)")
_QUESTION_OR_HISTORY = re.compile(
    r"[?]|吗$|呢$|是否|有没有|能否|可否|如果|假如|万一|例如|比如|假设|假定|倘若|若是|若能|^若|要是|一旦|除非|"
    r"^(?:我|他|她)?(?:之前|此前|早先|原先|当时|最初)"
)
_GATE = re.compile(r"验收|审批|测试|评审|审核|联调|复核|批准|获批")
_DEPENDS = re.compile(
    r"如果|假如|假设|倘若|只有|若能|^若|要是|一旦|除非|才能|才会|才可以|(?:待|等到?)(?:验收|审批|测试|审核|批准|获批)|"
    r"(?:通过|批准|获批|完成)之?后"
)
_GATE_MISSING = re.compile(r"(?:未|没|不)(?:有|能|得到)?(?:通过|完成|满足|获批|批准|到位)|未达标|仍在审批|失败|被拒")
_NAME = re.compile(r"(?:小|老)[张李王陈赵刘林周吴杨孙徐黄何胡郭马郑罗高]|同事[A-Za-z甲乙]|甲方|乙方|主管|经理|组长|组员")
_PRONOUN_REF = re.compile(r"(?<!其)[他她](?!们)")
_CAUTION = re.compile(
    r"何时|什么时候|前提|待核|需核实|无法确认|不能确定|不明确|不清楚|有待确认|指代不明|尚不明确|可能|"
    r"未确认|不等同|不表示|未说|没(?:有)?(?:承诺|交付|上线|完成)|"
    r"先(?:说|称|提到)|起初|最初|原先|此前|刚才|曾说|第一轮|首轮|原本"
)


def _same_subject(left: str, right: str) -> bool:
    """有明确名词时，不将不同对象或不同指标合并。"""
    for pattern in (_SUBJECT, _STATS):
        a, b = set(pattern.findall(left)), set(pattern.findall(right))
        if a and b and a.isdisjoint(b):
            return False
    return _same_period(left, right)


def _same_actor(source: str, claim: str) -> bool:
    if _TEAM.search(source) and not _TEAM.search(claim):
        return False
    names = set(_NAME.findall(source))
    return not names or not names.isdisjoint(_NAME.findall(claim))


def _own_edits(text: str) -> set[str]:
    return {m[1] for pattern in (_OWN_EDIT, _OWN_REVERSED) for m in pattern.finditer(text)}


def _amounts(text: str, pattern: re.Pattern[str] = _AMOUNT) -> set[tuple[str, str]]:
    # 用规范十进制字符串保留精度，区分 30%、130% 与 30 人。
    return {(n.rstrip("0").rstrip(".") if "." in n else n, unit) for n, unit in pattern.findall(text)}


@dataclass(frozen=True)
class Clarification:
    """每轮只提取一次可能构成反证的分句，避免按指标和反馈字段反复扫描整场。"""

    text: str
    corrected: bool

    @classmethod
    def from_turn(cls, text: str) -> list[Clarification]:
        result: list[Clarification] = []
        previous = ""
        for part in _clauses(text):
            corrected = bool(_CORRECTION.search(part) or _CORRECTION.search(previous))
            previous = part
            if _QUESTION_OR_HISTORY.search(part):
                continue
            if (_DENIED_EVENT.search(part) or _GATE_MISSING.search(part)
                    or _ONLY_UPDATE.search(part) or _LIMITED_ROLE.search(part) or _OTHER_EDIT.search(part)
                    or (corrected and "修改者" in part) or len(set(_NAME.findall(part))) > 1
                    or (_AMOUNT.search(part) and (corrected or _NEGATIVE.search(part) or _TEAM.search(part)))):
                result.append(cls(part, corrected))
        return list(dict.fromkeys(result))


class ReviewClaims:
    """单项评审的反证检查。引文必须先通过原有逐字校验。"""

    def __init__(self, citations: Sequence[tuple[int, str]], context: Sequence[tuple[int, Clarification]]):
        self.sources = [s for _, s in citations]
        first = min(turn for turn, _ in citations)
        self.later = [(turn, part) for turn, part in context if turn > first]
        self.stated: list[tuple[int, str]] = []
        self.denials: list[tuple[int, str]] = []
        self.conditions: list[tuple[int, str, set[str]]] = []
        self.unconfirmed: list[str] = []
        self.names = {name for source in self.sources for name in _NAME.findall(source)}
        for turn, source in citations:
            for sentence in re.split(r"[。；;！!\n]", source):
                previous = ""
                for part in _clauses(sentence):
                    # “如果测试通过，接口就会上线”两部分都不能证明已上线。
                    direct = part if _DEPENDS.search(part) else ""
                    condition, previous = direct or previous, direct
                    if condition:
                        self.conditions.append((turn, part, set(_GATE.findall(condition))))
                        self.unconfirmed.append(part)
                    elif _QUESTION_OR_HISTORY.search(part):
                        self.unconfirmed.append(part)
                    else:
                        if _DENIED_EVENT.search(part) or _DENIED_AMOUNT.search(part):
                            self.denials.append((turn, part))
                        elif not _NON_ASSERTION.search(part) and not _NEGATIVE.search(part):
                            self.stated.append((turn, part))
        # 引文前出现多个候选者只能提示歧义，不用未引的轮次指定执行人。
        self.earlier_names = [
            (turn, names) for turn, part in context if len(names := set(_NAME.findall(part.text))) > 1
        ]

    def _ambiguous(self, claim: str, events: set[str]) -> bool:
        names = set(_NAME.findall(claim))
        if not names:
            return False
        related = [(turn, s) for turn, s in self.stated
                   if events.intersection(_EVENT.findall(s)) and _same_subject(s, claim)]
        if any(names.intersection(_NAME.findall(s)) and not _PRONOUN_REF.search(s) for _, s in related):
            return False
        return any(
            _PRONOUN_REF.search(s) and (len(self.names) > 1 or any(
                previous < turn and names & choices for previous, choices in self.earlier_names
            )) for turn, s in related
        )

    def conflict(self, text: str) -> Conflict | None:
        # 首先保持仅按引文组的检查。未引的后续进展永远不能解除这一步的冲突。
        if issue := claim_conflict(text, self.sources):
            return issue
        for claim in _clauses(text):
            if (_NON_ASSERTION.search(claim) or _CAUTION.search(claim)
                    or _DEPENDS.search(claim) or _DENIED_EVENT.search(claim)):
                continue
            if issue := self._cross_turn(claim):
                return issue
        return None

    def _cross_turn(self, claim: str) -> Conflict | None:
        # 不同主张的最后一条支持引文可能不同。较晚的无关引文不能覆盖中间的更正。
        events = set(_EVENT.findall(claim))
        if events and self._ambiguous(claim, events):
            return _PRONOUN
        edits = _own_edits(claim)
        personal = bool(_PERSONAL_RATE.search(claim) and not _TEAM.search(claim))
        # 改口过程中的旧值不是最终结论，只对照明确的修正方向。
        change = _REVISED_TO.search(claim)
        amounts = _amounts(claim)
        if change and _AMOUNT.search(claim, 0, change.start()) and _AMOUNT.search(claim, change.end()):
            amounts = _amounts(claim[change.end():])
        event_turns: dict[str, int] = {}
        edit_turns: dict[str, int] = {}
        amount_turns: dict[tuple[str, str], int] = {}
        matching = [(turn, s) for turn, s in self.stated if _same_subject(s, claim) and _same_actor(s, claim)]
        for turn, source in sorted(matching):
            for event in events.intersection(_EVENT.findall(source)):
                event_turns[event] = turn
            for obj in edits & _own_edits(source):
                edit_turns[obj] = turn
            for amount in amounts & _amounts(source):
                amount_turns[amount] = turn
        # 即使只引了更正句本身，明确否定的事实也不能被写成肯定。
        # 只有较新的、同一主张的肯定引文才能覆盖它，不能靠未引的进展补证。
        for turn, part in self.denials:
            if not _same_subject(part, claim) or not _same_actor(part, claim):
                continue
            for event in events.intersection(_DENIED_EVENT.findall(part)):
                if event not in event_turns or (
                    event_turns[event] < turn and any(
                        event in _EVENT.findall(s) and _same_subject(s, part) for _, s in matching
                    )
                ):
                    return _DENIAL
            if any(amount_turns.get(n, turn - 1) < turn for n in amounts & _amounts(part, _DENIED_AMOUNT)):
                return _NUMBER
        # 只引了疑问或假设，不能据此断言事件已发生。保留对条件本身的描述。
        unsupported = events - event_turns.keys()
        unconfirmed = bool(unsupported and _ASSERTS_EVENT.search(claim) and any(
            unsupported.intersection(_EVENT.findall(s)) and _same_subject(s, claim) for s in self.unconfirmed
        ))
        # 有条件的动作只用于核对前提，不能刷新已发生事件的支持轮次。
        conditions = [
            (turn, event, gates) for turn, source, gates in self.conditions if gates and _same_subject(source, claim)
            for event in events.intersection(_EVENT.findall(source))
        ]
        if not (event_turns or edit_turns or amount_turns or conditions):
            return _UNCONFIRMED if unconfirmed else None
        for turn, later in self.later:
            active = {event for event, support in event_turns.items() if support < turn}
            own = {obj for obj, support in edit_turns.items() if support < turn}
            cited = {amount for amount, support in amount_turns.items() if support < turn}
            part = later.text
            if not _same_subject(part, claim):
                continue
            if conditions and _GATE_MISSING.search(part) and any(
                start < turn and event_turns.get(event, start) < turn and gates.intersection(_GATE.findall(part))
                for start, event, gates in conditions
            ):
                return _CONDITION
            if not (active or own or cited):
                continue
            if (active and _ONLY_UPDATE.search(part) and not _NEGATIVE.search(part) and not _DELIVERY.search(part)
                    and _times(part, _UPDATE_VERB) & _times(claim, _DELIVERY)):
                return _UPDATE
            denied = _NEGATIVE.search(part)
            if own and not denied and (
                any((m[1] or m[2] or m[3]) in own for m in _OTHER_EDIT.finditer(part))
                or (later.corrected and re.search(r"修改者是(?:同事|团队|队友)", part))
            ):
                return _OWNER
            if _LIMITED_ROLE.search(part) and (
                own or (personal and cited) or active.intersection(_PERSONAL_EVENT.findall(claim))
            ):
                return _OWNER
            denied_events = active.intersection(_DENIED_EVENT.findall(part))
            if denied_events and any(
                denied_events.intersection(_EVENT.findall(s)) and _same_subject(s, part)
                and (not _TEAM.search(part) or _TEAM.search(s))
                and (not _NAME.search(part) or set(_NAME.findall(part)).intersection(_NAME.findall(s)))
                for _, s in matching
            ):
                return _DENIAL
            if not cited or not (changed := _amounts(part)):
                continue
            for _, source in matching:
                hits = cited & _amounts(source)
                if not hits or not _same_subject(source, part):
                    continue
                if personal and _TEAM.search(part) and not denied and hits & changed:
                    return _OWNER
                if denied and hits & changed:
                    return _NUMBER
                if later.corrected and not denied and not hits & changed and (
                    {unit for _, unit in hits} & {unit for _, unit in changed}
                ):
                    return _NUMBER
        return _UNCONFIRMED if unconfirmed else None
