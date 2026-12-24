"""Offline state-machine and exchange-contract tests. All balances are fixtures."""
from copy import deepcopy
from dataclasses import replace
from decimal import Decimal as D
from pathlib import Path
import sys
import json
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from execution import bnb_session as session, bnb_exchange as exchange
from market import bnb_public
from strategy.bnb_fee_hedge import runner as policy
from strategy.bnb_fee_hedge.hedge import Market, UNIT, money

T=1798052287
M=Market(*map(D,("452.8","453.09877893","452.71310575",".01",".01","5","2000",
               ".01",".000022","2100","1000000")),T)


def command(mode='live',budget='15.00'):
    return dict(state='pending',active=True,session='a1'*16,mode=mode,budget=budget,rounds=48)


def event(tid,amount,kind='fee',when=T,symbol='OTHERUSDT'):
    return dict(id=str(tid),symbol=symbol,kind=kind,time=when*1000,amount=amount)


class SimBroker:
    dedicated=True

    def __init__(self):
        self.wallet=dict(account='test',bnb=D(0),short=D(0),wallet=D(0),
                         liquidation=D(540),available=D(100),limit=D(10000))
        self.posts=[]
        self.rows=[]
        self.quotes={}
        self.marks=[]
        self.status='SUCCESS'
        self.quotePrice=M.ask
        self.break_after=''
        self.receipt=None
        self.margin_receipt=True

    def snapshot(self):
        return deepcopy(self.wallet)

    def income(self,start,end):
        return [e for e in self.rows if start<=e['time']<=end]

    def fee(self,n,amt):
        self.rows.append(event(n,amt,when=T+1))
        self.wallet['bnb']-=D(amt)

    def quote(self,quantity):
        i=str(1+len(self.quotes))
        r=dict(quoteId=i,fromAmount=format(money(self.quotePrice*quantity,UNIT),'f'),
               toAmount=format(quantity,'f'),validTimestamp=(T+1000)*1000)
        self.quotes[i]=r
        return r

    def _post(self,kind):
        # Verify that a full write-ahead record exists before every side effect.
        assert self.marks[-1]['_ledger']['pending']['kind']==kind
        assert self.marks[-1]['active']
        self.posts.append(kind)
        if self.break_after==kind:
            raise TimeoutError()

    def accept(self,qid):
        q=self.quotes[qid]
        kind='buy' if not self.posts else 'refill'
        if self.status!='FAIL':
            self.wallet['bnb']+=D(q['toAmount'])
            self.wallet['available']-=D(q['fromAmount'])
        self._post(kind)

    def conversion(self,qid):
        return dict(self.quotes[qid],orderStatus=self.status,fromAsset='USDT',toAsset='BNB')

    def short(self,cid,qty):
        self.wallet.update(short=qty, wallet=D('1.8124'))
        self.wallet['available']-=D('1.8124')
        self.receipt=dict(symbol='BNBUSDT',side='SELL',positionSide='SHORT',clientOrderId=cid,
                          status='FILLED',executedQty=format(qty,'f'),avgPrice='453.1')
        self._post('short')
        return self.receipt

    def order(self,cid):
        assert self.receipt['clientOrderId']==cid
        return self.receipt

    def add_margin(self,amt):
        self.wallet['wallet']+=amt
        self.wallet['available']-=amt
        self.wallet['liquidation']+=amt/(D('1.005')*self.wallet['short'])
        self._post('margin')
        return dict(amount=format(amt,'f'),code=200 if self.margin_receipt else 500,type=1)


