// node check-bnb.cjs --dom runs without a browser or npm dependencies.
// Run without --dom with Playwright installed to include phone viewport checks.
// Optional CHROMIUM points to a local browser and BNB_SHOTS to a screenshot directory.
const vm = require("node:vm");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const source = path.resolve(__dirname, "../numeric/mobile/assets/index.html");
const replay = require("../numeric/transfer/ctrl6/replay/result.json");
async function run(browser, width, paired) {
  const height = width < 350 ? 640 : 812;
  const page = await browser.newPage({ viewport: { width, height }, isMobile: true, hasTouch: true, offline: true });
  page.setDefaultTimeout(2500);
  const errors = [];
  page.on("pageerror", e => errors.push(String(e)));
  await page.route(/^https?:/, r => r.abort());
  if (paired) await page.addInitScript(() => {
    window.Native = {paired:()=>true, sync(){}, openControl:()=>true, selectMode:()=>true};
  });
  await page.goto(pathToFileURL(source).href);
  if (paired) await page.evaluate(catalog => {
    const p = JSON.parse(document.getElementById("sampledata").textContent);
    const asOf = Math.floor(Date.now()/1000);
    window.onSync("ok", JSON.stringify({...p, mode:"paper",asOf, catalog:{paper:catalog}}), "paper", "0");
    window.onControl("ok",JSON.stringify({liveBound:false,paperRunning:true,liveRunning:false,ready:true,cap:"0",asOf}),"paper","0");
  }, replay.paper);
  else await page.locator('[data-act="demo"]').first().click();
  await page.locator('nav [data-act="nav2"]').first().click();
  const card = page.locator('[data-strategy-id="bnb_fee_hedge"]');
  assert.equal(await card.count(),1);
  const shot = async stage => {
    if (process.env.BNB_SHOTS) await page.screenshot({path:path.join(process.env.BNB_SHOTS, 'test-bnb-'+width+'-'+(paired?'paired':'demo')+'-'+stage+'.png')});
  };
  await shot("list");
  await card.locator('[data-act="bnHedge"]').first().click();
  const field = k => page.locator('#qp-bnb [data-b="'+k+'"]');
  const read = k => field(k).innerText();
  assert.equal(await field("cash").inputValue(),"15");
  assert.equal(await read("per"),"89.36 U");
  assert.equal(await read("all"),"8,578.56 U");
  await shot("15");
  await field("cash").fill("10");
  assert(await field("results").isHidden());
  assert.match(await read("error"),/当前不会开仓/);
  await shot("10");
  const e = await read("error");
  await field("cash").fill("50");
  assert(await field("results").isVisible());
  assert(await field("error").isHidden());
  const values = await Promise.all(["per","all","qty","buy","margin","pad","free"].map(read));
  const amounts = values.slice(3).map(s=>Math.round(parseFloat(s)*100));
  assert.equal(amounts.reduce((a,b)=>a+b),5000);
  await shot("50");
  const clipped = await page.evaluate(() => Array.from(document.querySelectorAll("#qp-bnb, #qp-bnb *, [data-strategy-id='bnb_fee_hedge'], [data-strategy-id='bnb_fee_hedge'] *")).filter(e=>e.clientWidth>0 && e.scrollWidth>e.clientWidth+1).map(e=>[e.tagName,e.className,e.clientWidth,e.scrollWidth]));
  console.log({width, paired,e,values,clipped,errors});
  assert.deepEqual(errors,[]);
  assert.deepEqual(clipped,[]);
  await page.close();
}
(async()=>{
  for (const paired of [false,true]) runDom(paired);
  if (process.argv.includes("--dom")) return;
  const {chromium} = require("playwright");
  const browser=await chromium.launch({executablePath:process.env.CHROMIUM,headless:true});
  try {for (const w of [390,320,412]) for (const paired of [false,true]) await run(browser,w,paired);}
  finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1});

function runDom(paired) {
  const src = fs.readFileSync(source, "utf8");
  const raw = src.split("<script>")[1].split("</script>")[0];
  const sample = src.split('id="sampledata" type="application/json">')[1].split("</script>")[0];
  const fields = {}, listeners = {}, calls = [];
  const elements = { app:{}, overlay:{hidden:true}, code:{}, notice:{}, pick:{}, sampledata:{textContent:sample} };
  const root = {
    querySelector(selector) {
      const key = selector.split('"')[1];
      if(!fields[key]) {
        const item = elements.overlay.innerHTML.split('data-b="'+key+'"');
        assert.equal(item.length, 2, key);
        const value = item[1].split(">")[0].match(/value="([^"]*)"/)?.[1];
        fields[key] = { value,children:Array.from({length:4},()=>({style:{}})),setAttribute(){} };
      }
      return fields[key];
    },
    addEventListener(type,fn){listeners[type]=fn},
    contains:()=>true
  };
  elements["qp-bnb"]=root;
  const document = {getElementById:k=>elements[k],addEventListener:(type,fn)=>{listeners[type]=fn}};
  const Native = {paired:()=>paired, sync:()=>calls.push("sync"), openControl:()=>true, selectMode:()=>true};
  const context = vm.createContext({document,window:{Native,scrollTo(){}},setInterval(){}});
  vm.runInContext(raw,context);
  listeners.DOMContentLoaded();
  if (paired) {
    const asOf = Math.floor(Date.now()/1000);
    context.window.onSync("ok", JSON.stringify({...JSON.parse(sample), mode:"paper",asOf, catalog:{paper:replay.paper}}), "paper", "0");
    context.window.onControl("ok",JSON.stringify({liveBound:false,paperRunning:true,liveRunning:false,ready:true,cap:"0",asOf}),"paper","0");
  } else context.click("demo");
  context.click("nav2");
  assert(elements.app.innerHTML.includes('data-act="bnHedge"'));
  context.click("bnHedge");
  assert(!elements.overlay.hidden);
  assert.equal(fields.cash.value,"15");
  assert.equal(fields.per.textContent,"89.36 U");
  assert.equal(fields.all.textContent,"8,578.56 U");
  fields.cash.value="10";
  listeners.input();
  assert(fields.results.hidden);
  assert.match(fields.error.textContent,/13\.98 U/);
  fields.cash.value="50";
  listeners.input();
  assert(!fields.results.hidden);
  assert(fields.error.hidden);
  assert.equal(fields.per.textContent,"1,091.86 U");
  assert.equal(fields.all.textContent,"104,818.56 U");
  context.click("close");
  assert(elements.overlay.hidden);
  assert.deepEqual(calls,paired?["sync"]:[]);
  console.log("PASS 15 / 10 / 50 U",paired?"paired":"demo");
}
