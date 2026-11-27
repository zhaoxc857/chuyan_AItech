import type { Metadata } from "next";

/** 路由 meta 标题（对应参考项目 router/index.ts 的 meta.title）。 */
export const metadata: Metadata = { title: "访客体验" };

export default function GuestLayout({
  children,
}: Readonly<{ children: React.ReactNode }>): React.JSX.Element {
  return <>{children}</>;
}
