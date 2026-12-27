"""普通练习中的角色反应。只看已确认作答，不新增情景事实或更换题目。"""

from __future__ import annotations

import re

from career_sim.domain.actor_output import repeats_question
from career_sim.domain.engagement import Confrontation, TurnSignal, assess_dialogue, confrontation
from career_sim.providers.answer_focus import answer_probe
from career_sim.providers.base import ActorRequest
from career_sim.providers.dialogue import resumed_question
from career_sim.providers.stance import Cue, wording_cue

ROLE_RESPONSE = (
    "\n想想对方刚才哪句话让你安心、疑惑或不快，顺着当下的关系接话。"
    "合理拒绝、简答和澄清都很正常。interaction 只供揣摩，不念标签或表演动作。"
    "分清原话、转述和更正，别把自己的问题或期待说成对方的承诺。"
)

# 仅 line 用于本机。模型收到的是角色立场和这一刻的顾虑，可以自己选措辞。
_LIMITS = {
    "客户": {
        "warning": Cue("恼火", "被当面冒犯，质疑还能否合作。给对方一次重新说的机会，先不谈业务。",
                       "等一下，我找你是来解决问题的。连起码的尊重都没有，我怎么放心跟你合作？"),
        "ended": Cue("失去耐心", "已提醒过，对方再次人身攻击。结束这次沟通，表明会要求换人对接。",
                     "我已经说过了，得互相尊重。今天就谈到这里，我会要求你们换个人跟我对接。"),
        "apology": Cue("仍有芥蒂", "听到了道歉，愿意再谈，但还不确定之后会不会被认真对待。",
                       "道歉我听到了。说实话我心里还有点堵，但我愿意听你接着说。"),
        "rebuilding": Cue("略微松动", "回应具体做法如何影响你对合作的信心，尚未兑现的事留待核实。",
                          "这下我心里有点底了。"),
        "guarded": Cue("有戒心", "之前受过冒犯，耐心有限。看对方这次说了什么，不必一直翻旧账。",
                       "我还愿意谈，不过这回我想听个实在的说法。"),
        "listening": Cue("愿意听", "听过道歉了，回应对方这次的疑问，合作能否放心还得看后续。",
                         "行，咱们慢慢说。"),
        "thawing": Cue("放松了些", "对方道过歉，也开始跟进了。可以谈谈自己的真实顾虑，不必重提冒犯。",
                       "行，那我就直说了。"),
    },
    "面试官": {
        "warning": Cue("冷下来", "可以接受质疑，不能接受被辱骂。暂停提问，给一次重新表达的机会。",
                       "你可以质疑我的问题，但不能这样骂人。再有一次，我会结束面试。"),
        "ended": Cue("冷淡", "已提醒过，对方再次人身攻击。终止这场面试，不宣布录用与否。",
                     "我已经给过你重新表达的机会了。这次面试到此为止。"),
        "apology": Cue("克制", "收下道歉，给对方一次重新表达的机会，先不出新问题。",
                       "我接受你的道歉。对我的问题有不同看法，可以直接讲，我听着。"),
        "rebuilding": Cue("审慎", "对方开始讲具体做法，留意其后续表达是否一致，不作录用判断。",
                          "嗯，这回我听明白了。"),
        "guarded": Cue("保持距离", "对刚才的言辞仍有保留，给对方空间说清自己的判断。",
                       "我们继续。我想听你自己是怎么考虑的。"),
        "listening": Cue("克制", "已经听过道歉，给对方解释的空间，留意能否平和交流。",
                         "嗯，我听着。"),
        "thawing": Cue("专注", "对方道过歉，后续也有了具体内容。顺着这个细节追问，别再回头谈态度。",
                       "我们顺着这个思路谈。"),
    },
    "项目经理": {
        "warning": Cue("严厉", "允许直接反对，不容许冲人发火。先让对方把矛头转回事上。",
                       "打住。冲我发火解决不了问题。你反对哪一点，咱们就说哪一点，别骂人。"),
        "ended": Cue("严肃", "已提醒过，对方再次人身攻击。暂停讨论，未决事项改为书面沟通。",
                     "我提醒过你，别冲人来。今天的讨论先暂停，剩下的事改用书面沟通。"),
        "apology": Cue("暂时平静", "听到了道歉，留点空间让对方把原来的意思说清楚。",
                       "行，刚才的事先放一放。你把原来想说的说完吧。"),
        "rebuilding": Cue("缓和", "认可对方重新接手，回到如何落实，不默认已经解决。",
                          "行，这就好谈了。"),
        "guarded": Cue("严肃", "仍在意能不能一起把事往下做，留意对方是在回避还是回到问题上。",
                       "我愿意听你的意见，咱们就事论事。"),
        "listening": Cue("平静", "接受了道歉，听听对方打算怎么接手，不重复要求表态。",
                         "好，咱们接着说正事。"),
    },
}
Reaction = TurnSignal | Cue | Confrontation


