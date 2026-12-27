"""离线比较同一问题下两种有实际差异的回答。只使用本机模拟，不写训练记录。"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from replay_dialogues import (
    ROLES,
    default_content_dir,
    load_and_validate_pack,
    load_contracts,
    play,
    require_contracts_dir,
)

# 同题、同轮、同历史，只换最后一条回答。刻意保留相同语气和相近措辞。
OPENINGS = {
    "c01": ("验收会延后两天，上线时间不变。", "验收时间不变，上线会延后两天。"),
    "c02": ("先确定管理层要看哪几个指标。", "我先做个看板原型，下周给您看。"),
    "c03": ("我建议本月只做固定字段导出。", "我建议把批量导出放到下一期。"),
    "c04": ("我先查下午的服务器日志。", "我先请客服演示一次卡住的操作。"),
    "c05": ("我建议选轻量化方案，先保上线速度。", "我建议选深度定制方案，先保推荐准确率。"),
    "c06": ("我建议周五直接签整体验收单。", "我建议周五先核对差异，暂缓签字。"),
    "c07": ("我先演示一遍，再让四个人轮流操作。", "我让新人两人一组，一人收货一人核对。"),
    "i01": ("我负责写对账脚本，同事负责上线。", "我负责上线，同事负责写对账脚本。"),
    "i02": ("原定周五交付，接口联调卡了两天。", "原定周五交付，我漏排了两天测试。"),
    "i03": ("我做了个排队小程序，减少窗口等候时间。", "我做了个巡检工具，帮助同事早点发现故障。"),
    "i04": ("我主张同步重试，同事主张异步排队。", "我主张异步排队，同事主张同步重试。"),
    "i05": ("我先问运营最迟哪天上线。", "我先找研发确认能抽出几个人。"),
    "i06": ("我用全部注册用户作为分母。", "我只用当天打开推荐页的人作为分母。"),
    "i07": ("我先去东楼门口引导到场同学。", "我先联系校方重新群发西楼地址。"),
    "i08": ("我先备份原文件再查重复编号。", "我先删掉重复的那行再看总数。"),
    "i09": ("我先去队尾问读者来办什么业务。", "我先上机试着借一本书。"),
    "p01": ("我建议先做支付改造，数仓迁移往后排。", "我建议先做数仓迁移，支付改造往后排。"),
    "p02": ("我报绿灯，联调已通过。", "我报黄灯，联调还没开始。"),
    "p03": ("我先申请测试环境权限。", "我先找对接方拿最新接口文档。"),
    "p04": ("我先和小李一起定位延误原因。", "我先把剩余工作交给资深同事。"),
    "p05": ("我建议暂停灰度，先核对样本。", "我建议直接全量上线，后续再看数据。"),
    "p06": ("我先让研发演示当前版本。", "我先让测试列出阻断问题。"),
}

# 中间轮的听者问题来自上轮真实回放，分支前的回答完全相同。
FOLLOW_UPS = {
    "c02": (("您想让管理层用这个看板做什么决策？",),
            ("先给所有人看同一张表。", "我会按部门分开设置查看权限。")),
    "i08": (("先看一下导入前后的记录。",),
            ("我建议暂缓发布，重复原因还没查清。", "我建议正常发布，重复的一行手动删掉。")),
    "p01": (("两件事都要用同一个人，我得排个先后。",),
            ("支付先做，延期会影响客户收款。", "数仓先做，延期会影响月底结算。")),
}


def batches():
    first = []
    for key, opening in OPENINGS.items():
        first.append((key, "开场", (), opening))
        if key in FOLLOW_UPS:
            first.append((key, "同一开场后的追问", *FOLLOW_UPS[key]))
    holdout = json.loads(Path(__file__).with_name("reply_holdout.json").read_text(encoding="utf-8"))
    if len(holdout) != 15:
        raise ValueError("独立对照用例应有 15 组")
    return [
        ("首批", first),
        ("后续", [(row["key"], row["kind"], row["history"], row["choices"]) for row in holdout]),
    ]


def summary(name: str, counts: Counter[str]) -> str:
    return f"{name} {counts.total()} 组，完全相同 {counts['完全相同']} 组，有差异 {counts['有差异']} 组。"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--strict", action="store_true", help="有完全相同的回复时返回非零退出码")
    parser.add_argument("--output", type=Path, help="将完整对照写入 UTF-8 文本文件，终端仅输出汇总")
    args = parser.parse_args()
    root = default_content_dir()
    if not root:
        raise RuntimeError("未找到本机发布包")
    contracts = load_contracts(require_contracts_dir())
    expected = {d.name for d in root.iterdir() if (d / f"release.{d.name}.json").is_file()}
    if expected != OPENINGS.keys():
        raise ValueError(f"比较用例与发布包不一致 {expected ^ OPENINGS.keys()}")
    packs = {}
    for key in OPENINGS:
        pack, validation = load_and_validate_pack(root / key / f"release.{key}.json", contracts)
        if not validation.ok:
            raise ValueError(f"{key} 发布包未通过校验")
        packs[key] = pack
    total: Counter[str] = Counter()
    duplicates = []
    details = [__doc__]
    results = []
    for name, cases in batches():
        counts: Counter[str] = Counter()
        details.append(f"\n—— {name} {len(cases)} 组 ——")
        for index, (key, kind, history, choices) in enumerate(cases, 1):
            label = f"{name} {index:02d} · {key.upper()} 第 {len(history) + 1} 轮"
            if len(choices) != 2 or choices[0] == choices[1]:
                raise ValueError(f"{label} 应有两个不同的作答")
            pack = packs[key]
            branches = [play(pack, [*history, answer]) for answer in choices]
            prior = branches[0][:-1]
            if any(len(path) != len(history) + 1 or path[:-1] != prior for path in branches):
                raise ValueError(f"{label} 两个分支的历史不一致或已提前结束")
            question = prior[-1]["reply"] if prior else pack.opening["roleText"]
            distinct = len({path[-1]["reply"] for path in branches})
            status = "完全相同" if distinct == 1 else "有差异"
            counts[status] += 1
            if distinct == 1:
                duplicates.append(label)
            details.append(f"\n{label} · {ROLES[key[0]]} · {kind} · {status}（{distinct}/{len(branches)} 种回复）")
            if history:
                details.append("此前作答　" + " / ".join(history))
            details.append(f"提问　{question}")
            for branch, path in zip("AB", branches, strict=True):
                details.append(f"作答 {branch}　{path[-1]['answer']}\n回复 {branch}　{path[-1]['reply']}")
        total.update(counts)
        results.append(summary(name, counts))
    results.append(summary("总计", total))
    if duplicates:
        results.append("完全相同的组　" + "、".join(duplicates))
    results.append("这里只比较回复全文，是否接住了不同的选择还需对照原话判断。")
    report = "\n".join([*details, "", *results]) + "\n"
    if args.output:
        args.output.write_text(report, encoding="utf-8")
        print("\n".join(results))
    else:
        print(report, end="")
    if duplicates and args.strict:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
