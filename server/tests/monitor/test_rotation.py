"""All inputs are synthetic public projections. No credentials or AWS requests."""
import json
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

here = Path(__file__).resolve().parent
if __package__:
    from . import test_live_report as fixture
    from . import wallet_publish as wp
else:
    sys.path.insert(0, str(here))
    import test_live_report as fixture
    import wallet_publish as wp

report = fixture.report
NOW = fixture.NOW
Z, R = report.RUN, report.ROTATION
SLOT = NOW // 1800 * 1800
ID = "b" * 32


class Rotation(unittest.TestCase):
    replace = fixture.LiveReportTests.replace
    advance = fixture.LiveReportTests.advance
    gateway = fixture.LiveReportTests.gateway

    def setUp(self):
        fixture.LiveReportTests.setUp(self)
        self.root = report.LIVE
        self.rot = self.root / 'rotation'
        self.rot.mkdir()
        self.replace(report, 'UNIVERSE', here.parents[1] / 'strategy/rotation/universe.json')
        self.replace(report, 'ROTATION_MARKET', self.root.parent / 'rotation-market')
        report.ROTATION_MARKET.mkdir()
        self.replace(wp, 'STATE', dict(live=self.root, paper=self.root.parent/'paper'))
        self.running = {"half-hour-live.service":False, "half-hour-rotation.service":True}
        def system(cmd, **kw):
            enabled = self.running[cmd[2]]
            return Mock(stdout="active\n" if enabled else "inactive\n", returncode=0 if enabled else 3)
        self.system.side_effect = system
        self.seed(self.root, Z, "ZHIPUUSDT", 0.01, 3)
        self.seed(self.rot, R, "SOXLUSDT", -0.02, 27)
        self.permit(self.rot, "ROTATE236")
        self.candles()

    def seed(self, folder, run, symbol, gain, n):
        private = dict(activationId=ID, private="PRIVATE")
        acct = dict(nav=12456, entries=n, exits=n-1, equity=[[NOW,12456]],
                    position=dict(entryT=NOW, symbol=symbol, side=1, entryPrice=40, **private))
        view = json.dumps(dict(run=run, status='LIVE_OK',statusAt=NOW,account=acct,**private))
        with closing(sqlite3.connect(folder/'view.db')) as db, db:
            db.executescript('CREATE TABLE public_view(id INTEGER PRIMARY KEY,data TEXT);'
                             'CREATE TABLE trades(opened INTEGER PRIMARY KEY,data TEXT);')
            db.execute('INSERT INTO public_view VALUES(1,?)',(view,))
            for i in range(n):
                opened = NOW - i*1800
                t = dict(opened=opened, closed=opened + 13 if i else None, symbol=symbol,
                         side=1, net=gain if i else None, **private)
                db.execute('INSERT INTO trades VALUES(?,?)',(opened,json.dumps(t)))
        with closing(sqlite3.connect(folder/'ledger.db')) as db, db:
            db.executescript('CREATE TABLE state(id INTEGER PRIMARY KEY,data TEXT)')
            db.execute("CREATE TABLE journal(id INTEGER PRIMARY KEY, kind TEXT, data TEXT)")
            v = "ZHIPUUSDT" if run == Z else "ROTATE236"
            prefix = "hhL6e" if run == Z else "hhR11e"
            pos = dict(symbol=symbol,entry="40",qty="1.25" if run==Z else "0.75",side=1,
                       positionSide="LONG",opened=NOW,id=prefix+str(NOW),activationId=ID)
            state = dict(initial="100", venue="live", symbol=v, pos=pos, **private,
                         activation=dict(id=ID,issuedAt=NOW-10000),allocationPnl="2" if run==Z else "-52")
            db.execute('INSERT INTO state VALUES(1,?)',(json.dumps(state),))
            for i in range(n-1,0,-1):
                opened=NOW-i*1800
                trade=dict(symbol=symbol,opened=opened,closed=opened+13,net=str(int(gain*100)),id=prefix+str(opened))
                db.execute("INSERT INTO journal(kind,data) VALUES('EXIT',?)",(json.dumps(trade),))

    def permit(self, folder, symbol):
        run = dict(symbol=symbol, run=True, id=ID, issuedAt=NOW - 10000, notional="107" if folder==self.rot else "238")
        state = dict(at=NOW*1000, issuedAt=run["issuedAt"],activationId=ID,
                     venue="live",controlVersion=6,private="PRIVATE")
        (folder/'RUN.json').write_text(json.dumps(run))
        (folder/'health.json').write_text(json.dumps(state))

    def candles(self):
        syms = sorted(report._symbols(R))
        with closing(sqlite3.connect(report.ROTATION_MARKET/'market.db')) as db, db:
            db.executescript('CREATE TABLE bars(symbol TEXT,t INTEGER,o REAL,n INTEGER,PRIMARY KEY(symbol,t));'
                             'CREATE TABLE ready(slot INTEGER PRIMARY KEY,symbols TEXT,completed INTEGER);')
            db.execute("INSERT INTO ready VALUES(?,?,?)",(SLOT,json.dumps(syms),SLOT+100))
            db.executemany("INSERT INTO bars VALUES(?,?,100,8)",((s,SLOT-1800) for s in syms))

    def snapshot(self):
        result = report.encode(report.collect())
        self.assertLess(len(result),45000)
        for x in ('PRIVATE',ID,'12456', 'paper/', 'demo-v1'):
            self.assertNotIn(x,result.decode())
        return json.loads(result)

    def swap(self):
        self.running = {k:not v for k,v in self.running.items()}
        (self.rot/'RUN.json').unlink()
        self.permit(self.root, 'ZHIPUUSDT')

    def test_two_views_and_history(self):
        snap=self.snapshot()
        self.assertTrue(snap["managed"])
        self.assertEqual(snap["activeRun"],R)
        self.assertEqual(snap["position"]["symbol"],"SOXLUSDT")
        self.assertAlmostEqual(snap["nav"],0.48)
        a,b=snap["strategies"]
        self.assertEqual([a["run"], b["run"]], [R,Z])
        self.assertFalse(b["active"])
        self.assertIsNone(b["account"]["position"])
        self.assertEqual(b["account"]["lastPosition"]["symbol"],"ZHIPUUSDT")
        self.assertAlmostEqual(b["account"]["nav"],1.02)
        self.assertEqual(snap["market"]["symbols"],236)
        self.assertEqual(snap["market"]["quality"],"CURRENT")
        self.assertEqual(snap["market"]["quotes"],[])
        self.assertEqual(snap["candles"],{})
        self.assertTrue(report.history(R,0)["more"])
        self.assertEqual(len(report.history(R,0)["trades"]),25)
        self.assertEqual(report.history(Z,0)["trades"][0]["symbol"],"ZHIPUUSDT")
        self.swap()
        snap=self.snapshot()
        self.assertEqual(snap["activeRun"],Z)
        self.assertEqual(snap["position"]["symbol"],"ZHIPUUSDT")
        self.assertAlmostEqual(snap["nav"],1.02)
        self.assertEqual(snap["strategies"][1]["run"],R)
        self.assertEqual(report.history(R,0)["trades"][0]["symbol"],"SOXLUSDT")

    def test_simultaneous_and_stopped(self):
        self.running['half-hour-live.service']=True
        self.permit(self.root,"ZHIPUUSDT")
        snap=self.snapshot()
        self.assertIsNone(snap['activeRun'])
        self.assertTrue(snap['timerActive'])
        self.assertEqual(snap['activeRuns'],[Z,R])
        self.assertTrue(all(s['enabled'] and s['active'] for s in snap['strategies']))
        self.assertIsNone(snap['position'])
        self.assertIsNone(snap['nav'])
        self.assertIsNone(snap['entries'])
        self.assertFalse(snap['managed'])
        self.assertEqual(snap['strategyFunds'][Z]['net'],2)
        self.assertEqual(snap['strategyFunds'][R]['net'],-52)
        self.assertEqual(snap['strategyFunds'][R]['principalUSDT'],107)
        self.assertEqual(snap['strategyFunds'][Z]['principalUSDT'],238)
        self.assertIsNone(wp.projection("live",NOW))
        self.running={k:False for k in self.running}
        snap=self.snapshot()
        self.assertEqual("INACTIVE",snap["status"])
        self.assertFalse(snap["timerActive"])
        self.assertIsNone(snap["nav"])
        self.assertTrue(all(s["account"]["trades"] for s in snap["strategies"]))

    def test_same_symbol_long_keeps_each_leg_separate(self):
        self.running['half-hour-live.service']=True
        self.permit(self.root,"ZHIPUUSDT")
        for path, table in [('view.db','public_view'),('view.db','trades'),
                            ('ledger.db','state'),('ledger.db','journal')]:
            with closing(sqlite3.connect(self.rot/path)) as db, db:
                db.execute(f"UPDATE {table} SET data=replace(data,'SOXLUSDT','ZHIPUUSDT')")
        snap=self.snapshot()
        self.assertIsNone(snap['position'])
        self.assertEqual(snap['strategyFunds'][Z]['position']['qty'],1.25)
        self.assertEqual(snap['strategyFunds'][R]['position']['qty'],0.75)
        self.assertEqual(snap['strategyFunds'][Z]['position']['notionalUSDT'],50)
        self.assertEqual(snap['strategyFunds'][R]['position']['notionalUSDT'],30)
        for s in snap['strategies']:
            self.assertTrue(s["account"]["managed"])
            self.assertEqual(s["account"]["position"]["symbol"],"ZHIPUUSDT")
            self.assertEqual(s["account"]["position"]["side"],1)
        self.assertNotIn('hhR11e',json.dumps(snap))
        self.assertNotIn('hhL6e',json.dumps(snap))
        # Cross-assigning an order ID blocks one leg without hiding the other.
        with closing(sqlite3.connect(self.rot/'ledger.db')) as db, db:
            db.execute("UPDATE state SET data=replace(data,'hhR11e','hhL6e')")
        snap=self.snapshot()
        self.assertNotIn(R,snap["strategyFunds"])
        self.assertIsNone(snap["strategies"][1]["account"]["position"])
        self.assertTrue(snap["strategies"][0]["account"]["managed"])
        self.assertEqual(snap["strategyFunds"][Z]["position"]["qty"],1.25)

    def test_mismatched_ledger_and_ambiguous_unit(self):
        self.running["half-hour-live.service"]=True
        self.permit(self.root,"ZHIPUUSDT")
        with closing(sqlite3.connect(self.rot/'ledger.db')) as db, db:
            db.execute("UPDATE state SET data=replace(data,'ROTATE236','ZHIPUUSDT')")
        snap=self.snapshot()
        self.assertNotIn(R,snap['strategyFunds'])
        self.assertIsNone(snap['strategies'][1]['account']['position'])
        self.assertTrue(snap['strategies'][0]['enabled'])
        self.assertEqual(snap['strategyFunds'][Z]['principalUSDT'],238)
        with patch.object(report,'_states',side_effect=[{Z:True,R:True},{Z:True,R:False}]):
            snap=self.snapshot()
            self.assertIsNone(snap['activeRun'])
            self.assertEqual(snap['activeRuns'],[Z])
            self.assertIsNone(snap['position'])
            self.assertTrue(snap['strategies'][0]['enabled'])

    def test_stale_activation(self):
        (self.rot/'health.json').write_text('{}')
        snap=self.snapshot()
        self.assertEqual(snap["status"],"UNKNOWN")
        self.assertFalse(snap["managed"])
        self.assertIsNone(snap["position"])

    def test_symbol_and_run_validation(self):
        with closing(sqlite3.connect(self.rot/'view.db')) as db, db:
            db.execute("UPDATE trades SET data=replace(data,'SOXLUSDT','BTCUSDT')")
        self.assertEqual(self.snapshot()["error"],'LIVE_UNAVAILABLE')
        with self.assertRaises(ValueError):report.history(R,0)
        self.assertEqual(len(report.history(Z,0)["trades"]),3)
        with closing(sqlite3.connect(self.rot/'view.db')) as db, db:
            db.execute("UPDATE public_view SET data=replace(data,'ROTATE236','ZHIPUUSDT')")
        with self.assertRaises(ValueError):report.history(R,0)
        self.assertEqual(self.snapshot()["strategies"][1]["account"]["nav"],1.02)

    def test_symlink_and_universe_guard(self):
        report.UNIVERSE = self.root/'universe.json'
        report.UNIVERSE.write_text('{"groups": {}}')
        self.assertEqual(self.snapshot()["error"],'LIVE_UNAVAILABLE')
        with self.assertRaises(ValueError):report.history(R,0)
        self.rot.rename(self.root/'archive')
        self.rot.symlink_to(self.root/'archive')
        with self.assertRaises(ValueError):report.history(R,0)
        self.assertFalse(wp.can_project('live'))

    def test_market_marker_rejected_when_missing_symbols(self):
        with closing(sqlite3.connect(report.ROTATION_MARKET/'market.db')) as db, db:
            db.execute("DELETE FROM bars WHERE symbol='SOXLUSDT'")
        snap=self.snapshot()
        self.assertEqual(snap["market"]["quality"],"UNAVAILABLE")
        self.assertEqual(snap["market"]["quotes"],[])
        self.assertEqual(snap["activeRun"],R)

    def test_inactive_history_served_even_when_current_has_no_more(self):
        self.swap()
        job=dict(run=R,before=NOW-5*1800,id='d'*32,until=NOW+24)
        self.gateway(job)
        report.push()
        path,data=self.calls[1]
        self.assertTrue(path.endswith('&answer=1'))
        self.assertEqual(data["result"]["run"], R)
        self.assertEqual(len(data["result"]["trades"]),21)
        self.assertTrue(all(t["symbol"]=="SOXLUSDT" for t in data["result"]["trades"]))

    def test_owner_wallet_no_incorrect_tag(self):
        self.assertIsNone(wp.projection('live',NOW))
        with patch.object(wp.wallet,'collect', return_value=dict(mode="live",asOf=NOW,stale=False,strategy={"run":Z})), patch.object(wp,'post',return_value=True) as post:
            self.assertTrue(wp.update('live'))
            self.assertNotIn("strategy",post.call_args.args[1])
        self.swap()
        self.assertEqual(wp.projection('live',NOW),dict(run=Z, count=2, net=2.0,
                             curve=[[NOW-3600+13,1.0],[NOW-1800+13,2.0]]))
        self.permit(self.rot, 'ROTATE236')
        self.assertIsNone(wp.projection('live',NOW))
        self.assertTrue(wp.can_project('paper'))


if __name__ == '__main__':
    unittest.main()
