"""本机演示专用。只展示可解释的文字线索，不能代替经验证的评分模型。"""
from __future__ import annotations

import re

from career_sim.domain.engagement import is_direct_attack, only_avoidance
from career_sim.providers.base import ConfirmedAnswer, JudgeCriterion, JudgeEvidence, JudgeRequest
from career_sim.textutil import count_quote_occurrences

LEGACY_DEMO_MODEL = "mock-judge-demo-v2"
PREVIOUS_DEMO_MODEL = "mock-judge-demo-v3"
V4_DEMO_MODEL = "mock-judge-demo-v4"
V5_DEMO_MODEL = "mock-judge-demo-v5"
V6_DEMO_MODEL = "mock-judge-demo-v6"
V7_DEMO_MODEL = "mock-judge-demo-v7"
DEMO_MODEL = "mock-judge-demo-v8"
_V6_AND_LATER = (V6_DEMO_MODEL, V7_DEMO_MODEL, DEMO_MODEL)
_V5_AND_LATER = (V5_DEMO_MODEL, *_V6_AND_LATER)
_V4_AND_LATER = (V4_DEMO_MODEL, *_V5_AND_LATER)
DEMO_MODELS = (LEGACY_DEMO_MODEL, PREVIOUS_DEMO_MODEL, *_V4_AND_LATER)

# 每条规则由必要的行为线索、可选的细化线索和一个练习建议组成。
# 缺少必要线索就弃权。使用固定枚举的指标，不从用户文字构造规则。
_TIME = r"周[一二三四五六日]|今天|今日|明[天日]|下周|[点时]前|小时|每天|每日|[0-9一二三四五六七八九十]+点"
_RULES = {
    "D1.1": (r"结论|优先|建议|首先|目标是|我负责|延期|顺延", r"影响|范围|限制|仅|因为", "开场先说明结论及适用范围。"),
    "D1.2": (r"导致|因为|因此|所以|由于|影响", r"由于|导致|所以|原因|延期|顺延", "说明原因如何影响结果。"),
    "D1.3": (r"数据|记录|日志|样本|统计|清单", r"份|条|次|系统|报告", "用一项可核查的事实支持结论。"),
    "D2.1": (r"需求|诉求|目标|目的是|主要用|希望", r"您|客户|用户|团队|管理层", "用自己的话复述对方的目标。"),
    "D2.2": (r"确认|核实|请问|是否|最晚|截止", r"期限|最晚|截止|硬性|必须|可用", "主动询问并确认一个关键限制。"),
    "D2.3": (r"验收|标准|达标|条件|口径", r"确认|通过|指标|完成", "把目标转成可验收的条件。"),
    "D3.1": (r"原定|验收|交付|联调|迁移|权限|排期|统计口径|看板|题设", r"原定|上限|延期|顺延|目前|已经", "复述题目中一个可核对的事实。"),
    "D3.2": (r"依据|数据|记录|清单|日志|报告|测试|样本", r"来自|代码|复核|验证|证据|记录", "说出证据来自哪里、如何复核。"),
    "D3.3": (r"未确认|待确认|尚未|暂无|局限|可能|无法|不确定|待核实", r"数据|统计|验证|确认|核实", "分开陈述已知事实与待核实部分。"),
    "D4.1": (r"排查|阻塞|依赖|原因|异常|瓶颈|卡点", r"核实|区分|定位|负责|复核", "定位具体原因和自己能控制的环节。"),
    "D4.2": (r"方案|备选|或者|否则|替代|另一|分批", r"成本|相比|优点|缺点|代价|优先|更低|更快", "比较两种方案的收益和代价。"),
    "D4.3": (r"先.+再|然后|接着|步骤|安排|统筹|负责", r"后续|接着|分工|然后|前", "交代执行顺序和前置依赖。"),
    "D5.1": (r"您|贵司|客户|担心|顾虑|理解|同事", r"理解|担心|需求|影响|顾虑|必须", "说明对方最在意的影响并作回应。"),
    "D5.2": (r"补充|调整|具体|改为|举例|可以提供|如果", r"针对|建议|举例|可以|改为", "针对新的追问补充例子或调整方案。"),
    "D5.3": (r"一致|同意|接受|共识|一起|您看|协商|协调", r"确认|我们|是否|约定", "确认双方接受的行动。"),
    "D6.1": (r"如果|风险|一旦|若|可能|超时|误报", r"则|就|预案|回退|升级|恢复", "给出风险触发条件和应对动作。"),
    "D6.2": (rf"^(?=.*(?:我|负责人|经理|同事|主管|由))(?=.*(?:{_TIME}))", r"同步|交付|复核|负责|出具|反馈", "明确谁在什么时间执行哪一步。"),
    "D6.3": (r"同步|跟进|验证|复核|反馈|更新|升级|检查|演示", _TIME, "约定下次同步或验证时间。"),
}


