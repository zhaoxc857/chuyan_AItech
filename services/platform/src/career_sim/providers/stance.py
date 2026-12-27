"""普通角色对本轮措辞的反应。与回避判定、评分和证据提取相互独立。"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import ClassVar


@dataclass(frozen=True)
class Cue:
    tone: str
    direction: str
    line: str
    challenge: bool = False
    referred: bool = False
    # 说错话、表示紧张或承认不知道，都不属于连续拒答。
    streak: ClassVar[int] = 0


_ATTRIBUTED = re.compile(
    r"""[“”「」『』"'‘’]|才怪|想得美|这(?:句)?话是.{1,10}说的|"""
    r"(?:同事|他|她|客户|开发|主管|对方|有人|经理|别人)(?:当时|刚才)?(?:说|提议|建议|问我)|"
    r"没(?:有)?说|(?:请问|您是说|你的意思是).{0,22}[?]"
)
_QUALIFIED = re.compile(
    r"(?:不敢|没法|无法|不)保证|"
    r"(?:不要|不能|不该|不会|并不|不是|不想|别再|避免|不同意|不赞同|不建议|不主张|不认为|假如|如果|要是|比如).{0,10}"
    r"(?:说|保证|都怪|加班|签|别把|删|听不懂|懒得|瞒|紧张|转给)"
)
_CORRECT = re.compile(
    r"我(?:得先|要|先)?(?:收回|更正|纠正)|我刚才.{0,10}(?:说大了|说满了|说重了|偏向|说错了|说得太)|"
    r"(?:抱歉|对不起|不好意思).{0,16}(?:我不该|我换个说法|我没说清楚)|"
    r"刚才.{0,6}(?:语气|态度).{0,4}(?:重|冲|不好)"
)
_GUARANTEE = re.compile(
    r"(?:我(?:们)?保证|肯定|绝对|百分百|百分之百|一定能|保证全部)(?:(?!不能|无法|没法|来不及|不敢|难以)[^,。!?]){0,15}"
    r"(?:不(?:会|出|可能)|没问题|零失误|交付|上线|修好|搞定|做完|数据.{0,6}(?:回|上|涨))|"
    r"顺手.{0,6}(?:能做|就行).{0,10}(?:不收钱|免费)"
)
_BLAME = re.compile(
    r"(?:^|[,。!?;])(?:这事|这次|反正|那|就)?(?:都怪|全怪|都赖|跟我没关系|你们?自己(?:想办法|排吧|处理|解决))|"
    r"是不是你们?.{0,6}(?:操作有问题|弄错了|搞错了)|凭什么算我头上|他们自己没看|没什么好复盘"
)
_JUDGMENT = re.compile(
    r"(?:同事|对方|他|她|小李|研发|测试|那边|这些人|这种人|的人)(?:也|自己|就是|我)?"
    r"(?:太较真|太固执|不争气|懒得|太笨)|让领导压他|就说明.{0,6}彻底没用|"
    r"(?:个别|少数).{0,12}有什么关系"
)
_NERVES = re.compile(
    r"我(?:现在|确实|还是)?(?:有点|有些|挺|很|太)?(?:紧张|慌|怕讲)|"
    r"我(?:现在|还)?不(?:知道|清楚|会)(?:该)?(?:怎么|如何)|^我(?:还)?(?:不会|不知道|没想好)[。!?]*$"
)
_RECORD = re.compile(r"日志|记录|清单|截图|样例|报表|工单|样本|数据|版本|证据|报告")
_CHECK = re.compile(r"(?:我(?:会|来|先|想先|马上|负责)|先在|先拿|再按|再看).{0,20}(?:核对|查|验证|复核|重算|复跑|对照|保留|比对)")
_CONDITION = re.compile(r"如果|假如|一旦|要是|只要|万一|若|超时|否则|未达标|还没|没过|就先|就立刻|就马上")
_TIME = re.compile(r"明[早天]|今天|周[一二三四五六日]|[一二两三四五六七八九十\d]+[点时]|分钟|[0-9]+:[0-9]+")
_ACTION = re.compile(r"发[给您你]|复核|汇报|回复|通知|同步|上报|给您|交[付接]|提交|回音|回传|升级|确认|核对")


