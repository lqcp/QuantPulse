#!/usr/bin/env python3
"""Atomic read-only projection of public half-hour bars for the 236-contract engine."""
from contextlib import closing
import hashlib
import json
import os
import runpy
from pathlib import Path
import sqlite3
import tempfile

SOURCE = Path("/var/lib/half-hour-demo/market.db")
TARGET = Path("/var/lib/half-hour-market/rotation/market.db")
UNIVERSE_HASH = "38b21520b16b3097e9abae4652743604554152e16e1831f6ab24150eb49e7e4c"
DAYS = 180


def names():
    raw = Path(__file__).resolve().with_name("universe.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != UNIVERSE_HASH:
        raise ValueError("unexpected universe")
    groups = json.loads(raw)["groups"]
    symbols = sorted(s for group in groups.values() for s in group)
    if len(symbols) != 236 or len(set(symbols)) != 236:
        raise ValueError("invalid universe")
    return symbols


MERGE = runpy.run_path(str(Path(__file__).resolve().with_name("history_merge.py")))["merge"]


def publish(source, target, history=Path("/var/lib/half-hour-market/history.db")):
    expected = names()
    if source.is_symlink() or not source.is_file() or target.parent.is_symlink() or target.is_symlink():
        raise ValueError("unsafe market path")
    descriptor, path = tempfile.mkstemp(prefix=".snapshot-", dir=str(target.parent))
    os.close(descriptor)
    try:
        with closing(sqlite3.connect(Path(path).as_uri(), uri=True, timeout=5)) as dst:
            dst.executescript("PRAGMA trusted_schema=OFF; PRAGMA journal_mode=DELETE;"
                              "PRAGMA synchronous=FULL; PRAGMA cache_size=-8192; PRAGMA temp_store=FILE;"
                              "CREATE TABLE ready(slot INTEGER PRIMARY KEY,symbols TEXT,completed INTEGER);"
                              "CREATE TABLE bars(symbol TEXT,t INTEGER,o REAL,n INTEGER,"
                              "PRIMARY KEY(symbol,t)) WITHOUT ROWID;")
            # Same transaction and read-only source for the marker and every bar.
            # Indexed scans stay inside SQLite instead of moving millions of rows
            # through the interpreter or copying unrelated/private source tables.
            dst.execute("ATTACH DATABASE ? AS feed", (source.as_uri()+"?mode=ro",))
            dst.execute("BEGIN")
            marker = dst.execute("SELECT slot,symbols,completed FROM feed.ready ORDER BY slot DESC LIMIT 1").fetchone()
            if not marker:
                raise ValueError("missing feed marker")
            slot, raw, completed = marker
            if not (type(slot) is int and type(completed) is int and slot > 0 and
                    slot % 1800 == 0 and slot <= completed < slot+1800 and
                    type(raw) is str and len(raw) <= 65536):
                raise ValueError("invalid feed marker")
            symbols = json.loads(raw)
            if not isinstance(symbols,list) or sorted(symbols) != expected:
                raise ValueError("wrong feed universe")
            dst.execute("INSERT INTO ready VALUES(?,?,?)", (slot, json.dumps(expected), completed))
            for name in expected:
                dst.execute("INSERT INTO main.bars(symbol,t,o,n) SELECT symbol,t,o,n FROM feed.bars "
                            "WHERE symbol=? AND t>=? AND t<? ORDER BY t", (name, slot-DAYS*86400, slot))
                if not dst.execute("SELECT 1 FROM main.bars WHERE symbol=? AND t=?",
                                   (name,slot-1800)).fetchone():
                    raise ValueError("incomplete public feed")
            MERGE(dst, slot, expected, history)
            dst.commit()
        os.chmod(path, 0o640)
        os.replace(path, str(target))
        fd = os.open(str(target.parent), os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        Path(path).unlink(missing_ok=True)


if __name__ == "__main__":
    publish(SOURCE, TARGET)
