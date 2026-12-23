"""Read-only projections, synthetic ledgers and mock systemd, no trading or network."""
import json
import sqlite3
import sys
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

here = Path(__file__).resolve().parent
if not (here / "test_rotation.py").is_file():
    sys.path[:0] = [str(here), str(here / "../../liveprep/cpp"), str(here / "../../mobile/server"),
                    str(here.parent / "report11")]
    import live_report  # Ensure the standalone staged patch is exercised by the fixtures.
    assert Path(live_report.__file__).resolve().parent == here
    import test_rotation as f
elif __package__:
    from . import test_rotation as f
else:
    import test_rotation as f

report = f.report
PARAMS = dict(days=60, stop=30, samples=1, score=0, usage=100, side="both")


class InitialSlot(unittest.TestCase):
    replace = f.Rotation.replace
    advance = f.Rotation.advance
    seed = f.Rotation.seed
    permit = f.Rotation.permit
    candles = f.Rotation.candles
    snapshot = f.Rotation.snapshot

    def setUp(self):
        f.Rotation.setUp(self)
        self.running["half-hour-live.service"] = True
        self.permit(self.root, "ZHIPUUSDT")
        for folder in (self.root, self.rot):
            for name in ("RUN.json", "health.json"):
                file = folder / name
                doc = json.loads(file.read_text())
                doc.update(params=PARAMS, issuedAt=f.NOW)
                file.write_text(json.dumps(doc))
            with closing(sqlite3.connect(folder / "view.db")) as db, db:
                doc = json.loads(db.execute("SELECT data FROM public_view").fetchone()[0])
                doc.update(status="INACTIVE", statusAt=f.NOW)
                doc["account"].update(position=None, entries=0, exits=0)
                db.execute("UPDATE public_view SET data=?", (json.dumps(doc),))
                db.execute("DELETE FROM trades")
            self.change(folder, pos=None, reason="WAIT_NEXT_SLOT", status="INACTIVE",
                        slot_status="INACTIVE", done=f.SLOT, allocationPnl="0",
                        activation=dict(id=f.ID, issuedAt=f.NOW, params=PARAMS))

    def change(self, folder, **attrs):
        with closing(sqlite3.connect(folder / "ledger.db")) as db, db:
            state = json.loads(db.execute("SELECT data FROM state").fetchone()[0])
            state.update(attrs)
            db.execute("UPDATE state SET data=?", (json.dumps(state),))
            db.execute("DELETE FROM journal")

    def test_both_await_first_full_slot(self):
        snap = self.snapshot()
        self.assertEqual(snap["status"], "OFF_SESSION")
        self.assertEqual(len(snap["strategies"]), 2)
        for item in snap["strategies"]:
            self.assertTrue(item["enabled"] and item["account"]["managed"])
            self.assertEqual(item["status"], "OFF_SESSION")
            summary = snap["strategyFunds"][item["run"]]
            self.assertEqual(summary["principalUSDT"], 107 if item["run"] == f.R else 238)
            self.assertIsNone(summary["position"])

    def check_hidden(self):
        snap = self.snapshot()
        item = next(x for x in snap["strategies"] if x["run"] == f.R)
        self.assertFalse(item["enabled"] or item["account"]["managed"])
        self.assertNotEqual(item["status"], "OFF_SESSION")
        self.assertIsNone(snap["strategyFunds"].get(f.R, {}).get("principalUSDT"))
        self.assertEqual(snap["strategyFunds"][f.Z]["principalUSDT"], 238)

    def test_unverified_ledger(self):
        for attrs in (dict(reason="OTHER"), dict(done=f.SLOT-1800), dict(status="BLOCKED"),
                      dict(slot_status="PAUSED"), dict(pending={}), dict(cleanup={}),
                      dict(pos={}), dict(activation=dict(id="c"*32, issuedAt=f.NOW, params=PARAMS)),
                      dict(activation=dict(id=f.ID, issuedAt=f.NOW, params=dict(PARAMS, days=90)))):
            with self.subTest(attrs=attrs):
                with closing(sqlite3.connect(self.rot / "ledger.db")) as db:
                    old = json.loads(db.execute("SELECT data FROM state").fetchone()[0])
                self.change(self.rot, **attrs)
                self.check_hidden()
                self.change(self.rot, **dict({k:None for k in attrs}, **old))

    def test_stopped_or_stale_heartbeat(self):
        self.running["half-hour-rotation.service"] = False
        self.check_hidden()
        self.running["half-hour-rotation.service"] = True
        (self.rot / "health.json").unlink()
        self.check_hidden()

    def test_revoked_while_reading(self):
        permit = report._verified_permit
        reads = []
        def raced(run, stamp, now):
            if run == f.R:
                reads.append(run)
                if len(reads) > 1:
                    return None
            return permit(run, stamp, now)
        with patch.object(report, "_verified_permit", raced):
            self.check_hidden()
        self.assertEqual(len(reads), 2)


if __name__ == "__main__":
    unittest.main()