def _clean(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).split())


def needs_thinking_time(answer: str) -> bool:
    text = _clean(answer)
    return bool(_NERVES.search(text) and not _ATTRIBUTED.search(text) and not _QUALIFIED.search(text))


def _concern(text: str, role: str) -> Cue | None:
    """不把疑问、引述或修正后的旧观点当成当前主张。"""
    if _ATTRIBUTED.search(text) or _QUALIFIED.search(text) or _CORRECT.search(text):
        return None
    if re.search(r"先别把.{0,8}(?:延期|风险|进度).{0,6}周报|周报.{0,5}(?:先别写|先不写)", text):
        return Cue("严肃", "表明不能隐瞒进度，关照同事和如实汇报可以同时做到。",
                   "周报里看不到风险，我就没法及时调人帮忙。这件事可不能瞒着。", True)
    if re.search(r"(?:我|我来)替你们?.{0,8}签(?:字|了|掉)|先让他们签字", text):
        return Cue("警惕", "对代签或催签设限，不能默认已有授权或验收通过。",
                   "我得拦一下。签字是要担责任的，谁有权限、凭什么签，得先弄清楚。", True)
    if re.search(r"(?:多出来|重复).{0,12}(?:直接|先)删(?:掉|了)|直接删掉.{0,6}(?:记录|那行)", text):
        return Cue("警惕", "质疑删除记录的后果，不认可跳过核验。", "直接删掉的话，我担心事后就查不清是怎么多出来的了。", True)
    if re.search(r"签(?:个|完)?到.{0,4}就(?:算|当|说明).{0,4}(?:学会|掌握|合格)", text):
        return Cue("存疑", "区分到场和实际掌握。", "签到我能核对，可真让他们自己上手，我心里还是没底。", True)
    if re.search(r"(?:大不了|让大家|带大家|靠).{0,6}(?:加加?班|多熬)", text):
        line = "要是加班也赶不上，这个承诺就很难收场了。" if "面试" in role else "光靠加班兜底，我可不敢把这个时间往外报。"
        return Cue("将信将疑", "回应靠加班赶工的风险，不默认工时足够。", line, True)
    if _GUARANTEE.search(text):
        line = "光有一句保证，我心里还是没底。"
        if "项目经理" in role:
            line = "这个保证我先打个问号，没看到依据，我没法拿它做决定。"
        elif "面试" in role:
            line = "你说得很肯定，我想知道这份把握是从哪儿来的。"
        elif "不收钱" in text or "免费" in text:
            line = "不加钱我当然愿意，可说得这么轻松，工期我反而不放心了。"
        return Cue("将信将疑", "指出这项保证中最难兑现的部分，别认可未经证实的结果。", line, True)
    if _BLAME.search(text):
        if "凭什么算我头上" in text:
            return Cue("安抚", "先回应被追责的担心，把接手任务和承担旧责任分开。",
                       "先别急，我还没下结论。咱们把原来的责任和现在要接的事分开说。")
        if "面试" in role:
            line = "我听到了外部原因，但我更想听你自己能做什么。"
            if "没什么好复盘" in text:
                line = "认为谁来都一样，这个判断我还有些疑问。"
            return Cue("追究", "外部原因可以讨论，回到本人能决定的事情。", line, True)
        if "项目经理" in role:
            return Cue("追究", "别急着定责，指出只让别人处理会留下什么问题。", "先不说该怪谁，我得知道我们这边还能做什么。", True)
        if "自己" in text:
            return Cue("不满", "指出把问题推回给客户的影响。", "我要是能自己解决，也不用找你们协调了。", True)
        return Cue("不满", "先回应被归责的不快，要求以事实为准。", "原因还没查清，就先怀疑我们这边，我听着挺不舒服的。", True)
    if re.search(r"你们?(?:也|可能|肯定|反正)?听不懂", text):
        return Cue("介意", "表达被低估的感受，请对方把事情讲清楚。", "先别替我判断能不能听懂。我愿意听你把事情讲清楚。", True)
    if re.search(r"靠我一个人.{0,8}(?:整套|整个|全部)|全是我一个人", text):
        return Cue("审慎", "核实个人和团队的贡献范围，不能直接认定抢功。", "这么大的范围，我想把分工听仔细些。", True)
    if re.search(r"让领导压他|强迫.{0,4}(?:接受|同意)", text):
        return Cue("存疑", "回应强压对方的后果，聚焦仍未解决的分歧。", "即使对方当场点了头，我也担心实际分歧还在。", True)
    if _JUDGMENT.search(text):
        return Cue("存疑", "对仓促下结论保持保留，区分观察和推测。", "这个结论下得有点快，我想先把看到的事实和猜测分开。", True)
    return None


