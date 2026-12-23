"""Offline-only tests for staged SQLite snapshots and 236-contract ranking."""
from pathlib import Path
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from contextlib import closing
import json
import sqlite3
import subprocess
import runpy

helper = runpy.run_path("snapshot-market.py")
publish = helper["publish"]
# Keep the sparse synthetic rank fixture. The full warm-up and merge are
# tested with the public archive in backfill11/test_backfill.py.
def sparse_fixture(dst, marker, symbols, history):
    assert dst.in_transaction and marker == slot and sorted(symbols) == names

publish.__globals__["MERGE"] = sparse_fixture
sym = "ZHIPUUSDT"
groups = json.loads(Path("universe.json").read_text())["groups"]
names = sorted(symbol for group in groups.values() for symbol in group)
slot = int(datetime(2026, 12, 21, 1, 0, tzinfo=timezone.utc).timestamp())
with TemporaryDirectory(dir=".") as directory:
    root = Path(directory).resolve()
    source = root / "feed.db"
    target = root / "market.db"
    with closing(sqlite3.connect(source)) as db:
        db.executescript("PRAGMA journal_mode=WAL;"
                         "CREATE TABLE bars(symbol TEXT,t INTEGER,o REAL,n INTEGER);"
                         "CREATE TABLE ready(slot INTEGER,symbols TEXT,completed INTEGER);"
                         "CREATE TABLE private_data(test TEXT);")
        db.execute("INSERT INTO ready VALUES(?,?,?)", (slot, json.dumps(names), slot + 20))
        previous = slot - 3 * 86400
        db.executemany("INSERT INTO bars VALUES(?,?,?,?)", [(s,slot-1800,102,10) for s in names])
        db.executemany("INSERT INTO bars VALUES(?,?,?,?)", [
            ("BTCUSDT",slot-1800,1,3),(sym,slot-181*86400,90,23),(sym, previous, 100, 20),
            (sym, previous + 1800, 101, 12), ("HK0700USDT", previous, 100, 30),
            ("HK0700USDT", previous + 1800, 145, 15)])
        db.executemany("INSERT INTO bars VALUES(?,?,?,?)", [
            (sym, slot - 180 * 86400, 100, 0), (sym, slot - 180 * 86400 - 1800, 100, 0)])
        db.commit()
        publish(source, target)
        assert target.stat().st_mode & 0o777 == 0o640
        assert not (root / "market.db-wal").exists()
        with closing(sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)) as snap:
            assert snap.execute("SELECT MIN(t) FROM bars WHERE symbol=?", (sym,)).fetchone()[0] == slot - 180 * 86400
            assert snap.execute("PRAGMA journal_mode").fetchone() == ("delete",)
            assert snap.execute("SELECT DISTINCT symbol FROM bars ORDER BY symbol").fetchall() == [(s,) for s in names]
            assert snap.execute("SELECT count(*) FROM bars").fetchone()[0] == 241
            assert not snap.execute("SELECT 1 FROM sqlite_master WHERE name='private_data'").fetchone()
        subprocess.run(["./test_control_live", str(root), str(slot)], check=True)
        before = target.read_bytes()
        db.execute("DELETE FROM bars WHERE symbol=? AND t=?", (names[-1], slot - 1800))
        db.commit()
        try:
            publish(source, target)
        except ValueError:
            pass
        else:
            raise AssertionError("incomplete snapshot was admitted")
        assert target.read_bytes() == before
print("PASS WAL source, read-only public subset, atomic publication and failed-feed preservation")
