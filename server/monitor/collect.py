#!/usr/bin/env python3
"""Read-only HalfHourLab snapshot. Run locally, never import a trading module."""
import ast
from contextlib import contextmanager
from contextlib import closing
import json
import math
from pathlib import Path
import re
import shutil
import sqlite3
import pgstore
import strategy_registry as registry
import subprocess
import sys
import time
if __package__=='liveprep':  # Development tree. Deployment uses the adjacent tradebook.
    from mobile.server.tradebook import iter_trades
elif __package__:
    from .tradebook import iter_trades
else:
    from tradebook import iter_trades

APP = Path('/opt/half_hour_lab')
STATE = Path('/var/lib/half-hour-lab')
DEMO = Path('/var/lib/half-hour-demo')
DEMO_RUN = 'paper/baseline/demo-v1'
BASE_RUN = 'paper/baseline/baseline-20261217-v1'
WATCH = ('SOXLUSDT','QQQUSDT','TQQQUSDT','ZHIPUUSDT')
REGIONS = ('US','HK','CN','KR')
NUMBERS = ('nav','entries','exits','stops','fees')
STATUS = {'PAPER_OK','BLOCKED','OFF_SESSION','LATE_SKIP','PAUSED'}
BAR = 1800


def number(x):
    if type(x) in (int,float) and math.isfinite(x):
        return x


def valid(x,pat):
    if isinstance(x,str) and re.fullmatch(pat,x):
        return x


def symbol(x):
    return valid(x,r'[A-Z0-9_]{1,30}USDT')


def mapping(x):
    return x if isinstance(x,dict) else {}


def config(p):
    try:
        if not p.is_symlink() and p.stat().st_size <= 262144:
            return mapping(json.loads(p.read_text('utf8')))
    except (OSError,ValueError):
        pass
    return {}


def ready(p):
    # Inspect the literal flag without importing or evaluating the module.
    try:
        if p.is_symlink() or p.stat().st_size > 262144:
            return None
        for node in ast.parse(p.read_text('utf8')).body:
            if isinstance(node,ast.Assign) and any(isinstance(a,ast.Name) and a.id=='READY' for a in node.targets):
                if isinstance(node.value,ast.Constant) and type(node.value.value) is bool:
                    return node.value.value
    except (OSError,ValueError,SyntaxError):
        pass


def timer(unit='half-hour-lab.timer'):
    try:
        p=subprocess.run(['/usr/bin/systemctl','show',unit,'--property=ActiveState','--value'],
                         capture_output=True,timeout=3,text=True)
        if p.returncode==0 and p.stdout.strip() in ('active','inactive','failed','deactivating','activating'):
            return p.stdout.strip()=='active'
    except (OSError,subprocess.SubprocessError):
        pass


ID=r'[a-z][a-z0-9_]{0,63}'
VERSION=r'[a-zA-Z0-9_.-]{1,100}'
RUN='paper/('+ID+')/('+VERSION+')'


def blank():
    return dict(position=None,wins=None,losses=None,equity=[],trades=[],more=False,
                **dict.fromkeys(NUMBERS))


def strategies(app,selected,enabled):
    out=[]
    labels=config(Path(__file__).with_name('display_names.json'))
    for p in sorted((app/'strategies').glob('*.json')):
        key=valid(p.stem,ID)
        if not key: continue
        cfg=config(p)
        name=valid(cfg.get('name') or labels.get(key),r'[^<>\x00-\x1f]{1,80}')
        v=valid(cfg.get('version'),VERSION)
        ok=ready(p.with_suffix('.py'))
        spans=mapping(cfg.get('sessions'))
        sessions={m:[x for x in spans[m][:48] if valid(x,r'\d\d:(00|30)-\d\d:(00|30)')]
                  for m in REGIONS if isinstance(spans.get(m),list)}
        out.append(dict(id=key,name=(name or '').strip() or key,version=v,ready=ok,active=key==selected,
                        run=f'paper/{key}/{v}' if v else None,archived=False,account=blank(),
                        enabled=key==selected and enabled is True and ok is True and v is not None,
                        sessions=sessions))
    return out