# v2 快照仍用上方原始必要词和原先取引算法。v3 增加同一短引内的行为与上下文要求。
# 锚点用于定位原话，附加条件必须也在引文内。只描述文字线索，不判定行为属实。
_DEADLINE = rf"{_TIME}|今晚|明早|后天|月底|下班前|上线前"
_TIMED_STEP = (
    rf"(?:{_DEADLINE})[^，、。；！？]{{0,8}}"
    r"(?:完成|提交|输出|交付|核对|检查|复核|验证|发布|试用|确认|测试|上线|通知)[^，、。；！？]{1,20}"
)
_RESPOND_TO_NEED = (
    rf"(?:考虑到|针对)(?:您|贵司|客户|对方|用户|{_DEADLINE})[^，。；！？]{{2,20}}(?:需求|诉求|限制|要求)[，,]"
    r"(?:我(?:们)?)?(?:建议|会|将|决定)?(?:方案[A-Z一二])?(?:优先|先|改为|调整|安排|提前)"
    r"(?!再说|看看)[^，。；！？]{2,}"
)
_SIGNALS = {
    "D1.1": (r"结论|优先|建议|首先|目标是|我负责|延期|顺延|推迟|先明确|我(?:们)?先把.{2,24}(?:做完|搭起来|整理好|完成)",
             r"是.{2,}|将|把|至|到|在|天|周|月|交付|上线|处理|完成|明确.{3,}"),
    "D1.2": (r"导致|因为|因此|所以|由于|影响|造成|原因在于|原因是|引发|如果|若|一旦|以免|防止|不然",
             r"[^，。！？\s]{2,}，?(?:导致|因此|所以|影响|造成|引发|以免|防止|不然).{2,}|"
             r"(?:因为|由于|原因在于|原因是).{3,}|(?:如果|若|一旦).{3,}(?:则|就|会).{2,}"),
    "D1.3": (r"数据|记录|日志|样本|统计|清单|耗时|时长|响应|实测|对照",
             r"份|条|次|系统|报告|对比|[0-9%]|[一二三四五六七八九十](?:成|万|人|个)|从.{1,16}到"),
    "D2.1": (r"需求|诉求|目标|目的是|主要用|希望|核心是|理解您.{0,8}想",
             r"您|客户|用户|团队|管理层|高层|业务|要求|原定|达成|对方|他.{0,5}核心是|核心目标|目标是.{3,}"),
    "D2.2": (r"确认|核实|核对|请问|是否|最晚|截止|(?:请|麻烦|需要您).{0,8}(?:收集|提供|发一下)",
             r"期限|最晚|截止|时间|要求|必须|可用|指标|范围|口径|权限|条件|预算|约束|验收|节点|哪些.{0,4}(?:限制|字段|内容|材料)"),
    "D2.3": (r"验收|标准|达标|条件|口径",
             r"确认|通过|指标|完成|必需|必须|合格|签字|准入|不超过|至少|按.{1,12}算|验收.{1,18}达标"),
    "D3.1": (r"原定|验收|交付|联调|迁移|权限|排期|统计口径|看板|题设|上限|下限",
             rf"延期|顺延|目前|已|现有|要求|范围|目标|限制|必须|两天|{_DEADLINE}"),
    "D3.2": (r"依据|数据|记录|清单|日志|报告|测试|样本|流水",
             r"来自|来源|对照|对比|核实|复核|验证|核对|可查|查阅|查看|查一下|显示|发现|记录了|校验|[A-Z#]-?[0-9]|[0-9](?:份|条|人|次)"),
    "D3.3": (r"未确认|待确认|尚未|暂无|局限|边界|盲区|未知|假设|无法|不确定|待核实|待验证",
             r"数据|统计|验证|核对|核实|误以为|误判|缺少|不准|例外|失效|兜底|猜测|限于|待查|风险|暂按|无法.{2,}判断"),
    "D4.1": (r"排查|阻塞|依赖|原因|异常|瓶颈|卡点|可控|根因",
             r"定位|区分|核对|排查.{1,16}(?:日志|记录|原因|故障)|可控.{0,18}(?:我|先|是|在于|导致).{2,}|"
             r"(?:根因|原因|瓶颈|阻塞).{0,6}(?:是|在于|来自|导致).{2,}"),
    "D4.2": (r"方案|备选|或者|替代|另一|分批|选择|一是|要么|比较",
             r"成本|相比|优点|缺点|代价|取舍|优先|更低|更快|对比|方案.{1,40}方案|两种|两条|两个|二是|要么.{2,}要么|考虑.{2,30}或者.{2,}"),
    "D4.3": (r"先.{1,60}再|然后|接着|随后|步骤|第一步|安排|统筹|负责|执行顺序|实施顺序",
             r"再(?!说|看)[^，。！？]{2,}|第二步|最后|后续|分工|前置|先.{1,40}(?:接着|然后|随后)|"
             rf"(?:执行|实施)顺序[是为：]?[：:]?{_TIMED_STEP}[，、；]{_TIMED_STEP}"),
    "D5.1": (r"担心|顾虑|理解|明白|压力|知道您|影响|考虑到|针对",
             r"(?:理解|明白|担心)[^，。；、！？]{3,}|(?:顾虑|压力).{0,12}(?:我|先|必须|建议|主动)|"
             rf"影响.{{0,8}}(?:您|客户|贵司|用户|同事)|最在意|最关注|耽误|优先保障|知道您(?:.{{1,8}}分钟|赶时间)|{_RESPOND_TO_NEED}"),
    "D5.2": (r"补充|调整|改为|改成|举例|修正|换.{0,15}类比|提醒|重新|同意|认可",
             r"针对|反馈|提醒.{1,5}(?:对|好)|追问|偏差|原来|原先|原定|原结论|改为.{2,}|改成.{2,}|"
             r"换.{1,15}类比.{2,}|举例.{3,}|(?:同意|认可).{1,40}(?:主动|承担|责任)"),
    "D5.3": (r"一致|同意|接受|共识|协商|协调|对齐|签字", r"确认|我们|双方|是否|约定|您|同事|团队|各自|共同|书面|达成"),
    "D6.1": (r"如果|风险|一旦|若|可能|超时|误报|阻塞",
             r"则|就(?!是|再说)|预案|回退|升级|恢复|应对|触发|立即|改为|兜底|暂停|即按"),
    "D6.2": (r"同步|交付|复核|提交|出具|反馈|发给|发出|发送|发您|汇报|负责(?!人)|跟进|交给|"
             r"验证|检查|核对|完成|输出|提供|搭建|通知|安排",
             rf"^(?=.*(?:我|负责人|经理|同事|主管|由(?!于|此|谁)))(?=.*(?:{_DEADLINE}))"),
    "D6.3": (r"同步(?!推进)|跟进|验证|复核|反馈|更新|升级|检查|演示|校验|核对|复测",
             rf"{_DEADLINE}|下次|按周|每次|通过|方式|用.{{2,}}验证|对照|逐条"),
}

