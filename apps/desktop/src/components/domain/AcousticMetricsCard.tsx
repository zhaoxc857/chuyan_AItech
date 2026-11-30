import type { AcousticMetrics } from "@/types/models";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { Notice } from "@/components/ui/Notice";

export interface AcousticMetricsCardProps {
  acoustic: AcousticMetrics;
  className?: string;
}

/** 声学辅助指标展示卡：严格独立于六维主分与任务综合分。 */
export function AcousticMetricsCard({ acoustic, className }: AcousticMetricsCardProps): React.JSX.Element {
  return (
    <section aria-labelledby="report-acoustic" className={className}>
      <h2 id="report-acoustic" className="text-h2 font-semibold text-ink">
        表达声学参考
      </h2>
      <Card
        className="mt-4"
        title="声学辅助指标"
        subtitle="仅反映语音节奏特征，不计入六维主分与任务综合分"
        actions={<Badge variant="neutral">辅助参考 · 不计分</Badge>}
      >
        <dl className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <div className="rounded-md bg-sunken p-3">
            <dt className="text-help text-ink-soft">语速</dt>
            <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
              {acoustic.speechRateCharsPerMin.toFixed(1)} 字/分
            </dd>
          </div>
          <div className="rounded-md bg-sunken p-3">
            <dt className="text-help text-ink-soft">有效发声时长</dt>
            <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
              {acoustic.effectiveSpeechSec.toFixed(1)} 秒
            </dd>
          </div>
          <div className="rounded-md bg-sunken p-3">
            <dt className="text-help text-ink-soft">停顿次数</dt>
            <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
              {acoustic.pauseCount} 次
            </dd>
          </div>
          <div className="rounded-md bg-sunken p-3">
            <dt className="text-help text-ink-soft">累计停顿</dt>
            <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
              {acoustic.totalPauseSec.toFixed(1)} 秒
            </dd>
          </div>
          <div className="rounded-md bg-sunken p-3">
            <dt className="text-help text-ink-soft">平均停顿</dt>
            <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
              {acoustic.meanPauseSec.toFixed(2)} 秒
            </dd>
          </div>
          <div className="rounded-md bg-sunken p-3">
            <dt className="text-help text-ink-soft">填充词次数</dt>
            <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
              {acoustic.fillerWordCount} 次
            </dd>
          </div>
          <div className="rounded-md bg-sunken p-3">
            <dt className="text-help text-ink-soft">填充词占比</dt>
            <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
              {(acoustic.fillerRate * 100).toFixed(1)}%
            </dd>
          </div>
          {acoustic.sampleCount !== undefined ? (
            <div className="rounded-md bg-sunken p-3">
              <dt className="text-help text-ink-soft">统计轮次</dt>
              <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
                {acoustic.sampleCount} 轮
              </dd>
            </div>
          ) : null}
        </dl>
        <Notice variant="info" title="口径说明" className="mt-4">
          {acoustic.notice ?? "声学辅助指标基于语音转写与音频时长统计，仅用于辅助复盘，不参与能力维度打分或综合分计算。"}
        </Notice>
      </Card>
    </section>
  );
}
