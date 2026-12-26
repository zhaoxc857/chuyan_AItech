import assert from "node:assert/strict";
import test from "node:test";
import { createSourceLoader } from "./load-source.mjs";

const load = createSourceLoader();
const {
  buildRetryTargets,
  buildVerifiedEvidence,
  findRetryTarget,
  isOrdinaryReport,
  selectFocusPlan,
  selectKeepableHighlight,
} = load("lib/retry-target.ts");

function makeFixture() {
  const confirmedAt = "2026-12-05T08:00:00Z";
  const createdAt = "2026-12-05T07:59:00Z";
  const report = {
    schemaVersion: "1.0.0",
    sessionId: "s-retry-1",
    reportId: "r-retry-1",
    releaseId: "rel-c01",
    scenarioStableKey: "c01",
    scenarioTitle: "向客户解释项目延期",
    state: "REPORT_READY",
    quality: "complete",
    overallScore: 68.0,
    overallScoreDisplay: "68.0",
    summary: "合成报告",
    notice: "本报告仅描述本次任务中的可观察行为，不推断人格、潜力、健康状态或岗位录用概率。",
    dimensions: [
      { code: "D1", name: "表达结构", status: "observed", score: 85.0, weight: 1, criteria: ["D1.1"], observedCriteria: 1 },
      { code: "D4", name: "方案解决", status: "observed", score: 50.0, weight: 1, criteria: ["D4.2"], observedCriteria: 1 },
    ],
    criteria: [
      {
        code: "D1.1",
        status: "observed",
        level: 4,
        finding: "先说明了交付节点。",
        action: "继续保持结论先行。",
        evidence: [
          { utteranceId: "a0", segmentId: "s1", quote: "周四交付", startCp: 7, endCp: 11 },
        ],
      },
      {
        code: "D4.2",
        status: "observed",
        level: 3,
        finding: "尚未按相同标准比较备选方案。",
        action: "补充两个方案的利弊比较。",
        evidence: [
          { utteranceId: "a1", segmentId: "s1", quote: "先评估成本", startCp: 0, endCp: 5 },
        ],
      },
    ],
    coverage: { observedCriteria: 2, boundCriteria: 2 },
    comparisonKey: { providerProfileId: "plan", scorerPolicyVersion: "1.0.0", scriptFallbackUsed: false },
    generatedBy: { judgeProvider: "chatgpt-plan", judgeModelId: "review-test", providerProfileId: "plan" },
    generatedAt: "2026-12-05T08:05:00Z",
  };

  const turn1 = {
    turnId: "t0",
    ordinal: 1,
    state: "COMPLETE",
    modality: "text",
    roleMode: "model",
    phaseCode: "impact_ack",
    question: { text: "怎么安排交付？" },
    studentAnswer: {
      utteranceId: "a0",
      text: "我来协调。\n📆周四交付。",
      source: "typed",
      confirmedAt,
      segments: [{ segmentId: "s1", text: "我来协调。\n📆周四交付。" }],
    },
    createdAt,
  };
  const turn2 = {
    turnId: "t1",
    ordinal: 2,
    state: "COMPLETE",
    modality: "text",
    roleMode: "model",
    phaseCode: "options_compare",
    question: { text: "工期受什么影响？" },
    studentAnswer: {
      utteranceId: "a1",
      text: "先评估成本。🧭先评估成本，再确定工期。",
      source: "typed",
      confirmedAt,
      segments: [
        { segmentId: "s1", text: "先评估成本。" },
        { segmentId: "s2", text: "🧭先评估成本，再确定工期。" },
      ],
    },
    createdAt,
  };
  const turn3 = {
    turnId: "t2",
    ordinal: 3,
    state: "COMPLETE",
    modality: "text",
    roleMode: "model",
    phaseCode: "next_update",
    question: { text: "还有要补充的吗？" },
    studentAnswer: {
      utteranceId: "a2",
      text: "明天上午同步结果。",
      source: "typed",
      confirmedAt,
      segments: [{ segmentId: "s1", text: "明天上午同步结果。" }],
    },
    createdAt,
  };

  const detailOf = (turn) => {
    let offset = 0;
    const segments = turn.studentAnswer.segments.map((seg) => {
      const startCp = offset;
      offset += [...seg.text].length;
      return { ...seg, startCp, endCp: offset };
    });
    return {
      turnId: turn.turnId,
      sessionId: report.sessionId,
      ordinal: turn.ordinal,
      state: "COMPLETE",
      modality: turn.modality,
      roleMode: turn.roleMode,
      phaseCode: turn.phaseCode,
      question: { text: turn.question.text },
      utterances: [{ ...turn.studentAnswer, segments, role: "student", confirmed: true, createdAt: confirmedAt }],
      createdAt,
    };
  };

  // 刻意乱序存放摘要和详情，验证不按数组下标定位。
  const completed = [turn3, turn1, turn2];
  const details = [detailOf(turn2), detailOf(turn3), detailOf(turn1)];
  const session = {
    sessionId: report.sessionId,
    state: "REPORT_READY",
    scenarioStableKey: report.scenarioStableKey,
    releaseId: report.releaseId,
    report: { available: true, quality: "complete", reportId: report.reportId },
    controlledMode: false,
    studyArm: null,
    timepoint: null,
    formId: null,
  };
  const sources = { session, completed, details, missingTurns: false };
  return { report, sources, turn1, turn2, turn3 };
}

