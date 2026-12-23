"""One read-only USDT futures snapshot per account and minute.

Only collect(mode) is called by the reporting service. Equity changes include
transfers and all trading activity. They are not a measure of strategy profit.
"""

import hashlib
import hmac
import http.client
import json
import os
import re
import sqlite3
import pgstore
import ssl
import stat
import time
from contextlib import closing
from decimal import Decimal
from pathlib import Path


_VENUES = {
    "paper": ("demo-fapi.binance.com", Path("/etc/half-hour-demo/credentials")),
    "live": ("fapi.binance.com", Path("/etc/half-hour-live/credentials")),
}
_STATE = Path("/var/lib/half-hour-wallet")
_FIELDS = ("walletBalance", "availableBalance", "unrealizedProfit", "marginBalance")
_LIMIT = 2 * 1024 * 1024


def _require(ok):
    if not ok:
        raise ValueError("wallet unavailable")


def _unique(pairs):
    result = dict(pairs)
    _require(len(result) == len(pairs))
    return result


def _private_file(path, flags):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                 and info.st_nlink == 1 and not info.st_mode & 0o077)
        return fd
    except Exception:
        os.close(fd)
        raise


def _credentials(mode):
    with os.fdopen(_private_file(_VENUES[mode][1], os.O_RDONLY), "rb") as f:
        raw = f.read(16385)
    _require(0 < len(raw) <= 16384)
    obj = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
    key, secret = obj["apiKey"], obj["secretKey"]
    _require(all(type(x) is str and re.fullmatch(r"[A-Za-z0-9]{16,96}", x)
                 for x in (key, secret)))
    return key, secret


def _amount(value):
    _require(type(value) is str and re.fullmatch(r"-?[0-9]{1,16}(?:[.][0-9]{1,12})?", value))
    return Decimal(value)


def _usdt(raw):
    obj = json.loads(raw.decode("utf8"), object_pairs_hook=_unique)
    _require(isinstance(obj, dict) and "code" not in obj and isinstance(obj.get("assets"), list))
    rows = [row for row in obj["assets"] if row["asset"] == "USDT"]
    _require(len(rows) == 1)
    # All four values must come from the same USDT row. The balance endpoint's
    # crossUnPnl omits isolated positions. Global totals can be in USD.
    return tuple(format(_amount(rows[0][field]), "f") for field in _FIELDS)


def _fetch(mode, key, secret):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    host = _VENUES[mode][0]
    with closing(http.client.HTTPSConnection(host, timeout=4, context=context)) as conn:
        conn.set_debuglevel(0)
        query = "recvWindow=5000&timestamp=" + str(time.time_ns() // 1_000_000)
        signature = hmac.digest(secret.encode("ascii"), query.encode("ascii"), "sha256").hex()
        conn.request("GET", "/fapi/v3/account?" + query + "&signature=" + signature,
                     headers={"X-MBX-APIKEY": key, "Accept": "application/json"})
        with conn.getresponse() as res:
            _require(res.status == 200)
            raw = res.read(_LIMIT + 1)
            _require(len(raw) <= _LIMIT and res.length in (None, 0))
    return _usdt(raw)


def _database(mode):
    if pgstore.PG:
        return pgstore.Store(pgstore.WALLETS[mode])
    _STATE.mkdir(mode=0o700, exist_ok=True)
    info = _STATE.lstat()
    _require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
             and stat.S_IMODE(info.st_mode) == 0o700)
    path = _STATE / (mode + ".db")
    os.close(_private_file(path, os.O_CREAT | os.O_RDWR))
    db = sqlite3.connect(str(path), timeout=0.5)
    try:
        db.executescript("""
            PRAGMA trusted_schema=OFF;
            CREATE TABLE IF NOT EXISTS latest(
                scope BLOB PRIMARY KEY, stamp INTEGER NOT NULL,
                balance TEXT, available TEXT, unrealized TEXT, equity TEXT
            ) WITHOUT ROWID;
            CREATE TABLE IF NOT EXISTS curve(
                scope BLOB, bucket INTEGER, stamp INTEGER NOT NULL, equity TEXT,
                PRIMARY KEY(scope,bucket)
            ) WITHOUT ROWID;
        """)
        return db
    except Exception:
        db.close()
        raise


