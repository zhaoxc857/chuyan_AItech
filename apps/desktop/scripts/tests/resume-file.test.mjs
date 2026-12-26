import assert from "node:assert/strict";
import test from "node:test";
import { createSourceLoader } from "./load-source.mjs";

async function reader() {
  const pdf = await import("../../src/lib/resume-pdf.mjs");
  return createSourceLoader({ mocks: { "./resume-pdf.mjs": pdf } })("lib/resume-file.ts");
}

function resume(name, data) {
  return new File([data], name);
}

test("简历入口只声明本机可读格式，UTF-8 文本保留中文和换行", async () => {
  const { readResumeFile, RESUME_ACCEPT, RESUME_FILE_HINT } = await reader();
  assert.equal(RESUME_ACCEPT, ".txt,.md,.docx,.pdf");
  assert.match(RESUME_FILE_HINT, /5 MB/);
  assert.match(RESUME_FILE_HINT, /10 页/);
  for (const name of ["项目.TXT", "简历.md"]) {
    assert.equal(await readResumeFile(resume(name, "\uFEFF项目经理\r\n验证📆排期\r目标")), "项目经理\n验证📆排期\n目标");
  }
  const long = "📆".repeat(20001);
  assert.equal(await readResumeFile(resume("长简历.txt", long)), long, "字数上限由编辑器提示，读取器不得静默截断");
});

test("读取前拒绝过大、空白、二进制、损坏或格式不支持的文件", async () => {
  const { readResumeFile } = await reader();
  await assert.rejects(readResumeFile({ name: "大简历.pdf", size: 5242881 }), /5 MB/);
  await assert.rejects(readResumeFile(resume("旧版.doc", "x")), /不支持|另存/);
  await assert.rejects(readResumeFile(resume("空白.md", "  \r\n ")), /空|文字/);
  await assert.rejects(readResumeFile(resume("空白.txt", "")), /空/);
  await assert.rejects(readResumeFile(resume("错码.txt", new Uint8Array([0xff, 0x80]))), /UTF-8/);
  await assert.rejects(readResumeFile(resume("其他.txt", "PK\0\x02")), /UTF-8|文本/);
  await assert.rejects(readResumeFile(resume("坏.docx", "abc")), /DOCX/);
  await assert.rejects(readResumeFile(resume("坏.pdf", "abc")), /PDF/);
  await assert.rejects(readResumeFile(resume("坏.pdf", "%PDF-1.4\n%%EOF")), /PDF/);
});

const ns = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
const word = (paragraphs) => `<?xml version="1.0"?><w:document xmlns:w="${ns}"><w:body>${paragraphs}</w:body></w:document>`;
async function docx(xml, other = {}, level = 6) {
  const { zipSync, strToU8 } = await import("fflate");
  return resume("经历.docx", zipSync({ "word/document.xml": strToU8(xml), ...other }, { level }));
}

test("DOCX 只提取正文和表格中的可见文字，支持分段、制表符、换行与转义", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => { throw new Error("不得访问网络"); });
  const { readResumeFile } = await reader();
  const xml = word(`<w:p><w:r><w:t>项目</w:t><w:t>经理 &amp; 协调</w:t><w:tab/><w:t>2026</w:t>
    <w:br/><w:t>组织交付</w:t><w:instrText>HYPERLINK "外部地址"</w:instrText></w:r></w:p>
    <w:del><w:r><w:t>删除内容</w:t></w:r></w:del>
    <w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>已隐藏的文本</w:t></w:r></w:p>
    <w:tbl><w:tr><w:tc><w:p><w:r><w:t>按期验收</w:t></w:r></w:p></w:tc></w:tr></w:tbl>`);
  for (const level of [0, 6]) {
    const file = await docx(xml, { "word/comments.xml": new TextEncoder().encode("注释不得导入") }, level);
    assert.equal(await readResumeFile(file), "项目经理 & 协调\t2026\n组织交付\n按期验收");
  }
  assert.equal(fetch.mock.callCount(), 0);
});

test("DOCX 拒绝宏、非文档内容、实体、损坏结构与正文解压超限", async () => {
  const { readResumeFile } = await reader();
  await assert.rejects(readResumeFile(await docx(word(""), { "word/vbaProject.bin": new Uint8Array(1) })), /宏/);
  await assert.rejects(readResumeFile(await docx("<notword/>")), /DOCX/);
  await assert.rejects(readResumeFile(await docx("<!DOCTYPE x><x/>")), /DOCX|声明/);
  await assert.rejects(readResumeFile(await docx(word("<w:p><w:r>"))), /DOCX/);
  await assert.rejects(readResumeFile(await docx(word("<w:p/>"))), /空|文字/);
  await assert.rejects(readResumeFile(await docx(word(" ".repeat(2 * 1024 * 1024)))), /解压|正文过大/);
});

/** 生成最小可选中文字 PDF，无外部资源、附件或专用生成器。 */
function samplePdf(lines) {
  const pages = lines.map((_, i) => 4 + i * 2);
  const objects = [
    "<< /Type /Catalog /Pages 2 0 R >>",
    `<< /Type /Pages /Count ${pages.length} /Kids [${pages.map(n => n + " 0 R").join(" ")}] >>`,
    "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
  ];
  lines.forEach((line, i) => {
    const content = line ? `BT /F1 12 Tf 72 720 Td (${line}) Tj ET` : " ";
    objects.push(
      `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents ${pages[i] + 1} 0 R >>`,
      `<< /Length ${content.length} >>\nstream\n${content}\nendstream`,
    );
  });
  let data = "%PDF-1.4\n";
  let xref = `xref\n0 ${objects.length + 1}\n0000000000 65535 f \n`;
  objects.forEach((body, i) => {
    xref += String(data.length).padStart(10, "0") + " 00000 n \n";
    data += `${i + 1} 0 obj\n${body}\nendobj\n`;
  });
  return resume("resume.pdf", data + xref + `trailer\n<< /Size ${objects.length + 1} /Root 1 0 R >>\nstartxref\n${data.length}\n%%EOF`);
}

test("PDF 离线按页读取可选中文字，扫描件和超页不假装成功", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => { throw new Error("不得访问网络"); });
  const { readResumeFile } = await reader();
  assert.equal(await readResumeFile(samplePdf(["Designer", "QA and PM"])), "Designer\nQA and PM");
  await assert.rejects(readResumeFile(samplePdf([""])), /扫描|文字/);
  await assert.rejects(readResumeFile(samplePdf(Array(11).fill("work"))), /10 页/);
  assert.equal(fetch.mock.callCount(), 0);
});