def reaction_signal(request: ActorRequest, *, window: int = 8) -> Reaction | None:
    if request.controlled_mode or not request.confirmed_answers:
        return None
    recent = request.confirmed_answers[-window:]
    conflict = confrontation(request.confirmed_answers[request.boundary_start:][-window:], request.role_name)
    if conflict.active:
        return conflict
    signal = assess_dialogue(recent)[-1]
    if not signal.streak:
        cue = wording_cue(recent, request.role_name, closing=request.closing)
        if cue and (cue.challenge or signal.kind == "neutral"):
            return cue
    return signal if signal.kind != "neutral" else None


def interaction(signal: Reaction, *, answers: tuple[str, ...] = ()) -> dict[str, str]:
    """传给模型的全是固定提示，不拼接原文、历史窗口外信息或评分。"""
    if isinstance(signal, Confrontation):
        cue = _LIMITS[signal.role][signal.stage]
        if signal.stage == "rebuilding" and not signal.apologized:
            guarded = _LIMITS[signal.role]["guarded"]
            return {"tone": guarded.tone, "response": "接住这次的具体做法，但对方还没有道歉。" + guarded.direction}
        if signal.paused:
            history = "对方道过歉，但" if signal.apologized else "之前的冒犯还让你介意，"
            response = {
                "deflection": "又问起你的情绪。可以直说你的感受。",
                "punctuation": "这次只有标点，你不知道对方想说什么。",
                "hostility": "说话还是带刺，表明你的态度。",
                "dismissal": "又在推开话题，说说你为什么难以继续谈。",
            }[signal.kind]
            return {"tone": cue.tone, "response": history + response + "先不回到业务。"}
        if signal.stage == "guarded" and signal.apologized:
            cue = _LIMITS[signal.role]["thawing" if signal.actions else "listening"]
        return {"tone": cue.tone, "response": cue.direction}
    if isinstance(signal, Cue):
        return {"tone": signal.tone, "response": signal.direction}
    if signal.kind == "repair":
        return {"tone": "缓和", "response": "放下刚才的不快，回应这次解释或行动具体消除了哪点顾虑。"}
    if signal.kind == "constructive":
        return {"tone": "有保留地认可", "response": "指出哪点让你更放心或愿意继续谈，仍需核实的别当成已落实。"}
    if signal.kind == "boundary":
        return {"tone": "理解但仍有顾虑", "response": "回应对方的实际限制，围绕替代办法谈尚未解决的风险。"}
    if signal.kind == "hostility":
        return {"tone": "生气但克制", "response": "明确要求尊重，给对方重新表述的机会，不还击也不假装同意。"}
    tone = ("平和", "介意", "明显不满", "明确界限")[signal.tension]
    if signal.kind == "punctuation":
        # 之前的推拒也会增加紧张程度，但不能把第一个问号当成连续发问号。
        marks = 0
        for turn in reversed(assess_dialogue(answers)):
            if turn.kind != "punctuation":
                break
            marks += 1
        if (marks or signal.streak) == 1:
            tone = "困惑" if signal.streak == 1 else "不悦又困惑"
            response = "刚收到一个标点，先弄清对方哪里没听懂，不断定有恶意。"
        elif (marks or signal.streak) == 2:
            response = "又只回了标点。耐心在消磨，直说这样很难沟通，不重复上一问。"
        else:
            response = "连续只发标点。别再追问，简短表明你愿意等对方开口，保留刚才的不快。"
    elif signal.kind == "deflection":
        response = "对方问起你的情绪。顺着上句说自己还在不在意、为什么，别突然若无其事。"
    else:
        response = "连原因都不说就推开，让你觉得被敷衍。直接说这句话让你介意的地方及其影响，不替对方圆场。"
    return {"tone": tone, "response": response + "不要顺口答应或假装对方给出了方案。"}


