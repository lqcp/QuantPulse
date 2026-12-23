"""Local PostgreSQL store for the phone services. No database discovery or fallback."""
from contextlib import closing, contextmanager
import os
from pathlib import Path
import sqlite3
import sys

HERE = Path(__file__).resolve().parent
# Only the packaged offline runners use synthetic SQLite fixtures.
_TEST = Path(sys.argv[0]).resolve() in (
    HERE.parent / "tests/regress.py", HERE / "test_strategy_registry.py")
_BACKEND = os.environ.get("QP_MONITOR_BACKEND", "sqlite-test" if _TEST else "postgres")
if _BACKEND != "postgres" and not (_TEST and _BACKEND == "sqlite-test"):
    raise RuntimeError("PostgreSQL required")
PG = _BACKEND == "postgres"
SLOTS = {"paper": "qp_demo", "live": "qp_zhipu", "rotation": "qp_rotation"}
WALLETS = {"paper": "qp_wallet_demo", "live": "qp_wallet_live"}
READ = set(SLOTS.values()) | {"qp_market", "qp_lab"}
WRITE = set(WALLETS.values()) | {"qp_control"}
DEMO = Path("/var/lib/half-hour-demo")
LIVE = Path("/var/lib/half-hour-live")
FOLDERS = {DEMO: "qp_demo", LIVE: "qp_zhipu", LIVE / "rotation": "qp_rotation"}
MARKETS = {DEMO, Path("/var/lib/half-hour-market/rotation")}


def route(folder, filename):
    folder = Path(folder)
    if filename == "paper.db" and folder == Path("/var/lib/half-hour-lab"):
        return "qp_lab"
    if filename == "market.db" and folder in MARKETS:
        return "qp_market"
    if filename in ("view.db", "ledger.db") and folder in FOLDERS:
        return FOLDERS[folder]
    raise ValueError("unknown monitor store")


@contextmanager
def readonly(schema):
    if schema not in READ:
        raise ValueError("unknown read scope")
    with closing(Store(schema)) as db, db:
        yield db


class Store:
    """One schema per connection. Explicit transactions keep polling out of idle-in-transaction."""
    def __init__(self, schema):
        if not PG or schema not in READ | WRITE:
            raise ValueError("unknown PostgreSQL scope")
        import psycopg2
        self.schema = schema
        self.error = psycopg2.Error
        try:
            self.conn = psycopg2.connect(host="/run/quantpulse-pg", port=5432,
                dbname="quantpulse", user="qp_monitor", connect_timeout=3,
                application_name="quantpulse-monitor",
                options=f"-c search_path=pg_catalog,{schema},pg_temp -c lock_timeout=2500 "
                        "-c statement_timeout=15000 -c idle_in_transaction_session_timeout=30000")
            self.conn.autocommit = True
        except self.error:
            raise sqlite3.OperationalError("monitor database unavailable") from None

    def __enter__(self):
        self.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY" if self.schema in READ else "BEGIN")
        if self.schema in WALLETS.values():
            self.execute("SELECT pg_advisory_xact_lock(60814, ?)", (1 if self.schema == WALLETS["live"] else 2,))
        return self

    def __exit__(self, kind, exc, tb):
        self.execute("ROLLBACK" if kind else "COMMIT")

    def close(self):
        self.conn.close()

    def execute(self, sql, params=()):
        # Internal fixed statements only. All values are bound, never interpolated.
        try:
            cur = self.conn.cursor()
            cur.execute(sql.replace("?", "%s"), params or None)
            return cur
        except self.error:
            # Keep the existing sanitized caller error boundary for both adapters.
            raise sqlite3.OperationalError("monitor query failed") from None
