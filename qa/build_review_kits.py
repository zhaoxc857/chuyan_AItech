"""Build separate offline review kits from the current release, without copying test returns."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research"))
import blind_rating
import expert_forms
import expert_review

RELEASE = "CareerSim-0.7.2"
MSI = RELEASE + "-windows-x64-zh-CN.msi"
NSIS = RELEASE + "-windows-x64-setup.exe"
SOURCES = (
    "VERSION.md", "contracts/tools/pack_digest.py", "contracts/openapi/v1.json",
    "design.md", "docs/architecture.md", "docs/review-0.4.2.md",
    "docs/修复与验收-0.1.2.md", "docs/发布与验收-0.1.3.md",
    "qa/ACCEPTANCE.md", "qa/STABILIZATION-v0.1.1.md", "qa/verify_msi_startup.py", "research/HANDOFF.md",
    "docs/releases/pilot-feedback.md", "docs/releases/study-check.md",
    "docs/releases/roadmap-068-072.md", "docs/review-0.6.7.md",
    "docs/chatgpt-and-feedback.md", "docs/delivery-and-study.md", "docs/roadmap-acceptance.md",
    "docs/ai-and-scoring.md", "docs/domain-and-api.md", "docs/releases/chatgpt-windows-check.md",
    "research/expert_review.py", "research/test_expert_review.py", "research/expert_comparison.html",
    "qa/pilot-feedback.html", "qa/pilot_summary.py", "qa/test_pilot_summary.py", "qa/test_build_review_kits.py",
    "docs/releases/cloud-review.md", "docs/releases/expert-review.md", "docs/releases/release-checklist.md",
    "qa/README.md", "qa/build_review_kits.py", "qa/cloud-review-summary.html", "qa/cloud-review.html",
    "qa/cloud-review.js", "qa/cloud-review.css", "qa/cloud-review.test.mjs",
    "qa/cloud-review.samples.mjs", "qa/cloud-review.browser.cjs",
    "qa/expert-form.browser.cjs", "qa/verify_expert_forms.py",
    "qa/blind-rating.browser.cjs", "qa/verify_blind_ratings.py",
    "research/expert_form.html", "research/expert_forms.py", "research/test_expert_forms.py",
    "research/blind_packet.py", "research/blind_rating.py", "research/blind_rating.html",
    "research/test_blind_packet.py", "research/test_blind_rating.py", "research/receipt_importer.py",
    "research/study_summary.py", "research/metrics.py", "research/README.md", "research/analysis_plan.md",
    "research/test_study_summary.py", "research/test_receipt_importer.py", "research/test_metrics.py",
    "research/test_metrics_inference.py", "research/test_metrics_cli.py", "research/test_tier5_adversarial.py",
)


def put(base: Path, name: str, data: bytes | str):
    output = base / name
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(data.encode("utf8") if isinstance(data, str) else data)


def render(name: str, style: str) -> str:
    page = (ROOT / "qa" / name).read_text("utf8")
    script = (ROOT / "qa/cloud-review.js").read_text("utf8")
    for tag, replacement in (
        ('<link rel="stylesheet" href="cloud-review.css">', f'<style>{style}</style>'),
        ('<script src="cloud-review.js"></script>', f'<script>{script}</script>'),
    ):
        if page.count(tag) != 1:
            raise ValueError(f"页面资源标记有变动，请检查 {name}。")
        page = page.replace(tag, replacement)
    return page


def home(style: str, organizer: bool) -> str:
    if organizer:
        title = "组织验收"
        note = "本包含题库和专家演练材料，仅供组织者。给普通试用者只发试用者包和相应安装程序。"
        cards = [
            ("01", "记录首启与后续使用", "查验安装包摘要，按设备和安装方式记录。首次退出、重试成功须分别保留。试用表由增补源码中的 qa/pilot_summary.py 汇总。",
             "查看试用表说明", "增补源码/docs/releases/pilot-feedback.md"),
            ("02", "核对实际 AI 表现", "只收最终核对单。整份报告能对照时，再看两稿是否在同一指标上引用了关键句并给出评语。演练单列，问题保留。", "汇总核对单", "cloud-review-summary.html"),
            ("03", "预览专家填写页", "五个编号均为未登记规则的演练页。可在本机体验逐题作答和下载草稿。演练数据不得作为专家意见。", "打开 E01 演练页", "专家演练/E01.html"),
            ("04", "准备正式专家批次", "先取得参与授权并登记判据。每人只领本人的页面，回收 CSV 后可逐项对照两轮的分布、缺项和分歧。", "查看两轮操作说明", "增补源码/docs/releases/expert-review.md"),
            ("05", "预览作答盲评", "用两份虚构作答体验对照等级锚点、下载进度和导出评分表。演练文件不能导入正式批次。", "打开盲评演练", "盲评演练.html"),
            ("06", "发放盲评与复核缺评", "核对授权和题库后，用脱敏回执生成评分页，私有映射留在组织端。各自交表后，先看回执配对与盲评配对相差几人，再看统计结果。", "查看盲评与复算步骤", "增补源码/docs/releases/study-check.md"),
        ]
        extra = """<a href="增补源码/docs/releases/cloud-review.md">了解核对条件</a>　<a href="cloud-review.html">预览试用者页面</a>
        <details><summary>如何区分收到的文件？</summary>
        <p>请分别存放试用记录表 JSON、AI 核对单 JSON、内容审阅 CSV 和作答盲评 CSV。只有 AI 核对单可放入上方汇总页。请勿把任何人的完整报告放进回收目录。</p>
        <p>复算旧盲评时，保留原回执、同批映射和每位评委的原表，另存新版结果。前后测任一题缺少人评综合分时，该生退出完整配对比较。其他可核对的评分保留。</p>
        <p>试用记录表放入增补源码下单独的 pilot-inbox 目录。在增补源码目录运行
        <code>python -B -X utf8 qa/pilot_summary.py ./pilot-inbox</code>，查看异常及缺项。</p></details>"""
    else:
        title = "开始试用"
        note = "请用虚构经历。两张表都能离线填写，关闭前记得导出。仅在本人授权且愿意使用额度时才进行云端练习。"
        cards = [
            ("01", "先记下第一次启动", "解压后核对另行提供的安装程序。若本地服务提前退出、第二次打开才正常，首启选“异常”，记录退出码和重试结果。没做的项目保留“未测”。", "打开试用记录表", "pilot-feedback.html"),
            ("02 · 选做", "再核对两次 AI 反馈", "使用本人获准的 DeepSeek API 或 ChatGPT 订阅。在桌面端用同一题完成两次普通文字练习。页面给出两稿，可以对照同一指标的引文、评语和建议。", "选择普通练习", "cloud-review.html"),
        ]
        extra = """<details><summary>在哪里选择 DeepSeek 或 ChatGPT？</summary>
        <p>登录雏雁计划正式账号，进入「账号与模式」。一次只核对一条路径。</p>
        <p><strong>DeepSeek API</strong>　分别为扮演角色和独立评审选好型号并保存。已启用 ChatGPT 时，请等正在处理的评审完成，再停用套餐。</p>
        <p><strong>ChatGPT 订阅</strong>　点 Continue with ChatGPT 登录。确认授权范围和用量，选择可用模型并启用。启用后优先使用套餐。</p>
        <p>开始前在情境详情分别看「AI 对话」和「作答评审」。如果出现模拟、预设话术或连接不可用，请按实际情况记录。这两条路径都无需安装本地大语言模型。</p></details>
        <p>填表前先选记录用途。只交已填写表单导出的最终 JSON。不要提交报告原文、账号、截图或日志。</p>"""
    items = "".join(
        f'<article><div class="tag">{step}</div><h2>{heading}</h2><p>{body}</p>'
        f'<a class="picker primary" href="{href}">{label} →</a></article>'
        for step, heading, body, label, href in cards
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'">
<title>{title} · 雏雁计划</title><style>{style}
article{{display:flex;flex-direction:column;align-items:flex-start;gap:10px}}
.box p+p,.box details+p{{margin-top:10px}} .box summary{{color:var(--accent);font-weight:bold}}
article p{{margin-bottom:12px}} .picker{{margin-top:auto;text-decoration:none}}
</style></head><body>
<header><div class="bar"><div class="identity">雏雁计划<span>v0.7.2</span></div><span class="tag">Windows x64 · 验收材料第 {4 if organizer else 2} 版</span></div></header>
<main><div class="title"><h1>{title}</h1><a href="安装包-SHA256.txt">安装包校验值</a></div>
<div class="notice">{note}</div><div class="grid">{items}</div>
<div class="box">{extra}</div></main><footer>用新版 Edge 或 Chrome 打开。此页面不会上传文件，也不会自动启动桌面应用。</footer></body></html>
"""


