"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { announce } from "@/lib/announcer";
import { auth } from "@/stores/auth";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Input } from "@/components/ui/Field";
import { Notice } from "@/components/ui/Notice";
import { ConsentGate } from "@/components/domain/ConsentGate";

/**
 * 访客入口：创建 24 小时短期会话；说明边界（无云端长期档案、无跨设备历史、报告需显式下载）。
 * 移植自参考项目 GuestView.vue，并在创建后展示 ConsentGate（参考项目中同意门在练习前出现）。
 */
export default function GuestPage(): React.JSX.Element {
  const router = useRouter();
  const [alias, setAlias] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [created, setCreated] = useState(false);

  async function start(): Promise<void> {
    setSubmitting(true);
    setError(null);
    try {
      await auth.guest(alias.trim() || undefined);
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
    <AppShell
      header={
        <PageHeader
          title="访客体验"
          subtitle="不注册也能完整体验一次「练习 → 等待评分 → 查看报告」的流程"
          breadcrumb={[{ label: "欢迎", href: "/welcome" }, { label: "访客" }]}
        />
      }
    >
      <div className="mx-auto max-w-content-narrow space-y-6">
        <Card padded="roomy">
          <form
            className="space-y-5"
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
              onChange={(event) => setAlias(event.target.value)}
              maxLength={32}
              autoComplete="off"
              help="不填则随机生成；化名不是身份验证，请勿使用真实姓名。"
            />
            <Notice variant="info">
              <p>
                访客会话 24 小时内有效：不建立云端长期档案、不默认纳入研究、无跨设备历史。
                报告不会自动保存在浏览器，需要你在报告页显式下载。
              </p>
            </Notice>
            <Button type="submit" variant="primary" loading={submitting} loadingLabel="创建中…">
              创建访客会话并开始
            </Button>
          </form>
        </Card>

        {error ? (
          <Notice variant="danger" title="访客会话创建失败" assertive>
            <p className="mt-1">{errorGuidance(undefined)}</p>
          </Notice>
        ) : null}

        {created ? (
          <>
            <ConsentGate
              purposes={["training_notice", "text_egress"]}
              onGranted={() => router.push("/catalog")}
            />
            <Card>
              <p className="text-body text-ink-soft">
                同意上述两项后即可开始评分练习；只想先看看界面，也可以
                <Link href="/catalog" className="font-semibold text-primary"> 直接进入任务库 </Link>
                （正式评分练习需要同意，服务端会返回 403 CONSENT_REQUIRED）。
              </p>
            </Card>
          </>
        ) : null}
      </div>
    </AppShell>
  );
}
