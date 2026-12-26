import assert from "node:assert/strict";
import test from "node:test";
import { behaviorFixture } from "./behavior-fixture.mjs";
import { createSourceLoader } from "./load-source.mjs";

function prepare() {
  const state = { ...behaviorFixture(), local: true, principal: { id: "owner", kind: "account" },
    controller: new AbortController(), reads: [] };
  const { signal } = state.controller;
  const get = async (id, path, access) => {
    assert.equal(access.expectedPrincipal, "owner");
    assert.equal(access.signal, signal);
    state.reads.push([id, path]);
    state.afterRead?.(path);
    const side = state[id];
    return side[path] ?? side.details.find(detail => detail.turnId === path);
  };
  const api = {
    session: (id, access) => get(id, "session", access),
    report: (id, access) => get(id, "report", access),
    turn: get,
  };
  const load = createSourceLoader({ mocks: {
    "@/api/client": { api, canManageModelConnection: () => state.local },
    "@/stores/auth": { auth: { getPrincipal: () => state.principal } },
  } });
  const { readBehaviorComparison } = load("lib/behavior-comparison");
  return Object.assign(state, { read: () => readBehaviorComparison(state.note, "owner", signal) });
}

test("原题只回读已保存的一轮，换题同指标的引文用该场次的学生原话核实，不比较成绩", async () => {
  const state = prepare();
  const evidence = state.later.report.criteria[0].evidence;
  evidence.push({ ...evidence[0] });
  const { original, later } = await state.read();
  assert.deepEqual(state.reads, [
    ["original", "session"], ["later", "session"], ["original", "report"], ["later", "report"],
    ["original", "original-turn-2"], ["later", "later-turn-1"],
  ]);
  assert.equal(original.source, "本地模拟评审");
  assert.equal(later.source, "ChatGPT 订阅评审");
  assert.deepEqual(original.rounds[0].quotes.map(ref => [ref.quote, ref.startCp, ref.endCp]), [["我稍后跟进", 1, 6]]);
  assert.equal(later.rounds[0].answer, "💬我会核对验收单，明早同步。");
  assert.deepEqual(later.rounds[0].quotes, [evidence[0]]);
  assert.equal(original.rounds[0].href, "/report?session=original&utterance=answer-02&criterion=D6.3#report-rounds");
  assert.equal(later.rounds[0].href, "/report?session=later&utterance=answer-01&criterion=D6.3#report-rounds");
  assert.doesNotMatch(JSON.stringify({ original, later }), /未选中|private|draft|score|level|delta|finding|action|不应/i);
});

async function rejectsEach(changes, maxReads) {
  for (const change of changes) {
    const state = prepare();
    change(state);
    assert.equal(await state.read(), null, String(change));
    assert.ok(state.reads.length <= maxReads, String(change));
  }
}

test("仅本机当前账号的有效计划可按需读取，排除同题、保留题和不完整配对", async () => {
  await rejectsEach([
    s => s.local = false,
    s => s.principal = null,
    s => s.principal.kind = "guest",
    s => s.principal.id = "other",
    s => s.controller.abort(),
    s => s.note.planned = false,
    s => s.note.expiresAt = new Date(0).toISOString(),
    s => s.note.criterionCode = "D7.1",
    s => delete s.note.comparisonScenarioKey,
    s => delete s.note.comparisonSessionId,
    s => s.note.comparisonSessionId = s.note.sessionId,
    s => { s.note.scenarioStableKey = "p04"; s.note.comparisonScenarioKey = "P04"; },
    ...["i01", "i02", "C01", "p01"].map(key => s => s.note.comparisonScenarioKey = key),
  ], 0);
});

test("受控、研究、非本人、未发布或在保存前已开始的场次不读报告", async () => {
  await rejectsEach([
    s => s.original.session.controlledMode = true,
    s => delete s.later.session.controlledMode,
    s => s.original.session.studyArm = "control",
    s => s.later.session.timepoint = "T4",
    s => s.later.session.formId = "form_a",
    s => s.original.session.principalKind = "guest",
    s => s.later.session.sessionId = "other",
    s => s.later.session.scenarioStableKey = "c03",
    s => s.original.session.report.available = false,
    s => s.later.session.state = "SUBMITTED",
    s => s.later.session.createdAt = s.original.session.createdAt,
  ], 2);
});