test("乱序摘要与详情、含 emoji 原话与同文不同位置短引能精准生成重答目标并按轮排序", () => {
  const { report, sources, turn1, turn2 } = makeFixture();
  // 第二轮两条相同短引处于同一码点范围（须去重），第三条同文位于另一段不同码点位置（须保留），外加跨第一轮引用（乱序）
  report.criteria[1].evidence = [
    { utteranceId: "a1", segmentId: "s2", quote: "先评估成本", startCp: 1, endCp: 6 },
    { utteranceId: "a1", segmentId: "s1", quote: "先评估成本", startCp: 0, endCp: 5 },
    { utteranceId: "a1", segmentId: "s1", quote: "先评估成本", startCp: 0, endCp: 5 },
    { utteranceId: "a0", segmentId: "s1", quote: "周四交付", startCp: 7, endCp: 11 },
  ];

  assert.equal(isOrdinaryReport(report, sources), true);
  const targets = buildRetryTargets(report, sources);
  const d42Targets = targets.filter((t) => t.criterionCode === "D4.2");
  assert.deepEqual(d42Targets, [
    {
      sessionId: report.sessionId,
      utteranceId: "a0",
      ordinal: 1,
      question: turn1.question.text,
      original: turn1.studentAnswer.text,
      criterionCode: "D4.2",
    },
    {
      sessionId: report.sessionId,
      utteranceId: "a1",
      ordinal: 2,
      question: turn2.question.text,
      original: turn2.studentAnswer.text,
      criterionCode: "D4.2",
    },
  ]);

  const verified = buildVerifiedEvidence(report, sources);
  const d42Rounds = verified.get("D4.2");
  assert.equal(d42Rounds.length, 2);
  assert.deepEqual(
    d42Rounds[0].quotes.map(({ quote, startCp, endCp }) => ({ quote, startCp, endCp })),
    [{ quote: "周四交付", startCp: 7, endCp: 11 }],
  );
  assert.deepEqual(
    d42Rounds[1].quotes.map(({ quote, startCp, endCp }) => ({ quote, startCp, endCp })),
    [
      { quote: "先评估成本", startCp: 0, endCp: 5 },
      { quote: "先评估成本", startCp: 7, endCp: 12 },
    ],
  );
});

test("会话、报告或受控条件不满足时一律不开放重答目标", () => {
  const cases = [
    ["报告非 REPORT_READY", ({ report }) => { report.state = "SCORING"; }],
    ["会话非 REPORT_READY", ({ sources }) => { sources.session.state = "SUBMITTED"; }],
    ["报告未可用", ({ sources }) => { sources.session.report.available = false; }],
    ["报告 ID 不符", ({ sources }) => { sources.session.report.reportId = "other-report"; }],
    ["场次 ID 不符", ({ sources }) => { sources.session.sessionId = "other-session"; }],
    ["发布版本不符", ({ sources }) => { sources.session.releaseId = "other-rel"; }],
    ["题目标识不符", ({ sources }) => { sources.session.scenarioStableKey = "p01"; }],
    ["原文缺失", ({ sources }) => { sources.missingTurns = true; }],
    ["受控模式开启", ({ sources }) => { sources.session.controlledMode = true; }],
    ["受控状态未知", ({ sources }) => { delete sources.session.controlledMode; }],
    ["studyArm 非空", ({ sources }) => { sources.session.studyArm = "intervention"; }],
    ["timepoint 为 T4", ({ sources }) => { sources.session.timepoint = "T4"; }],
    ["timepoint 为 practice", ({ sources }) => { sources.session.timepoint = "practice"; }],
    ["formId 非空", ({ sources }) => { sources.session.formId = "form_a"; }],
  ];
  for (const [label, mutate] of cases) {
    const fixture = makeFixture();
    mutate(fixture);
    assert.equal(isOrdinaryReport(fixture.report, fixture.sources), false, label);
    assert.deepEqual(buildRetryTargets(fixture.report, fixture.sources), [], label);
  }
});

