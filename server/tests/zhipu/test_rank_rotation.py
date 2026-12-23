"""Exhaust the fixed Beijing day, session transitions and live feed guards offline."""
import ctypes.util
import datetime
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
BJ = datetime.timezone(datetime.timedelta(hours=8))
SYMBOLS = json.loads((HERE / "universe.json").read_text())
NAMES = sorted(s for group in SYMBOLS["groups"].values() for s in group)
assert len(NAMES) == len(set(NAMES)) == 236
PLAN = {16: 1, 19: -1, 20: -1, 21: -1, 26: -1}
SYMBOL = "ZHIPUUSDT"


def midnight(day):
    return int(datetime.datetime.fromisoformat(day).replace(tzinfo=BJ).timestamp())


def compile_rank(folder):
    path = folder / "live"
    libs = ["-l:" + ctypes.util.find_library(name) if ctypes.util.find_library(name)
            else "-l" + name for name in ("sqlite3", "json-c")]
    subprocess.run([os.environ.get("CXX", "g++"), "-std=c++17", "-O0",
                    "-DHH_OFFLINE_TEST", "-DHH_CONTROL", "-DHH_LIVE",
                    str(HERE / "test_rank_rotation.cpp"), *libs, "-o", str(path)], check=True)
    return path


def test_rank():
    with tempfile.TemporaryDirectory(prefix=".fixed-test-", dir=HERE) as directory:
        base = Path(directory)
        (base / "strategies").mkdir()
        for file in ("universe.json", "holidays.json", "strategies/baseline.json"):
            shutil.copyfile(HERE / file, base / file)
        live = compile_rank(base)
        database = base / "market.db"
        db = sqlite3.connect(database)
        db.executescript("CREATE TABLE ready(slot INTEGER PRIMARY KEY,symbols TEXT,completed INTEGER);"
                         "CREATE TABLE bars(symbol TEXT,t INTEGER,o REAL,n INTEGER,"
                         "PRIMARY KEY(symbol,t)) WITHOUT ROWID;")

        def fixture(slot):
            # Deliberately supply no history. Only the latest marker and the
            # corresponding Zhipu bar are needed for the fixed schedule.
            db.execute("DELETE FROM ready")
            db.execute("DELETE FROM bars")
            db.execute("INSERT INTO ready VALUES(?,?,?)", (slot, json.dumps(NAMES[::-1]), slot + 20))
            db.execute("INSERT INTO bars VALUES(?,?,?,?)", (SYMBOL, slot-1800, 100.0, 12))
            db.commit()

        def invoke(slot, params=(), reject=False):
            db.commit()
            result = subprocess.run([live, str(slot), *map(str, params)], cwd=base,
                                    capture_output=True, text=True)
            if reject:
                assert result.returncode == 1 and result.stderr, result
                return None
            assert result.returncode == 0, result
            return json.loads(result.stdout)

        def run_day(day, sides, params=()):
            start = midnight(day)
            choices = {str(start+1800*k): {
                "symbol": SYMBOL, "side": sign,
                "schedule": params[4] if len(params)==5 else "zhipu-fixed-20261222-v1",
                "market": "HK"} for k, sign in sides.items()}
            transitions, previous = [], 0
            for k in range(48):
                t = start + 1800*k
                if k in sides:
                    fixture(t)
                out = invoke(t, params)
                assert out["day"] == choices and out["choice"] == choices.get(str(t)), (k, out)
                side = out["choice"]["side"] if out["choice"] else 0
                if side != previous:
                    transitions.append((k, side))
                previous = side
            return transitions

        day = "2026-12-22"
        expected = [(16, 1), (17, 0), (19, -1), (22, 0), (26, -1), (27, 0)]
        assert run_day(day, PLAN) == expected
        assert run_day(day, PLAN, (90, 90, 50, "both")) == expected
        assert run_day(day, {16: 1}, (60, 1, 0, "long")) == expected[:2]
        assert run_day(day, {k: -1 for k in (19, 20, 21, 26)}, (30, 1, 0, "short")) == expected[2:]
        for closed in ("2026-12-25", "2026-12-26", "2026-12-27", "2027-01-01"):
            assert run_day(closed, {}) == []
        print("PASS 384 fixed slots, 3 round trips, 09:30-11:00 uninterrupted short, direction and closed days")

        def changed(plan, header="Z1111111T", side="both"):
            encoded = "".join({0:"0", 1:"L", -1:"S"}[plan.get(k,0)] for k in range(48))
            return (60, 1, 0, side, header+encoded)

        assert run_day(day, PLAN, changed(PLAN)) == expected
        moved = {0:1, 1:-1, 17:1, 18:1, 19:1, 47:-1}
        moves = [(0,1),(1,-1),(2,0),(17,1),(20,0),(47,-1)]
        assert run_day(day, moved, changed(moved, "Z0100000T")) == moves
        assert run_day(day, {}, changed(moved, "Z1000000T")) == []
        assert run_day(day, {}, changed(moved, "Z1111111H")) == []
        assert run_day(day, {1:-1,47:-1}, changed(moved, side="short")) == [(1,-1),(2,0),(47,-1)]
        for closed in ("2026-12-25","2026-12-26"):
            assert run_day(closed, {}, changed(moved)) == []
            assert run_day(closed, moved, changed(moved,"Z1111111A")) == moves
            assert run_day(closed, moved, changed(moved,"Z1111111H")) == moves
        print("PASS 528 custom slots, day type, Beijing weekday, midnight, reversal and direction")

        slot = midnight(day)+16*1800
        fixture(slot)
        for bad in ("Z0000000A","Z0000011T","Z1111111X","Z1111121A","R1111111A"):
            invoke(slot, changed(PLAN,bad), reject=True)
        invoke(slot, changed({16:1},side="short"), reject=True)
        invoke(slot, changed({}), reject=True)
        invoke(slot, (30,1,0,"both",changed(PLAN)[-1]), reject=True)
        invoke(slot, (60,1,0,"both","Z1111111T"+"B"*48), reject=True)
        for bad in ((29, 1, 0, "both"), (91, 1, 0, "both"), (60, 0, 0, "both"),
                    (90, 91, 0, "both"), (60, 1, -1, "both"), (60, 1, 51, "both"),
                    (60, 1, 5, "sideways")):
            invoke(slot, bad, reject=True)
        invoke(slot+1, reject=True)
        invoke(midnight("2027-02-01"), reject=True)
        fixture(slot-1800)
        assert invoke(slot)["choice"]["side"] == 1
        fixture(slot-3600)
        invoke(slot, reject=True)
        fixture(slot+1800)
        invoke(slot, reject=True)
        fixture(slot)
        db.execute("DELETE FROM bars")
        invoke(slot, reject=True)
        fixture(slot)
        db.execute("UPDATE ready SET symbols=?", (json.dumps(NAMES[:-1]),))
        invoke(slot, reject=True)
        fixture(slot)
        db.execute("UPDATE ready SET completed=slot+1800")
        invoke(slot, reject=True)
        fixture(slot)
        cfg = base / "strategies" / "baseline.json"
        invalid = json.loads(cfg.read_text())
        invalid["windows"][1]["start"] = "08:00"
        cfg.write_text(json.dumps(invalid))
        invoke(slot, reject=True)
        invalid["windows"][1]["start"] = "10:00"
        cfg.write_text(json.dumps(invalid))
        invoke(slot, reject=True)
        db.close()
        print("PASS activation parameters, expired calendar, stale/missing/malformed snapshots and invalid schedule")


if __name__ == "__main__":
    test_rank()
