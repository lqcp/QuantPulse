"""Complete an open public projection using the verified, read-only historical seed."""
import hashlib
import json
from pathlib import Path
import struct

HISTORY = Path('/var/lib/half-hour-market/history.db')
PIN = '92222d44742be1a46f3e8586f05ae173ea05530029de5bc5aaba2e995b6092e2'
BEGIN, END, STEP = 1781913600, 1789344000, 1800
WINDOW = 180 * 86400


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def merge(dst, slot, symbols, history=HISTORY):
    """Run in the snapshot writer's transaction, after projecting fresh bars."""
    require(dst.in_transaction and type(slot) is int and slot % STEP == 0 and
            slot - WINDOW >= BEGIN and slot >= END, 'invalid historical boundary')
    require(history.is_absolute() and history.is_file() and not history.is_symlink() and
            not history.parent.is_symlink() and not history.stat().st_mode & 0o022,
            'unsafe historical seed')
    dst.execute('ATTACH DATABASE ? AS seed', (history.as_uri()+'?mode=ro&immutable=1',))
    schema = dst.execute("SELECT type,name FROM seed.sqlite_master ORDER BY name").fetchall()
    require(schema == [('table','bars'), ('table','coverage')], 'unsafe seed schema')
    info = dst.execute('SELECT symbol,first,digest FROM seed.coverage ORDER BY symbol').fetchall()
    known = {s: [first, digest] for s, first, digest in info}
    raw = (json.dumps(known, separators=(',', ':'), sort_keys=True)+'\n').encode()
    require(len(info) == 236 and hashlib.sha256(raw).hexdigest() == PIN,
            'invalid historical manifest')
    require(sorted(symbols) in (sorted(known), ['ZHIPUUSDT']), 'invalid projection scope')
    marker = dst.execute('SELECT symbols FROM main.ready WHERE slot=?', (slot,)).fetchone()
    require(marker and sorted(json.loads(marker[0])) == sorted(known), 'unexpected active symbols')
    for sym in symbols:
        first, digest = known[sym]
        needed = max(first, slot - WINDOW)
        earliest, latest, n, ok = dst.execute(
            "SELECT min(t),max(t),count(*),sum(typeof(t)='integer' AND t%1800=0 AND "
            "typeof(n)='integer' AND n>=0 AND typeof(o) IN ('integer','real') AND o>0 AND o<1e15) "
            "FROM main.bars WHERE symbol=?", (sym,)).fetchone()
        require(type(earliest) is int and needed <= earliest <= slot-STEP and latest == slot-STEP
                and n == ok == (slot-earliest)//STEP, 'incomplete feed history for '+sym)
        if needed >= END:
            require(earliest == needed, 'missing recent history for '+sym)
            continue
        # Never silently bridge a feed truncation or guess a missing first bar.
        require(earliest < END, 'missing history overlap for '+sym)
        h = hashlib.sha256(sym.encode()+b'\0')
        for t, opening, count in dst.execute(
                'SELECT t,o,n FROM seed.bars WHERE symbol=? ORDER BY t', (sym,)):
            h.update(struct.pack('>QdQ', t, opening, count))
        require(h.hexdigest() == digest, 'historical seed changed for '+sym)
        exact = dst.execute(
            'SELECT count(*) FROM seed.bars s JOIN main.bars d ON '
            'd.symbol=s.symbol AND d.t=s.t AND d.o=s.o AND d.n=s.n '
            'WHERE s.symbol=? AND s.t>=? AND s.t<?', (sym, earliest, END)).fetchone()[0]
        require(exact == (END-earliest)//STEP, 'history overlap mismatch for '+sym)
        if earliest > needed:
            copied = dst.execute(
                'INSERT INTO main.bars(symbol,t,o,n) SELECT symbol,t,o,n FROM seed.bars '
                'WHERE symbol=? AND t>=? AND t<? ORDER BY t', (sym, needed, earliest)).rowcount
            require(copied == (earliest-needed)//STEP, 'missing older history for '+sym)
