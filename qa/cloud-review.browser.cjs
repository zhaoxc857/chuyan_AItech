// Run with playwright-core on NODE_PATH and a local Chrome installation.
// Accepts only named synthetic case files for optional integration testing. Never opens a real account.
const {chromium}=require("playwright-core");
const fs=require("node:fs"), path=require("node:path"), assert=require("node:assert/strict");
const {pathToFileURL}=require("node:url");
const q=require("./cloud-review.js");
async function main(){
 const [site=__dirname,save,fixtures]=process.argv.slice(2);
 const url=name=>pathToFileURL(path.resolve(site,name)).href;
 const downloads=[],errors=[],traffic=[];
 const chrome=process.env.CHROME_PATH||"C:/Program Files/Google/Chrome/Application/chrome.exe";
 const browser=await chromium.launch({executablePath:chrome,headless:true});
 const file=data=>({name:"sample.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(data))});
 let report;
 if(fixtures){
   report=(t,m,v)=>q.parse(fs.readFileSync(path.join(fixtures,t+"-"+m+"-"+v+".json"),"utf8"));
 }else{
   const {sample}=await import("./cloud-review.samples.mjs");
   report=(t,m,v)=>sample(v,m,t);
 }
 const receive=async (page,button)=>{
    const [download]=await Promise.all([page.waitForEvent("download"),button.click()]);
    const parsed=JSON.parse(fs.readFileSync(await download.path(),"utf8"));
    await download.delete();
    return parsed;
 };
 try{
 for(const width of [1320,360]){
   const ctx=await browser.newContext({locale:"zh-CN",viewport:{width,height:860},acceptDownloads:true,reducedMotion:"reduce"});
   await ctx.route("**/*",r=>{
      if(r.request().url().startsWith("file:"))return r.continue();
      traffic.push(r.request().resourceType());return r.abort();
   });
   const page=await ctx.newPage();
   page.setDefaultTimeout(5000);
   page.on("pageerror",e=>errors.push(e.name));
   const noOverflow=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   const shot=async label=>{
      await noOverflow();
      if(save)await page.screenshot({path:path.join(save,"060x-"+label+"-"+width+".png"),fullPage:width>400});
   };
   const get=id=>page.locator("#"+id);
   const add=async(slot,obj)=>{
     await get("file"+slot).setInputFiles(file(obj));
     await page.waitForFunction(s=>document.getElementById("panel"+s).dataset.reading==="false",slot);
   };
   const accept=async()=>{
     for(const name of Object.keys(q.labels))await get(name).selectOption(name==="advice"?"issue":"ok");
   };
   try{
     await page.goto(url("cloud-review.html"));
     await get("task-c03").waitFor();
     assert.equal(await get("purpose").inputValue(),"rehearsal");
     assert.ok(await get("export").isDisabled());
     await shot("drafts");
     for(const task of ["c03","i03","p04"]){
       for(const service of ["deepseek","chatgpt"]){
         await get("task-"+task).click();
         const a=report(task,service,"A"), b=report(task,service,"B");
         await add("A",a);await add("B",a);
         assert.match(await get("infoB").textContent(),/同一次练习/);
         await add("B",b);
         assert.match(await get("summary").textContent(),/配置与轮数一致/);
         if(service==="deepseek") {
           assert.doesNotMatch(await get("infoA").textContent(),/兼容接口/);
           assert.match(await get("infoB").textContent(),/DeepSeek API/);
         }
         assert.equal(await get("reply").inputValue(),"untested");
         assert.ok(await get("comparison").isVisible());
         const left=a.criteria.find(r=>r.evidence?.some(e=>e.utteranceId==="answer-01"&&e.quote.includes(q.tasks[task].cues.A)));
         assert.equal(await get("criterion").inputValue(),left.code);
         assert.match(await get("pairA").innerText(),/表达结构/);
         assert.equal(await get("pairA").locator("mark").first().textContent(),q.tasks[task].cues.A);
         assert.equal(await get("pairB").locator("mark").first().textContent(),q.tasks[task].cues.B);
         if(left.finding===b.criteria.find(x=>x.code===left.code).finding)assert.match(await get("compareHint").innerText(),/评语文字相同/);
         assert.ok((await get("pairA").innerText()).includes(q.tasks[task].cues.A));
         assert.ok((await get("pairB").innerText()).includes(q.tasks[task].cues.B));
         assert.ok((await get("pairA").innerText()).includes(left.finding));
         assert.ok((await get("pairB").innerText()).includes(b.criteria.find(x=>x.code===left.code).action));
         const second=await get("criterion").locator("option").nth(1).getAttribute("value");
         await get("criterion").selectOption(second);
         await noOverflow();await accept();
         assert.equal(await get("criterion").inputValue(),second);
         if(service==="deepseek"&&task==="c03"){
           await shot("review");
           if(save)await get("comparison").screenshot({path:path.join(save,"feedback-"+width+".png")});
           await get("detailsA").locator("summary").click();await noOverflow();
           assert.ok((await get("detailsA").innerText()).includes(a.criteria.find(r=>r.evidence?.some(x=>x.utteranceId==="answer-01")).evidence[0].quote));
           await get("detailsA").locator("summary").click();
         }
         const entry=await receive(page,get("export"));downloads.push(entry);
         assert.equal(entry.purpose,"rehearsal");assert.equal(entry.alignment,"advice");
         assert.equal(entry.A.route,service);assert.equal(entry.B.route,service);
         assert.equal(entry.A.link,"match");assert.equal(entry.B.link,"match");
         assert.equal(entry.task,task);assert.equal(entry.pair,"same");
         assert.equal(q.summarize([entry]).eligible,0);
         for(const term of [a.sessionId,b.reportId,a.generatedBy.actorModelId,a.criteria[0].finding]){
           if(term)assert.ok(!JSON.stringify(entry).includes(term));
         }
         assert.deepEqual(entry,await receive(page,get("export")));
         await add("B",{});
         assert.ok(await get("export").isDisabled());assert.equal(await get("reply").inputValue(),"untested");
         assert.ok(await get("detailsB").isHidden());
         assert.ok(await get("comparison").isHidden());
         assert.equal(await get("pairA").textContent(),"");
         await get("reply").selectOption("issue");
         assert.equal((await receive(page,get("export"))).pair,"single");
         page.once("dialog",d=>d.accept());await get("reset").click();
         assert.equal(await get("reply").inputValue(),"untested");
       }
     }
     const [a,b]=["A","B"].map(s=>report("c03","deepseek",s));
     await get("task-c03").click();
     // A delayed read must not overwrite a newer selection, including after clear.
     await page.evaluate(()=>{
       const read=File.prototype.arrayBuffer;
       File.prototype.arrayBuffer=async function(){
         if(this.name==="slow.json")await new Promise(ok=>setTimeout(ok,320));
         return read.call(this);
       };
     });
     await get("fileA").setInputFiles({...file(a),name:"slow.json"});
     await add("A",b);await page.waitForTimeout(430);
     assert.match(await get("infoA").innerText(),/另一稿/);
     const special=structuredClone(b);
     const row=special.criteria.find(r=>r.evidence?.some(x=>x.utteranceId==="answer-01"&&x.quote.includes(q.tasks.c03.cues.B)));
     row.finding="<em>测试字段</em> 稳定显示";row.action=" ";
     await add("A",a);await add("B",special);
     await get("criterion").selectOption(row.code);
     assert.match(await get("pairB").innerText(),/<em>测试字段<\/em>/);
     assert.equal(await get("pairB").locator("em").count(),0);
     assert.match(await get("pairB").innerText(),/未提供建议/);
     assert.doesNotMatch(await get("compareHint").innerText(),/评语文字相同/);
     await get("removeA").click();
     assert.equal(await get("pairB").innerText(),"");
     await add("A",a);await add("B",b);await accept();
     page.once("dialog",d=>d.accept());
     await get("purpose").selectOption("trial");
     assert.ok(await get("export").isDisabled());assert.ok(await get("detailsA").isHidden());
     assert.equal(await get("reply").inputValue(),"untested");
     const bad=file(a); bad.buffer=Buffer.from("[]".padEnd(1024*1024+8," "));
     await get("fileA").setInputFiles(bad);
     assert.match(await get("infoA").innerText(),/1 MB/);
     await page.reload();assert.ok(await get("detailsA").isHidden());
     assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0);
     await page.goto(url("cloud-review-summary.html"));
     const contrast=await page.locator('label.picker.primary').evaluate(el=>{
       const {color,backgroundColor}=getComputedStyle(el);
       const lum=value=>value.match(/\d+/g).slice(0,3).map(s=>Number(s)/255)
         .map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4)
         .reduce((n,x,i)=>n+x*[.2126,.7152,.0722][i],0);
       const a=lum(color)+.05,b=lum(backgroundColor)+.05;
       return Math.max(a,b)/Math.min(a,b);
     });
     assert.ok(contrast>=4.5,"batch label contrast "+contrast);
     await get("batch").setInputFiles([...downloads,downloads[0],{...downloads[0],extra:true},a].map(file));
     await page.waitForFunction(()=>!document.getElementById("save").disabled);
     const stats=await receive(page,get("save"));
     assert.deepEqual(stats,q.summarize([...downloads,downloads[0],{...downloads[0],extra:true},a]));
     await shot("summary-input");assert.equal(stats.invalid,2);assert.equal(stats.rehearsal,downloads.length);assert.equal(stats.trial,0);
     // Exercise the trial UI using only temporary, never persisted in-memory fixtures.
     const mockTrial=downloads.slice(0,6).map(x=>({...x,purpose:"trial"}));
     await get("batch").setInputFiles(mockTrial.map(file));
     await page.waitForFunction(()=>document.getElementById("eligible").textContent==="6");
     assert.match(await get("groups").innerText(),/DeepSeek/);assert.match(await get("groups").innerText(),/ChatGPT/);
     assert.equal(await get("matched").innerText(),"6");
     assert.match(await get("matchedGroups").innerText(),/ChatGPT/);
     const legacy={...mockTrial[0],schema:"cloud-observation/1"};delete legacy.alignment;
     await get("batch").setInputFiles([legacy,{...mockTrial[1],alignment:"distinct"}].map(file));
     await page.waitForFunction(()=>document.getElementById("eligible").textContent==="2");
     assert.equal(await get("matched").innerText(),"0");assert.match(await get("alignment").textContent(),/旧版/);
     await noOverflow();await get("clear").click();await shot("summary");assert.ok(await get("save").isDisabled());
     assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0);
     console.log(width,"px checked");
   }catch(error){
     if(save)await page.screenshot({path:path.join(save,"060x-error-"+width+".png")}).catch(()=>{});
     throw error;
   }finally{await ctx.close();}
 }
 assert.deepEqual(traffic,[]);assert.deepEqual(errors,[]);
 console.log("offline browser OK",JSON.stringify({widths:[1320,360],exports:downloads.length,traffic,errors,realTrials:0}));
 } finally {await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1});