def discover(db,items):
    known={s['run'] for s in items}
    titles={s['id']:s['name'] for s in items}
    runs={r for r, in db.execute("SELECT DISTINCT run FROM ledger WHERE run LIKE 'paper/%/%'")
          if valid(r,RUN)}
    for key, in db.execute("SELECT key FROM meta WHERE key LIKE 'paper/%/%/%'"):
        run,_,tag=key.rpartition('/')
        if tag in ('account','health','last') and valid(run,RUN): runs.add(run)
    for run in sorted(runs-known):
        _,k,v=run.split('/')
        items.append(dict(id=k,name=titles.get(k,k),version=v,run=run,archived=True,
                          ready=False,active=False,enabled=False,sessions={},account=blank()))


def market(db,d,groups):
    rows=db.execute('SELECT symbol,count(*),min(t),max(t) FROM bars GROUP BY symbol ORDER BY symbol').fetchall()
    if any(not symbol(s) for s,_,_,_ in rows):
        raise ValueError('symbol')
    names=[r[0] for r in rows]
    latest=max((r[3] for r in rows),default=None)
    total=sum(r[1] for r in rows)
    by={k:len(set(names).intersection(groups[k])) for k in REGIONS} if groups else {}
    nlatest=sum(hi==latest for _,_,_,hi in rows)
    gaps=sum((hi-lo)!=(n-1)*BAR or lo%BAR!=0 for _,n,lo,hi in rows)
    expectation=set().union(*groups.values()) if groups else None
    quality=('EMPTY' if not rows else 'FUTURE' if latest>=d['slotStart'] else 'GAPS' if gaps
             else 'STALE' if latest<d['slotStart']-BAR else 'PARTIAL'
             if nlatest<len(rows) or expectation!=set(names) else 'CURRENT')
    d['market'].update(symbols=len(rows),bars=total,lastOpen=latest,firstOpen=min((r[2] for r in rows),default=None),
                       byMarket=by,symbolList=names,quality=quality,latestCount=nlatest,gapSymbols=gaps)
    # Price and 24-hour return as of each contract's own most recent closed bar.
    groups_for={s:m for m,names_in_group in groups.items() for s in names_in_group}
    quotes=[]
    for s,_,_,cut in rows:
        cur=db.execute('SELECT c FROM bars WHERE symbol=? AND t=?',(s,cut)).fetchone()
        prev=db.execute('SELECT c FROM bars WHERE symbol=? AND t=?',(s,cut-86400)).fetchone()
        c=number(cur[0]) if cur else None
        pc=number(prev[0]) if prev else None
        change=round(100*(c/pc-1),3) if pc and c and pc>0 else None
        quotes.append([s,groups_for.get(s),c,change,cut])
    d['market']['quotes']=quotes
    for s in WATCH:
        bars=db.execute('SELECT t,o,h,l,c,n FROM bars WHERE symbol=? AND t<? ORDER BY t DESC LIMIT 48',
                        (s,d['slotStart'])).fetchall()
        for t,o,h,l,c,n in reversed(bars):
            if (all(number(i) is not None for i in (t,o,h,l,c,n))
                    and t%BAR==0 and 0<l<=min(o,c)<=max(o,c)<=h and n>=0):
                d['candles'][s].append([t,o,h,l,c,n])
            else:
                d['market']['quality']='INVALID'


def meta(db,key):
    row=db.execute('SELECT val FROM meta WHERE key=?',(key,)).fetchone()
    return mapping(json.loads(row[0])) if row else {}


def holding(a):
    h=mapping(a.get('holding'))
    sym=symbol(h.get('symbol'))
    keys=('side','t','opening','notional','entryT','entryPrice','entryNav','entryFee')
    if sym and number(h.get('side')) in (1,-1):
        return dict(symbol=sym,**{k:number(h.get(k)) for k in keys})


