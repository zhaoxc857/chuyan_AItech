"""离线双轮内容校准。仅处理发布题库、匿名条目意见和人工登记的判据。"""
from __future__ import annotations

import argparse
import csv
import hashlib
from html import escape
import json
from pathlib import Path
import secrets
import sys

ROOT = Path(__file__).resolve().parents[1]
CONTENT = ROOT / "content"
sys.path.insert(0, str(ROOT / "contracts" / "tools"))
from pack_digest import digest_of  # noqa: E402  与发布校验器使用同一套规范化和摘要

sys.path.pop(0)

VOTES = ("保留", "修订", "删除", "暂缓")
FORM = ["批次", "轮次", "匿名编号", "条目", "版本", "审阅对象", "相关性1至4", "可观察性1至4", "表决", "修改建议或理由"]
CHANGE = ["首轮汇总编号", "条目", "首轮审阅对象", "修订说明或维持理由"]
NOT_SET = "未登记共识阈值，仅描述，不作通过判定"


def _load(path):
    def unique(pairs):
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise ValueError(f"{path.name} 包含重复字段，请使用原始文件")
        return fields

    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique)


def _seal(payload):
    text = json.dumps(payload, sort_keys=True, ensure_ascii=False, allow_nan=False)
    return "批" + hashlib.sha256(text.encode()).hexdigest()


def _read_record(path, kind):
    record = _load(path)
    if not isinstance(record, dict):
        raise ValueError(f"{path.name} 的记录格式不符")
    checksum = record.pop("id")
    if (record["kind"] != kind or checksum != _seal(record)
            or type(record["round"]) is not int or record["round"] not in (1, 2)):
        raise ValueError(f"{path.name} 的类型、轮次或摘要与原件不符")
    record["id"] = checksum
    return record


