import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import {createSourceLoader} from "./load-source.mjs";
const { comparableRuns, compareRuns, recentPage, groupExclusions } = createSourceLoader()("lib/growth-insights.ts");

test("成长明细按时间从最新一页回溯，万条记录均可到达且不重叠", () => {
  const history = Array.from({length: 10000}, (_, index) => index);
  const newest = recentPage(history, 0);
  assert.deepEqual(newest.rows, history.slice(-12));
  assert.deepEqual(recentPage(history, 9000).rows, [0, 1, 2, 3]);
  assert.equal(newest.pages, 834);
  const pages = Array.from({length:newest.pages}, (_, i) => recentPage(history, i).rows);
  assert.deepEqual(pages.reverse().flat(), history);
  assert.deepEqual(recentPage([], 0).rows, []);
  assert.equal(recentPage([1], 23).index, 0);
});

test("一份报告的多个不可比原因同页显示，按练习时间排序", () => {
  const reasons = ["b", "c", "a", "c"].map((sessionId, i) => ({
    sessionId, measuredAt: sessionId === "b" ? "" : sessionId === "a" ? "2026-02-10" : "2026-01-12", reason: i,
  }));
  assert.deepEqual(groupExclusions(reasons).map(group => group.map(r => r.reason)), [[0], [1, 3], [2]]);
});

const at = (day, score, extra={})=>({sessionId:"sid-"+day, measuredAt:"2026-12-"+day+"T10:00:00+08:00", releaseId:"a",
  quality:"complete",overallScore:score,dimensionScores:{D1:score,D2:0,D4:null},...extra});
const group = (seriesId, points, assessmentMode="external")=>({seriesId, assessmentMode, scenarioStableKey:"p03",comparisonGroup:"同一组名",points});

test("只在同一真实比较组内按时间比较，不合并同名组或混入模拟分",()=>{
  const points=[at("13",78.3),at("10",68.6),at("12",80)];
  const series=[group("other",[at("16",70)]),group("eligible",points),
    group("demo",[at("18",1),at("19",98)],"simulated"),group("unknown",[at("20",2),at("21",20)],null)];
  const valid=comparableRuns({series,incomparable:[]});
  assert.deepEqual(valid.map(g=>g.seriesId),["eligible"]);
  assert.equal(points[0].sessionId,"sid-13");
  const recent=compareRuns(valid[0],"previous");
  assert.equal(recent.before.sessionId,"sid-12");
  assert.equal(recent.delta,-1.7);
  assert.equal(compareRuns(valid[0],"first").delta,9.7);
  assert.deepEqual(recent.dimensions.map(d=>[d.code,d.delta]),[["D1",-1.7],["D2",0]]);
});

test("不可比、未完成、缺分、重复、非法时间与跨版本不能拼成趋势",()=>{
  const broken=[at("10",40),at("11",null),at("12",50,{quality:"partial"}),at("13",90),at("14",30,{measuredAt:"?"}),at("15",101)];
  const series=[group("invalid",broken),group("repeat",[at("22",11),at("22",22)]),group("version",[at("23",44),at("24",44,{releaseId:"b"})])];
  assert.deepEqual(comparableRuns({series,incomparable:[{sessionId:"sid-13"}]}),[]);
});

test("只显示两次都有的维度，零分、负数变化和小数精度保持原意",()=>{
  const series=[group("zz",[at("10",0),at("15",50,{dimensionScores:{D2:10,D4:8,D1:0,D6:null}})])];
  const comparison=compareRuns(comparableRuns({series})[0],"previous");
  assert.equal(comparison.delta,50);
  assert.deepEqual(comparison.dimensions.map(d=>d.code),["D1","D2"]);
});

function demoHistory() {
  const fixture = name => JSON.parse(readFileSync(new URL("../../../../contracts/fixtures/" + name, import.meta.url), "utf8"));
  const pack = fixture("c01-release-pack.json");
  const load = createSourceLoader({ mocks: {
    "../../../../../contracts/fixtures/c01-release-pack.json": pack,
    "../../../../../contracts/fixtures/report-receipt-sample.json": fixture("report-receipt-sample.json"),
  } });
  const db = load("lib/mock/db.ts");
  const { buildProgress } = load("lib/mock/handlers.ts");
  db.resetState();
  const add = (day, level, modality = "text") => {
    const session = db.createSession("demo", modality);
    session.turns.push({
      state: "COMPLETE", roleMode: "model", phaseCode: pack.content.scenario.endRules.terminalPhase, question: {},
      utterances: [{ role: "student", utteranceId: "answer", segments: [{ segmentId: "s", text: "我先核对。" }] }],
    });
    session.state = "REPORT_READY";
    const report = session.report = db.buildReport(session);
    assert.equal(report.quality, "complete");
    report.generatedAt = at(String(day).padStart(2, "0"), 0).measuredAt;
    // 只在 D2 制造差异，保留演示数据库真实的比较键和来源信息。
    for (const dim of report.dimensions) dim.score = dim.code === "D2" ? 25 * (level - 1) : 100;
    for (const item of report.criteria) {
      if (item.status === "observed") item.level = item.code === "D2.2" ? level : 5;
    }
    return session;
  };
  return { add, progress: (id, reportOnly) => buildProgress("demo", id, reportOnly) };
}

