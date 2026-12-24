const fs=require('fs'),assert=require('assert'),vm=require('vm');
const src=fs.readFileSync('mobile/assets/index.html','utf8'),raw=src.split('<script>')[1].split('</script>')[0];
const sample=src.split('id="sampledata" type="application/json">')[1].split('</script>')[0];
assert(!/localStorage|sessionStorage|indexedDB|N\.cache|本机缓存/.test(raw));
function make(paired=false){
 const app={innerHTML:''},overlay={hidden:true},code={value:''},notice={textContent:''},pick={};
 const elements={app,overlay,code,notice,graph:{},sampledata:{textContent:sample},search:{},quoteRows:{},pick};
 let ready,clock,req=[],hist=[],stop=0,forgot=0,ended=0;
 let en='paper',stamp='0'; const Native={openControl:()=>true,selectMode:(e,n)=>{en=e;stamp=n;return true},paired:()=>paired,sync:v=>req.push(v),history:(r,b)=>{hist.push([r,b]);return true},cancelHistory:()=>stop++,forget:()=>forgot++,finishApp:()=>ended++};
 const calls=[];
 for(const [name,fn] of Object.entries(Native))Native[name]=(...args)=>{calls.push(name);return fn(...args)};
 const env={document:{getElementById:k=>elements[k],addEventListener:(a,b)=>{if(a==='DOMContentLoaded')ready=b}},setInterval:f=>{clock=f},console,window:{scrollTo:()=>{},Native}};
 vm.createContext(env);const run=s=>vm.runInContext(s,env);
 run(raw);ready();
 const act=a=>run('click('+JSON.stringify(a)+')'),sync=(status,d,m=en,n=stamp)=>env.window.onSync(status,JSON.stringify({mode:m,asOf:Math.floor(Date.now()/1000),...d}),m,n),history=(status,d,m=en,n=stamp)=>env.window.onHistory(status,JSON.stringify({mode:m,...d}),m,n);
 return {calls,control:env.window.onControl,act,sync,history,app,overlay,code,notice,pick,run,req,hist,stop:()=>stop,forgot:()=>forgot,ended:()=>ended,back:env.window.appBack,vis:env.window.onVisibility,clock}
}
const d=JSON.parse(sample);d.asOf=Date.now()/1000;d.historyEnabled=true;
const s=d.strategies[0],v=d.strategies[1],one=s.account.trades[0];
s.account.more=v.account.more=true;v.id=s.id;v.run='paper/demo1/0';v.archived=true;v.name=s.name;v.account.trades[0].id=one.id;
const u=make();const {act,app,overlay,back,history,run}=u;
assert(app.innerHTML.includes('连接你的服务器'));act('demo');assert(app.innerHTML.includes('离线预览'));act('nav3');assert(app.innerHTML.includes('虚构演示'));act('detail:0');assert(overlay.innerHTML.includes('首次续仓'));back();back();back();assert(app.innerHTML.includes('连接你的服务器'));
u.code.value='ABC';act('pair');assert(u.notice.textContent.includes('24'));u.code.value='ABCD'.repeat(6);act('pair');assert.equal(u.req[0],u.code.value);u.sync('ok',d);
for(const i of [0,2,4,3]){
 act('nav'+i);assert(!/undefined|>null<|NaN/.test(app.innerHTML),i);
}
assert.equal(run('shown.length'),2);act('tab:STOP');assert.equal(run('shown.length'),1);act('detail:0');assert(overlay.innerHTML.includes('止损确认时间'));back();
act('nav2');act('strategy:0');act('openrecords:0');assert(app.innerHTML.includes('加载更早'));act('more');assert.deepEqual(u.hist[0],[s.run,String(one.opened)]);
history('pending');assert(app.innerHTML.includes('稍后可再次加载'));act('more');history('network');assert(app.innerHTML.includes('本次会话'));
act('more');history('ok',{run:s.run,trades:[one,{...one,id:'prev',opened:one.opened-7200}],more:true});assert.equal(run('shown.length'),2);
act('more');assert.equal(u.hist.at(-1)[1],String(one.opened-7200));u.pick.onchange({target:{value:v.run}});assert.equal(u.stop(),1);history('ok',{run:s.run,trades:[{...one,id:'old'}],more:false});assert.equal(run('shown.length'),1);
act('more');history('ok',{run:v.run,trades:[],more:false});assert(app.innerHTML.includes('已加载全部'));assert(!app.innerHTML.includes('data-act="more"'));
act('nav2');act('strategy:0');act('openrecords:0');back();assert.equal(run('page'),2);
act('nav3');u.pick.onchange({target:{value:s.run}});act('more');history('unauthorized');assert.equal(u.forgot(),1);assert(run('!D&&!shown.length&&!Object.keys(past).length&&!auth'));assert(overlay.hidden);assert(app.innerHTML.includes('连接你的服务器'));
u.sync('ok',d);assert(run('!D'));
const x=make(true);assert.deepEqual(x.req,['']);x.sync('network');assert(x.app.innerHTML.includes('无需重新输入'));x.act('retry');assert.deepEqual(x.req,['','']);
let evil='<img src=x onerror=alert(1)>';d.strategies[0].name=evil;one.id=evil;one.symbol=evil;(d.market.quotes||=[]).push([evil,'HK',55,5,one.opened]);d.candles[evil]=[];
x.sync('ok',d);
for(const i of [0,2,4,3]){x.act('nav'+i);assert(!x.app.innerHTML.includes(evil))}
x.act('detail:0');assert(!x.overlay.innerHTML.includes(evil));x.back();
x.act('refresh');x.sync('network');assert(x.app.innerHTML.includes('本次会话'));x.clock();x.sync('unauthorized');assert(x.app.innerHTML.includes('连接你的服务器'));assert(x.run('D===null'));
const e=make(true);e.sync('ok',{market:{},strategies:[],asOf:d.asOf});e.act('nav3');assert(e.app.innerHTML.includes('暂无交易记录'));e.act('server');e.act('reset');e.act('forget');assert.equal(e.forgot(),1);assert(e.run('D===null'));e.back();assert.equal(e.ended(),1);
console.log('UI OK · offline demo, auth, retries, cancellation, pagination, versions, detail, empty states, XSS, logout');
const f=make(true),s0=JSON.parse(sample);
s0.historyEnabled=true;s0.strategies[0].account.more=true;
const cur=s0.strategies[0],edge=cur.account.trades[0];
f.sync('ok',s0);f.act('nav3');f.pick.onchange({target:{value:cur.run}});f.act('more');
f.history('ok',{run:cur.run,trades:[{...edge,id:'prev',opened:edge.opened-7200}],more:false});
assert.equal(f.run('shown.length'),2);f.clock();f.sync('ok',s0);assert.equal(f.run('shown.length'),2);
cur.account.trades=[{...edge,id:'newer',opened:edge.opened+7200}];f.clock();f.sync('ok',s0);
assert.equal(f.run('shown.length'),1);assert(f.app.innerHTML.includes('近期交易已更新'));f.act('more');
assert.equal(f.hist.at(-1)[1],String(edge.opened+7200));
f.history('ok',{run:cur.run,trades:[edge],more:false});assert.equal(f.run('shown.length'),2);
f.act('detail:0');s0.strategies.shift();f.clock();f.sync('ok',s0);
assert(f.overlay.hidden);assert.equal(f.run('Object.keys(past).length'),0);
console.log('UI checks passed for a moving page boundary and partial revocation');