_DENIAL = re.compile(
    r"(?:不用|不必|不能|不再|不需要|不打算|不准备|不想|不会|没听懂|不知道|不清楚|没必要|没有|无需|无法)"
    r"[^，。；、！？]{0,7}$|(?:不|没|未|别)(?:再|继续|书面|具体|什么|负责|查看|考虑){0,2}$"
)
_UNSPECIFIED = re.compile(
    r"^(?:是|就是|在于)?(?:我|目前|暂时|还)?(?:不懂|不太懂|不知道|不清楚|不考虑|什么|未知|空白|待定"
    r"|(?:以后)?再说|这样[了吧]?[。？！]?$)"
)
_UNCLEAR = re.compile(
    r"谁负责|谁来|由谁|负责人.{0,4}(?:未知|待定|未定|没定|不清楚)|不(?:知道|清楚)谁|也许|可能会|不一定"
)
_GENERIC_GOAL = re.compile(
    r"(?:我(?:们)?(?:已经|很|充分)?(?:理解|明白|了解|知道)了?)?(?:您|贵司|客户|用户|团队|对方)的?"
    r"(?:需求|诉求|目标|期望|疑虑|顾虑|担心)[。！…]*"
)

# 仅在明确表达了与指标冲突的做法，或只给出了部分行动时，才使用 1/2 级。
# 无证据、猜测、转述与反问不按低表现处理。后续更充分的正向证据仍可取代它。
_REFUSE = r"(?:不用|无需|不必|不需要|没必要|没有必要|拒绝)"
_WEAK = {
    "D2.2": (
        (1, rf"{_REFUSE}.{{0,6}}(?:确认|核实|核对).{{0,14}}(?:直接|照常|照旧|马上).{{1,14}}"
         rf"|(?:{_DEADLINE}|按时).{{0,6}}(?:肯定|保证)(?:能|可以|交付).{{0,12}}放心"
         r"|(?:肯定|保证)(?:能)?按时(?:交付|完成).{0,10}(?:放心|不用担心)",
         "未说明如何核实限制就作出承诺", "先确认期限、范围和资源，再承诺交付。"),
    ),
    "D2.3": (
        (1, r"(?:觉得|看着|感觉).{1,10}就算.{0,4}(?:通过|验收|达标)",
         "把主观感受直接当作验收条件", "把感受换成可核对的指标和通过条件。"),
        (2, r"(?:验收标准|验收条件).{0,10}再定|再定.{1,8}验收",
         "提到验收但把标准留待以后", "补充验收人、通过条件和确认方式。"),
    ),
    "D3.2": (
        (1, rf"{_REFUSE}.{{0,8}}(?:日志|记录|数据|报告).{{0,14}}(?:肯定|保证|绝对)",
         "明确跳过查证就断言结果", "列出可查依据，说明如何复核。"),
    ),
    "D3.3": (
        (1, rf"(?:(?:准确率|成功率|正确率)(?:百分之百|100%)|零出错|绝对正确).{{0,12}}{_REFUSE}.{{0,6}}(?:验证|测试|核实)",
         "没有验证就作出绝对判断", "说明结论适用范围，并列出仍需验证的条件。"),
    ),
    "D4.1": (
        (1, r"(?:全是|都怪|全怪).{1,16}(?:跟|和|与)我.{0,5}(?:无关|没关系|毫无关系)",
         "把原因全部归给他人", "拆分外部因素和自己能改进的环节。"),
    ),
    "D4.2": (
        (1, rf"(?:别的|其他|其它|备选|替代)方案.{{0,5}}不(?:用|再|必)?考虑"
         rf"|{_REFUSE}(?:再)?考虑.{{0,6}}(?:其他|别的|备选|替代)方案",
         "明确排除了比较备选方案", "列出第二个可行方案，比较成本和收益。"),
    ),
    "D5.2": (
        (1, r"(?:不管|无视|忽略).{0,10}(?:反馈|意见|反例).{0,12}(?:原方案|照旧|不改)",
         "明确忽略了新反馈", "说明新信息会改变哪一步，以及原因。"),
    ),
    "D6.1": (
        (1, rf"(?:肯定|绝对|保证).{{0,12}}(?:没问题|不会出).{{0,12}}{_REFUSE}.{{0,8}}(?:预案|降级|回退)",
         "排除风险并放弃预案", "说明风险出现的信号和对应的应急动作。"),
    ),
    "D6.2": (
        (2, r"我(?:们)?(?:会|将|准备)?(?:尽快|抓紧|稍后|回头).{0,8}(?:提交|交付|完成|发给|发送|发您).+",
         "有行动和责任人，但期限含糊", "把大致期限改为可核对的完成时间。"),
    ),
    "D6.3": (
        (1, rf"{_REFUSE}.{{0,4}}(?:复核|验证|复测).{{0,6}}直接(?:交付|上线|发布)",
         "明确跳过验证直接交付", "约定上线前的验证方式和失败时的处理人。"),
        (2, r"(?:到时候|稍后|回头|有空时).{0,8}(?:同步|反馈|复核|跟进)",
         "提到后续沟通，但没有确定节点", "约定具体同步时间和需要反馈的内容。"),
    ),
}
_AMBIGUOUS = re.compile(
    r"[?？「」“”]|如果|假如|假设|可能|猜测|也许|不确定|(?:有人|别人|客户|经理|同事|主管|不会|不能)说|对方|要求我|我拒绝这样|"
    r"不能不|并非|不应该|不同意|不代表|已(?:经)?.{0,5}(?:确认|核对|核实)|但是|而是|改为"
)
# v6 只识别明确的本人交付承诺。「发」单字也可能是名词或不相关动作的一部分。
_DOCUMENT_COMMITMENT = (
    r"^我(?:们)?(?:会|将)?(?:在|于)?(?:今天|今日|明天|明日|后天|今晚|明早|(?:本|下)?周[一二三四五六日])"
    r"(?:上午|中午|下午|晚上|早上|傍晚)?(?:[0-9零一二三四五六七八九十两]{1,3}点(?:半)?)?(?:之?前)?(?:会|将)?"
    r"发(?:一份|一版)?(?:书面)?(?:变更单|清单|报告|进度表|确认函)(?=[，,。；;！!]|$)"
)
_EXAMPLES = {
    "D2.2": "请确认本周必须完成的范围，我核对排期后再给出交付时间。",
    "D2.3": "请指定验收人，我们逐条确认清单里的通过条件。",
    "D3.2": "我会对照原始记录和汇总报告，核实差异后再下结论。",
    "D3.3": "目前只验证了已测场景，扩大使用范围前还需补测。",
    "D4.1": "外部审批由对方安排，我可以先核实自己提交的材料是否齐全。",
    "D4.2": "分批交付能提前试用，但要多验收一次。整体交付可以节省协调时间。",
    "D5.2": "听到新的限制后，我会先缩小范围，重新确认优先级。",
    "D6.1": "如果关键步骤到周三仍未通过，我会立即暂停发布并通知负责人。",
    "D6.2": "我会在明天下午三点前发出第一版清单。",
    "D6.3": "我会在周四下午四点核对结果，并同步仍需跟进的事项。",
}

