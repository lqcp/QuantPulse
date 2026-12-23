"""Only synthetic SQLite projections, mock systemd and mock HTTPS are used."""

import json
import sqlite3
import ssl
import sys
import tempfile
import unittest
from contextlib import closing, nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

# Recreate the two adjacent collector modules in the source checkout.
here = Path(__file__).resolve().parent
if not (here / "collect.py").is_file() and (here / "../../liveprep/cpp/collect.py").is_file():
    sys.path[:0] = [str(here / "../../liveprep/cpp"), str(here / "../../mobile/server")]
if __package__:
    from . import live_report as report
else:
    import live_report as report


NOW = 1797853200
LAST = NOW // 1800 * 1800 - 1800
SYMBOL = "ZHIPUUSDT"
RUN = "live/baseline/ZHIPUUSDT"
HOST = "synthetic.execute-api.ap-southeast-2.amazonaws.com"


class LiveReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        for name in ("LIVE", "MARKET", "BOUND", "HOST", "TOKEN"):
            self.replace(report, name, root / name)
        report.LIVE.mkdir()
        report.MARKET.mkdir()
        self.clock = Mock()
        self.clock.time.return_value = NOW
        self.clock.monotonic.return_value = 0
        self.clock.sleep.side_effect = self.advance
        self.replace(report, "time", self.clock)
        self.system = Mock(return_value=Mock(stdout="active\n", returncode=0))
        self.replace(report.subprocess, "run", self.system)
        self.https = Mock(side_effect=AssertionError("no network allowed"))
        self.replace(report.http.client, "HTTPSConnection", self.https)
        self.db = report.LIVE / "view.db"
        self.market = report.MARKET / "market.db"
        self.calls = []

    def replace(self, obj, name, replacement):
        patcher = patch.object(obj, name, replacement)
        patcher.start()
        self.addCleanup(patcher.stop)

    def advance(self, seconds):
        self.clock.monotonic.return_value += seconds
        self.clock.time.return_value += seconds

    def seed(self, count=8, status="LIVE_OK", run=RUN, symbol=SYMBOL, stamp=NOW):
        self.view = dict(run=run, status=status, statusAt=stamp, raw="PRIVATE",
                         account=dict(nav=1.02, entries=count, exits=count - 1, wins=1, losses=2,
                                      fees=0.001, stops=0, equity=[[NOW - 1800, 1], [NOW, 1.02]],
                                      position=dict(symbol=symbol, side=1, entryPrice=20,
                                                    entryT=NOW, notional=0.1, raw="PRIVATE"),
                                      trades=[dict(symbol="FAKEUSDT")], wallet="PRIVATE"))
        with closing(sqlite3.connect(self.db)) as db, db:
            db.executescript("CREATE TABLE public_view(id INTEGER PRIMARY KEY,data TEXT);"
                             "CREATE TABLE trades(opened INTEGER PRIMARY KEY,data TEXT);")
            db.execute("INSERT INTO public_view VALUES(1,?)", (json.dumps(self.view),))
            for i in range(count):
                opened = NOW - 1800 * i
                closed = opened + 30 if i > 1 else None
                trade = dict(opened=opened, side=1, id="PRIVATE", symbol=SYMBOL, closed=closed,
                             reason="STOP" if closed else "HANDOVER" if i else None,
                             entry=20, net=0.01 if closed else None, private="PRIVATE")
                db.execute("INSERT INTO trades VALUES(?,?)", (opened, json.dumps(trade)))
        # The report must never use these other files, even if the live view fails.
        (report.LIVE / "ledger.db").write_bytes(b"PRIVATE")
        (report.MARKET / "view.db").write_bytes(self.db.read_bytes())

    def candles(self):
        with closing(sqlite3.connect(self.market)) as db, db:
            db.executescript("PRAGMA journal_mode=WAL;"
                             "CREATE TABLE bars(symbol TEXT,t INTEGER,o REAL,h REAL,l REAL,c REAL,"
                             "n INTEGER, PRIMARY KEY(symbol,t)) WITHOUT ROWID;")
            for i in range(49):
                price = 20 if i == 48 else 21
                db.execute("INSERT INTO bars VALUES(?,?,20,21,19,?,42)",
                           (SYMBOL, LAST - 1800 * i, price))
            db.execute("INSERT INTO bars VALUES(?,?,999,999,999,999,1)", (SYMBOL, LAST + 1800))
            db.execute("INSERT INTO bars VALUES('OTHERUSDT',?,999,999,999,999,1)", (LAST,))

    def snapshot(self):
        raw = report.encode(report.collect())
        for forbidden in (b"PRIVATE", b"FAKEUSDT", b"OTHERUSDT", b"demo-v1", b"paper/"):
            self.assertNotIn(forbidden, raw)
        return json.loads(raw)

    def test_complete_snapshot_and_candles(self):
        self.seed()
        self.candles()
        before = {p: p.read_bytes() for d in (report.LIVE, report.MARKET) for p in d.iterdir()}
        doc = self.snapshot()
        self.assertEqual(doc["mode"], "live")
        self.assertEqual(doc["status"], "LIVE_OK")
        self.assertTrue(doc["managed"] and doc["enabled"] and doc["timerActive"])
        self.assertEqual(doc["market"]["quality"], "CURRENT")
        self.assertEqual(doc["market"]["bars"], 49)
        self.assertEqual(doc["market"]["quotes"], [[SYMBOL, "HK", 21, 5, LAST]])
        self.assertEqual(list(doc["candles"]), [SYMBOL])
        self.assertEqual(len(doc["candles"][SYMBOL]), 48)
        self.assertEqual(doc["candles"][SYMBOL][-1], [LAST, 20, 21, 19, 21, 42])
        self.assertEqual([s["run"] for s in doc["strategies"]], [RUN])
        self.assertEqual(doc["position"]["entryPrice"], 20)
        self.assertEqual(doc["nav"], 1.02)
        self.assertEqual(self.system.call_args.args[0],
                         ["/usr/bin/systemctl", "is-active", "half-hour-live.service"])
        after = {p: p.read_bytes() for d in (report.LIVE, report.MARKET) for p in d.iterdir()}
        self.assertEqual(before, after)

    def test_keyset_pages_and_handover(self):
        self.seed(58)
        account = self.snapshot()["strategies"][0]["account"]
        self.assertTrue(account["more"])
        trades = account["trades"]
        self.assertEqual(len(trades), 6)
        self.assertEqual(trades[1]["reason"], "HANDOVER")
        self.assertIsNone(trades[1]["closed"])
        self.assertIsNone(trades[1]["net"])
        for n in (25, 25, 2):
            page = report.history(RUN, trades[-1]["opened"])
            self.assertEqual(page["run"], RUN)
            self.assertEqual(len(page["trades"]), n)
            self.assertEqual(page["more"], n == 25)
            self.assertNotIn("PRIVATE", json.dumps(page))
            trades.extend(page["trades"])
        self.assertEqual([row["opened"] for row in trades], [NOW - i * 1800 for i in range(58)])
        for params in (("paper/baseline/demo-v1", 0), (RUN, -1), (RUN, 0, 0), (RUN, 0, 26)):
            with self.assertRaises(ValueError):
                report.history(*params)

    def test_stopped_snapshot_is_not_managed(self):
        self.seed(stamp=NOW - 900)
        self.system.return_value = Mock(stdout="inactive\n", returncode=3)
        doc = self.snapshot()
        self.assertEqual(doc["status"], "INACTIVE")
        self.assertTrue(doc["paused"])
        self.assertFalse(doc["timerActive"] or doc["enabled"])
        self.assertEqual(doc["statusAt"], NOW - 900)
        for item in (doc, doc["strategies"][0]["account"]):
            self.assertIsNone(item["position"])
            self.assertFalse(item["managed"])
            self.assertEqual(item["lastPosition"]["symbol"], SYMBOL)
            self.assertEqual(item["nav"], 1.02)

    def test_stale_and_unknown_service_never_claim_control(self):
        self.seed(stamp=NOW - 121)
        self.assertEqual(self.snapshot()["status"], "STALE")
        self.system.side_effect = OSError()
        doc = self.snapshot()
        self.assertEqual(doc["status"], "UNKNOWN")
        self.assertFalse(doc["managed"] or doc["enabled"])
        self.assertIsNone(doc["position"])
        self.assertIsNone(doc["timerActive"])

    def test_no_fallback_to_other_view_or_wallet(self):
        self.seed()
        self.db.unlink()
        self.candles()
        doc = self.snapshot()
        self.assertEqual(doc["error"], "LIVE_UNAVAILABLE")
        self.assertIsNone(doc["nav"])
        self.assertFalse(doc["enabled"])
        self.assertEqual(doc["market"]["quality"], "CURRENT")
        self.assertFalse(self.db.exists())

    def test_wrong_run_is_rejected(self):
        self.seed(run="paper/baseline/demo-v1")
        self.assertEqual(self.snapshot()["error"], "LIVE_UNAVAILABLE")
        with self.assertRaises(ValueError):
            report.history(RUN, 0)

    def test_wrong_symbol_is_rejected(self):
        self.seed(symbol="OTHERUSDT")
        self.assertEqual(self.snapshot()["error"], "LIVE_UNAVAILABLE")
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("UPDATE trades SET data=replace(data,'ZHIPUUSDT','OTHERUSDT')")
        with self.assertRaises(ValueError):
            report.history(RUN, 0)

    def test_market_unavailable_has_no_invented_candle(self):
        self.seed()
        doc = self.snapshot()
        self.assertEqual(doc["market"]["quality"], "UNAVAILABLE")
        self.assertEqual(doc["market"]["quotes"], [])
        self.assertEqual(doc["candles"][SYMBOL], [])
        self.assertEqual(doc["nav"], 1.02)

    def test_skip_before_binding(self):
        report.push()
        report.BOUND.symlink_to(self.db)
        report.push()
        self.https.assert_not_called()
        self.system.assert_not_called()

    def gateway(self, job=None):
        report.BOUND.touch()
        report.HOST.write_text(HOST + "\n")
        report.TOKEN.write_text("T" * 64 + "\n")

        def connection(host, timeout, context):
            self.assertEqual(host, HOST)
            self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(context.check_hostname)
            conn = Mock()

            def request(method, path, body, headers):
                self.assertEqual(method, "PUT")
                self.assertEqual(headers["Authorization"], "Bearer " + "T" * 64)
                self.assertNotIn(b"PRIVATE", body)
                self.assertNotIn(b"T" * 64, body)
                self.calls.append((path, json.loads(body)))

            def reply():
                data = dict(ok=True, request=job if len(self.calls) == 1 else None)
                response = Mock(status=200, length=0)
                response.read.return_value = json.dumps(data).encode()
                return nullcontext(response)

            conn.request.side_effect = request
            conn.getresponse.side_effect = reply
            return conn

        self.https.side_effect = connection

    def test_live_upload_and_page_reply_only_with_report_token(self):
        self.seed(40)
        job = dict(id="b" * 32, before=NOW - 5 * 1800, run=RUN, until=NOW + 24)
        self.gateway(job)
        original = Path.open

        def guarded_open(path, *args, **kwargs):
            if path == report.BOUND:
                raise AssertionError("must never open exchange credentials")
            return original(path, *args, **kwargs)

        with patch.object(Path, "open", guarded_open):
            report.push()
        base = "/v1/view?env=live"
        self.assertEqual(self.calls[0][0], base)
        self.assertEqual(self.calls[0][1]["mode"], "live")
        self.assertEqual(self.calls[1][0], base + "&answer=1")
        self.assertEqual(self.calls[1][1]["id"], job["id"])
        self.assertEqual(self.calls[1][1]["result"], report.history(RUN, job["before"]))
        self.assertTrue(self.calls[2:])
        for path, body in self.calls[2:]:
            self.assertEqual((path, body), (base + "&poll=1", {}))

    def test_foreign_expired_or_malformed_jobs_ignored(self):
        self.seed()
        job = dict(run=RUN, before=NOW, id="b" * 32, until=NOW + 24)
        for change in (dict(run="paper/baseline/demo-v1"), dict(until=NOW),
                       dict(before=-1), dict(id="wrong")):
            self.assertFalse(report._job(dict(job, **change)))
        self.gateway(dict(job, run="paper/baseline/demo-v1"))
        report.push()
        self.assertFalse(any("answer" in path for path, _ in self.calls))

    def test_small_snapshot_no_poll_and_bad_host_no_upload(self):
        self.seed(3)
        self.gateway()
        report.push()
        self.assertEqual(len(self.calls), 1)
        report.HOST.write_text("example.org/" + HOST)
        with self.assertRaises(ValueError):
            report.push()
        self.assertEqual(len(self.calls), 1)


if __name__ == "__main__":
    unittest.main()
