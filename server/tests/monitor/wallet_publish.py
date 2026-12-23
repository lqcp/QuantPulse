"""Offline projection fixture from 1.0.13. Replace both external calls with test doubles."""
from contextlib import closing
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import json
import os
import sqlite3
import stat


def offline(*args, **kwargs):
    raise AssertionError("wallet I/O is forbidden in fixtures")


wallet = SimpleNamespace(collect=offline)
post = offline
STATE = {}
RUN={'paper':'paper/baseline/demo-v1','live':'live/baseline/ZHIPUUSDT'}
def checked(path,limit):
    meta=path.lstat()
    if not stat.S_ISREG(meta.st_mode) or not 0<meta.st_size<=limit:
        raise ValueError('unexpected database')
    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)
    db.executescript('PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN;')
    return db

def can_project(mode):
    # The existing gateway accepts strategy details only for the historical
    # ZHIPUUSDT ID. In rotation mode publish just the owner's wallet. Do not
    # substitute the other engine's private ledger or tag a rotation as Zhipu.
    if mode != "live":
        return mode == "paper"
    root=STATE[mode]
    rotation=root/"rotation"
    if root.is_symlink():
        return False
    try:
        meta=rotation.lstat()
    except FileNotFoundError:
        return True  # single-engine legacy installation
    if not stat.S_ISDIR(meta.st_mode):
        return False
    try:
        (rotation/"RUN.json").lstat()
        return False
    except FileNotFoundError:
        pass
    try:
        return stat.S_ISREG((root/"RUN.json").lstat().st_mode)
    except FileNotFoundError:
        return False


def projection(mode,asof):
    if not can_project(mode):return None
    # The C++ ledger stores entry/exit commission in each trade's net.
    # Use the fixed initial scale, never wallet changes or a new deposit as profit.
    folder=STATE[mode]
    with closing(checked(folder/'ledger.db',1<<31)) as ledger:
        initial=ledger.execute("SELECT json_extract(data,'$.initial') FROM state WHERE id=1").fetchone()[0]
        scale=Decimal(str(initial or 0))
    if not scale.is_finite() or scale<=0: return None
    points=[]
    n=0
    total=Decimal(0)
    with closing(checked(folder/'view.db',1<<30)) as db:
        public=json.loads(db.execute('SELECT data FROM public_view WHERE id=1').fetchone()[0])
        if public['run']!=RUN[mode]:raise ValueError('wrong run')
        for opened,raw in db.execute('SELECT opened,data FROM trades ORDER BY opened'):
            if len(raw)>16384:raise ValueError('bad row')
            t=json.loads(raw,parse_float=Decimal)
            if mode=="live" and t.get("symbol")!="ZHIPUUSDT":raise ValueError("wrong symbol")
            if t.get('closed') is None or t.get('reason')=='HANDOVER':continue
            when=t['closed']
            if type(when) is not int or not 0<opened<=when or t['opened']!=opened:
                raise ValueError('invalid record')
            if when>asof:continue
            net=Decimal(str(t['net']))*scale
            if not net.is_finite():raise ValueError('invalid net')
            total+=net
            value=float(round(total,8))
            n+=1
            if points and when<points[-1][0]:raise ValueError('non-monotonic')
            if points and when==points[-1][0]:points[-1][1]=value
            else:points.append([when,value])
    if len(points)>50:points=[points[k*(len(points)-1)//49] for k in range(50)]
    return dict(run=RUN[mode],count=n,net=float(round(total,8)),curve=points)

def update(mode):
    row=wallet.collect(mode)
    if not row or row.get('stale'):return False
    try:strategy=projection(mode,row['asOf'])
    except Exception:strategy=None
    # This field is optional. A null value would be rejected by the gateway.
    row.pop('strategy',None)
    try:
        if strategy is not None and can_project(mode):row['strategy']=strategy
    except OSError:pass
    if not post(mode,row):return False
    print(mode,'wallet refreshed','strategy projected' if strategy else 'without settled summary',flush=True)
    return True