@contextmanager
def readonly(state,stopped,filename='paper.db'):
    if pgstore.PG:
        with pgstore.readonly(pgstore.route(state,filename)) as db:
            yield db
        return
    path=Path(state)/filename
    if not path.is_file() or path.is_symlink():
        raise sqlite3.OperationalError('database unavailable')
    uri=path.absolute().as_uri()+'?mode=ro'
    def dirty():
        return any(Path(str(path)+s).exists() and Path(str(path)+s).stat().st_size>0
                   for s in ('-wal','-journal'))
    def signature():
        st=path.stat()
        return st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns
    # A fully checkpointed WAL database may have no sidecars. A read-only
    # systemd mount cannot recreate them. Discard this read if a writer starts.
    checkpointed=False
    if filename=='market.db':
        with path.open('rb') as f:
            checkpointed=f.read(20)[18:20]==b'\x02\x02'
    initial=signature() if checkpointed else None
    quiet=(stopped or checkpointed) and not dirty()
    if quiet:
        uri+='&immutable=1'
    elif checkpointed and not Path(str(path)+'-shm').is_file():
        raise sqlite3.OperationalError('WAL index unavailable')
    with closing(sqlite3.connect(uri,uri=True,timeout=2)) as db:
        db.execute('PRAGMA query_only=ON')
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        yield db
        if checkpointed and quiet and (dirty() or signature()!=initial):
            raise sqlite3.OperationalError('market changed while reading')


def demo_path(state,demo):
    if demo is not None: return Path(demo)
    return DEMO if Path(state)==STATE else Path(state).parent/'half-hour-demo'


def present(path):
    """A broken link or an unreadable file is a fault, not proof of absence."""
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False
    except OSError:
        return True


def demo_view(db):
    row=db.execute('SELECT data FROM public_view WHERE id=1').fetchone()
    if not row or len(row[0])>262144: raise ValueError('demo view unavailable')
    obj=mapping(json.loads(row[0]))
    if obj.get('run')!=DEMO_RUN or not isinstance(obj.get('account'),dict):
        raise ValueError('demo run mismatch')
    return obj


def demo_page(db,before,limit):
    # A page never scans other strategies or queries private exchange state.
    rows=db.execute('SELECT opened,data FROM trades WHERE opened<? ORDER BY opened DESC LIMIT ?',
                    (before or 10**12,limit+1)).fetchall()
    trades=[]
    for opened,raw in rows[:limit]:
        if not 0<opened<10**12 or len(raw)>16384: raise ValueError('invalid trade')
        t=mapping(json.loads(raw))
        if t.get('opened',opened)!=opened: raise ValueError('trade key mismatch')
        # Only APK fields are public, even if the upstream projection changes.
        tid=valid(t.get('id'),r'[A-Za-z0-9_.:-]{1,128}')
        if type(t.get('id')) is int: tid=str(t['id'])
        item=dict(id=tid or str(opened),opened=opened,symbol=symbol(t.get('symbol')),
                  reason=valid(t.get('reason'),r'[A-Za-z0-9_-]{1,48}'))
        for k in ('side','closed','entry','exit','qty','exitQty','notional','exitNotional',
                  'entryFee','exitFee','net','gross','returnPct','navBefore','navAfter',
                  'holds','firstHold','lastHold'):
            if k in t: item[k]=number(t[k])
        trades.append(item)
    return dict(run=DEMO_RUN,trades=trades,more=len(rows)>limit)


