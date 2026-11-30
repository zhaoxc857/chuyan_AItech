import { isTauriShell } from "./desktop";

export type JsonSaveResult = "saved" | "downloaded" | "cancelled";

async function saveJsonContents(contents: string, filename: string): Promise<JsonSaveResult> {
  if (isTauriShell()) {
    const bridge = window.__TAURI__ as {
      core?: { invoke?: (command: string, args: Record<string, string>) => Promise<unknown> };
    } | undefined;
    if (!bridge?.core?.invoke) throw new Error("桌面保存接口不可用，请重新启动应用后重试。");
    const saved = await bridge.core.invoke("save_json_file", { filename, contents });
    if (typeof saved !== "boolean") throw new Error("桌面保存未返回有效结果，请重新启动应用后重试。");
    return saved ? "saved" : "cancelled";
  }

  const blob = new Blob([contents], { type: "application/json;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  try {
    anchor.href = url;
    anchor.download = filename;
    anchor.hidden = true;
    document.body.append(anchor);
    anchor.click();
    return "downloaded";
  } finally {
    anchor.remove();
    // 给浏览器时间读取 Blob；过早撤销可能使 WebView/下载管理器拿不到内容。
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
  }
}

/** 浏览器触发真实下载；Windows 桌面壳等待原生保存命令写入成功后再回执。 */
export async function downloadJsonFile(value: unknown, filename: string): Promise<JsonSaveResult> {
  const contents = JSON.stringify(value, null, 2);
  if (contents === undefined) throw new Error("没有可导出的 JSON 内容。");
  return saveJsonContents(contents, filename);
}

/** 校验并原样保存 JSON 字符串（不经 JSON.stringify 重序列化，保留服务端数值表示）。 */
export async function downloadJsonText(contents: string, filename: string): Promise<JsonSaveResult> {
  if (typeof contents !== "string" || contents.trim().length === 0) {
    throw new Error("没有可导出的 JSON 内容。");
  }
  try {
    JSON.parse(contents);
  } catch {
    throw new Error("导出内容不是有效的 JSON。");
  }
  return saveJsonContents(contents, filename);
}

export function jsonSaveMessage(result: JsonSaveResult): string {
  if (result === "saved") return "文件已保存。";
  if (result === "cancelled") return "已取消保存，未导出文件。";
  return "下载已开始，请按浏览器提示保存文件。";
}

export function jsonSaveError(error: unknown): string {
  return error instanceof Error ? error.message
    : typeof error === "string" && error ? error
      : "文件保存失败，请检查连接、目录权限和可用空间后重试。";
}

const WINDOWS_RESERVED_STEM_RE = /^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)/i;
const UNSAFE_FILENAME_CHAR_RE = new RegExp("[\\u0000-\\u001f\\u007f/\\\\:<>\"|?*\\s]+", "g");

function sanitizeReceiptPrefix(raw?: string | null): string {
  const cleaned = (raw ?? "")
    .trim()
    .replace(UNSAFE_FILENAME_CHAR_RE, "-")
    .replace(/\.{2,}/g, "-")
    .replace(/^[.-]+|[.-]+$/g, "");
  if (!cleaned || WINDOWS_RESERVED_STEM_RE.test(cleaned)) return "";
  return cleaned;
}

export function researchReceiptFilename(prefixRaw?: string | null, fallback = "research-receipt"): string {
  const safePrefix = sanitizeReceiptPrefix(prefixRaw) || sanitizeReceiptPrefix(fallback) || "research-receipt";
  return `${safePrefix}.career-sim-receipt.json`;
}
