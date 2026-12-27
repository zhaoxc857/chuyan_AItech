"use client";

import { useEffect, useRef, useState } from "react";
import type { ReactNode } from "react";
import type { SessionDetail, TurnDetail, TurnSummary } from "@/types/models";
import type { TtsTarget, useTtsPlayer } from "@/lib/tts-player";
import { actorInterface, actorIssueMessage, publicModelLabel } from "@/lib/actor-source";
import { formatDateTime } from "@/utils/time";
import { sessionEnding } from "@/lib/engagement";
import { IconDown, IconSound } from "../ui/icons";
import { roleProfile, RolePortrait } from "./RolePortrait";

interface Props {
  session: SessionDetail;
  pending: TurnDetail | null;
  accepted: { id: string; text: string } | null;
  waiting: boolean;
  recording: boolean;
  tts: ReturnType<typeof useTtsPlayer>;
  children?: ReactNode;
}

type Message = {
  id: string;
  speaker: "role" | "self";
  text: string;
  time?: string;
  round?: number;
  source?: string;
  issue?: string;
  audio?: TtsTarget;
};

function sourceLabel(turn: TurnSummary): string {
  if (turn.roleMode === "script_fallback" || turn.actorSource === "script_fallback" ||
      turn.roleReply?.source === "role_script_fallback") return "预设话术";
  const model = turn.actorModelId ? " · " + publicModelLabel(turn.actorModelId) : "";
  if (turn.actorSource === "chatgpt-plan") return "ChatGPT 订阅" + model;
  if (turn.actorSource === "openai-compatible") return "AI 回复 · " + actorInterface(turn) + model;
  if (turn.actorSource === "mock") return "本地模拟";
  return "角色回复";
}

/** 只合并同一条相邻的角色消息。中间已有作答时，保留实际再次出现的问题。 */
export function conversation(session: SessionDetail, pending: Props["pending"], accepted: Props["accepted"]): Message[] {
  const messages: Message[] = [];
  const role = (id: string, text?: string, extras?: Partial<Message>) => {
    if (!text?.trim()) return;
    const prev = messages.at(-1);
    if (prev?.speaker === "role" && prev.text.trim() === text.trim()) return;
    messages.push({ id, speaker: "role", text, ...extras });
  };
  role("opening", session.opening.roleText, { source: "开场", audio: { key: "opening", source: "opening" } });
  const turns = session.recentTurns.filter(t => t.state !== "DISCARDED");
  const addAnswer = (turnId: string, ordinal: number, text?: string, time?: string) => {
    const value = text || (pending?.turnId === turnId
      ? pending.utterances.find(u => u.role === "student" && u.confirmed)?.text : undefined)
      || (accepted?.id === turnId ? accepted.text : undefined);
    if (value) messages.push({ id: "me-" + turnId, speaker: "self", text: value, round: ordinal, time });
  };
  for (const turn of turns) {
    role("q-" + turn.turnId, turn.question?.text);
    addAnswer(turn.turnId, turn.ordinal, turn.studentAnswer?.text,
      turn.studentAnswer?.confirmedAt ?? turn.createdAt);
    role("r-" + turn.turnId, turn.roleReply?.text, {
      source: sourceLabel(turn),
      issue: actorIssueMessage(turn),
      audio: turn.state === "COMPLETE" ? { key: "turn:" + turn.turnId, source: "turn", turnId: turn.turnId } : undefined,
    });
  }
  if (session.state !== "OPEN") {
    const ending = sessionEnding(session);
    if (ending && !turns.some(turn => turn.ordinal === ending.turn && turn.roleReply?.text.trim())) {
      role("ending", ending.message);
    }
    return messages;
  }
  const currentId = pending?.turnId ?? accepted?.id;
  if (currentId && !turns.some(t => t.turnId === currentId)) {
    role("q-" + currentId, pending?.question?.text ?? session.nextQuestion?.text);
    addAnswer(currentId, pending?.ordinal ?? session.progress.completedTurns + 1);
  } else if (!currentId &&
      session.progress.completedTurns < session.progress.maxCompletedTurns && session.allowedActions.includes("create_turn")) {
    role("next-" + session.progress.completedTurns, session.nextQuestion?.text);
  }
  return messages;
}