test("单份报告只收到本次数据，仍可按原接口查历史", () => {
  const { add, progress } = demoHistory();
  const weak = add(1, 2);
  add(2, 5);
  const partial = add(3, 3);
  partial.report.quality = "partial";
  const previous = progress(weak.sessionId);
  const single = progress(weak.sessionId, true);
  assert.equal(previous.series[0].points.length, 2);
  assert.deepEqual(single.series[0].points, [previous.series[0].points[0]]);
  assert.deepEqual(single.recommendations, previous.recommendations);
  assert.deepEqual(single.incomparable, []);
  assert.deepEqual(progress(partial.sessionId, true).series, []);
  assert.deepEqual(progress(partial.sessionId, true).incomparable, previous.incomparable);
  assert.throws(() => progress(undefined, true), /sessionId/);
});

test("模拟推荐排除未完成、脚本回退和不可比报告，指定无效会话不会借用历史弱项", () => {
  const { add, progress } = demoHistory();
  const partial = add(10, 1);
  partial.report.quality = "partial";
  const fallback = add(11, 1);
  fallback.turns[0].roleMode = "script_fallback";
  const flagged = add(12, 1);
  flagged.report.comparisonKey.scriptFallbackUsed = true;
  const excluded = add(13, 1);
  excluded.report.comparisonKey.comparable = false;
  const hidden = add(14, 1);
  hidden.principalId = "other";
  const deleted = add(15, 1);
  deleted.state = "DELETING";
  assert.deepEqual(progress().series, []);
  assert.deepEqual(progress().recommendations.map(r => r.status), ["need_measurement"]);
  const valid = add(9, 2);
  for (const item of [partial, fallback, flagged, excluded, hidden, deleted]) {
    assert.deepEqual(progress(item.sessionId).recommendations, []);
  }
  assert.match(progress().recommendations[0].reason, /25\.0\/100.*D2\.2.*2\.0/);
  assert.deepEqual(progress().series[0].points.map(p => p.sessionId), [valid.sessionId]);
});

test("模拟推荐不采信外部、冲突或缺失的来源，旧演示配置缺 judgeProvider 时仍可用", () => {
  const { add, progress } = demoHistory();
  const valid = add(10, 2);
  assert.equal(valid.report.generatedBy.judgeProvider, undefined);
  const foreign = add(11, 1);
  const conflict = add(12, 1);
  const missing = add(13, 1);
  const ambiguous = add(14, 1);
  const different = add(15, 1);
  for (const obj of [foreign.report.generatedBy, foreign.report.comparisonKey]) {
    obj.providerProfileId = "http-openai-compatible-ref-v4";
    obj.judgeModelId = "qwen3.5:4b";
  }
  foreign.report.generatedBy.judgeProvider = "openai-compatible";
  conflict.report.generatedBy.judgeProvider = "chatgpt-plan";
  delete missing.report.generatedBy;
  ambiguous.report.generatedBy.judgeModelId = ambiguous.report.comparisonKey.judgeModelId = "unverified";
  different.report.comparisonKey.scorerPolicyVersion = "2.0.0";
  const result = progress();
  assert.equal(result.baseline, null);
  assert.deepEqual(result.series.map(g => [g.assessmentMode, g.points.length]), [["simulated", 1]]);
  assert.deepEqual(result.incomparable.map(r => r.reason), Array(5).fill("different_provider_profile"));
  for (const item of [foreign, conflict, missing, ambiguous, different]) {
    assert.deepEqual(progress(item.sessionId).recommendations, []);
  }
  assert.deepEqual(result.recommendations.map(r => r.criterionCode), ["D2.2"]);
});