test("摘要详情失配、码点偏差、句段重复、未确认、非公开指标与分歧冲突均拒绝生成对应目标", () => {
  const cases = [
    ["引文多一个码点", ({ report }) => { report.criteria[1].evidence[0].endCp = 6; }],
    ["emoji 后误用 UTF-16 偏移", ({ report }) => {
      report.criteria[1].evidence = [{ utteranceId: "a0", segmentId: "s1", quote: "周四交付", startCp: 8, endCp: 12 }];
    }],
    ["句段编号重复", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      d.utterances[0].segments.push({ ...d.utterances[0].segments[0] });
    }],
    ["摘要与详情句段内容不一致", ({ turn2 }) => {
      turn2.studentAnswer.segments[0].text = "被篡改的句段。";
    }],
    ["详情明确否认确认", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      d.utterances[0].confirmed = false;
    }],
    ["详情缺少全部确认信息", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      delete d.utterances[0].confirmed;
      delete d.utterances[0].confirmedAt;
    }],
    ["摘要缺少确认时间", ({ turn2 }) => {
      turn2.studentAnswer.confirmedAt = "";
    }],
    ["摘要与详情确认时间不一致", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      d.utterances[0].confirmedAt = "2026-12-05T09:00:00Z";
    }],
    ["摘要与详情创建时间不一致", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      d.createdAt = "2026-12-05T09:00:00Z";
    }],
    ["摘要与详情作答方式不一致", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      d.modality = "voice";
    }],
    ["详情缺少作答方式", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      delete d.modality;
    }],
    ["学生来源与摘要不符", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      d.utterances[0].source = "corrected_asr";
    }],
    ["发言角色非 student", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      d.utterances[0].role = "role";
    }],
    ["详情问题与摘要错位", ({ sources }) => {
      const d = sources.details.find((x) => x.turnId === "t1");
      d.question = { text: "其他问题" };
    }],
    ["摘要问题为空", ({ turn2 }) => {
      turn2.question.text = "   ";
    }],
    ["轮号非正整数", ({ turn2, sources }) => {
      turn2.ordinal = 0;
      sources.details.find((x) => x.turnId === "t1").ordinal = 0;
    }],
    ["重复轮号", ({ turn3 }) => {
      turn3.ordinal = 2;
    }],
    ["非公开指标代码", ({ report }) => {
      report.criteria[1].code = "INTERNAL.9";
    }],
    ["原型链键名指标", ({ report }) => {
      report.criteria[1].code = "__proto__";
    }],
    ["等级无效", ({ report }) => {
      report.criteria[1].level = 0;
    }],
    ["指标未观察到", ({ report }) => {
      report.criteria[1].status = "not_observed";
      report.criteria[1].notObservedReason = "no_opportunity";
    }],
    ["评审存在分歧", ({ report }) => {
      report.criteria[1].stability = { samples: 2, primaryLevel: 1, resampleLevel: 4, delta: 3, agreement: "disagreement" };
    }],
    ["三次评分出现 1 级和 5 级极端分歧", ({ report }) => {
      report.criteria[1].stability = { samples: 3, primaryLevel: 5, resampleLevel: 1, adjudicationLevel: 5, delta: 0, agreement: "exact" };
    }],
    ["评语存在原话冲突标记", ({ report }) => {
      report.criteria[1].note = "评审与原话不符。已忽略。";
    }],
    ["评语引号未在引文中出现", ({ report }) => {
      report.criteria[1].finding = "承诺‘明天全量交付’与题设冲突。";
    }],
  ];

  for (const [label, mutate] of cases) {
    const fixture = makeFixture();
    mutate(fixture);
    const d42 = buildRetryTargets(fixture.report, fixture.sources).filter(
      (t) => t.criterionCode === fixture.report.criteria[1].code,
    );
    assert.deepEqual(d42, [], label);
  }
});

test("详情仅保留布尔确认或仅保留匹配确认时间时仍兼容通过", () => {
  for (const mode of ["boolean", "timestamp"]) {
    const { report, sources } = makeFixture();
    const u = sources.details.find((d) => d.turnId === "t1").utterances[0];
    if (mode === "boolean") delete u.confirmedAt;
    else delete u.confirmed;
    const targets = buildRetryTargets(report, sources).filter((t) => t.criterionCode === "D4.2");
    assert.equal(targets.length, 1, mode);
    assert.equal(targets[0].ordinal, 2, mode);
  }
});