# 对已经选中的复合追问只保留一个切入点。题文变动后回到发布文本。
_SHORT_QUESTIONS = {
    "probe.req.restate": ("这个看板", "这个看板先帮谁解决什么问题？"),
    "probe.req.users": ("权限限制", "是看板的查看权限还没说清楚吗？"),
    "probe.req.acceptance": ("验收标准", "你是想问验收到底按什么标准吗？"),
    "probe.req.cause": ("内部拍板", "梳理口径这事你们能不能接，能给我个明确答复吗？"),
    "probe.req.steps": ("什么顺序", "你还愿意谈第一步怎么做吗？"),
    "probe.req.boundary": ("估算工期", "估算工期到底卡在哪儿？"),
    "probe.req.confirm": ("确认材料", "确认材料的事还谈吗？"),
}
_TOPIC = re.compile(
    r"验收|权限|交付|时间|安排|方案|限制|工时|团队|分工|证据|记录|改动|口径|瓶颈|影响|"
    r"风险|预算|合同|需求|责任|步骤|期限|进度|结果|客户|指标|目标|优先级|成本|排期|范围|截图|排查|验证"
)


def reaction_question(request: ActorRequest, signal: Reaction | None) -> str | None:
    question = request.probe_text
    if isinstance(signal, Confrontation):
        if request.closing or signal.streak or signal.paused or signal.stage == "apology":
            return None
        resumed = resumed_question(request)
        # 已说清分工、期限等内容时，优先保留只询问缺项的追问。
        dashboard_opening = (request.probe_candidates == ("probe.req.restate",)
                             and resumed == "这个看板首先要帮谁解决什么问题？哪些信息得由我来确认？")
        if resumed != question and not dashboard_opening:
            return resumed
        probe = answer_probe(request)
        if (not probe and dashboard_opening
                and any("业务趋势" in q for q in request.presented_questions)
                and re.search(r"(?:^|[。，])我先确认(?:一下|下)?管理层想看什么[。？?]?$", request.confirmed_answers[-1])):
            return "我想让管理层一眼看出变化，别对着一堆数字找半天。你还想跟我确认什么？"
        return probe or resumed
    if not signal or not signal.streak:
        return answer_probe(request) or question
    if not question or isinstance(signal, Cue):
        return question
    if len(request.probe_candidates) == 1:
        short = _SHORT_QUESTIONS.get(request.probe_candidates[0])
        if short and short[0] in question:
            if signal.kind == "dismissal" and request.probe_candidates[0] == "probe.req.restate":
                return "是时间排不开，还是看板的用途没说清楚？"
            return short[1]
    if signal.streak >= 3:
        # 只借用题文中出现的主题，不带入“按你选的方案”等未成立的前提。
        topic = _TOPIC.search(question)
        if topic or request.prewritten_text or len(question) > 20:
            subject = f"{topic[0]}这部分" if topic else "这里"
            if signal.streak == 3:
                return f"{subject}你想让我再说明哪一点？"
            if signal.streak == 4:
                return f"{subject}你能给我一个明确答复吗？"
            if signal.streak == 5:
                return f"{subject}你还想继续谈吗？"
            if signal.streak == 6:
                return f"{subject}有什么具体困难吗？"
            return f"{subject}还有哪一点没说清楚？"
    first, mark, _ = question.partition("？")
    return first + mark