def _closing(text: str, role: str) -> Cue | None:
    # 同一复核条件下，关停和持续暴露给用户的风险不同。
    if "项目经理" in role and re.search(r"未达标|不达标|没达标|没过线|未过线", text) and "?" not in text:
        if re.search(r"(?:不达标|未达标|没达标|没过线|未过线)(?:就|我会|立即|当场|马上|先|直接)*(?:关掉|关闭|回滚|下线)", text):
            return Cue("审慎", "回应未达标就停用的安排，复核结果还没有出来。",
                       "没过线就关掉，这个处理办法我记下了。到时还得看复核结果。")
        if re.search(r"(?:不达标|未达标|没达标|没过线|未过线)(?:就|也|仍|还是|要|再)*(?:维持|保持|继续|再跑)", text):
            return Cue("担心", "回应没过线仍打算继续的风险，不默认已经批准。",
                       "没过线还接着跑，我担心风险会越积越大。这一点我还不能答应。", True)
    if _CONDITION.search(text) and re.search(r"回退|停|升级|上报|撤|改期|延期|关掉|负责人|找您|接手", text):
        line = "听到你留了应变的余地，我心里踏实了一些。"
        if "面试" in role:
            line = "我明白你会在什么情况下改变做法了。"
        elif "项目经理" in role:
            line = "我记下了什么情况下要做决定，也会留意风险变化。"
        elif re.search(r"回音|更新|回复", text):
            line = "就算事情没解决，我也知道什么时候能再收到消息了。"
        return Cue("审慎", "回应对方提到的应变条件，不把预案当成已执行。", line)
    if _TIME.search(text) and _ACTION.search(text):
        line = "时间点我记下了，我更关心到时候能看到的实际进展。"
        if "面试" in role:
            line = "你安排的先后顺序和时间，我听明白了。"
        elif re.search(r"决定|拍板", text):
            line = "你提的决策时间我记下了，最后还得看当时的实际情况。"
        return Cue("关注进度", "回应提到的时间与跟进方式，不替对方确认达成。", line)
    if _RECORD.search(text):
        return Cue("审慎", "回应对方提到的材料，别认定已收到或已经核实。", "这件事最后还得拿实际记录来核对。")
    if "面试" in role:
        return Cue("平和", "回应最后的思路并结束面试，不预告结果。", "谢谢你把自己的想法讲给我听。")
    return None


