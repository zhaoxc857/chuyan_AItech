import patterns from "../../../../contracts/engagement.json";
import type { SessionDetail } from "@/types/models";

/** 实际练习只采信服务端的收场回执，不能按本地关键词擅自终止。 */
export function sessionEnding(session: SessionDetail, reportEnd?: SessionDetail["conversationEnd"]) {
  const end = session.conversationEnd ?? reportEnd;
  if (session.controlledMode !== false || !["SUBMITTED", "SCORE_FAILED", "REPORT_READY"].includes(session.state) ||
      end?.reason !== "repeated_hostility" || !Number.isInteger(end.turn) || end.turn < 1 ||
      typeof end.message !== "string" || !end.message.trim()) return;
  if (reportEnd && (reportEnd.turn !== end.turn || reportEnd.reason !== end.reason || reportEnd.message !== end.message)) return;
  const last = session.recentTurns.find(turn => turn.ordinal === end.turn);
  if (last?.roleReply?.text?.trim() && last.roleReply.text !== end.message) return;
  return end;
}

export type TurnSignal = {
  kind: "neutral" | "punctuation" | "dismissal" | "deflection" | "repair" | "constructive" | "boundary" | "hostility";
  tension: number;
  streak: number;
};

const rules = Object.fromEntries(
  Object.entries(patterns).map(([key, expression]) => [key, new RegExp(expression, "u")]),
) as Record<keyof typeof patterns, RegExp>;

function normalize(answer: string) {
  const line = answer.normalize("NFKC").replace(/\s/g, "");
  return {line, words: line.replace(rules.ending, "")};
}

/** 仅用于浏览器自带的 C01 客户演示。与 domain/engagement.py 的客户设限逻辑一致。 */
export function mockClientBoundary(answers: readonly string[]) {
  let warnedAt = -1;
  let apologized = false;
  let actions = 0;
  let stage: "clear" | "warning" | "guarded" | "apology" | "rebuilding" = "clear";
  for (const [i, answer] of answers.entries()) {
    const {words} = normalize(answer);
    if (rules.directAttack.test(words)) {
      if (warnedAt >= 0) return { stage: "ended", warnedAt } as const;
      stage = "warning";
      warnedAt = i;
      apologized = false;
      actions = 0;
    } else if (warnedAt >= 0) {
      const credible = !rules.excludePositive.test(words);
      const apology = credible && rules.apologyOnly.test(words);
      const action = credible && rules.followThrough.test(words);
      stage = action ? "rebuilding" : apology ? "apology" : "guarded";
      apologized ||= apology;
      if (apologized && action) actions += 1;
      if (actions >= 2) warnedAt = -1;
    } else stage = "clear";
  }
  return {stage, warnedAt};
}

/** 与 domain/engagement.py 同步。状态仅由本场确认的原话重放。 */
export function assessDialogue(answers: readonly string[]): TurnSignal[] {
  let tension = 0;
  let streak = 0;
  return answers.map(answer => {
    const {line, words} = normalize(answer);
    let kind: TurnSignal["kind"] = "neutral";
    if (rules.punctuation.test(line)) kind = "punctuation";
    else if (rules.directAttack.test(words) || rules.hostility.test(words)) kind = "hostility";
    else if (rules.dismissal.test(words)) kind = "dismissal";
    else if (rules.deflection.test(words)) kind = "deflection";
    else {
      const limit = rules.boundary.exec(line);
      if (limit && rules.action.test(line.slice(limit.index + limit[0].length)) &&
          !rules.excludePositive.test(line.replaceAll("不能", ""))) {
        kind = tension ? "repair" : "boundary";
      } else if (!limit && rules.action.test(line) && !rules.excludePositive.test(line)) {
        if (tension && (rules.apology.test(line) || rules.concern.test(line))) kind = "repair";
        else if (rules.concern.test(line)) kind = "constructive";
      }
      tension = line ? Math.max(0, tension - (kind === "repair" ? 2 : 1)) : 0;
      streak = 0;
      return { kind, tension, streak };
    }
    tension = Math.min(3, tension + (kind === "hostility" ? 2 : 1));
    streak += 1;
    return { kind, tension, streak };
  });
}
