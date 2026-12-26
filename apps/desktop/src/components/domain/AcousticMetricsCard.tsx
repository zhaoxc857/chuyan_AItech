import type { AcousticMetrics } from "@/types/models";
import { includesSimulatedAsr } from "@/lib/acoustic";
import { Badge } from "@/components/ui/Badge";
import { Card } from "@/components/ui/Card";
import { Notice } from "@/components/ui/Notice";

export interface AcousticMetricsCardProps {
  acoustic: AcousticMetrics;
  className?: string;
}

function isFiniteNonNeg(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0;
}

function isFinitePos(value: unknown): value is number {
  return typeof value === "number" && Number.isFinite(value) && value > 0;
}

function isCount(value: unknown): value is number {
  return isFiniteNonNeg(value) && Number.isSafeInteger(value);
}

function hasValidAcousticSample(acoustic: AcousticMetrics | null | undefined): boolean {
  if (!acoustic) return false;
  if (
    acoustic.sampleCount !== undefined &&
    (!isCount(acoustic.sampleCount) || acoustic.sampleCount < 1)
  ) {
    return false;
  }
  return isFinitePos(acoustic.effectiveSpeechSec) && isFinitePos(acoustic.speechRateCharsPerMin);
}

function isPauseDetectionUnavailable(notice: string | undefined): boolean {
  return typeof notice === "string" && /未执行本地\s*PCM\s*停顿检测|停顿.*不可用/.test(notice);
}

/** 仅依据有效声学节奏特征生成 1 条可执行练习动作，不做心理或胜任力推断。 */
function selectAcousticPracticeAction(acoustic: AcousticMetrics): string | null {
  if (!hasValidAcousticSample(acoustic)) return null;

  const pauseUnavailable = isPauseDetectionUnavailable(acoustic.notice);
  const rate = acoustic.speechRateCharsPerMin;
  const effectiveSec = acoustic.effectiveSpeechSec;
  const fillerRate =
    isFiniteNonNeg(acoustic.fillerRate) && acoustic.fillerRate <= 1 ? acoustic.fillerRate : null;
  const fillerCount = isCount(acoustic.fillerWordCount) ? acoustic.fillerWordCount : null;
  const pauseCount = isCount(acoustic.pauseCount) ? acoustic.pauseCount : null;
  const meanPause = isFiniteNonNeg(acoustic.meanPauseSec) ? acoustic.meanPauseSec : null;

  if (rate >= 260) {
    return "先说结论，在两条理由之间停半秒再继续，给听者留出消化关键信息的空档。";
  }
  if (
    (fillerRate !== null && fillerRate >= 0.08) ||
    (fillerCount !== null && fillerCount >= 4 && fillerRate !== null && fillerRate >= 0.05)
  ) {
    return "想到下一句前先停顿半秒，用短句直接接出下一个要点，替代“嗯、就是、然后”等口头衔接词。";
  }
  if (!pauseUnavailable && pauseCount !== null && pauseCount > 0 && meanPause !== null && meanPause >= 1.5) {
    return "开口前先在心里定好结论和两个要点，说完一点后用“第二点是……”自然衔接，减少句中长停顿。";
  }
  if (!pauseUnavailable && effectiveSec >= 15 && pauseCount === 0) {
    return "先说结论，在两条理由之间停一下再继续，把长句拆成两到三句短表达。";
  }
  if (rate < 140) {
    return "先用一句话直接说出结论，再把支撑理由压缩成两句短句连贯说完，减少每句之间的拖长。";
  }
  return "保持当前节奏，下次试着先说结论，在两条理由之间停一下再继续，让听者更容易抓住重点。";
}

function buildAcousticNotice(rawNotice: string | undefined): string {
  const trimmed = typeof rawNotice === "string" ? rawNotice.trim() : "";
  const nonScoringTail =
    "仅用于表达节奏辅助复盘，不参与能力维度打分或综合分计算，也不作为心理状态或胜任力的判断依据。";
  if (!trimmed) {
    return `声学辅助指标基于语音转写与音频时长统计，${nonScoringTail}`;
  }
  if (/不参与.*打分|不计入/.test(trimmed)) {
    return trimmed;
  }
  return `${trimmed} ${nonScoringTail}`;
}

/** 声学辅助指标展示卡：严格独立于六维主分与任务综合分。 */
export function AcousticMetricsCard({ acoustic, className }: AcousticMetricsCardProps): React.JSX.Element {
  if (includesSimulatedAsr(acoustic?.notice)) {
    return (
      <section aria-labelledby="report-acoustic" className={className}>
        <h2 id="report-acoustic" className="text-h2 font-semibold text-ink">表达声学参考</h2>
        <Notice variant="info" title="本次含模拟转写" className="mt-4">
          示例文字可能与录音不同，无法据此判断你的语速和停顿。声学数据不计入六维主分与任务综合分。
        </Notice>
      </section>
    );
  }
  const validSample = hasValidAcousticSample(acoustic);
  const practiceAction = validSample ? selectAcousticPracticeAction(acoustic) : null;
  const noticeText = buildAcousticNotice(acoustic?.notice);
  // 压缩音频未做停顿检测时服务端以零占位。混合来源汇总中的实测次数仍要保留。
  const showPauses = !isPauseDetectionUnavailable(acoustic?.notice) ||
    (isCount(acoustic?.pauseCount) && acoustic.pauseCount > 0);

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
        {validSample ? (
          <>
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
                  {showPauses && isCount(acoustic.pauseCount) ? `${acoustic.pauseCount} 次` : "—"}
                </dd>
              </div>
              <div className="rounded-md bg-sunken p-3">
                <dt className="text-help text-ink-soft">累计停顿</dt>
                <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
                  {showPauses && isFiniteNonNeg(acoustic.totalPauseSec) ? `${acoustic.totalPauseSec.toFixed(1)} 秒` : "—"}
                </dd>
              </div>
              <div className="rounded-md bg-sunken p-3">
                <dt className="text-help text-ink-soft">平均停顿</dt>
                <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
                  {showPauses && isFiniteNonNeg(acoustic.meanPauseSec) ? `${acoustic.meanPauseSec.toFixed(2)} 秒` : "—"}
                </dd>
              </div>
              <div className="rounded-md bg-sunken p-3">
                <dt className="text-help text-ink-soft">填充词次数</dt>
                <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
                  {isCount(acoustic.fillerWordCount) ? `${acoustic.fillerWordCount} 次` : "—"}
                </dd>
              </div>
              <div className="rounded-md bg-sunken p-3">
                <dt className="text-help text-ink-soft">填充词占比</dt>
                <dd className="cs-numeric mt-1 m-0 text-h3 font-semibold text-ink">
                  {isFiniteNonNeg(acoustic.fillerRate) && acoustic.fillerRate <= 1
                    ? `${(acoustic.fillerRate * 100).toFixed(1)}%`
                    : "—"}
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
            {practiceAction ? (
              <div className="mt-4 rounded-md bg-primary-tint px-3.5 py-3 text-primary-on-tint [overflow-wrap:anywhere]">
                <p className="text-help font-semibold">下次练习动作</p>
                <p data-acoustic-action="true" className="mt-1 text-body">
                  {practiceAction}
                </p>
              </div>
            ) : null}
          </>
        ) : (
          <p className="rounded-md bg-sunken p-3 text-body text-ink-soft">
            本次未采集到足够的有效语音样本，暂不展示语速、停顿等声学指标，也不生成练习动作。
          </p>
        )}
        <Notice variant="info" title="口径说明" className="mt-4 [overflow-wrap:anywhere]">
          {noticeText}
        </Notice>
      </Card>
    </section>
  );
}
