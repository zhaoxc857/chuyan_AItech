import assert from "node:assert/strict";
import test from "node:test";
import { evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

test("成长分析可切换同组比较时点，不混入模拟成绩，报告链接与时间一致", {timeout:45000}, async t => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "progress");
  const wait = (f, label) => waitFor(f, label, errors);
  const visible = text => evaluate(cdp,textExpression(text));
  const point=(day,score)=>({measuredAt:`2026-01-${day}T10:00:00Z`,sessionId:"run"+day,
    quality:"complete",overallScore:score,dimensionScores:{D1:score,D2:null,D4:0}});
  const group=(id,mode,points)=>({seriesId:id,assessmentMode:mode,comparisonGroup:"同名",scenarioStableKey:"p04",points});
  const progress={baseline:null,incomparable:[],recommendations:[],notice:"",series:[
    group("p04-a","external",[point(15,82),point(11,70),point(13,84)]),
    group("p04-b","external",[point(12,66),point(10,60)]),
    group("p04-s","simulated",[point(17,1),point(16,99)])]};
  await cdp.send("Fetch.enable",{patterns:[{urlPattern:"*"}]});
  cdp.on("Fetch.requestPaused",async ({requestId, request})=>{
    const url = new URL(request.url);
    if(url.origin!==origin || !["GET","HEAD"].includes(request.method)){
      errors.push("只允许同源只读请求");
      return cdp.send("Fetch.failRequest",{requestId,errorReason:"BlockedByClient"});
    }
    if(!url.pathname.startsWith("/api/"))return cdp.send("Fetch.continueRequest",{requestId});
    const data = url.pathname==="/api/v1/me" ? { id:"11111111-1111-4111-8111-111111111111", kind:"account",
      handle:"synthetic-dashboard",state:"active",consents:[],statusUrl:"/api/v1/me",
      retention:{profileDays:180,guestHours:24,noticeVersion:"1.0.0"},deletion:{requested:false,state:null,requestedAt:null}} : progress;
    return cdp.send("Fetch.fulfillRequest",{requestId,responseCode:200,responseHeaders:[{name:"Content-Type",value:"application/json"}],
      body:Buffer.from(JSON.stringify(data)).toString("base64")});
  });
  await cdp.send("Page.navigate",{url:origin+"/progress/"});
  await wait(()=>visible("-2.0 分"),"按最近两次比较");
  const selector='document.querySelectorAll("main select")';
  const choose = (index,value)=>evaluate(cdp,`(()=>{const el=${selector}[${index}];el.value=${JSON.stringify(value)};el.dispatchEvent(new Event("change",{bubbles:true}));})()`);
  assert.equal(await evaluate(cdp,selector+"[0].options.length"),2);
  const target=()=>evaluate(cdp,`[...document.querySelectorAll('main a')].find(a=>a.innerText.trim()==='对照报告')?.search`);
  assert.equal(await target(),"?session=run13");
  await choose(1,"first");
  await wait(()=>visible("+12.0 分"),"按第一次比较");
  assert.equal(await target(),"?session=run11");
  await choose(0,"p04-b");
  await wait(()=>visible("+6.0 分"),"切换同名组");
  assert.equal(await target(),"?session=run10");
  await cdp.send("Emulation.setDeviceMetricsOverride",{width:360,height:780,deviceScaleFactor:1,mobile:true});
  await wait(()=>evaluate(cdp,"document.documentElement.scrollWidth<=360"),"小屏重排");
  assert.deepEqual(errors.map(String),[]);
});

