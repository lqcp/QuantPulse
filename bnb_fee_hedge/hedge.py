"""BNB 手续费对冲策略. Offline and paper only; no account or trading client.
Each book has one immutable allocation. Only recorded fees can trigger refills.
No hidden transfers from a parent balance. Exact money values use Decimal.
"""
from decimal import Decimal as D, ROUND_CEILING, ROUND_FLOOR
from dataclasses import dataclass
import json, re
from pathlib import Path

NAME = "BNB 手续费对冲策略"
ID = "bnb_fee_hedge"
ZERO = D(0)
CENT = D(".01")
RATE = D(".00036")
ONE = D(1)
SLACK = D("1.01")
USE = D(".85")
OPEN_MARGIN = D(".30")
TRADE_PAD = D(".001")
UNIT = D(".00000001")

def money(x, step=CENT, up=False):
    return (x/step).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR)*step

def value(x, positive=True):
    if isinstance(x, bool) or not re.fullmatch(r'-?[0-9]{1,12}(?:\.[0-9]{1,12})?',str(x)):
        raise ValueError("invalid decimal")
    v=D(str(x))
    if positive and v<=0: raise ValueError("expect positive")
    return v

def budget(x):
    if not re.fullmatch(r'(0|[1-9][0-9]{0,7})(\.[0-9]{1,2})?',str(x)):
        raise ValueError("budget requires positive USDT, max two decimals")
    return value(x)