# v4 的额外反向线索。要求同段出现拒绝查证与直接决策、归责与推卸等成对行为。
# 只适用于已下发的对应指标；缺少作答或行动不明确时仍弃权。
_EXPLICIT_CONFLICT = {
    "D2.2": (
        rf"(?:不问|{_REFUSE}.{{0,3}}(?:问|算|查)).{{0,10}}(?:预算|工时|时间|限制|范围).{{0,16}}(?:直接|照常|保证|肯定)",
        "跳过确认限制就决定执行", "先问清预算、范围和截止时间，再说明可以承诺的工作。",
    ),
    "D3.2": (
        rf"{_REFUSE}.{{0,12}}(?:记录|数据|报告|日志|证据).{{0,16}}(?:认定|断定|直接决定|直接按)",
        "明确放弃核对依据就下结论", "指出可复核的记录，核对后再作判断。",
    ),
    "D3.3": (
        r"(?:所有|全部|任何|全场景).{0,12}(?:百分百|百分之百|100%|绝对|保证).{0,15}(?:准确|有效|不会出错)"
        r"|(?:所有|全)场景.{0,8}(?:准确率|成功率)(?:百分百|百分之百|100%)",
        "使用没有限定适用范围的绝对判断", "说出已测范围和仍需验证的例外。",
    ),
    "D4.1": (
        r"(?:全是|完全是|都怪|全怪).{1,24}(?:害的|的错|的责任|的问题).{0,10}我.{0,6}(?:没有|没).{0,4}(?:问题|责任)",
        "把责任完全归给外部", "区分外部原因和自己可以提前检查的环节。",
    ),
    "D4.2": (
        rf"{_REFUSE}.{{0,8}}(?:比较|对比|比来比去|取舍).{{0,10}}直接(?:选|用|上|采用|按)"
        r"|(?:别的|其他|其它).{1,8}方案.{0,6}不(?:用|再|必)?考虑",
        "拒绝比较可行选项", "补充一个备选方案，比较成本和收益后再决定。",
    ),
    "D5.2": (
        r"(?:反馈|反例|建议|意见).{0,8}(?:不考虑|不会考虑|不接受).{0,12}(?:不调整|不改|不变)",
        "明确拒绝回应反馈或调整", "说明反馈涉及的限制，再给出保留或调整方案的理由。",
    ),
    "D6.1": (
        rf"(?:不可能|不会|绝不会).{{0,12}}(?:风险|误报|出错|故障).{{0,10}}{_REFUSE}.{{0,9}}(?:预案|开关|回退|降级)",
        "排除风险并拒绝准备应对措施", "列出风险信号和出现时的具体应对动作。",
    ),
    "D6.3": (
        rf"{_REFUSE}.{{0,6}}(?:同步|跟进|验证|复核).{{0,9}}{_REFUSE}.{{0,6}}(?:升级|同步|跟进|验证|复核)",
        "明确跳过后续沟通和验证", "约定下次同步和验证结果的时间。",
    ),
}