def show_demo(d,folder):
    active=timer('half-hour-demo.service')
    marker=present(folder/'PAUSE')
    items=d['strategies']
    # Never merge local paper results or old open positions into the Demo account.
    items[:]=[s for s in items if s.get('run')!=DEMO_RUN]
    sessions={}
    for s in items:
        s.update(active=False,enabled=False)
        if s.get('run')==BASE_RUN:
            sessions=s.get('sessions',{})
            s.update(archived=True,ready=False)
    a=blank()
    demo=dict(id='baseline',name='基准策略 · 币安模拟盘',version='demo-v1',run=DEMO_RUN,
              archived=False,ready=True,active=True,enabled=False,sessions=sessions,account=a)
    items.insert(0,demo)
    if d.get('error')=='CONFIG_UNAVAILABLE': d['error']=None
    d.update(mode='paper',activeStrategy='baseline',events=[],timerActive=active,
             pauseFile=marker,paused=marker,enabled=False,statusAt=None,status='UNKNOWN')
    try:
        with readonly(folder,False,'view.db') as db:
            obj=demo_view(db)
            page=demo_page(db,0,6)
        ac=obj['account']
        a.update({k:number(ac.get(k)) for k in NUMBERS+('wins','losses')})
        a['position']=holding({'holding':ac.get('position')})
        eq=ac.get('equity')
        if isinstance(eq,list):
            a['equity']=[p for p in eq[-96:] if isinstance(p,list) and len(p)==2
                         and all(number(v) is not None for v in p)]
        a.update(trades=page['trades'],more=page['more'])
        health=obj.get('status')
        stamp=number(obj.get('statusAt'))
        d['statusAt']=stamp
        d['paused']=marker or health=='PAUSED'
        if d['paused']: d['status']='PAUSED'
        elif active is False: d['status']='INACTIVE'
        elif health=='BLOCKED': d['status']='BLOCKED'
        elif active is None or health not in STATUS|{'NO_DATA','STALE','UNKNOWN','INACTIVE'}:
            d['status']='UNKNOWN'
        elif stamp is None: d['status']='NO_DATA'
        elif stamp>d['asOf']+60 or d['asOf']-stamp>2100: d['status']='STALE'
        else: d['status']=health
        d['enabled']=demo['enabled']=active is True and not d['paused']
    except (sqlite3.Error,OSError,ValueError,TypeError,OverflowError,RecursionError):
        if marker: d['status']='PAUSED'
        d['error']=d.get('error') or 'DEMO_UNAVAILABLE'
        a['error']='DEMO_UNAVAILABLE'
    package = registry.registration(registry.POOL, "demo")
    observer = registry.observer_status(folder, "demo", d["asOf"]) if active else {}
    if package is None:
        demo.update(ready=False, enabled=False, name="模拟盘 · 未加载")
        d['enabled']=False
    elif package.digest:
        demo.update(package.projection())
        demo.update(name=package.name, sessions={}, historyScope="route",
                    entryAuthorized=False, strategyState="UNKNOWN")
        if active and not observer:
            try:
                run=registry.metadata(folder/'RUN.json',2048)
                health=registry.metadata(folder/'health.json',65536)
                flags=registry.confirmed_runtime(package,run,health,"demo",d["asOf"])
                if not flags or registry.metadata(folder/'RUN.json',2048)!=run:
                    raise ValueError("unconfirmed demo")
                demo.update(flags)
                demo["entryAuthorized"]=demo["entryAuthorized"] and demo["enabled"]
            except (OSError,ValueError,RecursionError):
                demo.update(enabled=False, strategyState="UNKNOWN")
                d.update(enabled=False,status="UNKNOWN")
    if observer:
        demo.update(observer, enabled=False)
        d.update(enabled=False, status="UNKNOWN")
    for k in NUMBERS+('wins','losses','position','equity'): d[k]=a[k]


def history(run,before,limit=25,state=STATE,demo=None):
    """A keyset page. Each ledger has at most one entry per UTC second."""
    if not valid(run,RUN): raise ValueError('invalid run')
    if before is None or before=='': before=0
    if not re.fullmatch('[0-9]{1,12}',str(before)) or not re.fullmatch('[0-9]{1,3}',str(limit)):
        raise ValueError('invalid page')
    before=int(before)
    limit=min(25,int(limit))
    if not limit: raise ValueError('invalid limit')
    folder=demo_path(state,demo)
    if run==DEMO_RUN and (pgstore.PG or present(folder/'view.db')):
        with readonly(folder,False,'view.db') as db:
            demo_view(db)
            return demo_page(db,before,limit)
    page=dict(run=run,trades=[],more=False)
    with readonly(state,(Path(state)/'PAUSE').exists()) as db:
        with closing(iter_trades(db,run)) as trades:
            for row in trades:
                if before and row['opened']>=before: continue
                if len(page['trades'])==limit:
                    page['more']=True
                    break
                page['trades'].append(row)
    return page


