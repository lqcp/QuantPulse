"""Run a no-order BNB fee simulation. Fetch public prices once, then hold them fixed."""
from decimal import Decimal as D
import argparse, json, time
if __package__:
    from .hedge import PaperHedge, Market, plan, budget, money, RATE, SLACK, UNIT
else:
    from hedge import PaperHedge, Market, plan, budget, money, RATE, SLACK, UNIT

def simulate(amount,m,now,rounds=48,each=None):
    m.fresh(now)
    p=plan(amount,m,rounds)
    out={"plan":p,"mode":"paper","sentOrders":0,"completed":0,"refills":0}
    if not p["ok"]:return out
    h=PaperHedge(amount,m,now,rounds)
    n=budget(each) if each is not None else p["perRound"]
    if not n or n>p["perRound"]:
        out.update(allowed=False,reason="per_round_cap")
        return out
    qty=money(n*RATE/m.index,UNIT,True)
    out.update(allowed=True,each=n)
    for i in range(rounds):
        for leg in (0,1):
            key=str(2*i+leg)
            if not h.commission(key,format(qty,'f')): break
            debit=h.short-h.bnb
            if debit<m.bnb_min or debit*m.ask<m.convert_min:continue
            cost=money(debit*m.ask*SLACK,UNIT)
            if not h.quote(m,now,key,format(cost,'f'),now+10):break
            if not h.settle(key,"SUCCESS"):break
            out["refills"]+=1
        else:
            out["completed"]+=1
            continue
        break
    h.check()
    out.update(free=h.free,spent=h.spent,shortBNB=h.short,bnb=h.bnb,
               unfilled=h.short-h.bnb,status=h.status,margin=h.margin,
               turnover=out["completed"]*n*2)
    return out

if __name__=="__main__":
    a=argparse.ArgumentParser()
    a.add_argument("budget",type=budget)
    a.add_argument("--rounds",type=int,default=48)
    a.add_argument("--each",type=budget)
    args=a.parse_args()
    import sys
    from pathlib import Path
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from market.bnb_public import public_market
    market=public_market(Market)
    print(json.dumps(simulate(args.budget,market,int(time.time()),args.rounds,args.each),default=str,ensure_ascii=False))