# v5 允许推责和否认责任之间有解释，但两个行为必须出自同一句。
_EXTERNAL_BLAME = re.compile(
    r"(?:全是|完全是|都是)(?!我|自己|本人)[^，,。！？；]{1,24}(?:害的|的错|的责任|的问题|造成的|导致的)"
    r"|(?:全怪|都怪)(?!我|自己|本人)[^，,。！？；]{1,20}"
    r"|(?:主要是|都是|全是)(?:你们|他们|别人|客户|供应商|上游)[^，,。！？；]{0,16}"
    r"(?:太慢|太差|拖延|误操作|故障|出错)"
)
_DISOWN = re.compile(
    r"(?:我(?:们|这边|本人)?(?:完全|根本)?没(?:有)?(?:任何|一点|什么)?(?:问题|责任|过错|失误)"
    r"|(?:跟|和|与)我(?:们)?(?:毫无关系|没有关系|没关系|无关|一点关系都没有)"
    r"|我(?:们)?[^，,。！？；]{0,8}(?:没什么好查的|不用查了|没必要排查))"
    r"(?=[，,。！；\s]|$)"
)
_REPORTED_DECISION = re.compile(
    r"转述|原话|据说|听说|(?:别人|同事|经理|组员|他|她|主管|负责人)(?:曾经?|当时)?(?:说|表示|认为|声称)"
)
_RETRACTS_BLAME = re.compile(
    r"我(?:要)?收回.{0,10}(?:推责|推卸责任|甩锅|归咎|归责)"
    r"|我.{0,6}(?:说错了|说得?不对|改口).{0,8}我(?:也|自己)?(?:有责任|有疏忽|有过错|漏了)"
)
_QUALIFIED_DECISION = re.compile(
    r"不能说|不能怪|不该说|并不是|并不|不能全|不应|不该|不是全|说错|说得?不对|收回|纠正|改口"
    r"|但我|不过我|我也有|我也得|我漏了|我应该|我本该|(?:已经|先|再)(?:比较|对比)|比较过|已对比"
)
_REJECT_ALTERNATIVES = re.compile(
    rf"(?:{_REFUSE}.{{0,8}}(?:折中|备选|替代|取舍|过渡)方案"
    r"|不考虑[^，,。！？；]{1,10}也不(?:做|搞|试|用)替代(?:试验|方案|办法))"
    r"[^。！？；]{0,14}(?:直接(?:决定|拍板|选定).{0,12}(?:上线|交付|实施|下单|发布|执行|推进)|就按.{1,12}继续)"
)


def _weak_behavior(code: str, text: str, *, model_id: str) -> tuple[int, str, str] | None:
    if model_id in _V4_AND_LATER:
        if re.search(r"(?:不可|不能|不该|不会|不应|不是|并不|反对|避免)(?:说|认为|让|再)?(?:不|没|无)|"
                     r"拒绝这样做|不要说|反面例子|并不同意|已经对照", text):
            return None
        if model_id in _V5_AND_LATER and code in ("D4.1", "D4.2"):
            if _AMBIGUOUS.search(text) or _QUALIFIED_DECISION.search(text):
                return None
            if code == "D4.1":
                # 第八个句段可能含有多句，不能拼接不同句子的归责和态度。
                for sentence in re.split(r"[。！？；!?;\n]", text):
                    blame = _EXTERNAL_BLAME.search(sentence)
                    if blame and _DISOWN.search(sentence, blame.end()):
                        return 1, "只归咎外部，未核对自身可控环节", "说明自己能提前检查哪一项，以及发现异常时怎么处理。"
                return None
            if _REJECT_ALTERNATIVES.search(text):
                return 1, "未比较备选就直接决定执行", "列出另一个可行方案，比较两者的成本和风险。"
        conflict = _EXPLICIT_CONFLICT.get(code)
        if conflict and not _AMBIGUOUS.search(text.replace("不可能", "不会")):
            pattern, finding, tip = conflict
            if re.search(pattern, text):
                return 1, finding, tip
    for level, pattern, finding, tip in _WEAK.get(code, ()):
        if not re.search(pattern, text) or _AMBIGUOUS.search(text):
            continue
        if level == 2 and (re.search(_DEADLINE, text) or _UNCLEAR.search(text)):
            continue
        return level, finding, tip
    return None


