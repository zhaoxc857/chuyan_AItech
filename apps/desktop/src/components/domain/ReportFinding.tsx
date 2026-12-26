import type { TurnSummary } from "@/types/models";

interface ReportFindingProps {
  finding: string;
  evidence?: ReadonlyArray<{ quote: string }>;
  action?: string;
  label?: string;
  turns?: readonly TurnSummary[];
  showOriginal?: boolean;
}

/** 模型输出始终按纯文本展示。只移除配对的加粗标记，不改作答、引文或码点。 */
export function plainFeedback(text: string): string {
  return text.replace(/\*\*([^*\r\n]+)\*\*/gu, "$1");
}

// 新服务会标识纯复述。旧报告只比对当前指标所引的文字，不拿其他回答推断评语。
const COPIED = "模型只复述了原话，未解释该项判断。";
const OMITTED = "这条点评中的引文与作答不符，已省略。请以原话为准。";
const ATTRIBUTION = /^(?:你|您|学生|作答)(?:曾|明确)?(?:说|写道|提到|表示|承诺|声称|说过)[：:， ]*[“「"]([^”」"\n]+)[”」"][。.!！]*$/u;

function compact(text: string): string {
  // 数字之间的小数点和时间分隔符有含义，不能将 10.5 元和 105 元视为同一句话。
  return text.replace(/[\s。!！?？；;、“”「」"‘’…]+|(?<!\d)[.,，:：]|[.,，:：](?!\d)/gu, "");
}

function repeatsQuote(finding: string, evidence: ReportFindingProps["evidence"]): boolean {
  const text = finding.trim();
  if (text === COPIED) return true;
  const words = compact(ATTRIBUTION.exec(text)?.[1] ?? text);
  if (!words) return false;
  const longEnough = Array.from(words).length >= 6;
  return (evidence ?? []).some(ref => {
    if (typeof ref?.quote !== "string") return false;
    const source = compact(ref.quote);
    return words === source || (longEnough && source.includes(words));
  });
}

// 只检查显式引号内的连续文字。匹配不代表观点成立，不拼接句段或从角色话术补证。
function unmatchedQuote(text: string, evidence: ReportFindingProps["evidence"]): string | undefined {
  if (!evidence?.length) return;
  const quoted = /“([^”\n]+)”|‘([^’\n]+)’|「([^」\n]+)」|『([^』\n]+)』|"([^"\n]+)"|(?<![a-zA-Z])'([^'\n]+)'(?![a-zA-Z])/gu;
  for (const match of text.matchAll(quoted)) {
    const fragment = match[0].slice(1, -1).trim();
    if (fragment && !evidence.some(ref => ref?.quote?.includes(fragment))) return fragment;
  }
}

/** 仅调整显示。原报告、引文码点、评级和后续改写目标不变。 */
export function ReportFinding({ finding, evidence, action, label, turns, showOriginal }: ReportFindingProps): React.JSX.Element {
  const text = plainFeedback(finding);
  if (repeatsQuote(text, evidence)) {
    return (
      <span className="text-help text-ink-soft">
        <strong className="mr-2 font-semibold text-ink">本地提示</strong>
        {action?.trim()
          ? "评语只重复了原话。请对照这项建议，看看还可以补充什么。"
          : "评语只重复了原话。可以补充一个具体做法，并说明理由。"}
      </span>
    );
  }
  if (text === OMITTED) return <span className="text-help text-ink-soft"><strong>评语待核对</strong> {text}</span>;
  const fragment = unmatchedQuote(text, evidence);
  if (fragment) {
    const matches = turns?.filter(turn => turn.state === "COMPLETE" && turn.studentAnswer?.confirmedAt &&
      turn.studentAnswer.text.includes(fragment)).map(turn => turn.ordinal);
    return (
      <>
        <span className="text-help text-ink-soft">
          <strong className="mr-2 font-semibold text-ink">评语待核对</strong>
          评语中的引号文字未在本项引文中找到。
          {matches?.length
            ? `第 ${matches.join("、")} 轮出现相同文字，请结合上下文核对。`
            : "请以作答原文为准。"}
        </span>
        {showOriginal && (
          <details className="mt-2 text-help text-ink-soft">
            <summary className="cursor-pointer">查看待核对的原评语</summary>
            <p className="mt-2 break-words">{text}</p>
          </details>
        )}
      </>
    );
  }
  return <>{label && <strong className="mr-2 font-semibold text-ink">{label}</strong>}{text}</>;
}