_PAUSING = re.compile(
    r"不(?:再)?(?:追问?|往下|问|猜|接|催)(?:了|[，。！,]|$)|等你(?:愿意|开口|想|说)|(?:想|方便)开口|愿意说|先缓缓"
)
# 提出澄清、承认自己没讲清或在等解释，都可以是正常的接话，不强求点名“问号”或情绪。
_SEEKING_CLARITY = re.compile(
    r"摸不着头脑|卡(?:在|住|哪)|没(?:听|看|说|讲|得到|收到|回答|明白)|不(?:清楚|确定|明白|理解|懂)|"
    r"困惑|疑惑|哪(?:里|儿|句|一点).{0,6}(?:没|不)|能.{0,4}(?:说说|讲讲|解释|说清)"
)


def missed_reaction(signal: Reaction, text: str, answer: str) -> bool:
    """对没有给出新方案的回合，拒收机械同意、替人发言或只复述题文的回复。"""
    if isinstance(signal, Cue):
        if signal.referred and signal.challenge and not re.search(
            r"风险|不能|不同意|不接受|不放心|不行|不妥|不支持|不赞成|担心|反对|太冒险|不敢|别让|不该|别再|别把|不可|不够|太激进|不能再|不合适|谁敢|不允许", text,
        ):
            # 不能把对方的全量方案直接说成双方都同意回滚。
            return True
        return signal.challenge and (
            not text.strip(" \r\n。") or bool(re.search(
                r"那就这么定|就照这个办|按你说的办|我完全同意|^(?:好[的吧]?|行|可以|没问题)[，,。!！].{0,5}(?:那就|就按|我放心)",
                text,
            ))
        )
    if isinstance(signal, Confrontation):
        if signal.ended or not (signal.streak or signal.paused):
            return False
    elif not signal.streak:
        return False
    text = text.strip(" \r\n。")
    # “行，那我先不追了”是在让步。只放行表示暂停的语气词，后文仍检查有无擅自确认。
    pausing = signal.kind == "punctuation" and _PAUSING.search(text)
    if pausing:
        text = re.sub(r"^(?:行|好[吧的]?)[，,。!！]", "", text)
    if not text or re.search(
        r"^(?:好[的吧]?|行|可以|没问题|收到|明白)[，,。!！]|"
        r"(?:分工|分法|安排|方案).{0,6}(?:我认[。了]|我同意|听着行|没问题)|"
        r"[你您](?:们)?(?:刚才|刚刚|所)?(?:说|问|提|提到|提出|建议)的(?:这|分工|分法|方案|安排)|"
        r"(?:就照这个办|就这么定|按你们?说的办|我同意|按这个方案)",
        text,
    ):
        return True
    for quote in re.findall(r"[你您](?:们)?(?:刚才|刚刚|所)?(?:说|问|提到|建议|提出)的?[「『“‘]([^」』”’]+)", text):
        if quote not in answer:
            return True
    if isinstance(signal, Confrontation):
        if (signal.stage == "warning" and re.search(r"没(?:有)?(?:听|看)(?:清|到|见)|能不能再说一遍|刚才说了什么", text)
                and not re.search(r"尊重|语气|礼貌|冒犯|措辞|人身|骂|不舒服|生气|冷静|这种话|这样说|攻击|态度", text)):
            return True
        # 给不同口气留空间。拦住无视冒犯继续要求业务细节、单方面直接散场的情况。
        return bool(
            _TOPIC.search(text) and re.search(r"什么时候|何时|具体|怎么(?:安排|做)|谁来|多久", text)
            or re.fullmatch(r"(?:今天|这次|本次)?(?:的)?(?:面试|讨论|沟通)?(?:到此结束|到此为止|就到这里|结束)", text)
        )
    if signal.kind == "hostility":
        return not re.search(r"尊重|语气|说话|态度|措辞|接受|攻击|骂|冷静|不舒服|生气|到此为止", text)
    if signal.kind == "punctuation":
        return not pausing and not _SEEKING_CLARITY.search(text) and not re.search(
            r"问号|标点|符号|无法|没法|不满|不耐烦|着急|生气|难以|先停|再说一遍|明确答复|"
            r"很难沟通|等你|想好.{0,3}再说",
            text,
        )
    if signal.kind == "deflection":
        return not re.search(r"气|急|火|恼|情绪|脾气|介意|不满|意外|在意|不舒服|不高兴|不快|失望|难受", text)
    if signal.kind == "dismissal":
        if re.search(r"^(?:不用安排|不安排就不安排|那就不安排|行[，,]那先不安排)", text):
            return True
        return not _SEEKING_CLARITY.search(text) and not re.search(
            r"不想|不愿|不接|拒绝|推脱|推给|不做|不管|难处|原因|理由|排不开|难以|没法|"
            r"生气|着急|急着|意外|介意|不满|担心|失望|不舒服|不合适|尊重|态度|敷衍|难办|为难|不高兴",
            text,
        )
    return False


