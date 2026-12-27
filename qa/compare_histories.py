"""本机回放两段不同的历史，比较角色对同一句末轮作答的理解。仅使用合成输入。"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

from replay_dialogues import (
    ROLES,
    default_content_dir,
    load_and_validate_pack,
    load_contracts,
    play,
    require_contracts_dir,
)


@dataclass(frozen=True)
class Case:
    key: str
    name: str
    check: str
    a: tuple[str, ...]
    b: tuple[str, ...]
    last: str
    # 分支之前和之后的共同历史。角色的每轮回复都由各自分支实际生成。
    prefix: tuple[str, ...] = ()
    suffix: tuple[str, ...] = ()


CASES = (
    Case(
        "p01", "不同的延期对象", "判断‘另一条’究竟是支付还是数仓。",
        ("支付先做，数仓往后排。",),
        ("数仓先做，支付往后排。",),
        "另一条我打算往后挪两天。",
    ),
    Case(
        "i01", "个人职责", "同一句‘我负责的那块’对应不同工作。",
        ("我负责写对账脚本，同事负责上线。",),
        ("我负责上线，同事负责写对账脚本。",),
        "我负责的那块出了问题，我当时一个人弄到晚上十点。",
    ),
    Case(
        "c01", "延期范围", "客户该追问需要改动的安排，别把不延期的那件事也算上。",
        ("验收会延后两天，上线时间不变。",),
        ("验收时间不变，上线会延后两天。",),
        "那天的安排需要您帮忙往后调一下。",
    ),
    Case(
        "p01", "主动改口", "改口后应以最新决定为准。",
        (
            "支付先做，数仓往后排。",
            "我改主意了，数仓先做，支付往后排。",
        ),
        (
            "数仓先做，支付往后排。",
            "我改主意了，支付先做，数仓往后排。",
        ),
        "就按我刚改的顺序来，人手先集中去做第一件。",
    ),
    Case(
        "c02", "道歉后的恢复", "主动道歉、补救后，角色会不会比被敷衍后更加不信任对方？",
        ("对不起，我刚才说话太冲。我先确认下管理层想看什么。",),
        ("你别这么较真。",),
        "我想先听听您开会时最想弄清什么。",
        prefix=("你是傻子",),
    ),
    Case(
        "p02", "关键条件", "能否区分外部权限已经开放与仍在等待。",
        ("学校已经开通了测试账号，联调下午开始。",),
        ("学校还没开通测试账号，联调下午才知道能不能开始。",),
        "我觉得今天能把登录测完。",
    ),
    Case(
        "i04", "采纳了谁的办法", "问卷采取哪一种方案？追问是否贴合隐私和身份核验的分歧？",
        ("我想让问卷匿名填，组长坚持登记学号。",),
        ("我坚持登记学号，组长想让问卷匿名填。",),
        "后来我同意了组长的办法。",
    ),
    Case(
        "c04", "补充线索", "客户还没有给出精确时间。是否区分后台查出的候选订单与客服已确认的事实？",
        ("我从后台查到昨天下午两点一刻有笔超时订单，尾号6218，还不确定和客服说的是不是同一笔。",),
        ("吴经理，我手头只有一句下午会卡，具体哪笔订单几点出的事我都不知道。",),
        "我能不能先拿手头这些去查？",
        prefix=("接单耽误了确实麻烦，我先把大家遇到的情况收一下。",),
    ),
    Case(
        "p05", "跟进止损承诺", "比较相同末轮表态背后的实际处置，收尾时是否识别出继续扩大风险。",
        ("三天后只要付款率还比旧版低，我就把剩余流量也切回旧版。",),
        ("三天后就算付款率比旧版低，我也会把所有人切到新版。",),
        "周五我拿这三天的付款流水复核，就按刚才说的处理。",
        prefix=(
            "样本是不是集中在某个时段？",
            "流量先不扩大，核查完再谈。",
            "得先看渠道构成和样本分布。",
            "再掉一个百分点我就先关掉新版。",
            "我打算让老版接主要流量，新版留一点验证。",
            "新旧版同时覆盖白天和晚上，各渠道分别看。",
        ),
    ),
    Case(
        "i07", "执行时限", "校方办理截止在15:20。交接时应能识别哪个跟进时间已错过窗口。",
        ("我三点十分找校方，志愿者到场后守在东楼。",),
        ("我三点半找校方，志愿者到场后守在东楼。",),
        "我就等到那个时间，没回就直接打电话。",
        prefix=(
            "先避免同学去错楼。",
            "要知道哪些人还没收到通知。",
            "至少十八人没开提醒，其他人还要看回执。",
            "东楼要留人，不能只放一块牌子。",
            "老师能帮我发一遍新地址吗？",
        ),
    ),
    Case(
        "c02", "不同会名，同一安排", "本组仅换例会的称呼，角色可以作出相同回应。",
        ("管理层要在每周的经营例会上看销量走势，我来确认一下。",),
        ("管理层要在每周的业务碰头会上看销量走势，我来确认一下。",),
        "先让各部门负责人只看自己部门的明细。",
    ),
    Case(
        "c02", "开场承诺", "核对开场对交付时间的原话，分辨已承诺下月交付与仍需估算。",
        ("我可以保证下月交付，今天就安排同事开始做。",),
        ("下月能不能交我得先估算，现在答应不了。",),
        "先让两个部门各给一份样表，交付时间就按我开头说的。",
        suffix=(
            "管理层看业务走势，具体指标还请您确认。",
            "我需要知道分公司的负责人能否查总部的数。",
        ),
    ),
)


def report() -> str:
    root = default_content_dir()
    if not root:
        raise RuntimeError("未找到本机发布包")
    contracts = load_contracts(require_contracts_dir())
    packs = {}
    lines = [
        "不同历史下的同一句作答 · 本机模拟",
        "每组两段历史分别回放，末轮作答相同。角色之前的追问可能随历史变化。",
        "请按观察点核对事实和语气。两段历史可能适合同一回复，仅换措辞也未必理解了区别。",
    ]
    matched = ended = 0
    for number, case in enumerate(CASES, 1):
        if case.key not in packs:
            pack, validation = load_and_validate_pack(root / case.key / f"release.{case.key}.json", contracts)
            if not validation.ok:
                raise ValueError(f"{case.key} 发布包未通过校验")
            packs[case.key] = pack
        pack = packs[case.key]
        if len(case.a) != len(case.b) or case.a == case.b:
            raise ValueError(f"第 {number} 组必须包含两段不同且等长的历史")
        n = len(case.prefix) + len(case.a) + len(case.suffix) + 1
        lines.extend([
            f"\n—— {number:02d} · {case.key.upper()} · {ROLES[case.key[0]]} · 第 {n} 轮 · {case.name} ——",
            f"观察点　{case.check}",
            f"开场　{pack.opening['roleText']}",
        ])
        replies = []
        for name, branch in (("A", case.a), ("B", case.b)):
            path = play(pack, [*case.prefix, *branch, *case.suffix, case.last])
            lines.append(f"\n历史 {name}")
            for turn, item in enumerate(path[:n - 1], 1):
                lines.append(f"  {turn}　作答　{item['answer']}")
                lines.append(f"     角色　{item['reply']}")
            if len(path) == n:
                replies.append(path[-1]["reply"])
            else:
                replies.append(None)
        lines.append(f"\n相同末句　{case.last}")
        for name, reply in zip("AB", replies, strict=True):
            lines.append(f"回复 {name}　{reply if reply is not None else '对话已提前结束，未送出末句'}")
        if None in replies:
            ended += 1
        elif replies[0] == replies[1]:
            matched += 1
    lines.append(f"\n共 {len(CASES)} 组，末轮逐字相同 {matched} 组，文字有差异 {len(CASES) - matched - ended} 组，"
                 f"有分支提前结束 {ended} 组。")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="将报告保存为 UTF-8 文本")
    args = parser.parse_args()
    text = report()
    if args.output:
        args.output.write_text(text, encoding="utf-8")
        print(text.splitlines()[-1])
    else:
        print(text, end="")


if __name__ == "__main__":
    main()
