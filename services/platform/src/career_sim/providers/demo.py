"""本机演示专用。只展示可解释的文字线索，不能代替经验证的评分模型。"""
from __future__ import annotations

import re

from career_sim.providers.base import JudgeCriterion, JudgeEvidence, JudgeRequest
from career_sim.textutil import count_quote_occurrences

DEMO_MODEL = "mock-judge-demo-v2"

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


def demo_criterion(request: JudgeRequest, code: str) -> JudgeCriterion:
    """只在同一条可定位的学生原文内查证，重复短引不用于判级。"""
    name = request.rubric.get(code, {}).get("description") or code
    rule = _RULES.get(code)
    best: JudgeCriterion | None = None
    if rule:
        cue, detail, action = rule
        for index, answer in enumerate(request.confirmed_answers):
            if code == "D1.1" and index > 0:
                break
            if code == "D5.2" and index == 0:
                continue
            for segment_id, text in answer.segments:
                limit = request.max_quote_code_points
                match = re.search(cue, text)
                if not match:
                    continue
                start = min(max(0, match.start() - limit // 2), max(0, len(text) - limit))
                quote = text[start:start + limit].strip()
                if not quote or count_quote_occurrences(text, quote) != 1 or not re.search(cue, quote):
                    continue
                # 仅示意“有线索、补充具体信息、多方面细化”。重复同一词不加分。
                details = set(re.findall(detail, re.sub(cue, "", quote, count=1)))
                level = 3 + min(len(details), 2)
                if best is None or (best.level or 0) < level:
                    best = JudgeCriterion(
                        code=code, status="observed", level=level,
                        evidence=[JudgeEvidence(answer.utterance_id, segment_id, quote)],
                        finding=f"离线演示在第 {answer.turn_ordinal} 轮匹配到「{name}」的文字线索。",
                        action=action,
                        example="请用自己的原话补充一个可以核实的具体例子。",
                    )
            if best is not None and best.level == 5:
                break
    return best or JudgeCriterion(
        code=code, status="not_observed", not_observed_reason="no_valid_evidence",
        note=f"离线规则没有定位到「{name}」的有效引文，不计低分。",
    )
