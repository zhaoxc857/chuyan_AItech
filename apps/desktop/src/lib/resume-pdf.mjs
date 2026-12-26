const MAX_PAGES = 10;
const MAX_TEXT = 2 * 1024 * 1024;

/** 只提取文字层。没有 PDF 查看器，不渲染页面，也不执行附件、交互表单或链接。 */
async function extract(task, ReadError) {
  const pdf = await task.promise;
  if (pdf.numPages > MAX_PAGES) throw new ReadError("PDF 超过 10 页，请仅保留简历相关页面后重试。");
  const parts = [];
  let length = 0;
  for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber++) {
    const page = await pdf.getPage(pageNumber);
    const reader = page.streamTextContent().getReader();
    try {
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        for (const item of value.items) {
          if (!("str" in item)) continue;
          length += item.str.length + 1;
          if (length > MAX_TEXT) throw new ReadError("PDF 提取的文字过多，请精简后重试。");
          if (item.str) parts.push(item.str);
          if (item.hasEOL) parts.push("\n");
        }
      }
      if (parts.at(-1) !== "\n") parts.push("\n");
    } finally {
      reader.releaseLock();
      page.cleanup();
    }
  }
  const text = parts.join("").trim();
  if (!text) throw new ReadError("PDF 没有可读取的文字，可能是扫描件。请使用文字版 PDF 或直接粘贴。");
  return text;
}

/**
 * Webpack 将同版本 worker 编为本机 JS 资源，使用应用自身的静态资源路径。
 * 每次读取独立启动和释放。无浏览器的本机测试使用 PDF.js 自带的 Node 适配。
 * @param {Uint8Array} bytes
 * @param {new (message: string) => Error} ReadError
 * @returns {Promise<string>}
 */
export async function readPdfText(bytes, ReadError) {
  const { getDocument, PDFWorker, VerbosityLevel } = typeof window === "undefined"
    ? await import(/* webpackIgnore: true */ "pdfjs-dist/legacy/build/pdf.mjs")
    : await import("pdfjs-dist");
  const port = typeof window === "undefined" ? null :
    new Worker(new URL("pdfjs-dist/build/pdf.worker.min.mjs", import.meta.url), { type: "module" });
  let worker;
  let task;
  let timer;
  try {
    const verbosity = VerbosityLevel.ERRORS;
    worker = port ? new PDFWorker({ port, verbosity }) : undefined;
    task = getDocument({
      data: bytes, worker, verbosity, isEvalSupported: false, enableXfa: false,
      disableFontFace: true, useSystemFonts: false, useWorkerFetch: false,
      disableRange: true, disableStream: true, disableAutoFetch: true,
      isOffscreenCanvasSupported: false, maxImageSize: 0,
    });
    const stopped = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new ReadError("PDF 读取超时，请精简文件或直接粘贴文字。")), 20000);
      port?.addEventListener("error", () => reject(new ReadError("本机 PDF 解析器未能启动，请重新打开应用或粘贴文字。")), { once: true });
    });
    return await Promise.race([extract(task, ReadError), stopped]);
  } catch (error) {
    if (error?.name === "PasswordException") throw new ReadError("PDF 已加密，请提供不需要密码的文件。");
    throw error;
  } finally {
    clearTimeout(timer);
    // 异常 worker 可能无法回应销毁请求，不能在这里无限等待。
    if (task) void task.destroy().catch(() => {});
    worker?.destroy();
    port?.terminate();
  }
}
