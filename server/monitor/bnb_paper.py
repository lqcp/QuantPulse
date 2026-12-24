"""Read confirmed demo fills and settled BNB funding for the paper hedge.

Call only inside the paper worker's session lock. Pass events(state) directly
to bnb_session.tick and commit its returned state and cursor as a single record.
The first tick opens the simulated position and sets its start time. Subsequent
ticks match the demo's actual fill commission, modeled with the 10% BNB credit.
The source ledger is never changed. No live account API or secret is used.
"""
from contextlib import closing
from decimal import Decimal, ROUND_DOWN
import http.client
import json
import time
from urllib.parse import urlencode

UNIT=Decimal('0.00000001')
DISCOUNT=Decimal('0.90')
HOUR=3_600_000
DAY=24*HOUR
MAX_FILLS=2048
MAX_RATES=200
SYMBOL='BNBUSDT'


class PaperDataError(RuntimeError):
    pass


def _require(test):
    if not test:
        raise PaperDataError('BNB_PAPER_DATA_INVALID')


def _decimal(value):
    n=Decimal(str(value))
    _require(n.is_finite() and abs(n)<Decimal('1000000000000'))
    return n


def _fills(start,end):
    # Exactly the socket, role, and table used by storage/book_pg.hpp. A demo
    # fill can be committed before an EXIT journal event (e.g. partial exits).
    import psycopg2
    with closing(psycopg2.connect(host='/run/quantpulse-pg', port=5432,
            dbname='quantpulse',user='qp_demo',connect_timeout=3,sslmode='disable',
            application_name='qp-bnb-paper',
            options='-c search_path=pg_catalog -c statement_timeout=7000 '
                    '-c lock_timeout=2000 -c default_transaction_read_only=on')) as db:
        with db, db.cursor() as cur:
            cur.execute("SELECT session_user=current_user AND current_user='qp_demo' "
                        "AND current_database()='quantpulse' AND "
                        "current_setting('transaction_read_only')='on'")
            _require(cur.fetchone()==(True,))
            cur.execute("""
                SELECT symbol,oid,tid,data FROM qp_demo.fills
                WHERE (data::jsonb->>'time')::bigint BETWEEN %s AND %s
                ORDER BY (data::jsonb->>'time')::bigint,symbol,oid,tid LIMIT %s
            """,(start,end,MAX_FILLS+1))
            return cur.fetchall()


def _rates(start,end):
    params=urlencode(dict(symbol=SYMBOL,startTime=start,endTime=end,limit=MAX_RATES))
    with closing(http.client.HTTPSConnection('fapi.binance.com', timeout=5)) as c:
        c.request('GET','/fapi/v1/fundingRate?'+params)
        r=c.getresponse()
        raw=r.read(256001)
        _require(r.status==200 and len(raw)<=256000)
        return json.loads(raw,parse_float=Decimal)


def _fill_events(rows,start,end):
    _require(isinstance(rows,list) and len(rows)<=MAX_FILLS)
    for symbol,oid,tid,raw in rows:
        r=json.loads(raw,parse_float=Decimal) if isinstance(raw,str) else raw
        _require(isinstance(symbol,str) and 0<len(symbol)<=80 and
                 type(oid) is int and type(tid) is int and oid>0 and tid>=0 and
                 symbol==r['symbol'] and oid==r['orderId'] and tid==r['id'] and
                 type(r['time']) is int and start<=r['time']<=end)
        fee=_decimal(r['commission'])
        if not fee:
            continue
        _require(fee>0)
        # Demo gateway currently records USDT. If it supplies a confirmed
        # BNB commission in the future, apply it exactly once without rebates.
        asset=r['commissionAsset']
        _require(asset in ('USDT','BNB'))
        yield dict(kind='feeUSDT' if asset=='USDT' else 'fee',
                   id='%d-%d'%(oid,tid), symbol=symbol, time=r['time'],
                   amount=format(fee*DISCOUNT if asset=='USDT' else fee,'f'))


def _funding_events(rows,start,end,qty):
    _require(isinstance(rows,list) and len(rows)<MAX_RATES)
    # Funding intervals can change. Use only actually settled records, with
    # the mark price at settlement. A short receives a positive funding rate.
    for r in rows:
        t=r['fundingTime']
        _require(r['symbol']==SYMBOL and type(t) is int and start<=t<=end and
                 r.get('rateType','Regular')=='Regular')
        price=_decimal(r['markPrice'])
        rate=_decimal(r['fundingRate'])
        _require(price>0 and abs(rate)<1)
        cost=(-qty*price*rate).quantize(UNIT,rounding=ROUND_DOWN)
        yield dict(kind='funding',id='fund-%d'%t,time=t,symbol=SYMBOL,
                   amount=format(cost,'f'))


def events(state, *, now=None):
    """Return ordered new events and stage the next cursor on this state.

    Late demo fills replay over one hour and late public settlements over a
    day. Duplicate insertions are idempotent; changed entries fail closed.
    'now' is an optional Unix timestamp in seconds for offline tests.
    """
    if (state.get('mode')!='paper' or state.get('active') is not True
            or state.get('state')!='running' or not state.get('_ledger')):
        return []
    try:
        l=state['_ledger']
        session=state['session']
        _require(l['mode']=='paper' and l['session']==session and l['phase']=='hedged')
        start=l['started']
        end=int((time.time() if now is None else now)*1000)
        cur=state.get('_paperCursor',{})
        _require(type(start) is int and start>0 and cur.get('session',session)==session)
        through=cur.get('through',start)
        settled=cur.get('settled',start)
        qty=_decimal(l['short'])
        _require(qty>0 and start<=settled<=through<=end)
        f0=max(start,through-HOUR)
        r0=max(start+1,settled-DAY)
        new=list(_fill_events(_fills(f0,end),f0,end))
        if r0<=end and (settled==start or end-settled>=30000):
            new.extend(_funding_events(_rates(r0,end),r0,end,qty))
            settled=end
        seen={k:v for k,v in cur.get('seen',{}).items()
              if v[0]>=(r0 if k.startswith('fund:') else f0)}
        result=[]
        for e in sorted(new,key=lambda x:(x['time'],x['symbol'],x['id'])):
            key=('fund:' if e['kind']=='funding' else 'fill:')+e['symbol']+':'+e['id']
            value=[e['time'],e['kind'],e['amount']]
            if key in seen:
                _require(seen[key]==value)
                continue
            seen[key]=value
            result.append(e)
        # Do not advance either cursor if a read failed or its response was
        # inconsistent. The runner's own event IDs guard crash replay too.
        state['_paperCursor']=dict(session=session,through=end,settled=settled,seen=seen)
        return result
    except PaperDataError:
        raise
    except Exception:
        raise PaperDataError('BNB_PAPER_DATA_UNAVAILABLE') from None