def _script_line(request: ActorRequest, signal: TurnSignal) -> str:
    interview = "面试" in request.role_name
    manager = "项目经理" in request.role_name
    if signal.kind == "repair":
        return "谢谢你把话说开。现在我更明白你的考虑了。"
    if signal.kind == "boundary":
        return "我理解你有实际困难。能先做哪些事，咱们就从那里谈。"
    if signal.kind == "hostility":
        if signal.streak > 1:
            return "先停一下。要是不能互相尊重，这事就谈不下去了。"
        if interview:
            return "这个语气让我有点意外。对面试问题有意见，可以直接提。"
        if manager:
            return "我听出来你有火气。咱们就事论事，别用这种语气。"
        return "这话让我很不舒服。意见可以不同，起码得互相尊重。"
    if signal.kind == "constructive":
        if interview:
            return "我能看出你考虑到了对方的顾虑。"
        if manager:
            return "有了具体的做法，我对接下来的安排放心一些了。"
        return "你愿意把我担心的事放在前面处理，我放心一些了。"
    if signal.kind == "punctuation":
        mark = "问号" if re.search(r"[?？]", request.confirmed_answers[-1]) else "标点"
        if signal.streak == 1:
            return f"我只看到{mark}，不清楚你对哪一点有疑问。"
        if signal.tension < 3:
            return f"只收到{mark}，我有点着急了。"
        if signal.streak <= 3:
            return f"只回{mark}，我没法知道你卡在哪里。"
        if signal.streak == 4:
            return f"光回{mark}，我真有点不耐烦了。"
        if interview:
            return f"先停一下。只看{mark}我没法了解你的想法。"
        return f"先停一下。我不能把{mark}当成你同意了。"
    if signal.kind == "deflection":
        if interview:
            return "生不生气倒是其次。我更在意你为什么没正面回应。"
        if manager:
            return "是有些不满。我还得做判断，不能一直猜你的意思。"
        if signal.streak == 1:
            return "我有点意外，没想到你会先问我生不生气。"
        return "是有点生气。刚才的事还没说清楚，倒先问起我的脾气了。"
    if signal.streak > 1:
        return "连个原因都听不到，我很难再谈下去。"
    if interview:
        return "这个回应让我有些意外，我没听出你这么做的理由。"
    if manager:
        return "你这么一说，我有点担心接下来谁来跟进。"
    if "不想安排" in request.confirmed_answers[-1]:
        if any("下个月" in fact and "管理层" in fact and "看板" in fact for fact in request.allowed_facts):
            return "下个月管理层就要看，你只说「不想安排」，我确实有点着急。"
        return "你只说「不想安排」，我这边连原因都没听到，确实有点着急。"
    return "我还等着个说法，听到你这么回，确实有点着急。"