export function PracticeThread({ session, pending, accepted, waiting, recording, tts, children }: Props): React.JSX.Element {
  const scroller = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const [away, setAway] = useState(false);
  const who = roleProfile(session.scenarioStableKey);
  const items = conversation(session, pending, accepted);
  const last = items.at(-1);
  const student = items.findLast(item => item.speaker === "self")?.id;

  function jump(): void {
    const el = scroller.current;
    if (el) el.scrollTop = el.scrollHeight;
    follow.current = true;
    setAway(false);
  }
  // 发送后和首次打开定位最近一轮，向上翻看时不被轮询拉回底部。
  useEffect(() => {
    follow.current = true;
  }, [student]);
  useEffect(() => {
    const el = scroller.current;
    if (!el) return;
    const update = () => { if (follow.current) el.scrollTop = el.scrollHeight; };
    update();
    if (typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(update);
    observer.observe(el);
    if (el.firstElementChild) observer.observe(el.firstElementChild);
    return () => observer.disconnect();
  }, [last?.id, last?.text, waiting, student, session.state]);

  return (
    <section className="chat-thread" aria-label="对话记录">
      <div ref={scroller} className="chat-scroll" tabIndex={0} aria-label="对话消息"
        onScroll={event => {
          const el = event.currentTarget;
          follow.current = el.scrollHeight - el.scrollTop - el.clientHeight < 54;
          setAway(!follow.current);
        }}>
        <div className="chat-stream">
          <div role="log" aria-label="练习对话" aria-relevant="additions" className="chat-log">
            {items.map(item => {
              const mine = item.speaker === "self";
              const audio = item.audio;
              const active = audio && tts.activeKey === audio.key;
              const loading = active && tts.status === "loading";
              return (
                <div key={item.id} className={mine ? "chat-row is-self" : "chat-row"}>
                  <RolePortrait person={mine ? "self" : who.key} />
                  <div className="chat-content">
                    <div className="chat-byline">
                      <strong>{mine ? "我" : who.label}</strong>
                      {item.round ? <span>第 {item.round} 轮</span> : null}
                      {item.time ? <time dateTime={item.time} title={formatDateTime(item.time)}>{formatDateTime(item.time).slice(-5)}</time> : null}
                      {item.source ? <span className="chat-source">{item.source}</span> : null}
                    </div>
                    <div className="chat-bubble">
                      <p data-speaker={item.speaker}>{item.text}</p>
                      {audio ? (
                        <button type="button" className="chat-play" disabled={recording} aria-busy={loading || undefined}
                          onClick={() => tts.toggle(session.sessionId, audio)}>
                          <IconSound size={16} />
                          {active && (loading || tts.status === "playing") ? "停止朗读" : audio.source === "opening" ? "朗读开场" : "朗读回复"}
                        </button>
                      ) : null}
                      {loading ? <span role="status" className="text-help text-ink-soft">正在合成语音…</span> : null}
                      {item.source === "预设话术" && <small>{item.issue}本轮使用预设话术，你的回答仍会参与评分。</small>}
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
          {waiting ? (
            <div className="chat-typing" role="status">
              <i aria-hidden="true"><b/><b/><b/></i>
              {pending?.state === "ASR_PENDING" ? "正在转写，稍后请核对文字" :
                pending?.failure?.retryable ? "正在自动重试，你的回答已保留" : who.label + "正在回复…"}
            </div>
          ) : null}
          {children}
        </div>
      </div>
      {away && <button type="button" className="chat-jump" onClick={jump}><IconDown size={16}/>回到最新消息</button>}
    </section>
  );
}
