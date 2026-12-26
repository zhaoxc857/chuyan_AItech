"use client";

/**
 * 同意门：开始评分练习前逐项展示同意事项与告知版本（PUT /me/consents/{purpose}）。
 * 拒绝研究不阻碍练习；拒绝文本外发则不能开始正式评分练习（服务端 403 CONSENT_REQUIRED）。
 *
 * 移植自参考项目（Vue 版学生端，已下线）的 ConsentGate.vue。按钮文案以
 * 「同意「…」」开头（qa 依赖的流程顺序），与本项目的 Badge / Notice 组件复用。
 */
import { useRef, useState } from "react";
import { announce } from "@/lib/announcer";
import { auth, useAuth } from "@/stores/auth";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { Notice } from "@/components/ui/Notice";
import type { ConsentPurpose } from "@/types/models";

export interface ConsentGateProps {
  /** 需要授权的同意事项（来自 ScenarioDetail.consentRequirements） */
  purposes: ConsentPurpose[];
  /** 全部授权后触发 */
  onGranted?: () => void;
  /** 研究导出被拒绝时，允许重新确认，避免旧的已同意缓存阻塞操作。 */
  reconfirmResearch?: boolean;
  className?: string;
}

const PURPOSE_TEXT: Record<ConsentPurpose, { title: string; detail: string }> = {
  training_notice: {
    title: "训练告知",
    detail:
      "我已了解：本平台仅描述特定任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率；练习记录按保留策略保存，可随时删除。",
  },
  text_egress: {
    title: "文本外发同意",
    detail:
      "我同意在配置外部模型时，将作答及相关对话发送给选定的扮演或评审服务。系统会遮盖常见电话和邮箱，但无法识别全部个人信息，请勿填写真实姓名、联系方式或机密内容。本机会保留原文和结构化评审记录以便复核。未配置外部评审时只进行本机模拟评分。",
  },
  voice_asr_egress: {
    title: "录音与语音识别外发同意",
    detail:
      "我同意：录音会发送到已配置的外部语音识别服务转写；原音在转写完成后按策略清除。仅在使用外部语音识别时需要授权；本机离线识别及文字通道不受此限制。",
  },
  research_participation: {
    title: "研究采集同意（可选）",
    detail: "我同意：我的去标识作答与报告可用于课题研究统计。拒绝不影响练习与报告功能。",
  },
};

export function ConsentGate({ purposes, onGranted, className, reconfirmResearch }: ConsentGateProps): React.JSX.Element {
  const { principal } = useAuth();
  const [pending, setPending] = useState<ConsentPurpose | null>(null);
  const [failed, setFailed] = useState<ConsentPurpose | null>(null);
  const registering = useRef(false);

  const noticeVersion = principal?.retention.noticeVersion ?? "1.0.0";
  const isGranted = (purpose: ConsentPurpose): boolean =>
    !(reconfirmResearch && purpose === "research_participation") &&
    Boolean(principal?.consents.find((c) => c.purpose === purpose)?.granted);

  async function grant(purpose: ConsentPurpose): Promise<void> {
    // 每次登记都会重新读取全部同意项。并发回读会让两个回调同时触发开练。
    if (registering.current) return;
    registering.current = true;
    setFailed(null);
    setPending(purpose);
    try {
      await auth.setConsent(purpose, true);
      announce(`已登记${PURPOSE_TEXT[purpose].title}同意`);
      if (purposes.every((p) => auth.getPrincipal()?.consents.find((c) => c.purpose === p)?.granted)) {
        onGranted?.();
      }
    } catch (error) {
      setFailed(purpose);
      announce(error instanceof Error ? error.message : "同意登记失败", "assertive");
    } finally {
      registering.current = false;
      setPending(null);
    }
  }

  if (purposes.length === 0) return <></>;

  return (
    <section aria-labelledby="consent-title" className={className}>
      <h2 id="consent-title" className="text-h2 font-semibold text-ink">
        开始前需要你的同意
      </h2>
      <p className="mt-2 text-help text-ink-soft">
        告知版本 <span className="cs-numeric">{noticeVersion}</span>。每一项都可以单独授予或撤回；
        拒绝研究不影响练习。
      </p>
      <ul className="mt-4 list-none space-y-3 p-0">
        {purposes.map((purpose) => (
          <li key={purpose}>
            <Notice variant="info" title={PURPOSE_TEXT[purpose].title}>
              <p className="mt-1">{PURPOSE_TEXT[purpose].detail}</p>
              <div className="mt-3">
                {isGranted(purpose) ? (
                  <Badge variant="success">已同意</Badge>
                ) : (
                  <Button
                    variant="primary"
                    size="sm"
                    disabled={pending !== null}
                    loading={pending === purpose}
                    loadingLabel="登记中…"
                    onClick={() => void grant(purpose)}
                  >
                    {`同意「${PURPOSE_TEXT[purpose].title}」`}
                  </Button>
                )}
                {failed === purpose && !isGranted(purpose) && (
                  <p className="mt-2" role="alert">未能确认登记结果，请重试。</p>
                )}
              </div>
            </Notice>
          </li>
        ))}
      </ul>
    </section>
  );
}