def _stalled_line(request: ActorRequest, signal: TurnSignal) -> str:
    """只接住眼前的反应。既不替对方猜方案，也不借用下一道业务题。"""
    asked = set(request.presented_questions)
    line = _script_line(request, signal)
    if request.closing:
        if signal.streak > 1:
            line = {
                "punctuation": "最后只收到标点，我还是没弄明白你的意思。",
                "deflection": "说到底，我介意的是咱们一直没能谈回正事。",
                "hostility": "这种说话方式我接受不了，再谈下去只会更僵。",
                "dismissal": "你一直不愿意讲原因，我也很难再往下谈了。",
            }[signal.kind]
        return line + ("今天的面试就到这里。" if "面试" in request.role_name else "今天先谈到这里。")

    if signal.kind == "punctuation":
        question = {
            1: "是我哪句话没说清楚？",
            2: "你是没听懂，还是有不同意见？",
            3: "能说个关键词吗？",
            4: "能给我个明确的说法吗？",
            5: "等你愿意说了，我再听。",
        }.get(signal.streak)
        again = (
            "我没看懂。你能用一句话告诉我你在问什么吗？",
            "我不确定你是不是还在听。能回我句话吗？",
            "光看标点再猜下去也没用。等你能说清楚了，我再听。",
            "看着这串标点，我也不知道该怎么接了。",
            "我没法从符号里猜出你的态度。咱们先缓缓。",
            "要是刚才没听清，直接告诉我就行。",
        )
    elif signal.kind == "deflection":
        question = "你为什么这么问？"
        again = (
            "我已经说过我的感受了。现在能说说你为什么在意这个吗？",
            "追着问我生不生气，倒让我更不舒服了。",
            "我现在有点恼火。你有什么意见，能直接提吗？",
            "我不想围着我的脾气打转。你还愿意聊刚才的事吗？",
            "我有情绪，也愿意听。你想说什么？",
            "我的态度已经很明确了，没必要反复试探我会不会发火。",
        )
    elif signal.kind == "hostility":
        question = "我刚才哪句话让你不舒服了？"
        again = (
            "我知道你烦了。能不能换个语气，把原因讲清楚？",
            "我也有点生气了。咱们先缓口气。",
            "你可以反对我的意见，但这态度我接受不了。",
            "这样说话只会越说越僵。我们能好好谈吗？",
            "我不想跟你吵，等你冷静些再说。",
            "起码得有点互相尊重，我才知道怎么接着聊。",
        )
    else:
        answer = request.confirmed_answers[-1]
        if "面试" in request.role_name:
            question = "是这个问题不方便回答吗？"
        elif "自己" in answer or "随便" in answer:
            question = "你的意思是要我自己处理吗？"
        elif "项目经理" in request.role_name or "关我" in answer or "不管" in answer:
            question = "你觉得这件事不该由你来接吗？"
        else:
            question = "是现在抽不开身，还是有什么顾虑？"
        again = (
            "我能接受你有难处，可至少让我知道为什么吧？",
            "你一直把话推回来，我连原因都没听到。",
            "我有点失望。你是暂时不方便，还是压根不愿意谈？",
            "要是觉得我哪里不合适，你也可以直接提。",
            "我不想再绕了。你愿意给个理由吗？",
            "这样敷衍下去挺没意思的。我等你把话说开。",
        )
    if question and not repeats_question(question, asked) and not any(line in previous for previous in asked):
        return line + question
    return next((reply for reply in again if not repeats_question(reply, asked)), line)


def _paused_line(request: ActorRequest, signal: Confrontation) -> str:
    """已经设过界限，只回应当下的反应，不反复要求道歉或假定用户想离场。"""
    if signal.kind == "deflection":
        line = {
            "客户": "当然生气。我要的是好好商量，你刚才那样说我，我心里很不舒服。",
            "面试官": "我当然会介意。我更在意的是，你怎么处理刚才的分歧。",
            "项目经理": "我有火气，但我想把事情说清楚，不想跟你吵。",
        }[signal.role]
    elif signal.kind == "punctuation":
        mark = "问号" if re.search(r"[?？]", request.confirmed_answers[-1]) else "标点"
        before = "你刚才道了歉，我听到了。" if signal.apologized else "刚才那句话我还介意。"
        if signal.actions:
            before = "刚才咱们已经谈得挺明白了。"
        line = before + f"现在只回个{mark}，我不太明白你的意思。"
    elif signal.kind == "hostility":
        line = "听得出你很不耐烦。我也不想吵架，咱们能不能好好说话？"
    else:
        line = "你有难处可以直说。这样把我推回来，我还真不知道该怎么接。"
    asked = set(request.presented_questions)
    for candidate in (
        line,
        "我的态度刚才已经说清楚了。我想听听你是怎么想的。",
        "你是没听明白，还是不愿意接着谈？",
        "要是我哪句话让你不舒服，你也可以直说。",
        "我有点没耐心了。这样来回猜没什么用。",
        "你要是需要时间想，我可以等一等。",
        "你还愿意好好聊吗？",
    ):
        if not repeats_question(candidate, asked):
            return candidate
    return "我还在等你把话说清楚。"