def snapshot(db,run,events=None):
    a=meta(db,run+'/account')
    out=blank()
    prev=None
    # One extra row supplies the outgoing holding at the left edge.
    recent=db.execute('SELECT t,event FROM ledger WHERE run=? ORDER BY t DESC LIMIT 97',
                      (run,)).fetchall()
    for t,raw in reversed(recent):
        e=mapping(json.loads(raw))
        ac=mapping(e.get('account'))
        if not a and t==recent[0][0]: a=ac
        cur=holding(ac)
        nav=number(ac.get('nav'))
        if nav is not None: out['equity'].append([t,nav])
        if events is not None:
            fills={f.get('action'):f for f in (e.get('fills') or []) if isinstance(f,dict)}
            for action in e.get('actions',[]):
                if action not in ('ENTER','HOLD','EXIT','STOP'): continue
                close=action in ('EXIT','STOP')
                f=fills.get(action,{})
                h=(prev if close else cur) or {}
                events.append(dict(t=t,action=action,symbol=h.get('symbol') or symbol(f.get('symbol')),
                                   side=h.get('side') or number(f.get('side')),
                                   price=number(f.get('price')) if close else h.get('opening'),
                                   nav=number(f.get('navAfter')) if 'navAfter' in f else nav))
            prev=cur
    out['equity']=out['equity'][-96:]
    out['position']=holding(a)
    out.update({k:number(a.get(k)) for k in NUMBERS})
    closed=wins=losses=0
    for row in iter_trades(db,run):
        if len(out['trades'])<6: out['trades'].append(row)
        else:
            out['more']=True
            if not a.get('exits') or a['exits']>128: break
        if row['net'] is not None:
            closed+=1
            wins+=row['net']>0
            losses+=row['net']<0
    if closed and closed==out['exits']: out.update(wins=wins,losses=losses)
    return out


def account(db,d,run):
    discover(db,d['strategies'])
    # Legacy summary has no version. Never attribute it to an installed strategy.
    n,t=db.execute("SELECT count(*),max(t) FROM ledger WHERE run='paper'").fetchone()
    try: leg=meta(db,'account')
    except (TypeError,ValueError): leg={}
    d['legacy']=dict(rows=n,lastSlot=t,entries=number(leg.get('entries')),exits=number(leg.get('exits')))
    for row in d['strategies']:
        key=row['run']
        if not key: continue
        try:
            events=[] if key==run else None
            row['account']=acct=snapshot(db,key,events)
            if key!=run: continue
            for field in NUMBERS+('wins','losses','position','equity'):
                d[field]=acct[field]
            d['events']=events[:-33:-1]
            health=meta(db,key+'/health')
            if d['status']=='NO_DATA' and health.get('status') in STATUS:
                d['statusAt']=number(health.get('epoch'))
                d['status']=health['status']
                if d['statusAt'] is not None and d['asOf']-d['statusAt']>2100:
                    d['status']='STALE'
        except (sqlite3.Error,ValueError,TypeError,RecursionError):
            row['account']['error']='LEDGER_UNAVAILABLE'
            d['error']=d['error'] or 'LEDGER_UNAVAILABLE'


