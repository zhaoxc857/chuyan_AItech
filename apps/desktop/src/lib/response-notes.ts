import type { Report, TurnDetail, TurnSummary } from "@/types/models";
import { assessDialogue, type TurnSignal } from "./engagement";

export interface ResponseNote {
  title: string;
  score?: 1 | 2;
  reason: string;
  example?: string;
}

function exampleFor(question: string, signal: TurnSignal) {
  const prefix = signal.kind === "deflection" ? "刚才我把话题扯远了。" :
    signal.streak > 2 ? "抱歉，刚才没说清楚。" : "";
  if (/拍板|分工|谁来定|谁负责/.test(question)) return prefix + "我可以先列出待确认的事项，哪些需要您亲自决定？";
  if (/验收|达标/.test(question)) return prefix + "我想把验收条件写具体。哪一条是必须满足的？";
  if (/权限|使用者|谁看|谁用/.test(question)) return prefix + "我想先弄清使用范围。哪些人需要看，哪些数据需要限制访问？";
  if (/口径|指标/.test(question)) return prefix + "我还不确定该按哪套口径来算。能先拿一个指标举例吗？";
  if (/看板/.test(question)) return prefix + "我还没法定下排期。这个看板主要给谁用，最想看清什么变化？";
  if (/工期|延期|截止|排期/.test(question)) return prefix + "我还不能确定时间。哪一项最不能耽误？我先核对它的进度。";
  if (signal.kind === "dismissal") return "我目前没法答应，主要卡在【具体限制】。我能先做的是【可行的一步】。";
  return prefix + "我没听明白的是【具体问题】。您能举个例子吗？";
}

function noteFor(signal: TurnSignal, question: string): ResponseNote | undefined {
  const example = exampleFor(question, signal);
  switch (signal.kind) {
    case "hostility":
      return {title: "措辞妨碍了沟通", score: 1,
        reason: "这句话针对的是人。说出你不同意的具体安排，对方才有机会回应。",
        example: "抱歉，刚才语气太冲了。我有异议的是【具体安排】，因为【原因】。"};
    case "boundary":
      return {title: "交代了限制，也给了选择", reason: "你解释了哪里有困难，也提出了可做的事。可以再确认这个办法能否解决对方最急的问题。"};
    case "dismissal":
      return {title: "只表达了拒绝", score: 1, example,
        reason: "可以拒绝。这里没说明卡在哪里，对方也不知道还有什么可以商量。"};
    case "deflection":
      return {title: "话题转到了对方的情绪", score: 2, example,
        reason: "你问了对方的感受，原先的问题还悬着。可以先回应对方在意的事，再谈分歧。"};
    case "punctuation":
      return signal.streak > 1
        ? {title: "对话停在了这里", score: 1, example,
          reason: `连续 ${signal.streak} 轮没有给出具体答复。这次只有标点，对方很难判断你哪里没听懂，或者是否有不同意见。`}
        : {title: "疑问还不够具体", score: 2, example,
          reason: "单看标点无法判断你的态度。说出一个没听懂的词，对方就知道该解释哪里了。"};
    case "repair":
      return {title: "对话重新接上了", reason: "这次你回应了刚才的分歧，也提出了下一步。可以再问一句，这样做能否解决对方的顾虑。"};
    case "constructive":
      return {title: "有回应，也有下一步", reason: "你提到了对方的顾虑和自己的打算。接下来可以确认双方的理解是否一致。"};
  }
}

function returnToTopic(questions: string, scenario: string): string {
  if (/^i\d+/i.test(scenario)) return "我刚才没答好，能让我重新说说当时具体做了什么吗？";
  if (/^p\d+/i.test(scenario)) return "对这项安排我有些顾虑。我先把风险和备选做法列出来，再一起定。";
  if (/看板|指标|口径/.test(questions)) return "我想先弄清您的需求。咱们挑一个最要紧的指标，我来核对口径。";
  if (/验收/.test(questions)) return "我担心来不及验收，我先核对进度，再和您商量时间。";
  if (/延期|工期|排期/.test(questions)) return "我担心时间不够，我先核对进度，今天给您答复。";
  return "我想先听清您最在意的事，再说说我这边的难处。可以吗？";
}

function closingNote(questions: string, scenario: string): ResponseNote {
  return {
    title: "再次人身攻击，对方结束了谈话",
    score: 1,
    reason: "对方已经提醒过你。这句话又指向了对方本人，原来的分歧也失去了当场解决的机会。",
    example: "抱歉，刚才那句话伤人了，我收回。" + returnToTopic(questions, scenario),
  };
}

/** 只复盘确认过的原话。没有引用的轮次使用会话原文，有引用则必须与已加载的详情相符。 */
export function responseNotes(turns: TurnSummary[], details: TurnDetail[], report: Report) {
  const notes = new Map<string, ResponseNote>();
  const referenced = new Set(report.criteria.flatMap(c => (c.evidence ?? []).map(ref => ref.utteranceId)));
  const ordered = [...turns].sort((a, b) => a.ordinal - b.ordinal);
  const inputs: string[] = [];
  const indices: number[] = [];
  for (const [i, turn] of ordered.entries()) {
    if (i > 0 && ordered[i - 1].ordinal + 1 !== turn.ordinal) inputs.push("");
    indices.push(inputs.length);
    const answer = turn.studentAnswer;
    const matches = details.filter(d => d.turnId === turn.turnId);
    const detail = matches[0];
    const sources = detail?.utterances.filter(u => u.utteranceId === answer?.utteranceId);
    const valid = turn.state === "COMPLETE" && answer?.confirmedAt && answer.text.trim() &&
      (!matches.length && !referenced.has(answer.utteranceId) ||
        matches.length === 1 && detail.sessionId === report.sessionId && detail.ordinal === turn.ordinal &&
        detail.state === "COMPLETE" && sources?.length === 1 && sources[0].role === "student" &&
        sources[0].confirmed !== false && sources[0].text === answer.text);
    inputs.push(valid ? answer.text : "");
  }
  const signals = assessDialogue(inputs);
  for (const [i, turn] of ordered.entries()) {
    const signal = signals[indices[i]];
    const note = signal.kind === "hostility" && report.conversationEnd?.reason === "repeated_hostility" &&
        report.conversationEnd.turn === turn.ordinal
      ? closingNote(ordered.slice(0, i + 1).map(t => t.question?.text).join("\n"), report.scenarioStableKey)
      : noteFor(signal, turn.question?.text ?? "");
    if (note) notes.set(turn.turnId, note);
  }
  return notes;
}
