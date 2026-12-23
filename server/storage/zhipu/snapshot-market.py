#!/usr/bin/env python3
"""Publish a consistent, read-only ZHIPUUSDT subset of the public feed, never account data."""
from contextlib import closing
import json
import os
import runpy
from pathlib import Path
import sqlite3
import tempfile

SYMBOL = "ZHIPUUSDT"
SOURCE = Path("/var/lib/half-hour-demo/market.db")
TARGET = Path("/var/lib/half-hour-market/market.db")


MERGE = runpy.run_path(str(Path(__file__).resolve().with_name("history_merge.py")))["merge"]


def publish(source, target, history=Path("/var/lib/half-hour-market/history.db")):
    if source.is_symlink() or not source.is_file() or target.parent.is_symlink() or target.is_symlink():
        raise ValueError("unsafe market path")
    descriptor, path = tempfile.mkstemp(prefix=".snapshot-", dir=str(target.parent))
    os.close(descriptor)
    try:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as src, \
             closing(sqlite3.connect(Path(path).as_uri(), uri=True)) as dst:
            src.executescript("PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN;")
            marker = src.execute("SELECT slot,symbols,completed FROM ready ORDER BY slot DESC LIMIT 1").fetchone()
            if not marker:
                raise ValueError("no public feed marker")
            slot, raw, complete = marker
            names = json.loads(raw)
            if not (isinstance(names, list) and len(names) == len(set(names)) == 236 and
                    SYMBOL in names and type(slot) is int and type(complete) is int and
                    slot % 1800 == 0 and slot <= complete < slot + 1800):
                raise ValueError("invalid feed marker")
            dst.executescript("PRAGMA trusted_schema=OFF; PRAGMA journal_mode=DELETE; PRAGMA synchronous=FULL;"
                              "CREATE TABLE ready(slot INTEGER PRIMARY KEY,symbols TEXT,completed INTEGER);"
                              "CREATE TABLE bars(symbol TEXT,t INTEGER,o REAL,n INTEGER,"
                              "PRIMARY KEY(symbol,t)) WITHOUT ROWID; BEGIN IMMEDIATE;")
            dst.execute("INSERT INTO ready VALUES(?,?,?)", marker)
            rows = src.execute("SELECT symbol,t,o,n FROM bars WHERE symbol=? AND t>=? AND t<?",
                               (SYMBOL, slot - 180 * 86400, slot))
            dst.executemany("INSERT INTO bars VALUES(?,?,?,?)", rows)
            if not dst.execute("SELECT 1 FROM bars WHERE symbol=? AND t=?", (SYMBOL, slot - 1800)).fetchone():
                raise ValueError("incomplete public feed")
            MERGE(dst, slot, [SYMBOL], history)
            dst.commit()
        # The setgid directory is owned by hh-demo:hh-live. SQLite in DELETE mode
        # leaves no mutable -wal/-shm files for the isolated Live reader to open.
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
