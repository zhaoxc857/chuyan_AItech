"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { announce } from "@/lib/announcer";
import { auth } from "@/stores/auth";
import { ApiError } from "@/api/client";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Input } from "@/components/ui/Field";
import { LinkButton } from "@/components/ui/LinkButton";
import { Notice } from "@/components/ui/Notice";

const HANDLE_PATTERN = /^[a-z][a-z0-9_-]{2,31}$/;
const MIN_PASSWORD = 12;

/**
 * 注册（开放注册，t14 起无邀请码）：自选账号名 + 口令。
 * 字段级错误通过 aria-describedby + aria-invalid 关联；错误不泄露账号是否已注册。
 * 移植自参考项目 RegisterView.vue：邀请码字段与「填入演示邀请码」按钮已移除。
 */
export default function RegisterPage(): React.JSX.Element {
  const router = useRouter();
  const [handle, setHandle] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [handleError, setHandleError] = useState<string | undefined>(undefined);
  const [passwordError, setPasswordError] = useState<string | undefined>(undefined);

  const passwordHint = !password
    ? `至少 ${MIN_PASSWORD} 位；建议使用口令管理器生成的随机串。`
    : password.length < MIN_PASSWORD
      ? `还差 ${MIN_PASSWORD - password.length} 位（至少 ${MIN_PASSWORD} 位）。`
      : "长度符合要求。";

  async function onSubmit(): Promise<void> {
    setHandleError(undefined);
    setPasswordError(undefined);
    setFormError(null);

    const handleInvalid = !HANDLE_PATTERN.test(handle);
    const passwordInvalid = password.length < MIN_PASSWORD;
    if (handleInvalid) {
      setHandleError("4–32 位小写字母、数字、下划线或连字符，以小写字母开头；不要使用真实姓名或学号。");
    }
    if (passwordInvalid) {
      setPasswordError(`口令至少 ${MIN_PASSWORD} 位。`);
    }
    if (handleInvalid || passwordInvalid) {
      announce("请先修正表单中的错误", "assertive");
      return;
    }

    setSubmitting(true);
    try {
      await auth.register(handle, password);
      announce("注册成功，已进入任务目录");
      router.push("/catalog");
    } catch (cause) {
      if (cause instanceof ApiError) {
        if (cause.code === "HANDLE_TAKEN") setHandleError(cause.message);
        else if (cause.code === "VALIDATION_FAILED") {
          const field = cause.details?.[0]?.field;
          if (field === "handle") setHandleError(cause.message);
          else if (field === "password") setPasswordError(cause.message);
          else setFormError(cause.message);
        } else setFormError(cause.message);
        announce(cause.message, "assertive");
      } else {
        setFormError("网络异常，请稍后重试。");
        announce("网络异常，请稍后重试", "assertive");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AppShell
      header={
        <PageHeader
          title="注册"
          subtitle="自选账号名 + 口令即可注册；不需要邮箱、真实姓名或学号"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "注册" }]}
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
              id="handle"
              label="账号名"
              required
              value={handle}
              onChange={(event) => {
                setHandle(event.target.value);
                if (handleError) setHandleError(undefined);
              }}
              autoComplete="username"
              placeholder="例如 intern-lin"
              error={handleError}
              help="4–32 位小写字母、数字、下划线或连字符，以小写字母开头；不含真实姓名、学号、邮箱等个人信息。"
            />

            <Input
              id="password"
              label="口令"
              required
              type="password"
              value={password}
              onChange={(event) => {
                setPassword(event.target.value);
                if (passwordError) setPasswordError(undefined);
              }}
              autoComplete="new-password"
              error={passwordError}
              help={passwordHint}
            />

            {formError ? (
              <Notice variant="danger" assertive>
                {formError}
              </Notice>
            ) : null}

            <div className="flex flex-wrap items-center gap-3">
              <Button type="submit" variant="primary" loading={submitting} loadingLabel="注册中…">
                注册并进入目录
              </Button>
              <LinkButton href="/login" variant="ghost">
                已有账号，去登录
              </LinkButton>
            </div>
          </form>
        </Card>

        <Notice variant="info" title="注册即表示你已阅读平台边界" className="mt-6">
          <p className="mt-1">
            报告只描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率；
            内置轻量本地语音识别与播报可免配置离线运行，也可在账号页按需配置自备模型 Key（BYOK）。
            开始练习前仍需按提示单独授予「训练告知」与「文本外发同意」（使用外部语音识别时另需「语音识别外发」）。
          </p>
        </Notice>
      </div>
    </AppShell>
  );
}
