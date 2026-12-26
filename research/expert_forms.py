"""Create one self-contained HTML form per anonymous reviewer, without changing the review protocol."""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

if __package__:
    from . import expert_review as er
else:
    import expert_review as er


def _verify(kit_dir: Path, previous: Path | None):
    kit = er._read_record(kit_dir / "kit.json", "kit")
    sources, items, materials = er._catalog()
    if sources != kit["sources"] or items != kit["items"]:
        raise ValueError("当前题库和原批次不一致，请使用发放时的源码。")
    count = len(kit["panel"])
    if not 3 <= count <= 5 or kit["panel"] != [f"E{i:02}" for i in range(1, count + 1)]:
        raise ValueError("匿名编号不完整。")
    prior = {}
    if kit["round"] == 2:
        if previous is None:
            raise ValueError("第二轮请提供首轮 summary.json，用于核对匿名统计。")
        first = er._read_record(previous, "summary")
        if (
            first["id"] != kit["previous"] or first["round"] != 1 or
            first["panel"] != kit["panel"] or first["protocol"] != kit["protocol"] or
            first["stats"].keys() != items.keys() or kit["changes"].keys() != items.keys()
        ):
            raise ValueError("首轮统计与本轮材料不匹配。")
        prior = {code: [first["stats"][code], kit["changes"][code]] for code in items}
    elif previous is not None or kit["changes"] or kit["previous"] is not None:
        raise ValueError("第一轮不需要前次回收文件。")

    # Reconstruct from the frozen public fields only. Never embed a returned form or comments.
    html = "\n".join(er._html(materials, kit, prior))
    if html != (kit_dir / "review.html").read_text("utf-8-sig"):
        raise ValueError("阅读材料有变化。请检查原批次。")
    for seat in kit["panel"]:
        expected = [er._prefix(kit, seat, key) + [""] * 4 for key in items]
        try:
            rows = list(er._read_csv(kit_dir / f"{seat}.csv", er.FORM))
        except csv.Error as exc:
            raise ValueError(f"{seat}.csv 格式损坏，请恢复本批原始空白表。") from exc
        if rows != expected:
            raise ValueError(f"{seat} 不是本批的原始空白表。")
    return kit, html


def generate(kit_dir: Path, out: Path, previous: Path | None = None) -> None:
    kit, html = _verify(kit_dir, previous)
    template = Path(__file__).with_name("expert_form.html").read_text("utf8")
    prefix, tail = template.split("<!--REVIEW_DATA-->")
    middle, footer = tail.split("<!--REVIEW_MATERIAL-->")
    body = html.split('<body id="top">', 1)[1].rsplit("</body>", 1)[0]
    body = body.replace("按编号在本人 CSV 最后四列作答，请保留全部条目、表头和原编号。", "按题填写，导出 CSV 会保留全部条目。")
    body = body.replace("第四列可搜索条目编号。最后四列是专家独立意见，", "请独立作答，")
    demo = not kit["protocol"].strip() or kit["protocol"].strip() == er.NOT_SET
    out.mkdir(parents=True, exist_ok=False)
    for seat in kit["panel"]:
        data = {
            "header": er.FORM, "votes": er.VOTES, "preview": demo,
            "seat": seat, "round": kit["round"], "batch": kit["id"],
            "rows": [er._prefix(kit, seat, code) for code in kit["items"]],
        }
        block = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        banner = "演练专用 · 未登记规则" if demo else "请按事前登记规则审阅"
        banner += f"　{seat}　·　第 {kit['round']} 轮"
        document = prefix.replace("<!--REVIEW_SEAT-->", banner) + block + middle + body + footer
        (out / f"{seat}.html").write_text(document, encoding="utf8", newline="\n")


def main():
    args = argparse.ArgumentParser(description="逐人生成内容审阅页面，不发信、不收集投票。")
    args.add_argument("--kit", type=Path, required=True, help="对应轮次的未填写原件目录")
    args.add_argument("--out", type=Path, required=True, help="新建的输出目录")
    args.add_argument("--previous", type=Path, help="仅第二轮提供原首轮 summary.json")
    ns = args.parse_args()
    try:
        generate(ns.kit, ns.out, ns.previous)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        args.error(str(exc))
    print("已生成离线页面。每位专家仅领取本人编号的页面。未登记规则时仅供演练。")


if __name__ == "__main__":
    main()
