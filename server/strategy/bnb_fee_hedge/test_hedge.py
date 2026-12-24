import unittest, json
from dataclasses import replace
from hedge import Market, PaperHedge, D, ID, NAME, plan, money, RATE, SLACK, UNIT, allocate

M=Market(*map(D,("452.8","453.09877893","452.71310575",".01",".01","5","2000",".01",".000022","2100","1000000")),1798052287)
T=M.asof

class BnbTest(unittest.TestCase):
    def test_registration(self):
        with open("manifest.json") as f: doc=json.load(f)
        self.assertEqual((doc["name"],doc["strategy_id"],doc["live"]),(NAME,ID,True))
        self.assertEqual(doc["modes"], ["preview","paper","live"])
        self.assertIs(doc["autoStart"],False)
    def test_input(self):
        for n in ["-1","1e3","0","10.003",True,None," NaN","Infinity","","1,000"]:
            with self.assertRaises(ValueError):plan(n,M)
        for r in (0,49,True,1.5):
            with self.assertRaises(ValueError):plan("15",M,r)
        with self.assertRaises(ValueError):PaperHedge("10",M,T)
        with self.assertRaises(ValueError):PaperHedge("15",M,T+31)
    def test_minimum(self):
        self.assertEqual(plan("10",M)["minimum"],D("13.98"))
        self.assertFalse(plan("13.97",M)["ok"])
        self.assertTrue(plan("13.98",M)["ok"])
        self.assertEqual(plan("15",M)["quantity"],D(".02"))
        self.assertEqual(plan("15",replace(M,mark=D("500")))["minQty"],D(".01"))
        self.assertFalse(plan("50",replace(M,qty_max=D(".01")))["ok"])
    def test_budget_grid(self):
        for count in (1,2,12,48):
            old=D(0)
            for i in range(1,3500,3):
                p=plan(str(i),M,count)
                self.assertGreaterEqual(p["perRound"],old)
                old=p["perRound"]
                if not p["ok"]: continue
                self.assertEqual(p["quantity"]%M.step,0)
                self.assertGreaterEqual(p["quantity"]*M.mark,5)
                self.assertGreaterEqual(p["available"],D(i)*D(".15"))
                self.assertLessEqual(p["daily"],p["refillVolume"])
                self.assertLessEqual(p["perRound"],p["roundTrip"])
                self.assertEqual(sum(p[k] for k in ("margin","available","buyLimit","tradingBuffer")),i)
    def test_full_day(self):
        for amount in ("15","50","100","1000"):
            state=PaperHedge(amount,M,T)
            p=plan(amount,M)
            for i in range(96):
                qty=money(p["perRound"]*RATE/M.index,UNIT,True)
                price=money(qty*M.ask*SLACK,UNIT)
                self.assertTrue(state.commission(str(i),format(qty,'f')))
                self.assertFalse(state.commission(str(i),format(qty,'f')))
                self.assertTrue(state.quote(M,T,str(i),format(price,'f'),T+10))
                self.assertFalse(state.settle(str(i),"PROCESS"))
                self.assertTrue(state.settle(str(i),"SUCCESS"))
                self.assertFalse(state.settle(str(i),"SUCCESS"))
            self.assertEqual(state.bnb,state.short)
            self.assertGreaterEqual(state.free,0)
            self.assertLessEqual(state.spent,p["available"])
    def test_wait_and_refund(self):
        h=PaperHedge(15,M,T)
        h.commission("micro","0.00001")
        self.assertFalse(h.quote(M,T,"tiny","0.004",T+10))
        h.commission("more","0.00009")
        self.assertFalse(h.quote(M,T,"stale","0.0455",T))
        self.assertFalse(h.quote(M,T,"bad","0.06",T+10))
        self.assertFalse(h.commission("ignore","1","USDT"))
        free=h.free
        self.assertTrue(h.quote(M,T,"q","0.0455",T+10))
        self.assertFalse(h.quote(M,T,"dup","0.0455",T+10))
        self.assertFalse(h.settle("q","UNKNOWN"))
        self.assertTrue(h.settle("q","FAILED"))
        self.assertEqual(h.free,free)
        self.assertFalse(h.quote(M,T,"q","0.0455",T+10))
        self.assertTrue(h.quote(M,T,"retry","0.0455",T+10))
        h.commission("other","0.0001")
        h.settle("retry","SUCCESS")
        self.assertEqual(h.short-h.bnb,D(".0001"))
    def test_funding_and_limit(self):
        h=PaperHedge(15,M,T)
        self.assertTrue(h.funding("f","0.5"))
        self.assertFalse(h.funding("f","0.5"))
        self.assertEqual(h.free,D("2.62"))
        h.commission("x","0.009")
        self.assertFalse(h.quote(M,T,"over","4.10",T+1))
        self.assertEqual(h.status,"CASH_LIMIT")
        self.assertFalse(h.funding("bad","10"))
        self.assertTrue(h.closed)
        h.check()
    def test_margin_limits(self):
        h=PaperHedge(15,M,T)
        self.assertEqual(h.risk(M,T,"470"),"MARGIN_LIMIT")
        self.assertEqual(h.free,0)
        h.check()
        big=PaperHedge(35,M,T)
        before=big.free
        self.assertEqual(big.risk(M,T,"520"),"MARGIN_ADDED")
        once=big.free
        self.assertLess(once,before)
        big.risk(M,T,"520")
        self.assertEqual(once,big.free)
        low=replace(M,mark=D("280"),asof=T+1)
        self.assertEqual(big.risk(low,T+1,"660"),"MARGIN_RELEASED")
        self.assertGreater(big.free,once)
        self.assertLessEqual(big.free,before)
    def test_quote_limit(self):
        h=PaperHedge(15,M,T)
        h.commission("x","0.0001")
        h.quotes=[T]*360
        self.assertFalse(h.quote(M,T,"cap","0.0455",T+10))
        self.assertEqual(h.status,"WAIT_QUOTA")
    def test_no_cross_budget(self):
        a,b=PaperHedge(15,M,T),PaperHedge(100,M,T)
        a.commission("large","0.019")
        self.assertFalse(a.quote(M,T,"x","8.64",T+10))
        self.assertEqual(b.free,plan(100,M)["available"])
        self.assertEqual(a.free,plan(15,M)["available"])
        self.assertFalse(a.commission("over","0.02"))
        self.assertEqual(a.status,"RECONCILE")
    def test_runner(self):
        from simulate import simulate
        self.assertFalse(simulate("10",M,T)["plan"]["ok"])
        self.assertFalse(simulate("15",M,T,48,"89.37")["allowed"])
        for b in ("13.98","15","20","50","100","500","10000"):
            for r in (1,12,24,48):
                s=simulate(b,M,T,r)
                self.assertEqual(s["shortBNB"],s["plan"]["quantity"])
                self.assertEqual(s["completed"],r)
                self.assertEqual(s["status"],"HEDGED")
                self.assertEqual(s["sentOrders"],0)
                self.assertEqual(s["turnover"],s["plan"]["daily"])
                self.assertGreaterEqual(s["free"],0)
        s=simulate("15",M,T,48,"1")
        self.assertLess(s["refills"],96)
        self.assertLess(s["unfilled"],D("0.000023"))
    
    def test_markets(self):
        for price in ("100","245.16","449.92","499.99","500","501","599.41","1044.2"):
            z=replace(M,ask=D(price),mark=D(price),index=D(price))
            for n in (1,7,48):
                for a in ("10","14","15","20","38","80","250","1800"):
                    p=plan(a,z,n)
                    if not p["ok"]:continue
                    self.assertGreaterEqual(p["quantity"]*z.mark,5)
                    self.assertLessEqual(p["daily"],p["refillVolume"])
                    self.assertLessEqual(p["perRound"],p["roundTrip"])

if __name__=='__main__':unittest.main()

