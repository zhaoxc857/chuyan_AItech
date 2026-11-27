"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { announce } from "@/lib/announcer";
import { auth } from "@/stores/auth";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Input } from "@/components/ui/Field";
import { LinkButton } from "@/components/ui/LinkButton";
import { Notice } from "@/components/ui/Notice";

const MIN_PASSWORD = 12;

/**
 * 从当前 URL 读取 redirect 查询参数。
 *
 * 刻意不用 `useSearchParams()`：那会迫使整页包进 Suspense，静态 HTML 里只剩
 * fallback，qa 断言不到「注册」链接。redirect 只在提交时用到，因此提交时读一次即可。
 */
function redirectTarget(): string {
  if (typeof window === "undefined") return "/catalog";
  const redirect = new URLSearchParams(window.location.search).get("redirect");
  return redirect && redirect.startsWith("/") ? redirect : "/catalog";
}

/**
 * 登录：失败统一提示「账号名或口令不正确」，不泄露账号是否存在。
 * 移植自参考项目 LoginView.vue；注册链接文案改为「注册」（t14 开放注册）。
 */
export default function LoginPage(): React.JSX.Element {
  const router = useRouter();
  const [handle, setHandle] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  async function onSubmit(): Promise<void> {
    setFormError(null);
    if (!handle.trim() || password.length < MIN_PASSWORD) {
      const message = `请输入账号名与至少 ${MIN_PASSWORD} 位口令。`;
      setFormError(message);
      announce(message, "assertive");
      return;
    }
    setSubmitting(true);
    try {
      await auth.login(handle.trim(), password);
      announce("登录成功");
      router.push(redirectTarget());
    } catch {
      const message = "账号名或口令不正确。";
      setFormError(message);
      announce(message, "assertive");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AppShell
      header={
        <PageHeader
          title="登录"
          subtitle="继续此前的练习与报告"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "登录" }]}
        />
      }
    >
      <div className="mx-auto max-w-content-narrow">
        <Card padded="roomy">
          <form
            className="space-y-5"
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              void onSubmit();
            }}
          >
            <Input
              id="login-handle"
              label="账号名"
              required
              value={handle}
              onChange={(event) => setHandle(event.target.value)}
              autoComplete="username"
            />
            <Input
              id="login-password"
              label="口令"
              required
              type="password"
              value={password}
              onChange={(event) => setPassword(event.target.value)}
              autoComplete="current-password"
              help={`至少 ${MIN_PASSWORD} 位。`}
            />

            {formError ? (
              <Notice variant="danger" assertive>
                {formError}
              </Notice>
            ) : null}

            <div className="flex flex-wrap items-center gap-3">
              <Button type="submit" variant="primary" loading={submitting} loadingLabel="登录中…">
                登录
              </Button>
              <LinkButton href="/register" variant="ghost">
                注册
              </LinkButton>
            </div>
          </form>
        </Card>

        <Notice variant="info" title="不想登录？" className="mt-6">
          可以用
          <Link href="/guest" className="font-semibold text-primary">
            {" "}
            访客身份{" "}
          </Link>
          完整体验一次「练习 → 等待评分 → 查看报告」，24 小时内有效，不建立长期档案。
        </Notice>
      </div>
    </AppShell>
  );
}