@dataclass(frozen=True)
class Market:
    ask:D
    mark:D
    index:D
    step:D
    qty_min:D
    notional:D
    qty_max:D
    convert_min:D
    bnb_min:D
    bnb_max:D
    usdt_max:D
    asof:int
    def __post_init__(self):
        if any(not isinstance(x,D) or not x.is_finite() or x<=0 for x in (
             self.ask,self.mark,self.index,self.step,self.qty_min,self.notional,
             self.qty_max,self.convert_min,self.bnb_min,self.bnb_max,self.usdt_max)):
            raise ValueError("market unavailable")
    @classmethod
    def public(cls):
        from urllib.request import urlopen
        def read(host,endpoint):
            with urlopen("https://"+host+".binance.com/"+endpoint,timeout=6) as r:
                return json.load(r)
        doc=read("fapi","fapi/v1/exchangeInfo")
        s=next(t for t in doc["symbols"] if t["symbol"]=="BNBUSDT" and t["status"]=="TRADING")
        f={a["filterType"]:a for a in s["filters"]}
        lots=[f["LOT_SIZE"],f["MARKET_LOT_SIZE"]]
        step=max(D(a["stepSize"]) for a in lots)
        if any(D(a["stepSize"]) and step%D(a["stepSize"]) for a in lots):
            raise ValueError("incompatible market lots")
        c=read("fapi","fapi/v1/convert/exchangeInfo?fromAsset=USDT&toAsset=BNB")
        c=next(v for v in c if v["fromAsset"]=="USDT" and v["toAsset"]=="BNB")
        p=read("api","api/v3/ticker/bookTicker?symbol=BNBUSDT")
        h=read("fapi","fapi/v1/premiumIndex?symbol=BNBUSDT")
        if h["symbol"]!=s["symbol"] or p["symbol"]!=s["symbol"]: raise ValueError("pair")
        return cls(D(p["askPrice"]),D(h["markPrice"]),D(h["indexPrice"]),step,
                   max(D(a["minQty"]) for a in lots),D(f["MIN_NOTIONAL"]["notional"]),
                   min(D(a["maxQty"]) for a in lots),D(c["fromAssetMinAmount"]),
                   D(c["toAssetMinAmount"]),D(c["toAssetMaxAmount"]),D(c["fromAssetMaxAmount"]),
                   int(h["time"])//1000)
    def fresh(self,now):
        if not 0<=now-self.asof<=30: raise ValueError("quote stale")

def allocate(q,m):
    return (money(q*m.ask*SLACK,up=True),money(q*m.mark*OPEN_MARGIN,up=True),
            money(q*m.mark*TRADE_PAD,up=True))

def plan(amount,m,rounds=48):
    b=budget(amount)
    if type(rounds)!=int or not 1<=rounds<=48: raise ValueError("rounds")
    qmin=money(max(m.qty_min,m.notional/m.mark,m.bnb_min,m.convert_min/m.ask),m.step,True)
    minimum=money(sum(allocate(qmin,m))/USE,up=True)
    spend=money(b*USE)
    unit=m.ask*SLACK+m.mark*(OPEN_MARGIN+TRADE_PAD)
    q=money(min(spend/unit,m.qty_max,m.bnb_max,m.usdt_max/(m.ask*SLACK)),m.step)
    while q>=qmin and (sum(allocate(q,m))>spend or allocate(q,m)[0]>m.usdt_max):
        q-=m.step
    out=dict(id=ID,name=NAME,budget=b,minimum=minimum,minQty=qmin,asOf=m.asof,live=False)
    if q<qmin:
        return dict(out,ok=False,reason="budget" if b<minimum else "limits",quantity=ZERO,
                    available=b,oneWay=ZERO,roundTrip=ZERO,daily=ZERO,perRound=ZERO)
    # Balance a whole round paid from BNB with a full refill after every
    # round. The former increases and the latter decreases with lot count.
    def capacity(qty):
        free=b-sum(allocate(qty,m))
        return min(qty, free/(rounds*m.ask*SLACK))
    low,high=int(qmin/m.step),int(q/m.step)
    while low<high:
        mid=(low+high)//2
        x=m.step*mid
        if x*m.ask*SLACK*rounds>=b-sum(allocate(x,m)):high=mid
        else:low=mid+1
    q=max((max(qmin,(low-1)*m.step),low*m.step),key=capacity)
    buy,margin,fees=allocate(q,m)
    cash=b-buy-margin-fees
    # A round trip consists of two taker fills of the same notional.
    # Cash capacity covers refilling after the final fee too.
    stock=q*m.index
    per_side=money(min(q/2,cash/(2*rounds*m.ask*SLACK)),UNIT)
    per_round=money(per_side*m.index/RATE)
    return dict(out,ok=True,quantity=q,buyLimit=buy,margin=margin,
        initial=money(q*m.mark/5,up=True),tradingBuffer=fees,available=cash,
        oneWay=money(stock/RATE),roundTrip=money(stock/(RATE*2)),rounds=rounds,
        perRound=per_round,daily=per_round*2*rounds,
        refillVolume=money(cash*m.index/(m.ask*SLACK*RATE)))

class PaperHedge:
    """Deterministic replay of one pool. Feed confirmed events in time order.
    Recreate from the same ordered events on restart. No autonomous order API.
    """
    def __init__(self,amount,m,now,rounds=48):
        m.fresh(now)
        p=plan(amount,m,rounds)
        if not p["ok"]: raise ValueError("below minimum or out of range")
        self.cap=p["budget"]
        self.short=self.bnb=p["quantity"]
        self.entry=m.mark
        self.buy=p["buyLimit"]
        self.margin=p["margin"]
        self.pad=p["tradingBuffer"]
        self.free=p["available"]
        self.spent=ZERO
        self.fees=ZERO
        self.pending=None
        self.seen=set()
        self.quotes=[]
        self.status="HEDGED"
        self.closed=False
        self.last=now
        self.last_risk=-1
        self.check()
    def check(self):
        locked=self.pending[1] if self.pending else ZERO
        if min(self.free,self.margin,self.bnb,self.short,self.pad,locked)<0 or self.bnb>self.short:
            raise ArithmeticError("invalid balance")
        if self.buy+self.pad+self.margin+self.spent+self.free+locked!=self.cap:
            raise ArithmeticError("budget mismatch")
    def _event(self,kind,tid):
        if not isinstance(tid,str) or not 1<=len(tid)<=100: raise ValueError("event id")
        key=(kind,tid)
        if self.closed or key in self.seen:return False
        self.seen.add(key)
        return True
    def commission(self,tid,amount,asset="BNB"):
        x=value(amount)
        if asset!="BNB" or not self._event("fill",tid):return False
        if x>self.bnb:
            self.status="RECONCILE"
            self.closed=True
            return False
        self.bnb-=x
        self.fees+=x
        if self.status=="HEDGED": self.status="REFILL_DUE"
        self.check()
        return True
    def funding(self,tid,expense):
        # Positive expense = funding paid by short. Ignore income for new spending.
        x=value(expense,False)
        if not self._event("funding",tid):return False
        if x<=0:return True
        if x>self.free:
            self.status="FUNDING_LIMIT"
            self.closed=True
            return False
        self.free-=x
        self.spent+=x
        self.check()
        return True
    def risk(self,m,now,liquidation,maintenance="0.005"):
        m.fresh(now)
        liq=value(liquidation)
        mm=value(maintenance)
        if now<self.last or mm>=ONE:raise ValueError("invalid snapshot")
        if now==self.last_risk:return self.status
        self.last=self.last_risk=now
        if self.closed:return self.status
        gap=liq/m.mark-ONE
        if gap<=0:
            self.closed=True
            self.status="RECONCILE"
            return self.status
        if gap<D(".20"):
            # Small isolated short, unchanged tier. Verify the next reported
            # liquidation price before considering another margin adjustment.
            need=money((m.mark*D("1.50")-liq)*self.short*(ONE+mm),up=True)
            added=min(need,self.free)
            self.free-=added
            self.margin+=added
            if added<need:self.status="MARGIN_LIMIT"
            else:self.status="MARGIN_ADDED"
        elif gap>ONE:
            spare=money((liq-m.mark*D("1.5"))*self.short*(ONE+mm))
            floor=money(max(self.entry,m.mark)*self.short*OPEN_MARGIN,up=True)
            released=max(ZERO,min(self.margin-floor,spare))
            self.margin-=released
            self.free+=released
            self.status="MARGIN_RELEASED" if released else "HEDGED"
        else:self.status="HEDGED" if self.short==self.bnb else "REFILL_DUE"
        self.check()
        return self.status
    def quote(self,m,now,quoteId,price,expires):
        m.fresh(now)
        if now<self.last:raise ValueError("clock")
        self.last=now
        if self.closed or self.status=="MARGIN_LIMIT" or self.pending:return False
        if not isinstance(quoteId,str) or not quoteId or expires<=now or ("quote",quoteId) in self.seen:return False
        missed=self.short-self.bnb
        if missed<m.bnb_min or missed*m.ask<m.convert_min:return False
        self.quotes=[x for x in self.quotes if x>now-86400]
        if len(self.quotes)>=500 or sum(x>now-3600 for x in self.quotes)>=360:
            self.status="WAIT_QUOTA"
            return False
        self.quotes.append(now)
        self.seen.add(("quote",quoteId))
        u=value(price)
        if u< m.convert_min or u>m.usdt_max or missed>m.bnb_max or u>missed*m.ask*SLACK+UNIT:
            self.status="WAIT_PRICE"
            return False
        if u>self.free:
            self.status="CASH_LIMIT"
            return False
        self.free-=u
        self.pending=(quoteId,u,missed)
        self.status="PENDING"
        self.check()
        return True
    def settle(self,quoteId,status):
        if not self.pending or self.pending[0]!=quoteId:return False
        if status not in ("SUCCESS","FAIL","FAILED","REJECTED","EXPIRED"):return False
        _,u,qty=self.pending
        self.pending=None
        if status=="SUCCESS":
            self.bnb+=qty
            self.spent+=u
        else:self.free+=u
        if not self.closed and self.status!="MARGIN_LIMIT":
            self.status="HEDGED" if self.short==self.bnb else "REFILL_DUE"
        self.check()
        return True

if __name__=="__main__":
    import sys,time
    if len(sys.argv) not in (2,3):raise SystemExit("usage: hedge.py BUDGET [ROUND_TRIPS]")
    m=Market.public()
    m.fresh(int(time.time()))
    print(json.dumps(dict(market=vars(m),plan=plan(sys.argv[1],m,int(sys.argv[2]) if len(sys.argv)==3 else 48)),default=str,ensure_ascii=False))