test("长历史可在小屏翻页、跳页和筛选，图表与明细始终同步", {timeout: 60000}, async t => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "progress");
  const wait = (f, label) => waitFor(f, label, errors);
  const at = i => new Date(Date.UTC(2026, 1, 1) + i * 60000).toISOString();
  const points = Array.from({length: 10000}, (_, i) => ({
    sessionId: "row-" + i, quality: "complete", measuredAt: at(i), overallScore: 70 + i % 20,
    dimensionScores: {D1: i % 100, D2: null, D3: 0},
  }));
  const group = (id, points) => ({
    seriesId: id, assessmentMode: "external", comparisonGroup: "同组名", scenarioStableKey: "c01", points,
  });
  const progress = {
    baseline: null, recommendations: [], notice: "",
    series: [group("b", points.slice(5)), group("a", points.slice(0, 5).reverse())],
    incomparable: Array.from({length:13}, (_,i) => ({
      sessionId: "partial-" + i, measuredAt: at(i), scenarioStableKey: "c01", reason: "quality_not_complete",
    })),
  };
  let reads = 0;
  await cdp.send("Emulation.setDeviceMetricsOverride",{width:360,height:780,deviceScaleFactor:1,mobile:true});
  await cdp.send("Fetch.enable",{patterns:[{urlPattern:"*"}]});
  cdp.on("Fetch.requestPaused",async ({requestId,request})=>{
    const url = new URL(request.url);
    if (url.origin!==origin || !["GET","HEAD"].includes(request.method)) {
      errors.push("只允许同源只读请求");
      return cdp.send("Fetch.failRequest",{requestId,errorReason:"BlockedByClient"});
    }
    if (!url.pathname.startsWith("/api/")) return cdp.send("Fetch.continueRequest",{requestId});
    const isProgress = url.pathname === "/api/v1/me/progress";
    if (isProgress) reads++;
    const data = isProgress ? progress : { id:"11111111-1111-4111-8111-111111111111", kind:"account",
      handle:"synthetic-dashboard",state:"active",consents:[],statusUrl:"/api/v1/me",
      retention:{profileDays:180,guestHours:24,noticeVersion:"1.0.0"},deletion:{requested:false,state:null,requestedAt:null}};
    return cdp.send("Fetch.fulfillRequest",{requestId,responseCode:200,responseHeaders:[{name:"Content-Type",value:"application/json"}],
      body:Buffer.from(JSON.stringify(data)).toString("base64")});
  });
  await cdp.send("Page.navigate",{url:origin+"/progress/"});
  const series = () => evaluate(cdp, `[...document.querySelectorAll("main figure table tbody a")].map(a=>a.search)`);
  const cells = () => evaluate(cdp, `[...[...document.querySelectorAll('main table')].find(t=>t.caption?.textContent.includes('维度等价')).tBodies[0].rows[0].cells].slice(1).map(c=>c.textContent)`);
  const click = (label, text) => evaluate(cdp, `[...document.querySelectorAll('nav[aria-label="${label}"] button')].find(b=>b.textContent.trim()==='${text}').click()`);
  const checkPage = async (from, length) => {
    const ids = Array.from({length}, (_, i) => i + from);
    await wait(async () => (await series())[0] === "?session=row-" + from, "回看第 " + (from + 1) + " 次练习");
    assert.deepEqual(await series(), ids.map(i => "?session=row-" + i));
    assert.deepEqual(await cells(), ids.map(i => (i % 100).toFixed(1)));
    assert.equal(await evaluate(cdp, "document.documentElement.scrollWidth<=360"), true);
  };
  await checkPage(9988, 12);
  assert.equal(await evaluate(cdp, `[...document.querySelectorAll("main table")].find(t=>t.caption?.textContent.includes("维度等价")).parentElement.matches(".overflow-x-auto")`), true);
  await click("趋势翻页", "更早");
  await checkPage(9976, 12);
  await click("维度明细翻页", "较新");
  await checkPage(9988, 12);
  await evaluate(cdp, `(()=>{const el=document.querySelector('nav[aria-label="趋势翻页"] input');el.value="834";el.form.requestSubmit();})()`);
  await checkPage(0, 4);
  await click("不可比记录翻页", "更早");
  await wait(() => evaluate(cdp, `document.querySelector('#growth-inclusion li a')?.search === "?session=partial-0"`), "不可比记录独立翻页");
  await checkPage(0, 4);
  await evaluate(cdp, `(()=>{const el=[...document.querySelectorAll("main select")].at(-1);el.value="a";el.dispatchEvent(new Event("change",{bubbles:true}));})()`);
  await wait(async () => (await series()).length === 5, "同名组单独筛选");
  await checkPage(0, 5);
  assert.equal(reads, 1);
  assert.deepEqual(errors.map(String), []);
});

