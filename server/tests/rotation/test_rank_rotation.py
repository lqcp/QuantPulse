"""Synthetic SQLite fixture for the fixed mainland, Hong Kong, Korean and US ranking."""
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


def inside(day, hour, minute=0):
    return int(datetime.datetime(2026, 12, day, hour, minute, tzinfo=BJ).timestamp())


def compile_rank(folder, live):
    path = folder / ("live" if live else "demo")
    flags = ["-DHH_OFFLINE_TEST", "-DHH_CONTROL"] + (["-DHH_LIVE"] if live else [])
    libs = ["-l:" + ctypes.util.find_library(name) if ctypes.util.find_library(name)
            else "-l" + name for name in ("sqlite3", "json-c")]
    subprocess.run([os.environ.get("CXX", "g++"), "-std=c++17", "-O0",
                    "-fno-fast-math", "-ffp-contract=off", *flags,
                    str(HERE / "test_rank_rotation.cpp"), *libs, "-o", str(path)], check=True)
    return path


def test_rank():
    with tempfile.TemporaryDirectory(prefix=".rotation-test-", dir=HERE) as directory:
        base = Path(directory)
        (base / "strategies").mkdir()
        for file in ("universe.json", "holidays.json", "strategies/baseline.json"):
            shutil.copyfile(HERE / file, base / file)
        live = compile_rank(base, True)
        demo = compile_rank(base, False)
        database = base / "market.db"
        db = sqlite3.connect(database)
        db.executescript("CREATE TABLE ready(slot INTEGER PRIMARY KEY,symbols TEXT,completed INTEGER);"
                         "CREATE TABLE bars(symbol TEXT,t INTEGER,o REAL,n INTEGER,"
                         "PRIMARY KEY(symbol,t)) WITHOUT ROWID;")

        def fixture(slot, prices, days_back=1):
            previous = slot - days_back * 86400
            db.execute("DELETE FROM ready")
            db.execute("DELETE FROM bars")
            db.execute("INSERT INTO ready VALUES(?,?,?)", (slot, json.dumps(NAMES[::-1]), slot + 20))
            db.executemany("INSERT INTO bars VALUES(?,?,?,?)",
                           [(sym, slot-1800, 100.0, 0) for sym in NAMES])
            for symbol, px in prices.items():
                db.executemany("INSERT INTO bars VALUES(?,?,?,?)",
                               [(symbol, previous, 100.0, 5), (symbol, previous+1800, px, 7)])
            db.commit()

        def invoke(slot, binary=live, reject=False, params=()):
            db.commit()
            result = subprocess.run([binary, str(slot), *map(str, params)], cwd=base, capture_output=True, text=True)
            if reject:
                assert result.returncode == 1 and result.stderr, result
                return None
            assert result.returncode == 0, result
            return json.loads(result.stdout)

        def tuned(days=60, samples=1, score=0, side="both", reject=False):
            result = invoke(slot, params=(days, samples, score, side), reject=reject)
            return None if reject else result["choice"]

        # The top result has a single long sample. The runner-up has two
        # profitable short ones. No failing filter can promote the runner-up.
        slot = inside(23, 9)
        fixture(slot, {"ZHIPUUSDT": 110, "HK0700USDT": 97})
        db.executemany("INSERT INTO bars VALUES(?,?,?,?)",
                       [("HK0700USDT", slot-2*86400, 100, 4),
                        ("HK0700USDT", slot-2*86400+1800, 97, 4)])
        assert tuned() == invoke(slot)["choice"]
        assert tuned(side="long")["symbol"] == "ZHIPUUSDT"
        assert tuned(side="short") is None and tuned(samples=2) is None
        fixture(slot, {"ZHIPUUSDT": 97})
        assert tuned(side="short")["side"] == -1 and tuned(side="long") is None
        assert tuned(score=28) is not None and tuned(score=29) is None
        assert tuned(score=50) is None
        fixture(slot, {"ZHIPUUSDT": 102})
        assert tuned(score=18) is not None and tuned(score=19) is None
        for bad in ((29, 1, 0, "both"), (91, 1, 0, "both"), (60, 0, 0, "both"),
                    (90, 91, 0, "both"), (60, 1, -1, "both"), (60, 1, 51, "both"),
                    (60, 1, 5, "sideways")):
            tuned(*bad, reject=True)

        # Construct 91 historical HK sessions, independently excluding
        # weekends and holidays. Even a 90-trading-day window spans >120 days.
        holidays = json.loads((HERE / "holidays.json").read_text())["HK"]
        sessions = []
        for i in range(1, 181):
            t = slot - i*86400
            date = datetime.datetime.fromtimestamp(t, BJ).date()
            if date.weekday() < 5 and date.isoformat() not in holidays:
                sessions.append(t)
        assert sessions[89] < slot - 120*86400
        fixture(slot, {})
        for t in sessions[:91]:
            db.executemany("INSERT INTO bars VALUES(?,?,?,?)",
                           [("ZHIPUUSDT", t, 100, 1), ("ZHIPUUSDT", t+1800, 101, 2)])
        assert invoke(slot)["choice"]["n"] == 60
        for days in (30, 45, 60, 90):
            choice = tuned(days=days, samples=days)
            assert choice["n"] == days and choice["symbol"] == "ZHIPUUSDT"
        db.execute("DELETE FROM bars WHERE symbol='ZHIPUUSDT' AND t=?", (sessions[15],))
        assert tuned(days=90, samples=90) is None
        assert tuned(days=90, samples=89)["n"] == 89
        print("PASS trading days 30 to 90, sample and score gates, side, no promotion, day/slot consistency")
        def check(slot, symbol, side, market):
            result = invoke(slot)
            assert result == invoke(slot, demo)
            choice = result["choice"]
            assert result["active"] and set(choice) == {"symbol", "side", "market", "n", "score"}
            assert (choice["symbol"], choice["side"], choice["market"], choice["n"]) == (symbol, side, market, 1), choice
            assert choice["score"] > 0

        # Monday morning in Beijing is Sunday in New York. US is excluded,
        # HK and KR compete. Only one winner is returned to the execution path.
        slot = inside(21, 9)
        fixture(slot, {"ZHIPUUSDT": 104, "HK0700USDT": 120, "AAPLUSDT": 160,
                       "SAMSUNGUSDT": 92}, days_back=3)
        check(slot, "HK0700USDT", 1, "HK")
        # Non-winners must also have a complete readiness bar.
        db.execute("DELETE FROM bars WHERE symbol='AAPLUSDT' AND t=?", (slot-1800,))
        invoke(slot, reject=True)
        fixture(slot, {})
        assert invoke(slot) == {"active": True, "choice": None}
        for wrong in (NAMES[:-1], NAMES[:-1]+[NAMES[0]], NAMES[:-1]+["BADUSDT"]):
            db.execute("UPDATE ready SET symbols=?", (json.dumps(wrong),))
            invoke(slot, reject=True)
        db.execute("DELETE FROM ready")
        invoke(slot, reject=True)
        fixture(slot, {})
        invoke(slot+3600, reject=True)

        # Different local sessions, both directions, penalties and ties.
        slot = inside(23, 9)
        fixture(slot, {"ZHIPUUSDT": 107, "AAPLUSDT": 130, "SAMSUNGUSDT": 91})
        check(slot, "AAPLUSDT", 1, "US")
        fixture(slot, {"SAMSUNGUSDT": 78, "AAPLUSDT": 112, "HK0700USDT": 119})
        check(slot, "SAMSUNGUSDT", -1, "KR")
        fixture(slot, {"AAOIUSDT": 107, "AAPLUSDT": 107})
        check(slot, "AAOIUSDT", 1, "US")
        fixture(slot, {"SOXLUSDT": 110.05, "ZHIPUUSDT": 110})
        check(slot, "ZHIPUUSDT", 1, "HK")
        slot = inside(22, 10)
        fixture(slot, {"CXMTUSDT": 87, "ZHIPUUSDT": 105, "AAPLUSDT": 145})
        check(slot, "CXMTUSDT", -1, "CN")
        slot = inside(19, 2)
        fixture(slot, {"AAPLUSDT": 111, "ZHIPUUSDT": 140})
        check(slot, "AAPLUSDT", 1, "US")
        assert invoke(inside(20, 2)) == {"active": False, "choice": None}
        assert invoke(inside(25, 21)) == {"active": False, "choice": None}
        def custom(days="1111111", markets="1111", product="A", slots="B"*48,
                   side="both", reject=False):
            tune="R"+days+markets+product+slots
            result=invoke(slot,params=(60,1,0,side,tune),reject=reject)
            return None if reject else result["choice"]

        # Saturday in Beijing, Friday in New York. Local trading sessions are
        # unchanged. The extra weekday selection is evaluated in Beijing.
        assert custom()==invoke(slot)["choice"]
        assert custom(days="0000010",markets="1000")["symbol"]=="AAPLUSDT"
        assert custom(days="0000100") is None
        assert custom(slots="0000L"+"0"*43)["side"]==1
        assert custom(slots="0000S"+"0"*43) is None
        assert custom(slots="LLLL0"+"L"*43) is None
        assert custom(slots="B"*48,side="short") is None
        slot=inside(23,9)
        fixture(slot,{"SOXLUSDT":122,"ZHIPUUSDT":120,"SAMSUNGUSDT":84})
        assert custom(product="L")["symbol"]=="SOXLUSDT"
        assert custom(product="N") is None and custom(markets="0111") is None
        fixture(slot,{"ZHIPUUSDT":124,"SOXLUSDT":120})
        assert custom(product="N",markets="0100")["symbol"]=="ZHIPUUSDT"
        assert custom(product="L") is None and custom(markets="1011") is None
        fixture(slot,{"SAMSUNGUSDT":74,"SOXLUSDT":120})
        assert custom(markets="0001",slots="S"*48)["symbol"]=="SAMSUNGUSDT"
        assert custom(markets="1110") is None
        slot=inside(22,10)
        fixture(slot,{"CXMTUSDT":87,"ZHIPUUSDT":105})
        assert custom(markets="0010",side="short")["symbol"]=="CXMTUSDT"
        assert custom(markets="1101") is None
        for bad in (dict(days="0000000"),dict(days="111111x"),dict(markets="0000"),
                    dict(markets="111x"),dict(product="X"),dict(slots="0"*48),
                    dict(slots="L"*48,side="short"),dict(slots="S"*47+"X")):
            custom(reject=True,**bad)
        print("PASS custom Beijing weekdays, four markets, leveraged flag, time, side and no promotion")

        # A different set or market must fail even when the count is 236.
        for misassignment in ("replacement", "swap", "duplicate"):
            modified = json.loads(json.dumps(SYMBOLS))
            us = modified["groups"]["US"]
            hk = modified["groups"]["HK"]
            if misassignment == "replacement":
                us[0] = "BADUSDT"
            elif misassignment == "swap":
                us[0], hk[0] = hk[0], us[0]
            else:
                us[0] = us[1]
            (base / "universe.json").write_text(json.dumps(modified))
            invoke(slot, reject=True)
        db.close()
    print("PASS 236 ranking, four sessions, long/short, weekend, holiday, ties, penalties, marker and allowlist")


if __name__ == "__main__":
    test_rank()