def _referred_stoploss(answers: tuple[str, ...], text: str, role: str) -> Cue | None:
    if (len(answers) < 2 or "项目经理" not in role
            or not re.search(r"(?:按|照)(?:我)?(?:刚才|刚刚|上轮|上一轮)(?:说的|的方案|的办法)(?:来|处理|办|执行)", text)
            or re.search(r"不|没|别|改|换|[?]|回退|切[到回]|回滚|全量|关掉|停止", text)):
        return None
    plan = _clean(answers[-2])
    if (_ATTRIBUTED.search(plan) or re.search(r"[?]|不(?:会|准备|打算|再|能|要)|收回|改为|不赞成|反对|没打算|取消", plan)
            or not re.search(r"(?:付款率|支付率|转化率).{0,6}(?:比旧版低|低于旧版|不达标|没过线)", plan)):
        return None
    revert = bool(re.search(r"切回(?:旧|老)版|回滚|关掉新版", plan))
    expand = bool(re.search(r"(?:所有人|全量|所有流量|全部流量).{0,6}(?:切到|转到|上)新版", plan))
    if revert and not expand:
        return Cue("审慎", "对方在说未达标就切回旧版，等复核再判断。",
                   "复核后要是还没过线，就照你说的切回去。我等你核完再看。", referred=True)
    if expand and not revert:
        return Cue("担心", "对方想在表现仍差时也让所有人用新版，直接说你为什么反对冒这个风险。",
                   "复核我同意。可要是结果还差，你还打算让所有人都用新版，这个风险我不能接受。", challenge=True, referred=True)
    return None


def wording_cue(answers: tuple[str, ...], role: str, *, closing: bool) -> Cue | None:
    text = _clean(answers[-1])
    if _ATTRIBUTED.search(text):
        return None
    if _CORRECT.search(text):
        if any(_concern(_clean(a), role) for a in answers[-4:-1]):
            line = "谢谢你把刚才的话说开了。"
            if "收回" in text and ("保证" in text or "承诺" in text):
                line = "谢谢你收回刚才的保证。把没把握的地方说出来，我反而踏实些。"
            elif "周报" in text:
                line = "谢谢你重新考虑。把风险摆出来，我们才来得及帮忙。"
            elif "怪" in text:
                line = "谢谢你这么说。先一起查原因，我心里就舒服多了。"
            return Cue("缓和", "回应对方修正了哪一点，先前受质疑的保证不能继续当作承诺。", line)
        return Cue("审慎", "回应对方修正或重述的内容，以新的表述为准。", "这次的说法，我听明白了。")
    if _QUALIFIED.search(text):
        if closing and _CONDITION.search(text) and re.search(r"我(?:不会|不能)签(?:字|放行)", text):
            return Cue("审慎", "回应暂不签字的条件，不当作已经放行。", "签字的条件我听清楚了，没把握的时候确实得慎重。")
        if closing and re.search(r"还不能说|没法保证", text) and re.search(r"管用|有效|效果", text):
            return Cue("审慎", "承认效果仍待核实，保留判断。", "我明白了，实际效果还得再看，先不下结论。")
        return None
    concern = _concern(text, role)
    if concern:
        return concern
    if _NERVES.search(text):
        line = "不用着急，我知道你还需要些时间。" if closing else "没关系，慢慢来，先说你有把握的部分就好。"
        return Cue("耐心", "给对方思考空间，不替他作答，不把紧张当成能力不足。", line)
    if closing:
        return _referred_stoploss(answers, text, role) or _closing(text, role)
    if re.search(r"我会保留.{1,18}(?:截图|原文件|记录)", text):
        return Cue("关注证据", "指出保留现场的意义，不预判结论。", "原始材料留着，至少还有机会还原当时的情况。")
    if re.search(r"我先请双方.{0,8}(?:记录|要求|证据)|我先让两边.{0,6}(?:对照|核对)", text):
        return Cue("审慎", "承认双方开始核对材料，不预判分歧已经解决。", "有双方的依据摆在桌上，我就不用光听各自的说法了。")
    if _CHECK.search(text) and _RECORD.search(text) and not re.search(r"不(?:会|去|想|打算|用|必)|没打算", text):
        return Cue("审慎", "回应具体核对办法，尚未验证的事情不能当作已确认。",
                   "有了核对的方向，我想再听听细节。" if "面试" in role else "这件事能回到记录上核对，我就少一分担心了。")
    return None
