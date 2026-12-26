import assert from "node:assert/strict";
import test from "node:test";
import { evaluate, openStaticBrowser, textExpression, waitFor } from "./browser-driver.mjs";

test("岗位训练全程在本机完成，切换能力项不串稿，窄屏可用", {timeout: 45000}, async (t) => {
  const { cdp, origin, errors } = await openStaticBrowser(t, "career");
  const wait = (f, label) => waitFor(f, label, errors);
  const visible = s => evaluate(cdp, textExpression(s));
  const press = async name => {
    const node = `[...document.querySelectorAll('main button, [role=dialog] button')].find(b=>b.getClientRects().length && b.innerText.trim()===${JSON.stringify(name)} && !b.disabled)`;
    await wait(() => evaluate(cdp, `Boolean(${node})`), name);
    await evaluate(cdp, `(${node}).click()`);
  };
  await cdp.send("Fetch.enable", {patterns: [{urlPattern:"*"}]});
  cdp.on("Fetch.requestPaused", async ({ requestId, request }) => {
    const url = new URL(request.url);
    if(url.origin !== origin || !["GET","HEAD"].includes(request.method) || request.postData || url.search.includes("proof-private") ||
       (url.pathname.startsWith("/api/") && url.pathname !== "/api/v1/me")) {
      errors.push("不应出现网络外发、业务提交或额外查询");
      return cdp.send("Fetch.failRequest", {requestId, errorReason:"BlockedByClient"});
    }
    if (url.pathname !== "/api/v1/me") return cdp.send("Fetch.continueRequest",{requestId});
    return cdp.send("Fetch.fulfillRequest",{requestId,responseCode:200,
      responseHeaders:[{name:"Content-Type",value:"application/json"}],
      body:Buffer.from(JSON.stringify({id:"11111111-1111-4111-8111-111111111111",kind:"account",handle:"career-demo",state:"active",consents:[],statusUrl:"/api/v1/me",
        retention:{profileDays:180,guestHours:24,noticeVersion:"1.0.0"},deletion:{requested:false,state:null,requestedAt:null}})).toString("base64")});
  });
  await cdp.send("Page.navigate",{url:origin+"/career/"});
  await press("试用示例");
  await press("分析岗位要求");
  await wait(() => visible("简历依据"),"匹配明细");
  const count = await evaluate(cdp, 'document.querySelectorAll("#career-options button").length');
  assert.ok(count>=2);
  await press("开始专项演练");
  for(const [answer,label] of [["我分析了 proof-private 日志并核对双方记录。","回答第 1 轮"],["我会请项目同事复核，周五一起检查结果。","查看练习反馈"]]){
    await wait(()=>evaluate(cdp,'Boolean(document.querySelector("main textarea"))'),"本轮输入框");
    await evaluate(cdp,'document.querySelector("main textarea").focus()');
    await cdp.send("Input.insertText",{text:answer});
    await press(label);
  }
  await wait(()=>visible("两轮对照"),"完成反馈");
  await cdp.send("Emulation.setDeviceMetricsOverride",{width:360,height:760,deviceScaleFactor:1,mobile:true});
  assert.ok(await evaluate(cdp,'document.documentElement.scrollWidth<=360'));
  await evaluate(cdp,'document.querySelector("#career-options button[aria-pressed=false]").click()');
  await wait(()=>visible("开始专项演练"),"另一能力项");
  assert.equal(await visible("proof-private"),false);
  await press("清空资料");
  await press("确认清空");
  await wait(()=>evaluate(cdp,'document.querySelector("#resume")?.value === "" && document.querySelector("#job")?.value === ""'),"清空输入");
  assert.equal(await evaluate(cdp,'[localStorage, sessionStorage].some(s => JSON.stringify(s).includes("proof-private"))'),false);
  assert.deepEqual(errors.map(String),[]);
});