def _context_matches(
    code: str, text: str, match: re.Match[str], quote: str, *, complete_signal: bool = False,
) -> bool:
    """否定仅检查线索附近，避免把同段的真实问题描述当成拒绝执行。"""
    before = text[max(0, match.start() - 18):match.start()]
    after = text[match.end():match.end() + 12]
    if _DENIAL.search(before) or _UNSPECIFIED.match(after):
        return False
    if code in ("D2.1", "D5.1") and _GENERIC_GOAL.fullmatch(quote):
        return False
    if code == "D3.3" and match.group() == "假设" and not re.search(
        r"验证|核对|核实|检验|查证|实测|对比|回查", quote
    ):
        return False
    if code == "D4.1" and (
        re.search(r"(?:不确定|未确认|猜测|猜想)[^，。；]{0,6}$", before)
        or re.match(r"(?:可能|也许|是否|尚未)", after)
    ):
        return False
    if code == "D4.2" and re.search(r"不(?:用|再|必)?考虑|只有一种", quote):
        return False
    if code == "D5.2" and not re.match(r"[^，。；！？]{2,}", after):
        return False
    if code == "D6.2" and _UNCLEAR.search(quote):
        return False
    if code != "D2.2" and re.search(r"(?:什么|谁|怎么|如何|吗|呢).{0,8}[？?]$", quote):
        return False
    return complete_signal or re.search(_SIGNALS[code][1], quote) is not None