class TickTests(unittest.TestCase):
    def setUp(self):
        self.b=SimBroker()

    def run_tick(self,s=None,now=T,**kwargs):
        s=s or command()
        original=deepcopy(s)
        result=session.tick(s,self.b,self.b.marks.append,policy=policy,now=now,
                            market_provider=lambda: replace(M,asof=now),**kwargs)
        self.assertEqual(original,s)
        self.assertEqual(json.loads(json.dumps(result)),result)
        if result['active']:
            self.assertEqual(self.b.marks[-1],result)
        return result

    def test_market_provider_runs_only_after_account_checks(self):
        provider = Mock(side_effect=TimeoutError('private upstream details'))
        def tick(state):
            return session.tick(state, self.b, self.b.marks.append, now=T,
                                policy=policy, market_provider=provider)
        tick(dict(command(), active=False))
        self.b.dedicated = False
        self.assertEqual(tick(command())['reasonCode'], 'BNB_ISOLATION_REQUIRED')
        provider.assert_not_called()
        self.b.dedicated = True
        r = tick(command())
        provider.assert_called_once_with()
        self.assertEqual((r['state'], r['reasonCode']), ('paused', 'UNAVAILABLE'))
        self.assertNotIn('private upstream details', json.dumps(r))
        self.assertEqual(self.b.marks[-1], r)
        self.assertFalse(self.b.posts)

    def test_failed_market_fetch_preserves_outstanding_intent(self):
        self.b.status = 'PROCESS'
        r = self.run_tick()
        self.assertEqual(r['reasonCode'], 'WAIT_CONVERT')
        end = session.tick(r, self.b, self.b.marks.append, now=T+1, policy=policy,
                           market_provider=Mock(side_effect=TimeoutError))
        self.assertEqual((end['state'], end['reasonCode']), ('paused', 'AMBIGUOUS'))
        self.assertEqual(end['_ledger']['pending'], r['_ledger']['pending'])
        self.assertEqual(self.b.posts, ['buy'])
        self.assertEqual(self.b.marks[-1], end)

    def test_injected_policy_and_stale_market(self):
        alternative = Mock(wraps=policy, Opening=policy.Opening)
        result = session.tick(command('paper'), now=T+31, policy=alternative,
                              market_provider=lambda: M)
        self.assertEqual(result['reasonCode'], 'UNAVAILABLE')
        alternative.opening.assert_not_called()
        result = session.tick(command('paper'), now=T, policy=alternative,
                              market_provider=lambda: M)
        self.assertTrue(result['active'])
        alternative.opening.assert_called_once_with('15.00', M, 48)

    def test_pure_policy_uses_only_public_inputs(self):
        with patch('urllib.request.urlopen', side_effect=AssertionError('unexpected I/O')):
            proposal = policy.opening('15.00', M, 48)
            self.assertEqual(proposal.quantity, D('.02'))
            self.assertEqual(policy.refill(proposal.quantity, D('.0198')), D('.0002'))
            self.assertEqual(policy.refill(proposal.quantity, D('.02')), D(0))
            self.assertIsNone(policy.margin_target(D(100), D(120)))
            self.assertEqual(policy.margin_target(D(100), D('119.99')), D(150))
        self.assertFalse(self.b.posts)

    def test_policy_never_receives_account_or_execution_handles(self):
        with patch.object(policy, 'opening', wraps=policy.opening) as opening, \
             patch.object(policy, 'margin_target', wraps=policy.margin_target) as margin, \
             patch.object(policy, 'refill', wraps=policy.refill) as refill:
            r = self.run_tick()
            self.b.fee(1, '.0001')
            end = self.run_tick(r, T+1)
            self.assertTrue(end['active'])
            opening.assert_called_once_with('15.00', M, 48)
            margin.assert_called_once_with(M.mark, self.b.wallet['liquidation'])
            refill.assert_called_once_with(D('.02'), D('.0199'))

    def test_host_rechecks_quantity_lot_and_budget(self):
        proposal = policy.opening('15.00', M, 48)
        for mode in ('live', 'paper'):
            for quantity, reason in ((D('NaN'), 'INVALID_TARGET'),
                                     (D('-.01'), 'INVALID_TARGET'),
                                     (D('.025'), 'NOTIONAL_LIMIT'),
                                     (D('.03'), 'CASH_LIMIT')):
                with self.subTest(mode=mode, quantity=quantity), \
                     patch.object(policy, 'opening', return_value=replace(proposal, quantity=quantity)):
                    r = self.run_tick(command(mode))
                    self.assertFalse(r['active'])
                    self.assertEqual(r['reasonCode'], reason)
                    self.assertNotIn('_ledger', r)
        self.assertFalse(self.b.posts)
        self.assertFalse(self.b.quotes)

    def test_host_rejects_excess_refill_before_quote(self):
        r = self.run_tick()
        self.b.fee(1, '.0001')
        with patch.object(policy, 'refill', return_value=D('.01')):
            end = self.run_tick(r, T+1)
        self.assertFalse(end['active'])
        self.assertEqual(end['reasonCode'], 'INVALID_TARGET')
        self.assertEqual(self.b.posts, ['buy', 'short', 'margin'])
        self.assertEqual(len(self.b.quotes), 1)

    def test_host_rejects_unsafe_margin_target(self):
        r = self.run_tick()
        for liquidation, goal in (('530', '700'), ('530', '510'), ('590', '650')):
            self.b.wallet['liquidation'] = D(liquidation)
            with self.subTest(liquidation=liquidation, goal=goal), \
                 patch.object(policy, 'margin_target', return_value=D(goal)):
                end = self.run_tick(r, T+1)
                self.assertFalse(end['active'])
                self.assertEqual(end['reasonCode'], 'INVALID_TARGET')
        self.assertEqual(self.b.posts, ['buy', 'short', 'margin'])

    def test_no_implicit_start_or_unconfirmed_funds(self):
        for update in (dict(state='stopped'),dict(state='paused'),dict(active=False),
                       dict(state='running'),dict(session='bad'),dict(mode='unexpected')):
            self.run_tick(dict(command(),**update))
        self.assertFalse(self.b.marks and self.b.marks[-1]['active'])
        self.assertFalse(self.b.posts)
        self.assertEqual(session.tick(command(),self.b,policy=policy,now=T,market_provider=lambda: M)['reasonCode'],
                         'CHECKPOINT_REQUIRED')
        self.b.dedicated=False
        self.assertEqual(self.run_tick()['reasonCode'],'BNB_ISOLATION_REQUIRED')
        self.assertFalse(self.b.posts)

    def test_insufficient_or_conflicting(self):
        for field,value,code in (('short',1,'EXISTING_BNB'),('bnb',D('.01'),'EXISTING_BNB'),
                                  ('available',D('14.99'),'INSUFFICIENT_AVAILABLE'),
                                  ('limit',D('8'),'NOTIONAL_LIMIT')):
            self.b=SimBroker()
            self.b.wallet[field]=value
            self.assertEqual(self.run_tick()['reasonCode'],code)
            self.assertFalse(self.b.posts)
        self.b=SimBroker()
        self.assertEqual(self.run_tick(command(budget='10'))['reasonCode'],'MINIMUM')

    def test_open_restart_stop_no_retrade(self):
        r=self.run_tick()
        self.assertEqual((r['state'],r['reasonCode']),('running',''))
        self.assertEqual(self.b.posts,['buy','short','margin'])
        self.assertEqual(D(r['quantity']),D('.02'))
        self.assertEqual(D(r['short']),D(r['bnb']))
        self.assertEqual(D(r['margin']),D('2.72'))
        self.assertEqual(D(r['remaining']),D('15')-D('.02')*M.ask-D('2.72')-D('.01'))
        r=self.run_tick(json.loads(json.dumps(r)),T+1)
        self.assertTrue(r['active'])
        r=self.run_tick(dict(r,state='stopped',active=False),T+2)
        self.assertFalse(r['active'])
        self.assertEqual(D(r['short']),D('.02'))
        self.assertEqual(len(self.b.posts),3)

    def test_refill_as_soon_as_possible(self):
        r=self.run_tick()
        self.b.fee(1,'.00001')
        r=self.run_tick(r,T+1)
        self.assertEqual(r['reasonCode'],'BELOW_CONVERT_MIN')
        self.b.fee(2,'.00002')
        self.b.rows.append(event('n1','0.01','funding',T+1,'BNBUSDT'))
        self.b.rows.append(event('n2','-0.02','funding',T+1,'BNBUSDT'))
        start=D(r['remaining'])
        r=self.run_tick(r,T+2)
        self.assertEqual(D(r['feesBNB']),D('.00003'))
        self.assertEqual(D(r['funding']),D('-.01'))
        self.assertEqual(D(r['remaining']),start-D('.01')-D('.00003')*M.ask)
        self.assertEqual(D(r['bnb']),D('.02'))
        self.assertEqual(self.b.posts[-1],'refill')
        r2=self.run_tick(r,T+3)
        self.assertEqual(r['remaining'],r2['remaining'])
        self.assertEqual(len(self.b.posts),4)

    def test_no_unconfirmed_spending(self):
        self.b.status='PROCESS'
        r=self.run_tick()
        self.assertEqual(r['reasonCode'],'WAIT_CONVERT')
        for t in range(1,4):
            r=self.run_tick(r,T+t)
        self.assertEqual(self.b.posts,['buy'])
        self.b.status='SUCCESS'
        r=self.run_tick(r,T+4)
        self.assertEqual(self.b.posts,['buy','short','margin'])
        self.assertTrue(r['active'])

    def test_ambiguous_receipts_never_retry(self):
        for kind in ('buy','short','margin'):
            self.b=SimBroker()
            self.b.break_after=kind
            r=self.run_tick()
            self.assertEqual(r['reasonCode'],'AMBIGUOUS')
            self.assertEqual(r['_ledger']['pending']['kind'],kind)
            self.assertFalse(r['active'])
            self.run_tick(r,T+1)
            # Simulate a crash after the request and before its response:
            # resume from the last durable pre-request record.
            previous=deepcopy(self.b.marks[-2])
            self.b.break_after=''
            r=self.run_tick(previous,T+2)
            self.assertEqual(self.b.posts.count(kind),1)
            if kind=='margin':
                self.assertFalse(r['active'])
            else:
                self.assertTrue(r['active'])
                self.assertEqual(self.b.posts,['buy','short','margin'])

    def test_checkpoint_failure(self):
        def fail_when_pending(snapshot):
            self.b.marks.append(snapshot)
            if snapshot['_ledger']['pending']:
                raise OSError('disk full')
        with self.assertRaises(session.CheckpointError):
            session.tick(command(),self.b,fail_when_pending,policy=policy,now=T,market_provider=lambda: M)
        self.assertFalse(self.b.posts)

    def test_legacy_change_or_no_automatic_rebinding(self):
        r=self.run_tick()
        for override in (dict(budget='1000.00'),dict(session='12'*16),dict(rounds=2),
                         dict(mode='paper')):
            self.assertEqual(self.run_tick(dict(r,**override))['reasonCode'],'SESSION_CHANGED')
        self.b.wallet['account']='different'
        self.assertEqual(self.run_tick(r)['reasonCode'],'ACCOUNT_CHANGED')
        self.assertEqual(len(self.b.posts),3)

    def test_wallet_reserve_and_manual_short_changes(self):
        r=self.run_tick()
        self.b.wallet['available']=D('1')
        self.b.fee(1,'.0001')
        out=self.run_tick(r,T+1)
        self.assertEqual(out['reasonCode'],'INSUFFICIENT_AVAILABLE')
        self.assertEqual(len(self.b.posts),3)
        self.b.wallet['short']=D(0)
        out=self.run_tick(r,T+2)
        self.assertEqual(out['reasonCode'],'POSITION_MISMATCH')
        self.assertEqual(len(self.b.posts),3)

    def test_only_verified_terminal_zero_fill_clears_short_intent(self):
        for status,qty,match,cleared in (
                ('REJECTED','0',True,True), ('EXPIRED','0',True,True),
                ('EXPIRED_IN_MATCH','0',True,True), ('CANCELED','0',True,True),
                ('EXPIRED','0.01',True,False), ('REJECTED','0',False,False),
                ('UNKNOWN','0',True,False)):
            with self.subTest(status=status,qty=qty,match=match):
                self.b=SimBroker()
                def receipt(cid,requested):
                    self.b._post('short')
                    return dict(symbol='BNBUSDT',clientOrderId=cid if match else 'other',
                                side='SELL',positionSide='SHORT',executedQty=qty,status=status)
                with patch.object(self.b,'short',side_effect=receipt):
                    r=self.run_tick()
                    self.assertFalse(r['active'])
                    self.assertEqual(r['state'],'paused')
                    self.assertEqual(r['reasonCode'],'SHORT_FAILED' if match else 'AMBIGUOUS')
                    self.assertEqual(r['_ledger']['pending'] is None,cleared)
                    self.assertEqual(r['_ledger']['phase'],'bought')
                    self.assertEqual(self.b.marks[-1],r)
                    self.run_tick(r,T+1)
                    self.assertEqual(self.b.posts,['buy','short'])

    def test_partial_order_is_frozen(self):
        def partial(cid,qty):
            return dict(symbol='BNBUSDT',clientOrderId=cid,side='SELL',positionSide='SHORT',
                        executedQty='0.01',status='PARTIALLY_FILLED',avgPrice='452.80')
        with patch.object(self.b,'short',side_effect=partial):
            r=self.run_tick()
        self.assertFalse(r['active'])
        self.assertEqual(r['reasonCode'],'SHORT_FAILED')
        self.assertEqual(r['_ledger']['pending']['kind'],'short')
        self.assertEqual(self.b.posts,['buy'])

    def test_manual_bnb_movement_no_backfill(self):
        r=self.run_tick()
        self.b.wallet['bnb']-=D('.001')
        r=self.run_tick(r,T+1)
        self.assertEqual(r['reasonCode'],'WAIT_BALANCE')
        r=self.run_tick(r,T+92)
        self.assertEqual(r['reasonCode'],'BALANCE_MISMATCH')
        self.assertEqual(len(self.b.posts),3)

    def test_expensive_and_failed_quote(self):
        self.b.quotePrice=D('500')
        r=self.run_tick()
        self.assertEqual(r['reasonCode'],'PRICE_LIMIT')
        self.assertFalse(self.b.posts)
        self.b.quotePrice=M.ask
        self.b.status='FAIL'
        r=self.run_tick(r,T+1)
        self.assertEqual(r['reasonCode'],'CONVERT_FAILED')
        self.assertEqual(self.b.posts,['buy'])

    def test_funding_and_risk_limits(self):
        r=self.run_tick()
        self.b.wallet['liquidation']=D('530')
        r=self.run_tick(r,T+1)
        self.assertEqual(self.b.posts.count('margin'),2)
        self.assertGreaterEqual(D(r['remaining']),0)
        self.b.rows=[event('cost','10','funding',T+2,'BNBUSDT')]
        r=self.run_tick(r,T+2)
        self.assertEqual(r['reasonCode'],'FUNDING_LIMIT')
        self.assertEqual(D(r['remaining']),0)
        self.assertFalse(r['active'])

    def test_paper_with_realistic_events_and_duplicate_ids(self):
        r=self.run_tick(command('paper'))
        initial=D(r['remaining'])
        self.assertEqual(initial,D('3.12'))
        events=[event('old','.02',when=T-1), event(1,'.001'),event(1,'.001'),
                event(1,'.001',symbol='ABCUSDT'),event(1,'.001',when=T+1),
                event(2,'.02','funding'),event(3,'.03','feeUSDT')]
        end=self.run_tick(r,T+1,events=events)
        self.assertTrue(end['active'])
        self.assertGreater(D(end['feesBNB']),D('.003'))
        self.assertLess(D(end['remaining']),initial)
        again=self.run_tick(end,T+2,events=events)
        self.assertEqual(end['remaining'],again['remaining'])
        self.assertFalse(self.b.posts)
        self.assertFalse(self.b.quotes)


