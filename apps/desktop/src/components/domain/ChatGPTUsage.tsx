"use client";

import { useRef, useState } from "react";
import { api } from "@/api/client";

/** 由本机服务打开固定的用量设置页，不会随页面加载而触发。 */
export function ChatGPTUsage() {
  const opening = useRef(false);
  const [failed, setFailed] = useState(false);
  async function openUsage() {
    if (opening.current) return;
    opening.current = true;
    setFailed(false);
    try {
      await api.chatgptUsage();
    } catch {
      setFailed(true);
    } finally {
      opening.current = false;
    }
  }
  return (
    <span className="inline-flex flex-wrap items-center gap-1">
      <button type="button" className="font-medium text-primary underline" onClick={() => void openUsage()}>
        管理用量
      </button>
      {failed && <span role="alert">无法打开浏览器，请在 ChatGPT 设置中查看用量。</span>}
    </span>
  );
}