def verified_manifest(release: Path) -> bytes:
    raw = (release / "SHA256SUMS.txt").read_bytes()
    lines = raw.decode("utf-8-sig").splitlines()
    hashes = {name: digest for digest, name in (line.split("  ") for line in lines)}
    expected = {MSI, NSIS} if (release / NSIS).exists() else {MSI}
    if set(hashes) != expected or len(lines) != len(expected):
        raise ValueError("请提供同版 MSI 的摘要。若同时提供 EXE，也须包含其摘要。")
    for name, digest in hashes.items():
        check = sha256()
        with (release / name).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                check.update(chunk)
        if check.hexdigest() != digest:
            raise ValueError(f"{name} 的安装包校验值不一致。")
    return raw


def published_content():
    # expert_review.prepare has already validated references, publication status and release digests.
    catalog = ROOT / "content/catalog.json"
    yield catalog
    for task in json.loads(catalog.read_text("utf-8-sig"))["packs"]:
        manifest = catalog.parent / task["path"]
        yield manifest
        for filename in json.loads(manifest.read_text("utf-8-sig"))["parts"].values():
            yield manifest.parent / filename


def assemble(manifest: bytes, out: Path):
    trial, org = out / "试用者", out / "组织者"
    source = org / "增补源码"
    style = (ROOT / "qa/cloud-review.css").read_text("utf8")
    check = render("cloud-review.html", style)
    for folder in (trial, org):
        put(folder, "安装包-SHA256.txt", manifest)
        put(folder, "cloud-review.html", check)
    put(trial, "开始试用.html", home(style, False))
    put(trial, "pilot-feedback.html", (ROOT / "qa/pilot-feedback.html").read_bytes())
    put(org, "开始组织验收.html", home(style, True))
    put(org, "cloud-review-summary.html", render("cloud-review-summary.html", style))
    put(org, "盲评演练.html", blind_rating.demonstration())
    with TemporaryDirectory() as tmp:
        blank = Path(tmp) / "kit"
        expert_review.prepare(blank, experts=5)
        expert_forms.generate(blank, org / "专家演练")
        for item in published_content():
            name = item.resolve().relative_to(ROOT / "content")
            put(source, "content/" + name.as_posix(), item.read_bytes())
    for name in SOURCES:
        put(source, name, (ROOT / name).read_bytes())
    sums = []
    for folder, suffix in ((trial, "trial"), (org, "organizer")):
        file = out / f"{RELEASE}-{suffix}.zip"
        with ZipFile(file, "x") as bundle:
            for item in sorted(folder.rglob("*")):
                if item.is_file():
                    info = ZipInfo(item.relative_to(folder).as_posix(), (2026, 12, 26, 0, 0, 0))
                    info.create_system = 0
                    bundle.writestr(info, item.read_bytes(), compress_type=ZIP_DEFLATED, compresslevel=9)
        sums.append(f"{sha256(file.read_bytes()).hexdigest()}  {file.name}\n")
    put(out, "SHA256SUMS.txt", "".join(sums))


def build(release: Path, out: Path):
    if out.exists():
        raise FileExistsError("为保护旧材料，请另选一个新目录。")
    out.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=out.parent) as tmp:
        staged = Path(tmp) / "kits"
        assemble(verified_manifest(release), staged)
        staged.rename(out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", required=True, type=Path, help="存放 0.7.2 安装包和 SHA256SUMS.txt 的目录")
    parser.add_argument("--out", required=True, type=Path, help="新建的输出目录")
    args = parser.parse_args()
    build(args.release, args.out)
    print(f"已生成试用者包与组织者包。请分开发放。{args.out}")
