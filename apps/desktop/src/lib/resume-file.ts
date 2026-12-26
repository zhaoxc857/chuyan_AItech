export const RESUME_ACCEPT = ".txt,.md,.docx,.pdf";
export const RESUME_FILE_HINT = "支持 UTF-8 TXT、MD、DOCX 和文字版 PDF，文件不超过 5 MB，PDF 最多 10 页。仅在本机提取文字。";

const MAX_FILE_SIZE = 5 * 1024 * 1024;
const MAX_DOCUMENT_SIZE = 2 * 1024 * 1024;
const WORD_NAMESPACES = new Set([
  "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
  "http://purl.oclc.org/ooxml/wordprocessingml/main",
]);

class ResumeReadError extends Error {}

function decodeUtf8(bytes: Uint8Array): string {
  return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
}

async function readDocx(bytes: Uint8Array): Promise<string> {
  const [{ unzipSync }, { SaxesParser }] = await Promise.all([import("fflate"), import("saxes")]);
  const bodyPath = "word/document.xml";
  let size: number | undefined;
  let entries = 0;
  // 过滤发生在解压前。只为唯一的正文分配缓冲区，不展开图片、关系表或嵌入对象。
  const entriesByName = unzipSync(bytes, {
    filter(entry) {
      if (++entries > 2048) throw new ResumeReadError("DOCX 内部文件过多，请另存为精简的 DOCX 或纯文本。");
      if (/vbaProject\.bin$/i.test(entry.name)) throw new ResumeReadError("不支持含宏的文档，请另存为不含宏的 DOCX。");
      if (entry.name !== bodyPath) return false;
      if (size !== undefined) throw new ResumeReadError("DOCX 中存在重复正文，请重新另存文件。");
      if (entry.originalSize > MAX_DOCUMENT_SIZE || (!entry.compression && entry.size > MAX_DOCUMENT_SIZE)) {
        throw new ResumeReadError("DOCX 正文解压后超过 2 MB，请精简文档或粘贴文字。");
      }
      size = entry.originalSize;
      return true;
    },
  });
  const body = entriesByName[bodyPath];
  if (!body || body.length !== size) throw new ResumeReadError("DOCX 正文缺失或损坏，请重新另存文件。");
  const xml = decodeUtf8(body);
  if (/<!DOCTYPE|<!ENTITY/i.test(xml)) throw new ResumeReadError("DOCX 包含不支持的文档声明，请另存为纯文本。");

  const parser = new SaxesParser({ xmlns: true });
  const parts: string[] = [];
  let depth = 0;
  let inBody = false;
  let seenBody = false;
  let textDepth = 0;
  let runDepth = 0;
  let skipDepth = 0;
  parser.on("opentag", (tag) => {
    if (++depth > 128) throw new ResumeReadError("DOCX 层级过深，请另存为纯文本。");
    const word = WORD_NAMESPACES.has(tag.uri);
    if (depth === 1 && !(word && tag.local === "document")) throw new ResumeReadError("无法识别 DOCX 正文。");
    if (skipDepth || !word) return;
    if (depth === 2 && tag.local === "body") inBody = seenBody = true;
    if (!inBody) return;
    if (tag.local === "r") runDepth = depth;
    else if (tag.local === "vanish" && runDepth) {
      const value = Object.values(tag.attributes).find((attr) => attr.local === "val")?.value;
      if (!value || !["0", "false", "off"].includes(value)) skipDepth = runDepth;
    }
    else if (tag.local === "del" || tag.local === "moveFrom") skipDepth = depth;
    else if (tag.local === "t") textDepth = depth;
    else if (tag.local === "tab") parts.push("\t");
    else if (tag.local === "br" || tag.local === "cr") parts.push("\n");
  });
  const appendText = (value: string) => {
    if (textDepth && textDepth === depth && !skipDepth) parts.push(value);
  };
  parser.on("text", appendText);
  parser.on("cdata", appendText);
  parser.on("closetag", (tag) => {
    if (!skipDepth && inBody && WORD_NAMESPACES.has(tag.uri) && tag.local === "p" && parts.at(-1) !== "\n") parts.push("\n");
    if (depth === textDepth) textDepth = 0;
    if (depth === runDepth) runDepth = 0;
    if (depth === skipDepth) skipDepth = 0;
    if (depth === 2) inBody = false;
    depth--;
  });
  parser.write(xml).close();
  if (!seenBody) throw new ResumeReadError("无法识别 DOCX 正文。");
  return parts.join("");
}

/** 只读取用户选择的本地文件。保留完整文字，字数上限由编辑器提示。 */
export async function readResumeFile(file: File): Promise<string> {
  const extension = /\.[^.]+$/.exec(file.name)?.[0].toLowerCase();
  if (!extension || !RESUME_ACCEPT.split(",").includes(extension)) {
    throw new ResumeReadError("不支持该文件格式，请另存为 TXT、MD、DOCX 或文字版 PDF。");
  }
  if (!file.size) throw new ResumeReadError("文件为空，请重新选择。");
  if (file.size > MAX_FILE_SIZE) throw new ResumeReadError("文件超过 5 MB，请精简后重试或直接粘贴文字。");
  let text: string;
  try {
    const bytes = new Uint8Array(await file.arrayBuffer());
    if (extension === ".docx") {
      text = await readDocx(bytes);
    } else if (extension === ".pdf") {
      if (!new TextDecoder().decode(bytes.subarray(0, 1024)).includes("%PDF-")) {
        throw new ResumeReadError("无法识别 PDF，请检查文件格式。");
      }
      const { readPdfText } = await import("./resume-pdf.mjs");
      text = await readPdfText(bytes, ResumeReadError);
    } else {
      text = decodeUtf8(bytes);
      if (text.includes("\0")) throw new ResumeReadError("内容不像纯文本，请另存为 UTF-8 文本。");
    }
  } catch (error) {
    if (error instanceof ResumeReadError) throw error;
    if (extension === ".pdf") throw new ResumeReadError("PDF 无法读取，可能已损坏。请重新导出文字版 PDF 或直接粘贴。");
    if (extension === ".docx") throw new ResumeReadError("DOCX 无法读取，文件可能损坏或已加密。请重新另存后再试。");
    throw new ResumeReadError("无法读取文本，请另存为 UTF-8 编码后重试。");
  }
  text = text.replace(/\r\n?/g, "\n").trim();
  if (!text) throw new ResumeReadError("文件中没有可读取的文字，请检查内容或直接粘贴。");
  return text;
}