def _conflict_reply(request: ActorRequest, signal: Confrontation) -> str:
    role = signal.role
    line = _LIMITS[role][signal.stage].line
    if signal.ended:
        return line
    if request.closing:
        last = {
            "warning": "这种说法我不能接受。",
            "apology": "我听到了你的道歉，希望以后有分歧能好好说。",
            "rebuilding": "你后来愿意说具体的做法，这让我踏实了些。",
            "guarded": "说实话，我对这次沟通还是有些遗憾。",
        }[signal.stage]
        if signal.stage == "guarded" and signal.apologized and not signal.paused:
            last = "后来咱们能把事情说开，我心里踏实多了。" if signal.actions else "谢谢你后来愿意好好谈。"
        return last + ("今天的面试就到这里。" if role == "面试官" else "今天先谈到这里。")
    if signal.stage == "warning":
        if repeats_question(line, set(request.presented_questions)):
            line = "刚才咱们已经能好好谈了。怎么又冲着人来了？"
        return line
    if signal.stage == "apology":
        asked = set(request.presented_questions)
        if not repeats_question(line, asked):
            return line
        once = "道歉我已经听到了。没关系，慢慢说，我等你。"
        return "咱们可以往下聊了。" if repeats_question(once, asked) else once
    if signal.paused:
        return _paused_line(request, signal)
    if signal.stage == "guarded" and signal.apologized:
        line = _LIMITS[role]["thawing" if signal.actions else "listening"].line
    if signal.kind == "boundary" and not signal.apologized:
        line = "谢谢你把难处说清楚。刚才那句话我还介意，但咱们可以继续谈。"
    elif signal.stage == "rebuilding" and not signal.apologized:
        line = "谢谢你说得具体些了。刚才的事我还介意，不过这件事咱们可以接着谈。"
    elif signal.stage == "rebuilding" and signal.actions > 1:
        line = "你接着往下说，我心里比刚才踏实些了。" if role == "客户" else "这一步我也听明白了。"
    else:
        cue = wording_cue(request.confirmed_answers, request.role_name, closing=request.closing)
        if cue and (cue.challenge or signal.stage == "rebuilding"):
            line = cue.line
    question = reaction_question(request, signal)
    if question and any(line in previous for previous in request.presented_questions):
        line = {
            "客户": "我心里还有点疙瘩，先说眼前这件事吧。",
            "面试官": "我们先只谈这件事本身。",
            "项目经理": "有分歧可以，咱们别再冲人来。",
        }[role] if not signal.apologized else ""
        if line and any(line in previous for previous in request.presented_questions):
            line = ""
    return line + (request.prewritten_text or "") + (question or "")


def scripted_response(request: ActorRequest, *, follow_up: str | None = None) -> str | None:
    """本地及模型输出不合格时的固定回应。保留必要披露，不回显作答原文。"""
    signal = reaction_signal(request, window=len(request.confirmed_answers))
    if isinstance(signal, Confrontation):
        result = _conflict_reply(request, signal)
        return result if len(result) <= request.max_reply_chars else None
    if request.boundary_pause and isinstance(signal, TurnSignal) and signal.streak:
        result = _stalled_line(request, signal)
        return result if len(result) <= request.max_reply_chars else None
    if not (request.closing or request.probe_text):
        return None
    probe = answer_probe(request) if not signal or not signal.streak else None
    if not signal:
        return (request.prewritten_text or "") + probe if probe else None
    line = signal.line if isinstance(signal, Cue) else _script_line(request, signal)
    if request.presented_questions and line in request.presented_questions[-1]:
        if not signal.streak:
            return None
        line = "我还是没收到明确答复，没法当作我们已经谈妥了。"
    if request.closing:
        response = line + ("今天的面试就到这里。" if "面试" in request.role_name else "今天先谈到这里。")
    else:
        question = probe or (reaction_question(request, signal) if signal.streak else follow_up or request.probe_text)
        if isinstance(signal, Cue) and not probe:
            question = request.probe_text
        response = line + (request.prewritten_text or "") + (question or "")
    return response if len(response) <= request.max_reply_chars else None
