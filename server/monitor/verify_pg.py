#!/usr/bin/env python3
"""Read-only smoke test for the deployed phone store. Emits no account data."""
from contextlib import closing
import argparse
import json
import secrets

import pgstore

LEDGER = {"state": "id,data", "journal": "id,kind,data",
          "public_view": "id,data", "trades": "opened,data"}
WALLET = {"curve": "scope,bucket,stamp,equity",
          "latest": "scope,stamp,balance,available,unrealized,equity"}
TABLES = {**{s: LEDGER for s in pgstore.SLOTS.values()},
          **{s: WALLET for s in pgstore.WALLETS.values()},
          "qp_control": {"receipt": "id,result", "status": "singleton,lastId,available,cap"},
          "qp_lab": {"ledger": "run,t,event", "meta": "key,val", "bars": "symbol,t,o,h,l,c,n"},
          "qp_market": {"bars": "symbol,t,o,h,l,c,n", "ready": "slot,symbols,completed"}}
GRANTS = {"receipt": ("INSERT", "UPDATE"), "status": ("INSERT", "UPDATE"),
          "latest": ("INSERT", "UPDATE"), "curve": ("INSERT", "DELETE")}


def check_schema(schema):
    with closing(pgstore.Store(schema)) as db:
        db.execute("BEGIN READ ONLY")
        result = db.execute("SELECT current_database(),current_user,current_setting('transaction_read_only')").fetchone()
        if result != ("quantpulse", "qp_monitor", "on"):
            raise RuntimeError("wrong PostgreSQL session")
        for table, columns in TABLES[schema].items():
            db.execute("SELECT " + columns + " FROM " + table + " LIMIT 0")
            for grant in GRANTS.get(table, ()):
                if not db.execute("SELECT has_table_privilege(?,?)", (schema + "." + table, grant)).fetchone()[0]:
                    raise RuntimeError("missing grant on " + schema + "." + table + " " + grant)
        if schema in pgstore.SLOTS.values():
            for table in ("state", "public_view"):
                row = db.execute("SELECT data FROM " + table + " WHERE id=1").fetchone()
                if row and (not isinstance(row[0], str) or not isinstance(json.loads(row[0]), dict)):
                    raise RuntimeError("malformed ledger or projection")
        if schema == "qp_market":
            row = db.execute("SELECT slot,symbols,completed FROM ready ORDER BY slot DESC LIMIT 1").fetchone()
            if row:
                symbols = json.loads(row[1])
                if type(row[0]) is not int or len(symbols) != len(set(symbols)) or len(symbols) != 236:
                    raise RuntimeError("bad market marker")
                sample = db.execute("SELECT o,h,l,c,n FROM bars WHERE symbol=? AND t=?",
                                    (symbols[0],row[0] - 1800)).fetchone()
                if not sample or any(type(value) not in (int, float) for value in sample):
                    raise RuntimeError("missing candle or non-JSON numeric type")
        if schema in pgstore.WALLETS.values():
            row = db.execute("SELECT pg_typeof(scope)::text FROM latest LIMIT 1").fetchone()
            if row is not None and row[0] != "bytea":
                raise RuntimeError("unexpected wallet key type")
        if schema == "qp_control":
            db.execute("SELECT lastId,coalesce(result,'idle'),available,cap "
                       "FROM status LEFT JOIN receipt ON lastId=receipt.id").fetchall()
        db.execute("ROLLBACK")


class _Rollback(Exception):
    pass


def check_rollback():
    """Smoke-test only fresh random identifiers, never mutate an existing row."""
    import wallet
    ident = secrets.token_hex(16)
    with closing(pgstore.Store("qp_control")) as db:
        try:
            with db:
                stmt = "INSERT INTO receipt(id,result) VALUES(?,'failed') ON CONFLICT(id) DO NOTHING"
                if db.execute(stmt, (ident,)).rowcount != 1 or db.execute(stmt, (ident,)).rowcount:
                    raise RuntimeError("receipt idempotence")
                db.execute("UPDATE receipt SET result=? WHERE id=?", ("ok", ident))
                raise _Rollback()
        except _Rollback:
            pass
        if db.execute("SELECT 1 FROM receipt WHERE id=?", (ident,)).fetchone():
            raise RuntimeError("receipt rollback failed")
    for mode in ("paper","live"):
        scope = secrets.token_bytes(32)
        with closing(wallet._database(mode)) as db:
            try:
                with db:
                    if db.execute("SELECT 1 FROM latest WHERE scope=?", (scope,)).fetchone():
                        raise RuntimeError("scope conflict")
                    for stamp, price, prev in ((3600, "100", None), (7200, "101", 3600)):
                        wallet._record(db, scope, prev, (stamp, price, price, "0", price))
                    curve, change = wallet._curve(db, scope, 7200, "101")
                    if len(curve) != 2 or change != 1:
                        raise RuntimeError("curve mismatch")
                    raise _Rollback()
            except _Rollback:
                pass
            for table in ("latest", "curve"):
                if db.execute("SELECT 1 FROM " + table + " WHERE scope=?", (scope,)).fetchone():
                    raise RuntimeError("wallet rollback failed")
    print("PASS synthetic receipt and wallet transactions rolled back")


def check_reports():
    import collect
    import live_report
    for name, source in (("demo", collect), ("live", live_report)):
        doc = source.collect()
        size = len(collect.encode(doc))
        if not 0 < size <= 44999 or doc.get("error"):
            raise RuntimeError("unavailable projection: " + name + " " + str(doc.get("error")))
        print("PASS", name, "snapshot bytes", size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reports", action="store_true", help="also render deployed snapshots locally")
    parser.add_argument("--rollback", action="store_true", help="exercise isolated writes and force rollback")
    args = parser.parse_args()
    if not pgstore.PG:
        raise RuntimeError("must run against PostgreSQL")
    for scope in TABLES:
        print("Checking", scope, flush=True)
        check_schema(scope)
    if args.rollback:
        check_rollback()
    if args.reports:
        check_reports()
    print("PASS PostgreSQL monitor access")
