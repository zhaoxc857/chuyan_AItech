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
import { ConsentGate } from "@/components/domain/ConsentGate";
import { AuthFrame } from "../welcome/AuthFrame";

export default function GuestPage(): React.JSX.Element {
  const router = useRouter();
  const [alias, setAlias] = useState("");
  const [aliasError, setAliasError] = useState<string>();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [created, setCreated] = useState(false);

  async function start(): Promise<void> {
    setError(null);
    const name = alias.trim();
    if (name && Array.from(name).length < 2) {
      const message = "化名至少需要 2 个字，也可以留空。";
      setAliasError(message);
      announce(message, "assertive");
      return;
    }
    setSubmitting(true);
    try {
      await auth.guest(name || undefined);
      announce("访客会话已创建");
      setCreated(true);
    } catch (cause) {
      setError(cause);
      announce("访客会话创建失败", "assertive");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <AuthFrame
      title="访客体验"
      headline={created ? "访客会话已创建" : "先试一次练习"}
      intro="访客会话 24 小时有效。你可以练习对话、查看报告。想留一份报告，请在离开前手动下载。"
      note={
        <p>访客记录不跨设备同步，不建立长期档案，也不会默认用于研究。请勿在作答中透露个人信息或工作机密。</p>
      }
    >
      {created ? (
        <>
          <ConsentGate purposes={["training_notice", "text_egress"]} onGranted={() => router.push("/catalog")} />
          <p className="cs-auth-note">
            同意以上两项后就能开始练习。只想看看有哪些任务，可以先
            <Link href="/catalog">直接进入任务库</Link>。
          </p>
        </>
      ) : (
        <form
          className="cs-auth-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void start();
          }}
        >
          <Input
            id="guest-alias"
            label="化名（可选）"
            value={alias}
            onChange={(event) => {
              setAlias(event.target.value);
              if (aliasError) setAliasError(undefined);
            }}
            maxLength={32}
            autoComplete="off"
            error={aliasError}
            help="可填 2–32 个字，留空会随机生成。请勿使用真实姓名。"
          />
          {error ? (
            <Notice variant="danger" title="访客会话创建失败" assertive>
              {errorGuidance(error instanceof ApiError ? error.code : undefined)}
            </Notice>
          ) : null}
          <Button type="submit" variant="primary" loading={submitting} loadingLabel="正在创建…">
            创建访客会话并开始
          </Button>
          <p className="cs-auth-links">想保存练习记录？<Link href="/register">注册</Link></p>
        </form>
      )}
    </AuthFrame>
  );
}
