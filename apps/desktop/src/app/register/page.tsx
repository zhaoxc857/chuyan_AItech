"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { announce } from "@/lib/announcer";
import { auth } from "@/stores/auth";
import { ApiError } from "@/api/client";
import { Button } from "@/components/ui/Button";
import { Input } from "@/components/ui/Field";
import { Notice } from "@/components/ui/Notice";
import { AuthFrame } from "../welcome/AuthFrame";

const HANDLE_PATTERN = /^[a-z][a-z0-9_-]{2,31}$/;
const HANDLE_HINT = "3–32 位，以小写字母开头，可用小写字母、数字、下划线和连字符。";
const MIN_PASSWORD = 12;
const MAX_PASSWORD = 128;

export default function RegisterPage(): React.JSX.Element {
  const router = useRouter();
  const [handle, setHandle] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [handleError, setHandleError] = useState<string>();
  const [passwordError, setPasswordError] = useState<string>();

  const length = Array.from(password).length;
  const passwordHint = !password
    ? `请设置 ${MIN_PASSWORD}–${MAX_PASSWORD} 位口令，建议用密码管理器保存。`
    : length < MIN_PASSWORD
      ? `还差 ${MIN_PASSWORD - length} 位，至少需要 ${MIN_PASSWORD} 位。`
      : length > MAX_PASSWORD
        ? `口令最多 ${MAX_PASSWORD} 位。`
        : "长度符合要求。";

  async function onSubmit(): Promise<void> {
    setHandleError(undefined);
    setPasswordError(undefined);
    setFormError(null);

    const handleInvalid = !HANDLE_PATTERN.test(handle);
    const passwordInvalid = length < MIN_PASSWORD || length > MAX_PASSWORD;
    if (handleInvalid) setHandleError(`账号名应为 ${HANDLE_HINT}`);
    if (passwordInvalid) setPasswordError(`口令应为 ${MIN_PASSWORD}–${MAX_PASSWORD} 位。`);
    if (handleInvalid || passwordInvalid) {
      announce("请按提示修改后再注册。", "assertive");
      return;
    }

    setSubmitting(true);
    try {
      await auth.register(handle, password);
      announce("注册成功，已进入任务库");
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
        const message = "暂时无法连接服务，请稍后再试。";
        setFormError(message);
        announce(message, "assertive");
      }
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthFrame
      title="注册"
      headline="创建练习账号"
      intro="用自选的账号名保存练习记录和报告。无需邮箱，请避免使用真实姓名或学号。"
      note={
        <>
          <p>注册即表示你已了解，报告只分析本次作答，不评判人格、潜力、健康或录用机会。</p>
          <p>开始练习前需另行确认“训练告知”和“文本外发同意”。选择外部语音识别服务时，还需要同意发送录音。</p>
        </>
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
          id="handle"
          label="账号名"
          required
          value={handle}
          onChange={(event) => {
            setHandle(event.target.value);
            if (handleError) setHandleError(undefined);
          }}
          autoComplete="username"
          autoCapitalize="none"
          spellCheck={false}
          placeholder="例如 intern-07"
          error={handleError}
          help={HANDLE_HINT}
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
        {formError ? <Notice variant="danger" assertive>{formError}</Notice> : null}
        <Button type="submit" variant="primary" loading={submitting} loadingLabel="注册中…">
          注册并进入目录
        </Button>
        <p className="cs-auth-links"><Link href="/login">已有账号，去登录</Link></p>
      </form>
    </AuthFrame>
  );
}