def _record(db, scope, previous, row):
    stamp, _, _, _, equity = row
    db.execute("""INSERT INTO latest(scope,stamp,balance,available,unrealized,equity)
        VALUES(?,?,?,?,?,?) ON CONFLICT(scope) DO UPDATE SET stamp=excluded.stamp,
        balance=excluded.balance,available=excluded.available,unrealized=excluded.unrealized,
        equity=excluded.equity""", (scope,) + row)
    # Keep the first actual observation in each UTC five-minute interval.
    db.execute("INSERT INTO curve(scope,bucket,stamp,equity) VALUES(?,?,?,?) ON CONFLICT(scope,bucket) DO NOTHING",
               (scope, stamp // 300 * 300, stamp, equity))
    if previous is None or previous // 3600 == stamp // 3600:
        return
    # Compact only hours newly past the first day. This keeps the initial
    # observation and one genuine reading per historical hour indefinitely.
    start = (previous // 3600 - 24) * 3600
    end = (stamp // 3600 - 24) * 3600
    db.execute("""
        DELETE FROM curve WHERE scope=? AND bucket>=? AND bucket<? AND bucket NOT IN (
            SELECT min(bucket) FROM curve WHERE scope=? AND bucket>=? AND bucket<?
            GROUP BY bucket / 3600
        )""", (scope, start, end, scope, start, end))


def _curve(db, scope, stamp, equity):
    rows = db.execute("SELECT stamp,equity FROM curve WHERE scope=? ORDER BY bucket LIMIT 50",
                      (scope,)).fetchall()
    first = rows[0][0]
    if len(rows) == 50:
        # Indexed time lookups keep the cost bounded as history grows. No
        # interpolation across outages or synthetic timestamps on the phone.
        rows = rows[:1]
        for i in range(1, 49):
            target = first + (stamp - first) * i // 49
            point = db.execute(
                "SELECT stamp,equity FROM curve WHERE scope=? AND bucket<=? AND stamp<=? "
                "ORDER BY bucket DESC LIMIT 1", (scope, target, target)).fetchone()
            if point and point[0] > rows[-1][0]:
                rows.append(point)
    if stamp > rows[-1][0]:
        rows.append((stamp, equity))
    _require(rows[-1] == (stamp, equity))
    return [[t, float(_amount(value))] for t, value in rows], _amount(equity) - _amount(rows[0][1])


def collect(mode):
    """Return a sanitized report, an explicitly stale previous reading, or None."""
    if type(mode) is not str or mode not in _VENUES:
        return None
    try:
        key, secret = _credentials(mode)
        # Local-only namespace avoids showing another account's cached data
        # after credentials change. No key, alias or scope goes to the phone.
        scope = hashlib.sha256(("wallet-v1:" + mode + ":" + key).encode("ascii")).digest()
        with closing(_database(mode)) as db, db:
            if not pgstore.PG:
                db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT stamp,balance,available,unrealized,equity FROM latest "
                             "WHERE scope=?", (scope,)).fetchone()
            now = int(time.time())
            stale = bool(row and now < row[0])
            if row is None or now // 60 > row[0] // 60:
                try:
                    values = _fetch(mode, key, secret)
                except Exception:
                    if not row:
                        return None
                    stale = True
                else:
                    latest = (int(time.time()),) + values
                    _require(latest[0] >= now)
                    _record(db, scope, row[0] if row else None, latest)
                    row = latest
            stamp, balance, available, unrealized, equity = row
            curve, change = _curve(db, scope, stamp, equity)
        return dict(mode=mode, asOf=stamp, stale=stale, balance=float(_amount(balance)),
                    available=float(_amount(available)), unrealized=float(_amount(unrealized)),
                    equity=float(_amount(equity)), curve=curve, since=curve[0][0], change=float(change))
    except Exception:
        # Neither request errors nor raw account/credential data are loggable.
        return None