test("模拟推荐以报告时间选最新合格组，不跨模型和模态平均，单次报告只看本场", () => {
  const { add, progress } = demoHistory();
  const latest = add(16, 4);
  latest.report.generatedBy.judgeProvider = "mock";
  const previous = add(12, 2);
  previous.report.comparisonKey = Object.fromEntries(Object.entries(previous.report.comparisonKey).reverse());
  const old = add(15, 1);
  old.report.comparisonKey.judgeModelId = old.report.generatedBy.judgeModelId = "mock-judge-old";
  add(14, 1, "voice");
  const result = progress();
  assert.equal(result.series.length, 3);
  assert.deepEqual(result.recommendations.map(r => r.criterionCode), ["D2.2"]);
  assert.equal(result.recommendations[0].reason, "C01 同组 2 次平均维度分 50.0/100，指标 D2.2 为 3.0 级。");
  assert.deepEqual(result.recommendations[0].scenarioStableKeys, ["c01"]);
  assert.deepEqual(progress(latest.sessionId).recommendations, []);
  assert.match(progress(old.sessionId).recommendations[0].reason, /本次.*0\.0\/100.*D2\.2.*1\.0/);
});

test("模拟推荐每维只选最弱的已观察指标，缺分维度不参与，强项不退回旧配置", () => {
  const { add, progress } = demoHistory();
  add(10, 1);
  const current = add(11, 5);
  current.report.generatedBy.providerProfileId = current.report.comparisonKey.providerProfileId = "mock-poc-02";
  assert.deepEqual(progress().recommendations, []);
  current.report.dimensions.find(d => d.code === "D1").score = 37.5;
  current.report.criteria.find(c => c.code === "D1.1").level = 3;
  current.report.criteria.find(c => c.code === "D1.2").level = 2;
  current.report.dimensions.find(d => d.code === "D2").score = null;
  current.report.criteria.find(c => c.code === "D2.2").level = 1;
  current.report.dimensions.find(d => d.code === "D1").criteria.push("D1.3");
  current.report.criteria.push({ code: "D1.3", level: 1, status: "observed" });
  assert.deepEqual(progress().recommendations.map(r => r.criterionCode), ["D1.2"]);
});

function comparisonCase() {
  const reportSide = (day, level) => {
    const point = at(day, (level - 1) * 25);
    const {sessionId, measuredAt, overallScore, releaseId} = point;
    const reportId = "report-" + day;
    const key = {
      comparisonGroup:"同一组名", providerProfileId:"chatgpt-plan-claims-v1", judgeModelId:"approved-test",
      language:"zh-CN", modality:"text", inputContract:"text_only", rubricVersion:1, promptVersion:"1.0.0",
      equivalenceCalibrationVersion:"0.1.0", scorerPolicyVersion:"1.0.0", scriptFallbackUsed:false, comparable:true,
    };
    const answer = {utteranceId:"answer-01", confirmedAt:measuredAt, text:"🙂核对。核对。", source:"typed",
      segments:[{segmentId:"s1",text:"🙂核对。"},{segmentId:"s2",text:"核对。"}]};
    const reply = {utteranceId:"role-01", text:"请说明第"+day+"天的依据。", source:"role_model"};
    const question = {text:"你会怎么做？"};
    const turn = {state:"COMPLETE", ordinal:1, turnId:"turn-"+day, roleMode:"model", modality:"text",
      actorSource:"chatgpt-plan", actorModelId:"approved-test", studentAnswer:answer, roleReply:reply, question};
    const session = {sessionId, releaseId, state:"REPORT_READY", controlledMode:false, modality:"text",
      scenarioStableKey:"p03", recentTurns:[turn], report:{available:true, quality:"complete", reportId}};
    const detail = {sessionId, turnId:turn.turnId, ordinal:1, state:"COMPLETE", roleMode:"model", question, modality:"text",
      utterances:[{...answer, role:"student", confirmed:true,
        segments:answer.segments.map((s,i)=>({...s,startCp:i?4:0,endCp:i?7:4}))},{...reply,role:"role"}]};
    const evidence = [{utteranceId:"answer-01",segmentId:"s2",quote:"核对", startCp:0, endCp:2}];
    const report = {sessionId, reportId, releaseId, scenarioStableKey:"p03", overallScore, state:"REPORT_READY",
      generatedAt:measuredAt, quality:"complete", comparisonKey:key, coverage:{completedTurns:1},
      generatedBy:{judgeProvider:"chatgpt-plan", judgeModelId:key.judgeModelId, providerProfileId:key.providerProfileId,
        scorerPolicyVersion:key.scorerPolicyVersion, promptVersion:key.promptVersion},
      dimensions:[{code:"D1",status:"observed",score:overallScore,criteria:["D1.1","D1.2"]}],
      criteria:[{code:"D1.1",status:"observed",level,evidence,finding:"报告原评语"+day},
        {code:"D1.2",status:"not_observed",notObservedReason:"rater_disagreement"}]};
    return {point,report,session,detail};
  };
  const a=reportSide("10",1), b=reportSide("11",4);
  const run=group("same-series",[a.point,b.point]);
  return {a,b,run};
}

