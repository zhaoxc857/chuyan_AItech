"""云端文本里可直接对照作答的三类事实冲突。只识别明确陈述，不推断能力等级。"""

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
CONFLICT_NOTES = frozenset(item.note for item in (_UPDATE, _OWNER, _APPROVAL))

# 不从疑问、否定、假设或纠错建议中抽取肯定的归因。
_NON_ASSERTION = re.compile(
    r"如果|假设|假如|倘若|若是|若能|^若|要是|一旦|万一|例如|假定|比如|即使|即便|除非|希望|期待|要求|"
    r"不要|不能|不应|不可|并不|未曾|没有|并未|并非|并无|而非|不是|尚未|还没|避免|勿将|"
    r"有待|能否|是否|可否|有没有|请确认|请问|待确认|不等于|缺少|无法|尚无|未必|"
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
_OTHER_EDIT = re.compile(
    r"(?:同事|团队|队友|其他人|组员)(?:负责|独立|完成|已|来){0,3}" + _EDIT + r"了?(?:数据库|查询|对账|订单|回归)?(" + _OBJECT + ")"
    r"|(?:同事|团队|队友|其他人|组员)(?:完成了?|负责)(" + _OBJECT + r")" + _EDIT
    + r"|(" + _OBJECT + r")(?:是|由|是由|交给)(?:其他)?(?:同事|团队|队友|其他人|组员)(?:负责|独立|完成|来){0,3}" + _EDIT
)
_PERCENT = r"(?<![\d.])\d+(?:\.\d+)?%"
_STATS = re.compile(r"耗时|时长|性能|延迟|效率|差错率|错误率|准确率|成功率|成本|响应时间|吞吐量|转化率|漏单率")
_RATE = re.compile(_PERCENT)
_PERSONAL_RATE = re.compile(_PERSON + r"(?:把|将|使|让|带来|优化|提升|降低|减少|缩短|提高|完成|实现)")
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
    own = {m[1] for s in stated for m in _OWN_EDIT.finditer(s)}
    awaiting = any(_RESOURCE.search(s) and _PENDING.search(s) for s in parts)
    approved = any(_APPROVED.search(s) for s in stated if not re.search(r"未获批|待批|获批前|之前|未批准", s))
    for claim in claims:
        if updates and _COMMIT.search(claim) and not _UPDATE_VERB.search(claim):
            target = _times(claim, _DELIVERY)
            if (any(t & target and _same_period(s, claim) for s, t in updates)
                    and not any(t & target and _same_period(s, claim) for s, t in deliveries)):
                return _UPDATE
        if any(m[1] in others - own for m in _OWN_EDIT.finditer(claim)):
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
