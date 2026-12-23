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
 function draw(){
  const cash=field('cash').value.trim(),pr=field('price').value.trim(),n=Number(field('rounds').value);
  const p=bnbPlan(cash,pr,n);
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
 root.addEventListener('click',e=>{const el=e.target.closest('[data-u]');if(el&&root.contains(el)){field('cash').value=el.dataset.u;draw()}});
 draw();
}
 const title="BNB 手续费对冲策略";
 function detail(){
   showModal(title,"<section id=\"qp-bnb\" aria-label=\"对冲预算与仓位试算\">\n<div class=\"viz-controls\">\n<label class=\"form-label\">总预算（USDT）<input class=\"form-control\" data-b=\"cash\" value=\"15\" inputmode=\"decimal\" maxlength=\"11\" autocomplete=\"off\"></label>\n<label class=\"form-label\">计划开平轮数<input class=\"form-control\" data-b=\"rounds\" type=\"number\" inputmode=\"numeric\" min=\"1\" max=\"48\" step=\"1\" value=\"48\"></label>\n</div>\n<div class=\"viz-row\" data-b=\"picks\"><button class=\"btn\" type=\"button\" data-u=\"10\">10 U</button><button class=\"btn\" type=\"button\" data-u=\"15\">15 U</button><button class=\"btn\" type=\"button\" data-u=\"50\">50 U</button><button class=\"btn\" type=\"button\" data-u=\"100\">100 U</button></div>\n<details><summary class=\"text-small text-muted\"><span data-b=\"time\"></span></summary>\n<label class=\"form-label\">BNB 参考单价（USDT）<input class=\"form-control\" data-b=\"price\" value=\"452.80\" inputmode=\"decimal\" autocomplete=\"off\" maxlength=\"15\"></label>\n<div class=\"text-small text-muted\" data-b=\"basis\"></div></details>\n<div role=\"alert\" class=\"text-destructive\" data-b=\"error\" hidden></div>\n<div data-b=\"results\" aria-live=\"polite\">\n<div class=\"viz-grid\">\n<div class=\"card viz-stat\"><div class=\"text-muted\">每轮可开名义仓位</div><div class=\"viz-stat-value tabular-nums\" data-b=\"per\"></div><div class=\"text-small text-muted\" data-b=\"note\"></div></div>\n<div class=\"card viz-stat\"><div class=\"text-muted\">累计成交额（开仓＋平仓）</div><div class=\"viz-stat-value tabular-nums\" data-b=\"all\"></div><div class=\"text-small text-muted\">包含最后一笔补币</div></div>\n</div>\n<div class=\"qb-line\"><span>持有 BNB 和等量逐仓空头</span><strong data-b=\"qty\"></strong></div>\n<div data-b=\"bar\" role=\"img\" class=\"qb-bar\"><span></span><span></span><span></span><span></span></div>\n<div class=\"qb-line\"><span><i></i>买币上限</span><b data-b=\"buy\"></b></div>\n<div class=\"qb-line\"><span><i></i>逐仓保证金</span><b data-b=\"margin\"></b></div>\n<div class=\"qb-line\"><span><i></i>预留开平费用</span><b data-b=\"pad\"></b></div>\n<div class=\"qb-line\"><span><i></i>补币和追加保证金共用</span><b data-b=\"free\"></b></div>\n<hr>\n<div class=\"qb-line\"><span>仅用现有 BNB 开平一次</span><b data-b=\"round\"></b></div>\n<div class=\"qb-line text-small text-muted\"><span>仅单边成交</span><span data-b=\"single\"></span></div>\n</div>\n</section><div class=\"hint\">按 5 倍逐仓计算，保证金占空头名义额 30%，已含初始保证金。至少保留 15% 预算。换币价差上限 1%，预留合约开平费用 0.1%。</div><div class=\"hint\">按股票永续双边吃单、单边费率 0.036% 估算。一次开平按耗尽现有 BNB 计算。多轮按全部补回估算，备用金不按日重置。追加保证金和资金费会减少可补金额。本页仅试算，不发送交易指令。</div>");
   bindBnb(document.getElementById("qp-bnb"));
 }
 function entry(u,term,fav){
   if(u.list==="fav"&&!u.star.includes("bnb_fee_hedge"))return "";
   if(!("bnb 手续费对冲策略 bnbusdt 补币 逐仓 闪兑 预算 费率 资金管理".includes(term.replace(/^bnb手/,"bnb 手"))))return "";
   const act="bnHedge";
   const id='<div class="qp-bnb-id"><span class="qp-bnb-icon" aria-hidden="true">B</span><div><strong>'+title+'</strong><small>BNBUSDT · 逐仓 · 预算试算</small></div></div>';
   return '<article class="plEntry" data-strategy-id="bnb_fee_hedge"><div class="plRow">'+btn(act,id,"plName")+fav+btn(act,'试算','plPill ink')+'</div>'+btn(act,'<div class="plBar"><span>输入总金额，计算对冲数量与可用名义仓位</span>'+ic('right',14)+'</div>','plWhole')+'</article>'
 }
 return {entry,detail,plan:bnbPlan};
})();
