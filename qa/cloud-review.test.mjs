import { test } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { randomUUID } from 'node:crypto';
import q from './cloud-review.js';
import {sample} from './cloud-review.samples.mjs';

const answers = {connection:'ok', reply:'ok', quote:'ok', distinction:'ok', advice:'ok'};
function record(a=sample('A'),b=sample('B'),purpose='trial',marks=answers) {
  return q.entry({id:randomUUID(),task:'c03',purpose,answers:marks,
    A:a&&q.analyze(a,'c03','A'),B:b&&q.analyze(b,'c03','B')});
}
function count(...items) {return q.summarize(items).eligible;}
test('三个日常题逐项对应发布清单，范文都是两句并且只改变第二句',()=>{
 const catalog=JSON.parse(fs.readFileSync(new URL('../content/catalog.json',import.meta.url)));
 assert.deepEqual(Object.keys(q.tasks).sort(),['c03','i03','p04']);
 for (const [key,t] of Object.entries(q.tasks)){
   const item=catalog.packs.find(i=>i.stableKey===key);
   assert.match(item.note,/日常与专项训练题/);
   const file=new URL('../content/'+item.path,import.meta.url);
   const release=JSON.parse(fs.readFileSync(file));
   const dims=JSON.parse(fs.readFileSync(new URL(release.parts.rubric,file))).dimensions;
   assert.deepEqual(t.codes,dims.flatMap(d=>d.behaviors.filter(x=>x.bound).map(x=>x.code)));
   assert.ok(dims.every(d=>d.comparisonGroup===t.group));
   for (const d of dims) assert.equal(q.dimensions[d.code],d.name);
   assert.equal(t.variants.A[0],t.variants.B[0]);
   assert.notEqual(t.variants.A[1],t.variants.B[1]);
   for(const sentences of Object.values(t.variants))for(const text of sentences)assert.match(text,/^[^。！？!?\n]+。$/u);
 }
});
test('DeepSeek 与套餐来自冻结配置，只认同一对中的两份不同报告，演练不计试用',()=>{
 for(const service of ['chatgpt','deepseek']){
   const a=sample('A',service), b=sample('B',service), x=record(a,b);
   assert.equal(x.A.route,service); assert.equal(x.pair,'same');
   assert.equal(count(x),1);assert.equal(count(record(a,null),record(null,b)),0);
   assert.equal(count(record(a,b,'rehearsal')),0);
   assert.equal(count(record(a,b,'trial',{...answers,connection:'unknown'})),0);
   assert.equal(count(record(a,b,'trial',{...answers,reply:'untested'})),0);
   assert.equal(x.releaseAuthorized,false);
   for(const k of ['sessionId','reportId'])assert.throws(()=>record(a,{...b,[k]:a[k]}));
   const serialized=JSON.stringify(x);
   for(const privateValue of [a.reportId,b.sessionId,a.generatedBy.judgeModelId,'私有','answer-01',a.generatedAt,a.criteria[0].evidence[0].quote]){
     assert.equal(serialized.includes(privateValue),false);
   }
 }
});
test('新旧云评审来源可读，但跨协议不能配对',()=>{
 for(const service of ['chatgpt','deepseek']){
   const a=sample('A',service), b=sample('B',service);
   for(const item of [b,a]){
     item.generatedBy.providerProfileId += '-rev-v1';
     item.comparisonKey.providerProfileId = item.generatedBy.providerProfileId;
     const result=record(a,b);
     assert.equal(result.B.route,service);
     assert.equal(count(result),item===b?0:1);
   }
   for (const item of [b,a]) {
     item.generatedBy.providerProfileId = item.generatedBy.providerProfileId.replace('-rev-v1','-rev-v2');
     item.comparisonKey.providerProfileId = item.generatedBy.providerProfileId;
     const result=record(a,b);
     assert.equal(result.B.route,service);
     assert.equal(count(result),item===b?0:1);
   }
 }
});
test('同型号网关、模拟、混合来源和预设话术都不能算作目标云端路径',()=>{
 for(const kind of ['gateway','mock','mixed','fallback','other_actor','other_judge','old','unknown']){
   const a=sample('A'),b=sample('B'),g=b.generatedBy,k=b.comparisonKey;
   if(kind==='gateway')k.providerProfileId=g.providerProfileId='byok-openai-compatible';
   if(kind==='mock'){g.judgeProvider='mock';g.actorProvider='mock';k.providerProfileId=g.providerProfileId='mock-poc-01';}
   if(kind==='mixed')g.actorProvider='mixed';
   if(kind==='fallback')k.scriptFallbackUsed=true;
   if(kind==='other_actor')g.actorModelId='else-model';
   if(kind==='other_judge')g.judgeModelId=k.judgeModelId='different';
   if(kind==='old')g.providerProfileId=k.providerProfileId='byok-openai-compatible-deepseek-json-v1';
   if(kind==='unknown')g.actorModelId='unknown';
   const entry=record(a,b);
   assert.equal(count(entry),0,kind);assert.notEqual(entry.B.route,'deepseek');
 }
});
test('DeepSeek 角色与评审须分别有记录，同型号兼容服务、缺失和混用均不计入',()=>{
 for(const [name,expected] of [['other-compatible','mixed'],['mixed','mixed'],[undefined,'unknown']]){
   const a=sample('A'), b=sample('B');
   for(const r of [a,b]){
     if(name) r.generatedBy.actorService=name;
     else delete r.generatedBy.actorService;
   }
   const x=record(a,b);
   assert.equal(x.A.route,expected); assert.equal(count(x),0);
 }
 const a=sample('A'), b=sample('B');
 b.generatedBy.actorService='other-compatible';
 assert.equal(record(a,b).pair,'changed');
 const c=sample('A','chatgpt'); c.generatedBy.actorService='deepseek';
 assert.notEqual(record(c,null).A.route,'chatgpt');
});
test('服务、型号或评审配置变化必须保留记录并退出同组统计',()=>{
 const a=sample('A'),b=sample('B');
 for(const change of [
   b=>b.generatedBy.actorModelId='deepseek-v4-flash',
   b=>b.generatedBy.judgeModelId=b.comparisonKey.judgeModelId='deepseek-flash',
   b=>b.generatedBy.promptVersion=b.comparisonKey.promptVersion='1.0.1',
   b=>b.comparisonKey.equivalenceCalibrationVersion='0.1.1',
 ]){
   const other=structuredClone(b);change(other);const x=record(a,other);
   assert.equal(x.pair,'changed');assert.equal(count(x),0);
 }
 const c=sample('B','chatgpt'); assert.equal(count(record(a,c)),0);
 const d=sample('A','chatgpt');d.generatedBy.actorModelId='gpt-5.2';
 assert.notEqual(record(d,c).A.route,'chatgpt');
});
test('错稿、共用句、无首轮引文、错位及篡改均不会通过，部分报告与零分区分',()=>{
 const a=sample('A'),b=sample('B');
 assert.equal(record(b,a).A.link,'opposite');assert.equal(count(record(b,a)),0);
 for(const [key,status] of [['s1','common'],['s2','mismatch'],['s3','absent']]){
   const c=structuredClone(a);
   for(const r of c.criteria){
    const e=r.evidence[0];
    if(key==='s1'){e.segmentId='s1';e.quote=q.tasks.c03.variants.A[0];e.endCp=Array.from(e.quote).length;}
    if(key==='s2'){e.startCp++;e.endCp++;}
    if(key==='s3')e.utteranceId='answer-02';
   }
   const entry=record(c,b);assert.equal(entry.A.link,status);assert.equal(count(entry),0);
 }
 a.overallScore=0;assert.equal(count(record(a,b)),1);
 a.overallScore=null;a.quality='partial';a.comparisonKey.comparable=false;
 a.criteria[0]={code:a.criteria[0].code,status:'not_observed'};a.coverage.observedCriteria--;a.coverage.notObservedCriteria++;
 assert.equal(count(record(a,b)),0);
 a.quality='insufficient';a.criteria=a.criteria.map(r=>({code:r.code,status:'not_observed'}));
 a.coverage.notObservedCriteria=a.coverage.boundCriteria;a.coverage.observedCriteria=0;
 const x=record(a,b);assert.equal(x.A.link,'absent');assert.equal(count(x),0);
});
test('只有相同的词、位置不同不等于指出了事实差异',()=>{
  const a=sample('A'),b=sample('B');
  for(const x of [a,b])for(const row of x.criteria){
    const e=row.evidence[0];
    e.quote='签字。';e.startCp=e.endCp-3;
  }
  const r=record(a,b);
  assert.equal(r.A.link,'common');assert.equal(r.B.link,'common');assert.equal(count(r),0);
});
test('保留负面观察但不把相同模型名或不同轮数当成相同使用路径',()=>{
  const a=sample('A'),b=sample('B');b.coverage.completedTurns=3;
  assert.equal(record(a,b).pair,'changed');
  const x=record(a,null,'trial',{...answers,connection:'issue'});
  const summary=q.summarize([x]);assert.equal(summary.all.connection.issue,1);
  assert.equal(summary.eligible,0);assert.equal(summary.problems,1);
  assert.equal(q.summarize([{...x,A:undefined}]).invalid,1);
  assert.equal(q.summarize([{...x,answers:{...x.answers,reply:42}}]).invalid,1);
});
test('未观察到的指标不能附带证据或等级，标记完整但整维缺失不能进入比较',()=>{
  const a=sample('A'),b=sample('B');
  for(const row of a.criteria.filter(r=>r.code.startsWith('D1.'))){
    row.status="not_observed";delete row.evidence;delete row.level;
    a.coverage.observedCriteria--;a.coverage.notObservedCriteria++;
  }
  assert.throws(()=>record(a,b));
  a.quality='partial';a.overallScore=null;a.comparisonKey.comparable=false;
  assert.equal(count(record(a,b)),0);a.criteria[0].level=0;assert.throws(()=>record(a,b));
});
test('拒收未脱敏、错题、缺字段和数据不一致的报告',()=>{
 for(const change of [a=>delete a.export,a=>a.export.deidentified=false,a=>a.snapshotId='xx',a=>a.releaseId='xx',
 a=>a.scenarioStableKey='i03',a=>a.comparisonKey.comparisonGroup='other',a=>delete a.comparisonKey.scriptFallbackUsed,
 a=>a.comparisonKey.judgeModelId='other',a=>a.coverage.observedCriteria--,a=>a.coverage.completedTurns=0,
 a=>a.criteria[0].evidence[0].endCp++,a=>a.criteria[1]=a.criteria[0],a=>a.criteria[0].evidence=[],a=>a.overallScore=null,
 a=>a.criteria[0].evidence[0].utteranceId='answer-08',a=>a.reportId='x']){
  const a=sample('A');change(a);assert.throws(()=>q.analyze(a,'c03','A'));
 }
 assert.throws(()=>q.parse('{"checks":4,"ch\\u0065cks":3}'));
 assert.deepEqual(q.parse('\uFEFF{"q":"a{\\\"}","s":[{"q":true}]}'),{q:'a{"}',s:[{q:true}]});
});
test('单次问题不被成功覆盖，同号冲突整组隔离，旧表不能混算，汇总不含明细',()=>{
 const a=record(),b=record(),bad=record(undefined,undefined,'trial',{...answers,distinction:'issue'});
 const s=q.summarize([a,structuredClone(a),b,{...b,purpose:'rehearsal'},bad,{...a,details:'extra'},{schema:'model-feedback-review/2'}]);
 assert.equal(s.duplicates,1);assert.equal(s.conflicts,1);assert.equal(s.invalid,2);
 assert.equal(s.eligible,2);assert.equal(s.trial,2);assert.equal(s.problems,1);
 assert.equal(s.groups['deepseek/c03'].distinction.issue,1);
 assert.equal(s.all.distinction.issue,1);assert.equal(s.groups['deepseek/c03'].advice.ok,2);
 assert.deepEqual(Object.keys(s.groups['deepseek/c03']),Object.keys(answers));
 assert.equal(s.releaseAuthorized,false);assert.ok(!JSON.stringify(s).includes(a.id));
 for(const x of [{...a,releaseAuthorized:true},{...a,pair:'single'}, {...a,A:{...a.A,note:'extra'}},
 {...a,answers:{...a.answers,quote:'extra'}},{...a,task:'c01'},{...a,build:'other'}]){
  assert.equal(q.summarize([x]).invalid,1);
 }
});