function checkMode(a,tab,mode) {
 const html=a.app.innerHTML;
 assert(!html.includes('data-act="switchEnv"'),'Removed old whole-control toggle');
 const envButtons=[...html.matchAll(/<button\b[^>]*data-act="env:(live|paper)"[^>]*>/g)];
 assert.equal(a.run('page'),tab);
 assert.equal(a.run('env'),mode);
 if(!tab){
  assert.deepEqual(envButtons.map(m=>m[1]),['live','paper'],'Live left, paper right on home only');
  for(const [button,env] of envButtons)assert(button.includes('aria-pressed="'+String(mode===env)+'"'));
 }else{
  assert.equal(envButtons.length,0,'No switching outside home');
  const header=(html.match(/<header\b[^>]*>([\s\S]*?)<\/header>/)||[])[1]||'';
  assert(/class="[^"]*\baccountBadge\b/.test(header) && header.includes(mode==='live'?'实盘':'模拟盘'));
  assert(!/<button\b[^>]*\baccountBadge\b/.test(header));
 }
 const calls=a.calls.length;
 a.act('env:'+(tab?(mode==='paper'?'live':'paper'):mode));
 assert.equal(a.run('env'),mode);
 assert.equal(a.calls.length,calls,'Repeated or non-home selection must not contact Native');
}
for(const i of [0,2,4,3]){
 const a=make(true),paper=JSON.parse(sample),real=JSON.parse(sample);
 paper.mode='paper';paper.historyEnabled=true;paper.strategies[0].account.more=true;
 real.mode='live';real.connected=true;real.status='LIVE_OK';
 for(const t of real.strategies){t.run=t.run.replace('paper/','live/');t.name='REAL-FIXTURE'}
 a.sync('ok',paper);a.act('nav'+i);checkMode(a,i,'paper');
 if(i===3){
   a.pick.onchange({target:{value:paper.strategies[0].run}});
   a.act('more');assert(a.run('loadingHistory'));a.act('detail:0');assert(!a.overlay.hidden);
   a.act('env:live');assert(a.run('loadingHistory&&env==="paper"'));
 }
 a.act('nav0');checkMode(a,0,'paper');a.act('env:live');checkMode(a,0,'live');
 assert(a.overlay.hidden&&!a.overlay.innerHTML);
 assert(a.run('env==="live"&&D===null&&shown.length===0&&selected===""&&!loadingHistory&&!Object.keys(past).length'));
 if(i===3)assert(a.stop()>0,'Switching via home should cancel history');
 a.history('unauthorized',{},'paper','0');a.sync('ok',paper,'paper','0');
 assert(a.run('D===null&&busy&&auth'));
 a.sync('ok',{connected:false,reason:'not_configured'});
 assert(a.app.innerHTML.includes('实盘未接入')||a.app.innerHTML.includes('实盘尚未接入'));assert(!a.app.innerHTML.includes('QQQ'));
 a.act('nav'+i);checkMode(a,i,'live');a.act('nav0');
 a.act('retry');a.sync('ok',paper);assert(a.run('!D&&auth'));
 a.act('retry');a.sync('ok',real);assert(a.run('D.mode==="live"'));
 assert(!a.app.innerHTML.includes('paper/'));checkMode(a,0,'live');
 a.act('nav'+i);checkMode(a,i,'live');a.act('nav0');
 a.act('env:paper');a.sync('ok',real,'live','1');a.sync('ok',paper,'paper','0');
 assert(a.run('D===null&&busy&&env==="paper"'));
 a.sync('ok',paper);assert(a.run('D.mode==="paper"'));
 assert(!a.app.innerHTML.includes('REAL-FIXTURE'));assert(!a.app.innerHTML.includes('live/'));
 a.act('env:live');a.sync('unauthorized');assert(a.app.innerHTML.includes('没有实盘查看权限'));
 assert.equal(a.forgot(),0);a.act('env:paper');a.sync('ok',paper);assert(a.run('auth&&D.mode==="paper"'));
}
console.log('Home-only live/paper segment, inactive badges, cancellation, stale and denied replies passed');

