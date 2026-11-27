import type { Metadata, Viewport } from "next";
import { AuthGuard } from "@/components/shell/AuthGuard";
import "@/styles/globals.css";

export const metadata: Metadata = {
  title: {
    default: "雏雁计划 · AI 职业情境模拟与能力诊断平台",
    template: "%s · 雏雁计划",
  },
  description:
    "在低试错成本的情境中完成一项任务、看懂哪里可以改、复练后看出可比较的变化。报告仅用于学生自我诊断。",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
};

/**
 * 主题引导脚本：在首次绘制前把持久化的主题偏好写到 <html data-theme>，
 * 避免深色用户看到闪白（design.md §1.10：切换不做整页过渡）。
 * 未显式选择时不写属性，由 CSS 的 prefers-color-scheme 决定。
 */
const THEME_BOOTSTRAP = `(function(){try{var raw=window.localStorage.getItem("career-sim.desktop.settings");if(!raw)return;var s=JSON.parse(raw);var t=s&&s.theme;if(t==="light"||t==="dark"){document.documentElement.setAttribute("data-theme",t)}}catch(e){}})();`;

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>): React.JSX.Element {
  return (
    <html lang="zh-CN">
      <head>
        <script dangerouslySetInnerHTML={{ __html: THEME_BOOTSTRAP }} />
      </head>
      <body>
        <AuthGuard>{children}</AuthGuard>
      </body>
    </html>
  );
}