test("成长对照按需加载原话、角色和评语，不串轮次，隐藏错引并能重试", {timeout:60000}, async t => {
  const {cdp,origin,errors}=await openStaticBrowser(t,"progress");
  const wait = (f,label)=>waitFor(f,label,errors);
  const visible = text=>evaluate(cdp,textExpression(text));
  const press = label=>evaluate(cdp,`[...document.querySelectorAll('main button')].find(b=>b.textContent.trim()===${JSON.stringify(label)})?.click()`);
  const choose = (i,value)=>evaluate(cdp,`(()=>{const el=document.querySelectorAll("main select")[${i}];el.value=${JSON.stringify(value)};el.dispatchEvent(new Event("change",{bubbles:true}));})()`);
  const payload=new Map(), reads=[];
  const p="/api/v1/sessions/";
  const key={modality:"text",comparisonGroup:"delays/v1",equivalenceCalibrationVersion:"0.1.0",rubricVersion:1,
    promptVersion:"1.0.0",scorerPolicyVersion:"1.0.0",language:"zh-CN",inputContract:"text_only",
    providerProfileId:"byok-deepseek-json-v1-claims-v1",judgeModelId:"deepseek-v4-pro",comparable:true,scriptFallbackUsed:false};
  const points=[1,2,3].map(n=>{
    const sessionId="case"+n, reportId="report"+n,releaseId="release",scenarioStableKey="c01";
    const measuredAt="2026-01-0"+n+"T12:00:00Z",overallScore=(n-1)*25;
    const base={sessionId,releaseId,scenarioStableKey,state:"REPORT_READY",quality:"complete"};
    const turns=[1,2].map(i=>{
      const text="第"+n+"场，我先做第"+i+"步。",utteranceId="answer-0"+i;
      const answer={text,utteranceId,confirmedAt:measuredAt,source:"typed",segments:[{text,segmentId:"s1"}]};
      const reply={text:"角色回应"+n+"-"+i,source:"role_model",utteranceId:"role-0"+i};
      const question={text:"问题"+n+"-"+i},turnId=sessionId+"-"+i;
      const identity={turnId,ordinal:i,question,roleMode:"model",state:"COMPLETE",modality:"text"};
      payload.set(p+sessionId+"/turns/"+turnId,{...identity,sessionId,utterances:[
        {...answer,confirmed:true,role:"student"}, {...reply,role:"role"},
      ]});
      return {...identity,studentAnswer:answer,roleReply:reply,actorSource:"openai-compatible",actorModelId:"deepseek-flash",actorEndpointScope:"remote"};
    });
    payload.set(p+sessionId,{...base,controlledMode:false,modality:"text",report:{reportId,available:true,quality:"complete"},recentTurns:turns});
    const criteria=turns.map((turn,i)=>({
      code:"D6."+(i+1),level:n,status:"observed",finding:"场次"+n+"的评语"+(i+1),action:"标明下一步负责人。",
      evidence:[{utteranceId:turn.studentAnswer.utteranceId,quote:turn.studentAnswer.text,segmentId:"s1",startCp:0,endCp:turn.studentAnswer.text.length}],
    }));
    payload.set(p+sessionId+"/report",{...base,reportId,generatedAt:measuredAt,overallScore,
      comparisonKey:key, generatedBy:{...key,judgeProvider:"openai-compatible"},coverage:{completedTurns:2},criteria,
      dimensions:[{code:"D6",status:"observed",score:overallScore,criteria:["D6.1","D6.2"]}]});
    return {sessionId,releaseId,measuredAt,overallScore,dimensionScores:{D6:overallScore},quality:"complete"};
  });
  payload.set("/api/v1/me",{id:"11111111-1111-4111-8111-111111111111",kind:"account",state:"active",
    handle:"synthetic-growth",consents:[],retention:{profileDays:180,guestHours:24,noticeVersion:"1.0.0"},deletion:{requested:false}});
  payload.set("/api/v1/me/progress",{notice:"",recommendations:[],baseline:null,incomparable:[],series:[{
    seriesId:"one",assessmentMode:"external",scenarioStableKey:"c01",comparisonGroup:"delays/v1",points,
  }]});
  let bad=true,delay=false,release;
  const paused=new Promise(resolve=>{release=resolve});
  await cdp.send("Fetch.enable",{patterns:[{urlPattern:"*"}]});
  cdp.on("Fetch.requestPaused",async ({requestId,request})=>{
    const url=new URL(request.url), path=url.pathname;
    if(url.origin!==origin || !["GET","HEAD"].includes(request.method)){
      errors.push("只允许同源只读请求");
      return cdp.send("Fetch.failRequest",{requestId,errorReason:"BlockedByClient"});
    }
    if(!path.startsWith("/api/"))return cdp.send("Fetch.continueRequest",{requestId});
    assert.ok(payload.has(path),path);
    const body=structuredClone(payload.get(path));
    if(path.startsWith(p))reads.push(path);
    if(path.endsWith("case2-1") && bad)body.utterances[0].text="不能关联的原话";
    if(path.endsWith("case2-2") && delay)await paused;
    await cdp.send("Fetch.fulfillRequest",{requestId,responseCode:200,responseHeaders:[{name:"Content-Type",value:"application/json"}],
      body:Buffer.from(JSON.stringify(body)).toString("base64")});
  });
  await cdp.send("Page.navigate",{url:origin+"/progress/"});
  const open="对照原话和 AI 评语";
  await wait(()=>visible(open),"对照入口");
  assert.deepEqual(reads,[]);
  await press(open);
  await wait(()=>visible("暂时无法核对本项原话"),"拒绝错引");
  assert.equal(await visible("场次3的评语1"),false);
  assert.equal(await visible("不能关联的原话"),false);
  assert.equal(reads.length,6);
  bad=false;
  await press("重试");
  await wait(()=>visible("场次3的评语1"),"核验后显示两边评语");
  assert.equal(await visible("场次2的评语1"),true);
  assert.equal(await visible("DeepSeek API 评审"),true);
  assert.equal(await visible("角色回应2-1"),true);
  assert.equal(await visible("角色回应3-2"),false);
  await press("动手改写");
  await wait(()=>visible("我的新稿"),"改写最近一次");
  await press("从原话开始");
  const editorValue=()=>evaluate(cdp,"document.querySelector('main textarea')?.value??null");
  await wait(async()=>(await editorValue())==="第3场，我先做第1步。","原话来源是最近一次的本轮");
  delay=true;
  await choose(2,"D6.2");
  await wait(()=>reads.some(r=>r.endsWith("case2-2")),"等待另一个指标的原文");
  assert.equal(await editorValue(),null);
  await choose(1,"first");
  await wait(()=>visible(open),"切换时点收起旧对照");
  await press(open);
  await wait(()=>visible("场次1的评语1"),"同场次内定位");
  release();
  await choose(2,"D6.2");
  await wait(()=>visible("场次1的评语2"),"另一轮的真实原话");
  assert.equal(await visible("角色回应3-2"),true);
  assert.equal(await visible("场次2的评语2"),false);
  assert.equal(await visible("场次3的评语1"),false);
  await cdp.send("Emulation.setDeviceMetricsOverride",{width:360,height:800,deviceScaleFactor:1,mobile:true});
  await press("动手改写");
  await wait(()=>visible("我的新稿"),"窄屏改写");
  assert.equal(await editorValue(),"");
  await wait(()=>evaluate(cdp,"document.documentElement.scrollWidth<=360"),"窄屏不溢出");
  await press("收起原话对照");
  await wait(()=>visible(open),"收起完成");
  assert.equal(await visible("角色回应3-2"),false);
  assert.equal(await editorValue(),null);
  assert.deepEqual(errors.map(String),[]);
});