def _write_record(path, record):
    record["id"] = _seal(record)
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _write_csv(path, headers, rows):
    with path.open("x", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(headers)
        writer.writerows(rows)


def _read_csv(path, headers):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.reader(stream, strict=True)
        if next(reader, []) != headers:
            raise ValueError(f"{path.name} 表头与发放表不一致，请按 UTF-8 CSV 保存")
        for row in reader:
            if len(row) != len(headers) or any("\0" in cell for cell in row):
                raise ValueError(f"{path.name} 第 {reader.line_num} 行格式错误")
            yield row


def _safe_cell(text):
    # 回收意见只作纯文本。汇出 CSV 时阻止电子表格把文字解释为公式。
    return "'" + text if text.lstrip().startswith(("=", "+", "-", "@", "＝", "＋", "－", "＠")) else text


def _catalog():
    """只依目录和发布清单选版。未绑定行为可供核对，但不作为预计回收项。"""
    sources, items, materials = {}, {}, []
    roles = {"c": ("customer-liaison", 7), "i": ("interviewer", 9), "p": ("project-manager", 6)}
    expected = {f"{prefix}{n:02}": role
                for prefix, (role, total) in roles.items() for n in range(1, total + 1)}
    catalog = _load(CONTENT / "catalog.json")
    if catalog.get("expectedRoleCounts") != dict(roles.values()):
        raise ValueError("发布目录角色计数不匹配")
    for entry in catalog["packs"]:
        key = entry["stableKey"]
        if key not in expected or key in sources or entry["status"] != "published":
            raise ValueError("目录中存在非正式题、重复题或未发布题")
        manifest = CONTENT / entry["path"]
        if manifest.resolve() != (CONTENT / key / f"release.{key}.json").resolve():
            raise ValueError(f"{key} 发布文件路径错误")
        release = _load(manifest)
        parts = {}
        for kind, filename in release["parts"].items():
            path = (manifest.parent / filename).resolve()
            if path.parent != manifest.parent.resolve():
                raise ValueError(f"{key} 部件路径超出发布目录")
            parts[kind] = _load(path)
        if digest_of({"content": parts}) != release["digest"]:
            raise ValueError(f"{key} 发布包摘要不一致")
        s, r, role = parts["scenario"], parts["rubric"], parts["role"]
        # 部件摘要不包含清单自身。核对清单顶层版本及 contentRefs，防止换版时残留旧引用。
        expected_refs = {
            "role": (role["stableKey"], role["version"]),
            "scenario": (s["stableKey"], s["version"]),
            "rubric": (r["stableKey"], r["version"]),
            "prompt": (parts["prompt"]["promptId"], parts["prompt"]["version"]),
            "scorerPolicy": (f"{key}-scorer-policy", parts["scorerPolicy"]["policyVersion"]),
        }
        refs = {ref["kind"]: (ref["stableKey"], ref["version"]) for ref in release["contentRefs"]}
        if (len(refs) != len(release["contentRefs"]) or refs != expected_refs or
                any(release[kind + "Version"] != version for kind, (_, version) in expected_refs.items())):
            raise ValueError(f"{key} 发布清单的部件引用或版本不匹配")
        if (release["releaseStatus"] != "published" or
                not (release["stableKey"] == release["scenarioStableKey"] == s["stableKey"] == key) or
                key not in r["appliesToScenarioStableKeys"] or
                not (expected[key] == entry["roleStableKey"] == s["roleStableKey"] == role["stableKey"]) or
                role["version"] != s["roleVersion"]):
            raise ValueError(f"{key} 情境、角色或量规版本不匹配")
        sources[key] = [release["releaseId"], release["digest"]]
        version = f"题v{s['version']}/量规v{r['version']}"
        prefix = key.upper() + "."
        items[prefix + "TASK"] = [version, s["title"] + " · 整题"]
        codes = set()
        probes = {p["probeKey"] for phase in s["phases"] for p in phase["probes"]}
        for dimension in r["dimensions"]:
            for b in dimension["behaviors"]:
                code = b["code"]
                if code in codes or not code.startswith(dimension["code"] + ".") or type(b["bound"]) is not bool:
                    raise ValueError(f"{key} 量规编号或绑定错误")
                codes.add(code)
                if b["bound"]:
                    if not b["probeKeys"] or not set(b["probeKeys"]) <= probes:
                        raise ValueError(f"{key} {code} 找不到对应追问")
                    items[prefix + code] = [version, " · ".join((s["title"], dimension["name"], b["description"]))]
        if codes != {f"D{d}.{b}" for d in range(1, 7) for b in range(1, 4)}:
            raise ValueError(f"{key} 量规未覆盖六维十八项")
        materials.append((prefix, role, s, r))
    if set(sources) != set(expected) or catalog["expectedTotalTasks"] != len(sources):
        raise ValueError("发布目录不完整，需要 22 道正式题")
    return sources, items, materials


def _prior_note(code, prior):
    if not prior:
        return ""
    stats, revision = prior[code]
    summary = "　".join(f"{name} 1–4 分 {stats[name + '分布']}，缺 {stats[name + '缺失']}"
                        for name in ("相关性", "可观察性"))
    votes = "　".join(f"{vote} {stats[vote]}" for vote in VOTES)
    return (f'<aside>首轮分布　{summary}<br>{votes}　表决缺失 {stats["表决缺失"]}'
            f'<br>修订记录　{escape(revision)}</aside>')


def _html(materials, kit, prior):
    """只输出审阅必需内容，隐藏判据、模型配置、专家原始意见及编号不进入材料。"""
    items = kit["items"]
    title = f"职业情境模拟 · 第 {kit['round']} 轮内容审阅"
    yield f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{title}</title>'
    yield """<meta name="viewport" content="width=device-width, initial-scale=1">
    <style>
    body{font:16px/1.75 sans-serif;color:#193344;max-width:900px;margin:auto;padding:1.5em}
    h1,h2{line-height:1.4;color:#124561} h3{margin-bottom:0} p{margin:.4em 0}
    a{color:#056679} nav{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:.4em}
    blockquote,aside{padding:.7em 1em;background:#eef6f7;border-left:3px solid #148079;margin:.7em 0;white-space:pre-line}
    article{border-top:1px solid #b6cbd0;margin:1.4em 0;break-inside:avoid} small{overflow-wrap:anywhere}
    li{margin:.3em 0} section{margin-top:3em;break-before:page}
    @media print{nav,section>a{display:none}body{font-size:10pt;padding:0}}
    </style><body id="top">"""
    yield f"<h1>{title}</h1><small>批次 {kit['id']}</small>"
    yield f"""<p>仅供受邀专家独立审阅，包含保留测量题。请勿转发给受测者。共 {len(materials)} 题，
    {len(items) - len(materials)} 个绑定指标。按编号在本人 CSV 最后四列作答，请保留全部条目、表头和原编号。</p>
    <p><b>整题</b>　判断任务是否贴合对应职业情境，能否通过给定对话获得可核实的行为证据。</p>
    <p><b>绑定指标</b>　结合题目、对应追问和 1、3、5 级学生表现锚点，
    检查观察要求是否相关、能否从学生原话判断、相邻水平能否区分。未绑定项仅列出供复核。</p>
    <p><b>相关性</b>　1 无关　2 关联较弱　3 相关　4 高度相关<br>
    <b>可观察性</b>　1 无法观察　2 较难判断　3 通常可观察　4 可清楚核实<br>
    <b>表决</b>　保留、修订、删除、暂缓，任选一项。无法评价可留空，留空计缺失。
    建议注明具体追问或锚点及改法，请勿写姓名、单位或联系方式。</p>
    <p>第四列可搜索条目编号。最后四列是专家独立意见，1–4 分用于评价条目设计，与学生表现等级分开。</p>
    <blockquote>事前判据与共识规则<br>{escape(kit["protocol"] or NOT_SET)}</blockquote>"""
    if prior:
        yield "<p>首轮分布按 1 至 4 分顺序列出各档人数。请结合修订记录重新独立表决。</p>"
    yield "<nav>"
    for prefix, _, s, _ in materials:
        yield f'<a href="#{prefix}TASK">{prefix} {escape(s["title"])}</a>'
    yield "</nav>"
    for prefix, role, s, rubric in materials:
        code = prefix + "TASK"
        yield f'<section id="{code}"><a href="#top">返回目录</a>'
        yield f'<h2>{code}　{escape(s["title"])}</h2><p>{items[code][0]}　对话角色　{escape(role["name"])}</p>'
        yield _prior_note(code, prior)
        yield f'<p>{escape(s["summary"])}</p><p><b>目标</b>　{escape(s["goal"])}</p>'
        yield "<p><b>公开限制</b>　" + "　".join(map(escape, s["publicConstraints"])) + "</p>"
        yield f'<blockquote>开场　{escape(s["opening"]["roleText"])}</blockquote>'
        yield "<p>学生提示　" + escape(s["opening"].get("studentHint") or "无") + "</p>"
        yield "<h3>题库追问与观察机会</h3><ol>"
        numbers = {}
        for phase in s["phases"]:
            for question in phase["probes"]:
                numbers[question["probeKey"]] = str(len(numbers) + 1)
                yield f'<li><b>{escape(phase["name"])}</b>　{escape(question["text"])}</li>'
        yield "</ol>"
        unbound = []
        for dimension in rubric["dimensions"]:
            for b in dimension["behaviors"]:
                code = prefix + b["code"]
                if not b["bound"]:
                    unbound.append(escape(b["code"] + " " + b["description"]))
                    continue
                yield f'<article id="{code}"><h3>{code}　{escape(dimension["name"])} · {escape(b["description"])}</h3>'
                refs = "、".join(numbers[k] for k in b["probeKeys"])
                yield f'<p>对应追问 {refs}　{"必需指标" if b["required"] else "非必需指标"}</p>'
                yield "<p><b>观察要求</b>　" + escape(b["observable"]) + "</p>"
                for level in ("1", "3", "5"):
                    yield f'<p><b>{level} 级</b>　{escape(b["anchors"][level])}</p>'
                yield _prior_note(code, prior)
                yield "</article>"
        yield "<p>本题未绑定，不填表　" + "　".join(unbound) + "</p></section>"
    yield "</body></html>"


def _next_round(previous, changes, items):
    first = _read_record(previous, "summary")
    if first["round"] != 1 or set(first["stats"]) != set(items):
        raise ValueError("仅可从首轮汇总进入第二轮。审阅范围变化需重新登记并发起首轮")
    notes = {}
    for summary_id, code, old_title, reason in _read_csv(changes, CHANGE):
        if (summary_id != first["id"] or code not in items or code in notes or
                old_title != first["items"][code][1] or not reason.strip()):
            raise ValueError("首轮修订表版本、重复条目或修订说明有误。未改动的条目也请注明维持理由")
        notes[code] = [first["stats"][code], reason.strip()]
    if notes.keys() != items.keys():
        raise ValueError("首轮修订表缺少条目")
    return first, notes


def _prefix(kit, seat, code):
    return [kit["id"], f"第{kit['round']}轮", seat, code, *kit["items"][code]]


def prepare(out, *, experts=None, protocol=None, previous=None, changes=None):
    sources, items, materials = _catalog()
    prior = {}
    if previous is not None:
        if changes is None or experts is not None or protocol is not None:
            raise ValueError("第二轮需要 --changes，人数及事前判据必须沿用首轮")
        first, prior = _next_round(previous, changes, items)
        experts, protocol = len(first["panel"]), first["protocol"]
    elif changes is not None or experts not in (3, 4, 5):
        raise ValueError("首轮仅接受 3 至 5 个匿名编号，不可指定修订表")
    kit = {
        "kind": "kit", "round": 2 if prior else 1, "nonce": secrets.token_hex(12),
        "panel": [f"E{n:02}" for n in range(1, experts + 1)],
        "protocol": (protocol or "").strip(), "sources": sources, "items": items,
        "previous": first["id"] if prior else None,
        "changes": {k: v[1] for k, v in prior.items()},
    }
    out.mkdir(parents=True, exist_ok=False)
    _write_record(out / "kit.json", kit)
    (out / "review.html").write_text("\n".join(_html(materials, kit, prior)), encoding="utf-8")
    for seat in kit["panel"]:
        _write_csv(out / f"{seat}.csv", FORM, (_prefix(kit, seat, code) + [""] * 4 for code in items))
    _write_csv(out / "permissions.csv", ["批次", "匿名编号", "署名授权状态", "独立凭据编号"],
               ([kit["id"], seat, "", ""] for seat in kit["panel"]))
    return f"第{kit['round']}轮，{len(sources)} 题，{len(items)} 个条目，{experts} 份空白表"


def _reply(path, kit):
    seat, ratings = None, {}
    for row in _read_csv(path, FORM):
        seat = seat or row[2]
        code = row[3]
        if (seat not in kit["panel"] or code not in kit["items"] or
                row[:-4] != _prefix(kit, seat, code) or code in ratings):
            raise ValueError(f"{path.name} 存在重复、错版、混号或改动固定字段")
        relevance, observable, vote, comment = row[-4:]
        for score in (relevance, observable):
            if score not in ("", "1", "2", "3", "4"):
                raise ValueError(f"{path.name} 的 {code} 评分只能留空或填整数 1 至 4")
        if vote and vote not in VOTES:
            raise ValueError(f"{path.name} 的 {code} 表决选项不合法")
        ratings[code] = [relevance, observable, vote, comment.strip()]
    if ratings.keys() != kit["items"].keys():
        raise ValueError(f"{path.name} 缺少条目，无法评价请保留原行并留空")
    if not any(row[2] for row in ratings.values()):
        raise ValueError(f"{path.name} 整表没有表决。至少一项需填写保留、修订、删除或暂缓")
    return seat, ratings


def _stats(rows, size):
    result = {"整项缺失": size - sum(any(row[:3]) for row in rows)}
    disagreements = []
    for index, name in enumerate(("相关性", "可观察性", "表决")):
        values = [row[index] for row in rows if row[index]]
        result[name + "有效"] = len(values)
        result[name + "缺失"] = size - len(values)
        if len(set(values)) > 1:
            disagreements.append(name)
        if name == "表决":
            result.update({vote: values.count(vote) for vote in VOTES})
        else:
            scores = list(map(int, values))
            result[name + "分布"] = " | ".join(str(scores.count(i)) for i in range(1, 5))
            result[name + "均值"] = f"{sum(scores) / len(scores):.2f}" if scores else ""
            result[name + "极差"] = max(scores) - min(scores) if len(scores) >= 2 else ""
    result["分歧"] = "、".join(disagreements) or "未见不同值，须核对缺失"
    return result


def _responses(kit, files):
    items, panel = kit["items"], kit["panel"]
    if not 3 <= len(files) <= len(panel) <= 5:
        raise ValueError("至少需要 3 份独立回收表，且不能超过事前登记的专家人数")
    responses = {}
    for path in files:
        seat, ratings = _reply(path, kit)
        if seat in responses:
            raise ValueError(f"匿名编号 {seat} 重复提交")
        responses[seat] = ratings
    stats = {code: _stats([reply[code] for reply in responses.values()], len(panel)) for code in items}
    return responses, stats


def _ratings_digest(kit, responses):
    # Bind seat to ratings and votes without copying private comments into the summary.
    scores = {seat: {code: row[:3] for code, row in sheet.items()} for seat, sheet in responses.items()}
    return _seal({"batch": kit["id"], "scores": scores})


def collect(kit_dir, out, files):
    kit = _read_record(kit_dir / "kit.json", "kit")
    sources, items, _ = _catalog()
    if sources != kit["sources"] or items != kit["items"]:
        raise ValueError("当前发布内容与发放版本不符，请用发放时封存的源码回收")
    panel = kit["panel"]
    responses, stats = _responses(kit, files)
    summary = {**kit, "kind": "summary", "returned": sorted(responses), "stats": stats, "batch": kit["id"],
               "ratingsDigest": _ratings_digest(kit, responses)}
    del summary["id"]
    decision = NOT_SET if kit["protocol"].strip() in ("", NOT_SET) else "按事前登记规则人工判定"
    out.mkdir(parents=True, exist_ok=False)
    _write_record(out / "summary.json", summary)
    _write_csv(
        out / "summary.csv",
        ["批次", "轮次", "条目", "版本", "审阅对象", "计划人数", "已回收", *next(iter(stats.values())), "判定", "修订记录"],
        ([kit["id"], kit["round"], code, *items[code], len(panel), len(responses), *row.values(), decision,
          _safe_cell(kit["changes"].get(code, ""))] for code, row in stats.items()),
    )
    _write_csv(out / "comments.csv", ["批次", "条目", "匿名编号", "修改建议或理由"],
               ([kit["id"], code, seat, _safe_cell(reply[code][3])] for code in items
                for seat, reply in responses.items() if reply[code][3]))
    if kit["round"] == 1:
        _write_csv(out / "changes.csv", CHANGE, ([summary["id"], key, title, ""] for key, (_, title) in items.items()))
    return f"第{kit['round']}轮回收 {len(files)}/{len(panel)} 份，{len(stats)} 条。{decision}"


_FIELDS = ("相关性", "可观察性", "表决")


def _summary_and_replies(path, turn, files):
    summary = _read_record(path, "summary")
    # Reconstruct the kit from the frozen summary. The second round may have a revised catalog.
    kit = {key: summary[key] for key in ("round", "nonce", "panel", "protocol", "sources", "items", "previous", "changes")}
    kit["kind"] = "kit"
    panel, returned = kit["panel"], summary["returned"]
    if (kit["round"] != turn or _seal(kit) != summary["batch"] or
            not 3 <= len(returned) <= len(panel) <= 5 or
            panel != [f"E{i:02}" for i in range(1, len(panel) + 1)] or
            returned != sorted(set(returned)) or not set(returned) <= set(panel) or
            not kit["items"] or set(kit["items"]) != set(summary["stats"])):
        raise ValueError(f"第{turn}轮的批次、回收编号或条目不一致")
    if files is None:
        return summary, None
    kit["id"] = summary["batch"]
    responses, stats = _responses(kit, files)
    if sorted(responses) != returned or stats != summary["stats"]:
        raise ValueError(f"第{turn}轮回收表与该轮汇总不一致")
    if not summary.get("ratingsDigest"):
        raise ValueError("原汇总未记录逐份评分摘要，请省略两组回收表，仅对照分布")
    if _ratings_digest(kit, responses) != summary["ratingsDigest"]:
        raise ValueError(f"第{turn}轮逐份评分与表决摘要不一致，不能推断同一编号前后变化")
    return summary, responses


def _item_pairs(code, a, b):
    if a is None:
        return None
    # A missing return or an empty cell is never a paired opinion.
    result = {}
    for index, name in enumerate(_FIELDS):
        votes = [(a[k][code][index], b[k][code][index]) for k in a.keys() & b.keys()]
        filled = [(before, after) for before, after in votes if before and after]
        result[name] = {"both": len(filled), "changed": sum(before != after for before, after in filled)}
    return result


def _distribution(summary, code):
    stats = summary["stats"][code]
    return {**stats, **{name + "分歧": name in stats["分歧"].split("、") for name in _FIELDS}}


def _comparison_row(code, item, status):
    row = {"条目": code, "首轮版本": item["versions"][0], "第二轮版本": item["versions"][1],
           "题包有变化": "是" if item["releaseChanged"] else "否"}
    for name in _FIELDS:
        for label, stats in (("首轮", item["first"]), ("第二轮", item["second"])):
            row[label + name + "分布"] = _breakdown(stats, name)
            row[label + name + "缺失"] = stats[name + "缺失"]
        pair = item["pairs"]
        row[name + "两轮均填"] = pair[name]["both"] if pair else ""
        row[name + "同号变化"] = pair[name]["changed"] if pair else ""
    row["修订记录"] = _safe_cell(item["revision"])
    row["判定"] = status
    return row


def _breakdown(stats, name):
    if name == "表决":
        return " | ".join(f"{vote} {stats[vote]}" for vote in VOTES)
    return stats[name + "分布"]


def _comparison_item(code, item):
    left, right, pairs = item["first"], item["second"], item["pairs"]
    flags = []
    if any(right[k + "分歧"] for k in _FIELDS):
        flags.append(("dispute", "第二轮有分歧"))
    if any(right[k + "缺失"] for k in _FIELDS):
        flags.append(("missing", "第二轮有缺项"))
    if not right["表决有效"]:
        flags.append(("empty", "第二轮无人表决"))
    if item["releaseChanged"]:
        flags.append(("revised", "题包有变化"))
    if pairs and any(pair["changed"] for pair in pairs.values()):
        flags.append(("changed", "同号意见有变化"))
    tags = "".join(f"<span>{label}</span>" for _, label in flags)
    states = " ".join(key for key, _ in flags)
    yield (f'<details data-tags="{states}"><summary><strong>{escape(code)}</strong>　'
           f'{escape(item["title"])}<div class="tags">{tags}</div></summary>')
    yield f'<p>版本　{escape(item["versions"][0])} → {escape(item["versions"][1])}</p>'
    yield f'<p class="note">修订记录　{escape(item["revision"])}</p>'
    for name in _FIELDS:
        yield f'<h3>{name}</h3><div class="rounds">'
        for label, stats in (("首轮", left), ("第二轮", right)):
            n = stats[name + "有效"]
            detail = f'有效 {n}，缺 {stats[name + "缺失"]}'
            if n < 2:
                detail += "，不足两份"
            elif stats[name + "分歧"]:
                detail += "，有分歧"
            yield (f'<div><b>{label}</b>　{escape(detail)}<br>'
                   f'{escape(_breakdown(stats, name))}</div>')
        yield "</div>"
        if pairs:
            count = pairs[name]["both"]
            info = (f'两轮均填 {count} 人，其中 {pairs[name]["changed"]} 人选择有变化。'
                    if count else "没有两轮均填的编号，无法判断个体变化。")
            yield f"<p>{info}</p>"
    yield "</details>"


def _comparison_page(data, status):
    template = Path(__file__).with_name("expert_comparison.html").read_text("utf8")
    attendance = data["attendance"]
    note = ("已核对两轮逐份评分与表决，只比较同一匿名编号两轮都有填写的字段。"
            if data["paired"] else "未核对逐份回收表，仅显示各轮分布，无法判断个体变化。")
    head = (f'<div class="tag">{escape(status)}</div><h1>两轮专家审阅对照</h1>'
            f'<p>共 {len(data["items"])} 个条目，计划 {attendance["planned"]} 人。'
            f'两轮均交 {attendance["both"]} 人，仅交首轮 {attendance["firstOnly"]} 人，'
            f'仅交第二轮 {attendance["secondOnly"]} 人，两轮未交 {attendance["neither"]} 人。</p><p>{note}</p>')
    contents = "\n".join(line for code, row in data["items"].items() for line in _comparison_item(code, row))
    return template.replace("<!--SUMMARY-->", head).replace("<!--ITEMS-->", contents)


def compare(first, second, out, *, first_files=None, second_files=None):
    """Compare aggregate distributions and, only with both sets of verified CSVs, linked responses."""
    if (first_files is None) != (second_files is None):
        raise ValueError("核对逐份评分须同时提供两轮全部回收表")
    before, a = _summary_and_replies(first, 1, first_files)
    after, b = _summary_and_replies(second, 2, second_files)
    scope = set(before["items"])
    if (before["previous"] is not None or after["previous"] != before["id"] or
            before["panel"] != after["panel"] or before["protocol"] != after["protocol"] or
            scope != set(after["items"]) or scope != set(after["changes"]) or
            set(before["sources"]) != set(after["sources"])):
        raise ValueError("两轮汇总的前后关系、审阅规则、编号或条目范围不一致")
    old, new = set(before["returned"]), set(after["returned"])
    attendance = {"planned": len(before["panel"]), "both": len(old & new),
                  "firstOnly": len(old - new), "secondOnly": len(new - old),
                  "neither": len(set(before["panel"]) - old - new)}
    rows = {}
    for code, (version, title) in after["items"].items():
        task = code.split(".")[0].lower()
        rows[code] = {
            "title": title, "versions": [before["items"][code][0], version],
            "revision": after["changes"][code], "releaseChanged": before["sources"][task] != after["sources"][task],
            "first": _distribution(before, code), "second": _distribution(after, code),
            "pairs": _item_pairs(code, a, b),
        }
    rehearsal = before["protocol"].strip() in ("", NOT_SET)
    status = "演练专用 · 未登记规则" if rehearsal else "待按事前登记规则人工复核"
    data = {"kind": "comparison", "round": 2, "summaries": [before["id"], after["id"]],
            "attendance": attendance, "paired": a is not None, "items": rows,
            "rehearsal": rehearsal, "releaseAuthorized": False}
    page = _comparison_page(data, status)
    table = [_comparison_row(code, row, status) for code, row in rows.items()]
    out.mkdir(parents=True, exist_ok=False)
    _write_record(out / "comparison.json", data)
    _write_csv(out / "comparison.csv", list(table[0]), (row.values() for row in table))
    (out / "comparison.html").write_text(page, encoding="utf8")
    return f"两轮对照 {len(rows)} 个条目。{status}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    new = commands.add_parser("prepare", help="生成独立发放材料及空白审阅表")
    new.add_argument("--out", type=Path, required=True, help="新建输出目录")
    new.add_argument("--experts", type=int, choices=[3, 4, 5], help="首轮匿名编号数量")
    new.add_argument("--protocol", type=Path, help="首轮事前登记判据和共识规则，UTF-8 纯文本")
    new.add_argument("--previous", type=Path, help="第二轮所需的首轮 summary.json")
    new.add_argument("--changes", type=Path, help="已填妥并去标识的首轮 changes.csv")
    summary = commands.add_parser("collect", help="核对 3 至 5 份回收表并统计，不自动判定通过")
    summary.add_argument("--out", type=Path, required=True, help="新建输出目录")
    summary.add_argument("--kit", type=Path, required=True, help="原发放材料目录")
    summary.add_argument("files", type=Path, nargs="+", help="各匿名专家的独立回收表")
    comparison = commands.add_parser("compare", help="并列显示两轮意见，可选核对同一编号的变化")
    comparison.add_argument("--first", type=Path, required=True, help="首轮 summary.json")
    comparison.add_argument("--second", type=Path, required=True, help="第二轮 summary.json")
    comparison.add_argument("--first-files", type=Path, nargs="+", help="首轮回收时的全部 CSV")
    comparison.add_argument("--second-files", type=Path, nargs="+", help="第二轮回收时的全部 CSV")
    comparison.add_argument("--out", type=Path, required=True, help="新建的组织者对照目录")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            protocol = args.protocol.read_text(encoding="utf-8-sig") if args.protocol else None
            message = prepare(args.out, experts=args.experts, protocol=protocol,
                              previous=args.previous, changes=args.changes)
        elif args.command == "collect":
            message = collect(args.kit, args.out, args.files)
        else:
            message = compare(args.first, args.second, args.out,
                              first_files=args.first_files, second_files=args.second_files)
    except (OSError, ValueError, csv.Error, KeyError, TypeError) as exc:
        parser.error(f"未完成，请检查文件与版本。{exc}")
    print(f"{message}　{args.out}")


if __name__ == "__main__":
    main()