{
 const a=make(true),p=JSON.parse(sample),r=JSON.parse(fs.readFileSync('transfer/ctrl6/replay/result.json','utf8'));
 const status={liveBound:false,paperRunning:true,liveRunning:false,ready:true,cap:'0',asOf:Math.floor(Date.now()/1000)};
 a.sync('ok',{...p,catalog:{paper:r.paper}}); a.control('ok',JSON.stringify(status),'paper','0');
 const view=()=>a.app.innerHTML;
 const on=(act,b=view())=>b.includes('data-act="'+act+'"');
 const curves=()=>a.overlay.innerHTML.match(/<path\b[^>]*class="trialCurve"[^>]*\bd="([^"]+)"/)[1];
 const proposals=[];
 a.run('window.Native').openPlan=json=>{proposals.push(JSON.parse(json));return true};
 for(const mode of ['paper','live']){
   if(mode==='live'){
      a.act('nav0');a.act('env:live');a.sync('ok',{connected:false,reason:'not_configured',catalog:{live:r.live}});
      a.control('ok',JSON.stringify(status),'live','1');
   }
   assert(!/白名单|出口 IP/.test(view()));
   a.act('nav2');checkMode(a,2,mode);
   assert.equal((view().match(/class="plEntry"/g)||[]).length,3);
   assert(on('bnHedge') && view().includes('BNB 手续费对冲策略'));
   for(const key of ['paper','live']){
     const rotate=key==='paper',baseStop=rotate?25:30;
     const plan=(action,stop)=>{
       a.act(action);
       if(mode==='live')assert.deepStrictEqual(proposals.shift(),{strategy:rotate?'rotate236':'zhipu',
         params:{days:60,stop,score:0,side:'both',samples:1,usage:100}});
       assert.equal(proposals.length,0);
     };
     assert(on('backtest:'+key));a.act('plPeriod:all');a.act('backtest:'+key);
     assert(!a.overlay.hidden);
     assert(a.overlay.innerHTML.includes(rotate?'每段止损 2.5%':'每半小时重设止损，幅度为 3%'));
     assert(a.overlay.innerHTML.includes(rotate?'127.56%':'450.04%'));
     if(key==='paper'){a.act('plPeriod:180');assert(a.overlay.innerHTML.includes('180 天'));a.act('plPeriod:all')}
     assert.equal(on('plDefault',a.overlay.innerHTML),mode==='live');
     plan('plDefault',baseStop);
     a.act('plTab:tune');
     const original=curves();assert(!a.overlay.innerHTML.includes('baseCurve'));
     assert(a.overlay.innerHTML.match(/id="val-stop"[^>]*value="([^"]+)"/)[1]===(baseStop/10).toFixed(1));
     // A deliberate 3% setting on 236 must survive opening the baseline tab.
     const custom=rotate?30:31;
     for(let v=baseStop;v<custom;v++)a.act('tune:stop:1');
     a.act('plTab:stats');plan('plDefault',baseStop);
     a.act('plTab:tune');plan('plCustom',custom);
     assert.notEqual(curves(),original);
     a.act('tuneReset');plan('plCustom',baseStop);
     assert.equal(curves(),original);
     assert.equal((a.overlay.innerHTML.match(/type="range"/g)||[]).length,key==='live'?4:7);
     if(key==='live'){
       const fixed=a.overlay.innerHTML;
       assert(['08:00 – 08:30','09:30 – 11:00','13:00 – 13:30','450.04%'].every(t=>fixed.includes(t)));
       assert(!/slider-(days|samples|score)/.test(fixed));
     }
     for(const k of ['days','stop','fee','usage','samples','score','slippage'])a.act('tune:'+k+':'+(k==='usage'?-1:1));
     a.act('tune:side:short');assert.notEqual(curves(),original);
     assert(!/undefined|>null<|NaN/.test(a.overlay.innerHTML));
     assert.equal(on('plCustom',a.overlay.innerHTML),mode==='live');
     const nc=a.calls.length;a.act('plTab:fund');a.act('plTab:tune');a.act('tuneReset');
     assert.equal(curves(),original);assert.equal(a.calls.length,nc);a.act('close');assert(!on('plPeriod:180'));
   }
   a.act('plFav:live');a.act('plFilter:fav');assert(!on('backtest:paper')&&on('backtest:live'));a.act('plFilter:all')
 }
 // Both the frozen fixture above and a current replay are allowed, but unknown data is rejected.
 const current={since:1769610600,until:1797523200,count:6202,returnPct:127.55864223018216,feePct:0.04};
 a.act('nav0');a.act('env:paper');a.sync('ok',{...p,catalog:{paper:current}});a.act('nav2');
 assert(on('backtest:paper'));
 a.clock();a.sync('ok',{...p,catalog:{paper:{...current,count:6201}}});
 assert(!on('backtest:paper')&&view().includes('回测数据待同步'));
 console.log('Scoped live controls, historical curves, 236 2.5% / Zhipu 3% defaults, custom plans, reset and catalog checks passed.');
}
{

 const a=make(true),p=JSON.parse(sample),now=Math.floor(Date.now()/1000);
 const runs=['live/baseline/ROTATE236','live/baseline/ZHIPUUSDT'];
 a.sync('ok',p);a.act('env:live');
 const s=p.strategies[0];
 const real={...p,mode:'live',status:'LIVE_OK',connected:true,timerActive:true,enabled:true,activeRuns:runs,strategies:runs.map((run,i)=>({...s,run,active:true,enabled:true,name:'strat'+i,account:{...s.account,managed:true,position:{symbol:'ZHIPUUSDT',side:1,entryT:now-200,entryPrice:13.44}}})),strategyFunds:{}};
 runs.forEach((run,i)=>real.strategyFunds[run]={run,net:i?-52:2,count:1,curve:[[now-500,0],[now-300,i?-52:2]],principalUSDT:i?351:494,position:{symbol:'ZHIPUUSDT',side:1,qty:i?0.75:1.25,entryPrice:13.44}});
 a.sync('ok',real);a.control('ok',JSON.stringify({liveBound:true,paperRunning:true,liveRunning:true,ready:true,cap:'845',asOf:now}),'live','1');
 assert(a.run('managedPositions()').includes('0.75')&&a.run('managedPositions()').includes('1.25'));
 a.act('nav4');assert(a.app.innerHTML.includes('351.00')&&a.app.innerHTML.includes('494.00'));
 assert(a.app.innerHTML.includes('-52.00')&&a.app.innerHTML.includes('+2.00'));
 a.run("D.strategies[0].status='LIVE_OK';D.strategies[1].status='BLOCKED';D.status='BLOCKED';D.paused=false;D.strategies.forEach(x=>x.ready=true)");
 assert.equal(a.run('stateOf(D.strategies[0])'),'运行中');assert.equal(a.run('stateOf(D.strategies[1])'),'已拦截');
 assert.equal(a.run('countStatus().live.length'),1);
 console.log('Two independent active live strategy principals, quantities and PnL passed')
}
{
 const a=make(true),p=JSON.parse(sample),now=Math.floor(Date.now()/1000);
 p.wallet={mode:'paper',asOf:now,stale:false,balance:10000.12,available:9000.12,unrealized:124.21,equity:10124.33,change:124.33,since:now-600,curve:[[now-600,10000],[now-300,9840],[now,10124.33]],strategy:{run:p.strategies[0].run,net:-77.21,count:4,curve:[[now-600,-20],[now-300,10],[now,-77.21]]}};
 a.sync('ok',p);a.act('nav4');
 assert(src.includes('--up:#d72642;--down:#008057'));
 assert(src.includes('color-scheme:light')&&!src.includes('color-scheme:dark'));
 assert.equal(a.run('[tone(1),tone(-1),tone(0)].join(",")'),'up,down,');
 let page=()=>a.app.innerHTML;
 assert(page().includes('10,124.33')&&page().includes('class="up">+124.21')&&page().includes('class="down">-77.21'));
 assert(page().includes('#d72642')&&page().includes('#008057'));
 a.act('minePrivacy');assert(!page().includes('10,124.33')&&!page().includes('77.21')&&!page().includes('124.21'));
 a.act('minePrivacy');assert(page().includes('10,124.33'));
 a.act('nav0');a.act('env:live');assert(!page().includes('10,124.33')&&!page().includes('77.21'));
 console.log('Wallet red up / green down, privacy and account switching passed');
}
