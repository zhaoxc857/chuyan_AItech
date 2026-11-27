import type { Metadata } from "next";

/**
 * 路由 meta 标题「注册」（对应参考项目 router/index.ts 的 meta.title；
 * t14 起开放注册，标题从「邀请注册」改为「注册」）。
 */
export const metadata: Metadata = {
  title: "注册",
  description: "自选账号名 + 口令即可注册，不需要邮箱、真实姓名或学号。",
};

export default function RegisterLayout({
  children,
}: Readonly<{ children: React.ReactNode }>): React.JSX.Element {
  return <>{children}</>;
}
