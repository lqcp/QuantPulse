const bnbHedge=(()=>{
function bnbPlan(input,price,n=48) {
 const valid=(s,d)=>new RegExp('^(0|[1-9][0-9]{0,7})(\\.[0-9]{1,'+d+'})?$').test(s);
 if(!valid(input,2)||!valid(price,8)||!Number.isInteger(n)||n<1||n>48)return null;
 const dec=(s,d)=>{let [a,b='']=String(s).split('.');return BigInt(a+b.padEnd(d,'0'))};
 const b=dec(input,2),p=dec(price,8),S=100000000n,F=1000000n;
 if(b<=0n||p<S||p>100000n*S)return null;
 const ask=p,mark=p===45280000000n?45309877893n:p,idx=p===45280000000n?45271310575n:p;
 const min=(a,c)=>a<c?a:c, up=(a,c)=>(a+c-1n)/c;
 const need=q=>[up(q*ask*101n,100n*S),up(q*mark*3n,10n*S),up(q*mark,1000n*S)];
 const total=q=>need(q).reduce((a,c)=>a+c,0n),q0=up(500n*S,mark);
 const limit=b*85n/100n,minimum=up(total(q0)*100n,85n);
 const val=v=>Number(v)/100;
 let q=min(min(limit*S*1000n/(ask*1010n+mark*301n),200000n),100000000n*100n*S/(ask*101n));
 while(q>=q0&&total(q)>limit)q--;
 if(q<q0)return {ok:false,minimum:val(minimum),minQty:val(q0)};
 const flow=x=>min(x*ask*101n*BigInt(n),(b-total(x))*100n*S);
 let lo=q0,hi=q;
 while(lo<hi){
   const mid=(lo+hi)/2n;
   if(mid*ask*101n*BigInt(n)>=(b-total(mid))*100n*S)hi=mid;
   else lo=mid+1n;
 }
 q=lo>q0&&flow(lo-1n)>=flow(lo)?lo-1n:lo;
 const [buy,margin,pad]=need(q),free=b-buy-margin-pad;
 const one=q*idx*100000n/(S*36n);
 const sides=2n*BigInt(n),round=one/2n;
 const qtyFee=min(q*F/2n,free*F*S*100n/(sides*ask*101n));
 const per=qtyFee*idx*100000n/(F*S*36n);
 return {ok:true,quantity:val(q),minimum:val(minimum),minQty:val(q0),
  buyLimit:val(buy),margin:val(margin),initial:val(up(q*mark,5n*S)),
  tradingBuffer:val(pad),available:val(free),oneWay:val(one),
  roundTrip:val(round),perRound:val(per),daily:val(per*sides),
  refillVolume:val(free*idx*100n*100000n/(ask*101n*36n))};
}
function bindBnb(root){
 const field=k=>root.querySelector('[data-b="'+k+'"]'),show=(k,v)=>{field(k).textContent=v};
 const fmt=x=>x.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})+' U';
 let snapshot=null,waiting=null,valid=false,notice='',expiry;
 const mode=env,nonce=modeNonce,real=mode==='live',label=real?'实盘':'模拟盘';
 const statusNames={stopped:'已停止',running:'运行中',blocked:'已拦截',pending:'处理中',paused:'已暂停'};
 const connected=!!(auth&&!sample&&N&&N.bnbStatus&&N.bnbRequest);
 const open=()=>connected&&auth&&!sample&&page===2&&scopeMatches(mode,nonce)
   &&!$('overlay').hidden&&$('qp-bnb')===root;
 const fresh=()=>open()&&visible&&snapshot&&!waiting&&Date.now()>=snapshot.at&&Date.now()-snapshot.at<45000;
 const canStart=()=>fresh()&&valid&&snapshot.ready&&!snapshot.active&&snapshot.state==='stopped';
 const stoppable=s=>!!(s&&(s.active||(['paused','blocked','pending'].includes(s.state)&&Number(s.budget)>0)));
 const canStop=()=>fresh()&&stoppable(snapshot);
 function paint(){
   const s=snapshot,active=stoppable(s);
   field('command').hidden=!connected;
   field('refresh').hidden=!connected;
   field('refresh').disabled=!!waiting;
   field('start').hidden=active;
   field('stop').hidden=!active;
   field('start').disabled=!canStart();
   field('stop').disabled=!canStop();
   field('position').hidden=!active;
   if(!connected){
     show('state',sample?'离线试算':'仅可试算');
     show('reason',sample?'连接服务器后，在首页选择模拟盘或实盘。':'请更新应用并连接服务器。');
     return
   }
   show('state',label+' · '+(waiting?(waiting.action==='status'?'正在查询':'等待确认或执行结果'):s?statusNames[s.state]:'状态待核实'));
   const ready=!s?'':s.state==='stopped'&&s.ready?'已就绪':'暂不具备启动条件';
   show('reason',notice||(waiting?'请等待本次操作完成。':'')||(s&&s.reason)||(active?'已登记下列对冲预算。':ready)||'请刷新状态。');
   if(active)show('position','登记预算 '+s.budget+' U · '+s.rounds+' 轮 · 剩余 '+s.remaining+' U · 对冲 '+s.quantity+' BNB');
   field('risk').className=real?'qb-warning':'';
   const risk=real?'实盘会使用真实资金，存在价差、资金费及逐仓强平风险。':'模拟盘不使用真实资金。';
   show('risk',risk+(active?'修改试算值不会调整持仓。停止后须自行管理未平仓位。':'仅提交预算和轮数，需再次确认。可在首页切换账户。'));
   show('start','启动'+label+(valid?' · '+field('cash').value.trim()+' U / '+Number(field('rounds').value)+' 轮':''));
   show('stop','停止'+label+'对冲');
 }
 function invalidate(msg){
   if(typeof clearTimeout==='function')clearTimeout(expiry);
   waiting=null;snapshot=null;notice=msg;paint()
 }
 function arm(ms){
   if(typeof setTimeout!=='function')return;
   clearTimeout(expiry);
   expiry=setTimeout(()=>{if(open())invalidate(waiting?'请求超时，结果未知，请刷新核实。':'状态已过期，请刷新。')},ms);
 }
 function request(action){
   if(!open()||!visible||waiting)return;
   draw();
   const start=action==='start';
   if((start&&!canStart())||(action==='stop'&&!canStop()))return;
   waiting={action,at:Date.now()};notice='';paint();arm(action==='status'?15000:90000);
   try{
     const ok=action==='status'?N.bnbStatus():N.bnbRequest(action,start?Number(field('cash').value).toFixed(2):'',start?String(Number(field('rounds').value)):'');
     if(!ok)invalidate('未能提交，请刷新核实。')
   }catch(e){invalidate('无法确认请求结果，请刷新。')}
 }
 window.onBnbStatus=(status,raw,source)=>{
   if(!open()||!visible||!waiting||source!==mode)return;
   const age=Date.now()-waiting.at;
   if(age<0||age>=(waiting.action==='status'?15000:90000))return invalidate('响应过期，请刷新。');
   if(status!=='ok')return invalidate(status==='cancelled'?'已取消，请刷新。':status==='unauthorized'?'当前账户无管理权限。':'未能核实状态，请刷新。');
   try{
     const d=JSON.parse(raw);
     if(!d||d.mode!==mode||!Object.prototype.hasOwnProperty.call(statusNames,d.state)||
        typeof d.active!=='boolean'||typeof d.ready!=='boolean'||typeof d.state!=='string')throw Error();
     snapshot={...d,at:Date.now()};waiting=null;notice='';paint();arm(45000);
   }catch(e){invalidate('状态数据无效，请刷新。')}
 };
 onHide=()=>{if(open())invalidate('请重新核对账户状态。')};
 function draw(){
  const cash=field('cash').value.trim(),pr=field('price').value.trim(),n=Number(field('rounds').value);
  const p=/^[1-9][0-9]?$/.test(field('rounds').value)?bnbPlan(cash,pr,n):null;
  valid=!!(p&&p.ok);
  paint();
  const snap=Number(pr)===452.8;
  show('time',snap?'BNB 452.80 U · 12 月 24 日 02:58 快照 · 调整价格':'自设 BNB 参考价 · '+(Number(pr)>0?Number(pr):'—')+' U');
  show('basis',snap?'现货卖一 452.80 · 标记价 453.0988 · 指数 452.7131':'自设价格同时用于现货、标记价和抵扣估值');
  field('results').hidden=!(p&&p.ok);
  field('error').hidden=!!(p&&p.ok);
  if(!p){show('error','请输入正数预算，最多两位小数。轮数为 1 至 48 的整数，参考价格在 1 至 100,000 U 之间。');return}
  if(!p.ok){show('error','按本策略，最少对冲 '+p.minQty.toFixed(2)+' BNB，含预留资金需要 '+fmt(p.minimum)+'，还差 '+fmt(p.minimum-Number(cash))+'。当前不会开仓。');return}
  show('per',fmt(p.perRound));show('note',n+' 轮等额开平 · 扣费后补足');
  show('all',fmt(p.daily));show('qty',p.quantity.toFixed(2)+' BNB');
  show('buy',fmt(p.buyLimit));show('margin',fmt(p.margin));show('pad',fmt(p.tradingBuffer));show('free',fmt(p.available));
  show('round',fmt(p.roundTrip));show('single',fmt(p.oneWay));
  field('bar').setAttribute('aria-label','买币 '+fmt(p.buyLimit)+'，保证金 '+fmt(p.margin)+'，手续费 '+fmt(p.tradingBuffer)+'，备用金 '+fmt(p.available));
  [p.buyLimit,p.margin,p.tradingBuffer,p.available].forEach((x,i)=>{field('bar').children[i].style.width=(x/Number(cash)*100)+'%'});
 }
 root.addEventListener('input',draw);
 root.addEventListener('click',e=>{
   const el=e.target.closest('button');
   if(!el||!root.contains(el)||el.disabled)return;
   if(el.dataset.u){field('cash').value=el.dataset.u;draw();return}
   if(!e.isTrusted)return;
   if(el===field('refresh'))request('status');
   if(el===field('start'))request('start');
   if(el===field('stop'))request('stop');
 });
 draw();
 if(connected)request('status');
}
 let onHide=()=>{};
 if(typeof window!=='undefined'&&typeof window.onVisibility==='function'){
   const visibility=window.onVisibility;
   window.onVisibility=b=>{if(!b)onHide();visibility(b)};
 }
 const title="BNB 手续费对冲策略";
 function detail(){
   showModal(title,`<section id="qp-bnb" aria-label="BNB 对冲控制与试算">
<div class="qb-status" aria-live="polite">
 <div class="qb-line"><strong data-b="state">正在核对状态</strong><button type="button" data-b="refresh" disabled>刷新状态</button></div>
 <div class="text-small" data-b="reason"></div>
 <div data-b="position" hidden></div>
</div>
<div class="viz-controls">
<label class="form-label">总预算（USDT）<input class="form-control" data-b="cash" value="15" inputmode="decimal" maxlength="11" autocomplete="off"></label>
<label class="form-label">计划开平轮数<input class="form-control" data-b="rounds" type="number" inputmode="numeric" min="1" max="48" step="1" value="48"></label>
</div>
<div class="viz-row" data-b="picks"><button class="btn" type="button" data-u="10">10 U</button><button class="btn" type="button" data-u="15">15 U</button><button class="btn" type="button" data-u="50">50 U</button><button class="btn" type="button" data-u="100">100 U</button></div>
<details><summary class="text-small text-muted"><span data-b="time"></span></summary>
<label class="form-label">BNB 参考单价（USDT）<input class="form-control" data-b="price" value="452.80" inputmode="decimal" autocomplete="off" maxlength="15"></label>
<div class="text-small text-muted" data-b="basis"></div></details>
<div role="alert" class="text-destructive" data-b="error" hidden></div>
<div data-b="command" hidden>
 <div data-b="risk"></div>
 <button type="button" data-b="start" disabled>启动</button>
 <button type="button" data-b="stop" disabled hidden>停止</button>
</div>
<div data-b="results" aria-live="polite">
<div class="viz-grid">
<div class="card viz-stat"><div class="text-muted">每轮可开名义仓位</div><div class="viz-stat-value tabular-nums" data-b="per"></div><div class="text-small text-muted" data-b="note"></div></div>
<div class="card viz-stat"><div class="text-muted">累计成交额（开仓＋平仓）</div><div class="viz-stat-value tabular-nums" data-b="all"></div><div class="text-small text-muted">包含最后一笔补币</div></div>
</div>
<div class="qb-line"><span>持有 BNB 和等量逐仓空头</span><strong data-b="qty"></strong></div>
<div data-b="bar" role="img" class="qb-bar"><span></span><span></span><span></span><span></span></div>
<div class="qb-line"><span><i></i>买币上限</span><b data-b="buy"></b></div>
<div class="qb-line"><span><i></i>逐仓保证金</span><b data-b="margin"></b></div>
<div class="qb-line"><span><i></i>预留开平费用</span><b data-b="pad"></b></div>
<div class="qb-line"><span><i></i>补币和追加保证金共用</span><b data-b="free"></b></div>
<hr>
<div class="qb-line"><span>仅用现有 BNB 开平一次</span><b data-b="round"></b></div>
<div class="qb-line text-small text-muted"><span>仅单边成交</span><span data-b="single"></span></div>
</div>
</section><div class="hint">按 5 倍逐仓计算，保证金占空头名义额 30%，已含初始保证金。至少保留 15% 预算。换币价差上限 1%，预留合约开平费用 0.1%。</div><div class="hint">按股票永续双边吃单、单边费率 0.036% 估算。一次开平按耗尽现有 BNB 计算。多轮按全部补回估算，备用金不按日重置。追加保证金和资金费会减少可补金额。参考价只用于试算，启动时以服务端校验为准。</div>`);
   bindBnb(document.getElementById("qp-bnb"));
 }
 function entry(u,term,fav){
   if(u.list==="fav"&&!u.star.includes("bnb_fee_hedge"))return "";
   if(!("bnb 手续费对冲策略 bnbusdt 补币 逐仓 闪兑 预算 费率 资金管理".includes(term.replace(/^bnb手/,"bnb 手"))))return "";
   const act="bnHedge";
   const id='<div class="qp-bnb-id"><span class="qp-bnb-icon" aria-hidden="true">B</span><div><strong>'+title+'</strong><small>BNBUSDT · 逐仓 · '+(sample?'试算':modeTitle())+'</small></div></div>';
   return '<article class="plEntry" data-strategy-id="bnb_fee_hedge"><div class="plRow">'+btn(act,id,"plName")+fav+btn(act,sample?'试算':'管理','plPill ink')+'</div>'+btn(act,'<div class="plBar"><span>输入总金额，计算对冲数量与可用名义仓位</span>'+ic('right',14)+'</div>','plWhole')+'</article>'
 }
 return {entry,detail,plan:bnbPlan};
})();