class AdapterTests(unittest.TestCase):
    def test_public_prices_and_lot_filters(self):
        filters = [dict(filterType='LOT_SIZE', stepSize='.001', minQty='.001', maxQty='2200'),
                   dict(filterType='MARKET_LOT_SIZE', stepSize='.01', minQty='.01', maxQty='2000'),
                   dict(filterType='MIN_NOTIONAL', notional='5')]
        metadata = dict(symbols=[dict(symbol='BNBUSDT', status='TRADING', filters=filters)])
        pairs = [dict(fromAsset='USDT', toAsset='BNB', fromAssetMinAmount='.01',
                      toAssetMinAmount='.000022', toAssetMaxAmount='2100',
                      fromAssetMaxAmount='1000000')]
        spot = dict(symbol='BNBUSDT', askPrice=str(M.ask))
        future = dict(symbol='BNBUSDT', markPrice=str(M.mark), indexPrice=str(M.index), time=T*1000)
        with patch.object(bnb_public, '_read', side_effect=[metadata, pairs, spot, future]):
            self.assertEqual(bnb_public.public_market(Market), M)
        with patch.object(bnb_public, '_read',
                          side_effect=[metadata, pairs, dict(spot, symbol='OTHER'), future]):
            with self.assertRaisesRegex(ValueError, 'pair'):
                bnb_public.public_market(Market)

    def configured(self):
        return {'accountConfig':dict(canTrade=True,dualSidePosition=True,multiAssetsMargin=False),
                'feeBurn':dict(feeBurn=True),
                'commissionRate':dict(symbol='BNBUSDT',takerCommissionRate='.0005'),
                'symbolConfig':[dict(symbol='BNBUSDT',marginType='ISOLATED',leverage=5,
                                     isAutoAddMargin=False,maxNotionalValue='10000')],
                'openOrders':[], 'openAlgoOrders':[],
                'positionRisk':[dict(symbol='ETHUSDT',positionAmt='.2')],
                'balance':[dict(asset='USDT',availableBalance='20',accountAlias='test')]}

    def test_broker_guards(self):
        # Use only local fake responses. No keys or network.
        api=exchange.Binance(None,None,dedicated=True)
        for key,update,reason in [
            ('feeBurn',dict(feeBurn=False),'BNB_BURN_DISABLED'),
            ('commissionRate',dict(symbol='BNBUSDT',takerCommissionRate='.001'),'HEDGE_FEE_LIMIT'),
            ('accountConfig',dict(canTrade=True,dualSidePosition=False),'HEDGE_MODE_REQUIRED'),
            ('openOrders',[{}],'BNB_OPEN_ORDERS'),('openAlgoOrders',[{}],'BNB_OPEN_ORDERS'),
            ('positionRisk',[dict(symbol='BNBUSDT',positionAmt='1',positionSide='LONG')],
                'OTHER_BNB_POSITION')]:
            data=self.configured()
            data[key]=update
            with patch.object(api,'_call',side_effect=lambda name,**kw:data[name]):
                with self.assertRaisesRegex(exchange.Blocked,reason):
                    api.snapshot()
        with patch.object(api,'_call',side_effect=lambda name,**kw:self.configured()[name]):
            self.assertEqual(api.snapshot()['available'],D(20))

    def test_income_filter(self):
        rows={'FUNDING_FEE':[dict(incomeType='FUNDING_FEE',asset='USDT',income='0.10',
                                symbol='BNBUSDT',tranId=1,time=T*1000)],
              'COMMISSION':[dict(incomeType='COMMISSION',asset=a,income='-0.001',
                                 symbol=s,tranId=i,time=T*1000)
                            for i,(a,s) in enumerate((('BNB','ETHUSDT'),('USDT','ETHUSDT'),
                                                     ('USDT','BNBUSDT')))]}
        api=exchange.Binance(None,None,dedicated=True)
        with patch.object(api,'_call',side_effect=lambda endpoint,**kw:rows[kw['incomeType']]):
            out=list(api.income(T*1000,(T+1)*1000))
            self.assertEqual([(r['kind'],D(r['amount'])) for r in out],
                             [('fee',D('.001')),('hedgeFee',D('.001')),('funding',D('-.1'))])


if __name__=='__main__':
    unittest.main()