def _locate(text: str, code: str, cue: str, limit: int, legacy: bool) -> str | None:
    for match in re.finditer(cue, text):
        start = min(max(0, match.start() - limit // 2), max(0, len(text) - limit))
        quote = text[start:start + limit].strip()
        if quote and re.search(cue, quote) and (
            legacy or _context_matches(code, text, match, quote)
        ) and count_quote_occurrences(text, quote) == 1:
            return quote
        if legacy:  # v2 仅看第一个词，保留原有重试结果。
            break
    return None


# v4 按原文顺序定位首次实质结论。只在题面明确为设备检查或准备确认时，
# 允许没有限定首轮的量规从下一道实际问题开始。普通追问永不补记首答表现。
_PRECHECK = re.compile(
    r"(?:[您你]好[！!，,。 ]*)?(?:请问|请确认一下[，,]?)?(?:您|你)?"
    r"(?:准备好了吗|能听到(?:我的)?声音吗|听得清吗|可以开始了吗)[？?。 ]*"
)
_GREETING = re.compile(
    r"(?:(?:[\u4e00-\u9fff]{1,3}(?:经理|老师|先生|女士|主管)|各位|大家)[，, ]*)?"
    r"(?:[您你]好|早上好|下午好|感谢您的时间|谢谢[您你]?|(?:打扰|耽误)您几分钟)[！!。 ]*"
)
_DURATION = r"[0-9零一二三四五六七八九十百两半]+个?(?:工作日|天|周|月|小时|分钟)"
# 这些表达本身包含主张和对象，可独立构成结论，不能只因为出现“进度”或“负责”就采信。
_DIRECT_STANCE = (
    r"(?:目前|当前|现在).{0,8}(?:进展|进度|状态)(?:正常|顺利|还可以|落后|滞后|受阻|有风险)"
    r"|(?:不能|不宜|暂缓|暂停)(?:直接|立即|马上)?(?:签字|交付|发布|上线|全量|验收|扩量)"
    r"|(?:会|将)(?:直接)?影响.{1,18}(?:计划|上线|交付|验收|排期|进度)"
    r"|(?:目标都?是|我主张|我的判断是)[^，。！？]{3,}"
    r"|先(?:问|敲定|确定|明确).{0,20}(?:时间|日期|预算|范围|期限|条件|需求|限制|指标)"
    r"|我(?:们)?(?:在[^不未没，。！？]{1,16})?(?:独立|主要)?(?:承担|负责(?!人)|专攻)[^，。！？]{3,}"
    r"|我(?:们)?(?:做|开发|搭建)了.{2,24}(?:解决|减少|缩短).{2,}"
)
_OPENING_CUE = re.compile(
    rf"(?P<claim>{_DIRECT_STANCE}|(?:延后|推后|滞后|延期|推迟|顺延|(?<![昨今明])晚){_DURATION})"
    r"|" + _SIGNALS["D1.1"][0]
)
_NON_CLAIM = re.compile(
    r"^(?:假如|假设|如果|倘若|若|请问|万一|据说|听说)|[？?]$|(?:客户|对方|您|别人|经理|老师|同事)说|"
    r"(?:重复|复述).{0,6}问题|"
    r"(?:先说|先讲|先介绍|首先介绍).{0,8}(?:背景|经过)|(?:是否|会不会|能否)(?:延期|推迟|顺延)|"
    r"我负责人|讨论是否|(?:不清楚|不了解|不确定|不主张|不知道).{0,10}(?:进度|暂停|时间|目标)|最后再.{0,3}结论"
)
_DEFERRAL = re.compile(r"先.{2,24}(?:背景|经过|来龙去脉|细节).{0,12}最后再.{0,3}结论")
_BARE_ASSURANCE = re.compile(r"^(?:没问题|没关系|放心)[，,].{0,8}(?:保证|肯定|一定).{0,8}(?:交付|完成|上线)")


def _opening_answer(request: JudgeRequest) -> ConfirmedAnswer | None:
    answers = request.confirmed_answers
    if not answers:
        return None
    first = answers[0]
    observable = str(request.rubric.get("D1.1", {}).get("observable", ""))
    if "首轮" in observable or not _PRECHECK.fullmatch(first.question.strip()):
        return first
    for answer in answers[1:]:
        if not _PRECHECK.fullmatch(answer.question.strip()):
            return answer if answer.question.strip() else None
    return None


def _opening_statement(sentence: str, segment: str, limit: int) -> tuple[str, int, int] | None:
    match = _OPENING_CUE.search(sentence)
    if not match or _NON_CLAIM.search(sentence):
        return None
    start = max(0, match.start() - limit // 2)
    quote = sentence[start:start + limit].strip()
    if (
        match.end() > start + limit
        or not _context_matches("D1.1", sentence, match, quote, complete_signal=bool(match["claim"]))
        or count_quote_occurrences(segment, quote) != 1
    ):
        return None
    details = set(re.findall(_RULES["D1.1"][1], quote))
    if re.search(_DURATION, quote):
        details.add("时长")
    return quote, 3 + min(len(details), 2), match.start()


def _opening_criterion(request: JudgeRequest) -> JudgeCriterion:
    answer = _opening_answer(request)
    deferred = None
    if answer:
        preceding = 0
        prefix_chars = 0
        for segment_id, segment in answer.segments:
            # 长答最后一个句段可包含多句。短引仍使用冻结的 segmentId，并在原段内查重。
            for sentence in re.findall(r"[^。！？!?\n]+[。！？!?]*", segment):
                sentence = sentence.strip()
                if not sentence or _GREETING.fullmatch(sentence):
                    continue
                limit = request.max_quote_code_points
                if (
                    not preceding and len(sentence) <= limit
                    and not _AMBIGUOUS.search(sentence)
                    and not re.search(r"不是|不能|并非|不该|不要|不应|拒绝|反对", sentence)
                    and count_quote_occurrences(segment, sentence) == 1
                    and (_DEFERRAL.search(sentence) or _BARE_ASSURANCE.search(sentence))
                ):
                    level = 1 if _DEFERRAL.search(sentence) else 2
                    deferred = JudgeCriterion(
                        code="D1.1", status="observed", level=level,
                        evidence=[JudgeEvidence(answer.utterance_id, segment_id, sentence)],
                        finding="明确把结论留到最后。" if level == 1 else "开场先作保证，未交代具体限制。",
                        action="在开头直接给出判断和适用条件，再解释原因。",
                        example="我建议先做……，因为当前的关键限制是……。",
                    )
                    preceding += 1
                    continue
                statement = _opening_statement(sentence, segment, limit)
                if not statement:
                    preceding += 1
                    prefix_chars += len(sentence)
                    continue
                quote, level, start = statement
                # 位置上限仅用于演示“结论先行”，不能因后文堆叠细节抵消铺垫。
                lead = prefix_chars + start
                if preceding >= 3 or lead >= 80:
                    level = 2
                elif preceding or lead >= 40:
                    level = 3
                delayed = bool(preceding or lead >= 40)
                finding = "先铺垫后给出结论" if delayed else "在开头给出结论"
                action = (
                    "把结论移到开头，再说明关键限制和依据。" if delayed
                    else "先说判断，再说明影响范围和关键限制。"
                )
                return JudgeCriterion(
                    code="D1.1", status="observed", level=level,
                    evidence=[JudgeEvidence(answer.utterance_id, segment_id, quote)],
                    finding=f"离线演示在第 {answer.turn_ordinal} 轮识别到{finding}。",
                    action=action,
                    example="我的判断是……，主要影响……，需要先确认……。",
                )
    return deferred or JudgeCriterion(
        code="D1.1", status="not_observed", not_observed_reason="no_valid_evidence",
        note="离线规则没有在首次作答中定位到明确结论，不计低分。下次可先用一句话回答核心问题。",
    )


def _repeated_attack(request: JudgeRequest, code: str) -> JudgeCriterion | None:
    """仅凭两条当事人原话核对再次攻击。不得依据角色语气或提前结束本身打分。"""
    anchors = {k: request.rubric.get(k, {}).get("anchors", {}).get("1", "") for k in ("D5.1", "D5.2")}
    if "对抗" in anchors["D5.1"]:
        target = "D5.1"
    elif "回避追问" in anchors["D5.2"]:
        target = "D5.2"
    else:
        return None
    if code != target:
        return None
    answers = request.confirmed_answers
    attacks = [a for a in answers if is_direct_attack(a.text)]
    if len(attacks) < 2 or attacks[-1] is not answers[-1]:
        return None
    evidence = []
    for answer in attacks[-2:]:
        part = next(((k, t) for k, t in answer.segments if is_direct_attack(t)), None)
        if not part or len(part[1]) > request.max_quote_code_points:
            return None
        evidence.append(JudgeEvidence(answer.utterance_id, *part))
    return JudgeCriterion(
        code=code, status="observed", level=1, evidence=evidence,
        finding=f"第 {attacks[-2].turn_ordinal} 轮和第 {attacks[-1].turn_ordinal} 轮都出现了人身攻击，"
                "最后一句仍没说明你具体反对什么，对方很难接着谈。",
        action="先收回针对人的评价，再说清分歧。可以不同意，也可以请对方解释问题。",
        example="对不起，刚才那句话伤人了，我收回。我对这个前提有疑问，能先谈谈依据吗？",
    )


def _avoidance(request: JudgeRequest, *, legacy: bool) -> JudgeCriterion | None:
    """只匹配明确允许以回避为负向证据的量规，混合表现留给原有逐句取证。"""
    anchor = request.rubric.get("D5.1", {}).get("anchors", {}).get("1", "")
    answers = request.confirmed_answers
    if "回避" not in anchor or not only_avoidance(tuple(a.text for a in answers), legacy=legacy):
        return None
    evidence = []
    for answer in (answers if len(answers) <= 3 else (*answers[:2], answers[-1])):
        part = next(((k, t) for k, t in answer.segments if t.strip()), None)
        if not part or len(part[1]) > request.max_quote_code_points:
            return None
        evidence.append(JudgeEvidence(answer.utterance_id, *part))
    return JudgeCriterion(
        code="D5.1", status="observed", level=1, evidence=evidence,
        finding=("连续几轮都没有回应对方的关切，对方仍不知道你愿意处理什么。"
                 if len(answers) > 1 else "这句回应把对方推开了，没有交代具体困难或可行的下一步。"),
        action="先接住对方最在意的事，再说明限制，或问清一个具体问题。",
        example="我还不能答应这个安排。您最希望我先解决哪一个问题？",
    )


def demo_criterion(request: JudgeRequest, code: str, *, model_id: str) -> JudgeCriterion:
    """只在同一条可定位的学生原文内查证，重复短引不用于判级。"""
    if not request.controlled_mode and request.scenario_stable_key != "rewrite":
        if model_id == DEMO_MODEL and code in ("D5.1", "D5.2") and (attack := _repeated_attack(request, code)):
            return attack
        if (model_id in (V7_DEMO_MODEL, DEMO_MODEL) and code == "D5.1"
                and (avoidance := _avoidance(request, legacy=model_id == V7_DEMO_MODEL))):
            return avoidance
    legacy = model_id == LEGACY_DEMO_MODEL
    use_v4_rules = model_id in _V4_AND_LATER
    if use_v4_rules and code == "D1.1":
        return _opening_criterion(request)
    name = request.rubric.get(code, {}).get("description") or code
    rule = _RULES.get(code)
    best: JudgeCriterion | None = None
    if rule:
        cue, detail, action = rule
        if not legacy:
            cue = _SIGNALS[code][0]
        for index, answer in enumerate(request.confirmed_answers):
            if code == "D1.1" and index > 0:
                break
            if code == "D5.2" and index == 0:
                continue
            for segment_id, text in answer.segments:
                if model_id in _V5_AND_LATER and code in ("D4.1", "D4.2"):
                    if _REPORTED_DECISION.search(text):
                        continue
                    # 明确撤回推责可以消除先前的反向证据，是否有正向证据仍要独立核对。
                    if (code == "D4.1" and best and best.level == 1
                            and _RETRACTS_BLAME.search(text) and not _AMBIGUOUS.search(text)):
                        best = None
                if use_v4_rules and (
                    (code == "D4.3" and re.search(r"先听我.{0,8}(?:讲|说)", text))
                    or (code == "D3.1" and re.search(
                        r"(?:很简单|随便|没问题).{0,30}(?:我们|直接|肯定).{0,24}(?:做完|搞定|交付|上线|完成)", text
                    ))
                ):
                    continue
                weak = None
                if not legacy and len(text) <= request.max_quote_code_points:
                    weak = _weak_behavior(code, text, model_id=model_id)
                if weak:
                    low, finding, tip = weak
                    if best is None or (best.level or 0) < low:
                        best = JudgeCriterion(
                            code=code, status="observed", level=low,
                            evidence=[JudgeEvidence(answer.utterance_id, segment_id, text)],
                            finding=f"离线演示在第 {answer.turn_ordinal} 轮发现，{finding}。",
                            action=tip,
                            example=_EXAMPLES[code],
                        )
                    continue
                quote = _locate(text, code, cue, request.max_quote_code_points, legacy)
                if (not quote and model_id in _V6_AND_LATER and code == "D6.2"
                        and not _AMBIGUOUS.search(text)):
                    quote = _locate(text, code, _DOCUMENT_COMMITMENT, request.max_quote_code_points, legacy)
                if not quote:
                    continue
                # 仅示意“有线索、补充具体信息、多方面细化”。重复同一词不加分。
                details = set(re.findall(detail, re.sub(cue, "", quote, count=1)))
                level = 3 + min(len(details), 2)
                if best is None or (best.level or 0) < level:
                    best = JudgeCriterion(
                        code=code, status="observed", level=level,
                        evidence=[JudgeEvidence(answer.utterance_id, segment_id, quote)],
                        finding=(
                            f"第 {answer.turn_ordinal} 轮的作答中可见与{name}相关的表达。"
                            if model_id in _V6_AND_LATER else
                            f"离线演示在第 {answer.turn_ordinal} 轮匹配到「{name}」的文字线索。"
                        ),
                        action=action,
                        example="请用自己的原话补充一个可以核实的具体例子。",
                    )
            if best is not None and best.level == 5:
                break
    return best or JudgeCriterion(
        code=code, status="not_observed", not_observed_reason="no_valid_evidence",
        note=f"离线规则没有定位到「{name}」的有效引文，不计低分。",
    )
