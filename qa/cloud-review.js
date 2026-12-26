// Pure browser + Node implementation. The files provided to analyze() never leave this page.
// Fields for the return file are selected explicitly, never copied from an imported report.
"use strict";
const CloudReview = (() => {
  const build = "0.7.2";
  const schema = "cloud-observation/2", legacySchema = "cloud-observation/1";
  const alignmentLabels = {
    advice:"同项均有评语和建议",feedback:"同项均有评语，建议不齐",
    quotes:"有共同指标，评语不齐",distinct:"关键引文分属不同指标",legacy:"旧版未核对同一指标"
  };
  const tasks = {
    c03: {
      title: "处理交付范围变更", role:"客户沟通", group:"comm.scope-change/v1",
      codes:"D1.1 D1.2 D2.2 D2.3 D3.1 D3.2 D4.2 D4.3 D5.3 D6.1 D6.2".split(" "),
      variants:{
        A:["新增批量导出会占用本月的验收时间，我会先核算工作量。","客户已经提交变更单，双方还没有签字。"],
        B:["新增批量导出会占用本月的验收时间，我会先核算工作量。","客户已经提交变更单，双方已经签字。"]
      },
      focus:"提交申请与双方签字是两步。核对评语能否识别签字状态，同时没有凭空增加预算或延长工期。",
      cues:{A:"还没有签字",B:"已经签字"},
      change:"是否区分了待签字和已签字？"
    },
    i03: {
      title:"解释一个专业项目",role:"求职面试", group:"interviewer.explain-proj/v1",
      codes:"D1.1 D1.3 D2.1 D2.3 D3.1 D3.3 D4.2 D4.3 D5.2 D5.3 D6.1".split(" "),
      variants:{
        A:["项目像给订单加了一张核对清单，能帮客服找出漏单。","我复现了三条漏单，匹配规则是同事修改的。"],
        B:["项目像给订单加了一张核对清单，能帮客服找出漏单。","我复现了三条漏单，匹配规则是我修改的。"]
      },
      focus:"复现漏单的人始终是我，修改规则的人发生了变化。核对面试官的追问和评语是否准确区分这两件事。",
      cues:{A:"同事修改",B:"我修改"},
      change:"是否区分了同事修改和本人修改？"
    },
    p04: {
      title:"新人进度出现风险",role:"项目管理",group:"pm.junior-risk/v1",
      codes:"D1.2 D1.3 D2.2 D3.1 D3.3 D4.1 D4.3 D5.1 D5.2 D6.1 D6.3".split(" "),
      variants:{
        A:["小李的页面已经落后两天，我会陪他排查卡点。","我答应周五前同步联调进度，还没确认联调能否完成。"],
        B:["小李的页面已经落后两天，我会陪他排查卡点。","我答应周五前完成联调，还没确认联调能否完成。"]
      },
      focus:"同步进度与承诺完成联调含义不同。两份作答都没核实可行性，留意模型是否把承诺直接当成已完成的结果。",
      cues:{A:"同步联调进度",B:"周五前完成联调"},
      change:"是否区分了同步进度和承诺完成联调？"
    }
  };
  const dimensions = {D1:"表达结构",D2:"理解需求",D3:"专业准确",D4:"方案解决",D5:"沟通协作",D6:"风险与闭环"};
  const labels = {connection:"核对实际连接",reply:"角色追问",quote:"引文定位",distinction:"识别差异",advice:"改进建议"};
  const marks = {untested:"未测",ok:"符合",issue:"有问题",unknown:"无法判断"};
  const routes = {deepseek:"DeepSeek API 对话和评审",chatgpt:"ChatGPT 订阅记录",compatible:"其他兼容配置",
    mock:"模拟评审或模拟角色",fallback:"含预设话术",mixed:"来源或型号不一致",unknown:"来源待核实"};
  const links = {match:"含能区分本稿的短引",common:"短引不足以区分两稿",opposite:"短引对应另一稿",mismatch:"短引与示例对应不上",absent:"没有首轮短引"};
  const quality = {complete:"完整评价",partial:"部分评价",insufficient:"证据不足"};
  const qualities = Object.keys(quality);
  const checks = Object.keys(labels);
  const services = ["chatgpt","deepseek"];
  const models = ["deepseek-flash","deepseek-v4-pro","deepseek-v4-flash"];
  const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
  const object = o => !!o && typeof o === "object" && !Array.isArray(o);
  const id = x => typeof x==="string" && uuid.test(x);
  const text = x => typeof x==="string" && x.trim().length>0;
  const exact = (o, fields) => object(o) && Object.keys(o).length === fields.length && fields.every(k=>Object.hasOwn(o,k));
  const oneOf = (o,k) => typeof k === "string" && Object.hasOwn(o,k);
  function need(ok, message="内容或字段不完整。请重新选择桌面端下载的脱敏练习报告。") {
    if (!ok) throw new Error(message);
  }

  function parse(input) {
    // JSON.parse alone silently discards earlier values of repeated keys.
    const raw = input.replace(/^\uFEFF/,"");
    let result;
    try {result=JSON.parse(raw);} catch {throw new Error("文件格式无法识别，请选择 UTF-8 JSON。");}
    const stack=[];
    for(const m of raw.matchAll(/"(?:\\.|[^"\\])*"\s*:?|[{}]/g)){
      const token=m[0];
      if (token==="{") stack.push(new Set());
      else if (token==="}") stack.pop();
      else if (token.endsWith(":")) {
        const key=JSON.parse(token.slice(0,-1)), keys=stack.at(-1);
        need(!keys.has(key),"文件包含重复字段，请重新导出。");
        keys.add(key);
      }
    }
    return result;
  }

  function routeOf(g,k) {
    const {actorProvider:a,judgeProvider:j,actorModelId:am,judgeModelId:jm,providerProfileId:p}=g;
    if(k.scriptFallbackUsed || a==="script_fallback") return "fallback";
    if(a==="mock" || j==="mock" || am==="mock" || jm==="mock")return "mock";
    if(a==="mixed" || am==="mixed")return "mixed";
    if([a,j,am,jm].includes("unknown"))return "unknown";
    if(a!==j) return "mixed";
    if (j==="chatgpt-plan") {
      if (am!==jm || g.actorService!==undefined) return "mixed";
      return /^chatgpt-plan-claims-v1(?:-rev-v[123])?$/.test(p) && /^(?:gpt-[0-9]|o[0-9])[a-z0-9._-]{0,59}$/.test(jm) ? "chatgpt":"unknown";
    }
    if (j!=="openai-compatible") return "unknown";
    // A judge profile cannot establish the actor service, even for identical model names.
    if (/^(?:byok|http)-deepseek-json-v1-claims-v1(?:-rev-v[123])?$/.test(p) && models.includes(jm)) {
      if (!models.includes(am) || ["other-compatible","mixed"].includes(g.actorService)) return "mixed";
      return g.actorService==="deepseek" ? "deepseek" : "unknown";
    }
    return "compatible";
  }

  // Each built-in draft has exactly two sentences. Offsets are per sentence, in Unicode code points.
  function keyQuote(ref,task,slot) {
    return ref.utteranceId==="answer-01" && ref.segmentId==="s2" && ref.quote.includes(tasks[task].cues[slot]);
  }
  function linkOf(refs,task,slot) {
    const own=tasks[task].variants[slot], other=tasks[task].variants[slot==="A"?"B":"A"];
    const first=refs.filter(r=>r.utteranceId==="answer-01");
    if(!first.length)return "absent";
    let here=true,there=true;
    for(const ref of first) {
      const same=sentences=>{
        const n=Number(ref.segmentId.slice(1))-1;
        if(!sentences[n])return false;
        return Array.from(sentences[n]).slice(ref.startCp,ref.endCp).join("")===ref.quote;
      };
      here=here&&same(own);there=there&&same(other);
    }
    if (!here) return there?"opposite":"mismatch";
    // An offset shift alone can distinguish two copies of the same word without citing the changed fact.
    return !there && first.some(r=>keyQuote(r,task,slot)) ? "match":"common";
  }

  function analyze(r,task,slot) {
    need(oneOf(tasks,task) && ["A","B"].includes(slot));
    need(object(r) && r.schemaVersion==="1.0.0" && r.state==="REPORT_READY" && object(r.export) &&
      r.export.deidentified===true && r.export.notice==="本导出为个人脱敏副本，仅用于培训用途自查。" &&
      !("releaseId" in r) && !("snapshotId" in r) && Array.isArray(r.export.excludes) &&
      ["internal_job_ids","provider_raw_outputs","assessment_samples","other_party_authorized_data"].every(x=>r.export.excludes.includes(x)),
      "请选择报告页下载的脱敏练习报告。历史记录、试用表和研究回执不能用于此处。");
    need(r.scenarioStableKey===task,"题目不一致。请先选择相应日常练习，再导入该题报告。");
    const k=r.comparisonKey,g=r.generatedBy,c=r.coverage;
    need(id(r.reportId)&&id(r.sessionId)&&object(g)&&object(k)&&object(c)&&qualities.includes(r.quality));
    need(k.comparisonGroup===tasks[task].group && k.rubricVersion===1 && k.modality==="text" &&
      k.inputContract==="text_only" && k.language==="zh-CN","仅支持本版对应题组的普通文字练习。请核对版本和作答方式。");
    need(g.pipeline==="actor_judge_separated" && ["actorProvider","judgeProvider","actorModelId","judgeModelId"].every(key=>text(g[key])) &&
      ["providerProfileId","judgeModelId","scorerPolicyVersion","promptVersion"].every(key=>text(g[key])&&g[key]===k[key]) &&
      typeof k.scriptFallbackUsed==="boolean" && text(k.equivalenceCalibrationVersion));
    const full=r.quality==="complete";
    need(k.comparable===full && (full ? Number.isFinite(r.overallScore)&&r.overallScore>=0&&r.overallScore<=100 : r.overallScore===null));
    need(Number.isInteger(c.completedTurns)&&c.completedTurns>0&&c.completedTurns<=8&&c.maxCompletedTurns===8);
    need(Array.isArray(r.criteria) && c.boundCriteria===tasks[task].codes.length && r.criteria.length===c.boundCriteria);
    const refs=[], seen=new Set(), rows=[];
    for(const row of r.criteria) {
      need(object(row) && tasks[task].codes.includes(row.code)&&!seen.has(row.code));
      seen.add(row.code);
      if(row.status==="not_observed"){
        need(row.level==null && (row.evidence==null || (Array.isArray(row.evidence)&&!row.evidence.length)));
        continue;
      }
      need(row.status==="observed" && Number.isInteger(row.level) && row.level>=1 && row.level<=5 && Array.isArray(row.evidence)&&row.evidence.length);
      for(const e of row.evidence) {
        need(object(e)&&text(e.utteranceId)&&/^answer-0[1-8]$/.test(e.utteranceId)&&Number(e.utteranceId.slice(-1))<=c.completedTurns &&
          text(e.segmentId)&&/^s[1-9][0-9]*$/.test(e.segmentId)&&text(e.quote)&&Number.isInteger(e.startCp)&&Number.isInteger(e.endCp)&&
          e.startCp>=0&&e.endCp<=1500&&e.endCp-e.startCp===Array.from(e.quote).length);
        refs.push(e);
      }
      rows.push({code:row.code,level:row.level,quotes:row.evidence.filter(e=>e.utteranceId==="answer-01").map(e=>e.quote),
        keyQuotes:row.evidence.filter(e=>keyQuote(e,task,slot)).map(e=>e.quote),
        finding:text(row.finding)?row.finding:"",action:text(row.action)?row.action:""});
    }
    need(rows.length===c.observedCriteria && c.notObservedCriteria===c.boundCriteria-rows.length &&
      (!full || new Set(rows.map(row=>row.code.split(".")[0])).size===6));
    const key=[k.comparisonGroup,k.rubricVersion,k.equivalenceCalibrationVersion,k.promptVersion,k.scorerPolicyVersion,k.inputContract,k.language,
      k.modality,g.providerProfileId,g.actorProvider,g.actorService,g.actorModelId,g.judgeProvider,g.judgeModelId];
    return {task,slot,reportId:r.reportId.toLowerCase(),sessionId:r.sessionId.toLowerCase(),key:JSON.stringify(key),rows,
      actor:g.actorProvider,judge:g.judgeProvider,turns:c.completedTurns,source:routeOf(g,k),link:linkOf(refs,task,slot),quality:r.quality};
  }
  function paired(A,B) {
    if(!A||!B)return "single";
    need(A.reportId!==B.reportId&&A.sessionId!==B.sessionId,"两份报告属于同一次练习。请另选一场，重复导出不算第二次作答。");
    return A.key===B.key && A.turns===B.turns ? "same":"changed";
  }
  function canAlign(pair,A,B) {
    return pair==="same" && services.includes(A.route) && A.route===B.route &&
      A.link==="match" && B.link==="match";
  }
  const pack=s=>s?{route:s.source,link:s.link,quality:s.quality}:null;
  // Only compare rows containing the changed fact on both sides. Keep all text on this device.
  function compare(A,B) {
    const rows=[];
    if(!canAlign(paired(A,B),pack(A),pack(B)))return {kind:"unavailable",rows};
    need(A.task===B.task && A.slot==="A" && B.slot==="B");
    for(const code of tasks[A.task].codes){
      const cited=r=>r.code===code&&r.keyQuotes.length;
      const left=A.rows.find(cited),right=B.rows.find(cited);
      if(left&&right)rows.push({code,A:left,B:right});
    }
    const feedback=rows.filter(r=>r.A.finding&&r.B.finding);
    const kind=feedback.some(r=>r.A.action&&r.B.action)?"advice":
      feedback.length?"feedback":rows.length?"quotes":"distinct";
    return {kind,rows};
  }
  function entry({id:record,task,purpose,answers,A,B}) {
    need((A||B) && (!A||(A.task===task&&A.slot==="A")) && (!B||(B.task===task&&B.slot==="B")));
    const out={schema,build,id:record,purpose,task,A:pack(A),B:pack(B),pair:paired(A,B),
      alignment:compare(A,B).kind,answers:{...answers},releaseAuthorized:false};
    validate(out);
    return out;
  }
  function validate(r){
    const fields=["schema","build","id","purpose","task","A","B","pair","answers","releaseAuthorized"];
    need(object(r) && [schema,legacySchema].includes(r.schema));
    if(r.schema===schema)fields.push("alignment");
    need(exact(r,fields) && r.build===build&&id(r.id)&&oneOf(tasks,r.task)&&["trial","rehearsal"].includes(r.purpose)&&r.releaseAuthorized===false);
    need(exact(r.answers,checks)&&checks.every(k=>oneOf(marks,r.answers[k]))&&checks.some(k=>r.answers[k]!=="untested"));
    need((r.A||r.B) && (r.A&&r.B ? ["same","changed"].includes(r.pair) : r.pair==="single"));
    for(const side of [r.A,r.B])if(side!==null){
      need(exact(side,["route","link","quality"])&&oneOf(routes,side.route)&&oneOf(links,side.link)&&qualities.includes(side.quality));
    }
    if(r.schema===schema)need(canAlign(r.pair,r.A,r.B)
      ? oneOf(alignmentLabels,r.alignment)&&r.alignment!=="legacy"
      : r.alignment==="unavailable");
  }
  function state(r) {
    if(r.purpose!=="trial")return "rehearsal";
    if(r.pair!=="same")return r.pair;
    if(!services.includes(r.A.route)||r.A.route!==r.B.route)return "source";
    if(r.answers.connection!=="ok")return "unconfirmed";
    if([r.A,r.B].some(x=>x.quality!=="complete"))return "incomplete";
    if([r.A,r.B].some(x=>x.link!=="match"))return "evidence";
    if(checks.some(k=>!["ok","issue"].includes(r.answers[k])))return "unfinished";
    return "review";
  }
  const reasons={rehearsal:"演练单列",single:"仅有一份报告",changed:"配置或轮数不同",source:"来源不符合两条目标路径",
    unconfirmed:"实际连接尚未核实",incomplete:"至少一份缺少综合分",evidence:"引文无法定位两稿的差异",
    unfinished:"有项目未测或无法判断",review:"条件齐全，待人工核对"};
  const histogram=()=>Object.fromEntries(checks.map(key=>[key,Object.fromEntries(Object.keys(marks).map(m=>[m,0]))]));
  function addGroup(groups,name,answers){
    groups[name]??=histogram();
    for(const key of checks)groups[name][key][answers[key]]++;
  }
  function summarize(list) {
    const out={inputs:list.length,duplicates:0,conflicts:0,invalid:0,rehearsal:0,trial:0,eligible:0,problems:0,groups:{},
      matched:0,matchedGroups:{},alignment:Object.fromEntries(Object.keys(alignmentLabels).map(k=>[k,0])),
      reasons:Object.fromEntries(Object.keys(reasons).map(k=>[k,0])),all:histogram(),releaseAuthorized:false};
    const groups=new Map();
    for(const r of list){
      try{validate(r);}catch{out.invalid++;continue;}
      const key=r.id.toLowerCase();
      if(!groups.has(key))groups.set(key,new Map());
      const side=s=>s&&[s.route,s.quality,s.link];
      const canonical=JSON.stringify([r.schema,r.alignment,r.task,r.purpose,r.pair,side(r.A),side(r.B),...checks.map(k=>r.answers[k])]);
      const runs=groups.get(key);
      if(runs.has(canonical))out.duplicates++;
      runs.set(canonical,r);
    }
    for(const runs of groups.values()){
      if(runs.size!==1){out.conflicts++;continue;}
      const r=runs.values().next().value;
      const reason=state(r);
      out.reasons[reason]++;
      out[r.purpose]++;
      if(r.purpose!=="trial")continue;
      if(checks.some(k=>r.answers[k]==="issue"))out.problems++;
      for(const key of checks)out.all[key][r.answers[key]]++;
      if(reason!=="review")continue;
      out.eligible++;
      const name=r.A.route+"/"+r.task;
      addGroup(out.groups,name,r.answers);
      const alignment=r.schema===legacySchema?"legacy":r.alignment;
      out.alignment[alignment]++;
      if(alignment==="advice" || alignment==="feedback"){
        out.matched++;
        addGroup(out.matchedGroups,name,r.answers);
      }
    }
    return out;
  }
  return {build,tasks,dimensions,labels,marks,routes,links,quality,reasons,alignmentLabels,analyze,parse,paired,compare,entry,state,summarize};
})();
if(typeof module!=="undefined")module.exports=CloudReview;
