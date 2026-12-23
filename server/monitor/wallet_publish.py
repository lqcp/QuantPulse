"""Only the owner projection may receive wallet amounts. Never print or transmit keys or trade IDs."""
import http.client
import json
import os
import sqlite3
import pgstore
import ssl
import stat
import sys
import time
from contextlib import closing, contextmanager
from pathlib import Path
from decimal import Decimal
import wallet

HOST='offline.execute-api.ap-southeast-2.amazonaws.com'
RUN={'paper':'paper/baseline/demo-v1','live':'live/baseline/ZHIPUUSDT'}
STATE={'paper':Path('/var/lib/half-hour-demo'),'live':Path('/var/lib/half-hour-live')}
TOKEN={'paper':Path('/etc/half-hour-mobile/uplink'),'live':Path('/etc/half-hour-control/report-token')}

@contextmanager
def checked(path,limit):
    if pgstore.PG:
        with pgstore.readonly(pgstore.route(path.parent,path.name)) as db:
            yield db
        return
    meta=path.lstat()
    if not stat.S_ISREG(meta.st_mode) or not 0<meta.st_size<=limit:
        raise ValueError('unexpected database')
    db=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=1)
    with closing(db):
        db.executescript('PRAGMA trusted_schema=OFF; PRAGMA query_only=ON; BEGIN;')
        yield db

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
    with checked(folder/'ledger.db',1<<31) as ledger:
        raw=ledger.execute("SELECT data FROM state WHERE id=1 AND length(data)<=262144").fetchone()[0]
        initial=json.loads(raw,parse_float=Decimal).get("initial")
        scale=Decimal(str(initial or 0))
    if not scale.is_finite() or scale<=0: return None
    points=[]
    n=0
    total=Decimal(0)
    with checked(folder/'view.db',1<<30) as db:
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

def post(mode,row):
    if not row or row.get('mode')!=mode or row.get('stale') is not False or not -10<=time.time()-row['asOf']<=180:
        return False
    token=TOKEN[mode].read_text('ascii').strip()
    body=json.dumps(row,allow_nan=False,separators=(',',':')).encode()
    with closing(http.client.HTTPSConnection(HOST,timeout=8,context=ssl.create_default_context())) as c:
        c.request('PUT','/v1/view?env='+mode+'&wallet=1',body,headers={'Content-Type':'application/json','Authorization':'Bearer '+token})
        res=c.getresponse()
        if res.status!=200:return False
        return json.loads(res.read(250)).get('ok') is True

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

if __name__=='__main__':
    os.umask(0o077)
    fail=False
    for mode in ('paper','live'):
        if mode=='live' and not Path('/etc/half-hour-live/credentials').is_file():continue
        try:
            if update(mode):continue
        except Exception:
            pass
        print(mode,'wallet unavailable',flush=True)
        fail=True
    sys.exit(int(fail))