function onlyFirstOn(r,index) {
  r.criteria.forEach((row,i)=>{if(i!==index)row.evidence[0].utteranceId="answer-02";});
  return r;
}
test("两稿关键句落在不同指标或只共同引用第一句时保留观察，不计为同项评语",()=>{
 const a=onlyFirstOn(sample("A"),0), b=onlyFirstOn(sample("B"),1);
 const common={utteranceId:"answer-01",segmentId:"s1",startCp:0,quote:q.tasks.c03.variants.A[0]};
 common.endCp=Array.from(common.quote).length;
 b.criteria[0].evidence=[common];
 a.criteria[1].evidence=[common];
 const x=record(a,b,"trial",{...answers,advice:"issue"});
 assert.equal(x.alignment,"distinct");
 const s=q.summarize([x]);
 assert.equal(s.eligible,1);assert.equal(s.matched,0);assert.equal(s.problems,1);
 assert.equal(s.alignment.distinct,1);
 assert.equal(s.groups["deepseek/c03"].advice.issue,1);
 assert.deepEqual(s.matchedGroups,{});
});
test("按指标号核对关键引文、两侧评语和相应建议，支持乱序和缺项",()=>{
 const a=onlyFirstOn(sample("A","chatgpt"),1), b=onlyFirstOn(sample("B","chatgpt"),1);
 const target=b.criteria[1];
 b.criteria.reverse();
 let x=record(a,b);
 assert.equal(x.alignment,"advice");assert.equal(x.schema,"cloud-observation/2");
 const report=q.compare(q.analyze(a,"c03","A"),q.analyze(b,"c03","B"));
 assert.deepEqual(report.rows.map(r=>r.code),[target.code]);
 assert.equal(report.rows[0].B.level,target.level);
 assert.equal(JSON.stringify(x).includes(target.code),false);
 assert.equal(JSON.stringify(x).includes("私有"),false);
 target.action=" ";
 const missingAdvice=record(a,b,"trial",{...answers,advice:"issue"});
 assert.equal(missingAdvice.alignment,"feedback");
 delete target.finding;
 const missing=record(a,b);
 assert.equal(missing.alignment,"quotes");
 const s=q.summarize([x,missingAdvice,missing]);
 assert.equal(s.matched,2);assert.equal(s.alignment.advice,1);assert.equal(s.alignment.quotes,1);
 assert.equal(s.matchedGroups["chatgpt/c03"].advice.issue,1);
 assert.equal(s.matchedGroups["chatgpt/c03"].advice.ok,1);
 assert.equal(missing.B.link,"match");
});
test("逐项对照不跨配置、不挪用旧版核对单，不接受矛盾的对照标记",()=>{
 const a=sample("A"),b=sample("B"),x=record(a,b);
 const old={...x,schema:"cloud-observation/1"};delete old.alignment;
 const result=q.summarize([old,structuredClone(old)]);
 assert.equal(result.trial,1);assert.equal(result.duplicates,1);
 assert.equal(result.alignment.legacy,1);assert.equal(result.matched,0);
 assert.equal(q.summarize([old,x]).conflicts,1);
 const solo=record(a,null);
 const fallback=sample("B");fallback.comparisonKey.scriptFallbackUsed=true;
 for(const item of [solo,record(a,fallback),record(a,sample("A")),record(a,sample("B","chatgpt"))]){
   assert.equal(item.alignment,"unavailable");
   assert.equal(q.summarize([{...item,alignment:"advice"}]).invalid,1);
 }
 for(const bad of [{...x,alignment:"legacy"},{...x,alignment:"unavailable"},{...x,alignment:"D1.1"},{...x,alignment:undefined},{...x,schema:old.schema}]){
   assert.equal(q.summarize([bad]).invalid,1);
 }
 assert.equal(q.summarize([record(a,b,"rehearsal"),record(a,b,"trial",{...answers,connection:"issue"})]).matched,0);
});
test("两侧均有建议须来自同一项，未附评语或只引用其他轮次的建议不补足",()=>{
 const a=sample("A"),b=sample("B");
 a.criteria[0].action="";b.criteria[1].action="";
 for(const r of [a,b]) for(const row of r.criteria.slice(2))row.evidence[0].utteranceId="answer-02";
 assert.equal(record(a,b).alignment,"feedback");
 delete a.criteria[0].finding;delete b.criteria[1].finding;
 assert.equal(record(a,b).alignment,"quotes");
});
