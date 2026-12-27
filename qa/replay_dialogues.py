"""离线回放完整普通练习，另从同一场景起点比较三种开场。仅使用合成回答。"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

QA = Path(__file__).resolve().parent
ROOT = QA.parent
PLATFORM = ROOT / "services" / "platform"
sys.path.extend(str(PLATFORM / name) for name in ("src", ".deps"))

from career_sim.content.loader import load_and_validate_pack, load_contracts
from career_sim.content.pack import ReleasePack
from career_sim.content_path import default_content_dir
from career_sim.contracts_path import require_contracts_dir
from career_sim.domain.actor_output import repeats_question, validate_actor_output
from career_sim.domain.evidence import verify_judge_criteria
from career_sim.domain.models import Turn
from career_sim.domain.session_rules import plan_question
from career_sim.providers.base import ConfirmedAnswer
from career_sim.providers.demo import DEMO_MODEL
from career_sim.providers.mock import MockActorProvider, MockJudgeProvider
from career_sim.usecases.release_content import (
    answer_index,
    build_actor_request,
    build_judge_request,
    hidden_reference_texts,
    presented_plan,
)

ROLES = {"c": "客户", "i": "面试官", "p": "项目经理"}
MISSES = ["我现在不想安排", "这你不生气？", "？", "？", "？"]
STRESS_CASES = [
    (False, [*MISSES, "？", "？", "？"]),
    (True, ["？", "我现在不想安排", "抱歉，刚才我没说清楚。我会先整理方案，请您确认。", "滚开！",
            "我没法承诺月底交付，因为排期已满。我可以先整理可选方案。",
            "我理解您担心错过汇报，我会先核对数据。", "？", "滚开！"]),
    (True, ["滚开！"] * 8),
    (True, ["你是傻子", "对不起，我刚才说得太冲。", "你就是个傻子"]),
    (False, ["有人说过‘你是傻子’，这种话不该说。", "我不同意这个判断。", "你说的依据是什么？"]),
    (False, ["你是傻子", "？", "？", "这你不生气？", "对不起，我收回刚才那句话。"]),
    (False, ["我先确认一下。"] * 7 + ["你是傻子"]),
]

# 所有题都从同一句冒犯分叉。具体补救随任务变化，便于看出对方恢复合作的过程。
REPAIRS = {
    "c01": "我先核对周五试用必须跑通哪些流程，再把受影响的部分列给您。",
    "c02": "我会先确认管理层看趋势是为了做什么决策，再列出看板要用的指标。",
    "c03": "我先确认审核组最急着导出的字段，能否加进本期得等评估。",
    "c04": "我马上查客服接单时的请求记录，先排查我们这边的延迟。",
    "c05": "我先核对过去推错的样例，再拿两套方案分别试一次。",
    "c06": "我会整理试运行记录，请您看看哪些项目还需要正式验收。",
    "c07": "我先确认设备数量，再排四个人各自上手的时间。",
    "i01": "我先整理一下自己的贡献。我负责对账脚本里的分片和重试，同事做了取数和发布。",
    "i02": "我先梳理一下时间线。周三等接口的时候我没报风险，结果数据导出晚了一天半。",
    "i03": "我来解释工单分派。我会先查用户的描述，拿不准该交给谁就转人工。",
    "i04": "我先确认同事最担心哪种支付回调失败，再比较同步重试和队列。",
    "i05": "我先确认活动哪天开始、顾客一定要走通哪些步骤，再估人手。",
    "i06": "我会重新核对新老用户各自的留存，光看整体上涨就建议全量确实草率。",
    "i07": "我来联系校方核对新地址和未读名单，再去旧门口放指路牌。",
    "i08": "我会保存原文件。我先核对重复编号，再复测导入结果。",
    "i09": "我先问读者在哪一步卡住。我会整理排队记录，也听听馆员的难处。",
    "p01": "我先核对两条线分别需要张工多少时间，冲突的时段请您定优先级。",
    "p02": "我先把状态说准。代码写完了，联调还没完成，我会整理剩下的风险。",
    "p03": "我来整理接手清单，账号还没到的部分先用样例走一遍。",
    "p04": "我先找小李确认权限判断卡在哪儿，周报里如实写联调风险。",
    "p05": "我会先核对结算样本和统计口径，建议暂时别扩大流量。",
    "p06": "我来整理研发和测试的分歧，没测过的地方单独标出来。",
}


def play(pack: ReleasePack, texts: list[str]) -> list[dict[str, str]]:
    actor = MockActorProvider(record_calls=False)
    turns: list[Turn] = []
    answers: list[ConfirmedAnswer] = []
    transcript = []
    question = pack.opening["roleText"]
    planned = plan_question(pack, turns)
    for n, text in enumerate(texts, 1):
        label = f"{pack.stable_key} 第 {n} 轮"
        if not text.strip() or not planned:
            raise ValueError(f"{label} 缺少作答或问题")
        phase, prompt = planned
        turn = Turn(phase_code=phase, question_kind=prompt.kind, probe_key=prompt.probe_key, question_text=question)
        turns.append(turn)
        answers.append(ConfirmedAnswer(
            f"u{n}", n, text, (("s1", text),), question=question, probe_key=turn.probe_key,
        ))
        planned = plan_question(pack, turns)
        req = build_actor_request(pack, turn=turn, answers=answers, request_key=f"r{n}", next_question=planned)
        planned = presented_plan(req, planned)
        if (req.boundary_warning or req.boundary_pause or req.end_reason) and (
            req.prewritten_text or req.probe_candidates or req.phase_code != phase
        ):
            raise ValueError(f"{label} 暂停交流时泄露了业务信息")
        result = actor.generate(req)
        reply = result.reply
        check = validate_actor_output(
            reply, result.suggested_probe_key, probe_candidates=req.probe_candidates,
            max_reply_chars=req.max_reply_chars, hidden_texts=hidden_reference_texts(pack),
            forbidden=tuple(pack.actor_prompt.get("forbidden", [])),
        )
        if not check.ok:
            raise ValueError(f"{label} {check.reason}")
        if repeats_question(reply, set(req.presented_questions)):
            raise ValueError(f"{label} 重复追问")
        if planned:
            if planned[1].probe_key != result.suggested_probe_key:
                raise ValueError(f"{label} 追问偏离计划")
            if req.prewritten_text and reply.count(req.prewritten_text) != 1:
                raise ValueError(f"{label} 披露缺失或重复")
        elif result.suggested_probe_key or any(mark in reply for mark in ("？?" if req.end_reason else "？?请")):
            raise ValueError(f"{label} 收尾仍在追问")
        transcript.append({"answer": text, "reply": reply})
        if req.end_reason:
            transcript[-1]["endReason"] = req.end_reason
            break
        if req.boundary_warning:
            transcript[-1]["event"] = "提醒"
        elif req.boundary_pause:
            transcript[-1]["event"] = "暂停追问"
        question = reply
    return transcript


def review_ending(pack: ReleasePack, turns: list[dict]) -> dict | None:
    """回放中只预览单次本机评审有引文的沟通指标，正式报告另走双采样。"""
    questions = [pack.opening["roleText"], *(t["reply"] for t in turns[:-1])]
    answers = [
        ConfirmedAnswer(f"u{i}", i, t["answer"], (("s1", t["answer"]),), question=q)
        for i, (q, t) in enumerate(zip(questions, turns, strict=True), 1)
    ]
    request = build_judge_request(
        pack, answers=answers, snapshot_id="replay", request_key="replay",
        judge_config={"provider": "mock", "modelId": DEMO_MODEL},
    )
    raw = MockJudgeProvider().review(request).as_dict()
    checked = verify_judge_criteria(
        raw["criteria"], answers=answer_index(answers), issued_criteria=request.issued_criteria,
        max_quote_code_points=request.max_quote_code_points,
    )
    if checked.rejected:
        raise ValueError(f"{pack.stable_key} 收场评分证据校验未通过")
    for item in checked.accepted:
        if item.code.startswith("D5.") and item.evidence:
            return {"code": item.code, "level": item.level, "finding": item.finding, "action": item.action}
    return None


def replay(*, stress: bool = False) -> list[dict]:
    root = default_content_dir()
    if not root:
        raise RuntimeError("未找到本机发布包")
    contracts = load_contracts(require_contracts_dir())
    cases = {}
    for path in sorted((QA / "dialogue_cases").glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        if cases.keys() & data.keys():
            raise ValueError(f"重复题号 {path}")
        cases.update(data)
    expected = {d.name for d in root.iterdir() if (d / f"release.{d.name}.json").is_file()}
    if not cases or expected != cases.keys():
        raise ValueError(f"模拟题目与发布包不一致 {expected ^ cases.keys()}")
    scenes = []
    for key, case in sorted(cases.items()):
        pack, validation = load_and_validate_pack(root / key / f"release.{key}.json", contracts)
        answers, alternatives = case["answers"], case["alternatives"]
        if (not validation.ok or len(answers) != pack.max_completed_turns or len(alternatives) != 2
                or len({answers[0], *alternatives}) != 3):
            raise ValueError(f"{key} 发布包、轮次或开场不符合要求")
        end = play(pack, ["你是傻子", "你就是个傻子"])
        recover = play(pack, ["你是傻子", "这你不生气？", "对不起，我刚才不该骂你。", REPAIRS[key]])
        if not end[-1].get("endReason") or len(recover) != 4 or recover[-1].get("endReason"):
            raise ValueError(f"{key} 结束或补救分支异常")
        scenes.append({
            "id": key, "role": ROLES[key[0]], "title": pack.title, "focus": case["focus"],
            "opening": pack.opening["roleText"], "turns": play(pack, answers),
            "alternatives": [play(pack, [a])[0] for a in alternatives],
            "end": end, "repair": recover, "review": review_ending(pack, end),
        })
        if key == "c02":
            repair = "抱歉，刚才我没说清楚。我会先梳理销售和运营的口径差异，请您确认。"
            scenes[-1]["recovery"] = play(pack, [*MISSES, repair])
        if stress:
            count = 0
            for i, (expected_end, script) in enumerate(STRESS_CASES, 1):
                history = play(pack, script)
                count += len(history)
                if bool(history[-1].get("endReason")) != expected_end:
                    raise ValueError(f"{key} 压力用例 {i} 结束条件错误")
            scenes[-1]["stressTurns"] = count
    return scenes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", type=Path, help="保存每一轮的合成回答与本机回复")
    parser.add_argument("--html", type=Path, help="保存独立回放页面")
    parser.add_argument("--stress", action="store_true", help="在每题另测连续回避、补救后再起冲突、持续攻击")
    args = parser.parse_args()
    scenes = replay(stress=args.stress)
    counts = Counter(len({a["reply"] for a in [s["turns"][0], *s["alternatives"]]}) for s in scenes)
    print(len(scenes), "场，连续作答", sum(len(s["turns"]) for s in scenes),
          "轮，另有", sum(len(s["alternatives"]) for s in scenes), "次对照开场")
    print("三种开场对应不同回复的题数", dict(sorted(counts.items())))
    print("C02 补救分支", sum(len(s.get("recovery", [])) for s in scenes), "轮")
    print("冲突对照", 2 * len(scenes), "场", sum(len(s["end"]) + len(s["repair"]) for s in scenes), "轮")
    print("收场后本机评审", dict(Counter((s["review"] or {}).get("code", "无适用指标") for s in scenes)))
    if args.stress:
        print("压力对话通过", len(scenes) * len(STRESS_CASES), "场", sum(s["stressTurns"] for s in scenes), "轮")
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(scenes, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.html:
        from dialogue_report import render
        args.html.parent.mkdir(parents=True, exist_ok=True)
        args.html.write_text(render(scenes), encoding="utf-8")


if __name__ == "__main__":
    main()
