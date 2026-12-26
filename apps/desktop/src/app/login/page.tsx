"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { announce } from "@/lib/announcer";
import { auth } from "@/stores/auth";
import { ApiError } from "@/api/client";
import { errorGuidance } from "@/utils/errors";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Field";
import { Notice } from "@/components/ui/Notice";
import { AuthFrame } from "../welcome/AuthFrame";

/** 提交时读取目标页，保证静态导出的首页也能直接显示注册入口。 */
function redirectTarget(): string {
  if (typeof window === "undefined") return "/catalog";
  const redirect = new URLSearchParams(window.location.search).get("redirect");
  return redirect && redirect.startsWith("/") ? redirect : "/catalog";
}

export default function LoginPage(): React.JSX.Element {
  const router = useRouter();
  const [handle, setHandle] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);

  async function onSubmit(): Promise<void> {
    setFormError(null);
    if (!handle.trim() || Array.from(password).length < 12) {
      const message = "请填写账号名和至少 12 位口令。";
      setFormError(message);
      announce(message, "assertive");
      return;
    }
    setSubmitting(true);
    try {
      await auth.login(handle.trim(), password);
      announce("登录成功");
      router.push(redirectTarget());
    } catch (cause) {
      const message = cause instanceof ApiError && (cause.code === "RATE_LIMITED" || cause.code === "INVALID_CREDENTIALS")
        ? errorGuidance(cause.code)
        : "暂时无法登录，请稍后再试。";
      setFormError(message);
      announce(message, "assertive");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthFrame
      title="登录"
      headline="欢迎回来"
      intro="登录后可以继续上次的练习，查看历史报告和成长记录。"
      note={
        <p>也可以用 <Link href="/guest">访客身份</Link> 先试一试。访客会话 24 小时有效，报告需手动下载。</p>
      }
    >
      <form
        className="cs-auth-form"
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
          autoCapitalize="none"
          spellCheck={false}
        />
        <Input
          id="login-password"
          label="口令"
          required
          type="password"
          value={password}
          onChange={(event) => setPassword(event.target.value)}
          autoComplete="current-password"
          help="请输入注册时设置的口令，至少 12 位。"
        />
        {formError ? <Notice variant="danger" assertive>{formError}</Notice> : null}
        <Button type="submit" variant="primary" loading={submitting} loadingLabel="登录中…">
          登录
        </Button>
        <p className="cs-auth-links">还没有账号？<Link href="/register">注册</Link></p>
      </form>
    </AuthFrame>
  );
}
