import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { createSourceLoader } from "./load-source.mjs";

const fixture = name => JSON.parse(readFileSync(new URL(`../../../../contracts/fixtures/${name}.json`, import.meta.url), "utf8"));
const pack = fixture("c01-release-pack");
const sample = fixture("report-receipt-sample");
const db = createSourceLoader({ mocks: {
  "../../../../../contracts/fixtures/c01-release-pack.json": pack,
  "../../../../../contracts/fixtures/report-receipt-sample.json": sample,
} })("lib/mock/db.ts");

const five = ["我现在不想安排", "这你不生气？", "？", "?", "？？？"];
const perspective = report => report.criteria.find(c => c.code === "D5.1");

function send(session, text) {
  const turn = db.createTurn(session, text);
  db.completeTurn(session.sessionId, turn.turnId);
  return db.toTurnSummary(turn).roleReply.text;
}

test("客户先设限，重复人身攻击后主动收场，最后一轮参与自动评分且不再发题", () => {
  const session = db.createSession("tester", "text");
  const warning = send(session, "你是傻子！");
  assert.match(warning, /再.*(?:结束|不谈|谈到|挂断)/);
  assert.equal(session.state, "OPEN");
  assert.equal(db.toSessionDetail(session, "guest").nextQuestion.text, warning);
  const final = send(session, "滚开！");
  const detail = db.toSessionDetail(session, "guest");
  assert.equal(detail.state, "SUBMITTED");
  assert.equal(detail.allowedActions.includes("create_turn"), false);
  assert.equal(detail.nextQuestion, undefined);
  assert.equal(db.nextQuestion(session), null);
  assert.doesNotMatch(final, /[?？]/);
  assert.deepEqual(detail.conversationEnd, { reason: "repeated_hostility", turn: 2, message: final });
  db.finishScore(session.sessionId);
  assert.equal(session.state, "REPORT_READY");
  assert.equal(session.report.overallScore, null);
  assert.deepEqual(session.report.conversationEnd, detail.conversationEnd);
  assert.equal(perspective(session.report).level, 1);
  assert.deepEqual(perspective(session.report).evidence.map(e => e.quote), ["你是傻子！", "滚开！"]);
  assert.match(perspective(session.report).finding, /攻击|辱骂/);
  assert.match(perspective(session.report).example, /对不起|抱歉/);
});

test("客户需要实际跟进才能重建信任，道歉后立刻再骂会触发结束，受控会话不触发", () => {
  for (const [lines, controlled, ended] of [
    [["你是傻子", "抱歉", "你有病吧？"], false, true],
    [["你是傻子", "抱歉，我先核对进度。", "我会确认交付日期。", "滚开"], false, false],
    [["你是傻子", "你是傻子"], true, false],
    [["你真烦", "你真烦", "你是傻子"], false, false],
    [["他说“你是傻子”。", "你是傻子"], false, false],
  ]) {
    const session = db.createSession("tester", "text", {controlledMode: controlled});
    const replies = lines.map(line => send(session, line));
    assert.equal(session.state, ended ? "SUBMITTED" : "OPEN", lines.join(" / "));
    if (ended) {
      assert.match(replies[1], /道歉|歉意/);
      assert.doesNotMatch(replies[1], /验收|进度|日期|延期/);
      const criterion = perspective(db.buildReport(session));
      assert.equal(criterion.level, 1);
      assert.deepEqual(criterion.evidence.map(e => e.utteranceId), ["answer-01", "answer-03"]);
    } else assert.equal(db.toSessionDetail(session, "guest").conversationEnd, undefined);
  }
});

test("客户提醒后被继续挑衅，不主动透露新业务细节，仍允许修复关系", () => {
  for (const line of ["这你不生气？", "？", "我不管了", "你真烦"]) {
    const session = db.createSession("tester", "text");
    send(session, "你是傻子");
    const reply = send(session, line);
    assert.match(reply, /生气|骂人|尊重|刚才|语气/);
    assert.doesNotMatch(reply, /日期|验收|延期|周五|进度/);
    assert.equal(session.state, "OPEN");
    assert.equal(db.toSessionDetail(session, "guest").nextQuestion.text, reply);
  }
});

test("语音弃答不计入冲突，最后一轮按实际序号定位，评分失败重试仍保留收场原因", () => {
  const session = db.createSession("tester", "voice");
  const voice = text => {
    const turn = db.createVoiceTurn(session);
    if (text) {
      db.confirmVoiceTurn(session, turn, text, "corrected_asr");
      db.completeTurn(session.sessionId, turn.turnId);
    } else db.discardVoiceTurn(session, turn);
  };
  voice("你是傻子");
  voice();
  voice("你有病吧？");
  assert.equal(session.state, "SUBMITTED");
  const end = session.conversationEnd;
  assert.equal(end.turn, 3);
  session.scoreFailNext = true;
  db.finishScore(session.sessionId);
  assert.equal(session.state, "SCORE_FAILED");
  assert.deepEqual(db.toSessionDetail(session, "guest").conversationEnd, end);
  db.retryScore(session);
  db.finishScore(session.sessionId);
  assert.deepEqual(session.report.conversationEnd, end);
  assert.equal(session.report.coverage.completedTurns, 2);
  assert.deepEqual(perspective(session.report).evidence.map(e => e.utteranceId), ["answer-01", "answer-03"]);
});

