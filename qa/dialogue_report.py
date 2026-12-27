"""将合成的场景回放呈现为可离线浏览的单个网页。"""

from __future__ import annotations

from html import escape

_PAGE = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>职业对话回放 · 雏雁计划</title>
<style>
*{box-sizing:border-box}
:root{--ink:#152f35;--soft:#50666b;--accent:#07665d;--line:#d7e2df;--tint:#e9f6f0}
body{margin:0;color:var(--ink);background:#f5f7f5;font:16px/1.75 "Microsoft YaHei","PingFang SC",system-ui,sans-serif;overflow-wrap:anywhere}
header{background:#123a3c;color:white}
main,.mast{width:min(1152px,92%);margin:auto}
.mast{display:flex;align-items:center;justify-content:space-between;gap:14px;flex-wrap:wrap;padding:19px 0}
.brand{display:flex;align-items:center;gap:10px;font-weight:700}
.brand svg{width:32px;height:32px}
h1,h2,h3,p,blockquote{margin:0}
h1{font-size:18px;padding-left:14px;border-left:1px solid #78918e;margin-left:4px}
.mast p{color:#deeeea;font-size:14px}
nav:not([hidden]),.options,.choose,.heading{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
nav{justify-content:space-between;padding:20px 0;border-bottom:1px solid var(--line)}
button,select{font:inherit;font-size:15px;cursor:pointer;color:var(--ink);border:1px solid #bdceca;background:white;padding:7px 13px;border-radius:9px;min-height:42px}
button:hover,select:hover{background:#edf4f2}
button[aria-pressed=true]{background:var(--accent);color:white;border-color:var(--accent)}
:focus-visible{outline:3px solid #d07217;outline-offset:3px}
button:disabled{opacity:.48;cursor:default}
.choose{flex:1;max-width:510px}
select{min-width:0;flex:1;text-overflow:ellipsis}
article{padding:28px 0 52px}
.heading{gap:12px}
h2{font-size:clamp(22px,3vw,30px);line-height:1.36;letter-spacing:.02em}
.code{color:var(--accent);background:#d8ede5;font-weight:700;padding:3px 12px;border-radius:6px;font-size:14px}
.focus{display:flex;gap:12px;align-items:baseline;margin:10px 0 22px;color:var(--soft)}
.focus b{color:#854415;white-space:nowrap}
blockquote{padding:15px 22px;background:var(--tint);border-left:4px solid var(--accent);border-radius:0 12px 12px 0}
blockquote b,.reply b{color:var(--accent)}
h3{font-size:20px;margin:25px 0 12px}
small{font-size:14px;color:var(--soft);font-weight:400;margin-left:12px;display:inline-block}
.cards{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:16px}
.card,.rounds,.branch{border:1px solid var(--line);border-radius:14px;overflow:hidden;background:white}
details{margin-top:18px}
summary{color:var(--accent);font-weight:bold;cursor:pointer;line-height:1.6;padding:10px 14px;background:var(--tint);border-radius:9px}
summary:focus-visible{outline:3px solid #d07217;outline-offset:3px}
.card{display:grid;grid-row:span 2;grid-template-rows:subgrid;row-gap:0}
.card:first-child{border-color:#68a89b}
.card div{padding:15px 18px}
.card b,blockquote b,ol b{display:block;font-size:14px;margin-bottom:4px}
.paths:not([hidden]){display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
.outcome{font-size:15px;color:var(--soft);margin-top:10px}
.outcome strong{color:var(--accent);margin-right:10px}
.outcome.closed strong{color:#944116}
.review{background:#fdf3e4;color:#603d1e;padding:14px 18px;border-radius:10px;margin-top:12px;font-size:15px}
.review b{display:block;margin-bottom:4px}
.event{display:block;font-size:13px;color:#854415}
.card span{font-weight:400;color:var(--soft);padding-left:8px}
.reply{background:#f2f9f6;border-top:1px solid var(--line)}
ol{padding:0;list-style:none;margin:0}
ol li{display:grid;grid-template-columns:80px 1fr 1.2fr;padding:20px;gap:18px}
ol li+li{border-top:1px solid var(--line)}
.number{font-size:14px;color:var(--soft);font-variant-numeric:tabular-nums}
.response b,.number{color:var(--accent)}
.back{display:inline-block;margin-top:16px;color:var(--accent);text-underline-offset:4px}
.answer b,.card div:first-child b{color:#465975}
article p{white-space:pre-wrap}
@media(max-width:850px){
 .mast{gap:8px}.choose{flex-basis:100%;max-width:none}
 .cards{grid-template-columns:1fr;gap:12px}
 .card{grid-row:auto;grid-template-rows:auto}
 ol li{grid-template-columns:1fr;padding:16px;gap:12px}
 .response{border-left:3px solid #92c9b9;padding-left:12px}
 .options{width:100%;gap:5px}.options button{flex:1;padding:6px 0;font-size:14px}
 .choose{gap:6px}.choose button,.choose select{padding-inline:8px;font-size:14px}
 .mast p{font-size:13px}article{padding-top:20px}
 blockquote,.card div{padding:13px 15px}
 small{display:block;margin:3px 0 0}
}
@media(max-width:460px){.choose label{display:none}.options button{font-size:13px}}
@media print{nav:not([hidden]){display:none}.rounds li,.card{break-inside:avoid}}
</style>
<header><div class="mast">
 <div class="brand">
  <svg viewBox="0 0 36 36" aria-hidden="true"><rect width="36" height="36" rx="10" fill="#bde8d7"/>
   <path fill="#123a3c" d="m5 16 24-9-8 22-5-9 8-9-11 8z"/></svg>
  雏雁计划<h1>职业对话回放</h1>
 </div>
 <p>合成作答 · 本机脚本模拟 · 未调用云端模型</p>
</div></header>
<main>
"""

_SCRIPT = """</main>
<script>
const nav = document.querySelector('nav');
const scenes = [...document.querySelectorAll('article')];
const picker = document.querySelector('select');
const buttons = nav.querySelectorAll('[data-role]');
const prev = document.getElementById('prev'), next = document.getElementById('next');
let shown, current;
function choose(index) {
  if (current) current.hidden = true;
  current = shown[index];
  current.hidden = false;
  picker.selectedIndex = index;
  prev.disabled = index === 0;
  next.disabled = index === shown.length - 1;
}
function filter(button) {
  buttons.forEach(b => b.setAttribute('aria-pressed', b === button));
  const role = button.dataset.role;
  shown = scenes.filter(s => !role || s.dataset.role === role);
  picker.replaceChildren(...shown.map(s => new Option(s.dataset.name)));
  choose(Math.max(0, shown.indexOf(current)));
}
if (scenes.length) {
  scenes.forEach(s => s.hidden = true);
  buttons.forEach(b => b.onclick = () => filter(b));
  picker.onchange = () => choose(picker.selectedIndex);
  prev.onclick = () => choose(picker.selectedIndex - 1);
  next.onclick = () => choose(picker.selectedIndex + 1);
  filter(buttons[0]);
  const start = shown.findIndex(s => s.dataset.id === 'c02');
  if (start >= 0) choose(start);
  nav.hidden = false;
  scenes.forEach(s => {
    const controls = s.querySelector('.paths');
    if (!controls) return;
    const toggles = [...controls.querySelectorAll('button')];
    function switchPath(button) {
      toggles.forEach(b => {
        b.setAttribute('aria-pressed', b === button);
        document.getElementById(b.getAttribute('aria-controls')).hidden = b !== button;
      });
    }
    toggles.forEach(b => b.onclick = () => switchPath(b));
    switchPath(toggles[0]);
    controls.hidden = false;
  });
}
</script>
</html>
"""


def _rows(turns: list[dict], role: str) -> str:
    def event(pair: dict) -> str:
        label = "结束对话" if pair.get("endReason") else pair.get("event")
        return f'<span class="event">{escape(label)}</span>' if label else ""

    return "".join(
        f'<li><strong class="number">第 {i} 轮{event(pair)}</strong>'
        f'<div class="answer"><b>练习者</b><p>{escape(pair["answer"])}</p></div>'
        f'<div class="response"><b>{role}</b><p>{escape(pair["reply"])}</p></div></li>'
        for i, pair in enumerate(turns, 1)
    )


def _paths(scene: dict, role: str, code: str) -> str:
    if not scene.get("end") or not scene.get("repair"):
        return ""
    buttons, panels = [], []
    for name, label in (("end", "再次冒犯"), ("repair", "道歉并补救")):
        turns = scene[name]
        closed = bool(turns[-1].get("endReason"))
        result = f"第 {len(turns)} 轮结束" if closed else "对话继续"
        note = "留意对方愿意继续谈的条件，以及还没解决的顾虑。"
        feedback = ""
        if closed:
            note = "普通练习会自动提交已有作答。下方为单次本机评审预览。"
            review = scene.get("review")
            if review:
                feedback = (
                    f'<div class="review"><b>沟通协作 · {escape(review["code"])} · {review["level"]} 级</b>'
                    f'<p>{escape(review["finding"])}</p><p>{escape(review["action"])}</p></div>'
                )
            else:
                feedback = (
                    '<div class="review"><b>本题没有适用的沟通指标</b>'
                    '复盘页会单独提示这句话的影响和挽回方式。仅凭这两句无法判断本题的其他能力。</div>'
                )
        buttons.append(f'<button aria-controls="{code}-{name}">{label}</button>')
        panels.append(
            f'<section id="{code}-{name}" aria-label="{label}">'
            f'<ol class="branch">{_rows(turns, role)}</ol>'
            f'<p class="outcome{" closed" if closed else ""}"><strong>{result}</strong>{note}</p>{feedback}</section>'
        )
    return (
        '<h3>触碰底线之后<small>同一句冒犯，试试两种走向。</small></h3>'
        f'<div class="paths" role="group" aria-label="选择对话走向" hidden>{"".join(buttons)}</div>'
        + "".join(panels)
    )


def _scene(scene: dict) -> str:
    code = escape(scene["id"].upper())
    role, title = escape(scene["role"]), escape(scene["title"])
    turns = scene["turns"]
    cards = "".join(
        f'<div class="card"><div><b>作答{label}{hint}</b><p>{escape(pair["answer"])}</p></div>'
        f'<div class="reply"><b>{role}回应</b><p>{escape(pair["reply"])}</p></div></div>'
        for label, pair, hint in zip(
            "一二三", [turns[0], *scene["alternatives"]], ["<span>含后续对话</span>", "", ""], strict=True,
        )
    )
    branch = ""
    if scene.get("recovery"):
        branch = (
            "<details><summary>换条路试试 · 反问后连发三个问号，第六轮再道歉，会怎样？</summary>"
            f'<ol class="branch">{_rows(scene["recovery"], role)}</ol></details>'
        )
    return f"""<article data-id="{code.lower()}" data-role="{role}" data-name="{code}　{title}">
<div class="heading"><span class="code">{code} · {role}</span><h2>{title}</h2></div>
<p class="focus"><b>观察点</b>{escape(scene["focus"])}</p>
<blockquote><b>{role}开场</b><p>{escape(scene["opening"])}</p></blockquote>
{_paths(scene, role, code)}
<h3>三种开场对照<small>同一个问题，换个说法，看看对方怎么接。</small></h3>
<div class="cards">{cards}</div>
{branch}
<h3>完整对话<small>从作答一开始，连续回放 {len(turns)} 轮。</small></h3>
<ol class="rounds">{_rows(turns, role)}</ol>
<a class="back" href="#pick">返回选题</a>
</article>
"""


def render(scenes: list[dict]) -> str:
    """只把场景数据写入转义后的文本及属性，脚本不解析外部 HTML。"""
    choices = []
    for role in ("", "客户", "面试官", "项目经理"):
        count = sum(1 for scene in scenes if not role or scene["role"] == role)
        if count:
            choices.append(f'<button data-role="{role}">{role or "全部"} {count}</button>')
    controls = f"""<nav hidden id="pick" aria-label="选择回放场景">
<div class="options" role="group" aria-label="按角色筛选">{"".join(choices)}</div>
<div class="choose"><label for="picker">选题</label>
<select id="picker" aria-label="按题号选题"></select>
<button id="prev">上一题</button><button id="next">下一题</button></div>
</nav>
"""
    return _PAGE + controls + "".join(map(_scene, scenes)) + _SCRIPT
