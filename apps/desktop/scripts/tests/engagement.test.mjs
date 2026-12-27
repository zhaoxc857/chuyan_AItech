import assert from "node:assert/strict";
import test from "node:test";
import { createSourceLoader } from "./load-source.mjs";

const { assessDialogue } = createSourceLoader()("lib/engagement.ts");

const { responseNotes } = createSourceLoader()("lib/response-notes.ts");

test("收场原话显示一次，终态不会拼上延迟到达的待发消息，普通或受控场次不推断结束", () => {
  const { conversation } = createSourceLoader()("components/domain/PracticeThread.tsx");
  const message = "今天就到这里。";
  const session = {
    controlledMode: false, state: "SUBMITTED", opening: { roleText: "您好。" }, progress: {completedTurns: 2},
    recentTurns: [{ ordinal: 2, turnId: "t2", state: "COMPLETE", studentAnswer: { text: "滚开" } }],
    conversationEnd: { reason: "repeated_hostility", turn: 2, message },
  };
  const texts = () => conversation(session, null, { id: "late", text: "延迟消息" }).map(m => m.text);
  assert.deepEqual(texts(), ["您好。", "滚开", message]);
  session.recentTurns[0].roleReply = { text: message };
  assert.deepEqual(texts(), ["您好。", "滚开", message]);
  delete session.recentTurns[0].roleReply;
  session.controlledMode = true;
  assert.deepEqual(texts(), ["您好。", "滚开"]);
});

function rounds() {
  const turns = ["我现在不想安排", "这你不生气？", "？", "?", "？", "抱歉，我先核对数据。"].map((text, i) => ({
    ordinal: i+1, turnId: "t"+i, state: "COMPLETE", question: {text: i === 3 ? "怎样才算验收通过？" : "下个月要看经营看板。"},
    studentAnswer: {text, utteranceId: "a"+i, confirmedAt: "2026-01-01"},
  }));
  const details = turns.slice(0, 2).map(t => ({
    turnId: t.turnId, ordinal: t.ordinal, sessionId: "s", state: t.state,
    utterances: [{...t.studentAnswer, role: "student", confirmed: true}],
  }));
  const report = { sessionId: "s", criteria: [{evidence: [{utteranceId:"a0"}, {utteranceId:"a1"}]}] };
  return {turns, details, report};
}

test("有引文的轮次核验详情，未引轮次可依已确认的会话原话自检，依序呈现补救", () => {
  const {turns, details, report} = rounds();
  const before = structuredClone(report);
  const notes = responseNotes([...turns].reverse(), details, report);
  assert.deepEqual(turns.map(t => notes.get(t.turnId)?.score), [1, 2, 1, 1, 1, undefined]);
  assert.match(notes.get("t0").example, /看板/);
  assert.match(notes.get("t3").example, /验收/);
  assert.match(notes.get("t4").reason, /连续 5 轮/);
  assert.match(notes.get("t5").title, /重新/);
  assert.deepEqual(report, before);
});

test("冲突后的挽回建议按角色和题目取材，不以回执替代原话核实", () => {
  for (const [scenario, pattern] of [["c02", /指标/], ["p01", /风险|安排/], ["i01", /重新.*具体/]]) {
    const { turns, report } = rounds();
    turns[3].studentAnswer.text = "你是傻子！";
    turns[3].question.text = "我说过，别骂人。";
    report.scenarioStableKey = scenario;
    report.conversationEnd = { reason: "repeated_hostility", turn: 4, message: "今天到此为止。" };
    const note = () => responseNotes(turns, [], report).get("t3");
    assert.equal(note().score, 1);
    assert.match(note().example, pattern);
    turns[3].studentAnswer.text = "我想先确认排期。";
    assert.notEqual(note()?.score, 1);
    delete turns[3].studentAnswer.confirmedAt;
    assert.equal(note(), undefined);
  }
});

test("详情失配、未确认、轮次不连续时不推断连续回避", () => {
  const {turns, details, report} = rounds();
  details[1].utterances[0].text = "与会话不符";
  delete turns[3].studentAnswer.confirmedAt;
  const notes = responseNotes(turns, details, report);
  assert.equal(notes.has("t1"), false);
  assert.equal(notes.has("t3"), false);
  assert.equal(notes.get("t2").score, 2);
  assert.equal(notes.get("t4").score, 2);
  assert.equal(responseNotes([turns[0], turns[2]], details, report).get("t2").score, 2);
  assert.equal(responseNotes(turns, [], report).has("t0"), false);
});

test("对话按已确认原话累积，补救会降温，新会话独立", () => {
  const answers = ["我现在不想安排", "这你不生气？", "？", "?", "？？？", "抱歉，我先确认给谁看，再给您一份清单。"];
  const turns = assessDialogue(answers);
  assert.deepEqual(turns.map(s => s.kind), ["dismissal", "deflection", "punctuation", "punctuation", "punctuation", "repair"]);
  assert.deepEqual(turns.map(s => s.tension), [1,2,3,3,3,1]);
  assert.deepEqual(turns.map(s => s.streak), [1,2,3,4,5,0]);
  assert.equal(assessDialogue(["？"])[0].tension, 1);
});

test("核对有没有冲突是具体行动，转述或反讽不会得到认可", () => {
  const line = "我理解您担心延期，我会先核对排期";
  assert.equal(assessDialogue([line + "有没有冲突。"])[0].kind, "constructive");
  for (const quote of [line + "？想得美。", line + "，这句话是开发说的。", "同事当时说：" + line]) {
    assert.equal(assessDialogue(["关我什么事", quote])[1].kind, "neutral");
  }
});

test("攻击当场设限，坦诚解释限制并提出行动可以修复对话", () => {
  const boundary = "我没法承诺月底交付，因为排期已满。我可以先整理可选方案。";
  const turns = assessDialogue([boundary, "滚开！", "你有病吧？", boundary]);
  assert.deepEqual(turns.map(s => s.kind), ["boundary", "hostility", "hostility", "repair"]);
  assert.deepEqual(turns.map(s => s.tension), [0, 2, 3, 1]);
});

test("合理推迟、引述、短问、拒绝与真正的合作不会被混为一谈", () => {
  const answers = ["谁看？", "周五。", "他说“我不想安排”。", "我现在不想安排，先确认范围再定。", "我理解您，但我不会先去核对。", "我理解您担心错过汇报，我会先核对数据。"];
  assert.deepEqual(assessDialogue(answers).map(s => s.kind), [...Array(5).fill("neutral"), "constructive"]);
});
