"use client";

import { useState } from "react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { announce } from "@/lib/announcer";
import { auth } from "@/stores/auth";
import { ApiError } from "@/api/client";
import { errorGuidance } from "@/utils/errors";
import { AppShell } from "@/components/shell/AppShell";
import { PageHeader } from "@/components/shell/PageHeader";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Notice } from "@/components/ui/Notice";
import { IconAccount, IconCheck, IconReport } from "@/components/ui/icons";
import { WaterLight } from "./AuthFrame";

function ConversationExample(): React.JSX.Element {
  return (
    <figure className="cs-auth-preview">
      <figcaption>
        <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
          strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          <path d="M6 17H4a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-8l-6 4Z" />
          <path d="M7 9h10M7 12.5h6" />
        </svg>
        对话示例
        <span>汇报项目进度</span>
      </figcaption>
      <div className="cs-auth-message">
        <div>主管</div>
        <p>客户周五要验收，现在进度怎么样？</p>
      </div>
      <div className="cs-auth-message cs-auth-reply">
        <div>你</div>
        <p>主要功能已经通过测试，还差报表导出这一项。我会在<mark>今天下午五点前</mark>把测试结果发给你。</p>
      </div>
      <div className="cs-auth-feedback">
        <IconCheck size={18} />
        <p>你给出了明确的时间，对方知道什么时候能收到回复。</p>
      </div>
    </figure>
  );
}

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
    <AppShell header={<PageHeader title="欢迎" />}>
      <div className="cs-auth cs-auth-welcome">
        <Card className="cs-auth-panel cs-auth-hero">
          <WaterLight />
          <div className="cs-auth-lead">
            <div className="cs-auth-kicker">
              <span className="cs-auth-mark" aria-hidden="true" />
              职业情境练习
              <span>约 5–10 分钟</span>
            </div>
            <h2>重要的对话，<br /><span>先在这里练一遍</span></h2>
            <p className="cs-auth-description">
              选一个职场情境，用文字或语音回应。练完后，结合自己的原话，看看哪句说得清楚、哪句还可以改。
            </p>
            <Button variant="primary" className="cs-auth-start" loading={starting} loadingLabel="正在进入…"
              onClick={() => void startGuest()}>
              以访客身份开始
              <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                <path d="M4 12h16m-6-6 6 6-6 6" />
              </svg>
            </Button>
            <p className="cs-auth-hint">访客会话 24 小时有效。要保留报告，请手动下载。</p>
            <div className="cs-auth-links">
              <span>想保存练习记录？</span>
              <Link href="/register">注册</Link>
              <span className="cs-auth-divider" aria-hidden="true" />
              <Link href="/login">登录</Link>
            </div>
            {error ? (
              <Notice variant="danger" title="访客会话创建失败" assertive className="mt-3">
                {errorGuidance(error instanceof ApiError ? error.code : undefined)}
              </Notice>
            ) : null}
          </div>
          <ConversationExample />
        </Card>

        <section aria-label="开始前你需要知道" className="cs-auth-guide">
          <div>
            <h3><IconReport size={19} />怎样看报告</h3>
            <p>只分析这次作答，不判断人格、潜力、健康或录用机会。证据不足的指标会标为“未观察到”，不计零分。</p>
          </div>
          <div>
            <h3>
              <svg aria-hidden="true" width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor"
                strokeWidth="1.6" strokeLinecap="round">
                <rect x="9" y="2" width="6" height="13" rx="3" />
                <path d="M5 11a7 7 0 0 0 14 0M12 18v4M9 22h6" />
              </svg>
              语音与模型
            </h3>
            <p>首次使用本机转写可能需要联网下载模型。未配置外部评审时，模拟评分仅供体验，不能用于正式测评或研究。</p>
          </div>
          <div>
            <h3><IconAccount size={19} />授权与隐私</h3>
            <p>开始前会分别征求授权。请勿填写真实姓名、联系方式或机密信息。你可以撤回授权、删除练习或注销账号。</p>
          </div>
        </section>
      </div>
    </AppShell>
  );
}