test("跨轮引用不全时拒绝对该指标开放重答或整场归因，但保留其他有效指标", () => {
  const { report, sources } = makeFixture();
  // D4.2 跨第一、二轮，其中第一轮合法、第二轮码点错位
  report.criteria[1].evidence = [
    { utteranceId: "a0", segmentId: "s1", quote: "周四交付", startCp: 7, endCp: 11 },
    { utteranceId: "a1", segmentId: "s1", quote: "先评估成本", startCp: 1, endCp: 5 },
  ];
  const targets = buildRetryTargets(report, sources);
  assert.deepEqual(targets.filter((t) => t.criterionCode === "D4.2"), []);
  assert.equal(targets.filter((t) => t.criterionCode === "D1.1").length, 1);

  const keepable = selectKeepableHighlight(report, sources, "D4.2");
  assert.ok(keepable);
  assert.equal(keepable.code, "D1.1");
  assert.equal(keepable.name, "先给结论");
  assert.deepEqual(keepable.ordinals, [1]);
  assert.equal(keepable.quotes[0].quote, "周四交付");
});

test("重点排序优先有匹配推荐且有真实核验引文的弱项，可保留项不凑好评", () => {
  const { report, sources } = makeFixture();
  report.dimensions.push({
    code: "D2", name: "理解需求", status: "observed", score: 40.0, weight: 1, criteria: ["D2.2"], observedCriteria: 1,
  });
  // D2.2 分数更低但引文未通过核验；D4.2 有真实引文且匹配推荐
  report.criteria.push({
    code: "D2.2", status: "observed", level: 2, finding: "未确认期限。", action: "问清截止时间。",
    evidence: [{ utteranceId: "a1", segmentId: "s1", quote: "不存在的短引", startCp: 0, endCp: 6 }],
  });
  const progress = {
    recommendations: [
      { dimensionCode: "D2", criterionCode: "D2.2", reason: "low", scenarioStableKeys: ["p02"], status: "available" },
      { dimensionCode: "D4", criterionCode: "D4.2", reason: "low", scenarioStableKeys: ["p04"], status: "available" },
    ],
  };
  const plan = selectFocusPlan(report, progress, sources);
  assert.equal(plan.focusCriterion?.code, "D4.2");
  assert.equal(plan.targetKey, "p04");
  assert.equal(plan.focusTargets.length, 1);
  assert.equal(plan.focusTargets[0].ordinal, 2);

  // 把唯一的正向指标 D1.1 降到 3 级后，不凑好评
  report.criteria[0].level = 3;
  assert.equal(selectKeepableHighlight(report, sources, "D4.2"), null);
});

test("只允许明确同一题目、同一轮次且无矛盾的学生发言进入重答", () => {
  for (const [label, mutate] of [
    ["题面相同但探针不同", (turn, detail) => { turn.question.probeKey = "x"; detail.question.probeKey = "y"; }],
    ["另有一条学生原答", (_, detail) => detail.utterances.push({ ...detail.utterances[0], utteranceId: "other" })],
    ["两侧都缺作答方式", (turn, detail) => { delete turn.modality; delete detail.modality; }],
    ["跨阶段错配", (turn, detail) => { detail.phaseCode = turn.phaseCode + "-other"; }],
  ]) {
    const { report, sources, turn2 } = makeFixture();
    mutate(turn2, sources.details[0]);
    assert.deepEqual(buildRetryTargets(report, sources).map(t => t.criterionCode), ["D1.1"], label);
  }
});

test("维度都未形成可排序分数时，先练已核验且等级更低的行为", () => {
  const { report, sources } = makeFixture();
  report.dimensions.forEach(d => { d.score = null; d.status = "not_observed"; });
  report.criteria[0].level = 3;
  report.criteria[1].level = 2;
  assert.equal(selectFocusPlan(report, null, sources).focusCriterion.code, "D4.2");
});

test("findRetryTarget 严格按场次、发言与指标重新核对目标，失效后返回 null", () => {
  const { report, sources } = makeFixture();
  const targets = buildRetryTargets(report, sources);
  const found = findRetryTarget(targets, { sessionId: report.sessionId, utteranceId: "a1", criterionCode: "D4.2" });
  assert.equal(found?.ordinal, 2);
  assert.equal(findRetryTarget(targets, { sessionId: "other", utteranceId: "a1", criterionCode: "D4.2" }), null);
  assert.equal(findRetryTarget(targets, { sessionId: report.sessionId, utteranceId: "a2", criterionCode: "D4.2" }), null);
  assert.equal(findRetryTarget([], { sessionId: report.sessionId, utteranceId: "a1", criterionCode: "D4.2" }), null);
});
