"use client";

import { useRouter } from "next/navigation";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { LinkButton } from "@/components/ui/LinkButton";

/**
 * 404：移植自参考项目 NotFoundView.vue（卡片居中 + 两个出口）。
 */
export default function NotFoundPage(): React.JSX.Element {
  const router = useRouter();
  return (
    <AppShell header={<PageHeader title="页面不存在" subtitle="404" />}>
      <div className="mx-auto max-w-content-narrow">
        <EmptyState
          title="页面不存在"
          description="你访问的地址可能已失效，或资源已被删除。"
          action={
            <div className="flex flex-wrap items-center justify-center gap-3">
              <LinkButton href="/catalog" variant="primary">
                回到任务目录
              </LinkButton>
              <Button variant="ghost" onClick={() => router.back()}>
                返回上一页
              </Button>
            </div>
          }
        />
      </div>
    </AppShell>
  );
}
