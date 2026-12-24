"""Read-only venue doubles: do not use a database, network or credentials."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

HERE=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(HERE/'monitor'),str(HERE)]
import bnb_paper as feed
from execution import bnb_session as runner
from strategy.bnb_fee_hedge import runner as policy
from strategy.bnb_fee_hedge.hedge import Market

T=1798052287
M=Market(*map(D,("452.8","453.09877893","452.71310575",".01",".01","5","2000",
               ".01",".000022","2100","1000000")),T)


def fill(fee='.04',asset='USDT',symbol='ABCUSDT',oid=42,tid=123,t=T+3):
    doc=dict(time=t*1000,symbol=symbol,orderId=oid,id=tid,
             commission=fee,commissionAsset=asset)
    return symbol,oid,tid,json.dumps(doc)


def rate(x='0.0001',t=T+1,price='450'):
    return dict(symbol='BNBUSDT',fundingRate=x,fundingTime=t*1000,markPrice=price)


class FeedTest(unittest.TestCase):
    def setUp(self):
        self.state=runner.tick(dict(mode='paper',session='a1'*16,state='pending',
                                    active=True,budget='15.00',rounds=48),now=T,policy=policy,market_provider=lambda: M)
        for name in ('_fills','_rates'):
            p=patch.object(feed,name,return_value=[])
            self.addCleanup(p.stop)
            setattr(self,name,p.start())

    def read(self,now=T+10):
        return feed.events(self.state,now=now)

    def test_only_running_paper(self):
        for fields in (dict(active=False),dict(mode='live'),dict(state='stopped'),
                       dict(state='pending'),dict(_ledger=None)):
            self.assertEqual(feed.events(dict(self.state,**fields)),[])
        self._fills.assert_not_called()
        self._rates.assert_not_called()

    def test_real_commissions_and_rates(self):
        self._fills.return_value=[fill(),fill(),fill('0',tid=456),fill('.00005','BNB',tid=999)]
        self._rates.return_value=[rate(),rate(),rate('-.0002',T+2)]
        out=self.read()
        self.assertEqual([e['kind'] for e in out],['funding','funding','feeUSDT','fee'])
        self.assertEqual([D(e['amount']) for e in out],
                         [D('-.0009'),D('.0018'),D('.036'),D('.00005')])
        new=runner.tick(self.state,events=out,now=T+10,policy=policy,market_provider=lambda: replace(M,asof=T+10))
        self.assertTrue(new['active'])
        self.assertEqual(D(new['funding']),D('.0009'))
        self.assertEqual(D(new['_ledger']['fundingPaid']),D('.0018'))
        self.assertLess(D(new['remaining']),D(self.state['remaining']))
        self.state=json.loads(json.dumps(new))
        self.assertEqual(self.read(T+41),[])
        self._fills.return_value.append(fill('.025',symbol='DEFUSDT',t=T+4))
        self.assertEqual(len(self.read(T+42)),1)
        self._rates.return_value.append(rate(t=T+6))
        self.assertEqual(len(self.read(T+75)),1)

    def test_read_failure_does_not_advance(self):
        self._fills.return_value=[fill()]
        original=deepcopy(self.state)
        self._rates.side_effect=TimeoutError()
        with self.assertRaises(feed.PaperDataError):
            self.read()
        self.assertEqual(original,self.state)
        self._rates.side_effect=None
        self.assertEqual(len(self.read()),1)
        previous=deepcopy(self.state)
        self._fills.return_value=[fill('.08')]
        with self.assertRaises(feed.PaperDataError):
            self.read(T+40)
        self.assertEqual(previous,self.state)

    def test_invalid_rows_refused(self):
        for bad in ([fill('-.1')],[fill('3','BTC')],[fill('NaN')],
                    [fill(t=T-1)],[('OTHER',42,123,fill()[-1])],
                    [fill()]*(feed.MAX_FILLS+1)):
            self._fills.return_value=bad
            with self.assertRaises(feed.PaperDataError):
                self.read()
        self._fills.return_value=[]
        for bad in ([rate(price='0')],[rate(t=T)],[rate('NaN')],[rate()]*feed.MAX_RATES):
            self._rates.return_value=bad
            with self.assertRaises(feed.PaperDataError):
                self.read()
        self.assertNotIn('_paperCursor',self.state)

    def test_cursor_and_scheduled_reads(self):
        self.read()
        self._fills.assert_called_once_with(T*1000,(T+10)*1000)
        self._rates.assert_called_once_with(T*1000+1,(T+10)*1000)
        self.read(T+22)
        self._rates.assert_called_once()
        self.read(T+100000)
        self.read(T+100060)
        self._fills.assert_called_with((T+100000)*1000-feed.HOUR,(T+100060)*1000)
        self._rates.assert_called_with((T+100000)*1000-feed.DAY,(T+100060)*1000)


class AdapterTest(unittest.TestCase):
    def test_pg_peer_read_only(self):
        db=MagicMock()
        cur=db.cursor.return_value.__enter__.return_value
        cur.fetchone.return_value=(True,)
        cur.fetchall.return_value=[fill()]
        pg=SimpleNamespace(connect=MagicMock(return_value=db))
        with patch.dict(sys.modules,{'psycopg2':pg}):
            self.assertEqual(feed._fills(25,55),[fill()])
        opts=pg.connect.call_args.kwargs
        self.assertEqual(opts['user'],'qp_demo')
        self.assertEqual(opts['host'],'/run/quantpulse-pg')
        self.assertIn('default_transaction_read_only=on',opts['options'])
        sql,args=cur.execute.call_args.args
        self.assertIn('FROM qp_demo.fills',sql)
        self.assertEqual(args,(25,55,feed.MAX_FILLS+1))
        db.close.assert_called_once()

    def test_public_settlements_only(self):
        with patch.object(feed.http.client,'HTTPSConnection') as ctor:
            conn=ctor.return_value
            conn.getresponse.return_value.status=200
            conn.getresponse.return_value.read.return_value=json.dumps([rate()]).encode()
            self.assertEqual(feed._rates(1,2),[rate()])
            ctor.assert_called_once_with('fapi.binance.com',timeout=5)
            conn.request.assert_called_once_with('GET',
                '/fapi/v1/fundingRate?symbol=BNBUSDT&startTime=1&endTime=2&limit=200')
            conn.close.assert_called_once()


if __name__=='__main__':
    unittest.main()
