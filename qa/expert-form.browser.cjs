// Run via verify_expert_forms.py against its own synthetic, temporary directory only.
const fs=require("node:fs"),path=require("node:path"),{pathToFileURL}=require("node:url");
const assert=require("node:assert/strict");
const {chromium}=require("playwright-core");
const [formDir,returnDir,round,shots]=process.argv.slice(2);
const TASKS=22, REVIEW_ITEMS=TASKS+248;
async function checkComparison(browser,errors,traffic) {
 for(const width of [1320,360]){
   const ctx=await browser.newContext({viewport:{width,height:960},offline:true});
   try{
     const p=await ctx.newPage();p.setDefaultTimeout(5000);
     p.on("pageerror",e=>errors.push(e.name));
     p.on("request",r=>{if(!r.url().startsWith("file:"))traffic.push(r.resourceType());});
     await p.goto(pathToFileURL(path.join(formDir,"comparison.html")).href);
     const visible=async()=>assert.ok(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
     const cards=p.locator("#items details:visible");
     await cards.first().waitFor();
     assert.equal(await cards.count(),REVIEW_ITEMS);
     assert.match(await p.locator("header").innerText(),/演练/);
     await p.selectOption("#filter","dispute");assert.equal(await cards.count(),1);
     await cards.first().locator("summary").click();
     const body=await cards.first().innerText();
     assert.match(body,/C01.TASK/);assert.match(body,/合成修订说明/);
     assert.doesNotMatch(body,/浏览器合成意见|E01|E03/);
     await visible();
     if(shots)await p.screenshot({path:path.join(shots,"expert-compare-"+width+".png")});
     await p.selectOption("#filter","missing");assert.equal(await cards.count(),REVIEW_ITEMS-1);
     await p.selectOption("#filter","empty");assert.equal(await cards.count(),REVIEW_ITEMS-3);
     await p.fill("#search","p04.task");assert.equal(await cards.count(),1);
     await p.selectOption("#filter","revised");assert.equal(await cards.count(),0);
     await p.locator("#reset").click();assert.equal(await cards.count(),REVIEW_ITEMS);
     await visible();assert.equal(await p.evaluate(()=>localStorage.length+sessionStorage.length),0);
   }finally{await ctx.close();}
 }
 assert.deepEqual(errors,[]);assert.deepEqual(traffic,[]);
 console.log("compare",REVIEW_ITEMS,"synthetic rows, filters, narrow screen, offline OK");
}
async function main(){
 const browser=await chromium.launch({headless:true,executablePath:process.env.CHROME_PATH||"C:/Program Files/Google/Chrome/Application/chrome.exe"});
 const errors=[],traffic=[];
 try{
  if(round==="compare"){await checkComparison(browser,errors,traffic);return;}
  for(const seat of ["E01","E02","E03"]){
   const width=seat==="E02"?360:1320;
   const ctx=await browser.newContext({locale:"zh-CN",viewport:{width,height:950},acceptDownloads:true});
   await ctx.route("**/*",r=>{if(r.request().url().startsWith("file:"))return r.continue();
     traffic.push(r.request().resourceType());return r.abort();});
   const page=await ctx.newPage();
   page.on("pageerror",e=>errors.push(e.name));page.setDefaultTimeout(6000);
   const get=k=>page.locator("#"+k);
   const read=async id=>{
    const [d]=await Promise.all([page.waitForEvent("download"),get(id).click()]);
    assert.ok(d.suggestedFilename().includes("R"+round+"-"+seat));
    assert.match(d.suggestedFilename(),/^演练-/);
    const bytes=fs.readFileSync(await d.path());await d.delete();return bytes;
   };
   const visible=async()=>assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
   try{
     await page.goto(pathToFileURL(path.join(formDir,seat+".html")).href);
     await get("code").getByText("C01.TASK",{exact:true}).waitFor();
     assert.equal(await get("task").locator("option").count(),TASKS);
     assert.equal(await get("bar").getAttribute("max"),String(REVIEW_ITEMS));
     assert.equal(await get("export").isDisabled(),true);
     assert.equal(await get("related").inputValue(),"");assert.equal(await get("comment").inputValue(),"");
     assert.equal(await get("vote").inputValue(),"");
     if(round==="2"){
       assert.match(await get("text").innerText(),/修订记录/);
       assert.match(await get("text").innerText(),/保留 2.*修订 1/);
       assert.doesNotMatch(await page.locator("body").innerText(),/浏览器合成意见/);
     }
     await visible();await page.getByText("查看批次、事前判据和评分说明",{exact:true}).click();await visible();
     await page.getByText("查看批次、事前判据和评分说明",{exact:true}).click();
     if(shots&&seat!=="E03")await page.screenshot({path:path.join(shots,"060x-expert-"+round+"-"+width+".png")});
     await get("related").selectOption(String(Number(seat.slice(-1))));
     await get("observable").selectOption("4");
     await get("vote").selectOption(seat==="E03"?"修订":"保留");
     await get("comment").fill('浏览器合成意见，"引文",不可发布\n第二行');
     await get("todo").click();assert.equal(await get("code").textContent(),"C01.D1.1");
     await get("context").locator("summary").click();await visible();
     assert.match(await get("background").innerText(),/题库追问/);
     await get("comment").fill("=1+2");
     await get("vote").selectOption("暂缓");
     await get("task").selectOption("P04.TASK");
     await get("related").selectOption("4");
     await get("task").selectOption("C01.TASK");
     assert.equal(await get("vote").inputValue(),seat==="E03"?"修订":"保留");
     await get("forward").click();
     const draft=await read("save");
     const data=JSON.parse(draft.toString("utf8"));
     assert.equal(data.entries.length,REVIEW_ITEMS);assert.equal(data.seat,seat);
     await page.reload();
     assert.equal(await get("vote").inputValue(),"");
     const load=async value=>get("draft").setInputFiles({name:"draft.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify(value))});
     await load(data);await page.getByText(/已恢复同一轮次/).waitFor();
     assert.equal(await get("code").textContent(),"C01.D1.1");
     assert.equal(await get("comment").inputValue(),"=1+2");
     for(const bad of [{...data,seat:"E05"},{...data,round:3},{...data,batch:"another"}]){
       await page.evaluate(()=>document.getElementById("message").textContent="");
       await load(bad);await get("message").getByText(/不符/).waitFor();
       assert.equal(await get("vote").inputValue(),"暂缓");
     }
     await get("todo").click();
     assert.equal(await get("code").textContent(),"C01.D1.2");
     await get("task").selectOption({index:TASKS-1});
     await get("item").selectOption(String(REVIEW_ITEMS-1));
     assert.equal(await get("forward").isDisabled(),true);
     await get("vote").selectOption("删除");
     assert.ok((await get("progress").innerText()).includes("3 / "+REVIEW_ITEMS));
     page.once("dialog",d=>d.accept());
     const csv=await read("export");
     assert.ok(csv.subarray(0,3).equals(Buffer.from([239,187,191])));
     fs.writeFileSync(path.join(returnDir,seat+".csv"),csv,{flag:"wx"});
     assert.equal(await page.evaluate(()=>localStorage.length+sessionStorage.length),0);
   }catch(e){
     if(shots)await page.screenshot({path:path.join(shots,"060x-expert-error.png")}).catch(()=>{});
     throw e;
   } finally {await ctx.close();}
  }
  assert.deepEqual(errors,[]);assert.deepEqual(traffic,[]);
  console.log("round",round,"3 synthetic reviewers and",REVIEW_ITEMS,"rows, offline OK");
 }finally{await browser.close();}
}
main().catch(e=>{console.error(e);process.exitCode=1});
