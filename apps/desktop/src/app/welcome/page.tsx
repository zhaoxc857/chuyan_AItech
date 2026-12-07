"use client";

import { useState } from "react";
import { useRouter } from "next/navigation";
import { announce } from "@/lib/announcer";
import { auth } from "@/stores/auth";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { LinkButton } from "@/components/ui/LinkButton";
import { Notice } from "@/components/ui/Notice";

/**
 * 落地页：三条入口（注册 / 登录 / 访客体验），并如实说明平台边界与数据去向。
 * 移植自参考项目 WelcomeView.vue；注册入口文案改为「注册」（开放注册，无邀请码）。
 */
export default function WelcomePage(): React.JSX.Element {
  const router = useRouter();
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<unknown>(null);

  async function startGuest(): Promise<void> {
    setStarting(true);
    setError(null);
    try {
      await auth.guest();
      announce("访客会话已创建");
      router.push("/catalog");
    } catch (cause) {
      setError(cause);
      announce("访客会话创建失败", "assertive");
    } finally {
      setStarting(false);
    }
  }

  return (
    <AppShell
      header={
        <PageHeader
          title="欢迎"
          subtitle="先用一个 5–10 分钟的任务走完「练习 → 诊断 → 看懂」的完整闭环"
        />
      }
    >
      <div className="mx-auto max-w-content">
        <Card padded="roomy">
          <p className="text-display font-semibold text-ink">
            在低试错成本的情境里练习「怎么把事说清楚」
          </p>
          <p className="mt-4 text-body text-ink-soft">
            选择一个职业情境任务，用文字或语音完成对话练习。提交后系统独立评审你的作答，给出
            <strong className="font-semibold text-ink">能定位到原话的证据</strong>
            、可执行的建议与示范说法，并记录可比较的成长曲线。
          </p>
        </Card>

        <div className="mt-6 grid gap-6 md:grid-cols-3">
          <Card
            title="注册"
            subtitle="自选账号名 + 口令即可注册"
            actions={<span className="cs-numeric text-micro text-ink-faint">开放注册</span>}
          >
            <p className="text-body text-ink-soft">
              注册后练习记录保存在你的账号下，可跨会话查看历史与成长进度。不需要邮箱、真实姓名或学号。
            </p>
            <div className="mt-5">
              <LinkButton href="/register" variant="primary">
                注册
              </LinkButton>
            </div>
          </Card>

          <Card title="已有账号" subtitle="继续此前的练习">
            <p className="text-body text-ink-soft">用账号名与口令登录，继续此前的练习与报告。</p>
            <div className="mt-5">
              <LinkButton href="/login" variant="secondary">
                登录
              </LinkButton>
            </div>
          </Card>

          <Card title="访客体验" subtitle="24 小时短期化名会话">
            <p className="text-body text-ink-soft">
              不注册也能完整体验一次「练习 → 等待评分 → 查看报告」。访客不建立云端长期档案、
              无跨设备历史，报告需显式下载到本地保存。
            </p>
            <div className="mt-5">
              <Button variant="primary" loading={starting} loadingLabel="创建中…" onClick={() => void startGuest()}>
                以访客身份开始
              </Button>
            </div>
          </Card>
        </div>

        {error ? (
          <Notice variant="danger" title="访客会话创建失败" assertive className="mt-6">
            <p className="mt-1">{errorGuidance(undefined)}</p>
          </Notice>
        ) : null}

        <Card className="mt-6" title="开始前你需要知道">
          <ul className="list-disc space-y-2 pl-5 text-body text-ink-soft">
            <li>报告只描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。</li>
            <li>内置轻量本地语音识别与播报可免配置离线运行，也可在账号页按需配置自备模型 Key（BYOK）；离线演示模式仅用于流程体验，不作为正式测评或研究结论。</li>
            <li>没有得到有效证据的指标显示为「未观察到」，不会按 0 分或低分处理。</li>
            <li>随时可以在账号页撤回同意、删除单个练习或删除整个账号。</li>
            <li>建议不要在作答中输入真实的个人敏感信息。</li>
          </ul>
        </Card>
      </div>
    </AppShell>
  );
}
