/** 两场练习都有 answer-01，原题笔记只绑定第二轮。 */
export function behaviorFixture() {
  const note = {
    planned: true, sessionId: "original", scenarioStableKey: "c01", utteranceId: "answer-02", criterionCode: "D6.3",
    nextScenarioKey: "p04", comparisonSessionId: "later", comparisonScenarioKey: "p04",
    draft: "private-local-draft", createdAt: "2026-01-02T12:00:00Z", updatedAt: "2026-01-02T12:00:00Z",
    expiresAt: new Date(Date.now() + 86400000).toISOString(),
  };
  function side(sessionId, scenarioStableKey, scenarioTitle, day, quotes) {
    const date = "2026-01-0" + day;
    const base = { sessionId, scenarioStableKey, scenarioTitle, releaseId: "pack-" + scenarioStableKey,
      state: "REPORT_READY", quality: "complete" };
    const reportId = "report-" + sessionId;
    const generatedAt = date + "T12:15:00Z";
    const evidence = [], details = [];
    const recentTurns = quotes.map((quote, i) => {
      const utteranceId = "answer-0" + (i + 1), turnId = sessionId + "-turn-" + (i + 1);
      const identity = { turnId, ordinal: i + 1, state: "COMPLETE", modality: "text", roleMode: "model",
        question: { text: scenarioTitle + "，你会怎么做？" } };
      const segment = { segmentId: "s1", text: "💬" + quote + "。" };
      const studentAnswer = { utteranceId, text: segment.text, confirmedAt: date + "T12:10:00Z",
        source: "typed", segments: [segment] };
      evidence.push({ utteranceId, segmentId: segment.segmentId, quote, startCp: 1, endCp: 1 + Array.from(quote).length });
      details.push({ ...identity, sessionId, utterances: [{ ...studentAnswer, confirmed: true, role: "student" }] });
      return { ...identity, studentAnswer };
    });
    const session = { ...base, principalKind: "account", controlledMode: false, createdAt: date + "T12:00:00Z",
      modality: "text", recentTurns, report: { reportId, available: true, quality: "complete" } };
    const report = { ...base, reportId, generatedAt, overallScore: 73.4, generatedBy: { judgeProvider: day === 1 ? "mock" : "chatgpt-plan" },
      dimensions: [{ code: "D6", status: "observed", score: 75, criteria: ["D6.3"] }],
      criteria: [{ code: note.criterionCode, level: 4, status: "observed", evidence,
        finding: "不应显示的整场结论", action: "不应带入的评级建议", stability: { delta: 2 } }],
      coverage: { completedTurns: recentTurns.length },
    };
    return { session, report, details };
  }
  const original = side("original", "c01", "客户催进度", 1, ["未选中的第一轮", "我稍后跟进"]);
  const later = side("later", "p04", "新人进度出现风险", 3, ["我会核对验收单，明早同步"]);
  return { note, original, later };
}