test("同一指标按编号配对，保留零分，跳过单边未定级和未绑定项",()=>{
  const {pairReportRows}=createSourceLoader()("lib/growth-review.ts");
  const {run,a,b}=comparisonCase();
  b.report.criteria.reverse();
  b.report.criteria.push({...b.report.criteria[1],code:"D1.3"});
  const result=pairReportRows(run,"previous",a,b);
  assert.deepEqual(result.rows.map(r=>[r.code,r.before.level,r.latest.level]),[["D1.1",1,4]]);
  assert.deepEqual(result.unavailable,["D1.2"]);
  b.report.criteria[1].level=0;
  assert.deepEqual(pairReportRows(run,"previous",a,b).rows,[]);
  b.report.criteria[1].level=3;
  b.report.criteria.push({...b.report.criteria[1]});
  assert.deepEqual(pairReportRows(run,"previous",a,b).rows,[]);
});

test("两次原话不能跨账号记录、任务、版本、评审口径、类型或受控练习拼接",()=>{
  const {pairReportRows}=createSourceLoader()("lib/growth-review.ts");
  for (const change of [
    ({run})=>run.assessmentMode="simulated",
    ({run})=>run.scenarioStableKey="p04",
    ({a,b})=>a.report.sessionId=b.session.sessionId,
    ({a})=>a.session.report.reportId="other",
    ({a})=>a.session.controlledMode=true,
    ({a})=>delete a.session.controlledMode,
    ({a})=>a.report.quality="partial",
    ({a})=>a.report.generatedAt="2026-12-10T10:00:00Z",
    ({b})=>b.report.overallScore=99,
    ({b})=>b.report.releaseId="unrelated",
    ({b})=>b.session.modality="voice",
    ({b})=>b.report.comparisonKey.promptVersion="1.0.1",
    ({b})=>b.report.comparisonKey.comparable=false,
    ({b})=>b.report.comparisonKey.scriptFallbackUsed=true,
    ({b})=>b.report.generatedBy.judgeProvider="mock",
    ({b})=>b.report.generatedBy.judgeModelId="other",
    ({a})=>a.session.recentTurns[0].actorSource="script_fallback",
    ({a})=>a.session.recentTurns[0].roleReply.source="role_script_fallback",
    ({a})=>a.session.recentTurns.push(a.session.recentTurns[0]),
  ]){
    const fixture=comparisonCase();
    change(fixture);
    assert.equal(pairReportRows(fixture.run,"previous",fixture.a,fixture.b),null, String(change));
  }
});

test("对照按场次、轮次、句段和码点定位原话，同一轮多条引文只读一次",async()=>{
  const {readQuotedRounds}=createSourceLoader()("lib/growth-review.ts");
  for(const side of [comparisonCase().a,comparisonCase().b]){
    const reads=[];
    const criterion=side.report.criteria[0];
    criterion.evidence.push({...criterion.evidence[0],segmentId:"s1",startCp:1,endCp:3});
    const verified=await readQuotedRounds(side,criterion,async(s,t)=>{reads.push([s,t]);return side.detail;});
    assert.deepEqual(reads,[[side.session.sessionId,side.detail.turnId]]);
    assert.deepEqual(verified[0].quotes.map(e=>[e.quote,e.startCp,e.endCp]),[["核对",1,3],["核对",4,6]]);
    assert.equal(verified[0].turn.roleReply.text,side.detail.utterances[1].text);
  }
});

test("跨轮引文有一处不符、来源不明或角色文本串轮时，整项不展示对照",async()=>{
  const {readQuotedRounds}=createSourceLoader()("lib/growth-review.ts");
  for(const change of [
    a=>a.detail.sessionId="another",
    a=>a.detail.turnId="unrelated",
    a=>a.detail.ordinal=2,
    a=>a.detail.utterances[0].confirmed=false,
    a=>a.detail.utterances[0].text="不同的原文",
    a=>a.detail.utterances[0].segments[1].startCp=3,
    a=>a.detail.utterances[1].text="其他会话的回应",
    a=>a.detail.utterances.push(a.detail.utterances[0]),
    a=>a.report.criteria[0].evidence.push({...a.report.criteria[0].evidence[0],utteranceId:"answer-02"}),
    a=>a.report.criteria[0].evidence.push({...a.report.criteria[0].evidence[0],quote:"错引"}),
    a=>a.session.recentTurns[0].studentAnswer.confirmedAt=null,
    a=>a.session.recentTurns.push({...a.session.recentTurns[0],turnId:"different"}),
  ]){
    const {a}=comparisonCase();
    change(a);
    assert.equal(await readQuotedRounds(a,a.report.criteria[0],async()=>a.detail),null,String(change));
  }
});