def collect(app=APP,state=STATE,demo=None):
    now=int(time.time())
    start=now//BAR*BAR
    folder=demo_path(state,demo)
    use_demo=pgstore.PG or present(folder/'view.db')
    demo_market=pgstore.PG or (use_demo and present(folder/'market.db'))
    cfg=config(app/'config.json')
    mode='paper' if cfg.get('mode')=='paper' else None
    enabled=cfg.get('enabled') if type(cfg.get('enabled')) is bool else None
    selected=valid(cfg.get('strategy'),ID)
    items=strategies(app,selected,enabled)
    item=next((x for x in items if x['active']),{})
    run=item.get('run')
    try:
        state.stat()
        (state/'PAUSE').lstat()
        marker=True
    except FileNotFoundError:
        marker=False if state.is_dir() else None
    except OSError:
        marker=None
    active=timer()
    invalid=not mode or enabled is None or 'strategy' not in cfg or (cfg.get('strategy') is not None and not run)
    paused=(True if marker or enabled is False else None if invalid else True if not selected else marker)
    status=('UNKNOWN' if invalid else 'PAUSED' if paused else 'BLOCKED' if not item.get('ready')
            else 'INACTIVE' if active is False else 'NO_DATA')
    raw=mapping(config(app/'universe.json').get('groups'))
    groups={k:raw[k] for k in REGIONS} if all(isinstance(raw.get(k),list) and all(symbol(s) for s in raw[k]) for k in REGIONS) else {}
    d=dict(asOf=now,timezone='Asia/Shanghai',slotStart=start,slotEnd=start+BAR,mode=mode,
           paused=paused,pauseFile=marker,enabled=enabled,timerActive=active,activeStrategy=selected,
           strategies=items,historyEnabled=True,status=status,statusAt=None,error='CONFIG_UNAVAILABLE' if invalid else None,
           position=None,wins=None,losses=None,events=[],equity=[],legacy=None,disk=None,
           market=dict(symbols=None,bars=None,lastOpen=None,firstOpen=None,latestCount=None,
                       gapSymbols=None,expected=sum(map(len,groups.values())) if groups else None,
                       byMarket={},symbolList=[],quality='UNAVAILABLE'),
           candles={k:[] for k in WATCH},**dict.fromkeys(NUMBERS))
    try:
        disk=shutil.disk_usage(folder if demo_market else state)
        d['disk']=dict(total=disk.total,free=disk.free,used=disk.used)
    except OSError:
        pass
    try:
        with readonly(state,paused and active is not True) as db:
            if not demo_market:
                try:
                    market(db,d,groups)
                except (sqlite3.Error,ValueError,TypeError):
                    d['error']='MARKET_UNAVAILABLE'
            try:
                account(db,d,None if use_demo else run)
            except (sqlite3.Error,ValueError,TypeError):
                d['error']=d['error'] or 'LEDGER_UNAVAILABLE'
    except (sqlite3.Error,OSError):
        d['error']='LEDGER_UNAVAILABLE' if demo_market else 'DB_UNAVAILABLE'
    if demo_market:
        view=dict(slotStart=start,market=d['market'].copy(),candles={k:[] for k in WATCH})
        try:
            with readonly(folder,False,'market.db') as db:
                market(db,view,groups)
            d.update(market=view['market'],candles=view['candles'])
        except (sqlite3.Error,OSError,ValueError,TypeError,OverflowError):
            d['error']='MARKET_UNAVAILABLE'
    if use_demo:
        show_demo(d,folder)
    return d


def encode(d):
    def compact():
        return json.dumps(d,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode('utf8')
    data=compact()
    if len(data)<=44999: return data
    if 'strategies' not in d: raise ValueError('size')
    # Preserve every run and page cursor. Discard redundant summaries first.
    d.update(truncated=True,events=[],equity=[])
    d['market']['symbolList']=[]
    items=d['strategies']
    for row in items: row['sessions']={}
    for n in (96,48,16,0):
        if n!=96:
            for row in items:
                acct=row['account']
                acct['equity']=acct['equity'][-n:] if n else []
        data=compact()
        if len(data)<=44999: return data
    for n in (3,1,0):
        for row in items:
            acct=row['account']
            if len(acct['trades'])>n:
                acct['more']=True
                del acct['trades'][n:]
        data=compact()
        if len(data)<=44999: return data
    for n in (24,0):
        for k in d['candles']:
            d['candles'][k]=d['candles'][k][-n:] if n else []
        data=compact()
        if len(data)<=44999: return data
    d['market']['quotes']=[]
    data=compact()
    if len(data)<=44999: return data
    for row in items:
        if row['archived']:
            acct=row['account']
            row['account']={k:acct[k] for k in ('more','nav','exits','fees')}
            for k in ('sessions','ready','active','enabled'): row.pop(k,None)
    data=compact()
    if len(data)>44999: raise ValueError('strategy catalog exceeds limit')
    return data


if __name__=='__main__':
    try:
        payload=encode(collect())
    except Exception:
        payload=encode(dict(asOf=int(time.time()),status='UNKNOWN',error='SNAPSHOT_UNAVAILABLE'))
    sys.stdout.buffer.write(payload+b'\n')