function practice(answers, controlledMode = false) {
  const session = db.createSession("tester", "text", { controlledMode });
  const replies = [];
  for (const answer of answers) {
    const turn = db.createTurn(session, answer);
    if (replies.length) assert.equal(turn.question.text, replies.at(-1));
    db.completeTurn(session.sessionId, turn.turnId);
    const reply = db.toTurnSummary(turn).roleReply.text;
    const next = db.toSessionDetail(session, "guest").nextQuestion;
    if (next) assert.equal(next.text, reply);
    replies.push(reply);
  }
  db.submitSession(session);
  db.finishScore(session.sessionId);
  return { replies, report: session.report };
}

test("客户表达不满，并在连续只收到标点时收紧追问，最后一轮不再提问", () => {
  const { replies } = practice([...five, "？", "？", "？"]);
  assert.match(replies[0], /失望|着急|为难|不满|接受不了/);
  assert.match(replies[1], /生气|不满|着急/);
  assert.match(replies[2], /问号|标点|符号/);
  assert.match(replies[3], /又|连续|还是|再|几次/);
  assert.doesNotMatch(replies.join(""), /您建议的方案|你说的分工|谢谢您的说明/);
  assert.doesNotMatch(replies.at(-1), /[?？]/);
  assert.match(replies.at(-1), /没有|未|没能|还没/);
});

test("整场回避只为已绑定的沟通指标给出一级，并引用最初拒绝、反问和最后的原话", () => {
  const { report } = practice(five);
  assert.equal(report.quality, "partial");
  assert.equal(report.overallScore, null);
  assert.equal(report.dimensions.find(d => d.code === "D5").score, 0);
  assert.equal(report.coverage.observedCriteria, 1);
  const item = perspective(report);
  assert.equal(item.level, 1);
  assert.deepEqual(item.evidence.map(e => [e.utteranceId, e.quote]), [
    ["answer-01", "我现在不想安排"], ["answer-02", "这你不生气？"], ["answer-05", "？"],
  ]);
  assert.match(item.action, /确认|核实/);
  assert.ok(report.criteria.every(c => c.code === "D5.1" || (c.status === "not_observed" && c.level == null)));
});

test("孤立的问号或情绪反问不等于持续回避，明确推开对方或连续不回应才有低分依据", () => {
  for (const line of ["？", "这你不生气？"]) {
    assert.equal(perspective(practice([line]).report).status, "not_observed");
  }
  assert.equal(perspective(practice(["关我什么事？"]).report).level, 1);
  assert.equal(perspective(practice(["？", "？"]).report).level, 1);
});

test("补救后角色缓和，持续回避的判定解除，样例高分不会引用问号", () => {
  const repair = "抱歉，我刚才说得太直接。我先确认延期范围，再给您一份清单。";
  const { report, replies } = practice(["？", "？", repair]);
  assert.match(replies.at(-1), /谢谢|理解|好|放心/);
  assert.notEqual(perspective(report).level, 1);
  const quotes = report.criteria.flatMap(c => c.evidence ?? []);
  assert.ok(quotes.length && quotes.every(e => e.utteranceId === "answer-03"));
});

test("语音只依据确认后的作答，丢弃的轮次不算连续回避", () => {
  const session = db.createSession("tester", "voice");
  const discarded = db.createVoiceTurn(session);
  db.discardVoiceTurn(session, discarded);
  const answer = db.createVoiceTurn(session);
  db.confirmVoiceTurn(session, answer, "？", "corrected_asr");
  db.completeTurn(session.sessionId, answer.turnId);
  assert.equal(perspective(db.buildReport(session)).status, "not_observed");
  const last = db.createVoiceTurn(session);
  db.confirmVoiceTurn(session, last, "？", "corrected_asr");
  db.completeTurn(session.sessionId, last.turnId);
  assert.deepEqual(perspective(db.buildReport(session)).evidence.map(e => e.utteranceId), ["answer-02", "answer-03"]);
});

test("合理拒绝和受控模式沿用预审题文，受控演示保持固定样例", () => {
  const openingProbe = pack.content.scenario.phases[0].probes[0].text;
  assert.equal(practice(["我不想安排加班，因为工时已满。我可以明早交。"]).replies[0], openingProbe);
  const controlled = practice(five, true);
  assert.equal(controlled.replies[0], openingProbe);
  assert.equal(perspective(controlled.report).level, perspective(sample).level);
});