test("两份报告均须与场次、版本和行为指标对应，原题引文还须命中保存时所选轮次", async () => {
  await rejectsEach([
    s => s.original.report.generatedAt = s.later.report.generatedAt,
    s => s.later.report.generatedAt = s.original.report.generatedAt,
    s => s.later.report.reportId = "unpublished",
    s => s.later.report.sessionId = "original",
    s => s.original.report.releaseId = "other",
    s => s.original.report.scenarioStableKey = "p04",
    s => s.later.report.state = "SUBMITTED",
    s => s.later.report.dimensions[0].criteria = ["D6.2"],
    s => s.later.report.criteria[0].code = "D6.1",
    s => s.original.report.criteria[0].status = "not_observed",
    s => s.later.report.criteria[0].notObservedReason = "rater_disagreement",
    s => s.original.report.criteria[0].evidence.pop(),
    s => s.later.report.criteria[0].evidence = [],
    s => s.original.report.criteria.push(s.original.report.criteria[0]),
  ], 4);
});

test("任一场的轮次、问题、确认状态、角色、句段或码点区间不符即隐藏两侧", async () => {
  await rejectsEach([
    s => s.later.session.recentTurns.push(s.later.session.recentTurns[0]),
    s => s.original.session.recentTurns[1].studentAnswer.confirmedAt = null,
    s => s.later.details[0].sessionId = "original",
    s => s.original.details[1].ordinal = 1,
    s => s.later.details[0].question = { text: "另一场提问" },
    s => s.original.details[1].utterances[0].confirmed = false,
    s => s.later.details[0].utterances[0].role = "role",
    s => s.later.details[0].utterances[0].source = "role_model",
    s => s.later.details[0].utterances[0].confirmedAt = s.original.session.createdAt,
    s => s.original.session.recentTurns[1].studentAnswer.segments = [{ segmentId: "s1", text: "摘要与详情不符" }],
    s => s.later.details[0].utterances[0].text = "替换回答",
    s => s.later.report.criteria[0].evidence[0].segmentId = "missing",
    s => s.later.report.criteria[0].evidence[0].startCp = 2,
    s => s.original.report.criteria[0].evidence[1].quote = "篡改的短引",
    s => s.later.report.criteria[0].evidence.push({ ...s.later.report.criteria[0].evidence[0], utteranceId: "answer-02" }),
  ], 6);
});

test("读取期间切换账号、模式变化、到期或收起后，迟到回执不显示也不触发下一步", async () => {
  for (const [path, limit, change] of [
    ["session", 2, s => s.principal.id = "other"],
    ["report", 4, s => s.local = false],
    ["later-turn-1", 6, s => s.note.expiresAt = new Date(0).toISOString()],
    ["later-turn-1", 6, s => s.controller.abort()],
    ["later-turn-1", 6, s => s.principal = null],
  ]) {
    const state = prepare();
    state.afterRead = current => { if (current === path) change(state); };
    assert.equal(await state.read(), null);
    assert.equal(state.reads.length, limit);
  }
});

test("同题成长对照仍须使用同一评审配置，两个复评版本不可合并", () => {
  const { pairReportRows } = createSourceLoader()("lib/growth-review");
  const { original, later } = behaviorFixture();
  const comparisonGroup = "c01/v1";
  const providerProfileId = "byok-deepseek-json-v1-claims-v1-rev-v1";
  const points = [original, later].map(({ session, report }) => {
    session.scenarioStableKey = report.scenarioStableKey = "c01";
    session.releaseId = report.releaseId = "pack-c01";
    const profile = { providerProfileId, promptVersion: "1.0.0", scorerPolicyVersion: "1.0.0", judgeModelId: "deepseek-flash" };
    report.generatedBy = { judgeProvider: "openai-compatible", ...profile };
    report.comparisonKey = { comparisonGroup, modality: "text", comparable: true, scriptFallbackUsed: false, ...profile };
    return { sessionId: session.sessionId, releaseId: session.releaseId, measuredAt: report.generatedAt,
      overallScore: report.overallScore, dimensionScores: { D6: 75 }, quality: "complete" };
  });
  const run = { seriesId: "one", assessmentMode: "external", scenarioStableKey: "c01", comparisonGroup, points };
  assert.deepEqual(pairReportRows(run, "previous", original, later).rows.map(r => r.code), ["D6.3"]);
  later.report.comparisonKey.providerProfileId = later.report.generatedBy.providerProfileId = "byok-deepseek-json-v1-claims-v1-rev-v2";
  assert.equal(pairReportRows(run, "previous", original, later), null);
});
